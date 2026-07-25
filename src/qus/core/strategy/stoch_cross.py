"""스토캐스틱 %K/%D 교차 전략.

과매도 구간에서 `%K` 가 `%D` 를 **상향 돌파한 봉에서** BUY, 과매수 구간에서
**하향 돌파한 봉에서** SELL 을 낸다.

## 왜 "구간 안에서의 교차"인가

`%K`/`%D` 교차만 보면 중립 구간(40~60)에서 잔교차가 끝없이 난다. 반대로 "지금
과매도"만 보면 바닥에 머무는 내내 매 봉 BUY 다. 둘을 **동시에** 요구해야
"눌린 자리에서 방향이 돌아선 그 봉"이 된다 — `SmaCross`·`RsiReversion` 과 같은
'그 봉에서만' 원칙이다.

`stoch` 은 두 출력의 첫 유효 인덱스가 같다(`slow_d` 기준). numpy·talib 양쪽에서
그 규약이 맞춰져 있으므로(D-015 표) 여기서는 신경 쓰지 않아도 된다.
"""

from collections.abc import Mapping
from decimal import Decimal
from typing import ClassVar

from qus.core.errors import StrategyError
from qus.core.models import Bar, Side, Signal, Timeframe
from qus.core.strategy.base import ParamSpec, Strategy, pair_at_end
from qus.core.strategy.context import StrategyContext


class StochCross(Strategy):
    """스토캐스틱 %K/%D 교차 (과매도·과매수 구간 안에서만)."""

    name: ClassVar[str] = "stoch_cross"

    param_specs: ClassVar[tuple[ParamSpec, ...]] = (
        ParamSpec("fastk", int, default=14),
        ParamSpec("slowk", int, default=3),
        ParamSpec("slowd", int, default=3),
        # 경계값은 지표와 비교하는 "판단에 쓰는 숫자"라 float 다 (D-007).
        ParamSpec("oversold", float, default=20.0),
        ParamSpec("overbought", float, default=80.0),
        ParamSpec("stop_pct", Decimal, default=Decimal("0.05")),
    )

    def __init__(
        self,
        params: Mapping[str, object] | None = None,
        timeframe: Timeframe = Timeframe.D1,
    ) -> None:
        super().__init__(params, timeframe)
        self.fastk = self.param_int("fastk")
        self.slowk = self.param_int("slowk")
        self.slowd = self.param_int("slowd")
        self.oversold = self.param_float("oversold")
        self.overbought = self.param_float("overbought")
        self.stop_pct = self.param_decimal("stop_pct")

        if self.fastk < 2:
            raise StrategyError(f"fastk 는 2 이상이어야 한다: {self.fastk}")
        if self.slowk < 1 or self.slowd < 1:
            raise StrategyError(
                f"slowk·slowd 는 1 이상이어야 한다: slowk={self.slowk} slowd={self.slowd}"
            )
        if not 0 < self.oversold < 100:
            raise StrategyError(f"oversold 는 0 초과 100 미만이어야 한다: {self.oversold}")
        if not 0 < self.overbought < 100:
            raise StrategyError(f"overbought 는 0 초과 100 미만이어야 한다: {self.overbought}")
        if self.oversold >= self.overbought:
            raise StrategyError(
                f"oversold 는 overbought 보다 작아야 한다: "
                f"oversold={self.oversold} overbought={self.overbought}"
            )
        if not Decimal(0) < self.stop_pct < Decimal(1):
            raise StrategyError(f"stop_pct 는 0 초과 1 미만이어야 한다: {self.stop_pct}")

    def compute_warmup(self) -> int:
        """TA-Lib 의 stoch 워밍업 `(fastk-1)+(slowk-1)+(slowd-1)` + 교차 판정용 2봉."""
        return (
            (self.param_int("fastk") - 1)
            + (self.param_int("slowk") - 1)
            + (self.param_int("slowd") - 1)
            + 2
        )

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        slow_k, slow_d = ctx.indicators.stoch(
            ctx.highs(), ctx.lows(), ctx.closes(), self.fastk, self.slowk, self.slowd
        )
        k_pair = pair_at_end(slow_k)
        d_pair = pair_at_end(slow_d)
        if k_pair is None or d_pair is None:
            return []

        prev_diff = k_pair[0] - d_pair[0]
        cur_diff = k_pair[1] - d_pair[1]

        # 교차 시점의 %K 위치로 구간을 판정한다. 교차 직전 값을 쓰면
        # 경계에 걸친 봉에서 신호가 하루 밀린다.
        if prev_diff <= 0 < cur_diff and k_pair[1] < self.oversold:
            return [self._signal(bar, Side.BUY, "stoch %K crossed above %D in oversold")]
        if prev_diff >= 0 > cur_diff and k_pair[1] > self.overbought:
            return [self._signal(bar, Side.SELL, "stoch %K crossed below %D in overbought")]
        return []

    def _signal(self, bar: Bar, side: Side, reason: str) -> Signal:
        return Signal(
            symbol=bar.symbol,
            side=side,
            strength=1.0,
            reason=f"{reason} ({self.fastk},{self.slowk},{self.slowd})",
            stop_price=self.stop_from_pct(side, bar.close, self.stop_pct),
        )
