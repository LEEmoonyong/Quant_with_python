"""워밍업 프리로드 — 대기 없이 첫 라이브 봉부터 신호 (Phase 4-1 ①).

세션 시작 시 최근 마감 봉을 미리 넣어 전략을 즉시 "워밍업 완료" 상태로 만든다.
**프리로드 봉으로는 절대 주문을 내지 않는다** — 히스토리·지표만 채우고
`strategy.on_start` 를 한 번 호출한 뒤, 첫 라이브 봉부터 차트와 같은 타이밍에
신호가 난다. 여기서는 그 세 가지(히스토리 시딩·on_start 1회·프리로드 중 주문 0건)를
증명하고, cli 배선용 헬퍼(조회 구간·마지막 need 개 슬라이스)도 검증한다.
"""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from qus.adapters.indicators.numpy_set import NumpyIndicators
from qus.cli import _make_warmup_preloader, _warmup_lookback
from qus.core.errors import EngineError
from qus.core.models import Bar, Side, Signal, Timeframe
from qus.core.strategy.base import Strategy
from qus.core.strategy.context import StrategyContext
from qus.engine.live import LiveEngine
from tests.fakes.fake_vendor import FakeVendor

NOW = datetime(2026, 7, 24, 18, 0, tzinfo=UTC)


# ----------------------------------------------------------------------
# 가짜 컴포넌트
# ----------------------------------------------------------------------
class SpyBroker:
    """실브로커처럼 `on_bar` 가 없는 브로커. submit 호출을 기록한다."""

    def __init__(self) -> None:
        self.submitted: list = []
        self._fill_handler = None

    def on_fill(self, handler) -> None:  # noqa: ANN001
        self._fill_handler = handler

    async def submit(self, order):  # noqa: ANN001, ANN201
        self.submitted.append(order)
        return order


class WarmupSpyStrategy(Strategy):
    """워밍업 4봉. on_start·on_bar 호출을 기록하고 라이브 봉마다 매수 신호를 낸다."""

    name = "warmup_spy"

    def __init__(
        self,
        params: Mapping[str, object] | None = None,
        timeframe: Timeframe = Timeframe.M5,
    ) -> None:
        super().__init__(params, timeframe)
        self.on_start_calls = 0
        self.on_start_len = 0
        self.on_bar_calls = 0

    def compute_warmup(self) -> int:
        return 4

    def on_start(self, warmup: list[Bar], ctx: StrategyContext) -> None:
        self.on_start_calls += 1
        self.on_start_len = len(warmup)

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        self.on_bar_calls += 1
        return [
            Signal(
                symbol=bar.symbol,
                side=Side.BUY,
                strength=1.0,
                reason="spy buy",
                stop_price=bar.close - Decimal("1"),
            )
        ]


def make_bar(ts: datetime, close: str, symbol: str = "AAPL", tf: Timeframe = Timeframe.M5) -> Bar:
    price = Decimal(close)
    return Bar(
        symbol=symbol,
        ts=ts,
        tf=tf,
        open=price,
        high=price,
        low=price,
        close=price,
        volume=Decimal("100"),
    )


def make_series(n: int, *, start: datetime = NOW, symbol: str = "AAPL") -> list[Bar]:
    """`n` 개의 M5 봉. 5분 간격, 종가는 100 부터 1씩 증가."""
    return [
        make_bar(start + timedelta(minutes=5 * i), str(100 + i), symbol=symbol) for i in range(n)
    ]


def make_engine(strategy: Strategy, broker: SpyBroker) -> LiveEngine:
    return LiveEngine(
        strategy,
        broker,
        NumpyIndicators(),
        initial_cash=Decimal("100000"),
        target_weight_pct=Decimal("20"),
    )


# ----------------------------------------------------------------------
# LiveEngine.preload_warmup
# ----------------------------------------------------------------------
def test_preload_seeds_history_and_calls_on_start_once() -> None:
    strat = WarmupSpyStrategy()
    engine = make_engine(strat, SpyBroker())

    engine.preload_warmup(make_series(6))  # warmup=4, 6봉이면 충분

    assert strat.on_start_calls == 1
    assert strat.on_start_len == 6


async def test_preload_submits_no_orders() -> None:
    """프리로드 구간에서는 planner/submit 을 절대 타지 않는다 (핵심 불변식)."""
    strat = WarmupSpyStrategy()
    broker = SpyBroker()
    engine = make_engine(strat, broker)

    engine.preload_warmup(make_series(6))

    assert broker.submitted == []
    assert strat.on_bar_calls == 0  # on_bar 도 프리로드에서 불리지 않는다


