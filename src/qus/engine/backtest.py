"""백테스트 엔진 — 봉 루프.

**이 파일이 백테스트 결과의 신뢰도를 결정한다.** 여기서 한 봉이라도 순서가
어긋나면 그 위에 쌓은 모든 수익률이 거짓이 된다.

## 한 봉에서 일어나는 일의 순서

```
봉 t 도착
  1. broker.on_bar(t)      이전 봉에서 낸 주문이 봉 t 시가에 체결된다
  2. portfolio.apply(fill) 체결을 반영
  3. strategy.on_fill(...)  전략에 체결 통보
  4. ctx = 봉 t 까지의 뷰   (미래 봉은 담기지 않는다)
  5. strategy.on_bar(t)    신호 발생
  6. sizing → submit       주문은 봉 t+1 에 체결된다
  7. equity 기록
```

**1번이 5번보다 먼저인 것이 핵심이다.** 신호를 낸 봉에서 그 신호가 체결되면
그건 미래를 보고 거래한 것이다. SimBroker 가 봉 일련번호로 한 번 더 막지만
(ARCHITECTURE §9), 엔진 쪽 순서도 같이 맞춰 둔다. 방어는 두 겹이어야 한다.

## look-ahead 차단이 세 겹인 이유

1. `StrategyContext.history` 에 미래 봉이 애초에 담기지 않는다
2. SimBroker 가 `arrival_seq` 로 같은 봉 체결을 거부한다
3. 위 실행 순서

하나가 뚫려도 나머지가 잡는다. 백테스트에서 look-ahead 는 **조용히** 수익을
부풀리기 때문에, 시끄럽게 실패하는 장치를 여러 겹 두는 편이 싸다.

## 재현성

난수·`set` 순회·dict 순서에 의존하지 않는다. 같은 봉 리스트로 두 번 돌리면
`BacktestResult.digest()` 가 같아야 한다 (Phase 2 DoD).
"""

import asyncio
from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal

import structlog

from qus.adapters.broker.sim_broker import SimBroker
from qus.core.clock import ensure_utc
from qus.core.errors import EngineError
from qus.core.models import Bar, Fill, Order, OrderType, Side, Signal, Timeframe
from qus.core.portfolio import Portfolio
from qus.core.ports import IndicatorSet
from qus.core.sizing import size_by_weight
from qus.core.strategy.base import Strategy
from qus.core.strategy.context import StrategyContext
from qus.engine.results import BacktestResult, EquityPoint, Rejection

log = structlog.get_logger(__name__)

# 신호 하나가 노리는 기본 비중(%). 리스크 한도(max_position_pct)와는 다른 값이며,
# 한도 검사는 Phase 3 의 RiskManager 가 맡는다 (D-006: 축소가 아니라 거부).
DEFAULT_TARGET_WEIGHT_PCT = Decimal("20")


