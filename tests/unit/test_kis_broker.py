"""KISBroker 테스트 (Phase 4 진행순서 7).

**UNKNOWN 을 먼저 검증한다** (ARCHITECTURE §7). 핵심 불변식:
- 접수 여부 모르는 주문은 `UNKNOWN`, 그 심볼의 신규 주문은 막힌다(중복 방지).
- 체결통보(`apply_execution`) 또는 reconcile 로 UNKNOWN 이 풀리면 심볼이 열린다.

rest 는 가짜(FakeRest)로 주입 — 네트워크·실주문 없음. state 는 실제 SQLite.
"""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from qus.adapters.broker.kis_broker import ExecutionEvent, ExecutionKind, KISBroker
from qus.adapters.kis import codec
from qus.adapters.store.sqlite_state import SqliteStateStore
from qus.core.errors import BrokerError, ConfigError, OrderRejected, OrderStateUnknown
from qus.core.models import Fill, Order, OrderStatus, OrderType, Position, Side

NOW = datetime(2026, 7, 24, 18, 0, tzinfo=UTC)


class FakeRest:
    """KISBroker 가 부르는 rest 표면만 흉내 낸다."""

    def __init__(self) -> None:
        self.submit_calls: list[Order] = []
        self.cancel_calls: list[Order] = []
        self.raise_on_submit: Exception | None = None
        self.ack_broker_id = "01790/0000004336"
        self._positions: list[Position] = []
        self._cash: dict[str, Decimal] = {}
        self._executions: list[codec.ExecutionRecord] = []
        self._balance_detail: list[codec.BalanceRow] = []
        self._cash_detail: list[codec.CurrencyCash] = []
        self.balance_detail_calls = 0
        self.cash_detail_calls = 0
        self.orderable_calls: list[tuple] = []

    async def submit(self, order: Order, *, exchange: codec.UsExchange) -> Order:
        self.submit_calls.append(order)
        if self.raise_on_submit is not None:
            raise self.raise_on_submit
        return replace(order, broker_order_id=self.ack_broker_id, status=OrderStatus.NEW)

    async def cancel(self, order: Order, *, exchange: codec.UsExchange) -> None:
        self.cancel_calls.append(order)

    async def positions(self) -> list[Position]:
        return list(self._positions)

    async def cash(self) -> dict[str, Decimal]:
        return dict(self._cash)

    async def executions(self, *, start: date, end: date) -> list[codec.ExecutionRecord]:
        return list(self._executions)

    async def balance_detail(self) -> list[codec.BalanceRow]:
        self.balance_detail_calls += 1
        return list(self._balance_detail)

    async def cash_detail(self) -> list[codec.CurrencyCash]:
        self.cash_detail_calls += 1
        return list(self._cash_detail)

    async def orderable(self, *, symbol, price, exchange_code):  # noqa: ANN001, ANN202
        self.orderable_calls.append((symbol, price, exchange_code))
        return codec.OrderableCash(
            amount=Decimal("99335.56"),
            currency="USD",
            max_qty=Decimal("491"),
            exchange_rate=Decimal("1465.4"),
            reference_symbol=symbol,
            reference_price=price,
        )


@pytest.fixture
def state(tmp_path: Path) -> SqliteStateStore:
    return SqliteStateStore(tmp_path / "state.sqlite")


def make_broker(
    state: SqliteStateStore, rest: FakeRest, **kw: object
) -> tuple[KISBroker, FakeRest]:
    # resolve_exchange 를 명시적으로 준다 (Phase 4-1 ④-a). 기본값 나스닥이 없어졌고,
    # 주지 않으면 ConfigError 다 — 테스트도 실제 배선과 같은 규약을 따른다.
    kw.setdefault("resolve_exchange", lambda _symbol: codec.UsExchange.NASDAQ)
    broker = KISBroker(
        rest=rest,  # type: ignore[arg-type]
        state=state,
        now=lambda: NOW,
        **kw,  # type: ignore[arg-type]
    )
    return broker, rest


