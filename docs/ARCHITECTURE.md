# ARCHITECTURE.md — 구조와 인터페이스

> 새 모듈·클래스를 만들기 전에 **이 문서를 먼저 읽고, 여기 정의된 포트에 맞춘다.**
> 여기 없는 새 포트가 필요하면 문서에 시그니처를 추가한 뒤 구현한다.

---

## 1. 아키텍처 원칙 — 육각형(Ports & Adapters)

핵심 명제: **전략은 자기가 백테스트 중인지 실전 중인지 몰라야 한다.**

```mermaid
graph TB
    subgraph CORE["src/qus/core (순수 도메인 · 표준라이브러리+numpy만)"]
        S[Strategy]
        P[Portfolio]
        R[RiskManager]
        M[Models: Bar/Tick/Order/Fill/Position]
        AGG[BarAggregator]
    end

    subgraph PORTS["src/qus/core/ports (Protocol 정의만)"]
        PD[MarketDataFeed]
        PB[BrokerPort]
        PS[BarRepository]
        PST[StateStore]
        PI[IndicatorSet]
        PC[MarketCalendar]
        PBS[BarSource]
    end

    subgraph ENGINE["src/engine"]
        BT[BacktestEngine]
        LV[LiveEngine]
    end

    subgraph ADAPTERS["src/qus/adapters (외부 세계)"]
        A1[AlpacaFeed]
        A2[KISFeed]
        A3[ReplayFeed]
        B1[SimBroker]
        B2[KISBroker]
        D1[DuckDBBarRepository]
        D2[SqliteStateStore]
        I1[NumpyIndicators / TalibIndicators]
        C1[PmcCalendar]
        S1[TickAggregatedBarSource]
        S2[ScheduledBarSource]
    end

    S --> M
    P --> M
    R --> M
    AGG --> M
    ENGINE --> CORE
    ENGINE --> PORTS
    A1 -.implements.-> PD
    A2 -.implements.-> PD
    A3 -.implements.-> PD
    B1 -.implements.-> PB
    B2 -.implements.-> PB
    D1 -.implements.-> PS
    D2 -.implements.-> PST
    I1 -.implements.-> PI
    C1 -.implements.-> PC
    S1 -.implements.-> PBS
    S2 -.implements.-> PBS

    style CORE fill:#0f766e,color:#fff
    style PORTS fill:#0369a1,color:#fff
    style ADAPTERS fill:#7c2d12,color:#fff
```

의존성 방향은 **항상 바깥 → 안쪽**. `core`가 `adapters`를 아는 순간 설계가 무너진 것이다.

---

## 2. 디렉터리 구조

```
quant-us/
├── CLAUDE.md
├── pyproject.toml
├── .env.example
├── config/
│   ├── settings.example.yaml
│   └── strategies/            # 전략별 파라미터 YAML
├── docs/
│   ├── DECISIONS.md  SPEC.md  ARCHITECTURE.md  ROADMAP.md  KIS_NOTES.md  KICKOFF.md
├── src/qus/
│   ├── config.py              # pydantic-settings. core 바깥. 여기서만 pydantic을 안다 (D-005)
│   ├── core/                  # 표준 라이브러리 + numpy + core 하위 모듈만 (D-001)
│   │   ├── models.py          # Bar, Tick, Order, Fill, Position, Signal, Timeframe
│   │   ├── errors.py
│   │   ├── ports.py           # Protocol 전부 여기 (MarketCalendar, BarSource 포함)
│   │   ├── aggregator.py      # BarAggregator
│   │   ├── portfolio.py
│   │   ├── risk.py            # RiskLimits(frozen dataclass) + RiskManager
│   │   ├── sizing.py
│   │   ├── clock.py           # 순수 시간 계산만. 캘린더 데이터 없음 (D-002)
│   │   └── strategy/
│   │       ├── base.py        # Strategy ABC (D-003)
│   │       ├── sma_cross.py
│   │       └── rsi_reversion.py
│   ├── engine/
│   │   ├── backtest.py
│   │   ├── live.py
│   │   └── events.py          # EventBus
│   ├── adapters/
│   │   ├── data/  alpaca_feed.py  kis_feed.py  replay_feed.py  vendor_rest.py
│   │   │          stooq_rest.py            # 깊은 과거 일봉 (D-009)
│   │   │          tick_bar_source.py  scheduled_bar_source.py   # BarSource 두 구현 (D-008)
│   │   ├── broker/ sim_broker.py  kis_broker.py
│   │   ├── store/  duckdb_repo.py  sqlite_state.py
│   │   ├── calendar/ pmc_calendar.py       # pandas_market_calendars (D-002)
│   │   ├── indicators/ numpy_set.py  talib_set.py   # numpy가 기본 (D-010)
│   │   └── kis/    auth.py  ratelimit.py  rest.py  ws.py  codec.py
│   ├── research/ sweep.py  report.py     # vectorbt, QuantStats
│   └── cli.py
└── tests/
    ├── unit/  integration/  fixtures/
    └── fakes/  fixed_calendar.py         # core 테스트는 가짜 캘린더만 쓴다
```

