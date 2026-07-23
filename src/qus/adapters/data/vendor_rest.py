"""`BarVendor` 포트의 Alpaca REST 구현 (D-009).

Alpaca 는 **최근 일봉과 분봉**을 담당한다. 10년치 깊은 과거 일봉은 무료 티어
범위를 벗어나므로 Stooq 가 맡는다 (`src/qus/adapters/data/stooq_rest.py`).

설계상 중요한 지점 셋:

1. **숫자는 float 를 한 번도 거치지 않는다.** 응답 본문을
   `json.loads(..., parse_float=Decimal)` 로 파싱한다. `response.json()` 을 쓰면
   이 시점에 이미 이진 부동소수 오차가 들어오고, 그 값이 봉이 되어 백테스트
   결과가 된다 (D-007).
2. **필드가 없으면 조용히 건너뛰지 않는다.** 벤더가 스키마를 바꾸거나 필드명을
   잘못 알고 있으면 `VendorError` 로 시끄럽게 실패한다. 조용히 빈 리스트를
   돌려주면 "데이터가 없는 구간"과 구별할 수 없다.
3. **API 키는 요청 헤더에만 존재한다.** 로그·예외 메시지·`repr` 어디에도 키가
   실리지 않는다 (CLAUDE.md 규칙 8).

레이트리밋: 무료 티어 분당 200회. 요청 간 최소 간격을 두는 단순 스로틀을 쓴다.
토큰 버킷을 쓰지 않는 이유는 백필이 어차피 순차 페이지네이션이라 버스트가
의미 없고, 간격 방식이 상태가 하나뿐이라 틀리기 어렵기 때문이다.
"""

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

import httpx
import structlog

from qus.core.clock import ensure_utc
from qus.core.errors import AuthError, ValidationError, VendorError
from qus.core.models import Bar, Timeframe

log = structlog.get_logger(__name__)

#: 시세 전용 호스트. 주문 API(`api.alpaca.markets`) 와 다른 도메인이다.
DEFAULT_BASE_URL = "https://data.alpaca.markets"

#: `Timeframe` → Alpaca `timeframe` 파라미터.
#: Alpaca 는 `{정수}{단위}` 형식(`Min`/`Hour`/`Day`/`Week`)을 쓴다.
_TIMEFRAME_PARAM: dict[Timeframe, str] = {
    Timeframe.M1: "1Min",
    Timeframe.M3: "3Min",
    Timeframe.M5: "5Min",
    Timeframe.M15: "15Min",
    Timeframe.H1: "1Hour",
    Timeframe.D1: "1Day",
    Timeframe.W1: "1Week",
}

#: 한 페이지 최대 봉 수. Alpaca 상한이 10000 이다.
_DEFAULT_PAGE_LIMIT = 10_000

#: 무료 티어 분당 호출 한도.
_DEFAULT_REQUESTS_PER_MIN = 200

#: 백오프 기준 시간(초). n 번째 재시도는 `_BACKOFF_BASE * 2**n` 만큼 쉰다.
_BACKOFF_BASE = 0.5

#: 백오프 상한. 이보다 오래 자면 백필이 멈춘 것과 구별되지 않는다.
_BACKOFF_MAX = 30.0

#: 페이지네이션 상한. 토큰이 계속 돌아오는 이상 상황에서 무한 루프를 막는다.
_DEFAULT_MAX_PAGES = 1_000

#: 응답 봉 하나에 반드시 있어야 하는 필드.
_REQUIRED_BAR_FIELDS = ("t", "o", "h", "l", "c", "v")

SleepFn = Callable[[float], Awaitable[None]]


