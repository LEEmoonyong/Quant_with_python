"""AlpacaVendor 어댑터 테스트 (D-009).

**네트워크를 쓰지 않는다.** 모든 응답은 `httpx.MockTransport` 로 주입한다.
어댑터가 실제로 지켜야 하는 계약(페이지네이션·경계·정밀도·예외 변환·키 비노출)만
검증하고, Alpaca 서버의 동작은 검증 대상이 아니다.

대기(백오프·스로틀)는 가짜 sleep 으로 대체해 테스트가 실제로 자지 않게 한다.
"""

import json
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
import structlog

from qus.adapters.data.vendor_rest import AlpacaVendor
from qus.core import ports
from qus.core.errors import AuthError, NaiveDatetimeError, VendorError
from qus.core.models import Timeframe

API_KEY = "SUPERSECRETKEYID"
API_SECRET = "SUPERSECRETVALUE"


def utc(y: int, m: int, d: int, hh: int = 0, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=UTC)


def bar_json(ts: str, o: str, h: str, low: str, c: str, v: str) -> dict[str, object]:
    """Alpaca 봉 하나의 원시 JSON 형태.

    숫자를 문자열이 아니라 JSON 리터럴로 넣기 위해 여기서는 사람이 읽는 값만 만들고,
    실제 본문은 `body()` 가 문자열 조립으로 만든다 (float 를 거치지 않기 위해서다).
    """
    return {"t": ts, "o": o, "h": h, "l": low, "c": c, "v": v}


def body(bars: list[dict[str, object]], symbol: str = "AAPL", token: str | None = None) -> str:
    """봉 리스트를 Alpaca 응답 본문(JSON 문자열)으로 만든다.

    숫자 값은 파이썬 float 를 거치지 않도록 **문자열을 그대로 JSON 리터럴로 삽입**한다.
    json.dumps 를 쓰면 여기서 이미 정밀도가 깎여 테스트가 무의미해진다 (D-007).
    """
    items = ", ".join(
        f'{{"t": {json.dumps(b["t"])}, "o": {b["o"]}, "h": {b["h"]}, '
        f'"l": {b["l"]}, "c": {b["c"]}, "v": {b["v"]}}}'
        for b in bars
    )
    tok = "null" if token is None else json.dumps(token)
    return f'{{"bars": [{items}], "symbol": {json.dumps(symbol)}, "next_page_token": {tok}}}'


class Recorder:
    """MockTransport 핸들러. 요청을 기록하고 정해진 응답을 순서대로 돌려준다."""

    def __init__(self, responses: list[httpx.Response]) -> None:
        self._responses = responses
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        idx = min(len(self.requests) - 1, len(self._responses) - 1)
        return self._responses[idx]

    @property
    def call_count(self) -> int:
        return len(self.requests)


def make_vendor(
    responses: list[httpx.Response],
    **kwargs: object,
) -> tuple[AlpacaVendor, Recorder, list[float]]:
    """가짜 전송·가짜 sleep 을 물린 벤더를 만든다."""
    recorder = Recorder(responses)
    client = httpx.AsyncClient(transport=httpx.MockTransport(recorder))
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    vendor = AlpacaVendor(
        api_key=API_KEY,
        api_secret=API_SECRET,
        client=client,
        sleep=fake_sleep,
        **kwargs,  # type: ignore[arg-type]
    )
    return vendor, recorder, slept


def ok(text: str) -> httpx.Response:
    return httpx.Response(200, text=text, headers={"content-type": "application/json"})


# ----------------------------------------------------------------------
# 포트 계약
# ----------------------------------------------------------------------
def test_BarVendor_포트를_만족한다():
    vendor, _, _ = make_vendor([ok(body([]))])
    assert isinstance(vendor, ports.BarVendor)


def test_name_은_alpaca_다():
    vendor, _, _ = make_vendor([ok(body([]))])
    assert vendor.name == "alpaca"


@pytest.mark.parametrize("tf", list(Timeframe))
def test_모든_타임프레임을_지원한다(tf):
    vendor, _, _ = make_vendor([ok(body([]))])
    assert vendor.supports(tf) is True


# ----------------------------------------------------------------------
# 변환
# ----------------------------------------------------------------------
async def test_JSON_이_Bar_로_변환된다():
    payload = body(
        [
            bar_json("2024-01-03T05:00:00Z", "184.22", "185.88", "183.43", "184.25", "58414460"),
            bar_json("2024-01-04T05:00:00Z", "182.15", "183.09", "180.88", "181.91", "71983570"),
        ]
    )
    vendor, rec, _ = make_vendor([ok(payload)])

    bars = await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 10))

    assert len(bars) == 2
    first = bars[0]
    assert first.symbol == "AAPL"
    assert first.tf is Timeframe.D1
    assert first.ts == utc(2024, 1, 3, 5, 0)
    assert first.ts.tzinfo is not None
    assert first.open == Decimal("184.22")
    assert first.high == Decimal("185.88")
    assert first.low == Decimal("183.43")
    assert first.close == Decimal("184.25")
    assert first.volume == Decimal("58414460")
    assert first.is_final is True
    assert [b.ts for b in bars] == sorted(b.ts for b in bars)
    assert rec.call_count == 1


