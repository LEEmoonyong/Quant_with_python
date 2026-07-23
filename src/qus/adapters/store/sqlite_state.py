"""`StateStore` 포트의 SQLite 구현 — 재시작 복구의 근거 (SPEC N4).

프로세스가 죽어도 포지션·미체결 주문·전략 상태를 복구할 수 있어야 한다.
`data/state.sqlite` 하나에 스냅샷·주문·체결·주문 이력이 산다 (SPEC §4.4).

## Decimal 을 문자열로 저장한다

SQLite 에는 Decimal 타입이 없다. REAL 로 저장하면 이진 부동소수 오차가
들어오고, 그 값이 재시작 후 포지션 평단이 된다 — 저장 포맷이 값을 몰래
바꾸는 가장 비싼 종류의 실수다. `duckdb_repo.py` 가 Parquet 에서 같은 이유로
문자열을 택했고, 여기도 같은 선택을 한다. `Decimal(str)` 왕복은 무손실이다.

## 시각은 ISO8601 문자열이다

SQLite 는 tz 를 모른다. ISO8601 로 저장하고 읽을 때 `datetime.fromisoformat` 으로
복원하면 tz-aware 가 유지된다 (규칙 3).

## 주문은 최신 상태 + 이력을 함께 남긴다

`record_order` 는 같은 `client_order_id` 로 여러 번 불린다 (PENDING_NEW → NEW →
FILLED). `orders` 테이블은 최신 상태로 덮어쓰고, `order_history` 에는 모든 호출을
append 한다. "이 주문이 어떻게 됐는지"를 사후에 추적할 수 있어야 한다 (SPEC N5).

## 동시성

단일 프로세스 전제다 (SPEC §2: 계좌 1개, 엔진 1개). WAL 모드는 켜 두지만
그것은 크래시 내구성을 위한 것이지 다중 프로세스 동시 쓰기를 지원하려는 것이
아니다.
"""

import json
import sqlite3
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import structlog

from qus.core.clock import ensure_utc
from qus.core.errors import DataError, StateRecoveryError
from qus.core.models import Fill, Order, OrderStatus, OrderType, Side

