"""차트 패턴 — 자바 `backtest.rule.pattern` 이식 검증.

## 무엇을 검증하나

**자바와 같은 판정을 하는가.** 전략은 자바에서 고르고 집행은 파이썬이 하므로,
판정이 갈리면 자바에서 본 것과 다른 것을 실행하게 된다 — 이 워크플로가 막으려던
바로 그 상황이다.

교과서적 정확도는 검증 대상이 아니다. 자바가 스스로 "정통 패턴 인식이 아니라
단순 휴리스틱"이라고 적어 두었고, 우리는 **그 휴리스틱을 따라간다.**

## 봉을 손으로 만든다

패턴이 성립하는 시계열을 직접 구성하고, 성립해야 할 봉을 짚는다. 무작위 데이터로
"몇 번 잡혔다"를 세면 무엇을 주장하는지 알 수 없다.
"""

import pytest

from qus.adapters.indicators.chart_patterns import (
    ChartPatterns,
    _is_pivot_high,
    _is_pivot_low,
    lookback,
    names,
)
from qus.core.errors import ValidationError


def series(highs: list[float], lows: list[float], closes: list[float]) -> tuple[list, list, list]:
    assert len(highs) == len(lows) == len(closes)
    return highs, lows, closes


def flat(n: int, value: float = 100.0) -> list[float]:
    return [value] * n


# ======================================================================
# 목록·워밍업
# ======================================================================
def test_패턴_목록():
    assert "double_top" in names()
    assert "inverse_head_and_shoulders" in names()


def test_모르는_이름은_거부한다():
    with pytest.raises(ValidationError):
        lookback("nope")


def test_워밍업은_lookback보다_하나_많다():
    """자바가 `cur < lookbackBars` 로 막는다 — 인덱스가 그 값 이상이어야 한다."""
    assert lookback("double_top") == 61  # 기본 lookbackBars=60
    assert lookback("double_top", {"lookbackBars": 30}) == 31


def test_기본값은_자바와_같다():
    """★ 값을 바꾸면 자바에서 고른 전략이 여기서 다르게 판정된다."""
    from qus.adapters.indicators.chart_patterns import spec

    assert spec("double_top").params == {
        "lookbackBars": 60,
        "topTolerancePct": 2.0,
        "minBarsBetween": 10,
        "neckLineBreakConfirm": 0.5,
    }
    assert spec("triple_top").params["lookbackBars"] == 90
    assert spec("head_and_shoulders").params["shoulderTolerancePct"] == 5.0


# ======================================================================
# 피벗 — 모든 패턴의 토대
# ======================================================================
def test_피벗_고점은_좌우_창에서_최고여야_한다():
    highs = [1, 2, 5, 2, 1]
    assert _is_pivot_high(highs, 2, 2) is True
    assert _is_pivot_high(highs, 1, 2) is False


def test_동점이면_피벗으로_본다():
    """★ 자바가 `>` 로 비교한다 — 같은 값은 탈락시키지 않는다."""
    highs = [1, 5, 5, 5, 1]
    assert _is_pivot_high(highs, 2, 2) is True


def test_피벗_저점():
    lows = [5, 4, 1, 4, 5]
    assert _is_pivot_low(lows, 2, 2) is True
    assert _is_pivot_low(lows, 1, 2) is False


# ======================================================================
# 더블탑 — 두 고점이 비슷하고 넥라인을 깨면 약세
# ======================================================================
def double_top_bars() -> tuple[list, list, list]:
    """고점 두 개(110, 109.5)와 그 사이 골(넥라인 100), 마지막에 하향 이탈."""
    highs = (
        flat(3, 100) + [110] + flat(4, 100) + [109.5] + flat(3, 100) + [99]
    )  # 인덱스 3, 8 이 피벗 고점
    lows = flat(3, 98) + [105] + flat(4, 95) + [105] + flat(3, 98) + [90]
    closes = flat(3, 99) + [109] + flat(4, 99) + [109] + flat(3, 99) + [94]
    return series(highs, lows, closes)


def test_더블탑이_넥라인_이탈에서_잡힌다():
    highs, lows, closes = double_top_bars()
    args = {"lookbackBars": 12, "minBarsBetween": 3}
    out = ChartPatterns().series("double_top", highs, lows, closes, args)

    # 넥라인 = 두 고점 사이 최저가 95, 확인선 = 95 * 0.995 = 94.525. 마지막 종가 94.
    assert out[-1] == -100.0, out
    assert all(v == 0.0 for v in out[:-1]), "이탈 전에 잡히면 안 된다"


