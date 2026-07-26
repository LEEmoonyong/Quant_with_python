# TALIB_FULL_HANDOFF.md — TA-Lib 전 함수 노출 (옵션 B) 인수인계

> **새 세션은 이 파일 + `docs/DECISIONS.md`(특히 D-010·D-015) + `docs/KIS_NOTES.md` 를 먼저 읽는다.**
> 다른 문서와 충돌하면 `docs/DECISIONS.md` 가 우선.
>
> 사용자가 **옵션 B** 를 골랐다: TA-Lib 161개 함수를 **전용 포트**로 전부 노출해
> 전략 빌더에서 조합할 수 있게 한다. numpy 짝은 만들지 않는다.

---

## 0. 지금 상태 (이 작업 시작 시점)

- **테스트 1520개 통과. `bash scripts/check.sh` ALL PASS.**
- `.env` 불변: `KIS_ENV=paper` / `LIVE_TRADING_ENABLED=true`
  ★ **실계좌 게이트는 닫혀 있다** — 둘 다 참이어야 실전인데 `KIS_ENV` 가 `paper` 다.
- 모의계좌 **첫 실주문 완료**(사용자가 대시보드에서 AAPL 1주 @ $330 접수). 그 외 실주문 없음.
- 대시보드가 돈다: `uv run python -m qus.cli web` → http://127.0.0.1:8765
  탭 8개(실전투자·모의투자·차트·전략 만들기·백테스트·데이터·전략·거래소·리포트)

### 지금 조합 가능한 지표는 13개뿐이다 — 그게 이 작업의 이유

`src/qus/core/strategy/rules.py` 의 `_INDICATORS` 가 노출하는 것:

```
sma  ema  rsi  atr  adx
macd.line  macd.signal  macd.hist
bbands.upper  bbands.middle  bbands.lower
stoch.k  stoch.d
```

이것들은 **numpy·talib 두 구현이 1e-9 로 일치**한다(D-010). 그래서
`indicators.impl` 을 바꿔도 백테스트가 갈리지 않는다. 그 보증을 유지하는 비용이
지표당 "numpy 구현 + 교차검증"이고, 그래서 13개에서 멈춰 있다.

사용자는 161개 전부를 원하고, 그 대가로 **numpy 백엔드 포기**를 받아들였다.

---

## 1. 무엇을 만드나 — 옵션 B 의 정의

**`CandlestickSet`(D-015)과 똑같은 패턴**을 지표 전체로 확장한다.

| | numpy 짝 | 포트 | 없으면 |
|---|---|---|---|
| `IndicatorSet` (13개) | 있음, 1e-9 일치 | 기존 | — (항상 동작) |
| `CandlestickSet` (61패턴) | **없음** | 별도 (D-015) | 그 전략만 실패 |
| **`TalibFunctionSet` (161개)** ← 새로 | **없음** | **별도 (이번 작업)** | 그 전략만 실패 |

핵심 원칙 (D-015 를 그대로 따른다):
- `IndicatorSet` 을 **오염시키지 않는다.** "numpy 로 항상 동작한다"는 약속은 유지
- TA-Lib 함수를 쓰는 전략만 `uv sync --extra talib` 를 요구
- `StrategyContext` 에 `None` 일 수 있는 필드로 주입하고, 전략은
  `require_*()` 로 꺼내 **시끄럽게 실패**시킨다

---

## 2. ★ 가장 중요한 발견 — 161개를 하드코딩하지 않아도 된다 ★

`talib.abstract` 가 함수 메타데이터를 전부 준다 (실측 2026-07-26):

```python
from talib import abstract
abstract.Function("CCI").info
# {'name': 'CCI', 'group': 'Momentum Indicators',
#  'input_names': OrderedDict([('prices', ['high','low','close'])]),
#  'parameters': OrderedDict([('timeperiod', 14)]),
#  'output_names': ['real']}
```

여기서 **입력 계열·파라미터·기본값·출력 개수·카테고리**가 전부 나온다. 즉:

- 포트는 **제네릭 한 개**면 된다 (`call(name, ohlcv, args) -> list[list[float]]`)
- 화면의 파라미터 입력칸도 이 메타데이터로 **자동 생성**된다 (지금 캔들·지표에
  이미 쓰는 방식과 같다 — `/api/rules/meta`)
- 새 TA-Lib 버전이 함수를 추가하면 코드 수정 없이 따라온다

### 실측한 함수 분포 (총 161)

