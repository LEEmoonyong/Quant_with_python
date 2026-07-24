"""TokenManager — KIS 접근토큰 발급·캐시·갱신 (Phase 4 진행순서 3).

확정 스펙은 `docs/KIS_NOTES.md §9`. 요약:

- `POST {base}/oauth2/tokenP`, 바디 `grant_type/appkey/appsecret`
- 응답 `access_token`, `token_type`("Bearer"), `expires_in`(초), `access_token_token_expired`
- 유효 24시간, **6시간 이내 재호출 시 동일 토큰** 반환

## 세 가지 규칙을 지킨다

1. **프로세스 재시작마다 재발급하지 않는다** (KIS_NOTES §3-2). 토큰을
   `state.sqlite` 에 캐시하고, 만료 임박(잔여 `refresh_margin_sec`, 기본 600초)
   때만 새로 받는다. 잦은 발급은 "1일 1회 발급 원칙"에 걸린다.
2. **만료의 기준은 `access_token_token_expired`** (KST 문자열)이다. UTC 로
   변환해 저장한다 (규칙 3). `expires_in`(초)은 문서 예시(`7776000`)가 24시간
   유효기간과 모순되므로 **신뢰하지 않는다** (§9).
3. **앱시크릿은 요청 바디 안에만 존재한다.** 로그·예외·`repr` 어디에도 실리지
   않는다 (CLAUDE.md 규칙 8).

## 유량

모든 REST 호출은 토큰 버킷을 통과해야 한다 (KIS_NOTES §3-1). 토큰 발급도
예외가 아니므로 `rate_limiter` 를 주면 POST 전에 `acquire()` 한다. 공유
버킷을 넘기는 책임은 상위 배선(`rest.py`)에 있고, 여기서는 있으면 쓴다.
"""

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol
from zoneinfo import ZoneInfo

import httpx
import structlog

from qus.core.errors import AuthError
from qus.core.ports import StateStore

log = structlog.get_logger(__name__)

#: 토큰 발급 경로. 도메인은 base_url 로 주입된다(paper/live 스위치는 배선의 몫).
_TOKEN_PATH = "/oauth2/tokenP"

#: `access_token_token_expired` 의 타임존. 문서 미명시, 사용자 확인 KST (§9).
_KST = ZoneInfo("Asia/Seoul")
_EXPIRY_FMT = "%Y-%m-%d %H:%M:%S"

#: 캐시 스냅샷 키. 환경별로 분리하려면 배선에서 넘긴다.
_DEFAULT_CACHE_KEY = "kis_access_token"

#: 웹소켓 접속키 발급 경로 (§19).
_APPROVAL_PATH = "/oauth2/Approval"


class RateLimiter(Protocol):
    """토큰 버킷의 최소 표면. `ratelimit.TokenBucket` 이 이를 만족한다."""

    async def acquire(self, tokens: float = 1.0) -> float: ...


class _Token:
    """메모리 캐시용 토큰 값. 불변으로 다룬다."""

    __slots__ = ("value", "token_type", "expires_at")

    def __init__(self, value: str, token_type: str, expires_at: datetime) -> None:
        self.value = value
        self.token_type = token_type
        self.expires_at = expires_at


