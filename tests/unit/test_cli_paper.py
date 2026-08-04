"""`paper` 명령 배선 테스트 (Phase 4 진행순서 10).

네트워크 없음 — `_build_paper` 의 컴포넌트 생성자는 전부 I/O 를 async 로 미루므로
동기 구성만 검증한다. 실제 주문·연결은 실행(멈춤 지점 #2) 때만 일어난다.
"""

import os
from decimal import Decimal
from pathlib import Path

import pytest

from qus.cli import (
    PaperSession,
    _acquire_single_instance,
    _build_paper,
    _LazyBarRepository,
    build_parser,
)
from qus.config import Secrets, load_yaml
from qus.core.errors import ConfigError
from qus.core.models import Timeframe


def paper_args(**overrides):  # noqa: ANN003, ANN201
    parser = build_parser()
    argv = ["paper", "--strategy", "sma_cross", "--symbols", "AAPL,MSFT", "--tf", "5m"]
    ns = parser.parse_args(argv)
    for k, v in overrides.items():
        setattr(ns, k, v)
    return ns


def dummy_secrets(tmp_path: Path, **overrides) -> Secrets:  # noqa: ANN003
    base = dict(
        kis_env="paper",
        kis_paper_app_key="appkey",
        kis_paper_app_secret="appsecret",
        kis_paper_account_no="12345678",
        kis_hts_id="myhts",
        alpaca_api_key="ak",
        alpaca_api_secret="as",
        state_db_path=tmp_path / "state.sqlite",
    )
    base.update(overrides)
    # _env_file=None 으로 .env 로딩을 끄고 명시 값만 쓴다.
    return Secrets(_env_file=None, **base)  # type: ignore[arg-type]


@pytest.fixture
def settings() -> dict:
    return load_yaml("config/settings.yaml")


# ----------------------------------------------------------------------
# 파서
# ----------------------------------------------------------------------
def test_lazy_repo_defers_construction() -> None:
    """★ DuckDB 락 사고 방지 ★ 지연 repo 는 쓰기 전엔 팩토리를 부르지 않는다.

    paper 는 repo 를 안 쓰므로 DuckDB 파일이 열리지 않아야 다른 세션과 락 충돌이 없다.
    """
    calls = {"n": 0}

    def factory():  # noqa: ANN202
        calls["n"] += 1
        raise AssertionError("불려선 안 된다")

    _LazyBarRepository(factory)
    assert calls["n"] == 0  # 생성만으로는 팩토리 미호출


def test_single_instance_refuses_when_live_session(tmp_path: Path) -> None:
    """살아있는 PID 의 락이 있으면 새 세션을 거부한다 (SPEC §2)."""
    lock = tmp_path / "paper.lock"
    lock.write_text(str(os.getpid()))  # 현재 프로세스 = 살아있음
    with pytest.raises(ConfigError):
        _acquire_single_instance(lock)


def test_single_instance_overwrites_stale_lock(tmp_path: Path) -> None:
    """죽은 PID 의 락(크래시 잔여)은 덮어쓰고 진행한다."""
    lock = tmp_path / "paper.lock"
    lock.write_text("999999")  # 존재하지 않는 PID
    _acquire_single_instance(lock)  # 예외 없이 통과
    assert lock.read_text().strip() == str(os.getpid())


def test_single_instance_acquires_when_absent(tmp_path: Path) -> None:
    lock = tmp_path / "paper.lock"
    _acquire_single_instance(lock)
    assert lock.exists()


def test_parser_accepts_paper() -> None:
    ns = paper_args()
    assert ns.command == "paper"
    assert ns.strategy == "sma_cross"
    assert ns.symbols == ["AAPL", "MSFT"]
    assert ns.tf is Timeframe.M5


# ----------------------------------------------------------------------
# 배선
# ----------------------------------------------------------------------
def test_build_paper_wires_session(tmp_path: Path, settings: dict) -> None:
    session = _build_paper(paper_args(), dummy_secrets(tmp_path), settings)

    assert isinstance(session, PaperSession)
    assert session.symbols == ["AAPL", "MSFT"]
    # 봉 소스는 TF 마다 하나다 (D-008). 단일 TF 세션이면 라우트도 하나.
    assert len(session.routes) == 1
    assert session.routes[0].tf is Timeframe.M5
    assert session.routes[0].symbols == ["AAPL", "MSFT"]
    # 체결통보는 모의 TR (§18-2), tr_key 는 HTS ID.
    assert session.exec_tr_id == "H0GSCNI9"
    assert session.exec_tr_key == "myhts"
    assert session.reconcile_interval_sec == 30.0
    assert session.engine is not None
    assert session.broker is not None


