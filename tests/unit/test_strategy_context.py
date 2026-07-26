"""StrategyContext 테스트 — look-ahead 차단이 핵심."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from qus.core.errors import LookAheadError, StrategyError
from qus.core.models import Bar, Position, Timeframe
from qus.core.strategy.context import StrategyContext

D = Decimal


class FakeIndicators:
    """core 테스트는 실제 지표 구현을 쓰지 않는다."""

    def sma(self, values, period):  # noqa: ANN001, ANN201
        return [0.0] * len(values)


def bar(day: int, close: str) -> Bar:
    return Bar(
        symbol="AAPL",
        ts=datetime(2026, 7, day, tzinfo=UTC),
        tf=Timeframe.D1,
        open=D(close),
        high=D(close),
        low=D(close),
        close=D(close),
        volume=D("1000"),
    )


def ctx(days: list[int], now_day: int = 5) -> StrategyContext:
    return StrategyContext(
        now=datetime(2026, 7, now_day, tzinfo=UTC),
        history=[bar(d, "100") for d in days],
        positions={},
        equity_usd=D("10000"),
        cash_usd=D("10000"),
        indicators=FakeIndicators(),  # type: ignore[arg-type]
        params={"fast": 10, "slow": 30},
    )


def test_미래_구간을_요청하면_예외다():
    """빈 리스트를 돌려주면 '거래가 없었다'와 구별되지 않아 버그가 조용히 숨는다."""
    c = ctx([1, 2, 3], now_day=3)
    with pytest.raises(LookAheadError):
        c.bars_since(datetime(2026, 7, 4, tzinfo=UTC))


def test_현재_시각까지는_요청할_수_있다():
    c = ctx([1, 2, 3], now_day=3)
    assert len(c.bars_since(datetime(2026, 7, 2, tzinfo=UTC))) == 2


def test_히스토리에_미래_봉이_없다():
    """look-ahead 차단은 자료구조로 한다. 없는 데이터는 볼 수 없다."""
    c = ctx([1, 2, 3], now_day=3)
    assert all(b.ts <= c.now for b in c.history)


def test_현재_봉은_마지막_봉이다():
    c = ctx([1, 2, 3], now_day=3)
    assert c.current_bar is not None
    assert c.current_bar.ts == datetime(2026, 7, 3, tzinfo=UTC)


def test_워밍업이_비면_현재_봉이_없다():
    c = ctx([], now_day=3)
    assert c.current_bar is None
    assert c.closes() == []


def test_종가_배열은_Decimal_이다():
    """IndicatorSet 이 Sequence[Decimal] 을 받으므로 여기서 float 로 바꾸지 않는다 (D-007)."""
    c = ctx([1, 2, 3])
    closes = c.closes()
    assert all(isinstance(x, Decimal) for x in closes)


def test_보유하지_않은_심볼은_None():
    c = ctx([1])
    assert c.position_of("AAPL") is None


def test_보유_포지션_조회():
    pos = Position(
        symbol="AAPL", qty=D("10"), avg_price=D("190"), opened_at=datetime(2026, 7, 1, tzinfo=UTC)
    )
    c = StrategyContext(
        now=datetime(2026, 7, 5, tzinfo=UTC),
        history=[],
        positions={"AAPL": pos},
        equity_usd=D("10000"),
        cash_usd=D("8100"),
        indicators=FakeIndicators(),  # type: ignore[arg-type]
        params={},
    )
    assert c.position_of("AAPL") is pos


def test_컨텍스트는_불변이다():
    """전략이 컨텍스트를 바꿔서 다음 봉에 영향을 주는 경로를 막는다."""
    c = ctx([1])
    with pytest.raises(AttributeError):
        c.equity_usd = D("0")  # type: ignore[misc]


# ----------------------------------------------------------------------
# OHLC 접근자 + 캔들패턴 (Phase 4-1 ③, D-015)
# ----------------------------------------------------------------------
def test_OHLC_접근자가_전부_Decimal():
    c = ctx([1, 2, 3])
    for series in (c.opens(), c.highs(), c.lows(), c.closes()):
        assert len(series) == 3
        assert all(isinstance(x, Decimal) for x in series)


def test_candles_는_기본이_None():
    """TA-Lib 이 없을 수 있으므로 선택 포트다."""
    assert ctx([1]).candles is None


def test_require_candles_는_없으면_시끄럽게_실패한다():
    """None 을 그냥 흘리면 '패턴이 한 번도 안 잡히는 전략'이 되어 원인을 못 찾는다."""
    with pytest.raises(StrategyError, match="캔들패턴"):
        ctx([1]).require_candles()


def test_require_candles_는_있으면_그대로_돌려준다():
    class FakeCandles:
        def names(self):  # noqa: ANN202
            return ["CDLDOJI"]

        def pattern(self, name, open_, high, low, close):  # noqa: ANN001, ANN202
            return [0] * len(close)

    fake = FakeCandles()
    c = StrategyContext(
        now=datetime(2026, 7, 5, tzinfo=UTC),
        history=[],
        positions={},
        equity_usd=D("10000"),
        cash_usd=D("10000"),
        indicators=FakeIndicators(),  # type: ignore[arg-type]
        params={},
        candles=fake,  # type: ignore[arg-type]
    )
    assert c.require_candles() is fake


# ----------------------------------------------------------------------
# TalibFunctionSet (선택 포트, 옵션 B ②)
# ----------------------------------------------------------------------
def test_talib_functions_는_기본이_None_이다():
    """`candles` 와 같은 사정 — numpy 짝이 없어 TA-Lib 이 있을 때만 주입된다."""
    assert ctx([1]).talib_functions is None


def test_require_talib_는_없으면_시끄럽게_실패한다():
    """None 을 흘리면 '신호가 한 번도 안 나는 전략'이 되어 원인을 못 찾는다."""
    with pytest.raises(StrategyError, match="TA-Lib"):
        ctx([1]).require_talib()


def test_require_talib_는_있으면_그대로_돌려준다():
    class FakeTalib:
        def names(self):  # noqa: ANN202
            return ["CCI"]

        def info(self, name):  # noqa: ANN001, ANN202
            return {"outputs": ["real"], "parameters": {}}

        def lookback(self, name, args):  # noqa: ANN001, ANN202
            return 0

        def call(self, name, *, open_, high, low, close, volume, args):  # noqa: ANN001, ANN202
            return [[0.0] * len(close)]

    fake = FakeTalib()
    c = StrategyContext(
        now=datetime(2026, 7, 5, tzinfo=UTC),
        history=[],
        positions={},
        equity_usd=D("10000"),
        cash_usd=D("10000"),
        indicators=FakeIndicators(),  # type: ignore[arg-type]
        params={},
        talib_functions=fake,  # type: ignore[arg-type]
    )
    assert c.require_talib() is fake


def test_volumes_는_거래량_배열이다():
    """`OBV`/`MFI`/`AD` 같은 TA-Lib 거래량 함수 입력용. Decimal 을 그대로 둔다 (D-007)."""
    c = ctx([1, 2, 3])
    assert c.volumes() == [bar.volume for bar in c.history]
    assert all(isinstance(v, Decimal) for v in c.volumes())
