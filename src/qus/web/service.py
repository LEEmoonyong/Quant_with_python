"""대시보드가 보여줄 데이터를 모으는 계층.

**HTTP 를 모른다.** 전부 평범한 함수이고 dict 를 돌려주므로, 서버를 띄우지 않고
단위 테스트로 검증할 수 있다. `server.py` 는 이 함수들을 JSON 으로 감싸기만 한다.

읽기 전용이 원칙이다. 예외는 `run_backtest` 하나이며, 그것도 저장된 봉을 읽어
리포트 HTML 을 쓰는 것이 전부다 (주문 경로는 어디에도 없다 — 패키지 docstring).
"""

import asyncio
import json
from collections.abc import Mapping

# from dataclasses import dataclass  # [막아둠] BacktestRequest 가 쓰던 것
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import structlog

from qus.config import Secrets, describe
from qus.core.errors import ConfigError, QusError
from qus.core.models import Timeframe
from qus.core.ports import ChartPatternSet, TalibFunctionSet

log = structlog.get_logger(__name__)

#: 리포트 목록·상세에서 한 번에 보여줄 최대 개수. 화면이 끝없이 길어지지 않게.
_MAX_ROWS = 200


# ----------------------------------------------------------------------
# JSON 직렬화
# ----------------------------------------------------------------------
def _default(obj: object) -> object:
    """`Decimal`·`datetime` 을 JSON 이 아는 형태로.

    **`Decimal` 은 문자열로 보낸다.** float 로 바꾸면 화면에 찍히는 돈에 이진
    부동소수 오차가 들어간다 (D-007). 브라우저는 표시만 하므로 문자열로 충분하다.
    """
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, set | frozenset):
        return sorted(str(x) for x in obj)
    raise TypeError(f"JSON 으로 바꿀 수 없는 타입: {type(obj).__name__}")


def to_json(payload: object) -> bytes:
    """UTF-8 JSON 바이트. 한글을 이스케이프하지 않는다."""
    return json.dumps(payload, default=_default, ensure_ascii=False, indent=2).encode("utf-8")


# ----------------------------------------------------------------------
# 상태 — 안전 게이트 / 시장 / 설정
# ----------------------------------------------------------------------
def gates(secrets: Secrets) -> dict[str, Any]:
    """안전 게이트 현황. **대시보드에서 가장 먼저 보여야 할 것.**

    "지금 어떤 모드로 돌고 있는가"를 모르는 상태를 만들지 않는다 (D-005).
    """
    kill = Path(secrets.kill_switch_file)
    lock = Path(secrets.data_dir) / "paper.lock"
    lock_pid: int | None = None
    if lock.exists():
        try:
            lock_pid = int(lock.read_text().strip())
        except (ValueError, OSError):
            lock_pid = -1

    return {
        "kis_env": secrets.kis_env,
        "live_trading_enabled": secrets.live_trading_enabled,
        # 실계좌 진입 여부를 한 줄로. 둘 다여야 실전이다 (규칙 6).
        "is_live": secrets.kis_env == "live" and secrets.live_trading_enabled,
        "kill_switch_file": str(kill),
        "kill_switch_present": kill.exists(),
        "paper_lock_present": lock.exists(),
        "paper_lock_pid": lock_pid,
        "rate_limit_per_sec": secrets.kis_rate_limit_per_sec,
        "ws_max_subscriptions": secrets.kis_ws_max_subscriptions,
        "alpaca_data_feed": secrets.alpaca_data_feed,
    }


def effective_config(secrets: Secrets) -> dict[str, str]:
    """마스킹된 유효 설정 전체 (D-005). 비밀 원문은 절대 나가지 않는다."""
    return describe(secrets)


def market(calendar: object, now: datetime | None = None) -> dict[str, Any]:
    """정규장 개폐 상태. 왜 신호가 안 나는지를 화면에서 바로 알 수 있게 한다.

    `calendar` 를 느슨하게 받는 이유: `MarketCalendar` 포트를 만족하면 무엇이든
    되고, 테스트는 가짜 캘린더를 넣는다.
    """
    moment = now or datetime.now(UTC)
    today = moment.date()
    is_trading = bool(calendar.is_trading_day(today))  # type: ignore[attr-defined]
    bounds = calendar.session_bounds(today) if is_trading else None  # type: ignore[attr-defined]

    open_now = False
    if bounds is not None:
        open_now = bounds[0] <= moment < bounds[1]

    payload: dict[str, Any] = {
        "now": moment,
        "is_trading_day": is_trading,
        "session_open": bounds[0] if bounds else None,
        "session_close": bounds[1] if bounds else None,
        "is_open_now": open_now,
    }
    try:
        payload["next_open"] = calendar.next_session_open(moment)  # type: ignore[attr-defined]
    except QusError as exc:  # 캘린더 범위를 벗어난 경우 등
        payload["next_open"] = None
        payload["next_open_error"] = str(exc)
    return payload


# ----------------------------------------------------------------------
# 전략 / 거래소 / 유니버스
# ----------------------------------------------------------------------
def strategies(registry: dict[str, tuple[str, str]]) -> list[dict[str, Any]]:
    """등록된 전략과 파라미터 선언.

    `param_specs` 를 그대로 보여주므로 "이 전략에 어떤 값을 줄 수 있나"를
    코드를 열지 않고 알 수 있다. import 실패는 그 전략만 error 로 표시하고 넘어간다
    — 하나가 깨져도 화면 전체가 죽지 않게.
    """
    import importlib

    out: list[dict[str, Any]] = []
    for name in sorted(registry):
        module_path, cls_name = registry[name]
        entry: dict[str, Any] = {"name": name, "module": module_path, "class": cls_name}
        try:
            cls = getattr(importlib.import_module(module_path), cls_name)
            entry["params"] = [
                {
                    "name": spec.name,
                    "type": spec.kind.__name__,
                    "default": spec.default,
                    "required": spec.required,
                }
                for spec in cls.param_specs
            ]
        except Exception as exc:  # noqa: BLE001 — 한 전략이 깨져도 목록은 나와야 한다
            entry["error"] = f"{type(exc).__name__}: {exc}"
        out.append(entry)
    return out


def exchanges(path: str | Path) -> dict[str, Any]:
    """심볼→거래소 매핑 요약 (④-a).

    매핑에 없는 심볼은 주문이 거부되므로, "무엇이 거래 가능한가"가 곧 이 목록이다.
    """
    from qus.exchanges import load_exchange_map

    try:
        mapping = load_exchange_map(path)
    except ConfigError as exc:
        return {"error": str(exc), "total": 0, "by_exchange": {}}

    by_exchange: dict[str, list[str]] = {}
    for symbol, exchange in mapping.items():
        by_exchange.setdefault(exchange.value, []).append(symbol)
    return {
        "total": len(mapping),
        "by_exchange": {k: sorted(v) for k, v in sorted(by_exchange.items())},
    }


def _validation_symbol(data_dir: str | Path, tf: Timeframe) -> str:
    """검증 백테스트에 쓸 심볼. 저장된 봉이 있는 것 중 **사전순 첫 번째**.

    사전순인 이유는 결정적이어야 하기 때문이다 — 같은 규칙으로 두 번 만들면 같은
    심볼로 검증돼야 `digest` 를 비교할 수 있다.

    하나도 없으면 거부한다. 검증 없이 저장하면 그 프리셋이 그룹에 들어가 실계좌로
    가는 경로가 열린다.
    """
    candidates = sorted(
        str(row["symbol"]) for row in stored_data(data_dir) if row["timeframe"] == tf.value
    )
    if not candidates:
        raise ConfigError(
            f"{tf.value} 봉이 저장된 종목이 하나도 없다. "
            "데이터 탭에서 먼저 봉을 받을 것 — 백테스트를 통과해야 전략이 저장된다"
        )
    return candidates[0]


