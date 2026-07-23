"""AlpacaFeed 테스트 (Phase 4 진행순서 2, MarketDataFeed 포트).

**네트워크가 없다.** 웹소켓 연결을 가짜(`FakeConnection`)로 주입해 스크립트된
메시지를 흘리고, `sleep` 도 가짜라 재연결 백오프가 실제로 기다리지 않는다.

지키는 것:
- 가격·수량은 절대 float 를 거치지 않는다 (D-007). JSON 파싱 시점에 Decimal.
- 시각은 UTC tz-aware. Alpaca 의 나노초 RFC-3339 를 마이크로초로 안전히 자른다.
- 앱키·시크릿은 로그·예외·repr 어디에도 실리지 않는다 (CLAUDE.md 규칙 8).
- 연결이 끊기면 재연결하고 구독을 복구한다.
"""

import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from qus.adapters.data.alpaca_feed import AlpacaFeed
from qus.core.errors import AuthError, ValidationError
from qus.core.models import Tick

KEY = "AKTESTKEY"
SECRET = "s3cr3t-should-never-appear"


def batch(*objs: dict) -> str:
    """Alpaca 는 메시지를 JSON 배열(배치)로 보낸다."""
    return json.dumps(list(objs))


TRADE_AAPL = {"T": "t", "S": "AAPL", "p": 189.52, "s": 100, "t": "2024-03-01T14:30:00.123456789Z"}
TRADE_MSFT = {"T": "t", "S": "MSFT", "p": 402.10, "s": 50, "t": "2024-03-01T14:30:01Z"}
CONNECTED = {"T": "success", "msg": "connected"}
AUTHED = {"T": "success", "msg": "authenticated"}


def sub_ack(*symbols: str) -> dict:
    return {"T": "subscription", "trades": list(symbols)}


class FakeConnection:
    """스크립트된 인바운드 메시지를 async 이터레이션으로 흘리는 가짜 웹소켓.

    `block_when_drained=True` 면 메시지 소진 후 `close()` 까지 park 한다
    (실제 피드가 다음 메시지를 기다리는 상태). `False` 면 즉시 이터레이션이
    끝나 **연결 종료**를 흉내 낸다(재연결 트리거).
    """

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

    def sent_actions(self) -> list[dict]:
        return [json.loads(s) for s in self.sent]


class Connector:
    """`connect(url)` 호출마다 미리 준비한 연결을 순서대로 내준다."""

    def __init__(self, *conns: FakeConnection) -> None:
        self._conns = list(conns)
        self.urls: list[str] = []

    async def __call__(self, url: str) -> FakeConnection:
        self.urls.append(url)
        if not self._conns:
            raise AssertionError("connector 가 예상보다 많이 호출됐다")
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


def make_feed(connector: Connector, **kw: object) -> tuple[AlpacaFeed, list[Tick]]:
    ticks: list[Tick] = []

    async def handler(tick: Tick) -> None:
        ticks.append(tick)

    feed = AlpacaFeed(
        KEY,
        SECRET,
        feed="iex",
        connect=connector,  # type: ignore[arg-type]
        sleep=FakeSleep(),
        **kw,  # type: ignore[arg-type]
    )
    feed.on_tick(handler)
    return feed, ticks


# ----------------------------------------------------------------------
# 연결·인증
# ----------------------------------------------------------------------
async def test_connect_authenticates() -> None:
    conn = FakeConnection([batch(CONNECTED), batch(AUTHED)])
    feed, _ = make_feed(Connector(conn))

    await feed.connect()

    actions = conn.sent_actions()
    assert actions == [{"action": "auth", "key": KEY, "secret": SECRET}]
    await feed.close()


async def test_connect_uses_correct_url_for_feed() -> None:
    conn = FakeConnection([batch(CONNECTED), batch(AUTHED)])
    connector = Connector(conn)
    feed, _ = make_feed(connector)

    await feed.connect()

    assert connector.urls == ["wss://stream.data.alpaca.markets/v2/iex"]
    await feed.close()


async def test_sip_feed_url() -> None:
    conn = FakeConnection([batch(CONNECTED), batch(AUTHED)])
    connector = Connector(conn)
    ticks: list[Tick] = []
    feed = AlpacaFeed(KEY, SECRET, feed="sip", connect=connector, sleep=FakeSleep())  # type: ignore[arg-type]
    feed.on_tick(lambda t: ticks.append(t) or asyncio.sleep(0))  # type: ignore[arg-type,func-returns-value]

    await feed.connect()

    assert connector.urls == ["wss://stream.data.alpaca.markets/v2/sip"]
    await feed.close()


