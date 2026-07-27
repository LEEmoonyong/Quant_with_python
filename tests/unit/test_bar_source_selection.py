"""봉 소스는 타임프레임에 따라 갈린다 — D-008.

★ 실측 결함(2026-07-26): `_build_paper` 가 **항상** `TickAggregatedBarSource` 를
썼고 `ScheduledBarSource` 는 CLI 경로에서 한 번도 쓰이지 않았다. 즉 `1d` 그룹이
틱을 모아 일봉을 만들고 있었으며, 이는 D-008 이 ★가장 중요★ 로 표시하며 금지한
바로 그 동작이다.

틱으로 집계한 D1 은 백테스트가 쓰는 수정종가 기반 D1 과 다르다. 그 상태로는
백테스트가 가리킨 파라미터가 실전으로 옮겨지지 않는다.
"""

from pathlib import Path

import pytest

from qus.cli import _make_bar_source
from qus.config import Secrets
from qus.core.models import Timeframe

SETTINGS: dict[str, object] = {
    "data": {
        "daily_vendor": "yfinance",
        "intraday_vendor": "alpaca",
        "daily_bar_delay_min": 30,
    },
    "market": {"session": "regular", "calendar_exchange": "XNYS"},
}


class FakeCalendar:
    """고정 세션. 실제 거래소 캘린더를 만들지 않기 위한 것."""

    def is_trading_day(self, day) -> bool:  # noqa: ANN001
        return day.weekday() < 5

    def session_bounds(self, day):  # noqa: ANN001, ANN201
        return None

    def next_session_open(self, after):  # noqa: ANN001, ANN201
        return after

    def previous_close(self, before):  # noqa: ANN001, ANN201
        return before

    def sessions_between(self, start, end):  # noqa: ANN001, ANN201
        return []


@pytest.fixture
def secrets(tmp_path: Path) -> Secrets:
    return Secrets(
        kis_env="paper",
        live_trading_enabled=False,
        data_dir=str(tmp_path / "data"),
        state_db_path=str(tmp_path / "state.sqlite"),
        kill_switch_file=str(tmp_path / "KILL"),
        duckdb_path=str(tmp_path / "bars.duckdb"),
    )


@pytest.mark.parametrize("tf", [Timeframe.M1, Timeframe.M5, Timeframe.M15, Timeframe.H1])
def test_장중은_틱_집계다(tf, secrets):
    from qus.adapters.data.tick_bar_source import TickAggregatedBarSource

    source = _make_bar_source(tf, object(), secrets, SETTINGS, FakeCalendar())
    assert isinstance(source, TickAggregatedBarSource)


@pytest.mark.parametrize("tf", [Timeframe.D1, Timeframe.W1])
def test_일봉_주봉은_폐장_후_벤더_조회다(tf, secrets, monkeypatch):
    """★ 이 테스트가 D-008 위반의 재발을 막는다."""
    from qus.adapters.data.scheduled_bar_source import ScheduledBarSource

    # 벤더·저장소를 실제로 만들지 않는다 — 네트워크도 DuckDB 파일도 필요 없다.
    monkeypatch.setattr("qus.cli._create_vendor", lambda name, s: object())
    monkeypatch.setattr("qus.cli._make_duckdb_repo", lambda: object())

    source = _make_bar_source(tf, object(), secrets, SETTINGS, FakeCalendar())
    assert isinstance(source, ScheduledBarSource)


def test_일봉은_캘린더가_없어도_만든다(secrets, monkeypatch):
    """`market.session` 설정과 무관하다.

    그 설정은 "장중 봉을 정규장 틱만으로 만들 것인가"(D-016)이지 "일봉을 언제
    받을 것인가"가 아니다. D1 경로는 폐장 시각을 알아야 하므로 캘린더가 필수다.
    """
    from qus.adapters.data.scheduled_bar_source import ScheduledBarSource

    monkeypatch.setattr("qus.cli._create_vendor", lambda name, s: object())
    monkeypatch.setattr("qus.cli._make_duckdb_repo", lambda: object())
    # `PmcCalendar` 는 함수 안에서 지역 import 된다 — 원본 모듈을 패치해야 잡힌다.
    made: list[str] = []
    monkeypatch.setattr(
        "qus.adapters.calendar.pmc_calendar.PmcCalendar",
        lambda ex: (made.append(ex), FakeCalendar())[1],
    )

    source = _make_bar_source(Timeframe.D1, object(), secrets, SETTINGS, None)
    assert isinstance(source, ScheduledBarSource)
    assert made == ["XNYS"]


def test_일봉은_설정의_일봉_벤더를_쓴다(secrets, monkeypatch):
    """분봉 벤더(Alpaca)로 일봉을 받으면 무료 티어의 짧은 과거만 온다 (D-011)."""
    monkeypatch.setattr("qus.cli._make_duckdb_repo", lambda: object())
    asked: list[str] = []
    monkeypatch.setattr("qus.cli._create_vendor", lambda name, s: (asked.append(name), object())[1])

    _make_bar_source(Timeframe.D1, object(), secrets, SETTINGS, FakeCalendar())
    assert asked == ["yfinance"]


def test_세션이_틱_소스를_직접_만들지_않는다():
    """★ `_build_paper` 가 TF 를 보지 않고 틱 소스를 만들던 것이 원래 결함이다."""
    import inspect

    from qus import cli

    source = inspect.getsource(cli._build_paper)
    assert "TickAggregatedBarSource(" not in source, (
        "_build_paper 가 봉 소스를 직접 만든다 — TF 분기를 우회한다 (D-008)"
    )
    assert "_make_bar_source(" in source
