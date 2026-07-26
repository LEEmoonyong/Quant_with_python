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
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from math import isnan
from typing import ClassVar

from qus.core.errors import StrategyError
from qus.core.models import Bar, Side, Signal, Timeframe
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

#: 지원하는 비교/교차 연산자.
_OPERATORS: frozenset[str] = frozenset({"<", "<=", ">", ">=", "cross_above", "cross_below"})


@dataclass(frozen=True, slots=True)
class Operand:
    """조건의 한쪽 항.

    `kind` 는 셋 중 하나다:
    - `indicator` — `name` 이 `_INDICATORS` 의 키. `args` 에 기간 등을 준다
    - `price` — `name` 이 `open/high/low/close/volume`
    - `const` — `value` 를 그대로 쓴다
    """

    kind: str
    name: str = ""
    args: Mapping[str, float] = field(default_factory=dict)
    value: float = 0.0

    def describe(self) -> str:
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
def parse_operand(raw: Mapping[str, object]) -> Operand:
    """dict → `Operand`. 모르는 이름·빠진 인자는 여기서 거부한다."""
    kind = str(raw.get("kind", "")).strip().lower()
    if kind == "const":
        value = raw.get("value")
        if not isinstance(value, int | float) or isinstance(value, bool):
            raise StrategyError(f"const 피연산자에 숫자 value 가 필요하다: {raw!r}")
        # 캐스팅하지 않고 받은 숫자를 그대로 둔다 (core 에서 float() 금지, D-007).
        # int 든 float 든 비교 연산에는 차이가 없다.
        return Operand(kind="const", value=value)

    name = str(raw.get("name", "")).strip().lower()
    if kind == "price":
        if name not in _PRICES:
            raise StrategyError(
                f"모르는 가격 항목이다: {name!r} (가능: {', '.join(sorted(_PRICES))})"
            )
        return Operand(kind="price", name=name)

    if kind != "indicator":
        raise StrategyError(f"kind 는 indicator/price/const 여야 한다: {kind!r}")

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


def parse_condition(raw: Mapping[str, object]) -> Condition:
    op = str(raw.get("op", "")).strip()
    if op not in _OPERATORS:
        raise StrategyError(f"모르는 연산자다: {op!r} (가능: {', '.join(sorted(_OPERATORS))})")
    left, right = raw.get("left"), raw.get("right")
    if not isinstance(left, Mapping) or not isinstance(right, Mapping):
        raise StrategyError(f"조건에 left/right 가 필요하다: {raw!r}")
    return Condition(left=parse_operand(left), op=op, right=parse_operand(right))


def parse_rules(raw: Mapping[str, object]) -> RuleSpec:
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

    entry = tuple(parse_condition(c) for c in entry_raw if isinstance(c, Mapping))
    exit_ = tuple(parse_condition(c) for c in exit_raw if isinstance(c, Mapping))
    if len(entry) != len(entry_raw):
        raise StrategyError("entry 에 객체가 아닌 항목이 있다")
    if len(exit_) != len(exit_raw):
        raise StrategyError("exit 에 객체가 아닌 항목이 있다")
    return RuleSpec(entry=entry, exit=exit_)


# ----------------------------------------------------------------------
# 평가
# ----------------------------------------------------------------------
def operand_warmup(operand: Operand) -> int:
    """이 피연산자가 값을 내려면 필요한 최소 봉 수.

    지표 구현의 워밍업 규약과 맞춘다 (D-015 표):
    `adx` 는 `2*period`, `macd` 는 `(slow-1)+(signal-1)+1`,
    `stoch` 은 `(fastk-1)+(slowk-1)+(slowd-1)+1`.
    """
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


def spec_warmup(spec: RuleSpec) -> int:
    """규칙 전체의 워밍업. 가장 늦게 유효해지는 피연산자 + 2 (교차 판정용)."""
    need = 1
    for condition in (*spec.entry, *spec.exit):
        need = max(need, operand_warmup(condition.left), operand_warmup(condition.right))
    return need + 2


def _series(operand: Operand, ctx: StrategyContext) -> Sequence[Decimal] | Sequence[float]:
    """피연산자를 히스토리와 같은 길이의 계열로 만든다.

    가격은 `Decimal`, 지표는 `float` 인 채로 둔다 — 섞지 않고 **비교만** 하므로
    변환이 필요 없다 (모듈 docstring).
    """
    if operand.kind == "const":
        return [operand.value] * len(ctx.history)
    if operand.kind == "price":
        return [getattr(bar, operand.name) for bar in ctx.history]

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


def _at(series: Sequence[Decimal] | Sequence[float], back: int) -> Decimal | float | None:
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
    ) -> None:
        raw = (params or {}).get("rules")
        if not isinstance(raw, Mapping):
            raise StrategyError("rules 는 {'entry': [...], 'exit': [...]} 객체여야 한다")
        # 워밍업 계산에 규칙이 필요하므로 super().__init__ 보다 먼저 파싱한다.
        self.spec = parse_rules(raw)
        super().__init__(params, timeframe)
        self.stop_pct = self.param_decimal("stop_pct")
        self.label = self.param_str("label")
        if not Decimal(0) < self.stop_pct < Decimal(1):
            raise StrategyError(f"stop_pct 는 0 초과 1 미만이어야 한다: {self.stop_pct}")

    def compute_warmup(self) -> int:
        return spec_warmup(self.spec)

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
    }
