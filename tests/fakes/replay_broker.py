"""리플레이 브로커 — **라이브 엔진이 전략대로 매매하는지** 검증하는 거래소 역할.

`SimBroker` 를 대신한다. 백테스트 엔진과 그 시뮬 브로커는 프로젝트에서 없앴지만
(전략 검증은 자바가 한다), **라이브 엔진이 전략을 정확히 실행하는지**는 여전히
증명해야 한다. 그 증명에 필요한 최소한만 담는다.

## 체결 모델 — 다음 봉 시가 (D-008)

봉 t 에서 낸 주문은 봉 t+1 **시가**에 체결된다. 마감가에 체결시키면 그 봉을 보고
그 봉 가격에 사는 셈이라 미래를 보는 것이다(look-ahead). 실전도 같은 모델이다 —
마감 봉에서 신호가 나고 주문은 다음 봉에 나간다.

## 일부러 하지 않는 것

- 수수료·슬리피지: 여기서 검증하는 것은 **무엇을 언제 사고파는가**이지 손익이
  아니다. 비용을 넣으면 기대값을 손으로 적기 어려워지고, 테스트가 무엇을
  주장하는지 흐려진다.
- 부분체결·호가: 같은 이유.
- 매수여력 검사: 사이징·리스크 계층의 책임이다 (SPEC §5).
"""

from decimal import Decimal

from qus.core.models import Bar, Fill, Order, OrderStatus, Position


class ReplayBroker:
    """`BrokerPort` 중 라이브 엔진이 쓰는 것 + 거래소 역할(`on_bar`).

    엔진은 시뮬 브로커일 때만 `on_bar` 를 부른다 (`LiveEngine._on_bar`).
    실브로커에는 이 메서드가 없고 체결이 웹소켓으로 들어온다.
    """

    def __init__(self) -> None:
        self.submitted: list[Order] = []
        """제출된 주문 전부. **테스트가 검사하는 것이 주로 이것이다.**"""

        self.fills: list[Fill] = []
        self._pending: list[Order] = []
        self._positions: dict[str, Decimal] = {}

    # -- BrokerPort ----------------------------------------------------
    async def submit(self, order: Order) -> Order:
        order.status = OrderStatus.NEW
        order.broker_order_id = f"replay/{len(self.submitted)}"
        self.submitted.append(order)
        self._pending.append(order)
        return order

    async def cancel(self, client_order_id: str) -> None:
        self._pending = [o for o in self._pending if o.client_order_id != client_order_id]

    async def open_orders(self) -> list[Order]:
        return list(self._pending)

    async def positions(self) -> list[Position]:
        return []

    async def cash(self) -> dict[str, Decimal]:
        return {}

    def on_fill(self, handler: object) -> None:
        # 리플레이에서는 체결이 `on_bar` 반환값으로 나간다(엔진이 그렇게 읽는다).
        # 실브로커 경로의 콜백은 여기서 쓰지 않는다.
        pass

    # -- 거래소 역할 ---------------------------------------------------
    async def on_bar(self, bar: Bar) -> list[Fill]:
        """이 봉의 **시가**로 대기 주문을 체결시킨다.

        이 봉보다 **앞서 접수된** 주문만 체결한다 — 그것이 look-ahead 차단의
        전부다. 같은 봉에서 낸 주문이 그 봉에 체결되면 미래를 보는 것이다.
        """
        ready = [o for o in self._pending if o.created_at < bar.ts and o.symbol == bar.symbol]
        if not ready:
            return []
        self._pending = [o for o in self._pending if o not in ready]

        out: list[Fill] = []
        for order in ready:
            order.status = OrderStatus.FILLED
            order.filled_qty = order.qty
            fill = Fill(
                client_order_id=order.client_order_id,
                symbol=order.symbol,
                side=order.side,
                qty=order.qty,
                price=bar.open,
                ts=bar.ts,
            )
            out.append(fill)
            self.fills.append(fill)
        return out


def run_replay(strategy: object, history: list[Bar], **engine_kwargs: object) -> ReplayBroker:
    """전략을 봉 목록에 태워 돌리고, 나온 주문·체결을 담은 브로커를 돌려준다.

    `BacktestEngine(...).run(bars)` 자리를 대신하는 **동기** 진입점이다. 옮겨온
    테스트들이 async 로 바뀌지 않아도 되게 여기서 이벤트 루프를 연다.

    남는 질문이 하나 줄어든다: 예전에는 "백테스트 엔진이 이렇게 한다"를 확인했고
    그것이 라이브와 같은지는 **별도의 대칭성 테스트**가 맡았다. 이제는 실제로
    주문을 내는 엔진 하나만 보므로 그 간접 단계가 없다.
    """
    import asyncio

    from qus.adapters.indicators.numpy_set import NumpyIndicators
    from qus.engine.live import LiveEngine

    # 기본값은 "돈이 충분하고 비중은 10%". 이 둘이 관심사가 아닌 테스트가 매번
    # 적지 않아도 되게 한다 — 관심사인 테스트는 그대로 넘겨서 덮어쓴다.
    engine_kwargs.setdefault("initial_cash", Decimal("100000"))
    engine_kwargs.setdefault("target_weight_pct", Decimal("10"))
    broker = ReplayBroker()
    engine = LiveEngine(
        strategy,  # type: ignore[arg-type]
        broker,  # type: ignore[arg-type]
        NumpyIndicators(),
        **engine_kwargs,  # type: ignore[arg-type]
    )

    async def drive() -> None:
        for bar in history:
            await engine.bar_handler(bar)

    asyncio.run(drive())
    return broker
