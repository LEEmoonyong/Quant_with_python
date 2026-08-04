"""티커별 그룹 설정 — 주문유형·TF·기간·비율·분할 매수/매도.

**이 파일이 지키는 것도 "돌면 안 될 때 안 도는가"다.** 티커별 설정은 자동매매의
주문 크기와 체결 모델을 직접 정하므로, 잘못된 값이 조용히 통과하면 그대로
주문이 된다.

기존 형식(그룹 수준 `symbols` + `presets` + 단일 `timeframe`)도 계속 읽어야 한다 —
이미 저장된 그룹 파일이 있고, 형식이 바뀌었다고 못 읽게 되면 사용자는 자기 그룹이
왜 사라졌는지 알 수 없다.
"""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from qus.core.errors import ConfigError
from qus.groups import Group, build, load, save

D = Decimal
NOW = datetime(2026, 7, 26, 12, 0, tzinfo=UTC)


def body(**over: object) -> dict:
    base: dict = {
        "name": "g1",
        "label": "그룹",
        "env": "paper",
        "cash": "100000",
        "defaults": {
            "order_type": "LIMIT",
            "timeframe": "1d",
            "start": "2026-07-01",
            "end": "2026-12-31",
            "weight_pct": "20",
        },
        "tickers": [{"symbol": "AAPL", "presets": ["p1"]}],
    }
    base.update(over)
    return base


def make(**over: object) -> Group:
    return build(body(**over), now=NOW)


# ----------------------------------------------------------------------
# 기본 형태
# ----------------------------------------------------------------------
def test_티커_설정을_읽는다():
    g = make()
    assert len(g.tickers) == 1
    t = g.tickers[0]
    assert t.symbol == "AAPL"
    assert t.presets == ("p1",)
    assert t.timeframe == "1d"
    assert t.order_type == "LIMIT"
    assert t.weight_pct == D("20")


def test_티커가_defaults_를_덮어쓴다():
    g = make(
        tickers=[
            {"symbol": "AAPL", "presets": ["p1"], "timeframe": "5m", "weight_pct": "35"},
            {"symbol": "MSFT", "presets": ["p2"]},
        ]
    )
    aapl, msft = g.tickers
    assert (aapl.timeframe, aapl.weight_pct) == ("5m", D("35"))
    assert (msft.timeframe, msft.weight_pct) == ("1d", D("20"))  # defaults


def test_티커당_전략_여러_개():
    """한 종목에 전략을 여럿 물리는 기존 동작을 잃지 않는다."""
    g = make(tickers=[{"symbol": "AAPL", "presets": ["p1", "p2"]}])
    assert g.tickers[0].presets == ("p1", "p2")


def test_심볼은_대문자로_정규화되고_중복은_거부된다():
    assert make(tickers=[{"symbol": " aapl ", "presets": ["p1"]}]).tickers[0].symbol == "AAPL"
    with pytest.raises(ConfigError, match="중복"):
        make(tickers=[{"symbol": "AAPL", "presets": ["p1"]}, {"symbol": "aapl", "presets": ["p2"]}])


# ----------------------------------------------------------------------
# 분할 매수/매도
# ----------------------------------------------------------------------
def test_분할_기본은_1회_신호_트리거():
    t = make().tickers[0]
    assert (t.entry.count, t.entry.trigger) == (1, "signal")
    assert (t.exit.scale.count, t.exit.scale.trigger) == (1, "signal")


def test_신호_트리거_분할():
    g = make(tickers=[{"symbol": "AAPL", "presets": ["p1"], "entry": {"count": 3}}])
    assert g.tickers[0].entry.count == 3


def test_하락_트리거는_간격이_필요하다():
    """★ `step_pct` 없이 `drawdown` 을 쓰면 2회차가 **영원히 오지 않는다.**

    0% 하락은 진입 즉시 만족하거나 아예 만족하지 않는다. 어느 쪽이든 사용자가
    의도한 "더 떨어지면 더 산다"가 아니다. 조용히 1회짜리로 만들지 않는다.
    """
    with pytest.raises(ConfigError, match="step_pct"):
        make(
            tickers=[
                {"symbol": "AAPL", "presets": ["p1"], "entry": {"count": 3, "trigger": "drawdown"}}
            ]
        )


def test_하락_트리거_정상():
    g = make(
        tickers=[
            {
                "symbol": "AAPL",
                "presets": ["p1"],
                "entry": {"count": 3, "trigger": "drawdown", "step_pct": "3"},
            }
        ]
    )
    entry = g.tickers[0].entry
    assert (entry.count, entry.trigger, entry.step_pct) == (3, "drawdown", D("3"))