def sync_bars(
    symbol: str,
    tf: Timeframe,
    *,
    repo: object,
    vendor: object,
    now: datetime,
    from_date: str = "",
) -> dict[str, Any]:
    """벤더에서 봉을 받아 로컬 저장소에 넣는다 — `cli data sync` 의 화면판.

    ## 왜 화면에 필요한가

    차트·백테스트는 **저장된 봉만** 쓴다(네트워크를 타지 않는 것이 설계다).
    그래서 수집을 CLI 로만 할 수 있으면, 화면에서 종목을 고를 수 있게 해 놔도
    AAPL 말고는 전부 빈 화면이 된다. 고를 수 있는데 안 되는 것이 가장 나쁘다.

    ## 진행 중인 봉은 받지 않는다

    `end` 를 **현재 봉의 시작**으로 자른다. 미확정 봉이 저장되면 그 봉으로 지표가
    계산되고(리페인팅), 다음 실행에서 값이 달라진다 (CLAUDE.md 규칙 5, D-008).

    ## 주문과 무관하다

    시세를 읽어 로컬 파일에 쓸 뿐이다. 브로커를 부르지 않으며 계좌 상태를 바꾸지
    않는다 — POST 목록에 추가할 때 던져야 하는 질문("이게 매매를 시작할 수 있나")의
    답이 '아니오'인 이유다.
    """
    from qus.core.clock import ensure_utc, floor_to_timeframe

    ticker = symbol.strip().upper()
    if not ticker:
        raise ConfigError("심볼이 비어 있다")

    end = floor_to_timeframe(ensure_utc(now), tf)
    start = _sync_start(repo, ticker, tf, from_date, end)
    if start >= end:
        return {
            "symbol": ticker,
            "tf": tf.value,
            "fetched": 0,
            "stored": 0,
            "note": "이미 최신이다",
        }

    bars = asyncio.run(vendor.fetch(ticker, tf, start, end))  # type: ignore[attr-defined]
    stored = repo.upsert(bars, vendor.name)  # type: ignore[attr-defined]
    log.info(
        "dashboard data sync",
        symbol=ticker,
        tf=tf.value,
        vendor=vendor.name,  # type: ignore[attr-defined]
        fetched=len(bars),
        stored=stored,
    )
    return {
        "symbol": ticker,
        "tf": tf.value,
        "vendor": vendor.name,  # type: ignore[attr-defined]
        "start": start.isoformat(),
        "end": end.isoformat(),
        "fetched": len(bars),
        "stored": stored,
    }


def _sync_start(
    repo: object, symbol: str, tf: Timeframe, from_date: str, end: datetime
) -> datetime:
    """수집 시작 시각. 사용자가 준 날짜 > 마지막 저장 봉 다음 > 기본 구간.

    마지막 저장 봉 **다음**부터 받는 이유는 증분 수집이기 때문이다. 같은 봉을 다시
    받아도 `upsert` 가 덮어쓰므로 틀리지는 않지만, 매번 10년치를 받을 이유가 없다.
    """
    from datetime import timedelta

    if from_date.strip():
        try:
            return datetime.strptime(from_date.strip(), "%Y-%m-%d").replace(tzinfo=UTC)
        except ValueError:
            raise ConfigError(f"from 날짜 형식이 아니다: {from_date!r} (YYYY-MM-DD)") from None

    last: datetime | None = repo.last_ts(symbol, tf)  # type: ignore[attr-defined]
    if last is not None:
        return last + timedelta(seconds=tf.seconds())
    # 처음 받는 종목: 일봉은 넉넉히, 분봉은 무료 티어가 주는 만큼만.
    days = 3650 if not tf.is_intraday() else 30
    return end - timedelta(days=days)


def no_bars_error(symbol: str, tf: Timeframe, detail: str = "") -> ConfigError:
    """ "저장된 봉이 없다" 예외. **화면이 알아보고 받기 버튼을 띄운다.**

    문구로 `data sync` 를 안내하지 않는 이유: 화면에서 종목을 고르게 해 놓고
    해결책은 터미널에 있다고 말하면, 사용자는 화면을 떠나야 한다. 대신 예외에
    `code`/`symbol`/`tf` 를 달아 그 자리에서 받을 수 있게 한다.
    """
    where = f" {detail}" if detail else ""
    exc = ConfigError(f"저장된 봉이 없다: {symbol} {tf.value}{where}")
    # 문자열을 파싱하게 하지 않는다. 문구를 고치면 화면이 조용히 깨진다.
    exc.code = "no_bars"  # type: ignore[attr-defined]
    exc.symbol = symbol  # type: ignore[attr-defined]
    exc.tf = tf.value  # type: ignore[attr-defined]
    return exc


def search_symbols(lookup: object, query: str) -> list[dict[str, Any]]:
    """심볼 검색 (yfinance). 주문 가능 여부를 함께 돌려준다.

    `supported=False` 인 항목도 **숨기지 않고** 이유와 함께 보여준다. 검색해도
    안 나오면 사용자는 "왜 없지"에서 멈추지만, 이유가 보이면 "Arca 라서 안 되는구나"
    까지 안다.
    """
    rows = lookup.search(query)  # type: ignore[attr-defined]
    return [
        {
            "symbol": r.symbol,
            "name": r.name,
            "yf_exchange": r.yf_exchange,
            "kis_exchange": r.kis_exchange.value if r.kis_exchange else None,
            "quote_type": r.quote_type,
            "currency": r.currency,
            "supported": r.supported,
            "reason": r.reason(),
        }
        for r in rows
    ]


def add_symbol(lookup: object, symbol: str, path: str | Path) -> dict[str, Any]:
    """검색된 심볼을 매핑 파일에 등록한다 (거래소는 yfinance 로 확인).

    **거래소를 클라이언트가 정하게 두지 않는다.** 화면이 보낸 값을 그대로 믿으면
    조작된 요청 하나로 잘못된 거래소가 커밋된다. 여기서 다시 조회해 확정한다.
    """
    from qus.exchanges import add_symbol as write_symbol

    info = lookup.lookup(symbol)  # type: ignore[attr-defined]
    if info.kis_exchange is None:
        raise ConfigError(f"{info.symbol} 는 주문할 수 없다: {info.reason()}")

    added = write_symbol(info.symbol, info.kis_exchange, path)
    return {
        "symbol": info.symbol,
        "name": info.name,
        "exchange": info.kis_exchange.value,
        "added": added,
        "already_present": not added,
    }


def universe(path: str | Path) -> dict[str, Any]:
    """유니버스 그룹별 심볼 수 (스캔 대상. 주문 가능 목록과 다르다)."""
    from qus.universe import load_universe

    try:
        uni = load_universe(path)
    except ConfigError as exc:
        return {"error": str(exc), "groups": {}}
    return {"groups": {g: len(uni.symbols(g)) for g in uni.groups()}}


# ----------------------------------------------------------------------
# 저장된 봉 / 리포트
# ----------------------------------------------------------------------
def stored_data(data_dir: str | Path) -> list[dict[str, Any]]:
    """로컬에 저장된 봉 현황. `data/parquet/{symbol}/{tf}/{yyyy}.parquet` 를 훑는다.

    DuckDB 를 열지 않는다 — 대시보드 새로고침 때마다 DB 파일을 잡으면 실행 중인
    세션과 락이 충돌한다(`cli.py` 의 지연 로딩과 같은 이유).
    """
    root = Path(data_dir) / "parquet"
    if not root.is_dir():
        return []

    rows: list[dict[str, Any]] = []
    for symbol_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        for tf_dir in sorted(p for p in symbol_dir.iterdir() if p.is_dir()):
            files = sorted(tf_dir.glob("*.parquet"))
            if not files:
                continue
            years = sorted(f.stem for f in files)
            rows.append(
                {
                    "symbol": symbol_dir.name,
                    "timeframe": tf_dir.name,
                    "years": years,
                    "files": len(files),
                    "bytes": sum(f.stat().st_size for f in files),
                }
            )
    return rows


def reports(report_dir: str | Path) -> list[dict[str, Any]]:
    """생성된 리포트 HTML 목록 (최신순)."""
    root = Path(report_dir)
    if not root.is_dir():
        return []
    rows: list[dict[str, Any]] = [
        {
            "name": f.name,
            "bytes": f.stat().st_size,
            "modified": datetime.fromtimestamp(f.stat().st_mtime, tz=UTC),
        }
        for f in root.glob("*.html")
    ]
    rows.sort(key=lambda r: r["modified"], reverse=True)
    return rows[:_MAX_ROWS]


