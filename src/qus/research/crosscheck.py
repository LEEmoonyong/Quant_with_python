"""[막아둠] 지표 구현 교차검증 리포트.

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
# """벤더 교차검증 — 두 벤더의 일봉 종가를 겹치는 구간에서 비교한다 (D-009 / D-011).
#
# **왜 상시 검사인가.** 깊은 과거 일봉의 1차 벤더인 yfinance 는 비공식 API 라
# 예고 없이 깨질 수 있다. 깨지는 방식이 "응답 없음"이면 어댑터가 `VendorError` 로
# 시끄럽게 실패하지만, "값이 조금 이상함"이면 아무도 모르는 채로 저장되고
# 백테스트 결과가 된다. **조용히 이상한 값이 들어오는 것이 조용히 안 들어오는
# 것보다 위험하다** (D-011). 그래서 Alpaca 와 겹치는 구간의 종가를 계속 비교한다.
#
# 구조:
#
# - `compare_closes` — **순수 함수.** 네트워크·파일 I/O 가 없고 `Bar` 리스트 두 개만
#   받는다. 검증 로직 전체가 여기 있고, 그래서 테스트가 결정적이다.
# - `run_crosscheck` — `BarVendor` 포트 두 개를 실제로 불러 위 함수에 넘기는 얇은 껍질.
#   구체 벤더 클래스를 알지 못한다.
# - `format_report` — 사람이 읽을 요약을 **반환**한다. 출력은 호출한 쪽 몫이다.
#
# 계산은 전부 `Decimal` 이다. 괴리율은 "돈이 되는 숫자"에서 직접 나오므로 중간에
# float 를 한 번이라도 거치면 경계값(정확히 0.5%)에서 판정이 흔들린다 (D-007).
# """
#
# from dataclasses import dataclass
# from datetime import date, datetime
# from decimal import Decimal
#
# import structlog
#
# from qus.core.errors import DataIntegrityError, ValidationError
# from qus.core.models import Bar, Timeframe
# from qus.core.ports import BarVendor
#
# log = structlog.get_logger(__name__)
#
# #: D-009 가 Phase 1 DoD 로 정한 허용 괴리. 기본값으로만 쓰고 강제하지는 않는다.
# DEFAULT_TOLERANCE_PCT = Decimal("0.5")
#
# #: `format_report` 가 기본으로 보여주는 최대 행 수. 나머지는 개수만 요약한다.
# _DEFAULT_MAX_ROWS = 20
#
# _HUNDRED = Decimal(100)
#
#
# @dataclass(frozen=True, slots=True)
# class CrosscheckBreach:
#     """허용치를 **초과한** 하루.
#
#     `diff_pct` 는 `a` 를 기준으로 한 백분율이다: `|close_b - close_a| / close_a * 100`.
#     `a` 를 분모로 두는 이유는 `a` 가 1차 벤더(기준)이고 `b` 가 대조군이라
#     "기준 대비 몇 % 벗어났나"가 우리가 알고 싶은 값이기 때문이다. 평균을 분모로
#     쓰면 어느 쪽이 튀었는지가 값에서 사라진다.
#     """
#
#     day: date
#     close_a: Decimal
#     close_b: Decimal
#     diff_pct: Decimal
#
#
# @dataclass(frozen=True, slots=True)
# class CrosscheckReport:
#     """교차검증 결과.
#
#     `overlap_days` 와 `compared` 는 지금 구현에서 항상 같다(겹치는 날은 전부
#     비교한다). 그래도 둘을 나눠 두는 이유는 나중에 "겹치지만 비교에서 제외한 날"
#     (예: 거래정지일)이 생겼을 때 리포트 형식을 바꾸지 않기 위해서다.
#     """
#
#     overlap_days: int
#     compared: int
#     avg_diff_pct: Decimal
#     max_diff_pct: Decimal
#     breaches: list[CrosscheckBreach]
#     only_in_a: list[date]
#     only_in_b: list[date]
#     passed: bool
#     tolerance_pct: Decimal = DEFAULT_TOLERANCE_PCT
#     # 아래 셋은 순수 계산에 쓰이지 않는 표시용 라벨이다. 그래서 기본값이 있고,
#     # `compare_closes` 를 라벨 없이 호출해도 된다.
#     symbol: str = ""
#     vendor_a: str = "a"
#     vendor_b: str = "b"
#
#
# def compare_closes(
#     a: list[Bar],
#     b: list[Bar],
#     tolerance_pct: Decimal,
#     *,
#     symbol: str = "",
#     vendor_a: str = "a",
#     vendor_b: str = "b",
# ) -> CrosscheckReport:
#     """두 벤더의 봉 리스트를 **날짜 단위로** 맞춰 종가를 비교한다.
#
#     판정 규칙:
#
#     - 비교 키는 `bar.ts.date()` (UTC 기준)다. 한쪽에만 있는 날은 비교하지 않고
#       `only_in_a` / `only_in_b` 로 분리한다. 상장 전 구간이나 무료 티어의 짧은
#       이력 때문에 한쪽만 있는 날은 **정상**이며 실패가 아니다.
#     - **경계값은 초과(`>`)만 breach 다.** 괴리율이 정확히 `tolerance_pct` 면
#       통과한다. D-009 의 문구가 "0.5% 이내로 일치한다"이므로 0.5% 는 이내에 든다.
#     - `passed` 는 breach 가 하나도 없을 때 True 다. 한쪽에만 있는 날의 존재는
#       `passed` 를 떨어뜨리지 않는다(그건 커버리지 문제이지 값의 오류가 아니다).
#     - 겹치는 날이 0 이면 평균·최대는 `Decimal(0)` 이고 `passed` 는 True 다.
#       비교할 게 없는 것과 비교해서 틀린 것은 다르다. 0 으로 나누지 않는다.
#
#     같은 날짜의 봉이 한쪽 리스트에 둘 이상 있으면 `DataIntegrityError` 다.
#     어느 쪽을 비교했는지 모르는 리포트는 없는 것보다 나쁘다. (그래서 이 함수는
#     사실상 일봉·주봉 전용이다. 장중 봉을 넣으면 여기서 걸린다.)
#     """
#     if tolerance_pct < 0:
#         raise ValidationError(f"tolerance_pct 는 0 이상이어야 한다: {tolerance_pct}")
#
#     map_a = _by_day(a, "a")
#     map_b = _by_day(b, "b")
#
#     days_a = set(map_a)
#     days_b = set(map_b)
#     overlap = sorted(days_a & days_b)
#
#     breaches: list[CrosscheckBreach] = []
#     total = Decimal(0)
#     max_diff = Decimal(0)
#
#     for day in overlap:
#         close_a = map_a[day]
#         close_b = map_b[day]
#         # Bar 의 불변식이 close > 0 을 보장하므로 여기서 0 나눗셈은 일어나지 않는다.
#         diff_pct = abs(close_b - close_a) / close_a * _HUNDRED
#         total += diff_pct
#         if diff_pct > max_diff:
#             max_diff = diff_pct
#         if diff_pct > tolerance_pct:
#             breaches.append(
#                 CrosscheckBreach(
#                     day=day,
#                     close_a=close_a,
#                     close_b=close_b,
#                     diff_pct=diff_pct,
#                 )
#             )
#
#     compared = len(overlap)
#     avg_diff = total / compared if compared else Decimal(0)
#
#     report = CrosscheckReport(
#         overlap_days=compared,
#         compared=compared,
#         avg_diff_pct=avg_diff,
#         max_diff_pct=max_diff,
#         breaches=breaches,
#         only_in_a=sorted(days_a - days_b),
#         only_in_b=sorted(days_b - days_a),
#         passed=not breaches,
#         tolerance_pct=tolerance_pct,
#         symbol=symbol,
#         vendor_a=vendor_a,
#         vendor_b=vendor_b,
#     )
#
#     log.debug(
#         "crosscheck compared",
#         symbol=symbol,
#         vendor_a=vendor_a,
#         vendor_b=vendor_b,
#         compared=compared,
#         breaches=len(breaches),
#         max_diff_pct=str(max_diff),
#         passed=report.passed,
#     )
#     return report
#
#
# async def run_crosscheck(
#     vendor_a: BarVendor,
#     vendor_b: BarVendor,
#     symbol: str,
#     tf: Timeframe,
#     start: datetime,
#     end: datetime,
#     tolerance_pct: Decimal = DEFAULT_TOLERANCE_PCT,
# ) -> CrosscheckReport:
#     """두 벤더에서 같은 구간을 받아 `compare_closes` 에 넘긴다.
#
#     포트(`BarVendor`)만 받는다. 어느 벤더인지는 이 함수의 관심사가 아니다.
#     두 벤더의 이력 길이가 다른 것은 정상이므로(Alpaca 무료 티어는 2020-07 부터,
#     D-011) 겹치지 않는 구간은 `only_in_*` 로 남을 뿐 오류가 아니다.
#
#     조회는 일부러 순차다. 두 벤더 모두 레이트리밋이 있고, 교차검증은 지연에
#     민감한 작업이 아니다.
#     """
#     bars_a = await vendor_a.fetch(symbol, tf, start, end)
#     bars_b = await vendor_b.fetch(symbol, tf, start, end)
#
#     report = compare_closes(
#         bars_a,
#         bars_b,
#         tolerance_pct,
#         symbol=symbol,
#         vendor_a=vendor_a.name,
#         vendor_b=vendor_b.name,
#     )
#
#     log.info(
#         "crosscheck done",
#         symbol=symbol,
#         timeframe=tf.value,
#         vendor_a=vendor_a.name,
#         vendor_b=vendor_b.name,
#         bars_a=len(bars_a),
#         bars_b=len(bars_b),
#         compared=report.compared,
#         breaches=len(report.breaches),
#         passed=report.passed,
#     )
#     return report
#
#
# def format_report(report: CrosscheckReport, max_rows: int = _DEFAULT_MAX_ROWS) -> str:
#     """사람이 읽을 요약을 **반환**한다. 출력·로깅은 호출한 쪽이 한다 (print 금지).
#
#     breach 가 수백 건이면 로그가 통째로 묻히므로 `max_rows` 까지만 나열하고
#     나머지는 개수로 접는다.
#     """
#     header = f"crosscheck {report.vendor_a} vs {report.vendor_b}"
#     if report.symbol:
#         header = f"{header} [{report.symbol}]"
#     verdict = "PASS" if report.passed else "FAIL"
#
#     lines = [
#         f"{header}: {verdict}",
#         f"  tolerance   : {_pct(report.tolerance_pct)}",
#         f"  overlap     : {report.overlap_days} day(s), compared {report.compared}",
#         f"  avg diff    : {_pct(report.avg_diff_pct)}",
#         f"  max diff    : {_pct(report.max_diff_pct)}",
#         f"  breaches    : {len(report.breaches)}",
#     ]
#
#     for breach in report.breaches[:max_rows]:
#         lines.append(
#             f"    {breach.day.isoformat()}  "
#             f"{report.vendor_a}={breach.close_a}  "
#             f"{report.vendor_b}={breach.close_b}  "
#             f"diff={_pct(breach.diff_pct)}"
#         )
#     hidden = len(report.breaches) - max_rows
#     if hidden > 0:
#         lines.append(f"    ... {hidden} more")
#
#     lines.append(f"  only_in_a   : {_days(report.only_in_a, max_rows)}")
#     lines.append(f"  only_in_b   : {_days(report.only_in_b, max_rows)}")
#     return "\n".join(lines)
#
#
# # ----------------------------------------------------------------------
# # 내부
# # ----------------------------------------------------------------------
# def _by_day(bars: list[Bar], label: str) -> dict[date, Decimal]:
#     """`{UTC 날짜: 종가}`. 같은 날짜가 두 번 나오면 실패한다."""
#     out: dict[date, Decimal] = {}
#     for bar in bars:
#         day = bar.ts.date()
#         if day in out:
#             raise DataIntegrityError(
#                 f"crosscheck side {label!r} has more than one bar on {day.isoformat()} "
#                 f"({bar.symbol} {bar.tf.value}); daily bars must be unique per day"
#             )
#         out[day] = bar.close
#     return out
#
#
# def _pct(value: Decimal) -> str:
#     """백분율 표기. 소수 4자리면 0.0335% 같은 실측값을 잃지 않는다."""
#     return f"{value:.4f}%"
#
#
# def _days(days: list[date], max_rows: int) -> str:
#     if not days:
#         return "none"
#     shown = ", ".join(d.isoformat() for d in days[:max_rows])
#     hidden = len(days) - max_rows
#     return f"{len(days)} ({shown}, ... {hidden} more)" if hidden > 0 else f"{len(days)} ({shown})"
#
#
# __all__ = [
#     "DEFAULT_TOLERANCE_PCT",
#     "CrosscheckBreach",
#     "CrosscheckReport",
#     "compare_closes",
#     "format_report",
#     "run_crosscheck",
# ]