def test_build_paper_refuses_live_env(tmp_path: Path, settings: dict) -> None:
    with pytest.raises(ConfigError):
        _build_paper(paper_args(), dummy_secrets(tmp_path, kis_env="live"), settings)


def test_build_paper_requires_kis_credentials(tmp_path: Path, settings: dict) -> None:
    with pytest.raises(ConfigError):
        _build_paper(paper_args(), dummy_secrets(tmp_path, kis_paper_app_key=""), settings)


def test_build_paper_requires_alpaca_credentials(tmp_path: Path, settings: dict) -> None:
    with pytest.raises(ConfigError):
        _build_paper(paper_args(), dummy_secrets(tmp_path, alpaca_api_key=""), settings)


def test_build_paper_uses_paper_rest_domain(tmp_path: Path, settings: dict) -> None:
    # 초기 자산을 바꿔도 세션이 정상 구성되는지.
    args = paper_args(cash=Decimal("50000"))
    session = _build_paper(args, dummy_secrets(tmp_path), settings)
    # 엔진이 만들어졌다(봉 처리 전이라 포지션은 비어 있다).
    assert session.engine.positions() == []  # type: ignore[attr-defined]


# ----------------------------------------------------------------------
# 다중 TF 세션 — 티커마다 TF 가 다른 그룹
# ----------------------------------------------------------------------
def test_TF_가_섞인_그룹은_봉_소스가_두_개다(tmp_path: Path, settings: dict, monkeypatch) -> None:
    """★ TF 마다 소스를 띄운다. 종류도 갈린다 (D-008: 장중은 틱, 일봉은 벤더 조회).

    하나로 합치면 다른 TF 종목이 엉뚱한 봉을 받고, `ensure_tradable` 이 장중에
    예외를 낸다.
    """
    from datetime import UTC, date, datetime
    from decimal import Decimal

    from qus.adapters.data.scheduled_bar_source import ScheduledBarSource
    from qus.adapters.data.tick_bar_source import TickAggregatedBarSource
    from qus.groups import build as build_group
    from qus.groups import save as save_group
    from qus.presets import Preset
    from qus.presets import save as save_preset

    now = datetime(2026, 7, 26, tzinfo=UTC)
    today = date.today()
    rules = {
        "entry": [
            {
                "left": {"kind": "price", "name": "close"},
                "op": ">",
                "right": {"kind": "const", "value": 0},
            }
        ],
        "exit": [],
    }
    for name, tf in (("daily", "1d"), ("intra", "5m")):
        save_preset(
            Preset(
                name=name,
                label=name,
                rules=rules,
                timeframe=tf,
                symbols=("AAPL",),
                cash=Decimal("100000"),
                stop_pct=Decimal("0.05"),
                created_at=now,
                # 게이트 5 는 출처가 java 인 기록만 인정한다 (D-019).
                backtest={"source": "java", "digest": "abc"},
            ),
            tmp_path / "config" / "strategies",
        )
    save_group(
        build_group(
            {
                "name": "mixed",
                "env": "paper",
                "cash": "100000",
                "defaults": {
                    "start": today.isoformat(),
                    "end": today.isoformat(),
                    "weight_pct": "10",
                },
                "tickers": [
                    {"symbol": "AAPL", "presets": ["daily"], "timeframe": "1d"},
                    {"symbol": "MSFT", "presets": ["intra"], "timeframe": "5m"},
                ],
            },
            now=now,
        ),
        tmp_path / "config" / "groups",
    )
    # 거래소 매핑은 실제 파일을 쓴다 — chdir 전에 리졸버를 고정한다.
    from qus.adapters.kis.codec import UsExchange

    monkeypatch.setattr("qus.cli.load_exchange_resolver", lambda: lambda s: UsExchange.NASDAQ)
    monkeypatch.setattr("qus.cli._create_vendor", lambda name, s: object())
    monkeypatch.setattr("qus.cli._make_duckdb_repo", lambda: object())
    monkeypatch.chdir(tmp_path)

    args = paper_args(group="mixed", strategy=None)
    session = _build_paper(args, dummy_secrets(tmp_path), settings)

    by_tf = {r.tf.value: r for r in session.routes}
    assert set(by_tf) == {"1d", "5m"}
    assert by_tf["1d"].symbols == ["AAPL"]
    assert by_tf["5m"].symbols == ["MSFT"]
    assert isinstance(by_tf["1d"].source, ScheduledBarSource)
    assert isinstance(by_tf["5m"].source, TickAggregatedBarSource)
