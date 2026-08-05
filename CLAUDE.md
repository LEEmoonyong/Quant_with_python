# CLAUDE.md — 프로젝트 상시 규칙

> 이 파일은 Claude Code가 매 턴 로드한다. **짧게 유지할 것.**
> 상세 내용은 `docs/` 안에 있으며, 필요할 때만 읽는다.

---

## 0. 프로젝트 한 줄 정의

**미국 주식 전용 파이썬 자동매매 집행 시스템.**
페이퍼 트레이딩 · 실전 자동매매를 **동일한 전략 코드**로 실행한다.
주문 체결은 한국투자증권(KIS) Open API, 시세는 교체 가능한 별도 피드.
**백테스트는 하지 않는다** — 전략 탐색·검증은 자바 프로그램이 맡는다 (D-019).

## 1. 문서 지도 (필요할 때만 읽기)

| 파일 | 언제 읽나 |
|---|---|
| `docs/SPEC.md` | 요구사항·제약·비기능 요건이 헷갈릴 때 |
| `docs/ARCHITECTURE.md` | 새 모듈/클래스/인터페이스를 만들기 **전에 반드시** |
| `docs/ROADMAP.md` | 다음에 뭘 할지 정할 때. Phase 순서 준수 |
| `docs/DECISIONS.md` | **항상 우선.** 다른 문서와 충돌하면 이쪽이 정답 |
| `docs/KIS_NOTES.md` | KIS API 어댑터를 건드릴 때 |
| `docs/PHASE4_HANDOFF.md` | **Phase 4 를 시작할 때 반드시.** 물어볼 KIS 스펙 목록·진행 순서·멈춤 지점 |
| `docs/JAVA_RULE_PARITY.md` | **자바에서 고른 전략을 옮겨 적을 때.** 규칙별 파이썬 표현과 못 옮기는 것 |
| `docs/JAVA_TTM_FIX_TASK.md` | 자바 PER 결함을 고칠 때 붙여넣을 프롬프트 |
| `docs/JAVA_RULE_EXPORT_TASK.md` | 자바에 "파이썬용 규칙 복사"를 만들 때 붙여넣을 프롬프트 |
| `.env.example` | 환경변수 키 이름 확인 |

## 2. 절대 규칙 (위반 시 되돌릴 것)

1. **`src/qus/core/` 는 외부 라이브러리를 import 하지 않는다.** (D-001)
   허용: 표준 라이브러리, `numpy`, `src/qus/core/` 하위 모듈. 그 외 전부 금지.
   **`pandas` 도 제외한다.** 도메인 객체는 `Bar` 리스트이지 DataFrame이 아니다.
   (pandas, talib, requests, websockets, vectorbt, KIS SDK → 전부 `src/qus/adapters/`)
2. **전략은 `Bar`/`Tick` 객체만 받는다.** DataFrame 전체를 넘기거나 브로커를 직접 호출하지 않는다.
3. **모든 시각은 UTC `datetime`(tz-aware).** naive datetime 금지. 표시할 때만 변환.
4. **가격·수량은 `Decimal`.** float로 주문 수량/금액 계산 금지.
5. **마감된 봉에서만 신호를 낸다.** 진행 중인 봉으로 지표 계산 금지(리페인팅).
6. **실계좌 주문 코드는 `LIVE_TRADING_ENABLED=true` + 명시적 확인 없이는 실행 경로에 들어가지 않는다.**
7. **backtrader를 의존성에 추가하지 않는다** (GPL-3.0 전염). 참고용 코드 복사도 금지.
8. **비밀키를 코드/로그/커밋에 넣지 않는다.** 전부 `.env` 경유. 로그 출력 시 마스킹.

## 3. 작업 방식

- **한 번에 한 Phase, 한 Phase 안에서 한 태스크.** `docs/ROADMAP.md`의 체크박스를 순서대로 처리하고, 끝나면 그 파일의 체크박스를 직접 갱신한다.
- **테스트 먼저.** 새 기능은 실패하는 테스트 → 구현 → 통과 순서.
- **커밋은 작게.** 태스크 1개 = 커밋 1개. 커밋 메시지는 `feat(core): ...`, `fix(adapters/kis): ...` 형식.
- **문서에서 경로를 축약하지 않는다.** 항상 `src/qus/core/...` 처럼 전체 경로로 쓴다. (D-004)
- **인터페이스를 먼저 확정하고 구현한다.** 새 포트(Protocol)는 `docs/ARCHITECTURE.md`에 시그니처를 추가한 뒤 코드를 쓴다.
- **모르는 KIS 응답 스펙을 추측하지 않는다.** 스펙이 불확실하면 코드를 쓰지 말고 사용자에게 물어본다. 잘못된 필드명으로 주문 로직을 만드는 것이 가장 비싼 실수다.
- **큰 리팩터링 전에 계획을 먼저 제시하고 승인을 받는다.**

