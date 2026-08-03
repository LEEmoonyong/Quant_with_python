# 자바 규칙 → 파이썬 표현 대조표

> 전략은 **자바에서 고르고**, 집행은 **파이썬에서** 한다 (D-019).
> 그래서 자바에서 고를 수 있는 것은 파이썬이 전부 표현할 수 있어야 한다.
> 이 문서는 그 대조표이며, **`tests/unit/test_java_parity.py` 가 내용을 검증한다**
> — 표에 적힌 파이썬 표현이 실제로 파싱되지 않으면 테스트가 깨진다.

작성 2026-08-03. 자바 쪽 기준: `frontend/src/config/indicatorSchema.ts` +
`api/service/RuleEngine.java` + `api/service/RuleFactory.java`.

---

## 요약

| 구분 | 개수 | 상태 |
|---|---|---|
| TA-Lib 함수·캔들패턴 (`TALIB:*`) | 179 항목 | ✅ 전부 |
| 차트 패턴 | 20 | ✅ 전부 |
| 지표 조합 규칙 | 39 묶음 | ✅ 전부 |
| 재무 (PER·EPS) | 2 | ⚠️ 되지만 **자바 값이 틀렸다** — 아래 |
| **표현 불가** | **4** | ❌ 아래 참고 |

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
| `PRICE_CLOSES_BELOW_SMA` / `PRICE_BELOW_SMA_EXIT` | `close cross_below sma(20)` |
| `PRICE_CLOSES_BELOW_EMA` | `close cross_below ema(20)` |

### 오실레이터

| 자바 | 파이썬 |
|---|---|
| `RSI` / `RSI_OVERSOLD_REVERSAL` | `rsi(14) < 30` |
| `RSI_CENTERLINE_CROSS_UP` | `rsi(14) cross_above 50` |
| `RSI_DROPS_BELOW` | `rsi(14) < 30` |
| `RSI_OVERBOUGHT_EXIT` | `rsi(14) > 70` |
| `STOCH_K_CROSSES_ABOVE_D` | `stoch.k cross_above stoch.d` |
| `STOCH_OVERSOLD_REBOUND` | `stoch.k cross_above 20` |
| `STOCH_OVERBOUGHT_CROSS` | `stoch.k cross_below 80` |
| `MACD_CROSSES_ABOVE_SIGNAL` | `macd.line cross_above macd.signal` |
| `MACD_BEARISH_CROSS` | `macd.line cross_below macd.signal` |
| `MACD_CROSSES_ABOVE_ZERO` | `macd.line cross_above 0` |
| `MACD_BELOW_ZERO` | `macd.line < 0` |
| `CCI_CROSSES_ABOVE_100` | `talib:CCI cross_above -100` |
| `CCI_CROSSES_ABOVE_ZERO` | `talib:CCI cross_above 0` |
| `CCI_DROPS_BELOW_100` | `talib:CCI cross_below 100` |
| `CCI_DROPS_BELOW_ZERO` | `talib:CCI cross_below 0` |
| `ADX_TREND_STRENGTH` | `adx(14) > 25` |
| `ADX_WEAK_TREND` | `adx(14) < 20` |
| `ROC_TURNS_POSITIVE` | `talib:ROC cross_above 0` |
| `MOMENTUM_ABOVE_THRESHOLD` | `talib:MOM > 0` |

**`CCI_CROSSES_ABOVE_100` 의 기준값은 `-100` 이다.** 이름과 다르다 — 자바
`RuleEngine` 이 `CROSSES_ABOVE, -100` 으로 넘긴다. 이름만 보고 100 으로 적으면
다른 전략이 된다.

### 볼린저

| 자바 | 파이썬 |
|---|---|
| `BOLLINGER_LOWER_REBOUND` | `close cross_above bbands.lower` |
| `BOLLINGER_UPPER_TOUCH` | `close >= bbands.upper` |
| `BB_MEAN_REVERSION` / `BOLLINGER_MEAN_REVERSION_EXIT` | `close cross_above bbands.middle` |

### 돌파 · 거래량

| 자바 | 파이썬 |
|---|---|
| `BREAKOUT` / `DONCHIAN_BREAKOUT` / `N_DAY_BREAKOUT_20` / `PRICE_BREAKOUT_ABOVE_HH` | `close > highest(period=20)` |
| `N_DAY_BREAKOUT_55` | `close > highest(period=55)` |
| `BREAKOUT` + `breakoutConfirmPct=0.5` | `close > highest(period=20, mult=1.005)` |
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

