"""`NumpyIndicators` ↔ `TalibIndicators` 교차검증 (D-010).

`indicators.impl` 을 바꾸는 것만으로 백테스트 결과가 갈리면 안 된다. 같은 입력에
두 구현의 출력이 **`1e-9` 이내**로 일치하는지, 그리고 **NaN 위치(워밍업 길이)까지**
같은지 검사한다.

값이 갈리면 이 테스트의 허용오차를 늘리지 말고 `numpy_set.py` 의 공식을 고친다.
**TA-Lib 이 기준이다.**

TA-Lib 은 optional extra 이므로 미설치 환경에서는 모듈 전체가 skip 된다.
`numpy_set.py` 쪽 검증은 `tests/unit/test_numpy_indicators.py` 가 단독으로 한다.
"""

import math
from decimal import Decimal

import pytest

pytest.importorskip("talib", reason="TA-Lib is an optional extra (uv sync --extra talib)")

from qus.adapters.indicators.numpy_set import NumpyIndicators  # noqa: E402
from qus.adapters.indicators.talib_set import TalibIndicators  # noqa: E402
from qus.core.errors import ValidationError  # noqa: E402
from qus.core.ports import IndicatorSet  # noqa: E402

TOL = 1e-9


@pytest.fixture(scope="module")
def npi():
    return NumpyIndicators()


@pytest.fixture(scope="module")
def tai():
    return TalibIndicators()


def _series(seed: int, length: int = 240):
    """재현 가능한 가짜 OHLC. `Decimal` 로 만들어 포트 시그니처를 그대로 탄다.

    난수 대신 결정적인 삼각함수 조합을 쓴다. 시드가 바뀌면 실패가 재현되지 않고,
    "가끔 깨지는 테스트"가 되면 아무도 믿지 않게 된다.
    """
    close: list[Decimal] = []
    high: list[Decimal] = []
    low: list[Decimal] = []
    for i in range(length):
        base = 100.0 + 12.0 * math.sin((i + seed) / 9.0) + 0.35 * i + 3.0 * math.cos(i / 2.3)
        span = 0.8 + 0.6 * abs(math.sin((i + seed) / 4.0))
        close.append(Decimal(f"{base:.4f}"))
        high.append(Decimal(f"{base + span:.4f}"))
        low.append(Decimal(f"{base - span:.4f}"))
    return high, low, close


def assert_parity(name: str, left: list[float], right: list[float]) -> None:
    """길이·NaN 위치·값을 모두 비교한다."""
    assert len(left) == len(right), f"{name}: length mismatch"
    for i, (a, b) in enumerate(zip(left, right, strict=True)):
        if math.isnan(a) or math.isnan(b):
            assert math.isnan(a) and math.isnan(b), f"{name}[{i}]: NaN warmup mismatch {a} vs {b}"
            continue
        assert abs(a - b) <= TOL + TOL * abs(b), f"{name}[{i}]: {a} != {b}"


def test_both_satisfy_indicator_set_protocol(npi, tai):
    assert isinstance(npi, IndicatorSet)
    assert isinstance(tai, IndicatorSet)


@pytest.mark.parametrize("seed", [0, 5])
@pytest.mark.parametrize("period", [2, 5, 14, 50])
def test_sma_parity(npi, tai, seed, period):
    _, _, close = _series(seed)
    assert_parity("sma", npi.sma(close, period), tai.sma(close, period))


@pytest.mark.parametrize("seed", [0, 5])
@pytest.mark.parametrize("period", [2, 5, 14, 50])
def test_ema_parity(npi, tai, seed, period):
    _, _, close = _series(seed)
    assert_parity("ema", npi.ema(close, period), tai.ema(close, period))


@pytest.mark.parametrize("seed", [0, 5])
@pytest.mark.parametrize("period", [2, 5, 14, 50])
def test_rsi_parity(npi, tai, seed, period):
    _, _, close = _series(seed)
    assert_parity("rsi", npi.rsi(close, period), tai.rsi(close, period))


