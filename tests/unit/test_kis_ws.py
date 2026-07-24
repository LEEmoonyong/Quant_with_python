"""KisWsClient 테스트 (Phase 4 진행순서 8, §18).

네트워크 없음 — 연결·sleep·복호화·시계를 주입한다. 검증:
- 구독 JSON(approval_key·tr_type·tr_id·tr_key)
- PINGPONG 하트비트 되돌리기
- 평문/암호 프레임 파싱과 핸들러 디스패치
- 재연결 시 구독 자동 복구 + key/iv 재수신
"""

import asyncio
import base64
import json
from datetime import UTC, datetime

from qus.adapters.kis.ws import KisWsClient

NOW = datetime(2026, 7, 24, 18, 0, tzinfo=UTC)
APPROVAL = "approval-key-xyz"


class FakeConnection:
    def __init__(self, inbound: list[str], *, block_when_drained: bool = True) -> None:
        self._inbound = list(inbound)
        self._block = block_when_drained
        self.sent: list[str] = []
        self.closed = False
        self._unblock = asyncio.Event()

    def __aiter__(self) -> "FakeConnection":
        return self

    async def __anext__(self) -> str:
        if self._inbound:
            return self._inbound.pop(0)
        if self._block and not self.closed:
            await self._unblock.wait()
        raise StopAsyncIteration

    async def send(self, message: str) -> None:
        self.sent.append(message)

    async def close(self) -> None:
        self.closed = True
        self._unblock.set()

    def sent_json(self) -> list[dict]:
        return [json.loads(s) for s in self.sent if s.startswith("{")]


class Connector:
    def __init__(self, *conns: FakeConnection) -> None:
        self._conns = list(conns)
        self.urls: list[str] = []

    async def __call__(self, url: str) -> FakeConnection:
        self.urls.append(url)
        return self._conns.pop(0)


class FakeSleep:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)
        await asyncio.sleep(0)


async def wait_until(cond, timeout: float = 1.0) -> None:  # noqa: ANN001
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0)


def make_client(connector: Connector, *, decrypt=None) -> KisWsClient:  # noqa: ANN001
    return KisWsClient(
        url="ws://ops.koreainvestment.com:31000",
        approval_key=APPROVAL,
        connect=connector,  # type: ignore[arg-type]
        sleep=FakeSleep(),
        decrypt=decrypt,
        now=lambda: NOW,
    )


# ----------------------------------------------------------------------
# 구독
# ----------------------------------------------------------------------
async def test_subscribe_sends_correct_frame() -> None:
    conn = FakeConnection([])
    client = make_client(Connector(conn))
    await client.connect()

    await client.subscribe("H0GSCNI9", "myhtsid")

    msg = conn.sent_json()[0]
    assert msg["header"]["approval_key"] == APPROVAL
    assert msg["header"]["tr_type"] == "1"
    assert msg["header"]["content-type"] == "utf-8"
    assert msg["body"]["input"] == {"tr_id": "H0GSCNI9", "tr_key": "myhtsid"}
    await client.close()


async def test_approval_key_can_be_async_provider() -> None:
    conn = FakeConnection([])

    async def provider() -> str:
        return "async-key"

    client = KisWsClient(
        url="ws://x",
        approval_key=provider,
        connect=Connector(conn),
        sleep=FakeSleep(),
        now=lambda: NOW,
    )
    await client.connect()
    await client.subscribe("H0GSCNI9", "id")
    assert conn.sent_json()[0]["header"]["approval_key"] == "async-key"
    await client.close()


# ----------------------------------------------------------------------
# 하트비트
# ----------------------------------------------------------------------
async def test_pingpong_is_echoed() -> None:
    ping = json.dumps({"header": {"tr_id": "PINGPONG"}, "body": {}})
    conn = FakeConnection([ping])
    client = make_client(Connector(conn))
    await client.connect()

    await wait_until(lambda: ping in conn.sent)
    await client.close()


# ----------------------------------------------------------------------
# 평문 데이터 프레임
# ----------------------------------------------------------------------
async def test_plain_data_frame_dispatched() -> None:
    frame = "0|HDFSCNT0|001|" + "^".join(["DNASAAPL", "AAPL", "4", "x", "y"])
    conn = FakeConnection([frame])
    client = make_client(Connector(conn))
    got: list = []

    async def handler(records, received_at):  # noqa: ANN001
        got.append((records, received_at))

    client.on_records("HDFSCNT0", handler)
    await client.connect()

    await wait_until(lambda: len(got) >= 1)
    records, received_at = got[0]
    assert records[0][:2] == ["DNASAAPL", "AAPL"]
    assert received_at == NOW
    await client.close()


