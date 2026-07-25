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

# TA-Lib 의 `TA_IS_ZERO` 임계값(`|v| < 1e-8`). ADX 가 DX 를 정의할 수 있는지
# 판정할 때 쓴다. 파이썬의 `== 0.0` 보다 관대하며, 그 차이가 값에 반영된다.
_TA_ZERO_EPS = 1e-8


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

    def bbands(
        self, values: Sequence[Decimal], period: int, nbdev_up: float, nbdev_dn: float
    ) -> tuple[list[float], list[float], list[float]]:
        """볼린저 밴드 — `(upper, middle, lower)`.

        - `middle = SMA(x, period)`
        - `dev = 모집단 표준편차(ddof=0)` — TA-Lib `TA_STDDEV` 가 모집단이다.
          **표본 표준편차(ddof=1)를 쓰면 밴드 폭이 달라진다.** period=5 에서 실측
          2.2076 vs 2.4682 로 12% 벌어진다. 넘파이 기본이 ddof=0 이라 그냥 두면
          맞지만, 의도임을 남긴다.
        - `upper = middle + nbdev_up*dev`, `lower = middle - nbdev_dn*dev`
        - 첫 유효 인덱스는 `period - 1` (SMA 와 같다).

        TA-Lib 은 표준편차를 `sqrt(mean(x²) - mean(x)²)` 로 계산해 부동소수 오차가
        우리와 미세하게(1e-12 수준) 다르다. 교차검증 허용오차 1e-9 안이다.
        """
        check_period(period, "bbands")
        x = to_float_array(values, "bbands")
        n = x.size
        if n < period:
            return nan_list(n), nan_list(n), nan_list(n)

        window = np.lib.stride_tricks.sliding_window_view(x, period)
        mean = window.mean(axis=1)
        dev = window.std(axis=1)  # ddof=0 (모집단) — docstring 참고

        middle = np.full(n, NAN, dtype=np.float64)
        upper = np.full(n, NAN, dtype=np.float64)
        lower = np.full(n, NAN, dtype=np.float64)
        middle[period - 1 :] = mean
        upper[period - 1 :] = mean + nbdev_up * dev
        lower[period - 1 :] = mean - nbdev_dn * dev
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
        """스토캐스틱 — `(slow_k, slow_d)`. 평활은 둘 다 SMA (`TA_STOCH` matype=0).

        - `fast_k[i] = 100 * (close[i] - LL[i]) / (HH[i] - LL[i])`
          (`HH`/`LL` 은 `fastk_period` 창의 최고가/최저가)
        - `slow_k = SMA(fast_k, slowk_period)`
        - `slow_d = SMA(slow_k, slowd_period)`

        **함정 1 — 두 출력의 시작 인덱스가 같다.**
        `slow_k` 는 `(fastk-1)+(slowk-1)` 부터 계산되지만 TA-Lib 은 `slow_d` 가
        유효해지는 `(fastk-1)+(slowk-1)+(slowd-1)` 까지 **둘 다 내보내지 않는다.**
        실측(5,3,3): `slow_k` 첫 유효 인덱스가 6 이 아니라 **8** 이다. 여기서도
        맞춰 잘라낸다. 안 그러면 워밍업 길이가 갈려 첫 신호 시점이 달라진다.
        (MACD 가 세 출력을 `(slow-1)+(signal-1)` 로 맞추는 것과 같은 규약이다.)

        **함정 2 — `HH == LL` (완전 횡보 창).**
        0 으로 나누게 되는데 TA-Lib 은 이때 `fast_k = 0` 으로 둔다. NaN 이나 50 이
        아니다.
        """
        check_period(fastk_period, "stoch.fastk_period")
        check_period(slowk_period, "stoch.slowk_period", minimum=1)
        check_period(slowd_period, "stoch.slowd_period", minimum=1)
        check_same_length("stoch", high=high, low=low, close=close)

        h = to_float_array(high, "stoch.high")
        low_arr = to_float_array(low, "stoch.low")
        c = to_float_array(close, "stoch.close")
        n = h.size
        lookback = (fastk_period - 1) + (slowk_period - 1) + (slowd_period - 1)
        if n == 0:
            return [], []
        if n <= lookback:
            return nan_list(n), nan_list(n)

        # fast_k — 창별 최고/최저
        hh = np.lib.stride_tricks.sliding_window_view(h, fastk_period).max(axis=1)
        ll = np.lib.stride_tricks.sliding_window_view(low_arr, fastk_period).min(axis=1)
        diff = hh - ll
        tail = c[fastk_period - 1 :]
        # diff == 0 이면 0.0 (TA-Lib 규약, docstring 함정 2)
        raw = np.where(
            diff != 0.0, 100.0 * np.divide(tail - ll, np.where(diff != 0.0, diff, 1.0)), 0.0
        )

        fast_k = np.full(n, NAN, dtype=np.float64)
        fast_k[fastk_period - 1 :] = raw

        slow_k = _sma_core(fast_k, slowk_period, start=fastk_period - 1)
        slow_d = _sma_core(slow_k, slowd_period, start=(fastk_period - 1) + (slowk_period - 1))

        # 두 출력의 시작을 맞춘다 (docstring 함정 1)
        slow_k[:lookback] = NAN
        return to_out_list(slow_k), to_out_list(slow_d)

    def adx(
        self,
        high: Sequence[Decimal],
        low: Sequence[Decimal],
        close: Sequence[Decimal],
        period: int,
    ) -> list[float]:
        """평균방향성지수 (`TA_ADX`). 전 구간 **와일더** 스무딩이다.

        1. 방향성 이동(`i >= 1`):
           `up = high[i]-high[i-1]`, `dn = low[i-1]-low[i]`
           `+DM = up  if up > dn and up > 0 else 0`
           `-DM = dn  if dn > up and dn > 0 else 0`
           (둘이 같거나 둘 다 음수면 **둘 다 0** 이다. 한쪽을 고르지 않는다.)
        2. `TR` 은 `atr` 과 같은 정의.
        3. 와일더 누적 — **평균이 아니라 합(sum)으로, 그것도 `period-1` 개로 시드한다.**
           `TA_ADX` 는 앞 **`period-1`** 개를 감쇠 없이 더한 뒤, 그 다음 봉부터
           `s = s - s/period + today` 를 적용한다. **`period` 개로 시드하면 값이
           갈린다** — 실측으로 첫 출력부터 87.46 vs 86.48 로 어긋났다.
        4. `+DI = 100*(+DM누적)/TR누적`, `-DI` 도 같은 식.
           `DX = 100*|+DI - -DI| / (+DI + -DI)`
        5. `ADX`: 인덱스 `2*period-1` 에서 앞 `period` 개 `DX` 의 **평균**으로 시드하고,
           이후 `ADX = (ADX*(period-1) + DX)/period`.

        **함정 — DX 가 정의되지 않는 봉(`TR누적 == 0` 또는 `+DI + -DI == 0`).**
        시드 구간에서는 0 으로 치고 더하지만, 시드 이후에는 **ADX 를 갱신하지 않고
        직전 값을 그대로 내보낸다.** 0 으로 갱신하는 것과 다르다. `TA_ADX` 가
        DX 계산 전체를 `if(prevTR != 0)` 안에 두기 때문이다. 0 판정은 TA-Lib 의
        `TA_IS_ZERO`(`|v| < 1e-8`)를 그대로 쓴다.

        첫 유효 인덱스가 `2*period - 1` 인 것은 DX 자체가 `period` 개 모여야
        ADX 시드가 되기 때문이다. 실측(period=5)으로 9 를 확인했다.
        """
        check_period(period, "adx")
        check_same_length("adx", high=high, low=low, close=close)
        h = to_float_array(high, "adx.high")
        low_arr = to_float_array(low, "adx.low")
        c = to_float_array(close, "adx.close")
        n = h.size
        first = 2 * period - 1
        if n <= first:
            return nan_list(n)

        # 1. +DM / -DM / TR  (인덱스 1..n-1)
        up = h[1:] - h[:-1]
        dn = low_arr[:-1] - low_arr[1:]
        plus_dm = np.where((up > dn) & (up > 0.0), up, 0.0)
        minus_dm = np.where((dn > up) & (dn > 0.0), dn, 0.0)
        prev_close = c[:-1]
        tr = np.maximum(
            h[1:] - low_arr[1:],
            np.maximum(np.abs(h[1:] - prev_close), np.abs(low_arr[1:] - prev_close)),
        )

        # 3. 와일더 누적 — 앞 period-1 개만 감쇠 없이 더한다 (docstring 3)
        sum_tr = float(np.sum(tr[: period - 1]))
        sum_plus = float(np.sum(plus_dm[: period - 1]))
        sum_minus = float(np.sum(minus_dm[: period - 1]))

        # 4. 그 다음 봉부터 감쇠→가산 순으로 DX 를 모은다.
        #    dx_values[0] 은 원본 인덱스 `period` 의 봉에 해당한다.
        dx_values: list[float | None] = []
        for k in range(period - 1, tr.size):
            sum_tr = sum_tr - sum_tr / period + float(tr[k])
            sum_plus = sum_plus - sum_plus / period + float(plus_dm[k])
            sum_minus = sum_minus - sum_minus / period + float(minus_dm[k])
            dx_values.append(_dx(sum_plus, sum_minus, sum_tr))

        # 5. ADX — 앞 period 개 DX 의 평균으로 시드(미정의는 0 취급), 이후 와일더.
        out = np.full(n, NAN, dtype=np.float64)
        value = sum(d for d in dx_values[:period] if d is not None) / period
        out[first] = value
        for j in range(period, len(dx_values)):
            dx_j = dx_values[j]
            # 미정의면 갱신하지 않고 직전 ADX 를 그대로 낸다 (docstring 함정)
            if dx_j is not None:
                value = (value * (period - 1) + dx_j) / period
            out[first + j - period + 1] = value
        return to_out_list(out)