def make_order(
    *, symbol: str = "AAPL", side: Side = Side.BUY, qty: str = "10", cid: str = "c1"
) -> Order:
    return Order(
        client_order_id=cid,
        symbol=symbol,
        side=side,
        qty=Decimal(qty),
        type=OrderType.LIMIT,
        created_at=NOW,
        limit_price=Decimal("150.00"),
    )


def exec_event(
    *,
    kind: ExecutionKind,
    symbol: str = "AAPL",
    side: Side = Side.BUY,
    qty: str = "10",
    price: str | None = "150.00",
    boid: str = "01790/0000004336",
) -> ExecutionEvent:
    return ExecutionEvent(
        broker_order_id=boid,
        symbol=symbol,
        side=side,
        kind=kind,
        qty=Decimal(qty),
        price=Decimal(price) if price is not None else None,
        ts=NOW,
    )


# ======================================================================
# UNKNOWN 우선 — 중복 주문 방지
# ======================================================================
async def test_submit_timeout_sets_unknown_and_reraises(state: SqliteStateStore) -> None:
    rest = FakeRest()
    rest.raise_on_submit = OrderStateUnknown("timeout")
    broker, _ = make_broker(state, rest)

    with pytest.raises(OrderStateUnknown):
        await broker.submit(make_order())

    order = await broker.get_order("c1")
    assert order.status is OrderStatus.UNKNOWN
    # 상태저장소에도 UNKNOWN 으로 남는다(재시작 복구용).
    assert state.unknown_orders()[0].client_order_id == "c1"


async def test_unknown_blocks_new_order_same_symbol(state: SqliteStateStore) -> None:
    """★ 핵심 ★ UNKNOWN 이 있는 심볼엔 신규 주문이 나가지 않는다."""
    rest = FakeRest()
    rest.raise_on_submit = OrderStateUnknown("timeout")
    broker, _ = make_broker(state, rest)
    with pytest.raises(OrderStateUnknown):
        await broker.submit(make_order(cid="c1"))

    # 같은 심볼 신규 주문 → 막힌다. rest.submit 은 호출되지 않는다(중복 없음).
    rest.raise_on_submit = None
    before = len(rest.submit_calls)
    with pytest.raises(BrokerError):
        await broker.submit(make_order(cid="c2"))
    assert len(rest.submit_calls) == before  # 전송 시도 없음


async def test_unknown_does_not_block_other_symbol(state: SqliteStateStore) -> None:
    rest = FakeRest()
    rest.raise_on_submit = OrderStateUnknown("t")
    broker, _ = make_broker(state, rest)
    with pytest.raises(OrderStateUnknown):
        await broker.submit(make_order(symbol="AAPL", cid="c1"))

    rest.raise_on_submit = None
    result = await broker.submit(make_order(symbol="MSFT", cid="c2"))
    assert result.status is OrderStatus.NEW


async def test_rejected_does_not_block_symbol(state: SqliteStateStore) -> None:
    rest = FakeRest()
    rest.raise_on_submit = OrderRejected("APBK: 잔고부족")
    broker, _ = make_broker(state, rest)
    with pytest.raises(OrderRejected):
        await broker.submit(make_order(cid="c1"))
    assert (await broker.get_order("c1")).status is OrderStatus.REJECTED

    # 거부는 "안 나간 것 확실" → 심볼 안 막힘.
    rest.raise_on_submit = None
    result = await broker.submit(make_order(cid="c2"))
    assert result.status is OrderStatus.NEW


# ======================================================================
# 정상 경로 · 멱등
# ======================================================================
async def test_submit_success(state: SqliteStateStore) -> None:
    broker, rest = make_broker(state, FakeRest())
    result = await broker.submit(make_order())
    assert result.status is OrderStatus.NEW
    assert result.broker_order_id == "01790/0000004336"
    assert len(rest.submit_calls) == 1


