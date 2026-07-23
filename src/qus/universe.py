"""거래 대상 유니버스 (S&P500 / 나스닥100) 로더.

**core 바깥이다.** 목록 자체는 `config/universe.yaml` 에 정적으로 커밋되어 있고,
이 모듈은 그걸 읽어 검증만 한다.

왜 런타임에 위키피디아를 긁지 않는가:
지수 구성 종목 페이지의 표 구조는 예고 없이 바뀐다. 바뀌면 파서가 조용히 빈 목록을
돌려주고, 그건 곧 "그날 백필이 안 된 종목"이 된다. 데이터 누락은 시끄럽게 실패하는
것보다 위험하다. 목록은 사람이 분기별로 갱신하고 git log 에 남긴다.

클래스 A/B 주식 표기 (`BRK.B`, `BF.B`):
**정본은 점 표기(`BRK.B`)** 다. 거래소 상장 표기이자 위키피디아·Alpaca 가 쓰는 형태다.
`BRK-B` 같은 하이픈 표기는 yfinance 등 일부 벤더의 방언이므로, 변환은 **벤더 어댑터
안에서** 한다. 유니버스 파일에 벤더 방언을 섞으면 어느 벤더 기준인지 알 수 없게 된다.
검증기는 두 표기를 모두 통과시킨다 — 파일이 어느 쪽이든 형식 오류로 죽지 않게 하되,
정본은 점 표기라는 규칙은 파일 주석과 이 docstring에 남긴다.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

import structlog
import yaml

from qus.core.errors import ConfigError

logger = structlog.get_logger(__name__)

# 리포지토리 루트 기준 상대 경로. 절대 경로는 호출부가 만든다.
DEFAULT_UNIVERSE_PATH = Path("config/universe.yaml")

# 대문자 영문 덩어리를 점 또는 하이픈으로 이은 형태만 허용한다.
# 통과: AAPL, BRK.B, BF.B, BRK-B / 거부: aapl, "AA PL", AAPL., .AAPL, AAPL1, AAPL_B
_SYMBOL_RE = re.compile(r"[A-Z]+(?:[.-][A-Z]+)*")


@dataclass(frozen=True, slots=True)
class Universe:
    """그룹 이름 -> 심볼 튜플. 로드 시점에 이미 검증·정렬이 끝나 있다."""

    groups_by_name: Mapping[str, tuple[str, ...]]

    def groups(self) -> list[str]:
        """정의된 그룹 이름을 정렬해서 돌려준다."""
        return sorted(self.groups_by_name)

    def symbols(self, group: str | None = None) -> list[str]:
        """그룹의 심볼. `group` 이 None 이면 전체 그룹의 합집합(중복 제거·정렬).

        호출부가 반환값을 변형해도 내부 상태가 오염되지 않도록 매번 새 리스트를 만든다.
        """
        if group is None:
            merged: set[str] = set()
            for symbols in self.groups_by_name.values():
                merged.update(symbols)
            return sorted(merged)
        if group not in self.groups_by_name:
            raise ConfigError(
                f"universe group not found: {group!r} (available: {', '.join(self.groups())})"
            )
        return list(self.groups_by_name[group])


def _validate_symbols(group: str, raw: Any, where: Path) -> tuple[str, ...]:  # noqa: ANN401
    # Any 를 쓰는 이유: YAML 이 무엇을 돌려줄지 알 수 없다. 검증이 이 함수의 목적이다.
    if not isinstance(raw, list):
        raise ConfigError(f"{where}: group {group!r} must be a list, got {type(raw).__name__}")
    if not raw:
        raise ConfigError(f"{where}: group {group!r} is empty")

    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            raise ConfigError(
                f"{where}: group {group!r} has a non-string symbol: {item!r} "
                f"({type(item).__name__})"
            )
        if not _SYMBOL_RE.fullmatch(item):
            # 여기서 strip() 해주지 않는다. 조용히 고치면 파일이 계속 틀린 채로 남는다.
            raise ConfigError(
                f"{where}: group {group!r} has an invalid symbol: {item!r} "
                "(expected uppercase letters, optionally joined by '.' or '-')"
            )
        if item in seen:
            raise ConfigError(f"{where}: group {group!r} has a duplicate symbol: {item!r}")
        seen.add(item)

    return tuple(sorted(seen))


def load_universe(path: str | Path = DEFAULT_UNIVERSE_PATH) -> Universe:
    """`config/universe.yaml` 을 읽어 검증된 `Universe` 로 만든다.

    파일이 없거나, 최상위가 매핑이 아니거나, 심볼 형식이 틀리면 `ConfigError`.
    """
    p = Path(path)
    if not p.exists():
        raise ConfigError(f"universe file not found: {p}")

    with p.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)

    if not isinstance(data, dict):
        raise ConfigError(f"{p}: universe file must be a mapping, got {type(data).__name__}")
    if not data:
        raise ConfigError(f"{p}: universe file has no groups")

    groups: dict[str, tuple[str, ...]] = {}
    for name, raw in data.items():
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"{p}: group name must be a non-empty string, got {name!r}")
        groups[name] = _validate_symbols(name, raw, p)

    universe = Universe(groups_by_name=MappingProxyType(groups))
    logger.info(
        "universe loaded",
        path=str(p),
        groups={name: len(symbols) for name, symbols in groups.items()},
        total=len(universe.symbols()),
    )
    return universe
