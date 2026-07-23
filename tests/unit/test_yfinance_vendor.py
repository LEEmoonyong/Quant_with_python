"""YFinanceVendor 어댑터 테스트 (D-011).

**네트워크를 쓰지 않는다.** `yf.Ticker` 를 monkeypatch 해서 가짜 DataFrame 을 돌려준다.

이 파일이 지키는 가장 중요한 두 가지:

1. **하루 밀림 방지.** yfinance 인덱스는 `America/New_York` tz-aware 다. UTC 로
   바꾼 뒤 `floor_to_timeframe` 을 거쳐야 D1 봉이 그 날의 UTC 자정에 떨어진다.
2. **깨진 응답은 시끄럽게 실패한다.** yfinance 는 비공식 API 라 예고 없이 스키마가
   바뀔 수 있다. 컬럼이 사라졌는데 빈 리스트를 돌려주면 "데이터 없는 구간"과
   구별할 수 없고, 구멍 난 데이터가 그대로 저장된다.
"""

from datetime import UTC, datetime
from decimal import Decimal

import pandas as pd
import pytest

from qus.adapters.data import yfinance_rest
from qus.adapters.data.yfinance_rest import YFinanceVendor
from qus.core import ports
from qus.core.errors import NaiveDatetimeError, VendorError
from qus.core.models import Timeframe

# 실제 yfinance 응답 형태: America/New_York tz-aware 인덱스 + 7개 컬럼.
COLUMNS = ["Open", "High", "Low", "Close", "Volume", "Dividends", "Stock Splits"]

ROWS = [
    ("2024-01-02", 185.5701, 187.2854, 182.4905, 184.1858, 82488700),
    ("2024-01-03", 183.0, 184.0, 182.0, 183.5, 58414500),
    ("2024-01-04", 181.5, 182.5, 180.5, 181.0, 71983600),
    ("2024-01-05", 181.0, 182.0, 179.5, 180.75, 62303300),
    ("2024-01-08", 182.0, 185.0, 181.5, 184.9, 59144500),
]


def utc(y: int, m: int, d: int) -> datetime:
    return datetime(y, m, d, tzinfo=UTC)


def ny_frame(rows=ROWS, *, tz: str | None = "America/New_York") -> pd.DataFrame:
    """yfinance 가 돌려주는 형태의 DataFrame.

    인덱스는 거래소 로컬 시각(뉴욕) 자정이며 tz-aware 다. 이 자정이 UTC 로는
    같은 날 05:00(EST) / 04:00(EDT) 이므로, UTC 로 바꾼 뒤 내림하지 않으면
    봉이 하루씩 밀린다.
    """
    index = pd.DatetimeIndex([pd.Timestamp(row[0], tz=tz) for row in rows], name="Date")
    data = {
        "Open": [row[1] for row in rows],
        "High": [row[2] for row in rows],
        "Low": [row[3] for row in rows],
        "Close": [row[4] for row in rows],
        "Volume": [row[5] for row in rows],
        "Dividends": [0.0] * len(rows),
        "Stock Splits": [0.0] * len(rows),
    }
    return pd.DataFrame(data, index=index, columns=COLUMNS)


def patch_ticker(monkeypatch, frame=None, *, error: Exception | None = None):
    """`yf.Ticker` 를 가짜로 바꾼다. `(calls, kwargs_seen)` 을 돌려준다."""
    calls: list[str] = []
    kwargs_seen: list[dict] = []

    class FakeTicker:
        def __init__(self, symbol: str) -> None:
            calls.append(symbol)

        def history(self, **kwargs):
            kwargs_seen.append(kwargs)
            if error is not None:
                raise error
            return frame

    monkeypatch.setattr(yfinance_rest.yf, "Ticker", FakeTicker)
    return calls, kwargs_seen


# ----------------------------------------------------------------------
# 포트 계약 / 메타
# ----------------------------------------------------------------------
def test_BarVendor_포트를_만족한다():
    assert isinstance(YFinanceVendor(), ports.BarVendor)


def test_name_은_yfinance_다():
    assert YFinanceVendor().name == "yfinance"


@pytest.mark.parametrize(
    ("tf", "expected"),
    [
        (Timeframe.D1, True),
        (Timeframe.W1, True),
        (Timeframe.M1, False),
        (Timeframe.M3, False),
        (Timeframe.M5, False),
        (Timeframe.M15, False),
        (Timeframe.H1, False),
    ],
)
def test_supports_는_일봉과_주봉만_True(tf, expected):
    """yfinance 분봉은 최근 60일치뿐이라 백필 벤더로 쓸 수 없다 (D-011)."""
    assert YFinanceVendor().supports(tf) is expected


