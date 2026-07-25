"""`CandlestickSet` (TA-Lib) 테스트 — Phase 4-1 ③, D-015.

캔들패턴은 numpy 짝이 없는 **선택 포트**다. 그래서 여기서 검증하는 것은
"TA-Lib 과 값이 같은가"(비교 대상이 없다)가 아니라 **포트 계약**이다:
길이 보존, 정수 출력, 워밍업이 NaN 이 아니라 0, 모르는 이름 거부.

TA-Lib 미설치 환경에서는 모듈 전체가 skip 된다.
"""

import math
from decimal import Decimal

import pytest

pytest.importorskip("talib", reason="TA-Lib is an optional extra (uv sync --extra talib)")

from qus.adapters.indicators.talib_candles import TalibCandlesticks  # noqa: E402
from qus.core.errors import ValidationError  # noqa: E402
from qus.core.ports import CandlestickSet  # noqa: E402

D = Decimal


@pytest.fixture(scope="module")
def candles():
    return TalibCandlesticks()


def _ohlc(length: int = 60):
    """결정적인 가짜 OHLC. 시가/종가가 엇갈려 패턴이 실제로 잡히도록 만든다."""
    open_, high, low, close = [], [], [], []
    for i in range(length):
        o = 100.0 + math.sin(i / 3.0)
        c = 100.0 + math.sin(i / 3.0 + 0.7)
        hi = max(o, c) + 0.5 + 0.2 * abs(math.cos(i / 2.0))
        lo = min(o, c) - 0.5 - 0.2 * abs(math.sin(i / 5.0))
        open_.append(D(f"{o:.4f}"))
        close.append(D(f"{c:.4f}"))
        high.append(D(f"{hi:.4f}"))
        low.append(D(f"{lo:.4f}"))
    return open_, high, low, close


def test_구현이_포트를_만족한다(candles):
    assert isinstance(candles, CandlestickSet)


def test_패턴_이름이_61개_나온다(candles):
    names = candles.names()
    assert len(names) == 61
    assert "CDLDOJI" in names
    assert "CDLENGULFING" in names
    assert all(n.startswith("CDL") for n in names)
    assert names == sorted(names)  # 정렬 보장


def test_출력_길이가_입력과_같다(candles):
    o, h, low, c = _ohlc(60)
    assert len(candles.pattern("CDLDOJI", o, h, low, c)) == 60


def test_출력은_정수이고_NaN_이_없다(candles):
    """★ IndicatorSet 은 워밍업을 NaN 으로 두지만 캔들은 0 이다 (규약이 다르다)."""
    o, h, low, c = _ohlc(60)
    values = candles.pattern("CDLENGULFING", o, h, low, c)
    assert all(isinstance(v, int) for v in values)
    assert all(not math.isnan(v) for v in values)
    assert values[0] == 0  # 워밍업 구간은 0


def test_값은_0_또는_100_배수(candles):
    o, h, low, c = _ohlc(60)
    for name in ("CDLDOJI", "CDLENGULFING", "CDLHAMMER"):
        for v in candles.pattern(name, o, h, low, c):
            assert v % 100 == 0
            assert -200 <= v <= 200


def test_모든_패턴이_예외없이_돈다(candles):
    """61개 전부 호출해 본다 — penetration 인자가 필요한 패턴도 기본값으로 돌아야 한다."""
    o, h, low, c = _ohlc(80)
    for name in candles.names():
        values = candles.pattern(name, o, h, low, c)
        assert len(values) == 80


def test_모르는_이름은_거부된다(candles):
    """조용히 0 을 돌려주면 '전략이 틀렸나 이름이 틀렸나'를 구분할 수 없다."""
    o, h, low, c = _ohlc(20)
    with pytest.raises(ValidationError, match="unknown candlestick pattern"):
        candles.pattern("CDLNOSUCHTHING", o, h, low, c)


def test_이름은_대소문자를_가리지_않는다(candles):
    o, h, low, c = _ohlc(30)
    assert candles.pattern("cdldoji", o, h, low, c) == candles.pattern("CDLDOJI", o, h, low, c)


def test_길이가_다르면_거부된다(candles):
    o, h, low, c = _ohlc(30)
    with pytest.raises(ValidationError):
        candles.pattern("CDLDOJI", o, h[:-1], low, c)


def test_빈_입력은_빈_리스트(candles):
    assert candles.pattern("CDLDOJI", [], [], [], []) == []
