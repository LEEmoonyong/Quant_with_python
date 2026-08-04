# 자바 작업 세션에 넣을 명령어 — "파이썬용 규칙 복사" 내보내기

> 이 파일은 **`D:\USER\Quant_with_java` 에서 열 새 Claude 세션에 붙여넣을 프롬프트**다.
>
> 배경: 전략은 자바에서 고르고 **사용자가 파이썬에서 똑같이 다시 만든다** (D-019).
> 그 "똑같이"를 지금은 아무도 확인하지 않는다. 파이썬 쪽은 대조 준비를 마쳤고
> (`service._match_rules`), 자바가 규칙을 내보내 주면 닫힌다.

---

## 붙여넣을 프롬프트 (여기부터 끝까지)

```
전략 화면에 **"파이썬용 규칙 복사"** 기능을 만들어 달라.

## 왜

전략은 여기서 고르고, 사용자가 파이썬 프로그램에서 **손으로 똑같이 다시 만든** 뒤
자동매매를 돌린다. 그런데 그 "똑같이"를 확인하는 것이 아무것도 없다.

실측된 문제(2026-08-04): 여기서 `RSI(14) < 30` 을 보고 파이썬에 `RSI(14) < 70` 로
잘못 적어도, 여기 성적을 그대로 가져다 붙이면 "자바 검증됨 · 수익률 35.2%" 로
표시되고 자동매매 게이트를 통과했다. 임계값 하나가 뒤집히면 정반대 전략이다.

파이썬 쪽은 이미 **대조해서 다르면 거부**하도록 고쳐 뒀다. 여기서 규칙을
기계가 읽을 수 있게 내보내 주면 그 구멍이 닫힌다.

## 무엇을

전략 하나의 진입/청산 규칙을 **파이썬 규칙 JSON** 으로 만들어 클립보드에
복사하는 버튼. 사용자는 그걸 파이썬 화면의 "자바 규칙 JSON" 칸에 붙여넣는다.

## 형식

```json
{
  "entry": [
    {"left":  {"kind": "indicator", "name": "rsi", "args": {"period": 14}},
     "op":    "<",
     "right": {"kind": "const", "value": 30}}
  ],
  "exit": []
}
```

- 각 묶음 안은 **AND** 다 (파이썬에 OR 이 없다)
- `op` 는 `<` `<=` `>` `>=` `cross_above` `cross_below` 중 하나
- 피연산자 `kind` 는 `indicator` `price` `const` `talib` `window` `pattern`
  `candle` `fundamental` 중 하나

## 어떤 규칙을 어떻게 옮기는가

**`D:\USER\Quant\docs\JAVA_RULE_PARITY.md` 에 규칙별 대응표가 전부 있다.**
그 표를 그대로 따르면 된다. 요약하면:

| 자바 | 파이썬 |
|---|---|
| `SMA_CROSSOVER(s, l)` | `sma(s) cross_above sma(l)` |
| `RSI(period, oversold)` | `rsi(period) < oversold` |
| `MACD_CROSSES_ABOVE_SIGNAL` | `macd.line cross_above macd.signal` |
| `CCI_CROSSES_ABOVE_100` | `talib:CCI cross_above **-100**` ← 이름과 다르다 |
| `BREAKOUT(N, confirmPct)` | `close > window:highest(N) mult=(1+pct/100)` |
| `VOLUME(N, minRatio)` | `volume >= window:avg_volume(N) mult=minRatio` |
| `INSIDE_BAR_BREAKOUT` | `high offset=1 < high offset=2` 외 2개 (AND) |
| `HIGHER_HIGH_BREAKOUT(N)` | `highest(N) > highest(N) offset=N` 외 1개 |
| `OBV_RISING(N)` | `talib:OBV > talib:OBV offset=N` |
| `ATR_RATIO(p, lb) > r` | `atr(p) > atr(p) offset=lb mult=r` |
| `TALIB:*` | `kind="talib"`, 이름 그대로. 다중 출력은 `MACD.macdsignal` |
| 차트 패턴 20종 | `kind="pattern"`, 소문자 스네이크. `double_top < 0` |
| `TALIB:CDL*` | `kind="candle"`, 이름 그대로. `CDLDOJI > 0` |
| `PER` / `EPS` | `kind="fundamental"`, `per` / `eps` |

### 자바의 "차이 지표"는 두 피연산자 비교로 편다

자바는 `CLOSE_MINUS_SMA crosses_above 0` 처럼 차이를 만들어 0 과 비교한다.
파이썬은 `close cross_above sma(20)` 으로 쓴다. **같은 판정이다** (`a-b>0` ≡ `a>b`).

같은 요령으로:

- `STOCH_K_MINUS_D x 0` → `stoch.k cross_above stoch.d`
- `EMA_FAST_MINUS_SLOW > 0` → `ema(f) > ema(s)`
- `MACD_HISTOGRAM x 0` → `macd.line cross_above macd.signal`
- `OBV_DELTA > 0` → `OBV > OBV offset=N`
- `ATR_RATIO > r` → `atr > atr offset=lb mult=r`

### `offset` 과 `mult` 은 피연산자 **최상위** 키다

`args` 안이 아니다. `args` 는 종류마다 이름이 정해져 있고 모르는 키를 거부한다.

```json
{"kind": "indicator", "name": "atr", "args": {"period": 14},
 "offset": 10, "mult": 1.5}