---

## 3. 도메인 모델 (클래스 다이어그램)

```mermaid
classDiagram
    class Timeframe {
        <<enum>>
        M1 M3 M5 M15 H1 D1 W1
        +seconds() int
        +is_intraday() bool
    }
    class Bar {
        <<frozen>>
        +symbol: str
        +ts: datetime  %% UTC, 봉 시작 시각
        +tf: Timeframe
        +open: Decimal
        +high: Decimal
        +low: Decimal
        +close: Decimal
        +volume: Decimal
        +is_final: bool
    }
    class Tick {
        <<frozen>>
        +symbol: str
        +ts: datetime
        +price: Decimal
        +size: Decimal
    }
    class Signal {
        <<frozen>>
        +symbol: str
        +side: Side
        +strength: float
        +reason: str
        +stop_price: Decimal|None
    }
    class Order {
        +client_order_id: str
        +symbol: str
        +side: Side
        +qty: Decimal
        +type: OrderType
        +limit_price: Decimal|None
        +status: OrderStatus
        +broker_order_id: str|None
        +created_at: datetime
    }
    class Fill {
        <<frozen>>
        +client_order_id: str
        +symbol: str
        +side: Side
        +qty: Decimal
        +price: Decimal
        +fee: Decimal
        +ts: datetime
    }
    class Position {
        +symbol: str
        +qty: Decimal
        +avg_price: Decimal
        +opened_at: datetime
        +unrealized_pnl(mark) Decimal
    }
    class Portfolio {
        +cash_usd: Decimal
        +positions: dict
        +apply(fill: Fill) void
        +equity(marks) Decimal
        +weight_of(symbol, marks) float
    }
    class RiskManager {
        +check(signal, portfolio, ctx) RiskDecision
        +on_fill(fill) void
        +is_halted() bool
    }
    class BarAggregator {
        -tf: Timeframe
        -current: Bar|None
        +on_tick(tick) Bar|None
        +force_close(now) Bar|None
    }

    Bar --> Timeframe
    Portfolio "1" o-- "*" Position
    Portfolio ..> Fill
    RiskManager ..> Signal
    BarAggregator ..> Tick
    BarAggregator ..> Bar
```

### Enum

```python
class Side(StrEnum):        BUY = "BUY"; SELL = "SELL"
class OrderType(StrEnum):   LIMIT = "LIMIT"; MARKETABLE_LIMIT = "MARKETABLE_LIMIT"
class OrderStatus(StrEnum):
    PENDING_NEW = "PENDING_NEW"   # 로컬 생성, 미전송
    NEW = "NEW"                   # 브로커 접수
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    REJECTED = "REJECTED"
    UNKNOWN = "UNKNOWN"           # 타임아웃 → reconciliation 대상
```

---

## 4. 포트 정의 (`src/qus/core/ports.py`)

**이 시그니처를 그대로 구현한다. 임의 변경 금지.**