## 4. 명령어

```bash
uv sync                        # 의존성 설치
uv run pytest                  # 전체 테스트
uv run pytest -m "not slow"    # 빠른 테스트만
uv run ruff check --fix . && uv run ruff format .
uv run mypy src/
uv run python -m qus.cli paper --strategy sma_cross --symbols AAPL,MSFT --tf 5m
uv run python -m qus.cli paper --group my_group   # 그룹 설정이 CLI 인자를 덮어쓴다
uv run python -m qus.cli data sync --symbols AAPL,MSFT --tf 1d --from 2015-01-01
uv run python -m qus.cli web                      # 로컬 대시보드 (읽기 + 주문 + 그룹 실행)
# `backtest` 는 막았다 (D-019). `live` 라는 명령은 없다 — 실계좌는 `.env` 의
# KIS_ENV=live + LIVE_TRADING_ENABLED=true 로 같은 `paper` 경로가 전환된다.
```

## 5. 기술 스택 (확정)

- Python 3.11+ / 패키지 관리 `uv` / 린트 `ruff` / 타입 `mypy` (strict on `src/qus/core`)
- 저장소: **DuckDB + Parquet** (`data/parquet/{symbol}/{tf}/{yyyy}.parquet`)
- 지표: **`NumpyIndicators` 기본**, TA-Lib은 optional extra (`uv sync --extra talib`). (D-010)
  둘 다 `src/qus/adapters/indicators/` 의 `IndicatorSet` 뒤에 있다. 선택은 `config/settings.yaml` 의 `indicators.impl`.
- 리서치 스윕·성과 리포트: **막아뒀다** (D-019). 자바가 한다. `src/qus/research/*` 와
  `src/qus/engine/backtest.py` 는 주석 처리된 채 남아 있다 (D-012·D-014 는 그 시절 기록).
- 실행 엔진: **자체 이벤트 루프** (Phase 3에서 구현). nautilus_trader는 Phase 6 이후 선택지로만 검토.
- 주문/체결/잔고: **KIS Open API** (REST + WebSocket)
- 시세: `MarketDataFeed` 포트 뒤에 Alpaca(무료, 개발용) / KIS(실전) 어댑터
- 봉 공급: `BarSource` 포트. **M1~H1은 틱 집계, D1/W1은 폐장 후 벤더 일봉.** 라이브 D1을 틱으로 만들지 않는다. (D-008)
- 과거 일봉: Stooq(깊은 과거) + Alpaca(최근). 모든 봉에 `source` 기록. (D-009)

## 6. 코드 스타일

- 모든 public 함수에 타입 힌트. `Any` 사용 시 이유를 주석으로.
- 도메인 객체는 `@dataclass(frozen=True, slots=True)`.
- **포트는 `typing.Protocol` 로 정의한다. ABC는 공통 로직을 가진 도메인 베이스 클래스에만 쓴다.** (D-003)
  포트 = 어댑터가 구현하고 core가 소비하는 것 → Protocol. `Strategy` 처럼 상속으로 코드를 재사용하는 것 → ABC.
- 예외는 `src/qus/core/errors.py`에 정의된 것만 raise. 어댑터 예외는 도메인 예외로 변환해서 올린다.
- 로깅은 `structlog`, 구조화 필드 사용. `print()` 금지.
- 주석과 docstring은 한국어, 식별자·타입·로그 메시지는 영어.

## 7. 현재 상태

<!-- Claude Code가 Phase를 끝낼 때마다 이 줄만 갱신한다 -->
**Phase: 4-1 완료 (①~④). 테스트 1284개 통과.** `bash scripts/check.sh` ALL PASS.
Phase 4 코딩(1~10) + Phase 4-1 4개 작업이 끝났다:
① 워밍업 프리로드(`LiveEngine.preload_warmup`, 주문 없이 시딩) — 실측으로 2.6시간 대기 제거.
② QuantStats tearsheet 정식화(optional extra `report`, matplotlib **Agg 고정** — D-014).
③ `bbands`·`stoch`·`adx` 추가(numpy·talib 1e-9 교차검증) + 캔들패턴 별도 포트 `CandlestickSet`(D-015)
+ 전략 `bollinger_reversion`·`macd_cross`. ④ 멀티심볼 엔진(종목별 히스토리) + 심볼→거래소 매핑
(`config/exchanges.yaml`, **기본값 NASDAQ 제거**) + WS 구독 상한 강제.
장중 봉은 정규장 틱만 집계한다(D-016).

