"""차트 패턴 — 자바 `backtest.rule.pattern` 을 그대로 옮긴 것.

## 왜 어댑터인가

`IndicatorSet`(13개)·`CandlestickSet`(61개)과 같은 자리다. core 는 numpy 만 알고
(D-001), 패턴 판정은 도메인 규칙이 아니라 **구현 선택**이다.

## ★ 정통 패턴 인식이 아니다 ★

자바 `PatternUtil` 의 주석을 그대로 옮긴다:

> 본 프로젝트의 패턴 규칙은 "정확한 정통 패턴 인식"이 아니라, 백테스트에서
> 동작 가능한 **단순 휴리스틱**(피벗/구간 고저/간단한 평균) 기반으로 구현한다.

교과서의 더블탑과 다르다. 그래도 **자바와 같아야 한다** — 전략은 자바에서 고르고
집행은 여기서 하므로, 판정이 갈리면 자바에서 본 것과 다른 것을 실행하게 된다.
그래서 파라미터 기본값·비교 방향·경계(`>=` vs `>`)까지 원본을 따른다.

## 출력 규약

패턴이 **현재 봉에서** 성립하면 `100`(강세)/`-100`(약세), 아니면 `0`. TA-Lib
캔들패턴(`CandlestickSet`)과 같은 규약이라 화면·규칙 빌더가 한 벌로 다룬다.

## 판정 구간에 현재 봉을 넣지 않는다

자바가 `to = cur - 1` 로 피벗을 찾는다 — 현재 봉은 **돌파 확인**에만 쓴다.
현재 봉을 피벗 후보에 넣으면 아직 확정되지 않은 고점으로 패턴을 만들게 된다.
"""

from dataclasses import dataclass
from typing import Any

from qus.core.errors import ValidationError

#: 패턴 파라미터. 자바 `RuleFactory` 가 `intParam`/`doubleParam` 으로 넘기는 것들이라
#: 정수·실수가 섞인다. 읽을 때 `int()` 로 좁힌다.
_Params = dict[str, float]

#: 패턴 판정에 쓰는 피벗 창. 자바가 `int w = 2` 로 **하드코딩**했다.
#: 파라미터가 아니므로 여기서도 상수로 둔다 — 열어 두면 자바와 갈린다.
_PIVOT_WINDOW = 2


@dataclass(frozen=True, slots=True)
class PatternSpec:
    """패턴 하나의 이름·방향·파라미터 기본값."""

    name: str
    bullish: bool
    """성립 시 매수 신호인가. 약세 패턴은 `-100` 을 낸다."""

    params: dict[str, float]
    """자바 `RuleFactory` 의 기본값 그대로."""

    lookback_key: str = "lookbackBars"
    """워밍업을 계산할 파라미터 이름."""


#: 자바 `RuleFactory` 에서 옮긴 기본값. **값을 바꾸지 말 것** — 자바에서 고른
#: 전략이 여기서 다르게 판정된다.
_SPECS: dict[str, PatternSpec] = {
    "double_top": PatternSpec(
        "double_top",
        False,
        {
            "lookbackBars": 60,
            "topTolerancePct": 2.0,
            "minBarsBetween": 10,
            "neckLineBreakConfirm": 0.5,
        },
    ),
    "double_bottom": PatternSpec(
        "double_bottom",
        True,
        {
            "lookbackBars": 60,
            "bottomTolerancePct": 2.0,
            "minBarsBetween": 10,
            "neckLineBreakConfirm": 0.5,
        },
    ),
    "triple_top": PatternSpec(
        "triple_top",
        False,
        {
            "lookbackBars": 90,
            "topTolerancePct": 2.0,
            "minBarsBetween": 8,
            "neckLineBreakConfirm": 0.5,
        },
    ),
    "triple_bottom": PatternSpec(
        "triple_bottom",
        True,
        {
            "lookbackBars": 90,
            "bottomTolerancePct": 2.0,
            "minBarsBetween": 8,
            "neckLineBreakConfirm": 0.5,
        },
    ),
    "head_and_shoulders": PatternSpec(
        "head_and_shoulders",
        False,
        {
            "lookbackBars": 80,
            "shoulderTolerancePct": 5.0,
            "headHeightMinPct": 3,
            "neckLineBreakConfirm": 0.5,
        },
    ),
    "inverse_head_and_shoulders": PatternSpec(
        "inverse_head_and_shoulders",
        True,
        {
            "lookbackBars": 80,
            "shoulderTolerancePct": 5.0,
            "headDepthMinPct": 3,
            "neckLineBreakConfirm": 0.5,
        },
    ),
}


def names() -> list[str]:
    return sorted(_SPECS)