@pytest.mark.parametrize("seed", [0, 5])
@pytest.mark.parametrize("period", [1, 2, 14, 50])
def test_atr_parity(npi, tai, seed, period):
    high, low, close = _series(seed)
    assert_parity("atr", npi.atr(high, low, close, period), tai.atr(high, low, close, period))


@pytest.mark.parametrize("seed", [0, 5])
@pytest.mark.parametrize(("fast", "slow", "signal"), [(12, 26, 9), (5, 13, 4), (3, 10, 16)])
def test_macd_parity(npi, tai, seed, fast, slow, signal):
    _, _, close = _series(seed)
    n_macd, n_sig, n_hist = npi.macd(close, fast, slow, signal)
    t_macd, t_sig, t_hist = tai.macd(close, fast, slow, signal)

    assert_parity("macd", n_macd, t_macd)
    assert_parity("macd.signal", n_sig, t_sig)
    assert_parity("macd.hist", n_hist, t_hist)


def test_rsi_parity_on_flat_series(npi, tai):
    # 완전 횡보에서 TA-Lib 이 0.0 을 내는지 — 50.0 으로 구현하면 여기서 잡힌다.
    flat = [Decimal("42.0")] * 40
    assert_parity("rsi.flat", npi.rsi(flat, 14), tai.rsi(flat, 14))


# ----------------------------------------------------------------------
# Phase 4-1 ③ 로 추가된 지표
# ----------------------------------------------------------------------
@pytest.mark.parametrize("seed", [0, 5])
@pytest.mark.parametrize("period", [5, 14, 20])
@pytest.mark.parametrize("nbdev", [1.0, 2.0, 2.5])
def test_bbands_parity(npi, tai, seed, period, nbdev):
    _, _, close = _series(seed)
    n_up, n_mid, n_low = npi.bbands(close, period, nbdev, nbdev)
    t_up, t_mid, t_low = tai.bbands(close, period, nbdev, nbdev)

    assert_parity("bbands.upper", n_up, t_up)
    assert_parity("bbands.middle", n_mid, t_mid)
    assert_parity("bbands.lower", n_low, t_low)


def test_bbands_uses_population_stddev(npi, tai):
    """표본 표준편차(ddof=1)로 구현하면 밴드 폭이 12% 어긋난다 — 그걸 잡는다."""
    _, _, close = _series(0, length=60)
    n_up, n_mid, _ = npi.bbands(close, 5, 2.0, 2.0)
    t_up, t_mid, _ = tai.bbands(close, 5, 2.0, 2.0)
    assert_parity(
        "bbands.width",
        [a - b for a, b in zip(n_up, n_mid, strict=True)],
        [a - b for a, b in zip(t_up, t_mid, strict=True)],
    )


@pytest.mark.parametrize("seed", [0, 5])
@pytest.mark.parametrize(("fastk", "slowk", "slowd"), [(5, 3, 3), (14, 3, 3), (9, 5, 2), (5, 1, 1)])
def test_stoch_parity(npi, tai, seed, fastk, slowk, slowd):
    high, low, close = _series(seed)
    n_k, n_d = npi.stoch(high, low, close, fastk, slowk, slowd)
    t_k, t_d = tai.stoch(high, low, close, fastk, slowk, slowd)

    assert_parity("stoch.slow_k", n_k, t_k)
    assert_parity("stoch.slow_d", n_d, t_d)


def test_stoch_slow_k_starts_where_slow_d_does(npi, tai):
    """★ slow_k 는 더 일찍 계산되지만 TA-Lib 은 slow_d 와 같은 지점부터 낸다.

    (5,3,3) 이면 slow_k 는 인덱스 6 부터 계산 가능한데 실제 첫 유효 인덱스는 8 이다.
    이걸 안 맞추면 워밍업 길이가 갈려 첫 신호 시점이 달라진다 (MACD 와 같은 함정).
    """
    high, low, close = _series(0, length=40)
    n_k, n_d = npi.stoch(high, low, close, 5, 3, 3)
    t_k, _ = tai.stoch(high, low, close, 5, 3, 3)

    first_n = next(i for i, v in enumerate(n_k) if not math.isnan(v))
    first_t = next(i for i, v in enumerate(t_k) if not math.isnan(v))
    first_d = next(i for i, v in enumerate(n_d) if not math.isnan(v))
    assert first_n == first_t == first_d == (5 - 1) + (3 - 1) + (3 - 1)


