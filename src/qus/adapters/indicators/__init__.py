"""adapters.indicators — 기술적 지표 (IndicatorSet 구현). numpy 가 기본, TA-Lib 은 선택 (D-010).

`TalibIndicators` 는 여기서 re-export 하지 않는다. 이 패키지를 import 하는 것만으로
TA-Lib 이 필요해지면 "기본 구현은 TA-Lib 없이 동작한다"는 규약이 깨진다.
필요할 때 `from qus.adapters.indicators.talib_set import TalibIndicators` 로 직접 가져온다.
"""

from qus.adapters.indicators.numpy_set import NumpyIndicators

__all__ = ["NumpyIndicators"]
