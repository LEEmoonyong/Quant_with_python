"""TokenBucket 테스트 (KIS_NOTES §3-1, ARCHITECTURE §10).

**실제로 기다리지 않는다.** 단조시계와 `sleep` 을 가짜로 주입해 가상 시간만
앞으로 민다. 레이트리미터 테스트가 진짜로 자면 스위트가 초 단위로 느려지고,
느린 테스트는 곧 안 돌리는 테스트가 된다.

지키는 것: 유량이 설정값을 **넘지 않는다**. KIS 는 초과 시 계정을 일정 시간
막으므로, "대충 그 근처"로는 부족하다.
"""

import asyncio

import pytest

from qus.adapters.kis.ratelimit import TokenBucket
from qus.core.errors import ConfigError, ValidationError


class FakeClock:
    """가상 단조시계. `sleep` 은 기다리지 않고 시각만 앞당긴다.

    `sleep` 안에서 `asyncio.sleep(0)` 로 한 번 양보해, 동시 호출 테스트에서
    다른 태스크가 실제로 끼어들 기회를 준다.
    """

    def __init__(self) -> None:
        self.t = 0.0
        self.slept: list[float] = []

    def now(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.t += seconds
        await asyncio.sleep(0)

    def advance(self, seconds: float) -> None:
        """호출부가 시간을 직접 미는 용도(리필 검증)."""
        self.t += seconds


def bucket(rate: float = 4.0, **kw: object) -> tuple[TokenBucket, FakeClock]:
    clock = FakeClock()
    return TokenBucket(rate, clock=clock.now, sleep=clock.sleep, **kw), clock  # type: ignore[arg-type]


# ----------------------------------------------------------------------
# 기본 동작
# ----------------------------------------------------------------------
async def test_initial_burst_is_immediate() -> None:
    """가득 찬 버킷에서 capacity 만큼은 대기 없이 나간다."""
    tb, clock = bucket(rate=4.0)  # capacity 기본값 = rate = 4
    for _ in range(4):
        assert await tb.acquire() == 0.0
    assert clock.slept == []


async def test_waits_when_empty() -> None:
    """버스트를 소진하면 토큰 1개가 차는 시간(1/rate)만큼 기다린다."""
    tb, clock = bucket(rate=4.0)
    for _ in range(4):
        await tb.acquire()

    waited = await tb.acquire()

    assert waited == pytest.approx(0.25)
    assert clock.now() == pytest.approx(0.25)


async def test_sustained_rate_matches_configuration() -> None:
    """버스트를 뺀 나머지는 정확히 설정 속도로 나간다.

    12건 중 앞 4건은 버스트, 남은 8건은 4/s → 2초.
    """
    tb, clock = bucket(rate=4.0)
    for _ in range(12):
        await tb.acquire()

    assert clock.now() == pytest.approx(2.0)


async def test_refills_over_time() -> None:
    """시간이 지나면 토큰이 다시 찬다."""
    tb, clock = bucket(rate=4.0)
    for _ in range(4):
        await tb.acquire()

    clock.advance(0.5)  # 0.5초 = 토큰 2개

    assert await tb.acquire() == 0.0
    assert await tb.acquire() == 0.0
    assert await tb.acquire() > 0.0  # 세 번째는 없다


async def test_refill_is_capped_at_capacity() -> None:
    """오래 쉬어도 capacity 이상으로는 쌓이지 않는다.

    이게 없으면 밤새 놀던 프로세스가 아침에 수백 건을 한 번에 쏜다.
    """
    tb, clock = bucket(rate=4.0)
    clock.advance(3600.0)

    for _ in range(4):
        assert await tb.acquire() == 0.0
    assert await tb.acquire() > 0.0


async def test_explicit_capacity_allows_larger_burst() -> None:
    tb, clock = bucket(rate=4.0, capacity=8.0)
    for _ in range(8):
        assert await tb.acquire() == 0.0
    assert await tb.acquire() == pytest.approx(0.25)


async def test_multi_token_acquire() -> None:
    """가중치가 큰 호출은 토큰을 여러 개 쓴다."""
    tb, _ = bucket(rate=4.0)
    assert await tb.acquire(4.0) == 0.0
    assert await tb.acquire(2.0) == pytest.approx(0.5)


# ----------------------------------------------------------------------
# 동시성 — 유량은 태스크 수와 무관하다
# ----------------------------------------------------------------------
async def test_concurrent_acquires_do_not_exceed_rate() -> None:
    """동시에 몰려도 총 유량은 그대로다.

    락이 없으면 여러 태스크가 같은 토큰을 보고 동시에 통과한다.
    """
    tb, clock = bucket(rate=4.0)
    await asyncio.gather(*(tb.acquire() for _ in range(12)))

    assert clock.now() == pytest.approx(2.0)
    assert tb.available <= 0.0 + 1e-9


async def test_available_never_goes_negative() -> None:
    tb, _ = bucket(rate=4.0)
    await asyncio.gather(*(tb.acquire() for _ in range(10)))
    assert tb.available >= -1e-9


# ----------------------------------------------------------------------
# 컨텍스트 매니저 — 호출부가 acquire 를 빼먹지 못하게 하는 형태
# ----------------------------------------------------------------------
async def test_async_context_manager_consumes_a_token() -> None:
    tb, clock = bucket(rate=4.0)
    for _ in range(4):
        async with tb:
            pass
    async with tb:
        pass

    assert clock.now() == pytest.approx(0.25)


# ----------------------------------------------------------------------
# 자동 하향 / 복구 (KIS_NOTES §6)
# ----------------------------------------------------------------------
async def test_degrade_halves_the_rate() -> None:
    tb, clock = bucket(rate=8.0)
    assert tb.rate == pytest.approx(8.0)

    assert tb.degrade() == pytest.approx(4.0)

    for _ in range(4):  # capacity 도 함께 줄어든다 (버스트 비율 유지)
        await tb.acquire()
    assert await tb.acquire() == pytest.approx(0.25)


async def test_degrade_stops_at_min_rate() -> None:
    """아무리 맞아도 0 으로 수렴시키지 않는다. 0 이면 영원히 안 나간다."""
    tb, _ = bucket(rate=8.0, min_rate_per_sec=1.0)
    for _ in range(20):
        tb.degrade()
    assert tb.rate == pytest.approx(1.0)


async def test_degrade_rejects_bad_factor() -> None:
    tb, _ = bucket(rate=8.0)
    with pytest.raises(ValidationError):
        tb.degrade(1.0)
    with pytest.raises(ValidationError):
        tb.degrade(0.0)


async def test_restore_returns_to_configured_rate() -> None:
    tb, _ = bucket(rate=8.0)
    tb.degrade()
    tb.degrade()
    assert tb.rate == pytest.approx(2.0)

    tb.restore()

    assert tb.rate == pytest.approx(8.0)


async def test_degrade_clamps_existing_tokens_to_new_capacity() -> None:
    """하향 직후에 쌓여 있던 토큰으로 예전 속도만큼 쏘지 못한다."""
    tb, _ = bucket(rate=8.0)
    tb.degrade()  # rate 4, capacity 4
    assert tb.available == pytest.approx(4.0)


# ----------------------------------------------------------------------
# 잘못된 입력
# ----------------------------------------------------------------------
@pytest.mark.parametrize("rate", [0.0, -1.0])
async def test_rejects_non_positive_rate(rate: float) -> None:
    with pytest.raises(ConfigError):
        TokenBucket(rate)


async def test_rejects_capacity_below_one_token() -> None:
    with pytest.raises(ConfigError):
        TokenBucket(4.0, capacity=0.0)


async def test_rejects_min_rate_above_rate() -> None:
    with pytest.raises(ConfigError):
        TokenBucket(4.0, min_rate_per_sec=8.0)


@pytest.mark.parametrize("tokens", [0.0, -1.0])
async def test_rejects_non_positive_tokens(tokens: float) -> None:
    tb, _ = bucket()
    with pytest.raises(ValidationError):
        await tb.acquire(tokens)


async def test_rejects_request_larger_than_capacity() -> None:
    """capacity 를 넘는 요청은 영원히 못 채운다. 매달리게 두지 않고 거부한다."""
    tb, _ = bucket(rate=4.0)
    with pytest.raises(ValidationError):
        await tb.acquire(5.0)


# ----------------------------------------------------------------------
# 실제 시계로도 동작한다 (주입 없이 기본 인자)
# ----------------------------------------------------------------------
async def test_works_with_real_clock() -> None:
    tb = TokenBucket(100.0)  # 100/s → 대기해도 10ms 단위
    for _ in range(100):
        await tb.acquire()
    waited = await tb.acquire()
    assert waited > 0.0
