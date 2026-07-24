"""KisWsClient — KIS 실시간 웹소켓 (Phase 4 진행순서 8, §18).

전송 계층만 담당한다: 접속 → 구독(JSON) → 프레임 파싱 → (필요 시)복호화 → 핸들러
디스패치, 그리고 **지수 백오프 재연결 + 구독 자동 복구 + 하트비트(PINGPONG)**.
페이로드의 필드 해석(§18-2 체결통보 등)은 codec 이 한다 — 여기선 `^` 로 나눈
문자열 배열까지만 만들어 넘긴다.

## 프레임 형식 (§18)

```
{암호화플래그}|{tr_id}|{건수}|{body}
```
- 플래그 `0`=평문, `1`=AES-256-CBC 암호문(base64). 암호문은 구독 성공 응답의
  `output.{key,iv}` 로 복호화한다(체결통보). `body` 는 복호화 후 `^` 구분.
- JSON 프레임(`{`로 시작): 구독 ack(여기서 key/iv 수신) 또는 PINGPONG(그대로 되돌려줌).

## 복호화 주입

`decrypt` 를 주입할 수 있다. 기본은 NIST 벡터로 검증된 순수 파이썬 AES
(`_aes.aes_cbc_decrypt`). 테스트는 가짜 복호화를 넣어 ws 배관을 크립토와 분리해 검증한다.

## approval_key

구독 헤더에 웹소켓 접속키가 필요하다(§18). `/oauth2/Approval` REST 스펙은 아직
미확정(KIS_NOTES §1)이라, 접속키를 **주입**받는다(문자열 또는 async 공급자).
"""

import asyncio
import base64
import contextlib
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Protocol

import structlog

from qus.adapters.kis._aes import aes_cbc_decrypt

log = structlog.get_logger(__name__)

_BACKOFF_BASE = 1.0
_BACKOFF_MAX = 30.0

RecordsHandler = Callable[[list[list[str]], datetime], Awaitable[None]]
Decryptor = Callable[[bytes, bytes, bytes], bytes]


class WsConnection(Protocol):
    """어댑터가 의존하는 웹소켓 연결의 최소 표면 (alpaca_feed 와 동일 계약)."""

    def __aiter__(self) -> Any: ...  # AsyncIterator[str | bytes]
    async def send(self, message: str) -> None: ...
    async def close(self) -> None: ...


Connector = Callable[[str], Awaitable[WsConnection]]
SleepFn = Callable[[float], Awaitable[None]]
ApprovalKey = str | Callable[[], Awaitable[str]]


async def _default_connect(url: str) -> WsConnection:
    import websockets

    conn = await websockets.connect(url, ping_interval=20, ping_timeout=20)
    return conn