# ----------------------------------------------------------------------
# 계좌 상태 (엔진 스냅샷 · 주문 · 체결)
# ----------------------------------------------------------------------
def portfolio(state_path: str | Path) -> dict[str, Any]:
    """엔진이 마지막으로 저장한 스냅샷 (SPEC N4).

    **브로커에 조회하지 않는다.** 여기 보이는 것은 "우리 엔진이 아는 상태"이며,
    KIS 잔고와의 대조는 세션의 reconcile 이 한다. 둘을 섞으면 화면의 숫자가
    어느 쪽 것인지 알 수 없게 된다.
    """
    from qus.adapters.store.sqlite_state import SqliteStateStore

    path = Path(state_path)
    if not path.exists():
        return {"exists": False, "positions": []}

    store = SqliteStateStore(path)
    try:
        snap = store.load_snapshot("live_engine")
        if snap is None:
            return {"exists": True, "snapshot": False, "positions": []}
        raw = snap.get("positions")
        stored: dict[str, Any] = raw if isinstance(raw, dict) else {}
        positions = [
            {
                "symbol": symbol,
                "qty": data.get("qty"),
                "avg_price": data.get("avg_price"),
                "opened_at": data.get("opened_at"),
            }
            for symbol, data in sorted(stored.items())
            if isinstance(data, dict)
        ]
        return {
            "exists": True,
            "snapshot": True,
            "cash_usd": snap.get("cash_usd"),
            "realized_pnl": snap.get("realized_pnl"),
            "positions": positions,
        }
    finally:
        store.close()


async def account(
    broker: Any,  # noqa: ANN401 - 실브로커의 읽기 전용 표면 (balance_detail/cash_detail)
    *,
    requested_env: str,
    kis_env: str,
    state_path: str | Path,
) -> dict[str, Any]:
    """**브로커에 직접 물어본** 계좌 상태 — 예수금·보유종목·수익률.

    `portfolio()` 와 나란히 있는 이유(그리고 합치지 않은 이유): `portfolio()` 는
    "우리 엔진이 아는 상태", 이쪽은 "증권사가 아는 상태"다. 둘은 결제 시차 때문에
    잠시 다를 수 있으므로 **한 숫자로 뭉개면 어느 쪽인지 알 수 없게 된다.**
    대신 여기서 둘을 **대조해서** 같은지 알려준다 — 화면이 곧 reconcile 이다.

    ## ★ 환경이 다르면 조회하지 않는다 ★

    `.env` 의 `KIS_ENV` 가 가리키는 계좌 하나만 존재한다. paper 로 설정된 시스템의
    실전 탭에서 조회하면 **모의 잔고가 '실전투자' 제목 아래 찍힌다.** 그 화면을
    보고 사람이 판단하면 그게 사고다. 네트워크를 타기 전에 막는다
    (`trading.check_gates` 의 게이트 1 과 같은 판정).

    조회 실패는 예외로 올리지 않고 `available: False` + 이유로 돌려준다. 계좌
    조회가 실패했다고 게이트·그룹·주문 폼까지 안 보이면 화면을 쓸 수 없다.
    """
    if requested_env not in ("paper", "live"):
        raise ConfigError(f"env 는 paper 또는 live 여야 한다: {requested_env!r}")

    empty: dict[str, Any] = {"positions": [], "cash": [], "totals": [], "orderable": None}
    if requested_env != kis_env:
        return {
            "available": False,
            "env": requested_env,
            "reason": (
                f"이 시스템은 {kis_env} 로 설정돼 있다 (.env 의 KIS_ENV). "
                f"{requested_env} 계좌는 조회하지 않는다 — 환경 전환은 .env 로만 한다"
            ),
            "engine": engine_view(state_path, [], compared=False),
            **empty,
        }

    try:
        rows = await broker.balance_detail()
        cash_rows = await broker.cash_detail()
    except Exception as exc:  # noqa: BLE001 - 조회 실패가 탭 전체를 죽이면 안 된다
        log.warning("account query failed", env=requested_env, error=str(exc))
        return {
            "available": False,
            "env": requested_env,
            "reason": f"계좌 조회 실패: {exc}",
            "engine": engine_view(state_path, [], compared=False),
            **empty,
        }

    positions = [
        {
            "symbol": r.symbol,
            "name": r.name,
            "qty": r.qty,
            "sellable_qty": r.sellable_qty,
            "avg_price": r.avg_price,
            "last_price": r.last_price,
            "eval_amount": r.eval_amount,
            "pnl_amount": r.pnl_amount,
            "pnl_pct": r.pnl_pct,
            "currency": r.currency,
            "exchange": r.exchange,
        }
        for r in rows
    ]
    return {
        "available": True,
        "env": requested_env,
        "as_of": rows[0].as_of if rows else None,
        "cash": _cash_view(cash_rows),
        "orderable": await _orderable_view(broker),
        "positions": positions,
        "totals": _totals(rows),
        "engine": engine_view(state_path, rows),
    }


#: 이 시스템의 기준 통화. 0 이어도 화면에서 지우지 않는다 (US 전용, SPEC §1).
_BASE_CURRENCY = "USD"

#: 주문가능금액 조회의 **기준 종목·단가**. API 가 요구해서 넣을 뿐이다.
#:
#: 실측(2026-07-28)으로 AAPL@200 / AAPL@400 / MSFT@500 셋 다 금액이 같았다
#: (99335.56). 즉 금액은 계좌 단위이고 종목·단가는 "몇 주"를 계산하기 위한
#: 입력이다. 우리는 금액만 보여주므로 무엇을 넣든 결과가 같다 — 그래도 값을
#: 고정해 둬야 화면의 숫자가 조회 때마다 흔들리지 않는다.
_ORDERABLE_REF_SYMBOL = "AAPL"
_ORDERABLE_REF_PRICE = Decimal(100)


async def _orderable_view(broker: Any) -> dict[str, Any] | None:  # noqa: ANN401
    """ "지금 얼마까지 살 수 있나" (§17-B). 실패하면 `None` — 화면은 계속 뜬다.

    ★ 이것이 사용자가 "잔고"라고 부르는 숫자다. 예수금(§17-A)이 아니다.
    원화 통합증거금 계좌는 외화예수금이 0 이어도 10만 달러를 살 수 있다.

    조회 하나가 실패했다고 예수금·보유종목까지 사라지면 안 되므로 넓게 잡는다.
    `orderable` 이 없는 브로커(테스트용 가짜 등)도 조용히 넘어간다.
    """
    query = getattr(broker, "orderable", None)
    if query is None:
        return None
    try:
        got = await query(symbol=_ORDERABLE_REF_SYMBOL, price=_ORDERABLE_REF_PRICE)
    except Exception as exc:  # noqa: BLE001 - 이 조회 하나로 계좌 화면을 죽이지 않는다
        log.warning("orderable amount query failed", error=str(exc))
        return None
    return {
        "amount": got.amount,
        "currency": got.currency,
        "exchange_rate": got.exchange_rate,
    }


def _cash_view(cash_rows: list[Any]) -> list[dict[str, Any]]:
    """통화별 현금. **잔액이 0 인 다른 통화는 숨긴다.**

    실측(2026-07-27): KIS 모의는 CNY·HKD·JPY·VND 를 전부 0 으로 채워 보낸다.
    미국 주식 전용 시스템에서 0 인 통화 네 줄은 USD 를 찾기 어렵게만 만든다.

    **USD 는 0 이어도 남긴다** — 이 계좌는 원화 통합증거금이라 외화예수금이 실제로
    0 이고(KIS_NOTES §5), 그때 칸이 통째로 사라지면 정상인지 고장인지 알 수 없다.
    0 이 아닌 통화도 남긴다: 실제 돈이 있는데 안 보이면 안 된다.
    """
    return [
        {
            "currency": c.currency,
            "deposit": c.deposit,
            "available": c.available,
            "withdrawable": c.withdrawable,
            "exchange_rate": c.exchange_rate,
        }
        for c in cash_rows
        if c.currency == _BASE_CURRENCY or c.deposit or c.available or c.withdrawable
    ]


def _totals(rows: list[Any]) -> list[dict[str, Any]]:
    """통화별 합계. **통화를 섞어 더하지 않는다** — USD 와 KRW 를 합치면 무의미하다.

    총수익률은 KIS 가 주지 않으므로(계좌합계 `output3` 는 모의 미지원, §17) 여기서
    `평가손익 / 매입금액` 으로 계산한다. **매입금액이 0 이면 `None`** 이다 —
    모르는 값을 0% 로 찍으면 손실이 안 보인다.

    자릿수는 **KIS 가 주는 종목별 수익률과 같은 두 자리**로 맞춘다. 나눗셈을 그대로
    두면 `1.423722780438760280516820393` 이 찍히고(실측 2026-07-27), 한 화면에서
    자릿수가 다르면 어느 쪽이 우리 계산값인지 헷갈린다.
    """
    by_currency: dict[str, dict[str, Decimal]] = {}
    for r in rows:
        agg = by_currency.setdefault(
            r.currency, {"eval_amount": Decimal(0), "pnl_amount": Decimal(0), "cost": Decimal(0)}
        )
        agg["eval_amount"] += r.eval_amount
        agg["pnl_amount"] += r.pnl_amount
        agg["cost"] += r.qty * r.avg_price

    out: list[dict[str, Any]] = []
    for currency, agg in sorted(by_currency.items()):
        cost = agg["cost"]
        out.append(
            {
                "currency": currency,
                "eval_amount": agg["eval_amount"],
                "pnl_amount": agg["pnl_amount"],
                "cost_amount": cost,
                "pnl_pct": (
                    (agg["pnl_amount"] / cost * 100).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    if cost
                    else None
                ),
            }
        )
    return out