async def test_duplicate_submit_is_idempotent(state: SqliteStateStore) -> None:
    broker, rest = make_broker(state, FakeRest())
    first = await broker.submit(make_order(cid="c1"))
    again = await broker.submit(make_order(cid="c1"))
    assert again is first
    assert len(rest.submit_calls) == 1  # 두 번째는 전송 안 함


# ======================================================================
# 체결통보 반영 (apply_execution)
# ======================================================================
async def test_apply_execution_accepted(state: SqliteStateStore) -> None:
    broker, _ = make_broker(state, FakeRest())
    await broker.submit(make_order())
    await broker.apply_execution(exec_event(kind=ExecutionKind.ACCEPTED))
    assert (await broker.get_order("c1")).status is OrderStatus.NEW


async def test_apply_execution_fill_emits_and_fills(state: SqliteStateStore) -> None:
    broker, _ = make_broker(state, FakeRest())
    fills = []

    async def on_fill(f):  # noqa: ANN001, ANN202
        fills.append(f)

    broker.on_fill(on_fill)
    await broker.submit(make_order(qty="10"))

    await broker.apply_execution(exec_event(kind=ExecutionKind.FILLED, qty="10", price="151.0"))

    order = await broker.get_order("c1")
    assert order.status is OrderStatus.FILLED
    assert order.filled_qty == Decimal("10")
    assert len(fills) == 1
    assert fills[0].price == Decimal("151.0")


async def test_apply_execution_partial_fill(state: SqliteStateStore) -> None:
    broker, _ = make_broker(state, FakeRest())
    await broker.submit(make_order(qty="10"))
    await broker.apply_execution(exec_event(kind=ExecutionKind.FILLED, qty="4", price="150"))
    order = await broker.get_order("c1")
    assert order.status is OrderStatus.PARTIALLY_FILLED
    assert order.filled_qty == Decimal("4")


async def test_apply_execution_resolves_unknown_and_unblocks(state: SqliteStateStore) -> None:
    """UNKNOWN 이 체결통보로 풀리면 그 심볼이 다시 열린다."""
    rest = FakeRest()
    rest.raise_on_submit = OrderStateUnknown("t")
    broker, _ = make_broker(state, rest)
    with pytest.raises(OrderStateUnknown):
        await broker.submit(make_order(cid="c1", symbol="AAPL"))

    # 통보가 와서 접수됨을 확인 → UNKNOWN 입양 → NEW.
    await broker.apply_execution(exec_event(kind=ExecutionKind.ACCEPTED, symbol="AAPL"))
    assert (await broker.get_order("c1")).status is OrderStatus.NEW

    # 이제 같은 심볼 신규 주문이 나간다.
    rest.raise_on_submit = None
    result = await broker.submit(make_order(cid="c2", symbol="AAPL"))
    assert result.status is OrderStatus.NEW


async def test_apply_execution_untracked_is_ignored(state: SqliteStateStore) -> None:
    broker, _ = make_broker(state, FakeRest())
    # 추적하지 않는 주문의 통보 — 크래시 없이 무시.
    await broker.apply_execution(exec_event(kind=ExecutionKind.FILLED, boid="99/99", symbol="ZZZ"))


# ======================================================================
# reconcile — UNKNOWN 보정망
# ======================================================================
async def test_reconcile_resolves_unknown_from_executions(state: SqliteStateStore) -> None:
    rest = FakeRest()
    rest.raise_on_submit = OrderStateUnknown("t")
    broker, _ = make_broker(state, rest)
    with pytest.raises(OrderStateUnknown):
        await broker.submit(make_order(cid="c1", symbol="AAPL", qty="10"))

    rest._executions = [
        codec.ExecutionRecord(
            broker_order_id="01790/0000004336",
            orgn_odno="",
            symbol="AAPL",
            side=Side.BUY,
            order_qty=Decimal("10"),
            filled_qty=Decimal("10"),
            unfilled_qty=Decimal("0"),
            avg_fill_price=Decimal("150"),
            status_name="완료",
            rvse_cncl="",
            ord_tmd="160524",
        )
    ]
    await broker.reconcile_unknowns()

    order = await broker.get_order("c1")
    assert order.status is OrderStatus.FILLED
    assert order.broker_order_id == "01790/0000004336"


