"""사이징 테스트.

핵심 검사는 셋이다: 결과가 **항상 Decimal**, 반올림은 **항상 내림**,
자산이 모자라면 **0**.
"""

from decimal import Decimal

import pytest

from qus.core.errors import ValidationError
from qus.core.sizing import notional, size_by_weight

D = Decimal


# ----------------------------------------------------------------------
# 기본 계산
# ----------------------------------------------------------------------
def test_비중_곱하기_자산_나누기_가격():
    # 10% × 100,000 = 10,000 / 200 = 50주
    assert size_by_weight(D("10"), D("100000"), D("200")) == D("50")


def test_비중_100_이면_전액():
    assert size_by_weight(D("100"), D("10000"), D("100")) == D("100")


def test_비중_0_이면_0주():
    assert size_by_weight(D("0"), D("100000"), D("200")) == D("0")


def test_lot_단위로_내림한다():
    # 10% × 100,000 = 10,000 / 300 = 33.33... → 33주
    assert size_by_weight(D("10"), D("100000"), D("300")) == D("33")


def test_올림하지_않는다_한도를_넘기지_않기_위해():
    """33.99 주는 34주가 아니라 33주다. 올리면 목표 비중을 넘는다."""
    # 10% × 101,970 = 10,197 / 300 = 33.99
    assert size_by_weight(D("10"), D("101970"), D("300")) == D("33")


def test_lot_이_10_이면_10주_단위로_내림한다():
    # 10% × 100,000 = 10,000 / 100 = 100주 → lot 30 → 90주
    assert size_by_weight(D("10"), D("100000"), D("100"), lot=D("30")) == D("90")


def test_소수_lot_을_지원한다():
    # 10% × 1,000 = 100 / 300 = 0.3333... → 0.1 단위 내림 → 0.3
    qty = size_by_weight(D("10"), D("1000"), D("300"), lot=D("0.1"))
    assert qty == D("0.3")
    assert qty.as_tuple().exponent == -1  # quantize 로 정밀도가 고정된다


def test_딱_떨어지는_경계에서_한_주_깎이지_않는다():
    """부동소수 오차로 50.0 이 49.999 가 되면 한 주가 사라진다."""
    assert size_by_weight(D("33.33"), D("100000"), D("1")) == D("33330")
    assert size_by_weight(D("1"), D("30000"), D("3")) == D("100")


# ----------------------------------------------------------------------
# 0 주 케이스
# ----------------------------------------------------------------------
def test_자산이_작아_1주도_못_사면_0():
    # 1% × 10,000 = 100 < 주가 500
    assert size_by_weight(D("1"), D("10000"), D("500")) == D("0")


def test_lot_에_못_미치면_0():
    # 100주는 살 수 있지만 lot 이 1000 이면 한 lot 도 못 산다
    assert size_by_weight(D("100"), D("10000"), D("100"), lot=D("1000")) == D("0")


def test_자산이_0_이면_0주():
    assert size_by_weight(D("50"), D("0"), D("100")) == D("0")


def test_자산이_음수면_0주():
    """계좌가 깨진 상태에서 음수 수량을 만들어 공매도로 넘어가지 않게 한다."""
    assert size_by_weight(D("50"), D("-1000"), D("100")) == D("0")


# ----------------------------------------------------------------------
# 타입 / 검증
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("pct", "equity", "price"),
    [
        (D("10"), D("100000"), D("200")),
        (D("0.5"), D("12345.67"), D("189.32")),
        (D("100"), D("1"), D("0.01")),
        (D("3"), D("7"), D("11")),
    ],
)
def test_결과는_항상_Decimal_이다(pct, equity, price):
    qty = size_by_weight(pct, equity, price)
    assert isinstance(qty, Decimal)
    assert not isinstance(qty, float)


def test_notional_은_Decimal_이다():
    n = notional(D("3"), D("0.1"))
    assert isinstance(n, Decimal)
    assert n == D("0.3")  # float 이면 0.30000000000000004


def test_notional_은_수량_0_에_0_을_돌려준다():
    assert notional(D("0"), D("100")) == D("0")


def test_음수_비중은_예외():
    """공매도는 범위 밖이다 (SPEC §2)."""
    with pytest.raises(ValidationError, match="target_weight_pct"):
        size_by_weight(D("-10"), D("100000"), D("200"))


def test_가격이_0_이하면_예외():
    for price in (D("0"), D("-1")):
        with pytest.raises(ValidationError, match="price"):
            size_by_weight(D("10"), D("100000"), price)


def test_lot_이_0_이하면_예외():
    with pytest.raises(ValidationError, match="lot"):
        size_by_weight(D("10"), D("100000"), D("200"), lot=D("0"))


@pytest.mark.parametrize("bad", [10.0, 10, "10"])
def test_float_나_str_인자는_예외(bad):
    with pytest.raises(ValidationError):
        size_by_weight(bad, D("100000"), D("200"))
    with pytest.raises(ValidationError):
        size_by_weight(D("10"), bad, D("200"))
    with pytest.raises(ValidationError):
        size_by_weight(D("10"), D("100000"), bad)


def test_notional_도_Decimal_만_받는다():
    with pytest.raises(ValidationError):
        notional(3.0, D("100"))  # type: ignore[arg-type]


def test_비중이_100_을_넘어도_거부하지_않는다():
    """총 노출 한도(SPEC §5 규칙 2)는 RiskManager 의 몫이다.

    사이징은 계산만 하고, 한도 위반은 다음 단계에서 시끄럽게 거부된다 (D-006).
    """
    assert size_by_weight(D("200"), D("10000"), D("100")) == D("200")


def test_사이징_결과가_주문_금액_한도를_넘을_수_있다():
    """D-006: 넘는 걸 여기서 깎지 않는다. 깎으면 사이징 버그가 조용히 통과한다."""
    qty = size_by_weight(D("100"), D("1000000"), D("100"))
    assert notional(qty, D("100")) == D("1000000")  # 한도 1,000 을 한참 넘지만 그대로 반환
