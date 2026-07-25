"""`IndicatorSet` 포트의 TA-Lib 구현 — **선택 설치** (D-010).

TA-Lib 은 C 라이브러리라 지표 계산이 빠르다. 다만 컴파일이 필요해 환경에 따라
설치가 막히므로 optional extra 로 둔다: `uv sync --extra talib`.

**import 규약**: `import talib` 을 모듈 최상단에서 한다. 미설치 환경에서 이 모듈을
import 하면 `ImportError` 로 즉시, 명확하게 실패한다. try/except 로 감싸 `None` 을
넣어 두면 실패가 실제 계산 시점까지 미뤄지고 "왜 값이 안 나오지"로 둔갑한다.
**`src/qus/adapters/indicators/numpy_set.py` 는 이 모듈을 import 하지 않으므로
TA-Lib 없이도 기본 구현 전체가 동작한다.**

값의 기준은 TA-Lib 이다. `NumpyIndicators` 가 이쪽에 맞춰져 있으며 두 구현의 일치는
`tests/unit/test_indicator_parity.py` 가 상시 검증한다.
"""

from collections.abc import Sequence
from decimal import Decimal

# 타입 스텁이 없는 것은 pyproject 의 mypy override 에서 일괄 처리한다.
import talib

# 이동평균 종류 상수. `talib/__init__.py` 가 `_ta_lib` 에서 끌어오지만 스텁이
# 재수출로 선언하지 않아 mypy 가 attr-defined 로 잡는다. 런타임은 정상이다.
from talib import MA_Type  # type: ignore[attr-defined]

from qus.adapters.indicators._shared import (
    check_period,
    check_same_length,
    nan_list,
    to_float_array,
    to_out_list,
)
from qus.core.errors import ValidationError


