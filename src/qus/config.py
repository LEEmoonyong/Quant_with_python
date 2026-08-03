"""설정 로딩.

**core 바깥이다.** pydantic 을 아는 곳은 여기뿐이고, core 에는 순수 dataclass 만 넘긴다 (D-005).

어디에 무엇이 사는지:

| 항목                                   | 사는 곳                    |
|----------------------------------------|----------------------------|
| 비밀키, 계좌번호, HTS ID               | `.env` 만                  |
| 환경 스위치, 안전 게이트               | `.env` 만                  |
| 리스크 수치, 비용, 실행 파라미터       | `config/settings.yaml` 만  |
| 전략 파라미터                          | `config/strategies/*.yaml` |

우선순위는 `.env` > YAML > 코드 기본값이지만, **애초에 같은 값을 두 군데 두지 않는다.**
두 군데 있으면 어느 쪽이 적용됐는지 사고 후에 알게 된다.
"""

from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from qus.core.errors import ConfigError
from qus.core.risk import RiskLimits

_MASK = "***"
# 이름에 이런 조각이 들어가면 로그에서 마스킹한다. 새 비밀 키를 추가할 때 여기도 본다.
_SECRET_HINTS = ("key", "secret", "token", "password", "account_no", "hts_id", "webhook")


class Secrets(BaseSettings):
    """`.env` 에서 오는 값. 비밀과 머신별 스위치만 여기 있다."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",  # .env 에 우리가 모르는 키가 있어도 죽지 않는다
        case_sensitive=False,
    )

    # --- 환경 스위치 ---
    kis_env: Literal["paper", "live"] = "paper"
    market_data_provider: str = "alpaca"

    # --- 안전 게이트 ---
    live_trading_enabled: bool = False
    kill_switch_file: Path = Path("./KILL")

    # --- KIS 모의투자 ---
    kis_paper_app_key: str = ""
    kis_paper_app_secret: str = ""
    kis_paper_account_no: str = ""
    kis_paper_account_product_code: str = "01"

    # --- KIS 실전 ---
    kis_live_app_key: str = ""
    kis_live_app_secret: str = ""
    kis_live_account_no: str = ""
    kis_live_account_product_code: str = "01"

    kis_hts_id: str = ""
    kis_rate_limit_per_sec: int = 8
    kis_ws_max_subscriptions: int = 15

    # --- 시세 벤더 ---
    alpaca_api_key: str = ""
    alpaca_api_secret: str = ""
    alpaca_data_feed: Literal["iex", "sip"] = "iex"
    polygon_api_key: str = ""

    #: 재무 데이터(PER/EPS). **자바와 같은 소스여야** 판정이 갈리지 않는다.
    #: 비어 있으면 PER/EPS 조건은 "값 없음"이 되어 신호가 나지 않는다.
    fmp_api_key: str = ""

    # --- 저장소 / 로깅 ---
    data_dir: Path = Path("./data")
    duckdb_path: Path = Path("./data/qus.duckdb")
    state_db_path: Path = Path("./data/state.sqlite")
    log_level: str = "INFO"
    log_format: Literal["json", "console"] = "json"
    tz_display: str = Field(default="Asia/Seoul", alias="tz_display")

    @property
    def app_key(self) -> str:
        """현재 환경(paper/live)에 해당하는 앱키.

        호출부가 paper/live 를 분기하지 않게 한다. 분기가 흩어지면 실전 키가
        모의 경로로 새는 사고가 난다.
        """
        return self.kis_live_app_key if self.kis_env == "live" else self.kis_paper_app_key

    @property
    def app_secret(self) -> str:
        return self.kis_live_app_secret if self.kis_env == "live" else self.kis_paper_app_secret

    @property
    def account_no(self) -> str:
        return self.kis_live_account_no if self.kis_env == "live" else self.kis_paper_account_no

    def require_live_gate(self) -> None:
        """실계좌 주문 경로에 들어가기 전 단 한 곳에서 호출하는 게이트.

        `LIVE_TRADING_ENABLED=true` 와 `KIS_ENV=live` 가 **둘 다** 켜져 있어야 한다.
        하나만으로 통과시키면 실수로 실계좌에 주문이 나간다 (CLAUDE.md 규칙 6).
        """
        if not self.live_trading_enabled:
            raise ConfigError("LIVE_TRADING_ENABLED 가 false 다. 실계좌 주문 경로에 들어갈 수 없다")
        if self.kis_env != "live":
            raise ConfigError(f"KIS_ENV 가 '{self.kis_env}' 다. 실계좌 주문에는 'live' 가 필요하다")


def load_yaml(path: str | Path) -> dict[str, Any]:
    """`config/settings.yaml` 로드. 없으면 명확한 오류를 낸다."""
    p = Path(path)
    if not p.exists():
        raise ConfigError(f"설정 파일이 없다: {p} (config/settings.example.yaml 을 복사할 것)")
    with p.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict):
        raise ConfigError(f"설정 파일이 매핑이 아니다: {p}")
    return data


def _require(section: dict[str, Any], key: str, where: str) -> Any:  # noqa: ANN401
    # Any 를 쓰는 이유: YAML 값의 타입은 키마다 다르고, 변환은 호출부가 한다.
    if key not in section:
        raise ConfigError(f"{where}.{key} 가 설정에 없다")
    return section[key]


def load_risk_limits(settings: dict[str, Any]) -> RiskLimits:
    """YAML 의 `risk` 섹션을 core 의 frozen dataclass 로 변환한다.

    금액은 `Decimal(str(...))` 을 거친다. YAML 이 1000.1 을 float 로 읽어오므로
    바로 Decimal() 에 넣으면 이진 부동소수 오차가 그대로 들어온다 (D-007).
    """
    risk = settings.get("risk")
    if not isinstance(risk, dict):
        raise ConfigError("설정에 risk 섹션이 없다")

    # 비율 한도도 Decimal 이다. 주문 가부를 가르는 경계라 float 오차가 끼면
    # 같은 상황에서 한 번은 통과하고 한 번은 막히는 비결정성이 생긴다.
    # YAML 이 20.0 을 float 로 읽으므로 str() 을 거쳐야 오차가 안 들어온다.
    return RiskLimits(
        max_position_pct=Decimal(str(_require(risk, "max_position_pct", "risk"))),
        max_gross_exposure_pct=Decimal(str(_require(risk, "max_gross_exposure_pct", "risk"))),
        daily_loss_limit_pct=Decimal(str(_require(risk, "daily_loss_limit_pct", "risk"))),
        max_orders_per_min=int(_require(risk, "max_orders_per_min", "risk")),
        reentry_cooldown_bars=int(_require(risk, "reentry_cooldown_bars", "risk")),
        require_stop_loss=bool(_require(risk, "require_stop_loss", "risk")),
        max_order_notional_usd=Decimal(str(_require(risk, "max_order_notional_usd", "risk"))),
    )


def load_market_session(settings: Mapping[str, Any]) -> Literal["regular", "extended"]:
    """`market.session` 을 읽는다 (KIS_NOTES §4).

    **기본은 `regular`.** 섹션이나 키가 없어도 시간외가 새어 들어오지 않는다 —
    설정 누락이 데이터 정책을 바꾸면 안 된다. `extended` 는 프리마켓/애프터마켓
    체결까지 장중 봉에 넣겠다는 명시적 선택이며, 저장된 정규장 데이터로 돌린
    백테스트와 라이브가 달라진다는 뜻이기도 하다 (D-008).
    """
    market = settings.get("market")
    raw = market.get("session", "regular") if isinstance(market, dict) else "regular"
    if raw == "regular":
        return "regular"
    if raw == "extended":
        return "extended"
    raise ConfigError(f"market.session 은 'regular' 또는 'extended' 여야 한다: {raw!r}")


def load_calendar_exchange(settings: Mapping[str, Any]) -> str:
    """`market.calendar` 거래소 코드. 기본 `XNYS` (D-002)."""
    market = settings.get("market")
    exchange = market.get("calendar", "XNYS") if isinstance(market, dict) else "XNYS"
    return str(exchange)


def mask(name: str, value: object) -> str:
    """비밀로 보이는 이름이면 값을 가린다.

    길이 정보는 남긴다. "키가 비었나 / 잘못 붙였나"를 값을 보지 않고 판단할 수 있어야
    로그만으로 문제를 좁힐 수 있다.
    """
    text = str(value)
    if not text:
        return "(비어있음)"
    if any(hint in name.lower() for hint in _SECRET_HINTS):
        return f"{_MASK}(len={len(text)})"
    return text


def describe(secrets: Secrets) -> dict[str, str]:
    """시작 시 로그에 남길 유효 설정. 비밀은 마스킹된다.

    "어떤 값으로 돌고 있는지 모르는 상태"를 만들지 않기 위한 것이다 (D-005).
    """
    return {name: mask(name, getattr(secrets, name)) for name in type(secrets).model_fields}
