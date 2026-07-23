"""리스크 한도.

`RiskLimits`(한도값, config 가 YAML 에서 변환해 넘긴다 — core 는 pydantic 을
모른다, D-005) 와 `RiskManager`(SPEC §5 규칙 8개의 검사 로직)가 있다.

RiskManager 는 SignalPlanner 의 RiskChecker 자리에 꽂혀 BacktestEngine 과
LiveEngine 에 같은 인스턴스로 들어간다 (대칭성, ARCHITECTURE §8).
"""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from qus.core.errors import ConfigError, ValidationError
from qus.core.models import Fill, Side, Signal
from qus.core.planner import RiskDecision
from qus.core.strategy.context import StrategyContext


@dataclass(frozen=True, slots=True)
class RiskLimits:
    """SPEC §5 의 리스크 규칙 8개에 대응하는 한도값.

    검사는 **AND 조건**이다. 하나라도 거부하면 주문이 나가지 않는다.
    """

    # 비율 한도는 float 가 아니라 Decimal 이다.
    #
    # D-007 은 "비중"을 float 로 분류하지만, 여기서의 비중은 통계값이 아니라
    # **주문이 나가느냐 마느냐의 경계**다. Portfolio.weight_of() 가 Decimal 을
    # 돌려주므로 한도를 float 로 두면 Phase 3 의 비교에서 TypeError 가 나거나,
    # 억지로 섞으면 19.999999999999996 같은 값 때문에 같은 상황에서 한 번은
    # 통과하고 한 번은 막히는 비결정성이 생긴다. 재현이 안 되는 리스크 검사는
    # 없는 것보다 나쁘다.
    max_position_pct: Decimal  # 1. 종목당 최대 비중 (%)
    max_gross_exposure_pct: Decimal  # 2. 총 노출 (%)
    daily_loss_limit_pct: Decimal  # 3. 일일 실현손실 한도 (%)
    max_orders_per_min: int  # 4. 분당 주문 수 상한
    reentry_cooldown_bars: int  # 5. 동일 종목 재진입 쿨다운 (봉)
    require_stop_loss: bool  # 6. 손절 없는 전략 실행 거부
    # 7. 킬스위치는 파일 존재 여부라 여기 숫자가 없다 (경로는 .env 의 KILL_SWITCH_FILE)
    max_order_notional_usd: Decimal  # 8. 1회 주문 최대 금액. 초과 시 축소가 아니라 거부 (D-006)

    def __post_init__(self) -> None:
        for name in ("max_position_pct", "max_gross_exposure_pct", "daily_loss_limit_pct"):
            value = getattr(self, name)
            if not isinstance(value, Decimal):
                raise ConfigError(
                    f"{name} 은 Decimal 이어야 한다: {value!r} ({type(value).__name__}). "
                    "이 값은 주문 가부를 가르는 경계라 float 오차가 끼면 안 된다"
                )
        if not 0 < self.max_position_pct <= 100:
            raise ConfigError(
                f"max_position_pct 는 0 초과 100 이하여야 한다: {self.max_position_pct}"
            )
        if not 0 < self.max_gross_exposure_pct <= 100:
            raise ConfigError(
                "max_gross_exposure_pct 는 0 초과 100 이하여야 한다 (레버리지 없음): "
                f"{self.max_gross_exposure_pct}"
            )
        if not 0 < self.daily_loss_limit_pct <= 100:
            raise ConfigError(
                f"daily_loss_limit_pct 는 0 초과 100 이하여야 한다: {self.daily_loss_limit_pct}"
            )
        if self.max_orders_per_min <= 0:
            raise ConfigError(f"max_orders_per_min 는 1 이상이어야 한다: {self.max_orders_per_min}")
        if self.reentry_cooldown_bars < 0:
            raise ConfigError(
                f"reentry_cooldown_bars 는 0 이상이어야 한다: {self.reentry_cooldown_bars}"
            )
        if not isinstance(self.max_order_notional_usd, Decimal):
            raise ConfigError(
                "max_order_notional_usd 는 Decimal 이어야 한다: "
                f"{self.max_order_notional_usd!r} (돈이 되는 숫자, D-007)"
            )
        if self.max_order_notional_usd <= 0:
            raise ConfigError(
                f"max_order_notional_usd 는 0보다 커야 한다: {self.max_order_notional_usd}"
            )


