"""대시보드 수동 주문 게이트 테스트.

**이 파일이 검증하는 것은 "주문이 나가는가"가 아니라 "나가면 안 될 때 막히는가"다.**
버튼이 생겼으므로 게이트가 유일한 방어선이다. 하나라도 UI 로 우회 가능해지면
여기서 잡혀야 한다.
"""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from qus.adapters.kis.codec import UsExchange
from qus.config import Secrets
from qus.core.errors import ConfigError, RiskRejected
from qus.core.models import Order, OrderStatus, OrderType, Side
from qus.web import trading

D = Decimal
NOW = datetime(2026, 7, 24, 18, 0, tzinfo=UTC)
LIMIT = D("1000")


def secrets(tmp_path: Path, *, env: str = "paper", live: bool = False) -> Secrets:
    return Secrets(
        kis_env=env,
        live_trading_enabled=live,
        kill_switch_file=str(tmp_path / "KILL"),
        data_dir=str(tmp_path / "data"),
        state_db_path=str(tmp_path / "state.sqlite"),
    )


def resolver(known: dict[str, UsExchange] | None = None):  # noqa: ANN201
    table = known if known is not None else {"AAPL": UsExchange.NASDAQ}

    def resolve(symbol: str) -> UsExchange:
        ex = table.get(symbol.upper())
        if ex is None:
            raise ConfigError(f"거래소를 모르는 심볼이다: {symbol!r}")
        return ex

    return resolve


def body(**over: object) -> dict:
    base = {
        "env": "paper",
        "symbol": "AAPL",
        "side": "BUY",
        "qty": "2",
        "limit_price": "150",
    }
    base.update(over)
    return base


class SpyBroker:
    """제출된 주문을 기록한다. **게이트를 통과한 것만 여기 도달해야 한다.**"""

    def __init__(self) -> None:
        self.submitted: list[Order] = []

    async def submit(self, order: Order) -> Order:
        self.submitted.append(order)
        order.status = OrderStatus.NEW
        order.broker_order_id = "01790/0000001234"
        return order


def gate(tmp_path: Path, **over: object) -> dict:
    return trading.check_gates(
        trading.parse_order(body(**over)),
        secrets=secrets(tmp_path),
        max_order_notional_usd=LIMIT,
        resolve_exchange=resolver(),
    )


# ----------------------------------------------------------------------
# 입력 검증
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("over", "msg"),
    [
        ({"env": "prod"}, "env"),
        ({"symbol": ""}, "symbol"),
        ({"side": "LONG"}, "side"),
        ({"qty": "0"}, "qty"),
        ({"qty": "-1"}, "qty"),
        ({"qty": "1.5"}, "정수"),
        ({"qty": "abc"}, "qty"),
        ({"limit_price": "0"}, "limit_price"),
        ({"limit_price": ""}, "limit_price"),
    ],
)
def test_잘못된_입력은_거부된다(over, msg):
    with pytest.raises(ConfigError, match=msg):
        trading.parse_order(body(**over))


def test_소수_주식은_거부한다():
    """미국 주식은 정수 주식만 주문한다 — 1.5주가 조용히 1주가 되면 안 된다."""
    with pytest.raises(ConfigError, match="정수"):
        trading.parse_order(body(qty="1.5"))


# ----------------------------------------------------------------------
# ★ 게이트 ★
# ----------------------------------------------------------------------
def test_환경이_다르면_거부한다(tmp_path: Path):
    """paper 로 설정된 시스템에서 live 주문을 낼 수 없다."""
    with pytest.raises(ConfigError, match="환경이 다르다"):
        gate(tmp_path, env="live")


def test_실계좌_게이트가_꺼져_있으면_거부한다(tmp_path: Path):
    """★ CLAUDE.md 규칙 6. KIS_ENV=live 여도 LIVE_TRADING_ENABLED 가 필요하다."""
    with pytest.raises(ConfigError, match="LIVE_TRADING_ENABLED"):
        trading.check_gates(
            trading.parse_order(body(env="live")),
            secrets=secrets(tmp_path, env="live", live=False),
            max_order_notional_usd=LIMIT,
            resolve_exchange=resolver(),
        )


