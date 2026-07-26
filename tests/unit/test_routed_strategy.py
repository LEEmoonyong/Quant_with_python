"""심볼별 전략 라우팅 — 한 세션에서 종목마다 다른 TF·전략을 돌린다.

`CompositeStrategy` 는 **모든 전략이 같은 TF** 여야 하고 모든 전략에 모든 봉을
먹인다. 티커별 TF 를 지원하려면 "이 종목은 이 전략, 저 종목은 저 전략"이 필요하고,
그 봉이 그 전략의 TF 인지도 종목마다 따로 봐야 한다.

## 가드를 스스로 한다

`Strategy` 베이스는 `on_bar` 를 감싸 미마감 봉·TF 불일치·워밍업을 막는데, 그
가드는 `self.timeframe` / `self.warmup_bars` **하나**를 본다. 라우터는 그 값이
종목마다 다르므로 `@self_guarded` 로 표시하고 직접 검사한다 — 안 그러면 워밍업이
긴 종목 때문에 짧은 종목이 계속 기다린다.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from qus.adapters.indicators.numpy_set import NumpyIndicators
from qus.core.errors import StrategyError
from qus.core.models import Bar, Fill, Side, Signal, Timeframe
from qus.core.strategy.base import Strategy
from qus.core.strategy.context import StrategyContext
from qus.core.strategy.routed import RoutedStrategy

D = Decimal
TS = datetime(2026, 1, 5, tzinfo=UTC)


class Spy(Strategy):
    """받은 봉을 기록하고 매번 매수 신호를 내는 전략."""

    name = "spy"

    def __init__(self, timeframe: Timeframe = Timeframe.D1, warmup: int = 0) -> None:
        self._warmup = warmup
        super().__init__(None, timeframe)
        self.seen: list[Bar] = []
        self.fills: list[Fill] = []
        self.started = 0

    def compute_warmup(self) -> int:
        return self._warmup

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        self.seen.append(bar)
        return [Signal(symbol=bar.symbol, side=Side.BUY, strength=1.0, reason=self.name)]

    def on_start(self, warmup: list[Bar], ctx: StrategyContext) -> None:
        self.started += 1

    def on_fill(self, fill: Fill, ctx: StrategyContext) -> None:
        self.fills.append(fill)


def bar(symbol: str, tf: Timeframe = Timeframe.D1, i: int = 0, final: bool = True) -> Bar:
    return Bar(
        symbol=symbol,
        ts=TS + timedelta(days=i),
        tf=tf,
        open=D("100"),
        high=D("101"),
        low=D("99"),
        close=D("100"),
        volume=D("1000"),
        is_final=final,
    )


def ctx(history: list[Bar]) -> StrategyContext:
    return StrategyContext(
        now=TS,
        history=history,
        positions={},
        equity_usd=D("100000"),
        cash_usd=D("100000"),
        indicators=NumpyIndicators(),
        params={},
    )


# ----------------------------------------------------------------------
# 라우팅
# ----------------------------------------------------------------------
def test_심볼마다_자기_전략에만_봉이_간다():
    aapl, msft = Spy(), Spy()
    router = RoutedStrategy({"AAPL": aapl, "MSFT": msft})

    router.on_bar(bar("AAPL"), ctx([bar("AAPL")]))
    assert [b.symbol for b in aapl.seen] == ["AAPL"]
    assert msft.seen == []


def test_심볼마다_다른_TF():
    """★ 이것이 이 클래스의 존재 이유다. `CompositeStrategy` 는 못 한다."""
    daily = Spy(Timeframe.D1)
    intraday = Spy(Timeframe.M5)
    router = RoutedStrategy({"AAPL": daily, "MSFT": intraday})

    assert router.on_bar(bar("AAPL", Timeframe.D1), ctx([bar("AAPL")]))
    assert router.on_bar(bar("MSFT", Timeframe.M5), ctx([bar("MSFT", Timeframe.M5)]))
    assert len(daily.seen) == 1
    assert len(intraday.seen) == 1


def test_등록되지_않은_심볼은_조용히_무시한다():
    """구독은 됐는데 설정에서 빠진 종목이 있을 수 있다. 예외로 세션을 죽이지 않는다."""
    router = RoutedStrategy({"AAPL": Spy()})
    assert router.on_bar(bar("TSLA"), ctx([bar("TSLA")])) == []


def test_전략이_없으면_거부된다():
    with pytest.raises(StrategyError):
        RoutedStrategy({})


# ----------------------------------------------------------------------
# 가드 — 종목마다 따로 본다
# ----------------------------------------------------------------------
def test_그_종목의_TF_가_아니면_거부한다():
    """★ 엉뚱한 봉으로 지표를 계산하면 백테스트와 다른 값이 나온다."""
    router = RoutedStrategy({"AAPL": Spy(Timeframe.D1)})
    with pytest.raises(StrategyError, match="timeframe"):
        router.on_bar(bar("AAPL", Timeframe.M5), ctx([bar("AAPL", Timeframe.M5)]))


def test_미마감_봉은_거부한다():
    """리페인팅 방지 (CLAUDE.md 규칙 5). 라우터도 예외가 아니다."""
    router = RoutedStrategy({"AAPL": Spy()})
    with pytest.raises(StrategyError, match="is_final"):
        router.on_bar(bar("AAPL", final=False), ctx([bar("AAPL")]))


def test_워밍업은_그_종목_것으로_본다():
    """★ 라우터가 최댓값 하나를 쓰면 워밍업이 짧은 종목이 계속 기다린다."""
    short, long_ = Spy(warmup=2), Spy(warmup=10)
    router = RoutedStrategy({"AAPL": short, "MSFT": long_})

    history = [bar("AAPL", i=i) for i in range(3)]
    assert router.on_bar(history[-1], ctx(history))  # 3 >= 2 → 신호가 난다

    history = [bar("MSFT", i=i) for i in range(3)]
    assert router.on_bar(history[-1], ctx(history)) == []  # 3 < 10 → 아직
    assert long_.seen == []


# ----------------------------------------------------------------------
# 훅 전달
# ----------------------------------------------------------------------
def test_on_start_는_그_종목_전략에만():
    aapl, msft = Spy(), Spy()
    router = RoutedStrategy({"AAPL": aapl, "MSFT": msft})
    history = [bar("AAPL")]
    router.on_start(history, ctx(history))
    assert (aapl.started, msft.started) == (1, 0)


def test_on_fill_은_그_종목_전략에만():
    aapl, msft = Spy(), Spy()
    router = RoutedStrategy({"AAPL": aapl, "MSFT": msft})
    fill = Fill(
        client_order_id="c1",
        symbol="AAPL",
        side=Side.BUY,
        qty=D("10"),
        price=D("100"),
        fee=D("0"),
        ts=TS,
    )
    router.on_fill(fill, ctx([bar("AAPL")]))
    assert len(aapl.fills) == 1
    assert msft.fills == []


# ----------------------------------------------------------------------
# 엔진이 묻는 것들
# ----------------------------------------------------------------------
def test_warmup_bars_는_최댓값이다():
    """엔진이 프리로드 개수를 정할 때 쓴다 — 모자라면 안 되므로 가장 큰 값."""
    router = RoutedStrategy({"AAPL": Spy(warmup=5), "MSFT": Spy(warmup=30)})
    assert router.warmup_bars == 30


def test_timeframes_로_TF_별_심볼을_알려준다():
    """세션이 TF 마다 봉 소스를 띄우려면 이 지도가 필요하다."""
    router = RoutedStrategy(
        {
            "AAPL": Spy(Timeframe.D1),
            "MSFT": Spy(Timeframe.M5),
            "NVDA": Spy(Timeframe.D1),
        }
    )
    assert router.timeframes() == {
        Timeframe.D1: ["AAPL", "NVDA"],
        Timeframe.M5: ["MSFT"],
    }


def test_warmup_of_는_심볼별_워밍업이다():
    """TF 별 프리로드 개수를 정할 때 그 TF 종목들의 최댓값이 필요하다."""
    router = RoutedStrategy({"AAPL": Spy(warmup=5), "MSFT": Spy(warmup=30)})
    assert router.warmup_of("AAPL") == 5
    assert router.warmup_of("TSLA") == 0  # 모르는 심볼


def test_대표_TF_는_단일_TF_일_때만():
    """섞여 있으면 대표값을 지어내지 않는다 — 세션이 그 값으로 봉을 요청한다."""
    single = RoutedStrategy({"AAPL": Spy(Timeframe.M5)})
    assert single.timeframe is Timeframe.M5

    mixed = RoutedStrategy({"AAPL": Spy(Timeframe.D1), "MSFT": Spy(Timeframe.M5)})
    with pytest.raises(StrategyError, match="TF"):
        _ = mixed.timeframe
