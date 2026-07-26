"""티커별 비율·주문유형이 플래너까지 도달하는가.

3번에서 만든 분할 규약과 **같은 통로**로 흐른다: 심볼 하나의 실행 설정을
`SymbolPlan` 하나에 담고, 엔진이 그 지도를 플래너에 넘긴다. 맵을 셋(비율·주문유형·
분할)으로 나누면 심볼 하나를 이해하려고 세 곳을 봐야 하고, 하나를 빠뜨려도
조용히 기본값으로 돈다.

설정이 없는 심볼은 **엔진 기본값**을 쓴다 — 그래야 그룹 없이 도는 백테스트가
그대로 동작한다.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from qus.adapters.indicators.numpy_set import NumpyIndicators
from qus.core.models import Bar, OrderType, Position, Side, Signal, Timeframe
from qus.core.planner import PlanRejected, ScaleRule, SignalPlanner, SymbolPlan
from qus.core.strategy.context import StrategyContext

D = Decimal
TS = datetime(2026, 1, 5, tzinfo=UTC)


def bar(price: str = "100", symbol: str = "AAPL") -> Bar:
    value = D(price)
    return Bar(
        symbol=symbol,
        ts=TS,
        tf=Timeframe.D1,
        open=value,
        high=value,
        low=value,
        close=value,
        volume=D("1000"),
        is_final=True,
    )


def ctx(held: str = "0", symbol: str = "AAPL") -> StrategyContext:
    positions = {}
    if D(held) > 0:
        positions[symbol] = Position(symbol=symbol, qty=D(held), avg_price=D("100"), opened_at=TS)
    return StrategyContext(
        now=TS,
        history=[bar(symbol=symbol)],
        positions=positions,
        equity_usd=D("100000"),
        cash_usd=D("100000"),
        indicators=NumpyIndicators(),
        params={},
    )


def signal(symbol: str = "AAPL", side: Side = Side.BUY) -> Signal:
    return Signal(symbol=symbol, side=side, strength=1.0, reason="t", stop_price=D("90"))


def plan_of(planner: SignalPlanner, symbol: str = "AAPL", side: Side = Side.BUY, held: str = "0"):  # noqa: ANN201
    result = planner.plan(signal(symbol, side), bar(symbol=symbol), ctx(held, symbol), 1)
    assert not isinstance(result, PlanRejected), result
    return result


# ----------------------------------------------------------------------
# 비율
# ----------------------------------------------------------------------
def test_티커_비율이_엔진_기본값을_덮는다():
    p = SignalPlanner(
        target_weight_pct=D("10"),
        plans={"AAPL": SymbolPlan(weight_pct=D("30"))},
    )
    assert plan_of(p).qty == D("300")  # 100000 × 30% / 100


def test_설정이_없는_심볼은_엔진_기본값을_쓴다():
    """그룹 없이 도는 백테스트가 그대로 동작해야 한다."""
    p = SignalPlanner(
        target_weight_pct=D("10"),
        plans={"AAPL": SymbolPlan(weight_pct=D("30"))},
    )
    assert plan_of(p, "MSFT").qty == D("100")  # 100000 × 10% / 100


def test_비율이_없는_설정도_엔진_기본값을_쓴다():
    """분할만 정하고 비율은 안 정한 티커가 있을 수 있다."""
    p = SignalPlanner(
        target_weight_pct=D("10"),
        plans={"AAPL": SymbolPlan(entry=ScaleRule(count=2))},
    )
    assert plan_of(p).qty == D("50")  # 10% 의 절반


def test_분할_회차도_티커_비율을_따른다():
    """회차 수량 = 티커 비율 ÷ 회차 수. 엔진 기본값을 쓰면 종목마다 크기가 어긋난다."""
    p = SignalPlanner(
        target_weight_pct=D("10"),
        plans={"AAPL": SymbolPlan(weight_pct=D("30"), entry=ScaleRule(count=3))},
    )
    assert plan_of(p).qty == D("100")  # 300 / 3


def test_목표_판정도_티커_비율을_따른다():
    p = SignalPlanner(
        target_weight_pct=D("10"),
        plans={"AAPL": SymbolPlan(weight_pct=D("30"), entry=ScaleRule(count=3))},
    )
    result = p.plan(signal(), bar(), ctx(held="300"), 1)
    assert isinstance(result, PlanRejected)
    assert result.rule == "target_reached"


# ----------------------------------------------------------------------
# 주문유형
# ----------------------------------------------------------------------
def test_티커_주문유형이_엔진_기본값을_덮는다():
    p = SignalPlanner(
        target_weight_pct=D("10"),
        order_type=OrderType.MARKETABLE_LIMIT,
        plans={"AAPL": SymbolPlan(order_type=OrderType.LIMIT)},
    )
    assert plan_of(p).type is OrderType.LIMIT
    assert plan_of(p, "MSFT").type is OrderType.MARKETABLE_LIMIT


def test_주문유형을_안_정한_티커는_엔진_기본값():
    p = SignalPlanner(
        target_weight_pct=D("10"),
        order_type=OrderType.LIMIT,
        plans={"AAPL": SymbolPlan(weight_pct=D("20"))},
    )
    assert plan_of(p).type is OrderType.LIMIT


# ----------------------------------------------------------------------
# 그룹 설정 → SymbolPlan
# ----------------------------------------------------------------------
def group_with(**ticker: object):  # noqa: ANN201
    from qus.groups import build

    return build(
        {
            "name": "g1",
            "env": "paper",
            "cash": "100000",
            "defaults": {"timeframe": "1d", "start": "2026-07-01", "end": "2026-12-31"},
            "tickers": [{"symbol": "AAPL", "presets": ["p1"], **ticker}],
        },
        now=TS,
    )


def test_티커_설정이_SymbolPlan_으로_변환된다():
    g = group_with(
        weight_pct="25",
        order_type="LIMIT",
        entry={"count": 3, "trigger": "drawdown", "step_pct": "3"},
        exit={"count": 2},
    )
    plans = g.symbol_plans()
    assert set(plans) == {"AAPL"}
    plan = plans["AAPL"]
    assert plan.weight_pct == D("25")
    assert plan.order_type is OrderType.LIMIT
    assert (plan.entry.count, plan.entry.trigger, plan.entry.step_pct) == (3, "drawdown", D("3"))
    assert plan.exit.count == 2


def test_변환된_설정이_플래너에서_실제로_먹는다():
    """★ 종단 확인. 변환만 되고 플래너가 안 쓰면 설정이 조용히 무시된다."""
    g = group_with(weight_pct="25", order_type="LIMIT", entry={"count": 5})
    p = SignalPlanner(target_weight_pct=D("10"), plans=g.symbol_plans())
    order = plan_of(p)
    assert order.qty == D("50")  # 100000 × 25% / 100 / 5회
    assert order.type is OrderType.LIMIT


# ----------------------------------------------------------------------
# 엔진 배선
# ----------------------------------------------------------------------
def test_두_엔진이_같은_자리에_받는다():
    """★ 대칭성. 한쪽만 받으면 백테스트와 라이브가 다른 수량을 낸다 (ARCHITECTURE §8)."""
    import inspect

    from qus.engine.backtest import BacktestEngine
    from qus.engine.live import LiveEngine

    for engine in (BacktestEngine, LiveEngine):
        params = inspect.signature(engine.__init__).parameters
        assert "plans" in params, engine.__name__
        assert params["plans"].default is None, engine.__name__


def test_백테스트가_티커_비율로_주문을_낸다():
    from qus.adapters.broker.sim_broker import SimBroker, SimCosts
    from qus.core.strategy.base import Strategy
    from qus.engine.backtest import BacktestEngine

    class AlwaysBuy(Strategy):
        name = "always_buy"

        def on_bar(self, b: Bar, c: StrategyContext) -> list[Signal]:
            return [signal(b.symbol)]

    costs = SimCosts(
        commission_bps=D("25"),
        min_commission_usd=D("0"),
        sec_fee_bps=D("0.206"),
        taf_per_share_usd=D("0.000166"),
        slippage_bps_daily=D("5"),
        slippage_bps_intraday=D("10"),
    )
    history = [
        Bar(
            symbol="AAPL",
            ts=TS + timedelta(days=i),
            tf=Timeframe.D1,
            open=D("100"),
            high=D("101"),
            low=D("99"),
            close=D("100"),
            volume=D("1000"),
            is_final=True,
        )
        for i in range(6)
    ]
    result = BacktestEngine(
        AlwaysBuy(timeframe=Timeframe.D1),
        SimBroker(costs=costs),
        NumpyIndicators(),
        initial_cash=D("100000"),
        plans={"AAPL": SymbolPlan(weight_pct=D("5"), order_type=OrderType.LIMIT)},
    ).run(history)

    assert result.orders
    assert {o.type for o in result.orders} == {OrderType.LIMIT}
    # 자산이 변하므로 정확히 50 주는 아니지만 5% 근방이어야 한다(10% 였다면 두 배다).
    assert D("40") <= result.orders[0].qty <= D("60")


def test_그룹_경로가_args_에_티커_설정을_실어_준다(tmp_path, monkeypatch):
    """★ 종단 배선. 여기가 끊기면 화면에서 정한 비율·분할이 전부 무시된다."""
    import argparse
    from datetime import date

    from qus.adapters.kis.codec import UsExchange
    from qus.cli import _resolve_paper_strategy
    from qus.config import Secrets
    from qus.groups import build as build_group
    from qus.groups import save
    from qus.presets import Preset
    from qus.presets import save as save_preset

    today = date.today()
    save_preset(
        Preset(
            name="p1",
            label="전략 p1",
            rules={
                "entry": [
                    {
                        "left": {"kind": "price", "name": "close"},
                        "op": ">",
                        "right": {"kind": "const", "value": 0},
                    }
                ],
                "exit": [],
            },
            timeframe="1d",
            symbols=("AAPL",),
            cash=D("100000"),
            stop_pct=D("0.05"),
            created_at=TS,
            backtest={"digest": "abc"},
        ),
        tmp_path / "config" / "strategies",
    )
    save(
        build_group(
            {
                "name": "g1",
                "env": "paper",
                "cash": "100000",
                "defaults": {
                    "timeframe": "1d",
                    "start": today.isoformat(),
                    "end": today.isoformat(),
                    "order_type": "LIMIT",
                },
                "tickers": [
                    {
                        "symbol": "AAPL",
                        "presets": ["p1"],
                        "weight_pct": "7",
                        "entry": {"count": 4},
                    }
                ],
            },
            now=TS,
        ),
        tmp_path / "config" / "groups",
    )
    monkeypatch.chdir(tmp_path)

    args = argparse.Namespace(
        group="g1", strategy=None, param=[], tf=Timeframe.D1, symbols=[], cash=D("1")
    )
    _resolve_paper_strategy(
        args,
        Secrets(
            kis_env="paper",
            live_trading_enabled=False,
            kill_switch_file=str(tmp_path / "KILL"),
            data_dir=str(tmp_path / "data"),
            state_db_path=str(tmp_path / "state.sqlite"),
        ),
        lambda s: UsExchange.NASDAQ,
    )

    plan = args.symbol_plans["AAPL"]
    assert plan.weight_pct == D("7")
    assert plan.order_type is OrderType.LIMIT
    assert plan.entry.count == 4
