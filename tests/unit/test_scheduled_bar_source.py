"""ScheduledBarSource 테스트 (D-008).

**네트워크도 실제 대기도 없다.** 시계는 가짜(`FakeClock`)를 주입해 `sleep` 이
가상 시간만 앞당기고 즉시 반환하게 한다. 벤더·저장소도 전부 가짜다.

지키는 것은 D-008 의 요구다 — 라이브 D1 은 틱이 아니라 **폐장 후 벤더 일봉**이며,
폐장+지연시간을 기다린 뒤에만 조회하고, 실패는 조용히 넘어가지 않는다.
"""

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

import pytest

from qus.adapters.data.scheduled_bar_source import ScheduledBarSource
from qus.core import ports
from qus.core.errors import ConfigError, VendorError
from qus.core.models import Bar, Timeframe
from tests.fakes.fake_vendor import FakeVendor
from tests.fakes.fixed_calendar import FixedCalendar

# 기본 캘린더: 정규장 13:30~20:00 UTC (서머타임 ET).
CLOSE = time(20, 0)


def d1_bar(day: date, *, symbol: str = "AAPL", close: str = "100") -> Bar:
    """그 날 UTC 자정 시각의 D1 봉. high/low 는 close 를 감싸도록 잡는다."""
    c = Decimal(close)
    return Bar(
        symbol=symbol,
        ts=datetime(day.year, day.month, day.day, tzinfo=UTC),
        tf=Timeframe.D1,
        open=c,
        high=c + Decimal("1"),
        low=c - Decimal("1"),
        close=c,
        volume=Decimal("1000000"),
    )


def w1_bar(monday: date, *, symbol: str = "AAPL") -> Bar:
    return Bar(
        symbol=symbol,
        ts=datetime(monday.year, monday.month, monday.day, tzinfo=UTC),
        tf=Timeframe.W1,
        open=Decimal("99"),
        high=Decimal("105"),
        low=Decimal("97"),
        close=Decimal("104"),
        volume=Decimal("5000000"),
    )


class FakeClock:
    """가상 시각을 쓰는 시계. `sleep` 은 실제로 기다리지 않고 now 를 앞당긴다.

    `stop_after` 번째 `sleep` 에서 소스를 닫아 감지 루프를 정확히 원하는 만큼만
    돌린다. 이게 없으면 무한 루프가 가상 시간을 끝없이 앞으로 민다.
    """

    def __init__(self, start: datetime, stop_after: int | None = None) -> None:
        self._now = start
        self.sleeps: list[float] = []
        self.stop_after = stop_after
        self.on_stop = None  # 소스를 닫는 콜백. 테스트가 연결한다.

    def now(self) -> datetime:
        return self._now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self._now = self._now + timedelta(seconds=seconds)
        if self.stop_after is not None and len(self.sleeps) >= self.stop_after and self.on_stop:
            self.on_stop()


class RecordingRepo:
    """upsert 만 기록하는 가짜 BarRepository."""

    def __init__(self) -> None:
        self.upserts: list[tuple[list[Bar], str]] = []

    def load(self, symbol, tf, start, end):  # pragma: no cover - 이 테스트에서 안 씀
        return []

    def upsert(self, bars, source):
        stored = list(bars)
        self.upserts.append((stored, source))
        return len(stored)

    def last_ts(self, symbol, tf):  # pragma: no cover
        return None

    def resync_adjusted(self, symbol):  # pragma: no cover
        return 0


class BarSink:
    def __init__(self) -> None:
        self.bars: list[Bar] = []

    async def __call__(self, bar: Bar) -> None:
        self.bars.append(bar)


def make_source(
    *,
    calendar=None,
    vendor=None,
    repo=None,
    clock=None,
    delay_min: int = 30,
    **kwargs,
):
    calendar = calendar or FixedCalendar()
    vendor = vendor if vendor is not None else FakeVendor(name="fake")
    repo = repo or RecordingRepo()
    src = ScheduledBarSource(
        calendar=calendar,
        vendor=vendor,
        repository=repo,
        clock=clock,
        daily_bar_delay_min=delay_min,
        **kwargs,
    )
    return src, vendor, repo


