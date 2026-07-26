"""심볼별 전략 라우팅 — 한 세션에서 종목마다 다른 TF·전략을 돌린다.

## 왜 `CompositeStrategy` 로는 안 되는가

`CompositeStrategy` 는 전략 여럿을 묶지만 **전부 같은 TF** 여야 하고, 모든 봉을
모든 전략에 먹인다. 그룹이 티커별 TF 를 갖게 되면서 "이 종목은 이 전략(1d),
저 종목은 저 전략(5m)"이 필요해졌고, 그건 다른 종류의 묶음이다.

두 클래스를 합치지 않은 이유: 합치면 "모두에게 먹인다"와 "하나에게만 먹인다"가
같은 코드 안에 섞이고, 그 분기를 잘못 타면 **한 종목에 주문이 두 번 나간다.**
`CompositeStrategy` 의 신호 합치기 규칙(종목당 하나)은 그대로 살아 있으며,
한 종목에 전략이 여럿이면 그 종목의 라우트에 `CompositeStrategy` 를 넣으면 된다.

## 가드를 스스로 한다

베이스의 `on_bar` 가드는 `self.timeframe` / `self.warmup_bars` 하나를 본다.
라우터는 그 값이 종목마다 다르므로 `@self_guarded` 로 표시하고 직접 검사한다.
**가드를 없애는 것이 아니라 종목별로 옮기는 것이다** — 미마감 봉도, TF 불일치도,
워밍업도 전부 그 종목의 전략 기준으로 다시 본다.
"""

from collections.abc import Mapping
from typing import ClassVar

from qus.core.errors import StrategyError
from qus.core.models import Bar, Fill, Signal, Timeframe
from qus.core.strategy.base import ParamSpec, Strategy, self_guarded
from qus.core.strategy.context import StrategyContext


class RoutedStrategy(Strategy):
    """심볼 → 전략. 심볼마다 TF 가 달라도 된다."""

    name: ClassVar[str] = "routed"
    param_specs: ClassVar[tuple[ParamSpec, ...]] = ()

    def __init__(self, routes: Mapping[str, Strategy]) -> None:
        if not routes:
            raise StrategyError("라우팅할 전략이 하나도 없다")
        # 심볼은 대문자로 정규화한다. 봉의 심볼과 설정의 심볼이 대소문자로
        # 어긋나면 그 종목만 조용히 안 돈다.
        self.routes: dict[str, Strategy] = {s.strip().upper(): st for s, st in routes.items()}
        # 베이스에는 대표 TF 를 주지 않는다. `timeframe` 프로퍼티가 대신 답하며
        # 섞여 있으면 실패한다. 여기서는 아무 값이나 필요하므로 첫 전략의 것을 쓴다.
        first = next(iter(self.routes.values()))
        super().__init__(None, first.timeframe)

    # -- 엔진이 묻는 것들 -------------------------------------------------
    def compute_warmup(self) -> int:
        """가장 큰 워밍업. 엔진이 프리로드 개수를 정할 때 쓰므로 모자라면 안 된다.

        **개별 종목의 판단에는 이 값을 쓰지 않는다** — `on_bar` 가 그 종목의
        워밍업을 따로 본다.
        """
        return max(s.warmup_bars for s in self.routes.values())

    @property
    def timeframe(self) -> Timeframe:
        """단일 TF 라우터의 TF. **섞여 있으면 시끄럽게 실패한다.**

        세션이 이 값으로 봉을 요청하므로, 대표값을 지어내면 다른 TF 종목이
        엉뚱한 봉을 받는다. 다중 TF 세션은 `timeframes()` 를 쓴다.
        """
        values = {s.timeframe for s in self.routes.values()}
        if len(values) > 1:
            raise StrategyError(
                f"TF 가 섞인 라우터다({sorted(t.value for t in values)}). "
                "봉 소스를 TF 마다 띄우려면 timeframes() 를 쓸 것"
            )
        return next(iter(values))

    @timeframe.setter
    def timeframe(self, value: Timeframe) -> None:
        # 베이스 `__init__` 이 대입하는 것을 받아 버린다. 진실의 원천은 라우트다.
        return

    def timeframes(self) -> dict[Timeframe, list[str]]:
        """TF → 그 TF 로 도는 심볼들. 세션이 TF 마다 봉 소스를 띄우는 근거다."""
        out: dict[Timeframe, list[str]] = {}
        for symbol, strategy in self.routes.items():
            out.setdefault(strategy.timeframe, []).append(symbol)
        return {tf: sorted(symbols) for tf, symbols in out.items()}

    def warmup_of(self, symbol: str) -> int:
        """그 종목의 워밍업. 모르는 심볼이면 0."""
        strategy = self.routes.get(symbol.strip().upper())
        return strategy.warmup_bars if strategy is not None else 0

    # -- 실행 -------------------------------------------------------------
    @self_guarded
    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        """그 종목의 전략에만 봉을 넘긴다.

        등록되지 않은 심볼은 **조용히 무시한다.** 구독은 됐는데 설정에서 빠진
        종목이 있을 수 있고, 그것 때문에 세션 전체가 죽으면 안 된다.
        """
        strategy = self.routes.get(bar.symbol)
        if strategy is None:
            return []
        # 가드를 그 종목 기준으로 다시 본다 (모듈 docstring).
        strategy.ensure_tradable(bar)
        if len(ctx.history) < strategy.warmup_bars:
            return []
        return strategy.on_bar(bar, ctx)

    def on_start(self, warmup: list[Bar], ctx: StrategyContext) -> None:
        strategy = self._route_of(warmup)
        if strategy is not None:
            strategy.on_start(warmup, ctx)

    def on_fill(self, fill: Fill, ctx: StrategyContext) -> None:
        strategy = self.routes.get(fill.symbol)
        if strategy is not None:
            strategy.on_fill(fill, ctx)

    def _route_of(self, bars: list[Bar]) -> Strategy | None:
        return self.routes.get(bars[-1].symbol) if bars else None
