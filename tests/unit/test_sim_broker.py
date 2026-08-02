"""[막아둠] 시뮬 브로커 테스트.

대상 코드를 주석 처리했으므로 이 테스트들도 함께 막는다 (파일 아래 원본 보존).
지운 것이 아니라 막아둔 것이라, 백테스트를 되살리면 이 테스트도 같이 살아난다.

**여기서 검증하던 것 중 지금도 지켜야 하는 것**은 리플레이 하네스로 옮겼다:
`tests/integration/test_live_execution.py` 와 `tests/fakes/replay_broker.py`.
그쪽은 시뮬레이터가 아니라 **실제로 주문을 내는 엔진**을 검사한다.
"""
# 주석 접두사 때문에 몇 줄이 길이 제한을 넘는다. 살아 있는 코드가 없는
# 파일이므로 파일 단위로 면제한다 — 되살릴 때 이 두 줄을 지우면 된다.
# ruff: noqa: E501

# ====================================================================
# 아래는 원본이다. 주석만 걷어내면 그대로 복구된다.
# ====================================================================
# """SimBroker 체결 모델 테스트 (ARCHITECTURE §9).
#
# 가장 중요한 것은 **look-ahead 차단**이다. 봉 t 마감에 낸 주문이 봉 t 안에서
# 체결되면 백테스트 성적 전체가 거짓이 된다. 나머지 테스트(슬리피지·수수료·
# 부분체결·갭)는 그 성적이 얼마나 낙관적인지를 결정한다.
# """
#
# from datetime import UTC, datetime, timedelta
# from decimal import Decimal
#
# import pytest
#
# from qus.adapters.broker.sim_broker import SimBroker, SimCosts
# from qus.core.errors import EngineError, OrderRejected
# from qus.core.models import Bar, Fill, Order, OrderStatus, OrderType, Side, Timeframe
#
# # config/settings.yaml 의 costs 섹션과 같은 값. 설정을 읽지 않고 명시적으로 박아
# # 두는 이유는, 설정이 바뀌었을 때 이 테스트의 손계산이 조용히 틀어지지 않게
# # 하기 위해서다. 설정 로딩 자체는 test_from_settings 가 검증한다.
# COSTS = SimCosts(
#     commission_bps=Decimal("25.0"),
#     min_commission_usd=Decimal("0.0"),
#     sec_fee_bps=Decimal("0.206"),
#     taf_per_share_usd=Decimal("0.000166"),
#     slippage_bps_daily=Decimal("5.0"),
#     slippage_bps_intraday=Decimal("10.0"),
# )
#
# T0 = datetime(2026, 1, 5, 0, 0, tzinfo=UTC)
#
#
# def bar(
#     ts: datetime,
#     *,
#     open_: str,
#     high: str,
#     low: str,
#     close: str,
#     volume: str = "1000000",
#     tf: Timeframe = Timeframe.D1,
#     symbol: str = "AAPL",
# ) -> Bar:
#     return Bar(
#         symbol=symbol,
#         ts=ts,
#         tf=tf,
#         open=Decimal(open_),
#         high=Decimal(high),
#         low=Decimal(low),
#         close=Decimal(close),
#         volume=Decimal(volume),
#     )
#
#
# def order(
#     cid: str,
#     side: Side = Side.BUY,
#     qty: str = "100",
#     *,
#     otype: OrderType = OrderType.MARKETABLE_LIMIT,
#     limit: str | None = None,
#     symbol: str = "AAPL",
#     created_at: datetime = T0,
# ) -> Order:
#     return Order(
#         client_order_id=cid,
#         symbol=symbol,
#         side=side,
#         qty=Decimal(qty),
#         type=otype,
#         created_at=created_at,
#         limit_price=Decimal(limit) if limit is not None else None,
#     )
#
#
# def make_broker(**kwargs: object) -> SimBroker:
#     params: dict[str, object] = {"cash_usd": Decimal("1000000")}
#     params.update(kwargs)
#     return SimBroker(COSTS, **params)  # type: ignore[arg-type]
#
#
# # ----------------------------------------------------------------------
# # 1. look-ahead 차단 — 가장 중요
# # ----------------------------------------------------------------------
# async def test_order_submitted_on_bar_t_does_not_fill_on_bar_t() -> None:
#     """봉 t 마감에 낸 주문은 봉 t 로 체결되지 않는다.
#
#     엔진은 `on_bar(t)` 를 준 뒤 전략 신호를 받아 `submit()` 한다. 그 주문이
#     봉 t 의 가격으로 체결되면 미래를 보고 매매한 것이다.
#     """
#     broker = make_broker()
#     b_t = bar(T0, open_="100", high="110", low="90", close="105")
#
#     fills = await broker.on_bar(b_t)
#     assert fills == []
#
#     await broker.submit(order("c1"))
#     # 봉 t 는 이미 지나갔다. 미체결로 남아 있어야 한다.
#     assert await broker.open_orders() == [await broker.get_order("c1")]
#     assert (await broker.get_order("c1")).filled_qty == Decimal("0")
#
#
# async def test_order_submitted_inside_fill_handler_waits_for_next_bar() -> None:
#     """체결 콜백 안에서 낸 주문도 같은 봉으로 체결되지 않는다.
#
#     "봉 처리 도중"에 들어온 주문이 그 봉의 시가를 먹는 것이 가장 잡기 어려운
#     look-ahead 다. 대기열 순회 중에 추가돼도 자격 검사를 통과하지 못한다.
#     """
#     broker = make_broker()
#     await broker.on_bar(bar(T0, open_="100", high="110", low="90", close="105"))
#     await broker.submit(order("first", Side.BUY, "10"))
#
#     async def submit_more(fill: Fill) -> None:
#         if fill.client_order_id == "first":
#             await broker.submit(order("second", Side.BUY, "10"))
#
#     broker.on_fill(submit_more)
#
#     fills = await broker.on_bar(
#         bar(T0 + timedelta(days=1), open_="100", high="110", low="90", close="105")
#     )
#     assert [f.client_order_id for f in fills] == ["first"]
#     assert (await broker.get_order("second")).status is OrderStatus.NEW
#
#     later = await broker.on_bar(
#         bar(T0 + timedelta(days=2), open_="200", high="210", low="190", close="205")
#     )
#     assert [f.client_order_id for f in later] == ["second"]
#     assert later[0].price == Decimal("200.10")  # 봉 t+2 시가 기준
#
#
# async def test_replaying_the_same_bar_is_rejected() -> None:
#     """같은 봉을 두 번 밀면 엔진 버그다. 조용히 두 번 체결시키지 않는다."""
#     broker = make_broker()
#     b_t = bar(T0, open_="100", high="110", low="90", close="105")
#     await broker.on_bar(b_t)
#     with pytest.raises(EngineError):
#         await broker.on_bar(b_t)
#     with pytest.raises(EngineError):
#         await broker.on_bar(
#             bar(T0 - timedelta(days=1), open_="100", high="110", low="90", close="105")
#         )
#
#
# async def test_fills_at_next_bar_open() -> None:
#     broker = make_broker()
#     await broker.on_bar(bar(T0, open_="100", high="110", low="90", close="105"))
#     await broker.submit(order("c1", Side.BUY, "100"))
#
#     fills = await broker.on_bar(
#         bar(T0 + timedelta(days=1), open_="200", high="210", low="190", close="205")
#     )
#
#     assert len(fills) == 1
#     # 200 * (1 + 5bp) = 200.10
#     assert fills[0].price == Decimal("200.10")
#     assert fills[0].qty == Decimal("100")
#     assert fills[0].ts == T0 + timedelta(days=1)
#
#
# async def test_order_before_any_bar_fills_on_first_bar() -> None:
#     """봉이 하나도 오지 않은 상태의 주문은 첫 봉 시가에 체결된다."""
#     broker = make_broker()
#     await broker.submit(order("c1"))
#     fills = await broker.on_bar(bar(T0, open_="100", high="110", low="90", close="105"))
#     assert len(fills) == 1
#
#
# async def test_look_ahead_guard_is_per_symbol() -> None:
#     """다른 심볼의 봉이 흘렀다고 해서 내 주문이 체결 자격을 얻지 않는다."""
#     broker = make_broker()
#     await broker.on_bar(bar(T0, open_="100", high="110", low="90", close="105"))
#     await broker.submit(order("c1", symbol="AAPL"))
#
#     # MSFT 봉만 흐른다 → AAPL 주문은 그대로 미체결
#     msft = bar(T0, open_="50", high="55", low="45", close="52", symbol="MSFT")
#     assert await broker.on_bar(msft) == []
#     assert (await broker.get_order("c1")).status is OrderStatus.NEW
#
#
# # ----------------------------------------------------------------------
# # 2. 슬리피지
# # ----------------------------------------------------------------------
# async def test_slippage_is_adverse_for_both_sides() -> None:
#     """매수는 시가보다 비싸게, 매도는 시가보다 싸게 체결된다."""
#     broker = make_broker()
#     b0 = bar(T0, open_="100", high="110", low="90", close="105")
#     b1 = bar(T0 + timedelta(days=1), open_="100", high="110", low="90", close="105")
#
#     await broker.on_bar(b0)
#     await broker.submit(order("buy", Side.BUY, "10"))
#     buy_fills = await broker.on_bar(b1)
#
#     # 매도 검증을 위해 보유가 필요하므로 같은 브로커에서 이어서 판다.
#     await broker.submit(order("sell", Side.SELL, "10"))
#     sell_fills = await broker.on_bar(
#         bar(T0 + timedelta(days=2), open_="100", high="110", low="90", close="105")
#     )
#
#     assert buy_fills[0].price == Decimal("100.05")  # 100 * (1 + 0.0005)
#     assert sell_fills[0].price == Decimal("99.95")  # 100 * (1 - 0.0005)
#
#
# async def test_intraday_slippage_is_larger() -> None:
#     broker = make_broker()
#     b0 = bar(T0, open_="100", high="110", low="90", close="105", tf=Timeframe.M5)
#     b1 = bar(
#         T0 + timedelta(minutes=5), open_="100", high="110", low="90", close="105", tf=Timeframe.M5
#     )
#     await broker.on_bar(b0)
#     await broker.submit(order("c1"))
#     fills = await broker.on_bar(b1)
#     assert fills[0].price == Decimal("100.10")  # 10bp
#
#
# async def test_spread_half_wins_when_wider_than_floor() -> None:
#     """슬리피지는 max(기본 bp, spread/2) 다 (ARCHITECTURE §9)."""
#     broker = make_broker(spread_bps_fn=lambda _bar: Decimal("40"))  # spread/2 = 20bp
#     await broker.on_bar(bar(T0, open_="100", high="110", low="90", close="105"))
#     await broker.submit(order("c1"))
#     fills = await broker.on_bar(
#         bar(T0 + timedelta(days=1), open_="100", high="110", low="90", close="105")
#     )
#     assert fills[0].price == Decimal("100.20")
#
#
# # ----------------------------------------------------------------------
# # 3. 수수료 — 손계산과 대조
# # ----------------------------------------------------------------------
# async def test_buy_fee_matches_hand_calculation() -> None:
#     broker = make_broker()
#     await broker.on_bar(bar(T0, open_="100", high="110", low="90", close="105"))
#     await broker.submit(order("c1", Side.BUY, "100"))
#     fill = (
#         await broker.on_bar(
#             bar(T0 + timedelta(days=1), open_="100", high="110", low="90", close="105")
#         )
#     )[0]
#
#     # 체결가 100.05, 대금 10005.00
#     # 수수료 = 10005.00 * 25bp = 25.0125 -> 25.01 (매수에는 SEC/TAF 없음)
#     assert fill.price == Decimal("100.05")
#     assert fill.fee == Decimal("25.01")
#
#
# async def test_sell_fee_includes_sec_and_taf() -> None:
#     broker = make_broker()
#     await broker.on_bar(bar(T0, open_="100", high="110", low="90", close="105"))
#     await broker.submit(order("b", Side.BUY, "100"))
#     await broker.on_bar(bar(T0 + timedelta(days=1), open_="100", high="110", low="90", close="105"))
#
#     await broker.submit(order("s", Side.SELL, "100"))
#     fill = (
#         await broker.on_bar(
#             bar(T0 + timedelta(days=2), open_="100", high="110", low="90", close="105")
#         )
#     )[0]
#
#     # 체결가 99.95, 대금 9995.00
#     #   commission = 9995.00 * 25bp     = 24.9875
#     #   SEC fee    = 9995.00 * 0.206bp  = 0.205897
#     #   TAF        = 100 * 0.000166     = 0.0166
#     #   합계 25.209997 -> 25.21
#     assert fill.price == Decimal("99.95")
#     assert fill.fee == Decimal("25.21")
#
#
# async def test_min_commission_is_applied() -> None:
#     costs = SimCosts(
#         commission_bps=Decimal("25.0"),
#         min_commission_usd=Decimal("5.00"),
#         sec_fee_bps=Decimal("0"),
#         taf_per_share_usd=Decimal("0"),
#         slippage_bps_daily=Decimal("0"),
#         slippage_bps_intraday=Decimal("0"),
#     )
#     broker = SimBroker(costs, cash_usd=Decimal("100000"))
#     await broker.on_bar(bar(T0, open_="10", high="11", low="9", close="10"))
#     await broker.submit(order("c1", Side.BUY, "1"))
#     fill = (
#         await broker.on_bar(bar(T0 + timedelta(days=1), open_="10", high="11", low="9", close="10"))
#     )[0]
#     # 10 * 25bp = 0.025 < 5.00
#     assert fill.fee == Decimal("5.00")
#
#
# # ----------------------------------------------------------------------
# # 4. 부분체결
# # ----------------------------------------------------------------------
# async def test_order_above_one_percent_of_volume_is_split() -> None:
#     """봉 거래량의 1% 를 넘는 주문은 여러 봉에 걸쳐 나눠 체결된다."""
#     broker = make_broker()
#
#     def b(i: int) -> Bar:
#         return bar(
#             T0 + timedelta(days=i), open_="100", high="110", low="90", close="105", volume="10000"
#         )
#
#     await broker.on_bar(b(0))
#     await broker.submit(order("c1", Side.BUY, "250"))  # 봉당 상한 100주
#
#     f1 = await broker.on_bar(b(1))
#     assert [f.qty for f in f1] == [Decimal("100")]
#     assert (await broker.get_order("c1")).status is OrderStatus.PARTIALLY_FILLED
#
#     f2 = await broker.on_bar(b(2))
#     assert [f.qty for f in f2] == [Decimal("100")]
#
#     f3 = await broker.on_bar(b(3))
#     assert [f.qty for f in f3] == [Decimal("50")]
#     filled = await broker.get_order("c1")
#     assert filled.status is OrderStatus.FILLED
#     assert filled.filled_qty == Decimal("250")
#     assert await broker.open_orders() == []
#
#
# async def test_volume_budget_is_shared_between_orders_in_submission_order() -> None:
#     """같은 봉의 거래량 예산을 여러 주문이 나눠 쓴다. 순서는 제출 순서다."""
#     broker = make_broker()
#     b0 = bar(T0, open_="100", high="110", low="90", close="105", volume="10000")
#     await broker.on_bar(b0)
#     await broker.submit(order("first", Side.BUY, "80"))
#     await broker.submit(order("second", Side.BUY, "80"))
#
#     fills = await broker.on_bar(
#         bar(T0 + timedelta(days=1), open_="100", high="110", low="90", close="105", volume="10000")
#     )
#     assert [(f.client_order_id, f.qty) for f in fills] == [
#         ("first", Decimal("80")),
#         ("second", Decimal("20")),
#     ]
#
#
# async def test_zero_volume_bar_fills_nothing() -> None:
#     broker = make_broker()
#     await broker.on_bar(bar(T0, open_="100", high="110", low="90", close="105"))
#     await broker.submit(order("c1"))
#     assert (
#         await broker.on_bar(
#             bar(T0 + timedelta(days=1), open_="100", high="110", low="90", close="105", volume="0")
#         )
#         == []
#     )
#
#
# # ----------------------------------------------------------------------
# # 5. 지정가 / 갭
# # ----------------------------------------------------------------------
# async def test_limit_buy_gapped_through_fills_at_open() -> None:
#     """지정가 100 매수인데 시가가 95 로 갭하락 → 95 기준으로 체결된다."""
#     broker = make_broker()
#     await broker.on_bar(bar(T0, open_="100", high="110", low="90", close="105"))
#     await broker.submit(order("c1", Side.BUY, "10", otype=OrderType.LIMIT, limit="100"))
#     fill = (
#         await broker.on_bar(
#             bar(T0 + timedelta(days=1), open_="95", high="99", low="93", close="98")
#         )
#     )[0]
#     # 95 * (1 + 5bp) = 95.0475 -> 95.05. 지정가보다 유리하다.
#     assert fill.price == Decimal("95.05")
#     assert fill.price < Decimal("100")
#
#
# async def test_limit_sell_gapped_through_fills_at_open() -> None:
#     broker = make_broker()
#     await broker.on_bar(bar(T0, open_="100", high="110", low="90", close="105"))
#     await broker.submit(order("b", Side.BUY, "10"))
#     await broker.on_bar(bar(T0 + timedelta(days=1), open_="100", high="110", low="90", close="105"))
#
#     await broker.submit(order("s", Side.SELL, "10", otype=OrderType.LIMIT, limit="100"))
#     fill = (
#         await broker.on_bar(
#             bar(T0 + timedelta(days=2), open_="120", high="125", low="118", close="121")
#         )
#     )[0]
#     # 120 * (1 - 5bp) = 119.94. 지정가 100 보다 유리하다.
#     assert fill.price == Decimal("119.94")
#
#
# async def test_limit_buy_touched_intrabar_fills_at_limit() -> None:
#     broker = make_broker()
#     await broker.on_bar(bar(T0, open_="100", high="110", low="90", close="105"))
#     await broker.submit(order("c1", Side.BUY, "10", otype=OrderType.LIMIT, limit="98"))
#     fill = (
#         await broker.on_bar(
#             bar(T0 + timedelta(days=1), open_="100", high="105", low="97", close="103")
#         )
#     )[0]
#     assert fill.price == Decimal("98")
#
#
# async def test_limit_not_reached_does_not_fill() -> None:
#     broker = make_broker()
#     await broker.on_bar(bar(T0, open_="100", high="110", low="90", close="105"))
#     await broker.submit(order("c1", Side.BUY, "10", otype=OrderType.LIMIT, limit="90"))
#     assert (
#         await broker.on_bar(
#             bar(T0 + timedelta(days=1), open_="100", high="105", low="95", close="103")
#         )
#         == []
#     )
#     assert (await broker.get_order("c1")).status is OrderStatus.NEW
#
#
# async def test_limit_buy_fill_never_exceeds_limit_price() -> None:
#     """슬리피지가 붙어도 지정가보다 비싸게 사지 않는다."""
#     broker = make_broker(spread_bps_fn=lambda _bar: Decimal("2000"))  # 100bp
#     await broker.on_bar(bar(T0, open_="100", high="110", low="90", close="105"))
#     await broker.submit(order("c1", Side.BUY, "10", otype=OrderType.LIMIT, limit="100"))
#     fill = (
#         await broker.on_bar(
#             bar(T0 + timedelta(days=1), open_="100", high="105", low="97", close="103")
#         )
#     )[0]
#     assert fill.price == Decimal("100")
#
#
# # ----------------------------------------------------------------------
# # 6. 결정성
# # ----------------------------------------------------------------------
# async def _run_scenario() -> list[tuple[str, Decimal, Decimal, Decimal]]:
#     broker = make_broker()
#     bars = [
#         bar(T0 + timedelta(days=i), open_=o, high=h, low=lo, close=c, volume="10000")
#         for i, (o, h, lo, c) in enumerate(
#             [
#                 ("100", "110", "95", "105"),
#                 ("104", "112", "101", "111"),
#                 ("113", "118", "108", "109"),
#                 ("107", "115", "104", "114"),
#             ]
#         )
#     ]
#     out: list[tuple[str, Decimal, Decimal, Decimal]] = []
#     await broker.on_bar(bars[0])
#     await broker.submit(order("a", Side.BUY, "250"))
#     await broker.submit(order("b", Side.BUY, "40", otype=OrderType.LIMIT, limit="105"))
#     for b in bars[1:]:
#         for f in await broker.on_bar(b):
#             out.append((f.client_order_id, f.qty, f.price, f.fee))
#     return out
#
#
# async def test_same_input_gives_identical_fills() -> None:
#     first = await _run_scenario()
#     second = await _run_scenario()
#     assert first == second
#     assert first  # 시나리오가 실제로 체결을 만들었는지 확인
#
#
# # ----------------------------------------------------------------------
# # 7. 타입 — 전부 Decimal (D-007)
# # ----------------------------------------------------------------------
# async def test_fill_price_and_fee_are_decimal() -> None:
#     broker = make_broker()
#     await broker.on_bar(bar(T0, open_="100", high="110", low="90", close="105"))
#     await broker.submit(order("c1"))
#     fill = (
#         await broker.on_bar(
#             bar(T0 + timedelta(days=1), open_="100", high="110", low="90", close="105")
#         )
#     )[0]
#     assert isinstance(fill.price, Decimal)
#     assert isinstance(fill.fee, Decimal)
#     assert isinstance(fill.qty, Decimal)
#     assert all(isinstance(v, Decimal) for v in (await broker.cash()).values())
#
#
# # ----------------------------------------------------------------------
# # 8. BrokerPort 계약
# # ----------------------------------------------------------------------
# async def test_satisfies_broker_port() -> None:
#     from qus.core.ports import BrokerPort
#
#     assert isinstance(make_broker(), BrokerPort)
#
#
# async def test_submit_is_idempotent_on_client_order_id() -> None:
#     broker = make_broker()
#     o = order("c1")
#     await broker.submit(o)
#     again = await broker.submit(order("c1"))
#     assert again is o
#     assert len(await broker.open_orders()) == 1
#
#
# async def test_cancel_removes_order_from_matching() -> None:
#     broker = make_broker()
#     await broker.on_bar(bar(T0, open_="100", high="110", low="90", close="105"))
#     await broker.submit(order("c1"))
#     await broker.cancel("c1")
#
#     assert (await broker.get_order("c1")).status is OrderStatus.CANCELED
#     assert (
#         await broker.on_bar(
#             bar(T0 + timedelta(days=1), open_="100", high="110", low="90", close="105")
#         )
#         == []
#     )
#
#
# async def test_cancel_unknown_order_raises() -> None:
#     broker = make_broker()
#     with pytest.raises(OrderRejected):
#         await broker.cancel("nope")
#
#
# async def test_sell_without_position_is_rejected_at_submit() -> None:
#     broker = make_broker()
#     with pytest.raises(OrderRejected):
#         await broker.submit(order("c1", Side.SELL, "10"))
#
#
# async def test_positions_and_cash_track_fills() -> None:
#     broker = make_broker(cash_usd=Decimal("100000"))
#     await broker.on_bar(bar(T0, open_="100", high="110", low="90", close="105"))
#     await broker.submit(order("c1", Side.BUY, "100"))
#     fill = (
#         await broker.on_bar(
#             bar(T0 + timedelta(days=1), open_="100", high="110", low="90", close="105")
#         )
#     )[0]
#
#     positions = await broker.positions()
#     assert [p.symbol for p in positions] == ["AAPL"]
#     assert positions[0].qty == Decimal("100")
#     assert (await broker.cash())["USD"] == Decimal("100000") - fill.notional - fill.fee
#
#
# async def test_on_fill_handlers_receive_fills_in_order() -> None:
#     broker = make_broker()
#     seen: list[Fill] = []
#
#     async def handler(fill: Fill) -> None:
#         seen.append(fill)
#
#     broker.on_fill(handler)
#     await broker.on_bar(bar(T0, open_="100", high="110", low="90", close="105", volume="10000"))
#     await broker.submit(order("c1", Side.BUY, "150"))
#     returned = await broker.on_bar(
#         bar(T0 + timedelta(days=1), open_="100", high="110", low="90", close="105", volume="10000")
#     )
#     assert seen == returned
#
#
# # ----------------------------------------------------------------------
# # 9. 설정 로딩
# # ----------------------------------------------------------------------
# def test_from_settings_reads_costs_section() -> None:
#     costs = SimCosts.from_settings(
#         {
#             "costs": {
#                 "commission_bps": 25.0,
#                 "min_commission_usd": 0.0,
#                 "sec_fee_bps": 0.206,
#                 "taf_per_share_usd": 0.000166,
#                 "slippage_bps_daily": 5.0,
#                 "slippage_bps_intraday": 10.0,
#             }
#         }
#     )
#     assert costs == COSTS
#     # YAML 의 float 를 str 경유로 받아 이진 오차가 들어오지 않았는지
#     assert costs.taf_per_share_usd == Decimal("0.000166")
#
#
# def test_from_settings_missing_key_raises() -> None:
#     from qus.core.errors import ConfigError
#
#     with pytest.raises(ConfigError):
#         SimCosts.from_settings({"costs": {"commission_bps": 25.0}})
#
#
# def test_from_settings_matches_repo_settings_yaml() -> None:
#     """실제 `config/settings.yaml` 로도 로딩되는지. 키 이름이 어긋나면 여기서 걸린다."""
#     from pathlib import Path
#
#     from qus.config import load_yaml
#
#     root = Path(__file__).resolve().parents[2]
#     costs = SimCosts.from_settings(load_yaml(root / "config" / "settings.yaml"))
#     assert costs.commission_bps == Decimal("25.0")
