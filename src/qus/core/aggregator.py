"""BarAggregator — 틱을 N분봉으로 집계한다.

실시간 API 는 봉을 주지 않는다. 틱을 준다. 봉은 우리가 만든다 (SPEC §4.1).

## 세 가지 결정과 이유

1. **부분 봉은 기본으로 버린다.** 프로세스가 봉 중간(예: 14:32)에 시작되면
   그 봉(14:30~14:35)의 앞 2분 틱을 놓친 상태다. 그 봉의 O/H/L 은 거짓이고,
   거짓 봉 하나가 지표를 거쳐 여러 봉의 신호를 오염시킨다. 한 봉을 버리는
   비용이 오염된 신호보다 싸다.

2. **빈 봉은 만들어내지 않는다.** 거래가 없던 구간에 직전 종가로 O=H=L=C 봉을
   지어내면 "가격이 움직이지 않았다"는 거짓 정보가 지표에 들어간다. 백테스트가
   쓰는 저장 봉에도 그 구간은 없으므로(결측은 gaps 에 기록만 한다, SPEC §4.4),
   여기서 지어내면 라이브와 백테스트가 다른 데이터를 보게 되어 대칭성이 깨진다.

3. **늦게 도착한 틱은 버리고 로그를 남긴다.** 이미 마감해 내보낸 봉을 고치면
   그 봉으로 이미 낸 신호와 봉이 어긋난다(리페인팅, 규칙 5). 마감은 되돌리지
   않는다.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from qus.core.clock import ensure_utc, floor_to_timeframe
from qus.core.errors import ValidationError
from qus.core.models import Bar, Tick, Timeframe


@dataclass(slots=True)
class _Building:
    """조립 중인 봉. 마감 전에는 밖으로 나가지 않는다."""

    start: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    tick_count: int


class BarAggregator:
    """한 심볼·한 타임프레임의 틱을 봉으로 모은다.

    심볼별로 별도 인스턴스를 쓴다. 여러 심볼의 틱을 한 인스턴스에 넣으면
    `ValidationError` 다 — 조용히 섞이면 봉이 오염된다.
    """

    def __init__(self, symbol: str, tf: Timeframe, *, drop_first_partial: bool = True) -> None:
        if not tf.is_intraday():
            raise ValidationError(
                f"BarAggregator 는 장중 봉 전용이다: {tf.value} "
                "(D1/W1 은 폐장 후 벤더 일봉을 쓴다, D-008)"
            )
        self._symbol = symbol
        self._tf = tf
        self._drop_first_partial = drop_first_partial
        self._building: _Building | None = None
        #: 마지막으로 마감해 내보낸 봉의 시작 시각. 이 이전 틱은 늦은 틱이다.
        self._last_emitted_start: datetime | None = None
        #: 아직 한 봉도 시작하지 않았는지 (부분 봉 판정용).
        self._seen_any_tick = False
        #: 버린 늦은 틱 수. 로깅은 core 밖의 일이므로 카운터만 노출한다.
        self.late_ticks_dropped = 0

    @property
    def symbol(self) -> str:
        return self._symbol

    @property
    def timeframe(self) -> Timeframe:
        return self._tf

    def on_tick(self, tick: Tick) -> Bar | None:
        """틱 하나를 반영한다. 이 틱으로 **이전 봉이 마감되면** 그 봉을 돌려준다.

        반환되는 봉은 항상 `is_final=True` 다. 진행 중인 봉은 절대 나가지 않는다
        (규칙 5).
        """
        if tick.symbol != self._symbol:
            raise ValidationError(
                f"다른 심볼의 틱이다: {tick.symbol!r} (aggregator={self._symbol!r})"
            )
        ts = ensure_utc(tick.ts)
        bar_start = floor_to_timeframe(ts, self._tf)

        # 늦은 틱: 이미 마감해 내보낸 봉 구간이다. 마감은 되돌리지 않는다.
        if self._last_emitted_start is not None and bar_start <= self._last_emitted_start:
            self.late_ticks_dropped += 1
            return None

        first_tick = not self._seen_any_tick
        self._seen_any_tick = True

        if self._building is None:
            self._building = self._start_bar(bar_start, tick, partial_suspect=first_tick)
            return None

        if bar_start == self._building.start:
            self._apply(tick)
            return None

        # 경계를 넘었다: 지금 봉을 마감하고 새 봉을 시작한다.
        closed = self._finish()
        self._building = self._start_bar(bar_start, tick, partial_suspect=False)
        return closed

    def force_close(self, now: datetime) -> Bar | None:
        """봉 구간이 끝났는데 다음 틱이 안 올 때 타이머가 부른다.

        이게 없으면 틱이 끊긴 순간의 마지막 봉이 영원히 마감되지 않는다.
        아직 구간이 안 끝났으면 아무것도 하지 않는다 — 진행 중인 봉을 조기
        마감하면 그것도 리페인팅이다.
        """
        if self._building is None:
            return None
        now = ensure_utc(now)
        if floor_to_timeframe(now, self._tf) <= self._building.start:
            return None  # 아직 그 봉의 구간 안이다
        return self._finish()

    # ------------------------------------------------------------------
    def _start_bar(self, start: datetime, tick: Tick, *, partial_suspect: bool) -> _Building | None:
        """새 봉을 시작한다. 부분 봉으로 의심되면 (기본) 버린다.

        "부분 봉 의심" = 프로세스 시작 후 첫 틱이 봉 구간 중간에 도착한 경우.
        구간 시작 정각의 틱이면 완전한 봉일 수 있으나, 그걸 구별할 방법이 없어
        보수적으로 첫 봉을 통째로 버린다. 버린다는 것은 "조립하되 내보내지 않음"
        이 아니라 "이 구간 틱을 무시함"이다.
        """
        if partial_suspect and self._drop_first_partial:
            # 이 봉 구간은 통째로 버린다. 다음 경계부터 온전한 봉을 만든다.
            self._last_emitted_start = start
            return None
        return _Building(
            start=start,
            open=tick.price,
            high=tick.price,
            low=tick.price,
            close=tick.price,
            volume=tick.size,
            tick_count=1,
        )

    def _apply(self, tick: Tick) -> None:
        b = self._building
        assert b is not None  # 호출부가 보장한다
        if tick.price > b.high:
            b.high = tick.price
        if tick.price < b.low:
            b.low = tick.price
        b.close = tick.price
        b.volume += tick.size
        b.tick_count += 1

    def _finish(self) -> Bar:
        b = self._building
        assert b is not None
        self._building = None
        self._last_emitted_start = b.start
        return Bar(
            symbol=self._symbol,
            ts=b.start,
            tf=self._tf,
            open=b.open,
            high=b.high,
            low=b.low,
            close=b.close,
            volume=b.volume,
            is_final=True,
        )
