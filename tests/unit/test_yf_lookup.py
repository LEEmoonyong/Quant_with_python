"""심볼 검색 + 거래소 자동 해석 테스트 — 네트워크 없음 (조회 함수를 주입한다).

핵심은 **모르는 거래소를 나스닥으로 때우지 않는 것**이다. ④-a 가 기본값을 없앤
이유와 같다 — Arca(SPY·IWM) 를 추측해서 주문 코드를 만들면 주문이 틀린 곳으로 간다.
"""

from pathlib import Path

import pytest

from qus.adapters.data.yf_lookup import YFinanceLookup
from qus.adapters.kis.codec import UsExchange
from qus.core.errors import ConfigError, VendorError
from qus.exchanges import add_symbol, load_exchange_map

# 실측한 Yahoo 응답 모양 (2026-07-25)
QUOTES = {
    "AAPL": {
        "symbol": "AAPL",
        "exchange": "NMS",
        "shortName": "Apple Inc.",
        "quoteType": "EQUITY",
        "currency": "USD",
    },
    "IBM": {
        "symbol": "IBM",
        "exchange": "NYQ",
        "shortName": "IBM",
        "quoteType": "EQUITY",
        "currency": "USD",
    },
    "IMO": {
        "symbol": "IMO",
        "exchange": "ASE",
        "shortName": "Imperial Oil",
        "quoteType": "EQUITY",
        "currency": "USD",
    },
    "QQQ": {
        "symbol": "QQQ",
        "exchange": "NGM",
        "shortName": "Invesco QQQ",
        "quoteType": "ETF",
        "currency": "USD",
    },
    "SPY": {
        "symbol": "SPY",
        "exchange": "PCX",
        "shortName": "SPDR S&P 500",
        "quoteType": "ETF",
        "currency": "USD",
    },
    "IWM": {
        "symbol": "IWM",
        "exchange": "PCX",
        "shortName": "iShares Russell 2000",
        "quoteType": "ETF",
        "currency": "USD",
    },
    "SAP.DE": {
        "symbol": "SAP.DE",
        "exchange": "GER",
        "shortName": "SAP SE",
        "quoteType": "EQUITY",
        "currency": "EUR",
    },
    "BTC-USD": {
        "symbol": "BTC-USD",
        "exchange": "CCC",
        "shortName": "Bitcoin",
        "quoteType": "CRYPTOCURRENCY",
        "currency": "USD",
    },
}


def make_lookup() -> YFinanceLookup:
    return YFinanceLookup(
        info_fn=lambda t: QUOTES.get(t.upper(), {}),
        search_fn=lambda q: [
            v
            for k, v in QUOTES.items()
            if q.upper() in k or q.upper() in str(v.get("shortName", "")).upper()
        ],
    )


# ----------------------------------------------------------------------
# 거래소 해석
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("symbol", "expected"),
    [
        ("AAPL", UsExchange.NASDAQ),  # NMS
        ("QQQ", UsExchange.NASDAQ),  # NGM — ETF 지만 나스닥이라 주문 가능
        ("IBM", UsExchange.NYSE),  # NYQ
        ("IMO", UsExchange.AMEX),  # ASE
    ],
)
def test_알려진_거래소는_자동_해석된다(symbol, expected):
    info = make_lookup().lookup(symbol)
    assert info.kis_exchange is expected
    assert info.supported is True
    assert info.reason() == ""


@pytest.mark.parametrize("symbol", ["SPY", "IWM"])
def test_ARCA_는_지원하지_않는다(symbol):
    """★ KIS 코드를 모르는 시장은 추측하지 않는다 (CLAUDE.md §3).

    SPY·IWM 은 NYSE Arca 상장이다. 나스닥으로 때우면 주문이 틀린 거래소로 나간다.
    """
    info = make_lookup().lookup(symbol)
    assert info.kis_exchange is None
    assert info.supported is False
    assert "Arca" in info.reason() or "PCX" in info.reason()


