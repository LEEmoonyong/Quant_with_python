# PHASE4-1_HANDOFF.md — Phase 4-1 인수인계

> **새 세션은 이 파일 + `docs/PHASE5_PRECHECK.md` + `docs/KIS_NOTES.md` 를 먼저 읽는다.**
> 다른 문서와 충돌하면 `docs/DECISIONS.md` 가 우선.
>
> Phase 4 **코딩(1~10)은 끝났고**, KIS 모의계좌로 **페이퍼 세션이 실서버에서 실제로
> 돌았다**(인증·시세·주문경로·체결통보 복호화 확인, 실주문은 아직 0건). Phase 4-1 은
> **실전(Phase 5) 전에 페이퍼/리서치 계층을 실전급으로 다듬는** 4개 작업이다.

---

## 0. 지금 상태 (Phase 4-1 시작 시점)

- **테스트 1069개 통과. `bash scripts/check.sh` ALL PASS.**
- 페이퍼 세션 실측 완료(2026-07-24, KIS 모의):
  - 인증·잔고·현금(present-balance)·주문가능금액(psamount) 조회 OK
  - 웹소켓 연결·접속키·**체결통보 AES 복호화 핸드셰이크** OK
  - reconcile·킬스위치·Ctrl+C 우아한 종료·단일 실행 락 OK
  - **실주문 0건** — 첫 실주문은 멈춤 지점 #2 (수량·금액·심볼 승인 필요)
- **TA-Lib 이 이 PC 에서 동작 확인**: `ta-lib 0.7.1`, 함수 161·캔들패턴 61,
  numpy 백엔드와 교차검증 53개 통과. (설치: `uv sync --extra talib`. 아직 optional extra.)
- 불변: `.env` 의 `KIS_ENV=paper` / `LIVE_TRADING_ENABLED=false`. 실계좌 진입 금지.

### 페이퍼에서 관측된, Phase 4-1 이 푸는 문제들
- **워밍업을 라이브로 0부터 쌓아 2.6시간 대기** → ① 프리로드
- **성과 리포트가 자체 HTML 폴백** (QuantStats 미설치) → ② QuantStats
- **지표가 5개(SMA/EMA/RSI/ATR/MACD)뿐** → ③ 지표/전략 확장(TA-Lib 폭 활용)
- **엔진이 단일 심볼만**(`live.py:136` "멀티심볼 미지원") + **거래소 매핑이 NASDAQ 고정** → ④ 다종목·거래소

---

## 1. 작업 순서 (순차. 실전성 기여 큰 것부터)

### ① 워밍업 프리로드 — "대기 없이 차트 신호 실시간화"

**목표**: 세션 시작 시 최근 봉을 미리 불러와 전략을 즉시 "워밍업 완료" 상태로 만든다.
그러면 다음 라이브 봉부터 차트와 같은 타이밍에 신호가 난다. **과거 신호로 매매하지 않는다**
— 프리로드 봉으로는 주문을 내지 않고 히스토리·지표만 채운다.

**설계**:
- `LiveEngine` 에 `preload_warmup(bars: list[Bar]) -> None` 추가. `self._history` 를 봉으로
  채우고, `len >= warmup` 이면 `strategy.on_start` 를 **한 번** 호출한다. **planner/submit 은
  절대 타지 않는다**(주문 없음). `_on_bar` 의 정상 경로와 분리할 것(대칭성 테스트 보호).
- 봉 소스: `AlpacaVendor`(REST, `vendor_rest.py`, M5 지원)로 최근 `warmup_bars + 여유` 개를
  받거나, 로컬 `BarRepository`(data sync 돼 있으면)에서 `load`. **페이퍼는 Alpaca REST 가 간단**.
- `engine/paper.py run_paper` 에서 `bar_source.start` **전에** 프리로드한다.
- 경계: 마지막 프리로드 봉과 첫 라이브 봉 사이 갭은 지표가 감내(작은 갭 허용).

**파일**: `engine/live.py`(preload 메서드), `engine/paper.py`(프리로드 호출),
`cli.py _build_paper`(워밍업 벤더 주입).

**DoD**: 프리로드 후 `strategy.on_start` 호출됨 + 주문 0건(프리로드 구간). 첫 라이브 봉에서
신호 가능. 단위 테스트로 "프리로드 중 submit 미호출" 증명.

**열린 결정**: 워밍업 소스를 Alpaca REST 로 고정할지, repo 우선+REST 폴백으로 할지.

---

### ② QuantStats — 성과 리포트 정식화

