"""분할 매수/매도 — `SignalPlanner` 의 회차 분할.

트리거는 두 가지다:
- `signal`   — 전략이 같은 방향 신호를 **다시** 낼 때 다음 회차
- `drawdown` — 직전 회차 체결가에서 `step_pct` 만큼 **더 떨어지면** 다음 회차
               (매수·매도 모두 하락 기준이다. 사용자가 "더 떨어질 때마다"로 정했다)

## 기존 동작을 바꾸지 않는다

`count == 1`(기본)이면 예전 경로를 그대로 탄다. 분할을 설정한 심볼만 목표 수량을
인식하는 새 경로로 간다 — 안 그러면 이미 돌려 둔 백테스트 결과가 전부 바뀐다.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from qus.adapters.indicators.numpy_set import NumpyIndicators
from qus.core.models import Bar, Fill, Position, Side, Signal, Timeframe
from qus.core.planner import PlanRejected, ScaleRule, SignalPlanner, SymbolPlan
from qus.core.strategy.context import StrategyContext

D = Decimal
TS = datetime(2026, 1, 5, tzinfo=UTC)


def bar(price: str, i: int = 0, symbol: str = "AAPL") -> Bar:
    value = D(price)
    return Bar(
        symbol=symbol,
        ts=TS + timedelta(days=i),
        tf=Timeframe.D1,
        open=value,
        high=value,
        low=value,
        close=value,
        volume=D("1000"),
        is_final=True,
    )


def ctx(held: str = "0", avg: str = "100", equity: str = "100000") -> StrategyContext:
    positions = {}
    if D(held) > 0:
        positions["AAPL"] = Position(symbol="AAPL", qty=D(held), avg_price=D(avg), opened_at=TS)
    return StrategyContext(
        now=TS,
        history=[bar("100")],
        positions=positions,
        equity_usd=D(equity),
        cash_usd=D(equity),
        indicators=NumpyIndicators(),
        params={},
    )


def buy() -> Signal:
    return Signal(symbol="AAPL", side=Side.BUY, strength=1.0, reason="t", stop_price=D("90"))


def sell() -> Signal:
    return Signal(symbol="AAPL", side=Side.SELL, strength=1.0, reason="t")


def fill(side: Side, qty: str, price: str) -> Fill:
    return Fill(
        client_order_id="c1",
        symbol="AAPL",
        side=side,
        qty=D(qty),
        price=D(price),
        fee=D("0"),
        ts=TS,
    )


def planner(**scale: object) -> SignalPlanner:
    """비율 30% 짜리 플래너. 목표 수량은 100달러 주가에서 300주다."""
    plans = {"AAPL": SymbolPlan(**scale)} if scale else None
    return SignalPlanner(target_weight_pct=D("30"), plans=plans)  # type: ignore[arg-type]


def qty_of(result: object) -> Decimal:
    assert not isinstance(result, PlanRejected), result
    return result.qty  # type: ignore[union-attr]


# ----------------------------------------------------------------------
# 기존 동작 보존
# ----------------------------------------------------------------------
def test_분할을_안_쓰면_예전_경로_그대로():
    """★ 이미 돌려 둔 백테스트 결과가 바뀌면 안 된다."""
    p = planner()
    assert qty_of(p.plan(buy(), bar("100"), ctx(), 1)) == D("300")


def test_분할을_안_쓰면_보유가_있어도_목표만큼_또_산다():
    """예전 동작이다(한도는 RiskManager 가 본다). 여기서 조용히 바꾸지 않는다."""
    p = planner()
    assert qty_of(p.plan(buy(), bar("100"), ctx(held="300"), 1)) == D("300")


def test_분할을_안_쓰면_매도는_전량():
    p = planner()
    assert qty_of(p.plan(sell(), bar("100"), ctx(held="250"), 1)) == D("250")


# ----------------------------------------------------------------------
# 분할 매수 — signal 트리거
# ----------------------------------------------------------------------
def test_신호_트리거는_회차마다_목표의_1_N_을_산다():
    p = planner(entry=ScaleRule(count=3))
    assert qty_of(p.plan(buy(), bar("100"), ctx(), 1)) == D("100")  # 300 / 3


def test_회차를_거듭하면_목표까지만_산다():
    p = planner(entry=ScaleRule(count=3))
    b = bar("100")
    assert qty_of(p.plan(buy(), b, ctx(held="0"), 1)) == D("100")
    assert qty_of(p.plan(buy(), b, ctx(held="100"), 2)) == D("100")
    assert qty_of(p.plan(buy(), b, ctx(held="200"), 3)) == D("100")


def test_목표에_도달하면_더_사지_않는다():
    """★ 분할은 목표를 여러 번에 나눠 채우는 것이지 목표를 늘리는 것이 아니다."""
    p = planner(entry=ScaleRule(count=3))
    result = p.plan(buy(), bar("100"), ctx(held="300"), 1)
    assert isinstance(result, PlanRejected)
    assert result.rule == "target_reached"


def test_마지막_회차는_남은_만큼만_산다():
    p = planner(entry=ScaleRule(count=3))
    assert qty_of(p.plan(buy(), bar("100"), ctx(held="250"), 1)) == D("50")


# ----------------------------------------------------------------------
# 분할 매수 — drawdown 트리거
# ----------------------------------------------------------------------
def test_첫_회차는_하락_없이_산다():
    """보유가 없으면 기준 가격 자체가 없다. 첫 삽은 신호로 뜬다."""
    p = planner(entry=ScaleRule(count=3, trigger="drawdown", step_pct=D("5")))
    assert qty_of(p.plan(buy(), bar("100"), ctx(), 1)) == D("100")


def test_덜_떨어졌으면_다음_회차를_기다린다():
    p = planner(entry=ScaleRule(count=3, trigger="drawdown", step_pct=D("5")))
    p.on_fill(fill(Side.BUY, "100", "100"))
    result = p.plan(buy(), bar("97"), ctx(held="100"), 2)  # -3% 뿐
    assert isinstance(result, PlanRejected)
    assert result.rule == "scale_wait"


def test_충분히_떨어지면_다음_회차를_산다():
    p = planner(entry=ScaleRule(count=3, trigger="drawdown", step_pct=D("5")))
    p.on_fill(fill(Side.BUY, "100", "100"))
    assert qty_of(p.plan(buy(), bar("95"), ctx(held="100"), 2)) > 0


def test_기준은_직전_회차_체결가다():
    """평단이 아니라 **직전 체결가**다 — 사용자가 말한 '더 떨어질 때마다'가 그것이다."""
    p = planner(entry=ScaleRule(count=3, trigger="drawdown", step_pct=D("5")))
    p.on_fill(fill(Side.BUY, "100", "100"))
    p.on_fill(fill(Side.BUY, "100", "95"))  # 2회차 체결가 95
    # 평단은 97.5 이므로 92.6 이면 평단 대비 -5% 지만, 직전 체결가(95) 대비로는 -2.5% 다.
    result = p.plan(buy(), bar("92.6"), ctx(held="200", avg="97.5"), 3)
    assert isinstance(result, PlanRejected)
    assert qty_of(p.plan(buy(), bar("90.25"), ctx(held="200", avg="97.5"), 3)) > 0


# ----------------------------------------------------------------------
# 분할 매도
# ----------------------------------------------------------------------
def test_분할_매도는_회차마다_나눠_판다():
    p = planner(exit=ScaleRule(count=3))
    assert qty_of(p.plan(sell(), bar("100"), ctx(held="300"), 1)) == D("100")


def test_남은_수량이_한_회차보다_적으면_전부_판다():
    """★ 끝에 자투리를 남기지 않는다. 못 파는 잔량은 청산이 아니다."""
    p = planner(exit=ScaleRule(count=3))
    assert qty_of(p.plan(sell(), bar("100"), ctx(held="80"), 1)) == D("80")


def test_매도도_하락_트리거를_쓴다():
    """'더 떨어질 때마다' 는 매도에도 같은 방향이다 — 내려갈수록 덜어낸다."""
    p = planner(exit=ScaleRule(count=3, trigger="drawdown", step_pct=D("5")))
    assert qty_of(p.plan(sell(), bar("100"), ctx(held="300"), 1)) == D("100")  # 첫 회차
    p.on_fill(fill(Side.SELL, "100", "100"))
    result = p.plan(sell(), bar("98"), ctx(held="200"), 2)
    assert isinstance(result, PlanRejected)
    assert qty_of(p.plan(sell(), bar("95"), ctx(held="200"), 2)) > 0


def test_보유가_없으면_여전히_거부된다():
    p = planner(exit=ScaleRule(count=3))
    result = p.plan(sell(), bar("100"), ctx(held="0"), 1)
    assert isinstance(result, PlanRejected)
    assert result.rule == "no_position"


# ----------------------------------------------------------------------
# 회차 상태의 수명
# ----------------------------------------------------------------------
def test_매도가_시작되면_매수_회차가_초기화된다():
    """포지션을 정리하기 시작했으면 다음 진입은 1회차부터다."""
    p = planner(entry=ScaleRule(count=3, trigger="drawdown", step_pct=D("5")))
    p.on_fill(fill(Side.BUY, "100", "100"))
    p.on_fill(fill(Side.SELL, "100", "100"))
    # 기준 가격이 지워졌으므로 하락 없이도 첫 회차가 나간다.
    assert qty_of(p.plan(buy(), bar("100"), ctx(), 1)) == D("100")


def test_매수가_시작되면_매도_회차가_초기화된다():
    p = planner(exit=ScaleRule(count=3, trigger="drawdown", step_pct=D("5")))
    p.on_fill(fill(Side.SELL, "100", "100"))
    p.on_fill(fill(Side.BUY, "100", "100"))
    assert qty_of(p.plan(sell(), bar("100"), ctx(held="300"), 1)) == D("100")


def test_설정하지_않은_심볼은_분할하지_않는다():
    p = planner(entry=ScaleRule(count=3))
    other = Signal(symbol="MSFT", side=Side.BUY, strength=1.0, reason="t", stop_price=D("90"))
    assert qty_of(p.plan(other, bar("100", symbol="MSFT"), ctx(), 1)) == D("300")


# ----------------------------------------------------------------------
# 두 엔진이 회차 상태를 갱신하는가
# ----------------------------------------------------------------------
def test_두_엔진이_플래너에_체결을_알린다():
    """★ 한쪽만 알리면 백테스트와 라이브의 분할 시점이 갈린다 (ARCHITECTURE §8)."""
    import inspect

    from qus.engine.backtest import BacktestEngine
    from qus.engine.live import LiveEngine

    for engine in (BacktestEngine, LiveEngine):
        source = inspect.getsource(engine)
        assert "_planner.on_fill(" in source, f"{engine.__name__} 이 플래너에 체결을 안 알린다"


@pytest.mark.parametrize("side", [Side.BUY, Side.SELL])
def test_on_fill_은_모르는_심볼에도_안전하다(side):
    """다른 심볼의 체결이 흘러들어와도 터지지 않는다."""
    planner().on_fill(fill(side, "10", "100"))


# ----------------------------------------------------------------------
# 추가 상승 트리거 (`rise`)
# ----------------------------------------------------------------------
def test_상승_트리거는_오를_때_다음_회차를_산다():
    """불타기(피라미딩). 하락 트리거의 거울이다."""
    p = planner(entry=ScaleRule(count=3, trigger="rise", step_pct=D("5")))
    p.on_fill(fill(Side.BUY, "100", "100"))
    assert qty_of(p.plan(buy(), bar("105"), ctx(held="100"), 2)) > 0


def test_상승_트리거는_덜_올랐으면_기다린다():
    p = planner(entry=ScaleRule(count=3, trigger="rise", step_pct=D("5")))
    p.on_fill(fill(Side.BUY, "100", "100"))
    result = p.plan(buy(), bar("103"), ctx(held="100"), 2)  # +3% 뿐
    assert isinstance(result, PlanRejected)
    assert result.rule == "scale_wait"


def test_상승_트리거는_떨어지면_기다린다():
    """★ 방향이 반대다. 하락 트리거와 같은 코드를 쓰면 여기서 갈린다."""
    p = planner(entry=ScaleRule(count=3, trigger="rise", step_pct=D("5")))
    p.on_fill(fill(Side.BUY, "100", "100"))
    assert isinstance(p.plan(buy(), bar("90"), ctx(held="100"), 2), PlanRejected)


def test_하락_트리거는_올라가면_기다린다():
    p = planner(entry=ScaleRule(count=3, trigger="drawdown", step_pct=D("5")))
    p.on_fill(fill(Side.BUY, "100", "100"))
    assert isinstance(p.plan(buy(), bar("110"), ctx(held="100"), 2), PlanRejected)


def test_상승_트리거로_분할_매도한다():
    """이익 실현 사다리 — 오를수록 덜어낸다."""
    p = planner(exit=ScaleRule(count=3, trigger="rise", step_pct=D("5")))
    assert qty_of(p.plan(sell(), bar("100"), ctx(held="300"), 1)) == D("100")  # 첫 회차
    p.on_fill(fill(Side.SELL, "100", "100"))
    assert isinstance(p.plan(sell(), bar("102"), ctx(held="200"), 2), PlanRejected)
    assert qty_of(p.plan(sell(), bar("105"), ctx(held="200"), 2)) > 0


def test_첫_회차는_상승_없이도_나간다():
    """기준 가격이 없으면 비교할 대상이 없다 — 하락 트리거와 같은 규약."""
    p = planner(entry=ScaleRule(count=3, trigger="rise", step_pct=D("5")))
    assert qty_of(p.plan(buy(), bar("100"), ctx(), 1)) == D("100")
