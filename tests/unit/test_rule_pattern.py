"""차트 패턴을 규칙 빌더에서 쓸 수 있는가 — `kind="pattern"` 피연산자.

## 왜 이 배선이 필요한가

패턴 20종을 옮겨 놓아도 규칙 빌더가 부르지 못하면 **전략에서 쓸 수 없다.**
자바에서 "더블탑이 나오면 판다"를 고르고 왔는데 여기서 그 조건을 적을 방법이
없으면, 옮긴 900줄이 죽은 코드다.

## 출력이 `±100`/`0` 이라 `const 0` 과 비교한다

`CandlestickSet` 과 같은 규약이다. 그래서 새 연산자를 만들지 않는다:

- 강세 패턴 성립 → `pattern(...) > 0`
- 약세 패턴 성립 → `pattern(...) < 0`

`cross_above 0` 도 그대로 뜻이 통한다 — "직전 봉엔 없었는데 지금 생겼다".

## 배선이 빠지면 조용히 넘어가지 않는다

`ChartPatterns` 는 표준 라이브러리만 쓰므로 `None` 이면 설치 문제가 아니라
**배선 누락**이다. 그때 어림값으로 때우면 "패턴 조건이 한 번도 참이 되지 않는
전략"이 되고, 전략이 틀린 건지 배선이 빠진 건지 구분할 수 없다. 그래서
워밍업 계산과 평가 양쪽이 예외를 던진다 — 아래 두 테스트가 그것을 못박는다.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from qus.adapters.indicators.chart_patterns import ChartPatterns
from qus.adapters.indicators.numpy_set import NumpyIndicators
from qus.core.errors import StrategyError, ValidationError
from qus.core.models import Bar, Side, Timeframe
from qus.core.strategy.context import StrategyContext
from qus.core.strategy.rules import (
    RuleStrategy,
    available_patterns,
    evaluate,
    operand_warmup,
    parse_condition,
    parse_operand,
)

D = Decimal
NOW = datetime(2026, 8, 2, tzinfo=UTC)
PATTERNS = ChartPatterns()


def flag_closes() -> list[Decimal]:
    """`test_chart_patterns.py` 의 불플래그 시계열과 같은 모양 (30봉).

    깃대 0~13 상승 → 깃발 14~28 횡보 → 29봉에서 깃발 고가 돌파.
    """
    pole = [100 + i * 3 for i in range(14)]
    flat = pole[-1] - 4
    return [D(v) for v in [*pole, *([flat] * 15), pole[-1] + 14]]


def bars(closes: list[Decimal]) -> list[Bar]:
    return [
        Bar(
            symbol="AAPL",
            ts=NOW + timedelta(minutes=15 * i),
            tf=Timeframe.M15,
            open=c,
            high=c + 1,
            low=c - 1,
            close=c,
            volume=D(1000),
        )
        for i, c in enumerate(closes)
    ]


def ctx(history: list[Bar], *, patterns: object = PATTERNS) -> StrategyContext:
    return StrategyContext(
        now=history[-1].ts,
        history=history,
        positions={},
        equity_usd=D(100000),
        cash_usd=D(100000),
        indicators=NumpyIndicators(),
        params={},
        patterns=patterns,  # type: ignore[arg-type]
    )


def cond(name: str, op: str = ">", value: float = 0, args: dict | None = None) -> object:
    return parse_condition(
        {
            "left": {"kind": "pattern", "name": name, "args": args or {}},
            "op": op,
            "right": {"kind": "const", "value": value},
        },
        patterns=PATTERNS,
    )


# ----------------------------------------------------------------------
# 파싱
# ----------------------------------------------------------------------
def test_패턴_피연산자를_읽는다():
    operand = parse_operand({"kind": "pattern", "name": "double_top"}, patterns=PATTERNS)

    assert operand.kind == "pattern"
    assert operand.name == "double_top"
    assert operand.args == {}


def test_모르는_패턴_이름은_거부한다():
    with pytest.raises(ValidationError, match="모르는 차트 패턴"):
        parse_operand({"kind": "pattern", "name": "무지개바닥"}, patterns=PATTERNS)


def test_오타난_인자를_거부한다():
    """★ 조용히 무시하면 사용자가 바꿨다고 믿는 값이 반영되지 않는다.

    자바에서 `lookbackBars=40` 으로 본 전략을 여기서 `lookback_bars` 로 적으면,
    거부하지 않는 한 기본값 60 으로 도는 **다른 전략**이 된다.
    """
    with pytest.raises(StrategyError, match="모르는 인자"):
        parse_operand(
            {"kind": "pattern", "name": "double_top", "args": {"lookback_bars": 40}},
            patterns=PATTERNS,
        )


def test_인자는_숫자여야_한다():
    with pytest.raises(StrategyError, match="숫자여야"):
        parse_operand(
            {"kind": "pattern", "name": "double_top", "args": {"lookbackBars": "60"}},
            patterns=PATTERNS,
        )


def test_이름이_비면_거부한다():
    with pytest.raises(StrategyError, match="name 이 필요"):
        parse_operand({"kind": "pattern"}, patterns=PATTERNS)


def test_포트가_없으면_구조만_본다():
    """프리셋 **목록**은 배선 없이도 읽혀야 한다. 실행은 따로 막는다."""
    operand = parse_operand({"kind": "pattern", "name": "없는패턴"}, patterns=None)

    assert operand.name == "없는패턴"


# ----------------------------------------------------------------------
# 워밍업
# ----------------------------------------------------------------------
def test_워밍업은_패턴이_알려주는_값이다():
    operand = parse_operand({"kind": "pattern", "name": "double_top"}, patterns=PATTERNS)

    assert operand_warmup(operand, patterns=PATTERNS) == PATTERNS.lookback("double_top")


def test_인자를_바꾸면_워밍업도_바뀐다():
    operand = parse_operand(
        {"kind": "pattern", "name": "double_top", "args": {"lookbackBars": 30}},
        patterns=PATTERNS,
    )

    assert operand_warmup(operand, patterns=PATTERNS) == 31


def test_시작_가드가_lookbackBars_가_아닌_패턴도_맞는다():
    """불플래그는 `poleMaxBars + flagMaxBars + 3` 이다. 어림잡으면 틀린다."""
    operand = parse_operand({"kind": "pattern", "name": "bull_flag"}, patterns=PATTERNS)

    assert operand_warmup(operand, patterns=PATTERNS) == 29


def test_포트_없이_워밍업을_계산하려_하면_실패한다():
    operand = parse_operand({"kind": "pattern", "name": "double_top"}, patterns=PATTERNS)

    with pytest.raises(StrategyError, match="배선 누락"):
        operand_warmup(operand, patterns=None)


# ----------------------------------------------------------------------
# 평가
# ----------------------------------------------------------------------
def test_패턴이_성립한_봉에서_참이_된다():
    history = bars(flag_closes())

    assert evaluate(cond("bull_flag"), ctx(history)) is True


def test_성립하지_않은_봉에서는_거짓이다():
    history = bars(flag_closes()[:-1])  # 돌파 봉을 뺀다

    assert evaluate(cond("bull_flag"), ctx(history)) is False


def test_약세_패턴은_0보다_작다():
    """방향이 뒤집히면 `> 0` 이 영영 참이 되지 않는다 — 부호를 못박는다."""
    highs, lows, closes = [], [], []
    for i in range(42):
        amp = i * 1.2
        highs.append(100 + amp if i % 4 == 1 else 100.0)
        lows.append(100 - amp if i % 4 == 3 else 100.0)
        closes.append(100.0)
    closes[-1] = 1.0

    series = PATTERNS.series("broadening_top", highs, lows, closes, {"lookbackBars": 40})

    assert series[-1] == -100.0


def test_배선이_빠지면_평가에서_실패한다():
    history = bars(flag_closes())

    with pytest.raises(StrategyError, match="배선 누락"):
        evaluate(cond("bull_flag"), ctx(history, patterns=None))


# ----------------------------------------------------------------------
# 전략으로 쓰기
# ----------------------------------------------------------------------
def strategy() -> RuleStrategy:
    return RuleStrategy(
        params={
            "rules": {
                "entry": [
                    {
                        "left": {"kind": "pattern", "name": "bull_flag"},
                        "op": ">",
                        "right": {"kind": "const", "value": 0},
                    }
                ],
                "exit": [
                    {
                        "left": {"kind": "pattern", "name": "double_top"},
                        "op": "<",
                        "right": {"kind": "const", "value": 0},
                    }
                ],
            },
            "stop_pct": D("0.05"),
        },
        timeframe=Timeframe.M15,
        chart_patterns=PATTERNS,
    )


def test_전략의_워밍업은_가장_늦은_패턴을_따른다():
    """더블탑(61) 이 불플래그(29) 보다 늦다. + 2 는 교차 판정용."""
    assert strategy().warmup_bars == 63


def test_패턴_전략이_매수_신호를_낸다():
    # ★ 워밍업(63)을 채워야 한다. 베이스의 가드가 `history < warmup_bars` 를
    # 막으므로, 30봉짜리 깃발 시계열만으로는 `on_bar` 가 아무것도 내지 않는다.
    # 앞에 붙인 평평한 봉은 깃발 판정에 영향이 없다 — 판정 구간이 현재 봉에서
    # 역산되기 때문이다.
    history = bars([D(100)] * 40 + flag_closes())

    signals = strategy().on_bar(history[-1], ctx(history))

    assert [s.side for s in signals] == [Side.BUY]
    assert "bull_flag" in signals[0].reason


def test_패턴_전략을_포트_없이_만들면_생성에서_실패한다():
    """워밍업이 `__init__` 에서 확정되므로 여기서 걸린다 — 엔진까지 못 간다."""
    with pytest.raises(StrategyError, match="배선 누락"):
        RuleStrategy(
            params={
                "rules": {
                    "entry": [
                        {
                            "left": {"kind": "pattern", "name": "bull_flag"},
                            "op": ">",
                            "right": {"kind": "const", "value": 0},
                        }
                    ],
                    "exit": [],
                },
                "stop_pct": D("0.05"),
            },
            timeframe=Timeframe.M15,
        )


# ----------------------------------------------------------------------
# 화면에 알려주기
# ----------------------------------------------------------------------
def test_화면은_패턴과_기본값을_받는다():
    listing = available_patterns(PATTERNS)

    assert len(listing) == 20
    # 기본값까지 준다 — 자바에서 본 값과 다른지 눈으로 확인할 수 있어야 한다.
    assert listing["double_top"]["lookbackBars"] == 60


def test_포트가_없으면_빈_목록이다():
    assert available_patterns(None) == {}


def test_기본값을_고쳐도_원본이_변하지_않는다():
    listing = available_patterns(PATTERNS)
    listing["double_top"]["lookbackBars"] = 1

    assert PATTERNS.params("double_top")["lookbackBars"] == 60


# ----------------------------------------------------------------------
# 프리셋으로 저장하기
# ----------------------------------------------------------------------
def preset_body(operand: dict, name: str = "p") -> dict:
    return {
        "name": name,
        "timeframe": "1d",
        "stop_pct": "0.05",
        "rules": {
            "entry": [{"left": operand, "op": ">", "right": {"kind": "const", "value": 0}}],
            "exit": [],
        },
    }


def test_패턴_전략을_프리셋으로_저장한다(tmp_path):
    from datetime import datetime as _dt

    from qus.web.service import create_preset

    out = create_preset(
        preset_body({"kind": "pattern", "name": "bull_flag"}, "pattern_ok"),
        directory=tmp_path,
        now=_dt.now(UTC),
    )

    assert out["preset"] == "pattern_ok"
    # 검증 기록은 자바에서 온다 — 저장만으로는 자동매매에 못 들어간다 (게이트 4).
    assert out["validated"] is False


@pytest.mark.parametrize(
    ("operand", "message"),
    [
        ({"kind": "pattern", "name": "없는패턴"}, "모르는 차트 패턴"),
        ({"kind": "pattern", "name": "double_top", "args": {"lookback_bars": 40}}, "모르는 인자"),
    ],
)
def test_저장_시점에_패턴_오타를_잡는다(tmp_path, operand, message):
    """★ 실측 결함: `create_preset` 이 `patterns=` 없이 검증하고 있었다.

    그러면 오타난 패턴 이름이 **저장까지 통과하고** 자동매매를 시작한 뒤에야
    터진다. 그때는 "전략이 신호를 안 낸다"로 보이므로 원인을 찾기 어렵다.

    TA-Lib 과 달리 차트 패턴은 설치가 필요 없으므로 **언제나** 검증할 수 있다.
    """
    from datetime import datetime as _dt

    from qus.core.errors import QusError
    from qus.web.service import create_preset

    with pytest.raises(QusError, match=message):
        create_preset(preset_body(operand), directory=tmp_path, now=_dt.now(UTC))
