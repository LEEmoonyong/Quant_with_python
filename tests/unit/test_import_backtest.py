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

from qus.core.errors import ConfigError, QusError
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


# ======================================================================
# ★ 자바 규칙 대조 — 옮겨 적기가 틀리면 여기서 걸린다
# ======================================================================
# 이 워크플로를 고른 이유가 "자바에서 본 것과 다른 것을 실행하지 않기 위해서"인데,
# 정작 그 한 지점만 검사가 없었다 (실측 2026-08-04):
#
#   자바에서 본 전략   RSI(14) < 30
#   파이썬에 적은 것   RSI(14) < 70   ← 오타
#   가져오기           validated=True, source=java
#   게이트 5           통과
#
# 사람이 손으로 옮기는 구조라 오타는 **반드시** 난다. 임계값 하나가 뒤집히면
# 정반대 전략이 되고 화면에는 "자바 검증됨 · 수익률 35.2%" 라고 뜬다.


def rsi_rules(threshold: float, period: int = 14) -> dict:
    return {
        "entry": [
            {
                "left": {"kind": "indicator", "name": "rsi", "args": {"period": period}},
                "op": "<",
                "right": {"kind": "const", "value": threshold},
            }
        ],
        "exit": [],
    }


def preset_with_rules(directory, rules: dict, name: str = "mine") -> None:
    service.create_preset(
        {"name": name, "timeframe": "1d", "stop_pct": "0.05", "rules": rules},
        directory=directory,
        now=NOW,
    )


JAVA_RESULT = {
    "symbol": "AAPL",
    "bars": 500,
    "fills": 40,
    "total_return_pct": "35.2",
    "max_drawdown_pct": "12.0",
}


def test_규칙이_같으면_대조됨으로_기록된다(tmp_path):
    preset_with_rules(tmp_path, rsi_rules(30))

    out = service.import_backtest(
        "mine", {**JAVA_RESULT, "rules": rsi_rules(30)}, directory=tmp_path, now=NOW
    )

    assert out["rules_matched"] is True
    assert out["backtest"]["rules_matched"] is True


def test_임계값이_다르면_거부한다(tmp_path):
    """★ 30 과 70 은 정반대 전략이다. 이걸 놓치면 워크플로가 무의미하다."""
    preset_with_rules(tmp_path, rsi_rules(70))  # 오타

    with pytest.raises(ConfigError, match="자바 규칙과 이 전략의 규칙이 다르다"):
        service.import_backtest(
            "mine", {**JAVA_RESULT, "rules": rsi_rules(30)}, directory=tmp_path, now=NOW
        )


def test_거부_메시지가_양쪽_규칙을_보여준다(tmp_path):
    """어디가 다른지 안 보이면 사용자가 찾을 수 없다."""
    preset_with_rules(tmp_path, rsi_rules(70))

    with pytest.raises(ConfigError) as exc:
        service.import_backtest(
            "mine", {**JAVA_RESULT, "rules": rsi_rules(30)}, directory=tmp_path, now=NOW
        )

    assert "< 70" in str(exc.value), "파이썬 쪽 규칙"
    assert "< 30" in str(exc.value), "자바 쪽 규칙"


def test_기간이_다르면_거부한다(tmp_path):
    preset_with_rules(tmp_path, rsi_rules(30, period=14))

    with pytest.raises(ConfigError, match="규칙이 다르다"):
        service.import_backtest(
            "mine",
            {**JAVA_RESULT, "rules": rsi_rules(30, period=21)},
            directory=tmp_path,
            now=NOW,
        )


# -- 표기가 달라도 같은 규칙이면 통과해야 한다 --------------------------
def test_기본값을_명시해도_같은_규칙이다(tmp_path):
    """`offset: 0` 이 있고 없고는 같은 규칙이다. dict 를 직접 비교하면 여기서 갈린다."""
    preset_with_rules(tmp_path, rsi_rules(30))
    verbose = rsi_rules(30)
    verbose["entry"][0]["left"]["offset"] = 0
    verbose["entry"][0]["left"]["mult"] = 1

    out = service.import_backtest(
        "mine", {**JAVA_RESULT, "rules": verbose}, directory=tmp_path, now=NOW
    )

    assert out["rules_matched"] is True


