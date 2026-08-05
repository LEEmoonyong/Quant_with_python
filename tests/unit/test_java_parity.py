"""자바에서 고른 전략을 파이썬에 옮겨 적을 수 있는가 — `docs/JAVA_RULE_PARITY.md` 검증.

## 왜 이 파일이 있나

전략은 **자바에서 고르고** 집행은 **파이썬에서** 한다 (D-019). 그래서 자바에서
고를 수 있는 것은 파이썬이 전부 표현할 수 있어야 한다. 한쪽만 늘어나면 그
워크플로가 그 지점에서 끊긴다 — 실제로 두 번 끊겼다(차트 패턴 20종, 캔들패턴 61종).

대조표는 문서에 있지만 **문서는 썩는다.** 여기서 표에 적힌 파이썬 표현을 실제로
파싱해 보므로, 표만 고치고 코드를 안 고치면 바로 드러난다.

## 무엇을 검증하고 무엇을 검증하지 않나

**검증한다:** 표의 파이썬 표현이 파싱되고, 규칙이 요구하는 지표가 실제로 있는가.

**검증하지 않는다:** 두 구현이 같은 값을 내는가. 그건 지표 단위로 따로 본다
(TA-Lib 은 자바 쪽 `TaLibParityTest` 가 1e-9 로, 차트 패턴은
`test_chart_patterns.py` 가 자바 기본값·경계를 못박는다).
"""

import pytest

from qus.adapters.indicators.chart_patterns import ChartPatterns
from qus.core.strategy.rules import parse_rules

talib_functions = pytest.importorskip(
    "qus.adapters.indicators.talib_functions",
    reason="자바 대조표는 TA-Lib 함수를 쓴다 (선택 설치)",
)
talib_candles = pytest.importorskip("qus.adapters.indicators.talib_candles")

TA = talib_functions.TalibFunctions()
CD = talib_candles.TalibCandlesticks()
PT = ChartPatterns()


def ind(name: str, **args: float) -> dict:
    return {"kind": "indicator", "name": name, "args": args}


def ta(name: str, **args: float) -> dict:
    return {"kind": "talib", "name": name, "args": args}


def px(name: str) -> dict:
    return {"kind": "price", "name": name}


def const(value: float) -> dict:
    return {"kind": "const", "value": value}


def win(name: str, *, mult: float = 1.0, **args: float) -> dict:
    """`mult` 은 `args` 가 아니라 피연산자 최상위다."""
    out: dict = {"kind": "window", "name": name, "args": args}
    if mult != 1.0:
        out["mult"] = mult
    return out


def shift(operand: dict, offset: int) -> dict:
    """N봉 전의 값. 자바의 `bars.get(i - N)` 에 해당한다."""
    return {**operand, "offset": offset}


def cond(left: dict, op: str, right: dict) -> dict:
    return {"left": left, "op": op, "right": right}


MACD = {"fast": 12, "slow": 26, "signal": 9}
STOCH = {"fastk": 14, "slowk": 3, "slowd": 3}
BB = {"period": 20, "nbdev": 2}

