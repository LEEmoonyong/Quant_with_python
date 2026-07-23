"""`BarSource` 포트의 D1/W1 구현 — 폐장 후 벤더 일봉을 받아온다 (D-008).

## 왜 이 클래스가 따로 있는가

D-008 의 핵심이자 원래 설계의 결함을 고치는 부품이다. 라이브 일봉을 **틱으로
집계해서 만들지 않는다.** 틱으로 만든 D1 은 백테스트가 쓰는 수정종가 기반 D1 과
다르고, 그 상태로 Phase 5 에 들어가면 백테스트와 실전이 서로 다른 데이터를 본다.

대신 이 소스는:

1. `MarketCalendar` 로 정규장 폐장을 감지하고
2. `data.daily_bar_delay_min`(기본 30분) 만큼 기다린 뒤
   (폐장 직후 벤더 일봉은 **미확정이거나 수정 전 값**일 수 있다)
3. `BarVendor` 에서 **공식 수정 일봉**을 조회해
4. `BarRepository` 에 저장하고 `on_bar` 핸들러에 넘긴다 (`is_final=True`).

M1~H1 은 이 소스의 몫이 아니다. 그건 틱 집계(`TickAggregatedBarSource`)가 만든다.
장중 타임프레임을 요청하면 조용히 빈 봉을 만들지 않고 즉시 예외를 낸다.

## W1

주봉은 **주 마지막 거래일의 D1 이 확정된 뒤** 발행한다. 매 폐장마다 깨어나되,
그 세션이 그 주의 마지막 거래일일 때만 벤더에서 W1 봉을 받아온다. 주 중간
거래일에는 아무것도 발행하지 않는다.

## 실패는 시끄럽게

벤더 조회가 실패하거나 폐장+지연 이후에도 해당 세션의 봉이 없으면 **재시도**하고,
그래도 안 되면 조용히 넘어가지 않고 `VendorError` 로 시끄럽게 실패한다. 일봉이
하나 빠진 채로 지나가면 그날의 신호가 통째로 사라지는데, 그게 조용히 일어나는
것이 가장 위험하다 (D-008 정합성 요구).
"""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Protocol

import structlog

from qus.core.clock import floor_to_timeframe
from qus.core.errors import ConfigError, VendorError
from qus.core.models import Bar, Timeframe
from qus.core.ports import BarRepository, BarVendor, MarketCalendar

logger = structlog.get_logger(__name__)

#: 이 소스가 담당하는 타임프레임. 나머지는 틱 집계 소스의 몫이다 (D-008).
_SUPPORTED = (Timeframe.D1, Timeframe.W1)

#: 폐장 다음 세션을 찾을 때 훑는 최대 일수. 아무리 긴 연휴도 2주 안에 끝난다.
_SESSION_SCAN_DAYS = 14


class Clock(Protocol):
    """현재 시각과 대기를 제공하는 시계.

    `core/clock.py` 는 순수 함수 모음이라 "지금 몇 시"를 모른다. 이 소스는 폐장까지
    실제로 기다려야 하므로 시각 제공자가 필요하고, **테스트가 시간을 고정할 수
    있도록** 주입 가능한 seam 으로 둔다. 도메인 포트가 아니라 이 어댑터의
    협력자이므로 `core/ports.py` 가 아니라 여기 정의한다.
    """

    def now(self) -> datetime: ...

    async def sleep(self, seconds: float) -> None: ...


class SystemClock:
    """실제 시각 + `asyncio.sleep` 를 쓰는 기본 시계."""

    def now(self) -> datetime:
        return datetime.now(UTC)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


