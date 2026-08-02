# DECISIONS.md — 확정된 설계 결정 (ADR)

> 이 문서는 `SPEC.md` / `ARCHITECTURE.md` / `CLAUDE.md` 를 **덮어쓴다.**
> 충돌하는 기존 서술이 있으면 여기가 우선이며, 해당 문서를 이 내용에 맞게 수정한다.

---

## D-001. `core/` 순수성 규칙의 정확한 범위

**규칙 #1을 아래로 대체한다.**

`src/qus/core/` 는 다음만 import 할 수 있다:
- 파이썬 표준 라이브러리
- `numpy`
- 프로젝트 내부 `src/qus/core/` 하위 모듈

`pandas` 조차 `core/` 에서 제외한다. 도메인 객체는 `Bar` 리스트이지 DataFrame이 아니다.
pandas가 필요하다고 느껴지면 그건 어댑터/리서치 계층의 일이다.

**결과: `pandas_market_calendars` 는 `core/` 에 들어갈 수 없다. → D-002 로 해결.**

---

## D-002. MarketCalendar 는 포트로 분리 (Claude Code 제안 (a) 채택)

`core/clock.py` 는 **캘린더 데이터를 갖지 않는다.** 순수 시간 계산만 한다.

```python
# src/qus/core/ports.py 에 추가

class MarketCalendar(Protocol):
    """미국 주식 거래 캘린더. 휴장일·조기폐장·서머타임을 아는 유일한 존재."""

    def is_trading_day(self, day: date) -> bool: ...

    def session_bounds(self, day: date) -> tuple[datetime, datetime] | None:
        """해당 거래일의 (정규장 개장, 폐장) UTC. 휴장일이면 None.
        조기폐장일(추수감사절 다음날 등)은 단축된 폐장 시각을 반환한다."""

    def next_session_open(self, after: datetime) -> datetime: ...
    def previous_close(self, before: datetime) -> datetime: ...

    def sessions_between(self, start: date, end: date) -> list[date]: ...
```

- 구현: `src/qus/adapters/calendar/pmc_calendar.py` — `pandas_market_calendars` 의 `XNYS` 사용
- 테스트용 구현: `tests/fakes/fixed_calendar.py` — 고정 세션을 반환하는 가짜. **core 단위 테스트는 이것만 쓴다.**

`core/clock.py` 에 남는 것:
```python
def floor_to_timeframe(ts: datetime, tf: Timeframe) -> datetime: ...
def next_bar_open(ts: datetime, tf: Timeframe) -> datetime: ...
def ensure_utc(ts: datetime) -> datetime:   # naive 면 예외
```

**Phase 0 DoD 수정**: "`core/` 에 numpy 외 외부 import 0개" + "`MarketCalendar` 포트가 정의되어 있고 가짜 구현으로 `core` 테스트가 통과한다".
`pmc_calendar.py` 구현 자체는 **Phase 1** 로 미룬다.

---

## D-003. Protocol vs ABC — 판단 기준 확정

Claude Code의 해석이 맞다. 규칙을 아래로 명확화한다.

| 종류 | 방식 | 이유 |
|---|---|---|
| **포트** (어댑터가 구현, `core`가 소비) | `typing.Protocol` | 어댑터가 core를 import하지 않아도 됨 |
| **도메인 베이스 클래스** (공통 로직 보유) | `ABC` + `@abstractmethod` | 상속으로 코드 재사용이 목적 |

`Strategy` 는 후자다. `on_start` / `on_fill` 기본 구현, 파라미터 검증, `warmup_bars` 계산 같은 공유 로직을 담으므로 **ABC 가 맞다.**

`CLAUDE.md §6` 의 "ABC 상속 금지" → **"포트는 Protocol로 정의한다. ABC는 공통 로직을 가진 도메인 베이스 클래스에만 쓴다."** 로 교체.

---

## D-004. 패키지 경로 확정

**정답은 `src/qus/` 이다.** Claude Code의 읽기가 맞다.

- `CLAUDE.md` 의 `src/core/` → `src/qus/core/` 로 전부 수정
- `ROADMAP.md` 의 `adapters/...` → `src/qus/adapters/...`
- 문서에서 경로를 축약하지 않는다. 앞으로 항상 전체 경로로 쓴다.

---

## D-005. 설정 위치와 우선순위

**우선순위: `.env` > `config/settings.yaml` > 코드 기본값.** (Claude Code 제안 채택)

다만 **우선순위 규칙만으로는 부족하다. 중복 자체를 없앤다.**

| 항목 | 사는 곳 | 이유 |
|---|---|---|
| 비밀키, 계좌번호, HTS ID | `.env` **만** | 커밋 금지 대상 |
| 환경 스위치 (`KIS_ENV`, `MARKET_DATA_PROVIDER`) | `.env` **만** | 머신마다 다름 |
| 안전 게이트 (`LIVE_TRADING_ENABLED`, `KILL_SWITCH_FILE`) | `.env` **만** | 실수로 커밋되면 안 되는 스위치 |
| 리스크 수치, 비용, 실행 파라미터 | `config/settings.yaml` **만** | 버전 관리 대상. 언제 왜 바꿨는지 git log에 남아야 함 |
| 전략 파라미터 | `config/strategies/*.yaml` **만** | |

→ **`.env.example` 에서 `RISK_*` 키를 전부 삭제한다.** 리스크 값이 두 군데 있으면 어느 쪽이 적용됐는지 사고 후에 알게 된다.

**설정 코드 위치**: `src/qus/config.py` (core 바깥). Claude Code 제안대로.
`config.py` 는 pydantic-settings로 `.env` + YAML을 병합해 **평범한 frozen dataclass** 로 변환하고, `core/` 에는 그 dataclass만 넘긴다. core는 pydantic을 모른다.

```python
# src/qus/config.py
class Settings(BaseSettings): ...        # pydantic, 여기서만
def load_risk_limits() -> RiskLimits:    # core/risk.py 의 frozen dataclass 반환
```

시작 시 **유효 설정 전체를 한 번 로그에 출력**한다(비밀은 마스킹). "어떤 값으로 돌고 있는지 모르는 상태"를 만들지 않는다.

---

## D-006. 리스크 규칙 #8 추가 (삭제하지 않는다)

`RISK_MAX_ORDER_NOTIONAL_USD` 는 **가장 중요한 안전장치 중 하나다.** SPEC §5에 8번으로 정식 편입한다.

```
8. 1회 주문 최대 금액 : 기본 USD 1,000. 초과 주문은 사이징 단계에서 무조건 거부(축소 아님).
```

"축소가 아니라 거부"인 이유: 사이징 버그로 10,000주가 계산됐을 때 1,000달러어치로 깎아서 내보내면 **버그가 조용히 통과한다.** 거부하고 시끄럽게 실패해야 한다.

위치는 `config/settings.yaml` 의 `risk.max_order_notional_usd`. (D-005에 따라 `.env`에서 제거)

추가로 SPEC §5 목록 전체에 붙일 원칙:
> 리스크 검사는 **전부 통과해야 주문이 나간다(AND 조건).** 하나라도 거부하면 주문 없음.
> 거부 사유는 반드시 구조화 로그에 기록한다. 조용히 무시하지 않는다.

