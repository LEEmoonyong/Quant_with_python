"""캔들패턴을 규칙 빌더에서 쓸 수 있는가 — `kind="candle"` 피연산자.

## 왜 필요했나 (실측 2026-08-03)

자바 쪽에 TA-Lib 호환 지표를 이식하면서 **캔들패턴 61종이 자바 빌더에 노출됐다.**
그런데 파이썬 규칙 빌더에는 `candle` 종류가 없어서, 자바에서 "장악형이 나오면
산다"를 골라 와도 **여기에 옮겨 적을 방법이 없었다.**

전략은 자바에서 고르고 집행은 여기서 한다. 저쪽에서 고를 수 있는데 이쪽에서
표현할 수 없으면 그 워크플로가 그 지점에서 끊긴다. 차트 패턴 20종에서 고쳤던
것과 같은 결함이고 방향만 반대다.

## `kind="pattern"` 과 무엇이 다른가

출력 규약이 같아서(`±100`/`0`) 연산자는 늘지 않는다. 다른 것은 **포트의 성격**이다:

| | `pattern` (차트 20종) | `candle` (TA-Lib 61종) |
|---|---|---|
| 구현 | 표준 라이브러리 | TA-Lib 필수 |
| `None` 의 뜻 | 배선 누락 (버그) | 미설치 (정상) |
| 안내 문구 | "patterns= 를 넘길 것" | "uv sync --extra talib" |
| 그룹 게이트 8 | 무관 | **걸린다** |

## penetration

61개 중 **7개만** 인자를 받는다. 자바도 같은 7개에 같은 이름으로 노출하므로,
여기서 못 받으면 자바에서 조정한 값이 조용히 기본값으로 뭉개진다.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from qus.adapters.indicators.numpy_set import NumpyIndicators
from qus.core.errors import StrategyError, ValidationError
from qus.core.models import Bar, Timeframe
from qus.core.strategy.context import StrategyContext
from qus.core.strategy.rules import (
    RuleStrategy,
    available_candles,
    evaluate,
    operand_warmup,
    parse_condition,
    parse_operand,
    raw_uses_talib,
)

talib_candles = pytest.importorskip(
    "qus.adapters.indicators.talib_candles",
    reason="캔들패턴은 TA-Lib 선택 설치다 (D-015)",
)
CANDLES = talib_candles.TalibCandlesticks()

D = Decimal
NOW = datetime(2026, 8, 3, tzinfo=UTC)


def bars(ohlc: list[tuple[str, str, str, str]]) -> list[Bar]:
    return [
        Bar(
            symbol="AAPL",
            ts=NOW + timedelta(days=i),
            tf=Timeframe.D1,
            open=D(o),
            high=D(h),
            low=D(low),
            close=D(c),
            volume=D(1000),
        )
        for i, (o, h, low, c) in enumerate(ohlc)
    ]


def morning_star() -> list[Bar]:
    """샛별형이 마지막 봉에서 성립하는 시계열.

    ① 긴 음봉 → ② 갭 하락한 작은 몸통 → ③ 첫 봉 몸통 안으로 깊이 되돌린 양봉.
    앞쪽은 평평하게 채운다 — TA-Lib 이 "몸통이 길다"를 **직전 N봉 평균 대비**로
    판정하므로 기준선이 필요하다.
    """
    flat = [("100", "100.5", "99.5", "100")] * 20
    return bars(
        [
            *flat,
            ("100", "100.5", "88", "88.5"),  # ① 긴 음봉
            ("87", "87.5", "86", "86.5"),  # ② 갭 하락, 작은 몸통
            ("87", "97", "86.5", "96"),  # ③ 깊이 되돌린 양봉
        ]
    )


def ctx(history: list[Bar], *, candles: object = CANDLES) -> StrategyContext:
    return StrategyContext(
        now=history[-1].ts,
        history=history,
        positions={},
        equity_usd=D(100000),
        cash_usd=D(100000),
        indicators=NumpyIndicators(),
        params={},
        candles=candles,  # type: ignore[arg-type]
    )


def cond(name: str, op: str = ">", value: float = 0, args: dict | None = None) -> object:
    return parse_condition(
        {
            "left": {"kind": "candle", "name": name, "args": args or {}},
            "op": op,
            "right": {"kind": "const", "value": value},
        },
        candles=CANDLES,
    )


# ----------------------------------------------------------------------
# 파싱
# ----------------------------------------------------------------------
def test_캔들패턴_피연산자를_읽는다():
    operand = parse_operand({"kind": "candle", "name": "CDLENGULFING"}, candles=CANDLES)

    assert operand.kind == "candle"
    assert operand.name == "CDLENGULFING"


def test_소문자로_적어도_같은_규칙이_된다():
    """자바 화면은 `TALIB:CDLDOJI` 로 대문자를 준다. 어느 쪽으로 적어도 같아야 한다."""
    lower = parse_operand({"kind": "candle", "name": "cdldoji"}, candles=CANDLES)
    upper = parse_operand({"kind": "candle", "name": "CDLDOJI"}, candles=CANDLES)

    assert lower == upper


def test_모르는_이름은_거부한다():
    with pytest.raises(ValidationError, match="unknown candlestick pattern"):
        parse_operand({"kind": "candle", "name": "CDLNOPE"}, candles=CANDLES)


def test_인자를_안_받는_패턴에_인자를_주면_거부한다():
    with pytest.raises(StrategyError, match="모르는 인자"):
        parse_operand(
            {"kind": "candle", "name": "CDLDOJI", "args": {"penetration": 0.5}},
            candles=CANDLES,
        )


def test_이름이_비면_거부한다():
    with pytest.raises(StrategyError, match="name 이 필요"):
        parse_operand({"kind": "candle"}, candles=CANDLES)


def test_포트가_없으면_구조만_본다():
    """TA-Lib 미설치 기계에서도 프리셋 **목록**은 읽혀야 한다."""
    operand = parse_operand({"kind": "candle", "name": "CDLNOPE"}, candles=None)

    assert operand.name == "CDLNOPE"


# ----------------------------------------------------------------------
# 워밍업
# ----------------------------------------------------------------------
def test_워밍업은_TA_Lib_이_알려주는_값이다():
    operand = parse_operand({"kind": "candle", "name": "CDLMORNINGSTAR"}, candles=CANDLES)

    assert operand_warmup(operand, candles=CANDLES) == CANDLES.lookback("CDLMORNINGSTAR")


def test_패턴마다_워밍업이_다르다():
    """어림잡으면 판정이 아직 안 도는 구간에서 신호가 난다."""
    doji = parse_operand({"kind": "candle", "name": "CDLDOJI"}, candles=CANDLES)
    star = parse_operand({"kind": "candle", "name": "CDLMORNINGSTAR"}, candles=CANDLES)

    assert operand_warmup(doji, candles=CANDLES) != operand_warmup(star, candles=CANDLES)


def test_포트_없이_워밍업을_계산하려_하면_실패한다():
    operand = parse_operand({"kind": "candle", "name": "CDLDOJI"}, candles=CANDLES)

    with pytest.raises(StrategyError, match="extra talib"):
        operand_warmup(operand, candles=None)


# ----------------------------------------------------------------------
# 평가
# ----------------------------------------------------------------------
def test_패턴이_성립한_봉에서_참이_된다():
    assert evaluate(cond("CDLMORNINGSTAR"), ctx(morning_star())) is True


def test_성립하지_않으면_거짓이다():
    flat = bars([("100", "100.5", "99.5", "100")] * 25)

    assert evaluate(cond("CDLMORNINGSTAR"), ctx(flat)) is False


def test_penetration_이_판정을_바꾼다():
    """★ 이 인자를 못 받으면 자바에서 조정한 값이 조용히 기본값으로 뭉개진다.

    되돌림이 얕은 샛별형을 만든다. 기본값(0.3)으로는 안 잡히고, 침투율을 크게
    풀어 주면 잡힌다 — 값이 실제로 결과를 바꾼다는 증거다.
    """
    flat = [("100", "100.5", "99.5", "100")] * 20
    shallow = bars(
        [
            *flat,
            ("100", "100.5", "88", "88.5"),  # 긴 음봉
            ("87", "87.5", "86", "86.5"),  # 갭 하락
            ("87", "90", "86.5", "89.5"),  # 얕게만 되돌린 양봉
        ]
    )

    default = CANDLES.pattern(
        "CDLMORNINGSTAR",
        [b.open for b in shallow],
        [b.high for b in shallow],
        [b.low for b in shallow],
        [b.close for b in shallow],
    )
    loose = CANDLES.pattern(
        "CDLMORNINGSTAR",
        [b.open for b in shallow],
        [b.high for b in shallow],
        [b.low for b in shallow],
        [b.close for b in shallow],
        {"penetration": 0.01},
    )

    assert default[-1] == 0, "기본값으로 잡히면 이 테스트가 아무것도 증명하지 않는다"
    assert loose[-1] == 100


def test_미설치면_시끄럽게_실패한다():
    """조용히 넘어가면 "신호가 한 번도 안 나는 전략"이 되어 원인을 못 찾는다."""
    with pytest.raises(StrategyError, match="extra talib"):
        evaluate(cond("CDLMORNINGSTAR"), ctx(morning_star(), candles=None))


# ----------------------------------------------------------------------
# 전략으로 쓰기
# ----------------------------------------------------------------------
def rules(name: str = "CDLMORNINGSTAR") -> dict:
    return {
        "entry": [
            {
                "left": {"kind": "candle", "name": name},
                "op": ">",
                "right": {"kind": "const", "value": 0},
            }
        ],
        "exit": [],
    }


def test_캔들_전략의_워밍업이_lookback_을_따른다():
    strat = RuleStrategy(
        params={"rules": rules(), "stop_pct": D("0.05")},
        timeframe=Timeframe.D1,
        candles=CANDLES,
    )

    assert strat.warmup_bars == CANDLES.lookback("CDLMORNINGSTAR") + 2


def test_포트_없이_만들면_생성에서_실패한다():
    """워밍업이 `__init__` 에서 확정되므로 엔진까지 가지 못한다."""
    with pytest.raises(StrategyError, match="extra talib"):
        RuleStrategy(params={"rules": rules(), "stop_pct": D("0.05")}, timeframe=Timeframe.D1)


# ----------------------------------------------------------------------
# ★ 그룹 게이트 8 — TA-Lib 요구를 시작 전에 잡는가
# ----------------------------------------------------------------------
def test_캔들_규칙은_TA_Lib_을_요구한다고_보고한다():
    """★ 여기서 False 를 돌려주면 게이트 8이 통과시키고, TA-Lib 없는 기계에서
    세션이 **장중에** 죽는다. 시작 전에 막으라고 만든 게이트가 무력해진다."""
    assert raw_uses_talib(rules()) is True


def test_캔들도_talib_도_없으면_요구하지_않는다():
    plain = {
        "entry": [
            {
                "left": {"kind": "indicator", "name": "rsi", "args": {"period": 14}},
                "op": "<",
                "right": {"kind": "const", "value": 30},
            }
        ],
        "exit": [],
    }

    assert raw_uses_talib(plain) is False


# ----------------------------------------------------------------------
# 화면에 알려주기
# ----------------------------------------------------------------------
def test_화면은_캔들패턴과_기본값을_받는다():
    listing = available_candles(CANDLES)

    assert len(listing) == 61
    # 7개만 인자를 받는다. 나머지는 빈 dict 다.
    assert listing["CDLMORNINGSTAR"] == {"penetration": 0.3}
    assert listing["CDLDOJI"] == {}
    assert sum(1 for v in listing.values() if v) == 7


def test_미설치면_빈_목록이다():
    assert available_candles(None) == {}
