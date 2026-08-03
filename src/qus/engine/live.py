"""LiveEngine 골격 — BarSource 에서 봉을 받아 전략을 돌린다 (Phase 3).

**이 파일의 봉 처리 순서는 `backtest.py` 와 문자 그대로 같아야 한다.**

```
봉 도착
  1. broker.on_bar(bar)     (시뮬 브로커일 때 — 이전 봉 주문이 이 봉 시가에 체결)
  2. portfolio.apply(fill)  + risk.on_fill + strategy.on_fill
  3. 워밍업 판정 → on_start
  4. strategy.on_bar → planner.plan → broker.submit
  5. risk.on_bar (쿨다운 시간축)
  6. equity 기록
```

대칭성의 구조: Strategy / SignalPlanner / RiskManager 는 BacktestEngine 과
**같은 클래스**다 (ARCHITECTURE §8). 이 파일에 남는 것은 순서 조율뿐이고,
그 순서가 같은지를 대칭성 테스트(`tests/integration/test_symmetry.py`)가
digest 비교로 검증한다.

## 아직 없는 것 (Phase 4)

- 실브로커(KIS) 연결·재연결·reconciliation 루프
- 장 시간 관리 (개장 전 워밍업 로드, 폐장 후 스냅샷)

지금은 "봉이 들어오면 백테스트와 똑같이 처리한다"는 골격까지다. 그 골격이
맞는지부터 증명해야 나머지를 얹을 수 있다.
"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from datetime import timedelta
from decimal import Decimal

import structlog

from qus.core.errors import EngineError
from qus.core.models import Bar, Fill, Order, OrderType, Position
from qus.core.planner import PlanRejected, RiskChecker, SignalPlanner, SymbolPlan
from qus.core.portfolio import Portfolio
from qus.core.ports import (
    BrokerPort,
    CandlestickSet,
    ChartPatternSet,
    FundamentalSet,
    IndicatorSet,
    StateStore,
    TalibFunctionSet,
)
from qus.core.strategy.base import Strategy
from qus.core.strategy.context import StrategyContext
from qus.engine.results import BacktestResult, EquityPoint, Rejection

log = structlog.get_logger(__name__)


class LiveEngine:
    """`BarSource` 가 주는 마감 봉을 백테스트와 같은 순서로 처리한다.

    브로커는 `BrokerPort` 로 받는다. 시뮬 브로커(리플레이 검증)면 `on_bar` 를
    가지고 있어 엔진이 봉을 밀어 체결을 진행시키고, 실브로커(Phase 4)는
    체결이 웹소켓 콜백(`on_fill`)으로 들어온다.
    """

    def __init__(
        self,
        strategy: Strategy,
        broker: BrokerPort,
        indicators: IndicatorSet,
        *,
        initial_cash: Decimal,
        target_weight_pct: Decimal,
        risk: RiskChecker | None = None,
        state_store: StateStore | None = None,
        candles: CandlestickSet | None = None,
        talib_functions: TalibFunctionSet | None = None,
        patterns: ChartPatternSet | None = None,
        fundamentals: FundamentalSet | None = None,
        order_type: OrderType = OrderType.MARKETABLE_LIMIT,
        plans: Mapping[str, SymbolPlan] | None = None,
    ) -> None:
        if not isinstance(initial_cash, Decimal):
            raise EngineError(f"initial_cash 는 Decimal 이어야 한다: {initial_cash!r}")

        self._strategy = strategy
        self._broker = broker
        self._indicators = indicators
        self._initial_cash = initial_cash
        # 신호->주문 변환은 BacktestEngine 과 같은 클래스다 (대칭성의 핵심)
        # 심볼별 실행 설정(비율·주문유형·분할). 없는 심볼은 위의 기본값으로 돈다.
        self._planner = SignalPlanner(
            target_weight_pct=target_weight_pct,
            risk=risk,
            order_type=order_type,
            plans=plans,
        )
        self._risk = risk
        self._state = state_store
        # 캔들패턴은 numpy 짝이 없는 선택 포트다. BacktestEngine 과 같은 자리에
        # 같은 방식으로 둔다 — 여기가 갈리면 대칭성이 깨진다 (D-015).
        self._candles = candles
        # TA-Lib 함수 집합도 같은 이유로 BacktestEngine 과 같은 자리에 둔다.
        self._talib_functions = talib_functions
        # 차트 패턴은 선택 포트가 아니다(표준 라이브러리 구현). 그래도 엔진이
        # 직접 만들지 않는다 — 엔진은 core 만 import 한다. 배선은 구성 지점의 일이다.
        self._patterns = patterns
        # 재무 지표는 FMP_API_KEY 가 있을 때만 주입된다 (선택 포트).
        self._fundamentals = fundamentals

        self._portfolio = Portfolio(cash_usd=initial_cash)
        # 심볼별 히스토리 (Phase 4-1 ④-b). 전략이 보는 `ctx.history` 는 **그 심볼의
        # 봉만** 담는다 — 그래서 기존 단일심볼 전략이 수정 없이 그대로 동작한다.
        # BacktestEngine 도 같은 구조다(대칭성).
        self._histories: dict[str, list[Bar]] = {}
        # 보유 종목 평가용 최근 종가. 봉마다 갱신하며 **누적**한다. 심볼 하나만 담으면
        # 다른 종목 봉이 올 때 그 종목 평가액이 사라져 equity 가 튄다.
        self._marks: dict[str, Decimal] = {}
        self._fills: list[Fill] = []
        self._orders: list[Order] = []
        self._curve: list[EquityPoint] = []
        self._rejections: list[Rejection] = []
        self._seq = 0
        #: on_start 를 이미 부른 심볼. 종목마다 워밍업이 차는 시점이 다르다.
        self._started: set[str] = set()
        #: 마지막으로 처리한 봉. 체결통보의 전략 컨텍스트 기준이 된다.
        self._last_bar: Bar | None = None

    # ------------------------------------------------------------------
    @property
    def bar_handler(self) -> Callable[[Bar], Awaitable[None]]:
        """`BarSource.on_bar` 에 등록할 핸들러."""
        return self._on_bar

    def preload_warmup(self, bars: list[Bar]) -> None:
        """세션 시작 시 최근 마감 봉으로 히스토리·지표를 미리 채운다 (Phase 4-1 ①).

        프리로드 봉으로는 **절대 주문을 내지 않는다** — planner/submit 을 타지 않고
        `_histories` 만 채운 뒤, 워밍업이 찬 **심볼마다** `strategy.on_start` 를 한 번 호출한다.
        그러면 첫 라이브 봉부터 차트와 같은 타이밍에 신호가 난다(과거 봉으로 매매하지
        않는다). `_on_bar` 의 정상 경로와 분리돼 있어 대칭성(backtest.py)에 영향을
        주지 않는다. 라이브 봉을 받기 **전에**, 한 번만 부른다.

        검증은 `_on_bar` 와 같다: 전부 마감 봉, 같은 심볼, 시간 오름차순. 프리로드
        마지막 봉과 첫 라이브 봉 사이의 작은 갭은 지표가 감내한다.
        """
        if self._histories:
            raise EngineError("프리로드는 라이브 봉 처리 전에 한 번만 가능하다")
        if not bars:
            return

        # 심볼별로 나눠 담는다 (Phase 4-1 ④-b). 여러 종목 봉이 섞여 들어와도 되며,
        # 같은 심볼 안에서만 시간 오름차순이면 된다.
        grouped: dict[str, list[Bar]] = {}
        for bar in bars:
            if not bar.is_final:
                raise EngineError(f"프리로드에 미확정 봉이 있다: {bar.ts.isoformat()} (규칙 5)")
            same = grouped.setdefault(bar.symbol, [])
            if same and bar.ts <= same[-1].ts:
                raise EngineError(
                    f"{bar.symbol} 프리로드 봉이 시간순이 아니다: {same[-1].ts} 다음에 {bar.ts}"
                )
            same.append(bar)

        warmup = self._strategy.warmup_bars
        seeded: list[str] = []
        for symbol in sorted(grouped):
            history = grouped[symbol]
            self._histories[symbol] = history
            last = history[-1]
            self._marks[symbol] = last.close
            self._last_bar = last
            if len(history) >= warmup:
                self._strategy.on_start(list(history), self._context(last, history, self._marks))
                self._started.add(symbol)
                seeded.append(symbol)

        log.info(
            "warmup preloaded",
            symbols=sorted(grouped),
            bars=len(bars),
            warmup=warmup,
            on_start=seeded,
        )

    async def on_broker_fill(self, fill: Fill) -> None:
        """실브로커(KIS)의 체결통보로 **비동기로** 들어오는 체결을 반영한다 (Phase 4).

        시뮬 브로커는 `on_bar` 에서 봉 경계에 체결을 준다(대칭성 경로). 실브로커는
        체결 시각이 봉과 무관하므로 웹소켓 콜백으로 들어온 즉시 반영한다. 반영 순서는
        `_on_bar` 의 체결 블록과 같다(포트폴리오→상태→리스크→전략). 전략 컨텍스트는
        마지막으로 처리한 봉 기준이며, 아직 봉이 없으면 `strategy.on_fill` 은 건너뛴다.

        `broker.on_fill(handler)` 에 이 메서드를 등록한다. 실브로커에는 `on_bar` 가
        없어 `_on_bar` 의 체결 블록이 비므로 이중 반영은 없다.
        """
        before = self._portfolio.realized_pnl
        self._portfolio.apply(fill)
        self._fills.append(fill)
        if self._state is not None:
            self._state.record_fill(fill)
        if self._risk is not None:
            self._risk.on_fill(fill, realized_delta=self._portfolio.realized_pnl - before)
        # 분할 회차의 기준가. BacktestEngine 과 같은 자리에서 부른다(대칭성).
        self._planner.on_fill(fill)
        # 전략 컨텍스트는 **체결된 심볼의** 히스토리로 만든다. 마지막으로 처리한 봉이
        # 다른 종목일 수 있으므로, 그 종목 히스토리를 넘기면 전략이 엉뚱한 계열을 본다.
        history = self._histories.get(fill.symbol)
        if history:
            self._strategy.on_fill(fill, self._context(history[-1], history, self._marks))
        self.save_snapshot()
        log.info(
            "broker fill applied",
            symbol=fill.symbol,
            side=fill.side.value,
            qty=str(fill.qty),
            price=str(fill.price),
        )

    def positions(self) -> list[Position]:
        """엔진이 보는(체결 기준) 현재 포지션. reconciliation 이 KIS 잔고와 대조한다."""
        return [self._portfolio.positions[s] for s in sorted(self._portfolio.positions)]

    async def _on_bar(self, bar: Bar) -> None:
        if not bar.is_final:
            raise EngineError(f"미확정 봉이 들어왔다: {bar.ts.isoformat()} (규칙 5)")
        # 멀티심볼 (Phase 4-1 ④-b): 심볼별로 라우팅한다. 순서 규칙은 BacktestEngine
        # `_validate` 와 같다 — **같은 심볼 안에서만** 엄격히 증가하면 된다. 종목이
        # 다르면 시각이 같거나 앞뒤가 바뀌어 도착할 수 있다(피드마다 지연이 다르다).
        history = self._histories.setdefault(bar.symbol, [])
        if history and bar.ts <= history[-1].ts:
            raise EngineError(
                f"{bar.symbol} 봉이 시간순이 아니다: {history[-1].ts} 다음에 {bar.ts}"
            )

        history.append(bar)
        self._last_bar = bar
        warmup = self._strategy.warmup_bars

        # 1. 시뮬 브로커면 봉을 밀어 이전 주문을 체결시킨다. 실브로커는 이
        #    메서드가 없고 체결이 콜백으로 들어온다 (Phase 4).
        sim_on_bar = getattr(self._broker, "on_bar", None)
        fills = await sim_on_bar(bar) if sim_on_bar is not None else []

        # 2. 체결 반영 — backtest.py 와 문자 그대로 같은 순서
        self._marks[bar.symbol] = bar.close
        marks = self._marks
        for fill in fills:
            before = self._portfolio.realized_pnl
            self._portfolio.apply(fill)
            self._fills.append(fill)
            if self._state is not None:
                self._state.record_fill(fill)
            if self._risk is not None:
                self._risk.on_fill(fill, realized_delta=self._portfolio.realized_pnl - before)
            self._planner.on_fill(fill)
            self._strategy.on_fill(fill, self._context(bar, history, marks))

        # 3. 워밍업 — **심볼마다** 한 번만. 프리로드가 이미 불렀으면 건너뛴다.
        #    (프리로드가 없으면 그 심볼의 len==warmup 인 첫 봉에서 정확히 한 번.)
        if bar.symbol not in self._started and len(history) >= warmup:
            self._strategy.on_start(list(history), self._context(bar, history, marks))
            self._started.add(bar.symbol)

        # 4. 신호 → 주문
        if len(history) >= warmup:
            ctx = self._context(bar, history, marks)
            # 매매 기간이 끝난 티커는 청산 신호로 갈아끼워진다.
            # BacktestEngine 과 **같은 자리**다 (대칭성, ARCHITECTURE §8).
            signals = self._planner.apply_window(
                bar,
                ctx,
                # 손절·익절·트레일링이 먼저다. 걸리면 전략 신호를 청산으로
                # 갈아끼운다 — **두 엔진이 같은 자리에서** 부른다(대칭성).
                self._planner.apply_protective(bar, ctx, self._strategy.on_bar(bar, ctx)),
            )
            for signal in signals:
                planned = self._planner.plan(signal, bar, ctx, self._seq)
                if isinstance(planned, PlanRejected):
                    self._rejections.append(
                        Rejection(
                            ts=bar.ts,
                            symbol=signal.symbol,
                            rule=planned.rule,
                            detail=planned.detail,
                        )
                    )
                    continue
                self._seq += 1
                if self._state is not None:
                    self._state.record_order(planned)
                submitted = await self._broker.submit(planned)
                if self._state is not None:
                    self._state.record_order(submitted)
                self._orders.append(submitted)

        # 5. 쿨다운 시간축 — backtest.py 와 같은 위치
        if self._risk is not None:
            self._risk.on_bar()

        # 6. 자산 기록 + 스냅샷. 봉마다 저장해야 어느 시점에 죽어도 마지막
        #    마감 봉까지의 상태가 남는다.
        self._curve.append(
            EquityPoint(
                ts=bar.ts, equity=self._portfolio.equity(marks), cash=self._portfolio.cash_usd
            )
        )
        self.save_snapshot()

    # ------------------------------------------------------------------
    # 상태 영속화 (SPEC N4) — 강제 종료 후 재시작 복구
    # ------------------------------------------------------------------
    SNAPSHOT_KEY = "live_engine"

    def save_snapshot(self) -> None:
        """포지션·현금·실현손익을 StateStore 에 남긴다. 봉 처리 뒤마다 불러도 싸다."""
        if self._state is None:
            return
        self._state.save_snapshot(
            self.SNAPSHOT_KEY,
            {
                "cash_usd": self._portfolio.cash_usd,
                "realized_pnl": self._portfolio.realized_pnl,
                "positions": {
                    symbol: {
                        "qty": position.qty,
                        "avg_price": position.avg_price,
                        "opened_at": position.opened_at,
                    }
                    # 정렬: 스냅샷 내용까지 결정적으로
                    for symbol, position in sorted(self._portfolio.positions.items())
                },
            },
        )

    def restore_snapshot(self) -> bool:
        """저장된 스냅샷이 있으면 포트폴리오를 복원한다. 없으면 False.

        재시작 직후, 봉을 받기 전에 부른다. 복원 후에는 브로커 잔고와의
        대조(reconciliation)가 따라와야 한다 — 그건 Phase 4 의 몫이다.
        """
        if self._state is None:
            return False
        data = self._state.load_snapshot(self.SNAPSHOT_KEY)
        if data is None:
            return False
        from qus.core.models import Position  # 지역 import: 순환 없음, 복구 경로 전용

        self._portfolio.cash_usd = data["cash_usd"]  # type: ignore[assignment]
        self._portfolio.realized_pnl = data["realized_pnl"]  # type: ignore[assignment]
        self._portfolio.positions.clear()
        positions = data.get("positions")
        assert isinstance(positions, dict)
        for symbol, raw in positions.items():
            assert isinstance(raw, dict)
            self._portfolio.positions[symbol] = Position(
                symbol=symbol,
                qty=raw["qty"],
                avg_price=raw["avg_price"],
                opened_at=raw["opened_at"],
            )
        log.info(
            "portfolio restored from snapshot",
            cash=str(self._portfolio.cash_usd),
            positions=len(self._portfolio.positions),
        )
        return True

    # ------------------------------------------------------------------
    def result(self) -> BacktestResult:
        """지금까지의 거래 내역. 대칭성 테스트가 digest 를 비교한다."""
        if not self._histories:
            raise EngineError("처리된 봉이 없다")
        # 구간은 **전 종목을 통틀어** 처음~마지막 봉이다. 종목마다 시작이 다를 수 있다.
        all_bars = [b for history in self._histories.values() for b in history]
        first = min(all_bars, key=lambda b: b.ts)
        last = max(all_bars, key=lambda b: b.ts)
        return BacktestResult(
            strategy=type(self._strategy).__name__,
            symbols=tuple(sorted(self._histories)),
            tf=first.tf,
            start=first.ts,
            end=last.ts,
            initial_cash=self._initial_cash,
            final_equity=self._portfolio.equity(self._marks),
            fills=tuple(self._fills),
            orders=tuple(self._orders),
            equity_curve=tuple(self._curve),
            rejections=tuple(self._rejections),
            realized_pnl=self._portfolio.realized_pnl,
        )

    def _context(self, bar: Bar, history: list[Bar], marks: dict[str, Decimal]) -> StrategyContext:
        return StrategyContext(
            # now 는 봉 마감 시각 — backtest.py 와 같은 식
            now=bar.ts + timedelta(seconds=bar.tf.seconds()),
            history=history,
            positions=dict(self._portfolio.positions),
            equity_usd=self._portfolio.equity(marks),
            cash_usd=self._portfolio.cash_usd,
            indicators=self._indicators,
            params=self._strategy.params,
            candles=self._candles,
            talib_functions=self._talib_functions,
            patterns=self._patterns,
            fundamentals=self._fundamentals,
        )


async def run_replay_session(
    engine: LiveEngine,
    source: object,
    symbols: list[str],
    tf: object,
    pump: Callable[[], Awaitable[int]],
    *,
    flush_at: object,
) -> BacktestResult:
    """리플레이 한 판: source 시작 → pump(피드 재생) → flush → 결과.

    `source` 와 `tf` 를 느슨하게 받는 이유: `BarSource` 포트에는 리플레이 전용
    `flush()` 가 없고, 이 함수는 검증 하네스이지 실전 경로가 아니다.
    """
    source.on_bar(engine.bar_handler)  # type: ignore[attr-defined]
    await source.start(symbols, tf)  # type: ignore[attr-defined]
    try:
        await pump()
        flush = getattr(source, "flush", None)
        if flush is not None:
            await flush(flush_at)
    finally:
        await source.close()  # type: ignore[attr-defined]
    await asyncio.sleep(0)  # 남은 콜백 소진
    return engine.result()