---

## D-007. Decimal ↔ float 경계 (Claude Code 제안 채택 + 강화)

**원칙: `Decimal` 은 "돈이 되는 숫자", `float` 는 "판단에 쓰는 숫자".**

| 대상 | 타입 |
|---|---|
| 가격, 수량, 수수료, 현금, 손익, 주문 지정가 | `Decimal` |
| 지표값, 비중, 상관계수, 통계, 신호 강도 | `float` |

**변환은 정확히 두 곳에서만 일어난다:**

1. `adapters/indicators/*.py` 진입부 — `Decimal → float`
   (`IndicatorSet` 구현체가 `Sequence[Decimal]` 을 받아 내부에서 변환. 포트 시그니처를 `Sequence[Decimal]` 로 수정한다. core가 float 변환을 하지 않게.)
2. `core/sizing.py` — `float(비중) × Decimal(자산) → Decimal(수량)`, `quantize()` 로 즉시 정밀도 고정

**금지**: 지표 출력값(`float`)을 주문 지정가로 그대로 쓰는 것.
지정가는 반드시 `Bar.close` 나 호가의 `Decimal` 에서 나온다. 예: "SMA 값에 주문" 같은 로직이 필요하면 `Decimal(str(sma_value)).quantize(TICK)` 를 명시적으로 거친다.

`core/` 에 `float(` 캐스팅이 등장하면 리뷰 대상. 단위 테스트로 `sizing` 결과가 항상 `Decimal` 임을 검증한다.

---

## D-008. 라이브 일봉/주봉 — **틱으로 만들지 않는다** ★가장 중요★

Claude Code가 지적한 것이 맞고, 이건 원래 설계의 결함이다. 틱으로 집계한 D1은 백테스트의 수정종가 기반 D1과 다르다. 그 상태로 Phase 5에 들어가면 백테스트와 실전이 다른 데이터를 보게 된다.

**봉 소스를 타임프레임에 따라 이원화한다.**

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

**규칙:**

| 타임프레임 | 봉 생성 방식 | 발행 시점 |
|---|---|---|
| M1 ~ H1 | `TickAggregatedBarSource` (BarAggregator) | 봉 경계 도달 시 |
| D1 | `ScheduledBarSource` — 폐장 후 벤더 일봉 조회 | 정규장 마감 + 지연시간(기본 30분) |
| W1 | D1 리샘플 (주 마지막 거래일 마감 후) | 주간 마지막 거래일 D1 확정 후 |

- `core/ports.py` 에 `BarSource(Protocol)` 를 추가하고 두 구현이 이를 만족시킨다. `LiveEngine` 은 `BarSource` 만 알며 어느 쪽인지 모른다.
- D1 조회 지연시간을 두는 이유: 폐장 직후 벤더 일봉은 **미확정이거나 수정 전 값**일 수 있다. `config/settings.yaml` 의 `data.daily_bar_delay_min: 30`.
- **D1 전략의 실행 타이밍**: 폐장 후 신호 발생 → 주문은 **다음 거래일 시가 부근**에 제출. SimBroker의 "봉 t 신호 → 봉 t+1 시가 체결" 모델과 정확히 일치한다.
- D1 봉은 **수정주가 기준**. 분할·배당 발생일에는 과거 봉 전체가 재조정되므로, `BarRepository` 에 `resync_adjusted(symbol)` 를 두고 주 1회 실행한다.
- 정합성 테스트: 라이브에서 저장한 D1 봉과 다음날 벤더에서 재조회한 D1 봉이 일치하는지 자동 검증. 불일치 시 경보.

**Phase 3 DoD 에 추가**: `ScheduledBarSource` 구현 및 D1 경로 테스트.
**Phase 5 는 D1 전략으로 시작**하므로 이 경로가 M1 경로보다 먼저 안정화되어야 한다.

---

## D-009. 과거 데이터 벤더 — 일봉과 분봉을 분리

Alpaca 무료 티어로 10년치 일봉은 무리다. 목적별로 나눈다.

| 용도 | 소스 | 비고 |
|---|---|---|
| **깊은 과거 일봉 (10년+)** | **Stooq** (키 불필요, 수정주가 제공) | 1차. `pandas_datareader` 또는 CSV 직접 |
| 일봉 폴백 | `yfinance` | Stooq 결측 시. 비공식 API라 폴백으로만 |
| 최근 일봉 / 라이브 D1 | Alpaca REST | 매일 증분 |
| 분봉 (최근 몇 년) | Alpaca REST | 무료 범위 내 |
| 분봉 (장기·고품질) | Polygon / Databento | **유료. 분봉 전략을 실전 투입할 때만.** 지금은 보류 |

**Phase 1 DoD 수정:**
> ~~AAPL 일봉 10년치~~ → **AAPL 일봉 10년치가 로컬에 저장되고, 저장된 각 봉에 `source` 컬럼이 있으며, 두 벤더가 겹치는 구간에서 종가가 0.5% 이내로 일치한다.**

**Parquet 스키마에 컬럼 추가:**
```
ts, open, high, low, close, volume, adj_close, source, ingested_at
```
`source` 없이는 나중에 "이 구간 데이터가 왜 이상하지"를 추적할 수 없다.

**Phase 1 에 태스크 추가:**
- [ ] `adapters/data/stooq_rest.py` — 깊은 일봉 백필
- [ ] 벤더 교차검증 스크립트: 겹치는 구간 종가 비교, 괴리 리포트

---

## D-010. TA-Lib — 기본을 순수 파이썬으로. 사전 승인.

Claude Code 말이 맞다. TA-Lib은 C 컴파일이 필요해 환경에 따라 설치가 막힌다. **설치 실패가 Phase 2를 통째로 세우는 위험을 미리 제거한다.**

`IndicatorSet` 구현체를 두 개 둔다:

| 구현 | 의존성 | 역할 |
|---|---|---|
| `NumpyIndicators` | numpy만 | **기본값.** 항상 동작 |
| `TalibIndicators` | TA-Lib (선택 설치) | 속도가 필요할 때 |

- `pyproject.toml` 에서 TA-Lib은 optional extra: `uv sync --extra talib`
- 선택 규칙: `config/settings.yaml` 의 `indicators.impl: numpy | talib`, 기본 `numpy`
- **교차검증 테스트**: TA-Lib이 설치된 환경에서는 두 구현의 출력이 동일 입력에 대해 `1e-9` 이내로 일치하는지 자동 검증. 설치 안 되어 있으면 `skip`.
- 구현 시 주의: TA-Lib의 EMA/RSI는 **와일더 스무딩** 을 쓴다. `NumpyIndicators` 도 같은 공식을 써야 한다. 단순 지수평활로 구현하면 값이 미묘하게 달라져 백테스트 결과가 갈린다. 이 부분에 반드시 주석과 테스트를 남긴다.

`CLAUDE.md §5` 의 "지표: TA-Lib" → **"지표: `NumpyIndicators` 기본, TA-Lib은 optional extra"** 로 교체.

---

## 문서 수정 지시 요약

Claude Code는 아래를 실제로 수행한다:

1. `CLAUDE.md` 규칙 #1 → D-001 문구로 교체 (pandas도 제외)
2. `CLAUDE.md` 의 모든 `src/core/`, `adapters/` → `src/qus/...` 전체 경로로 수정
3. `CLAUDE.md §6` ABC 문구 → D-003 문구로 교체
4. `CLAUDE.md §5` 지표 항목 → D-010 문구로 교체
5. `SPEC.md §5` 에 리스크 규칙 8번 추가 + AND 조건 원칙 추가
6. `SPEC.md §4.3` 시세/데이터 소스 표를 D-009 표로 교체
7. `SPEC.md §4.4` Parquet 스키마에 `adj_close, source, ingested_at` 추가
8. `ARCHITECTURE.md §4` 에 `MarketCalendar`, `BarSource` 포트 추가
9. `ARCHITECTURE.md §4` 의 `IndicatorSet` 시그니처를 `Sequence[Decimal]` 로 수정
10. `ARCHITECTURE.md` 에 §12 "Decimal/float 경계" 절 신설 (D-007)
11. `ARCHITECTURE.md` 에 §13 "봉 소스 이원화" 절 신설 (D-008 다이어그램 포함)
12. `.env.example` 에서 `RISK_*` 키 삭제, `config/settings.yaml` 로 이동
13. `config/settings.yaml` 에 `risk.max_order_notional_usd`, `data.daily_bar_delay_min`, `indicators.impl` 추가
14. `ROADMAP.md` Phase 0 DoD → D-002 문구로 수정, `pmc_calendar.py` 를 Phase 1로 이동
15. `ROADMAP.md` Phase 1 DoD → D-009 문구로 수정, Stooq 태스크 2개 추가
16. `ROADMAP.md` Phase 3 에 `ScheduledBarSource` 태스크 추가

수정 후 문서 간 모순이 남아있지 않은지 스스로 재검토하고, 남은 질문이 있으면 다시 보고한다.

---

## D-011. Stooq 를 일봉 1차 벤더에서 내린다 — 봇 차단 (실측 2026-07-23)

D-009 는 깊은 과거 일봉의 1차 소스를 Stooq 로, 폴백을 `yfinance` 로 정했다.
**실제로 호출해보니 Stooq 는 CSV 대신 자바스크립트 proof-of-work 브라우저 검증
페이지를 돌려준다.** 봇 차단이며, 우리 어댑터는 이걸 404 로 받는다.

**이 차단을 우회하지 않는다.** 봇 탐지를 프로그램으로 푸는 것은 하지 않는다.
D-009 가 이미 지정해 둔 폴백을 승격시킨다.

| 용도 | 변경 전 | **변경 후** |
|---|---|---|
| 깊은 과거 일봉 (10년+) | Stooq | **yfinance** |
| 폴백 | yfinance | (없음 — 필요해지면 유료 벤더 검토) |
| 최근 일봉 / 분봉 | Alpaca | Alpaca (변경 없음) |

**실측 근거 (AAPL, 2016-01-01 ~ 2026-07-01):**
- yfinance: 2,637 봉, 2016-01-04 ~ 2026-06-30, 수정주가(`auto_adjust=True`)
- Alpaca(무료 IEX): 1,489 봉, **2020-07-27 부터**. 무료 티어로 10년치는 불가능하다
- 2026-06-30 종가 괴리 0.04% (yfinance 289.36 / alpaca 289.24) — 교차검증 기준 0.5% 이내

**`src/qus/adapters/data/stooq_rest.py` 는 지우지 않는다.** 코드와 테스트는 정상이고
Stooq 가 다시 CSV 를 열면 그대로 쓸 수 있다. 다만 기본 경로에서 빠지며
`config/settings.yaml` 의 `data.daily_vendor` 를 `yfinance` 로 둔다.

**yfinance 의 위험을 명시해 둔다:** 비공식 API 라 예고 없이 깨질 수 있다.
그래서 벤더 교차검증(Alpaca 와 겹치는 구간 종가 비교)을 **상시 검사로 유지**한다.
조용히 이상한 값이 들어오는 것이 조용히 안 들어오는 것보다 위험하다.

---

## D-012. 파라미터 스윕은 vectorbt 가 아니라 우리 `BacktestEngine` 으로 돈다

ROADMAP Phase 2 는 "`research/sweep.py`: vectorbt로 파라미터 그리드 서치"라고 적고
`CLAUDE.md` §5 도 리서치 스윕을 vectorbt 로 지정했다. **이 부분을 뒤집는다.**

**이유: 체결 모델이 갈리면 스윕 결과가 실전으로 옮겨지지 않는다.**

vectorbt 로 스윕하려면 전략을 vectorbt 의 벡터화 형태로 다시 써야 하고, 체결은
vectorbt 의 모델을 따른다. 그러면 시스템 안에 **체결 경로가 두 개**가 된다:

| 경로 | 체결 모델 | 비용 |
|---|---|---|
| BacktestEngine + SimBroker | 봉 t 신호 → 봉 t+1 시가, 슬리피지·부분체결·갭 (ARCHITECTURE §9) | KIS 25bp + SEC + TAF |
| vectorbt | 자체 모델 | 별도 설정 |

스윕이 "fast=20, slow=60 이 최적"이라고 말해도 그건 **vectorbt 의 체결 가정 아래에서**
최적일 뿐이다. 같은 파라미터를 우리 엔진에 넣으면 다른 수익률이 나온다. 최적화가
가리키는 곳과 실제로 돌 곳이 다르면 최적화는 무의미하다.

이건 ARCHITECTURE §8 이 지키려는 것과 같은 원칙이다 — 백테스트와 라이브가 같은
Aggregator/Strategy/RiskManager 를 쓰는 이유가, 경로가 갈리면 결과를 믿을 수 없어서다.
스윕이라고 예외일 이유가 없다.

**결정:**
- `src/qus/research/sweep.py` 는 파라미터 격자를 만들고 **각 조합을 `BacktestEngine` 으로**
  돌린다. 전략 코드도 체결 모델도 실제 백테스트와 **완전히 같다**
- 느리다. 대신 결과가 그대로 옮겨진다. 속도가 문제가 되면 프로세스 병렬로 푼다
  (같은 엔진을 여러 번 돌리는 것이라 결과가 갈리지 않는다)
- **vectorbt 를 의존성에 추가하지 않는다.** 히트맵은 스윕 결과 표에서 직접 만든다
- `CLAUDE.md` §5 의 "리서치 스윕: vectorbt" 를 이 결정으로 교체한다

나중에 격자가 수만 개로 커져 속도가 정말 문제가 되면 그때 vectorbt 를 **탐색용**으로
쓰되, **최종 후보는 반드시 우리 엔진으로 재검증**한다는 규칙을 함께 둔다.

## D-013. walk-forward 에 embargo 를 둔다

훈련 구간과 검증 구간이 맞닿아 있으면(`train_end == test_start`), 검증 첫 봉에서
신호를 내기 위해 전략이 워밍업으로 **훈련 구간 데이터를 다시 본다**. MA200 전략이면
검증 시작 직전 200봉이 훈련 구간이다. 겹치는 것은 아니지만 정보가 새는 것은 맞다.

