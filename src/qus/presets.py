"""전략 프리셋 저장소 — 화면에서 만든 전략을 파일로 남긴다.

`config/strategies/{name}.yaml` 하나가 프리셋 하나다. D-005 가 "전략 파라미터는
`config/strategies/*.yaml` 에만" 이라고 정한 자리를 그대로 쓴다. **버전 관리
대상이다** — 어떤 전략으로 돈을 굴렸는지가 git log 에 남아야 한다.

## 프리셋은 백테스트를 통과해야 만들어진다

`create` 는 규칙을 저장하기 전에 **반드시 백테스트를 돌리고 그 요약을 함께
저장한다.** 검증하지 않은 전략이 그룹에 들어가 실계좌로 가는 경로를 막기 위한
것이다. 저장된 `backtest` 필드는 "이 전략은 이런 성적으로 검증됐다"는 기록이며,
나중에 화면이 그걸 그대로 보여준다.

## 이름은 파일명이 된다

경로 조작을 막기 위해 **영문 소문자·숫자·`-`·`_` 만** 허용한다. 사람이 읽는
이름은 `label` 에 따로 둔다(한글·공백 자유).
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import structlog
import yaml

from qus.core.errors import ConfigError

logger = structlog.get_logger(__name__)

#: 프리셋이 사는 곳. D-005 가 지정한 전략 파라미터 위치다.
DEFAULT_PRESET_DIR = Path("config/strategies")

#: 파일명이 되므로 엄격히 제한한다. 경로 구분자·상대경로가 들어올 여지를 없앤다.
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")


def validate_name(name: str) -> str:
    """프리셋 이름 검증. 파일명이 되므로 느슨하게 두지 않는다."""
    slug = name.strip().lower()
    if not _NAME_RE.fullmatch(slug):
        raise ConfigError(
            f"프리셋 이름은 영문 소문자·숫자·-·_ 만 쓸 수 있다 (1~64자): {name!r}. "
            "한글 이름은 label 에 넣을 것"
        )
    return slug


@dataclass(frozen=True, slots=True)
class Preset:
    """저장된 전략 하나.

    `rules` 는 `qus.core.strategy.rules.parse_rules` 가 읽는 그 구조 그대로다.
    여기서 다시 정의하지 않는다 — 두 벌이 되면 언젠가 갈린다.
    """

    name: str
    label: str
    rules: dict[str, Any]
    timeframe: str
    symbols: tuple[str, ...]
    cash: Decimal
    stop_pct: Decimal
    created_at: datetime
    start: str = ""
    end: str = ""
    #: 저장 시점에 돌린 백테스트 요약. **비어 있으면 검증되지 않은 프리셋이다.**
    backtest: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "rules": self.rules,
            "timeframe": self.timeframe,
            "symbols": list(self.symbols),
            # 돈은 문자열로 쓴다. YAML 이 float 로 읽으면 이진 오차가 들어온다 (D-007).
            "cash": str(self.cash),
            "stop_pct": str(self.stop_pct),
            "created_at": self.created_at.isoformat(),
            "start": self.start,
            "end": self.end,
            "backtest": self.backtest,
        }


def _to_preset(raw: dict[str, Any], where: Path) -> Preset:
    def need(key: str) -> Any:  # noqa: ANN401 - YAML 값 타입이 키마다 다르다
        if key not in raw:
            raise ConfigError(f"{where}: 프리셋에 {key!r} 가 없다")
        return raw[key]

    rules = need("rules")
    if not isinstance(rules, dict):
        raise ConfigError(f"{where}: rules 는 객체여야 한다")

    symbols = raw.get("symbols") or []
    if not isinstance(symbols, list):
        raise ConfigError(f"{where}: symbols 는 배열이어야 한다")

    try:
        cash = Decimal(str(need("cash")))
        stop_pct = Decimal(str(raw.get("stop_pct", "0.05")))
    except Exception as exc:  # noqa: BLE001 - Decimal 이 내는 예외 종류가 여럿이다
        raise ConfigError(f"{where}: cash/stop_pct 가 숫자가 아니다") from exc

    created = raw.get("created_at")
    try:
        created_at = datetime.fromisoformat(str(created)) if created else datetime.now(UTC)
    except ValueError:
        created_at = datetime.now(UTC)

    return Preset(
        name=validate_name(str(need("name"))),
        label=str(raw.get("label") or raw["name"]),
        rules=rules,
        timeframe=str(need("timeframe")),
        symbols=tuple(str(s).upper() for s in symbols),
        cash=cash,
        stop_pct=stop_pct,
        created_at=created_at,
        start=str(raw.get("start") or ""),
        end=str(raw.get("end") or ""),
        backtest=raw.get("backtest") if isinstance(raw.get("backtest"), dict) else None,
    )


def path_of(name: str, directory: str | Path = DEFAULT_PRESET_DIR) -> Path:
    return Path(directory) / f"{validate_name(name)}.yaml"


def exists(name: str, directory: str | Path = DEFAULT_PRESET_DIR) -> bool:
    """그 이름의 프리셋이 있는가.

    `load` 를 try/except 로 감싸 쓰지 않는 이유: 파일이 있는데 **YAML 이 깨진**
    경우까지 "없다"로 삼키게 된다. 그러면 자바 규칙으로 새로 만들어 덮어써서
    사용자가 고치던 파일이 사라진다. 있는지만 묻는 질문에는 있는지만 답한다.
    """
    return path_of(name, directory).exists()


def load(name: str, directory: str | Path = DEFAULT_PRESET_DIR) -> Preset:
    p = path_of(name, directory)
    if not p.exists():
        raise ConfigError(f"프리셋이 없다: {name}")
    try:
        with p.open(encoding="utf-8") as f:
            raw = yaml.safe_load(f)
    except yaml.YAMLError as exc:
        # 어댑터(yaml) 예외를 도메인 예외로 바꾼다 (CLAUDE.md §6). 안 그러면
        # 파일 하나가 깨졌을 때 목록 조회가 통째로 죽는다.
        raise ConfigError(f"{p}: YAML 을 읽을 수 없다: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{p}: 프리셋은 매핑이어야 한다")
    return _to_preset(raw, p)


def list_presets(directory: str | Path = DEFAULT_PRESET_DIR) -> list[Preset]:
    """저장된 프리셋 전부 (최근 생성 순).

    깨진 파일 하나가 목록 전체를 죽이지 않게, 못 읽는 것은 건너뛰고 로그만 남긴다.
    """
    root = Path(directory)
    if not root.is_dir():
        return []
    out: list[Preset] = []
    for p in sorted(root.glob("*.yaml")):
        try:
            out.append(load(p.stem, root))
        except ConfigError as exc:
            logger.warning("skipping unreadable preset", path=str(p), error=str(exc))
    out.sort(key=lambda x: x.created_at, reverse=True)
    return out


def save(preset: Preset, directory: str | Path = DEFAULT_PRESET_DIR) -> Path:
    """프리셋을 파일로 쓴다. 같은 이름이 있으면 덮어쓴다(수정)."""
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    p = root / f"{preset.name}.yaml"
    p.write_text(
        yaml.safe_dump(preset.to_dict(), allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    logger.info("preset saved", name=preset.name, path=str(p))
    return p


def delete(name: str, directory: str | Path = DEFAULT_PRESET_DIR) -> bool:
    """프리셋 삭제. 없었으면 False."""
    p = path_of(name, directory)
    if not p.exists():
        return False
    p.unlink()
    logger.info("preset deleted", name=name, path=str(p))
    return True
