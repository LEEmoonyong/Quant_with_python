# PHASE4_HANDOFF.md — Phase 4 인수인계

> Phase 0~3 을 끝낸 세션이 남기는 노트. **새 세션은 이 파일과 `docs/KIS_NOTES.md` 를 먼저 읽는다.**
> 다른 문서와 충돌하면 `docs/DECISIONS.md` 가 우선이다.

---

## 0. 지금 어디까지 와 있나

**Phase 0·1·2·3 완료. 테스트 871개 통과. `bash scripts/check.sh` ALL PASS.**

가장 중요한 사실 하나: **대칭성 테스트가 통과했다** (`tests/integration/test_symmetry.py`).
같은 봉을 `BacktestEngine`(봉 직접)과 `LiveEngine`+`ReplayFeed`(봉→틱→봉)로 각각 돌려
거래 내역이 `digest` 수준에서 완전히 일치한다. 리스크 포함/미포함 양쪽 모두.

이게 Phase 4 에 주는 의미: **엔진·전략·리스크·사이징은 이미 검증됐다.**
Phase 4 에서 새로 생기는 위험은 전부 **KIS 어댑터 경계**에 있다. 버그가 나면
거기부터 본다.

### 이미 있고 그대로 쓰면 되는 것

| 필요한 것 | 이미 있는 것 |
|---|---|
| 주문 실행 인터페이스 | `src/qus/core/ports.py` 의 `BrokerPort` — `KISBroker` 가 이걸 구현한다 |
| 실시간 시세 인터페이스 | 같은 파일의 `MarketDataFeed` |
| 신호→주문 변환 | `src/qus/core/planner.py` 의 `SignalPlanner` — **두 엔진이 공유한다. 건드리지 말 것** |
| 리스크 검사 8개 | `src/qus/core/risk.py` 의 `RiskManager` — 이미 `LiveEngine` 에 꽂힌다 |
| 상태 영속화 | `src/qus/adapters/store/sqlite_state.py` — `unknown_orders()`·`open_orders()` 가 이미 있다 |
| 봉 공급 | `TickAggregatedBarSource`(M1~H1) / `ScheduledBarSource`(D1/W1) |
| 라이브 엔진 골격 | `src/qus/engine/live.py` — 스냅샷 저장·복구 포함 |
| 설정·비밀 | `src/qus/config.py`. `.env` 는 채워져 있고 형식 검증 완료 |

### 검증 도구

```bash
bash scripts/check.sh            # ruff + format + mypy + pytest. 커밋 전 필수
bash scripts/check_env.sh        # .env 형식 검증. 값은 출력하지 않는다
uv run python -m qus.cli backtest --strategy sma_cross --symbol AAPL --tf 1d
```

---

## 1. ⚠️ KIS 스펙 — 반드시 사용자에게 물어볼 것

`docs/KIS_NOTES.md` 에 **적혀 있는 것만** 확정이다. 아래는 **전부 미확인**이며,
**추측해서 코드를 쓰면 안 된다** (CLAUDE.md §3). 잘못된 필드명은 조용히 빈 응답을
만들거나, 더 나쁘게는 **엉뚱한 주문을 낸다.**

사용자에게 KIS API 포털 문서를 띄우고 **스크린샷으로 받는 것이 가장 빠르다**
(KICKOFF §4-5: "추측하게 두는 것보다 스크린샷을 주는 게 낫다").

### 1-1. 토큰 발급 (auth.py 를 쓰기 전에)
- [ ] 접근토큰 발급 엔드포인트 경로
- [ ] 요청 바디 필드명 (`grant_type` / 앱키·앱시크릿 필드명)
- [ ] 응답 필드명 (토큰 값, 만료 시각 또는 만료까지 남은 초)
- [ ] 토큰 유효시간과 **재발급 횟수 제한의 정확한 수치**
- [ ] 웹소켓 접속키(`/oauth2/Approval`) 요청·응답 필드명

