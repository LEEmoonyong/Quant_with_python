"""KisRestClient 주문 전송 테스트 (Phase 4 진행순서 6).

**실제 주문은 나가지 않는다** — httpx `MockTransport` 로 응답을 스크립트한다.

핸드오프 §2 의 요구를 못박는다: **UNKNOWN(타임아웃) 경로를 정상 경로보다 먼저**
검증한다. 가장 비싼 사고는 "주문이 나갔는지 모르는데 다시 보내 중복 체결"이다.

세 갈래만 존재한다 (KIS_NOTES §6):
- 200 + `rt_cd=="0"`  → 접수(NEW). broker_order_id 채움
- 200 + `rt_cd!="0"`  → **명시적 거부**(OrderRejected). 주문이 나가지 않은 것이 확실
- 그 외(타임아웃·비200·전송오류) → **OrderStateUnknown**. 실패로 단정하지 않는다.
  재시도하지 않으므로 중복 주문이 나가지 않는다.
"""

from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from qus.adapters.kis import codec
from qus.adapters.kis.rest import KisRestClient
from qus.core.errors import OrderRejected, OrderStateUnknown, RateLimitError
from qus.core.models import Order, OrderStatus, OrderType, Side

BASE = "https://openapivts.koreainvestment.com:29443"
CANO = "81000000"
PRDT = "01"
NOW = datetime(2026, 7, 24, 12, 0, tzinfo=UTC)


class FakeToken:
    async def authorization(self) -> str:
        return "Bearer TESTTOKEN"


class SpyLimiter:
    def __init__(self) -> None:
        self.acquired = 0

    async def acquire(self, tokens: float = 1.0) -> float:
        self.acquired += 1
        return 0.0


class Handler:
    """요청을 기록한다. `raises` 가 있으면 그 예외를 던져 전송 실패를 흉내 낸다."""

    def __init__(self, *responses: httpx.Response, raises: Exception | None = None) -> None:
        self._responses = list(responses)
        self._raises = raises
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self._raises is not None:
            raise self._raises
        return self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]


def make_client(handler: Handler, *, limiter: SpyLimiter | None = None) -> KisRestClient:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return KisRestClient(
        base_url=BASE,
        app_key="APPKEY",
        app_secret="APPSECRET",
        env="paper",
        cano=CANO,
        acnt_prdt_cd=PRDT,
        token=FakeToken(),
        rate_limiter=limiter or SpyLimiter(),
        client=client,
        now=lambda: NOW,
    )


def make_order(*, side: Side = Side.BUY, boid: str | None = None) -> Order:
    o = Order(
        client_order_id="cid-1",
        symbol="AAPL",
        side=side,
        qty=Decimal("10"),
        type=OrderType.LIMIT,
        created_at=NOW,
        limit_price=Decimal("150.00"),
    )
    if boid is not None:
        o.broker_order_id = boid
    return o


def ack_response(odno: str = "0000004336") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "rt_cd": "0",
            "msg_cd": "APBK0013",
            "msg1": "주문 접수 완료 되었습니다.",
            "output": {"KRX_FWDG_ORD_ORGNO": "01790", "ODNO": odno, "ORD_TMD": "160524"},
        },
    )


# ======================================================================
# UNKNOWN 경로 — 정상 경로보다 먼저 (핸드오프 §2)
# ======================================================================
async def test_submit_timeout_raises_unknown() -> None:
    handler = Handler(raises=httpx.ReadTimeout("timed out"))
    client = make_client(handler)

    with pytest.raises(OrderStateUnknown):
        await client.submit(make_order(), exchange=codec.UsExchange.NASDAQ)


async def test_submit_timeout_does_not_retry_no_duplicate() -> None:
    """★ 핵심 증명 ★ 타임아웃이 나도 주문을 다시 보내지 않는다.

    인위적으로 타임아웃을 일으키고, POST 가 **정확히 한 번만** 나갔는지 센다.
    재시도가 있으면 중복 주문이 되고, 그게 이 시스템에서 가장 비싼 사고다.
    """
    handler = Handler(raises=httpx.ReadTimeout("timed out"))
    client = make_client(handler)

    with pytest.raises(OrderStateUnknown):
        await client.submit(make_order(), exchange=codec.UsExchange.NASDAQ)

    assert len(handler.requests) == 1  # 딱 한 번. 재전송 없음 → 중복 없음


async def test_submit_connect_error_raises_unknown() -> None:
    # 연결 오류도 "안 나갔다"고 단정하지 않는다 — 보수적으로 UNKNOWN.
    handler = Handler(raises=httpx.ConnectError("refused"))
    with pytest.raises(OrderStateUnknown):
        await make_client(handler).submit(make_order(), exchange=codec.UsExchange.NASDAQ)


