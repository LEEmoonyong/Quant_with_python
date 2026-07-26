"""규칙 엔진의 TA-Lib 피연산자 (`kind="talib"`) — 옵션 B ②.

여기서는 **가짜 `TalibFunctionSet` 으로 배선을 검증한다.** TA-Lib 설치를 요구하지
않는 이유는 검증 대상이 지표값이 아니라 규칙 엔진의 연결이기 때문이다:
이름 정규화, 출력 성분 선택, 워밍업 계산, 주입 누락 시의 실패.

실제 TA-Lib 과의 연결은 파일 끝의 `importorskip` 구역에서 따로 본다.
"""

import math
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from qus.adapters.indicators.numpy_set import NumpyIndicators
from qus.core.errors import StrategyError
from qus.core.models import Bar, Side, Timeframe
from qus.core.strategy.context import StrategyContext
from qus.core.strategy.rules import (
    RuleStrategy,
    evaluate,
    operand_warmup,
    parse_condition,
    parse_operand,
    parse_rules,
    spec_warmup,
)

D = Decimal
NAN = float("nan")


# ----------------------------------------------------------------------
# 가짜 TalibFunctionSet
# ----------------------------------------------------------------------
class FakeTalib:
    """메타데이터 3개만 가진 가짜. 계열은 결정적으로 만든다.

    `lookback` 값은 실제 TA-Lib 과 같게 맞춰 뒀다(실측 기준: CCI(14)=13,
    MACD(12,26,9)=33, OBV=0). 가짜가 실물과 다른 규약을 쓰면 이 테스트가
    통과해도 실제로는 어긋난다.
    """

    _INFO = {
        "CCI": {"parameters": {"timeperiod": 14}, "outputs": ["real"], "lookback": 13},
        "OBV": {"parameters": {}, "outputs": ["real"], "lookback": 0},
        "MACD": {
            "parameters": {"fastperiod": 12, "slowperiod": 26, "signalperiod": 9},
            "outputs": ["macd", "macdsignal", "macdhist"],
            "lookback": 33,
        },
        "BBANDS": {
            "parameters": {"timeperiod": 5, "nbdevup": 2.0, "nbdevdn": 2.0, "matype": 0},
            "outputs": ["upperband", "middleband", "lowerband"],
            "lookback": 4,
        },
    }

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, float]]] = []

    def names(self) -> list[str]:
        return sorted(self._INFO)

    def info(self, name: str) -> dict[str, object]:
        key = name.strip().upper()
        if key not in self._INFO:
            raise ValueError(f"unknown TA-Lib function: {name!r}")
        entry = self._INFO[key]
        return {
            "name": key,
            "group": "Fake Group",
            "display_name": key,
            "inputs": ["close"],
            "parameters": dict(entry["parameters"]),  # type: ignore[arg-type]
            "param_enums": {},
            "outputs": list(entry["outputs"]),  # type: ignore[arg-type]
        }

    def lookback(self, name: str, args: Mapping[str, float]) -> int:
        key = name.strip().upper()
        info = self.info(key)
        unknown = sorted(set(args) - set(info["parameters"]))  # type: ignore[arg-type]
        if unknown:
            raise ValueError(f"{key}: unknown parameter(s) {unknown}")
        return int(self._INFO[key]["lookback"])  # type: ignore[arg-type]

    def call(
        self,
        name: str,
        *,
        open_: object,
        high: object,
        low: object,
        close: object,
        volume: object,
        args: Mapping[str, float],
    ) -> list[list[float]]:
        key = name.strip().upper()
        self.calls.append((key, dict(args)))
        n = len(close)  # type: ignore[arg-type]
        back = self.lookback(key, args)
        outputs = self.info(key)["outputs"]

        series: list[list[float]] = []
        for index, _ in enumerate(outputs):  # type: ignore[arg-type]
            # 출력마다 다른 계열을 낸다 — 성분 선택이 실제로 다른 값을 고르는지
            # 확인할 수 있어야 한다.
            values = [NAN] * min(back, n)
            values += [float(i * 10 + index) for i in range(n - len(values))]
            series.append(values[:n])
        return series


# ----------------------------------------------------------------------
# 헬퍼
# ----------------------------------------------------------------------
def bars(closes: list[str], symbol: str = "AAPL") -> list[Bar]:
    start = datetime(2026, 1, 5, tzinfo=UTC)
    out = []
    for i, close in enumerate(closes):
        value = D(close)
        out.append(
            Bar(
                symbol=symbol,
                ts=start + timedelta(days=i),
                tf=Timeframe.D1,
                open=value,
                high=value + D("1"),
                low=value - D("1"),
                close=value,
                volume=D("1000"),
                is_final=True,
            )
        )
    return out


