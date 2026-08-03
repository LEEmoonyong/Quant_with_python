"""포트(Protocol) 정의.

**어댑터가 구현하고 core 가 소비하는 것은 전부 여기 있다.** 시그니처는
`docs/ARCHITECTURE.md` §4 와 일치해야 하며, 바꾸려면 문서를 먼저 고친다.

포트를 Protocol 로 두는 이유는 어댑터가 core 를 import 하지 않아도 되게 하기 위함이다.
상속으로 코드를 재사용하는 도메인 베이스 클래스(`Strategy`)만 ABC 를 쓴다 (D-003).
"""

from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable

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

        **장중(M1~H1) 세션은 이 값이 True 면 시작되지 않는다.** 지연 시세로 분봉
        매매를 하면 이미 지나간 가격에 주문하는 셈이다 (KIS_NOTES §3).
        강제하는 곳은 `qus.cli._make_bar_source` 다 — 거기가 TF 와 피드가 만나는
        유일한 자리다. 일봉/주봉은 실시간 틱을 쓰지 않으므로 이 값과 무관하다 (D-008).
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

    def bbands(
        self, values: Sequence[Decimal], period: int, nbdev_up: float, nbdev_dn: float
    ) -> tuple[list[float], list[float], list[float]]:
        """볼린저 밴드 — `(upper, middle, lower)`.

        `middle` 은 SMA, 편차는 **모집단 표준편차**(ddof=0)다. TA-Lib 의
        `TA_BBANDS(matype=0)` 과 같다. 이동평균 종류(matype)는 노출하지 않는다 —
        SMA 외를 쓰려면 numpy 쪽에 그 MA 를 전부 구현해야 교차검증이 성립한다.
        """
        ...

    def stoch(
        self,
        high: Sequence[Decimal],
        low: Sequence[Decimal],
        close: Sequence[Decimal],
        fastk_period: int,
        slowk_period: int,
        slowd_period: int,
    ) -> tuple[list[float], list[float]]:
        """스토캐스틱 — `(slow_k, slow_d)`. 평활은 둘 다 SMA.

        **두 출력의 첫 유효 인덱스가 같다**(`slow_d` 기준). `slow_k` 자체는 더 일찍
        계산되지만 TA-Lib 이 그 구간을 내보내지 않으므로 맞춰 잘라낸다 (MACD 와 같은 규약).
        """
        ...

    def adx(
        self,
        high: Sequence[Decimal],
        low: Sequence[Decimal],
        close: Sequence[Decimal],
        period: int,
    ) -> list[float]:
        """평균방향성지수. 와일더 스무딩이며 첫 유효 인덱스는 `2*period - 1` 이다."""
        ...


@runtime_checkable
class CandlestickSet(Protocol):
    """캔들패턴 인식 — **선택 포트** (Phase 4-1 ③, D-015).

    `IndicatorSet` 과 분리한 이유: TA-Lib 의 `CDL*` 61종은 numpy 로 재구현하는 것이
    비현실적이다. `IndicatorSet` 에 넣으면 "기본 구현(numpy)만으로 전체가 동작한다"는
    D-010 의 약속이 이 부분에서만 깨진다. 별도 포트로 두면 그 약속은 그대로 두고,
    **캔들 전략만** TA-Lib 설치를 요구하게 된다.

    구현이 없을 수 있는 포트이므로 소비자는 `None` 을 다룰 각오를 해야 한다.
    `StrategyContext.candles` 는 `CandlestickSet | None` 이다.

    출력 규약은 TA-Lib 과 같다: 봉마다 정수 점수이며 `+100`(강세)/`-100`(약세)/`0`(없음).
    일부 패턴은 `+200`/`-200` 도 낸다. 입력과 길이가 같고, 워밍업 구간은 `0` 이다
    (`IndicatorSet` 의 NaN 규약과 다르다 — TA-Lib 이 그렇게 낸다).
    """

    def names(self) -> list[str]:
        """인식 가능한 패턴 이름 목록 (예: `["CDLDOJI", "CDLENGULFING", ...]`)."""
        ...

    def params(self, name: str) -> dict[str, float]:
        """패턴의 파라미터 기본값. 대부분 비어 있다.

        61개 중 **7개만** `penetration` 을 받는다(`CDLMORNINGSTAR` 등). 화면이
        인자 칸을 만드는 근거이며, 자바 쪽도 같은 7개에 같은 이름으로 노출한다 —
        기본값으로만 옮길 수 있으면 자바에서 조정한 값이 여기서 무시된다.
        """
        ...

    def lookback(self, name: str, args: Mapping[str, float] | None = None) -> int:
        """첫 판정이 가능해지기까지 필요한 봉 수. 모르는 이름이면 예외.

        TA-Lib 이 알려주는 값을 그대로 쓴다 — 61개를 손으로 유도해 적으면 그중
        어딘가가 틀리고, 틀린 워밍업은 "아직 판정이 돌지 않는 구간에서 신호를
        내는 전략"이 된다 (`TalibFunctionSet.lookback` 과 같은 이유).
        """
        ...

    def pattern(
        self,
        name: str,
        open_: Sequence[Decimal],
        high: Sequence[Decimal],
        low: Sequence[Decimal],
        close: Sequence[Decimal],
        args: Mapping[str, float] | None = None,
    ) -> list[int]:
        """패턴 하나를 인식해 봉별 점수를 돌려준다. 모르는 이름이면 예외."""
        ...