| 그룹 | 개수 | 비고 |
|---|---|---|
| Pattern Recognition | 61 | **이미 `CandlestickSet` 이 처리** — 중복 노출 주의 |
| Momentum Indicators | 31 | ADX, CCI, MFI, WILLR, ROC ... |
| Overlap Studies | 18 | BBANDS, EMA, KAMA, SAR ... |
| Math Transform | 15 | ACOS, LN, SQRT ... (전략용으로는 거의 무의미) |
| Math Operators | 11 | ADD, MAX, SUM ... |
| Statistic Functions | 9 | CORREL, LINEARREG, STDDEV ... |
| Cycle Indicators | 5 | HT_* |
| Price Transform | 5 | AVGPRICE, TYPPRICE ... |
| Volatility Indicators | 3 | ATR, NATR, TRANGE |
| Volume Indicators | 3 | AD, ADOSC, OBV |

**출력이 2개 이상인 함수 14개** (MACD, AROON, STOCH, HT_PHASOR, MINMAX ...)
→ 규칙 빌더에서 `이름.출력명` 으로 성분을 골라야 한다 (`MACD.macdsignal`).

**파라미터가 없는 함수 87개** (OBV, TRANGE, HT_* ...) → 인자 칸이 비어야 한다.

---

## 3. 작업 순서

### ① `TalibFunctionSet` 포트 + 구현

- `src/qus/core/ports.py` 에 `TalibFunctionSet(Protocol)` 추가
  (`CandlestickSet` 바로 아래. 같은 성격이므로 나란히 두면 읽기 쉽다)
  ```python
  def names(self) -> list[str]: ...
  def info(self, name: str) -> dict[str, Any]: ...   # 메타데이터 그대로
  def call(self, name: str, *, open_, high, low, close, volume,
           args: Mapping[str, float]) -> list[list[float]]: ...
  ```
- `src/qus/adapters/indicators/talib_functions.py` 에 구현.
  `talib_candles.py` 를 그대로 본떠 쓰면 된다(최상단 `import talib`, 모르는
  이름 거부, 길이 검증, `to_float_array`/`to_out_list` 재사용)
- **Pattern Recognition 61개는 제외한다** — `CandlestickSet` 이 이미 담당한다.
  두 곳에서 같은 함수가 나오면 사용자가 어느 쪽을 쓸지 헷갈린다
- **Math Transform/Operators 를 넣을지 결정**: ACOS·CEIL 같은 것은 전략용으로
  거의 쓰이지 않는다. 넣어도 해롭진 않지만 목록이 100개 넘어가면 화면에서
  찾기 어려워진다. **그룹별 필터를 UI 에 주는 것을 권장**(전부 노출하되 분류)

### ② 규칙 엔진에 연결

`src/qus/core/strategy/rules.py`:
- `Operand.kind` 에 `"talib"` 추가. `name` 은 `CCI` 또는 `MACD.macdsignal`
- `_series()` 가 `ctx.require_talib().call(...)` 로 계열을 얻는다
- **워밍업 계산이 문제다.** 지금 `operand_warmup()` 은 지표별로 손으로 적어 뒀다
  (adx=2p, macd=(slow-1)+(signal-1)+1 ...). TA-Lib 은 `lookback` 을 준다:
  ```python
  abstract.Function("CCI").set_parameters(timeperiod=14).lookback  # → 13
  ```
  **이걸 쓰면 161개 전부 정확히 계산된다.** 손으로 적지 말 것.

  ★ 신뢰할 수 있는 근거(실측 2026-07-26): `lookback` 이 **우리가 손으로 유도해
  둔 값과 정확히 일치한다.**

  | 함수 | `lookback` | 우리가 쓰던 값 |
  |---|---|---|
  | `RSI(14)` | 14 | `period` = 14 ✓ |
  | `ADX(14)` | 27 | `2*period - 1` = 27 ✓ |
  | `MACD(12,26,9)` | 33 | `(slow-1)+(signal-1)` = 33 ✓ |
  | `OBV` | 0 | (파라미터 없음) |

  즉 `spec_warmup()` 의 `+2`(교차 판정용) 규약만 유지하면 그대로 맞는다
- `StrategyContext` 에 `talib_functions: TalibFunctionSet | None` 추가 +
  `require_talib()` (기존 `require_candles()` 와 동일한 모양)
- 두 엔진(`backtest.py`·`live.py`)에 같은 자리·같은 방식으로 배선 (대칭성)

### ③ 화면

- `/api/rules/meta` 가 TA-Lib 함수 목록 + 메타데이터를 함께 준다
  (그룹별로 묶어서. UI 가 카테고리 드롭다운을 만들 수 있게)
- `src/qus/web/page.py` 의 `operandFields()` 에 "TA-Lib 함수" 종류 추가.
  인자 칸은 `info.parameters` 로 자동 생성 — **지금 지표 인자 칸을 만드는
  코드와 같은 방식**이라 그대로 확장하면 된다
