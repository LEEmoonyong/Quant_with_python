"""KISBroker — `BrokerPort` 구현 + UNKNOWN 상태 관리 + reconciliation (Phase 4 진행순서 7).

**UNKNOWN 을 정상 경로보다 먼저 다룬다** (ARCHITECTURE §7). 타임아웃으로 접수 여부를
모르는 주문을 `UNKNOWN` 으로 두고, **그 심볼의 신규 주문을 막는다.** 이걸 생략하면
타임아웃 뒤 재주문이 곧 중복 체결이다 — 이 시스템에서 가장 비싼 사고.

상태 전이 (ARCHITECTURE §7):
```
PENDING_NEW ──접수──▶ NEW ──▶ PARTIALLY_FILLED ──▶ FILLED
     │                 └──▶ CANCELED / REJECTED
     └──타임아웃──▶ UNKNOWN ──reconcile 발견──▶ NEW/FILLED
                          └──reconcile 미발견(N회)──▶ REJECTED
```

## 체결은 폴링하지 않는다

체결·접수·거부·취소는 **웹소켓 체결통보**(task 8, §18-2)가 `apply_execution` 으로
밀어 넣는다. REST 폴링은 유량만 쓰고 정합성을 깬다 (KIS_NOTES §2). `reconcile_*` 는
그 통보를 놓쳤을 때의 **보정망**이지 1차 경로가 아니다.

## 심볼→거래소

주문은 `OVRS_EXCG_CD` 가 필수인데 매핑 출처가 미정이다 (KIS_NOTES §11 열린 질문).
`resolve_exchange` 콜백으로 주입받고, 기본값은 나스닥이다(모의는 `NASD`=미국전체).
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol
from zoneinfo import ZoneInfo

import structlog

from qus.adapters.kis import codec
from qus.adapters.kis.rest import KisRestClient
from qus.core.errors import BrokerError, OrderRejected, OrderStateUnknown
from qus.core.models import Fill, Order, OrderStatus, Position, Side

log = structlog.get_logger(__name__)


class OrderStateStore(Protocol):
    """broker 가 실제로 쓰는 상태저장소 표면.

    `StateStore` 포트(`core/ports.py`)는 스냅샷·기록만 정의하고 `open_orders` 는
    **복구용이라 포트 밖**에 둔다(`sqlite_state.py` 주석). broker 는 복구가 필요하므로
    그 메서드까지 포함한 더 넓은 형태를 여기서 선언한다. `SqliteStateStore` 가 만족한다.
    """

    def record_order(self, order: Order) -> None: ...
    def record_fill(self, fill: Fill) -> None: ...
    def open_orders(self) -> list[Order]: ...


_KST = ZoneInfo("Asia/Seoul")

#: reconcile 에서 체결내역에 안 나타난 UNKNOWN 을 미접수(REJECTED)로 확정하기까지의
#: 연속 미발견 횟수. 너무 작으면 지연 체결을 미접수로 오판한다.
_DEFAULT_UNKNOWN_MISS_LIMIT = 3

#: 로컬↔KIS 포지션 연속 불일치 경보 임계 (KIS_NOTES §4: N회 연속 불일치 시 경보).
_DEFAULT_DRIFT_LIMIT = 3


class ExecutionKind(StrEnum):
    """체결통보의 정규화된 종류. KIS 필드(`CNTG_YN`/`RFUS_YN`/`RCTF_CLS`) 해석은
    codec(task 8)이 하고, broker 는 이 정규화된 값만 받는다."""

    ACCEPTED = "ACCEPTED"  # 주문 접수 확인
    FILLED = "FILLED"  # (부분)체결
    REJECTED = "REJECTED"
    CANCELED = "CANCELED"


@dataclass(frozen=True, slots=True)
class ExecutionEvent:
    """체결통보 한 건의 정규화 형태. KIS 문자열이 없는 broker 입력 계약이다.

    task 8 의 웹소켓 codec 이 `H0GSCNI9` 페이로드(§18-2)를 이걸로 변환해 넣는다.
    `reconcile_unknowns` 도 체결내역을 같은 의미로 다룬다.
    """

    broker_order_id: str  # "{BRNC_NO}/{ODER_NO}" — 우리 규약
    symbol: str
    side: Side
    kind: ExecutionKind
    qty: Decimal  # 체결이면 이번 체결수량, 접수면 주문수량
    price: Decimal | None  # 체결가(체결일 때만)
    ts: datetime


class KISBroker:
    """`BrokerPort` 구현. 조회·주문은 `KisRestClient` 에 위임하고, 주문 상태 기계와
    UNKNOWN 관리·reconciliation 을 여기서 담당한다."""

    def __init__(
        self,
        *,
        rest: KisRestClient,
        state: OrderStateStore,
        resolve_exchange: Callable[[str], codec.UsExchange] | None = None,
        now: Callable[[], datetime] | None = None,
        unknown_miss_limit: int = _DEFAULT_UNKNOWN_MISS_LIMIT,
        drift_limit: int = _DEFAULT_DRIFT_LIMIT,
    ) -> None:
        self._rest = rest
        self._state = state
        self._exchange = resolve_exchange or (lambda _symbol: codec.UsExchange.NASDAQ)
        self._now = now or (lambda: datetime.now(UTC))
        self._unknown_miss_limit = unknown_miss_limit
        self._drift_limit = drift_limit

        self._orders: dict[str, Order] = {}
        self._fill_handlers: list[Callable[[Fill], Awaitable[None]]] = []
        self._unknown_misses: dict[str, int] = {}
        self._pos_mismatch_streak = 0
        self._lock = asyncio.Lock()  # 상태 전이 직렬화

    # ------------------------------------------------------------------
    # 복구 (재시작 시)
    # ------------------------------------------------------------------
    def recover(self) -> None:
        """재시작 시 살아있던 주문(미체결·UNKNOWN)을 상태저장소에서 복원한다 (SPEC N4).

        UNKNOWN 이 복원되면 그 심볼은 여전히 막혀 있고, 다음 reconcile 에서 해소된다.
        """
        for order in self._state.open_orders():  # NEW/PARTIALLY/PENDING/UNKNOWN 포함
            self._orders[order.client_order_id] = order
        log.info("kis_broker recovered", orders=len(self._orders))

    # ------------------------------------------------------------------
    # BrokerPort
    # ------------------------------------------------------------------
    async def submit(self, order: Order) -> Order:
        async with self._lock:
            # 멱등키: 같은 주문이 다시 오면 그대로 돌려준다 (SPEC N2).
            existing = self._orders.get(order.client_order_id)
            if existing is not None:
                log.info("duplicate submit ignored", client_order_id=order.client_order_id)
                return existing

            # ★ UNKNOWN 우선 ★ 접수 여부 모르는 주문이 있는 심볼엔 신규 주문 금지.
            if self._symbol_blocked(order.symbol):
                raise BrokerError(
                    f"{order.symbol} 에 UNKNOWN 주문이 있어 신규 주문을 막는다 "
                    "(reconcile 로 해소될 때까지). 중복 주문 방지 (ARCHITECTURE §7)"
                )

            order.status = OrderStatus.PENDING_NEW
            self._orders[order.client_order_id] = order
            self._state.record_order(order)

            try:
                accepted = await self._rest.submit(order, exchange=self._exchange(order.symbol))
            except OrderStateUnknown:
                # 접수 여부 불명 → UNKNOWN. 심볼이 막힌다. 재전송하지 않는다.
                order.status = OrderStatus.UNKNOWN
                self._state.record_order(order)
                log.warning(
                    "order state unknown; symbol blocked until reconcile",
                    client_order_id=order.client_order_id,
                    symbol=order.symbol,
                )
                raise
            except OrderRejected:
                # 명시적 거부 = 안 나갔다(확실). 심볼은 막지 않는다.
                order.status = OrderStatus.REJECTED
                self._state.record_order(order)
                raise

            self._orders[accepted.client_order_id] = accepted
            self._state.record_order(accepted)
            return accepted

    async def cancel(self, client_order_id: str) -> None:
        order = self._orders.get(client_order_id)
        if order is None:
            raise BrokerError(f"취소 대상 주문을 찾을 수 없다: {client_order_id}")
        # 취소 확정은 체결통보(RCTF_CLS=2)로 온다. 여기서 상태를 바꾸지 않는다.
        await self._rest.cancel(order, exchange=self._exchange(order.symbol))
        log.info("cancel submitted", client_order_id=client_order_id)

    async def get_order(self, client_order_id: str) -> Order:
        order = self._orders.get(client_order_id)
        if order is None:
            raise BrokerError(f"주문을 찾을 수 없다: {client_order_id}")
        return order

    async def open_orders(self) -> list[Order]:
        return [o for o in self._orders.values() if o.status.is_open()]

    async def positions(self) -> list[Position]:
        return await self._rest.positions()

    async def cash(self) -> dict[str, Decimal]:
        return await self._rest.cash()

    def on_fill(self, handler: Callable[[Fill], Awaitable[None]]) -> None:
        self._fill_handlers.append(handler)

    # ------------------------------------------------------------------
    # 체결통보 수신 (웹소켓 → task 8 이 호출)
    # ------------------------------------------------------------------
    async def apply_execution(self, event: ExecutionEvent) -> None:
        """체결통보 한 건을 반영한다. **1차 체결 경로이자 UNKNOWN 해소 경로.**

        broker_order_id 로 못 찾으면, 같은 심볼·방향의 UNKNOWN 주문을 이 통보로
        입양한다(접수됐다는 사실을 이제 알게 된 것). 그렇게 UNKNOWN 이 풀린다.
        """
        async with self._lock:
            order = self._match(event)
            if order is None:
                log.warning("execution for untracked order", broker_order_id=event.broker_order_id)
                return
            # UNKNOWN/미접수였다면 이제 broker_order_id 를 안다 → 입양.
            if not order.broker_order_id or order.status is OrderStatus.UNKNOWN:
                order.broker_order_id = event.broker_order_id
                self._unknown_misses.pop(order.client_order_id, None)

            if event.kind is ExecutionKind.ACCEPTED:
                if order.status in (OrderStatus.PENDING_NEW, OrderStatus.UNKNOWN):
                    order.status = OrderStatus.NEW
            elif event.kind is ExecutionKind.FILLED:
                await self._apply_fill(order, event)
            elif event.kind is ExecutionKind.REJECTED:
                order.status = OrderStatus.REJECTED
            elif event.kind is ExecutionKind.CANCELED:
                order.status = OrderStatus.CANCELED

            self._state.record_order(order)

    async def _apply_fill(self, order: Order, event: ExecutionEvent) -> None:
        if event.price is None:
            log.warning("fill event without price; ignored", broker_order_id=event.broker_order_id)
            return
        order.filled_qty += event.qty
        order.status = (
            OrderStatus.FILLED if order.filled_qty >= order.qty else OrderStatus.PARTIALLY_FILLED
        )
        # 수수료는 체결통보에 없다. 0 으로 두고 정산은 나중에 (KIS_NOTES §5·§6).
        fill = Fill(
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side,
            qty=event.qty,
            price=event.price,
            ts=event.ts,
        )
        self._state.record_fill(fill)
        for handler in self._fill_handlers:
            await handler(fill)

    # ------------------------------------------------------------------
    # reconciliation (보정망)
    # ------------------------------------------------------------------
    async def reconcile_unknowns(self) -> None:
        """UNKNOWN 주문을 체결내역(§14)과 대조해 해소한다.

        체결통보를 놓쳤을 때의 보정망. 같은 심볼·방향·수량의 체결 기록이 있으면
        접수된 것으로 보고 입양·전이한다. 연속 `unknown_miss_limit` 회 못 찾으면
        **미접수(REJECTED)로 확정**한다 — 그래야 심볼이 영원히 막히지 않는다.
        """
        async with self._lock:
            unknowns = [o for o in self._orders.values() if o.status is OrderStatus.UNKNOWN]
        if not unknowns:
            return

        today = self._now().astimezone(_KST).date()
        execs = await self._rest.executions(start=today, end=today)

        async with self._lock:
            used: set[str] = set()
            for order in unknowns:
                match = self._find_exec(order, execs, used)
                if match is not None:
                    used.add(match.broker_order_id)
                    self._adopt_from_exec(order, match)
                else:
                    self._count_miss(order)
                self._state.record_order(order)

    def _find_exec(
        self, order: Order, execs: list[codec.ExecutionRecord], used: set[str]
    ) -> codec.ExecutionRecord | None:
        for e in execs:
            if (
                e.broker_order_id not in used
                and e.symbol == order.symbol
                and e.side == order.side
                and e.order_qty == order.qty
            ):
                return e
        return None

    def _adopt_from_exec(self, order: Order, exec_rec: codec.ExecutionRecord) -> None:
        order.broker_order_id = exec_rec.broker_order_id
        order.filled_qty = exec_rec.filled_qty
        if exec_rec.filled_qty >= order.qty:
            order.status = OrderStatus.FILLED
        elif exec_rec.filled_qty > 0:
            order.status = OrderStatus.PARTIALLY_FILLED
        else:
            order.status = OrderStatus.NEW
        self._unknown_misses.pop(order.client_order_id, None)
        log.info(
            "unknown resolved via reconcile",
            client_order_id=order.client_order_id,
            status=order.status,
        )

    def _count_miss(self, order: Order) -> None:
        misses = self._unknown_misses.get(order.client_order_id, 0) + 1
        self._unknown_misses[order.client_order_id] = misses
        if misses >= self._unknown_miss_limit:
            order.status = OrderStatus.REJECTED
            self._unknown_misses.pop(order.client_order_id, None)
            log.warning(
                "unknown resolved as rejected (no execution found)",
                client_order_id=order.client_order_id,
                misses=misses,
            )

    async def reconcile_positions(self, local: list[Position]) -> bool:
        """로컬 포지션을 KIS 잔고와 대조한다. 일치하면 True.

        미국 결제 주기와 KIS 정산 시점 차이로 일시적 불일치는 정상이므로,
        **즉시 오류가 아니라 연속 `drift_limit` 회 불일치 시 경보**한다 (KIS_NOTES §4).
        """
        remote = await self._rest.positions()
        if _qty_map(local) == _qty_map(remote):
            self._pos_mismatch_streak = 0
            return True
        self._pos_mismatch_streak += 1
        log.warning(
            "position mismatch",
            streak=self._pos_mismatch_streak,
            local=_qty_map(local),
            remote=_qty_map(remote),
        )
        if self._pos_mismatch_streak >= self._drift_limit:
            log.error("position drift alert", streak=self._pos_mismatch_streak)
        return False

    # ------------------------------------------------------------------
    # 내부
    # ------------------------------------------------------------------
    def _symbol_blocked(self, symbol: str) -> bool:
        return any(
            o.symbol == symbol and o.status is OrderStatus.UNKNOWN for o in self._orders.values()
        )

    def _match(self, event: ExecutionEvent) -> Order | None:
        # 1) broker_order_id 정확 일치
        for o in self._orders.values():
            if o.broker_order_id and o.broker_order_id == event.broker_order_id:
                return o
        # 2) 같은 심볼·방향의 UNKNOWN 입양 (접수 여부를 몰랐던 주문)
        for o in self._orders.values():
            if (
                o.status is OrderStatus.UNKNOWN
                and o.symbol == event.symbol
                and o.side == event.side
            ):
                return o
        return None


def _qty_map(positions: list[Position]) -> dict[str, Decimal]:
    """수량만 비교한다. 평단은 KIS 와 로컬 계산이 달라질 수 있어 대조 기준이 아니다."""
    return {p.symbol: p.qty for p in positions}
