"""`TalibFunctionSet` (TA-Lib 비패턴 함수 99개) 테스트 — 옵션 B ①.

`CandlestickSet`(D-015)과 같은 성격의 **선택 포트**다. numpy 짝이 없으므로
여기서 검증하는 것은 "두 구현이 일치하는가"가 아니라 **포트 계약**이다:
길이 보존, 출력 개수, 워밍업 NaN, 모르는 이름·인자 거부, 조용한 절삭 금지.

값이 맞는지는 마지막 테스트 하나가 본다 — `NumpyIndicators` 와 겹치는 함수
(`RSI`)로 제네릭 호출 경로가 엉뚱한 계열을 돌려주지 않는지 확인한다. 제네릭
경로는 이름·인자·출력을 전부 문자열로 다루므로, 배선이 틀려도 "그럴듯한 숫자"가
나온다. 그걸 잡을 수 있는 유일한 지점이 이미 검증된 13개와의 대조다.

TA-Lib 미설치 환경에서는 모듈 전체가 skip 된다.
"""

import math
from decimal import Decimal

import pytest

pytest.importorskip("talib", reason="TA-Lib is an optional extra (uv sync --extra talib)")

from qus.adapters.indicators.numpy_set import NumpyIndicators  # noqa: E402
from qus.adapters.indicators.talib_functions import TalibFunctions  # noqa: E402
from qus.core.errors import ValidationError  # noqa: E402
from qus.core.ports import TalibFunctionSet  # noqa: E402

D = Decimal


@pytest.fixture(scope="module")
def ta():
    return TalibFunctions()


def _ohlcv(length: int = 200):
    """결정적인 가짜 OHLCV. 추세 + 진동이라 방향성 지표도 값이 나온다."""
    open_, high, low, close, volume = [], [], [], [], []
    for i in range(length):
        c = 100.0 + 10.0 * math.sin(i / 7.0) + i * 0.05
        open_.append(D(f"{c - 0.3:.4f}"))
        high.append(D(f"{c + 1.5:.4f}"))
        low.append(D(f"{c - 1.5:.4f}"))
        close.append(D(f"{c:.4f}"))
        volume.append(D(f"{1000.0 + 50.0 * math.cos(i / 5.0):.4f}"))
    return open_, high, low, close, volume


def _call(ta, name, bars=None, **args):
    o, h, low, c, v = bars or _ohlcv()
    return ta.call(name, open_=o, high=h, low=low, close=c, volume=v, args=args)


def _same(left, right) -> bool:
    """계열 목록이 같은지 — **NaN 을 같은 값으로 본다.**

    이 헬퍼 없이 `==` 로 비교하면 안 된다. 출력의 워밍업 구간이 NaN 이고
    `NaN != NaN` 이므로, "인자를 바꾸면 값이 바뀐다" 같은 부등호 단정이 **비교
    대상과 무관하게 항상 통과한다**(실제로 처음 작성했을 때 그렇게 통과했다).
    """
    if len(left) != len(right):
        return False
    for a_series, b_series in zip(left, right, strict=True):
        if len(a_series) != len(b_series):
            return False
        for a, b in zip(a_series, b_series, strict=True):
            if math.isnan(a) and math.isnan(b):
                continue
            if a != b:
                return False
    return True


# ----------------------------------------------------------------------
# 포트 계약
# ----------------------------------------------------------------------
def test_구현이_포트를_만족한다(ta):
    assert isinstance(ta, TalibFunctionSet)


def test_함수가_99개_나온다(ta):
    """161 - 패턴 61 - MAVP 1 = 99."""
    names = ta.names()
    assert len(names) == 99
    assert names == sorted(names)
    assert all(n == n.upper() for n in names)


def test_캔들패턴은_노출되지_않는다(ta):
    """두 곳에서 같은 함수가 나오면 어느 쪽을 쓸지 알 수 없다 — CandlestickSet 담당이다."""
    assert not [n for n in ta.names() if n.startswith("CDL")]


def test_MAVP_는_제외된다(ta):
    """OHLCV 에 없는 `periods` 계열을 요구한다 — 제네릭 호출로는 부를 수 없다."""
    assert "MAVP" not in ta.names()


def test_대표_함수들이_들어_있다(ta):
    names = set(ta.names())
    for expected in ("CCI", "OBV", "MFI", "WILLR", "SAR", "HT_TRENDLINE", "MAX", "SUM", "SQRT"):
        assert expected in names


# ----------------------------------------------------------------------
# 메타데이터
# ----------------------------------------------------------------------
def test_메타데이터가_입력_파라미터_출력을_알려준다(ta):
    info = ta.info("CCI")
    assert info["name"] == "CCI"
    assert info["group"] == "Momentum Indicators"
    assert info["inputs"] == ["high", "low", "close"]
    assert info["parameters"] == {"timeperiod": 14}
    assert info["outputs"] == ["real"]


def test_입력_계열이_평탄화된다(ta):
    """`OBV` 는 price=close + prices=[volume] 로 쪼개져 있다. 호출부는 계열 이름만 알면 된다."""
    assert ta.info("OBV")["inputs"] == ["close", "volume"]
    assert ta.info("ADD")["inputs"] == ["high", "low"]


