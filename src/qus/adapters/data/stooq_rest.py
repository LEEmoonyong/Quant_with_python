"""`BarVendor` 포트의 Stooq 구현 — 깊은 과거 일봉 (D-009).

Stooq 는 API 키 없이 10년 이상의 **수정주가 일봉**을 CSV 로 준다. 우리 시스템의
1차 일봉 벤더이며, 최근 구간은 Alpaca 가 채운다. 어느 벤더에서 온 봉인지는
저장 시 `source` 컬럼(`name` 프로퍼티 값)으로 남는다.

pandas 는 이 계층 안에만 머문다. 밖으로 나가는 것은 `list[Bar]` 뿐이다 (D-001).
가격은 CSV **문자열에서 `Decimal` 로 직결**한다. float 를 한 번이라도 거치면
185.5701 이 185.57009999... 가 되어 그 오차가 주문 금액까지 흘러간다 (D-007).
"""

import asyncio
import io
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

import httpx

# pandas 는 타입 스텁이 별도 패키지(pandas-stubs)라 mypy 가 찾지 못한다.
# 의존성을 늘리지 않기 위해 이 import 한 줄만 무시한다. 이 모듈 밖으로 pandas
# 타입이 나가지 않으므로 무시 범위도 여기서 끝난다.
import pandas as pd  # type: ignore[import-untyped]
import structlog

from qus.core.clock import ensure_utc, floor_to_timeframe
from qus.core.errors import VendorError
from qus.core.models import Bar, Timeframe

logger = structlog.get_logger(__name__)

_BASE_URL = "https://stooq.com/q/d/l/"

# Stooq 의 주기 코드. 분봉은 아예 제공하지 않으므로 여기 없는 타임프레임은 지원 밖이다.
_INTERVAL: dict[Timeframe, str] = {
    Timeframe.D1: "d",
    Timeframe.W1: "w",
}

# 데이터가 없을 때 Stooq 가 200 으로 돌려주는 평문. 예외가 아니라 빈 리스트다.
_EMPTY_MARKERS = frozenset({"no data", "n/d"})

_REQUIRED_COLUMNS = ("date", "open", "high", "low", "close")

_DEFAULT_MAX_ATTEMPTS = 3
_DEFAULT_BACKOFF_BASE_SEC = 0.5
_DEFAULT_TIMEOUT_SEC = 20.0


def to_stooq_symbol(symbol: str) -> str:
    """우리 표기(`AAPL`) → Stooq 표기(`aapl.us`).

    **심볼 표기는 벤더마다 전부 다르다.** 같은 종목이 Stooq 는 `aapl.us`,
    Alpaca 는 `AAPL`, KIS 는 `DNASAAPL` 이다. 그래서 매핑을 이 함수 하나로 격리해
    두고, 다른 벤더 어댑터는 각자의 매핑 함수를 갖는다. 매핑이 코드 여기저기에
    흩어지면 "이 심볼이 왜 안 나오지"를 추적할 수 없게 된다.

    클래스 A/B 주식처럼 점이 들어가는 심볼(`BRK.B`)은 Stooq 에서 하이픈(`brk-b.us`)이다.
    """
    cleaned = symbol.strip()
    if not cleaned:
        raise VendorError("stooq: empty symbol")
    return f"{cleaned.lower().replace('.', '-')}.us"