# ----------------------------------------------------------------------
# 내부 헬퍼
# ----------------------------------------------------------------------
def _dx(plus: float, minus: float, tr: float) -> float | None:
    """`100*|+DI - -DI|/(+DI + -DI)`. **정의되지 않으면 `None`** (0.0 이 아니다).

    `None` 과 `0.0` 을 구분하는 이유는 호출부가 둘을 다르게 다뤄야 하기 때문이다:
    ADX 시드 구간에서는 0 으로 치고 더하지만, 시드 이후에는 갱신 자체를 건너뛴다
    (`adx` docstring 의 함정 참고). 0.0 하나로 뭉뚱그리면 TA-Lib 과 갈린다.

    0 판정은 TA-Lib 의 `TA_IS_ZERO`(`|v| < 1e-8`)와 같은 임계값을 쓴다.
    """
    if abs(tr) < _TA_ZERO_EPS:
        return None
    plus_di = 100.0 * plus / tr
    minus_di = 100.0 * minus / tr
    total = plus_di + minus_di
    if abs(total) < _TA_ZERO_EPS:
        return None
    return 100.0 * abs(plus_di - minus_di) / total


def _sma_core(x: np.ndarray, period: int, *, start: int) -> np.ndarray:
    """`x[start:]` 에 SMA 를 걸어 원본 길이 배열로. 첫 값은 `start + period - 1`.

    앞부분이 NaN 인 계열(fast_k, slow_k)에 이어서 평활을 걸 때 쓴다. `sliding_window_view`
    를 NaN 구간까지 태우면 결과가 전부 NaN 이 되므로 유효 구간만 잘라 넘긴다.
    """
    n = x.size
    out = np.full(n, NAN, dtype=np.float64)
    first = start + period - 1
    if n <= first:
        return out
    if period == 1:
        out[start:] = x[start:]
        return out
    window = np.lib.stride_tricks.sliding_window_view(x[start:], period)
    out[first:] = window.mean(axis=1)
    return out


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
