"""로컬 대시보드 테스트 — 네트워크 벤더 없음, 실제 HTTP 왕복은 루프백으로.

가장 중요한 검증은 기능이 아니라 **없어야 할 것이 없는지**다:
주문 엔드포인트가 존재하지 않고, 비밀이 응답에 실리지 않으며, 리포트 서빙이
디렉터리를 벗어나지 못한다.
"""

import json
import socket
import threading
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from qus.adapters.kis.codec import UsExchange
from qus.config import Secrets
from qus.core.errors import ConfigError
from qus.core.models import Bar, OrderStatus, Timeframe
from qus.web import service
from qus.web.server import DashboardServer, serve

D = Decimal
NOW = datetime(2026, 7, 24, 18, 0, tzinfo=UTC)


# ----------------------------------------------------------------------
# 가짜들
# ----------------------------------------------------------------------
class FakeCalendar:
    """고정 세션을 돌려주는 캘린더. `tests/fakes/fixed_calendar.py` 와 같은 취지."""

    def is_trading_day(self, day) -> bool:  # noqa: ANN001
        return day.weekday() < 5

    def session_bounds(self, day):  # noqa: ANN001, ANN201
        if day.weekday() >= 5:
            return None
        return (
            datetime(day.year, day.month, day.day, 13, 30, tzinfo=UTC),
            datetime(day.year, day.month, day.day, 20, 0, tzinfo=UTC),
        )

    def next_session_open(self, after: datetime) -> datetime:
        return datetime(2026, 7, 27, 13, 30, tzinfo=UTC)

    def previous_close(self, before: datetime) -> datetime:
        return datetime(2026, 7, 24, 20, 0, tzinfo=UTC)

    def sessions_between(self, start, end):  # noqa: ANN001, ANN201
        return []


