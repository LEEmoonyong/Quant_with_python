"""Strategy ABC 테스트.

핵심은 **베이스가 막아주는 것들**이다: 미마감 봉, 타임프레임 불일치, 워밍업 부족,
파라미터 누락. 개별 전략이 이걸 매번 신경 쓰지 않아도 되게 하는 것이 ABC 로 둔 이유다.
"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from qus.core.errors import StrategyError
from qus.core.models import Bar, Side, Signal, Timeframe
from qus.core.strategy.base import ParamSpec, Strategy, pair_at_end
from qus.core.strategy.context import StrategyContext
from tests.fakes.scripted_indicators import NAN, ScriptedIndicators

D = Decimal


def bar(
    day: int,
    close: str = "100",
    *,
    is_final: bool = True,
    tf: Timeframe = Timeframe.D1,
) -> Bar:
    return Bar(
        symbol="AAPL",
        ts=datetime(2026, 7, day, tzinfo=UTC),
        tf=tf,
        open=D(close),
        high=D(close),
        low=D(close),
        close=D(close),
        volume=D("1000"),
        is_final=is_final,
    )


def ctx(n_bars: int) -> StrategyContext:
    history = [bar(d) for d in range(1, n_bars + 1)]
    return StrategyContext(
        now=datetime(2026, 7, max(n_bars, 1), tzinfo=UTC),
        history=history,
        positions={},
        equity_usd=D("10000"),
        cash_usd=D("10000"),
        indicators=ScriptedIndicators(),  # type: ignore[arg-type]
        params={},
    )


class Dummy(Strategy):
    """테스트 전용 전략. 항상 BUY 하나를 낸다."""

    name = "dummy"
    param_specs = (
        ParamSpec("threshold", int, required=True),
        ParamSpec("stop_pct", Decimal, default=D("0.1")),
    )

    def compute_warmup(self) -> int:
        return self.param_int("threshold")

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        return [
            Signal(
                symbol=bar.symbol,
                side=Side.BUY,
                reason="dummy",
                stop_price=self.stop_from_pct(Side.BUY, bar.close, self.param_decimal("stop_pct")),
            )
        ]


# ----------------------------------------------------------------------
# 추상성
# ----------------------------------------------------------------------
def test_Strategy_는_직접_인스턴스화할_수_없다():
    with pytest.raises(TypeError):
        Strategy()  # type: ignore[abstract]


# ----------------------------------------------------------------------
# 파라미터 검증 (베이스의 공통 로직)
# ----------------------------------------------------------------------
def test_필수_파라미터가_없으면_명확한_오류다():
    with pytest.raises(StrategyError, match="threshold"):
        Dummy()


def test_기본값이_있는_파라미터는_생략할_수_있다():
    s = Dummy({"threshold": 3})
    assert s.param_decimal("stop_pct") == D("0.1")


def test_모르는_파라미터는_오타로_보고_거부한다():
    with pytest.raises(StrategyError, match="stop_pcnt"):
        Dummy({"threshold": 3, "stop_pcnt": 0.1})


def test_int_파라미터에_문자열을_주면_오류다():
    with pytest.raises(StrategyError, match="threshold"):
        Dummy({"threshold": "three"})


def test_bool_은_int_파라미터로_받지_않는다():
    """파이썬에서 bool 은 int 의 하위 타입이라 조용히 통과하기 쉽다."""
    with pytest.raises(StrategyError):
        Dummy({"threshold": True})


def test_Decimal_파라미터는_float_를_받지_않는다():
    """돈이 되는 숫자에 float 를 넣는 습관을 여기서 끊는다 (D-007)."""
    with pytest.raises(StrategyError, match="stop_pct"):
        Dummy({"threshold": 3, "stop_pct": 0.1})


def test_Decimal_파라미터는_문자열과_정수를_받는다():
    """YAML 에서 오는 값은 문자열이거나 정수다."""
    assert Dummy({"threshold": 3, "stop_pct": "0.2"}).param_decimal("stop_pct") == D("0.2")
    assert Dummy({"threshold": 3, "stop_pct": 1}).param_decimal("stop_pct") == D(1)


def test_없는_파라미터를_꺼내면_오류다():
    with pytest.raises(StrategyError, match="nope"):
        Dummy({"threshold": 3}).param_int("nope")


def test_warmup_은_파라미터에서_계산된다():
    assert Dummy({"threshold": 7}).warmup_bars == 7


# ----------------------------------------------------------------------
# 봉 가드
# ----------------------------------------------------------------------
def test_미마감_봉이_들어오면_예외다():
    """마감된 봉에서만 신호를 낸다 (CLAUDE.md 규칙 5). 리페인팅 방지."""
    s = Dummy({"threshold": 1})
    with pytest.raises(StrategyError, match="is_final"):
        s.on_bar(bar(3, is_final=False), ctx(3))


def test_타임프레임이_다른_봉이_들어오면_예외다():
    s = Dummy({"threshold": 1})
    with pytest.raises(StrategyError, match="timeframe"):
        s.on_bar(bar(3, tf=Timeframe.M5), ctx(3))


def test_워밍업이_부족하면_신호를_내지_않는다():
    s = Dummy({"threshold": 10})
    assert s.on_bar(bar(3), ctx(3)) == []


def test_워밍업이_채워지면_신호가_난다():
    s = Dummy({"threshold": 3})
    signals = s.on_bar(bar(3), ctx(3))
    assert len(signals) == 1
    assert signals[0].side is Side.BUY


def test_가드는_상속_단계마다_한_번만_적용된다():
    """__init_subclass__ 가 on_bar 를 감싸므로 중복 래핑이 없어야 한다."""

    class Child(Dummy):
        pass

    s = Child({"threshold": 1})
    with pytest.raises(StrategyError, match="is_final"):
        s.on_bar(bar(3, is_final=False), ctx(3))
    assert len(s.on_bar(bar(3), ctx(3))) == 1


# ----------------------------------------------------------------------
# 기본 훅
# ----------------------------------------------------------------------
def test_on_start_와_on_fill_은_기본적으로_아무것도_하지_않는다():
    s = Dummy({"threshold": 1})
    assert s.on_start([bar(1)], ctx(1)) is None


def test_전략은_브로커나_피드를_받지_않는다():
    """생성자 시그니처에 실행 계층이 새어 들어오면 설계 위반이다 (ARCHITECTURE §5)."""
    import inspect

    accepted = set(inspect.signature(Dummy.__init__).parameters)
    assert accepted <= {"self", "params", "timeframe"}


# ----------------------------------------------------------------------
# 손절가
# ----------------------------------------------------------------------
def test_매수_손절가는_현재가보다_낮다():
    s = Dummy({"threshold": 1})
    assert s.stop_from_pct(Side.BUY, D("100"), D("0.05")) == D("95.00")


def test_매도_손절가는_현재가보다_높다():
    s = Dummy({"threshold": 1})
    assert s.stop_from_pct(Side.SELL, D("100"), D("0.05")) == D("105.00")


def test_저가주에서도_손절가가_현재가와_겹치지_않는다():
    """0.01 로 반올림하면 손절가가 진입가와 같아질 수 있다."""
    s = Dummy({"threshold": 1})
    buy = s.stop_from_pct(Side.BUY, D("1.00"), D("0.001"))
    sell = s.stop_from_pct(Side.SELL, D("1.00"), D("0.001"))
    assert buy < D("1.00") < sell
    assert buy > 0


def test_손절가는_항상_Decimal_이다():
    s = Dummy({"threshold": 1})
    assert isinstance(s.stop_from_pct(Side.BUY, D("123.456"), D("0.07")), Decimal)


# ----------------------------------------------------------------------
# pair_at_end
# ----------------------------------------------------------------------
def test_pair_at_end_는_마지막_두_값을_준다():
    assert pair_at_end([1.0, 2.0, 3.0]) == (2.0, 3.0)


def test_pair_at_end_는_짧거나_NaN_이면_None_이다():
    assert pair_at_end([1.0]) is None
    assert pair_at_end([]) is None
    assert pair_at_end([NAN, 1.0]) is None
    assert pair_at_end([1.0, NAN]) is None