async def test_reconcile_rejects_unknown_after_miss_limit(state: SqliteStateStore) -> None:
    rest = FakeRest()
    rest.raise_on_submit = OrderStateUnknown("t")
    broker, _ = make_broker(state, rest, unknown_miss_limit=3)
    with pytest.raises(OrderStateUnknown):
        await broker.submit(make_order(cid="c1"))

    # 체결내역이 계속 비어 있음 → 3회 미발견이면 미접수(REJECTED)로 확정.
    for _ in range(3):
        await broker.reconcile_unknowns()

    assert (await broker.get_order("c1")).status is OrderStatus.REJECTED


# ======================================================================
# 포지션 드리프트
# ======================================================================
async def test_reconcile_positions_match(state: SqliteStateStore) -> None:
    rest = FakeRest()
    rest._positions = [
        Position(symbol="AAPL", qty=Decimal("10"), avg_price=Decimal("150"), opened_at=NOW)
    ]
    broker, _ = make_broker(state, rest)
    local = [Position(symbol="AAPL", qty=Decimal("10"), avg_price=Decimal("140"), opened_at=NOW)]
    # 평단이 달라도 수량이 같으면 일치로 본다.
    assert await broker.reconcile_positions(local) is True


async def test_reconcile_positions_drift_alerts_after_limit(state: SqliteStateStore) -> None:
    rest = FakeRest()
    rest._positions = [
        Position(symbol="AAPL", qty=Decimal("5"), avg_price=Decimal("150"), opened_at=NOW)
    ]
    broker, _ = make_broker(state, rest, drift_limit=2)
    local = [Position(symbol="AAPL", qty=Decimal("10"), avg_price=Decimal("150"), opened_at=NOW)]

    assert await broker.reconcile_positions(local) is False
    assert await broker.reconcile_positions(local) is False  # 2회 연속 → 경보(로그)


async def test_reconcile_positions_ignores_unmanaged_symbols(state: SqliteStateStore) -> None:
    """★ 실측(GOOGL) ★ 거래하지 않는 계좌 기존 보유는 대조에서 제외한다."""
    rest = FakeRest()
    # KIS 에는 GOOGL 1주가 있지만 우리는 AAPL 만 거래한다.
    rest._positions = [
        Position(symbol="GOOGL", qty=Decimal("1"), avg_price=Decimal("100"), opened_at=NOW)
    ]
    broker, _ = make_broker(state, rest)
    # AAPL 로 좁히면 GOOGL 은 무시 → 일치.
    assert await broker.reconcile_positions([], symbols={"AAPL"}) is True
    # 좁히지 않으면 GOOGL 때문에 불일치.
    assert await broker.reconcile_positions([]) is False


# ======================================================================
# 복구 · 위임 · 취소
# ======================================================================
async def test_recover_loads_open_and_unknown(state: SqliteStateStore) -> None:
    o = make_order(cid="c1")
    o.status = OrderStatus.NEW
    o.broker_order_id = "01790/0000004336"
    state.record_order(o)
    broker, _ = make_broker(state, FakeRest())

    broker.recover()

    restored = await broker.get_order("c1")
    assert restored.status is OrderStatus.NEW


async def test_positions_and_cash_delegate(state: SqliteStateStore) -> None:
    rest = FakeRest()
    rest._positions = [
        Position(symbol="AAPL", qty=Decimal("3"), avg_price=Decimal("100"), opened_at=NOW)
    ]
    rest._cash = {"USD": Decimal("1000")}
    broker, _ = make_broker(state, rest)
    assert (await broker.positions())[0].symbol == "AAPL"
    assert await broker.cash() == {"USD": Decimal("1000")}


