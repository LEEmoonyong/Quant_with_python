"""캔들패턴 반전 전략 — `CandlestickSet` 을 실제로 쓰는 첫 전략 (D-015).

TA-Lib 의 `CDL*` 패턴 여러 개를 **합산 점수**로 보고, 추세 필터를 통과할 때만
신호를 낸다.

## 왜 패턴 하나로 매매하지 않는가

`CDLHAMMER` 하나만 보면 상승장 한복판의 망치에도 산다. 캔들패턴은 원래 "그
자리가 어디인가"와 함께 읽는 것이다. 그래서:

- **강세 패턴 점수 합 > 0** 이고 **종가 < SMA** (눌린 자리) → BUY
- **약세 패턴 점수 합 < 0** 이고 **종가 > SMA** (뻗은 자리) → SELL

패턴을 여러 개 합산하는 이유는 하나가 놓치는 형태를 다른 하나가 잡기 때문이고,
`±100`(일부 `±200`) 점수를 그대로 더하면 **여러 패턴이 동시에 뜬 봉이 더 큰
점수**를 갖는다 — 그게 우연일 확률이 낮다.

## TA-Lib 이 필수다

`CandlestickSet` 은 numpy 짝이 없는 선택 포트다 (D-015). 이 전략은
`ctx.require_candles()` 로 꺼내며, 미설치면 **시끄럽게 실패한다** — 조용히
신호를 안 내면 전략이 틀렸는지 라이브러리가 없는지 구분할 수 없다.
설치: `uv sync --extra talib`
"""

from collections.abc import Mapping
from decimal import Decimal
from math import isnan
from typing import ClassVar

from qus.core.errors import StrategyError
from qus.core.models import Bar, Side, Signal, Timeframe
from qus.core.strategy.base import ParamSpec, Strategy
from qus.core.strategy.context import StrategyContext

#: 기본 패턴 묶음. 반전형 위주로, 강세/약세 양방향을 내는 것들을 골랐다.
#: (TA-Lib 은 같은 함수가 상황에 따라 +100/-100 을 모두 낸다.)
_DEFAULT_PATTERNS = "CDLENGULFING,CDLHAMMER,CDLSHOOTINGSTAR,CDLMORNINGSTAR,CDLEVENINGSTAR,CDLHARAMI"


class CandleReversal(Strategy):
    """캔들 반전 패턴 + 이동평균 위치 필터."""

    name: ClassVar[str] = "candle_reversal"

    param_specs: ClassVar[tuple[ParamSpec, ...]] = (
        # 쉼표로 구분한 CDL* 이름들. YAML/CLI 에서 문자열로 주기 쉽게 str 이다.
        ParamSpec("patterns", str, default=_DEFAULT_PATTERNS),
        ParamSpec("trend_period", int, default=20),
        # 합산 점수의 최소 절대값. 100 이면 패턴 하나로도 충분, 200 이면 둘 이상.
        ParamSpec("min_score", int, default=100),
        ParamSpec("stop_pct", Decimal, default=Decimal("0.05")),
    )

    def __init__(
        self,
        params: Mapping[str, object] | None = None,
        timeframe: Timeframe = Timeframe.D1,
    ) -> None:
        super().__init__(params, timeframe)
        raw = self.param_str("patterns")
        self.patterns = [p.strip().upper() for p in raw.split(",") if p.strip()]
        self.trend_period = self.param_int("trend_period")
        self.min_score = self.param_int("min_score")
        self.stop_pct = self.param_decimal("stop_pct")

        if not self.patterns:
            raise StrategyError("patterns 가 비어 있다 (예: CDLENGULFING,CDLHAMMER)")
        for name in self.patterns:
            if not name.startswith("CDL"):
                raise StrategyError(f"캔들패턴 이름이 아니다: {name!r} (CDL 로 시작해야 한다)")
        if self.trend_period < 2:
            raise StrategyError(f"trend_period 는 2 이상이어야 한다: {self.trend_period}")
        if self.min_score < 1:
            raise StrategyError(f"min_score 는 1 이상이어야 한다: {self.min_score}")
        if not Decimal(0) < self.stop_pct < Decimal(1):
            raise StrategyError(f"stop_pct 는 0 초과 1 미만이어야 한다: {self.stop_pct}")

    def compute_warmup(self) -> int:
        """추세 이평 + 패턴이 필요로 하는 여유.

        `CDL*` 마다 필요한 봉 수가 다르고(1~5봉) 포트가 그 값을 노출하지 않는다.
        가장 긴 패턴(5봉)에 여유를 더해 10봉을 잡는다 — 부족하면 패턴이 0 만
        내므로 조용히 신호가 없어진다.
        """
        return self.param_int("trend_period") + 10

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        candles = ctx.require_candles()  # 미설치면 여기서 시끄럽게 실패한다

        closes = ctx.closes()
        opens, highs, lows = ctx.opens(), ctx.highs(), ctx.lows()

        score = 0
        hits: list[str] = []
        for name in self.patterns:
            values = candles.pattern(name, opens, highs, lows, closes)
            if not values:
                continue
            latest = values[-1]
            if latest:
                score += latest
                hits.append(f"{name}{latest:+d}")

        if abs(score) < self.min_score:
            return []

        trend = ctx.indicators.sma(closes, self.trend_period)
        if not trend or isnan(trend[-1]):
            return []
        # 종가(Decimal)와 이평(float)을 캐스팅 없이 비교한다 (D-007).
        below_trend = closes[-1] < trend[-1]

        if score > 0 and below_trend:
            return [self._signal(bar, Side.BUY, f"bullish {'+'.join(hits)} below SMA")]
        if score < 0 and not below_trend:
            return [self._signal(bar, Side.SELL, f"bearish {'+'.join(hits)} above SMA")]
        return []

    def _signal(self, bar: Bar, side: Side, reason: str) -> Signal:
        return Signal(
            symbol=bar.symbol,
            side=side,
            strength=1.0,
            reason=f"{reason} (trend={self.trend_period})",
            stop_price=self.stop_from_pct(side, bar.close, self.stop_pct),
        )