```python
from typing import Protocol, Iterable, Callable, Awaitable, Sequence
from datetime import date, datetime
from decimal import Decimal

class MarketDataFeed(Protocol):
    """실시간 시세 소스. 백테스트에서는 ReplayFeed가 같은 인터페이스로 과거 틱을 흘린다."""
    async def connect(self) -> None: ...
    async def subscribe(self, symbols: list[str]) -> None: ...
    async def unsubscribe(self, symbols: list[str]) -> None: ...
    def on_tick(self, handler: Callable[[Tick], Awaitable[None]]) -> None: ...
    async def close(self) -> None: ...
    @property
    def is_delayed(self) -> bool:
        """지연 시세면 True. LiveEngine은 intraday 전략에서 True면 실행을 거부한다."""

class BrokerPort(Protocol):
    async def submit(self, order: Order) -> Order: ...
    async def cancel(self, client_order_id: str) -> None: ...
    async def get_order(self, client_order_id: str) -> Order: ...
    async def open_orders(self) -> list[Order]: ...
    async def positions(self) -> list[Position]: ...
    async def cash(self) -> dict[str, Decimal]:      # {"USD": ..., "KRW": ...}
        ...
    def on_fill(self, handler: Callable[[Fill], Awaitable[None]]) -> None: ...

class BarVendor(Protocol):
    """과거 봉을 주는 시세 벤더 (Stooq / Alpaca / Polygon ...).

    실시간 피드(MarketDataFeed)와 다른 포트다. 이쪽은 "과거 구간을 달라"는 배치
    조회이고, 저쪽은 "지금부터 흘려달라"는 스트림이다.
    """
    @property
    def name(self) -> str:
        """저장 시 source 컬럼에 기록될 식별자. 예: "stooq", "alpaca" (D-009)."""

    def supports(self, tf: Timeframe) -> bool:
        """이 벤더가 해당 타임프레임을 주는지. Stooq 는 일봉만 준다."""

    async def fetch(self, symbol: str, tf: Timeframe,
                    start: datetime, end: datetime) -> list[Bar]:
        """[start, end) 구간의 봉. 수정주가 기준, ts 오름차순.
        데이터가 없으면 빈 리스트(예외가 아니다). 휴장일에 없는 것은 정상이다."""

class BarRepository(Protocol):
    def load(self, symbol: str, tf: Timeframe,
             start: datetime, end: datetime) -> list[Bar]: ...
    def upsert(self, bars: Iterable[Bar], source: str) -> int:
        """source 는 봉이 아니라 '이번 수집'의 속성이라 인자로 받는다.
        Bar 에 source 를 넣지 않는 이유는 그게 도메인이 아니라 저장소의 관심사이기 때문.
        ingested_at 은 저장소가 기록한다."""
    def last_ts(self, symbol: str, tf: Timeframe) -> datetime | None: ...
    def resync_adjusted(self, symbol: str) -> int: ...

class StateStore(Protocol):
    def save_snapshot(self, key: str, payload: dict) -> None: ...
    def load_snapshot(self, key: str) -> dict | None: ...
    def record_order(self, order: Order) -> None: ...
    def record_fill(self, fill: Fill) -> None: ...

class IndicatorSet(Protocol):
    """입력은 Decimal, 출력은 float. Decimal→float 변환은 구현체 내부에서만 일어난다(D-007).
    core 가 float() 캐스팅을 하지 않게 하기 위한 시그니처다."""
    def sma(self, values: Sequence[Decimal], period: int) -> list[float]: ...
    def ema(self, values: Sequence[Decimal], period: int) -> list[float]: ...
    def rsi(self, values: Sequence[Decimal], period: int) -> list[float]: ...
    def atr(self, h: Sequence[Decimal], l: Sequence[Decimal],
            c: Sequence[Decimal], period: int) -> list[float]: ...
    def macd(self, values: Sequence[Decimal], fast: int, slow: int,
             signal: int) -> tuple[list[float], list[float], list[float]]: ...

class CandlestickSet(Protocol):
    """캔들패턴 인식 — 선택 포트(D-015). numpy 짝이 없어 TA-Lib 이 있을 때만 주입된다.
    출력 규약이 IndicatorSet 과 다르다: 봉별 정수 ±100/±200/0 이고 워밍업은 NaN 이 아니라 0."""
    def names(self) -> list[str]: ...
    def pattern(self, name: str, open_: Sequence[Decimal], high: Sequence[Decimal],
                low: Sequence[Decimal], close: Sequence[Decimal]) -> list[int]: ...

class TalibFunctionSet(Protocol):
    """TA-Lib 비패턴 함수 99개 — 선택 포트. CandlestickSet 과 같은 성격이다.

    IndicatorSet 과 달리 numpy 짝이 없다. 즉 이 포트로 만든 전략은 TA-Lib 을
    요구하며, IndicatorSet 의 1e-9 일치 보증은 기존 13개에만 해당한다.

    메서드가 지표마다 하나가 아니라 제네릭 4개인 이유: talib.abstract 가
    입력 계열·파라미터·기본값·출력 개수를 전부 알려주므로 99개를 손으로 적을
    필요가 없다. 새 TA-Lib 버전이 함수를 추가하면 코드 수정 없이 따라온다.
    """
    def names(self) -> list[str]:
        """호출 가능한 함수 이름(대문자, 정렬). Pattern Recognition 61개는 빠진다
        (CandlestickSet 담당). MAVP 도 빠진다 — OHLCV 에 없는 periods 계열을 요구한다."""
    def info(self, name: str) -> dict[str, Any]:
        """그룹·입력 계열·파라미터 기본값·출력명. 화면의 인자 칸을 자동 생성하는 근거다."""
    def lookback(self, name: str, args: Mapping[str, float]) -> int:
        """첫 유효값 직전까지 필요한 봉 수. TA-Lib 이 직접 알려주는 값을 그대로 쓴다 —
        지표별로 손으로 적으면 99개 중 어딘가가 틀린다."""
    def call(self, name: str, *, open_: Sequence[Decimal], high: Sequence[Decimal],
             low: Sequence[Decimal], close: Sequence[Decimal], volume: Sequence[Decimal],
             args: Mapping[str, float]) -> list[list[float]]:
        """출력명 순서대로 계열들을 돌려준다. 단일 출력도 리스트 1개로 감싼다 —
        호출부가 함수마다 반환 형태를 분기하지 않게 하려는 규약이다.
        길이는 입력과 같고 워밍업은 NaN 이다(IndicatorSet 과 같은 규약)."""

class MarketCalendar(Protocol):
    """미국 주식 거래 캘린더. 휴장일·조기폐장·서머타임을 아는 유일한 존재(D-002).
    core/clock.py 는 캘린더 데이터를 갖지 않는다 — 순수 시간 계산만 한다."""

    def is_trading_day(self, day: date) -> bool: ...

    def session_bounds(self, day: date) -> tuple[datetime, datetime] | None:
        """해당 거래일의 (정규장 개장, 폐장) UTC. 휴장일이면 None.
        조기폐장일(추수감사절 다음날 등)은 단축된 폐장 시각을 반환한다."""

    def next_session_open(self, after: datetime) -> datetime: ...
    def previous_close(self, before: datetime) -> datetime: ...
    def sessions_between(self, start: date, end: date) -> list[date]: ...

class BarSource(Protocol):
    """마감된 봉의 공급원. LiveEngine 은 이것만 알고, 봉이 틱에서 나왔는지
    벤더 REST에서 나왔는지 모른다(D-008). 구현체:
      - TickAggregatedBarSource (M1~H1) : BarAggregator 경유
      - ScheduledBarSource      (D1/W1) : 폐장 후 벤더 일봉 조회
    """
    async def start(self, symbols: list[str], tf: Timeframe) -> None: ...
    def on_bar(self, handler: Callable[[Bar], Awaitable[None]]) -> None:
        """마감된 봉(is_final=True)만 전달된다."""
    async def close(self) -> None: ...
```

