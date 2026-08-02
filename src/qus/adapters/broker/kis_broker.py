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

주문은 `OVRS_EXCG_CD` 가 필수다 (KIS_NOTES §12). 매핑은 `config/exchanges.yaml` 에
있고 `qus.exchanges.load_exchange_resolver()` 가 `resolve_exchange` 콜백을 만든다
(Phase 4-1 ④-a 로 KIS_NOTES §11 의 열린 질문을 닫았다).

**기본값은 없다.** 주입하지 않으면 거래소를 해석하는 순간 `ConfigError` 다. 예전에는
기본값이 나스닥이라, NYSE 종목을 거래하면 거래소가 틀린 주문이 조용히 나갔다.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Protocol
from zoneinfo import ZoneInfo

import structlog

from qus.adapters.kis import codec
from qus.adapters.kis.codec import ExecutionEvent, ExecutionKind
from qus.adapters.kis.rest import KisRestClient
from qus.core.errors import BrokerError, ConfigError, OrderRejected, OrderStateUnknown
from qus.core.models import Fill, Order, OrderStatus, Position

log = structlog.get_logger(__name__)

# ExecutionEvent·ExecutionKind 는 codec 이 소유한다(§18-2 파싱이 KIS 스펙이라).
# 여기서 re-export 해 기존 import 경로(`kis_broker.ExecutionEvent`)를 유지한다.
__all__ = ["ExecutionEvent", "ExecutionKind", "KISBroker", "OrderStateStore"]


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


def _require_exchange_resolver(symbol: str) -> codec.UsExchange:
    """`resolve_exchange` 를 주지 않았을 때의 기본 동작 — **거부**한다 (Phase 4-1 ④-a).

    예전 기본값은 나스닥이었다. 페이퍼에서 나스닥 종목만 다루면 드러나지 않지만,
    NYSE 종목을 거래하는 순간 `OVRS_EXCG_CD` 가 틀린 주문이 나간다 (KIS_NOTES §12).
    배선부(`cli.py`)가 `qus.exchanges.load_exchange_resolver()` 로 주입해야 한다.
    """
    raise ConfigError(
        f"resolve_exchange 가 주입되지 않았다 (symbol={symbol!r}). "
        "qus.exchanges.load_exchange_resolver() 로 만들어 넘길 것 — "
        "거래소를 기본값으로 추측하지 않는다"
    )


#: reconcile 에서 체결내역에 안 나타난 UNKNOWN 을 미접수(REJECTED)로 확정하기까지의
#: 연속 미발견 횟수. 너무 작으면 지연 체결을 미접수로 오판한다.
_DEFAULT_UNKNOWN_MISS_LIMIT = 3

