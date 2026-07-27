"""KisRestClient — KIS REST **조회** (Phase 4 진행순서 5).

이 파일은 HTTP 기계장치(헤더 조립·유량·연속조회·상태코드)만 담는다.
**KIS 필드명·TR ID·경로·응답 구조는 전부 `codec.py`** 에 있고, 여기서는 codec 의
쿼리 빌더·디코더를 호출할 뿐이다 (핸드오프 §1). 그래서 rest.py 에는 KIS 문자열
상수가 없다.

조회부터 만드는 이유: **읽기 전용이라 틀려도 돈이 안 나간다** (핸드오프 §2).
조회로 인증·유량·응답 구조를 먼저 검증하고 나서 주문(task 6)을 만든다.

구현 범위 (모의 도메인 우선):
- `positions()` : 잔고 → `Position` (연속조회)
- `executions()` : 주문체결내역 → `ExecutionRecord` (연속조회) — 모의 UNKNOWN 해소용 (§14)
- `cash()` : 체결기준현재잔고 → `{통화: 사용가능금액}` (§17)

## 모든 호출이 토큰 버킷을 통과한다

레이트리미터 `acquire()` 를 매 요청 전에 부른다. 예외 없이 (KIS_NOTES §3-1).
연속조회의 페이지마다 별도 호출이므로 페이지마다 acquire 한다.
"""

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Protocol

import httpx
import structlog

from qus.adapters.kis import codec
from qus.core.errors import BrokerError, OrderRejected, OrderStateUnknown, RateLimitError
from qus.core.models import Order, OrderStatus, Position

log = structlog.get_logger(__name__)

#: 연속조회 무한루프 방지 상한. 정상 계좌라면 몇 페이지면 끝난다.
_DEFAULT_MAX_PAGES = 50

#: KIS 유량 초과 응답 코드. EGW00201 = "초당 거래건수를 초과" (실측 2026-07-24, 모의 서버).
#: 이 코드가 오면 주문·조회 모두 **서버가 처리하기 전에** 게이트에서 막은 것이므로
#: 주문은 나가지 않았고(안전), 즉시 재시도하지 않고 버킷 속도를 낮춘다 (KIS_NOTES §6).
_RATE_LIMIT_MSG_CODES = frozenset({"EGW00201"})


def _body(resp: httpx.Response) -> object:
    """응답 본문을 파싱한다. JSON 이 아니면(에러 페이지 등) 빈 dict."""
    try:
        return resp.json()
    except ValueError:
        return {}


class Authorizer(Protocol):
    """`authorization` 헤더 공급자. `auth.TokenManager` 가 이를 만족한다."""

    async def authorization(self) -> str: ...


class RateLimiter(Protocol):
    """토큰 버킷의 최소 표면. `ratelimit.TokenBucket` 이 이를 만족한다."""

    async def acquire(self, tokens: float = 1.0) -> float: ...


