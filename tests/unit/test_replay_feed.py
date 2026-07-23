"""ReplayFeed 테스트 (ARCHITECTURE §8 대칭성).

**네트워크도 실제 대기도 없다.** 재생 속도는 기본 0(지연 없음)이고, speed>0
경로는 주입한 가짜 sleep 으로 검증한다.

이 테스트가 지키는 것은 하나다 — **결정성**. 같은 입력이면 틱의 값·순서·시각이
매번 완전히 같아야 대칭성 테스트가 재현된다.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from qus.adapters.data.replay_feed import TICKS_PER_BAR, ReplayFeed, bar_to_ticks
from qus.core import ports
from qus.core.errors import ConfigError, EngineError
from qus.core.models import Bar, Tick, Timeframe

T0 = datetime(2026, 1, 5, 14, 0, tzinfo=UTC)


def bar(
    *,
    open_: str,
    high: str,
    low: str,
    close: str,
    ts: datetime = T0,
    volume: str = "1000",
    tf: Timeframe = Timeframe.M5,
    symbol: str = "AAPL",
) -> Bar:
    return Bar(
        symbol=symbol,
        ts=ts,
        tf=tf,
        open=Decimal(open_),
        high=Decimal(high),
        low=Decimal(low),
        close=Decimal(close),
        volume=Decimal(volume),
    )


def tick(symbol: str, ts: datetime, price: str, size: str = "1") -> Tick:
    return Tick(symbol=symbol, ts=ts, price=Decimal(price), size=Decimal(size))


class Collector:
    """받은 틱을 순서대로 모으는 핸들러."""

    def __init__(self) -> None:
        self.ticks: list[Tick] = []

    async def __call__(self, t: Tick) -> None:
        self.ticks.append(t)


async def replay(feed: ReplayFeed, *symbols: str) -> list[Tick]:
    """구독 → 재생 → 수집을 한 번에. 기본 심볼은 AAPL."""
    sink = Collector()
    feed.on_tick(sink)
    await feed.connect()
    await feed.subscribe(list(symbols) if symbols else ["AAPL"])
    await feed.run()
    return sink.ticks


# ----------------------------------------------------------------------
# 포트 계약
# ----------------------------------------------------------------------
def test_MarketDataFeed_포트를_만족한다():
    assert isinstance(ReplayFeed(), ports.MarketDataFeed)


def test_is_delayed_는_항상_True():
    # 과거 데이터라 정의상 실시간이 아니다. LiveEngine 의 intraday 거부 검사를
    # 우회하지 않는다.
    assert ReplayFeed().is_delayed is True


# ----------------------------------------------------------------------
# 봉 → 틱 변환: 값과 순서
# ----------------------------------------------------------------------
def test_봉하나는_정확히_4틱이_된다():
    ticks = bar_to_ticks(bar(open_="100", high="110", low="90", close="105"))
    assert len(ticks) == TICKS_PER_BAR == 4


def test_상승봉은_O_L_H_C_순서다():
    # close >= open 이면 저가를 먼저 찍고 고가로 간다(가장 긴 경로 = 보수적).
    ticks = bar_to_ticks(bar(open_="100", high="110", low="90", close="105"))
    assert [t.price for t in ticks] == [
        Decimal("100"),
        Decimal("90"),
        Decimal("110"),
        Decimal("105"),
    ]


def test_하락봉은_O_H_L_C_순서다():
    ticks = bar_to_ticks(bar(open_="105", high="110", low="90", close="100"))
    assert [t.price for t in ticks] == [
        Decimal("105"),
        Decimal("110"),
        Decimal("90"),
        Decimal("100"),
    ]


def test_도지봉_close_eq_open_은_상승_규약을_따른다():
    # 경계값(close == open)이 어느 쪽으로 가는지 고정한다. 규약은 >= 이므로 상승.
    ticks = bar_to_ticks(bar(open_="100", high="110", low="90", close="100"))
    assert [t.price for t in ticks] == [
        Decimal("100"),
        Decimal("90"),
        Decimal("110"),
        Decimal("100"),
    ]


def test_틱_시각은_봉_구간_안에서_4등분된다():
    # M5 = 300초. 0/75/150/225초 지점. 마지막 틱도 다음 봉(300초)으로 넘어가지 않는다.
    ticks = bar_to_ticks(bar(open_="100", high="110", low="90", close="105"))
    assert [t.ts for t in ticks] == [
        T0,
        T0 + timedelta(seconds=75),
        T0 + timedelta(seconds=150),
        T0 + timedelta(seconds=225),
    ]
    # 다음 봉 시작 전이다.
    assert ticks[-1].ts < T0 + timedelta(seconds=300)


def test_틱_거래량_합은_봉_거래량과_같다():
    # 나눠떨어지지 않아도 나머지를 마지막 틱에 몰아 합을 보존한다.
    ticks = bar_to_ticks(bar(open_="100", high="110", low="90", close="105", volume="1001"))
    assert sum((t.size for t in ticks), Decimal(0)) == Decimal("1001")
    assert ticks[-1].size == Decimal("251")  # 250*3 + 251 = 1001


# ----------------------------------------------------------------------
# 결정성 (대칭성 테스트의 전제)
# ----------------------------------------------------------------------
async def test_같은_입력을_두_번_흘리면_틱_순서가_완전히_같다():
    bars = [
        bar(open_="100", high="110", low="90", close="105", ts=T0),
        bar(open_="105", high="106", low="95", close="98", ts=T0 + timedelta(seconds=300)),
    ]
    first = await replay(ReplayFeed(bars=bars))
    second = await replay(ReplayFeed(bars=bars))
    assert first == second
    # 재생된 틱이 스트림과도 정확히 일치한다.
    assert first == list(ReplayFeed(bars=bars).stream)


async def test_같은_인스턴스를_두_번_run_해도_같다():
    feed = ReplayFeed(bars=[bar(open_="100", high="110", low="90", close="105")])
    a = Collector()
    feed.on_tick(a)
    await feed.connect()
    await feed.subscribe(["AAPL"])
    await feed.run()
    b = Collector()
    feed.on_tick(b)
    await feed.run()
    assert a.ticks == b.ticks


async def test_봉과_틱을_섞으면_시각순_안정정렬된다():
    # 같은 시각이면 봉에서 나온 틱이 원본 틱보다 먼저 온다(안정 정렬 규약).
    b = bar(open_="100", high="110", low="90", close="105", ts=T0)
    raw = tick("AAPL", T0, "101")  # 봉 첫 틱과 같은 시각
    feed = ReplayFeed(bars=[b], ticks=[raw])
    ticks = await replay(feed)
    assert ticks[0].price == Decimal("100")  # 봉의 open 이 먼저
    assert raw in ticks


# ----------------------------------------------------------------------
# 구독 필터
# ----------------------------------------------------------------------
async def test_구독하지_않은_심볼의_틱은_오지_않는다():
    feed = ReplayFeed(
        ticks=[
            tick("AAPL", T0, "100"),
            tick("MSFT", T0 + timedelta(seconds=1), "200"),
        ]
    )
    ticks = await replay(feed, "AAPL")
    assert [t.symbol for t in ticks] == ["AAPL"]


async def test_unsubscribe_후에는_그_심볼_틱이_안온다():
    feed = ReplayFeed(ticks=[tick("AAPL", T0, "100")])
    sink = Collector()
    feed.on_tick(sink)
    await feed.connect()
    await feed.subscribe(["AAPL"])
    await feed.unsubscribe(["AAPL"])
    await feed.run()
    assert sink.ticks == []


# ----------------------------------------------------------------------
# close / 생명주기
# ----------------------------------------------------------------------
async def test_close_후_run_하면_틱이_안온다():
    feed = ReplayFeed(ticks=[tick("AAPL", T0, "100")])
    sink = Collector()
    feed.on_tick(sink)
    await feed.connect()
    await feed.subscribe(["AAPL"])
    await feed.close()
    await feed.run()
    assert sink.ticks == []


async def test_핸들러_안에서_close_하면_이후_틱이_끊긴다():
    feed = ReplayFeed(
        ticks=[
            tick("AAPL", T0, "100"),
            tick("AAPL", T0 + timedelta(seconds=1), "101"),
            tick("AAPL", T0 + timedelta(seconds=2), "102"),
        ]
    )
    got: list[Tick] = []

    async def handler(t: Tick) -> None:
        got.append(t)
        if len(got) == 1:
            await feed.close()

    feed.on_tick(handler)
    await feed.connect()
    await feed.subscribe(["AAPL"])
    delivered = await feed.run()
    assert len(got) == 1
    assert delivered == 1


async def test_close_후_connect_는_거부된다():
    feed = ReplayFeed()
    await feed.close()
    with pytest.raises(EngineError):
        await feed.connect()


# ----------------------------------------------------------------------
# 잘못된 사용 / 속도
# ----------------------------------------------------------------------
async def test_connect_전_run_은_예외():
    feed = ReplayFeed(ticks=[tick("AAPL", T0, "100")])
    feed.on_tick(Collector())
    with pytest.raises(EngineError):
        await feed.run()


async def test_핸들러_없이_run_은_예외():
    feed = ReplayFeed(ticks=[tick("AAPL", T0, "100")])
    await feed.connect()
    with pytest.raises(ConfigError):
        await feed.run()


def test_음수_speed_는_거부된다():
    with pytest.raises(ConfigError):
        ReplayFeed(speed=-1.0)


async def test_speed_0_은_대기하지_않는다():
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    feed = ReplayFeed(
        ticks=[
            tick("AAPL", T0, "100"),
            tick("AAPL", T0 + timedelta(seconds=60), "101"),
        ],
        speed=0.0,
        sleep=fake_sleep,
    )
    await replay(feed)
    assert slept == []


async def test_speed_양수면_틱간격을_speed로_나눠_대기한다():
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    feed = ReplayFeed(
        ticks=[
            tick("AAPL", T0, "100"),
            tick("AAPL", T0 + timedelta(seconds=60), "101"),
        ],
        speed=2.0,
        sleep=fake_sleep,
    )
    await replay(feed)
    # 60초 간격 / speed 2 = 30초. 첫 틱은 대기 없음.
    assert slept == [30.0]
