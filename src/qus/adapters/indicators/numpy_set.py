"""`IndicatorSet` 포트의 numpy 구현 — **기본 구현** (D-010).

TA-Lib 은 C 라이브러리 컴파일이 필요해 환경에 따라 설치가 막힌다. 그래서 기본은
numpy 만 쓰는 이 구현이고, `TalibIndicators` 는 선택 설치다. **이 모듈은 TA-Lib 이
없는 환경에서도 반드시 동작해야 한다.**

## 공식은 TA-Lib 을 기준으로 맞춘다 — 여기가 이 파일의 핵심

두 구현이 같은 입력에 다른 값을 내면 `indicators.impl` 을 바꾸는 것만으로 백테스트
결과가 갈린다. 그래서 스무딩 공식·시드·워밍업 길이를 **TA-Lib 의 것과 한 자리까지
동일하게** 맞췄다. 각 함수 docstring 에 어느 공식을 왜 썼는지 남겨 둔다. 나중에 두
구현의 값이 갈릴 때 이 주석이 유일한 단서다.

요약:

| 지표 | 스무딩 계수 | 시드 | 첫 유효 인덱스 |
|---|---|---|---|
| `sma` | — | — | `period - 1` |
| `ema` | `alpha = 2/(period+1)` | 앞 `period` 개의 단순평균 | `period - 1` |
| `rsi` | **와일더** `alpha = 1/period` | 앞 `period` 개 변화량의 단순평균 | `period` |
| `atr` | **와일더** `alpha = 1/period` | 앞 `period` 개 TR 의 단순평균 | `period` |
| `macd` | `alpha = 2/(n+1)` (EMA 3회) | 각 EMA 마다 단순평균 | `(slow-1) + (signal-1)` |

`rsi`/`atr` 만 와일더(`1/n`)인 것은 오타가 아니다. TA-Lib 이 그렇게 되어 있고,
와일더가 원 논문에서 그렇게 정의했기 때문이다. `ema`/`macd` 에 `1/n` 을 쓰거나
`rsi`/`atr` 에 `2/(n+1)` 을 쓰면 값이 미묘하게 어긋난다.

입력은 `Sequence[Decimal]`, 출력은 `list[float]` 이며 Decimal→float 변환은 이
구현체 안에서만 일어난다 (D-007).
"""

from collections.abc import Sequence
from decimal import Decimal

import numpy as np

from qus.adapters.indicators._shared import (
    NAN,
    check_period,
    check_same_length,
    nan_list,
    to_float_array,
    to_out_list,
)
from qus.core.errors import ValidationError

# TA-Lib 이 "gain+loss 가 사실상 0" 으로 판정하는 임계값(ta_RSI.c 의 리터럴).
# 완전 횡보 구간에서 0/0 이 되는 것을 막는다. 이 값을 그대로 써야 TA-Lib 과 같은
# 0.0 이 나온다.
_RSI_ZERO_EPS = 1e-14