@pytest.mark.parametrize("seed", [0, 5, 11])
@pytest.mark.parametrize("period", [2, 5, 14, 20, 50])
def test_adx_parity(npi, tai, seed, period):
    high, low, close = _series(seed)
    assert_parity("adx", npi.adx(high, low, close, period), tai.adx(high, low, close, period))


def test_adx_first_valid_index_is_double_period(npi, tai):
    high, low, close = _series(0, length=60)
    values = npi.adx(high, low, close, 5)
    assert next(i for i, v in enumerate(values) if not math.isnan(v)) == 2 * 5 - 1


def test_adx_parity_on_flat_series(npi, tai):
    """TR 이 0 인 구간 — DX 가 정의되지 않을 때 ADX 를 갱신하지 않는 규약을 잡는다.

    0 으로 갱신하도록 구현하면 여기서 갈린다.
    """
    flat = [Decimal("100")] * 80
    assert_parity("adx.flat", npi.adx(flat, flat, flat, 14), tai.adx(flat, flat, flat, 14))


def test_stoch_parity_on_flat_series(npi, tai):
    """HH == LL 이라 0 으로 나누게 되는 구간. TA-Lib 은 fast_k = 0 으로 둔다."""
    flat = [Decimal("100")] * 60
    n_k, n_d = npi.stoch(flat, flat, flat, 5, 3, 3)
    t_k, t_d = tai.stoch(flat, flat, flat, 5, 3, 3)
    assert_parity("stoch.flat.k", n_k, t_k)
    assert_parity("stoch.flat.d", n_d, t_d)


# ----------------------------------------------------------------------
# 경계 조건도 같이 움직여야 한다
# ----------------------------------------------------------------------
def test_empty_input_parity(npi, tai):
    assert npi.sma([], 14) == tai.sma([], 14) == []
    assert npi.ema([], 14) == tai.ema([], 14) == []
    assert npi.rsi([], 14) == tai.rsi([], 14) == []
    assert npi.atr([], [], [], 14) == tai.atr([], [], [], 14) == []
    assert npi.macd([], 12, 26, 9) == tai.macd([], 12, 26, 9) == ([], [], [])


def test_short_input_parity(npi, tai):
    high, low, close = _series(0, length=5)
    assert_parity("sma.short", npi.sma(close, 14), tai.sma(close, 14))
    assert_parity("ema.short", npi.ema(close, 14), tai.ema(close, 14))
    assert_parity("rsi.short", npi.rsi(close, 14), tai.rsi(close, 14))
    assert_parity("atr.short", npi.atr(high, low, close, 14), tai.atr(high, low, close, 14))
    for label, left, right in zip(
        ("macd", "signal", "hist"),
        npi.macd(close, 12, 26, 9),
        tai.macd(close, 12, 26, 9),
        strict=True,
    ):
        assert_parity(f"macd.short.{label}", left, right)


@pytest.mark.parametrize("name", ["sma", "ema", "rsi"])
@pytest.mark.parametrize("period", [0, -1, 1])
def test_period_validation_parity(npi, tai, name, period):
    _, _, close = _series(0, length=30)
    with pytest.raises(ValidationError):
        getattr(npi, name)(close, period)
    with pytest.raises(ValidationError):
        getattr(tai, name)(close, period)


def test_macd_fast_slow_validation_parity(npi, tai):
    _, _, close = _series(0, length=60)
    with pytest.raises(ValidationError):
        npi.macd(close, 26, 12, 9)
    with pytest.raises(ValidationError):
        tai.macd(close, 26, 12, 9)


def test_atr_length_mismatch_parity(npi, tai):
    high, low, close = _series(0, length=30)
    with pytest.raises(ValidationError):
        npi.atr(high, low[:-1], close, 14)
    with pytest.raises(ValidationError):
        tai.atr(high, low[:-1], close, 14)
