# TALIB_FULL_HANDOFF.md — TA-Lib 전 함수 노출 (옵션 B) 인수인계

> ## ✅ 이 작업은 끝났다 (2026-07-26). ①~④ 전부 완료.
>
> **결정과 이유는 `docs/DECISIONS.md` 의 D-017 로 옮겼다 — 그쪽이 정본이다.**
> 이 파일은 진행 기록으로 남긴다(§5-1 에 단계별로 무엇을 왜 그렇게 했는지 있다).
> 새 세션이 TA-Lib 관련 결정을 알아야 하면 **D-017 을 먼저 읽을 것.**
>
> 결과: 비패턴 **99함수** 노출(161 - 패턴 61 - `MAVP` 1), 테스트 1620개,
> `bash scripts/check.sh` ALL PASS, 그룹 게이트 8개.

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

## 5. 열린 결정 — **닫혔다 (2026-07-26, 사용자 확정)**

1. **Math Transform/Operators 노출** → **전부 노출하고 그룹으로 필터한다.**
   그룹 이름으로 자르면 `MAX`/`MIN`/`SUM`/`MINMAX`(돈치안 채널 재료, `(close,
   timeperiod)` 를 받는다)까지 같이 날아간다. 이상한 건 `ADD`/`DIV`/`MULT`/`SUB`
   넷뿐이고 그것도 입력이 `high`/`low` 로 고정된 것이지 무해하다. 목록 길이는
   화면 문제이므로 `info()["group"]` 을 실어 보내 UI 가 분류한다.
2. **이름 규칙** → **TA-Lib 이름 그대로** (`RSI`, `MACD.macdsignal`).
   `Operand.kind` 가 `"indicator"`/`"talib"` 로 이미 갈리므로 프리셋에서 애매해질
   자리가 없다. `ta.` 접두사를 붙이면 `.` 이 네임스페이스와 출력 성분 두 의미를
   갖게 되어 파서와 UI 가 둘 다 나눠 읽어야 한다.
3. **`matype`** → **저장은 정수, 메타데이터에 이름표 동봉.**
   `info()["param_enums"]["matype"]` 이 `{"value","short","label"}` 리스트를 준다
   (`{"value":1,"short":"EMA","label":"Exponential Moving Average"}`). 저장 형식은
   TA-Lib 계약 그대로고, 친절함은 ③단계의 화면에만 둔다.

### 추가로 확정된 것 — `MAVP` 제외

패턴 61개를 빼면 100개인데 그중 `MAVP` 는 **OHLCV 에 없는 `periods` 계열**을
입력으로 요구한다(실측: `input_arrays parameter missing required data key:
periods`). 봉마다 다른 기간 배열을 만들 수 없으므로 제네릭 호출로는 부를 수 없다.
→ **노출은 99개.** 161 - 61 - 1 = 99.

---

## 5-1. 진행 상황

### ① `TalibFunctionSet` 포트 + 구현 — **완료** (2026-07-26)

- `src/qus/core/ports.py` 의 `TalibFunctionSet(Protocol)` — `CandlestickSet` 바로 아래.
  메서드 4개: `names()` / `info(name)` / `lookback(name, args)` / `call(...)`.
  `lookback` 을 ①에 포함시켰다 — ②의 워밍업 계산이 이걸 쓰는데, 포트를 나중에
  늘리면 `docs/ARCHITECTURE.md` §4 를 두 번 고쳐야 한다
- `src/qus/adapters/indicators/talib_functions.py` 의 `TalibFunctions` — 지표 공식이
  한 줄도 없다. 전부 `talib.abstract` 메타데이터로 돈다
- `docs/ARCHITECTURE.md` §4 에 시그니처 추가 (`CandlestickSet` 이 문서에서 빠져
  있던 것도 같이 채웠다)
- 테스트 40개 (`tests/unit/test_talib_functions.py`) + `test_ports.py` 에 포트 2개 등록

**검증된 사실 (실측):**
- `lookback` 이 우리가 손으로 유도해 둔 값과 일치 — RSI(14)=14, ADX(14)=27,
  MACD(12,26,9)=33, CCI(14)=13, OBV=0. 테스트로 고정해 뒀다
- 99개 전부 기본 인자로 돌고, 출력 개수·길이가 메타데이터와 일치한다
- `RSI` 를 `NumpyIndicators.rsi` 와 대조해 1e-9 이내 일치 — 제네릭 경로가 "그럴듯한
  다른 계열"을 돌려주지 않는지 확인하는 지점이다 (`IndicatorSet` 은 건드리지 않았다)

**함정 3개 (구현에 주석으로 남겼다):**
| 함정 | 내용 |
|---|---|
| 반환 형태 | 단일 출력은 `ndarray`, 다중 출력은 `list[ndarray]` 로 온다. 포트는 항상 `list[list[float]]` 로 감싼다 — 호출부가 함수마다 분기하면 출력이 1→2개로 바뀔 때 조용히 어긋난다 |
| int 파라미터 | `set_parameters(timeperiod=14.0)` 은 `TypeError` 다. JSON 왕복의 `14.0` 은 받고 `14.7` 은 **거부한다**(절삭하면 넣은 값과 도는 값이 달라진다) |
| 범위 위반 | `RSI(timeperiod=1)` 은 `set_parameters` 를 **통과하고** `lookback` 이 `-1` 이 되며, 실패는 호출 시점에 raw `Exception` 으로 터진다. 음수 lookback 을 거부하고 예외를 `ValidationError` 로 변환한다 |