class AlpacaVendor:
    """Alpaca Market Data REST 기반 `BarVendor` 구현.

    `client` 를 주입하면 그 클라이언트를 그대로 쓰고 닫지 않는다. 테스트에서
    `httpx.MockTransport` 를 물리기 위한 통로이자, 운영에서 커넥션 풀을 공유하기
    위한 통로다.
    """

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        *,
        feed: Literal["iex", "sip"] = "iex",
        base_url: str = DEFAULT_BASE_URL,
        adjustment: str = "all",
        client: httpx.AsyncClient | None = None,
        timeout: float = 30.0,
        max_retries: int = 3,
        requests_per_min: int = _DEFAULT_REQUESTS_PER_MIN,
        page_limit: int = _DEFAULT_PAGE_LIMIT,
        max_pages: int = _DEFAULT_MAX_PAGES,
        sleep: SleepFn | None = None,
    ) -> None:
        # 키는 헤더를 만들 때만 쓰이고 밖으로 나가지 않는다.
        self._api_key = api_key
        self._api_secret = api_secret
        self._feed = feed
        self._base_url = base_url.rstrip("/")
        self._adjustment = adjustment
        self._max_retries = max_retries
        self._page_limit = page_limit
        self._max_pages = max_pages
        self._sleep: SleepFn = sleep if sleep is not None else asyncio.sleep

        self._client = client
        self._owns_client = client is None
        self._timeout = timeout

        # 분당 한도를 요청 간 최소 간격으로 환산한다.
        self._min_interval = 60.0 / requests_per_min if requests_per_min > 0 else 0.0
        self._last_request_at = float("-inf")
        self._throttle_lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # BarVendor 포트
    # ------------------------------------------------------------------
    @property
    def name(self) -> str:
        return "alpaca"

    def supports(self, tf: Timeframe) -> bool:
        """Alpaca 는 분봉·일봉·주봉을 모두 준다."""
        return tf in _TIMEFRAME_PARAM

    async def fetch(self, symbol: str, tf: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        """`[start, end)` 구간의 봉. ts 오름차순, 수정주가 기준.

        Alpaca 의 `end` 는 닫힌 구간이므로 경계 봉을 여기서 잘라낸다. 이걸 빼면
        연속 백필에서 구간 경계의 봉이 두 번 들어온다.
        """
        start = ensure_utc(start)
        end = ensure_utc(end)
        if start >= end:
            return []
        if not self.supports(tf):
            raise VendorError(f"alpaca does not support timeframe: {tf.value}")

        raw: list[dict[str, Any]] = []  # Any: 벤더 JSON 값의 타입은 필드마다 다르다
        page_token: str | None = None
        seen_tokens: set[str] = set()

        for page in range(self._max_pages):
            payload = await self._request_page(symbol, tf, start, end, page_token)
            items = payload.get("bars")
            if items:
                if not isinstance(items, list):
                    raise VendorError(f"alpaca returned non-list bars for {symbol} {tf.value}")
                raw.extend(items)

            next_token = payload.get("next_page_token")
            if not next_token:
                break
            if not isinstance(next_token, str) or next_token in seen_tokens:
                raise VendorError(
                    f"alpaca returned a repeating page token for {symbol} {tf.value} "
                    f"(page={page}); aborting to avoid an infinite loop"
                )
            seen_tokens.add(next_token)
            page_token = next_token
        else:
            raise VendorError(
                f"alpaca pagination exceeded {self._max_pages} pages for {symbol} {tf.value}"
            )

        bars = [self._to_bar(symbol, tf, item) for item in raw]
        bars = [b for b in bars if start <= b.ts < end]
        bars.sort(key=lambda b: b.ts)

        log.debug(
            "alpaca bars fetched",
            vendor=self.name,
            symbol=symbol,
            timeframe=tf.value,
            start=start.isoformat(),
            end=end.isoformat(),
            count=len(bars),
        )
        return bars

    # ------------------------------------------------------------------
    # 수명 주기
    # ------------------------------------------------------------------
    async def aclose(self) -> None:
        """내부에서 만든 클라이언트만 닫는다. 주입받은 것은 주인이 따로 있다."""
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    def __repr__(self) -> str:
        # 키를 절대 넣지 않는다. 길이만 남겨 "비었나 / 잘못 붙였나"를 구분한다.
        return (
            f"AlpacaVendor(feed={self._feed!r}, base_url={self._base_url!r}, "
            f"api_key=***(len={len(self._api_key)}))"
        )

    # ------------------------------------------------------------------
    # 내부 — HTTP
    # ------------------------------------------------------------------
    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout)
            self._owns_client = True
        return self._client

    def _headers(self) -> dict[str, str]:
        """인증 헤더. **이 dict 를 로그에 넣지 말 것.**"""
        return {
            "APCA-API-KEY-ID": self._api_key,
            "APCA-API-SECRET-KEY": self._api_secret,
            "Accept": "application/json",
        }

    def _params(
        self, tf: Timeframe, start: datetime, end: datetime, page_token: str | None
    ) -> dict[str, str]:
        params = {
            "timeframe": _TIMEFRAME_PARAM[tf],
            "start": _rfc3339(start),
            "end": _rfc3339(end),
            "limit": str(self._page_limit),
            "adjustment": self._adjustment,
            "feed": self._feed,
            "sort": "asc",
        }
        if page_token:
            params["page_token"] = page_token
        return params

    async def _request_page(
        self,
        symbol: str,
        tf: Timeframe,
        start: datetime,
        end: datetime,
        page_token: str | None,
    ) -> dict[str, Any]:  # Any: 벤더 JSON 값의 타입은 필드마다 다르다
        """페이지 하나를 받아 파싱한다. 재시도·백오프·스로틀이 여기 모여 있다."""
        url = f"{self._base_url}/v2/stocks/{symbol}/bars"
        params = self._params(tf, start, end, page_token)
        client = self._ensure_client()

        last_detail = "no attempt made"
        for attempt in range(self._max_retries + 1):
            await self._throttle()
            try:
                response = await client.get(url, params=params, headers=self._headers())
            except httpx.HTTPError as exc:
                # 예외 문자열에 URL 은 들어가지만 헤더는 들어가지 않는다.
                last_detail = f"{type(exc).__name__}: {exc}"
                log.warning(
                    "alpaca request failed",
                    vendor=self.name,
                    symbol=symbol,
                    timeframe=tf.value,
                    attempt=attempt,
                    error=type(exc).__name__,
                )
                if attempt >= self._max_retries:
                    break
                await self._backoff(attempt)
                continue

            status = response.status_code

            if status in (401, 403):
                # 본문에는 키가 없다. 그래도 통째로 싣지 않고 상태만 남긴다.
                log.error(
                    "alpaca authentication failed",
                    vendor=self.name,
                    symbol=symbol,
                    status=status,
                )
                raise AuthError(
                    f"alpaca authentication failed (status={status}); "
                    "check ALPACA_API_KEY / ALPACA_API_SECRET"
                )

            if status == 429:
                last_detail = "rate limit exceeded (status=429)"
                log.warning(
                    "alpaca rate limited",
                    vendor=self.name,
                    symbol=symbol,
                    timeframe=tf.value,
                    attempt=attempt,
                )
                if attempt >= self._max_retries:
                    break
                await self._backoff(attempt, retry_after=_retry_after(response))
                continue

            if 400 <= status < 500:
                # 잘못된 심볼·타임프레임·구간. 다시 보내도 같은 답이 온다.
                raise VendorError(
                    f"alpaca rejected the request for {symbol} {tf.value} "
                    f"(status={status}): {_snippet(response.text)}"
                )

            if status >= 500:
                last_detail = f"server error (status={status})"
                log.warning(
                    "alpaca server error",
                    vendor=self.name,
                    symbol=symbol,
                    timeframe=tf.value,
                    status=status,
                    attempt=attempt,
                )
                if attempt >= self._max_retries:
                    break
                await self._backoff(attempt)
                continue

            return _parse_body(response.text, symbol, tf)

        raise VendorError(
            f"alpaca request failed for {symbol} {tf.value} after "
            f"{self._max_retries + 1} attempts: {last_detail}"
        )

    async def _throttle(self) -> None:
        """요청 간 최소 간격을 지킨다 (무료 티어 분당 200회)."""
        if self._min_interval <= 0:
            return
        async with self._throttle_lock:
            elapsed = time.monotonic() - self._last_request_at
            wait = self._min_interval - elapsed
            if wait > 0:
                await self._sleep(wait)
            self._last_request_at = time.monotonic()

    async def _backoff(self, attempt: int, retry_after: float | None = None) -> None:
        """지수 백오프. 서버가 `Retry-After` 를 주면 그쪽을 우선한다."""
        delay = min(_BACKOFF_BASE * (2**attempt), _BACKOFF_MAX)
        if retry_after is not None:
            delay = min(max(retry_after, delay), _BACKOFF_MAX)
        await self._sleep(delay)

    # ------------------------------------------------------------------
    # 내부 — 변환
    # ------------------------------------------------------------------
    def _to_bar(
        self,
        symbol: str,
        tf: Timeframe,
        item: dict[str, Any],  # Any: 벤더 JSON 값의 타입은 필드마다 다르다
    ) -> Bar:
        if not isinstance(item, dict):
            raise VendorError(f"alpaca bar is not an object for {symbol} {tf.value}: {item!r}")

        missing = [f for f in _REQUIRED_BAR_FIELDS if f not in item]
        if missing:
            raise VendorError(
                f"alpaca bar is missing required field(s) {missing} for {symbol} {tf.value}; "
                f"got keys {sorted(item)} (the vendor schema may have changed)"
            )

        ts = _parse_ts(item["t"], symbol, tf)
        try:
            bar = Bar(
                symbol=symbol,
                ts=ts,
                tf=tf,
                open=_to_decimal(item["o"], "o", symbol),
                high=_to_decimal(item["h"], "h", symbol),
                low=_to_decimal(item["l"], "l", symbol),
                close=_to_decimal(item["c"], "c", symbol),
                volume=_to_decimal(item["v"], "v", symbol),
            )
        except ValidationError as exc:
            # 도메인 불변식 위반은 우리 버그가 아니라 벤더 데이터 문제다.
            raise VendorError(
                f"alpaca returned an invalid bar for {symbol} {tf.value} at {ts.isoformat()}: {exc}"
            ) from exc
        return bar