# ======================================================================
# RiskManager — SPEC §5 규칙 8개의 검사 로직
# ======================================================================
#
# ## 매수 전용 규칙과 청산에도 적용되는 규칙
#
# | 규칙                | 매수 | 매도(청산) | 이유 |
# |---------------------|------|-----------|------|
# | 1 종목당 비중       | O    | X | 청산은 비중을 줄인다. 막으면 손절을 못 한다 |
# | 2 총 노출           | O    | X | 같은 이유 |
# | 3 일일 손실 한도    | O    | X | "신규 진입 전면 중단"(SPEC)이지 청산 금지가 아니다.
# |                     |      |   | 손실 한도에 걸린 날일수록 포지션을 줄일 수 있어야 한다 |
# | 4 분당 주문 수      | O    | O | 유량은 방향과 무관한 물리적 제약이다 (SPEC N6) |
# | 5 재진입 쿨다운     | O    | X | "재진입" 규칙이다. 청산은 진입이 아니다 |
# | 6 손절 필수         | O    | X | 손절가는 진입 신호의 속성이다 |
# | 7 킬스위치          | O    | X | SPEC N7: "신규 진입 중단, 기존 포지션은 설정에 따라
# |                     |      |   | 청산/유지". 청산까지 막으면 킬스위치가 위험을 늘린다 |
# | 8 1회 주문 금액     | O    | O | fat-finger 방지는 방향과 무관하다 |
#
# ## 일일 리셋 기준
#
# 실현손실은 미국 거래일이 아니라 **UTC 날짜**로 리셋한다. RiskManager 는
# core 라 캘린더를 모른다 (D-002). 캘린더를 주입하면 리셋 정확도는 오르지만
# 리스크 검사가 캘린더 데이터에 의존하게 된다. UTC 리셋은 실제 거래일과 최대
# 몇 시간 어긋날 뿐이고 어긋나는 방향이 보수적이다(한도가 더 오래 유지된다).


@dataclass(slots=True)
class _SymbolState:
    """심볼별 추적 상태."""

    last_exit_bar_index: int | None = None  # 마지막 청산이 일어난 봉 번호 (쿨다운용)