## ❌ 옮길 수 없는 것 4개

### 1. `INSIDE_BAR_BREAKOUT`

```java
insideBar = prev.high < prev2.high && prev.low > prev2.low;
breakout  = curr.close > prev2.high;
```

**직전 1봉과 2봉을 각각** 참조해야 한다. 파이썬 `window` 는 "직전 N봉의 최고/최저"
라 개별 봉을 가리킬 수 없고, 최소 기간도 2다.

### 2. `HIGHER_HIGH_BREAKOUT`

```java
high1 = highest(i - N,     i);
high2 = highest(i - 2N, i - N);
if (high1 <= high2) HOLD;      // 고점이 높아지고 있는가
return close > high1;
```

**서로 다른 오프셋의 구간 두 개**를 비교한다. 파이썬 `window` 는 항상 현재
봉에서 역산하므로 `[i-2N, i-N]` 구간을 가리킬 수 없다.

### 3. `OBV_RISING`

자바는 `OBV_DELTA > 0` — **OBV 의 변화량**이다. 파이썬은 `talib:OBV` 로 OBV 자체는
낼 수 있지만 그 변화량을 만들 방법이 없다 (`talib:ROC` 는 입력이 `close` 고정).

### 4. `BOLLINGER_SQUEEZE_BREAKOUT` · `ATR_EXPANSION_BREAKOUT`

둘 다 `ATR_RATIO > expansionRatio` — **현재 ATR / 과거 ATR 비율**이다. 파이썬에는
두 지표의 비율을 만들 연산자가 없다(조건식에 산술을 넣지 않는 설계).

> `PER`·`EPS` 는 여기서 빠졌다 — 아래 "재무 지표" 절로 옮겼다.

---

## ⚠️ 재무 지표 (PER · EPS) — 되지만 **자바 값과 다르다**

| 자바 | 파이썬 |
|---|---|
| `PER` | `kind="fundamental"`, `per < 15` |
| `EPS` | `kind="fundamental"`, `eps > 5` |

소스는 자바와 같다 — FMP `/stable/income-statement?period=quarter`, `epsDiluted`.
`.env` 의 `FMP_API_KEY` 가 없으면 `require_fundamentals()` 가 시끄럽게 실패한다.

### ★ 자바의 TTM 계산이 틀렸다 (실측 2026-08-03, AAPL)

자바 `FundamentalDataService.toTtm` 은 **연간·분기 EPS 를 한 목록에 섞은 뒤**
연속 4개를 더한다:

| 시점 | 자바 TTM | 무엇을 더했나 |
|---|---|---|
| 2024-09-28 | 23.93 | 연간 4개 |
| 2025-12-27 | 12.34 | 연간 1 + 분기 3 |
| 2026-03-28 | 8.27 | 분기 4개 ✅ |
| 2026-06-27 | 8.73 | 분기 4개 ✅ |

주가 230 이면 PER 이 **9.6 과 26.3** 으로 갈린다. "PER 15 이하" 조건이 거짓으로
참이 되는 구간이 6개 중 4개다.

**파이썬은 분기만으로 계산한다.** 자바에서 PER 조건으로 고른 전략이 있다면
그 검증 결과를 그대로 믿으면 안 된다 — 자바 쪽을 먼저 고쳐야 한다.

### 무료 플랜의 한계

`limit` 이 최대 5 다(6 이상이면 HTTP 402). TTM 에 4분기가 필요하므로 **값이
나오는 시점은 2개**뿐이다. 지금 값이 필요한 **집행에는 충분하지만** 과거 구간
판정에는 거의 쓸 수 없다. 종목에 따라 402 로 아예 못 받기도 한다(그때는 NaN).

### 발표 시차

`date` 는 **회계 분기 말**이지 발표일이 아니다. 실제 발표는 4~6주 뒤라 과거
구간을 판정하면 아직 공시되지 않은 실적을 보게 된다(낙관 편향). 라이브 집행에서는
"지금 API 가 주는 것 = 이미 공시된 것"이라 문제가 없다. **자바도 같다.**

---

## 이 표를 고칠 때

`tests/unit/test_java_parity.py` 의 `CASES` 와 **같이** 고칠 것. 거기 적힌
파이썬 표현이 파싱되지 않으면 테스트가 깨지므로, 표만 고치고 코드를 안 고치면
바로 드러난다.
