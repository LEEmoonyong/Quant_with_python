"""`BarRepository` 포트의 실구현 — Parquet 저장 + DuckDB 조회 (SPEC §4.4).

파티션은 `{parquet_root}/{SYMBOL}/{TF}/{YYYY}.parquet` 이고 컬럼은
`ts, open, high, low, close, volume, adj_close, source, ingested_at` 이다.
심볼·타임프레임을 컬럼이 아니라 **경로**에 두는 이유는, 조회가 거의 항상
"이 심볼의 이 타임프레임"으로 들어와서 파일 하나만 열면 끝나기 때문이다.

## 왜 가격을 문자열로 저장하나

가격·수량은 `Decimal` 이고, 이 정밀도는 Parquet 왕복 뒤에도 **정확히** 살아있어야
한다 (CLAUDE.md 규칙 4). 후보는 두 가지였다.

- `DECIMAL(38, s)`: 숫자로 질의할 수 있지만 **스케일 `s` 를 미리 고정해야 한다.**
  분할이 여러 번 일어난 종목의 수정주가는 소수 자릿수가 길어지는데, 스케일을
  넘는 자리는 **조용히 반올림**된다. 그리고 `190.10` 을 넣어도 `190.100000` 으로
  돌아와 "벤더가 준 자릿수"라는 정보가 사라진다.
- **문자열(UTF8)**: `Decimal(str)` 왕복이 무손실이다. 자릿수·스케일이 그대로
  보존되고 정밀도 상한이 없다.

**문자열을 택했다.** 저장소의 임무는 "받은 값을 그대로 돌려주는 것"이고, 값의
정밀도를 저장 포맷이 몰래 깎는 쪽이 훨씬 비싼 실수다. 대신 Parquet 위에서
가격을 직접 집계·비교할 수는 없다 — 필요하면 질의에서 `CAST(close AS DECIMAL(38,12))`
를 명시적으로 쓴다. 시각 필터(`ts`)는 타임스탬프 컬럼이라 그대로 밀어 넣을 수 있고,
조회 경로에서 실제로 필요한 것은 그쪽뿐이다.
"""

import asyncio
import os
from collections.abc import Coroutine, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TypeVar

import duckdb

# pyarrow 는 이 어댑터 안에만 머문다. 밖으로 나가는 것은 list[Bar] 뿐이다 (D-001).
# 타입 스텁 부재는 pyproject 의 mypy override 에서 한 번에 처리한다.
import pyarrow as pa
import pyarrow.parquet as pq
import structlog

from qus.adapters.store.gaps import REASON_NO_BAR, Gap
from qus.core.clock import ensure_utc, floor_to_timeframe, next_bar_open
from qus.core.errors import DataError, DataIntegrityError
from qus.core.models import Bar, Timeframe
from qus.core.ports import BarVendor, MarketCalendar

log = structlog.get_logger(__name__)

_T = TypeVar("_T")

# SPEC §4.4 의 컬럼 순서. 순서까지 고정해 두어야 나중에 파일을 직접 읽는 도구가
# 컬럼 위치를 가정해도 깨지지 않는다.
_PRICE_COLUMNS = ("open", "high", "low", "close", "volume", "adj_close")

# ts / ingested_at 은 tz-aware UTC 타임스탬프다.
# 해상도는 마이크로초 — 파이썬 `datetime` 의 한계와 같아서 왕복이 무손실이다.
# (SPEC §4.4 는 ns 로 적혀 있으나 ns 컬럼은 파이썬으로 되읽을 때 반올림 경로가
#  생긴다. 도메인이 `datetime` 인 이상 us 가 더 정확하다.)
_TS_TYPE = pa.timestamp("us", tz="UTC")

_SCHEMA = pa.schema(
    [
        pa.field("ts", _TS_TYPE, nullable=False),
        *(pa.field(name, pa.string(), nullable=False) for name in _PRICE_COLUMNS),
        pa.field("source", pa.string(), nullable=False),
        pa.field("ingested_at", _TS_TYPE, nullable=False),
    ]
)