def ctx_of(history: list[Bar], talib: object = None) -> StrategyContext:
    return StrategyContext(
        now=history[-1].ts if history else datetime(2026, 1, 5, tzinfo=UTC),
        history=history,
        positions={},
        equity_usd=D("100000"),
        cash_usd=D("100000"),
        indicators=NumpyIndicators(),
        params={},
        talib_functions=talib,  # type: ignore[arg-type]
    )


def ta_op(name: str, **args: float) -> dict[str, object]:
    return {"kind": "talib", "name": name, "args": args}


def const(value: float) -> dict[str, object]:
    return {"kind": "const", "value": value}


def price(name: str) -> dict[str, object]:
    return {"kind": "price", "name": name}


def cond(left: dict, op: str, right: dict) -> dict[str, object]:
    return {"left": left, "op": op, "right": right}


@pytest.fixture
def fake():
    return FakeTalib()


# ----------------------------------------------------------------------
# 파싱 — 이름 정규화
# ----------------------------------------------------------------------
def test_talib_피연산자를_받는다(fake):
    op = parse_operand(ta_op("CCI", timeperiod=14), talib=fake)
    assert op.kind == "talib"
    assert op.name == "CCI"
    assert op.args == {"timeperiod": 14}


def test_함수명은_대문자로_정규화된다(fake):
    """`IndicatorSet` 쪽은 소문자(`rsi`)라 사용자가 섞어 쓸 수 있다. TA-Lib 표기로 맞춘다."""
    assert parse_operand(ta_op("cci", timeperiod=14), talib=fake).name == "CCI"


def test_출력_성분은_소문자로_정규화된다(fake):
    """TA-Lib 의 `output_names` 가 소문자다 (`macdsignal`)."""
    op = parse_operand(ta_op("macd.MACDSIGNAL"), talib=fake)
    assert op.name == "MACD.macdsignal"


def test_인자를_생략하면_TA_Lib_기본값을_쓴다(fake):
    """파라미터가 없는 함수(87개)와 기본값으로 충분한 경우를 위해서다."""
    assert parse_operand(ta_op("OBV"), talib=fake).args == {}


def test_matype_0_이_허용된다(fake):
    """★ 기존 지표의 '인자는 1 이상' 규칙을 TA-Lib 에 적용하면 안 된다.

    `matype=0` 은 SMA 를 뜻하는 **유효한 값**이다. 1 이상을 강제하면 이동평균
    종류를 고르는 파라미터가 통째로 못 쓰게 된다.
    """
    op = parse_operand(ta_op("BBANDS.middleband", timeperiod=20, matype=0), talib=fake)
    assert op.args["matype"] == 0


# ----------------------------------------------------------------------
# 파싱 — 거부해야 하는 것
# ----------------------------------------------------------------------
def test_모르는_함수는_거부된다(fake):
    with pytest.raises(StrategyError, match="TA-Lib"):
        parse_operand(ta_op("NOSUCHFUNC"), talib=fake)


def test_모르는_인자는_거부된다(fake):
    """오타를 조용히 무시하면 기본값으로 돌아 '인자를 바꿔도 안 변한다'가 된다."""
    with pytest.raises(StrategyError, match="timeperid"):
        parse_operand(ta_op("CCI", timeperid=14), talib=fake)


def test_다중_출력을_성분_없이_쓰면_거부된다(fake):
    """`MACD` 만 쓰면 세 계열 중 어느 것인지 알 수 없다. 조용히 첫 번째를 고르지 않는다."""
    with pytest.raises(StrategyError, match="출력"):
        parse_operand(ta_op("MACD"), talib=fake)


def test_없는_출력_성분은_거부된다(fake):
    with pytest.raises(StrategyError, match="macdX|출력"):
        parse_operand(ta_op("MACD.macdX"), talib=fake)


def test_이름이_비어_있으면_거부된다(fake):
    with pytest.raises(StrategyError):
        parse_operand({"kind": "talib", "name": "", "args": {}}, talib=fake)


def test_숫자가_아닌_인자는_거부된다(fake):
    with pytest.raises(StrategyError, match="숫자"):
        parse_operand(ta_op("CCI", timeperiod="열넷"), talib=fake)  # type: ignore[arg-type]


def test_talib_이_없으면_구조만_검증한다():
    """미설치 환경에서도 프리셋을 읽을 수 있어야 한다.

    이름·인자 검증은 실행 시점에 어댑터가 시끄럽게 한다. 여기서 막아버리면
    TA-Lib 없는 기계에서 프리셋 목록조차 못 읽는다.
    """
    op = parse_operand(ta_op("CCI", timeperiod=14))
    assert op.name == "CCI"


