"""RiskManager 테스트 — SPEC §5 규칙 8개 각각의 독립 테스트 (Phase 3 DoD).

실제 돈을 지키는 코드다. 경계값과 청산 예외까지 전부 못 박는다.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from qus.core.models import Bar, Fill, Position, Side, Signal, Timeframe
from qus.core.risk import RiskLimits, RiskManager
from qus.core.strategy.context import StrategyContext

D = Decimal
NOW = datetime(2026, 7, 23, 15, 0, tzinfo=UTC)


class FakeIndicators:
    pass


def limits(**over) -> RiskLimits:
    base = dict(
        max_position_pct=D("20"),
        max_gross_exposure_pct=D("100"),
        daily_loss_limit_pct=D("2"),
        max_orders_per_min=10,
        reentry_cooldown_bars=3,
        require_stop_loss=True,
        max_order_notional_usd=D("100000"),
    )
    base.update(over)
    return RiskLimits(**base)


class Clock:
    """테스트가 시간을 지배한다."""

    def __init__(self, start: datetime = NOW) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kw) -> None:
        self.now += timedelta(**kw)


def bar(close: str = "100", symbol: str = "AAPL") -> Bar:
    p = D(close)
    return Bar(
        symbol=symbol, ts=NOW, tf=Timeframe.D1, open=p, high=p, low=p, close=p, volume=D("1e6")
    )


def ctx(
    *,
    equity: str = "100000",
    cash: str | None = None,
    positions: dict | None = None,
    close: str = "100",
) -> StrategyContext:
    return StrategyContext(
        now=NOW,
        history=[bar(close)],
        positions=positions or {},
        equity_usd=D(equity),
        cash_usd=D(cash if cash is not None else equity),
        indicators=FakeIndicators(),  # type: ignore[arg-type]
        params={},
    )


def buy(stop: str | None = "95") -> Signal:
    return Signal(
        symbol="AAPL",
        side=Side.BUY,
        reason="t",
        stop_price=D(stop) if stop is not None else None,
    )


def sell() -> Signal:
    return Signal(symbol="AAPL", side=Side.SELL, reason="t", stop_price=D("1"))


def position(qty: str, avg: str = "100") -> Position:
    return Position(symbol="AAPL", qty=D(qty), avg_price=D(avg), opened_at=NOW)


def fill(side: Side, qty: str = "10", price: str = "100") -> Fill:
    return Fill(client_order_id="c", symbol="AAPL", side=side, qty=D(qty), price=D(price), ts=NOW)


# ----------------------------------------------------------------------
# 규칙 1 — 종목당 최대 비중
# ----------------------------------------------------------------------
def test_규칙1_비중_초과_매수는_거부된다():
    rm = RiskManager(limits(), clock=Clock())
    # 25% 를 사려 한다 (한도 20%)
    decision = rm.check(buy(), D("250"), ctx())
    assert not decision.approved and decision.rule == "max_position_pct"


def test_규칙1_정확히_한도면_통과다():
    """경계값: '이내' 는 포함이다 (D-009 교차검증과 같은 규약)."""
    rm = RiskManager(limits(), clock=Clock())
    assert rm.check(buy(), D("200"), ctx()).approved  # 정확히 20%


def test_규칙1_기존_보유와_합산해서_검사한다():
    rm = RiskManager(limits(), clock=Clock())
    held = {"AAPL": position("150")}  # 이미 15%
    assert not rm.check(buy(), D("100"), ctx(positions=held)).approved  # +10% = 25%
    assert rm.check(buy(), D("50"), ctx(positions=held)).approved  # +5% = 20%


def test_규칙1_청산에는_적용되지_않는다():
    rm = RiskManager(limits(), clock=Clock())
    held = {"AAPL": position("500")}  # 50% — 이미 한도 초과 상태
    assert rm.check(sell(), D("500"), ctx(positions=held)).approved


# ----------------------------------------------------------------------
# 규칙 2 — 총 노출
# ----------------------------------------------------------------------
def test_규칙2_총노출_초과는_거부된다():
    rm = RiskManager(limits(max_position_pct=D("100")), clock=Clock())
    other = Position(symbol="MSFT", qty=D("950"), avg_price=D("100"), opened_at=NOW)
    decision = rm.check(buy(), D("100"), ctx(positions={"MSFT": other}))  # 95% + 10%
    assert not decision.approved and decision.rule == "max_gross_exposure"


def test_규칙2_청산에는_적용되지_않는다():
    # 규칙8 에 걸리지 않게 한도를 넉넉히 둔다. 여기서 보는 것은 규칙2 예외다.
    rm = RiskManager(limits(max_order_notional_usd=D("500000")), clock=Clock())
    held = {"AAPL": position("1200")}
    assert rm.check(sell(), D("1200"), ctx(positions=held)).approved


# ----------------------------------------------------------------------
# 규칙 3 — 일일 실현손실 한도
# ----------------------------------------------------------------------
def test_규칙3_일일손실_한도_도달_시_신규진입이_막힌다():
    clock = Clock()
    rm = RiskManager(limits(), clock=clock)
    rm.on_fill(fill(Side.BUY), realized_delta=D("-2000"))  # -2% (한도 도달)
    # BUY 체결로 주입하는 이유: SELL 은 쿨다운(규칙5)도 발동시켜 테스트가 섞인다
    decision = rm.check(buy(), D("10"), ctx())
    assert not decision.approved and decision.rule == "daily_loss_limit"
    assert rm.is_halted(D("100000"))


def test_규칙3_한도_직전에는_허용된다():
    rm = RiskManager(limits(), clock=Clock())
    rm.on_fill(fill(Side.BUY), realized_delta=D("-1999.99"))
    assert rm.check(buy(), D("10"), ctx()).approved


def test_규칙3_UTC_날짜가_바뀌면_리셋된다():
    clock = Clock()
    rm = RiskManager(limits(), clock=clock)
    rm.on_fill(fill(Side.BUY), realized_delta=D("-2000"))
    assert not rm.check(buy(), D("10"), ctx()).approved
    clock.advance(days=1)
    assert rm.check(buy(), D("10"), ctx()).approved
    assert rm.daily_realized == D("0")


def test_규칙3_청산은_한도_발동_중에도_허용된다():
    """손실 한도에 걸린 날일수록 포지션을 줄일 수 있어야 한다."""
    rm = RiskManager(limits(), clock=Clock())
    rm.on_fill(fill(Side.BUY), realized_delta=D("-2000"))
    held = {"AAPL": position("10")}
    assert rm.check(sell(), D("10"), ctx(positions=held)).approved


# ----------------------------------------------------------------------
# 규칙 4 — 분당 주문 수
# ----------------------------------------------------------------------
def test_규칙4_분당_주문수_초과가_막힌다():
    clock = Clock()
    rm = RiskManager(limits(max_orders_per_min=3), clock=clock)
    for _ in range(3):
        assert rm.check(buy(), D("1"), ctx()).approved
    decision = rm.check(buy(), D("1"), ctx())  # 4번째
    assert not decision.approved and decision.rule == "max_orders_per_min"


def test_규칙4_1분이_지나면_풀린다():
    clock = Clock()
    rm = RiskManager(limits(max_orders_per_min=3), clock=clock)
    for _ in range(3):
        rm.check(buy(), D("1"), ctx())
    clock.advance(seconds=61)
    assert rm.check(buy(), D("1"), ctx()).approved


def test_규칙4_거부된_주문은_유량에_세지_않는다():
    """거부가 유량을 소모하면 거부 폭주가 정상 주문까지 막는다."""
    clock = Clock()
    rm = RiskManager(limits(max_orders_per_min=2), clock=clock)
    for _ in range(5):
        rm.check(buy(stop=None), D("1"), ctx())  # 손절 없음 -> 전부 거부
    assert rm.check(buy(), D("1"), ctx()).approved  # 유량은 그대로


def test_규칙4_청산에도_적용된다():
    """유량은 방향과 무관한 물리적 제약이다 (SPEC N6)."""
    clock = Clock()
    rm = RiskManager(limits(max_orders_per_min=2), clock=clock)
    held = {"AAPL": position("100")}
    assert rm.check(sell(), D("1"), ctx(positions=held)).approved
    assert rm.check(sell(), D("1"), ctx(positions=held)).approved
    assert not rm.check(sell(), D("1"), ctx(positions=held)).approved


# ----------------------------------------------------------------------
# 규칙 5 — 재진입 쿨다운
# ----------------------------------------------------------------------
def test_규칙5_청산_직후_재진입은_막힌다():
    rm = RiskManager(limits(reentry_cooldown_bars=3), clock=Clock())
    rm.on_fill(fill(Side.SELL))
    rm.on_bar()  # 1봉 경과
    decision = rm.check(buy(), D("10"), ctx())
    assert not decision.approved and decision.rule == "reentry_cooldown"


def test_규칙5_쿨다운이_지나면_재진입_가능하다():
    rm = RiskManager(limits(reentry_cooldown_bars=3), clock=Clock())
    rm.on_fill(fill(Side.SELL))
    for _ in range(3):
        rm.on_bar()
    assert rm.check(buy(), D("10"), ctx()).approved


def test_규칙5_청산에는_적용되지_않는다():
    rm = RiskManager(limits(reentry_cooldown_bars=3), clock=Clock())
    rm.on_fill(fill(Side.SELL))
    held = {"AAPL": position("10")}
    assert rm.check(sell(), D("10"), ctx(positions=held)).approved


# ----------------------------------------------------------------------
# 규칙 6 — 손절 필수
# ----------------------------------------------------------------------
def test_규칙6_손절_없는_진입은_거부된다():
    rm = RiskManager(limits(), clock=Clock())
    decision = rm.check(buy(stop=None), D("10"), ctx())
    assert not decision.approved and decision.rule == "require_stop_loss"


def test_규칙6_설정으로_끌_수_있다():
    rm = RiskManager(limits(require_stop_loss=False), clock=Clock())
    assert rm.check(buy(stop=None), D("10"), ctx()).approved


# ----------------------------------------------------------------------
# 규칙 7 — 킬스위치
# ----------------------------------------------------------------------
def test_규칙7_킬스위치_파일이_있으면_진입이_막힌다(tmp_path: Path):
    kill = tmp_path / "KILL"
    rm = RiskManager(limits(), kill_switch_file=kill, clock=Clock())
    assert rm.check(buy(), D("10"), ctx()).approved

    kill.touch()
    decision = rm.check(buy(), D("10"), ctx())
    assert not decision.approved and decision.rule == "kill_switch"
    assert rm.is_halted(D("100000"))

    kill.unlink()  # 지우면 즉시 풀린다
    assert rm.check(buy(), D("10"), ctx()).approved


def test_규칙7_킬스위치_중에도_청산은_허용된다(tmp_path: Path):
    """킬스위치가 청산까지 막으면 위험을 늘린다 (SPEC N7)."""
    kill = tmp_path / "KILL"
    kill.touch()
    rm = RiskManager(limits(), kill_switch_file=kill, clock=Clock())
    held = {"AAPL": position("10")}
    assert rm.check(sell(), D("10"), ctx(positions=held)).approved


# ----------------------------------------------------------------------
# 규칙 8 — 1회 주문 최대 금액
# ----------------------------------------------------------------------
def test_규칙8_금액_초과는_거부된다():
    rm = RiskManager(limits(max_order_notional_usd=D("1000")), clock=Clock())
    decision = rm.check(buy(), D("11"), ctx(close="100"))  # $1,100
    assert not decision.approved and decision.rule == "max_order_notional"


def test_규칙8_축소가_아니라_거부다():
    """거부 후에도 수량이 그대로다. 깎아서 통과시키면 사이징 버그가 숨는다 (D-006)."""
    rm = RiskManager(limits(max_order_notional_usd=D("1000")), clock=Clock())
    qty = D("11")
    decision = rm.check(buy(), qty, ctx(close="100"))
    assert not decision.approved
    assert qty == D("11")  # 어떤 경로로도 수량이 변형되지 않는다
    assert "shrink" in decision.detail  # 사유에 원칙이 남는다


def test_규칙8_정확히_한도면_통과다():
    rm = RiskManager(limits(max_order_notional_usd=D("1000")), clock=Clock())
    assert rm.check(buy(), D("10"), ctx(close="100")).approved  # 정확히 $1,000


def test_규칙8_청산에도_적용된다():
    """fat-finger 방지는 방향과 무관하다."""
    rm = RiskManager(limits(max_order_notional_usd=D("1000")), clock=Clock())
    held = {"AAPL": position("50")}
    decision = rm.check(sell(), D("50"), ctx(positions=held, close="100"))  # $5,000
    assert not decision.approved and decision.rule == "max_order_notional"


# ----------------------------------------------------------------------
# AND 조건·공통
# ----------------------------------------------------------------------
def test_여러_규칙이_동시에_걸려도_거부다(tmp_path: Path):
    """킬스위치 + 손절 없음 + 금액 초과. 어느 하나만으로도 거부여야 한다."""
    kill = tmp_path / "KILL"
    kill.touch()
    rm = RiskManager(limits(max_order_notional_usd=D("10")), kill_switch_file=kill, clock=Clock())
    decision = rm.check(buy(stop=None), D("999"), ctx())
    assert not decision.approved
    assert decision.rule  # 어떤 규칙이든 사유가 있다


def test_모든_거부에_rule_과_detail_이_있다():
    """거부를 조용히 버리지 않는다 (D-006)."""
    cases = [
        (RiskManager(limits(), clock=Clock()), buy(stop=None), D("10"), ctx()),
        (RiskManager(limits(max_order_notional_usd=D("1")), clock=Clock()), buy(), D("10"), ctx()),
        (RiskManager(limits(), clock=Clock()), buy(), D("999"), ctx()),
    ]
    for rm, sig, qty, c in cases:
        decision = rm.check(sig, qty, c)
        assert not decision.approved
        assert decision.rule and decision.detail


def test_통과_결정에는_사유가_비어있다():
    decision = RiskManager(limits(), clock=Clock()).check(buy(), D("10"), ctx())
    assert decision.approved and decision.rule == ""
