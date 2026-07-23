"""StooqVendor 어댑터 테스트 (D-009).

**네트워크를 쓰지 않는다.** 모든 응답은 `httpx.MockTransport` 로 주입한다.
실제 Stooq CSV 형식은 `tests/fixtures/stooq_aapl_d1.csv` 에 작게 저장해 두었고,
"우리가 아는 응답 형식"이 바뀌면 이 파일만 갈아끼우면 된다.
"""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from qus.adapters.data.stooq_rest import StooqVendor, to_stooq_symbol
from qus.core import ports
from qus.core.errors import NaiveDatetimeError, VendorError
from qus.core.models import Timeframe

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "stooq_aapl_d1.csv"
CSV = FIXTURE.read_text(encoding="utf-8")


def utc(y: int, m: int, d: int) -> datetime:
    return datetime(y, m, d, tzinfo=UTC)


def make_vendor(
    handler,
    **kwargs,
) -> StooqVendor:
    """MockTransport 를 물린 벤더. 재시도 대기는 0 으로 둬서 테스트가 느려지지 않게 한다."""
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    kwargs.setdefault("backoff_base_sec", 0.0)
    return StooqVendor(client=client, **kwargs)


def csv_handler(body: str = CSV, status: int = 200):
    """호출된 요청을 기록하는 핸들러. `(handler, requests)` 를 돌려준다."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, text=body)

    return handler, seen


# ----------------------------------------------------------------------
# 포트 계약 / 메타
# ----------------------------------------------------------------------
def test_BarVendor_포트를_만족한다():
    handler, _ = csv_handler()
    assert isinstance(make_vendor(handler), ports.BarVendor)


def test_name_은_stooq_다():
    handler, _ = csv_handler()
    assert make_vendor(handler).name == "stooq"


@pytest.mark.parametrize(
    ("tf", "expected"),
    [
        (Timeframe.D1, True),
        (Timeframe.W1, True),
        (Timeframe.M1, False),
        (Timeframe.M3, False),
        (Timeframe.M5, False),
        (Timeframe.M15, False),
        (Timeframe.H1, False),
    ],
)
def test_supports_는_일봉과_주봉만_True(tf, expected):
    """Stooq 는 분봉을 주지 않는다 (D-009)."""
    handler, _ = csv_handler()
    assert make_vendor(handler).supports(tf) is expected


# ----------------------------------------------------------------------
# 심볼 매핑
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("symbol", "expected"),
    [
        ("AAPL", "aapl.us"),
        ("aapl", "aapl.us"),
        (" MSFT ", "msft.us"),
        ("BRK.B", "brk-b.us"),
    ],
)
def test_심볼_매핑(symbol, expected):
    assert to_stooq_symbol(symbol) == expected


def test_빈_심볼은_거부한다():
    with pytest.raises(VendorError):
        to_stooq_symbol("   ")


async def test_요청_쿼리에_매핑된_심볼과_주기가_들어간다():
    handler, seen = csv_handler()
    vendor = make_vendor(handler)

    await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))

    assert len(seen) == 1
    params = seen[0].url.params
    assert params["s"] == "aapl.us"
    assert params["i"] == "d"
    assert params["d1"] == "20240101"


async def test_주봉은_i_w_로_요청한다():
    handler, seen = csv_handler()
    vendor = make_vendor(handler)

    await vendor.fetch("AAPL", Timeframe.W1, utc(2024, 1, 1), utc(2024, 2, 1))

    assert seen[0].url.params["i"] == "w"


# ----------------------------------------------------------------------
# 파싱
# ----------------------------------------------------------------------
async def test_CSV_가_Bar_로_정확히_변환된다():
    handler, _ = csv_handler()
    vendor = make_vendor(handler)

    bars = await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))

    assert len(bars) == 5
    first = bars[0]
    assert first.symbol == "AAPL"  # 저장은 우리 표기로 한다. stooq 표기가 새어나오면 안 된다
    assert first.tf is Timeframe.D1
    assert first.is_final is True
    # Decimal 정밀도: float 를 거치면 185.57009999999999 같은 값이 된다 (D-007)
    assert first.open == Decimal("185.5701")
    assert first.high == Decimal("187.2854")
    assert first.low == Decimal("182.4905")
    assert first.close == Decimal("184.1858")
    assert first.volume == Decimal("82488700")
    assert isinstance(first.open, Decimal)


async def test_소수점_문자열이_그대로_보존된다():
    """CSV 문자열 → Decimal 직결. float 경유 여부를 문자열 비교로 확인한다."""
    handler, _ = csv_handler()
    vendor = make_vendor(handler)

    bars = await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))

    assert str(bars[3].high) == "181.4890"


async def test_ts_는_UTC_자정이고_오름차순이다():
    handler, _ = csv_handler()
    vendor = make_vendor(handler)

    bars = await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))

    ts = [b.ts for b in bars]
    assert ts == sorted(ts)
    assert ts[0] == utc(2024, 1, 2)
    for t in ts:
        assert t.tzinfo is not None
        assert t.utcoffset().total_seconds() == 0
        assert (t.hour, t.minute, t.second, t.microsecond) == (0, 0, 0, 0)


async def test_행_순서가_뒤집혀_있어도_오름차순으로_돌려준다():
    """Stooq 응답 정렬을 신뢰하지 않는다."""
    lines = CSV.strip().splitlines()
    reversed_csv = "\n".join([lines[0], *reversed(lines[1:])]) + "\n"
    handler, _ = csv_handler(reversed_csv)
    vendor = make_vendor(handler)

    bars = await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))

    assert [b.ts for b in bars] == sorted(b.ts for b in bars)


# ----------------------------------------------------------------------
# 구간 필터 [start, end)
# ----------------------------------------------------------------------
async def test_start_는_포함_end_는_제외한다():
    handler, _ = csv_handler()
    vendor = make_vendor(handler)

    bars = await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 3), utc(2024, 1, 5))

    assert [b.ts for b in bars] == [utc(2024, 1, 3), utc(2024, 1, 4)]


async def test_구간이_비었으면_요청도_하지_않고_빈_리스트():
    handler, seen = csv_handler()
    vendor = make_vendor(handler)

    assert await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 5), utc(2024, 1, 5)) == []
    assert seen == []


async def test_naive_datetime_은_거부한다():
    handler, _ = csv_handler()
    vendor = make_vendor(handler)

    with pytest.raises(NaiveDatetimeError):
        await vendor.fetch("AAPL", Timeframe.D1, datetime(2024, 1, 1), utc(2024, 2, 1))


# ----------------------------------------------------------------------
# 데이터 없음 — 예외가 아니라 빈 리스트다
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    "body",
    [
        "",
        "\n",
        "Date,Open,High,Low,Close,Volume\n",
        # 상장 전 구간·오타 심볼에 Stooq 가 200 으로 돌려주는 평문 응답
        "No data\n",
    ],
)
async def test_데이터가_없으면_빈_리스트(body):
    handler, _ = csv_handler(body)
    vendor = make_vendor(handler)

    assert await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1)) == []


async def test_구간_밖_데이터만_있으면_빈_리스트():
    handler, _ = csv_handler()
    vendor = make_vendor(handler)

    assert await vendor.fetch("AAPL", Timeframe.D1, utc(2020, 1, 1), utc(2020, 2, 1)) == []


async def test_알_수_없는_평문_응답은_VendorError():
    """유량 초과 같은 응답을 '데이터 없음'으로 삼키면 구멍 난 데이터가 저장된다."""
    handler, _ = csv_handler("Exceeded the daily hits limit\n")
    vendor = make_vendor(handler)

    with pytest.raises(VendorError):
        await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))


async def test_깨진_숫자는_VendorError():
    handler, _ = csv_handler("Date,Open,High,Low,Close,Volume\n2024-01-02,x,1,1,1,1\n")
    vendor = make_vendor(handler)

    with pytest.raises(VendorError):
        await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))


# ----------------------------------------------------------------------
# 지원하지 않는 타임프레임
# ----------------------------------------------------------------------
async def test_분봉_fetch_는_VendorError():
    handler, seen = csv_handler()
    vendor = make_vendor(handler)

    with pytest.raises(VendorError, match="1m"):
        await vendor.fetch("AAPL", Timeframe.M1, utc(2024, 1, 1), utc(2024, 2, 1))
    assert seen == [], "지원하지 않는 타임프레임은 요청조차 나가면 안 된다"


# ----------------------------------------------------------------------
# 재시도
# ----------------------------------------------------------------------
async def test_5xx_는_재시도하고_성공하면_결과를_돌려준다():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(503, text="busy")
        return httpx.Response(200, text=CSV)

    vendor = make_vendor(handler)
    bars = await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))

    assert len(calls) == 3
    assert len(bars) == 5


async def test_5xx_가_계속되면_최대_3회_시도_후_VendorError():
    handler, seen = csv_handler("busy", status=500)
    vendor = make_vendor(handler)

    with pytest.raises(VendorError):
        await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))
    assert len(seen) == 3


async def test_404_는_재시도하지_않는다():
    handler, seen = csv_handler("not found", status=404)
    vendor = make_vendor(handler)

    with pytest.raises(VendorError):
        await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))
    assert len(seen) == 1


async def test_네트워크_오류도_재시도한다():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) < 2:
            raise httpx.ConnectError("boom", request=request)
        return httpx.Response(200, text=CSV)

    vendor = make_vendor(handler)
    bars = await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))

    assert len(calls) == 2
    assert len(bars) == 5


async def test_네트워크_오류가_계속되면_VendorError():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    vendor = make_vendor(handler)

    with pytest.raises(VendorError):
        await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))


async def test_백오프는_지수적으로_늘어난다(monkeypatch):
    """실제로 자지 않고 대기 시간만 관찰한다."""
    slept: list[float] = []

    async def fake_sleep(sec: float) -> None:
        slept.append(sec)

    monkeypatch.setattr("qus.adapters.data.stooq_rest.asyncio.sleep", fake_sleep)
    handler, _ = csv_handler("busy", status=500)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    vendor = StooqVendor(client=client, backoff_base_sec=0.5)

    with pytest.raises(VendorError):
        await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))

    assert slept == [0.5, 1.0]  # 마지막 시도 뒤에는 자지 않는다


# ----------------------------------------------------------------------
# 클라이언트 수명
# ----------------------------------------------------------------------
async def test_주입한_클라이언트는_벤더가_닫지_않는다():
    handler, _ = csv_handler()
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    vendor = StooqVendor(client=client)

    await vendor.aclose()

    assert not client.is_closed
    await client.aclose()


@pytest.mark.slow
async def test_실제_stooq_에서_AAPL_일봉을_받는다():
    """네트워크를 쓴다. 기본 실행에서는 제외된다 (`-m "not slow"`)."""
    vendor = StooqVendor()
    try:
        bars = await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))
    finally:
        await vendor.aclose()

    assert len(bars) > 15
    assert all(b.tf is Timeframe.D1 for b in bars)
