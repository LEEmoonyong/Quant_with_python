"""계좌 탭 — 예수금·보유종목·수익률 (`service.account`).

**브로커는 가짜다.** 네트워크·실주문 없음.

가장 중요한 검증은 숫자 계산이 아니라 **어느 계좌를 보고 있는가**다:
`.env` 의 `KIS_ENV` 와 다른 탭에서는 조회 자체를 하지 않는다. 하면 모의 잔고가
실전 화면에 찍힌다.
"""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from qus.adapters.kis import codec
from qus.adapters.store.sqlite_state import SqliteStateStore
from qus.core.errors import ConfigError
from qus.web import service

D = Decimal
NOW = datetime(2026, 7, 24, 18, 0, tzinfo=UTC)


# ----------------------------------------------------------------------
# 가짜 브로커 — KISBroker 의 읽기 전용 표면만 흉내 낸다
# ----------------------------------------------------------------------
class FakeBroker:
    def __init__(
        self,
        rows: list[codec.BalanceRow] | None = None,
        cash: list[codec.CurrencyCash] | None = None,
    ) -> None:
        self._rows = rows or []
        self._cash = cash or []
        self.calls: list[str] = []

    async def balance_detail(self) -> list[codec.BalanceRow]:
        self.calls.append("balance_detail")
        return list(self._rows)

    async def cash_detail(self) -> list[codec.CurrencyCash]:
        self.calls.append("cash_detail")
        return list(self._cash)


class BoomBroker:
    async def balance_detail(self) -> list[codec.BalanceRow]:
        raise RuntimeError("KIS down")

    async def cash_detail(self) -> list[codec.CurrencyCash]:
        raise RuntimeError("KIS down")


def row(
    symbol: str,
    *,
    qty: str = "10",
    avg: str = "100",
    last: str = "120",
    evaluated: str = "1200",
    pnl: str = "200",
    pct: str = "20.00",
) -> codec.BalanceRow:
    return codec.BalanceRow(
        symbol=symbol,
        name=f"{symbol}사",
        qty=D(qty),
        sellable_qty=D(qty),
        avg_price=D(avg),
        last_price=D(last),
        eval_amount=D(evaluated),
        pnl_amount=D(pnl),
        pnl_pct=D(pct),
        currency="USD",
        exchange="NASD",
        as_of=NOW,
    )


def usd(deposit: str = "5000", available: str = "4800") -> codec.CurrencyCash:
    return codec.CurrencyCash(
        currency="USD",
        deposit=D(deposit),
        available=D(available),
        withdrawable=D("4000"),
        exchange_rate=D("1469.40"),
    )


def snapshot(tmp_path: Path, positions: dict[str, str]) -> str:
    """엔진 스냅샷을 심어 둔다 (대조 대상)."""
    path = str(tmp_path / "state.sqlite")
    store = SqliteStateStore(path)
    try:
        store.save_snapshot(
            "live_engine",
            {
                "cash_usd": D("100000"),
                "realized_pnl": D("0"),
                "positions": {
                    s: {"qty": D(q), "avg_price": D("100"), "opened_at": NOW}
                    for s, q in positions.items()
                },
            },
        )
    finally:
        store.close()
    return path


# ======================================================================
# ★ 어느 계좌를 보고 있는가 ★
# ======================================================================
async def test_환경이_다르면_조회조차_하지_않는다(tmp_path: Path):
    """★ 핵심 ★ paper 로 설정된 시스템의 실전 탭에서 조회하면 모의 잔고가
    '실전투자' 제목 아래 찍힌다. 그러느니 아무것도 안 보여주는 게 낫다."""
    broker = FakeBroker([row("AAPL")], [usd()])

    result = await service.account(
        broker, requested_env="live", kis_env="paper", state_path=tmp_path / "none.sqlite"
    )

    assert result["available"] is False
    assert "paper" in result["reason"]
    assert broker.calls == [], "네트워크를 타면 안 된다"
    assert result["positions"] == []
    assert result["cash"] == []


async def test_환경이_같으면_조회한다(tmp_path: Path):
    broker = FakeBroker([row("AAPL")], [usd()])

    result = await service.account(
        broker, requested_env="paper", kis_env="paper", state_path=tmp_path / "none.sqlite"
    )

    assert result["available"] is True
    assert set(broker.calls) == {"balance_detail", "cash_detail"}


