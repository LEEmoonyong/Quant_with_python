"""CLI 진입점 (`python -m qus.cli ...`).

지금 있는 명령은 `data sync` 하나뿐이다. `backtest` / `paper` / `live` 는
Phase 2~4 에서 같은 서브파서 트리에 붙는다 (CLAUDE.md §4).

## 이 모듈이 지키는 것

- **의존성 주입.** 저장소·벤더·시계·출력 스트림은 전부 `CliContext` 로 들어온다.
  기본 배선은 `build_context()` 한 곳뿐이고, 테스트는 가짜를 넣어 네트워크 없이
  전 경로를 돈다.
- **구체 벤더 import 는 `_create_vendor()` 안에서만 한다.** 그래야 "어느 벤더가
  쓰이는가"를 한 곳에서 읽을 수 있고, CLI 를 import 하는 것만으로 httpx·yfinance
  가 딸려 오지 않는다.
- **비밀은 절대 나가지 않는다.** 시작 로그의 설정은 `qus.config.describe()` 가
  마스킹한 것만 쓴다 (D-005, CLAUDE.md 규칙 8).

## stdout 에 직접 쓰는 이유

`print()` 금지 규칙(CLAUDE.md §6)은 **로그를 print 로 흘리지 말라**는 뜻이다.
CLI 가 사람에게 보여주는 요약은 로그가 아니라 프로그램의 출력이며, 리다이렉트나
파이프로 받는 대상이다. 그래서 진행 상황은 `structlog` 로 남기고, 사람이 읽을
요약만 `ctx.out.write()`(기본값 `sys.stdout`)로 쓴다. 스트림을 주입받는 덕분에
테스트에서 그대로 잡아 검사할 수 있다.
"""

import argparse
import asyncio
import sys
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, TextIO

import structlog
import yaml

from qus.adapters.data.session import in_regular_session
from qus.config import Secrets, describe, load_yaml
from qus.core.clock import ensure_utc, floor_to_timeframe, next_bar_open
from qus.core.errors import ConfigError, QusError
from qus.core.models import Bar, OrderType, Timeframe
from qus.core.ports import BarRepository, BarVendor, MarketCalendar
from qus.core.strategy.base import Strategy
from qus.engine.paper import BarRoute
from qus.exchanges import load_exchange_resolver
from qus.logging_setup import from_settings

log = structlog.get_logger(__name__)

#: 비밀이 아닌 설정. `.env` 가 아니라 여기 산다 (D-005).
DEFAULT_CONFIG_PATH = Path("config/settings.yaml")

#: `--from` 이 없고 저장된 봉도 없을 때의 시작점.
#: 고정 상수인 이유: "now - 10년" 으로 두면 같은 명령이 날마다 다른 구간을 받는다.
DEFAULT_START = datetime(2015, 1, 1, tzinfo=UTC)

#: 타임프레임 → 그 타임프레임을 담당하는 벤더 설정 키 (D-009).
VendorFactory = Callable[[Timeframe], BarVendor]

#: 대시보드 기본 바인딩. **localhost 고정이 기본값이다** — 계좌 상태가 보이는 화면이다.
WEB_DEFAULT_HOST = "127.0.0.1"
WEB_DEFAULT_PORT = 8765


@dataclass(frozen=True)
class CliContext:
    """CLI 가 바깥세상과 닿는 지점 전부.

    도메인 객체가 아니라 배선용 구조체지만, 실행 중에 바뀔 이유가 없으므로 frozen 이다.
    """

    repo: BarRepository
    vendor_factory: VendorFactory
    #: 현재 시각(UTC). 테스트가 시간을 고정할 수 있게 주입받는다.
    now: Callable[[], datetime]
    #: 사람이 읽을 요약을 쓰는 스트림. 기본은 `sys.stdout`.
    out: TextIO
    #: 시작 시 로그로 남길 유효 설정. **이미 마스킹된 값만 들어온다.**
    effective_config: Mapping[str, str]
    #: config/settings.yaml 원본 (비밀 없음, D-005). 비용·리스크 수치가 여기 있다.
    settings: Mapping[str, Any] = field(default_factory=dict)


# ----------------------------------------------------------------------
# 인자 파싱
# ----------------------------------------------------------------------
def _parse_symbols(raw: str) -> list[str]:
    """`AAPL,msft` → `["AAPL", "MSFT"]`. 중복은 순서를 유지한 채 제거한다."""
    symbols: list[str] = []
    for chunk in raw.split(","):
        symbol = chunk.strip().upper()
        if symbol and symbol not in symbols:
            symbols.append(symbol)
    if not symbols:
        raise argparse.ArgumentTypeError(
            f"no symbol found in {raw!r} (expected a comma-separated list such as AAPL,MSFT)"
        )
    return symbols


def _parse_timeframe(raw: str) -> Timeframe:
    try:
        return Timeframe(raw.strip())
    except ValueError:
        valid = ", ".join(tf.value for tf in Timeframe)
        raise argparse.ArgumentTypeError(
            f"unknown timeframe {raw!r} (valid values: {valid})"
        ) from None


def _parse_date(raw: str) -> datetime:
    """`2015-01-01` → UTC 자정. naive datetime 은 만들지 않는다 (규칙 3)."""
    try:
        parsed = datetime.strptime(raw.strip(), "%Y-%m-%d")  # 아래에서 UTC 를 붙인다
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"invalid date {raw!r} (expected YYYY-MM-DD, interpreted as UTC midnight)"
        ) from None
    return parsed.replace(tzinfo=UTC)


