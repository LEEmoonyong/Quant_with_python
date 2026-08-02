"""[막아둠] 백테스트↔라이브 대칭성 테스트.

대상 코드를 주석 처리했으므로 이 테스트들도 함께 막는다 (파일 아래 원본 보존).
지운 것이 아니라 막아둔 것이라, 백테스트를 되살리면 이 테스트도 같이 살아난다.

**여기서 검증하던 것 중 지금도 지켜야 하는 것**은 리플레이 하네스로 옮겼다:
`tests/integration/test_live_execution.py` 와 `tests/fakes/replay_broker.py`.
그쪽은 시뮬레이터가 아니라 **실제로 주문을 내는 엔진**을 검사한다.
"""
# 주석 접두사 때문에 몇 줄이 길이 제한을 넘는다. 살아 있는 코드가 없는
# 파일이므로 파일 단위로 면제한다 — 되살릴 때 이 두 줄을 지우면 된다.
# ruff: noqa: E501

# ====================================================================
# 아래는 원본이다. 주석만 걷어내면 그대로 복구된다.
# ====================================================================
# """대칭성 검증 — Phase 3 의 존재 이유 (ARCHITECTURE §8).
#
# 같은 과거 데이터를
#
# - `BacktestEngine` 에는 봉으로 직접 주입하고
# - `LiveEngine` 에는 ReplayFeed → BarAggregator(TickAggregatedBarSource) 로 흘려서
#
# **거래 내역이 완전히 일치**하는지 `BacktestResult.digest()` 로 검증한다.
# 이게 통과하지 않으면 그동안의 모든 백테스트 결과를 믿을 수 없다.
#
# 두 경로에서 Strategy / SignalPlanner / RiskManager / SimBroker 설정은 같은
# 클래스·같은 값이다. 다른 것은 봉의 공급 경로뿐이다.
# """
#
# from datetime import UTC, datetime, timedelta
# from decimal import Decimal
#
# import pytest
#
# from qus.adapters.broker.sim_broker import SimBroker, SimCosts
# from qus.adapters.data.replay_feed import ReplayFeed
# from qus.adapters.data.tick_bar_source import TickAggregatedBarSource
# from qus.adapters.indicators.numpy_set import NumpyIndicators
# from qus.core.models import Bar, Timeframe
# from qus.core.risk import RiskLimits, RiskManager
# from qus.core.strategy.sma_cross import SmaCross
# from qus.engine.backtest import BacktestEngine
# from qus.engine.live import LiveEngine, run_replay_session
#
# D = Decimal
# START = datetime(2026, 7, 20, 13, 30, tzinfo=UTC)  # 봉 경계 정각
# TF = Timeframe.M5
# CASH = D("100000")
# WEIGHT = D("20")
#
#
# def make_bars(
#     count: int = 80,
#     *,
#     step_size: str = "2",
#     symbol: str = "AAPL",
#     phase: int = 0,
# ) -> list[Bar]:
#     """교차가 여러 번 나는 결정적 톱니 시계열.
#
#     난수를 쓰지 않는다 — 대칭성 테스트가 '가끔 통과' 하면 없는 것보다 나쁘다.
#     가격이 20봉 주기로 오르내려 SMA(4/8) 교차가 여러 번 발생한다.
#
#     `phase` 를 주면 톱니의 위상이 밀린다. 멀티심볼 테스트에서 두 종목이 **서로 다른
#     시점에** 교차하게 만들어, 종목별 라우팅이 실제로 갈라지는지 보기 위한 것이다.
#     """
#     bars = []
#     price = D("100")
#     for i in range(count):
#         step = D(step_size) if ((i + phase) // 10) % 2 == 0 else -D(step_size)
#         open_ = price
#         close = price + step
#         high = max(open_, close) + D("0.5")
#         low = min(open_, close) - D("0.5")
#         bars.append(
#             Bar(
#                 symbol=symbol,
#                 ts=START + timedelta(minutes=5 * i),
#                 tf=TF,
#                 open=open_,
#                 high=high,
#                 low=low,
#                 close=close,
#                 volume=D("1000000") + D(i),  # 봉마다 달라 재구성 검증도 된다
#             )
#         )
#         price = close
#     return bars
#
#
# def make_multi_bars(count: int = 80) -> list[Bar]:
#     """두 종목 봉을 **시각 순으로 인터리브**한다 (Phase 4-1 ④-b).
#
#     실제 피드가 주는 모양이다: 같은 시각에 여러 종목 봉이 오고, 엔진은 심볼별로
#     갈라 담아야 한다. 정렬을 `(ts, symbol)` 로 고정해 재생이 결정적이게 한다.
#     """
#     bars = make_bars(count, symbol="AAPL") + make_bars(count, symbol="MSFT", phase=5)
#     return sorted(bars, key=lambda b: (b.ts, b.symbol))
#
#
# def costs() -> SimCosts:
#     return SimCosts(
#         commission_bps=D("25"),
#         min_commission_usd=D("0"),
#         sec_fee_bps=D("0.206"),
#         taf_per_share_usd=D("0.000166"),
#         slippage_bps_daily=D("5"),
#         slippage_bps_intraday=D("10"),
#     )
#
#
# def strategy() -> SmaCross:
#     return SmaCross(params={"fast": 4, "slow": 8}, timeframe=TF)
#
#
# def risk_limits() -> RiskLimits:
#     return RiskLimits(
#         max_position_pct=D("50"),
#         max_gross_exposure_pct=D("100"),
#         daily_loss_limit_pct=D("50"),
#         max_orders_per_min=1000,
#         reentry_cooldown_bars=0,
#         require_stop_loss=True,
#         max_order_notional_usd=D("50000"),
#     )
#
#
# def fixed_clock() -> datetime:
#     """리스크의 벽시계 의존을 제거한다. 두 경로가 같은 '지금'을 보게."""
#     return START
#
#
# def _backtest_engine(with_risk: bool) -> BacktestEngine:
#     risk = RiskManager(risk_limits(), clock=fixed_clock) if with_risk else None
#     return BacktestEngine(
#         strategy(),
#         SimBroker(costs=costs()),
#         NumpyIndicators(),
#         initial_cash=CASH,
#         target_weight_pct=WEIGHT,
#         risk=risk,
#     )
#
#
# async def run_backtest(bars: list[Bar], *, with_risk: bool) -> "BacktestResult":  # noqa: F821
#     # async 테스트 안이라 run()(동기, 자체 루프 생성)이 아니라 run_async 를 쓴다.
#     return await _backtest_engine(with_risk).run_async(bars)
#
#
# async def run_live_replay(bars: list[Bar], *, with_risk: bool) -> "BacktestResult":  # noqa: F821
#     risk = RiskManager(risk_limits(), clock=fixed_clock) if with_risk else None
#     engine = LiveEngine(
#         strategy(),
#         SimBroker(costs=costs()),
#         NumpyIndicators(),
#         initial_cash=CASH,
#         target_weight_pct=WEIGHT,
#         risk=risk,
#     )
#     feed = ReplayFeed(bars=bars)
#     source = TickAggregatedBarSource(
#         feed,
#         # 리플레이 틱은 봉 경계 정각부터 시작하므로 부분 봉이 없다. 켜 두면
#         # 첫 봉이 버려져 백테스트와 봉 수가 달라진다 (모듈 docstring).
#         drop_first_partial=False,
#         timer_interval_sec=0,  # 벽시계 타이머 대신 flush 로 마감
#     )
#     symbols = sorted({b.symbol for b in bars})
#     last_close = max(b.ts for b in bars) + timedelta(seconds=TF.seconds())
#     return await run_replay_session(engine, source, symbols, TF, feed.run, flush_at=last_close)
#
#
# # ----------------------------------------------------------------------
# # 회귀 가드 — 멀티심볼 리팩터 전에 고정한 값 (Phase 4-1 ④-b)
# # ----------------------------------------------------------------------
# #: 멀티심볼 리팩터(④-b) **직전**에 실측한 단일심볼 digest.
# #: 대칭성 테스트는 두 엔진을 서로 비교하므로 **둘이 나란히 변하면 못 잡는다.**
# #: 이 상수는 바깥에 박힌 말뚝이라 그 경우를 잡는다.
# #: 값이 바뀌면 거래가 실제로 달라진 것이다 — 상수를 고치기 전에 이유를 밝힐 것.
# _SINGLE_SYMBOL_BASELINE_DIGEST = "14ed558287801a5c"
# _SINGLE_SYMBOL_BASELINE_FILLS = 6
# _SINGLE_SYMBOL_BASELINE_EQUITY = D("101800.96")
#
#
# @pytest.mark.parametrize("with_risk", [False, True])
# async def test_단일심볼_결과가_리팩터_전과_같다(with_risk):
#     """★ 멀티심볼 리팩터가 기존 단일심볼 거래를 바꾸지 않았는지 (Phase 4-1 ④-b).
#
#     심볼별 히스토리 라우팅과 marks 변경은 단일심볼에서 **완전히 같은 결과**여야
#     한다. 하나라도 달라지면 지금까지의 백테스트가 전부 무효가 된다.
#     """
#     result = await run_backtest(make_bars(), with_risk=with_risk)
#     assert result.digest() == _SINGLE_SYMBOL_BASELINE_DIGEST
#     assert result.fill_count == _SINGLE_SYMBOL_BASELINE_FILLS
#     assert result.final_equity == _SINGLE_SYMBOL_BASELINE_EQUITY
#
#
# # ----------------------------------------------------------------------
# # 본 검증
# # ----------------------------------------------------------------------
# async def test_대칭성_거래내역이_완전히_일치한다():
#     """Phase 3 DoD. 이 테스트를 느슨하게 만드는 것은 금지다 (KICKOFF §4)."""
#     bars = make_bars()
#     bt = await run_backtest(bars, with_risk=False)
#     lv = await run_live_replay(bars, with_risk=False)
#
#     # 체결이 없으면 이 테스트는 아무것도 증명하지 않는다
#     assert bt.fill_count > 0, "체결 0건 — 시계열이 교차를 만들지 못했다"
#
#     assert bt.digest() == lv.digest(), (
#         f"거래 내역 불일치\n"
#         f"  backtest: fills={bt.fill_count} digest={bt.digest()}\n"
#         f"  live    : fills={lv.fill_count} digest={lv.digest()}"
#     )
#     assert bt.final_equity == lv.final_equity
#     assert bt.realized_pnl == lv.realized_pnl
#     assert len(bt.equity_curve) == len(lv.equity_curve)
#     assert [(p.ts, p.equity, p.cash) for p in bt.equity_curve] == [
#         (p.ts, p.equity, p.cash) for p in lv.equity_curve
#     ]
#     assert [(r.ts, r.rule) for r in bt.rejections] == [(r.ts, r.rule) for r in lv.rejections]
#
#
# @pytest.mark.parametrize("with_risk", [False, True])
# async def test_대칭성_2종목(with_risk):
#     """★ 멀티심볼에서도 두 엔진이 일치하는가 (Phase 4-1 ④-b).
#
#     단일심볼 대칭성만 지키면 "다종목에서 두 엔진이 갈리는" 경우를 못 잡는다.
#     종목별 히스토리 라우팅·marks 누적·심볼별 on_start 가 양쪽에서 같은 순서로
#     일어나야 이 테스트가 통과한다.
#     """
#     bars = make_multi_bars()
#     bt = await run_backtest(bars, with_risk=with_risk)
#     lv = await run_live_replay(bars, with_risk=with_risk)
#
#     assert bt.symbols == ("AAPL", "MSFT")
#     assert lv.symbols == ("AAPL", "MSFT")
#     # 두 종목 모두에서 체결이 나야 이 테스트가 의미를 갖는다
#     traded = {f.symbol for f in bt.fills}
#     assert traded == {"AAPL", "MSFT"}, f"두 종목 모두 거래돼야 한다: {traded}"
#
#     assert bt.digest() == lv.digest(), (
#         f"멀티심볼 거래 내역 불일치\n"
#         f"  backtest: fills={bt.fill_count} digest={bt.digest()}\n"
#         f"  live    : fills={lv.fill_count} digest={lv.digest()}"
#     )
#     assert bt.final_equity == lv.final_equity
#     assert bt.realized_pnl == lv.realized_pnl
#     assert [(r.ts, r.symbol, r.rule) for r in bt.rejections] == [
#         (r.ts, r.symbol, r.rule) for r in lv.rejections
#     ]
#
#
# async def test_멀티심볼은_종목별로_포지션이_분리된다():
#     """한 종목의 신호가 다른 종목 포지션을 건드리지 않는다."""
#     result = await run_backtest(make_multi_bars(), with_risk=False)
#     by_symbol: dict[str, int] = {}
#     for f in result.fills:
#         by_symbol[f.symbol] = by_symbol.get(f.symbol, 0) + 1
#     assert set(by_symbol) == {"AAPL", "MSFT"}
#     assert all(n > 0 for n in by_symbol.values())
#
#
# async def test_대칭성_리스크_포함():
#     """RiskManager 가 껴도 대칭이 유지된다 — 같은 클래스, 같은 호출 위치."""
#     bars = make_bars()
#     bt = await run_backtest(bars, with_risk=True)
#     lv = await run_live_replay(bars, with_risk=True)
#
#     assert bt.digest() == lv.digest()
#     assert bt.final_equity == lv.final_equity
#     assert [(r.ts, r.rule) for r in bt.rejections] == [(r.ts, r.rule) for r in lv.rejections]
#
#
# async def test_대칭성_같은_경로를_두_번_돌려도_같다():
#     """재현성: 리플레이 경로 자체도 결정적이어야 한다."""
#     bars = make_bars()
#     a = await run_live_replay(bars, with_risk=False)
#     b = await run_live_replay(bars, with_risk=False)
#     assert a.digest() == b.digest()
#     assert a.final_equity == b.final_equity
#
#
# async def test_집계로_되만든_봉이_원본과_같다():
#     """대칭의 전제: ReplayFeed → BarAggregator 왕복이 봉을 보존한다.
#
#     이게 깨지면 digest 불일치의 원인을 찾을 때 엔진부터 뒤지게 된다.
#     전제를 따로 검증해 두면 실패 지점이 좁혀진다.
#     """
#     bars = make_bars(12)
#     rebuilt: list[Bar] = []
#
#     async def collect(bar: Bar) -> None:
#         rebuilt.append(bar)
#
#     feed = ReplayFeed(bars=bars)
#     source = TickAggregatedBarSource(feed, drop_first_partial=False, timer_interval_sec=0)
#     source.on_bar(collect)
#     await source.start(["AAPL"], TF)
#     await feed.run()
#     await source.flush(bars[-1].ts + timedelta(seconds=TF.seconds()))
#     await source.close()
#
#     assert len(rebuilt) == len(bars)
#     for original, got in zip(bars, rebuilt, strict=True):
#         assert got.ts == original.ts
#         assert got.open == original.open
#         assert got.high == original.high
#         assert got.low == original.low
#         assert got.close == original.close
#         assert got.volume == original.volume, "거래량 분배가 원본과 어긋난다"
#         assert got.is_final
#
#
# def test_대칭성_테스트가_실제로_잡는지_확인():
#     """검사기의 검사: 다른 입력이면 digest 가 달라야 한다.
#
#     digest 가 항상 같게 나오는 버그라면 위 테스트 전부가 무의미해진다.
#     """
#     # 진폭이 다른 시계열은 체결 가격(다음 봉 시가)이 확실히 달라진다.
#     # 처음에 봉 1개만 +5 로 교란했더니 교차 시점도 체결가도 안 바뀌어
#     # digest 가 정당하게 같았다 — 교란은 거래를 실제로 바꿔야 의미가 있다.
#     a = _backtest_engine(False).run(make_bars())
#     b = _backtest_engine(False).run(make_bars(step_size="3"))
#     assert a.fill_count > 0 and b.fill_count > 0
#     assert a.digest() != b.digest()
#
#
# # ----------------------------------------------------------------------
# # 재시작 복구 (Phase 3 DoD: 강제 종료 후 포지션 복구)
# # ----------------------------------------------------------------------
# async def test_강제_종료_후_재시작하면_포지션이_복구된다(tmp_path):
#     from qus.adapters.store.sqlite_state import SqliteStateStore
#
#     bars = make_bars()
#     half = bars[: len(bars) // 2]
#
#     # 1차 실행: 절반까지 돌리다 "죽는다" (close 없이 버린다)
#     store = SqliteStateStore(tmp_path / "state.sqlite")
#     engine1 = LiveEngine(
#         strategy(),
#         SimBroker(costs=costs()),
#         NumpyIndicators(),
#         initial_cash=CASH,
#         target_weight_pct=WEIGHT,
#         state_store=store,
#     )
#     feed1 = ReplayFeed(bars=half)
#     source1 = TickAggregatedBarSource(feed1, drop_first_partial=False, timer_interval_sec=0)
#     mid_close = half[-1].ts + timedelta(seconds=TF.seconds())
#     r1 = await run_replay_session(engine1, source1, ["AAPL"], TF, feed1.run, flush_at=mid_close)
#     assert r1.fill_count > 0, "복구할 포지션이 없으면 이 테스트는 무의미하다"
#     expected_cash = r1.equity_curve[-1].cash
#     store.close()  # 프로세스 강제 종료 시뮬레이션
#
#     # 2차 실행: 새 프로세스가 같은 DB 로 복구한다
#     store2 = SqliteStateStore(tmp_path / "state.sqlite")
#     engine2 = LiveEngine(
#         strategy(),
#         SimBroker(costs=costs()),
#         NumpyIndicators(),
#         initial_cash=CASH,
#         target_weight_pct=WEIGHT,
#         state_store=store2,
#     )
#     assert engine2.restore_snapshot() is True
#     assert engine2._portfolio.cash_usd == expected_cash
#     assert engine2._portfolio.realized_pnl == r1.realized_pnl
#     # 1차가 들고 죽은 포지션이 그대로 살아난다 (Decimal 정밀도 포함)
#     p1 = {s: (p.qty, p.avg_price) for s, p in engine1._portfolio.positions.items()}
#     p2 = {s: (p.qty, p.avg_price) for s, p in engine2._portfolio.positions.items()}
#     assert p1 == p2
#     store2.close()
#
#
# async def test_스냅샷이_없으면_복구는_False_다(tmp_path):
#     from qus.adapters.store.sqlite_state import SqliteStateStore
#
#     store = SqliteStateStore(tmp_path / "state.sqlite")
#     engine = LiveEngine(
#         strategy(),
#         SimBroker(costs=costs()),
#         NumpyIndicators(),
#         initial_cash=CASH,
#         target_weight_pct=WEIGHT,
#         state_store=store,
#     )
#     assert engine.restore_snapshot() is False
#     store.close()
