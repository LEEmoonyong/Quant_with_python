"""직전 N봉의 최고/최저 — 돌파 전략을 표현하기 위한 피연산자.

## 왜 필요한가 (실측 2026-08-02)

전략을 자바에서 고르고 파이썬이 집행하기로 했는데, 자바의 `BreakoutEntryRule`
("직전 N봉 고가를 종가가 돌파")을 파이썬 규칙 빌더로 **표현할 수 없었다.**

`talib:MAX` 는 현재 봉을 **포함**해 계산한다. 그래서 `close > MAX(close, 20)` 은
결코 참이 되지 않는다 — 현재 종가가 자기 자신을 포함한 최댓값보다 클 수 없다.
"이전 N봉"을 가리키는 방법이 없었던 것이다.

## 자바와 같은 정의를 쓴다

```java
Indicators.highest(bars, i - lookbackPeriod, i)   // toExclusive = i
```

**현재 봉을 제외한** 직전 N봉의 `high` 최댓값이다. `lowest` 는 `low` 의 최솟값.
정의가 어긋나면 자바에서 고른 전략과 파이썬이 실행하는 전략이 달라진다 — 이
워크플로가 막으려던 바로 그 상황이다.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from qus.adapters.indicators.numpy_set import NumpyIndicators
from qus.core.errors import StrategyError
from qus.core.models import Bar, Timeframe
from qus.core.strategy.context import StrategyContext
from qus.core.strategy.rules import (
    Operand,
    evaluate,
    operand_warmup,
    parse_condition,
    parse_operand,
)

D = Decimal
NOW = datetime(2026, 8, 2, tzinfo=UTC)


def bars(highs: list[str], lows: list[str] | None = None) -> list[Bar]:
    lows = lows or [str(Decimal(h) - 1) for h in highs]
    return [
        Bar(
            symbol="AAPL",
            ts=NOW + timedelta(minutes=15 * i),
            tf=Timeframe.M15,
            open=D(lo),
            high=D(hi),
            low=D(lo),
            close=D(hi),
            volume=D(1000),
        )
        for i, (hi, lo) in enumerate(zip(highs, lows, strict=True))
    ]


def ctx(history: list[Bar]) -> StrategyContext:
    return StrategyContext(
        now=NOW,
        history=history,
        positions={},
        equity_usd=D(100000),
        cash_usd=D(100000),
        indicators=NumpyIndicators(),
        params={},
    )


def cond(op: str, period: int = 3, name: str = "highest") -> object:
    return parse_condition(
        {
            "left": {"kind": "price", "name": "close"},
            "op": op,
            "right": {"kind": "window", "name": name, "args": {"period": period}},
        }
    )


# ======================================================================
# 정의 — 현재 봉을 제외한다
# ======================================================================
def test_현재_봉을_제외한_직전_N봉의_최고가다():
    """★ 이것이 핵심이다. 포함하면 돌파가 영원히 참이 안 된다."""
    # 직전 3봉 고가 = 10, 12, 11 -> 최고 12. 현재 봉 고가 20 은 세지 않는다.
    history = bars(["10", "12", "11", "20"])
    assert evaluate(cond(">"), ctx(history)) is True  # 종가 20 > 12


def test_직전_N봉을_못_넘으면_거짓이다():
    history = bars(["10", "12", "11", "11.5"])
    assert evaluate(cond(">"), ctx(history)) is False  # 종가 11.5 < 12


def test_최저는_저가의_최솟값이다():
    history = bars(["10", "12", "11", "20"], lows=["5", "3", "7", "9"])
    # 직전 3봉 저가 = 5, 3, 7 -> 최저 3. 종가 20 > 3
    assert evaluate(cond(">", name="lowest"), ctx(history)) is True


def test_기간이_히스토리보다_길면_있는_만큼만_본다():
    """워밍업이 이것을 막지만, 계산 자체가 터지면 안 된다."""
    history = bars(["10", "12", "11", "20"])
    assert evaluate(cond(">", period=100), ctx(history)) in (True, False)


# ======================================================================
# 돌파 — 교차 연산자와 함께
# ======================================================================
def test_돌파_순간에만_참인_교차():
    """`cross_above` 로 쓰면 돌파한 그 봉에서만 신호가 난다."""
    history = bars(["10", "12", "11", "20", "21"])
    # 마지막 봉: 직전 3봉 고가 12,11,20 -> 20. 종가 21 > 20 이지만
    # 직전 봉에서도 이미 20 > 12 였으므로 교차는 아니다.
    assert evaluate(cond("cross_above"), ctx(history)) is False


def test_교차는_돌파한_봉에서_참이다():
    history = bars(["10", "12", "11", "20"])
    assert evaluate(cond("cross_above"), ctx(history)) is True


# ======================================================================
# 파싱 · 검증
# ======================================================================
def test_기간은_2_이상이어야_한다():
    """1이면 '직전 한 봉'이라 돌파의 뜻이 없다 (자바도 2 이상을 요구한다)."""
    with pytest.raises(StrategyError):
        cond(">", period=1)


def test_모르는_이름은_거부한다():
    with pytest.raises(StrategyError):
        cond(">", name="nope")


def test_기간이_없으면_거부한다():
    with pytest.raises(StrategyError):
        parse_condition(
            {
                "left": {"kind": "price", "name": "close"},
                "op": ">",
                "right": {"kind": "window", "name": "highest", "args": {}},
            }
        )


def test_워밍업은_기간보다_하나_많다():
    """직전 N봉을 보려면 현재 봉까지 N+1 개가 필요하다."""
    assert operand_warmup(Operand(kind="window", name="highest", args={"period": 20})) == 21


def test_설명에_기간이_보인다():
    """리포트의 '왜 샀나'에 그대로 실린다."""
    text = Operand(kind="window", name="highest", args={"period": 20}).describe()
    assert "highest" in text and "20" in text


# ----------------------------------------------------------------------
# ★ 평균 거래량 — 자바 `VolumeFilter` 를 표현하기 위한 것
# ----------------------------------------------------------------------
# 자바:
#     for (j = i - lookbackPeriod; j < i; j++) sum += bars.get(j).volume();
#     return bars.get(i).volume() >= (sum / lookbackPeriod) * minRatio;
#
# 즉 **현재 봉을 뺀** 직전 N봉 평균이고, 분모가 `lookbackPeriod` 로 고정이다.
# 파이썬에는 평균 거래량을 만들 연산자가 아예 없어서 이 필터를 옮겨 적을 수
# 없었다 — `talib:SMA` 는 입력이 `close` 고정이고 `highest/lowest` 는 고·저만 본다.


def vol_bars(volumes: list[str]) -> list[Bar]:
    """거래량만 다른 봉들. 가격은 전부 같게 둔다."""
    return [
        Bar(
            symbol="AAPL",
            ts=NOW + timedelta(minutes=15 * i),
            tf=Timeframe.M15,
            open=D("100"),
            high=D("101"),
            low=D("99"),
            close=D("100"),
            volume=D(v),
        )
        for i, v in enumerate(volumes)
    ]


def vol_cond(op: str, period: int, mult: float | None = None) -> object:
    args: dict = {"period": period}
    if mult is not None:
        args["mult"] = mult
    return parse_condition(
        {
            "left": {"kind": "price", "name": "volume"},
            "op": op,
            "right": {"kind": "window", "name": "avg_volume", "args": args},
        }
    )


def test_평균거래량은_현재_봉을_뺀다():
    """★ 현재 봉을 넣으면 자기 자신이 분모에 섞여 판정이 무뎌진다."""
    # 직전 3봉이 100,100,100 → 평균 100. 현재 봉 400 은 평균에 안 들어간다.
    history = vol_bars(["100", "100", "100", "400"])

    assert evaluate(vol_cond(">", 3), ctx(history)) is True


def test_구간이_모자라면_판정하지_않는다():
    """★ 자바가 `sum / lookbackPeriod` 로 **고정 분모**를 쓴다.

    앞부분에서 짧은 구간을 같은 분모로 나누면 평균이 실제보다 작게 나와
    "거래량이 터졌다"가 거짓으로 참이 된다. 그래서 `None` 이다.
    """
    history = vol_bars(["100", "100", "400"])  # 직전 2봉뿐인데 period=5

    assert evaluate(vol_cond(">", 5), ctx(history)) is False


def test_배수를_주면_문턱이_올라간다():
    """자바의 `minRatio`. 없으면 배수 1 이다."""
    # 직전 3봉 평균 100. 현재 150.
    history = vol_bars(["100", "100", "100", "150"])

    assert evaluate(vol_cond(">=", 3), ctx(history)) is True  # 1.0배 = 100
    assert evaluate(vol_cond(">=", 3, 1.5), ctx(history)) is True  # 1.5배 = 150
    assert evaluate(vol_cond(">=", 3, 2.0), ctx(history)) is False  # 2.0배 = 200


def test_배수는_고가_저가에도_붙는다():
    """자바 `BreakoutEntryRule` 의 `breakoutConfirmPct` 를 이걸로 적는다."""
    history = bars(["100", "100", "100", "101"])
    tight = parse_condition(
        {
            "left": {"kind": "price", "name": "close"},
            "op": ">",
            "right": {"kind": "window", "name": "highest", "args": {"period": 3}},
        }
    )
    strict = parse_condition(
        {
            "left": {"kind": "price", "name": "close"},
            "op": ">",
            "right": {"kind": "window", "name": "highest", "args": {"period": 3, "mult": 1.05}},
        }
    )

    assert evaluate(tight, ctx(history)) is True
    assert evaluate(strict, ctx(history)) is False, "5% 확인폭을 붙이면 이 돌파는 부족하다"


def test_평균거래량은_기간_1도_받는다():
    """자바 `VolumeFilter` 가 `lookbackPeriod >= 1` 이다. 저쪽 전략을 못 적으면 안 된다."""
    operand = parse_operand({"kind": "window", "name": "avg_volume", "args": {"period": 1}})

    assert operand.args["period"] == 1


def test_고가_저가는_여전히_2_이상이다():
    """직전 한 봉의 최고가는 돌파의 뜻이 없다 (자바도 2 이상)."""
    with pytest.raises(StrategyError, match="2 이상"):
        parse_operand({"kind": "window", "name": "highest", "args": {"period": 1}})


@pytest.mark.parametrize("mult", [0, -1])
def test_배수는_0보다_커야_한다(mult):
    with pytest.raises(StrategyError, match="0보다 커야"):
        parse_operand({"kind": "window", "name": "avg_volume", "args": {"period": 5, "mult": mult}})


def test_오타난_인자를_거부한다():
    """조용히 무시하면 사용자가 바꿨다고 믿는 값이 반영되지 않는다."""
    with pytest.raises(StrategyError, match="모르는 인자"):
        parse_operand({"kind": "window", "name": "avg_volume", "args": {"period": 5, "ratio": 1.5}})


def test_평균거래량_워밍업은_기간_더하기_1():
    operand = parse_operand({"kind": "window", "name": "avg_volume", "args": {"period": 20}})

    assert operand_warmup(operand) == 21
