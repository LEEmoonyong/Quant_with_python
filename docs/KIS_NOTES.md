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

## 12. 해외주식 주문 [v1_해외주식-001] — 확정 스펙 (문서 실측 2026-07-24)

> 사용자가 `해외주식 주문[v1_해외주식-001].xlsx` 로 확인. `POST /uapi/overseas-stock/v1/trading/order`.
> **POST BODY 의 key 는 전부 대문자.** 응답 `rt_cd != "0"` 이면 실패(§6).

**요청 Header** (핵심): `content-type: application/json; charset=utf-8`, `authorization: "Bearer {token}"`,
`appkey`, `appsecret`, `tr_id`(13), `custtype`(B:법인/P:개인, N).

**tr_id (미국)**: 실전 매수 `TTTT1002U` / 매도 `TTTT1006U`, 모의 매수 `VTTT1002U` / 매도 `VTTT1001U`.

**요청 Body**

| Element | Type | Req | Len | 값·설명 |
|---|---|---|---|---|
| `CANO` | string | Y | 8 | 종합계좌번호(계좌 앞 8자리) |
| `ACNT_PRDT_CD` | string | Y | 2 | 계좌상품코드(뒤 2자리, 기본 `01`) |
| `OVRS_EXCG_CD` | string | Y | 4 | **주문용 거래소코드** (아래) |
| `PDNO` | string | Y | 12 | 종목코드(예: `AAPL`) |
| `ORD_QTY` | string | Y | 10 | 주문수량 |
| `OVRS_ORD_UNPR` | string | Y | 31 | 1주당 단가. 시장가 등 단가 불필요 시 `"0"` |
| `SLL_TYPE` | string | N | 2 | 공란=매수, `00`=매도 |
| `ORD_SVR_DVSN_CD` | string | Y | 1 | `"0"` (Default) |
| `ORD_DVSN` | string | Y | 2 | 주문구분(아래). **모의는 `00`(지정가)만 지원** |
| `CTAC_TLNO`,`MGCO_APTM_ODNO` | string | N | | 연락처·운용사지정주문번호(빈 문자열 가능) |
| `START_TIME`,`END_TIME`,`ALGO_ORD_TMD_DVSN_CD` | string | N | | TWAP/VWAP 알고주문 전용 |

**`OVRS_EXCG_CD` (주문용 거래소코드, §1-5 확정)** — 시세용(`DNAS...`)과 **다르다**:
`NASD`=나스닥, `NYSE`=뉴욕, `AMEX`=아멕스 (그 외 SEHK/SHAA/SZAA/TKSE/HASE/VNSE).

**`ORD_DVSN` (주문구분, §1-2 확정)**:
- 미국 매수(`TTTT1002U`): `00`=지정가, `32`=LOO, `34`=LOC, `35`=TWAP, `36`=VWAP. **일반 시장가 코드 없음.**
- 미국 매도(`TTTT1006U`): `00`=지정가, `31`=MOO, `33`=MOC, `32`=LOO, `34`=LOC, `35`=TWAP, `36`=VWAP.
- **모의투자는 매수/매도 모두 `00`(지정가)만.**
- → 우리 도메인 `OrderType.LIMIT`·`MARKETABLE_LIMIT` 둘 다 `ORD_DVSN="00"` 으로 보낸다. `MARKETABLE_LIMIT` 은 호가 조회로 지정가를 만들어 보내므로 KIS 에는 지정가다(§3-6). 미국 정규장 일반 시장가는 쓰지 않는다.

**응답 Body**: `rt_cd`(1), `msg_cd`(8), `msg1`(80), `output`(object):
- `KRX_FWDG_ORD_ORGNO`(5): 주문 지점코드(정정취소에 필요할 가능성 높음 → 보존)
- `ODNO`(10): 주문번호
- `ORD_TMD`(6): 주문시각 `HHMMSS` (**날짜 없음, KST**. 도메인 시각으로 만들려면 오늘 KST 날짜와 결합해 UTC 변환 — broker 책임)

응답 예시 output: `{"KRX_FWDG_ORD_ORGNO":"01790","ODNO":"0000004336","ORD_TMD":"160524"}`.