`split()` 에 `embargo: timedelta = timedelta(0)` 를 추가하고, 스윕에서는
**전략의 `warmup_bars` 만큼**을 embargo 로 넣는다. 기본값을 0으로 두는 이유는
walk_forward 모듈이 전략을 모르기 때문이고, 채우는 책임은 호출부(`sweep.py`)에 있다.

---

## D-014. QuantStats 는 optional extra `report`. matplotlib 백엔드는 Agg 로 고정.

PHASE4-1_HANDOFF §1② 이 남긴 열린 결정("핵심 의존성 승격 vs optional extra")을 닫는다.

**결정: optional extra `report`.** 설치는 `uv sync --extra report`.

이유는 코드가 이미 그렇게 쓰여 있기 때문이다. `src/qus/research/report.py` 의
`render_html` 은 QuantStats 가 없으면 자체 HTML 로 폴백하고, 그 폴백 경로에는
테스트가 붙어 있다. 핵심 의존성으로 올리면 **그 폴백은 영원히 안 도는 죽은 코드**가
된다. 게다가 QuantStats 는 matplotlib·scipy·seaborn 을 끌고 오는데, **페이퍼·실전
실행 프로세스는 리포트를 그리지 않는다.** 주문을 내는 프로세스에 플로팅 스택을
얹을 이유가 없다. D-010(TA-Lib)이 세운 원칙 — 무겁거나 네이티브인 것은 extra 로
두고 **없어도 전체가 동작해야 한다** — 과 같은 판단이다.

### ★ matplotlib 기본 백엔드가 조용한 폴백을 만든다 (실측 2026-07-25) ★

`quantstats` 를 설치하고도 tearsheet 이 안 나왔다. 원인은 matplotlib 이 대화형
백엔드(Tk)를 기본으로 잡아 디스플레이가 없는 환경에서 터지는 것이다:

```
quantstats unavailable, falling back  error='invalid command name "tcl_findLibrary"'  type=TclError
```

`_try_quantstats` 의 `except Exception` 이 이걸 삼키고 폴백으로 넘겨서, **설치했는데도
계속 폴백 HTML 이 나오는 상태**가 조용히 유지됐다. 리포트는 나오니까 아무도 눈치채지
못한다 — 기존 리포트 테스트 26개가 전부 통과하고 있었는데, 그 테스트들이 검사하는
문자열은 폴백에도 들어 있어서 구분을 못 했다.

→ `_try_quantstats` 가 **`matplotlib.use("Agg", force=True)` 를 먼저** 부른다.
리포트 생성은 본래 헤드리스(서버·CI·백테스트 배치)다.

→ 그리고 **"폴백이 아님"을 증명하는 테스트를 따로 둔다.** 폴백에도 있는 문자열로는
증명이 안 되므로, 폴백에는 절대 없는 것(임베드된 차트 `<svg` / base64 PNG)을 본다.
`tests/unit/test_report.py::test_QuantStats가_설치돼_있으면_실제_tearsheet_이_나온다`.
미설치 환경에서는 `pytest.importorskip` 으로 건너뛴다(폴백 경로 테스트는 그대로 유지).

교훈: **폴백이 있는 코드는 "폴백으로 떨어졌다"를 감지하는 테스트가 없으면,
폴백이 정상 경로가 되어도 아무도 모른다.**

---

## D-015. 캔들패턴은 `IndicatorSet` 이 아니라 별도 옵셔널 포트 `CandlestickSet`

