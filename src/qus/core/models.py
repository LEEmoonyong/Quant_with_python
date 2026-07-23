"""도메인 모델.

가격·수량은 전부 `Decimal` 이고, 모든 시각은 tz-aware UTC 다 (CLAUDE.md 규칙 3·4).
지표값·비중처럼 "판단에 쓰는 숫자"만 `float` 를 쓴다 (D-007).
"""

from enum import StrEnum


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
