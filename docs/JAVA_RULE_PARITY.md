# 자바 규칙 → 파이썬 표현 대조표

> 전략은 **자바에서 고르고**, 집행은 **파이썬에서** 한다 (D-019).
> 그래서 자바에서 고를 수 있는 것은 파이썬이 전부 표현할 수 있어야 한다.
> 이 문서는 그 대조표이며, **`tests/unit/test_java_parity.py` 가 내용을 검증한다**
> — 표에 적힌 파이썬 표현이 실제로 파싱되지 않으면 테스트가 깨진다.

작성 2026-08-03, **2026-08-04 정정**. 자바 쪽 기준:
`frontend/src/config/indicatorSchema.ts` + `api/service/RuleEngine.java` +
`api/service/RuleFactory.java` + 각 `backtest/rule/*.java`.

> ⚠️ **2026-08-04 정정**: 이 표의 조건 7곳이 틀려 있었다. 처음 만들 때 규칙
> **이름**과 `RuleEngine` 의 한 줄만 보고 적었고, 각 Rule 클래스의 `evaluate()`
> 를 열어 보지 않았다. 자바 쪽 내보내기(`PythonRuleExporter`)를 만들면서
> 드러났다. 아래 "이름만 보고 적으면 틀리는 것들" 절에 전부 모아 뒀다.
>
> **표를 보고 옮겨 적는 것만으로는 안전하지 않다.** 자바의 "파이썬용 규칙 복사"
> 로 뽑은 JSON 을 가져오기에 붙여넣어 **대조받는 것**이 유일하게 확실한 방법이다.

---

## 요약

| 구분 | 개수 | 상태 |
|---|---|---|
| TA-Lib 함수·캔들패턴 (`TALIB:*`) | 179 항목 | ✅ 전부 |
| 차트 패턴 | 20 | ✅ 전부 |
| 지표 조합 규칙 | 39 묶음 | ✅ 전부 |
| 재무 (PER·EPS) | 2 | ✅ 자바와 값 일치 (2026-08-03 양쪽 수정 완료) |
| **표현 불가** | **0** | ✅ `offset` 으로 전부 닫혔다 |

## 자바가 쓰는 표현 방식과의 차이

자바는 **차이 지표**를 만들어 0 과 비교한다(`CLOSE_MINUS_SMA`,
`STOCH_K_MINUS_D`, `EMA_FAST_MINUS_SLOW`, `MACD_HISTOGRAM`). 파이썬은 두
피연산자를 직접 비교하므로 같은 뜻이 더 짧게 적힌다:

```
자바   CLOSE_MINUS_SMA  crosses_above  0
파이썬 close            cross_above    sma(period=20)
```

**같은 판정이다.** `a - b > 0` 과 `a > b` 는 같고, 이 모듈은 뺄셈을 하지 않아
`Decimal`/`float` 을 섞어도 정확하다 (D-007).

---

## ✅ 옮길 수 있는 것

### 추세 · 이동평균

| 자바 | 파이썬 |
|---|---|
| `SMA_CROSSOVER` / `MA_CROSSOVER` | `sma(5) cross_above sma(20)` |
| `MA_CROSS_DOWN` | `sma(5) cross_below sma(20)` |
| `EMA_CROSSOVER` | `ema(5) cross_above ema(20)` |
| `EMA_CROSS_DOWN` | `ema(5) cross_below ema(20)` |
| `GOLDEN_CROSS` | `sma(50) cross_above sma(200)` |
| `EMA_50_200_ALIGN` | `ema(50) > ema(200)` |
| `PRICE_CROSSES_ABOVE_SMA` | `close cross_above sma(20)` |
| `PRICE_CROSSES_ABOVE_EMA` | `close cross_above ema(20)` |
| `PRICE_ABOVE_SMA` / `PRICE_ABOVE_MA_TREND` | `close > sma(200)` |
| `PRICE_CLOSES_BELOW_SMA` / `PRICE_BELOW_SMA_EXIT` | `close < sma(20)` |
| `PRICE_CLOSES_BELOW_EMA` | `close < ema(20)` |

### 오실레이터

