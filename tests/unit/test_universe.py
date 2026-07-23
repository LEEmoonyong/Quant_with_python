"""유니버스 로더 테스트. 네트워크를 쓰지 않는다."""

from pathlib import Path

import pytest

from qus.core.errors import ConfigError
from qus.universe import DEFAULT_UNIVERSE_PATH, Universe, load_universe

REPO_ROOT = Path(__file__).resolve().parents[2]


def write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "universe.yaml"
    p.write_text(text, encoding="utf-8")
    return p


# ----------------------------------------------------------------------
# 정상 경로
# ----------------------------------------------------------------------
def test_그룹별로_심볼을_조회한다(tmp_path: Path):
    path = write(
        tmp_path,
        """
sp500:
  - MSFT
  - AAPL
nasdaq100:
  - AAPL
""",
    )
    uni = load_universe(path)
    assert uni.symbols("sp500") == ["AAPL", "MSFT"]
    assert uni.symbols("nasdaq100") == ["AAPL"]


def test_그룹을_지정하지_않으면_전체_합집합이다(tmp_path: Path):
    """중복은 한 번만, 정렬된 순서로 나온다. 백필 대상 목록이 되므로 결정적이어야 한다."""
    path = write(
        tmp_path,
        """
sp500:
  - MSFT
  - AAPL
nasdaq100:
  - AAPL
  - NVDA
""",
    )
    uni = load_universe(path)
    assert uni.symbols() == ["AAPL", "MSFT", "NVDA"]


def test_그룹_목록은_정렬되어_나온다(tmp_path: Path):
    path = write(tmp_path, "sp500:\n  - AAPL\nnasdaq100:\n  - AAPL\n")
    assert load_universe(tmp_path / "universe.yaml").groups() == ["nasdaq100", "sp500"]
    assert path.exists()


def test_클래스주_표기를_허용한다(tmp_path: Path):
    """`BRK.B` (정본) 와 `BRK-B` (일부 벤더 표기) 를 둘 다 통과시킨다."""
    path = write(tmp_path, "sp500:\n  - BRK.B\n  - BF.B\n  - BRK-B\n")
    assert load_universe(path).symbols("sp500") == ["BF.B", "BRK-B", "BRK.B"]


def test_반환된_리스트를_바꿔도_원본이_변하지_않는다(tmp_path: Path):
    path = write(tmp_path, "sp500:\n  - AAPL\n")
    uni = load_universe(path)
    uni.symbols("sp500").append("HACK")
    assert uni.symbols("sp500") == ["AAPL"]


def test_frozen_dataclass_라_필드를_바꿀_수_없다(tmp_path: Path):
    path = write(tmp_path, "sp500:\n  - AAPL\n")
    uni = load_universe(path)
    with pytest.raises((AttributeError, TypeError)):
        uni.groups_by_name = {}  # type: ignore[misc]


# ----------------------------------------------------------------------
# 파일 / 형식 오류
# ----------------------------------------------------------------------
def test_파일이_없으면_ConfigError(tmp_path: Path):
    with pytest.raises(ConfigError):
        load_universe(tmp_path / "missing.yaml")


def test_최상위가_매핑이_아니면_ConfigError(tmp_path: Path):
    path = write(tmp_path, "- AAPL\n- MSFT\n")
    with pytest.raises(ConfigError):
        load_universe(path)


def test_빈_파일이면_ConfigError(tmp_path: Path):
    path = write(tmp_path, "")
    with pytest.raises(ConfigError):
        load_universe(path)


def test_그룹이_비어있으면_ConfigError(tmp_path: Path):
    """빈 그룹은 오타의 결과일 가능성이 높다. 조용히 0개를 백필하지 않는다."""
    path = write(tmp_path, "sp500: []\n")
    with pytest.raises(ConfigError):
        load_universe(path)


def test_그룹_값이_리스트가_아니면_ConfigError(tmp_path: Path):
    path = write(tmp_path, "sp500: AAPL\n")
    with pytest.raises(ConfigError):
        load_universe(path)


def test_그룹_이름이_비어있으면_ConfigError(tmp_path: Path):
    path = write(tmp_path, '"": [AAPL]\n')
    with pytest.raises(ConfigError):
        load_universe(path)


# ----------------------------------------------------------------------
# 심볼 검증
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    "symbol",
    [
        "aapl",  # 소문자
        "AA PL",  # 공백 포함
        " AAPL",  # 앞 공백
        "AAPL ",  # 뒤 공백
        "",  # 빈 문자열
        "AAPL.",  # 끝나는 구분자
        ".AAPL",  # 시작하는 구분자
        "AAPL1",  # 숫자
        "AAPL_B",  # 허용되지 않는 구분자
    ],
)
def test_잘못된_심볼은_ConfigError(tmp_path: Path, symbol: str):
    path = write(tmp_path, f'sp500:\n  - "{symbol}"\n')
    with pytest.raises(ConfigError):
        load_universe(path)


def test_심볼이_문자열이_아니면_ConfigError(tmp_path: Path):
    path = write(tmp_path, "sp500:\n  - 123\n")
    with pytest.raises(ConfigError):
        load_universe(path)


def test_그룹_안_중복_심볼은_ConfigError(tmp_path: Path):
    path = write(tmp_path, "sp500:\n  - AAPL\n  - AAPL\n")
    with pytest.raises(ConfigError):
        load_universe(path)


def test_그룹_사이_중복은_허용된다(tmp_path: Path):
    """AAPL 은 S&P500 이면서 나스닥100 이다. 이건 오류가 아니다."""
    path = write(tmp_path, "sp500:\n  - AAPL\nnasdaq100:\n  - AAPL\n")
    assert load_universe(path).symbols() == ["AAPL"]


def test_없는_그룹을_요청하면_ConfigError(tmp_path: Path):
    path = write(tmp_path, "sp500:\n  - AAPL\n")
    with pytest.raises(ConfigError):
        load_universe(path).symbols("sp400")


# ----------------------------------------------------------------------
# 실제 커밋된 config/universe.yaml
# ----------------------------------------------------------------------
def test_실제_유니버스_파일이_로드된다():
    uni = load_universe(REPO_ROOT / DEFAULT_UNIVERSE_PATH)
    assert isinstance(uni, Universe)
    assert uni.groups() == ["nasdaq100", "sp500"]


def test_실제_유니버스_심볼_수가_상식적인_범위다():
    """지수 구성 종목 수는 변동하지만 자릿수는 변하지 않는다.
    분기 갱신 시 파일이 반토막 나면 여기서 걸린다."""
    uni = load_universe(REPO_ROOT / DEFAULT_UNIVERSE_PATH)
    assert 490 <= len(uni.symbols("sp500")) <= 520
    assert 95 <= len(uni.symbols("nasdaq100")) <= 115
    # 나스닥100 은 대부분 S&P500 과 겹치므로 합집합이 두 그룹의 단순 합보다 작아야 한다
    assert len(uni.symbols()) < len(uni.symbols("sp500")) + len(uni.symbols("nasdaq100"))


def test_실제_유니버스에_대표_종목이_들어있다():
    """스크래이핑 결과가 엉뚱한 표를 읽었는지 확인하는 최소 방어선."""
    sp = set(load_universe(REPO_ROOT / DEFAULT_UNIVERSE_PATH).symbols("sp500"))
    assert {"AAPL", "MSFT", "NVDA", "AMZN", "JPM", "BRK.B"} <= sp