# ----------------------------------------------------------------------
# 워밍업
# ----------------------------------------------------------------------
def test_워밍업은_TA_Lib_lookback_이다(fake):
    """★ 손으로 적지 않는다. 99개 전부 이 한 줄로 맞는다."""
    op = parse_operand(ta_op("CCI", timeperiod=14), talib=fake)
    assert operand_warmup(op, talib=fake) == 13


def test_워밍업은_인자를_따라간다(fake):
    """CCI 의 기본값(14)과 다른 값을 줘도 lookback 을 다시 묻는다."""
    op = parse_operand(ta_op("MACD.macdsignal"), talib=fake)
    assert operand_warmup(op, talib=fake) == 33


def test_규칙_워밍업은_가장_늦은_것_더하기_2이다(fake):
    spec = parse_rules(
        {
            "entry": [cond(ta_op("MACD.macdsignal"), "cross_above", const(0))],
            "exit": [cond(ta_op("CCI", timeperiod=14), ">", const(100))],
        },
        talib=fake,
    )
    # max(33, 13) + 2 — +2 는 교차 판정에 유효값 두 개가 필요해서다.
    assert spec_warmup(spec, talib=fake) == 35


def test_talib_없이_워밍업을_계산하면_시끄럽게_실패한다():
    """★ 조용히 0 이나 어림값을 쓰면 지표가 NaN 인 구간에서 신호를 내는 전략이 된다."""
    op = parse_operand(ta_op("CCI", timeperiod=14))
    with pytest.raises(StrategyError, match="TA-Lib"):
        operand_warmup(op)


# ----------------------------------------------------------------------
# 평가
# ----------------------------------------------------------------------
def test_계열을_실제로_가져온다(fake):
    history = bars([str(100 + i) for i in range(20)])
    condition = parse_condition(cond(ta_op("CCI", timeperiod=14), ">", const(0)), talib=fake)
    assert evaluate(condition, ctx_of(history, fake)) is True
    assert fake.calls[-1] == ("CCI", {"timeperiod": 14})


def test_출력_성분이_다른_계열을_고른다(fake):
    """가짜는 출력마다 값을 다르게 낸다. 성분 선택이 없으면 셋이 같은 값이 된다."""
    history = bars([str(100 + i) for i in range(40)])
    ctx = ctx_of(history, fake)

    def last(name: str) -> float:
        from qus.core.strategy.rules import _series

        return _series(parse_operand(ta_op(name), talib=fake), ctx)[-1]  # type: ignore[return-value]

    assert last("MACD.macd") != last("MACD.macdsignal") != last("MACD.macdhist")


def test_워밍업_구간에서는_False_다(fake):
    """NaN 을 0 으로 보면 가짜 신호가 난다."""
    history = bars([str(100 + i) for i in range(5)])  # lookback 13 보다 짧다
    condition = parse_condition(cond(ta_op("CCI", timeperiod=14), ">", const(-999)), talib=fake)
    assert evaluate(condition, ctx_of(history, fake)) is False


def test_가격과_비교해도_뺄셈이_없다(fake):
    """`Decimal - float` 은 TypeError 다. 부등호만 쓰는 구현이 유지돼야 한다."""
    history = bars([str(100 + i) for i in range(30)])
    condition = parse_condition(cond(price("close"), ">", ta_op("CCI", timeperiod=14)), talib=fake)
    assert isinstance(evaluate(condition, ctx_of(history, fake)), bool)


def test_교차도_동작한다(fake):
    history = bars([str(100 + i) for i in range(30)])
    condition = parse_condition(
        cond(ta_op("CCI", timeperiod=14), "cross_above", const(0)), talib=fake
    )
    assert isinstance(evaluate(condition, ctx_of(history, fake)), bool)


def test_ctx_에_talib_이_없으면_시끄럽게_실패한다(fake):
    """조용히 신호를 안 내면 '전략이 틀렸나 TA-Lib 이 없나'를 구분할 수 없다."""
    history = bars([str(100 + i) for i in range(30)])
    condition = parse_condition(cond(ta_op("CCI", timeperiod=14), ">", const(0)), talib=fake)
    with pytest.raises(StrategyError, match="TA-Lib"):
        evaluate(condition, ctx_of(history, talib=None))


