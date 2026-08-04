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
from dataclasses import dataclass, replace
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

    # -- 자동 재시작 이력 --------------------------------------------------
    # ★ 크래시를 **숨기지 않기 위한** 필드들이다. Phase 4 DoD 가 "4주간 크래시
    # 0회" 인데, 조용히 되살리면 사람이 그 조건을 확인할 방법이 없어진다.
    restarts: int = 0
    """이 세션이 자동으로 되살아난 횟수. 0 이 아니면 무중단이 아니었다는 뜻이다."""

    first_started_at: str = ""
    """**최초** 시작 시각. 재시작해도 바뀌지 않는다 — 무중단 기간의 기준점이다."""

    last_crash_at: str = ""
    """마지막으로 프로세스가 예기치 않게 죽은 시각. 백오프 계산에 쓴다."""

    give_up_reason: str = ""
    """되살리기를 포기한 이유. 비어 있지 않으면 감독자가 더는 손대지 않는다."""

    def to_dict(self) -> dict[str, Any]:
        return {
            "group": self.group,
            "pid": self.pid,
            "started_at": self.started_at,
            "env": self.env,
            "restarts": self.restarts,
            "first_started_at": self.first_started_at or self.started_at,
            "last_crash_at": self.last_crash_at,
            "give_up_reason": self.give_up_reason,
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
            # 아래 넷은 나중에 생긴 필드다. 예전 형식의 파일도 읽혀야 한다 —
            # 대시보드를 올리자마자 "세션이 없다"가 되면 안 된다.
            restarts=int(raw.get("restarts", 0)),
            first_started_at=str(raw.get("first_started_at", "")),
            last_crash_at=str(raw.get("last_crash_at", "")),
            give_up_reason=str(raw.get("give_up_reason", "")),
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
    """지금 무엇이 돌고 있는가.

    ## ★ 크래시 기록을 지우지 않는다

    예전에는 죽은 PID 를 발견하면 기록을 지웠다. 그러면 **감독자가 되살릴 근거가
    사라지고**, 사람도 "죽었다가 살아난 적이 있나"를 알 수 없다. Phase 4 DoD 가
    "4주간 크래시 0회"인데 그 판단 자료를 우리가 지우고 있던 셈이다.

    이제 기록은 남기고 `crashed` 로 알린다. 치우는 것은 감독자(`supervise`)나
    사용자의 중지(`stop`)가 한다.
    """
    info = read_session(data_dir)
    running = info is not None and pid_alive(info.pid)
    crashed = info is not None and not running
    return {
        "running": running,
        "crashed": crashed,
        "session": info.to_dict() if info else None,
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
    carry: SessionInfo | None = None,
    now: Any = None,  # noqa: ANN401 - 감독자·테스트가 시계를 넣는 통로
) -> dict[str, Any]:
    """그룹 세션을 자식 프로세스로 띄운다.

    `carry` 를 주면 그 세션의 **재시작 이력을 이어받는다** (감독자가 되살릴 때).
    주지 않으면 새 세션이므로 이력이 0 부터 시작한다 — 사람이 직접 시작한 것은
    "무중단이 거기서 다시 시작됐다"는 뜻이기 때문이다.

    **게이트는 이 함수가 아니라 `groups.check_runnable` 이 본다.** 호출부가 먼저
    통과시킨 뒤 여기로 온다 — 검사와 실행을 분리해야 미리보기(검사만)를 만들 수 있다.
    """
    current = status(data_dir, kill_switch)
    # `crashed` 는 막지 않는다 — 죽은 기록 위에 새로 띄우는 것이 정상 복구다.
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

    # 시계를 주입받는다. 감독자가 백오프를 재는 시계와 기록에 남는 시각이
    # 다르면 "언제 죽었고 언제 살아났나"가 어긋난다.
    moment = (now or (lambda: datetime.now(UTC)))().isoformat()
    info = SessionInfo(
        group=group_name,
        pid=int(process.pid),
        started_at=moment,
        env=env,
        restarts=(carry.restarts + 1) if carry else 0,
        first_started_at=(carry.first_started_at or carry.started_at) if carry else moment,
        last_crash_at=carry.last_crash_at if carry else "",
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


# ----------------------------------------------------------------------
# 자동 재시작 감독
# ----------------------------------------------------------------------
#: 한 세션이 되살아날 수 있는 최대 횟수. 넘으면 포기하고 사람을 부른다.
#:
#: 무한히 되살리지 않는 이유: 크래시가 설정 문제(잘못된 심볼, 만료된 토큰)면
#: 몇 번을 띄워도 같은 자리에서 죽는다. 그때 계속 띄우면 로그만 늘고 API 유량만
#: 태운다. 정말 일시적인 문제(네트워크 끊김)는 몇 번 안에 회복된다.
MAX_RESTARTS = 5

#: 되살리기 전에 기다리는 시간(초). 죽자마자 다시 띄우면 같은 이유로 또 죽는다.
RESTART_BACKOFF_SEC = 30.0


def supervise(
    *,
    data_dir: str | Path,
    kill_switch: str | Path,
    can_run: Any,  # noqa: ANN401 - () -> dict. 게이트를 다시 통과시키는 통로
    now: Any = None,  # noqa: ANN401 - 테스트가 시간을 고정하는 통로
    python: str | None = None,
    popen: Any = None,  # noqa: ANN401 - 테스트가 가짜를 넣는 통로
) -> dict[str, Any]:
    """죽은 세션을 한 번 살펴보고, 되살려야 하면 되살린다.

    **스레드도 루프도 없는 순수 판정 함수다.** 주기 실행은 부르는 쪽이 한다 —
    그래야 테스트가 시간을 기다리지 않고 한 틱씩 검사할 수 있다.

    ## 되살리지 않는 경우 (전부 의도적이다)

    | 상황 | 왜 |
    |---|---|
    | 기록이 없다 | 사용자가 멈췄거나 시작한 적이 없다. `stop()` 이 기록을 지운다 |
    | 살아 있다 | 할 일이 없다 |
    | 킬스위치가 있다 | 누군가 전부 멈추라고 했다. 그 뜻을 뒤집지 않는다 |
    | 이미 포기했다 | 같은 이유로 계속 죽는 중이다. 사람이 봐야 한다 |
    | 백오프 중 | 죽자마자 다시 띄우면 같은 자리에서 또 죽는다 |
    | 게이트 불통과 | 매매 기간이 끝났거나 프리셋이 검증을 잃었을 수 있다 |
    | 횟수 초과 | `MAX_RESTARTS` |

    ## ★ 게이트를 다시 통과시킨다

    처음 띄울 때 통과했다고 계속 통과하는 것이 아니다. 매매 종료일이 지났을 수도,
    프리셋이 바뀌었을 수도, 실계좌 게이트가 닫혔을 수도 있다. 되살리는 것은
    **새로 띄우는 것과 같은 위험**이므로 같은 검사를 받는다.
    """
    moment = (now or (lambda: datetime.now(UTC)))()
    info = read_session(data_dir)
    if info is None:
        return {"action": "none", "reason": "돌고 있는 세션 기록이 없다"}
    if pid_alive(info.pid):
        return {"action": "none", "reason": "세션이 살아 있다", "pid": info.pid}
    if info.give_up_reason:
        return {"action": "none", "reason": f"이미 포기했다: {info.give_up_reason}"}
    if Path(kill_switch).exists():
        return {"action": "none", "reason": "킬스위치가 켜져 있다 — 되살리지 않는다"}

    # 죽은 것을 처음 본 시점을 기록한다. 백오프의 기준이다.
    if not info.last_crash_at:
        info = replace(info, last_crash_at=moment.isoformat())
        _write_session(data_dir, info)
        log.error(
            "session crashed",
            group=info.group,
            pid=info.pid,
            restarts=info.restarts,
        )

    if info.restarts >= MAX_RESTARTS:
        return _give_up(
            data_dir, info, f"{MAX_RESTARTS}회 되살렸는데 계속 죽는다 — 사람이 봐야 한다"
        )

    waited = (moment - _parse_ts(info.last_crash_at, moment)).total_seconds()
    if waited < RESTART_BACKOFF_SEC:
        return {
            "action": "wait",
            "reason": f"백오프 {RESTART_BACKOFF_SEC - waited:.0f}초 남음",
            "restarts": info.restarts,
        }

    try:
        summary = can_run()
    except Exception as exc:  # noqa: BLE001 - 게이트 실패 사유가 무엇이든 되살리지 않는다
        return _give_up(data_dir, info, f"게이트 불통과: {exc}")

    _clear_session(data_dir)  # `start` 의 "이미 돌고 있다" 검사를 통과시키기 위해
    started = start(
        info.group,
        data_dir=data_dir,
        kill_switch=kill_switch,
        env=str(summary.get("env", info.env)),
        python=python,
        popen=popen,
        carry=replace(info, last_crash_at=""),
        now=lambda: moment,
    )
    log.error(
        "session restarted automatically",
        group=info.group,
        dead_pid=info.pid,
        new_pid=started.get("pid"),
        restarts=started.get("restarts"),
    )
    return {"action": "restarted", **started}


def _give_up(data_dir: str | Path, info: SessionInfo, reason: str) -> dict[str, Any]:
    """되살리기를 포기하고 이유를 남긴다. **기록은 지우지 않는다.**

    지우면 화면에서 "세션 없음"이 되어 사람이 크래시를 못 본다.
    """
    marked = replace(info, give_up_reason=reason)
    _write_session(data_dir, marked)
    log.error("giving up on session", group=info.group, reason=reason)
    return {"action": "gave_up", "reason": reason, **marked.to_dict()}


def _parse_ts(raw: str, fallback: datetime) -> datetime:
    """ISO 문자열 → datetime. 못 읽으면 `fallback` (백오프가 즉시 끝난 것으로 본다)."""
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return fallback