def spec(name: str) -> PatternSpec:
    got = _SPECS.get(name)
    if got is None:
        raise ValidationError(f"모르는 차트 패턴이다: {name!r} (가능: {', '.join(names())})")
    return got


def lookback(name: str, args: dict[str, Any] | None = None) -> int:
    """이 패턴이 값을 내려면 필요한 최소 봉 수.

    자바는 `bars.size() < lookbackBars || cur < lookbackBars` 로 막는다.
    즉 현재 봉 인덱스가 `lookbackBars` 이상이어야 하므로 **`lookbackBars + 1`** 개다.
    """
    merged = {**spec(name).params, **(args or {})}
    return int(merged[spec(name).lookback_key]) + 1


# ----------------------------------------------------------------------
# 자바 PatternUtil
# ----------------------------------------------------------------------
def _highest_high(highs: list[float], start: int, end: int) -> float:
    """구간 `[start, end]` 의 최고가. **양끝 포함** (자바와 같다)."""
    lo, hi = max(0, start), min(len(highs) - 1, end)
    return max(highs[lo : hi + 1]) if lo <= hi else float("-inf")


def _lowest_low(lows: list[float], start: int, end: int) -> float:
    lo, hi = max(0, start), min(len(lows) - 1, end)
    return min(lows[lo : hi + 1]) if lo <= hi else float("inf")


def _is_pivot_high(highs: list[float], i: int, window: int) -> bool:
    """좌우 `window` 안에서 `i` 가 최고인가. **동점이면 참**이다(자바가 `>` 로 비교)."""
    value = highs[i]
    for j in range(max(0, i - window), min(len(highs) - 1, i + window) + 1):
        if j != i and highs[j] > value:
            return False
    return True


def _is_pivot_low(lows: list[float], i: int, window: int) -> bool:
    value = lows[i]
    for j in range(max(0, i - window), min(len(lows) - 1, i + window) + 1):
        if j != i and lows[j] < value:
            return False
    return True


def _pivots(values: list[float], start: int, end: int, *, high: bool) -> list[int]:
    """`[start+w, end-w]` 구간의 피벗 인덱스. 자바 루프와 같은 범위다."""
    w = _PIVOT_WINDOW
    check = _is_pivot_high if high else _is_pivot_low
    return [
        i for i in range(start + w, end - w + 1) if 0 <= i < len(values) and check(values, i, w)
    ]


def _pct_diff(a: float, b: float) -> float:
    """`|a-b| / a * 100`. 자바와 같이 **첫 값을 분모**로 쓴다."""
    return abs(a - b) / a * 100.0


class ChartPatterns:
    """차트 패턴 계열을 만든다. `IndicatorSet` 과 같은 자리의 어댑터다."""

    def names(self) -> list[str]:
        return names()

    def lookback(self, name: str, args: dict[str, Any] | None = None) -> int:
        return lookback(name, args)

    def series(
        self,
        name: str,
        highs: list[float],
        lows: list[float],
        closes: list[float],
        args: dict[str, Any] | None = None,
    ) -> list[float]:
        """봉마다 판정한 계열. 성립하면 `±100`, 아니면 `0`.

        각 봉을 **그 시점까지만 보고** 판정한다 — 자바가 `visibleBars()` 로
        미래를 막는 것과 같다.
        """
        got = spec(name)
        merged = {**got.params, **(args or {})}
        fire = 100.0 if got.bullish else -100.0
        evaluate = _EVALUATORS[name]
        out: list[float] = []
        for cur in range(len(closes)):
            hit = evaluate(highs, lows, closes, cur, merged)
            out.append(fire if hit else 0.0)
        return out


# ----------------------------------------------------------------------
# 패턴별 판정 — 자바 `evaluate()` 를 한 함수씩 옮긴 것
# ----------------------------------------------------------------------
def _window(cur: int, count: int, lookback_bars: int) -> tuple[int, int] | None:
    """자바의 시작 가드 + `from`/`to`. 못 미치면 `None`."""
    if count < lookback_bars or cur < lookback_bars:
        return None
    return max(0, cur - lookback_bars), cur - 1


def _double_top(h: list[float], low: list[float], c: list[float], cur: int, p: _Params) -> bool:
    span = _window(cur, len(c), int(p["lookbackBars"]))
    if span is None:
        return False
    piv = _pivots(h, *span, high=True)
    if len(piv) < 2:
        return False
    t1, t2 = piv[-2], piv[-1]
    if t2 - t1 < int(p["minBarsBetween"]) or h[t1] <= 0:
        return False
    if _pct_diff(h[t1], h[t2]) > p["topTolerancePct"]:
        return False
    neckline = _lowest_low(low, t1, t2)
    return bool(c[cur] <= neckline * (1.0 - p["neckLineBreakConfirm"] / 100.0))


