"""`src/qus/cli.py` 단위 테스트.

**네트워크를 쓰지 않는다.** 가짜 `BarVendor` / `BarRepository` 를 `CliContext` 로
주입해 CLI 의 결정(구간 계산·실패 처리·종료 코드)만 검증한다.
"""

import dataclasses
import io
from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from qus.cli import CliContext, build_parser, run
from qus.core.errors import VendorError
from qus.core.models import Bar, Timeframe

REPO_ROOT = Path(__file__).resolve().parents[2]


# ----------------------------------------------------------------------
# 가짜 어댑터
# ----------------------------------------------------------------------
def make_bar(symbol: str, ts: datetime, tf: Timeframe = Timeframe.D1) -> Bar:
    return Bar(
        symbol=symbol,
        ts=ts,
        tf=tf,
        open=Decimal("10"),
        high=Decimal("11"),
        low=Decimal("9"),
        close=Decimal("10.5"),
        volume=Decimal("100"),
    )


class FakeVendor:
    """요청 구간을 기록하는 가짜 벤더."""

    def __init__(
        self,
        *,
        name: str = "fake",
        supported: tuple[Timeframe, ...] = (Timeframe.D1,),
        failing: tuple[str, ...] = (),
        bars: int = 1,
    ) -> None:
        self._name = name
        self._supported = supported
        self._failing = failing
        self._bars = bars
        # (symbol, tf, start, end) 요청 기록. 증분 구간 검증에 쓴다.
        self.calls: list[tuple[str, Timeframe, datetime, datetime]] = []

    @property
    def name(self) -> str:
        return self._name

    def supports(self, tf: Timeframe) -> bool:
        return tf in self._supported

    async def fetch(self, symbol: str, tf: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        self.calls.append((symbol, tf, start, end))
        if symbol in self._failing:
            raise VendorError(f"fake vendor refused {symbol}")
        return [make_bar(symbol, start, tf) for _ in range(self._bars)]


class FakeRepo:
    """마지막 봉 시각만 흉내 내는 가짜 저장소."""

    def __init__(self, last: dict[tuple[str, Timeframe], datetime] | None = None) -> None:
        self._last = last or {}
        self.upserts: list[tuple[int, str]] = []

    def load(self, symbol: str, tf: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        return []

    def upsert(self, bars: Iterable[Bar], source: str) -> int:
        stored = len(list(bars))
        self.upserts.append((stored, source))
        return stored

    def last_ts(self, symbol: str, tf: Timeframe) -> datetime | None:
        return self._last.get((symbol, tf))

    def resync_adjusted(self, symbol: str) -> int:
        raise NotImplementedError


NOW = datetime(2026, 7, 23, 12, 0, tzinfo=UTC)
#: `--tf 1d` 에서 진행 중인 오늘 봉은 제외되므로 상한은 오늘 UTC 자정이다.
EXPECTED_END = datetime(2026, 7, 23, tzinfo=UTC)


def make_context(repo: FakeRepo, vendor: FakeVendor, out: io.StringIO | None = None) -> CliContext:
    return CliContext(
        repo=repo,
        vendor_factory=lambda tf: vendor,
        now=lambda: NOW,
        out=out if out is not None else io.StringIO(),
        effective_config={"kis_env": "paper"},
    )


# ----------------------------------------------------------------------
# 인자 파싱
# ----------------------------------------------------------------------
def test_parses_symbol_list_and_timeframe():
    args = build_parser().parse_args(
        ["data", "sync", "--symbols", "aapl,MSFT", "--tf", "1d", "--from", "2015-01-01"]
    )

    assert args.symbols == ["AAPL", "MSFT"]
    assert args.tf is Timeframe.D1
    assert args.from_date == datetime(2015, 1, 1, tzinfo=UTC)
    assert args.full is False


def test_unknown_timeframe_is_rejected(capsys):
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(["data", "sync", "--symbols", "AAPL", "--tf", "2d"])

    assert exc.value.code == 2
    stderr = capsys.readouterr().err
    assert "2d" in stderr
    assert "1d" in stderr  # 유효한 값을 알려준다


def test_empty_symbols_is_rejected(capsys):
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(["data", "sync", "--symbols", " , ", "--tf", "1d"])

    assert exc.value.code == 2
    assert "symbol" in capsys.readouterr().err.lower()


def test_bad_from_date_is_rejected(capsys):
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(
            ["data", "sync", "--symbols", "AAPL", "--tf", "1d", "--from", "2015/01/01"]
        )

    assert exc.value.code == 2
    assert "YYYY-MM-DD" in capsys.readouterr().err


# ----------------------------------------------------------------------
# 증분 수집
# ----------------------------------------------------------------------
def test_resumes_after_last_stored_bar():
    repo = FakeRepo({("AAPL", Timeframe.D1): datetime(2020, 1, 10, tzinfo=UTC)})
    vendor = FakeVendor()

    code = run(
        ["data", "sync", "--symbols", "AAPL", "--tf", "1d", "--from", "2015-01-01"],
        context=make_context(repo, vendor),
    )

    assert code == 0
    assert vendor.calls == [("AAPL", Timeframe.D1, datetime(2020, 1, 11, tzinfo=UTC), EXPECTED_END)]


def test_from_wins_when_it_is_later_than_last_bar():
    repo = FakeRepo({("AAPL", Timeframe.D1): datetime(2020, 1, 10, tzinfo=UTC)})
    vendor = FakeVendor()

    run(
        ["data", "sync", "--symbols", "AAPL", "--tf", "1d", "--from", "2024-03-01"],
        context=make_context(repo, vendor),
    )

    assert vendor.calls[0][2] == datetime(2024, 3, 1, tzinfo=UTC)


def test_full_refetches_from_the_given_date():
    repo = FakeRepo({("AAPL", Timeframe.D1): datetime(2020, 1, 10, tzinfo=UTC)})
    vendor = FakeVendor()

    run(
        ["data", "sync", "--symbols", "AAPL", "--tf", "1d", "--from", "2015-01-01", "--full"],
        context=make_context(repo, vendor),
    )

    assert vendor.calls[0][2] == datetime(2015, 1, 1, tzinfo=UTC)


def test_skips_symbol_that_is_already_up_to_date():
    # 마지막 봉이 이미 어제(=마지막 마감 봉)라 받을 구간이 없다.
    repo = FakeRepo({("AAPL", Timeframe.D1): datetime(2026, 7, 22, tzinfo=UTC)})
    vendor = FakeVendor()
    out = io.StringIO()

    code = run(
        ["data", "sync", "--symbols", "AAPL", "--tf", "1d"],
        context=make_context(repo, vendor, out),
    )

    assert code == 0
    assert vendor.calls == []
    assert "up to date" in out.getvalue()


def test_stores_bars_with_the_vendor_name_as_source():
    repo = FakeRepo()
    vendor = FakeVendor(name="yfinance", bars=3)

    run(
        ["data", "sync", "--symbols", "AAPL", "--tf", "1d", "--from", "2024-01-01"],
        context=make_context(repo, vendor),
    )

    assert repo.upserts == [(3, "yfinance")]


# ----------------------------------------------------------------------
# 실패 처리
# ----------------------------------------------------------------------
def test_one_failing_symbol_does_not_stop_the_others():
    repo = FakeRepo()
    vendor = FakeVendor(failing=("AAPL",))
    out = io.StringIO()

    code = run(
        ["data", "sync", "--symbols", "AAPL,MSFT", "--tf", "1d", "--from", "2024-01-01"],
        context=make_context(repo, vendor, out),
    )

    assert code == 1
    assert [call[0] for call in vendor.calls] == ["AAPL", "MSFT"]
    assert repo.upserts == [(1, "fake")]  # MSFT 만 저장됐다
    summary = out.getvalue()
    assert "AAPL" in summary
    assert "MSFT" in summary
    assert "failed" in summary.lower()


def test_unsupported_timeframe_fails_clearly(capsys):
    repo = FakeRepo()
    vendor = FakeVendor(name="yfinance", supported=(Timeframe.D1,))

    code = run(
        ["data", "sync", "--symbols", "AAPL", "--tf", "5m"],
        context=make_context(repo, vendor),
    )

    assert code == 1
    assert vendor.calls == []
    stderr = capsys.readouterr().err
    assert "yfinance" in stderr
    assert "5m" in stderr


# ----------------------------------------------------------------------
# 비밀 유출
# ----------------------------------------------------------------------
def test_stdout_never_contains_api_keys(monkeypatch, tmp_path, capsys):
    """실제 설정 로딩 경로로 컨텍스트를 만들고, stdout 에 키가 없는지 본다."""
    secret = "SUPERSECRETKEY123"
    monkeypatch.setenv("ALPACA_API_KEY", secret)
    monkeypatch.setenv("ALPACA_API_SECRET", secret)
    monkeypatch.setenv("KIS_PAPER_APP_KEY", secret)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DUCKDB_PATH", str(tmp_path / "qus.duckdb"))

    from qus.cli import build_context  # 실제 배선을 쓰는 경로

    argv = [
        "--config",
        str(REPO_ROOT / "config" / "settings.yaml"),
        "data",
        "sync",
        "--symbols",
        "AAPL",
        "--tf",
        "1d",
    ]
    args = build_parser().parse_args(argv)
    out = io.StringIO()
    context = dataclasses.replace(
        build_context(args),
        vendor_factory=lambda tf: FakeVendor(),  # 네트워크를 타지 않는다
        now=lambda: NOW,
        out=out,
    )

    # 유효 설정 로그(structlog 기본 출력은 stdout 이다)까지 포함해 검사한다.
    code = run(argv, context=context)

    assert code == 0
    assert secret not in out.getvalue()
    captured = capsys.readouterr()
    assert secret not in captured.out
    assert secret not in captured.err


# ----------------------------------------------------------------------
# backtest 명령 (팀장 추가)
# ----------------------------------------------------------------------
def test_param_은_YAML_스칼라_규칙을_따른다():
    """CLI 가 나름의 타입 규칙을 발명하지 않는다.

    전략 파라미터는 원래 config/strategies/*.yaml 에서 오므로, 같은 값이
    CLI 로 들어올 때도 같은 타입이어야 한다.
    """
    from qus.cli import _parse_params

    got = _parse_params(["fast=20", "ratio=1.5", "flag=true", "name=abc"])
    assert got == {"fast": 20, "ratio": 1.5, "flag": True, "name": "abc"}
    assert isinstance(got["fast"], int)
    assert not isinstance(got["fast"], bool)


def test_param_형식이_틀리면_거부된다():
    from qus.cli import _parse_params
    from qus.core.errors import ConfigError as _ConfigError

    for bad in ["fast", "=20", ""]:
        with pytest.raises(_ConfigError):
            _parse_params([bad])


def test_빈_값은_빈_문자열로_남는다():
    """yaml.safe_load('') 는 None 이다. None 을 파라미터로 넘기면 전략이 헷갈린다."""
    from qus.cli import _parse_params

    assert _parse_params(["note="]) == {"note": ""}


# [막아둠] backtest 명령 테스트 2개.
#
# `_cmd_backtest` 와 backtest 서브커맨드를 주석 처리했으므로 여기도 함께 막는다.
# 위의 `_parse_params` 테스트들은 `paper` 도 쓰는 것이라 그대로 둔다.
#
# 되살릴 때: `src/qus/cli.py` 의 주석을 걷고 아래 주석도 걷으면 된다.
# def test_알_수_없는_전략은_거부된다():
#     from qus.cli import build_parser
#     from qus.core.errors import ConfigError as _ConfigError
#
#     args = build_parser().parse_args(
#         ["backtest", "--strategy", "없는전략", "--symbol", "AAPL", "--tf", "1d"]
#     )
#     from qus.cli import _cmd_backtest
#
#     with pytest.raises(_ConfigError, match="알 수 없는 전략"):
#         _cmd_backtest(args, make_context(FakeRepo(), FakeVendor()))
#
#
# def test_저장된_봉이_없으면_명확히_실패한다():
#     """조용히 빈 결과를 내면 '전략이 신호를 안 냈다' 와 구별되지 않는다."""
#     from qus.cli import _cmd_backtest, build_parser
#     from qus.core.errors import ConfigError as _ConfigError
#
#     args = build_parser().parse_args(
#         ["backtest", "--strategy", "sma_cross", "--symbol", "ZZZZ", "--tf", "1d"]
#     )
#     with pytest.raises(_ConfigError, match="저장된 봉이 없다"):
#         _cmd_backtest(args, make_context(FakeRepo(), FakeVendor()))