async def test_cancel_delegates_and_keeps_status(state: SqliteStateStore) -> None:
    broker, rest = make_broker(state, FakeRest())
    await broker.submit(make_order(cid="c1"))
    await broker.cancel("c1")
    assert len(rest.cancel_calls) == 1
    # 취소 확정은 체결통보로 — 아직 CANCELED 아니다.
    assert (await broker.get_order("c1")).status is OrderStatus.NEW


async def test_cancel_unknown_order_raises(state: SqliteStateStore) -> None:
    broker, _ = make_broker(state, FakeRest())
    with pytest.raises(BrokerError):
        await broker.cancel("nope")


async def test_resolve_exchange_를_안_주면_주문을_거부한다(state: SqliteStateStore) -> None:
    """★ 기본값 나스닥으로 되돌아가지 않게 막는 가드 (Phase 4-1 ④-a).

    예전에는 미주입 시 모든 심볼이 NASDAQ 으로 나갔다. NYSE 종목이면
    `OVRS_EXCG_CD` 가 틀린 주문이 되므로 지금은 제출 전에 막는다.
    """
    broker = KISBroker(
        rest=FakeRest(),  # type: ignore[arg-type]
        state=state,
        now=lambda: NOW,
    )  # resolve_exchange 없음
    with pytest.raises(ConfigError, match="resolve_exchange"):
        await broker.submit(make_order())


# ----------------------------------------------------------------------
# 계좌 조회 (대시보드 계좌 탭) — 읽기 전용. 주문 상태 기계를 건드리지 않는다.
# ----------------------------------------------------------------------
def _balance_row(symbol: str, pct: str) -> codec.BalanceRow:
    return codec.BalanceRow(
        symbol=symbol,
        name=symbol,
        qty=Decimal(10),
        sellable_qty=Decimal(10),
        avg_price=Decimal(100),
        last_price=Decimal(120),
        eval_amount=Decimal(1200),
        pnl_amount=Decimal(200),
        pnl_pct=Decimal(pct),
        currency="USD",
        exchange="NASD",
        as_of=NOW,
    )


async def test_balance_detail_은_rest_에_위임한다(state: SqliteStateStore) -> None:
    rest = FakeRest()
    rest._balance_detail = [_balance_row("AAPL", "20.00")]
    broker, _ = make_broker(state, rest)

    rows = await broker.balance_detail()

    assert [r.symbol for r in rows] == ["AAPL"]
    assert rows[0].pnl_pct == Decimal("20.00")
    assert rest.balance_detail_calls == 1


async def test_cash_detail_은_rest_에_위임한다(state: SqliteStateStore) -> None:
    rest = FakeRest()
    rest._cash_detail = [
        codec.CurrencyCash(
            currency="USD",
            deposit=Decimal("1000"),
            available=Decimal("900"),
            withdrawable=Decimal("800"),
            exchange_rate=Decimal("1469.4"),
        )
    ]
    broker, _ = make_broker(state, rest)

    rows = await broker.cash_detail()

    assert rows[0].deposit == Decimal("1000")
    assert rest.cash_detail_calls == 1


async def test_계좌_조회는_주문_상태를_바꾸지_않는다(state: SqliteStateStore) -> None:
    """★ 조회가 UNKNOWN 차단을 풀어 버리면 중복 체결로 간다 (ARCHITECTURE §7)."""
    rest = FakeRest()
    rest.raise_on_submit = OrderStateUnknown("timeout")
    broker, _ = make_broker(state, rest)
    with pytest.raises(OrderStateUnknown):
        await broker.submit(make_order(cid="c1"))
    assert (await broker.get_order("c1")).status is OrderStatus.UNKNOWN

    await broker.balance_detail()
    await broker.cash_detail()

    assert (await broker.get_order("c1")).status is OrderStatus.UNKNOWN
    with pytest.raises(BrokerError, match="UNKNOWN"):
        await broker.submit(make_order(cid="c2"))