async def test_가격은_float_를_거치지_않는다():
    """float 를 한 번이라도 거치면 이 자릿수는 살아남지 못한다 (D-007)."""
    exact = "123.4567890123456789"
    payload = body([bar_json("2024-01-03T05:00:00Z", exact, exact, exact, exact, "1000")])
    vendor, _, _ = make_vendor([ok(payload)])

    bars = await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 10))

    assert bars[0].close == Decimal(exact)
    assert str(bars[0].close) == exact
    for value in (bars[0].open, bars[0].high, bars[0].low, bars[0].close, bars[0].volume):
        assert isinstance(value, Decimal)


async def test_요청_파라미터가_타임프레임과_피드를_반영한다():
    vendor, rec, _ = make_vendor([ok(body([]))], feed="sip")

    await vendor.fetch("MSFT", Timeframe.M5, utc(2024, 1, 1), utc(2024, 1, 2))

    req = rec.requests[0]
    assert "MSFT" in str(req.url)
    assert req.url.params["timeframe"] == "5Min"
    assert req.url.params["feed"] == "sip"
    assert req.url.params["start"] == "2024-01-01T00:00:00Z"
    assert req.url.params["end"] == "2024-01-02T00:00:00Z"


# ----------------------------------------------------------------------
# 페이지네이션
# ----------------------------------------------------------------------
async def test_next_page_token_으로_두_페이지를_이어받는다():
    page1 = body(
        [bar_json("2024-01-03T05:00:00Z", "10", "11", "9", "10.5", "100")],
        token="TOKEN-2",
    )
    page2 = body([bar_json("2024-01-04T05:00:00Z", "10.5", "12", "10", "11.5", "200")])
    vendor, rec, _ = make_vendor([ok(page1), ok(page2)])

    bars = await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 10))

    assert rec.call_count == 2
    assert "page_token" not in rec.requests[0].url.params
    assert rec.requests[1].url.params["page_token"] == "TOKEN-2"
    assert [b.close for b in bars] == [Decimal("10.5"), Decimal("11.5")]


async def test_페이지가_끊기지_않으면_무한루프_대신_예외():
    """토큰이 계속 같은 값으로 돌아오면 서버·클라이언트 어느 쪽이든 버그다."""
    looping = body([bar_json("2024-01-03T05:00:00Z", "10", "11", "9", "10.5", "1")], token="SAME")
    vendor, _, _ = make_vendor([ok(looping)], max_pages=3)

    with pytest.raises(VendorError, match="page"):
        await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 10))


# ----------------------------------------------------------------------
# [start, end) 경계
# ----------------------------------------------------------------------
async def test_end_는_열린_구간이라_제외된다():
    payload = body(
        [
            bar_json("2024-01-02T05:00:00Z", "10", "11", "9", "10", "1"),  # start 이전
            bar_json("2024-01-03T05:00:00Z", "10", "11", "9", "10", "1"),  # start 경계 = 포함
            bar_json("2024-01-05T05:00:00Z", "10", "11", "9", "10", "1"),  # 구간 안
            bar_json("2024-01-06T00:00:00Z", "10", "11", "9", "10", "1"),  # end 경계 = 제외
            bar_json("2024-01-07T05:00:00Z", "10", "11", "9", "10", "1"),  # end 이후
        ]
    )
    vendor, _, _ = make_vendor([ok(payload)])

    bars = await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 3, 5), utc(2024, 1, 6))

    assert [b.ts for b in bars] == [utc(2024, 1, 3, 5), utc(2024, 1, 5, 5)]


async def test_naive_datetime_은_거부된다():
    vendor, rec, _ = make_vendor([ok(body([]))])

    with pytest.raises(NaiveDatetimeError):
        await vendor.fetch("AAPL", Timeframe.D1, datetime(2024, 1, 1), utc(2024, 1, 2))

    assert rec.call_count == 0


async def test_start_가_end_보다_크면_호출하지_않고_빈_리스트():
    vendor, rec, _ = make_vendor([ok(body([]))])

    bars = await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 2, 1), utc(2024, 1, 1))

    assert bars == []
    assert rec.call_count == 0


# ----------------------------------------------------------------------
# 빈 응답
# ----------------------------------------------------------------------
async def test_빈_배열이면_빈_리스트():
    vendor, _, _ = make_vendor([ok(body([]))])
    assert await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 2)) == []


async def test_bars_가_null_이어도_빈_리스트():
    """상장 전 구간 등에서 Alpaca 는 bars 를 null 로 준다. 예외가 아니다."""
    vendor, _, _ = make_vendor([ok('{"bars": null, "symbol": "AAPL", "next_page_token": null}')])
    assert await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 2)) == []


async def test_필드명이_다르면_조용히_비우지_않고_예외():
    """잘못된 필드명이 빈 데이터로 흘러 백테스트 결과가 되는 것을 막는다."""
    vendor, _, _ = make_vendor([ok('{"bars": [{"t": "2024-01-03T05:00:00Z", "o": 1}]}')])

    with pytest.raises(VendorError, match="field"):
        await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 10))


