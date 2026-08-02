"""로그 설정 — **프로세스 가장자리에서 한 번만** 부른다.

## 왜 있는가 (실측 2026-07-30 · 07-31)

자동매매 세션이 두 번 조용히 죽었는데 두 번 다 이유를 알 수 없었다. `structlog`
이 어디에서도 설정되지 않아 기본값(콘솔)으로 돌았고, 세션은 대시보드가
`subprocess.Popen` 으로 띄우며 표준 출력을 물려받는다 — 대시보드 콘솔을 닫으면
그 출력은 사라진다. 아침에 남는 것이 없었다.

`config/settings.yaml` 의 `logging.level`/`logging.format` 은 **있었지만 읽는
코드가 없었다.** 이제 읽는다.

## import 시점이 아니라 실행 시점에 설정한다

`configure()` 를 부르기 전에는 아무것도 바뀌지 않는다. 라이브러리로 쓰이는 코드
(테스트, 다른 프로그램에서 import)가 전역 로깅 설정을 떠안지 않게 하려는 것이다.
CLI 진입점(`qus.cli.run`)이 한 번 부른다.

## 콘솔은 그대로 두고 파일을 더한다

콘솔 출력 형식을 바꾸지 않는다 — 사람이 보던 화면이 갑자기 달라지면 그 자체가
사고처럼 보인다. 파일은 `logging.format` 이 정한다(기본 json).

## 비밀은 로그에 넣지 않는다 (CLAUDE.md 규칙 8)

여기서 마스킹 처리기를 두지 **않는다.** 두면 "어차피 걸러지겠지"가 되어 호출부가
비밀을 넘기기 시작한다. 마스킹은 값을 만드는 쪽(`config.describe`)의 책임이고,
이 계층은 받은 것을 그대로 쓴다.
"""

import logging
import logging.handlers
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog

#: 로그가 쌓이는 기본 위치. `data/` 와 나란히 둔다.
DEFAULT_LOG_DIR = Path("logs")

#: 이 모듈이 붙인 핸들러에 다는 표식. `reset()` 이 이것만 걷어낸다 —
#: 다른 코드가 붙인 핸들러까지 지우면 그쪽이 조용히 먹통이 된다.
_MARK = "_qus_logging"


def _shared_processors() -> list[Any]:
    """콘솔·파일이 공유하는 처리기. **순서가 곧 출력 내용**이다."""
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        # 시각은 UTC (CLAUDE.md 규칙 3). 표시할 때만 현지로 바꾼다.
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]


def configure(
    *,
    log_dir: Path | str = DEFAULT_LOG_DIR,
    command: str = "qus",
    level: str = "INFO",
    fmt: str = "json",
    console: bool = True,
    now_stamp: str | None = None,
) -> Path | None:
    """로그를 콘솔 + 파일로 보낸다. 파일 경로를 돌려준다(못 열면 `None`).

    **여러 번 불러도 안전하다** — 자기가 붙인 핸들러를 먼저 걷어낸다. 같은 줄이
    두 번 찍히면 로그를 믿을 수 없게 되고, 그러면 안 보는 것만 못하다.

    파일명은 `{command}-{YYYYMMDD}.log` 다. 어느 실행의 로그인지 파일명만 보고
    알아야 하고, 같은 날 재시작한 세션은 한 파일에 이어져야 흐름이 읽힌다.

    ★ **파일을 못 열어도 예외를 올리지 않는다.** 로그를 못 남기는 것보다 매매가
    멈추는 것이 나쁘다. 그때는 콘솔만으로 계속 돈다.
    """
    reset()

    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    shared = _shared_processors()
    if console:
        stream = logging.StreamHandler(sys.stderr)
        stream.setFormatter(
            structlog.stdlib.ProcessorFormatter(
                # 콘솔은 사람이 읽는다. 형식을 바꾸지 않는다.
                processor=structlog.dev.ConsoleRenderer(colors=False),
                foreign_pre_chain=shared,
            )
        )
        setattr(stream, _MARK, True)
        root.addHandler(stream)

    stamp = now_stamp or datetime.now(UTC).strftime("%Y%m%d")
    target = Path(log_dir) / f"{command}-{stamp}.log"
    path: Path | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(target, encoding="utf-8")
    except OSError as exc:  # 권한·경로 충돌 등. 콘솔만으로 계속 간다.
        logging.getLogger(__name__).warning("파일 로그를 열 수 없다: %s (%s)", target, exc)
    else:
        path = target
        renderer: Any = (
            structlog.processors.JSONRenderer(ensure_ascii=False)
            if fmt.lower() == "json"
            else structlog.dev.ConsoleRenderer(colors=False)
        )
        file_handler.setFormatter(
            structlog.stdlib.ProcessorFormatter(processor=renderer, foreign_pre_chain=shared)
        )
        setattr(file_handler, _MARK, True)
        root.addHandler(file_handler)

    structlog.configure(
        processors=[
            *shared,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )
    return path


def reset() -> None:
    """이 모듈이 붙인 핸들러를 걷어내고 structlog 을 기본값으로 되돌린다.

    테스트가 서로의 로그를 물려받지 않게 하려는 것이다. 다른 코드가 붙인
    핸들러는 건드리지 않는다.
    """
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, _MARK, False):
            root.removeHandler(handler)
            handler.close()
    structlog.reset_defaults()


def from_settings(
    settings: dict[str, Any] | None, *, command: str, data_dir: str | Path | None = None
) -> Path | None:
    """`config/settings.yaml` 의 `logging` 블록을 읽어 설정한다.

    `dir` 을 주지 않으면 `logs/` 다. `data_dir` 옆이 아니라 프로젝트 루트에 두는
    이유: `data/` 는 봉·상태처럼 **프로그램이 읽는 것**이고 로그는 사람이 읽는다.
    """
    block = (settings or {}).get("logging")
    block = block if isinstance(block, dict) else {}
    directory = block.get("dir") or (
        Path(data_dir).parent / "logs" if data_dir else DEFAULT_LOG_DIR
    )
    return configure(
        log_dir=directory,
        command=command,
        level=str(block.get("level", "INFO")),
        fmt=str(block.get("format", "json")),
    )