### ② 규칙 엔진 연결 — **완료** (2026-07-26)

- `src/qus/core/strategy/rules.py`: `Operand.kind` 에 `"talib"` 추가. `name` 은
  `CCI` 또는 `MACD.macdsignal`. 함수명은 대문자, 출력 성분은 소문자로 정규화한다
  (`split_talib_name`) — 사용자가 어느 쪽으로 적어도 프리셋이 갈리지 않는다
- `parse_operand(raw, talib=...)`: 포트를 주면 **함수명·출력 성분·인자 이름까지**
  조립 시점에 검증한다. 주지 않으면 구조만 본다(미설치 기계에서 프리셋을 못 읽으면
  안 된다). 이름·인자 유효성은 실행 시점에 어댑터가 다시 거부한다
- `operand_warmup(op, talib=...)`: TA-Lib 은 `lookback` 을 그대로 쓴다.
  `talib` 이 없으면 어림값을 쓰지 않고 **실패한다**
- `StrategyContext`: `talib_functions: TalibFunctionSet | None` + `require_talib()`
  + `volumes()`(거래량 함수 입력용)
- 두 엔진(`backtest.py`·`live.py`)의 **같은 자리**에 `talib_functions=` 추가

**★ 여기서 설계를 한 번 뒤집었다 (기존 테스트가 잡아줬다):**

처음에 `Strategy.__init__` 에 `talib_functions=` 를 추가했더니
`test_전략은_브로커나_피드를_받지_않는다`(생성자 시그니처를 `(params, timeframe)` 로
고정하는 가드레일, ARCHITECTURE §5)가 실패하고, `__init__` 을 정의한 모든 전략이
`TypeError` 로 깨졌다. 정작 그 인자를 쓰는 것은 `RuleStrategy` 하나다.

→ **베이스는 건드리지 않는다.** 필요한 전략만 자기 생성자에 받고,
`Strategy.wants_talib_functions: ClassVar[bool]`(기본 `False`, `RuleStrategy` 만
`True`)을 보고 구성 지점이 넘길지 결정한다. `inspect.signature` 대신 플래그를 쓴
이유는 의도가 드러나기 때문이다.

**왜 생성자와 ctx 두 경로가 다 필요한가:** `warmup_bars` 는 `__init__` 에서
확정되는데(엔진이 프리로드 개수를 정할 때 읽는다) TA-Lib 워밍업은 어댑터만 아는
`lookback` 이고 core 는 talib 을 import 할 수 없다(D-001). ctx 는 봉이 흐를 때
생기므로 그때는 늦다. **평가 시점의 접근은 `ctx.require_talib()`,** 생성자로 받은
것은 워밍업 계산 전용이다. 둘이 같은 객체를 가리키게 하는 것은 구성 지점의 책임이다.

**구성 지점 3곳 배선 완료:** `cli.py` 의 `_make_talib()`(전략 생성·backtest·live),
`cli.py` 의 그룹 경로(`RuleStrategy` 직접 생성), `web/service.py` 의
`optional_talib()`(전략 생성·엔진·`create_preset` 의 규칙 검증).

**테스트 38개 추가** (`tests/unit/test_rule_talib.py` 33 + `test_strategy_context.py` 4
+ 배선 대칭성). 가짜 `TalibFunctionSet` 으로 배선을 검증하고(TA-Lib 없이도 돈다),
파일 끝의 `importorskip` 구역에서 실제 TA-Lib 과의 연결을 따로 본다.

**함정:** 기존 지표의 "인자는 1 이상" 규칙을 TA-Lib 에 적용하면 안 된다 —
`matype=0` 은 SMA 를 뜻하는 유효한 값이다. 범위 판정은 어댑터가 한다.

### ③ 화면 — **완료** (2026-07-26)

**②가 남긴 결정을 닫았다: 메타는 `service.py` 에서 합친다.** `core` 의
`available_indicators()` 는 그대로 두었다 — core 는 talib 을 모르고(D-001) 알 필요도
없다. 어댑터를 아는 것은 웹 계층이다.

- `src/qus/web/service.py` 의 `rule_meta()` 에 `talib` 구역 추가:
  `{"available": bool, "groups": [...], "functions": [info, ...]}`.
  **`available` 을 목록과 따로 두는 이유**: 화면이 종류 자체를 숨길 근거가 필요하다.
  목록만 비우면 "TA-Lib 함수"를 골랐는데 빈 드롭다운이 남고, 사용자는 설치가 안 된
  것인지 함수가 없는 것인지 알 수 없다
- 함수는 **평평한 목록 + 그룹 이름 목록**으로 준다. 화면이 카테고리 드롭다운으로
  걸러 쓰므로, 서버가 미리 묶으면 같은 데이터를 두 형태로 들고 있게 된다
