"""BarAggregator 테스트 — 리페인팅 방지가 핵심."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from qus.core.aggregator import BarAggregator
from qus.core.errors import ValidationError
from qus.core.models import Tick, Timeframe

D = Decimal
# 봉 경계 정각에 시작해 부분 봉 문제를 피한다. 부분 봉은 별도 테스트에서 다룬다.
T0 = datetime(2026, 7, 23, 14, 30, tzinfo=UTC)


def tick(offset_sec: int, price: str, size: str = "10") -> Tick:
    return Tick(symbol="AAPL", ts=T0 + timedelta(seconds=offset_sec), price=D(price), size=D(size))


def make(drop_first: bool = False) -> BarAggregator:
    # 테스트 대부분은 정각 시작이라 부분 봉 폐기를 끈다. 켜는 테스트가 따로 있다.
    return BarAggregator("AAPL", Timeframe.M5, drop_first_partial=drop_first)


# ----------------------------------------------------------------------
# 집계 정확성
# ----------------------------------------------------------------------
def test_틱들이_하나의_봉으로_모인다():
    """손으로 계산한 OHLCV 와 비교한다."""
    agg = make()
    assert agg.on_tick(tick(0, "100.10", "5")) is None
    assert agg.on_tick(tick(60, "101.50", "3")) is None  # 고가
    assert agg.on_tick(tick(120, "99.80", "2")) is None  # 저가
    assert agg.on_tick(tick(240, "100.90", "4")) is None  # 종가

    bar = agg.on_tick(tick(300, "101.00"))  # 다음 봉 첫 틱 -> 이전 봉 마감
    assert bar is not None
    assert bar.ts == T0
    assert bar.open == D("100.10")
    assert bar.high == D("101.50")
    assert bar.low == D("99.80")
    assert bar.close == D("100.90")
    assert bar.volume == D("14")
    assert bar.is_final is True


def test_경계를_넘는_틱이_이전_봉을_마감한다():
    agg = make()
    agg.on_tick(tick(0, "100"))
    bar = agg.on_tick(tick(300, "200"))  # 14:35 -> 새 봉
    assert bar is not None and bar.ts == T0
    # 새 봉이 조립 중이다: 다음 경계에서 나온다
    bar2 = agg.on_tick(tick(600, "300"))
    assert bar2 is not None
    assert bar2.ts == T0 + timedelta(minutes=5)
    assert bar2.open == D("200")


def test_진행_중인_봉은_절대_반환되지_않는다():
    agg = make()
    for sec in (0, 30, 60, 299):
        assert agg.on_tick(tick(sec, "100")) is None


def test_봉을_건너뛴_틱도_이전_봉을_마감한다():
    """거래 정지 등으로 한 구간이 통째로 비면, 빈 봉을 지어내지 않고 건너뛴다."""
    agg = make()
    agg.on_tick(tick(0, "100"))
    bar = agg.on_tick(tick(700, "105"))  # 14:41 — 14:35 봉은 틱이 없었다
    assert bar is not None and bar.ts == T0  # 14:30 봉만 나온다
    # 14:35 빈 봉은 만들어지지 않는다 — 다음 마감은 14:40 봉이다
    nxt = agg.on_tick(tick(1200, "106"))
    assert nxt is not None
    assert nxt.ts == T0 + timedelta(minutes=10)


# ----------------------------------------------------------------------
# 리페인팅 방지
# ----------------------------------------------------------------------
def test_늦게_온_틱이_마감된_봉을_바꾸지_않는다():
    """가장 중요한 테스트. 마감은 되돌리지 않는다 (규칙 5)."""
    agg = make()
    agg.on_tick(tick(0, "100"))
    closed = agg.on_tick(tick(300, "200"))
    assert closed is not None and closed.high == D("100")

    # 14:30 구간의 틱이 뒤늦게 도착 — 무시되고 카운터만 는다
    late = agg.on_tick(tick(299, "999"))
    assert late is None
    assert agg.late_ticks_dropped == 1
    # 진행 중인 14:35 봉에도 999 가 섞이지 않았다
    bar2 = agg.on_tick(tick(600, "201"))
    assert bar2 is not None
    assert bar2.high == D("200")


def test_force_close_가_마지막_봉을_마감한다():
    agg = make()
    agg.on_tick(tick(0, "100"))
    agg.on_tick(tick(200, "102"))
    # 구간이 끝난 뒤 틱이 안 온다 — 타이머가 마감시킨다
    bar = agg.force_close(T0 + timedelta(seconds=301))
    assert bar is not None
    assert bar.ts == T0 and bar.close == D("102") and bar.is_final


def test_force_close_는_진행_중인_봉을_조기_마감하지_않는다():
    agg = make()
    agg.on_tick(tick(0, "100"))
    assert agg.force_close(T0 + timedelta(seconds=299)) is None  # 아직 구간 안
    assert agg.force_close(T0 + timedelta(seconds=200)) is None


def test_force_close_후_같은_구간_틱은_늦은_틱이다():
    agg = make()
    agg.on_tick(tick(0, "100"))
    agg.force_close(T0 + timedelta(seconds=301))
    assert agg.on_tick(tick(150, "999")) is None
    assert agg.late_ticks_dropped == 1


# ----------------------------------------------------------------------
# 부분 봉 폐기
# ----------------------------------------------------------------------
def test_봉_중간에_시작하면_첫_봉을_버린다():
    """14:32 에 프로세스가 시작됐다. 14:30 봉은 앞 2분을 놓쳐 거짓이다."""
    agg = make(drop_first=True)
    assert agg.on_tick(tick(120, "100")) is None  # 14:32 — 버려지는 구간
    assert agg.on_tick(tick(200, "101")) is None  # 같은 구간, 여전히 버림
    # 다음 경계부터 온전한 봉
    assert agg.on_tick(tick(300, "102")) is None  # 14:35 새 봉 시작
    bar = agg.on_tick(tick(600, "103"))
    assert bar is not None
    assert bar.ts == T0 + timedelta(minutes=5)
    assert bar.open == D("102")  # 버린 구간의 100/101 이 섞이지 않았다


def test_폐기를_끄면_첫_봉도_나온다():
    agg = make(drop_first=False)
    agg.on_tick(tick(120, "100"))
    bar = agg.on_tick(tick(300, "101"))
    assert bar is not None and bar.ts == T0


# ----------------------------------------------------------------------
# 오용 방지
# ----------------------------------------------------------------------
def test_다른_심볼의_틱은_거부된다():
    agg = make()
    with pytest.raises(ValidationError, match="심볼"):
        agg.on_tick(Tick(symbol="MSFT", ts=T0, price=D("1"), size=D("1")))


@pytest.mark.parametrize("tf", [Timeframe.D1, Timeframe.W1])
def test_일봉_주봉은_집계_대상이_아니다(tf):
    """라이브 D1 을 틱으로 만들지 않는다 (D-008)."""
    with pytest.raises(ValidationError, match="D-008"):
        BarAggregator("AAPL", tf)


def test_naive_시각은_거부된다():
    from qus.core.errors import NaiveDatetimeError

    agg = make()
    with pytest.raises(NaiveDatetimeError):
        agg.on_tick(
            Tick(symbol="AAPL", ts=datetime(2026, 7, 23, 14, 30), price=D("1"), size=D("1"))
        )