def test_신호_트리거에_간격을_주면_거부된다():
    """조용히 무시하면 '설정했는데 안 먹는' 상태가 된다."""
    with pytest.raises(ConfigError, match="step_pct"):
        make(
            tickers=[
                {
                    "symbol": "AAPL",
                    "presets": ["p1"],
                    "entry": {"count": 2, "trigger": "signal", "step_pct": "3"},
                }
            ]
        )


def test_모르는_트리거는_거부된다():
    with pytest.raises(ConfigError, match="trigger"):
        make(tickers=[{"symbol": "AAPL", "presets": ["p1"], "entry": {"trigger": "매일"}}])


@pytest.mark.parametrize("count", [0, -1])
def test_분할_횟수는_1_이상이다(count):
    with pytest.raises(ConfigError, match="count"):
        make(tickers=[{"symbol": "AAPL", "presets": ["p1"], "entry": {"count": count}}])


def test_분할_매도도_설정된다():
    g = make(
        tickers=[
            {
                "symbol": "AAPL",
                "presets": ["p1"],
                "exit": {"count": 2, "trigger": "drawdown", "step_pct": "5"},
            }
        ]
    )
    assert g.tickers[0].exit.scale.count == 2


# ----------------------------------------------------------------------
# 매도 조건
# ----------------------------------------------------------------------
def test_매도_조건_기본은_전부_켜짐():
    e = make().tickers[0].exit
    assert (e.stop, e.strategy, e.end_of_window) == (True, True, True)


def test_매도_조건을_끌_수_있다():
    g = make(
        tickers=[{"symbol": "AAPL", "presets": ["p1"], "exit": {"stop": True, "strategy": False}}]
    )
    e = g.tickers[0].exit
    assert e.stop is True
    assert e.strategy is False


def test_매도_조건이_전부_꺼지면_거부된다():
    """★ 팔 방법이 하나도 없는 자동매매를 만들지 않는다. 들어가면 못 나온다."""
    with pytest.raises(ConfigError, match="매도"):
        make(
            tickers=[
                {
                    "symbol": "AAPL",
                    "presets": ["p1"],
                    "exit": {"stop": False, "strategy": False, "end_of_window": False},
                }
            ]
        )


# ----------------------------------------------------------------------
# 비율
# ----------------------------------------------------------------------
@pytest.mark.parametrize("weight", ["0", "-5", "101"])
def test_비율_범위(weight):
    with pytest.raises(ConfigError, match="weight_pct"):
        make(tickers=[{"symbol": "AAPL", "presets": ["p1"], "weight_pct": weight}])


def test_비율은_Decimal_이다():
    """돈이 되는 숫자다. float 로 두면 사이징에서 섞인다 (D-007)."""
    assert isinstance(make().tickers[0].weight_pct, Decimal)


# ----------------------------------------------------------------------
# 기간 · 주문유형 · TF
# ----------------------------------------------------------------------
def test_티커별_기간():
    g = make(
        tickers=[
            {"symbol": "AAPL", "presets": ["p1"], "start": "2026-08-01", "end": "2026-08-31"},
            {"symbol": "MSFT", "presets": ["p2"]},
        ]
    )
    assert g.tickers[0].start.isoformat() == "2026-08-01"
    assert g.tickers[1].end.isoformat() == "2026-12-31"


def test_기간이_뒤집히면_거부된다():
    with pytest.raises(ConfigError, match="end"):
        make(
            tickers=[
                {"symbol": "AAPL", "presets": ["p1"], "start": "2026-09-01", "end": "2026-08-01"}
            ]
        )


def test_모르는_주문유형은_거부된다():
    with pytest.raises(ConfigError, match="주문 유형"):
        make(tickers=[{"symbol": "AAPL", "presets": ["p1"], "order_type": "시장가"}])


def test_모르는_TF_는_거부된다():
    with pytest.raises(ConfigError, match="timeframe|TF"):
        make(tickers=[{"symbol": "AAPL", "presets": ["p1"], "timeframe": "3일"}])


def test_전략이_없는_티커는_거부된다():
    with pytest.raises(ConfigError, match="전략|presets"):
        make(tickers=[{"symbol": "AAPL", "presets": []}])


def test_티커가_없으면_거부된다():
    with pytest.raises(ConfigError, match="티커"):
        make(tickers=[])


