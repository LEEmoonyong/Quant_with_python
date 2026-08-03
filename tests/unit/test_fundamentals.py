"""재무 지표 PER · EPS — FMP 어댑터와 `kind="fundamental"` 피연산자.

## 왜 필요했나

자바에 `PER`/`EPS` 조건이 있는데 파이썬에는 **재무 데이터가 아예 없어서**
그 조건으로 고른 전략을 여기서 적을 수 없었다 (`docs/JAVA_RULE_PARITY.md`).

## ★ 자바와 일부러 다르게 한 곳 — TTM

자바 `FundamentalDataService.toTtm` 은 **연간·분기 EPS 를 한 목록에 섞은 뒤**
연속 4개를 더한다. 실측(AAPL, 2026-08-03):

    2024-09-28  TTM=23.93  ← 연간 EPS 4개의 합
    2026-06-27  TTM= 8.73  ← 분기 4개 (이것만 맞다)

주가 230 이면 PER 이 9.6 과 26.3 으로 갈린다. "PER 15 이하"가 거짓으로 참이 되는
구간이 생긴다. **여기서는 분기만으로 계산한다** — 아래 테스트가 그것을 못박는다.

## 네트워크를 타지 않는다

`httpx.MockTransport` 로 응답을 만들어 넣는다. 테스트가 외부 API 에 의존하면
그쪽 장애나 유량 제한으로 빨개지고, 무료 플랜은 특히 그렇다.
"""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from qus.adapters.indicators.fmp_fundamentals import EpsPoint, FmpFundamentals, _as_of, _to_ttm
from qus.adapters.indicators.numpy_set import NumpyIndicators
from qus.core.errors import StrategyError, ValidationError
from qus.core.models import Bar, Timeframe
from qus.core.strategy.context import StrategyContext
from qus.core.strategy.rules import evaluate, operand_warmup, parse_condition, parse_operand

D = Decimal

#: 실측한 AAPL 분기 EPS (FMP `/stable/income-statement?period=quarter&limit=5`).
AAPL_QUARTERS = [
    {"date": "2026-06-27", "epsDiluted": 2.03},
    {"date": "2026-03-28", "epsDiluted": 2.01},
    {"date": "2025-12-27", "epsDiluted": 2.84},
    {"date": "2025-09-27", "epsDiluted": 1.85},
    {"date": "2025-06-28", "epsDiluted": 1.57},
]