async def test_first_live_bar_produces_order_after_preload() -> None:
    """프리로드로 워밍업이 차면 첫 라이브 봉에서 바로 신호→주문이 나간다."""
    strat = WarmupSpyStrategy()
    broker = SpyBroker()
    engine = make_engine(strat, broker)

    series = make_series(6)
    engine.preload_warmup(series)

    live = make_bar(series[-1].ts + timedelta(minutes=5), "106")
    await engine.bar_handler(live)

    assert strat.on_bar_calls == 1
    assert len(broker.submitted) == 1
    assert broker.submitted[0].symbol == "AAPL"


async def test_on_start_not_called_again_on_live_bars() -> None:
    """프리로드에서 on_start 를 이미 불렀으면 라이브 봉에서 다시 부르지 않는다."""
    strat = WarmupSpyStrategy()
    engine = make_engine(strat, SpyBroker())

    series = make_series(6)
    engine.preload_warmup(series)
    live = make_bar(series[-1].ts + timedelta(minutes=5), "106")
    await engine.bar_handler(live)

    assert strat.on_start_calls == 1


async def test_preload_below_warmup_defers_on_start_to_live() -> None:
    """프리로드가 워밍업 미만이면 on_start 는 라이브에서 봉이 찰 때 정상 경로로 불린다."""
    strat = WarmupSpyStrategy()  # warmup=4
    engine = make_engine(strat, SpyBroker())

    series = make_series(2)  # 2 < 4
    engine.preload_warmup(series)
    assert strat.on_start_calls == 0  # 아직

    ts = series[-1].ts
    for i in range(3):  # 2 + 2 = 4 번째에 on_start
        ts = ts + timedelta(minutes=5)
        await engine.bar_handler(make_bar(ts, str(200 + i)))

    assert strat.on_start_calls == 1


def test_preload_empty_is_noop() -> None:
    strat = WarmupSpyStrategy()
    engine = make_engine(strat, SpyBroker())
    engine.preload_warmup([])
    assert strat.on_start_calls == 0


def test_preload_after_live_bars_is_rejected() -> None:
    """프리로드는 라이브 봉 처리 전에 한 번만. 이후 호출은 예외다."""
    strat = WarmupSpyStrategy()
    engine = make_engine(strat, SpyBroker())
    engine.preload_warmup(make_series(6))
    with pytest.raises(EngineError):
        engine.preload_warmup(make_series(2))


def test_preload_rejects_unfinal_bar() -> None:
    strat = WarmupSpyStrategy()
    engine = make_engine(strat, SpyBroker())
    bad = make_bar(NOW, "100")
    object.__setattr__(bad, "is_final", False)
    with pytest.raises(EngineError):
        engine.preload_warmup([bad])


def test_preload_groups_multiple_symbols() -> None:
    """심볼이 섞인 프리로드는 종목별로 나뉜다 (Phase 4-1 ④-b).

    ④-b 전에는 거부했다. 이제 멀티심볼 엔진이므로 종목별 히스토리로 흩어지고,
    워밍업이 찬 종목마다 on_start 가 한 번씩 불린다.
    """
    strat = WarmupSpyStrategy()  # warmup=4
    engine = make_engine(strat, SpyBroker())

    bars = make_series(6, symbol="AAPL") + make_series(6, symbol="MSFT")
    engine.preload_warmup(bars)

    assert strat.on_start_calls == 2  # 종목당 1회
    assert strat.on_start_len == 6


async def test_preload_multi_symbol_then_live_bars_route_separately() -> None:
    """프리로드 후 각 종목의 첫 라이브 봉에서 그 종목 신호가 난다."""
    strat = WarmupSpyStrategy()
    broker = SpyBroker()
    engine = make_engine(strat, broker)

    aapl = make_series(6, symbol="AAPL")
    msft = make_series(6, symbol="MSFT")
    engine.preload_warmup(aapl + msft)

    await engine.bar_handler(make_bar(aapl[-1].ts + timedelta(minutes=5), "106", symbol="AAPL"))
    await engine.bar_handler(make_bar(msft[-1].ts + timedelta(minutes=5), "106", symbol="MSFT"))

    assert [o.symbol for o in broker.submitted] == ["AAPL", "MSFT"]


