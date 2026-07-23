"""`DuckDBBarRepository` 단위 테스트.

네트워크를 쓰지 않고 `tmp_path` 아래 임시 Parquet 트리만 만든다.
가장 중요한 검증은 **Decimal 정밀도가 Parquet 왕복 뒤에도 살아있는지**다.
여기서 float 로 새면 주문 금액 계산까지 오차가 흘러간다 (CLAUDE.md 규칙 4).
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from qus.adapters.store.duckdb_repo import DuckDBBarRepository
from qus.adapters.store.gaps import Gap
from qus.core.errors import DataError, DataIntegrityError
from qus.core.models import Bar, Timeframe


def make_bar(
    ts: datetime,
    symbol: str = "AAPL",
    tf: Timeframe = Timeframe.D1,
    close: str = "190.10",
    is_final: bool = True,
) -> Bar:
    last = Decimal(close)
    return Bar(
        symbol=symbol,
        ts=ts,
        tf=tf,
        open=last,
        high=last + Decimal("1.40"),
        low=last - Decimal("1.85"),
        close=last,
        volume=Decimal("12345678"),
        is_final=is_final,
    )


@pytest.fixture
def repo(tmp_path):
    r = DuckDBBarRepository(tmp_path / "parquet")
    yield r
    r.close()


D0 = datetime(2024, 1, 2, tzinfo=UTC)


# ----------------------------------------------------------------------
# 저장 → 로드 왕복
# ----------------------------------------------------------------------
def test_roundtrip_preserves_decimal_precision(repo):
    bar = make_bar(D0, close="190.10")
    assert repo.upsert([bar], source="stooq") == 1

    loaded = repo.load("AAPL", Timeframe.D1, D0, D0 + timedelta(days=1))
    assert len(loaded) == 1
    got = loaded[0]

    assert got.close == Decimal("190.10")
    assert isinstance(got.close, Decimal)
    # 스케일까지 보존되어야 한다. "190.1" 로 돌아오면 자릿수 정보가 사라진 것이다.
    assert str(got.close) == "190.10"
    assert got == bar


def test_roundtrip_preserves_long_fractional_prices(repo):
    """분할 재조정된 수정주가는 소수 자릿수가 길어질 수 있다."""
    bar = Bar(
        symbol="AAPL",
        ts=D0,
        tf=Timeframe.D1,
        open=Decimal("0.123456789012345678"),
        high=Decimal("0.123456789012345679"),
        low=Decimal("0.123456789012345677"),
        close=Decimal("0.123456789012345678"),
        volume=Decimal("1"),
    )
    repo.upsert([bar], source="stooq")
    (got,) = repo.load("AAPL", Timeframe.D1, D0, D0 + timedelta(days=1))
    assert got.close == Decimal("0.123456789012345678")


def test_load_returns_ascending_ts(repo):
    days = [D0 + timedelta(days=i) for i in range(5)]
    repo.upsert([make_bar(ts) for ts in reversed(days)], source="stooq")

    loaded = repo.load("AAPL", Timeframe.D1, D0, D0 + timedelta(days=10))
    assert [b.ts for b in loaded] == days
    assert all(b.ts.tzinfo is not None for b in loaded)
    assert all(b.ts.utcoffset() == timedelta(0) for b in loaded)


def test_load_empty_repository_returns_empty_list(repo):
    assert repo.load("AAPL", Timeframe.D1, D0, D0 + timedelta(days=30)) == []


# ----------------------------------------------------------------------
# upsert 덮어쓰기
# ----------------------------------------------------------------------
def test_upsert_same_ts_overwrites_and_keeps_count(repo):
    repo.upsert([make_bar(D0, close="190.10")], source="stooq")
    repo.upsert([make_bar(D0, close="191.25")], source="alpaca")

    loaded = repo.load("AAPL", Timeframe.D1, D0, D0 + timedelta(days=1))
    assert len(loaded) == 1
    assert loaded[0].close == Decimal("191.25")
    assert repo.source_of("AAPL", Timeframe.D1, D0) == "alpaca"


def test_upsert_returns_number_of_stored_bars(repo):
    bars = [make_bar(D0 + timedelta(days=i)) for i in range(3)]
    assert repo.upsert(bars, source="stooq") == 3
    # 같은 봉을 다시 넣어도 저장 개수는 3 이고 파일의 봉 수도 3 이다.
    assert repo.upsert(bars, source="stooq") == 3
    assert len(repo.load("AAPL", Timeframe.D1, D0, D0 + timedelta(days=10))) == 3


def test_upsert_empty_iterable_is_noop(repo):
    assert repo.upsert([], source="stooq") == 0
    assert repo.last_ts("AAPL", Timeframe.D1) is None


def test_upsert_rejects_unfinished_bar(repo):
    with pytest.raises(DataIntegrityError):
        repo.upsert([make_bar(D0, is_final=False)], source="stooq")


def test_upsert_rejects_blank_source(repo):
    with pytest.raises(DataError):
        repo.upsert([make_bar(D0)], source="  ")


# ----------------------------------------------------------------------
# 구간 경계 [start, end)
# ----------------------------------------------------------------------
def test_load_range_is_half_open(repo):
    days = [D0 + timedelta(days=i) for i in range(4)]
    repo.upsert([make_bar(ts) for ts in days], source="stooq")

    loaded = repo.load("AAPL", Timeframe.D1, days[1], days[3])
    assert [b.ts for b in loaded] == [days[1], days[2]]


def test_load_rejects_naive_datetime(repo):
    with pytest.raises(Exception):  # noqa: B017 - NaiveDatetimeError 는 ValidationError 하위
        repo.load("AAPL", Timeframe.D1, datetime(2024, 1, 1), D0)  # noqa: DTZ001


# ----------------------------------------------------------------------
# 연도 분할
# ----------------------------------------------------------------------
def test_bars_spanning_years_are_split_into_two_files(tmp_path, repo):
    dec = datetime(2023, 12, 29, tzinfo=UTC)
    jan = datetime(2024, 1, 3, tzinfo=UTC)
    repo.upsert([make_bar(dec), make_bar(jan)], source="stooq")

    files = sorted(p.name for p in (tmp_path / "parquet" / "AAPL" / "1d").glob("*.parquet"))
    assert files == ["2023.parquet", "2024.parquet"]

    loaded = repo.load("AAPL", Timeframe.D1, dec, jan + timedelta(days=1))
    assert [b.ts for b in loaded] == [dec, jan]


def test_load_across_years(repo):
    days = [datetime(2022, 6, 1, tzinfo=UTC) + timedelta(days=200 * i) for i in range(4)]
    repo.upsert([make_bar(ts) for ts in days], source="stooq")
    loaded = repo.load("AAPL", Timeframe.D1, days[0], days[-1] + timedelta(days=1))
    assert [b.ts for b in loaded] == days


# ----------------------------------------------------------------------
# last_ts
# ----------------------------------------------------------------------
def test_last_ts_returns_none_on_empty_repository(repo):
    assert repo.last_ts("AAPL", Timeframe.D1) is None


def test_last_ts_returns_latest_bar(repo):
    days = [D0 + timedelta(days=i) for i in range(3)]
    repo.upsert([make_bar(ts) for ts in days], source="stooq")
    assert repo.last_ts("AAPL", Timeframe.D1) == days[-1]


def test_last_ts_spans_years(repo):
    old = datetime(2020, 5, 1, tzinfo=UTC)
    new = datetime(2024, 5, 1, tzinfo=UTC)
    repo.upsert([make_bar(new), make_bar(old)], source="stooq")
    assert repo.last_ts("AAPL", Timeframe.D1) == new


def test_last_ts_is_per_symbol_and_timeframe(repo):
    repo.upsert([make_bar(D0, symbol="AAPL", tf=Timeframe.D1)], source="stooq")
    assert repo.last_ts("MSFT", Timeframe.D1) is None
    assert repo.last_ts("AAPL", Timeframe.M5) is None


# ----------------------------------------------------------------------
# 격리: 심볼 / 타임프레임
# ----------------------------------------------------------------------
def test_symbols_do_not_mix(repo):
    repo.upsert([make_bar(D0, symbol="AAPL", close="190.10")], source="stooq")
    repo.upsert([make_bar(D0, symbol="MSFT", close="410.55")], source="stooq")

    (aapl,) = repo.load("AAPL", Timeframe.D1, D0, D0 + timedelta(days=1))
    (msft,) = repo.load("MSFT", Timeframe.D1, D0, D0 + timedelta(days=1))
    assert aapl.close == Decimal("190.10")
    assert msft.close == Decimal("410.55")
    assert aapl.symbol == "AAPL"
    assert msft.symbol == "MSFT"


def test_timeframes_do_not_mix(repo):
    repo.upsert([make_bar(D0, tf=Timeframe.D1, close="190.10")], source="stooq")
    repo.upsert([make_bar(D0, tf=Timeframe.M5, close="188.80")], source="alpaca")

    (daily,) = repo.load("AAPL", Timeframe.D1, D0, D0 + timedelta(days=1))
    (five,) = repo.load("AAPL", Timeframe.M5, D0, D0 + timedelta(days=1))
    assert daily.close == Decimal("190.10")
    assert daily.tf is Timeframe.D1
    assert five.close == Decimal("188.80")
    assert five.tf is Timeframe.M5


def test_symbol_lookup_is_case_insensitive(repo):
    repo.upsert([make_bar(D0, symbol="AAPL")], source="stooq")
    assert len(repo.load("aapl", Timeframe.D1, D0, D0 + timedelta(days=1))) == 1
    assert repo.last_ts("aapl", Timeframe.D1) == D0


def test_symbol_with_path_separator_is_rejected(repo):
    with pytest.raises(DataError):
        repo.load("../etc", Timeframe.D1, D0, D0 + timedelta(days=1))


# ----------------------------------------------------------------------
# source / ingested_at
# ----------------------------------------------------------------------
def test_source_is_persisted_per_upsert_call(repo):
    repo.upsert([make_bar(D0)], source="stooq")
    repo.upsert([make_bar(D0 + timedelta(days=1))], source="alpaca")

    assert repo.source_of("AAPL", Timeframe.D1, D0) == "stooq"
    assert repo.source_of("AAPL", Timeframe.D1, D0 + timedelta(days=1)) == "alpaca"
    assert repo.source_of("AAPL", Timeframe.D1, D0 + timedelta(days=9)) is None


def test_ingested_at_is_recorded_in_utc_by_the_store(repo):
    before = datetime.now(UTC)
    repo.upsert([make_bar(D0)], source="stooq")
    after = datetime.now(UTC)

    ingested = repo.ingested_at_of("AAPL", Timeframe.D1, D0)
    assert ingested is not None
    assert ingested.utcoffset() == timedelta(0)
    assert before <= ingested <= after


def test_reupsert_updates_ingested_at(repo):
    repo.upsert([make_bar(D0)], source="stooq")
    first = repo.ingested_at_of("AAPL", Timeframe.D1, D0)
    repo.upsert([make_bar(D0, close="191.00")], source="alpaca")
    second = repo.ingested_at_of("AAPL", Timeframe.D1, D0)
    assert first is not None and second is not None
    assert second >= first


def test_parquet_schema_matches_spec(tmp_path, repo):
    import pyarrow.parquet as pq

    repo.upsert([make_bar(D0)], source="stooq")
    table = pq.read_table(tmp_path / "parquet" / "AAPL" / "1d" / "2024.parquet")
    assert table.column_names == [
        "ts",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "adj_close",
        "source",
        "ingested_at",
    ]


# ----------------------------------------------------------------------
# 무결성
# ----------------------------------------------------------------------
def test_stored_file_is_sorted_by_ts(tmp_path, repo):
    import pyarrow.parquet as pq

    days = [D0 + timedelta(days=i) for i in range(5)]
    repo.upsert([make_bar(ts) for ts in reversed(days)], source="stooq")

    table = pq.read_table(tmp_path / "parquet" / "AAPL" / "1d" / "2024.parquet")
    stored = table.column("ts").to_pylist()
    assert stored == sorted(stored)
    assert len(set(stored)) == len(stored)


def test_duplicate_ts_within_one_batch_keeps_last(repo):
    repo.upsert(
        [make_bar(D0, close="190.10"), make_bar(D0, close="192.30")],
        source="stooq",
    )
    (got,) = repo.load("AAPL", Timeframe.D1, D0, D0 + timedelta(days=1))
    assert got.close == Decimal("192.30")


def test_upsert_accepts_mixed_symbols_and_timeframes(repo):
    repo.upsert(
        [
            make_bar(D0, symbol="AAPL", tf=Timeframe.D1),
            make_bar(D0, symbol="MSFT", tf=Timeframe.D1),
            make_bar(D0, symbol="AAPL", tf=Timeframe.M5),
        ],
        source="stooq",
    )
    assert repo.last_ts("AAPL", Timeframe.D1) == D0
    assert repo.last_ts("MSFT", Timeframe.D1) == D0
    assert repo.last_ts("AAPL", Timeframe.M5) == D0


def test_corrupt_parquet_raises_data_error(tmp_path, repo):
    repo.upsert([make_bar(D0)], source="stooq")
    (tmp_path / "parquet" / "AAPL" / "1d" / "2024.parquet").write_bytes(b"not parquet")
    with pytest.raises(DataError):
        repo.load("AAPL", Timeframe.D1, D0, D0 + timedelta(days=1))


# ----------------------------------------------------------------------
# 무결성 검증 — verify_integrity
# ----------------------------------------------------------------------
def test_verify_integrity_counts_stored_bars(repo):
    days = [D0 + timedelta(days=i) for i in range(4)]
    repo.upsert([make_bar(ts) for ts in days], source="stooq")
    assert repo.verify_integrity("AAPL", Timeframe.D1) == 4


def test_verify_integrity_detects_duplicate_ts_in_file(tmp_path, repo):
    """외부에서 쓴 파일에 중복 ts 가 있으면 조용히 통과시키지 않는다."""
    import pyarrow.parquet as pq

    repo.upsert([make_bar(D0)], source="stooq")
    path = tmp_path / "parquet" / "AAPL" / "1d" / "2024.parquet"
    table = pq.read_table(path)
    pq.write_table(pa_concat(table), path)

    with pytest.raises(DataIntegrityError):
        repo.verify_integrity("AAPL", Timeframe.D1)


def test_verify_integrity_detects_descending_ts(tmp_path, repo):
    import pyarrow.parquet as pq

    days = [D0 + timedelta(days=i) for i in range(3)]
    repo.upsert([make_bar(ts) for ts in days], source="stooq")
    path = tmp_path / "parquet" / "AAPL" / "1d" / "2024.parquet"
    table = pq.read_table(path)
    reversed_table = table.take(list(reversed(range(table.num_rows))))
    pq.write_table(reversed_table, path)

    with pytest.raises(DataIntegrityError):
        repo.verify_integrity("AAPL", Timeframe.D1)


def pa_concat(table):
    """같은 테이블을 두 번 이어 붙여 중복 ts 를 만든다."""
    import pyarrow as pa

    return pa.concat_tables([table, table])


# ----------------------------------------------------------------------
# 결측 봉 탐지 (gaps)
# ----------------------------------------------------------------------
# 2024-01-02(화) ~ 2024-01-08(월). 1/6·1/7 은 주말이라 거래일이 아니다.
JAN = {d: datetime(2024, 1, d, tzinfo=UTC) for d in range(2, 12)}


@pytest.fixture
def repo_with_calendar(tmp_path):
    from tests.fakes.fixed_calendar import FixedCalendar

    r = DuckDBBarRepository(tmp_path / "parquet", calendar=FixedCalendar())
    yield r
    r.close()


def test_missing_trading_day_is_detected_as_gap(repo_with_calendar):
    repo = repo_with_calendar
    repo.upsert([make_bar(JAN[2]), make_bar(JAN[3]), make_bar(JAN[5])], source="stooq")

    gaps = repo.detect_gaps("AAPL", Timeframe.D1, JAN[2], JAN[8])
    assert [g.missing_ts for g in gaps] == [JAN[4]]
    assert gaps[0].symbol == "AAPL"
    assert gaps[0].tf is Timeframe.D1
    assert gaps[0].reason == "no_bar"
    assert gaps[0].detected_at.utcoffset() == timedelta(0)


def test_holidays_and_weekends_are_not_gaps(tmp_path):
    """주말(1/6·1/7)과 휴장일(1/4)에 봉이 없는 것은 결측이 아니다."""
    from tests.fakes.fixed_calendar import FixedCalendar

    repo = DuckDBBarRepository(
        tmp_path / "parquet",
        calendar=FixedCalendar(holidays=frozenset({JAN[4].date()})),
    )
    try:
        repo.upsert([make_bar(JAN[2]), make_bar(JAN[3]), make_bar(JAN[5])], source="stooq")
        assert repo.detect_gaps("AAPL", Timeframe.D1, JAN[2], JAN[9]) == []
    finally:
        repo.close()


def test_detect_gaps_ignores_range_outside_stored_coverage(repo_with_calendar):
    """상장 전·미수집 구간은 결측이 아니다. 저장된 첫 봉~마지막 봉 사이만 본다."""
    repo = repo_with_calendar
    repo.upsert([make_bar(JAN[3]), make_bar(JAN[5])], source="stooq")

    gaps = repo.detect_gaps("AAPL", Timeframe.D1, datetime(2023, 1, 1, tzinfo=UTC), JAN[11])
    assert [g.missing_ts for g in gaps] == [JAN[4]]


def test_detect_gaps_without_calendar_returns_empty(repo):
    repo.upsert([make_bar(JAN[2]), make_bar(JAN[5])], source="stooq")
    assert repo.detect_gaps("AAPL", Timeframe.D1, JAN[2], JAN[6]) == []


def test_detect_gaps_on_empty_repository_returns_empty(repo_with_calendar):
    assert repo_with_calendar.detect_gaps("AAPL", Timeframe.D1, JAN[2], JAN[9]) == []


def test_detect_gaps_finds_intraday_slots(repo_with_calendar):
    """장중 봉은 세션 안의 봉 격자와 비교한다 (13:30~20:00 UTC)."""
    repo = repo_with_calendar
    session = datetime(2024, 1, 2, 13, 30, tzinfo=UTC)
    kept = [session, session + timedelta(minutes=5), session + timedelta(minutes=15)]
    repo.upsert([make_bar(ts, tf=Timeframe.M5) for ts in kept], source="alpaca")

    gaps = repo.detect_gaps("AAPL", Timeframe.M5, session, session + timedelta(minutes=20))
    assert [g.missing_ts for g in gaps] == [session + timedelta(minutes=10)]


def test_detect_gaps_does_not_fill_anything(repo_with_calendar):
    """탐지는 저장소를 건드리지 않는다. 결측이 봉으로 채워지면 안 된다."""
    repo = repo_with_calendar
    repo.upsert([make_bar(JAN[2]), make_bar(JAN[5])], source="stooq")
    before = repo.load("AAPL", Timeframe.D1, JAN[2], JAN[9])

    gaps = repo.detect_gaps("AAPL", Timeframe.D1, JAN[2], JAN[9])
    repo.record_gaps(gaps)

    after = repo.load("AAPL", Timeframe.D1, JAN[2], JAN[9])
    assert after == before
    assert [b.ts for b in after] == [JAN[2], JAN[5]]
    # 기록된 결측 시각은 저장된 봉에 절대 나타나지 않는다.
    assert {g.missing_ts for g in gaps}.isdisjoint({b.ts for b in after})


# ----------------------------------------------------------------------
# gaps 기록 / 조회
# ----------------------------------------------------------------------
def test_record_and_load_gaps_roundtrip(repo_with_calendar, tmp_path):
    repo = repo_with_calendar
    repo.upsert([make_bar(JAN[2]), make_bar(JAN[3]), make_bar(JAN[5])], source="stooq")

    gaps = repo.detect_gaps("AAPL", Timeframe.D1, JAN[2], JAN[8])
    assert repo.record_gaps(gaps) == 1
    assert (tmp_path / "gaps.parquet").is_file()

    loaded = repo.load_gaps("AAPL", Timeframe.D1)
    assert loaded == gaps


def test_record_gaps_is_idempotent(repo_with_calendar):
    repo = repo_with_calendar
    repo.upsert([make_bar(JAN[2]), make_bar(JAN[5])], source="stooq")
    gaps = repo.detect_gaps("AAPL", Timeframe.D1, JAN[2], JAN[6])

    repo.record_gaps(gaps)
    repo.record_gaps(gaps)
    assert len(repo.load_gaps("AAPL", Timeframe.D1)) == len(gaps)


def test_load_gaps_is_per_symbol_and_timeframe(repo_with_calendar):
    repo = repo_with_calendar
    now = datetime(2024, 6, 1, tzinfo=UTC)
    repo.record_gaps(
        [
            Gap("AAPL", Timeframe.D1, JAN[4], now),
            Gap("MSFT", Timeframe.D1, JAN[4], now),
            Gap("AAPL", Timeframe.M5, JAN[4], now),
        ]
    )
    assert [g.symbol for g in repo.load_gaps("AAPL", Timeframe.D1)] == ["AAPL"]
    assert [g.tf for g in repo.load_gaps("AAPL", Timeframe.M5)] == [Timeframe.M5]
    assert repo.load_gaps("TSLA", Timeframe.D1) == []


def test_record_empty_gap_list_is_noop(repo_with_calendar):
    assert repo_with_calendar.record_gaps([]) == 0
    assert repo_with_calendar.load_gaps("AAPL", Timeframe.D1) == []


# ----------------------------------------------------------------------
# resync_adjusted — 수정주가 재조정
# ----------------------------------------------------------------------
def make_vendor(bars, **kwargs):
    from tests.fakes.fake_vendor import FakeVendor

    return FakeVendor(bars, **kwargs)


def test_resync_adjusted_requires_a_vendor(repo):
    repo.upsert([make_bar(D0)], source="stooq")
    with pytest.raises(DataError):
        repo.resync_adjusted("AAPL")


def test_resync_adjusted_counts_changed_bars(tmp_path):
    days = [D0 + timedelta(days=i) for i in range(3)]
    vendor = make_vendor(
        [make_bar(days[0], close="95.05"), make_bar(days[1], close="96.00"), make_bar(days[2])]
    )
    repo = DuckDBBarRepository(tmp_path / "parquet", vendor=vendor)
    try:
        repo.upsert([make_bar(ts) for ts in days], source="stooq")
        # 앞의 두 봉만 값이 다르다 (2:1 분할 후 재조정된 셈).
        assert repo.resync_adjusted("AAPL") == 2
    finally:
        repo.close()


def test_resync_adjusted_returns_zero_when_nothing_changed(tmp_path):
    days = [D0 + timedelta(days=i) for i in range(3)]
    vendor = make_vendor([make_bar(ts) for ts in days])
    repo = DuckDBBarRepository(tmp_path / "parquet", vendor=vendor)
    try:
        repo.upsert([make_bar(ts) for ts in days], source="stooq")
        assert repo.resync_adjusted("AAPL") == 0
    finally:
        repo.close()


def test_resync_adjusted_writes_new_values(tmp_path):
    vendor = make_vendor([make_bar(D0, close="95.05")])
    repo = DuckDBBarRepository(tmp_path / "parquet", vendor=vendor)
    try:
        repo.upsert([make_bar(D0, close="190.10")], source="stooq")
        assert repo.resync_adjusted("AAPL") == 1

        (got,) = repo.load("AAPL", Timeframe.D1, D0, D0 + timedelta(days=1))
        assert got.close == Decimal("95.05")
        assert repo.source_of("AAPL", Timeframe.D1, D0) == "fake"
    finally:
        repo.close()


def test_resync_adjusted_fetches_full_stored_range(tmp_path):
    days = [datetime(2022, 3, 1, tzinfo=UTC), datetime(2024, 3, 1, tzinfo=UTC)]
    vendor = make_vendor([make_bar(ts) for ts in days])
    repo = DuckDBBarRepository(tmp_path / "parquet", vendor=vendor)
    try:
        repo.upsert([make_bar(ts) for ts in days], source="stooq")
        repo.resync_adjusted("AAPL")
        (_, tf, start, end) = vendor.calls[0]
        assert tf is Timeframe.D1
        assert start == days[0]
        assert end == days[-1] + timedelta(days=1)
    finally:
        repo.close()


def test_resync_adjusted_skips_unsupported_timeframe(tmp_path):
    vendor = make_vendor([make_bar(D0, close="95.05")], supported=frozenset({Timeframe.D1}))
    repo = DuckDBBarRepository(tmp_path / "parquet", vendor=vendor)
    try:
        repo.upsert([make_bar(D0, tf=Timeframe.M5)], source="alpaca")
        assert repo.resync_adjusted("AAPL") == 0
        assert vendor.calls == []
    finally:
        repo.close()


def test_resync_adjusted_on_empty_repository_returns_zero(tmp_path):
    vendor = make_vendor([])
    repo = DuckDBBarRepository(tmp_path / "parquet", vendor=vendor)
    try:
        assert repo.resync_adjusted("AAPL") == 0
    finally:
        repo.close()


def test_resync_adjusted_keeps_bars_the_vendor_no_longer_returns(tmp_path):
    """벤더가 안 주는 봉을 지우지 않는다. 조용한 데이터 삭제가 더 비싸다."""
    days = [D0 + timedelta(days=i) for i in range(2)]
    vendor = make_vendor([make_bar(days[1], close="95.05")])
    repo = DuckDBBarRepository(tmp_path / "parquet", vendor=vendor)
    try:
        repo.upsert([make_bar(ts) for ts in days], source="stooq")
        assert repo.resync_adjusted("AAPL") == 1
        assert [b.ts for b in repo.load("AAPL", Timeframe.D1, days[0], D0 + timedelta(days=5))] == (
            days
        )
    finally:
        repo.close()


def test_resync_adjusted_accepts_vendor_as_argument(tmp_path):
    repo = DuckDBBarRepository(tmp_path / "parquet")
    try:
        repo.upsert([make_bar(D0, close="190.10")], source="stooq")
        assert repo.resync_adjusted("AAPL", vendor=make_vendor([make_bar(D0, close="95.05")])) == 1
    finally:
        repo.close()


# ----------------------------------------------------------------------
# 포트 만족
# ----------------------------------------------------------------------
def test_satisfies_bar_repository_protocol(repo):
    from qus.core.ports import BarRepository

    assert isinstance(repo, BarRepository)