`src/qus/core/clock.py` 에 남는 것 (캘린더 없이 계산 가능한 것만):

```python
def floor_to_timeframe(ts: datetime, tf: Timeframe) -> datetime: ...
def next_bar_open(ts: datetime, tf: Timeframe) -> datetime: ...
def ensure_utc(ts: datetime) -> datetime:   # naive 면 예외
```

`MarketCalendar` 구현: `src/qus/adapters/calendar/pmc_calendar.py` (`pandas_market_calendars` 의 `XNYS`, Phase 1).
테스트용 가짜: `tests/fakes/fixed_calendar.py` — 고정 세션을 반환. **core 단위 테스트는 이것만 쓴다.**

---

## 5. 전략 인터페이스

```python
class Strategy(ABC):
    """모든 전략의 부모. 여기에 브로커/피드가 새어 들어오면 설계 위반."""

    warmup_bars: int          # 필요한 최소 과거 봉 수 (예: MA200 → 200)
    timeframe: Timeframe

    @abstractmethod
    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        """마감된 봉에서만 호출된다. 반드시 순수 함수적으로 동작할 것."""

    def on_start(self, warmup: list[Bar], ctx: StrategyContext) -> None: ...
    def on_fill(self, fill: Fill, ctx: StrategyContext) -> None: ...
```

`StrategyContext`(`src/qus/core/strategy/context.py`)는 읽기 전용 뷰다. **전략이 볼 수 있는 것의 전부**이며 브로커·피드·저장소는 여기 없다.