#: (자바 규칙 id, 그 규칙의 파이썬 표현). `docs/JAVA_RULE_PARITY.md` 와 짝이다.
CASES: list[tuple[str, dict]] = [
    # -- 추세 · 이동평균 -----------------------------------------------
    ("SMA_CROSSOVER", cond(ind("sma", period=5), "cross_above", ind("sma", period=20))),
    ("MA_CROSS_DOWN", cond(ind("sma", period=5), "cross_below", ind("sma", period=20))),
    ("EMA_CROSSOVER", cond(ind("ema", period=5), "cross_above", ind("ema", period=20))),
    ("EMA_CROSS_DOWN", cond(ind("ema", period=5), "cross_below", ind("ema", period=20))),
    ("GOLDEN_CROSS", cond(ind("sma", period=50), "cross_above", ind("sma", period=200))),
    ("EMA_50_200_ALIGN", cond(ind("ema", period=50), ">", ind("ema", period=200))),
    ("PRICE_CROSSES_ABOVE_SMA", cond(px("close"), "cross_above", ind("sma", period=20))),
    ("PRICE_CROSSES_ABOVE_EMA", cond(px("close"), "cross_above", ind("ema", period=20))),
    ("PRICE_ABOVE_MA_TREND", cond(px("close"), ">", ind("sma", period=200))),
    # ★ 청산 쪽 `PRICE_CLOSES_BELOW_*` 와 `CCI_DROPS_BELOW_*` 는 자바가 `LT` 를
    # 넘긴다 — **교차가 아니라 단순 비교**다. 교차로 적으면 한 번만 나가고,
    # 단순 비교는 조건이 유지되는 내내 참이다.
    ("PRICE_CLOSES_BELOW_SMA", cond(px("close"), "<", ind("sma", period=20))),
    ("PRICE_CLOSES_BELOW_EMA", cond(px("close"), "<", ind("ema", period=20))),
    # -- 오실레이터 -----------------------------------------------------
    # ★ 자바 `RsiOversoldEntryRule` 은 **되돌림이 기본**이다(`requireRebound=true`):
    #   wasInOversold && rsi > oversold && rsi < overbought
    # "rsi < 30" 한 줄로 적으면 자바가 사지 않는 자리에서 파이썬이 산다.
    ("RSI_OVERSOLD_REVERSAL(1)", cond(ind("rsi", period=14), "cross_above", const(30))),
    ("RSI_OVERSOLD_REVERSAL(2)", cond(ind("rsi", period=14), "<", const(70))),
    # 되돌림을 끄면 한 줄이지만 경계가 `<=` 다 (자바 `rsi <= oversold`).
    ("RSI(되돌림 끔)", cond(ind("rsi", period=14), "<=", const(30))),
    ("RSI_CENTERLINE_CROSS_UP", cond(ind("rsi", period=14), "cross_above", const(50))),
    ("RSI_OVERBOUGHT_EXIT", cond(ind("rsi", period=14), ">=", const(70))),
    (
        "STOCH_K_CROSSES_ABOVE_D",
        cond(ind("stoch.k", **STOCH), "cross_above", ind("stoch.d", **STOCH)),
    ),
    ("STOCH_OVERSOLD_REBOUND", cond(ind("stoch.k", **STOCH), "cross_above", const(20))),
    # ★ 이름과 달리 80 이 아니라 **%D** 와 비교한다 (`STOCH_K_MINUS_D` x↓ 0).
    (
        "STOCH_OVERBOUGHT_CROSS",
        cond(ind("stoch.k", **STOCH), "cross_below", ind("stoch.d", **STOCH)),
    ),
    (
        "MACD_CROSSES_ABOVE_SIGNAL",
        cond(ind("macd.line", **MACD), "cross_above", ind("macd.signal", **MACD)),
    ),
    (
        "MACD_BEARISH_CROSS",
        cond(ind("macd.line", **MACD), "cross_below", ind("macd.signal", **MACD)),
    ),
    ("MACD_CROSSES_ABOVE_ZERO", cond(ind("macd.line", **MACD), "cross_above", const(0))),
    ("MACD_BELOW_ZERO", cond(ind("macd.line", **MACD), "<", const(0))),
    # ★ 이름은 100 인데 자바가 넘기는 기준값은 -100 이다. 이름만 보고 적으면 다른 전략이 된다.
    ("CCI_CROSSES_ABOVE_100", cond(ta("CCI", timeperiod=14), "cross_above", const(-100))),
    ("CCI_CROSSES_ABOVE_ZERO", cond(ta("CCI", timeperiod=14), "cross_above", const(0))),
    ("CCI_DROPS_BELOW_100", cond(ta("CCI", timeperiod=14), "<", const(100))),
    ("CCI_DROPS_BELOW_ZERO", cond(ta("CCI", timeperiod=14), "<", const(0))),
    ("ADX_TREND_STRENGTH", cond(ind("adx", period=14), ">", const(25))),
    ("ADX_WEAK_TREND", cond(ind("adx", period=14), "<", const(20))),
    ("ROC_TURNS_POSITIVE", cond(ta("ROC", timeperiod=10), "cross_above", const(0))),
    ("MOMENTUM_ABOVE_THRESHOLD", cond(ta("MOM", timeperiod=10), ">", const(0))),
    # -- 볼린저 ---------------------------------------------------------
    ("BOLLINGER_LOWER_REBOUND", cond(px("close"), "cross_above", ind("bbands.lower", **BB))),
    ("BOLLINGER_UPPER_TOUCH", cond(px("close"), ">=", ind("bbands.upper", **BB))),
    ("BB_MEAN_REVERSION", cond(px("close"), "cross_above", ind("bbands.middle", **BB))),
    # -- 돌파 · 거래량 ---------------------------------------------------
    # ★ `useCloseOnly` 면 **저항선이 낮아지지 않았을 것**도 함께 본다:
    #   close > highest(20) && highest(20) >= highest(21)
    ("BREAKOUT(1)", cond(px("close"), ">", win("highest", period=20))),
    (
        "BREAKOUT(2)",
        cond(win("highest", period=20), ">=", win("highest", period=21)),
    ),
    ("N_DAY_BREAKOUT_55", cond(px("close"), ">", win("highest", period=55))),
    # ★ 자바는 `resistance * (1 + breakoutConfirmPct)` 다 — **100 으로 나누지
    # 않는다.** 이름이 `Pct` 지만 0.5 는 0.5% 가 아니라 50% 다. 경계도 `>=` 다.
    (
        "BREAKOUT(확인폭 0.5)",
        cond(px("close"), ">=", win("highest", period=20, mult=1.5)),
    ),
    # -- offset 이 있어야 적을 수 있는 것들 -------------------------------
    ("OBV_RISING", cond(ta("OBV"), ">", shift(ta("OBV"), 5))),
    (
        "ATR_RATIO(BOLLINGER_SQUEEZE / ATR_EXPANSION)",
        cond(ind("atr", period=14), ">", {**shift(ind("atr", period=14), 10), "mult": 1.5}),
    ),
    ("INSIDE_BAR_BREAKOUT(1)", cond(shift(px("high"), 1), "<", shift(px("high"), 2))),
    ("INSIDE_BAR_BREAKOUT(2)", cond(shift(px("low"), 1), ">", shift(px("low"), 2))),
    ("INSIDE_BAR_BREAKOUT(3)", cond(px("close"), ">", shift(px("high"), 2))),
    (
        "HIGHER_HIGH_BREAKOUT(1)",
        cond(win("highest", period=10), ">", shift(win("highest", period=10), 10)),
    ),
    ("HIGHER_HIGH_BREAKOUT(2)", cond(px("close"), ">", win("highest", period=10))),
    ("BREAKOUT_FAILURE", cond(px("close"), "<", win("lowest", period=20))),
    ("VOLUME_SPIKE_BREAKOUT", cond(px("volume"), ">=", win("avg_volume", period=20, mult=1.5))),
    # -- 패턴 -----------------------------------------------------------
    ("DOUBLE_TOP", cond({"kind": "pattern", "name": "double_top"}, "<", const(0))),
    ("TALIB:CDLDOJI", cond({"kind": "candle", "name": "CDLDOJI"}, ">", const(0))),
    # -- 재무 -----------------------------------------------------------
    # ⚠️ 표현은 되지만 **자바 TTM 계산이 틀렸다** (연간·분기를 섞어 더한다).
    # 자세한 것은 문서의 "재무 지표" 절과 `test_fundamentals.py`.
    ("PER", cond({"kind": "fundamental", "name": "per"}, "<", const(15))),
    ("EPS", cond({"kind": "fundamental", "name": "eps"}, ">", const(5))),
]