def test_preload_rejects_out_of_order_within_symbol() -> None:
    """같은 심볼 안에서는 여전히 시간순이어야 한다."""
    strat = WarmupSpyStrategy()
    engine = make_engine(strat, SpyBroker())
    bars = [
        make_bar(NOW + timedelta(minutes=5), "100", symbol="AAPL"),
        make_bar(NOW, "101", symbol="AAPL"),
    ]
    with pytest.raises(EngineError):
        engine.preload_warmup(bars)


def test_preload_rejects_out_of_order() -> None:
    strat = WarmupSpyStrategy()
    engine = make_engine(strat, SpyBroker())
    bars = [make_bar(NOW + timedelta(minutes=5), "100"), make_bar(NOW, "101")]
    with pytest.raises(EngineError):
        engine.preload_warmup(bars)


# ----------------------------------------------------------------------
# cli 배선 헬퍼 — 조회 구간 계산 + 마지막 need 개 슬라이스
# ----------------------------------------------------------------------
class ClosableFakeVendor(FakeVendor):
    """aclose 가 불렸는지 기록하는 가짜 벤더."""

    def __init__(self, bars: list[Bar]) -> None:
        super().__init__(bars)
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


def test_warmup_lookback_covers_intraday_and_daily() -> None:
    # 분봉: 하루 안에 need 개가 다 들어갈 만큼 짧아도 최소 며칠은 잡는다.
    assert _warmup_lookback(Timeframe.M5, 14) >= timedelta(days=7)
    # 일봉: need 개가 곧 need 거래일 → 주말·휴장 여유로 need*2 이상.
    assert _warmup_lookback(Timeframe.D1, 210) >= timedelta(days=210)
    # 주봉: 단위가 주라 훨씬 길다.
    assert _warmup_lookback(Timeframe.W1, 52) >= timedelta(days=52 * 7)


async def test_preloader_returns_last_need_bars() -> None:
    now = datetime(2026, 7, 24, 20, 0, tzinfo=UTC)
    # now 직전 몇 시간에 걸친 50개 M5 봉 (전부 조회 구간 안).
    series = [make_bar(now - timedelta(minutes=5 * (50 - i)), str(100 + i)) for i in range(50)]
    vendor = ClosableFakeVendor(series)

    preload = _make_warmup_preloader(
        vendor, "AAPL", Timeframe.M5, warmup=4, buffer=10, now_fn=lambda: now
    )
    bars = await preload()

    assert len(bars) == 14  # warmup(4) + buffer(10)
    assert bars == series[-14:]
    assert vendor.closed is True  # 일회용 벤더는 닫는다


async def test_preloader_fetches_every_symbol() -> None:
    """다종목이면 종목마다 조회한다 (Phase 4-1 ④-b). 이전에는 symbols[0] 뿐이었다."""
    now = datetime(2026, 7, 24, 20, 0, tzinfo=UTC)
    series = [
        make_bar(now - timedelta(minutes=5 * (30 - i)), str(100 + i), symbol=sym)
        for sym in ("AAPL", "MSFT")
        for i in range(30)
    ]
    vendor = ClosableFakeVendor(series)

    preload = _make_warmup_preloader(
        vendor, ["AAPL", "MSFT"], Timeframe.M5, warmup=4, buffer=6, now_fn=lambda: now
    )
    bars = await preload()

    assert {b.symbol for b in bars} == {"AAPL", "MSFT"}
    assert len(bars) == 20  # 종목당 warmup(4)+buffer(6)
    assert [c[0] for c in vendor.calls] == ["AAPL", "MSFT"]
    assert vendor.closed is True  # 전 종목 조회 뒤 한 번만 닫는다


async def test_preloader_survives_one_symbol_failure() -> None:
    """한 종목 조회가 실패해도 나머지는 살린다 — 아니면 전부 라이브로 기다리게 된다."""
    now = datetime(2026, 7, 24, 20, 0, tzinfo=UTC)
    series = [
        make_bar(now - timedelta(minutes=5 * (30 - i)), str(100 + i), symbol="MSFT")
        for i in range(30)
    ]

    class FlakyVendor(ClosableFakeVendor):
        async def fetch(self, symbol, tf, start, end):  # noqa: ANN001, ANN202
            if symbol == "AAPL":
                raise RuntimeError("vendor hiccup")
            return await super().fetch(symbol, tf, start, end)

    preload = _make_warmup_preloader(
        FlakyVendor(series), ["AAPL", "MSFT"], Timeframe.M5, warmup=4, buffer=6, now_fn=lambda: now
    )
    bars = await preload()

    assert {b.symbol for b in bars} == {"MSFT"}  # AAPL 은 빠지고 MSFT 는 남는다
    assert len(bars) == 10


