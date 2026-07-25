"""`TickAggregatedBarSource` 의 정규장 필터 (KIS_NOTES §4).

M1~H1 은 틱 집계로 만들어진다(D-008). 그 틱에 프리마켓/애프터마켓이 섞여
있으면 장중 지표가 얇고 갭 많은 시간외 봉 위에서 계산되고, 정규장 데이터로
돌린 백테스트와 라이브가 서로 다른 봉을 본다 — D-008 이 막으려는 그 발산이다.

캘린더를 주면 필터가 켜지고, 주지 않으면 꺼진다(리플레이/대칭성 테스트).
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from qus.adapters.data.replay_feed import ReplayFeed
from qus.adapters.data.tick_bar_source import TickAggregatedBarSource
from qus.core.models import Bar, Tick, Timeframe
from tests.fakes.fixed_calendar import FixedCalendar

TF = Timeframe.M5
SYMBOL = "AAPL"
# 2026-07-24 는 금요일. 정규장 13:30~20:00 UTC.
DAY = 24


def tick(hour: int, minute: int, price: str, second: int = 0) -> Tick:
    return Tick(
        symbol=SYMBOL,
        ts=datetime(2026, 7, DAY, hour, minute, second, tzinfo=UTC),
        price=Decimal(price),
        size=Decimal("100"),
    )


#: 프리마켓 1틱 · 정규장 3틱 · 애프터마켓 1틱.
#: 애프터마켓 틱은 값이 튀게 두어 정규장 봉을 오염시키면 바로 드러나게 한다.
TICKS = [
    tick(12, 0, "50"),  # 08:00 ET 프리마켓
    tick(13, 31, "100"),
    tick(13, 36, "101"),
    tick(19, 56, "102"),
    tick(20, 55, "999"),  # 16:55 ET 애프터마켓 — 실측 증거와 같은 시각
]


async def collect(source: TickAggregatedBarSource, feed: ReplayFeed) -> list[Bar]:
    bars: list[Bar] = []

    async def handler(bar: Bar) -> None:
        bars.append(bar)

    source.on_bar(handler)
    await source.start([SYMBOL], TF)
    await feed.run()
    # 리플레이는 벽시계가 흐르지 않으므로 마지막 봉은 수동 마감한다.
    await source.flush(TICKS[-1].ts + timedelta(seconds=TF.seconds()))
    await source.close()
    return bars


@pytest.fixture
def feed() -> ReplayFeed:
    return ReplayFeed(ticks=TICKS)


async def test_extended_hours_ticks_produce_no_bars(feed: ReplayFeed) -> None:
    source = TickAggregatedBarSource(
        feed, calendar=FixedCalendar(), drop_first_partial=False, timer_interval_sec=0
    )
    bars = await collect(source, feed)

    assert [b.ts.strftime("%H:%M") for b in bars] == ["13:30", "13:35", "19:55"]


async def test_afterhours_tick_does_not_contaminate_the_closing_bar(feed: ReplayFeed) -> None:
    """20:55 의 999 가 19:55 봉에 새어 들어가면 안 된다."""
    source = TickAggregatedBarSource(
        feed, calendar=FixedCalendar(), drop_first_partial=False, timer_interval_sec=0
    )
    bars = await collect(source, feed)

    last = bars[-1]
    assert last.high == Decimal("102")
    assert last.close == Decimal("102")


async def test_dropped_ticks_are_counted(feed: ReplayFeed) -> None:
    """조용히 버리지 않는다 — 몇 개를 버렸는지 셀 수 있어야 한다."""
    source = TickAggregatedBarSource(
        feed, calendar=FixedCalendar(), drop_first_partial=False, timer_interval_sec=0
    )
    await collect(source, feed)

    assert source.extended_ticks_dropped == 2  # 12:00 프리마켓 + 20:55 애프터마켓


async def test_without_calendar_nothing_is_filtered(feed: ReplayFeed) -> None:
    """리플레이·대칭성 테스트 경로는 예전과 똑같이 동작한다."""
    source = TickAggregatedBarSource(feed, drop_first_partial=False, timer_interval_sec=0)
    bars = await collect(source, feed)

    assert [b.ts.strftime("%H:%M") for b in bars] == ["12:00", "13:30", "13:35", "19:55", "20:55"]
    assert source.extended_ticks_dropped == 0


async def test_holiday_drops_every_tick() -> None:
    """휴장일 틱은 전부 버린다 — 봉이 하나도 나오지 않는다."""
    from datetime import date

    feed = ReplayFeed(ticks=TICKS)
    source = TickAggregatedBarSource(
        feed,
        calendar=FixedCalendar(holidays=frozenset({date(2026, 7, DAY)})),
        drop_first_partial=False,
        timer_interval_sec=0,
    )
    bars = await collect(source, feed)

    assert bars == []
    assert source.extended_ticks_dropped == len(TICKS)