```

- `offset` — N봉 전의 값. 0 이상의 정수
- `mult` — 계열에 곱할 배수. `pattern`·`candle`·`const` 에는 쓸 수 없다

### 보호 청산은 규칙이 아니다

`STOP_LOSS` `TAKE_PROFIT` `TRAILING_STOP` `MAX_BARS_HOLDING` `ATR_*`
`CHANDELIER_EXIT` 는 파이썬에서 **티커 설정**이지 규칙이 아니다. **JSON 에 넣지
말 것** — 넣으면 파이썬이 "모르는 지표"로 거부한다. 대신 그 값들을 화면에
따로 보여 주면 사용자가 티커 설정에 옮겨 적을 수 있어 좋다.

## 옮길 수 없는 규칙이 있으면

지금은 없다(대응표의 표현 불가가 0 이다). 그래도 앞으로 자바에만 있는 규칙이
생기면 **조용히 빼지 말고** 복사를 거부하고 그 규칙 이름을 알려 줄 것. 조용히
빠지면 파이썬 대조는 통과하는데 실제로는 다른 전략이 된다 — 이 기능이 막으려는
바로 그 상황이다.

## 확인 방법

1. 아무 전략이나 골라 "파이썬용 규칙 복사"
2. 파이썬 대시보드 → 전략 검증 탭 → "자바 규칙 JSON" 칸에 붙여넣고 가져오기
3. **"규칙 대조됨"** 이 나오면 성공. "규칙이 다르다" 가 나오면 양쪽 규칙이 함께
   찍히므로 어디가 다른지 보인다

## 테스트

규칙 종류마다 JSON 이 기대한 모양으로 나오는지 확인해 달라. 특히:

- `CCI_CROSSES_ABOVE_100` 의 기준값이 **-100** 인지
- `offset`/`mult` 이 `args` 밖에 있는지
- 보호 청산이 JSON 에 안 들어가는지
- 차이 지표(`CLOSE_MINUS_SMA` 등)가 두 피연산자 비교로 펴지는지
```

---

## 파이썬 쪽은 준비돼 있다

- `service._match_rules` — 양쪽을 **같은 파서**에 통과시켜 `RuleSpec` 으로 비교한다.
  표기 차이(`cci`/`CCI`, `offset: 0` 유무, `30`/`30.0`)는 흡수하고 뜻이 다르면 거부한다
- 안 보내면 거부하지 않는다. `rules_matched: false` 로 기록하고 화면이
  **"규칙 대조 안 됨"** 으로 표시한다 — 없는 것을 필수로 만들면 지금 흐름이 막힌다
- 테스트: `tests/unit/test_import_backtest.py` 의 "자바 규칙 대조" 절
