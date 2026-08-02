"""파일 로그 — 세션이 죽은 이유를 아침에 알 수 있게.

## 왜 생겼나 (실측 2026-07-30 · 07-31)

자동매매 세션이 두 번 조용히 죽었는데 **두 번 다 이유를 알 수 없었다.**
`structlog` 이 어디에서도 설정돼 있지 않아 기본값(콘솔 출력)으로 돌았고, 세션은
대시보드가 `subprocess.Popen` 으로 띄우면서 표준 출력을 물려받는다. 대시보드
콘솔을 닫는 순간 그 출력은 사라진다.

`config/settings.yaml` 에는 `logging.level`/`logging.format` 이 **있었지만 읽는
코드가 없었다.** 설정은 있는데 강제하는 코드가 없는, 이 저장소가 여러 번 겪은
그 종류다.

무인 운영(PC 를 켜 두고 밤새 도는 미국장)의 전제이므로 다른 것보다 먼저 필요하다.
"""

import json
import logging
from pathlib import Path

import structlog

from qus.logging_setup import configure, reset


def teardown_function() -> None:
    """테스트끼리 핸들러가 새지 않게. 전역 상태를 건드리는 모듈이라 필수다."""
    reset()


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


# ======================================================================
# 파일로 남는다
# ======================================================================
def test_로그가_파일에_남는다(tmp_path: Path):
    path = configure(log_dir=tmp_path, command="paper", now_stamp="20260802")
    structlog.get_logger("t").warning("세션 시작", group="jj")

    body = read(path)
    assert "세션 시작" in body
    assert "jj" in body


def test_파일이름에_명령과_날짜가_들어간다(tmp_path: Path):
    """어느 실행의 로그인지 파일명만 보고 알아야 한다."""
    path = configure(log_dir=tmp_path, command="paper", now_stamp="20260802")
    assert path.name == "paper-20260802.log"


def test_디렉터리가_없으면_만든다(tmp_path: Path):
    path = configure(log_dir=tmp_path / "nested" / "logs", command="web", now_stamp="20260802")
    structlog.get_logger("t").info("hi")
    assert path.exists()


def test_같은_날_같은_명령은_이어쓴다(tmp_path: Path):
    """세션을 재시작해도 그날 기록이 한 파일에 모여야 흐름을 읽을 수 있다."""
    configure(log_dir=tmp_path, command="paper", now_stamp="20260802")
    structlog.get_logger("t").warning("첫 실행")
    reset()
    path = configure(log_dir=tmp_path, command="paper", now_stamp="20260802")
    structlog.get_logger("t").warning("두 번째 실행")

    body = read(path)
    assert "첫 실행" in body and "두 번째 실행" in body


# ======================================================================
# 형식
# ======================================================================
def test_json_형식이면_한_줄이_JSON_이다(tmp_path: Path):
    """기계가 읽어야 할 때가 온다 — 죽은 이유를 grep 으로 찾는 것보다 낫다."""
    path = configure(log_dir=tmp_path, command="paper", fmt="json", now_stamp="20260802")
    structlog.get_logger("t").warning("주문 거부", symbol="AAPL", rule="max_order_notional")

    line = [ln for ln in read(path).splitlines() if ln.strip()][-1]
    parsed = json.loads(line)
    assert parsed["event"] == "주문 거부"
    assert parsed["symbol"] == "AAPL"
    assert parsed["rule"] == "max_order_notional"


def test_레벨_아래는_기록하지_않는다(tmp_path: Path):
    path = configure(log_dir=tmp_path, command="paper", level="WARNING", now_stamp="20260802")
    log = structlog.get_logger("t")
    log.debug("시끄러운 것")
    log.warning("중요한 것")

    body = read(path)
    assert "중요한 것" in body
    assert "시끄러운 것" not in body


# ======================================================================
# 안전 — 전역 상태를 건드리므로
# ======================================================================
def test_두_번_불러도_핸들러가_늘지_않는다(tmp_path: Path):
    """같은 줄이 두 번 찍히면 로그를 믿을 수 없게 된다."""
    configure(log_dir=tmp_path, command="paper", now_stamp="20260802")
    path = configure(log_dir=tmp_path, command="paper", now_stamp="20260802")
    structlog.get_logger("t").warning("한 번만")

    assert read(path).count("한 번만") == 1


def test_파일을_못_열어도_죽지_않는다(tmp_path: Path):
    """로그를 못 남기는 것보다 매매가 멈추는 것이 나쁘다."""
    blocker = tmp_path / "logs"
    blocker.write_text("파일이라 디렉터리를 만들 수 없다", encoding="utf-8")

    path = configure(log_dir=blocker, command="paper", now_stamp="20260802")

    assert path is None  # 파일 로그는 포기하되
    structlog.get_logger("t").warning("계속 돈다")  # 로깅 자체는 살아 있다


def test_reset_은_자기_핸들러만_치운다(tmp_path: Path):
    """★ 남의 핸들러를 지우면 그쪽이 조용히 먹통이 된다.

    pytest 도 루트 로거에 핸들러를 붙인다 — 그건 남겨야 한다.
    """
    from qus.logging_setup import _MARK

    foreign = logging.NullHandler()
    logging.getLogger().addHandler(foreign)
    try:
        configure(log_dir=tmp_path, command="paper", now_stamp="20260802")
        assert [h for h in logging.getLogger().handlers if getattr(h, _MARK, False)]

        reset()

        assert not [h for h in logging.getLogger().handlers if getattr(h, _MARK, False)]
        assert foreign in logging.getLogger().handlers, "남의 핸들러를 지웠다"
    finally:
        logging.getLogger().removeHandler(foreign)
