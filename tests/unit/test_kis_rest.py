"""KisRestClient 조회 테스트 (Phase 4 진행순서 5).

**네트워크 없음.** httpx `MockTransport` 로 응답을 스크립트하고, 토큰·유량은
가짜를 주입한다. 검증하는 것:
- 헤더 조립(authorization·appkey·tr_id·custtype)과 쿼리 파라미터
- 연속조회(tr_cont F/M→N, ctx_area 왕복)
- 모든 요청이 토큰 버킷을 통과(페이지마다 acquire)
- codec 디코더로 도메인 객체(Position/ExecutionRecord/cash)
"""

from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import pytest

from qus.adapters.kis import codec
from qus.adapters.kis.rest import KisRestClient
from qus.core.errors import BrokerError, RateLimitError
from qus.core.models import Position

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
    """MockTransport 핸들러 — 요청을 기록하고 큐에서 응답을 꺼내준다."""

    def __init__(self, *responses: httpx.Response) -> None:
        self._responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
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


def balance_page(rows: list[dict], *, fk: str = "", nk: str = "") -> dict:
    return {
        "rt_cd": "0",
        "msg_cd": "KIOK0510",
        "msg1": "완료",
        "ctx_area_fk200": fk,
        "ctx_area_nk200": nk,
        "output1": rows,
        "output2": {},
    }


def holding(sym: str, qty: str, avg: str) -> dict:
    return {"ovrs_pdno": sym, "ovrs_cblc_qty": qty, "pchs_avg_pric": avg, "tr_crcy_cd": "USD"}


# ----------------------------------------------------------------------
# positions
# ----------------------------------------------------------------------
async def test_positions_decodes() -> None:
    resp = httpx.Response(200, json=balance_page([holding("AAPL", "10", "150.5")]))
    client = make_client(Handler(resp))

    positions = await client.positions()

    assert len(positions) == 1
    assert isinstance(positions[0], Position)
    assert positions[0].symbol == "AAPL"
    assert positions[0].qty == Decimal("10")
    assert positions[0].opened_at == NOW


async def test_positions_sends_correct_headers_and_query() -> None:
    handler = Handler(httpx.Response(200, json=balance_page([])))
    await make_client(handler).positions()

    req = handler.requests[0]
    assert req.url.path == codec.PATH_BALANCE
    assert req.headers["authorization"] == "Bearer TESTTOKEN"
    assert req.headers["appkey"] == "APPKEY"
    assert req.headers["tr_id"] == "VTTS3012R"  # 모의 잔고
    assert req.headers["custtype"] == "P"
    assert req.url.params["CANO"] == CANO
    assert req.url.params["OVRS_EXCG_CD"] == "NASD"  # 미국전체(모의)
    assert req.url.params["TR_CRCY_CD"] == "USD"


async def test_positions_paginates() -> None:
    page1 = httpx.Response(
        200,
        json=balance_page([holding("AAPL", "10", "150")], fk="FK1", nk="NK1"),
        headers={"tr_cont": "M"},  # 다음 있음
    )
    page2 = httpx.Response(
        200,
        json=balance_page([holding("MSFT", "5", "400")]),
        headers={"tr_cont": "D"},  # 마지막
    )
    handler = Handler(page1, page2)
    limiter = SpyLimiter()
    client = make_client(handler, limiter=limiter)

    positions = await client.positions()

    assert [p.symbol for p in positions] == ["AAPL", "MSFT"]
    assert len(handler.requests) == 2
    # 2페이지 = 요청 2번, 유량도 2번 통과.
    assert limiter.acquired == 2
    # 연속조회는 tr_cont=N + 이전 ctx_area 를 실어 보낸다.
    p2 = handler.requests[1]
    assert p2.headers["tr_cont"] == "N"
    assert p2.url.params["CTX_AREA_FK200"] == "FK1"
    assert p2.url.params["CTX_AREA_NK200"] == "NK1"


async def test_first_page_has_no_tr_cont_header() -> None:
    handler = Handler(httpx.Response(200, json=balance_page([])))
    await make_client(handler).positions()
    assert "tr_cont" not in handler.requests[0].headers