def test_고점이_너무_다르면_더블탑이_아니다():
    highs, lows, closes = double_top_bars()
    highs[8] = 130  # 두 번째 고점을 크게 올린다 (허용 오차 2% 밖)
    out = ChartPatterns().series(
        "double_top", highs, lows, closes, {"lookbackBars": 12, "minBarsBetween": 3}
    )
    assert all(v == 0.0 for v in out)


def test_고점_간격이_좁으면_더블탑이_아니다():
    highs, lows, closes = double_top_bars()
    out = ChartPatterns().series(
        "double_top", highs, lows, closes, {"lookbackBars": 12, "minBarsBetween": 20}
    )
    assert all(v == 0.0 for v in out)


def test_넥라인을_안_깨면_잡히지_않는다():
    highs, lows, closes = double_top_bars()
    closes[-1] = 99  # 확인선 94.525 위
    out = ChartPatterns().series(
        "double_top", highs, lows, closes, {"lookbackBars": 12, "minBarsBetween": 3}
    )
    assert all(v == 0.0 for v in out)


# ======================================================================
# 더블바텀 — 방향만 뒤집힌다
# ======================================================================
def test_더블바텀은_강세로_잡힌다():
    lows = flat(3, 100) + [90] + flat(4, 100) + [90.5] + flat(3, 100) + [101]
    highs = flat(3, 102) + [95] + flat(4, 105) + [95] + flat(3, 102) + [112]
    closes = flat(3, 101) + [91] + flat(4, 101) + [91] + flat(3, 101) + [111]
    out = ChartPatterns().series(
        "double_bottom", highs, lows, closes, {"lookbackBars": 12, "minBarsBetween": 3}
    )

    # 넥라인 = 두 저점 사이 최고가 105, 확인선 = 105 * 1.005 = 105.525. 마지막 종가 111.
    assert out[-1] == 100.0, out


# ======================================================================
# 트리플탑 — 세 고점
# ======================================================================
def test_트리플탑은_고점이_셋이어야_한다():
    highs = (
        flat(2, 100) + [110] + flat(3, 100) + [109.5] + flat(3, 100) + [110] + flat(2, 100) + [99]
    )
    lows = flat(2, 98) + [105] + flat(3, 95) + [105] + flat(3, 95) + [105] + flat(2, 98) + [90]
    closes = flat(2, 99) + [109] + flat(3, 99) + [109] + flat(3, 99) + [109] + flat(2, 99) + [94]
    args = {"lookbackBars": 13, "minBarsBetween": 3}  # 14봉이므로 마지막 봉만 판정된다

    assert ChartPatterns().series("triple_top", highs, lows, closes, args)[-1] == -100.0
    # 고점이 둘뿐이면 트리플탑이 아니다
    two = ChartPatterns().series("triple_top", *double_top_bars(), args)
    assert all(v == 0.0 for v in two)


# ======================================================================
# 헤드앤숄더 — 머리가 어깨보다 충분히 높아야
# ======================================================================
def head_shoulders_bars() -> tuple[list, list, list]:
    highs = flat(2, 100) + [110] + flat(3, 100) + [125] + flat(3, 100) + [110] + flat(2, 100) + [99]
    lows = flat(2, 98) + [105] + flat(3, 95) + [120] + flat(3, 95) + [105] + flat(2, 98) + [90]
    closes = flat(2, 99) + [109] + flat(3, 99) + [124] + flat(3, 99) + [109] + flat(2, 99) + [94]
    return series(highs, lows, closes)


def test_헤드앤숄더가_잡힌다():
    args = {"lookbackBars": 13}
    out = ChartPatterns().series("head_and_shoulders", *head_shoulders_bars(), args)
    assert out[-1] == -100.0, out


def test_머리가_낮으면_헤드앤숄더가_아니다():
    highs, lows, closes = head_shoulders_bars()
    highs[6] = 111  # 어깨(110) 대비 3% 미만
    out = ChartPatterns().series("head_and_shoulders", highs, lows, closes, {"lookbackBars": 13})
    assert all(v == 0.0 for v in out)


