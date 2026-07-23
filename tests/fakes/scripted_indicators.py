"""전략 테스트용 가짜 `IndicatorSet`.

실제 지표 구현(`src/qus/adapters/indicators/`)에 의존하지 않는다. 전략 테스트가
검증하는 것은 "지표값이 이렇게 움직일 때 어떤 신호를 내는가"이지 지표 계산의
정확성이 아니다.

값은 **미리 정해둔 시계열에서 잘라서** 돌려준다. `values` 의 길이가 곧 "지금
몇 번째 봉인가"이므로, 봉이 하나씩 늘어나는 상황을 그대로 재현할 수 있다.
"""

from collections.abc import Sequence
from decimal import Decimal

NAN = float("nan")


class ScriptedIndicators:
    """period → 값 시계열 을 미리 정해두는 가짜 지표."""

    def __init__(
        self,
        sma: dict[int, Sequence[float]] | None = None,
        rsi: dict[int, Sequence[float]] | None = None,
        atr: dict[int, Sequence[float]] | None = None,
    ) -> None:
        self._sma = sma or {}
        self._rsi = rsi or {}
        self._atr = atr or {}
        self.calls: list[tuple[str, int, int]] = []  # (지표, period, 입력 길이)

    # -- IndicatorSet -------------------------------------------------
    def sma(self, values, period):  # noqa: ANN001, ANN201
        return self._take("sma", self._sma, period, len(values))

    def ema(self, values, period):  # noqa: ANN001, ANN201
        return self._take("ema", self._sma, period, len(values))

    def rsi(self, values, period):  # noqa: ANN001, ANN201
        return self._take("rsi", self._rsi, period, len(values))

    def atr(self, high, low, close, period):  # noqa: ANN001, ANN201
        return self._take("atr", self._atr, period, len(close))

    def macd(self, values, fast, slow, signal):  # noqa: ANN001, ANN201
        raise NotImplementedError

    # -- 내부 ----------------------------------------------------------
    def _take(
        self,
        kind: str,
        table: dict[int, Sequence[float]],
        period: int,
        n: int,
    ) -> list[float]:
        self.calls.append((kind, period, n))
        if period not in table:
            raise AssertionError(f"{kind}({period}) 시계열이 준비되어 있지 않다")
        series = table[period]
        assert n <= len(series), f"{kind}({period}) 시계열이 {n}개 봉을 감당하지 못한다"
        return list(series[:n])


def sma_pair(prev: float, cur: float, n: int) -> list[float]:
    """앞은 NaN(워밍업), 마지막 두 값만 의미가 있는 시계열."""
    if n < 2:
        return [NAN] * n
    return [NAN] * (n - 2) + [prev, cur]


def closes_of(n: int) -> list[Decimal]:
    return [Decimal("100")] * n