**목표**: 백테스트 결과를 QuantStats tearsheet HTML 로 출력.

**현재**: `research/report.py render_html` 에 **QuantStats 훅이 이미 있다**(설치 시 사용,
없으면 자체 HTML 폴백, `report.py:289`). 즉 **라이브러리만 붙이면 된다.**

**설계**:
- `quantstats` 를 `pyproject.toml` 에 추가(핵심 의존성 또는 optional extra `report`).
  의존성으로 pandas/matplotlib/scipy 를 끌어온다 — **이 PC 에서 로드되는지 먼저 확인**
  (`import quantstats`). scipy/matplotlib 는 네이티브지만 스마트앱컨트롤 끈 상태라 될 가능성 큼.
- `render_html(use_quantstats=True)` 가 폴백이 아니라 실제 tearsheet 를 쓰는지 확인.

**파일**: `pyproject.toml`, (필요 시) `research/report.py` 소소한 조정.

**DoD**: `quantstats` 설치 상태에서 `render_html` 이 tearsheet 생성(폴백 아님). 테스트로
"설치 시 renderer=quantstats" 확인. 미설치 폴백 경로도 유지.

**열린 결정**: 핵심 의존성 승격 vs optional extra. (QuantStats 는 무겁다.)

---

### ③ 지표/전략 확장 — TA-Lib 폭 활용

**목표**: SMA 교차 외에 볼린저·MACD·캔들패턴 등으로 매매. TA-Lib 의 161함수·61캔들패턴을
**수식 재구현 없이** 활용.

**설계**:
- `IndicatorSet` 포트(`core/ports.py`)를 넓혀 필요한 지표 노출(예: `bbands`, `stoch`, `adx`).
  `NumpyIndicators`·`TalibIndicators` 양쪽에 추가. TA-Lib 쪽은 **얇은 래퍼**(수식 없음),
  numpy 쪽은 직접 구현(볼린저는 SMA±k·σ 라 쉬움) + **교차검증 테스트**(1e-9).
- **★ 캔들패턴 설계 결정 필요 ★**: `CDL*` 61개는 numpy 로 재구현이 비현실적이다. 선택:
  (a) 캔들패턴은 **TalibIndicators 전용** 메서드(numpy 백엔드는 `NotImplementedError`) — 포트의
  "numpy 로 항상 동작" 약속이 이 부분만 깨진다, 또는 (b) 캔들패턴을 **별도 옵셔널 포트**
  (`CandlestickSet`)로 분리하고 talib 있을 때만 주입. **(b) 권장** — 포트 순수성 유지.
- TA-Lib 을 정식 의존성으로 승격할지 결정(현재 optional extra). D-010 은 "numpy 기본,
  talib 선택" 이므로, **캔들패턴 전략은 talib 필수**로 두되 기본 지표는 numpy 유지가 D-010 과 정합.
- 새 전략 클래스 작성(예: `bollinger_reversion`, `macd_cross`) → `cli.py _STRATEGIES` 등록.
  전략은 `Bar`/지표만 받는다(규칙 2). 지표 float → 주문가격 직결 금지(D-007).

**파일**: `core/ports.py`, `adapters/indicators/{numpy_set,talib_set}.py`,
`core/strategy/*.py`(새 전략), `cli.py`(등록), `config/settings.yaml`(`indicators.impl`).

**DoD**: 새 지표 numpy·talib 교차검증 통과(캔들 제외). 새 전략 백테스트 동작 + 테스트.

**열린 결정**: 캔들패턴 (a)/(b), TA-Lib 승격 여부.

---

### ④ 다종목·거래소 — 가장 크고 위험. 마지막.

**목표**: 엔진이 여러 종목을 동시에 처리. 심볼→거래소 매핑으로 NYSE/AMEX 종목도 주문.

**설계**:
- **멀티심볼 엔진**: `LiveEngine._on_bar` 가 지금은 단일 심볼만(`live.py:136` 심볼 섞이면 예외).
  종목별 히스토리(`dict[str, list[Bar]]`)로 라우팅하도록 리팩터. `Portfolio` 는 이미 다종목
  포지션 지원. **대칭성 테스트(`test_symmetry.py`)를 깨지 않게** — BacktestEngine 도 같은
  변경이 필요할 수 있다. 큰 리팩터이므로 **계획 먼저 제시하고 승인**(CLAUDE.md §3).
