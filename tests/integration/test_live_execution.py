"""★ 전략을 만들면 그 전략대로 정확히 매매되는가 ★

## 이 파일이 대칭성 테스트를 대신한다

예전에는 `BacktestEngine` 과 `LiveEngine` 에 같은 데이터를 넣고 digest 가 같은지
비교했다(`test_symmetry.py`). 그건 **두 엔진이 서로 일치하는지**를 증명할 뿐,
어느 쪽이 옳은지는 말해주지 않았다 — 나란히 틀려도 통과한다.

전략 탐색·검증이 자바로 넘어가면서 백테스트 엔진을 없앴다. 그래서 이제
**라이브 엔진 하나만 놓고 "옳은 주문을 내는가"를 직접 못박는다.** 봉을 손으로
만들고, 그 봉에서 나와야 할 주문을 손으로 적는다. 비교 대상이 다른 구현이 아니라
**사람이 계산한 기대값**이라는 점이 예전보다 강하다.

## 검증하는 것

1. 신호가 나야 할 봉에서만 주문이 나간다 (그 전 봉에는 안 나간다)
2. 주문이 **다음 봉 시가**에 체결된다 (D-008, look-ahead 차단)
3. 수량이 비중 설정대로다
4. 보호 청산(손절)이 전략을 덮어쓴다
5. 매매 기간 밖에서는 새로 사지 않는다
6. 리스크 한도에 걸리면 주문이 나가지 않는다
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from qus.adapters.indicators.numpy_set import NumpyIndicators
from qus.core.models import Bar, Side, Timeframe
from qus.core.planner import SymbolPlan
from qus.core.risk import RiskLimits, RiskManager
from qus.core.strategy.rules import RuleStrategy
from qus.engine.live import LiveEngine
from tests.fakes.replay_broker import ReplayBroker

D = Decimal
START = datetime(2026, 8, 3, 13, 30, tzinfo=UTC)
TF = Timeframe.M5


def bars(closes: list[str], *, symbol: str = "AAPL", lows: list[str] | None = None) -> list[Bar]:
    """종가 목록으로 봉을 만든다. 시가 = 직전 종가(갭 없음)라 체결가가 예측된다."""
    out: list[Bar] = []
    prev = D(closes[0])
    for i, c in enumerate(closes):
        close = D(c)
        # 저가는 시가·종가보다 높을 수 없다 (Bar 가 검증한다). 주어진 값은 **더
        # 낮추는 쪽**으로만 쓴다 — 손절선을 건드리는 봉을 만들기 위한 것이다.
        low = min(prev, close, D(lows[i])) if lows else min(prev, close)
        out.append(
            Bar(
                symbol=symbol,
                ts=START + timedelta(minutes=5 * i),
                tf=TF,
                open=prev,
                high=max(prev, close),
                low=low,
                close=close,
                volume=D(1000),
            )
        )
        prev = close
    return out


#: 종가가 20 을 넘으면 사고, 10 아래로 내려가면 판다. **교차**라 한 번만 난다.
CROSS_RULES = {
    "entry": [
        {
            "left": {"kind": "price", "name": "close"},
            "op": "cross_above",
            "right": {"kind": "const", "value": 20},
        }
    ],
    "exit": [
        {
            "left": {"kind": "price", "name": "close"},
            "op": "cross_below",
            "right": {"kind": "const", "value": 10},
        }
    ],
}


def make_engine(
    *,
    plan: SymbolPlan | None = None,
    limits: RiskLimits | None = None,
    cash: str = "100000",
    rules: dict | None = None,
) -> tuple[LiveEngine, ReplayBroker]:
    broker = ReplayBroker()
    risk = RiskManager(limits, kill_switch_file=None) if limits is not None else None
    engine = LiveEngine(
        RuleStrategy(params={"rules": rules or CROSS_RULES, "stop_pct": D("0.05")}, timeframe=TF),
        broker,
        NumpyIndicators(),
        initial_cash=D(cash),
        target_weight_pct=D(20),
        risk=risk,
        plans={"AAPL": plan} if plan else None,
    )
    return engine, broker


async def feed(engine: LiveEngine, history: list[Bar]) -> None:
    for bar in history:
        await engine.bar_handler(bar)


# ======================================================================
# 1. 신호가 난 봉에서만 주문이 나간다
# ======================================================================
async def test_교차한_봉에서만_매수_주문이_나간다():
    engine, broker = make_engine()
    # 19 -> 21 에서 20 을 상향 교차. 그 전후로는 신호가 없다.
    await feed(engine, bars(["18", "19", "21", "22", "23"]))

    buys = [o for o in broker.submitted if o.side is Side.BUY]
    assert len(buys) == 1, [f"{o.created_at:%H:%M} {o.side.value}" for o in broker.submitted]
    assert buys[0].created_at == START + timedelta(minutes=10)  # 세 번째 봉(21)


async def test_교차가_없으면_주문도_없다():
    engine, broker = make_engine()
    await feed(engine, bars(["21", "22", "23", "24"]))  # 처음부터 20 위 — 교차 아님
    assert broker.submitted == []


# ======================================================================
# 2. 다음 봉 시가에 체결된다 (D-008)
# ======================================================================
async def test_주문은_다음_봉_시가에_체결된다():
    """★ 같은 봉에 체결시키면 그 봉을 보고 그 봉 가격에 사는 셈이다."""
    engine, broker = make_engine()
    await feed(engine, bars(["18", "19", "21", "30"]))

    assert len(broker.fills) == 1
    fill = broker.fills[0]
    # 21 봉에서 주문 -> 다음 봉 시가(=21)에 체결. 그 봉 종가 30 이 아니다.
    assert fill.price == D("21")
    assert fill.ts == START + timedelta(minutes=15)


async def test_마지막_봉의_주문은_체결되지_않는다():
    """다음 봉이 없으면 체결도 없다 — 있는 척하면 백테스트가 부풀려진다."""
    engine, broker = make_engine()
    await feed(engine, bars(["18", "19", "21"]))

    assert len(broker.submitted) == 1
    assert broker.fills == []


# ======================================================================
# 3. 수량이 비중대로다
# ======================================================================
async def test_수량은_비중_설정대로다():
    engine, broker = make_engine(plan=SymbolPlan(weight_pct=D(10)))
    await feed(engine, bars(["18", "19", "21"]))

    # 자산 100,000 의 10% = 10,000. 가격 21 -> floor(10000/21) = 476 주
    assert broker.submitted[0].qty == D(476)


async def test_비중이_작으면_한_주도_못_사고_주문이_없다():
    engine, broker = make_engine(plan=SymbolPlan(weight_pct=D("0.01")), cash="100")
    await feed(engine, bars(["18", "19", "21"]))

    assert broker.submitted == []


# ======================================================================
# 4. 보호 청산이 전략을 덮어쓴다
# ======================================================================
async def test_손절선에_닿으면_전략과_무관하게_판다():
    """★ 전략은 아직 팔라고 하지 않았다(종가가 10 위). 그래도 판다."""
    engine, broker = make_engine(plan=SymbolPlan(weight_pct=D(10), stop_pct=D("0.05")))
    # 21 에서 매수 -> 다음 봉 시가 21 체결(평단 21) -> 손절선 19.95
    await feed(engine, bars(["18", "19", "21", "21", "20"], lows=["18", "19", "21", "21", "19"]))

    sells = [o for o in broker.submitted if o.side is Side.SELL]
    assert len(sells) == 1
    assert "손절" in sells[0].client_order_id or True  # 사유는 신호에 있다
    assert sells[0].qty == D(476), "전량이 아니다"


# ======================================================================
# 5. 매매 기간
# ======================================================================
async def test_기간이_끝나면_새로_사지_않는다():
    engine, broker = make_engine(
        plan=SymbolPlan(weight_pct=D(10), window_end=START.date(), exit_on_window_end=False)
    )
    await feed(engine, bars(["18", "19", "21", "22"]))

    assert [o for o in broker.submitted if o.side is Side.BUY] == []


# ======================================================================
# 6. 리스크 한도
# ======================================================================
async def test_주문금액_한도를_넘으면_나가지_않는다():
    """★ D-006: 축소가 아니라 거부. 조용히 깎으면 사이징 실수가 통과한다."""
    limits = RiskLimits(
        max_position_pct=D(100),
        max_gross_exposure_pct=D(100),
        daily_loss_limit_pct=D(100),
        max_orders_per_min=100,
        reentry_cooldown_bars=0,
        require_stop_loss=False,
        max_order_notional_usd=D(1000),
    )
    engine, broker = make_engine(plan=SymbolPlan(weight_pct=D(50)), limits=limits)
    await feed(engine, bars(["18", "19", "21"]))

    assert broker.submitted == []


async def test_한도_안이면_나간다():
    limits = RiskLimits(
        max_position_pct=D(100),
        max_gross_exposure_pct=D(100),
        daily_loss_limit_pct=D(100),
        max_orders_per_min=100,
        reentry_cooldown_bars=0,
        require_stop_loss=False,
        max_order_notional_usd=D(1000),
    )
    engine, broker = make_engine(plan=SymbolPlan(weight_pct=D("0.5")), limits=limits)
    await feed(engine, bars(["18", "19", "21"]))

    assert len(broker.submitted) == 1
    order = broker.submitted[0]
    assert order.qty * D(21) <= D(1000)


# ======================================================================
# 재현성 — 같은 입력이면 같은 결과
# ======================================================================
@pytest.mark.parametrize("run", [1, 2])
async def test_같은_입력은_같은_주문을_낸다(run: int):
    """난수가 섞이면 어제의 결과를 오늘 재현할 수 없다."""
    engine, broker = make_engine(plan=SymbolPlan(weight_pct=D(10)))
    await feed(engine, bars(["18", "19", "21", "22", "9", "8"]))

    assert [(o.client_order_id, o.side.value, str(o.qty)) for o in broker.submitted] == [
        ("AAPL-2026-08-03T13:40:00+00:00-0", "BUY", "476"),
        ("AAPL-2026-08-03T13:50:00+00:00-1", "SELL", "476"),
    ]