class TalibIndicators:
    """TA-Lib 기반 `IndicatorSet` 구현.

    입력 검증과 워밍업 규약은 `NumpyIndicators` 와 **같은 헬퍼**를 쓴다. 검증이
    갈리면 `indicators.impl` 을 바꾸는 것만으로 같은 설정이 한쪽에서만 터진다.

    TA-Lib 파이썬 래퍼는 워밍업 구간을 이미 NaN 으로 채우고 입력과 같은 길이를
    돌려준다. 우리 규약(`_shared.NAN` 주석)과 같으므로 `to_out_list` 로 타입만 맞춘다.
    """

    # ------------------------------------------------------------------
    # IndicatorSet 포트
    # ------------------------------------------------------------------
    def sma(self, values: Sequence[Decimal], period: int) -> list[float]:
        """단순이동평균 (`TA_SMA`). 워밍업 `period-1` 개는 NaN."""
        check_period(period, "sma")
        x = to_float_array(values, "sma")
        if x.size < period:
            return nan_list(x.size)
        return to_out_list(talib.SMA(x, timeperiod=period))

    def ema(self, values: Sequence[Decimal], period: int) -> list[float]:
        """지수이동평균 (`TA_EMA`). `alpha = 2/(period+1)`, 단순평균 시드."""
        check_period(period, "ema")
        x = to_float_array(values, "ema")
        if x.size < period:
            return nan_list(x.size)
        return to_out_list(talib.EMA(x, timeperiod=period))

    def rsi(self, values: Sequence[Decimal], period: int) -> list[float]:
        """상대강도지수 (`TA_RSI`). 와일더 스무딩(`alpha = 1/period`)."""
        check_period(period, "rsi")
        x = to_float_array(values, "rsi")
        if x.size <= period:
            return nan_list(x.size)
        return to_out_list(talib.RSI(x, timeperiod=period))

    def atr(
        self,
        high: Sequence[Decimal],
        low: Sequence[Decimal],
        close: Sequence[Decimal],
        period: int,
    ) -> list[float]:
        """평균 실제 범위 (`TA_ATR`). 와일더 스무딩."""
        check_period(period, "atr", minimum=1)
        check_same_length("atr", high=high, low=low, close=close)
        h = to_float_array(high, "atr.high")
        low_arr = to_float_array(low, "atr.low")
        c = to_float_array(close, "atr.close")
        if h.size <= period:
            return nan_list(h.size)
        return to_out_list(talib.ATR(h, low_arr, c, timeperiod=period))

    def macd(
        self, values: Sequence[Decimal], fast: int, slow: int, signal: int
    ) -> tuple[list[float], list[float], list[float]]:
        """MACD (`TA_MACD`) — `(macd, signal, histogram)`.

        `fast >= slow` 를 TA-Lib 은 조용히 swap 해서 계산한다. **우리는 거부한다.**
        파라미터를 뒤집어 넣은 것은 설정 실수이지 의도가 아니고, 조용히 돌아가면
        백테스트 리포트를 볼 때까지 모른다. `NumpyIndicators` 도 같이 거부한다.
        """
        check_period(fast, "macd.fast")
        check_period(slow, "macd.slow")
        check_period(signal, "macd.signal", minimum=1)
        if fast >= slow:
            raise ValidationError(f"macd: fast must be < slow (got fast={fast}, slow={slow})")

        x = to_float_array(values, "macd")
        lookback = (slow - 1) + (signal - 1)
        if x.size == 0:
            return [], [], []
        if x.size <= lookback:
            return nan_list(x.size), nan_list(x.size), nan_list(x.size)

        macd_line, signal_line, hist = talib.MACD(
            x, fastperiod=fast, slowperiod=slow, signalperiod=signal
        )
        return to_out_list(macd_line), to_out_list(signal_line), to_out_list(hist)

    def bbands(
        self, values: Sequence[Decimal], period: int, nbdev_up: float, nbdev_dn: float
    ) -> tuple[list[float], list[float], list[float]]:
        """볼린저 밴드 (`TA_BBANDS`, matype=0=SMA) — `(upper, middle, lower)`.

        편차는 모집단 표준편차다. matype 은 노출하지 않는다 (포트 docstring 참고).
        """
        check_period(period, "bbands")
        x = to_float_array(values, "bbands")
        if x.size < period:
            return nan_list(x.size), nan_list(x.size), nan_list(x.size)
        upper, middle, lower = talib.BBANDS(
            x, timeperiod=period, nbdevup=nbdev_up, nbdevdn=nbdev_dn, matype=MA_Type.SMA
        )
        return to_out_list(upper), to_out_list(middle), to_out_list(lower)

    def stoch(
        self,
        high: Sequence[Decimal],
        low: Sequence[Decimal],
        close: Sequence[Decimal],
        fastk_period: int,
        slowk_period: int,
        slowd_period: int,
    ) -> tuple[list[float], list[float]]:
        """스토캐스틱 (`TA_STOCH`, 평활 둘 다 SMA) — `(slow_k, slow_d)`."""
        check_period(fastk_period, "stoch.fastk_period")
        check_period(slowk_period, "stoch.slowk_period", minimum=1)
        check_period(slowd_period, "stoch.slowd_period", minimum=1)
        check_same_length("stoch", high=high, low=low, close=close)

        h = to_float_array(high, "stoch.high")
        low_arr = to_float_array(low, "stoch.low")
        c = to_float_array(close, "stoch.close")
        lookback = (fastk_period - 1) + (slowk_period - 1) + (slowd_period - 1)
        if h.size == 0:
            return [], []
        if h.size <= lookback:
            return nan_list(h.size), nan_list(h.size)

        slow_k, slow_d = talib.STOCH(
            h,
            low_arr,
            c,
            fastk_period=fastk_period,
            slowk_period=slowk_period,
            slowk_matype=MA_Type.SMA,
            slowd_period=slowd_period,
            slowd_matype=MA_Type.SMA,
        )
        return to_out_list(slow_k), to_out_list(slow_d)

    def adx(
        self,
        high: Sequence[Decimal],
        low: Sequence[Decimal],
        close: Sequence[Decimal],
        period: int,
    ) -> list[float]:
        """평균방향성지수 (`TA_ADX`). 와일더 스무딩, 첫 유효 인덱스 `2*period-1`."""
        check_period(period, "adx")
        check_same_length("adx", high=high, low=low, close=close)
        h = to_float_array(high, "adx.high")
        low_arr = to_float_array(low, "adx.low")
        c = to_float_array(close, "adx.close")
        if h.size <= 2 * period - 1:
            return nan_list(h.size)
        return to_out_list(talib.ADX(h, low_arr, c, timeperiod=period))
