"""`MarketDataFeed` 포트의 Alpaca 웹소켓 구현 (Phase 4 진행순서 2).

Alpaca 의 무료 IEX 실시간 시세를 틱으로 흘린다. 개발·페이퍼 트레이딩용이며,
실전 KIS 시세(`kis_feed.py`)와 **같은 포트**를 구현하므로 엔진은 어느 쪽인지 모른다.

설계상 중요한 지점 넷:

1. **숫자는 float 를 한 번도 거치지 않는다.** 메시지를
   `json.loads(..., parse_float=Decimal)` 로 파싱한다. `p`(가격)가 `float` 로
   한 번이라도 파싱되면 이진 부동소수 오차가 틱에 박히고, 그 틱이 봉이 되어
   백테스트와 라이브가 다른 값을 본다 (D-007).
2. **앱키·시크릿은 요청 프레임 안에만 존재한다.** 로그·예외 메시지·`repr`
   어디에도 실리지 않는다 (CLAUDE.md 규칙 8).
3. **틱 하나가 망가져도 스트림을 죽이지 않는다.** 필드 누락 등은 그 틱만
   버리고 로그한 뒤 다음으로 간다. 조용히 삼키지 않되, 한 건 때문에 피드
   전체가 끊기지도 않게 한다.
4. **연결이 끊기면 재연결하고 구독을 복구한다.** 지수 백오프로 재접속해
   auth 를 다시 하고 구독 중이던 심볼을 재등록한다. 4주 무중단 운영(Phase 4
   DoD)의 최소 요건이다.

## Alpaca v2 스트림 프로토콜 (실측 문서 2026-07-24)

```
연결 → [{"T":"success","msg":"connected"}]
auth 전송 {"action":"auth","key":..,"secret":..}
     → [{"T":"success","msg":"authenticated"}]  (실패 시 {"T":"error","code":..})
subscribe 전송 {"action":"subscribe","trades":["AAPL"]}
     → [{"T":"subscription","trades":["AAPL"],...}]
체결 {"T":"t","S":"AAPL","p":189.5,"s":100,"t":"2024-..Z",..}
```

메시지는 **JSON 배열(배치)** 로 온다. 한 프레임에 여러 이벤트가 담긴다.

## 지연 여부

무료 IEX 피드는 IEX 거래소만 담지만 **실시간**이다(15분 지연이 아니다).
따라서 `is_delayed` 는 `False`. 커버리지가 좁은 것과 시각이 늦는 것은 다르다 —
`is_delayed` 가 막으려는 것은 후자다 (KIS_NOTES §3-5).
"""

import asyncio
import contextlib
import json
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal, Protocol

import structlog

from qus.core.errors import AuthError, ValidationError
from qus.core.models import Tick

log = structlog.get_logger(__name__)

#: 시세 스트림 호스트. 주문 API 와 무관한 별도 도메인이다.
_STREAM_BASE = "wss://stream.data.alpaca.markets/v2"

#: 재연결 백오프 기준·상한(초). n 번째 재시도는 `min(BASE * 2**n, MAX)`.
_BACKOFF_BASE = 1.0
_BACKOFF_MAX = 30.0

#: RFC-3339 파싱. Alpaca 는 나노초(소수 9자리)를 보내는데 파이썬 datetime 은
#: 마이크로초(6자리)까지만 담으므로 소수부를 잘라야 한다.
_TS_RE = re.compile(
    r"^(?P<body>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})"
    r"(?:\.(?P<frac>\d+))?"
    r"(?P<tz>Z|[+-]\d{2}:?\d{2})$"
)


class WsConnection(Protocol):
    """어댑터가 의존하는 웹소켓 연결의 최소 표면.

    실물은 `websockets.connect(...)` 의 결과이고, 테스트는 스크립트된 가짜를
    주입한다. async 이터레이션으로 인바운드 프레임을 흘리고, 정상/오류 종료 시
    이터레이션이 끝난다.
    """

    def __aiter__(self) -> Any: ...  # AsyncIterator[str | bytes]. websockets 스텁 호환용 Any
    async def send(self, message: str) -> None: ...
    async def close(self) -> None: ...


Connector = Callable[[str], Awaitable[WsConnection]]
SleepFn = Callable[[float], Awaitable[None]]


async def _default_connect(url: str) -> WsConnection:
    """운영 기본 커넥터. 여기서만 `websockets` 를 import 한다."""
    import websockets

    # ping_interval 은 라이브러리가 하트비트를 대신 관리한다.
    conn = await websockets.connect(url, ping_interval=20, ping_timeout=20)
    return conn


