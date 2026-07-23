"""전략에 주어지는 읽기 전용 뷰.

`Strategy.on_bar(bar, ctx)` 의 `ctx` 다. 전략이 볼 수 있는 것의 **전부**이며,
여기 없는 것은 전략이 알 수 없다.

## 왜 이렇게 좁은가

전략은 자기가 백테스트 중인지 실전 중인지 몰라야 한다 (ARCHITECTURE §1).
그래서 브로커도, 피드도, 저장소도 여기에 없다. 전략은 `Signal` 만 반환하고
주문 변환은 sizing + RiskManager + Engine 의 책임이다 (ARCHITECTURE §5).

## look-ahead 차단

`history` 는 **현재 봉까지만** 담는다. 미래 봉은 애초에 담기지 않으므로
전략이 실수로든 고의로든 미래를 볼 수 없다. "테스트로 확인한다"가 아니라
자료구조로 막는 것이다 — 테스트는 언젠가 뚫리지만 없는 데이터는 볼 수 없다.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from qus.core.errors import LookAheadError
from qus.core.models import Bar, Position
from qus.core.ports import IndicatorSet


@dataclass(frozen=True, slots=True)
class StrategyContext:
    """전략이 판단에 쓸 수 있는 모든 것."""

    now: datetime
    """현재 시각(UTC). 백테스트에서는 봉 마감 시각, 라이브에서는 실제 시각."""

    history: Sequence[Bar]
    """워밍업 포함, **현재 봉까지만**. ts 오름차순. 미래 봉은 들어있지 않다."""

    positions: Mapping[str, Position]
    """심볼 → 보유 포지션. 없는 심볼은 키가 없다(0 수량 포지션을 만들지 않는다)."""

    equity_usd: Decimal
    """현금 + 평가액. 사이징 비중 계산의 분모다."""

    cash_usd: Decimal

    indicators: IndicatorSet
    """지표 구현체. numpy / TA-Lib 중 어느 쪽인지 전략은 모른다 (D-010)."""

    params: Mapping[str, object]
    """전략 파라미터 (`config/strategies/{name}.yaml`).

    값 타입이 파라미터마다 달라 `object` 다. 전략이 꺼내 쓸 때 변환한다.
    코드에 숫자 상수를 박지 않기 위한 통로다 (ARCHITECTURE §11).
    """

    def position_of(self, symbol: str) -> Position | None:
        """보유 중이 아니면 None."""
        return self.positions.get(symbol)

    def closes(self) -> list[Decimal]:
        """종가 배열. `indicators` 에 그대로 넘기는 용도.

        `IndicatorSet` 이 `Sequence[Decimal]` 을 받으므로 여기서 float 로 바꾸지
        않는다. 변환은 지표 구현체 안에서만 일어난다 (D-007).
        """
        return [bar.close for bar in self.history]

    def bars_since(self, ts: datetime) -> list[Bar]:
        """`ts` 이후(포함) 봉들.

        `ts` 가 현재 시각보다 뒤면 `LookAheadError` 다. 빈 리스트를 돌려주면
        "그 구간에 거래가 없었다"와 구별되지 않아 버그가 조용히 숨는다.
        """
        if ts > self.now:
            raise LookAheadError(
                f"미래 구간을 요청했다: ts={ts.isoformat()} > now={self.now.isoformat()}"
            )
        return [bar for bar in self.history if bar.ts >= ts]

    @property
    def current_bar(self) -> Bar | None:
        """가장 최근(현재) 봉. 워밍업이 비어 있으면 None."""
        return self.history[-1] if self.history else None