async def test_auth_failure_raises_autherror() -> None:
    conn = FakeConnection(
        [batch(CONNECTED), batch({"T": "error", "code": 402, "msg": "auth failed"})]
    )
    feed, _ = make_feed(Connector(conn))

    with pytest.raises(AuthError):
        await feed.connect()
    await feed.close()


async def test_autherror_does_not_leak_secret() -> None:
    conn = FakeConnection([batch(CONNECTED), batch({"T": "error", "code": 402, "msg": "denied"})])
    feed, _ = make_feed(Connector(conn))

    with pytest.raises(AuthError) as exc:
        await feed.connect()
    assert SECRET not in str(exc.value)
    assert KEY not in str(exc.value)
    await feed.close()


async def test_repr_does_not_leak_credentials() -> None:
    feed, _ = make_feed(Connector(FakeConnection([])))
    assert SECRET not in repr(feed)
    assert KEY not in repr(feed)


# ----------------------------------------------------------------------
# 구독
# ----------------------------------------------------------------------
async def test_subscribe_sends_trades_action() -> None:
    conn = FakeConnection([batch(CONNECTED), batch(AUTHED)])
    feed, _ = make_feed(Connector(conn))
    await feed.connect()

    await feed.subscribe(["AAPL", "MSFT"])

    assert {"action": "subscribe", "trades": ["AAPL", "MSFT"]} in conn.sent_actions()
    await feed.close()


async def test_unsubscribe_sends_unsubscribe_action() -> None:
    conn = FakeConnection([batch(CONNECTED), batch(AUTHED)])
    feed, _ = make_feed(Connector(conn))
    await feed.connect()
    await feed.subscribe(["AAPL"])

    await feed.unsubscribe(["AAPL"])

    assert {"action": "unsubscribe", "trades": ["AAPL"]} in conn.sent_actions()
    await feed.close()


# ----------------------------------------------------------------------
# 틱 변환
# ----------------------------------------------------------------------
async def test_trade_message_becomes_tick() -> None:
    conn = FakeConnection([batch(CONNECTED), batch(AUTHED), batch(sub_ack("AAPL"), TRADE_AAPL)])
    feed, ticks = make_feed(Connector(conn))
    await feed.connect()
    await feed.subscribe(["AAPL"])

    await wait_until(lambda: len(ticks) >= 1)

    tick = ticks[0]
    assert tick.symbol == "AAPL"
    assert tick.price == Decimal("189.52")
    assert tick.size == Decimal("100")
    assert tick.ts == datetime(2024, 3, 1, 14, 30, 0, 123456, tzinfo=UTC)
    await feed.close()


async def test_price_is_decimal_not_float() -> None:
    conn = FakeConnection([batch(CONNECTED), batch(AUTHED), batch(TRADE_AAPL)])
    feed, ticks = make_feed(Connector(conn))
    await feed.connect()
    await feed.subscribe(["AAPL"])

    await wait_until(lambda: len(ticks) >= 1)

    assert isinstance(ticks[0].price, Decimal)
    assert isinstance(ticks[0].size, Decimal)
    # 이진 부동소수를 거쳤다면 189.52 는 189.5200000...01 이 된다.
    assert str(ticks[0].price) == "189.52"
    await feed.close()


async def test_timestamp_without_fraction() -> None:
    conn = FakeConnection([batch(CONNECTED), batch(AUTHED), batch(TRADE_MSFT)])
    feed, ticks = make_feed(Connector(conn))
    await feed.connect()
    await feed.subscribe(["MSFT"])

    await wait_until(lambda: len(ticks) >= 1)

    assert ticks[0].ts == datetime(2024, 3, 1, 14, 30, 1, tzinfo=UTC)
    await feed.close()


async def test_only_subscribed_symbols_dispatched() -> None:
    """구독하지 않은 심볼 틱은 흘리지 않는다(해지 후 도착한 잔여 틱 방어)."""
    conn = FakeConnection([batch(CONNECTED), batch(AUTHED), batch(TRADE_AAPL, TRADE_MSFT)])
    feed, ticks = make_feed(Connector(conn))
    await feed.connect()
    await feed.subscribe(["AAPL"])  # MSFT 는 구독 안 함

    await wait_until(lambda: len(ticks) >= 1)
    await asyncio.sleep(0)

    assert [t.symbol for t in ticks] == ["AAPL"]
    await feed.close()


