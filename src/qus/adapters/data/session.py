"""정규장 세션 판정 — 프리마켓/애프터마켓을 봉 집계에서 제외한다 (KIS_NOTES §4).

## 왜 필요한가

M1~H1 봉은 틱 집계로 만든다 (D-008). 벤더 스트림은 정규장뿐 아니라 프리마켓
(04:00 ET~)·애프터마켓(~20:00 ET) 체결까지 흘리므로, 그대로 집계하면 장중
지표가 **얇고 갭 많은 시간외 봉** 위에서 계산된다. 저장된 정규장 데이터로 돌린
백테스트와 라이브가 서로 다른 봉을 보게 되고, 그건 D-008 이 막으려는 바로 그
발산이다.

**틱 경로와 워밍업 프리로드가 같은 술어를 쓴다.** 두 경로가 갈리면 워밍업
구간과 라이브 구간이 다른 데이터로 지표를 계산한다.

## 경계는 반열림 `[개장, 폐장)`

폐장 정각을 포함시키면 폐장 동시호가 체결 하나만 담긴 새 봉(예: M5 의
20:00~20:05)이 열리고, 그 얇은 봉이 신호를 낸다. 봉 버킷이 어디서나
`[ts, ts+tf)` 인 것과도 맞는다.

## 왜 `ts.date()` 하나로 충분한가

정규장(09:30~16:00 ET = 13:30~20:00 또는 14:30~21:00 UTC)은 UTC 로도 같은
날짜 안에 있다. UTC 날짜가 넘어가는 시각(00:00~01:00 UTC)은 전날 애프터마켓
구간이라 어차피 버려야 하고, 그 날짜의 세션 경계로 판정해도 결과는 같다
(다음 날 세션 밖 → False, 또는 휴장 → False).
"""

from datetime import datetime

from qus.core.clock import ensure_utc
from qus.core.ports import MarketCalendar


def in_regular_session(ts: datetime, calendar: MarketCalendar) -> bool:
    """`ts` 가 그 날 정규장 `[개장, 폐장)` 안이면 True. 휴장일이면 False.

    조기폐장일은 `session_bounds` 가 단축된 폐장을 돌려주므로 자동으로 반영된다.
    """
    moment = ensure_utc(ts)
    bounds = calendar.session_bounds(moment.date())
    if bounds is None:
        return False
    open_ts, close_ts = bounds
    return open_ts <= moment < close_ts