async def test_orderable_은_거래소를_해석해_넘긴다(state: SqliteStateStore) -> None:
    """★ 거래소 코드를 추측하지 않는다 (Phase 4-1 ④-a). 주문과 같은 매핑을 쓴다."""
    rest = FakeRest()
    broker, _ = make_broker(state, rest, resolve_exchange=lambda _s: codec.UsExchange.NYSE)

    got = await broker.orderable(symbol="KO", price=Decimal("70"))

    assert got.amount == Decimal("99335.56")
    assert rest.orderable_calls == [("KO", Decimal("70"), "NYSE")]


async def test_orderable_은_매핑에_없는_심볼을_거부한다(state: SqliteStateStore) -> None:
    broker = KISBroker(
        rest=FakeRest(),  # type: ignore[arg-type]
        state=state,
        now=lambda: NOW,
    )  # resolve_exchange 없음
    with pytest.raises(ConfigError, match="resolve_exchange"):
        await broker.orderable(symbol="AAPL", price=Decimal("100"))


# ----------------------------------------------------------------------
# 불일치 경보는 반복해서 떠들지 않는다 (실측 2026-07-31)
# ----------------------------------------------------------------------
def _alerts(entries: list[dict]) -> list[dict]:
    """`position drift alert` 만 골라낸다. structlog 은 표준 logging 을 타지 않아
    `caplog` 으로는 안 잡힌다 — `structlog.testing.capture_logs` 를 쓴다."""
    return [e for e in entries if e.get("event") == "position drift alert"]


def _holding(qty: str) -> list[Position]:
    return [Position(symbol="AAPL", qty=Decimal(qty), avg_price=Decimal(300), opened_at=NOW)]


async def test_같은_불일치는_계속_경보하지_않는다(state: SqliteStateStore) -> None:
    """★ 실측 ★ 계좌에 엔진이 모르는 1주가 있었더니 30초마다 `position drift alert`
    가 영원히 찍혔다. 20분 만에 42줄이다 — 파일 로그도 없는 상태에서 콘솔이
    그 한 줄로 덮이면 진짜 사건(첫 체결, 재연결 실패)이 묻힌다.

    처음은 크게 알리고, **같은 내용이면 조용해진다.**
    """
    from structlog.testing import capture_logs

    rest = FakeRest()
    rest._positions = _holding("1")
    broker, _ = make_broker(state, rest, drift_limit=1)

    with capture_logs() as entries:
        for _ in range(40):
            assert await broker.reconcile_positions([], symbols={"AAPL"}) is False

    assert 1 <= len(_alerts(entries)) <= 3, f"40회 대조에 경보 {len(_alerts(entries))}번"


async def test_불일치_내용이_바뀌면_즉시_다시_알린다(state: SqliteStateStore) -> None:
    """조용해지는 것과 **입을 닫는 것**은 다르다. 새 정보는 바로 말해야 한다."""
    from structlog.testing import capture_logs

    rest = FakeRest()
    rest._positions = _holding("1")
    broker, _ = make_broker(state, rest, drift_limit=1)

    with capture_logs() as entries:
        for _ in range(20):
            await broker.reconcile_positions([], symbols={"AAPL"})
        before = len(_alerts(entries))
        rest._positions = _holding("5")  # 수량이 바뀌었다 = 새 정보
        await broker.reconcile_positions([], symbols={"AAPL"})

    assert len(_alerts(entries)) == before + 1, "내용이 바뀌었는데 조용하다"


async def test_일치하면_다음_불일치는_다시_시끄럽다(state: SqliteStateStore) -> None:
    """한 번 맞았다가 다시 틀어지는 것은 새 사건이다."""
    from structlog.testing import capture_logs

    rest = FakeRest()
    rest._positions = _holding("1")
    broker, _ = make_broker(state, rest, drift_limit=1)

    with capture_logs() as entries:
        for _ in range(20):
            await broker.reconcile_positions([], symbols={"AAPL"})
        assert await broker.reconcile_positions(_holding("1"), symbols={"AAPL"}) is True
        before = len(_alerts(entries))
        await broker.reconcile_positions([], symbols={"AAPL"})  # 다시 불일치

    assert len(_alerts(entries)) == before + 1, "일치 뒤의 불일치는 새 사건이다"


