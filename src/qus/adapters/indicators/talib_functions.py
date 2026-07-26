"""`TalibFunctionSet` 포트의 TA-Lib 구현 — **선택 설치**.

TA-Lib 의 비패턴 함수 99개를 `talib.abstract` 로 얇게 감싼다. `talib_candles.py`
(D-015)와 같은 성격이며, 같은 이유로 `IndicatorSet` 과 분리돼 있다: **numpy 짝이 없다.**

## 왜 함수별 메서드를 만들지 않는가

`talib.abstract` 가 함수마다 입력 계열·파라미터·기본값·출력 개수·그룹을 전부
알려준다(실측 2026-07-26). 99개를 손으로 적어 두면

- 그중 어딘가는 틀리고 (특히 워밍업 개수와 출력 순서)
- 새 TA-Lib 버전이 함수를 추가해도 따라오지 못하고
- 화면의 인자 입력칸을 또 한 번 손으로 적어야 한다

메타데이터를 그대로 흘려보내는 쪽이 **적게 틀린다.** 그래서 이 모듈에는 지표
공식이 한 줄도 없다.

## 무엇을 빼는가

- **Pattern Recognition (`CDL*`) 61개** — `TalibCandlesticks` 가 이미 담당한다.
  같은 함수가 두 곳에서 나오면 사용자가 어느 쪽을 쓸지 알 수 없다.
- **`MAVP` 1개** — 입력으로 `periods` **계열**을 요구한다. 봉마다 다른 기간 배열을
  OHLCV 에서 만들 수 없다 (실측: `input_arrays parameter missing required data
  key: periods`). 제네릭 호출로는 부를 수 없는 유일한 비패턴 함수다.

161 - 61 - 1 = **99개**.

## 조용히 틀리는 것을 막는 세 가지

1. **모르는 함수 이름 거부** — 오타를 NaN 계열로 돌려주면 "전략이 틀렸나 이름이
   틀렸나"를 구분할 수 없다 (`talib_candles.py` 와 같은 판단)
2. **모르는 파라미터 이름 거부** — `timeperid=14` 를 무시하면 기본값 14 로 돌아서
   "인자를 바꿨는데 결과가 안 변한다"가 된다
3. **정수 파라미터에 소수 거부** — `int(14.7) == 14` 로 절삭하면 사용자가 넣은
   값과 실제로 도는 값이 달라진다. 단 `14.0`(JSON 왕복)은 받는다

## 출력 규약

`IndicatorSet` 과 같다 — 길이는 입력과 같고 **워밍업 구간은 NaN** 이다.
(`CandlestickSet` 만 0 을 쓴다. TA-Lib 의 `CDL*` 이 정수를 내기 때문이다.)
출력은 항상 `list[list[float]]` 이며, 단일 출력 함수도 리스트 1개로 감싼다.
`MAXINDEX` 처럼 TA-Lib 이 int32 로 주는 것도 float 로 맞춘다.
"""

import copy
import math
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

# 타입 스텁이 없는 것은 pyproject 의 mypy override 에서 일괄 처리한다.
# 최상단 import 규약은 `talib_set.py` 와 같다 — 미설치면 즉시 ImportError.
import talib

# `talib/__init__.py` 와 `talib/abstract.py` 가 `_ta_lib` 에서 끌어오지만 스텁이
# 재수출로 선언하지 않아 mypy 가 attr-defined 로 잡는다. 런타임은 정상이다
# (`talib_set.py` 의 `MA_Type` 과 같은 사정).
from talib import MA_Type  # type: ignore[attr-defined]
from talib.abstract import Function  # type: ignore[attr-defined]

from qus.adapters.indicators._shared import check_same_length, to_float_array, to_out_list
from qus.core.errors import ValidationError

#: `CandlestickSet` 이 담당하는 그룹. 여기서는 노출하지 않는다.
_EXCLUDED_GROUP = "Pattern Recognition"

#: 제네릭 호출로 부를 수 없는 함수. OHLCV 밖의 입력 계열을 요구한다.
_EXCLUDED_NAMES = frozenset({"MAVP"})

#: 이동평균 종류를 받는 파라미터의 이름 접미사 (`matype`, `fastmatype`, `slowmatype` ...).
_MATYPE_SUFFIX = "matype"


def _discover() -> tuple[tuple[str, ...], dict[str, str]]:
    """(노출할 함수 이름들, 이름→그룹).

    하드코딩하지 않는 이유는 `talib_candles.py` 와 같다: 목록을 손으로 적어 두면
    새 TA-Lib 버전의 함수가 조용히 빠진다. 모듈 로드 시 한 번만 조회한다.
    """
    groups: dict[str, list[str]] = talib.get_function_groups()  # type: ignore[no-untyped-call]
    group_of: dict[str, str] = {}
    for group, names in groups.items():
        if group == _EXCLUDED_GROUP:
            continue
        for name in names:
            if name not in _EXCLUDED_NAMES:
                group_of[name] = group
    return tuple(sorted(group_of)), group_of


_NAMES, _GROUP_OF = _discover()
_NAME_SET: frozenset[str] = frozenset(_NAMES)


