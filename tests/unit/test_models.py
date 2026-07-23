"""도메인 객체 테스트.

Phase 0 DoD 중 "Decimal 정밀도, tz-aware 강제" 부분.
"""

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from qus.core.errors import NaiveDatetimeError, ValidationError
from qus.core.models import (
    Bar,
    Fill,
    Order,
    OrderStatus,
    OrderType,
    Position,
    Side,
    Signal,
    Tick,
    Timeframe,
)

TS = datetime(2026, 7, 23, 14, 30, tzinfo=UTC)
KST = timezone(timedelta(hours=9))
D = Decimal


def make_bar(**over):
    kwargs = {
        "symbol": "AAPL",
        "ts": TS,
        "tf": Timeframe.M5,
        "open": D("190.00"),
        "high": D("191.50"),
        "low": D("189.75"),
        "close": D("191.00"),
        "volume": D("12345"),
    }
    kwargs.update(over)
    return Bar(**kwargs)


# ----------------------------------------------------------------------
# tz-aware 강제
# ----------------------------------------------------------------------
def test_봉은_naive_datetime_을_거부한다():
    with pytest.raises(NaiveDatetimeError):
        make_bar(ts=datetime(2026, 7, 23, 14, 30))


def test_봉의_시각은_UTC_로_정규화된다():
    bar = make_bar(ts=datetime(2026, 7, 23, 23, 30, tzinfo=KST))
    assert bar.ts == datetime(2026, 7, 23, 14, 30, tzinfo=UTC)
    assert bar.ts.tzinfo is UTC


@pytest.mark.parametrize(
    "make",
    [
        lambda: Tick(symbol="AAPL", ts=datetime(2026, 7, 23), price=D("1"), size=D("1")),
        lambda: Fill(
            client_order_id="c1",
            symbol="AAPL",
            side=Side.BUY,
            qty=D("1"),
            price=D("1"),
            ts=datetime(2026, 7, 23),
        ),
        lambda: Position(
            symbol="AAPL", qty=D("1"), avg_price=D("1"), opened_at=datetime(2026, 7, 23)
        ),
    ],
)
def test_모든_도메인_객체가_naive_를_거부한다(make):
    with pytest.raises(NaiveDatetimeError):
        make()


# ----------------------------------------------------------------------
# Decimal 강제
# ----------------------------------------------------------------------
@pytest.mark.parametrize("bad", [190.0, "190.00", 190])
def test_가격에_Decimal_이_아닌_것을_넣으면_거부된다(bad):
    """조용히 변환해주면 어댑터가 float 를 넘기는 습관이 남는다 (D-007)."""
    with pytest.raises(ValidationError):
        make_bar(close=bad, high=D("1000"))


def test_체결_수량도_Decimal_이어야_한다():
    with pytest.raises(ValidationError):
        Fill(
            client_order_id="c1",
            symbol="AAPL",
            side=Side.BUY,
            qty=1.5,
            price=D("190"),
            ts=TS,
        )


def test_Decimal_정밀도가_보존된다():
    """float 였다면 0.1+0.2 문제가 생기는 자리."""
    fill = Fill(
        client_order_id="c1",
        symbol="AAPL",
        side=Side.BUY,
        qty=D("3"),
        price=D("190.10"),
        ts=TS,
    )
    assert fill.notional == D("570.30")
    assert str(fill.notional) == "570.30"


def test_평가손익은_Decimal_이다():
    pos = Position(symbol="AAPL", qty=D("10"), avg_price=D("190.00"), opened_at=TS)
    pnl = pos.unrealized_pnl(D("191.25"))
    assert isinstance(pnl, Decimal)
    assert pnl == D("12.50")


def test_평가손익_계산에_float_를_넣으면_거부된다():
    pos = Position(symbol="AAPL", qty=D("10"), avg_price=D("190.00"), opened_at=TS)
    with pytest.raises(ValidationError):
        pos.unrealized_pnl(191.25)


# ----------------------------------------------------------------------
# 봉 불변식
# ----------------------------------------------------------------------
def test_high_가_low_보다_작으면_거부된다():
    with pytest.raises(ValidationError):
        make_bar(high=D("100"), low=D("200"))


@pytest.mark.parametrize("field_name", ["open", "close"])
def test_시가_종가는_고저_범위_안에_있어야_한다(field_name):
    with pytest.raises(ValidationError):
        make_bar(**{field_name: D("500")})


def test_거래량_0_인_빈_봉은_허용된다():
    """거래가 없던 구간에도 봉은 존재한다. 이걸 막으면 집계가 터진다."""
    bar = make_bar(volume=D("0"))
    assert bar.volume == 0


def test_음수_가격은_거부된다():
    with pytest.raises(ValidationError):
        make_bar(low=D("-1"), open=D("-1"), close=D("-1"), high=D("-1"))


def test_빈_심볼은_거부된다():
    with pytest.raises(ValidationError):
        make_bar(symbol="")


def test_공백이_섞인_심볼은_거부된다():
    with pytest.raises(ValidationError):
        make_bar(symbol=" AAPL ")


def test_봉은_불변이다():
    bar = make_bar()
    with pytest.raises(AttributeError):
        bar.close = D("999")  # type: ignore[misc]


def test_봉은_기본적으로_마감된_것으로_본다():
    assert make_bar().is_final is True


# ----------------------------------------------------------------------
# Signal
# ----------------------------------------------------------------------
def test_신호_강도는_0에서_1_사이다():
    with pytest.raises(ValidationError):
        Signal(symbol="AAPL", side=Side.BUY, strength=1.5)


def test_손절가는_Decimal_이다():
    with pytest.raises(ValidationError):
        Signal(symbol="AAPL", side=Side.BUY, stop_price=189.0)


def test_손절가는_생략_가능하다():
    """손절 필수 여부는 리스크 계층이 판단한다 (SPEC §5 규칙 6)."""
    assert Signal(symbol="AAPL", side=Side.BUY).stop_price is None


# ----------------------------------------------------------------------
# Order
# ----------------------------------------------------------------------
def make_order(**over):
    kwargs = {
        "client_order_id": "c-1",
        "symbol": "AAPL",
        "side": Side.BUY,
        "qty": D("10"),
        "type": OrderType.LIMIT,
        "created_at": TS,
        "limit_price": D("190.00"),
    }
    kwargs.update(over)
    return Order(**kwargs)


def test_주문의_초기_상태는_PENDING_NEW_다():
    assert make_order().status is OrderStatus.PENDING_NEW


def test_멱등키가_없으면_거부된다():
    """타임아웃 재전송 때 중복 주문을 막는 유일한 장치다 (SPEC N2)."""
    with pytest.raises(ValidationError):
        make_order(client_order_id="")


def test_지정가_주문에_가격이_없으면_거부된다():
    with pytest.raises(ValidationError):
        make_order(limit_price=None)


def test_잔량_계산():
    order = make_order(qty=D("10"), filled_qty=D("3"))
    assert order.remaining_qty == D("7")


def test_체결량이_주문량을_넘으면_거부된다():
    with pytest.raises(ValidationError):
        make_order(qty=D("10"), filled_qty=D("11"))


def test_주문은_상태가_바뀔_수_있다():
    """frozen 이 아니어야 하는 이유. 접수 응답으로 상태가 갱신된다."""
    order = make_order()
    order.status = OrderStatus.NEW
    order.broker_order_id = "KIS-123"
    assert order.status is OrderStatus.NEW


def test_수량이_0_이면_거부된다():
    with pytest.raises(ValidationError):
        make_order(qty=D("0"))
