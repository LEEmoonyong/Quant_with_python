"""전략 프리셋 저장소 + 생성 흐름 테스트.

핵심 검증 둘:
1. **백테스트를 통과해야 저장된다** — 검증 안 된 전략이 그룹에 들어가면 안 된다
2. **이름이 파일명이 되므로 경로 조작을 막는다**
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from qus.core.errors import ConfigError, StrategyError
from qus.core.models import Bar, Timeframe
from qus.presets import Preset, delete, list_presets, load, save, validate_name
from qus.web import service

D = Decimal
NOW = datetime(2026, 7, 26, 12, 0, tzinfo=UTC)

SETTINGS = {
    "costs": {
        "commission_bps": 25.0,
        "min_commission_usd": 0.0,
        "sec_fee_bps": 0.206,
        "taf_per_share_usd": 0.000166,
        "slippage_bps_daily": 5.0,
        "slippage_bps_intraday": 10.0,
    }
}


class FakeRepo:
    def __init__(self, bars: list[Bar] | None = None) -> None:
        self._bars = bars or []

    def load(self, symbol, tf, start, end):  # noqa: ANN001, ANN201
        return [b for b in self._bars if b.symbol == symbol and b.tf is tf]


def make_bars(n: int = 120, symbol: str = "AAPL") -> list[Bar]:
    """교차가 여러 번 나는 톱니 — 체결이 나야 검증이 의미를 갖는다."""
    out: list[Bar] = []
    price = D("100")
    for i in range(n):
        price += D("2") if (i // 10) % 2 == 0 else D("-2")
        out.append(
            Bar(
                symbol=symbol,
                ts=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=i),
                tf=Timeframe.D1,
                open=price,
                high=price + D("1"),
                low=price - D("1"),
                close=price,
                volume=D("1000"),
            )
        )
    return out


def ind(name: str, **args: float) -> dict:
    return {"kind": "indicator", "name": name, "args": args}


BODY = {
    "name": "my-cross",
    "label": "내 교차 전략",
    "symbols": ["AAPL"],
    "timeframe": "1d",
    "cash": "100000",
    "stop_pct": "0.05",
    "rules": {
        "entry": [
            {"left": ind("sma", period=4), "op": "cross_above", "right": ind("sma", period=8)}
        ],
        "exit": [
            {"left": ind("sma", period=4), "op": "cross_below", "right": ind("sma", period=8)}
        ],
    },
}


def create(tmp_path: Path, **over: object) -> dict:
    body = {**BODY, **over}
    return service.create_preset(
        body,
        repo=FakeRepo(make_bars()),
        settings=SETTINGS,
        report_dir=tmp_path / "reports",
        directory=tmp_path / "presets",
        now=NOW,
    )


# ----------------------------------------------------------------------
# 이름 검증 (파일명이 된다)
# ----------------------------------------------------------------------
@pytest.mark.parametrize("name", ["a", "my-strategy", "sma_20_60", "x" * 64])
def test_유효한_이름(name):
    assert validate_name(name) == name.lower()


@pytest.mark.parametrize(
    "name", ["", " ", "../evil", "a/b", "a\\b", "한글", "x" * 65, "-starts-with-dash", "UPPER OK?"]
)
def test_경로조작_가능한_이름은_거부된다(name):
    """★ 이름이 파일명이 된다. `../` 가 통과하면 아무 곳에나 쓸 수 있다."""
    with pytest.raises(ConfigError):
        validate_name(name)


def test_대문자는_소문자로_정규화된다():
    assert validate_name("MyStrategy") == "mystrategy"


# ----------------------------------------------------------------------
# 저장 / 조회 / 삭제
# ----------------------------------------------------------------------
def preset(name: str = "p1") -> Preset:
    return Preset(
        name=name,
        label="테스트 전략",
        rules={"entry": [], "exit": []},
        timeframe="1d",
        symbols=("AAPL", "MSFT"),
        cash=D("100000"),
        stop_pct=D("0.05"),
        created_at=NOW,
    )


def test_저장하고_다시_읽는다(tmp_path: Path):
    save(preset(), tmp_path)
    got = load("p1", tmp_path)
    assert got.label == "테스트 전략"
    assert got.symbols == ("AAPL", "MSFT")
    assert got.cash == D("100000")


def test_돈은_문자열로_저장된다(tmp_path: Path):
    """YAML 이 float 로 읽으면 이진 오차가 들어온다 (D-007)."""
    save(preset(), tmp_path)
    text = (tmp_path / "p1.yaml").read_text(encoding="utf-8")
    assert "'100000'" in text or '"100000"' in text


def test_한글_라벨이_보존된다(tmp_path: Path):
    save(preset(), tmp_path)
    assert "테스트 전략" in (tmp_path / "p1.yaml").read_text(encoding="utf-8")


def test_목록은_최신순(tmp_path: Path):
    from dataclasses import replace

    save(replace(preset("old"), created_at=NOW - timedelta(days=1)), tmp_path)
    save(replace(preset("new"), created_at=NOW), tmp_path)
    assert [p.name for p in list_presets(tmp_path)] == ["new", "old"]


def test_깨진_파일은_건너뛴다(tmp_path: Path):
    """하나가 깨져도 목록 전체가 죽으면 안 된다."""
    save(preset("good"), tmp_path)
    (tmp_path / "broken.yaml").write_text("not: a: valid: preset", encoding="utf-8")
    names = [p.name for p in list_presets(tmp_path)]
    assert "good" in names


def test_삭제(tmp_path: Path):
    save(preset(), tmp_path)
    assert delete("p1", tmp_path) is True
    assert delete("p1", tmp_path) is False  # 두 번째는 없음


def test_없는_프리셋을_읽으면_예외(tmp_path: Path):
    with pytest.raises(ConfigError, match="프리셋이 없다"):
        load("nope", tmp_path)


def test_빈_디렉터리는_빈_목록(tmp_path: Path):
    assert list_presets(tmp_path / "nope") == []


# ----------------------------------------------------------------------
# ★ 생성은 규칙만 저장한다 — 검증은 백테스트 탭에서 ★
# ----------------------------------------------------------------------
def test_생성하면_규칙만_저장된다(tmp_path: Path):
    """예전에는 저장 시점에 백테스트를 돌렸고, 그래서 **봉이 없으면 전략을 만들
    수조차 없었다.** 지금은 규칙만 저장한다 — 자동매매를 막는 것은 그룹 게이트 4다.
    """
    result = create(tmp_path)
    saved = load("my-cross", tmp_path / "presets")

    assert result["validated"] is False
    assert saved.backtest is None
    assert saved.rules == BODY["rules"]
    assert saved.label == "내 교차 전략"


def test_봉이_없어도_저장은_된다(tmp_path: Path):
    """★ 검증 안 된 전략이 **자동매매에 들어가는 것**을 막는 것은 그룹 게이트 4다.

    저장 자체를 막으면 봉이 없을 때 전략을 적을 수조차 없다.
    """
    service.create_preset(BODY, directory=tmp_path / "presets", now=NOW)
    assert (tmp_path / "presets" / "my-cross.yaml").exists()
    assert load("my-cross", tmp_path / "presets").backtest is None


def test_규칙이_틀리면_저장되지_않는다(tmp_path: Path):
    with pytest.raises(StrategyError):
        create(tmp_path, rules={"entry": [], "exit": []})  # 빈 진입 조건
    assert not (tmp_path / "presets" / "my-cross.yaml").exists()


# `symbols: []` 는 더 이상 오류가 아니다 — 서버가 저장된 봉에서 검증용으로 고른다
# (`test_심볼_없이도_만들어진다`).
@pytest.mark.parametrize(
    ("over", "msg"),
    [
        ({"timeframe": "99x"}, "타임프레임"),
        ({"stop_pct": "0"}, "stop_pct"),
        ({"stop_pct": "1"}, "stop_pct"),
        ({"cash": "abc"}, "cash"),
        ({"name": "../evil"}, "프리셋 이름"),
    ],
)
def test_잘못된_생성_요청은_거부된다(tmp_path: Path, over, msg):
    with pytest.raises(ConfigError, match=msg):
        create(tmp_path, **over)


def test_검증된_프리셋은_validated_로_표시된다(tmp_path: Path):
    create(tmp_path)
    rows = service.list_presets(tmp_path / "presets")
    assert rows[0]["validated"] is False  # 저장 시점엔 미검증


def test_규칙_메타를_알려준다():
    meta = service.rule_meta()
    assert "sma" in meta["indicators"]
    assert "cross_above" in meta["operators"]
    assert "1d" in meta["timeframes"]


# ----------------------------------------------------------------------
# TA-Lib 함수 규칙 (옵션 B ②③)
# ----------------------------------------------------------------------
def _talib_rules(name: str = "CCI", **args: float) -> dict:
    return {
        "entry": [
            {
                "left": {"kind": "talib", "name": name, "args": args},
                "op": "<",
                "right": {"kind": "const", "value": 500},
            }
        ],
        "exit": [],
    }


def test_TA_Lib_함수로_만든_프리셋이_저장된다(tmp_path: Path):
    """★ 화면이 보내는 형태가 그대로 통과하는지 — 메타·파싱·워밍업·백테스트 전 경로.

    `create_preset` 은 저장 전에 백테스트를 돌리므로, 여기까지 오면 TA-Lib 함수를
    쓴 규칙이 실제로 계산됐다는 뜻이다.
    """
    pytest.importorskip("talib", reason="TA-Lib is an optional extra")

    out = create(tmp_path, name="cci-dip", rules=_talib_rules(timeperiod=14))
    assert (tmp_path / "presets" / "cci-dip.yaml").exists()
    assert out["validated"] is False  # 저장만 한다. 검증은 백테스트 탭에서


def test_TA_Lib_다중_출력_성분도_저장된다(tmp_path: Path):
    pytest.importorskip("talib", reason="TA-Lib is an optional extra")

    create(tmp_path, name="macd-sig", rules=_talib_rules("MACD.macdsignal"))
    assert (tmp_path / "presets" / "macd-sig.yaml").exists()


def test_TA_Lib_함수_이름이_틀리면_저장되지_않는다(tmp_path: Path):
    """★ 오타를 조립 시점에 잡는다. 백테스트를 다 돌린 뒤가 아니다."""
    pytest.importorskip("talib", reason="TA-Lib is an optional extra")

    with pytest.raises(StrategyError, match="TA-Lib"):
        create(tmp_path, name="typo", rules=_talib_rules("NOSUCHFUNC"))
    assert not (tmp_path / "presets" / "typo.yaml").exists()


def test_다중_출력을_성분_없이_쓰면_저장되지_않는다(tmp_path: Path):
    pytest.importorskip("talib", reason="TA-Lib is an optional extra")

    with pytest.raises(StrategyError, match="출력"):
        create(tmp_path, name="ambiguous", rules=_talib_rules("MACD"))
    assert not (tmp_path / "presets" / "ambiguous.yaml").exists()


# ----------------------------------------------------------------------
# 저장은 검증 없이 — 게이트는 그룹에서 지킨다
# ----------------------------------------------------------------------
def make(tmp_path: Path, **over: object) -> dict:
    body = {k: v for k, v in BODY.items() if k not in ("symbols", "start", "end")}
    body.update(over)
    return service.create_preset(body, directory=tmp_path / "presets", now=NOW)


def test_봉이_하나도_없어도_전략이_만들어진다(tmp_path: Path):
    """★ 5분봉 규칙을 적으려는데 "5m 봉이 저장된 종목이 하나도 없다"로 막혔다.

    전략 만들기는 "어떤 조건에서 살까"를 적는 곳이다. 종목도 기간도 그 질문의
    답이 아니므로, 봉이 없다고 규칙을 못 적을 이유가 없다.
    """
    out = make(tmp_path, timeframe="5m")
    assert out["validated"] is False
    assert (tmp_path / "presets" / "my-cross.yaml").exists()


def test_저장된_전략은_미검증이다(tmp_path: Path):
    """★ 안전은 여기가 아니라 그룹 게이트 4가 지킨다.

    `backtest is None` 이면 `check_runnable` 이 자동매매를 거부한다.
    """
    make(tmp_path)
    assert load("my-cross", tmp_path / "presets").backtest is None


def test_백테스트를_기록하면_검증된다(tmp_path: Path):
    """백테스트 탭에서 돌리면 이 기록이 붙고, 그때 자동매매에 넣을 수 있게 된다."""
    make(tmp_path)
    service.record_backtest(
        "my-cross",
        {
            "symbols": ["TSLA"],
            "bars": 500,
            "fills": 12,
            "total_return_pct": Decimal("3.5"),
            "sharpe": 0.4,
            "max_drawdown": -0.1,
            "win_rate": 0.5,
            "digest": "abc123",
            "report": "r.html",
        },
        directory=tmp_path / "presets",
        now=NOW,
    )
    saved = load("my-cross", tmp_path / "presets")
    assert saved.backtest is not None
    assert saved.backtest["digest"] == "abc123"
    assert saved.symbols == ("TSLA",)  # 무엇으로 검증했는지 남는다


def test_화면에_심볼_입력칸이_없다():
    from qus.web.page import PAGE_HTML

    assert "bd-symbols" not in PAGE_HTML


# ----------------------------------------------------------------------
# 0 체결 백테스트는 검증이 아니다 (실측 2026-07-28)
# ----------------------------------------------------------------------
def _bt_result(fills: int, symbols=("AAPL",)) -> dict:  # noqa: ANN001
    return {
        "symbols": list(symbols),
        "bars": 173,
        "fills": fills,
        "total_return_pct": "0",
        "sharpe": 0.0,
        "max_drawdown": 0.0,
        "win_rate": 0.0,
        "digest": "e3b0c44298fc1c14",
        "report": "AAPL_rule_5m.html",
    }


def _save_unvalidated(directory: Path, name: str = "zero") -> None:
    from qus.presets import Preset, save

    save(
        Preset(
            name=name,
            label=name,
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
            timeframe="5m",
            symbols=(),
            cash=Decimal("100000"),
            stop_pct=Decimal("0.05"),
            created_at=datetime(2026, 7, 28, tzinfo=UTC),
        ),
        directory,
    )


def test_체결이_0이면_검증으로_치지_않는다(tmp_path: Path):
    """★ 실측 ★ 진입·청산 조건이 같은 전략이 173봉 0체결로 돌았는데 '검증됨'이
    됐고, 그대로 자동매매 그룹에 들어가 2시간 동안 주문을 한 건도 내지 않았다.

    **한 번도 사고팔지 않은 백테스트는 그 전략에 대해 아무것도 증명하지 않는다.**
    게이트 4가 보는 것이 이 기록이므로, 여기서 막지 않으면 게이트가 통과시킨다.
    """
    from qus.core.errors import ConfigError
    from qus.presets import load
    from qus.web import service

    _save_unvalidated(tmp_path)
    with pytest.raises(ConfigError, match="체결이 한 건도"):
        service.record_backtest(
            "zero", _bt_result(fills=0), directory=tmp_path, now=datetime(2026, 7, 28, tzinfo=UTC)
        )

    assert load("zero", tmp_path).backtest is None, "거부됐는데 기록이 남으면 안 된다"


def test_체결이_있으면_검증된다(tmp_path: Path):
    from qus.presets import load
    from qus.web import service

    _save_unvalidated(tmp_path)
    service.record_backtest(
        "zero", _bt_result(fills=4), directory=tmp_path, now=datetime(2026, 7, 28, tzinfo=UTC)
    )

    saved = load("zero", tmp_path)
    assert saved.backtest is not None
    assert saved.backtest["fills"] == 4


def test_자산이_음수가_된_백테스트는_검증으로_치지_않는다(tmp_path: Path):
    """★ 실측 2026-07-28 ★ MDD -124.25% 인 결과가 '검증됨'으로 저장됐다.

    낙폭이 -100% 를 넘는다는 것은 **자산이 0 아래로 내려갔다**는 뜻이다. 현금
    계좌에서 일어날 수 없는 일이고, 실제로 그 백테스트는 현금이 -$1,787만까지
    갔다(10만 달러 계좌로 1,842만 달러어치를 들고 있었다).

    시뮬 브로커는 매수여력을 **일부러** 검사하지 않는다("리스크 계층의 책임",
    `sim_broker` docstring). 그런데 백테스트에는 그 리스크 계층이 없다. 그 구멍이
    막히기 전까지, 최소한 **불가능한 결과가 검증을 통과하지는 않게** 한다.
    """
    from qus.core.errors import ConfigError
    from qus.presets import load
    from qus.web import service

    _save_unvalidated(tmp_path)
    result = _bt_result(fills=496)
    result["max_drawdown"] = -1.2425275177402102

    with pytest.raises(ConfigError, match="자산이 0 아래"):
        service.record_backtest(
            "zero", result, directory=tmp_path, now=datetime(2026, 7, 28, tzinfo=UTC)
        )

    assert load("zero", tmp_path).backtest is None


def test_낙폭이_100퍼센트_미만이면_검증된다(tmp_path: Path):
    """-99% 는 처참하지만 가능한 결과다. 가능한 것을 막지 않는다."""
    from qus.presets import load
    from qus.web import service

    _save_unvalidated(tmp_path)
    result = _bt_result(fills=10)
    result["max_drawdown"] = -0.99

    service.record_backtest(
        "zero", result, directory=tmp_path, now=datetime(2026, 7, 28, tzinfo=UTC)
    )

    assert load("zero", tmp_path).backtest is not None
