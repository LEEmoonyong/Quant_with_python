"""도메인 예외 계층.

어댑터에서 발생한 외부 예외(requests, websockets, KIS 응답 오류 등)는
**반드시 여기 정의된 예외로 변환해서** 올린다. core 와 engine 은 외부 예외 타입을 알지 못한다.
"""


class QusError(Exception):
    """모든 도메인 예외의 뿌리. 외부에서 이것만 잡아도 시스템 전체를 감쌀 수 있다."""


# ----------------------------------------------------------------------
# 설정 / 검증
# ----------------------------------------------------------------------
class ConfigError(QusError):
    """설정이 없거나, 형식이 틀렸거나, 서로 모순될 때."""


class ValidationError(QusError):
    """도메인 객체의 불변식 위반. 잘못된 데이터가 시스템 안으로 들어오는 것을 막는다."""


class NaiveDatetimeError(ValidationError):
    """tz 정보가 없는 datetime. 모든 시각은 tz-aware UTC 여야 한다 (CLAUDE.md 규칙 3)."""


# ----------------------------------------------------------------------
# 데이터
# ----------------------------------------------------------------------
class DataError(QusError):
    """시세 데이터 계층의 오류."""


class VendorError(DataError):
    """시세 벤더(Stooq/Alpaca/KIS 등) 호출 실패. 원인은 메시지에 남긴다."""


class DataIntegrityError(DataError):
    """저장된 봉의 무결성 위반: 중복 ts, 역순 ts, 타임프레임 불일치 등."""


# ----------------------------------------------------------------------
# 브로커 / 주문
# ----------------------------------------------------------------------
class BrokerError(QusError):
    """브로커 계층의 오류."""


class AuthError(BrokerError):
    """인증·토큰 발급 실패."""


class RateLimitError(BrokerError):
    """호출 유량 초과. 즉시 재시도하지 않고 백오프한다 (KIS_NOTES §6)."""


class OrderRejected(BrokerError):
    """브로커가 주문을 명시적으로 거부했다. 주문이 나가지 않은 것이 확실한 상태."""


class OrderStateUnknown(BrokerError):
    """타임아웃 등으로 주문 접수 여부를 알 수 없다.

    **주문 실패가 아니다.** 해당 주문은 OrderStatus.UNKNOWN 으로 두고
    미체결 조회로 대조한다. UNKNOWN 이 하나라도 있으면 그 심볼의 신규 주문을 금지한다
    (ARCHITECTURE §7).
    """


# ----------------------------------------------------------------------
# 리스크
# ----------------------------------------------------------------------
class RiskRejected(QusError):
    """리스크 검사에서 거부됨. 어떤 규칙이 왜 막았는지를 반드시 들고 다닌다.

    리스크 검사는 AND 조건이므로 하나라도 거부하면 주문이 나가지 않는다 (SPEC §5).
    """

    def __init__(self, rule: str, detail: str) -> None:
        super().__init__(f"{rule}: {detail}")
        self.rule = rule
        self.detail = detail


class KillSwitchActive(RiskRejected):
    """킬스위치 발동 상태. 신규 진입을 전면 중단한다."""

    def __init__(self, detail: str) -> None:
        super().__init__("kill_switch", detail)


# ----------------------------------------------------------------------
# 전략 / 엔진
# ----------------------------------------------------------------------
class StrategyError(QusError):
    """전략 계층의 오류."""


class LookAheadError(StrategyError):
    """전략이 아직 오지 않은 봉에 접근했다. 백테스트 결과를 통째로 무효화하는 버그다."""


class EngineError(QusError):
    """실행 엔진의 오류."""


class StateRecoveryError(EngineError):
    """재시작 시 이전 상태(포지션·미체결 주문)를 복구하지 못했다."""
