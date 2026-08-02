"""전략 베이스 클래스.

`Strategy` 는 포트가 아니라 **도메인 베이스 클래스**다. `on_start`/`on_fill` 기본 구현,
파라미터 검증, 워밍업 계산, 마감 봉 가드 같은 공유 로직을 상속으로 재사용하므로
Protocol 이 아니라 ABC 다 (D-003).

## 여기 없는 것

브로커, 피드, 저장소. 전략이 볼 수 있는 것은 `StrategyContext` 가 전부이고
전략의 산출물은 `Signal` 뿐이다. 주문 변환은 sizing + RiskManager + Engine 의
책임이다 (ARCHITECTURE §5).

## 베이스가 막아주는 것

1. **미마감 봉** — `is_final=False` 인 봉이 오면 예외다. 진행 중인 봉으로 지표를
   계산하면 봉이 마감될 때까지 신호가 계속 바뀐다(리페인팅). CLAUDE.md 규칙 5.
2. **타임프레임 불일치** — 5분봉 전략에 일봉이 흘러들어오는 사고.
3. **워밍업 부족** — 지표가 아직 의미 없는 구간에서는 빈 리스트를 돌려준다.

이 가드는 `__init_subclass__` 가 하위 클래스의 `on_bar` 를 감싸서 적용한다.
개별 전략이 매번 같은 세 줄을 쓰다가 한 번 빼먹는 것을 막기 위해서다.
"""

import functools
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_UP, Decimal, InvalidOperation
from math import isnan
from typing import ClassVar, TypeVar

from qus.core.errors import StrategyError
from qus.core.models import Bar, Fill, Side, Signal, Timeframe
from qus.core.strategy.context import StrategyContext

# 미국 주식 호가 단위. 손절가를 여기에 맞춰 고정한다.
_TICK = Decimal("0.01")

# 감싼 on_bar 에 남기는 표식. 상속이 깊어져도 이중으로 감싸지 않는다.
_GUARD_FLAG = "_qus_bar_guarded"


@dataclass(frozen=True, slots=True)
class ParamSpec:
    """전략 파라미터 하나의 선언.

    전략이 `params` 를 직접 뒤지지 않게 하려는 장치다. 선언해 두면 누락·오타·
    타입 불일치를 **전략을 만드는 시점에** 잡는다. 백테스트를 30분 돌린 뒤
    `KeyError` 를 보는 것보다 낫다.
    """

    name: str
    kind: type[object]  # int / float / Decimal / str / bool
    default: object | None = None
    required: bool = False


def pair_at_end(line: Sequence[float]) -> tuple[float, float] | None:
    """지표 시계열의 마지막 두 값 `(직전, 현재)`.

    교차 판정은 항상 이 두 값으로 한다. "현재값이 크다"가 아니라 "직전에는
    작았는데 지금 크다"를 봐야 교차한 봉에서만 신호가 나기 때문이다.

    길이가 모자라거나 NaN(워밍업 구간)이면 `None` 이다. 0.0 으로 대체하면
    워밍업 구간이 가짜 교차를 만든다.
    """
    if len(line) < 2:
        return None
    prev, cur = line[-2], line[-1]
    if isnan(prev) or isnan(cur):
        return None
    return prev, cur