@pytest.mark.parametrize(("java_id", "rule"), CASES, ids=[c[0] for c in CASES])
def test_자바_규칙을_파이썬으로_적을_수_있다(java_id, rule):
    """★ 표에 적힌 표현이 실제로 파싱되는가. 문서만 고치면 여기서 걸린다."""
    spec = parse_rules({"entry": [rule], "exit": []}, talib=TA, patterns=PT, candles=CD)

    assert len(spec.entry) == 1, java_id
    # 사람이 읽을 수 있어야 리포트에서 "왜 이 신호가 났나"를 추적할 수 있다.
    assert spec.entry[0].describe()


def test_대조표가_비어_있지_않다():
    """★ 누가 CASES 를 비우면 위 테스트가 0건으로 통과한다. 그걸 막는다."""
    assert len(CASES) >= 51


# ----------------------------------------------------------------------
# ❌ 옮길 수 없는 것 — **여기 적힌 이유가 사라지면 이 테스트를 지우고 표에 넣을 것**
# ----------------------------------------------------------------------
def test_offset_은_음수를_받지_않는다():
    """미래 봉을 가리키는 셈이라 look-ahead 다. 자료구조로 막는다."""
    from qus.core.errors import StrategyError

    with pytest.raises(StrategyError, match="0 이상의 정수"):
        parse_rules(
            {"entry": [cond(px("close"), ">", shift(px("high"), -1))], "exit": []},
            talib=TA,
            patterns=PT,
            candles=CD,
        )


def test_재무_지표는_기술적_지표가_아니다():
    """`kind="indicator"` 로는 안 된다 — `kind="fundamental"` 을 써야 한다.

    봉에서 계산되는 값이 아니므로 같은 자리에 두지 않았다. 위 CASES 에 올바른
    표현이 있다.
    """
    from qus.core.errors import StrategyError

    for name in ("per", "eps"):
        with pytest.raises(StrategyError, match="모르는 지표"):
            parse_rules(
                {"entry": [cond(ind(name, period=1), ">", const(10))], "exit": []},
                talib=TA,
                patterns=PT,
                candles=CD,
            )
