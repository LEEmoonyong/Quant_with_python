"""SMA 교차 전략.

빠른 이동평균이 느린 이동평균을 **상향 돌파한 봉에서** BUY, 하향 돌파한 봉에서
SELL 을 낸다. "지금 fast 가 slow 보다 높다"가 아니라 "직전에는 아니었는데 지금
그렇다"를 본다. 전자로 만들면 추세가 유지되는 내내 매 봉 신호가 나가고,
엔진은 그걸 매 봉 주문으로 바꾼다.
"""

from collections.abc import Mapping
from decimal import Decimal
from typing import ClassVar

from qus.core.errors import StrategyError
from qus.core.models import Bar, Side, Signal, Timeframe
from qus.core.strategy.base import ParamSpec, Strategy, pair_at_end
from qus.core.strategy.context import StrategyContext


class SmaCross(Strategy):
    """골든크로스 / 데드크로스."""

    name: ClassVar[str] = "sma_cross"

    param_specs: ClassVar[tuple[ParamSpec, ...]] = (
        ParamSpec("fast", int, default=10),
        ParamSpec("slow", int, default=30),
        # 손절은 고정 % 다. SPEC §5 규칙 6 이 손절 없는 전략의 실행을 거부한다.
        ParamSpec("stop_pct", Decimal, default=Decimal("0.05")),
    )

    def __init__(
        self,
        params: Mapping[str, object] | None = None,
        timeframe: Timeframe = Timeframe.D1,
    ) -> None:
        super().__init__(params, timeframe)
        self.fast = self.param_int("fast")
        self.slow = self.param_int("slow")
        self.stop_pct = self.param_decimal("stop_pct")

        if self.fast < 1:
            raise StrategyError(f"fast 는 1 이상이어야 한다: {self.fast}")
        if self.fast >= self.slow:
            raise StrategyError(f"fast 는 slow 보다 작아야 한다: fast={self.fast} slow={self.slow}")
        if not Decimal(0) < self.stop_pct < Decimal(1):
            raise StrategyError(f"stop_pct 는 0 초과 1 미만이어야 한다: {self.stop_pct}")

    def compute_warmup(self) -> int:
        """느린 이평 + 1.

        +1 인 이유: 교차를 판정하려면 **직전 봉의** 이평값도 필요하다.
        `slow` 개만 모으면 첫 값 하나뿐이라 교차를 볼 수 없다.
        """
        return self.param_int("slow") + 1

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        closes = ctx.closes()
        fast_line = pair_at_end(ctx.indicators.sma(closes, self.fast))
        slow_line = pair_at_end(ctx.indicators.sma(closes, self.slow))
        if fast_line is None or slow_line is None:
            return []

        prev_diff = fast_line[0] - slow_line[0]
        cur_diff = fast_line[1] - slow_line[1]

        if prev_diff <= 0 < cur_diff:
            return [self._signal(bar, Side.BUY, "golden cross")]
        if prev_diff >= 0 > cur_diff:
            return [self._signal(bar, Side.SELL, "dead cross")]
        return []

    def _signal(self, bar: Bar, side: Side, reason: str) -> Signal:
        return Signal(
            symbol=bar.symbol,
            side=side,
            strength=1.0,
            reason=f"{reason} fast={self.fast} slow={self.slow}",
            stop_price=self.stop_from_pct(side, bar.close, self.stop_pct),
        )
