# 자바 작업 세션에 넣을 명령어 — 파이썬에 있고 자바에 없는 지표 이식

> 이 파일은 **`D:\USER\Quant_with_java` 에서 열 새 Claude 세션에 붙여넣을 프롬프트**다.
> 파이썬 쪽(`D:\USER\Quant`)이 확인한 목록이라, 여기서 갱신하고 그쪽으로 옮긴다.
>
> 배경: 전략은 **자바에서 고르고**, 집행은 **파이썬에서** 한다. 그래서 자바가 고를 수
> 있는 지표는 파이썬이 전부 표현할 수 있어야 한다. 지금은 파이썬 쪽이 훨씬 많다.

---

## 붙여넣을 프롬프트 (여기부터 끝까지)

```
이 프로젝트(Quant_with_java)의 백테스트 엔진에 기술적 지표를 추가한다.

## 배경

이 프로그램은 "전략을 찾는" 쪽이고, 실제 주문 집행은 별도의 파이썬 프로그램이
한다. 사람이 여기서 백테스트로 전략을 고른 뒤, 같은 전략을 파이썬에 다시 만들어
실행한다. 그래서 **여기서 고를 수 있는 지표는 파이썬이 전부 표현할 수 있어야
한다.** 지금은 반대로 파이썬 쪽에 훨씬 많아서, 여기서 못 고르는 지표가 많다.

파이썬 쪽은 TA-Lib 을 쓴다. 그래서 **TA-Lib 과 같은 함수명·같은 인자·같은 출력**
으로 맞추는 것이 목표다. 이름이 다르면 사람이 옮겨 적을 때 틀린다.

## 지금 자바에 있는 것 (Indicators.java, 13계열)

sma, ema, rsi, atr, macd, bollinger, stoch, roc, cci, obv, adx, highest, lowest

## 추가해야 할 것 1 — TA-Lib 비패턴 함수 (99개 중 없는 것)

아래가 파이썬이 노출하는 전체 목록이다. 이미 있는 것(SMA/EMA/RSI/ATR/MACD/
BBANDS/STOCH/ROC/CCI/OBV/ADX/MAX/MIN)은 **이름과 인자를 TA-Lib 규약에 맞추고**,
없는 것은 새로 구현한다.

ACCBANDS, ACOS, AD, ADOSC, ADD, ADX, ADXR, APO, AROON, AROONOSC, ASIN, ATAN,
ATR, AVGDEV, AVGPRICE, BBANDS, BETA, BOP, CCI, CEIL, CMO, CORREL, COS, COSH,
DEMA, DIV, DX, EMA, EXP, FLOOR, HT_DCPERIOD, HT_DCPHASE, HT_PHASOR, HT_SINE,
HT_TRENDLINE, HT_TRENDMODE, IMI, KAMA, LINEARREG, LINEARREG_ANGLE,
LINEARREG_INTERCEPT, LINEARREG_SLOPE, LN, LOG10, MA, MACD, MACDEXT, MACDFIX,
MAMA, MAX, MAXINDEX, MEDPRICE, MFI, MIDPOINT, MIDPRICE, MIN, MININDEX, MINMAX,
MINMAXINDEX, MINUS_DI, MINUS_DM, MOM, MULT, NATR, OBV, PLUS_DI, PLUS_DM, PPO,
ROC, ROCP, ROCR, ROCR100, RSI, SAR, SAREXT, SIN, SINH, SMA, SQRT, STDDEV,
STOCH, STOCHF, STOCHRSI, SUB, SUM, T3, TAN, TANH, TEMA, TRANGE, TRIMA, TRIX,
TSF, TYPPRICE, ULTOSC, VAR, WCLPRICE, WILLR, WMA

우선순위: 매매에 실제로 쓰이는 것부터.
1순위 WILLR, MFI, SAR, ADXR, AROON, AROONOSC, CMO, MOM, PPO, TRIX, ULTOSC,
       NATR, STOCHRSI, DEMA, TEMA, WMA, TRIMA, KAMA, T3, STDDEV, MIDPRICE
2순위 나머지 (수학 함수 ACOS/SIN/LN 등은 마지막)

## 추가해야 할 것 2 — 캔들패턴 61종

파이썬은 TA-Lib 의 CDL* 61종을 전부 노출한다. 자바에는 하나도 없다.

CDL2CROWS, CDL3BLACKCROWS, CDL3INSIDE, CDL3LINESTRIKE, CDL3OUTSIDE,
CDL3STARSINSOUTH, CDL3WHITESOLDIERS, CDLABANDONEDBABY, CDLADVANCEBLOCK,
CDLBELTHOLD, CDLBREAKAWAY, CDLCLOSINGMARUBOZU, CDLCONCEALBABYSWALL,
CDLCOUNTERATTACK, CDLDARKCLOUDCOVER, CDLDOJI, CDLDOJISTAR, CDLDRAGONFLYDOJI,
CDLENGULFING, CDLEVENINGDOJISTAR, CDLEVENINGSTAR, CDLGAPSIDESIDEWHITE,
CDLGRAVESTONEDOJI, CDLHAMMER, CDLHANGINGMAN, CDLHARAMI, CDLHARAMICROSS,
CDLHIGHWAVE, CDLHIKKAKE, CDLHIKKAKEMOD, CDLHOMINGPIGEON, CDLIDENTICAL3CROWS,
CDLINNECK, CDLINVERTEDHAMMER, CDLKICKING, CDLKICKINGBYLENGTH, CDLLADDERBOTTOM,
CDLLONGLEGGEDDOJI, CDLLONGLINE, CDLMARUBOZU, CDLMATCHINGLOW, CDLMATHOLD,
CDLMORNINGDOJISTAR, CDLMORNINGSTAR, CDLONNECK, CDLPIERCING, CDLRICKSHAWMAN,
CDLRISEFALL3METHODS, CDLSEPARATINGLINES, CDLSHOOTINGSTAR, CDLSHORTLINE,
CDLSPINNINGTOP, CDLSTALLEDPATTERN, CDLSTICKSANDWICH, CDLTAKURI, CDLTASUKIGAP,
CDLTHRUSTING, CDLTRISTAR, CDLUNIQUE3RIVER, CDLUPSIDEGAP2CROWS,
CDLXSIDEGAP3METHODS

출력 규약도 TA-Lib 과 같아야 한다: **패턴 없음 0, 강세 +100, 약세 -100**
(일부 패턴은 방향에 따라 +100/-100 을 모두 낸다).

## 반드시 지킬 것

1. **TA-Lib 과 값이 일치해야 한다.** 이름만 같고 계산이 다르면 자바에서 고른
   전략이 파이썬에서 다른 값을 보게 된다 — 그게 이 작업에서 가장 비싼 실수다.
   가능하면 TA-Lib 자바 바인딩(ta-lib, ta4j 등)을 쓰거나, 직접 구현한다면
   **TA-Lib 의 알려진 값과 비교하는 테스트**를 붙인다. 특히 다음이 갈리기 쉽다:
   - EMA 의 첫 값(SMA seed vs 첫 값 그대로)
   - RSI 의 평활(Wilder 방식)
   - ADX 의 이중 평활, ATR 의 Wilder 평활
   - 워밍업 구간(lookback)에서 무엇을 반환하는가 — TA-Lib 은 그 구간을 비운다
2. **워밍업(lookback)을 함수마다 정확히 노출한다.** 파이썬은 TA-Lib 의 lookback
   을 그대로 써서 "지표가 유효해지는 시점"을 정한다. 여기서 다르면 신호 시점이
   어긋난다.
3. **기존 13계열의 값을 바꾸지 말 것** — 이미 그 값으로 돌린 백테스트가 있다.
   TA-Lib 과 다르다면, 다르다는 사실을 문서에 적고 별도 이름으로 추가한다.
4. **Look-ahead 금지.** 기존 `LookAheadGuard` 규약을 그대로 따른다.
5. **테스트 먼저.** 함수마다 알려진 입력→출력 케이스를 먼저 쓰고 구현한다.

## 작업 순서

한 번에 다 하지 말 것. 이 순서로 하고 각 단계마다 테스트가 통과하면 커밋한다.

1. TA-Lib 값 비교 테스트 하네스부터 (고정 입력 배열 + 기대값 상수)
2. 1순위 함수 21개
3. 캔들패턴 61종
4. 나머지 함수

## 끝나면 알려줄 것

- 추가한 함수 목록과 각각의 lookback
- TA-Lib 과 값이 **다른** 것이 있으면 그 목록과 차이의 이유
- 전략 빌더(UI)에서 그 함수들을 어떻게 고르는지
```

---

## 이 작업이 끝나면 파이썬 쪽에서 할 일

자바가 노출하는 함수명이 TA-Lib 규약과 같아지므로, 사람이 자바에서 고른 전략을
파이썬 전략 빌더에 옮길 때 **이름을 그대로 쓰면 된다** (`kind: "talib"`, `name: "WILLR"`).
이름 매핑표가 필요 없어지는 것이 이 작업의 목적이다.