**codec 결정**: `broker_order_id` 는 `KRX_FWDG_ORD_ORGNO` 와 `ODNO` 를 **둘 다** 보존해야 한다
(정정취소 원주문 지정용). codec 내부 규약으로 `"{ORGNO}/{ODNO}"` 로 합치고, cancel 인코더에서 분해한다.

## 11. 아직 받아야 할 것 (codec.py 완성 전)

§12 로 `/order` 요청·응답과 주문용 거래소코드·주문구분은 확정됐다. **남은 것:**

- [ ] `/order-rvsecncl`(정정취소) 요청 Body — 원주문번호 지정 필드(`ORGN_ODNO`?·`KRX_FWDG_ORD_ORGNO`?), 정정/취소 구분값(`RVSE_CNCL_DVSN_CD`?)
- [x] `/inquire-balance`(잔고) 응답 Body — §13 확정
- [x] `/inquire-ccnl`(주문체결내역) 응답 Body — §14 확정
- [~] 현재가 — §15 확정하되 **모의 미지원 + 호가(bid/ask) 없음**. 페이퍼 가격은 Alpaca 피드로.
- [ ] **해외주식 호가(orderbook, bid/ask)** REST — 현재가상세엔 없다. MARKETABLE_LIMIT 반대편호가용(실전)
- [ ] 웹소켓 체결통보/체결가 페이로드 **필드 순서**(파이프 `^`)·암호화 여부 (§1-4)

**열린 설계 질문**: 주문은 `OVRS_EXCG_CD` 가 필수인데 심볼→거래소(AAPL=NASD 등) 매핑의 출처가 미정.
후보: (a) `config/universe.yaml` 에 거래소 컬럼 추가, (b) 현재가 조회 응답에서 취득, (c) 하드코딩.
codec 은 거래소를 **인자로 받고**, 이 매핑 책임은 broker/배선(task 7)으로 미룬다. 추측하지 않는다.

## 13. 해외주식 잔고 [v1_해외주식-006] — 확정 스펙 (실측 2026-07-24)

`GET /uapi/overseas-stock/v1/trading/inquire-balance`. TR `TTTS3012R`(실전)/`VTTS3012R`(모의).
요청 Query: `CANO`,`ACNT_PRDT_CD`,`OVRS_EXCG_CD`(모의는 `NAS`=나스닥/`NASD`=미국전체 등),`TR_CRCY_CD`(`USD`…),
`CTX_AREA_FK200`/`CTX_AREA_NK200`(연속조회, 최초 공란). 한 번에 최대 100건, `tr_cont` F/M=다음 D/E=마지막.

응답 `output1`(array, 종목별) 핵심 필드:
- `ovrs_pdno` 종목코드 · `ovrs_item_name` 종목명
- `ovrs_cblc_qty` **보유수량** · `ord_psbl_qty` 매도가능수량 · `pchs_avg_pric` **매입평균가(평단)**
- `now_pric2` 현재가 · `ovrs_stck_evlu_amt` 평가금액 · `frcr_evlu_pfls_amt` 평가손익 · `evlu_pfls_rt` 손익률
- `tr_crcy_cd` 통화 · `ovrs_excg_cd` 거래소
`output2`(object, 계좌합계): `tot_evlu_pfls_amt`,`tot_pftrt`,`frcr_buy_amt_smtl1` 등.

**codec 결정**: `Position`(symbol=`ovrs_pdno`, qty=`ovrs_cblc_qty`, avg_price=`pchs_avg_pric`)로 디코딩.
`ovrs_cblc_qty==0` 인 **빈 행은 건너뛴다**(예시 2번째 행처럼 전부 0). `opened_at` 은 잔고에 없으므로
조회시각(`as_of`)을 인자로 받는다. **잔고에 현금(cash)은 없다** — `cash()`(USD/KRW)는 다른 엔드포인트
(`inquire-psamount` 매수가능금액 또는 `inquire-present-balance`)가 필요. task 5 에서 별도 확인.

## 14. 해외주식 주문체결내역 [v1_해외주식-007] — 확정 스펙 (실측 2026-07-24)