def test_파라미터가_없는_함수는_빈_dict(ta):
    assert ta.info("OBV")["parameters"] == {}


def test_다중_출력_함수의_출력명(ta):
    assert ta.info("MACD")["outputs"] == ["macd", "macdsignal", "macdhist"]
    assert ta.info("STOCH")["outputs"] == ["slowk", "slowd"]


def test_matype_파라미터에_이름표가_붙는다(ta):
    """저장은 정수, 화면은 드롭다운. 사용자가 1=EMA 를 외우게 하지 않는다."""
    enums = ta.info("BBANDS")["param_enums"]
    assert "matype" in enums
    assert enums["matype"][0] == {"value": 0, "short": "SMA", "label": "Simple Moving Average"}
    assert [e["short"] for e in enums["matype"]] == [
        "SMA",
        "EMA",
        "WMA",
        "DEMA",
        "TEMA",
        "TRIMA",
        "KAMA",
        "MAMA",
        "T3",
    ]


def test_matype_이_여러_개인_함수도_각각_붙는다(ta):
    enums = ta.info("MACDEXT")["param_enums"]
    assert set(enums) == {"fastmatype", "slowmatype", "signalmatype"}


def test_matype_이_없는_함수는_빈_dict(ta):
    assert ta.info("CCI")["param_enums"] == {}


def test_메타데이터는_복사본이다(ta):
    """호출부가 고쳐도 다음 호출이 오염되면 안 된다 — 모듈 수준 캐시를 쓰기 때문이다."""
    ta.info("CCI")["parameters"]["timeperiod"] = 999
    assert ta.info("CCI")["parameters"] == {"timeperiod": 14}


def test_모르는_이름의_메타데이터는_거부된다(ta):
    with pytest.raises(ValidationError, match="unknown TA-Lib function"):
        ta.info("NOSUCHFUNC")


# ----------------------------------------------------------------------
# lookback — 워밍업의 근거
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("name", "args", "expected"),
    [
        ("RSI", {"timeperiod": 14}, 14),
        ("ADX", {"timeperiod": 14}, 27),  # 2*period - 1
        ("MACD", {"fastperiod": 12, "slowperiod": 26, "signalperiod": 9}, 33),
        ("CCI", {"timeperiod": 14}, 13),
        ("OBV", {}, 0),
    ],
)
def test_lookback_이_손으로_유도한_값과_일치한다(ta, name, args, expected):
    """★ 이 테스트가 '워밍업을 손으로 적지 않는다'의 근거다.

    기존 `IndicatorSet` 워밍업은 지표별로 유도해 적어 뒀다. TA-Lib 의 `lookback` 이
    그 값과 같다는 것을 고정해 두면, 나머지 94개도 같은 규칙으로 믿을 수 있다.
    """
    assert ta.lookback(name, args) == expected


def test_lookback_은_인자를_따라간다(ta):
    assert ta.lookback("RSI", {"timeperiod": 30}) == 30
    assert ta.lookback("RSI", {}) == 14  # 기본값


def test_lookback_직후부터_값이_나온다(ta):
    """워밍업 규약이 실제 출력과 맞는지 — lookback 개는 NaN, 그 다음은 숫자."""
    series = _call(ta, "RSI", timeperiod=14)[0]
    assert all(math.isnan(v) for v in series[:14])
    assert not math.isnan(series[14])


# ----------------------------------------------------------------------
# 호출 규약
# ----------------------------------------------------------------------
def test_출력_길이가_입력과_같다(ta):
    bars = _ohlcv(120)
    assert len(_call(ta, "CCI", bars)[0]) == 120


def test_단일_출력도_리스트_하나로_감싼다(ta):
    """호출부가 함수마다 반환 형태를 분기하지 않게 하려는 규약이다."""
    out = _call(ta, "CCI")
    assert len(out) == 1
    assert isinstance(out[0], list)


def test_다중_출력은_출력명_개수만큼_나온다(ta):
    out = _call(ta, "MACD")
    assert len(out) == len(ta.info("MACD")["outputs"]) == 3
    assert all(len(series) == 200 for series in out)


def test_워밍업은_NaN_이다(ta):
    """★ CandlestickSet 은 0 을 쓰지만 이쪽은 IndicatorSet 과 같은 NaN 규약이다."""
    series = _call(ta, "CCI", timeperiod=14)[0]
    assert math.isnan(series[0])
    assert all(isinstance(v, float) for v in series)


def test_출력은_전부_float_이다(ta):
    """`MAXINDEX` 는 TA-Lib 이 int32 로 준다. 포트 규약은 float 다."""
    series = _call(ta, "MAXINDEX", timeperiod=10)[0]
    assert all(isinstance(v, float) for v in series)


def test_인자를_바꾸면_값이_바뀐다(ta):
    """인자가 조용히 무시되면 화면의 입력칸이 장식이 된다."""
    assert not _same(_call(ta, "RSI", timeperiod=14), _call(ta, "RSI", timeperiod=28))


