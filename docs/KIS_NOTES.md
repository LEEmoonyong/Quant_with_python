# KIS_NOTES.md — 한국투자증권 Open API 작업 노트

> KIS 어댑터(`src/qus/adapters/kis/`)를 건드릴 때만 읽는다.
> **여기 적힌 것 외의 스펙은 추측하지 말 것.** 불확실하면 사용자에게 물어본다.

## 1. 도메인

| 구분 | REST | WebSocket |
|---|---|---|
| 실전 | `https://openapi.koreainvestment.com:9443` | `ws://ops.koreainvestment.com:21000` |
| 모의 | `https://openapivts.koreainvestment.com:29443` | `ws://ops.koreainvestment.com:31000` |

웹소켓 접속키는 `/oauth2/Approval`에서 발급. **앱키를 웹소켓에 직접 쓰지 않는다.**

## 2. 해외주식 실시간 TR ID

| TR ID | 내용 |
|---|---|
| `HDFSCNT0` | 해외주식 실시간지연체결가 (틱) |
| `HDFSASP0` | 해외주식 실시간호가 (미국) |
| `H0GSCNI0` | 해외주식 체결통보 (실전) |
| `H0GSCNI9` | 해외주식 체결통보 (모의) |

- `tr_key` 형식: 거래소코드 + 심볼 (예: `DNASAAPL`). 거래소 프리픽스는 실시간/주문마다 다르므로 `codec.py`에서 심볼→거래소코드 매핑 테이블을 단일 관리한다.
- **체결통보(`H0GSCNI0`)는 반드시 구독.** REST 폴링으로 체결을 확인하면 유량만 소모하고 정합성이 깨진다.

## 3. 반드시 지킬 제약

1. **REST 유량**: 공식 제한은 초당 20건 수준이나 신규 고객은 더 낮을 수 있다. `.env`의 `KIS_RATE_LIMIT_PER_SEC` 기본값 **8**로 보수적으로 시작하고, 안정 확인 후 올린다. 예외 없이 모든 호출이 토큰 버킷을 통과해야 한다.
2. **접근토큰**: 유효시간이 있고 재발급 횟수 제한이 있다. `state.sqlite`에 저장하고 만료 임박(잔여 10분 미만) 시에만 갱신. **프로세스 재시작마다 재발급 금지.**
3. **웹소켓 동시 등록 종목 수 한도**: 체결+호가 합산 상한이 있다. 유니버스를 일봉 스캔으로 좁힌 뒤 소수만 구독하도록 `LiveEngine`이 상한을 강제한다(`KIS_WS_MAX_SUBSCRIPTIONS`).
4. **해외주식 분봉 REST 조회는 건수·기간이 짧다.** 장기 분봉 백테스트 데이터 수집에 쓰지 않는다. 워밍업용 최근 봉 보충 용도로만.
5. **시세 지연 여부**: 해외주식 실시간 시세는 신청 상태에 따라 실시간/지연이 갈린다. `KISFeed.is_delayed`를 반드시 판정하고, **지연이면 intraday 전략 실행을 거부**한다.
6. **주문은 지정가 중심.** `MARKETABLE_LIMIT`는 호가를 조회해 반대편 호가 + N틱으로 지정가를 만들어 제출하는 방식으로 구현한다.

## 4. 시간·거래일

- 모든 시각 UTC 저장. 미국 서머타임으로 한국시간 개장이 23:30 ↔ 22:30으로 바뀐다. **하드코딩 금지**, `MarketCalendar` 포트(`src/qus/adapters/calendar/pmc_calendar.py`)만 사용. `src/qus/core/clock.py` 는 캘린더 데이터를 갖지 않는다 (D-002).
- 프리마켓/애프터마켓 데이터는 기본적으로 봉 집계에서 **제외**한다(설정으로 포함 가능).
- 미국 결제 주기와 KIS 정산 시점이 달라 잔고 반영이 지연될 수 있다. reconciliation은 "불일치 = 즉시 오류"가 아니라 **N회 연속 불일치 시 경보**로 구현.

## 5. 잔고·통화

- USD 캐시와 KRW 캐시를 분리해서 관리한다. `cash()`는 dict를 반환.
- 통합증거금 사용 여부에 따라 원화 주문 가능/불가가 갈린다. 자동 환전은 구현하지 않는다(비목표).

## 6. 오류 처리 원칙