class NumpyIndicators:
    """numpy 만 쓰는 `IndicatorSet` 구현. 항상 동작하는 기본값이다."""

    # ------------------------------------------------------------------
    # IndicatorSet 포트
    # ------------------------------------------------------------------
    def sma(self, values: Sequence[Decimal], period: int) -> list[float]:
        """단순이동평균.

        공식: `SMA[i] = mean(x[i-period+1 : i+1])`.
        스무딩이 없으므로 TA-Lib 과 정의가 같다. 워밍업은 `period - 1` 개이며 그
        구간은 NaN 이다(입력과 길이를 맞추기 위함 — `_shared.NAN` 주석 참고).
        """
        check_period(period, "sma")
        x = to_float_array(values, "sma")
        out = np.full(x.size, NAN, dtype=np.float64)
        if x.size >= period:
            window = np.lib.stride_tricks.sliding_window_view(x, period)
            out[period - 1 :] = window.mean(axis=1)
        return to_out_list(out)

    def ema(self, values: Sequence[Decimal], period: int) -> list[float]:
        """지수이동평균.

        **`alpha = 2/(period+1)`, 시드는 앞 `period` 개의 단순평균.**
        (와일더 `1/n` 이 아니다. TA-Lib 의 `TA_EMA` 가 `PER_TO_K = 2/(n+1)` 를 쓰고
        `TA_INT_EMA` 가 첫 `n` 개의 단순평균으로 시작하기 때문이다.)

        점화식: `EMA[i] = alpha*x[i] + (1-alpha)*EMA[i-1]`, 첫 값은 인덱스
        `period-1` 에 놓인다.
        """
        check_period(period, "ema")
        x = to_float_array(values, "ema")
        return to_out_list(_ema_core(x, period, start=0))

    def rsi(self, values: Sequence[Decimal], period: int) -> list[float]:
        """상대강도지수.

        **와일더 스무딩(`alpha = 1/period`)** 을 쓴다. TA-Lib 의 `TA_RSI` 와 같다.

        - 시드(인덱스 `period`): 앞 `period` 개 변화량의 단순평균
          `avgGain = sum(max(delta,0))/period`, `avgLoss = sum(max(-delta,0))/period`
        - 이후: `avg = (avg*(period-1) + 이번값) / period`  ← 와일더
        - `RSI = 100 * avgGain / (avgGain + avgLoss)`
          (`100 - 100/(1+RS)` 와 대수적으로 같지만, 분모가 0 이 되는 경우를 따로
          다루지 않아도 되는 이 형태를 TA-Lib 이 쓴다.)
        - `avgGain + avgLoss` 가 사실상 0 인 완전 횡보 구간에서는 **0.0** 이다.
          TA-Lib 이 그렇게 낸다. 50.0 이 아니다.

        단순 지수평활(`2/(n+1)`)로 만들면 값이 미묘하게 달라져 백테스트가 갈린다 (D-010).
        """
        check_period(period, "rsi")
        x = to_float_array(values, "rsi")
        n = x.size
        if n <= period:
            # 변화량이 `period` 개도 안 되면 시드조차 만들 수 없다.
            return nan_list(n)

        out = np.full(n, NAN, dtype=np.float64)
        delta = np.diff(x)  # delta[k] 는 x[k+1] - x[k]

        seed = delta[:period]
        avg_gain = float(np.sum(np.where(seed > 0.0, seed, 0.0))) / period
        avg_loss = float(np.sum(np.where(seed < 0.0, -seed, 0.0))) / period
        out[period] = _rsi_value(avg_gain, avg_loss)

        # 와일더 점화식은 이전 값에 의존하므로 벡터화할 수 없다. 순차 루프가 맞다.
        for i in range(period + 1, n):
            change = float(delta[i - 1])
            gain = change if change > 0.0 else 0.0
            loss = -change if change < 0.0 else 0.0
            avg_gain = (avg_gain * (period - 1) + gain) / period
            avg_loss = (avg_loss * (period - 1) + loss) / period
            out[i] = _rsi_value(avg_gain, avg_loss)

        return to_out_list(out)

    def atr(
        self,
        high: Sequence[Decimal],
        low: Sequence[Decimal],
        close: Sequence[Decimal],
        period: int,
    ) -> list[float]:
        """평균 실제 범위.

        **와일더 스무딩(`alpha = 1/period`)**. TA-Lib 의 `TA_ATR` 과 같다.

        - `TR[i] = max(high[i]-low[i], |high[i]-close[i-1]|, |low[i]-close[i-1]|)`
          (`i >= 1`. 인덱스 0 은 전일 종가가 없어 TR 이 정의되지 않는다.)
        - 시드(인덱스 `period`): `TR[1..period]` 의 단순평균
        - 이후: `ATR[i] = (ATR[i-1]*(period-1) + TR[i]) / period`  ← 와일더

        `period == 1` 이면 TA-Lib 은 스무딩 없이 TR 을 그대로 낸다. 여기서도 같다.
        """
        check_period(period, "atr", minimum=1)
        check_same_length("atr", high=high, low=low, close=close)
        h = to_float_array(high, "atr.high")
        low_arr = to_float_array(low, "atr.low")
        c = to_float_array(close, "atr.close")
        n = h.size
        if n <= period:
            return nan_list(n)

        out = np.full(n, NAN, dtype=np.float64)
        # tr[i] (i>=1). 인덱스 0 은 쓰지 않는다.
        prev_close = c[:-1]
        tr_tail = np.maximum(
            h[1:] - low_arr[1:],
            np.maximum(np.abs(h[1:] - prev_close), np.abs(low_arr[1:] - prev_close)),
        )

        if period == 1:
            out[1:] = tr_tail
            return to_out_list(out)

        value = float(np.mean(tr_tail[:period]))
        out[period] = value
        for i in range(period + 1, n):
            value = (value * (period - 1) + float(tr_tail[i - 1])) / period
            out[i] = value

        return to_out_list(out)

    def macd(
        self, values: Sequence[Decimal], fast: int, slow: int, signal: int
    ) -> tuple[list[float], list[float], list[float]]:
        """MACD — `(macd, signal, histogram)`.

        전부 `alpha = 2/(n+1)` 의 EMA 다. 와일더가 아니다 (TA-Lib `TA_MACD` 와 동일).

        - `macd = EMA(x, fast) - EMA(x, slow)`
        - `signal = EMA(macd, signal)`
          시드는 `macd` 가 처음 유효해지는 인덱스(`slow-1`)부터 센 `signal` 개의 단순평균.
        - `histogram = macd - signal`

        **함정 — 빠른 EMA 의 시드 위치가 `EMA(x, fast)` 와 다르다.**
        `talib.MACD(x,12,26,9)` 의 MACD 선은 `talib.EMA(x,12) - talib.EMA(x,26)` 과
        **같지 않다.** 실측으로 0.17 까지 벌어진다. 원인은 `TA_INT_MACD` 가 두 EMA 를
        모두 `startIdx - lookbackSignal`(= `slow-1`)에서 출력이 시작되도록 호출하기
        때문이다. 그래서 빠른 EMA 는 인덱스 0 이 아니라 **`slow-fast`** 에서 단순평균
        시드를 잡고, 인덱스 `slow-1` 에서의 값이 `SMA(x, fast)[slow-1]` 이 된다.
        (느린 EMA 는 시드 위치가 0 이라 일반 EMA 와 같다.)
        무심코 `self.ema(...)` 두 개를 빼면 여기서 TA-Lib 과 갈린다.

        **워밍업 규약**: TA-Lib 은 세 출력 모두를 `(slow-1) + (signal-1)` 인덱스부터
        낸다. `macd` 선 자체는 `slow-1` 부터 계산 가능하지만 TA-Lib 이 그 구간을
        내보내지 않으므로, 여기서도 잘라내 NaN 으로 둔다. 안 그러면 두 구현의
        워밍업 길이가 달라져 전략이 보는 첫 신호 시점이 갈린다.
        """
        check_period(fast, "macd.fast")
        check_period(slow, "macd.slow")
        check_period(signal, "macd.signal", minimum=1)
        if fast >= slow:
            raise ValidationError(f"macd: fast must be < slow (got fast={fast}, slow={slow})")

        x = to_float_array(values, "macd")
        n = x.size
        lookback = (slow - 1) + (signal - 1)
        if n == 0:
            return [], [], []
        if n <= lookback:
            return nan_list(n), nan_list(n), nan_list(n)

        # 빠른 EMA 의 시드를 `slow-fast` 로 미뤄 두 EMA 의 첫 출력 인덱스를 `slow-1` 로
        # 맞춘다. TA-Lib 이 그렇게 한다 (docstring 의 '함정' 참고).
        macd_line = _ema_core(x, fast, start=slow - fast) - _ema_core(x, slow, start=0)
        signal_line = _ema_core(macd_line, signal, start=slow - 1)

        # TA-Lib 과 워밍업 시작점을 맞춘다 (docstring 참고).
        macd_line[:lookback] = NAN
        hist = macd_line - signal_line
        return to_out_list(macd_line), to_out_list(signal_line), to_out_list(hist)


