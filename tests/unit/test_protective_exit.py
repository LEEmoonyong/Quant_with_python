"""보호 청산 — 손절 · 익절 · 트레일링 스톱.

## 왜 이 파일이 생겼나 (실측 2026-08-02)

그룹 설정에 `매도 조건 ☑ 손절` 이 있고, 저장되고, 검증까지 통과했다. 그런데
**그 값을 읽어 청산을 내는 코드가 어디에도 없었다.** `ExitSpec.stop` 은
`to_dict`/파싱에만 쓰였고 `to_plan()` 에서 통째로 버려졌다. 전략이 스스로 팔지
않으면 포지션은 영원히 남는다 — 사람은 손절이 걸려 있다고 믿으면서.

`stop_price` 도 마찬가지였다. 진입 신호에 실려 `require_stop_loss` 가 "있는가"만
확인했을 뿐, **가격이 거기에 닿았는지 보는 코드가 없었다.**

## 봉 단위의 한계 (테스트가 이 전제 위에 서 있다)

가격이 손절선에 닿은 것은 **봉 안**에서 일어나지만, 우리는 마감 봉만 본다.
그래서 이 계층은 "마감된 봉의 고가/저가가 선을 건드렸는가"로 판정하고, 실제
체결은 **다음 봉 시가**다 (D-008). 손절가에 정확히 체결되지 않는다 — 갭이 뜨면
그보다 나쁘게 체결된다. 백테스트도 같은 모델이라 실전과 어긋나지 않는다.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from qus.adapters.indicators.numpy_set import NumpyIndicators
from qus.core.models import Bar, Position, Side, Timeframe
from qus.core.planner import PROTECTIVE_EXIT_REASON, SignalPlanner, SymbolPlan
from qus.core.strategy.context import StrategyContext

D = Decimal
NOW = datetime(2026, 8, 2, 14, 0, tzinfo=UTC)


def bar(*, high: str, low: str, close: str, i: int = 0, symbol: str = "AAPL") -> Bar:
    return Bar(
        symbol=symbol,
        ts=NOW + timedelta(minutes=15 * i),
        tf=Timeframe.M15,
        open=D(close),
        high=D(high),
        low=D(low),
        close=D(close),
        volume=D(1000),
    )


def ctx_with(position: Position | None, *, equity: str = "100000") -> StrategyContext:
    return StrategyContext(
        now=NOW,
        history=[],
        positions={position.symbol: position} if position else {},
        equity_usd=D(equity),
        cash_usd=D(equity),
        indicators=NumpyIndicators(),
        params={},
    )


def held(qty: str = "10", avg: str = "100", symbol: str = "AAPL") -> Position:
    return Position(symbol=symbol, qty=D(qty), avg_price=D(avg), opened_at=NOW)


def planner(**plan_kw: object) -> SignalPlanner:
    return SignalPlanner(
        target_weight_pct=D(20),
        plans={"AAPL": SymbolPlan(**plan_kw)},  # type: ignore[arg-type]
    )


# ======================================================================
# 손절 — 없던 기능이다
# ======================================================================
def test_저가가_손절선에_닿으면_청산_신호가_난다():
    """★ 이것이 없어서 `매도 조건 ☑ 손절` 이 아무 일도 하지 않았다."""
    p = planner(stop_pct=D("0.05"))  # 평단 100 -> 손절선 95
    out = p.apply_protective(bar(high="99", low="94.9", close="95"), ctx_with(held()), [])

    assert len(out) == 1
    assert out[0].side is Side.SELL
    assert out[0].reason.startswith(PROTECTIVE_EXIT_REASON)


def test_손절선에_닿지_않으면_아무것도_안_한다():
    p = planner(stop_pct=D("0.05"))
    assert p.apply_protective(bar(high="102", low="95.1", close="99"), ctx_with(held()), []) == []


def test_손절선_정확히_닿아도_청산이다():
    """`<=` 다. 한 틱 차이로 안 팔리면 사람이 이해하지 못한다."""
    p = planner(stop_pct=D("0.05"))
    out = p.apply_protective(bar(high="101", low="95", close="96"), ctx_with(held()), [])
    assert len(out) == 1


def test_보유가_없으면_손절도_없다():
    p = planner(stop_pct=D("0.05"))
    assert p.apply_protective(bar(high="10", low="1", close="2"), ctx_with(None), []) == []


def test_설정하지_않으면_동작하지_않는다():
    """기존 그룹이 조용히 새 동작을 얻으면 안 된다."""
    p = planner()
    assert p.apply_protective(bar(high="99", low="1", close="2"), ctx_with(held()), []) == []


# ======================================================================
# 익절
# ======================================================================
def test_고가가_익절선에_닿으면_청산한다():
    p = planner(take_profit_pct=D("0.10"))  # 평단 100 -> 110
    out = p.apply_protective(bar(high="110", low="104", close="109"), ctx_with(held()), [])
    assert len(out) == 1
    assert out[0].side is Side.SELL


def test_익절선_아래면_유지한다():
    p = planner(take_profit_pct=D("0.10"))
    assert p.apply_protective(bar(high="109.9", low="104", close="108"), ctx_with(held()), []) == []


def test_같은_봉에서_손절과_익절이_모두_닿으면_손절이_이긴다():
    """★ 봉 안의 순서를 모른다. 모르면 나쁜 쪽을 가정한다 — 백테스트가 실제보다
    좋아 보이면 그 전략을 실전에 넣게 된다."""
    p = planner(stop_pct=D("0.05"), take_profit_pct=D("0.10"))
    out = p.apply_protective(bar(high="111", low="94", close="105"), ctx_with(held()), [])

    assert len(out) == 1
    assert "손절" in out[0].reason, out[0].reason


# ======================================================================
# 트레일링 스톱
# ======================================================================
def test_고점_대비_하락하면_청산한다():
    p = planner(trailing_pct=D("0.05"))
    c = ctx_with(held())
    # 고점 120 -> 기준선 114. 이 봉의 저가 115 는 아직 안 닿았다.
    assert p.apply_protective(bar(high="120", low="115", close="119", i=0), c, []) == []
    out = p.apply_protective(bar(high="118", low="113.9", close="114", i=1), c, [])

    assert len(out) == 1
    assert out[0].side is Side.SELL


def test_고점을_찍은_그_봉에서_되돌아와도_청산이다():
    """★ 봉 안의 순서를 모른다 — 고가가 먼저였다면 트레일링은 이미 걸렸다.

    보수적으로 "걸렸다"고 본다. 반대로 가정하면 백테스트가 실제보다 좋아진다.
    """
    p = planner(trailing_pct=D("0.05"))
    # 같은 봉에서 120 까지 올랐다가 110 까지 내려왔다. 기준선은 114.
    out = p.apply_protective(bar(high="120", low="110", close="112"), ctx_with(held()), [])

    assert len(out) == 1
    assert "트레일링" in out[0].reason


def test_고점이_갱신되면_기준선도_따라_올라간다():
    p = planner(trailing_pct=D("0.05"))
    c = ctx_with(held())
    p.apply_protective(bar(high="120", low="110", close="119", i=0), c, [])
    p.apply_protective(bar(high="140", low="119", close="139", i=1), c, [])
    # 기준선이 114 였다면 유지, 133(=140*0.95) 이면 청산
    out = p.apply_protective(bar(high="138", low="132", close="133", i=2), c, [])

    assert len(out) == 1, "고점 갱신 후에도 기준선이 안 올라갔다"


def test_트레일링_기준은_진입_후의_고점이다():
    """진입 전 가격은 모른다. 첫 봉의 고가부터 센다."""
    p = planner(trailing_pct=D("0.10"))
    c = ctx_with(held())
    # 첫 봉 고가 100 -> 기준선 90. 저가 95 는 아직 아니다.
    assert p.apply_protective(bar(high="100", low="95", close="98", i=0), c, []) == []
    out = p.apply_protective(bar(high="99", low="89", close="90", i=1), c, [])
    assert len(out) == 1


def test_청산되면_고점_기억을_지운다():
    """다시 사면 그때부터 새로 센다. 옛 고점을 들고 있으면 즉시 청산된다."""
    p = planner(trailing_pct=D("0.05"))
    c = ctx_with(held())
    p.apply_protective(bar(high="200", low="150", close="190", i=0), c, [])
    out = p.apply_protective(bar(high="190", low="150", close="160", i=1), c, [])
    assert len(out) == 1  # 청산

    # 보유가 사라진 뒤 다시 진입 — 고점은 200 이 아니라 새로 센다
    empty = ctx_with(None)
    p.apply_protective(bar(high="100", low="99", close="100", i=2), empty, [])
    again = ctx_with(held(avg="100"))
    assert p.apply_protective(bar(high="101", low="99", close="100", i=3), again, []) == []


# ======================================================================
# 다른 신호와의 관계
# ======================================================================
def test_보호_청산은_전략_신호를_대체한다():
    """손절이 걸렸는데 전략이 '더 사라'고 하면 사면 안 된다."""
    from qus.core.models import Signal

    p = planner(stop_pct=D("0.05"))
    buy = Signal(symbol="AAPL", side=Side.BUY, strength=1.0, reason="전략 진입")
    out = p.apply_protective(bar(high="99", low="90", close="91"), ctx_with(held()), [buy])

    assert len(out) == 1
    assert out[0].side is Side.SELL


def test_보호_청산은_분할을_무시하고_전량_판다():
    """손절인데 3분의 1만 팔면 그건 손절이 아니다 (기간 종료 청산과 같은 규칙)."""
    from qus.core.planner import ScaleRule

    p = planner(stop_pct=D("0.05"), exit=ScaleRule(count=3))
    b = bar(high="99", low="90", close="91")
    c = ctx_with(held(qty="30"))
    signals = p.apply_protective(b, c, [])
    order = p.plan(signals[0], b, c, 0)

    from qus.core.planner import PlanRejected

    assert not isinstance(order, PlanRejected)
    assert order.qty == D(30), "전량이 아니다"


def test_다른_심볼은_서로_영향을_주지_않는다():
    p = SignalPlanner(
        target_weight_pct=D(20),
        plans={
            "AAPL": SymbolPlan(stop_pct=D("0.05")),
            "MSFT": SymbolPlan(stop_pct=D("0.50")),
        },
    )
    c = StrategyContext(
        now=NOW,
        history=[],
        positions={"AAPL": held(), "MSFT": held(symbol="MSFT")},
        equity_usd=D(100000),
        cash_usd=D(100000),
        indicators=NumpyIndicators(),
        params={},
    )
    assert len(p.apply_protective(bar(high="99", low="94", close="95"), c, [])) == 1
    assert p.apply_protective(bar(high="99", low="94", close="95", symbol="MSFT"), c, []) == []


@pytest.mark.parametrize("pct", ["0", "-0.01", "1.5"])
def test_말이_안_되는_비율은_거부한다(pct: str):
    """손절 0% 는 즉시 청산이고, 100% 넘는 손절은 영원히 안 걸린다."""
    from qus.core.errors import ValidationError

    with pytest.raises(ValidationError):
        SymbolPlan(stop_pct=D(pct))


# ======================================================================
# 최대 보유기간 — 자바 `MaxBarsHoldingExitRule` 과 같은 정의
# ======================================================================
def test_보유_봉수가_한도에_닿으면_청산한다():
    """자바: `holdingBars = currentIndex - entryBar`, `>= maxBars` 면 청산.

    진입한 봉이 0회차다. 3으로 두면 진입 봉 포함 네 번째 봉에서 나간다.
    """
    p = planner(max_bars_held=3)
    c = ctx_with(held())
    for i in range(3):  # 0, 1, 2 회차 — 아직 아니다
        assert p.apply_protective(bar(high="101", low="99", close="100", i=i), c, []) == []

    out = p.apply_protective(bar(high="101", low="99", close="100", i=3), c, [])
    assert len(out) == 1
    assert "보유" in out[0].reason


def test_보유_봉수는_보유가_사라지면_리셋된다():
    """다시 사면 그때부터 다시 센다. 안 그러면 재진입 직후 바로 청산된다."""
    p = planner(max_bars_held=2)
    c = ctx_with(held())
    p.apply_protective(bar(high="101", low="99", close="100", i=0), c, [])
    p.apply_protective(bar(high="101", low="99", close="100", i=1), c, [])

    empty = ctx_with(None)
    p.apply_protective(bar(high="101", low="99", close="100", i=2), empty, [])

    again = ctx_with(held())
    assert p.apply_protective(bar(high="101", low="99", close="100", i=3), again, []) == []


def test_가격_조건이_보유기간보다_우선한다():
    """★ 손절이 걸렸는데 '보유기간 만료'로 기록되면 왜 팔렸는지 오해한다."""
    p = planner(stop_pct=D("0.05"), max_bars_held=1)
    c = ctx_with(held())
    p.apply_protective(bar(high="101", low="99", close="100", i=0), c, [])
    out = p.apply_protective(bar(high="99", low="90", close="91", i=1), c, [])

    assert len(out) == 1
    assert "손절" in out[0].reason, out[0].reason


def test_설정하지_않으면_보유기간_청산이_없다():
    p = planner()
    c = ctx_with(held())
    for i in range(50):
        assert p.apply_protective(bar(high="101", low="99", close="100", i=i), c, []) == []


@pytest.mark.parametrize("bad", [0, -1])
def test_보유기간은_1_이상이어야_한다(bad: int):
    from qus.core.errors import ValidationError

    with pytest.raises(ValidationError):
        SymbolPlan(max_bars_held=bad)
