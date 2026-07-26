"""전략 그룹 — 프리셋 + 티커 + 실행 설정을 묶어 자동매매 단위로 만든다.

`config/groups/{name}.yaml` 하나가 그룹 하나다. 프리셋과 같은 이유로 **버전
관리 대상**이다 — 어떤 그룹이 언제 돌았는지가 git log 에 남아야 한다.

## 그룹은 "돌려도 되는가"를 스스로 답한다

`check_runnable()` 이 세션을 시작하기 전에 통과해야 할 조건을 전부 확인한다.
대시보드의 시작 버튼도, CLI 도 같은 함수를 부른다 — 두 경로가 다른 검사를 하면
한쪽으로 우회할 수 있다.

1. **환경 일치** — `env` 가 `.env` 의 `KIS_ENV` 와 다르면 거부
2. **실계좌 게이트** — `env=live` 는 `LIVE_TRADING_ENABLED` 필요 (규칙 6)
3. **킬스위치** — 켜져 있으면 시작하지 않는다 (시작해도 즉시 죽는다)
4. **프리셋 검증** — 백테스트 기록이 없는 프리셋은 거부. 검증 안 된 전략이
   자동으로 주문을 내는 것이 이 시스템에서 가장 피하고 싶은 상태다
5. **거래소 해석** — 매핑에 없는 티커가 하나라도 있으면 거부 (④-a)
6. **매매 기간** — 오늘이 `[start, end]` 안에 있어야 한다. 지난 그룹은 안 돈다
7. **구독 상한** — 티커 수가 `KIS_WS_MAX_SUBSCRIPTIONS` 를 넘으면 거부
8. **TA-Lib 요구 충족** — 프리셋이 TA-Lib 함수를 쓰는데 설치돼 있지 않으면 거부.
   프리셋을 만들 때는 있었어도 다른 기계에서 시작할 때 없을 수 있다. 조용히
   시작해서 첫 봉에 세션이 죽는 것이 가장 나쁜 결과다

## 매매 기간은 필수다

`start`/`end` 를 비워 둘 수 없다. 무기한 자동매매는 정확히 "켜 놓고 잊는" 상태이고,
그게 사고가 되는 방식이다. "하루만" 은 `start == end` 로 표현한다.
"""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import structlog
import yaml

from qus.core.errors import ConfigError
from qus.core.models import OrderType

logger = structlog.get_logger(__name__)

#: 그룹이 사는 곳.
DEFAULT_GROUP_DIR = Path("config/groups")

#: 프리셋과 같은 규칙 — 파일명이 되므로 엄격히 제한한다.
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")

#: 그룹이 쓸 수 있는 주문 유형. **시장가는 KIS 가 제공하지 않는다** (KIS_NOTES §12):
#: 미국 주식 매수에 일반 시장가 코드가 없고 모의투자는 매수·매도 모두 지정가만이다.
#: `MARKETABLE_LIMIT` 이 그 대체재로, 즉시 체결을 노리는 지정가다 (§3-6).
ORDER_TYPES: dict[str, OrderType] = {
    "LIMIT": OrderType.LIMIT,
    "MARKETABLE_LIMIT": OrderType.MARKETABLE_LIMIT,
}


def talib_installed() -> bool:
    """TA-Lib 어댑터를 **실제로 import 할 수 있는지.**

    `importlib.util.find_spec` 으로 확인하지 않는 이유: TA-Lib 은 파이썬 모듈이
    있어도 C 라이브러리 로드에 실패할 수 있다. 세션 프로세스가 실제로 겪는 것과
    **같은 조건**으로 확인해야 게이트가 의미를 갖는다.
    """
    try:
        import qus.adapters.indicators.talib_functions  # noqa: F401
    except ImportError:
        return False
    return True


def validate_name(name: str) -> str:
    slug = name.strip().lower()
    if not _NAME_RE.fullmatch(slug):
        raise ConfigError(f"그룹 이름은 영문 소문자·숫자·-·_ 만 쓸 수 있다 (1~64자): {name!r}")
    return slug


def _parse_date(raw: str, field: str) -> date:
    text = str(raw).strip()
    if not text:
        raise ConfigError(
            f"{field} 는 필수다 (YYYY-MM-DD). 무기한 자동매매는 만들지 않는다 — "
            "하루만 돌리려면 start 와 end 를 같은 날로 둘 것"
        )
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        raise ConfigError(f"{field} 날짜 형식이 아니다: {raw!r} (YYYY-MM-DD)") from None


