"""walk-forward 분할 유틸 테스트.

네트워크·파일 I/O 없음. 시간 계산만 하므로 결과가 완전히 결정적이다.

가장 중요한 테스트는 `test_train_and_test_never_overlap` 이다. 훈련 구간이
검증 구간을 조금이라도 침범하면 out-of-sample 이 아니고, 그 위에서 나온
성과표는 전부 거짓말이 된다.
"""

from datetime import UTC, date, datetime, timedelta, timezone
from itertools import pairwise

import pytest

from qus.core.errors import ConfigError, NaiveDatetimeError, ValidationError
from qus.research.walk_forward import WalkForwardWindow, split
from tests.fakes.fixed_calendar import FixedCalendar

YEAR = timedelta(days=365)


def utc(y: int, m: int = 1, d: int = 1) -> datetime:
    return datetime(y, m, d, tzinfo=UTC)


# ----------------------------------------------------------------------
# 핵심 불변식
# ----------------------------------------------------------------------
@pytest.mark.parametrize("anchored", [False, True])
@pytest.mark.parametrize(
    ("train", "test", "step"),
    [
        (YEAR * 3, YEAR, None),
        (YEAR * 3, YEAR, YEAR),
        (YEAR * 2, timedelta(days=90), timedelta(days=30)),  # step < test → 겹치는 스윕
        (timedelta(days=500), timedelta(days=7), timedelta(days=200)),
    ],
)
def test_train_and_test_never_overlap(anchored, train, test, step):
    """어떤 조합에서도 훈련 구간과 검증 구간은 겹치지 않는다."""
    windows = split(utc(2010), utc(2020), train=train, test=test, step=step, anchored=anchored)

    assert windows
    for w in windows:
        assert w.train_start < w.train_end
        assert w.train_end <= w.test_start  # ★ 절대 불변식
        assert w.test_start < w.test_end


@pytest.mark.parametrize("anchored", [False, True])
def test_all_windows_inside_range(anchored):
    """모든 구간이 [start, end) 안에 들어간다."""
    start, end = utc(2010), utc(2020)
    windows = split(start, end, train=YEAR * 3, test=YEAR, anchored=anchored)

    for w in windows:
        assert w.train_start >= start
        assert w.test_end <= end


@pytest.mark.parametrize("anchored", [False, True])
def test_windows_are_chronological(anchored):
    windows = split(utc(2010), utc(2020), train=YEAR * 3, test=YEAR, anchored=anchored)

    test_starts = [w.test_start for w in windows]
    assert test_starts == sorted(test_starts)
    train_ends = [w.train_end for w in windows]
    assert train_ends == sorted(train_ends)


# ----------------------------------------------------------------------
# 윈도우 개수 — 손으로 센 값
# ----------------------------------------------------------------------
def test_window_count_matches_hand_count():
    """10년 구간, train 3년 / test 1년 / step 1년 → 7개.

    손으로 세면: 2010-01-01 ~ 2020-01-01 은 3652일(윤년 2012·2016 포함)이다.
    i번째 윈도우의 끝 = i*365 + (3+1)*365 = i*365 + 1460 일.
    이것이 3652 이하여야 하므로 i <= (3652-1460)/365 = 6.005 → i = 0..6 → 7개.
    """
    windows = split(utc(2010), utc(2020), train=YEAR * 3, test=YEAR, step=YEAR)

    assert (utc(2020) - utc(2010)).days == 3652
    assert len(windows) == 7
    assert windows[0].train_start == utc(2010)
    assert windows[0].test_end == utc(2010) + YEAR * 4
    assert windows[-1].test_end <= utc(2020)
    assert windows[-1].test_end + YEAR > utc(2020)


def test_step_defaults_to_test_so_test_windows_tile():
    """step 기본값은 test → 검증 구간이 겹치지 않고 이어붙는다."""
    windows = split(utc(2010), utc(2020), train=YEAR * 3, test=YEAR)

    for prev, cur in pairwise(windows):
        assert prev.test_end == cur.test_start


# ----------------------------------------------------------------------
# anchored / rolling
# ----------------------------------------------------------------------
def test_anchored_keeps_train_start_fixed_and_grows_train_end():
    windows = split(utc(2010), utc(2020), train=YEAR * 3, test=YEAR, anchored=True)

    assert len({w.train_start for w in windows}) == 1
    assert windows[0].train_start == utc(2010)
    for prev, cur in pairwise(windows):
        assert cur.train_end > prev.train_end
        assert cur.train_end - cur.train_start > prev.train_end - prev.train_start