# ----------------------------------------------------------------------
# 파생 속성 — 기존 호출부를 위한 것
# ----------------------------------------------------------------------
def test_파생_속성():
    g = make(
        tickers=[
            {"symbol": "AAPL", "presets": ["p1"], "start": "2026-08-01", "end": "2026-08-31"},
            {"symbol": "MSFT", "presets": ["p2", "p1"], "start": "2026-07-01", "end": "2026-09-30"},
        ]
    )
    assert g.symbols == ("AAPL", "MSFT")
    assert set(g.presets) == {"p1", "p2"}
    assert g.start.isoformat() == "2026-07-01"  # 가장 이른 시작
    assert g.end.isoformat() == "2026-09-30"  # 가장 늦은 종료


def test_TF_가_섞이면_단일_TF_속성은_시끄럽게_실패한다():
    """★ 대표값을 지어내지 않는다. 세션이 TF 하나로 도는 동안 이 값이 거짓이면
    엉뚱한 봉으로 전략이 돈다."""
    g = make(
        tickers=[
            {"symbol": "AAPL", "presets": ["p1"], "timeframe": "5m"},
            {"symbol": "MSFT", "presets": ["p2"], "timeframe": "1d"},
        ]
    )
    with pytest.raises(ConfigError, match="TF"):
        _ = g.timeframe


# ----------------------------------------------------------------------
# 하위호환 — 기존 형식
# ----------------------------------------------------------------------
OLD = {
    "name": "daily-dip",
    "label": "하루짜리 눌림목",
    "env": "paper",
    "presets": ["rsi-dip"],
    "symbols": ["AAPL", "MSFT"],
    "order_type": "MARKETABLE_LIMIT",
    "cash": "100000",
    "timeframe": "1d",
    "start": "2026-07-26",
    "end": "2026-07-26",
    "enabled": True,
}


def test_기존_형식이_티커로_펼쳐진다():
    """이미 저장된 그룹 파일이 있다. 형식이 바뀌었다고 못 읽으면 안 된다."""
    g = build(OLD, now=NOW)
    assert [t.symbol for t in g.tickers] == ["AAPL", "MSFT"]
    for t in g.tickers:
        assert t.presets == ("rsi-dip",)
        assert t.timeframe == "1d"
        assert t.order_type == "MARKETABLE_LIMIT"
        assert t.start.isoformat() == "2026-07-26"


def test_기존_형식의_비율은_기본값을_받는다():
    """옛 그룹에는 비율이 없다. 그렇다고 0 이나 100 으로 두면 사이징이 튄다."""
    g = build(OLD, now=NOW)
    assert all(t.weight_pct > 0 for t in g.tickers)


def test_저장했다_읽으면_같다(tmp_path: Path):
    g = make(
        tickers=[
            {
                "symbol": "AAPL",
                "presets": ["p1", "p2"],
                "timeframe": "5m",
                "order_type": "MARKETABLE_LIMIT",
                "weight_pct": "12.5",
                "start": "2026-08-01",
                "end": "2026-08-31",
                "entry": {"count": 3, "trigger": "drawdown", "step_pct": "2.5"},
                "exit": {"count": 2, "stop": True, "strategy": False, "end_of_window": True},
            }
        ]
    )
    save(g, tmp_path)
    back = load("g1", tmp_path)
    assert back.tickers == g.tickers
    assert back.cash == g.cash


def test_기존_형식_파일을_읽고_새_형식으로_저장한다(tmp_path: Path):
    """읽기만 되는 것으로는 부족하다 — 화면에서 수정하면 새 형식으로 저장돼야 한다."""
    import yaml

    (tmp_path / "daily-dip.yaml").write_text(
        yaml.safe_dump({**OLD, "created_at": NOW.isoformat()}, allow_unicode=True),
        encoding="utf-8",
    )
    g = load("daily-dip", tmp_path)
    save(g, tmp_path)
    raw = yaml.safe_load((tmp_path / "daily-dip.yaml").read_text(encoding="utf-8"))
    assert "tickers" in raw
    assert len(raw["tickers"]) == 2


# ----------------------------------------------------------------------
# 게이트
# ----------------------------------------------------------------------
def gate(tmp_path: Path, g: Group, *, max_position_pct=None):  # noqa: ANN201
    """`check_runnable` 을 최소 구성으로 부른다."""
    from datetime import date

    from qus.adapters.kis.codec import UsExchange
    from qus.config import Secrets
    from qus.groups import check_runnable

    secrets = Secrets(
        kis_env="paper",
        live_trading_enabled=False,
        kill_switch_file=str(tmp_path / "KILL"),
        data_dir=str(tmp_path / "data"),
        state_db_path=str(tmp_path / "state.sqlite"),
    )
    if max_position_pct is not None:
        object.__setattr__(secrets, "max_position_pct", max_position_pct)
    return check_runnable(
        g,
        secrets=secrets,
        preset_dir=tmp_path / "presets",
        resolve_exchange=lambda s: UsExchange.NASDAQ,
        today=date(2026, 7, 26),
    )