# ----------------------------------------------------------------------
# executions
# ----------------------------------------------------------------------
async def test_executions_query_and_decode() -> None:
    resp = httpx.Response(
        200,
        json={
            "rt_cd": "0",
            "msg_cd": "x",
            "msg1": "y",
            "ctx_area_fk200": "",
            "ctx_area_nk200": "",
            "output": [
                {
                    "ord_gno_brno": "01790",
                    "odno": "0000004336",
                    "sll_buy_dvsn_cd": "02",
                    "pdno": "AAPL",
                    "ft_ord_qty": "10",
                    "ft_ccld_qty": "7",
                    "ft_ccld_unpr3": "145.30",
                    "nccs_qty": "3",
                    "prcs_stat_name": "접수",
                    "ord_tmd": "160524",
                }
            ],
        },
    )
    handler = Handler(resp)
    client = make_client(handler)

    recs = await client.executions(start=date(2026, 7, 1), end=date(2026, 7, 24))

    assert len(recs) == 1
    assert recs[0].broker_order_id == "01790/0000004336"
    req = handler.requests[0]
    assert req.headers["tr_id"] == "VTTS3035R"
    assert req.url.params["ORD_STRT_DT"] == "20260701"
    assert req.url.params["ORD_END_DT"] == "20260724"


# ----------------------------------------------------------------------
# cash
# ----------------------------------------------------------------------
async def test_cash_decodes_output2() -> None:
    resp = httpx.Response(
        200,
        json={
            "rt_cd": "0",
            "msg_cd": "x",
            "msg1": "y",
            "output2": [{"crcy_cd": "USD", "frcr_use_psbl_amt": "9999.99"}],
        },
    )
    handler = Handler(resp)
    client = make_client(handler)

    cash = await client.cash()

    assert cash == {"USD": Decimal("9999.99")}
    assert handler.requests[0].headers["tr_id"] == "VTRP6504R"
    assert handler.requests[0].url.path == codec.PATH_PRESENT_BALANCE


async def test_cash_detail_은_예수금까지_읽는다() -> None:
    resp = httpx.Response(
        200,
        json={
            "rt_cd": "0",
            "msg_cd": "x",
            "msg1": "y",
            "output2": [
                {
                    "crcy_cd": "USD",
                    "frcr_dncl_amt_2": "10000.00",
                    "frcr_use_psbl_amt": "9999.99",
                    "frcr_drwg_psbl_amt_1": "9000.00",
                    "frst_bltn_exrt": "1469.40",
                }
            ],
        },
    )
    handler = Handler(resp)

    rows = await make_client(handler).cash_detail()

    assert len(rows) == 1
    assert rows[0].currency == "USD"
    assert rows[0].deposit == Decimal("10000.00")
    assert rows[0].available == Decimal("9999.99")
    # 같은 엔드포인트를 쓴다 — cash() 와 다른 곳을 보면 두 숫자가 갈린다
    assert handler.requests[0].url.path == codec.PATH_PRESENT_BALANCE
    assert handler.requests[0].headers["tr_id"] == "VTRP6504R"


# ----------------------------------------------------------------------
# balance_detail — 화면용 잔고 (§13). positions() 와 같은 조회를 쓴다.
# ----------------------------------------------------------------------
async def test_balance_detail_은_수익률까지_읽는다() -> None:
    row = holding("AAPL", "10", "150.5")
    row.update(
        {
            "ovrs_item_name": "애플",
            "now_pric2": "200.00",
            "ovrs_stck_evlu_amt": "2000.00",
            "frcr_evlu_pfls_amt": "495.00",
            "evlu_pfls_rt": "32.89",
        }
    )
    client = make_client(Handler(httpx.Response(200, json=balance_page([row]))))

    rows = await client.balance_detail()

    assert len(rows) == 1
    assert rows[0].symbol == "AAPL"
    assert rows[0].pnl_pct == Decimal("32.89")
    assert rows[0].last_price == Decimal("200.00")
    assert rows[0].as_of == NOW


async def test_balance_detail_은_positions_와_같은_조회다() -> None:
    """★ 조회가 갈리면 화면의 보유와 엔진이 대조하는 보유가 달라진다."""
    rows = [holding("AAPL", "10", "150.5")]
    h1 = Handler(httpx.Response(200, json=balance_page(rows)))
    h2 = Handler(httpx.Response(200, json=balance_page(rows)))

    await make_client(h1).positions()
    await make_client(h2).balance_detail()

    assert h1.requests[0].url.path == h2.requests[0].url.path
    assert h1.requests[0].headers["tr_id"] == h2.requests[0].headers["tr_id"]
    assert dict(h1.requests[0].url.params) == dict(h2.requests[0].url.params)