def test_matype_을_바꾸면_값이_바뀐다(ta):
    """matype 이 무시되면 BBANDS 의 중심선이 SMA 로 고정된다."""
    sma = _call(ta, "BBANDS", timeperiod=20, matype=0)
    ema = _call(ta, "BBANDS", timeperiod=20, matype=1)
    assert not _same(sma, ema)


def test_volume_을_쓰는_함수는_volume_을_본다(ta):
    """`OBV` 가 volume 을 무시하면 계열이 같아진다 — 배선 오류를 잡는다."""
    o, h, low, c, v = _ohlcv(100)
    doubled = [x * 2 for x in v]
    base = ta.call("OBV", open_=o, high=h, low=low, close=c, volume=v, args={})
    other = ta.call("OBV", open_=o, high=h, low=low, close=c, volume=doubled, args={})
    assert not _same(base, other)


def test_이름은_대소문자를_가리지_않는다(ta):
    assert _same(_call(ta, "cci"), _call(ta, "CCI"))


def test_모든_함수가_예외없이_돈다(ta):
    """99개 전부 기본 인자로 호출한다. 출력 개수·길이가 메타데이터와 맞아야 한다."""
    bars = _ohlcv(200)
    for name in ta.names():
        out = _call(ta, name, bars)
        assert len(out) == len(ta.info(name)["outputs"]), name
        assert all(len(series) == 200 for series in out), name


# ----------------------------------------------------------------------
# 거부해야 하는 것들
# ----------------------------------------------------------------------
def test_모르는_이름은_거부된다(ta):
    """조용히 NaN 을 돌려주면 '전략이 틀렸나 이름이 틀렸나'를 구분할 수 없다."""
    with pytest.raises(ValidationError, match="unknown TA-Lib function"):
        _call(ta, "NOSUCHFUNC")


def test_캔들패턴_이름도_거부된다(ta):
    """목록에 없으면 부를 수 없다. CandlestickSet 으로 가라는 신호가 되어야 한다."""
    with pytest.raises(ValidationError, match="unknown TA-Lib function"):
        _call(ta, "CDLDOJI")


def test_모르는_인자_이름은_거부된다(ta):
    """오타(`timeperiod` → `timeperid`)를 조용히 무시하면 기본값으로 돈다."""
    with pytest.raises(ValidationError, match="unknown parameter"):
        _call(ta, "RSI", timeperid=14)


def test_정수_파라미터에_소수를_주면_거부된다(ta):
    """int(14.7) == 14 로 조용히 절삭하면 사용자가 넣은 값과 도는 값이 달라진다."""
    with pytest.raises(ValidationError, match="must be an integer"):
        _call(ta, "RSI", timeperiod=14.7)


def test_정수_파라미터에_정수값_float_은_허용된다(ta):
    """JSON 왕복(14 → 14.0)에서 오는 값을 거부하면 화면이 못 쓴다."""
    assert _same(_call(ta, "RSI", timeperiod=14.0), _call(ta, "RSI", timeperiod=14))


def test_범위를_벗어난_파라미터는_도메인_예외로_변환된다(ta):
    """TA-Lib 의 raw 예외가 core 까지 새어 올라가면 안 된다 (CLAUDE.md §6)."""
    with pytest.raises(ValidationError):
        _call(ta, "RSI", timeperiod=1)


def test_길이가_다르면_거부된다(ta):
    o, h, low, c, v = _ohlcv(50)
    with pytest.raises(ValidationError, match="length mismatch"):
        ta.call("CCI", open_=o, high=h[:-1], low=low, close=c, volume=v, args={})


def test_빈_입력은_출력_개수만큼_빈_리스트(ta):
    assert ta.call("CCI", open_=[], high=[], low=[], close=[], volume=[], args={}) == [[]]
    assert ta.call("MACD", open_=[], high=[], low=[], close=[], volume=[], args={}) == [[], [], []]


# ----------------------------------------------------------------------
# 값 검증 — 이미 검증된 13개와 대조
# ----------------------------------------------------------------------
def test_RSI_가_NumpyIndicators_와_1e_9_이내로_같다(ta):
    """★ 제네릭 경로가 엉뚱한 계열을 돌려주지 않는지 확인하는 유일한 지점.

    `IndicatorSet` 의 13개는 numpy·talib 이 1e-9 로 일치한다(D-010). 그 검증된
    값과 대조하면, 이름·인자·출력을 문자열로 다루는 제네릭 경로가 "그럴듯하지만
    다른 계열"을 돌려주는 경우를 잡을 수 있다. **`IndicatorSet` 은 건드리지 않는다.**
    """
    _, _, _, close, _ = _ohlcv(200)
    generic = _call(ta, "RSI", timeperiod=14)[0]
    reference = NumpyIndicators().rsi(close, 14)

    assert len(generic) == len(reference)
    for a, b in zip(generic, reference, strict=True):
        if math.isnan(b):
            assert math.isnan(a)
        else:
            assert abs(a - b) < 1e-9
