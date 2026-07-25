"""Phase 4-1 이후 추가된 전략들 — stoch_cross · adx_trend · bbands_breakout · candle_reversal.

기존 전략 테스트와 같은 관심사다: **조건이 성립한 그 봉에서만** 신호가 나는가.
지표는 `ScriptedIndicators` 로 고정해 "지표가 이렇게 움직이면 어떤 신호를 내는가"만 본다.
"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from qus.core.errors import StrategyError
from qus.core.models import Bar, Side, Timeframe
from qus.core.strategy.adx_trend import AdxTrend
from qus.core.strategy.bbands_breakout import BbandsBreakout
from qus.core.strategy.candle_reversal import CandleReversal
from qus.core.strategy.context import StrategyContext
from qus.core.strategy.stoch_cross import StochCross
from tests.fakes.scripted_indicators import NAN, ScriptedIndicators

D = Decimal


def bar(i: int, close: str | None = None, *, is_final: bool = True) -> Bar:
    price = D(close) if close is not None else D(100 + i)
    return Bar(
        symbol="AAPL",
        ts=datetime(2026, 7, 1, tzinfo=UTC).replace(day=min(i + 1, 28)),
        tf=Timeframe.D1,
        open=price,
        high=price + D("1"),
        low=price - D("1"),
        close=price,
        volume=D("1000"),
    )


def ctx(n: int, ind: ScriptedIndicators, candles: object | None = None) -> StrategyContext:
    history = [bar(i) for i in range(n)]
    return StrategyContext(
        now=history[-1].ts,
        history=history,
        positions={},
        equity_usd=D("10000"),
        cash_usd=D("10000"),
        indicators=ind,  # type: ignore[arg-type]
        params={},
        candles=candles,  # type: ignore[arg-type]
    )


# ----------------------------------------------------------------------
# StochCross
# ----------------------------------------------------------------------
FK, SK, SD = 5, 3, 3
STOCH_KEY = (FK, SK, SD)


def stoch_ind(k: list[float], d: list[float]) -> ScriptedIndicators:
    return ScriptedIndicators(stoch={STOCH_KEY: (k, d)})


def stoch_strategy(**params: object) -> StochCross:
    base: dict[str, object] = {"fastk": FK, "slowk": SK, "slowd": SD}
    base.update(params)
    return StochCross(params=base, timeframe=Timeframe.D1)


def test_과매도에서_상향교차하면_매수():
    #                 ... 직전, 현재
    k = [NAN] * 10 + [10.0, 15.0]  # %K 가 %D 를 넘어섬, 그리고 15 < 20(과매도)
    d = [NAN] * 10 + [12.0, 12.0]
    signals = stoch_strategy().on_bar(bar(11), ctx(12, stoch_ind(k, d)))
    assert len(signals) == 1
    assert signals[0].side is Side.BUY


def test_과매수에서_하향교차하면_매도():
    k = [NAN] * 10 + [90.0, 85.0]
    d = [NAN] * 10 + [88.0, 88.0]
    signals = stoch_strategy().on_bar(bar(11), ctx(12, stoch_ind(k, d)))
    assert len(signals) == 1
    assert signals[0].side is Side.SELL


def test_중립구간_교차는_무시한다():
    """★ 교차만 보면 40~60 구간에서 잔신호가 끝없이 난다."""
    k = [NAN] * 10 + [45.0, 55.0]  # 교차는 맞지만 과매도가 아니다
    d = [NAN] * 10 + [50.0, 50.0]
    assert stoch_strategy().on_bar(bar(11), ctx(12, stoch_ind(k, d))) == []


def test_과매도에_머물기만_하면_신호가_없다():
    """교차 없이 바닥에 있는 것만으로는 사지 않는다."""
    k = [NAN] * 10 + [10.0, 12.0]
    d = [NAN] * 10 + [15.0, 15.0]  # %K 가 계속 아래 — 교차 없음
    assert stoch_strategy().on_bar(bar(11), ctx(12, stoch_ind(k, d))) == []


@pytest.mark.parametrize(
    ("params", "msg"),
    [
        ({"fastk": 1}, "fastk"),
        ({"slowk": 0}, "slowk"),
        ({"oversold": 90.0, "overbought": 10.0}, "oversold"),
        ({"stop_pct": D("1")}, "stop_pct"),
    ],
)
def test_stoch_잘못된_파라미터(params, msg):
    with pytest.raises(StrategyError, match=msg):
        stoch_strategy(**params)


# ----------------------------------------------------------------------
# AdxTrend
# ----------------------------------------------------------------------
def adx_ind(fast: list[float], slow: list[float], adx: list[float]) -> ScriptedIndicators:
    return ScriptedIndicators(sma={3: fast, 6: slow}, adx={14: adx})


def adx_strategy(**params: object) -> AdxTrend:
    base: dict[str, object] = {"fast": 3, "slow": 6, "adx_period": 14, "adx_min": 25.0}
    base.update(params)
    return AdxTrend(params=base, timeframe=Timeframe.D1)


def test_추세가_강하면_골든크로스를_받는다():
    n = 30
    fast = [NAN] * (n - 2) + [99.0, 101.0]
    slow = [NAN] * (n - 2) + [100.0, 100.0]
    adx = [NAN] * (n - 1) + [30.0]  # 25 이상
    signals = adx_strategy().on_bar(bar(n - 1), ctx(n, adx_ind(fast, slow, adx)))
    assert len(signals) == 1
    assert signals[0].side is Side.BUY


def test_추세가_약하면_골든크로스를_무시한다():
    """★ ADX 문지기. 횡보장 교차를 거른다."""
    n = 30
    fast = [NAN] * (n - 2) + [99.0, 101.0]
    slow = [NAN] * (n - 2) + [100.0, 100.0]
    adx = [NAN] * (n - 1) + [10.0]  # 약하다
    assert adx_strategy().on_bar(bar(n - 1), ctx(n, adx_ind(fast, slow, adx))) == []


def test_청산에는_ADX_를_묻지_않는다():
    """추세가 죽어 ADX 가 떨어진 구간에서 못 나오면 안 된다."""
    n = 30
    fast = [NAN] * (n - 2) + [101.0, 99.0]
    slow = [NAN] * (n - 2) + [100.0, 100.0]
    adx = [NAN] * (n - 1) + [5.0]  # 아주 약해도 매도는 나간다
    signals = adx_strategy().on_bar(bar(n - 1), ctx(n, adx_ind(fast, slow, adx)))
    assert len(signals) == 1
    assert signals[0].side is Side.SELL


def test_adx_워밍업은_이평과_ADX_중_긴_쪽():
    """ADX 첫 유효 인덱스는 2*period-1 이라 기간이 같아도 이평보다 늦다."""
    s = adx_strategy(fast=3, slow=6, adx_period=14)
    assert s.warmup_bars == 28  # max(6+1, 2*14)


# ----------------------------------------------------------------------
# BbandsBreakout
# ----------------------------------------------------------------------
BB_PERIOD = 3


def bb_ind(upper: list[float], middle: list[float]) -> ScriptedIndicators:
    lower = [0.0] * len(upper)
    return ScriptedIndicators(bbands={BB_PERIOD: (upper, middle, lower)})


def bb_strategy(**params: object) -> BbandsBreakout:
    base: dict[str, object] = {"period": BB_PERIOD, "nbdev": 2.0}
    base.update(params)
    return BbandsBreakout(params=base, timeframe=Timeframe.D1)


def test_상단_돌파에서_매수():
    """reversion 과 정반대다 — 같은 이탈에서 산다."""
    # bar(4) close=104, bar(3) close=103
    upper = [NAN, NAN, 200.0, 200.0, 103.5]
    middle = [NAN, NAN, 50.0, 50.0, 50.0]
    signals = bb_strategy().on_bar(bar(4), ctx(5, bb_ind(upper, middle)))
    assert len(signals) == 1
    assert signals[0].side is Side.BUY


def test_중심선_하향_이탈에서_매도():
    upper = [NAN, NAN, 500.0, 500.0, 500.0]
    middle = [NAN, NAN, 50.0, 102.0, 104.5]  # bar4 close=104 < 104.5, bar3 close=103 >= 102
    signals = bb_strategy().on_bar(bar(4), ctx(5, bb_ind(upper, middle)))
    assert len(signals) == 1
    assert signals[0].side is Side.SELL


def test_밴드_안에서는_신호가_없다():
    upper = [NAN, NAN, 500.0, 500.0, 500.0]
    middle = [NAN, NAN, 50.0, 50.0, 50.0]
    assert bb_strategy().on_bar(bar(4), ctx(5, bb_ind(upper, middle))) == []


# ----------------------------------------------------------------------
# CandleReversal
# ----------------------------------------------------------------------
class FakeCandles:
    """패턴 이름 → 마지막 봉 점수."""

    def __init__(self, scores: dict[str, int]) -> None:
        self._scores = scores
        self.asked: list[str] = []

    def names(self) -> list[str]:
        return sorted(self._scores)

    def pattern(self, name, open_, high, low, close):  # noqa: ANN001, ANN201
        self.asked.append(name)
        return [0] * (len(close) - 1) + [self._scores.get(name, 0)]


def candle_ind(sma: list[float]) -> ScriptedIndicators:
    return ScriptedIndicators(sma={5: sma})


def candle_strategy(**params: object) -> CandleReversal:
    base: dict[str, object] = {"patterns": "CDLHAMMER,CDLENGULFING", "trend_period": 5}
    base.update(params)
    return CandleReversal(params=base, timeframe=Timeframe.D1)


def test_강세패턴이_이평_아래에서_뜨면_매수():
    n = 20
    sma = [NAN] * (n - 1) + [500.0]  # 종가(119)가 이평 아래
    candles = FakeCandles({"CDLHAMMER": 100})
    signals = candle_strategy().on_bar(bar(n - 1), ctx(n, candle_ind(sma), candles))
    assert len(signals) == 1
    assert signals[0].side is Side.BUY
    assert "CDLHAMMER" in signals[0].reason


def test_강세패턴이어도_이평_위면_신호가_없다():
    """★ 패턴만 보면 상승장 한복판의 망치에도 산다."""
    n = 20
    sma = [NAN] * (n - 1) + [1.0]  # 종가가 이평 위
    candles = FakeCandles({"CDLHAMMER": 100})
    assert candle_strategy().on_bar(bar(n - 1), ctx(n, candle_ind(sma), candles)) == []


def test_점수가_모자라면_신호가_없다():
    n = 20
    sma = [NAN] * (n - 1) + [500.0]
    candles = FakeCandles({"CDLHAMMER": 100})
    strat = candle_strategy(min_score=200)  # 패턴 둘 이상 요구
    assert strat.on_bar(bar(n - 1), ctx(n, candle_ind(sma), candles)) == []


def test_여러_패턴이_동시에_뜨면_점수가_합산된다():
    n = 20
    sma = [NAN] * (n - 1) + [500.0]
    candles = FakeCandles({"CDLHAMMER": 100, "CDLENGULFING": 100})
    strat = candle_strategy(min_score=200)
    signals = strat.on_bar(bar(n - 1), ctx(n, candle_ind(sma), candles))
    assert len(signals) == 1


def test_TA_Lib_이_없으면_시끄럽게_실패한다():
    """★ 조용히 신호를 안 내면 전략이 틀렸는지 라이브러리가 없는지 모른다 (D-015)."""
    n = 20
    sma = [NAN] * (n - 1) + [500.0]
    with pytest.raises(StrategyError, match="캔들패턴"):
        candle_strategy().on_bar(bar(n - 1), ctx(n, candle_ind(sma), candles=None))


def test_캔들패턴_이름_형식을_검증한다():
    with pytest.raises(StrategyError, match="CDL"):
        candle_strategy(patterns="HAMMER")


def test_빈_패턴_목록은_거부된다():
    with pytest.raises(StrategyError, match="patterns"):
        candle_strategy(patterns="  ")


# ----------------------------------------------------------------------
# 등록 확인
# ----------------------------------------------------------------------
def test_새_전략들이_CLI_에_등록돼_있다():
    from qus.cli import _STRATEGIES

    for name in ("stoch_cross", "adx_trend", "bbands_breakout", "candle_reversal"):
        assert name in _STRATEGIES, f"{name} 이 _STRATEGIES 에 없다"