def test_rolling_keeps_train_length_constant():
    windows = split(utc(2010), utc(2020), train=YEAR * 3, test=YEAR, anchored=False)

    assert {w.train_end - w.train_start for w in windows} == {YEAR * 3}
    for prev, cur in pairwise(windows):
        assert cur.train_start > prev.train_start


def test_anchored_and_rolling_share_the_same_test_windows():
    """훈련 구간만 다르고 검증 구간은 동일해야 비교가 성립한다."""
    kwargs = {"train": YEAR * 3, "test": YEAR, "step": YEAR}
    rolling = split(utc(2010), utc(2020), anchored=False, **kwargs)
    anchored = split(utc(2010), utc(2020), anchored=True, **kwargs)

    assert [(w.test_start, w.test_end) for w in rolling] == [
        (w.test_start, w.test_end) for w in anchored
    ]


# ----------------------------------------------------------------------
# 잘라내지 않고 버린다
# ----------------------------------------------------------------------
def test_last_window_is_dropped_when_it_exceeds_end():
    """end 를 넘는 윈도우는 잘라내지 않고 버린다."""
    # train 300일 + test 100일 = 400일, step 100일. 구간이 750일이므로
    # 끝이 400/500/600/700일인 4개까지만 들어가고, 800일짜리 5번째는 버려진다.
    start = utc(2010)
    windows = split(
        start,
        start + timedelta(days=750),
        train=timedelta(days=300),
        test=timedelta(days=100),
        step=timedelta(days=100),
    )

    assert all(w.test_end - w.test_start == timedelta(days=100) for w in windows)
    assert windows[-1].test_end <= start + timedelta(days=750)
    # 잘린 짧은 검증 구간이 하나라도 있으면 실패한다.
    assert len({w.test_end - w.test_start for w in windows}) == 1


def test_exactly_fitting_range_yields_one_window():
    start = utc(2010)
    windows = split(
        start,
        start + timedelta(days=400),
        train=timedelta(days=300),
        test=timedelta(days=100),
    )

    assert len(windows) == 1
    assert windows[0].test_end == start + timedelta(days=400)


def test_one_day_short_range_yields_config_error():
    start = utc(2010)
    with pytest.raises(ConfigError):
        split(
            start,
            start + timedelta(days=399),
            train=timedelta(days=300),
            test=timedelta(days=100),
        )


# ----------------------------------------------------------------------
# 설정 오류
# ----------------------------------------------------------------------
def test_range_too_short_raises_config_error():
    """윈도우가 하나도 안 나오면 빈 리스트가 아니라 예외."""
    with pytest.raises(ConfigError):
        split(utc(2010), utc(2011), train=YEAR * 3, test=YEAR)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"train": timedelta(0), "test": YEAR},
        {"train": -YEAR, "test": YEAR},
        {"train": YEAR, "test": timedelta(0)},
        {"train": YEAR, "test": -YEAR},
        {"train": YEAR, "test": YEAR, "step": timedelta(0)},
        {"train": YEAR, "test": YEAR, "step": -YEAR},
    ],
)
def test_non_positive_durations_raise_config_error(kwargs):
    with pytest.raises(ConfigError):
        split(utc(2010), utc(2020), **kwargs)


def test_end_not_after_start_raises_config_error():
    with pytest.raises(ConfigError):
        split(utc(2020), utc(2010), train=YEAR, test=YEAR)
    with pytest.raises(ConfigError):
        split(utc(2010), utc(2010), train=YEAR, test=YEAR)


# ----------------------------------------------------------------------
# naive datetime 거부
# ----------------------------------------------------------------------
def test_naive_start_is_rejected():
    with pytest.raises(NaiveDatetimeError):
        split(datetime(2010, 1, 1), utc(2020), train=YEAR, test=YEAR)


def test_naive_end_is_rejected():
    with pytest.raises(NaiveDatetimeError):
        split(utc(2010), datetime(2020, 1, 1), train=YEAR, test=YEAR)


def test_non_utc_input_is_normalised_to_utc():
    tz = timezone(timedelta(hours=9))
    windows = split(
        datetime(2010, 1, 1, 9, tzinfo=tz),
        datetime(2020, 1, 1, 9, tzinfo=tz),
        train=YEAR * 3,
        test=YEAR,
    )

    assert windows[0].train_start == utc(2010)
    assert all(w.train_start.tzinfo is UTC for w in windows)