PHASE4-1_HANDOFF §1③ 의 열린 결정("(a) TalibIndicators 전용 메서드 vs
(b) 별도 옵셔널 포트")을 **(b)** 로 닫는다.

**이유: `IndicatorSet` 의 보증이 무엇인지가 갈린다.**

`IndicatorSet` 은 지금 두 구현(`NumpyIndicators`/`TalibIndicators`)이 **1e-9 로
일치**하고, 그래서 `config/settings.yaml` 의 `indicators.impl` 을 바꿔도 백테스트
결과가 갈리지 않는다 (D-010). 이건 단순한 편의가 아니라 **"어느 구현으로 돌렸는지
몰라도 결과를 믿을 수 있다"** 는 보증이다.

TA-Lib 의 `CDL*` 61종은 numpy 로 재구현하는 것이 비현실적이다(패턴마다 몸통·꼬리
비율 규칙이 다르고, 옮겨 적는 과정에서 틀릴 뿐이다). (a) 처럼 `IndicatorSet` 에
넣고 numpy 쪽을 `NotImplementedError` 로 두면, **그 보증이 이 부분에서만 조용히
깨진다** — 포트를 보는 사람은 "numpy 로도 된다"고 읽는데 실제로는 아니다.

**결정:**
- `src/qus/core/ports.py` 에 `CandlestickSet(Protocol)` 신설. 구현은
  `src/qus/adapters/indicators/talib_candles.py` 의 `TalibCandlesticks` 하나뿐이다.
- **TA-Lib 은 optional extra 로 유지한다**(D-010 그대로, 정식 의존성 승격 안 함).
  기본 지표는 numpy 로 전부 동작하고, **캔들패턴을 쓰는 전략만** `--extra talib` 을 요구한다.
- `StrategyContext.candles` 는 `CandlestickSet | None` 이며 기본 `None`.
  전략은 `ctx.require_candles()` 로 꺼낸다 — 없으면 **시끄럽게 실패**한다.
  `None` 을 그대로 흘리면 "패턴이 한 번도 안 잡히는 전략"이 되어, 전략이 틀린 건지
  라이브러리가 없는 건지 구분할 수 없다.
- 출력 규약은 TA-Lib 그대로: 봉별 정수 `±100`(일부 `±200`)/`0`, **워밍업은 NaN 이
  아니라 `0`**. `IndicatorSet` 의 NaN 규약과 다르다는 점을 포트 docstring 에 명시.

### 같이 추가한 지표와 그 함정 (실측 2026-07-25)

`bbands`·`stoch`·`adx` 를 `IndicatorSet` 에 추가하고 양쪽 구현 + 1e-9 교차검증을 붙였다.
naive 하게 구현하면 갈리는 지점을 기록해 둔다(전부 실측으로 잡았다):

| 지표 | 함정 |
|---|---|
| `bbands` | 편차가 **모집단**(ddof=0)이다. 표본(ddof=1)로 하면 period=5 에서 밴드 폭이 2.2076 vs 2.4682 로 12% 어긋난다 |
| `stoch` | `slow_k` 의 첫 유효 인덱스가 **`slow_d` 와 같다.** (5,3,3) 이면 6 이 아니라 **8**. TA-Lib 이 그 구간을 안 내보낸다 (MACD 와 같은 규약) |
| `adx` | 와일더 누적을 **`period-1` 개**로 시드한다(`period` 개가 아니다). 그리고 DX 가 정의되지 않는 봉(`TR==0`)에서는 **ADX 를 갱신하지 않고 직전 값을 낸다** — 0 으로 갱신하는 것과 다르다 |

교훈은 D-010 과 같다: **TA-Lib 이 기준이고, 값이 갈리면 허용오차가 아니라 공식을 고친다.**

---

## D-016. 장중 봉은 정규장 틱만 집계한다 — KIS_NOTES §4 를 실제로 구현

`KIS_NOTES §4` 는 처음부터 "프리마켓/애프터마켓은 봉 집계에서 제외한다"고 적어
두었지만 **코드에 없었다**(2026-07-25 확인). `src/qus/adapters/data/tick_bar_source.py`
도 `src/qus/adapters/data/alpaca_feed.py` 도 세션을 보지 않았고, `MarketCalendar` 는
`src/qus/adapters/data/scheduled_bar_source.py`(D1/W1 경로)에서만 쓰였다.

**실측 증거**: AAPL 5m 워밍업 프리로드가 `2026-07-24T20:55Z`(=16:55 ET) 봉까지
돌려줬다. 20:00Z(16:00 ET) 정규장 폐장 뒤의 애프터마켓 봉이다.

**결정: 문서가 맞고 코드가 틀렸다. 필터를 구현한다.**

시간외 체결은 얇고 갭이 많다. 그 위에서 계산된 장중 지표는 정규장 데이터로 돌린
백테스트와 다른 값을 내고, 그러면 백테스트가 가리킨 파라미터가 실전으로 옮겨지지
않는다 — **D-008 이 D1 에서 막은 것과 정확히 같은 발산이 M1~H1 에서 일어난다.**

### 구현 규약

| 항목 | 결정 |
|---|---|
| 술어 | `src/qus/adapters/data/session.py` 의 `in_regular_session(ts, calendar)` |
| 경계 | **반열림 `[개장, 폐장)`** |
| 스위치 | `config/settings.yaml` 의 `market.session: regular \| extended`, 기본 `regular` |
| 켜는 방법 | `MarketCalendar` 를 **주입하면 필터 on**, 주지 않으면 off |
| 소비처 | `TickAggregatedBarSource(calendar=...)` + `_make_warmup_preloader(calendar=...)` |

- **왜 반열림인가**: 폐장 정각을 포함시키면 폐장 동시호가 체결 하나만 담긴 새 봉
  (M5 라면 20:00~20:05)이 열리고, 그 얇은 봉이 신호를 낸다. 봉 버킷이 어디서나
  `[ts, ts+tf)` 인 것과도 맞는다. 마지막 정규장 봉(19:55~20:00)은 타이머의
  `force_close` 가 정상 마감한다.
- **왜 캘린더 주입이 곧 스위치인가**: `include_extended_hours` 같은 별도 불리언을
  두면 "캘린더는 줬는데 플래그가 꺼짐" 같은 조합이 생기고, 어느 쪽이 이겼는지
  사고 후에 알게 된다 (D-005 의 취지). 노브는 하나다.
- **왜 D1/W1 은 필터를 안 타는가**: 일봉의 `ts` 는 UTC 자정이라 정의상 세션 안에
  있을 수 없다. 태우면 전멸한다. `_make_warmup_preloader` 는 `tf.is_intraday()`
  일 때만 거른다.
- **왜 프리로드도 같이 거르는가**: 워밍업 프리로드(Phase 4-1 ①)와 라이브 틱 집계가
  갈리면, 지표의 워밍업 구간과 라이브 구간이 서로 다른 데이터로 계산된다.
  `src/qus/cli.py` 의 `_build_paper` 가 **같은 캘린더 객체**를 둘 다에 넘긴다.
- **리플레이는 필터를 끈다**: `tests/integration/test_symmetry.py` 는 캘린더를 주지
  않는다. 대칭성 테스트의 봉은 이미 정규장 데이터이고, 여기에 캘린더를 끼우면
  검증 대상이 아닌 것이 검증에 섞인다.
- **조용히 버리지 않는다**: `TickAggregatedBarSource.extended_ticks_dropped` 로 세고,
  장 안↔밖 전이에서만 로그를 한 줄 남긴다(틱마다 남기면 개장 전 몇 시간 동안
  로그가 폭발한다).

교훈: **문서에만 있고 코드에 없는 규칙은 규칙이 아니다.** §4 는 Phase 0 부터 있었고
아무도 어기지 않는다고 믿었지만, 실제로는 한 번도 지켜진 적이 없었다.

---

## D-017. TA-Lib 전 함수를 별도 포트로 노출한다 — numpy 짝은 만들지 않는다

`docs/TALIB_FULL_HANDOFF.md` 가 제시한 **옵션 B** 를 사용자가 골랐고, 그대로 구현했다
(2026-07-26). D-015 가 캔들패턴에 적용한 판단을 지표 전체로 확장한 것이다.

**결정: `TalibFunctionSet` 을 신설한다. `IndicatorSet` 은 건드리지 않는다.**

| | numpy 짝 | 1e-9 보증 | 없으면 |
|---|---|---|---|
| `IndicatorSet` (13개) | 있음 | **있음** | — (항상 동작) |
| `CandlestickSet` (61패턴) | 없음 | 없음 | 그 전략만 실패 (D-015) |
| `TalibFunctionSet` (99함수) | 없음 | 없음 | 그 전략만 실패 |

**★ `IndicatorSet` 의 1e-9 보증은 13개에 한정된다.** `indicators.impl` 을 바꿔도
백테스트가 갈리지 않는다는 D-010 의 약속은 그 13개에만 해당하며, `kind="talib"` 을
쓴 전략은 **TA-Lib 이 필수다.** 이 경계를 흐리지 않는 것이 세 포트를 나눠 둔 이유다.

### 노출은 99개다 (161 이 아니다)

| 제외 | 개수 | 이유 |
|---|---|---|
| Pattern Recognition (`CDL*`) | 61 | `CandlestickSet` 이 이미 담당한다. 같은 함수가 두 곳에 나오면 사용자가 어느 쪽을 쓸지 알 수 없다 |
| `MAVP` | 1 | 입력으로 `periods` **계열**을 요구한다. 봉마다 다른 기간 배열을 OHLCV 에서 만들 수 없다 |

### 161개를 손으로 적지 않는다

`talib.abstract` 가 함수마다 입력 계열·파라미터·기본값·출력 개수·그룹을 전부 준다.
그래서 포트는 제네릭 4개(`names`/`info`/`lookback`/`call`)이고 어댑터에 지표 공식이
한 줄도 없다. 화면의 인자 입력칸도 같은 메타데이터로 자동 생성된다.

**워밍업도 `lookback` 을 그대로 쓴다.** 실측으로 우리가 손으로 유도해 둔 값과 일치했다:
RSI(14)=14, ADX(14)=27, MACD(12,26,9)=33, CCI(14)=13, OBV=0. `spec_warmup` 의 `+2`
규약(교차 판정에 유효값 두 개)도 그대로 맞는다 — lookback 이 L 이면 L+2 봉에서
인덱스 L, L+1 두 개가 유효하다.

### 확정한 표기와 파라미터 규약

| 항목 | 결정 |
|---|---|
| 이름 | **TA-Lib 표기 그대로.** `CCI`, 다중 출력은 `MACD.macdsignal`. `Operand.kind` 가 `indicator`/`talib` 로 갈리므로 `rsi` vs `RSI` 가 애매해지지 않는다. `ta.` 접두사를 붙이면 `.` 이 네임스페이스와 출력 성분 두 의미를 갖는다 |
| Math 그룹 | **전부 노출하고 그룹으로 필터한다.** `MAX`/`MIN`/`SUM`/`MINMAX` 는 `(close, timeperiod)` 를 받는 돈치안 채널 재료다 — 그룹 이름으로 자르면 쓸 만한 것까지 날아간다. 목록 길이는 화면 문제다 |
| `matype` | **저장은 정수(TA-Lib 계약), 화면은 이름 드롭다운.** `info()["param_enums"]` 가 0~8 ↔ SMA/EMA/... 표를 실어 보낸다 |
| 인자 범위 | 기존 지표의 "1 이상" 규칙을 **적용하지 않는다.** `matype=0` 은 SMA 를 뜻하는 유효한 값이다. 범위 판정은 값의 의미를 아는 어댑터가 한다 |
| 다중 출력 | 성분 없이 쓰면 **거부한다.** 조용히 첫 번째를 고르지 않는다 |

### 워밍업 때문에 생긴 구조 — `wants_talib_functions`

`warmup_bars` 는 `Strategy.__init__` 에서 확정된다(엔진이 프리로드 개수를 정할 때
읽으므로 나중에 바뀌면 안 된다). 그런데 TA-Lib 워밍업은 어댑터만 아는 `lookback`
이고 `core` 는 talib 을 import 할 수 없다 (D-001). `StrategyContext` 는 봉이 흐를 때
생기므로 그때는 늦다. → **규칙 전략은 생성자에서 포트를 받아야 한다.**

베이스 생성자에 인자를 더하는 것은 시도했다가 **되돌렸다**:
`test_전략은_브로커나_피드를_받지_않는다`(생성자를 `(params, timeframe)` 로 고정하는
가드레일, ARCHITECTURE §5)가 실패하고 `__init__` 을 정의한 모든 전략이 깨졌는데,
정작 그 인자가 필요한 것은 `RuleStrategy` 하나였다.

**결정:** 필요한 전략만 자기 생성자에 받고, `Strategy.wants_talib_functions`
(`ClassVar[bool]`, 기본 `False`)를 보고 구성 지점이 넘길지 결정한다.
`inspect.signature` 대신 플래그인 이유는 의도가 드러나기 때문이다.

경로가 둘인 것은 의도다: **생성자로 받은 것은 워밍업 계산 전용, 평가 시점의 접근은
`ctx.require_talib()`.** 둘이 같은 객체를 가리키게 하는 것은 구성 지점의 책임이다.

### 게이트 8 — 설치돼 있지 않으면 그룹이 시작되지 않는다

프리셋을 만들 때는 TA-Lib 이 있었어도 다른 기계에서 시작할 때는 없을 수 있다.
`qus.groups.check_runnable` 이 거부한다. 조용히 시작하면 세션이 장중에, 아무도
보고 있지 않을 때 죽는다.

- `talib_installed()` 은 `find_spec` 이 아니라 **실제 import** 를 시도한다. TA-Lib 은
  모듈이 있어도 C 라이브러리 로드에 실패할 수 있으므로, 세션 프로세스가 겪는 것과
  같은 조건이어야 게이트가 의미를 갖는다
- `raw_uses_talib()` 은 규칙을 **검증하지 않고** 종류만 훑는다. `parse_rules` 를 쓰면
  파싱 실패가 "TA-Lib 필요 여부"와 뒤섞여, 손으로 고친 YAML 하나가 시작 버튼을
  통째로 죽인다

### 실측으로 잡은 함정

| 함정 | 내용 |
|---|---|
| 반환 형태 | 단일 출력은 `ndarray`, 다중 출력은 `list[ndarray]`. 포트는 항상 `list[list[float]]` 로 감싼다 — 호출부가 함수마다 분기하면 출력이 1→2개로 바뀔 때 조용히 어긋난다 |
| int 파라미터 | `set_parameters(timeperiod=14.0)` 은 `TypeError`. JSON 왕복의 `14.0` 은 받고 `14.7` 은 **거부한다**(절삭하면 넣은 값과 도는 값이 달라진다) |
| 범위 위반 | `RSI(timeperiod=1)` 은 `set_parameters` 를 **통과하고** `lookback` 이 `-1` 이 되며, 실패는 호출 시점에 raw `Exception` 으로 터진다. 음수 lookback 을 거부하고 예외를 `ValidationError` 로 변환한다 |
| `MAXINDEX` | TA-Lib 이 int32 로 준다. 포트 규약은 float 다 |

### 곁가지로 고친 것 두 개

1. **`do_POST` 가 404 를 보내면서 요청 본문을 읽지 않았다.** HTTP/1.0 이라 즉시 닫히고,
   본문을 보내던 클라이언트는 404 대신 RST(`WinError 10053`)를 받는다.
   `scripts/check.sh` 가 전체 실행에서만 간헐 실패하던 원인이었다(단독 실행은 통과).
   → `_drain_body()` 로 응답 전에 본문을 읽어 버린다.
2. **JS 문법 검사가 휴리스틱뿐이었다.** 따옴표 개수를 세는 방식은 양방향으로 틀린다 —
   줄바꿈된 템플릿 리터럴(유효)이 걸리고, 괄호 불일치는 안 걸린다. `node --check` 로
   진짜 파서를 돌리는 테스트를 추가했다(node 없으면 skip). 이 페이지는 JS 문법 오류
   하나로 탭 버튼까지 죽은 전례가 두 번 있다.

---

## D-018. 그룹 실행 설정은 **티커별**이다 — 주문유형·TF·기간·비율·분할·매도조건

그룹이 "심볼 목록 + 전략 목록 + 공통 설정"이었는데, 종목마다 다르게 정해야 한다는
요구가 왔다 (2026-07-26). `TickerConfig` 를 도입하고 그룹 수준 설정은 `defaults` 로
내린다. 기존 형식은 티커로 펼쳐 계속 읽는다.

```yaml
cash: '100000'          # 비율(weight_pct)의 분모
defaults:               # 티커가 비워 두면 이것
  order_type: LIMIT
  timeframe: 1d
  start: '2026-07-01'
  end: '2026-12-31'
  weight_pct: '20'
tickers:
  - symbol: AAPL
    presets: [cci-reversion]      # 티커당 여러 개 (기존 동작 유지)
    weight_pct: '25'
    entry: {count: 3, trigger: drawdown, step_pct: '3'}
    exit:  {count: 2, trigger: signal,
            stop: true, strategy: true, end_of_window: true}
```

### 착수 전에 확정한 것 (사용자 답변)

| 항목 | 결정 |
|---|---|
| 분할 트리거 | **`signal`(신호 재발생)과 `drawdown`(추가 하락)을 고를 수 있게.** 매도에도 같은 규약 |
| 티커별 TF | 한 번에 다 한다 (→ `RoutedStrategy` 까지 완료, 세션 배선은 미완) |
| 비율의 분모 | **그룹 `cash`**. `risk.max_position_pct` 초과는 **거부**(축소 아님) |
| 종료일 | **종료일 전량 청산** |

### ★ 먼저 드러난 결함 — `order_type` 이 실행에 도달하지 않았다

`Group.order_type` 은 검증·저장·화면 표시·게이트 요약까지 전부 되는데
`SignalPlanner` 가 `MARKETABLE_LIMIT` 을 하드코딩하고 있었다. 두 유형은
`SimBroker._fill_price` 에서 **실제로 다르게 체결된다**(LIMIT 은 미체결 가능,
MARKETABLE_LIMIT 은 시가±슬리피지). 즉 화면에서 LIMIT 을 고른 그룹이 백테스트도
실전도 다른 체결 모델로 돌고 있었고, 주문은 정상적으로 나가므로 아무도 눈치채지
못한다. **티커별 주문유형을 만들기 전에 이걸 먼저 고쳤다** — 안 그러면 티커별
설정도 똑같이 장식이 된다 (D-016 의 교훈과 같은 종류).

### 통로는 하나다 — `SymbolPlan`

```
TickerConfig.to_plan() → Group.symbol_plans() → 엔진 plans= → SignalPlanner
```

비율·주문유형·분할·종료일을 **한 객체**에 모았다. 맵을 넷으로 나누면 심볼 하나를
이해하려고 네 곳을 봐야 하고, 배선에서 하나를 빠뜨려도 조용히 기본값으로 돈다.
비어 있는 값은 엔진 기본값을 쓰므로 그룹 없이 도는 백테스트가 그대로 동작한다.

설정 DTO(`groups.ScaleSpec`, YAML·문자열 Decimal)와 실행 타입
(`planner.ScaleRule`)은 분리하고 `to_rule()`/`to_plan()` 으로 건넌다.

### 분할 매수·매도

- `signal` — 전략이 같은 방향 신호를 다시 낼 때 다음 회차
- `drawdown` — **직전 회차 체결가**에서 `step_pct` 만큼 더 **떨어지면** 다음 회차
- `rise` — 직전 회차 체결가에서 `step_pct` 만큼 더 **오르면** 다음 회차

방향은 매수·매도와 무관하게 **트리거가 정한다.** 네 조합이 전부 뜻이 있다:

| | `drawdown` (더 떨어지면) | `rise` (더 오르면) |
|---|---|---|
| 매수 | 물타기 — 싸질수록 더 산다 | 불타기 — 오를수록 더 산다 |
| 매도 | 손실 축소 — 내려갈수록 덜어낸다 | 이익 실현 — 오를수록 덜어낸다 |

기준을 평단이 아니라 직전 체결가로 잡았다. 평단은 회차를 거듭할수록 따라 움직여
간격이 뭉개지고, 매도 쪽에서는 평단이 아예 변하지 않아 남은 회차가 연속 봉에서
전부 터진다.

**`count == 1`(기본)이면 예전 경로를 그대로 탄다.** 분할을 설정한 심볼만 목표 수량을
인식하는 새 경로로 간다 — 안 그러면 "보유가 있어도 매번 목표만큼 또 산다"는 현재
동작이 바뀌어 이미 돌려 둔 백테스트 결과가 전부 달라진다.

분할은 목표를 **나누는** 것이지 늘리는 것이 아니다. 목표(`weight_pct`)를 채웠으면
`target_reached` 로 거부한다. 회차 수량은 **비중을 나눈 뒤** 수량으로 바꾼다 —
수량을 나중에 나누면 lot 내림이 회차마다 다르게 튄다. 매도는 남은 수량이 한 회차
보다 적으면 전부 판다(자투리를 남기면 청산이 아니다).

**재진입 쿨다운은 손대지 않았다.** `reentry_cooldown_bars` 가 분할을 막을까 확인했더니
쿨다운은 `last_exit_bar_index` 가 있을 때만 걸리고 그 값은 SELL 체결에만 붙는다.
분할 매수 회차 사이에는 매도가 없으므로 자연히 면제된다 — 안전규칙에 예외를 뚫을
이유가 없었다.

**알려진 한계**: 회차 상태를 `StateStore` 에 저장하지 않아 세션 재시작 시 1회차부터
다시 센다. 위험한 방향은 아니다(매수는 목표가 상한, 매도는 결국 전량). 바뀌는 것은
몇 번에 나누느냐뿐이다.

### 종료일 청산 — 체결 시점의 한계를 명시한다

종료일부터 ① 새 진입을 막고 ② 보유가 있으면 전략 신호를 **청산 신호로 갈아끼운다**
(그대로 두면 분할 매도로 쪼개져 잔량이 남는다). 청산은 분할하지 않는다.

★ 사용자 요구는 "폐장 전 청산"이었으나 **이 신호도 같은 체결 모델을 탄다**
(봉 t 신호 → 봉 t+1 시가, D-008). 즉 종료일 봉에서 낸 청산은 다음 세션 시가에
체결된다. 특히 D1 은 폐장 후에 봉이 만들어지므로(`ScheduledBarSource`) 구조상
종료일 장중에 주문을 낼 수 없다. 이걸 바꾸려면 "종료일 하루 전 청산"으로 기간
해석을 바꾸거나 장중 시각 기반 주문 경로를 따로 만들어야 한다.

### 가드는 없애는 것이 아니라 옮기는 것 — `RoutedStrategy`

티커별 TF 는 "이 종목은 이 전략(1d), 저 종목은 저 전략(5m)"을 요구한다.
`CompositeStrategy` 는 전부 같은 TF 여야 하고 모든 봉을 모든 전략에 먹이므로 그 일을
할 수 없다. 둘을 합치지 않은 이유: 합치면 "모두에게 먹인다"와 "하나에게만 먹인다"가
한 코드에 섞이고, 분기를 잘못 타면 **한 종목에 주문이 두 번 나간다.**

베이스의 `on_bar` 가드는 `self.timeframe` / `self.warmup_bars` 하나를 본다. 라우터는
그 값이 종목마다 다르므로 `@self_guarded` 로 표시하고 **종목별로 다시 검사한다** —
최댓값 하나를 쓰면 워밍업이 긴 종목 때문에 짧은 종목이 계속 기다린다.

`Group.timeframe` / `order_type` 과 `RoutedStrategy.timeframe` 은 **섞여 있으면 예외**다.
대표값을 지어내면 세션이 그 값으로 봉을 요청해 다른 TF 종목이 엉뚱한 봉을 받는다.

### 세션 다중 TF — 완료 (임시 게이트 9는 제거됨)

`run_paper` 가 `BarRoute`(소스 + 심볼 + TF + 프리로드) 목록을 받는다. 라우트가
하나여도 같은 구조를 쓴다 — "하나면 이것, 여럿이면 저것" 분기를 만들면 다중 TF
경로만 조용히 낡는다. 모든 소스가 **같은 핸들러**로 들어오며 엔진은 봉이 어느
소스에서 왔는지 모른다(심볼별 히스토리로 알아서 나눈다).

프리로드도 라우트마다 따로 받는다. 조회 구간을 TF 로 역산하므로(`_warmup_lookback`)
5분봉과 일봉이 같은 조회를 쓸 수 없고, 워밍업 개수도 **그 TF 종목들의 최댓값**이다
(전체 최댓값을 쓰면 5분봉이 일봉 전략의 워밍업만큼 받는다).

그룹 전략은 `RoutedStrategy` 로 만든다. 한 티커에 프리셋이 여럿이면 그 티커의
라우트에 `CompositeStrategy` 를 넣는다 — 신호 합치기 규칙(종목당 하나)이 거기 있고,
그게 없으면 같은 봉에서 주문이 두 번 나간다.

### ★ 그 과정에서 잡은 D-008 위반

`_build_paper` 가 **항상 `TickAggregatedBarSource`** 를 썼고 `ScheduledBarSource` 는
CLI 경로에서 한 번도 쓰이지 않았다. 즉 `timeframe: 1d` 그룹이 **틱을 모아 일봉을
만들고 있었다** — D-008 이 ★가장 중요★ 로 표시하며 금지한 바로 그 동작이다.
문서에는 Phase 3 부터 있었지만 코드에는 없었다(D-016 과 같은 종류의 사고).

`_make_bar_source(tf, ...)` 하나가 고르고, **테스트가 `_build_paper` 의 소스 문자열을
검사해 우회를 막는다.** 일봉 경로는 `market.session` 설정과 무관하게 캘린더를 만든다
— 그 설정은 "장중 봉을 정규장 틱만으로 만들 것인가"(D-016)이지 "일봉을 언제 받을
것인가"가 아니다. 벤더도 `data.daily_vendor`(yfinance)를 쓴다. 분봉 벤더(Alpaca
무료)로 일봉을 받으면 2020년 이후만 온다 (D-011).