class BacktestEngine:
    """봉을 순서대로 흘려 전략을 돌리고 `BacktestResult` 를 만든다.

    브로커는 `SimBroker` 를 직접 받는다. `BrokerPort` 로 받지 않는 이유는
    엔진이 봉을 밀어 넣어야 하는데(`on_bar`) 그건 시뮬레이터 전용 메서드이기
    때문이다. 라이브 경로는 `LiveEngine`(Phase 3)이 따로 맡는다.
    """

    def __init__(
        self,
        strategy: Strategy,
        broker: SimBroker,
        indicators: IndicatorSet,
        *,
        initial_cash: Decimal,
        target_weight_pct: Decimal = DEFAULT_TARGET_WEIGHT_PCT,
    ) -> None:
        if not isinstance(initial_cash, Decimal):
            raise EngineError(f"initial_cash 는 Decimal 이어야 한다: {initial_cash!r}")
        if initial_cash <= 0:
            raise EngineError(f"initial_cash 는 0보다 커야 한다: {initial_cash}")

        self._strategy = strategy
        self._broker = broker
        self._indicators = indicators
        self._initial_cash = initial_cash
        self._target_weight_pct = target_weight_pct

    def run(self, bars: Sequence[Bar]) -> BacktestResult:
        """동기 진입점. 내부 브로커가 async 라 이벤트 루프를 하나 띄운다."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.run_async(bars))
        raise EngineError(
            "이미 실행 중인 이벤트 루프 안에서는 run() 을 쓸 수 없다. run_async() 를 쓸 것"
        )

    async def run_async(self, bars: Sequence[Bar]) -> BacktestResult:
        """봉 루프 본체."""
        if not bars:
            raise EngineError("빈 봉 리스트로는 백테스트를 돌릴 수 없다")

        self._validate(bars)

        portfolio = Portfolio(cash_usd=self._initial_cash)
        fills_all: list[Fill] = []
        orders_all: list[Order] = []
        curve: list[EquityPoint] = []
        rejections: list[Rejection] = []
        seq = 0

        symbol = bars[0].symbol
        tf = bars[0].tf
        warmup = self._strategy.warmup_bars

        for index, bar in enumerate(bars):
            history = bars[: index + 1]  # 현재 봉까지만. 미래 봉은 담기지 않는다

            # 1. 이전 봉에서 낸 주문이 이 봉 시가에 체결된다
            fills = await self._broker.on_bar(bar)

            # 2~3. 체결 반영 후 전략에 통보
            marks = {bar.symbol: bar.close}
            for fill in fills:
                portfolio.apply(fill)
                fills_all.append(fill)
                self._strategy.on_fill(fill, self._context(bar, history, portfolio, marks))

            # 4. 워밍업 구간에서는 신호를 받지 않는다
            if index + 1 == warmup:
                self._strategy.on_start(
                    list(history), self._context(bar, history, portfolio, marks)
                )

            if index + 1 >= warmup:
                ctx = self._context(bar, history, portfolio, marks)
                # 5. 마감된 봉에서만 신호를 낸다 (Strategy ABC 가 is_final 을 강제한다)
                signals = self._strategy.on_bar(bar, ctx)
                # 6. 사이징 → 주문. 체결은 다음 봉이다
                for signal in signals:
                    order = self._to_order(signal, bar, ctx, seq, rejections)
                    if order is None:
                        continue
                    seq += 1
                    orders_all.append(await self._broker.submit(order))

            # 7. 자산 기록
            curve.append(
                EquityPoint(
                    ts=bar.ts,
                    equity=portfolio.equity(marks),
                    cash=portfolio.cash_usd,
                )
            )

        final_marks = {bars[-1].symbol: bars[-1].close}
        result = BacktestResult(
            strategy=type(self._strategy).__name__,
            symbol=symbol,
            tf=tf,
            start=bars[0].ts,
            end=bars[-1].ts,
            initial_cash=self._initial_cash,
            final_equity=portfolio.equity(final_marks),
            fills=tuple(fills_all),
            orders=tuple(orders_all),
            equity_curve=tuple(curve),
            rejections=tuple(rejections),
            realized_pnl=portfolio.realized_pnl,
        )
        log.info(
            "backtest done",
            strategy=result.strategy,
            symbol=symbol,
            tf=tf.value,
            bars=len(bars),
            fills=result.fill_count,
            rejections=len(rejections),
            digest=result.digest(),
        )
        return result

    # ------------------------------------------------------------------
    # 내부
    # ------------------------------------------------------------------
    def _validate(self, bars: Sequence[Bar]) -> None:
        """봉 리스트가 백테스트에 쓸 수 있는 상태인지.

        여기서 막지 않으면 잘못된 입력이 그럴듯한 수익률로 나온다.
        """
        first = bars[0]
        prev_ts = None
        for bar in bars:
            if bar.symbol != first.symbol:
                raise EngineError(
                    f"봉 리스트에 심볼이 섞였다: {first.symbol} vs {bar.symbol} "
                    "(멀티심볼 백테스트는 아직 지원하지 않는다)"
                )
            if bar.tf is not first.tf:
                raise EngineError(f"봉 리스트에 타임프레임이 섞였다: {first.tf} vs {bar.tf}")
            if not bar.is_final:
                raise EngineError(
                    f"미확정 봉이 들어왔다: {bar.ts.isoformat()} "
                    "(진행 중인 봉으로 지표를 계산하면 리페인팅이다)"
                )
            ts = ensure_utc(bar.ts)
            if prev_ts is not None and ts <= prev_ts:
                raise EngineError(
                    f"봉이 시간순이 아니다: {prev_ts.isoformat()} 다음에 {ts.isoformat()}"
                )
            prev_ts = ts

    def _context(
        self,
        bar: Bar,
        history: Sequence[Bar],
        portfolio: Portfolio,
        marks: dict[str, Decimal],
    ) -> StrategyContext:
        return StrategyContext(
            # now 는 봉 '마감' 시각이다. 봉 시작 시각을 주면 전략이 자기 봉을
            # 아직 안 끝난 것으로 보게 된다.
            now=bar.ts + _bar_span(bar.tf),
            history=history,
            positions=dict(portfolio.positions),
            equity_usd=portfolio.equity(marks),
            cash_usd=portfolio.cash_usd,
            indicators=self._indicators,
            params=self._strategy.params,
        )

    def _to_order(
        self,
        signal: Signal,
        bar: Bar,
        ctx: StrategyContext,
        seq: int,
        rejections: list[Rejection],
    ) -> Order | None:
        """신호를 주문으로. 수량이 0이면 주문하지 않는다.

        리스크 검사는 아직 없다(Phase 3 의 RiskManager). 지금은 사이징 결과가
        0인 경우만 거부로 기록한다. 거부를 조용히 버리지 않는 통로를 미리
        열어 두는 것이다 (D-006).
        """
        position = ctx.position_of(signal.symbol)

        if signal.side is Side.SELL:
            if position is None or position.qty <= 0:
                rejections.append(
                    Rejection(
                        ts=bar.ts,
                        symbol=signal.symbol,
                        rule="no_position",
                        detail="보유가 없어 매도 신호를 주문으로 만들지 않는다",
                    )
                )
                return None
            qty = position.qty
        else:
            qty = size_by_weight(
                self._target_weight_pct,
                ctx.equity_usd,
                bar.close,
            )
            if qty <= 0:
                rejections.append(
                    Rejection(
                        ts=bar.ts,
                        symbol=signal.symbol,
                        rule="qty_zero",
                        detail=(
                            f"자산 {ctx.equity_usd} 로 비중 {self._target_weight_pct}% 를 "
                            f"가격 {bar.close} 에서 채우면 1주 미만이다"
                        ),
                    )
                )
                return None

        return Order(
            # 결정적인 id. 난수를 쓰면 같은 입력의 두 실행이 달라진다.
            client_order_id=f"bt-{signal.symbol}-{bar.ts.isoformat()}-{seq}",
            symbol=signal.symbol,
            side=signal.side,
            qty=qty,
            type=OrderType.MARKETABLE_LIMIT,
            created_at=bar.ts,
            limit_price=bar.close,
        )


def _bar_span(tf: Timeframe) -> timedelta:
    """봉 길이. 컨텍스트의 `now` 를 봉 마감 시각으로 만드는 데 쓴다."""
    return timedelta(seconds=tf.seconds())
