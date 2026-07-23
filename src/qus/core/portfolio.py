"""포트폴리오 — 현금·포지션·실현손익의 단일 진실 (ARCHITECTURE §3).

체결(`Fill`)을 받아 상태를 갱신하는 것이 전부다. 브로커도 시세도 모른다.
백테스트의 `SimBroker` 든 실전의 KIS 든 결국 `Fill` 하나를 만들어 여기로 보내며,
그래서 백테스트와 실전의 손익 계산 코드가 한 벌만 존재한다.

## 평단(avg_price) 규칙

- **매수**: 체결가의 가중평균으로 갱신한다. `(기존수량×기존평단 + 체결수량×체결가) / 총수량`
- **매도**: 평단을 **바꾸지 않는다.** 매도는 실현손익을 만들 뿐 남은 주식의 원가를
  바꾸지 않는다. 매도 때 평단을 건드리면 다음 매도의 손익이 틀어진다.
- **수수료는 평단에 넣지 않는다.** 평단은 "체결가의 가중평균"이며, 수수료는 현금과
  실현손익에만 반영된다. 원가에 수수료를 섞으면 평단이 시장가격과 비교 불가능해진다.

## 실현손익(realized_pnl) 규칙

매도 시 `(체결가 - 평단) × 수량 - 수수료`, 매수 시 `-수수료`.
매수 수수료도 즉시 실현된 비용으로 잡는 이유는 아래 항등식을 지키기 위해서다:

    현금 + Σ(수량 × 평단) == 초기현금 + 누적 실현손익

이 항등식이 성립하면 "손익이 어디로 샜는지" 를 매번 추적할 수 있다.
`realized_pnl` 은 일일 실현손실 한도(SPEC §5 규칙 3) 계산의 기초다.

## 정밀도

평단 계산의 나눗셈은 `Decimal` 기본 컨텍스트(유효숫자 28자리)를 따르며 별도로
`quantize` 하지 않는다. 고정 소수점으로 깎으면 반복 매수마다 반올림 오차가
원가에 누적되기 때문이다. 표시용 반올림은 리포트 계층에서 한다.

공매도는 범위 밖이므로 수량은 항상 0 이상이다 (SPEC §2).
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from qus.core.errors import ValidationError
from qus.core.models import Fill, Position, Side

_ZERO = Decimal(0)


@dataclass(slots=True)
class Portfolio:
    """현금과 포지션. 체결에 따라 바뀌므로 frozen 이 아니다."""

    cash_usd: Decimal
    positions: dict[str, Position] = field(default_factory=dict)
    realized_pnl: Decimal = _ZERO
    """누적 실현손익. 일일 손실 한도 판단의 기초다 (SPEC §5 규칙 3)."""

    def __post_init__(self) -> None:
        _require_decimal("cash_usd", self.cash_usd)
        _require_decimal("realized_pnl", self.realized_pnl)

    # ------------------------------------------------------------------
    # 상태 변경
    # ------------------------------------------------------------------
    def apply(self, fill: Fill) -> None:
        """체결 한 건을 반영한다.

        검증에 실패하면 예외를 던지고 **아무것도 바꾸지 않는다.** 절반만 반영된
        포트폴리오는 어떤 값도 믿을 수 없게 만든다.
        """
        if fill.side is Side.BUY:
            self._apply_buy(fill)
        else:
            self._apply_sell(fill)

    def _apply_buy(self, fill: Fill) -> None:
        current = self.positions.get(fill.symbol)
        if current is None:
            new_qty = fill.qty
            new_avg = fill.price
            opened_at = fill.ts  # 첫 진입 시각을 유지한다
        else:
            new_qty = current.qty + fill.qty
            new_avg = (current.qty * current.avg_price + fill.qty * fill.price) / new_qty
            opened_at = current.opened_at

        self.positions[fill.symbol] = Position(
            symbol=fill.symbol,
            qty=new_qty,
            avg_price=new_avg,
            opened_at=opened_at,
        )
        self.cash_usd -= fill.notional + fill.fee
        self.realized_pnl -= fill.fee

    def _apply_sell(self, fill: Fill) -> None:
        current = self.positions.get(fill.symbol)
        if current is None:
            raise ValidationError(
                f"보유하지 않은 종목을 매도하려 한다: {fill.symbol} "
                f"{fill.qty}주 (공매도는 범위 밖, SPEC §2)"
            )
        if fill.qty > current.qty:
            raise ValidationError(
                f"보유 수량보다 많이 매도하려 한다: {fill.symbol} "
                f"매도 {fill.qty} > 보유 {current.qty} (공매도는 범위 밖, SPEC §2)"
            )

        # 평단은 유지한다. 매도로 바뀌는 것은 수량과 실현손익뿐이다.
        self.realized_pnl += (fill.price - current.avg_price) * fill.qty - fill.fee
        self.cash_usd += fill.notional - fill.fee

        remaining = current.qty - fill.qty
        if remaining == 0:
            # 0 수량 포지션을 남기지 않는다. StrategyContext.positions 의 규약이기도 하다.
            del self.positions[fill.symbol]
        else:
            self.positions[fill.symbol] = Position(
                symbol=current.symbol,
                qty=remaining,
                avg_price=current.avg_price,
                opened_at=current.opened_at,
            )

    # ------------------------------------------------------------------
    # 조회
    # ------------------------------------------------------------------
    def equity(self, marks: Mapping[str, Decimal]) -> Decimal:
        """현금 + 평가액. 사이징 비중 계산의 분모다.

        보유 종목의 마크가 없으면 예외다. 0 으로 채우면 자산이 조용히 줄고
        그만큼 주문 수량이 작아지는데, 그 원인을 나중에 찾기가 매우 어렵다.
        """
        total = self.cash_usd
        for symbol, position in self.positions.items():
            total += position.qty * _mark_of(symbol, marks)
        return total

    def weight_of(self, symbol: str, marks: Mapping[str, Decimal]) -> Decimal:
        """종목 비중(%). 보유 중이 아니면 0.

        **반환 타입이 `float` 가 아니라 `Decimal` 인 이유** (D-007 표에서 벗어나는 선택):
        이 값은 `RiskLimits.max_position_pct` 와 비교되고, 그 비교 하나가 주문의
        가부를 가른다. D-007 이 비중을 float 로 둔 것은 "판단에 쓰는 숫자"라서인데,
        여기서의 판단은 통계적 판단이 아니라 **돈이 나가느냐 마느냐의 경계**다.
        경계값 근처(예: 한도 20% 에 계산값 19.999999999999996)에서 float 오차가
        끼면 같은 상황에서 한 번은 통과하고 한 번은 막힌다. 그런 비결정성은
        디버깅이 거의 불가능하다. 그래서 판단 경계까지 Decimal 로 끌고 온다.
        (지표값·상관계수처럼 순수하게 분석에만 쓰는 값은 여전히 float 다.)
        """
        position = self.positions.get(symbol)
        if position is None:
            return _ZERO

        total = self.equity(marks)
        if total <= 0:
            raise ValidationError(
                f"equity 가 0 이하라 비중을 계산할 수 없다: {total} "
                "(계좌가 깨졌거나 마크가 잘못됐다)"
            )
        return position.qty * _mark_of(symbol, marks) / total * 100


def _mark_of(symbol: str, marks: Mapping[str, Decimal]) -> Decimal:
    mark = marks.get(symbol)
    if mark is None:
        raise ValidationError(f"보유 종목 {symbol} 의 mark 가 없다. 평가액을 계산할 수 없다")
    _require_decimal(f"mark[{symbol}]", mark)
    return mark


def _require_decimal(field_name: str, value: object) -> None:
    """돈이 되는 숫자는 Decimal 이어야 한다 (CLAUDE.md 규칙 4, D-007)."""
    if not isinstance(value, Decimal):
        raise ValidationError(
            f"{field_name} 은 Decimal 이어야 한다: {value!r} ({type(value).__name__})"
        )
