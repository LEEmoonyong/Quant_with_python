"""TokenManager 테스트 (Phase 4 진행순서 3, KIS_NOTES §9).

**네트워크가 없다.** httpx 는 `MockTransport` 로, 시계는 주입으로 대체한다.
토큰은 `state.sqlite` 에 캐시되고, 만료 임박(잔여 `refresh_margin_sec`) 때만
재발급한다. **프로세스 재시작마다 재발급하지 않는다** (KIS_NOTES §3-2).

만료 판정의 핵심(§9): `access_token_token_expired` 문자열은 **KST** 이며,
UTC 로 변환해 저장한다. `expires_in`(초)은 문서 예시가 유효기간과 모순되므로
신뢰하지 않는다.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from qus.adapters.kis.auth import ApprovalManager, TokenManager
from qus.adapters.store.sqlite_state import SqliteStateStore
from qus.core.errors import AuthError

APP_KEY = "PSxxxxxxxxKEY"
APP_SECRET = "secret-must-never-leak-anywhere"
BASE = "https://openapivts.koreainvestment.com:29443"
NOW = datetime(2026, 7, 24, 0, 0, 0, tzinfo=UTC)


def token_body(
    *,
    access: str = "tok-ABC",
    expired_kst: str = "2026-07-25 09:00:00",  # KST → UTC 2026-07-25 00:00 (약 24h 뒤)
    expires_in: int = 86400,
) -> dict[str, object]:
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": expires_in,
        "access_token_token_expired": expired_kst,
    }


class Recorder:
    """MockTransport 핸들러 — 요청을 기록하고 정해진 응답을 돌려준다."""

    def __init__(self, *responses: httpx.Response) -> None:
        self._responses = list(responses) or [httpx.Response(200, json=token_body())]
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if len(self._responses) == 1:
            return self._responses[0]
        return self._responses.pop(0)

    @property
    def calls(self) -> int:
        return len(self.requests)

    def last_json(self) -> dict[str, object]:
        return json.loads(self.requests[-1].content)


def make_manager(
    store: SqliteStateStore,
    recorder: Recorder | None = None,
    *,
    now: datetime = NOW,
    refresh_margin_sec: int = 600,
    rate_limiter: object | None = None,
) -> tuple[TokenManager, Recorder]:
    rec = recorder or Recorder()
    client = httpx.AsyncClient(transport=httpx.MockTransport(rec))
    tm = TokenManager(
        base_url=BASE,
        app_key=APP_KEY,
        app_secret=APP_SECRET,
        state=store,
        refresh_margin_sec=refresh_margin_sec,
        client=client,
        now=lambda: now,
        rate_limiter=rate_limiter,  # type: ignore[arg-type]
    )
    return tm, rec


@pytest.fixture
def store(tmp_path: Path) -> SqliteStateStore:
    return SqliteStateStore(tmp_path / "state.sqlite")


# ----------------------------------------------------------------------
# 발급
# ----------------------------------------------------------------------
async def test_issues_token_when_cache_empty(store: SqliteStateStore) -> None:
    tm, rec = make_manager(store)

    token = await tm.token()

    assert token == "tok-ABC"
    assert rec.calls == 1
    req = rec.requests[0]
    assert req.method == "POST"
    assert str(req.url) == f"{BASE}/oauth2/tokenP"


async def test_request_body_fields(store: SqliteStateStore) -> None:
    tm, rec = make_manager(store)
    await tm.token()

    assert rec.last_json() == {
        "grant_type": "client_credentials",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
    }


async def test_authorization_header_is_bearer(store: SqliteStateStore) -> None:
    tm, _ = make_manager(store)
    assert await tm.authorization() == "Bearer tok-ABC"


# ----------------------------------------------------------------------
# 캐시·재사용 (KIS_NOTES §3-2)
# ----------------------------------------------------------------------
async def test_second_call_reuses_cache_no_http(store: SqliteStateStore) -> None:
    tm, rec = make_manager(store)
    await tm.token()
    await tm.token()

    assert rec.calls == 1  # 두 번째는 HTTP 없이 캐시


async def test_token_persisted_to_state(store: SqliteStateStore) -> None:
    tm, _ = make_manager(store)
    await tm.token()

    snap = store.load_snapshot("kis_access_token")
    assert snap is not None
    assert snap["access_token"] == "tok-ABC"
    assert isinstance(snap["expires_at"], datetime)


async def test_restart_does_not_reissue(store: SqliteStateStore) -> None:
    """새 TokenManager(=재시작)가 캐시된 유효 토큰을 그대로 쓴다."""
    tm1, _ = make_manager(store)
    await tm1.token()

    # 두 번째 매니저는 새 recorder — 호출되면 발급이 일어난 것.
    tm2, rec2 = make_manager(store)
    token = await tm2.token()

    assert token == "tok-ABC"
    assert rec2.calls == 0


# ----------------------------------------------------------------------
# 만료·갱신
# ----------------------------------------------------------------------
async def test_refreshes_when_near_expiry(store: SqliteStateStore) -> None:
    # 캐시된 토큰이 5분 뒤 만료(잔여 < margin 600s) → 재발급해야 한다.
    near = Recorder(httpx.Response(200, json=token_body(expired_kst="2026-07-24 09:05:00")))
    tm1, _ = make_manager(store, near)
    await tm1.token()

    fresh = Recorder(httpx.Response(200, json=token_body(access="tok-NEW")))
    tm2, rec2 = make_manager(store, fresh)
    token = await tm2.token()

    assert token == "tok-NEW"
    assert rec2.calls == 1


async def test_expiry_parsed_as_kst_to_utc(store: SqliteStateStore) -> None:
    rec = Recorder(httpx.Response(200, json=token_body(expired_kst="2026-07-25 09:00:00")))
    tm, _ = make_manager(store, rec)
    await tm.token()

    # 09:00 KST == 00:00 UTC.
    assert tm.current_expiry == datetime(2026, 7, 25, 0, 0, 0, tzinfo=UTC)


async def test_ignores_bogus_expires_in(store: SqliteStateStore) -> None:
    """expires_in 이 90일이라 해도, 만료는 문자열(KST) 기준으로 3분 뒤다 → 재발급."""
    body = token_body(expired_kst="2026-07-24 09:03:00", expires_in=7776000)
    tm1, _ = make_manager(store, Recorder(httpx.Response(200, json=body)))
    await tm1.token()

    tm2, rec2 = make_manager(store, Recorder(httpx.Response(200, json=token_body(access="tok-2"))))
    assert await tm2.token() == "tok-2"
    assert rec2.calls == 1


# ----------------------------------------------------------------------
# 오류 처리
# ----------------------------------------------------------------------
async def test_http_error_raises_autherror(store: SqliteStateStore) -> None:
    tm, _ = make_manager(store, Recorder(httpx.Response(403, json={"error_description": "denied"})))
    with pytest.raises(AuthError):
        await tm.token()


async def test_missing_access_token_field_raises(store: SqliteStateStore) -> None:
    body = {"token_type": "Bearer", "access_token_token_expired": "2026-07-25 09:00:00"}
    tm, _ = make_manager(store, Recorder(httpx.Response(200, json=body)))
    with pytest.raises(AuthError):
        await tm.token()


async def test_missing_expiry_field_raises(store: SqliteStateStore) -> None:
    body = {"access_token": "tok", "token_type": "Bearer"}
    tm, _ = make_manager(store, Recorder(httpx.Response(200, json=body)))
    with pytest.raises(AuthError):
        await tm.token()


async def test_error_does_not_leak_secret(store: SqliteStateStore) -> None:
    tm, _ = make_manager(store, Recorder(httpx.Response(403, text="invalid appsecret")))
    with pytest.raises(AuthError) as exc:
        await tm.token()
    assert APP_SECRET not in str(exc.value)


# ----------------------------------------------------------------------
# 유량 (KIS_NOTES §3-1)
# ----------------------------------------------------------------------
async def test_rate_limiter_is_acquired_before_request(store: SqliteStateStore) -> None:
    class SpyBucket:
        def __init__(self) -> None:
            self.acquired = 0

        async def acquire(self, tokens: float = 1.0) -> float:
            self.acquired += 1
            return 0.0

    spy = SpyBucket()
    tm, rec = make_manager(store, rate_limiter=spy)
    await tm.token()

    assert spy.acquired == 1
    assert rec.calls == 1


# ----------------------------------------------------------------------
# 동시성
# ----------------------------------------------------------------------
async def test_concurrent_calls_issue_once(store: SqliteStateStore) -> None:
    import asyncio

    tm, rec = make_manager(store)
    await asyncio.gather(*(tm.token() for _ in range(5)))

    assert rec.calls == 1  # 락으로 중복 발급 방지


# ----------------------------------------------------------------------
# ApprovalManager — 웹소켓 접속키 (§19)
# ----------------------------------------------------------------------
def make_approval(recorder: Recorder | None = None) -> tuple[ApprovalManager, Recorder]:
    rec = recorder or Recorder(httpx.Response(200, json={"approval_key": "a2585daf-xyz"}))
    client = httpx.AsyncClient(transport=httpx.MockTransport(rec))
    mgr = ApprovalManager(base_url=BASE, app_key=APP_KEY, app_secret=APP_SECRET, client=client)
    return mgr, rec


async def test_approval_key_issued() -> None:
    mgr, rec = make_approval()
    assert await mgr.approval_key() == "a2585daf-xyz"
    assert rec.calls == 1
    req = rec.requests[0]
    assert str(req.url) == f"{BASE}/oauth2/Approval"


async def test_approval_request_uses_secretkey_field() -> None:
    """★ 함정 ★ WS 는 secretkey 필드에 appsecret 값을 넣는다 (§19)."""
    mgr, rec = make_approval()
    await mgr.approval_key()
    body = rec.last_json()
    assert body == {
        "grant_type": "client_credentials",
        "appkey": APP_KEY,
        "secretkey": APP_SECRET,  # 값은 appsecret 과 동일, 이름만 secretkey
    }
    assert "appsecret" not in body


async def test_approval_key_cached() -> None:
    mgr, rec = make_approval()
    await mgr.approval_key()
    await mgr.approval_key()
    assert rec.calls == 1  # 두 번째는 HTTP 없이 캐시


async def test_approval_invalidate_forces_reissue() -> None:
    mgr, rec = make_approval(
        Recorder(
            httpx.Response(200, json={"approval_key": "k1"}),
            httpx.Response(200, json={"approval_key": "k2"}),
        )
    )
    assert await mgr.approval_key() == "k1"
    mgr.invalidate()
    assert await mgr.approval_key() == "k2"
    assert rec.calls == 2


async def test_approval_http_error_raises() -> None:
    mgr, _ = make_approval(Recorder(httpx.Response(403, text="denied")))
    with pytest.raises(AuthError):
        await mgr.approval_key()


async def test_approval_missing_key_raises() -> None:
    mgr, _ = make_approval(Recorder(httpx.Response(200, json={"nope": "x"})))
    with pytest.raises(AuthError):
        await mgr.approval_key()


async def test_approval_repr_hides_base_only() -> None:
    mgr, _ = make_approval()
    assert APP_SECRET not in repr(mgr)