# ======================================================================
# 예수금
# ======================================================================
async def test_예수금과_사용가능을_따로_보여준다(tmp_path: Path):
    """★ 이 둘이 갈리는 순간(미결제 매수)이 사람이 가장 헷갈리는 지점이다."""
    broker = FakeBroker([], [usd(deposit="5000", available="3200")])

    result = await service.account(
        broker, requested_env="paper", kis_env="paper", state_path=tmp_path / "none.sqlite"
    )

    cash = result["cash"][0]
    assert cash["currency"] == "USD"
    assert cash["deposit"] == D("5000")
    assert cash["available"] == D("3200")
    assert cash["withdrawable"] == D("4000")
    assert cash["exchange_rate"] == D("1469.40")


def _zero(currency: str) -> codec.CurrencyCash:
    return codec.CurrencyCash(
        currency=currency,
        deposit=D(0),
        available=D(0),
        withdrawable=D(0),
        exchange_rate=D("216.07"),
    )


async def test_잔액이_0인_다른_통화는_숨긴다(tmp_path: Path):
    """실측: KIS 모의는 CNY·HKD·JPY·VND 를 전부 0 으로 채워 보낸다 (2026-07-27).

    미국 주식 전용 시스템에서 0 인 통화 네 줄은 USD 를 찾기 어렵게만 만든다.
    """
    broker = FakeBroker([], [_zero("CNY"), _zero("HKD"), usd(), _zero("VND")])

    result = await service.account(
        broker, requested_env="paper", kis_env="paper", state_path=tmp_path / "none.sqlite"
    )

    assert [c["currency"] for c in result["cash"]] == ["USD"]


async def test_USD_는_0이어도_보여준다(tmp_path: Path):
    """★ 이 계좌는 원화 통합증거금이라 외화예수금이 0 이다 (실측, KIS_NOTES §5).

    0 이라고 숨기면 "왜 예수금 칸이 없지"가 되고, 그 상태가 정상인지 고장인지
    알 수 없다.
    """
    broker = FakeBroker([], [_zero("USD"), _zero("JPY")])

    result = await service.account(
        broker, requested_env="paper", kis_env="paper", state_path=tmp_path / "none.sqlite"
    )

    assert [c["currency"] for c in result["cash"]] == ["USD"]


async def test_잔액이_있는_통화는_숨기지_않는다(tmp_path: Path):
    """0 이 아니면 실제 돈이다. 미국 전용이라는 이유로 지우면 그 돈이 안 보인다."""
    jpy = codec.CurrencyCash(
        currency="JPY",
        deposit=D("120000"),
        available=D(0),
        withdrawable=D(0),
        exchange_rate=D("8.95"),
    )
    broker = FakeBroker([], [jpy, usd(), _zero("VND")])

    result = await service.account(
        broker, requested_env="paper", kis_env="paper", state_path=tmp_path / "none.sqlite"
    )

    assert sorted(c["currency"] for c in result["cash"]) == ["JPY", "USD"]


# ======================================================================
# 종목별 수익률
# ======================================================================
async def test_종목별_수익률은_KIS_값_그대로다(tmp_path: Path):
    """우리가 다시 계산하면 환율·수수료 처리가 달라 계좌 화면과 어긋난다."""
    broker = FakeBroker([row("AAPL", pct="32.89", pnl="495.00")], [usd()])

    result = await service.account(
        broker, requested_env="paper", kis_env="paper", state_path=tmp_path / "none.sqlite"
    )

    pos = result["positions"][0]
    assert pos["symbol"] == "AAPL"
    assert pos["name"] == "AAPL사"
    assert pos["pnl_pct"] == D("32.89")
    assert pos["pnl_amount"] == D("495.00")
    assert pos["last_price"] == D("120")
    assert pos["eval_amount"] == D("1200")


async def test_총계는_통화별로_합산한다(tmp_path: Path):
    broker = FakeBroker(
        [
            row("AAPL", qty="10", avg="100", evaluated="1200", pnl="200"),
            row("MSFT", qty="5", avg="200", evaluated="900", pnl="-100"),
        ],
        [usd()],
    )

    result = await service.account(
        broker, requested_env="paper", kis_env="paper", state_path=tmp_path / "none.sqlite"
    )

    total = result["totals"][0]
    assert total["currency"] == "USD"
    assert total["eval_amount"] == D("2100")
    assert total["pnl_amount"] == D("100")
    # 매입금액 = 10*100 + 5*200 = 2000 → 100/2000 = 5%
    assert total["cost_amount"] == D("2000")
    assert total["pnl_pct"] == D("5.00")


