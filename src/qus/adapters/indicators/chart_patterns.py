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

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from math import isnan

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
    "cup_and_handle": PatternSpec(
        "cup_and_handle",
        True,
        {
            "cupMinBars": 20,
            "cupMaxBars": 130,
            "cupDepthMinPct": 12,
            "cupDepthMaxPct": 33,
            "handleMaxBars": 20,
            "handleMaxDepthPct": 12,
        },
        lookback_key="",
    ),
    "rounding_bottom": PatternSpec(
        "rounding_bottom",
        True,
        {
            "lookbackBars": 60,
            "curveSmoothBars": 20,
            "maxDeviationPct": 3,
            "breakoutConfirmPct": 0.5,
        },
    ),
    "rounding_top": PatternSpec(
        "rounding_top",
        False,
        {
            "lookbackBars": 60,
            "curveSmoothBars": 20,
            "maxDeviationPct": 3,
            "breakdownConfirmPct": 0.5,
        },
    ),
    "broadening_top": PatternSpec(
        "broadening_top",
        False,
        {
            "lookbackBars": 40,
            "minTouches": 5,
            "expansionRatio": 1.5,
            "breakdownConfirmPct": 0.5,
        },
    ),
    "diamond_top": PatternSpec(
        "diamond_top",
        False,
        {
            "lookbackBars": 50,
            "expansionBars": 20,
            "contractionBars": 20,
            "breakdownConfirmPct": 0.5,
        },
        lookback_key="",
    ),
    "ascending_triangle": PatternSpec(
        "ascending_triangle",
        True,
        {
            "lookbackBars": 30,
            "minTouches": 3,
            "flatTolerancePct": 0.5,
            "breakoutConfirmPct": 0.2,
        },
    ),
    "descending_triangle": PatternSpec(
        "descending_triangle",
        False,
        {
            "lookbackBars": 30,
            "minTouches": 3,
            "flatTolerancePct": 0.5,
            "breakdownConfirmPct": 0.2,
        },
    ),
    "symmetrical_triangle_up": PatternSpec(
        "symmetrical_triangle_up",
        True,
        {
            "lookbackBars": 30,
            "minTouches": 4,
            "convergenceRatio": 0.5,
            "breakoutConfirmPct": 0.3,
        },
    ),
    "falling_wedge": PatternSpec(
        "falling_wedge",
        True,
        {
            "lookbackBars": 30,
            "minTouches": 4,
            "convergenceRatio": 0.5,
            "breakoutConfirmPct": 0.3,
        },
    ),
    "rising_wedge": PatternSpec(
        "rising_wedge",
        False,
        {
            "lookbackBars": 30,
            "minTouches": 4,
            "convergenceRatio": 0.5,
            "breakdownConfirmPct": 0.3,
        },
    ),
    "bull_flag": PatternSpec(
        "bull_flag",
        True,
        {
            "poleMinGainPct": 10,
            "poleMaxBars": 10,
            "flagMaxBars": 15,
            "flagMaxRetracePct": 38,
        },
        lookback_key="",  # 아래 `lookback` 이 따로 계산한다
    ),
    "bear_flag": PatternSpec(
        "bear_flag",
        False,
        {
            "poleMinDropPct": 10,
            "poleMaxBars": 10,
            "flagMaxBars": 15,
            "flagMaxBouncePct": 38,
        },
        lookback_key="",
    ),
    "bull_pennant": PatternSpec(
        "bull_pennant",
        True,
        {
            "poleMinGainPct": 10,
            "pennantMinBars": 5,
            "pennantMaxBars": 20,
            "convergenceRatio": 0.5,
        },
        lookback_key="",
    ),
    "bear_pennant": PatternSpec(
        "bear_pennant",
        False,
        {
            "poleMinDropPct": 10,
            "pennantMinBars": 5,
            "pennantMaxBars": 20,
            "convergenceRatio": 0.5,
        },
        lookback_key="",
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


def lookback(name: str, args: Mapping[str, float] | None = None) -> int:
    """이 패턴이 값을 내려면 필요한 최소 봉 수.

    자바는 `bars.size() < lookbackBars || cur < lookbackBars` 로 막는다.
    즉 현재 봉 인덱스가 `lookbackBars` 이상이어야 하므로 **`lookbackBars + 1`** 개다.
    """
    got = spec(name)
    merged = {**got.params, **(args or {})}
    if got.lookback_key:
        return int(merged[got.lookback_key]) + 1
    # 시작 가드가 `lookbackBars` 가 아닌 패턴들. 자바 `evaluate` 의 첫 줄과 같다.
    if name in ("bull_flag", "bear_flag"):
        # `cur < poleMaxBars + flagMaxBars + 3`
        return int(merged["poleMaxBars"]) + int(merged["flagMaxBars"]) + 4
    if name in ("bull_pennant", "bear_pennant"):
        # `cur < pennantMaxBars + 15`
        return int(merged["pennantMaxBars"]) + 16
    if name == "cup_and_handle":
        # `cur < cupMinBars + handleMaxBars + 2`
        return int(merged["cupMinBars"]) + int(merged["handleMaxBars"]) + 3
    if name == "diamond_top":
        # `cur < lookbackBars + 3`
        return int(merged["lookbackBars"]) + 4
    raise ValidationError(f"워밍업을 계산할 수 없다: {name!r}")  # pragma: no cover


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
    """`ChartPatternSet` 구현. `IndicatorSet` 과 같은 자리의 어댑터다.

    입력은 `Decimal`, 출력은 `float` 다 — `IndicatorSet` 과 같은 규약이라
    core 가 `float()` 캐스팅을 하지 않아도 된다 (D-007).
    """

    def names(self) -> list[str]:
        return names()

    def params(self, name: str) -> dict[str, float]:
        """기본 파라미터의 **사본**. 호출부가 고쳐도 원본이 변하지 않게."""
        return dict(spec(name).params)

    def lookback(self, name: str, args: Mapping[str, float] | None = None) -> int:
        return lookback(name, args)

    def series(
        self,
        name: str,
        high: Sequence[Decimal] | Sequence[float],
        low: Sequence[Decimal] | Sequence[float],
        close: Sequence[Decimal] | Sequence[float],
        args: Mapping[str, float] | None = None,
    ) -> list[float]:
        """봉마다 판정한 계열. 성립하면 `±100`, 아니면 `0`.

        각 봉을 **그 시점까지만 보고** 판정한다 — 자바가 `visibleBars()` 로
        미래를 막는 것과 같다.
        """
        got = spec(name)
        merged = {**got.params, **(args or {})}
        fire = 100.0 if got.bullish else -100.0
        evaluate = _EVALUATORS[name]
        # 여기서 한 번만 float 으로 내린다. 패턴 판정은 비율·평균이라 float 이 맞고
        # (D-007: 돈은 Decimal, 판단은 float), 봉마다 캐스팅하면 느리다.
        highs = [float(v) for v in high]
        lows = [float(v) for v in low]
        closes = [float(v) for v in close]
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


def _flag_spans(cur: int, p: _Params) -> tuple[int, int, int, int] | None:
    """깃대·깃발 구간. 자바가 **현재 봉 직전**까지를 깃발로 본다 (`flagEnd = cur - 1`)."""
    pole_max, flag_max = int(p["poleMaxBars"]), int(p["flagMaxBars"])
    if cur < pole_max + flag_max + 3:
        return None
    flag_end = cur - 1
    flag_start = max(0, flag_end - flag_max)
    pole_end = flag_start
    pole_start = max(0, pole_end - pole_max)
    if pole_end - pole_start < 3 or flag_end - flag_start < 3:
        return None
    return pole_start, pole_end, flag_start, flag_end


def _bull_flag(h: list[float], low: list[float], c: list[float], cur: int, p: _Params) -> bool:
    spans = _flag_spans(cur, p)
    if spans is None:
        return False
    pole_start, pole_end, flag_start, flag_end = spans
    pole_low = _lowest_low(low, pole_start, pole_end)
    pole_high = _highest_high(h, pole_start, pole_end)
    if pole_low <= 0:
        return False
    if (pole_high - pole_low) / pole_low * 100.0 < p["poleMinGainPct"]:
        return False
    flag_low = _lowest_low(low, flag_start, flag_end)
    if (pole_high - flag_low) / pole_high * 100.0 > p["flagMaxRetracePct"]:
        return False
    # 돌파는 **초과**다 (자바가 `>`). 깃발 고가와 같으면 아직 아니다.
    return bool(c[cur] > _highest_high(h, flag_start, flag_end))


def _bear_flag(h: list[float], low: list[float], c: list[float], cur: int, p: _Params) -> bool:
    spans = _flag_spans(cur, p)
    if spans is None:
        return False
    pole_start, pole_end, flag_start, flag_end = spans
    pole_high = _highest_high(h, pole_start, pole_end)
    pole_low = _lowest_low(low, pole_start, pole_end)
    if pole_high <= 0:
        return False
    if (pole_high - pole_low) / pole_high * 100.0 < p["poleMinDropPct"]:
        return False
    flag_high = _highest_high(h, flag_start, flag_end)
    # ★ 반등률의 분모는 **깃대 저가**다 (하락률의 분모인 고가가 아니다). 자바 그대로.
    if (flag_high - pole_low) / pole_low * 100.0 > p["flagMaxBouncePct"]:
        return False
    return bool(c[cur] < _lowest_low(low, flag_start, flag_end))


def _pennant_spans(cur: int, p: _Params) -> tuple[int, int] | None:
    max_bars = int(p["pennantMaxBars"])
    if cur < max_bars + 15:
        return None
    end = cur - 1
    start = max(0, end - max_bars)
    if end - start + 1 < int(p["pennantMinBars"]):
        return None
    return start, end


def _converged(h: list[float], low: list[float], start: int, end: int, ratio: float) -> bool:
    """전반 대비 후반의 변동폭이 줄었는가. 중간 봉은 **양쪽에 모두** 들어간다(자바)."""
    mid = (start + end) // 2
    w1 = _highest_high(h, start, mid) - _lowest_low(low, start, mid)
    w2 = _highest_high(h, mid, end) - _lowest_low(low, mid, end)
    if w1 <= 0:
        return False
    return w2 / w1 <= ratio


def _bull_pennant(h: list[float], low: list[float], c: list[float], cur: int, p: _Params) -> bool:
    spans = _pennant_spans(cur, p)
    if spans is None:
        return False
    start, end = spans
    # 깃대는 페넌트 직전 **10봉 고정**이다 (파라미터가 아니다 — 자바 그대로).
    pole_start = max(0, start - 10)
    pole_low = _lowest_low(low, pole_start, start)
    pole_high = _highest_high(h, pole_start, start)
    if pole_low <= 0:
        return False
    if (pole_high - pole_low) / pole_low * 100.0 < p["poleMinGainPct"]:
        return False
    if not _converged(h, low, start, end, p["convergenceRatio"]):
        return False
    piv = _pivots(h, start, end, high=True)
    upper = max((h[i] for i in piv), default=_highest_high(h, start, end))
    return bool(c[cur] > upper)


def _bear_pennant(h: list[float], low: list[float], c: list[float], cur: int, p: _Params) -> bool:
    spans = _pennant_spans(cur, p)
    if spans is None:
        return False
    start, end = spans
    pole_start = max(0, start - 10)
    pole_high = _highest_high(h, pole_start, start)
    pole_low = _lowest_low(low, pole_start, start)
    if pole_high <= 0:
        return False
    if (pole_high - pole_low) / pole_high * 100.0 < p["poleMinDropPct"]:
        return False
    if not _converged(h, low, start, end, p["convergenceRatio"]):
        return False
    piv = _pivots(low, start, end, high=False)
    lower = min((low[i] for i in piv), default=_lowest_low(low, start, end))
    return bool(c[cur] < lower)


def _flat_line(
    values: list[float], pivots: list[int], tolerance: float
) -> tuple[int, float, float] | None:
    """피벗들이 "거의 수평"인가. `(닿은 횟수, 최댓값, 최솟값)`.

    기준선은 **마지막 피벗**이다(자바 `ref`). 중앙값이 아니라 마지막이라는 점이
    중요하다 — 바꾸면 판정이 갈린다.
    """
    if not pivots:
        return None
    ref = values[pivots[-1]]
    if ref == 0:
        return None
    touch = 0
    hi, lo = float("-inf"), float("inf")
    for i in pivots:
        v = values[i]
        hi, lo = max(hi, v), min(lo, v)
        if abs(v - ref) / ref * 100.0 <= tolerance:
            touch += 1
    if (hi - lo) / ref * 100.0 > tolerance * 2.0:
        return None
    return touch, hi, lo


def _ascending_triangle(
    h: list[float], low: list[float], c: list[float], cur: int, p: _Params
) -> bool:
    span = _window(cur, len(c), int(p["lookbackBars"]))
    if span is None or span[1] - span[0] < 10:
        return False
    piv_h = _pivots(h, *span, high=True)
    piv_l = _pivots(low, *span, high=False)
    touches = int(p["minTouches"])
    if len(piv_h) < touches or len(piv_l) < max(2, touches - 1):
        return False
    flat = _flat_line(h, piv_h, p["flatTolerancePct"])
    if flat is None or flat[0] < touches:
        return False
    # 저점이 한 번이라도 올라섰는가 (자바: `cnt < 1` 이면 탈락)
    if not any(low[piv_l[i]] > low[piv_l[i - 1]] for i in range(1, len(piv_l))):
        return False
    resistance = flat[1]  # 저항선은 피벗 고점들의 **최댓값**이다
    return bool(c[cur] >= resistance * (1.0 + p["breakoutConfirmPct"] / 100.0))


def _descending_triangle(
    h: list[float], low: list[float], c: list[float], cur: int, p: _Params
) -> bool:
    span = _window(cur, len(c), int(p["lookbackBars"]))
    if span is None:
        return False
    piv_l = _pivots(low, *span, high=False)
    piv_h = _pivots(h, *span, high=True)
    touches = int(p["minTouches"])
    if len(piv_l) < touches or len(piv_h) < max(2, touches - 1):
        return False
    flat = _flat_line(low, piv_l, p["flatTolerancePct"])
    if flat is None or flat[0] < touches:
        return False
    if not any(h[piv_h[i]] < h[piv_h[i - 1]] for i in range(1, len(piv_h))):
        return False
    support = flat[2]  # 지지선은 피벗 저점들의 **최솟값**
    return bool(c[cur] <= support * (1.0 - p["breakdownConfirmPct"] / 100.0))


def _pivot_count(h: list[float], low: list[float], start: int, end: int) -> tuple[int, int]:
    return len(_pivots(h, start, end, high=True)), len(_pivots(low, start, end, high=False))


def _symmetrical_triangle_up(
    h: list[float], low: list[float], c: list[float], cur: int, p: _Params
) -> bool:
    span = _window(cur, len(c), int(p["lookbackBars"]))
    if span is None:
        return False
    if not _converged(h, low, *span, p["convergenceRatio"]):
        return False
    n_high, n_low = _pivot_count(h, low, *span)
    need = max(2, int(p["minTouches"]) - 1)
    if n_high < need or n_low < need:
        return False
    upper = _highest_high(h, *span)
    return bool(c[cur] >= upper * (1.0 + p["breakoutConfirmPct"] / 100.0))


def _wedge(
    h: list[float], low: list[float], c: list[float], cur: int, p: _Params, *, falling: bool
) -> bool:
    """쐐기. 방향만 다르고 나머지는 같다 (자바의 두 클래스가 그렇다)."""
    span = _window(cur, len(c), int(p["lookbackBars"]))
    if span is None:
        return False
    start, end = span
    mid = (start + end) // 2
    hi1, hi2 = _highest_high(h, start, mid), _highest_high(h, mid, end)
    lo1, lo2 = _lowest_low(low, start, mid), _lowest_low(low, mid, end)
    trend_ok = (hi2 < hi1 and lo2 < lo1) if falling else (hi2 > hi1 and lo2 > lo1)
    if not trend_ok:
        return False
    w1, w2 = hi1 - lo1, hi2 - lo2
    if w1 <= 0 or w2 / w1 > p["convergenceRatio"]:
        return False
    # ★ 쐐기의 터치수는 고·저 피벗을 **합쳐서** 센다 (삼각수렴은 각각 센다).
    n_high, n_low = _pivot_count(h, low, start, end)
    if n_high + n_low < int(p["minTouches"]):
        return False
    if falling:
        upper = _highest_high(h, start, end)
        return bool(c[cur] >= upper * (1.0 + p["breakoutConfirmPct"] / 100.0))
    support = _lowest_low(low, start, end)
    return bool(c[cur] <= support * (1.0 - p["breakdownConfirmPct"] / 100.0))


def _falling_wedge(h: list[float], low: list[float], c: list[float], cur: int, p: _Params) -> bool:
    return _wedge(h, low, c, cur, p, falling=True)


def _rising_wedge(h: list[float], low: list[float], c: list[float], cur: int, p: _Params) -> bool:
    return _wedge(h, low, c, cur, p, falling=False)


def _sma_close(closes: list[float], end_idx: int, period: int) -> float:
    """`[end_idx-period+1, end_idx]` 종가 평균. 봉이 모자라면 `NaN` (자바와 같다)."""
    if end_idx + 1 < period or end_idx < 0:
        return float("nan")
    return sum(closes[end_idx - period + 1 : end_idx + 1]) / period


def _cup_and_handle(h: list[float], low: list[float], c: list[float], cur: int, p: _Params) -> bool:
    """컵 길이를 **5봉씩 늘려가며** 훑는다 (자바의 `cupBars += 5` 루프)."""
    cup_min, cup_max = int(p["cupMinBars"]), int(p["cupMaxBars"])
    handle_max = int(p["handleMaxBars"])
    if cur < cup_min + handle_max + 2:
        return False
    for cup_bars in range(cup_min, cup_max + 1, 5):
        handle_end = cur - 1
        handle_start = handle_end - handle_max
        cup_end = handle_start
        cup_start = cup_end - cup_bars
        if cup_start < 0 or handle_start < 0:
            continue
        left_rim, right_rim = h[cup_start], h[cup_end]
        if left_rim <= 0:
            continue
        # 림 허용 오차 3% 는 **하드코딩**이다 (파라미터가 아니다 — 자바 그대로).
        if abs(left_rim - right_rim) / left_rim > 0.03:
            continue
        depth_pct = (left_rim - _lowest_low(low, cup_start, cup_end)) / left_rim * 100.0
        if depth_pct < p["cupDepthMinPct"] or depth_pct > p["cupDepthMaxPct"]:
            continue
        if right_rim <= 0:
            continue
        handle_low = _lowest_low(low, handle_start, handle_end)
        if (right_rim - handle_low) / right_rim * 100.0 > p["handleMaxDepthPct"]:
            continue
        if c[cur] > right_rim:
            return True
    return False


def _rounding(
    h: list[float], low: list[float], c: list[float], cur: int, p: _Params, *, bottom: bool
) -> bool:
    """라운딩 바텀/탑. 중간 극값이 전체 극값에 가깝고(U/A 자 근사) SMA 가 전환했는가."""
    span = _window(cur, len(c), int(p["lookbackBars"]))
    if span is None:
        return False
    start, end = span
    band = int(p["lookbackBars"]) // 6
    mid = (start + end) // 2
    mid_lo, mid_hi = max(start, mid - band), min(end, mid + band)

    if bottom:
        whole, middle = _lowest_low(low, start, end), _lowest_low(low, mid_lo, mid_hi)
    else:
        whole, middle = _highest_high(h, start, end), _highest_high(h, mid_lo, mid_hi)
    if whole <= 0:
        return False
    # 자바: `max(0.1, maxDeviationPct)` — 0 을 넣어도 완전 일치를 요구하지 않는다.
    if abs(middle - whole) / whole * 100.0 > max(0.1, p["maxDeviationPct"]):
        return False

    smooth = int(p["curveSmoothBars"])
    sma_now = _sma_close(c, end, smooth)
    sma_past = _sma_close(c, max(start, end - smooth), smooth)
    if isnan(sma_now) or isnan(sma_past):
        return False
    if bottom:
        if sma_now <= sma_past:
            return False
        upper = _highest_high(h, start, end)
        return bool(c[cur] >= upper * (1.0 + p["breakoutConfirmPct"] / 100.0))
    if sma_now >= sma_past:
        return False
    support = _lowest_low(low, start, end)
    return bool(c[cur] <= support * (1.0 - p["breakdownConfirmPct"] / 100.0))


def _rounding_bottom(
    h: list[float], low: list[float], c: list[float], cur: int, p: _Params
) -> bool:
    return _rounding(h, low, c, cur, p, bottom=True)


def _rounding_top(h: list[float], low: list[float], c: list[float], cur: int, p: _Params) -> bool:
    return _rounding(h, low, c, cur, p, bottom=False)


def _broadening_top(h: list[float], low: list[float], c: list[float], cur: int, p: _Params) -> bool:
    """수렴이 아니라 **확장**이다. 후반 폭 / 전반 폭 이 `expansionRatio` 이상."""
    span = _window(cur, len(c), int(p["lookbackBars"]))
    if span is None:
        return False
    start, end = span
    mid = (start + end) // 2
    hi1, lo1 = _highest_high(h, start, mid), _lowest_low(low, start, mid)
    hi2, lo2 = _highest_high(h, mid, end), _lowest_low(low, mid, end)
    w1, w2 = hi1 - lo1, hi2 - lo2
    if w1 <= 0 or w2 / w1 < p["expansionRatio"] or hi2 <= hi1:
        return False
    n_high, n_low = _pivot_count(h, low, start, end)
    if n_high + n_low < int(p["minTouches"]):
        return False
    support = _lowest_low(low, start, end)
    return bool(c[cur] <= support * (1.0 - p["breakdownConfirmPct"] / 100.0))


def _diamond_top(h: list[float], low: list[float], c: list[float], cur: int, p: _Params) -> bool:
    """확장 뒤 수축. 자바는 폭 비교만 하고 확장 자체는 따로 보지 않는다."""
    lookback_bars = int(p["lookbackBars"])
    if cur < lookback_bars + 3:
        return False
    start, end = max(0, cur - lookback_bars), cur - 1
    split = max(start + 3, min(end - 3, start + int(p["expansionBars"])))
    contraction_start = max(split, end - int(p["contractionBars"]))
    w_exp = _highest_high(h, start, split) - _lowest_low(low, start, split)
    lo_con = _lowest_low(low, contraction_start, end)
    w_con = _highest_high(h, contraction_start, end) - lo_con
    if w_exp <= 0 or not w_con < w_exp:
        return False
    return bool(c[cur] <= lo_con * (1.0 - p["breakdownConfirmPct"] / 100.0))


_EVALUATORS = {
    "double_top": _double_top,
    "double_bottom": _double_bottom,
    "triple_top": _triple_top,
    "triple_bottom": _triple_bottom,
    "head_and_shoulders": _head_and_shoulders,
    "inverse_head_and_shoulders": _inverse_head_and_shoulders,
    "bull_flag": _bull_flag,
    "bear_flag": _bear_flag,
    "bull_pennant": _bull_pennant,
    "bear_pennant": _bear_pennant,
    "ascending_triangle": _ascending_triangle,
    "descending_triangle": _descending_triangle,
    "symmetrical_triangle_up": _symmetrical_triangle_up,
    "falling_wedge": _falling_wedge,
    "rising_wedge": _rising_wedge,
    "cup_and_handle": _cup_and_handle,
    "rounding_bottom": _rounding_bottom,
    "rounding_top": _rounding_top,
    "broadening_top": _broadening_top,
    "diamond_top": _diamond_top,
}
