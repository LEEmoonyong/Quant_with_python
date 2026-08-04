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
GET  /api/account       ★ KIS 계좌 조회 — 예수금·보유종목·수익률 (읽기 전용)
GET  /api/orders        미체결·UNKNOWN 주문
GET  /api/fills         체결 기록
GET  /api/reports       리포트 목록
GET  /api/symbols/search?q=  Yahoo 심볼 검색 + 거래소 자동 확인
POST /api/symbols/add   확인된 심볼을 config/exchanges.yaml 에 등록
POST /api/data/sync     벤더에서 봉을 받아 로컬 저장소에 넣는다 (주문과 무관)
POST /api/backtest      백테스트 실행
POST /api/order/preview 주문을 내지 않고 게이트만 확인
POST /api/order/submit  ★ 실제 주문 제출
GET  /reports/<name>    리포트 HTML 서빙
```

주문 게이트는 `qus.web.trading` 이 **서버에서** 강제한다 — UI 로 끌 수 없다.
**세션(전략 자동매매) 시작·중지는 없다.** 사람이 한 건 내는 주문과 전략이 무한히
내는 주문은 위험의 크기가 다르다 (패키지 docstring).
"""

import asyncio
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal  # InvalidOperation 은 [막아둠] _parse_backtest 가 쓰던 것
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import structlog

from qus.config import Secrets
from qus.core.errors import QusError
from qus.core.models import Timeframe
from qus.web import service, sessions, trading
from qus.web.page import PAGE_HTML

log = structlog.get_logger(__name__)

#: 외부에 노출하지 않는다. 계좌 상태가 보이는 화면이다 (패키지 docstring).
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765

#: 리포트 HTML 최대 크기. 그 이상이면 브라우저가 어차피 버거워한다.
_MAX_REPORT_BYTES = 64 * 1024 * 1024

#: 없는 경로로 온 POST 의 본문을 버리기 위해 읽어 줄 최대 바이트 (`_drain_body`).
MAX_DRAIN_BYTES = 4 * 1024 * 1024

#: 허용된 쓰기 경로. **여기 있는 것만 POST 를 받는다.**
#: `/api/order/submit` 이 포함돼 있으므로 이 목록은 곧 "무엇이 매매를 시작할 수
#: 있는가"의 답이다. 늘릴 때 반드시 그 질문을 먼저 할 것.
POST_ROUTES = frozenset(
    {
        # [막아둠] "/api/backtest" — 백테스트는 자바가 한다. 목록에서 뺐으므로
        # 그 경로로 온 POST 는 404 다. 검증 결과는 아래 import-backtest 로 들어온다.
        "/api/symbols/add",
        "/api/order/preview",
        "/api/order/submit",
        "/api/presets/create",
        "/api/presets/delete",
        # 자바에서 본 검증 결과를 프리셋에 붙인다. 게이트 5를 **열지 않고** 통과시키는
        # 유일한 경로다 — 주문을 내지는 않지만 자동매매 자격을 준다.
        "/api/presets/import-backtest",
        "/api/groups/save",
        "/api/groups/delete",
        "/api/groups/check",
        # ★ 자동매매 세션을 띄운다. 게이트는 groups.check_runnable 이 강제한다.
        "/api/groups/start",
        "/api/groups/stop",
        # 시세를 받아 로컬 파일에 쓴다. 브로커를 부르지 않으며 계좌를 바꾸지 않는다
        # — "이게 매매를 시작할 수 있나"의 답이 '아니오'라서 여기 있다.
        "/api/data/sync",
    }
)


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
        preset_dir: Path | None = None,
        group_dir: Path | None = None,
        lookup: object | None = None,
        # 브로커는 **컨텍스트 매니저를 돌려주는** 팩토리다. 요청마다 열고 닫아야
        # sqlite 연결이 스레드에 묶이지 않는다 (`broker()` docstring).
        broker_factory: Any = None,  # noqa: ANN401 - () -> ContextManager[BrokerPort]
        resolve_exchange: Any = None,  # noqa: ANN401 - Callable[[str], UsExchange]
        max_order_notional_usd: Decimal | None = None,
        vendor_factory: Any = None,  # noqa: ANN401 - Callable[[Timeframe], BarVendor]
        now: Any = None,  # noqa: ANN401 - Callable[[], datetime]. 테스트가 시간을 고정한다
    ) -> None:
        self.secrets = secrets
        self.settings = settings
        self.registry = registry
        self.report_dir = Path(report_dir)
        self.exchanges_path = Path(exchanges_path)
        self.universe_path = Path(universe_path)
        # 전략 프리셋이 사는 곳. D-005 가 지정한 config/strategies/ 다.
        self.preset_dir = Path(preset_dir) if preset_dir else Path("config/strategies")
        self.group_dir = Path(group_dir) if group_dir else Path("config/groups")
        self.calendar = calendar
        self._repo_factory = repo_factory
        self._repo: object | None = None
        self._repo_lock = threading.Lock()
        self._lookup = lookup
        self._broker_factory = broker_factory
        self._broker_lock = threading.Lock()
        self._resolve_exchange = resolve_exchange
        self._max_order_notional_usd = max_order_notional_usd
        self._vendor_factory = vendor_factory
        self.now = now or (lambda: datetime.now(UTC))

    # ------------------------------------------------------------------
    # 주문 (게이트는 trading.py 가 강제한다)
    # ------------------------------------------------------------------
    def _order_limits(self) -> Decimal:
        """주문당 최대 금액. 설정에 없으면 **거부한다** — 무제한으로 열지 않는다."""
        if self._max_order_notional_usd is not None:
            return self._max_order_notional_usd
        from qus.config import load_risk_limits

        return load_risk_limits(dict(self.settings)).max_order_notional_usd

    def _exchange_resolver(self) -> Any:  # noqa: ANN401
        if self._resolve_exchange is None:
            from qus.exchanges import load_exchange_resolver

            self._resolve_exchange = load_exchange_resolver(self.exchanges_path)
        return self._resolve_exchange

    def chart(self, symbol: str, raw_tf: str, limit: int) -> dict[str, Any]:
        """차트 데이터. 저장소는 백테스트와 같이 **쓰고 나서 닫는다**(락 방지)."""
        from qus.adapters.indicators.numpy_set import NumpyIndicators
        from qus.core.errors import ConfigError

        ticker = symbol.strip().upper()
        if not ticker:
            raise ConfigError("symbol 은 필수다")
        try:
            tf = Timeframe(raw_tf.strip())
        except ValueError:
            valid = ", ".join(t.value for t in Timeframe)
            raise ConfigError(f"알 수 없는 타임프레임: {raw_tf!r} (가능: {valid})") from None

        def run() -> dict[str, Any]:
            with self.repo() as repo:
                return service.chart(
                    repo,
                    ticker,
                    tf,
                    indicators=NumpyIndicators(),
                    limit=limit,
                    now=self.now(),
                    state_path=self.secrets.state_db_path,
                )

        return self._autofetch(ticker, tf, "", run)

    # ------------------------------------------------------------------
    # 자동매매 그룹 / 세션
    # ------------------------------------------------------------------
    def check_group(self, name: str) -> dict[str, Any]:
        """그룹을 돌려도 되는지 확인만 한다. 세션을 띄우지 않는다."""
        return service.check_group(
            name,
            self.group_dir,
            secrets=self.secrets,
            preset_dir=self.preset_dir,
            resolve_exchange=self._exchange_resolver(),
            today=self.now().date(),
        )

    def session_status(self) -> dict[str, Any]:
        return sessions.status(self.secrets.data_dir, self.secrets.kill_switch_file)

    def supervise_session(self) -> dict[str, Any]:
        """죽은 세션을 되살린다. 감독 스레드가 주기적으로 부른다.

        **게이트를 다시 통과시킨다** — 되살리는 것은 새로 띄우는 것과 같은
        위험이고, 그 사이에 매매 기간이 끝났거나 프리셋이 검증을 잃었을 수 있다.
        """
        info = sessions.read_session(self.secrets.data_dir)
        if info is None:
            return {"action": "none", "reason": "돌고 있는 세션 기록이 없다"}
        return sessions.supervise(
            data_dir=self.secrets.data_dir,
            kill_switch=self.secrets.kill_switch_file,
            can_run=lambda: self.check_group(info.group),
            now=lambda: self.now(),
        )

    def start_group(self, name: str) -> dict[str, Any]:
        """★ 자동매매 세션을 띄운다.

        **게이트를 먼저 전부 통과시킨다** (`check_group`). 통과하지 못하면
        프로세스를 만들지 않는다 — 띄운 뒤 죽는 것과 애초에 안 띄우는 것은
        다르다(전자는 그 사이에 주문이 나갈 수 있다).
        """
        summary = self.check_group(name)  # 실패하면 여기서 예외
        started = sessions.start(
            name,
            data_dir=self.secrets.data_dir,
            kill_switch=self.secrets.kill_switch_file,
            env=summary["env"],
        )
        log.warning(
            "group session started from dashboard",
            group=name,
            is_live=summary["is_live"],
            symbols=summary["symbols"],
            pid=started.get("pid"),
        )
        return {**started, "check": summary}

    def stop_session(self) -> dict[str, Any]:
        return sessions.stop(
            data_dir=self.secrets.data_dir,
            kill_switch=self.secrets.kill_switch_file,
        )

    def create_preset(self, body: dict[str, Any]) -> dict[str, Any]:
        """전략 프리셋 생성. **백테스트를 통과해야 저장된다** (service 쪽 docstring)."""
        with self.repo() as repo:
            return service.create_preset(
                body,
                repo=repo,
                settings=self.settings,
                report_dir=self.report_dir,
                directory=self.preset_dir,
                now=self.now(),
                data_dir=self.secrets.data_dir,
            )

    def order_preview(self, body: dict[str, Any]) -> dict[str, Any]:
        """주문을 내지 않고 게이트만 확인한다 (브로커·네트워크 없음)."""
        return trading.preview_order(
            body,
            secrets=self.secrets,
            max_order_notional_usd=self._order_limits(),
            resolve_exchange=self._exchange_resolver(),
        )

    @contextmanager
    def broker(self) -> Iterator[object]:
        """실브로커를 **요청마다 만들고 끝나면 닫는다.**

        ★ 캐시해 두면 안 되는 이유(실측): `ThreadingHTTPServer` 는 요청마다 새
        스레드를 쓰는데, 브로커가 들고 있는 `SqliteStateStore` 의 sqlite3 연결은
        **만들어진 스레드에 묶인다**("SQLite objects created in a thread can only
        be used in that same thread"). 첫 요청에서 만든 브로커를 두 번째 요청이
        쓰면 그대로 터진다.

        `SqliteStateStore` 자체를 스레드 안전하게 고치지 않는 이유: 그 클래스는
        "스레드/프로세스 동시 쓰기는 지원하지 않는다"를 명시한 단일 스레드 설계이고,
        페이퍼 세션(단일 asyncio 루프)이 그 전제에 기대고 있다. 멀티스레드인 쪽은
        대시보드이므로 여기서 맞추는 것이 맞다.

        세션 컨텍스트가 `recover()` 까지 해 주므로 **UNKNOWN 주문 차단이 유지된다**
        (ARCHITECTURE §7) — 새로 만든 브로커라고 그 심볼이 열리면 안 된다.
        주문은 사람이 내는 것이라 드물어 매번 여는 비용은 무시할 만하다.
        """
        if self._broker_factory is None:
            raise QusError("이 대시보드에는 브로커가 배선돼 있지 않다 (주문 불가)")
        # 동시에 두 주문이 들어와도 상태저장소가 겹치지 않게 직렬화한다.
        with self._broker_lock, self._broker_factory() as broker:
            yield broker

    async def account(self, env: str) -> dict[str, Any]:
        """계좌 조회 — 예수금·보유종목·수익률. **읽기 전용이고 주문 경로가 아니다.**

        브로커를 여는 것은 주문과 같지만(같은 컨텍스트 매니저), 부르는 것은
        조회 메서드뿐이다. 환경 불일치 판정은 `service.account` 가 하며
        **브로커를 열기 전에** 걸러 낸다 — 잘못된 계좌는 토큰조차 발급하지 않는다.

        브로커가 배선돼 있지 않으면(테스트·읽기전용 대시보드) 예외 대신 이유를
        담아 돌려준다. 계좌를 못 본다고 탭 전체가 비면 게이트도 그룹도 안 보인다.
        """
        if env != self.secrets.kis_env:
            # 네트워크·브로커 없이 곧바로 거절. service 와 같은 판정이지만,
            # 여기서 먼저 걸러야 **브로커를 아예 만들지 않는다**.
            return await service.account(
                None,
                requested_env=env,
                kis_env=self.secrets.kis_env,
                state_path=self.secrets.state_db_path,
            )
        try:
            with self.broker() as broker:
                return await service.account(
                    broker,
                    requested_env=env,
                    kis_env=self.secrets.kis_env,
                    state_path=self.secrets.state_db_path,
                )
        except QusError as exc:
            return {
                "available": False,
                "env": env,
                "reason": str(exc),
                "positions": [],
                "cash": [],
                "totals": [],
                "engine": service.engine_view(self.secrets.state_db_path, [], compared=False),
            }

    async def order_submit(self, body: dict[str, Any]) -> dict[str, Any]:
        with self.broker() as broker:
            return await trading.submit_order(
                body,
                secrets=self.secrets,
                max_order_notional_usd=self._order_limits(),
                resolve_exchange=self._exchange_resolver(),
                broker=broker,
                now=self.now(),
            )

    def _autofetch(
        self,
        symbol: str,
        tf: Timeframe,
        from_date: str,
        run: Any,  # noqa: ANN401 - () -> dict. 두 번 부를 수 있어야 한다
    ) -> dict[str, Any]:
        """봉이 없으면 **받아서 다시 시도한다.**

        차트·백테스트는 저장된 봉만 쓴다는 것이 원래 설계였다(네트워크를 안 탄다).
        그 결과 새 종목을 보려면 사람이 먼저 데이터 탭에 다녀와야 했고, 그건
        "고를 수 있는데 안 되는" 상태다. 없으면 받아 온다.

        **한 번만 재시도한다.** 받고도 없으면 그 종목·기간에 데이터가 없는 것이고,
        무한히 다시 받아도 달라지지 않는다.

        실행 경로(자동매매)는 이 길을 타지 않는다 — 장중에 벤더 REST 를 부르는 것은
        봉 소스의 일이고(D-008), 여기는 사람이 화면에서 누른 것에만 반응한다.
        """
        from qus.core.errors import ConfigError

        try:
            return run()  # type: ignore[no-any-return]
        except ConfigError as exc:
            if getattr(exc, "code", None) != "no_bars":
                raise
            log.info("no bars; fetching before retry", symbol=symbol, tf=tf.value)
            self.sync_bars({"symbol": symbol, "tf": tf.value, "from": from_date})
            return run()  # type: ignore[no-any-return]

    def sync_bars(self, body: dict[str, Any]) -> dict[str, Any]:
        """봉 수집. 화면에서 고른 종목을 차트·백테스트가 쓸 수 있게 한다.

        저장소를 **매번 새로 열고 닫는다** — 대시보드가 DuckDB 락을 붙잡고 있으면
        같은 파일을 쓰는 세션 프로세스와 충돌한다(`repo_factory` 가 있는 이유).
        """
        symbol = str(body.get("symbol", ""))
        from qus.core.errors import ConfigError

        raw_tf = str(body.get("tf", "1d")).strip()
        try:
            tf = Timeframe(raw_tf)
        except ValueError:
            valid = ", ".join(t.value for t in Timeframe)
            raise ConfigError(f"알 수 없는 타임프레임: {raw_tf!r} (가능: {valid})") from None
        repo = self._repo_factory()
        try:
            return service.sync_bars(
                symbol,
                tf,
                repo=repo,
                vendor=self._vendor_of(tf),
                now=self.now(),
                from_date=str(body.get("from") or ""),
            )
        finally:
            close = getattr(repo, "close", None)
            if callable(close):
                close()

    def _vendor_of(self, tf: Timeframe) -> object:
        """타임프레임에 맞는 벤더. 주입이 없으면 CLI 와 **같은 설정**으로 만든다.

        벤더 선택 규칙을 두 벌로 두지 않는다 — 화면이 Alpaca 로 일봉을 받으면
        2020년 이후만 오고(D-011), CLI 로 받은 것과 다른 데이터가 섞인다.
        """
        if self._vendor_factory is not None:
            return self._vendor_factory(tf)
        from qus.cli import _create_vendor, _vendor_name

        return _create_vendor(_vendor_name(self.settings, tf), self.secrets)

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

    # [막아둠] 백테스트 실행.
    #
    # 여기서 프리셋에 검증 기록을 붙였고(게이트 5의 근거), 그 기록은 이제
    # 자바에서 온다 — `/api/presets/import-backtest`. `record_backtest` 는
    # 그대로 살아 있고 자바 경로가 부른다.


#     def backtest(self, body: dict[str, Any]) -> dict[str, Any]:
#         """백테스트. `preset` 을 주면 저장된 전략으로 돌고 **결과가 기록된다.**
#
#         기록이 붙어야 그 프리셋이 자동매매 게이트 5를 통과한다 — 전략 만들기는
#         규칙만 저장하므로, 검증은 여기서 일어난다.
#         """
#         preset_name = str(body.get("preset") or "").strip()
#         if preset_name:
#             body = {**body, **_preset_request(preset_name, self.preset_dir)}
#
#         request = _parse_backtest(body)
#
#         def run() -> dict[str, Any]:
#             with self.repo() as repo:
#                 return service.run_backtest(
#                     request,
#                     repo=repo,
#                     settings=self.settings,
#                     registry={**self.registry, "rule": _RULE_STRATEGY},
#                     report_dir=self.report_dir,
#                     now=self.now(),
#                 )
#
#         result = self._autofetch(request.symbol, request.tf, str(body.get("from") or ""), run)
#         if preset_name:
#             service.record_backtest(preset_name, result, directory=self.preset_dir, now=self.now())  # noqa: E501
#             result = {**result, "preset": preset_name, "validated": True}
#         return result
#

#: 규칙 전략의 클래스 경로. 프리셋 백테스트는 항상 이걸로 돈다.
_RULE_STRATEGY = ("qus.core.strategy.rules", "RuleStrategy")
# [막아둠] 백테스트 요청을 만드는 부분들. `Dashboard.backtest` 와 짝이다.
#
# `_preset_request` 는 프리셋에서 규칙을 꺼내 백테스트 요청으로 바꾸던 것이고,
# `_parse_backtest` 는 그 요청을 검증하던 것이다. 백테스트가 없으면 둘 다
# 부를 곳이 없다.
#
#
# def _preset_request(name: str, preset_dir: Path) -> dict[str, Any]:
#     """프리셋 이름 → 백테스트 요청 조각.
#
#     규칙·손절·TF 를 프리셋에서 가져온다 — 화면이 규칙을 들고 다니지 않게 하려는
#     것이다. 화면이 옮기면 저장된 것과 돌린 것이 어긋날 수 있다.
#
#     TF 는 프리셋이 정한다(전략의 속성이다). 심볼·기간·자본은 요청이 정한다.
#     """
#     from qus.presets import load
#
#     preset = load(name, preset_dir)
#     return {
#         "strategy": "rule",
#         "tf": preset.timeframe,
#         "params": {
#             "rules": preset.rules,
#             "stop_pct": str(preset.stop_pct),
#             "label": preset.label,
#         },
#     }
#
#
# def _parse_backtest(body: dict[str, Any]) -> service.BacktestRequest:
#     """요청 본문 → `BacktestRequest`. 잘못된 입력은 여기서 도메인 예외로 바꾼다."""
#     from qus.core.errors import ConfigError
#
#     strategy = str(body.get("strategy", "")).strip()
#     symbol = str(body.get("symbol", "")).strip().upper()
#     if not strategy or not symbol:
#         raise ConfigError("strategy 와 symbol 은 필수다")
#
#     raw_tf = str(body.get("tf", "")).strip()
#     try:
#         tf = Timeframe(raw_tf)
#     except ValueError:
#         valid = ", ".join(t.value for t in Timeframe)  # noqa: E501
#         raise ConfigError(f"알 수 없는 타임프레임: {raw_tf!r} (가능: {valid})") from None
#
#     raw_cash = body.get("cash", "100000")
#     try:
#         # float 를 거치지 않는다 — 돈이 되는 숫자다 (D-007).
#         cash = Decimal(str(raw_cash))
#     except InvalidOperation:
#         raise ConfigError(f"cash 가 숫자가 아니다: {raw_cash!r}") from None
#     if cash <= 0:
#         raise ConfigError(f"cash 는 0보다 커야 한다: {cash}")
#
#     # `or {}` 를 쓰지 않는다 — 빈 리스트 같은 falsy 오입력이 조용히 {} 로 둔갑한다.
#     params = body.get("params")
#     if params is None:
#         params = {}
#     if not isinstance(params, dict):
#         raise ConfigError(f'params 는 객체여야 한다 (예: {{"fast": 10}}): {params!r}')
#
#     return service.BacktestRequest(
#         strategy=strategy,
#         symbol=symbol,
#         tf=tf,
#         cash=cash,
#         params=dict(params),
#         start=_parse_dt(body.get("from")),
#         end=_parse_dt(body.get("to")),
#     )
#


def _int_param(query: dict[str, list[str]], name: str, *, default: int, maximum: int) -> int:
    """쿼리 파라미터를 정수로. 범위를 벗어나면 자른다(요청을 거부하지 않는다).

    화면이 보낸 숫자가 조금 크다고 오류를 내면 쓰기 불편하고, 무제한으로 두면
    브라우저가 죽는다. 상한으로 자르는 쪽이 맞다.
    """
    raw = (query.get(name) or [""])[0]
    if not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(1, min(value, maximum))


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

    def _error(self, status: int, message: str, extra: dict[str, Any] | None = None) -> None:
        self._json({"error": message, **(extra or {})}, status=status)

    def _fail(self, exc: Exception, status: int = 400) -> None:
        """도메인 예외를 응답으로. 예외가 달고 온 표식을 함께 실어 보낸다.

        화면이 오류 **문구를 파싱하지 않게** 하려는 것이다. 문구는 사람이 읽는
        것이고, 문구를 고치는 순간 파싱하던 쪽이 조용히 깨진다.
        """
        extra = {
            key: value
            for key in ("code", "symbol", "tf")
            if (value := getattr(exc, key, None)) is not None
        }
        self._error(status, f"{type(exc).__name__}: {exc}", extra)

    # -- 라우팅 ---------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 규약
        parsed = urlparse(self.path)
        route = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        try:
            self._route_get(route, query)
        except QusError as exc:
            self._fail(exc)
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
        elif route == "/api/rules/meta":
            self._json(service.rule_meta())
        elif route == "/api/presets":
            self._json(service.list_presets(dash.preset_dir))
        elif route == "/api/groups":
            self._json(service.list_groups(dash.group_dir, preset_dir=dash.preset_dir))
        elif route == "/api/session":
            self._json(dash.session_status())
        elif route == "/api/chart":
            symbol = (query.get("symbol") or [""])[0]
            raw_tf = (query.get("tf") or ["1d"])[0]
            limit = _int_param(query, "limit", default=300, maximum=2000)
            self._json(dash.chart(symbol, raw_tf, limit))
        elif route == "/api/data":
            self._json(service.stored_data(dash.secrets.data_dir))
        elif route == "/api/portfolio":
            self._json(service.portfolio(dash.secrets.state_db_path))
        elif route == "/api/account":
            # 브로커가 async 라 이 요청에서만 이벤트 루프를 띄운다
            # (`/api/order/submit` 과 같은 이유). 요청당 한 스레드라 겹치지 않는다.
            env = (query.get("env") or [dash.secrets.kis_env])[0]
            self._json(asyncio.run(dash.account(env)))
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
        # 쓰기 경로 목록. **주문(`/api/order/submit`)이 여기 있으므로**, 무언가를
        # 더할 때는 "이게 매매를 시작할 수 있나"를 먼저 답할 것.
        #   /api/symbols/add    config/exchanges.yaml 에 심볼 등록
        #   /api/order/preview  주문을 내지 않고 게이트만 확인
        #   /api/order/submit   ★ 실제 주문 제출 (게이트는 trading.py 가 강제)
        if route not in POST_ROUTES:
            # 응답하기 전에 본문을 읽어 버린다. 읽지 않고 닫으면 아직 본문을 보내는
            # 중인 클라이언트가 404 대신 연결 끊김을 받는다 (`_drain_body` 참고).
            self._drain_body()
            self._error(404, f"없는 경로다: {route}")
            return
        try:
            body = self._read_json()
            if route == "/api/symbols/add":
                symbol = str(body.get("symbol", "")).strip()
                self._json(service.add_symbol(self.dash.lookup(), symbol, self.dash.exchanges_path))
            elif route == "/api/order/preview":
                self._json(self.dash.order_preview(body))
            elif route == "/api/order/submit":
                # 브로커가 async 라 이 요청에서만 이벤트 루프를 띄운다.
                # 핸들러는 요청당 한 스레드라 루프가 겹치지 않는다.
                self._json(asyncio.run(self.dash.order_submit(body)))
            elif route == "/api/data/sync":
                self._json(self.dash.sync_bars(body))
            elif route == "/api/presets/create":
                self._json(self.dash.create_preset(body))
            elif route == "/api/presets/import-backtest":
                name = str(body.get("preset") or body.get("name") or "").strip()
                self._json(
                    service.import_backtest(
                        name, body, directory=self.dash.preset_dir, now=self.dash.now()
                    )
                )
            elif route == "/api/presets/delete":
                name = str(body.get("name", "")).strip()
                self._json(service.delete_preset(name, self.dash.preset_dir))
            elif route == "/api/groups/save":
                self._json(service.save_group(body, self.dash.group_dir, now=self.dash.now()))
            elif route == "/api/groups/delete":
                name = str(body.get("name", "")).strip()
                self._json(service.delete_group(name, self.dash.group_dir))
            elif route == "/api/groups/check":
                self._json(self.dash.check_group(str(body.get("name", "")).strip()))
            elif route == "/api/groups/start":
                self._json(self.dash.start_group(str(body.get("name", "")).strip()))
            elif route == "/api/groups/stop":
                self._json(self.dash.stop_session())
            else:
                # POST_ROUTES 에 있는데 여기 분기가 없는 경로. 예전에는 이 자리가
                # 백테스트였다 — 이제 목록에 없으므로 여기 오면 배선이 어긋난 것이다.
                self._error(404, f"처리기가 없는 경로다: {route}")
        except QusError as exc:
            self._fail(exc)
        except Exception as exc:  # noqa: BLE001 — 요청 실패가 서버를 죽이면 안 된다
            log.warning("dashboard POST failed", route=route, error=str(exc))
            self._error(500, f"{type(exc).__name__}: {exc}")

    def _drain_body(self) -> None:
        """요청 본문을 읽어서 버린다. **응답 전에 불러야 한다.**

        ★ 실측 버그: 본문을 읽지 않고 응답하고 연결을 닫으면, 아직 본문을 보내는
        중인 클라이언트가 응답 대신 RST 를 받는다(`WinError 10053`). 브라우저에는
        404 가 아니라 네트워크 오류로 보이고, 테스트에서는 전체 실행 시에만
        `ConnectionAbortedError` 로 간헐 실패하는 형태로 나타났다. 이 서버는
        HTTP/1.0(응답 후 즉시 닫음)이라 이 경합이 항상 열려 있다.

        길이 상한을 두는 이유: `Content-Length` 를 크게 적어 보내면 그만큼 읽느라
        핸들러 스레드가 붙잡힌다. 로컬 전용 화면이라 공격 표면은 아니지만, 상한이
        없으면 오타 하나로 서버가 멈춘 것처럼 보인다. 상한을 넘으면 읽기를 포기한다
        — 그 경우 연결이 끊기는 것은 정상적인 결과다.
        """
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            # 헤더가 숫자가 아니면 본문 길이를 알 수 없다. 읽지 않고 넘어간다.
            return
        if 0 < length <= MAX_DRAIN_BYTES:
            self.rfile.read(length)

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


#: 감독 스레드가 세션 생사를 확인하는 주기(초).
#:
#: 짧게 잡을 이유가 없다. 세션이 죽은 뒤 되살아나기까지 어차피 백오프
#: (`RESTART_BACKOFF_SEC`)를 기다리며, 그 사이에 주문이 나가지 않는 것은
#: 되살려도 마찬가지다.
SUPERVISE_INTERVAL_SEC = 15.0


def start_supervisor(
    dashboard: DashboardServer,
    *,
    interval_sec: float = SUPERVISE_INTERVAL_SEC,
) -> threading.Event:
    """세션 감독 스레드를 띄우고 **중지 신호**를 돌려준다.

    ## 왜 대시보드 안에서 도는가

    감독자는 죽은 프로세스를 되살리는 쪽이므로 **죽는 프로세스와 달라야 한다.**
    세션 자신은 자기를 되살릴 수 없다. 별도 감독 프로세스를 하나 더 만드는 방법도
    있지만, 그러면 "그 감독자는 누가 지키나"가 되고 운영 대상이 하나 늘어난다.

    대시보드는 이미 사람이 띄워 두는 장시간 프로세스이고 그룹을 시작하는 주체다.
    같은 자리에 두는 것이 자연스럽다.

    **한계는 분명하다: 대시보드가 꺼져 있으면 되살리지 못한다.** PC 를 꺼도
    도는 것은 이 계층이 아니라 서버(VPS)의 일이다.

    데몬 스레드라 대시보드를 끄면 같이 사라진다 — 감독자만 남아 도는 일이 없다.
    """
    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(interval_sec):
            try:
                result = dashboard.supervise_session()
            except Exception as exc:  # noqa: BLE001 - 감독자가 죽으면 아무도 안 지킨다
                log.error("supervisor tick failed", error=str(exc))
                continue
            if result.get("action") not in ("none", "wait"):
                log.warning("supervisor acted", **{k: v for k, v in result.items() if v != ""})

    threading.Thread(target=loop, name="session-supervisor", daemon=True).start()
    log.info("session supervisor started", interval_sec=interval_sec)
    return stop
