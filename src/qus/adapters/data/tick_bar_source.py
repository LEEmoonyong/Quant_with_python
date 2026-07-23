"""TickAggregatedBarSource — 틱을 집계해 장중 봉을 공급한다 (M1~H1, D-008).

`MarketDataFeed` 의 틱을 심볼별 `BarAggregator` 에 넣고, 마감된 봉만
`on_bar` 핸들러에 넘긴다. D1/W1 은 지원하지 않는다 — 그건 폐장 후 벤더
일봉을 쓰는 `ScheduledBarSource` 의 몫이다 (D-008).

## 타이머

봉 경계가 지났는데 다음 틱이 안 오면 마지막 봉이 영원히 안 나온다.
`start()` 가 주기적으로 `force_close` 를 부르는 asyncio 태스크를 띄우고,
`close()` 가 확실히 취소한다. 리플레이(테스트)에서는 시간이 흐르지 않으므로
`flush()` 로 수동 마감한다.

## drop_first_partial

라이브에서는 켠다(기본값) — 프로세스가 봉 중간에 시작되면 첫 봉이 거짓이다.
리플레이 검증에서는 끈다 — 틱이 봉 경계 정각부터 시작하므로 부분 봉이 없고,
켜 두면 첫 봉이 버려져 백테스트와 봉 수가 달라진다(대칭성 파괴).
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import structlog

from qus.core.aggregator import BarAggregator
from qus.core.errors import EngineError, ValidationError
from qus.core.models import Bar, Tick, Timeframe
from qus.core.ports import MarketDataFeed

log = structlog.get_logger(__name__)

_DEFAULT_TIMER_INTERVAL_SEC = 1.0


class TickAggregatedBarSource:
    """`BarSource` 구현 — 장중 봉 전용."""

    def __init__(
        self,
        feed: MarketDataFeed,
        *,
        drop_first_partial: bool = True,
        timer_interval_sec: float = _DEFAULT_TIMER_INTERVAL_SEC,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._feed = feed
        self._drop_first_partial = drop_first_partial
        self._timer_interval = timer_interval_sec
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._handlers: list[Callable[[Bar], Awaitable[None]]] = []
        self._aggregators: dict[str, BarAggregator] = {}
        self._tf: Timeframe | None = None
        self._timer_task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------
    # BarSource 포트
    # ------------------------------------------------------------------
    async def start(self, symbols: list[str], tf: Timeframe) -> None:
        if not tf.is_intraday():
            raise ValidationError(
                f"TickAggregatedBarSource 는 장중 봉 전용이다: {tf.value} "
                "(D1/W1 은 ScheduledBarSource 를 쓴다, D-008)"
            )
        if self._tf is not None:
            raise EngineError("already started")
        self._tf = tf
        for symbol in symbols:
            # 심볼마다 별도 집계기. 섞이면 봉이 오염된다.
            self._aggregators[symbol] = BarAggregator(
                symbol, tf, drop_first_partial=self._drop_first_partial
            )
        self._feed.on_tick(self._on_tick)
        await self._feed.connect()
        await self._feed.subscribe(symbols)
        if self._timer_interval > 0:
            self._timer_task = asyncio.create_task(self._timer_loop())

    def on_bar(self, handler: Callable[[Bar], Awaitable[None]]) -> None:
        self._handlers.append(handler)

    async def close(self) -> None:
        if self._timer_task is not None:
            self._timer_task.cancel()
            # 취소는 정상 종료 경로다
            with contextlib.suppress(asyncio.CancelledError):
                await self._timer_task
            self._timer_task = None
        await self._feed.close()

    # ------------------------------------------------------------------
    # 리플레이/테스트 전용
    # ------------------------------------------------------------------
    async def flush(self, now: datetime) -> None:
        """모든 집계기의 마지막 봉을 강제 마감한다.

        리플레이에서는 벽시계가 흐르지 않아 타이머가 마지막 봉을 마감해 주지
        않는다. 데이터가 끝난 뒤 이걸 불러야 마지막 봉이 나온다.
        심볼 정렬 순서로 돌아 결정적이다.
        """
        for symbol in sorted(self._aggregators):
            bar = self._aggregators[symbol].force_close(now)
            if bar is not None:
                await self._emit(bar)

    # ------------------------------------------------------------------
    async def _on_tick(self, tick: Tick) -> None:
        agg = self._aggregators.get(tick.symbol)
        if agg is None:
            return  # 구독하지 않은 심볼
        bar = agg.on_tick(tick)
        if bar is not None:
            await self._emit(bar)

    async def _emit(self, bar: Bar) -> None:
        assert bar.is_final  # 집계기 계약 — 마감된 봉만 나온다
        for handler in self._handlers:
            await handler(bar)

    async def _timer_loop(self) -> None:
        """주기적으로 force_close. 틱이 끊겨도 봉이 마감되게 한다."""
        while True:
            await asyncio.sleep(self._timer_interval)
            now = self._clock()
            for symbol in sorted(self._aggregators):
                bar = self._aggregators[symbol].force_close(now)
                if bar is not None:
                    await self._emit(bar)