def client_for(payload: object, status: int = 200) -> httpx.Client:
    """고정 응답을 주는 클라이언트. **네트워크를 타지 않는다.**"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=json.dumps(payload).encode())

    return httpx.Client(transport=httpx.MockTransport(handler))


def adapter(payload: object = None, status: int = 200) -> FmpFundamentals:
    return FmpFundamentals(
        "test-key", client=client_for(AAPL_QUARTERS if payload is None else payload, status)
    )


def bars(days: list[str], closes: list[str]) -> list[Bar]:
    out = []
    for day, close in zip(days, closes, strict=True):
        price = D(close)
        out.append(
            Bar(
                symbol="AAPL",
                ts=datetime.fromisoformat(day).replace(tzinfo=UTC),
                tf=Timeframe.D1,
                open=price,
                high=price,
                low=price,
                close=price,
                volume=D(1000),
            )
        )
    return out


def ctx(history: list[Bar], *, fundamentals: object = None) -> StrategyContext:
    return StrategyContext(
        now=history[-1].ts,
        history=history,
        positions={},
        equity_usd=D(100000),
        cash_usd=D(100000),
        indicators=NumpyIndicators(),
        params={},
        fundamentals=fundamentals,  # type: ignore[arg-type]
    )


# ======================================================================
# TTM — ★ 자바 결함을 재현하지 않는다
# ======================================================================
def test_TTM_은_최근_4분기의_합이다():
    points = _to_ttm(
        [
            EpsPoint(date(2025, 6, 28), 1.57),
            EpsPoint(date(2025, 9, 27), 1.85),
            EpsPoint(date(2025, 12, 27), 2.84),
            EpsPoint(date(2026, 3, 28), 2.01),
            EpsPoint(date(2026, 6, 27), 2.03),
        ]
    )

    assert [p.as_of for p in points] == [date(2026, 3, 28), date(2026, 6, 27)]
    assert points[0].eps == pytest.approx(1.57 + 1.85 + 2.84 + 2.01)
    assert points[1].eps == pytest.approx(1.85 + 2.84 + 2.01 + 2.03)


def test_4분기_미만이면_TTM_이_없다():
    """★ 3분기로 TTM 을 만들면 그 값은 연간 이익이 아니다."""
    assert _to_ttm([EpsPoint(date(2026, 1, 1), 1.0)] * 3) == []


def test_연간_EPS_가_섞이면_값이_망가진다는_것을_기록해_둔다():
    """★ 자바 `toTtm` 이 하는 일이다. 여기서는 **분기만** 넣는다.

    연간 EPS 4개(5.61+6.11+6.13+6.08)를 더하면 23.93 이 나오고, 주가 230 에서
    PER 이 9.6 이 된다. 올바른 TTM 8.73 이면 26.3 이다 — "PER 15 이하" 조건이
    거짓으로 참이 되는 구간이 생긴다.
    """
    mixed = [
        EpsPoint(date(2021, 9, 25), 5.61),
        EpsPoint(date(2022, 9, 24), 6.11),
        EpsPoint(date(2023, 9, 30), 6.13),
        EpsPoint(date(2024, 9, 28), 6.08),
    ]

    wrong = _to_ttm(mixed)[0].eps

    assert wrong == pytest.approx(23.93)
    assert 230 / wrong == pytest.approx(9.6, abs=0.1)
    # 어댑터는 분기만 받으므로 이런 값이 나올 수 없다 — 아래 테스트가 보증한다.


def test_어댑터는_분기만_요청한다():
    """연간을 섞어 받지 않는 것이 자바와의 유일한 의도적 차이다."""
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.url.params))
        return httpx.Response(200, content=json.dumps(AAPL_QUARTERS).encode())

    fmp = FmpFundamentals("k", client=httpx.Client(transport=httpx.MockTransport(handler)))
    fmp.series("eps", "AAPL", [date(2026, 7, 1)], [D("230")])

    assert len(seen) == 1, "요청은 한 번이어야 한다 (연간을 따로 받지 않는다)"
    assert seen[0]["period"] == "quarter"
    assert seen[0]["limit"] == "5", "무료 플랜은 6 이상이면 402 다"


# ======================================================================
# 시점 규칙 — 미래 실적을 끌어다 쓰지 않는다
# ======================================================================
def test_그_날짜_이하의_가장_최근_실적을_쓴다():
    points = [EpsPoint(date(2026, 3, 28), 8.27), EpsPoint(date(2026, 6, 27), 8.73)]

    assert _as_of(points, date(2026, 3, 27)) is None, "아직 발표 전이면 값이 없다"
    assert _as_of(points, date(2026, 3, 28)) == 8.27, "당일은 포함한다"
    assert _as_of(points, date(2026, 5, 1)) == 8.27, "다음 분기 전까지 유지된다"
    assert _as_of(points, date(2026, 6, 27)) == 8.73
    assert _as_of(points, date(2027, 1, 1)) == 8.73, "최신 값이 계속 유지된다"


def test_실적_전_구간은_NaN_이다():
    """★ 값이 없는데 0 으로 때우면 PER 이 0 이 되어 "저평가"로 읽힌다."""
    got = adapter().series("eps", "AAPL", [date(2020, 1, 1)], [D("100")])

    assert got[0] != got[0]  # NaN


# ======================================================================
# PER
# ======================================================================
def test_PER_은_종가_나누기_TTM_EPS_다():
    got = adapter().series("per", "AAPL", [date(2026, 7, 1)], [D("230")])

    assert got[0] == pytest.approx(230 / 8.73, rel=1e-9)


def test_적자면_PER_이_없다():
    """자바도 `eps <= 0` 이면 null 이다 — 적자 기업의 PER 은 뜻이 없다."""
    losses = [{"date": f"2026-0{i}-01", "epsDiluted": -1.0} for i in range(1, 6)]
    got = adapter(losses).series("per", "AAPL", [date(2026, 7, 1)], [D("230")])

    assert got[0] != got[0]  # NaN


def test_EPS_는_가격을_쓰지_않는다():
    a = adapter().series("eps", "AAPL", [date(2026, 7, 1)], [D("230")])
    b = adapter().series("eps", "AAPL", [date(2026, 7, 1)], [D("999")])

    assert a == b


# ======================================================================
# 실패해도 조용히 죽지 않는다
# ======================================================================
@pytest.mark.parametrize("status", [402, 429, 500])
def test_API_가_실패하면_NaN_이지_예외가_아니다(status):
    """★ 402 는 구독 등급 제한이다(일부 종목은 아예 안 준다).

    여기서 예외를 던지면 종목 하나 때문에 세션 전체가 죽는다. 값 없음으로
    처리하고 그 조건만 성립하지 않게 한다 — 자바와 같은 판단이다.
    """
    got = adapter([], status).series("per", "AAPL", [date(2026, 7, 1)], [D("230")])

    assert got[0] != got[0]


def test_키가_없으면_요청조차_하지_않는다():
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - 불리면 실패
        raise AssertionError("키가 없는데 요청했다")

    fmp = FmpFundamentals("", client=httpx.Client(transport=httpx.MockTransport(handler)))

    assert fmp.series("per", "AAPL", [date(2026, 7, 1)], [D("230")])[0] != 0


def test_같은_심볼은_한_번만_받는다():
    """★ 이 포트는 **봉마다** 불린다. 캐시가 없으면 장중에 API 를 수백 번 두드린다."""
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, content=json.dumps(AAPL_QUARTERS).encode())

    fmp = FmpFundamentals("k", client=httpx.Client(transport=httpx.MockTransport(handler)))
    for _ in range(5):
        fmp.series("per", "AAPL", [date(2026, 7, 1)], [D("230")])

    assert len(calls) == 1


def test_캐시가_만료되면_다시_받는다():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, content=json.dumps(AAPL_QUARTERS).encode())

    fmp = FmpFundamentals(
        "k",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        cache_ttl=timedelta(seconds=-1),  # 항상 만료
    )
    fmp.series("per", "AAPL", [date(2026, 7, 1)], [D("230")])
    fmp.series("per", "AAPL", [date(2026, 7, 1)], [D("230")])

    assert len(calls) == 2


def test_모르는_지표는_거부한다():
    with pytest.raises(ValidationError, match="모르는 재무 지표"):
        adapter().series("pbr", "AAPL", [date(2026, 7, 1)], [D("230")])


def test_길이가_다르면_거부한다():
    with pytest.raises(ValidationError, match="길이가 다르다"):
        adapter().series("per", "AAPL", [date(2026, 7, 1)], [])


# ======================================================================
# 규칙 빌더
# ======================================================================
def test_재무_피연산자를_읽는다():
    operand = parse_operand({"kind": "fundamental", "name": "per"})

    assert operand.kind == "fundamental"
    assert operand.name == "per"


def test_모르는_이름은_거부한다():
    with pytest.raises(StrategyError, match="모르는 재무 지표"):
        parse_operand({"kind": "fundamental", "name": "pbr"})


def test_인자를_주면_거부한다():
    """★ 기간을 고를 수 있는 것처럼 보이면 사용자가 적고, 그 값이 조용히 무시된다."""
    with pytest.raises(StrategyError, match="인자를 받지 않는다"):
        parse_operand({"kind": "fundamental", "name": "per", "args": {"period": 12}})


def test_워밍업이_필요없다():
    """실적은 봉을 쌓아서 만드는 값이 아니다. 첫 봉부터 값이 있을 수 있다."""
    assert operand_warmup(parse_operand({"kind": "fundamental", "name": "per"})) == 1


def test_PER_조건이_참이_된다():
    history = bars(["2026-07-01"], ["100"])  # PER = 100 / 8.73 = 11.5
    condition = parse_condition(
        {
            "left": {"kind": "fundamental", "name": "per"},
            "op": "<",
            "right": {"kind": "const", "value": 15},
        }
    )

    assert evaluate(condition, ctx(history, fundamentals=adapter())) is True


def test_PER_이_높으면_거짓이다():
    history = bars(["2026-07-01"], ["300"])  # PER = 300 / 8.73 = 34.4
    condition = parse_condition(
        {
            "left": {"kind": "fundamental", "name": "per"},
            "op": "<",
            "right": {"kind": "const", "value": 15},
        }
    )

    assert evaluate(condition, ctx(history, fundamentals=adapter())) is False


def test_포트가_없으면_시끄럽게_실패한다():
    """조용히 NaN 을 흘리면 "PER 조건이 한 번도 참이 되지 않는 전략"이 된다."""
    history = bars(["2026-07-01"], ["100"])
    condition = parse_condition(
        {
            "left": {"kind": "fundamental", "name": "per"},
            "op": "<",
            "right": {"kind": "const", "value": 15},
        }
    )

    with pytest.raises(StrategyError, match="FMP_API_KEY"):
        evaluate(condition, ctx(history))
