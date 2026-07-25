"""심볼 검색 + 상장 거래소 조회 (yfinance).

`config/exchanges.yaml` 을 사람이 한 줄씩 채우는 대신, 검색으로 찾고 거래소를
자동으로 붙이기 위한 어댑터다 (④-a 의 후속). **주문 경로에서 직접 부르지 않는다** —
아래 "왜 주문 시점에 조회하지 않는가" 참고.

## Yahoo 거래소 코드 → KIS `OVRS_EXCG_CD` (실측 2026-07-25)

| Yahoo | 뜻 | KIS | 예 |
|---|---|---|---|
| `NMS` | Nasdaq Global Select | `NASD` | AAPL, SBUX |
| `NGM` | Nasdaq Global Market | `NASD` | QQQ |
| `NCM` | Nasdaq Capital Market | `NASD` | |
| `NYQ` | NYSE | `NYSE` | IBM, GE, BRK.B |
| `ASE` | NYSE American (구 AMEX) | `AMEX` | IMO, UUUU |
| `PCX` | **NYSE Arca** | **미확인** | SPY, IWM |
| `BTS` | Cboe BZX | **미확인** | |

**`PCX`(Arca)·`BTS` 는 KIS 코드를 모른다.** KIS_NOTES 에 없는 스펙을 추측해서
주문 코드를 만들지 않는다 (CLAUDE.md §3). 그래서 이 어댑터는 그런 종목에
`kis_exchange=None` 을 달아 돌려주고, 등록을 시도하면 거부된다. Arca 상장 ETF
(SPY·IWM 등)가 여기 해당한다 — 거래하려면 KIS 에 코드를 확인해 KIS_NOTES 에
적은 뒤 매핑에 추가해야 한다.

## 왜 주문 시점에 조회하지 않는가

yfinance 는 비공식 API 라 언제든 깨진다 (D-011). 주문 직전에 네트워크로 거래소를
정하면, yfinance 가 죽는 날 **주문 전체가 막히거나 더 나쁘게는 틀린 거래소로
나간다.** 그래서 해석 결과는 `config/exchanges.yaml` 에 **커밋되는 정적 매핑**으로
남기고, 실행 경로는 지금처럼 그 파일만 읽는다 (④-a 그대로). 이 모듈은 그 파일을
채우는 도구이지 실행 경로의 일부가 아니다.
"""

import asyncio
from dataclasses import dataclass
from typing import Any

import structlog

# 타입 스텁 부재는 pyproject 의 mypy override 에서 처리한다 (저장소 관례).
import yfinance as yf

from qus.adapters.kis.codec import UsExchange
from qus.core.errors import VendorError

logger = structlog.get_logger(__name__)

#: Yahoo 거래소 코드 → 우리 도메인 거래소. **여기 없으면 지원하지 않는다.**
#: 모르는 코드를 나스닥으로 때우지 않는다 (④-a 가 기본값을 없앤 것과 같은 이유).
_YF_EXCHANGE: dict[str, UsExchange] = {
    "NMS": UsExchange.NASDAQ,  # Nasdaq Global Select
    "NGM": UsExchange.NASDAQ,  # Nasdaq Global Market
    "NCM": UsExchange.NASDAQ,  # Nasdaq Capital Market
    "NAS": UsExchange.NASDAQ,  # 일부 응답에서 쓰이는 축약
    "NYQ": UsExchange.NYSE,  # New York Stock Exchange
    "ASE": UsExchange.AMEX,  # NYSE American (구 AMEX)
}

#: 미국 주식 전용 시스템이므로 이 외 통화·국가는 걸러낸다.
_ALLOWED_QUOTE_TYPES = {"EQUITY", "ETF"}


@dataclass(frozen=True, slots=True)
class SymbolInfo:
    """검색 결과 한 건.

    `kis_exchange` 가 `None` 이면 **주문할 수 없는 종목**이다(거래소 코드 미확인).
    화면이 그 사실을 그대로 보여줘야 사용자가 왜 못 담는지 알 수 있다.
    """

    symbol: str
    name: str
    yf_exchange: str
    kis_exchange: UsExchange | None
    quote_type: str
    currency: str

    @property
    def supported(self) -> bool:
        return self.kis_exchange is not None

    def reason(self) -> str:
        """지원하지 않는 이유. 지원하면 빈 문자열."""
        if self.supported:
            return ""
        if self.quote_type not in _ALLOWED_QUOTE_TYPES:
            return f"주식/ETF 가 아니다 ({self.quote_type})"
        if self.currency and self.currency.upper() != "USD":
            return f"미국 상장이 아니다 (통화 {self.currency})"
        return (
            f"KIS 거래소 코드를 모르는 시장이다 (Yahoo {self.yf_exchange}). "
            "KIS 에 확인해 KIS_NOTES 에 적은 뒤 추가할 것"
        )