- KIS 응답의 `rt_cd != "0"`이면 `msg_cd`/`msg1`을 그대로 로그에 남기고 도메인 예외로 변환한다.
- **타임아웃 = 주문 실패가 아니다.** 주문이 나갔는지 알 수 없는 상태이므로 `OrderStatus.UNKNOWN`으로 두고 미체결 조회로 대조한다. `UNKNOWN` 주문이 있으면 해당 심볼 신규 주문 금지.
- 레이트리밋 에러 발생 시: 즉시 재시도 금지. 지수 백오프 + 토큰 버킷 속도 자동 하향.

## 7. 참고 구현 (읽기용, 복사 금지 — 라이선스 확인 필요)

- `Soju06/python-kis` — 재연결 시 구독 자동 복구, 토큰 만료 자동 재발급 구현이 참고할 만함
- `koreainvestment/open-trading-api` — 공식 샘플, TR ID와 요청 필드 확인용
- `sharebook-kr/mojito` — 간결한 래퍼

## 8. 개발 순서 권장

```
모의투자 도메인으로 전부 구현 → 4주 무중단 검증 → 실전 도메인 URL만 교체
```
도메인 URL과 TR ID는 `.env` 의 `KIS_ENV=paper|live` 로 스위치한다(URL 자체는 `config/settings.yaml` 의 `kis.rest`/`kis.ws`에 있다). 환경 스위치는 `.env` 에만 둔다 (D-005).
코드에 실전 URL을 하드코딩하지 않는다.

## 9. 접근토큰 발급 — 확정 스펙 (인증-001, 포털 문서 실측 2026-07-24)

> 사용자가 KIS 포털 `API 문서 > OAuth인증 > 접근토큰발급(P)[인증-001]` 스크린샷으로 확인.
> **이 표에 있는 것만 확정이다.** 아래 "미확정" 항목은 여전히 추측 금지.

**엔드포인트**: `POST /oauth2/tokenP` · Format JSON · `Content-Type: application/json; charset=UTF-8`
(도메인은 §1 표. TR ID 없음.)

**요청 Body**

| 필드 | 값 / 설명 | 길이 |
|---|---|---|
| `grant_type` | `"client_credentials"` 고정 | 18 |
| `appkey` | 발급받은 앱키 | 36 |
| `appsecret` | 발급받은 앱시크릿 (REST 필드명. 웹소켓 접속키는 `secretkey` 로 **다르다**) | 180 |

**응답 Body**

| 필드 | 타입 | 설명 |
|---|---|---|
| `access_token` | String(350) | Bearer 토큰 값 |
| `token_type` | String | 항상 `"Bearer"`. 헤더에 `"Bearer {access_token}"` 로 넣는다 |
| `expires_in` | Number | 만료까지 남은 **초**. 문서 예시는 `7776000`(90일)이나 이는 제휴법인 값으로 보인다 — 아래 경고 참조 |
| `access_token_token_expired` | String(50) | 만료 **일시 문자열**, 형식 `"YYYY-MM-DD HH:MM:SS"` (예: `"2022-08-30 08:10:10"`). 포털 개요 본문에는 오타로 `acess_` 라 적혀 있으나 **실제 응답 필드는 `access_token_token_expired`** |

**유효시간·재발급 제한 (개요 본문)**
- 일반개인/법인: **유효기간 24시간, 1일 1회 발급 원칙**
- **갱신발급주기 6시간** — 발급 후 6시간 이내 재호출하면 **직전과 동일한 토큰**을 돌려준다 (`23.4.28~`)
- → TokenManager 는 `state.sqlite` 캐시를 신뢰하고, 만료 임박(잔여 `token_refresh_margin_sec`=600초) 시에만 재발급한다. **프로세스 재시작마다 재발급 금지** (§3-2). 잦은 호출은 유량·발급제한을 소모하므로 캐시가 1차 방어선이다.

**만료 계산 규칙 (auth.py):**
1. **`access_token_token_expired` 문자열의 타임존 = KST(UTC+9).** (사용자 확인 2026-07-24.) 문서에 명시는 없으나 KIS 관례이며 사용자가 확정했다. auth.py 는 이 문자열을 `Asia/Seoul` 로 파싱한 뒤 즉시 UTC 로 변환해 저장한다 (규칙 3). naive 로 두면 만료가 9시간 어긋나 "잔여 10분 갱신"이 무의미해진다.
2. **`expires_in` 실측값은 아직 미확인** — 문서 예시 `7776000`(90일)은 24시간 유효기간과 모순된다(제휴법인 값 혼입 추정). 모의투자 일반계좌 실제 반환값은 첫 호출 로그로 확인. → 그 전까지 만료의 source of truth 는 `access_token_token_expired`(포털 개요가 "이 값으로 관리하라"고 명시). `expires_in` 은 교차검증용.