```python
@dataclass(frozen=True, slots=True)
class StrategyContext:
    now: datetime                      # 현재 시각(UTC)
    history: Sequence[Bar]             # 워밍업 포함, 현재 봉까지만
    positions: Mapping[str, Position]
    equity_usd: Decimal                # 현금 + 평가액. 사이징 비중의 분모
    cash_usd: Decimal
    indicators: IndicatorSet           # numpy/TA-Lib 중 어느 쪽인지 전략은 모른다
    params: Mapping[str, object]       # config/strategies/{name}.yaml

    def position_of(self, symbol) -> Position | None: ...
    def closes(self) -> list[Decimal]: ...          # IndicatorSet 입력용
    def bars_since(self, ts) -> list[Bar]: ...      # 미래 요청 시 LookAheadError
    @property
    def current_bar(self) -> Bar | None: ...
```

**look-ahead 차단은 자료구조로 한다.** `history` 에 미래 봉이 애초에 담기지 않으므로
전략이 미래를 볼 수 없다. 테스트는 언젠가 뚫리지만 없는 데이터는 볼 수 없다.
**전략이 주문을 직접 내지 않는다. `Signal`만 반환한다.** 주문 변환은 `sizing` + `RiskManager` + Engine의 책임.

---

## 6. 라이브 실행 흐름 (시퀀스 다이어그램)

```mermaid
sequenceDiagram
    participant CLI
    participant LE as LiveEngine
    participant Repo as BarRepository
    participant Feed as MarketDataFeed
    participant Agg as BarAggregator
    participant St as Strategy
    participant Rk as RiskManager
    participant Br as BrokerPort
    participant Ss as StateStore

    CLI->>LE: live --strategy X --symbols AAPL --tf 5m
    LE->>Ss: load_snapshot() 이전 상태 복구
    LE->>Br: positions() / cash() 대조(reconcile)
    LE->>Repo: load(warmup_bars) 워밍업 봉
    LE->>St: on_start(warmup)
    LE->>Feed: connect() + subscribe([AAPL])
    LE->>Br: on_fill(handler) 체결통보 구독

    loop 정규장 동안
        Feed-->>Agg: Tick
        Agg-->>LE: Bar (마감된 것만)
        LE->>Repo: upsert(bar)
        LE->>St: on_bar(bar, ctx)
        St-->>LE: [Signal]
        LE->>Rk: check(signal, portfolio)
        alt 승인
            LE->>LE: sizing → Order(client_order_id)
            LE->>Ss: record_order(PENDING_NEW)
            LE->>Br: submit(order)
            Br-->>LE: Order(NEW)
            Br-->>LE: Fill (웹소켓 체결통보)
            LE->>Ss: record_fill()
            LE->>St: on_fill()
        else 거부
            LE->>Ss: 사유 로깅
        end
    end

    Note over LE,Br: 30초마다 reconciliation<br/>불일치 시 신규 주문 중단
    LE->>Feed: 장 마감 → close()
    LE->>Ss: save_snapshot()
```

---

## 7. 주문 생명주기 (상태 다이어그램)

```mermaid
stateDiagram-v2
    [*] --> PENDING_NEW: 로컬 생성 + client_order_id 발급
    PENDING_NEW --> NEW: 브로커 접수 응답
    PENDING_NEW --> UNKNOWN: 타임아웃/네트워크 오류
    UNKNOWN --> NEW: reconcile로 발견
    UNKNOWN --> REJECTED: reconcile 결과 미접수 확인
    NEW --> PARTIALLY_FILLED
    NEW --> FILLED
    NEW --> CANCELED
    NEW --> REJECTED
    PARTIALLY_FILLED --> FILLED
    PARTIALLY_FILLED --> CANCELED
    FILLED --> [*]
    CANCELED --> [*]
    REJECTED --> [*]
```

**UNKNOWN 상태를 반드시 구현할 것.** 이걸 생략하면 타임아웃 때 중복 주문이 나간다.
규칙: `UNKNOWN` 주문이 하나라도 있으면 해당 심볼에 대한 신규 주문을 금지한다.

---

## 8. 백테스트/라이브 대칭성

