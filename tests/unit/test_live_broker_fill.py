"""LiveEngine.on_broker_fill — 실브로커 비동기 체결 반영 (Phase 4 진행순서 10).

리플레이 브로커는 봉 경계에서 체결을 주지만, 실브로커(KIS)는 웹소켓 체결 통보로
아무 때나 체결을 밀어 넣는다. 그 경로가 포트폴리오·상태·포지션을 올바로
갱신하는지 본다.

브로커는 자리만 채우면 된다 — 이 파일은 `on_broker_fill` 만 부르고 주문을 내지
않으므로, 어떤 브로커가 꽂혀 있는지는 결과에 영향이 없다.
"""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from qus.adapters.indicators.numpy_set import NumpyIndicators
from qus.adapters.store.sqlite_state import SqliteStateStore
from qus.core.models import Fill, Side, Timeframe
from qus.core.strategy.sma_cross import SmaCross
from qus.engine.live import LiveEngine
from tests.fakes.replay_broker import ReplayBroker

NOW = datetime(2026, 7, 24, 18, 0, tzinfo=UTC)


def make_engine(state: SqliteStateStore | None = None) -> LiveEngine:
    return LiveEngine(
        SmaCross(params={"fast": 2, "slow": 3}, timeframe=Timeframe.M5),
        ReplayBroker(),
        NumpyIndicators(),
        initial_cash=Decimal("100000"),
        target_weight_pct=Decimal("20"),
        state_store=state,
    )


def fill(side: Side = Side.BUY, qty: str = "10", price: str = "150") -> Fill:
    return Fill(
        client_order_id="c1",
        symbol="AAPL",
        side=side,
        qty=Decimal(qty),
        price=Decimal(price),
        ts=NOW,
    )


@pytest.fixture
def state(tmp_path: Path) -> SqliteStateStore:
    return SqliteStateStore(tmp_path / "state.sqlite")


async def test_broker_fill_updates_portfolio_and_positions(state: SqliteStateStore) -> None:
    engine = make_engine(state)

    await engine.on_broker_fill(fill(Side.BUY, "10", "150"))

    positions = engine.positions()
    assert len(positions) == 1
    assert positions[0].symbol == "AAPL"
    assert positions[0].qty == Decimal("10")
    assert positions[0].avg_price == Decimal("150")


async def test_broker_fill_recorded_to_state(state: SqliteStateStore) -> None:
    engine = make_engine(state)
    await engine.on_broker_fill(fill())
    assert len(state.fills("AAPL")) == 1


async def test_broker_fill_persists_snapshot(state: SqliteStateStore) -> None:
    engine = make_engine(state)
    await engine.on_broker_fill(fill())
    # 스냅샷이 저장돼 재시작 복구가 포지션을 살린다.
    fresh = make_engine(state)
    assert fresh.restore_snapshot() is True
    assert fresh.positions()[0].qty == Decimal("10")


async def test_broker_fill_without_state_is_ok() -> None:
    engine = make_engine(None)  # 상태저장소 없이도 죽지 않는다
    await engine.on_broker_fill(fill())
    assert engine.positions()[0].qty == Decimal("10")


async def test_sell_reduces_position(state: SqliteStateStore) -> None:
    engine = make_engine(state)
    await engine.on_broker_fill(fill(Side.BUY, "10", "150"))
    await engine.on_broker_fill(fill(Side.SELL, "4", "160"))
    assert engine.positions()[0].qty == Decimal("6")