# ----------------------------------------------------------------------
# 요청 파라미터
# ----------------------------------------------------------------------
async def test_auto_adjust_True_로_요청한다(monkeypatch):
    """수정주가 기준 요구(D-009)를 만족시키는 지점이다."""
    _, kwargs_seen = patch_ticker(monkeypatch, ny_frame())

    await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))

    assert kwargs_seen[0]["auto_adjust"] is True


async def test_심볼과_주기가_그대로_전달된다(monkeypatch):
    calls, kwargs_seen = patch_ticker(monkeypatch, ny_frame())

    await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))

    assert calls == ["AAPL"]
    assert kwargs_seen[0]["interval"] == "1d"


async def test_주봉은_1wk_로_요청한다(monkeypatch):
    _, kwargs_seen = patch_ticker(monkeypatch, ny_frame())

    await YFinanceVendor().fetch("AAPL", Timeframe.W1, utc(2024, 1, 1), utc(2024, 2, 1))

    assert kwargs_seen[0]["interval"] == "1wk"


async def test_요청_구간은_경계_봉이_잘리지_않게_넉넉히_잡는다(monkeypatch):
    """정확한 [start, end) 절단은 우리가 한다. 벤더 쪽 날짜 필터는 거래소 로컬
    날짜 기준이라 한 봉 차이가 나기 쉽다."""
    _, kwargs_seen = patch_ticker(monkeypatch, ny_frame())

    await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 1, 3), utc(2024, 1, 5))

    assert kwargs_seen[0]["start"] == "2024-01-02"
    assert kwargs_seen[0]["end"] == "2024-01-06"


# ----------------------------------------------------------------------
# 파싱
# ----------------------------------------------------------------------
async def test_DataFrame_이_Bar_로_정확히_변환된다(monkeypatch):
    patch_ticker(monkeypatch, ny_frame())

    bars = await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))

    assert len(bars) == 5
    first = bars[0]
    assert first.symbol == "AAPL"
    assert first.tf is Timeframe.D1
    assert first.is_final is True
    # Decimal(float) 이었다면 185.57009999999999... 가 된다 (D-007)
    assert first.open == Decimal("185.5701")
    assert first.high == Decimal("187.2854")
    assert first.low == Decimal("182.4905")
    assert first.close == Decimal("184.1858")
    assert first.volume == Decimal("82488700")
    assert isinstance(first.open, Decimal)


async def test_Decimal_은_str_경유라_이진오차가_없다(monkeypatch):
    """`Decimal(float)` 을 썼다면 자릿수가 길게 늘어난다."""
    patch_ticker(monkeypatch, ny_frame())

    bars = await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))

    assert str(bars[0].open) == "185.5701"
    assert str(bars[3].close) == "180.75"


async def test_뉴욕_인덱스가_UTC_자정으로_떨어진다_하루_밀리지_않는다(monkeypatch):
    """이 어댑터에서 가장 깨지기 쉬운 지점이다.

    NY 자정 2024-01-02 00:00 EST = UTC 2024-01-02 05:00 이므로 UTC 자정으로
    내리면 같은 날짜가 나와야 한다. tz 를 무시하거나 잘못 변환하면 하루가 밀린다.
    """
    patch_ticker(monkeypatch, ny_frame())

    bars = await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))

    assert [b.ts for b in bars] == [
        utc(2024, 1, 2),
        utc(2024, 1, 3),
        utc(2024, 1, 4),
        utc(2024, 1, 5),
        utc(2024, 1, 8),
    ]
    for bar in bars:
        assert bar.ts.tzinfo is not None
        assert bar.ts.utcoffset().total_seconds() == 0
        assert (bar.ts.hour, bar.ts.minute, bar.ts.second, bar.ts.microsecond) == (0, 0, 0, 0)


async def test_서머타임_구간도_같은_날짜로_떨어진다(monkeypatch):
    """EDT(UTC-4) 구간. EST(UTC-5) 와 오프셋이 달라도 날짜가 밀리면 안 된다."""
    rows = [("2024-07-01", 100.0, 101.0, 99.0, 100.5, 1000)]
    patch_ticker(monkeypatch, ny_frame(rows))

    bars = await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 6, 1), utc(2024, 8, 1))

    assert [b.ts for b in bars] == [utc(2024, 7, 1)]


