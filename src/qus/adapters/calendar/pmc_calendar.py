"""`MarketCalendar` 포트의 실구현 — `pandas_market_calendars` 의 XNYS (D-002).

휴장일·조기폐장·서머타임을 아는 **유일한 지점**이다. `src/qus/core/clock.py` 는
캘린더 데이터를 갖지 않으므로, "이 날 장이 열리는가"를 묻는 곳은 전부 여기로 온다.

pandas 는 이 계층 안에만 머문다. 밖으로 나가는 값은 전부 순수 `datetime`(UTC) 이며,
`pandas.Timestamp` 를 그대로 흘려보내지 않는다 — `datetime` 의 서브클래스라
타입 검사에 걸리지 않은 채 도메인 객체 안까지 스며들기 때문이다 (D-001 의 취지).

스케줄은 **연 단위로 캐시**한다. 10년치 백필에서 날짜마다 pandas 스케줄을
새로 만들면 데이터 수집이 캘린더 조회 때문에 느려진다.
"""

from datetime import UTC, date, datetime, timedelta

import pandas_market_calendars as mcal

from qus.core.clock import ensure_utc
from qus.core.errors import ConfigError, DataError

# 다음/직전 세션을 찾을 때 하루씩 훑는 최대 일수.
# 미국장 최장 연휴도 한 주를 넘지 않지만, 캘린더 데이터가 끊긴 구간에서
# 무한 루프에 빠지지 않도록 넉넉한 상한을 둔다.
_DEFAULT_MAX_SEARCH_DAYS = 30


class PmcCalendar:
    """`pandas_market_calendars` 기반 미국 주식 거래 캘린더.

    기본 거래소는 `XNYS`(뉴욕증권거래소). 나스닥 종목도 정규장 시간과 휴장일이
    동일하므로 같은 캘린더를 쓴다.
    """

    def __init__(
        self,
        exchange: str = "XNYS",
        max_search_days: int = _DEFAULT_MAX_SEARCH_DAYS,
    ) -> None:
        try:
            self._cal = mcal.get_calendar(exchange)
        except Exception as exc:  # 거래소 이름 오타 등 — 설정 오류로 변환한다
            raise ConfigError(f"unknown exchange calendar: {exchange!r}") from exc
        self._exchange = exchange
        self._max_search_days = max_search_days
        self._sessions: dict[date, tuple[datetime, datetime]] = {}
        self._loaded_years: set[int] = set()
        # 캐시가 실제로 동작하는지 테스트에서 확인하기 위한 카운터
        self._schedule_loads = 0

    # ------------------------------------------------------------------
    # MarketCalendar 포트
    # ------------------------------------------------------------------
    def is_trading_day(self, day: date) -> bool:
        return self._bounds(day) is not None

    def session_bounds(self, day: date) -> tuple[datetime, datetime] | None:
        """해당 거래일의 (정규장 개장, 폐장) UTC. 휴장일이면 None.

        조기폐장일(독립기념일 전날, 추수감사절 다음날 등)은 단축된 폐장 시각이
        그대로 반영된다. 시간대를 하드코딩하지 않으므로 서머타임 전환도 자동이다.
        """
        return self._bounds(day)

    def next_session_open(self, after: datetime) -> datetime:
        """`after` **보다 뒤**의 첫 정규장 개장 시각(UTC)."""
        after = ensure_utc(after)
        day = after.date()
        for _ in range(self._max_search_days + 1):
            bounds = self._bounds(day)
            if bounds is not None and bounds[0] > after:
                return bounds[0]
            day += timedelta(days=1)
        raise DataError(
            f"{self._max_search_days}일 안에 개장일이 없다: after={after.isoformat()} "
            f"({self._exchange} 캘린더 데이터 범위를 확인할 것)"
        )

    def previous_close(self, before: datetime) -> datetime:
        """`before` **보다 앞**의 마지막 정규장 폐장 시각(UTC)."""
        before = ensure_utc(before)
        day = before.date()
        for _ in range(self._max_search_days + 1):
            bounds = self._bounds(day)
            if bounds is not None and bounds[1] < before:
                return bounds[1]
            day -= timedelta(days=1)
        raise DataError(
            f"{self._max_search_days}일 안에 폐장일이 없다: before={before.isoformat()} "
            f"({self._exchange} 캘린더 데이터 범위를 확인할 것)"
        )

    def sessions_between(self, start: date, end: date) -> list[date]:
        """[start, end] 양끝 포함 구간의 거래일 목록. `start > end` 면 빈 리스트."""
        if start > end:
            return []
        for year in range(start.year, end.year + 1):
            self._load_year(year)
        return sorted(day for day in self._sessions if start <= day <= end)

    # ------------------------------------------------------------------
    # 내부
    # ------------------------------------------------------------------
    def _bounds(self, day: date) -> tuple[datetime, datetime] | None:
        self._load_year(day.year)
        return self._sessions.get(day)

    def _load_year(self, year: int) -> None:
        """해당 연도의 스케줄을 한 번만 읽어 캐시에 넣는다."""
        if year in self._loaded_years:
            return
        try:
            schedule = self._cal.schedule(
                start_date=f"{year}-01-01",
                end_date=f"{year}-12-31",
            )
        except Exception as exc:  # 캘린더 지원 범위 밖 연도 등
            raise DataError(f"{self._exchange} 캘린더 스케줄 조회 실패: year={year}") from exc

        self._schedule_loads += 1
        self._loaded_years.add(year)

        for idx, open_ts, close_ts in zip(
            schedule.index, schedule["market_open"], schedule["market_close"], strict=True
        ):
            self._sessions[idx.date()] = (_to_utc(open_ts), _to_utc(close_ts))


def _to_utc(ts: object) -> datetime:
    """`pandas.Timestamp` → 순수 `datetime`(UTC).

    `Timestamp` 는 `datetime` 의 서브클래스라 그대로 반환하면 pandas 타입이
    도메인까지 따라온다. 여기서 끊는다.
    """
    # 타입: pandas.Timestamp 지만 core 밖에서도 pandas 타입을 시그니처에 노출하지
    # 않기 위해 object 로 받고 duck typing 으로 변환한다.
    py = ensure_utc(ts.to_pydatetime())  # type: ignore[attr-defined]
    return datetime(
        py.year, py.month, py.day, py.hour, py.minute, py.second, py.microsecond, tzinfo=UTC
    )
