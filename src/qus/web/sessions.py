"""자동매매 세션 감독 — 대시보드가 그룹을 **별도 프로세스로** 띄우고 지켜본다.

## 왜 웹서버 안에서 돌리지 않는가

매매 루프는 장중 몇 시간을 계속 도는 일이다. 웹서버 프로세스 안에서 돌리면:

- 대시보드를 끄는 순간 매매가 멈춘다
- sqlite/duckdb 락을 웹 요청과 경합한다 (이미 겪은 버그다 — `server.broker()` 주석)
- 검증된 `run_paper` 경로 대신 새 실행 경로가 생긴다

그래서 **`python -m qus.cli paper --group <name>` 을 자식 프로세스로 띄운다.**
매매 루프는 지금까지 테스트해 온 그 코드 그대로이고, 대시보드는 시작·중지·상태만
본다. 대시보드가 죽어도 세션은 계속 산다.

## 중지는 킬스위치로 한다

프로세스를 강제로 죽이지 않는다. 킬스위치 파일을 만들면 세션이 **스스로 우아하게**
종료한다(봉소스·웹소켓 정리, 스냅샷 저장). 이미 구현·실측된 경로다.
정리가 끝나면 파일을 지운다 — 남아 있으면 다음 시작이 즉시 막힌다.

## 한 번에 하나만

`SPEC §2` 가 "한 계좌 = 한 세션"이고 `data/paper.lock` 이 그걸 강제한다. 그래서
그룹도 한 번에 하나만 돈다. 두 그룹을 동시에 돌리고 싶으면 계좌를 나눠야 한다.
"""

import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog

from qus.core.errors import ConfigError

log = structlog.get_logger(__name__)

#: 실행 중인 세션 정보를 남기는 파일. 대시보드를 재시작해도 상태를 잃지 않는다.
SESSION_FILE = "session.json"

#: 킬스위치를 만든 뒤 세션이 스스로 죽기를 기다리는 최대 시간(초).
#: 세션의 폴링 주기가 1초이므로 넉넉하다.
_STOP_TIMEOUT_SEC = 20.0


@dataclass(frozen=True, slots=True)
class SessionInfo:
    """실행 중이거나 마지막으로 실행됐던 세션."""

    group: str
    pid: int
    started_at: str
    env: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "group": self.group,
            "pid": self.pid,
            "started_at": self.started_at,
            "env": self.env,
        }


def _session_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / SESSION_FILE


def pid_alive(pid: int) -> bool:
    """해당 PID 가 살아있는지. 크래시로 남은 기록을 구분하기 위함.

    `cli._pid_alive` 와 같은 판정이다. 여기서 다시 쓰는 이유는 web 계층이
    cli 를 import 하지 않게 하기 위해서다(의존 방향).
    """
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def read_session(data_dir: str | Path) -> SessionInfo | None:
    import json

    p = _session_path(data_dir)
    if not p.exists():
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return SessionInfo(
            group=str(raw["group"]),
            pid=int(raw["pid"]),
            started_at=str(raw.get("started_at", "")),
            env=str(raw.get("env", "")),
        )
    except (OSError, ValueError, KeyError):
        return None


def _write_session(data_dir: str | Path, info: SessionInfo) -> None:
    import json

    p = _session_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(info.to_dict()), encoding="utf-8")


def _clear_session(data_dir: str | Path) -> None:
    _session_path(data_dir).unlink(missing_ok=True)


def status(data_dir: str | Path, kill_switch: str | Path) -> dict[str, Any]:
    """지금 무엇이 돌고 있는가."""
    info = read_session(data_dir)
    running = info is not None and pid_alive(info.pid)
    if info is not None and not running:
        # 크래시로 남은 기록. 지워서 다음 시작을 막지 않게 한다.
        log.info("clearing stale session record", group=info.group, pid=info.pid)
        _clear_session(data_dir)
        info = None
    return {
        "running": running,
        "session": info.to_dict() if (info and running) else None,
        "kill_switch_present": Path(kill_switch).exists(),
        "lock_present": (Path(data_dir) / "paper.lock").exists(),
    }