async def test_총수익률은_소수점_두자리로_자른다(tmp_path: Path):
    """실측으로 `1.423722780438760280516820393` 이 나왔다 (2026-07-27).

    KIS 가 주는 종목별 수익률이 두 자리이므로 합계도 같은 자리로 맞춘다 —
    한 화면에서 자릿수가 다르면 어느 쪽이 계산값인지 헷갈린다.
    """
    broker = FakeBroker(
        [row("GOOGL", qty="1", avg="320.13", evaluated="324.70", pnl="4.57")], [usd()]
    )

    result = await service.account(
        broker, requested_env="paper", kis_env="paper", state_path=tmp_path / "none.sqlite"
    )

    assert result["totals"][0]["pnl_pct"] == D("1.43")


async def test_보유가_없으면_총계도_비어_있다(tmp_path: Path):
    broker = FakeBroker([], [usd()])

    result = await service.account(
        broker, requested_env="paper", kis_env="paper", state_path=tmp_path / "none.sqlite"
    )

    assert result["positions"] == []
    assert result["totals"] == []


async def test_매입금액이_0이면_총수익률을_계산하지_않는다(tmp_path: Path):
    """0 으로 나누지 않는다. 모르는 값을 0% 로 찍으면 손실을 못 본다."""
    broker = FakeBroker([row("AAPL", qty="10", avg="0", evaluated="0", pnl="0")], [usd()])

    result = await service.account(
        broker, requested_env="paper", kis_env="paper", state_path=tmp_path / "none.sqlite"
    )

    assert result["totals"][0]["pnl_pct"] is None


# ======================================================================
# 엔진 스냅샷과의 대조 — 화면이 곧 reconcile 이다
# ======================================================================
async def test_수량이_같으면_일치로_본다(tmp_path: Path):
    broker = FakeBroker([row("AAPL", qty="10")], [usd()])
    path = snapshot(tmp_path, {"AAPL": "10"})

    result = await service.account(broker, requested_env="paper", kis_env="paper", state_path=path)

    assert result["engine"]["snapshot"] is True
    assert result["engine"]["matches"] is True
    assert result["engine"]["diff"] == []


async def test_수량이_다르면_어느_종목인지_알려준다(tmp_path: Path):
    """★ 불일치는 있을 수 있다(결제 시차). 있다는 사실이 안 보이는 것이 문제다."""
    broker = FakeBroker([row("AAPL", qty="10"), row("MSFT", qty="3")], [usd()])
    path = snapshot(tmp_path, {"AAPL": "7"})

    result = await service.account(broker, requested_env="paper", kis_env="paper", state_path=path)

    assert result["engine"]["matches"] is False
    diff = {d["symbol"]: d for d in result["engine"]["diff"]}
    assert diff["AAPL"]["broker_qty"] == D("10")
    assert diff["AAPL"]["engine_qty"] == D("7")
    assert diff["MSFT"]["engine_qty"] == D("0")


async def test_조회하지_않았으면_일치라고_말하지_않는다(tmp_path: Path):
    """★ 실측 버그 ★ 실전 탭(조회 안 함)에서 "엔진 = 증권사 잔고 일치"가 찍혔다.

    스냅샷에 보유가 없고 브로커 잔고도 빈 리스트라 공허하게 참이 된 것이다.
    비교한 적이 없으면 판정도 없어야 한다 — 없는 근거로 안심시키면 안 된다.
    """
    broker = FakeBroker([row("AAPL")], [usd()])
    path = snapshot(tmp_path, {})

    result = await service.account(broker, requested_env="live", kis_env="paper", state_path=path)

    assert result["available"] is False
    assert result["engine"]["snapshot"] is True
    assert result["engine"]["matches"] is None, "조회하지 않았는데 일치를 단언했다"
    assert result["engine"]["cash_usd"] == D("100000")


async def test_조회가_실패해도_일치라고_말하지_않는다(tmp_path: Path):
    path = snapshot(tmp_path, {})

    result = await service.account(
        BoomBroker(), requested_env="paper", kis_env="paper", state_path=path
    )

    assert result["engine"]["matches"] is None


async def test_스냅샷이_없으면_불일치가_아니다(tmp_path: Path):
    """아직 세션을 한 번도 안 돌린 상태다. 그걸 경고로 띄우면 늑대소년이 된다."""
    broker = FakeBroker([row("AAPL")], [usd()])

    result = await service.account(
        broker, requested_env="paper", kis_env="paper", state_path=tmp_path / "none.sqlite"
    )

    assert result["engine"]["snapshot"] is False
    assert result["engine"]["matches"] is None