def engine_view(
    state_path: str | Path, rows: list[Any], *, compared: bool = True
) -> dict[str, Any]:
    """엔진 스냅샷과 브로커 잔고를 대조한다 (세션의 `reconcile_positions` 와 같은 기준).

    **수량만 비교한다.** 평단은 KIS 와 로컬 계산이 갈릴 수 있어 대조 기준이 아니다.
    스냅샷이 없으면(세션을 한 번도 안 돌림) 불일치가 아니라 `matches: None` 이다 —
    아직 비교할 것이 없는 상태를 경고로 띄우면 늑대소년이 된다.

    ★ `compared=False` 는 **브로커에 묻지 않았다**는 뜻이다(환경 불일치·조회 실패).
    그때도 `matches: None` 이다. 실측 버그: 실전 탭에서 조회를 안 했는데 빈 `rows`
    와 빈 스냅샷이 공허하게 같아서 "엔진 = 증권사 잔고 일치"가 찍혔다. 비교한 적이
    없으면 판정도 없어야 한다 — 없는 근거로 안심시키는 화면이 가장 위험하다.
    """
    snapshot = portfolio(state_path)
    if not snapshot.get("snapshot"):
        return {"snapshot": False, "matches": None, "diff": [], "cash_usd": None}
    if not compared:
        return {
            "snapshot": True,
            "matches": None,
            "diff": [],
            "cash_usd": snapshot.get("cash_usd"),
            "realized_pnl": snapshot.get("realized_pnl"),
        }

    engine_qty = {str(p["symbol"]): _as_decimal(p["qty"]) for p in snapshot.get("positions", [])}
    broker_qty = {r.symbol: r.qty for r in rows}
    diff = [
        {
            "symbol": symbol,
            "broker_qty": broker_qty.get(symbol, Decimal(0)),
            "engine_qty": engine_qty.get(symbol, Decimal(0)),
        }
        for symbol in sorted(set(engine_qty) | set(broker_qty))
        if broker_qty.get(symbol, Decimal(0)) != engine_qty.get(symbol, Decimal(0))
    ]
    return {
        "snapshot": True,
        "matches": not diff,
        "diff": diff,
        "cash_usd": snapshot.get("cash_usd"),
        "realized_pnl": snapshot.get("realized_pnl"),
    }


def _as_decimal(value: object) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def orders(state_path: str | Path) -> dict[str, Any]:
    """미체결·UNKNOWN 주문. **UNKNOWN 이 있으면 그 심볼은 신규 주문이 막혀 있다**
    (ARCHITECTURE §7) — 화면에서 바로 보여야 하는 정보다."""
    from qus.adapters.store.sqlite_state import SqliteStateStore

    path = Path(state_path)
    if not path.exists():
        return {"exists": False, "open": [], "unknown": []}

    store = SqliteStateStore(path)
    try:
        return {
            "exists": True,
            "open": [_order_row(o) for o in store.open_orders()[:_MAX_ROWS]],
            "unknown": [_order_row(o) for o in store.unknown_orders()[:_MAX_ROWS]],
        }
    finally:
        store.close()


def fills(state_path: str | Path, symbol: str | None = None) -> list[dict[str, Any]]:
    """기록된 체결 (최근 것부터)."""
    from qus.adapters.store.sqlite_state import SqliteStateStore

    path = Path(state_path)
    if not path.exists():
        return []

    store = SqliteStateStore(path)
    try:
        rows = [
            {
                "ts": f.ts,
                "symbol": f.symbol,
                "side": f.side.value,
                "qty": f.qty,
                "price": f.price,
                "fee": f.fee,
                "client_order_id": f.client_order_id,
            }
            for f in store.fills(symbol)
        ]
    finally:
        store.close()
    rows.sort(key=lambda r: r["ts"], reverse=True)
    return rows[:_MAX_ROWS]


def _order_row(order: object) -> dict[str, Any]:
    return {
        "client_order_id": order.client_order_id,  # type: ignore[attr-defined]
        "symbol": order.symbol,  # type: ignore[attr-defined]
        "side": order.side.value,  # type: ignore[attr-defined]
        "qty": order.qty,  # type: ignore[attr-defined]
        "type": order.type.value,  # type: ignore[attr-defined]
        "status": order.status.value,  # type: ignore[attr-defined]
        "limit_price": order.limit_price,  # type: ignore[attr-defined]
        "created_at": order.created_at,  # type: ignore[attr-defined]
        "broker_order_id": order.broker_order_id,  # type: ignore[attr-defined]
    }


# ----------------------------------------------------------------------
# [막아둠] 백테스트 실행
# ----------------------------------------------------------------------
# 전략 탐색·검증은 자바 프로그램이 한다. 여기 남겨두면 체결 모델이 갈려서
# "자바에서 본 것"과 "파이썬이 실행하는 것"이 달라진다.
#
# **게이트 5는 그대로다** — 검증 기록이 없는 프리셋은 자동매매에 못 들어간다.
# 이제 그 기록을 자바가 채운다 (`import_backtest`, 아래에 살아 있다).
#
# 지우지 않았다. 주석만 걷어내면 복구된다.
#
# # ----------------------------------------------------------------------
# # 백테스트 (유일하게 무언가를 만드는 동작)
# # ----------------------------------------------------------------------
# @dataclass(frozen=True, slots=True)
# class BacktestRequest:
#     """대시보드가 받은 백테스트 요청. 문자열 파싱은 서버 계층이 끝낸 뒤 여기 온다."""
#
#     strategy: str
#     symbol: str
#     tf: Timeframe
#     cash: Decimal
#     params: dict[str, object]
#     start: datetime | None = None
#     end: datetime | None = None
#
#
# def run_backtest(
#     request: BacktestRequest,
#     *,
#     repo: object,
#     settings: dict[str, Any],
#     registry: dict[str, tuple[str, str]],
#     report_dir: str | Path,
#     now: datetime,
# ) -> dict[str, Any]:
#     """저장된 봉으로 백테스트를 돌리고 지표 + 리포트 경로를 돌려준다.
#
#     **`cli._cmd_backtest` 와 같은 엔진·같은 체결 모델을 쓴다** (D-012 의 취지).
#     화면용으로 따로 계산하지 않는다 — 그러면 CLI 와 대시보드의 숫자가 갈린다.
#     """
#     from qus.adapters.broker.sim_broker import SimBroker, SimCosts
#     from qus.adapters.indicators.numpy_set import NumpyIndicators
#     from qus.core.clock import ensure_utc, floor_to_timeframe
#     from qus.engine.backtest import BacktestEngine
#     from qus.research.report import build_metrics, render_html
#
#     if request.strategy not in registry:
#         raise ConfigError(
#             f"알 수 없는 전략이다: {request.strategy!r} ({' | '.join(sorted(registry))})"
#         )
#
#     start = request.start or datetime(1970, 1, 1, tzinfo=UTC)
#     # 진행 중인 봉은 넣지 않는다 (규칙 5). CLI 와 같은 규약.
#     end = request.end or floor_to_timeframe(ensure_utc(now), request.tf)
#
#     bars = repo.load(request.symbol, request.tf, start, end)  # type: ignore[attr-defined]
#     if not bars:
#         raise no_bars_error(request.symbol, request.tf, f"{start.date()}~{end.date()}")
#
#     import importlib
#
#     module_path, cls_name = registry[request.strategy]
#     strategy_cls = getattr(importlib.import_module(module_path), cls_name)
#     talib_functions = optional_talib()
#     # 워밍업 계산용이다. TA-Lib 함수를 쓴 규칙은 이걸 주지 않으면 생성 시점에
#     # 실패한다 — 잘못된 워밍업을 가진 전략이 엔진까지 흘러가지 않게 한다.
#     # 받는 전략만 넘긴다 (`Strategy.wants_talib_functions`).
#     extra: dict[str, object] = {}
#     if getattr(strategy_cls, "wants_talib_functions", False):
#         extra["talib_functions"] = talib_functions
#     if getattr(strategy_cls, "wants_chart_patterns", False):
#         extra["chart_patterns"] = _chart_patterns()
#     strategy = strategy_cls(params=request.params, timeframe=request.tf, **extra)
#
#     result = BacktestEngine(
#         strategy,
#         SimBroker(costs=SimCosts.from_settings(settings)),
#         NumpyIndicators(),
#         initial_cash=request.cash,
#         # 캔들 전략(D-015)이 대시보드에서도 돌아야 한다. TA-Lib 이 없으면 None 이고
#         # 그 전략만 `require_candles()` 에서 명확히 실패한다.
#         candles=_optional_candles(),  # type: ignore[arg-type]
#         talib_functions=talib_functions,
#         patterns=_chart_patterns(),
#     ).run(bars)
#
#     metrics = build_metrics(result)
#     out_dir = Path(report_dir)
#     out_dir.mkdir(parents=True, exist_ok=True)
#     filename = f"{request.symbol}_{request.strategy}_{request.tf.value}.html"
#     html = render_html(result, metrics, out_dir / filename)
#
#     log.info(
#         "dashboard backtest",
#         strategy=request.strategy,
#         symbol=request.symbol,
#         tf=request.tf.value,
#         bars=len(bars),
#         fills=result.fill_count,
#         digest=result.digest(),
#     )
#     return {
#         "strategy": result.strategy,
#         "symbols": list(result.symbols),
#         "timeframe": request.tf.value,
#         "bars": len(bars),
#         "start": bars[0].ts,
#         "end": bars[-1].ts,
#         "initial_cash": result.initial_cash,
#         "final_equity": result.final_equity,
#         "total_return_pct": result.total_return_pct,
#         "realized_pnl": result.realized_pnl,
#         "fills": result.fill_count,
#         "rejections": len(result.rejections),
#         "digest": result.digest(),
#         # 통계는 float 다 (D-007). 표시용이라 그대로 보낸다.
#         "cagr": metrics.cagr,
#         "sharpe": metrics.sharpe,
#         "max_drawdown": metrics.max_drawdown,
#         "win_rate": metrics.win_rate,
#         "trade_count": metrics.trade_count,
#         "report": html.name,
#         "rejection_rules": _count_rules(result.rejections),
#     }
#


