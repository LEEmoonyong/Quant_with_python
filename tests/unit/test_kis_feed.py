"""KisFeed 테스트 (Phase 4 진행순서 9).

실제 `KisWsClient` 에 가짜 연결(FakeConnection)을 물려 통합 검증한다:
HDFSCNT0 프레임 → codec 파싱 → Tick 디스패치, 그리고 tr_key(`D`+시장구분+심볼)·is_delayed.
"""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from qus.adapters.data.kis_feed import KisFeed
from qus.adapters.kis import codec
from qus.adapters.kis.ws import KisWsClient
from qus.core.errors import ConfigError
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


def make_feed(
    conn: FakeConnection, *, delayed: bool = False, max_subscriptions: int = 15
) -> KisFeed:
    async def connector(url: str) -> FakeConnection:
        return conn

    ws = KisWsClient(
        url="ws://ops.koreainvestment.com:31000",
        approval_key="key",
        connect=connector,  # type: ignore[arg-type]
        sleep=lambda s: asyncio.sleep(0),
        now=lambda: NOW,
    )
    # 기본값 나스닥이 없어졌으므로 명시 주입한다 (Phase 4-1 ④-a).
    return KisFeed(
        ws=ws,
        delayed=delayed,
        resolve_exchange=lambda _symbol: codec.UsExchange.NASDAQ,
        max_subscriptions=max_subscriptions,
    )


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


async def test_resolve_exchange_를_안_주면_거부한다():
    """★ 기본값 나스닥으로 되돌아가지 않게 막는 가드 (Phase 4-1 ④-a).

    예전에는 미주입 시 모든 심볼을 NASDAQ 으로 봤다. NYSE 종목 구독이 조용히
    틀린 거래소코드로 나가므로 지금은 거부한다.
    """
    ws = KisWsClient(url="ws://x", approval_key="k")
    feed = KisFeed(ws=ws)  # resolve_exchange 없음
    with pytest.raises(ConfigError, match="resolve_exchange"):
        await feed.subscribe(["AAPL"])


async def test_구독_상한을_넘으면_거부한다():
    """★ KIS 웹소켓 동시등록 상한 강제 (Phase 4-1 ④-c, KIS_NOTES §3-3).

    넘겨서 구독하면 어느 종목이 빠졌는지 모르고, 그 종목은 틱이 안 와서 봉이
    안 만들어진다 — 전략이 신호를 안 낼 뿐이라 눈치채기 어렵다.
    """
    conn = FakeConnection([])
    feed = make_feed(conn, max_subscriptions=2)
    await feed.connect()
    with pytest.raises(ConfigError, match="상한 초과"):
        await feed.subscribe(["AAPL", "MSFT", "NVDA"])
    await feed.close()


async def test_구독_상한은_누적으로_센다():
    """나눠 불러도 합계가 상한을 넘으면 거부한다."""
    conn = FakeConnection([])
    feed = make_feed(conn, max_subscriptions=2)
    await feed.connect()
    await feed.subscribe(["AAPL", "MSFT"])
    with pytest.raises(ConfigError, match="상한 초과"):
        await feed.subscribe(["NVDA"])
    await feed.close()


async def test_이미_구독한_심볼은_다시_세지_않는다():
    """재구독(재연결 복구)이 상한에 걸리면 안 된다."""
    conn = FakeConnection([])
    feed = make_feed(conn, max_subscriptions=2)
    await feed.connect()
    await feed.subscribe(["AAPL", "MSFT"])
    # 같은 두 종목을 다시 요청 — 새로 추가되는 것이 없으므로 통과해야 한다.
    await feed.subscribe(["AAPL", "MSFT"])
    await feed.close()


async def _aw() -> None:
    return None
