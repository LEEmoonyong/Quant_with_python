"""백테스트 결과 타입 테스트 — 재현성 지문이 핵심."""

from datetime import UTC, datetime
from decimal import Decimal

from qus.core.models import Fill, Side, Timeframe
from qus.engine.results import BacktestResult, EquityPoint, Rejection

D = Decimal
TS = datetime(2026, 7, 23, tzinfo=UTC)


def fill(day: int, qty: str, price: str, side: Side = Side.BUY) -> Fill:
    return Fill(
        client_order_id=f"c-{day}",
        symbol="AAPL",
        side=side,
        qty=D(qty),
        price=D(price),
        ts=datetime(2026, 7, day, tzinfo=UTC),
        fee=D("1.00"),
    )


def result(fills: list[Fill], final: str = "11000") -> BacktestResult:
    return BacktestResult(
        strategy="sma_cross",
        symbols=("AAPL",),
        tf=Timeframe.D1,
        start=TS,
        end=datetime(2026, 8, 1, tzinfo=UTC),
        initial_cash=D("10000"),
        final_equity=D(final),
        fills=fills,
        orders=[],
        equity_curve=[EquityPoint(ts=TS, equity=D(final), cash=D("0"))],
    )


def test_같은_체결이면_지문이_같다():
    """Phase 2 DoD: 동일 시드 2회 실행 결과가 완전 일치."""
    a = result([fill(1, "10", "190.10"), fill(2, "5", "191.20")])
    b = result([fill(1, "10", "190.10"), fill(2, "5", "191.20")])
    assert a.digest() == b.digest()


def test_체결이_하나라도_다르면_지문이_다르다():
    a = result([fill(1, "10", "190.10")])
    b = result([fill(1, "10", "190.11")])
    assert a.digest() != b.digest()


def test_체결_순서가_다르면_지문이_다르다():
    """순서가 바뀌는 것도 비결정성이다. 우연히 같은 값이 나오면 안 된다."""
    f1, f2 = fill(1, "10", "190.10"), fill(2, "5", "191.20")
    assert result([f1, f2]).digest() != result([f2, f1]).digest()


def test_수량이_같아도_수수료가_다르면_지문이_다르다():
    a = result([fill(1, "10", "190.10")])
    b_fill = Fill(
        client_order_id="c-1",
        symbol="AAPL",
        side=Side.BUY,
        qty=D("10"),
        price=D("190.10"),
        ts=datetime(2026, 7, 1, tzinfo=UTC),
        fee=D("2.00"),
    )
    assert a.digest() != result([b_fill]).digest()


def test_체결이_없어도_지문이_난다():
    assert len(result([]).digest()) == 16


def test_총수익률은_Decimal_이다():
    r = result([], final="11000")
    assert isinstance(r.total_return_pct, Decimal)
    assert r.total_return_pct == D("10")


def test_손실도_정확히_계산된다():
    assert result([], final="9500").total_return_pct == D("-5")


def test_초기자산이_0이면_0을_돌려준다():
    r = BacktestResult(
        strategy="s",
        symbols=("AAPL",),
        tf=Timeframe.D1,
        start=TS,
        end=TS,
        initial_cash=D(0),
        final_equity=D(0),
        fills=[],
        orders=[],
        equity_curve=[],
    )
    assert r.total_return_pct == D(0)


def test_거부_사유가_기록된다():
    """거부를 조용히 버리면 왜 주문이 안 나갔는지 사후에 못 밝힌다 (D-006)."""
    r = BacktestResult(
        strategy="s",
        symbols=("AAPL",),
        tf=Timeframe.D1,
        start=TS,
        end=TS,
        initial_cash=D("10000"),
        final_equity=D("10000"),
        fills=[],
        orders=[],
        equity_curve=[],
        rejections=[Rejection(ts=TS, symbol="AAPL", rule="max_position_pct", detail="25% > 20%")],
    )
    assert r.rejections[0].rule == "max_position_pct"


def test_결과는_불변이다():
    import pytest

    r = result([])
    with pytest.raises(AttributeError):
        r.final_equity = D("0")  # type: ignore[misc]