def test_역헤드앤숄더는_강세다():
    lows = flat(2, 100) + [90] + flat(3, 100) + [75] + flat(3, 100) + [90] + flat(2, 100) + [101]
    highs = flat(2, 102) + [95] + flat(3, 105) + [80] + flat(3, 105) + [95] + flat(2, 102) + [112]
    closes = flat(2, 101) + [91] + flat(3, 101) + [76] + flat(3, 101) + [91] + flat(2, 101) + [111]
    out = ChartPatterns().series(
        "inverse_head_and_shoulders", highs, lows, closes, {"lookbackBars": 13}
    )
    assert out[-1] == 100.0, out


# ======================================================================
# 미래를 보지 않는다
# ======================================================================
def test_현재_봉은_피벗_후보가_아니다():
    """★ 자바가 `to = cur - 1` 로 막는다. 현재 봉은 **돌파 확인**에만 쓴다 —
    아직 확정되지 않은 고점으로 패턴을 만들면 리페인팅이다."""
    highs, lows, closes = double_top_bars()
    full = ChartPatterns().series(
        "double_top", highs, lows, closes, {"lookbackBars": 12, "minBarsBetween": 3}
    )
    # 앞부분만 잘라 넣어도 그 구간의 판정은 같아야 한다 (미래를 안 봤다는 뜻)
    cut = 9
    partial = ChartPatterns().series(
        "double_top",
        highs[:cut],
        lows[:cut],
        closes[:cut],
        {"lookbackBars": 12, "minBarsBetween": 3},
    )
    assert partial == full[:cut]


# ======================================================================
# 20종이 전부 있는지 · 기본값이 자바와 같은지
# ======================================================================
def test_스무_종이_전부_있다():
    """자바 `backtest.rule.pattern` 에 구현된 20종을 빠짐없이 옮겼는가."""
    from qus.adapters.indicators.chart_patterns import spec

    expected = {
        "double_top",
        "double_bottom",
        "triple_top",
        "triple_bottom",
        "head_and_shoulders",
        "inverse_head_and_shoulders",
        "bull_flag",
        "bear_flag",
        "bull_pennant",
        "bear_pennant",
        "ascending_triangle",
        "descending_triangle",
        "symmetrical_triangle_up",
        "falling_wedge",
        "rising_wedge",
        "cup_and_handle",
        "rounding_bottom",
        "rounding_top",
        "broadening_top",
        "diamond_top",
    }
    assert set(names()) == expected
    # 판정 함수가 실제로 연결돼 있어야 한다 — 이름만 있고 못 부르면 의미가 없다
    for name in expected:
        assert spec(name).name == name
        ChartPatterns().series(name, [1.0] * 5, [1.0] * 5, [1.0] * 5)


@pytest.mark.parametrize(
    ("name", "key", "value"),
    [
        ("bull_flag", "poleMinGainPct", 10),
        ("bull_flag", "flagMaxRetracePct", 38),
        ("bear_flag", "flagMaxBouncePct", 38),
        ("bull_pennant", "convergenceRatio", 0.5),
        ("ascending_triangle", "flatTolerancePct", 0.5),
        ("symmetrical_triangle_up", "minTouches", 4),
        ("cup_and_handle", "cupDepthMinPct", 12),
        ("cup_and_handle", "cupMaxBars", 130),
        ("rounding_bottom", "curveSmoothBars", 20),
        ("broadening_top", "expansionRatio", 1.5),
        ("diamond_top", "expansionBars", 20),
    ],
)
def test_기본값이_자바_RuleFactory_와_같다(name: str, key: str, value: float):
    """★ 하나라도 다르면 자바에서 고른 전략이 여기서 다르게 판정된다."""
    from qus.adapters.indicators.chart_patterns import spec

    assert spec(name).params[key] == value


def test_워밍업이_패턴마다_다르다():
    """시작 가드가 `lookbackBars` 가 아닌 패턴들이 있다 (자바 `evaluate` 첫 줄)."""
    assert lookback("bull_flag") == 29  # poleMaxBars(10) + flagMaxBars(15) + 4
    assert lookback("bull_pennant") == 36  # pennantMaxBars(20) + 16
    assert lookback("cup_and_handle") == 43  # cupMinBars(20) + handleMaxBars(20) + 3
    assert lookback("diamond_top") == 54  # lookbackBars(50) + 4