def test_실계좌_게이트가_켜지면_통과한다(tmp_path: Path):
    summary = trading.check_gates(
        trading.parse_order(body(env="live")),
        secrets=secrets(tmp_path, env="live", live=True),
        max_order_notional_usd=LIMIT,
        resolve_exchange=resolver(),
    )
    assert summary["is_live"] is True  # 화면이 이걸로 경고를 띄운다


def test_킬스위치가_켜져_있으면_거부한다(tmp_path: Path):
    """★ 세션이 멈춰 있는데 수동 주문으로 뚫고 들어가면 킬스위치가 무의미하다."""
    (tmp_path / "KILL").write_text("")
    with pytest.raises(RiskRejected, match="킬스위치"):
        gate(tmp_path)


def test_거래소를_모르는_심볼은_거부한다(tmp_path: Path):
    """④-a. 기본값 NASDAQ 으로 때우지 않는다."""
    with pytest.raises(ConfigError, match="거래소를 모르는"):
        gate(tmp_path, symbol="ZZZZ")


def test_주문당_최대금액을_넘으면_거부한다(tmp_path: Path):
    """★ D-006: 축소가 아니라 거부. 조용히 깎으면 입력 실수가 통과한다."""
    with pytest.raises(RiskRejected, match="한도를 넘는다"):
        gate(tmp_path, qty="100", limit_price="150")  # 15,000 > 1,000


def test_한도_이내면_통과한다(tmp_path: Path):
    summary = gate(tmp_path, qty="2", limit_price="150")
    assert summary["notional"] == D("300")
    assert summary["exchange"] == "NASDAQ"
    assert summary["is_live"] is False


# ----------------------------------------------------------------------
# 확인 문구
# ----------------------------------------------------------------------
def test_확인_문구에_방향_수량_심볼이_들어간다():
    req = trading.parse_order(body(side="SELL", qty="3", symbol="MSFT"))
    assert req.confirm_phrase() == "SELL 3 MSFT"


def test_확인_문구가_지수표기로_나오지_않는다():
    """`1E+1` 은 사람이 칠 수 없다."""
    req = trading.parse_order(body(qty="10"))
    assert "10" in req.confirm_phrase()
    assert "E+" not in req.confirm_phrase()


@pytest.mark.parametrize(
    "typed",
    [
        "BUY 20 AAPL",  # 수량이 다르다 — 가장 위험한 오타
        "SELL 2 AAPL",  # 방향이 다르다
        "BUY 2 MSFT",  # 심볼이 다르다
        "buy 2 aapl",  # 대소문자 — 대충 친 것을 통과시키지 않는다
        "확인",
    ],
)
async def test_확인_문구가_틀리면_주문이_안_나간다(tmp_path: Path, typed):
    """★ 버튼 오클릭·오타 방어선. 브로커에 도달하지 않아야 한다."""
    broker = SpyBroker()
    with pytest.raises(ConfigError, match="확인 문구"):
        await trading.submit_order(
            body(confirm=typed),
            secrets=secrets(tmp_path),
            max_order_notional_usd=LIMIT,
            resolve_exchange=resolver(),
            broker=broker,
            now=NOW,
        )
    assert broker.submitted == [], "게이트를 통과하지 못했는데 브로커에 도달했다"


async def test_앞뒤_공백은_허용한다(tmp_path: Path):
    """붙여넣기로 딸려온 공백까지 막을 이유는 없다 — 문구 자체는 정확히 쳤다."""
    broker = SpyBroker()
    await trading.submit_order(
        body(confirm="  BUY 2 AAPL  "),
        secrets=secrets(tmp_path),
        max_order_notional_usd=LIMIT,
        resolve_exchange=resolver(),
        broker=broker,
        now=NOW,
    )
    assert len(broker.submitted) == 1