def _parse_ts(raw: str) -> datetime:
    """Alpaca RFC-3339(나노초 가능)를 UTC tz-aware datetime 으로."""
    m = _TS_RE.match(raw)
    if m is None:
        raise ValidationError(f"파싱할 수 없는 timestamp: {raw!r}")
    body = m.group("body")
    frac = m.group("frac") or ""
    micro = (frac + "000000")[:6]  # 잘라서 마이크로초로. 반올림하지 않는다
    tz = m.group("tz")
    iso = f"{body}.{micro}" + ("+00:00" if tz == "Z" else tz)
    return datetime.fromisoformat(iso).astimezone(UTC)


def _to_decimal(value: object) -> Decimal:
    """이미 Decimal 이면 그대로, 아니면 문자열 경유로 변환(float 오차 차단)."""
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


class AlpacaFeed:
    """Alpaca 웹소켓 기반 `MarketDataFeed` 구현.

    `connect`(커넥터)와 `sleep` 을 주입할 수 있다. 테스트가 네트워크 없이
    가짜 연결을 물리고, 재연결 백오프를 실제로 기다리지 않기 위해서다.
    """

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        *,
        feed: Literal["iex", "sip"] = "iex",
        connect: Connector | None = None,
        sleep: SleepFn | None = None,
    ) -> None:
        if not api_key or not api_secret:
            raise ValidationError("Alpaca api_key/api_secret 이 비어 있다")
        self._key = api_key
        self._secret = api_secret
        self._url = f"{_STREAM_BASE}/{feed}"
        self._connect = connect if connect is not None else _default_connect
        self._sleep = sleep if sleep is not None else asyncio.sleep

        self._handler: Callable[[Tick], Awaitable[None]] | None = None
        self._subscribed: list[str] = []  # 순서 보존(구독복구 시 동일 요청 재현)
        self._conn: WsConnection | None = None
        self._aiter: Any = None  # 현재 연결의 async 이터레이터. 핸드셰이크에서 세팅
        self._reader: asyncio.Task[None] | None = None
        self._closed = False

    def __repr__(self) -> str:
        # 자격증명은 절대 싣지 않는다.
        return f"AlpacaFeed(url={self._url!r}, subscribed={self._subscribed!r})"

    # ------------------------------------------------------------------
    # MarketDataFeed 포트
    # ------------------------------------------------------------------
    async def connect(self) -> None:
        """연결·인증한 뒤 백그라운드 리더를 띄운다.

        인증 실패는 여기서 `AuthError` 로 즉시 드러난다 — 백그라운드에 묻지
        않는다. 호출부가 연결 성공 여부를 곧바로 알아야 하기 때문이다.
        """
        if self._closed:
            raise ValidationError("closed 된 AlpacaFeed 는 재사용할 수 없다")
        self._conn = await self._open_and_handshake()
        self._reader = asyncio.create_task(self._read_loop())

    async def subscribe(self, symbols: list[str]) -> None:
        if self._conn is None:
            raise ValidationError("connect() 전에 subscribe() 를 호출했다")
        added = [s for s in symbols if s not in self._subscribed]
        self._subscribed.extend(added)
        if added:
            await self._send({"action": "subscribe", "trades": added})

    async def unsubscribe(self, symbols: list[str]) -> None:
        drop = [s for s in symbols if s in self._subscribed]
        self._subscribed = [s for s in self._subscribed if s not in drop]
        if drop and self._conn is not None:
            await self._send({"action": "unsubscribe", "trades": drop})

    def on_tick(self, handler: Callable[[Tick], Awaitable[None]]) -> None:
        self._handler = handler

    async def close(self) -> None:
        """리더를 세우고 연결을 닫는다. 이후 재연결하지 않는다."""
        self._closed = True
        if self._reader is not None:
            self._reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reader
            self._reader = None
        await self._close_conn()

    @property
    def is_delayed(self) -> bool:
        """무료 IEX 피드는 실시간이다(15분 지연 아님). 모듈 docstring 참고."""
        return False

    # ------------------------------------------------------------------
    # 연결·핸드셰이크
    # ------------------------------------------------------------------
    async def _open_and_handshake(self) -> WsConnection:
        conn = await self._connect(self._url)
        aiter_ = conn.__aiter__()
        # 1) connected
        self._expect(await self._next(aiter_), kind="connected")
        # 2) auth. 시크릿은 프레임 안에만 존재한다.
        await conn.send(json.dumps({"action": "auth", "key": self._key, "secret": self._secret}))
        self._expect_auth(await self._next(aiter_))
        log.info("alpaca feed connected", url=self._url)
        self._aiter = aiter_
        return conn

    async def _next(self, aiter_: Any) -> dict[str, object]:
        """다음 프레임에서 첫 이벤트 하나를 꺼낸다(핸드셰이크 전용)."""
        raw = await aiter_.__anext__()
        events = self._decode(raw)
        if not events:
            raise AuthError("Alpaca 가 빈 핸드셰이크 프레임을 보냈다")
        return events[0]

    def _expect(self, event: dict[str, object], *, kind: str) -> None:
        if event.get("T") == "error":
            raise AuthError(f"Alpaca 핸드셰이크 오류(code={event.get('code')})")
        if not (event.get("T") == "success" and event.get("msg") == kind):
            raise AuthError(f"예상한 '{kind}' 응답이 아니다: T={event.get('T')}")

    def _expect_auth(self, event: dict[str, object]) -> None:
        if event.get("T") == "error":
            # code/msg 만 남기고 키·시크릿은 싣지 않는다.
            raise AuthError(f"Alpaca 인증 실패(code={event.get('code')})")
        if not (event.get("T") == "success" and event.get("msg") == "authenticated"):
            raise AuthError(f"예상한 인증 응답이 아니다: T={event.get('T')}")

    # ------------------------------------------------------------------
    # 리더 루프 + 재연결
    # ------------------------------------------------------------------
    async def _read_loop(self) -> None:
        backoff = _BACKOFF_BASE
        while not self._closed:
            try:
                async for raw in self._aiter:
                    if self._closed:
                        break
                    await self._dispatch_frame(raw)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — 어떤 연결 오류든 재연결로 흡수
                log.warning("alpaca stream error", error=str(exc))
            if self._closed:
                break
            # 여기 왔다는 것은 연결이 끊겼다는 뜻. 백오프 후 재연결·구독복구.
            await self._close_conn()
            log.warning("alpaca feed disconnected; reconnecting", backoff_sec=backoff)
            await self._sleep(backoff)
            backoff = min(backoff * 2, _BACKOFF_MAX)
            if not await self._reconnect():
                continue
            backoff = _BACKOFF_BASE

    async def _reconnect(self) -> bool:
        try:
            self._conn = await self._open_and_handshake()
        except Exception as exc:  # noqa: BLE001
            log.warning("alpaca reconnect failed", error=str(exc))
            return False
        if self._subscribed:
            await self._send({"action": "subscribe", "trades": list(self._subscribed)})
            log.info("alpaca subscription restored", symbols=list(self._subscribed))
        return True

    async def _dispatch_frame(self, raw: str | bytes) -> None:
        for event in self._decode(raw):
            kind = event.get("T")
            if kind == "t":
                await self._emit_trade(event)
            elif kind == "error":
                log.warning("alpaca stream error message", code=event.get("code"))
            elif kind == "subscription":
                log.info("alpaca subscription ack", trades=event.get("trades"))
            # success 등 나머지는 무시(연결/인증은 핸드셰이크에서 처리됨)

    async def _emit_trade(self, event: dict[str, object]) -> None:
        handler = self._handler
        if handler is None:
            return
        symbol = event.get("S")
        if not isinstance(symbol, str) or symbol not in self._subscribed:
            # 구독하지 않은(또는 해지 직후 잔여) 심볼은 흘리지 않는다.
            return
        try:
            tick = Tick(
                symbol=symbol,
                ts=_parse_ts(str(event["t"])),
                price=_to_decimal(event["p"]),
                size=_to_decimal(event["s"]),
            )
        except (KeyError, ValidationError, ArithmeticError) as exc:
            # 한 틱의 문제로 스트림을 죽이지 않는다. 버리고 로그한다.
            log.warning("dropped malformed trade", symbol=symbol, error=str(exc))
            return
        await handler(tick)

    # ------------------------------------------------------------------
    # 유틸
    # ------------------------------------------------------------------
    @staticmethod
    def _decode(raw: str | bytes) -> list[dict[str, object]]:
        text = raw.decode() if isinstance(raw, bytes) else raw
        # parse_float=Decimal — 가격이 float 를 거치지 않게 하는 유일한 지점.
        data = json.loads(text, parse_float=Decimal)
        if isinstance(data, dict):
            return [data]
        if isinstance(data, list):
            return [e for e in data if isinstance(e, dict)]
        return []

    async def _send(self, action: dict[str, object]) -> None:
        conn = self._conn
        if conn is None:
            return
        await conn.send(json.dumps(action))

    async def _close_conn(self) -> None:
        conn = self._conn
        self._conn = None
        if conn is not None:
            with contextlib.suppress(Exception):
                await conn.close()