class FakeRepo:
    """봉을 메모리에서 돌려주는 저장소. 닫혔는지 기록한다.

    `upsert`/`last_ts` 도 있어야 한다 — 차트·백테스트가 봉이 없으면 **자동으로
    받아** 저장하려 들기 때문이다. 없으면 그 경로가 `AttributeError` 로 터진다.
    """

    def __init__(self, bars: list[Bar] | None = None) -> None:
        self._bars = list(bars or [])
        self.closed = False

    def load(self, symbol: str, tf: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        return [b for b in self._bars if b.symbol == symbol and b.tf is tf]

    def last_ts(self, symbol: str, tf: Timeframe) -> datetime | None:
        rows = self.load(symbol, tf, datetime.min, datetime.max)
        return rows[-1].ts if rows else None

    def upsert(self, bars, source: str) -> int:  # noqa: ANN001
        stored = list(bars)
        self._bars.extend(stored)
        return len(stored)

    def close(self) -> None:
        self.closed = True


def make_bars(n: int = 60, symbol: str = "AAPL") -> list[Bar]:
    """SMA 교차가 나는 톱니. 백테스트가 실제로 체결을 내야 검증이 의미를 갖는다."""
    bars: list[Bar] = []
    price = D("100")
    for i in range(n):
        step = D("2") if (i // 10) % 2 == 0 else D("-2")
        open_, close = price, price + step
        bars.append(
            Bar(
                symbol=symbol,
                ts=datetime(2026, 1, 1, tzinfo=UTC).replace(day=1) + _days(i),
                tf=Timeframe.D1,
                open=open_,
                high=max(open_, close) + D("0.5"),
                low=min(open_, close) - D("0.5"),
                close=close,
                volume=D("1000"),
            )
        )
        price = close
    return bars


def _days(n: int):  # noqa: ANN202
    from datetime import timedelta

    return timedelta(days=n)


REGISTRY = {
    "sma_cross": ("qus.core.strategy.sma_cross", "SmaCross"),
    "macd_cross": ("qus.core.strategy.macd_cross", "MacdCross"),
}

#: `SimCosts.from_settings` 가 요구하는 최소 설정. 실제 값은 config/settings.yaml 에 있고,
#: 여기서는 백테스트가 도는지만 보므로 형태만 맞춘다.
SETTINGS = {
    "costs": {
        "commission_bps": 25.0,
        "min_commission_usd": 0.0,
        "sec_fee_bps": 0.206,
        "taf_per_share_usd": 0.000166,
        "slippage_bps_daily": 5.0,
        "slippage_bps_intraday": 10.0,
    }
}


@pytest.fixture
def dashboard(tmp_path: Path) -> DashboardServer:
    secrets = Secrets(
        kis_env="paper",
        live_trading_enabled=False,
        data_dir=str(tmp_path / "data"),
        state_db_path=str(tmp_path / "state.sqlite"),
        kill_switch_file=str(tmp_path / "KILL"),
    )
    return DashboardServer(
        secrets=secrets,
        settings=SETTINGS,
        registry=REGISTRY,
        repo_factory=lambda: FakeRepo(make_bars()),
        calendar=FakeCalendar(),
        report_dir=tmp_path / "reports",
        exchanges_path=Path("config/exchanges.yaml"),
        universe_path=Path("config/universe.yaml"),
        # ★ 봉 자동수집이 **네트워크를 타지 않게** 가짜 벤더를 넣는다. 안 넣으면
        # 차트·백테스트 테스트가 조용히 yfinance 를 부른다.
        vendor_factory=lambda tf: FakeVendor(count=0),
        now=lambda: NOW,
    )


# ----------------------------------------------------------------------
# ★ 안전 — 없어야 할 것이 없는지 ★
# ----------------------------------------------------------------------
def test_대시보드는_실브로커를_import_하지_않는다():
    """★ 매매를 시작할 수 없어야 한다 (멈춤 지점 #2 우회 방지).

    실브로커가 웹 계층에 들어오면 주문 경로가 한 줄이면 열린다. 그 전에 막는다.
    (백테스트용 `SimBroker` 는 시뮬이라 무관하며 service 계층에만 있다.)
    """
    from qus.web import page, server, service

    for module in (server, service, page):
        source = Path(module.__file__).read_text(encoding="utf-8")
        for forbidden in ("KISBroker", "kis_broker", "run_paper", "/api/paper/"):
            assert forbidden not in source, (
                f"{Path(module.__file__).name} 에 주문/세션 제어 흔적이 생겼다: {forbidden}"
            )


#: 허용된 쓰기(POST) 경로. **주문 경로가 여기 들어오면 안 된다.**
#: 늘릴 때는 "이게 매매를 시작할 수 있나"를 먼저 답할 것.
ALLOWED_POST_ROUTES = {"/api/backtest", "/api/symbols/add"}


def test_POST_경로가_허용목록_밖으로_늘지_않는다(dashboard: DashboardServer):
    """라우터가 받는 POST 경로를 실제 요청으로 확인한다.

    소스 파싱이 아니라 서버에 직접 물어본다 — 구현이 어떻게 바뀌든 '무엇을
    받아주는가'가 계약이다.
    """
    probes = [
        "/api/orders",
        "/api/order",
        "/api/paper/start",
        "/api/paper/stop",
        "/api/live/start",
        "/api/positions",
    ]
    with running(dashboard) as base:
        for path in probes:
            assert path not in ALLOWED_POST_ROUTES  # 테스트 자체의 전제
            with pytest.raises(HTTPError) as exc:
                post(f"{base}{path}", {})
            assert exc.value.code == 404, f"POST {path} 가 열려 있다"


def test_유일한_POST_는_백테스트다(dashboard: DashboardServer, tmp_path: Path):
    with running(dashboard) as base:
        with pytest.raises(HTTPError) as exc:
            post(f"{base}/api/orders", {})
        assert exc.value.code == 404


def test_없는_POST_경로도_요청_본문을_끝까지_읽는다(dashboard: DashboardServer):
    """★ 실측 버그: 404 를 보내면서 본문을 읽지 않아 클라이언트가 404 를 못 받았다.

    `do_POST` 가 없는 경로에서 본문을 읽지 않고 응답 후 연결을 닫으면, 아직 본문을
    보내는 중인 클라이언트는 404 대신 RST(`WinError 10053`)를 받는다. 전체 테스트를
    돌릴 때 `test_POST_경로가_허용목록_밖으로_늘지_않던다` 가 간헐적으로
    `ConnectionAbortedError` 로 죽던 원인이 이것이다 — 단독 실행에서는 타이밍이
    맞아 통과하므로 오래 숨어 있었다.

    **경합을 결정론적으로 만든다:** 헤더만 보내고 잠깐 기다린 뒤 본문을 보낸다.
    본문을 안 읽는 서버는 그 대기 중에 이미 응답하고 닫으므로, 뒤늦은 본문 전송이
    반드시 실패한다. 본문을 읽는 서버는 본문을 기다리다 받고 404 를 정상 응답한다.
    """
    body = b"x" * 4096
    with running(dashboard) as base:
        host, port = base.removeprefix("http://").split(":")
        with socket.create_connection((host, int(port)), timeout=10) as sock:
            sock.sendall(
                b"POST /api/orders HTTP/1.0\r\n"
                b"Content-Type: application/json\r\n"
                b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n"
            )
            # 서버가 본문을 기다리지 않는다면 이 사이에 응답하고 닫는다.
            time.sleep(0.3)
            sock.sendall(body)

            received = b""
            while chunk := sock.recv(4096):
                received += chunk

    assert received.startswith(b"HTTP/1.0 404"), received[:80]


def test_설정_응답에_비밀_원문이_없다(dashboard: DashboardServer):
    """마스킹된 값만 나가야 한다 (D-005, 규칙 8)."""
    payload = dashboard.overview()
    blob = json.dumps(payload, default=str)
    # 실제 시크릿 문자열은 넣지 않고, 마스킹 표식이 있는지로 확인한다.
    assert "***" in blob
    for key in ("app_secret", "api_secret"):
        for name, value in payload["config"].items():
            if key in name and value:
                assert value.startswith("***"), f"{name} 이 마스킹되지 않았다"


# ----------------------------------------------------------------------
# service 계층
# ----------------------------------------------------------------------
def test_게이트가_모드를_알려준다(dashboard: DashboardServer):
    g = service.gates(dashboard.secrets)
    assert g["kis_env"] == "paper"
    assert g["live_trading_enabled"] is False
    assert g["is_live"] is False  # 둘 다여야 실전이다
    assert g["kill_switch_present"] is False


def test_킬스위치_파일을_감지한다(dashboard: DashboardServer):
    Path(dashboard.secrets.kill_switch_file).write_text("")
    assert service.gates(dashboard.secrets)["kill_switch_present"] is True


def test_시장_상태를_계산한다(dashboard: DashboardServer):
    m = service.market(FakeCalendar(), NOW)  # 2026-07-24 18:00 UTC = 금요일 장중
    assert m["is_trading_day"] is True
    assert m["is_open_now"] is True

    weekend = service.market(FakeCalendar(), datetime(2026, 7, 25, 18, 0, tzinfo=UTC))
    assert weekend["is_trading_day"] is False
    assert weekend["is_open_now"] is False


def test_전략_목록에_파라미터_선언이_들어있다():
    rows = service.strategies(REGISTRY)
    names = [r["name"] for r in rows]
    assert names == sorted(names)
    sma = next(r for r in rows if r["name"] == "sma_cross")
    assert {p["name"] for p in sma["params"]} >= {"fast", "slow", "stop_pct"}


def test_전략_import_실패는_그_항목만_error(tmp_path: Path):
    rows = service.strategies({"broken": ("qus.nope.missing", "Nope")})
    assert "error" in rows[0]  # 목록 자체는 나온다


def test_저장된_봉_목록(tmp_path: Path):
    p = tmp_path / "parquet" / "AAPL" / "1d"
    p.mkdir(parents=True)
    (p / "2025.parquet").write_bytes(b"x" * 10)
    (p / "2026.parquet").write_bytes(b"y" * 20)
    rows = service.stored_data(tmp_path)
    assert rows == [
        {"symbol": "AAPL", "timeframe": "1d", "years": ["2025", "2026"], "files": 2, "bytes": 30}
    ]


def test_저장소가_없으면_빈_목록(tmp_path: Path):
    assert service.stored_data(tmp_path / "nope") == []


def test_스냅샷이_없으면_그렇게_보고한다(dashboard: DashboardServer):
    pf = service.portfolio(dashboard.secrets.state_db_path)
    assert pf["exists"] is False
    assert pf["positions"] == []


def test_Decimal_은_문자열로_직렬화된다():
    """float 로 바꾸면 화면에 찍히는 돈에 부동소수 오차가 들어간다 (D-007)."""
    blob = service.to_json({"cash": D("100000.05")}).decode()
    assert '"100000.05"' in blob


# [막아둠] 백테스트 실행.
#
# `Dashboard.backtest` / `/api/backtest` 를 주석 처리했으므로 함께 막는다.
# 되살릴 때: `src/qus/web/server.py`·`service.py` 의 주석을 걷고 여기도 걷을 것.
# # ----------------------------------------------------------------------
# # 백테스트 (유일한 쓰기 동작)
# # ----------------------------------------------------------------------
# def test_백테스트가_돌고_리포트를_만든다(dashboard: DashboardServer):
#     r = dashboard.backtest(
#         {"strategy": "sma_cross", "symbol": "AAPL", "tf": "1d", "params": {"fast": 3, "slow": 6}}
#     )
#     assert r["bars"] == 60
#     assert r["symbols"] == ["AAPL"]
#     assert r["fills"] > 0, "체결 0건이면 이 테스트가 아무것도 증명하지 않는다"
#     assert len(r["digest"]) == 16
#     assert (dashboard.report_dir / r["report"]).is_file()


async def test_주문마다_브로커를_새로_열고_닫는다(dashboard: DashboardServer):
    """★ 실측 버그: 브로커를 캐시했더니 두 번째 주문에서 sqlite 가 터졌다.

    "SQLite objects created in a thread can only be used in that same thread" —
    ThreadingHTTPServer 는 요청마다 스레드가 다른데 sqlite3 연결은 만들어진
    스레드에 묶인다. 요청마다 열고 닫아야 한다.
    """
    from contextlib import contextmanager

    opened: list[int] = []
    closed: list[int] = []

    class FakeBroker:
        async def submit(self, order):  # noqa: ANN001, ANN202
            order.status = OrderStatus.NEW
            order.broker_order_id = "01790/1"
            return order

    @contextmanager
    def session():  # noqa: ANN202
        opened.append(1)
        try:
            yield FakeBroker()
        finally:
            closed.append(1)

    dashboard._broker_factory = session
    dashboard._resolve_exchange = lambda s: UsExchange.NASDAQ
    dashboard._max_order_notional_usd = Decimal("1000")

    order = {
        "env": "paper",
        "symbol": "AAPL",
        "side": "BUY",
        "qty": "1",
        "limit_price": "330",
        "confirm": "BUY 1 AAPL",
    }
    for _ in range(3):
        await dashboard.order_submit(order)

    assert len(opened) == 3, "주문마다 브로커를 새로 열어야 한다"
    assert len(closed) == 3, "주문마다 브로커를 닫아야 한다"


async def test_주문이_실패해도_브로커를_닫는다(dashboard: DashboardServer):
    """예외 경로에서 sqlite 연결이 남으면 다음 요청이 막힌다."""
    from contextlib import contextmanager

    closed: list[int] = []

    class BoomBroker:
        async def submit(self, order):  # noqa: ANN001, ANN202
            raise RuntimeError("broker down")

    @contextmanager
    def session():  # noqa: ANN202
        try:
            yield BoomBroker()
        finally:
            closed.append(1)

    dashboard._broker_factory = session
    dashboard._resolve_exchange = lambda s: UsExchange.NASDAQ
    dashboard._max_order_notional_usd = Decimal("1000")

    with pytest.raises(RuntimeError):
        await dashboard.order_submit(
            {
                "env": "paper",
                "symbol": "AAPL",
                "side": "BUY",
                "qty": "1",
                "limit_price": "330",
                "confirm": "BUY 1 AAPL",
            }
        )
    assert closed == [1]


# [막아둠] 백테스트 후 DuckDB 락 해제.
#
# `Dashboard.backtest` / `/api/backtest` 를 주석 처리했으므로 함께 막는다.
# 되살릴 때: `src/qus/web/server.py`·`service.py` 의 주석을 걷고 여기도 걷을 것.
# def test_백테스트_후_저장소를_닫는다(dashboard: DashboardServer):
#     """★ DuckDB 는 단일 writer 다. 대시보드가 락을 쥐고 있으면 CLI 가 통째로 막힌다.
#
#     실측으로 겪은 문제다 — 대시보드에서 백테스트를 한 번 돌린 뒤
#     `cli backtest` 가 "duckdb connection failed" 로 죽었다.
#     """
#     opened: list[FakeRepo] = []
#
#     def factory() -> FakeRepo:
#         repo = FakeRepo(make_bars())
#         opened.append(repo)
#         return repo
#
#     dashboard._repo_factory = factory
#     dashboard.backtest({"strategy": "sma_cross", "symbol": "AAPL", "tf": "1d"})
#
#     assert len(opened) == 1
#     assert opened[0].closed is True, "백테스트 뒤 저장소가 닫히지 않았다"
#
#
# def test_백테스트가_실패해도_저장소를_닫는다(dashboard: DashboardServer):
#     """예외 경로에서 락이 남으면 그 뒤로 아무것도 못 쓴다."""
#     opened: list[FakeRepo] = []
#
#     def factory() -> FakeRepo:
#         repo = FakeRepo([])  # 봉이 없어 ConfigError 가 난다
#         opened.append(repo)
#         return repo
#
#     dashboard._repo_factory = factory
#     with pytest.raises(ConfigError):
#         dashboard.backtest({"strategy": "sma_cross", "symbol": "AAPL", "tf": "1d"})
#
#     assert opened[0].closed is True


# [막아둠] 결과 직렬화 · 요청 검증.
#
# `Dashboard.backtest` / `/api/backtest` 를 주석 처리했으므로 함께 막는다.
# 되살릴 때: `src/qus/web/server.py`·`service.py` 의 주석을 걷고 여기도 걷을 것.
# def test_백테스트_결과의_돈은_문자열이다(dashboard: DashboardServer):
#     r = dashboard.backtest({"strategy": "sma_cross", "symbol": "AAPL", "tf": "1d"})
#     blob = service.to_json(r).decode()
#     assert '"initial_cash": "100000"' in blob
#
#
# @pytest.mark.parametrize(
#     ("body", "message"),
#     [
#         ({"symbol": "AAPL", "tf": "1d"}, "필수"),
#         ({"strategy": "sma_cross", "tf": "1d"}, "필수"),
#         ({"strategy": "sma_cross", "symbol": "AAPL", "tf": "99x"}, "타임프레임"),
#         ({"strategy": "nope", "symbol": "AAPL", "tf": "1d"}, "알 수 없는 전략"),
#         ({"strategy": "sma_cross", "symbol": "AAPL", "tf": "1d", "cash": "0"}, "cash"),
#         ({"strategy": "sma_cross", "symbol": "AAPL", "tf": "1d", "cash": "abc"}, "cash"),
#         ({"strategy": "sma_cross", "symbol": "AAPL", "tf": "1d", "from": "07/24"}, "날짜"),
#         ({"strategy": "sma_cross", "symbol": "AAPL", "tf": "1d", "params": []}, "params"),
#     ],
# )
# def test_잘못된_백테스트_요청은_거부된다(dashboard: DashboardServer, body, message):
#     with pytest.raises(ConfigError, match=message):
#         dashboard.backtest(body)


def test_봉이_없으면_받아서_다시_시도한다(tmp_path: Path, dashboard: DashboardServer):
    """★ 차트는 저장된 봉만 쓴다. 없으면 **받아서 다시 시도한다.**

    사람이 데이터 탭에 먼저 다녀와야 하는 것은 "고를 수 있는데 안 되는" 상태다.

    예전에는 백테스트로 이 경로를 확인했다. 백테스트를 막은 뒤로는 `_autofetch`
    를 쓰는 **차트**로 확인한다 — 검증 대상(자동 수집)은 그대로다.
    """
    calls: list = []

    class Vendor(FakeVendor):
        async def fetch(self, symbol, tf, start, end):  # noqa: ANN001, ANN201
            calls.append(symbol)
            return await super().fetch(symbol, tf, start, end)

    dashboard._repo_factory = lambda: FakeRepo([])  # 받아도 비어 있는 저장소
    dashboard._vendor_factory = lambda tf: Vendor(count=0)

    # 받고도 없으면 그대로 실패한다 — 무한히 다시 받지 않는다.
    with pytest.raises(ConfigError, match="저장된 봉이 없다") as exc:
        dashboard.chart("ZZZZ", Timeframe.D1, limit=100)
    assert exc.value.code == "no_bars"
    assert calls == ["ZZZZ"], "한 번만 받아야 한다"
    assert "data sync" not in str(exc.value)


# ----------------------------------------------------------------------
# HTTP 왕복
# ----------------------------------------------------------------------
class running:
    """포트 0 으로 띄우고 실제 주소를 돌려주는 컨텍스트 매니저."""

    def __init__(self, dashboard: DashboardServer) -> None:
        self._dash = dashboard

    def __enter__(self) -> str:
        self._httpd = serve(self._dash, host="127.0.0.1", port=0)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        host, port = self._httpd.server_address[0], self._httpd.server_address[1]
        return f"http://{host}:{port}"

    def __exit__(self, *exc: object) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


def get(url: str) -> object:
    with urlopen(url, timeout=10) as res:  # noqa: S310 - 우리가 띄운 루프백 서버다
        return json.loads(res.read().decode("utf-8"))


def post(url: str, body: dict) -> object:
    req = Request(  # noqa: S310 - 루프백
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(req, timeout=30) as res:  # noqa: S310
        return json.loads(res.read().decode("utf-8"))


def test_JS_문자열에_생짜_개행이_없다():
    """★ 실측 버그: 파이썬이 `\\n` 을 해석해 JS 문자열 안에 진짜 개행을 넣었다.

    `alert("실패\\n\\n" + e)` 가 파이썬 문자열이라 개행 두 개로 바뀌었고, JS 는
    따옴표 문자열 안의 생짜 개행을 문법 오류로 본다. **스크립트 전체가 파싱에
    실패해 탭 버튼조차 동작하지 않았다** — 한 글자가 화면을 통째로 죽인 것이다.

    따옴표(`"` / `'`) 개수가 홀수인 줄을 찾아 잡는다. 백틱 템플릿 리터럴은
    여러 줄이 정상이므로 검사하지 않는다.
    """
    from qus.web.page import PAGE_HTML

    js = PAGE_HTML.split("<script>")[1].split("</script>")[0]
    offenders: list[str] = []
    for lineno, line in enumerate(js.split("\n"), 1):
        # 정규식 리터럴이 있는 줄은 따옴표 세는 것이 의미 없다(esc 함수).
        if "replace(/" in line or "{c}" in line or '"&"' in line:
            continue
        for quote in ('"', "'"):
            count = line.count(quote) - line.count("\\" + quote)
            if count % 2:
                offenders.append(f"{lineno}: {line.strip()[:70]}")
                break
    assert not offenders, "따옴표가 닫히지 않은 줄(=JS 문법 오류):\n" + "\n".join(offenders)


def test_HTML_페이지가_뜬다(dashboard: DashboardServer):
    with running(dashboard) as base, urlopen(f"{base}/", timeout=10) as res:  # noqa: S310
        html = res.read().decode("utf-8")
    assert "qus dashboard" in html
    # 요청된 탭이 전부 있어야 한다
    for tab in ("live", "paper", "chart", "builder", "backtest", "data", "catalog", "reports"):
        assert f'data-tab="{tab}"' in html, f"{tab} 탭이 없다"
    # 자동매매는 그룹 단위이며 게이트가 있다는 것을 화면이 말해야 한다
    assert "게이트를 통과하지 못하면 시작되지 않는다" in html


def test_읽기_API_들이_전부_응답한다(dashboard: DashboardServer):
    with running(dashboard) as base:
        for path in (
            "/api/overview",
            "/api/strategies",
            "/api/exchanges",
            "/api/universe",
            "/api/data",
            "/api/portfolio",
            "/api/orders",
            "/api/fills",
            "/api/reports",
        ):
            payload = get(f"{base}{path}")
            assert payload is not None, path


# [막아둠] 백테스트 HTTP 왕복 · 400 응답.
#
# `Dashboard.backtest` / `/api/backtest` 를 주석 처리했으므로 함께 막는다.
# 되살릴 때: `src/qus/web/server.py`·`service.py` 의 주석을 걷고 여기도 걷을 것.
# def test_백테스트_HTTP_왕복(dashboard: DashboardServer):
#     with running(dashboard) as base:
#         r = post(
#             f"{base}/api/backtest",
#             {
#                 "strategy": "sma_cross",
#                 "symbol": "AAPL",
#                 "tf": "1d",
#                 "params": {"fast": 3, "slow": 6},
#             },
#         )
#         assert r["fills"] > 0
#         # 만들어진 리포트를 그대로 받아올 수 있어야 한다
#         with urlopen(f"{base}/reports/{r['report']}", timeout=10) as res:  # noqa: S310
#             assert b"<html" in res.read()[:400].lower()
#
#
# def test_잘못된_요청은_400(dashboard: DashboardServer):
#     with running(dashboard) as base:
#         with pytest.raises(HTTPError) as exc:
#             post(f"{base}/api/backtest", {"symbol": "AAPL"})
#         assert exc.value.code == 400


def test_없는_경로는_404(dashboard: DashboardServer):
    with running(dashboard) as base:
        with pytest.raises(HTTPError) as exc:
            get(f"{base}/api/nope")
        assert exc.value.code == 404


def test_리포트_경로_탈출을_막는다(dashboard: DashboardServer, tmp_path: Path):
    """`..` 로 리포트 디렉터리 밖 파일을 읽을 수 없어야 한다."""
    secret = tmp_path / "secret.html"
    secret.write_text("<html>should not be served</html>", encoding="utf-8")
    dashboard.report_dir.mkdir(parents=True, exist_ok=True)

    with running(dashboard) as base:
        with pytest.raises(HTTPError) as exc:
            urlopen(f"{base}/reports/..%2Fsecret.html", timeout=10)  # noqa: S310
        assert exc.value.code in (403, 404)


def test_html_이_아닌_파일은_서빙하지_않는다(dashboard: DashboardServer):
    dashboard.report_dir.mkdir(parents=True, exist_ok=True)
    (dashboard.report_dir / "notes.txt").write_text("x", encoding="utf-8")
    with running(dashboard) as base:
        with pytest.raises(HTTPError) as exc:
            urlopen(f"{base}/reports/notes.txt", timeout=10)  # noqa: S310
        assert exc.value.code == 404


# ----------------------------------------------------------------------
# 전략 빌더 메타 — TA-Lib 함수 노출 (옵션 B ③)
# ----------------------------------------------------------------------
def test_메타에_TA_Lib_구역이_있다():
    """UI 가 함수 목록을 하드코딩하지 않게 서버가 알려준다."""
    meta = service.rule_meta()
    assert "talib" in meta
    assert set(meta["talib"]) == {"available", "groups", "functions"}


def test_메타의_기존_13개는_그대로다():
    """TA-Lib 을 더해도 `IndicatorSet` 목록이 바뀌면 안 된다 (D-010 의 약속)."""
    meta = service.rule_meta()
    assert len(meta["indicators"]) == 13
    assert "rsi" in meta["indicators"]


def test_TA_Lib_미설치면_비활성으로_나간다(monkeypatch: pytest.MonkeyPatch):
    """★ 화면이 그 종류를 숨길 근거다. 목록만 비우면 빈 드롭다운이 남는다."""
    monkeypatch.setattr(service, "optional_talib", lambda: None)
    talib_meta = service.rule_meta()["talib"]
    assert talib_meta["available"] is False
    assert talib_meta["functions"] == []
    assert talib_meta["groups"] == []


def test_메타는_JSON_으로_나갈_수_있다():
    """대시보드 응답은 `to_json` 을 거친다. OrderedDict 등이 섞이면 여기서 터진다."""
    blob = service.to_json(service.rule_meta())
    assert json.loads(blob.decode("utf-8"))["talib"] is not None


def test_지표_목록이_하나로_합쳐져_있다():
    """★ 예전에는 종류를 "TA-Lib 함수"로 바꿔야 99개가 나왔다.

    사용자가 그 단계를 못 찾으면 지표가 13개뿐인 것과 같다. 있는 것을 못 찾으면
    없는 것이다 — 그래서 한 목록에 `<optgroup>` 으로 담는다.
    """
    from qus.web.page import PAGE_HTML

    assert "function indicatorOptions()" in PAGE_HTML
    assert "<optgroup" in PAGE_HTML
    # 값 접두사로 종류가 갈린다. 사용자는 그 구분을 몰라도 된다.
    assert 'value="indicator:${esc(i)}"' in PAGE_HTML
    assert 'value="talib:${esc(f.name)}"' in PAGE_HTML
    assert "function splitPick(" in PAGE_HTML
    assert "-taout" in PAGE_HTML  # 다중 출력 성분은 여전히 따로 고른다


def test_종류_드롭다운에_TA_Lib_이_따로_없다():
    """합쳤으므로 "TA-Lib 함수" 종류는 사라져야 한다 — 두 곳에 있으면 헷갈린다."""
    from qus.web.page import PAGE_HTML

    assert '<option value="talib">' not in PAGE_HTML


def test_화면이_지표와_전략을_구분해_말한다():
    """지표를 추가해도 전략이 저절로 생기지 않는다 — 사용자가 여러 번 물은 지점이다."""
    from qus.web.page import PAGE_HTML

    assert "전략이 저절로 생기지는 않는다" in PAGE_HTML


def test_JS_가_실제로_파싱된다():
    """★ 위의 따옴표 세기는 휴리스틱이라 양방향으로 틀린다.

    실제로 겪었다: 줄바꿈된 템플릿 리터럴(유효한 JS)이 따옴표 홀수로 잡혔고,
    반대로 괄호가 안 맞는 종류의 문법 오류는 따옴표를 세도 안 걸린다.
    `node` 가 있으면 진짜 파서로 검사한다 — 이 페이지는 JS 문법 오류 하나로
    탭 버튼까지 죽은 전례가 두 번 있다.

    위의 휴리스틱 테스트는 지운다기보다 남겨 둔다: 실패 메시지가 어느 줄인지
    바로 알려주고, `node` 없는 환경에서도 돈다.
    """
    import shutil
    import subprocess
    import tempfile

    node = shutil.which("node")
    if node is None:
        pytest.skip("node 가 없다 (따옴표 휴리스틱 테스트가 대신 지킨다)")

    from qus.web.page import PAGE_HTML

    js = PAGE_HTML.split("<script>")[1].split("</script>")[0]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "page.js"
        path.write_text(js, encoding="utf-8")
        done = subprocess.run(  # noqa: S603 - 우리가 만든 임시 파일을 우리 node 로 검사한다
            [node, "--check", str(path)],
            capture_output=True,
            text=True,
            timeout=60,
        )
    assert done.returncode == 0, f"JS 문법 오류:\n{done.stderr}"


# ----------------------------------------------------------------------
# 봉 받기 (화면에서 새 종목을 쓸 수 있게)
# ----------------------------------------------------------------------
class FakeVendor:
    """봉을 만들어 주는 가짜 벤더. 네트워크 없이 수집 경로를 검증한다."""

    name = "fake"

    def __init__(self, count: int = 5) -> None:
        self.count = count
        self.calls: list[tuple] = []

    def supports(self, tf) -> bool:  # noqa: ANN001
        return True

    async def fetch(self, symbol, tf, start, end):  # noqa: ANN001, ANN201
        self.calls.append((symbol, tf, start, end))
        return [
            Bar(
                symbol=symbol,
                ts=start + _days(i),
                tf=tf,
                open=D("100"),
                high=D("101"),
                low=D("99"),
                close=D("100"),
                volume=D("1000"),
            )
            for i in range(self.count)
        ]


class RecordingRepo(FakeRepo):
    def __init__(self) -> None:
        super().__init__([])
        self.upserted: list = []

    def last_ts(self, symbol: str, tf: Timeframe):  # noqa: ANN201
        return None

    def upsert(self, bars, source: str) -> int:  # noqa: ANN001
        self.upserted = list(bars)
        return len(self.upserted)


def test_봉을_받아_저장한다():
    repo, vendor = RecordingRepo(), FakeVendor(count=7)
    out = service.sync_bars(
        "tsla", Timeframe.D1, repo=repo, vendor=vendor, now=NOW, from_date="2026-01-01"
    )
    assert out["symbol"] == "TSLA"  # 대문자로 정규화
    assert (out["fetched"], out["stored"]) == (7, 7)
    assert len(repo.upserted) == 7


def test_진행_중인_봉은_받지_않는다():
    """★ 미확정 봉이 저장되면 그 봉으로 지표가 계산되고 다음 실행에서 값이 달라진다."""
    repo, vendor = RecordingRepo(), FakeVendor()
    service.sync_bars(
        "AAPL", Timeframe.D1, repo=repo, vendor=vendor, now=NOW, from_date="2026-01-01"
    )
    _, _, _, end = vendor.calls[0]
    assert end <= NOW
    assert end.hour == 0 and end.minute == 0  # 일봉 경계로 잘렸다


def test_이어받기는_마지막_봉_다음부터():
    """매번 10년치를 다시 받지 않는다."""

    class HasBars(RecordingRepo):
        def last_ts(self, symbol: str, tf: Timeframe):  # noqa: ANN201
            return datetime(2026, 7, 20, tzinfo=UTC)

    repo, vendor = HasBars(), FakeVendor()
    service.sync_bars("AAPL", Timeframe.D1, repo=repo, vendor=vendor, now=NOW)
    start = vendor.calls[0][2]
    assert start == datetime(2026, 7, 21, tzinfo=UTC)


def test_이미_최신이면_받지_않는다():
    class UpToDate(RecordingRepo):
        def last_ts(self, symbol: str, tf: Timeframe):  # noqa: ANN201
            return NOW

    repo, vendor = UpToDate(), FakeVendor()
    out = service.sync_bars("AAPL", Timeframe.D1, repo=repo, vendor=vendor, now=NOW)
    assert out["fetched"] == 0
    assert vendor.calls == []


def test_빈_심볼은_거부된다():
    with pytest.raises(ConfigError):
        service.sync_bars("  ", Timeframe.D1, repo=RecordingRepo(), vendor=FakeVendor(), now=NOW)


def test_수집_경로가_POST_목록에_있다():
    """주문과 무관하다 — 시세를 읽어 로컬 파일에 쓸 뿐이다."""
    from qus.web.server import POST_ROUTES

    assert "/api/data/sync" in POST_ROUTES


def test_화면에_봉_받기_폼과_자동완성이_있다():
    """★ 고를 수 있는데 안 되는 것이 가장 나쁘다 — 받는 방법이 화면에 있어야 한다."""
    from qus.web.page import PAGE_HTML

    assert 'id="dl-form"' in PAGE_HTML
    assert "/api/data/sync" in PAGE_HTML
    # 심볼 입력칸에 자동완성이 붙는다. 전략 만들기는 심볼을 아예 묻지 않고
    # (`test_화면에_심볼_입력칸이_없다`), 백테스트 실행은 자바로 넘어가 없어졌다.
    for target in ('$("ch-symbol")', '$("dl-symbol")'):
        assert f"attachSuggest({target}" in PAGE_HTML, target


def test_쉼표_목록은_앞_조각을_보존한다():
    """★ datalist 는 값을 통째로 바꾼다. 그대로 두면 고르는 순간 앞 종목이 날아간다."""
    from qus.web.page import PAGE_HTML

    assert 'lastIndexOf(",")' in PAGE_HTML


# ----------------------------------------------------------------------
# 봉이 없을 때 — 그 자리에서 받게 한다
# ----------------------------------------------------------------------
def test_봉이_없으면_기계가_읽을_표식이_붙는다():
    """★ 화면이 오류 **문구를 파싱하지 않게** 한다. 문구를 고치면 조용히 깨진다."""
    exc = service.no_bars_error("TSLA", Timeframe.D1, "2023-05-22~2024-08-23")
    assert exc.code == "no_bars"
    assert exc.symbol == "TSLA"
    assert exc.tf == "1d"


def test_봉이_없다는_안내가_CLI_를_가리키지_않는다():
    """화면에서 종목을 고르게 해 놓고 해결책은 터미널에 있다고 말하지 않는다."""
    exc = service.no_bars_error("TSLA", Timeframe.D1)
    assert "data sync" not in str(exc)


# [막아둠] 봉 없음 표식 (HTTP 왕복).
#
# `Dashboard.backtest` / `/api/backtest` 를 주석 처리했으므로 함께 막는다.
# 되살릴 때: `src/qus/web/server.py`·`service.py` 의 주석을 걷고 여기도 걷을 것.
# def test_백테스트가_봉_없음_표식을_돌려준다(dashboard: DashboardServer):
#     """받아도 없으면 표식이 실려 나간다 — 화면이 버튼을 띄울 근거다."""
#     import urllib.error
#
#     with running(dashboard) as base:
#         with pytest.raises(urllib.error.HTTPError) as exc:
#             post(
#                 f"{base}/api/backtest",
#                 {"strategy": "sma_cross", "symbol": "NOSUCH", "tf": "1d", "cash": "100000"},
#             )
#         payload = json.loads(exc.value.read().decode("utf-8"))
#     assert payload["code"] == "no_bars"
#     assert payload["symbol"] == "NOSUCH"
#     assert payload["tf"] == "1d"


def test_화면이_봉_없음에_받기_버튼을_띄운다():
    from qus.web.page import PAGE_HTML

    assert "function noBarsBox(" in PAGE_HTML
    assert 'err.code !== "no_bars"' in PAGE_HTML
    # 이제 차트에서만 쓴다 — 백테스트 실행이 자바로 넘어가면서 그쪽 호출부가 없어졌다.
    assert PAGE_HTML.count("noBarsBox(err)") == 1


def test_조건의_오른쪽_기본값은_상수다():
    """★ 양쪽 다 지표로 두면 `adx < adx` 로 시작한다 — 절대 걸리지 않는 규칙이고
    "지표를 두 개 골라야 하나"로 읽힌다. 흔한 조건은 `지표 < 상수`(RSI < 30)다."""
    from qus.web.page import PAGE_HTML

    assert 'const"${right ? " selected" : ""}' in PAGE_HTML
    assert 'const" size="6" value="${right ? 30 : 0}"' in PAGE_HTML


def test_조건_한_줄이_무엇인지_화면이_말한다():
    from qus.web.page import PAGE_HTML

    assert "왼쪽 [연산자] 오른쪽" in PAGE_HTML


# ----------------------------------------------------------------------
# 계좌 탭 (예수금·보유종목·수익률) — 읽기 전용. 브로커를 열되 조회만 한다.
# ----------------------------------------------------------------------
def _account_broker():  # noqa: ANN202
    """계좌 조회만 하는 가짜 브로커 세션."""
    from contextlib import contextmanager
    from datetime import datetime as _dt

    from qus.adapters.kis import codec

    opened: list[int] = []

    class AccountBroker:
        async def balance_detail(self):  # noqa: ANN202
            return [
                codec.BalanceRow(
                    symbol="AAPL",
                    name="애플",
                    qty=Decimal("10"),
                    sellable_qty=Decimal("10"),
                    avg_price=Decimal("150"),
                    last_price=Decimal("200"),
                    eval_amount=Decimal("2000"),
                    pnl_amount=Decimal("500"),
                    pnl_pct=Decimal("33.33"),
                    currency="USD",
                    exchange="NASD",
                    as_of=_dt(2026, 7, 24, 18, 0, tzinfo=UTC),
                )
            ]

        async def cash_detail(self):  # noqa: ANN202
            return [
                codec.CurrencyCash(
                    currency="USD",
                    deposit=Decimal("5000.05"),
                    available=Decimal("4800"),
                    withdrawable=Decimal("4000"),
                    exchange_rate=Decimal("1469.40"),
                )
            ]

    @contextmanager
    def session():  # noqa: ANN202
        opened.append(1)
        yield AccountBroker()

    return session, opened


async def test_계좌_조회가_예수금과_수익률을_돌려준다(dashboard: DashboardServer):
    session, _ = _account_broker()
    dashboard._broker_factory = session

    result = await dashboard.account("paper")

    assert result["available"] is True
    assert result["cash"][0]["deposit"] == Decimal("5000.05")
    assert result["positions"][0]["pnl_pct"] == Decimal("33.33")
    assert result["totals"][0]["pnl_amount"] == Decimal("500")


async def test_다른_환경_계좌는_브로커를_열지도_않는다(dashboard: DashboardServer):
    """★ KIS_ENV=paper 인데 실전 탭을 열면 모의 잔고가 '실전' 제목 아래 찍힌다."""
    session, opened = _account_broker()
    dashboard._broker_factory = session

    result = await dashboard.account("live")

    assert result["available"] is False
    assert opened == [], "브로커를 만들면 토큰까지 발급된다"


async def test_브로커가_없으면_이유를_담아_돌려준다(dashboard: DashboardServer):
    """계좌를 못 본다고 게이트·그룹까지 안 보이면 화면을 쓸 수 없다."""
    result = await dashboard.account("paper")  # broker_factory 없음

    assert result["available"] is False
    assert "브로커" in result["reason"]
    assert result["positions"] == []


def test_계좌_API_는_브로커가_없어도_200_이다(dashboard: DashboardServer):
    with running(dashboard) as base:
        payload = get(f"{base}/api/account?env=paper")
    assert payload["available"] is False


def test_계좌_API_는_비밀을_싣지_않는다(dashboard: DashboardServer):
    """계좌 화면은 토큰·앱키를 다루는 경로라 한 번 더 확인한다."""
    session, _ = _account_broker()
    dashboard._broker_factory = session
    with (
        running(dashboard) as base,
        urlopen(f"{base}/api/account?env=paper", timeout=10) as res,  # noqa: S310
    ):
        raw = res.read().decode()
    for secret in ("appkey", "appsecret", "authorization", "Bearer"):
        assert secret not in raw


def test_계좌_블록이_두_탭에_똑같이_들어간다():
    """★ 두 벌로 두면 '모의에는 보이는데 실전에는 없는' 칸이 생긴다."""
    from qus.web.page import PAGE_HTML

    for env in ("live", "paper"):
        assert f'data-account-refresh="{env}"' in PAGE_HTML
        assert f'id="{env}-account"' in PAGE_HTML
        assert f'id="{env}-positions"' in PAGE_HTML
    # 치환이 남아 있으면 화면에 중괄호가 그대로 찍힌다
    assert "{ACCOUNT_BLOCK" not in PAGE_HTML
    assert "{ENV}" not in PAGE_HTML


def test_계좌_화면이_예수금과_수익률_칸을_가진다():
    from qus.web.page import PAGE_HTML

    for header in ("예수금", "사용가능", "평가손익", "수익률", "현재가", "평단"):
        assert header in PAGE_HTML, header


def test_예수금과_사용가능의_차이를_화면이_설명한다():
    """숫자 두 개를 나란히 놓고 설명이 없으면 사람이 큰 쪽으로 주문 크기를 정한다."""
    from qus.web.page import PAGE_HTML

    assert "지금 주문에" in PAGE_HTML
    assert "미결제 매수가 있으면" in PAGE_HTML


def test_표시_헬퍼가_실제로_동작한다():
    """★ 돈을 화면에 찍는 로직은 정규식 하나로 망가진다.

    `node --check` 는 문법만 본다. 여기서는 헬퍼 구간만 떼어 **실행**해 본다:
    `trim` 이 뒤의 0 만 지우고 반올림하지 않는지, 손익 색이 뒤집히지 않는지.
    실제 KIS 응답에서 온 값들을 그대로 쓴다 (실측 2026-07-27).
    """
    import json
    import shutil
    import subprocess
    import tempfile

    node = shutil.which("node")
    if node is None:
        pytest.skip("node 가 없다")

    from qus.web.page import PAGE_HTML

    start = "// ==== 표시 헬퍼 시작"
    end = "// ==== 표시 헬퍼 끝 ===="
    assert start in PAGE_HTML and end in PAGE_HTML, "헬퍼 구간 표식이 사라졌다"
    helpers = PAGE_HTML[PAGE_HTML.index(start) : PAGE_HTML.index(end)]

    cases = [
        # (입력, trim 결과, 손익 색)
        ["324.770000", "324.77", "up"],
        ["1466.30000000", "1466.3", "up"],
        ["0.000000", "0", ""],
        ["-0.010500", "-0.0105", "down"],
        ["320.1300", "320.13", "up"],
        ["1", "1", "up"],  # 정수는 그대로
        ["-7.70", "-7.7", "down"],
        ["", "", ""],  # 빈 값에도 안 죽는다
    ]
    script = (
        helpers
        + "\nconst cases = "
        + json.dumps(cases, ensure_ascii=False)
        + ";\n"
        + "console.log(JSON.stringify(cases.map(c => [trim(c[0]), pnlCls(c[0])])));\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "helpers.js"
        path.write_text(script, encoding="utf-8")
        done = subprocess.run(  # noqa: S603 - 우리가 만든 임시 파일을 우리 node 로 실행한다
            [node, str(path)], capture_output=True, text=True, timeout=60
        )
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout)
    assert got == [[c[1], c[2]] for c in cases]


def test_첫_화면에_탭_하나가_이미_열려_있다():
    """★ 실측 버그 ★ 페이지를 열면 nav 만 보이고 본문이 통째로 비어 있었다.

    CSS 가 `section { display: none } section.on { display: block }` 인데 `on` 을
    붙이는 곳이 nav 클릭 핸들러뿐이라, **아무 탭도 누르지 않은 첫 화면**에는
    아무 섹션도 열리지 않았다. 버튼만 선택된 것처럼 보여서 "화면이 고장났나"가
    된다 (계좌·게이트 전부 안 보인다).

    선택된 버튼과 열린 섹션은 **같은 탭**이어야 한다.
    """
    import re

    from qus.web.page import PAGE_HTML

    buttons = re.findall(r'<button data-tab="(\w+)"([^>]*)>', PAGE_HTML)
    on_tabs = [tab for tab, attrs in buttons if 'class="on"' in attrs]
    assert on_tabs == ["live"], f"처음 선택된 탭이 하나가 아니다: {on_tabs}"

    sections = re.findall(r'<section id="(\w+)"([^>]*)>', PAGE_HTML)
    open_sections = [sid for sid, attrs in sections if 'class="on"' in attrs]
    assert open_sections == on_tabs, (
        f"선택된 버튼({on_tabs})과 열린 섹션({open_sections})이 다르다 — 첫 화면이 빈다"
    )


# ----------------------------------------------------------------------
# 그룹 폼의 전략 목록 — 방금 만든 전략이 보여야 한다
# ----------------------------------------------------------------------
def test_전략_목록을_탭_열_때마다_다시_받는다():
    """★ 실측 버그 ★ 대시보드를 켠 뒤 전략을 만들고 그룹 탭으로 돌아오면,
    목록에 예전 것만 남아 **방금 만든 전략을 고를 수 없었다.**

    `wireGroupForm` 이 `dataset.wired` 로 한 번만 돌면서 그 안에서 목록을 받았기
    때문이다. 새로고침해야만 나타났다 — 화면에서 만든 것이 화면에서 안 보이면
    사용자는 자기 전략이 저장되지 않았다고 생각한다.

    배선은 한 번, 목록은 매번이어야 하므로 **early return 보다 앞에서** 받는다.
    """
    from qus.web.page import PAGE_HTML

    body = PAGE_HTML[PAGE_HTML.index("async function wireGroupForm") :]
    body = body[: body.index("\n}\n")]
    refresh = body.index("refreshPresets(form)")
    guard = body.index("dataset.wired")
    assert refresh < guard, "목록 갱신이 배선 가드 뒤에 있으면 다시 낡는다"


def test_티커_행이_폼에서_전략_목록을_읽는다():
    """클로저로 붙들면 나중에 추가한 행이 낡은 목록을 갖게 된다."""
    from qus.web.page import PAGE_HTML

    assert "tickerRow(presetsOf(form))" in PAGE_HTML
    assert "addTickerRow(form, presets)" not in PAGE_HTML, "옛 시그니처가 남아 있다"


def test_미검증_전략도_목록에_보인다():
    """숨기면 "내가 만든 전략이 왜 없지"가 된다. 대신 시작이 막힌다고 적는다."""
    from qus.web.page import PAGE_HTML

    assert "미검증(시작 불가)" in PAGE_HTML


def test_전략이_없으면_어디서_만드는지_알려준다():
    from qus.web.page import PAGE_HTML

    assert '전략이 없다 — "전략 만들기" 탭에서 먼저 만들 것' in PAGE_HTML


def test_전략_선택이_여러_개임을_알려준다():
    """`multiple` 은 보기만 해서는 알 수 없다. 두 줄짜리 상자면 더욱 그렇다."""
    from qus.web.page import PAGE_HTML

    assert "여러 개 고를 수 있다" in PAGE_HTML
    assert 'data-t="presets" multiple size="5"' in PAGE_HTML


def _run_helpers(expr: str) -> object:
    """페이지의 "표시 헬퍼" 구간을 떼어 node 로 실행하고 `expr` 의 값을 돌려준다."""
    import json
    import shutil
    import subprocess
    import tempfile

    node = shutil.which("node")
    if node is None:
        pytest.skip("node 가 없다")

    from qus.web.page import PAGE_HTML

    start = "// ==== 표시 헬퍼 시작"
    end = "// ==== 표시 헬퍼 끝 ===="
    helpers = PAGE_HTML[PAGE_HTML.index(start) : PAGE_HTML.index(end)]
    script = helpers + f"\nconsole.log(JSON.stringify({expr}));\n"
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "helpers.js"
        path.write_text(script, encoding="utf-8")
        done = subprocess.run(  # noqa: S603 - 우리가 만든 임시 파일을 우리 node 로 실행한다
            [node, str(path)],
            capture_output=True,
            text=True,
            # node 는 UTF-8 로 찍는데 윈도우 기본은 cp949 다. 한글 라벨이 들어오면
            # 디코딩에서 죽는다 — 실제로 그렇게 실패했다.
            encoding="utf-8",
            timeout=60,
        )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_전략_목록_옵션이_실제로_만들어진다():
    """검증 여부·TF 가 이름에 나타나는지 **실행해서** 본다.

    TF 를 붙이는 이유: 티커 TF 와 전략 TF 가 다르면 그룹이 시작되지 않는데
    이름만으로는 알 수 없다.
    """
    html = _run_helpers(
        "presetOptions(["
        '{name: "rsi-dip", label: "RSI 눌림목 매수", timeframe: "1d", validated: true,'
        ' backtest: {source: "java"}},'
        '{name: "cc", label: "CCC", timeframe: "5m", validated: false}])'
    )
    assert isinstance(html, str)
    assert '<option value="rsi-dip">RSI 눌림목 매수 · 1d</option>' in html
    assert '<option value="cc">CCC · 5m — 미검증(시작 불가)</option>' in html


def test_출처_없는_검증은_시작_불가라고_적는다():
    """★ 게이트 5 가 막을 것을 목록에서 미리 알려 준다.

    없앤 파이썬 엔진의 기록으로 "검증됨"이라고 보여 주면, 사용자가 그룹에 넣고
    시작 버튼을 눌러서야 막힌다.
    """
    html = _run_helpers(
        "presetOptions(["
        '{name: "old", label: "옛 전략", timeframe: "1d", validated: true,'
        " backtest: {fills: 10}}])"
    )

    assert "출처 없음(시작 불가" in html
    assert "자바에서 다시 검증" in html


def test_전략이_없으면_옵션도_비어_있다():
    """빈 문자열이어야 호출부의 `||` 안내문이 나온다."""
    assert _run_helpers("presetOptions([])") == ""


def test_전략_이름의_HTML_은_이스케이프된다():
    """이름은 사용자가 정한다. 그대로 끼우면 목록이 깨진다."""
    html = _run_helpers(
        'presetOptions([{name: "x", label: "<b>&hi</b>", timeframe: "", validated: true}])'
    )
    assert "<b>" not in html
    assert "&lt;b&gt;&amp;hi&lt;/b&gt;" in html


def test_계좌_화면이_주문가능금액을_먼저_보여준다():
    """★ 실측 보고 ★ 외화예수금 0 · 주문가능금액 $99,335 인 계좌를 보고
    "잔고가 0으로 나온다"는 보고를 받았다. 사람이 "잔고"라고 부르는 숫자는
    예수금이 아니라 주문가능금액이므로, 그것을 맨 위에 크게 둔다."""
    from qus.web.page import PAGE_HTML

    assert "주문가능금액" in PAGE_HTML
    assert "orderableBox(a.orderable)" in PAGE_HTML
    # 조회 실패해도 화면이 그 사실을 말해야 한다
    assert "주문가능금액을 조회하지 못했다" in PAGE_HTML


def test_종료일_안내가_실제_동작과_맞는다():
    """★ 실측 ★ 화면이 "하루만 돌리려면 시작·종료를 같은 날로" 라고 안내했는데,
    그렇게 만든 그룹은 **단 하루도 매수하지 못한다** (종료일부터 새 진입이 막힌다).
    사용자가 안내대로 설정하고 하루를 날렸다."""
    from qus.web.page import PAGE_HTML

    assert "하루만 돌리려면 시작·종료를 같은 날로" not in PAGE_HTML, "틀린 안내가 남아 있다"
    assert "종료일은" in PAGE_HTML and "정리하는 날" in PAGE_HTML
    assert "다음 날" in PAGE_HTML


def test_확인_창이_오늘_매수_가능한지_알려준다():
    """게이트 통과 = 오늘 매수 가능, 이 아니다. 그 차이를 화면이 말해야 한다."""
    from qus.web.page import PAGE_HTML

    assert "c.entry_open" in PAGE_HTML
    assert "오늘 새로 매수할 수 있는 티커가 없다" in PAGE_HTML


# ----------------------------------------------------------------------
# 백테스트는 자바가 한다 — 화면에서 실행 입구를 닫았다
# ----------------------------------------------------------------------
def test_화면에_백테스트_실행_폼이_없다():
    """★ 전략 탐색·검증은 자바가 맡는다. 파이썬 백테스트에는 리스크 계층이 없어
    같은 전략도 다르게 나오므로, 그 결과로 자동매매를 돌리면 자바에서 본 것과
    다른 것을 실행하게 된다."""
    from qus.web.page import PAGE_HTML

    for gone in ('id="bt-form"', 'id="bt-strategy"', 'id="bt-params"', 'id="bt-cash"'):
        assert gone not in PAGE_HTML, gone
    assert '/api/backtest"' not in PAGE_HTML, "화면이 아직 백테스트를 부른다"


def test_왜_없는지_화면이_설명한다():
    """기능이 사라진 이유를 화면이 말하지 않으면 고장으로 읽힌다."""
    from qus.web.page import PAGE_HTML

    assert "백테스트는 자바 프로그램에서 한다" in PAGE_HTML
    # 지운 게 아니라 막아둔 것이라는 사실이 화면에 있어야 한다 — 없으면
    # "예전에 있던 기능이 사라졌다"로만 읽힌다.
    assert "주석 처리" in PAGE_HTML
    # 전략이 규칙대로 매매하는지는 무엇이 보증하는지도 알려 준다.
    assert "test_live_execution.py" in PAGE_HTML


def test_가져오기_폼은_남아_있다():
    """게이트 5를 통과시킬 유일한 경로다. 같이 사라지면 아무것도 못 돌린다."""
    from qus.web.page import PAGE_HTML

    assert 'id="imp-form"' in PAGE_HTML
    assert "/api/presets/import-backtest" in PAGE_HTML
