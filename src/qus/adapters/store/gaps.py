"""결측 봉 기록 모델 (SPEC §4.4).

무결성 규칙은 "결측 봉은 **채우지 않고** `gaps` 에 기록한다"이다. 보간이나
전일 종가 복사로 구멍을 메우면 백테스트가 존재하지 않았던 체결을 만들어 낸다.
없는 데이터는 없는 채로 두고, "여기가 비어 있다"는 사실만 남긴다.

`Gap` 이 `src/qus/core/` 가 아니라 어댑터 계층에 사는 이유: 이것은 도메인
객체가 아니라 **저장소의 운영 메타데이터**다. 전략도 엔진도 `Gap` 을 모른다.
"""

from dataclasses import dataclass
from datetime import datetime

from qus.core.models import Timeframe

#: 거래일(또는 장중 봉 슬롯)인데 저장된 봉이 없다.
REASON_NO_BAR = "no_bar"


@dataclass(frozen=True, slots=True)
class Gap:
    """저장소에 비어 있는 봉 하나.

    `missing_ts` 는 "있었어야 할 봉"의 시작 시각(UTC)이고, `detected_at` 은
    그것을 발견한 시각(UTC)이다. 둘을 분리해 두면 "언제부터 비어 있었는지"와
    "언제 알아챘는지"를 따로 추적할 수 있다.
    """

    symbol: str
    tf: Timeframe
    missing_ts: datetime
    detected_at: datetime
    reason: str = REASON_NO_BAR