# ----------------------------------------------------------------------
# WalkForwardWindow 자체
# ----------------------------------------------------------------------
def test_window_rejects_overlapping_bounds():
    with pytest.raises(ValidationError):
        WalkForwardWindow(
            train_start=utc(2010),
            train_end=utc(2013),
            test_start=utc(2012),  # 훈련 구간을 침범한다
            test_end=utc(2014),
        )


def test_window_rejects_naive_bounds():
    with pytest.raises(NaiveDatetimeError):
        WalkForwardWindow(
            train_start=datetime(2010, 1, 1),
            train_end=utc(2013),
            test_start=utc(2013),
            test_end=utc(2014),
        )


def test_window_is_frozen():
    w = WalkForwardWindow(utc(2010), utc(2013), utc(2013), utc(2014))
    with pytest.raises(AttributeError):
        w.train_start = utc(2011)  # type: ignore[misc]


def test_window_spans():
    w = WalkForwardWindow(utc(2010), utc(2013), utc(2013), utc(2014))
    assert w.train_span == utc(2013) - utc(2010)
    assert w.test_span == utc(2014) - utc(2013)


# ----------------------------------------------------------------------
# 거래일 기준 (MarketCalendar 주입)
# ----------------------------------------------------------------------
def test_calendar_split_counts_trading_days_only():
    """캘린더를 주면 train/test 는 달력일이 아니라 거래일 개수로 읽힌다."""
    cal = FixedCalendar()
    windows = split(
        utc(2020),
        utc(2021),
        train=timedelta(days=20),
        test=timedelta(days=5),
        calendar=cal,
    )

    assert windows
    for w in windows:
        sessions = cal.sessions_between(w.train_start.date(), w.train_end.date())
        # train_end 는 다음 거래일의 자정이므로 그 날은 훈련에 포함되지 않는다.
        assert len([d for d in sessions if d < w.train_end.date()]) == 20
        test_sessions = [
            d
            for d in cal.sessions_between(w.test_start.date(), w.test_end.date())
            if d < w.test_end.date()
        ]
        assert len(test_sessions) == 5


def test_calendar_split_never_overlaps():
    cal = FixedCalendar()
    windows = split(
        utc(2020),
        utc(2021),
        train=timedelta(days=20),
        test=timedelta(days=5),
        calendar=cal,
    )

    for w in windows:
        assert w.train_end <= w.test_start
    for prev, cur in pairwise(windows):
        assert cur.test_start >= prev.test_end


def test_calendar_split_stays_inside_range():
    cal = FixedCalendar()
    start, end = utc(2020), utc(2021)
    windows = split(start, end, train=timedelta(days=20), test=timedelta(days=5), calendar=cal)

    for w in windows:
        assert w.train_start >= start
        assert w.test_end <= end


def test_calendar_split_anchored_fixes_train_start():
    cal = FixedCalendar()
    windows = split(
        utc(2020),
        utc(2021),
        train=timedelta(days=20),
        test=timedelta(days=5),
        calendar=cal,
        anchored=True,
    )

    assert len({w.train_start for w in windows}) == 1


def test_calendar_split_rejects_sub_day_durations():
    cal = FixedCalendar()
    with pytest.raises(ConfigError):
        split(
            utc(2020),
            utc(2021),
            train=timedelta(days=20, hours=3),
            test=timedelta(days=5),
            calendar=cal,
        )


def test_calendar_split_too_few_sessions_raises_config_error():
    cal = FixedCalendar()
    with pytest.raises(ConfigError):
        split(
            utc(2020, 1, 1),
            utc(2020, 1, 20),
            train=timedelta(days=20),
            test=timedelta(days=5),
            calendar=cal,
        )


def test_calendar_split_skips_holidays():
    """휴장일은 훈련·검증 어느 쪽에도 세지 않는다."""
    holidays = frozenset({date(2020, 1, 20), date(2020, 2, 17)})
    cal = FixedCalendar(holidays=holidays)
    windows = split(
        utc(2020),
        utc(2021),
        train=timedelta(days=20),
        test=timedelta(days=5),
        calendar=cal,
    )

    for w in windows:
        covered = cal.sessions_between(w.train_start.date(), w.test_end.date())
        assert not (holidays & set(covered))