def _ma_type_table() -> tuple[dict[str, Any], ...]:
    """`matype` 의 0~8 ↔ 이름 표.

    저장은 정수(TA-Lib 계약 그대로)로 하고, 화면이 드롭다운을 그릴 수 있게 이름을
    메타데이터로 함께 실어보낸다. 사용자가 "1 = EMA"를 외우게 하지 않는다.
    """
    shorts = {getattr(MA_Type, attr): attr for attr in dir(MA_Type) if not attr.startswith("_")}
    return tuple(
        {"value": value, "short": shorts[value], "label": str(MA_Type[value])}
        for value in sorted(shorts)
    )


_MA_TYPES = _ma_type_table()

#: `info()` 결과 캐시. `Function` 생성은 공짜가 아니고 메타데이터는 불변이다.
_INFO_CACHE: dict[str, dict[str, Any]] = {}


def _resolve(name: str) -> str:
    """이름을 정규화하고 목록에 있는지 확인한다. 없으면 거부."""
    key = name.strip().upper()
    if key not in _NAME_SET:
        hint = ""
        if key.startswith("CDL"):
            # 캔들패턴을 여기로 부르는 것은 흔한 착각이다. 어디로 가야 하는지 알려준다.
            hint = " — 캔들패턴은 CandlestickSet 을 쓴다 (D-015)"
        raise ValidationError(
            f"unknown TA-Lib function: {name!r} (사용 가능 {len(_NAMES)}개, "
            f"예: {', '.join(_NAMES[:3])} ...){hint}"
        )
    return key


def _flatten_inputs(input_names: Mapping[str, Any]) -> list[str]:
    """TA-Lib 의 입력 선언을 계열 이름 리스트로 평탄화한다.

    선언 형태가 함수마다 다르다: `{'price': 'close'}`,
    `{'prices': ['high','low','close']}`, `{'price0': 'high', 'price1': 'low'}`,
    `{'price': 'close', 'prices': ['volume']}`. 호출부(화면·규칙 엔진)가 알아야 하는
    것은 "어떤 계열이 쓰이는가" 하나뿐이므로 여기서 한 형태로 만든다.
    """
    flat: list[str] = []
    for value in input_names.values():
        if isinstance(value, str):
            flat.append(value)
        else:
            flat.extend(value)
    return flat


def _build_info(key: str) -> dict[str, Any]:
    """TA-Lib 메타데이터를 JSON 으로 그대로 나갈 수 있는 평범한 dict 으로 정규화한다.

    `OrderedDict` 를 그대로 흘리지 않는 이유: 이 값은 대시보드 API 로 나가고,
    화면이 인자 칸을 자동 생성하는 근거가 된다. 형태가 함수마다 다르면 화면 쪽에
    분기가 생기고, 그 분기는 결국 여기서 한 번 정리하는 것과 같은 일을 99번 한다.
    """
    raw: dict[str, Any] = Function(key).info
    parameters = {str(k): v for k, v in raw["parameters"].items()}
    param_enums = {name: list(_MA_TYPES) for name in parameters if name.endswith(_MATYPE_SUFFIX)}
    return {
        "name": str(raw["name"]),
        "group": _GROUP_OF[key],
        "display_name": str(raw.get("display_name", "")),
        "inputs": _flatten_inputs(raw["input_names"]),
        "parameters": parameters,
        "param_enums": param_enums,
        "outputs": [str(o) for o in raw["output_names"]],
    }


def _info_of(key: str) -> dict[str, Any]:
    """캐시된 메타데이터(원본). 외부로 나갈 때는 복사해서 준다."""
    cached = _INFO_CACHE.get(key)
    if cached is None:
        cached = _build_info(key)
        _INFO_CACHE[key] = cached
    return cached


def _coerce_args(
    key: str, defaults: Mapping[str, Any], args: Mapping[str, float]
) -> dict[str, Any]:
    """인자를 검증하고 TA-Lib 이 받는 타입으로 맞춘다.

    기본값의 타입이 곧 기대 타입이다 — `timeperiod` 는 int, `nbdevup` 은 float.
    TA-Lib 은 int 자리에 float 를 주면 `TypeError` 로 거부한다(실측). 화면·JSON 을
    거쳐 온 `14.0` 을 그것 때문에 못 쓰게 만들 이유는 없으므로 정수값 float 은 받고,
    **정수가 아닌 값은 거부한다**(절삭하면 사용자가 넣은 값과 도는 값이 달라진다).
    """
    unknown = sorted(set(args) - set(defaults))
    if unknown:
        available = sorted(defaults) or ["(없음)"]
        raise ValidationError(f"{key}: unknown parameter(s) {unknown} (사용 가능: {available})")

    coerced: dict[str, Any] = {}
    for name, value in args.items():
        default = defaults[name]
        if isinstance(default, int):
            coerced[name] = _as_int(key, name, value)
        else:
            coerced[name] = _as_float(key, name, value)
    return coerced


