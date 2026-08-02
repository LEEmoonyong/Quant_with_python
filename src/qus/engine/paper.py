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
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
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
    """주기적으로 주문·포지션을 KIS 와 대조한다 (보정망, KIS_NOTES §4).

    `reconcile_orders` 는 UNKNOWN 해소뿐 아니라 **체결통보를 놓친 체결**도
    되살린다. 웹소켓이 끊긴 사이 난 체결이 여기로 들어오므로, 이 루프가 죽으면
    엔진 장부가 계좌와 조용히 벌어진다.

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
            await broker.reconcile_orders()  # type: ignore[attr-defined]
            await broker.reconcile_positions(local_positions, symbols=symbols)  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001 — reconcile 실패가 세션을 멈추면 안 된다
            log.warning("reconcile failed", error=str(exc))


@dataclass(frozen=True, slots=True)
class BarRoute:
    """봉 소스 하나와 그것이 담당하는 심볼·TF·프리로드.

    ## 왜 소스가 여럿인가

    티커별 TF 를 쓰면 한 세션이 **TF 마다 다른 소스**를 돌려야 한다 — 장중은 틱
    집계, 일봉은 폐장 후 벤더 조회이므로 구현 자체가 다르다 (D-008).

    소스 하나짜리 세션도 라우트 하나로 표현한다. "하나면 이것, 여럿이면 저것"
    같은 분기를 만들지 않는다 — 그 분기가 생기면 다중 TF 경로만 조용히 낡는다.

    프리로드가 라우트마다 있는 이유: 워밍업 조회 구간은 TF 로 역산하므로
    (`_warmup_lookback`) 5분봉과 일봉이 같은 조회를 쓸 수 없다.
    """

    source: object
    symbols: list[str]
    tf: Timeframe
    preload: Callable[[], Awaitable[list[Bar]]] | None = None


async def run_paper(
    *,
    engine: object,
    routes: Sequence[BarRoute],
    broker: object,
    stop: asyncio.Event,
    exec_ws: object | None = None,
    exec_tr_id: str = EXEC_TR_ID["paper"],
    exec_tr_key: str = "",
    reconcile_interval_sec: float = 30.0,
    startup_lookback_days: int = 7,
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
    #      라우트마다 따로 받는다 — 조회 구간이 TF 로 역산되기 때문이다.
    for route in routes:
        if route.preload is None:
            continue
        try:
            bars = await route.preload()
            if bars:
                engine.preload_warmup(bars)  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001 — 프리로드 실패가 세션을 막으면 안 된다
            log.warning(
                "warmup preload failed; continuing without warmup",
                tf=route.tf.value,
                error=str(exc),
            )

    # 2. 배선 — 모든 소스가 **같은 핸들러**로 들어온다. 엔진은 봉이 어느 소스에서
    #    왔는지 모르며, 심볼별 히스토리로 알아서 나눈다.
    for route in routes:
        route.source.on_bar(engine.bar_handler)  # type: ignore[attr-defined]
    broker.on_fill(engine.on_broker_fill)  # type: ignore[attr-defined]
    if exec_ws is not None:
        exec_ws.on_records(exec_tr_id, make_execution_handler(broker.apply_execution))  # type: ignore[attr-defined]
        await exec_ws.connect()  # type: ignore[attr-defined]
        await exec_ws.subscribe(exec_tr_id, exec_tr_key)  # type: ignore[attr-defined]

    # 2.5. ★ 밀린 체결 정리 — **`on_fill` 배선 뒤, 첫 봉 전에** (실측 2026-08-02).
    #
    #      세션이 꺼져 있던 사이에 난 체결은 체결통보를 받을 소켓이 없었다. 그걸
    #      정리하지 않고 첫 봉을 받으면, 엔진은 안 산 줄 알고 또 산다.
    #
    #      **순서가 중요하다.** `broker.on_fill(engine.on_broker_fill)` 보다 먼저
    #      돌리면 복구된 체결이 갈 곳이 없어 그대로 버려진다. 봉 소스보다 먼저
    #      돌려야 전략이 낡은 포지션으로 판단하지 않는다.
    #
    #      실패해도 세션을 멈추지 않는다 — 워밍업 프리로드와 같은 취지다. 다만
    #      조용히 넘어가지 않고 경고로 남긴다(그 세션의 포지션은 어긋난 채 돈다).
    if startup_lookback_days > 0:
        try:
            await broker.reconcile_orders(lookback_days=startup_lookback_days)  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "startup reconcile failed; positions may be stale",
                lookback_days=startup_lookback_days,
                error=str(exc),
            )

    # 3. 봉 소스 시작(피드 연결·구독 포함). 라우트마다 자기 심볼·TF 로 시작한다.
    for route in routes:
        await route.source.start(route.symbols, route.tf)  # type: ignore[attr-defined]
    all_symbols = sorted({s for route in routes for s in route.symbols})
    reconcile_task = asyncio.create_task(
        _reconcile_loop(broker, engine, stop, reconcile_interval_sec, sleep, set(all_symbols))
    )
    log.info(
        "paper session started",
        symbols=all_symbols,
        timeframes=[route.tf.value for route in routes],
        exec=exec_ws is not None,
    )

    # 4. 종료 신호 대기 → 우아한 종료
    try:
        await stop.wait()
    finally:
        reconcile_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reconcile_task
        for route in routes:
            # 하나가 실패해도 나머지를 닫는다 — 안 닫으면 소켓·태스크가 남는다.
            try:
                await route.source.close()  # type: ignore[attr-defined]
            except Exception as exc:  # noqa: BLE001
                log.warning("bar source close failed", tf=route.tf.value, error=str(exc))
        if exec_ws is not None:
            await exec_ws.close()  # type: ignore[attr-defined]
        engine.save_snapshot()  # type: ignore[attr-defined]
        log.info("paper session stopped")
