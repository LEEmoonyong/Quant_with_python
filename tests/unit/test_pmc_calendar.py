"""PmcCalendar 어댑터 테스트 (D-002).

여기서는 **실제** `pandas_market_calendars` 데이터를 쓴다. core 단위 테스트가
`tests/fakes/fixed_calendar.py` 만 쓰는 것과 대비되는 지점이다 — 이 어댑터의
존재 이유가 "진짜 휴장일·조기폐장·서머타임을 아는 것"이므로, 가짜로 검증하면
검증할 것이 남지 않는다.

고정 날짜는 전부 2024년(확정된 과거)이라 데이터가 바뀌어 흔들리지 않는다.
"""

from datetime import UTC, date, datetime

import pytest

from qus.adapters.calendar.pmc_calendar import PmcCalendar
from qus.core import ports
from qus.core.errors import DataError, NaiveDatetimeError


@pytest.fixture(scope="module")
def cal() -> PmcCalendar:
    return PmcCalendar()


def utc(y: int, m: int, d: int, hh: int = 0, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=UTC)


# ----------------------------------------------------------------------
# 포트 계약
# ----------------------------------------------------------------------
def test_MarketCalendar_포트를_만족한다(cal):
    assert isinstance(cal, ports.MarketCalendar)


# ----------------------------------------------------------------------
# is_trading_day
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("day", "expected", "이유"),
    [
        (date(2024, 7, 8), True, "평범한 월요일"),
        (date(2024, 7, 6), False, "토요일"),
        (date(2024, 7, 7), False, "일요일"),
        (date(2024, 7, 4), False, "독립기념일(목) 휴장"),
        (date(2024, 7, 3), True, "독립기념일 전날은 조기폐장이지 휴장이 아니다"),
        (date(2024, 1, 1), False, "새해"),
        (date(2024, 11, 28), False, "추수감사절"),
        (date(2024, 11, 29), True, "추수감사절 다음날은 조기폐장"),
        (date(2024, 12, 25), False, "성탄절"),
        (date(2024, 6, 19), False, "준틴스(2022년부터 휴장)"),
    ],
)
def test_거래일_판정(cal, day, expected, 이유):
    assert cal.is_trading_day(day) is expected, 이유


# ----------------------------------------------------------------------
# session_bounds — 서머타임 / 조기폐장
# ----------------------------------------------------------------------
def test_서머타임_기간의_정규장은_13시30분_20시_UTC(cal):
    """EDT(UTC-4): 09:30~16:00 ET = 13:30~20:00 UTC."""
    assert cal.session_bounds(date(2024, 7, 8)) == (
        utc(2024, 7, 8, 13, 30),
        utc(2024, 7, 8, 20, 0),
    )


def test_겨울시간_정규장은_14시30분_21시_UTC(cal):
    """EST(UTC-5): 09:30~16:00 ET = 14:30~21:00 UTC. 시간대를 하드코딩하면 여기서 깨진다."""
    assert cal.session_bounds(date(2024, 1, 8)) == (
        utc(2024, 1, 8, 14, 30),
        utc(2024, 1, 8, 21, 0),
    )


@pytest.mark.parametrize(
    ("day", "close"),
    [
        (date(2024, 7, 3), utc(2024, 7, 3, 17, 0)),  # 13:00 EDT
        (date(2024, 11, 29), utc(2024, 11, 29, 18, 0)),  # 13:00 EST
        (date(2024, 12, 24), utc(2024, 12, 24, 18, 0)),  # 13:00 EST
    ],
)
def test_조기폐장일은_단축된_폐장시각을_준다(cal, day, close):
    bounds = cal.session_bounds(day)
    assert bounds is not None
    assert bounds[1] == close


def test_휴장일의_session_bounds_는_None(cal):
    assert cal.session_bounds(date(2024, 7, 4)) is None
    assert cal.session_bounds(date(2024, 7, 6)) is None


def test_반환값은_pandas_Timestamp_가_아닌_순수_datetime(cal):
    """Timestamp 는 datetime 의 서브클래스라 isinstance 로는 안 잡힌다.

    그대로 흘려보내면 도메인 객체 안에 pandas 타입이 스며든다 (D-001 의 취지).
    """
    bounds = cal.session_bounds(date(2024, 7, 8))
    assert bounds is not None
    for ts in bounds:
        assert type(ts) is datetime
        assert ts.tzinfo is UTC


# ----------------------------------------------------------------------
# next_session_open
# ----------------------------------------------------------------------
def test_금요일_폐장_후_다음_개장은_월요일(cal):
    assert cal.next_session_open(utc(2024, 7, 5, 20, 0)) == utc(2024, 7, 8, 13, 30)


def test_장중이면_다음_거래일_개장을_준다(cal):
    """'after 보다 엄격히 뒤'가 정의다. 오늘 개장은 이미 지났으므로 답이 아니다."""
    assert cal.next_session_open(utc(2024, 7, 8, 15, 0)) == utc(2024, 7, 9, 13, 30)