# ======================================================================
# 실패해도 화면이 죽지 않는다
# ======================================================================
async def test_조회가_실패하면_이유를_담아_돌려준다(tmp_path: Path):
    """계좌 조회 실패로 탭 전체가 비면 게이트·그룹까지 안 보인다."""
    result = await service.account(
        BoomBroker(), requested_env="paper", kis_env="paper", state_path=tmp_path / "n.sqlite"
    )

    assert result["available"] is False
    assert "KIS down" in result["reason"]
    assert result["positions"] == []


async def test_직렬화되면_Decimal_이_문자열로_남는다(tmp_path: Path):
    """돈이 float 가 되면 화면에 부동소수 오차가 찍힌다 (D-007)."""
    broker = FakeBroker([row("AAPL", pct="32.89")], [usd(deposit="5000.05")])

    result = await service.account(
        broker, requested_env="paper", kis_env="paper", state_path=tmp_path / "n.sqlite"
    )
    blob = service.to_json(result).decode()

    assert '"5000.05"' in blob
    assert '"32.89"' in blob


@pytest.mark.parametrize("env", ["", "nope", "PAPER "])
async def test_알_수_없는_환경은_거부한다(env: str, tmp_path: Path):
    broker = FakeBroker([row("AAPL")], [usd()])
    with pytest.raises(ConfigError):
        await service.account(
            broker, requested_env=env, kis_env="paper", state_path=tmp_path / "n.sqlite"
        )
    assert broker.calls == []


# ======================================================================
# 주문가능금액 — ★ 예수금이 0 이어도 살 수 있다 ★
# ======================================================================
def orderable(amount: str = "99335.56") -> codec.OrderableCash:
    return codec.OrderableCash(
        amount=D(amount),
        currency="USD",
        max_qty=D("491"),
        exchange_rate=D("1465.4"),
        reference_symbol="AAPL",
        reference_price=D("100"),
    )


class CashBroker(FakeBroker):
    """주문가능금액까지 답하는 브로커."""

    def __init__(self, *args, orderable_result=None, **kw) -> None:  # noqa: ANN002, ANN003
        super().__init__(*args, **kw)
        self._orderable = orderable_result if orderable_result is not None else orderable()

    async def orderable(self, *, symbol: str, price):  # noqa: ANN001, ANN202
        self.calls.append(f"orderable:{symbol}")
        if isinstance(self._orderable, Exception):
            raise self._orderable
        return self._orderable


async def test_예수금이_0이어도_주문가능금액을_보여준다(tmp_path: Path):
    """★ 실측 ★ 이 계좌는 외화예수금 0 인데 실제로는 $99,335.56 을 살 수 있다.

    예수금만 보여주면 "잔고가 0"으로 읽힌다 — 실제로 그렇게 보고됐다.
    """
    broker = CashBroker([], [_zero("USD")])

    result = await service.account(
        broker, requested_env="paper", kis_env="paper", state_path=tmp_path / "n.sqlite"
    )

    assert result["cash"][0]["deposit"] == D(0)
    assert result["orderable"]["amount"] == D("99335.56")
    assert result["orderable"]["currency"] == "USD"


async def test_주문가능금액_조회가_실패해도_나머지는_보인다(tmp_path: Path):
    """이 조회 하나 때문에 예수금·보유종목까지 사라지면 안 된다."""
    broker = CashBroker([row("AAPL")], [usd()], orderable_result=RuntimeError("psamount 없음"))

    result = await service.account(
        broker, requested_env="paper", kis_env="paper", state_path=tmp_path / "n.sqlite"
    )

    assert result["available"] is True
    assert result["orderable"] is None
    assert result["positions"][0]["symbol"] == "AAPL"
    assert result["cash"][0]["deposit"] == D("5000")


async def test_주문가능금액을_모르는_브로커여도_죽지_않는다(tmp_path: Path):
    """`orderable` 이 없는 가짜/구버전 브로커에도 화면이 떠야 한다."""
    result = await service.account(
        FakeBroker([row("AAPL")], [usd()]),
        requested_env="paper",
        kis_env="paper",
        state_path=tmp_path / "n.sqlite",
    )

    assert result["available"] is True
    assert result["orderable"] is None


async def test_환경이_다르면_주문가능금액도_묻지_않는다(tmp_path: Path):
    broker = CashBroker([row("AAPL")], [usd()])

    result = await service.account(
        broker, requested_env="live", kis_env="paper", state_path=tmp_path / "n.sqlite"
    )

    assert result["orderable"] is None
    assert broker.calls == []