# ----------------------------------------------------------------------
# RuleStrategy
# ----------------------------------------------------------------------
def test_전략을_만들_때_주입하면_워밍업이_맞는다(fake):
    strat = RuleStrategy(
        params={
            "rules": {"entry": [cond(ta_op("CCI", timeperiod=14), "<", const(-100))], "exit": []}
        },
        timeframe=Timeframe.D1,
        talib_functions=fake,  # type: ignore[arg-type]
    )
    assert strat.warmup_bars == 15  # lookback 13 + 2


def test_주입_없이_talib_규칙을_만들면_거부된다():
    """★ 실행이 아니라 **생성 시점에** 실패한다.

    워밍업은 `__init__` 에서 확정되므로, 여기서 통과시키면 잘못된 워밍업을 가진
    전략이 엔진까지 흘러간다.
    """
    with pytest.raises(StrategyError, match="TA-Lib"):
        RuleStrategy(
            params={
                "rules": {"entry": [cond(ta_op("CCI", timeperiod=14), "<", const(0))], "exit": []}
            },
            timeframe=Timeframe.D1,
        )


def test_talib_을_안_쓰는_규칙은_주입이_필요없다():
    """기존 13개만 쓰는 전략은 TA-Lib 없이 그대로 돈다 (D-010 의 약속)."""
    strat = RuleStrategy(
        params={"rules": {"entry": [cond(ind_rsi(), "<", const(30))], "exit": []}},
        timeframe=Timeframe.D1,
    )
    assert strat.warmup_bars == 16


def ind_rsi() -> dict[str, object]:
    return {"kind": "indicator", "name": "rsi", "args": {"period": 14}}


def test_신호_사유에_TA_Lib_함수가_적힌다(fake):
    strat = RuleStrategy(
        params={
            "rules": {"entry": [cond(ta_op("CCI", timeperiod=14), ">", const(0))], "exit": []},
            "label": "cci long",
        },
        timeframe=Timeframe.D1,
        talib_functions=fake,  # type: ignore[arg-type]
    )
    history = bars([str(100 + i) for i in range(40)])
    signals = strat.on_bar(history[-1], ctx_of(history, fake))
    assert signals and signals[0].side is Side.BUY
    assert "CCI(timeperiod=14)" in signals[0].reason


# ----------------------------------------------------------------------
# 실제 TA-Lib 연결
# ----------------------------------------------------------------------
talib = pytest.importorskip("talib", reason="TA-Lib is an optional extra (uv sync --extra talib)")

from qus.adapters.indicators.talib_functions import TalibFunctions  # noqa: E402


@pytest.fixture(scope="module")
def real():
    return TalibFunctions()


def test_실제_TA_Lib_로_워밍업이_계산된다(real):
    op = parse_operand(ta_op("CCI", timeperiod=20), talib=real)
    assert operand_warmup(op, talib=real) == real.lookback("CCI", {"timeperiod": 20})


def test_실제_TA_Lib_로_전략이_신호를_낸다(real):
    """CCI 가 -100 아래면 매수 — 하락 시계열이므로 실제로 걸려야 한다."""
    strat = RuleStrategy(
        params={
            "rules": {"entry": [cond(ta_op("CCI", timeperiod=14), "<", const(-100))], "exit": []},
            "label": "real cci",
        },
        timeframe=Timeframe.D1,
        talib_functions=real,
    )
    closes = [str(200 - i) for i in range(60)]
    history = bars(closes)
    signals = strat.on_bar(history[-1], ctx_of(history, real))
    assert signals, "지속 하락이면 CCI 가 -100 아래여야 한다"
    assert signals[0].side is Side.BUY


def test_실제_TA_Lib_의_다중_출력_성분(real):
    from qus.core.strategy.rules import _series

    history = bars([str(100 + (i % 7)) for i in range(80)])
    ctx = ctx_of(history, real)
    line = _series(parse_operand(ta_op("MACD.macd"), talib=real), ctx)
    signal = _series(parse_operand(ta_op("MACD.macdsignal"), talib=real), ctx)
    assert len(line) == len(signal) == 80
    assert not math.isnan(line[-1]) and not math.isnan(signal[-1])
    assert line[-1] != signal[-1]


# ----------------------------------------------------------------------
# 배선 — 구성 지점과 엔진이 실제로 이어져 있는가
# ----------------------------------------------------------------------
def _costs():
    """`tests/unit/test_backtest_engine.py::make_costs` 와 같은 값 (KIS 25bp)."""
    from qus.adapters.broker.sim_broker import SimCosts

    return SimCosts(
        commission_bps=D("25"),
        min_commission_usd=D("0"),
        sec_fee_bps=D("0.206"),
        taf_per_share_usd=D("0.000166"),
        slippage_bps_daily=D("5"),
        slippage_bps_intraday=D("10"),
    )