| 자바 | 파이썬 |
|---|---|
| `RSI` / `RSI_OVERSOLD_REVERSAL` (되돌림 **기본 켜짐**) | `rsi(14) cross_above 30` **AND** `rsi(14) < 70` |
| `RSI` (`requireRebound: false`) | `rsi(14) <= 30` |
| `RSI_CENTERLINE_CROSS_UP` | `rsi(14) cross_above 50` |
| `RSI_DROPS_BELOW` | `rsi(14) cross_below 30` |
| `RSI_OVERBOUGHT_EXIT` | `rsi(14) >= 70` |
| `STOCH_K_CROSSES_ABOVE_D` | `stoch.k cross_above stoch.d` |
| `STOCH_OVERSOLD_REBOUND` | `stoch.k cross_above 20` |
| `STOCH_OVERBOUGHT_CROSS` | `stoch.k cross_below stoch.d` |
| `MACD_CROSSES_ABOVE_SIGNAL` | `macd.line cross_above macd.signal` |
| `MACD_BEARISH_CROSS` | `macd.line cross_below macd.signal` |
| `MACD_CROSSES_ABOVE_ZERO` | `macd.line cross_above 0` |
| `MACD_BELOW_ZERO` | `macd.line < 0` |
| `CCI_CROSSES_ABOVE_100` | `talib:CCI cross_above -100` |
| `CCI_CROSSES_ABOVE_ZERO` | `talib:CCI cross_above 0` |
| `CCI_DROPS_BELOW_100` | `talib:CCI < 100` |
| `CCI_DROPS_BELOW_ZERO` | `talib:CCI < 0` |
| `ADX_TREND_STRENGTH` | `adx(14) > 25` |
| `ADX_WEAK_TREND` | `adx(14) < 20` |
| `ROC_TURNS_POSITIVE` | `talib:ROC cross_above 0` |
| `MOMENTUM_ABOVE_THRESHOLD` | `talib:MOM > 0` |

### ★ 이름만 보고 적으면 틀리는 것들

전부 자바 원본(`RuleEngine`·각 Rule 클래스)에서 확인한 값이다.

| 자바 | 함정 |
|---|---|
| `CCI_CROSSES_ABOVE_100` | 기준값이 **-100** 이다. `RuleEngine` 이 `CROSSES_ABOVE, -100` 을 넘긴다 |
| `RSI` (진입) | **되돌림이 기본**이라 조건이 **둘**이다. `rsi < 30` 한 줄로 적으면 자바가 사지 않는 자리에서 산다 |
| `STOCH_OVERBOUGHT_CROSS` | 80 이 아니라 **%D** 와 비교한다 (`STOCH_K_MINUS_D` x↓ 0) |
| `PRICE_CLOSES_BELOW_*` · `CCI_DROPS_BELOW_*` | **교차가 아니라 단순 비교**(`LT`)다. 교차는 한 번만, 비교는 유지되는 내내 참이다 |
| `RSI_OVERBOUGHT_EXIT` · `BOLLINGER_UPPER_TOUCH` | 경계가 `>=` 다 |
| `RSI` (되돌림 끔) | 경계가 `<=` 다 |
| `BREAKOUT` (`useCloseOnly`) | **저항선이 낮아지지 않았을 것**도 함께 본다 (조건 2개) |
| `breakoutConfirmPct` | 자바가 `resistance * (1 + pct)` 로 쓴다 — **100 으로 나누지 않는다.** `0.5` 는 0.5% 가 아니라 **50%** 이고 경계는 `>=` 다 |

### 볼린저

| 자바 | 파이썬 |
|---|---|
| `BOLLINGER_LOWER_REBOUND` | `close cross_above bbands.lower` |
| `BOLLINGER_UPPER_TOUCH` | `close >= bbands.upper` |
| `BB_MEAN_REVERSION` / `BOLLINGER_MEAN_REVERSION_EXIT` | `close cross_above bbands.middle` |

### 돌파 · 거래량

| 자바 | 파이썬 |
|---|---|
| `BREAKOUT` / `DONCHIAN_BREAKOUT` / `N_DAY_BREAKOUT_20` / `PRICE_BREAKOUT_ABOVE_HH` | `close > highest(20)` **AND** `highest(20) >= highest(21)` |
| `N_DAY_BREAKOUT_55` | `close > highest(55)` **AND** `highest(55) >= highest(56)` |
| `BREAKOUT` + `breakoutConfirmPct=0.5` | `close >= highest(20) mult=1.5` |
| `BREAKOUT_FAILURE` / `DONCHIAN_BREAKDOWN` | `close < lowest(period=20)` |
| `VOLUME` / `VOLUME_SPIKE_BREAKOUT` | `volume >= avg_volume(period=20, mult=1.5)` |

`highest`/`lowest`/`avg_volume` 은 **현재 봉을 제외한** 직전 N봉이다 — 자바
`Indicators.highest(bars, i - period, i)` 및 `VolumeFilter` 의 루프와 같은 구간.

### 패턴

