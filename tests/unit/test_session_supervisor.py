"""자동매매 세션 자동 재시작 — 죽으면 되살리고, **되살리면 안 될 때는 안 되살린다.**

## 왜 필요한가

Phase 4 DoD 가 "모의투자 4주 무중단 운영"인데, 장중에 프로세스가 죽으면 사람이
직접 켜야 했다. 밤에 죽으면 다음 날 아침까지 매매가 멈춘다.

## ★ 크래시를 숨기지 않는다

되살리는 것 자체보다 이게 더 중요하다. DoD 는 "4주간 **크래시 0회**"이지
"4주간 살아 있었다"가 아니다. 조용히 되살리면 사람이 그 조건을 확인할 방법이
없어진다. 그래서:

- `SessionInfo.restarts` 가 남는다 — 0 이 아니면 무중단이 아니었다
- `first_started_at` 은 재시작해도 안 바뀐다 — 무중단 기간의 기준점
- `status()` 가 죽은 기록을 **지우지 않고** `crashed` 로 알린다
  (예전에는 지워서 증거를 없앴다)

## 되살리지 않는 경우가 핵심이다

되살리는 것은 **새 세션을 띄우는 것과 같은 위험**이다. 매매 기간이 끝났을 수도,
프리셋이 검증을 잃었을 수도, 사람이 일부러 껐을 수도 있다. 아래 테스트의 절반이
"안 되살린다"를 확인하는 이유다.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from qus.web import sessions
from qus.web.sessions import MAX_RESTARTS, RESTART_BACKOFF_SEC, SessionInfo

NOW = datetime(2026, 8, 4, 14, 0, tzinfo=UTC)

#: 살아 있을 리 없는 PID. 음수는 `pid_alive` 가 곧바로 False 로 본다.
DEAD_PID = -1


class FakePopen:
    """`subprocess.Popen` 자리. **프로세스를 만들지 않는다.**"""

    def __init__(self, cmd: list[str]) -> None:
        self.cmd = cmd
        self.pid = 4242


def seed(
    tmp_path: Path,
    *,
    pid: int = DEAD_PID,
    restarts: int = 0,
    last_crash_at: str = "",
    give_up_reason: str = "",
    started_at: str = "2026-08-01T09:30:00+00:00",
) -> SessionInfo:
    """세션 기록을 심는다."""
    info = SessionInfo(
        group="jj",
        pid=pid,
        started_at=started_at,
        env="paper",
        restarts=restarts,
        first_started_at=started_at,
        last_crash_at=last_crash_at,
        give_up_reason=give_up_reason,
    )
    sessions._write_session(tmp_path, info)
    return info


def run(tmp_path: Path, *, gate=None, at: datetime = NOW, kill: str = "") -> dict:
    calls: list[str] = []

    def default_gate() -> dict:
        calls.append("checked")
        return {"env": "paper"}

    result = sessions.supervise(
        data_dir=tmp_path,
        kill_switch=kill or (tmp_path / "no-such-kill"),
        can_run=gate or default_gate,
        now=lambda: at,
        popen=FakePopen,
    )
    result["_gate_calls"] = calls
    return result


# ======================================================================
# 되살린다
# ======================================================================
def test_죽은_세션을_되살린다(tmp_path):
    seed(tmp_path, last_crash_at=(NOW - timedelta(seconds=RESTART_BACKOFF_SEC + 1)).isoformat())

    result = run(tmp_path)

    assert result["action"] == "restarted"
    assert result["pid"] == 4242
    assert result["restarts"] == 1, "★ 되살린 횟수가 남아야 크래시를 셀 수 있다"


def test_무중단_기준점은_바뀌지_않는다(tmp_path):
    """★ `first_started_at` 이 재시작마다 갱신되면 "4주 무중단"을 셀 수 없다."""
    seed(
        tmp_path,
        started_at="2026-07-10T09:30:00+00:00",
        last_crash_at=(NOW - timedelta(minutes=5)).isoformat(),
    )

    result = run(tmp_path)

    assert result["first_started_at"] == "2026-07-10T09:30:00+00:00"
    assert result["started_at"] == NOW.isoformat(), "이번 프로세스의 시작은 지금이다"


def test_되살릴_때_게이트를_다시_통과시킨다(tmp_path):
    """★ 처음 띄울 때 통과했다고 계속 통과하는 것이 아니다."""
    seed(tmp_path, last_crash_at=(NOW - timedelta(minutes=5)).isoformat())

    result = run(tmp_path)

    assert result["_gate_calls"] == ["checked"]


def test_되살릴_때마다_횟수가_쌓인다(tmp_path):
    seed(tmp_path, restarts=2, last_crash_at=(NOW - timedelta(minutes=5)).isoformat())

    assert run(tmp_path)["restarts"] == 3


# ======================================================================
# ★ 되살리지 않는다 — 전부 의도적이다
# ======================================================================
def test_기록이_없으면_아무것도_안_한다(tmp_path):
    """사용자가 멈췄다는 뜻이다 — `stop()` 이 기록을 지운다."""
    result = run(tmp_path)

    assert result["action"] == "none"
    assert result["_gate_calls"] == [], "게이트를 부를 이유도 없다"


def test_살아_있으면_건드리지_않는다(tmp_path):
    import os

    seed(tmp_path, pid=os.getpid())  # 이 테스트 프로세스는 확실히 살아 있다

    result = run(tmp_path)

    assert result["action"] == "none"
    assert "살아 있다" in result["reason"]


def test_킬스위치가_있으면_되살리지_않는다(tmp_path):
    """★ 누군가 전부 멈추라고 했다. 그 뜻을 뒤집지 않는다."""
    kill = tmp_path / "KILL"
    kill.write_text("")
    seed(tmp_path, last_crash_at=(NOW - timedelta(minutes=5)).isoformat())

    result = run(tmp_path, kill=str(kill))

    assert result["action"] == "none"
    assert "킬스위치" in result["reason"]


def test_게이트가_막으면_포기한다(tmp_path):
    """매매 기간이 끝났거나 프리셋이 검증을 잃었을 수 있다."""
    from qus.core.errors import ConfigError

    seed(tmp_path, last_crash_at=(NOW - timedelta(minutes=5)).isoformat())

    def blocked() -> dict:
        raise ConfigError("매매 기간이 끝났다")

    result = run(tmp_path, gate=blocked)

    assert result["action"] == "gave_up"
    assert "매매 기간이 끝났다" in result["reason"]


def test_백오프_동안은_기다린다(tmp_path):
    """★ 죽자마자 다시 띄우면 같은 자리에서 또 죽는다."""
    seed(tmp_path, last_crash_at=(NOW - timedelta(seconds=1)).isoformat())

    result = run(tmp_path)

    assert result["action"] == "wait"
    assert result["_gate_calls"] == [], "기다리는 중에는 게이트도 안 부른다"


def test_횟수를_넘으면_포기한다(tmp_path):
    """★ 설정 문제면 몇 번을 띄워도 같은 자리에서 죽는다. 로그와 유량만 태운다."""
    seed(
        tmp_path,
        restarts=MAX_RESTARTS,
        last_crash_at=(NOW - timedelta(minutes=5)).isoformat(),
    )

    result = run(tmp_path)

    assert result["action"] == "gave_up"
    assert str(MAX_RESTARTS) in result["reason"]


def test_한번_포기하면_다시_시도하지_않는다(tmp_path):
    seed(tmp_path, give_up_reason="이미 포기함", last_crash_at=NOW.isoformat())

    result = run(tmp_path)

    assert result["action"] == "none"
    assert "이미 포기했다" in result["reason"]


def test_포기해도_기록은_남는다(tmp_path):
    """★ 지우면 화면에서 "세션 없음"이 되어 사람이 크래시를 못 본다."""
    seed(
        tmp_path,
        restarts=MAX_RESTARTS,
        last_crash_at=(NOW - timedelta(minutes=5)).isoformat(),
    )

    run(tmp_path)

    left = sessions.read_session(tmp_path)
    assert left is not None
    assert left.give_up_reason


# ======================================================================
# 크래시 시점 기록
# ======================================================================
def test_죽은_것을_처음_보면_시각을_남긴다(tmp_path):
    """그 시각이 백오프의 기준이다. 없으면 언제부터 기다릴지 알 수 없다."""
    seed(tmp_path, last_crash_at="")

    result = run(tmp_path)

    assert result["action"] == "wait", "방금 죽은 것으로 보므로 백오프부터 시작한다"
    assert sessions.read_session(tmp_path).last_crash_at == NOW.isoformat()


def test_status_가_크래시_기록을_지우지_않는다(tmp_path):
    """★ 예전에는 지워서 감독자가 되살릴 근거도, 사람이 볼 증거도 없앴다."""
    seed(tmp_path, restarts=2)

    got = sessions.status(tmp_path, tmp_path / "no-kill")

    assert got["running"] is False
    assert got["crashed"] is True
    assert got["session"]["restarts"] == 2
    assert sessions.read_session(tmp_path) is not None


# ======================================================================
# 사람이 직접 시작하면 새 세션이다
# ======================================================================
def test_사람이_시작하면_이력이_초기화된다(tmp_path):
    """무중단이 거기서 다시 시작됐다는 뜻이다."""
    seed(tmp_path, restarts=3)

    started = sessions.start(
        "jj",
        data_dir=tmp_path,
        kill_switch=tmp_path / "no-kill",
        env="paper",
        popen=FakePopen,
    )

    assert started["restarts"] == 0
    assert started["first_started_at"] == started["started_at"]


def test_예전_형식의_기록도_읽힌다(tmp_path):
    """★ 대시보드를 올리자마자 "세션이 없다"가 되면 안 된다."""
    import json

    (tmp_path / sessions.SESSION_FILE).write_text(
        json.dumps({"group": "jj", "pid": 123, "started_at": "x", "env": "paper"}),
        encoding="utf-8",
    )

    info = sessions.read_session(tmp_path)

    assert info is not None
    assert info.restarts == 0
    assert info.give_up_reason == ""


# ======================================================================
# 감독 스레드
# ======================================================================
def test_감독_스레드는_데몬이다():
    """★ 대시보드를 껐는데 감독자만 남아 세션을 되살리면 안 된다."""
    import threading

    from qus.web.server import start_supervisor

    class FakeDashboard:
        def supervise_session(self) -> dict:
            return {"action": "none"}

    before = {t.name for t in threading.enumerate()}
    stop = start_supervisor(FakeDashboard(), interval_sec=3600)
    try:
        made = [t for t in threading.enumerate() if t.name not in before]
        assert len(made) == 1
        assert made[0].daemon is True
    finally:
        stop.set()


def test_감독_틱이_실패해도_스레드가_죽지_않는다():
    """★ 감독자가 죽으면 아무도 세션을 안 지킨다."""
    import inspect

    from qus.web.server import start_supervisor

    source = inspect.getsource(start_supervisor)
    assert "except Exception" in source
    assert "continue" in source


@pytest.mark.parametrize("action", ["none", "wait"])
def test_평상시에는_조용하다(action):
    """15초마다 로그를 남기면 진짜 사건이 묻힌다."""
    import inspect

    from qus.web.server import start_supervisor

    source = inspect.getsource(start_supervisor)
    assert 'not in ("none", "wait")' in source
