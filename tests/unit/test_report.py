"""[막아둠] 백테스트 리포트 테스트.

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
# """성과 리포트 테스트 — 네트워크 없음. `BacktestResult` 를 직접 만들어 넣는다.
#
# 핵심 검증:
#
# - 손으로 계산한 값(총수익률·MDD·승률)과 정확히 일치하는가
# - 경계(거래 0건, 자산 곡선 1점)에서 0으로 나누지 않는가
# - 돈은 `Decimal`, 통계는 `float` 인가 (D-007)
# - QuantStats 유무와 무관하게 HTML 이 나오고, 거래·거부 사유가 그 안에 있는가
# """
#
# import math
# import sys
# from datetime import UTC, datetime, timedelta
# from decimal import Decimal
#
# import pytest
#
# from qus.core.models import Fill, Side, Timeframe
# from qus.engine.results import BacktestResult, EquityPoint, Rejection
# from qus.research.report import (
#     TRADING_DAYS_PER_YEAR,
#     TRADING_WEEKS_PER_YEAR,
#     build_benchmark_metrics,
#     build_metrics,
#     periods_per_year,
#     render_html,
# )
#
# D = Decimal
# START = datetime(2026, 1, 2, tzinfo=UTC)
#
#
# def ts(day: int) -> datetime:
#     return START + timedelta(days=day)
#
#
# def fill(day: int, side: Side, qty: str, price: str, fee: str = "0") -> Fill:
#     return Fill(
#         client_order_id=f"c-{day}",
#         symbol="AAPL",
#         side=side,
#         qty=D(qty),
#         price=D(price),
#         ts=ts(day),
#         fee=D(fee),
#     )
#
#
# def curve(*equities: str) -> list[EquityPoint]:
#     return [EquityPoint(ts=ts(i), equity=D(e), cash=D(e)) for i, e in enumerate(equities)]
#
#
# def make_result(
#     *,
#     equity_curve: list[EquityPoint] | None = None,
#     fills: list[Fill] | None = None,
#     rejections: list[Rejection] | None = None,
#     initial: str = "10000",
#     final: str = "9900",
#     tf: Timeframe = Timeframe.D1,
#     end: datetime | None = None,
# ) -> BacktestResult:
#     return BacktestResult(
#         strategy="sma_cross",
#         symbols=("AAPL",),
#         tf=tf,
#         start=START,
#         end=end or ts(365),
#         initial_cash=D(initial),
#         final_equity=D(final),
#         fills=fills or [],
#         orders=[],
#         equity_curve=equity_curve if equity_curve is not None else curve(initial, final),
#         rejections=rejections or [],
#     )
#
#
# # ----------------------------------------------------------------------
# # 손으로 계산한 값
# # ----------------------------------------------------------------------
# def test_총수익률은_손계산과_일치한다():
#     """10,000 → 9,900 이면 정확히 -1%."""
#     m = build_metrics(make_result(initial="10000", final="9900"))
#     assert m.total_return_pct == D("-1")
#     assert m.total_pnl == D("-100")
#
#
# def test_MDD는_손계산과_일치하고_음수다():
#     """고점 11,000 → 저점 8,800 이면 -20%. 부호 규칙상 음수다."""
#     result = make_result(equity_curve=curve("10000", "11000", "8800", "9900"))
#     m = build_metrics(result)
#     assert m.max_drawdown == pytest.approx(-0.20)
#
#
# def test_낙폭이_없으면_MDD는_0이다():
#     m = build_metrics(make_result(equity_curve=curve("100", "110", "120")))
#     assert m.max_drawdown == 0.0
#
#
# def test_승률과_평균손익비는_손계산과_일치한다():
#     """2거래: +98 (수수료 2 포함), -100. 승률 0.5, 손익비 0.98."""
#     fills = [
#         fill(1, Side.BUY, "10", "100", fee="1"),
#         fill(2, Side.SELL, "10", "110", fee="1"),
#         fill(3, Side.BUY, "10", "100"),
#         fill(4, Side.SELL, "10", "90"),
#     ]
#     m = build_metrics(make_result(fills=fills))
#     assert m.trade_count == 2
#     assert m.win_count == 1 and m.loss_count == 1
#     assert m.win_rate == 0.5
#     assert m.avg_win == D("98")
#     assert m.avg_loss == D("-100")
#     assert m.payoff_ratio == pytest.approx(0.98)
#     assert m.fill_count == 4
#
#
# def test_CAGR은_손계산과_일치한다():
#     """1년(365.25일) 동안 2배면 CAGR 100%."""
#     end = START + timedelta(days=365.25)
#     m = build_metrics(make_result(initial="10000", final="20000", end=end))
#     assert m.cagr == pytest.approx(1.0)
#
#
# # ----------------------------------------------------------------------
# # 연율화 계수
# # ----------------------------------------------------------------------
# def test_연율화_계수는_타임프레임에서_계산된다():
#     assert periods_per_year(Timeframe.D1) == TRADING_DAYS_PER_YEAR
#     assert periods_per_year(Timeframe.W1) == TRADING_WEEKS_PER_YEAR
#     # 정규장 6.5시간 = 5분봉 78개
#     assert periods_per_year(Timeframe.M5) == pytest.approx(252 * 78)
#     assert periods_per_year(Timeframe.H1) == pytest.approx(252 * 6.5)
#
#
# def test_샤프는_연율화_계수만큼_달라진다():
#     """같은 수익률 시계열이라도 일봉과 주봉의 샤프는 sqrt(252/52) 배 차이다."""
#     points = curve("100", "104", "103", "108", "112")
#     daily = build_metrics(make_result(equity_curve=points, tf=Timeframe.D1))
#     weekly = build_metrics(make_result(equity_curve=points, tf=Timeframe.W1))
#     assert daily.sharpe > 0
#     assert daily.sharpe / weekly.sharpe == pytest.approx(math.sqrt(252 / 52))
#
#
# def test_수익률이_일정하면_샤프는_0이다():
#     """표준편차 0 → 0으로 나누지 않고 0.0 을 낸다."""
#     m = build_metrics(make_result(equity_curve=curve("100", "110", "121")))
#     assert m.sharpe == 0.0
#     assert m.annual_volatility == 0.0
#
#
# # ----------------------------------------------------------------------
# # 경계
# # ----------------------------------------------------------------------
# def test_거래가_0건이어도_예외가_없다():
#     m = build_metrics(make_result(fills=[]))
#     assert m.trade_count == 0
#     assert m.win_rate == 0.0
#     assert m.payoff_ratio == 0.0
#     assert m.avg_win == D(0)
#     assert m.avg_loss == D(0)
#
#
# def test_자산곡선이_1점이어도_예외가_없다():
#     m = build_metrics(make_result(equity_curve=curve("10000")))
#     assert m.bar_count == 1
#     assert m.sharpe == 0.0
#     assert m.annual_volatility == 0.0
#     assert m.max_drawdown == 0.0
#
#
# def test_자산곡선이_비어도_예외가_없다():
#     m = build_metrics(make_result(equity_curve=[]))
#     assert m.bar_count == 0
#     assert m.sharpe == 0.0
#
#
# def test_초기자본이_0이면_수익률과_CAGR이_0이다():
#     m = build_metrics(make_result(initial="0", final="0", equity_curve=[]))
#     assert m.total_return_pct == D(0)
#     assert m.cagr == 0.0
#
#
# def test_손실_거래가_없으면_손익비는_0이다():
#     fills = [fill(1, Side.BUY, "10", "100"), fill(2, Side.SELL, "10", "110")]
#     m = build_metrics(make_result(fills=fills))
#     assert m.win_rate == 1.0
#     assert m.payoff_ratio == 0.0
#
#
# # ----------------------------------------------------------------------
# # Decimal / float 경계 (D-007)
# # ----------------------------------------------------------------------
# def test_돈은_Decimal_통계는_float():
#     fills = [fill(1, Side.BUY, "10", "100"), fill(2, Side.SELL, "10", "110")]
#     m = build_metrics(make_result(fills=fills, equity_curve=curve("10000", "10100")))
#     for name in (
#         "initial_cash",
#         "final_equity",
#         "total_pnl",
#         "total_return_pct",
#         "avg_win",
#         "avg_loss",
#     ):
#         assert isinstance(getattr(m, name), Decimal), name
#     for name in (
#         "cagr",
#         "sharpe",
#         "annual_volatility",
#         "max_drawdown",
#         "win_rate",
#         "payoff_ratio",
#     ):
#         value = getattr(m, name)
#         assert isinstance(value, float) and not isinstance(value, Decimal), name
#
#
# # ----------------------------------------------------------------------
# # 벤치마크
# # ----------------------------------------------------------------------
# def test_벤치마크_자산곡선으로_비교가_나온다():
#     result = make_result(initial="10000", final="11000", equity_curve=curve("10000", "11000"))
#     bench = build_benchmark_metrics(result, curve("100", "105"))
#     assert bench is not None
#     assert bench.total_return_pct == D("5")
#     # 전략 +10% vs 벤치 +5% → 초과수익 5%p
#     assert bench.excess_return_pct == D("5")
#     assert bench.label == "SPY"
#
#
# def test_벤치마크를_수익률_배열로도_받는다():
#     result = make_result(initial="10000", final="11000")
#     bench = build_benchmark_metrics(result, [0.1, -0.1], label="SPY")
#     assert bench is not None
#     # (1.1 × 0.9) - 1 = -1%
#     assert bench.total_return_pct == D("-1")
#     assert bench.max_drawdown == pytest.approx(-0.1)
#
#
# def test_벤치마크가_없거나_짧으면_None():
#     result = make_result()
#     assert build_benchmark_metrics(result, None) is None
#     assert build_benchmark_metrics(result, []) is None
#     assert build_benchmark_metrics(result, curve("100")) is None
#
#
# # ----------------------------------------------------------------------
# # HTML
# # ----------------------------------------------------------------------
# def sample_result() -> BacktestResult:
#     return make_result(
#         equity_curve=curve("10000", "11000", "8800", "9900"),
#         fills=[
#             fill(1, Side.BUY, "10", "100", fee="1"),
#             fill(2, Side.SELL, "10", "110", fee="1"),
#         ],
#         rejections=[
#             Rejection(
#                 ts=ts(3),
#                 symbol="AAPL",
#                 rule="max_order_notional_usd",
#                 detail="order 5000 USD exceeds 1000 USD",
#             )
#         ],
#     )
#
#
# def test_HTML이_생성되고_거래와_거부사유가_들어있다(tmp_path):
#     result = sample_result()
#     out = render_html(result, build_metrics(result), tmp_path / "r.html")
#     doc = out.read_text(encoding="utf-8")
#     assert out.exists()
#     # 거래 내역: 시각·방향·수량·가격·수수료
#     assert "SELL" in doc and "110" in doc and "Trades" in doc
#     assert ts(2).isoformat() in doc
#     # 거부 사유 (D-006)
#     assert "max_order_notional_usd" in doc
#     assert "exceeds 1000 USD" in doc
#
#
# def test_QuantStats가_없어도_폴백으로_HTML이_나온다(tmp_path, monkeypatch):
#     """import 자체가 실패해도 리포트는 나와야 한다."""
#     monkeypatch.setitem(sys.modules, "quantstats", None)
#     result = sample_result()
#     out = render_html(result, build_metrics(result), tmp_path / "fallback.html")
#     doc = out.read_text(encoding="utf-8")
#     assert "<html" in doc
#     assert "Performance" in doc
#     assert "max_order_notional_usd" in doc
#
#
# def test_QuantStats가_예외를_던져도_폴백한다(tmp_path, monkeypatch):
#     class Boom:
#         class reports:
#             @staticmethod
#             def html(*args, **kwargs):
#                 raise RuntimeError("matplotlib backend exploded")
#
#     monkeypatch.setitem(sys.modules, "quantstats", Boom)
#     result = sample_result()
#     out = render_html(result, build_metrics(result), tmp_path / "boom.html")
#     assert "Performance" in out.read_text(encoding="utf-8")
#
#
# def test_QuantStats가_있으면_그_문서에_우리_섹션이_붙는다(tmp_path, monkeypatch):
#     captured = {}
#
#     class Fake:
#         class reports:
#             @staticmethod
#             def html(series, output=None, **kwargs):
#                 captured["periods"] = kwargs.get("periods_per_year")
#                 captured["rows"] = len(series)
#                 with open(output, "w", encoding="utf-8") as fh:
#                     fh.write("<html><body><h1>quantstats tearsheet</h1></body></html>")
#
#     monkeypatch.setitem(sys.modules, "quantstats", Fake)
#     result = sample_result()
#     out = render_html(result, build_metrics(result), tmp_path / "qs.html")
#     doc = out.read_text(encoding="utf-8")
#     assert "quantstats tearsheet" in doc
#     assert "Rejections" in doc and "max_order_notional_usd" in doc
#     assert "Trades" in doc
#     assert captured["periods"] == 252
#     assert captured["rows"] == 3  # 자산 곡선 4점 → 수익률 3개
#
#
# def test_QuantStats가_설치돼_있으면_실제_tearsheet_이_나온다(tmp_path):
#     """DoD: 설치 상태에서 renderer=quantstats — 폴백이 아니다 (Phase 4-1 ②).
#
#     위 테스트들은 가짜 quantstats 를 끼워 배선만 봤다. 이건 **실제로 설치된**
#     라이브러리를 그대로 태워 tearsheet 이 나오는지 본다. 구분 기준은 임베드된
#     차트다 — 폴백 HTML(`_fallback_html`)에는 차트가 아예 없으므로, 이 마커가
#     있으면 폴백이 아님이 증명된다. (0.0.81 은 SVG 로 그리지만 예전 버전은 base64
#     PNG 를 썼다. 버전이 올라가도 안 깨지게 둘 다 받는다.)
#
#     `--extra report` 없이 돌리는 환경에서는 건너뛴다(폴백 경로는 위에서 검증됨).
#     """
#     pytest.importorskip("quantstats", reason="uv sync --extra report 로 설치")
#
#     result = sample_result()
#     out = render_html(result, build_metrics(result), tmp_path / "real_qs.html")
#     doc = out.read_text(encoding="utf-8")
#
#     # tearsheet 마커: 폴백에는 없는 차트
#     assert "<svg" in doc or "data:image/png;base64," in doc
#     # 그리고 우리 섹션이 그 문서 끝에 붙어 있다 (거부 사유는 D-006)
#     assert "Trades" in doc
#     assert "max_order_notional_usd" in doc
#
#
# def test_QuantStats_경로가_폴백보다_먼저다(tmp_path):
#     """설치돼 있으면 `_try_quantstats` 가 True 여서 폴백을 타지 않는다."""
#     pytest.importorskip("quantstats", reason="uv sync --extra report 로 설치")
#
#     from qus.research.report import _try_quantstats
#
#     result = sample_result()
#     assert _try_quantstats(result, build_metrics(result), tmp_path / "probe.html") is True
#
#
# def test_벤치마크_없이도_리포트가_생성된다(tmp_path):
#     result = sample_result()
#     out = render_html(result, build_metrics(result), tmp_path / "nobench.html")
#     doc = out.read_text(encoding="utf-8")
#     assert "Benchmark" not in doc
#     assert "Performance" in doc
#
#
# def test_벤치마크를_주면_비교_섹션이_들어간다(tmp_path):
#     result = sample_result()
#     out = render_html(
#         result,
#         build_metrics(result),
#         tmp_path / "bench.html",
#         benchmark=curve("100", "105", "102", "104"),
#     )
#     doc = out.read_text(encoding="utf-8")
#     assert "Benchmark (SPY)" in doc
#     assert "Excess return" in doc
#
#
# def test_거래가_없어도_HTML이_나온다(tmp_path):
#     result = make_result(fills=[], rejections=[])
#     out = render_html(result, build_metrics(result), tmp_path / "empty.html")
#     doc = out.read_text(encoding="utf-8")
#     assert "no fills" in doc
#     assert "no rejections" in doc
#
#
# def test_없는_디렉터리에도_리포트를_쓴다(tmp_path):
#     out = render_html(
#         sample_result(),
#         build_metrics(sample_result()),
#         tmp_path / "deep" / "nested" / "r.html",
#     )
#     assert out.exists()
#
#
# def test_HTML은_거부_사유를_이스케이프한다(tmp_path):
#     result = make_result(
#         rejections=[Rejection(ts=ts(1), symbol="AAPL", rule="r", detail="<script>x</script>")]
#     )
#     out = render_html(result, build_metrics(result), tmp_path / "esc.html")
#     doc = out.read_text(encoding="utf-8")
#     assert "<script>x</script>" not in doc
#     assert "&lt;script&gt;" in doc