def put_preset(tmp_path: Path, name: str = "p1", tf: str = "1d") -> None:
    from qus.presets import Preset
    from qus.presets import save as save_preset

    save_preset(
        Preset(
            name=name,
            label=f"전략 {name}",
            rules={"entry": [], "exit": []},
            timeframe=tf,
            symbols=("AAPL",),
            cash=D("100000"),
            stop_pct=D("0.05"),
            created_at=NOW,
            # 게이트 5 는 출처가 java 인 기록만 인정한다 (D-019).
            backtest={"source": "java", "digest": "abc"},
        ),
        tmp_path / "presets",
    )


def window() -> dict:
    return {"start": "2026-07-01", "end": "2026-12-31"}


def test_티커_TF_와_프리셋_TF_가_다르면_거부된다(tmp_path: Path):
    """★ 전략은 자기 TF 가 아닌 봉이 오면 예외다. 시작 전에 막지 않으면 장중에 죽는다."""
    put_preset(tmp_path, "p1", tf="1d")
    g = make(
        defaults={**window(), "timeframe": "5m", "weight_pct": "20"},
        tickers=[{"symbol": "AAPL", "presets": ["p1"]}],
    )
    with pytest.raises(ConfigError, match="타임프레임"):
        gate(tmp_path, g)


def test_비율이_종목당_한도를_넘으면_거부된다(tmp_path: Path):
    """★ 설정이 안전장치를 덮지 않는다. 축소가 아니라 거부다 (D-006)."""
    put_preset(tmp_path)
    g = make(
        defaults={**window(), "timeframe": "1d"},
        tickers=[{"symbol": "AAPL", "presets": ["p1"], "weight_pct": "40"}],
    )
    with pytest.raises(ConfigError, match="한도"):
        gate(tmp_path, g, max_position_pct=D("20"))


def test_한도_이내면_통과한다(tmp_path: Path):
    put_preset(tmp_path)
    g = make(
        defaults={**window(), "timeframe": "1d"},
        tickers=[{"symbol": "AAPL", "presets": ["p1"], "weight_pct": "15"}],
    )
    summary = gate(tmp_path, g, max_position_pct=D("20"))
    assert summary["tickers"][0]["weight_pct"] == "15"


def test_요약에_티커_설정이_실린다(tmp_path: Path):
    """화면이 '이 그룹이 무엇을 어떻게 사는지'를 보여줄 근거다."""
    put_preset(tmp_path)
    g = make(
        defaults={**window(), "timeframe": "1d"},
        tickers=[
            {
                "symbol": "AAPL",
                "presets": ["p1"],
                "entry": {"count": 3, "trigger": "drawdown", "step_pct": "3"},
            }
        ],
    )
    t = gate(tmp_path, g)["tickers"][0]
    assert t["symbol"] == "AAPL"
    assert t["entry"] == {"count": 3, "trigger": "drawdown", "step_pct": "3"}
    assert t["exit"]["end_of_window"] is True


# ----------------------------------------------------------------------
# 화면 (옵션: 그룹 만들기/수정)
# ----------------------------------------------------------------------
def test_폼이_한_벌만_있다():
    """★ 실전·모의 탭이 같은 폼을 쓴다. 두 벌이면 한쪽만 고쳐져 탭마다 다르게 저장된다."""
    from qus.web.page import GROUP_FORM, PAGE_HTML

    # 탭 두 개에 삽입된다(JS 셀렉터에도 나오므로 개수 자체는 더 많다).
    assert PAGE_HTML.count("<form data-group-form>") == 2
    assert "{GROUP_FORM}" not in PAGE_HTML  # 치환이 실제로 됐다
    assert "data-tickers" in GROUP_FORM


def test_화면에_티커별_칸이_있다():
    from qus.web.page import PAGE_HTML

    # 분할 칸은 매수/매도를 한 틀로 만들므로 `${kind}_count` 로 조립된다.
    assert 'data-t="${kind}_count"' in PAGE_HTML
    assert 'data-t="${kind}_trigger"' in PAGE_HTML
    assert 'data-t="${kind}_step"' in PAGE_HTML
    for field in (
        'data-t="symbol"',
        'data-t="weight_pct"',
        'data-t="timeframe"',
        'data-t="order_type"',
        'data-t="stop"',
        'data-t="strategy"',
        'data-t="end_of_window"',
    ):
        assert field in PAGE_HTML, field