def _as_int(key: str, name: str, value: float) -> int:
    """정수 파라미터 변환. `14.0` 은 허용, `14.7` 은 거부."""
    try:
        if not math.isfinite(value):
            raise ValidationError(f"{key}.{name} must be a finite number (got {value!r})")
        as_int = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValidationError(f"{key}.{name}: non-numeric parameter {value!r}") from exc
    if as_int != value:
        raise ValidationError(f"{key}.{name} must be an integer (got {value!r})")
    return as_int


def _as_float(key: str, name: str, value: float) -> float:
    """실수 파라미터 변환."""
    try:
        as_float = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValidationError(f"{key}.{name}: non-numeric parameter {value!r}") from exc
    if not math.isfinite(as_float):
        raise ValidationError(f"{key}.{name} must be a finite number (got {value!r})")
    return as_float


def _prepare(key: str, args: Mapping[str, float]) -> Any:
    """파라미터가 적용된 `talib.abstract.Function` 을 만든다.

    호출마다 새로 만든다. `set_parameters` 는 인스턴스를 변경하므로 공유하면 이전
    호출의 인자가 다음 호출에 남는다 — 캐시해서 얻는 속도보다 그 버그가 비싸다.

    반환 타입이 `Any` 인 이유: `talib.abstract.Function` 에 타입 스텁이 없다.
    """
    coerced = _coerce_args(key, _info_of(key)["parameters"], args)
    function = Function(key)
    if coerced:
        try:
            function.set_parameters(**coerced)
        except ValidationError:
            raise
        except Exception as exc:
            # TA-Lib 은 범위 위반을 평범한 Exception/TypeError 로 던진다.
            # 어댑터 예외를 도메인 예외로 변환해서 올린다 (CLAUDE.md §6).
            raise ValidationError(f"{key}: invalid parameters {dict(coerced)} — {exc}") from exc
    return function


class TalibFunctions:
    """TA-Lib 기반 `TalibFunctionSet` 구현."""

    def names(self) -> list[str]:
        """호출 가능한 함수 이름 (대문자, 정렬됨). 설치된 TA-Lib 기준 99개."""
        return list(_NAMES)

    # `dict[str, Any]`: TA-Lib 메타데이터의 값 타입이 키마다 다르다 (포트 주석 참고).
    def info(self, name: str) -> dict[str, Any]:
        """함수 메타데이터. 모르는 이름이면 예외.

        **복사본을 준다.** 캐시를 그대로 내보내면 호출부가 실수로 고쳤을 때 그 뒤의
        모든 호출이 오염되고, 원인을 찾는 자리가 여기서 아주 멀어진다.
        """
        return copy.deepcopy(_info_of(_resolve(name)))

    def lookback(self, name: str, args: Mapping[str, float]) -> int:
        """첫 유효값 직전까지 필요한 봉 수. TA-Lib 이 알려주는 값을 그대로 쓴다.

        **음수는 거부한다.** TA-Lib 은 파라미터가 범위를 벗어나면 `set_parameters`
        에서 통과시키고 `lookback` 으로 `-1` 을 돌려준다(실측: `RSI(timeperiod=1)`).
        그 값을 워밍업으로 쓰면 지표가 NaN 인 구간에서 신호를 내는 전략이 된다.
        """
        key = _resolve(name)
        raw = _prepare(key, args).lookback
        value = int(raw)
        if value < 0:
            raise ValidationError(
                f"{key}: invalid parameters {dict(args)} — TA-Lib lookback={value}"
            )
        return value

    def call(
        self,
        name: str,
        *,
        open_: Sequence[Decimal],
        high: Sequence[Decimal],
        low: Sequence[Decimal],
        close: Sequence[Decimal],
        volume: Sequence[Decimal],
        args: Mapping[str, float],
    ) -> list[list[float]]:
        """함수를 호출해 출력명 순서대로 계열들을 돌려준다."""
        key = _resolve(name)
        check_same_length(
            f"talib.{key}", open=open_, high=high, low=low, close=close, volume=volume
        )
        outputs = _info_of(key)["outputs"]

        series = {
            "open": to_float_array(open_, f"talib.{key}.open"),
            "high": to_float_array(high, f"talib.{key}.high"),
            "low": to_float_array(low, f"talib.{key}.low"),
            "close": to_float_array(close, f"talib.{key}.close"),
            "volume": to_float_array(volume, f"talib.{key}.volume"),
        }
        if series["close"].size == 0:
            # 빈 입력에 C 함수를 태우지 않는다. 출력 개수만 맞춰 돌려준다.
            return [[] for _ in outputs]

        function = _prepare(key, args)
        try:
            result = function(series)
        except ValidationError:
            raise
        except Exception as exc:
            # 파라미터 범위 위반이 호출 시점에 터지는 경우도 있다 (실측:
            # `RSI(timeperiod=1)` → "TA_BAD_PARAM"). 도메인 예외로 변환한다.
            raise ValidationError(f"{key}: call failed with args {dict(args)} — {exc}") from exc

        # 단일 출력은 ndarray, 다중 출력은 ndarray 의 list 로 온다. 항상 list 로 맞춘다.
        arrays = result if isinstance(result, list) else [result]
        return [to_out_list(array) for array in arrays]