async def test_확인_문구가_없으면_주문이_안_나간다(tmp_path: Path):
    broker = SpyBroker()
    with pytest.raises(ConfigError, match="확인 문구"):
        await trading.submit_order(
            body(),  # confirm 없음
            secrets=secrets(tmp_path),
            max_order_notional_usd=LIMIT,
            resolve_exchange=resolver(),
            broker=broker,
            now=NOW,
        )
    assert broker.submitted == []


# ----------------------------------------------------------------------
# 제출
# ----------------------------------------------------------------------
async def test_게이트를_모두_통과하면_제출된다(tmp_path: Path):
    broker = SpyBroker()
    result = await trading.submit_order(
        body(confirm="BUY 2 AAPL"),
        secrets=secrets(tmp_path),
        max_order_notional_usd=LIMIT,
        resolve_exchange=resolver(),
        broker=broker,
        now=NOW,
    )
    assert len(broker.submitted) == 1
    order = broker.submitted[0]
    assert order.symbol == "AAPL"
    assert order.side is Side.BUY
    assert order.qty == D("2")
    assert order.limit_price == D("150")
    # 모의는 지정가만 지원한다 (KIS_NOTES §12)
    assert order.type is OrderType.LIMIT
    assert result["status"] == "NEW"
    assert result["broker_order_id"] == "01790/0000001234"


async def test_수동_주문은_전략_주문과_구분된다(tmp_path: Path):
    """`manual-` 접두. 나중에 "이건 사람이 낸 주문"임을 알 수 있어야 한다."""
    broker = SpyBroker()
    await trading.submit_order(
        body(confirm="BUY 2 AAPL"),
        secrets=secrets(tmp_path),
        max_order_notional_usd=LIMIT,
        resolve_exchange=resolver(),
        broker=broker,
        now=NOW,
    )
    assert broker.submitted[0].client_order_id.startswith("manual-AAPL-")


@pytest.mark.parametrize(
    ("over", "exc"),
    [
        ({"symbol": "ZZZZ"}, ConfigError),  # 거래소 미등록
        ({"qty": "100"}, RiskRejected),  # 금액 초과
        ({"env": "live"}, ConfigError),  # 환경 불일치
    ],
)
async def test_게이트에_걸리면_브로커에_도달하지_않는다(tmp_path: Path, over, exc):
    """★ 어떤 게이트든 걸리면 네트워크로 나가기 전에 멈춰야 한다."""
    broker = SpyBroker()
    payload = body(**over)
    payload["confirm"] = trading.parse_order(payload).confirm_phrase()
    with pytest.raises(exc):
        await trading.submit_order(
            payload,
            secrets=secrets(tmp_path),
            max_order_notional_usd=LIMIT,
            resolve_exchange=resolver(),
            broker=broker,
            now=NOW,
        )
    assert broker.submitted == []


# ----------------------------------------------------------------------
# 미리보기
# ----------------------------------------------------------------------
def test_미리보기는_주문을_내지_않는다(tmp_path: Path):
    """브로커를 아예 받지 않는다 — 실수로 나갈 경로가 없다."""
    summary = trading.preview_order(
        body(),
        secrets=secrets(tmp_path),
        max_order_notional_usd=LIMIT,
        resolve_exchange=resolver(),
    )
    assert summary["preview"] is True
    assert summary["confirm_phrase"] == "BUY 2 AAPL"


def test_미리보기도_같은_게이트를_통과해야_한다(tmp_path: Path):
    """미리보기에서 초록불인데 전송에서 막히면(혹은 그 반대면) 화면을 믿을 수 없다."""
    with pytest.raises(RiskRejected):
        trading.preview_order(
            body(qty="100"),
            secrets=secrets(tmp_path),
            max_order_notional_usd=LIMIT,
            resolve_exchange=resolver(),
        )