def test_화면이_새_스키마로_저장한다():
    """옛 payload(symbols/presets 평면)를 보내면 티커별 설정이 전부 사라진다."""
    from qus.web.page import PAGE_HTML

    assert "tickers: readTickers(form)" in PAGE_HTML
    assert "defaults: {" in PAGE_HTML


def test_수정_버튼이_있다():
    """수정이 '지우고 다시 쓰기'가 되면 티커별 설정을 매번 다시 입력해야 한다."""
    from qus.web.page import PAGE_HTML

    assert "data-edit-group" in PAGE_HTML
    assert "form.loadGroup" in PAGE_HTML


def test_비율의_분모를_화면이_말한다():
    """무엇에 대한 %인지 모르면 사용자가 계좌 전체로 오해한다."""
    from qus.web.page import PAGE_HTML

    assert "비율(%)의 분모" in PAGE_HTML


def test_TF_가_섞인_그룹도_이제_실행할_수_있다(tmp_path: Path):
    """★ 임시 게이트 9 제거. 세션이 TF 마다 봉 소스를 띄운다 (D-008 이원화)."""
    put_preset(tmp_path, "p1", tf="1d")
    put_preset(tmp_path, "p5", tf="5m")
    g = make(
        defaults={**window(), "weight_pct": "10"},
        tickers=[
            {"symbol": "AAPL", "presets": ["p1"], "timeframe": "1d"},
            {"symbol": "MSFT", "presets": ["p5"], "timeframe": "5m", "order_type": "LIMIT"},
        ],
    )
    summary = gate(tmp_path, g)
    assert summary["timeframes"] == ["1d", "5m"]
    assert set(summary["order_types"]) == {"LIMIT"}


def test_상승_트리거를_설정할_수_있다():
    g = make(
        tickers=[
            {
                "symbol": "AAPL",
                "presets": ["p1"],
                "entry": {"count": 3, "trigger": "rise", "step_pct": "4"},
                "exit": {"count": 2, "trigger": "rise", "step_pct": "6"},
            }
        ]
    )
    t = g.tickers[0]
    assert (t.entry.trigger, t.entry.step_pct) == ("rise", D("4"))
    assert (t.exit.scale.trigger, t.exit.scale.step_pct) == ("rise", D("6"))


def test_상승_트리거도_간격이_필요하다():
    """`drawdown` 과 같은 이유 — 간격이 0이면 다음 회차 조건이 성립하지 않는다."""
    with pytest.raises(ConfigError, match="step_pct"):
        make(
            tickers=[
                {"symbol": "AAPL", "presets": ["p1"], "entry": {"count": 3, "trigger": "rise"}}
            ]
        )


def test_상승_트리거가_SymbolPlan_까지_간다():
    g = make(
        tickers=[
            {
                "symbol": "AAPL",
                "presets": ["p1"],
                "entry": {"count": 2, "trigger": "rise", "step_pct": "5"},
            }
        ]
    )
    assert g.symbol_plans()["AAPL"].entry.trigger == "rise"


def test_화면에_추가_상승_선택지가_있다():
    from qus.web.page import PAGE_HTML

    assert 'value="rise"' in PAGE_HTML
    assert "추가 상승" in PAGE_HTML


def test_티커_입력칸에_자동완성이_붙는다():
    """★ 심볼을 외워서 치게 하지 않는다. 검색은 기존 API 를 그대로 쓴다 —
    규칙이 두 벌이 되면 한쪽에서 찾은 종목이 다른 쪽에서 안 나온다."""
    from qus.web.page import PAGE_HTML

    assert 'list="${listId}"' in PAGE_HTML
    assert "<datalist" in PAGE_HTML
    assert "wireSymbolSuggest(" in PAGE_HTML
    assert "/api/symbols/search?q=" in PAGE_HTML


def test_자동완성은_행마다_고유한_목록을_쓴다():
    """같은 id 를 쓰면 모든 행이 첫 행의 후보를 보게 된다."""
    from qus.web.page import PAGE_HTML

    assert "TICKER_LIST_SEQ" in PAGE_HTML


def test_자동완성이_주문_불가_사유를_보여준다():
    """숨기면 '왜 안 나오지'에서 멈춘다 (`search_symbols` 와 같은 판단)."""
    from qus.web.page import PAGE_HTML

    assert "주문 불가" in PAGE_HTML