async def test_submit_non_200_raises_unknown() -> None:
    # 500 은 접수 여부 불명 — 실패로 단정하지 않는다.
    handler = Handler(httpx.Response(500, text="server error"))
    with pytest.raises(OrderStateUnknown):
        await make_client(handler).submit(make_order(), exchange=codec.UsExchange.NASDAQ)


async def test_submit_unknown_message_hides_secret() -> None:
    handler = Handler(raises=httpx.ReadTimeout("boom"))
    client = make_client(handler)
    with pytest.raises(OrderStateUnknown) as exc:
        await client.submit(make_order(), exchange=codec.UsExchange.NASDAQ)
    assert "APPSECRET" not in str(exc.value)


# ======================================================================
# 명시적 거부 — 주문이 나가지 않은 것이 확실
# ======================================================================
async def test_submit_rejected_raises_order_rejected() -> None:
    resp = httpx.Response(200, json={"rt_cd": "1", "msg_cd": "APBK1234", "msg1": "잔고 부족"})
    with pytest.raises(OrderRejected) as exc:
        await make_client(Handler(resp)).submit(make_order(), exchange=codec.UsExchange.NASDAQ)
    assert "APBK1234" in str(exc.value)


async def test_submit_rate_limited_is_not_unknown() -> None:
    """유량 초과는 게이트에서 막힌 것 = 주문 안 나감. UNKNOWN 이 아니라 RateLimitError.

    UNKNOWN 으로 두면 심볼이 불필요하게 막힌다. 유량 초과는 재시도 가능(안 나갔으니).
    """
    resp = httpx.Response(500, json={"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당 초과"})
    handler = Handler(resp)
    with pytest.raises(RateLimitError):
        await make_client(handler).submit(make_order(), exchange=codec.UsExchange.NASDAQ)
    assert len(handler.requests) == 1  # 재시도 없음


# ======================================================================
# 정상 경로
# ======================================================================
async def test_submit_success_fills_broker_order_id() -> None:
    handler = Handler(ack_response())
    client = make_client(handler)

    result = await client.submit(make_order(), exchange=codec.UsExchange.NASDAQ)

    assert result.broker_order_id == "01790/0000004336"
    assert result.status is OrderStatus.NEW


async def test_submit_buy_request_body_and_tr_id() -> None:
    handler = Handler(ack_response())
    await make_client(handler).submit(make_order(side=Side.BUY), exchange=codec.UsExchange.NASDAQ)

    req = handler.requests[0]
    assert req.url.path == codec.PATH_ORDER
    assert req.method == "POST"
    assert req.headers["tr_id"] == "VTTT1002U"  # 모의 매수
    body = req.read().decode()
    assert '"CANO"' in body and '"PDNO"' in body
    assert '"ORD_DVSN": "00"' in body or '"ORD_DVSN":"00"' in body


async def test_submit_sell_uses_sell_tr_id() -> None:
    handler = Handler(ack_response())
    await make_client(handler).submit(make_order(side=Side.SELL), exchange=codec.UsExchange.NASDAQ)
    assert handler.requests[0].headers["tr_id"] == "VTTT1001U"  # 모의 매도


async def test_submit_acquires_rate_limiter() -> None:
    limiter = SpyLimiter()
    handler = Handler(ack_response())
    await make_client(handler, limiter=limiter).submit(
        make_order(), exchange=codec.UsExchange.NASDAQ
    )
    assert limiter.acquired == 1


# ======================================================================
# 취소
# ======================================================================
async def test_cancel_success() -> None:
    handler = Handler(ack_response(odno="0000004338"))
    order = make_order(boid="01790/0000004336")

    await make_client(handler).cancel(order, exchange=codec.UsExchange.NASDAQ)

    req = handler.requests[0]
    assert req.url.path == codec.PATH_CANCEL
    assert req.headers["tr_id"] == "VTTT1004U"  # 모의 정정취소
    body = req.read().decode()
    assert "0000004336" in body  # ORGN_ODNO = 원주문 odno
    assert "RVSE_CNCL_DVSN_CD" in body


async def test_cancel_timeout_raises_unknown_no_retry() -> None:
    handler = Handler(raises=httpx.ReadTimeout("t"))
    order = make_order(boid="01790/0000004336")
    with pytest.raises(OrderStateUnknown):
        await make_client(handler).cancel(order, exchange=codec.UsExchange.NASDAQ)
    assert len(handler.requests) == 1


async def test_cancel_without_broker_order_id_never_sends() -> None:
    from qus.core.errors import ValidationError

    handler = Handler(ack_response())
    order = make_order(boid=None)
    with pytest.raises(ValidationError):
        await make_client(handler).cancel(order, exchange=codec.UsExchange.NASDAQ)
    # 인코딩 단계에서 막혀 요청 자체가 나가지 않는다.
    assert len(handler.requests) == 0
