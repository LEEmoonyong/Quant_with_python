"""순수 시간 계산.

**이 모듈은 거래 캘린더를 알지 못한다** (D-002). 휴장일·조기폐장·서머타임은
`MarketCalendar` 포트의 책임이고, 여기 있는 것은 캘린더 없이 계산 가능한 것뿐이다.

그래서 `floor_to_timeframe(ts, Timeframe.D1)` 은 "UTC 자정"을 돌려준다.
"그 봉이 실제 거래일인가"는 캘린더에게 물어야 한다.
"""

import math
from datetime import UTC, datetime, timedelta

from qus.core.errors import NaiveDatetimeError
from qus.core.models import Timeframe


def ensure_utc(ts: datetime) -> datetime:
    """tz-aware 임을 강제하고 UTC 로 변환한다.

    naive datetime 은 예외다. 로컬 시간대가 섞이는 순간 백테스트와 실전이
    다른 봉을 보게 되므로, 시스템 경계에서 막는다 (CLAUDE.md 규칙 3).
    """
    if ts.tzinfo is None or ts.tzinfo.utcoffset(ts) is None:
        raise NaiveDatetimeError(
            f"naive datetime 은 허용하지 않는다: {ts!r} (tz-aware UTC 로 넘길 것)"
        )
    return ts.astimezone(UTC)


def floor_to_timeframe(ts: datetime, tf: Timeframe) -> datetime:
    """`ts` 가 속한 봉의 시작 시각(UTC).

    - 장중 봉: epoch 기준 모듈로. 장중 봉 길이는 모두 한 시간을 나누므로
      UTC 자정 경계와 항상 정렬된다.
    - D1: 그 날의 UTC 자정.
    - W1: 그 주 월요일의 UTC 자정 (ISO 주 시작).

    D1/W1 이 "거래일"이 아니라 "UTC 달력일"인 것은 의도된 것이다.
    거래일 판정은 `MarketCalendar` 가 한다.
    """
    ts = ensure_utc(ts)

    if tf is Timeframe.W1:
        monday = ts.date() - timedelta(days=ts.weekday())
        return datetime(monday.year, monday.month, monday.day, tzinfo=UTC)

    if tf is Timeframe.D1:
        return datetime(ts.year, ts.month, ts.day, tzinfo=UTC)

    span = tf.seconds()
    # 1970 이전(음수 epoch)에서도 항상 내림이 되도록 math.floor 를 쓴다.
    # int() 는 0 방향으로 자르므로 음수에서 한 봉씩 밀린다.
    epoch = math.floor(ts.timestamp())
    return datetime.fromtimestamp(epoch - (epoch % span), tz=UTC)


def next_bar_open(ts: datetime, tf: Timeframe) -> datetime:
    """`ts` 가 속한 봉의 **다음** 봉 시작 시각(UTC).

    달력 기준이므로 주말·휴장일을 건너뛰지 않는다. 다음 "거래" 세션이 필요하면
    `MarketCalendar.next_session_open()` 을 쓴다.
    """
    start = floor_to_timeframe(ts, tf)
    if tf is Timeframe.W1:
        return start + timedelta(days=7)
    if tf is Timeframe.D1:
        return start + timedelta(days=1)
    return start + timedelta(seconds=tf.seconds())


def is_bar_closed(bar_ts: datetime, tf: Timeframe, now: datetime) -> bool:
    """봉 시작 시각이 `bar_ts` 인 봉이 `now` 시점에 마감되었는지.

    마감된 봉에서만 신호를 낸다 (CLAUDE.md 규칙 5). 진행 중인 봉으로 지표를
    계산하면 값이 계속 바뀌어 백테스트와 실전이 갈린다(리페인팅).
    """
    return ensure_utc(now) >= next_bar_open(ensure_utc(bar_ts), tf)
