"""리스크 한도.

Phase 0 에서는 **한도 값을 담는 frozen dataclass 만** 둔다.
검사 로직(`RiskManager`)은 Phase 3 에서 구현한다 (ROADMAP).

이 dataclass 를 지금 만드는 이유: `src/qus/config.py` 가 YAML 을 읽어
core 에 넘길 때 pydantic 모델이 아니라 이 순수 dataclass 로 변환해야 하기 때문이다.
**core 는 pydantic 을 알지 못한다** (D-005).
"""

from dataclasses import dataclass
from decimal import Decimal

from qus.core.errors import ConfigError


@dataclass(frozen=True, slots=True)
class RiskLimits:
    """SPEC §5 의 리스크 규칙 8개에 대응하는 한도값.

    검사는 **AND 조건**이다. 하나라도 거부하면 주문이 나가지 않는다.
    """

    # 비율 한도는 float 가 아니라 Decimal 이다.
    #
    # D-007 은 "비중"을 float 로 분류하지만, 여기서의 비중은 통계값이 아니라
    # **주문이 나가느냐 마느냐의 경계**다. Portfolio.weight_of() 가 Decimal 을
    # 돌려주므로 한도를 float 로 두면 Phase 3 의 비교에서 TypeError 가 나거나,
    # 억지로 섞으면 19.999999999999996 같은 값 때문에 같은 상황에서 한 번은
    # 통과하고 한 번은 막히는 비결정성이 생긴다. 재현이 안 되는 리스크 검사는
    # 없는 것보다 나쁘다.
    max_position_pct: Decimal  # 1. 종목당 최대 비중 (%)
    max_gross_exposure_pct: Decimal  # 2. 총 노출 (%)
    daily_loss_limit_pct: Decimal  # 3. 일일 실현손실 한도 (%)
    max_orders_per_min: int  # 4. 분당 주문 수 상한
    reentry_cooldown_bars: int  # 5. 동일 종목 재진입 쿨다운 (봉)
    require_stop_loss: bool  # 6. 손절 없는 전략 실행 거부
    # 7. 킬스위치는 파일 존재 여부라 여기 숫자가 없다 (경로는 .env 의 KILL_SWITCH_FILE)
    max_order_notional_usd: Decimal  # 8. 1회 주문 최대 금액. 초과 시 축소가 아니라 거부 (D-006)

    def __post_init__(self) -> None:
        for name in ("max_position_pct", "max_gross_exposure_pct", "daily_loss_limit_pct"):
            value = getattr(self, name)
            if not isinstance(value, Decimal):
                raise ConfigError(
                    f"{name} 은 Decimal 이어야 한다: {value!r} ({type(value).__name__}). "
                    "이 값은 주문 가부를 가르는 경계라 float 오차가 끼면 안 된다"
                )
        if not 0 < self.max_position_pct <= 100:
            raise ConfigError(
                f"max_position_pct 는 0 초과 100 이하여야 한다: {self.max_position_pct}"
            )
        if not 0 < self.max_gross_exposure_pct <= 100:
            raise ConfigError(
                "max_gross_exposure_pct 는 0 초과 100 이하여야 한다 (레버리지 없음): "
                f"{self.max_gross_exposure_pct}"
            )
        if not 0 < self.daily_loss_limit_pct <= 100:
            raise ConfigError(
                f"daily_loss_limit_pct 는 0 초과 100 이하여야 한다: {self.daily_loss_limit_pct}"
            )
        if self.max_orders_per_min <= 0:
            raise ConfigError(f"max_orders_per_min 는 1 이상이어야 한다: {self.max_orders_per_min}")
        if self.reentry_cooldown_bars < 0:
            raise ConfigError(
                f"reentry_cooldown_bars 는 0 이상이어야 한다: {self.reentry_cooldown_bars}"
            )
        if not isinstance(self.max_order_notional_usd, Decimal):
            raise ConfigError(
                "max_order_notional_usd 는 Decimal 이어야 한다: "
                f"{self.max_order_notional_usd!r} (돈이 되는 숫자, D-007)"
            )
        if self.max_order_notional_usd <= 0:
            raise ConfigError(
                f"max_order_notional_usd 는 0보다 커야 한다: {self.max_order_notional_usd}"
            )