async def drive(src) -> None:
    """소스의 감지 태스크가 끝날 때까지 기다린다."""
    assert src._task is not None
    await src._task


# ----------------------------------------------------------------------
# 포트 계약 / 거부 규칙
# ----------------------------------------------------------------------
def test_BarSource_포트를_만족한다():
    src, _, _ = make_source()
    assert isinstance(src, ports.BarSource)


async def test_M1_요청은_명확한_예외():
    src, _, _ = make_source()
    src.on_bar(BarSink())
    with pytest.raises(ConfigError, match="Intraday"):
        await src.start(["AAPL"], Timeframe.M1)


async def test_H1_요청도_거부된다():
    src, _, _ = make_source()
    src.on_bar(BarSink())
    with pytest.raises(ConfigError):
        await src.start(["AAPL"], Timeframe.H1)


async def test_핸들러_없이_start_는_거부된다():
    src, _, _ = make_source()
    with pytest.raises(ConfigError, match="handler"):
        await src.start(["AAPL"], Timeframe.D1)


async def test_벤더가_tf를_지원하지_않으면_거부된다():
    # W1 을 지원하지 않는 벤더로 W1 을 시작하려 하면 거부.
    vendor = FakeVendor(name="daily_only", supported=frozenset({Timeframe.D1}))
    src, _, _ = make_source(vendor=vendor)
    src.on_bar(BarSink())
    with pytest.raises(ConfigError):
        await src.start(["AAPL"], Timeframe.W1)


# ----------------------------------------------------------------------
# 폐장 + 지연 이후에만 조회한다
# ----------------------------------------------------------------------
async def test_폐장과_지연시간이_지나야_조회한다():
    # 수요일 09:00 UTC 에 시작. 폐장 20:00 + 지연 30분 = 20:30 에 깨어난다.
    day = date(2026, 7, 22)  # 수요일
    start_now = datetime(2026, 7, 22, 9, 0, tzinfo=UTC)
    clock = FakeClock(start_now, stop_after=2)
    vendor = FakeVendor(bars=[d1_bar(day)], name="fake")
    src, vendor, repo = make_source(vendor=vendor, clock=clock)
    clock.on_stop = lambda: setattr(src, "_closed", True)

    sink = BarSink()
    src.on_bar(sink)
    await src.start(["AAPL"], Timeframe.D1)
    await drive(src)

    # 첫 대기는 09:00 -> 20:30 = 11.5시간.
    assert clock.sleeps[0] == 11.5 * 3600
    # 조회는 폐장+지연 이후에 일어났고, 그 세션 봉을 정확히 요청했다.
    assert vendor.calls, "vendor was queried"
    symbol, tf, q_start, q_end = vendor.calls[0]
    assert tf is Timeframe.D1
    assert q_start == datetime(2026, 7, 22, tzinfo=UTC)
    assert q_end == datetime(2026, 7, 23, tzinfo=UTC)


async def test_받은_봉이_저장되고_핸들러에_전달된다():
    day = date(2026, 7, 22)
    clock = FakeClock(datetime(2026, 7, 22, 9, 0, tzinfo=UTC), stop_after=2)
    vendor = FakeVendor(bars=[d1_bar(day, close="123")], name="fake")
    src, vendor, repo = make_source(vendor=vendor, clock=clock)
    clock.on_stop = lambda: setattr(src, "_closed", True)

    sink = BarSink()
    src.on_bar(sink)
    await src.start(["AAPL"], Timeframe.D1)
    await drive(src)

    # 저장소에 벤더 이름과 함께 저장됐다.
    assert len(repo.upserts) == 1
    stored_bars, source_name = repo.upserts[0]
    assert source_name == "fake"
    assert stored_bars[0].close == Decimal("123")
    assert stored_bars[0].is_final is True
    # 핸들러에도 같은 봉이 전달됐다.
    assert len(sink.bars) == 1
    assert sink.bars[0].close == Decimal("123")