@dataclass(frozen=True, slots=True)
class Group:
    """자동매매 그룹 하나."""

    name: str
    label: str
    env: str
    presets: tuple[str, ...]
    symbols: tuple[str, ...]
    order_type: str
    cash: Decimal
    timeframe: str
    start: date
    end: date
    created_at: datetime
    enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "env": self.env,
            "presets": list(self.presets),
            "symbols": list(self.symbols),
            "order_type": self.order_type,
            "cash": str(self.cash),  # 돈은 문자열 (D-007)
            "timeframe": self.timeframe,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "created_at": self.created_at.isoformat(),
            "enabled": self.enabled,
        }

    def window_contains(self, day: date) -> bool:
        return self.start <= day <= self.end

    def is_single_day(self) -> bool:
        return self.start == self.end


def build(body: dict[str, Any], *, now: datetime) -> Group:
    """요청 본문 → 검증된 `Group`. 형식 오류는 여기서 전부 걸러낸다."""
    name = validate_name(str(body.get("name", "")))
    label = str(body.get("label") or name).strip()

    env = str(body.get("env", "")).strip().lower()
    if env not in ("paper", "live"):
        raise ConfigError(f"env 는 paper 또는 live 여야 한다: {env!r}")

    presets = [str(p).strip() for p in (body.get("presets") or []) if str(p).strip()]
    if not presets:
        raise ConfigError("전략(presets)이 최소 하나는 있어야 한다")

    symbols = [str(s).strip().upper() for s in (body.get("symbols") or []) if str(s).strip()]
    if not symbols:
        raise ConfigError("티커(symbols)가 최소 하나는 있어야 한다")
    # 중복은 조용히 제거한다 — 같은 종목을 두 번 넣어도 두 배로 사지 않게.
    symbols = list(dict.fromkeys(symbols))

    order_type = str(body.get("order_type", "LIMIT")).strip().upper()
    if order_type not in ORDER_TYPES:
        raise ConfigError(
            f"주문 유형은 {' 또는 '.join(ORDER_TYPES)} 여야 한다: {order_type!r}. "
            "시장가는 KIS 가 제공하지 않는다 (KIS_NOTES §12)"
        )

    try:
        cash = Decimal(str(body.get("cash", "100000")).strip())
    except Exception as exc:  # noqa: BLE001 - Decimal 예외 종류가 여럿
        raise ConfigError(f"cash 가 숫자가 아니다: {body.get('cash')!r}") from exc
    if cash <= 0:
        raise ConfigError(f"cash 는 0보다 커야 한다: {cash}")

    timeframe = str(body.get("timeframe", "")).strip()
    if not timeframe:
        raise ConfigError("timeframe 은 필수다")

    start = _parse_date(body.get("start", ""), "start")
    end = _parse_date(body.get("end", ""), "end")
    if end < start:
        raise ConfigError(f"end 가 start 보다 이르다: {start} ~ {end}")

    return Group(
        name=name,
        label=label,
        env=env,
        presets=tuple(presets),
        symbols=tuple(symbols),
        order_type=order_type,
        cash=cash,
        timeframe=timeframe,
        start=start,
        end=end,
        created_at=now,
        enabled=bool(body.get("enabled", True)),
    )


def _to_group(raw: dict[str, Any], where: Path) -> Group:
    try:
        created = raw.get("created_at")
        created_at = datetime.fromisoformat(str(created)) if created else datetime.now(UTC)
    except ValueError:
        created_at = datetime.now(UTC)
    group = build({**raw, "start": raw.get("start", ""), "end": raw.get("end", "")}, now=created_at)
    if not isinstance(raw.get("enabled", True), bool):
        raise ConfigError(f"{where}: enabled 는 true/false 여야 한다")
    return group


def path_of(name: str, directory: str | Path = DEFAULT_GROUP_DIR) -> Path:
    return Path(directory) / f"{validate_name(name)}.yaml"


def load(name: str, directory: str | Path = DEFAULT_GROUP_DIR) -> Group:
    p = path_of(name, directory)
    if not p.exists():
        raise ConfigError(f"그룹이 없다: {name}")
    try:
        with p.open(encoding="utf-8") as f:
            raw = yaml.safe_load(f)
    except yaml.YAMLError as exc:
        raise ConfigError(f"{p}: YAML 을 읽을 수 없다: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{p}: 그룹은 매핑이어야 한다")
    return _to_group(raw, p)


def list_groups(directory: str | Path = DEFAULT_GROUP_DIR) -> list[Group]:
    """저장된 그룹 전부. 깨진 파일은 건너뛴다(하나 때문에 목록이 죽지 않게)."""
    root = Path(directory)
    if not root.is_dir():
        return []
    out: list[Group] = []
    for p in sorted(root.glob("*.yaml")):
        try:
            out.append(load(p.stem, root))
        except ConfigError as exc:
            logger.warning("skipping unreadable group", path=str(p), error=str(exc))
    out.sort(key=lambda g: g.created_at, reverse=True)
    return out


