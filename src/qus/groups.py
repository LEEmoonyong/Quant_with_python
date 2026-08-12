"""전략 그룹 — 프리셋 + 티커 + 실행 설정을 묶어 자동매매 단위로 만든다.

`config/groups/{name}.yaml` 하나가 그룹 하나다. 프리셋과 같은 이유로 **버전
관리 대상**이다 — 어떤 그룹이 언제 돌았는지가 git log 에 남아야 한다.

## 그룹은 "돌려도 되는가"를 스스로 답한다

`check_runnable()` 이 세션을 시작하기 전에 통과해야 할 조건을 전부 확인한다.
대시보드의 시작 버튼도, CLI 도 같은 함수를 부른다 — 두 경로가 다른 검사를 하면
한쪽으로 우회할 수 있다.

1. **환경 일치** — `env` 가 `.env` 의 `KIS_ENV` 와 다르면 거부
2. **실계좌 게이트** — `env=live` 는 `LIVE_TRADING_ENABLED` 필요 (규칙 6)
3. **킬스위치** — 켜져 있으면 시작하지 않는다 (시작해도 즉시 죽는다)
4. **프리셋 검증** — 백테스트 기록이 없는 프리셋은 거부. 검증 안 된 전략이
   자동으로 주문을 내는 것이 이 시스템에서 가장 피하고 싶은 상태다
5. **거래소 해석** — 매핑에 없는 티커가 하나라도 있으면 거부 (④-a)
6. **매매 기간** — 오늘이 `[start, end]` 안에 있어야 한다. 지난 그룹은 안 돈다
7. **구독 상한** — 티커 수가 `KIS_WS_MAX_SUBSCRIPTIONS` 를 넘으면 거부
8. **TA-Lib 요구 충족** — 프리셋이 TA-Lib 함수를 쓰는데 설치돼 있지 않으면 거부.
   프리셋을 만들 때는 있었어도 다른 기계에서 시작할 때 없을 수 있다. 조용히
   시작해서 첫 봉에 세션이 죽는 것이 가장 나쁜 결과다

## 매매 기간은 필수다

`start`/`end` 를 비워 둘 수 없다. 무기한 자동매매는 정확히 "켜 놓고 잊는" 상태이고,
그게 사고가 되는 방식이다. "하루만" 은 `start == end` 로 표현한다.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import structlog
import yaml

from qus.core.errors import ConfigError
from qus.core.models import OrderType, Timeframe
from qus.core.planner import ScaleRule, SymbolPlan

logger = structlog.get_logger(__name__)

#: 그룹이 사는 곳.
DEFAULT_GROUP_DIR = Path("config/groups")

#: 프리셋과 같은 규칙 — 파일명이 되므로 엄격히 제한한다.
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")

#: 인정하는 검증 기록의 출처. **자바뿐이다** (D-019).
#:
#: 파이썬 백테스트를 없앴으므로 `service.import_backtest` 가 유일한 기록 생성
#: 경로이고, 그것은 항상 이 값을 쓴다. 출처가 다르거나 없으면 없앤 엔진에서
#: 나온 기록이다 — 믿지 않기로 한 근거로 자동매매를 돌릴 수는 없다.
_VALID_BACKTEST_SOURCE = "java"

#: 그룹이 쓸 수 있는 주문 유형. **시장가는 KIS 가 제공하지 않는다** (KIS_NOTES §12):
#: 미국 주식 매수에 일반 시장가 코드가 없고 모의투자는 매수·매도 모두 지정가만이다.
#: `MARKETABLE_LIMIT` 이 그 대체재로, 즉시 체결을 노리는 지정가다 (§3-6).
ORDER_TYPES: dict[str, OrderType] = {
    "LIMIT": OrderType.LIMIT,
    "MARKETABLE_LIMIT": OrderType.MARKETABLE_LIMIT,
}


def is_validated(preset: Any) -> bool:  # noqa: ANN401 - qus.presets.Preset
    """검증 기록이 있고 그 **출처가 자바인가** (D-019).

    파이썬 백테스트는 없앴다. 그런데 그 엔진이 남긴 기록은 프리셋 파일에 그대로
    남아 있고, `backtest is None` 만 보면 **없앤 엔진의 성적으로 게이트를
    통과한다.** 믿지 않기로 한 근거로 자동매매를 돌리는 셈이다.

    새 기록은 `service.import_backtest` 만 만들고 항상 `source: "java"` 다.
    그러니 출처가 없다는 것은 곧 "없앤 엔진에서 나왔다"는 뜻이다.
    """
    if preset.backtest is None:
        return False
    return str(preset.backtest.get("source", "")).strip() == _VALID_BACKTEST_SOURCE


def talib_installed() -> bool:
    """TA-Lib 어댑터를 **실제로 import 할 수 있는지.**

    `importlib.util.find_spec` 으로 확인하지 않는 이유: TA-Lib 은 파이썬 모듈이
    있어도 C 라이브러리 로드에 실패할 수 있다. 세션 프로세스가 실제로 겪는 것과
    **같은 조건**으로 확인해야 게이트가 의미를 갖는다.
    """
    try:
        import qus.adapters.indicators.talib_functions  # noqa: F401
    except ImportError:
        return False
    return True


def validate_name(name: str) -> str:
    slug = name.strip().lower()
    if not _NAME_RE.fullmatch(slug):
        raise ConfigError(f"그룹 이름은 영문 소문자·숫자·-·_ 만 쓸 수 있다 (1~64자): {name!r}")
    return slug


def _parse_date(raw: str, field: str) -> date:
    text = str(raw).strip()
    if not text:
        raise ConfigError(
            f"{field} 는 필수다 (YYYY-MM-DD). 무기한 자동매매는 만들지 않는다 — "
            "하루만 돌리려면 start 와 end 를 같은 날로 둘 것"
        )
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        raise ConfigError(f"{field} 날짜 형식이 아니다: {raw!r} (YYYY-MM-DD)") from None


#: 분할 매수/매도의 트리거.
#:
#: - `signal`   — 전략이 같은 방향 신호를 **다시** 낼 때 다음 회차를 낸다
#: - `drawdown` — 직전 회차 체결가에서 `step_pct` 만큼 **더 떨어지면**
#: - `rise`     — 직전 회차 체결가에서 `step_pct` 만큼 **더 오르면**
#:
#: 방향은 매수·매도와 무관하게 트리거가 정한다. 네 조합이 전부 뜻이 있다 —
#: 매수+하락은 물타기, 매수+상승은 불타기, 매도+하락은 손실 축소,
#: 매도+상승은 이익 실현이다 (`qus.core.planner.ScaleRule` 표).
SCALE_TRIGGERS: frozenset[str] = frozenset({"signal", "drawdown", "rise"})

#: `step_pct` 가 필요한 트리거. `signal` 만 예외다.
PRICE_TRIGGERS: frozenset[str] = frozenset({"drawdown", "rise"})


@dataclass(frozen=True, slots=True)
class ScaleSpec:
    """분할 규약. `count == 1` 이면 분할하지 않는다(기존 동작)."""

    count: int = 1
    trigger: str = "signal"
    step_pct: Decimal = Decimal(0)
    """`drawdown` 일 때 회차 간 간격(%). `signal` 이면 0 이어야 한다."""

    def to_rule(self) -> ScaleRule:
        """core 의 실행용 규약으로. 설정 DTO 와 실행 타입을 분리해 둔다 —
        YAML 표현(문자열 Decimal 등)이 core 로 새어 들어가지 않게."""
        return ScaleRule(count=self.count, trigger=self.trigger, step_pct=self.step_pct)

    def to_dict(self) -> dict[str, Any]:
        return {"count": self.count, "trigger": self.trigger, "step_pct": str(self.step_pct)}


@dataclass(frozen=True, slots=True)
class ExitSpec:
    """무엇으로 파는가. **셋 다 끄면 들어가서 못 나온다** — 그래서 거부한다."""

    stop: bool = True
    """손절 (프리셋의 `stop_pct`)."""

    strategy: bool = True
    """전략의 청산 조건."""

    end_of_window: bool = True
    """티커 종료일 폐장 전 전량 청산."""

    stop_pct: Decimal | None = None
    """손절 비율. `0.05` = 평단에서 5% 내리면 전량 청산.

    ★ `stop=True` 여도 이 값이 없으면 **아무 일도 일어나지 않는다.** 예전에는
    체크박스만 있고 비율이 없어서 손절이 통째로 동작하지 않았다(실측 2026-08-02).
    기존 그룹이 조용히 손절을 얻지 않도록 기본값을 만들지 않는다 — 대신
    `check_runnable` 이 "켜져 있는데 비율이 없다"를 경고로 알려준다.
    """

    take_profit_pct: Decimal | None = None
    """익절 비율. 평단 대비."""

    trailing_pct: Decimal | None = None
    """트레일링 스톱 비율. **보유 중 고점** 대비."""

    max_bars_held: int | None = None
    """최대 보유기간(봉 수). 진입 봉이 0회차다."""

    # -- ATR 배수 청산 (자바 3종) -----------------------------------------
    atr_period: int | None = None
    """ATR 기간. 아래 세 배수가 공유한다 (자바 기본값 14)."""

    atr_stop_mult: Decimal | None = None
    """ATR 손절 배수. `평단 - ATR × 배수`."""

    atr_trailing_mult: Decimal | None = None
    """ATR 트레일링 배수. `직전 200봉 고점 - ATR × 배수`."""

    chandelier_mult: Decimal | None = None
    """샹들리에 배수. `직전 100봉 고점 - ATR × 배수` 미만이면 청산."""

    scale: ScaleSpec = field(default_factory=ScaleSpec)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "stop": self.stop,
            "strategy": self.strategy,
            "end_of_window": self.end_of_window,
            **self.scale.to_dict(),
        }
        # 돈·비율은 문자열로 (D-007). 없는 값은 아예 싣지 않는다.
        for key in (
            "stop_pct",
            "take_profit_pct",
            "trailing_pct",
            "atr_stop_mult",
            "atr_trailing_mult",
            "chandelier_mult",
        ):
            value = getattr(self, key)
            if value is not None:
                out[key] = str(value)
        # 봉 수·기간은 정수다
        for key in ("max_bars_held", "atr_period"):
            value = getattr(self, key)
            if value is not None:
                out[key] = value
        return out


@dataclass(frozen=True, slots=True)
class TickerConfig:
    """티커 하나의 실행 설정. 그룹의 `defaults` 를 덮어쓴 결과다."""

    symbol: str
    presets: tuple[str, ...]
    timeframe: str
    order_type: str
    start: date
    end: date
    weight_pct: Decimal
    """이 종목이 쓸 수 있는 **그룹 자본(`cash`)의 최대 비율(%)**.

    분모가 계정 전재가 아니라 그룹 cash 인 이유: 그룹을 여럿 돌리면 서로의 분모를
    부풀려 각자 자기 몫보다 크게 산다. `risk.max_position_pct` 를 넘는 값은
    게이트가 거부한다(축소가 아니라 거부 — D-006).
    """

    entry: ScaleSpec = field(default_factory=ScaleSpec)
    exit: ExitSpec = field(default_factory=ExitSpec)

    def window_contains(self, day: date) -> bool:
        return self.start <= day <= self.end

    def to_plan(self) -> SymbolPlan:
        """플래너가 쓰는 실행 설정으로 변환한다."""
        return SymbolPlan(
            weight_pct=self.weight_pct,
            order_type=ORDER_TYPES[self.order_type],
            entry=self.entry.to_rule(),
            exit=self.exit.scale.to_rule(),
            window_end=self.end,
            exit_on_window_end=self.exit.end_of_window,
            # 손절은 체크박스가 꺼져 있으면 비율이 있어도 쓰지 않는다.
            stop_pct=self.exit.stop_pct if self.exit.stop else None,
            take_profit_pct=self.exit.take_profit_pct,
            trailing_pct=self.exit.trailing_pct,
            max_bars_held=self.exit.max_bars_held,
            atr_period=self.exit.atr_period,
            atr_stop_mult=self.exit.atr_stop_mult,
            atr_trailing_mult=self.exit.atr_trailing_mult,
            chandelier_mult=self.exit.chandelier_mult,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "presets": list(self.presets),
            "timeframe": self.timeframe,
            "order_type": self.order_type,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "weight_pct": str(self.weight_pct),  # 돈이 되는 숫자는 문자열 (D-007)
            "entry": self.entry.to_dict(),
            "exit": self.exit.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class Group:
    """자동매매 그룹 하나. 실행 설정은 **티커별**로 들어 있다."""

    name: str
    label: str
    env: str
    cash: Decimal
    """이 그룹에 배정한 자본. 티커 `weight_pct` 의 **분모**다."""

    tickers: tuple[TickerConfig, ...]
    created_at: datetime
    enabled: bool = True

    allow_unvalidated: bool = False
    """★ 게이트 5(프리셋 검증)를 건너뛴다. **모의계좌에서만 켤 수 있다.**

    왜 있나: 파이썬에서 방금 만든 전략을 자바까지 왕복하지 않고 바로 돌려 보고
    싶을 때가 있다 — 배선이 도는지 보는 단계에서는 성적이 아니라 "신호가 나고
    주문이 나가는가"만 궁금하다.

    왜 실계좌에서는 못 켜나: 이건 **성적을 확인하지 않은 전략에 주문을 맡기는
    것**이다. 모의계좌에서 그러는 것은 관찰이고 실계좌에서 그러는 것은 도박이다.
    `.env` 를 실계좌로 바꾸는 것만으로 우회로가 새면 안 되므로 `check_runnable`
    이 `env == "live"` 면 켜져 있어도 거부한다 (CLAUDE.md 규칙 6).
    """

    # -- 파생 속성 ------------------------------------------------------
    # 기존 호출부(게이트·CLI·화면)가 그룹 단위로 묻던 것들. 티커별 설정에서
    # 계산해 돌려주므로 진실의 원천은 언제나 `tickers` 하나다.
    @property
    def symbols(self) -> tuple[str, ...]:
        return tuple(t.symbol for t in self.tickers)

    @property
    def presets(self) -> tuple[str, ...]:
        """모든 티커가 쓰는 프리셋의 합집합. 순서는 처음 나온 순."""
        seen: dict[str, None] = {}
        for ticker in self.tickers:
            for name in ticker.presets:
                seen.setdefault(name, None)
        return tuple(seen)

    @property
    def start(self) -> date:
        """가장 이른 시작일. 그룹 전체가 언제부터 도는지."""
        return min(t.start for t in self.tickers)

    @property
    def end(self) -> date:
        """가장 늦은 종료일."""
        return max(t.end for t in self.tickers)

    @property
    def timeframe(self) -> str:
        """단일 TF 그룹의 TF.

        **티커마다 다르면 시끄럽게 실패한다.** 대표값을 지어내면 세션이 그 TF 로
        돌면서 다른 TF 의 종목에 엉뚱한 봉을 먹인다. 다중 TF 를 다루는 호출부는
        `tickers` 를 직접 읽어야 한다.
        """
        return self._uniform("timeframe", "TF")

    @property
    def order_type(self) -> str:
        """단일 주문유형 그룹의 유형. 섞여 있으면 실패한다(`timeframe` 과 같은 이유)."""
        return self._uniform("order_type", "주문유형")

    def _uniform(self, attr: str, label: str) -> str:
        values = {getattr(t, attr) for t in self.tickers}
        if len(values) > 1:
            raise ConfigError(
                f"{self.name}: 티커마다 {label} 이 다르다({sorted(values)}). "
                f"그룹 단위로 물을 수 없으므로 tickers 를 직접 읽을 것"
            )
        return str(next(iter(values)))

    def symbol_plans(self) -> dict[str, SymbolPlan]:
        """심볼 → 실행 설정. 엔진이 그대로 플래너에 넘긴다."""
        return {t.symbol: t.to_plan() for t in self.tickers}

    def window_contains(self, day: date) -> bool:
        """티커 **하나라도** 이 날 거래하면 True. 그룹을 띄울 이유가 있다는 뜻이다."""
        return any(t.window_contains(day) for t in self.tickers)

    def is_single_day(self) -> bool:
        return self.start == self.end

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "env": self.env,
            "cash": str(self.cash),  # 돈은 문자열 (D-007)
            "tickers": [t.to_dict() for t in self.tickers],
            "created_at": self.created_at.isoformat(),
            "enabled": self.enabled,
            "allow_unvalidated": self.allow_unvalidated,
        }


#: 티커 설정을 못 받았을 때 쓰는 코드 기본값. 그룹 `defaults` 가 이걸 덮고,
#: 티커가 다시 그걸 덮는다.
_TICKER_FALLBACK: dict[str, Any] = {
    "order_type": "LIMIT",
    "weight_pct": "20",
}


def _money(raw: object, field_name: str) -> Decimal:
    try:
        return Decimal(str(raw).strip())
    except Exception as exc:  # noqa: BLE001 - Decimal 예외 종류가 여럿
        raise ConfigError(f"{field_name} 가 숫자가 아니다: {raw!r}") from exc


def _check_timeframe(raw: object) -> str:
    """TF 문자열 검증. `Timeframe` 이 아는 값만 통과한다."""
    text = str(raw).strip()
    if not text:
        raise ConfigError("timeframe 은 필수다")
    try:
        Timeframe(text)
    except ValueError:
        valid = ", ".join(t.value for t in Timeframe)
        raise ConfigError(f"알 수 없는 timeframe 이다: {text!r} (가능: {valid})") from None
    return text


def _check_order_type(raw: object) -> str:
    text = str(raw).strip().upper()
    if text not in ORDER_TYPES:
        raise ConfigError(
            f"주문 유형은 {' 또는 '.join(ORDER_TYPES)} 여야 한다: {text!r}. "
            "시장가는 KIS 가 제공하지 않는다 (KIS_NOTES §12)"
        )
    return text


def _build_scale(raw: object, where: str) -> ScaleSpec:
    """분할 규약 하나. 조용히 무시되는 값을 만들지 않는다."""
    data = raw if isinstance(raw, dict) else {}

    try:
        count = int(data.get("count", 1))
    except (TypeError, ValueError):
        raise ConfigError(f"{where}.count 는 정수여야 한다: {data.get('count')!r}") from None
    if count < 1:
        raise ConfigError(f"{where}.count 는 1 이상이어야 한다: {count}")

    trigger = str(data.get("trigger", "signal")).strip().lower()
    if trigger not in SCALE_TRIGGERS:
        raise ConfigError(
            f"{where}.trigger 는 {' 또는 '.join(sorted(SCALE_TRIGGERS))} 여야 한다: {trigger!r}"
        )

    step_pct = _money(data.get("step_pct", "0"), f"{where}.step_pct")
    if step_pct < 0:
        raise ConfigError(f"{where}.step_pct 는 음수일 수 없다: {step_pct}")

    # ★ 두 방향 모두 막는다.
    #
    # `drawdown` 인데 간격이 0 이면 2회차가 영원히 오지 않거나(또는 즉시 와서)
    # 사용자가 의도한 "더 떨어지면 더 산다"가 아니게 된다.
    # `signal` 인데 간격을 줬으면 그 값은 쓰이지 않는다 — 설정했는데 안 먹는
    # 상태를 만들지 않는다.
    if trigger in PRICE_TRIGGERS and count > 1 and step_pct <= 0:
        raise ConfigError(
            f"{where}: trigger={trigger} 이면 step_pct 가 0보다 커야 한다 "
            "(간격이 없으면 다음 회차 조건이 성립하지 않는다)"
        )
    if trigger == "signal" and step_pct != 0:
        raise ConfigError(
            f"{where}: trigger=signal 은 step_pct 를 쓰지 않는다 (준 값이 무시된다): {step_pct}"
        )
    return ScaleSpec(count=count, trigger=trigger, step_pct=step_pct)


def _optional_pct(raw: object, where: str) -> Decimal | None:
    """비율을 `Decimal` 로. 비어 있으면 `None`(= 그 조건을 쓰지 않는다).

    범위 검사는 `SymbolPlan.__post_init__` 이 한다 — 규칙이 한 곳에만 있어야
    설정 경로가 늘어도 갈리지 않는다.
    """
    if raw is None or str(raw).strip() == "":
        return None
    try:
        return Decimal(str(raw).strip())
    except InvalidOperation:
        raise ConfigError(f"{where} 가 숫자가 아니다: {raw!r}") from None


def _optional_int(raw: object, where: str) -> int | None:
    """봉 수처럼 **정수**인 선택 항목. 범위 검사는 `SymbolPlan` 이 한 곳에서 한다."""
    if raw is None or str(raw).strip() == "":
        return None
    try:
        return int(str(raw).strip())
    except ValueError:
        raise ConfigError(f"{where} 가 정수가 아니다: {raw!r}") from None


def _build_exit(raw: object, where: str) -> ExitSpec:
    data = raw if isinstance(raw, dict) else {}
    spec = ExitSpec(
        stop=bool(data.get("stop", True)),
        strategy=bool(data.get("strategy", True)),
        end_of_window=bool(data.get("end_of_window", True)),
        stop_pct=_optional_pct(data.get("stop_pct"), f"{where}.exit.stop_pct"),
        take_profit_pct=_optional_pct(data.get("take_profit_pct"), f"{where}.exit.take_profit_pct"),
        trailing_pct=_optional_pct(data.get("trailing_pct"), f"{where}.exit.trailing_pct"),
        max_bars_held=_optional_int(data.get("max_bars_held"), f"{where}.exit.max_bars_held"),
        atr_period=_optional_int(data.get("atr_period"), f"{where}.exit.atr_period"),
        atr_stop_mult=_optional_pct(data.get("atr_stop_mult"), f"{where}.exit.atr_stop_mult"),
        atr_trailing_mult=_optional_pct(
            data.get("atr_trailing_mult"), f"{where}.exit.atr_trailing_mult"
        ),
        chandelier_mult=_optional_pct(data.get("chandelier_mult"), f"{where}.exit.chandelier_mult"),
        scale=_build_scale(data, f"{where}.exit"),
    )
    if not (spec.stop or spec.strategy or spec.end_of_window):
        raise ConfigError(
            f"{where}: 매도 조건이 하나도 없다. 손절·전략·종료일 중 최소 하나는 켜야 한다 "
            "(전부 끄면 들어간 뒤 나올 방법이 없다)"
        )
    return spec


def _build_ticker(raw: object, defaults: dict[str, Any], index: int) -> TickerConfig:
    """티커 하나. `defaults` 를 덮어쓴 결과를 검증한다."""
    if not isinstance(raw, dict):
        raise ConfigError(f"tickers[{index}] 는 객체여야 한다: {raw!r}")

    symbol = str(raw.get("symbol", "")).strip().upper()
    if not symbol:
        raise ConfigError(f"tickers[{index}] 에 symbol 이 없다")
    where = f"tickers[{symbol}]"

    def pick(key: str) -> Any:
        value = raw.get(key)
        return defaults.get(key) if value in (None, "") else value

    presets = [str(p).strip() for p in (raw.get("presets") or defaults.get("presets") or [])]
    presets = [p for p in presets if p]
    if not presets:
        raise ConfigError(f"{where}: 전략(presets)이 최소 하나는 있어야 한다")

    start = _parse_date(pick("start") or "", f"{where}.start")
    end = _parse_date(pick("end") or "", f"{where}.end")
    if end < start:
        raise ConfigError(f"{where}: end 가 start 보다 이르다: {start} ~ {end}")

    weight_pct = _money(pick("weight_pct"), f"{where}.weight_pct")
    if not Decimal(0) < weight_pct <= Decimal(100):
        raise ConfigError(f"{where}: weight_pct 는 0 초과 100 이하여야 한다: {weight_pct}")

    return TickerConfig(
        symbol=symbol,
        presets=tuple(dict.fromkeys(presets)),
        timeframe=_check_timeframe(pick("timeframe")),
        order_type=_check_order_type(pick("order_type")),
        start=start,
        end=end,
        weight_pct=weight_pct,
        entry=_build_scale(raw.get("entry") or defaults.get("entry"), f"{where}.entry"),
        exit=_build_exit(raw.get("exit") or defaults.get("exit"), where),
    )


def _legacy_tickers(body: dict[str, Any]) -> list[dict[str, Any]]:
    """기존 형식(그룹 수준 `symbols` + `presets`)을 티커 목록으로 펼친다.

    이미 저장된 그룹 파일이 있다. 형식이 바뀌었다고 못 읽게 되면 사용자는 자기
    그룹이 왜 사라졌는지 알 수 없다 — `list_groups` 가 깨진 파일을 조용히 건너뛰기
    때문에 더 그렇다.
    """
    symbols = [str(s).strip().upper() for s in (body.get("symbols") or []) if str(s).strip()]
    if not symbols:
        raise ConfigError("티커(tickers)가 최소 하나는 있어야 한다")
    presets = [str(p).strip() for p in (body.get("presets") or []) if str(p).strip()]
    if not presets:
        raise ConfigError("전략(presets)이 최소 하나는 있어야 한다")
    # 중복은 조용히 제거한다 — 같은 종목을 두 번 넣어도 두 배로 사지 않게.
    return [{"symbol": s, "presets": list(presets)} for s in dict.fromkeys(symbols)]


def build(body: dict[str, Any], *, now: datetime) -> Group:
    """요청 본문 → 검증된 `Group`. 형식 오류는 여기서 전부 걸러낸다.

    **기존 형식도 받는다**: `tickers` 가 없으면 그룹 수준 `symbols`/`presets` 를
    펼치고, 그룹 수준 `timeframe`/`order_type`/`start`/`end` 를 defaults 로 쓴다.
    """
    name = validate_name(str(body.get("name", "")))
    label = str(body.get("label") or name).strip()

    env = str(body.get("env", "")).strip().lower()
    if env not in ("paper", "live"):
        raise ConfigError(f"env 는 paper 또는 live 여야 한다: {env!r}")

    cash = _money(body.get("cash", "100000"), "cash")
    if cash <= 0:
        raise ConfigError(f"cash 는 0보다 커야 한다: {cash}")

    # defaults 우선순위: 코드 기본값 < 그룹 수준 옛 필드 < defaults 블록.
    # 옛 필드를 먼저 깔아 두면 기존 파일이 그대로 동작한다.
    defaults: dict[str, Any] = dict(_TICKER_FALLBACK)
    for key in ("timeframe", "order_type", "start", "end", "presets"):
        if body.get(key) not in (None, "", []):
            defaults[key] = body[key]
    block = body.get("defaults")
    if isinstance(block, dict):
        defaults.update({k: v for k, v in block.items() if v not in (None, "")})

    raw_tickers = body.get("tickers")
    if raw_tickers is None:
        raw_tickers = _legacy_tickers(body)
    if not isinstance(raw_tickers, list) or not raw_tickers:
        raise ConfigError("티커(tickers)가 최소 하나는 있어야 한다")

    tickers = [_build_ticker(raw, defaults, i) for i, raw in enumerate(raw_tickers)]
    seen = [t.symbol for t in tickers]
    duplicated = sorted({s for s in seen if seen.count(s) > 1})
    if duplicated:
        raise ConfigError(f"티커가 중복됐다: {duplicated} (한 종목은 한 번만 설정한다)")

    return Group(
        name=name,
        label=label,
        env=env,
        cash=cash,
        tickers=tuple(tickers),
        created_at=now,
        enabled=bool(body.get("enabled", True)),
        allow_unvalidated=_flag(body, "allow_unvalidated"),
    )


def _flag(body: Mapping[str, Any], key: str) -> bool:
    """`true`/`false` 만 받는다 — 문자열 `"false"` 가 참이 되면 안 된다.

    안전장치를 끄는 스위치라 `bool()` 로 흘려 받지 않는다. 화면이 문자열을
    보내는 실수가 조용히 "켜짐"이 되는 것이 가장 나쁘다.
    """
    value = body.get(key, False)
    if not isinstance(value, bool):
        raise ConfigError(f"{key} 는 true/false 여야 한다: {value!r}")
    return value


def _to_group(raw: dict[str, Any], where: Path) -> Group:
    try:
        created = raw.get("created_at")
        created_at = datetime.fromisoformat(str(created)) if created else datetime.now(UTC)
    except ValueError:
        created_at = datetime.now(UTC)
    group = build({**raw, "start": raw.get("start", ""), "end": raw.get("end", "")}, now=created_at)
    if not isinstance(raw.get("enabled", True), bool):
        raise ConfigError(f"{where}: enabled 는 true/false 여야 한다")
    return group


def path_of(name: str, directory: str | Path = DEFAULT_GROUP_DIR) -> Path:
    return Path(directory) / f"{validate_name(name)}.yaml"


def load(name: str, directory: str | Path = DEFAULT_GROUP_DIR) -> Group:
    p = path_of(name, directory)
    if not p.exists():
        raise ConfigError(f"그룹이 없다: {name}")
    try:
        with p.open(encoding="utf-8") as f:
            raw = yaml.safe_load(f)
    except yaml.YAMLError as exc:
        raise ConfigError(f"{p}: YAML 을 읽을 수 없다: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{p}: 그룹은 매핑이어야 한다")
    return _to_group(raw, p)


def list_groups(directory: str | Path = DEFAULT_GROUP_DIR) -> list[Group]:
    """저장된 그룹 전부. 깨진 파일은 건너뛴다(하나 때문에 목록이 죽지 않게)."""
    root = Path(directory)
    if not root.is_dir():
        return []
    out: list[Group] = []
    for p in sorted(root.glob("*.yaml")):
        try:
            out.append(load(p.stem, root))
        except ConfigError as exc:
            logger.warning("skipping unreadable group", path=str(p), error=str(exc))
    out.sort(key=lambda g: g.created_at, reverse=True)
    return out


def save(group: Group, directory: str | Path = DEFAULT_GROUP_DIR) -> Path:
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    p = root / f"{group.name}.yaml"
    p.write_text(
        yaml.safe_dump(group.to_dict(), allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    logger.info("group saved", name=group.name, symbols=len(group.symbols))
    return p


def delete(name: str, directory: str | Path = DEFAULT_GROUP_DIR) -> bool:
    p = path_of(name, directory)
    if not p.exists():
        return False
    p.unlink()
    logger.info("group deleted", name=name)
    return True


# ----------------------------------------------------------------------
# ★ 실행 가능 여부 — 세션을 띄우기 전의 마지막 관문 ★
# ----------------------------------------------------------------------
def check_runnable(
    group: Group,
    *,
    secrets: Any,  # noqa: ANN401 - qus.config.Secrets
    preset_dir: str | Path,
    resolve_exchange: Any,  # noqa: ANN401 - Callable[[str], UsExchange]
    today: date,
) -> dict[str, Any]:
    """그룹을 돌려도 되는지 전부 확인한다. 통과하면 요약, 아니면 예외.

    **대시보드와 CLI 가 같은 함수를 부른다.** 두 경로가 다른 검사를 하면
    한쪽으로 우회할 수 있다 (모듈 docstring).
    """
    from qus.core.errors import KillSwitchActive
    from qus.core.strategy.rules import raw_uses_talib
    from qus.presets import load as load_preset

    if not group.enabled:
        raise ConfigError(f"그룹이 꺼져 있다: {group.name}")

    # 1. 환경 일치
    if group.env != secrets.kis_env:
        raise ConfigError(
            f"환경이 다르다: 그룹 {group.env!r} vs .env 의 KIS_ENV={secrets.kis_env!r}. "
            "환경 전환은 .env 로만 한다 (KIS_NOTES §8)"
        )

    # 2. 실계좌 게이트 (CLAUDE.md 규칙 6)
    if group.env == "live" and not secrets.live_trading_enabled:
        raise ConfigError(
            "실계좌 자동매매가 막혀 있다: LIVE_TRADING_ENABLED=false. "
            ".env 에서 명시적으로 켜야 한다"
        )

    # 3. 킬스위치
    kill = Path(secrets.kill_switch_file)
    if kill.exists():
        raise KillSwitchActive(f"킬스위치가 켜져 있다 ({kill}). 세션을 시작하지 않는다")

    # 4. 매매 기간
    if not group.window_contains(today):
        raise ConfigError(f"오늘({today})은 매매 기간 밖이다: {group.start} ~ {group.end}")

    # 5. 프리셋 검증 — ★ 백테스트 안 된 전략이 자동으로 주문을 내면 안 된다
    #    TF 비교는 **티커별**로 한다. 전략은 자기 TF 가 아닌 봉이 오면 예외이므로
    #    (`Strategy.ensure_tradable`), 여기서 안 막으면 장중에 세션이 죽는다.
    #
    # ★ 우회로: `allow_unvalidated` 를 켜면 검증 기록을 묻지 않는다.
    #    **모의계좌에서만** 켤 수 있다 — `.env` 를 실계좌로 바꾸는 것만으로
    #    검증 안 된 전략이 진짜 돈을 쓰게 되면 안 된다 (CLAUDE.md 규칙 6).
    #    TF 검사는 우회로와 무관하게 계속한다: 그건 성적이 아니라 세션이 장중에
    #    죽느냐의 문제다.
    if group.allow_unvalidated and group.env == "live":
        raise ConfigError(
            "검증 건너뛰기(allow_unvalidated)는 실계좌에서는 쓸 수 없다. "
            "성적을 확인하지 않은 전략에 실제 주문을 맡기는 설정이다 — "
            "모의계좌에서만 켤 것"
        )

    checked: list[dict[str, Any]] = []
    requires_talib: list[str] = []
    unvalidated: list[str] = []
    max_position_pct = getattr(secrets, "max_position_pct", None)
    for ticker in group.tickers:
        for name in ticker.presets:
            preset = load_preset(name, preset_dir)  # 없으면 ConfigError
            if group.allow_unvalidated and not is_validated(preset):
                if name not in unvalidated:
                    unvalidated.append(name)
            elif preset.backtest is None:
                raise ConfigError(
                    f"검증되지 않은 전략이다: {name}. 검증 기록이 있는 프리셋만 "
                    "자동매매에 넣을 수 있다 — 전략 검증 탭에서 자바 결과를 가져올 것. "
                    "확인 없이 돌려 보려면 그룹에 '검증 건너뛰기'를 켤 것(모의계좌 전용)"
                )
            elif not is_validated(preset):
                source = str(preset.backtest.get("source", "")).strip()
                raise ConfigError(
                    f"{name}: 검증 기록의 출처가 '{source or '(없음)'}' 이다. "
                    f"'{_VALID_BACKTEST_SOURCE}' 만 인정한다 — 파이썬 백테스트는 "
                    "없앴고(D-019) 그 시절 기록은 근거가 되지 않는다. "
                    "자바에서 다시 검증해 전략 검증 탭으로 가져올 것"
                )
            if preset.timeframe != ticker.timeframe:
                raise ConfigError(
                    f"{ticker.symbol}: {name} 의 타임프레임({preset.timeframe})이 "
                    f"티커 설정({ticker.timeframe})과 다르다"
                )
            if raw_uses_talib(preset.rules) and name not in requires_talib:
                requires_talib.append(name)
            if not any(c["name"] == name for c in checked):
                checked.append(
                    {
                        "name": name,
                        "label": preset.label,
                        # 우회로로 들어온 프리셋은 기록이 아예 없을 수 있다.
                        "digest": (preset.backtest or {}).get("digest"),
                        "requires_talib": name in requires_talib,
                        "validated": name not in unvalidated,
                    }
                )

    # 5-b. 티커 비율이 리스크 한도를 넘지 않는가 — **축소가 아니라 거부** (D-006)
    #
    # 합계는 보지 않는다. 동시에 다 들고 있어야 하는 것이 아니고, 총노출은
    # `risk.max_gross_exposure_pct` 가 주문 시점에 이미 강제한다. 여기서 또 막으면
    # 같은 규칙이 두 곳에 생겨 서로 다른 답을 낼 수 있다.
    if max_position_pct is not None:
        for ticker in group.tickers:
            if ticker.weight_pct > max_position_pct:
                raise ConfigError(
                    f"{ticker.symbol}: 비율 {ticker.weight_pct}% 가 종목당 한도 "
                    f"{max_position_pct}% 를 넘는다 (config/settings.yaml 의 "
                    "risk.max_position_pct). 설정이 안전장치를 덮지 않는다"
                )

    # 6. 거래소 해석 (④-a)
    exchanges: dict[str, str] = {}
    for symbol in group.symbols:
        exchanges[symbol] = resolve_exchange(symbol).value  # 없으면 ConfigError

    # 7. 웹소켓 구독 상한 (KIS_NOTES §3-3)
    cap = int(getattr(secrets, "kis_ws_max_subscriptions", 15))
    if len(group.symbols) > cap:
        raise ConfigError(
            f"티커가 구독 상한을 넘는다: {len(group.symbols)} > {cap} (KIS_WS_MAX_SUBSCRIPTIONS)"
        )

    # 8. TA-Lib 요구 충족 — 없으면 세션이 장중에 죽는다. 시작 전에 막는다.
    if requires_talib and not talib_installed():
        raise ConfigError(
            f"TA-Lib 이 필요한 프리셋이다: {', '.join(requires_talib)}. "
            "설치되어 있지 않아 세션이 시작 직후 죽는다 — `uv sync --extra talib` 로 "
            "설치할 것"
        )

    return {
        "name": group.name,
        "env": group.env,
        "is_live": group.env == "live" and secrets.live_trading_enabled,
        "presets": checked,
        "requires_talib": requires_talib,
        # ★ 화면·로그가 이걸 띄운다. 검증을 건너뛴 채 도는 세션은 **눈에 보여야
        #   한다** — 조용히 돌면 "검증된 전략으로 4주 돌렸다"고 착각하게 된다.
        "allow_unvalidated": group.allow_unvalidated,
        "unvalidated_presets": unvalidated,
        "symbols": list(group.symbols),
        "tickers": [t.to_dict() for t in group.tickers],
        "exchanges": exchanges,
        "order_types": sorted({t.order_type for t in group.tickers}),
        "timeframes": sorted({t.timeframe for t in group.tickers}),
        "cash": group.cash,
        "window": f"{group.start} ~ {group.end}",
        "single_day": group.is_single_day(),
        "days_left": (group.end - today).days,
        # ★ 오늘 **새로 매수할 수 있는** 티커 (실측 2026-07-30).
        #
        # 게이트 4는 `start <= today <= end` 로 종료일을 포함해 통과시키는데,
        # `SignalPlanner.apply_window` 는 **종료일부터** 새 진입을 막는다(설계이자
        # 테스트로 못 박힌 동작 — 종료일은 정리하는 날이다). 두 판정이 어긋나므로
        # "세션은 떴는데 하루 종일 아무 주문도 안 나가는" 상태가 만들어진다.
        #
        # 막지는 않는다 — 보유가 있으면 그 세션이 청산을 해야 한다. 대신 말해 준다.
        # ★ 켜져 있지만 동작하지 않는 보호 청산 (실측 2026-08-02).
        #   `stop=True` 인데 비율이 없으면 손절은 아무 일도 하지 않는다. 예전에는
        #   그 상태가 화면 어디에도 안 보였고, 사람은 손절이 걸려 있다고 믿었다.
        "stop_without_pct": [
            t.symbol for t in group.tickers if t.exit.stop and t.exit.stop_pct is None
        ],
        "entry_open": [t.symbol for t in group.tickers if today < t.end],
        "entry_closed": [t.symbol for t in group.tickers if today >= t.end],
    }