# ======================================================================
# 깃발 — 깃대 상승 뒤 얕은 되돌림, 깃발 고가 돌파
# ======================================================================
def flag_bars(rising: bool) -> tuple[list, list, list]:
    """깃대(0~13) + 깃발(14~28) + 돌파(29). **30봉이어야 판정이 돈다** —
    `cur >= poleMaxBars(10) + flagMaxBars(15) + 3` 이 자바의 시작 가드다."""
    step = 3 if rising else -3
    base = 100 if rising else 140
    pole = [base + i * step for i in range(14)]
    flat = pole[-1] - (4 if rising else -4)
    closes = pole + [flat] * 15 + [pole[-1] + (14 if rising else -14)]
    return [v + 1 for v in closes], [v - 1 for v in closes], closes


def test_불플래그가_깃발_고가_돌파에서_잡힌다():
    highs, lows, closes = flag_bars(rising=True)
    out = ChartPatterns().series("bull_flag", highs, lows, closes)
    assert out[-1] == 100.0, out[-3:]
    assert all(v == 0.0 for v in out[:-1]), "돌파 전에 잡히면 안 된다"


def test_깃대_상승이_모자라면_불플래그가_아니다():
    highs, lows, closes = flag_bars(rising=True)
    # 깃대를 거의 평평하게 만든다 (상승률 10% 미만)
    flat = [100.0] * 14
    closes = flat + closes[14:]
    out = ChartPatterns().series(
        "bull_flag", [v + 1 for v in closes], [v - 1 for v in closes], closes
    )
    assert all(v == 0.0 for v in out)


def test_베어플래그는_약세다():
    highs, lows, closes = flag_bars(rising=False)
    out = ChartPatterns().series("bear_flag", highs, lows, closes)
    assert out[-1] == -100.0, out[-3:]


# ======================================================================
# 라운딩 — 중간이 바닥이고 SMA 가 상승 전환
# ======================================================================
def test_라운딩바텀은_U자에서_잡힌다():
    """중간에 최저, 이후 회복해 구간 고점을 돌파."""
    n = 61
    # U 자: 100 -> 60 -> 100, 마지막 봉에서 크게 돌파
    half = n // 2
    closes = [100 - 40 * (1 - abs(i - half) / half) for i in range(n - 1)] + [200.0]
    highs = [v + 1 for v in closes]
    lows = [v - 1 for v in closes]
    out = ChartPatterns().series(
        "rounding_bottom", highs, lows, closes, {"lookbackBars": 60, "curveSmoothBars": 10}
    )
    assert out[-1] == 100.0, out[-3:]


# ======================================================================
# 브로드닝 — 수렴이 아니라 확장
# ======================================================================
def test_브로드닝탑은_변동폭이_커질_때다():
    """★ 폭이 **단조롭게** 커지기만 하면 피벗이 하나도 안 생긴다.
    자바가 피벗 개수로 터치수를 근사하므로, 지그재그가 있어야 잡힌다."""
    n = 42
    highs, lows, closes = [], [], []
    for i in range(n):
        amp = i * 1.2
        # 4봉 주기로 고점·저점을 튀게 해 피벗을 만든다
        highs.append(100 + amp if i % 4 == 1 else 100.0)
        lows.append(100 - amp if i % 4 == 3 else 100.0)
        closes.append(100.0)
    closes[-1] = 1.0  # 마지막 봉에서 지지선 하향 이탈

    out = ChartPatterns().series("broadening_top", highs, lows, closes, {"lookbackBars": 40})
    assert out[-1] == -100.0, out[-3:]


# ======================================================================
# 미래를 안 본다 — 전 패턴 공통
# ======================================================================
@pytest.mark.parametrize("name", sorted(["bull_flag", "rounding_bottom", "diamond_top"]))
def test_앞부분만_넣어도_판정이_같다(name: str):
    """★ 리페인팅 금지. 자바가 `visibleBars()` 로 막는 것과 같아야 한다."""
    n = 80
    closes = [100 + (i % 7) * 3 - (i % 5) * 2 for i in range(n)]
    highs = [v + 2 for v in closes]
    lows = [v - 2 for v in closes]

    full = ChartPatterns().series(name, highs, lows, closes)
    cut = 55
    partial = ChartPatterns().series(name, highs[:cut], lows[:cut], closes[:cut])
    assert partial == full[:cut]
