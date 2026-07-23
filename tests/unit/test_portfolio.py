"""Portfolio 테스트.

평단 계산과 실현손익은 손으로 계산한 값과 직접 비교한다.
"틀렸는데 통과하는" 테스트를 만들지 않기 위해, 기대값을 코드와 같은 식으로
계산하지 않고 숫자 리터럴로 박아 둔다.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from qus.core.errors import ValidationError
from qus.core.models import Fill, Side
from qus.core.portfolio import Portfolio

TS = datetime(2026, 7, 23, 14, 30, tzinfo=UTC)
D = Decimal


def fill(
    side: Side,
    qty: str,
    price: str,
    fee: str = "0",
    symbol: str = "AAPL",
    minutes: int = 0,
) -> Fill:
    return Fill(
        client_order_id=f"coid-{symbol}-{minutes}-{side}",
        symbol=symbol,
        side=side,
        qty=D(qty),
        price=D(price),
        ts=TS + timedelta(minutes=minutes),
        fee=D(fee),
    )


# ----------------------------------------------------------------------
# 평단
# ----------------------------------------------------------------------
def test_매수_2회_후_평단이_가중평균이다():
    # 10주 @100 + 5주 @130 = 원가 1650 / 15주 = 110
    pf = Portfolio(cash_usd=D("100000"))
    pf.apply(fill(Side.BUY, "10", "100.00"))
    pf.apply(fill(Side.BUY, "5", "130.00", minutes=1))

    pos = pf.positions["AAPL"]
    assert pos.qty == D("15")
    assert pos.avg_price == D("110")


def test_평단은_수수료를_포함하지_않는다():
    """수수료는 현금과 실현손익에만 반영된다. 평단은 체결가의 가중평균이다."""
    pf = Portfolio(cash_usd=D("100000"))
    pf.apply(fill(Side.BUY, "10", "100.00", fee="25.00"))

    assert pf.positions["AAPL"].avg_price == D("100.00")
    assert pf.cash_usd == D("98975.00")


def test_부분_매도_후_평단이_유지되고_수량만_준다():
    pf = Portfolio(cash_usd=D("100000"))
    pf.apply(fill(Side.BUY, "10", "100.00"))
    pf.apply(fill(Side.BUY, "5", "130.00", minutes=1))
    pf.apply(fill(Side.SELL, "6", "140.00", minutes=2))

    pos = pf.positions["AAPL"]
    assert pos.qty == D("9")
    assert pos.avg_price == D("110")  # 매도는 평단을 바꾸지 않는다


def test_재매수하면_유지된_평단을_기준으로_가중평균이_다시_계산된다():
    # 10주 @100 → 6주 매도(평단 100 유지) → 4주 남음
    # 4주 @100 + 6주 @150 = 원가 400+900=1300 / 10주 = 130
    pf = Portfolio(cash_usd=D("100000"))
    pf.apply(fill(Side.BUY, "10", "100.00"))
    pf.apply(fill(Side.SELL, "6", "200.00", minutes=1))
    pf.apply(fill(Side.BUY, "6", "150.00", minutes=2))

    assert pf.positions["AAPL"].avg_price == D("130")


def test_전량_매도하면_포지션이_dict_에서_사라진다():
    pf = Portfolio(cash_usd=D("100000"))
    pf.apply(fill(Side.BUY, "10", "100.00"))
    pf.apply(fill(Side.SELL, "10", "120.00", minutes=1))

    assert "AAPL" not in pf.positions
    assert pf.positions == {}


def test_보유보다_많이_매도하면_예외():
    pf = Portfolio(cash_usd=D("100000"))
    pf.apply(fill(Side.BUY, "10", "100.00"))

    with pytest.raises(ValidationError, match="보유 수량"):
        pf.apply(fill(Side.SELL, "11", "120.00", minutes=1))

    # 실패한 체결은 아무것도 바꾸지 않는다
    assert pf.positions["AAPL"].qty == D("10")


def test_보유하지_않은_종목_매도는_예외():
    """공매도는 범위 밖이다 (SPEC §2)."""
    pf = Portfolio(cash_usd=D("100000"))

    with pytest.raises(ValidationError, match="보유하지 않은"):
        pf.apply(fill(Side.SELL, "1", "120.00"))


def test_종목별로_평단이_분리된다():
    pf = Portfolio(cash_usd=D("100000"))
    pf.apply(fill(Side.BUY, "10", "100.00", symbol="AAPL"))
    pf.apply(fill(Side.BUY, "10", "300.00", symbol="MSFT", minutes=1))

    assert pf.positions["AAPL"].avg_price == D("100.00")
    assert pf.positions["MSFT"].avg_price == D("300.00")


def test_포지션의_opened_at_은_첫_진입_시각이다():
    pf = Portfolio(cash_usd=D("100000"))
    pf.apply(fill(Side.BUY, "10", "100.00"))
    pf.apply(fill(Side.BUY, "10", "110.00", minutes=5))

    assert pf.positions["AAPL"].opened_at == TS


# ----------------------------------------------------------------------
# 현금 / 실현손익
# ----------------------------------------------------------------------
def test_수수료가_현금에서_정확히_빠진다():
    pf = Portfolio(cash_usd=D("100000"))
    pf.apply(fill(Side.BUY, "10", "100.00", fee="1.00"))
    assert pf.cash_usd == D("98999.00")  # 100000 - 1000 - 1

    pf.apply(fill(Side.SELL, "10", "120.00", fee="1.20", minutes=1))
    assert pf.cash_usd == D("100197.80")  # 98999 + 1200 - 1.20


def test_실현손익_누적이_맞다():
    """손으로 계산한 전체 시나리오.

    매수 10@100 fee 1     → 실현 -1        (누적 -1)
    매수  5@130 fee 0.5   → 실현 -0.5      (누적 -1.5)      평단 110
    매도  6@140 fee 0.6   → (140-110)*6 - 0.6 = 179.4  (누적 177.9)
    매도  9@90  fee 0.9   → (90-110)*9  - 0.9 = -180.9 (누적 -3.0)
    """
    pf = Portfolio(cash_usd=D("100000"))
    pf.apply(fill(Side.BUY, "10", "100.00", fee="1.00"))
    assert pf.realized_pnl == D("-1.00")

    pf.apply(fill(Side.BUY, "5", "130.00", fee="0.50", minutes=1))
    assert pf.realized_pnl == D("-1.50")

    pf.apply(fill(Side.SELL, "6", "140.00", fee="0.60", minutes=2))
    assert pf.realized_pnl == D("177.90")

    pf.apply(fill(Side.SELL, "9", "90.00", fee="0.90", minutes=3))
    assert pf.realized_pnl == D("-3.00")

    # 전량 청산 후에는 현금만 남고, 초기현금 + 실현손익 과 정확히 같아야 한다
    assert pf.positions == {}
    assert pf.cash_usd == D("99997.00")
    assert pf.cash_usd == D("100000") + pf.realized_pnl


def test_실현손익은_매도_시점_평단_기준이다():
    pf = Portfolio(cash_usd=D("100000"))
    pf.apply(fill(Side.BUY, "10", "100.00"))
    pf.apply(fill(Side.BUY, "10", "120.00", minutes=1))  # 평단 110
    pf.apply(fill(Side.SELL, "5", "115.00", minutes=2))

    assert pf.realized_pnl == D("25")  # (115-110)*5


# ----------------------------------------------------------------------
# equity / weight_of
# ----------------------------------------------------------------------
def test_equity_는_현금_더하기_평가액이다():
    pf = Portfolio(cash_usd=D("100000"))
    pf.apply(fill(Side.BUY, "10", "100.00"))  # 현금 99000
    assert pf.equity({"AAPL": D("120.00")}) == D("100200.00")  # 99000 + 1200


def test_equity_는_포지션이_없으면_현금과_같다():
    pf = Portfolio(cash_usd=D("100000"))
    assert pf.equity({}) == D("100000")


def test_equity_는_마크가_없으면_예외():
    """0 으로 채우면 자산이 조용히 줄어들고 사이징이 그만큼 작아진다."""
    pf = Portfolio(cash_usd=D("100000"))
    pf.apply(fill(Side.BUY, "10", "100.00"))

    with pytest.raises(ValidationError, match="mark"):
        pf.equity({})


def test_equity_마크는_Decimal_이어야_한다():
    pf = Portfolio(cash_usd=D("100000"))
    pf.apply(fill(Side.BUY, "10", "100.00"))

    with pytest.raises(ValidationError):
        pf.equity({"AAPL": 120.0})  # type: ignore[dict-item]


def test_weight_of_는_퍼센트를_돌려준다():
    pf = Portfolio(cash_usd=D("10000"))
    pf.apply(fill(Side.BUY, "10", "100.00"))  # 현금 9000
    # 현금 9000 + 평가액 1000(마크 100) = equity 10000 → 비중 10%
    assert pf.weight_of("AAPL", {"AAPL": D("100.00")}) == D("10")
    # 마크 200 → 평가액 2000, equity 11000 → 2000/11000*100 = 18.18...%
    assert pf.weight_of("AAPL", {"AAPL": D("200.00")}).quantize(D("0.0001")) == D("18.1818")


def test_weight_of_는_float_오차_없이_계산된다():
    """float 로 계산하면 3 * 0.1 = 0.30000000000000004 가 되어 비중이 흔들린다."""
    pf = Portfolio(cash_usd=D("1.0"))
    pf.apply(fill(Side.BUY, "3", "0.1"))  # 현금 0.7, 평가액 0.3 → equity 1.0
    marks = {"AAPL": D("0.1")}

    assert pf.equity(marks) == D("1.0")
    assert pf.weight_of("AAPL", marks) == D("30")


def test_weight_of_반환값은_Decimal_이다():
    """max_position_pct 비교에 쓰이는 값이므로 float 이 섞이면 안 된다."""
    pf = Portfolio(cash_usd=D("10000"))
    pf.apply(fill(Side.BUY, "10", "100.00"))

    w = pf.weight_of("AAPL", {"AAPL": D("120.00")})
    assert isinstance(w, Decimal)
    assert not isinstance(w, float)


def test_weight_of_는_보유하지_않은_종목에_0_을_돌려준다():
    pf = Portfolio(cash_usd=D("10000"))
    assert pf.weight_of("AAPL", {}) == D("0")


def test_weight_of_는_equity_가_0_이하면_예외():
    """0 으로 나눈 값을 돌려주거나 0% 라고 답하면 한도 검사가 전부 통과해버린다."""
    pf = Portfolio(cash_usd=D("100"))
    pf.apply(fill(Side.BUY, "10", "10.00"))  # 현금 0

    with pytest.raises(ValidationError, match="equity"):
        pf.weight_of("AAPL", {"AAPL": D("0")})


def test_현금과_실현손익은_Decimal_이다():
    pf = Portfolio(cash_usd=D("10000"))
    pf.apply(fill(Side.BUY, "10", "100.00", fee="1.00"))
    pf.apply(fill(Side.SELL, "10", "101.00", fee="1.00", minutes=1))

    for value in (pf.cash_usd, pf.realized_pnl, pf.equity({})):
        assert isinstance(value, Decimal)
        assert not isinstance(value, float)


def test_초기값은_현금만_주면_된다():
    pf = Portfolio(cash_usd=D("500"))
    assert pf.positions == {}
    assert pf.realized_pnl == D("0")


def test_초기_현금은_Decimal_이어야_한다():
    with pytest.raises(ValidationError):
        Portfolio(cash_usd=500.0)  # type: ignore[arg-type]
