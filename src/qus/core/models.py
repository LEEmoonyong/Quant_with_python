"""도메인 모델.

가격·수량은 전부 `Decimal` 이고, 모든 시각은 tz-aware UTC 다 (CLAUDE.md 규칙 3·4).
지표값·비중처럼 "판단에 쓰는 숫자"만 `float` 를 쓴다 (D-007).
"""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from qus.core.errors import ValidationError


class Timeframe(StrEnum):
    """봉 주기. 값은 CLI 인자(`--tf 5m`)와 그대로 일치시킨다."""

    M1 = "1m"
    M3 = "3m"
    M5 = "5m"
    M15 = "15m"
    H1 = "1h"
    D1 = "1d"
    W1 = "1w"

    def seconds(self) -> int:
        """봉 하나의 길이(초).

        D1/W1 은 달력 개념이므로 이 값은 "경과 시간"일 뿐이다.
        실제 거래일 경계는 `MarketCalendar` 포트가 안다 (D-002).
        """
        return _TIMEFRAME_SECONDS[self]

    def is_intraday(self) -> bool:
        """장중 봉이면 True.

        장중 봉은 틱 집계로 만들고(D1/W1 은 폐장 후 벤더 일봉), 이 구분이
        `BarSource` 구현 선택을 결정한다 (D-008).
        """
        return self not in (Timeframe.D1, Timeframe.W1)


_TIMEFRAME_SECONDS: dict[Timeframe, int] = {
    Timeframe.M1: 60,
    Timeframe.M3: 180,
    Timeframe.M5: 300,
    Timeframe.M15: 900,
    Timeframe.H1: 3600,
    Timeframe.D1: 86_400,
    Timeframe.W1: 604_800,
}


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(StrEnum):
    LIMIT = "LIMIT"
    # 호가를 조회해 반대편 호가 + N틱으로 지정가를 만들어 제출한다.
    # 시장가 주문을 직접 쓰지 않는 이유는 해외주식에서 체결가가 크게 벌어질 수 있어서다.
    MARKETABLE_LIMIT = "MARKETABLE_LIMIT"


class OrderStatus(StrEnum):
    """주문 생명주기 (ARCHITECTURE §7)."""

    PENDING_NEW = "PENDING_NEW"  # 로컬 생성, 미전송
    NEW = "NEW"  # 브로커 접수
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    REJECTED = "REJECTED"
    # 타임아웃·네트워크 오류로 접수 여부를 알 수 없는 상태.
    # 이걸 생략하면 타임아웃 때 중복 주문이 나간다. reconciliation 대상.
    UNKNOWN = "UNKNOWN"

    def is_terminal(self) -> bool:
        """더 이상 상태가 바뀌지 않는 종료 상태인지."""
        return self in (OrderStatus.FILLED, OrderStatus.CANCELED, OrderStatus.REJECTED)

    def is_open(self) -> bool:
        """브로커에 살아있어 체결될 수 있는 상태인지."""
        return self in (OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED)


# ----------------------------------------------------------------------
# 공통 검증
# ----------------------------------------------------------------------
def _utc(ts: datetime) -> datetime:
    """clock.ensure_utc 로 위임한다.

    models 와 clock 은 서로를 필요로 한다(clock 은 Timeframe 을, models 는 tz 검증을).
    모듈 최상단에서 import 하면 순환이 되므로 호출 시점에 가져온다.
    검증 로직 자체는 clock 에 한 벌만 존재한다.
    """
    from qus.core.clock import ensure_utc

    return ensure_utc(ts)


def _require_decimal(field_name: str, value: object) -> None:
    """돈이 되는 숫자는 반드시 Decimal 이어야 한다 (CLAUDE.md 규칙 4, D-007).

    float 를 조용히 변환해주지 않는다. 변환해주면 어댑터가 float 를 넘기는 습관이
    남고, 그 오차가 주문 수량 계산까지 흘러 들어간다.
    """
    if not isinstance(value, Decimal):
        raise ValidationError(
            f"{field_name} 은 Decimal 이어야 한다: {value!r} ({type(value).__name__})"
        )


def _require_non_negative(field_name: str, value: Decimal) -> None:
    if value < 0:
        raise ValidationError(f"{field_name} 은 0 이상이어야 한다: {value}")


def _require_positive(field_name: str, value: Decimal) -> None:
    if value <= 0:
        raise ValidationError(f"{field_name} 은 0보다 커야 한다: {value}")


def _require_symbol(symbol: str) -> None:
    if not symbol or symbol != symbol.strip():
        raise ValidationError(f"symbol 이 비었거나 공백이 섞였다: {symbol!r}")


# ----------------------------------------------------------------------
# 시세
# ----------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Bar:
    """마감된(또는 진행 중인) 봉 하나.

    `ts` 는 **봉의 시작 시각**이다(마감 시각이 아니다). 이 규약이 흔들리면
    백테스트와 라이브가 한 봉씩 어긋난다.

    저장 계층의 `source` / `ingested_at` 컬럼(SPEC §4.4)은 여기 두지 않는다.
    그건 "이 봉을 어디서 받았나"라는 저장소의 관심사이지 도메인의 관심사가 아니다.
    """

    symbol: str
    ts: datetime  # UTC, 봉 시작 시각
    tf: Timeframe
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    is_final: bool = True

    def __post_init__(self) -> None:
        _require_symbol(self.symbol)
        for name in ("open", "high", "low", "close", "volume"):
            _require_decimal(name, getattr(self, name))
        for name in ("open", "high", "low", "close"):
            _require_positive(name, getattr(self, name))
        _require_non_negative("volume", self.volume)

        if self.high < self.low:
            raise ValidationError(f"high < low: {self.high} < {self.low}")
        if not (self.low <= self.open <= self.high):
            raise ValidationError(f"open 이 [low, high] 밖이다: {self.open}")
        if not (self.low <= self.close <= self.high):
            raise ValidationError(f"close 가 [low, high] 밖이다: {self.close}")

        object.__setattr__(self, "ts", _utc(self.ts))


