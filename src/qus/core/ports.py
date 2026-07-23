"""포트(Protocol) 정의.

**어댑터가 구현하고 core 가 소비하는 것은 전부 여기 있다.** 시그니처는
`docs/ARCHITECTURE.md` §4 와 일치해야 하며, 바꾸려면 문서를 먼저 고친다.

포트를 Protocol 로 두는 이유는 어댑터가 core 를 import 하지 않아도 되게 하기 위함이다.
상속으로 코드를 재사용하는 도메인 베이스 클래스(`Strategy`)만 ABC 를 쓴다 (D-003).
"""

from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol, runtime_checkable

from qus.core.models import Bar, Fill, Order, Position, Tick, Timeframe


@runtime_checkable
class MarketDataFeed(Protocol):
    """실시간 시세 소스.

    백테스트에서는 ReplayFeed 가 같은 인터페이스로 과거 틱을 흘린다.
    이 대칭이 깨지면 백테스트 결과를 신뢰할 수 없다 (ARCHITECTURE §8).
    """

    async def connect(self) -> None: ...

    async def subscribe(self, symbols: list[str]) -> None: ...

    async def unsubscribe(self, symbols: list[str]) -> None: ...

    def on_tick(self, handler: Callable[[Tick], Awaitable[None]]) -> None: ...

    async def close(self) -> None: ...

    @property
    def is_delayed(self) -> bool:
        """지연 시세면 True.

        LiveEngine 은 intraday 전략에서 True 면 실행을 거부한다.
        지연 시세로 분봉 매매를 하면 이미 지나간 가격에 주문하는 셈이다 (KIS_NOTES §3).
        """
        ...


@runtime_checkable
class BarSource(Protocol):
    """마감된 봉의 공급원.

    LiveEngine 은 이 포트만 알고, 봉이 틱 집계에서 나왔는지 벤더 REST 에서
    나왔는지 모른다 (D-008).

    - `TickAggregatedBarSource` (M1~H1): BarAggregator 경유
    - `ScheduledBarSource` (D1/W1): 폐장 후 벤더 일봉 조회
    """

    async def start(self, symbols: list[str], tf: Timeframe) -> None: ...

    def on_bar(self, handler: Callable[[Bar], Awaitable[None]]) -> None:
        """마감된 봉(`is_final=True`)만 전달된다. 진행 중인 봉은 발행하지 않는다."""
        ...

    async def close(self) -> None: ...


@runtime_checkable
class BrokerPort(Protocol):
    """주문 실행. SimBroker 와 KISBroker 가 같은 인터페이스를 만족한다."""

    async def submit(self, order: Order) -> Order: ...

    async def cancel(self, client_order_id: str) -> None: ...

    async def get_order(self, client_order_id: str) -> Order: ...

    async def open_orders(self) -> list[Order]: ...

    async def positions(self) -> list[Position]: ...

    async def cash(self) -> dict[str, Decimal]:
        """통화별 현금. 예: {"USD": ..., "KRW": ...}.

        USD/KRW 를 분리해 관리한다. 자동 환전은 비목표다 (SPEC §2).
        """
        ...

    def on_fill(self, handler: Callable[[Fill], Awaitable[None]]) -> None:
        """체결 통보 구독.

        REST 폴링으로 체결을 확인하지 않는다. 유량만 소모하고 정합성이 깨진다
        (KIS_NOTES §2).
        """
        ...


