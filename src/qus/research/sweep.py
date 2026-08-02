"""[막아둠] 파라미터 격자 스윕 (D-012).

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
# """파라미터 스윕 — 격자를 **우리 `BacktestEngine` 으로** 돌린다 (D-012).
#
# ROADMAP Phase 2 는 vectorbt 를 적어 두었지만 D-012 가 그것을 뒤집었다.
# vectorbt 로 스윕하면 체결 모델이 갈려서, 스윕이 "최적"이라고 말한 파라미터를
# 우리 엔진에 넣었을 때 다른 수익률이 나온다. **최적화가 가리키는 곳과 실제로
# 돌 곳이 다르면 최적화는 무의미하다.** 그래서 여기는 느리더라도 실제 백테스트
# 경로(BacktestEngine + SimBroker + 같은 전략 코드)를 그대로 쓴다.
# 히트맵도 vectorbt 없이 결과 표에서 직접 만든다.
#
# ## 조합 간 격리 — 이 파일에서 가장 중요한 것
#
# 브로커·전략·지표를 **인스턴스가 아니라 팩토리로** 받는다. 같은 `SimBroker` 를
# 두 조합이 나눠 쓰면 두 번째 조합은 첫 번째가 남긴 현금·보유·미체결 주문 위에서
# 시작한다. 그러면 결과표의 모든 줄이 앞줄에 오염되는데, **터지지 않고 그럴듯한
# 숫자로 나온다.** 조용히 틀리는 것이 가장 비싸므로, 팩토리가 같은 인스턴스를
# 돌려주면 아예 거부한다(`_ensure_fresh`).
#
# 포트폴리오는 `BacktestEngine.run_async` 가 실행마다 새로 만들고, 브로커는
# 자기 것을 `__post_init__` 에서 만든다. 즉 **새 브로커 = 새 포트폴리오**다.
#
# ## 실패 격리
#
# 조합 하나가 터져도 나머지는 계속 돈다. 100개짜리 격자에서 3번째 조합이
# `StrategyError` 를 냈다고 나머지 97개를 버리면, 그 스윕을 다시 30분 돌려야 한다.
# 실패는 `SweepRow.error` 에 남으며 조용히 사라지지 않는다.
#
# ## Decimal / float 경계 (D-007)
#
# - 총수익률·최종자산 → `Decimal` (돈이 되는 숫자)
# - 샤프·MDD·CAGR·승률 → `float` (판단에 쓰는 숫자)
# - 정렬·히트맵 색 계산은 전부 `float` (`metric_value`)
# """
#
# import html
# import itertools
# from collections.abc import Callable, Mapping, Sequence
# from dataclasses import dataclass
# from datetime import datetime, timedelta
# from decimal import Decimal
# from typing import TypeVar
#
# import structlog
#
# from qus.adapters.broker.sim_broker import SimBroker
# from qus.core.errors import ConfigError
# from qus.core.models import Bar, Timeframe
# from qus.core.ports import IndicatorSet, MarketCalendar
# from qus.core.strategy.base import Strategy
# from qus.engine.backtest import DEFAULT_TARGET_WEIGHT_PCT, BacktestEngine
# from qus.research.report import build_metrics
# from qus.research.walk_forward import WalkForwardWindow, split
#
# log = structlog.get_logger(__name__)
#
# _T = TypeVar("_T")
#
# #: 전략 하나를 만드는 팩토리. 구체 전략 클래스를 이 모듈이 알 필요는 없다.
# StrategyFactory = Callable[[dict[str, object]], Strategy]
# BrokerFactory = Callable[[], SimBroker]
# IndicatorFactory = Callable[[], IndicatorSet]
#
#
# # ----------------------------------------------------------------------
# # 결과 자료구조
# # ----------------------------------------------------------------------
# @dataclass(frozen=True, slots=True)
# class SweepRow:
#     """파라미터 조합 하나의 결과. 실패했으면 지표는 0이고 `error` 가 채워진다.
#
#     "0 인 지표"와 "실패"를 구분하려면 `error` 를 본다. 실패한 줄을 지표 0 으로만
#     남기면 정렬에서 꼴찌로 섞여 들어가 실패가 눈에 띄지 않는다.
#     """
#
#     params: Mapping[str, object]
#
#     # --- 돈 (Decimal) ---
#     total_return_pct: Decimal = Decimal(0)
#     final_equity: Decimal = Decimal(0)
#
#     # --- 통계 (float) ---
#     sharpe: float = 0.0
#     max_drawdown: float = 0.0
#     """**음수다.** -0.20 = 고점 대비 20% 하락 (report.py 와 같은 부호 규칙)."""
#     cagr: float = 0.0
#     win_rate: float = 0.0
#
#     # --- 개수 ---
#     trade_count: int = 0
#     """청산으로 손익이 확정된 거래 수. 체결 수와 다르다."""
#     fill_count: int = 0
#     bar_count: int = 0
#
#     digest: str = ""
#     """`BacktestResult.digest()`. 같은 조합을 두 번 돌리면 같아야 한다."""
#
#     error: str | None = None
#     """실패 사유 (`타입: 메시지`). 성공이면 `None`."""
#
#     @property
#     def ok(self) -> bool:
#         return self.error is None
#
#
# @dataclass(frozen=True, slots=True)
# class SweepResult:
#     """격자 전체의 결과. `rows` 는 **격자 순서 그대로**다 (결정적)."""
#
#     rows: tuple[SweepRow, ...]
#     symbol: str = ""
#     tf: Timeframe | None = None
#     bar_count: int = 0
#
#     @property
#     def succeeded(self) -> tuple[SweepRow, ...]:
#         return tuple(row for row in self.rows if row.ok)
#
#     @property
#     def failed(self) -> tuple[SweepRow, ...]:
#         return tuple(row for row in self.rows if not row.ok)
#
#
# @dataclass(frozen=True, slots=True)
# class WalkForwardSweepRow:
#     """walk-forward 윈도우 하나의 결과.
#
#     `train_best` 는 훈련 구간에서 고른 파라미터, `test` 는 **그 파라미터를 그대로**
#     검증 구간에 돌린 결과다. 검증 구간에서 다시 고르면 그건 out-of-sample 이 아니다.
#     """
#
#     window: WalkForwardWindow
#     train_best: SweepRow | None = None
#     test: SweepRow | None = None
#     error: str | None = None
#
#
# @dataclass(frozen=True, slots=True)
# class WalkForwardSweepResult:
#     rows: tuple[WalkForwardSweepRow, ...]
#     metric: str
#     embargo: timedelta
#     """훈련 끝과 검증 시작 사이를 비운 길이 (D-013)."""
#
#
# # ----------------------------------------------------------------------
# # 지표 접근 — 정렬·히트맵은 전부 float 로 본다 (D-007)
# # ----------------------------------------------------------------------
# _METRICS: Mapping[str, Callable[[SweepRow], float]] = {
#     # 값이 **클수록 좋은** 것만 넣는다. MDD 는 음수라 이 규칙에 그대로 맞는다
#     # (-0.1 > -0.5). 부호를 뒤집어 담으면 best() 가 최악을 고른다.
#     "total_return_pct": lambda r: float(r.total_return_pct),
#     "sharpe": lambda r: r.sharpe,
#     "max_drawdown": lambda r: r.max_drawdown,
#     "cagr": lambda r: r.cagr,
#     "win_rate": lambda r: r.win_rate,
#     "trade_count": lambda r: float(r.trade_count),
# }
#
# METRICS: tuple[str, ...] = tuple(sorted(_METRICS))
#
#
# def metric_value(row: SweepRow, metric: str) -> float:
#     """정렬·색칠에 쓰는 값. **클수록 좋은 방향**으로 통일되어 있다."""
#     return _check_metric(metric)(row)
#
#
# def _check_metric(metric: str) -> Callable[[SweepRow], float]:
#     getter = _METRICS.get(metric)
#     if getter is None:
#         raise ConfigError(f"모르는 지표다: {metric!r}. 사용 가능: {list(METRICS)}")
#     return getter
#
#
# # ----------------------------------------------------------------------
# # 격자
# # ----------------------------------------------------------------------
# def grid(params: Mapping[str, Sequence[object]]) -> list[dict[str, object]]:
#     """파라미터 격자를 전개한다. **순서는 결정적이다.**
#
#     키를 정렬한 뒤 `itertools.product` 로 돈다. 입력 dict 의 삽입 순서에 기대면
#     같은 설정을 다른 순서로 적었을 때 결과표의 행 순서가 바뀌고, 동점 처리에서
#     다른 파라미터가 뽑힌다. 스윕은 두 번 돌렸을 때 같은 답을 내야 한다.
#
#     Args:
#         params: `{파라미터명: 후보값 목록}`. 빈 매핑이면 조합 하나(`[{}]`)다.
#
#     Returns:
#         조합 dict 리스트. 각 dict 의 키도 정렬 순서다.
#
#     Raises:
#         ConfigError: 후보값이 비었거나 문자열/바이트일 때.
#     """
#     keys = sorted(params)
#     values: list[Sequence[object]] = []
#     for key in keys:
#         candidates = params[key]
#         if isinstance(candidates, (str, bytes)):
#             # "abc" 는 Sequence 라 그냥 두면 'a','b','c' 세 조합이 된다.
#             # 문자열 파라미터 하나를 주려던 것이 거의 확실하므로 여기서 막는다.
#             raise ConfigError(
#                 f"파라미터 {key!r} 의 후보가 문자열이다: {candidates!r}. "
#                 "값 하나라도 리스트로 감쌀 것 (예: ['abc'])"
#             )
#         if len(candidates) == 0:
#             # 빈 격자를 조용히 돌려주면 스윕이 아무것도 안 하고 성공한 것처럼 끝난다.
#             raise ConfigError(f"파라미터 {key!r} 의 후보가 비었다")
#         values.append(candidates)
#
#     return [dict(zip(keys, combo, strict=True)) for combo in itertools.product(*values)]
#
#
# # ----------------------------------------------------------------------
# # 스윕 실행
# # ----------------------------------------------------------------------
# def run_sweep(
#     bars: Sequence[Bar],
#     params: Mapping[str, Sequence[object]],
#     *,
#     strategy_factory: StrategyFactory,
#     broker_factory: BrokerFactory,
#     indicators_factory: IndicatorFactory,
#     initial_cash: Decimal,
#     target_weight_pct: Decimal = DEFAULT_TARGET_WEIGHT_PCT,
# ) -> SweepResult:
#     """격자의 각 조합을 `BacktestEngine` 으로 돌린다 (D-012).
#
#     **조합마다 전략·브로커·지표를 새로 만든다.** 그래서 인스턴스가 아니라
#     팩토리를 받는다. 포트폴리오는 엔진이 실행마다 새로 만들고, 브로커는 자기
#     포트폴리오를 스스로 만든다 — 즉 새 브로커가 곧 새 포트폴리오다.
#
#     Args:
#         bars: 백테스트에 쓸 봉. 단일 심볼·단일 타임프레임 (엔진 제약).
#         params: 격자. `grid()` 와 같은 형식.
#         strategy_factory: 조합 dict 를 받아 전략을 만든다. 구체 전략 클래스를
#             이 모듈이 import 하지 않기 위한 통로다.
#         broker_factory: 호출할 때마다 **새** `SimBroker`.
#         indicators_factory: 호출할 때마다 **새** `IndicatorSet`.
#         initial_cash: 조합마다 같은 초기자본.
#         target_weight_pct: 신호 하나가 노리는 비중(%).
#
#     Returns:
#         격자 순서 그대로의 `SweepResult`. 실패한 조합도 한 줄로 남는다.
#
#     Raises:
#         ConfigError: 봉이 비었거나, 격자가 잘못됐거나, 팩토리가 같은 인스턴스를
#             재사용할 때.
#     """
#     if not bars:
#         raise ConfigError("빈 봉 리스트로는 스윕을 돌릴 수 없다")
#
#     combos = grid(params)
#     rows: list[SweepRow] = []
#     prev: dict[str, object] = {}
#
#     for combo in combos:
#         try:
#             strategy = _ensure_fresh(prev, "strategy_factory", strategy_factory(dict(combo)))
#             broker = _ensure_fresh(prev, "broker_factory", broker_factory())
#             indicators = _ensure_fresh(prev, "indicators_factory", indicators_factory())
#             engine = BacktestEngine(
#                 strategy,
#                 broker,
#                 indicators,
#                 initial_cash=initial_cash,
#                 target_weight_pct=target_weight_pct,
#             )
#             result = engine.run(bars)
#         except ConfigError:
#             # 팩토리 계약 위반은 조합 하나의 실패가 아니라 스윕 설정 자체의 오류다.
#             # 이걸 행으로 삼키면 모든 행이 실패로 나오고 원인은 표 안에 숨는다.
#             raise
#         except Exception as exc:  # noqa: BLE001 - 한 조합의 사고로 격자 전체를 잃지 않는다
#             rows.append(SweepRow(params=combo, error=f"{type(exc).__name__}: {exc}"))
#             log.warning("sweep combo failed", params=_loggable(combo), error=str(exc))
#             continue
#
#         metrics = build_metrics(result)
#         rows.append(
#             SweepRow(
#                 params=combo,
#                 total_return_pct=metrics.total_return_pct,
#                 final_equity=metrics.final_equity,
#                 sharpe=metrics.sharpe,
#                 max_drawdown=metrics.max_drawdown,
#                 cagr=metrics.cagr,
#                 win_rate=metrics.win_rate,
#                 trade_count=metrics.trade_count,
#                 fill_count=metrics.fill_count,
#                 bar_count=metrics.bar_count,
#                 digest=result.digest(),
#             )
#         )
#
#     swept = SweepResult(
#         rows=tuple(rows),
#         symbol=bars[0].symbol,
#         tf=bars[0].tf,
#         bar_count=len(bars),
#     )
#     log.info(
#         "sweep done",
#         symbol=swept.symbol,
#         timeframe=bars[0].tf.value,
#         combos=len(rows),
#         failed=len(swept.failed),
#         bars=len(bars),
#     )
#     return swept
#
#
# def best(result: SweepResult, metric: str) -> SweepRow | None:
#     """지표가 가장 좋은 조합. 성공한 조합이 없으면 `None`.
#
#     **동점이면 격자 순서상 먼저 나온 것을 고른다.** 같은 격자를 두 번 돌렸을 때
#     다른 파라미터가 뽑히면 스윕 결과를 인용할 수 없다.
#     """
#     _check_metric(metric)  # 성공 행이 없어도 지표명 오타는 잡는다
#     top: SweepRow | None = None
#     top_value = 0.0
#     for row in result.succeeded:
#         value = metric_value(row, metric)
#         if top is None or value > top_value:  # `>` 라서 동점은 먼저 나온 것이 남는다
#             top, top_value = row, value
#     return top
#
#
# # ----------------------------------------------------------------------
# # 히트맵 (vectorbt 없이 직접 만든다 — D-012)
# # ----------------------------------------------------------------------
# def to_heatmap_html(
#     result: SweepResult,
#     x_param: str,
#     y_param: str,
#     metric: str = "total_return_pct",
# ) -> str:
#     """두 파라미터를 축으로 한 HTML 표. 값에 따라 배경색을 입힌다.
#
#     같은 `(x, y)` 칸에 여러 조합이 겹치면(다른 파라미터가 더 있는 격자) 그 중
#     **가장 좋은 값**을 보여준다. 평균을 내면 나쁜 조합이 좋은 조합을 가리고,
#     "이 칸을 고르면 이만큼 나온다"는 읽기가 성립하지 않는다.
#
#     실패했거나 해당 칸에 조합이 없으면 빈칸(`—`)이다.
#     """
#     _check_metric(metric)
#     for name in (x_param, y_param):
#         if not any(name in row.params for row in result.rows):
#             raise ConfigError(
#                 f"격자에 없는 파라미터다: {name!r}. "
#                 f"사용 가능: {sorted({k for row in result.rows for k in row.params})}"
#             )
#
#     xs = _axis_values(result, x_param)
#     ys = _axis_values(result, y_param)
#
#     cells: dict[tuple[str, str], float] = {}
#     for row in result.rows:
#         if not row.ok:
#             continue
#         key = (_key(row.params.get(x_param)), _key(row.params.get(y_param)))
#         value = metric_value(row, metric)
#         if key not in cells or value > cells[key]:
#             cells[key] = value
#
#     values = list(cells.values())
#     lo = min(values) if values else 0.0
#     hi = max(values) if values else 0.0
#
#     head = "".join(f"<th>{html.escape(x)}</th>" for x in xs)
#     body: list[str] = []
#     for y in ys:
#         row_cells: list[str] = []
#         for x in xs:
#             cell = cells.get((x, y))
#             if cell is None:
#                 row_cells.append('<td class="empty">&mdash;</td>')
#             else:
#                 style = f' style="background:{_shade(cell, lo, hi)}"'
#                 row_cells.append(f"<td{style}>{cell:.2f}</td>")
#         body.append(f"<tr><th>{html.escape(y)}</th>{''.join(row_cells)}</tr>")
#
#     title = (
#         f"{html.escape(metric)} — x={html.escape(x_param)}, y={html.escape(y_param)}"
#         f"{f' ({html.escape(result.symbol)})' if result.symbol else ''}"
#     )
#     return (
#         '<div class="qus-heatmap">'
#         f"<h3>{title}</h3>"
#         '<table border="1" cellspacing="0" cellpadding="6">'
#         f"<thead><tr><th>{html.escape(y_param)} \\ {html.escape(x_param)}</th>{head}</tr></thead>"
#         f"<tbody>{''.join(body)}</tbody>"
#         "</table></div>"
#     )
#
#
# # ----------------------------------------------------------------------
# # walk-forward 스윕 (D-013)
# # ----------------------------------------------------------------------
# def embargo_for(strategy: Strategy, tf: Timeframe) -> timedelta:
#     """전략의 워밍업 길이를 시간으로. walk-forward embargo 에 그대로 넣는다.
#
#     D-013: 훈련 끝과 검증 시작이 맞닿아 있으면 검증 첫 봉의 지표가 훈련 구간
#     데이터로 계산된다. 겹치는 것은 아니지만 정보가 새는 것은 맞다. 워밍업만큼을
#     비우면 검증 구간의 신호는 검증 구간 데이터만으로 만들어진다.
#
#     `calendar` 를 준 `split()` 은 `timedelta` 를 **거래일 개수**로 읽으므로
#     일봉에서는 이 값이 그대로 "워밍업 봉 수"가 된다.
#     """
#     return timedelta(seconds=tf.seconds()) * strategy.warmup_bars
#
#
# def run_walk_forward_sweep(
#     bars: Sequence[Bar],
#     params: Mapping[str, Sequence[object]],
#     *,
#     start: datetime,
#     end: datetime,
#     train: timedelta,
#     test: timedelta,
#     step: timedelta | None = None,
#     anchored: bool = False,
#     calendar: MarketCalendar | None = None,
#     metric: str = "total_return_pct",
#     strategy_factory: StrategyFactory,
#     broker_factory: BrokerFactory,
#     indicators_factory: IndicatorFactory,
#     initial_cash: Decimal,
#     target_weight_pct: Decimal = DEFAULT_TARGET_WEIGHT_PCT,
# ) -> WalkForwardSweepResult:
#     """윈도우마다 훈련 구간에서 격자를 돌려 최적을 고르고, 그 파라미터를 검증 구간에 그대로 돌린다.
#
#     embargo 는 **격자 안에서 워밍업이 가장 긴 조합** 기준으로 잡는다 (D-013).
#     조합마다 다른 길이를 비우면 윈도우가 조합마다 달라져 비교가 성립하지 않는다.
#
#     검증 구간에는 훈련 구간 봉을 한 봉도 넣지 않는다. 그래서 검증 구간 앞쪽
#     워밍업 구간은 신호 없이 지나간다 — 그게 out-of-sample 의 대가다.
#     """
#     if not bars:
#         raise ConfigError("빈 봉 리스트로는 walk-forward 스윕을 돌릴 수 없다")
#     _check_metric(metric)  # 지표명 오타를 30분짜리 스윕이 끝난 뒤에 발견하지 않는다
#
#     combos = grid(params)
#     embargo = max(
#         (embargo_for(strategy_factory(dict(combo)), bars[0].tf) for combo in combos),
#         default=timedelta(0),
#     )
#
#     windows = split(
#         start,
#         end,
#         train=train,
#         test=test,
#         step=step,
#         anchored=anchored,
#         calendar=calendar,
#         embargo=embargo,
#     )
#
#     rows: list[WalkForwardSweepRow] = []
#     for window in windows:
#         train_bars = _slice(bars, window.train_start, window.train_end)
#         test_bars = _slice(bars, window.test_start, window.test_end)
#         if not train_bars or not test_bars:
#             rows.append(
#                 WalkForwardSweepRow(
#                     window=window,
#                     error=(
#                         f"봉이 모자라다: train={len(train_bars)} test={len(test_bars)} "
#                         f"({window.train_start.date()} ~ {window.test_end.date()})"
#                     ),
#                 )
#             )
#             continue
#
#         kwargs: dict[str, object] = {
#             "strategy_factory": strategy_factory,
#             "broker_factory": broker_factory,
#             "indicators_factory": indicators_factory,
#             "initial_cash": initial_cash,
#             "target_weight_pct": target_weight_pct,
#         }
#         train_best = best(run_sweep(train_bars, params, **kwargs), metric)  # type: ignore[arg-type]
#         if train_best is None:
#             rows.append(
#                 WalkForwardSweepRow(window=window, error="훈련 구간에서 성공한 조합이 없다")
#             )
#             continue
#
#         chosen = {key: [value] for key, value in train_best.params.items()}
#         test_rows = run_sweep(test_bars, chosen, **kwargs).rows  # type: ignore[arg-type]
#         rows.append(
#             WalkForwardSweepRow(
#                 window=window,
#                 train_best=train_best,
#                 test=test_rows[0] if test_rows else None,
#             )
#         )
#
#     log.info(
#         "walk-forward sweep done",
#         symbol=bars[0].symbol,
#         windows=len(rows),
#         metric=metric,
#         embargo_seconds=embargo.total_seconds(),
#     )
#     return WalkForwardSweepResult(rows=tuple(rows), metric=metric, embargo=embargo)
#
#
# # ----------------------------------------------------------------------
# # 내부
# # ----------------------------------------------------------------------
# def _ensure_fresh(prev: dict[str, object], label: str, made: _T) -> _T:
#     """팩토리가 **직전과 같은 인스턴스**를 돌려주면 거부한다.
#
#     싱글턴을 돌려주는 팩토리(`lambda: SHARED_BROKER`)가 가장 흔한 사고다.
#     이걸 통과시키면 두 번째 조합이 첫 번째의 현금·보유를 물려받고, 결과표는
#     터지지 않은 채 조용히 틀린다. 직전 것만 비교해도 싱글턴은 전부 잡히고,
#     모든 인스턴스를 붙들고 있지 않아도 된다(격자가 크면 메모리가 문제가 된다).
#     """
#     if prev.get(label) is made:
#         raise ConfigError(
#             f"{label} 가 같은 인스턴스를 다시 돌려줬다: {type(made).__name__}. "
#             "조합마다 새로 만들어야 한다 — 상태가 새면 결과가 조용히 틀린다"
#         )
#     prev[label] = made
#     return made
#
#
# def _slice(bars: Sequence[Bar], start: datetime, end: datetime) -> list[Bar]:
#     """반열림 `[start, end)` 구간의 봉. 경계를 포함시키면 구간이 겹친다."""
#     return [b for b in bars if start <= b.ts < end]
#
#
# def _axis_values(result: SweepResult, name: str) -> list[str]:
#     """축 값 목록. **격자 순서에서 처음 나온 순서**를 그대로 쓴다.
#
#     값을 정렬하려면 서로 비교 가능해야 하는데, 파라미터에는 int·str·Decimal 이
#     섞일 수 있다. `grid()` 가 이미 결정적 순서를 보장하므로 등장 순서로 충분하다.
#     """
#     seen: list[str] = []
#     for row in result.rows:
#         if name not in row.params:
#             continue
#         key = _key(row.params[name])
#         if key not in seen:
#             seen.append(key)
#     return seen
#
#
# def _key(value: object) -> str:
#     """축 라벨 겸 셀 키. 표시 문자열이 곧 키다 (표에 찍히는 것과 어긋나지 않는다)."""
#     return str(value)
#
#
# def _shade(value: float, lo: float, hi: float) -> str:
#     """값을 빨강(최저)~초록(최고) 배경색으로. 전부 같은 값이면 중간색."""
#     ratio = 0.5 if hi <= lo else (value - lo) / (hi - lo)
#     hue = int(120 * ratio)  # 0=red, 120=green
#     return f"hsl({hue}, 65%, 78%)"
#
#
# def _loggable(combo: Mapping[str, object]) -> str:
#     """로그용 한 줄 표현. 구조화 필드에 dict 를 그대로 넣지 않는다."""
#     return ", ".join(f"{k}={v}" for k, v in sorted(combo.items()))