class KisRestClient:
    """KIS REST 조회 클라이언트. `client`/`now` 주입으로 테스트한다."""

    def __init__(
        self,
        *,
        base_url: str,
        app_key: str,
        app_secret: str,
        env: codec.KisEnv,
        cano: str,
        acnt_prdt_cd: str,
        token: Authorizer,
        rate_limiter: RateLimiter,
        client: httpx.AsyncClient | None = None,
        custtype: str = "P",
        now: Callable[[], datetime] | None = None,
        max_pages: int = _DEFAULT_MAX_PAGES,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._app_key = app_key
        self._app_secret = app_secret
        self._env = env
        self._cano = cano
        self._prdt = acnt_prdt_cd
        self._token = token
        self._limiter = rate_limiter
        self._client = client if client is not None else httpx.AsyncClient()
        self._custtype = custtype
        self._now = now if now is not None else lambda: datetime.now(UTC)
        self._max_pages = max_pages

    def __repr__(self) -> str:
        # 자격증명은 절대 싣지 않는다.
        return f"KisRestClient(base_url={self._base!r}, env={self._env!r})"

    # ------------------------------------------------------------------
    # 공개 조회 API
    # ------------------------------------------------------------------
    def _balance_query_builder(
        self, exchange_code: str, currency: str
    ) -> Callable[[str, str], dict[str, str]]:
        """잔고 조회 쿼리 빌더. `positions` 와 `balance_detail` 이 **공유**한다.

        각자 만들면 언젠가 한쪽만 바뀌고, 그러면 엔진이 대조하는 보유와 화면이
        보여주는 보유가 서로 다른 조회 결과가 된다.
        """

        def build(fk: str, nk: str) -> dict[str, str]:
            return codec.balance_query(
                cano=self._cano,
                acnt_prdt_cd=self._prdt,
                exchange_code=exchange_code,
                currency=currency,
                ctx_fk=fk,
                ctx_nk=nk,
            )

        return build

    async def positions(
        self, *, exchange_code: str = codec.US_ALL_EXCG, currency: str = "USD"
    ) -> list[Position]:
        """보유 포지션 (§13). 연속조회로 전 페이지를 모은다."""
        as_of = self._now()
        return await self._paginate(
            codec.PATH_BALANCE,
            codec.balance_tr_id(self._env),
            self._balance_query_builder(exchange_code, currency),
            lambda resp: codec.decode_balance(resp, as_of=as_of),
        )

    async def balance_detail(
        self, *, exchange_code: str = codec.US_ALL_EXCG, currency: str = "USD"
    ) -> list[codec.BalanceRow]:
        """보유 종목의 **화면용** 상세 — 현재가·평가금액·평가손익·수익률 (§13).

        `positions()` 와 **같은 엔드포인트·같은 쿼리**이고 디코더만 다르다.
        엔진은 수량·평단만 필요하므로 `positions()` 를 쓰고, 계좌 화면은 손익까지
        필요하므로 이쪽을 쓴다.
        """
        as_of = self._now()
        return await self._paginate(
            codec.PATH_BALANCE,
            codec.balance_tr_id(self._env),
            self._balance_query_builder(exchange_code, currency),
            lambda resp: codec.decode_balance_detail(resp, as_of=as_of),
        )

    async def executions(
        self,
        *,
        start: date,
        end: date,
        symbol: str = "",
        exchange_code: str = "%",
    ) -> list[codec.ExecutionRecord]:
        """기간 내 주문체결내역 (§14). UNKNOWN 해소·정합성 대조용.

        `start`/`end` 는 **KST 거래일 기준**이다 (§14). 호출부가 KST 로 넘긴다.
        """
        s, e = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")

        def build(fk: str, nk: str) -> dict[str, str]:
            return codec.executions_query(
                cano=self._cano,
                acnt_prdt_cd=self._prdt,
                start_yyyymmdd=s,
                end_yyyymmdd=e,
                symbol=symbol,
                exchange_code=exchange_code,
                ctx_fk=fk,
                ctx_nk=nk,
            )

        return await self._paginate(
            codec.PATH_CCNL,
            codec.executions_tr_id(self._env),
            build,
            codec.decode_executions,
        )

    async def cash(self) -> dict[str, Decimal]:
        """통화별 사용가능 현금 (§17). USD/KRW dict (§5).

        체결기준현재잔고 `output2` 를 쓴다. 계좌합계 `output3` 는 모의 미지원.
        통화 요약은 소수 페이지라 연속조회하지 않고 첫 응답만 읽는다.
        """
        resp, _ = await self._get(
            codec.PATH_PRESENT_BALANCE,
            codec.present_balance_tr_id(self._env),
            codec.present_balance_query(cano=self._cano, acnt_prdt_cd=self._prdt),
            tr_cont="",
        )
        return codec.decode_cash(resp)

    async def cash_detail(self) -> list[codec.CurrencyCash]:
        """통화별 현금 **상세** — 예수금·사용가능·출금가능·환율 (§17-A).

        `cash()` 와 같은 응답을 읽으며, `cash()` 가 고르는 사용가능금액이 여기서는
        `available` 이다. 화면은 예수금과 사용가능을 나눠 보여줘야 한다 — 미결제
        매수가 있으면 두 값이 갈리고, 사람은 그 차이를 보고 주문 크기를 정한다.
        """
        resp, _ = await self._get(
            codec.PATH_PRESENT_BALANCE,
            codec.present_balance_tr_id(self._env),
            codec.present_balance_query(cano=self._cano, acnt_prdt_cd=self._prdt),
            tr_cont="",
        )
        return codec.decode_cash_detail(resp)

    async def orderable(
        self, *, symbol: str, price: Decimal, exchange_code: str
    ) -> codec.OrderableCash:
        """지금 **얼마까지 살 수 있나** (§17-B).

        `cash()` 와 다른 숫자다. 원화 통합증거금 계좌는 외화예수금이 0 이어도
        주문가능금액이 10만 달러일 수 있다(실측 2026-07-28). 예수금만 보고
        "돈이 없다"고 판단하면 안 되는 이유가 그것이다.

        종목·단가는 API 가 요구해서 넣는다. 금액 자체는 계좌 단위이며(실측: 종목·
        단가를 바꿔도 같았다) 수량(`max_qty`)만 그 단가에 따라 달라진다.
        """
        resp, _ = await self._get(
            codec.PATH_PSAMOUNT,
            codec.psamount_tr_id(self._env),
            codec.psamount_query(
                cano=self._cano,
                acnt_prdt_cd=self._prdt,
                exchange_code=exchange_code,
                symbol=symbol,
                price=price,
            ),
            tr_cont="",
        )
        return codec.decode_psamount(resp, symbol=symbol, price=price)

    # ------------------------------------------------------------------
    # 주문 전송 (§12·§16) — ★ UNKNOWN 경로를 먼저 읽을 것 ★
    # ------------------------------------------------------------------
    async def submit(self, order: Order, *, exchange: codec.UsExchange) -> Order:
        """매수/매도 주문을 전송한다. 접수되면 `broker_order_id`·status(NEW) 채워 반환.

        결과는 세 갈래뿐이다 (KIS_NOTES §6):
        - 전송 여부 불명(타임아웃·비200·연결오류) → `OrderStateUnknown`. **재시도 안 함.**
          호출부(broker)는 이 심볼을 UNKNOWN 으로 두고 신규 주문을 막은 뒤 체결내역으로 대조.
        - `rt_cd != "0"` → `OrderRejected`. 주문이 나가지 않은 것이 확실.
        - 성공 → 접수(NEW).
        """
        body = codec.encode_order(
            order, exchange=exchange, cano=self._cano, acnt_prdt_cd=self._prdt
        )
        tr_id = codec.order_tr_id(self._env, order.side)
        data = await self._post_order(codec.PATH_ORDER, tr_id, body, order.client_order_id)
        ack = codec.decode_order_ack(data)
        return replace(order, broker_order_id=ack.broker_order_id, status=OrderStatus.NEW)

    async def cancel(self, order: Order, *, exchange: codec.UsExchange) -> None:
        """원주문 취소를 **접수**시킨다. 미접수(broker_order_id 없는) 주문은 인코딩에서 거부 (§16).

        취소 *접수*(ack)는 취소 *확정*이 아니다 — 실제 취소는 체결통보(`RCTF_CLS=2`)로
        비동기 확인된다. 그래서 여기서 원주문 상태·broker_order_id 를 건드리지 않는다.
        (취소 요청은 자기 자신의 ODNO 를 새로 발급받는데, 그걸 원주문에 덮으면 안 된다.)
        전송 실패 시 정책은 submit 과 같다 — 불명이면 `OrderStateUnknown`.
        """
        body = codec.encode_cancel(
            order, exchange=exchange, cano=self._cano, acnt_prdt_cd=self._prdt
        )
        tr_id = codec.cancel_tr_id(self._env)
        data = await self._post_order(codec.PATH_CANCEL, tr_id, body, order.client_order_id)
        codec.decode_order_ack(data)  # rt_cd·필드 검증만. 확정은 체결통보로.

    async def _post_order(
        self, path: str, tr_id: str, body: dict[str, str], client_order_id: str
    ) -> dict[str, object]:
        """주문류 POST 의 공통 골격. **불명확한 결과는 전부 UNKNOWN 으로 올린다.**

        여기서 재시도하지 않는 것이 핵심이다. 타임아웃 뒤 재전송이 곧 중복 주문이다.
        """
        await self._limiter.acquire()  # 예외 없이 토큰 버킷 통과 (§3-1)
        headers = await self._headers(tr_id)
        try:
            resp = await self._client.post(
                f"{self._base}{path}", content=json.dumps(body), headers=headers
            )
        except httpx.HTTPError as exc:
            # 타임아웃/연결오류: 서버가 받았는지 알 수 없다. 실패로 단정하지 않는다.
            # 예외 메시지에 요청 바디(시크릿·계좌)를 싣지 않는다.
            raise OrderStateUnknown(
                f"주문 전송 응답 불명({type(exc).__name__}): client_order_id={client_order_id}. "
                "재전송 금지, 체결내역으로 대조 필요"
            ) from exc
        data = _body(resp)
        # 유량 초과는 게이트에서 막힌 것 → 주문이 나가지 않았다(안전). UNKNOWN 이 아니라
        # RateLimitError 로 올리고 버킷을 낮춘다. UNKNOWN 으로 두면 심볼이 불필요하게 막힌다.
        self._raise_if_rate_limited(path, data)
        if resp.status_code != 200:
            # 비200 도 접수 여부 불명 — UNKNOWN. (조회의 비200 은 BrokerError 지만 주문은 다르다.)
            raise OrderStateUnknown(
                f"주문 전송 HTTP {resp.status_code} — 접수 여부 불명: "
                f"client_order_id={client_order_id}"
            )
        if not isinstance(data, dict):
            raise OrderStateUnknown(f"주문 응답이 매핑이 아니다: client_order_id={client_order_id}")
        if data.get("rt_cd") != "0":
            # 명시적 거부 = 주문이 나가지 않았다(확실). 재시도 가능한 상태.
            raise OrderRejected(f"KIS {data.get('msg_cd')}: {data.get('msg1')}")
        return data

    # ------------------------------------------------------------------
    # HTTP 기계장치
    # ------------------------------------------------------------------
    async def _headers(self, tr_id: str, tr_cont: str = "") -> dict[str, str]:
        """공통 헤더. authorization 은 매 호출 최신 토큰, 앱키/시크릿은 헤더에만."""
        headers = {
            "content-type": "application/json; charset=utf-8",
            "authorization": await self._token.authorization(),
            "appkey": self._app_key,
            "appsecret": self._app_secret,
            "tr_id": tr_id,
            "custtype": self._custtype,
        }
        if tr_cont:
            headers["tr_cont"] = tr_cont
        return headers

    async def _paginate(
        self,
        path: str,
        tr_id: str,
        build_query: Callable[[str, str], dict[str, str]],
        decode: Callable[[dict[str, object]], list],  # type: ignore[type-arg]  # decoder 마다 원소 타입이 다르다
    ) -> list:  # type: ignore[type-arg]
        results: list = []  # type: ignore[type-arg]
        ctx_fk = ctx_nk = ""
        tr_cont = ""  # 최초 조회는 공란, 연속은 "N"
        for _ in range(self._max_pages):
            resp, resp_cont = await self._get(path, tr_id, build_query(ctx_fk, ctx_nk), tr_cont)
            results.extend(decode(resp))
            cursor = codec.read_cursor(resp, resp_cont)
            if not cursor.has_more:
                return results
            ctx_fk, ctx_nk, tr_cont = cursor.ctx_fk, cursor.ctx_nk, "N"
        log.warning("pagination hit max_pages; truncating", path=path, max_pages=self._max_pages)
        return results

    async def _get(
        self, path: str, tr_id: str, params: dict[str, str], tr_cont: str
    ) -> tuple[dict[str, object], str]:
        """GET 한 번. 유량 통과 → 헤더 조립 → 상태코드 검사 → (body, 응답 tr_cont)."""
        await self._limiter.acquire()  # 예외 없이 토큰 버킷 통과 (§3-1)
        headers = await self._headers(tr_id, tr_cont)
        try:
            resp = await self._client.get(f"{self._base}{path}", params=params, headers=headers)
        except httpx.HTTPError as exc:
            raise BrokerError(f"KIS GET {path} 요청 실패: {type(exc).__name__}") from exc
        # KIS 응답의 숫자는 전부 문자열이라 json() 로 float 오차가 들어오지 않는다.
        body = _body(resp)
        # 유량 초과(EGW00201)는 HTTP 500 + rt_cd=1 로 온다(실측). 상태코드보다 먼저 잡아
        # 버킷을 낮추고 RateLimitError 로 올린다 (KIS_NOTES §6).
        self._raise_if_rate_limited(path, body)
        if resp.status_code != 200:
            # 본문에 시크릿은 없다. 진단용으로 200자만.
            raise BrokerError(f"KIS GET {path} HTTP {resp.status_code}: {resp.text[:200]}")
        if not isinstance(body, dict):
            raise BrokerError(f"KIS GET {path} 응답이 매핑이 아니다")
        return body, resp.headers.get("tr_cont", "")

    def _raise_if_rate_limited(self, path: str, body: object) -> None:
        """유량 초과 응답이면 버킷을 낮추고 `RateLimitError`. 즉시 재시도하지 않는다 (§6)."""
        if not isinstance(body, dict) or body.get("msg_cd") not in _RATE_LIMIT_MSG_CODES:
            return
        degrade = getattr(self._limiter, "degrade", None)
        if callable(degrade):
            new_rate = degrade()
            log.warning("kis rate limited; bucket degraded", path=path, new_rate=new_rate)
        else:
            log.warning("kis rate limited (bucket has no degrade)", path=path)
        raise RateLimitError(f"KIS 유량 초과 {path}: {body.get('msg_cd')}")