---

## D-019. 백테스트는 **자바가 한다**. 파이썬 백테스트는 전부 주석 처리해 막았다

(2026-08-02) 전략 탐색·검증은 `Quant_with_java` 가 맡고, 이 프로그램은 **집행**만
한다. 자바에서 전략을 고르고, 그 규칙을 여기 빌더로 옮겨 적고, 여기서 실행한다.

### 왜 남겨두면 안 되나

두 곳에 백테스트가 있으면 **체결 모델이 갈린다.** 파이썬 백테스트에는 리스크·
증거금 계층이 없어(`BacktestEngine(risk=None)`) 같은 전략도 다르게 나오고, 그
결과를 근거로 자동매매를 돌리면 자바에서 본 성적과 다른 것을 실행하게 된다.
이 워크플로를 고른 이유가 바로 그것을 없애기 위해서다.

"돌릴 수는 있지만 쓰지 마세요"는 지켜지지 않는다. 입구를 닫는다.

### 무엇을 막았나

| | |
|---|---|
| 모듈 | `engine/backtest.py`, `adapters/broker/sim_broker.py`, `research/*` |
| 입구 | `cli backtest`(서브커맨드에서 제거), `POST /api/backtest`(라우트 목록에서 제거) |
| 서비스 | `Dashboard.backtest`, `service.run_backtest`, `BacktestRequest` |
| 테스트 | 위 대상 전용 216개 + 대칭성 테스트 |