log = structlog.get_logger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    key         TEXT PRIMARY KEY,
    payload     TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    client_order_id  TEXT PRIMARY KEY,
    symbol           TEXT NOT NULL,
    side             TEXT NOT NULL,
    qty              TEXT NOT NULL,
    type             TEXT NOT NULL,
    limit_price      TEXT,
    status           TEXT NOT NULL,
    broker_order_id  TEXT,
    filled_qty       TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS order_history (
    seq              INTEGER PRIMARY KEY AUTOINCREMENT,
    client_order_id  TEXT NOT NULL,
    status           TEXT NOT NULL,
    filled_qty       TEXT NOT NULL,
    broker_order_id  TEXT,
    recorded_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_order_history_id ON order_history (client_order_id);
CREATE TABLE IF NOT EXISTS fills (
    seq              INTEGER PRIMARY KEY AUTOINCREMENT,
    client_order_id  TEXT NOT NULL,
    symbol           TEXT NOT NULL,
    side             TEXT NOT NULL,
    qty              TEXT NOT NULL,
    price            TEXT NOT NULL,
    fee              TEXT NOT NULL,
    ts               TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fills_symbol ON fills (symbol);
"""

# 스냅샷 payload 안의 Decimal 을 잃지 않기 위한 마커.
# json 이 Decimal 을 float 로 바꾸게 두면 저장을 거친 값이 조용히 달라진다.
_DECIMAL_KEY = "__decimal__"
_DATETIME_KEY = "__datetime__"


def _encode(obj: object) -> object:
    if isinstance(obj, Decimal):
        return {_DECIMAL_KEY: str(obj)}
    if isinstance(obj, datetime):
        return {_DATETIME_KEY: ensure_utc(obj).isoformat()}
    raise TypeError(f"snapshot 에 직렬화할 수 없는 타입이다: {type(obj).__name__}")


def _decode(pairs: dict[str, object]) -> object:
    if set(pairs) == {_DECIMAL_KEY}:
        return Decimal(str(pairs[_DECIMAL_KEY]))
    if set(pairs) == {_DATETIME_KEY}:
        return datetime.fromisoformat(str(pairs[_DATETIME_KEY]))
    return pairs


class SqliteStateStore:
    """`StateStore` 구현. 스레드/프로세스 동시 쓰기는 지원하지 않는다."""

    def __init__(self, db_path: Path | str) -> None:
        self._path = Path(db_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._con = sqlite3.connect(str(self._path))
            # WAL: 쓰는 도중 크래시가 나도 마지막 커밋까지는 살아남는다.
            self._con.execute("PRAGMA journal_mode=WAL")
            self._con.execute("PRAGMA synchronous=NORMAL")
            self._con.executescript(_SCHEMA)  # 멱등 (IF NOT EXISTS)
            self._con.commit()
        except sqlite3.Error as exc:
            raise DataError(f"state db open failed: {self._path}") from exc

    def close(self) -> None:
        self._con.close()

    # ------------------------------------------------------------------
    # StateStore 포트
    # ------------------------------------------------------------------
    def save_snapshot(self, key: str, payload: dict[str, object]) -> None:
        try:
            text = json.dumps(payload, default=_encode, ensure_ascii=False)
        except TypeError as exc:
            raise DataError(f"snapshot serialization failed: key={key!r}") from exc
        now = datetime.now().astimezone().isoformat()
        with self._con:
            self._con.execute(
                "INSERT INTO snapshots (key, payload, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET payload=excluded.payload, "
                "updated_at=excluded.updated_at",
                (key, text, now),
            )

    def load_snapshot(self, key: str) -> dict[str, object] | None:
        row = self._con.execute("SELECT payload FROM snapshots WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        try:
            data = json.loads(row[0], object_hook=_decode)
        except (json.JSONDecodeError, ValueError) as exc:
            # 깨진 스냅샷을 None 으로 돌려주면 "저장한 적 없음"과 구별되지 않아
            # 엔진이 빈 상태로 조용히 시작한다. 시끄럽게 실패해야 한다.
            raise StateRecoveryError(f"snapshot corrupted: key={key!r}") from exc
        if not isinstance(data, dict):
            raise StateRecoveryError(f"snapshot is not a mapping: key={key!r}")
        return data

    def record_order(self, order: Order) -> None:
        now = ensure_utc(order.created_at).isoformat()
        recorded_at = _now_iso()
        with self._con:
            self._con.execute(
                "INSERT INTO orders (client_order_id, symbol, side, qty, type, limit_price, "
                "status, broker_order_id, filled_qty, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(client_order_id) DO UPDATE SET "
                "status=excluded.status, broker_order_id=excluded.broker_order_id, "
                "filled_qty=excluded.filled_qty, updated_at=excluded.updated_at",
                (
                    order.client_order_id,
                    order.symbol,
                    order.side.value,
                    str(order.qty),
                    order.type.value,
                    str(order.limit_price) if order.limit_price is not None else None,
                    order.status.value,
                    order.broker_order_id,
                    str(order.filled_qty),
                    now,
                    recorded_at,
                ),
            )
            self._con.execute(
                "INSERT INTO order_history (client_order_id, status, filled_qty, "
                "broker_order_id, recorded_at) VALUES (?, ?, ?, ?, ?)",
                (
                    order.client_order_id,
                    order.status.value,
                    str(order.filled_qty),
                    order.broker_order_id,
                    recorded_at,
                ),
            )

    def record_fill(self, fill: Fill) -> None:
        with self._con:
            self._con.execute(
                "INSERT INTO fills (client_order_id, symbol, side, qty, price, fee, ts) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    fill.client_order_id,
                    fill.symbol,
                    fill.side.value,
                    str(fill.qty),
                    str(fill.price),
                    str(fill.fee),
                    ensure_utc(fill.ts).isoformat(),
                ),
            )

    # ------------------------------------------------------------------
    # 복구용 조회 (포트 밖 — 재시작·reconciliation 에 필요)
    # ------------------------------------------------------------------
    def open_orders(self) -> list[Order]:
        """브로커에 살아있을 수 있는 주문 (NEW / PARTIALLY_FILLED / PENDING_NEW / UNKNOWN).

        재시작 시 이 목록을 브로커 미체결 조회와 대조한다 (reconciliation).
        """
        rows = self._con.execute(
            "SELECT client_order_id, symbol, side, qty, type, limit_price, status, "
            "broker_order_id, filled_qty, created_at FROM orders WHERE status IN (?, ?, ?, ?) "
            "ORDER BY created_at",
            (
                OrderStatus.PENDING_NEW.value,
                OrderStatus.NEW.value,
                OrderStatus.PARTIALLY_FILLED.value,
                OrderStatus.UNKNOWN.value,
            ),
        ).fetchall()
        return [_row_to_order(row) for row in rows]

    def unknown_orders(self) -> list[Order]:
        """UNKNOWN 상태 주문. 하나라도 있으면 그 심볼 신규 주문 금지다 (ARCHITECTURE §7)."""
        rows = self._con.execute(
            "SELECT client_order_id, symbol, side, qty, type, limit_price, status, "
            "broker_order_id, filled_qty, created_at FROM orders WHERE status = ? "
            "ORDER BY created_at",
            (OrderStatus.UNKNOWN.value,),
        ).fetchall()
        return [_row_to_order(row) for row in rows]

    def order_history(self, client_order_id: str) -> list[tuple[str, Decimal, str]]:
        """주문 하나의 (status, filled_qty, recorded_at) 이력. 추적용 (SPEC N5)."""
        rows = self._con.execute(
            "SELECT status, filled_qty, recorded_at FROM order_history "
            "WHERE client_order_id = ? ORDER BY seq",
            (client_order_id,),
        ).fetchall()
        return [(row[0], Decimal(row[1]), row[2]) for row in rows]

    def fills(self, symbol: str | None = None) -> list[Fill]:
        if symbol is None:
            rows = self._con.execute(
                "SELECT client_order_id, symbol, side, qty, price, fee, ts FROM fills ORDER BY seq"
            ).fetchall()
        else:
            rows = self._con.execute(
                "SELECT client_order_id, symbol, side, qty, price, fee, ts "
                "FROM fills WHERE symbol = ? ORDER BY seq",
                (symbol,),
            ).fetchall()
        return [
            Fill(
                client_order_id=row[0],
                symbol=row[1],
                side=Side(row[2]),
                qty=Decimal(row[3]),
                price=Decimal(row[4]),
                fee=Decimal(row[5]),
                ts=datetime.fromisoformat(row[6]),
            )
            for row in rows
        ]


def _row_to_order(row: tuple) -> Order:  # type: ignore[type-arg]  # sqlite row 는 동적이다
    return Order(
        client_order_id=row[0],
        symbol=row[1],
        side=Side(row[2]),
        qty=Decimal(row[3]),
        type=OrderType(row[4]),
        limit_price=Decimal(row[5]) if row[5] is not None else None,
        status=OrderStatus(row[6]),
        broker_order_id=row[7],
        filled_qty=Decimal(row[8]),
        created_at=datetime.fromisoformat(row[9]),
    )


def _now_iso() -> str:
    from datetime import UTC

    return datetime.now(UTC).isoformat()
