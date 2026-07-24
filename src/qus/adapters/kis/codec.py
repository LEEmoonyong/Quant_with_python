"""codec — KIS 응답↔도메인 모델 변환 (Phase 4 진행순서 4).

**KIS 필드명이 등장하는 유일한 파일이다** (핸드오프 §1). 다른 어댑터에 KIS
문자열(`OVRS_EXCG_CD`, `rt_cd`, TR ID 등)이 보이면 리뷰에서 되돌린다. 필드명을
한곳에 모으는 이유는, 잘못된 필드명이 조용히 빈 응답을 만들거나 **엉뚱한 주문을
내는** 가장 비싼 실수이기 때문이다 — 그 위험을 한 파일로 격리한다.

확정 스펙은 `docs/KIS_NOTES.md §10·§12`. 현재는 **주문(`/order`) 경로만** 구현한다.
잔고·체결내역·정정취소·현재가·웹소켓 디코딩은 각 스펙(§11 목록)이 도착하면 추가한다.

## 거래소코드는 시세용과 주문용이 다르다 (§1-5)

주문은 `OVRS_EXCG_CD` 에 `NASD/NYSE/AMEX`(4자)를 쓴다. 실시간 시세의 `DNAS...`
와 **다른 값**이다. 그래서 codec 이 유일한 매핑 지점이고, 심볼→거래소 매핑의
출처(universe/현재가/하드코딩)는 broker/배선의 몫이라 codec 은 거래소를 **인자로 받는다**.
"""

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from qus.core.errors import BrokerError, ValidationError
from qus.core.models import Order, OrderType, Side

KisEnv = Literal["paper", "live"]


class UsExchange(StrEnum):
    """미국 거래소. 주문 시 `OVRS_EXCG_CD` 로 변환된다."""

    NASDAQ = "NASDAQ"
    NYSE = "NYSE"
    AMEX = "AMEX"


#: 주문용 거래소코드 (§12). 시세용(`DNAS...`)과 다르다.
_ORDER_EXCH_CODE: dict[UsExchange, str] = {
    UsExchange.NASDAQ: "NASD",
    UsExchange.NYSE: "NYSE",
    UsExchange.AMEX: "AMEX",
}

#: 주문 TR ID (§10·§12). 매도가 실전/모의에서 규칙이 달라 치환으로 만들 수 없다.
_ORDER_TR_ID: dict[tuple[KisEnv, Side], str] = {
    ("live", Side.BUY): "TTTT1002U",
    ("live", Side.SELL): "TTTT1006U",
    ("paper", Side.BUY): "VTTT1002U",
    ("paper", Side.SELL): "VTTT1001U",
}

#: 정정·취소 TR ID (§10).
_CANCEL_TR_ID: dict[KisEnv, str] = {"live": "TTTT1004U", "paper": "VTTT1004U"}

#: 도메인 주문유형 → `ORD_DVSN`. 둘 다 지정가(00)로 나간다.
#: MARKETABLE_LIMIT 은 호가 조회로 지정가를 만들어 제출하므로 KIS 에는 지정가다 (§3-6).
_ORD_DVSN: dict[OrderType, str] = {
    OrderType.LIMIT: "00",
    OrderType.MARKETABLE_LIMIT: "00",
}


def order_exchange_code(exchange: UsExchange) -> str:
    return _ORDER_EXCH_CODE[exchange]


def order_tr_id(env: KisEnv, side: Side) -> str:
    return _ORDER_TR_ID[(env, side)]


def cancel_tr_id(env: KisEnv) -> str:
    return _CANCEL_TR_ID[env]


def _num(value: Decimal) -> str:
    """Decimal 을 지수 표기 없는 평문 문자열로. `1E+1` 이 아니라 `10`."""
    return f"{value:f}"


# ----------------------------------------------------------------------
# 주문 요청 (§12)
# ----------------------------------------------------------------------
def encode_order(
    order: Order,
    *,
    exchange: UsExchange,
    cano: str,
    acnt_prdt_cd: str,
) -> dict[str, str]:
    """주문을 `/order` 요청 Body(dict) 로. **key 는 전부 대문자** (§12).

    지정가·마켓터블리밋 모두 단가가 있어야 한다 — 단가 없이는 KIS 지정가 주문을
    만들 수 없다(시장가는 우리 도메인에 없다). limit_price 가 없으면 거부한다.
    """
    if order.limit_price is None:
        raise ValidationError(
            f"주문에 limit_price 가 없다: {order.client_order_id} "
            "(KIS 미국 주문은 지정가 기반이라 단가가 필수다)"
        )
    dvsn = _ORD_DVSN.get(order.type)
    if dvsn is None:  # pragma: no cover - 도메인에 다른 타입이 생기면 여기서 막는다
        raise ValidationError(f"지원하지 않는 주문유형이다: {order.type}")

    body: dict[str, str] = {
        "CANO": cano,
        "ACNT_PRDT_CD": acnt_prdt_cd,
        "OVRS_EXCG_CD": _ORDER_EXCH_CODE[exchange],
        "PDNO": order.symbol,
        "ORD_QTY": _num(order.qty),
        "OVRS_ORD_UNPR": _num(order.limit_price),
        "ORD_SVR_DVSN_CD": "0",
        "ORD_DVSN": dvsn,
    }
    # 매도만 SLL_TYPE 을 붙인다(공란=매수, "00"=매도, §12). 매수 예시는 필드 자체가 없다.
    if order.side is Side.SELL:
        body["SLL_TYPE"] = "00"
    return body


# ----------------------------------------------------------------------
# 응답 envelope (§6)
# ----------------------------------------------------------------------
def raise_for_status(resp: dict[str, object]) -> dict[str, object]:
    """`rt_cd != "0"` 이면 `msg_cd`/`msg1` 을 담아 도메인 예외로 (§6). 성공 시 `output` 반환.

    조용히 통과시키지 않는다 — 실패를 삼키면 실패한 주문을 성공으로 오인한다.
    """
    if resp.get("rt_cd") != "0":
        raise BrokerError(f"KIS {resp.get('msg_cd')}: {resp.get('msg1')}")
    output = resp.get("output")
    return output if isinstance(output, dict) else {}


# ----------------------------------------------------------------------
# 주문 응답 (§12)
# ----------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class OrderAck:
    """주문 접수 응답. 정정취소가 원주문을 지정하려면 org_no·odno 가 둘 다 필요하다."""

    org_no: str  # KRX_FWDG_ORD_ORGNO — 주문 지점코드
    odno: str  # ODNO — 주문번호
    ord_tmd: str  # 주문시각 HHMMSS (KST, 날짜 없음). 도메인 시각화는 broker 책임

    @property
    def broker_order_id(self) -> str:
        """codec 내부 규약: `"{org_no}/{odno}"`. cancel 인코더에서 분해한다."""
        return f"{self.org_no}/{self.odno}"


def decode_order_ack(resp: dict[str, object]) -> OrderAck:
    """`/order` 응답을 `OrderAck` 로. 필드가 없으면 시끄럽게 실패한다."""
    output = raise_for_status(resp)
    try:
        return OrderAck(
            org_no=str(output["KRX_FWDG_ORD_ORGNO"]),
            odno=str(output["ODNO"]),
            ord_tmd=str(output["ORD_TMD"]),
        )
    except KeyError as exc:
        raise BrokerError(f"주문 응답에 필드가 없다: {exc.args[0]}") from exc
