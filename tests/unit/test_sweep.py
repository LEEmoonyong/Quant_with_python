"""[막아둠] 파라미터 스윕 테스트.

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
# """파라미터 스윕 테스트.
#
# D-012 의 핵심 주장 — "스윕은 우리 BacktestEngine 으로 돈다" — 을 지키는지 본다.
# 네트워크·실데이터·vectorbt 는 쓰지 않는다. 봉은 손으로 만든다.
#
# 가장 중요한 테스트는 `test_같은_조합을_두_번_넣으면_결과가_같다` 다.
# 조합 간에 브로커·포트폴리오 상태가 새면 스윕 표 전체가 조용히 틀린다.
# """
#
# from datetime import UTC, datetime, timedelta
# from decimal import Decimal
#
# import pytest
#
# from qus.adapters.broker.sim_broker import SimBroker, SimCosts
# from qus.core.errors import ConfigError, StrategyError
# from qus.core.models import Bar, Side, Signal, Timeframe
# from qus.core.strategy.base import ParamSpec, Strategy
# from qus.core.strategy.context import StrategyContext
# from qus.research.sweep import (
#     SweepResult,
#     SweepRow,
#     best,
#     embargo_for,
#     grid,
#     metric_value,
#     run_sweep,
#     run_walk_forward_sweep,
#     to_heatmap_html,
# )
#
# D = Decimal
# START = datetime(2026, 1, 5, tzinfo=UTC)
#
#
# # ----------------------------------------------------------------------
# # 가짜 봉 / 가짜 전략
# # ----------------------------------------------------------------------
# def bar(i: int, close: str) -> Bar:
#     price = D(close)
#     return Bar(
#         symbol="AAPL",
#         ts=START + timedelta(days=i),
#         tf=Timeframe.D1,
#         open=price,
#         high=price * D("1.01"),
#         low=price * D("0.99"),
#         close=price,
#         volume=D("1000000"),
#         is_final=True,
#     )
#
#
# def series(closes: list[str]) -> list[Bar]:
#     return [bar(i, c) for i, c in enumerate(closes)]
#
#
# def ramp(n: int, first: int = 100) -> list[Bar]:
#     """단조 상승 봉. 늦게 살수록 수익이 작다 — 파라미터마다 결과가 갈린다."""
#     return [bar(i, str(first + i)) for i in range(n)]
#
#
# class FakeIndicators:
#     """지표는 스윕 로직과 무관하다. 호출되면 길이만 맞춰 돌려준다."""
#
#     def sma(self, values, period):  # noqa: ANN001, ANN201
#         return [0.0] * len(values)
#
#
# class BuyAt(Strategy):
#     """`entry` 번째 봉에서 한 번 BUY. `boom=True` 면 생성 시점에 터진다.
#
#     파라미터마다 진입 시점이 달라지므로 조합별 수익률이 실제로 갈린다.
#     """
#
#     name = "buy_at"
#     param_specs = (
#         ParamSpec("entry", int, default=2),
#         ParamSpec("hold", int, default=1),
#         ParamSpec("boom", bool, default=False),
#     )
#
#     def __init__(self, params=None, timeframe=Timeframe.D1):  # noqa: ANN001, ANN204
#         super().__init__(params, timeframe)
#         if self.param_bool_safe("boom"):
#             raise StrategyError("boom=True 로 만들어졌다 (테스트용 실패)")
#         self.entry = self.param_int("entry")
#
#     def param_bool_safe(self, name: str) -> bool:
#         value = self.params[name]
#         return bool(value)
#
#     def compute_warmup(self) -> int:
#         return 1
#
#     def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
#         if len(ctx.history) == self.entry and ctx.position_of(bar.symbol) is None:
#             return [Signal(symbol=bar.symbol, side=Side.BUY, reason="test", stop_price=D("1"))]
#         return []
#
#
# def make_costs() -> SimCosts:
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
# def sweep(bars, params, **kwargs):  # noqa: ANN001, ANN003, ANN201
#     return run_sweep(
#         bars,
#         params,
#         strategy_factory=lambda p: BuyAt(p),
#         broker_factory=lambda: SimBroker(costs=make_costs()),
#         indicators_factory=lambda: FakeIndicators(),  # type: ignore[arg-type]
#         initial_cash=D("100000"),
#         **kwargs,
#     )
#
#
# # ----------------------------------------------------------------------
# # grid
# # ----------------------------------------------------------------------
# def test_격자가_모든_조합을_만든다():
#     combos = grid({"fast": [5, 10], "slow": [20, 30, 40]})
#     assert len(combos) == 6
#     assert {(c["fast"], c["slow"]) for c in combos} == {
#         (5, 20), (5, 30), (5, 40), (10, 20), (10, 30), (10, 40),
#     }  # fmt: skip
#
#
# def test_격자_순서가_결정적이다():
#     """키 순서를 바꿔 넣어도 같은 순서가 나와야 한다 (정렬된 키 기준)."""
#     a = grid({"slow": [20, 30], "fast": [5, 10]})
#     b = grid({"fast": [5, 10], "slow": [20, 30]})
#     assert a == b
#     # 정렬된 키 기준: fast 가 앞, 마지막 키(slow)가 가장 빨리 변한다.
#     assert [(c["fast"], c["slow"]) for c in a] == [(5, 20), (5, 30), (10, 20), (10, 30)]
#
#
# def test_격자_각_조합의_키_순서도_정렬되어_있다():
#     for combo in grid({"z": [1], "a": [2], "m": [3]}):
#         assert list(combo) == ["a", "m", "z"]
#
#
# def test_빈_격자는_조합_하나다():
#     assert grid({}) == [{}]
#
#
# def test_값이_비면_설정_오류다():
#     """조용히 0개를 돌려주면 스윕이 아무것도 안 하고 성공한 것처럼 끝난다."""
#     with pytest.raises(ConfigError):
#         grid({"fast": []})
#
#
# def test_문자열_파라미터는_글자로_쪼개지_않는다():
#     with pytest.raises(ConfigError):
#         grid({"mode": "abc"})
#
#
# # ----------------------------------------------------------------------
# # run_sweep — 상태 누수
# # ----------------------------------------------------------------------
# def test_같은_조합을_두_번_넣으면_결과가_같다():
#     """★ 조합마다 새 브로커·새 포트폴리오여야 한다.
#
#     상태가 새면 두 번째 실행은 첫 번째의 현금·보유를 물려받아 다른 값이 나온다.
#     """
#     result = sweep(ramp(12), {"entry": [3, 3]})
#     assert len(result.rows) == 2
#     first, second = result.rows
#     assert first.error is None and second.error is None
#     assert first.digest == second.digest
#     assert first.total_return_pct == second.total_return_pct
#     assert first.final_equity == second.final_equity
#
#
# def test_조합마다_다른_브로커_인스턴스를_받는다():
#     seen: list[SimBroker] = []
#
#     def factory() -> SimBroker:
#         broker = SimBroker(costs=make_costs())
#         seen.append(broker)
#         return broker
#
#     run_sweep(
#         ramp(12),
#         {"entry": [2, 3, 4]},
#         strategy_factory=lambda p: BuyAt(p),
#         broker_factory=factory,
#         indicators_factory=lambda: FakeIndicators(),  # type: ignore[arg-type]
#         initial_cash=D("100000"),
#     )
#     assert len(seen) == 3
#     assert len({id(b) for b in seen}) == 3
#
#
# def test_브로커_팩토리가_같은_인스턴스를_돌려주면_거부한다():
#     shared = SimBroker(costs=make_costs())
#     with pytest.raises(ConfigError, match="broker_factory"):
#         run_sweep(
#             ramp(12),
#             {"entry": [2, 3]},
#             strategy_factory=lambda p: BuyAt(p),
#             broker_factory=lambda: shared,
#             indicators_factory=lambda: FakeIndicators(),  # type: ignore[arg-type]
#             initial_cash=D("100000"),
#         )
#
#
# def test_전략_팩토리가_같은_인스턴스를_돌려주면_거부한다():
#     shared = BuyAt({"entry": 2})
#     with pytest.raises(ConfigError, match="strategy_factory"):
#         run_sweep(
#             ramp(12),
#             {"entry": [2, 3]},
#             strategy_factory=lambda p: shared,
#             broker_factory=lambda: SimBroker(costs=make_costs()),
#             indicators_factory=lambda: FakeIndicators(),  # type: ignore[arg-type]
#             initial_cash=D("100000"),
#         )
#
#
# # ----------------------------------------------------------------------
# # run_sweep — 실패 격리
# # ----------------------------------------------------------------------
# def test_한_조합이_터져도_나머지가_돈다():
#     result = sweep(ramp(12), {"entry": [2, 3], "boom": [False, True]})
#     assert len(result.rows) == 4
#     failed = result.failed
#     assert len(failed) == 2
#     assert all(row.params["boom"] is True for row in failed)
#     assert all(row.error for row in failed)
#     assert len(result.succeeded) == 2
#
#
# def test_실패한_조합에도_파라미터가_남는다():
#     result = sweep(ramp(12), {"entry": [2], "boom": [True]})
#     row = result.rows[0]
#     assert row.params == {"boom": True, "entry": 2}
#     assert row.error is not None
#     assert "StrategyError" in row.error
#
#
# def test_전부_실패해도_예외가_나지_않는다():
#     result = sweep(ramp(12), {"boom": [True]})
#     assert result.succeeded == ()
#     assert len(result.failed) == 1
#
#
# def test_빈_봉은_거부한다():
#     with pytest.raises(ConfigError):
#         sweep([], {"entry": [2]})
#
#
# # ----------------------------------------------------------------------
# # run_sweep — 결과 내용
# # ----------------------------------------------------------------------
# def test_조합마다_다른_수익률이_나온다():
#     result = sweep(ramp(15), {"entry": [2, 5, 9]})
#     returns = [row.total_return_pct for row in result.succeeded]
#     assert len(set(returns)) == 3, f"조합별 결과가 갈리지 않았다: {returns}"
#
#
# def test_행_순서는_격자_순서와_같다():
#     combos = grid({"entry": [4, 2, 3]})
#     result = sweep(ramp(12), {"entry": [4, 2, 3]})
#     assert [row.params for row in result.rows] == combos
#
#
# def test_핵심_지표가_담긴다():
#     row = sweep(ramp(15), {"entry": [3]}).rows[0]
#     assert isinstance(row.total_return_pct, Decimal)
#     assert isinstance(row.sharpe, float)
#     assert isinstance(row.max_drawdown, float)
#     assert isinstance(row.trade_count, int)
#     assert row.fill_count >= 1
#     assert row.bar_count == 15
#
#
# # ----------------------------------------------------------------------
# # best
# # ----------------------------------------------------------------------
# def test_best_가_최고값을_고른다():
#     result = sweep(ramp(15), {"entry": [2, 5, 9]})
#     top = best(result, "total_return_pct")
#     assert top is not None
#     assert top.total_return_pct == max(r.total_return_pct for r in result.succeeded)
#
#
# def test_best_는_동점에서_결정적이다():
#     """같은 조합을 세 번 넣으면 값이 전부 같다. 항상 첫 번째를 고른다."""
#     result = sweep(ramp(12), {"entry": [3, 3, 3]})
#     top = best(result, "sharpe")
#     assert top is not None
#     assert top is result.rows[0]
#     # 여러 번 불러도 같은 것을 고른다
#     assert all(best(result, "sharpe") is result.rows[0] for _ in range(3))
#
#
# def test_best_는_실패한_조합을_고르지_않는다():
#     result = sweep(ramp(12), {"entry": [3], "boom": [False, True]})
#     top = best(result, "total_return_pct")
#     assert top is not None
#     assert top.error is None
#
#
# def test_성공한_조합이_없으면_best_는_None():
#     result = sweep(ramp(12), {"boom": [True]})
#     assert best(result, "sharpe") is None
#
#
# def test_모르는_지표는_거부한다():
#     result = sweep(ramp(12), {"entry": [3]})
#     with pytest.raises(ConfigError):
#         best(result, "alpha_magic")
#
#
# def test_max_drawdown_은_큰_쪽이_좋다():
#     """MDD 는 음수다. best 는 0 에 가까운 쪽(=덜 떨어진 쪽)을 골라야 한다."""
#     rows = (
#         SweepRow(params={"entry": 1}, max_drawdown=-0.5),
#         SweepRow(params={"entry": 2}, max_drawdown=-0.1),
#     )
#     top = best(SweepResult(rows=rows), "max_drawdown")
#     assert top is not None
#     assert top.params["entry"] == 2
#
#
# def test_metric_value_는_float_다():
#     row = sweep(ramp(12), {"entry": [3]}).rows[0]
#     assert isinstance(metric_value(row, "total_return_pct"), float)
#
#
# # ----------------------------------------------------------------------
# # 히트맵
# # ----------------------------------------------------------------------
# def test_히트맵에_파라미터_값과_지표가_들어있다():
#     result = sweep(ramp(15), {"entry": [2, 5], "hold": [1, 2]})
#     html = to_heatmap_html(result, x_param="hold", y_param="entry", metric="total_return_pct")
#
#     assert "<table" in html
#     for value in ("entry", "hold", "2", "5", "1"):
#         assert value in html
#     # 지표 값이 셀에 찍혀 있어야 한다
#     top = best(result, "total_return_pct")
#     assert top is not None
#     assert f"{metric_value(top, 'total_return_pct'):.2f}" in html
#     assert "total_return_pct" in html
#
#
# def test_히트맵에_실패한_칸은_빈칸이다():
#     result = sweep(ramp(12), {"entry": [2, 5], "boom": [True]})
#     html = to_heatmap_html(result, x_param="boom", y_param="entry", metric="sharpe")
#     assert "&mdash;" in html
#
#
# def test_히트맵은_모르는_파라미터를_거부한다():
#     result = sweep(ramp(12), {"entry": [2]})
#     with pytest.raises(ConfigError):
#         to_heatmap_html(result, x_param="nope", y_param="entry", metric="sharpe")
#
#
# def test_히트맵은_HTML_을_이스케이프한다():
#     rows = (SweepRow(params={"x": "<script>", "y": 1}, sharpe=1.0),)
#     html = to_heatmap_html(SweepResult(rows=rows), x_param="x", y_param="y", metric="sharpe")
#     assert "<script>" not in html
#     assert "&lt;script&gt;" in html
#
#
# # ----------------------------------------------------------------------
# # walk-forward 스윕 (D-013)
# # ----------------------------------------------------------------------
# def test_embargo_는_워밍업_봉_수만큼이다():
#     strategy = BuyAt({"entry": 2})
#     assert strategy.warmup_bars == 1
#     assert embargo_for(strategy, Timeframe.D1) == timedelta(days=1)
#
#
# def test_walk_forward_스윕이_구간마다_최적을_고른다():
#     bars = ramp(80)
#     result = run_walk_forward_sweep(
#         bars,
#         {"entry": [2, 3]},
#         start=bars[0].ts,
#         end=bars[-1].ts + timedelta(days=1),
#         train=timedelta(days=30),
#         test=timedelta(days=20),
#         metric="total_return_pct",
#         strategy_factory=lambda p: BuyAt(p),
#         broker_factory=lambda: SimBroker(costs=make_costs()),
#         indicators_factory=lambda: FakeIndicators(),  # type: ignore[arg-type]
#         initial_cash=D("100000"),
#     )
#     assert result.rows
#     for row in result.rows:
#         assert row.window.train_end <= row.window.test_start
#         if row.train_best is not None:
#             assert row.test is not None
#             assert row.test.params == row.train_best.params
#
#
# def test_walk_forward_스윕이_embargo_를_비운다():
#     """훈련 끝과 검증 시작 사이가 워밍업만큼 벌어져야 한다 (D-013)."""
#     bars = ramp(80)
#     result = run_walk_forward_sweep(
#         bars,
#         {"entry": [2, 3]},
#         start=bars[0].ts,
#         end=bars[-1].ts + timedelta(days=1),
#         train=timedelta(days=30),
#         test=timedelta(days=20),
#         strategy_factory=lambda p: BuyAt(p),
#         broker_factory=lambda: SimBroker(costs=make_costs()),
#         indicators_factory=lambda: FakeIndicators(),  # type: ignore[arg-type]
#         initial_cash=D("100000"),
#     )
#     # BuyAt 의 warmup 은 1봉 = 1일
#     assert result.embargo == timedelta(days=1)
#     for row in result.rows:
#         assert row.window.test_start - row.window.train_end == timedelta(days=1)
