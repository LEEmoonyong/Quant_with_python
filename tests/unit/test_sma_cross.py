"""SmaCross 테스트.

**교차가 일어난 그 봉에서만** 신호가 나야 한다. 교차 이후 계속 신호를 내면
엔진이 매 봉 주문을 만들게 되므로, 손으로 만든 시계열로 이걸 검증한다.
"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from qus.core.errors import StrategyError
from qus.core.models import Bar, Side, Timeframe
from qus.core.strategy.context import StrategyContext
from qus.core.strategy.sma_cross import SmaCross
from tests.fakes.scripted_indicators import NAN, ScriptedIndicators

D = Decimal

FAST_PERIOD = 3
SLOW_PERIOD = 5

# 손으로 만든 시계열. 인덱스 i 는 i+1 번째 봉이다.
#            0    1    2    3     4     5     6     7     8     9
FAST_LINE = [NAN, NAN, 9.0, 9.0, 9.0, 9.0, 11.0, 12.0, 11.0, 8.0]
SLOW_LINE = [NAN, NAN, NAN, NAN, 10.0, 10.0, 10.0, 10.0, 10.0, 10.0]
# 차이:                              -1    -1    +1    +2    +1    -2
# 골든크로스는 인덱스 6(7번째 봉), 데드크로스는 인덱스 9(10번째 봉) 한 번씩이다.


def indicators() -> ScriptedIndicators:
    return ScriptedIndicators(sma={FAST_PERIOD: FAST_LINE, SLOW_PERIOD: SLOW_LINE})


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


def strategy(**params: object) -> SmaCross:
    base: dict[str, object] = {"fast": FAST_PERIOD, "slow": SLOW_PERIOD}
    base.update(params)
    return SmaCross(base)


def run_all_bars() -> list[tuple[int, str]]:
    """모든 봉을 순서대로 흘려보내고 (봉 인덱스, side) 목록을 만든다."""
    s = strategy()
    out: list[tuple[int, str]] = []
    for i in range(len(FAST_LINE)):
        for sig in s.on_bar(bar(i), ctx(i + 1)):
            out.append((i, sig.side.value))
    return out


# ----------------------------------------------------------------------
# 파라미터
# ----------------------------------------------------------------------
def test_기본_파라미터는_10과_30이다():
    s = SmaCross()
    assert (s.fast, s.slow) == (10, 30)


def test_warmup_은_slow_에서_계산된다():
    """교차 판정에 직전 봉의 지표값이 필요하므로 slow + 1 이다."""
    assert SmaCross({"slow": 30}).warmup_bars == 31


def test_fast_가_slow_보다_크거나_같으면_오류다():
    with pytest.raises(StrategyError, match="fast"):
        SmaCross({"fast": 30, "slow": 30})


def test_stop_pct_가_범위를_벗어나면_오류다():
    with pytest.raises(StrategyError, match="stop_pct"):
        SmaCross({"stop_pct": "0"})
    with pytest.raises(StrategyError, match="stop_pct"):
        SmaCross({"stop_pct": "1"})


# ----------------------------------------------------------------------
# 교차 판정
# ----------------------------------------------------------------------
def test_교차가_일어난_봉에서만_신호가_난다():
    assert run_all_bars() == [(6, "BUY"), (9, "SELL")]


def test_골든크로스는_BUY_다():
    signals = strategy().on_bar(bar(6), ctx(7))
    assert [s.side for s in signals] == [Side.BUY]


def test_데드크로스는_SELL_이다():
    signals = strategy().on_bar(bar(9), ctx(10))
    assert [s.side for s in signals] == [Side.SELL]


def test_교차_다음_봉에서는_신호가_없다():
    """이게 없으면 교차 후 매 봉마다 주문이 나간다."""
    assert strategy().on_bar(bar(7), ctx(8)) == []
    assert strategy().on_bar(bar(8), ctx(9)) == []


def test_워밍업이_부족하면_신호가_없다():
    for n in range(1, SLOW_PERIOD + 1):
        assert strategy().on_bar(bar(n - 1), ctx(n)) == []


def test_지표가_NaN_이면_신호가_없다():
    ind = ScriptedIndicators(
        sma={FAST_PERIOD: [NAN] * 10, SLOW_PERIOD: [NAN] * 10},
    )
    assert strategy().on_bar(bar(6), ctx(7, ind)) == []


# ----------------------------------------------------------------------
# 손절가
# ----------------------------------------------------------------------
def test_모든_신호에_손절가가_있다():
    s = strategy()
    signals = [sig for i in range(len(FAST_LINE)) for sig in s.on_bar(bar(i), ctx(i + 1))]
    assert signals
    assert all(sig.stop_price is not None for sig in signals)


def test_매수_손절가는_종가보다_낮다():
    sig = strategy(stop_pct="0.05").on_bar(bar(6), ctx(7))[0]
    assert sig.stop_price == D("100.70")  # 106 * 0.95


def test_매도_손절가는_종가보다_높다():
    sig = strategy(stop_pct="0.05").on_bar(bar(9), ctx(10))[0]
    assert sig.stop_price == D("114.45")  # 109 * 1.05


# ----------------------------------------------------------------------
# 순수성
# ----------------------------------------------------------------------
def test_같은_입력에_같은_출력이다():
    """전략은 순수 함수적으로 동작한다 (ARCHITECTURE §5)."""
    s = strategy()
    first = s.on_bar(bar(6), ctx(7))
    second = s.on_bar(bar(6), ctx(7))
    assert first == second


def test_미마감_봉이_들어오면_예외다():
    with pytest.raises(StrategyError):
        strategy().on_bar(bar(6, is_final=False), ctx(7))