```mermaid
graph LR
    subgraph BACKTEST
        RF[ReplayFeed] --> AG1[BarAggregator] --> ST1[Strategy] --> RK1[RiskManager] --> SB[SimBroker]
    end
    subgraph LIVE
        LF[Alpaca/KIS Feed] --> AG2[BarAggregator] --> ST2[Strategy] --> RK2[RiskManager] --> KB[KISBroker]
    end
    style ST1 fill:#0f766e,color:#fff
    style ST2 fill:#0f766e,color:#fff
```

가운데 3개(Aggregator/Strategy/RiskManager)는 **완전히 동일한 클래스 인스턴스**다.
바깥 2개만 갈아끼운다. 이 대칭이 깨지면 백테스트 결과를 신뢰할 수 없다.

**검증 방법**: 동일 기간·동일 전략을 `BacktestEngine`(봉 직접 주입)과 `LiveEngine`+`ReplayFeed`(틱→봉 집계)로 각각 돌려 **거래 내역이 일치**해야 한다. Phase 3 완료 조건.

---

## 9. SimBroker 체결 모델 (백테스트 신뢰도의 핵심)

```
1. 신호는 봉 t 마감 시 발생 → 체결은 봉 t+1 시가 기준 (look-ahead 차단)
2. 슬리피지: max(5bp, spread/2). 분봉은 10bp 권장
3. 수수료: KIS 해외주식 온라인 수수료율 + SEC/TAF 수수료를 config에서 주입
4. 부분체결: 봉 거래량의 1%를 초과하는 주문은 분할 체결
5. 갭: 지정가가 갭으로 지나쳤으면 시가 체결
```

## 10. KIS 어댑터 내부 구조

```mermaid
graph TB
    KB[KISBroker] --> RL[RateLimiter 토큰버킷]
    KB --> AU[TokenManager 캐시+자동갱신]
    KB --> RS[RestClient]
    KF[KISFeed] --> WS[WsClient 재연결+구독복구]
    WS --> CD[Codec 파이프구분 응답 파싱]
    RS --> CD
    AU --> ST[(state.sqlite)]
```

- `RateLimiter`: 토큰 버킷. **모든 REST 호출이 예외 없이 통과**해야 한다. 설정값은 `.env`의 `KIS_RATE_LIMIT_PER_SEC`(기본 8, 보수적으로 시작).
- `TokenManager`: 토큰을 `state.sqlite`에 저장, 만료 임박 시에만 갱신. **프로세스 재시작마다 재발급하지 않는다.**
- `WsClient`: 지수 백오프 재연결 + 재연결 시 구독 목록 자동 재등록 + 하트비트 감시(N초 무수신 시 강제 재연결).
- `Codec`: KIS 응답을 도메인 모델로 변환하는 **유일한 지점**. 필드명 하드코딩은 여기에만 존재.

---

## 11. 설정 로딩

`.env`(비밀) + `config/settings.yaml`(비밀 아님)을 `src/qus/config.py` 에서 pydantic-settings로 병합한다.
전략 파라미터는 `config/strategies/{name}.yaml`. 코드에 숫자 상수를 박지 않는다.

**우선순위: `.env` > `config/settings.yaml` > 코드 기본값.** 다만 우선순위에 기대기 전에 **중복 자체를 없앤다** (D-005):

| 항목 | 사는 곳 | 이유 |
|---|---|---|
| 비밀키, 계좌번호, HTS ID | `.env` **만** | 커밋 금지 대상 |
| 환경 스위치 (`KIS_ENV`, `MARKET_DATA_PROVIDER`) | `.env` **만** | 머신마다 다름 |
| 안전 게이트 (`LIVE_TRADING_ENABLED`, `KILL_SWITCH_FILE`) | `.env` **만** | 실수로 커밋되면 안 되는 스위치 |
| 리스크 수치, 비용, 실행 파라미터 | `config/settings.yaml` **만** | 언제 왜 바꿨는지 git log에 남아야 함 |
| 전략 파라미터 | `config/strategies/*.yaml` **만** | |

`config.py` 는 pydantic 모델을 **평범한 frozen dataclass** 로 변환해 `src/qus/core/` 에 넘긴다. **core는 pydantic을 모른다.**

```python
# src/qus/config.py
class Settings(BaseSettings): ...        # pydantic, 여기서만
def load_risk_limits() -> RiskLimits:    # core/risk.py 의 frozen dataclass 반환
```

시작 시 **유효 설정 전체를 한 번 로그에 출력**한다(비밀은 마스킹). "어떤 값으로 돌고 있는지 모르는 상태"를 만들지 않는다.

---