**Phase 4-1 이후 (테스트 1520개):** 로컬 대시보드(`cli web`, 탭 8개) + 심볼 검색·거래소
자동해석(yfinance, ARCA 는 KIS 코드 미확인이라 제외) + 전략 4종 추가 + **조건 조합 전략
빌더**(`core/strategy/rules.py` — 지표를 엮어 설정만으로 전략을 만든다) + 전략 프리셋
(`config/strategies/*.yaml`, 저장은 바로 되고 **검증 기록이 있어야 그룹에 들어간다**) + 자동매매 그룹
(`config/groups/*.yaml`, 게이트 7개 + 세션 프로세스 시작·중지).

**모의계좌 첫 실주문 완료** (대시보드 수동 주문, 게이트 7개 통과). 그 외 실주문 없음.
`.env` 는 `KIS_ENV=paper` / `LIVE_TRADING_ENABLED=true` — **둘 다 참이어야 실전이므로
실계좌 게이트는 닫혀 있다.** 남은 것(코딩 아님): **모의투자 4주 무중단 운영.**
**Phase 5 진입 전 `docs/PHASE5_PRECHECK.md` 의 검증 항목을 실제로 통과해야 한다**
(§C 의 거래소 매핑·WS 상한은 코드 완료, §B-2 의 `HDFSCNT0` `LAST` 형식은 실전 전 필수).

**그룹 실행 설정이 티커별이 됐다 (D-018, 테스트 1735개).** 주문유형·TF·기간·비율·
분할 매수/매도·매도조건(손절/전략/종료일)을 티커마다 정한다. 통로는 `SymbolPlan`
하나이며 `TickerConfig.to_plan() → Group.symbol_plans() → 엔진 → SignalPlanner` 로 흐른다.
**세션이 TF 마다 봉 소스를 띄운다** — `run_paper` 가 `BarRoute` 목록을 받고 그룹
전략은 `RoutedStrategy` 로 만들어진다. 그 과정에서 **D-008 위반을 잡았다**:
`_build_paper` 가 항상 `TickAggregatedBarSource` 를 써서 `1d` 그룹이 틱으로 일봉을
만들고 있었다. 이제 `_make_bar_source(tf, ...)` 가 D1/W1 은 `ScheduledBarSource` 로
보낸다.

**TA-Lib 전 함수 노출 완료 (옵션 B ①~④, 테스트 1620개).** `TalibFunctionSet` 포트로
비패턴 **99함수**(161 - 패턴 61 - `MAVP` 1)를 노출하고 전략 빌더에서 조합한다 (D-017).
`talib.abstract` 메타데이터로 돌아 어댑터에 지표 공식이 없고, 워밍업은 `lookback` 을
그대로 쓴다. **`IndicatorSet`(13개)의 1e-9 보증은 그 13개에 한정**되며 `kind="talib"` 을
쓴 전략은 TA-Lib 필수다. 그룹 게이트가 **8개**로 늘었다(8번: 프리셋이 TA-Lib 을
요구하는데 설치돼 있는가).

## ★ 역할 분담이 바뀌었다 — 백테스트는 자바, 집행은 파이썬 (D-019, 테스트 1805개)

전략 탐색·검증은 `Quant_with_java` 가 한다. 자바에서 전략을 고르고, 그 규칙을
여기 빌더로 옮겨 적고, 여기서 실행한다. **파이썬 백테스트는 전부 주석 처리해
막았다**(삭제 아님 — 주석만 걷으면 복구된다):

- 모듈: `src/qus/engine/backtest.py`, `src/qus/adapters/broker/sim_broker.py`,
  `src/qus/research/*`
- 입구: `cli backtest`(서브커맨드에서 제거), `POST /api/backtest`(라우트에서 제거)
- 테스트 216개(대칭성 테스트 포함)

**게이트 5는 출처까지 본다.** 검증 기록이 없거나 **출처가 `java` 가 아니면**
자동매매에 못 들어간다. `import_backtest` 가 유일한 기록 생성 경로이고 항상
`source: "java"` 를 쓰므로, 출처가 없다는 것은 곧 없앤 파이썬 엔진에서 나왔다는
뜻이다 — 믿지 않기로 한 근거로 자동매매를 돌릴 수는 없다.