async def test_휴장일에는_조회하지_않고_다음_거래일을_조회한다():
    # 금요일(2026-07-24)을 휴장으로. 그 날 시작하면 다음 거래일 월요일(07-27)을 조회.
    friday = date(2026, 7, 24)
    monday = date(2026, 7, 27)
    calendar = FixedCalendar(holidays=frozenset({friday}))
    clock = FakeClock(datetime(2026, 7, 24, 9, 0, tzinfo=UTC), stop_after=2)
    vendor = FakeVendor(bars=[d1_bar(monday)], name="fake")
    src, vendor, repo = make_source(calendar=calendar, vendor=vendor, clock=clock)
    clock.on_stop = lambda: setattr(src, "_closed", True)

    src.on_bar(BarSink())
    await src.start(["AAPL"], Timeframe.D1)
    await drive(src)

    # 휴장 금요일은 조회하지 않는다. 첫 조회 대상은 월요일 세션.
    symbol, tf, q_start, q_end = vendor.calls[0]
    assert q_start == datetime(2026, 7, 27, tzinfo=UTC)
    # 첫 대기가 금요일 09:00 -> 월요일 20:30 까지 이어졌다(휴장 주말을 건넜다).
    expected = datetime(2026, 7, 27, 20, 30, tzinfo=UTC) - datetime(2026, 7, 24, 9, 0, tzinfo=UTC)
    assert clock.sleeps[0] == expected.total_seconds()


async def test_조기폐장일에_맞춰_조회_시각이_당겨진다():
    # 07-22 를 13:00 UTC 조기폐장으로. 폐장이 20:00 -> 13:00 으로 앞당겨지므로
    # 깨어나는 시각도 13:30 으로 당겨진다.
    day = date(2026, 7, 22)
    calendar = FixedCalendar(early_closes={day: time(13, 0)})
    clock = FakeClock(datetime(2026, 7, 22, 9, 0, tzinfo=UTC), stop_after=2)
    vendor = FakeVendor(bars=[d1_bar(day)], name="fake")
    src, vendor, repo = make_source(calendar=calendar, vendor=vendor, clock=clock)
    clock.on_stop = lambda: setattr(src, "_closed", True)

    src.on_bar(BarSink())
    await src.start(["AAPL"], Timeframe.D1)
    await drive(src)

    # 09:00 -> 13:30 = 4.5시간. 정상 폐장이라면 11.5시간이었을 것.
    assert clock.sleeps[0] == 4.5 * 3600


# ----------------------------------------------------------------------
# 여러 심볼
# ----------------------------------------------------------------------
async def test_여러_심볼을_각각_조회하고_발행한다():
    day = date(2026, 7, 22)
    clock = FakeClock(datetime(2026, 7, 22, 9, 0, tzinfo=UTC), stop_after=2)
    vendor = FakeVendor(
        bars=[d1_bar(day, symbol="AAPL"), d1_bar(day, symbol="MSFT")],
        name="fake",
    )
    src, vendor, repo = make_source(vendor=vendor, clock=clock)
    clock.on_stop = lambda: setattr(src, "_closed", True)

    sink = BarSink()
    src.on_bar(sink)
    await src.start(["AAPL", "MSFT"], Timeframe.D1)
    await drive(src)

    assert {b.symbol for b in sink.bars} == {"AAPL", "MSFT"}
    assert len(repo.upserts) == 2