class StooqVendor:
    """Stooq CSV 기반 과거 일봉/주봉 벤더.

    `client` 를 주입하면 그 클라이언트를 쓰고 `aclose()` 로 닫지 않는다.
    (수명은 주입한 쪽의 책임이다. 테스트는 `httpx.MockTransport` 를 여기로 넣는다.)
    """

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        base_url: str = _BASE_URL,
        max_attempts: int = _DEFAULT_MAX_ATTEMPTS,
        backoff_base_sec: float = _DEFAULT_BACKOFF_BASE_SEC,
        timeout_sec: float = _DEFAULT_TIMEOUT_SEC,
    ) -> None:
        self._client = client
        self._owns_client = client is None
        self._base_url = base_url
        self._max_attempts = max(1, max_attempts)
        self._backoff_base_sec = backoff_base_sec
        self._timeout_sec = timeout_sec

    # ------------------------------------------------------------------
    # BarVendor 포트
    # ------------------------------------------------------------------
    @property
    def name(self) -> str:
        return "stooq"

    def supports(self, tf: Timeframe) -> bool:
        """Stooq 는 일봉·주봉만 준다. 분봉은 Alpaca/Polygon 쪽 몫이다 (D-009)."""
        return tf in _INTERVAL

    async def fetch(self, symbol: str, tf: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        """`[start, end)` 구간의 봉. 수정주가 기준, ts 오름차순.

        구간에 데이터가 없으면 빈 리스트다(예외가 아니다). 상장 전 구간이나
        휴장 구간에 데이터가 없는 것은 정상이기 때문이다.
        """
        if not self.supports(tf):
            raise VendorError(f"stooq does not provide timeframe {tf.value!r} (daily/weekly only)")

        start = ensure_utc(start)
        end = ensure_utc(end)
        if start >= end:
            return []

        text = await self._get_csv(symbol, tf, start, end)
        bars = self._parse(text, symbol, tf)
        bars = [bar for bar in bars if start <= bar.ts < end]
        bars.sort(key=lambda bar: bar.ts)

        logger.debug(
            "stooq fetch done",
            vendor=self.name,
            symbol=symbol,
            tf=tf.value,
            start=start.isoformat(),
            end=end.isoformat(),
            bars=len(bars),
        )
        return bars

    # ------------------------------------------------------------------
    # 수명
    # ------------------------------------------------------------------
    async def aclose(self) -> None:
        """직접 만든 클라이언트만 닫는다. 주입받은 것은 건드리지 않는다."""
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------
    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout_sec)
        return self._client

    async def _get_csv(self, symbol: str, tf: Timeframe, start: datetime, end: datetime) -> str:
        """CSV 본문을 받아온다. 네트워크 오류·5xx 는 지수 백오프로 재시도, 4xx 는 즉시 포기."""
        params = {
            "s": to_stooq_symbol(symbol),
            "i": _INTERVAL[tf],
            # d1/d2 는 양끝 포함이다. 정확한 [start, end) 경계는 파싱 후 우리가 자른다.
            "d1": start.strftime("%Y%m%d"),
            "d2": end.strftime("%Y%m%d"),
        }
        client = self._ensure_client()
        last_reason = "unknown"

        for attempt in range(self._max_attempts):
            try:
                response = await client.get(
                    self._base_url, params=params, timeout=self._timeout_sec
                )
            except httpx.HTTPError as exc:
                last_reason = f"transport error: {exc!r}"
            else:
                status = response.status_code
                if status < 400:
                    return response.text
                # 4xx 는 재시도해도 같은 답이 온다(429 만 예외 — 유량은 시간이 풀어준다).
                if status < 500 and status != httpx.codes.TOO_MANY_REQUESTS:
                    raise VendorError(
                        f"stooq request failed: symbol={symbol} tf={tf.value} status={status}"
                    )
                last_reason = f"status {status}"

            if attempt == self._max_attempts - 1:
                break

            delay = self._backoff_base_sec * (2**attempt)
            logger.warning(
                "stooq request retry",
                vendor=self.name,
                symbol=symbol,
                tf=tf.value,
                attempt=attempt + 1,
                max_attempts=self._max_attempts,
                reason=last_reason,
                delay_sec=delay,
            )
            await asyncio.sleep(delay)

        raise VendorError(
            f"stooq request failed after {self._max_attempts} attempts: "
            f"symbol={symbol} tf={tf.value} reason={last_reason}"
        )

    # ------------------------------------------------------------------
    # 파싱
    # ------------------------------------------------------------------
    def _parse(self, text: str, symbol: str, tf: Timeframe) -> list[Bar]:
        """CSV 본문 → `list[Bar]`.

        헤더는 `Date,Open,High,Low,Close,Volume` 이고 날짜는 `YYYY-MM-DD` 다.
        시각 정보가 없으므로 `floor_to_timeframe` 으로 D1/W1 규약(UTC 자정, W1 은
        그 주 월요일)에 맞춘다.
        """
        stripped = text.strip()
        if not stripped:
            return []
        if stripped.lower() in _EMPTY_MARKERS:
            return []

        # CSV 가 아닌 평문(유량 초과 등)을 '데이터 없음'으로 삼키면 구멍 난 구간이
        # 정상으로 저장된다. 헤더를 확인해서 아는 형식일 때만 파싱한다.
        header = stripped.splitlines()[0].strip().lower()
        if not header.startswith("date,"):
            raise VendorError(f"stooq unexpected response for {symbol}: {stripped[:120]!r}")

        # dtype=str + keep_default_na=False: 숫자를 float 로 변환하지 않고 문자열 그대로 받는다.
        frame = pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False)
        frame.columns = [str(col).strip().lower() for col in frame.columns]

        missing = [col for col in _REQUIRED_COLUMNS if col not in frame.columns]
        if missing:
            raise VendorError(f"stooq CSV missing columns {missing} for {symbol}")

        has_volume = "volume" in frame.columns
        bars: list[Bar] = []
        for row in frame.to_dict(orient="records"):
            bars.append(self._to_bar(row, symbol, tf, has_volume=has_volume))
        return bars

    def _to_bar(
        self,
        # row 의 값 타입은 pandas 가 정하므로 object 로 받고 문자열로 정규화한다.
        row: dict[object, object],
        symbol: str,
        tf: Timeframe,
        *,
        has_volume: bool,
    ) -> Bar:
        try:
            day = datetime.strptime(str(row["date"]).strip(), "%Y-%m-%d").replace(tzinfo=UTC)
            return Bar(
                symbol=symbol,  # 저장은 우리 표기로 한다. stooq 표기는 밖으로 나가지 않는다
                ts=floor_to_timeframe(day, tf),
                tf=tf,
                open=_decimal(row["open"]),
                high=_decimal(row["high"]),
                low=_decimal(row["low"]),
                close=_decimal(row["close"]),
                volume=_decimal(row["volume"]) if has_volume else Decimal(0),
                is_final=True,
            )
        except (ValueError, KeyError, InvalidOperation, ArithmeticError) as exc:
            raise VendorError(f"stooq malformed row for {symbol}: {row!r}") from exc


def _decimal(value: object) -> Decimal:
    """CSV 문자열 → `Decimal`. 빈 칸은 0 이다 (지수는 거래량 칸이 비어 온다)."""
    text = str(value).strip()
    if not text:
        return Decimal(0)
    return Decimal(text)
