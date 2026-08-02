"""`CandlestickSet` 포트의 TA-Lib 구현 — **선택 설치** (Phase 4-1 ③, D-015).

TA-Lib 의 `CDL*` 61종을 얇게 감싼다. **수식을 재구현하지 않는다** — 캔들패턴은
"몸통이 직전 몸통을 감싸는가", "위꼬리가 몸통의 2배인가" 같은 규칙이 패턴마다
다르고, 61개를 numpy 로 옮겨 적는 것은 옮겨 적는 과정에서 틀릴 뿐이다.

## numpy 짝이 없다 — 그래서 별도 포트다

`IndicatorSet` 은 `NumpyIndicators`/`TalibIndicators` 두 구현이 1e-9 로 일치하고,
그래서 `indicators.impl` 을 바꿔도 백테스트가 갈리지 않는다 (D-010). 캔들패턴은
그 보증을 줄 수 없다. `IndicatorSet` 에 섞어 넣으면 "기본 구현만으로 전체가
동작한다"는 약속이 이 부분에서만 조용히 깨진다.

그래서 `CandlestickSet` 을 **별도 옵셔널 포트**로 두었다 (D-015). 결과:

- 기본 지표는 TA-Lib 없이 그대로 동작한다 (약속 유지)
- **캔들패턴을 쓰는 전략만** `uv sync --extra talib` 를 요구한다
- 소비자는 `StrategyContext.candles` 가 `None` 일 수 있음을 안다

## 출력 규약 (TA-Lib 그대로)

봉마다 정수이며 `+100`(강세)/`-100`(약세)/`0`(패턴 없음)이다. 일부 패턴은
`±200` 도 낸다. **워밍업 구간은 NaN 이 아니라 `0`** 이다 — `IndicatorSet` 의
NaN 규약과 다르며, TA-Lib 이 그렇게 낸다(실측: dtype int32, NaN 없음).
"""

from collections.abc import Mapping, Sequence
from decimal import Decimal

# 타입 스텁이 없는 것은 pyproject 의 mypy override 에서 일괄 처리한다.
# 최상단 import 규약은 `talib_set.py` 와 같다 — 미설치면 즉시 ImportError.
import talib

# `talib/abstract.py` 가 `_ta_lib` 에서 끌어오지만 스텁이 재수출로 선언하지 않아
# mypy 가 attr-defined 로 잡는다. 런타임은 정상이다 (`talib_functions.py` 와 같은 사정).
from talib.abstract import Function  # type: ignore[attr-defined]

from qus.adapters.indicators._shared import check_same_length, to_float_array
from qus.core.errors import ValidationError

#: TA-Lib 캔들패턴 함수 이름 접두사.
_CDL_PREFIX = "CDL"


def _discover() -> tuple[str, ...]:
    """설치된 TA-Lib 이 제공하는 `CDL*` 이름들.

    하드코딩하지 않는 이유: TA-Lib 버전에 따라 패턴이 늘 수 있고, 목록을 손으로
    적어 두면 새 패턴이 조용히 빠진다. 모듈 로드 시 한 번만 조회한다.
    """
    # `get_functions()` 는 TA-Lib 스텁에 타입이 없다. 반환값을 여기서 확정한다.
    functions: list[str] = talib.get_functions()  # type: ignore[no-untyped-call]
    return tuple(sorted(n for n in functions if n.startswith(_CDL_PREFIX)))


#: 모듈 로드 시 1회 조회. 매 호출마다 `get_functions()` 를 도는 것은 낭비다.
_NAMES: tuple[str, ...] = _discover()
_NAME_SET: frozenset[str] = frozenset(_NAMES)


def _check(name: str) -> str:
    """이름을 정규화하고 검증한다. 모르는 이름은 **거부한다.**

    오타를 조용히 0 으로 돌려주면 "패턴이 한 번도 안 잡히는 전략"이 되어,
    전략이 잘못됐는지 이름이 틀렸는지 구분할 수 없다.
    """
    key = name.strip().upper()
    if key not in _NAME_SET:
        raise ValidationError(
            f"unknown candlestick pattern: {name!r} (사용 가능 {len(_NAMES)}개, "
            f"예: {', '.join(_NAMES[:3])} ...)"
        )
    return key


class TalibCandlesticks:
    """TA-Lib 기반 `CandlestickSet` 구현."""

    def names(self) -> list[str]:
        """인식 가능한 패턴 이름 (정렬됨). 설치된 TA-Lib 기준 61개."""
        return list(_NAMES)

    def params(self, name: str) -> dict[str, float]:
        """파라미터 기본값. **61개 중 7개만** `penetration` 을 받는다.

        `talib.abstract` 에 물어본다 — 어느 7개인지 손으로 적어 두면 TA-Lib 이
        바뀔 때 어긋나고, 자바 쪽도 같은 방식으로 뽑는다.
        """
        return {k: float(v) for k, v in Function(_check(name)).parameters.items()}

    def lookback(self, name: str, args: Mapping[str, float] | None = None) -> int:
        """첫 판정이 가능해지기까지 필요한 봉 수. **TA-Lib 이 알려주는 값이다.**"""
        fn = Function(_check(name))
        if args:
            fn.parameters = {**fn.parameters, **{k: float(v) for k, v in args.items()}}
        return int(fn.lookback)

    def pattern(
        self,
        name: str,
        open_: Sequence[Decimal],
        high: Sequence[Decimal],
        low: Sequence[Decimal],
        close: Sequence[Decimal],
        args: Mapping[str, float] | None = None,
    ) -> list[int]:
        """패턴 하나를 인식해 봉별 점수를 돌려준다.

        모르는 이름은 **거부한다.** 오타(`CDLENGULFING` → `CDLENGULFING2`)를 조용히
        0 으로 돌려주면 "패턴이 한 번도 안 잡히는 전략"이 되어, 전략이 잘못됐는지
        이름이 틀렸는지 구분할 수 없다.
        """
        key = _check(name)
        check_same_length("candles", open=open_, high=high, low=low, close=close)

        o = to_float_array(open_, "candles.open")
        h = to_float_array(high, "candles.high")
        low_arr = to_float_array(low, "candles.low")
        c = to_float_array(close, "candles.close")
        if o.size == 0:
            return []

        # `penetration` 을 받는 7개는 인자를 실어 부른다. 자바에서 조정한 값을
        # 기본값으로 뭉개면 같은 이름의 다른 전략이 된다.
        if args:
            unknown = sorted(set(args) - set(self.params(key)))
            if unknown:
                available = ", ".join(sorted(self.params(key))) or "(없음)"
                raise ValidationError(
                    f"{key}: 모르는 인자다(오타?) {unknown} (사용 가능: {available})"
                )
            fn = Function(key)
            fn.parameters = {**fn.parameters, **{k: float(v) for k, v in args.items()}}
            result = fn({"open": o, "high": h, "low": low_arr, "close": c})
        else:
            result = getattr(talib, key)(o, h, low_arr, c)
        # TA-Lib 은 int32 배열을 준다. 파이썬 int 로 확정해 돌려준다.
        return [int(v) for v in result]