async def test_balance_detail_paginates() -> None:
    page1 = httpx.Response(
        200, json=balance_page([holding("AAPL", "10", "150")], fk="FK1", nk="NK1")
    )
    page1.headers["tr_cont"] = "M"
    page2 = httpx.Response(200, json=balance_page([holding("MSFT", "5", "300")]))
    page2.headers["tr_cont"] = "D"

    rows = await make_client(Handler(page1, page2)).balance_detail()

    assert [r.symbol for r in rows] == ["AAPL", "MSFT"]


# ----------------------------------------------------------------------
# 유량 · 오류
# ----------------------------------------------------------------------
async def test_rate_limiter_acquired_before_request() -> None:
    limiter = SpyLimiter()
    handler = Handler(httpx.Response(200, json=balance_page([])))
    await make_client(handler, limiter=limiter).positions()
    assert limiter.acquired == 1


async def test_http_error_raises_brokererror() -> None:
    client = make_client(Handler(httpx.Response(500, text="boom")))
    with pytest.raises(BrokerError):
        await client.positions()


async def test_rt_cd_failure_raises_brokererror() -> None:
    resp = httpx.Response(200, json={"rt_cd": "1", "msg_cd": "APBK9", "msg1": "거부"})
    client = make_client(Handler(resp))
    with pytest.raises(BrokerError):
        await client.positions()


async def test_repr_hides_credentials() -> None:
    client = make_client(Handler(httpx.Response(200, json=balance_page([]))))
    assert "APPSECRET" not in repr(client)
    assert "APPKEY" not in repr(client)


# ----------------------------------------------------------------------
# 유량 초과 자동 하향 (EGW00201, KIS_NOTES §6) — 실측 기반
# ----------------------------------------------------------------------
class SpyLimiterWithDegrade(SpyLimiter):
    def __init__(self) -> None:
        super().__init__()
        self.degraded = 0

    def degrade(self, factor: float = 0.5) -> float:
        self.degraded += 1
        return 4.0


async def test_rate_limit_raises_and_degrades() -> None:
    # KIS 는 유량 초과를 HTTP 500 + rt_cd=1 + msg_cd=EGW00201 로 준다(실측).
    resp = httpx.Response(500, json={"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당 초과"})
    limiter = SpyLimiterWithDegrade()
    client = make_client(Handler(resp), limiter=limiter)

    with pytest.raises(RateLimitError):
        await client.positions()

    # 즉시 재시도하지 않고(1회 요청) 버킷을 낮춘다.
    assert limiter.degraded == 1


# ----------------------------------------------------------------------
# orderable — "얼마까지 살 수 있나" (§17-B)
# ----------------------------------------------------------------------
def psamount_page() -> dict:
    return {
        "rt_cd": "0",
        "msg_cd": "x",
        "msg1": "y",
        "output": {
            "tr_crcy_cd": "USD",
            "ovrs_ord_psbl_amt": "99335.56",
            "max_ord_psbl_qty": "491",
            "exrt": "1465.4000000000",
        },
    }


async def test_orderable_decodes() -> None:
    handler = Handler(httpx.Response(200, json=psamount_page()))

    got = await make_client(handler).orderable(
        symbol="AAPL", price=Decimal("200"), exchange_code="NASD"
    )

    assert got.amount == Decimal("99335.56")
    assert got.max_qty == Decimal("491")
    assert got.reference_symbol == "AAPL"
    assert got.reference_price == Decimal("200")
    req = handler.requests[0]
    assert req.url.path == codec.PATH_PSAMOUNT
    assert req.headers["tr_id"] == "VTTS3007R"  # 모의
    assert req.url.params["ITEM_CD"] == "AAPL"
    assert req.url.params["OVRS_ORD_UNPR"] == "200"
    assert req.url.params["OVRS_EXCG_CD"] == "NASD"


async def test_orderable_passes_rate_limiter() -> None:
    limiter = SpyLimiter()
    handler = Handler(httpx.Response(200, json=psamount_page()))
    await make_client(handler, limiter=limiter).orderable(
        symbol="AAPL", price=Decimal("200"), exchange_code="NASD"
    )
    assert limiter.acquired == 1


async def test_orderable_propagates_failure() -> None:
    resp = httpx.Response(200, json={"rt_cd": "1", "msg_cd": "E", "msg1": "실패"})
    with pytest.raises(BrokerError):
        await make_client(Handler(resp)).orderable(
            symbol="AAPL", price=Decimal("200"), exchange_code="NASD"
        )
