"""볼린저 밴드 평균회귀 전략.

종가가 하단 밴드를 **하향 돌파한 봉에서** BUY, 상단 밴드를 **상향 돌파한 봉에서**
SELL 을 낸다. `SmaCross`·`RsiReversion` 과 같은 이유로 "지금 밴드 밖"이 아니라
"직전에는 안이었는데 지금 밖"을 본다 — 전자로 만들면 밴드를 벗어나 걷는 내내
매 봉 신호가 나간다.

## 밴드값(float)을 주문 가격으로 쓰지 않는다

`bbands` 는 `float` 를 돌려준다. 손절가는 `stop_from_pct` 가 `bar.close`(Decimal)
에서 만든다. "하단 밴드에 손절" 같은 로직이 필요해지면 D-007 이 정한 대로
`Decimal(str(band))` 를 명시적으로 거쳐야 한다.
"""

from collections.abc import Mapping
from decimal import Decimal
from math import isnan
from typing import ClassVar

from qus.core.errors import StrategyError
from qus.core.models import Bar, Side, Signal, Timeframe
from qus.core.strategy.base import ParamSpec, Strategy
from qus.core.strategy.context import StrategyContext


class BollingerReversion(Strategy):
    """볼린저 밴드 이탈 → 평균회귀."""

    name: ClassVar[str] = "bollinger_reversion"

    param_specs: ClassVar[tuple[ParamSpec, ...]] = (
        ParamSpec("period", int, default=20),
        # 밴드 폭 배수. 지표와 함께 쓰는 "판단에 쓰는 숫자"라 float 다 (D-007).
        ParamSpec("nbdev", float, default=2.0),
        ParamSpec("stop_pct", Decimal, default=Decimal("0.05")),
    )

    def __init__(
        self,
        params: Mapping[str, object] | None = None,
        timeframe: Timeframe = Timeframe.D1,
    ) -> None:
        super().__init__(params, timeframe)
        self.period = self.param_int("period")
        self.nbdev = self.param_float("nbdev")
        self.stop_pct = self.param_decimal("stop_pct")

        if self.period < 2:
            raise StrategyError(f"period 는 2 이상이어야 한다: {self.period}")
        if self.nbdev <= 0:
            raise StrategyError(f"nbdev 는 0 보다 커야 한다: {self.nbdev}")
        if not Decimal(0) < self.stop_pct < Decimal(1):
            raise StrategyError(f"stop_pct 는 0 초과 1 미만이어야 한다: {self.stop_pct}")

    def compute_warmup(self) -> int:
        """밴드 기간 + 1. +1 은 돌파 판정에 필요한 직전 봉 몫이다."""
        return self.param_int("period") + 1

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        closes = ctx.closes()
        upper, _, lower = ctx.indicators.bbands(closes, self.period, self.nbdev, self.nbdev)
        if len(closes) < 2:
            return []

        # 직전/현재 두 봉의 종가와 밴드를 함께 본다. 워밍업 구간(NaN)이면 신호 없음.
        #
        # 종가(Decimal)와 밴드(float)를 **캐스팅 없이 그대로 비교한다.** 파이썬은
        # Decimal↔float 비교를 정확하게(값 기준으로) 수행하므로 `float(close)` 가
        # 필요 없고, core 에서 float() 캐스팅을 하지 않아야 한다는 D-007 도 지켜진다.
        # (산술은 TypeError 지만 비교는 허용된다. 여기서 하는 것은 비교뿐이다.)
        prev_close, cur_close = closes[-2], closes[-1]
        prev_up, cur_up = upper[-2], upper[-1]
        prev_low, cur_low = lower[-2], lower[-1]
        if isnan(prev_up) or isnan(cur_up) or isnan(prev_low) or isnan(cur_low):
            return []

        if prev_close >= prev_low and cur_close < cur_low:
            return [self._signal(bar, Side.BUY, "close broke below lower band")]
        if prev_close <= prev_up and cur_close > cur_up:
            return [self._signal(bar, Side.SELL, "close broke above upper band")]
        return []

    def _signal(self, bar: Bar, side: Side, reason: str) -> Signal:
        return Signal(
            symbol=bar.symbol,
            side=side,
            strength=1.0,
            reason=f"{reason} period={self.period} nbdev={self.nbdev}",
            stop_price=self.stop_from_pct(side, bar.close, self.stop_pct),
        )
