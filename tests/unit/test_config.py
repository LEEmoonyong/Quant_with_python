"""설정 로더 테스트."""

from decimal import Decimal

import pytest

from qus.config import (
    Secrets,
    describe,
    load_calendar_exchange,
    load_market_session,
    load_risk_limits,
    load_yaml,
    mask,
)
from qus.core.errors import ConfigError
from qus.core.risk import RiskLimits

VALID_RISK = {
    "risk": {
        "max_position_pct": 20.0,
        "max_gross_exposure_pct": 100.0,
        "daily_loss_limit_pct": 2.0,
        "max_orders_per_min": 10,
        "reentry_cooldown_bars": 3,
        "require_stop_loss": True,
        "max_order_notional_usd": 1000,
    }
}


# ----------------------------------------------------------------------
# YAML -> core dataclass
# ----------------------------------------------------------------------
def test_리스크_한도를_frozen_dataclass_로_변환한다():
    limits = load_risk_limits(VALID_RISK)
    assert isinstance(limits, RiskLimits)
    assert limits.max_position_pct == 20.0
    assert limits.max_order_notional_usd == Decimal("1000")


def test_금액은_Decimal_이다():
    """core 는 pydantic 도 float 금액도 모른다 (D-005, D-007)."""
    limits = load_risk_limits(VALID_RISK)
    assert isinstance(limits.max_order_notional_usd, Decimal)


def test_소수점_금액이_부동소수_오차_없이_들어온다():
    """YAML 은 1000.1 을 float 로 읽는다. 바로 Decimal() 에 넣으면 오차가 남는다."""
    data = {"risk": {**VALID_RISK["risk"], "max_order_notional_usd": 1000.1}}
    limits = load_risk_limits(data)
    assert limits.max_order_notional_usd == Decimal("1000.1")


def test_리스크_섹션이_없으면_명확히_실패한다():
    with pytest.raises(ConfigError, match="risk"):
        load_risk_limits({})


def test_키가_하나_빠지면_어느_키인지_알려준다():
    incomplete = {
        "risk": {k: v for k, v in VALID_RISK["risk"].items() if k != "max_orders_per_min"}
    }
    with pytest.raises(ConfigError, match="max_orders_per_min"):
        load_risk_limits(incomplete)


# ----------------------------------------------------------------------
# RiskLimits 불변식
# ----------------------------------------------------------------------
def test_레버리지는_허용되지_않는다():
    data = {"risk": {**VALID_RISK["risk"], "max_gross_exposure_pct": 200.0}}
    with pytest.raises(ConfigError, match="레버리지"):
        load_risk_limits(data)


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("max_position_pct", 0),
        ("max_position_pct", 101),
        ("daily_loss_limit_pct", 0),
        ("max_orders_per_min", 0),
        ("reentry_cooldown_bars", -1),
        ("max_order_notional_usd", 0),
    ],
)
def test_말이_안_되는_한도값은_거부된다(key, bad):
    data = {"risk": {**VALID_RISK["risk"], key: bad}}
    with pytest.raises(ConfigError):
        load_risk_limits(data)


def test_비율_한도도_Decimal_이다():
    """Portfolio.weight_of() 가 Decimal 을 돌려주므로 한도도 Decimal 이어야
    Phase 3 의 비교가 성립한다. float 로 두면 TypeError 이거나 비결정적이다."""
    limits = load_risk_limits(VALID_RISK)
    for name in ("max_position_pct", "max_gross_exposure_pct", "daily_loss_limit_pct"):
        assert isinstance(getattr(limits, name), Decimal), name


def test_비율_한도에_float_를_직접_넣으면_거부된다():
    with pytest.raises(ConfigError, match="Decimal"):
        RiskLimits(
            max_position_pct=20.0,  # type: ignore[arg-type]
            max_gross_exposure_pct=Decimal("100"),
            daily_loss_limit_pct=Decimal("2"),
            max_orders_per_min=10,
            reentry_cooldown_bars=3,
            require_stop_loss=True,
            max_order_notional_usd=Decimal("1000"),
        )


def test_금액에_float_를_직접_넣으면_거부된다():
    with pytest.raises(ConfigError, match="Decimal"):
        RiskLimits(
            max_position_pct=Decimal("20"),
            max_gross_exposure_pct=Decimal("100"),
            daily_loss_limit_pct=Decimal("2"),
            max_orders_per_min=10,
            reentry_cooldown_bars=3,
            require_stop_loss=True,
            max_order_notional_usd=1000.0,  # type: ignore[arg-type]
        )


