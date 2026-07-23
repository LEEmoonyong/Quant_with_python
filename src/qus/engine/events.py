"""EventBus — 타입 기반 asyncio 발행/구독.

라이브 엔진의 부품들(피드, 엔진, 상태 저장, 알림)이 서로를 직접 부르지 않고
이벤트로 느슨하게 잇는 통로다.

## 결정성이 우선이다

핸들러는 **구독한 순서대로, 순차로 await** 된다. `asyncio.gather` 로 병렬
디스패치하면 빠르지만 처리 순서가 스케줄러에 좌우되어, 같은 이벤트 열이
실행마다 다른 상태를 만들 수 있다. 이 시스템에서 비결정성은 성능보다 비싸다
(대칭성 테스트가 재현되지 않으면 아무것도 검증할 수 없다).

## 핸들러 예외는 삼키지 않는다

주문·체결 처리 중의 예외를 삼키면 돈이 새는 자리가 조용해진다. 예외는
발행자에게 그대로 올라간다. "일부 핸들러 실패를 허용"이 필요해지면 그 핸들러가
스스로 try 하면 된다 — 버스가 대신 삼켜주는 순간 모든 핸들러의 실패가 보이지
않게 된다.
"""

from collections.abc import Awaitable, Callable
from typing import TypeVar

import structlog

log = structlog.get_logger(__name__)

T = TypeVar("T")


class EventBus:
    """타입을 키로 쓰는 발행/구독. 핸들러는 구독 순서대로 순차 실행된다."""

    def __init__(self) -> None:
        # 이벤트 타입 -> 핸들러 목록. dict 삽입 순서가 곧 디스패치 순서다.
        self._handlers: dict[type, list[Callable[..., Awaitable[None]]]] = {}

    def subscribe(self, event_type: type[T], handler: Callable[[T], Awaitable[None]]) -> None:
        self._handlers.setdefault(event_type, []).append(handler)

    async def publish(self, event: object) -> None:
        """이벤트 타입에 **정확히 일치**하는 구독자에게 순차 전달한다.

        상속 매칭(부모 타입 구독자에게도 전달)은 일부러 하지 않는다.
        이벤트 계층이 생기면 "누가 이걸 받지?"를 코드에서 읽을 수 없게 된다.
        """
        for handler in self._handlers.get(type(event), []):
            await handler(event)

    def subscriber_count(self, event_type: type) -> int:
        return len(self._handlers.get(event_type, []))