class KisWsClient:
    """KIS 실시간 웹소켓 클라이언트. `connect`/`sleep`/`decrypt`/`now` 주입으로 테스트한다."""

    def __init__(
        self,
        *,
        url: str,
        approval_key: ApprovalKey,
        custtype: str = "P",
        connect: Connector | None = None,
        sleep: SleepFn | None = None,
        decrypt: Decryptor | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._url = url
        self._approval_key = approval_key
        self._custtype = custtype
        self._connect = connect if connect is not None else _default_connect
        self._sleep = sleep if sleep is not None else asyncio.sleep
        self._decrypt = decrypt if decrypt is not None else aes_cbc_decrypt
        self._now = now if now is not None else lambda: datetime.now(UTC)

        self._conn: WsConnection | None = None
        self._aiter: Any = None
        self._reader: asyncio.Task[None] | None = None
        self._closed = False
        self._subs: list[tuple[str, str]] = []  # (tr_id, tr_key) — 재연결 복구용, 순서 보존
        self._handlers: dict[str, RecordsHandler] = {}
        self._crypto: dict[str, tuple[bytes, bytes]] = {}  # tr_id → (key, iv)

    def __repr__(self) -> str:
        return f"KisWsClient(url={self._url!r}, subs={self._subs!r})"

    # ------------------------------------------------------------------
    # 공개 API
    # ------------------------------------------------------------------
    def on_records(self, tr_id: str, handler: RecordsHandler) -> None:
        """해당 tr_id 의 실시간 레코드 핸들러 등록. 레코드 = `^` 로 나눈 필드 배열."""
        self._handlers[tr_id] = handler

    async def connect(self) -> None:
        if self._closed:
            raise RuntimeError("closed 된 KisWsClient 는 재사용할 수 없다")
        self._conn = await self._connect(self._url)
        self._aiter = self._conn.__aiter__()
        self._reader = asyncio.create_task(self._read_loop())
        log.info("kis ws connected", url=self._url)

    async def subscribe(self, tr_id: str, tr_key: str) -> None:
        if (tr_id, tr_key) not in self._subs:
            self._subs.append((tr_id, tr_key))
        await self._send_sub(tr_id, tr_key, tr_type="1")

    async def unsubscribe(self, tr_id: str, tr_key: str) -> None:
        self._subs = [s for s in self._subs if s != (tr_id, tr_key)]
        if self._conn is not None:
            await self._send_sub(tr_id, tr_key, tr_type="2")

    async def close(self) -> None:
        self._closed = True
        if self._reader is not None:
            self._reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reader
            self._reader = None
        await self._close_conn()

    # ------------------------------------------------------------------
    # 구독 메시지
    # ------------------------------------------------------------------
    async def _send_sub(self, tr_id: str, tr_key: str, *, tr_type: str) -> None:
        if self._conn is None:
            raise RuntimeError("connect() 전에 subscribe() 를 호출했다")
        message = json.dumps(
            {
                "header": {
                    "approval_key": await self._resolve_approval_key(),
                    "custtype": self._custtype,
                    "tr_type": tr_type,
                    "content-type": "utf-8",
                },
                "body": {"input": {"tr_id": tr_id, "tr_key": tr_key}},
            }
        )
        await self._conn.send(message)

    async def _resolve_approval_key(self) -> str:
        if callable(self._approval_key):
            return await self._approval_key()
        return self._approval_key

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
                    await self._on_message(raw)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — 어떤 오류든 재연결로 흡수
                log.warning("kis ws stream error", error=str(exc))
            if self._closed:
                break
            await self._close_conn()
            log.warning("kis ws disconnected; reconnecting", backoff_sec=backoff)
            await self._sleep(backoff)
            backoff = min(backoff * 2, _BACKOFF_MAX)
            if await self._reconnect():
                backoff = _BACKOFF_BASE

    async def _reconnect(self) -> bool:
        try:
            self._conn = await self._connect(self._url)
            self._aiter = self._conn.__aiter__()
        except Exception as exc:  # noqa: BLE001
            log.warning("kis ws reconnect failed", error=str(exc))
            return False
        # 새 연결이면 key/iv 도 새로 받는다 → 기존 것 폐기 후 구독 복구.
        self._crypto.clear()
        for tr_id, tr_key in list(self._subs):
            await self._send_sub(tr_id, tr_key, tr_type="1")
        log.info("kis ws subscriptions restored", count=len(self._subs))
        return True

    # ------------------------------------------------------------------
    # 메시지 처리
    # ------------------------------------------------------------------
    async def _on_message(self, raw: str | bytes) -> None:
        text = raw.decode() if isinstance(raw, bytes) else raw
        if text.startswith("{"):
            await self._handle_json(text)
        else:
            await self._handle_data(text)

    async def _handle_json(self, text: str) -> None:
        try:
            data = json.loads(text)
        except ValueError:
            log.warning("kis ws non-json control frame", head=text[:40])
            return
        header = data.get("header", {}) if isinstance(data, dict) else {}
        tr_id = str(header.get("tr_id") or "")
        # PINGPONG: 받은 그대로 되돌려주는 것이 하트비트다 (§18).
        if tr_id == "PINGPONG":
            if self._conn is not None:
                await self._conn.send(text)
            return
        # 구독 ack: 암호화 tr 이면 output 에 key/iv 가 온다 → 저장.
        body = data.get("body", {}) if isinstance(data, dict) else {}
        output = body.get("output") if isinstance(body, dict) else None
        if isinstance(output, dict) and output.get("key") and output.get("iv"):
            self._crypto[tr_id] = (
                str(output["key"]).encode("utf-8"),
                str(output["iv"]).encode("utf-8"),
            )
            log.info("kis ws crypto key received", tr_id=tr_id)
        else:
            log.info("kis ws subscribe ack", tr_id=tr_id, msg=body.get("msg1"))

    async def _handle_data(self, text: str) -> None:
        parts = text.split("|", 3)
        if len(parts) < 4:
            log.warning("kis ws malformed data frame", head=text[:40])
            return
        flag, tr_id, count_s, body = parts
        handler = self._handlers.get(tr_id)
        if handler is None:
            return  # 구독하지 않은(또는 핸들러 없는) tr — 조용히 버린다

        if flag == "1":
            plain = self._decrypt_body(tr_id, body)
            if plain is None:
                return
        else:
            plain = body

        records = self._chunk(plain.split("^"), count_s)
        await handler(records, self._now())

    def _decrypt_body(self, tr_id: str, body: str) -> str | None:
        crypto = self._crypto.get(tr_id)
        if crypto is None:
            # 암호문인데 key/iv 를 아직 못 받았다 — 구독 ack 유실. 재연결이 복구한다.
            log.warning("kis ws encrypted frame without key", tr_id=tr_id)
            return None
        key, iv = crypto
        try:
            return self._decrypt(key, iv, base64.b64decode(body)).decode("utf-8")
        except Exception as exc:  # noqa: BLE001
            log.warning("kis ws decrypt failed", tr_id=tr_id, error=str(exc))
            return None

    @staticmethod
    def _chunk(fields: list[str], count_s: str) -> list[list[str]]:
        """`^` 로 나눈 전체 필드를 건수만큼 균등 분할한다. 한 프레임에 여러 레코드가 온다."""
        try:
            count = int(count_s)
        except ValueError:
            count = 1
        if count <= 1:
            return [fields]
        per, rem = divmod(len(fields), count)
        if per == 0 or rem != 0:
            return [fields]  # 나눠떨어지지 않으면 통째로(스펙 불일치 방어)
        return [fields[i * per : (i + 1) * per] for i in range(count)]

    async def _close_conn(self) -> None:
        conn = self._conn
        self._conn = None
        if conn is not None:
            with contextlib.suppress(Exception):
                await conn.close()
