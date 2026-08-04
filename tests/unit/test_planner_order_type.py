"""주문유형이 설정에서 실제 주문까지 도달하는가.

★ 실측 결함: `Group.order_type` 은 검증·저장·화면 표시까지 되는데 실행 경로에
도달하지 않았다. `SignalPlanner` 가 `MARKETABLE_LIMIT` 을 하드코딩하고 있어서,
그룹을 `LIMIT` 으로 만들어도 즉시체결성 지정가로 나갔다.

**두 유형은 실전에서 체결이 다르다**:
- `LIMIT` — 지정가에 닿아야 체결된다. **안 닿으면 체결이 없다**
- `MARKETABLE_LIMIT` — 반대 호가를 걸어 사실상 즉시 체결된다

즉 이 배선이 빠져 있으면 사용자가 고른 것과 **다른 방식으로 주문이 나간다.**
설정이 조용히 무시되는 것 중에서도 비싼 축이다.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from qus.adapters.indicators.numpy_set import NumpyIndicators
from qus.core.models import Bar, OrderType, Side, Signal, Timeframe
from qus.core.planner import SignalPlanner
from qus.core.strategy.base import Strategy
from qus.core.strategy.context import StrategyContext
from tests.fakes.replay_broker import run_replay

D = Decimal


def bars(n: int = 12, symbol: str = "AAPL") -> list[Bar]:
    """완만한 상승. 지정가(종가)가 다음 봉 시가보다 낮아 LIMIT 은 잘 안 닿는다."""
    start = datetime(2026, 1, 5, tzinfo=UTC)
    out = []
    for i in range(n):
        close = D(100 + i)
        out.append(
            Bar(
                symbol=symbol,
                ts=start + timedelta(days=i),
                tf=Timeframe.D1,
                open=close,
                high=close + D("1"),
                low=close - D("0.2"),
                close=close,
                volume=D("1000"),
                is_final=True,
            )
        )
    return out


def ctx_of(history: list[Bar]) -> StrategyContext:
    return StrategyContext(
        now=history[-1].ts,
        history=history,
        positions={},
        equity_usd=D("100000"),
        cash_usd=D("100000"),
        indicators=NumpyIndicators(),
        params={},
    )


class AlwaysBuy(Strategy):
    """첫 봉 이후 매 봉 매수 신호. 주문유형만 보려는 것이므로 판단 로직은 없다."""

    name = "always_buy"

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        return [Signal(symbol=bar.symbol, side=Side.BUY, strength=1.0, reason="test")]


# ----------------------------------------------------------------------
# SignalPlanner
# ----------------------------------------------------------------------
def test_기본은_즉시체결성_지정가다():
    """기존 동작을 바꾸지 않는다 — 지정하지 않은 호출부는 그대로여야 한다."""
    planner = SignalPlanner(target_weight_pct=D("10"))
    history = bars()
    order = planner.plan(
        Signal(symbol="AAPL", side=Side.BUY, strength=1.0, reason="t"),
        history[-1],
        ctx_of(history),
        seq=1,
    )
    assert order.type is OrderType.MARKETABLE_LIMIT  # type: ignore[union-attr]


def test_지정한_주문유형이_주문에_실린다():
    planner = SignalPlanner(target_weight_pct=D("10"), order_type=OrderType.LIMIT)
    history = bars()
    order = planner.plan(
        Signal(symbol="AAPL", side=Side.BUY, strength=1.0, reason="t"),
        history[-1],
        ctx_of(history),
        seq=1,
    )
    assert order.type is OrderType.LIMIT  # type: ignore[union-attr]


# ----------------------------------------------------------------------
# 엔진 배선
# ----------------------------------------------------------------------
def test_엔진이_주문유형을_받는다():
    """받지 않으면 그룹을 LIMIT 으로 만들어도 즉시체결성 지정가로 나간다."""
    import inspect

    from qus.engine.live import LiveEngine

    params = inspect.signature(LiveEngine.__init__).parameters
    assert "order_type" in params
    assert params["order_type"].default is OrderType.MARKETABLE_LIMIT


@pytest.mark.parametrize("order_type", [OrderType.LIMIT, OrderType.MARKETABLE_LIMIT])
def test_실제로_나가는_주문이_지정한_유형이다(order_type):
    """★ 설정이 **주문 객체까지** 도달하는지가 이 파일의 요점이다."""
    broker = run_replay(AlwaysBuy(timeframe=Timeframe.D1), bars(), order_type=order_type)

    assert broker.submitted, "주문이 하나도 없으면 이 테스트가 아무것도 검증하지 않는다"
    assert {o.type for o in broker.submitted} == {order_type}


# 여기 있던 `test_주문유형에_따라_체결이_실제로_갈린다` 는 없앴다.
#
# 그 테스트는 `SimBroker._fill_price` 가 유형별로 다르게 체결한다는 것을 확인했다.
# 즉 **시뮬레이터의 체결 모델**에 대한 테스트였고, 시뮬 브로커를 없앤 지금은
# 검증할 대상이 없다. 실전에서 두 유형이 다르게 체결되는 것은 KIS 가 하는 일이지
# 이 코드베이스가 하는 일이 아니다.
#
# 이 파일이 지켜야 할 것("고른 유형이 실제 주문에 실린다")은 바로 위 테스트가
# 그대로 지킨다.


# ----------------------------------------------------------------------
# 그룹 설정 → 엔진
# ----------------------------------------------------------------------
def test_그룹의_주문유형_문자열이_OrderType_으로_매핑된다():
    """`groups.ORDER_TYPES` 가 그 통로다. 여기 없는 값은 그룹 생성이 이미 거부한다."""
    from qus.groups import ORDER_TYPES

    assert ORDER_TYPES["LIMIT"] is OrderType.LIMIT
    assert ORDER_TYPES["MARKETABLE_LIMIT"] is OrderType.MARKETABLE_LIMIT


def test_그룹_경로가_args_에_주문유형을_실어_준다(tmp_path, monkeypatch):
    """★ 원래 빠져 있던 배선. 그룹의 order_type 이 세션까지 가는지 본다.

    `_resolve_paper_strategy` 가 그룹을 읽어 `args` 를 덮어쓰고, `_build_paper` 가
    그 값을 엔진에 넘긴다. 여기가 끊기면 화면에서 LIMIT 을 골라도 플래너 기본값으로
    나가며, **아무도 눈치채지 못한다** — 주문은 정상적으로 나가기 때문이다.
    """
    import argparse
    from datetime import date

    from qus.adapters.kis.codec import UsExchange
    from qus.cli import _resolve_paper_strategy
    from qus.config import Secrets
    from qus.groups import build as build_group
    from qus.groups import save
    from qus.presets import Preset
    from qus.presets import save as save_preset

    now = datetime(2026, 7, 26, tzinfo=UTC)
    today = date.today()
    save_preset(
        Preset(
            name="p1",
            label="전략 p1",
            # 빈 entry 는 `RuleStrategy` 가 거부한다(항상 참이라 첫 봉부터 매수).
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
            created_at=now,
            # 게이트 5 는 출처가 java 인 기록만 인정한다 (D-019).
            backtest={"source": "java", "digest": "abc"},
        ),
        tmp_path / "config" / "strategies",
    )
    save(
        build_group(
            {
                "name": "g1",
                "label": "그룹",
                "env": "paper",
                "cash": "100000",
                "defaults": {
                    "timeframe": "1d",
                    "start": today.isoformat(),
                    "end": today.isoformat(),
                    # ← 기본값이 아닌 쪽을 고른다
                    "order_type": "LIMIT",
                },
                "tickers": [{"symbol": "AAPL", "presets": ["p1"]}],
            },
            now=now,
        ),
        tmp_path / "config" / "groups",
    )

    # `DEFAULT_GROUP_DIR` 은 함수 기본인자라 monkeypatch 가 안 먹는다(정의 시점에
    # 바인딩된다). 상대경로(`config/groups`)이므로 작업 디렉터리를 옮기면 된다.
    monkeypatch.chdir(tmp_path)

    args = argparse.Namespace(
        group="g1", strategy=None, param=[], tf=Timeframe.D1, symbols=[], cash=D("1")
    )
    secrets = Secrets(
        kis_env="paper",
        live_trading_enabled=False,
        kill_switch_file=str(tmp_path / "KILL"),
        data_dir=str(tmp_path / "data"),
        state_db_path=str(tmp_path / "state.sqlite"),
    )
    _resolve_paper_strategy(args, secrets, lambda s: UsExchange.NASDAQ)

    assert args.order_type is OrderType.LIMIT