# ----------------------------------------------------------------------
# 모듈 함수
# ----------------------------------------------------------------------
def _parse_body(
    text: str,
    symbol: str,
    tf: Timeframe,
) -> dict[str, Any]:  # Any: 벤더 JSON 값의 타입은 필드마다 다르다
    """응답 본문을 파싱한다. **숫자는 float 가 아니라 Decimal 로 읽는다** (D-007)."""
    try:
        payload = json.loads(text, parse_float=Decimal)
    except json.JSONDecodeError as exc:
        raise VendorError(
            f"alpaca returned a non-JSON body for {symbol} {tf.value}: {_snippet(text)}"
        ) from exc
    if not isinstance(payload, dict):
        raise VendorError(f"alpaca returned a non-object body for {symbol} {tf.value}")
    return payload


def _to_decimal(value: object, field: str, symbol: str) -> Decimal:
    """벤더 값을 `Decimal` 로. float 가 들어오면 반드시 `str()` 을 거친다 (D-007)."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):  # bool 은 int 의 하위형이라 먼저 걸러낸다
        raise VendorError(f"alpaca field {field!r} is a bool for {symbol}: {value!r}")
    if isinstance(value, int | float | str):
        try:
            return Decimal(str(value))
        except InvalidOperation as exc:
            raise VendorError(
                f"alpaca field {field!r} is not numeric for {symbol}: {value!r}"
            ) from exc
    raise VendorError(f"alpaca field {field!r} has an unexpected type for {symbol}: {value!r}")


def _parse_ts(value: object, symbol: str, tf: Timeframe) -> datetime:
    """Alpaca 의 RFC3339 문자열 → tz-aware UTC `datetime`.

    나노초(소수점 9자리)를 주는 경우가 있어 `fromisoformat` 이 그대로 받지 못한다.
    마이크로초까지만 남기고 자른다 — 봉의 시작 시각에 나노초 정밀도는 의미가 없다.
    """
    if not isinstance(value, str):
        raise VendorError(f"alpaca timestamp is not a string for {symbol} {tf.value}: {value!r}")
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    if "." in text:
        head, _, tail = text.partition(".")
        digits = ""
        while tail and tail[0].isdigit():
            digits += tail[0]
            tail = tail[1:]
        text = f"{head}.{digits[:6]:0<6}{tail}"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise VendorError(
            f"alpaca timestamp is not RFC3339 for {symbol} {tf.value}: {value!r}"
        ) from exc
    if parsed.tzinfo is None:
        # Alpaca 는 항상 오프셋을 주지만, 없으면 UTC 로 단정하지 않고 실패한다.
        raise VendorError(f"alpaca timestamp has no timezone for {symbol} {tf.value}: {value!r}")
    return parsed.astimezone(UTC)


def _rfc3339(ts: datetime) -> str:
    """UTC `datetime` → Alpaca 가 받는 RFC3339 문자열."""
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _retry_after(response: httpx.Response) -> float | None:
    """`Retry-After` 헤더(초)를 읽는다. 날짜 형식은 무시한다."""
    raw = response.headers.get("retry-after")
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _snippet(text: str, limit: int = 200) -> str:
    """오류 메시지에 넣을 본문 일부. 본문에는 키가 없지만 길이는 제한한다."""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[:limit] + "..."