- `src/qus/web/page.py`: 종류에 "TA-Lib 함수" 추가(미설치면 **아예 내놓지 않는다**).
  칸 3개(그룹 → 함수 → 출력 성분)와 인자 칸이 메타데이터로 자동 생성된다.
  기존 `indicator` 쪽은 기본값을 코드에 박아 두지만(`period → 20`), TA-Lib 쪽은
  **실물 기본값**이 메타데이터에 있어 추측하지 않는다
- `matype` 은 `param_enums` 로 **이름 드롭다운**(SMA/EMA/...)이 되고 저장은 정수다
- 출력이 1개면 성분 칸을 숨기고 이름에 붙이지 않는다. 2개 이상이면 반드시 붙인다

**실측 확인 (대시보드를 실제로 띄워 조작했다):** 99함수/9그룹, `CDL*` 0개,
CCI → `{kind:"talib", name:"CCI", args:{timeperiod:14}}`,
MACD → `MACD.macdsignal`, BBANDS 의 matype 이 `SELECT`(SMA~T3)이고 payload 는 `0`,
OBV 는 인자 칸이 빈다. 콘솔 오류 없음.

**★ JS 문법 가드를 하나 더 붙였다.** 기존 `test_JS_문자열에_생짜_개행이_없다` 는
따옴표 개수를 세는 휴리스틱이라 **양방향으로 틀린다** — 이번에 줄바꿈된 템플릿
리터럴(유효한 JS)이 홀수로 걸렸고, 반대로 괄호 불일치는 못 잡는다. `node --check` 로
진짜 파서를 돌리는 `test_JS_가_실제로_파싱된다` 를 추가했다(node 없으면 skip).
휴리스틱 쪽은 지우지 않았다 — 실패 줄을 바로 알려주고 node 없이도 돈다.

**④를 시작할 때 알아야 할 것:** `qus.presets.create_preset` 경로는 이미 검증된다
(테스트 4개 추가: TA-Lib 규칙 저장·다중 출력·이름 오타 거부·성분 없는 다중 출력 거부).
남은 것은 §4 의 **게이트 8번**뿐이다 — `qus.groups.check_runnable` 에 "이 프리셋이
TA-Lib 을 요구하는데 설치돼 있는가"를 더한다. 프리셋 규칙에서 TA-Lib 사용 여부를
알아내려면 `rules` 를 훑어 `kind == "talib"` 인 피연산자를 찾으면 된다
(`parse_rules` 를 talib 없이 불러도 구조는 통과하므로 파싱 결과를 봐도 된다).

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

## 7. ADR — **작성 완료: `docs/DECISIONS.md` 의 D-017**

확정된 결정·표기 규약·실측으로 잡은 함정이 전부 거기 있다. 이 파일과 충돌하면
D-017 이 정답이다 (DECISIONS.md 가 다른 문서를 덮어쓴다).

### ④ 프리셋·그룹 검증 경로 — **완료** (2026-07-26)

- `create_preset` 경로는 ③에서 이미 검증했다(테스트 4개: TA-Lib 규칙 저장 ·
  다중 출력 성분 · 함수명 오타 거부 · 성분 없는 다중 출력 거부)
- **게이트 8 추가**: `qus.groups.check_runnable` 이 "프리셋이 TA-Lib 을 요구하는데
  설치돼 있는가"를 본다. 프리셋을 만들 때는 있었어도 다른 기계에서 시작할 때 없을 수
  있고, 그때 조용히 시작하면 세션이 **장중에** 죽는다
- `talib_installed()` 은 `find_spec` 이 아니라 실제 import 를 시도한다 — TA-Lib 은
  모듈이 있어도 C 라이브러리 로드에 실패할 수 있다
- `raw_uses_talib()`(core)은 규칙을 **검증하지 않고** 종류만 훑는다. `parse_rules` 를
  쓰면 파싱 실패가 "TA-Lib 필요 여부"와 뒤섞여, 손으로 고친 YAML 하나가 그룹 시작
  버튼을 통째로 죽인다
- 요약에 `requires_talib`(프리셋 이름 목록)이 실리고 확인 버튼이 보여준다

### 남은 것 (이 작업 범위 밖)

코딩은 없다. `CLAUDE.md §7` 대로 **모의투자 4주 무중단 운영**과
`docs/PHASE5_PRECHECK.md` 의 검증이 남아 있다.

만약 TA-Lib 관련으로 더 하고 싶은 것이 생기면 후보는 이 정도다(전부 선택):
- `IndicatorSet` 의 13개를 `kind="talib"` 로 대체하기 — **하지 말 것을 권한다.**
  1e-9 보증(D-010)과 numpy 기본 동작이 그 13개의 존재 이유다
- 스윕(`research/sweep.py`)에서 TA-Lib 함수 파라미터 격자를 돌리기.
  `lookback` 이 파라미터에 따라 바뀌므로 embargo(D-013)를 조합마다 다시 계산해야 한다
- 함수 검색칸(99개를 그룹으로만 찾는 것이 불편해지면)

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
