"""네트워크를 쓰지 않는 가짜 BarVendor.

`resync_adjusted` 처럼 "벤더에서 전 구간을 다시 받아온다"를 시험할 때 쓴다.
실제 벤더 어댑터(yfinance/Alpaca)를 테스트에 끌어들이면 외부 서비스의 상태에
따라 테스트가 흔들린다.
"""

from datetime import datetime

from qus.core.models import Bar, Timeframe


class FakeVendor:
    """미리 정해 둔 봉을 `[start, end)` 로 잘라 돌려주는 벤더."""

    def __init__(
        self,
        bars: list[Bar] | None = None,
        name: str = "fake",
        supported: frozenset[Timeframe] | None = None,
    ) -> None:
        self._bars = sorted(bars or [], key=lambda b: b.ts)
        self._name = name
        self._supported = supported
        #: (symbol, tf, start, end) 호출 기록. 조회 구간을 검증할 때 쓴다.
        self.calls: list[tuple[str, Timeframe, datetime, datetime]] = []

    @property
    def name(self) -> str:
        return self._name

    def supports(self, tf: Timeframe) -> bool:
        return True if self._supported is None else tf in self._supported

    async def fetch(self, symbol: str, tf: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        self.calls.append((symbol, tf, start, end))
        return [
            b
            for b in self._bars
            if b.symbol.upper() == symbol.upper() and b.tf is tf and start <= b.ts < end
        ]
