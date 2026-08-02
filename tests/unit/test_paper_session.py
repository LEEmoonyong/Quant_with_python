"""페이퍼 세션 오케스트레이션 테스트 (Phase 4 진행순서 10).

전부 가짜 컴포넌트로 배선·수명주기만 검증한다 — 네트워크·실주문 없음.
`run_paper` 는 배관만 담으므로, "무엇을 무엇에 연결하고 종료 시 무엇을 닫는가"를 본다.
"""

import asyncio
from datetime import UTC, datetime

from qus.adapters.kis.codec import ExecutionEvent, ExecutionKind
from qus.core.models import Position, Side, Timeframe
from qus.engine.paper import BarRoute, _reconcile_loop, make_execution_handler, run_paper

NOW = datetime(2026, 7, 24, 18, 0, tzinfo=UTC)


class FakeBarSource:
    def __init__(self) -> None:
        self.handler = None
        self.started: tuple | None = None
        self.closed = False

    def on_bar(self, handler) -> None:  # noqa: ANN001
        self.handler = handler

    async def start(self, symbols, tf) -> None:  # noqa: ANN001
        self.started = (symbols, tf)

    async def close(self) -> None:
        self.closed = True


class FakeExecWs:
    def __init__(self) -> None:
        self.records_handler = None
        self.connected = False
        self.subscribed: tuple | None = None
        self.closed = False

    def on_records(self, tr_id, handler) -> None:  # noqa: ANN001
        self.records_handler = handler

    async def connect(self) -> None:
        self.connected = True

    async def subscribe(self, tr_id, tr_key) -> None:  # noqa: ANN001
        self.subscribed = (tr_id, tr_key)

    async def close(self) -> None:
        self.closed = True


class FakeBroker:
    def __init__(self) -> None:
        self.fill_handler = None
        self.recovered = False
        self.applied: list[ExecutionEvent] = []
        self.reconcile_unknown_calls = 0
        self.reconcile_pos_calls = 0
        #: 시작 시 훑기 요청. 루프(오늘만)와 구분해 기록한다.
        self.startup_lookbacks: list[int] = []

    def recover(self) -> None:
        self.recovered = True

    def on_fill(self, handler) -> None:  # noqa: ANN001
        self.fill_handler = handler

    async def apply_execution(self, event: ExecutionEvent) -> None:
        self.applied.append(event)

    async def reconcile_orders(self, *, lookback_days: int = 0) -> None:
        """UNKNOWN 해소 + **놓친 체결 복구.** 세션 루프가 부르는 것은 이쪽이다."""
        if lookback_days:
            self.startup_lookbacks.append(lookback_days)
        else:
            self.reconcile_unknown_calls += 1

    async def reconcile_positions(self, local, *, symbols=None) -> bool:  # noqa: ANN001
        self.reconcile_pos_calls += 1
        return True


class FakeEngine:
    def __init__(self) -> None:
        self.restored = False
        self.saved = 0
        self.preloaded: list | None = None
        self._bar_handler = lambda bar: asyncio.sleep(0)  # noqa: ARG005

    def restore_snapshot(self) -> bool:
        self.restored = True
        return False

    def save_snapshot(self) -> None:
        self.saved += 1

    def preload_warmup(self, bars) -> None:  # noqa: ANN001
        self.preloaded = list(bars)

    @property
    def bar_handler(self):  # noqa: ANN201
        return self._bar_handler

    async def on_broker_fill(self, fill) -> None:  # noqa: ANN001
        pass

    def positions(self) -> list[Position]:
        return []


# ----------------------------------------------------------------------
# run_paper 배선·수명주기
# ----------------------------------------------------------------------
async def test_run_paper_wires_and_shuts_down() -> None:
    engine, source, broker, ws = FakeEngine(), FakeBarSource(), FakeBroker(), FakeExecWs()
    stop = asyncio.Event()

    async def stopper() -> None:
        await asyncio.sleep(0)
        stop.set()

    await asyncio.gather(
        run_paper(
            engine=engine,
            routes=[BarRoute(source=source, symbols=["AAPL"], tf=Timeframe.M5)],
            broker=broker,
            exec_ws=ws,
            exec_tr_key="myhtsid",
            stop=stop,
            sleep=lambda s: asyncio.sleep(0),
        ),
        stopper(),
    )

    # 복구
    assert engine.restored is True
    assert broker.recovered is True
    # 배선
    assert source.handler is engine.bar_handler
    assert broker.fill_handler == engine.on_broker_fill
    assert ws.connected is True
    assert ws.subscribed == ("H0GSCNI9", "myhtsid")
    assert source.started == (["AAPL"], Timeframe.M5)
    # 우아한 종료
    assert source.closed is True
    assert ws.closed is True
    assert engine.saved >= 1


