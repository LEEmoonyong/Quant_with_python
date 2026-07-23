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

    max_position_pct: float  # 1. 종목당 최대 비중 (%)
    max_gross_exposure_pct: float  # 2. 총 노출 (%)
    daily_loss_limit_pct: float  # 3. 일일 실현손실 한도 (%)
    max_orders_per_min: int  # 4. 분당 주문 수 상한
    reentry_cooldown_bars: int  # 5. 동일 종목 재진입 쿨다운 (봉)
    require_stop_loss: bool  # 6. 손절 없는 전략 실행 거부
    # 7. 킬스위치는 파일 존재 여부라 여기 숫자가 없다 (경로는 .env 의 KILL_SWITCH_FILE)
    max_order_notional_usd: Decimal  # 8. 1회 주문 최대 금액. 초과 시 축소가 아니라 거부 (D-006)

    def __post_init__(self) -> None:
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
