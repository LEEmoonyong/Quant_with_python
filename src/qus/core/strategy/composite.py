"""여러 전략을 하나로 묶는다 — 그룹이 전략 여러 개를 돌리기 위한 계층.

엔진은 `Strategy` 하나만 받는다. 그룹에 전략을 여러 개 넣으려면 그것들을 하나처럼
보이게 만들어야 하고, 그게 이 클래스다.

## ★ 왜 신호를 합쳐야 하는가 ★

전략 둘이 같은 봉에서 같은 종목에 BUY 를 내면, 플래너는 **주문을 두 개** 만든다
(멱등키의 `seq` 가 다르므로 중복으로 걸러지지도 않는다). 그러면 의도한 비중의
두 배가 들어간다. 그래서 이 클래스는 **종목당 최대 하나의 신호**만 내보낸다.

## 충돌 규칙: 청산이 이긴다

같은 종목에 한 전략은 BUY, 다른 전략은 SELL 을 내면 **SELL 을 택한다.**
`RuleStrategy` 가 자기 안에서 쓰는 것과 같은 규칙이다:

- 보유 중이 아니면 플래너가 `no_position` 으로 거부하므로 손해가 없다
- 보유 중이면 청산 신호를 놓치지 않는 편이 안전하다

같은 방향이 여러 개면 **먼저 등록된 전략**의 것을 쓴다. 순서가 결과를 정하므로
`strategies` 의 순서는 그룹 설정의 순서 그대로 유지된다(결정적이어야 재현된다).
"""

from collections.abc import Mapping, Sequence
from typing import ClassVar

from qus.core.errors import StrategyError
from qus.core.models import Bar, Fill, Side, Signal, Timeframe
from qus.core.strategy.base import ParamSpec, Strategy
from qus.core.strategy.context import StrategyContext


class CompositeStrategy(Strategy):
    """전략 여러 개를 순서대로 돌리고 신호를 합친다.

    `params` 로 만들지 않고 **전략 인스턴스를 직접 받는다** — 각 전략이 이미
    자기 파라미터로 만들어져 있기 때문이다. 그래서 `param_specs` 는 비어 있다.
    """

    name: ClassVar[str] = "composite"
    param_specs: ClassVar[tuple[ParamSpec, ...]] = ()

    def __init__(
        self,
        strategies: Sequence[Strategy],
        params: Mapping[str, object] | None = None,
        timeframe: Timeframe = Timeframe.D1,
    ) -> None:
        if not strategies:
            raise StrategyError("전략이 하나도 없다")
        mismatched = [s for s in strategies if s.timeframe is not timeframe]
        if mismatched:
            names = ", ".join(type(s).__name__ for s in mismatched)
            raise StrategyError(
                f"타임프레임이 다른 전략이 섞였다: {names} (묶음은 {timeframe.value})"
            )
        # 순서를 그대로 보존한다. 같은 방향 충돌 시 앞선 것이 이기므로 결과가
        # 순서에 의존하고, 재현하려면 순서가 고정이어야 한다.
        self.strategies = list(strategies)
        super().__init__(params, timeframe)

    def compute_warmup(self) -> int:
        """가장 오래 기다리는 전략에 맞춘다.

        짧은 쪽에 맞추면 아직 워밍업이 안 된 전략이 NaN 으로 신호를 못 내는데,
        그건 "신호가 없다"와 구별되지 않는다. 전부 준비된 뒤에 시작한다.
        """
        return max(s.warmup_bars for s in self.strategies)

    def on_start(self, warmup: list[Bar], ctx: StrategyContext) -> None:
        for strategy in self.strategies:
            strategy.on_start(warmup, ctx)

    def on_fill(self, fill: Fill, ctx: StrategyContext) -> None:
        for strategy in self.strategies:
            strategy.on_fill(fill, ctx)

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        """종목당 하나의 신호만 내보낸다 (모듈 docstring).

        각 전략의 `on_bar` 는 베이스가 감싼 가드를 그대로 탄다(미마감 봉·워밍업).
        """
        chosen: dict[str, Signal] = {}
        for strategy in self.strategies:
            for signal in strategy.on_bar(bar, ctx):
                current = chosen.get(signal.symbol)
                if current is None:
                    chosen[signal.symbol] = signal
                elif current.side is Side.BUY and signal.side is Side.SELL:
                    # 청산이 이긴다 — 보유 중이면 나가는 것을 놓치지 않는다.
                    chosen[signal.symbol] = signal
                # 같은 방향이면 먼저 등록된 전략의 것을 유지한다.

        # 심볼 정렬: dict 순회 순서에 결과가 의존하지 않게 (재현성).
        return [chosen[symbol] for symbol in sorted(chosen)]

    def describe(self) -> str:
        return " + ".join(getattr(s, "label", "") or type(s).__name__ for s in self.strategies)