@runtime_checkable
class BarVendor(Protocol):
    """과거 봉을 주는 시세 벤더 (Stooq / Alpaca / Polygon ...).

    실시간 피드(`MarketDataFeed`)와는 다른 포트다. 이쪽은 "과거 구간을 달라"는
    배치 조회이고, 저쪽은 "지금부터 흘려달라"는 스트림이다.

    비동기인 이유: Phase 3 의 `ScheduledBarSource` 가 폐장 후 이 포트를 호출한다.
    지금 동기로 만들면 그때 전부 다시 쓰게 된다 (D-008).
    """

    @property
    def name(self) -> str:
        """저장 시 `source` 컬럼에 기록될 벤더 식별자. 예: "stooq", "alpaca".

        벤더가 여럿이므로 이게 없으면 나중에 "이 구간 데이터가 왜 이상하지"를
        추적할 수 없다 (D-009).
        """
        ...

    def supports(self, tf: Timeframe) -> bool:
        """이 벤더가 해당 타임프레임을 주는지. Stooq 는 일봉만 준다."""
        ...

    async def fetch(self, symbol: str, tf: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        """`[start, end)` 구간의 봉. **수정주가 기준**이며 ts 오름차순이다.

        구간에 데이터가 없으면 빈 리스트를 돌려준다(예외가 아니다).
        휴장일이나 상장 전 구간에 데이터가 없는 것은 정상이기 때문이다.
        """
        ...


@runtime_checkable
class BarRepository(Protocol):
    """봉 저장소. DuckDB + Parquet 구현이 이 뒤에 있다."""

    def load(self, symbol: str, tf: Timeframe, start: datetime, end: datetime) -> list[Bar]: ...

    def upsert(self, bars: Iterable[Bar], source: str) -> int:
        """봉을 저장하고 저장된 개수를 돌려준다.

        `source` 를 `Bar` 가 아니라 인자로 받는 이유: "이 봉을 어느 벤더에서 받았나"는
        도메인의 속성이 아니라 **이번 수집의 속성**이다. 한 번의 호출은 한 벤더에서 온다.
        `ingested_at` 은 저장소가 직접 기록한다 (SPEC §4.4).
        """
        ...

    def last_ts(self, symbol: str, tf: Timeframe) -> datetime | None:
        """마지막으로 저장된 봉의 시작 시각. 증분 수집의 기준점이다."""
        ...

    def resync_adjusted(self, symbol: str) -> int:
        """수정주가 재조정.

        분할·배당이 발생하면 과거 봉 전체의 수정주가가 바뀐다. 주 1회 실행한다 (D-008).
        """
        ...


@runtime_checkable
class StateStore(Protocol):
    """상태 영속화. 프로세스가 죽어도 포지션·미체결 주문을 복구할 수 있어야 한다 (SPEC N4)."""

    def save_snapshot(self, key: str, payload: dict[str, object]) -> None: ...

    def load_snapshot(self, key: str) -> dict[str, object] | None: ...

    def record_order(self, order: Order) -> None: ...

    def record_fill(self, fill: Fill) -> None: ...


@runtime_checkable
class IndicatorSet(Protocol):
    """기술적 지표.

    입력은 `Decimal`, 출력은 `float` 다. Decimal→float 변환은 **구현체 내부에서만**
    일어난다. core 가 float() 캐스팅을 하지 않게 하려는 시그니처다 (D-007).
    """

    def sma(self, values: Sequence[Decimal], period: int) -> list[float]: ...

    def ema(self, values: Sequence[Decimal], period: int) -> list[float]: ...

    def rsi(self, values: Sequence[Decimal], period: int) -> list[float]: ...

    def atr(
        self,
        high: Sequence[Decimal],
        low: Sequence[Decimal],
        close: Sequence[Decimal],
        period: int,
    ) -> list[float]: ...

    def macd(
        self, values: Sequence[Decimal], fast: int, slow: int, signal: int
    ) -> tuple[list[float], list[float], list[float]]: ...


@runtime_checkable
class MarketCalendar(Protocol):
    """미국 주식 거래 캘린더.

    휴장일·조기폐장·서머타임을 아는 **유일한 존재**다. `core/clock.py` 는
    캘린더 데이터를 갖지 않는다 (D-002).
    """

    def is_trading_day(self, day: date) -> bool: ...

    def session_bounds(self, day: date) -> tuple[datetime, datetime] | None:
        """해당 거래일의 (정규장 개장, 폐장) UTC. 휴장일이면 None.

        조기폐장일(추수감사절 다음날 등)은 단축된 폐장 시각을 반환한다.
        """
        ...

    def next_session_open(self, after: datetime) -> datetime: ...

    def previous_close(self, before: datetime) -> datetime: ...

    def sessions_between(self, start: date, end: date) -> list[date]: ...