def list_groups(directory: str | Path, *, preset_dir: str | Path) -> list[dict[str, Any]]:
    """저장된 자동매매 그룹 목록.

    각 그룹의 프리셋이 **검증됐는지**를 함께 보여준다. 화면이 "이 그룹은 못 돈다"를
    시작 버튼을 누르기 전에 알려줄 수 있어야 한다.
    """
    from qus.groups import is_validated
    from qus.groups import list_groups as load_all
    from qus.presets import load as load_preset

    out: list[dict[str, Any]] = []
    for g in load_all(directory):
        issues: list[str] = []
        # TF 비교는 **티커별**이다. 그룹 단위로 물으면 TF 가 섞인 그룹에서 터진다.
        for ticker in g.tickers:
            for name in ticker.presets:
                try:
                    preset = load_preset(name, preset_dir)
                    # ★ 게이트 5와 **같은 판정**을 써야 한다. 예전에는 여기서
                    #   `backtest is None` 만 봐서, 출처 없는 기록을 가진 그룹이
                    #   목록에서 "준비됨"으로 보이는데 시작하면 거부됐다.
                    #   `allow_unvalidated` 도 같이 본다 — 안 그러면 우회로를 켜도
                    #   목록이 "미검증"이라며 시작 버튼을 잠근다.
                    if not is_validated(preset) and not g.allow_unvalidated:
                        issues.append(f"{name}: 미검증")
                    elif preset.timeframe != ticker.timeframe:
                        issues.append(f"{ticker.symbol}/{name}: TF 불일치({preset.timeframe})")
                except ConfigError:
                    issues.append(f"{name}: 없음")
        out.append(
            {
                **g.to_dict(),
                # 화면 표 한 줄에 쓰는 파생값. `tickers` 가 진실이고 이건 요약이다.
                "presets": list(g.presets),
                "symbols": list(g.symbols),
                "start": g.start.isoformat(),
                "end": g.end.isoformat(),
                "timeframes": sorted({t.timeframe for t in g.tickers}),
                "issues": sorted(set(issues)),
            }
        )
    return out


def save_group(body: Mapping[str, Any], directory: str | Path, *, now: datetime) -> dict[str, Any]:
    """그룹 생성·수정. 같은 이름이면 덮어쓴다(수정)."""
    from qus.groups import build, save

    group = build(dict(body), now=now)
    path = save(group, directory)
    log.info("group saved", name=group.name, presets=len(group.presets))
    return {"saved": str(path), "group": group.to_dict()}


def delete_group(name: str, directory: str | Path) -> dict[str, Any]:
    from qus.groups import delete

    return {"deleted": delete(name, directory), "name": name}


def check_group(
    name: str,
    directory: str | Path,
    *,
    secrets: Secrets,
    preset_dir: str | Path,
    resolve_exchange: Any,  # noqa: ANN401
    today: date,
) -> dict[str, Any]:
    """그룹을 돌려도 되는지 확인만 한다 (**세션을 띄우지 않는다**)."""
    from qus.groups import check_runnable
    from qus.groups import load as load_group

    summary = check_runnable(
        load_group(name, directory),
        secrets=secrets,
        preset_dir=preset_dir,
        resolve_exchange=resolve_exchange,
        today=today,
    )
    summary["preview"] = True
    return summary


def rule_meta() -> dict[str, Any]:
    """전략 빌더가 조립할 수 있는 항목들. UI 가 하드코딩하지 않게 서버가 알려준다."""
    from qus.core.strategy.rules import (
        available_candles,
        available_indicators,
        available_patterns,
    )

    # `available_indicators()` 는 `dict[str, list[str]]` 로 선언돼 있어 중첩 값을
    # 담을 수 없다. 여기서 복사해 넓힌다 — core 의 시그니처를 화면 때문에 바꾸지 않는다.
    meta: dict[str, Any] = dict(available_indicators())
    meta["timeframes"] = [t.value for t in Timeframe]
    meta["talib"] = _talib_meta()
    # 차트 패턴 20종. `talib` 과 달리 `available` 플래그가 없다 — 항상 있기 때문이다.
    meta["patterns"] = available_patterns(_chart_patterns())
    # 캔들패턴 61종. TA-Lib 미설치면 빈 dict 라 화면이 그 그룹을 감춘다.
    meta["candles"] = available_candles(_optional_candles())  # type: ignore[arg-type]
    return meta


def _talib_meta() -> dict[str, Any]:
    """TA-Lib 함수 목록 + 메타데이터. 미설치면 `available: False`.

    **core 의 `available_indicators()` 에 넣지 않는다.** core 는 talib 을 모르고
    (D-001) 알 필요도 없다. 어댑터를 아는 것은 이 계층이다.

    `available` 플래그를 목록과 따로 두는 이유: 화면이 종류 자체를 숨길 근거가
    필요하다. 목록만 비우면 "TA-Lib 함수"를 골랐는데 빈 드롭다운이 남고, 사용자는
    설치가 안 된 것인지 함수가 없는 것인지 알 수 없다.

    함수를 그룹으로 미리 묶지 않고 평평한 목록 + 그룹 이름 목록으로 주는 이유:
    화면이 카테고리 드롭다운으로 걸러 쓰기 때문이다. 서버가 묶어 주면 같은
    데이터를 두 형태로 들고 있게 된다.
    """
    talib = optional_talib()
    if talib is None:
        return {"available": False, "groups": [], "functions": []}
    functions = [talib.info(name) for name in talib.names()]
    groups = sorted({str(f["group"]) for f in functions})
    return {"available": True, "groups": groups, "functions": functions}


def list_presets(directory: str | Path) -> list[dict[str, Any]]:
    """저장된 전략 프리셋 목록."""
    from qus.presets import list_presets as load_all

    return [
        {
            "name": p.name,
            "label": p.label,
            "timeframe": p.timeframe,
            "symbols": list(p.symbols),
            "cash": p.cash,
            "stop_pct": p.stop_pct,
            "created_at": p.created_at,
            "start": p.start,
            "end": p.end,
            "rules": p.rules,
            "backtest": p.backtest,
            # 검증 없이 저장된 프리셋을 화면이 구분할 수 있게 한다.
            "validated": p.backtest is not None,
        }
        for p in load_all(directory)
    ]