## 12. Decimal / float 경계 (D-007)

**원칙: `Decimal` 은 "돈이 되는 숫자", `float` 는 "판단에 쓰는 숫자".**

| 대상 | 타입 |
|---|---|
| 가격, 수량, 수수료, 현금, 손익, 주문 지정가 | `Decimal` |
| 지표값, 비중, 상관계수, 통계, 신호 강도 | `float` |

**변환은 정확히 두 곳에서만 일어난다:**

1. `src/qus/adapters/indicators/*.py` 진입부 — `Decimal → float`.
   `IndicatorSet` 포트가 `Sequence[Decimal]` 을 받는 이유가 이것이다(§4). **core가 float 변환을 하지 않는다.**
2. `src/qus/core/sizing.py` — `float(비중) × Decimal(자산) → Decimal(수량)`, `quantize()` 로 즉시 정밀도 고정.

**금지**: 지표 출력값(`float`)을 주문 지정가로 그대로 쓰는 것. 지정가는 반드시 `Bar.close` 나 호가의 `Decimal` 에서 나온다.
"SMA 값에 주문" 같은 로직이 필요하면 `Decimal(str(sma_value)).quantize(TICK)` 를 **명시적으로** 거친다.

`src/qus/core/` 에 `float(` 캐스팅이 등장하면 리뷰 대상이다. 단위 테스트로 `sizing` 결과가 항상 `Decimal` 임을 검증한다.

---

## 13. 봉 소스 이원화 — 라이브 D1은 틱으로 만들지 않는다 (D-008) ★중요★

틱으로 집계한 D1은 백테스트가 쓴 수정종가 기반 D1과 **다르다.** 그대로 Phase 5에 들어가면 백테스트와 실전이 서로 다른 데이터를 본다.

```mermaid
graph LR
    subgraph INTRADAY["M1 / M3 / M5 / M15 / H1"]
        T[Tick Stream] --> AGG[BarAggregator] --> B1[Bar is_final=True]
    end
    subgraph DAILY["D1 / W1"]
        C[MarketCalendar 폐장 감지] --> W[대기 N분] --> V[Vendor REST 일봉] --> R[BarRepository upsert] --> B2[Bar is_final=True]
    end
    B1 --> S[Strategy.on_bar]
    B2 --> S
```

| 타임프레임 | 봉 생성 방식 | 발행 시점 |
|---|---|---|
| M1 ~ H1 | `TickAggregatedBarSource` (BarAggregator) | 봉 경계 도달 시 |
| D1 | `ScheduledBarSource` — 폐장 후 벤더 일봉 조회 | 정규장 마감 + 지연시간(기본 30분) |
| W1 | D1 리샘플 (주 마지막 거래일 마감 후) | 주간 마지막 거래일 D1 확정 후 |

- `LiveEngine` 은 `BarSource` 포트만 알며 어느 구현인지 모른다(§4).
- **M1~H1 은 정규장 틱만 집계한다** (D-015). `TickAggregatedBarSource(feed, calendar=...)` 에 `MarketCalendar` 를 주면 `[개장, 폐장)` 밖 틱을 버린다. 스위치는 `config/settings.yaml` 의 `market.session: regular|extended`. 워밍업 프리로드(`src/qus/cli.py` 의 `_make_warmup_preloader`)도 **같은 캘린더**를 받아 같은 술어(`src/qus/adapters/data/session.py` 의 `in_regular_session`)로 거른다.
- **지연시간을 두는 이유**: 폐장 직후 벤더 일봉은 미확정이거나 수정 전 값일 수 있다. `config/settings.yaml` 의 `data.daily_bar_delay_min: 30`.
- **D1 전략의 실행 타이밍**: 폐장 후 신호 발생 → 주문은 **다음 거래일 시가 부근** 제출. SimBroker의 "봉 t 신호 → 봉 t+1 시가 체결"(§9)과 정확히 일치한다.
- D1 봉은 수정주가 기준. 분할·배당일에는 과거 봉 전체가 재조정되므로 `BarRepository.resync_adjusted(symbol)` 를 주 1회 실행한다.
- 정합성 테스트: 라이브에서 저장한 D1 봉과 다음날 재조회한 D1 봉이 일치하는지 자동 검증. 불일치 시 경보.

**Phase 5는 D1 전략으로 시작하므로 이 경로가 M1 경로보다 먼저 안정화되어야 한다.**
