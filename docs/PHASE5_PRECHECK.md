# PHASE5_PRECHECK.md — Phase 5(실전) 진입 전 검증 항목

> Phase 4 **코딩**은 끝났다(진행순서 1~10, 테스트 1062개 통과). 그러나 **실행·라이브
> 검증은 0회**다. 코드가 맞는지와 실제로 도는지는 별개다. 이 문서는 실전(Phase 5)에
> 들어가기 전에 **실측으로 통과시켜야 할 것**을 모은다. 항목마다 근거 위치를 단다.
>
> 원칙: 여기 있는 항목이 하나라도 미검증이면 실계좌(`LIVE_TRADING_ENABLED=true`,
> `KIS_ENV=live`)로 넘어가지 않는다. **가장 비싼 실수는 "코드가 통과하니 되겠지"다.**

---

## A. 실행 전 준비 (모의투자 운영 시작 전)

- [ ] `.env` 채워짐: KIS 모의 앱키·앱시크릿·계좌번호(8자리)·상품코드·HTS ID + Alpaca 키.
      검증은 `bash scripts/check_env.sh` (값은 출력되지 않는다). **스크린샷·붙여넣기 금지** (핸드오프 §4).
- [ ] `KIS_ENV=paper`, `LIVE_TRADING_ENABLED=false` 확인. **이 둘은 Phase 4 내내 불변** (핸드오프 §3).
- [ ] `git log -p` 로 `.env` 가 커밋된 적 없는지 확인 (KICKOFF §7).
- [ ] 실행은 워크트리가 아니라 **메인 체크아웃**에서 (KICKOFF §7).

---

## B. 첫 호출 로그로 확정해야 할 KIS 가정 (문서만으로는 미확정)

각 항목은 **모의계좌 첫 실호출 로그**로 값을 눈으로 확인한다. 추측으로 코드를 쓰지
않았으므로(규칙 준수), 실측 후 KIS_NOTES 를 "확정"으로 갱신한다.

- [x] **토큰 유효기간 = 24시간 (실측 2026-07-25)** (KIS_NOTES §9). 페이퍼 세션 첫 발급 로그:
      발급 `2026-07-25T15:16:2x UTC` → `expires_at=2026-07-26T15:16:25+00:00`, `token_type=Bearer`.
      **정확히 24시간**이며 문서 예시 `7776000`(90일)은 우리 계좌에 해당하지 않는다.
      → 만료 판정을 `access_token_token_expired` 로 하는 현재 구현이 맞다.
      ※ `expires_in` 숫자 자체는 로그에 안 찍힌다(만료시각만 기록). 값이 필요하면 그때 추가.
- [ ] **토큰 재발급 횟수 제한에 안 걸리는지** (KIS_NOTES §3-2·§9). "1일 1회 발급 원칙 + 6시간
      갱신주기". `state.sqlite` 캐시가 재발급을 막는지 재시작 반복으로 확인.
- [x] **토큰 발급·잔고·현금 조회 실서버 검증** (읽기 전용, 2026-07-24). 인증 OK,
      `inquire-balance` OK(0 보유), `present-balance output2.frcr_use_psbl_amt`(USD) OK.
      `decode_cash` 가 실서버에서 동작 확인. **주문은 내지 않음.**
- [x] **KIS 모의 REST 유량 = ~1/s (실측)** (KIS_NOTES §3). 2/s 는 EGW00201 로 거부, 1/s 통과.
      → **`.env` `KIS_RATE_LIMIT_PER_SEC=1` 로 낮출 것** (지금 8). `rest.py` 가 EGW00201 시
      자동 하향하지만, 시작값이 낮아야 초기 거부가 안 난다.
- [x] **모의계좌 자금·주문가능금액 확인** (읽기 전용, 2026-07-24). 원화 총자산 ~369M,
      `inquire-psamount`(AAPL@200) `ovrs_ord_psbl_amt`=**99,676 USD**(통합증거금, 환율 1469.4),
      최대 493주. **해외주문 가능.** 주의: `cash()`(외화예수금)는 0 이지만 주문가능금액은 다름(§5).
      주문당 상한 $1000 이라 buying power 안에서 안전.
- [ ] **미체결(`inquire-nccs`) 모의 미지원 재확인** (KIS_NOTES §10). paper 는 `inquire-ccnl`+잔고로
      reconcile 하도록 이미 분기돼 있음. 실제로 nccs 가 막히는지 로그로 확인.

### B-2. HDFSCNT0(KIS 실시간 시세) — **실전 전까지 미검증** (KIS_NOTES §20)

> HDFSCNT0 은 **모의 미지원**이라 paper 4주 운영에서 실행되지 않는다(paper 시세는 Alpaca).
> 아래는 **Phase 5 에서 KIS 실시간 시세를 붙일 때** 실전 샘플로 반드시 검증한다.

- [ ] **`LAST` 형식** (§20 가정 1): pre-formatted(`"245.0100"`)로 가정해 `Decimal(LAST)` 파싱.
      실전에서 정수형(`"2450100"`)이면 `ZDIV` 로 `scaleb(-ZDIV)` 해야 한다. **틀리면 가격이 10⁴배 어긋난다.**
      → 실전 첫 HDFSCNT0 프레임을 로그로 떠서 `codec.decode_price_tick` 가정을 확정.
- [ ] **틱 시각** (§20 가정 2): `KYMD`+`KHMS`(KST)로 가정. 실전 샘플로 확인.

---

## C. 코드로 남은 결정 (실전 넓히기 전에 채운다)