| 자바 | 파이썬 |
|---|---|
| 차트 패턴 20종 (`DOUBLE_TOP` 등) | `kind="pattern"`, 예: `double_top < 0` |
| TA-Lib 캔들패턴 61종 (`TALIB:CDLDOJI` 등) | `kind="candle"`, 예: `CDLDOJI > 0` |
| TA-Lib 비패턴 99함수 | `kind="talib"` |

성립하면 `±100` 이라 **`const 0` 과 비교**한다. 강세는 `> 0`, 약세는 `< 0`.

### 보호 청산 (규칙이 아니라 **티커 설정**이다)

| 자바 | 파이썬 (`TickerConfig.exit`) |
|---|---|
| `STOP_LOSS` | `stop_pct` |
| `TAKE_PROFIT` | `take_profit_pct` |
| `TRAILING_STOP` | `trailing_pct` |
| `MAX_BARS_HOLDING` | `max_bars_held` |
| `ATR_STOP` | `atr_period` + `atr_stop_mult` |
| `ATR_TRAILING_STOP` | `atr_period` + `atr_trailing_mult` |
| `CHANDELIER_EXIT` | `atr_period` + `chandelier_mult` |

**ATR 배수는 퍼센트가 아니다.** 화면에서 `2` 는 "ATR 의 2배"다.

자바가 `Math.max` 로 끌어올리는 값(기간 2 미만, 트레일링 배수 0.5 미만)은
여기서 **거부한다** — 조용히 다른 값으로 도는 것보다 낫다 (D-006).

---

## ★ `offset`·`mult` — 못 옮기던 4개가 이것으로 닫혔다

못 옮기던 것들의 공통점은 **개별 과거 봉을 가리킬 방법이 없다**는 것이었다.
피연산자에 두 속성을 더해서 전부 풀린다:

- `offset` — **N봉 전의 값**을 쓴다 (0 이면 현재 봉)
- `mult` — 계열에 곱할 배수 (1 이면 그대로)

**`args` 가 아니라 피연산자 최상위 키다.** `args` 는 종류마다 이름이 정해져 있고
모르는 키를 거부하므로, 공통 속성을 거기 섞으면 종류마다 예외를 뚫어야 한다.

```json
{"kind": "indicator", "name": "atr", "args": {"period": 14},
 "offset": 10, "mult": 1.5}
```

| 자바 | 파이썬 |
|---|---|
| `INSIDE_BAR_BREAKOUT` | `high[-1] < high[-2]` AND `low[-1] > low[-2]` AND `close > high[-2]` |
| `HIGHER_HIGH_BREAKOUT` | `highest(N) > highest(N)[-N]` AND `close > highest(N)` |
| `OBV_RISING` (`OBV_DELTA > 0`) | `OBV > OBV[-5]` |
| `BOLLINGER_SQUEEZE_BREAKOUT` · `ATR_EXPANSION_BREAKOUT` (`ATR_RATIO > r`) | `atr(14) > atr(14)[-10] × r` |

**뺄셈·나눗셈을 조건식에 넣지 않고 전부 부등호로 표현된다.** `a - b > 0` 은
`a > b` 이고, `a / b > r` 은 (b > 0 일 때) `a > b × r` 이다.

### 제약

- `offset` 은 **0 이상의 정수**다. 음수는 미래 봉을 가리키는 셈이라 거부한다
- `offset` 만큼 **워밍업이 늘어난다** — 없는 값으로 신호를 내면 안 된다
- `mult` 은 `pattern`·`candle`·`const` 에 쓸 수 없다. 패턴은 `±100` 이라 배수가
  뜻이 없고, 상수는 값을 직접 고치면 된다

---

## ⚠️ 재무 지표 (PER · EPS) — 되지만 **자바 값과 다르다**

| 자바 | 파이썬 |
|---|---|
| `PER` | `kind="fundamental"`, `per < 15` |
| `EPS` | `kind="fundamental"`, `eps > 5` |

소스는 자바와 같다 — FMP `/stable/income-statement?period=quarter`, `epsDiluted`.
`.env` 의 `FMP_API_KEY` 가 없으면 `require_fundamentals()` 가 시끄럽게 실패한다.

### TTM 규칙 (양쪽 같다)

- 그 시점까지 분기가 4개 이상이면 → **최근 4개의 합**
- 아니면 → 그 시점 이하의 가장 최근 **연간 EPS 를 그대로**

**연간은 더하지 않는다.** 연간 EPS 는 그 회계연도의 TTM 값 자체라, 4개를 더하면
4년치가 되어 실제의 4배가 된다.

### 발표 시차 45일

