"""정규장 세션 필터 — 프리마켓/애프터마켓 제외 (KIS_NOTES §4).

경계를 반열림 `[개장, 폐장)` 으로 고정한다. 폐장 정각을 포함시키면 폐장
동시호가 체결 하나만 담긴 새 봉(예: 20:00~20:05)이 생기고, 그 얇은 봉이
신호를 낸다. 봉 버킷이 어디서나 `[ts, ts+tf)` 인 것과도 맞춘다.
"""

from datetime import UTC, date, datetime, time

import pytest

from qus.adapters.data.session import in_regular_session
from qus.core.errors import NaiveDatetimeError
from tests.fakes.fixed_calendar import FixedCalendar

# 서머타임 기준 미국 정규장: 13:30~20:00 UTC (09:30~16:00 ET)
CAL = FixedCalendar()


def ts(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 7, day, hour, minute, tzinfo=UTC)


def test_regular_session_tick_is_kept() -> None:
    assert in_regular_session(ts(24, 15, 0), CAL) is True


def test_open_is_inclusive() -> None:
    assert in_regular_session(ts(24, 13, 30), CAL) is True


def test_close_is_exclusive() -> None:
    """폐장 정각은 밖이다 — 20:00 틱 하나로 새 봉이 열리는 것을 막는다."""
    assert in_regular_session(ts(24, 20, 0), CAL) is False
    assert in_regular_session(ts(24, 19, 59), CAL) is True


def test_premarket_is_dropped() -> None:
    assert in_regular_session(ts(24, 12, 0), CAL) is False  # 08:00 ET


def test_afterhours_is_dropped() -> None:
    """실측 증거(2026-07-24 20:55Z = 16:55 ET)가 정확히 이 경우다."""
    assert in_regular_session(ts(24, 20, 55), CAL) is False


def test_afterhours_past_midnight_utc_is_dropped() -> None:
    """20:00 ET 애프터마켓 끝자락은 UTC 로 다음 날이라 그 날 세션 밖이다."""
    assert in_regular_session(ts(25, 0, 30), CAL) is False


def test_holiday_and_weekend_are_dropped() -> None:
    assert in_regular_session(ts(25, 15, 0), CAL) is False  # 2026-07-25 는 토요일
    holiday = FixedCalendar(holidays=frozenset({date(2026, 7, 24)}))
    assert in_regular_session(ts(24, 15, 0), holiday) is False


def test_early_close_shortens_the_session() -> None:
    early = FixedCalendar(early_closes={date(2026, 7, 24): time(17, 0)})
    assert in_regular_session(ts(24, 16, 59), early) is True
    assert in_regular_session(ts(24, 17, 0), early) is False


def test_naive_datetime_is_rejected() -> None:
    """naive 를 UTC 로 짐작하지 않는다 — 시간대가 섞이는 순간 봉이 어긋난다 (규칙 3)."""
    with pytest.raises(NaiveDatetimeError):
        in_regular_session(datetime(2026, 7, 24, 15, 0), CAL)  # noqa: DTZ001


def test_non_utc_tz_is_converted() -> None:
    from datetime import timedelta, timezone

    kst = timezone(timedelta(hours=9))
    # 2026-07-25 00:00 KST = 2026-07-24 15:00 UTC → 정규장 안
    assert in_regular_session(datetime(2026, 7, 25, 0, 0, tzinfo=kst), CAL) is True