#: 로컬↔KIS 포지션 연속 불일치 경보 임계 (KIS_NOTES §4: N회 연속 불일치 시 경보).
_DEFAULT_DRIFT_LIMIT = 3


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
        # 기본값을 나스닥으로 두지 않는다 (Phase 4-1 ④-a). 그러면 NYSE 종목 주문이
        # 조용히 틀린 거래소로 나간다. 주지 않으면 해석 시점에 시끄럽게 실패한다.
        self._exchange = resolve_exchange or _require_exchange_resolver
        self._now = now or (lambda: datetime.now(UTC))
        self._unknown_miss_limit = unknown_miss_limit
        self._drift_limit = drift_limit

        self._orders: dict[str, Order] = {}
        self._fill_handlers: list[Callable[[Fill], Awaitable[None]]] = []
        self._unknown_misses: dict[str, int] = {}
        self._pos_mismatch_streak = 0
        #: 마지막으로 본 불일치 내용. 같은 내용이면 로그를 줄인다(아래 참고).
        self._last_mismatch: tuple[tuple[tuple[str, Decimal], ...], ...] | None = None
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

    # ------------------------------------------------------------------
    # 계좌 조회 (대시보드 계좌 탭) — BrokerPort 밖의 **읽기 전용** 표면
    # ------------------------------------------------------------------
    # `BrokerPort`(core)에 넣지 않는 이유: 엔진은 수량·평단(`positions`)과 현금
    # (`cash`)이면 충분하고, 수익률·예수금은 **사람이 보는 화면**에만 필요하다.
    # 포트를 넓히면 백테스트의 가짜 브로커까지 계좌 화면용 필드를 구현해야 한다.
    #
    # ★ 조회는 주문 상태 기계를 건드리지 않는다. 특히 UNKNOWN 차단을 풀지 않는다
    # (ARCHITECTURE §7) — 계좌를 새로고침했다고 막힌 심볼이 열리면 안 된다.
    async def balance_detail(self) -> list[codec.BalanceRow]:
        """보유 종목 + 평가손익·수익률 (§13). 화면용."""
        return await self._rest.balance_detail()

    async def cash_detail(self) -> list[codec.CurrencyCash]:
        """통화별 예수금·사용가능·출금가능·환율 (§17-A). 화면용."""
        return await self._rest.cash_detail()

    async def orderable(self, *, symbol: str, price: Decimal) -> codec.OrderableCash:
        """지금 얼마까지 살 수 있나 (§17-B). **예수금과 다른 숫자다.**

        거래소는 주문과 **같은 매핑**으로 해석한다 — 여기만 기본값을 쓰면 그 값이
        맞는지 아무도 확인하지 않게 된다 (Phase 4-1 ④-a).
        """
        return await self._rest.orderable(
            symbol=symbol,
            price=price,
            exchange_code=codec.order_exchange_code(self._exchange(symbol)),
        )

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
    async def reconcile_orders(self, *, lookback_days: int = 0) -> None:
        """살아 있는 주문을 체결내역(§14)과 대조한다. **체결통보의 보정망.**

        두 가지를 한 번의 조회로 처리한다:

        1. **UNKNOWN 해소** — 같은 심볼·방향·수량의 체결 기록이 있으면 접수된 것으로
           보고 입양한다. 연속 `unknown_miss_limit` 회 못 찾으면 미접수(REJECTED)로
           확정한다 — 그래야 심볼이 영원히 막히지 않는다.
        2. **놓친 체결 복구** — `NEW`/`PARTIALLY_FILLED` 주문의 체결내역이 우리가
           회계한 양보다 많으면 **차이만큼 `Fill` 을 만들어 흘린다.**

        ## 왜 2번이 필요한가 (실측 2026-08-01)

        체결 확인의 1차 경로는 웹소켓 체결통보다. 그런데 세션이 없을 때 낸 수동
        주문, 웹소켓이 끊긴 사이 체결된 전략 주문은 통보를 받을 소켓이 없다.
        예전에는 이 함수가 이름 그대로 UNKNOWN 만 봐서, 그런 주문이 영원히 `NEW`
        로 남고 포지션이 계좌와 어긋났다. 엔진은 안 산 줄 알고 **또 산다.**

        ## 두 번 세지 않는다 (가장 위험한 지점)

        기준은 `order.filled_qty` — **우리가 이미 회계한 양**이다. 통보로 반영했든
        reconcile 로 반영했든 같은 칸에 쌓이므로, 차이가 0 이면 아무 일도 하지
        않는다. 여러 번 돌려도 안전하다.
        """
        async with self._lock:
            unknowns = [o for o in self._orders.values() if o.status is OrderStatus.UNKNOWN]
            open_orders = [
                o
                for o in self._orders.values()
                if o.status in (OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED)
            ]
        if not unknowns and not open_orders:
            return

        # ★ 조회 구간 (실측 2026-08-02).
        #
        # 기본은 **오늘만**이다. 이 함수는 30초마다 돌고, 구간을 넓히면 페이지가
        # 늘어난다(모의는 한 번에 15건). KIS 모의 유량이 초당 ~1건이라, 매번
        # 여러 페이지를 받으면 주문이 나가야 할 때 밀린다.
        #
        # `lookback_days` 는 **세션 시작 때 한 번**만 쓴다. 세션이 꺼져 있던 사이의
        # 체결은 오늘 것이 아니어서(07-28 체결이 08-02 까지 미체결로 남았다) 시작할
        # 때 한 번 넓게 훑어야 밀린 것이 정리된다. 그 뒤로는 오늘만 봐도 충분하다 —
        # 세션이 살아 있는 동안의 체결은 전부 오늘 것이다.
        today = self._now().astimezone(_KST).date()
        start = today - timedelta(days=max(0, lookback_days))
        execs = await self._rest.executions(start=start, end=today)

        recovered: list[Fill] = []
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

            for order in open_orders:
                fill = self._recover_fill(order, execs)
                if fill is not None:
                    recovered.append(fill)
                    self._state.record_fill(fill)
                    self._state.record_order(order)

        # 핸들러는 **락 밖에서** 부른다. 엔진이 그 안에서 다시 브로커를 부를 수 있다.
        for fill in recovered:
            for handler in self._fill_handlers:
                await handler(fill)

    #: 예전 이름. 세션 배선(`engine/paper.py`)과 테스트가 쓰던 것이라 남겨 둔다.
    reconcile_unknowns = reconcile_orders

    def _recover_fill(self, order: Order, execs: list[codec.ExecutionRecord]) -> Fill | None:
        """체결내역이 우리가 아는 것보다 앞서 있으면 그 **차이만큼** 체결을 만든다."""
        match = self._find_by_broker_id(order, execs)
        if match is None or match.avg_fill_price is None:
            # 체결가가 없으면 아직 체결 전이다. 0 으로 넣으면 손익이 망가진다.
            return None
        delta = match.filled_qty - order.filled_qty
        if delta <= 0:
            return None

        order.filled_qty = match.filled_qty
        order.status = (
            OrderStatus.FILLED if order.filled_qty >= order.qty else OrderStatus.PARTIALLY_FILLED
        )
        log.warning(
            "recovered fill missed by execution report",
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            qty=str(delta),
            price=str(match.avg_fill_price),
        )
        # 수수료는 체결내역에도 없다. 통보 경로와 같은 규약으로 0 (KIS_NOTES §5·§6).
        return Fill(
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side,
            qty=delta,
            price=match.avg_fill_price,
            ts=self._now(),
        )

    def _find_by_broker_id(
        self, order: Order, execs: list[codec.ExecutionRecord]
    ) -> codec.ExecutionRecord | None:
        if not order.broker_order_id:
            return None
        for e in execs:
            if _same_broker_order(e.broker_order_id, order.broker_order_id):
                return e
        return None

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

    async def reconcile_positions(
        self, local: list[Position], *, symbols: set[str] | None = None
    ) -> bool:
        """로컬 포지션을 KIS 잔고와 대조한다. 일치하면 True.

        미국 결제 주기와 KIS 정산 시점 차이로 일시적 불일치는 정상이므로,
        **즉시 오류가 아니라 연속 `drift_limit` 회 불일치 시 경보**한다 (KIS_NOTES §4).

        `symbols` 를 주면 **그 심볼만** 대조한다. 엔진이 거래하지 않는 계좌의 기존
        보유(예: 다른 종목)까지 비교하면 영원히 불일치로 경보가 울린다(실측 2026-07-24,
        GOOGL). 엔진의 관심은 자기가 거래·보유하는 심볼뿐이다.
        """
        remote = await self._rest.positions()
        local_map, remote_map = _qty_map(local), _qty_map(remote)
        if symbols is not None:
            local_map = {s: q for s, q in local_map.items() if s in symbols}
            remote_map = {s: q for s, q in remote_map.items() if s in symbols}
        if local_map == remote_map:
            self._pos_mismatch_streak = 0
            self._last_mismatch = None
            return True

        self._pos_mismatch_streak += 1
        # ★ 같은 불일치를 30초마다 영원히 떠들지 않는다 (실측 2026-07-31).
        #
        # 엔진이 모르는 1주가 계좌에 있었더니 20분 만에 `position drift alert` 가
        # 42줄 쌓였다. 불일치는 **저절로 해소되지 않는 종류**가 있다(사람이 낸 수동
        # 주문, 세션 밖에서 난 체결). 그때 이 로그가 콘솔을 덮으면 진짜 사건 —
        # 첫 체결, 재연결 실패 — 이 묻힌다. 파일 로그도 없으니 더 그렇다.
        #
        # 규칙: **내용이 바뀌면 즉시, 같은 내용이면 점점 조용히.** 입을 닫지는
        # 않는다 — 불일치가 남아 있다는 사실 자체는 계속 알려야 한다.
        current = (tuple(sorted(local_map.items())), tuple(sorted(remote_map.items())))
        changed = current != self._last_mismatch
        self._last_mismatch = current
        if changed:
            self._pos_mismatch_streak = 1  # 새 사건이므로 처음부터 센다
        if changed or _is_alert_milestone(self._pos_mismatch_streak):
            log.warning(
                "position mismatch",
                streak=self._pos_mismatch_streak,
                local=local_map,
                remote=remote_map,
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


def _is_alert_milestone(streak: int) -> bool:
    """같은 불일치를 몇 번째마다 다시 알릴 것인가 — 1, 10, 100, 1000…

    30초 주기로 보면 첫 경보 → 5분 뒤 → 50분 뒤 → 8시간 뒤다. 처음은 즉시 알고,
    오래 남은 불일치는 존재만 확인시켜 준다.
    """
    if streak < 1:
        return False
    milestone = 1
    while milestone < streak:
        milestone *= 10
    return milestone == streak


def _same_broker_order(left: str, right: str) -> bool:
    """같은 주문인가. **앞의 0 을 떼고 비교한다** (실측 2026-08-01).

    KIS 는 같은 주문을 경로마다 다른 형식으로 준다:

    | 출처 | 값 |
    |---|---|
    | 주문 응답 `ODNO` | `00950/0000050931` |
    | 체결내역 `odno`  | `00950/50931` |

    문자열로 비교하면 같은 주문을 못 찾고 체결을 통째로 버린다.
    """
    if not left or not right:
        return False

    def norm(value: str) -> tuple[str, str]:
        org, odno = codec.split_broker_order_id(value)
        return org.lstrip("0"), odno.lstrip("0")

    return norm(left) == norm(right)


def _qty_map(positions: list[Position]) -> dict[str, Decimal]:
    """수량만 비교한다. 평단은 KIS 와 로컬 계산이 달라질 수 있어 대조 기준이 아니다."""
    return {p.symbol: p.qty for p in positions}
