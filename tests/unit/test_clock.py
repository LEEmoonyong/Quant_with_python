"""순수 시간 계산 테스트.

Phase 0 DoD: "Timeframe.M5 로 임의 시각의 봉 시작 시각을 정확히 계산".
"""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from qus.core.clock import ensure_utc, floor_to_timeframe, is_bar_closed, next_bar_open
from qus.core.errors import NaiveDatetimeError
from qus.core.models import Timeframe

KST = timezone(timedelta(hours=9))


# ----------------------------------------------------------------------
# ensure_utc
# ----------------------------------------------------------------------
def test_naive_datetime_은_거부된다():
    with pytest.raises(NaiveDatetimeError):
        ensure_utc(datetime(2026, 7, 23, 14, 30))


def test_다른_시간대는_UTC_로_변환된다():
    kst = datetime(2026, 7, 24, 5, 0, tzinfo=KST)  # = 2026-07-23 20:00 UTC
    got = ensure_utc(kst)
    assert got == datetime(2026, 7, 23, 20, 0, tzinfo=UTC)
    assert got.tzinfo is UTC


def test_이미_UTC_면_그대로다():
    ts = datetime(2026, 7, 23, 14, 30, tzinfo=UTC)
    assert ensure_utc(ts) == ts


# ----------------------------------------------------------------------
# floor_to_timeframe — 장중
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("ts", "tf", "expected"),
    [
        # 정규장 개장 직후 임의 시각
        (
            datetime(2026, 7, 23, 14, 32, 47, 123456, tzinfo=UTC),
            Timeframe.M5,
            datetime(2026, 7, 23, 14, 30, tzinfo=UTC),
        ),
        # 봉 경계 정각은 그 봉의 시작이다 (다음 봉이 아니다)
        (
            datetime(2026, 7, 23, 14, 35, tzinfo=UTC),
            Timeframe.M5,
            datetime(2026, 7, 23, 14, 35, tzinfo=UTC),
        ),
        # 경계 1마이크로초 전은 아직 이전 봉
        (
            datetime(2026, 7, 23, 14, 34, 59, 999999, tzinfo=UTC),
            Timeframe.M5,
            datetime(2026, 7, 23, 14, 30, tzinfo=UTC),
        ),
        (
            datetime(2026, 7, 23, 14, 32, 47, tzinfo=UTC),
            Timeframe.M1,
            datetime(2026, 7, 23, 14, 32, tzinfo=UTC),
        ),
        (
            datetime(2026, 7, 23, 14, 47, 3, tzinfo=UTC),
            Timeframe.M15,
            datetime(2026, 7, 23, 14, 45, tzinfo=UTC),
        ),
        (
            datetime(2026, 7, 23, 14, 59, 59, tzinfo=UTC),
            Timeframe.H1,
            datetime(2026, 7, 23, 14, 0, tzinfo=UTC),
        ),
        # M3 는 시간을 20등분한다. 14:32 -> 14:30
        (
            datetime(2026, 7, 23, 14, 32, tzinfo=UTC),
            Timeframe.M3,
            datetime(2026, 7, 23, 14, 30, tzinfo=UTC),
        ),
    ],
)
def test_장중_봉_시작_시각(ts, tf, expected):
    assert floor_to_timeframe(ts, tf) == expected


def test_다른_시간대_입력도_같은_봉으로_떨어진다():
    """한국 시간으로 넣든 UTC 로 넣든 같은 봉이어야 한다."""
    utc = datetime(2026, 7, 23, 14, 32, tzinfo=UTC)
    kst = utc.astimezone(KST)
    assert floor_to_timeframe(kst, Timeframe.M5) == floor_to_timeframe(utc, Timeframe.M5)


def test_봉_시작_시각은_멱등이다():
    ts = datetime(2026, 7, 23, 14, 32, 47, tzinfo=UTC)
    once = floor_to_timeframe(ts, Timeframe.M15)
    assert floor_to_timeframe(once, Timeframe.M15) == once


# ----------------------------------------------------------------------
# floor_to_timeframe — D1 / W1
# ----------------------------------------------------------------------
def test_일봉은_UTC_자정으로_떨어진다():
    """캘린더를 모르므로 '거래일'이 아니라 'UTC 달력일'이다 (D-002)."""
    ts = datetime(2026, 7, 23, 20, 59, tzinfo=UTC)
    assert floor_to_timeframe(ts, Timeframe.D1) == datetime(2026, 7, 23, tzinfo=UTC)


def test_주봉은_그_주_월요일로_떨어진다():
    # 2026-07-23 은 목요일, 그 주 월요일은 2026-07-20
    ts = datetime(2026, 7, 23, 14, 30, tzinfo=UTC)
    assert floor_to_timeframe(ts, Timeframe.W1) == datetime(2026, 7, 20, tzinfo=UTC)


def test_월요일은_자기_자신이_주봉_시작이다():
    ts = datetime(2026, 7, 20, 0, 0, tzinfo=UTC)
    assert floor_to_timeframe(ts, Timeframe.W1) == ts


def test_일요일은_직전_월요일_주에_속한다():
    """ISO 주 기준이라 일요일이 주의 마지막이다."""
    ts = datetime(2026, 7, 26, 23, 59, tzinfo=UTC)  # 일요일
    assert floor_to_timeframe(ts, Timeframe.W1) == datetime(2026, 7, 20, tzinfo=UTC)


# ----------------------------------------------------------------------
# next_bar_open
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("tf", "expected"),
    [
        (Timeframe.M5, datetime(2026, 7, 23, 14, 35, tzinfo=UTC)),
        (Timeframe.H1, datetime(2026, 7, 23, 15, 0, tzinfo=UTC)),
        (Timeframe.D1, datetime(2026, 7, 24, tzinfo=UTC)),
        (Timeframe.W1, datetime(2026, 7, 27, tzinfo=UTC)),
    ],
)
def test_다음_봉_시작(tf, expected):
    ts = datetime(2026, 7, 23, 14, 32, tzinfo=UTC)
    assert next_bar_open(ts, tf) == expected


def test_다음_봉과의_간격은_타임프레임_길이다():
    ts = datetime(2026, 7, 23, 14, 32, tzinfo=UTC)
    for tf in Timeframe:
        gap = next_bar_open(ts, tf) - floor_to_timeframe(ts, tf)
        assert gap == timedelta(seconds=tf.seconds())


# ----------------------------------------------------------------------
# is_bar_closed — 리페인팅 방지
# ----------------------------------------------------------------------
def test_진행_중인_봉은_마감되지_않았다():
    bar_ts = datetime(2026, 7, 23, 14, 30, tzinfo=UTC)
    now = datetime(2026, 7, 23, 14, 34, 59, tzinfo=UTC)
    assert not is_bar_closed(bar_ts, Timeframe.M5, now)


def test_다음_봉_시작_시각이_되면_마감이다():
    bar_ts = datetime(2026, 7, 23, 14, 30, tzinfo=UTC)
    now = datetime(2026, 7, 23, 14, 35, tzinfo=UTC)
    assert is_bar_closed(bar_ts, Timeframe.M5, now)


def test_마감_판정도_naive_를_거부한다():
    with pytest.raises(NaiveDatetimeError):
        is_bar_closed(
            datetime(2026, 7, 23, 14, 30, tzinfo=UTC), Timeframe.M5, datetime(2026, 7, 23)
        )