# ======================================================================
# 놓친 체결 복구 — 체결통보를 못 받은 주문을 체결내역으로 되살린다
# ======================================================================
def exec_record(
    *,
    boid: str = "01790/0000004336",
    symbol: str = "AAPL",
    side: Side = Side.BUY,
    order_qty: str = "10",
    filled_qty: str = "10",
    price: str | None = "150.00",
    status: str = "완료",
) -> codec.ExecutionRecord:
    return codec.ExecutionRecord(
        broker_order_id=boid,
        orgn_odno="",
        symbol=symbol,
        side=side,
        order_qty=Decimal(order_qty),
        filled_qty=Decimal(filled_qty),
        unfilled_qty=Decimal(order_qty) - Decimal(filled_qty),
        avg_fill_price=Decimal(price) if price is not None else None,
        status_name=status,
        rvse_cncl="",
        ord_tmd="160524",
    )


async def test_체결통보를_놓친_주문이_복구된다(state: SqliteStateStore) -> None:
    """★ 실측 2026-08-01 ★ 세션이 없을 때 낸 수동 주문이 KIS 에서 체결됐는데
    우리 장부엔 `NEW` 로 남고 체결 기록이 0건이었다. `reconcile_unknowns` 가
    이름 그대로 UNKNOWN 만 봤기 때문이다 — 답을 눈앞에 두고 지나쳤다.

    웹소켓이 끊긴 사이 전략 주문이 체결돼도 같은 길로 샌다. 그때 엔진은 안 산
    줄 알고 **또 산다.**
    """
    rest = FakeRest()
    broker, _ = make_broker(state, rest)
    await broker.submit(make_order(cid="c1"))  # NEW, broker_order_id 부여됨

    fills: list[Fill] = []
    broker.on_fill(_collect(fills))
    rest._executions = [exec_record()]
    await broker.reconcile_orders()

    assert (await broker.get_order("c1")).status is OrderStatus.FILLED
    assert len(fills) == 1
    assert fills[0].qty == Decimal("10")
    assert fills[0].price == Decimal("150.00")


def _collect(bucket: list[Fill]):  # noqa: ANN202
    async def handler(fill: Fill) -> None:
        bucket.append(fill)

    return handler


async def test_이미_반영한_체결을_두_번_세지_않는다(state: SqliteStateStore) -> None:
    """★ 가장 위험한 지점 ★ 체결통보로 이미 반영한 것을 reconcile 이 또 넣으면
    포지션이 부풀어 오른다. 기준은 `order.filled_qty` — 우리가 이미 회계한 양이다."""
    rest = FakeRest()
    broker, _ = make_broker(state, rest)
    await broker.submit(make_order(cid="c1"))

    fills: list[Fill] = []
    broker.on_fill(_collect(fills))
    await broker.apply_execution(exec_event(kind=ExecutionKind.FILLED))  # 통보로 먼저 반영
    assert len(fills) == 1

    rest._executions = [exec_record()]
    await broker.reconcile_orders()
    await broker.reconcile_orders()  # 여러 번 돌아도

    assert len(fills) == 1, "같은 체결이 두 번 세어졌다"


async def test_부분체결분만_추가로_반영한다(state: SqliteStateStore) -> None:
    """통보로 3주를 받았는데 체결내역이 10주면, 차이 7주만 넣는다."""
    rest = FakeRest()
    broker, _ = make_broker(state, rest)
    await broker.submit(make_order(cid="c1"))

    fills: list[Fill] = []
    broker.on_fill(_collect(fills))
    await broker.apply_execution(exec_event(kind=ExecutionKind.FILLED, qty="3"))
    rest._executions = [exec_record(filled_qty="10")]
    await broker.reconcile_orders()

    assert [f.qty for f in fills] == [Decimal("3"), Decimal("7")]
    assert (await broker.get_order("c1")).status is OrderStatus.FILLED


