"""ADX 추세강도 필터 + 이동평균 방향 전략.

**ADX 는 방향을 모른다.** 추세의 *세기*만 말한다(0~100). 그래서 ADX 하나로는
매매할 수 없고, 방향은 다른 것이 정해야 한다. 여기서는 이동평균 교차가 방향을
정하고 ADX 는 **문지기** 역할만 한다:

- `SMA(fast)` 가 `SMA(slow)` 를 상향 돌파 **그리고** `ADX >= threshold` → BUY
- 하향 돌파 → SELL (청산이므로 ADX 를 묻지 않는다)

## 왜 매도에는 ADX 를 안 거는가

ADX 가 약할 때 진입을 막는 것은 "횡보장에서 교차 신호를 거르자"는 뜻이다. 그런데
같은 조건을 청산에 걸면, 추세가 죽어 ADX 가 떨어진 구간에서 **빠져나오지 못한다.**
진입은 까다롭게, 청산은 관대하게가 맞다.

`+DI`/`-DI` 를 쓰지 않는 이유: `IndicatorSet` 이 `adx` 만 노출한다. DI 가 필요해지면
포트를 넓히고 numpy·talib 교차검증을 붙여야 한다(D-015 의 절차).
"""

from collections.abc import Mapping
from decimal import Decimal
from math import isnan
from typing import ClassVar

from qus.core.errors import StrategyError
from qus.core.models import Bar, Side, Signal, Timeframe
from qus.core.strategy.base import ParamSpec, Strategy, pair_at_end
from qus.core.strategy.context import StrategyContext


class AdxTrend(Strategy):
    """추세가 충분히 강할 때만 이동평균 교차를 받는다."""

    name: ClassVar[str] = "adx_trend"

    param_specs: ClassVar[tuple[ParamSpec, ...]] = (
        ParamSpec("fast", int, default=10),
        ParamSpec("slow", int, default=30),
        ParamSpec("adx_period", int, default=14),
        # ADX 25 는 관례적으로 "추세 있음"의 경계다.
        ParamSpec("adx_min", float, default=25.0),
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
        self.adx_period = self.param_int("adx_period")
        self.adx_min = self.param_float("adx_min")
        self.stop_pct = self.param_decimal("stop_pct")

        if self.fast < 1:
            raise StrategyError(f"fast 는 1 이상이어야 한다: {self.fast}")
        if self.fast >= self.slow:
            raise StrategyError(f"fast 는 slow 보다 작아야 한다: fast={self.fast} slow={self.slow}")
        if self.adx_period < 2:
            raise StrategyError(f"adx_period 는 2 이상이어야 한다: {self.adx_period}")
        if not 0 <= self.adx_min < 100:
            raise StrategyError(f"adx_min 은 0 이상 100 미만이어야 한다: {self.adx_min}")
        if not Decimal(0) < self.stop_pct < Decimal(1):
            raise StrategyError(f"stop_pct 는 0 초과 1 미만이어야 한다: {self.stop_pct}")

    def compute_warmup(self) -> int:
        """이평 교차와 ADX 중 **더 늦게 유효해지는 쪽**에 맞춘다.

        ADX 의 첫 유효 인덱스는 `2*period - 1` 이라 기간이 같아도 이평보다 늦다.
        짧은 쪽에 맞추면 ADX 가 NaN 인 구간에서 문지기가 사라진다.
        """
        ma_need = self.param_int("slow") + 1
        adx_need = 2 * self.param_int("adx_period")  # (2p-1) 인덱스 → p 개수는 +1
        return max(ma_need, adx_need)

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        closes = ctx.closes()
        fast_line = pair_at_end(ctx.indicators.sma(closes, self.fast))
        slow_line = pair_at_end(ctx.indicators.sma(closes, self.slow))
        if fast_line is None or slow_line is None:
            return []

        prev_diff = fast_line[0] - slow_line[0]
        cur_diff = fast_line[1] - slow_line[1]

        if prev_diff >= 0 > cur_diff:
            # 청산에는 ADX 를 묻지 않는다 (모듈 docstring).
            return [self._signal(bar, Side.SELL, "dead cross")]

        if prev_diff <= 0 < cur_diff:
            adx = ctx.indicators.adx(ctx.highs(), ctx.lows(), closes, self.adx_period)
            if not adx:
                return []
            current = adx[-1]
            if isnan(current) or current < self.adx_min:
                return []  # 추세가 약하다 — 교차를 무시한다
            return [self._signal(bar, Side.BUY, f"golden cross with ADX {current:.1f}")]
        return []

    def _signal(self, bar: Bar, side: Side, reason: str) -> Signal:
        return Signal(
            symbol=bar.symbol,
            side=side,
            strength=1.0,
            reason=f"{reason} fast={self.fast} slow={self.slow} adx>={self.adx_min}",
            stop_price=self.stop_from_pct(side, bar.close, self.stop_pct),
        )