# ----------------------------------------------------------------------
# W1 — 주 마지막 거래일에만 발행
# ----------------------------------------------------------------------
async def test_W1은_주_마지막_거래일에만_발행한다():
    # 목(07-23)·금(07-24) 두 폐장을 지나게 한다. 금요일이 주 마지막 거래일.
    monday = date(2026, 7, 20)
    calendar = FixedCalendar()
    clock = FakeClock(datetime(2026, 7, 23, 9, 0, tzinfo=UTC), stop_after=3)
    vendor = FakeVendor(bars=[w1_bar(monday)], name="fake")
    src, vendor, repo = make_source(calendar=calendar, vendor=vendor, clock=clock)
    clock.on_stop = lambda: setattr(src, "_closed", True)

    sink = BarSink()
    src.on_bar(sink)
    await src.start(["AAPL"], Timeframe.W1)
    await drive(src)

    # 목요일 폐장에는 발행하지 않고(주 중간), 금요일 폐장 후 한 번만 발행.
    assert len(sink.bars) == 1
    assert sink.bars[0].tf is Timeframe.W1
    assert sink.bars[0].ts == datetime(2026, 7, 20, tzinfo=UTC)
    # 벤더 조회도 금요일(주 마지막) 한 번뿐. 목요일에는 조회하지 않았다.
    assert len(vendor.calls) == 1


# ----------------------------------------------------------------------
# 실패는 시끄럽게
# ----------------------------------------------------------------------
class RaisingVendor:
    """항상 VendorError 를 던지는 벤더."""

    def __init__(self) -> None:
        self.calls = 0

    @property
    def name(self) -> str:
        return "raising"

    def supports(self, tf) -> bool:
        return True

    async def fetch(self, symbol, tf, start, end):
        self.calls += 1
        raise VendorError("boom")


async def test_벤더_실패는_재시도_후_시끄럽게_올라온다():
    clock = FakeClock(datetime(2026, 7, 22, 9, 0, tzinfo=UTC))  # stop 없음: 예외로 끝난다
    vendor = RaisingVendor()
    src, _, _ = make_source(vendor=vendor, clock=clock, max_fetch_attempts=3)
    src.on_bar(BarSink())
    await src.start(["AAPL"], Timeframe.D1)

    with pytest.raises(VendorError):
        await drive(src)
    # 조용히 넘어가지 않고 최대 시도만큼 재시도했다.
    assert vendor.calls == 3


async def test_봉이_계속_결측이면_시끄럽게_올라온다():
    # 벤더가 예외는 안 내지만 해당 세션 봉을 주지 못하는 경우도 시끄럽게 실패.
    clock = FakeClock(datetime(2026, 7, 22, 9, 0, tzinfo=UTC))
    vendor = FakeVendor(bars=[], name="empty")  # 항상 빈 결과
    src, _, _ = make_source(vendor=vendor, clock=clock, max_fetch_attempts=2)
    src.on_bar(BarSink())
    await src.start(["AAPL"], Timeframe.D1)

    with pytest.raises(VendorError):
        await drive(src)


# ----------------------------------------------------------------------
# 생명주기
# ----------------------------------------------------------------------
async def test_close_후_태스크가_남지_않는다():
    # 실제 asyncio.sleep 을 쓰는 기본 시계로 대기 중인 태스크를 close 가 정리한다.
    day = date(2026, 7, 22)
    vendor = FakeVendor(bars=[d1_bar(day)], name="fake")
    # clock 미지정 -> SystemClock. 폐장까지 실제로는 안 기다리고 바로 close.
    src, _, _ = make_source(vendor=vendor, clock=None)
    src.on_bar(BarSink())
    await src.start(["AAPL"], Timeframe.D1)
    assert src._task is not None
    await src.close()
    assert src._task is None


async def test_중복_start_는_거부된다():
    src, _, _ = make_source(clock=FakeClock(datetime(2026, 7, 22, 9, 0, tzinfo=UTC)))
    src.on_bar(BarSink())
    await src.start(["AAPL"], Timeframe.D1)
    with pytest.raises(ConfigError, match="already started"):
        await src.start(["AAPL"], Timeframe.D1)
    await src.close()


def test_음수_지연시간은_거부된다():
    with pytest.raises(ConfigError):
        make_source(delay_min=-1)
