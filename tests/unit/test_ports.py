"""포트 정의 테스트.

포트는 구현이 없으므로 "시그니처가 존재하고, 가짜 구현이 만족하는가"만 본다.
실제 동작 검증은 각 어댑터의 테스트에서 한다.
"""

from datetime import UTC, date, datetime, time

import pytest

from qus.core import ports
from tests.fakes.fixed_calendar import FixedCalendar

PORTS = [
    ports.MarketDataFeed,
    ports.BarSource,
    ports.BrokerPort,
    ports.BarVendor,
    ports.BarRepository,
    ports.StateStore,
    ports.IndicatorSet,
    ports.CandlestickSet,
    ports.TalibFunctionSet,
    ports.MarketCalendar,
]


@pytest.mark.parametrize("port", PORTS)
def test_모든_포트는_Protocol_이다(port):
    """포트는 Protocol, 도메인 베이스 클래스만 ABC (D-003)."""
    assert getattr(port, "_is_protocol", False), f"{port.__name__} 이 Protocol 이 아니다"


@pytest.mark.parametrize("port", PORTS)
def test_포트는_직접_인스턴스화할_수_없다(port):
    """포트는 계약이지 구현이 아니다."""
    with pytest.raises(TypeError):
        port()


def test_메서드가_빠진_구현은_포트를_만족하지_않는다():
    """isinstance 검사가 실제로 동작하는지 확인한다.

    이게 통과하지 않으면 위의 '가짜 캘린더가 포트를 만족한다' 테스트도 무의미해진다.
    """

    class 절반만_구현한_캘린더:
        def is_trading_day(self, day: date) -> bool:
            return True

    assert not isinstance(절반만_구현한_캘린더(), ports.MarketCalendar)


# ----------------------------------------------------------------------
# 가짜 캘린더가 MarketCalendar 를 만족하는가
# ----------------------------------------------------------------------
def test_가짜_캘린더는_MarketCalendar_를_만족한다():
    assert isinstance(FixedCalendar(), ports.MarketCalendar)


def test_주말은_거래일이_아니다():
    cal = FixedCalendar()
    assert cal.is_trading_day(date(2026, 7, 23))  # 목
    assert not cal.is_trading_day(date(2026, 7, 25))  # 토
    assert not cal.is_trading_day(date(2026, 7, 26))  # 일


def test_휴장일은_세션이_없다():
    cal = FixedCalendar(holidays=frozenset({date(2026, 7, 23)}))
    assert cal.session_bounds(date(2026, 7, 23)) is None


def test_세션_경계():
    cal = FixedCalendar()
    bounds = cal.session_bounds(date(2026, 7, 23))
    assert bounds == (
        datetime(2026, 7, 23, 13, 30, tzinfo=UTC),
        datetime(2026, 7, 23, 20, 0, tzinfo=UTC),
    )


def test_조기폐장일은_폐장이_당겨진다():
    """추수감사절 다음날처럼 13:00 ET 에 닫는 날. 하드코딩하면 이런 날 봉이 어긋난다."""
    cal = FixedCalendar(early_closes={date(2026, 7, 23): time(17, 0)})
    bounds = cal.session_bounds(date(2026, 7, 23))
    assert bounds is not None
    assert bounds[1] == datetime(2026, 7, 23, 17, 0, tzinfo=UTC)


def test_금요일_폐장_뒤_다음_개장은_월요일이다():
    cal = FixedCalendar()
    friday_close = datetime(2026, 7, 24, 20, 0, tzinfo=UTC)
    assert cal.next_session_open(friday_close) == datetime(2026, 7, 27, 13, 30, tzinfo=UTC)


def test_연휴를_건너뛴다():
    cal = FixedCalendar(holidays=frozenset({date(2026, 7, 27), date(2026, 7, 28)}))
    friday_close = datetime(2026, 7, 24, 20, 0, tzinfo=UTC)
    assert cal.next_session_open(friday_close) == datetime(2026, 7, 29, 13, 30, tzinfo=UTC)


def test_직전_폐장():
    cal = FixedCalendar()
    monday_open = datetime(2026, 7, 27, 13, 30, tzinfo=UTC)
    assert cal.previous_close(monday_open) == datetime(2026, 7, 24, 20, 0, tzinfo=UTC)


def test_구간_거래일_목록():
    cal = FixedCalendar()
    days = cal.sessions_between(date(2026, 7, 20), date(2026, 7, 26))
    assert days == [date(2026, 7, d) for d in (20, 21, 22, 23, 24)]