- **심볼→거래소 매핑**(PRECHECK §C, KIS_NOTES §11 열린 질문): `config/universe.yaml` 에
  거래소 컬럼 추가(현재 없음) 또는 present-balance/현재가 응답에서 취득. `KISBroker`·`KisFeed`
  의 `resolve_exchange` 를 이 매핑으로 채운다(지금은 NASDAQ 고정). **NYSE/AMEX 거래 전 필수**.
- 웹소켓 동시구독 상한(`KIS_WS_MAX_SUBSCRIPTIONS`) 강제도 여기서(다종목이면 실제로 걸림).

**파일**: `engine/live.py`, `engine/backtest.py`(대칭 시), `core/portfolio.py`(확인),
`config/universe.yaml`, `adapters/broker/kis_broker.py`, `adapters/data/kis_feed.py`, `cli.py`.

**DoD**: 2종목 이상 페이퍼 동작(종목별 신호·주문·포지션 분리). 대칭성 테스트 통과 유지.
거래소 매핑으로 NYSE 종목 주문 인코딩 정확.

**열린 결정**: 멀티심볼 리팩터 범위(엔진만? 대칭성 위해 BacktestEngine 도?), 거래소 매핑 출처.

---

## 2. 작업 규칙 (Phase 4 와 동일)

- **한 태스크 = 테스트 먼저 → 구현 → `bash scripts/check.sh` ALL PASS → 커밋 1개.**
- 끝나면 `docs/ROADMAP.md` 의 Phase 4.5 체크박스 갱신. 큰 리팩터(④)는 **계획 먼저 승인**.
- **`.env` 의 `KIS_ENV=paper`/`LIVE_TRADING_ENABLED=false` 불변.** 실주문·실계좌 금지.
- **KIS 스펙은 KIS_NOTES 에 없으면 추측 금지** — 물어본다. (조회/주문 스펙은 §9~§21 확정.)
- 도메인 규칙 유지: core 순수성(D-001), Decimal 경계(D-007), tz-aware UTC(규칙 3),
  마감봉만 신호(규칙 5).

## 3. 멈춤 지점

- ④ 멀티심볼 **리팩터 착수 전** — 계획 제시·승인.
- 페이퍼로 **첫 실주문을 낼 때** — 수량·금액·심볼 승인 (멈춤 지점 #2, 변함없음).

## 4. Phase 5·6 과의 겹침 (결론: 상충 아님, 대부분 "선행조건")

| Phase 4-1 | Phase 5(실전) | Phase 6(선택) | 관계 |
|---|---|---|---|
| ① 워밍업 프리로드 | — | — | **실전도 필요한 선행조건.** 라이브가 즉시 워밍업돼야 함 |
| ② QuantStats | "일일 리포트 자동 생성"과 연관 | — | Phase 2 리포트 훅 완성 + Phase 5 리포트 토대 |
| ③ 지표/전략 확장 | — | "분봉 전략 실전"·전략 다양화와 연관 | Phase 2 전략층 확장. 상충 없음 |
| ④ 다종목·거래소 | **거래소 매핑은 Phase 5 선행조건**(비-NASDAQ 실전) | "포트폴리오 최적화"의 토대(다종목) | Phase 5/6 **둘 다의 선행조건** |

→ Phase 4-1 은 **Phase 5 로 가기 전에 밟아야 자연스러운 다리**다. 새 기능 경쟁이 아니라
페이퍼/리서치 계층을 단단히 해서, Phase 5(실전 소액)·Phase 6(고급)이 그 위에 얹히게 한다.
특히 ④의 거래소 매핑과 ①의 프리로드는 Phase 5 진입 전 사실상 필수.

---

## 5. 새 세션 첫 프롬프트

```
@CLAUDE.md @docs/DECISIONS.md @docs/PHASE4-1_HANDOFF.md @docs/KIS_NOTES.md @docs/PHASE5_PRECHECK.md 를 읽어라.

Phase 4-1 을 시작한다. PHASE4-1_HANDOFF.md §1 의 순서대로,
① 워밍업 프리로드부터 처리해라.

규칙:
- 테스트 먼저 작성 → 통과 → bash scripts/check.sh ALL PASS 여야 커밋.
- 한 태스크만 끝내고 멈춰라. ROADMAP.md 의 Phase 4.5 체크박스를 갱신해라.
- .env 의 KIS_ENV=paper / LIVE_TRADING_ENABLED=false 는 건드리지 않는다. 실주문 금지.
- KIS 스펙은 KIS_NOTES 에 없으면 추측하지 말고 물어봐라.
- ④ 멀티심볼 리팩터는 착수 전 계획을 먼저 제시하고 승인받아라.
```
