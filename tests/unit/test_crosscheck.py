"""[막아둠] 지표 교차검증 리포트 테스트.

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
# """벤더 교차검증 모듈 테스트 (D-011).
#
# **네트워크를 쓰지 않는다.** `compare_closes` 는 순수 함수라 `Bar` 를 직접 만들어
# 넣으면 되고, `run_crosscheck` 는 가짜 `BarVendor` 두 개로 검증한다.
# """
#
# from datetime import UTC, date, datetime
# from decimal import Decimal
#
# import pytest
#
# from qus.core.errors import DataIntegrityError, ValidationError
# from qus.core.models import Bar, Timeframe
# from qus.research.crosscheck import (
#     CrosscheckBreach,
#     CrosscheckReport,
#     compare_closes,
#     format_report,
#     run_crosscheck,
# )
#
#
# def utc(y: int, m: int, d: int) -> datetime:
#     return datetime(y, m, d, tzinfo=UTC)
#
#
# def bar(day: int, close: str, *, symbol: str = "AAPL", month: int = 1, year: int = 2026) -> Bar:
#     """종가만 다른 봉. OHLC 불변식을 만족하도록 low/high 를 넉넉히 잡는다."""
#     c = Decimal(close)
#     return Bar(
#         symbol=symbol,
#         ts=utc(year, month, day),
#         tf=Timeframe.D1,
#         open=c,
#         high=c * Decimal("2"),
#         low=c / Decimal("2"),
#         close=c,
#         volume=Decimal("1000"),
#     )
#
#
# class FakeVendor:
#     """`BarVendor` 포트를 만족하는 가짜. 네트워크를 쓰지 않는다."""
#
#     def __init__(self, name: str, bars: list[Bar]) -> None:
#         self._name = name
#         self._bars = bars
#         self.calls: list[tuple[str, Timeframe, datetime, datetime]] = []
#
#     @property
#     def name(self) -> str:
#         return self._name
#
#     def supports(self, tf: Timeframe) -> bool:
#         return tf is Timeframe.D1
#
#     async def fetch(self, symbol: str, tf: Timeframe, start: datetime, end: datetime) -> list[Bar]:
#         self.calls.append((symbol, tf, start, end))
#         return [b for b in self._bars if start <= b.ts < end]
#
#
# # ----------------------------------------------------------------------
# # compare_closes — 기본
# # ----------------------------------------------------------------------
# def test_identical_lists_have_zero_divergence():
#     bars = [bar(5, "100"), bar(6, "101.5"), bar(7, "99.25")]
#
#     report = compare_closes(bars, list(bars), Decimal("0.5"))
#
#     assert report.overlap_days == 3
#     assert report.compared == 3
#     assert report.avg_diff_pct == Decimal(0)
#     assert report.max_diff_pct == Decimal(0)
#     assert report.breaches == []
#     assert report.only_in_a == []
#     assert report.only_in_b == []
#     assert report.passed is True
#
#
# def test_single_breach_reports_exact_day_and_values():
#     a = [bar(5, "100"), bar(6, "200")]
#     b = [bar(5, "100"), bar(6, "202")]  # 1% 차이
#
#     report = compare_closes(a, b, Decimal("0.5"))
#
#     assert report.passed is False
#     assert report.compared == 2
#     assert len(report.breaches) == 1
#     breach = report.breaches[0]
#     assert breach.day == date(2026, 1, 6)
#     assert breach.close_a == Decimal("200")
#     assert breach.close_b == Decimal("202")
#     assert breach.diff_pct == Decimal("1")
#     assert report.max_diff_pct == Decimal("1")
#     # (0% + 1%) / 2
#     assert report.avg_diff_pct == Decimal("0.5")
#
#
# def test_breaches_are_sorted_by_day():
#     a = [bar(5, "100"), bar(6, "100"), bar(7, "100")]
#     b = [bar(5, "110"), bar(6, "100"), bar(7, "120")]
#
#     report = compare_closes(a, b, Decimal("1"))
#
#     assert [x.day for x in report.breaches] == [date(2026, 1, 5), date(2026, 1, 7)]
#
#
# # ----------------------------------------------------------------------
# # compare_closes — 경계값
# # ----------------------------------------------------------------------
# def test_exactly_at_tolerance_is_not_a_breach():
#     """경계값 규칙: **초과(>)만 breach 다.** 정확히 tolerance 면 통과한다."""
#     a = [bar(5, "100")]
#     b = [bar(5, "100.5")]  # 정확히 0.5%
#
#     report = compare_closes(a, b, Decimal("0.5"))
#
#     assert report.max_diff_pct == Decimal("0.5")
#     assert report.breaches == []
#     assert report.passed is True
#
#
# def test_just_above_tolerance_is_a_breach():
#     a = [bar(5, "100")]
#     b = [bar(5, "100.501")]
#
#     report = compare_closes(a, b, Decimal("0.5"))
#
#     assert report.breaches[0].diff_pct == Decimal("0.501")
#     assert report.passed is False
#
#
# def test_zero_tolerance_flags_any_difference():
#     a = [bar(5, "100")]
#     b = [bar(5, "100.01")]
#
#     report = compare_closes(a, b, Decimal(0))
#
#     assert report.passed is False
#     assert len(report.breaches) == 1
#
#
# def test_divergence_is_absolute_so_direction_does_not_matter():
#     """b 가 더 낮아도 괴리율은 양수다."""
#     report = compare_closes([bar(5, "100")], [bar(5, "99")], Decimal("0.5"))
#
#     assert report.max_diff_pct == Decimal("1")
#     assert report.breaches[0].diff_pct == Decimal("1")
#
#
# def test_negative_tolerance_is_rejected():
#     with pytest.raises(ValidationError):
#         compare_closes([bar(5, "100")], [bar(5, "100")], Decimal("-0.1"))
#
#
# # ----------------------------------------------------------------------
# # compare_closes — 한쪽에만 있는 날
# # ----------------------------------------------------------------------
# def test_days_present_in_only_one_vendor_are_excluded_from_comparison():
#     a = [bar(5, "100"), bar(6, "100"), bar(8, "100")]
#     b = [bar(6, "100"), bar(7, "100"), bar(8, "100")]
#
#     report = compare_closes(a, b, Decimal("0.5"))
#
#     assert report.overlap_days == 2
#     assert report.compared == 2
#     assert report.only_in_a == [date(2026, 1, 5)]
#     assert report.only_in_b == [date(2026, 1, 7)]
#     assert report.passed is True
#
#
# def test_only_in_lists_are_sorted():
#     a = [bar(9, "100"), bar(5, "100"), bar(7, "100")]
#     b = [bar(6, "100")]
#
#     report = compare_closes(a, b, Decimal("0.5"))
#
#     assert report.only_in_a == [date(2026, 1, 5), date(2026, 1, 7), date(2026, 1, 9)]
#     assert report.only_in_b == [date(2026, 1, 6)]
#
#
# def test_no_overlap_does_not_divide_by_zero():
#     a = [bar(5, "100")]
#     b = [bar(6, "100")]
#
#     report = compare_closes(a, b, Decimal("0.5"))
#
#     assert report.overlap_days == 0
#     assert report.compared == 0
#     assert report.avg_diff_pct == Decimal(0)
#     assert report.max_diff_pct == Decimal(0)
#     assert report.passed is True
#
#
# def test_both_lists_empty():
#     report = compare_closes([], [], Decimal("0.5"))
#
#     assert report.overlap_days == 0
#     assert report.compared == 0
#     assert report.avg_diff_pct == Decimal(0)
#     assert report.passed is True
#
#
# def test_duplicate_day_in_one_side_is_rejected():
#     """하루에 봉이 둘이면 어느 쪽을 비교했는지 알 수 없다. 조용히 고르지 않는다."""
#     a = [bar(5, "100"), bar(5, "101")]
#
#     with pytest.raises(DataIntegrityError):
#         compare_closes(a, [bar(5, "100")], Decimal("0.5"))
#
#
# # ----------------------------------------------------------------------
# # 타입 — float 혼입 금지 (D-007)
# # ----------------------------------------------------------------------
# def test_all_numeric_outputs_are_decimal():
#     a = [bar(5, "100"), bar(6, "200"), bar(7, "300")]
#     b = [bar(5, "100.1"), bar(6, "203"), bar(7, "300")]
#
#     report = compare_closes(a, b, Decimal("0.5"))
#
#     for value in (report.avg_diff_pct, report.max_diff_pct):
#         assert isinstance(value, Decimal)
#         assert not isinstance(value, float)
#     assert report.breaches
#     for breach in report.breaches:
#         assert isinstance(breach.close_a, Decimal)
#         assert isinstance(breach.close_b, Decimal)
#         assert isinstance(breach.diff_pct, Decimal)
#     assert isinstance(report.overlap_days, int)
#     assert isinstance(report.compared, int)
#
#
# def test_average_of_repeating_decimal_stays_decimal():
#     """1/3 처럼 나누어떨어지지 않는 평균에서도 float 로 새지 않는다."""
#     a = [bar(5, "100"), bar(6, "100"), bar(7, "100")]
#     b = [bar(5, "101"), bar(6, "100"), bar(7, "100")]
#
#     report = compare_closes(a, b, Decimal("2"))
#
#     assert isinstance(report.avg_diff_pct, Decimal)
#     assert report.avg_diff_pct == Decimal(1) / Decimal(3)
#
#
# def test_report_is_frozen():
#     report = compare_closes([bar(5, "100")], [bar(5, "100")], Decimal("0.5"))
#
#     with pytest.raises(AttributeError):
#         report.passed = False  # type: ignore[misc]
#
#
# # ----------------------------------------------------------------------
# # format_report
# # ----------------------------------------------------------------------
# def test_format_report_returns_string_and_mentions_verdict():
#     report = compare_closes([bar(5, "100")], [bar(5, "100")], Decimal("0.5"))
#
#     text = format_report(report)
#
#     assert isinstance(text, str)
#     assert "PASS" in text
#     assert "1" in text  # compared
#
#
# def test_format_report_lists_breaches():
#     a = [bar(5, "100"), bar(6, "200")]
#     b = [bar(5, "100"), bar(6, "210")]
#
#     text = format_report(compare_closes(a, b, Decimal("0.5"), symbol="AAPL"))
#
#     assert "FAIL" in text
#     assert "2026-01-06" in text
#     assert "AAPL" in text
#
#
# def test_format_report_mentions_missing_days():
#     report = compare_closes([bar(5, "100")], [bar(6, "100")], Decimal("0.5"))
#
#     text = format_report(report)
#
#     assert "only_in_a" in text
#     assert "2026-01-05" in text
#     assert "2026-01-06" in text
#
#
# def test_format_report_truncates_long_breach_lists():
#     a = [bar(d, "100") for d in range(1, 30)]
#     b = [bar(d, "200") for d in range(1, 30)]
#
#     text = format_report(compare_closes(a, b, Decimal("0.5")), max_rows=5)
#
#     assert "... 24 more" in text
#
#
# # ----------------------------------------------------------------------
# # run_crosscheck — 가짜 벤더 두 개
# # ----------------------------------------------------------------------
# async def test_run_crosscheck_compares_two_vendors():
#     a_bars = [bar(5, "100"), bar(6, "200")]
#     b_bars = [bar(5, "100"), bar(6, "202")]
#     va = FakeVendor("yfinance", a_bars)
#     vb = FakeVendor("alpaca", b_bars)
#
#     report = await run_crosscheck(
#         va,
#         vb,
#         symbol="AAPL",
#         tf=Timeframe.D1,
#         start=utc(2026, 1, 1),
#         end=utc(2026, 2, 1),
#         tolerance_pct=Decimal("0.5"),
#     )
#
#     assert isinstance(report, CrosscheckReport)
#     assert report.symbol == "AAPL"
#     assert report.vendor_a == "yfinance"
#     assert report.vendor_b == "alpaca"
#     assert report.compared == 2
#     assert report.passed is False
#     assert report.breaches[0].day == date(2026, 1, 6)
#     # 두 벤더 모두 같은 구간을 요청받는다
#     assert va.calls == vb.calls == [("AAPL", Timeframe.D1, utc(2026, 1, 1), utc(2026, 2, 1))]
#
#
# async def test_run_crosscheck_handles_partial_overlap():
#     """Alpaca 무료 티어처럼 한쪽 이력이 짧아도 겹치는 구간만 비교한다 (D-011)."""
#     va = FakeVendor("yfinance", [bar(5, "100"), bar(6, "100"), bar(7, "100")])
#     vb = FakeVendor("alpaca", [bar(7, "100")])
#
#     report = await run_crosscheck(
#         va,
#         vb,
#         symbol="AAPL",
#         tf=Timeframe.D1,
#         start=utc(2026, 1, 1),
#         end=utc(2026, 2, 1),
#         tolerance_pct=Decimal("0.5"),
#     )
#
#     assert report.compared == 1
#     assert report.only_in_a == [date(2026, 1, 5), date(2026, 1, 6)]
#     assert report.only_in_b == []
#     assert report.passed is True
#
#
# async def test_run_crosscheck_with_no_data_at_all():
#     va = FakeVendor("yfinance", [])
#     vb = FakeVendor("alpaca", [])
#
#     report = await run_crosscheck(
#         va,
#         vb,
#         symbol="AAPL",
#         tf=Timeframe.D1,
#         start=utc(2026, 1, 1),
#         end=utc(2026, 2, 1),
#         tolerance_pct=Decimal("0.5"),
#     )
#
#     assert report.compared == 0
#     assert report.passed is True
#     assert isinstance(format_report(report), str)
#
#
# def test_breach_is_frozen():
#     breach = CrosscheckBreach(
#         day=date(2026, 1, 5),
#         close_a=Decimal("100"),
#         close_b=Decimal("101"),
#         diff_pct=Decimal("1"),
#     )
#
#     with pytest.raises(AttributeError):
#         breach.diff_pct = Decimal("2")  # type: ignore[misc]
