"""대시보드 수동 주문 — **게이트를 하나도 풀지 않는다.**

전략이 아니라 사람이 내는 주문이다. 그래서 사이징·신호는 없지만, **주문이 나가도
되는지 묻는 검사는 전부 그대로 통과해야 한다.** UI 에서 끌 수 있는 게이트는 없다.

## 순서대로 걸리는 게이트

1. **환경 일치** — 요청의 `env` 가 `.env` 의 `KIS_ENV` 와 다르면 거부.
   paper 로 설정된 시스템에서 live 주문을 낼 수 없다(그 반대도).
2. **실계좌 게이트** — `env=live` 는 `LIVE_TRADING_ENABLED=true` 가 있어야 한다
   (CLAUDE.md 규칙 6). 둘 다 참이어야 실전이다.
3. **킬스위치** — 파일이 있으면 신규 진입 금지. 세션이 멈춰 있어도 수동 주문으로
   뚫고 들어가면 킬스위치의 의미가 없다.
4. **거래소 해석** — `config/exchanges.yaml` 에 없는 심볼은 거부 (④-a).
   기본값 NASDAQ 으로 때우지 않는다.
5. **주문당 최대 금액** — `risk.max_order_notional_usd`. **축소가 아니라 거부**다
   (D-006). 조용히 깎으면 입력 실수가 통과한다.
6. **확인 문구** — 심볼과 수량이 들어간 문구를 정확히 타이핑해야 한다. 버튼
   오클릭으로 주문이 나가지 않게 하는 마지막 방어선이다.
7. **UNKNOWN 차단** — `KISBroker.submit` 이 그 심볼에 UNKNOWN 주문이 있으면
   거부한다(중복 체결 방지, ARCHITECTURE §7). 여기서 따로 풀지 않는다.

## 지정가만 받는다

`OrderType.LIMIT` 으로만 낸다. 모의투자는 `ORD_DVSN=00`(지정가)만 지원하고
(KIS_NOTES §12), 미국 정규장 일반 시장가는 이 시스템이 쓰지 않는다 (§3-6).
지정가를 비우면 거부한다 — "얼마에 살지 모르는 주문"을 만들지 않는다.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import structlog

from qus.config import Secrets
from qus.core.errors import ConfigError, KillSwitchActive, RiskRejected
from qus.core.models import Order, OrderType, Side

log = structlog.get_logger(__name__)

#: 확인 문구 형식. 심볼·수량·방향이 전부 들어가야 오클릭으로 통과할 수 없다.
CONFIRM_TEMPLATE = "{side} {qty} {symbol}"


@dataclass(frozen=True, slots=True)
class OrderRequest:
    """검증을 마친 수동 주문 요청."""

    env: str
    symbol: str
    side: Side
    qty: Decimal
    limit_price: Decimal

    @property
    def notional(self) -> Decimal:
        return self.qty * self.limit_price

    def confirm_phrase(self) -> str:
        """사용자가 타이핑해야 하는 문구."""
        return CONFIRM_TEMPLATE.format(
            side=self.side.value.upper(), qty=_plain(self.qty), symbol=self.symbol
        )


def _plain(value: Decimal) -> str:
    """`10` 을 `10` 으로 (`1E+1` 이 아니라). 확인 문구가 사람이 칠 수 있어야 한다."""
    normalized = value.normalize()
    return f"{normalized:f}"


def parse_order(body: dict[str, Any]) -> OrderRequest:
    """요청 본문 → `OrderRequest`. 형식 오류는 여기서 전부 걸러낸다."""
    env = str(body.get("env", "")).strip().lower()
    if env not in ("paper", "live"):
        raise ConfigError(f"env 는 paper 또는 live 여야 한다: {env!r}")

    symbol = str(body.get("symbol", "")).strip().upper()
    if not symbol:
        raise ConfigError("symbol 은 필수다")

    raw_side = str(body.get("side", "")).strip().upper()
    if raw_side not in ("BUY", "SELL"):
        raise ConfigError(f"side 는 BUY 또는 SELL 이어야 한다: {raw_side!r}")
    side = Side.BUY if raw_side == "BUY" else Side.SELL

    qty = _decimal(body.get("qty"), "qty")
    if qty <= 0:
        raise ConfigError(f"qty 는 0보다 커야 한다: {qty}")
    if qty != qty.to_integral_value():
        raise ConfigError(f"미국 주식은 정수 주식만 주문한다: {qty}")

    limit_price = _decimal(body.get("limit_price"), "limit_price")
    if limit_price <= 0:
        raise ConfigError(
            f"limit_price 는 0보다 커야 한다: {limit_price} "
            "(지정가만 받는다 — 얼마에 살지 모르는 주문을 만들지 않는다)"
        )

    return OrderRequest(env=env, symbol=symbol, side=side, qty=qty, limit_price=limit_price)


def _decimal(raw: object, field: str) -> Decimal:
    """숫자를 `Decimal` 로. **float 를 거치지 않는다** (D-007)."""
    if raw is None or str(raw).strip() == "":
        raise ConfigError(f"{field} 는 필수다")
    try:
        return Decimal(str(raw).strip())
    except InvalidOperation:
        raise ConfigError(f"{field} 가 숫자가 아니다: {raw!r}") from None


# ----------------------------------------------------------------------
# 게이트
# ----------------------------------------------------------------------
def check_gates(
    request: OrderRequest,
    *,
    secrets: Secrets,
    max_order_notional_usd: Decimal,
    resolve_exchange: Any,  # noqa: ANN401 - Callable[[str], UsExchange]
) -> dict[str, Any]:
    """주문 전 게이트를 전부 확인한다. 통과하면 요약 dict, 아니면 예외.

    **`submit_order` 가 부르지만 `preview_order` 도 같은 것을 부른다.** 미리보기와
    실제 전송이 다른 검사를 하면, 미리보기에서 초록불을 보고 전송에서 막히거나
    (짜증) 그 반대(위험)가 된다.
    """
    # 1. 환경 일치
    if request.env != secrets.kis_env:
        raise ConfigError(
            f"환경이 다르다: 요청 {request.env!r} vs .env 의 KIS_ENV={secrets.kis_env!r}. "
            "환경 전환은 .env 로만 한다 (KIS_NOTES §8)"
        )

    # 2. 실계좌 게이트 (CLAUDE.md 규칙 6)
    if request.env == "live" and not secrets.live_trading_enabled:
        raise ConfigError(
            "실계좌 주문이 막혀 있다: LIVE_TRADING_ENABLED=false. .env 에서 명시적으로 켜야 한다"
        )

    # 3. 킬스위치 — 전략 경로와 **같은 예외**를 쓴다. 거부 사유가 한 이름으로 모여야
    #    로그에서 "무엇이 막았나"를 셀 수 있다 (D-006).
    kill = Path(secrets.kill_switch_file)
    if kill.exists():
        raise KillSwitchActive(
            f"킬스위치가 켜져 있다 ({kill}). 신규 진입 금지 — 수동 주문도 예외가 아니다"
        )

    # 4. 거래소 해석 (④-a) — 없는 심볼이면 ConfigError 가 올라온다
    exchange = resolve_exchange(request.symbol)

    # 5. 주문당 최대 금액 (D-006: 축소가 아니라 거부).
    #    rule 이름을 전략 경로의 리스크 규칙과 똑같이 맞춘다.
    if request.notional > max_order_notional_usd:
        raise RiskRejected(
            "max_order_notional_usd",
            f"주문 금액이 한도를 넘는다: ${request.notional} > ${max_order_notional_usd} "
            f"({_plain(request.qty)}주 x ${request.limit_price}). "
            "축소하지 않고 거부한다 — 사이징 실수가 조용히 통과하면 안 된다",
        )

    return {
        "env": request.env,
        "symbol": request.symbol,
        "side": request.side.value,
        "qty": request.qty,
        "limit_price": request.limit_price,
        "notional": request.notional,
        "exchange": exchange.value,
        "max_order_notional_usd": max_order_notional_usd,
        "is_live": request.env == "live" and secrets.live_trading_enabled,
        "confirm_phrase": request.confirm_phrase(),
    }


def preview_order(
    body: dict[str, Any],
    *,
    secrets: Secrets,
    max_order_notional_usd: Decimal,
    resolve_exchange: Any,  # noqa: ANN401
) -> dict[str, Any]:
    """**주문을 내지 않고** 게이트만 통과시켜 본다.

    화면이 "이 주문이 이렇게 나갑니다"를 보여주고 확인 문구를 안내하기 위한 것이다.
    브로커를 만들지도, 네트워크를 쓰지도 않는다.
    """
    request = parse_order(body)
    summary = check_gates(
        request,
        secrets=secrets,
        max_order_notional_usd=max_order_notional_usd,
        resolve_exchange=resolve_exchange,
    )
    summary["preview"] = True
    return summary


async def submit_order(
    body: dict[str, Any],
    *,
    secrets: Secrets,
    max_order_notional_usd: Decimal,
    resolve_exchange: Any,  # noqa: ANN401
    broker: Any,  # noqa: ANN401 - BrokerPort 를 만족하는 실브로커
    now: datetime | None = None,
) -> dict[str, Any]:
    """게이트를 전부 통과한 뒤 **실제로** 주문을 제출한다.

    `client_order_id` 는 시각 기반으로 만든다. 전략 주문(`{symbol}-{bar_ts}-{seq}`)과
    형식이 달라야 나중에 "이건 사람이 낸 주문"임을 구분할 수 있다.
    """
    request = parse_order(body)
    summary = check_gates(
        request,
        secrets=secrets,
        max_order_notional_usd=max_order_notional_usd,
        resolve_exchange=resolve_exchange,
    )

    # 6. 확인 문구 — 마지막 방어선
    typed = str(body.get("confirm", "")).strip()
    expected = request.confirm_phrase()
    if typed != expected:
        raise ConfigError(f"확인 문구가 다르다. 정확히 입력할 것: {expected!r} (입력값 {typed!r})")

    moment = now or datetime.now(UTC)
    order = Order(
        client_order_id=f"manual-{request.symbol}-{moment.strftime('%Y%m%dT%H%M%S%f')}",
        symbol=request.symbol,
        side=request.side,
        qty=request.qty,
        type=OrderType.LIMIT,
        created_at=moment,
        limit_price=request.limit_price,
    )

    log.warning(
        "manual order submitting",
        env=request.env,
        symbol=request.symbol,
        side=request.side.value,
        qty=str(request.qty),
        limit_price=str(request.limit_price),
        notional=str(request.notional),
        client_order_id=order.client_order_id,
        is_live=summary["is_live"],
    )

    # 7. UNKNOWN 차단은 broker.submit 안에서 걸린다 (ARCHITECTURE §7)
    submitted = await broker.submit(order)

    log.warning(
        "manual order submitted",
        client_order_id=submitted.client_order_id,
        broker_order_id=submitted.broker_order_id,
        status=submitted.status.value,
    )
    summary["preview"] = False
    summary["client_order_id"] = submitted.client_order_id
    summary["broker_order_id"] = submitted.broker_order_id
    summary["status"] = submitted.status.value
    return summary
