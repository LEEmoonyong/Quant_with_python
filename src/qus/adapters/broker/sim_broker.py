"""[막아둠] 백테스트용 시뮬 브로커.

## 왜 막았나

전략 탐색·검증은 **자바 프로그램**이 한다. 파이썬은 자바에서 고른 전략을
그대로 집행하는 쪽만 맡는다. 백테스트가 양쪽에 있으면 체결 모델이 갈리고,
그러면 "자바에서 본 것"과 "파이썬이 실행하는 것"이 달라진다 — 이 워크플로가
막으려던 바로 그 상황이다.

검증 결과는 자바에서 가져온다 (`/api/presets/import-backtest`). 그룹 게이트 4
("검증된 프리셋만 자동매매에 넣을 수 있다")는 **그대로 살아 있고**, 이제 그
검증 기록을 자바가 채운다.

## 지우지 않은 이유

되돌릴 수 있어야 한다. 아래 원본을 그대로 두고 주석만 걷어내면 복구된다.

실전 주문은 `src/qus/adapters/broker/kis_broker.py` 가 낸다. 테스트용
거래소 역할은 `tests/fakes/replay_broker.py` 가 대신한다.
"""
# 주석 접두사 때문에 몇 줄이 길이 제한을 넘는다. 살아 있는 코드가 없는
# 파일이므로 파일 단위로 면제한다 — 되살릴 때 이 두 줄을 지우면 된다.
# ruff: noqa: E501

