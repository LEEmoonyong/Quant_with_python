# ROADMAP.md — 실행 계획

> `docs/DECISIONS.md` 가 이 문서보다 우선한다. 충돌하면 그쪽이 정답이다.
> **규칙: Phase를 건너뛰지 않는다.** 각 Phase의 "완료 조건(DoD)"을 전부 만족해야 다음으로 간다.
> 태스크를 끝낼 때마다 이 파일의 체크박스를 갱신하고, `CLAUDE.md`의 "현재 상태"를 수정한다.
> 각 Phase 시작 시 Claude Code 세션을 새로 시작(`/clear`)하고 이 문서의 해당 Phase만 읽는 것을 권장.

---

## Phase 0 — 뼈대 (예상 1~2일)

- [x] `uv init`, `pyproject.toml` (Python 3.11, ruff, mypy, pytest, structlog, pydantic-settings, numpy / talib는 optional extra)
- [x] `docs/ARCHITECTURE.md` §2 디렉터리 구조 그대로 빈 패키지 생성
- [x] `src/qus/core/errors.py`
- [x] `src/qus/core/models.py`: Timeframe, Bar, Tick, Signal, Order, Fill, Position + Enum 전부
- [x] `src/qus/core/ports.py` (Protocol 시그니처만, 구현 없음. `MarketCalendar`·`BarSource` 포함)
- [x] `src/qus/core/clock.py`: **순수 시간 계산만** — `floor_to_timeframe`, `next_bar_open`, `ensure_utc`. 캘린더 데이터 없음 (D-002)
- [x] `tests/fakes/fixed_calendar.py`: 고정 세션을 반환하는 가짜 `MarketCalendar`. core 테스트는 이것만 쓴다
- [x] `src/qus/config.py`: 설정 로더 + `.env` + `config/settings.yaml` 병합 → frozen dataclass (D-005)
- [x] CI 대용 검사 스크립트 = ruff + mypy + pytest + **core 순수성 검사** (`tests/unit/test_core_purity.py`)
      `scripts/check.ps1` (Windows) + `scripts/check.sh` (bash) 두 개를 둔다. `make` 는 쓰지 않는다 —
      Windows에 기본 설치되어 있지 않아 개발 머신에서 바로 실행되지 않는다.
- [x] `models.py` 단위 테스트 (Timeframe 경계, Decimal 정밀도, tz-aware 강제)

**DoD**:
- `uv run pytest` 통과
- **`src/qus/core/` 에 numpy 외 외부 import 0개** (pandas도 금지, D-001). 이걸 눈이 아니라 **테스트로** 검사한다
- `MarketCalendar` 포트가 정의되어 있고, 가짜 구현으로 `core` 테스트가 통과한다 (D-002)
- `Timeframe.M5`로 임의 시각의 봉 시작 시각을 정확히 계산

> `pmc_calendar.py` 실제 구현은 **Phase 1** 로 미룬다.

---

## Phase 1 — 데이터 파이프라인 (예상 3~5일)

- [x] `src/qus/adapters/calendar/pmc_calendar.py`: `MarketCalendar` 구현 (`pandas_market_calendars` XNYS). Phase 0에서 이월 (D-002)
- [x] `src/qus/adapters/store/duckdb_repo.py`: `BarRepository` 구현 (Parquet 파티션 쓰기/읽기, `source`·`ingested_at` 포함)
- [x] `src/qus/adapters/data/stooq_rest.py`: **깊은 과거 일봉 백필** (키 불필요, 수정주가) (D-009)
- [x] `src/qus/adapters/data/vendor_rest.py`: Alpaca REST로 최근 일봉/분봉 백필 (페이지네이션, 재시도, 레이트리밋)
- [x] **벤더 교차검증 스크립트**: 겹치는 구간의 종가 비교, 괴리 리포트 (D-009)
- [x] `src/qus/cli.py data sync` 명령: 심볼 리스트 × 타임프레임 증분 수집
- [x] 데이터 무결성 검증: 중복 ts, 역순 ts, 이상 갭 탐지 → `gaps` 테이블 기록
- [x] 수정주가 처리 (분할/배당) + `BarRepository.resync_adjusted(symbol)` 주 1회 (D-008)
- [x] 유니버스 정의: S&P500 + 나스닥100 심볼 리스트를 `config/universe.yaml`로 관리

