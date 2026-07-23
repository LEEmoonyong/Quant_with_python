"""SqliteStateStore 테스트 — 재시작 복구가 핵심 (SPEC N4)."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from qus.adapters.store.sqlite_state import SqliteStateStore
from qus.core.errors import StateRecoveryError
from qus.core.models import Fill, Order, OrderStatus, OrderType, Side

D = Decimal
TS = datetime(2026, 7, 23, 15, 0, tzinfo=UTC)


@pytest.fixture
def store(tmp_path: Path):
    s = SqliteStateStore(tmp_path / "state.sqlite")
    yield s
    s.close()


def order(coid: str = "c-1", status: OrderStatus = OrderStatus.PENDING_NEW, **over) -> Order:
    kwargs = dict(
        client_order_id=coid,
        symbol="AAPL",
        side=Side.BUY,
        qty=D("10"),
        type=OrderType.LIMIT,
        created_at=TS,
        limit_price=D("190.10"),
        status=status,
    )
    kwargs.update(over)
    return Order(**kwargs)


def fill(coid: str = "c-1") -> Fill:
    return Fill(
        client_order_id=coid,
        symbol="AAPL",
        side=Side.BUY,
        qty=D("10"),
        price=D("190.10"),
        fee=D("4.75"),
        ts=TS,
    )


# ----------------------------------------------------------------------
# 스냅샷
# ----------------------------------------------------------------------
def test_스냅샷_왕복(store):
    store.save_snapshot("engine", {"symbol": "AAPL", "count": 3})
    assert store.load_snapshot("engine") == {"symbol": "AAPL", "count": 3}


def test_없는_키는_None(store):
    assert store.load_snapshot("없다") is None


def test_스냅샷_덮어쓰기(store):
    store.save_snapshot("k", {"v": 1})
    store.save_snapshot("k", {"v": 2})
    assert store.load_snapshot("k") == {"v": 2}


def test_스냅샷의_Decimal_이_보존된다(store):
    """float 로 돌아오면 재시작 후 평단이 조용히 달라진다."""
    store.save_snapshot("pos", {"avg_price": D("190.10"), "qty": D("3")})
    got = store.load_snapshot("pos")
    assert got["avg_price"] == D("190.10")
    assert isinstance(got["avg_price"], Decimal)
    assert str(got["avg_price"]) == "190.10"  # 스케일까지 보존


def test_스냅샷의_datetime_이_tz_aware_로_돌아온다(store):
    store.save_snapshot("t", {"opened_at": TS})
    got = store.load_snapshot("t")
    assert got["opened_at"] == TS
    assert got["opened_at"].tzinfo is not None


def test_직렬화_불가능한_값은_명확히_실패한다(store):
    from qus.core.errors import DataError

    with pytest.raises(DataError):
        store.save_snapshot("bad", {"obj": object()})


def test_깨진_스냅샷은_None_이_아니라_예외다(store, tmp_path):
    """None 을 돌려주면 '저장한 적 없음'과 구별되지 않아 엔진이 빈 상태로 시작한다."""
    store.save_snapshot("k", {"v": 1})
    store._con.execute("UPDATE snapshots SET payload = 'not-json' WHERE key = 'k'")
    store._con.commit()
    with pytest.raises(StateRecoveryError):
        store.load_snapshot("k")


# ----------------------------------------------------------------------
# 주문 기록·이력
# ----------------------------------------------------------------------
def test_주문_상태_전이가_최신으로_남고_이력이_쌓인다(store):
    o = order()
    store.record_order(o)  # PENDING_NEW
    o.status = OrderStatus.NEW
    o.broker_order_id = "KIS-1"
    store.record_order(o)
    o.status = OrderStatus.FILLED
    o.filled_qty = D("10")
    store.record_order(o)

    assert store.open_orders() == []  # FILLED 는 열린 주문이 아니다
    history = store.order_history("c-1")
    assert [h[0] for h in history] == ["PENDING_NEW", "NEW", "FILLED"]
    assert history[-1][1] == D("10")


def test_열린_주문이_조회된다(store):
    store.record_order(order("a", OrderStatus.NEW))
    store.record_order(order("b", OrderStatus.PARTIALLY_FILLED, filled_qty=D("3")))
    store.record_order(order("c", OrderStatus.CANCELED))

    open_ids = [o.client_order_id for o in store.open_orders()]
    assert open_ids == ["a", "b"]


def test_UNKNOWN_주문_조회(store):
    """UNKNOWN 이 하나라도 있으면 그 심볼 신규 주문 금지다 (ARCHITECTURE §7)."""
    store.record_order(order("u1", OrderStatus.UNKNOWN))
    store.record_order(order("n1", OrderStatus.NEW))

    unknown = store.unknown_orders()
    assert len(unknown) == 1
    assert unknown[0].client_order_id == "u1"
    assert unknown[0].status is OrderStatus.UNKNOWN


def test_주문의_Decimal_과_시각이_보존된다(store):
    store.record_order(order("p", OrderStatus.NEW, limit_price=D("190.10")))
    got = store.open_orders()[0]
    assert got.limit_price == D("190.10")
    assert str(got.limit_price) == "190.10"
    assert got.qty == D("10")
    assert got.created_at == TS
    assert got.created_at.tzinfo is not None


# ----------------------------------------------------------------------
# 체결
# ----------------------------------------------------------------------
def test_체결_기록과_조회(store):
    store.record_fill(fill("c-1"))
    store.record_fill(fill("c-2"))
    got = store.fills("AAPL")
    assert len(got) == 2
    assert got[0].price == D("190.10")
    assert got[0].fee == D("4.75")
    assert got[0].ts == TS


# ----------------------------------------------------------------------
# 재시작 복구 (가장 중요)
# ----------------------------------------------------------------------
def test_닫고_다시_열어도_데이터가_남아있다(tmp_path):
    """프로세스 강제 종료 후 재시작 시나리오. Phase 3 DoD."""
    path = tmp_path / "state.sqlite"

    first = SqliteStateStore(path)
    first.save_snapshot("engine", {"cash": D("100000.55")})
    first.record_order(order("o1", OrderStatus.UNKNOWN))
    first.record_fill(fill("o1"))
    first.close()  # 프로세스가 죽었다 치자

    second = SqliteStateStore(path)  # 재시작
    assert second.load_snapshot("engine") == {"cash": D("100000.55")}
    assert [o.client_order_id for o in second.unknown_orders()] == ["o1"]
    assert len(second.fills("AAPL")) == 1
    second.close()


def test_스키마_생성은_멱등이다(tmp_path):
    path = tmp_path / "state.sqlite"
    SqliteStateStore(path).close()
    SqliteStateStore(path).close()  # 두 번 열어도 안 깨진다