# ----------------------------------------------------------------------
# 예외 변환 / 재시도
# ----------------------------------------------------------------------
@pytest.mark.parametrize("status", [401, 403])
async def test_인증_실패는_AuthError(status):
    vendor, rec, _ = make_vendor([httpx.Response(status, text="forbidden")])

    with pytest.raises(AuthError):
        await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 2))

    assert rec.call_count == 1  # 인증 실패는 재시도하지 않는다


async def test_5xx_는_재시도_후_VendorError():
    vendor, rec, slept = make_vendor([httpx.Response(500, text="boom")], max_retries=3)

    with pytest.raises(VendorError):
        await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 2))

    assert rec.call_count == 4  # 최초 1회 + 재시도 3회
    # slept 에는 스로틀 대기(≤0.3초)도 섞여 있으므로 백오프만 골라낸다.
    backoffs = [s for s in slept if s > 0.3]
    assert backoffs == [0.5, 1.0, 2.0]  # 지수적으로 증가


async def test_5xx_후_성공하면_정상_반환():
    payload = body([bar_json("2024-01-03T05:00:00Z", "10", "11", "9", "10.5", "1")])
    vendor, rec, _ = make_vendor([httpx.Response(503, text="unavailable"), ok(payload)])

    bars = await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 10))

    assert rec.call_count == 2
    assert len(bars) == 1


async def test_429_는_백오프_후_재시도한다():
    payload = body([bar_json("2024-01-03T05:00:00Z", "10", "11", "9", "10.5", "1")])
    responses = [httpx.Response(429, headers={"retry-after": "7"}), ok(payload)]
    vendor, rec, slept = make_vendor(responses)

    bars = await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 10))

    assert rec.call_count == 2
    assert len(bars) == 1
    assert 7.0 in slept  # Retry-After 를 존중한다


async def test_429_가_계속되면_VendorError():
    vendor, rec, _ = make_vendor([httpx.Response(429)], max_retries=2)

    with pytest.raises(VendorError, match="rate limit"):
        await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 2))

    assert rec.call_count == 3


async def test_429_외_4xx_는_재시도하지_않는다():
    vendor, rec, _ = make_vendor([httpx.Response(422, text="invalid timeframe")])

    with pytest.raises(VendorError):
        await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 2))

    assert rec.call_count == 1


async def test_네트워크_오류도_재시도_후_VendorError():
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(boom))

    async def fake_sleep(seconds: float) -> None:
        return None

    vendor = AlpacaVendor(
        api_key=API_KEY, api_secret=API_SECRET, client=client, sleep=fake_sleep, max_retries=1
    )

    with pytest.raises(VendorError):
        await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 2))


async def test_JSON_이_아니면_VendorError():
    vendor, _, _ = make_vendor([httpx.Response(200, text="<html>maintenance</html>")])

    with pytest.raises(VendorError):
        await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 2))


# ----------------------------------------------------------------------
# 레이트리밋
# ----------------------------------------------------------------------
async def test_연속_호출은_스로틀된다():
    page1 = body([bar_json("2024-01-03T05:00:00Z", "10", "11", "9", "10", "1")], token="T2")
    page2 = body([bar_json("2024-01-04T05:00:00Z", "10", "11", "9", "10", "1")])
    vendor, rec, slept = make_vendor([ok(page1), ok(page2)], requests_per_min=200)

    await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 10))

    assert rec.call_count == 2
    # 분당 200회 → 요청 간 최소 0.3초. 두 번째 요청 직전에 대기가 들어가야 한다.
    assert any(0 < s <= 0.3 for s in slept)


# ----------------------------------------------------------------------
# 비밀 비노출 (CLAUDE.md 규칙 8)
# ----------------------------------------------------------------------
async def test_예외_메시지와_로그에_API_키가_없다():
    responses = [httpx.Response(500, text="boom")]
    vendor, _, _ = make_vendor(responses, max_retries=1)

    with structlog.testing.capture_logs() as logs, pytest.raises(VendorError) as exc_info:
        await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 2))

    haystack = repr(exc_info.value) + repr(logs)
    assert API_KEY not in haystack
    assert API_SECRET not in haystack
    assert logs, "실패는 로그로 남아야 한다"


async def test_AuthError_메시지에_API_키가_없다():
    vendor, _, _ = make_vendor([httpx.Response(401, text="unauthorized")])

    with structlog.testing.capture_logs() as logs, pytest.raises(AuthError) as exc_info:
        await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 2))

    haystack = repr(exc_info.value) + repr(logs)
    assert API_KEY not in haystack
    assert API_SECRET not in haystack


async def test_repr_에_비밀이_없다():
    vendor, _, _ = make_vendor([ok(body([]))])
    assert API_KEY not in repr(vendor)
    assert API_SECRET not in repr(vendor)


async def test_인증_헤더는_요청에만_실린다():
    vendor, rec, _ = make_vendor([ok(body([]))])

    await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 2))

    headers = rec.requests[0].headers
    assert headers["APCA-API-KEY-ID"] == API_KEY
    assert headers["APCA-API-SECRET-KEY"] == API_SECRET
