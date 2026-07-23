"""`MarketDataFeed` 포트의 재생 구현 — 과거 봉/틱을 실시간처럼 흘린다.

**이 어댑터가 존재하는 이유는 대칭성 테스트다** (ARCHITECTURE §8).
같은 과거 데이터를

- `BacktestEngine` 에는 `Bar` 로 직접 주입하고
- `LiveEngine` 에는 이 피드 → `BarAggregator` → `Bar` 경로로 흘려서

**거래 내역이 일치하는지** 검증한다. 그래서 이 클래스의 최우선 요구는 속도도
편의성도 아니고 **결정성(determinism)** 이다. 같은 입력이면 틱의 값·순서·시각이
매번 완전히 같아야 한다. 한 번이라도 흔들리면 대칭성 테스트는 "가끔 통과하는
테스트"가 되고, 그건 없는 것보다 나쁘다.

---

## 봉 → 틱 변환 순서 (OHLC 재구성 규약)

봉 하나는 네 개의 가격만 남기고 장중 경로를 버린다. 그 경로를 되살릴 방법은
없으므로 **가정을 하나 정해서 고정**한다. 이 어댑터의 규약은 다음과 같다.

| 봉 방향 | 틱 순서 |
|---|---|
| 상승봉 (`close >= open`) | **O → L → H → C** |
| 하락봉 (`close < open`)  | **O → H → L → C** |

**왜 방향에 따라 나누는가**: 봉의 방향은 "가격이 결국 어디로 갔는가"를 알려준다.
상승으로 끝난 봉에서 고가를 먼저 찍고 저가로 내려갔다가 다시 종가까지 올라오는
경로는, 저가를 먼저 찍고 고가로 올라간 뒤 종가로 내려오는 경로보다 **총 이동
거리가 길다.** OHLC 와 모순되지 않는 경로 중 가장 짧은 것을 고르는 것이
(MetaTrader 의 control-point 재구성과 같은) 업계 표준 가정이며, 임의의 고정
순서보다 실제 장중 경로에 가깝다.

**왜 이게 중요한가**: 고가와 저가 중 어느 쪽을 먼저 흘리느냐에 따라 장중 체결이
갈린다. 롱 포지션에 손절(저가 쪽)과 익절(고가 쪽)이 동시에 걸려 있으면, 같은 봉
안에서 **먼저 도달한 쪽이 체결된다.** 위 규약은 상승봉에서 손절을 먼저 태우므로
롱 관점에서 보수적이다. 반대 순서를 쓰면 백테스트 성과가 낙관적으로 부풀고,
그 낙관은 실전에서 정확히 반대로 돌아온다.

단조(모노톤) 봉이라 O·H·L·C 중 값이 겹쳐도 **틱은 항상 4개를 만든다.** 봉당 틱
개수가 데이터에 따라 달라지면 재생 길이가 데이터 의존이 되어 디버깅이 어려워진다.

## 틱 시각

봉 구간 `[bar.ts, bar.ts + tf.seconds())` 을 4등분해 `i * span / 4` 지점에 놓는다
(마이크로초 정수 연산이라 부동소수 오차가 없다). 첫 틱은 봉 시작 시각과 같고,
마지막 틱은 봉 구간 안에 머문다 — **다음 봉으로 넘어가지 않는다.** 넘어가면
`BarAggregator` 가 종가를 다음 봉에 넣어 한 봉씩 어긋난다.

## 속도

기본은 `speed=0.0`, 즉 **지연 없음**이다. 테스트가 빨라야 하기 때문이고, 대칭성
테스트에서 실제 시간은 아무 의미가 없다. `speed > 0` 은 데모·수동 관찰용이며
틱 간 실제 간격을 `speed` 로 나눈 만큼 대기한다.
"""

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import timedelta
from decimal import Decimal

import structlog

from qus.core.errors import ConfigError, EngineError
from qus.core.models import Bar, Tick

logger = structlog.get_logger(__name__)

#: 봉 하나가 만드는 틱 개수. 값이 겹쳐도 줄이지 않는다(위 docstring 참고).
TICKS_PER_BAR = 4

_TICKS = Decimal(TICKS_PER_BAR)