`date` 는 **회계 분기 말**이지 발표일이 아니다. 실적은 보통 4~6주 뒤에 공시되므로
`결산일 + 45일` 부터 "시장이 알 수 있었다"고 본다.

파이썬 `_REPORT_LAG_DAYS` 와 자바 `FundamentalSeries.REPORT_LAG_DAYS` 가 **같은
값이어야 한다.** 갈리면 분기 말 직후 45일 동안 두 프로그램이 다른 EPS 를 본다.

### 실측 대조 (AAPL, 주가 230 고정)

| 시점 | EPS(TTM) | PER | 근거 |
|---|---|---|---|
| 2021-12-01 | 5.61 | 41.0 | 연간 폴백 |
| 2025-01-01 | 6.08 | 37.8 | 연간 폴백 |
| 2026-07-01 | 8.27 | 27.8 | 분기 4개 합 |
| 2026-09-01 | 8.73 | 26.3 | 분기 4개 합 |

파이썬 실제 API 호출 결과이며 자바 `FundamentalDataServiceTest` 가 고정한 값과
같다. `tests/unit/test_fundamentals.py::test_자바_기대표와_같은_값이_나온다` 가
9개 시점 전부를 못박는다.

### 무료 플랜의 한계

`limit` 이 최대 5 다(6 이상이면 HTTP 402). 분기는 5개뿐이라 분기 합이 나오는
시점은 2개이고 그 앞은 연간 폴백 구간이다. 종목에 따라 402 로 아예 못 받기도
한다(그때는 NaN).

### 과거 결함 기록

2026-08-03 이전 자바는 연간·분기를 한 목록에 섞어 연속 4개를 더했다. AAPL PER 이
9.6(실제 26.3)으로 나와 "PER 15 이하" 조건이 거짓으로 참이 됐다. 양쪽 다 고쳤고
`docs/JAVA_TTM_FIX_TASK.md` 에 경위가 있다. **그 이전에 PER 조건으로 고른 전략은
다시 검증해야 한다.**

---

## ★ 옮겨 적기가 맞는지 확인하는 법

이 표대로 옮겼는지는 **사람이 확인할 수 없다.** 임계값 하나(30 → 70)가 뒤집히면
정반대 전략이 되는데 화면에는 "자바 검증됨"으로 뜬다.

그래서 검증 결과를 가져올 때 **자바 규칙 JSON 을 함께 붙여넣으면 대조한다**
(`service._match_rules`). 다르면 거부하고 양쪽 규칙을 나란히 보여 준다:

    자바 규칙과 이 전략의 규칙이 다르다. 옮겨 적기가 틀렸거나 자바에서 다른
    전략을 복사한 것이다. [파이썬] entry[rsi(period=14) < 70] exit[]
    / [자바] entry[rsi(period=14) < 30] exit[]

표기 차이(`cci`/`CCI`, `offset: 0` 유무, `30`/`30.0`)는 흡수한다 — 양쪽을 **같은
파서**에 통과시켜 `RuleSpec` 으로 비교하기 때문이다.

붙여넣지 않으면 거부하지는 않지만 `rules_matched: false` 로 기록되고 화면이
**"규칙 대조 안 됨"** 으로 표시한다.

### ★ 더 나은 방법 — 아예 옮겨 적지 않는다

전략 검증 탭에서 **"➕ 자바 규칙으로 새 전략 만들기"** 를 고르고 규칙 JSON 을
붙여넣으면, 그 JSON 으로 **전략이 바로 만들어진다.** 손으로 옮기는 단계가 없으니
오타가 날 자리도 없다 — 비교해서 잡는 것보다 틀릴 자리를 없애는 편이 낫다.

이때 필요한 것은 **이름과 TF** 뿐이다. TF 는 규칙 JSON 에 없고(전략의 속성이며
티커 설정의 TF 와 같아야 그룹이 시작된다) 손절은 기본 5% 다.

보호 청산(손절·익절·트레일링·ATR·보유기간)은 규칙이 아니라 **티커 설정**이라
만들어지지 않는다. 자바 내보내기가 그것들을 따로 보여 주므로 그룹 화면에서
옮겨 적는다.

자바 쪽 "파이썬용 규칙 복사" 는 `docs/JAVA_RULE_EXPORT_TASK.md` 의 프롬프트로 만든다.

---

## 이 표를 고칠 때

`tests/unit/test_java_parity.py` 의 `CASES` 와 **같이** 고칠 것. 거기 적힌
파이썬 표현이 파싱되지 않으면 테스트가 깨지므로, 표만 고치고 코드를 안 고치면
바로 드러난다.