def save(group: Group, directory: str | Path = DEFAULT_GROUP_DIR) -> Path:
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    p = root / f"{group.name}.yaml"
    p.write_text(
        yaml.safe_dump(group.to_dict(), allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    logger.info("group saved", name=group.name, symbols=len(group.symbols))
    return p


def delete(name: str, directory: str | Path = DEFAULT_GROUP_DIR) -> bool:
    p = path_of(name, directory)
    if not p.exists():
        return False
    p.unlink()
    logger.info("group deleted", name=name)
    return True


# ----------------------------------------------------------------------
# ★ 실행 가능 여부 — 세션을 띄우기 전의 마지막 관문 ★
# ----------------------------------------------------------------------
def check_runnable(
    group: Group,
    *,
    secrets: Any,  # noqa: ANN401 - qus.config.Secrets
    preset_dir: str | Path,
    resolve_exchange: Any,  # noqa: ANN401 - Callable[[str], UsExchange]
    today: date,
) -> dict[str, Any]:
    """그룹을 돌려도 되는지 전부 확인한다. 통과하면 요약, 아니면 예외.

    **대시보드와 CLI 가 같은 함수를 부른다.** 두 경로가 다른 검사를 하면
    한쪽으로 우회할 수 있다 (모듈 docstring).
    """
    from qus.core.errors import KillSwitchActive
    from qus.core.strategy.rules import raw_uses_talib
    from qus.presets import load as load_preset

    if not group.enabled:
        raise ConfigError(f"그룹이 꺼져 있다: {group.name}")

    # 1. 환경 일치
    if group.env != secrets.kis_env:
        raise ConfigError(
            f"환경이 다르다: 그룹 {group.env!r} vs .env 의 KIS_ENV={secrets.kis_env!r}. "
            "환경 전환은 .env 로만 한다 (KIS_NOTES §8)"
        )

    # 2. 실계좌 게이트 (CLAUDE.md 규칙 6)
    if group.env == "live" and not secrets.live_trading_enabled:
        raise ConfigError(
            "실계좌 자동매매가 막혀 있다: LIVE_TRADING_ENABLED=false. "
            ".env 에서 명시적으로 켜야 한다"
        )

    # 3. 킬스위치
    kill = Path(secrets.kill_switch_file)
    if kill.exists():
        raise KillSwitchActive(f"킬스위치가 켜져 있다 ({kill}). 세션을 시작하지 않는다")

    # 4. 매매 기간
    if not group.window_contains(today):
        raise ConfigError(f"오늘({today})은 매매 기간 밖이다: {group.start} ~ {group.end}")

    # 5. 프리셋 검증 — ★ 백테스트 안 된 전략이 자동으로 주문을 내면 안 된다
    checked: list[dict[str, Any]] = []
    requires_talib: list[str] = []
    for name in group.presets:
        preset = load_preset(name, preset_dir)  # 없으면 ConfigError
        if preset.backtest is None:
            raise ConfigError(
                f"검증되지 않은 전략이다: {name}. 백테스트를 통과한 프리셋만 "
                "자동매매에 넣을 수 있다"
            )
        if preset.timeframe != group.timeframe:
            raise ConfigError(
                f"{name} 의 타임프레임({preset.timeframe})이 그룹({group.timeframe})과 다르다"
            )
        if raw_uses_talib(preset.rules):
            requires_talib.append(name)
        checked.append(
            {
                "name": name,
                "label": preset.label,
                "digest": preset.backtest.get("digest"),
                "requires_talib": name in requires_talib,
            }
        )

    # 6. 거래소 해석 (④-a)
    exchanges: dict[str, str] = {}
    for symbol in group.symbols:
        exchanges[symbol] = resolve_exchange(symbol).value  # 없으면 ConfigError

    # 7. 웹소켓 구독 상한 (KIS_NOTES §3-3)
    cap = int(getattr(secrets, "kis_ws_max_subscriptions", 15))
    if len(group.symbols) > cap:
        raise ConfigError(
            f"티커가 구독 상한을 넘는다: {len(group.symbols)} > {cap} (KIS_WS_MAX_SUBSCRIPTIONS)"
        )

    # 8. TA-Lib 요구 충족 — 없으면 세션이 장중에 죽는다. 시작 전에 막는다.
    if requires_talib and not talib_installed():
        raise ConfigError(
            f"TA-Lib 이 필요한 프리셋이다: {', '.join(requires_talib)}. "
            "설치되어 있지 않아 세션이 시작 직후 죽는다 — `uv sync --extra talib` 로 "
            "설치할 것"
        )

    return {
        "name": group.name,
        "env": group.env,
        "is_live": group.env == "live" and secrets.live_trading_enabled,
        "presets": checked,
        "requires_talib": requires_talib,
        "symbols": list(group.symbols),
        "exchanges": exchanges,
        "order_type": group.order_type,
        "timeframe": group.timeframe,
        "cash": group.cash,
        "window": f"{group.start} ~ {group.end}",
        "single_day": group.is_single_day(),
        "days_left": (group.end - today).days,
    }
