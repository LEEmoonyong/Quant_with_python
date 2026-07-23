"""백테스트 엔진 테스트.

Phase 2 DoD 두 가지를 여기서 검증한다:
- look-ahead 테스트 통과 (미래 봉 접근 시 예외)
- 동일 시드 2회 실행 결과가 완전 일치
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from qus.adapters.broker.sim_broker import SimBroker, SimCosts
from qus.core.errors import EngineError, LookAheadError
from qus.core.models import Bar, Side, Signal, Timeframe
from qus.core.strategy.base import Strategy
from qus.core.strategy.context import StrategyContext
from qus.engine.backtest import BacktestEngine

D = Decimal
START = datetime(2026, 1, 5, tzinfo=UTC)


def bar(i: int, close: str, *, volume: str = "1000000", is_final: bool = True) -> Bar:
    price = D(close)
    return Bar(
        symbol="AAPL",
        ts=START + timedelta(days=i),
        tf=Timeframe.D1,
        open=price,
        high=price * D("1.01"),
        low=price * D("0.99"),
        close=price,
        volume=D(volume),
        is_final=is_final,
    )


def series(closes: list[str]) -> list[Bar]:
    return [bar(i, c) for i, c in enumerate(closes)]


class FakeIndicators:
    def sma(self, values, period):  # noqa: ANN001, ANN201
        return [0.0] * len(values)


class BuyOnce(Strategy):
    """첫 신호 가능 봉에서 한 번만 BUY."""

    def compute_warmup(self) -> int:
        return 2

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        if ctx.position_of(bar.symbol) is None and len(ctx.history) == 3:
            return [Signal(symbol=bar.symbol, side=Side.BUY, reason="test", stop_price=D("1"))]
        return []


class PeekFuture(Strategy):
    """미래를 훔쳐보려는 전략. 엔진이 이걸 허용하면 안 된다."""

    def compute_warmup(self) -> int:
        return 1

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        ctx.bars_since(ctx.now + timedelta(days=365))
        return []


def make_costs() -> SimCosts:
    return SimCosts(
        commission_bps=D("25"),
        min_commission_usd=D("0"),
        sec_fee_bps=D("0.206"),
        taf_per_share_usd=D("0.000166"),
        slippage_bps_daily=D("5"),
        slippage_bps_intraday=D("10"),
    )


def make_engine(strategy: Strategy) -> BacktestEngine:
    return BacktestEngine(
        strategy,
        SimBroker(costs=make_costs()),
        FakeIndicators(),  # type: ignore[arg-type]
        initial_cash=D("100000"),
    )


# ----------------------------------------------------------------------
# look-ahead 차단
# ----------------------------------------------------------------------
def test_신호를_낸_봉에서_체결되지_않는다():
    """가장 중요한 테스트. 이게 뚫리면 모든 수익률이 거짓이다."""
    bars = series(["100", "100", "100", "200", "200"])
    result = make_engine(BuyOnce()).run(bars)

    assert result.fills, "체결이 하나도 없으면 테스트가 무의미하다"
    signal_bar_ts = bars[2].ts
    assert result.fills[0].ts > signal_bar_ts, (
        f"신호 봉({signal_bar_ts})에서 체결됐다: {result.fills[0].ts}"
    )


def test_체결가는_다음_봉_시가_기준이다():
    bars = series(["100", "100", "100", "200", "200"])
    result = make_engine(BuyOnce()).run(bars)
    # 다음 봉 시가 200 + 슬리피지. 신호 봉 종가 100 근처면 미래를 본 것이다.
    assert result.fills[0].price > D("150")


def test_미래_봉에_접근하면_예외다():
    with pytest.raises(LookAheadError):
        make_engine(PeekFuture()).run(series(["100", "101", "102"]))


def test_전략은_현재_봉까지만_본다():
    seen: list[int] = []

    class Recorder(Strategy):
        def compute_warmup(self) -> int:
            return 1

        def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
            seen.append(len(ctx.history))
            assert ctx.history[-1].ts == bar.ts
            return []

    make_engine(Recorder()).run(series(["100", "101", "102", "103"]))
    assert seen == [1, 2, 3, 4]


# ----------------------------------------------------------------------
# 재현성 (Phase 2 DoD)
# ----------------------------------------------------------------------
def test_두_번_돌리면_결과가_완전히_같다():
    bars = series(["100", "100", "100", "200", "150", "300", "120"])
    a = make_engine(BuyOnce()).run(bars)
    b = make_engine(BuyOnce()).run(bars)

    assert a.digest() == b.digest()
    assert a.final_equity == b.final_equity
    assert a.realized_pnl == b.realized_pnl


def test_입력이_다르면_지문도_다르다():
    """지문이 항상 같으면 재현성 테스트가 무의미하다."""
    a = make_engine(BuyOnce()).run(series(["100", "100", "100", "200", "200"]))
    b = make_engine(BuyOnce()).run(series(["100", "100", "100", "300", "300"]))
    assert a.digest() != b.digest()


# ----------------------------------------------------------------------
# 입력 검증
# ----------------------------------------------------------------------
def test_빈_봉_리스트는_거부된다():
    with pytest.raises(EngineError):
        make_engine(BuyOnce()).run([])


def test_미확정_봉은_거부된다():
    bars = series(["100", "101"])
    bars.append(bar(2, "102", is_final=False))
    with pytest.raises(EngineError, match="미확정"):
        make_engine(BuyOnce()).run(bars)


def test_시간순이_아니면_거부된다():
    bars = series(["100", "101", "102"])
    with pytest.raises(EngineError, match="시간순"):
        make_engine(BuyOnce()).run([bars[0], bars[2], bars[1]])


def test_심볼이_섞이면_거부된다():
    bars = series(["100", "101"])
    other = Bar(
        symbol="MSFT",
        ts=START + timedelta(days=2),
        tf=Timeframe.D1,
        open=D("100"),
        high=D("100"),
        low=D("100"),
        close=D("100"),
        volume=D("1000"),
    )
    with pytest.raises(EngineError, match="심볼"):
        make_engine(BuyOnce()).run([*bars, other])


def test_초기자산은_Decimal_이어야_한다():
    with pytest.raises(EngineError, match="Decimal"):
        BacktestEngine(
            BuyOnce(),
            SimBroker(costs=make_costs()),
            FakeIndicators(),  # type: ignore[arg-type]
            initial_cash=100000.0,  # type: ignore[arg-type]
        )


# ----------------------------------------------------------------------
# 결과
# ----------------------------------------------------------------------
def test_자산곡선은_봉마다_한_점이다():
    bars = series(["100", "101", "102", "103"])
    result = make_engine(BuyOnce()).run(bars)
    assert len(result.equity_curve) == len(bars)
    assert [p.ts for p in result.equity_curve] == [b.ts for b in bars]


def test_신호가_없으면_자산이_그대로다():
    class Never(Strategy):
        def compute_warmup(self) -> int:
            return 1

        def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
            return []

    result = make_engine(Never()).run(series(["100", "101", "102"]))
    assert result.final_equity == D("100000")
    assert result.fill_count == 0
    assert result.realized_pnl == D("0")


def test_수수료가_자산을_깎는다():
    """25bp 왕복이면 손익이 0일 수 없다. 비용이 0으로 나오면 어딘가 빠진 것이다."""
    bars = series(["100", "100", "100", "100", "100", "100"])
    result = make_engine(BuyOnce()).run(bars)
    assert result.fills
    assert result.final_equity < D("100000")


def test_보유가_없는데_매도하면_거부로_기록된다():
    class SellAlways(Strategy):
        def compute_warmup(self) -> int:
            return 1

        def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
            return [Signal(symbol=bar.symbol, side=Side.SELL, reason="t", stop_price=D("1"))]

    result = make_engine(SellAlways()).run(series(["100", "101", "102"]))
    assert result.fill_count == 0
    assert result.rejections
    assert result.rejections[0].rule == "no_position"
