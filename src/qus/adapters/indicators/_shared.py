"""두 `IndicatorSet` 구현이 함께 쓰는 입력 검증 / 변환 헬퍼.

여기에 모아 두는 이유: `NumpyIndicators` 와 `TalibIndicators` 가 **같은 입력에 대해
같은 예외와 같은 길이의 출력**을 내야 교차검증이 의미를 갖기 때문이다. 검증이
두 파일에 복사되어 있으면 한쪽만 고쳐지고 조용히 갈린다.

이 모듈은 numpy 만 import 한다. TA-Lib 이 없는 환경에서도 반드시 동작해야 한다 (D-010).
"""

from collections.abc import Sequence
from decimal import Decimal

import numpy as np

from qus.core.errors import ValidationError

# 워밍업이 부족한 앞부분을 채우는 값.
#
# 0.0 으로 채우면 "지표가 0 이다"와 "아직 값이 없다"를 구분할 수 없고, 전략이
# 워밍업 구간에서 신호를 내버린다(SMA 가 0 이면 항상 골든크로스로 보인다).
# 길이를 줄여서 돌려주면 이번엔 봉 인덱스와 지표 인덱스가 어긋난다.
# 그래서 **길이는 입력과 같게 유지하고 앞부분만 NaN** 으로 둔다. TA-Lib 파이썬
# 래퍼도 같은 규약을 쓰므로 두 구현의 출력이 인덱스까지 그대로 맞는다.
NAN = float("nan")


def to_float_array(values: Sequence[Decimal], name: str) -> np.ndarray:
    """`Sequence[Decimal]` → `np.ndarray[float64]`.

    **Decimal→float 변환은 여기(=지표 어댑터 진입부)에서만 일어난다** (D-007).
    지표값은 "판단에 쓰는 숫자"이므로 float 가 맞고, 그 결과가 다시 주문 가격으로
    쓰이는 것은 D-007 이 금지한다.
    """
    try:
        return np.asarray([float(v) for v in values], dtype=np.float64)
    except (TypeError, ValueError, ArithmeticError) as exc:
        raise ValidationError(f"{name}: non-numeric value in input series") from exc


def to_out_list(array: np.ndarray) -> list[float]:
    """계산 결과 배열 → `list[float]`.

    `ndarray.tolist()` 대신 이 함수를 쓰는 이유는 반환 타입이 `list[float]` 로
    확정되어야 하기 때문이다(numpy 스텁의 `tolist()` 는 `Any` 다). 워밍업 구간의
    NaN 은 그대로 넘어간다.
    """
    return [float(v) for v in array]


def nan_list(length: int) -> list[float]:
    """전부 NaN 인 길이 `length` 의 리스트."""
    return [NAN] * length


def check_period(period: int, name: str, *, minimum: int = 2) -> None:
    """기간 하한 검사.

    하한을 TA-Lib 의 것과 똑같이 잡는다: `SMA`/`EMA`/`RSI`/`MACD` 의 fast·slow 는 2,
    `ATR` 과 `MACD` 의 signal 은 1. TA-Lib 은 범위를 벗어나면 `TA_BAD_PARAM` 으로
    거부한다. `NumpyIndicators` 가 더 관대하면 `indicators.impl` 을 바꾸는 순간
    같은 설정이 한쪽에서만 터진다. **더 느슨한 쪽에 맞추지 않고 더 엄한 쪽에 맞춘다.**
    """
    if period < minimum:
        raise ValidationError(f"{name}: period must be >= {minimum} (got {period})")


def check_same_length(name: str, **series: Sequence[Decimal]) -> None:
    """HLC 처럼 여러 계열을 받는 지표의 길이 일치 검사.

    길이가 다르면 봉 정렬이 이미 깨진 것이다. 짧은 쪽에 맞춰 잘라내면 어긋난
    채로 계산이 끝까지 돌아가므로, 여기서 실패시킨다.
    """
    lengths = {key: len(value) for key, value in series.items()}
    if len(set(lengths.values())) > 1:
        raise ValidationError(f"{name}: input series length mismatch {lengths}")
