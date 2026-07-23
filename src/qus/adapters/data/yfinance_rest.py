"""`BarVendor` 포트의 yfinance 구현 — 깊은 과거 일봉 (D-011).

Stooq 가 봇 차단으로 CSV 대신 브라우저 검증 페이지를 돌려주기 시작해서,
D-009 가 폴백으로 지정해 뒀던 yfinance 를 **1차 일봉 벤더로 승격**시켰다
(`src/qus/adapters/data/stooq_rest.py` 는 남겨 두지만 기본 경로에서 빠진다).

이 어댑터를 읽을 때 알아야 할 세 가지:

1. **`auto_adjust=True` 로 받는다.** 분할·배당이 반영된 수정주가여야 백테스트와
   라이브가 같은 값을 본다 (D-008 / D-009).
2. **인덱스는 `America/New_York` tz-aware 다.** UTC 로 바꾼 뒤
   `floor_to_timeframe` 으로 D1/W1 규약(UTC 자정 / 그 주 월요일)에 맞춘다.
   이 변환을 빠뜨리면 봉이 하루씩 밀린다.
3. **yfinance 는 비공식 API 라 언제든 깨진다.** 컬럼이 사라지거나 인덱스 타입이
   바뀌면 조용히 빈 데이터를 만들지 않고 `VendorError` 로 시끄럽게 실패한다.
   "데이터가 없는 구간"과 "응답이 깨진 구간"이 구별되지 않는 순간, 구멍 난
   데이터가 정상인 척 저장된다.

pandas 는 이 계층 안에만 머문다. 밖으로 나가는 것은 `list[Bar]` 뿐이다 (D-001).
"""

import asyncio
import math
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

# pandas 는 이 모듈 밖으로 나가지 않는다. 반환은 list[Bar] 뿐이다 (D-001).
# 타입 스텁 부재는 pyproject 의 mypy override 에서 처리한다.
import pandas as pd
import structlog

# 타입 스텁 부재는 pyproject 의 mypy override 에서 처리한다 (저장소 관례).
import yfinance as yf

from qus.core.clock import ensure_utc, floor_to_timeframe
from qus.core.errors import VendorError
from qus.core.models import Bar, Timeframe

logger = structlog.get_logger(__name__)

# yfinance 의 interval 코드.
#
# 분봉(`1m`~`1h`)은 일부러 넣지 않는다. yfinance 는 분봉을 **최근 60일치까지만**
# 주므로 과거 백필 벤더로 쓸 수 없다. 지원한다고 선언해 두면 호출한 쪽이
# "10년치 5분봉"을 요청하고 조용히 60일만 받는 사고가 난다. 분봉은 Alpaca 몫이다
# (`src/qus/adapters/data/vendor_rest.py`, D-009).
_INTERVAL: dict[Timeframe, str] = {
    Timeframe.D1: "1d",
    Timeframe.W1: "1wk",
}

# 앞 5개만 쓴다. `Dividends` / `Stock Splits` 는 auto_adjust 로 이미 가격에 반영됐다.
_REQUIRED_COLUMNS = ("Open", "High", "Low", "Close", "Volume")

# 벤더 쪽 start/end 필터는 거래소 로컬 날짜 기준이라 경계에서 한 봉씩 어긋나기 쉽다.
# 넉넉히 받아서 정확한 [start, end) 절단은 우리가 한다.
_REQUEST_PAD: dict[Timeframe, timedelta] = {
    Timeframe.D1: timedelta(days=1),
    Timeframe.W1: timedelta(days=7),
}

_DEFAULT_TIMEOUT_SEC = 20.0


def to_yfinance_symbol(symbol: str) -> str:
    """우리 표기(`BRK.B`) → yfinance 표기(`BRK-B`).

    **심볼 표기는 벤더마다 다르다.** 클래스 A/B 주식이 우리 정본(거래소 상장 표기,
    Alpaca 와 동일)에서는 점이지만 yfinance 는 하이픈을 쓴다. 이 변환이 없으면
    `config/universe.yaml` 의 `BRK.B`, `BF.B` 가 백필에서 통째로 실패한다.

    변환을 이 함수 하나로 격리해 둔다. Stooq 어댑터의 `to_stooq_symbol` 과 같은
    이유다 — 매핑이 코드 여기저기 흩어지면 "이 종목이 왜 안 나오지"를 추적할 수 없다.
    """
    cleaned = symbol.strip()
    if not cleaned:
        raise VendorError("yfinance: empty symbol")
    return cleaned.replace(".", "-")


