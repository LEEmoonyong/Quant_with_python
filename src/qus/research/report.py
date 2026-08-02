"""[막아둠] 백테스트 성과 리포트 (QuantStats / 자체 HTML).

## 왜 막았나

전략 탐색·검증은 **자바 프로그램**이 한다. 파이썬은 자바에서 고른 전략을
그대로 집행하는 쪽만 맡는다. 백테스트가 양쪽에 있으면 체결 모델이 갈리고,
그러면 "자바에서 본 것"과 "파이썬이 실행하는 것"이 달라진다 — 이 워크플로가
막으려던 바로 그 상황이다.

검증 결과는 자바에서 가져온다 (`/api/presets/import-backtest`). 그룹 게이트 5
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
# """성과 리포트 — `BacktestResult` 를 지표와 HTML 로 바꾼다 (ROADMAP Phase 2).
#
# 구조는 `src/qus/research/crosscheck.py` 와 같다.
#
# - `build_metrics` / `build_benchmark_metrics` — **순수 함수.** 네트워크·파일 I/O 가
#   없고 `BacktestResult`(와 주입된 벤치마크)만 받는다. 그래서 테스트가 결정적이다.
# - `render_html` — 유일하게 파일을 쓰는 함수. QuantStats 가 있으면 그걸 쓰고,
#   없거나 실패하면 **자체 HTML 로 폴백**한다. 리포트가 안 나온다고 백테스트가
#   통째로 막히면 안 된다. QuantStats 는 아직 `pyproject.toml` 에 없으므로
#   import 는 함수 안에서 한다.
#
# ## Decimal / float 경계 (D-007)
#
# - 초기자본·최종자산·손익·총수익률 → `Decimal` ("돈이 되는 숫자")
# - 샤프·MDD·CAGR·승률·변동성 → `float` ("판단에 쓰는 숫자")
#
# 수익률 시계열은 통계 재료이므로 `Decimal → float` 변환이 여기서 한 번 일어난다.
# 이 변환은 주문 경로로 되돌아가지 않는다(리포트는 읽기 전용 산출물이다).
#
# ## 부호 규칙
#
# **MDD 는 음수다.** `max_drawdown = -0.20` 은 고점 대비 20% 하락을 뜻하고,
# 낙폭이 전혀 없으면 `0.0` 이다. 절댓값으로 두면 "0.2 가 좋은 건가 나쁜 건가"를
# 읽는 쪽이 매번 되물어야 한다. 손실은 음수로 적는다.
# """
#
# import html
# import importlib
# import math
# from collections.abc import Sequence
# from dataclasses import dataclass
# from datetime import datetime
# from decimal import Decimal
# from pathlib import Path
#
# import structlog
#
# from qus.core.models import Fill, Side, Timeframe
# from qus.engine.results import BacktestResult, EquityPoint
#
# log = structlog.get_logger(__name__)
#
# #: 미국 주식의 연간 거래일 수. 일봉 연율화의 기준.
# TRADING_DAYS_PER_YEAR = 252.0
#
# #: 연간 거래주 수. 주봉 연율화의 기준.
# TRADING_WEEKS_PER_YEAR = 52.0
#
# #: 정규장 한 세션의 길이(초). 6.5시간 (09:30~16:00 ET).
# #: 장중 봉의 연율화 계수는 이 값을 봉 길이로 나눠 **계산**한다. 타임프레임마다
# #: 상수를 박아두면 새 타임프레임이 생길 때 조용히 틀린 샤프가 나온다.
# REGULAR_SESSION_SECONDS = 6.5 * 3600.0
#
# #: CAGR 계산에 쓰는 연 길이(일). 윤년을 평균낸 값이다.
# _DAYS_PER_YEAR = 365.25
#
# #: 표 하나에 넣는 최대 행 수. 수천 건이면 브라우저가 아니라 리포트가 죽는다.
# _MAX_TABLE_ROWS = 500
#
# #: 벤치마크 주입 형태. `EquityPoint` 시퀀스(자산 곡선) 또는 **기간 수익률** 배열.
# #: 벤더를 직접 부르지 않는다. 데이터를 가져오는 것은 호출한 쪽의 몫이다.
# BenchmarkSeries = Sequence[EquityPoint] | Sequence[float]
#
#
# def periods_per_year(tf: Timeframe) -> float:
#     """샤프·변동성 연율화 계수. 타임프레임에서 **계산**한다.
#
#     - `D1` → 252 (연간 거래일)
#     - `W1` → 52 (연간 거래주)
#     - 장중 → `252 × (정규장 6.5시간 / 봉 길이)`. 예: 5분봉이면 252 × 78 = 19,656.
#
#     장중을 24시간 기준(86400/봉길이)으로 잡으면 안 된다. 미국 주식은 정규장
#     6.5시간만 봉이 생기므로 실제 표본 수보다 3~4배 부풀려진 계수가 되고,
#     샤프가 그만큼 과대평가된다.
#     """
#     if tf is Timeframe.D1:
#         return TRADING_DAYS_PER_YEAR
#     if tf is Timeframe.W1:
#         return TRADING_WEEKS_PER_YEAR
#     return TRADING_DAYS_PER_YEAR * (REGULAR_SESSION_SECONDS / float(tf.seconds()))
#
#
# @dataclass(frozen=True, slots=True)
# class PerformanceMetrics:
#     """한 번의 백테스트를 요약한 숫자들.
#
#     돈은 `Decimal`, 통계는 `float` 다 (D-007). `max_drawdown` 은 음수다.
#     거래가 없거나 자산 곡선이 1점뿐이어도 예외 없이 만들어지며, 계산할 수 없는
#     통계는 `0.0` 이 된다. **"계산 불가"와 "0" 을 구분해야 한다면 `trade_count`
#     와 `bar_count` 를 같이 본다.**
#     """
#
#     strategy: str
#     symbol: str
#     tf: Timeframe
#     start: datetime
#     end: datetime
#
#     # --- 돈 (Decimal) ---
#     initial_cash: Decimal
#     final_equity: Decimal
#     total_pnl: Decimal
#     total_return_pct: Decimal
#     avg_win: Decimal
#     """이긴 청산 거래의 평균 손익. 없으면 0."""
#     avg_loss: Decimal
#     """진 청산 거래의 평균 손익. **음수다.** 없으면 0."""
#
#     # --- 통계 (float) ---
#     cagr: float
#     """연복리 수익률. 0.15 = 연 15%. 기간이 0이거나 자본이 0이면 0.0."""
#     sharpe: float
#     """무위험수익률 0 가정. 표본표준편차(ddof=1) 기준, 연율화 계수는 `periods_per_year`."""
#     annual_volatility: float
#     max_drawdown: float
#     """최대낙폭. **음수.** -0.20 = 고점 대비 20% 하락. 낙폭이 없으면 0.0."""
#     win_rate: float
#     """청산 거래 중 이긴 비율. 거래 0건이면 0.0."""
#     payoff_ratio: float
#     """평균 손익비 = 평균이익 / |평균손실|. 손실 거래가 없으면 0.0."""
#     periods_per_year: float
#
#     # --- 개수 ---
#     bar_count: int
#     fill_count: int
#     trade_count: int
#     """청산(SELL 체결)으로 손익이 확정된 거래 수. 체결 수와 다르다."""
#     win_count: int
#     loss_count: int
#     rejection_count: int
#
#
# @dataclass(frozen=True, slots=True)
# class BenchmarkMetrics:
#     """벤치마크(기본 SPY)와의 비교. 벤치마크가 없으면 이 객체 자체가 없다."""
#
#     label: str
#     total_return_pct: Decimal
#     cagr: float
#     sharpe: float
#     max_drawdown: float
#     excess_return_pct: Decimal
#     """전략 총수익률 − 벤치마크 총수익률 (%p). 양수면 전략이 이겼다."""
#
#
# # ----------------------------------------------------------------------
# # 순수 계산
# # ----------------------------------------------------------------------
# def build_metrics(result: BacktestResult) -> PerformanceMetrics:
#     """`BacktestResult` 하나로 지표 전부를 계산한다. **부수효과 없음.**
#
#     경계 처리:
#
#     - 자산 곡선이 0~1점이면 수익률 표본이 없다 → 샤프·변동성·MDD 는 0.0.
#     - 표본이 1개뿐이거나 표준편차가 0이면 샤프는 0.0 (0으로 나누지 않는다).
#     - 거래가 0건이면 승률·손익비는 0.0.
#     - `initial_cash` 가 0이면 CAGR·총수익률은 0.
#     """
#     equity = [float(p.equity) for p in result.equity_curve]
#     returns = _simple_returns(equity)
#     ppy = periods_per_year(result.tf)
#
#     trades = _closed_trade_pnls(result.fills)
#     wins = [p for p in trades if p > 0]
#     losses = [p for p in trades if p < 0]
#     # 손익 정확히 0 인 거래는 이긴 것도 진 것도 아니다. 분모(trade_count)에는
#     # 남기고 분자에서만 빼면 승률이 실제보다 낮게 나온다. 그래도 "본전을 이겼다"고
#     # 세는 것보다는 이쪽이 정직하다.
#     avg_win = sum(wins, Decimal(0)) / len(wins) if wins else Decimal(0)
#     avg_loss = sum(losses, Decimal(0)) / len(losses) if losses else Decimal(0)
#
#     metrics = PerformanceMetrics(
#         strategy=result.strategy,
#         symbol=result.symbol,
#         tf=result.tf,
#         start=result.start,
#         end=result.end,
#         initial_cash=result.initial_cash,
#         final_equity=result.final_equity,
#         total_pnl=result.final_equity - result.initial_cash,
#         total_return_pct=result.total_return_pct,
#         avg_win=avg_win,
#         avg_loss=avg_loss,
#         cagr=_cagr(result.initial_cash, result.final_equity, result.start, result.end),
#         sharpe=_sharpe(returns, ppy),
#         annual_volatility=_annual_volatility(returns, ppy),
#         max_drawdown=_max_drawdown(equity),
#         win_rate=len(wins) / len(trades) if trades else 0.0,
#         payoff_ratio=float(avg_win / -avg_loss) if losses and avg_loss != 0 else 0.0,
#         periods_per_year=ppy,
#         bar_count=len(result.equity_curve),
#         fill_count=result.fill_count,
#         trade_count=len(trades),
#         win_count=len(wins),
#         loss_count=len(losses),
#         rejection_count=len(result.rejections),
#     )
#     log.debug(
#         "metrics built",
#         strategy=result.strategy,
#         symbol=result.symbol,
#         timeframe=result.tf.value,
#         total_return_pct=str(metrics.total_return_pct),
#         sharpe=metrics.sharpe,
#         max_drawdown=metrics.max_drawdown,
#         trades=metrics.trade_count,
#     )
#     return metrics
#
#
# def build_benchmark_metrics(
#     result: BacktestResult,
#     benchmark: BenchmarkSeries | None,
#     *,
#     label: str = "SPY",
# ) -> BenchmarkMetrics | None:
#     """주입된 벤치마크를 같은 방식으로 요약한다. 데이터가 부족하면 `None`.
#
#     받는 형태는 두 가지다:
#
#     - `Sequence[EquityPoint]` — 벤치마크 자산 곡선. 총수익률은 첫/마지막
#       `equity` 로 **Decimal 그대로** 계산한다(돈이므로).
#     - `Sequence[float]` — 기간 **수익률** 배열(0.01 = +1%). 자산 곡선을 1.0 에서
#       복리로 재구성해 MDD 를 낸다.
#
#     `None` 을 돌려주는 경우(빈 시퀀스, 점 1개)에도 리포트는 정상 생성되어야 한다.
#     벤치마크는 있으면 좋은 정보이지 리포트의 전제 조건이 아니다.
#     """
#     if not benchmark or len(benchmark) < 2:
#         return None
#
#     points = [p for p in benchmark if isinstance(p, EquityPoint)]
#     if points:
#         first, last = points[0].equity, points[-1].equity
#         if first <= 0:
#             return None
#         total_return_pct = (last - first) / first * Decimal(100)
#         curve = [float(p.equity) for p in points]
#         returns = _simple_returns(curve)
#         cagr = _cagr(first, last, result.start, result.end)
#     else:
#         returns = [float(r) for r in benchmark if not isinstance(r, EquityPoint)]
#         curve = _compound(returns)
#         growth = curve[-1] / curve[0] if curve and curve[0] != 0 else 1.0
#         total_return_pct = _pct_to_decimal(growth - 1.0)
#         cagr = _cagr_from_growth(growth, result.start, result.end)
#
#     ppy = periods_per_year(result.tf)
#     return BenchmarkMetrics(
#         label=label,
#         total_return_pct=total_return_pct,
#         cagr=cagr,
#         sharpe=_sharpe(returns, ppy),
#         max_drawdown=_max_drawdown(curve),
#         excess_return_pct=result.total_return_pct - total_return_pct,
#     )
#
#
# # ----------------------------------------------------------------------
# # HTML
# # ----------------------------------------------------------------------
# def render_html(
#     result: BacktestResult,
#     metrics: PerformanceMetrics,
#     out_path: Path,
#     *,
#     benchmark: BenchmarkSeries | None = None,
#     benchmark_label: str = "SPY",
#     use_quantstats: bool = True,
# ) -> Path:
#     """HTML 리포트를 `out_path` 에 쓰고 그 경로를 반환한다.
#
#     경로는 두 갈래다:
#
#     1. **QuantStats** — 설치돼 있으면 tearsheet 을 만들고, 그 문서 끝에 우리
#        섹션(거래 내역·거부 사유·벤치마크 요약)을 덧붙인다.
#     2. **폴백** — QuantStats 가 없거나(미설치) 어떤 이유로든 실패하면 자체
#        HTML 을 쓴다. 폴백에도 같은 섹션이 전부 들어간다.
#
#     QuantStats 는 선택 의존성이라 import 를 이 함수 안에서 한다. 실패 사유는
#     경고 로그로 남기고 예외를 올리지 않는다. **리포트 실패가 백테스트 실패가
#     되면 안 된다.**
#     """
#     bench = build_benchmark_metrics(result, benchmark, label=benchmark_label)
#     sections = _sections_html(result, metrics, bench)
#     out_path = Path(out_path)
#     out_path.parent.mkdir(parents=True, exist_ok=True)
#
#     if use_quantstats and _try_quantstats(result, metrics, out_path):
#         _append_sections(out_path, sections)
#         log.info("report written", path=str(out_path), renderer="quantstats")
#         return out_path
#
#     out_path.write_text(_fallback_html(result, metrics, sections), encoding="utf-8")
#     log.info("report written", path=str(out_path), renderer="fallback")
#     return out_path
#
#
# def _try_quantstats(result: BacktestResult, metrics: PerformanceMetrics, out_path: Path) -> bool:
#     """QuantStats tearsheet 생성 시도. 성공하면 True.
#
#     넓게 잡는 `except Exception` 은 의도적이다. QuantStats 는 pandas/matplotlib/
#     scipy 를 끌고 오고 버전 조합에 따라 별별 예외가 난다. 어떤 예외든 폴백으로
#     가면 되고, 무엇이 났는지는 로그에 남는다.
#     """
#     if len(result.equity_curve) < 3:
#         # 표본이 이 정도면 QuantStats 내부 통계가 NaN 투성이가 된다. 폴백이 낫다.
#         return False
#     try:
#         # matplotlib 기본 백엔드는 대화형(Tk)이라 디스플레이가 없으면 TclError 로
#         # 죽는다 — 그러면 quantstats 가 설치돼 있어도 조용히 폴백한다(실측 2026-07-25).
#         # 리포트 생성은 본래 헤드리스(서버·CI·백테스트 배치)이므로 Agg 로 고정한다.
#         # quantstats 가 pyplot 을 import 한 뒤여도 force=True 면 교체된다.
#         mpl = importlib.import_module("matplotlib")
#         mpl.use("Agg", force=True)
#
#         qs = importlib.import_module("quantstats")
#         pd = importlib.import_module("pandas")
#
#         equity = [float(p.equity) for p in result.equity_curve]
#         index = pd.DatetimeIndex([p.ts for p in result.equity_curve][1:])
#         series = pd.Series(_simple_returns(equity), index=index, name=result.strategy)
#
#         qs.reports.html(
#             series,
#             output=str(out_path),
#             download_filename=str(out_path),
#             title=f"{result.strategy} / {result.symbol} {result.tf.value}",
#             periods_per_year=int(round(metrics.periods_per_year)),
#         )
#         if not out_path.exists():
#             log.warning("quantstats produced no file", path=str(out_path))
#             return False
#         return True
#     except Exception as exc:  # noqa: BLE001 - 위 docstring 참고
#         log.warning("quantstats unavailable, falling back", error=str(exc), type=type(exc).__name__)
#         return False
#
#
# def _append_sections(path: Path, sections: str) -> None:
#     """QuantStats 문서 끝에 우리 섹션을 끼워 넣는다.
#
#     거래 내역과 거부 사유는 QuantStats 가 만들어 주지 않는다. 특히 거부 사유는
#     "왜 신호가 주문이 되지 않았나"를 알려주는 유일한 단서다 (D-006).
#     """
#     try:
#         doc = path.read_text(encoding="utf-8")
#     except OSError as exc:
#         log.warning("cannot read quantstats output", path=str(path), error=str(exc))
#         return
#     block = f"{_STYLE}\n{sections}"
#     doc = doc.replace("</body>", f"{block}\n</body>") if "</body>" in doc else doc + block
#     path.write_text(doc, encoding="utf-8")
#
#
# def _fallback_html(result: BacktestResult, metrics: PerformanceMetrics, sections: str) -> str:
#     """QuantStats 없이도 읽을 수 있는 최소 리포트. 차트는 없고 숫자와 표만 있다."""
#     title = f"{result.strategy} / {result.symbol} {result.tf.value}"
#     return (
#         "<!DOCTYPE html>\n"
#         '<html lang="ko"><head><meta charset="utf-8">'
#         f"<title>{_esc(title)}</title>{_STYLE}</head><body>\n"
#         f"<h1>{_esc(title)}</h1>\n"
#         f"<p class='meta'>{_esc(result.start.isoformat())} ~ {_esc(result.end.isoformat())}"
#         f" &middot; bars {metrics.bar_count}</p>\n"
#         f"{sections}\n"
#         "</body></html>\n"
#     )
#
#
# def _sections_html(
#     result: BacktestResult,
#     metrics: PerformanceMetrics,
#     bench: BenchmarkMetrics | None,
# ) -> str:
#     parts = [_summary_html(metrics), _benchmark_html(metrics, bench)]
#     parts.append(_fills_html(result.fills))
#     parts.append(_rejections_html(result))
#     return "\n".join(p for p in parts if p)
#
#
# def _summary_html(m: PerformanceMetrics) -> str:
#     rows = [
#         ("Initial cash", f"{m.initial_cash}"),
#         ("Final equity", f"{m.final_equity}"),
#         ("Total PnL", f"{m.total_pnl}"),
#         ("Total return", f"{m.total_return_pct:.4f}%"),
#         ("CAGR", _pct(m.cagr)),
#         ("Sharpe", f"{m.sharpe:.4f}"),
#         ("Annual volatility", _pct(m.annual_volatility)),
#         ("Max drawdown", _pct(m.max_drawdown)),
#         ("Win rate", _pct(m.win_rate)),
#         ("Payoff ratio", f"{m.payoff_ratio:.4f}"),
#         ("Avg win", f"{m.avg_win}"),
#         ("Avg loss", f"{m.avg_loss}"),
#         ("Trades (closed)", str(m.trade_count)),
#         ("Wins / losses", f"{m.win_count} / {m.loss_count}"),
#         ("Fills", str(m.fill_count)),
#         ("Bars", str(m.bar_count)),
#         ("Rejections", str(m.rejection_count)),
#         ("Annualization", f"{m.periods_per_year:.2f} periods/year"),
#     ]
#     body = "".join(f"<tr><th>{_esc(k)}</th><td>{_esc(v)}</td></tr>" for k, v in rows)
#     return f"<h2>Performance</h2>\n<table class='qus-summary'>{body}</table>"
#
#
# def _benchmark_html(m: PerformanceMetrics, bench: BenchmarkMetrics | None) -> str:
#     """벤치마크가 없으면 **이 섹션만 생략**한다. 리포트 전체는 그대로 나온다."""
#     if bench is None:
#         return ""
#     rows = [
#         ("Total return", f"{m.total_return_pct:.4f}%", f"{bench.total_return_pct:.4f}%"),
#         ("CAGR", _pct(m.cagr), _pct(bench.cagr)),
#         ("Sharpe", f"{m.sharpe:.4f}", f"{bench.sharpe:.4f}"),
#         ("Max drawdown", _pct(m.max_drawdown), _pct(bench.max_drawdown)),
#     ]
#     body = "".join(
#         f"<tr><th>{_esc(k)}</th><td>{_esc(a)}</td><td>{_esc(b)}</td></tr>" for k, a, b in rows
#     )
#     return (
#         f"<h2>Benchmark ({_esc(bench.label)})</h2>\n"
#         "<table class='qus-benchmark'>"
#         f"<tr><th></th><th>{_esc(m.strategy)}</th><th>{_esc(bench.label)}</th></tr>"
#         f"{body}</table>\n"
#         f"<p class='meta'>Excess return: {_esc(f'{bench.excess_return_pct:.4f}')}%p</p>"
#     )
#
#
# def _fills_html(fills: Sequence[Fill]) -> str:
#     if not fills:
#         return "<h2>Trades</h2>\n<p class='meta'>no fills</p>"
#     rows = "".join(
#         "<tr>"
#         f"<td>{_esc(f.ts.isoformat())}</td>"
#         f"<td>{_esc(f.side.value)}</td>"
#         f"<td>{_esc(str(f.qty))}</td>"
#         f"<td>{_esc(str(f.price))}</td>"
#         f"<td>{_esc(str(f.fee))}</td>"
#         f"<td>{_esc(f.symbol)}</td>"
#         "</tr>"
#         for f in fills[:_MAX_TABLE_ROWS]
#     )
#     return (
#         f"<h2>Trades ({len(fills)})</h2>\n"
#         "<table class='qus-fills'><tr><th>time</th><th>side</th><th>qty</th>"
#         f"<th>price</th><th>fee</th><th>symbol</th></tr>{rows}</table>"
#         f"{_more(len(fills))}"
#     )
#
#
# def _rejections_html(result: BacktestResult) -> str:
#     """거부 사유 표 (D-006). 거부가 0건이어도 섹션은 남긴다.
#
#     "거부가 없었다"와 "리포트에 거부 섹션이 없다"는 다르다. 후자면 읽는 사람이
#     이 리포트가 거부를 기록하는지조차 알 수 없다.
#     """
#     rejections = result.rejections
#     if not rejections:
#         return "<h2>Rejections</h2>\n<p class='meta'>no rejections</p>"
#     rows = "".join(
#         "<tr>"
#         f"<td>{_esc(r.ts.isoformat())}</td>"
#         f"<td>{_esc(r.symbol)}</td>"
#         f"<td>{_esc(r.rule)}</td>"
#         f"<td>{_esc(r.detail)}</td>"
#         "</tr>"
#         for r in rejections[:_MAX_TABLE_ROWS]
#     )
#     return (
#         f"<h2>Rejections ({len(rejections)})</h2>\n"
#         "<table class='qus-rejections'><tr><th>time</th><th>symbol</th><th>rule</th>"
#         f"<th>detail</th></tr>{rows}</table>"
#         f"{_more(len(rejections))}"
#     )
#
#
# _STYLE = (
#     "<style>"
#     "body{font-family:system-ui,sans-serif;margin:2rem;}"
#     "table{border-collapse:collapse;margin:0 0 1.5rem;}"
#     "th,td{border:1px solid #ccc;padding:.25rem .6rem;text-align:right;}"
#     "th{background:#f4f4f4;text-align:left;}"
#     ".meta{color:#666;}"
#     "</style>"
# )
#
#
# # ----------------------------------------------------------------------
# # 내부 계산
# # ----------------------------------------------------------------------
# def _simple_returns(equity: Sequence[float]) -> list[float]:
#     """단순 수익률 `e[i]/e[i-1] - 1`. 점이 1개 이하면 빈 리스트다.
#
#     자산이 0 이하가 된 지점은 건너뛴다(0으로 나누지 않는다). 파산 이후의
#     수익률은 정의되지 않는다.
#     """
#     out: list[float] = []
#     for prev, cur in zip(equity, equity[1:], strict=False):
#         if prev <= 0:
#             continue
#         out.append(cur / prev - 1.0)
#     return out
#
#
# def _compound(returns: Sequence[float]) -> list[float]:
#     """수익률 배열을 1.0 에서 시작하는 자산 곡선으로 되돌린다."""
#     curve = [1.0]
#     for r in returns:
#         curve.append(curve[-1] * (1.0 + r))
#     return curve
#
#
# def _sharpe(returns: Sequence[float], ppy: float) -> float:
#     """무위험수익률 0 가정. 표본이 2개 미만이거나 표준편차가 0이면 0.0."""
#     if len(returns) < 2:
#         return 0.0
#     mean = sum(returns) / len(returns)
#     var = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
#     std = math.sqrt(var)
#     if std == 0.0:
#         return 0.0
#     return mean / std * math.sqrt(ppy)
#
#
# def _annual_volatility(returns: Sequence[float], ppy: float) -> float:
#     if len(returns) < 2:
#         return 0.0
#     mean = sum(returns) / len(returns)
#     var = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
#     return math.sqrt(var) * math.sqrt(ppy)
#
#
# def _max_drawdown(equity: Sequence[float]) -> float:
#     """최대낙폭. **음수** 또는 0.0 (모듈 docstring의 부호 규칙)."""
#     peak = 0.0
#     worst = 0.0
#     for value in equity:
#         if value > peak:
#             peak = value
#         if peak > 0:
#             dd = value / peak - 1.0
#             if dd < worst:
#                 worst = dd
#     return worst
#
#
# def _cagr(initial: Decimal, final: Decimal, start: datetime, end: datetime) -> float:
#     """연복리 수익률. 자본이 0 이하이거나 기간이 0이면 0.0."""
#     if initial <= 0 or final <= 0:
#         return 0.0
#     return _cagr_from_growth(float(final) / float(initial), start, end)
#
#
# def _cagr_from_growth(growth: float, start: datetime, end: datetime) -> float:
#     years = (end - start).total_seconds() / (_DAYS_PER_YEAR * 86400.0)
#     if years <= 0 or growth <= 0:
#         return 0.0
#     # `**` 는 음수 밑에서 complex 를 낼 수 있어 타입이 Any 로 넓어진다.
#     # 위에서 growth > 0 을 보장했으므로 math.pow 로 float 를 명시한다.
#     return math.pow(growth, 1.0 / years) - 1.0
#
#
# def _closed_trade_pnls(fills: Sequence[Fill]) -> list[Decimal]:
#     """청산으로 확정된 손익 목록. 심볼별 **평균단가** 방식이다.
#
#     - BUY: 수수료를 원가에 더한다 → `avg = (기존원가 + qty*price + fee) / 총수량`
#     - SELL: `pnl = (qty*price - fee) - avg*qty`. 이 값 하나가 거래 1건이다.
#
#     보유가 없는데 SELL 이 들어오면(공매도는 범위 밖) 원가 0 으로 보고 그대로
#     이익으로 잡는다. 데이터가 이상한 것이지 계산이 이상한 게 아니므로 여기서
#     예외를 던지지는 않는다. 대신 로그를 남긴다.
#
#     전부 `Decimal` 이다. 손익은 돈이다 (D-007).
#     """
#     cost: dict[str, Decimal] = {}
#     qty: dict[str, Decimal] = {}
#     pnls: list[Decimal] = []
#
#     for f in fills:
#         held = qty.get(f.symbol, Decimal(0))
#         basis = cost.get(f.symbol, Decimal(0))
#         if f.side is Side.BUY:
#             qty[f.symbol] = held + f.qty
#             cost[f.symbol] = basis + f.notional + f.fee
#             continue
#
#         if held <= 0:
#             log.warning("sell without position", symbol=f.symbol, ts=f.ts.isoformat())
#             avg = Decimal(0)
#         else:
#             avg = basis / held
#         closed = min(f.qty, held) if held > 0 else f.qty
#         pnls.append((f.qty * f.price - f.fee) - avg * closed)
#         qty[f.symbol] = max(held - f.qty, Decimal(0))
#         cost[f.symbol] = avg * qty[f.symbol]
#     return pnls
#
#
# def _pct_to_decimal(ratio: float) -> Decimal:
#     """비율(float) → 백분율(Decimal). 벤치마크가 수익률 배열로 들어온 경우에만 쓴다.
#
#     `str()` 을 거치는 이유는 `Decimal(float)` 이 2진 부동소수의 잡음까지 그대로
#     옮겨오기 때문이다.
#     """
#     return Decimal(str(round(ratio * 100.0, 8)))
#
#
# def _pct(value: float) -> str:
#     return f"{value * 100:.2f}%"
#
#
# def _esc(value: str) -> str:
#     return html.escape(value, quote=False)
#
#
# def _more(total: int) -> str:
#     hidden = total - _MAX_TABLE_ROWS
#     return f"<p class='meta'>... {hidden} more row(s) omitted</p>" if hidden > 0 else ""
#
#
# __all__ = [
#     "REGULAR_SESSION_SECONDS",
#     "TRADING_DAYS_PER_YEAR",
#     "TRADING_WEEKS_PER_YEAR",
#     "BenchmarkMetrics",
#     "BenchmarkSeries",
#     "PerformanceMetrics",
#     "build_benchmark_metrics",
#     "build_metrics",
#     "periods_per_year",
#     "render_html",
# ]