def create_preset(
    body: Mapping[str, Any],
    *,
    directory: str | Path,
    now: datetime,
    **_ignored: Any,
) -> dict[str, Any]:
    """전략 프리셋을 만든다 — **규칙만 저장한다. 백테스트를 돌리지 않는다.**

    ## 왜 검증을 여기서 떼어냈나

    전략 만들기는 "어떤 조건에서 살까"를 적는 곳이다. 종목도 기간도 자본도 그
    질문의 답이 아니다. 그런데 저장 시점에 백테스트를 돌리려니 그 셋이 전부
    필요해졌고, 결국 **봉이 없으면 전략을 만들 수조차 없는** 상태가 됐다
    (5분봉 규칙을 적으려는데 "5m 봉이 저장된 종목이 하나도 없다"로 막혔다).

    ## 안전은 어디서 지키나 — 게이트는 그대로다

    실계좌·모의계좌를 지키는 진짜 관문은 `qus.groups.check_runnable` 의 **게이트 5**
    ("검증되지 않은 전략이다: 백테스트를 통과한 프리셋만 자동매매에 넣을 수 있다")다.
    그건 **손대지 않았다.** `Preset.backtest` 가 `None` 이면 자동매매에 못 들어간다.

    | | 무엇이 필요한가 |
    |---|---|
    | 전략 **만들기** | 규칙이 파싱되면 된다 |
    | 전략 **자동매매에 넣기** | 백테스트 기록이 있어야 한다 (게이트 5) |

    검증은 백테스트 탭에서 종목·기간을 골라 돌리면 붙는다 (`record_backtest`).

    규칙 파싱은 여기서도 한다 — 봉이 없어도 할 수 있고, 오타를 지금 잡는 편이
    낫다. TA-Lib 이 있으면 함수 이름·출력 성분·인자까지 본다. 차트 패턴은
    설치가 필요 없으므로 **언제나** 이름·인자까지 본다.
    """
    from qus.core.strategy.rules import parse_rules
    from qus.presets import Preset, save, validate_name

    name = validate_name(str(body.get("name", "")))
    label = str(body.get("label") or name).strip()

    raw_rules = body.get("rules")
    if not isinstance(raw_rules, Mapping):
        raise ConfigError("rules 는 {'entry': [...], 'exit': [...]} 객체여야 한다")
    # ★ `patterns=` 를 빠뜨리면 오타난 패턴 이름이 저장까지 통과한다. 그러면
    # 자동매매를 시작한 뒤에야 터지고, 그때는 "전략이 신호를 안 낸다"로 보인다.
    parse_rules(
        raw_rules,
        talib=optional_talib(),
        patterns=_chart_patterns(),
        candles=_optional_candles(),  # type: ignore[arg-type]
    )

    raw_tf = str(body.get("timeframe", "")).strip()
    try:
        tf = Timeframe(raw_tf)
    except ValueError:
        valid = ", ".join(t.value for t in Timeframe)
        raise ConfigError(f"알 수 없는 타임프레임: {raw_tf!r} (가능: {valid})") from None

    stop_pct = _money(body.get("stop_pct", "0.05"), "stop_pct")
    if not Decimal(0) < stop_pct < Decimal(1):
        raise ConfigError(f"stop_pct 는 0 초과 1 미만이어야 한다: {stop_pct}")

    # 심볼·자본·기간은 **백테스트의 인자**이지 전략의 속성이 아니다. 화면에서
    # 묻지 않으며, 백테스트를 돌리면 그때 값이 기록된다.
    preset = Preset(
        name=name,
        label=label,
        rules=dict(raw_rules),
        timeframe=tf.value,
        symbols=(),
        cash=_money(body.get("cash", "100000"), "cash"),
        stop_pct=stop_pct,
        created_at=now,
        backtest=None,  # ★ 미검증. 게이트 5가 자동매매를 막는다
    )
    path = save(preset, directory)
    log.info("preset saved (unvalidated)", name=name, timeframe=tf.value)
    return {"saved": str(path), "preset": name, "validated": False}


def _reject_worthless_backtest(bars: int, fills: int) -> None:
    """한 번도 사고팔지 않은 결과는 검증이 아니다 (실측 2026-07-28).

    진입과 청산 조건이 **같은** 전략이 173봉을 0체결로 끝냈는데 "검증됨"이 됐고,
    그대로 자동매매에 들어가 2시간 동안 주문을 한 건도 내지 않았다. 백테스트가
    이미 답을 보여줬는데 우리가 삼킨 것이다.
    """
    if fills <= 0:
        raise ConfigError(
            f"체결이 한 건도 없는 백테스트다 ({bars}봉, 0체결). "
            "검증으로 인정하지 않는다 — 한 번도 사고팔지 않은 결과는 이 전략에 대해 "
            "아무것도 증명하지 않는다. 진입 조건이 실제로 참이 되는지, 진입과 청산이 "
            "같은 조건은 아닌지 확인할 것"
        )


def _reject_impossible_drawdown(drawdown: float) -> None:
    """낙폭이 -100% 를 넘으면 **자산이 0 아래**로 내려갔다는 뜻이다 (실측 2026-07-28).

    현금 계좌에서 나올 수 없다. 그 백테스트는 현금이 -$1,787만까지 갔고 10만 달러
    계좌로 1,842만 달러어치를 들고 있었다 — 청산 규칙이 없는 전략이 매 봉 매수
    신호를 냈고 아무도 막지 않았다(백테스트에 리스크 계층이 없다).
    """
    if drawdown <= -1.0:
        raise ConfigError(
            f"자산이 0 아래로 내려간 백테스트다 (최대낙폭 {drawdown * 100:.2f}%). "
            "현금 계좌에서 나올 수 없는 결과이므로 검증으로 인정하지 않는다 — "
            "없는 돈으로 사들인 것이다. 청산 규칙이 있는지, 진입 신호가 매 봉 "
            "반복되지는 않는지 확인할 것"
        )


def _num(raw: object, field: str) -> Decimal:
    """사람이 손으로 친 숫자를 `Decimal` 로. 비었거나 숫자가 아니면 거부한다."""
    if raw is None or str(raw).strip() == "":
        raise ConfigError(f"{field} 는 필수다")
    try:
        return Decimal(str(raw).strip())
    except InvalidOperation:
        raise ConfigError(f"{field} 가 숫자가 아니다: {raw!r}") from None


def import_backtest(
    name: str,
    body: Mapping[str, Any],
    *,
    directory: str | Path,
    now: datetime,
) -> dict[str, Any]:
    """**자바에서 본 검증 결과**를 프리셋에 붙인다 (D-019 워크플로).

    전략은 자바에서 고르고 집행은 파이썬이 한다. 그런데 게이트 5는 "백테스트
    기록이 있는 프리셋만" 자동매매에 넣는다 — 실계좌를 지키는 마지막 관문이다.
    그 관문을 열지 않고 통과시키는 방법이 이것이다: **사람이 옮겨 적는다.**

    ## 손으로 친 값이라 더 엄격하다

    우리 엔진이 계산한 값이 아니다. 오타 하나가 검증을 통과시킨다. 그래서
    파이썬 백테스트와 **같은 가드**를 그대로 쓰고(0체결·자산 음수), 자리를 바꿔
    적는 흔한 실수(봉 수 < 체결 수)도 막는다.

    ## 낙폭은 퍼센트로 받는다

    화면에 `-8.5%` 로 보이는 값을 그대로 친다. 소수(-0.085)로 받으면 -85% 를
    -0.85% 로 오해해 통과시킨다. 저장은 파이썬 백테스트와 같은 소수 단위로 해서
    화면이 한 벌로 그린다.
    """
    from dataclasses import replace

    from qus.presets import load, save

    # ★ 없는 전략이면 **자바 규칙으로 만들어 준다** (아래 `_create_from_java`).
    # 사람이 옮겨 적는 단계 자체가 사라지므로 오타가 날 자리가 없다.
    created = _create_from_java(name, body, directory=directory, now=now)
    preset = load(name, directory)  # 없으면 예외 — 그대로 올린다

    symbol = str(body.get("symbol", "")).strip().upper()
    if not symbol:
        raise ConfigError("symbol 은 필수다 — 무엇으로 검증했는지 모르는 기록은 인정하지 않는다")

    # ★ 자바 규칙과 대조한다 (아래 `_match_rules`). 옮겨 적기가 틀리면 여기서 걸린다.
    matched = _match_rules(preset, body.get("rules"))

    bars = int(_num(body.get("bars"), "bars"))
    fills = int(_num(body.get("fills"), "fills"))
    _reject_worthless_backtest(bars, fills)
    if fills > bars:
        raise ConfigError(
            f"체결({fills})이 봉 수({bars})보다 많다. 옮겨 적을 때 자리를 바꾸지 않았는지 확인할 것"
        )

    drawdown_pct = _num(body.get("max_drawdown_pct"), "max_drawdown_pct")
    _reject_impossible_drawdown(float(drawdown_pct) / 100.0)

    start = str(body.get("start", "")).strip()
    end = str(body.get("end", "")).strip()
    record: dict[str, Any] = {
        # ★ 출처. 이 숫자가 우리 엔진에서 나온 것이 아님을 나중에도 알아야 한다.
        "source": "java",
        # 자바 규칙과 대조했는가. **False 면 옮겨 적기가 맞는지 아무도 확인하지
        # 않았다는 뜻**이다 — 화면이 그렇게 표시한다.
        "rules_matched": matched,
        "symbol": symbol,
        "bars": bars,
        "fills": fills,
        "total_return_pct": str(_num(body.get("total_return_pct"), "total_return_pct")),
        "max_drawdown": float(drawdown_pct) / 100.0,
        "ran_at": now.isoformat(),
    }
    if str(body.get("win_rate_pct", "")).strip():
        record["win_rate"] = float(_num(body["win_rate_pct"], "win_rate_pct")) / 100.0
    if str(body.get("sharpe", "")).strip():
        record["sharpe"] = float(_num(body["sharpe"], "sharpe"))
    if start or end:
        record["period"] = f"{start}~{end}"
    if str(body.get("note", "")).strip():
        record["note"] = str(body["note"]).strip()

    save(replace(preset, symbols=(symbol,), backtest=record), directory)
    log.warning(
        "preset validated from java result",
        name=name,
        symbol=symbol,
        fills=fills,
        rules_matched=matched,
    )
    return {
        "preset": name,
        "validated": True,
        "source": "java",
        "rules_matched": matched,
        "created": created,
        "backtest": record,
    }