class TokenManager:
    """접근토큰을 발급·캐시·갱신한다. `client`/`now` 주입으로 테스트한다."""

    def __init__(
        self,
        *,
        base_url: str,
        app_key: str,
        app_secret: str,
        state: StateStore,
        refresh_margin_sec: int = 600,
        cache_key: str = _DEFAULT_CACHE_KEY,
        client: httpx.AsyncClient | None = None,
        rate_limiter: RateLimiter | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._app_key = app_key
        self._app_secret = app_secret
        self._state = state
        self._margin_sec = refresh_margin_sec
        self._cache_key = cache_key
        self._client = client if client is not None else httpx.AsyncClient()
        self._limiter = rate_limiter
        self._now = now if now is not None else lambda: datetime.now(UTC)
        self._cached: _Token | None = None
        self._lock = asyncio.Lock()

    def __repr__(self) -> str:
        # 자격증명은 절대 싣지 않는다.
        return f"TokenManager(base_url={self._base!r})"

    # ------------------------------------------------------------------
    # 공개 API
    # ------------------------------------------------------------------
    async def token(self) -> str:
        """유효한 접근토큰 값을 돌려준다. 필요하면 발급/갱신한다."""
        return (await self._valid_token()).value

    async def authorization(self) -> str:
        """`authorization` 헤더 값. 항상 `"Bearer {token}"` (§9)."""
        tok = await self._valid_token()
        return f"{tok.token_type} {tok.value}"

    @property
    def current_expiry(self) -> datetime | None:
        """메모리 캐시된 토큰의 UTC 만료 시각. 검증·관측용."""
        return self._cached.expires_at if self._cached is not None else None

    # ------------------------------------------------------------------
    # 내부
    # ------------------------------------------------------------------
    async def _valid_token(self) -> _Token:
        # 락 밖에서 한 번 빠르게 확인(대부분의 호출은 여기서 끝난다).
        cached = self._cached or self._load_from_state()
        if cached is not None and self._is_fresh(cached):
            self._cached = cached
            return cached

        async with self._lock:
            # 락을 기다리는 동안 다른 코루틴이 이미 발급했을 수 있다. 재확인.
            cached = self._cached or self._load_from_state()
            if cached is not None and self._is_fresh(cached):
                self._cached = cached
                return cached
            issued = await self._issue()
            self._cached = issued
            self._save_to_state(issued)
            return issued

    def _is_fresh(self, tok: _Token) -> bool:
        remaining = (tok.expires_at - self._now()).total_seconds()
        return remaining > self._margin_sec

    async def _issue(self) -> _Token:
        if self._limiter is not None:
            # 발급도 REST 호출이다. 예외 없이 토큰 버킷을 통과한다 (§3-1).
            await self._limiter.acquire()
        body = {
            "grant_type": "client_credentials",
            "appkey": self._app_key,
            "appsecret": self._app_secret,
        }
        try:
            resp = await self._client.post(
                f"{self._base}{_TOKEN_PATH}",
                content=json.dumps(body),
                headers={"content-type": "application/json; charset=UTF-8"},
            )
        except httpx.HTTPError as exc:
            # 예외 메시지에 요청 바디(=시크릿)를 절대 싣지 않는다.
            raise AuthError(f"토큰 발급 요청 실패: {type(exc).__name__}") from exc

        if resp.status_code != 200:
            # 응답 본문에는 시크릿이 없다(에러 설명뿐). 200자로 잘라 진단에 남긴다.
            raise AuthError(f"토큰 발급 HTTP {resp.status_code}: {resp.text[:200]}")

        return self._parse(resp)

    def _parse(self, resp: httpx.Response) -> _Token:
        try:
            data = resp.json()
        except ValueError as exc:
            raise AuthError("토큰 응답이 JSON 이 아니다") from exc
        if not isinstance(data, dict):
            raise AuthError("토큰 응답이 매핑이 아니다")

        # 필드가 없으면 조용히 넘어가지 않는다 — 빈 토큰으로 이후 전부가 실패한다.
        access = data.get("access_token")
        expired = data.get("access_token_token_expired")
        if not isinstance(access, str) or not access:
            raise AuthError("응답에 access_token 이 없다")
        if not isinstance(expired, str) or not expired:
            raise AuthError("응답에 access_token_token_expired 가 없다")

        token_type = data.get("token_type")
        token_type = token_type if isinstance(token_type, str) and token_type else "Bearer"

        expires_at = self._parse_expiry(expired)
        log.info(
            "kis token issued",
            token_type=token_type,
            expires_at=expires_at.isoformat(),
            # access_token 은 로그에 남기지 않는다.
        )
        return _Token(access, token_type, expires_at)

    @staticmethod
    def _parse_expiry(raw: str) -> datetime:
        """`"YYYY-MM-DD HH:MM:SS"`(KST)를 UTC tz-aware 로 (§9)."""
        try:
            naive = datetime.strptime(raw.strip(), _EXPIRY_FMT)
        except ValueError as exc:
            raise AuthError(f"만료 문자열 형식이 예상과 다르다: {raw!r}") from exc
        return naive.replace(tzinfo=_KST).astimezone(UTC)

    # ------------------------------------------------------------------
    # 상태 저장소 왕복
    # ------------------------------------------------------------------
    def _load_from_state(self) -> _Token | None:
        snap = self._state.load_snapshot(self._cache_key)
        if snap is None:
            return None
        access = snap.get("access_token")
        token_type = snap.get("token_type")
        expires_at = snap.get("expires_at")
        if not (
            isinstance(access, str)
            and isinstance(token_type, str)
            and isinstance(expires_at, datetime)
        ):
            # 캐시가 깨졌으면 없는 것으로 보고 재발급한다(토큰은 재생성 가능하다).
            log.warning("kis token cache malformed; will reissue")
            return None
        return _Token(access, token_type, expires_at)

    def _save_to_state(self, tok: _Token) -> None:
        self._state.save_snapshot(
            self._cache_key,
            {
                "access_token": tok.value,
                "token_type": tok.token_type,
                "expires_at": tok.expires_at,
            },
        )


class ApprovalManager:
    """웹소켓 접속키(`approval_key`)를 발급·캐시한다 (§19).

    접속키는 **세션 연결 시 초기 1회만** 쓰이고 유효기간 24시간이라, 프로세스 메모리에
    한 번 캐시하면 충분하다(재시작 시 재발급, 한 번의 값싼 호출). `KisWsClient` 의
    `approval_key` 로 이 인스턴스의 `approval_key` 메서드를 그대로 넘긴다.

    ★ 함정 (§19): 요청 필드명이 `secretkey` 지만 **값은 REST 의 appsecret 과 동일**하다.
    이름만 다르다. 여기서 `app_secret` 을 `secretkey` 로 실어 보낸다.
    """

    def __init__(
        self,
        *,
        base_url: str,
        app_key: str,
        app_secret: str,
        client: httpx.AsyncClient | None = None,
        rate_limiter: RateLimiter | None = None,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._app_key = app_key
        self._app_secret = app_secret
        self._client = client if client is not None else httpx.AsyncClient()
        self._limiter = rate_limiter
        self._key: str | None = None
        self._lock = asyncio.Lock()

    def __repr__(self) -> str:
        return f"ApprovalManager(base_url={self._base!r})"

    async def approval_key(self) -> str:
        """유효한 접속키. 없으면 1회 발급해 캐시한다."""
        if self._key is not None:
            return self._key
        async with self._lock:
            if self._key is not None:
                return self._key
            self._key = await self._issue()
            return self._key

    def invalidate(self) -> None:
        """세션이 죽어 접속키를 새로 받아야 할 때 캐시를 비운다."""
        self._key = None

    async def _issue(self) -> str:
        if self._limiter is not None:
            await self._limiter.acquire()  # 예외 없이 토큰 버킷 통과 (§3-1)
        body = {
            "grant_type": "client_credentials",
            "appkey": self._app_key,
            "secretkey": self._app_secret,  # ★ 값은 appsecret 과 동일, 이름만 secretkey (§19)
        }
        try:
            resp = await self._client.post(
                f"{self._base}{_APPROVAL_PATH}",
                content=json.dumps(body),
                headers={"content-type": "application/json; utf-8"},
            )
        except httpx.HTTPError as exc:
            raise AuthError(f"접속키 발급 요청 실패: {type(exc).__name__}") from exc
        if resp.status_code != 200:
            raise AuthError(f"접속키 발급 HTTP {resp.status_code}: {resp.text[:200]}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise AuthError("접속키 응답이 JSON 이 아니다") from exc
        key = data.get("approval_key") if isinstance(data, dict) else None
        if not isinstance(key, str) or not key:
            raise AuthError("응답에 approval_key 가 없다")
        log.info("kis approval key issued")  # 키 값은 로그에 남기지 않는다
        return key
