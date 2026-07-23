"""RsiReversion 테스트.

SmaCross 와 같은 관심사다: **경계를 넘어선 그 봉에서만** 신호가 나야 한다.
과매도 구간에 머무는 동안 매 봉 BUY 를 내면 안 된다.
"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from qus.core.errors import StrategyError
from qus.core.models import Bar, Side, Timeframe
from qus.core.strategy.context import StrategyContext
from qus.core.strategy.rsi_reversion import RsiReversion
from tests.fakes.scripted_indicators import NAN, ScriptedIndicators

D = Decimal

PERIOD = 3

# 손으로 만든 RSI 시계열. 인덱스 i 는 i+1 번째 봉이다.
#          0    1    2    3     4     5     6     7     8
RSI_LINE = [NAN, NAN, NAN, 50.0, 35.0, 25.0, 40.0, 75.0, 80.0]
# 과매도(30) 하향 돌파는 인덱스 5, 과매수(70) 상향 돌파는 인덱스 7 한 번씩이다.


def indicators(line: list[float] | None = None) -> ScriptedIndicators:
    return ScriptedIndicators(rsi={PERIOD: line if line is not None else RSI_LINE})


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


def strategy(**params: object) -> RsiReversion:
    base: dict[str, object] = {"period": PERIOD}
    base.update(params)
    return RsiReversion(base)


def run_all_bars() -> list[tuple[int, str]]:
    s = strategy()
    out: list[tuple[int, str]] = []
    for i in range(len(RSI_LINE)):
        for sig in s.on_bar(bar(i), ctx(i + 1)):
            out.append((i, sig.side.value))
    return out


# ----------------------------------------------------------------------
# 파라미터
# ----------------------------------------------------------------------
def test_기본_파라미터는_14_30_70_이다():
    s = RsiReversion()
    assert (s.period, s.oversold, s.overbought) == (14, 30.0, 70.0)


def test_warmup_은_period_에서_계산된다():
    assert RsiReversion({"period": 14}).warmup_bars == 15


def test_oversold_가_overbought_보다_크거나_같으면_오류다():
    with pytest.raises(StrategyError, match="oversold"):
        RsiReversion({"oversold": 70, "overbought": 70})


def test_경계값이_0_100_밖이면_오류다():
    with pytest.raises(StrategyError):
        RsiReversion({"oversold": -1})
    with pytest.raises(StrategyError):
        RsiReversion({"overbought": 101})


def test_period_는_2_이상이어야_한다():
    with pytest.raises(StrategyError, match="period"):
        RsiReversion({"period": 1})


# ----------------------------------------------------------------------
# 경계 돌파 판정
# ----------------------------------------------------------------------
def test_경계를_넘은_봉에서만_신호가_난다():
    assert run_all_bars() == [(5, "BUY"), (7, "SELL")]


def test_과매도_진입은_BUY_다():
    assert [s.side for s in strategy().on_bar(bar(5), ctx(6))] == [Side.BUY]


def test_과매수_진입은_SELL_이다():
    assert [s.side for s in strategy().on_bar(bar(7), ctx(8))] == [Side.SELL]


def test_과매도_구간에_머무는_동안은_신호가_없다():
    line = [NAN, NAN, NAN, 50.0, 35.0, 25.0, 20.0, 22.0, 19.0]
    ind = indicators(line)
    s = strategy()
    assert len(s.on_bar(bar(5), ctx(6, ind))) == 1
    assert s.on_bar(bar(6), ctx(7, ind)) == []
    assert s.on_bar(bar(7), ctx(8, ind)) == []
    assert s.on_bar(bar(8), ctx(9, ind)) == []


def test_워밍업이_부족하면_신호가_없다():
    for n in range(1, PERIOD + 1):
        assert strategy().on_bar(bar(n - 1), ctx(n)) == []


def test_지표가_NaN_이면_신호가_없다():
    assert strategy().on_bar(bar(5), ctx(6, indicators([NAN] * 9))) == []


# ----------------------------------------------------------------------
# 손절가
# ----------------------------------------------------------------------
def test_모든_신호에_손절가가_있다():
    s = strategy()
    signals = [sig for i in range(len(RSI_LINE)) for sig in s.on_bar(bar(i), ctx(i + 1))]
    assert signals
    assert all(sig.stop_price is not None for sig in signals)


def test_매수_손절가는_종가보다_낮다():
    sig = strategy(stop_pct="0.05").on_bar(bar(5), ctx(6))[0]
    assert sig.stop_price == D("99.75")  # 105 * 0.95


def test_매도_손절가는_종가보다_높다():
    sig = strategy(stop_pct="0.05").on_bar(bar(7), ctx(8))[0]
    assert sig.stop_price == D("112.35")  # 107 * 1.05


# ----------------------------------------------------------------------
# 순수성
# ----------------------------------------------------------------------
def test_같은_입력에_같은_출력이다():
    s = strategy()
    assert s.on_bar(bar(5), ctx(6)) == s.on_bar(bar(5), ctx(6))


def test_미마감_봉이_들어오면_예외다():
    with pytest.raises(StrategyError):
        strategy().on_bar(bar(5, is_final=False), ctx(6))