@runtime_checkable
class TalibFunctionSet(Protocol):
    """TA-Lib 비패턴 함수 전체 — **선택 포트** (`CandlestickSet` 과 같은 성격).

    `IndicatorSet` 과 나란히 두지 않고 별도로 두는 이유는 D-015 와 정확히 같다:
    **numpy 짝이 없다.** `IndicatorSet` 의 13개는 두 구현이 1e-9 로 일치해서
    `indicators.impl` 을 바꿔도 백테스트가 갈리지 않는데(D-010), 여기 함수들은
    그 보증을 줄 수 없다. `IndicatorSet` 에 섞어 넣으면 "기본 구현(numpy)만으로
    전체가 동작한다"는 약속이 이 부분에서만 조용히 깨진다.

    결과: **이 포트로 만든 전략만** `uv sync --extra talib` 를 요구한다.
    `StrategyContext.talib_functions` 는 `TalibFunctionSet | None` 이다.

    ## 왜 지표별 메서드가 아니라 제네릭 4개인가

    `talib.abstract` 가 함수마다 입력 계열·파라미터·기본값·출력 개수·그룹을 전부
    알려준다. 99개를 손으로 적어 두면 그중 어딘가는 틀리고, 새 TA-Lib 버전이
    함수를 추가해도 따라오지 못한다. 메타데이터를 그대로 흘려보내는 쪽이
    **적게 틀린다.** 화면의 인자 입력칸도 같은 메타데이터로 자동 생성된다.

    ## 출력 규약

    `IndicatorSet` 과 같다 — 입력과 **길이가 같고 워밍업 구간은 NaN** 이다.
    (`CandlestickSet` 만 0 을 쓴다. 그쪽은 TA-Lib 의 `CDL*` 이 정수를 내기 때문이다.)
    """

    def names(self) -> list[str]:
        """호출 가능한 함수 이름 목록 (대문자, 정렬됨).

        **Pattern Recognition 61개는 빠진다** — `CandlestickSet` 이 이미 담당하며,
        같은 함수가 두 곳에서 나오면 어느 쪽을 쓸지 알 수 없게 된다.
        """
        ...

    # `dict[str, Any]` 인 이유: TA-Lib 메타데이터의 값 타입이 키마다 다르다
    # (문자열·정수·부동소수·리스트가 섞인다). 좁히려면 키별 TypedDict 를 99개
    # 함수에 맞춰 유지해야 하는데, 그건 이 포트가 피하려는 바로 그 일이다.
    def info(self, name: str) -> dict[str, Any]:
        """함수 메타데이터. 모르는 이름이면 예외.

        화면이 인자 칸을 자동 생성하는 근거이므로 JSON 으로 그대로 나갈 수 있는
        평범한 dict/list 여야 한다.
        """
        ...

    def lookback(self, name: str, args: Mapping[str, float]) -> int:
        """첫 유효값이 나오기까지 버려지는 봉 수.

        **TA-Lib 이 알려주는 값을 그대로 쓴다.** 지표별로 손으로 유도해 적으면
        99개 중 어딘가가 틀리고, 틀린 워밍업은 "지표가 아직 NaN 인 구간에서 신호를
        내는 전략"으로 조용히 둔갑한다.
        """
        ...

    def call(
        self,
        name: str,
        *,
        open_: Sequence[Decimal],
        high: Sequence[Decimal],
        low: Sequence[Decimal],
        close: Sequence[Decimal],
        volume: Sequence[Decimal],
        args: Mapping[str, float],
    ) -> list[list[float]]:
        """함수를 호출해 **출력명 순서대로** 계열들을 돌려준다.

        단일 출력 함수도 리스트 1개로 감싼다. 호출부가 함수마다 반환 형태를
        분기하지 않게 하려는 규약이다 — 분기가 생기면 출력이 1개에서 2개로 바뀌는
        함수를 만났을 때 조용히 어긋난다.

        OHLCV 다섯 계열을 항상 받는다. 함수가 실제로 무엇을 쓰는지는 구현이
        메타데이터를 보고 고르며, 호출부는 알 필요가 없다.
        """
        ...