# ====================================================================
# 아래는 원본이다. 주석만 걷어내면 그대로 복구된다.
# ====================================================================
# """`BrokerPort` 의 시뮬레이터 구현 — 백테스트 체결 모델 (ARCHITECTURE §9).
#
# **백테스트 신뢰도는 전부 이 파일에 달려 있다.** 여기서 낙관적인 가정을 하나
# 넣으면 성적표 전체가 거짓말이 된다. 그래서 다섯 가지 규칙을 그대로 구현한다.
#
# 1. **봉 t 마감에 난 신호는 봉 t+1 시가로 체결된다** (look-ahead 차단).
# 2. **슬리피지**: `max(기본 bp, spread/2)`. 기본값은 일봉 5bp / 분봉 10bp.
# 3. **수수료**: `commission_bps` + 매도 시 SEC fee + FINRA TAF. 전부 주입받는다.
# 4. **부분체결**: 한 봉에서 그 봉 거래량의 1% 까지만 체결된다.
# 5. **갭**: 지정가를 갭으로 지나쳤으면 시가 기준으로 체결된다.
#
# ## look-ahead 를 "조심해서" 막지 않는다 — 구조로 막는다
#
# 주문마다 **제출 시점의 심볼별 봉 일련번호**를 박아 두고, 체결은 그 번호보다
# **큰** 번호의 봉에서만 일어난다. 엔진이 `on_bar(t)` 를 준 뒤 전략 신호를 받아
# `submit()` 하면 그 주문의 번호는 t 이고, 봉 t 는 이미 지나갔으므로 어떤
# 경로로도 봉 t 의 가격에 닿을 수 없다. 호출 순서를 잘 지키는 규율이 아니라
# 자료구조가 막는다.
#
# 일련번호를 심볼별로 두는 이유: 다른 심볼의 봉이 흘렀다고 해서 내 주문이
# 체결 자격을 얻으면, 멀티심볼 백테스트에서 조용히 한 봉 앞서 체결된다.
#
# ## 난수를 쓰지 않는다
#
# 체결량·체결가·수수료 계산에 난수가 없다. 순회는 전부 리스트(제출 순서)이고
# `set`/`dict` 순회에 의존하는 곳이 없다. 같은 입력이면 같은 체결이 나온다.
# 그래서 시드 주입도 필요 없다. 나중에 무작위 체결지연 같은 것을 넣게 되면
# 그때 시드를 생성자로 받아야 한다.
#
# ## 이 시뮬레이터가 **하지 않는** 것
#
# - 증거금·매수여력 검사를 하지 않는다. 현금이 모자라도 체결시킨다. 주문 크기를
#   거르는 것은 사이징·리스크 계층의 책임이고(SPEC §5), 여기서 또 걸러버리면
#   리스크 버그가 조용히 감춰진다.
# - 호가창을 모른다. 스프레드는 주입된 `spread_bps_fn` 이 알려줄 때만 반영된다.
# """
#
# from __future__ import annotations
#
# from collections.abc import Awaitable, Callable, Mapping
# from dataclasses import dataclass, field
# from datetime import datetime
# from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
# from typing import Any
#
# import structlog
#
# from qus.core.errors import ConfigError, EngineError, OrderRejected, ValidationError
# from qus.core.models import (
#     Bar,
#     Fill,
#     Order,
#     OrderStatus,
#     OrderType,
#     Position,
#     Side,
#     Timeframe,
# )
# from qus.core.portfolio import Portfolio
#
# log = structlog.get_logger(__name__)
#
# _ZERO = Decimal(0)
# _ONE_SHARE = Decimal(1)
# _CENT = Decimal("0.01")
# _BPS = Decimal(10_000)
#
# #: 미국 주식 최소 호가 단위(1센트). 체결가를 여기에 맞춰 반올림한다.
# TICK = _CENT
#
# #: 한 봉에서 소화할 수 있는 거래량 비율. ARCHITECTURE §9 의 1% (기본값).
# DEFAULT_PARTICIPATION_RATE = Decimal("0.01")
#
# DEFAULT_CASH_USD = Decimal("100000")
#
#
# @dataclass(frozen=True, slots=True)
# class SimCosts:
#     """체결 비용 파라미터. **하드코딩하지 않고 설정에서 주입받는다.**
#
#     실제 값은 `config/settings.yaml` 의 `costs` 섹션에 있다(KIS 미국주식 온라인
#     25bp). 비용을 낙관적으로 잡으면 분봉 전략이 전부 흑자로 보이므로, 기본값을
#     두지 않고 전부 명시적으로 받는다.
#
#     단위는 전부 bp(=0.01%)이며 `taf_per_share_usd` 만 주당 달러다.
#     """
#
#     commission_bps: Decimal
#     min_commission_usd: Decimal
#     sec_fee_bps: Decimal
#     """매도 시에만 붙는 SEC Fee. 매수에는 없다."""
#     taf_per_share_usd: Decimal
#     """매도 시에만 붙는 FINRA TAF. 금액이 아니라 **주당** 정액이다."""
#     slippage_bps_daily: Decimal
#     slippage_bps_intraday: Decimal
#
#     @classmethod
#     def from_settings(cls, settings: Mapping[str, Any]) -> SimCosts:
#         """`config/settings.yaml` 의 `costs` 섹션을 읽는다.
#
#         `Any` 를 쓰는 이유: YAML 값의 타입은 키마다 다르고 변환은 여기서 한다.
#
#         `Decimal(str(...))` 을 거치는 이유: YAML 이 0.000166 을 float 로 읽으므로
#         바로 `Decimal()` 에 넣으면 이진 부동소수 오차가 수수료에 들어온다 (D-007).
#         """
#         section = settings.get("costs")
#         if not isinstance(section, dict):
#             raise ConfigError("설정에 costs 섹션이 없다")
#
#         def get(key: str) -> Decimal:
#             if key not in section:
#                 raise ConfigError(f"costs.{key} 가 설정에 없다")
#             return Decimal(str(section[key]))
#
#         return cls(
#             commission_bps=get("commission_bps"),
#             min_commission_usd=get("min_commission_usd"),
#             sec_fee_bps=get("sec_fee_bps"),
#             taf_per_share_usd=get("taf_per_share_usd"),
#             slippage_bps_daily=get("slippage_bps_daily"),
#             slippage_bps_intraday=get("slippage_bps_intraday"),
#         )
#
#     def base_slippage_bps(self, tf: Timeframe) -> Decimal:
#         """타임프레임별 슬리피지 하한. 분봉이 더 크다 (ARCHITECTURE §9)."""
#         return self.slippage_bps_intraday if tf.is_intraday() else self.slippage_bps_daily
#
#     def fee(self, side: Side, qty: Decimal, price: Decimal) -> Decimal:
#         """체결 한 건의 수수료. 반환은 센트 단위로 반올림된 `Decimal` 이다.
#
#         매수: `대금 × commission_bps` (최소 수수료 하한 적용)
#         매도: 위 + `대금 × sec_fee_bps` + `수량 × taf_per_share_usd`
#
#         센트로 깎는 시점을 **합계 후 한 번**으로 둔다. 항목별로 깎으면 실제
#         증권사 청구서와도 다르고, 부분체결 횟수에 따라 총비용이 달라진다.
#         """
#         notional = qty * price
#         commission = notional * self.commission_bps / _BPS
#         if commission < self.min_commission_usd:
#             commission = self.min_commission_usd
#
#         total = commission
#         if side is Side.SELL:
#             total += notional * self.sec_fee_bps / _BPS
#             total += qty * self.taf_per_share_usd
#         return total.quantize(_CENT, rounding=ROUND_HALF_UP)
#
#
# @dataclass(slots=True)
# class _Pending:
#     """미체결 주문 + look-ahead 차단용 봉 일련번호.
#
#     `arrival_seq` 는 **제출 시점에 이미 처리된** 그 심볼의 마지막 봉 번호다.
#     체결은 `arrival_seq` 보다 큰 번호의 봉에서만 허용된다.
#     """
#
#     order: Order
#     arrival_seq: int
#
#
# @dataclass(slots=True)
# class SimBroker:
#     """백테스트용 브로커. `BrokerPort` 를 만족한다.
#
#     `BrokerPort` 가 async 인 것에 맞춰 시뮬레이터도 async 다. 동기로 만들면
#     백테스트와 라이브의 호출 형태가 갈라지고, Phase 3 의 대칭성 테스트
#     (같은 전략 코드가 양쪽에서 같은 주문을 내는지)를 쓸 수 없게 된다.
#     """
#
#     costs: SimCosts
#     cash_usd: Decimal = DEFAULT_CASH_USD
#     participation_rate: Decimal = DEFAULT_PARTICIPATION_RATE
#     spread_bps_fn: Callable[[Bar], Decimal] | None = None
#     """봉 시점의 호가 스프레드(bp). 없으면 스프레드를 0 으로 보고 하한만 쓴다."""
#
#     portfolio: Portfolio = field(init=False)
#     _orders: dict[str, Order] = field(init=False, default_factory=dict)
#     _pending: list[_Pending] = field(init=False, default_factory=list)
#     _bar_seq: dict[str, int] = field(init=False, default_factory=dict)
#     _last_ts: dict[str, datetime] = field(init=False, default_factory=dict)
#     _fill_handlers: list[Callable[[Fill], Awaitable[None]]] = field(
#         init=False, default_factory=list
#     )
#     _next_broker_id: int = field(init=False, default=1)
#
#     def __post_init__(self) -> None:
#         for name in ("cash_usd", "participation_rate"):
#             value = getattr(self, name)
#             if not isinstance(value, Decimal):
#                 raise ValidationError(f"{name} 은 Decimal 이어야 한다: {value!r}")
#         if self.participation_rate <= 0:
#             raise ValidationError(
#                 f"participation_rate 는 0보다 커야 한다: {self.participation_rate}"
#             )
#         self.portfolio = Portfolio(cash_usd=self.cash_usd)
#
#     # ------------------------------------------------------------------
#     # BrokerPort
#     # ------------------------------------------------------------------
#     async def submit(self, order: Order) -> Order:
#         """주문 접수. 체결은 **다음 봉부터** 검토된다.
#
#         같은 `client_order_id` 가 다시 오면 기존 주문을 그대로 돌려준다.
#         멱등키의 존재 이유가 그것이고, 실전 브로커도 그렇게 동작해야 한다 (SPEC N2).
#         """
#         existing = self._orders.get(order.client_order_id)
#         if existing is not None:
#             log.info(
#                 "sim_broker.duplicate_submit_ignored",
#                 client_order_id=order.client_order_id,
#                 status=existing.status,
#             )
#             return existing
#
#         if order.side is Side.SELL:
#             held = self._held_qty(order.symbol)
#             if order.qty > held:
#                 # 공매도는 범위 밖이다 (SPEC §2). 축소가 아니라 거부한다 —
#                 # 조용히 깎으면 사이징 버그가 그대로 통과한다 (D-006 의 논리).
#                 order.status = OrderStatus.REJECTED
#                 self._orders[order.client_order_id] = order
#                 raise OrderRejected(
#                     f"보유 수량보다 많이 매도할 수 없다: {order.symbol} "
#                     f"주문 {order.qty} > 보유 {held}"
#                 )
#
#         order.status = OrderStatus.NEW
#         order.broker_order_id = f"SIM-{self._next_broker_id:08d}"
#         self._next_broker_id += 1
#         self._orders[order.client_order_id] = order
#         self._pending.append(_Pending(order=order, arrival_seq=self._bar_seq.get(order.symbol, -1)))
#         log.info(
#             "sim_broker.order_accepted",
#             client_order_id=order.client_order_id,
#             symbol=order.symbol,
#             side=order.side,
#             qty=str(order.qty),
#             type=order.type,
#             limit_price=str(order.limit_price) if order.limit_price is not None else None,
#         )
#         return order
#
#     async def cancel(self, client_order_id: str) -> None:
#         order = self._orders.get(client_order_id)
#         if order is None:
#             raise OrderRejected(f"모르는 주문을 취소할 수 없다: {client_order_id}")
#         if order.status.is_terminal():
#             log.info(
#                 "sim_broker.cancel_ignored_terminal",
#                 client_order_id=client_order_id,
#                 status=order.status,
#             )
#             return
#         order.status = OrderStatus.CANCELED
#         self._drop_pending(client_order_id)
#         log.info("sim_broker.order_canceled", client_order_id=client_order_id)
#
#     async def get_order(self, client_order_id: str) -> Order:
#         order = self._orders.get(client_order_id)
#         if order is None:
#             raise OrderRejected(f"모르는 주문이다: {client_order_id}")
#         return order
#
#     async def open_orders(self) -> list[Order]:
#         """미체결 주문. **제출 순서**로 돌려준다(결정성)."""
#         return [p.order for p in self._pending if p.order.status.is_open()]
#
#     async def positions(self) -> list[Position]:
#         """보유 포지션. 심볼 오름차순으로 돌려준다(결정성)."""
#         return [self.portfolio.positions[s] for s in sorted(self.portfolio.positions)]
#
#     async def cash(self) -> dict[str, Decimal]:
#         """통화별 현금. 시뮬레이터는 USD 만 다룬다(자동 환전은 비목표, SPEC §2)."""
#         return {"USD": self.portfolio.cash_usd}
#
#     def on_fill(self, handler: Callable[[Fill], Awaitable[None]]) -> None:
#         self._fill_handlers.append(handler)
#
#     # ------------------------------------------------------------------
#     # 시뮬레이터 전용
#     # ------------------------------------------------------------------
#     async def on_bar(self, bar: Bar) -> list[Fill]:
#         """봉 하나를 밀어넣고 이 봉에서 발생한 체결을 돌려준다.
#
#         **`BrokerPort` 에 없는 메서드다.** 실전 브로커는 봉을 받아 체결을 만들지
#         않고 거래소가 만들어 준 체결을 통보받기 때문이다. 즉 이건 "거래소 역할"
#         이고 시뮬레이터에만 존재한다. 엔진은 백테스트 경로에서만 이 메서드를
#         호출하며, 전략은 이 메서드의 존재를 모른다.
#
#         미체결 주문 중 **이 봉보다 앞서 접수된 것**만 체결 대상이다. 그것이
#         look-ahead 차단의 전부다.
#         """
#         last_ts = self._last_ts.get(bar.symbol)
#         if last_ts is not None and bar.ts <= last_ts:
#             # 같은 봉을 두 번 밀거나 과거 봉을 되돌려 미는 것은 엔진 버그다.
#             # 통과시키면 같은 봉으로 두 번 체결되면서 수익이 조용히 부풀려진다.
#             raise EngineError(
#                 f"봉이 시간순이 아니다: {bar.symbol} {bar.ts.isoformat()} <= {last_ts.isoformat()}"
#             )
#         self._last_ts[bar.symbol] = bar.ts
#
#         seq = self._bar_seq.get(bar.symbol, -1) + 1
#         self._bar_seq[bar.symbol] = seq
#
#         budget = self._volume_budget(bar)
#         slip_bps = self._slippage_bps(bar)
#
#         fills: list[Fill] = []
#         # 제출 순서로 순회한다. 같은 봉의 거래량 예산을 먼저 낸 주문이 먼저 쓴다.
#         for pending in list(self._pending):
#             if budget <= 0:
#                 break
#             order = pending.order
#             if order.symbol != bar.symbol or not order.status.is_open():
#                 continue
#             if pending.arrival_seq >= seq:
#                 continue  # ← look-ahead 차단 지점
#
#             price = self._match_price(order, bar, slip_bps)
#             if price is None:
#                 continue
#
#             qty = self._fillable_qty(order, budget)
#             if qty <= 0:
#                 continue
#
#             budget -= qty
#             fills.append(self._execute(order, bar, qty, price))
#
#         self._prune_pending()
#         for fill in fills:
#             for handler in self._fill_handlers:
#                 await handler(fill)
#         return fills
#
#     # ------------------------------------------------------------------
#     # 체결 계산
#     # ------------------------------------------------------------------
#     def _volume_budget(self, bar: Bar) -> Decimal:
#         """이 봉에서 소화 가능한 총 수량. 거래량의 `participation_rate` 배다.
#
#         주식이므로 소수점 아래는 버린다. 거래량이 아주 적은 봉에서는 0 이 되고,
#         그 봉에서는 아무것도 체결되지 않는다 — 그게 현실이다.
#         """
#         return (bar.volume * self.participation_rate).quantize(_ONE_SHARE, rounding=ROUND_FLOOR)
#
#     def _slippage_bps(self, bar: Bar) -> Decimal:
#         """`max(타임프레임 하한, spread/2)` (ARCHITECTURE §9).
#
#         스프레드를 모르면(주입된 `spread_bps_fn` 이 없으면) 하한만 쓴다.
#         모르는 값을 0 으로 두는 것이 아니라 **하한이 있어서** 안전한 구조다.
#         """
#         base = self.costs.base_slippage_bps(bar.tf)
#         if self.spread_bps_fn is None:
#             return base
#         half_spread = self.spread_bps_fn(bar) / 2
#         return max(base, half_spread)
#
#     def _match_price(self, order: Order, bar: Bar, slip_bps: Decimal) -> Decimal | None:
#         """이 봉에서의 체결가. 체결 조건을 만족하지 못하면 None.
#
#         기준은 항상 **다음 봉의 시가**다(이 메서드에 오는 `bar` 가 이미 t+1 이다).
#         고가/저가는 지정가 도달 여부 판단에만 쓴다. 봉 안의 가격 경로를 모르는
#         상태에서 저가에 사고 고가에 파는 계산을 하면 백테스트가 거짓이 된다.
#         """
#         open_ = bar.open
#         slip = open_ * slip_bps / _BPS
#         limit = order.limit_price
#
#         if order.type is not OrderType.LIMIT or limit is None:
#             # MARKETABLE_LIMIT: 반대편 호가를 때리는 주문이므로 시가 ± 슬리피지로 본다.
#             # limit_price 가 붙어 있어도 매칭 조건으로 쓰지 않는다(체결이 목적인 주문이다).
#             raw = open_ + slip if order.side is Side.BUY else open_ - slip
#             return self._quantize_price(raw, order.side)
#
#         if order.side is Side.BUY:
#             if open_ <= limit:
#                 # 갭: 지정가를 지나쳐서 열렸다 → 시가 기준 체결 (규칙 5).
#                 # 슬리피지를 붙이되 지정가보다 비싸게 사지는 않는다.
#                 raw = min(open_ + slip, limit)
#             elif bar.low <= limit:
#                 raw = limit  # 봉 안에서 지정가에 닿았다
#             else:
#                 return None
#             price = self._quantize_price(raw, order.side)
#             return min(price, limit)
#
#         if open_ >= limit:
#             raw = max(open_ - slip, limit)
#         elif bar.high >= limit:
#             raw = limit
#         else:
#             return None
#         price = self._quantize_price(raw, order.side)
#         return max(price, limit)
#
#     def _quantize_price(self, price: Decimal, side: Side) -> Decimal:
#         """호가 단위(1센트)로 반올림한다.
#
#         `side` 를 받는 이유는 반올림으로 가격이 0 이하가 되는 병적인 경우를
#         매도 쪽에서 막기 위해서다. `Fill` 은 양수 가격만 허용한다.
#         """
#         quantized = price.quantize(TICK, rounding=ROUND_HALF_UP)
#         if quantized <= 0:
#             if side is Side.SELL:
#                 return TICK
#             raise ValidationError(f"체결가가 0 이하로 계산됐다: {price}")
#         return quantized
#
#     def _fillable_qty(self, order: Order, budget: Decimal) -> Decimal:
#         """이번 봉에서 체결시킬 수량. 남은 수량·거래량 예산·보유수량의 최소값.
#
#         1% 예산을 넘는 주문이 자동으로 여러 봉에 걸쳐 나눠 체결되는 지점이다 (규칙 4).
#         """
#         qty = min(order.remaining_qty, budget)
#         if order.side is Side.SELL:
#             qty = min(qty, self._held_qty(order.symbol))
#         return qty.quantize(_ONE_SHARE, rounding=ROUND_FLOOR)
#
#     def _execute(self, order: Order, bar: Bar, qty: Decimal, price: Decimal) -> Fill:
#         """체결 한 건을 만들고 주문 상태·포트폴리오를 갱신한다."""
#         fill = Fill(
#             client_order_id=order.client_order_id,
#             symbol=order.symbol,
#             side=order.side,
#             qty=qty,
#             price=price,
#             ts=bar.ts,
#             fee=self.costs.fee(order.side, qty, price),
#         )
#         self.portfolio.apply(fill)
#         order.filled_qty += qty
#         order.status = (
#             OrderStatus.FILLED if order.remaining_qty == 0 else OrderStatus.PARTIALLY_FILLED
#         )
#         log.info(
#             "sim_broker.fill",
#             client_order_id=order.client_order_id,
#             symbol=order.symbol,
#             side=order.side,
#             qty=str(qty),
#             price=str(price),
#             fee=str(fill.fee),
#             status=order.status,
#         )
#         return fill
#
#     # ------------------------------------------------------------------
#     # 내부 상태
#     # ------------------------------------------------------------------
#     def _held_qty(self, symbol: str) -> Decimal:
#         position = self.portfolio.positions.get(symbol)
#         return position.qty if position is not None else _ZERO
#
#     def _drop_pending(self, client_order_id: str) -> None:
#         self._pending = [p for p in self._pending if p.order.client_order_id != client_order_id]
#
#     def _prune_pending(self) -> None:
#         """종료 상태 주문을 대기열에서 뺀다. `_orders` 에는 기록이 남는다."""
#         self._pending = [p for p in self._pending if p.order.status.is_open()]