**DoD**: AAPL 일봉 10년치가 로컬에 저장되고 재실행 시 증분만 받는다. 임의 구간 `load()`가 500ms 이내.
**저장된 각 봉에 `source` 컬럼이 있으며, 두 벤더가 겹치는 구간에서 종가가 0.5% 이내로 일치한다.** (D-009)

---

## Phase 2 — 백테스트 + 리서치 (예상 5~7일)

- [x] `src/qus/adapters/indicators/numpy_set.py`: `IndicatorSet` **기본 구현** (numpy만, 와일더 스무딩) (D-010)
- [x] `src/qus/adapters/indicators/talib_set.py`: optional extra 구현 + **두 구현 출력 `1e-9` 이내 일치 교차검증 테스트** (미설치 시 skip)
- [x] `src/qus/core/strategy/base.py` (ABC) + `sma_cross.py`, `rsi_reversion.py`
- [x] `src/qus/core/portfolio.py`, `src/qus/core/sizing.py` (결과가 항상 `Decimal` 임을 테스트, D-007)
- [x] `src/qus/adapters/broker/sim_broker.py`: ARCHITECTURE §9 체결 모델대로 구현
- [x] `src/qus/engine/backtest.py`: 봉 루프, look-ahead 차단 검증 테스트 포함
- [x] `src/qus/research/report.py`: QuantStats HTML 리포트 (CAGR/Sharpe/MDD/승률/거래내역)
- [x] `src/qus/research/sweep.py`: vectorbt로 파라미터 그리드 서치 + 결과 히트맵
- [x] Walk-forward 분할 유틸 (in-sample/out-of-sample)

**DoD**: `backtest --strategy sma_cross --symbol AAPL --tf 1d`가 리포트 HTML을 생성. **look-ahead 테스트 통과**(미래 봉 접근 시 예외). 동일 시드 2회 실행 결과가 완전 일치.

---

## Phase 3 — 실행 엔진 + 리스크 (예상 5~7일)

- [x] `src/qus/core/aggregator.py`: BarAggregator (부분 봉 폐기, 타이머 기반 강제 마감, 빈 봉 처리)
- [x] `src/qus/core/risk.py`: SPEC §5 규칙 **8개** 전부 구현 (AND 조건, 거부 사유 구조화 로그) (D-006)
- [x] `src/qus/adapters/data/tick_bar_source.py`: `TickAggregatedBarSource` (M1~H1) (D-008)
- [x] `src/qus/adapters/data/scheduled_bar_source.py`: `ScheduledBarSource` (D1/W1) — 폐장 감지 + 지연 후 벤더 일봉 조회 (D-008)
- [x] `src/qus/engine/events.py`: EventBus (asyncio)
- [x] `src/qus/engine/live.py`: LiveEngine 골격 (`BarSource` 포트만 안다. 아직 실브로커 없음)
- [x] `src/qus/adapters/data/replay_feed.py`: 과거 봉/틱을 실시간처럼 흘리는 피드
- [x] `src/qus/adapters/store/sqlite_state.py`: StateStore 구현
- [x] **대칭성 검증 테스트**: BacktestEngine vs LiveEngine+ReplayFeed 거래 내역 일치

**DoD**: 위 대칭성 테스트가 통과. 킬스위치·일일손실한도 각각의 단위 테스트 존재. 프로세스 강제 종료 후 재시작 시 포지션 복구.
**`ScheduledBarSource` 의 D1 경로 테스트 통과** — 폐장 감지 → 지연 → 벤더 조회 → `is_final=True` 발행 (D-008).

---

## Phase 4 — KIS 연동 + 페이퍼 트레이딩 (예상 7~10일, **가장 오래 걸림**)

