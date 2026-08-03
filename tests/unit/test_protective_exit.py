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


# ======================================================================
# ★ ATR 배수 청산 — 자바 3종 (AtrStopLoss · AtrTrailingStop · Chandelier)
# ======================================================================
# 퍼센트 청산은 "얼마나 잃으면"이고 ATR 청산은 "얼마나 흔들리면"이다. 자바에서
# 이 셋으로 고른 전략을 여기서 적을 수 없어 옮겨 왔다.
#
# ## 검산하기 좋은 시계열
#
# 고가 105 / 저가 95 / 종가 100 이면 참범위가 매 봉 10 이라 Wilder 평활을 거쳐도
# **ATR = 10** 이다. 그러면 배수가 곧 가격 거리가 된다.
#
# ## ★ 판정하는 봉이 ATR 을 바꾼다
#
# 자바는 `atrAt(bars, i)` — **현재 봉을 포함한** ATR 을 쓴다. 그래서 손절선을
# 건드리려고 저가를 낮추면 그 봉의 참범위가 커지고 ATR 도 같이 커져 **선이 함께
# 내려간다.** "저가를 1 낮추면 선도 1 낮아진다"가 아니라는 뜻이다.
#
# 아래 숫자는 그 되먹임까지 풀어서 나온 경계다. 세 규칙 모두 저가 95 에서
# 갈린다 (손절 0.5배, 트레일링·샹들리에 1.0배).


def atr10_history(n: int = 40, symbol: str = "AAPL") -> list[Bar]:
    """ATR 이 정확히 10 인 봉들. 종가 100, 고가 105, 저가 95."""
    return [bar(high="105", low="95", close="100", i=i, symbol=symbol) for i in range(n)]


def atr_ctx(position: Position | None, history: list[Bar]) -> StrategyContext:
    return StrategyContext(
        now=history[-1].ts,
        history=history,
        positions={position.symbol: position} if position else {},
        equity_usd=D("100000"),
        cash_usd=D("100000"),
        indicators=NumpyIndicators(),
        params={},
    )


def fire(plan_kw: dict, *, low: str) -> list:
    """마지막 봉의 저가만 바꿔 넣고 판정한다. 고가·종가는 그대로 105/100."""
    history = atr10_history()
    last = bar(high="105", low=low, close="100", i=len(history))
    history.append(last)
    return planner(**plan_kw).apply_protective(last, atr_ctx(held(), history), [])


def test_ATR_이_10_인_시계열이다():
    """검산의 전제. 여기가 틀리면 아래 숫자가 전부 뜻을 잃는다."""
    history = atr10_history()
    series = NumpyIndicators().atr(
        [b.high for b in history], [b.low for b in history], [b.close for b in history], 14
    )

    assert series[-1] == pytest.approx(10.0)


def test_ATR_손절은_평단에서_ATR_배수만큼_내려간다():
    """자바 `AtrStopLossExitRule`: `평단 - 현재가 >= ATR × 배수`.

    평단 100, ATR 10, 배수 0.5 → 선 95.
    """
    plan = {"atr_period": 14, "atr_stop_mult": D("0.5")}

    assert fire(plan, low="95")[0].side is Side.SELL
    assert fire(plan, low="95.01") == []


def test_ATR_손절_사유에_배수와_선이_적힌다():
    signals = fire({"atr_period": 14, "atr_stop_mult": D("0.5")}, low="90")

    assert PROTECTIVE_EXIT_REASON in signals[0].reason
    assert "ATR 손절 0.5배" in signals[0].reason


def test_ATR_트레일링은_평단이_아니라_고점에서_뺀다():
    """자바 `AtrTrailingStopExitRule`: `가격 <= 직전 200봉 고점 - ATR × 배수`.

    ★ 기준이 **고점 105** 다. 평단(100)이었다면 배수 1.0 의 선이 90 이었을 것이다.
    """
    plan = {"atr_period": 14, "atr_trailing_mult": D("1")}

    assert fire(plan, low="95")[0].side is Side.SELL, "경계는 <= 라 같으면 판다"
    assert fire(plan, low="95.01") == []


def test_샹들리에는_경계가_다르다():
    """자바 `ChandelierExitRule` 은 `<` 다 — 선에 **정확히** 닿으면 팔지 않는다.

    ATR 트레일링과 거의 같지만 구간(100봉 vs 200봉)과 이 경계가 다르다.
    합치면 자바에서 고른 것과 다른 계산이 된다.
    """
    plan = {"atr_period": 14, "chandelier_mult": D("1")}

    assert fire(plan, low="95") == [], "샹들리에는 같으면 안 판다 (트레일링은 판다)"
    assert fire(plan, low="94.9")[0].side is Side.SELL


def test_ATR_이_아직_없으면_청산하지_않는다():
    """★ 값이 없는데 0 으로 때우면 손절선이 평단과 같아져 진입 즉시 청산된다."""
    history = atr10_history(n=3)
    last = bar(high="105", low="1", close="100", i=3)
    history.append(last)

    engine = SignalPlanner(
        target_weight_pct=D(20),
        plans={"AAPL": SymbolPlan(atr_period=14, atr_stop_mult=D("0.5"))},
    )

    assert engine.apply_protective(last, atr_ctx(held(), history), []) == []


def test_퍼센트_손절이_ATR_손절보다_먼저다():
    """둘 다 걸리면 먼저 적힌 쪽이 사유가 된다. 순서가 곧 우선순위다."""
    signals = fire({"stop_pct": D("0.02"), "atr_period": 14, "atr_stop_mult": D("0.5")}, low="90")

    assert "손절 2.00%" in signals[0].reason
    assert "ATR" not in signals[0].reason


def test_ATR_설정이_없으면_아무_일도_없다():
    """기존 그룹이 조용히 새 동작을 얻으면 안 된다."""
    assert fire({}, low="1") == []


# -- 설정 검증 ---------------------------------------------------------
def test_배수를_쓰려면_기간이_필요하다():
    from qus.core.errors import ValidationError

    with pytest.raises(ValidationError, match="atr_period 가 필요"):
        SymbolPlan(atr_stop_mult=D("2"))


def test_자바가_끌어올리는_값은_거부한다():
    """★ 자바는 `Math.max(0.5, mult)` 로 조용히 올린다. 여기서 같이 클램프하면
    사용자가 적은 0.3 이 0.5 로 바뀐 것을 아무도 모른 채 다른 전략이 돈다."""
    from qus.core.errors import ValidationError

    with pytest.raises(ValidationError, match="0.5 이상"):
        SymbolPlan(atr_period=14, atr_trailing_mult=D("0.3"))


def test_기간은_2_이상이다():
    from qus.core.errors import ValidationError

    with pytest.raises(ValidationError, match="2 이상"):
        SymbolPlan(atr_period=1, atr_stop_mult=D("2"))
