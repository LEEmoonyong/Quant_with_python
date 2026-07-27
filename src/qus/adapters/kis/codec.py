"""codec — KIS 응답↔도메인 모델 변환 (Phase 4 진행순서 4).

**KIS 필드명이 등장하는 유일한 파일이다** (핸드오프 §1). 다른 어댑터에 KIS
문자열(`OVRS_EXCG_CD`, `rt_cd`, TR ID 등)이 보이면 리뷰에서 되돌린다. 필드명을
한곳에 모으는 이유는, 잘못된 필드명이 조용히 빈 응답을 만들거나 **엉뚱한 주문을
내는** 가장 비싼 실수이기 때문이다 — 그 위험을 한 파일로 격리한다.

확정 스펙은 `docs/KIS_NOTES.md §10·§12·§13·§14`. 현재 구현: **주문(`/order`) 요청/응답,
잔고(`/inquire-balance`) → Position, 체결내역(`/inquire-ccnl`) → ExecutionRecord.**
정정취소·현재가·웹소켓 디코딩은 각 스펙(§11 목록)이 도착하면 추가한다.

## 거래소코드는 시세용과 주문용이 다르다 (§1-5)

주문은 `OVRS_EXCG_CD` 에 `NASD/NYSE/AMEX`(4자)를 쓴다. 실시간 시세의 `DNAS...`
와 **다른 값**이다. 그래서 codec 이 유일한 매핑 지점이고, 심볼→거래소 매핑의
출처(universe/현재가/하드코딩)는 broker/배선의 몫이라 codec 은 거래소를 **인자로 받는다**.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Literal
from zoneinfo import ZoneInfo

from qus.core.errors import BrokerError, ValidationError
from qus.core.models import Order, OrderType, Position, Side, Tick

_KST = ZoneInfo("Asia/Seoul")

KisEnv = Literal["paper", "live"]

#: 엔드포인트 경로. KIS 문자열이라 여기(codec)에 모은다 (핸드오프 §1).
PATH_ORDER = "/uapi/overseas-stock/v1/trading/order"
PATH_CANCEL = "/uapi/overseas-stock/v1/trading/order-rvsecncl"
PATH_BALANCE = "/uapi/overseas-stock/v1/trading/inquire-balance"
PATH_CCNL = "/uapi/overseas-stock/v1/trading/inquire-ccnl"
PATH_PRESENT_BALANCE = "/uapi/overseas-stock/v1/trading/inquire-present-balance"
PATH_PSAMOUNT = "/uapi/overseas-stock/v1/trading/inquire-psamount"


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

#: 시세/현재가용 거래소코드 (§15·§18-1). 주문용(`NASD`)과 또 다르다.
_FEED_EXCH_CODE: dict[UsExchange, str] = {
    UsExchange.NASDAQ: "NAS",
    UsExchange.NYSE: "NYS",
    UsExchange.AMEX: "AMS",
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

#: 조회 TR ID (§10·§13·§14·§17).
_BALANCE_TR_ID: dict[KisEnv, str] = {"live": "TTTS3012R", "paper": "VTTS3012R"}
_CCNL_TR_ID: dict[KisEnv, str] = {"live": "TTTS3035R", "paper": "VTTS3035R"}
_PRESENT_BAL_TR_ID: dict[KisEnv, str] = {"live": "CTRP6504R", "paper": "VTRP6504R"}
_PSAMOUNT_TR_ID: dict[KisEnv, str] = {"live": "TTTS3007R", "paper": "VTTS3007R"}

#: 도메인 주문유형 → `ORD_DVSN`. 둘 다 지정가(00)로 나간다.
#: MARKETABLE_LIMIT 은 호가 조회로 지정가를 만들어 제출하므로 KIS 에는 지정가다 (§3-6).
_ORD_DVSN: dict[OrderType, str] = {
    OrderType.LIMIT: "00",
    OrderType.MARKETABLE_LIMIT: "00",
}


def order_exchange_code(exchange: UsExchange) -> str:
    return _ORDER_EXCH_CODE[exchange]


def feed_exchange_code(exchange: UsExchange) -> str:
    """실시간 시세 tr_key 용 거래소코드 (`NAS`/`NYS`/`AMS`, §18-1)."""
    return _FEED_EXCH_CODE[exchange]


def order_tr_id(env: KisEnv, side: Side) -> str:
    return _ORDER_TR_ID[(env, side)]


def cancel_tr_id(env: KisEnv) -> str:
    return _CANCEL_TR_ID[env]


def balance_tr_id(env: KisEnv) -> str:
    return _BALANCE_TR_ID[env]


def executions_tr_id(env: KisEnv) -> str:
    return _CCNL_TR_ID[env]


def present_balance_tr_id(env: KisEnv) -> str:
    return _PRESENT_BAL_TR_ID[env]


def psamount_tr_id(env: KisEnv) -> str:
    return _PSAMOUNT_TR_ID[env]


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


#: 정정취소 구분코드 (§16).
_RVSE = "01"  # 정정
_CNCL = "02"  # 취소


def split_broker_order_id(broker_order_id: str) -> tuple[str, str]:
    """`"{org}/{odno}"` 를 (org, odno) 로. 형식이 아니면 통째로 odno 취급.

    codec 이 만든 규약이므로 codec 이 되돌린다. cancel 은 odno(=`ORGN_ODNO`)만 쓴다 (§16).
    """
    org, _, odno = broker_order_id.partition("/")
    return (org, odno) if odno else ("", org)


def encode_cancel(
    order: Order,
    *,
    exchange: UsExchange,
    cano: str,
    acnt_prdt_cd: str,
) -> dict[str, str]:
    """취소를 `/order-rvsecncl` 요청 Body 로 (§16). 정정이 아니라 **취소**만 만든다.

    원주문번호는 `broker_order_id` 의 odno 부분(`ORGN_ODNO`). 지점코드는 취소에 쓰지 않는다.
    `broker_order_id` 가 없으면(미접수 주문) 취소 대상이 없으므로 거부한다.
    """
    if not order.broker_order_id:
        raise ValidationError(
            f"broker_order_id 가 없는 주문은 취소할 수 없다: {order.client_order_id} "
            "(접수되지 않은 주문이다)"
        )
    _, odno = split_broker_order_id(order.broker_order_id)
    return {
        "CANO": cano,
        "ACNT_PRDT_CD": acnt_prdt_cd,
        "OVRS_EXCG_CD": _ORDER_EXCH_CODE[exchange],
        "PDNO": order.symbol,
        "ORGN_ODNO": odno,
        "RVSE_CNCL_DVSN_CD": _CNCL,  # 02 : 취소
        "ORD_QTY": _num(order.qty),
        "OVRS_ORD_UNPR": "0",  # 취소 시 0 (§16)
        "ORD_SVR_DVSN_CD": "0",
    }


# ----------------------------------------------------------------------
# 응답 envelope (§6)
# ----------------------------------------------------------------------
def check_rt_cd(resp: dict[str, object]) -> None:
    """`rt_cd != "0"` 이면 `msg_cd`/`msg1` 을 담아 도메인 예외로 (§6).

    조용히 통과시키지 않는다 — 실패를 삼키면 실패한 주문을 성공으로 오인한다.
    """
    if resp.get("rt_cd") != "0":
        raise BrokerError(f"KIS {resp.get('msg_cd')}: {resp.get('msg1')}")


def raise_for_status(resp: dict[str, object]) -> dict[str, object]:
    """성공이면 `output`(dict) 을 반환. 실패면 `check_rt_cd` 가 예외를 던진다.

    잔고처럼 output 이 `output1`/`output2` 로 나뉘는 응답은 이걸 쓰지 않고
    `check_rt_cd` 를 직접 부른 뒤 각 배열을 읽는다.
    """
    check_rt_cd(resp)
    output = resp.get("output")
    return output if isinstance(output, dict) else {}


def _decimal(value: object, field: str) -> Decimal:
    """KIS 문자열 숫자를 Decimal 로. 파싱 실패는 시끄럽게 (조용한 0 금지)."""
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise BrokerError(f"{field} 를 숫자로 못 읽었다: {value!r}") from exc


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


# ----------------------------------------------------------------------
# 잔고 → Position (§13)
# ----------------------------------------------------------------------
def decode_balance(resp: dict[str, object], *, as_of: datetime) -> list[Position]:
    """`/inquire-balance` 응답의 `output1` 을 `Position` 리스트로.

    보유수량 0 인 행은 건너뛴다 — KIS 는 빈 슬롯을 전부 0 인 행으로 채워 보낸다.
    `opened_at` 은 잔고에 없으므로 조회시각 `as_of` 를 쓴다(관측 시점).
    잔고에 현금은 없다. `cash()` 는 다른 엔드포인트가 필요하다 (§13).
    """
    check_rt_cd(resp)
    rows = resp.get("output1")
    if not isinstance(rows, list):
        return []
    positions: list[Position] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("ovrs_pdno", "")).strip()
        qty = _decimal(row.get("ovrs_cblc_qty", "0"), "ovrs_cblc_qty")
        if not symbol or qty == 0:
            continue  # 빈 슬롯
        positions.append(
            Position(
                symbol=symbol,
                qty=qty,
                avg_price=_decimal(row.get("pchs_avg_pric", "0"), "pchs_avg_pric"),
                opened_at=as_of,
            )
        )
    return positions


@dataclass(frozen=True, slots=True)
class BalanceRow:
    """잔고 한 종목의 **화면용** 상세 (§13 output1).

    `Position`(도메인)과 나란히 두는 이유: 엔진은 수량·평단만 있으면 되고, 그
    이상을 도메인에 넣으면 백테스트에도 없는 필드를 core 가 들고 다니게 된다.
    수익률·평가금액은 **계좌를 보는 사람**에게만 필요하므로 어댑터 소유다
    (`ExecutionRecord` 와 같은 취지).

    ★ 손익은 **KIS 가 준 값을 그대로** 싣는다. 현재가와 평단으로 우리가 다시
    계산하면 환율·수수료 처리가 달라 계좌 화면과 어긋난다. 계좌의 기준은 KIS 다.
    """

    symbol: str
    name: str
    qty: Decimal
    sellable_qty: Decimal
    avg_price: Decimal
    last_price: Decimal
    eval_amount: Decimal
    pnl_amount: Decimal
    pnl_pct: Decimal  # 화면에 찍히는 최종 손익이라 Decimal (results.total_return_pct 와 같은 이유)
    currency: str
    exchange: str
    as_of: datetime


def decode_balance_detail(resp: dict[str, object], *, as_of: datetime) -> list[BalanceRow]:
    """`/inquire-balance` 의 `output1` 을 손익까지 담아 디코딩한다 (§13).

    `decode_balance` 와 **같은 행·같은 건너뛰기 규칙**을 쓴다. 두 디코더가 갈리면
    엔진이 보는 보유와 화면이 보는 보유가 달라진다.

    현재가·평가금액·평가손익 필드가 없거나 비어 있으면 0 으로 둔다 — 모의가
    채워 보내는지는 실측 전까지 확정이 아니고, 그렇다고 보유수량까지 못 보여줄
    이유는 없다. 0 을 "모름"으로 표시하는 것은 화면의 몫이다.
    """
    check_rt_cd(resp)
    rows = resp.get("output1")
    if not isinstance(rows, list):
        return []
    out: list[BalanceRow] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("ovrs_pdno", "")).strip()
        qty = _decimal(row.get("ovrs_cblc_qty", "0"), "ovrs_cblc_qty")
        if not symbol or qty == 0:
            continue  # 빈 슬롯 — decode_balance 와 같은 규칙
        out.append(
            BalanceRow(
                symbol=symbol,
                name=str(row.get("ovrs_item_name", "")).strip(),
                qty=qty,
                sellable_qty=_optional_decimal(row.get("ord_psbl_qty"), "ord_psbl_qty"),
                avg_price=_decimal(row.get("pchs_avg_pric", "0"), "pchs_avg_pric"),
                last_price=_optional_decimal(row.get("now_pric2"), "now_pric2"),
                eval_amount=_optional_decimal(row.get("ovrs_stck_evlu_amt"), "ovrs_stck_evlu_amt"),
                pnl_amount=_optional_decimal(row.get("frcr_evlu_pfls_amt"), "frcr_evlu_pfls_amt"),
                pnl_pct=_optional_decimal(row.get("evlu_pfls_rt"), "evlu_pfls_rt"),
                currency=str(row.get("tr_crcy_cd", "")).strip(),
                exchange=str(row.get("ovrs_excg_cd", "")).strip(),
                as_of=as_of,
            )
        )
    return out


def _optional_decimal(value: object, field: str) -> Decimal:
    """없거나 빈 문자열이면 0, 있으면 `_decimal`.

    조회 전용 표시 필드에만 쓴다. **수량·평단처럼 주문에 쓰이는 값에는 쓰지 않는다** —
    거기서 조용한 0 은 곧 잘못된 주문이다.
    """
    if value is None or str(value).strip() == "":
        return Decimal(0)
    return _decimal(value, field)


# ----------------------------------------------------------------------
# 주문체결내역 → ExecutionRecord (§14) — reconciliation·UNKNOWN 해소용
# ----------------------------------------------------------------------
#: KIS 매도매수구분코드 → 도메인 Side (§14).
_SLL_BUY: dict[str, Side] = {"01": Side.SELL, "02": Side.BUY}


@dataclass(frozen=True, slots=True)
class ExecutionRecord:
    """체결내역 한 건. reconciliation 이 로컬 주문과 대조하는 원본이다.

    상태명(`status_name`)→`OrderStatus` 변환 같은 **정책 판단은 broker(task 7)** 의 몫이다.
    codec 은 필드를 도메인 타입으로 옮기기만 한다.
    """

    broker_order_id: str  # "{ord_gno_brno}/{odno}" — 우리 규약과 일치 (§14)
    orgn_odno: str  # 원주문번호(정정취소 원주문)
    symbol: str
    side: Side | None  # 빈 행이면 None
    order_qty: Decimal
    filled_qty: Decimal
    unfilled_qty: Decimal
    avg_fill_price: Decimal | None  # 체결 전이면 None(0/공란)
    status_name: str  # 처리상태명: 완료/거부/접수
    rvse_cncl: str  # 01정정/02취소/'' 신규
    ord_tmd: str  # HHMMSS (KST)


def decode_executions(resp: dict[str, object]) -> list[ExecutionRecord]:
    """`/inquire-ccnl` 응답을 `ExecutionRecord` 리스트로.

    `output` 은 배열이지만 KIS 가 단일 object 로 줄 때도 있어 둘 다 받는다.
    `odno` 가 빈 행(조회 결과 없음)은 건너뛴다.
    """
    check_rt_cd(resp)
    output = resp.get("output")
    rows = output if isinstance(output, list) else [output] if isinstance(output, dict) else []
    records: list[ExecutionRecord] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        odno = str(row.get("odno", "")).strip()
        org = str(row.get("ord_gno_brno", "")).strip()
        if not odno:
            continue
        fill_unpr = _decimal(row.get("ft_ccld_unpr3", "0"), "ft_ccld_unpr3")
        records.append(
            ExecutionRecord(
                broker_order_id=f"{org}/{odno}",
                orgn_odno=str(row.get("orgn_odno", "")).strip(),
                symbol=str(row.get("pdno", "")).strip(),
                side=_SLL_BUY.get(str(row.get("sll_buy_dvsn_cd", "")).strip()),
                order_qty=_decimal(row.get("ft_ord_qty", "0"), "ft_ord_qty"),
                filled_qty=_decimal(row.get("ft_ccld_qty", "0"), "ft_ccld_qty"),
                unfilled_qty=_decimal(row.get("nccs_qty", "0"), "nccs_qty"),
                avg_fill_price=fill_unpr if fill_unpr > 0 else None,
                status_name=str(row.get("prcs_stat_name", "")).strip(),
                rvse_cncl=str(row.get("rvse_cncl_dvsn", "")).strip(),
                ord_tmd=str(row.get("ord_tmd", "")).strip(),
            )
        )
    return records


# ----------------------------------------------------------------------
# 웹소켓 체결통보 → ExecutionEvent (§18-2, H0GSCNI0/H0GSCNI9)
# ----------------------------------------------------------------------
class ExecutionKind(StrEnum):
    """체결통보의 정규화된 종류. KIS 필드 해석은 여기(codec)서 하고, broker 는 이 값만 받는다."""

    ACCEPTED = "ACCEPTED"  # 주문 접수 확인
    FILLED = "FILLED"  # (부분)체결
    REJECTED = "REJECTED"
    CANCELED = "CANCELED"


@dataclass(frozen=True, slots=True)
class ExecutionEvent:
    """체결통보 한 건의 정규화 형태. KIS 문자열이 없는 broker 입력 계약이다 (§18-2).

    `broker.apply_execution` 이 이걸 받아 주문 상태를 전이한다. codec 에 두는 이유는
    (a) 필드 해석이 KIS 스펙이고 (b) broker→codec 은 있지만 codec→broker 는 없어야
    순환 import 가 안 생기기 때문이다.
    """

    broker_order_id: str  # "{BRNC_NO}/{ODER_NO}" — 우리 규약
    symbol: str
    side: Side
    kind: ExecutionKind
    qty: Decimal  # 체결이면 이번 체결수량, 접수면 주문수량 (둘 다 CNTG_QTY 위치)
    price: Decimal | None  # 체결가(체결일 때만)
    ts: datetime


#: 매도매수구분(`SELN_BYOV_CLS`) → Side. 01매도/03전매도, 02매수/04환매수 (§18-2).
_WS_SIDE: dict[str, Side] = {"01": Side.SELL, "03": Side.SELL, "02": Side.BUY, "04": Side.BUY}

#: `CNTG_UNPR` 국가별 소수점 자리수. `ODER_COND`(해외종목구분) 기준. 미국 4자리 (§18-2).
_UNPR_DECIMALS: dict[str, int] = {"6": 4, "7": 4, "8": 4, "9": 4, "D": 1, "E": 0, "F": 0}
_DEFAULT_UNPR_DECIMALS = 4  # 미국

# §18-2 체결통보 페이로드 필드 인덱스(0-based). 순서가 곧 스펙이다.
_ODER_NO, _OODER_NO, _SELN_BYOV, _RCTF = 2, 3, 4, 5
_STCK_SHRN, _CNTG_QTY, _CNTG_UNPR, _RFUS_YN, _CNTG_YN = 7, 8, 9, 11, 12
_BRNC_NO, _ODER_COND = 14, 18
_MIN_EXEC_FIELDS = 19  # ODER_COND(18)까지는 반드시 있어야 한다


def decode_execution_report(fields: Sequence[str], *, received_at: datetime) -> ExecutionEvent:
    """체결통보 페이로드(`^` 분리, 복호화된 뒤)를 `ExecutionEvent` 로 (§18-2).

    체결시간(`STCK_CNTG_HOUR`)은 거래소에 따라 안 오므로, 수신 시각(`received_at`)을
    쓴다(문서 권고). `CNTG_UNPR` 은 국가별 소수점 생략이라 자리수를 삽입한다.
    """
    if len(fields) < _MIN_EXEC_FIELDS:
        raise BrokerError(f"체결통보 필드 수 부족: {len(fields)} < {_MIN_EXEC_FIELDS}")

    seln = fields[_SELN_BYOV].strip()
    side = _WS_SIDE.get(seln)
    if side is None:
        raise BrokerError(f"알 수 없는 매도매수구분: {seln!r}")

    kind = _exec_kind(fields)
    price = _ws_price(fields) if kind is ExecutionKind.FILLED else None
    return ExecutionEvent(
        broker_order_id=f"{fields[_BRNC_NO].strip()}/{fields[_ODER_NO].strip()}",
        symbol=fields[_STCK_SHRN].strip(),
        side=side,
        kind=kind,
        qty=_decimal(fields[_CNTG_QTY] or "0", "CNTG_QTY"),
        price=price,
        ts=received_at,
    )


def _exec_kind(fields: Sequence[str]) -> ExecutionKind:
    # 순서 주의: 거부 > 체결 > 취소확정 > 접수.
    if fields[_RFUS_YN].strip() == "1":
        return ExecutionKind.REJECTED
    if fields[_CNTG_YN].strip() == "2":  # 2:체결
        return ExecutionKind.FILLED
    if fields[_RCTF].strip() == "2":  # 2:취소
        return ExecutionKind.CANCELED
    return ExecutionKind.ACCEPTED  # 1:주문·정정·취소·거부 접수 통보


def _ws_price(fields: Sequence[str]) -> Decimal | None:
    raw = fields[_CNTG_UNPR].strip()
    if not raw:
        return None
    places = _UNPR_DECIMALS.get(fields[_ODER_COND].strip(), _DEFAULT_UNPR_DECIMALS)
    price = _decimal(raw, "CNTG_UNPR").scaleb(-places)
    return price if price > 0 else None


# ----------------------------------------------------------------------
# 웹소켓 실시간체결가 → Tick (§18-1, HDFSCNT0)
# ----------------------------------------------------------------------
# §18-1 필드 인덱스(0-based). 순서가 스펙이다.
_TICK_SYMB, _TICK_KYMD, _TICK_KHMS, _TICK_LAST, _TICK_EVOL = 1, 6, 7, 11, 19
_MIN_TICK_FIELDS = 20  # EVOL(19)까지 필요


def decode_price_tick(fields: Sequence[str], *, received_at: datetime) -> Tick:
    """실시간체결가 페이로드(`^` 분리)를 `Tick` 으로 (§18-1).

    ★ 미확인 가정 (§20, 실전 샘플로 검증 필요): `LAST` 는 현재가상세 REST 처럼 이미
    소수점이 찍힌 문자열(`"245.0100"`)로 본다. 정수형이면 `ZDIV` 로 스케일해야 한다.
    시각은 `KYMD`(한국일자)+`KHMS`(한국시간) KST → UTC, 파싱 실패 시 수신시각.
    """
    if len(fields) < _MIN_TICK_FIELDS:
        raise BrokerError(f"체결가 필드 수 부족: {len(fields)} < {_MIN_TICK_FIELDS}")
    symbol = fields[_TICK_SYMB].strip()
    price = _decimal(fields[_TICK_LAST] or "0", "LAST")
    if price <= 0:
        raise BrokerError(f"체결가가 0 이하다: {fields[_TICK_LAST]!r}")
    size = _decimal(fields[_TICK_EVOL] or "0", "EVOL")
    ts = _kst_ts(fields[_TICK_KYMD].strip(), fields[_TICK_KHMS].strip()) or received_at
    return Tick(symbol=symbol, ts=ts, price=price, size=size)


def _kst_ts(ymd6: str, hms6: str) -> datetime | None:
    """`YYMMDD`+`HHMMSS`(KST)를 UTC 로. 형식이 안 맞으면 None(호출부가 수신시각으로 폴백)."""
    if len(ymd6) != 6 or len(hms6) != 6 or not (ymd6 + hms6).isdigit():
        return None
    try:
        naive = datetime.strptime(f"20{ymd6}{hms6}", "%Y%m%d%H%M%S")
    except ValueError:
        return None
    return naive.replace(tzinfo=_KST).astimezone(UTC)


# ----------------------------------------------------------------------
# 현금 → cash dict (§17, present-balance output2)
# ----------------------------------------------------------------------
def decode_cash(resp: dict[str, object]) -> dict[str, Decimal]:
    """`/inquire-present-balance` 응답의 `output2`(통화별)를 `{통화: 사용가능금액}` 으로.

    `frcr_use_psbl_amt`(외화사용가능금액)를 현금으로 본다 (§17). `output3`(계좌합계)는
    모의 미지원이라 쓰지 않는다. `cash()` 규약(USD/KRW dict, §5)에 맞춘다.
    """
    check_rt_cd(resp)
    rows = resp.get("output2")
    if not isinstance(rows, list):
        return {}
    cash: dict[str, Decimal] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        crcy = str(row.get("crcy_cd", "")).strip()
        if not crcy:
            continue
        cash[crcy] = _decimal(row.get("frcr_use_psbl_amt", "0"), "frcr_use_psbl_amt")
    return cash


@dataclass(frozen=True, slots=True)
class CurrencyCash:
    """통화 하나의 현금 상세 (§17-A `output2`).

    ★ `deposit`(예수금)과 `available`(사용가능)은 **다른 값**이다. 미결제 매수가
    있으면 예수금은 남아 있어도 쓸 수 있는 돈은 그보다 적다. 하나로 뭉치면
    화면의 "예수금"이 어느 쪽인지 알 수 없고, 사람이 그 숫자로 주문 크기를 정한다.

    `cash()`(BrokerPort)가 쓰는 값은 `available` 이다 — 사이징의 기준은 쓸 수
    있는 돈이지 예수금이 아니다.
    """

    currency: str
    deposit: Decimal  # frcr_dncl_amt_2 외화예수금
    available: Decimal  # frcr_use_psbl_amt 외화사용가능 (= cash() 가 쓰는 값)
    withdrawable: Decimal  # frcr_drwg_psbl_amt_1 출금가능
    exchange_rate: Decimal  # frst_bltn_exrt 최초고시환율


@dataclass(frozen=True, slots=True)
class OrderableCash:
    """ "지금 얼마까지 살 수 있나" (§17-B `inquire-psamount`).

    ## 왜 예수금과 따로 있나 (★ 실측 2026-07-28 ★)

    이 계좌는 **원화 통합증거금**이라 외화예수금(§17-A)이 0 이다. 그런데 실제
    주문가능금액은 **$99,335.56** 이었다. 예수금만 보여주면 "돈이 하나도 없다"로
    읽히지만 사실은 10만 달러 가까이 살 수 있다 — 이 둘은 다른 숫자다.

    ## 종목·단가는 API 가 요구해서 넣을 뿐이다

    같은 계좌에 AAPL@200 / AAPL@400 / MSFT@500 로 세 번 물어보니 `amount` 는
    **셋 다 99335.56 으로 같았고** `max_qty` 만 491/245/196 으로 달라졌다.
    즉 금액은 계좌 단위이고, 종목·단가는 "몇 주"를 계산하기 위한 입력이다.
    그래서 `reference_symbol`/`reference_price` 를 같이 들고 다닌다 —
    `max_qty` 는 그 기준에서만 의미가 있다.
    """

    amount: Decimal  # ovrs_ord_psbl_amt 해외주문가능금액 (계좌 단위)
    currency: str  # tr_crcy_cd
    max_qty: Decimal  # max_ord_psbl_qty — reference_price 기준일 때만 의미 있다
    exchange_rate: Decimal  # exrt
    reference_symbol: str
    reference_price: Decimal


def decode_psamount(resp: dict[str, object], *, symbol: str, price: Decimal) -> OrderableCash:
    """`/inquire-psamount` 응답을 `OrderableCash` 로 (§17-B).

    금액은 `ovrs_ord_psbl_amt`(해외주문가능금액)를 쓴다. 실측에서
    `ord_psbl_frcr_amt`(주문가능외화금액)와 값이 같았지만, 주문을 제한하는 쪽의
    이름을 고른다.
    """
    output = raise_for_status(resp)
    return OrderableCash(
        amount=_optional_decimal(output.get("ovrs_ord_psbl_amt"), "ovrs_ord_psbl_amt"),
        currency=str(output.get("tr_crcy_cd", "")).strip(),
        max_qty=_optional_decimal(output.get("max_ord_psbl_qty"), "max_ord_psbl_qty"),
        exchange_rate=_optional_decimal(output.get("exrt"), "exrt"),
        reference_symbol=symbol,
        reference_price=price,
    )


def decode_cash_detail(resp: dict[str, object]) -> list[CurrencyCash]:
    """`/inquire-present-balance` 의 `output2` 를 통화별 상세로 (§17-A).

    `decode_cash` 와 **같은 행**을 읽으며, 그것이 고르는 `frcr_use_psbl_amt` 는
    여기서 `available` 이다. 계좌합계 `output3` 는 모의 미지원이라 쓰지 않는다.
    """
    check_rt_cd(resp)
    rows = resp.get("output2")
    if not isinstance(rows, list):
        return []
    out: list[CurrencyCash] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        crcy = str(row.get("crcy_cd", "")).strip()
        if not crcy:
            continue
        out.append(
            CurrencyCash(
                currency=crcy,
                deposit=_optional_decimal(row.get("frcr_dncl_amt_2"), "frcr_dncl_amt_2"),
                available=_optional_decimal(row.get("frcr_use_psbl_amt"), "frcr_use_psbl_amt"),
                withdrawable=_optional_decimal(
                    row.get("frcr_drwg_psbl_amt_1"), "frcr_drwg_psbl_amt_1"
                ),
                exchange_rate=_optional_decimal(row.get("frst_bltn_exrt"), "frst_bltn_exrt"),
            )
        )
    return out


# ----------------------------------------------------------------------
# 조회 요청 쿼리 빌더 — KIS 필드명은 전부 여기에만 (핸드오프 §1)
# ----------------------------------------------------------------------
#: 잔고/체결내역 조회의 미국 전체 거래소코드. 모의에서 `NASD`=미국전체 (§13).
US_ALL_EXCG = "NASD"


def balance_query(
    *, cano: str, acnt_prdt_cd: str, exchange_code: str, currency: str, ctx_fk: str, ctx_nk: str
) -> dict[str, str]:
    """`/inquire-balance` Query (§13)."""
    return {
        "CANO": cano,
        "ACNT_PRDT_CD": acnt_prdt_cd,
        "OVRS_EXCG_CD": exchange_code,
        "TR_CRCY_CD": currency,
        "CTX_AREA_FK200": ctx_fk,
        "CTX_AREA_NK200": ctx_nk,
    }


def executions_query(
    *,
    cano: str,
    acnt_prdt_cd: str,
    start_yyyymmdd: str,
    end_yyyymmdd: str,
    symbol: str,
    exchange_code: str,
    ctx_fk: str,
    ctx_nk: str,
) -> dict[str, str]:
    """`/inquire-ccnl` Query (§14). 전체조회는 symbol=""·exchange="%"."""
    return {
        "CANO": cano,
        "ACNT_PRDT_CD": acnt_prdt_cd,
        "PDNO": symbol,
        "ORD_STRT_DT": start_yyyymmdd,
        "ORD_END_DT": end_yyyymmdd,
        "SLL_BUY_DVSN": "00",  # 전체
        "CCLD_NCCS_DVSN": "00",  # 전체(체결+미체결)
        "OVRS_EXCG_CD": exchange_code,
        "SORT_SQN": "DS",  # 정순
        "ORD_DT": "",
        "ORD_GNO_BRNO": "",
        "ODNO": "",  # ODNO 로는 검색 불가 (§14)
        "CTX_AREA_FK200": ctx_fk,
        "CTX_AREA_NK200": ctx_nk,
    }


def present_balance_query(*, cano: str, acnt_prdt_cd: str) -> dict[str, str]:
    """`/inquire-present-balance` Query — 외화·미국 전체 (§17)."""
    return {
        "CANO": cano,
        "ACNT_PRDT_CD": acnt_prdt_cd,
        "WCRC_FRCR_DVSN_CD": "02",  # 외화
        "NATN_CD": "000",  # 전체 국가
        "TR_MKET_CD": "00",  # 전체 시장
        "INQR_DVSN_CD": "00",  # 전체
    }


def psamount_query(
    *, cano: str, acnt_prdt_cd: str, exchange_code: str, symbol: str, price: Decimal
) -> dict[str, str]:
    """`/inquire-psamount` Query (§17-B). 종목·단가가 **필수**다.

    단가는 `_num` 으로 평문화한다 — 주문 인코딩과 같은 규약이다. `1E+2` 를 보내면
    KIS 가 읽지 못한다.
    """
    return {
        "CANO": cano,
        "ACNT_PRDT_CD": acnt_prdt_cd,
        "OVRS_EXCG_CD": exchange_code,
        "OVRS_ORD_UNPR": _num(price),
        "ITEM_CD": symbol,
    }


# ----------------------------------------------------------------------
# 연속조회 커서 (ctx_area_fk200/nk200 + 응답헤더 tr_cont)
# ----------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class PageCursor:
    """연속조회 상태. `has_more` 면 `ctx_fk`/`ctx_nk` 를 다음 요청 Query 에 넣는다."""

    ctx_fk: str
    ctx_nk: str
    has_more: bool


def read_cursor(resp: dict[str, object], tr_cont: str) -> PageCursor:
    """응답 body 의 `ctx_area_*` 와 응답헤더 `tr_cont` 로 다음 페이지 여부를 판정.

    `tr_cont` `F`/`M` = 다음 데이터 있음, `D`/`E` = 마지막 (§13·§14).
    """
    return PageCursor(
        ctx_fk=str(resp.get("ctx_area_fk200", "")).strip(),
        ctx_nk=str(resp.get("ctx_area_nk200", "")).strip(),
        has_more=tr_cont.strip().upper() in ("F", "M"),
    )