# ----------------------------------------------------------------------
# 내부 헬퍼
# ----------------------------------------------------------------------
def _ema_core(x: np.ndarray, period: int, *, start: int) -> np.ndarray:
    """`x[start:]` 에 대해 EMA 를 계산해 원본 길이의 배열로 돌려준다.

    `alpha = 2/(period+1)`, 시드는 `x[start : start+period]` 의 단순평균이고 첫 값은
    인덱스 `start + period - 1` 에 놓인다. `start` 는 MACD 의 시그널선처럼 앞부분이
    NaN 인 계열을 넘길 때 쓴다.
    """
    n = x.size
    out = np.full(n, NAN, dtype=np.float64)
    first = start + period - 1
    if n <= first:
        return out

    alpha = 2.0 / (period + 1)
    value = float(np.mean(x[start : start + period]))
    out[first] = value
    # EMA 는 이전 값에 의존하는 점화식이라 벡터화가 불가능하다.
    for i in range(first + 1, n):
        value = (float(x[i]) - value) * alpha + value
        out[i] = value
    return out


def _rsi_value(avg_gain: float, avg_loss: float) -> float:
    """`100 * avgGain / (avgGain + avgLoss)`. 분모가 사실상 0 이면 0.0 (TA-Lib 규약)."""
    total = avg_gain + avg_loss
    if total < _RSI_ZERO_EPS:
        return 0.0
    return 100.0 * (avg_gain / total)
