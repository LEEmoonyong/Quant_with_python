"""MacdCross 테스트.

`SmaCross` 와 판정 구조가 같다: **교차한 그 봉에서만** 신호가 난다.
"MACD 가 시그널선 위에 있다" 로 만들면 추세 내내 매 봉 신호가 나간다.
"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from qus.core.errors import StrategyError
from qus.core.models import Bar, Side, Timeframe
from qus.core.strategy.context import StrategyContext
from qus.core.strategy.macd_cross import MacdCross
from tests.fakes.scripted_indicators import NAN, ScriptedIndicators

D = Decimal

FAST, SLOW, SIGNAL = 2, 3, 2
KEY = (FAST, SLOW, SIGNAL)

#          bar:   0     1     2     3     4     5     6
MACD_LINE = [NAN, NAN, NAN, -1.0, 0.5, 1.5, -0.5]
SIG_LINE = [NAN, NAN, NAN, 0.0, 0.0, 1.0, 0.0]
HIST = [NAN, NAN, NAN, -1.0, 0.5, 0.5, -0.5]
# 상향 교차: bar4 (diff -1.0 → +0.5), 하향 교차: bar6 (diff +0.5 → -0.5)


def indicators() -> ScriptedIndicators:
    return ScriptedIndicators(macd={KEY: (MACD_LINE, SIG_LINE, HIST)})


def bar(i: int, *, is_final: bool = True) -> Bar:
    close = D(100 + i)
    return Bar(
        symbol="AAPL",
        ts=datetime(2026, 7, i + 1, tzinfo=UTC),
        tf=Timeframe.D1,
        open=close,
        high=close,
        low=close,
        close=close,
        volume=D("1000"),
        is_final=is_final,
    )


def ctx(n_bars: int) -> StrategyContext:
    history = [bar(i) for i in range(n_bars)]
    return StrategyContext(
        now=history[-1].ts if history else datetime(2026, 7, 1, tzinfo=UTC),
        history=history,
        positions={},
        equity_usd=D("10000"),
        cash_usd=D("10000"),
        indicators=indicators(),  # type: ignore[arg-type]
        params={},
    )


def strategy(**params: object) -> MacdCross:
    base: dict[str, object] = {"fast": FAST, "slow": SLOW, "signal": SIGNAL}
    base.update(params)
    return MacdCross(params=base, timeframe=Timeframe.D1)


# ----------------------------------------------------------------------
def test_상향교차에서_매수_신호가_난다():
    signals = strategy().on_bar(bar(4), ctx(5))
    assert len(signals) == 1
    assert signals[0].side is Side.BUY


def test_하향교차에서_매도_신호가_난다():
    signals = strategy().on_bar(bar(6), ctx(7))
    assert len(signals) == 1
    assert signals[0].side is Side.SELL


def test_교차하지_않은_봉에서는_신호가_없다():
    """bar5 는 MACD 가 시그널 위에 계속 있을 뿐 교차가 아니다."""
    assert strategy().on_bar(bar(5), ctx(6)) == []


def test_워밍업_구간에서는_신호가_없다():
    assert strategy().on_bar(bar(3), ctx(4)) == []


def test_손절가는_Decimal():
    signal = strategy().on_bar(bar(4), ctx(5))[0]
    assert isinstance(signal.stop_price, Decimal)


def test_워밍업은_talib_규약_더하기_2():
    """(slow-1)+(signal-1)+2 — 교차 판정에 유효값 두 개가 필요하다."""
    assert strategy(fast=12, slow=26, signal=9).warmup_bars == (26 - 1) + (9 - 1) + 2


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"fast": 26, "slow": 12}, "fast"),
        ({"fast": 1}, "fast"),
        ({"signal": 0}, "signal"),
        ({"stop_pct": Decimal("0")}, "stop_pct"),
    ],
)
def test_잘못된_파라미터는_거부된다(params, message):
    with pytest.raises(StrategyError, match=message):
        strategy(**params)


def test_미마감봉은_거부된다():
    with pytest.raises(StrategyError):
        strategy().on_bar(bar(4, is_final=False), ctx(5))