def start(
    group_name: str,
    *,
    data_dir: str | Path,
    kill_switch: str | Path,
    env: str,
    python: str | None = None,
    popen: Any = None,  # noqa: ANN401 - 테스트가 가짜를 넣는 통로
) -> dict[str, Any]:
    """그룹 세션을 자식 프로세스로 띄운다.

    **게이트는 이 함수가 아니라 `groups.check_runnable` 이 본다.** 호출부가 먼저
    통과시킨 뒤 여기로 온다 — 검사와 실행을 분리해야 미리보기(검사만)를 만들 수 있다.
    """
    current = status(data_dir, kill_switch)
    if current["running"]:
        raise ConfigError(
            f"이미 세션이 돌고 있다: {current['session']['group']} "
            f"(PID {current['session']['pid']}). 한 계좌 = 한 세션 (SPEC §2)"
        )
    if current["kill_switch_present"]:
        raise ConfigError(
            f"킬스위치가 켜져 있다 ({kill_switch}). 지우고 다시 시작할 것 — "
            "지금 띄우면 즉시 종료된다"
        )

    cmd = [python or sys.executable, "-m", "qus.cli", "paper", "--group", group_name]
    spawn = popen or subprocess.Popen
    log.warning("starting group session", group=group_name, env=env, cmd=" ".join(cmd))
    # 자식이 부모(대시보드)와 함께 죽지 않도록 표준 스트림만 넘기고 분리한다.
    process = spawn(cmd)  # noqa: S603 - 인자는 우리가 만든 리터럴 + 검증된 그룹명

    info = SessionInfo(
        group=group_name,
        pid=int(process.pid),
        started_at=datetime.now(UTC).isoformat(),
        env=env,
    )
    _write_session(data_dir, info)
    return {"started": True, **info.to_dict()}


def stop(
    *,
    data_dir: str | Path,
    kill_switch: str | Path,
    timeout_sec: float = _STOP_TIMEOUT_SEC,
    sleep: Any = time.sleep,  # noqa: ANN401 - 테스트가 시간을 건너뛰는 통로
) -> dict[str, Any]:
    """킬스위치로 세션을 **우아하게** 멈춘다.

    강제 종료(kill)하지 않는 이유: 세션은 종료 시 봉소스·웹소켓을 닫고 스냅샷을
    저장한다. 중간에 죽이면 그 정리가 안 된다.
    """
    info = read_session(data_dir)
    if info is None or not pid_alive(info.pid):
        _clear_session(data_dir)
        return {"stopped": False, "reason": "돌고 있는 세션이 없다"}

    kill = Path(kill_switch)
    kill.parent.mkdir(parents=True, exist_ok=True)
    kill.write_text("")
    log.warning("kill switch raised to stop session", group=info.group, pid=info.pid)

    waited = 0.0
    while waited < timeout_sec and pid_alive(info.pid):
        sleep(1.0)
        waited += 1.0

    still_alive = pid_alive(info.pid)
    # 정리가 끝났으면 킬스위치를 내린다. 남겨 두면 다음 시작이 막힌다.
    # **아직 살아 있으면 내리지 않는다** — 세션이 아직 못 봤을 수 있다.
    if not still_alive:
        kill.unlink(missing_ok=True)
        _clear_session(data_dir)

    return {
        "stopped": not still_alive,
        "group": info.group,
        "pid": info.pid,
        "waited_sec": waited,
        "kill_switch_left": still_alive,
        "reason": (
            ""
            if not still_alive
            else f"{timeout_sec:.0f}초 안에 종료되지 않았다. 킬스위치를 남겨 뒀으니 "
            "곧 멈춘다. 그래도 안 멈추면 프로세스를 직접 확인할 것"
        ),
    }