def test_실제_설정_예시_파일이_로드된다():
    """문서와 코드가 어긋나면 여기서 걸린다."""
    limits = load_risk_limits(load_yaml("config/settings.example.yaml"))
    assert limits.max_order_notional_usd == Decimal("1000")


def test_없는_설정_파일은_명확히_실패한다():
    with pytest.raises(ConfigError, match="설정 파일이 없다"):
        load_yaml("config/없는파일.yaml")


# ----------------------------------------------------------------------
# 비밀 마스킹
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    "name",
    [
        "kis_paper_app_key",
        "kis_live_app_secret",
        "kis_paper_account_no",
        "kis_hts_id",
        "alpaca_api_key",
        "discord_webhook_url",
    ],
)
def test_비밀은_마스킹된다(name):
    out = mask(name, "SUPERSECRETVALUE")
    assert "SUPERSECRETVALUE" not in out
    assert "len=16" in out


def test_비밀이_아닌_값은_그대로_보인다():
    assert mask("kis_env", "paper") == "paper"
    assert mask("log_level", "INFO") == "INFO"


def test_빈_값은_비어있음으로_표시된다():
    assert mask("alpaca_api_key", "") == "(비어있음)"


def test_전체_설정_출력에_비밀_원문이_없다():
    secrets = Secrets(
        _env_file=None,
        kis_paper_app_key="AAAAAAAAAAAAAAAA",
        kis_paper_app_secret="BBBBBBBBBBBBBBBB",
        alpaca_api_secret="CCCCCCCCCCCCCCCC",
    )
    dumped = " ".join(describe(secrets).values())
    for leaked in ("AAAAAAAAAAAAAAAA", "BBBBBBBBBBBBBBBB", "CCCCCCCCCCCCCCCC"):
        assert leaked not in dumped
    assert "paper" in dumped  # 비밀이 아닌 값은 보여야 진단이 된다


# ----------------------------------------------------------------------
# 안전 게이트
# ----------------------------------------------------------------------
def test_기본값은_실매매_차단이다():
    secrets = Secrets(_env_file=None)
    assert secrets.live_trading_enabled is False
    assert secrets.kis_env == "paper"


def test_게이트는_스위치와_환경이_둘_다_켜져야_열린다():
    with pytest.raises(ConfigError, match="LIVE_TRADING_ENABLED"):
        Secrets(_env_file=None, kis_env="live").require_live_gate()

    with pytest.raises(ConfigError, match="KIS_ENV"):
        Secrets(_env_file=None, live_trading_enabled=True).require_live_gate()

    # 둘 다 켜져야 통과
    Secrets(_env_file=None, live_trading_enabled=True, kis_env="live").require_live_gate()


def test_환경에_맞는_키가_선택된다():
    """호출부가 paper/live 를 분기하지 않게 한다. 분기가 흩어지면 키가 새는 사고가 난다."""
    paper = Secrets(_env_file=None, kis_paper_app_key="PAPER", kis_live_app_key="LIVE")
    assert paper.app_key == "PAPER"

    live = Secrets(
        _env_file=None, kis_env="live", kis_paper_app_key="PAPER", kis_live_app_key="LIVE"
    )
    assert live.app_key == "LIVE"


def test_알_수_없는_환경값은_거부된다():
    with pytest.raises(ValueError, match="kis_env"):
        Secrets(_env_file=None, kis_env="real")


# ----------------------------------------------------------------------
# market 섹션 — 정규장/시간외 스위치 (KIS_NOTES §4)
# ----------------------------------------------------------------------
def test_세션_기본값은_정규장이다():
    """섹션이 없어도 시간외가 새어 들어오지 않는다. 기본이 안전한 쪽이어야 한다."""
    assert load_market_session({}) == "regular"
    assert load_market_session({"market": {}}) == "regular"


def test_세션은_명시적으로_시간외로_열_수_있다():
    assert load_market_session({"market": {"session": "extended"}}) == "extended"


def test_알_수_없는_세션값은_거부된다():
    with pytest.raises(ConfigError, match="market.session"):
        load_market_session({"market": {"session": "premarket"}})


def test_배포_설정은_정규장이다():
    """`config/settings.yaml` 이 실제로 정규장으로 잠겨 있는지 확인한다."""
    settings = load_yaml("config/settings.yaml")
    assert load_market_session(settings) == "regular"
    assert load_calendar_exchange(settings) == "XNYS"


def test_캘린더_기본값은_XNYS_다():
    assert load_calendar_exchange({}) == "XNYS"
