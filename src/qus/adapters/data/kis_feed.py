"""KisFeed — `MarketDataFeed` 포트의 KIS 웹소켓 구현 (Phase 4 진행순서 9).

KIS 실시간체결가(`HDFSCNT0`, §18-1)를 `Tick` 으로 흘린다. `KisWsClient`(전송)와
`codec.decode_price_tick`(파싱) 위에 얇게 얹혀, `TickAggregatedBarSource` 가 Alpaca 든
KIS 든 모르고 쓰게 한다(같은 포트).

## ★ 실전 전용 ★

`HDFSCNT0` 은 **모의투자 미지원**이다(§18-1). 따라서 페이퍼 단계(task 11)에서는
이 피드가 아니라 `AlpacaFeed` 를 쓴다. `KisFeed` 는 실전(Phase 5)에서만 경로에 들어가며,
그 전에 §20 의 두 가정(`LAST` 형식·틱 시각)을 실전 로그로 검증해야 한다.

## tr_key

구독키는 `D`+시장구분(`NAS/NYS/AMS`)+종목코드다(§18-1). 심볼→거래소 매핑은
`resolve_exchange` 로 주입받으며 출처는 `config/exchanges.yaml` 이다
(Phase 4-1 ④-a). **기본값은 없다** — 주입하지 않으면 구독 시 `ConfigError` 다.

## is_delayed

미국 무료 시세는 0분지연=실시간이라 기본 `False` (§21). 실제 시세 신청 상태 연동은
Phase 5 의 몫이므로 생성자 인자로 노출만 한다.
"""

from collections.abc import Awaitable, Callable
from datetime import datetime

import structlog

from qus.adapters.kis import codec
from qus.adapters.kis.ws import KisWsClient
from qus.core.errors import BrokerError, ConfigError, ValidationError
from qus.core.models import Tick

log = structlog.get_logger(__name__)

_TR_ID = "HDFSCNT0"
#: 무료(지연) 시세 프리픽스. 미국은 0분지연이라 사실상 실시간 (§18-1). 유료는 "R".
_FREE_PREFIX = "D"


#: 웹소켓 동시 등록 종목 수 기본 상한 (KIS_NOTES §3-3).
#: `.env` 의 `KIS_WS_MAX_SUBSCRIPTIONS` 와 같은 값이며, 배선부가 그 설정값을 넘긴다.
#: 무제한을 기본값으로 두지 않는 이유: KIS 에 실제 상한이 있고, 넘기면 조용히
#: 일부 종목의 틱이 오지 않는다.
_DEFAULT_MAX_SUBSCRIPTIONS = 15


def _require_exchange_resolver(symbol: str) -> codec.UsExchange:
    """`resolve_exchange` 미주입 시 **거부**. broker 와 같은 이유다 (Phase 4-1 ④-a)."""
    raise ConfigError(
        f"resolve_exchange 가 주입되지 않았다 (symbol={symbol!r}). "
        "qus.exchanges.load_exchange_resolver() 로 만들어 넘길 것"
    )


class KisFeed:
    """`MarketDataFeed` 구현 — KIS 실시간체결가."""

    def __init__(
        self,
        *,
        ws: KisWsClient,
        resolve_exchange: Callable[[str], codec.UsExchange] | None = None,
        delayed: bool = False,
        max_subscriptions: int = _DEFAULT_MAX_SUBSCRIPTIONS,
    ) -> None:
        self._ws = ws
        # 기본값 나스닥 금지 — broker 와 같은 이유다 (Phase 4-1 ④-a).
        self._exchange = resolve_exchange or _require_exchange_resolver
        self._delayed = delayed
        self._max_subscriptions = max_subscriptions
        self._handler: Callable[[Tick], Awaitable[None]] | None = None
        self._keys: dict[str, str] = {}  # symbol → tr_key

    def __repr__(self) -> str:
        return f"KisFeed(subscribed={sorted(self._keys)!r}, delayed={self._delayed})"

    # ------------------------------------------------------------------
    # MarketDataFeed 포트
    # ------------------------------------------------------------------
    def on_tick(self, handler: Callable[[Tick], Awaitable[None]]) -> None:
        self._handler = handler

    async def connect(self) -> None:
        self._ws.on_records(_TR_ID, self._on_records)
        await self._ws.connect()

    async def subscribe(self, symbols: list[str]) -> None:
        """구독 등록. **동시 구독 상한을 넘으면 하나도 등록하지 않고 거부한다** (④-c).

        KIS 는 웹소켓 동시 등록 종목 수에 상한이 있다 (KIS_NOTES §3-3). 넘겨서
        구독하면 어느 종목이 조용히 빠졌는지 알 수 없고, 그 종목은 **틱이 오지
        않아 봉이 만들어지지 않는다** — 전략이 그냥 신호를 안 낼 뿐이라 사고를
        눈치채기 어렵다. 그래서 넘치면 시끄럽게 실패한다.

        누적 검사다: 여러 번 나눠 불러도 합계가 상한을 넘으면 거부한다. 이미
        구독 중인 심볼은 다시 세지 않는다.
        """
        new = [s for s in symbols if s not in self._keys]
        total = len(self._keys) + len(new)
        if total > self._max_subscriptions:
            raise ConfigError(
                f"웹소켓 동시구독 상한 초과: {total} > {self._max_subscriptions} "
                f"(이미 {len(self._keys)}개 구독 중, 추가 요청 {len(new)}개). "
                "KIS_WS_MAX_SUBSCRIPTIONS 를 확인하거나 유니버스를 좁힐 것 (KIS_NOTES §3-3)"
            )

        for symbol in symbols:
            tr_key = self._tr_key(symbol)
            self._keys[symbol] = tr_key
            await self._ws.subscribe(_TR_ID, tr_key)

    async def unsubscribe(self, symbols: list[str]) -> None:
        for symbol in symbols:
            tr_key = self._keys.pop(symbol, None) or self._tr_key(symbol)
            await self._ws.unsubscribe(_TR_ID, tr_key)

    async def close(self) -> None:
        await self._ws.close()

    @property
    def is_delayed(self) -> bool:
        """미국 무료 시세는 실시간(0분지연)이라 기본 False (§21). Phase 5 에서 신청상태 연동."""
        return self._delayed

    # ------------------------------------------------------------------
    # 내부
    # ------------------------------------------------------------------
    def _tr_key(self, symbol: str) -> str:
        return f"{_FREE_PREFIX}{codec.feed_exchange_code(self._exchange(symbol))}{symbol}"

    async def _on_records(self, records: list[list[str]], received_at: datetime) -> None:
        handler = self._handler
        if handler is None:
            return
        for fields in records:
            try:
                tick = codec.decode_price_tick(fields, received_at=received_at)
            except (BrokerError, ValidationError, ArithmeticError) as exc:
                # 틱 하나가 망가져도 스트림을 죽이지 않는다(alpaca_feed 와 같은 규약).
                log.warning("dropped malformed kis tick", error=str(exc))
                continue
            await handler(tick)