def test_미국_상장이_아니면_거부한다():
    info = make_lookup().lookup("SAP.DE")
    assert info.supported is False
    assert "EUR" in info.reason()


def test_주식_ETF_가_아니면_거부한다():
    info = make_lookup().lookup("BTC-USD")
    assert info.supported is False
    assert "CRYPTOCURRENCY" in info.reason()


def test_없는_심볼은_예외():
    with pytest.raises(VendorError, match="모르는 심볼"):
        make_lookup().lookup("NOPESUCH")


def test_빈_심볼은_예외():
    with pytest.raises(VendorError):
        make_lookup().lookup("   ")


# ----------------------------------------------------------------------
# 검색
# ----------------------------------------------------------------------
def test_검색은_지원_여부를_함께_준다():
    rows = make_lookup().search("I")
    assert rows, "검색 결과가 있어야 한다"
    by_symbol = {r.symbol: r for r in rows}
    if "IWM" in by_symbol:
        assert by_symbol["IWM"].supported is False  # 못 담는 것도 이유와 함께 보인다


def test_빈_검색어는_빈_목록():
    assert make_lookup().search("  ") == []


def test_검색_응답_형식이_바뀌면_시끄럽게_실패한다():
    """조용히 빈 목록을 주면 '검색 결과 없음'과 구별되지 않는다."""
    broken = YFinanceLookup(search_fn=lambda q: "not-a-list")  # type: ignore[arg-type,return-value]
    with pytest.raises((VendorError, AttributeError, TypeError)):
        broken.search("AAPL")


# ----------------------------------------------------------------------
# exchanges.yaml 쓰기
# ----------------------------------------------------------------------
@pytest.fixture
def mapping_file(tmp_path: Path) -> Path:
    p = tmp_path / "exchanges.yaml"
    p.write_text(
        '# 설명 주석은 살아남아야 한다\nNASDAQ:\n  - "AAPL"\n\nNYSE:\n  - "IBM"\n\nAMEX: []\n',
        encoding="utf-8",
    )
    return p


def test_심볼을_추가한다(mapping_file: Path):
    assert add_symbol("MSFT", UsExchange.NASDAQ, mapping_file) is True
    mapping = load_exchange_map(mapping_file)
    assert mapping["MSFT"] is UsExchange.NASDAQ
    assert mapping["AAPL"] is UsExchange.NASDAQ  # 기존 항목 보존


def test_주석이_보존된다(mapping_file: Path):
    """yaml.safe_dump 로 다시 쓰면 파일 설명이 통째로 날아간다."""
    add_symbol("MSFT", UsExchange.NASDAQ, mapping_file)
    assert "설명 주석은 살아남아야 한다" in mapping_file.read_text(encoding="utf-8")


def test_이미_있으면_변경하지_않는다(mapping_file: Path):
    before = mapping_file.read_text(encoding="utf-8")
    assert add_symbol("AAPL", UsExchange.NASDAQ, mapping_file) is False
    assert mapping_file.read_text(encoding="utf-8") == before


def test_다른_거래소에_있으면_거부한다(mapping_file: Path):
    """조용히 옮기면 주문이 틀린 거래소로 나간다."""
    with pytest.raises(ConfigError, match="이미"):
        add_symbol("AAPL", UsExchange.NYSE, mapping_file)


def test_빈_AMEX_섹션에도_추가된다(mapping_file: Path):
    assert add_symbol("UUUU", UsExchange.AMEX, mapping_file) is True
    assert load_exchange_map(mapping_file)["UUUU"] is UsExchange.AMEX


def test_추가_후_파일이_다시_읽힌다(mapping_file: Path):
    """형식을 깨뜨렸는지 add_symbol 이 스스로 재검증한다."""
    for sym in ("MSFT", "NVDA", "TSLA"):
        add_symbol(sym, UsExchange.NASDAQ, mapping_file)
    mapping = load_exchange_map(mapping_file)
    assert {"AAPL", "MSFT", "NVDA", "TSLA"} <= set(mapping)
