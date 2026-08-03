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
from datetime import date, datetime
from decimal import Decimal

from qus.core.errors import LookAheadError, StrategyError
from qus.core.models import Bar, Position
from qus.core.ports import (
    CandlestickSet,
    ChartPatternSet,
    FundamentalSet,
    IndicatorSet,
    TalibFunctionSet,
)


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

    candles: CandlestickSet | None = None
    """캔들패턴 인식기. **`None` 일 수 있다** (D-015).

    `IndicatorSet` 과 달리 numpy 짝이 없어 TA-Lib 이 설치돼 있을 때만 주입된다.
    캔들패턴을 쓰는 전략은 `require_candles()` 로 꺼내 쓴다 — 그래야 미설치일 때
    "패턴이 한 번도 안 잡히는 전략"이 아니라 명확한 실패가 된다.
    """

    talib_functions: TalibFunctionSet | None = None
    """TA-Lib 비패턴 함수 99개. **`None` 일 수 있다** (`candles` 와 같은 사정).

    numpy 짝이 없어 TA-Lib 이 설치돼 있을 때만 주입된다. 규칙 엔진의
    `kind="talib"` 피연산자와 이걸 쓰는 전략은 `require_talib()` 로 꺼낸다.
    """

    patterns: ChartPatternSet | None = None
    """차트 패턴 20종. **`None` 일 수 있지만 사정이 다르다.**

    위 둘은 TA-Lib 미설치라서 `None` 이다. 이쪽 구현은 표준 라이브러리만 쓰므로
    **언제나 주입할 수 있고**, `None` 이라면 그건 설치 문제가 아니라 **배선을
    빠뜨린 것**이다. 그래도 기본값을 `None` 으로 둔 이유는 구성 지점이 하나만
    있는 게 아니어서다 — 빠뜨렸을 때 `require_patterns()` 가 즉시 터지는 편이
    "패턴 조건이 한 번도 참이 되지 않는 전략"보다 낫다.
    """

    fundamentals: FundamentalSet | None = None
    """재무 지표(PER·EPS). **`None` 일 수 있다** — `FMP_API_KEY` 가 없으면 그렇다.

    `candles` 와 같은 성격의 선택 포트다. 재무 조건을 쓰는 전략만
    `require_fundamentals()` 로 꺼내며, 없으면 시끄럽게 실패한다.
    """

    def position_of(self, symbol: str) -> Position | None:
        """보유 중이 아니면 None."""
        return self.positions.get(symbol)

    def require_candles(self) -> CandlestickSet:
        """캔들패턴 인식기를 꺼낸다. 없으면 **시끄럽게 실패한다.**

        `None` 을 그대로 흘려보내면 전략이 조용히 신호를 내지 않는 상태가 되고,
        전략이 틀린 건지 라이브러리가 없는 건지 구분할 수 없다 (D-015).
        """
        if self.candles is None:
            raise StrategyError(
                "이 전략은 캔들패턴이 필요하다. TA-Lib 이 없어 CandlestickSet 이 "
                "주입되지 않았다 — `uv sync --extra talib` 로 설치할 것 (D-015)"
            )
        return self.candles

    def require_talib(self) -> TalibFunctionSet:
        """TA-Lib 함수 집합을 꺼낸다. 없으면 **시끄럽게 실패한다.**

        `require_candles()` 와 같은 이유다: `None` 을 흘려보내면 전략이 조용히
        신호를 내지 않는 상태가 되고, 전략이 틀린 건지 라이브러리가 없는 건지
        구분할 수 없다.
        """
        if self.talib_functions is None:
            raise StrategyError(
                "이 전략은 TA-Lib 함수가 필요하다. TalibFunctionSet 이 주입되지 "
                "않았다 — `uv sync --extra talib` 로 설치할 것"
            )
        return self.talib_functions

    def require_patterns(self) -> ChartPatternSet:
        """차트 패턴 인식기를 꺼낸다. 없으면 **시끄럽게 실패한다.**

        위 둘과 달리 "설치하라"는 안내를 하지 않는다 — 설치할 것이 없기 때문이다.
        이 예외가 보인다면 그 실행 경로가 `patterns=` 를 넘기지 않은 것이다.
        """
        if self.patterns is None:
            raise StrategyError(
                "이 전략은 차트 패턴이 필요한데 ChartPatternSet 이 주입되지 않았다. "
                "설치 문제가 아니라 배선 누락이다 — StrategyContext 를 만드는 곳에서 "
                "patterns= 를 넘길 것"
            )
        return self.patterns

    def require_fundamentals(self) -> FundamentalSet:
        """재무 지표를 꺼낸다. 없으면 **시끄럽게 실패한다.**

        조용히 NaN 을 흘리면 "PER 조건이 한 번도 참이 되지 않는 전략"이 되고,
        전략이 틀린 건지 키가 없는 건지 구분할 수 없다.
        """
        if self.fundamentals is None:
            raise StrategyError(
                "이 전략은 재무 지표(PER/EPS)가 필요한데 FundamentalSet 이 주입되지 "
                "않았다 — `.env` 에 FMP_API_KEY 를 넣을 것"
            )
        return self.fundamentals

    def days(self) -> list[date]:
        """봉의 날짜(UTC 기준). 재무 지표가 "그 시점 실적"을 고르는 근거다."""
        return [bar.ts.date() for bar in self.history]

    def closes(self) -> list[Decimal]:
        """종가 배열. `indicators` 에 그대로 넘기는 용도.

        `IndicatorSet` 이 `Sequence[Decimal]` 을 받으므로 여기서 float 로 바꾸지
        않는다. 변환은 지표 구현체 안에서만 일어난다 (D-007).
        """
        return [bar.close for bar in self.history]

    def opens(self) -> list[Decimal]:
        """시가 배열. 캔들패턴 입력용."""
        return [bar.open for bar in self.history]

    def highs(self) -> list[Decimal]:
        """고가 배열. `atr`/`stoch`/`adx` 입력용."""
        return [bar.high for bar in self.history]

    def lows(self) -> list[Decimal]:
        """저가 배열. `atr`/`stoch`/`adx` 입력용."""
        return [bar.low for bar in self.history]

    def volumes(self) -> list[Decimal]:
        """거래량 배열. `OBV`/`MFI`/`AD` 같은 TA-Lib 거래량 함수 입력용."""
        return [bar.volume for bar in self.history]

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