def _sim_broker():
    from qus.adapters.broker.sim_broker import SimBroker

    return SimBroker(costs=_costs())


def test_RuleStrategy_는_생성자로_받겠다고_선언한다():
    """구성 지점이 이 플래그를 보고 넘길지 결정한다. 꺼지면 TA-Lib 규칙이 전부 깨진다."""
    from qus.core.strategy.sma_cross import SmaCross

    assert RuleStrategy.wants_talib_functions is True
    # 다른 전략은 받지 않는다 — 베이스 생성자 규약이 (params, timeframe) 이다.
    assert SmaCross.wants_talib_functions is False


def test_두_엔진이_같은_자리에_배선돼_있다():
    """★ 대칭성. 한쪽만 ctx 에 넣으면 백테스트와 라이브가 다른 것을 본다 (ARCHITECTURE §8)."""
    import inspect

    from qus.engine.backtest import BacktestEngine
    from qus.engine.live import LiveEngine

    for engine in (BacktestEngine, LiveEngine):
        params = inspect.signature(engine.__init__).parameters
        assert "talib_functions" in params, engine.__name__
        assert params["talib_functions"].default is None, engine.__name__


def test_BacktestEngine_이_ctx_에_넣어준다(fake):
    """엔진이 전달하지 않으면 `require_talib()` 이 실패해 전략이 통째로 안 돈다."""
    from decimal import Decimal as Dec

    from qus.engine.backtest import BacktestEngine

    strat = RuleStrategy(
        params={"rules": {"entry": [cond(ta_op("CCI", timeperiod=14), ">", const(0))], "exit": []}},
        timeframe=Timeframe.D1,
        talib_functions=fake,  # type: ignore[arg-type]
    )
    result = BacktestEngine(
        strat,
        _sim_broker(),
        NumpyIndicators(),
        initial_cash=Dec("100000"),
        talib_functions=fake,  # type: ignore[arg-type]
    ).run(bars([str(100 + i) for i in range(40)]))

    # 가짜가 실제로 불렸다 = ctx 를 타고 전략까지 갔다.
    assert any(name == "CCI" for name, _ in fake.calls)
    assert result.fill_count >= 1


def test_엔진이_주입하지_않으면_전략이_시끄럽게_실패한다(fake):
    from decimal import Decimal as Dec

    from qus.engine.backtest import BacktestEngine

    strat = RuleStrategy(
        params={"rules": {"entry": [cond(ta_op("CCI", timeperiod=14), ">", const(0))], "exit": []}},
        timeframe=Timeframe.D1,
        talib_functions=fake,  # type: ignore[arg-type]
    )
    with pytest.raises(StrategyError, match="TA-Lib"):
        BacktestEngine(strat, _sim_broker(), NumpyIndicators(), initial_cash=Dec("100000")).run(
            bars([str(100 + i) for i in range(40)])
        )


# ----------------------------------------------------------------------
# 규칙이 TA-Lib 을 요구하는가 (그룹 게이트 8번의 근거)
# ----------------------------------------------------------------------
def test_raw_uses_talib():
    """검증하지 않고 종류만 훑는다 — 프리셋의 유효성은 만들 때 이미 봤다."""
    from qus.core.strategy.rules import raw_uses_talib

    assert raw_uses_talib({"entry": [cond(ta_op("CCI"), ">", const(0))], "exit": []})
    assert raw_uses_talib({"entry": [], "exit": [cond(const(0), "<", ta_op("OBV"))]})
    assert not raw_uses_talib({"entry": [cond(ind_rsi(), "<", const(30))], "exit": []})
    assert not raw_uses_talib({"entry": [], "exit": []})


def test_raw_uses_talib_은_이상한_모양에도_안_터진다():
    """★ 게이트에서 부르는 함수다. 여기서 예외가 나면 시작 버튼이 통째로 죽는다.

    프리셋은 만들 때 검증되지만, 손으로 고친 YAML 이 들어올 수 있다.
    "TA-Lib 이 필요한가"의 답은 그 경우에도 나와야 한다(모르면 False).
    """
    from qus.core.strategy.rules import raw_uses_talib

    for broken in (
        {},
        {"entry": None, "exit": None},
        {"entry": "not-a-list"},
        {"entry": [None, 3, "x"]},
        {"entry": [{"left": None, "right": 5}]},
        {"entry": [{"left": {"kind": None}}]},
    ):
        assert raw_uses_talib(broken) is False


def test_raw_uses_talib_은_대소문자를_가리지_않는다():
    from qus.core.strategy.rules import raw_uses_talib

    assert raw_uses_talib({"entry": [{"left": {"kind": "TALIB", "name": "CCI"}}], "exit": []})
