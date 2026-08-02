"""[막아둠] 백테스트 엔진.

## 왜 막았나

전략 탐색·검증은 **자바 프로그램**이 한다. 파이썬은 자바에서 고른 전략을
그대로 집행하는 쪽만 맡는다. 백테스트가 양쪽에 있으면 체결 모델이 갈리고,
그러면 "자바에서 본 것"과 "파이썬이 실행하는 것"이 달라진다 — 이 워크플로가
막으려던 바로 그 상황이다.

검증 결과는 자바에서 가져온다 (`/api/presets/import-backtest`). 그룹 게이트 4
("검증된 프리셋만 자동매매에 넣을 수 있다")는 **그대로 살아 있고**, 이제 그
검증 기록을 자바가 채운다.

## 지우지 않은 이유

되돌릴 수 있어야 한다. 아래 원본을 그대로 두고 주석만 걷어내면 복구된다.

"""
# 주석 접두사 때문에 몇 줄이 길이 제한을 넘는다. 살아 있는 코드가 없는
# 파일이므로 파일 단위로 면제한다 — 되살릴 때 이 두 줄을 지우면 된다.
# ruff: noqa: E501

# ====================================================================
# 아래는 원본이다. 주석만 걷어내면 그대로 복구된다.
# ====================================================================
# """백테스트 엔진 — 봉 루프.
#
# **이 파일이 백테스트 결과의 신뢰도를 결정한다.** 여기서 한 봉이라도 순서가
# 어긋나면 그 위에 쌓은 모든 수익률이 거짓이 된다.
#
# ## 한 봉에서 일어나는 일의 순서
#
# ```
# 봉 t 도착
#   1. broker.on_bar(t)      이전 봉에서 낸 주문이 봉 t 시가에 체결된다
#   2. portfolio.apply(fill) 체결을 반영
#   3. strategy.on_fill(...)  전략에 체결 통보
#   4. ctx = 봉 t 까지의 뷰   (미래 봉은 담기지 않는다)
#   5. strategy.on_bar(t)    신호 발생
#   6. sizing → submit       주문은 봉 t+1 에 체결된다
#   7. equity 기록
# ```
#
# **1번이 5번보다 먼저인 것이 핵심이다.** 신호를 낸 봉에서 그 신호가 체결되면
# 그건 미래를 보고 거래한 것이다. SimBroker 가 봉 일련번호로 한 번 더 막지만
# (ARCHITECTURE §9), 엔진 쪽 순서도 같이 맞춰 둔다. 방어는 두 겹이어야 한다.
#
# ## look-ahead 차단이 세 겹인 이유
#
# 1. `StrategyContext.history` 에 미래 봉이 애초에 담기지 않는다
# 2. SimBroker 가 `arrival_seq` 로 같은 봉 체결을 거부한다
# 3. 위 실행 순서
#
# 하나가 뚫려도 나머지가 잡는다. 백테스트에서 look-ahead 는 **조용히** 수익을
# 부풀리기 때문에, 시끄럽게 실패하는 장치를 여러 겹 두는 편이 싸다.
#
# ## 재현성
#
# 난수·`set` 순회·dict 순서에 의존하지 않는다. 같은 봉 리스트로 두 번 돌리면
# `BacktestResult.digest()` 가 같아야 한다 (Phase 2 DoD).
# """
#
# import asyncio
# from collections.abc import Mapping, Sequence
# from datetime import datetime, timedelta
# from decimal import Decimal
#
# import structlog
#
# from qus.adapters.broker.sim_broker import SimBroker
# from qus.core.clock import ensure_utc
# from qus.core.errors import EngineError
# from qus.core.models import Bar, Fill, Order, OrderType, Timeframe
# from qus.core.planner import PlanRejected, RiskChecker, SignalPlanner, SymbolPlan
# from qus.core.portfolio import Portfolio
# from qus.core.ports import (
#     CandlestickSet,
#     ChartPatternSet,
#     IndicatorSet,
#     TalibFunctionSet,
# )
# from qus.core.strategy.base import Strategy
# from qus.core.strategy.context import StrategyContext
# from qus.engine.results import BacktestResult, EquityPoint, Rejection
#
# log = structlog.get_logger(__name__)
#
# # 신호 하나가 노리는 기본 비중(%). 리스크 한도(max_position_pct)와는 다른 값이며,
# # 한도 검사는 Phase 3 의 RiskManager 가 맡는다 (D-006: 축소가 아니라 거부).
# DEFAULT_TARGET_WEIGHT_PCT = Decimal("20")
#
#
# class BacktestEngine:
#     """봉을 순서대로 흘려 전략을 돌리고 `BacktestResult` 를 만든다.
#
#     브로커는 `SimBroker` 를 직접 받는다. `BrokerPort` 로 받지 않는 이유는
#     엔진이 봉을 밀어 넣어야 하는데(`on_bar`) 그건 시뮬레이터 전용 메서드이기
#     때문이다. 라이브 경로는 `LiveEngine`(Phase 3)이 따로 맡는다.
#     """
#
#     def __init__(
#         self,
#         strategy: Strategy,
#         broker: SimBroker,
#         indicators: IndicatorSet,
#         *,
#         initial_cash: Decimal,
#         target_weight_pct: Decimal = DEFAULT_TARGET_WEIGHT_PCT,
#         risk: RiskChecker | None = None,
#         candles: CandlestickSet | None = None,
#         talib_functions: TalibFunctionSet | None = None,
#         patterns: ChartPatternSet | None = None,
#         order_type: OrderType = OrderType.MARKETABLE_LIMIT,
#         plans: Mapping[str, SymbolPlan] | None = None,
#     ) -> None:
#         if not isinstance(initial_cash, Decimal):
#             raise EngineError(f"initial_cash 는 Decimal 이어야 한다: {initial_cash!r}")
#         if initial_cash <= 0:
#             raise EngineError(f"initial_cash 는 0보다 커야 한다: {initial_cash}")
#
#         self._strategy = strategy
#         self._broker = broker
#         self._indicators = indicators
#         self._initial_cash = initial_cash
#         # 신호->주문 변환은 LiveEngine 과 **같은 클래스**를 쓴다. 두 엔진에 따로
#         # 두면 대칭성 테스트가 같은 것의 두 구현을 비교하게 된다 (ARCHITECTURE §8).
#         # 심볼별 실행 설정(비율·주문유형·분할). 없는 심볼은 위의 기본값으로 돈다.
#         self._planner = SignalPlanner(
#             target_weight_pct=target_weight_pct,
#             risk=risk,
#             order_type=order_type,
#             plans=plans,
#         )
#         self._risk = risk
#         # 캔들패턴은 numpy 짝이 없는 선택 포트다. 없으면 None 이고, 필요한 전략이
#         # `ctx.require_candles()` 로 꺼낼 때 시끄럽게 실패한다 (D-015).
#         self._candles = candles
#         # TA-Lib 함수 집합도 같은 성격의 선택 포트다. `LiveEngine` 과 **같은 자리**에
#         # 두어야 두 엔진이 전략에 같은 것을 보여준다 (ARCHITECTURE §8).
#         self._talib_functions = talib_functions
#         self._patterns = patterns
#
#     def run(self, bars: Sequence[Bar]) -> BacktestResult:
#         """동기 진입점. 내부 브로커가 async 라 이벤트 루프를 하나 띄운다."""
#         try:
#             asyncio.get_running_loop()
#         except RuntimeError:
#             return asyncio.run(self.run_async(bars))
#         raise EngineError(
#             "이미 실행 중인 이벤트 루프 안에서는 run() 을 쓸 수 없다. run_async() 를 쓸 것"
#         )
#
#     async def run_async(self, bars: Sequence[Bar]) -> BacktestResult:
#         """봉 루프 본체."""
#         if not bars:
#             raise EngineError("빈 봉 리스트로는 백테스트를 돌릴 수 없다")
#
#         self._validate(bars)
#
#         portfolio = Portfolio(cash_usd=self._initial_cash)
#         fills_all: list[Fill] = []
#         orders_all: list[Order] = []
#         curve: list[EquityPoint] = []
#         rejections: list[Rejection] = []
#         seq = 0
#
#         tf = bars[0].tf
#         warmup = self._strategy.warmup_bars
#
#         # 심볼별 히스토리 (Phase 4-1 ④-b). 전략이 보는 `ctx.history` 는 **그 심볼의
#         # 봉만** 담는다 — 그래서 기존 단일심볼 전략이 수정 없이 그대로 동작한다.
#         histories: dict[str, list[Bar]] = {}
#         # 보유 종목 평가용 최근 종가. 봉이 올 때마다 갱신하며 **누적**한다.
#         # 심볼 하나만 담으면 다른 종목 봉이 올 때 그 종목 평가액이 사라져 equity 가 튄다.
#         # 단일심볼에서는 항상 {그 심볼: 종가} 라 종전과 완전히 같다.
#         marks: dict[str, Decimal] = {}
#         started: set[str] = set()
#
#         for bar in bars:
#             history = histories.setdefault(bar.symbol, [])
#             history.append(bar)  # 현재 봉까지만. 미래 봉은 담기지 않는다
#
#             # 1. 이전 봉에서 낸 주문이 이 봉 시가에 체결된다
#             fills = await self._broker.on_bar(bar)
#
#             # 2~3. 체결 반영 후 리스크·전략에 통보.
#             # 이 순서와 호출은 LiveEngine 과 문자 그대로 같아야 한다 (대칭성).
#             marks[bar.symbol] = bar.close
#             for fill in fills:
#                 before = portfolio.realized_pnl
#                 portfolio.apply(fill)
#                 fills_all.append(fill)
#                 if self._risk is not None:
#                     # 실현손익 증분은 Portfolio 가 계산한 값이다. 산식을 두 벌 두지 않는다.
#                     self._risk.on_fill(fill, realized_delta=portfolio.realized_pnl - before)
#                 # 분할 회차의 기준가를 갱신한다. 리스크와 **같은 자리**에서 부른다 —
#                 # 한쪽 엔진만 부르면 백테스트와 라이브의 분할 시점이 갈린다.
#                 self._planner.on_fill(fill)
#                 self._strategy.on_fill(fill, self._context(bar, history, portfolio, marks))
#
#             # 4. 워밍업 구간에서는 신호를 받지 않는다.
#             #    심볼마다 한 번씩 on_start 한다 — 종목별로 워밍업이 차는 시점이 다르다.
#             if bar.symbol not in started and len(history) >= warmup:
#                 self._strategy.on_start(
#                     list(history), self._context(bar, history, portfolio, marks)
#                 )
#                 started.add(bar.symbol)
#
#             if len(history) >= warmup:
#                 ctx = self._context(bar, history, portfolio, marks)
#                 # 5. 마감된 봉에서만 신호를 낸다 (Strategy ABC 가 is_final 을 강제한다)
#                 #    매매 기간이 끝난 티커는 여기서 청산 신호로 갈아끼워진다.
#                 #    LiveEngine 과 **같은 자리**여야 두 경로가 같은 날 청산한다.
#                 signals = self._planner.apply_window(
#                     bar,
#                     ctx,
#                     # 손절·익절·트레일링이 먼저다. 걸리면 전략 신호를 청산으로
#                     # 갈아끼운다 — **두 엔진이 같은 자리에서** 부른다(대칭성).
#                     self._planner.apply_protective(bar, ctx, self._strategy.on_bar(bar, ctx)),
#                 )
#                 # 6. 사이징 → 주문. 체결은 다음 봉이다
#                 for signal in signals:
#                     planned = self._planner.plan(signal, bar, ctx, seq)
#                     if isinstance(planned, PlanRejected):
#                         rejections.append(
#                             Rejection(
#                                 ts=bar.ts,
#                                 symbol=signal.symbol,
#                                 rule=planned.rule,
#                                 detail=planned.detail,
#                             )
#                         )
#                         continue
#                     seq += 1
#                     orders_all.append(await self._broker.submit(planned))
#
#             # 봉 하나가 마감됐다 — 쿨다운의 시간축 (LiveEngine 과 동일 위치)
#             if self._risk is not None:
#                 self._risk.on_bar()
#
#             # 7. 자산 기록
#             curve.append(
#                 EquityPoint(
#                     ts=bar.ts,
#                     equity=portfolio.equity(marks),
#                     cash=portfolio.cash_usd,
#                 )
#             )
#
#         # 마지막 marks 를 그대로 쓴다 — 종목마다 마지막 봉이 다르므로 누적된 값이 맞다.
#         result = BacktestResult(
#             strategy=type(self._strategy).__name__,
#             symbols=tuple(sorted(histories)),
#             tf=tf,
#             start=bars[0].ts,
#             end=bars[-1].ts,
#             initial_cash=self._initial_cash,
#             final_equity=portfolio.equity(marks),
#             fills=tuple(fills_all),
#             orders=tuple(orders_all),
#             equity_curve=tuple(curve),
#             rejections=tuple(rejections),
#             realized_pnl=portfolio.realized_pnl,
#         )
#         log.info(
#             "backtest done",
#             strategy=result.strategy,
#             symbol=result.symbol,
#             tf=tf.value,
#             bars=len(bars),
#             fills=result.fill_count,
#             rejections=len(rejections),
#             digest=result.digest(),
#         )
#         return result
#
#     # ------------------------------------------------------------------
#     # 내부
#     # ------------------------------------------------------------------
#     def _validate(self, bars: Sequence[Bar]) -> None:
#         """봉 리스트가 백테스트에 쓸 수 있는 상태인지.
#
#         여기서 막지 않으면 잘못된 입력이 그럴듯한 수익률로 나온다.
#         """
#         first = bars[0]
#         prev_ts = None
#         last_by_symbol: dict[str, datetime] = {}
#         for bar in bars:
#             if bar.tf is not first.tf:
#                 raise EngineError(f"봉 리스트에 타임프레임이 섞였다: {first.tf} vs {bar.tf}")
#             if not bar.is_final:
#                 raise EngineError(
#                     f"미확정 봉이 들어왔다: {bar.ts.isoformat()} "
#                     "(진행 중인 봉으로 지표를 계산하면 리페인팅이다)"
#                 )
#             ts = ensure_utc(bar.ts)
#
#             # 멀티심볼 (Phase 4-1 ④-b): 심볼이 섞이는 것은 허용하지만 순서 규칙이 둘이다.
#             #
#             # 1) 전체는 시간 **비감소**여야 한다. 같은 시각에 여러 종목 봉이 오는 것은
#             #    정상이므로 `<` 만 막는다(단일심볼일 때의 `<=` 보다 느슨하다).
#             #    거꾸로 가면 엔진이 과거 봉으로 신호를 내게 된다.
#             if prev_ts is not None and ts < prev_ts:
#                 raise EngineError(
#                     f"봉이 시간순이 아니다: {prev_ts.isoformat()} 다음에 {ts.isoformat()}"
#                 )
#             # 2) **같은 심볼 안**에서는 엄격히 증가해야 한다. 같은 심볼의 같은 시각 봉이
#             #    두 번 오면 중복이고, 지표가 그 봉을 두 번 세게 된다.
#             prev_symbol_ts = last_by_symbol.get(bar.symbol)
#             if prev_symbol_ts is not None and ts <= prev_symbol_ts:
#                 raise EngineError(
#                     f"{bar.symbol} 봉이 시간순이 아니다: "
#                     f"{prev_symbol_ts.isoformat()} 다음에 {ts.isoformat()}"
#                 )
#             last_by_symbol[bar.symbol] = ts
#             prev_ts = ts
#
#     def _context(
#         self,
#         bar: Bar,
#         history: Sequence[Bar],
#         portfolio: Portfolio,
#         marks: dict[str, Decimal],
#     ) -> StrategyContext:
#         return StrategyContext(
#             # now 는 봉 '마감' 시각이다. 봉 시작 시각을 주면 전략이 자기 봉을
#             # 아직 안 끝난 것으로 보게 된다.
#             now=bar.ts + _bar_span(bar.tf),
#             history=history,
#             positions=dict(portfolio.positions),
#             equity_usd=portfolio.equity(marks),
#             cash_usd=portfolio.cash_usd,
#             indicators=self._indicators,
#             params=self._strategy.params,
#             candles=self._candles,
#             talib_functions=self._talib_functions,
#             patterns=self._patterns,
#         )
#
#
# def _bar_span(tf: Timeframe) -> timedelta:
#     """봉 길이. 컨텍스트의 `now` 를 봉 마감 시각으로 만드는 데 쓴다."""
#     return timedelta(seconds=tf.seconds())