### 1-2. 주문 (가장 위험한 구간)
- [ ] 해외주식 **매수/매도 주문** REST 경로
- [ ] **TR ID** — 실전/모의, 매수/매도 각각 (4개 이상일 수 있음)
- [ ] 주문 요청 필드명 전부 (계좌번호·상품코드·거래소코드·종목코드·수량·단가·주문구분 등)
- [ ] 주문 응답 필드명 (주문번호, 주문시각, 지점코드 등)
- [ ] **정정·취소** TR ID 와 요청 필드 (원주문번호를 어떻게 지정하는가)
- [ ] 지정가/시장가 주문구분 코드값

### 1-3. 조회
- [ ] 해외주식 **잔고** 조회 경로·TR ID·응답 필드 (보유수량·평단·평가금액·통화)
- [ ] **미체결** 조회 경로·TR ID·응답 필드 → reconciliation 과 UNKNOWN 해소에 필수
- [ ] 체결 내역 조회 경로·TR ID
- [ ] 현재가/호가 조회 경로·TR ID (`MARKETABLE_LIMIT` 이 호가를 필요로 한다)
- [ ] 페이지네이션 방식 (연속조회 헤더/키)

### 1-4. 웹소켓
- [ ] 구독 요청 JSON 구조 (header/body, 구독·해지 구분값)
- [ ] **체결통보 페이로드의 필드 순서** — 파이프(`^`) 구분 문자열이라 순서가 곧 스펙이다
- [ ] 실시간 체결가(`HDFSCNT0`) 페이로드 필드 순서
- [ ] **체결통보 암호화 여부와 복호화 방식** (키·IV 를 최초 응답에서 받는지)
- [ ] 하트비트(PINGPONG) 형식과 주기
- [ ] 동시 구독 종목 수 상한의 **정확한 수치**

### 1-5. 코드 매핑
- [ ] **거래소코드** — 시세용(`DNAS...`)과 **주문용이 다른지**. 다르다면 각각의 값
      (NASDAQ / NYSE / AMEX)
- [ ] 모의투자 계좌의 상품코드가 `01` 이 맞는지

> `codec.py` 가 **KIS 필드명이 등장하는 유일한 파일**이다. 다른 곳에 KIS 문자열이
> 보이면 리뷰에서 되돌린다.

---

## 2. 진행 순서 (순차. 이유가 있다)

병렬화하지 않는다. Phase 1~2 에서 병렬이 통했던 조건(파일 격리·스펙 확정)이
Phase 4 에는 없다. `codec.py` 를 모두가 의존하고, 스펙을 모르는 상태에서
여러 명이 각자 추측하면 그 추측이 코드베이스에 퍼진다.

| # | 태스크 | KIS 스펙 필요 | 방식 |
|---|---|---|---|
| 1 | `adapters/kis/ratelimit.py` 토큰 버킷 | **불필요** | 서브에이전트 가능 |
| 2 | `adapters/data/alpaca_feed.py` 웹소켓 시세 | 불필요(Alpaca) | 서브에이전트 가능 |
| 3 | `adapters/kis/auth.py` TokenManager | §1-1 | 직접 + Manual |
| 4 | `adapters/kis/codec.py` + 거래소코드 매핑 | §1-5, §1-4 | 직접 + Manual |
| 5 | `adapters/kis/rest.py` **조회만** (잔고·미체결·현재가) | §1-3 | 직접 + Manual |
| 6 | `adapters/kis/rest.py` **주문** (매수·매도·정정·취소) | §1-2 | 직접 + **Manual 필수** |
| 7 | `adapters/broker/kis_broker.py` (UNKNOWN + reconcile) | §1-2, §1-3 | 직접 + Manual |
| 8 | `adapters/kis/ws.py` 재연결·구독복구·하트비트 | §1-4 | 직접 + Manual |
| 9 | `adapters/data/kis_feed.py` + `is_delayed` 판정 | §1-4 | 직접 |
| 10 | `cli.py paper` 명령 | — | 직접 |
| 11 | **모의투자 4주 무중단 운영** | — | 관측 (코딩 아님) |