### 삭제가 아니라 주석 처리다

되돌릴 수 있어야 한다. 각 파일 맨 위에 이유와 "아래는 원본이다" 배너를 두고,
그 아래 원본 전체를 `#` 로 접두했다. 주석만 걷어내면 복구된다.

### ★ 게이트 5는 그대로다

`groups.check_runnable` 의 게이트 5("검증된 프리셋만 자동매매에 넣을 수 있다")는
**손대지 않았다.** `Preset.backtest` 가 비어 있으면 그룹에 못 들어간다. 그 기록을
이제 자바가 채운다 — `POST /api/presets/import-backtest` 는 살아 있고, 기록에
출처가 `java` 로 남는다. 게이트를 연 것이 아니라 **채우는 쪽을 바꾼 것**이다.

### 그러면 "전략대로 매매되는가"는 무엇이 보증하나

`tests/integration/test_live_execution.py` 다. **실제로 주문을 내는 엔진**에 봉을
넣고, 사람이 손으로 적은 기대 주문과 맞춰 본다.

예전의 대칭성 테스트(`BacktestEngine` 과 `LiveEngine` 의 digest 비교)는 두 엔진이
**서로** 일치하는지만 증명했다 — 나란히 틀려도 통과한다. 비교 대상이 다른 구현이
아니라 사람이 계산한 기대값이라는 점에서 지금이 더 강하다.

