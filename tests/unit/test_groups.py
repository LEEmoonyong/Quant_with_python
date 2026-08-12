"""전략 그룹 + 세션 감독 테스트.

**이 파일이 지키는 것은 "돌아가는가"가 아니라 "돌면 안 될 때 안 도는가"다.**
그룹은 사람이 버튼을 누르면 장중 내내 자동으로 주문을 낸다. 게이트가 유일한
방어선이고, 하나라도 뚫리면 검증 안 된 전략이 실계좌에 주문을 낼 수 있다.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from qus.adapters.kis.codec import UsExchange
from qus.config import Secrets
from qus.core.errors import ConfigError, KillSwitchActive, StrategyError
from qus.core.models import Bar, Side, Signal, Timeframe
from qus.core.strategy.base import Strategy
from qus.core.strategy.composite import CompositeStrategy
from qus.core.strategy.context import StrategyContext
from qus.groups import Group, build, check_runnable, delete, list_groups, load, save
from qus.presets import Preset
from qus.presets import save as save_preset
from qus.web import sessions

D = Decimal
NOW = datetime(2026, 7, 26, 12, 0, tzinfo=UTC)
TODAY = NOW.date()


# ----------------------------------------------------------------------
# 공통
# ----------------------------------------------------------------------
def secrets(tmp_path: Path, *, env: str = "paper", live: bool = False, cap: int = 15) -> Secrets:
    return Secrets(
        kis_env=env,
        live_trading_enabled=live,
        kill_switch_file=str(tmp_path / "KILL"),
        data_dir=str(tmp_path / "data"),
        state_db_path=str(tmp_path / "state.sqlite"),
        kis_ws_max_subscriptions=cap,
    )


def resolver(known: set[str] | None = None):  # noqa: ANN201
    table = known if known is not None else {"AAPL", "MSFT"}

    def resolve(symbol: str) -> UsExchange:
        if symbol.upper() not in table:
            raise ConfigError(f"거래소를 모르는 심볼이다: {symbol!r}")
        return UsExchange.NASDAQ

    return resolve


def make_preset(tmp_path: Path, name: str = "p1", *, validated: bool = True, tf: str = "1d"):  # noqa: ANN201
    preset = Preset(
        name=name,
        label=f"전략 {name}",
        rules={"entry": [], "exit": []},
        timeframe=tf,
        symbols=("AAPL",),
        cash=D("100000"),
        stop_pct=D("0.05"),
        created_at=NOW,
        # ★ `source: "java"` 가 없으면 게이트 5가 막는다 — 없앤 파이썬 엔진의
        # 기록으로 자동매매가 돌면 안 된다 (D-019).
        backtest=({"source": "java", "fills": 10} if validated else None),
    )
    save_preset(preset, tmp_path / "presets")
    return preset


BODY = {
    "name": "my-group",
    "label": "내 그룹",
    "env": "paper",
    "presets": ["p1"],
    "symbols": ["AAPL", "MSFT"],
    "order_type": "LIMIT",
    "cash": "100000",
    "timeframe": "1d",
    "start": TODAY.isoformat(),
    "end": (TODAY + timedelta(days=7)).isoformat(),
}


def group(**over: object) -> Group:
    return build({**BODY, **over}, now=NOW)


# ----------------------------------------------------------------------
# 모델 / 검증
# ----------------------------------------------------------------------
def test_그룹을_만든다():
    g = group()
    assert g.symbols == ("AAPL", "MSFT")
    assert g.is_single_day() is False
    assert g.window_contains(TODAY) is True


def test_하루만_돌리는_그룹():
    g = group(start=TODAY.isoformat(), end=TODAY.isoformat())
    assert g.is_single_day() is True


def test_매매기간은_필수다():
    """★ 무기한 자동매매는 '켜 놓고 잊는' 상태가 된다."""
    with pytest.raises(ConfigError, match="start 는 필수"):
        group(start="")
    with pytest.raises(ConfigError, match="end 는 필수"):
        group(end="")


def test_종료일이_시작일보다_이르면_거부():
    with pytest.raises(ConfigError, match="end 가 start 보다"):
        group(start="2026-07-26", end="2026-07-20")


def test_시장가는_받지_않는다():
    """KIS 가 미국 주식 매수에 일반 시장가 코드를 주지 않는다 (KIS_NOTES §12)."""
    with pytest.raises(ConfigError, match="시장가는 KIS 가 제공하지 않는다"):
        group(order_type="MARKET")


def test_즉시체결형은_받는다():
    assert group(order_type="MARKETABLE_LIMIT").order_type == "MARKETABLE_LIMIT"


def test_중복_티커는_제거된다():
    """같은 종목을 두 번 넣어도 두 배로 사지 않게."""
    assert group(symbols=["AAPL", "aapl", "MSFT"]).symbols == ("AAPL", "MSFT")


@pytest.mark.parametrize(
    ("over", "msg"),
    [
        ({"presets": []}, "전략"),
        ({"symbols": []}, "티커"),
        ({"env": "prod"}, "env"),
        ({"cash": "0"}, "cash"),
        ({"name": "../evil"}, "그룹 이름"),
        ({"timeframe": ""}, "timeframe"),
    ],
)
def test_잘못된_그룹은_거부된다(over, msg):
    with pytest.raises(ConfigError, match=msg):
        group(**over)


def test_저장하고_읽는다(tmp_path: Path):
    save(group(), tmp_path)
    got = load("my-group", tmp_path)
    assert got.label == "내 그룹"
    assert got.cash == D("100000")
    assert got.symbols == ("AAPL", "MSFT")


def test_삭제(tmp_path: Path):
    save(group(), tmp_path)
    assert delete("my-group", tmp_path) is True
    assert delete("my-group", tmp_path) is False


def test_깨진_파일은_건너뛴다(tmp_path: Path):
    save(group(), tmp_path)
    (tmp_path / "broken.yaml").write_text("a: b: c:", encoding="utf-8")
    assert [g.name for g in list_groups(tmp_path)] == ["my-group"]


# ----------------------------------------------------------------------
# ★ check_runnable — 세션을 띄우기 전의 마지막 관문 ★
# ----------------------------------------------------------------------
def run_check(tmp_path: Path, *, g: Group | None = None, **kw: object) -> dict:
    return check_runnable(
        g or group(),
        secrets=kw.pop("secrets", None) or secrets(tmp_path),  # type: ignore[arg-type]
        preset_dir=tmp_path / "presets",
        resolve_exchange=kw.pop("resolve_exchange", None) or resolver(),
        today=kw.pop("today", TODAY),  # type: ignore[arg-type]
    )


def test_모든_게이트를_통과하면_요약을_준다(tmp_path: Path):
    make_preset(tmp_path)
    summary = run_check(tmp_path)
    assert summary["symbols"] == ["AAPL", "MSFT"]
    assert summary["is_live"] is False
    assert summary["presets"][0]["name"] == "p1"


def test_검증되지_않은_프리셋은_거부한다(tmp_path: Path):
    """★ 백테스트 안 된 전략이 자동으로 주문을 내는 것이 가장 피하고 싶은 상태다."""
    make_preset(tmp_path, validated=False)
    with pytest.raises(ConfigError, match="검증되지 않은 전략"):
        run_check(tmp_path)


# ----------------------------------------------------------------------
# ★ 검증 없이 돌리기 — 모의계좌 전용 우회로
# ----------------------------------------------------------------------
def test_우회로를_켜면_검증_없이도_통과한다(tmp_path: Path):
    make_preset(tmp_path, validated=False)
    summary = run_check(tmp_path, g=group(allow_unvalidated=True))
    assert summary["allow_unvalidated"] is True
    assert summary["unvalidated_presets"] == ["p1"]


def test_우회로는_기본으로_꺼져_있다(tmp_path: Path):
    """★ 켠 적 없는 그룹이 검증을 건너뛰면 안 된다."""
    make_preset(tmp_path, validated=False)
    assert group().allow_unvalidated is False
    with pytest.raises(ConfigError, match="검증되지 않은 전략"):
        run_check(tmp_path)


def test_우회로를_켜도_실계좌에서는_거부한다(tmp_path: Path):
    """★ 여기서 막지 않으면 모의계좌용 우회로가 실전으로 샌다 (CLAUDE.md 규칙 6).

    `.env` 를 실계좌로 바꾸는 것만으로 검증 안 된 전략이 진짜 돈을 쓰게 된다.
    """
    make_preset(tmp_path, validated=False)
    with pytest.raises(ConfigError, match="실계좌에서는 쓸 수 없다"):
        run_check(
            tmp_path,
            g=group(env="live", allow_unvalidated=True),
            secrets=secrets(tmp_path, env="live", live=True),
        )


def test_우회로를_켜도_출처가_없는_기록을_통과시킨다(tmp_path: Path):
    """없앤 파이썬 엔진의 기록도 "검증 없음"과 같은 취급이다 — 켠 사람의 판단이다."""
    with_source(tmp_path, {"fills": 3})
    summary = run_check(tmp_path, g=group(allow_unvalidated=True))
    assert summary["unvalidated_presets"] == ["p1"]


def test_우회로를_켜도_TF_불일치는_막는다(tmp_path: Path):
    """★ TF 는 검증과 무관하다 — 안 맞으면 세션이 장중에 죽는다."""
    make_preset(tmp_path, validated=False, tf="5m")
    with pytest.raises(ConfigError, match="타임프레임"):
        run_check(tmp_path, g=group(allow_unvalidated=True))


def test_우회로는_저장되고_다시_읽힌다(tmp_path: Path):
    g = group(allow_unvalidated=True)
    assert g.to_dict()["allow_unvalidated"] is True
    assert build(g.to_dict(), now=NOW).allow_unvalidated is True


def test_우회로가_불리언이_아니면_거부한다(tmp_path: Path):
    with pytest.raises(ConfigError, match="allow_unvalidated"):
        group(allow_unvalidated="yes")


def test_검증된_프리셋은_우회로를_켜도_목록에_없다(tmp_path: Path):
    make_preset(tmp_path)
    summary = run_check(tmp_path, g=group(allow_unvalidated=True))
    assert summary["unvalidated_presets"] == []
    assert summary["presets"][0]["validated"] is True


def test_없는_프리셋은_거부한다(tmp_path: Path):
    with pytest.raises(ConfigError, match="프리셋이 없다"):
        run_check(tmp_path)


def test_프리셋_TF_가_그룹과_다르면_거부한다(tmp_path: Path):
    make_preset(tmp_path, tf="5m")
    with pytest.raises(ConfigError, match="타임프레임"):
        run_check(tmp_path)


def test_환경이_다르면_거부한다(tmp_path: Path):
    make_preset(tmp_path)
    with pytest.raises(ConfigError, match="환경이 다르다"):
        run_check(tmp_path, g=group(env="live"))


def test_실계좌_게이트가_꺼져_있으면_거부한다(tmp_path: Path):
    """★ CLAUDE.md 규칙 6."""
    make_preset(tmp_path)
    with pytest.raises(ConfigError, match="LIVE_TRADING_ENABLED"):
        run_check(
            tmp_path,
            g=group(env="live"),
            secrets=secrets(tmp_path, env="live", live=False),
        )


def test_킬스위치가_켜져_있으면_거부한다(tmp_path: Path):
    make_preset(tmp_path)
    (tmp_path / "KILL").write_text("")
    with pytest.raises(KillSwitchActive):
        run_check(tmp_path)


def test_매매기간_밖이면_거부한다(tmp_path: Path):
    """★ 지난 그룹이 다시 돌면 안 된다."""
    make_preset(tmp_path)
    with pytest.raises(ConfigError, match="매매 기간 밖"):
        run_check(tmp_path, today=TODAY + timedelta(days=30))


def test_거래소_미등록_티커가_있으면_거부한다(tmp_path: Path):
    make_preset(tmp_path)
    with pytest.raises(ConfigError, match="거래소를 모르는"):
        run_check(tmp_path, resolve_exchange=resolver({"AAPL"}))  # MSFT 없음


def test_구독_상한을_넘으면_거부한다(tmp_path: Path):
    make_preset(tmp_path)
    with pytest.raises(ConfigError, match="구독 상한"):
        run_check(tmp_path, secrets=secrets(tmp_path, cap=1))


def test_꺼진_그룹은_거부한다(tmp_path: Path):
    make_preset(tmp_path)
    with pytest.raises(ConfigError, match="꺼져 있다"):
        run_check(tmp_path, g=group(enabled=False))


# ----------------------------------------------------------------------
# CompositeStrategy
# ----------------------------------------------------------------------
class Scripted(Strategy):
    """정해진 신호를 내는 가짜 전략."""

    name = "scripted"

    def __init__(self, signals: list[Signal], timeframe: Timeframe = Timeframe.D1) -> None:
        self._signals = signals
        super().__init__({}, timeframe)

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        return list(self._signals)


def sig(symbol: str, side: Side) -> Signal:
    return Signal(symbol=symbol, side=side, strength=1.0, reason="x", stop_price=D("1"))


def a_bar(symbol: str = "AAPL") -> Bar:
    p = D("100")
    return Bar(
        symbol=symbol, ts=NOW, tf=Timeframe.D1, open=p, high=p, low=p, close=p, volume=D("1")
    )


def a_ctx(n: int = 5) -> StrategyContext:
    history = [a_bar() for _ in range(n)]
    return StrategyContext(
        now=NOW,
        history=history,
        positions={},
        equity_usd=D("10000"),
        cash_usd=D("10000"),
        indicators=None,  # type: ignore[arg-type]
        params={},
    )


def test_종목당_하나의_신호만_내보낸다():
    """★ 둘 다 BUY 를 내면 플래너가 주문을 두 개 만들어 비중이 두 배가 된다."""
    composite = CompositeStrategy(
        [
            Scripted([sig("AAPL", Side.BUY)]),
            Scripted([sig("AAPL", Side.BUY)]),
        ]
    )
    out = composite.on_bar(a_bar(), a_ctx())
    assert len(out) == 1


def test_청산이_진입을_이긴다():
    composite = CompositeStrategy(
        [
            Scripted([sig("AAPL", Side.BUY)]),
            Scripted([sig("AAPL", Side.SELL)]),
        ]
    )
    assert composite.on_bar(a_bar(), a_ctx())[0].side is Side.SELL


def test_순서를_바꿔도_청산이_이긴다():
    composite = CompositeStrategy(
        [
            Scripted([sig("AAPL", Side.SELL)]),
            Scripted([sig("AAPL", Side.BUY)]),
        ]
    )
    assert composite.on_bar(a_bar(), a_ctx())[0].side is Side.SELL


def test_다른_종목은_각각_나간다():
    composite = CompositeStrategy(
        [
            Scripted([sig("AAPL", Side.BUY)]),
            Scripted([sig("MSFT", Side.BUY)]),
        ]
    )
    assert [s.symbol for s in composite.on_bar(a_bar(), a_ctx())] == ["AAPL", "MSFT"]


def test_워밍업은_가장_긴_전략에_맞춘다():
    class Slow(Scripted):
        def compute_warmup(self) -> int:
            return 200

    composite = CompositeStrategy([Scripted([]), Slow([])])
    assert composite.warmup_bars == 200


def test_전략이_없으면_거부():
    with pytest.raises(StrategyError, match="전략이 하나도 없다"):
        CompositeStrategy([])


def test_타임프레임이_섞이면_거부():
    with pytest.raises(StrategyError, match="타임프레임"):
        CompositeStrategy([Scripted([], Timeframe.M5)], timeframe=Timeframe.D1)


# ----------------------------------------------------------------------
# 세션 감독
# ----------------------------------------------------------------------
class FakeProcess:
    def __init__(self, pid: int = 4242) -> None:
        self.pid = pid


def test_세션이_없으면_running_False(tmp_path: Path):
    st = sessions.status(tmp_path, tmp_path / "KILL")
    assert st["running"] is False
    assert st["session"] is None


def test_시작하면_기록이_남는다(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(sessions, "pid_alive", lambda pid: True)
    r = sessions.start(
        "my-group",
        data_dir=tmp_path,
        kill_switch=tmp_path / "KILL",
        env="paper",
        popen=lambda cmd: FakeProcess(),
    )
    assert r["started"] is True
    assert sessions.status(tmp_path, tmp_path / "KILL")["running"] is True


def test_이미_돌고_있으면_거부한다(tmp_path: Path, monkeypatch):
    """★ 한 계좌 = 한 세션 (SPEC §2). 두 개가 뜨면 주문이 겹친다."""
    monkeypatch.setattr(sessions, "pid_alive", lambda pid: True)
    sessions.start(
        "g1",
        data_dir=tmp_path,
        kill_switch=tmp_path / "KILL",
        env="paper",
        popen=lambda cmd: FakeProcess(),
    )
    with pytest.raises(ConfigError, match="이미 세션이 돌고 있다"):
        sessions.start(
            "g2",
            data_dir=tmp_path,
            kill_switch=tmp_path / "KILL",
            env="paper",
            popen=lambda cmd: FakeProcess(),
        )


def test_킬스위치가_켜져_있으면_시작하지_않는다(tmp_path: Path):
    (tmp_path / "KILL").write_text("")
    with pytest.raises(ConfigError, match="킬스위치"):
        sessions.start(
            "g1",
            data_dir=tmp_path,
            kill_switch=tmp_path / "KILL",
            env="paper",
            popen=lambda cmd: FakeProcess(),
        )


def test_죽은_세션_기록은_정리된다(tmp_path: Path, monkeypatch):
    """크래시로 남은 기록이 다음 시작을 막으면 안 된다."""
    monkeypatch.setattr(sessions, "pid_alive", lambda pid: True)
    sessions.start(
        "g1",
        data_dir=tmp_path,
        kill_switch=tmp_path / "KILL",
        env="paper",
        popen=lambda cmd: FakeProcess(),
    )
    monkeypatch.setattr(sessions, "pid_alive", lambda pid: False)  # 프로세스가 죽었다
    assert sessions.status(tmp_path, tmp_path / "KILL")["running"] is False


def test_중지는_킬스위치로_하고_끝나면_지운다(tmp_path: Path, monkeypatch):
    """★ 강제 종료하지 않는다 — 세션이 스냅샷을 저장하고 나가야 한다.

    그리고 정리가 끝나면 킬스위치를 내린다. 남으면 다음 시작이 막힌다.
    """
    alive = {"v": True}
    monkeypatch.setattr(sessions, "pid_alive", lambda pid: alive["v"])
    sessions.start(
        "g1",
        data_dir=tmp_path,
        kill_switch=tmp_path / "KILL",
        env="paper",
        popen=lambda cmd: FakeProcess(),
    )

    def fake_sleep(_s: float) -> None:
        alive["v"] = False  # 세션이 킬스위치를 보고 종료했다

    r = sessions.stop(data_dir=tmp_path, kill_switch=tmp_path / "KILL", sleep=fake_sleep)
    assert r["stopped"] is True
    assert not (tmp_path / "KILL").exists(), "킬스위치가 남으면 다음 시작이 막힌다"


def test_안_멈추면_킬스위치를_남긴다(tmp_path: Path, monkeypatch):
    """세션이 아직 못 봤을 수 있다. 내려버리면 영영 안 멈춘다."""
    monkeypatch.setattr(sessions, "pid_alive", lambda pid: True)
    sessions.start(
        "g1",
        data_dir=tmp_path,
        kill_switch=tmp_path / "KILL",
        env="paper",
        popen=lambda cmd: FakeProcess(),
    )
    r = sessions.stop(
        data_dir=tmp_path,
        kill_switch=tmp_path / "KILL",
        timeout_sec=2,
        sleep=lambda s: None,
    )
    assert r["stopped"] is False
    assert (tmp_path / "KILL").exists()


def test_돌고_있지_않으면_중지는_무해하다(tmp_path: Path):
    r = sessions.stop(data_dir=tmp_path, kill_switch=tmp_path / "KILL")
    assert r["stopped"] is False


# ----------------------------------------------------------------------
# 게이트 8 — TA-Lib 을 요구하는 프리셋 (옵션 B ④)
# ----------------------------------------------------------------------
_TALIB_RULES = {
    "entry": [
        {
            "left": {"kind": "talib", "name": "CCI", "args": {"timeperiod": 14}},
            "op": "<",
            "right": {"kind": "const", "value": -100},
        }
    ],
    "exit": [],
}


def make_talib_preset(tmp_path: Path, name: str = "p1") -> Preset:
    preset = Preset(
        name=name,
        label=f"전략 {name}",
        rules=_TALIB_RULES,
        timeframe="1d",
        symbols=("AAPL",),
        cash=D("100000"),
        stop_pct=D("0.05"),
        created_at=NOW,
        backtest={"source": "java", "fills": 10},
    )
    save_preset(preset, tmp_path / "presets")
    return preset


def test_TA_Lib_요구_프리셋은_요약에_표시된다(tmp_path: Path):
    """사람이 시작 버튼을 누르기 전에 '이 그룹은 TA-Lib 이 필요하다'를 볼 수 있어야 한다."""
    pytest.importorskip("talib", reason="TA-Lib is an optional extra")

    make_talib_preset(tmp_path)
    summary = run_check(tmp_path)
    assert summary["requires_talib"] == ["p1"]


def test_TA_Lib_이_없으면_그_그룹은_시작되지_않는다(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """★ 게이트 8. 없으면 세션 프로세스가 장중에 죽는다 — 시작 전에 막는다.

    프리셋을 만들 때는 TA-Lib 이 있었어도, 나중에 다른 기계에서 그룹을 시작할 때
    없을 수 있다. 그때 조용히 시작해서 첫 봉에 죽는 것이 가장 나쁜 결과다.
    """
    import qus.groups as groups_mod

    make_talib_preset(tmp_path)
    monkeypatch.setattr(groups_mod, "talib_installed", lambda: False)
    with pytest.raises(ConfigError, match="TA-Lib"):
        run_check(tmp_path)


def test_TA_Lib_을_안_쓰는_그룹은_미설치여도_돈다(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """기존 13개 지표로 만든 전략은 TA-Lib 없이 그대로 돈다 (D-010 의 약속)."""
    import qus.groups as groups_mod

    make_preset(tmp_path)
    monkeypatch.setattr(groups_mod, "talib_installed", lambda: False)
    summary = run_check(tmp_path)
    assert summary["requires_talib"] == []


def test_talib_installed_는_실제_import_를_시도한다():
    """`find_spec` 이 아니라 import 다 — TA-Lib 은 C 라이브러리 로드까지 성공해야 한다."""
    from qus.groups import talib_installed

    expected = True
    try:
        import talib  # noqa: F401
    except ImportError:
        expected = False
    assert talib_installed() is expected


# ----------------------------------------------------------------------
# 오늘 새로 매수할 수 있는 티커 — "시작은 되는데 아무 일도 없는" 상태 방지
# ----------------------------------------------------------------------
def test_요약이_오늘_진입_가능한_티커를_알려준다(tmp_path: Path):
    """★ 실측 2026-07-30 ★ 종료일이 오늘인 그룹을 시작했더니 세션은 떴는데
    매수 신호가 전부 사라졌다 — `apply_window` 는 **종료일부터** 새 진입을
    막기 때문이다(설계이자 테스트로 못 박힌 동작).

    그런데 게이트 4는 `start <= today <= end` 로 **종료일을 포함**해 통과시킨다.
    그래서 "시작은 됐는데 하루 종일 아무 일도 없는" 상태가 만들어진다.
    막지는 않는다(보유가 있으면 청산해야 하므로). 대신 **말해 준다.**
    """
    make_preset(tmp_path)
    # 종료일이 오늘 = 오늘은 새로 살 수 없다
    g = group(start=(TODAY - timedelta(days=3)).isoformat(), end=TODAY.isoformat())
    summary = run_check(tmp_path, g=g)

    assert summary["entry_open"] == []
    assert sorted(summary["entry_closed"]) == ["AAPL", "MSFT"]


def test_기간이_남아_있으면_진입_가능으로_나온다(tmp_path: Path):
    make_preset(tmp_path)
    g = group(start=TODAY.isoformat(), end=(TODAY + timedelta(days=2)).isoformat())
    summary = run_check(tmp_path, g=g)

    assert sorted(summary["entry_open"]) == ["AAPL", "MSFT"]
    assert summary["entry_closed"] == []


def test_하루짜리_그룹은_하루도_매수하지_못한다(tmp_path: Path):
    """★ 화면이 "하루만 돌리려면 시작·종료를 같은 날로" 라고 안내했지만,
    그렇게 만들면 **단 하루도 새로 살 수 없다.** 종료일이 곧 정리하는 날이라서다.

    이 테스트는 그 사실을 못 박는다 — 동작을 바꾸려면 여기가 먼저 깨져야 한다.
    """
    make_preset(tmp_path)
    g = group(start=TODAY.isoformat(), end=TODAY.isoformat())
    summary = run_check(tmp_path, g=g)

    assert summary["entry_open"] == [], "종료일에는 새 진입이 막힌다"


# ======================================================================
# ★ 게이트 5 — 검증 기록의 **출처**를 본다 (D-019)
# ======================================================================
# 파이썬 백테스트는 없앴다. 그런데 그 엔진이 남긴 기록은 프리셋 파일에 그대로
# 남아 있었고, `backtest is None` 만 보던 게이트는 **그 성적으로 통과시켰다.**
# 믿지 않기로 한 근거로 자동매매를 돌리는 셈이다.
#
# 실측(2026-08-04): 기존 프리셋 5개가 전부 출처 없이 "검증됨"이었고, 그중 둘은
# **체결 0건**이었다. 그룹 `jj` 가 그 프리셋으로 게이트를 통과하고 있었다.


def with_source(tmp_path: Path, backtest: dict | None) -> None:
    """검증 기록만 바꾼 프리셋을 저장한다. 나머지는 `make_preset` 과 같다."""
    preset = Preset(
        name="p1",
        label="전략 p1",
        rules={"entry": [], "exit": []},
        timeframe="1d",
        symbols=("AAPL",),
        cash=D("100000"),
        stop_pct=D("0.05"),
        created_at=NOW,
        backtest=backtest,
    )
    save_preset(preset, tmp_path / "presets")


def test_출처가_java_면_통과한다(tmp_path: Path):
    with_source(tmp_path, {"source": "java", "fills": 10})

    assert run_check(tmp_path)["presets"][0]["name"] == "p1"


def test_출처가_없으면_거부한다(tmp_path: Path):
    """★ 없앤 파이썬 엔진이 남긴 기록이다. 그 성적으로 자동매매를 돌릴 수 없다."""
    with_source(tmp_path, {"fills": 10, "digest": "abc"})

    with pytest.raises(ConfigError, match=r"출처가 '\(없음\)'"):
        run_check(tmp_path)


def test_출처가_다르면_거부한다(tmp_path: Path):
    with_source(tmp_path, {"source": "python", "fills": 10})

    with pytest.raises(ConfigError, match="출처가 'python'"):
        run_check(tmp_path)


def test_거부_메시지가_할_일을_알려준다(tmp_path: Path):
    """막기만 하고 방법을 안 알려주면 사용자가 막힌다."""
    with_source(tmp_path, {"fills": 10})

    with pytest.raises(ConfigError, match="자바에서 다시 검증"):
        run_check(tmp_path)