class RiskManager:
    """SPEC §5 의 8개 규칙을 AND 로 검사한다.

    `SignalPlanner` 의 `RiskChecker` 자리에 꽂힌다. BacktestEngine 과 LiveEngine 에
    **같은 인스턴스**가 들어가 대칭성이 유지된다.

    거부는 반드시 `RiskDecision.reject(rule, detail)` 로 돌아간다. 조용히 무시하지
    않는다 (D-006).
    """

    def __init__(
        self,
        limits: RiskLimits,
        *,
        kill_switch_file: Path | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._limits = limits
        self._kill_switch_file = kill_switch_file
        self._clock = clock if clock is not None else _utc_now

        self._daily_realized: Decimal = Decimal(0)
        self._daily_anchor: date | None = None
        self._order_times: deque[datetime] = deque()
        self._symbols: dict[str, _SymbolState] = {}
        self._bar_index = 0  # 쿨다운을 봉 단위로 세기 위한 카운터

    # ------------------------------------------------------------------
    # RiskChecker (SignalPlanner 가 부른다)
    # ------------------------------------------------------------------
    def check(self, signal: Signal, qty: Decimal, ctx: StrategyContext) -> RiskDecision:
        """AND 조건. 첫 거부에서 멈춘다.

        검사 순서는 "싸고 확실한 것 먼저"로 고정한다: 킬스위치(파일 존재) →
        일일한도 → 손절 유무(신호 속성) → 쿨다운 → 금액 → 비중 → 노출 → 유량.
        어차피 하나라도 걸리면 거부지만, 거부 **사유**가 결정적으로 같게 나오려면
        순서가 고정되어야 한다 (재현성).
        """
        now = self._clock()
        self._roll_day(now)
        is_entry = signal.side is Side.BUY

        # 7. 킬스위치 — 신규 진입만 중단 (SPEC N7: 기존 포지션은 청산 가능해야 한다)
        if is_entry and self._kill_switch_active():
            return RiskDecision.reject(
                "kill_switch", f"kill switch file exists: {self._kill_switch_file}"
            )

        # 3. 일일 실현손실 한도 — 당일 신규 진입 전면 중단 (청산은 허용)
        if is_entry:
            loss_limit = ctx.equity_usd * self._limits.daily_loss_limit_pct / Decimal(100)
            if self._daily_realized <= -loss_limit:
                return RiskDecision.reject(
                    "daily_loss_limit",
                    f"daily realized {self._daily_realized} breaches -{loss_limit} "
                    f"({self._limits.daily_loss_limit_pct}% of equity {ctx.equity_usd})",
                )

        # 6. 손절 필수 — 진입 신호의 속성
        if is_entry and self._limits.require_stop_loss and signal.stop_price is None:
            return RiskDecision.reject(
                "require_stop_loss", f"entry signal for {signal.symbol} has no stop_price"
            )

        # 5. 재진입 쿨다운
        if is_entry:
            state = self._symbols.get(signal.symbol)
            if state is not None and state.last_exit_bar_index is not None:
                elapsed = self._bar_index - state.last_exit_bar_index
                if elapsed < self._limits.reentry_cooldown_bars:
                    return RiskDecision.reject(
                        "reentry_cooldown",
                        f"{signal.symbol} exited {elapsed} bar(s) ago "
                        f"(cooldown {self._limits.reentry_cooldown_bars})",
                    )

        # 8. 1회 주문 최대 금액 — 축소가 아니라 거부 (D-006). 방향 무관.
        price = self._mark_price(signal.symbol, ctx)
        notional = qty * price
        if notional > self._limits.max_order_notional_usd:
            return RiskDecision.reject(
                "max_order_notional",
                f"order notional {notional} > limit {self._limits.max_order_notional_usd} "
                "(reject, never shrink: a shrunk order hides the sizing bug)",
            )

        # 1. 종목당 최대 비중 (매수 전용)
        if is_entry and ctx.equity_usd > 0:
            current = self._position_value(signal.symbol, ctx)
            weight_after = (current + notional) / ctx.equity_usd * Decimal(100)
            if weight_after > self._limits.max_position_pct:
                return RiskDecision.reject(
                    "max_position_pct",
                    f"{signal.symbol} weight would be {weight_after:.4f}% "
                    f"> limit {self._limits.max_position_pct}%",
                )

        # 2. 총 노출 (매수 전용)
        if is_entry and ctx.equity_usd > 0:
            gross_after = (self._gross_value(ctx) + notional) / ctx.equity_usd * Decimal(100)
            if gross_after > self._limits.max_gross_exposure_pct:
                return RiskDecision.reject(
                    "max_gross_exposure",
                    f"gross exposure would be {gross_after:.4f}% "
                    f"> limit {self._limits.max_gross_exposure_pct}%",
                )

        # 4. 분당 주문 수 — 방향 무관 (유량은 물리적 제약, SPEC N6)
        self._trim_order_window(now)
        if len(self._order_times) >= self._limits.max_orders_per_min:
            return RiskDecision.reject(
                "max_orders_per_min",
                f"{len(self._order_times)} approved orders in the last minute "
                f">= limit {self._limits.max_orders_per_min}",
            )

        # 통과. 여기서 기록해야 "승인된 주문"만 유량으로 세어진다.
        self._order_times.append(now)
        return RiskDecision.ok()

    # ------------------------------------------------------------------
    # 상태 갱신 (엔진이 부른다)
    # ------------------------------------------------------------------
    def on_fill(self, fill: Fill, *, realized_delta: Decimal = Decimal(0)) -> None:
        """체결 반영. `realized_delta` 는 이 체결로 생긴 실현손익(수수료 포함).

        Portfolio 가 계산한 값을 받는다. 여기서 다시 계산하면 손익 산식이 두 벌이
        된다 (`BacktestResult.realized_pnl` 을 한 벌로 유지한 것과 같은 이유).
        """
        self._roll_day(self._clock())
        self._daily_realized += realized_delta
        if fill.side is Side.SELL:
            self._symbols.setdefault(
                fill.symbol, _SymbolState()
            ).last_exit_bar_index = self._bar_index

    def on_bar(self) -> None:
        """봉이 하나 마감될 때마다 엔진이 부른다. 쿨다운의 시간축이다."""
        self._bar_index += 1

    def is_halted(self, equity: Decimal) -> bool:
        """신규 진입이 전면 중단된 상태인지 (킬스위치 또는 일일 한도)."""
        if self._kill_switch_active():
            return True
        self._roll_day(self._clock())
        loss_limit = equity * self._limits.daily_loss_limit_pct / Decimal(100)
        return self._daily_realized <= -loss_limit

    @property
    def daily_realized(self) -> Decimal:
        return self._daily_realized

    # ------------------------------------------------------------------
    def _kill_switch_active(self) -> bool:
        return self._kill_switch_file is not None and self._kill_switch_file.exists()

    def _roll_day(self, now: datetime) -> None:
        """UTC 날짜가 바뀌면 일일 누적을 리셋한다."""
        today = now.date()
        if self._daily_anchor != today:
            self._daily_anchor = today
            self._daily_realized = Decimal(0)

    def _trim_order_window(self, now: datetime) -> None:
        cutoff = now - timedelta(seconds=60)
        while self._order_times and self._order_times[0] <= cutoff:
            self._order_times.popleft()

    def _mark_price(self, symbol: str, ctx: StrategyContext) -> Decimal:
        """주문 금액 계산용 기준가. 현재 봉 종가 → 평단 순으로 찾는다."""
        bar = ctx.current_bar
        if bar is not None and bar.symbol == symbol:
            return bar.close
        position = ctx.positions.get(symbol)
        if position is not None:
            return position.avg_price
        raise ValidationError(f"no mark price available for {symbol}")

    def _position_value(self, symbol: str, ctx: StrategyContext) -> Decimal:
        position = ctx.positions.get(symbol)
        if position is None:
            return Decimal(0)
        return position.qty * self._mark_price(symbol, ctx)

    def _gross_value(self, ctx: StrategyContext) -> Decimal:
        # sorted() 로 순회를 결정적으로 만든다 (재현성).
        total = Decimal(0)
        for symbol, position in sorted(ctx.positions.items()):
            if ctx.current_bar is not None and ctx.current_bar.symbol == symbol:
                price = ctx.current_bar.close
            else:
                price = position.avg_price
            total += position.qty * price
        return total


def _utc_now() -> datetime:
    return datetime.now(UTC)