class YFinanceVendor:
    """yfinance 기반 과거 일봉/주봉 벤더.

    yfinance 가 네트워크·재시도·캐시를 자체 처리하므로 httpx 를 쓰지 않는다.
    다만 **동기 라이브러리**라 `fetch` 안에서 그대로 호출하면 이벤트 루프가
    멈춘다. `asyncio.to_thread` 로 감싸는 이유다.
    """

    def __init__(self, *, timeout_sec: float = _DEFAULT_TIMEOUT_SEC) -> None:
        self._timeout_sec = timeout_sec

    # ------------------------------------------------------------------
    # BarVendor 포트
    # ------------------------------------------------------------------
    @property
    def name(self) -> str:
        return "yfinance"

    def supports(self, tf: Timeframe) -> bool:
        """일봉·주봉만 준다. 분봉을 뺀 이유는 `_INTERVAL` 주석 참고 (60일 한계)."""
        return tf in _INTERVAL

    async def fetch(self, symbol: str, tf: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        """`[start, end)` 구간의 봉. 수정주가 기준, ts 오름차순.

        구간에 데이터가 없으면 빈 리스트다(예외가 아니다). 상장 전 구간이나
        휴장 구간에 데이터가 없는 것은 정상이기 때문이다.
        """
        if not self.supports(tf):
            raise VendorError(
                f"yfinance does not provide timeframe {tf.value!r} "
                "(daily/weekly only: intraday history is limited to the last 60 days)"
            )

        cleaned = symbol.strip()
        if not cleaned:
            raise VendorError("yfinance: empty symbol")

        start = ensure_utc(start)
        end = ensure_utc(end)
        if start >= end:
            return []

        # 동기 라이브러리를 워커 스레드로 밀어낸다. 이벤트 루프를 막지 않는다.
        # 벤더 표기로 바꿔서 요청하되, 만들어지는 Bar 의 symbol 은 우리 표기를 쓴다.
        frame = await asyncio.to_thread(self._history, to_yfinance_symbol(cleaned), tf, start, end)

        bars = self._parse(frame, cleaned, tf)
        bars = [bar for bar in bars if start <= bar.ts < end]
        bars.sort(key=lambda bar: bar.ts)

        logger.debug(
            "yfinance fetch done",
            vendor=self.name,
            symbol=cleaned,
            tf=tf.value,
            start=start.isoformat(),
            end=end.isoformat(),
            bars=len(bars),
        )
        return bars

    # ------------------------------------------------------------------
    # 조회 (워커 스레드에서 실행된다)
    # ------------------------------------------------------------------
    def _history(self, symbol: str, tf: Timeframe, start: datetime, end: datetime) -> object:
        """yfinance 호출. 어떤 예외가 나오든 `VendorError` 로 바꿔서 올린다.

        `raise_errors=True` 를 쓰는 이유: 기본값이면 yfinance 가 조회 실패를
        경고 로그로 흘리고 빈 DataFrame 을 돌려준다. 그러면 "데이터 없는 구간"과
        구별할 수 없다.

        (yfinance 1.5 부터 이 인자는 전역 스위치 `yf.config.debug.hide_exceptions`
        로 대체 예고되어 DeprecationWarning 이 뜬다. 전역 상태를 라이브러리
        어댑터가 건드리지 않으려고 인자 쪽을 유지한다. 인자가 실제로 제거되면
        `TypeError` 가 나고 아래 `except` 가 `VendorError` 로 올린다 — 조용히
        빈 데이터가 되는 실패가 아니라 시끄러운 실패다.)
        """
        pad = _REQUEST_PAD[tf]
        try:
            ticker = yf.Ticker(symbol)
            return ticker.history(
                interval=_INTERVAL[tf],
                start=(start - pad).strftime("%Y-%m-%d"),
                end=(end + pad).strftime("%Y-%m-%d"),
                # 분할·배당 조정. D-009 의 "수정주가 기준" 요구가 여기서 충족된다.
                auto_adjust=True,
                raise_errors=True,
                timeout=self._timeout_sec,
            )
        except Exception as exc:  # yfinance 는 자체 예외 계층을 문서화하지 않는다
            raise VendorError(
                f"yfinance request failed: symbol={symbol} tf={tf.value} reason={exc!r}"
            ) from exc

    # ------------------------------------------------------------------
    # 파싱
    # ------------------------------------------------------------------
    def _parse(self, frame: object, symbol: str, tf: Timeframe) -> list[Bar]:
        """yfinance DataFrame → `list[Bar]`.

        예상과 다른 응답은 전부 `VendorError` 다. 비공식 API 이므로 "우리가 아는
        형식일 때만 파싱한다"는 원칙을 여기서 지킨다.
        """
        if not isinstance(frame, pd.DataFrame):
            raise VendorError(
                f"yfinance returned {type(frame).__name__} instead of DataFrame for {symbol}"
            )

        # 빈 응답은 정상이다. 상장 전 구간·장기 휴장 구간이 여기 해당한다.
        if frame.empty:
            return []

        missing = [col for col in _REQUIRED_COLUMNS if col not in frame.columns]
        if missing:
            raise VendorError(
                f"yfinance response missing columns {missing} for {symbol}: "
                f"got {[str(c) for c in frame.columns]!r}"
            )

        index = frame.index
        if not isinstance(index, pd.DatetimeIndex):
            raise VendorError(
                f"yfinance index is {type(index).__name__}, expected DatetimeIndex for {symbol}"
            )
        # tz 를 모르는 인덱스를 UTC 로 가정하면 봉이 통째로 밀린다. 추측하지 않는다.
        if index.tz is None:
            raise VendorError(f"yfinance index is tz-naive for {symbol} (expected exchange tz)")

        values = frame.loc[:, list(_REQUIRED_COLUMNS)]
        return [
            self._to_bar(symbol, tf, ts_raw, row)
            for ts_raw, row in zip(
                index.to_pydatetime(),
                values.itertuples(index=False, name=None),
                strict=True,
            )
        ]

    def _to_bar(
        self,
        symbol: str,
        tf: Timeframe,
        ts_raw: datetime,
        # row 의 값 타입은 pandas 가 정한다(보통 numpy.float64, 때로 int/object).
        # 정적으로 좁힐 수 없으므로 Any 로 받고, 변환 시도 자체를 검증으로 삼는다.
        row: tuple[Any, ...],
    ) -> Bar:
        open_, high, low, close, volume = row
        try:
            # NY tz → UTC → 타임프레임 내림. 이 순서가 아니면 하루씩 밀린다.
            ts = floor_to_timeframe(ensure_utc(ts_raw), tf)
            return Bar(
                symbol=symbol,
                ts=ts,
                tf=tf,
                open=_decimal(open_, "open", symbol),
                high=_decimal(high, "high", symbol),
                low=_decimal(low, "low", symbol),
                close=_decimal(close, "close", symbol),
                volume=_decimal(volume, "volume", symbol),
                is_final=True,
            )
        except (ValueError, TypeError, KeyError, InvalidOperation, ArithmeticError) as exc:
            raise VendorError(f"yfinance malformed row for {symbol}: {row!r}") from exc


def _decimal(value: Any, field: str, symbol: str) -> Decimal:
    """pandas float64 → `Decimal`.

    `value` 가 `Any` 인 이유: pandas 셀 값의 정적 타입을 알 수 없다
    (numpy.float64 / int / object 가 섞인다). 변환 시도 자체가 검증이다.

    **`Decimal(value)` 가 아니라 `Decimal(str(value))` 를 거친다.** pandas 가
    숫자를 float64 로 주는 이상 float 를 피할 방법이 없고, `Decimal(180.75)` 는
    이진 부동소수를 그대로 십진으로 펼쳐 `180.75000000000000000...` 같은 값을
    만든다. `str(float)` 은 원래 값으로 되돌아가는 가장 짧은 십진 표기를 주므로
    화면에 보이는 숫자와 저장되는 숫자가 일치한다 (D-007).

    (CSV 문자열을 직접 받는 Stooq 어댑터와 달리 여기서는 float 를 한 번 거친다.
    그게 이 벤더의 한계이고, 그래서 변환 경로를 이 함수 하나로 좁혀 둔다.)
    """
    number = float(value)  # numpy.float64 / int → 파이썬 float. 실패하면 위에서 잡힌다
    # NaN·inf 를 그대로 Bar 로 만들면 비교 연산에서 터지거나 조용히 통과한다.
    if not math.isfinite(number):
        raise VendorError(f"yfinance non-finite {field} for {symbol}: {value!r}")

    exact = Decimal(str(number))
    if field == "volume":
        # 거래량은 정수다. 반올림 대상이 아니다.
        return exact
    return _strip_float32_noise(exact)


# 상류 부동소수 노이즈를 털어내는 단위. 0.0001 달러 = 1/100 센트로,
# 미국 주식의 어떤 호가 단위보다도 잘다.
_PRICE_QUANTUM = Decimal("0.0001")


def _strip_float32_noise(value: Decimal) -> Decimal:
    """가격을 0.0001 단위로 정리한다.

    **왜 필요한가**: yfinance 는 컬럼 dtype 이 float64 인데도 그 안에 float32
    정밀도의 값을 담아 보낸다. 실측 예 — AAPL 2026-06-26 종가가
    `283.7799987792969` 로 오는데, 이는 `float32(283.78)` 의 float64 표현이다.
    이걸 그대로 저장하면 **유효숫자 7자리짜리 데이터를 16자리인 척** 기록하게 된다.
    값이 틀린 것은 아니지만(상대오차 4e-9), 나중에 데이터를 보는 사람이
    "이 가격은 왜 이러지"를 매번 다시 조사하게 된다.

    **왜 유효숫자가 아니라 소수점 자리로 자르는가**: 유효숫자 7자리로 자르면
    BRK.A(주당 수십만 달러)에서 센트가 날아간다. 절대 자릿수로 자르면 가격
    크기와 무관하게 안전하고, 0.0001 은 어떤 호가 단위보다 잘아 실제 정보를
    잃지 않는다.

    Alpaca 어댑터에는 이 처리가 없다. JSON 숫자가 이미 깨끗하게 오기 때문이며,
    필요 없는 곳에 반올림을 넣지 않는다.
    """
    return value.quantize(_PRICE_QUANTUM, rounding=ROUND_HALF_UP).normalize()
