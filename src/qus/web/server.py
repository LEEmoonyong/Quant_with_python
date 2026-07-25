"""대시보드 HTTP 서버 — 표준 라이브러리만 쓴다.

FastAPI/uvicorn 을 넣지 않는 이유: 이건 **로컬에서 혼자 보는 화면**이고, 동시
접속도 인증도 필요 없다. 의존성을 늘리는 만큼의 값을 하지 않는다 (D-010·D-014 와
같은 판단). `ThreadingHTTPServer` 로 충분하며, 백테스트가 도는 동안에도 다른
탭이 멈추지 않는다.

## 라우팅

```
GET  /                  대시보드 HTML (한 장)
GET  /api/overview      게이트·시장·설정 요약
GET  /api/strategies    등록된 전략 + 파라미터 선언
GET  /api/exchanges     심볼→거래소 매핑
GET  /api/universe      유니버스 그룹
GET  /api/data          저장된 봉
GET  /api/portfolio     엔진 스냅샷(포지션·현금)
GET  /api/orders        미체결·UNKNOWN 주문
GET  /api/fills         체결 기록
GET  /api/reports       리포트 목록
GET  /api/symbols/search?q=  Yahoo 심볼 검색 + 거래소 자동 확인
POST /api/symbols/add   확인된 심볼을 config/exchanges.yaml 에 등록
POST /api/backtest      백테스트 실행
GET  /reports/<name>    리포트 HTML 서빙
```

**주문 엔드포인트는 없다.** 페이퍼/실전 세션 시작·중지도 없다 (패키지 docstring).
쓰기는 위 POST 둘뿐이며, 어느 쪽도 매매를 시작하지 않는다.
"""

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import structlog

from qus.config import Secrets
from qus.core.errors import QusError
from qus.core.models import Timeframe
from qus.web import service
from qus.web.page import PAGE_HTML

log = structlog.get_logger(__name__)

#: 외부에 노출하지 않는다. 계좌 상태가 보이는 화면이다 (패키지 docstring).
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765

#: 리포트 HTML 최대 크기. 그 이상이면 브라우저가 어차피 버거워한다.
_MAX_REPORT_BYTES = 64 * 1024 * 1024


class DashboardServer:
    """대시보드가 필요로 하는 것들을 묶어 둔 배선 객체.

    전부 주입받으므로 테스트가 가짜를 넣어 네트워크·DuckDB 없이 핸들러를 돌릴 수 있다.
    """

    def __init__(
        self,
        *,
        secrets: Secrets,
        settings: dict[str, Any],
        registry: dict[str, tuple[str, str]],
        repo_factory: Any,  # noqa: ANN401 - 지연 생성 콜러블(무거운 DuckDB 를 늦게 연다)
        calendar: object,
        report_dir: Path,
        exchanges_path: Path,
        universe_path: Path,
        lookup: object | None = None,
        now: Any = None,  # noqa: ANN401 - Callable[[], datetime]. 테스트가 시간을 고정한다
    ) -> None:
        self.secrets = secrets
        self.settings = settings
        self.registry = registry
        self.report_dir = Path(report_dir)
        self.exchanges_path = Path(exchanges_path)
        self.universe_path = Path(universe_path)
        self.calendar = calendar
        self._repo_factory = repo_factory
        self._repo: object | None = None
        self._repo_lock = threading.Lock()
        self._lookup = lookup
        self.now = now or (lambda: datetime.now(UTC))

    def lookup(self) -> object:
        """심볼 조회기. 주입이 없으면 기본 yfinance 구현을 늦게 만든다.

        지연 생성인 이유: 대시보드를 띄우는 것만으로 yfinance 를 import 할 이유가
        없다(무겁고, 검색을 안 쓰는 세션도 많다).
        """
        if self._lookup is None:
            from qus.adapters.data.yf_lookup import YFinanceLookup

            self._lookup = YFinanceLookup()
        return self._lookup

    @contextmanager
    def repo(self) -> Iterator[object]:
        """봉 저장소를 **쓸 때만 열고 끝나면 닫는다.**

        ★ 열어 둔 채로 두면 안 되는 이유(실측): DuckDB 는 단일 writer 라 대시보드가
        연결을 잡고 있는 동안 `cli backtest`·`data sync` 가 통째로 막힌다
        ("duckdb connection failed"). 대시보드는 오래 떠 있는 프로세스이므로,
        한 번 백테스트를 돌리면 그 뒤로 CLI 를 못 쓰게 된다.

        요청마다 여는 비용은 있지만, 다른 도구를 못 쓰게 만드는 것보다 싸다.
        동시 요청이 겹치지 않게 락으로 직렬화한다.
        """
        with self._repo_lock:
            repo = self._repo_factory()
            try:
                yield repo
            finally:
                close = getattr(repo, "close", None)
                if callable(close):
                    close()

    # ------------------------------------------------------------------
    # 라우트 구현 (HTTP 를 모른다 — dict 를 돌려준다)
    # ------------------------------------------------------------------
    def overview(self) -> dict[str, Any]:
        return {
            "gates": service.gates(self.secrets),
            "market": service.market(self.calendar, self.now()),
            "config": service.effective_config(self.secrets),
        }

    def backtest(self, body: dict[str, Any]) -> dict[str, Any]:
        request = _parse_backtest(body)
        with self.repo() as repo:
            return service.run_backtest(
                request,
                repo=repo,
                settings=self.settings,
                registry=self.registry,
                report_dir=self.report_dir,
                now=self.now(),
            )