## 10. 해외주식 주문·계좌 — 엔드포인트·TR ID (포털 API 목록 실측 2026-07-24)

> 사용자가 포털 `해외주식 주문/계좌` API 목록 스크린샷으로 확인. **경로와 TR ID 는 확정.**
> **요청/응답 Body 필드명은 아직 미확정** — codec.py 는 그것이 있어야 쓸 수 있다(아래 §11).
> 실전/모의 도메인은 §1. 아래 경로는 모두 `POST`(주문) 또는 `GET`(조회).

| API | 경로(`/uapi/overseas-stock/v1/trading/...`) | 실전 TR ID | 모의 TR ID | 메서드 |
|---|---|---|---|---|
| 해외주식 주문 | `/order` | 매수 `TTTT1002U` / 매도 `TTTT1006U` | 매수 `VTTT1002U` / 매도 `VTTT1001U` | POST |
| 정정·취소 주문 | `/order-rvsecncl` | `TTTT1004U` | `VTTT1004U` | POST |
| 매수가능금액 조회 | `/inquire-psamount` | `TTTS3007R` | `VTTS3007R` | GET |
| **미체결내역** | `/inquire-nccs` | `TTTS3018R` | **모의투자 미지원** | GET |
| 잔고 | `/inquire-balance` | `TTTS3012R` | `VTTS3012R` | GET |
| 주문체결내역 | `/inquire-ccnl` | `TTTS3035R` | `VTTS3035R` | GET |
| 체결기준현재잔고 | `/inquire-present-balance` | `CTRP6504R` | `VTRP6504R` | GET |

주의:
- **매도 TR ID 가 실전(`TTTT1006U`)과 모의(`VTTT1001U`)에서 규칙이 다르다.** 단순히 `T→V` 치환으로 만들 수 없다. TR ID 는 매핑 테이블로 명시 관리한다(codec.py).
- 예약주문·일별거래·기간손익·결제기준잔고 등은 **모의투자 미지원**. 우리 시스템 초기 범위(주문/잔고/체결/미체결)에는 불필요.

### ★ reconciliation 설계에 영향 (task 7) ★
**미체결내역(`inquire-nccs`)이 모의투자에서 미지원이다.** 핸드오프 §1-3 은 이걸
"UNKNOWN 해소·reconciliation 에 필수"로 봤지만, **모의 도메인에서는 쓸 수 없다.**
→ 페이퍼 단계의 UNKNOWN 해소·정합성 검증은 **주문체결내역(`inquire-ccnl`, `VTTS3035R`)
+ 잔고(`inquire-balance`, `VTTS3012R`)** 로 한다. 미체결 조회는 실전 전환 후에만 경로에 넣는다.
이 분기를 task 5·7 에서 `KIS_ENV` 로 강제한다.

## 11. 아직 받아야 할 것 (codec.py 를 쓰기 전)

경로·TR ID 는 §10 으로 확정됐으나, **codec.py 는 필드명이 있어야 한다.** 다음의
**요청/응답 Body 필드 표**(인증-001 문서처럼 Element/Type/Required/Description)가 필요하다:

- [ ] `/order` **요청** 필드 — 계좌번호(CANO)·상품코드(ACNT_PRDT_CD)·**주문용 거래소코드**·종목코드·수량·단가·주문구분 등 정확한 Element 명
- [ ] `/order` **응답** 필드 — 주문번호(ODNO?)·지점코드(KRX_FWDG_ORD_ORGNO?)·주문시각 등
- [ ] `/order-rvsecncl` 요청 필드 — **원주문번호를 어떤 필드로 지정하는가**, 정정/취소 구분값
- [ ] `/inquire-balance` 응답 필드 — 보유수량·평단·평가금액·통화
- [ ] `/inquire-ccnl` 응답 필드 — 체결수량·체결단가·주문상태
- [ ] **지정가/시장가 주문구분 코드값** (§1-2)
- [ ] **거래소코드 값** (§1-5) — 주문용이 시세용(`DNAS...`)과 다른지, NASD/NYSE/AMEX 각 값
- [ ] 현재가/호가(시세) 경로·TR ID·응답 필드 — 위 스크린샷(주문/계좌)에 없다. `해외주식현재가` 카테고리 문서 별도 필요
- [ ] 웹소켓 체결통보/체결가 페이로드 **필드 순서**(파이프 `^` 구분)·암호화 여부 (§1-4)
