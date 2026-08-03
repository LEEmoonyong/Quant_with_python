"""신호 → 주문 변환.

**BacktestEngine 과 LiveEngine 이 이 클래스의 같은 인스턴스를 쓴다.**

## 왜 엔진 밖으로 빼는가

ARCHITECTURE §8 의 대칭성은 "백테스트와 라이브가 같은 코드를 돈다"는 뜻이다.
신호를 주문으로 바꾸는 규칙(사이징, 리스크 검사, 멱등키 생성)이 두 엔진에
따로 있으면, 대칭성 테스트는 **같은 것의 두 구현을 비교**하게 된다. 그건 검증이
아니다 — 두 구현이 나란히 틀려도 테스트는 통과한다.

여기 한 벌만 두면 두 엔진이 갈릴 수 있는 지점 자체가 사라진다.

## core 에 있는 이유

브로커도 피드도 모른다. `Signal` 과 포트폴리오 상태만 보고 `Order` 를 만든다.
그래서 도메인이고, `engine/` 의 `Rejection` 타입을 쓰지 않고 자기 타입을 돌려준다
(의존성 방향은 항상 바깥 → 안쪽, ARCHITECTURE §1).
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Protocol, runtime_checkable

from qus.core.errors import ValidationError
from qus.core.models import Bar, Fill, Order, OrderType, Side, Signal
from qus.core.sizing import size_by_weight
from qus.core.strategy.context import StrategyContext


@dataclass(frozen=True, slots=True)
class RiskDecision:
    """리스크 검사 결과.

    거부 사유를 반드시 들고 다닌다. 검사는 AND 조건이며, 거부를 조용히 버리면
    "왜 이 신호가 주문이 되지 않았는지"를 사후에 못 밝힌다 (SPEC §5, D-006).
    """

    approved: bool
    rule: str = ""
    detail: str = ""

    @classmethod
    def ok(cls) -> "RiskDecision":
        return cls(approved=True)

    @classmethod
    def reject(cls, rule: str, detail: str) -> "RiskDecision":
        return cls(approved=False, rule=rule, detail=detail)


@runtime_checkable
class RiskChecker(Protocol):
    """`RiskManager` 가 만족하는 모양 — 플래너와 두 엔진이 공유하는 seam.

    check 는 플래너가 부르고, on_fill/on_bar 는 엔진이 부른다.
    두 엔진이 **같은 위치·같은 순서**로 불러야 대칭이 성립한다 (ARCHITECTURE §8).
    """

    def check(self, signal: Signal, qty: Decimal, ctx: StrategyContext) -> RiskDecision: ...

    def on_fill(self, fill: Fill, *, realized_delta: Decimal = ...) -> None: ...

    def on_bar(self) -> None: ...


#: 분할 트리거. 그룹 설정(`qus.groups.ScaleSpec`)이 이 값을 그대로 쓴다.
#:
#: - `signal`   — 전략이 같은 방향 신호를 다시 낼 때
#: - `drawdown` — 직전 회차 체결가에서 `step_pct` 만큼 **더 떨어지면**
#: - `rise`     — 직전 회차 체결가에서 `step_pct` 만큼 **더 오르면**
SCALE_TRIGGERS: frozenset[str] = frozenset({"signal", "drawdown", "rise"})

#: 가격 기준 트리거들(`step_pct` 가 필요한 것). `signal` 만 예외다.
PRICE_TRIGGERS: frozenset[str] = frozenset({"drawdown", "rise"})


@dataclass(frozen=True, slots=True)
class ScaleRule:
    """한 방향(매수 또는 매도)의 분할 규약.

    `count == 1` 이면 분할하지 않으며, 플래너는 **예전 경로를 그대로 탄다.**
    이미 돌려 둔 백테스트 결과가 바뀌지 않게 하려는 것이다.

    가격 기준 트리거(`drawdown`/`rise`)의 기준은 **직전 회차 체결가**다(평단이
    아니다). 평단을 쓰면 회차를 거듭할수록 기준이 따라 움직여 간격이 뭉개지고,
    매도 쪽에서는 평단이 아예 변하지 않아 남은 회차가 연속 봉에서 전부 터진다.

    방향은 매수·매도와 무관하게 **트리거가 정한다.** 네 조합이 전부 뜻이 있다:

    | | `drawdown` (더 떨어지면) | `rise` (더 오르면) |
    |---|---|---|
    | 매수 | 물타기 — 싸질수록 더 산다 | 불타기 — 오를수록 더 산다 |
    | 매도 | 손실 축소 — 내려갈수록 덜어낸다 | 이익 실현 — 오를수록 덜어낸다 |
    """

    count: int = 1
    trigger: str = "signal"
    step_pct: Decimal = Decimal(0)


#: ATR 설정의 하한. **자바가 클램프하는 값**이며, 여기서는 그 아래를 거부한다
#: (자바는 `Math.max` 로 올려 잡는다 — 조용히 다른 값이 되지 않게 D-006).
_MIN_ATR_PERIOD = 2
_MIN_ATR_STOP_MULT = Decimal("0.01")  # 자바 `AtrStopLossExitRule` 은 "0 초과"만 본다
_MIN_ATR_TRAIL_MULT = Decimal("0.5")  # 자바 트레일링·샹들리에는 0.5 로 끌어올린다

#: ATR 트레일링/샹들리에가 고점을 찾는 구간. **자바 상수 그대로**이며 파라미터가
#: 아니다 (`Math.min(200, i)` / `Math.min(100, i)`). 열어 두면 자바와 갈린다.
_ATR_TRAIL_LOOKBACK = 200
_CHANDELIER_LOOKBACK = 100


@dataclass(frozen=True, slots=True)
class SymbolPlan:
    """심볼 하나의 실행 설정. **비어 있는 값은 엔진 기본값을 쓴다.**

    비율·주문유형·분할을 한 객체에 모은 이유: 맵을 셋으로 나누면 심볼 하나를
    이해하려고 세 곳을 봐야 하고, 배선에서 하나를 빠뜨려도 조용히 기본값으로 돈다.

    `weight_pct` 의 분모는 **포트폴리오 자산**(`ctx.equity_usd`)이다. 그룹으로
    돌리면 그 값이 곧 그룹에 배정한 `cash` 에서 출발하므로, 사용자가 말한
    "이 전략에서 쓸 수 있는 자본에서의 비율"과 같다.
    """

    weight_pct: Decimal | None = None
    order_type: OrderType | None = None
    entry: ScaleRule = field(default_factory=ScaleRule)
    exit: ScaleRule = field(default_factory=ScaleRule)

    window_end: date | None = None
    """이 종목의 매매 종료일. `None` 이면 기간 제한이 없다(그룹 없이 도는 백테스트)."""

    exit_on_window_end: bool = True
    """종료일에 남은 보유를 전량 청산할지. 끄면 사람이 직접 판다."""

    # -- 보호 청산 --------------------------------------------------------
    # 전략이 팔라고 하지 않아도 파는 조건들. **셋 다 None 이면 아무 일도 없다**
    # — 기존 그룹이 조용히 새 동작을 얻으면 안 된다.
    stop_pct: Decimal | None = None
    """손절: 평단 대비 이만큼 내리면 전량 청산. `0.05` = 5%."""

    take_profit_pct: Decimal | None = None
    """익절: 평단 대비 이만큼 오르면 전량 청산."""

    trailing_pct: Decimal | None = None
    """트레일링 스톱: **보유 중 고점** 대비 이만큼 내리면 전량 청산."""

    max_bars_held: int | None = None
    """최대 보유기간(봉 수). 진입한 봉이 0회차이고, 이 값에 닿으면 전량 청산한다.

    자바 `MaxBarsHoldingExitRule` 과 같은 정의다 (`holdingBars >= maxBars`).
    "오래 들고 있어 봐야 안 되는 자리"를 끊는 용도이며, **가격 조건보다 약하다** —
    손절이 걸렸는데 "보유기간 만료"로 기록되면 왜 팔렸는지 오해한다.
    """

    # -- ATR 배수 청산 (자바 3종) -----------------------------------------
    # 퍼센트 청산은 "얼마나 잃으면"이고 ATR 청산은 "얼마나 흔들리면"이다. 변동성이
    # 큰 종목에 고정 퍼센트를 쓰면 노이즈에 털리고, 작은 종목에는 손절이 너무 멀다.
    atr_period: int | None = None
    """ATR 기간. 아래 세 배수가 공유한다. 자바 기본값은 14 이며 **2 이상**이다."""

    atr_stop_mult: Decimal | None = None
    """ATR 손절: `평단 - ATR × 배수` 에 닿으면 청산 (자바 `AtrStopLossExitRule`)."""

    atr_trailing_mult: Decimal | None = None
    """ATR 트레일링: `직전 고점 - ATR × 배수` 에 닿으면 청산.

    자바 `AtrTrailingStopExitRule` 이다. 고점은 **보유 시작부터가 아니라 직전
    200봉**에서 찾는다 — 퍼센트 트레일링(`trailing_pct`)과 기준이 다르다.
    """

    chandelier_mult: Decimal | None = None
    """샹들리에 청산: `직전 100봉 고점 - ATR × 배수` **미만**이면 청산.

    자바 `ChandelierExitRule` 이다. ATR 트레일링과 거의 같고 **구간(100 vs 200)과
    경계(`<` vs `<=`)만 다르다.** 합치지 않은 이유는 자바가 둘을 따로 두기
    때문이다 — 합치면 저쪽에서 고른 것과 다른 계산이 된다.
    """

    def __post_init__(self) -> None:
        if self.max_bars_held is not None and self.max_bars_held < 1:
            raise ValidationError(f"max_bars_held 는 1 이상이어야 한다: {self.max_bars_held}")
        self._check_atr()
        for name in ("stop_pct", "take_profit_pct", "trailing_pct"):
            value = getattr(self, name)
            if value is None:
                continue
            if not isinstance(value, Decimal):
                raise ValidationError(f"{name} 은 Decimal 이어야 한다: {value!r}")
            # 0 이면 진입 즉시 청산이고, 1 이상이면 영원히 안 걸린다(손절 기준).
            # 둘 다 설정한 사람의 의도가 아니다.
            if not (Decimal(0) < value < Decimal(1)):
                raise ValidationError(f"{name} 은 0 과 1 사이여야 한다 (0.05 = 5%): {value}")

    def _check_atr(self) -> None:
        """ATR 설정 검증. **자바처럼 조용히 올려 잡지 않고 거부한다** (D-006).

        자바는 `Math.max(2, atrPeriod)` / `Math.max(0.5, multiplier)` 로 값을
        끌어올린다. 여기서 같이 클램프하면 사용자가 적은 0.3 이 0.5 로 바뀐 것을
        아무도 모른 채 다른 전략이 돈다. 거부하고 **자바가 실제로 쓴 값**을 적게 한다.
        """
        mults = ("atr_stop_mult", "atr_trailing_mult", "chandelier_mult")
        used = [m for m in mults if getattr(self, m) is not None]
        if self.atr_period is None:
            if used:
                raise ValidationError(f"{used} 를 쓰려면 atr_period 가 필요하다 (자바 기본값 14)")
            return
        if self.atr_period < _MIN_ATR_PERIOD:
            raise ValidationError(
                f"atr_period 는 {_MIN_ATR_PERIOD} 이상이어야 한다: {self.atr_period}"
            )
        for name in mults:
            value = getattr(self, name)
            if value is None:
                continue
            if not isinstance(value, Decimal):
                raise ValidationError(f"{name} 은 Decimal 이어야 한다: {value!r}")
            # 자바가 트레일링·샹들리에를 0.5 로 끌어올리므로, 그 아래 값은 저쪽에서
            # 실제로 쓰이지 않는다. 손절은 자바도 "0 초과"만 본다.
            least = _MIN_ATR_STOP_MULT if name == "atr_stop_mult" else _MIN_ATR_TRAIL_MULT
            if value < least:
                raise ValidationError(
                    f"{name} 은 {least} 이상이어야 한다: {value} "
                    f"(자바는 이 값을 {least} 로 올려서 쓴다 — 그 값을 적을 것)"
                )


@dataclass(slots=True)
class _ScaleState:
    """진행 중인 분할의 상태.

    ## 재시작하면 잊는다 (알려진 한계)

    `StateStore` 에 저장하지 않으므로 세션이 재시작하면 회차가 1부터 다시 센다.
    **위험한 방향은 아니다**: 매수는 목표 수량(`weight_pct`)이 상한이라 더 사지
    않고, 매도는 결국 전량을 판다. 바뀌는 것은 몇 번에 나누느냐(속도)뿐이다.
    지속화가 필요해지면 `StateStore` 에 넣는다.
    """

    entry_ref: Decimal | None = None
    """직전 매수 체결가. `drawdown` 트리거의 기준."""

    exit_ref: Decimal | None = None
    """직전 매도 체결가."""


#: 설정이 없는 심볼이 쓰는 빈 계획. 매번 만들지 않는다.
_NO_PLAN = SymbolPlan()

#: 종료일 청산 신호의 사유. **플래너가 만들고 플래너가 알아본다** — 이 사유가 붙은
#: 매도는 분할하지 않고 전량 나간다. 문자열 비교지만 만드는 곳과 읽는 곳이 같은
#: 모듈이라 어긋날 수 없고, 리포트에 그대로 실려 "왜 팔았나"의 답이 된다.
WINDOW_EXIT_REASON = "window_end: 매매 기간 종료로 전량 청산"


#: 보호 청산(손절·익절·트레일링)의 사유 **접두사**. 뒤에 어느 조건이 걸렸는지 붙는다.
#: `WINDOW_EXIT_REASON` 과 같은 취지로, 이 사유가 붙은 매도는 **분할을 무시하고 전량**이다.
def _window_high(ctx: StrategyContext, lookback: int) -> Decimal | None:
    """직전 `lookback` 봉의 최고 고가. **현재 봉을 포함한다.**

    자바 `Indicators.highest(bars, max(0, i - lookback), i + 1)` 과 같은 구간이다
    (`i + 1` 이므로 현재 봉 포함). `rules.py` 의 `window` 피연산자는 현재 봉을
    빼는데, 그쪽은 **돌파**를 표현하는 것이고 이쪽은 **트레일링 기준 고점**이라
    현재 봉의 고가도 기준이 되어야 한다.
    """
    if not ctx.history:
        return None
    window = ctx.history[max(0, len(ctx.history) - 1 - lookback) :]
    return max(b.high for b in window)


PROTECTIVE_EXIT_REASON = "protective_exit"


def _is_full_liquidation(reason: str) -> bool:
    """이 사유의 매도는 **분할하지 않고 전량**인가.

    기간 종료 청산과 보호 청산이 그렇다. 손절인데 3분의 1만 팔면 손절이 아니고,
    기간이 끝났는데 잔량을 남기면 청산이 아니다.
    """
    return reason == WINDOW_EXIT_REASON or reason.startswith(PROTECTIVE_EXIT_REASON)


@dataclass(frozen=True, slots=True)
class PlanRejected:
    """주문으로 만들지 않기로 한 신호와 그 이유."""

    rule: str
    detail: str


class SignalPlanner:
    """신호를 주문으로 바꾼다. 두 엔진이 공유하는 유일한 변환 지점.

    `risk` 를 주지 않으면 리스크 검사를 건너뛴다. Phase 2 백테스트가 그 상태였고,
    Phase 3 에서 `RiskManager` 가 들어오면 두 엔진 모두 자동으로 적용된다.
    """

    def __init__(
        self,
        *,
        target_weight_pct: Decimal,
        risk: RiskChecker | None = None,
        lot: Decimal = Decimal(1),
        order_type: OrderType = OrderType.MARKETABLE_LIMIT,
        plans: Mapping[str, SymbolPlan] | None = None,
    ) -> None:
        self._target_weight_pct = target_weight_pct
        self._risk = risk
        self._lot = lot
        # 기본이 MARKETABLE_LIMIT 인 이유: KIS 는 미국 주식에 일반 시장가를 주지
        # 않는다 (KIS_NOTES §12). 즉시 체결을 노리는 지정가가 그 대체재다.
        self._order_type = order_type
        # 심볼별 실행 설정. 없는 심볼은 엔진 기본값으로 돈다(= 예전 동작).
        self._plans: dict[str, SymbolPlan] = dict(plans or {})
        self._states: dict[str, _ScaleState] = {}
        #: 트레일링 스톱의 기준 — 보유 중 만난 최고가. 보유가 사라지면 지운다.
        self._peaks: dict[str, Decimal] = {}
        #: 보유한 봉 수. 진입한 봉이 0 이다. 보유가 사라지면 지운다.
        self._held_bars: dict[str, int] = {}

    def plan(
        self, signal: Signal, bar: Bar, ctx: StrategyContext, seq: int
    ) -> Order | PlanRejected:
        """신호 하나를 주문 또는 거부로.

        `seq` 는 멱등키를 결정적으로 만들기 위한 일련번호다. 난수를 쓰면 같은
        입력의 두 실행이 달라져 재현성이 깨진다 (Phase 2 DoD).
        """
        qty = self._quantity(signal, bar, ctx)
        if isinstance(qty, PlanRejected):
            return qty

        if self._risk is not None:
            decision = self._risk.check(signal, qty, ctx)
            if not decision.approved:
                return PlanRejected(rule=decision.rule, detail=decision.detail)

        return Order(
            client_order_id=self._client_order_id(signal, bar, seq),
            symbol=signal.symbol,
            side=signal.side,
            qty=qty,
            type=self._order_type_of(signal.symbol),
            created_at=bar.ts,
            limit_price=bar.close,
        )

    # ------------------------------------------------------------------
    def _quantity(self, signal: Signal, bar: Bar, ctx: StrategyContext) -> Decimal | PlanRejected:
        plan = self._plans.get(signal.symbol, _NO_PLAN)
        if signal.side is Side.SELL:
            position = ctx.position_of(signal.symbol)
            if position is None or position.qty <= 0:
                return PlanRejected(
                    rule="no_position",
                    detail="보유가 없어 매도 신호를 주문으로 만들지 않는다",
                )
            if plan.exit.count <= 1 or _is_full_liquidation(signal.reason):
                # 분할 없음(예전 동작) 또는 기간 종료 청산 — 어느 쪽이든 전량이다.
                # 기간이 끝났는데 3분의 1만 팔고 남기면 그건 청산이 아니다.
                return position.qty
            return self._scaled_exit(signal.symbol, plan, position.qty, bar, ctx)

        if plan.entry.count > 1:
            return self._scaled_entry(signal.symbol, plan, bar, ctx)

        weight = self._weight_of(signal.symbol)
        qty = size_by_weight(weight, ctx.equity_usd, bar.close, lot=self._lot)
        if qty <= 0:
            return PlanRejected(
                rule="qty_zero",
                detail=(
                    f"자산 {ctx.equity_usd} 로 비중 {weight}% 를 "
                    f"가격 {bar.close} 에서 채우면 한 단위 미만이다"
                ),
            )
        return qty

    # -- 매매 기간 --------------------------------------------------------
    # -- 보호 청산 --------------------------------------------------------
    def apply_protective(
        self, bar: Bar, ctx: StrategyContext, signals: list[Signal]
    ) -> list[Signal]:
        """손절·익절·트레일링을 판정해, 걸리면 **전략 신호를 청산으로 갈아끼운다.**

        ## 왜 전략이 아니라 여기인가

        전략은 "언제 사고 언제 파나"를 말하고, 손절은 "얼마나 잃으면 그만두나"를
        말한다. 후자는 전략마다 다시 짤 것이 아니라 실행 설정이다. 그리고 두
        엔진이 **같은 자리에서** 불러야 대칭이 유지된다 (ARCHITECTURE §8) —
        `apply_window` 와 나란히 두는 이유다.

        ## 봉 안의 순서는 모른다

        고가와 저가 중 무엇이 먼저였는지 마감 봉으로는 알 수 없다. 그래서 손절과
        익절이 같은 봉에서 모두 닿으면 **손절을 택한다.** 모르는 것을 유리하게
        가정하면 백테스트가 실제보다 좋아 보이고, 그 전략이 실전에 들어간다.

        ## 손절가에 체결되지 않는다

        신호는 마감 봉에서 나고 주문은 다음 봉 시가에 나간다 (D-008). 갭이 뜨면
        손절선보다 나쁘게 체결된다. 백테스트도 같은 모델이라 실전과 어긋나지는
        않지만, "5% 손절이니 최대 5% 손실"이라고 읽으면 안 된다.
        """
        plan = self._plans.get(bar.symbol, _NO_PLAN)
        position = ctx.position_of(bar.symbol)
        if position is None or position.qty <= 0:
            # 보유가 없으면 트레일링·보유기간 기준도 의미가 없다. 다음 진입 때 새로 센다.
            self._peaks.pop(bar.symbol, None)
            self._held_bars.pop(bar.symbol, None)
            return signals
        if (
            plan.stop_pct is None
            and plan.take_profit_pct is None
            and plan.trailing_pct is None
            and plan.max_bars_held is None
            and plan.atr_stop_mult is None
            and plan.atr_trailing_mult is None
            and plan.chandelier_mult is None
        ):
            return signals

        held_bars = self._held_bars.get(bar.symbol, -1) + 1
        self._held_bars[bar.symbol] = held_bars

        peak = max(self._peaks.get(bar.symbol, bar.high), bar.high)
        self._peaks[bar.symbol] = peak

        avg = position.avg_price
        hit = None
        # 순서가 곧 우선순위다. 손절을 맨 앞에 둔다.
        if plan.stop_pct is not None:
            line = avg * (Decimal(1) - plan.stop_pct)
            if bar.low <= line:
                hit = f"손절 {plan.stop_pct * 100}% (평단 {avg} → {line})"
        if hit is None and plan.atr_stop_mult is not None:
            # 자바 `AtrStopLossExitRule`: `평단 - 현재가 >= ATR × 배수`
            distance = self._atr_distance(ctx, plan, plan.atr_stop_mult)
            if distance is not None and bar.low <= avg - distance:
                hit = f"ATR 손절 {plan.atr_stop_mult}배 (평단 {avg} → {avg - distance})"
        if hit is None and plan.trailing_pct is not None:
            line = peak * (Decimal(1) - plan.trailing_pct)
            if bar.low <= line:
                hit = f"트레일링 {plan.trailing_pct * 100}% (고점 {peak} → {line})"
        if hit is None and plan.atr_trailing_mult is not None:
            # 자바 `AtrTrailingStopExitRule`: 고점은 **직전 200봉**에서 찾고 `<=` 다.
            distance = self._atr_distance(ctx, plan, plan.atr_trailing_mult)
            top = _window_high(ctx, _ATR_TRAIL_LOOKBACK)
            if distance is not None and top is not None and bar.low <= top - distance:
                hit = f"ATR 트레일링 {plan.atr_trailing_mult}배 (고점 {top} → {top - distance})"
        if hit is None and plan.chandelier_mult is not None:
            # 자바 `ChandelierExitRule`: 구간 100봉, 경계는 **`<`** (같으면 안 판다).
            distance = self._atr_distance(ctx, plan, plan.chandelier_mult)
            top = _window_high(ctx, _CHANDELIER_LOOKBACK)
            if distance is not None and top is not None and bar.low < top - distance:
                hit = f"샹들리에 {plan.chandelier_mult}배 (고점 {top} → {top - distance})"
        if hit is None and plan.take_profit_pct is not None:
            line = avg * (Decimal(1) + plan.take_profit_pct)
            if bar.high >= line:
                hit = f"익절 {plan.take_profit_pct * 100}% (평단 {avg} → {line})"
        # 시간 조건은 맨 뒤다 — 가격이 이유였다면 그렇게 기록돼야 한다.
        if hit is None and plan.max_bars_held is not None and held_bars >= plan.max_bars_held:
            hit = f"보유기간 {plan.max_bars_held}봉 만료 ({held_bars}봉째)"

        if hit is None:
            return signals
        # 걸렸으면 전략이 무슨 말을 했든 판다. 손절 중에 "더 사라"를 실행하지 않는다.
        return [
            Signal(
                symbol=bar.symbol,
                side=Side.SELL,
                strength=1.0,
                reason=f"{PROTECTIVE_EXIT_REASON}: {hit}",
            )
        ]

    def _atr_distance(
        self, ctx: StrategyContext, plan: SymbolPlan, mult: Decimal
    ) -> Decimal | None:
        """`ATR × 배수` 를 가격 단위로. 아직 ATR 이 없으면 `None`.

        자바의 시작 가드(`i < atrPeriod`)와 `atr <= 0` 검사에 해당한다. 값이 없는데
        0 으로 때우면 손절선이 평단과 같아져 진입 즉시 청산된다.

        `IndicatorSet.atr` 은 `float` 를 준다(지표는 float, D-007). 가격과 빼려면
        `Decimal` 이어야 하므로 여기서 한 번만 올린다 — `Decimal - float` 은
        TypeError 다. `float()` 캐스팅은 하지 않는다(core 순수성).
        """
        period = plan.atr_period
        if period is None:
            return None
        series = ctx.indicators.atr(ctx.highs(), ctx.lows(), ctx.closes(), period)
        if not series:
            return None
        value = series[-1]
        if value != value or value <= 0:  # NaN 또는 0 이하
            return None
        return Decimal(str(value)) * mult

    def apply_window(self, bar: Bar, ctx: StrategyContext, signals: list[Signal]) -> list[Signal]:
        """전략이 낸 신호에 티커 매매 기간을 적용한다.

        종료일부터는:
        1. **새 진입을 막는다.** 오늘 사서 곧 파는 것은 비용만 든다. 청산을 끈
           티커에도 적용된다 — 기간이 끝났는데 새로 사는 것은 어느 설정에서도
           말이 안 된다
        2. 보유가 있으면 **전략 신호를 청산 신호로 갈아끼운다.** 전략이 낸 매도를
           그대로 두면 분할 매도로 쪼개져 잔량이 남는다

        ★ 체결 시점: 이 신호는 다른 신호와 같은 모델을 탄다(봉 t 신호 → 봉 t+1
        시가, D-008). 즉 **종료일 봉에서 낸 청산은 다음 세션 시가에 체결된다.**
        봉 단위 실행에서 "폐장 직전 체결"을 만들려면 장중 시각 기반 주문 경로가
        따로 있어야 하며, 그건 이 계층의 일이 아니다.
        """
        plan = self._plans.get(bar.symbol, _NO_PLAN)
        if plan.window_end is None or bar.ts.date() < plan.window_end:
            return signals

        position = ctx.position_of(bar.symbol)
        if plan.exit_on_window_end and position is not None and position.qty > 0:
            return [
                Signal(
                    symbol=bar.symbol,
                    side=Side.SELL,
                    strength=1.0,
                    reason=WINDOW_EXIT_REASON,
                )
            ]
        return [s for s in signals if s.side is not Side.BUY]

    # -- 분할 ------------------------------------------------------------
    def _scaled_entry(
        self, symbol: str, plan: SymbolPlan, bar: Bar, ctx: StrategyContext
    ) -> Decimal | PlanRejected:
        """분할 매수 한 회차.

        **목표를 여러 번에 나눠 채우는 것이지 목표를 늘리는 것이 아니다.** 이미
        목표만큼 들고 있으면 더 사지 않는다(분할 없는 경로와 다른 지점이며,
        그래서 분할을 설정한 심볼에만 적용한다).
        """
        rule = plan.entry
        weight = self._weight_of(symbol)
        target = size_by_weight(weight, ctx.equity_usd, bar.close, lot=self._lot)
        position = ctx.position_of(symbol)
        held = position.qty if position is not None else Decimal(0)

        remaining = target - held
        if remaining <= 0:
            return PlanRejected(
                rule="target_reached",
                detail=f"{symbol}: 목표 {target} 주를 이미 채웠다(보유 {held})",
            )

        state = self._states.get(symbol)
        ref = state.entry_ref if state is not None else None
        if held > 0 and (wait := self._wait_for_move(symbol, rule, ref, bar)) is not None:
            return wait

        tranche = self._tranche(symbol, rule, ctx, bar)
        if tranche <= 0:
            return PlanRejected(
                rule="qty_zero",
                detail=(
                    f"{symbol}: 비중 {weight}% 를 {rule.count} 회로 나누면 "
                    f"가격 {bar.close} 에서 한 단위 미만이다"
                ),
            )
        return min(tranche, remaining)

    def _scaled_exit(
        self, symbol: str, plan: SymbolPlan, held: Decimal, bar: Bar, ctx: StrategyContext
    ) -> Decimal | PlanRejected:
        """분할 매도 한 회차. 남은 수량이 한 회차보다 적으면 **전부** 판다.

        자투리를 남기지 않는 이유: 못 파는 잔량이 남으면 그건 청산이 아니다.
        """
        rule = plan.exit
        state = self._states.get(symbol)
        ref = state.exit_ref if state is not None else None
        if ref is not None and (wait := self._wait_for_move(symbol, rule, ref, bar)) is not None:
            return wait

        tranche = self._tranche(symbol, rule, ctx, bar)
        if tranche <= 0 or held <= tranche:
            return held
        return tranche

    def _weight_of(self, symbol: str) -> Decimal:
        """이 심볼의 목표 비중(%). 티커 설정이 없으면 엔진 기본값."""
        weight = self._plans.get(symbol, _NO_PLAN).weight_pct
        return self._target_weight_pct if weight is None else weight

    def _order_type_of(self, symbol: str) -> OrderType:
        """이 심볼의 주문유형. 티커 설정이 없으면 엔진 기본값."""
        order_type = self._plans.get(symbol, _NO_PLAN).order_type
        return self._order_type if order_type is None else order_type

    def _tranche(self, symbol: str, rule: ScaleRule, ctx: StrategyContext, bar: Bar) -> Decimal:
        """한 회차 수량 = 비중을 회차 수로 나눈 것.

        `size_by_weight` 를 그대로 쓰므로 lot 내림과 Decimal 경계가 한 곳에 남는다
        (D-007). 비중을 나눈 뒤 수량으로 바꾸지, 수량을 나누지 않는다 — 나중에
        나누면 lot 반올림이 회차마다 다르게 튄다.
        """
        share = self._weight_of(symbol) / Decimal(rule.count)
        return size_by_weight(share, ctx.equity_usd, bar.close, lot=self._lot)

    def _wait_for_move(
        self, symbol: str, rule: ScaleRule, ref: Decimal | None, bar: Bar
    ) -> PlanRejected | None:
        """가격 기준 트리거가 아직 안 찼으면 거부 사유를, 찼으면 `None`.

        기준은 **직전 회차 체결가**이고 방향은 트리거가 정한다(`ScaleRule` 표).
        기준가가 없으면(첫 회차) 기다리지 않는다 — 비교할 대상이 없다.
        """
        if rule.trigger not in PRICE_TRIGGERS or ref is None:
            return None

        if rule.trigger == "drawdown":
            threshold = ref * (Decimal(100) - rule.step_pct) / Decimal(100)
            reached = bar.close <= threshold
            how = f"{threshold} 이하 (직전 체결 {ref}, -{rule.step_pct}%)"
        else:
            threshold = ref * (Decimal(100) + rule.step_pct) / Decimal(100)
            reached = bar.close >= threshold
            how = f"{threshold} 이상 (직전 체결 {ref}, +{rule.step_pct}%)"

        if reached:
            return None
        return PlanRejected(
            rule="scale_wait",
            detail=f"{symbol}: 다음 회차는 {how}. 현재 {bar.close}",
        )

    def on_fill(self, fill: Fill) -> None:
        """체결을 반영해 회차 기준가를 갱신한다. **두 엔진이 같은 자리에서 부른다.**

        매수 체결은 매도 회차를, 매도 체결은 매수 회차를 **초기화한다.** 포지션을
        정리하기 시작했으면 다음 진입은 1회차부터여야 하고 그 반대도 마찬가지다.
        """
        state = self._states.setdefault(fill.symbol, _ScaleState())
        if fill.side is Side.BUY:
            state.entry_ref = fill.price
            state.exit_ref = None
        else:
            state.exit_ref = fill.price
            state.entry_ref = None

    def _client_order_id(self, signal: Signal, bar: Bar, seq: int) -> str:
        """멱등키.

        네트워크 타임아웃 뒤 재전송해도 중복 주문이 되지 않게 하는 유일한 장치다
        (SPEC N2). 봉 시각과 일련번호로 만들어 결정적이다.
        """
        return f"{signal.symbol}-{bar.ts.isoformat()}-{seq}"