async def test_주문번호의_0_패딩이_달라도_같은_주문으로_본다(state: SqliteStateStore) -> None:
    """★ 실측 ★ 주문 응답은 `00950/0000050931`, 체결내역은 `00950/50931` 이다.
    문자열로 비교하면 같은 주문을 못 찾고 체결을 통째로 버린다."""
    rest = FakeRest()
    rest.ack_broker_id = "00950/0000050931"
    broker, _ = make_broker(state, rest)
    await broker.submit(make_order(cid="c1"))

    fills: list[Fill] = []
    broker.on_fill(_collect(fills))
    rest._executions = [exec_record(boid="00950/50931")]
    await broker.reconcile_orders()

    assert len(fills) == 1, "0 패딩 차이로 체결을 놓쳤다"


async def test_체결가가_없으면_반영하지_않는다(state: SqliteStateStore) -> None:
    """접수만 되고 아직 체결 전이면 단가가 없다. 0 으로 넣으면 손익이 망가진다."""
    rest = FakeRest()
    broker, _ = make_broker(state, rest)
    await broker.submit(make_order(cid="c1"))

    fills: list[Fill] = []
    broker.on_fill(_collect(fills))
    rest._executions = [exec_record(filled_qty="10", price=None)]
    await broker.reconcile_orders()

    assert fills == []


async def test_다른_주문의_체결을_가져오지_않는다(state: SqliteStateStore) -> None:
    rest = FakeRest()
    broker, _ = make_broker(state, rest)
    await broker.submit(make_order(cid="c1"))

    fills: list[Fill] = []
    broker.on_fill(_collect(fills))
    rest._executions = [exec_record(boid="99999/1", symbol="MSFT")]
    await broker.reconcile_orders()

    assert fills == []
    assert (await broker.get_order("c1")).status is OrderStatus.NEW


async def test_UNKNOWN_해소는_그대로_동작한다(state: SqliteStateStore) -> None:
    """넓히면서 원래 기능이 죽으면 안 된다 (ARCHITECTURE §7)."""
    rest = FakeRest()
    rest.raise_on_submit = OrderStateUnknown("timeout")
    broker, _ = make_broker(state, rest)
    with pytest.raises(OrderStateUnknown):
        await broker.submit(make_order(cid="c1"))

    rest._executions = [exec_record(boid="01790/777")]
    await broker.reconcile_orders()

    assert (await broker.get_order("c1")).status is OrderStatus.FILLED


async def test_lookback_을_주면_그만큼_거슬러_조회한다(state: SqliteStateStore) -> None:
    """★ 세션이 꺼져 있던 사이의 체결은 **오늘 것이 아니다** (실측: 07-28 체결이
    08-02 까지 미체결로 남았다). 시작할 때 한 번 넓게 훑어야 밀린 것이 정리된다."""
    rest = SpyExecRest()
    broker, _ = make_broker(state, rest)
    await broker.submit(make_order(cid="c1"))

    await broker.reconcile_orders(lookback_days=7)

    start, end = rest.exec_calls[-1]
    assert end - start == timedelta(days=7)
    assert end == NOW.astimezone(ZoneInfo("Asia/Seoul")).date()


async def test_기본은_오늘만_본다(state: SqliteStateStore) -> None:
    """루프는 30초마다 돈다. 매번 여러 페이지를 받으면 유량을 거기 다 쓴다."""
    rest = SpyExecRest()
    broker, _ = make_broker(state, rest)
    await broker.submit(make_order(cid="c1"))

    await broker.reconcile_orders()

    start, end = rest.exec_calls[-1]
    assert start == end


class SpyExecRest(FakeRest):
    """체결내역 조회 구간을 기록한다."""

    def __init__(self) -> None:
        super().__init__()
        self.exec_calls: list[tuple[date, date]] = []

    async def executions(self, *, start: date, end: date) -> list[codec.ExecutionRecord]:
        self.exec_calls.append((start, end))
        return list(self._executions)
