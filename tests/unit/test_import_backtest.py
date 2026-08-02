"""자바 검증 결과 가져오기 — 전략은 자바에서 고르고 집행은 파이썬이 한다.

## 왜 필요한가

백테스트를 자바 프로그램에서 하기로 했다. 그런데 파이썬의 자동매매 게이트 5는
"백테스트 기록이 있는 프리셋만" 통과시킨다 — 실계좌를 지키는 마지막 관문이다.
그 관문을 열어 버리면 검증되지 않은 전략이 주문을 내게 된다.

그래서 **자바에서 본 성적을 사람이 옮겨 적어** 프리셋에 붙인다. 게이트는 그대로
살아 있고, 기록에 `source: "java"` 가 남아 "이 숫자가 어디서 왔는가"를 나중에도
알 수 있다.

## 사람이 옮겨 적는 값이라 더 엄격하다

자동으로 계산된 값이 아니라 손으로 친 값이다. 오타 하나가 검증을 통과시킨다.
그래서 파이썬 백테스트와 **같은 가드**(0체결·자산 음수)를 그대로 적용하고,
단위(퍼센트 vs 소수)를 화면과 일치시킨다.
"""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from qus.core.errors import ConfigError
from qus.presets import Preset, load, save
from qus.web import service

D = Decimal
NOW = datetime(2026, 8, 2, tzinfo=UTC)


def make(directory: Path, name: str = "j1") -> None:
    save(
        Preset(
            name=name,
            label="자바에서 고른 전략",
            rules={
                "entry": [
                    {
                        "left": {"kind": "indicator", "name": "rsi", "args": {"period": 14}},
                        "op": "<",
                        "right": {"kind": "const", "value": 30},
                    }
                ],
                "exit": [
                    {
                        "left": {"kind": "indicator", "name": "rsi", "args": {"period": 14}},
                        "op": ">",
                        "right": {"kind": "const", "value": 70},
                    }
                ],
            },
            timeframe="15m",
            symbols=(),
            cash=D("100000"),
            stop_pct=D("0.05"),
            created_at=NOW,
        ),
        directory,
    )


def body(**over: object) -> dict[str, object]:
    """자바 화면에서 읽어 옮겨 적는 값들. **낙폭은 화면과 같은 퍼센트**다."""
    return {
        "symbol": "AAPL",
        "bars": 17383,
        "fills": 1473,
        "total_return_pct": "12.34",
        "max_drawdown_pct": "-8.5",
        "win_rate_pct": "43.2",
        "sharpe": "1.15",
        "start": "2024-01-01",
        "end": "2026-07-28",
        "note": "자바 워크포워드 통과",
        **over,
    }


# ======================================================================
# 기본
# ======================================================================
def test_가져오면_검증된다(tmp_path: Path):
    make(tmp_path)
    service.import_backtest("j1", body(), directory=tmp_path, now=NOW)

    bt = load("j1", tmp_path).backtest
    assert bt is not None
    assert bt["fills"] == 1473
    assert bt["symbol"] == "AAPL"


def test_출처가_남는다(tmp_path: Path):
    """★ 이 숫자가 우리 엔진에서 나온 것이 아님을 나중에도 알아야 한다."""
    make(tmp_path)
    service.import_backtest("j1", body(), directory=tmp_path, now=NOW)

    bt = load("j1", tmp_path).backtest
    assert bt["source"] == "java"
    assert bt["note"] == "자바 워크포워드 통과"
    assert bt["period"] == "2024-01-01~2026-07-28"


def test_우리가_돌린_백테스트에는_출처가_java_가_아니다(tmp_path: Path):
    """두 경로가 같은 칸을 쓰므로, 섞이면 구분할 수 없게 된다."""
    make(tmp_path)
    service.record_backtest(
        "j1",
        {
            "symbols": ["AAPL"],
            "bars": 500,
            "fills": 10,
            "total_return_pct": "1.0",
            "sharpe": 0.5,
            "max_drawdown": -0.05,
            "win_rate": 0.5,
            "digest": "abc",
            "report": "r.html",
        },
        directory=tmp_path,
        now=NOW,
    )
    assert load("j1", tmp_path).backtest.get("source") in (None, "python")


# ======================================================================
# 가드 — 파이썬 백테스트와 같은 것을 적용한다
# ======================================================================
def test_체결이_0이면_거부한다(tmp_path: Path):
    make(tmp_path)
    with pytest.raises(ConfigError, match="체결이 한 건도"):
        service.import_backtest("j1", body(fills=0), directory=tmp_path, now=NOW)
    assert load("j1", tmp_path).backtest is None


def test_자산이_음수가_된_결과는_거부한다(tmp_path: Path):
    """자바 쪽엔 증거금 계층이 있어 안 나와야 하지만, **옮겨 적는 값**이다."""
    make(tmp_path)
    with pytest.raises(ConfigError, match="자산이 0 아래"):
        service.import_backtest("j1", body(max_drawdown_pct="-124.25"), directory=tmp_path, now=NOW)
    assert load("j1", tmp_path).backtest is None