class ScheduledBarSource:
    """폐장을 감지해 벤더 일봉을 발행하는 `BarSource` (D1/W1).

    캘린더·벤더·저장소·시계를 전부 주입받는다. 무엇 하나 내부에서 만들지 않는
    이유는 테스트가 시간을 고정하고 벤더/저장소를 가짜로 바꿀 수 있어야 하기
    때문이다.
    """

    def __init__(
        self,
        *,
        calendar: MarketCalendar,
        vendor: BarVendor,
        repository: BarRepository,
        clock: Clock | None = None,
        daily_bar_delay_min: int = 30,
        max_fetch_attempts: int = 3,
        retry_backoff_sec: float = 5.0,
    ) -> None:
        if daily_bar_delay_min < 0:
            raise ConfigError(f"daily_bar_delay_min must be >= 0: {daily_bar_delay_min}")
        if max_fetch_attempts < 1:
            raise ConfigError(f"max_fetch_attempts must be >= 1: {max_fetch_attempts}")

        self._calendar = calendar
        self._vendor = vendor
        self._repository = repository
        self._clock: Clock = clock or SystemClock()
        self._delay = timedelta(minutes=daily_bar_delay_min)
        self._max_attempts = max_fetch_attempts
        self._backoff = retry_backoff_sec

        self._handler: Callable[[Bar], Awaitable[None]] | None = None
        self._task: asyncio.Task[None] | None = None
        self._closed = False

    # ------------------------------------------------------------------
    # BarSource 포트
    # ------------------------------------------------------------------
    def on_bar(self, handler: Callable[[Bar], Awaitable[None]]) -> None:
        self._handler = handler

    async def start(self, symbols: list[str], tf: Timeframe) -> None:
        """폐장 감지 루프를 백그라운드 태스크로 띄운다.

        장중 타임프레임(M1~H1)은 이 소스의 몫이 아니므로 즉시 거부한다. 벤더가
        해당 타임프레임을 주지 못해도 마찬가지다 — 조용히 빈 봉을 만들지 않는다.
        """
        if tf not in _SUPPORTED:
            raise ConfigError(
                f"ScheduledBarSource handles daily/weekly only, got {tf.value!r}. "
                "Intraday timeframes belong to TickAggregatedBarSource (D-008)."
            )
        if not self._vendor.supports(tf):
            raise ConfigError(
                f"vendor {self._vendor.name!r} does not provide timeframe {tf.value!r}"
            )
        if self._handler is None:
            raise ConfigError("on_bar() must register a handler before start()")
        if self._task is not None:
            raise ConfigError("ScheduledBarSource is already started")

        self._closed = False
        self._task = asyncio.create_task(self._run(list(symbols), tf))

    async def close(self) -> None:
        """감지 루프를 멈추고 백그라운드 태스크를 확실히 정리한다.

        타이머가 남아 프로세스가 종료되지 않는 상황을 막는다. 이미 대기 중인
        태스크는 취소하고 끝날 때까지 기다린다.
        """
        self._closed = True
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    # ------------------------------------------------------------------
    # 감지 루프
    # ------------------------------------------------------------------
    async def _run(self, symbols: list[str], tf: Timeframe) -> None:
        """다음 폐장까지 기다렸다가 봉을 발행하기를 반복한다.

        `CancelledError` 는 삼키지 않고 위로 흘려보낸다 (`close()` 의 취소 경로).
        벤더가 끝내 실패하면 `VendorError` 가 이 태스크를 시끄럽게 끝낸다.
        """
        while not self._closed:
            close_ts = self._next_close(self._clock.now())
            wake_at = close_ts + self._delay
            await self._sleep_until(wake_at)
            if self._closed:
                break

            # W1 은 주 마지막 거래일에만 발행한다. 주 중간 거래일 폐장은 넘긴다.
            if tf is Timeframe.W1 and not self._is_week_last_session(close_ts):
                continue

            await self._publish_session(close_ts, symbols, tf)

    def _next_close(self, after: datetime) -> datetime:
        """`after` 이후 가장 이른 정규장 폐장(UTC).

        휴장일은 건너뛰고, 조기폐장일은 `session_bounds` 가 단축된 폐장을
        돌려주므로 자동으로 앞당겨진다.
        """
        day = after.date()
        for _ in range(_SESSION_SCAN_DAYS):
            bounds = self._calendar.session_bounds(day)
            if bounds is not None and bounds[1] > after:
                return bounds[1]
            day += timedelta(days=1)
        raise ConfigError(
            f"no trading session close within {_SESSION_SCAN_DAYS} days after {after}"
        )

    def _is_week_last_session(self, close_ts: datetime) -> bool:
        """이 세션이 그 주의 마지막 거래일인지. 다음 개장이 다른 ISO 주면 True."""
        next_open = self._calendar.next_session_open(close_ts)
        this_week = close_ts.date().isocalendar()[:2]  # (ISO year, ISO week)
        next_week = next_open.date().isocalendar()[:2]
        return this_week != next_week

    async def _sleep_until(self, wake_at: datetime) -> None:
        gap = (wake_at - self._clock.now()).total_seconds()
        if gap > 0:
            await self._clock.sleep(gap)

    async def _publish_session(self, close_ts: datetime, symbols: list[str], tf: Timeframe) -> None:
        """폐장한 세션의 봉을 심볼별로 받아 저장하고 핸들러에 넘긴다."""
        handler = self._handler
        if handler is None:  # start() 가 막지만 방어적으로 둔다
            raise ConfigError("on_bar handler is not registered")

        # 봉의 정본 시각. D1 은 그 날 UTC 자정, W1 은 그 주 월요일 UTC 자정.
        expected_ts = floor_to_timeframe(close_ts, tf)

        for symbol in symbols:
            if self._closed:
                return
            bar = await self._fetch_bar(symbol, tf, expected_ts)
            # source 는 도메인 속성이 아니라 이번 수집의 속성이다 (BarRepository 계약).
            self._repository.upsert([bar], self._vendor.name)
            logger.info(
                "scheduled bar published",
                symbol=symbol,
                tf=tf.value,
                ts=bar.ts.isoformat(),
                vendor=self._vendor.name,
            )
            await handler(bar)

    async def _fetch_bar(self, symbol: str, tf: Timeframe, expected_ts: datetime) -> Bar:
        """`expected_ts` 봉을 벤더에서 받아온다. 실패·결측이면 재시도하다 시끄럽게 포기.

        벤더 예외뿐 아니라 **폐장+지연 이후에도 해당 봉이 없는 경우**도 재시도
        대상이다. 폐장 직후 벤더가 아직 일봉을 올리지 못했을 수 있기 때문이다.
        마지막 시도까지 봉이 없으면 조용히 넘어가지 않고 `VendorError` 를 올린다.
        """
        # D1 은 하루, W1 은 한 주 구간을 요청하고 정확한 봉만 골라낸다.
        span = timedelta(days=7) if tf is Timeframe.W1 else timedelta(days=1)
        window_end = expected_ts + span

        last_reason = "no bar returned"
        for attempt in range(1, self._max_attempts + 1):
            try:
                bars = await self._vendor.fetch(symbol, tf, expected_ts, window_end)
            except VendorError as exc:
                last_reason = repr(exc)
                logger.warning(
                    "scheduled bar fetch failed",
                    symbol=symbol,
                    tf=tf.value,
                    attempt=attempt,
                    max_attempts=self._max_attempts,
                    reason=last_reason,
                )
            else:
                match = next((b for b in bars if b.ts == expected_ts), None)
                if match is not None:
                    return match
                last_reason = f"no bar at {expected_ts.isoformat()} (got {len(bars)} bars)"
                logger.warning(
                    "scheduled bar not available yet",
                    symbol=symbol,
                    tf=tf.value,
                    attempt=attempt,
                    max_attempts=self._max_attempts,
                    expected_ts=expected_ts.isoformat(),
                )

            if attempt < self._max_attempts and self._backoff > 0:
                await self._clock.sleep(self._backoff)

        logger.error(
            "scheduled bar giving up after retries",
            symbol=symbol,
            tf=tf.value,
            attempts=self._max_attempts,
            reason=last_reason,
        )
        raise VendorError(
            f"scheduled bar for {symbol} {tf.value} at {expected_ts.isoformat()} "
            f"unavailable after {self._max_attempts} attempts: {last_reason}"
        )
