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

from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Protocol

import httpx
import structlog

from qus.adapters.kis import codec
from qus.core.errors import BrokerError
from qus.core.models import Position

log = structlog.get_logger(__name__)

#: 연속조회 무한루프 방지 상한. 정상 계좌라면 몇 페이지면 끝난다.
_DEFAULT_MAX_PAGES = 50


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
    async def positions(
        self, *, exchange_code: str = codec.US_ALL_EXCG, currency: str = "USD"
    ) -> list[Position]:
        """보유 포지션 (§13). 연속조회로 전 페이지를 모은다."""

        def build(fk: str, nk: str) -> dict[str, str]:
            return codec.balance_query(
                cano=self._cano,
                acnt_prdt_cd=self._prdt,
                exchange_code=exchange_code,
                currency=currency,
                ctx_fk=fk,
                ctx_nk=nk,
            )

        as_of = self._now()
        return await self._paginate(
            codec.PATH_BALANCE,
            codec.balance_tr_id(self._env),
            build,
            lambda resp: codec.decode_balance(resp, as_of=as_of),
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

    # ------------------------------------------------------------------
    # HTTP 기계장치
    # ------------------------------------------------------------------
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
        try:
            resp = await self._client.get(f"{self._base}{path}", params=params, headers=headers)
        except httpx.HTTPError as exc:
            raise BrokerError(f"KIS GET {path} 요청 실패: {type(exc).__name__}") from exc
        if resp.status_code != 200:
            # 본문에 시크릿은 없다. 진단용으로 200자만.
            raise BrokerError(f"KIS GET {path} HTTP {resp.status_code}: {resp.text[:200]}")
        # KIS 응답의 숫자는 전부 문자열이라 json() 로 float 오차가 들어오지 않는다.
        body = resp.json()
        if not isinstance(body, dict):
            raise BrokerError(f"KIS GET {path} 응답이 매핑이 아니다")
        return body, resp.headers.get("tr_cont", "")
