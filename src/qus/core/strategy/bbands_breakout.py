"""볼린저 밴드 **돌파** 전략 — `bollinger_reversion` 의 반대편.

같은 지표로 정반대 논리를 쓴다:

| 전략 | 하단 이탈 | 상단 이탈 | 가정 |
|---|---|---|---|
| `bollinger_reversion` | BUY (되돌림) | SELL | 밴드 밖은 과열 → 평균회귀 |
| `bbands_breakout` (여기) | — | **BUY** (추세) | 밴드 밖은 추세 시작 |

**둘 다 두는 것이 의도다.** 어느 쪽이 맞는지는 종목·기간마다 다르고, 그걸
백테스트로 비교하라고 만든 시스템이다. 하나만 두면 비교 대상이 없다.

## 청산은 중심선

상단 돌파로 들어가서 상단 재이탈을 기다리면 다시 못 나올 수 있다. 중심선(SMA)
하향 이탈을 청산으로 삼아 추세가 꺾이면 빠진다.
"""

from collections.abc import Mapping
from decimal import Decimal
from math import isnan
from typing import ClassVar

from qus.core.errors import StrategyError
from qus.core.models import Bar, Side, Signal, Timeframe
from qus.core.strategy.base import ParamSpec, Strategy
from qus.core.strategy.context import StrategyContext


class BbandsBreakout(Strategy):
    """상단 밴드 돌파 매수, 중심선 이탈 청산."""

    name: ClassVar[str] = "bbands_breakout"

    param_specs: ClassVar[tuple[ParamSpec, ...]] = (
        ParamSpec("period", int, default=20),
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
        return self.param_int("period") + 1

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        closes = ctx.closes()
        upper, middle, _ = ctx.indicators.bbands(closes, self.period, self.nbdev, self.nbdev)
        if len(closes) < 2:
            return []

        # 종가(Decimal)와 밴드(float)를 캐스팅 없이 비교한다 (D-007, bollinger_reversion 참고).
        prev_close, cur_close = closes[-2], closes[-1]
        prev_up, cur_up = upper[-2], upper[-1]
        prev_mid, cur_mid = middle[-2], middle[-1]
        if isnan(prev_up) or isnan(cur_up) or isnan(prev_mid) or isnan(cur_mid):
            return []

        if prev_close <= prev_up and cur_close > cur_up:
            return [self._signal(bar, Side.BUY, "close broke above upper band")]
        if prev_close >= prev_mid and cur_close < cur_mid:
            return [self._signal(bar, Side.SELL, "close fell below middle band")]
        return []

    def _signal(self, bar: Bar, side: Side, reason: str) -> Signal:
        return Signal(
            symbol=bar.symbol,
            side=side,
            strength=1.0,
            reason=f"{reason} period={self.period} nbdev={self.nbdev}",
            stop_price=self.stop_from_pct(side, bar.close, self.stop_pct),
        )