def _parse_backtest(body: dict[str, Any]) -> service.BacktestRequest:
    """요청 본문 → `BacktestRequest`. 잘못된 입력은 여기서 도메인 예외로 바꾼다."""
    from qus.core.errors import ConfigError

    strategy = str(body.get("strategy", "")).strip()
    symbol = str(body.get("symbol", "")).strip().upper()
    if not strategy or not symbol:
        raise ConfigError("strategy 와 symbol 은 필수다")

    raw_tf = str(body.get("tf", "")).strip()
    try:
        tf = Timeframe(raw_tf)
    except ValueError:
        valid = ", ".join(t.value for t in Timeframe)
        raise ConfigError(f"알 수 없는 타임프레임: {raw_tf!r} (가능: {valid})") from None

    raw_cash = body.get("cash", "100000")
    try:
        # float 를 거치지 않는다 — 돈이 되는 숫자다 (D-007).
        cash = Decimal(str(raw_cash))
    except InvalidOperation:
        raise ConfigError(f"cash 가 숫자가 아니다: {raw_cash!r}") from None
    if cash <= 0:
        raise ConfigError(f"cash 는 0보다 커야 한다: {cash}")

    # `or {}` 를 쓰지 않는다 — 빈 리스트 같은 falsy 오입력이 조용히 {} 로 둔갑한다.
    params = body.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise ConfigError(f'params 는 객체여야 한다 (예: {{"fast": 10}}): {params!r}')

    return service.BacktestRequest(
        strategy=strategy,
        symbol=symbol,
        tf=tf,
        cash=cash,
        params=dict(params),
        start=_parse_dt(body.get("from")),
        end=_parse_dt(body.get("to")),
    )


def _parse_dt(raw: object) -> datetime | None:
    """`YYYY-MM-DD` → UTC 자정. 비어 있으면 None (naive 는 만들지 않는다, 규칙 3)."""
    from qus.core.errors import ConfigError

    if raw in (None, ""):
        return None
    try:
        parsed = datetime.strptime(str(raw).strip(), "%Y-%m-%d")
    except ValueError:
        raise ConfigError(f"날짜 형식이 아니다: {raw!r} (YYYY-MM-DD)") from None
    return parsed.replace(tzinfo=UTC)