def _create_from_java(
    name: str, body: Mapping[str, Any], *, directory: str | Path, now: datetime
) -> bool:
    """없는 전략이면 자바 규칙으로 만든다. 이미 있으면 아무것도 하지 않는다.

    ## 왜 만들어 주나

    원래 흐름은 "자바에서 보고 → 사람이 파이썬에서 똑같이 만들고 → 성적을 붙인다"
    였다. 그 가운데 단계가 **오타가 나는 유일한 자리**다. 자바가 규칙을 기계가
    읽을 수 있게 내보내 주는 지금, 옮겨 적을 이유가 없다.

    만들어서 쓰면 대조가 **동어반복**이 된다(같은 JSON 으로 만들었으니 당연히
    같다). 그게 목적이다 — 비교해서 잡는 것보다 **틀릴 자리를 없애는 편**이 낫다.

    ## 규칙만으로는 전략이 되지 않는다

    자바의 "파이썬용 규칙 복사"는 `{"entry": [...], "exit": [...]}` 만 준다.
    전략에는 그 밖에 **TF** 가 필요하다(전략의 속성이고, 티커 설정과 맞지 않으면
    그룹이 시작되지 않는다). 손절은 기본값이 있지만 TF 는 추측할 수 없다 —
    없으면 만들지 않고 무엇이 필요한지 알려 준다.

    보호 청산(손절·익절·트레일링·ATR·보유기간)은 **규칙이 아니라 티커 설정**이라
    여기서 만들지 않는다. 자바 내보내기도 그것들을 규칙 JSON 에서 빼고 따로
    보여 준다 — 사용자가 그룹 화면에서 옮겨 적는다.
    """
    from qus.presets import exists

    if exists(name, directory):
        return False

    rules = body.get("rules")
    if rules is None or (isinstance(rules, str) and not rules.strip()):
        raise ConfigError(
            f"{name!r} 전략이 없다. 자바 규칙 JSON 을 함께 붙여넣으면 그걸로 만들어 준다"
        )
    timeframe = str(body.get("timeframe", "")).strip()
    if not timeframe:
        raise ConfigError(
            f"{name!r} 전략을 만들려면 타임프레임이 필요하다. 자바 규칙 JSON 에는 없는 "
            "값이라 화면에서 골라야 한다 — 티커 설정의 TF 와 같아야 그룹이 시작된다"
        )

    if isinstance(rules, str):
        try:
            rules = json.loads(rules)
        except ValueError as exc:
            raise ConfigError(f"자바 규칙이 JSON 이 아니다: {exc}") from None

    create_preset(
        {
            "name": name,
            "label": str(body.get("label") or "").strip() or name,
            "rules": rules,
            "timeframe": timeframe,
            "stop_pct": body.get("stop_pct", "0.05"),
        },
        directory=directory,
        now=now,
    )
    log.warning("preset created from java rules", name=name, timeframe=timeframe)
    return True


def _match_rules(preset: object, raw: object) -> bool:
    """자바가 보낸 규칙이 이 프리셋의 규칙과 **같은지** 확인한다.

    ## 왜 필요한가 (실측 2026-08-04)

    이 워크플로를 고른 이유가 "자바에서 본 것과 다른 것을 실행하지 않기 위해서"인데,
    정작 그 한 지점만 검사가 없었다. 자바에서 `RSI < 30` 을 보고 파이썬에 `RSI < 70`
    으로 잘못 적어도 자바 성적이 그대로 붙고 게이트 5를 통과했다. 사람이 손으로
    옮기는 구조라 오타는 **반드시** 난다.

    ## 표기가 달라도 같은 규칙이면 통과해야 한다

    `"cci"` 와 `"CCI"`, `offset: 0` 이 있고 없고, `30` 과 `30.0` 은 같은 규칙이다.
    그래서 dict 를 직접 비교하지 않고 **양쪽을 같은 파서에 통과시켜** `RuleSpec`
    으로 만든 뒤 비교한다. `Operand` 가 frozen dataclass 라 `==` 가 정확하고,
    파싱이 대소문자·기본값·타입을 한 곳에서 정규화한다.

    덤으로 **자바가 보낸 규칙도 유효해야 한다** — 파이썬이 표현할 수 없는 것을
    보내면 그 자리에서 걸린다.

    ## 안 보내면 거부하지 않는다

    자바 쪽에 내보내기가 아직 없을 수 있다. 그때는 `False` 를 돌려주고 기록에
    남긴다 — 화면이 "규칙 대조 안 됨"으로 표시한다. 없는 것을 필수로 만들면
    지금 있는 흐름이 통째로 막힌다.
    """
    from qus.core.strategy.rules import parse_rules

    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return False
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise ConfigError(f"자바 규칙이 JSON 이 아니다: {exc}") from None
    if not isinstance(raw, Mapping):
        raise ConfigError("자바 규칙은 {'entry': [...], 'exit': [...]} 객체여야 한다")

    kw = {
        "talib": optional_talib(),
        "patterns": _chart_patterns(),
        "candles": _optional_candles(),
    }
    theirs = parse_rules(raw, **kw)  # type: ignore[arg-type]
    ours = parse_rules(preset.rules, **kw)  # type: ignore[attr-defined,arg-type]
    if theirs == ours:
        return True

    raise ConfigError(
        "자바 규칙과 이 전략의 규칙이 다르다. 옮겨 적기가 틀렸거나 자바에서 "
        "다른 전략을 복사한 것이다. "
        f"[파이썬] {ours.describe()} / [자바] {theirs.describe()}"
    )