@runtime_checkable
class ChartPatternSet(Protocol):
    """차트 패턴 — 자바 `backtest.rule.pattern` 20종.

    `CandlestickSet`(캔들 1~3봉)과 다르다. 이쪽은 수십~수백 봉에 걸친 **형태**다
    (더블탑·헤드앤숄더·삼각수렴·컵앤핸들 …).

    ## 선택 포트가 아니다

    `CandlestickSet`·`TalibFunctionSet` 은 TA-Lib 이 없으면 `None` 이지만, 이
    포트의 구현은 표준 라이브러리만 쓴다. 즉 **항상 주입할 수 있다.** 그런데도
    `StrategyContext.patterns` 를 `| None` 으로 둔 이유는 배선을 빠뜨렸을 때
    조용히 넘어가지 않게 하기 위해서다 — `require_patterns()` 와
    `operand_warmup` 이 `None` 을 만나면 **예외를 던진다.** 어림값으로 때우면
    "패턴 조건이 한 번도 참이 되지 않는 전략"이 되고, 전략이 틀린 건지 배선이
    빠진 건지 구분할 수 없다.

    ## 출력 규약

    `CandlestickSet` 과 같다: 입력과 길이가 같고, 성립한 봉은 `+100`(강세)/
    `-100`(약세), 나머지는 `0`. 워밍업 구간도 `0` 이다(NaN 이 아니다).

    판정 구간에 **현재 봉을 넣지 않는다** — 현재 봉은 돌파 확인에만 쓴다.
    """

    def names(self) -> list[str]:
        """인식 가능한 패턴 이름 목록 (소문자 스네이크, 정렬됨)."""
        ...

    def params(self, name: str) -> dict[str, float]:
        """패턴의 파라미터 기본값. 화면이 인자 칸을 만드는 근거다.

        **자바 `RuleFactory` 의 값 그대로여야 한다.** 여기가 갈리면 자바에서 본
        전략과 여기서 도는 전략이 달라진다.
        """
        ...

    def lookback(self, name: str, args: Mapping[str, float] | None = None) -> int:
        """첫 판정이 가능해지기까지 필요한 봉 수. 모르는 이름이면 예외.

        패턴마다 시작 가드가 다르다(`lookbackBars` 가 아닌 것들이 있다). 손으로
        어림잡지 말고 이 값을 쓸 것.
        """
        ...

    def series(
        self,
        name: str,
        high: Sequence[Decimal],
        low: Sequence[Decimal],
        close: Sequence[Decimal],
        args: Mapping[str, float] | None = None,
    ) -> list[float]:
        """패턴 하나를 봉별로 판정한다. 모르는 이름이면 예외."""
        ...


@runtime_checkable
class FundamentalSet(Protocol):
    """재무 지표 — PER · EPS. **선택 포트** (`CandlestickSet` 과 같은 성격).

    `IndicatorSet` 과 근본적으로 다른 것: **봉에서 계산되지 않는다.** 분기 실적은
    외부에서 받아야 하고, 발표 시점이 봉과 무관하게 띄엄띄엄 있다.

    ## 시점 규칙 — 그 날짜에 **이미 공시된** 값만 쓴다

    구현은 봉 날짜마다 "그 날짜 이하의 가장 최근 실적"을 골라야 한다. 미래 실적을
    끌어다 쓰면 그것이 곧 look-ahead 이고, 재무 조건은 그 사고가 특히 나기 쉽다
    (분기 값 하나가 90일치 판정을 바꾼다).

    ## 값이 없으면 NaN

    `IndicatorSet` 과 같은 규약이다. 실적이 아직 없거나 EPS 가 0 이하면(적자 기업의
    PER 은 뜻이 없다) NaN 이고, 비교는 그 봉에서 False 가 된다.
    """

    def names(self) -> list[str]:
        """지원하는 지표 이름 (소문자, 정렬됨). 예: `["eps", "per"]`."""
        ...

    def series(
        self,
        name: str,
        symbol: str,
        dates: Sequence[date],
        closes: Sequence[Decimal],
    ) -> list[float]:
        """봉별 지표 계열. 입력과 길이가 같고, 값이 없는 구간은 NaN.

        `closes` 를 받는 이유: PER 은 **그 봉의 종가 / 그 시점 EPS** 라 가격이
        필요하다. EPS 는 가격을 쓰지 않지만 시그니처를 하나로 두어 호출부가
        지표마다 분기하지 않게 한다.
        """
        ...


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