# ----------------------------------------------------------------------
# 파라미터 해석
# ----------------------------------------------------------------------
def _coerce(spec: ParamSpec, raw: object) -> object:
    """설정값을 선언된 타입으로 맞춘다. 맞출 수 없으면 예외다."""
    kind = spec.kind
    if kind is bool:
        if isinstance(raw, bool):
            return raw
    elif kind is int:
        # 파이썬에서 bool 은 int 의 하위 타입이라 그냥 두면 조용히 통과한다.
        if isinstance(raw, int) and not isinstance(raw, bool):
            return raw
    elif kind is float:
        if isinstance(raw, float):
            return raw
        if isinstance(raw, int) and not isinstance(raw, bool):
            # int → float 승격. float() 캐스팅은 core 순수성 검사가 막으므로 산술로 올린다 (D-007).
            return raw + 0.0
    elif kind is Decimal:
        # float 는 받지 않는다. 돈이 되는 숫자에 float 를 넣는 통로를 열지 않는다 (D-007).
        if isinstance(raw, Decimal):
            return raw
        if isinstance(raw, (int, str)) and not isinstance(raw, bool):
            try:
                return Decimal(raw)
            except InvalidOperation:
                pass
    elif kind is str:
        if isinstance(raw, str):
            return raw
    elif kind is dict:
        # 중첩 설정을 받는 파라미터(예: RuleStrategy 의 `rules`). 얕은 복사를 해
        # 호출부가 나중에 원본을 바꿔도 전략이 영향을 받지 않게 한다.
        if isinstance(raw, Mapping):
            return dict(raw)
    else:  # pragma: no cover - ParamSpec 을 잘못 선언한 경우
        raise StrategyError(f"지원하지 않는 파라미터 타입이다: {spec.name}={kind!r}")

    raise StrategyError(
        f"파라미터 {spec.name!r} 는 {kind.__name__} 이어야 한다: {raw!r} ({type(raw).__name__})"
    )


def _resolve_params(
    specs: Sequence[ParamSpec],
    given: Mapping[str, object],
) -> dict[str, object]:
    known = {spec.name for spec in specs}
    unknown = sorted(set(given) - known)
    if unknown:
        raise StrategyError(f"모르는 파라미터다(오타?): {unknown}. 사용 가능: {sorted(known)}")

    resolved: dict[str, object] = {}
    for spec in specs:
        if spec.name in given:
            resolved[spec.name] = _coerce(spec, given[spec.name])
        elif spec.required:
            raise StrategyError(f"필수 파라미터가 없다: {spec.name!r} (기본값이 없는 값이다)")
        elif spec.default is None:
            resolved[spec.name] = None
        else:
            resolved[spec.name] = _coerce(spec, spec.default)
    return resolved


# ----------------------------------------------------------------------
# on_bar 가드
# ----------------------------------------------------------------------
_OnBar = Callable[["Strategy", Bar, StrategyContext], list[Signal]]

#: 하위 클래스의 `on_bar` 를 그 클래스 타입 그대로 돌려주기 위한 것.
_S = TypeVar("_S", bound="Strategy")
_OnBarOf = Callable[[_S, Bar, StrategyContext], list[Signal]]


def self_guarded(fn: _OnBarOf[_S]) -> _OnBarOf[_S]:
    """ "이 `on_bar` 는 가드를 스스로 한다" 는 표시.

    베이스의 가드는 `self.timeframe` / `self.warmup_bars` **하나**를 본다. 심볼마다
    그 값이 다른 전략(`RoutedStrategy`)은 그 가드를 쓸 수 없다 — 워밍업이 긴 종목
    때문에 짧은 종목이 계속 기다리게 된다.

    표시만 하고 감싸지 않는다. **가드를 없애는 것이 아니라 옮기는 것**이므로,
    이 표시를 붙인 전략은 미마감 봉·TF 불일치·워밍업을 직접 검사해야 한다.
    """
    setattr(fn, _GUARD_FLAG, True)
    return fn


def _guarded(fn: _OnBar) -> _OnBar:
    @functools.wraps(fn)
    def wrapper(self: "Strategy", bar: Bar, ctx: StrategyContext) -> list[Signal]:
        self.ensure_tradable(bar)
        if len(ctx.history) < self.warmup_bars:
            return []
        return fn(self, bar, ctx)

    setattr(wrapper, _GUARD_FLAG, True)
    return wrapper


