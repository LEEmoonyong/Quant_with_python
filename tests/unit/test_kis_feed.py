"""KisFeed 테스트 (Phase 4 진행순서 9).

실제 `KisWsClient` 에 가짜 연결(FakeConnection)을 물려 통합 검증한다:
HDFSCNT0 프레임 → codec 파싱 → Tick 디스패치, 그리고 tr_key(`D`+시장구분+심볼)·is_delayed.
"""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

from qus.adapters.data.kis_feed import KisFeed
from qus.adapters.kis.ws import KisWsClient
from qus.core.models import Tick

NOW = datetime(2026, 7, 24, 18, 0, tzinfo=UTC)


class FakeConnection:
    def __init__(self, inbound: list[str]) -> None:
        self._inbound = list(inbound)
        self.sent: list[str] = []
        self.closed = False
        self._unblock = asyncio.Event()

    def __aiter__(self) -> "FakeConnection":
        return self

    async def __anext__(self) -> str:
        if self._inbound:
            return self._inbound.pop(0)
        if not self.closed:
            await self._unblock.wait()
        raise StopAsyncIteration

    async def send(self, message: str) -> None:
        self.sent.append(message)

    async def close(self) -> None:
        self.closed = True
        self._unblock.set()


def tick_frame(symbol: str = "AAPL", last: str = "245.0100", evol: str = "100") -> str:
    f = [""] * 26
    f[1], f[6], f[7], f[11], f[19] = symbol, "260724", "230530", last, evol
    return "0|HDFSCNT0|001|" + "^".join(f)


def make_feed(conn: FakeConnection, *, delayed: bool = False) -> KisFeed:
    async def connector(url: str) -> FakeConnection:
        return conn

    ws = KisWsClient(
        url="ws://ops.koreainvestment.com:31000",
        approval_key="key",
        connect=connector,  # type: ignore[arg-type]
        sleep=lambda s: asyncio.sleep(0),
        now=lambda: NOW,
    )
    return KisFeed(ws=ws, delayed=delayed)


async def wait_until(cond, timeout: float = 1.0) -> None:  # noqa: ANN001
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0)


async def test_tick_frame_becomes_tick() -> None:
    conn = FakeConnection([tick_frame()])
    feed = make_feed(conn)
    ticks: list[Tick] = []
    feed.on_tick(lambda t: ticks.append(t) or _aw())  # type: ignore[arg-type,func-returns-value]
    await feed.connect()
    await feed.subscribe(["AAPL"])

    await wait_until(lambda: len(ticks) >= 1)
    assert ticks[0].symbol == "AAPL"
    assert ticks[0].price == Decimal("245.0100")
    await feed.close()


async def test_subscribe_builds_feed_tr_key() -> None:
    conn = FakeConnection([])
    feed = make_feed(conn)
    await feed.connect()
    await feed.subscribe(["AAPL"])

    import json

    sub = next(json.loads(s) for s in conn.sent if s.startswith("{"))
    # 무료(D) + 나스닥(NAS) + 심볼.
    assert sub["body"]["input"] == {"tr_id": "HDFSCNT0", "tr_key": "DNASAAPL"}
    await feed.close()


async def test_is_delayed_default_false() -> None:
    feed = make_feed(FakeConnection([]))
    assert feed.is_delayed is False


async def test_is_delayed_when_flagged() -> None:
    feed = make_feed(FakeConnection([]), delayed=True)
    assert feed.is_delayed is True


async def test_malformed_tick_dropped_not_fatal() -> None:
    # 필드 부족 프레임 → 드롭. 뒤이은 정상 틱은 처리된다.
    conn = FakeConnection(["0|HDFSCNT0|001|a^b^c", tick_frame(symbol="MSFT")])
    feed = make_feed(conn)
    ticks: list[Tick] = []
    feed.on_tick(lambda t: ticks.append(t) or _aw())  # type: ignore[arg-type,func-returns-value]
    await feed.connect()
    await feed.subscribe(["MSFT"])

    await wait_until(lambda: len(ticks) >= 1)
    assert ticks[0].symbol == "MSFT"
    await feed.close()


async def _aw() -> None:
    return None
