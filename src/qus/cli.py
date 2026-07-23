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
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, TextIO

import structlog
import yaml

from qus.config import Secrets, describe, load_yaml
from qus.core.clock import ensure_utc, floor_to_timeframe, next_bar_open
from qus.core.errors import ConfigError, QusError
from qus.core.models import Bar, Timeframe
from qus.core.ports import BarRepository, BarVendor

log = structlog.get_logger(__name__)

#: 비밀이 아닌 설정. `.env` 가 아니라 여기 산다 (D-005).
DEFAULT_CONFIG_PATH = Path("config/settings.yaml")

#: `--from` 이 없고 저장된 봉도 없을 때의 시작점.
#: 고정 상수인 이유: "now - 10년" 으로 두면 같은 명령이 날마다 다른 구간을 받는다.
DEFAULT_START = datetime(2015, 1, 1, tzinfo=UTC)

#: 타임프레임 → 그 타임프레임을 담당하는 벤더 설정 키 (D-009).
VendorFactory = Callable[[Timeframe], BarVendor]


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

    backtest = commands.add_parser(
        "backtest",
        help="저장된 봉으로 전략을 백테스트하고 리포트를 만든다",
    )
    backtest.add_argument("--strategy", required=True, help="전략 이름 (sma_cross | rsi_reversion)")
    backtest.add_argument("--symbol", required=True, help="종목 (예: AAPL)")
    backtest.add_argument("--tf", required=True, type=_parse_timeframe, help="타임프레임 (예: 1d)")
    backtest.add_argument("--from", dest="from_date", type=_parse_date, help="시작일 (UTC 자정)")
    backtest.add_argument("--to", dest="to_date", type=_parse_date, help="종료일 (미포함)")
    backtest.add_argument(
        "--cash", type=Decimal, default=Decimal("100000"), help="초기 자산 USD (기본 100000)"
    )
    backtest.add_argument(
        "--param",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="전략 파라미터. 여러 번 쓸 수 있다 (예: --param fast=20 --param slow=60)",
    )
    backtest.add_argument(
        "--report",
        type=Path,
        default=Path("./reports"),
        help="리포트 HTML 을 쓸 디렉터리 (기본: ./reports)",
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


def build_context(args: argparse.Namespace) -> CliContext:
    """실행용 기본 배선. 테스트는 이 함수를 거치지 않고 가짜를 넣는다."""
    # DuckDB/pyarrow 도 여기서만 필요하다. 위 `_create_vendor` 와 같은 이유로 지역 import.
    from qus.adapters.store.duckdb_repo import DuckDBBarRepository

    secrets = Secrets()
    settings = load_yaml(args.config)

    duckdb_path = Path(secrets.duckdb_path)
    duckdb_path.parent.mkdir(parents=True, exist_ok=True)
    repo = DuckDBBarRepository(
        parquet_root=Path(secrets.data_dir) / "parquet",
        duckdb_path=duckdb_path,
    )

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
}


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


def _cmd_backtest(args: argparse.Namespace, ctx: CliContext) -> int:
    # 무거운 것들은 이 명령에서만 필요하다. data sync 가 지연 없이 뜨게 지역 import.
    import importlib

    from qus.adapters.broker.sim_broker import SimBroker, SimCosts
    from qus.adapters.indicators.numpy_set import NumpyIndicators
    from qus.engine.backtest import BacktestEngine
    from qus.research.report import build_metrics, render_html

    name: str = args.strategy
    if name not in _STRATEGIES:
        raise ConfigError(f"알 수 없는 전략이다: {name!r} ({' | '.join(sorted(_STRATEGIES))})")

    tf: Timeframe = args.tf
    symbol: str = args.symbol.strip().upper()
    start = args.from_date or datetime(1970, 1, 1, tzinfo=UTC)
    # 진행 중인 봉은 백테스트에 넣지 않는다 (규칙 5).
    end = args.to_date or floor_to_timeframe(ensure_utc(ctx.now()), tf)

    bars = ctx.repo.load(symbol, tf, start, end)
    if not bars:
        raise ConfigError(
            f"저장된 봉이 없다: {symbol} {tf.value} {start.date()}~{end.date()} "
            "(먼저 `data sync` 로 수집할 것)"
        )

    module, cls_name = _STRATEGIES[name]
    strategy_cls = getattr(importlib.import_module(module), cls_name)
    strategy = strategy_cls(params=_parse_params(args.param), timeframe=tf)

    result = BacktestEngine(
        strategy,
        SimBroker(costs=SimCosts.from_settings(ctx.settings)),
        NumpyIndicators(),
        initial_cash=args.cash,
    ).run(bars)

    metrics = build_metrics(result)
    out_dir: Path = args.report
    out_dir.mkdir(parents=True, exist_ok=True)
    html = render_html(result, metrics, out_dir / f"{symbol}_{name}_{tf.value}.html")

    ctx.out.write(
        "\n".join(
            [
                f"{name} {symbol} {tf.value}  bars={len(bars)}  "
                f"{bars[0].ts.date()}~{bars[-1].ts.date()}",
                f"  fills          {result.fill_count}  (rejections {len(result.rejections)})",
                f"  equity         ${result.initial_cash} -> ${result.final_equity:.2f}",
                f"  total return   {result.total_return_pct:.2f}%",
                f"  CAGR / Sharpe  {metrics.cagr:.2%} / {metrics.sharpe:.2f}",
                f"  MDD / win rate {metrics.max_drawdown:.2%} / {metrics.win_rate:.1%}",
                f"  digest         {result.digest()}",
                f"  report         {html}",
                "",
            ]
        )
    )
    ctx.out.flush()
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
        # 유효 설정을 시작 시 한 번 남긴다. 비밀은 이미 마스킹돼 있다 (D-005).
        log.info("effective config", **dict(ctx.effective_config))

        if args.command == "backtest":
            return _cmd_backtest(args, ctx)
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
