"""조건 조합 전략 — 지표를 엮어 진입/청산 규칙을 만든다.

`sma_cross` 처럼 파이썬으로 쓴 전략과 달리, **설정만으로** 전략을 만들 수 있게
하는 계층이다. 사용자가 화면에서 "RSI(14) < 30 그리고 SMA(20) > SMA(60)" 같은
조건을 조립하면 그것이 그대로 전략이 된다.

## 왜 교차(`cross_above`)가 1급 연산자인가

이 코드베이스의 모든 전략이 같은 원칙을 지킨다: **"지금 A > B" 가 아니라
"직전에는 아니었는데 지금 그렇다"** 를 본다. 전자로 만들면 조건이 유지되는 내내
매 봉 신호가 나가고, 엔진은 그걸 매 봉 주문으로 바꾼다. 그래서 비교 연산자만
주면 사용자가 반드시 그 함정에 빠진다. `cross_above`/`cross_below` 를 처음부터
같은 급으로 제공한다.

## Decimal ↔ float 을 섞지 않는 방법

가격은 `Decimal`, 지표는 `float` 다 (D-007). 두 계열을 비교해야 하는데
`Decimal - float` 은 `TypeError` 다. 그래서 이 모듈은 **뺄셈을 한 번도 하지
않는다.** 교차 판정도 부등호만으로 한다:

```
cross_above := prev_left <= prev_right  AND  cur_left > cur_right
```

파이썬은 `Decimal` 과 `float` 의 **비교**를 정확히 수행하므로 캐스팅이 필요 없고,
core 에서 `float()` 을 부르지 않아도 된다.

## 워밍업

각 피연산자가 요구하는 봉 수 중 가장 큰 값 + 2 다. +2 인 이유는 교차 판정에
직전/현재 두 개의 **유효한** 값이 필요하기 때문이다.

## 두 종류의 지표 — `indicator` 와 `talib`

`kind="indicator"` 는 `IndicatorSet` 의 13개다. numpy·talib 두 구현이 1e-9 로
일치하므로 TA-Lib 없이도 전부 동작한다 (D-010).

`kind="talib"` 은 TA-Lib 함수 99개다. **numpy 짝이 없다.** 그래서 두 가지가 다르다:

1. 계열은 `ctx.require_talib()` 로 얻는다 — 미설치면 시끄럽게 실패한다
2. 워밍업은 TA-Lib 이 알려주는 `lookback` 이다. 손으로 유도해 적으면 99개 중
   어딘가가 틀리고, 틀린 워밍업은 "지표가 아직 NaN 인 구간에서 신호를 내는
   전략"으로 조용히 둔갑한다

2번 때문에 `RuleStrategy` 는 **생성자에서** `TalibFunctionSet` 을 받는다
(`warmup_bars` 가 `__init__` 에서 확정되므로 ctx 를 기다릴 수 없다).
자세한 이유는 `Strategy.wants_talib_functions` 의 docstring 에 있다.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from math import isnan
from typing import ClassVar

from qus.core.errors import StrategyError
from qus.core.models import Bar, Side, Signal, Timeframe
from qus.core.ports import (
    CandlestickSet,
    ChartPatternSet,
    TalibFunctionSet,
)
from qus.core.strategy.base import ParamSpec, Strategy
from qus.core.strategy.context import StrategyContext

#: 지표 이름 → (필요 인자 이름들, 이 지표가 요구하는 최소 봉 수를 계산하는 방법).
#: 여러 계열을 내는 지표는 `.` 으로 성분을 고른다 (`macd.signal`, `bbands.upper`).
_INDICATORS: dict[str, tuple[str, ...]] = {
    "sma": ("period",),
    "ema": ("period",),
    "rsi": ("period",),
    "atr": ("period",),
    "adx": ("period",),
    "macd.line": ("fast", "slow", "signal"),
    "macd.signal": ("fast", "slow", "signal"),
    "macd.hist": ("fast", "slow", "signal"),
    "bbands.upper": ("period", "nbdev"),
    "bbands.middle": ("period", "nbdev"),
    "bbands.lower": ("period", "nbdev"),
    "stoch.k": ("fastk", "slowk", "slowd"),
    "stoch.d": ("fastk", "slowk", "slowd"),
}

#: 가격 피연산자. 봉에서 바로 꺼낸다 (`Decimal`).
_PRICES: frozenset[str] = frozenset({"open", "high", "low", "close", "volume"})

#: 피연산자 종류.
_KINDS: frozenset[str] = frozenset(
    {"indicator", "price", "const", "talib", "window", "pattern", "candle", "fundamental"}
)

#: 재무 지표. **봉에서 계산되지 않는다** — 외부에서 받은 분기 실적이 근거다.
#: 인자가 없다(기간을 고를 수 없다). 자바도 `PER`/`EPS` 두 개뿐이다.
_FUNDAMENTALS: frozenset[str] = frozenset({"per", "eps"})

#: 구간 피연산자 — **현재 봉을 제외한** 직전 N봉의 최고/최저.
#:
#: `talib:MAX` 로 대신할 수 없다. 그쪽은 현재 봉을 **포함**해 계산하므로
#: `close > MAX(close, 20)` 이 결코 참이 되지 않는다 — 종가가 자기 자신을 포함한
#: 최댓값보다 클 수 없기 때문이다. 돌파를 표현하려면 현재 봉을 빼야 한다.
#:
#: 정의는 자바 `Indicators.highest(bars, i - period, i)` 와 같다 (toExclusive = i).
#: `highest` 는 `high` 의 최댓값, `lowest` 는 `low` 의 최솟값이다.
_WINDOWS: frozenset[str] = frozenset({"highest", "lowest", "avg_volume"})

#: 구간 피연산자의 최소 기간. `highest`/`lowest` 는 1 이면 "직전 한 봉"이라 돌파의
#: 뜻이 없다(자바도 2 이상). `avg_volume` 은 자바 `VolumeFilter` 가 1 을 허용하므로
#: 거기에 맞춘다 — 저쪽에서 만든 전략을 여기서 못 적으면 안 된다.
_MIN_WINDOW_PERIOD = 2
_MIN_AVG_VOLUME_PERIOD = 1

#: 피연산자 **공통** 속성 두 개. `args` 가 아니라 피연산자 최상위에 둔다 —
#: `args` 는 종류마다 이름이 정해져 있고 모르는 키를 거부하므로, 공통 속성을
#: 거기 섞으면 종류마다 예외를 뚫어야 한다.
#:
#: `mult` — 계열에 곱할 배수. 없으면 1 배.
#: `offset` — **N봉 전의 값**을 쓴다. 없으면 0(현재 봉).
#:
#: ## 왜 조건식에 산술을 넣지 않고 피연산자 속성으로 두는가
#:
#: `left <op> right` 에 산술을 허용하면 규칙이 작은 수식 언어가 되고, "왜 이
#: 신호가 났나"를 사람이 추적하기 어려워진다. 이 둘만 있으면 자바가 실제로 쓰는
#: 형태가 전부 표현되므로 더 열 이유가 없다:
#:
#: | 자바 | 파이썬 |
#: |---|---|
#: | `VolumeFilter(minRatio)` | `volume >= avg_volume(20) mult=1.5` |
#: | `breakoutConfirmPct` | `close > highest(20) mult=1.005` |
#: | `ATR_RATIO > r` | `atr(14) > atr(14) offset=10 mult=r` |
#: | `OBV_DELTA > 0` | `OBV > OBV offset=5` |
#: | `INSIDE_BAR_BREAKOUT` | `high offset=1 < high offset=2` AND … |
#: | `HIGHER_HIGH_BREAKOUT` | `highest(N) > highest(N) offset=N` AND … |
_MULT = "mult"
_OFFSET = "offset"

#: `mult` 을 받지 않는 종류. 패턴류는 성립 여부를 `±100` 으로 내므로 배수가 뜻이
#: 없고, 상수는 값을 직접 고치면 된다.
_NO_MULT: frozenset[str] = frozenset({"pattern", "candle", "const"})

#: 피연산자 계열의 타입. **앞쪽에 `None` 이 올 수 있다** — 봉이 모자란 구간이다.
#: 지표는 그 구간을 NaN 으로 채우고(`_at` 이 걸러낸다), 구간 항목은 `None` 을 쓴다.
#: 둘 다 "아직 값이 없다"는 같은 뜻이고 `_at` 이 한 곳에서 처리한다.
_Series = Sequence[Decimal | None] | Sequence[float] | Sequence[Decimal]

#: 지원하는 비교/교차 연산자.
_OPERATORS: frozenset[str] = frozenset({"<", "<=", ">", ">=", "cross_above", "cross_below"})


@dataclass(frozen=True, slots=True)
class Operand:
    """조건의 한쪽 항.

    `kind` 는 넷 중 하나다:
    - `indicator` — `name` 이 `_INDICATORS` 의 키(소문자). `args` 에 기간 등을 준다.
      numpy·talib 두 구현이 1e-9 로 일치하는 13개다 (D-010)
    - `price` — `name` 이 `open/high/low/close/volume`
    - `const` — `value` 를 그대로 쓴다
    - `talib` — `name` 이 TA-Lib 함수명(대문자). 다중 출력은 `MACD.macdsignal`
      처럼 성분을 고른다. **numpy 짝이 없어 TA-Lib 설치가 필요하다**
    - `window` — `highest`/`lowest`/`avg_volume`. 현재 봉을 **제외한** 직전 N봉의
      고가·저가·평균거래량. 선택 인자 `mult` 로 배수를 준다(자바의 거래량
      `minRatio`, 돌파 확인폭에 해당)
    - `pattern` — 자바에서 옮긴 차트 패턴 20종. 성립하면 `±100`, 아니면 `0` 이므로
      `pattern(double_top) < 0` 처럼 `const 0` 과 비교해서 쓴다
    - `candle` — TA-Lib 캔들패턴 61종(`CDLENGULFING` 등). 출력 규약이 `pattern`
      과 같다. **numpy 짝이 없어 TA-Lib 설치가 필요하다**
    - `fundamental` — `per`/`eps`. 봉이 아니라 분기 실적에서 온다.
      **`FMP_API_KEY` 가 필요하고**, 값이 없는 구간은 NaN 이다

    `indicator` 와 `talib` 은 이름이 겹칠 수 있다(`rsi` vs `RSI`). `kind` 가
    바로 옆에 있으므로 애매해지지 않는다 — 접두사를 붙이지 않는 이유다.
    """

    kind: str
    name: str = ""
    args: Mapping[str, float] = field(default_factory=dict)
    value: float = 0.0

    mult: float = 1.0
    """계열에 곱할 배수. 1 이면 그대로."""

    offset: int = 0
    """**N봉 전의 값**을 쓴다. 0 이면 현재 봉.

    앞쪽 `offset` 개는 값이 없어(`None`) 비교가 False 가 된다. 워밍업도 그만큼
    늘어난다 — 없는 값으로 신호를 내면 안 된다.
    """

    def describe(self) -> str:
        base = self._describe_base()
        if self.offset:
            base += f"[-{self.offset}]"
        if self.mult != 1:
            base += f"×{_num(self.mult)}"
        return base

    def _describe_base(self) -> str:
        if self.kind == "const":
            return str(self.value)
        if self.kind == "price":
            return self.name
        shown = ",".join(f"{k}={_num(v)}" for k, v in sorted(self.args.items()))
        return f"{self.name}({shown})" if shown else self.name


def _num(value: float) -> str:
    """`14.0` 을 `14` 로. 화면과 로그가 읽기 쉬워진다.

    `float()` 캐스팅을 쓰지 않는다 — core 순수성 검사가 막는다 (D-007).
    """
    return str(int(value)) if value == int(value) else str(value)


@dataclass(frozen=True, slots=True)
class Condition:
    """`left <op> right` 하나."""

    left: Operand
    op: str
    right: Operand

    def describe(self) -> str:
        return f"{self.left.describe()} {self.op} {self.right.describe()}"


@dataclass(frozen=True, slots=True)
class RuleSpec:
    """진입/청산 조건 묶음. **각 묶음 안은 AND** 다.

    OR 을 넣지 않은 이유: 조건이 늘어날수록 "왜 이 신호가 났나"를 사람이 추적하기
    어려워지고, OR 은 대개 전략 두 개를 하나로 욱여넣은 것이다. 두 전략이 필요하면
    프리셋을 두 개 만들어 그룹에 함께 넣는 편이 낫다 (거부 사유·성과가 따로 남는다).
    """

    entry: tuple[Condition, ...]
    exit: tuple[Condition, ...]

    def describe(self) -> str:
        entry = " AND ".join(c.describe() for c in self.entry)
        exit_ = " AND ".join(c.describe() for c in self.exit)
        return f"entry[{entry}] exit[{exit_}]"


# ----------------------------------------------------------------------
# 검증 / 파싱
# ----------------------------------------------------------------------
def split_talib_name(name: str) -> tuple[str, str]:
    """`"MACD.macdsignal"` → `("MACD", "macdsignal")`. 성분이 없으면 `("CCI", "")`.

    함수명은 대문자, 출력명은 소문자로 정규화한다 — TA-Lib 의 표기가 그렇고,
    사용자가 어느 쪽으로 적어도 같은 규칙이 되어야 프리셋이 갈리지 않는다.
    """
    func, _, output = name.strip().partition(".")
    return func.strip().upper(), output.strip().lower()


def _parse_talib_operand(raw: Mapping[str, object], talib: TalibFunctionSet | None) -> Operand:
    """`kind="talib"` 피연산자.

    `talib` 이 `None` 이면 **구조만** 본다(이름 비어있지 않음, 인자가 숫자).
    미설치 기계에서 프리셋 목록조차 못 읽게 되면 안 되기 때문이다. 이름·인자의
    유효성은 실행 시점에 어댑터가 시끄럽게 거부한다.

    기존 지표(`indicator`)의 "인자는 1 이상" 규칙을 **적용하지 않는다.**
    `matype=0` 은 SMA 를 뜻하는 유효한 값이고, TA-Lib 파라미터마다 범위가 다르다.
    범위 판정은 값의 의미를 아는 어댑터의 일이다.
    """
    func, output = split_talib_name(str(raw.get("name", "")))
    if not func:
        raise StrategyError(f"talib 피연산자에 함수 이름이 필요하다: {raw!r}")

    raw_args = raw.get("args") or {}
    if not isinstance(raw_args, Mapping):
        raise StrategyError(f"{func}: args 는 객체여야 한다: {raw_args!r}")

    args: dict[str, float] = {}
    for key, value in raw_args.items():
        if not isinstance(value, int | float) or isinstance(value, bool):
            raise StrategyError(f"{func}.{key} 는 숫자여야 한다: {value!r}")
        args[str(key)] = value  # 캐스팅 없이 (D-007)

    if talib is not None:
        _check_talib_signature(func, output, args, talib)

    name = f"{func}.{output}" if output else func
    return Operand(kind="talib", name=name, args=args)


def _check_talib_signature(
    func: str, output: str, args: Mapping[str, float], talib: TalibFunctionSet
) -> None:
    """TA-Lib 메타데이터로 이름·출력 성분·인자 이름을 검증한다.

    조립 시점에 잡을 수 있는 것을 실행 시점까지 미루지 않는다 — 화면에서 만든
    규칙이 백테스트 30분 뒤에 오타로 실패하면 사용자가 원인을 못 찾는다.
    """
    try:
        info = talib.info(func)
    except Exception as exc:
        # 어댑터는 `ValidationError` 를 내지만, 가짜 구현이 다른 예외를 낼 수도
        # 있다. 여기서는 전략 조립 오류이므로 `StrategyError` 로 바꿔 올린다.
        raise StrategyError(f"쓸 수 없는 TA-Lib 함수다: {func!r} ({exc})") from exc

    outputs = [str(o) for o in info["outputs"]]
    if not output:
        if len(outputs) > 1:
            raise StrategyError(
                f"{func} 는 출력이 {len(outputs)}개다. `{func}.{outputs[0]}` 처럼 "
                f"성분을 고를 것 (가능: {', '.join(outputs)})"
            )
    elif output not in outputs:
        raise StrategyError(
            f"{func} 에 없는 출력 성분이다: {output!r} (가능: {', '.join(outputs)})"
        )

    known = {str(k) for k in info["parameters"]}
    unknown = sorted(set(args) - known)
    if unknown:
        available = ", ".join(sorted(known)) or "(없음)"
        raise StrategyError(f"{func}: 모르는 인자다(오타?) {unknown} (사용 가능: {available})")


def _parse_pattern_operand(raw: Mapping[str, object], patterns: ChartPatternSet | None) -> Operand:
    """`kind="pattern"` 피연산자.

    `patterns` 가 `None` 이면 **구조만** 본다(이름이 비어있지 않고 인자가 숫자).
    `_parse_talib_operand` 와 같은 이유다 — 포트를 배선하지 않은 경로에서도
    프리셋 **목록**은 읽혀야 한다. 실제 실행은 `require_patterns()` 가 막는다.

    인자는 **패턴의 기본값에 있는 이름만** 받는다. 오타를 그냥 두면 사용자가
    바꿨다고 믿는 값이 조용히 무시되고, 자바에서 본 것과 다른 판정이 나온다.
    """
    name = str(raw.get("name", "")).strip().lower()
    if not name:
        raise StrategyError(f"pattern 피연산자에 name 이 필요하다: {raw!r}")
    raw_args = raw.get("args") or {}
    if not isinstance(raw_args, Mapping):
        raise StrategyError(f"{name}: args 는 객체여야 한다: {raw_args!r}")
    args: dict[str, float] = {}
    for key, value in raw_args.items():
        if not isinstance(value, int | float) or isinstance(value, bool):
            raise StrategyError(f"{name}.{key} 는 숫자여야 한다: {value!r}")
        args[str(key)] = value  # 캐스팅 없이 (D-007)
    if patterns is not None:
        known = patterns.params(name)  # 모르는 이름이면 여기서 예외
        unknown = sorted(set(args) - set(known))
        if unknown:
            available = ", ".join(sorted(known)) or "(없음)"
            raise StrategyError(f"{name}: 모르는 인자다(오타?) {unknown} (사용 가능: {available})")
    return Operand(kind="pattern", name=name, args=args)


def _parse_candle_operand(raw: Mapping[str, object], candles: CandlestickSet | None) -> Operand:
    """`kind="candle"` 피연산자 — TA-Lib 캔들패턴 61종.

    `_parse_pattern_operand` 와 모양이 같지만 **포트의 성격이 다르다.** 이쪽은
    TA-Lib 이 없으면 `None` 인 선택 포트라, `None` 이 배선 누락이 아니라 정상
    상태다(미설치 기계에서도 프리셋 목록은 읽혀야 한다).

    이름은 대문자로 정규화한다 — TA-Lib 표기가 그렇고, 자바 화면도 `TALIB:CDLDOJI`
    처럼 대문자로 준다. 사용자가 어느 쪽으로 적어도 같은 규칙이 되어야 한다.
    """
    name = str(raw.get("name", "")).strip().upper()
    if not name:
        raise StrategyError(f"candle 피연산자에 name 이 필요하다: {raw!r}")
    raw_args = raw.get("args") or {}
    if not isinstance(raw_args, Mapping):
        raise StrategyError(f"{name}: args 는 객체여야 한다: {raw_args!r}")
    args: dict[str, float] = {}
    for key, value in raw_args.items():
        if not isinstance(value, int | float) or isinstance(value, bool):
            raise StrategyError(f"{name}.{key} 는 숫자여야 한다: {value!r}")
        args[str(key)] = value  # 캐스팅 없이 (D-007)
    if candles is not None:
        known = candles.params(name)  # 모르는 이름이면 여기서 예외
        unknown = sorted(set(args) - set(known))
        if unknown:
            available = ", ".join(sorted(known)) or "(없음)"
            raise StrategyError(f"{name}: 모르는 인자다(오타?) {unknown} (사용 가능: {available})")
    return Operand(kind="candle", name=name, args=args)


def _parse_shared(raw: Mapping[str, object], kind: str) -> tuple[float, int]:
    """모든 피연산자가 받는 `mult`·`offset`. 최상위 키로 읽는다.

    잘못된 값은 조용히 무시하지 않고 거부한다 — 사용자가 바꿨다고 믿는 값이
    반영되지 않는 것이 이 코드베이스에서 가장 자주 나온 결함이다.
    """
    mult = raw.get(_MULT, 1)
    if not isinstance(mult, int | float) or isinstance(mult, bool):
        raise StrategyError(f"mult 는 숫자여야 한다: {mult!r}")
    if mult <= 0:
        raise StrategyError(f"mult 는 0보다 커야 한다: {mult}")
    if mult != 1 and kind in _NO_MULT:
        raise StrategyError(
            f"{kind} 피연산자에는 mult 를 쓸 수 없다 "
            "(패턴은 ±100 이라 배수가 뜻이 없고, 상수는 값을 직접 고치면 된다)"
        )

    offset = raw.get(_OFFSET, 0)
    if not isinstance(offset, int | float) or isinstance(offset, bool):
        raise StrategyError(f"offset 은 숫자여야 한다: {offset!r}")
    if int(offset) != offset or int(offset) < 0:
        raise StrategyError(f"offset 은 0 이상의 정수여야 한다: {offset!r}")
    return mult, int(offset)


def parse_operand(
    raw: Mapping[str, object],
    *,
    talib: TalibFunctionSet | None = None,
    patterns: ChartPatternSet | None = None,
    candles: CandlestickSet | None = None,
) -> Operand:
    """dict → `Operand`. 모르는 이름·빠진 인자는 여기서 거부한다.

    `talib` 을 주면 `kind="talib"` 피연산자의 이름·출력 성분·인자까지 검증한다.
    주지 않으면 그 부분은 구조 검증만 한다 (`_parse_talib_operand`).
    `patterns` 도 `kind="pattern"` 에 대해 똑같이 동작한다.
    """
    kind = str(raw.get("kind", "")).strip().lower()
    mult, offset = _parse_shared(raw, kind)
    built = _parse_by_kind(raw, kind, talib=talib, patterns=patterns, candles=candles)
    return replace(built, mult=mult, offset=offset)


def _parse_by_kind(
    raw: Mapping[str, object],
    kind: str,
    *,
    talib: TalibFunctionSet | None,
    patterns: ChartPatternSet | None,
    candles: CandlestickSet | None,
) -> Operand:
    """종류별 파싱. `mult`/`offset` 은 `parse_operand` 가 따로 붙인다."""
    if kind == "talib":
        return _parse_talib_operand(raw, talib)
    if kind == "pattern":
        return _parse_pattern_operand(raw, patterns)
    if kind == "candle":
        return _parse_candle_operand(raw, candles)
    if kind == "const":
        value = raw.get("value")
        if not isinstance(value, int | float) or isinstance(value, bool):
            raise StrategyError(f"const 피연산자에 숫자 value 가 필요하다: {raw!r}")
        # 캐스팅하지 않고 받은 숫자를 그대로 둔다 (core 에서 float() 금지, D-007).
        # int 든 float 든 비교 연산에는 차이가 없다.
        return Operand(kind="const", value=value)

    name = str(raw.get("name", "")).strip().lower()
    if kind == "fundamental":
        # 인자가 없다. 기간을 고를 수 있는 것처럼 보이면 사용자가 `per(period=12)`
        # 같은 것을 적고, 그 값이 조용히 무시된다.
        if name not in _FUNDAMENTALS:
            raise StrategyError(
                f"모르는 재무 지표다: {name!r} (가능: {', '.join(sorted(_FUNDAMENTALS))})"
            )
        if raw.get("args"):
            raise StrategyError(f"{name} 은 인자를 받지 않는다: {raw.get('args')!r}")
        return Operand(kind="fundamental", name=name)

    if kind == "window":
        if name not in _WINDOWS:
            raise StrategyError(
                f"모르는 구간 항목이다: {name!r} (가능: {', '.join(sorted(_WINDOWS))})"
            )
        raw_args = raw.get("args")
        window_args = raw_args if isinstance(raw_args, dict) else {}
        if "period" not in window_args:
            raise StrategyError(f"{name} 에는 period 가 필요하다: {raw!r}")
        period = window_args["period"]
        if not isinstance(period, int | float) or isinstance(period, bool):
            raise StrategyError(f"{name}.period 는 숫자여야 한다: {period!r}")
        least = _MIN_AVG_VOLUME_PERIOD if name == "avg_volume" else _MIN_WINDOW_PERIOD
        if int(period) != period or int(period) < least:
            raise StrategyError(f"{name}.period 는 {least} 이상의 정수여야 한다: {period!r}")
        unknown = sorted(set(window_args) - {"period"})
        if unknown:
            raise StrategyError(
                f"{name}: 모르는 인자다(오타?) {unknown} (사용 가능: period). "
                "배수는 args 가 아니라 피연산자 최상위의 mult 로 준다"
            )
        return Operand(kind="window", name=name, args={"period": int(period)})

    if kind == "price":
        if name not in _PRICES:
            raise StrategyError(
                f"모르는 가격 항목이다: {name!r} (가능: {', '.join(sorted(_PRICES))})"
            )
        return Operand(kind="price", name=name)

    if kind != "indicator":
        raise StrategyError(f"kind 는 {'/'.join(sorted(_KINDS))} 중 하나여야 한다: {kind!r}")

    if name not in _INDICATORS:
        raise StrategyError(f"모르는 지표다: {name!r} (가능: {', '.join(sorted(_INDICATORS))})")

    raw_args = raw.get("args") or {}
    if not isinstance(raw_args, Mapping):
        raise StrategyError(f"{name}: args 는 객체여야 한다: {raw_args!r}")

    args: dict[str, float] = {}
    for key in _INDICATORS[name]:
        if key not in raw_args:
            raise StrategyError(
                f"{name}: 인자 {key!r} 가 없다 (필요: {', '.join(_INDICATORS[name])})"
            )
        value = raw_args[key]
        if not isinstance(value, int | float) or isinstance(value, bool):
            raise StrategyError(f"{name}.{key} 는 숫자여야 한다: {value!r}")
        if key != "nbdev" and value < 1:
            raise StrategyError(f"{name}.{key} 는 1 이상이어야 한다: {value}")
        if key == "nbdev" and value <= 0:
            raise StrategyError(f"{name}.nbdev 는 0보다 커야 한다: {value}")
        args[key] = value  # 캐스팅 없이 (D-007)

    # macd 는 fast < slow 가 아니면 지표 구현이 거부한다. 조립 시점에 미리 막는다.
    if name.startswith("macd.") and args["fast"] >= args["slow"]:
        raise StrategyError(f"macd: fast 는 slow 보다 작아야 한다 ({args})")

    return Operand(kind="indicator", name=name, args=args)


def raw_uses_talib(raw: Mapping[str, object]) -> bool:
    """규칙이 TA-Lib 을 요구하는지 — `kind="talib"` 또는 `kind="candle"`. **검증하지 않는다.**

    ★ `candle` 을 빼면 안 된다. 캔들패턴 61종도 numpy 짝이 없어 TA-Lib 이 필요한데,
    그룹 게이트 8이 이 함수만 보고 판단한다. 빠뜨리면 TA-Lib 없는 기계에서 세션이
    **장중에** 죽는다 — 시작 전에 막으라고 만든 게이트가 통과시켜 버린다.


    `parse_rules` 를 쓰지 않는 이유: 이 질문의 목적은 "이 프리셋을 돌리려면
    TA-Lib 이 필요한가"이고, 규칙의 유효성은 프리셋을 만들 때 이미 검증됐다
    (`create_preset` 이 백테스트까지 돌린다). 여기서 다시 파싱하면 **파싱 실패가
    'TA-Lib 필요 여부'와 뒤섞인다** — 손으로 고친 YAML 하나가 그룹 시작 버튼을
    통째로 죽이게 된다.

    그래서 모양이 이상해도 예외를 내지 않고, 확인할 수 없으면 `False` 다.
    잘못된 규칙은 전략을 만드는 시점에 `parse_rules` 가 다시 거부한다.
    """
    for key in ("entry", "exit"):
        conditions = raw.get(key)
        if not isinstance(conditions, Sequence) or isinstance(conditions, str):
            continue
        for condition in conditions:
            if not isinstance(condition, Mapping):
                continue
            for side in ("left", "right"):
                operand = condition.get(side)
                if not isinstance(operand, Mapping):
                    continue
                kind = operand.get("kind")
                if isinstance(kind, str) and kind.strip().lower() in ("talib", "candle"):
                    return True
    return False


def parse_condition(
    raw: Mapping[str, object],
    *,
    talib: TalibFunctionSet | None = None,
    patterns: ChartPatternSet | None = None,
    candles: CandlestickSet | None = None,
) -> Condition:
    op = str(raw.get("op", "")).strip()
    if op not in _OPERATORS:
        raise StrategyError(f"모르는 연산자다: {op!r} (가능: {', '.join(sorted(_OPERATORS))})")
    left, right = raw.get("left"), raw.get("right")
    if not isinstance(left, Mapping) or not isinstance(right, Mapping):
        raise StrategyError(f"조건에 left/right 가 필요하다: {raw!r}")
    condition = Condition(
        left=parse_operand(left, talib=talib, patterns=patterns, candles=candles),
        op=op,
        right=parse_operand(right, talib=talib, patterns=patterns, candles=candles),
    )
    # ★ 양쪽이 완전히 같으면 **절대 걸리지 않거나 항상 걸리는** 조건이다
    # (`adx(20) < adx(20)` 은 언제나 거짓, `>=` 는 언제나 참). 화면 기본값을
    # 그대로 두고 저장하면 나오는 모양이라 실제로 만들어진다. 조용히 안 되는
    # 전략을 만들지 않는다.
    if condition.left == condition.right:
        raise StrategyError(
            f"양쪽이 같은 조건이다: {condition.describe()}. "
            "자기 자신과 비교하면 결과가 늘 같아 신호가 나지 않는다"
        )
    return condition


def parse_rules(
    raw: Mapping[str, object],
    *,
    talib: TalibFunctionSet | None = None,
    patterns: ChartPatternSet | None = None,
    candles: CandlestickSet | None = None,
) -> RuleSpec:
    """`{"entry": [...], "exit": [...]}` → `RuleSpec`.

    **진입 조건이 비어 있으면 거부한다.** 빈 AND 는 항상 참이라 첫 봉부터 매수한다.
    청산은 비어도 된다(청산 없는 전략도 있다) — 다만 그러면 손절만 남는다.
    """
    entry_raw = raw.get("entry") or []
    exit_raw = raw.get("exit") or []
    if not isinstance(entry_raw, Sequence) or isinstance(entry_raw, str):
        raise StrategyError("entry 는 조건 배열이어야 한다")
    if not isinstance(exit_raw, Sequence) or isinstance(exit_raw, str):
        raise StrategyError("exit 는 조건 배열이어야 한다")
    if not entry_raw:
        raise StrategyError("entry 조건이 비어 있다. 빈 조건은 항상 참이라 첫 봉부터 매수한다")

    entry = tuple(
        parse_condition(c, talib=talib, patterns=patterns, candles=candles)
        for c in entry_raw
        if isinstance(c, Mapping)
    )
    exit_ = tuple(
        parse_condition(c, talib=talib, patterns=patterns, candles=candles)
        for c in exit_raw
        if isinstance(c, Mapping)
    )
    if len(entry) != len(entry_raw):
        raise StrategyError("entry 에 객체가 아닌 항목이 있다")
    if len(exit_) != len(exit_raw):
        raise StrategyError("exit 에 객체가 아닌 항목이 있다")
    return RuleSpec(entry=entry, exit=exit_)


# ----------------------------------------------------------------------
# 평가
# ----------------------------------------------------------------------
def operand_warmup(
    operand: Operand,
    *,
    talib: TalibFunctionSet | None = None,
    patterns: ChartPatternSet | None = None,
    candles: CandlestickSet | None = None,
) -> int:
    """이 피연산자가 값을 내려면 필요한 최소 봉 수.

    기존 13개는 지표 구현의 워밍업 규약과 맞춘다 (D-015 표):
    `adx` 는 `2*period`, `macd` 는 `(slow-1)+(signal-1)+1`,
    `stoch` 은 `(fastk-1)+(slowk-1)+(slowd-1)+1`.

    **`kind="talib"` 은 TA-Lib 이 알려주는 `lookback` 을 그대로 쓴다.** 99개를
    손으로 유도해 적으면 그중 어딘가가 틀리고, 틀린 워밍업은 "지표가 아직 NaN 인
    구간에서 신호를 내는 전략"으로 조용히 둔갑한다. 그래서 `talib` 이 없으면
    어림값을 쓰지 않고 **실패한다.**
    """
    # `offset` 만큼 더 필요하다. 없는 값으로 신호를 내면 안 된다.
    return operand.offset + _base_warmup(operand, talib=talib, patterns=patterns, candles=candles)


def _base_warmup(
    operand: Operand,
    *,
    talib: TalibFunctionSet | None,
    patterns: ChartPatternSet | None,
    candles: CandlestickSet | None,
) -> int:
    """`offset` 을 뺀 순수 워밍업."""
    if operand.kind == "talib":
        if talib is None:
            raise StrategyError(
                f"{operand.name}: TA-Lib 함수의 워밍업은 lookback 으로만 계산할 수 있다. "
                "TalibFunctionSet 이 주입되지 않았다 — `uv sync --extra talib` 로 설치할 것"
            )
        func, _ = split_talib_name(operand.name)
        return talib.lookback(func, operand.args)
    if operand.kind == "pattern":
        # 패턴마다 시작 가드가 다르다(`lookbackBars` 가 아닌 것들이 있다). 어림값을
        # 쓰지 않는 이유는 talib 과 같다 — 틀린 워밍업은 "아직 판정이 돌지 않는
        # 구간에서 신호를 내는 전략"이 된다.
        if patterns is None:
            raise StrategyError(
                f"{operand.name}: 차트 패턴의 워밍업은 lookback 으로만 계산할 수 있다. "
                "ChartPatternSet 이 주입되지 않았다 — 배선 누락이다"
            )
        return patterns.lookback(operand.name, operand.args)
    if operand.kind == "candle":
        # 캔들패턴도 TA-Lib 이 알려주는 lookback 을 그대로 쓴다. 61개를 손으로
        # 유도해 적으면 그중 어딘가가 틀린다 (`kind="talib"` 과 같은 이유).
        if candles is None:
            raise StrategyError(
                f"{operand.name}: 캔들패턴의 워밍업은 lookback 으로만 계산할 수 있다. "
                "CandlestickSet 이 주입되지 않았다 — `uv sync --extra talib` 로 설치할 것"
            )
        return candles.lookback(operand.name, operand.args)
    if operand.kind == "fundamental":
        # 실적은 봉을 쌓아서 만드는 값이 아니다. 첫 봉부터 값이 있을 수 있고,
        # 없으면 NaN 이라 비교가 False 가 된다 — 워밍업으로 막을 것이 없다.
        return 1
    if operand.kind == "window":
        # 직전 N봉을 보려면 현재 봉까지 N+1 개가 필요하다.
        return int(operand.args["period"]) + 1
    if operand.kind != "indicator":
        return 1
    a = operand.args
    if operand.name == "adx":
        return int(2 * a["period"])
    if operand.name.startswith("macd."):
        return int((a["slow"] - 1) + (a["signal"] - 1) + 1)
    if operand.name.startswith("stoch."):
        return int((a["fastk"] - 1) + (a["slowk"] - 1) + (a["slowd"] - 1) + 1)
    return int(a["period"])


def spec_warmup(
    spec: RuleSpec,
    *,
    talib: TalibFunctionSet | None = None,
    patterns: ChartPatternSet | None = None,
    candles: CandlestickSet | None = None,
) -> int:
    """규칙 전체의 워밍업. 가장 늦게 유효해지는 피연산자 + 2 (교차 판정용).

    `+2` 로 충분한 이유: `lookback` 이 `L` 이면 첫 유효 인덱스가 `L` 이므로
    `L+2` 봉이면 인덱스 `L`, `L+1` 두 개가 유효하다 — 교차 판정에 필요한 딱 두 개다.
    """
    need = 1
    for condition in (*spec.entry, *spec.exit):
        need = max(
            need,
            operand_warmup(condition.left, talib=talib, patterns=patterns, candles=candles),
            operand_warmup(condition.right, talib=talib, patterns=patterns, candles=candles),
        )
    return need + 2


def _window_series(operand: Operand, ctx: StrategyContext) -> _Series:
    """직전 N봉의 최고/최저/평균거래량 계열. **현재 봉은 빼고** 센다.

    자바 `Indicators.highest(bars, i - period, i)` 및 `VolumeFilter` 의 루프
    (`for j = i - lookbackPeriod; j < i`)와 같은 구간이다. 값이 없는 앞부분(봉이
    모자란 구간)은 `None` 이라 비교가 False 가 된다 — 워밍업이 이미 막지만,
    계산 자체가 터지지는 않게 한다.

    가격·거래량에서 뽑으므로 `Decimal` 이다. float 로 바꾸지 않는다 (D-007).
    `mult` 도 `Decimal` 로 올려서 곱한다 — `Decimal * float` 은 TypeError 다.
    """
    period = int(operand.args["period"])
    name = operand.name
    values: list[Decimal | None] = []
    for i in range(len(ctx.history)):
        window = ctx.history[max(0, i - period) : i]
        if name == "avg_volume":
            # ★ 평균만 구간이 꽉 차야 한다. 자바 `VolumeFilter` 가 `sum / lookbackPeriod`
            # 로 **고정 분모**를 쓰기 때문이다 — 앞부분에서 짧은 구간을 같은 분모로
            # 나누면 평균이 실제보다 작게 나와 "거래량이 터졌다"가 거짓으로 참이 된다.
            #
            # `highest`/`lowest` 는 반대로 부분 구간을 그대로 쓴다. 자바의
            # `Indicators.highest(bars, max(0, i - period), i)` 가 그렇고, 모자란
            # 구간을 막는 것은 워밍업의 일이다 (자바도 규칙 쪽 `i < minBars` 가드다).
            if len(window) < period:
                values.append(None)
                continue
            picked = sum((b.volume for b in window), Decimal(0)) / period
        elif not window:
            values.append(None)
            continue
        elif name == "highest":
            picked = max(b.high for b in window)
        else:  # lowest
            picked = min(b.low for b in window)
        values.append(picked)
    return values


def _shift(values: _Series, offset: int) -> _Series:
    """계열을 `offset` 봉만큼 뒤로 민다. 앞쪽은 값이 없다(`None`).

    `values[i]` 가 `원본[i - offset]` 이 된다 — 즉 "N봉 전의 값"이다.
    """
    if offset <= 0:
        return values
    blanks: list[Decimal | None] = [None] * offset
    return [*blanks, *values[:-offset]] if offset < len(values) else blanks[: len(values)]


def _scale(values: _Series, mult: float) -> _Series:
    """계열에 배수를 곱한다. `Decimal` 계열은 `Decimal` 로 곱한다.

    `Decimal * float` 은 TypeError 라 배수를 올려서 곱한다. `float()` 캐스팅은
    쓰지 않는다 (core 순수성, D-007).
    """
    if mult == 1:
        return values
    factor = Decimal(str(mult))
    out: list[Decimal | float | None] = []
    for v in values:
        if v is None:
            out.append(None)
        elif isinstance(v, Decimal):
            out.append(v * factor)
        else:
            out.append(v * mult)
    return out  # type: ignore[return-value]


def _series(operand: Operand, ctx: StrategyContext) -> _Series:
    """피연산자의 계열. `mult`·`offset` 은 여기 한 곳에서만 적용한다."""
    base = _series_raw(operand, ctx)
    return _shift(_scale(base, operand.mult), operand.offset)


def _series_raw(operand: Operand, ctx: StrategyContext) -> _Series:
    """피연산자를 히스토리와 같은 길이의 계열로 만든다.

    가격은 `Decimal`, 지표는 `float` 인 채로 둔다 — 섞지 않고 **비교만** 하므로
    변환이 필요 없다 (모듈 docstring).
    """
    if operand.kind == "const":
        return [operand.value] * len(ctx.history)
    if operand.kind == "price":
        return [getattr(bar, operand.name) for bar in ctx.history]
    if operand.kind == "talib":
        return _talib_series(operand, ctx)
    if operand.kind == "window":
        return _window_series(operand, ctx)
    if operand.kind == "pattern":
        return _pattern_series(operand, ctx)
    if operand.kind == "candle":
        return _candle_series(operand, ctx)
    if operand.kind == "fundamental":
        # 심볼은 현재 봉에서 가져온다 — 멀티심볼에서 히스토리가 종목별이므로
        # 마지막 봉의 심볼이 곧 이 계열의 종목이다.
        current = ctx.current_bar
        if current is None:
            return []
        return ctx.require_fundamentals().series(
            operand.name, current.symbol, ctx.days(), ctx.closes()
        )

    ind = ctx.indicators
    a = operand.args
    name = operand.name
    # getattr 로 부르지 않는다 — 반환 타입이 Any 가 되어 타입 검사가 통과해버린다.
    if name == "sma":
        return ind.sma(ctx.closes(), int(a["period"]))
    if name == "ema":
        return ind.ema(ctx.closes(), int(a["period"]))
    if name == "rsi":
        return ind.rsi(ctx.closes(), int(a["period"]))
    if name == "atr":
        return ind.atr(ctx.highs(), ctx.lows(), ctx.closes(), int(a["period"]))
    if name == "adx":
        return ind.adx(ctx.highs(), ctx.lows(), ctx.closes(), int(a["period"]))
    if name.startswith("macd."):
        line, signal, hist = ind.macd(
            ctx.closes(), int(a["fast"]), int(a["slow"]), int(a["signal"])
        )
        return {"macd.line": line, "macd.signal": signal, "macd.hist": hist}[name]
    if name.startswith("bbands."):
        upper, middle, lower = ind.bbands(ctx.closes(), int(a["period"]), a["nbdev"], a["nbdev"])
        return {"bbands.upper": upper, "bbands.middle": middle, "bbands.lower": lower}[name]
    if name.startswith("stoch."):
        slow_k, slow_d = ind.stoch(
            ctx.highs(),
            ctx.lows(),
            ctx.closes(),
            int(a["fastk"]),
            int(a["slowk"]),
            int(a["slowd"]),
        )
        return {"stoch.k": slow_k, "stoch.d": slow_d}[name]
    raise StrategyError(f"평가할 수 없는 지표다: {name!r}")  # pragma: no cover - 파싱이 막는다


def _candle_series(operand: Operand, ctx: StrategyContext) -> Sequence[float]:
    """`kind="candle"` 피연산자의 계열. 성립한 봉은 `±100`(일부 `±200`), 나머지는 `0`.

    `require_candles()` 로 꺼내므로 미설치 환경에서는 **시끄럽게 실패한다.**
    조용히 빈 계열을 돌려주면 "신호가 한 번도 안 나는 전략"이 되어, 전략이 틀린
    건지 라이브러리가 없는 건지 구분할 수 없다.

    거래량은 쓰지 않는다 — TA-Lib 의 `CDL*` 은 OHLC 만 본다.
    """
    # 정수 계열을 그대로 돌려준다. `float()` 로 바꾸지 않는다 (core 순수성, D-007)
    # — 이 모듈은 뺄셈을 하지 않고 부등호만 쓰므로 int 와 float 를 섞어 비교해도
    # 정확하다 (모듈 docstring).
    return ctx.require_candles().pattern(
        operand.name,
        ctx.opens(),
        ctx.highs(),
        ctx.lows(),
        ctx.closes(),
        operand.args,
    )


def _pattern_series(operand: Operand, ctx: StrategyContext) -> Sequence[float]:
    """`kind="pattern"` 피연산자의 계열. 성립한 봉은 `±100`, 나머지는 `0`.

    `require_patterns()` 로 꺼내므로 배선이 빠지면 **시끄럽게 실패한다.**
    시가·거래량은 쓰지 않는다 — 자바 `PatternUtil` 이 고·저·종가만 본다.
    """
    return ctx.require_patterns().series(
        operand.name,
        ctx.highs(),
        ctx.lows(),
        ctx.closes(),
        operand.args,
    )


def _talib_series(operand: Operand, ctx: StrategyContext) -> Sequence[float]:
    """`kind="talib"` 피연산자의 계열.

    `ctx.require_talib()` 로 꺼내므로 미설치 환경에서는 **시끄럽게 실패한다.**
    조용히 빈 계열을 돌려주면 "신호가 한 번도 안 나는 전략"이 되어, 전략이 틀린
    건지 라이브러리가 없는 건지 구분할 수 없다.

    OHLCV 다섯 계열을 항상 넘긴다. 함수가 실제로 무엇을 쓰는지는 어댑터가
    메타데이터를 보고 고르므로 여기서 알 필요가 없다.
    """
    ta = ctx.require_talib()
    func, output = split_talib_name(operand.name)
    series = ta.call(
        func,
        open_=ctx.opens(),
        high=ctx.highs(),
        low=ctx.lows(),
        close=ctx.closes(),
        volume=ctx.volumes(),
        args=operand.args,
    )
    if not output:
        # 다중 출력을 성분 없이 쓰는 것은 파싱이 막는다(talib 이 주어졌을 때).
        # 미설치 기계에서 만든 규칙이 흘러올 수 있으므로 여기서도 확인한다.
        if len(series) != 1:
            raise StrategyError(
                f"{func} 는 출력이 {len(series)}개다. `이름.출력명` 으로 성분을 고를 것"
            )
        return series[0]

    outputs = [str(o) for o in ta.info(func)["outputs"]]
    if output not in outputs:
        raise StrategyError(
            f"{func} 에 없는 출력 성분이다: {output!r} (가능: {', '.join(outputs)})"
        )
    return series[outputs.index(output)]


def _at(series: _Series, back: int) -> Decimal | float | None:
    """끝에서 `back` 번째 값. 없거나 NaN 이면 `None`(워밍업 구간)."""
    if len(series) <= back:
        return None
    value = series[-1 - back]
    if isinstance(value, float) and isnan(value):
        return None
    return value


def evaluate(condition: Condition, ctx: StrategyContext) -> bool:
    """조건 하나를 판정한다. 값이 아직 없으면(워밍업) **False**.

    예외를 던지지 않는 이유: 워밍업 구간은 오류가 아니라 정상 상태다. 신호를
    내지 않으면 그만이다.
    """
    left = _series(condition.left, ctx)
    right = _series(condition.right, ctx)
    cur_l, cur_r = _at(left, 0), _at(right, 0)
    if cur_l is None or cur_r is None:
        return False

    op = condition.op
    if op == "<":
        return bool(cur_l < cur_r)
    if op == "<=":
        return bool(cur_l <= cur_r)
    if op == ">":
        return bool(cur_l > cur_r)
    if op == ">=":
        return bool(cur_l >= cur_r)

    # 교차: 직전 봉의 값도 있어야 한다. **뺄셈 없이 부등호만** 쓴다.
    prev_l, prev_r = _at(left, 1), _at(right, 1)
    if prev_l is None or prev_r is None:
        return False
    if op == "cross_above":
        return bool(prev_l <= prev_r and cur_l > cur_r)
    if op == "cross_below":
        return bool(prev_l >= prev_r and cur_l < cur_r)
    raise StrategyError(f"모르는 연산자다: {op!r}")  # pragma: no cover - 파싱이 막는다


def evaluate_all(conditions: Sequence[Condition], ctx: StrategyContext) -> bool:
    """AND. 비어 있으면 False — 빈 조건을 '항상 참'으로 두지 않는다.

    청산 조건이 비었을 때 True 가 되면 사자마자 팔린다. 진입은 파싱이 빈 것을
    막지만, 청산은 비어도 되므로 여기서 False 여야 안전하다.
    """
    if not conditions:
        return False
    return all(evaluate(c, ctx) for c in conditions)


# ----------------------------------------------------------------------
# 전략
# ----------------------------------------------------------------------
class RuleStrategy(Strategy):
    """조건 조합으로 만들어진 전략.

    `params` 로 규칙을 받는다:

    ```python
    RuleStrategy(params={
        "rules": {
            "entry": [{"left": {"kind":"indicator","name":"rsi","args":{"period":14}},
                       "op": "<", "right": {"kind":"const","value":30}}],
            "exit":  [{"left": {"kind":"indicator","name":"rsi","args":{"period":14}},
                       "op": ">", "right": {"kind":"const","value":70}}],
        },
        "stop_pct": Decimal("0.05"),
    })
    ```

    다른 전략들과 마찬가지로 손절은 필수다 (SPEC §5 규칙 6).
    """

    name: ClassVar[str] = "rule"

    #: 생성자에 `talib_functions=` 를 받는다. 구성 지점이 이 플래그를 보고 넘긴다.
    #: 이유는 `Strategy.wants_talib_functions` 의 docstring 에 있다.
    wants_talib_functions: ClassVar[bool] = True

    #: 생성자에 `chart_patterns=` 를 받는다. `wants_talib_functions` 와 같은 사정 —
    #: 워밍업이 `__init__` 에서 확정되는데 패턴별 `lookback` 을 core 가 모른다.
    wants_chart_patterns: ClassVar[bool] = True

    #: 생성자에 `candles=` 를 받는다. 캔들패턴의 워밍업도 `__init__` 에서 확정된다.
    wants_candles: ClassVar[bool] = True

    param_specs: ClassVar[tuple[ParamSpec, ...]] = (
        # 규칙 자체. 구조 검증은 `parse_rules` 가 한다(ParamSpec 은 타입만 본다).
        ParamSpec("rules", dict, required=True),
        ParamSpec("stop_pct", Decimal, default=Decimal("0.05")),
        # 화면에서 붙인 이름. 로그·리포트에 그대로 실린다.
        ParamSpec("label", str, default=""),
    )

    def __init__(
        self,
        params: Mapping[str, object] | None = None,
        timeframe: Timeframe = Timeframe.D1,
        *,
        talib_functions: TalibFunctionSet | None = None,
        chart_patterns: ChartPatternSet | None = None,
        candles: CandlestickSet | None = None,
    ) -> None:
        raw = (params or {}).get("rules")
        if not isinstance(raw, Mapping):
            raise StrategyError("rules 는 {'entry': [...], 'exit': [...]} 객체여야 한다")
        # 둘 다 `super().__init__` 보다 먼저 둔다 — 거기서 `compute_warmup()` 이
        # 불리고, 그 계산이 이 두 개를 쓴다.
        # `talib_functions` 를 파싱에 넘기면 TA-Lib 함수 이름·출력 성분·인자도
        # 이 시점에 검증된다(주지 않으면 구조 검증만).
        self._talib_functions = talib_functions
        self._chart_patterns = chart_patterns
        self._candles = candles
        self.spec = parse_rules(
            raw, talib=talib_functions, patterns=chart_patterns, candles=candles
        )
        super().__init__(params, timeframe)
        self.stop_pct = self.param_decimal("stop_pct")
        self.label = self.param_str("label")
        if not Decimal(0) < self.stop_pct < Decimal(1):
            raise StrategyError(f"stop_pct 는 0 초과 1 미만이어야 한다: {self.stop_pct}")

    def compute_warmup(self) -> int:
        """규칙에서 계산한다. TA-Lib 함수를 쓰면 `lookback` 이 필요하다.

        **평가 시점의 접근은 `ctx.require_talib()` 이다.** 여기 저장한 포트는
        워밍업 계산 전용이며, 둘이 같은 객체를 가리키게 배선하는 것은 구성
        지점의 책임이다 (`cli.py` / `web/service.py`).
        """
        return spec_warmup(
            self.spec,
            talib=self._talib_functions,
            patterns=self._chart_patterns,
            candles=self._candles,
        )

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        # 청산을 먼저 본다. 같은 봉에서 둘 다 참이면 파는 쪽을 택한다 —
        # 보유 중이 아니면 플래너가 no_position 으로 거부하므로 손해가 없고,
        # 보유 중이면 청산 신호를 놓치지 않는 편이 안전하다.
        if evaluate_all(self.spec.exit, ctx):
            return [self._signal(bar, Side.SELL, "exit")]
        if evaluate_all(self.spec.entry, ctx):
            return [self._signal(bar, Side.BUY, "entry")]
        return []

    def _signal(self, bar: Bar, side: Side, which: str) -> Signal:
        conditions = self.spec.exit if which == "exit" else self.spec.entry
        detail = " AND ".join(c.describe() for c in conditions)
        prefix = f"{self.label}: " if self.label else ""
        return Signal(
            symbol=bar.symbol,
            side=side,
            strength=1.0,
            reason=f"{prefix}{which} [{detail}]",
            stop_price=self.stop_from_pct(side, bar.close, self.stop_pct),
        )


def available_indicators() -> dict[str, list[str]]:
    """화면이 보여줄 조립 가능한 항목들. UI 가 하드코딩하지 않게 서버가 알려준다."""
    return {
        "indicators": sorted(_INDICATORS),
        "indicator_args": {k: list(v) for k, v in sorted(_INDICATORS.items())},  # type: ignore[dict-item]
        "prices": sorted(_PRICES),
        "operators": sorted(_OPERATORS),
        # 구간 항목 — 현재 봉을 제외한 직전 N봉의 최고/최저. 돌파 전략의 재료다.
        "fundamentals": sorted(_FUNDAMENTALS),
        "windows": sorted(_WINDOWS),
        # `mult` 는 선택 인자다 — 없으면 1 배. 거래량 배수·돌파 확인폭을 여기로 준다.
        "window_args": {name: ["period"] for name in sorted(_WINDOWS)},  # type: ignore[dict-item]
    }


def available_candles(candles: CandlestickSet | None) -> dict[str, dict[str, float]]:
    """캔들패턴 이름 → 파라미터 기본값. 미설치면 빈 dict (화면이 칸을 감춘다).

    `available_patterns` 와 모양이 같다. 61개 중 7개만 `penetration` 을 받으므로
    나머지는 값이 빈 dict 다.
    """
    if candles is None:
        return {}
    return {name: candles.params(name) for name in candles.names()}


def available_patterns(patterns: ChartPatternSet | None) -> dict[str, dict[str, float]]:
    """차트 패턴 이름 → 파라미터 기본값. 화면이 인자 칸을 만드는 근거다.

    `available_indicators()` 와 합치지 않는 이유: 그쪽은 인자 **이름만** 주면
    되지만 패턴은 **기본값**까지 보여줘야 한다. 자바에서 고른 값과 다른지
    사용자가 눈으로 확인할 수 있어야 하기 때문이다.

    포트가 없으면 빈 dict — 화면이 패턴 칸을 감춘다.
    """
    if patterns is None:
        return {}
    return {name: patterns.params(name) for name in patterns.names()}