`GET /uapi/overseas-stock/v1/trading/inquire-ccnl`. TR `TTTS3035R`(실전)/`VTTS3035R`(모의).
**미체결(`inquire-nccs`)이 모의 미지원이라, 페이퍼 UNKNOWN 해소·정합성은 이 API 로 한다**(§10).
요청 Query: `CANO`,`ACNT_PRDT_CD`,`PDNO`(전체=`""`),`ORD_STRT_DT`/`ORD_END_DT`(YYYYMMDD, **KST**),
`SLL_BUY_DVSN`(00전체/01매도/02매수),`CCLD_NCCS_DVSN`(00전체/01체결/02미체결),`OVRS_EXCG_CD`(전체=`%` 또는 `NASD`),
`SORT_SQN`(DS/AS),`ORD_DT`/`ORD_GNO_BRNO`/`ODNO`(전부 `""`; **ODNO 로는 검색 불가**),`CTX_AREA_FK200`/`NK200`.
모의는 한 번에 15건, 실전 20건.

응답 `output`(array) 핵심 필드:
- `ord_gno_brno` 주문지점번호(= `KRX_FWDG_ORD_ORGNO`) · `odno` 주문번호 · `orgn_odno` **원주문번호**
- `pdno` 종목코드 · `sll_buy_dvsn_cd`(01매도/02매수) · `rvse_cncl_dvsn`(01정정/02취소, 신규는 공란)
- `ft_ord_qty` 주문수량 · `ft_ccld_qty` **체결수량** · `ft_ccld_unpr3` **체결단가** · `ft_ccld_amt3` 체결금액 · `nccs_qty` 미체결수량
- `prcs_stat_name` **처리상태명**(완료/거부/접수) · `rjct_rson`/`rjct_rson_name` 거부사유 · `ord_tmd` 주문시각(HHMMSS)

**codec 결정**: 우리 `broker_order_id` 규약 `"{org}/{odno}"` = `"{ord_gno_brno}/{odno}"` 로 **정확히 매칭된다**.
디코딩은 codec 내부 `ExecutionRecord`(broker_order_id, side, order_qty, filled_qty, unfilled_qty, avg_fill_price,
status_name, ord_tmd)로. `odno==""` 인 빈 행은 건너뛴다. reconciliation 정책(상태명→OrderStatus)은 broker(task 7).

## 15. 해외주식 현재가상세 [v1_해외주식-029] — 확정 스펙 + ★함정★ (실측 2026-07-24)

`GET /uapi/overseas-price/v1/quotations/price-detail`. TR `HHDFS76200200`. **모의투자 미지원.**
요청 Query: `AUTH`(공란),`EXCD`(**또 다른 거래소코드 체계**: `NAS`=나스닥/`NYS`=뉴욕/`AMS`=아멕스 — 주문 `NASD/NYSE/AMEX`,
시세 `DNAS...` 와 전부 다르다),`SYMB` 종목코드.
응답 `output`: `last` 현재가, `open/high/low`, `base` 전일종가, `e_hogau` **호가단위(tick)**, `zdiv` 소수점자리수,
`vnit` 매매단위, PER/PBR/EPS/BPS 등. `rsym` 은 `DNASTSLA` 형태(시세 거래소코드 확인 가능).

**★ 두 가지 함정 ★**:
1. **모의투자 미지원** — 페이퍼에서는 이 API 로 현재가를 못 받는다. → **페이퍼의 가격 소스는 Alpaca 피드**(이미 구현). KIS 시세는 실전에서만.
2. **호가(bid/ask)가 없다** — 이건 "현재가상세"라 `last`+`e_hogau`(틱)만 준다. MARKETABLE_LIMIT 의 "반대편 호가 + N틱"(§3-6)에 필요한
   **매수/매도 호가는 별도 `해외주식 호가` API** 가 있어야 한다(§11 목록에 추가). 실전 MARKETABLE_LIMIT 구현 시 필요.
- → **거래소코드 체계가 3개**다: 주문 `NASD/NYSE/AMEX`, 현재가 `NAS/NYS/AMS`, 시세(웹소켓) `DNAS...`. codec 이 각각 매핑을 단일 관리.
- 현재가 codec 디코딩은 KIS 실전 시세를 붙일 때(task 9 부근) 구현. 지금(페이퍼)은 Alpaca 로 충분하므로 보류.