async def test_주봉_ts_는_그_주_월요일이다(monkeypatch):
    rows = [
        ("2024-01-01", 100.0, 101.0, 99.0, 100.5, 1000),  # 월요일
        ("2024-01-08", 101.0, 102.0, 100.0, 101.5, 1100),
    ]
    patch_ticker(monkeypatch, ny_frame(rows))

    bars = await YFinanceVendor().fetch("AAPL", Timeframe.W1, utc(2024, 1, 1), utc(2024, 2, 1))

    assert [b.ts for b in bars] == [utc(2024, 1, 1), utc(2024, 1, 8)]
    assert all(b.ts.weekday() == 0 for b in bars)


async def test_행_순서가_뒤집혀_있어도_오름차순으로_돌려준다(monkeypatch):
    """벤더 응답 정렬을 신뢰하지 않는다."""
    patch_ticker(monkeypatch, ny_frame(list(reversed(ROWS))))

    bars = await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))

    ts = [b.ts for b in bars]
    assert ts == sorted(ts)
    assert ts[0] == utc(2024, 1, 2)


# ----------------------------------------------------------------------
# 구간 필터 [start, end)
# ----------------------------------------------------------------------
async def test_start_는_포함_end_는_제외한다(monkeypatch):
    patch_ticker(monkeypatch, ny_frame())

    bars = await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 1, 3), utc(2024, 1, 5))

    assert [b.ts for b in bars] == [utc(2024, 1, 3), utc(2024, 1, 4)]


async def test_구간이_비었으면_호출도_하지_않고_빈_리스트(monkeypatch):
    calls, _ = patch_ticker(monkeypatch, ny_frame())

    vendor = YFinanceVendor()
    assert await vendor.fetch("AAPL", Timeframe.D1, utc(2024, 1, 5), utc(2024, 1, 5)) == []
    assert calls == []


async def test_구간_밖_데이터만_있으면_빈_리스트(monkeypatch):
    patch_ticker(monkeypatch, ny_frame())

    bars = await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2020, 1, 1), utc(2020, 2, 1))

    assert bars == []


async def test_naive_datetime_은_거부한다(monkeypatch):
    patch_ticker(monkeypatch, ny_frame())

    with pytest.raises(NaiveDatetimeError):
        await YFinanceVendor().fetch("AAPL", Timeframe.D1, datetime(2024, 1, 1), utc(2024, 2, 1))


# ----------------------------------------------------------------------
# 데이터 없음 — 예외가 아니라 빈 리스트다
# ----------------------------------------------------------------------
async def test_빈_DataFrame_은_빈_리스트(monkeypatch):
    """상장 전 구간이나 장기 휴장 구간에 데이터가 없는 것은 정상이다."""
    patch_ticker(monkeypatch, pd.DataFrame())

    assert (
        await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1)) == []
    )


async def test_컬럼은_있고_행만_없어도_빈_리스트(monkeypatch):
    patch_ticker(monkeypatch, ny_frame([]))

    assert (
        await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1)) == []
    )


# ----------------------------------------------------------------------
# 깨진 응답 — 조용히 삼키지 않는다 (yfinance 는 비공식 API 다)
# ----------------------------------------------------------------------
async def test_컬럼이_누락되면_VendorError(monkeypatch):
    frame = ny_frame().drop(columns=["Close"])
    patch_ticker(monkeypatch, frame)

    with pytest.raises(VendorError, match="Close"):
        await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))


async def test_컬럼명이_소문자로_바뀌면_VendorError(monkeypatch):
    """스키마가 바뀌었는데 조용히 빈 데이터를 만들면 구멍이 그대로 저장된다."""
    frame = ny_frame()
    frame.columns = [str(c).lower() for c in frame.columns]
    patch_ticker(monkeypatch, frame)

    with pytest.raises(VendorError):
        await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))


async def test_인덱스가_naive_면_VendorError(monkeypatch):
    """tz 를 모르는 인덱스를 UTC 라고 가정하면 봉이 통째로 밀린다."""
    patch_ticker(monkeypatch, ny_frame(tz=None))

    with pytest.raises(VendorError):
        await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))


async def test_인덱스가_DatetimeIndex_가_아니면_VendorError(monkeypatch):
    frame = ny_frame().reset_index(drop=True)
    patch_ticker(monkeypatch, frame)

    with pytest.raises(VendorError):
        await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))


async def test_DataFrame_이_아니면_VendorError(monkeypatch):
    patch_ticker(monkeypatch, {"Open": [1.0]})

    with pytest.raises(VendorError):
        await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))


async def test_NaN_가격은_VendorError(monkeypatch):
    rows = [("2024-01-02", float("nan"), 101.0, 99.0, 100.5, 1000)]
    patch_ticker(monkeypatch, ny_frame(rows))

    with pytest.raises(VendorError):
        await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))