@dataclass(frozen=True, slots=True)
class Tick:
    """체결 틱 하나. 장중 봉은 이것을 집계해서 만든다 (D-008)."""

    symbol: str
    ts: datetime  # UTC
    price: Decimal
    size: Decimal

    def __post_init__(self) -> None:
        _require_symbol(self.symbol)
        _require_decimal("price", self.price)
        _require_decimal("size", self.size)
        _require_positive("price", self.price)
        _require_non_negative("size", self.size)
        object.__setattr__(self, "ts", _utc(self.ts))


# ----------------------------------------------------------------------
# 전략 산출물
# ----------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Signal:
    """전략의 유일한 산출물.

    **전략은 주문을 내지 않는다.** Signal 만 반환하고, 수량 계산과 리스크 검사를
    거쳐 Order 가 되는 것은 엔진의 책임이다 (ARCHITECTURE §5).

    `strength` 는 판단에 쓰는 숫자라 float 다 (D-007).
    """

    symbol: str
    side: Side
    strength: float = 1.0
    reason: str = ""
    stop_price: Decimal | None = None

    def __post_init__(self) -> None:
        _require_symbol(self.symbol)
        if not 0.0 <= self.strength <= 1.0:
            raise ValidationError(f"strength 는 0.0~1.0 이어야 한다: {self.strength}")
        if self.stop_price is not None:
            _require_decimal("stop_price", self.stop_price)
            _require_positive("stop_price", self.stop_price)


# ----------------------------------------------------------------------
# 주문 / 체결 / 포지션
# ----------------------------------------------------------------------
@dataclass(slots=True)
class Order:
    """주문. 상태가 바뀌므로 frozen 이 아니다 (ARCHITECTURE §3·§7).

    `client_order_id` 는 우리가 발급하는 멱등키다. 네트워크 타임아웃 뒤
    재전송해도 중복 주문이 되지 않게 하는 유일한 장치다 (SPEC N2).
    """

    client_order_id: str
    symbol: str
    side: Side
    qty: Decimal
    type: OrderType
    created_at: datetime
    limit_price: Decimal | None = None
    status: OrderStatus = OrderStatus.PENDING_NEW
    broker_order_id: str | None = None
    filled_qty: Decimal = field(default_factory=lambda: Decimal(0))

    def __post_init__(self) -> None:
        if not self.client_order_id:
            raise ValidationError("client_order_id 가 비었다. 멱등성이 깨진다")
        _require_symbol(self.symbol)
        _require_decimal("qty", self.qty)
        _require_positive("qty", self.qty)
        _require_decimal("filled_qty", self.filled_qty)
        _require_non_negative("filled_qty", self.filled_qty)
        if self.filled_qty > self.qty:
            raise ValidationError(f"filled_qty({self.filled_qty}) > qty({self.qty})")
        if self.limit_price is not None:
            _require_decimal("limit_price", self.limit_price)
            _require_positive("limit_price", self.limit_price)
        elif self.type is OrderType.LIMIT:
            raise ValidationError("LIMIT 주문에 limit_price 가 없다")
        self.created_at = _utc(self.created_at)

    @property
    def remaining_qty(self) -> Decimal:
        return self.qty - self.filled_qty


@dataclass(frozen=True, slots=True)
class Fill:
    """체결 한 건. 사실의 기록이므로 변경되지 않는다."""

    client_order_id: str
    symbol: str
    side: Side
    qty: Decimal
    price: Decimal
    ts: datetime
    fee: Decimal = field(default_factory=lambda: Decimal(0))

    def __post_init__(self) -> None:
        _require_symbol(self.symbol)
        for name in ("qty", "price", "fee"):
            _require_decimal(name, getattr(self, name))
        _require_positive("qty", self.qty)
        _require_positive("price", self.price)
        _require_non_negative("fee", self.fee)
        object.__setattr__(self, "ts", _utc(self.ts))

    @property
    def notional(self) -> Decimal:
        """체결 금액(수수료 제외)."""
        return self.qty * self.price


@dataclass(slots=True)
class Position:
    """보유 포지션. 체결에 따라 수량·평단이 바뀌므로 frozen 이 아니다.

    공매도는 범위 밖이므로 `qty` 는 0 이상이다 (SPEC §2).
    """

    symbol: str
    qty: Decimal
    avg_price: Decimal
    opened_at: datetime

    def __post_init__(self) -> None:
        _require_symbol(self.symbol)
        _require_decimal("qty", self.qty)
        _require_decimal("avg_price", self.avg_price)
        _require_non_negative("qty", self.qty)
        _require_positive("avg_price", self.avg_price)
        self.opened_at = _utc(self.opened_at)

    def unrealized_pnl(self, mark: Decimal) -> Decimal:
        """현재가 `mark` 기준 평가손익. 반환값은 항상 Decimal 이다 (D-007)."""
        _require_decimal("mark", mark)
        return (mark - self.avg_price) * self.qty

    @property
    def is_flat(self) -> bool:
        return self.qty == 0