Phase 4 는 페이퍼가 목표라 일부를 **인자 주입 + 기본값**으로 열어 뒀다. 실전·다종목 전에 채운다.

- [x] **심볼 → 거래소 매핑** — **코드 완료** (Phase 4-1 ④-a, 2026-07-25). KIS_NOTES §11 의
      열린 질문을 (a) 정적 파일로 닫았다: `config/exchanges.yaml` + `src/qus/exchanges.py`.
      **기본값 NASDAQ 을 제거**했으므로 매핑에 없는 심볼은 주문 전에 `ConfigError` 다.
      `cli._build_paper` 가 세션 시작 전에 `--symbols` 를 전부 해석해 본다.
      ★ 남은 것: **ARCA/BATS 상장 종목(SPY·IWM 등 ETF)의 `OVRS_EXCG_CD` 는 미확인**이라
      지원하지 않는다. 그 종목을 거래하려면 KIS 에 확인해 KIS_NOTES 에 적고 추가할 것.
- [ ] **MARKETABLE_LIMIT 지정가 계산** (KIS_NOTES §3-6). 현재 planner 는 `limit_price=bar.close`
      로 제출한다(마감가 지정가). §3-6 의 "반대편 호가 + N틱"은 아직 아니다. 실전에서는
      HDFSCNT0 의 `PBID`/`PASK`(§18-1)로 반대편 호가를 계산하도록 채운다. (페이퍼는 현 방식으로 관측.)
- [x] **웹소켓 동시구독 상한 강제** — **코드 완료** (Phase 4-1 ④-c, 2026-07-25).
      `KisFeed.subscribe` 가 누적 구독 수를 세어 상한 초과 시 `ConfigError` 로 거부한다
      (자르지 않고 거부 — 어느 종목이 빠졌는지 모르면 그 종목은 조용히 신호가 안 난다).
      `cli._build_paper` 는 종목 수가 상한을 넘으면 경고만 한다(페이퍼 시세는 Alpaca 라
      아직 안 걸린다). **실전에서 시세를 KIS 로 바꾸면 그때 실제로 강제된다 — 실측 필요.**
- [ ] **시세 지연 상태 연동** (KIS_NOTES §21, ROADMAP Phase 5). `KisFeed.is_delayed` 는 지금
      생성자 인자(기본 False). 실제 시세 신청 상태를 조회해 채우는 로직은 Phase 5 몫.

---

## D. 모의투자 무중단 운영 검증 (Phase 4 DoD — 실제로 해본다)

ROADMAP Phase 4 DoD + KICKOFF §7. **코드가 아니라 운영으로** 통과시킨다.

- [ ] **4주간 크래시 0회** (ROADMAP DoD). `python -m qus.cli paper --strategy ... --symbols ... --tf 5m`.
- [ ] **재연결 후 구독 복구가 로그로 확인됨** — 네트워크를 끊었다 붙여 `ws.py`/`alpaca_feed`
      재연결·재구독 로그 확인 (KICKOFF §7).
- [ ] **로컬 포지션 ↔ KIS 잔고가 매일 장 마감 시 일치** — `reconcile_positions` 경보 0회
      (지속 불일치 시 `position drift alert`).
- [ ] **레이트리밋 에러 0회** — 모든 REST 가 토큰 버킷 통과(§3-1). 에러 나면 버킷 속도 하향 로그 확인.
- [ ] **강제 종료 후 재시작 시 포지션·미체결·UNKNOWN 복구** — `engine.restore_snapshot` +
      `broker.recover` (KICKOFF §7, SPEC N4).
- [x] **킬스위치를 실행 중에 실제로 눌러봤다 (2026-07-25)** — 실행 중 `KILL` 파일 생성 →
      **같은 초에** `kill switch file present; stopping` → `paper session stopped` → 종료코드 0.
      봉소스·웹소켓 정리, 스냅샷 저장, 단일실행 락 해제까지 확인. (KICKOFF §7)
- [ ] **주문 타임아웃을 인위적으로 만들어 중복 주문이 안 나가는지** — 단위 테스트로는 증명됨
      (`test_submit_timeout_does_not_retry_no_duplicate`). **실운영에서도** UNKNOWN→심볼 차단→
      reconcile 해소가 로그로 도는지 확인 (KICKOFF §7).

---

## E. 첫 실주문 = 멈춤 지점 #2 (사용자 승인)

- [ ] `paper` 세션이 **첫 실주문을 내기 전**, 수량·금액·심볼을 사용자에게 보여주고 **명시적 승인**을
      받는다 (PHASE4_HANDOFF §3 멈춤 지점 #2). 코드 작성과 실행은 별개다.

---

## F. 실계좌(Phase 5) 전환 — KICKOFF §7 최종 체크

위(A~E)를 4주로 통과한 뒤에만. `LIVE_TRADING_ENABLED` 를 켜는 지점은 코드에서 단 한 곳
(`Secrets.require_live_gate()`)인지, 최대 손실 시나리오 금액이 감당 가능한지 (KICKOFF §7).
**실전 도메인 전환은 `.env` 의 `KIS_ENV=live` 만** (URL 하드코딩 금지, KIS_NOTES §8).

---

### 요약: 지금 어디인가

- **코드**: Phase 4 진행순서 1~10 완료. 테스트 1062개. `scripts/check.sh` ALL PASS.
- **실행**: 0회. 위 B(실측 확정)·D(무중단 운영)·E(첫 주문 승인)가 전부 미완.
- **다음 한 걸음**: `bash scripts/check_env.sh` 로 `.env` 형식 점검 → `paper` 첫 실행(멈춤 지점 #2에서 승인).