- TA-Lib 미설치 환경에서는 그 종류를 **숨기거나 비활성화**한다

### ④ 프리셋 검증 경로

- `qus.presets.create_preset` 은 이미 백테스트를 돌리므로, TA-Lib 함수를 쓴
  규칙이면 백테스트 시점에 자연히 검증된다
- **다만 그룹 실행 시점에 TA-Lib 이 없으면 세션이 죽는다.**
  `qus.groups.check_runnable` 에 "이 프리셋이 TA-Lib 을 요구하는데 설치돼
  있는가" 검사를 추가할 것 (게이트 8번). 지금 게이트 7개는 그 파일 docstring 참고

---

## 4. 반드시 지킬 것

- **`IndicatorSet` 에 손대지 않는다.** 13개의 1e-9 보증이 이 시스템의 근간이다
  (D-010). 새 포트는 별도다
- **`.env` 의 `KIS_ENV=paper` 를 바꾸지 않는다.** 실주문 금지
- 한 태스크 = 테스트 먼저 → 구현 → `bash scripts/check.sh` ALL PASS → 커밋 1개
- core 순수성(D-001): `rules.py` 는 core 다. **`float()` 캐스팅 금지** —
  이번 작업에서 두 번 걸렸다. 받은 숫자를 그대로 쓰고 비교만 한다 (D-007)
- 교차 판정에 **뺄셈을 쓰지 않는다** (`Decimal - float` 은 TypeError).
  부등호만으로 정의된 현재 구현을 유지할 것
- 지표를 추가해도 **전략은 저절로 생기지 않는다.** 사용자가 이 점을 여러 번
  물었다 — 화면 문구에서 "지표"와 "전략"을 분명히 구분할 것

## 5. 열린 결정 (착수 전 사용자에게 물을 것)

1. **Math Transform/Operators(26개)를 노출할지** — ACOS·CEIL 등. 목록만
   길어질 수 있다
2. **기존 13개와 이름이 겹칠 때** — `rsi`(parity 보장) vs `RSI`(TA-Lib 전용).
   대문자/소문자로 구분되지만 헷갈린다. 접두사(`ta.RSI`)를 붙일지
3. **`matype` 파라미터** — BBANDS·STOCH 등이 받는 이동평균 종류(0~8).
   숫자로 노출할지, 이름(SMA/EMA/WMA...)으로 바꿔 보여줄지

## 6. 참고 위치

| 무엇 | 어디 |
|---|---|
| 캔들패턴 포트(본뜰 대상) | `src/qus/core/ports.py` 의 `CandlestickSet`, `src/qus/adapters/indicators/talib_candles.py` |
| 규칙 엔진 | `src/qus/core/strategy/rules.py` |
| 전략 컨텍스트 | `src/qus/core/strategy/context.py` (`require_candles` 참고) |
| 엔진 배선 | `src/qus/engine/backtest.py`·`live.py` 의 `candles=` |
| 대시보드 메타 | `src/qus/web/service.py` 의 `rule_meta()` |
| 화면 조립 UI | `src/qus/web/page.py` 의 `operandFields()`·`wireCondRow()` |
| 프리셋/그룹 | `src/qus/presets.py`, `src/qus/groups.py` |
| 관련 결정 | `docs/DECISIONS.md` D-010(TA-Lib optional), D-015(캔들 별도 포트) |

## 7. 이 작업이 끝나면 D-016 다음 번호로 ADR 을 남길 것

현재 `docs/DECISIONS.md` 는 **D-016 까지** 있다. 새 결정은 **D-017**.
내용: "TA-Lib 전 함수를 별도 포트로 노출한다. numpy 짝을 만들지 않으며,
그 함수를 쓰는 전략은 TA-Lib 필수. `IndicatorSet` 의 1e-9 보증은 13개에 한정."

---

## 8. 새 세션 첫 프롬프트

```
@CLAUDE.md @docs/DECISIONS.md @docs/TALIB_FULL_HANDOFF.md 를 읽어라.

TA-Lib 161개 함수를 전략 빌더에서 쓸 수 있게 하는 작업(옵션 B)을 시작한다.
TALIB_FULL_HANDOFF.md §3 의 순서대로 ① 포트+구현부터 처리해라.

규칙:
- 테스트 먼저 작성 → 통과 → bash scripts/check.sh ALL PASS 여야 커밋.
- 한 단계(①~④)만 끝내고 멈춰라.
- IndicatorSet(기존 13개)은 건드리지 마라. 1e-9 보증을 깨면 안 된다.
- .env 의 KIS_ENV=paper 는 건드리지 않는다. 실주문 금지.
- §5 의 열린 결정 3개는 착수 전에 나에게 물어봐라.
```
