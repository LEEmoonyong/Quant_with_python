"""종료일 청산 — 티커 매매 기간이 끝나면 전량 판다.

## 왜 플래너에 두는가

두 엔진이 공유하는 유일한 변환 지점이라 여기 두면 백테스트와 라이브가 같은 날
같은 방식으로 청산한다. 엔진마다 따로 쓰면 한쪽만 고쳐지고 조용히 갈린다.

## 청산은 분할하지 않는다

`exit.count` 가 3이어도 종료일 청산은 **한 번에 전량**이다. 기간이 끝났는데
3분의 1만 팔고 남기면 그건 청산이 아니다.
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from qus.adapters.indicators.numpy_set import NumpyIndicators
from qus.core.models import Bar, Position, Side, Signal, Timeframe
from qus.core.planner import PlanRejected, ScaleRule, SignalPlanner, SymbolPlan
from qus.core.strategy.context import StrategyContext

D = Decimal
END = date(2026, 8, 31)


def bar(day: date, symbol: str = "AAPL", price: str = "100") -> Bar:
    value = D(price)
    return Bar(
        symbol=symbol,
        ts=datetime(day.year, day.month, day.day, tzinfo=UTC),
        tf=Timeframe.D1,
        open=value,
        high=value,
        low=value,
        close=value,
        volume=D("1000"),
        is_final=True,
    )


def ctx(held: str = "300", symbol: str = "AAPL") -> StrategyContext:
    positions = {}
    if D(held) > 0:
        positions[symbol] = Position(
            symbol=symbol,
            qty=D(held),
            avg_price=D("100"),
            opened_at=datetime(2026, 1, 5, tzinfo=UTC),
        )
    return StrategyContext(
        now=datetime(2026, 8, 31, tzinfo=UTC),
        history=[bar(END, symbol)],
        positions=positions,
        equity_usd=D("100000"),
        cash_usd=D("100000"),
        indicators=NumpyIndicators(),
        params={},
    )


def buy(symbol: str = "AAPL") -> Signal:
    return Signal(symbol=symbol, side=Side.BUY, strength=1.0, reason="entry", stop_price=D("90"))


def sell(symbol: str = "AAPL") -> Signal:
    return Signal(symbol=symbol, side=Side.SELL, strength=1.0, reason="exit")


def planner(**plan: object) -> SignalPlanner:
    return SignalPlanner(
        target_weight_pct=D("30"),
        plans={"AAPL": SymbolPlan(**plan)},  # type: ignore[arg-type]
    )


# ----------------------------------------------------------------------
# 기간 안에서는 아무것도 바뀌지 않는다
# ----------------------------------------------------------------------
def test_기간_안에서는_신호를_그대로_흘린다():
    p = planner(window_end=END)
    signals = [buy()]
    assert p.apply_window(bar(date(2026, 8, 1)), ctx(held="0"), signals) == signals


def test_기간을_안_정하면_아무것도_안_한다():
    """그룹 없이 도는 백테스트는 종료일이 없다."""
    p = planner()
    signals = [buy()]
    assert p.apply_window(bar(date(2030, 1, 1)), ctx(), signals) == signals


def test_설정이_없는_심볼도_그대로():
    p = planner(window_end=END)
    signals = [buy("MSFT")]
    assert p.apply_window(bar(END, "MSFT"), ctx(symbol="MSFT"), signals) == signals


# ----------------------------------------------------------------------
# 종료일
# ----------------------------------------------------------------------
def test_종료일에_보유가_있으면_청산_신호가_난다():
    p = planner(window_end=END)
    out = p.apply_window(bar(END), ctx(held="300"), [])
    assert len(out) == 1
    assert out[0].side is Side.SELL


def test_종료일_이후에도_청산한다():
    """세션이 하루 쉬었다 떠도 남은 포지션은 정리해야 한다."""
    p = planner(window_end=END)
    out = p.apply_window(bar(date(2026, 9, 5)), ctx(held="300"), [])
    assert len(out) == 1
    assert out[0].side is Side.SELL


def test_보유가_없으면_청산_신호도_없다():
    p = planner(window_end=END)
    assert p.apply_window(bar(END), ctx(held="0"), []) == []


def test_종료일에는_새_진입을_막는다():
    """★ 오늘 사서 오늘 파는 것은 의미가 없고 비용만 든다."""
    p = planner(window_end=END)
    assert p.apply_window(bar(END), ctx(held="0"), [buy()]) == []


def test_청산이_전략_신호를_대체한다():
    """전략이 낸 매도를 그대로 두면 분할 매도로 쪼개진다. 기간 종료는 전량이다."""
    p = planner(window_end=END, exit=ScaleRule(count=3))
    out = p.apply_window(bar(END), ctx(held="300"), [sell()])
    assert len(out) == 1
    assert out[0].reason != "exit"


def test_청산을_끌_수_있다():
    """`exit.end_of_window: false` 를 고른 티커는 사람이 직접 판다."""
    p = planner(window_end=END, exit_on_window_end=False)
    assert p.apply_window(bar(END), ctx(held="300"), []) == []


def test_청산을_꺼도_새_진입은_막는다():
    """기간이 끝났는데 새로 사는 것은 어느 설정에서도 말이 안 된다."""
    p = planner(window_end=END, exit_on_window_end=False)
    assert p.apply_window(bar(END), ctx(held="0"), [buy()]) == []


# ----------------------------------------------------------------------
# 청산은 분할하지 않는다
# ----------------------------------------------------------------------
def test_청산은_분할_설정을_무시하고_전량_판다():
    """★ 3분의 1만 팔고 남기면 그건 청산이 아니다."""
    p = planner(window_end=END, exit=ScaleRule(count=3))
    signal = p.apply_window(bar(END), ctx(held="300"), [])[0]
    order = p.plan(signal, bar(END), ctx(held="300"), 1)
    assert not isinstance(order, PlanRejected), order
    assert order.qty == D("300")


def test_보통_매도는_여전히_분할된다():
    """청산만 예외다 — 분할 설정 자체가 무력화되면 안 된다."""
    p = planner(window_end=END, exit=ScaleRule(count=3))
    order = p.plan(sell(), bar(date(2026, 8, 1)), ctx(held="300"), 1)
    assert not isinstance(order, PlanRejected), order
    assert order.qty == D("100")


def test_청산_사유가_로그에_남는다():
    """왜 팔았는지 리포트에서 읽을 수 있어야 한다."""
    p = planner(window_end=END)
    signal = p.apply_window(bar(END), ctx(held="300"), [])[0]
    assert "종료" in signal.reason


# ----------------------------------------------------------------------
# 그룹 설정 → 플래너
# ----------------------------------------------------------------------
def test_티커_종료일이_SymbolPlan_에_실린다():
    from qus.groups import build

    g = build(
        {
            "name": "g1",
            "env": "paper",
            "cash": "100000",
            "defaults": {"timeframe": "1d", "start": "2026-07-01", "end": "2026-12-31"},
            "tickers": [
                {"symbol": "AAPL", "presets": ["p1"], "end": "2026-08-31"},
                {
                    "symbol": "MSFT",
                    "presets": ["p1"],
                    "exit": {"end_of_window": False, "stop": True},
                },
            ],
        },
        now=datetime(2026, 7, 26, tzinfo=UTC),
    )
    plans = g.symbol_plans()
    assert plans["AAPL"].window_end == END
    assert plans["AAPL"].exit_on_window_end is True
    assert plans["MSFT"].exit_on_window_end is False


# ----------------------------------------------------------------------
# 엔진 배선
# ----------------------------------------------------------------------
def test_엔진이_종료일을_본다():
    """부르지 않으면 매매 종료일이 지나도 계속 사고 청산도 안 한다."""
    import inspect

    from qus.engine.live import LiveEngine

    assert "apply_window(" in inspect.getsource(LiveEngine)


def test_엔진이_종료일에_청산한다():
    """★ 종단. 매매 종료일을 적었으면 그날부터 팔고, 더는 사지 않아야 한다."""
    from qus.core.strategy.base import Strategy
    from tests.fakes.replay_broker import run_replay

    class BuyOnce(Strategy):
        name = "buy_once"

        def on_bar(self, b: Bar, c: StrategyContext) -> list[Signal]:
            return [buy(b.symbol)] if c.position_of(b.symbol) is None else []

    start = date(2026, 8, 20)
    history = [bar(start + timedelta(days=i)) for i in range(12)]
    broker = run_replay(
        BuyOnce(timeframe=Timeframe.D1),
        history,
        plans={"AAPL": SymbolPlan(weight_pct=D("10"), window_end=date(2026, 8, 25))},
    )

    cutoff = date(2026, 8, 25)
    sells = [o for o in broker.submitted if o.side is Side.SELL]
    assert sells, "종료일이 지났는데 청산 주문이 없다"
    assert all(o.created_at.date() >= cutoff for o in sells)
    # ★ 종료일 이후 새 매수 주문이 없어야 한다.
    buys_after = [
        o for o in broker.submitted if o.side is Side.BUY and o.created_at.date() >= cutoff
    ]
    assert not buys_after, f"기간이 끝났는데 매수 주문이 나갔다: {buys_after}"