def test_정수와_실수는_같은_값이다(tmp_path):
    preset_with_rules(tmp_path, rsi_rules(30))

    out = service.import_backtest(
        "mine", {**JAVA_RESULT, "rules": rsi_rules(30.0)}, directory=tmp_path, now=NOW
    )

    assert out["rules_matched"] is True


def test_JSON_문자열로_보내도_된다(tmp_path):
    """자바가 문자열로 뱉을 수 있다. 화면의 textarea 도 문자열을 준다."""
    import json as _json

    preset_with_rules(tmp_path, rsi_rules(30))

    out = service.import_backtest(
        "mine",
        {**JAVA_RESULT, "rules": _json.dumps(rsi_rules(30))},
        directory=tmp_path,
        now=NOW,
    )

    assert out["rules_matched"] is True


# -- 안 보내는 경우 -----------------------------------------------------
def test_규칙을_안_보내면_대조_안_됨으로_기록된다(tmp_path):
    """★ 자바 쪽에 내보내기가 아직 없을 수 있다. 없는 것을 필수로 만들면
    지금 있는 흐름이 통째로 막힌다 — 대신 기록에 남겨 화면이 표시한다."""
    preset_with_rules(tmp_path, rsi_rules(30))

    out = service.import_backtest("mine", JAVA_RESULT, directory=tmp_path, now=NOW)

    assert out["rules_matched"] is False
    assert out["backtest"]["rules_matched"] is False
    assert out["validated"] is True, "대조를 안 했다고 검증까지 막지는 않는다"


def test_빈_문자열도_대조_안_함이다(tmp_path):
    preset_with_rules(tmp_path, rsi_rules(30))

    out = service.import_backtest(
        "mine", {**JAVA_RESULT, "rules": "   "}, directory=tmp_path, now=NOW
    )

    assert out["rules_matched"] is False


# -- 잘못된 입력 --------------------------------------------------------
def test_JSON_이_아니면_거부한다(tmp_path):
    preset_with_rules(tmp_path, rsi_rules(30))

    with pytest.raises(ConfigError, match="JSON 이 아니다"):
        service.import_backtest(
            "mine", {**JAVA_RESULT, "rules": "{not json"}, directory=tmp_path, now=NOW
        )


def test_파이썬이_표현할_수_없는_규칙은_거부한다(tmp_path):
    """★ 덤으로 얻는 것 — 자바가 보낸 규칙도 유효해야 한다."""
    preset_with_rules(tmp_path, rsi_rules(30))
    bogus = {
        "entry": [
            {
                "left": {"kind": "indicator", "name": "없는지표", "args": {"period": 14}},
                "op": "<",
                "right": {"kind": "const", "value": 30},
            }
        ],
        "exit": [],
    }

    # 규칙 파싱이 내는 예외는  다. 둘 다  라 HTTP 계층은
    # 같게 다루지만, 테스트는 실제 타입을 적는다.
    from qus.core.errors import StrategyError

    with pytest.raises(StrategyError, match="모르는 지표"):
        service.import_backtest(
            "mine", {**JAVA_RESULT, "rules": bogus}, directory=tmp_path, now=NOW
        )


# ======================================================================
# ★ 자바 규칙으로 전략을 **만든다** — 옮겨 적는 단계를 없앤다
# ======================================================================
# 원래 흐름은 "자바에서 보고 → 사람이 파이썬에서 똑같이 만들고 → 성적을 붙인다"
# 였다. 그 가운데 단계가 오타가 나는 유일한 자리다. 자바가 규칙을 기계가 읽을 수
# 있게 내보내 주는 지금, 옮겨 적을 이유가 없다.
#
# 비교해서 잡는 것보다 **틀릴 자리를 없애는 편**이 낫다.

#: 자바 `PythonRuleExporterTest` 가 고정한 실제 출력.
JAVA_JSON = (
    '{"entry":[{"left":{"kind":"indicator","name":"rsi","args":{"period":14}},'
    '"op":"<=","right":{"kind":"const","value":30}}],"exit":[]}'
)


