"""페이퍼/실전 세션 오케스트레이션 (Phase 4 진행순서 10).

지금까지 만든 조각을 배선해 하나의 실행 세션으로 돌린다:

```
AlpacaFeed ─틱─▶ TickAggregatedBarSource ─봉─▶ LiveEngine.on_bar
                                                    │ 신호→주문
                                                    ▼
                                               KISBroker.submit
KisWsClient(H0GSCNI9) ─체결통보─▶ apply_execution ─Fill─▶ LiveEngine.on_broker_fill
                       (+ reconcile 루프가 보정)
```

**이 함수는 배관과 수명주기만 담는다.** 컴포넌트는 전부 주입받으므로(호출부가 실물
또는 가짜를 넣는다), 네트워크 없이 배선을 테스트할 수 있다. 실제 배선은 `cli.py`
한 곳에서만 실물로 이뤄진다.

체결은 폴링하지 않는다 — 1차 경로는 웹소켓 체결통보(§18-2), `reconcile` 은 보정망이다.
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import datetime

import structlog

from qus.adapters.kis import codec
from qus.adapters.kis.codec import ExecutionEvent
from qus.core.errors import BrokerError
from qus.core.models import Bar, Timeframe

log = structlog.get_logger(__name__)

RecordsHandler = Callable[[list[list[str]], datetime], Awaitable[None]]

#: 체결통보 TR ID (§18-2). 환경별로 다르다.
EXEC_TR_ID = {"paper": "H0GSCNI9", "live": "H0GSCNI0"}


def make_execution_handler(apply: Callable[[ExecutionEvent], Awaitable[None]]) -> RecordsHandler:
    """웹소켓 체결통보 레코드를 디코드해 `broker.apply_execution` 으로 흘린다.

    한 레코드가 망가져도(필드 부족 등) 그 레코드만 버리고 계속한다 — 한 건 때문에
    체결 스트림 전체를 죽이지 않는다.
    """

    async def handler(records: list[list[str]], received_at: datetime) -> None:
        for fields in records:
            try:
                event = codec.decode_execution_report(fields, received_at=received_at)
            except BrokerError as exc:
                log.warning("dropped malformed execution report", error=str(exc))
                continue
            await apply(event)

    return handler


async def _reconcile_loop(
    broker: object,
    engine: object,
    stop: asyncio.Event,
    interval_sec: float,
    sleep: Callable[[float], Awaitable[None]],
    symbols: set[str] | None = None,
) -> None:
    """주기적으로 UNKNOWN·포지션을 KIS 와 대조한다 (보정망, KIS_NOTES §4).

    포지션 대조는 **거래하는 심볼만** 본다 — 계좌의 무관한 기존 보유까지 비교하면
    영원히 불일치 경보가 울린다. reconcile 실패가 세션을 죽이면 안 되므로 넓게 잡아
    로그만 남기고 계속한다.
    """
    while not stop.is_set():
        await sleep(interval_sec)
        if stop.is_set():
            break
        try:
            local_positions = engine.positions()  # type: ignore[attr-defined]
            await broker.reconcile_unknowns()  # type: ignore[attr-defined]
            await broker.reconcile_positions(local_positions, symbols=symbols)  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001 — reconcile 실패가 세션을 멈추면 안 된다
            log.warning("reconcile failed", error=str(exc))


async def run_paper(
    *,
    engine: object,
    bar_source: object,
    broker: object,
    symbols: list[str],
    tf: Timeframe,
    stop: asyncio.Event,
    exec_ws: object | None = None,
    exec_tr_id: str = EXEC_TR_ID["paper"],
    exec_tr_key: str = "",
    reconcile_interval_sec: float = 30.0,
    preload: Callable[[], Awaitable[list[Bar]]] | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """세션 한 판: 복구 → 프리로드 → 배선 → 시작 → `stop` 대기 → 우아한 종료.

    `stop` 은 호출부가 킬스위치 파일·SIGINT 로 set 한다. 종료 시 봉소스·웹소켓을
    닫고 마지막 스냅샷을 저장한다(어느 시점에 죽어도 상태가 남게, SPEC N4).

    `preload` 를 주면 봉 소스를 켜기 **전에** 최근 마감 봉을 받아 엔진을 워밍업
    시킨다(Phase 4-1 ①). 프리로드는 최적화지 필수가 아니므로, 조회가 실패해도
    세션을 멈추지 않고 워밍업 없이 계속한다(라이브로 0부터 채운다).
    """
    # 1. 재시작 복구
    engine.restore_snapshot()  # type: ignore[attr-defined]
    recover = getattr(broker, "recover", None)
    if callable(recover):
        recover()

    # 1.5. 워밍업 프리로드 — 봉 소스 시작 전에 히스토리를 채운다(주문 없음).
    if preload is not None:
        try:
            bars = await preload()
            if bars:
                engine.preload_warmup(bars)  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001 — 프리로드 실패가 세션을 막으면 안 된다
            log.warning("warmup preload failed; continuing without warmup", error=str(exc))

    # 2. 배선
    bar_source.on_bar(engine.bar_handler)  # type: ignore[attr-defined]
    broker.on_fill(engine.on_broker_fill)  # type: ignore[attr-defined]
    if exec_ws is not None:
        exec_ws.on_records(exec_tr_id, make_execution_handler(broker.apply_execution))  # type: ignore[attr-defined]
        await exec_ws.connect()  # type: ignore[attr-defined]
        await exec_ws.subscribe(exec_tr_id, exec_tr_key)  # type: ignore[attr-defined]

    # 3. 봉 소스 시작(피드 연결·구독 포함)
    await bar_source.start(symbols, tf)  # type: ignore[attr-defined]
    reconcile_task = asyncio.create_task(
        _reconcile_loop(broker, engine, stop, reconcile_interval_sec, sleep, set(symbols))
    )
    log.info("paper session started", symbols=symbols, tf=tf.value, exec=exec_ws is not None)

    # 4. 종료 신호 대기 → 우아한 종료
    try:
        await stop.wait()
    finally:
        reconcile_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reconcile_task
        await bar_source.close()  # type: ignore[attr-defined]
        if exec_ws is not None:
            await exec_ws.close()  # type: ignore[attr-defined]
        engine.save_snapshot()  # type: ignore[attr-defined]
        log.info("paper session stopped")