# ----------------------------------------------------------------------
# HTTP 핸들러
# ----------------------------------------------------------------------
class _Handler(BaseHTTPRequestHandler):
    server_version = "qus-dashboard"

    # 타입: ThreadingHTTPServer 에 붙여 둔 DashboardServer
    @property
    def dash(self) -> DashboardServer:
        dashboard: DashboardServer = self.server.dashboard  # type: ignore[attr-defined]
        return dashboard

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - 시그니처 고정
        """기본 구현은 stderr 에 print 한다. structlog 로 돌린다 (규칙: print 금지)."""
        log.debug("dashboard request", client=self.address_string(), message=format % args)

    # -- 응답 헬퍼 ------------------------------------------------------
    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        # 로컬 전용 화면이라 캐시가 오히려 방해된다.
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload: object, status: int = 200) -> None:
        self._send(status, service.to_json(payload), "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        self._json({"error": message}, status=status)

    # -- 라우팅 ---------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 규약
        parsed = urlparse(self.path)
        route = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        try:
            self._route_get(route, query)
        except QusError as exc:
            self._error(400, f"{type(exc).__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001 — 대시보드가 죽으면 안 된다
            log.warning("dashboard GET failed", route=route, error=str(exc))
            self._error(500, f"{type(exc).__name__}: {exc}")

    def _route_get(self, route: str, query: dict[str, list[str]]) -> None:
        dash = self.dash
        if route == "/":
            self._send(200, PAGE_HTML.encode("utf-8"), "text/html; charset=utf-8")
        elif route == "/api/overview":
            self._json(dash.overview())
        elif route == "/api/strategies":
            self._json(service.strategies(dash.registry))
        elif route == "/api/exchanges":
            self._json(service.exchanges(dash.exchanges_path))
        elif route == "/api/universe":
            self._json(service.universe(dash.universe_path))
        elif route == "/api/symbols/search":
            term = (query.get("q") or [""])[0]
            self._json(service.search_symbols(dash.lookup(), term))
        elif route == "/api/data":
            self._json(service.stored_data(dash.secrets.data_dir))
        elif route == "/api/portfolio":
            self._json(service.portfolio(dash.secrets.state_db_path))
        elif route == "/api/orders":
            self._json(service.orders(dash.secrets.state_db_path))
        elif route == "/api/fills":
            symbol = (query.get("symbol") or [None])[0]  # type: ignore[list-item]
            self._json(service.fills(dash.secrets.state_db_path, symbol))
        elif route == "/api/reports":
            self._json(service.reports(dash.report_dir))
        elif route.startswith("/reports/"):
            self._serve_report(route[len("/reports/") :])
        else:
            self._error(404, f"없는 경로다: {route}")

    def _serve_report(self, name: str) -> None:
        """리포트 HTML 서빙. **디렉터리 밖으로 나갈 수 없다.**

        `..` 이나 절대경로가 들어와도 report_dir 안으로 갇힌다. 로컬 전용이라도
        경로 조작을 열어 둘 이유가 없다.
        """
        raw = unquote(name)
        candidate = (self.dash.report_dir / raw).resolve()
        root = self.dash.report_dir.resolve()
        if root not in candidate.parents and candidate != root:
            self._error(403, "리포트 디렉터리 밖의 경로다")
            return
        if candidate.suffix.lower() != ".html" or not candidate.is_file():
            self._error(404, f"리포트를 찾을 수 없다: {raw}")
            return
        if candidate.stat().st_size > _MAX_REPORT_BYTES:
            self._error(413, "리포트가 너무 크다")
            return
        self._send(200, candidate.read_bytes(), "text/html; charset=utf-8")

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 규약
        route = urlparse(self.path).path.rstrip("/") or "/"
        # 쓰기 경로는 이 둘뿐이다. **주문은 없다** (패키지 docstring).
        #   /api/backtest       저장된 봉으로 계산 + 리포트 HTML 생성
        #   /api/symbols/add    config/exchanges.yaml 에 심볼 등록
        if route not in ("/api/backtest", "/api/symbols/add"):
            self._error(404, f"없는 경로다: {route}")
            return
        try:
            body = self._read_json()
            if route == "/api/symbols/add":
                symbol = str(body.get("symbol", "")).strip()
                self._json(service.add_symbol(self.dash.lookup(), symbol, self.dash.exchanges_path))
                return
            self._json(self.dash.backtest(body))
        except QusError as exc:
            self._error(400, f"{type(exc).__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001 — 백테스트 실패가 서버를 죽이면 안 된다
            log.warning("dashboard backtest failed", error=str(exc))
            self._error(500, f"{type(exc).__name__}: {exc}")

    def _read_json(self) -> dict[str, Any]:
        from qus.core.errors import ConfigError

        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ConfigError(f"본문이 JSON 이 아니다: {exc}") from exc
        if not isinstance(payload, dict):
            raise ConfigError("본문은 JSON 객체여야 한다")
        return payload


def serve(
    dashboard: DashboardServer,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
) -> ThreadingHTTPServer:
    """서버를 만들어 돌려준다. **`serve_forever()` 는 호출부가 부른다.**

    반환만 하는 이유는 테스트가 포트 0 으로 띄워 실제 포트를 읽고, 끝나면
    `shutdown()` 할 수 있어야 하기 때문이다.
    """
    httpd = ThreadingHTTPServer((host, port), _Handler)
    httpd.dashboard = dashboard  # type: ignore[attr-defined]
    return httpd
