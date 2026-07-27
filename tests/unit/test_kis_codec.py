"""codec 테스트 (Phase 4 진행순서 4, KIS_NOTES §12).

codec 은 **KIS 필드명이 등장하는 유일한 파일**이다(핸드오프 §1). 여기서 잘못되면
엉뚱한 주문이 나가므로, 확정 스펙(§12)에 대해 인코딩·디코딩을 못박아 둔다.
지금은 주문(`/order`) 경로만 — 잔고·체결·정정취소는 스펙 도착 후 추가한다.
"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from qus.adapters.kis import codec
from qus.core.errors import BrokerError, ValidationError
from qus.core.models import Order, OrderType, Position, Side

AS_OF = datetime(2026, 7, 24, 12, 0, tzinfo=UTC)

CANO = "81000000"
PRDT = "01"


def order(
    *,
    side: Side = Side.BUY,
    qty: str = "1",
    price: str | None = "145.00",
    otype: OrderType = OrderType.LIMIT,
) -> Order:
    return Order(
        client_order_id="cid-1",
        symbol="AAPL",
        side=side,
        qty=Decimal(qty),
        type=otype,
        created_at=datetime(2026, 7, 24, tzinfo=UTC),
        limit_price=Decimal(price) if price is not None else None,
    )


# ----------------------------------------------------------------------
# 거래소코드 (§1-5)
# ----------------------------------------------------------------------
def test_order_exchange_codes() -> None:
    assert codec.order_exchange_code(codec.UsExchange.NASDAQ) == "NASD"
    assert codec.order_exchange_code(codec.UsExchange.NYSE) == "NYSE"
    assert codec.order_exchange_code(codec.UsExchange.AMEX) == "AMEX"


# ----------------------------------------------------------------------
# TR ID (§10, §12)
# ----------------------------------------------------------------------
def test_order_tr_id_live() -> None:
    assert codec.order_tr_id("live", Side.BUY) == "TTTT1002U"
    assert codec.order_tr_id("live", Side.SELL) == "TTTT1006U"


def test_order_tr_id_paper() -> None:
    # 모의는 매도 규칙이 실전과 다르다(단순 T→V 치환 불가).
    assert codec.order_tr_id("paper", Side.BUY) == "VTTT1002U"
    assert codec.order_tr_id("paper", Side.SELL) == "VTTT1001U"


def test_cancel_tr_id() -> None:
    assert codec.cancel_tr_id("live") == "TTTT1004U"
    assert codec.cancel_tr_id("paper") == "VTTT1004U"


# ----------------------------------------------------------------------
# 주문 요청 인코딩 (§12)
# ----------------------------------------------------------------------
def test_encode_buy_limit() -> None:
    body = codec.encode_order(
        order(), exchange=codec.UsExchange.NASDAQ, cano=CANO, acnt_prdt_cd=PRDT
    )
    assert body == {
        "CANO": CANO,
        "ACNT_PRDT_CD": PRDT,
        "OVRS_EXCG_CD": "NASD",
        "PDNO": "AAPL",
        "ORD_QTY": "1",
        "OVRS_ORD_UNPR": "145.00",
        "ORD_SVR_DVSN_CD": "0",
        "ORD_DVSN": "00",
    }


def test_encode_sell_sets_sll_type() -> None:
    body = codec.encode_order(
        order(side=Side.SELL), exchange=codec.UsExchange.NYSE, cano=CANO, acnt_prdt_cd=PRDT
    )
    assert body["SLL_TYPE"] == "00"
    assert body["OVRS_EXCG_CD"] == "NYSE"


def test_encode_buy_omits_sll_type() -> None:
    body = codec.encode_order(
        order(), exchange=codec.UsExchange.NASDAQ, cano=CANO, acnt_prdt_cd=PRDT
    )
    assert "SLL_TYPE" not in body


def test_marketable_limit_uses_limit_dvsn() -> None:
    # MARKETABLE_LIMIT 도 KIS 에는 지정가(00)로 나간다(§3-6, §12).
    body = codec.encode_order(
        order(otype=OrderType.MARKETABLE_LIMIT),
        exchange=codec.UsExchange.NASDAQ,
        cano=CANO,
        acnt_prdt_cd=PRDT,
    )
    assert body["ORD_DVSN"] == "00"


def test_encode_requires_limit_price() -> None:
    with pytest.raises(ValidationError):
        codec.encode_order(
            order(price=None), exchange=codec.UsExchange.NASDAQ, cano=CANO, acnt_prdt_cd=PRDT
        )


def test_encode_body_keys_all_uppercase() -> None:
    body = codec.encode_order(
        order(side=Side.SELL), exchange=codec.UsExchange.AMEX, cano=CANO, acnt_prdt_cd=PRDT
    )
    assert all(k == k.upper() for k in body)


def test_encode_number_formatting_no_exponent() -> None:
    body = codec.encode_order(
        order(qty="10", price="145.5"),
        exchange=codec.UsExchange.NASDAQ,
        cano=CANO,
        acnt_prdt_cd=PRDT,
    )
    assert body["ORD_QTY"] == "10"  # "1E+1" 같은 지수 표기가 아니다
    assert body["OVRS_ORD_UNPR"] == "145.5"


# ----------------------------------------------------------------------
# 응답 envelope (§6, §12)
# ----------------------------------------------------------------------
def test_raise_for_status_ok_returns_output() -> None:
    resp = {"rt_cd": "0", "msg_cd": "APBK0013", "msg1": "완료", "output": {"ODNO": "1"}}
    assert codec.raise_for_status(resp) == {"ODNO": "1"}


def test_raise_for_status_failure_raises_with_code_and_msg() -> None:
    resp = {"rt_cd": "1", "msg_cd": "APBK9999", "msg1": "거부 사유"}
    with pytest.raises(BrokerError) as exc:
        codec.raise_for_status(resp)
    assert "APBK9999" in str(exc.value)
    assert "거부 사유" in str(exc.value)


# ----------------------------------------------------------------------
# 주문 응답 디코딩 (§12)
# ----------------------------------------------------------------------
def test_decode_order_ack() -> None:
    resp = {
        "rt_cd": "0",
        "msg_cd": "APBK0013",
        "msg1": "주문 접수 완료 되었습니다.",
        "output": {"KRX_FWDG_ORD_ORGNO": "01790", "ODNO": "0000004336", "ORD_TMD": "160524"},
    }
    ack = codec.decode_order_ack(resp)
    assert ack.org_no == "01790"
    assert ack.odno == "0000004336"
    assert ack.ord_tmd == "160524"
    # 정정취소에서 원주문을 지정하려면 둘 다 필요하다 → 합성 id 로 보존.
    assert ack.broker_order_id == "01790/0000004336"


def test_decode_order_ack_missing_field_raises() -> None:
    resp = {"rt_cd": "0", "msg_cd": "x", "msg1": "y", "output": {"KRX_FWDG_ORD_ORGNO": "01790"}}
    with pytest.raises(BrokerError):
        codec.decode_order_ack(resp)


def test_decode_order_ack_propagates_failure() -> None:
    resp = {"rt_cd": "1", "msg_cd": "APBK9999", "msg1": "거부"}
    with pytest.raises(BrokerError):
        codec.decode_order_ack(resp)


# ----------------------------------------------------------------------
# 정정취소 인코딩 (§16)
# ----------------------------------------------------------------------
def _order_with_boid(boid: str | None = "01790/0000004336") -> Order:
    o = order()
    o.broker_order_id = boid
    return o


def test_split_broker_order_id() -> None:
    assert codec.split_broker_order_id("01790/0000004336") == ("01790", "0000004336")
    # 슬래시 없으면 통째로 odno.
    assert codec.split_broker_order_id("0000004336") == ("", "0000004336")


def test_encode_cancel() -> None:
    body = codec.encode_cancel(
        _order_with_boid(), exchange=codec.UsExchange.NASDAQ, cano=CANO, acnt_prdt_cd=PRDT
    )
    assert body["ORGN_ODNO"] == "0000004336"  # odno 부분만 (§16)
    assert body["RVSE_CNCL_DVSN_CD"] == "02"  # 취소
    assert body["OVRS_ORD_UNPR"] == "0"  # 취소 시 0
    assert body["OVRS_EXCG_CD"] == "NASD"
    assert body["PDNO"] == "AAPL"
    assert all(k == k.upper() for k in body)


def test_encode_cancel_requires_broker_order_id() -> None:
    with pytest.raises(ValidationError):
        codec.encode_cancel(
            _order_with_boid(None), exchange=codec.UsExchange.NASDAQ, cano=CANO, acnt_prdt_cd=PRDT
        )


# ----------------------------------------------------------------------
# 잔고 → Position (§13) — 문서의 실제 응답 예시 사용
# ----------------------------------------------------------------------
def _balance_resp() -> dict[str, object]:
    return {
        "rt_cd": "0",
        "msg_cd": "KIOK0510",
        "msg1": "조회가 완료되었습니다",
        "output1": [
            {
                "ovrs_pdno": "TSLA",
                "ovrs_item_name": "테슬라",
                "ovrs_cblc_qty": "744",
                "ord_psbl_qty": "744",
                "pchs_avg_pric": "5832.2148",
                "now_pric2": "1064.400000",
                "tr_crcy_cd": "USD",
                "ovrs_excg_cd": "NASD",
            },
            {  # 빈 슬롯 — 전부 0/공란. 건너뛰어야 한다.
                "ovrs_pdno": "",
                "ovrs_cblc_qty": "0",
                "pchs_avg_pric": "0.0000",
                "tr_crcy_cd": "",
            },
        ],
        "output2": {"tot_evlu_pfls_amt": "791913.60000000"},
    }


def test_decode_balance_positions() -> None:
    positions = codec.decode_balance(_balance_resp(), as_of=AS_OF)
    assert len(positions) == 1
    pos = positions[0]
    assert isinstance(pos, Position)
    assert pos.symbol == "TSLA"
    assert pos.qty == Decimal("744")
    assert pos.avg_price == Decimal("5832.2148")
    assert pos.opened_at == AS_OF


def test_decode_balance_skips_zero_qty_rows() -> None:
    positions = codec.decode_balance(_balance_resp(), as_of=AS_OF)
    assert all(p.qty > 0 for p in positions)


def test_decode_balance_empty() -> None:
    resp = {"rt_cd": "0", "msg_cd": "x", "msg1": "y", "output1": []}
    assert codec.decode_balance(resp, as_of=AS_OF) == []


def test_decode_balance_propagates_failure() -> None:
    with pytest.raises(BrokerError):
        codec.decode_balance({"rt_cd": "1", "msg_cd": "E", "msg1": "f"}, as_of=AS_OF)


# ----------------------------------------------------------------------
# 잔고 → BalanceRow (§13) — 화면용 상세. Position 은 엔진용이라 수량·평단만 담는다.
# ----------------------------------------------------------------------
def _balance_detail_resp() -> dict[str, object]:
    """§13 output1 의 손익 필드까지 채운 응답."""
    resp = _balance_resp()
    rows = resp["output1"]
    assert isinstance(rows, list)
    rows[0].update(
        {
            "ovrs_stck_evlu_amt": "791913.60",
            "frcr_evlu_pfls_amt": "-3547466.51",
            "evlu_pfls_rt": "-81.75",
        }
    )
    return resp


def test_decode_balance_detail_종목별_수익률까지_읽는다() -> None:
    rows = codec.decode_balance_detail(_balance_detail_resp(), as_of=AS_OF)
    assert len(rows) == 1
    row = rows[0]
    assert row.symbol == "TSLA"
    assert row.name == "테슬라"
    assert row.qty == Decimal("744")
    assert row.avg_price == Decimal("5832.2148")
    assert row.last_price == Decimal("1064.400000")
    assert row.eval_amount == Decimal("791913.60")
    assert row.pnl_amount == Decimal("-3547466.51")
    assert row.pnl_pct == Decimal("-81.75")
    assert row.currency == "USD"
    assert row.exchange == "NASD"
    assert row.as_of == AS_OF


def test_decode_balance_detail_는_빈_슬롯을_건너뛴다() -> None:
    rows = codec.decode_balance_detail(_balance_detail_resp(), as_of=AS_OF)
    assert all(r.qty > 0 for r in rows)


def test_decode_balance_detail_는_없는_손익필드를_0으로_둔다() -> None:
    """모의가 현재가·평가손익을 안 채워 보낼 수 있다. 그래도 보유수량은 보여야 한다."""
    rows = codec.decode_balance_detail(_balance_resp(), as_of=AS_OF)
    assert len(rows) == 1
    assert rows[0].qty == Decimal("744")
    assert rows[0].eval_amount == Decimal(0)
    assert rows[0].pnl_pct == Decimal(0)


def test_decode_balance_detail_propagates_failure() -> None:
    with pytest.raises(BrokerError):
        codec.decode_balance_detail({"rt_cd": "1", "msg_cd": "E", "msg1": "f"}, as_of=AS_OF)


def test_decode_balance_와_detail_은_같은_종목을_본다() -> None:
    """★ 두 디코더가 갈리면 화면과 엔진이 다른 보유를 본다."""
    resp = _balance_detail_resp()
    positions = codec.decode_balance(resp, as_of=AS_OF)
    rows = codec.decode_balance_detail(resp, as_of=AS_OF)
    assert [p.symbol for p in positions] == [r.symbol for r in rows]
    assert [p.qty for p in positions] == [r.qty for r in rows]
    assert [p.avg_price for p in positions] == [r.avg_price for r in rows]


# ----------------------------------------------------------------------
# 체결내역 → ExecutionRecord (§14)
# ----------------------------------------------------------------------
def test_decode_executions() -> None:
    resp = {
        "rt_cd": "0",
        "msg_cd": "KIOK0560",
        "msg1": "조회완료",
        "output": [
            {
                "ord_gno_brno": "01790",
                "odno": "0000004336",
                "orgn_odno": "0000000000",
                "sll_buy_dvsn_cd": "02",
                "rvse_cncl_dvsn": "",
                "pdno": "AAPL",
                "ft_ord_qty": "10",
                "ft_ccld_qty": "7",
                "ft_ccld_unpr3": "145.30",
                "nccs_qty": "3",
                "prcs_stat_name": "접수",
                "ord_tmd": "160524",
            }
        ],
    }
    recs = codec.decode_executions(resp)
    assert len(recs) == 1
    r = recs[0]
    # broker_order_id 규약이 주문 응답(§12)과 정확히 맞물린다.
    assert r.broker_order_id == "01790/0000004336"
    assert r.side is Side.BUY
    assert r.order_qty == Decimal("10")
    assert r.filled_qty == Decimal("7")
    assert r.unfilled_qty == Decimal("3")
    assert r.avg_fill_price == Decimal("145.30")
    assert r.status_name == "접수"


def test_decode_executions_accepts_single_object() -> None:
    # KIS 가 output 을 배열이 아니라 단일 object 로 줄 때도 있다(문서 예시).
    resp = {
        "rt_cd": "0",
        "msg_cd": "x",
        "msg1": "y",
        "output": {
            "ord_gno_brno": "01790",
            "odno": "0000004336",
            "sll_buy_dvsn_cd": "01",
            "pdno": "AAPL",
            "ft_ord_qty": "5",
            "ft_ccld_qty": "5",
            "ft_ccld_unpr3": "0",
            "nccs_qty": "0",
            "prcs_stat_name": "완료",
            "ord_tmd": "160000",
        },
    }
    recs = codec.decode_executions(resp)
    assert len(recs) == 1
    assert recs[0].side is Side.SELL
    assert recs[0].avg_fill_price is None  # 단가 0 → None


def test_decode_executions_skips_empty_odno() -> None:
    # 조회 결과 없음 — odno 공란 행(문서의 빈 응답 예시).
    resp = {"rt_cd": "0", "msg_cd": "x", "msg1": "y", "output": {"odno": "", "ft_ord_qty": "0"}}
    assert codec.decode_executions(resp) == []


def test_decode_executions_propagates_failure() -> None:
    with pytest.raises(BrokerError):
        codec.decode_executions({"rt_cd": "1", "msg_cd": "E", "msg1": "f"})


# ----------------------------------------------------------------------
# 조회 TR ID (§13·§14·§17)
# ----------------------------------------------------------------------
def test_query_tr_ids() -> None:
    assert codec.balance_tr_id("live") == "TTTS3012R"
    assert codec.balance_tr_id("paper") == "VTTS3012R"
    assert codec.executions_tr_id("paper") == "VTTS3035R"
    assert codec.present_balance_tr_id("paper") == "VTRP6504R"


# ----------------------------------------------------------------------
# 현금 → cash dict (§17)
# ----------------------------------------------------------------------
def test_decode_cash() -> None:
    resp = {
        "rt_cd": "0",
        "msg_cd": "x",
        "msg1": "y",
        "output2": [
            {"crcy_cd": "USD", "frcr_use_psbl_amt": "1234.56"},
            {"crcy_cd": "KRW", "frcr_use_psbl_amt": "5000000"},
        ],
    }
    cash = codec.decode_cash(resp)
    assert cash == {"USD": Decimal("1234.56"), "KRW": Decimal("5000000")}


def test_decode_cash_empty() -> None:
    assert codec.decode_cash({"rt_cd": "0", "msg_cd": "x", "msg1": "y"}) == {}


def test_decode_cash_propagates_failure() -> None:
    with pytest.raises(BrokerError):
        codec.decode_cash({"rt_cd": "1", "msg_cd": "E", "msg1": "f"})


# ----------------------------------------------------------------------
# 현금 → CurrencyCash (§17-A output2) — 예수금·사용가능·출금가능을 구분해 보여준다
# ----------------------------------------------------------------------
def _present_balance_resp() -> dict[str, object]:
    return {
        "rt_cd": "0",
        "msg_cd": "x",
        "msg1": "y",
        "output2": [
            {
                "crcy_cd": "USD",
                "frcr_dncl_amt_2": "1000.00",
                "frcr_use_psbl_amt": "980.50",
                "frcr_drwg_psbl_amt_1": "900.00",
                "frst_bltn_exrt": "1469.40",
            },
            {
                "crcy_cd": "KRW",
                "frcr_dncl_amt_2": "5000000",
                "frcr_use_psbl_amt": "4900000",
                "frcr_drwg_psbl_amt_1": "4900000",
                "frst_bltn_exrt": "1",
            },
        ],
    }


def test_decode_cash_detail_은_예수금과_사용가능을_구분한다() -> None:
    """★ 이 둘은 다른 값이다. 하나로 뭉치면 화면의 '예수금'이 무엇인지 알 수 없다."""
    rows = codec.decode_cash_detail(_present_balance_resp())
    assert [r.currency for r in rows] == ["USD", "KRW"]
    usd = rows[0]
    assert usd.deposit == Decimal("1000.00")
    assert usd.available == Decimal("980.50")
    assert usd.withdrawable == Decimal("900.00")
    assert usd.exchange_rate == Decimal("1469.40")


def test_decode_cash_detail_의_사용가능은_decode_cash_와_같다() -> None:
    """`cash()` 가 쓰는 값과 화면이 쓰는 값이 갈리면 안 된다 (§17)."""
    resp = _present_balance_resp()
    detail = {r.currency: r.available for r in codec.decode_cash_detail(resp)}
    assert detail == codec.decode_cash(resp)


def test_decode_cash_detail_empty() -> None:
    assert codec.decode_cash_detail({"rt_cd": "0", "msg_cd": "x", "msg1": "y"}) == []


def test_decode_cash_detail_은_없는_필드를_0으로_둔다() -> None:
    resp = {"rt_cd": "0", "msg_cd": "x", "msg1": "y", "output2": [{"crcy_cd": "USD"}]}
    rows = codec.decode_cash_detail(resp)
    assert rows[0].deposit == Decimal(0)
    assert rows[0].exchange_rate == Decimal(0)


def test_decode_cash_detail_propagates_failure() -> None:
    with pytest.raises(BrokerError):
        codec.decode_cash_detail({"rt_cd": "1", "msg_cd": "E", "msg1": "f"})


# ----------------------------------------------------------------------
# 쿼리 빌더 — KIS 필드명은 codec 에만 (핸드오프 §1)
# ----------------------------------------------------------------------
def test_balance_query() -> None:
    q = codec.balance_query(
        cano=CANO, acnt_prdt_cd=PRDT, exchange_code="NASD", currency="USD", ctx_fk="", ctx_nk=""
    )
    assert q["CANO"] == CANO
    assert q["OVRS_EXCG_CD"] == "NASD"
    assert q["TR_CRCY_CD"] == "USD"
    assert q["CTX_AREA_FK200"] == ""


def test_executions_query_defaults_to_all() -> None:
    q = codec.executions_query(
        cano=CANO,
        acnt_prdt_cd=PRDT,
        start_yyyymmdd="20260701",
        end_yyyymmdd="20260724",
        symbol="",
        exchange_code="%",
        ctx_fk="",
        ctx_nk="",
    )
    assert q["SLL_BUY_DVSN"] == "00"
    assert q["CCLD_NCCS_DVSN"] == "00"
    assert q["ODNO"] == ""  # ODNO 로는 검색 불가 (§14)


def test_present_balance_query() -> None:
    q = codec.present_balance_query(cano=CANO, acnt_prdt_cd=PRDT)
    assert q["WCRC_FRCR_DVSN_CD"] == "02"  # 외화
    assert q["NATN_CD"] == "000"


# ----------------------------------------------------------------------
# 연속조회 커서 (§13·§14)
# ----------------------------------------------------------------------
def test_read_cursor_has_more() -> None:
    resp = {"ctx_area_fk200": "FK ", "ctx_area_nk200": "NK "}
    cur = codec.read_cursor(resp, "M")
    assert cur.has_more is True
    assert cur.ctx_fk == "FK"
    assert cur.ctx_nk == "NK"


def test_read_cursor_last_page() -> None:
    assert codec.read_cursor({}, "D").has_more is False
    assert codec.read_cursor({}, "E").has_more is False
    assert codec.read_cursor({}, "").has_more is False


# ----------------------------------------------------------------------
# 웹소켓 체결통보 → ExecutionEvent (§18-2)
# ----------------------------------------------------------------------
def _exec_fields(
    *,
    oder_no: str = "0000004336",
    seln: str = "02",  # 매수
    rctf: str = "0",
    symbol: str = "AAPL",
    cntg_qty: str = "10",
    cntg_unpr: str = "001480100",  # 미국 4자리 → 148.0100
    rfus: str = "0",
    cntg_yn: str = "2",  # 체결
    brnc: str = "01790",
    oder_cond: str = "6",  # NASDAQ
) -> list[str]:
    f = [""] * 25
    f[2], f[4], f[5], f[7] = oder_no, seln, rctf, symbol
    f[8], f[9], f[11], f[12] = cntg_qty, cntg_unpr, rfus, cntg_yn
    f[14], f[18] = brnc, oder_cond
    return f


def test_decode_execution_report_fill() -> None:
    ev = codec.decode_execution_report(_exec_fields(), received_at=AS_OF)
    assert ev.kind is codec.ExecutionKind.FILLED
    assert ev.broker_order_id == "01790/0000004336"
    assert ev.symbol == "AAPL"
    assert ev.side is Side.BUY
    assert ev.qty == Decimal("10")
    assert ev.price == Decimal("148.0100")  # 미국 4자리 소수점 삽입
    assert ev.ts == AS_OF


def test_decode_execution_report_accepted() -> None:
    ev = codec.decode_execution_report(_exec_fields(cntg_yn="1"), received_at=AS_OF)
    assert ev.kind is codec.ExecutionKind.ACCEPTED
    assert ev.price is None  # 접수는 체결가 없음


def test_decode_execution_report_rejected() -> None:
    ev = codec.decode_execution_report(_exec_fields(rfus="1", cntg_yn="1"), received_at=AS_OF)
    assert ev.kind is codec.ExecutionKind.REJECTED


def test_decode_execution_report_canceled() -> None:
    ev = codec.decode_execution_report(_exec_fields(rctf="2", cntg_yn="1"), received_at=AS_OF)
    assert ev.kind is codec.ExecutionKind.CANCELED


def test_decode_execution_report_sell_side() -> None:
    ev = codec.decode_execution_report(_exec_fields(seln="01"), received_at=AS_OF)
    assert ev.side is Side.SELL


def test_decode_execution_report_short_payload_raises() -> None:
    with pytest.raises(BrokerError):
        codec.decode_execution_report(["1", "2", "3"], received_at=AS_OF)


# ----------------------------------------------------------------------
# 시세용 거래소코드 + 체결가 → Tick (§18-1)
# ----------------------------------------------------------------------
def test_feed_exchange_codes() -> None:
    assert codec.feed_exchange_code(codec.UsExchange.NASDAQ) == "NAS"
    assert codec.feed_exchange_code(codec.UsExchange.NYSE) == "NYS"
    assert codec.feed_exchange_code(codec.UsExchange.AMEX) == "AMS"


def _tick_fields(*, symbol: str = "AAPL", last: str = "245.0100", evol: str = "100") -> list[str]:
    f = [""] * 26
    f[1] = symbol  # SYMB
    f[6], f[7] = "260724", "230530"  # KYMD, KHMS (KST)
    f[11] = last  # LAST
    f[19] = evol  # EVOL
    return f


def test_decode_price_tick() -> None:
    tick = codec.decode_price_tick(_tick_fields(), received_at=AS_OF)
    assert tick.symbol == "AAPL"
    assert tick.price == Decimal("245.0100")
    assert tick.size == Decimal("100")
    # KYMD/KHMS = 2026-07-24 23:05:30 KST → 14:05:30 UTC.
    assert tick.ts == datetime(2026, 7, 24, 14, 5, 30, tzinfo=UTC)


def test_decode_price_tick_bad_time_falls_back_to_received() -> None:
    f = _tick_fields()
    f[6], f[7] = "", ""  # 시각 없음 → 수신시각 폴백
    tick = codec.decode_price_tick(f, received_at=AS_OF)
    assert tick.ts == AS_OF


def test_decode_price_tick_zero_price_raises() -> None:
    with pytest.raises(BrokerError):
        codec.decode_price_tick(_tick_fields(last="0"), received_at=AS_OF)


def test_decode_price_tick_short_payload_raises() -> None:
    with pytest.raises(BrokerError):
        codec.decode_price_tick(["a", "b"], received_at=AS_OF)


# ----------------------------------------------------------------------
# 주문가능금액 → OrderableCash (§17-B) — 계좌에 "얼마까지 살 수 있나"
# ----------------------------------------------------------------------
def _psamount_resp() -> dict[str, object]:
    """실측 응답 (모의계좌, 2026-07-28, AAPL@200)."""
    return {
        "rt_cd": "0",
        "msg_cd": "x",
        "msg1": "y",
        "output": {
            "tr_crcy_cd": "USD",
            "ord_psbl_frcr_amt": "99335.56",
            "ovrs_ord_psbl_amt": "99335.56",
            "max_ord_psbl_qty": "491",
            "exrt": "1465.4000000000",
        },
    }


def test_decode_psamount() -> None:
    got = codec.decode_psamount(_psamount_resp(), symbol="AAPL", price=Decimal("200"))
    assert got.amount == Decimal("99335.56")
    assert got.currency == "USD"
    assert got.max_qty == Decimal("491")
    assert got.exchange_rate == Decimal("1465.4000000000")
    assert got.reference_symbol == "AAPL"
    assert got.reference_price == Decimal("200")


def test_decode_psamount_propagates_failure() -> None:
    with pytest.raises(BrokerError):
        codec.decode_psamount(
            {"rt_cd": "1", "msg_cd": "E", "msg1": "f"}, symbol="AAPL", price=Decimal("200")
        )


def test_psamount_query() -> None:
    q = codec.psamount_query(
        cano=CANO,
        acnt_prdt_cd=PRDT,
        exchange_code="NASD",
        symbol="AAPL",
        price=Decimal("200"),
    )
    assert q == {
        "CANO": CANO,
        "ACNT_PRDT_CD": PRDT,
        "OVRS_EXCG_CD": "NASD",
        "OVRS_ORD_UNPR": "200",
        "ITEM_CD": "AAPL",
    }


def test_psamount_query_는_단가를_지수표기로_보내지_않는다() -> None:
    """`1E+2` 를 보내면 KIS 가 못 읽는다 (주문 인코딩과 같은 규약)."""
    q = codec.psamount_query(
        cano=CANO, acnt_prdt_cd=PRDT, exchange_code="NASD", symbol="AAPL", price=Decimal("100")
    )
    assert q["OVRS_ORD_UNPR"] == "100"


def test_psamount_tr_id() -> None:
    assert codec.psamount_tr_id("paper") == "VTTS3007R"
    assert codec.psamount_tr_id("live") == "TTTS3007R"
