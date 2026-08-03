"""`FundamentalSet` 포트의 FMP 구현 — PER · EPS.

## 왜 자바와 같은 소스인가

전략은 자바에서 고르고 집행은 여기서 한다 (D-019). PER 조건으로 고른 전략을
여기서 다른 숫자로 판정하면 그 워크플로가 무의미해진다. 그래서 자바
`FmpFundamentalsClient` 와 **같은 엔드포인트·같은 필드**를 쓴다:

    GET /stable/income-statement?symbol=&period=quarter&limit=&apikey=
    → date(회계 분기 말) + epsDiluted (없으면 eps)

## TTM 계산 — 자바와 같은 규칙

- 그 시점까지 분기가 4개 이상이면 → **최근 4개의 합**
- 아니면 → 그 시점 이하의 가장 최근 **연간 EPS 를 그대로**

**연간은 더하지 않는다.** 연간 EPS 는 그 회계연도의 TTM 값 자체라, 4개를 더하면
4년치가 되어 실제의 4배가 나온다. 자바가 예전에 연간·분기를 섞어 더해서 AAPL
PER 이 9.6(실제 26.3)으로 나왔고, 그 결함은 2026-08-03 에 고쳐졌다.

## 공시 지연 45일

`date` 는 **회계 분기 말**이지 발표일이 아니다. 실적은 보통 4~6주 뒤에 공시되므로
`결산일 + 45일` 부터 "시장이 알 수 있었다"고 본다.

★ `_REPORT_LAG_DAYS` 는 자바 `FundamentalSeries.REPORT_LAG_DAYS` 와 **같은 값이어야
한다.** 갈리면 분기 말 직후 45일 동안 두 프로그램이 다른 EPS 를 본다.

## 무료 플랜의 한계

`limit` 이 최대 5 다(실측: 6 이상이면 HTTP 402). 분기는 5개뿐이라 분기 합이
나오는 시점은 2개이고, 그 앞은 연간 폴백 구간이다.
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

#: 결산일 이후 실제 공시까지 걸리는 보수적 지연일수.
#:
#: ★ 자바 `FundamentalSeries.REPORT_LAG_DAYS` 와 **같은 값이어야 한다.** 여기가
#: 갈리면 분기 말 직후 45일 동안 두 프로그램이 다른 EPS 를 본다.
#:
#: FMP 의 `date` 는 **회계 분기 말**이지 발표일이 아니다. 실적은 보통 4~6주 뒤에
#: 공시되므로, 결산일에 이 값을 더한 시점부터 "시장이 알 수 있었다"고 본다.
#: 넉넉하게 잡는 쪽이 안전하다 — 짧게 잡으면 아직 발표되지 않은 실적으로 판정한다.
_REPORT_LAG_DAYS = 45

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

        quarters = self._fetch_period(ticker, "quarter")
        annual = self._fetch_period(ticker, "annual")
        points = _to_ttm(quarters, annual)
        if not points:
            # 빈 결과도 캐시한다. 실패를 봉마다 재시도하면 세션이 API 에 매달린다.
            log.warning(
                "fundamentals unavailable",
                symbol=ticker,
                quarters=len(quarters),
                annual=len(annual),
            )
        self._cache[ticker] = (now, points)
        return points

    def _fetch_period(self, symbol: str, period: str) -> list[EpsPoint]:
        """한 주기의 EPS. 분기와 연간을 **따로** 받아 온다.

        합쳐서 받으면 어느 것이 분기인지 알 수 없고, 그것이 자바가 4년치를 더하게
        된 원인이었다.
        """
        if not self._api_key:
            return []
        params: dict[str, str | int] = {
            "symbol": symbol,
            "period": period,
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
                    period=period,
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


def _to_ttm(quarters: Sequence[EpsPoint], annual: Sequence[EpsPoint] = ()) -> list[EpsPoint]:
    """분기·연간 EPS → 시점별 TTM. 자바 `FundamentalDataService.toTtm` 과 같은 규칙.

    - 그 시점까지 분기가 4개 이상이면 → **최근 4개의 합**
    - 아니면 → 그 시점 이하의 가장 최근 **연간 EPS 를 그대로**
    - 둘 다 없으면 그 시점은 값이 없다

    ★ **연간은 더하지 않는다.** 연간 EPS 는 그 회계연도의 TTM 값 자체라, 4개를
    더하면 4년치가 되어 실제의 4배가 나온다(주가가 같으면 PER 이 1/4 이 된다).
    자바가 예전에 그렇게 했고 실측으로 PER 이 9.6 vs 26.3 으로 갈렸다.
    """
    observations = sorted({p.as_of for p in quarters} | {p.as_of for p in annual})
    out: list[EpsPoint] = []
    for day in observations:
        value = _ttm_as_of(quarters, annual, day)
        if value is not None:
            out.append(EpsPoint(day, value))
    return out


def _ttm_as_of(quarters: Sequence[EpsPoint], annual: Sequence[EpsPoint], day: date) -> float | None:
    """그 시점의 TTM. 분기 4개 합이 우선, 없으면 연간 폴백, 그것도 없으면 `None`."""
    upto = [p for p in quarters if p.as_of <= day]
    if len(upto) >= _TTM_QUARTERS:
        return sum(p.eps for p in upto[-_TTM_QUARTERS:])
    prior_annual = [p for p in annual if p.as_of <= day]
    return prior_annual[-1].eps if prior_annual else None


def _as_of(points: Sequence[EpsPoint], day: date) -> float | None:
    """그 시점에 **이미 공시된** 가장 최근 값. 없으면 `None`.

    ★ 기준은 결산일이 아니라 `결산일 + _REPORT_LAG_DAYS` 다. 결산일을 그대로
    쓰면 아직 발표되지 않은 실적으로 판정하게 된다 — look-ahead 이고, 분기 값
    하나가 90일치 판정을 바꾸므로 특히 위험하다.

    자바 `FundamentalSeries.valueAsOf` 와 같은 규칙이다. 오름차순 입력을 가정한다.
    """
    found: float | None = None
    for point in points:
        if point.as_of + timedelta(days=_REPORT_LAG_DAYS) > day:
            break
        found = point.eps
    return found