async def test_run_paper_preloads_warmup_before_start() -> None:
    """프리로드 봉이 bar_source.start 전에 engine.preload_warmup 으로 들어간다 (Phase 4-1 ①)."""
    engine, source, broker = FakeEngine(), FakeBarSource(), FakeBroker()
    stop = asyncio.Event()
    bars = ["b1", "b2", "b3"]  # 내용은 상관없다 — 배선만 본다

    async def preload():  # noqa: ANN202
        # 프리로드 시점에 봉 소스는 아직 시작 전이어야 한다.
        assert source.started is None
        return bars

    async def stopper() -> None:
        await asyncio.sleep(0)
        stop.set()

    await asyncio.gather(
        run_paper(
            engine=engine,
            routes=[BarRoute(source=source, symbols=["AAPL"], tf=Timeframe.M5, preload=preload)],
            broker=broker,
            stop=stop,
            sleep=lambda s: asyncio.sleep(0),
        ),
        stopper(),
    )

    assert engine.preloaded == bars
    assert source.started == (["AAPL"], Timeframe.M5)


async def test_run_paper_preload_failure_does_not_stop_session() -> None:
    """프리로드 조회가 실패해도 세션은 계속된다 — 워밍업은 최적화지 필수가 아니다."""
    engine, source, broker = FakeEngine(), FakeBarSource(), FakeBroker()
    stop = asyncio.Event()

    async def preload():  # noqa: ANN202
        raise RuntimeError("vendor down")

    async def stopper() -> None:
        await asyncio.sleep(0)
        stop.set()

    await asyncio.gather(
        run_paper(
            engine=engine,
            routes=[BarRoute(source=source, symbols=["AAPL"], tf=Timeframe.M5, preload=preload)],
            broker=broker,
            stop=stop,
            sleep=lambda s: asyncio.sleep(0),
        ),
        stopper(),
    )

    assert engine.preloaded is None  # 프리로드는 실패
    assert source.started == (["AAPL"], Timeframe.M5)  # 그래도 세션은 시작
    assert source.closed is True


async def test_run_paper_without_preload_is_ok() -> None:
    """preload 인자가 없으면 프리로드 없이 (기존 동작) 돈다."""
    engine, source, broker = FakeEngine(), FakeBarSource(), FakeBroker()
    stop = asyncio.Event()
    stop.set()
    await run_paper(
        engine=engine,
        routes=[BarRoute(source=source, symbols=["AAPL"], tf=Timeframe.M5)],
        broker=broker,
        stop=stop,
        sleep=lambda s: asyncio.sleep(0),
    )
    assert engine.preloaded is None
    assert source.closed is True


async def test_run_paper_without_exec_ws() -> None:
    engine, source, broker = FakeEngine(), FakeBarSource(), FakeBroker()
    stop = asyncio.Event()
    stop.set()  # 즉시 종료
    await run_paper(
        engine=engine,
        routes=[BarRoute(source=source, symbols=["AAPL"], tf=Timeframe.M5)],
        broker=broker,
        stop=stop,
        sleep=lambda s: asyncio.sleep(0),
    )
    assert source.closed is True
    assert engine.saved >= 1


# ----------------------------------------------------------------------
# 체결통보 핸들러
# ----------------------------------------------------------------------
def _exec_fields() -> list[str]:
    f = [""] * 25
    f[2], f[4], f[7] = "0000004336", "02", "AAPL"
    f[8], f[9], f[12], f[14], f[18] = "10", "001480100", "2", "01790", "6"
    return f


async def test_execution_handler_decodes_and_applies() -> None:
    applied: list[ExecutionEvent] = []

    async def apply(ev: ExecutionEvent) -> None:
        applied.append(ev)

    handler = make_execution_handler(apply)
    await handler([_exec_fields()], NOW)

    assert len(applied) == 1
    assert applied[0].kind is ExecutionKind.FILLED
    assert applied[0].symbol == "AAPL"
    assert applied[0].side is Side.BUY


async def test_execution_handler_drops_malformed() -> None:
    applied: list[ExecutionEvent] = []

    async def apply(ev: ExecutionEvent) -> None:
        applied.append(ev)

    handler = make_execution_handler(apply)
    await handler([["too", "short"]], NOW)  # 필드 부족 → 드롭
    assert applied == []