- [x] `src/qus/adapters/kis/ratelimit.py`: 토큰 버킷 (`degrade()`/`restore()` 로 유량 자동 하향·복구, KIS_NOTES §6)
- [x] `src/qus/adapters/kis/auth.py`: TokenManager (SQLite 캐시, 만료 임박 시에만 갱신, KST 만료 파싱, KIS_NOTES §9)
- [x] `src/qus/adapters/kis/rest.py`: 조회(잔고·체결내역·현금) + **주문 전송(매수·매도·취소)**. UNKNOWN(타임아웃·비200·전송오류) 경로 우선 구현 — 재시도 없이 OrderStateUnknown, rt_cd 거부는 OrderRejected. 타임아웃 시 중복 주문 방지 테스트로 증명. 현재가는 모의 미지원이라 Alpaca 사용(KIS_NOTES §15)
- [x] `src/qus/adapters/kis/ws.py`: 웹소켓 + 지수백오프 재연결 + 구독 자동 복구 + 하트비트(PINGPONG) + 프레임 파싱/AES-256-CBC 복호화(§18). 순수 파이썬 AES(`_aes.py`, NIST 벡터 검증). codec.decode_execution_report(§18-2)로 체결통보→ExecutionEvent
- [x] `src/qus/adapters/kis/codec.py`: 응답 → 도메인 모델 변환 (주문 요청/응답, 잔고→Position, 체결내역→ExecutionRecord, 거래소코드·TR ID. 정정취소·현재가 디코딩은 해당 스펙 도착 시 추가, KIS_NOTES §11-14)
- [x] `src/qus/adapters/broker/kis_broker.py`: `BrokerPort` 구현 + **UNKNOWN 상태 처리**(심볼 차단·입양·재시작복구) + reconciliation(체결내역 대조·미접수 확정·포지션 드리프트 경보). 체결통보는 apply_execution 으로 수신(1차), reconcile 은 보정망
- [x] `src/qus/adapters/data/alpaca_feed.py`: 무료 WebSocket 시세 (v2 IEX/SIP, 재연결+구독복구, Decimal 가격)
- [x] `src/qus/adapters/data/kis_feed.py`: KIS 웹소켓 시세(HDFSCNT0) + `is_delayed` 판정. 실전 전용(모의 미지원). 접속키 발급기(`auth.ApprovalManager`, /oauth2/Approval §19) 포함. codec.decode_price_tick(§18-1, LAST 형식·틱 시각은 실전 검증 필요 §20)
- [x] `src/qus/cli.py paper` 명령 (Alpaca 시세 → TickAggregatedBarSource → LiveEngine → KISBroker, KIS 체결통보 ws → apply_execution, reconcile 루프, 킬스위치·SIGINT 종료). `engine.on_broker_fill` 로 실브로커 비동기 체결 반영. KIS_ENV=paper 게이트. 실행은 멈춤 지점 #2
- [ ] **모의투자 계좌로 최소 4주 무중단 운영**

**DoD**: 4주간 크래시 0회. 재연결 후 구독 복구가 로그로 확인됨. 로컬 포지션과 KIS 잔고가 매일 장 마감 시 일치. 레이트리밋 에러 0회.

> ⚠️ 이 Phase에서 나오는 버그가 전체의 70%다. 서두르지 말 것.

---

## Phase 4.5 (=Phase 4-1) — 페이퍼/리서치 계층 실전급 다듬기

> 상세·설계·DoD·인수인계는 `docs/PHASE4-1_HANDOFF.md`. Phase 5 진입 전 다리.
> 실전(Phase 5)·고급(Phase 6)의 **선행조건**이며 상충하지 않는다 (핸드오프 §4).

