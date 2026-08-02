"""[막아둠] 워크포워드 검증.

## 왜 막았나

전략 탐색·검증은 **자바 프로그램**이 한다. 파이썬은 자바에서 고른 전략을
그대로 집행하는 쪽만 맡는다. 백테스트가 양쪽에 있으면 체결 모델이 갈리고,
그러면 "자바에서 본 것"과 "파이썬이 실행하는 것"이 달라진다 — 이 워크플로가
막으려던 바로 그 상황이다.

검증 결과는 자바에서 가져온다 (`/api/presets/import-backtest`). 그룹 게이트 5
("검증된 프리셋만 자동매매에 넣을 수 있다")는 **그대로 살아 있고**, 이제 그
검증 기록을 자바가 채운다.

## 지우지 않은 이유

되돌릴 수 있어야 한다. 아래 원본을 그대로 두고 주석만 걷어내면 복구된다.

"""
# 주석 접두사 때문에 몇 줄이 길이 제한을 넘는다. 살아 있는 코드가 없는
# 파일이므로 파일 단위로 면제한다 — 되살릴 때 이 두 줄을 지우면 된다.
# ruff: noqa: E501

# ====================================================================
# 아래는 원본이다. 주석만 걷어내면 그대로 복구된다.
# ====================================================================
# """walk-forward 분할 — in-sample(최적화) / out-of-sample(검증) 구간 생성.
#
# **왜 필요한가.** 파라미터를 전체 구간에 한 번 맞추면 그건 최적화가 아니라
# 그 구간을 외운 것이다. 결과는 항상 좋아 보이고, 실전에서만 나빠진다.
# 구간을 훈련(최적화)과 검증(그 파라미터를 손대지 않고 그대로 돌리는 구간)으로
# 나누고, 그 쌍을 시간축으로 굴려가며 여러 번 반복해야 "이 파라미터가 미래에도
# 버티는가"를 물을 수 있다.
#
# 이 모듈은 **시간 계산만 한다.** 네트워크·파일 I/O 가 없고, 봉 데이터도 모른다.
# 그래서 테스트가 완전히 결정적이다. 여기서 나온 `WalkForwardWindow` 를 받아
# 실제로 최적화·백테스트를 돌리는 것은 상위 계층의 몫이다.
#
# 핵심 불변식은 하나다: **`train_end <= test_start`.** 훈련 구간이 검증 구간을
# 한 봉이라도 침범하면 그건 out-of-sample 이 아니고, 그 위에서 나온 성과표는
# 전부 거짓말이 된다. 그래서 `WalkForwardWindow` 는 생성 시점에 이걸 검사한다.
#
# 구간은 모두 **반열림 `[start, end)`** 이다. `train_end == test_start` 는 겹치는
# 것이 아니라 맞닿는 것이다(훈련은 `train_end` 를 포함하지 않는다).
#
# `embargo` 를 주면 그 사이를 비운다(`test_start = train_end + embargo`, D-013).
# 비우는 것은 불변식을 **더 강하게** 만들 뿐이라 `train_end <= test_start` 는
# 그대로 성립한다. 기본값 0 은 예전과 완전히 같은 동작이다.
# """
#
# from collections.abc import Iterator
# from dataclasses import dataclass
# from datetime import UTC, date, datetime, timedelta
#
# from qus.core.clock import ensure_utc
# from qus.core.errors import ConfigError, ValidationError
# from qus.core.ports import MarketCalendar
#
# _ONE_DAY = timedelta(days=1)
#
#
# @dataclass(frozen=True, slots=True)
# class WalkForwardWindow:
#     """훈련 구간과 검증 구간 한 쌍. 전부 tz-aware UTC, 반열림 `[start, end)`.
#
#     생성 시점에 불변식을 검사한다. 잘못된 윈도우를 만들어 두고 나중에 백테스트
#     결과가 이상하다고 의심하는 것보다, 만들 때 터지는 편이 훨씬 싸다.
#     """
#
#     train_start: datetime
#     train_end: datetime
#     test_start: datetime
#     test_end: datetime
#
#     def __post_init__(self) -> None:
#         for name in ("train_start", "train_end", "test_start", "test_end"):
#             # ensure_utc 가 naive 를 거부하고, 다른 tz 는 UTC 로 정규화한다.
#             object.__setattr__(self, name, ensure_utc(getattr(self, name)))
#
#         if self.train_start >= self.train_end:
#             raise ValidationError(
#                 f"훈련 구간이 비었다: train_start={self.train_start} >= train_end={self.train_end}"
#             )
#         if self.test_start >= self.test_end:
#             raise ValidationError(
#                 f"검증 구간이 비었다: test_start={self.test_start} >= test_end={self.test_end}"
#             )
#         if self.train_end > self.test_start:
#             # ★ 이걸 통과시키면 out-of-sample 이 아니다.
#             raise ValidationError(
#                 "훈련 구간이 검증 구간을 침범했다: "
#                 f"train_end={self.train_end} > test_start={self.test_start}"
#             )
#
#     @property
#     def train_span(self) -> timedelta:
#         return self.train_end - self.train_start
#
#     @property
#     def test_span(self) -> timedelta:
#         return self.test_end - self.test_start
#
#
# def split(
#     start: datetime,
#     end: datetime,
#     *,
#     train: timedelta,
#     test: timedelta,
#     step: timedelta | None = None,
#     anchored: bool = False,
#     calendar: MarketCalendar | None = None,
#     embargo: timedelta = timedelta(0),
# ) -> list[WalkForwardWindow]:
#     """`[start, end)` 를 walk-forward 윈도우 리스트로 나눈다. 시간순 정렬.
#
#     Args:
#         start: 전체 구간 시작 (tz-aware). naive 면 `NaiveDatetimeError`.
#         end: 전체 구간 끝 (tz-aware, 배타적).
#         train: 훈련(최적화) 구간 길이.
#         test: 검증(out-of-sample) 구간 길이.
#         step: 윈도우를 굴리는 간격. 기본값은 `test` 로, 이 경우 검증 구간이
#             겹치지 않고 정확히 이어붙는다. `test` 보다 작게 주면 검증 구간이
#             겹치므로 성과 지표를 합산할 때 같은 날을 여러 번 세게 된다.
#         anchored: 훈련 구간을 고정 시작점에서 확장할지 여부. 아래 설명 참고.
#         calendar: 주면 `train`/`test`/`step`/`embargo` 를 **달력일이 아니라 거래일
#             개수**로 읽는다 (`timedelta(days=252)` = 252 거래일). 없으면 순수 달력 기준.
#         embargo: 훈련 끝과 검증 시작 사이를 비우는 길이 (D-013).
#             `test_start = train_end + embargo` 가 된다. 기본값 0 은 "비우지 않음"이라
#             기존 동작과 완전히 같다. 아래 설명 참고.
#
#     Returns:
#         시간순으로 정렬된 윈도우 리스트. **절대 빈 리스트가 아니다.**
#
#     Raises:
#         ConfigError: 길이가 0 이하이거나, `end <= start` 이거나, 구간이 너무 짧아
#             윈도우가 하나도 나오지 않을 때.
#         NaiveDatetimeError: `start`/`end` 가 naive 일 때.
#
#     **rolling(anchored=False, 기본) vs anchored(=True)**
#
#     - **rolling(롤링 윈도우)**: 훈련 구간의 길이가 항상 `train` 으로 일정하고,
#       시작점과 끝점이 함께 `step` 만큼 밀린다. 오래된 데이터를 계속 버리므로
#       "시장 성격이 변한다(레짐 전환)"고 볼 때 맞다. 대신 표본이 늘 같은 크기라
#       최근 데이터에 과민해질 수 있다.
#     - **anchored(확장 윈도우)**: 훈련 구간의 **시작이 `start` 로 고정**되고 끝만
#       늘어난다. 뒤로 갈수록 훈련 표본이 커져 파라미터가 안정된다. 시장 성격이
#       크게 변하지 않는다고 볼 때 맞다. 대신 10년 전 장세가 끝까지 파라미터에
#       영향을 준다.
#
#     둘은 훈련 구간만 다르고 **검증 구간은 완전히 동일**하다. 그래서 같은 데이터로
#     두 방식을 돌려 비교하는 것이 의미가 있다. (`embargo` 도 양쪽에 똑같이 걸린다.)
#
#     **embargo 를 왜 두나 (D-013).** 훈련 끝과 검증 시작이 맞닿아 있으면
#     (`train_end == test_start`), 검증 첫 봉에서 신호를 내려고 전략이 워밍업으로
#     **훈련 구간 봉을 다시 본다.** MA200 전략이면 검증 시작 직전 200봉이 훈련
#     구간이다. 구간이 겹치는 것은 아니지만 정보가 새는 것은 맞다.
#
#     **기본값이 0인 이유**는 이 모듈이 전략을 모르기 때문이다. 얼마나 비워야
#     하는지는 전략의 `warmup_bars` 가 정하고, 그걸 아는 것은 호출부다. 채우는
#     책임은 `src/qus/research/sweep.py` 의 `embargo_for()` 에 있다.
#     """
#     start = ensure_utc(start)
#     end = ensure_utc(end)
#
#     if end <= start:
#         raise ConfigError(f"end 는 start 보다 뒤여야 한다: start={start}, end={end}")
#     step = test if step is None else step
#     for name, value in (("train", train), ("test", test), ("step", step)):
#         if value <= timedelta(0):
#             raise ConfigError(f"{name} 은 양수여야 한다: {value}")
#     if embargo < timedelta(0):
#         # 음수 embargo 는 훈련이 검증을 침범한다는 뜻이다. WalkForwardWindow 가
#         # 어차피 거부하지만, 여기서 잡아야 원인이 embargo 라는 것이 드러난다.
#         raise ConfigError(f"embargo 는 음수일 수 없다: {embargo}")
#
#     if calendar is None:
#         windows = list(
#             _split_calendar_days(start, end, train, test, step, embargo, anchored=anchored)
#         )
#     else:
#         windows = list(
#             _split_sessions(
#                 start, end, train, test, step, embargo, anchored=anchored, calendar=calendar
#             )
#         )
#
#     if not windows:
#         # 빈 리스트를 돌려주면 "검증할 게 없다"와 "설정이 잘못됐다"를 호출한 쪽이
#         # 구별할 수 없다. 조용히 0개를 돌려주면 스윕이 그냥 아무것도 안 하고
#         # 성공한 것처럼 끝난다.
#         raise ConfigError(
#             "walk-forward 윈도우가 하나도 나오지 않는다. 구간이 train+embargo+test 보다 짧다: "
#             f"start={start}, end={end}, train={train}, test={test}, step={step}, "
#             f"embargo={embargo}, "
#             f"calendar={'있음' if calendar is not None else '없음'}"
#         )
#     return windows
#
#
# def _split_calendar_days(
#     start: datetime,
#     end: datetime,
#     train: timedelta,
#     test: timedelta,
#     step: timedelta,
#     embargo: timedelta,
#     *,
#     anchored: bool,
# ) -> Iterator[WalkForwardWindow]:
#     """달력 기준 분할. 휴장일·주말을 구분하지 않는다."""
#     i = 0
#     while True:
#         offset = step * i
#         train_end = start + offset + train
#         # embargo 만큼 비운 뒤에 검증이 시작한다 (D-013). 0 이면 예전처럼 맞닿는다.
#         test_start = train_end + embargo
#         test_end = test_start + test
#         if test_end > end:
#             # 마지막 윈도우가 end 를 넘으면 **자르지 않고 버린다.**
#             # 잘라서 만든 짧은 검증 구간은 표본이 작아 통계적으로 무의미한데,
#             # 결과표에는 다른 윈도우와 똑같은 한 줄로 보인다. 그 한 줄이 우연히
#             # 좋게 나오면 전체 판단이 뒤집힌다. 없는 편이 낫다.
#             return
#         yield WalkForwardWindow(
#             train_start=start if anchored else start + offset,
#             train_end=train_end,
#             test_start=test_start,
#             test_end=test_end,
#         )
#         i += 1
#
#
# def _split_sessions(
#     start: datetime,
#     end: datetime,
#     train: timedelta,
#     test: timedelta,
#     step: timedelta,
#     embargo: timedelta,
#     *,
#     anchored: bool,
#     calendar: MarketCalendar,
# ) -> Iterator[WalkForwardWindow]:
#     """거래일 기준 분할. 길이는 거래일 **개수**로 읽는다.
#
#     달력 기준으로 "3개월"을 자르면 그 안에 든 거래일 수가 구간마다 다르다.
#     (연말연시가 낀 분기와 그렇지 않은 분기는 표본 크기가 다르다.)
#     거래일 개수로 자르면 모든 윈도우의 표본 크기가 같아 비교가 성립한다.
#
#     embargo 도 **거래일 개수**다. 워밍업이 "200봉"이면 비워야 하는 것도 200
#     거래일이지 200 달력일이 아니다.
#     """
#     train_n = _to_session_count(train, "train")
#     test_n = _to_session_count(test, "test")
#     step_n = _to_session_count(step, "step")
#     embargo_n = _to_session_count(embargo, "embargo")
#
#     sessions = [
#         day
#         for day in calendar.sessions_between(start.date(), end.date())
#         if start <= _midnight(day) < end
#     ]
#
#     i = 0
#     while True:
#         lo = step_n * i
#         train_hi = lo + train_n  # 배타적 인덱스
#         test_lo = train_hi + embargo_n  # embargo 거래일만큼 건너뛴다 (D-013)
#         test_hi = test_lo + test_n
#         if test_hi > len(sessions):
#             return  # 거래일이 모자란 마지막 윈도우는 버린다 (위 주석과 같은 이유)
#
#         # 훈련의 마지막 거래일은 sessions[train_hi - 1] 이고, 경계는 그 다음
#         # 거래일의 자정이다. 그래야 훈련의 마지막 날이 통째로 훈련에 들어간다.
#         boundary = _midnight(sessions[train_hi])
#         # embargo_n == 0 이면 test_lo == train_hi 라 boundary 와 같은 값이 나온다.
#         # 즉 기본값에서는 예전 동작 그대로다.
#         test_start = _midnight(sessions[test_lo])
#         test_end = _midnight(sessions[test_hi - 1]) + _ONE_DAY
#         if test_end > end:
#             return
#
#         yield WalkForwardWindow(
#             train_start=_midnight(sessions[0 if anchored else lo]),
#             train_end=boundary,
#             test_start=test_start,
#             test_end=test_end,
#         )
#         i += 1
#
#
# def _to_session_count(span: timedelta, name: str) -> int:
#     """`timedelta` 를 거래일 개수로 읽는다. 하루 미만 단위가 섞이면 거부한다."""
#     if span % _ONE_DAY != timedelta(0):
#         raise ConfigError(
#             f"거래일 기준 분할에서 {name} 은 일 단위여야 한다(하루 미만 성분 금지): {span}"
#         )
#     return span.days
#
#
# def _midnight(day: date) -> datetime:
#     return datetime(day.year, day.month, day.day, tzinfo=UTC)
