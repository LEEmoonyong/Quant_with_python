"""TokenBucket — KIS REST 호출 유량 제한 (ARCHITECTURE §10, KIS_NOTES §3-1).

**모든 REST 호출이 예외 없이 이 버킷을 통과해야 한다.** 우회하는 호출이 하나라도
있으면 유량 초과로 계정이 일정 시간 막히고, 그 시간에는 주문도 조회도 나가지 않는다.
그래서 Phase 4 의 첫 태스크가 이것이다 — 나중에 끼워 넣으면 반드시 빠뜨린 경로가 생긴다.

## 왜 토큰 버킷인가

"초당 N건"을 지키는 방법은 두 가지다. 매 호출 사이에 `1/N` 초를 자는 것(고정 간격)과
토큰 버킷이다. 고정 간격은 조용하던 구간의 여유를 못 쓴다 — 30초 쉬다가 잔고 조회
3건을 연달아 보내야 할 때도 한 건씩 끊어 나간다. 토큰 버킷은 그 여유를 `capacity`
만큼만 모아 뒀다가 쓰고, 평균 유량은 그대로 `rate` 로 묶는다.

## 하향과 복구

레이트리밋 에러를 받으면 즉시 재시도하지 않는다 (KIS_NOTES §6). 호출부가
지수 백오프로 기다리는 동안 `degrade()` 로 버킷 속도 자체를 낮춰, **다음 호출부터**
느려지게 한다. 백오프만 하고 속도를 그대로 두면 같은 벽에 계속 부딪힌다.
`min_rate_per_sec` 아래로는 내리지 않는다 — 0 으로 수렴하면 영원히 안 나간다.

## 시계 주입

`clock` 은 **단조시계**(`time.monotonic`)다. 벽시계를 쓰면 NTP 보정이나 서머타임
전환으로 시각이 뒤로 갈 때 토큰이 음수만큼 차거나 무한 대기가 생긴다.
테스트는 가짜 시계를 주입해 실제로 자지 않는다.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from types import TracebackType

import structlog

from qus.core.errors import ConfigError, ValidationError

log = structlog.get_logger(__name__)

_DEFAULT_DEGRADE_FACTOR = 0.5
_DEFAULT_MIN_RATE_PER_SEC = 1.0
# 부동소수 오차로 "0.9999999 개 남았는데 1개가 필요하다"며 한 바퀴 더 도는 것을 막는다.
_EPSILON = 1e-9


class TokenBucket:
    """비동기 토큰 버킷 레이트리미터.

    초당 `rate_per_sec` 개의 토큰이 차고, 최대 `capacity` 개까지 쌓인다.
    `acquire()` 는 토큰이 찰 때까지 기다린 뒤 소비한다.
    """

    def __init__(
        self,
        rate_per_sec: float,
        *,
        capacity: float | None = None,
        min_rate_per_sec: float = _DEFAULT_MIN_RATE_PER_SEC,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        """`capacity` 기본값은 `rate_per_sec` — 1초치 버스트."""
        if rate_per_sec <= 0:
            raise ConfigError(f"rate_per_sec 는 0보다 커야 한다: {rate_per_sec}")
        burst = float(capacity) if capacity is not None else float(rate_per_sec)
        if burst < 1.0:
            raise ConfigError(f"capacity 는 최소 1 토큰이어야 한다: {burst}")
        if min_rate_per_sec <= 0:
            raise ConfigError(f"min_rate_per_sec 는 0보다 커야 한다: {min_rate_per_sec}")
        if min_rate_per_sec > rate_per_sec:
            raise ConfigError(
                f"min_rate_per_sec({min_rate_per_sec}) 가 rate_per_sec({rate_per_sec}) 보다 크다"
            )

        self._configured_rate = float(rate_per_sec)
        self._min_rate = float(min_rate_per_sec)
        # 버스트 비율. 속도가 바뀌면 capacity 도 같은 비율로 따라간다 — 속도를 낮췄는데
        # 버스트가 그대로면 하향 직후에 예전 속도만큼 쏟아진다.
        self._burst_ratio = burst / self._configured_rate

        self._rate = self._configured_rate
        self._capacity = burst
        self._tokens = burst

        self._clock = clock if clock is not None else time.monotonic
        self._sleep = sleep if sleep is not None else asyncio.sleep
        self._last = self._clock()
        # 락이 없으면 여러 태스크가 같은 잔량을 보고 동시에 통과한다.
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # 조회
    # ------------------------------------------------------------------
    @property
    def rate(self) -> float:
        """현재 유효 속도(초당 토큰). `degrade()` 로 낮아질 수 있다."""
        return self._rate

    @property
    def capacity(self) -> float:
        return self._capacity

    @property
    def available(self) -> float:
        """지금 시점의 잔여 토큰. 관측·테스트용이며 소비하지 않는다."""
        return min(self._capacity, self._tokens + (self._clock() - self._last) * self._rate)

    # ------------------------------------------------------------------
    # 소비
    # ------------------------------------------------------------------
    async def acquire(self, tokens: float = 1.0) -> float:
        """토큰이 찰 때까지 기다린 뒤 소비한다. 실제로 기다린 초를 반환한다."""
        if tokens <= 0:
            raise ValidationError(f"tokens 는 0보다 커야 한다: {tokens}")
        if tokens > self._capacity + _EPSILON:
            # 영원히 못 채운다. 매달려 있게 두지 않고 즉시 거부한다.
            raise ValidationError(
                f"요청 토큰({tokens})이 capacity({self._capacity})를 넘는다. "
                "이 호출은 어떤 시점에도 통과할 수 없다"
            )

        waited = 0.0
        async with self._lock:
            while True:
                self._refill()
                if self._tokens + _EPSILON >= tokens:
                    self._tokens -= tokens
                    return waited
                delay = (tokens - self._tokens) / self._rate
                await self._sleep(delay)
                waited += delay

    async def __aenter__(self) -> "TokenBucket":
        await self.acquire()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        # 토큰은 돌려주지 않는다. 실패한 호출도 서버 입장에서는 한 건이다.
        return None

    # ------------------------------------------------------------------
    # 속도 조절 (KIS_NOTES §6)
    # ------------------------------------------------------------------
    def degrade(self, factor: float = _DEFAULT_DEGRADE_FACTOR) -> float:
        """레이트리밋 에러를 받았을 때 속도를 낮춘다. 새 속도를 반환한다."""
        if not 0.0 < factor < 1.0:
            raise ValidationError(f"factor 는 0과 1 사이여야 한다: {factor}")
        new_rate = max(self._min_rate, self._rate * factor)
        if new_rate == self._rate:
            return self._rate
        log.warning(
            "rate limiter degraded",
            previous_rate=self._rate,
            new_rate=new_rate,
            min_rate=self._min_rate,
        )
        self._apply_rate(new_rate)
        return self._rate

    def restore(self) -> None:
        """설정된 원래 속도로 되돌린다."""
        if self._rate == self._configured_rate:
            return
        log.info("rate limiter restored", previous_rate=self._rate, new_rate=self._configured_rate)
        self._apply_rate(self._configured_rate)

    # ------------------------------------------------------------------
    # 내부
    # ------------------------------------------------------------------
    def _refill(self) -> None:
        now = self._clock()
        elapsed = now - self._last
        if elapsed > 0:
            self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
        self._last = now

    def _apply_rate(self, new_rate: float) -> None:
        # 속도를 바꾸기 전에 예전 속도로 쌓인 만큼을 먼저 반영한다.
        self._refill()
        self._rate = new_rate
        self._capacity = max(1.0, new_rate * self._burst_ratio)
        self._tokens = min(self._tokens, self._capacity)
