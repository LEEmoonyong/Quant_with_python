"""지연 시세로 분봉 매매를 하지 않는다 — `is_delayed` 가드.

★ 실측 결함(2026-07-27): `ports.py` 의 `MarketDataFeed.is_delayed` docstring 은
"LiveEngine 은 intraday 전략에서 True 면 실행을 거부한다"고 적어 두었고
`live.py` 도 "아직 없는 것"으로 남겨 두었는데, **그 값을 읽는 코드가 어디에도
없었다.** 문서에만 있고 코드에 없는 규칙은 규칙이 아니다 (D-016 의 교훈).

지금은 Alpaca 가 `is_delayed=False` 라 문제가 드러나지 않는다. Phase 5 에서
시세를 KIS 로 바꾸면 신청 상태에 따라 지연 시세가 올 수 있고, 그때 조용히
분봉 매매가 돈다 — 이미 지나간 가격에 주문하는 셈이다 (KIS_NOTES §3).
"""

from pathlib import Path

import pytest

from qus.cli import _make_bar_source
from qus.config import Secrets
from qus.core.errors import ConfigError
from qus.core.models import Timeframe

SETTINGS: dict[str, object] = {
    "data": {"daily_vendor": "yfinance", "intraday_vendor": "alpaca", "daily_bar_delay_min": 30},
    "market": {"session": "regular", "calendar_exchange": "XNYS"},
}


class Feed:
    """`is_delayed` 만 있는 최소 피드."""

    def __init__(self, delayed: bool) -> None:
        self.is_delayed = delayed


class FakeCalendar:
    def is_trading_day(self, day) -> bool:  # noqa: ANN001
        return True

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
def test_지연_시세로는_분봉_세션을_띄우지_않는다(tf, secrets):
    """★ 이미 지나간 가격에 주문하게 된다. 시작 전에 막는다."""
    with pytest.raises(ConfigError, match="지연 시세"):
        _make_bar_source(tf, Feed(delayed=True), secrets, SETTINGS, FakeCalendar())


@pytest.mark.parametrize("tf", [Timeframe.M1, Timeframe.M5, Timeframe.H1])
def test_실시간_시세면_통과한다(tf, secrets):
    from qus.adapters.data.tick_bar_source import TickAggregatedBarSource

    source = _make_bar_source(tf, Feed(delayed=False), secrets, SETTINGS, FakeCalendar())
    assert isinstance(source, TickAggregatedBarSource)


@pytest.mark.parametrize("tf", [Timeframe.D1, Timeframe.W1])
def test_일봉은_지연_시세와_무관하다(tf, secrets, monkeypatch):
    """일봉은 폐장 후 벤더 REST 로 받는다 — 실시간 틱을 쓰지 않는다 (D-008)."""
    from qus.adapters.data.scheduled_bar_source import ScheduledBarSource

    monkeypatch.setattr("qus.cli._create_vendor", lambda name, s: object())
    monkeypatch.setattr("qus.cli._make_duckdb_repo", lambda: object())

    source = _make_bar_source(tf, Feed(delayed=True), secrets, SETTINGS, FakeCalendar())
    assert isinstance(source, ScheduledBarSource)


def test_is_delayed_를_모르는_피드는_막지_않는다(secrets):
    """리플레이 피드 등 속성이 없는 것도 있다. 없는 것을 지연으로 보지 않는다."""
    from qus.adapters.data.tick_bar_source import TickAggregatedBarSource

    source = _make_bar_source(Timeframe.M5, object(), secrets, SETTINGS, FakeCalendar())
    assert isinstance(source, TickAggregatedBarSource)