def test_낙폭은_퍼센트로_받는다(tmp_path: Path):
    """★ 화면에 -8.5% 로 보이는 값을 그대로 친다. 소수(-0.085)로 받으면
    -85% 를 -0.85% 로 오해해 통과시킨다."""
    make(tmp_path)
    service.import_backtest("j1", body(max_drawdown_pct="-8.5"), directory=tmp_path, now=NOW)

    bt = load("j1", tmp_path).backtest
    # 내부 저장은 파이썬 백테스트와 같은 소수 단위여야 화면이 한 벌로 그린다
    assert abs(float(bt["max_drawdown"]) - (-0.085)) < 1e-12


@pytest.mark.parametrize("bad", ["", "abc", None])
def test_숫자가_아니면_거부한다(bad: object, tmp_path: Path):
    make(tmp_path)
    with pytest.raises(ConfigError):
        service.import_backtest("j1", body(total_return_pct=bad), directory=tmp_path, now=NOW)


def test_심볼이_없으면_거부한다(tmp_path: Path):
    """무엇으로 검증했는지 모르는 기록은 게이트를 통과시킬 자격이 없다."""
    make(tmp_path)
    with pytest.raises(ConfigError, match="symbol"):
        service.import_backtest("j1", body(symbol=""), directory=tmp_path, now=NOW)


def test_없는_프리셋이면_거부한다(tmp_path: Path):
    with pytest.raises(Exception):  # noqa: B017 - 로딩 계층의 예외를 그대로 올린다
        service.import_backtest("nope", body(), directory=tmp_path, now=NOW)


def test_체결수가_봉수보다_많으면_거부한다(tmp_path: Path):
    """옮겨 적다가 자리를 바꾼 흔한 실수다 (봉 1473 / 체결 17383)."""
    make(tmp_path)
    with pytest.raises(ConfigError, match="체결"):
        service.import_backtest("j1", body(bars=1473, fills=17383), directory=tmp_path, now=NOW)


# ======================================================================
# 게이트와의 연결
# ======================================================================
def test_가져온_기록으로_게이트_4를_통과한다(tmp_path: Path):
    """★ 이 워크플로 전체의 목적이다 — 게이트를 열지 않고 통과시킨다."""
    from qus.presets import load as load_preset

    make(tmp_path)
    service.import_backtest("j1", body(), directory=tmp_path, now=NOW)

    # 게이트 5가 보는 것은 `backtest is None` 여부다
    assert load_preset("j1", tmp_path).backtest is not None


# ======================================================================
# 자바 기록을 파이썬 백테스트가 덮어쓰지 않는다
# ======================================================================
def test_파이썬_백테스트가_자바_기록을_말없이_덮지_않는다(tmp_path: Path):
    """★ 전략 선택은 자바가 한다. 파이썬 백테스트에는 **리스크 계층이 없어서**
    (`BacktestEngine(risk=None)`) 같은 전략도 다르게 나온다.

    그 결과가 자바 검증을 조용히 대체하면, 사람은 자바에서 본 성적을 믿으면서
    실제로는 다른 근거로 자동매매를 돌리게 된다.
    """
    make(tmp_path)
    service.import_backtest("j1", body(), directory=tmp_path, now=NOW)

    with pytest.raises(ConfigError, match="자바"):
        service.record_backtest(
            "j1",
            {
                "symbols": ["AAPL"],
                "bars": 500,
                "fills": 10,
                "total_return_pct": "1.0",
                "sharpe": 0.5,
                "max_drawdown": -0.05,
                "win_rate": 0.5,
                "digest": "abc",
                "report": "r.html",
            },
            directory=tmp_path,
            now=NOW,
        )

    assert load("j1", tmp_path).backtest["source"] == "java", "자바 기록이 사라졌다"


def test_자바_기록은_자바로_다시_덮을_수_있다(tmp_path: Path):
    """같은 출처끼리는 갱신이다 — 자바에서 다시 돌렸을 때 막으면 안 된다."""
    make(tmp_path)
    service.import_backtest("j1", body(), directory=tmp_path, now=NOW)
    service.import_backtest("j1", body(fills=99), directory=tmp_path, now=NOW)

    assert load("j1", tmp_path).backtest["fills"] == 99


def test_파이썬_기록은_파이썬으로_덮을_수_있다(tmp_path: Path):
    """기존 동작을 바꾸지 않는다."""
    make(tmp_path)
    result = {
        "symbols": ["AAPL"],
        "bars": 500,
        "fills": 10,
        "total_return_pct": "1.0",
        "sharpe": 0.5,
        "max_drawdown": -0.05,
        "win_rate": 0.5,
        "digest": "abc",
        "report": "r.html",
    }
    service.record_backtest("j1", result, directory=tmp_path, now=NOW)
    service.record_backtest("j1", {**result, "fills": 20}, directory=tmp_path, now=NOW)

    assert load("j1", tmp_path).backtest["fills"] == 20