async def test_malformed_trade_raises_validationerror_is_isolated() -> None:
    """망가진 틱 하나가 스트림 전체를 죽이지 않는다 — 로그하고 다음으로 간다."""
    bad = {"T": "t", "S": "AAPL", "p": 189.52, "s": 100}  # 't'(시각) 누락
    conn = FakeConnection([batch(CONNECTED), batch(AUTHED), batch(bad, TRADE_AAPL)])
    feed, ticks = make_feed(Connector(conn))
    await feed.connect()
    await feed.subscribe(["AAPL"])

    await wait_until(lambda: len(ticks) >= 1)

    assert ticks[0].price == Decimal("189.52")  # 뒤 틱은 정상 처리됐다
    await feed.close()


# ----------------------------------------------------------------------
# 지연 여부
# ----------------------------------------------------------------------
async def test_is_delayed_false_for_realtime_iex() -> None:
    feed, _ = make_feed(Connector(FakeConnection([])))
    assert feed.is_delayed is False


# ----------------------------------------------------------------------
# 재연결·구독복구
# ----------------------------------------------------------------------
async def test_reconnects_and_restores_subscription() -> None:
    conn1 = FakeConnection(
        [batch(CONNECTED), batch(AUTHED), batch(sub_ack("AAPL"), TRADE_AAPL)],
        block_when_drained=False,  # 소진 즉시 끊김 → 재연결 트리거
    )
    trade_aapl2 = {**TRADE_AAPL, "p": 190.01}
    conn2 = FakeConnection(
        [batch(CONNECTED), batch(AUTHED), batch(sub_ack("AAPL"), trade_aapl2)],
        block_when_drained=True,
    )
    connector = Connector(conn1, conn2)
    feed, ticks = make_feed(connector)
    await feed.connect()
    await feed.subscribe(["AAPL"])

    await wait_until(lambda: len(ticks) >= 2)

    # 두 번째 연결에서 auth + 구독복구가 다시 나갔다.
    actions2 = conn2.sent_actions()
    assert {"action": "auth", "key": KEY, "secret": SECRET} in actions2
    assert {"action": "subscribe", "trades": ["AAPL"]} in actions2
    assert len(connector.urls) == 2
    await feed.close()


async def test_reconnect_backs_off() -> None:
    conn1 = FakeConnection([batch(CONNECTED), batch(AUTHED)], block_when_drained=False)
    conn2 = FakeConnection([batch(CONNECTED), batch(AUTHED)], block_when_drained=True)
    connector = Connector(conn1, conn2)
    sleeper = FakeSleep()
    ticks: list[Tick] = []

    async def handler(tick: Tick) -> None:
        ticks.append(tick)

    feed = AlpacaFeed(KEY, SECRET, feed="iex", connect=connector, sleep=sleeper)  # type: ignore[arg-type]
    feed.on_tick(handler)
    await feed.connect()

    await wait_until(lambda: len(connector.urls) >= 2)

    assert sleeper.delays  # 재연결 전에 최소 한 번 백오프했다
    await feed.close()


# ----------------------------------------------------------------------
# 종료
# ----------------------------------------------------------------------
async def test_close_stops_reader_no_reconnect() -> None:
    conn = FakeConnection([batch(CONNECTED), batch(AUTHED)], block_when_drained=True)
    connector = Connector(conn)
    feed, _ = make_feed(connector)
    await feed.connect()

    await feed.close()
    await asyncio.sleep(0)

    assert conn.closed is True
    assert len(connector.urls) == 1  # 재연결 시도 없음


async def test_close_is_idempotent() -> None:
    conn = FakeConnection([batch(CONNECTED), batch(AUTHED)])
    feed, _ = make_feed(Connector(conn))
    await feed.connect()

    await feed.close()
    await feed.close()  # 두 번째도 조용히 통과


async def test_subscribe_before_connect_raises() -> None:
    feed, _ = make_feed(Connector(FakeConnection([])))
    with pytest.raises(ValidationError):
        await feed.subscribe(["AAPL"])