def build_parser() -> argparse.ArgumentParser:
    """서브커맨드 트리. `backtest` / `paper` / `live` 는 나중에 여기 붙는다."""
    parser = argparse.ArgumentParser(
        prog="qus",
        description="미국 주식 퀀트 트레이딩 시스템 CLI",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help=f"설정 YAML 경로 (기본: {DEFAULT_CONFIG_PATH})",
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    # [막아둠] backtest 서브커맨드. 아래 `_cmd_backtest` 와 짝이다.
    #
    # 파서에서 빼므로 `cli backtest` 는 "invalid choice" 로 거부된다 — 명령이
    # 남아 있는데 안 도는 것보다, 없다고 말하는 편이 낫다.
    #     backtest = commands.add_parser(
    #         "backtest",
    #         help="저장된 봉으로 전략을 백테스트하고 리포트를 만든다",
    #     )
    #     backtest.add_argument("--strategy", required=True, help="전략 이름 (sma_cross | rsi_reversion)")  # noqa: E501
    #     backtest.add_argument("--symbol", required=True, help="종목 (예: AAPL)")
    #     backtest.add_argument("--tf", required=True, type=_parse_timeframe, help="타임프레임 (예: 1d)")  # noqa: E501
    #     backtest.add_argument("--from", dest="from_date", type=_parse_date, help="시작일 (UTC 자정)")  # noqa: E501
    #     backtest.add_argument("--to", dest="to_date", type=_parse_date, help="종료일 (미포함)")
    #     backtest.add_argument(
    #         "--cash", type=Decimal, default=Decimal("100000"), help="초기 자산 USD (기본 100000)"
    #     )
    #     backtest.add_argument(
    #         "--param",
    #         action="append",
    #         default=[],
    #         metavar="KEY=VALUE",
    #         help="전략 파라미터. 여러 번 쓸 수 있다 (예: --param fast=20 --param slow=60)",
    #     )
    #     backtest.add_argument(
    #         "--report",
    #         type=Path,
    #         default=Path("./reports"),
    #         help="리포트 HTML 을 쓸 디렉터리 (기본: ./reports)",
    #     )
    #
    paper = commands.add_parser(
        "paper",
        help="모의투자 계좌로 실시간 페이퍼 트레이딩 (KIS_ENV=paper 필수)",
    )
    # --group 을 주면 전략·심볼·TF·자본을 그룹 설정에서 읽는다. 그래서 개별
    # 인자는 required 가 아니고, 대신 아래에서 "둘 중 하나는 있어야 한다"를 검사한다.
    paper.add_argument(
        "--group",
        help="전략 그룹 이름 (config/groups/*.yaml). 주면 전략·심볼·TF·자본을 그룹에서 읽는다",
    )
    paper.add_argument("--strategy", help="전략 이름 (--group 을 안 쓸 때 필수)")
    paper.add_argument("--symbols", type=_parse_symbols, help="쉼표 구분 심볼 (예: AAPL,MSFT)")
    paper.add_argument("--tf", type=_parse_timeframe, help="타임프레임 (예: 5m)")
    paper.add_argument(
        "--cash", type=Decimal, default=Decimal("100000"), help="엔진 기준 초기 자산 USD"
    )
    paper.add_argument(
        "--param", action="append", default=[], metavar="KEY=VALUE", help="전략 파라미터"
    )

    web = commands.add_parser(
        "web",
        help="로컬 대시보드를 띄운다 (조회 + 수동 주문 + 자동매매 그룹 실행)",
    )
    web.add_argument(
        "--host", default=WEB_DEFAULT_HOST, help=f"바인딩 주소 (기본 {WEB_DEFAULT_HOST})"
    )
    web.add_argument(
        "--port", type=int, default=WEB_DEFAULT_PORT, help=f"포트 (기본 {WEB_DEFAULT_PORT})"
    )
    web.add_argument(
        "--report",
        type=Path,
        default=Path("./reports"),
        help="리포트 디렉터리 (기본: ./reports)",
    )

    data = commands.add_parser("data", help="시세 데이터 수집·점검")
    data_commands = data.add_subparsers(dest="data_command", required=True, metavar="SUBCOMMAND")

    sync = data_commands.add_parser(
        "sync",
        help="누락 구간의 봉을 벤더에서 받아 저장한다 (기본은 증분)",
    )
    sync.add_argument(
        "--symbols",
        required=True,
        type=_parse_symbols,
        help="쉼표로 구분한 심볼 목록. 예: AAPL,MSFT",
    )
    sync.add_argument(
        "--tf",
        required=True,
        type=_parse_timeframe,
        help="타임프레임. 예: 1d",
    )
    sync.add_argument(
        "--from",
        dest="from_date",
        type=_parse_date,
        default=None,
        help=f"시작 날짜(YYYY-MM-DD, UTC 자정). 기본: {DEFAULT_START.date().isoformat()}",
    )
    sync.add_argument(
        "--full",
        action="store_true",
        help="증분을 무시하고 --from 부터 전부 다시 받는다",
    )
    return parser


# ----------------------------------------------------------------------
# 기본 배선
# ----------------------------------------------------------------------
def _vendor_name(settings: Mapping[str, object], tf: Timeframe) -> str:
    """타임프레임에 맞는 벤더 이름을 설정에서 고른다 (D-009).

    일봉/주봉은 `data.daily_vendor`, 분봉은 `data.intraday_vendor` 다.
    """
    data = settings.get("data")
    if not isinstance(data, dict):
        raise ConfigError("설정에 data 섹션이 없다")
    key = "intraday_vendor" if tf.is_intraday() else "daily_vendor"
    name = data.get(key)
    if not isinstance(name, str) or not name.strip():
        raise ConfigError(f"data.{key} 가 설정에 없다 (timeframe={tf.value})")
    return name.strip().lower()


def _create_vendor(name: str, secrets: Secrets) -> BarVendor:
    """**구체 벤더 클래스를 import 하는 유일한 곳.**

    import 를 함수 안에 두는 이유: CLI 를 import 하는 것만으로 httpx·yfinance 가
    딸려 오지 않게 하려는 것이다. 쓰이지 않는 벤더의 의존성까지 끌고 오면
    `--help` 조차 느려진다.
    """
    if name == "yfinance":
        from qus.adapters.data.yfinance_rest import YFinanceVendor

        return YFinanceVendor()

    if name == "alpaca":
        from qus.adapters.data.vendor_rest import AlpacaVendor

        if not secrets.alpaca_api_key or not secrets.alpaca_api_secret:
            raise ConfigError("ALPACA_API_KEY / ALPACA_API_SECRET 가 비어 있다 (.env 를 확인할 것)")
        return AlpacaVendor(
            secrets.alpaca_api_key,
            secrets.alpaca_api_secret,
            feed=secrets.alpaca_data_feed,
        )

    if name == "stooq":
        # D-011 로 기본 경로에서 빠졌지만, 설정으로 되돌릴 수 있게 남겨 둔다.
        from qus.adapters.data.stooq_rest import StooqVendor

        return StooqVendor()

    raise ConfigError(f"알 수 없는 벤더다: {name!r} (yfinance | alpaca | stooq)")


class _LazyBarRepository:
    """`BarRepository` 지연 래퍼 — **처음 쓸 때** DuckDB 를 연다.

    `paper`·`live` 는 저장된 봉을 읽지 않으므로 DuckDB 가 필요 없다. 그런데
    `build_context` 가 모든 명령에 대해 repo 를 즉시 만들면, paper 실행 시에도
    DuckDB 파일을 열어 **다른 세션과 파일 락이 충돌**한다(PID 락 사고, 2026-07-24).
    지연 로딩으로 repo 를 실제로 쓰는 backtest·data sync 에서만 열게 한다.
    """

    def __init__(self, factory: Callable[[], BarRepository]) -> None:
        self._factory = factory
        self._real: BarRepository | None = None

    def _repo(self) -> BarRepository:
        if self._real is None:
            self._real = self._factory()
        return self._real

    def load(self, symbol: str, tf: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        return self._repo().load(symbol, tf, start, end)

    def upsert(self, bars: Iterable[Bar], source: str) -> int:
        return self._repo().upsert(bars, source)

    def last_ts(self, symbol: str, tf: Timeframe) -> datetime | None:
        return self._repo().last_ts(symbol, tf)

    def resync_adjusted(self, symbol: str) -> int:
        return self._repo().resync_adjusted(symbol)


def build_context(args: argparse.Namespace) -> CliContext:
    """실행용 기본 배선. 테스트는 이 함수를 거치지 않고 가짜를 넣는다."""
    secrets = Secrets()
    settings = load_yaml(args.config)

    def make_repo() -> BarRepository:
        # DuckDB/pyarrow 는 여기서만 필요하다. 지역 import + 지연 생성으로,
        # repo 를 실제로 쓰는 명령(backtest/data sync)에서만 파일을 연다.
        from qus.adapters.store.duckdb_repo import DuckDBBarRepository

        duckdb_path = Path(secrets.duckdb_path)
        duckdb_path.parent.mkdir(parents=True, exist_ok=True)
        return DuckDBBarRepository(
            parquet_root=Path(secrets.data_dir) / "parquet",
            duckdb_path=duckdb_path,
        )

    repo = _LazyBarRepository(make_repo)

    def vendor_factory(tf: Timeframe) -> BarVendor:
        return _create_vendor(_vendor_name(settings, tf), secrets)

    # describe() 가 마스킹한 값만 담는다. 아래 YAML 값에는 비밀이 없다 (D-005).
    effective: dict[str, str] = dict(describe(secrets))
    effective["config_path"] = str(args.config)
    data = settings.get("data")
    if isinstance(data, dict):
        for key in ("daily_vendor", "intraday_vendor"):
            effective[f"data.{key}"] = str(data.get(key))

    return CliContext(
        repo=repo,
        vendor_factory=vendor_factory,
        now=lambda: datetime.now(UTC),
        out=sys.stdout,
        effective_config=effective,
        settings=settings,
    )


# ----------------------------------------------------------------------
# data sync
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class _SymbolResult:
    """심볼 하나의 처리 결과. 성공이면 `error` 가 None 이다."""

    symbol: str
    start: datetime | None
    end: datetime | None
    fetched: int
    stored: int
    error: str | None


def _resolve_start(
    last_ts: datetime | None,
    from_date: datetime | None,
    tf: Timeframe,
    *,
    full: bool,
) -> datetime:
    """수집 시작 시각.

    경계 처리가 이 함수의 전부다:

    - `--full` 이거나 저장된 봉이 없으면 `--from`(없으면 `DEFAULT_START`)부터.
    - 아니면 **마지막 저장 봉의 *다음* 봉**부터다. `last_ts` 자체에서 시작하면
      이미 가진 봉을 매번 다시 받는다. `next_bar_open` 은 달력 기준이라 주말·
      휴장일을 건너뛰지 않지만, 그 구간은 벤더가 빈 응답을 주므로 문제되지 않는다.
    - `--from` 이 그보다 뒤면 `--from` 이 이긴다(늦은 쪽). 구멍을 만들 수 있는
      선택이지만, 사용자가 명시한 구간을 CLI 가 몰래 넓히지 않는 쪽을 택했다.
    """
    floor = from_date if from_date is not None else DEFAULT_START
    if full or last_ts is None:
        return floor
    return max(floor, next_bar_open(ensure_utc(last_ts), tf))


async def _sync_symbol(
    symbol: str,
    tf: Timeframe,
    vendor: BarVendor,
    ctx: CliContext,
    from_date: datetime | None,
    end: datetime,
    *,
    full: bool,
) -> _SymbolResult:
    start = _resolve_start(ctx.repo.last_ts(symbol, tf), from_date, tf, full=full)
    if start >= end:
        log.info("symbol already up to date", symbol=symbol, timeframe=tf.value)
        return _SymbolResult(symbol, None, None, 0, 0, None)

    log.info(
        "syncing symbol",
        symbol=symbol,
        timeframe=tf.value,
        vendor=vendor.name,
        start=start.isoformat(),
        end=end.isoformat(),
        full=full,
    )
    bars: list[Bar] = await vendor.fetch(symbol, tf, start, end)
    stored = ctx.repo.upsert(bars, vendor.name)
    log.info(
        "symbol synced",
        symbol=symbol,
        timeframe=tf.value,
        fetched=len(bars),
        stored=stored,
    )
    return _SymbolResult(symbol, start, end, len(bars), stored, None)


async def _sync_all(
    symbols: Sequence[str],
    tf: Timeframe,
    ctx: CliContext,
    from_date: datetime | None,
    end: datetime,
    *,
    full: bool,
) -> list[_SymbolResult]:
    """심볼을 순차 처리한다. 하나가 실패해도 나머지는 계속 간다."""
    vendor = ctx.vendor_factory(tf)
    if not vendor.supports(tf):
        raise ConfigError(
            f"vendor {vendor.name!r} does not support timeframe {tf.value!r} "
            "(check data.daily_vendor / data.intraday_vendor in the settings file)"
        )

    results: list[_SymbolResult] = []
    try:
        for symbol in symbols:
            try:
                results.append(
                    await _sync_symbol(symbol, tf, vendor, ctx, from_date, end, full=full)
                )
            # 넓게 잡는 이유: 한 심볼의 실패가 나머지 심볼을 멈추면 안 된다.
            except Exception as exc:
                log.error(
                    "symbol sync failed",
                    symbol=symbol,
                    timeframe=tf.value,
                    vendor=vendor.name,
                    error=type(exc).__name__,
                    detail=str(exc),
                )
                results.append(
                    _SymbolResult(symbol, None, None, 0, 0, f"{type(exc).__name__}: {exc}")
                )
    finally:
        # httpx 클라이언트를 가진 벤더는 닫아 준다. 포트에는 없는 메서드라 있으면 호출한다.
        closer = getattr(vendor, "aclose", None)
        if callable(closer):
            await closer()
    return results


def _write_summary(ctx: CliContext, tf: Timeframe, results: Sequence[_SymbolResult]) -> None:
    """사람이 읽을 요약. 로그가 아니라 프로그램 출력이라 stdout 에 직접 쓴다(모듈 docstring)."""
    lines: list[str] = []
    for index, result in enumerate(results, start=1):
        head = f"[{index}/{len(results)}] {result.symbol} {tf.value}"
        if result.error is not None:
            lines.append(f"{head}  FAILED  {result.error}")
        elif result.start is None or result.end is None:
            lines.append(f"{head}  up to date")
        else:
            lines.append(
                f"{head}  {result.start.isoformat()} -> {result.end.isoformat()}"
                f"  fetched={result.fetched} stored={result.stored}"
            )

    failed = [r for r in results if r.error is not None]
    stored = sum(r.stored for r in results)
    lines.append(
        f"synced {len(results) - len(failed)}/{len(results)} symbols, {stored} bars stored"
    )
    if failed:
        lines.append("failed: " + ", ".join(f"{r.symbol} ({r.error})" for r in failed))

    ctx.out.write("\n".join(lines) + "\n")
    ctx.out.flush()


def _cmd_data_sync(args: argparse.Namespace, ctx: CliContext) -> int:
    tf: Timeframe = args.tf
    symbols: list[str] = args.symbols

    # 진행 중인 봉은 받지 않는다. `[start, end)` 의 end 를 현재 봉의 시작으로 잘라
    # 미확정 봉이 저장되는 것을 막는다 (CLAUDE.md 규칙 5, D-008).
    end = floor_to_timeframe(ensure_utc(ctx.now()), tf)

    results = asyncio.run(_sync_all(symbols, tf, ctx, args.from_date, end, full=bool(args.full)))
    _write_summary(ctx, tf, results)
    return 1 if any(r.error is not None for r in results) else 0


# ----------------------------------------------------------------------
# backtest
# ----------------------------------------------------------------------
# 전략 이름 → 클래스 경로. 구체 전략을 여기서만 안다.
_STRATEGIES: dict[str, tuple[str, str]] = {
    "sma_cross": ("qus.core.strategy.sma_cross", "SmaCross"),
    "rsi_reversion": ("qus.core.strategy.rsi_reversion", "RsiReversion"),
    "bollinger_reversion": ("qus.core.strategy.bollinger_reversion", "BollingerReversion"),
    "bbands_breakout": ("qus.core.strategy.bbands_breakout", "BbandsBreakout"),
    "macd_cross": ("qus.core.strategy.macd_cross", "MacdCross"),
    "stoch_cross": ("qus.core.strategy.stoch_cross", "StochCross"),
    "adx_trend": ("qus.core.strategy.adx_trend", "AdxTrend"),
    # 캔들패턴 전략은 TA-Lib 이 있어야 한다 (D-015). 없으면 실행 시
    # `ctx.require_candles()` 가 시끄럽게 실패한다 — 조용히 신호를 안 내지 않는다.
    "candle_reversal": ("qus.core.strategy.candle_reversal", "CandleReversal"),
    # 조건 조합 전략. 파이썬 코드가 아니라 **설정**으로 만들어진다 — 대시보드의
    # 전략 빌더가 만든 규칙이 이 클래스로 들어온다.
    "rule": ("qus.core.strategy.rules", "RuleStrategy"),
}


def _make_candles() -> object | None:
    """`CandlestickSet` 구현을 만든다. TA-Lib 이 없으면 `None` (D-015).

    선택 포트라 미설치가 정상 상태다. 캔들을 쓰지 않는 전략은 그대로 돌고,
    쓰는 전략만 `ctx.require_candles()` 에서 명확한 오류를 본다.
    """
    try:
        from qus.adapters.indicators.talib_candles import TalibCandlesticks
    except ImportError:
        log.info("TA-Lib not installed; candlestick strategies unavailable (D-015)")
        return None
    return TalibCandlesticks()


def _make_patterns() -> object:
    """`ChartPatternSet` 구현을 만든다. **`None` 이 될 수 없다.**

    위 둘과 달리 선택 포트가 아니다 — 표준 라이브러리만 쓰는 구현이라 항상
    만들어진다. 그래서 `try/except ImportError` 도 없다.
    """
    from qus.adapters.indicators.chart_patterns import ChartPatterns

    return ChartPatterns()


def _make_fundamentals() -> object | None:
    """`FundamentalSet` 구현. `FMP_API_KEY` 가 없으면 `None` (선택 포트).

    키가 없는 것은 정상 상태다 — PER/EPS 조건을 쓰지 않는 전략은 그대로 돌고,
    쓰는 전략만 `ctx.require_fundamentals()` 에서 명확한 오류를 본다.
    """
    from qus.adapters.indicators.fmp_fundamentals import FmpFundamentals

    key = Secrets().fmp_api_key
    if not key:
        log.info("FMP_API_KEY not set; PER/EPS conditions unavailable")
        return None
    return FmpFundamentals(key)


def _make_talib() -> object | None:
    """`TalibFunctionSet` 구현을 만든다. TA-Lib 이 없으면 `None`.

    `_make_candles()` 와 같은 성격의 선택 포트다. 없으면 기존 13개 지표로 만든
    전략은 그대로 돌고, TA-Lib 함수를 쓴 규칙만 명확한 오류를 본다.
    """
    try:
        from qus.adapters.indicators.talib_functions import TalibFunctions
    except ImportError:
        log.info("TA-Lib not installed; TA-Lib function operands unavailable")
        return None
    return TalibFunctions()


def _parse_params(raw: Sequence[str]) -> dict[str, object]:
    """`--param fast=20` 들을 dict 로.

    값 해석에 **YAML 스칼라 규칙**을 쓴다(`yaml.safe_load`). CLI 가 나름의 규칙을
    발명하지 않기 위해서다 — 전략 파라미터는 원래 `config/strategies/*.yaml` 에서
    오므로, 같은 값이 CLI 로 들어올 때도 같은 타입이어야 한다.
    `20` → int, `1.5` → float, `true` → bool, `abc` → str.

    전략의 `_coerce` 는 str→int 를 일부러 거부한다(설정 오류를 조용히 통과시키지
    않으려고). 그래서 변환은 여기서 끝내야 한다.
    """
    out: dict[str, object] = {}
    for item in raw:
        key, sep, value = item.partition("=")
        if not sep or not key.strip():
            raise ConfigError(f"--param 은 KEY=VALUE 형식이어야 한다: {item!r}")
        try:
            parsed = yaml.safe_load(value.strip())
        except yaml.YAMLError as exc:
            raise ConfigError(f"--param 값을 해석할 수 없다: {item!r}") from exc
        out[key.strip()] = value.strip() if parsed is None else parsed
    return out


def _instantiate_strategy(name: str, params: Sequence[str], tf: Timeframe) -> Strategy:
    """전략 이름 → 인스턴스. backtest·paper 가 공유한다."""
    import importlib

    if name not in _STRATEGIES:
        raise ConfigError(f"알 수 없는 전략이다: {name!r} ({' | '.join(sorted(_STRATEGIES))})")
    module, cls_name = _STRATEGIES[name]
    strategy_cls = getattr(importlib.import_module(module), cls_name)
    # 지표를 메타데이터로 다루는 전략(`RuleStrategy`)만 이 포트를 생성자에 받는다.
    # 워밍업 계산에 쓰이며, TA-Lib 함수를 쓴 규칙은 이걸 주지 않으면 생성 시점에
    # 실패한다 (`Strategy.wants_talib_functions` 참고).
    extra: dict[str, object] = {}
    if getattr(strategy_cls, "wants_talib_functions", False):
        extra["talib_functions"] = _make_talib()
    if getattr(strategy_cls, "wants_chart_patterns", False):
        extra["chart_patterns"] = _make_patterns()
    if getattr(strategy_cls, "wants_candles", False):
        extra["candles"] = _make_candles()
    strategy: Strategy = strategy_cls(params=_parse_params(params), timeframe=tf, **extra)
    return strategy


# [막아둠] 백테스트 명령.
#
# 전략 탐색·검증은 자바 프로그램이 한다. 여기 남겨두면 체결 모델이 갈려서
# "자바에서 본 것"과 "파이썬이 실행하는 것"이 달라진다.
#
# 지우지 않았다 — 주석만 걷어내면 복구된다. 리포트·시뮬 브로커·엔진도 각
# 파일에서 같은 방식으로 막아뒀다.
# def _cmd_backtest(args: argparse.Namespace, ctx: CliContext) -> int:
#     # 무거운 것들은 이 명령에서만 필요하다. data sync 가 지연 없이 뜨게 지역 import.
#     from qus.adapters.broker.sim_broker import SimBroker, SimCosts
#     from qus.adapters.indicators.numpy_set import NumpyIndicators
#     from qus.engine.backtest import BacktestEngine
#     from qus.research.report import build_metrics, render_html
#
#     name: str = args.strategy
#     # 전략 이름은 봉을 읽기 전에 검증한다 — 오타면 데이터 조회로 시간 끌 이유가 없다.
#     if name not in _STRATEGIES:
#         raise ConfigError(f"알 수 없는 전략이다: {name!r} ({' | '.join(sorted(_STRATEGIES))})")
#
#     tf: Timeframe = args.tf
#     symbol: str = args.symbol.strip().upper()
#     start = args.from_date or datetime(1970, 1, 1, tzinfo=UTC)
#     # 진행 중인 봉은 백테스트에 넣지 않는다 (규칙 5).
#     end = args.to_date or floor_to_timeframe(ensure_utc(ctx.now()), tf)
#
#     bars = ctx.repo.load(symbol, tf, start, end)
#     if not bars:
#         raise ConfigError(
#             f"저장된 봉이 없다: {symbol} {tf.value} {start.date()}~{end.date()} "
#             "(먼저 `data sync` 로 수집할 것)"
#         )
#
#     strategy = _instantiate_strategy(name, args.param, tf)
#
#     result = BacktestEngine(
#         strategy,
#         SimBroker(costs=SimCosts.from_settings(ctx.settings)),
#         NumpyIndicators(),
#         initial_cash=args.cash,
#         candles=_make_candles(),  # type: ignore[arg-type]  # 선택 포트 (D-015)
#         talib_functions=_make_talib(),  # type: ignore[arg-type]  # 선택 포트
#         patterns=_make_patterns(),  # type: ignore[arg-type]  # 선택 포트가 아니다
#     ).run(bars)
#
#     metrics = build_metrics(result)
#     out_dir: Path = args.report
#     out_dir.mkdir(parents=True, exist_ok=True)
#     html = render_html(result, metrics, out_dir / f"{symbol}_{name}_{tf.value}.html")
#
#     ctx.out.write(
#         "\n".join(
#             [
#                 f"{name} {symbol} {tf.value}  bars={len(bars)}  "
#                 f"{bars[0].ts.date()}~{bars[-1].ts.date()}",
#                 f"  fills          {result.fill_count}  (rejections {len(result.rejections)})",
#                 f"  equity         ${result.initial_cash} -> ${result.final_equity:.2f}",
#                 f"  total return   {result.total_return_pct:.2f}%",
#                 f"  CAGR / Sharpe  {metrics.cagr:.2%} / {metrics.sharpe:.2f}",
#                 f"  MDD / win rate {metrics.max_drawdown:.2%} / {metrics.win_rate:.1%}",
#                 f"  digest         {result.digest()}",
#                 f"  report         {html}",
#                 "",
#             ]
#         )
#     )
#     ctx.out.flush()
#     return 0
#


# ----------------------------------------------------------------------
# paper (실시간 모의투자)
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class PaperSession:
    """배선이 끝난 페이퍼 세션. `_build_paper` 가 만들고 `run_paper` 가 돌린다."""

    engine: object
    routes: "list[BarRoute]"
    """봉 소스 라우트들. TF 마다 하나다 (D-008)."""

    broker: object
    exec_ws: object
    exec_tr_id: str
    exec_tr_key: str
    reconcile_interval_sec: float
    startup_lookback_days: int
    """시작 시 밀린 체결을 훑을 기간(일). 0 이면 훑지 않는다."""

    kill_switch_file: Path
    symbols: list[str]
    """전 종목 (표시·로그용). 라우트별 심볼은 각 라우트가 들고 있다."""


#: 미국 정규장 길이(초). 워밍업 조회 구간을 봉 수에서 역산할 때 쓴다.
_TRADING_SECONDS_PER_DAY = 6.5 * 3600

#: 워밍업 프리로드 여유분. `warmup + 이만큼`을 받아 지표 경계를 넉넉히 덮는다.
_WARMUP_BUFFER = 10


def _warmup_lookback(tf: Timeframe, need: int) -> timedelta:
    """최근 `need` 개 봉을 확실히 덮는 조회 구간 길이 (Phase 4-1 ①).

    실제 조회는 이 구간을 받아 마지막 `need` 개만 취한다. 주말·휴장을 넉넉히
    감안해 크게 잡는다 — 넉넉히 받아 잘라내는 쪽이 모자란 것보다 안전하다.
    """
    secs = tf.seconds()
    if secs >= 86_400:  # D1/W1: 봉 하나가 하루 이상이라 봉 수 ≈ 거래일 수
        trading_units = max(need, 1)
    else:
        per_day = max(1, int(_TRADING_SECONDS_PER_DAY // secs))
        trading_units = max(-(-need // per_day), 1)  # ceil
    unit_days = 7 if tf is Timeframe.W1 else 1  # 주봉은 단위가 주다
    return timedelta(days=trading_units * unit_days * 2 + 7)


def _make_warmup_preloader(
    vendor: BarVendor,
    symbols: str | Sequence[str],
    tf: Timeframe,
    warmup: int,
    *,
    buffer: int = _WARMUP_BUFFER,
    now_fn: Callable[[], datetime] = lambda: datetime.now(UTC),
    calendar: MarketCalendar | None = None,
) -> Callable[[], Awaitable[list[Bar]]]:
    """`run_paper(preload=...)` 에 넣을 워밍업 조회 콜백을 만든다 (Phase 4-1 ①·④-b).

    **종목마다** 최근 `warmup + buffer` 개 마감 봉을 받아 하나로 합쳐 돌려준다
    (`LiveEngine.preload_warmup` 이 심볼별로 다시 나눈다). 워밍업이 필요 없는
    전략(`warmup <= 0`)이면 조회 없이 빈 리스트다. 일회용 벤더이므로 마지막에 닫는다.

    `calendar` 를 주면 **장중 타임프레임에 한해** 정규장 밖 봉을 버린다
    (KIS_NOTES §4). 라이브 틱 집계와 같은 술어를 써야 워밍업 구간과 라이브
    구간이 같은 데이터로 지표를 계산한다. D1/W1 은 봉 ts 가 UTC 자정이라
    정의상 세션 안에 있을 수 없으므로 필터를 태우지 않는다.

    한 종목 조회가 실패해도 **나머지 종목은 살린다.** 한 종목 때문에 전체 워밍업을
    포기하면 나머지가 라이브로 몇 시간을 기다리게 된다.
    """
    wanted = [symbols] if isinstance(symbols, str) else list(symbols)
    filter_session = calendar is not None and tf.is_intraday()

    async def preload() -> list[Bar]:
        if warmup <= 0:
            return []
        need = warmup + buffer
        end = now_fn()
        start = end - _warmup_lookback(tf, need)
        collected: list[Bar] = []
        try:
            for symbol in wanted:
                try:
                    bars = await vendor.fetch(symbol, tf, start, end)
                except Exception as exc:  # noqa: BLE001 — 한 종목 실패가 전체를 막지 않는다
                    log.warning("warmup preload failed for symbol", symbol=symbol, error=str(exc))
                    continue
                if filter_session:
                    assert calendar is not None  # filter_session 이 이미 보장한다
                    # 슬라이스 **전에** 거른다. 나중에 거르면 need 개를 못 채운다.
                    bars = [b for b in bars if in_regular_session(b.ts, calendar)]
                collected.extend(bars[-need:] if len(bars) > need else bars)
        finally:
            aclose = getattr(vendor, "aclose", None)
            if callable(aclose):
                await aclose()
        return collected

    return preload


def _resolve_paper_strategy(
    args: argparse.Namespace, secrets: Secrets, resolve_exchange: Any
) -> Strategy:
    """`--group` 이면 그룹에서, 아니면 `--strategy` 로 전략을 만든다.

    그룹 경로는 **`groups.check_runnable` 을 반드시 통과한다** — 대시보드가 이미
    확인했더라도 여기서 다시 본다. CLI 로 직접 띄우는 경로가 게이트를 건너뛰면
    대시보드의 검사가 무의미해진다.
    """
    from datetime import date

    from qus.core.strategy.composite import CompositeStrategy
    from qus.core.strategy.routed import RoutedStrategy
    from qus.core.strategy.rules import RuleStrategy
    from qus.groups import ORDER_TYPES, check_runnable
    from qus.groups import load as load_group
    from qus.presets import load as load_preset

    if not args.group:
        if not args.strategy:
            raise ConfigError("--strategy 또는 --group 중 하나는 필요하다")
        return _instantiate_strategy(args.strategy, args.param, args.tf)

    group = load_group(args.group)
    summary = check_runnable(
        group,
        secrets=secrets,
        preset_dir=Path("config/strategies"),
        resolve_exchange=resolve_exchange,
        today=date.today(),
    )
    log.warning(
        "starting group session",
        group=group.name,
        presets=[p["name"] for p in summary["presets"]],
        symbols=summary["symbols"],
        window=summary["window"],
        is_live=summary["is_live"],
    )
    # ★ 검증을 건너뛴 세션은 **로그에 남아야 한다.** 화면 표시만으로는 나중에
    #   "이 4주가 검증된 전략으로 돈 것인가"를 되짚을 수 없다.
    if summary["unvalidated_presets"]:
        log.warning(
            "running WITHOUT java validation",
            group=group.name,
            presets=summary["unvalidated_presets"],
            note="allow_unvalidated=true (paper only)",
        )

    # 그룹 설정이 CLI 인자를 덮어쓴다 — 그룹이 진실의 원천이다.
    args.symbols = list(group.symbols)
    # `args.tf` 는 표시·기본값용 대표값이다. 실제 봉 요청은 라우트가 정한다
    # (`RoutedStrategy.timeframes()`). 티커 TF 가 섞이면 여기서 고르지 않는다.
    tfs = {t.timeframe for t in group.tickers}
    args.tf = Timeframe(next(iter(tfs))) if len(tfs) == 1 else args.tf
    args.cash = group.cash
    # 티커별 실행 설정(비율·주문유형·분할)을 세션까지 들고 간다. 이걸 넘기지 않으면
    # 화면에서 정한 값이 조용히 무시되고 엔진 기본값으로 돈다.
    args.symbol_plans = group.symbol_plans()
    # 그룹 단위 주문유형은 티커가 전부 같을 때의 대표값이다(게이트가 강제한다).
    # 티커별 값이 플래너에서 다시 덮으므로 여기서는 기본값 역할만 한다.
    args.order_type = ORDER_TYPES[group.order_type]

    # 티커마다 자기 전략을 만든다. 프리셋이 티커에 붙어 있으므로 TF 도 티커별이다.
    #
    # 한 티커에 프리셋이 여럿이면 `CompositeStrategy` 로 묶는다 — 신호 합치기
    # 규칙(종목당 하나)이 거기 있고, 그게 없으면 같은 봉에서 주문이 두 번 나간다.
    talib_functions = _make_talib()
    chart_patterns = _make_patterns()
    candles = _make_candles()
    routes: dict[str, Strategy] = {}
    for ticker in group.tickers:
        tf = Timeframe(ticker.timeframe)
        built = [
            RuleStrategy(
                params={
                    "rules": (preset := load_preset(name)).rules,
                    "stop_pct": preset.stop_pct,
                    "label": preset.label,
                },
                timeframe=tf,
                talib_functions=talib_functions,  # type: ignore[arg-type]
                chart_patterns=chart_patterns,  # type: ignore[arg-type]
                candles=candles,  # type: ignore[arg-type]
            )
            for name in ticker.presets
        ]
        routes[ticker.symbol] = (
            built[0] if len(built) == 1 else CompositeStrategy(built, timeframe=tf)
        )
    return RoutedStrategy(routes)


def _make_bar_source(
    tf: Timeframe,
    feed: object,
    secrets: Secrets,
    settings: Mapping[str, object],
    session_calendar: MarketCalendar | None,
) -> object:
    """타임프레임에 맞는 `BarSource` 를 만든다 — **D-008 의 이원화**.

    | TF | 소스 | 봉이 만들어지는 시점 |
    |---|---|---|
    | M1~H1 | `TickAggregatedBarSource` | 봉 경계 도달 시 (틱 집계) |
    | D1/W1 | `ScheduledBarSource` | 정규장 마감 + `data.daily_bar_delay_min` |

    ★ 이 분기가 없던 동안 **일봉 그룹이 틱으로 일봉을 만들고 있었다**(실측
    2026-07-26). D-008 이 ★가장 중요★ 로 표시하며 금지한 바로 그 동작이다.
    틱으로 집계한 D1 은 백테스트가 쓰는 수정종가 기반 D1 과 다르므로, 백테스트가
    가리킨 파라미터가 실전으로 옮겨지지 않는다.

    D1 경로는 캘린더를 **반드시** 요구한다(폐장 시각을 알아야 조회 시점을 정한다).
    `market.session` 설정과 무관하게 만드는 이유가 그것이다 — 그 설정은 "장중 봉을
    정규장 틱만으로 만들 것인가"(D-016)이지 "일봉을 언제 받을 것인가"가 아니다.
    """
    from qus.adapters.data.tick_bar_source import TickAggregatedBarSource

    if tf.is_intraday():
        # ★ 지연 시세로 분봉 매매를 하지 않는다.
        #
        # `ports.MarketDataFeed.is_delayed` 가 "intraday 는 거부한다"고 적어 둔 규칙인데
        # **그 값을 읽는 코드가 없었다**(실측 2026-07-27). 지금은 Alpaca 가 False 라
        # 드러나지 않지만, Phase 5 에서 시세를 KIS 로 바꾸면 신청 상태에 따라 지연
        # 시세가 오고 그때 조용히 분봉 매매가 돈다 — 이미 지나간 가격에 주문하는
        # 셈이다 (KIS_NOTES §3).
        #
        # 속성이 없는 피드(리플레이 등)는 막지 않는다. 모르는 것을 지연으로 보면
        # 정상 실행을 거부하게 된다.
        if getattr(feed, "is_delayed", False):
            raise ConfigError(
                f"지연 시세로는 {tf.value} 매매를 할 수 없다. 이미 지나간 가격에 "
                "주문하게 된다 (KIS_NOTES §3) — 실시간 시세를 쓰거나 일봉으로 돌릴 것"
            )
        return TickAggregatedBarSource(feed, calendar=session_calendar)  # type: ignore[arg-type]

    # 지역 import 규약은 이 파일의 나머지와 같다 — CLI 를 import 하는 것만으로
    # pandas_market_calendars·httpx 가 딸려 오지 않게 한다.
    from qus.adapters.calendar.pmc_calendar import PmcCalendar
    from qus.adapters.data.scheduled_bar_source import ScheduledBarSource
    from qus.config import load_calendar_exchange

    calendar = session_calendar or PmcCalendar(load_calendar_exchange(settings))
    data = settings.get("data")
    delay = 30
    if isinstance(data, dict):
        delay = int(data.get("daily_bar_delay_min", 30))
    return ScheduledBarSource(
        calendar=calendar,
        vendor=_create_vendor(_vendor_name(settings, tf), secrets),
        repository=_make_duckdb_repo(),
        daily_bar_delay_min=delay,
    )


def _build_paper(
    args: argparse.Namespace, secrets: Secrets, settings: Mapping[str, Any]
) -> PaperSession:
    """페이퍼 세션 배선. **구체 KIS/Alpaca 클래스를 import 하는 유일한 곳** (backtest 와 같은 규약).

    시세는 Alpaca(KIS HDFSCNT0 은 모의 미지원, §20), 주문·잔고·체결통보는 KIS 모의 도메인.
    """
    from qus.adapters.broker.kis_broker import KISBroker
    from qus.adapters.calendar.pmc_calendar import PmcCalendar
    from qus.adapters.data.alpaca_feed import AlpacaFeed
    from qus.adapters.data.vendor_rest import AlpacaVendor
    from qus.adapters.indicators.numpy_set import NumpyIndicators
    from qus.adapters.kis.auth import ApprovalManager, TokenManager
    from qus.adapters.kis.ratelimit import TokenBucket
    from qus.adapters.kis.rest import KisRestClient
    from qus.adapters.kis.ws import KisWsClient
    from qus.adapters.store.sqlite_state import SqliteStateStore
    from qus.config import load_calendar_exchange, load_market_session, load_risk_limits
    from qus.core.risk import RiskManager
    from qus.core.strategy.routed import RoutedStrategy
    from qus.engine.live import LiveEngine
    from qus.engine.paper import EXEC_TR_ID

    # paper 명령은 실계좌에 닿지 않는다. 게이트를 여기서 강제한다 (핸드오프 §3).
    if secrets.kis_env != "paper":
        raise ConfigError(f"paper 명령은 KIS_ENV=paper 에서만 실행한다 (지금 {secrets.kis_env!r})")
    if not secrets.app_key or not secrets.app_secret:
        raise ConfigError("KIS 앱키/시크릿이 비어 있다 (.env 를 확인할 것)")
    if not secrets.alpaca_api_key or not secrets.alpaca_api_secret:
        raise ConfigError("ALPACA_API_KEY / ALPACA_API_SECRET 가 비어 있다 (페이퍼 시세용)")

    kis = settings.get("kis")
    if not isinstance(kis, dict):
        raise ConfigError("설정에 kis 섹션이 없다")
    rest_base = kis["rest"]["paper_base"]
    ws_base = kis["ws"]["paper_base"]

    # capacity=1: 버스트 없이 모든 호출을 간격 있게 흘린다. KIS 모의 서버가 초당
    # 소수 건만 허용해 버스트가 EGW00201 을 유발한다(실측 2026-07-24, KIS_NOTES §3·§6).
    # 초과 응답 시 rest.py 가 버킷을 자동 하향한다.
    bucket = TokenBucket(float(secrets.kis_rate_limit_per_sec), capacity=1)
    state = SqliteStateStore(secrets.state_db_path)
    token = TokenManager(
        base_url=rest_base,
        app_key=secrets.app_key,
        app_secret=secrets.app_secret,
        state=state,
        rate_limiter=bucket,
    )
    rest = KisRestClient(
        base_url=rest_base,
        app_key=secrets.app_key,
        app_secret=secrets.app_secret,
        env="paper",
        cano=secrets.account_no,
        acnt_prdt_cd=secrets.kis_paper_account_product_code,
        token=token,
        rate_limiter=bucket,
    )
    # 심볼→거래소 매핑 (Phase 4-1 ④-a). 기본값 나스닥이 사라졌으므로 반드시 주입한다.
    # 매핑에 없는 심볼은 주문 전에 ConfigError 로 막힌다 — 아래에서 미리 확인해
    # 세션을 띄우고 몇 시간 뒤 첫 주문에서 죽는 일이 없게 한다.
    resolve_exchange = load_exchange_resolver()

    # ★ 전략을 여기서 만든다. `--group` 이면 이 호출이 args.symbols/tf/cash 를
    #   그룹 설정으로 덮어쓰므로, 아래 심볼 검증보다 **먼저** 와야 한다.
    strategy = _resolve_paper_strategy(args, secrets, resolve_exchange)

    for symbol in args.symbols:
        resolve_exchange(symbol)  # 등록 안 된 심볼이면 여기서 즉시 실패

    # 웹소켓 동시구독 상한 (④-c, KIS_NOTES §3-3). 페이퍼 시세는 Alpaca 라 지금은
    # 걸리지 않지만, Phase 5 에서 시세를 KIS 로 바꾸면 이 종목 수 그대로 막힌다.
    # 그래서 지금은 **경고만** 한다 — 유효한 Alpaca 페이퍼 실행을 거부하지 않는다.
    # 실제 강제는 KisFeed.subscribe 가 한다(진짜 제약이 있는 곳).
    if len(args.symbols) > secrets.kis_ws_max_subscriptions:
        log.warning(
            "symbol count exceeds KIS websocket subscription cap; "
            "paper uses Alpaca quotes so this does not bind yet, "
            "but Phase 5 (KIS quotes) will reject it",
            symbols=len(args.symbols),
            cap=secrets.kis_ws_max_subscriptions,
        )

    broker = KISBroker(rest=rest, state=state, resolve_exchange=resolve_exchange)

    # 정규장 필터 (KIS_NOTES §4). `market.session: regular` 이면 캘린더를 만들어
    # **틱 집계와 워밍업 프리로드 양쪽에 같은 것을 넘긴다.** 두 경로가 갈리면
    # 워밍업 구간과 라이브 구간이 서로 다른 데이터로 지표를 계산한다.
    session_calendar: MarketCalendar | None = None
    if load_market_session(settings) == "regular":
        session_calendar = PmcCalendar(load_calendar_exchange(settings))

    feed = AlpacaFeed(
        secrets.alpaca_api_key, secrets.alpaca_api_secret, feed=secrets.alpaca_data_feed
    )
    # 전략이 TF 별 심볼을 알려주면 그대로 라우트를 만든다. 아니면 단일 라우트다.
    # 라우트가 하나여도 같은 구조를 쓴다 — 분기를 만들면 다중 TF 경로만 낡는다.
    tf_map = (
        strategy.timeframes()
        if isinstance(strategy, RoutedStrategy)
        else {args.tf: list(args.symbols)}
    )

    approval = ApprovalManager(
        base_url=rest_base, app_key=secrets.app_key, app_secret=secrets.app_secret
    )
    exec_ws = KisWsClient(url=ws_base, approval_key=approval.approval_key)

    limits = load_risk_limits(dict(settings))
    risk = RiskManager(limits, kill_switch_file=secrets.kill_switch_file)
    engine = LiveEngine(
        strategy,
        broker,
        NumpyIndicators(),
        initial_cash=args.cash,
        target_weight_pct=limits.max_position_pct,
        risk=risk,
        state_store=state,
        candles=_make_candles(),  # type: ignore[arg-type]  # 선택 포트 (D-015)
        talib_functions=_make_talib(),  # type: ignore[arg-type]  # 선택 포트
        patterns=_make_patterns(),  # type: ignore[arg-type]  # 선택 포트가 아니다
        fundamentals=_make_fundamentals(),  # type: ignore[arg-type]  # 선택 포트
        order_type=getattr(args, "order_type", OrderType.MARKETABLE_LIMIT),
        plans=getattr(args, "symbol_plans", None),
    )

    execution = settings.get("execution")
    interval = 30.0
    lookback = 7
    if isinstance(execution, dict):
        interval = float(execution.get("reconcile_interval_sec", 30))
        lookback = int(execution.get("startup_reconcile_days", 7))

    # 워밍업 프리로드(Phase 4-1 ①): 시세와 같은 Alpaca REST 로 최근 봉을 미리 받아
    # 첫 라이브 봉부터 신호가 나게 한다. 단일 심볼 엔진이므로 symbols[0] 를 쓴다
    # (다종목은 task ④). 워밍업이 없는 전략이면 조회 없이 건너뛴다.
    warmup_vendor = AlpacaVendor(
        secrets.alpaca_api_key, secrets.alpaca_api_secret, feed=secrets.alpaca_data_feed
    )

    routes: list[BarRoute] = []
    for tf, syms in tf_map.items():
        # 워밍업 개수는 **그 TF 종목들의 최댓값**이다. 전체 최댓값을 쓰면 5분봉이
        # 일봉 전략의 워밍업만큼 받아 조회가 쓸데없이 커진다.
        need = max(
            (strategy.warmup_of(s) for s in syms)
            if isinstance(strategy, RoutedStrategy)
            else [strategy.warmup_bars]
        )
        routes.append(
            BarRoute(
                source=_make_bar_source(tf, feed, secrets, settings, session_calendar),
                symbols=list(syms),
                tf=tf,
                preload=_make_warmup_preloader(
                    warmup_vendor, syms, tf, need, calendar=session_calendar
                ),
            )
        )

    return PaperSession(
        engine=engine,
        routes=routes,
        broker=broker,
        exec_ws=exec_ws,
        exec_tr_id=EXEC_TR_ID["paper"],
        exec_tr_key=secrets.kis_hts_id,
        reconcile_interval_sec=interval,
        startup_lookback_days=lookback,
        kill_switch_file=secrets.kill_switch_file,
        symbols=args.symbols,
    )


async def _run_paper_session(session: PaperSession) -> None:
    """세션을 돌린다. 킬스위치 파일·SIGINT 로 멈추고 우아하게 종료한다."""
    import contextlib
    import signal

    from qus.engine.paper import run_paper

    stop = asyncio.Event()

    async def kill_poller() -> None:
        while not stop.is_set():
            if session.kill_switch_file.exists():
                log.warning(
                    "kill switch file present; stopping", file=str(session.kill_switch_file)
                )
                stop.set()
                break
            await asyncio.sleep(1.0)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        # Windows asyncio 는 일부 시그널 핸들러를 지원하지 않는다. 지원 안 하면 넘어간다.
        with contextlib.suppress(NotImplementedError, AttributeError):
            loop.add_signal_handler(sig, stop.set)

    poller = asyncio.create_task(kill_poller())
    try:
        await run_paper(
            engine=session.engine,
            routes=session.routes,
            broker=session.broker,
            exec_ws=session.exec_ws,
            exec_tr_id=session.exec_tr_id,
            exec_tr_key=session.exec_tr_key,
            stop=stop,
            reconcile_interval_sec=session.reconcile_interval_sec,
            startup_lookback_days=session.startup_lookback_days,
        )
    finally:
        poller.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await poller


def _pid_alive(pid: int) -> bool:
    """해당 PID 가 살아있는지. 크래시로 남은 스테일 락을 구분하기 위함."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        _PROCESS_QUERY_LIMITED = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(_PROCESS_QUERY_LIMITED, False, pid)
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return False
    import os

    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _acquire_single_instance(lock: Path) -> None:
    """한 계좌 = 한 세션 (SPEC §2). 이미 살아있는 세션이 있으면 시작을 거부한다.

    두 세션이 뜨면 KIS appkey·Alpaca 연결이 충돌해 헷갈리는 에러가 난다(실측 2026-07-24).
    여기서 명확히 막는다. 크래시로 남은 스테일 락은 PID 가 죽어 있으면 덮어쓴다.
    """
    import os

    lock.parent.mkdir(parents=True, exist_ok=True)
    if lock.exists():
        try:
            pid = int(lock.read_text().strip())
        except (ValueError, OSError):
            pid = -1
        if _pid_alive(pid):
            raise ConfigError(
                f"이미 paper 세션이 실행 중이다 (PID {pid}). 한 계좌에 한 세션만 (SPEC §2). "
                f"아니라면 {lock} 를 지우고 다시 실행할 것"
            )
        log.warning("stale paper lock; overwriting", lock=str(lock), dead_pid=pid)
    lock.write_text(str(os.getpid()))


def _make_duckdb_repo() -> BarRepository:
    """DuckDB 저장소를 **새로** 연다. 호출부가 닫을 책임을 진다.

    `build_context` 의 `make_repo` 와 같은 설정을 쓰되, 대시보드처럼 오래 떠 있는
    프로세스가 락을 붙잡지 않도록 매번 새로 만든다.
    """
    from qus.adapters.store.duckdb_repo import DuckDBBarRepository

    secrets = Secrets()
    duckdb_path = Path(secrets.duckdb_path)
    duckdb_path.parent.mkdir(parents=True, exist_ok=True)
    return DuckDBBarRepository(
        parquet_root=Path(secrets.data_dir) / "parquet",
        duckdb_path=duckdb_path,
    )


@contextmanager
def _kis_broker_session(secrets: Secrets, settings: Mapping[str, Any]) -> Iterator[object]:
    """대시보드 수동 주문용 KIS 브로커를 **한 요청 동안만** 연다.

    **`KIS_ENV` 가 가리키는 도메인으로만 간다.** URL 을 코드에 박지 않는다
    (KIS_NOTES §8) — `.env` 의 `KIS_ENV` 가 paper/live 를 정하고, 여기서는 그
    값으로 설정에서 도메인을 고를 뿐이다.

    컨텍스트 매니저인 이유: `SqliteStateStore` 의 sqlite3 연결이 만들어진 스레드에
    묶이는데 대시보드는 요청마다 스레드가 다르다 (`web/server.py` 의 `broker()`
    docstring). 매번 열고 닫는다.

    **`recover()` 를 반드시 부른다.** 새 브로커는 메모리가 비어 있어 그냥 두면
    UNKNOWN 주문이 있던 심볼이 열려 버린다 — 중복 체결로 가는 길이다
    (ARCHITECTURE §7).
    """
    from qus.adapters.broker.kis_broker import KISBroker
    from qus.adapters.kis.auth import TokenManager
    from qus.adapters.kis.ratelimit import TokenBucket
    from qus.adapters.kis.rest import KisRestClient
    from qus.adapters.store.sqlite_state import SqliteStateStore
    from qus.exchanges import load_exchange_resolver

    kis = settings.get("kis")
    if not isinstance(kis, dict):
        raise ConfigError("설정에 kis 섹션이 없다")
    rest_base = kis["rest"]["live_base" if secrets.kis_env == "live" else "paper_base"]

    bucket = TokenBucket(float(secrets.kis_rate_limit_per_sec), capacity=1)
    state = SqliteStateStore(secrets.state_db_path)
    try:
        token = TokenManager(
            base_url=rest_base,
            app_key=secrets.app_key,
            app_secret=secrets.app_secret,
            state=state,
            rate_limiter=bucket,
        )
        rest = KisRestClient(
            base_url=rest_base,
            app_key=secrets.app_key,
            app_secret=secrets.app_secret,
            env=secrets.kis_env,
            cano=secrets.account_no,
            acnt_prdt_cd=(
                secrets.kis_live_account_product_code
                if secrets.kis_env == "live"
                else secrets.kis_paper_account_product_code
            ),
            token=token,
            rate_limiter=bucket,
        )
        broker = KISBroker(rest=rest, state=state, resolve_exchange=load_exchange_resolver())
        # 살아있던 주문(미체결·UNKNOWN)을 복원한다. 안 하면 새 브로커가
        # UNKNOWN 을 잊고 그 심볼에 신규 주문을 허용한다 (docstring 참고).
        broker.recover()
        yield broker
    finally:
        state.close()


def _cmd_web(args: argparse.Namespace, ctx: CliContext) -> int:
    """로컬 대시보드.

    수동 주문 버튼이 있지만 **게이트는 하나도 풀려 있지 않다** — `qus.web.trading`
    이 환경 일치·실계좌 게이트·킬스위치·거래소·주문당 금액·확인 문구를 서버에서
    강제한다. 세션(전략 자동매매) 시작·중지는 여전히 CLI 전용이다.
    """
    from qus.adapters.calendar.pmc_calendar import PmcCalendar
    from qus.exchanges import DEFAULT_EXCHANGES_PATH
    from qus.groups import DEFAULT_GROUP_DIR
    from qus.presets import DEFAULT_PRESET_DIR
    from qus.universe import DEFAULT_UNIVERSE_PATH
    from qus.web.server import DashboardServer, serve, start_supervisor

    secrets = Secrets()
    dashboard = DashboardServer(
        secrets=secrets,
        settings=dict(ctx.settings),
        registry=_STRATEGIES,
        # 저장소는 대시보드가 **처음 필요할 때** 연다. 띄우는 것만으로 DuckDB 를
        # 잡으면 실행 중인 페이퍼 세션과 파일 락이 충돌한다.
        # **요청마다 새 연결을 만든다.** 공유 lazy repo 를 넘기면 첫 백테스트 이후
        # 대시보드가 DuckDB 락을 계속 쥐고 있어 `cli backtest`·`data sync` 가
        # 막힌다(실측). 서버가 쓰고 나서 닫는다.
        repo_factory=_make_duckdb_repo,
        calendar=PmcCalendar(),
        report_dir=args.report,
        exchanges_path=DEFAULT_EXCHANGES_PATH,
        universe_path=DEFAULT_UNIVERSE_PATH,
        preset_dir=DEFAULT_PRESET_DIR,
        group_dir=DEFAULT_GROUP_DIR,
        # 브로커는 **주문 탭을 실제로 쓸 때** 만들어진다. 대시보드를 띄우는 것만으로
        # KIS 토큰을 발급받지 않는다.
        broker_factory=lambda: _kis_broker_session(secrets, ctx.settings),
        now=ctx.now,
    )
    httpd = serve(dashboard, host=args.host, port=args.port)
    # 자동매매 세션이 죽으면 되살린다. **대시보드가 떠 있는 동안만** 동작한다 —
    # PC 를 꺼도 도는 것은 이 계층이 아니라 서버(VPS)의 일이다.
    start_supervisor(dashboard)
    # server_address 는 IPv4/IPv6 에 따라 타입이 갈린다. 표시용으로 문자열 고정.
    host, port = str(httpd.server_address[0]), httpd.server_address[1]

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        # 계좌 상태·설정이 보이는 화면이다. 굳이 열었다면 알고 있어야 한다.
        log.warning("dashboard bound to a non-local address", host=args.host)

    ctx.out.write(
        "\n".join(
            [
                f"dashboard  http://{host}:{port}",
                "  조회 · 전략 만들기 · 수동 주문 · 자동매매 그룹 시작/중지.",
                "  백테스트는 자바가 한다 (D-019). 여기서는 그 결과를 가져온다.",
                "  ★ 떠 있는 동안 죽은 세션을 되살린다 — 끄면 되살리지 못한다.",
                f"  리포트 디렉터리: {args.report}",
                "  멈추려면 Ctrl+C.",
                "",
            ]
        )
    )
    ctx.out.flush()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log.info("dashboard interrupted by user")
        ctx.out.write("\n대시보드를 종료했습니다 (Ctrl+C).\n")
        ctx.out.flush()
    finally:
        httpd.shutdown()
        httpd.server_close()
    return 0


def _cmd_paper(args: argparse.Namespace, ctx: CliContext) -> int:
    secrets = Secrets()
    lock = Path(secrets.data_dir) / "paper.lock"
    _acquire_single_instance(lock)  # 중복 세션 거부 (SPEC §2)
    try:
        session = _build_paper(args, secrets, ctx.settings)

        # 사람에게 무엇을 하려는지 분명히 알린다 — 이 명령은 모의계좌에 실제 주문을 낸다.
        ctx.out.write(
            "\n".join(
                [
                    f"paper  {args.strategy}  {','.join(session.symbols)}  "
                    f"{','.join(sorted({r.tf.value for r in session.routes}))}",
                    f"  KIS_ENV=paper (모의계좌), 시세=Alpaca, 체결통보=KIS {session.exec_tr_id}",
                    f"  reconcile {session.reconcile_interval_sec:.0f}s",
                    f"  kill switch: {session.kill_switch_file}",
                    "  모의계좌에 실제 주문을 제출한다. 멈추려면 Ctrl+C 또는 킬스위치 파일.",
                    "",
                ]
            )
        )
        ctx.out.flush()

        try:
            asyncio.run(_run_paper_session(session))
        except KeyboardInterrupt:
            # Ctrl+C: run_paper 의 finally 가 이미 우아하게 종료(스냅샷 저장·연결 닫기)했다.
            # 트레이스백 대신 한 줄로 끝낸다.
            log.info("paper interrupted by user")
            ctx.out.write("\npaper 세션을 종료했습니다 (Ctrl+C).\n")
            ctx.out.flush()
    finally:
        lock.unlink(missing_ok=True)
    return 0


# ----------------------------------------------------------------------
# 진입점
# ----------------------------------------------------------------------
def run(argv: Sequence[str] | None = None, *, context: CliContext | None = None) -> int:
    """CLI 를 실행하고 종료 코드를 돌려준다.

    `context` 를 주면 그것을 쓴다(테스트 주입 통로). 인자 오류는 argparse 가
    종료 코드 2 로 `SystemExit` 을 던지며, 도메인 오류는 1 이다.
    """
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        ctx = context if context is not None else build_context(args)
        # ★ 파일 로그를 여기서 켠다 (프로세스 가장자리, 한 번만).
        #   세션은 대시보드가 자식 프로세스로 띄우며 표준 출력을 물려받는다 —
        #   대시보드 콘솔을 닫으면 그 출력이 사라져, 새벽에 죽은 이유를 알 수
        #   없었다(실측 2026-07-30·07-31). 실패해도 예외를 올리지 않는다.
        log_path = from_settings(dict(ctx.settings), command=str(args.command))
        # 유효 설정을 시작 시 한 번 남긴다. 비밀은 이미 마스킹돼 있다 (D-005).
        log.info("effective config", log_file=str(log_path or "-"), **dict(ctx.effective_config))

        # [막아둠] 백테스트는 자바가 한다. `_cmd_backtest` 와 함께 막았다.
        #         if args.command == "backtest":
        #             return _cmd_backtest(args, ctx)
        if args.command == "paper":
            return _cmd_paper(args, ctx)
        if args.command == "web":
            return _cmd_web(args, ctx)
        if args.command == "data" and args.data_command == "sync":
            return _cmd_data_sync(args, ctx)
    except QusError as exc:
        # 도메인 예외는 스택트레이스 대신 한 줄로. 사용자가 고칠 수 있는 오류들이다.
        log.error("command failed", command=args.command, error=type(exc).__name__, detail=str(exc))
        sys.stderr.write(f"error: {exc}\n")
        return 1

    # 서브커맨드는 required 라 여기 올 수 없다. 새 명령을 붙이고 배선을 잊으면 여기서 걸린다.
    parser.error(f"unhandled command: {args.command}")


def main() -> None:
    """`python -m qus.cli` 진입점."""
    sys.exit(run())


if __name__ == "__main__":
    main()