**1번을 먼저 하는 이유**: 토큰 버킷을 나중에 끼워넣으면 반드시 우회하는 호출이
생기고, 유량 초과로 계정이 일정 시간 막힌다. **모든 REST 호출이 예외 없이
통과**해야 한다 (KIS_NOTES §3).

**5번(조회)과 6번(주문)을 나눈 이유**: 조회는 읽기 전용이라 틀려도 돈이 안 나간다.
조회로 필드명·응답 구조·유량을 먼저 검증하고 나서 주문을 만든다.

**7번의 UNKNOWN 상태를 정상 경로보다 먼저 구현할 것.** 순서를 뒤집으면
"일단 동작하니까"로 타임아웃 처리가 미뤄진다 (ARCHITECTURE §7).

---

## 3. 멈춤 지점 (사용자 확인 없이 넘어가지 않는다)

1. **주문 전송 코드를 쓰기 전** — §1-2 스펙을 전부 받았는지 확인
2. **모의계좌에 첫 실주문을 내기 전** — 수량·금액·심볼을 사용자에게 보여주고 승인
3. **`LIVE_TRADING_ENABLED` 를 건드리는 모든 변경** — 실계좌 게이트다
4. **Phase 5 진입 전** — `docs/KICKOFF.md` §7 체크리스트 8개를 실제로 해본 뒤

`.env` 의 `KIS_ENV=paper` / `LIVE_TRADING_ENABLED=false` 를 **바꾸지 않는다.**
`Secrets.require_live_gate()` 가 둘 다 켜져야 통과하며, 그 게이트가 코드 전체에서
유일한 실계좌 진입점이다.

---

## 4. 이 환경에서 겪은 함정 (미리 알고 시작할 것)

- **콘솔 런처(`.exe`) 차단**: 새 워크트리 venv 의 `pytest.exe`·`mypy.exe` 가 Windows
  애플리케이션 제어 정책에 막힌다. `scripts/check.*` 는 이미 `python -m` 으로 바꿔뒀다.
  **정책 우회를 시도하지 말 것** — 호출 방식만 바꾸면 된다.
- **월간 사용 한도**: 서브에이전트가 두 번 한도 초과로 중단됐다. 한 명당 70k~130k
  토큰을 쓴다. 꼭 필요한 곳에만 띄운다.
- **`pandas` 3.x**: 이 환경에서 확장 모듈 DLL 로딩이 막혀 `pandas<3` 로 고정돼 있다.
- **YAML 1.1 의 `ON`**: `ON`(ON Semiconductor)이 불리언 `True` 로 읽힌다.
  `config/universe.yaml` 의 심볼이 전부 따옴표로 감싸인 이유다.
- **`Decimal` 저장**: Parquet·SQLite 모두 **문자열**로 저장한다. 부동소수로 저장하면
  값이 조용히 깎인다. KIS 응답도 `Decimal(str(...))` 로 받는다.
- **`.env` 는 스크린샷도 붙여넣기도 금지.** 검증이 필요하면 `bash scripts/check_env.sh`
  결과만 공유한다 (값은 출력되지 않는다).

---

## 5. 새 세션 첫 프롬프트

```
@CLAUDE.md @docs/DECISIONS.md @docs/PHASE4_HANDOFF.md @docs/KIS_NOTES.md 를 읽어라.

Phase 4 를 시작한다. PHASE4_HANDOFF.md 의 진행 순서 1번
(adapters/kis/ratelimit.py 토큰 버킷)부터 처리해라.

KIS 스펙은 KIS_NOTES.md 에 없으면 추측하지 말고 나에게 질문해라.
테스트를 먼저 작성하고, 통과시킨 뒤, 커밋해라.
끝나면 ROADMAP.md 체크박스를 갱신하고 멈춰라.
```

권한 모드: **Plan 또는 Accept edits 로 시작**하되, 위 표의 6·7번(주문·브로커)에
들어가기 전에 **Manual** 로 내린다 (`Ctrl+Shift+M`).