**세션이 죽으면 대시보드가 되살린다.** `sessions.supervise()` 가 판정하고
`start_supervisor()` 가 15초마다 부른다. 킬스위치·게이트 불통과·5회 초과면
되살리지 않는다. **재시작 횟수를 화면에 띄운다** — DoD 가 "4주간 크래시 0회"라
조용히 되살리면 그 조건을 확인할 수 없다. 대시보드가 꺼져 있으면 되살리지
못한다(그건 서버의 일이다).

**"전략대로 매매되는가"는 `tests/integration/test_live_execution.py` 가 보증한다.**
실제로 주문을 내는 엔진에 봉을 넣고 사람이 손으로 적은 기대 주문과 맞춰 본다.
백테스트를 구동기로 쓰던 테스트들은 `tests/fakes/replay_broker.py` 의
`run_replay()` 로 옮겼다.

**차트 패턴 20종 이식 완료 (D-020).** 자바 `backtest.rule.pattern` 을 그대로 옮겨
`ChartPatternSet` 포트 뒤에 뒀고, 빌더에서 `kind="pattern"` 으로 쓴다(성립하면
`±100` 이라 `const 0` 과 비교). **선택 포트가 아니다** — 표준 라이브러리만 쓰므로
`None` 이면 설치가 아니라 배선 누락이고, 그때 조용히 넘어가지 않고 예외를 던진다.
파라미터는 자바 기본값 그대로이며 오타난 인자는 프리셋 저장 시점에 거부한다.

**보호 청산 7종이 티커 설정에 있다:** 손절·익절·트레일링·최대보유기간 +
**ATR 배수 3종**(ATR손절·ATR트레일링·샹들리에, 자바 계산식 그대로).
`SignalPlanner.apply_protective` 가 순서대로 본다 — 손절 → ATR손절 → 트레일링 →
ATR트레일링 → 샹들리에 → 익절 → 보유기간. **ATR 배수는 퍼센트가 아니라 배수다.**

**자바 규칙을 여기서 전부 적을 수 있는가 → `docs/JAVA_RULE_PARITY.md`.**
캔들패턴 61종(`kind="candle"`)·평균거래량(`window:avg_volume`)·구간 배수(`mult`)·
재무 PER/EPS(`kind="fundamental"`, FMP)를 더해 **자바 화면 179개 + 지표 조합
48묶음이 전부 옮겨진다 — 못 옮기는 것이 없다.**

마지막 4개(INSIDE_BAR_BREAKOUT · HIGHER_HIGH_BREAKOUT · OBV_RISING · ATR_RATIO)는
피연산자에 `offset`(N봉 전의 값)·`mult`(배수)를 더해 닫혔다. 둘 다 `args` 가 아니라
**피연산자 최상위 키**다. `tests/unit/test_java_parity.py` 가 표를 검증한다.

**★ 표를 보고 옮겨 적지 않는 것이 가장 안전하다.** 자바의 "파이썬용 규칙 복사"
(`GET /api/strategies/user/{id}/python-rules`)로 뽑은 JSON 을 전략 검증 탭에
붙여넣고 **"➕ 자바 규칙으로 새 전략 만들기"** 를 고르면 그 JSON 으로 전략이
바로 만들어진다 (`service._create_from_java`). 이름과 TF 만 정하면 된다 —
TF 는 규칙 JSON 에 없다. 옮겨 적는 단계가 없으니 오타가 날 자리도 없다.

이미 있는 전략을 고르면 `service._match_rules` 가 **대조하고 다르면 거부한다.**
안 붙여넣으면 `rules_matched: false` 로 남고 화면이 "규칙 대조 안 됨"으로 표시한다.
실제로 2026-08-04 에 이 대조가 **내 대조표의 오류 7곳**을 잡아냈다.

**재무 PER/EPS 는 양쪽 값이 일치한다** (2026-08-03 양쪽 수정 완료). TTM 규칙은
"분기 4개 합, 없으면 연간 그대로"이고 공시 지연 45일을 둔다 —
`_REPORT_LAG_DAYS` 와 자바 `FundamentalSeries.REPORT_LAG_DAYS` 가 같아야 한다.
**그 이전에 PER 조건으로 고른 전략은 다시 검증할 것** (자바가 연간·분기를 섞어
더해 PER 이 9.6 vs 26.3 으로 갈렸었다).