def bar_to_ticks(bar: Bar) -> list[Tick]:
    """봉 하나를 4개의 틱으로 편다. 순서 규약은 모듈 docstring 참고.

    거래량은 앞 3틱에 `volume // 4` 씩 주고 **나머지를 마지막 틱**에 몰아준다.
    이렇게 하면 나눠떨어지지 않는 거래량에서도 4틱의 합이 봉 거래량과 정확히
    같다. 합이 어긋나면 집계된 봉의 거래량이 원본과 달라지고, 그 순간
    대칭성 테스트가 깨진다.
    """
    span_us = bar.tf.seconds() * 1_000_000
    prices = (
        (bar.open, bar.low, bar.high, bar.close)
        if bar.close >= bar.open
        else (bar.open, bar.high, bar.low, bar.close)
    )

    unit = bar.volume // _TICKS
    sizes = [unit, unit, unit, bar.volume - unit * 3]

    return [
        Tick(
            symbol=bar.symbol,
            # 정수 나눗셈이라 같은 봉이면 항상 같은 시각이 나온다.
            ts=bar.ts + timedelta(microseconds=(index * span_us) // TICKS_PER_BAR),
            price=price,
            size=size,
        )
        for index, (price, size) in enumerate(zip(prices, sizes, strict=True))
    ]


class ReplayFeed:
    """과거 데이터를 `MarketDataFeed` 인터페이스로 재생한다.

    라이브 피드(Alpaca/KIS)와 달리 **재생을 누가 돌리는지가 명시적**이다.
    `connect()` 는 연결 상태만 만들고, 실제 재생은 `run()` 을 await 할 때 일어난다.
    `connect()` 가 곧바로 백그라운드 재생을 시작하면 `subscribe()` 가 늦어질 때
    앞부분 틱이 조용히 사라진다 — 재생 데이터에서 그건 데이터 손실이지
    "놓친 실시간 틱"이 아니다.

    사용 순서: `on_tick()` → `connect()` → `subscribe()` → `run()` → `close()`.
    """

    def __init__(
        self,
        *,
        bars: Iterable[Bar] = (),
        ticks: Iterable[Tick] = (),
        speed: float = 0.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """`bars` 는 틱으로 펴서, `ticks` 는 그대로 재생 스트림에 넣는다.

        둘 다 주면 시각 기준으로 병합하되 **안정 정렬**이라 같은 시각에서는
        봉에서 나온 틱이 먼저 온다. 정렬 규칙까지 고정해야 재생이 결정적이다.

        `sleep` 을 주입받는 이유는 테스트가 실제로 기다리지 않기 위해서다.
        """
        if speed < 0:
            raise ConfigError(f"ReplayFeed speed must be >= 0 (0 means no delay): {speed}")

        self._speed = speed
        self._sleep = sleep
        self._stream: tuple[Tick, ...] = _merge(bars, ticks)
        self._handler: Callable[[Tick], Awaitable[None]] | None = None
        self._subscribed: set[str] = set()
        self._connected = False
        self._closed = False

    # ------------------------------------------------------------------
    # MarketDataFeed 포트
    # ------------------------------------------------------------------
    async def connect(self) -> None:
        if self._closed:
            raise EngineError("ReplayFeed is closed and cannot be reconnected")
        self._connected = True
        logger.debug("replay feed connected", ticks=len(self._stream), speed=self._speed)

    async def subscribe(self, symbols: list[str]) -> None:
        self._subscribed.update(_normalize(s) for s in symbols)

    async def unsubscribe(self, symbols: list[str]) -> None:
        self._subscribed.difference_update(_normalize(s) for s in symbols)

    def on_tick(self, handler: Callable[[Tick], Awaitable[None]]) -> None:
        self._handler = handler

    async def close(self) -> None:
        """재생을 중단한다. 진행 중인 `run()` 은 다음 틱을 넘기지 않고 빠져나온다."""
        self._closed = True
        self._connected = False

    @property
    def is_delayed(self) -> bool:
        """항상 `True`.

        과거 데이터라 정의상 실시간이 아니다. `LiveEngine` 은 지연 시세에서
        intraday 전략을 거부하므로(포트 docstring), 이 피드로 분봉 전략을 돌리려면
        엔진이 리플레이 모드임을 명시적으로 알아야 한다. 여기서 `False` 를
        돌려주는 것으로 그 검사를 우회하지 않는다 — 그 검사는 실전 계좌를
        지키는 장치이고, 테스트 편의를 위해 무력화할 대상이 아니다.
        """
        return True

    # ------------------------------------------------------------------
    # 재생
    # ------------------------------------------------------------------
    @property
    def stream(self) -> tuple[Tick, ...]:
        """재생될 틱 전체. 검증·디버깅용이며 재생 여부와 무관하게 고정이다."""
        return self._stream

    async def run(self) -> int:
        """스트림 전체를 핸들러로 흘리고 **전달한 틱 수**를 돌려준다.

        같은 인스턴스를 다시 `run()` 하면 스트림 처음부터 다시 흐른다. 스트림은
        생성자에서 고정되므로 몇 번을 돌려도 순서가 같다.
        """
        if self._closed:
            # 닫힌 피드는 조용히 0 틱을 낸다. "연결한 적 없음"과 달리 이건
            # 정상적인 종료 상태이므로 예외가 아니다.
            return 0
        if not self._connected:
            raise EngineError("ReplayFeed.run() called before connect()")
        handler = self._handler
        if handler is None:
            raise ConfigError("ReplayFeed.run() called before on_tick() registered a handler")

        delivered = 0
        previous = None
        for tick in self._stream:
            if self._closed:
                break
            if _normalize(tick.symbol) not in self._subscribed:
                # 구독하지 않은 심볼은 대기 계산에도 넣지 않는다. 구독 목록이
                # 재생 속도를 바꾸면 안 된다.
                continue
            await self._pace(previous, tick)
            previous = tick
            # 대기 중에 close() 가 걸렸을 수 있다. 닫힌 피드는 틱을 내보내지 않는다.
            if self._closed:
                break
            await handler(tick)
            delivered += 1

        logger.debug("replay finished", delivered=delivered, closed=self._closed)
        return delivered

    async def _pace(self, previous: Tick | None, current: Tick) -> None:
        """`speed` 에 맞춰 대기한다. `speed=0` 이면 아무것도 하지 않는다."""
        if self._speed <= 0 or previous is None:
            return
        gap = (current.ts - previous.ts).total_seconds() / self._speed
        if gap > 0:
            await self._sleep(gap)


def _normalize(symbol: str) -> str:
    """심볼 비교 표기. 구독/틱 양쪽을 같은 함수로 통과시킨다."""
    return symbol.strip().upper()


def _merge(bars: Iterable[Bar], ticks: Iterable[Tick]) -> tuple[Tick, ...]:
    """봉에서 편 틱과 원본 틱을 시각 기준으로 병합한다(안정 정렬)."""
    expanded: list[Tick] = []
    for bar in bars:
        expanded.extend(bar_to_ticks(bar))
    merged: Sequence[Tick] = [*expanded, *ticks]
    return tuple(sorted(merged, key=lambda tick: tick.ts))
