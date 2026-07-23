"""도메인 예외 계층 테스트."""

import pytest

from qus.core import errors


def test_모든_도메인_예외는_QusError_를_상속한다():
    for name in dir(errors):
        obj = getattr(errors, name)
        if isinstance(obj, type) and issubclass(obj, Exception) and obj is not Exception:
            assert issubclass(obj, errors.QusError), f"{name} 이 QusError 를 상속하지 않는다"


def test_RiskRejected_는_규칙과_사유를_들고_다닌다():
    err = errors.RiskRejected("max_position_pct", "AAPL 비중 25% > 상한 20%")
    assert err.rule == "max_position_pct"
    assert "25%" in err.detail
    assert "max_position_pct" in str(err)


def test_킬스위치는_RiskRejected_의_한_종류다():
    err = errors.KillSwitchActive("KILL 파일 존재")
    assert isinstance(err, errors.RiskRejected)
    assert err.rule == "kill_switch"


def test_주문_상태_불명은_거부와_다른_예외다():
    """타임아웃(UNKNOWN)을 거부(REJECTED)로 처리하면 중복 주문이 나간다."""
    assert not issubclass(errors.OrderStateUnknown, errors.OrderRejected)
    assert not issubclass(errors.OrderRejected, errors.OrderStateUnknown)


def test_naive_datetime_오류는_검증_오류의_한_종류다():
    assert issubclass(errors.NaiveDatetimeError, errors.ValidationError)


@pytest.mark.parametrize(
    "exc",
    [errors.VendorError, errors.DataIntegrityError],
)
def test_데이터_예외는_DataError_로_묶인다(exc):
    assert issubclass(exc, errors.DataError)
