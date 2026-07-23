"""Timeframe 과 Enum 테스트."""

import pytest

from qus.core.models import OrderStatus, OrderType, Side, Timeframe


@pytest.mark.parametrize(
    ("tf", "expected"),
    [
        (Timeframe.M1, 60),
        (Timeframe.M3, 180),
        (Timeframe.M5, 300),
        (Timeframe.M15, 900),
        (Timeframe.H1, 3600),
        (Timeframe.D1, 86_400),
        (Timeframe.W1, 604_800),
    ],
)
def test_타임프레임_길이(tf, expected):
    assert tf.seconds() == expected


def test_모든_타임프레임이_seconds_를_갖는다():
    """새 타임프레임을 추가하고 표에 넣는 것을 잊으면 여기서 걸린다."""
    for tf in Timeframe:
        assert tf.seconds() > 0


@pytest.mark.parametrize(
    ("tf", "intraday"),
    [
        (Timeframe.M1, True),
        (Timeframe.M15, True),
        (Timeframe.H1, True),
        (Timeframe.D1, False),
        (Timeframe.W1, False),
    ],
)
def test_장중_봉_구분(tf, intraday):
    """이 구분이 BarSource 구현 선택을 결정한다 (D-008)."""
    assert tf.is_intraday() is intraday


def test_타임프레임_값은_CLI_인자와_같다():
    assert Timeframe("5m") is Timeframe.M5
    assert Timeframe("1d") is Timeframe.D1
    assert str(Timeframe.M5) == "5m"


def test_장중_봉_길이는_한_시간을_나눈다():
    """epoch 모듈로 방식으로 봉 시작 시각을 계산하려면 이 성질이 필요하다."""
    for tf in Timeframe:
        if tf.is_intraday():
            assert 3600 % tf.seconds() == 0


def test_주문_종료_상태():
    assert OrderStatus.FILLED.is_terminal()
    assert OrderStatus.REJECTED.is_terminal()
    assert not OrderStatus.NEW.is_terminal()
    assert not OrderStatus.UNKNOWN.is_terminal()


def test_UNKNOWN_은_열린_주문도_종료도_아니다():
    """접수 여부를 모르는 상태다. 어느 쪽으로 단정해도 중복 주문이나 유실이 생긴다."""
    assert not OrderStatus.UNKNOWN.is_open()
    assert not OrderStatus.UNKNOWN.is_terminal()


def test_열린_주문_상태():
    assert OrderStatus.NEW.is_open()
    assert OrderStatus.PARTIALLY_FILLED.is_open()
    assert not OrderStatus.FILLED.is_open()


def test_주문_유형과_방향():
    assert Side("BUY") is Side.BUY
    assert OrderType.MARKETABLE_LIMIT in set(OrderType)
