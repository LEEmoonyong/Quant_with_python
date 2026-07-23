"""고정 세션을 반환하는 가짜 MarketCalendar.

**core 단위 테스트는 실제 캘린더 어댑터 대신 이것만 쓴다** (D-002).
`pandas_market_calendars` 를 테스트에 끌어들이면 core 테스트가 외부 데이터에
의존하게 되고, 휴장일 데이터가 바뀔 때 테스트가 흔들린다.

기본값은 서머타임 기간의 미국 정규장(13:30~20:00 UTC = 09:30~16:00 ET)이다.
겨울 시간대나 조기폐장을 시험하려면 생성자에서 바꾼다.
"""

from datetime import UTC, date, datetime, time, timedelta


class FixedCalendar:
    """월~금을 거래일로 보고, 고정된 개장/폐장 시각을 돌려주는 캘린더."""

    def __init__(
        self,
        open_utc: time = time(13, 30),
        close_utc: time = time(20, 0),
        holidays: frozenset[date] = frozenset(),
        early_closes: dict[date, time] | None = None,
    ) -> None:
        self._open = open_utc
        self._close = close_utc
        self._holidays = holidays
        self._early_closes = early_closes or {}

    def is_trading_day(self, day: date) -> bool:
        return day.weekday() < 5 and day not in self._holidays

    def session_bounds(self, day: date) -> tuple[datetime, datetime] | None:
        if not self.is_trading_day(day):
            return None
        close = self._early_closes.get(day, self._close)
        return (
            datetime.combine(day, self._open, tzinfo=UTC),
            datetime.combine(day, close, tzinfo=UTC),
        )

    def next_session_open(self, after: datetime) -> datetime:
        day = after.date()
        for _ in range(14):  # 연휴가 아무리 길어도 2주 안에는 장이 열린다
            bounds = self.session_bounds(day)
            if bounds is not None and bounds[0] > after:
                return bounds[0]
            day += timedelta(days=1)
        raise AssertionError(f"2주 안에 개장일이 없다: {after}")

    def previous_close(self, before: datetime) -> datetime:
        day = before.date()
        for _ in range(14):
            bounds = self.session_bounds(day)
            if bounds is not None and bounds[1] < before:
                return bounds[1]
            day -= timedelta(days=1)
        raise AssertionError(f"2주 안에 폐장일이 없다: {before}")

    def sessions_between(self, start: date, end: date) -> list[date]:
        days: list[date] = []
        day = start
        while day <= end:
            if self.is_trading_day(day):
                days.append(day)
            day += timedelta(days=1)
        return days