# ----------------------------------------------------------------------
# Strategy
# ----------------------------------------------------------------------
class Strategy(ABC):
    """모든 전략의 부모. 여기에 브로커/피드가 새어 들어오면 설계 위반이다."""

    name: ClassVar[str] = ""
    """전략 식별자. `config/strategies/{name}.yaml` 및 CLI `--strategy` 와 같은 값."""

    param_specs: ClassVar[tuple[ParamSpec, ...]] = ()
    """이 전략이 받는 파라미터 선언. 여기 없는 키는 거부한다."""

    warmup_bars: int
    """신호를 내기 전에 필요한 최소 봉 수. `compute_warmup()` 이 계산한다."""

    timeframe: Timeframe

    wants_talib_functions: ClassVar[bool] = False
    """이 전략이 생성자에 `talib_functions=` 를 받는지.

    **기본은 `False` 이고, `RuleStrategy` 만 `True` 다.** 지금은 그것만이 지표를
    메타데이터로 다루는 전략이기 때문이다.

    ## 왜 베이스 생성자에 넣지 않았나

    `warmup_bars` 는 `__init__` 에서 확정되는데(엔진이 프리로드 개수를 정할 때
    읽으므로 나중에 바뀌면 안 된다), TA-Lib 함수의 워밍업은 어댑터만 아는
    `lookback` 이고 `core` 는 talib 을 import 할 수 없다 (D-001). 그래서 규칙
    전략은 생성 시점에 그 포트를 받아야 한다.

    그렇다고 베이스 생성자에 인자를 더하면 **`__init__` 을 정의한 모든 전략이**
    그것을 받아 넘기게 되고, 정작 쓰는 것은 하나다. `Strategy` 생성자가
    `(params, timeframe)` 뿐이라는 규약도 테스트로 지켜지고 있다
    (`test_전략은_브로커나_피드를_받지_않는다`, ARCHITECTURE §5).

    그래서 필요한 전략만 자기 생성자에 받고, 구성 지점은 이 플래그를 보고
    넘길지 결정한다. 플래그를 두는 이유는 `inspect.signature` 로 시그니처를
    들여다보는 것보다 의도가 드러나기 때문이다.
    """

    wants_chart_patterns: ClassVar[bool] = False
    """이 전략이 생성자에 `chart_patterns=` 를 받는지.

    `wants_talib_functions` 와 사정이 같다 — 차트 패턴 20종은 패턴마다 시작
    가드가 달라(`lookbackBars` 가 아닌 것들이 있다) 워밍업을 `core` 가 계산할 수
    없는데 `warmup_bars` 는 `__init__` 에서 확정되어야 한다. 역시 `RuleStrategy`
    만 `True` 다.

    한 가지 다르다: 이쪽 구현은 표준 라이브러리만 쓰므로 **`None` 이면 설치가
    아니라 배선이 빠진 것**이다.
    """

    def __init__(
        self,
        params: Mapping[str, object] | None = None,
        timeframe: Timeframe = Timeframe.D1,
    ) -> None:
        self._params = _resolve_params(self.param_specs, params or {})
        self.timeframe = timeframe
        self.warmup_bars = self.compute_warmup()
        if self.warmup_bars < 0:
            raise StrategyError(f"warmup_bars 는 0 이상이어야 한다: {self.warmup_bars}")

    def __init_subclass__(cls, **kwargs: object) -> None:
        """하위 클래스의 `on_bar` 를 가드로 감싼다.

        전략마다 "미마감 봉인가", "워밍업이 찼는가"를 직접 쓰게 하면 언젠가
        한 곳에서 빠진다. 빠진 그 전략이 리페인팅으로 백테스트를 부풀린다.
        """
        super().__init_subclass__(**kwargs)
        impl = cls.__dict__.get("on_bar")
        if impl is None or getattr(impl, _GUARD_FLAG, False):
            return
        cls.on_bar = _guarded(impl)  # type: ignore[assignment]

    # -- 하위 클래스가 채우는 것 ---------------------------------------
    @abstractmethod
    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        """마감된 봉에서만 호출된다. 반드시 순수 함수적으로 동작할 것.

        같은 `(bar, ctx)` 에 대해 항상 같은 결과여야 한다. 내부 상태로 결과가
        달라지면 백테스트를 재현할 수 없다.
        """

    def compute_warmup(self) -> int:
        """필요한 최소 봉 수. 파라미터에서 계산한다(예: MA200 → 200).

        `__init__` 에서 한 번 불린다. 기본값은 0(워밍업 없음)이다.
        """
        return 0

    # B027: 비어 있는 것이 의도다. 대부분의 전략은 이 훅이 필요 없으므로
    # abstractmethod 로 두면 모든 전략이 빈 구현을 복사해 넣게 된다 (ARCHITECTURE §5).
    def on_start(self, warmup: list[Bar], ctx: StrategyContext) -> None:  # noqa: B027
        """실행 시작 시 과거 봉을 한 번에 받는다. 기본은 아무것도 하지 않는다."""

    def on_fill(self, fill: Fill, ctx: StrategyContext) -> None:  # noqa: B027
        """자기 신호가 체결됐을 때. 기본은 아무것도 하지 않는다.

        포지션 추적은 엔진의 책임이므로 대부분의 전략은 이걸 구현할 필요가 없다.
        """

    # -- 공통 로직 ------------------------------------------------------
    @property
    def params(self) -> Mapping[str, object]:
        """검증을 마친 파라미터. 원본 dict 를 그대로 넘기지 않는다."""
        return dict(self._params)

    def ensure_tradable(self, bar: Bar) -> None:
        """이 봉으로 신호를 내도 되는지. 아니면 예외다."""
        if not bar.is_final:
            raise StrategyError(
                "미마감 봉으로는 신호를 내지 않는다(is_final=False, 리페인팅 방지): "
                f"{bar.symbol} {bar.ts.isoformat()}"
            )
        if bar.tf is not self.timeframe:
            raise StrategyError(
                f"timeframe 이 다른 봉이 들어왔다: bar={bar.tf} strategy={self.timeframe}"
            )

    def stop_from_pct(self, side: Side, price: Decimal, pct: Decimal) -> Decimal:
        """`price` 에서 `pct` 만큼 떨어진 손절가.

        전 구간이 `Decimal` 연산이다. 지표(`float`)에서 손절가를 만들지 않는
        이유는 D-007 이 금지하는 "지표 출력값을 주문 가격으로 쓰는 것"에
        해당하기 때문이다.

        반올림은 항상 **진입가에 가까운 쪽**으로 한다. 손절이 한 틱 일찍 걸리는
        것은 손해가 작아지는 방향이고, 늦게 걸리는 것은 커지는 방향이다.
        """
        if not Decimal(0) < pct < Decimal(1):
            raise StrategyError(f"stop_pct 는 0 초과 1 미만이어야 한다: {pct}")

        if side is Side.BUY:
            stop = (price * (Decimal(1) - pct)).quantize(_TICK, rounding=ROUND_UP)
            if stop >= price:
                stop = price - _TICK
        else:
            stop = (price * (Decimal(1) + pct)).quantize(_TICK, rounding=ROUND_DOWN)
            if stop <= price:
                stop = price + _TICK

        if stop <= 0:
            raise StrategyError(f"손절가가 0 이하다: price={price} pct={pct}")
        return stop

    # -- 파라미터 접근자 -------------------------------------------------
    def param_int(self, name: str) -> int:
        value = self._param(name)
        if isinstance(value, bool) or not isinstance(value, int):
            raise StrategyError(f"파라미터 {name!r} 는 int 가 아니다: {value!r}")
        return value

    def param_float(self, name: str) -> float:
        value = self._param(name)
        if isinstance(value, bool) or not isinstance(value, float):
            raise StrategyError(f"파라미터 {name!r} 는 float 가 아니다: {value!r}")
        return value

    def param_decimal(self, name: str) -> Decimal:
        value = self._param(name)
        if not isinstance(value, Decimal):
            raise StrategyError(f"파라미터 {name!r} 는 Decimal 이 아니다: {value!r}")
        return value

    def param_str(self, name: str) -> str:
        value = self._param(name)
        if not isinstance(value, str):
            raise StrategyError(f"파라미터 {name!r} 는 str 이 아니다: {value!r}")
        return value

    def _param(self, name: str) -> object:
        if name not in self._params:
            raise StrategyError(
                f"선언되지 않은 파라미터를 꺼냈다: {name!r}. "
                f"param_specs 에 추가할 것 (사용 가능: {sorted(self._params)})"
            )
        return self._params[name]
