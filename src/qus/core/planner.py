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

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol, runtime_checkable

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
    ) -> None:
        self._target_weight_pct = target_weight_pct
        self._risk = risk
        self._lot = lot
        # 기본이 MARKETABLE_LIMIT 인 이유: KIS 는 미국 주식에 일반 시장가를 주지
        # 않는다 (KIS_NOTES §12). 즉시 체결을 노리는 지정가가 그 대체재다.
        self._order_type = order_type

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
            type=self._order_type,
            created_at=bar.ts,
            limit_price=bar.close,
        )

    # ------------------------------------------------------------------
    def _quantity(self, signal: Signal, bar: Bar, ctx: StrategyContext) -> Decimal | PlanRejected:
        if signal.side is Side.SELL:
            position = ctx.position_of(signal.symbol)
            if position is None or position.qty <= 0:
                return PlanRejected(
                    rule="no_position",
                    detail="보유가 없어 매도 신호를 주문으로 만들지 않는다",
                )
            return position.qty

        qty = size_by_weight(self._target_weight_pct, ctx.equity_usd, bar.close, lot=self._lot)
        if qty <= 0:
            return PlanRejected(
                rule="qty_zero",
                detail=(
                    f"자산 {ctx.equity_usd} 로 비중 {self._target_weight_pct}% 를 "
                    f"가격 {bar.close} 에서 채우면 한 단위 미만이다"
                ),
            )
        return qty

    def _client_order_id(self, signal: Signal, bar: Bar, seq: int) -> str:
        """멱등키.

        네트워크 타임아웃 뒤 재전송해도 중복 주문이 되지 않게 하는 유일한 장치다
        (SPEC N2). 봉 시각과 일련번호로 만들어 결정적이다.
        """
        return f"{signal.symbol}-{bar.ts.isoformat()}-{seq}"
