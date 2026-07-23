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

import os
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import duckdb

# pyarrow 는 py.typed 마커를 배포하지 않아 mypy 가 스텁을 찾지 못한다.
# 이 어댑터 안에서만 쓰는 라이브러리이므로 여기서 한 번 무시한다.
import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
import structlog

from qus.core.clock import ensure_utc
from qus.core.errors import DataError, DataIntegrityError
from qus.core.models import Bar, Timeframe

log = structlog.get_logger(__name__)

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

# 심볼은 디렉터리 이름이 되므로 경로로 해석될 수 있는 문자를 막는다.
_ALLOWED_SYMBOL_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-")


class DuckDBBarRepository:
    """Parquet 파티션에 봉을 쓰고 DuckDB 로 읽는 `BarRepository` 구현.

    쓰기는 pyarrow 로 직접 한다. DuckDB 는 "여러 연도 파일을 한 번에 훑어
    구간을 자르는" 조회에만 쓴다 — 그쪽이 이 저장소에서 DuckDB 가 실제로
    벌어주는 유일한 값이다.

    스레드 안전하지 않다. 수집기는 프로세스 하나에서 순차 실행한다.
    """

    def __init__(self, parquet_root: Path | str, duckdb_path: Path | str | None = None) -> None:
        """`parquet_root` 아래에 파티션을 만든다.

        `duckdb_path` 를 주면 그 파일에 연결한다(`data/qus.duckdb`). 기본값은
        인메모리 — 조회 자체는 Parquet 위에서 일어나므로 영속 DB 가 필요 없다.
        """
        self._root = Path(parquet_root)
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

    def resync_adjusted(self, symbol: str) -> int:
        """수정주가 재조정. **Phase 1 후속 태스크**에서 구현한다.

        분할·배당이 발생하면 과거 봉 전체의 `adj_close` 가 바뀌므로 벤더에서
        전 구간을 다시 받아 덮어써야 한다 (D-008). 벤더 어댑터가 아직 없어
        지금 구현하면 추측이 되므로 비워 둔다.
        """
        raise NotImplementedError(
            "resync_adjusted 는 Phase 1 후속 태스크에서 구현한다 (벤더 어댑터 필요)"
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

        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".parquet.tmp")
        try:
            pq.write_table(table, tmp)
            os.replace(tmp, path)
        except (pa.ArrowException, OSError) as exc:
            tmp.unlink(missing_ok=True)
            raise DataError(f"parquet write failed: {path}") from exc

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
    """가격·수량을 문자열로. `adj_close` 는 지금은 종가와 같다.

    벤더가 주는 과거 일봉이 이미 수정주가 기준이기 때문이다
    (`BarVendor.fetch` 규약, D-009). 원주가와 수정주가를 분리해 보관하는 것은
    `resync_adjusted` 와 함께 오는 후속 태스크다.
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