def record_backtest(
    name: str,
    result: Mapping[str, Any],
    *,
    directory: str | Path,
    now: datetime,
) -> None:
    """백테스트 결과를 프리셋에 기록한다 — 이걸로 **검증된 프리셋**이 된다.

    게이트 5가 보는 것이 이 값이다. 백테스트를 돌리지 않은 프리셋은 자동매매에
    들어갈 수 없고, 돌리면 여기서 기록이 붙어 들어갈 수 있게 된다.

    ## ★ 체결이 0 이면 검증이 아니다 (실측 2026-07-28) ★

    진입과 청산 조건이 **같은** 전략이 173봉을 돌아 **0 체결**로 끝났는데 그대로
    "검증됨"이 됐고, 자동매매 그룹에 들어가 2시간 동안 주문을 한 건도 내지 않았다.
    사용자는 "5분봉 MACD 인데 신호가 한 번도 안 나오는 게 말이 되냐"고 물었다 —
    말이 됐다. 그 전략은 애초에 살 수 없는 전략이었고, **백테스트가 그걸 이미
    보여줬는데 우리가 통과시켰다.**

    한 번도 사고팔지 않은 백테스트는 그 전략에 대해 아무것도 증명하지 않는다.
    수익률 0%·샤프 0 은 "손익이 없었다"가 아니라 "거래가 없었다"는 뜻이다.
    """
    from dataclasses import replace

    from qus.presets import load, save

    # ★ 자바 검증을 파이썬 백테스트가 조용히 대체하지 않는다 (D-019 워크플로).
    #   전략 선택은 자바가 하고, 파이썬 백테스트에는 **리스크 계층이 없다**
    #   (`BacktestEngine(risk=None)`) — 같은 전략도 다르게 나온다. 그 결과가
    #   자바 기록을 덮으면, 사람은 자바에서 본 성적을 믿으면서 실제로는 다른
    #   근거로 자동매매를 돌리게 된다.
    existing = load(name, directory).backtest or {}
    if existing.get("source") == "java":
        raise ConfigError(
            f"{name} 은 자바에서 검증된 전략이다 (기간 {existing.get('period', '?')}). "
            "파이썬 백테스트 결과로 덮어쓰지 않는다 — 이쪽은 리스크 계층 없이 돌기 때문에 "
            "같은 전략도 다르게 나온다. 갱신하려면 자바 결과를 다시 가져올 것"
        )

    _reject_worthless_backtest(int(result["bars"]), int(result["fills"]))

    # ★ 낙폭이 -100% 를 넘으면 **자산이 0 아래로 내려갔다**는 뜻이다 (실측 2026-07-28).
    #   현금 계좌에서 일어날 수 없다. 실제로 그 백테스트는 현금이 -$1,787만까지 갔고
    #   10만 달러 계좌로 1,842만 달러어치를 들고 있었다 — 청산 규칙이 없는 전략이
    #   매 봉 매수 신호를 냈고, 아무도 그것을 막지 않았기 때문이다.
    #
    #   시뮬 브로커는 매수여력을 **일부러** 검사하지 않는다("리스크 계층의 책임",
    #   `sim_broker` docstring). 그런데 백테스트에는 그 리스크 계층이 없다
    #   (`BacktestEngine(risk=None)`). 그 비대칭이 진짜 결함이고 별도로 고쳐야 한다.
    #   여기서는 최소한 **불가능한 결과가 자동매매로 넘어가지 않게** 막는다.
    _reject_impossible_drawdown(float(result["max_drawdown"]))

    # `run_backtest` 는 `symbols`(복수)를 준다 — 엔진이 다종목을 다루기 때문이다.
    # 프리셋은 "무엇으로 검증했나" 하나만 남기면 되므로 첫 번째를 쓴다.
    symbols = tuple(str(x) for x in result["symbols"])
    preset = load(name, directory)
    save(
        replace(
            preset,
            symbols=symbols,
            backtest={
                "symbol": symbols[0] if symbols else "",
                "bars": result["bars"],
                "fills": result["fills"],
                "total_return_pct": str(result["total_return_pct"]),
                "sharpe": result["sharpe"],
                "max_drawdown": result["max_drawdown"],
                "win_rate": result["win_rate"],
                "digest": result["digest"],
                "report": result["report"],
                "ran_at": now.isoformat(),
            },
        ),
        directory,
    )
    log.info("preset validated", name=name, digest=result["digest"])


def delete_preset(name: str, directory: str | Path) -> dict[str, Any]:
    from qus.presets import delete

    removed = delete(name, directory)
    return {"deleted": removed, "name": name}


def _money(raw: object, field: str) -> Decimal:
    """숫자를 `Decimal` 로. **float 를 거치지 않는다** (D-007)."""
    try:
        return Decimal(str(raw).strip())
    except InvalidOperation:
        raise ConfigError(f"{field} 가 숫자가 아니다: {raw!r}") from None


def _date(raw: str) -> datetime | None:
    """`YYYY-MM-DD` → UTC 자정. 비어 있으면 None (naive 금지, 규칙 3)."""
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d").replace(tzinfo=UTC)
    except ValueError:
        raise ConfigError(f"날짜 형식이 아니다: {raw!r} (YYYY-MM-DD)") from None


def chart(
    repo: object,
    symbol: str,
    tf: Timeframe,
    *,
    indicators: object,
    limit: int = 300,
    now: datetime,
    state_path: str | Path | None = None,
    sma_fast: int = 20,
    sma_slow: int = 60,
) -> dict[str, Any]:
    """차트 탭 데이터 — OHLC + 지표 + 그 종목의 체결 내역.

    **저장된 봉만 쓴다** (네트워크 없음). 없으면 `no_bars_error` 로 알린다 —
    화면이 그 표식을 보고 받기 버튼을 띄운다.

    지표는 화면 표시용이라 `float` 다 (D-007). 봉의 가격은 `Decimal` 로 두고
    JSON 에서 문자열로 나간다 — 차트는 숫자가 필요하므로 `ohlc_num` 을 따로 준다.
    """
    from qus.core.clock import ensure_utc, floor_to_timeframe

    end = floor_to_timeframe(ensure_utc(now), tf)
    # 넉넉히 읽어 마지막 limit 개만 쓴다. 지표 워밍업이 화면 밖에서 채워지게.
    start = datetime(1970, 1, 1, tzinfo=UTC)
    bars = repo.load(symbol, tf, start, end)  # type: ignore[attr-defined]
    if not bars:
        raise no_bars_error(symbol, tf)

    closes = [b.close for b in bars]
    fast = indicators.sma(closes, sma_fast) if len(bars) >= sma_fast else []  # type: ignore[attr-defined]
    slow = indicators.sma(closes, sma_slow) if len(bars) >= sma_slow else []  # type: ignore[attr-defined]
    rsi = indicators.rsi(closes, 14) if len(bars) > 14 else []  # type: ignore[attr-defined]

    tail = bars[-limit:]
    offset = len(bars) - len(tail)

    def slice_line(line: list[float]) -> list[float | None]:
        # NaN 은 JSON 이 모른다. null 로 바꿔 화면이 "값 없음"으로 그리게 한다.
        return [
            None if (i >= len(line) or _isnan(line[i])) else line[i]
            for i in range(offset, len(bars))
        ]

    fills_rows = [f for f in fills(state_path, symbol)] if state_path is not None else []

    return {
        "symbol": symbol,
        "timeframe": tf.value,
        "count": len(tail),
        "total_stored": len(bars),
        "bars": [
            {
                "ts": b.ts,
                "open": b.open,
                "high": b.high,
                "low": b.low,
                "close": b.close,
                "volume": b.volume,
            }
            for b in tail
        ],
        "indicators": {
            f"sma{sma_fast}": slice_line(fast),
            f"sma{sma_slow}": slice_line(slow),
            "rsi14": slice_line(rsi),
        },
        "fills": fills_rows,
    }


def _isnan(value: float) -> bool:
    return value != value  # NaN 은 자기 자신과 다르다


def _optional_candles() -> object | None:
    """`CandlestickSet` 구현. TA-Lib 미설치면 `None` (선택 포트, D-015)."""
    try:
        from qus.adapters.indicators.talib_candles import TalibCandlesticks
    except ImportError:
        return None
    return TalibCandlesticks()


def _chart_patterns() -> ChartPatternSet:
    """`ChartPatternSet` 구현. **`None` 이 될 수 없다.**

    위 둘과 달리 선택 포트가 아니다 — 표준 라이브러리만 쓰는 구현이라 항상
    만들어진다. 이름에 `optional_` 을 붙이지 않은 이유가 그것이다.
    """
    from qus.adapters.indicators.chart_patterns import ChartPatterns

    return ChartPatterns()


def optional_talib() -> TalibFunctionSet | None:
    """`TalibFunctionSet` 구현. TA-Lib 미설치면 `None` (선택 포트).

    `_optional_candles()` 와 달리 반환 타입이 `object` 가 아닌 이유: 여기 값은
    포트 메서드를 실제로 호출하는 데 쓰인다(`_talib_meta`). 이름에 밑줄이 없는
    것도 같은 이유로, 전략 생성·규칙 검증·메타 세 곳에서 쓴다.
    """
    try:
        from qus.adapters.indicators.talib_functions import TalibFunctions
    except ImportError:
        return None
    return TalibFunctions()


def _count_rules(rejections: object) -> dict[str, int]:
    """거부 사유별 개수. 조용히 버리지 않는다 (D-006)."""
    counts: dict[str, int] = {}
    for r in rejections:  # type: ignore[attr-defined]
        counts[r.rule] = counts.get(r.rule, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))