- [x] ① **워밍업 프리로드**: 시작 시 최근 봉을 불러와 즉시 워밍업 완료 → 대기 없이 차트 신호 실시간화. `src/qus/engine/live.py` 의 `LiveEngine.preload_warmup`(주문 없이 히스토리·on_start 시딩, planner/submit 미경유) + `src/qus/engine/paper.py run_paper(preload=...)` 배선 + `src/qus/cli.py` 의 `_make_warmup_preloader`(Alpaca REST, warmup+10봉). 프리로드 실패는 세션을 막지 않는다(워밍업 없이 계속). 테스트 `tests/unit/test_warmup_preload.py`
- [x] ② **QuantStats**: optional extra `report` 로 추가(D-014, `uv sync --extra report`). `src/qus/research/report.py _try_quantstats` 가 **matplotlib 을 Agg 로 고정** — 기본 Tk 백엔드가 헤드리스에서 TclError 로 죽어 설치하고도 조용히 폴백하던 것을 잡았다. "폴백 아님"을 증명하는 테스트 2개 추가(미설치 시 skip). 실측: `cli backtest` 가 renderer=quantstats 로 993KB·차트 12개 tearsheet 생성
- [x] ③ **지표/전략 확장**: `IndicatorSet` 에 `bbands`·`stoch`·`adx` 추가 — numpy·talib 양쪽 구현 + 1e-9 교차검증(경계·횡보 포함). 캔들패턴은 **별도 옵셔널 포트 `CandlestickSet`** 으로 분리(D-015), 구현 `src/qus/adapters/indicators/talib_candles.py`(61패턴), `StrategyContext.candles`/`require_candles()` 배선. 새 전략 `bollinger_reversion`·`macd_cross` 등록 + 실제 백테스트 동작 확인. TA-Lib 은 optional extra 유지(D-010)
- [x] ④ **다종목·거래소** (3커밋): **④-a** `config/exchanges.yaml` + `src/qus/exchanges.py` — 심볼→거래소 매핑, `KISBroker`·`KisFeed` 의 **기본값 NASDAQ 제거**(미등록 심볼은 주문 거부). ARCA/BATS 는 KIS 코드 미확인이라 미지원(추측 금지). **④-b** 두 엔진 종목별 히스토리 라우팅(`_histories: dict[str, list[Bar]]`), 심볼별 `on_start`, marks 누적, `BacktestResult.symbols`. 기존 전략 무수정. 리팩터 **전에** 박은 digest 상수 + 2종목 대칭성 테스트로 방어. **④-c** `KisFeed.subscribe` 동시구독 상한 강제(누적 계산)

**DoD**: ① 프리로드 후 주문 0건·on_start 호출·첫 라이브봉 신호 가능. ② renderer=quantstats. ③ 새 지표 교차검증·새 전략 백테스트. ④ 2종목 페이퍼 동작·대칭성 유지·거래소 인코딩 정확. 매 태스크 `check.sh` ALL PASS. `KIS_ENV=paper` 불변.

---

## Phase 5 — 실전 소액 (예상 무기한)

- [ ] `LIVE_TRADING_ENABLED` 이중 확인 게이트 + CLI 확인 프롬프트
- [ ] 실전 도메인 전환, 실시간 시세 신청 상태 확인 로직
- [ ] 알림(디스코드/텔레그램 웹훅): 주문·체결·리스크 발동·예외
- [ ] 일일 리포트 자동 생성
- [ ] **일봉 전략, 최대 손실 감당 가능한 금액으로만 시작**

**DoD**: 1개월 실전 운영에서 페이퍼 결과와 체결 가격 괴리가 예상 슬리피지 범위 내.

---

## Phase 6 이후 (선택)

- [ ] 분봉 전략 실전 투입 (실시간 시세 유료 신청 후)
- [ ] nautilus_trader 백엔드 어댑터 추가 검토
- [ ] 포트폴리오 최적화(리스크 패리티, 켈리 비중)
- [ ] 웹 대시보드 (FastAPI + React)

---

## 공통 완료 조건 (모든 Phase)

1. `ruff check` / `mypy src/` 에러 0
2. 새 코드에 단위 테스트 존재
3. `src/qus/core/`에 numpy 외 외부 라이브러리 import 없음 (pandas 포함 금지, D-001)
4. 비밀키가 코드/로그에 노출되지 않음
5. `docs/`가 실제 코드와 일치 (달라졌으면 문서를 고친다)
