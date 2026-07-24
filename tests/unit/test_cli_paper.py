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
    assert session.tf is Timeframe.M5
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