async def test_숫자가_아닌_값은_VendorError(monkeypatch):
    rows = [("2024-01-02", "x", 101.0, 99.0, 100.5, 1000)]
    patch_ticker(monkeypatch, ny_frame(rows))

    with pytest.raises(VendorError):
        await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))


async def test_yfinance_예외는_VendorError_로_변환된다(monkeypatch):
    patch_ticker(monkeypatch, error=RuntimeError("boom"))

    with pytest.raises(VendorError):
        await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))


async def test_None_응답도_VendorError(monkeypatch):
    patch_ticker(monkeypatch, None)

    with pytest.raises(VendorError):
        await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))


# ----------------------------------------------------------------------
# 지원하지 않는 타임프레임
# ----------------------------------------------------------------------
async def test_분봉_fetch_는_VendorError(monkeypatch):
    calls, _ = patch_ticker(monkeypatch, ny_frame())

    with pytest.raises(VendorError, match="1m"):
        await YFinanceVendor().fetch("AAPL", Timeframe.M1, utc(2024, 1, 1), utc(2024, 2, 1))
    assert calls == [], "지원하지 않는 타임프레임은 호출조차 나가면 안 된다"


async def test_빈_심볼_fetch_는_VendorError(monkeypatch):
    calls, _ = patch_ticker(monkeypatch, ny_frame())

    with pytest.raises(VendorError):
        await YFinanceVendor().fetch("   ", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))
    assert calls == []


# ----------------------------------------------------------------------
# 실네트워크 스모크
# ----------------------------------------------------------------------
@pytest.mark.slow
async def test_실제_yfinance_에서_AAPL_일봉을_받는다():
    """네트워크를 쓴다. 기본 실행에서는 제외된다 (`-m "not slow"`)."""
    bars = await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2024, 1, 1), utc(2024, 2, 1))

    assert len(bars) > 15
    assert all(b.tf is Timeframe.D1 for b in bars)
    assert [b.ts for b in bars] == sorted(b.ts for b in bars)
    assert bars[0].ts == utc(2024, 1, 2)  # 2024-01-01 은 휴장


# ----------------------------------------------------------------------
# 심볼 매핑 / 상류 float32 노이즈 (팀장 추가)
# ----------------------------------------------------------------------
def test_클래스주식은_하이픈_표기로_변환된다():
    """yfinance 는 BRK.B 를 못 받는다. 이 변환이 없으면 유니버스 백필이 통째로 실패한다."""
    from qus.adapters.data.yfinance_rest import to_yfinance_symbol

    assert to_yfinance_symbol("BRK.B") == "BRK-B"
    assert to_yfinance_symbol("BF.B") == "BF-B"
    assert to_yfinance_symbol("AAPL") == "AAPL"
    assert to_yfinance_symbol("  AAPL  ") == "AAPL"


def test_빈_심볼은_거부한다():
    from qus.adapters.data.yfinance_rest import to_yfinance_symbol
    from qus.core.errors import VendorError

    with pytest.raises(VendorError):
        to_yfinance_symbol("   ")


async def test_상류_float32_노이즈가_제거된다(monkeypatch):
    """yfinance 는 float64 컬럼에 float32 정밀도 값을 담아 보낸다.

    실측: AAPL 2026-06-26 종가가 283.7799987792969 (= float32(283.78)).
    그대로 저장하면 유효숫자 7자리 데이터를 16자리인 척 기록하게 된다.
    """
    import numpy as np

    noisy = float(np.float32(283.78))
    assert noisy != 283.78  # 전제 확인: 실제로 노이즈가 있다
    rows = [("2026-06-26", noisy, noisy, noisy, noisy, 1000)]
    patch_ticker(monkeypatch, ny_frame(rows))

    bars = await YFinanceVendor().fetch("AAPL", Timeframe.D1, utc(2026, 6, 1), utc(2026, 7, 1))

    assert bars[0].close == Decimal("283.78")
    assert str(bars[0].close) == "283.78"


async def test_고가_종목의_센트가_반올림에_날아가지_않는다(monkeypatch):
    """BRK.A 처럼 주당 수십만 달러인 종목. 유효숫자로 잘랐다면 센트가 사라진다."""
    rows = [("2026-06-26", 700123.45, 700123.45, 700123.45, 700123.45, 10)]
    patch_ticker(monkeypatch, ny_frame(rows))

    bars = await YFinanceVendor().fetch("BRK.A", Timeframe.D1, utc(2026, 6, 1), utc(2026, 7, 1))

    assert bars[0].close == Decimal("700123.45")