def _first(raw: dict[str, Any], *keys: str) -> str:
    """여러 키 후보 중 처음 값이 있는 것.

    **`Ticker().info` 와 `Search().quotes` 의 키 표기가 다르다** (실측):
    상세는 `shortName`/`quoteType`, 검색은 `shortname`/`quoteType` 처럼 섞여 있다.
    한쪽만 읽으면 검색 결과의 종목명이 통째로 빈칸이 된다.
    """
    for key in keys:
        value = raw.get(key)
        if value:
            return str(value)
    return ""


def _to_info(symbol: str, raw: dict[str, Any]) -> SymbolInfo:
    yf_exchange = _first(raw, "exchange", "exchDisp").upper()
    quote_type = _first(raw, "quoteType", "quotetype", "typeDisp").upper()
    currency = _first(raw, "currency").upper()

    kis = _YF_EXCHANGE.get(yf_exchange)
    # 미국 주식/ETF 가 아니면 거래소가 맞아도 지원하지 않는다.
    if quote_type not in _ALLOWED_QUOTE_TYPES or (currency and currency != "USD"):
        kis = None

    return SymbolInfo(
        symbol=symbol.upper(),
        name=_first(raw, "shortName", "shortname", "longName", "longname"),
        yf_exchange=yf_exchange,
        kis_exchange=kis,
        quote_type=quote_type,
        currency=currency,
    )


class YFinanceLookup:
    """yfinance 기반 심볼 검색/조회.

    `search_fn`·`info_fn` 을 주입할 수 있어 테스트가 네트워크 없이 돈다.
    """

    def __init__(
        self,
        *,
        search_fn: Any = None,  # noqa: ANN401 - yfinance 반환 구조가 버전마다 다르다
        info_fn: Any = None,  # noqa: ANN401
        max_results: int = 20,
    ) -> None:
        self._search_fn = search_fn
        self._info_fn = info_fn
        self._max_results = max_results

    # ------------------------------------------------------------------
    def lookup(self, symbol: str) -> SymbolInfo:
        """티커 하나의 상세. 존재하지 않으면 `VendorError`."""
        ticker = symbol.strip().upper()
        if not ticker:
            raise VendorError("빈 심볼이다")
        raw = self._info(ticker)
        if not raw or not raw.get("exchange"):
            raise VendorError(f"yfinance 가 모르는 심볼이다: {ticker}")
        return _to_info(ticker, raw)

    def search(self, query: str) -> list[SymbolInfo]:
        """이름/티커로 검색. 미국 주식·ETF 만 남긴다.

        yfinance 의 검색 응답 구조는 버전에 따라 다르므로 방어적으로 읽는다.
        구조가 바뀌어 아무것도 못 읽으면 조용히 빈 목록을 주지 않고 실패한다
        (yfinance_rest.py 와 같은 원칙 — 조용한 빈 결과가 가장 위험하다).
        """
        q = query.strip()
        if not q:
            return []

        quotes = self._search(q)
        out: list[SymbolInfo] = []
        for item in quotes[: self._max_results]:
            if not isinstance(item, dict):
                continue
            symbol = str(item.get("symbol") or "").upper()
            if not symbol:
                continue
            out.append(_to_info(symbol, item))
        return out

    # ------------------------------------------------------------------
    def _info(self, ticker: str) -> dict[str, Any]:
        """티커 상세를 가져온다. **형식 검증은 주입 여부와 무관하게 항상 한다.**

        검증을 실제 yfinance 경로에만 두면, 주입된 가짜가 어떤 모양이든 통과해서
        테스트가 실전과 다른 것을 검증하게 된다.
        """
        if self._info_fn is not None:
            info = self._info_fn(ticker)
        else:
            try:
                info = yf.Ticker(ticker).info
            except Exception as exc:  # noqa: BLE001 - yfinance 는 온갖 예외를 낸다
                raise VendorError(f"yfinance 조회 실패 ({ticker}): {type(exc).__name__}") from exc

        if not isinstance(info, dict):
            raise VendorError(f"yfinance 응답 형식이 바뀌었다 ({ticker}): {type(info).__name__}")
        return info

    def _search(self, query: str) -> list[Any]:
        """검색 결과를 가져온다. 형식 검증은 `_info` 와 같은 이유로 항상 한다."""
        if self._search_fn is not None:
            quotes = self._search_fn(query)
        else:
            try:
                quotes = yf.Search(query, max_results=self._max_results).quotes
            except Exception as exc:  # noqa: BLE001 - 비공식 API
                raise VendorError(f"yfinance 검색 실패 ({query}): {type(exc).__name__}") from exc

        if not isinstance(quotes, list):
            raise VendorError(f"yfinance 검색 응답 형식이 바뀌었다: {type(quotes).__name__}")
        return quotes

    # ------------------------------------------------------------------
    async def lookup_async(self, symbol: str) -> SymbolInfo:
        """이벤트 루프를 막지 않게 스레드로 넘긴다 (yfinance 는 동기 API 다)."""
        return await asyncio.to_thread(self.lookup, symbol)

    async def search_async(self, query: str) -> list[SymbolInfo]:
        return await asyncio.to_thread(self.search, query)
