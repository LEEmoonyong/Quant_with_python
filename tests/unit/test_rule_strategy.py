"""조건 조합 전략(`RuleStrategy`) 테스트.

**가장 중요한 검증은 마지막의 등가성 테스트다**: 빌더로 조립한 규칙이 손으로 쓴
`SmaCross` 와 **완전히 같은 거래**를 내는가. 그게 맞아야 "화면에서 만든 전략"을
믿을 수 있다.

나머지는 조립 단계에서 사용자가 빠지기 쉬운 함정을 막는지 본다 — 빈 조건,
모르는 지표, 워밍업 구간, 그리고 수준 비교와 교차의 차이.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from qus.adapters.indicators.numpy_set import NumpyIndicators
from qus.core.errors import StrategyError
from qus.core.models import Bar, Side, Timeframe
from qus.core.strategy.context import StrategyContext
from qus.core.strategy.rules import (
    RuleStrategy,
    available_indicators,
    evaluate,
    evaluate_all,
    parse_condition,
    parse_operand,
    parse_rules,
    spec_warmup,
)

D = Decimal
START = datetime(2026, 1, 2, tzinfo=UTC)


def ind(name: str, **args: float) -> dict:
    return {"kind": "indicator", "name": name, "args": args}


def price(name: str) -> dict:
    return {"kind": "price", "name": name}


def const(value: float) -> dict:
    return {"kind": "const", "value": value}


def cond(left: dict, op: str, right: dict) -> dict:
    return {"left": left, "op": op, "right": right}


def bars(closes: list[str], symbol: str = "AAPL") -> list[Bar]:
    out = []
    for i, c in enumerate(closes):
        p = D(c)
        out.append(
            Bar(
                symbol=symbol,
                ts=START + timedelta(days=i),
                tf=Timeframe.D1,
                open=p,
                high=p + D("1"),
                low=p - D("1"),
                close=p,
                volume=D("1000"),
            )
        )
    return out


def ctx_of(history: list[Bar]) -> StrategyContext:
    return StrategyContext(
        now=history[-1].ts,
        history=history,
        positions={},
        equity_usd=D("10000"),
        cash_usd=D("10000"),
        indicators=NumpyIndicators(),
        params={},
    )


# ----------------------------------------------------------------------
# 파싱 / 검증
# ----------------------------------------------------------------------
def test_지표_가격_상수_피연산자를_읽는다():
    assert parse_operand(ind("sma", period=20)).name == "sma"
    assert parse_operand(price("close")).kind == "price"
    assert parse_operand(const(30)).value == 30.0


@pytest.mark.parametrize(
    ("raw", "msg"),
    [
        (ind("nope", period=5), "모르는 지표"),
        (price("median"), "모르는 가격"),
        ({"kind": "weird"}, "kind"),
        ({"kind": "const"}, "숫자 value"),
        ({"kind": "indicator", "name": "sma"}, "period"),  # args 없음
        (ind("sma", period=0), "1 이상"),
        (ind("macd.line", fast=26, slow=12, signal=9), "fast 는 slow 보다"),
        (ind("bbands.upper", period=20, nbdev=0), "0보다 커야"),
    ],
)
def test_잘못된_피연산자는_거부된다(raw, msg):
    with pytest.raises(StrategyError, match=msg):
        parse_operand(raw)


def test_모르는_연산자는_거부된다():
    with pytest.raises(StrategyError, match="모르는 연산자"):
        parse_condition(cond(price("close"), "~=", const(1)))


def test_빈_진입조건은_거부된다():
    """★ 빈 AND 는 항상 참이라 첫 봉부터 매수한다."""
    with pytest.raises(StrategyError, match="entry 조건이 비어"):
        parse_rules({"entry": [], "exit": []})


def test_청산조건은_비어도_된다():
    spec = parse_rules({"entry": [cond(price("close"), ">", const(1))], "exit": []})
    assert spec.exit == ()


# ----------------------------------------------------------------------
# 워밍업
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("operand", "expected"),
    [
        (ind("sma", period=20), 22),  # 20 + 2
        (ind("adx", period=14), 30),  # 2*14 + 2
        (ind("macd.signal", fast=12, slow=26, signal=9), 36),  # (26-1)+(9-1)+1 + 2
        (ind("stoch.k", fastk=14, slowk=3, slowd=3), 20),  # (13+2+2)+1 + 2
    ],
)
def test_워밍업은_지표_규약을_따른다(operand, expected):
    spec = parse_rules({"entry": [cond(operand, ">", const(0))], "exit": []})
    assert spec_warmup(spec) == expected


def test_워밍업은_가장_늦은_피연산자에_맞춘다():
    spec = parse_rules(
        {
            "entry": [cond(ind("sma", period=5), ">", ind("sma", period=200))],
            "exit": [],
        }
    )
    assert spec_warmup(spec) == 202


# ----------------------------------------------------------------------
# 평가
# ----------------------------------------------------------------------
def test_수준_비교():
    history = bars(["100"] * 5 + ["200"])
    c = parse_condition(cond(price("close"), ">", const(150)))
    assert evaluate(c, ctx_of(history)) is True


def test_가격_Decimal_과_지표_float_을_섞어_비교한다():
    """★ 캐스팅 없이 비교만 한다 (D-007). TypeError 가 나면 안 된다."""
    history = bars([str(100 + i) for i in range(10)])
    c = parse_condition(cond(price("close"), ">", ind("sma", period=5)))
    assert evaluate(c, ctx_of(history)) is True


def test_교차는_그_봉에서만_참이다():
    """★ 이 프로젝트의 핵심 원칙. 수준 비교로 만들면 매 봉 신호가 난다."""
    # 종가가 5봉째에 이평을 위로 뚫고 그 뒤로도 계속 위에 있다.
    history = bars(["100", "100", "100", "100", "130", "140", "150"])
    c = parse_condition(cond(price("close"), "cross_above", ind("sma", period=3)))

    crossed = [evaluate(c, ctx_of(history[: i + 1])) for i in range(len(history))]
    # 뚫은 봉에서 한 번만 True 여야 한다
    assert crossed.count(True) == 1, f"교차가 여러 번 참이다: {crossed}"


def test_수준_비교는_계속_참이다():
    """대조군 — 같은 시계열에서 `>` 는 뚫은 뒤 계속 참이다."""
    history = bars(["100", "100", "100", "100", "130", "140", "150"])
    c = parse_condition(cond(price("close"), ">", ind("sma", period=3)))
    trues = sum(evaluate(c, ctx_of(history[: i + 1])) for i in range(len(history)))
    assert trues > 1


def test_워밍업_구간에서는_False():
    """지표가 NaN 이면 예외가 아니라 False — 워밍업은 오류가 아니다."""
    history = bars(["100", "101"])  # SMA(20) 이 나올 리 없다
    c = parse_condition(cond(price("close"), ">", ind("sma", period=20)))
    assert evaluate(c, ctx_of(history)) is False


def test_빈_조건_묶음은_False():
    """★ 청산 조건이 비었을 때 True 가 되면 사자마자 팔린다."""
    assert evaluate_all([], ctx_of(bars(["100"] * 3))) is False


def test_AND_는_모두_참일_때만():
    history = bars([str(100 + i) for i in range(10)])
    c1 = parse_condition(cond(price("close"), ">", const(50)))
    c2 = parse_condition(cond(price("close"), ">", const(1000)))
    assert evaluate_all([c1], ctx_of(history)) is True
    assert evaluate_all([c1, c2], ctx_of(history)) is False


# ----------------------------------------------------------------------
# RuleStrategy
# ----------------------------------------------------------------------
def make_strategy(entry: list[dict], exit_: list[dict], **extra: object) -> RuleStrategy:
    params: dict[str, object] = {"rules": {"entry": entry, "exit": exit_}}
    params.update(extra)
    return RuleStrategy(params=params, timeframe=Timeframe.D1)


def test_진입_신호가_난다():
    strat = make_strategy([cond(price("close"), ">", const(150))], [])
    history = bars(["100"] * 5 + ["200"])
    signals = strat.on_bar(history[-1], ctx_of(history))
    assert len(signals) == 1
    assert signals[0].side is Side.BUY
    assert isinstance(signals[0].stop_price, Decimal)


def test_청산이_진입보다_우선한다():
    """같은 봉에서 둘 다 참이면 파는 쪽. 보유 중이 아니면 플래너가 거부한다."""
    always = cond(price("close"), ">", const(0))
    strat = make_strategy([always], [always])
    history = bars(["100"] * 5)
    signals = strat.on_bar(history[-1], ctx_of(history))
    assert signals[0].side is Side.SELL


def test_신호_사유에_조건이_적힌다():
    """왜 이 신호가 났는지 리포트에서 읽을 수 있어야 한다 (D-006 취지)."""
    strat = make_strategy([cond(ind("rsi", period=14), "<", const(30))], [], label="my dip buyer")
    history = bars([str(100 - i) for i in range(40)])
    signals = strat.on_bar(history[-1], ctx_of(history))
    assert signals, "하락 시계열이면 RSI 가 30 아래여야 한다"
    assert "my dip buyer" in signals[0].reason
    assert "rsi(period=14) < 30" in signals[0].reason


def test_rules_가_없으면_거부된다():
    with pytest.raises(StrategyError, match="rules"):
        RuleStrategy(params={}, timeframe=Timeframe.D1)


def test_손절은_필수_범위다():
    with pytest.raises(StrategyError, match="stop_pct"):
        make_strategy([cond(price("close"), ">", const(1))], [], stop_pct=D("0"))


def test_조립_가능한_항목을_알려준다():
    """UI 가 지표 목록을 하드코딩하지 않게 서버가 알려준다."""
    meta = available_indicators()
    assert "sma" in meta["indicators"]
    assert "macd.signal" in meta["indicators"]
    assert "cross_above" in meta["operators"]
    assert "close" in meta["prices"]
    assert meta["indicator_args"]["adx"] == ["period"]


# ----------------------------------------------------------------------
# ★ 등가성 — 빌더가 손으로 쓴 전략을 재현하는가 ★
# ----------------------------------------------------------------------
def test_빌더로_만든_규칙이_SmaCross_와_같은_거래를_낸다():
    """★ 이 테스트가 통과해야 "화면에서 만든 전략"을 믿을 수 있다.

    실데이터(AAPL 1d 2637봉)로도 digest 6de473da4bbb8c7d 로 일치함을 확인했다.
    여기서는 합성 시계열로 같은 성질을 상시 검증한다.
    """
    from qus.adapters.broker.sim_broker import SimBroker, SimCosts
    from qus.core.strategy.sma_cross import SmaCross
    from qus.engine.backtest import BacktestEngine

    costs = SimCosts(
        commission_bps=D("25"),
        min_commission_usd=D("0"),
        sec_fee_bps=D("0.206"),
        taf_per_share_usd=D("0.000166"),
        slippage_bps_daily=D("5"),
        slippage_bps_intraday=D("10"),
    )
    # 교차가 여러 번 나는 톱니
    prices = []
    value = 100
    for i in range(120):
        value += 2 if (i // 10) % 2 == 0 else -2
        prices.append(str(value))
    series = bars(prices)

    def run(strategy):  # noqa: ANN001, ANN202
        return BacktestEngine(
            strategy, SimBroker(costs=costs), NumpyIndicators(), initial_cash=D("100000")
        ).run(series)

    hand = run(SmaCross(params={"fast": 4, "slow": 8}, timeframe=Timeframe.D1))
    built = run(
        make_strategy(
            [cond(ind("sma", period=4), "cross_above", ind("sma", period=8))],
            [cond(ind("sma", period=4), "cross_below", ind("sma", period=8))],
        )
    )

    assert hand.fill_count > 0, "체결 0건이면 이 테스트는 아무것도 증명하지 않는다"
    assert built.digest() == hand.digest(), (
        f"빌더 전략이 손으로 쓴 것과 다른 거래를 냈다\n"
        f"  SmaCross: fills={hand.fill_count} digest={hand.digest()}\n"
        f"  Rule    : fills={built.fill_count} digest={built.digest()}"
    )
    assert built.final_equity == hand.final_equity


def test_양쪽이_같은_조건은_거부된다():
    """★ `adx(20) < adx(20)` 은 언제나 거짓이라 **절대 걸리지 않는 규칙**이다.

    화면 기본값을 그대로 두고 저장하면 나오던 모양이라 실제로 만들어졌다.
    조용히 안 되는 전략을 만들지 않는다.
    """
    same = ind("adx", period=20)
    with pytest.raises(StrategyError, match="양쪽이 같은"):
        parse_condition(cond(same, "<", ind("adx", period=20)))


def test_인자가_다르면_통과한다():
    """`sma(20) > sma(60)` 은 정상이다 — 이름이 같아도 인자가 다르면 다른 계열이다."""
    c = parse_condition(cond(ind("sma", period=20), ">", ind("sma", period=60)))
    assert c.left != c.right


def test_종류가_다르면_통과한다():
    parse_condition(cond(price("close"), ">", ind("sma", period=200)))