def test_개장_직전이면_당일_개장을_준다(cal):
    assert cal.next_session_open(utc(2024, 7, 8, 13, 29)) == utc(2024, 7, 8, 13, 30)


def test_휴장일_연휴를_건너뛴다(cal):
    """7/3 조기폐장 → 7/4 휴장 → 7/5 개장."""
    assert cal.next_session_open(utc(2024, 7, 3, 17, 0)) == utc(2024, 7, 5, 13, 30)


def test_연말을_넘어서도_찾는다(cal):
    """연 단위 캐시가 경계에서 끊기지 않는지 본다. 2025-01-01 은 휴장이다."""
    assert cal.next_session_open(utc(2024, 12, 31, 21, 0)) == utc(2025, 1, 2, 14, 30)


# ----------------------------------------------------------------------
# previous_close
# ----------------------------------------------------------------------
def test_직전_폐장은_가장_최근에_끝난_세션(cal):
    assert cal.previous_close(utc(2024, 7, 8, 13, 0)) == utc(2024, 7, 5, 20, 0)


def test_장중_직전_폐장은_전_거래일_폐장(cal):
    """오늘 폐장은 아직 오지 않았으므로 답이 아니다."""
    assert cal.previous_close(utc(2024, 7, 9, 15, 0)) == utc(2024, 7, 8, 20, 0)


def test_직전_폐장도_조기폐장을_반영한다(cal):
    assert cal.previous_close(utc(2024, 7, 5, 13, 0)) == utc(2024, 7, 3, 17, 0)


def test_연초를_거슬러_올라간다(cal):
    assert cal.previous_close(utc(2025, 1, 2, 10, 0)) == utc(2024, 12, 31, 21, 0)


# ----------------------------------------------------------------------
# sessions_between
# ----------------------------------------------------------------------
def test_구간_거래일_목록(cal):
    assert cal.sessions_between(date(2024, 7, 1), date(2024, 7, 8)) == [
        date(2024, 7, 1),
        date(2024, 7, 2),
        date(2024, 7, 3),
        date(2024, 7, 5),
        date(2024, 7, 8),
    ]


def test_구간_경계는_포함이다(cal):
    assert cal.sessions_between(date(2024, 7, 8), date(2024, 7, 8)) == [date(2024, 7, 8)]


def test_거래일이_없는_구간은_빈_리스트(cal):
    assert cal.sessions_between(date(2024, 7, 6), date(2024, 7, 7)) == []


def test_역순_구간은_빈_리스트(cal):
    assert cal.sessions_between(date(2024, 7, 8), date(2024, 7, 1)) == []


def test_1년치_거래일은_252일_안팎(cal):
    """미국장 연간 거래일은 250~253일이다. 여기서 벗어나면 캘린더를 잘못 잡은 것이다."""
    n = len(cal.sessions_between(date(2024, 1, 1), date(2024, 12, 31)))
    assert 250 <= n <= 253, n


# ----------------------------------------------------------------------
# 입력 검증 / 오류 변환
# ----------------------------------------------------------------------
@pytest.mark.parametrize("method", ["next_session_open", "previous_close"])
def test_naive_datetime_은_거부한다(cal, method):
    """tz 없는 시각이 들어오면 로컬 시간대가 섞인다 (CLAUDE.md 규칙 3)."""
    with pytest.raises(NaiveDatetimeError):
        getattr(cal, method)(datetime(2024, 7, 8, 15, 0))


def test_비UTC_입력도_정상_처리한다(cal):
    """tz-aware 이기만 하면 내부에서 UTC 로 변환한다."""
    from datetime import timedelta, timezone

    kst = timezone(timedelta(hours=9))
    after = datetime(2024, 7, 9, 0, 0, tzinfo=kst)  # = 2024-07-08 15:00 UTC
    assert cal.next_session_open(after) == utc(2024, 7, 9, 13, 30)


def test_탐색_한도를_넘으면_도메인_예외(cal):
    """무한 루프 대신 시끄럽게 실패한다. 예외는 core/errors.py 것만 쓴다."""
    narrow = PmcCalendar(max_search_days=1)
    with pytest.raises(DataError):
        narrow.next_session_open(utc(2024, 7, 5, 20, 0))  # 다음 개장은 3일 뒤


def test_알_수_없는_거래소는_설정_오류로_변환된다():
    from qus.core.errors import ConfigError

    with pytest.raises(ConfigError):
        PmcCalendar(exchange="NOT_AN_EXCHANGE")


# ----------------------------------------------------------------------
# 캐시
# ----------------------------------------------------------------------
def test_같은_해를_두_번_조회해도_스케줄은_한_번만_읽는다(cal):
    """매 호출마다 pandas 스케줄을 다시 만들면 백필 루프에서 감당이 안 된다."""
    fresh = PmcCalendar()
    fresh.session_bounds(date(2024, 3, 1))
    calls = fresh._schedule_loads
    fresh.session_bounds(date(2024, 3, 2))
    fresh.is_trading_day(date(2024, 9, 9))
    assert fresh._schedule_loads == calls