# ----------------------------------------------------------------------
# reconcile 루프
# ----------------------------------------------------------------------
async def test_reconcile_loop_runs_then_stops() -> None:
    broker, engine = FakeBroker(), FakeEngine()
    stop = asyncio.Event()
    calls = {"n": 0}

    async def sleep(_s: float) -> None:
        calls["n"] += 1
        if calls["n"] >= 2:  # 두 번째 sleep 에서 종료 → reconcile 은 1회 실행
            stop.set()
        await asyncio.sleep(0)

    await _reconcile_loop(broker, engine, stop, 30.0, sleep)
    assert broker.reconcile_unknown_calls == 1
    assert broker.reconcile_pos_calls == 1


async def test_reconcile_loop_survives_reconcile_error() -> None:
    engine = FakeEngine()
    stop = asyncio.Event()

    class BadBroker(FakeBroker):
        async def reconcile_orders(self, *, lookback_days: int = 0) -> None:
            raise RuntimeError("boom")

    broker = BadBroker()
    calls = {"n": 0}

    async def sleep(_s: float) -> None:
        calls["n"] += 1
        if calls["n"] >= 2:
            stop.set()
        await asyncio.sleep(0)

    # 예외가 나도 루프가 죽지 않고 stop 까지 돈다.
    await _reconcile_loop(broker, engine, stop, 30.0, sleep)
    assert stop.is_set()


# ----------------------------------------------------------------------
# 시작 시 밀린 체결 정리 (실측 2026-08-02)
# ----------------------------------------------------------------------
async def test_시작할_때_밀린_체결을_한_번_넓게_훑는다() -> None:
    """★ 세션이 꺼져 있던 사이의 체결은 오늘 것이 아니다. 그걸 정리하지 않고
    첫 봉을 받으면 엔진은 안 산 줄 알고 또 산다."""
    engine, broker, source, stop = FakeEngine(), FakeBroker(), FakeBarSource(), asyncio.Event()
    stop.set()

    await run_paper(
        engine=engine,
        routes=[BarRoute(source=source, symbols=["AAPL"], tf=Timeframe.M15)],
        broker=broker,
        stop=stop,
        startup_lookback_days=7,
        sleep=_no_sleep,
    )

    assert broker.startup_lookbacks == [7]


async def test_배선_뒤에_훑는다() -> None:
    """★ `on_fill` 보다 먼저 돌리면 복구된 체결이 갈 곳이 없어 버려진다."""
    engine, source, stop = FakeEngine(), FakeBarSource(), asyncio.Event()
    stop.set()
    order: list[str] = []

    class OrderedBroker(FakeBroker):
        def on_fill(self, handler) -> None:  # noqa: ANN001
            order.append("on_fill")
            super().on_fill(handler)

        async def reconcile_orders(self, *, lookback_days: int = 0) -> None:
            order.append(f"reconcile({lookback_days})")
            await super().reconcile_orders(lookback_days=lookback_days)

    await run_paper(
        engine=engine,
        routes=[BarRoute(source=source, symbols=["AAPL"], tf=Timeframe.M15)],
        broker=OrderedBroker(),
        stop=stop,
        startup_lookback_days=7,
        sleep=_no_sleep,
    )

    assert order[:2] == ["on_fill", "reconcile(7)"], order


async def test_시작_정리가_실패해도_세션은_뜬다() -> None:
    """포지션이 어긋난 채로라도 도는 편이, 아예 안 뜨는 것보다 낫다 — 대신 경고."""
    engine, source, stop = FakeEngine(), FakeBarSource(), asyncio.Event()
    stop.set()

    class BadBroker(FakeBroker):
        async def reconcile_orders(self, *, lookback_days: int = 0) -> None:
            if lookback_days:
                raise RuntimeError("KIS down")

    await run_paper(
        engine=engine,
        routes=[BarRoute(source=source, symbols=["AAPL"], tf=Timeframe.M15)],
        broker=BadBroker(),
        stop=stop,
        startup_lookback_days=7,
        sleep=_no_sleep,
    )

    assert source.started, "세션이 뜨지 않았다"


async def test_0이면_훑지_않는다() -> None:
    engine, broker, source, stop = FakeEngine(), FakeBroker(), FakeBarSource(), asyncio.Event()
    stop.set()

    await run_paper(
        engine=engine,
        routes=[BarRoute(source=source, symbols=["AAPL"], tf=Timeframe.M15)],
        broker=broker,
        stop=stop,
        startup_lookback_days=0,
        sleep=_no_sleep,
    )

    assert broker.startup_lookbacks == []


async def _no_sleep(_s: float) -> None:
    await asyncio.sleep(0)
