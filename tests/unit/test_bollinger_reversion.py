"""BollingerReversion 테스트.

`SmaCross`·`RsiReversion` 과 같은 관심사다: **밴드를 벗어난 그 봉에서만** 신호가
나야 한다. 밴드 밖에 머무는 동안 매 봉 신호를 내면 안 된다.
"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from qus.core.errors import StrategyError
from qus.core.models import Bar, Side, Timeframe
from qus.core.strategy.bollinger_reversion import BollingerReversion
from qus.core.strategy.context import StrategyContext
from tests.fakes.scripted_indicators import NAN, ScriptedIndicators

D = Decimal

PERIOD = 3

# 종가는 bar(i) 가 100+i 로 만든다: 100,101,102,103,104,105,106,107
# 밴드를 그에 맞춰 짜서 이탈 시점을 손으로 지정한다.
#        bar:    0     1     2      3      4      5      6      7
UPPER = [NAN, NAN, 200.0, 200.0, 103.5, 200.0, 200.0, 106.5]
LOWER = [NAN, NAN, 0.0, 103.5, 0.0, 0.0, 0.0, 0.0]
MIDDLE = [NAN, NAN, 100.0, 100.0, 100.0, 100.0, 100.0, 100.0]
# 하단 이탈: bar3 (close=103 < lower=103.5, 직전 bar2 close=102 >= lower=0.0)
# 상단 이탈: bar4 (close=104 > upper=103.5, 직전 bar3 close=103 <= upper=200)
# bar5 는 어느 밴드도 넘지 않아 신호가 없다.


def indicators(
    upper: list[float] | None = None,
    lower: list[float] | None = None,
) -> ScriptedIndicators:
    return ScriptedIndicators(
        bbands={PERIOD: (upper or UPPER, MIDDLE, lower or LOWER)},
    )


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


def ctx(n_bars: int, ind: ScriptedIndicators | None = None) -> StrategyContext:
    history = [bar(i) for i in range(n_bars)]
    return StrategyContext(
        now=history[-1].ts if history else datetime(2026, 7, 1, tzinfo=UTC),
        history=history,
        positions={},
        equity_usd=D("10000"),
        cash_usd=D("10000"),
        indicators=ind or indicators(),  # type: ignore[arg-type]
        params={},
    )


def strategy(**params: object) -> BollingerReversion:
    base: dict[str, object] = {"period": PERIOD, "nbdev": 2.0}
    base.update(params)
    return BollingerReversion(params=base, timeframe=Timeframe.D1)


# ----------------------------------------------------------------------
def test_하단_이탈에서_매수_신호가_난다():
    strat = strategy()
    signals = strat.on_bar(bar(3), ctx(4))
    assert len(signals) == 1
    assert signals[0].side is Side.BUY
    assert signals[0].symbol == "AAPL"


def test_상단_이탈에서_매도_신호가_난다():
    strat = strategy()
    signals = strat.on_bar(bar(4), ctx(5))
    assert len(signals) == 1
    assert signals[0].side is Side.SELL


def test_밴드_안에서는_신호가_없다():
    strat = strategy()
    assert strat.on_bar(bar(5), ctx(6)) == []


def test_워밍업_구간에서는_신호가_없다():
    """밴드가 NaN 인 구간. 0.0 으로 대체하면 가짜 이탈이 나온다."""
    strat = strategy()
    # warmup=period+1=4 이므로 베이스 가드가 먼저 빈 리스트를 돌려준다.
    assert strat.on_bar(bar(2), ctx(3)) == []


def test_손절가는_Decimal_이고_진입가보다_낮다():
    strat = strategy()
    signal = strat.on_bar(bar(3), ctx(4))[0]
    assert isinstance(signal.stop_price, Decimal)
    assert signal.stop_price < bar(3).close


def test_워밍업은_period_더하기_1():
    assert strategy(period=20).warmup_bars == 21


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"period": 1}, "period"),
        ({"nbdev": 0.0}, "nbdev"),
        ({"nbdev": -1.0}, "nbdev"),
        ({"stop_pct": Decimal("0")}, "stop_pct"),
        ({"stop_pct": Decimal("1")}, "stop_pct"),
    ],
)
def test_잘못된_파라미터는_거부된다(params, message):
    with pytest.raises(StrategyError, match=message):
        strategy(**params)


def test_미마감봉은_거부된다():
    strat = strategy()
    with pytest.raises(StrategyError):
        strat.on_bar(bar(3, is_final=False), ctx(4))
