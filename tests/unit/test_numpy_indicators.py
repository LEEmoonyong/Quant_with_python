"""`NumpyIndicators` 단위 테스트.

**손으로 계산한 값과 비교하는 케이스를 반드시 포함한다.** 두 구현끼리만
비교하면 둘 다 같은 방식으로 틀렸을 때 조용히 통과한다 (D-010).
"""

import math
from decimal import Decimal

import pytest

from qus.adapters.indicators.numpy_set import NumpyIndicators
from qus.core.errors import ValidationError
from qus.core.ports import IndicatorSet


def dec(values):
    return [Decimal(str(v)) for v in values]


@pytest.fixture
def ind():
    return NumpyIndicators()


# ----------------------------------------------------------------------
# 포트 준수
# ----------------------------------------------------------------------
def test_satisfies_indicator_set_protocol(ind):
    assert isinstance(ind, IndicatorSet)


# ----------------------------------------------------------------------
# SMA — 손계산
# ----------------------------------------------------------------------
def test_sma_hand_computed(ind):
    # [1,2,3,4,5], period=3
    # index 0,1 은 워밍업 부족 → NaN
    # index 2 = (1+2+3)/3 = 2.0
    # index 3 = (2+3+4)/3 = 3.0
    # index 4 = (3+4+5)/3 = 4.0
    out = ind.sma(dec([1, 2, 3, 4, 5]), 3)

    assert len(out) == 5
    assert math.isnan(out[0])
    assert math.isnan(out[1])
    assert out[2] == pytest.approx(2.0)
    assert out[3] == pytest.approx(3.0)
    assert out[4] == pytest.approx(4.0)


def test_sma_returns_float_from_decimal_input(ind):
    out = ind.sma(dec(["10.5", "11.5"]), 2)

    assert all(isinstance(v, float) for v in out)
    assert out[1] == pytest.approx(11.0)


# ----------------------------------------------------------------------
# EMA — 손계산 (SMA 시드 + alpha = 2/(n+1))
# ----------------------------------------------------------------------
def test_ema_hand_computed(ind):
    # [1,2,3,4,5], period=3 → alpha = 2/4 = 0.5
    # seed(index 2) = (1+2+3)/3 = 2.0
    # index 3 = 4*0.5 + 2.0*0.5 = 3.0
    # index 4 = 5*0.5 + 3.0*0.5 = 4.0
    out = ind.ema(dec([1, 2, 3, 4, 5]), 3)

    assert math.isnan(out[0])
    assert math.isnan(out[1])
    assert out[2] == pytest.approx(2.0)
    assert out[3] == pytest.approx(3.0)
    assert out[4] == pytest.approx(4.0)


# ----------------------------------------------------------------------
# RSI — 손계산 (와일더 스무딩)
# ----------------------------------------------------------------------
def test_rsi_all_gains_is_100(ind):
    # 단조 증가 → 손실이 0 이므로 RSI = 100
    out = ind.rsi(dec([1, 2, 3, 4, 5, 6, 7, 8]), 3)

    assert math.isnan(out[2])
    assert out[3] == pytest.approx(100.0)
    assert out[7] == pytest.approx(100.0)


def test_rsi_hand_computed_wilder(ind):
    # values = [10, 11, 10, 12, 11], period = 2
    # delta:      +1  -1  +2  -1
    # 시드(index 2) = 첫 2개 delta 의 단순평균
    #   avgGain = (1+0)/2 = 0.5, avgLoss = (0+1)/2 = 0.5
    #   RSI = 100 * 0.5/(0.5+0.5) = 50.0
    # index 3: 와일더 → avgGain = (0.5*1 + 2)/2 = 1.25, avgLoss = (0.5*1 + 0)/2 = 0.25
    #   RSI = 100 * 1.25/1.5 = 83.3333...
    # index 4: avgGain = (1.25*1 + 0)/2 = 0.625, avgLoss = (0.25*1 + 1)/2 = 0.625
    #   RSI = 50.0
    out = ind.rsi(dec([10, 11, 10, 12, 11]), 2)

    assert len(out) == 5
    assert math.isnan(out[0])
    assert math.isnan(out[1])
    assert out[2] == pytest.approx(50.0)
    assert out[3] == pytest.approx(100.0 * 1.25 / 1.5)
    assert out[4] == pytest.approx(50.0)


def test_rsi_flat_series_is_zero(ind):
    # 변동이 전혀 없으면 gain+loss 가 0 이다. TA-Lib 은 이때 0.0 을 낸다.
    out = ind.rsi(dec([5, 5, 5, 5, 5]), 2)

    assert out[2] == pytest.approx(0.0)
    assert out[4] == pytest.approx(0.0)