async def test_preloader_skips_when_no_warmup() -> None:
    vendor = ClosableFakeVendor(make_series(10))
    preload = _make_warmup_preloader(
        vendor, "AAPL", Timeframe.M5, warmup=0, buffer=10, now_fn=lambda: NOW
    )
    assert await preload() == []
    assert vendor.calls == []  # 조회조차 하지 않는다


async def test_preloader_drops_extended_hours_bars() -> None:
    """프리로드도 라이브와 같은 편에 서야 한다 (KIS_NOTES §4).

    라이브 틱 집계는 정규장만 담는데 프리로드가 시간외 봉을 섞으면, 워밍업
    구간과 라이브 구간이 서로 다른 데이터로 지표를 계산한다.
    """
    from tests.fakes.fixed_calendar import FixedCalendar

    now = datetime(2026, 7, 24, 21, 0, tzinfo=UTC)  # 금요일 애프터마켓
    # 12:00~20:55 UTC 를 5분 간격으로 채운다 — 프리마켓·정규장·애프터마켓이 섞인다.
    start = datetime(2026, 7, 24, 12, 0, tzinfo=UTC)
    series = [make_bar(start + timedelta(minutes=5 * i), str(100 + i)) for i in range(108)]
    vendor = ClosableFakeVendor(series)

    preload = _make_warmup_preloader(
        vendor,
        "AAPL",
        Timeframe.M5,
        warmup=4,
        buffer=10,
        now_fn=lambda: now,
        calendar=FixedCalendar(),
    )
    bars = await preload()

    assert len(bars) == 14
    # 정규장 [13:30, 20:00) 안의 마지막 14봉 = 18:50 ~ 19:55
    assert bars[0].ts == datetime(2026, 7, 24, 18, 50, tzinfo=UTC)
    assert bars[-1].ts == datetime(2026, 7, 24, 19, 55, tzinfo=UTC)


async def test_preloader_does_not_filter_daily_bars() -> None:
    """D1 봉의 ts 는 UTC 자정이라 세션 안에 있을 수 없다. 필터를 태우면 전멸한다."""
    from tests.fakes.fixed_calendar import FixedCalendar

    now = datetime(2026, 7, 24, 21, 0, tzinfo=UTC)
    series = [
        make_bar(
            datetime(2026, 7, 24, tzinfo=UTC) - timedelta(days=30 - i),
            str(100 + i),
            tf=Timeframe.D1,
        )
        for i in range(30)
    ]
    vendor = ClosableFakeVendor(series)

    preload = _make_warmup_preloader(
        vendor,
        "AAPL",
        Timeframe.D1,
        warmup=4,
        buffer=10,
        now_fn=lambda: now,
        calendar=FixedCalendar(),
    )

    assert len(await preload()) == 14


async def test_preloader_without_calendar_keeps_every_bar() -> None:
    now = datetime(2026, 7, 24, 21, 0, tzinfo=UTC)
    start = datetime(2026, 7, 24, 12, 0, tzinfo=UTC)
    series = [make_bar(start + timedelta(minutes=5 * i), str(100 + i)) for i in range(108)]
    vendor = ClosableFakeVendor(series)

    preload = _make_warmup_preloader(
        vendor, "AAPL", Timeframe.M5, warmup=4, buffer=10, now_fn=lambda: now
    )
    bars = await preload()

    assert bars == series[-14:]


async def test_preloader_queries_expected_window() -> None:
    now = datetime(2026, 7, 24, 20, 0, tzinfo=UTC)
    vendor = ClosableFakeVendor([])
    preload = _make_warmup_preloader(
        vendor, "MSFT", Timeframe.D1, warmup=200, buffer=10, now_fn=lambda: now
    )
    await preload()

    assert len(vendor.calls) == 1
    symbol, tf, start, end = vendor.calls[0]
    assert symbol == "MSFT"
    assert tf is Timeframe.D1
    assert end == now
    assert start == now - _warmup_lookback(Timeframe.D1, 210)