def _double_bottom(h: list[float], low: list[float], c: list[float], cur: int, p: _Params) -> bool:
    span = _window(cur, len(c), int(p["lookbackBars"]))
    if span is None:
        return False
    piv = _pivots(low, *span, high=False)
    if len(piv) < 2:
        return False
    b1, b2 = piv[-2], piv[-1]
    if b2 - b1 < int(p["minBarsBetween"]) or low[b1] <= 0:
        return False
    if _pct_diff(low[b1], low[b2]) > p["bottomTolerancePct"]:
        return False
    neckline = _highest_high(h, b1, b2)
    return bool(c[cur] >= neckline * (1.0 + p["neckLineBreakConfirm"] / 100.0))


def _triple_top(h: list[float], low: list[float], c: list[float], cur: int, p: _Params) -> bool:
    span = _window(cur, len(c), int(p["lookbackBars"]))
    if span is None:
        return False
    piv = _pivots(h, *span, high=True)
    if len(piv) < 3:
        return False
    t1, t2, t3 = piv[-3], piv[-2], piv[-1]
    gap = int(p["minBarsBetween"])
    if t2 - t1 < gap or t3 - t2 < gap or h[t1] <= 0:
        return False
    tol = p["topTolerancePct"]
    if _pct_diff(h[t1], h[t2]) > tol or _pct_diff(h[t1], h[t3]) > tol:
        return False
    neckline = _lowest_low(low, t1, t3)
    return bool(c[cur] <= neckline * (1.0 - p["neckLineBreakConfirm"] / 100.0))


def _triple_bottom(h: list[float], low: list[float], c: list[float], cur: int, p: _Params) -> bool:
    span = _window(cur, len(c), int(p["lookbackBars"]))
    if span is None:
        return False
    piv = _pivots(low, *span, high=False)
    if len(piv) < 3:
        return False
    b1, b2, b3 = piv[-3], piv[-2], piv[-1]
    gap = int(p["minBarsBetween"])
    if b2 - b1 < gap or b3 - b2 < gap or low[b1] <= 0:
        return False
    tol = p["bottomTolerancePct"]
    if _pct_diff(low[b1], low[b2]) > tol or _pct_diff(low[b1], low[b3]) > tol:
        return False
    neckline = _highest_high(h, b1, b3)
    return bool(c[cur] >= neckline * (1.0 + p["neckLineBreakConfirm"] / 100.0))


def _head_and_shoulders(
    h: list[float], low: list[float], c: list[float], cur: int, p: _Params
) -> bool:
    span = _window(cur, len(c), int(p["lookbackBars"]))
    if span is None:
        return False
    piv = _pivots(h, *span, high=True)
    if len(piv) < 3:
        return False
    ls, head, rs = piv[-3], piv[-2], piv[-1]
    if not (ls < head < rs) or h[ls] <= 0 or h[rs] <= 0:
        return False
    if _pct_diff(h[ls], h[rs]) > p["shoulderTolerancePct"]:
        return False
    shoulder_avg = (h[ls] + h[rs]) / 2.0
    if shoulder_avg <= 0:
        return False
    if (h[head] - shoulder_avg) / shoulder_avg * 100.0 < p["headHeightMinPct"]:
        return False
    neckline = _lowest_low(low, ls, rs)
    return bool(c[cur] <= neckline * (1.0 - p["neckLineBreakConfirm"] / 100.0))


def _inverse_head_and_shoulders(
    h: list[float], low: list[float], c: list[float], cur: int, p: _Params
) -> bool:
    span = _window(cur, len(c), int(p["lookbackBars"]))
    if span is None:
        return False
    piv = _pivots(low, *span, high=False)
    if len(piv) < 3:
        return False
    ls, head, rs = piv[-3], piv[-2], piv[-1]
    if not (ls < head < rs) or low[ls] <= 0 or low[rs] <= 0:
        return False
    if _pct_diff(low[ls], low[rs]) > p["shoulderTolerancePct"]:
        return False
    shoulder_avg = (low[ls] + low[rs]) / 2.0
    if shoulder_avg <= 0:
        return False
    if (shoulder_avg - low[head]) / shoulder_avg * 100.0 < p["headDepthMinPct"]:
        return False
    neckline = _highest_high(h, ls, rs)
    return bool(c[cur] >= neckline * (1.0 + p["neckLineBreakConfirm"] / 100.0))


_EVALUATORS = {
    "double_top": _double_top,
    "double_bottom": _double_bottom,
    "triple_top": _triple_top,
    "triple_bottom": _triple_bottom,
    "head_and_shoulders": _head_and_shoulders,
    "inverse_head_and_shoulders": _inverse_head_and_shoulders,
}
