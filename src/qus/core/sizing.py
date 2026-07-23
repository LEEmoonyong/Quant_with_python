"""사이징 — 신호를 주문 수량으로 바꾼다 (ARCHITECTURE §12, D-007).

D-007 이 정한 **두 번째 Decimal 경계**가 여기다. 비중·자산·가격이 들어와
수량이 나오며, 나가는 값은 언제나 `Decimal` 이고 `quantize` 로 정밀도가 고정된다.
(첫 번째 경계는 `src/qus/adapters/indicators/` 진입부의 Decimal → float 변환이다.)

## 반올림은 항상 내림이다

`lot` 단위로 **내림**한다. 올림하면 목표 비중을 넘는 수량이 나오고, 그건 곧
`max_position_pct` 를 스스로 어기는 주문이다. 한 주 덜 사는 것은 기회비용이지만
한 주 더 사는 것은 한도 위반이다. 둘의 무게가 다르다.

## 여기서 하지 않는 것

`max_order_notional_usd` (SPEC §5 규칙 8) 검사를 **하지 않는다.** 사이징 결과가
그 한도를 넘을 수 있으며, 넘었을 때의 처리는 `RiskManager`(Phase 3)의 몫이다.
D-006 이 정한 대로 **축소가 아니라 거부**다. 여기서 한도에 맞춰 조용히 깎으면
사이징 버그로 10,000주가 계산돼도 아무도 모르고 지나간다. 시끄럽게 실패해야 한다.
총 노출·종목당 비중 한도도 마찬가지로 이 모듈의 관심사가 아니다.
"""

from decimal import ROUND_FLOOR, Decimal

from qus.core.errors import ValidationError

_ZERO = Decimal(0)
_HUNDRED = Decimal(100)


def size_by_weight(
    target_weight_pct: Decimal,
    equity: Decimal,
    price: Decimal,
    *,
    lot: Decimal = Decimal(1),
) -> Decimal:
    """목표 비중(%) → 주문 수량.

    `equity × target_weight_pct / 100 / price` 를 `lot` 단위로 내림한다.

    Args:
        target_weight_pct: 목표 비중(%). 0 이상. 100 초과도 계산은 하며,
            한도 위반 여부는 `RiskManager` 가 판단한다 (D-006).
        equity: 현금 + 평가액 (`Portfolio.equity`).
        price: 기준 가격. 봉 종가나 호가에서 온 `Decimal` 이어야 하며,
            지표값(float)을 변환해 넣지 않는다 (D-007).
        lot: 최소 주문 단위. 미국 주식은 1주가 기본이고, 소수점 주식을 다루면
            `Decimal("0.001")` 같은 값을 준다.

    Returns:
        항상 `Decimal`. 한 lot 도 살 수 없으면(자산이 작거나 가격이 높으면)
        `Decimal(0)` 이다. **0 은 오류가 아니라 "이번엔 주문하지 않는다"** 이며,
        호출부는 0 을 확인해 주문 생성을 건너뛴다. 예외로 만들지 않는 이유는
        소액 계좌에서 정상적으로 자주 발생하는 상황이기 때문이다.

    Raises:
        ValidationError: 인자가 Decimal 이 아니거나, 비중이 음수거나,
            가격·lot 이 0 이하일 때.
    """
    _require_decimal("target_weight_pct", target_weight_pct)
    _require_decimal("equity", equity)
    _require_decimal("price", price)
    _require_decimal("lot", lot)

    if target_weight_pct < 0:
        raise ValidationError(
            f"target_weight_pct 는 0 이상이어야 한다: {target_weight_pct} (공매도는 범위 밖)"
        )
    if price <= 0:
        raise ValidationError(f"price 는 0보다 커야 한다: {price}")
    if lot <= 0:
        raise ValidationError(f"lot 은 0보다 커야 한다: {lot}")

    if equity <= 0 or target_weight_pct == 0:
        # 자산이 없거나 목표 비중이 0 이면 주문하지 않는다.
        # 음수 자산에서 음수 수량이 나와 공매도로 넘어가는 경로를 여기서 끊는다.
        return _ZERO.quantize(_quantum(lot))

    # 나눗셈을 한 번만 하려고 분모를 합쳐 둔다. 두 번 나누면 그때마다
    # 유효숫자 28자리로 반올림되어 경계에서 한 주가 어긋날 수 있다.
    raw_qty = (equity * target_weight_pct) / (price * _HUNDRED)

    lots = (raw_qty / lot).to_integral_value(rounding=ROUND_FLOOR)
    return (lots * lot).quantize(_quantum(lot))


def notional(qty: Decimal, price: Decimal) -> Decimal:
    """주문 금액 = 수량 × 가격 (수수료 제외).

    `max_order_notional_usd` 비교에 쓰이는 값이지만, **비교와 거부는 여기서 하지
    않는다** (D-006). 이 함수는 금액을 계산할 뿐이다.
    """
    _require_decimal("qty", qty)
    _require_decimal("price", price)
    if qty < 0:
        raise ValidationError(f"qty 는 0 이상이어야 한다: {qty}")
    if price < 0:
        raise ValidationError(f"price 는 0 이상이어야 한다: {price}")
    return qty * price


def _quantum(lot: Decimal) -> Decimal:
    """결과 수량의 정밀도. lot 이 정수면 정수 자리, 소수면 lot 의 소수 자리에 맞춘다.

    `lot.as_tuple().exponent` 를 직접 쓰지 않는 이유는 그 값이 NaN/Infinity 에서
    문자열이 되어 타입이 int 로 좁혀지지 않기 때문이다.
    """
    return Decimal(1) if lot == lot.to_integral_value() else lot


def _require_decimal(field_name: str, value: object) -> None:
    """돈이 되는 숫자는 Decimal 이어야 한다 (CLAUDE.md 규칙 4, D-007).

    float 를 조용히 변환해주지 않는다. 변환해주면 어댑터가 float 를 넘기는 습관이
    남고, 그 오차가 주문 수량까지 흘러 들어간다.
    """
    if not isinstance(value, Decimal):
        raise ValidationError(
            f"{field_name} 은 Decimal 이어야 한다: {value!r} ({type(value).__name__})"
        )
    if not value.is_finite():
        # NaN/Infinity 는 아래 비교 연산에서 InvalidOperation 을 던져 도메인 밖 예외로
        # 새어 나간다. 여기서 도메인 예외로 바꿔 잡는다.
        raise ValidationError(f"{field_name} 이 유한한 수가 아니다: {value}")