백테스트를 구동기로 쓰던 테스트들(주문유형·티커 비율·매매 종료일·빌더 등가성·
TA-Lib 주입)은 `tests/fakes/replay_broker.py` 의 `run_replay()` 로 옮겼다.

---

## D-020. 차트 패턴 20종은 **별도 포트**이고, 선택 포트가 아니다

(2026-08-02) 자바 `backtest.rule.pattern` 의 20종을
`src/qus/adapters/indicators/chart_patterns.py` 로 옮기고 `ChartPatternSet` 포트
뒤에 뒀다. 전략 빌더에서 `kind="pattern"` 으로 쓴다.

### `CandlestickSet`(D-015)·`TalibFunctionSet`(D-017)과 다른 점

그 둘은 TA-Lib 이 없으면 `None` 인 **선택 포트**다. 이쪽 구현은 표준 라이브러리만
쓰므로 **언제나 주입할 수 있다.** 그래서 `None` 이면 설치 문제가 아니라 **배선을
빠뜨린 것**이고, 안내 문구도 "설치할 것"이 아니라 "`patterns=` 를 넘길 것"이다.

`StrategyContext.patterns` 를 그래도 `| None` 으로 둔 이유는 구성 지점이 여럿이기
때문이다. 빠뜨렸을 때 **워밍업 계산과 평가 양쪽이 예외를 던진다** — 어림값으로
때우면 "패턴 조건이 한 번도 참이 되지 않는 전략"이 되고, 전략이 틀린 건지 배선이
빠진 건지 구분할 수 없다. 워밍업은 `__init__` 에서 확정되므로 배선을 빠뜨린 규칙
전략은 **생성 시점에** 터진다. 엔진까지 가지 못한다.

### 파라미터를 자바 그대로 둔다

기본값·비교 방향·경계(`>=` vs `>`)까지 원본을 따른다. 하나라도 다르면 자바에서
고른 전략이 여기서 **다르게 판정된다.** 눈에 띄는 것들은 코드에 주석으로 못박고
테스트로 고정했다(깃발 반등률의 분모가 저가인 것, 페넌트 깃대가 직전 10봉 고정인
것, 컵 림 허용 오차 3% 가 하드코딩인 것 등).

같은 이유로 오타난 인자를 **거부한다.** `lookbackBars` 를 `lookback_bars` 로 적으면
조용히 기본값으로 도는 다른 전략이 된다. `create_preset` 도 저장 시점에 본다 —
자동매매를 시작한 뒤에 터지면 "전략이 신호를 안 낸다"로 보인다.

### 워밍업은 패턴이 알려주는 값을 쓴다

패턴마다 시작 가드가 다르다(`lookbackBars` 가 아닌 것들이 있다: 깃발은
`poleMaxBars + flagMaxBars + 3`, 페넌트는 `pennantMaxBars + 15`, 컵앤핸들은
`cupMinBars + handleMaxBars + 2`, 다이아몬드는 `lookbackBars + 3`). 어림잡으면
지표가 아직 없는 구간에서 신호가 난다 — D-017 이 TA-Lib `lookback` 에 대해 한
판단과 같다.
