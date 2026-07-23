"""core 순수성 검사 (D-001).

`src/qus/core/` 는 표준 라이브러리와 numpy 외에는 import 하지 않는다.
**이걸 눈으로 확인하지 않는다.** 리뷰에서 놓치는 순간 설계가 조용히 무너지고,
core 가 pandas 를 알게 된 뒤에는 되돌리는 비용이 커진다.

pandas 도 금지다. 도메인 객체는 Bar 리스트이지 DataFrame 이 아니다.
"""

import ast
import sys
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[2] / "src" / "qus" / "core"

# core 가 쓸 수 있는 외부 패키지. 늘리려면 DECISIONS.md 를 먼저 고친다.
ALLOWED_THIRD_PARTY = {"numpy"}

STDLIB = set(sys.stdlib_module_names)


def core_files() -> list[Path]:
    return sorted(CORE.rglob("*.py"))


def top_level(module: str) -> str:
    return module.split(".", 1)[0]


def imports_of(path: Path) -> list[tuple[str, int]]:
    """(모듈 최상위 이름, 줄번호) 목록. 함수 안의 지연 import 도 포함한다."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((top_level(alias.name), node.lineno) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:  # 상대 import 는 프로젝트 내부다
                continue
            if node.module:
                found.append((top_level(node.module), node.lineno))
    return found


def test_core_에_파일이_있다():
    """core 가 비어 있으면 아래 검사들이 통과해도 아무 의미가 없다."""
    assert core_files(), f"{CORE} 에 파이썬 파일이 없다"


@pytest.mark.parametrize("path", core_files(), ids=lambda p: p.name)
def test_core_는_허용된_것만_import_한다(path):
    violations = [
        (module, lineno)
        for module, lineno in imports_of(path)
        if module not in STDLIB and module not in ALLOWED_THIRD_PARTY and module != "qus"
    ]
    assert not violations, (
        f"{path.relative_to(CORE.parents[2])} 에서 금지된 import: {violations}\n"
        f"허용: 표준 라이브러리, {sorted(ALLOWED_THIRD_PARTY)}, qus.core.* (D-001)"
    )


@pytest.mark.parametrize("path", core_files(), ids=lambda p: p.name)
def test_core_는_pandas_를_모른다(path):
    """따로 두는 이유: 가장 흔한 위반이고, 실패 메시지가 명확해야 한다."""
    modules = {module for module, _ in imports_of(path)}
    assert "pandas" not in modules, (
        f"{path.name} 이 pandas 를 import 한다. "
        "도메인 객체는 Bar 리스트이지 DataFrame 이 아니다 (D-001)"
    )


@pytest.mark.parametrize("path", core_files(), ids=lambda p: p.name)
def test_core_는_어댑터를_import_하지_않는다(path):
    """의존성 방향은 항상 바깥 → 안쪽이다 (ARCHITECTURE §1)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    bad: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.startswith(("qus.adapters", "qus.engine", "qus.research", "qus.config")):
                bad.append(node.module)
        elif isinstance(node, ast.Import):
            bad.extend(
                a.name
                for a in node.names
                if a.name.startswith(("qus.adapters", "qus.engine", "qus.research", "qus.config"))
            )
    assert not bad, f"{path.name} 이 바깥 계층을 import 한다: {bad}"


def calls_to(func_name: str) -> list[str]:
    """core 전체에서 `func_name(...)` 호출 위치를 찾는다."""
    hits: list[str] = []
    for path in core_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        hits.extend(
            f"{path.name}:{node.lineno}"
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == func_name
        )
    return hits


def test_core_는_print_를_쓰지_않는다():
    """로깅은 structlog 로 한다 (CLAUDE.md §6)."""
    assert not calls_to("print"), f"core 에 print() 가 있다: {calls_to('print')}"


def test_core_에_float_캐스팅이_없다():
    """돈이 되는 숫자는 Decimal 이다. core 의 float() 는 리뷰 대상이다 (D-007).

    지금은 위반이 0이다. 늘어나면 여기서 막고, 정말 필요하면 이 테스트에
    예외를 적으면서 왜 필요한지 남긴다.
    """
    offenders = calls_to("float")
    assert not offenders, (
        f"core 에서 float() 캐스팅: {offenders}\n"
        "지표값이 아니라 돈을 다루는 자리인지 확인할 것 (D-007)"
    )