# 결측 봉 기록 (SPEC §4.4). 봉 파티션과 같은 이유로 Parquet 이다 —
# DuckDB 연결은 기본이 인메모리라 테이블에 적으면 프로세스와 함께 사라진다.
_GAP_SCHEMA = pa.schema(
    [
        pa.field("symbol", pa.string(), nullable=False),
        pa.field("tf", pa.string(), nullable=False),
        pa.field("missing_ts", _TS_TYPE, nullable=False),
        pa.field("detected_at", _TS_TYPE, nullable=False),
        pa.field("reason", pa.string(), nullable=False),
    ]
)

# 심볼은 디렉터리 이름이 되므로 경로로 해석될 수 있는 문자를 막는다.
_ALLOWED_SYMBOL_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-")


class DuckDBBarRepository:
    """Parquet 파티션에 봉을 쓰고 DuckDB 로 읽는 `BarRepository` 구현.

    쓰기는 pyarrow 로 직접 한다. DuckDB 는 "여러 연도 파일을 한 번에 훑어
    구간을 자르는" 조회에만 쓴다 — 그쪽이 이 저장소에서 DuckDB 가 실제로
    벌어주는 유일한 값이다.

    스레드 안전하지 않다. 수집기는 프로세스 하나에서 순차 실행한다.
    """

    def __init__(
        self,
        parquet_root: Path | str,
        duckdb_path: Path | str | None = None,
        *,
        calendar: MarketCalendar | None = None,
        vendor: BarVendor | None = None,
        gaps_path: Path | str | None = None,
    ) -> None:
        """`parquet_root` 아래에 파티션을 만든다.

        `duckdb_path` 를 주면 그 파일에 연결한다(`data/qus.duckdb`). 기본값은
        인메모리 — 조회 자체는 Parquet 위에서 일어나므로 영속 DB 가 필요 없다.

        `calendar` 와 `vendor` 는 **주입받는다.** 저장소가 캘린더나 벤더를 직접
        만들면 테스트가 네트워크와 휴장일 데이터에 묶이고, 어느 구현이 쓰였는지
        호출부에서 알 수 없게 된다. 없으면 각 기능이 명시적으로 비활성이다:
        캘린더가 없으면 `detect_gaps` 가 탐지를 건너뛰고, 벤더가 없으면
        `resync_adjusted` 가 `DataError` 로 실패한다.

        `gaps_path` 기본값은 `{parquet_root}/../gaps.parquet`, 즉 `{DATA_DIR}/gaps.parquet`
        이다 (SPEC §4.4 의 `data/` 배치).
        """
        self._root = Path(parquet_root)
        self._calendar = calendar
        self._vendor = vendor
        self._gaps_path = (
            Path(gaps_path) if gaps_path is not None else self._root.parent / "gaps.parquet"
        )
        try:
            self._con = duckdb.connect(str(duckdb_path) if duckdb_path is not None else ":memory:")
            # DuckDB 는 기본적으로 로컬 시간대로 타임스탬프를 돌려준다.
            # UTC 로 고정하지 않으면 반환값의 tzinfo 가 머신마다 달라진다.
            self._con.execute("SET TimeZone='UTC'")
        except duckdb.Error as exc:
            raise DataError(f"duckdb connection failed: {duckdb_path!r}") from exc

    # ------------------------------------------------------------------
    # BarRepository 포트
    # ------------------------------------------------------------------
    def load(self, symbol: str, tf: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        """`[start, end)` 구간의 봉을 ts 오름차순으로 돌려준다.

        해당 구간에 파일이 없으면 빈 리스트다(예외가 아니다). 상장 전 구간이나
        아직 수집하지 않은 구간이 비어 있는 것은 정상이다.
        """
        sym = _normalize_symbol(symbol)
        start = ensure_utc(start)
        end = ensure_utc(end)
        if start >= end:
            return []

        files = self._files_for_years(sym, tf, start.year, end.year)
        if not files:
            return []

        rows = self._query(
            "SELECT ts, open, high, low, close, volume FROM read_parquet(?) "
            "WHERE ts >= ? AND ts < ? ORDER BY ts",
            [files, start, end],
            context=f"load {sym}/{tf.value}",
        )
        return [_row_to_bar(sym, tf, row) for row in rows]

    def upsert(self, bars: Iterable[Bar], source: str) -> int:
        """봉을 저장하고 저장된 개수를 돌려준다.

        같은 `ts` 가 이미 있으면 **덮어쓴다** — 벤더가 나중에 값을 정정하거나
        더 나은 벤더로 갈아탈 때 그 봉이 최신 수집분이어야 하기 때문이다.
        `ingested_at` 은 저장소가 UTC now 로 기록한다 (SPEC §4.4).

        한 번의 호출은 한 벤더에서 온다는 전제라 `source` 는 인자다. 심볼·
        타임프레임이 섞여 들어와도 되며 파티션별로 나눠 쓴다.
        """
        vendor = source.strip()
        if not vendor:
            raise DataError("source 가 비었다. 어느 벤더에서 온 봉인지 기록할 수 없다")

        # (symbol, tf, year) → {ts: Bar}. 같은 배치 안의 중복 ts 는 나중 값이 이긴다.
        batches: dict[tuple[str, Timeframe, int], dict[datetime, Bar]] = {}
        total = 0
        for bar in bars:
            if not bar.is_final:
                raise DataIntegrityError(
                    f"미확정 봉은 저장하지 않는다: {bar.symbol} {bar.tf.value} {bar.ts.isoformat()}"
                )
            sym = _normalize_symbol(bar.symbol)
            key = (sym, bar.tf, bar.ts.year)
            batches.setdefault(key, {})[bar.ts] = bar
            total += 1

        ingested_at = datetime.now(UTC)
        for (sym, tf, year), by_ts in batches.items():
            self._write_partition(sym, tf, year, by_ts, vendor, ingested_at)

        if total:
            log.info(
                "bars upserted",
                source=vendor,
                bars=total,
                partitions=len(batches),
            )
        return total

    def last_ts(self, symbol: str, tf: Timeframe) -> datetime | None:
        """마지막으로 저장된 봉의 시작 시각. 저장된 봉이 없으면 None."""
        sym = _normalize_symbol(symbol)
        files = self._all_files(sym, tf)
        if not files:
            return None

        # 최신 연도 파일부터 본다. 빈 파일이 남아 있을 수 있으므로 값이 나올 때까지 내려간다.
        for path in reversed(files):
            rows = self._query(
                "SELECT max(ts) FROM read_parquet(?)",
                [[path]],
                context=f"last_ts {sym}/{tf.value}",
            )
            value = rows[0][0] if rows else None
            if value is not None:
                return _to_utc(value)
        return None

    def resync_adjusted(self, symbol: str, vendor: BarVendor | None = None) -> int:
        """저장된 전 구간을 벤더에서 다시 받아 덮어쓰고, **값이 바뀐 봉 수**를 돌려준다.

        분할·배당이 발생하면 과거 봉 전체의 수정주가가 바뀐다. 증분 수집만으로는
        과거가 옛 기준으로 남아 백테스트가 실제와 다른 가격 계열을 보게 된다 (D-008).

        저장된 타임프레임을 전부 훑되, 벤더가 지원하지 않는 타임프레임은 건너뛴다.
        벤더가 더 이상 주지 않는 봉은 **지우지 않는다** — 벤더의 일시적 누락과
        진짜 상장폐지를 구별할 수 없는데, 조용한 삭제가 훨씬 비싼 실수다.

        `vendor` 를 주면 생성자 주입분보다 우선한다. 둘 다 없으면 `DataError`.
        """
        active = vendor if vendor is not None else self._vendor
        if active is None:
            raise DataError(
                "resync_adjusted 에는 BarVendor 가 필요하다. "
                "생성자(vendor=) 나 인자로 주입할 것 — 저장소는 벤더를 직접 만들지 않는다"
            )

        sym = _normalize_symbol(symbol)
        changed = 0
        for tf in self._stored_timeframes(sym):
            changed += self._resync_timeframe(sym, tf, active)
        return changed

    # ------------------------------------------------------------------
    # 무결성 검증 / 결측 봉 (SPEC §4.4)
    # ------------------------------------------------------------------
    def verify_integrity(self, symbol: str, tf: Timeframe) -> int:
        """저장된 봉의 ts 가 오름차순이고 중복이 없는지 검사하고 봉 수를 돌려준다.

        쓰기 경로(`upsert`)는 ts 로 병합·정렬하므로 이 규칙을 스스로 깨지 않는다.
        검사가 필요한 이유는 파티션 파일이 **다른 도구나 이전 버전의 손에서도**
        만들어질 수 있기 때문이다. 깨진 순서를 조용히 읽으면 지표가 뒤섞인다.
        """
        sym = _normalize_symbol(symbol)
        total = 0
        previous: datetime | None = None
        for path in self._all_files(sym, tf):
            rows = self._query(
                "SELECT ts FROM read_parquet(?)",
                [[path]],
                context=f"verify {sym}/{tf.value}",
            )
            stamps = [_to_utc(row[0]) for row in rows]
            for ts in stamps:
                if previous is not None and ts <= previous:
                    kind = "중복" if ts == previous else "역순"
                    raise DataIntegrityError(
                        f"{kind} ts 다: {sym}/{tf.value} {ts.isoformat()} "
                        f"(직전 {previous.isoformat()}) — {path}"
                    )
                previous = ts
            total += len(stamps)
        return total

    def detect_gaps(self, symbol: str, tf: Timeframe, start: datetime, end: datetime) -> list[Gap]:
        """`[start, end)` 구간에서 "거래일인데 봉이 없는" 자리를 찾는다. **기록하지 않는다.**

        탐지 범위는 요청 구간과 **저장된 첫 봉~마지막 봉**의 교집합이다. 그 바깥은
        상장 전이거나 아직 수집하지 않은 구간이라 "결측"과 구별할 수 없다.
        비어 있는 것이 정상인 구간을 결측이라 부르면 경보가 무의미해진다.

        캘린더가 주입되지 않았으면 탐지를 건너뛰고 그 사실을 로그에 남긴다 —
        휴장일을 모르는 채로 추측하면 주말·공휴일이 전부 결측이 된다.
        """
        sym = _normalize_symbol(symbol)
        start = ensure_utc(start)
        end = ensure_utc(end)
        if start >= end:
            return []

        if self._calendar is None:
            log.warning(
                "gap detection skipped: no market calendar injected",
                symbol=sym,
                tf=tf.value,
            )
            return []

        # 검증이 먼저다. 순서가 깨진 파일 위에서 셈한 결측은 의미가 없다.
        self.verify_integrity(sym, tf)

        first = self._first_ts(sym, tf)
        last = self.last_ts(sym, tf)
        if first is None or last is None:
            log.info("gap detection skipped: no stored bars", symbol=sym, tf=tf.value)
            return []

        lower = max(start, first)
        upper = min(end, next_bar_open(last, tf))
        if lower >= upper:
            return []

        expected = self._expected_ts(tf, lower, upper)
        if expected is None:
            log.warning("gap detection skipped: unsupported timeframe", symbol=sym, tf=tf.value)
            return []

        stored = {bar.ts for bar in self.load(sym, tf, lower, upper)}
        detected_at = datetime.now(UTC)
        gaps = [
            Gap(
                symbol=sym,
                tf=tf,
                missing_ts=ts,
                detected_at=detected_at,
                reason=REASON_NO_BAR,
            )
            for ts in expected
            if ts not in stored
        ]
        if gaps:
            log.warning(
                "missing bars detected",
                symbol=sym,
                tf=tf.value,
                missing=len(gaps),
                first_missing=gaps[0].missing_ts.isoformat(),
                last_missing=gaps[-1].missing_ts.isoformat(),
            )
        return gaps

    def record_gaps(self, gaps: Iterable[Gap]) -> int:
        """결측 기록을 `gaps.parquet` 에 남기고 기록한 개수를 돌려준다.

        **결측을 채우지 않는다.** 여기서 하는 일은 "여기가 비어 있다"는 사실을
        적는 것뿐이다. 같은 `(symbol, tf, missing_ts)` 를 다시 기록하면 행이
        늘지 않고 `detected_at`/`reason` 만 최신으로 갱신된다.
        """
        incoming = {(g.symbol, g.tf, g.missing_ts): g for g in gaps}
        if not incoming:
            return 0

        merged = {(g.symbol, g.tf, g.missing_ts): g for g in self._read_gaps()}
        merged.update(incoming)
        ordered = [merged[key] for key in sorted(merged, key=lambda k: (k[0], k[1].value, k[2]))]

        table = pa.table(
            {
                "symbol": pa.array([g.symbol for g in ordered], pa.string()),
                "tf": pa.array([g.tf.value for g in ordered], pa.string()),
                "missing_ts": pa.array([g.missing_ts for g in ordered], _TS_TYPE),
                "detected_at": pa.array([g.detected_at for g in ordered], _TS_TYPE),
                "reason": pa.array([g.reason for g in ordered], pa.string()),
            },
            schema=_GAP_SCHEMA,
        )
        _atomic_write(table, self._gaps_path)
        log.info("gaps recorded", recorded=len(incoming), total=len(ordered))
        return len(incoming)

    def load_gaps(self, symbol: str, tf: Timeframe) -> list[Gap]:
        """기록된 결측을 `missing_ts` 오름차순으로 돌려준다."""
        sym = _normalize_symbol(symbol)
        return sorted(
            (g for g in self._read_gaps() if g.symbol == sym and g.tf is tf),
            key=lambda g: g.missing_ts,
        )

    # ------------------------------------------------------------------
    # 보조 조회 (포트 밖). 벤더 교차검증·디버깅용이다.
    # ------------------------------------------------------------------
    def source_of(self, symbol: str, tf: Timeframe, ts: datetime) -> str | None:
        """해당 봉을 준 벤더. 봉이 없으면 None."""
        value = self._scalar_at(symbol, tf, ts, "source")
        return str(value) if value is not None else None

    def ingested_at_of(self, symbol: str, tf: Timeframe, ts: datetime) -> datetime | None:
        """해당 봉의 수집 시각(UTC). 봉이 없으면 None."""
        value = self._scalar_at(symbol, tf, ts, "ingested_at")
        return _to_utc(value) if value is not None else None

    def close(self) -> None:
        """DuckDB 연결을 닫는다."""
        self._con.close()

    # ------------------------------------------------------------------
    # 내부
    # ------------------------------------------------------------------
    def _partition_dir(self, symbol: str, tf: Timeframe) -> Path:
        return self._root / symbol / tf.value

    def _partition_path(self, symbol: str, tf: Timeframe, year: int) -> Path:
        return self._partition_dir(symbol, tf) / f"{year}.parquet"

    def _files_for_years(self, symbol: str, tf: Timeframe, first: int, last: int) -> list[str]:
        paths = [self._partition_path(symbol, tf, y) for y in range(first, last + 1)]
        return [str(p) for p in paths if p.is_file()]

    def _all_files(self, symbol: str, tf: Timeframe) -> list[str]:
        """연도 오름차순 파일 목록. 파티션이 없으면 빈 리스트."""
        directory = self._partition_dir(symbol, tf)
        if not directory.is_dir():
            return []
        years: list[tuple[int, str]] = []
        for path in directory.glob("*.parquet"):
            try:
                years.append((int(path.stem), str(path)))
            except ValueError:
                # 연도가 아닌 파일명은 우리 파티션이 아니다. 조용히 건너뛴다.
                continue
        return [path for _, path in sorted(years)]

    def _stored_timeframes(self, symbol: str) -> list[Timeframe]:
        """이 심볼로 저장된 타임프레임 목록. 파티션 디렉터리 이름에서 읽는다."""
        directory = self._root / symbol
        if not directory.is_dir():
            return []
        found: list[Timeframe] = []
        for child in sorted(directory.iterdir()):
            if not child.is_dir():
                continue
            try:
                found.append(Timeframe(child.name))
            except ValueError:
                # 우리 파티션이 아니다. 조용히 건너뛴다.
                continue
        return found

    def _first_ts(self, symbol: str, tf: Timeframe) -> datetime | None:
        """가장 오래된 봉의 시작 시각. 저장된 봉이 없으면 None."""
        for path in self._all_files(symbol, tf):
            rows = self._query(
                "SELECT min(ts) FROM read_parquet(?)",
                [[path]],
                context=f"first_ts {symbol}/{tf.value}",
            )
            value = rows[0][0] if rows else None
            if value is not None:
                return _to_utc(value)
        return None

    def _expected_ts(self, tf: Timeframe, start: datetime, end: datetime) -> list[datetime] | None:
        """`[start, end)` 안에 있어야 할 봉 시작 시각. 지원하지 않는 tf 면 None.

        - D1: 거래일 하나당 그 날 UTC 자정 봉 하나 (`floor_to_timeframe` 의 D1 규약).
        - 장중 봉: 세션 개장~폐장을 봉 길이로 나눈 격자. 개장 시각이 격자에
          정렬되지 않는 H1 같은 경우를 위해 개장 시각을 내림해서 시작한다.
        - W1: 주 경계와 거래주의 대응이 애매해 여기서 추측하지 않는다.
        """
        calendar = self._calendar
        if calendar is None or tf is Timeframe.W1:
            return None

        sessions = calendar.sessions_between(start.date(), (end - timedelta(microseconds=1)).date())
        expected: list[datetime] = []
        for day in sessions:
            if tf is Timeframe.D1:
                expected.append(datetime(day.year, day.month, day.day, tzinfo=UTC))
                continue
            bounds = calendar.session_bounds(day)
            if bounds is None:
                continue
            session_open, session_close = bounds
            ts = floor_to_timeframe(session_open, tf)
            step = timedelta(seconds=tf.seconds())
            while ts < session_close:
                expected.append(ts)
                ts += step
        return [ts for ts in expected if start <= ts < end]

    def _read_gaps(self) -> list[Gap]:
        """`gaps.parquet` 전체를 읽는다. 파일이 없으면 빈 리스트."""
        if not self._gaps_path.is_file():
            return []
        try:
            table = pq.read_table(self._gaps_path, schema=_GAP_SCHEMA)
        except (pa.ArrowException, OSError) as exc:
            raise DataError(f"gaps read failed: {self._gaps_path}") from exc

        out: list[Gap] = []
        for row in table.to_pylist():
            try:
                tf = Timeframe(str(row["tf"]))
            except ValueError as exc:
                raise DataIntegrityError(f"알 수 없는 타임프레임이다: {row['tf']!r}") from exc
            out.append(
                Gap(
                    symbol=str(row["symbol"]),
                    tf=tf,
                    missing_ts=_to_utc(row["missing_ts"]),
                    detected_at=_to_utc(row["detected_at"]),
                    reason=str(row["reason"]),
                )
            )
        return out

    def _resync_timeframe(self, symbol: str, tf: Timeframe, vendor: BarVendor) -> int:
        """타임프레임 하나를 재조정하고 값이 바뀐 봉 수를 돌려준다."""
        if not vendor.supports(tf):
            log.info(
                "resync skipped: vendor does not support timeframe",
                symbol=symbol,
                tf=tf.value,
                vendor=vendor.name,
            )
            return 0

        first = self._first_ts(symbol, tf)
        last = self.last_ts(symbol, tf)
        if first is None or last is None:
            return 0

        end = next_bar_open(last, tf)
        fresh = _run_sync(vendor.fetch(symbol, tf, first, end))
        if not fresh:
            # 전 구간이 통째로 비어 돌아오는 것은 정상이 아니다. 덮어쓰지 않고 알린다.
            log.warning(
                "resync returned no bars",
                symbol=symbol,
                tf=tf.value,
                vendor=vendor.name,
                start=first.isoformat(),
                end=end.isoformat(),
            )
            return 0

        stored = {bar.ts: bar for bar in self.load(symbol, tf, first, end)}
        changed = 0
        added = 0
        max_change = Decimal(0)
        for bar in fresh:
            previous = stored.get(bar.ts)
            if previous is None:
                added += 1
                continue
            if _values_equal(previous, bar):
                continue
            changed += 1
            if previous.close != 0:
                rate = abs(bar.close - previous.close) / abs(previous.close) * 100
                max_change = max(max_change, rate)

        self.upsert(fresh, source=vendor.name)

        # 조용히 덮어쓰면 나중에 "왜 백테스트 결과가 바뀌었지"를 추적할 수 없다.
        log.info(
            "bars resynced",
            symbol=symbol,
            tf=tf.value,
            vendor=vendor.name,
            fetched=len(fresh),
            changed=changed,
            added=added,
            # float 로 찍으면 로그 값과 실제 값이 미묘하게 달라진다 (D-007).
            max_close_change_pct=str(max_change.quantize(Decimal("0.0001"))),
        )
        return changed

    def _scalar_at(
        self, symbol: str, tf: Timeframe, ts: datetime, column: str
    ) -> object | None:  # 타입: 컬럼마다 str/datetime 이 달라 호출부에서 좁힌다
        sym = _normalize_symbol(symbol)
        ts = ensure_utc(ts)
        path = self._partition_path(sym, tf, ts.year)
        if not path.is_file():
            return None
        rows = self._query(
            f"SELECT {column} FROM read_parquet(?) WHERE ts = ?",  # noqa: S608 - column 은 내부 리터럴
            [[str(path)], ts],
            context=f"{column} {sym}/{tf.value}",
        )
        return rows[0][0] if rows else None

    def _query(self, sql: str, params: Sequence[object], context: str) -> list[tuple[object, ...]]:
        """DuckDB 질의. 실패는 전부 도메인 예외로 바꿔 올린다."""
        try:
            return self._con.execute(sql, list(params)).fetchall()
        except duckdb.Error as exc:
            raise DataError(f"parquet query failed ({context}): {exc}") from exc

    def _write_partition(
        self,
        symbol: str,
        tf: Timeframe,
        year: int,
        by_ts: dict[datetime, Bar],
        source: str,
        ingested_at: datetime,
    ) -> None:
        """연도 파일 하나를 통째로 다시 쓴다.

        Parquet 은 부분 갱신이 안 되므로 기존 행을 읽어 ts 로 병합한 뒤 정렬해
        새로 쓴다. 연도 단위라 다시 쓰는 양이 일봉 250행 수준으로 묶인다.
        임시 파일에 쓰고 `os.replace` 로 바꿔치기해, 쓰다 죽어도 반쪽짜리
        파일이 남지 않게 한다.
        """
        path = self._partition_path(symbol, tf, year)
        merged: dict[datetime, tuple[Bar, str, datetime]] = {}

        if path.is_file():
            for row in self._read_existing(path):
                merged[row[0]] = row[1]

        for ts, bar in by_ts.items():
            merged[ts] = (bar, source, ingested_at)

        ordered = sorted(merged.items())
        table = pa.table(
            {
                "ts": pa.array([ts for ts, _ in ordered], _TS_TYPE),
                **{
                    name: pa.array(
                        [_price_str(bar, name) for _, (bar, _, _) in ordered], pa.string()
                    )
                    for name in _PRICE_COLUMNS
                },
                "source": pa.array([src for _, (_, src, _) in ordered], pa.string()),
                "ingested_at": pa.array([at for _, (_, _, at) in ordered], _TS_TYPE),
            },
            schema=_SCHEMA,
        )

        _atomic_write(table, path)

    def _read_existing(self, path: Path) -> list[tuple[datetime, tuple[Bar, str, datetime]]]:
        """기존 연도 파일을 (ts, (Bar, source, ingested_at)) 로 읽어 온다."""
        try:
            table = pq.read_table(path, schema=_SCHEMA)
        except (pa.ArrowException, OSError) as exc:
            raise DataError(f"parquet read failed: {path}") from exc

        symbol, tf = _partition_key(path)
        out: list[tuple[datetime, tuple[Bar, str, datetime]]] = []
        for row in table.to_pylist():
            ts = _to_utc(row["ts"])
            bar = _make_bar(symbol, tf, ts, row)
            out.append((ts, (bar, str(row["source"]), _to_utc(row["ingested_at"]))))
        return out


# ----------------------------------------------------------------------
# 쓰기 / 실행 헬퍼
# ----------------------------------------------------------------------
def _atomic_write(table: pa.Table, path: Path) -> None:
    """임시 파일에 쓰고 `os.replace` 로 바꿔치기한다.

    쓰다 죽어도 반쪽짜리 파일이 남지 않는다.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        pq.write_table(table, tmp)
        os.replace(tmp, path)
    except (pa.ArrowException, OSError) as exc:
        tmp.unlink(missing_ok=True)
        raise DataError(f"parquet write failed: {path}") from exc


def _run_sync(coro: Coroutine[object, object, _T]) -> _T:
    """`BarVendor` 의 비동기 호출을 동기 저장소 안에서 실행한다.

    `BarRepository.resync_adjusted` 는 동기이고 `BarVendor.fetch` 는 비동기다
    (D-008: Phase 3 의 `ScheduledBarSource` 때문에 벤더가 비동기다). 이미 이벤트
    루프 안이라면 `asyncio.run` 이 루프를 망가뜨리므로 시끄럽게 거부한다.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    coro.close()
    raise DataError(
        "resync_adjusted 는 실행 중인 이벤트 루프 안에서 호출할 수 없다. "
        "비동기 문맥에서는 벤더를 직접 await 한 뒤 upsert 를 쓸 것"
    )


def _values_equal(left: Bar, right: Bar) -> bool:
    """두 봉의 OHLCV 가 수치적으로 같은지.

    `Decimal("190.1") == Decimal("190.10")` 은 True 다. 자릿수만 달라진 것을
    "값이 바뀌었다"고 세면 재조정 로그가 노이즈로 가득 찬다.
    """
    return (
        left.open == right.open
        and left.high == right.high
        and left.low == right.low
        and left.close == right.close
        and left.volume == right.volume
    )


# ----------------------------------------------------------------------
# 변환 헬퍼
# ----------------------------------------------------------------------
def _normalize_symbol(symbol: str) -> str:
    """심볼을 대문자 디렉터리 이름으로 정규화한다.

    경로 구분자나 `..` 가 섞인 심볼은 파티션 밖을 가리킬 수 있으므로 막는다.
    """
    sym = symbol.strip().upper()
    if not sym or any(ch not in _ALLOWED_SYMBOL_CHARS for ch in sym):
        raise DataError(f"저장소가 받을 수 없는 심볼이다: {symbol!r}")
    return sym


def _partition_key(path: Path) -> tuple[str, Timeframe]:
    """`{root}/{SYMBOL}/{TF}/{YYYY}.parquet` 경로에서 심볼·타임프레임을 되찾는다."""
    tf_name = path.parent.name
    symbol = path.parent.parent.name
    try:
        return symbol, Timeframe(tf_name)
    except ValueError as exc:
        raise DataIntegrityError(f"알 수 없는 타임프레임 디렉터리다: {path}") from exc


def _price_str(bar: Bar, column: str) -> str:
    """가격·수량을 문자열로. `adj_close` 는 **종가와 같게 둔다.**

    `BarVendor.fetch` 규약이 "반환하는 봉은 수정주가 기준"이라, 벤더에서 오는
    `close` 가 이미 수정종가다. 따로 받을 원주가가 없으므로 `adj_close` 에 적을
    다른 값이 존재하지 않는다. 여기에 다른 값을 넣으려면 그건 만들어 낸 숫자다.

    `Bar` 에 원주가 필드를 더하지 않는 것은 의도적이다. 원주가는 전략이 쓰지
    않는 값이고, 도메인 객체에 저장소 사정으로 필드를 붙이면 오염이 시작된다.
    원주가가 정말 필요해지면 그때 벤더 규약(`BarVendor.fetch`)부터 고친다.
    `resync_adjusted` 도 같은 규약 위에서 동작한다 — 재조정된 수정주가로
    `close` 를 덮어쓰고 `adj_close` 는 그 사본으로 남는다.
    """
    if column == "adj_close":
        return str(bar.close)
    value = getattr(bar, column)
    # 지수 표기(`1E+3`)로 굳어지면 사람이 파일을 열어볼 때 읽기 어렵다.
    # 값 자체는 어느 쪽이든 Decimal 왕복이 무손실이다.
    return str(value)


def _to_decimal(value: object, column: str) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise DataIntegrityError(f"{column} 을 Decimal 로 읽을 수 없다: {value!r}") from exc


def _to_utc(value: object) -> datetime:
    """저장소에서 나온 타임스탬프를 tz-aware UTC `datetime` 으로 고정한다."""
    if not isinstance(value, datetime):
        raise DataIntegrityError(f"타임스탬프가 아니다: {value!r}")
    if value.tzinfo is None:
        # DuckDB TimeZone='UTC' / pyarrow tz='UTC' 라 여기 오면 안 되지만,
        # naive 를 그대로 흘리면 도메인 규칙 3 이 깨지므로 UTC 로 못박는다.
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _make_bar(symbol: str, tf: Timeframe, ts: datetime, row: dict[str, object]) -> Bar:
    return Bar(
        symbol=symbol,
        ts=ts,
        tf=tf,
        open=_to_decimal(row["open"], "open"),
        high=_to_decimal(row["high"], "high"),
        low=_to_decimal(row["low"], "low"),
        close=_to_decimal(row["close"], "close"),
        volume=_to_decimal(row["volume"], "volume"),
    )


def _row_to_bar(symbol: str, tf: Timeframe, row: tuple[object, ...]) -> Bar:
    """`SELECT ts, open, high, low, close, volume` 결과 한 줄 → `Bar`."""
    ts, open_, high, low, close, volume = row
    return _make_bar(
        symbol,
        tf,
        _to_utc(ts),
        {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
    )
