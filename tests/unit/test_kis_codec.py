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
from qus.core.models import Order, OrderType, Side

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
