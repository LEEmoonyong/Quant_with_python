"""MACD 시그널선 교차 전략.

MACD 선이 시그널선을 **상향 돌파한 봉에서** BUY, 하향 돌파한 봉에서 SELL 을 낸다.
`SmaCross` 와 판정 구조가 같다(`pair_at_end` 로 직전/현재 두 값을 본다).

## 히스토그램을 쓰지 않는 이유

`histogram = macd - signal` 이므로 "히스토그램 부호 전환"과 "두 선의 교차"는 같은
사건이다. 다만 히스토그램의 부호만 보면 `0.0` 을 어느 쪽으로 셀지(`>=` vs `>`)에
따라 경계 봉에서 신호가 하루 밀린다. 두 선을 직접 비교해 `SmaCross` 와 **같은
부등호 규약**을 쓰는 편이 일관적이다.
"""

from collections.abc import Mapping
from decimal import Decimal
from typing import ClassVar

from qus.core.errors import StrategyError
from qus.core.models import Bar, Side, Signal, Timeframe
from qus.core.strategy.base import ParamSpec, Strategy, pair_at_end
from qus.core.strategy.context import StrategyContext


class MacdCross(Strategy):
    """MACD / 시그널선 교차."""

    name: ClassVar[str] = "macd_cross"

    param_specs: ClassVar[tuple[ParamSpec, ...]] = (
        ParamSpec("fast", int, default=12),
        ParamSpec("slow", int, default=26),
        ParamSpec("signal", int, default=9),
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
        self.signal = self.param_int("signal")
        self.stop_pct = self.param_decimal("stop_pct")

        if self.fast < 2:
            raise StrategyError(f"fast 는 2 이상이어야 한다: {self.fast}")
        if self.signal < 1:
            raise StrategyError(f"signal 은 1 이상이어야 한다: {self.signal}")
        if self.fast >= self.slow:
            raise StrategyError(f"fast 는 slow 보다 작아야 한다: fast={self.fast} slow={self.slow}")
        if not Decimal(0) < self.stop_pct < Decimal(1):
            raise StrategyError(f"stop_pct 는 0 초과 1 미만이어야 한다: {self.stop_pct}")

    def compute_warmup(self) -> int:
        """TA-Lib 의 MACD 워밍업 `(slow-1)+(signal-1)` 에 교차 판정용 +2 를 더한다.

        +2 인 이유: 첫 유효 인덱스가 `(slow-1)+(signal-1)` 이므로 **두 개**의 유효한
        값(직전·현재)을 보려면 봉이 그 인덱스보다 하나 더 있어야 하고, 인덱스를
        개수로 바꾸며 +1 이 더 붙는다.
        """
        slow = self.param_int("slow")
        signal = self.param_int("signal")
        return (slow - 1) + (signal - 1) + 2

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        macd_line, signal_line, _ = ctx.indicators.macd(
            ctx.closes(), self.fast, self.slow, self.signal
        )
        macd_pair = pair_at_end(macd_line)
        signal_pair = pair_at_end(signal_line)
        if macd_pair is None or signal_pair is None:
            return []

        prev_diff = macd_pair[0] - signal_pair[0]
        cur_diff = macd_pair[1] - signal_pair[1]

        if prev_diff <= 0 < cur_diff:
            return [self._signal(bar, Side.BUY, "macd crossed above signal")]
        if prev_diff >= 0 > cur_diff:
            return [self._signal(bar, Side.SELL, "macd crossed below signal")]
        return []

    def _signal(self, bar: Bar, side: Side, reason: str) -> Signal:
        return Signal(
            symbol=bar.symbol,
            side=side,
            strength=1.0,
            reason=f"{reason} fast={self.fast} slow={self.slow} signal={self.signal}",
            stop_price=self.stop_from_pct(side, bar.close, self.stop_pct),
        )