async def test_unhandled_tr_id_is_dropped() -> None:
    conn = FakeConnection(["0|UNKNOWN0|001|a^b"])
    client = make_client(Connector(conn))
    await client.connect()
    # 핸들러 없음 → 크래시 없이 무시. (close 가 정상 동작하면 통과)
    await asyncio.sleep(0)
    await client.close()


# ----------------------------------------------------------------------
# 암호 프레임 (복호화 주입)
# ----------------------------------------------------------------------
async def test_encrypted_frame_decrypted_and_dispatched() -> None:
    key = "k" * 32
    iv = "i" * 16
    ack = json.dumps(
        {
            "header": {"tr_id": "H0GSCNI9", "encrypt": "Y"},
            "body": {"rt_cd": "0", "msg1": "OK", "output": {"key": key, "iv": iv}},
        }
    )
    ct_b64 = base64.b64encode(b"ciphertext-bytes").decode()
    frame = f"1|H0GSCNI9|001|{ct_b64}"
    conn = FakeConnection([ack, frame])

    seen = {}

    def fake_decrypt(k: bytes, i: bytes, ct: bytes) -> bytes:
        seen["k"], seen["i"], seen["ct"] = k, i, ct
        return b"F0^F1^F2"

    client = make_client(Connector(conn), decrypt=fake_decrypt)
    got: list = []

    async def handler(records, received_at):  # noqa: ANN001
        got.append(records)

    client.on_records("H0GSCNI9", handler)
    await client.connect()

    await wait_until(lambda: len(got) >= 1)
    assert got[0] == [["F0", "F1", "F2"]]
    # key/iv 는 ack 의 문자열을 바이트로, ct 는 base64 디코드해서 넘긴다.
    assert seen["k"] == key.encode()
    assert seen["i"] == iv.encode()
    assert seen["ct"] == b"ciphertext-bytes"
    await client.close()


async def test_encrypted_frame_without_key_is_skipped() -> None:
    # ack 없이 암호 프레임만 → key 없음 → 조용히 스킵(크래시 없음).
    conn = FakeConnection([f"1|H0GSCNI9|001|{base64.b64encode(b'x').decode()}"])
    client = make_client(Connector(conn), decrypt=lambda k, i, c: b"nope")
    got: list = []
    client.on_records("H0GSCNI9", lambda r, t: got.append(r) or _aw())  # type: ignore[arg-type,func-returns-value]
    await client.connect()
    await asyncio.sleep(0)
    assert got == []
    await client.close()


# ----------------------------------------------------------------------
# 재연결 · 구독 복구
# ----------------------------------------------------------------------
async def test_reconnect_restores_subscriptions() -> None:
    conn1 = FakeConnection([], block_when_drained=False)  # 즉시 끊김
    conn2 = FakeConnection([], block_when_drained=True)
    connector = Connector(conn1, conn2)
    client = make_client(connector)
    await client.connect()
    await client.subscribe("H0GSCNI9", "myid")

    await wait_until(lambda: len(connector.urls) >= 2)
    await wait_until(lambda: any(s.startswith("{") for s in conn2.sent))

    # 두 번째 연결에서 구독이 다시 나갔다.
    restored = conn2.sent_json()[0]
    assert restored["body"]["input"] == {"tr_id": "H0GSCNI9", "tr_key": "myid"}
    assert restored["header"]["tr_type"] == "1"
    await client.close()


async def test_reconnect_backs_off() -> None:
    conn1 = FakeConnection([], block_when_drained=False)
    conn2 = FakeConnection([], block_when_drained=True)
    sleeper = FakeSleep()
    client = KisWsClient(
        url="ws://x",
        approval_key=APPROVAL,
        connect=Connector(conn1, conn2),
        sleep=sleeper,
        now=lambda: NOW,
    )
    await client.connect()
    await wait_until(lambda: len(sleeper.delays) >= 1)
    assert sleeper.delays[0] == 1.0
    await client.close()


async def test_close_stops_reader_no_reconnect() -> None:
    conn = FakeConnection([], block_when_drained=True)
    connector = Connector(conn)
    client = make_client(connector)
    await client.connect()

    await client.close()
    await asyncio.sleep(0)
    assert conn.closed is True
    assert len(connector.urls) == 1


async def _aw() -> None:
    return None