def test_없는_전략이면_자바_규칙으로_만든다(tmp_path):
    out = service.import_backtest(
        "java-rsi",
        {**JAVA_RESULT, "rules": JAVA_JSON, "timeframe": "1d"},
        directory=tmp_path,
        now=NOW,
    )

    assert out["created"] is True
    assert out["validated"] is True
    made = load("java-rsi", tmp_path)
    assert made.rules["entry"][0]["op"] == "<=", "자바 규칙 그대로여야 한다"
    assert made.rules["entry"][0]["right"]["value"] == 30
    assert made.timeframe == "1d"
    assert made.backtest["source"] == "java"


def test_만들어_쓰면_대조는_동어반복이다(tmp_path):
    """같은 JSON 으로 만들었으니 당연히 같다. **그게 목적이다.**"""
    out = service.import_backtest(
        "java-rsi",
        {**JAVA_RESULT, "rules": JAVA_JSON, "timeframe": "1d"},
        directory=tmp_path,
        now=NOW,
    )

    assert out["rules_matched"] is True


def test_이미_있으면_만들지_않고_대조만_한다(tmp_path):
    """★ 사용자가 고치던 전략을 덮어쓰면 안 된다."""
    preset_with_rules(tmp_path, rsi_rules(30), name="mine")

    out = service.import_backtest(
        "mine",
        {**JAVA_RESULT, "rules": rsi_rules(30), "timeframe": "5m"},
        directory=tmp_path,
        now=NOW,
    )

    assert out["created"] is False
    assert load("mine", tmp_path).timeframe == "1d", "TF 를 덮어쓰지 않았다"


def test_TF_가_없으면_만들지_않는다(tmp_path):
    """★ 규칙 JSON 에 TF 가 없다. 추측하면 티커 설정과 어긋나 그룹이 안 뜬다."""
    with pytest.raises(ConfigError, match="타임프레임이 필요하다"):
        service.import_backtest(
            "java-rsi", {**JAVA_RESULT, "rules": JAVA_JSON}, directory=tmp_path, now=NOW
        )


def test_규칙도_없으면_무엇이_필요한지_알려준다(tmp_path):
    with pytest.raises(ConfigError, match="자바 규칙 JSON 을 함께 붙여넣으면"):
        service.import_backtest("no-such", JAVA_RESULT, directory=tmp_path, now=NOW)


def test_만들_때도_규칙_검증을_거친다(tmp_path):
    """★ `create_preset` 을 그대로 쓰므로 오타난 지표·인자가 여기서 걸린다."""
    bogus = {
        "entry": [
            {
                "left": {"kind": "pattern", "name": "없는패턴"},
                "op": ">",
                "right": {"kind": "const", "value": 0},
            }
        ],
        "exit": [],
    }

    with pytest.raises(QusError, match="모르는 차트 패턴"):
        service.import_backtest(
            "bad", {**JAVA_RESULT, "rules": bogus, "timeframe": "1d"}, directory=tmp_path, now=NOW
        )
    assert not (tmp_path / "bad.yaml").exists(), "실패했으면 파일이 남으면 안 된다"


def test_손절을_지정할_수_있다(tmp_path):
    service.import_backtest(
        "java-rsi",
        {**JAVA_RESULT, "rules": JAVA_JSON, "timeframe": "1d", "stop_pct": "0.03"},
        directory=tmp_path,
        now=NOW,
    )

    assert load("java-rsi", tmp_path).stop_pct == Decimal("0.03")


def test_YAML_이_깨진_파일을_덮어쓰지_않는다(tmp_path):
    """★ `exists` 가 `load` 의 성공 여부가 아니라 **파일 유무**를 보는 이유다.

    깨진 파일을 "없다"로 삼키면 사용자가 고치던 것이 사라진다.
    """
    (tmp_path / "broken.yaml").write_text("{{{ 깨진 YAML", encoding="utf-8")

    with pytest.raises(ConfigError):
        service.import_backtest(
            "broken",
            {**JAVA_RESULT, "rules": JAVA_JSON, "timeframe": "1d"},
            directory=tmp_path,
            now=NOW,
        )
    assert "깨진 YAML" in (tmp_path / "broken.yaml").read_text(encoding="utf-8")