# ----------------------------------------------------------------------
# ATR — 손계산 (와일더 스무딩)
# ----------------------------------------------------------------------
def test_atr_hand_computed_wilder(ind):
    high = dec([10, 11, 12, 13])
    low = dec([9, 10, 10, 12])
    close = dec([9.5, 10.5, 11.5, 12.5])
    # TR 은 index 1 부터. TR[i] = max(h-l, |h-prevClose|, |l-prevClose|)
    # TR[1] = max(1, |11-9.5|=1.5, |10-9.5|=0.5) = 1.5
    # TR[2] = max(2, |12-10.5|=1.5, |10-10.5|=0.5) = 2.0
    # TR[3] = max(1, |13-11.5|=1.5, |12-11.5|=0.5) = 1.5
    # period=2 → 첫 ATR(index 2) = (1.5+2.0)/2 = 1.75
    # index 3 = (1.75*1 + 1.5)/2 = 1.625
    out = ind.atr(high, low, close, 2)

    assert len(out) == 4
    assert math.isnan(out[0])
    assert math.isnan(out[1])
    assert out[2] == pytest.approx(1.75)
    assert out[3] == pytest.approx(1.625)


def test_atr_rejects_length_mismatch(ind):
    with pytest.raises(ValidationError):
        ind.atr(dec([1, 2, 3]), dec([1, 2]), dec([1, 2, 3]), 2)


# ----------------------------------------------------------------------
# MACD
# ----------------------------------------------------------------------
def test_macd_warmup_and_relation(ind):
    values = dec(list(range(1, 60)))
    macd, signal, hist = ind.macd(values, 12, 26, 9)

    assert len(macd) == len(signal) == len(hist) == len(values)

    # TA-Lib 은 세 출력 모두 (slow-1)+(signal-1) 인덱스부터 값을 낸다.
    first = (26 - 1) + (9 - 1)
    assert all(math.isnan(v) for v in macd[:first])
    assert all(math.isnan(v) for v in signal[:first])
    assert all(math.isnan(v) for v in hist[:first])
    assert not math.isnan(macd[first])

    for i in range(first, len(values)):
        assert hist[i] == pytest.approx(macd[i] - signal[i])


# ----------------------------------------------------------------------
# 경계 조건 — 빈 입력 / 워밍업 부족 / 길이 유지
# ----------------------------------------------------------------------
@pytest.mark.parametrize("name", ["sma", "ema", "rsi"])
def test_empty_input_returns_empty(ind, name):
    assert getattr(ind, name)([], 5) == []


def test_empty_input_atr_and_macd(ind):
    assert ind.atr([], [], [], 5) == []
    assert ind.macd([], 12, 26, 9) == ([], [], [])


@pytest.mark.parametrize("name", ["sma", "ema", "rsi"])
def test_shorter_than_period_is_all_nan_same_length(ind, name):
    values = dec([1, 2, 3])
    out = getattr(ind, name)(values, 10)

    assert len(out) == 3
    assert all(math.isnan(v) for v in out)


def test_atr_shorter_than_period_is_all_nan(ind):
    out = ind.atr(dec([3, 4]), dec([1, 2]), dec([2, 3]), 10)

    assert len(out) == 2
    assert all(math.isnan(v) for v in out)


def test_macd_shorter_than_warmup_is_all_nan(ind):
    values = dec([1, 2, 3, 4])
    macd, signal, hist = ind.macd(values, 12, 26, 9)

    assert len(macd) == len(signal) == len(hist) == 4
    assert all(math.isnan(v) for v in macd + signal + hist)


@pytest.mark.parametrize("period", [0, -1, 1])
@pytest.mark.parametrize("name", ["sma", "ema", "rsi"])
def test_period_below_talib_minimum_rejected(ind, name, period):
    # TA-Lib 은 SMA/EMA/RSI 의 기간 하한이 2 다. 더 관대하게 두면 impl 을 바꾸는
    # 순간 같은 설정이 한쪽에서만 터진다.
    with pytest.raises(ValidationError):
        getattr(ind, name)(dec([1, 2, 3]), period)


def test_atr_allows_period_one(ind):
    # ATR 만 하한이 1 이다(TA-Lib 과 동일). period=1 이면 TR 그대로.
    out = ind.atr(dec([10, 11]), dec([9, 10]), dec([9.5, 10.5]), 1)

    assert math.isnan(out[0])
    assert out[1] == pytest.approx(1.5)


def test_macd_rejects_fast_not_less_than_slow(ind):
    with pytest.raises(ValidationError):
        ind.macd(dec(list(range(50))), 26, 12, 9)


def test_output_length_matches_input_length(ind):
    values = dec(list(range(1, 41)))

    assert len(ind.sma(values, 5)) == 40
    assert len(ind.ema(values, 5)) == 40
    assert len(ind.rsi(values, 14)) == 40
    assert len(ind.atr(values, values, values, 14)) == 40
    macd, signal, hist = ind.macd(values, 12, 26, 9)
    assert (len(macd), len(signal), len(hist)) == (40, 40, 40)
