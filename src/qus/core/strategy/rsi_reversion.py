"""RSI 평균회귀 전략.

RSI 가 과매도선을 **하향 돌파한 봉에서** BUY, 과매수선을 **상향 돌파한 봉에서**
SELL 을 낸다. SmaCross 와 같은 이유로 "지금 30 아래"가 아니라 "직전에는 위였는데
지금 아래"를 본다. 전자로 만들면 과매도 구간에 머무는 내내 매 봉 BUY 가 나간다.
"""

from collections.abc import Mapping
from decimal import Decimal
from typing import ClassVar

from qus.core.errors import StrategyError
from qus.core.models import Bar, Side, Signal, Timeframe
from qus.core.strategy.base import ParamSpec, Strategy, pair_at_end
from qus.core.strategy.context import StrategyContext


class RsiReversion(Strategy):
    """RSI 과매도/과매수 반전."""

    name: ClassVar[str] = "rsi_reversion"

    param_specs: ClassVar[tuple[ParamSpec, ...]] = (
        ParamSpec("period", int, default=14),
        # 경계값은 지표와 비교하는 "판단에 쓰는 숫자"라 float 다 (D-007).
        ParamSpec("oversold", float, default=30.0),
        ParamSpec("overbought", float, default=70.0),
        ParamSpec("stop_pct", Decimal, default=Decimal("0.05")),
    )

    def __init__(
        self,
        params: Mapping[str, object] | None = None,
        timeframe: Timeframe = Timeframe.D1,
    ) -> None:
        super().__init__(params, timeframe)
        self.period = self.param_int("period")
        self.oversold = self.param_float("oversold")
        self.overbought = self.param_float("overbought")
        self.stop_pct = self.param_decimal("stop_pct")

        if self.period < 2:
            raise StrategyError(f"period 는 2 이상이어야 한다: {self.period}")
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
        """RSI 기간 + 1. +1 은 돌파 판정에 필요한 직전 봉 몫이다."""
        return self.param_int("period") + 1

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        line = pair_at_end(ctx.indicators.rsi(ctx.closes(), self.period))
        if line is None:
            return []
        prev, cur = line

        if prev >= self.oversold > cur:
            return [self._signal(bar, Side.BUY, "rsi entered oversold")]
        if prev <= self.overbought < cur:
            return [self._signal(bar, Side.SELL, "rsi entered overbought")]
        return []

    def _signal(self, bar: Bar, side: Side, reason: str) -> Signal:
        return Signal(
            symbol=bar.symbol,
            side=side,
            strength=1.0,
            reason=f"{reason} period={self.period}",
            stop_price=self.stop_from_pct(side, bar.close, self.stop_pct),
        )
