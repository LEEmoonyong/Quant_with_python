"""심볼 → 거래소 매핑 테스트 (Phase 4-1 ④-a).

핵심 검증은 하나다: **모르는 심볼에 기본값을 주지 않는다.** 이전 구현이 모든
심볼을 NASDAQ 으로 보던 것을 되돌리지 않게 막는 테스트다 — 거래소가 틀리면
주문이 잘못된 곳으로 나간다 (KIS_NOTES §12).

커밋된 `config/exchanges.yaml` 자체의 형식도 함께 검증한다. 파일이 깨지면
페이퍼 세션이 시작조차 못 하므로 여기서 잡는다.
"""

from pathlib import Path

import pytest

from qus.adapters.kis.codec import UsExchange
from qus.core.errors import ConfigError
from qus.exchanges import (
    DEFAULT_EXCHANGES_PATH,
    load_exchange_map,
    load_exchange_resolver,
    make_exchange_resolver,
)

REPO_EXCHANGES = Path(__file__).resolve().parents[2] / DEFAULT_EXCHANGES_PATH


def write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "exchanges.yaml"
    p.write_text(text, encoding="utf-8")
    return p


# ----------------------------------------------------------------------
# resolver 의 핵심 계약
# ----------------------------------------------------------------------
def test_모르는_심볼은_거부한다():
    """★ 이 테스트가 이 기능의 존재 이유다. 기본값 NASDAQ 으로 돌아가지 않게 막는다."""
    resolve = make_exchange_resolver({"AAPL": UsExchange.NASDAQ})
    with pytest.raises(ConfigError, match="거래소를 모르는 심볼"):
        resolve("IBM")


def test_등록된_심볼은_해당_거래소를_돌려준다():
    resolve = make_exchange_resolver({"AAPL": UsExchange.NASDAQ, "IBM": UsExchange.NYSE})
    assert resolve("AAPL") is UsExchange.NASDAQ
    assert resolve("IBM") is UsExchange.NYSE


def test_대소문자와_공백을_정규화한다():
    resolve = make_exchange_resolver({"AAPL": UsExchange.NASDAQ})
    assert resolve(" aapl ") is UsExchange.NASDAQ


def test_거부_메시지가_고칠_방법을_알려준다():
    """오류만 던지고 어디를 고치라고 안 하면 사용자가 코드를 뒤지게 된다."""
    resolve = make_exchange_resolver({})
    with pytest.raises(ConfigError, match="config/exchanges.yaml"):
        resolve("AAPL")


# ----------------------------------------------------------------------
# 로더
# ----------------------------------------------------------------------
def test_섹션별로_심볼을_읽는다(tmp_path):
    p = write(tmp_path, 'NASDAQ:\n  - "AAPL"\nNYSE:\n  - "IBM"\nAMEX: []\n')
    mapping = load_exchange_map(p)
    assert mapping["AAPL"] is UsExchange.NASDAQ
    assert mapping["IBM"] is UsExchange.NYSE
    assert len(mapping) == 2


def test_빈_섹션은_정상이다(tmp_path):
    """아직 거래하지 않는 거래소는 비어 있는 게 맞다."""
    p = write(tmp_path, 'NASDAQ:\n  - "AAPL"\nAMEX:\n')
    assert len(load_exchange_map(p)) == 1


def test_같은_심볼이_두_거래소에_있으면_거부한다(tmp_path):
    """둘 중 하나를 조용히 고르면 주문이 틀린 거래소로 나간다."""
    p = write(tmp_path, 'NASDAQ:\n  - "AAPL"\nNYSE:\n  - "AAPL"\n')
    with pytest.raises(ConfigError, match="two exchanges"):
        load_exchange_map(p)


def test_모르는_섹션은_거부한다(tmp_path):
    """ARCA/BATS 를 넣어도 조용히 무시하지 않는다 — KIS 코드를 모르기 때문이다."""
    p = write(tmp_path, 'ARCA:\n  - "SPY"\n')
    with pytest.raises(ConfigError, match="unknown exchange section"):
        load_exchange_map(p)


def test_문자열이_아닌_심볼은_거부한다(tmp_path):
    p = write(tmp_path, "NASDAQ:\n  - 123\n")
    with pytest.raises(ConfigError, match="non-string symbol"):
        load_exchange_map(p)


def test_리스트가_아니면_거부한다(tmp_path):
    p = write(tmp_path, "NASDAQ: AAPL\n")
    with pytest.raises(ConfigError, match="must be a list"):
        load_exchange_map(p)


def test_파일이_없으면_거부한다(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_exchange_map(tmp_path / "nope.yaml")


# ----------------------------------------------------------------------
# 커밋된 실제 파일
# ----------------------------------------------------------------------
def test_저장소의_exchanges_yaml_이_유효하다():
    mapping = load_exchange_map(REPO_EXCHANGES)
    assert len(mapping) > 0
    assert all(isinstance(v, UsExchange) for v in mapping.values())


def test_저장소_파일에_나스닥과_뉴욕이_모두_있다():
    """한쪽만 있으면 매핑을 만든 의미가 없다 — NASDAQ 고정과 같아진다."""
    mapping = load_exchange_map(REPO_EXCHANGES)
    assert UsExchange.NASDAQ in mapping.values()
    assert UsExchange.NYSE in mapping.values()


def test_저장소_파일에_ARCA_종목이_없다():
    """SPY 등 NYSE Arca 종목은 KIS 코드를 모르므로 넣지 않는다 (파일 주석 참고).

    누가 무심코 추가하면 이 테스트가 잡는다 — 추측한 거래소 코드로 주문이 나가는
    것을 막는 마지막 방어선이다.
    """
    mapping = load_exchange_map(REPO_EXCHANGES)
    for etf in ("SPY", "IWM", "QQQ", "DIA", "VOO"):
        assert etf not in mapping, (
            f"{etf} 는 ETF 다. KIS OVRS_EXCG_CD 를 확인하고 KIS_NOTES 에 적기 전에는 넣지 않는다"
        )


def test_기본_경로로_resolver_를_만들_수_있다():
    resolve = load_exchange_resolver(REPO_EXCHANGES)
    assert resolve("AAPL") is UsExchange.NASDAQ
    assert resolve("IBM") is UsExchange.NYSE
