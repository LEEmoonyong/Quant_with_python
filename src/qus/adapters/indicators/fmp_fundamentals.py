"""`FundamentalSet` 포트의 FMP 구현 — PER · EPS.

## 왜 자바와 같은 소스인가

전략은 자바에서 고르고 집행은 여기서 한다 (D-019). PER 조건으로 고른 전략을
여기서 다른 숫자로 판정하면 그 워크플로가 무의미해진다. 그래서 자바
`FmpFundamentalsClient` 와 **같은 엔드포인트·같은 필드**를 쓴다:

    GET /stable/income-statement?symbol=&period=quarter&limit=&apikey=
    → date(회계 분기 말) + epsDiluted (없으면 eps)

## ★ 자바와 **일부러 다르게** 한 것 — TTM 계산

자바 `FundamentalDataService.toTtm` 은 **연간·분기 EPS 를 한 목록에 섞은 뒤**
연속 4개를 더한다. 실측(AAPL, 2026-08-03):

    2024-09-28  TTM=23.93  ← 연간 EPS 4개의 합
    2025-12-27  TTM=12.34  ← 연간 1 + 분기 3
    2026-06-27  TTM= 8.73  ← 분기 4개 (이것만 맞다)

주가 230 이면 PER 이 9.6 과 26.3 으로 갈린다. "PER 15 이하" 조건이 거짓으로
참이 되는 구간이 생긴다. **여기서는 분기만으로 계산한다.**

## 무료 플랜의 한계

`limit` 이 최대 5 다(실측: 6 이상이면 HTTP 402). TTM 에 4분기가 필요하므로
**실제로 값이 나오는 시점은 2개**뿐이다. 집행에는 충분하지만(지금 값만 있으면
된다) 과거 구간 판정에는 거의 쓸 수 없다.

## 시점 규칙

봉 날짜마다 "그 날짜 **이하**의 가장 최근 분기"를 쓴다. 미래 실적을 끌어다 쓰면
look-ahead 이고, 분기 값 하나가 90일치 판정을 바꾸므로 특히 위험하다.

`date` 는 **회계 분기 말**이지 발표일이 아니다. 실제 발표는 4~6주 뒤라, 과거
구간을 판정하면 아직 공시되지 않은 실적을 보게 된다. 라이브 집행에서는 "지금
API 가 주는 것 = 이미 공시된 것"이라 문제가 없지만, **과거 판정에는 낙관 편향이
있다**는 것을 알고 써야 한다 (자바도 같다).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

import httpx
import structlog

from qus.core.errors import ValidationError

log = structlog.get_logger(__name__)

#: 자바 `FmpFundamentalsClient.BASE_URL` 과 같다.
_BASE_URL = "https://financialmodelingprep.com/stable/income-statement"

#: 무료 플랜 상한. **실측으로 6 이상은 HTTP 402** 다.
_MAX_LIMIT = 5

#: TTM 에 필요한 분기 수.
_TTM_QUARTERS = 4

#: 지원 지표. 자바 `ValuationLookup` 의 키와 같은 뜻이다(표기는 소문자).
_NAMES: tuple[str, ...] = ("eps", "per")

_NAN = float("nan")


@dataclass(frozen=True, slots=True)
class EpsPoint:
    """한 분기의 희석 EPS. `as_of` 는 회계 분기 말이다."""

    as_of: date
    eps: float


class FmpFundamentals:
    """`FundamentalSet` 구현. 심볼별로 한 번만 받아 캐시한다.

    캐시가 필요한 이유: 이 포트는 **봉마다** 불린다. 매번 HTTP 를 타면 장중에
    수백 번 외부 API 를 두드리게 되고, 무료 플랜의 유량을 순식간에 태운다.

    `client` 를 주입받는다 — 테스트는 `httpx.MockTransport` 를 넣어 네트워크 없이
    돈다 (`StooqVendor` 와 같은 규약).
    """

    def __init__(
        self,
        api_key: str,
        *,
        client: httpx.Client | None = None,
        timeout_sec: float = 15.0,
        cache_ttl: timedelta = timedelta(hours=12),
    ) -> None:
        self._api_key = api_key
        self._client = client
        self._timeout_sec = timeout_sec
        self._cache_ttl = cache_ttl
        #: 심볼 → (받은 시각, TTM 시계열). 빈 목록도 캐시한다 — 실패를 매 봉 재시도하지 않는다.
        self._cache: dict[str, tuple[datetime, list[EpsPoint]]] = {}

    # -- FundamentalSet ------------------------------------------------
    def names(self) -> list[str]:
        return list(_NAMES)

    def series(
        self,
        name: str,
        symbol: str,
        dates: Sequence[date],
        closes: Sequence[Decimal],
    ) -> list[float]:
        key = _check(name)
        if len(dates) != len(closes):
            raise ValidationError(
                f"fundamentals: dates({len(dates)}) 와 closes({len(closes)}) 의 길이가 다르다"
            )
        points = self._ttm(symbol)
        if not points:
            return [_NAN] * len(dates)

        out: list[float] = []
        for day, close in zip(dates, closes, strict=True):
            eps = _as_of(points, day)
            if eps is None:
                out.append(_NAN)
                continue
            if key == "eps":
                out.append(eps)
                continue
            # PER — 적자 기업의 PER 은 뜻이 없다. 자바도 `eps <= 0` 이면 null 이다.
            price = float(close)
            out.append(price / eps if eps > 0 and price > 0 else _NAN)
        return out

    # -- 내부 -----------------------------------------------------------
    def _ttm(self, symbol: str) -> list[EpsPoint]:
        """심볼의 TTM EPS 시계열. 캐시가 살아 있으면 그것을 쓴다."""
        ticker = symbol.strip().upper()
        hit = self._cache.get(ticker)
        now = datetime.now()
        if hit is not None and now - hit[0] < self._cache_ttl:
            return hit[1]

        quarters = self._fetch_quarters(ticker)
        points = _to_ttm(quarters)
        if not points:
            # 빈 결과도 캐시한다. 실패를 봉마다 재시도하면 세션이 API 에 매달린다.
            log.warning("fundamentals unavailable", symbol=ticker, quarters=len(quarters))
        self._cache[ticker] = (now, points)
        return points

    def _fetch_quarters(self, symbol: str) -> list[EpsPoint]:
        """분기 EPS. **연간은 섞지 않는다** (모듈 docstring 의 자바 결함 참고)."""
        if not self._api_key:
            return []
        params: dict[str, str | int] = {
            "symbol": symbol,
            "period": "quarter",
            "limit": _MAX_LIMIT,
            "apikey": self._api_key,
        }
        try:
            client = self._client or httpx.Client(timeout=self._timeout_sec)
            response = client.get(_BASE_URL, params=params)
            if response.status_code != 200:
                # 402 는 구독 등급 제한이다(일부 종목은 아예 안 준다). 키를 로그에
                # 남기지 않으려고 본문 앞부분만 싣는다.
                log.warning(
                    "fmp request failed",
                    symbol=symbol,
                    status=response.status_code,
                    detail=response.text[:120],
                )
                return []
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("fmp request error", symbol=symbol, error=str(exc))
            return []

        if not isinstance(payload, list):
            log.warning("fmp payload is not a list", symbol=symbol)
            return []
        return _parse(payload)


def _check(name: str) -> str:
    key = name.strip().lower()
    if key not in _NAMES:
        raise ValidationError(f"모르는 재무 지표다: {name!r} (가능: {', '.join(_NAMES)})")
    return key


def _parse(payload: list[object]) -> list[EpsPoint]:
    """응답 → 분기 EPS. **오름차순**으로 돌려준다 (FMP 는 최신순으로 준다).

    `epsDiluted` 를 먼저 보고 없으면 `eps` 로 떨어진다 — 자바와 같은 순서다.
    """
    out: list[EpsPoint] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        raw_date = item.get("date")
        raw_eps = item.get("epsDiluted")
        if raw_eps is None:
            raw_eps = item.get("eps")
        if not isinstance(raw_date, str) or not isinstance(raw_eps, int | float):
            continue
        try:
            out.append(EpsPoint(date.fromisoformat(raw_date), float(raw_eps)))
        except ValueError:
            continue  # 날짜 형식이 이상한 항목은 건너뛴다
    out.sort(key=lambda p: p.as_of)
    return out


def _to_ttm(quarters: Sequence[EpsPoint]) -> list[EpsPoint]:
    """분기 EPS → TTM(최근 4분기 합). 4분기 미만이면 빈 목록.

    ★ 입력은 **분기만** 이어야 한다. 연간 값이 섞이면 "연간 EPS 4개의 합" 같은
    값이 나오고, 그 위에서 계산한 PER 은 실제의 1/3 이 된다.
    """
    if len(quarters) < _TTM_QUARTERS:
        return []
    return [
        EpsPoint(
            quarters[i].as_of,
            sum(q.eps for q in quarters[i - _TTM_QUARTERS + 1 : i + 1]),
        )
        for i in range(_TTM_QUARTERS - 1, len(quarters))
    ]


def _as_of(points: Sequence[EpsPoint], day: date) -> float | None:
    """그 날짜 **이하**의 가장 최근 값. 없으면 `None`.

    미래 실적을 끌어다 쓰지 않는 것이 이 함수의 전부다. 오름차순 입력을 가정한다.
    """
    found: float | None = None
    for point in points:
        if point.as_of > day:
            break
        found = point.eps
    return found
