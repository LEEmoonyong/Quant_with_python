"""대시보드 HTML 한 장.

**디자인은 목적이 아니다.** 기능이 전부 닿는지 확인하는 화면이므로, 스타일은
읽을 수 있을 만큼만 두고 빌드 도구·프레임워크·외부 CDN 을 쓰지 않는다.
파일 하나로 끝나야 `python -m qus.cli web` 만으로 뜬다.

차트도 외부 라이브러리 없이 **SVG 를 직접 그린다**. 캔들 몇백 개를 그리는 데
차트 라이브러리를 CDN 으로 끌어올 이유가 없고, 로컬 전용 화면이라 오프라인에서도
떠야 한다.

문자열로 들고 있는 이유: 패키지 데이터 파일을 추가하면 wheel 빌드 설정
(`[tool.hatch.build]`)까지 건드려야 한다. 화면 한 장에 그만한 값이 없다.
"""

#: 계좌 블록(예수금·보유종목·수익률). 실전·모의가 같은 것을 쓴다.
#:
#: `{ENV}` 는 `paper`/`live` 로 치환된다. 두 벌로 두면 한쪽만 고쳐져 "모의에서는
#: 보이는데 실전에서는 안 보이는" 칸이 생긴다.
ACCOUNT_BLOCK = """      <h2>계좌
        <button data-account-refresh="{ENV}" class="mini">새로고침</button></h2>
      <div id="{ENV}-account"></div>
      <h2>보유 종목</h2>
      <div class="sub">증권사(KIS)가 알려주는 잔고다. 평가손익·수익률은 KIS 가 계산한 값을
        그대로 보여준다 — 우리가 다시 계산하면 환율·수수료 처리가 달라 계좌와 어긋난다.</div>
      <div id="{ENV}-positions"></div>"""

#: 그룹 만들기/수정 폼. **실전·모의 두 탭이 같은 것을 쓴다** — 두 벌로 두면
#: 한쪽만 고쳐져 탭에 따라 다른 설정을 저장하게 된다.
#:
#: 위쪽은 그룹 **기본값**이고, 티커 행이 그것을 덮는다. 티커마다 다르게 하고 싶은
#: 것만 행에서 채우면 된다.
GROUP_FORM = """  <details><summary>그룹 만들기 / 수정</summary>
    <form data-group-form>
      <label>ID <input name="name" placeholder="my-group" size="14"></label>
      <label>이름 <input name="label" placeholder="내 그룹" size="14"></label>
      <label>자본 <input name="cash" value="100000" size="9"></label>
      <div class="sub">자본은 <b>비율(%)의 분모</b>다 — 티커 비율은 이 금액 기준이다.</div>

      <fieldset><legend>기본값 (티커가 비워 두면 이 값)</legend>
        <label>주문유형 <select name="order_type">
          <option value="LIMIT">지정가</option>
          <option value="MARKETABLE_LIMIT">즉시체결형</option>
        </select></label>
        <label>TF <select name="timeframe"></select></label>
        <label>시작 <input name="start" type="date"></label>
        <label>종료 <input name="end" type="date"></label>
        <label>비율% <input name="weight_pct" value="20" size="4"></label>
        <div class="sub"><b>종료일은 "정리하는 날"이다 — 그날부터는 새로 사지 않고,
          보유가 있으면 청산한다.</b> 그래서 시작·종료를 <b>같은 날로 두면 단 하루도
          매수하지 못한다.</b> 하루만 매매하려면 종료일을 그 <b>다음 날</b>로.
          기간은 필수다.</div>
      </fieldset>

      <fieldset><legend>티커별 설정</legend>
        <div data-tickers></div>
        <button type="button" data-add-ticker>+ 티커 추가</button>
        <div class="sub">비워 둔 칸은 위의 기본값을 쓴다.
          분할 매수/매도는 <b>신호 재발생</b>·<b>추가 하락</b>·<b>추가 상승</b>으로
          회차를 나눈다 (매수+하락=물타기, 매수+상승=불타기,
          매도+하락=손실 축소, 매도+상승=이익 실현).
          매도 조건을 <b>전부 끄면 저장되지 않는다</b> — 들어간 뒤 나올 방법이 없다.</div>
      </fieldset>

      <fieldset><legend>검증 건너뛰기 (모의계좌 전용)</legend>
        <label><input type="checkbox" name="allow_unvalidated">
          자바 검증 없이 이 그룹을 돌린다</label>
        <div class="sub">평소에는 <b>자바에서 검증한 전략만</b> 자동매매에 들어간다.
          이걸 켜면 그 확인을 건너뛴다 — 방금 만든 전략의 <b>배선을 바로 확인할 때</b>
          쓴다. <b>실계좌에서는 켜져 있어도 거부된다.</b>
          켜고 돌린 세션은 화면에 <b>검증 건너뜀</b>으로 표시된다.</div>
      </fieldset>

      <button type="submit">저장</button>
      <span data-group-status></span>
    </form>
  </details>"""


_PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>qus dashboard</title>
<style>
  :root { color-scheme: light dark; }
  body { font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
         margin: 0; padding: 16px; line-height: 1.5; }
  h1 { font-size: 18px; margin: 0 0 4px; }
  h2 { font-size: 14px; margin: 18px 0 6px; border-bottom: 1px solid #8888;
       padding-bottom: 3px; }
  h3 { font-size: 13px; margin: 12px 0 4px; }
  .sub { opacity: .7; font-size: 12px; margin-bottom: 10px; }
  nav button { margin: 0 4px 4px 0; padding: 5px 12px; cursor: pointer; }
  nav button.on { font-weight: bold; text-decoration: underline; }
  section { display: none; }
  section.on { display: block; }
  table { border-collapse: collapse; width: 100%; font-size: 12px; margin-bottom: 8px; }
  th, td { border: 1px solid #8886; padding: 3px 6px; text-align: left; vertical-align: top; }
  th { background: #8882; }
  td.num { text-align: right; }
  .kv { display: grid; grid-template-columns: max-content 1fr; gap: 2px 12px; font-size: 12px; }
  .kv div:nth-child(odd) { opacity: .7; }
  .ok   { color: #197d19; font-weight: bold; }
  .warn { color: #b06000; font-weight: bold; }
  .bad  { color: #c02020; font-weight: bold; }
  /* 손익 색. 한국 관행대로 이익이 빨강, 손실이 파랑이다 — 계좌 화면(HTS)과
     반대로 칠하면 사람이 손실을 이익으로 읽는다. */
  .up   { color: #c02020; }
  .down { color: #1a56c0; }
  tr.total td { border-top: 2px solid #8888; font-weight: bold; }
  button.mini { font-size: 11px; padding: 1px 6px; margin-left: 6px; cursor: pointer; }
  /* 계좌에서 가장 먼저 봐야 할 숫자 — 실제로 살 수 있는 돈. */
  .big { font-size: 15px; margin-bottom: 8px; }
  .big b { font-size: 19px; }
  .big .sub { display: inline; margin-left: 8px; }
  form { font-size: 12px; margin-bottom: 10px; }
  label { display: inline-block; margin: 0 10px 6px 0; }
  input, select { font-family: inherit; font-size: 12px; padding: 2px 4px; }
  .err { color: #c02020; white-space: pre-wrap; font-size: 12px; }
  .banner { border: 2px solid; padding: 8px; margin-bottom: 12px; font-size: 13px; }
  .cols { display: flex; flex-wrap: wrap; gap: 24px; }
  .cols > div { flex: 1 1 320px; min-width: 300px; }
  .box { border: 1px solid #8886; padding: 10px; margin-bottom: 10px; }
  .danger { border: 2px solid #c02020; padding: 10px; margin-bottom: 10px; }
  svg { width: 100%; height: auto; display: block; }
  .gates li { font-size: 12px; }
</style>
</head>
<body>
<h1>qus dashboard</h1>
<div class="sub">로컬 전용(127.0.0.1). 자동매매는 <b>그룹</b> 단위로 시작한다 —
  실전/모의 탭에서. 게이트를 통과하지 못하면 시작되지 않는다.</div>

<div id="banner" class="banner">로딩 중…</div>

<nav>
  <button data-tab="live" class="on">실전투자</button>
  <button data-tab="paper">모의투자</button>
  <button data-tab="chart">차트</button>
  <button data-tab="builder">전략 만들기</button>
  <button data-tab="backtest">전략 검증</button>
  <button data-tab="data">데이터</button>
  <button data-tab="catalog">전략·거래소</button>
  <button data-tab="reports">리포트</button>
</nav>

<!-- 실전 / 모의 : 구조가 같아 같은 렌더러를 쓴다 -->
<!-- ★ `class="on"` 은 위 nav 의 `data-tab="live"` 버튼과 짝이다. 없으면 아무 탭도
     누르지 않은 첫 화면에서 모든 섹션이 `display:none` 이라 본문이 통째로 빈다
     (`on` 을 붙이는 곳이 nav 클릭 핸들러뿐이다). -->
<section id="live" class="on">
  <div id="live-gate"></div>
  <div class="cols">
    <div>
{ACCOUNT_BLOCK_LIVE}
    </div>
    <div>
      <h2>주문</h2>
      <div id="live-order"></div>
    </div>
  </div>
  <h2>자동매매 그룹</h2>
  <div class="sub">저장된 전략 + 티커 + 매매 기간을 묶어 장중에 자동으로 매매한다.
    <b>한 번에 하나만</b> 돈다 (한 계좌 = 한 세션).</div>
  <div data-session-box></div>
  <div data-groups></div>
{GROUP_FORM}

  <h2>내 전략 (그룹에 넣을 수 있는 것)</h2>
  <div class="sub">"전략 만들기" 탭에서 지표를 조합해 만든 것들이다.
    <b>자바 검증 기록이 있는 것만</b> 그룹에 넣을 수 있다.</div>
  <div id="live-strategies"></div>
  <h2>미체결 / UNKNOWN</h2><div id="live-orders"></div>
  <h2>체결 기록</h2><div id="live-fills"></div>
</section>

<section id="paper">
  <div id="paper-gate"></div>
  <div class="cols">
    <div>
{ACCOUNT_BLOCK_PAPER}
    </div>
    <div>
      <h2>주문</h2>
      <div id="paper-order"></div>
    </div>
  </div>
  <h2>자동매매 그룹</h2>
  <div class="sub">저장된 전략 + 티커 + 매매 기간을 묶어 장중에 자동으로 매매한다.
    <b>한 번에 하나만</b> 돈다 (한 계좌 = 한 세션).</div>
  <div data-session-box></div>
  <div data-groups></div>
{GROUP_FORM}

  <h2>내 전략 (그룹에 넣을 수 있는 것)</h2>
  <div class="sub">"전략 만들기" 탭에서 지표를 조합해 만든 것들이다.
    <b>자바 검증 기록이 있는 것만</b> 그룹에 넣을 수 있다.</div>
  <div id="paper-strategies"></div>
  <h2>미체결 / UNKNOWN</h2><div id="paper-orders"></div>
  <h2>체결 기록</h2><div id="paper-fills"></div>
</section>

<section id="chart">
  <h2>차트</h2>
  <div class="sub">저장된 봉을 그린다(네트워크 없음). 없으면
    <code>data sync</code> 로 먼저 수집. 종목 검색은 전략·거래소 탭에서.</div>
  <form id="ch-form">
    <label>심볼 <input id="ch-symbol" value="AAPL" size="8"></label>
    <label>TF <select id="ch-tf"></select></label>
    <label>봉 수 <input id="ch-limit" value="180" size="5"></label>
    <button type="submit">불러오기</button>
    <span id="ch-status"></span>
  </form>
  <div id="ch-meta" class="kv"></div>
  <div id="ch-plot"></div>
  <h3>기술적 지표</h3><div id="ch-ind"></div>
  <h3>이 종목 매매 내역</h3><div id="ch-fills"></div>
</section>

<section id="builder">
  <h2>전략 만들기</h2>
  <div class="sub">지표를 조합해 진입/청산 규칙을 만든다. <b>저장은 바로 된다</b> —
    다만 <b>자동매매에 넣으려면 검증 기록이 있어야 한다</b>(<b>전략 검증</b> 탭에서
    자바에서 본 성적을 옮겨 적으면 붙는다).</div>
  <div class="sub">종류 중 <b>지표</b>는 13개(numpy·TA-Lib 두 구현이 일치),
    <b>TA-Lib 함수</b>는 99개(TA-Lib 설치 필요)다. 지표가 늘어나도
    <b>전략이 저절로 생기지는 않는다</b> — 조건을 조립하는 것이 전략을 만드는 일이다.</div>

  <div class="box">
    <h3>1. 봉 · 손절</h3>
    <div class="sub">여기서는 <b>규칙만</b> 만든다. 종목·기간·자본은 검증의
      인자이지 전략의 속성이 아니므로 묻지 않는다 — 자바에서 정해 돌린다.
      실제 매매 종목은 모의/실전 탭의 그룹이 정한다.</div>
    <label>TF <select id="bd-tf"></select></label>
    <label>손절% <input id="bd-stop" value="0.05" size="5"></label>
  </div>

  <div class="box">
    <h3>2. 진입 조건 (전부 만족해야 매수)</h3>
    <div class="sub">한 줄은 <b>왼쪽 [연산자] 오른쪽</b> 비교다. 양쪽 모두 지표·가격·상수
      중에서 고른다 — 흔한 형태는 <code>RSI &lt; 30</code>(지표↔상수),
      <code>SMA(20) cross_above SMA(60)</code>(지표↔지표),
      <code>종가 &gt; SMA(200)</code>(가격↔지표)이다.</div>
    <div id="bd-entry"></div>
    <button type="button" data-add-cond="entry">+ 조건 추가</button>
  </div>

  <div class="box">
    <h3>3. 청산 조건 (전부 만족해야 매도)</h3>
    <div class="sub">비워 두면 손절만 남는다.</div>
    <div id="bd-exit"></div>
    <button type="button" data-add-cond="exit">+ 조건 추가</button>
  </div>

  <div class="box">
    <h3>4. 이름 짓고 저장</h3>
    <label>ID <input id="bd-name" placeholder="my-strategy" size="18"></label>
    <label>표시이름 <input id="bd-label" placeholder="내 전략" size="18"></label>
    <button id="bd-create">저장</button>
    <span id="bd-status"></span>
    <div class="sub">ID 는 파일명이 된다 (영문 소문자·숫자·-·_).</div>
  </div>
  <div id="bd-result"></div>

  <h2>저장된 전략</h2>
  <div id="bd-presets"></div>
</section>

<section id="backtest">
  <div class="box">
    <b>백테스트는 자바 프로그램에서 한다.</b>
    <div class="sub">전략 탐색·검증은 <code>Quant_with_java</code> 가 맡고, 이
      프로그램은 <b>집행</b>만 한다. 두 곳에 백테스트가 있으면 체결 모델이 갈리고,
      그러면 자바에서 본 성적과 다른 것을 실행하게 된다.<br>
      그래서 파이썬 백테스트는 <b>전부 막아뒀다</b> — 엔진·시뮬 브로커·리포트·스윕과
      <code>cli backtest</code>, <code>/api/backtest</code> 까지. <b>지운 것이 아니라
      주석 처리</b>라 되돌릴 수 있다.<br>
      전략이 규칙대로 매매하는지는 <b>실제로 주문을 내는 엔진</b>으로 검증한다
      (<code>tests/integration/test_live_execution.py</code>).</div>
  </div>

  <h2>자바 검증 결과 가져오기</h2>
  <div class="sub">전략을 <b>자바 프로그램에서 고르고</b> 집행만 여기서 할 때 쓴다.
    자동매매는 <b>백테스트 기록이 있는 전략만</b> 받으므로(게이트 5), 자바에서 본
    성적을 옮겨 적어 그 자격을 준다. <b>게이트를 여는 것이 아니다</b> — 기록에
    출처가 <code>java</code> 로 남는다.</div>
  <form id="imp-form">
    <label>전략 <select id="imp-preset"></select></label>
    <span id="imp-new-box" style="display:none">
      <label>새 이름 <input id="imp-new-name" size="14" placeholder="java-rsi-dip"></label>
      <label>TF <select id="imp-new-tf"></select></label>
      <label>손절% <input id="imp-new-stop" size="4" value="5"></label>
    </span>
    <label>심볼 <input id="imp-symbol" size="7" placeholder="AAPL"></label>
    <label>봉 수 <input id="imp-bars" size="7" placeholder="17383"></label>
    <label>체결 <input id="imp-fills" size="6" placeholder="1473"></label>
    <label>수익률% <input id="imp-ret" size="6" placeholder="12.34"></label>
    <label>MDD% <input id="imp-mdd" size="6" placeholder="-8.5"></label>
    <label>승률% <input id="imp-win" size="5" placeholder="43.2"></label>
    <label>샤프 <input id="imp-sharpe" size="5" placeholder="1.15"></label>
    <br>
    <label>기간 <input id="imp-start" type="date"></label>
    <label>~ <input id="imp-end" type="date"></label>
    <label>메모 <input id="imp-note" size="28" placeholder="자바 워크포워드 통과 등"></label>
    <button type="submit">가져오기</button>
    <span id="imp-status"></span>
    <div style="margin-top:6px">
      <label style="display:block">자바 규칙 JSON (선택이지만 <b>강력히 권장</b>)
        <textarea id="imp-rules" rows="4" style="width:100%;font-family:monospace"
          placeholder='자바의 "파이썬용 규칙 복사" 결과를 붙여넣는다'
          ></textarea></label>
    </div>
  </form>
  <div class="sub">★ <b>MDD 와 수익률은 화면에 보이는 퍼센트 그대로</b> 적는다
    (-8.5%면 <code>-8.5</code>). 체결이 0이거나 MDD 가 -100% 이하면 거부된다 —
    손으로 옮겨 적는 값이라 오타 하나가 검증을 통과시킨다.</div>
  <div class="sub">★ <b>전략을 고르지 않고 "새 전략 만들기"를 택하면, 붙여넣은 규칙
    JSON 으로 전략이 <u>자동으로 만들어진다</u>.</b> 손으로 옮겨 적는 단계가 없으니
    오타가 날 자리도 없다. 이름과 TF 만 정하면 된다 —
    <b>TF 는 규칙 JSON 에 없고</b>, 티커 설정의 TF 와 같아야 그룹이 시작된다.
    보호 청산(손절·익절·트레일링·ATR)은 규칙이 아니라 <b>티커 설정</b>이라 자바
    화면에 따로 표시되며, 그룹 화면에서 옮겨 적는다.</div>
  <div class="sub">★★ <b>이미 있는 전략을 고르면 그 전략의 규칙과 대조한다.</b>
    다르면 거부된다 — 자바에서 <code>RSI &lt; 30</code> 을 보고 여기에
    <code>RSI &lt; 70</code> 으로 잘못 적어도, 붙여넣지 않으면 아무도 모른다.
    이 워크플로가 막으려던 것이 바로 그것이다. 비워 두면 통과하지만
    <b>"규칙 대조 안 됨"</b> 으로 기록된다.</div>
</section>

<section id="data">
  <h2>봉 받기</h2>
  <div class="sub">차트와 자동매매는 <b>저장된 봉만</b> 쓴다(네트워크를 타지 않는 것이
    설계다). 새 종목을 보려면 여기서 먼저 받아야 한다.</div>
  <form id="dl-form">
    <label>심볼 <input id="dl-symbol" placeholder="TSLA" size="10"></label>
    <label>TF <select id="dl-tf"></select></label>
    <label>from <input id="dl-from" placeholder="YYYY-MM-DD (비우면 이어받기)" size="22"></label>
    <button type="submit">받기</button>
    <span id="dl-status"></span>
  </form>
  <div id="dl-result"></div>

  <h2>저장된 봉</h2>
  <div class="sub">data/parquet 를 훑는다.</div>
  <div id="stored"></div>
  <h2>시장</h2><div id="market" class="kv"></div>
  <h2>유효 설정 (비밀 마스킹)</h2><div id="config" class="kv"></div>
</section>

<section id="catalog">
  <h2>심볼 검색 · 등록</h2>
  <div class="sub">Yahoo Finance 로 찾아 <b>거래소를 자동 확인</b>해 등록한다.
    NYSE Arca(SPY·IWM 등)는 KIS 코드 미확인이라 등록할 수 없다.</div>
  <form id="sym-form">
    <label>검색 <input id="sym-q" placeholder="tesla 또는 TSLA" size="24"></label>
    <button type="submit">검색</button>
    <span id="sym-status"></span>
  </form>
  <div id="sym-results"></div>

  <h2>등록된 전략</h2><div id="strategies"></div>
  <h2>심볼 → 거래소</h2>
  <div class="sub">여기 없는 심볼은 <b>주문이 거부된다</b>(기본값 없음).</div>
  <div id="exchanges"></div>
  <h2>유니버스</h2><div id="universe"></div>
</section>

<section id="reports">
  <h2>리포트</h2><div id="reports-list"></div>
</section>

<script>
const $ = (id) => document.getElementById(id);
// `esc` 는 아래 "표시 헬퍼" 구간에 있다 — 테스트가 그 구간을 떼어 node 로 실행한다.
const TFS = ["1m","3m","5m","15m","1h","1d","1w"];
let OVERVIEW = null;   // 마지막으로 받은 게이트/시장 상태

async function api(path, opts) {
  const res = await fetch(path, opts);
  const text = await res.text();
  let data;
  try { data = JSON.parse(text); } catch { throw new Error(text.slice(0, 500)); }
  if (!res.ok) {
    // 서버가 붙인 표식을 예외에 옮겨 싣는다. 호출부가 **오류 문구를 파싱하지
    // 않게** 하려는 것이다 — 문구를 고치면 파싱하던 쪽이 조용히 깨진다.
    const err = new Error(data.error || res.statusText);
    err.code = data.code;
    err.symbol = data.symbol;
    err.tf = data.tf;
    throw err;
  }
  return data;
}

// "저장된 봉이 없다" 면 그 자리에서 받을 수 있게 한다. 화면에서 종목을 고르게
// 해 놓고 해결책은 터미널에 있다고 말하면 사용자는 화면을 떠나야 한다.
function noBarsBox(err, onDone) {
  if (err.code !== "no_bars") return null;
  const box = document.createElement("div");
  box.className = "box";
  box.innerHTML = `<span class="err">${esc(err.message)}</span>
    <div class="sub">차트는 저장된 봉만 쓴다. 지금 받을 수 있다.</div>
    <button type="button">${esc(err.symbol)} ${esc(err.tf)} 봉 받기</button>
    <span data-fetch-status></span>`;
  const btn = box.querySelector("button");
  const status = box.querySelector("[data-fetch-status]");
  btn.onclick = async () => {
    btn.disabled = true;
    status.textContent = " 받는 중…";
    try {
      const r = await api("/api/data/sync", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({symbol: err.symbol, tf: err.tf}),
      });
      status.innerHTML = ` <span class="ok">${r.stored}봉 저장됨 — 다시 실행할 것</span>`;
      if (onDone) onDone();
    } catch (e) {
      btn.disabled = false;
      status.innerHTML = ` <span class="err">${esc(e.message)}</span>`;
    }
  };
  return box;
}
function kv(el, obj) {
  el.innerHTML = Object.entries(obj).map(([k, v]) =>
    `<div>${esc(k)}</div><div>${esc(fmt(v))}</div>`).join("");
}
function fmt(v) {
  if (v === null || v === undefined) return "—";
  if (typeof v === "boolean") return v ? "true" : "false";
  if (Array.isArray(v)) return v.length ? v.join(", ") : "—";
  if (typeof v === "object") return JSON.stringify(v);
  return v;
}
function table(rows, cols) {
  if (!rows || !rows.length) return '<div class="sub">없음</div>';
  const head = cols.map(c => `<th>${esc(c.label)}</th>`).join("");
  const body = rows.map(r => "<tr>" + cols.map(c => {
    const v = c.get ? c.get(r) : r[c.key];
    return `<td class="${c.num ? "num" : ""}">${esc(fmt(v))}</td>`;
  }).join("") + "</tr>").join("");
  return `<table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
}
function fillTfSelect(el, sel) {
  el.innerHTML = TFS.map(t =>
    `<option${t === sel ? " selected" : ""}>${t}</option>`).join("");
}

// -- 탭 -------------------------------------------------------------
document.querySelectorAll("nav button").forEach(b => b.onclick = () => {
  document.querySelectorAll("nav button").forEach(x => x.classList.remove("on"));
  document.querySelectorAll("section").forEach(x => x.classList.remove("on"));
  b.classList.add("on");
  $(b.dataset.tab).classList.add("on");
  load(b.dataset.tab);
});

// 계좌 새로고침 — 탭 전체를 다시 그리지 않는다. 계좌만 KIS 를 타므로 나머지를
// 같이 새로 그리면 느리기만 하다.
document.querySelectorAll("[data-account-refresh]").forEach(b => {
  b.onclick = () => loadAccount(b.dataset.accountRefresh).catch(() => {});
});

// -- 상태 배너 -------------------------------------------------------
async function loadOverview() {
  const d = await api("/api/overview");
  OVERVIEW = d;
  const g = d.gates, m = d.market;
  const cls = g.is_live ? "bad" : "ok";
  const mode = g.is_live ? "실전 (LIVE — 실제 자금)" : `모의 (${esc(g.kis_env)})`;
  let extra = "";
  if (g.kill_switch_present) extra += ' <span class="bad">킬스위치 ON</span>';
  if (g.paper_lock_present)
    extra += ` <span class="warn">세션 실행 중 (PID ${esc(g.paper_lock_pid)})</span>`;
  extra += m.is_open_now ? ' <span class="ok">장중</span>'
                         : ' <span class="warn">장 마감</span>';
  $("banner").className = "banner " + cls;
  $("banner").innerHTML =
    `<b>${mode}</b> · KIS_ENV=${esc(g.kis_env)} ·
     LIVE_TRADING_ENABLED=${esc(g.live_trading_enabled)}${extra}`;
  return d;
}

// -- 실전 / 모의 탭 (같은 렌더러) ------------------------------------
function gateBox(env, g) {
  const active = (g.kis_env === env);
  const isLive = env === "live";
  const rows = [
    [`KIS_ENV = ${g.kis_env}`, active,
     active ? "이 환경으로 주문이 나간다" : `현재 ${g.kis_env} — 이 탭에서는 주문 불가`],
    ["LIVE_TRADING_ENABLED", !isLive || g.live_trading_enabled,
     isLive ? "실계좌 주문에 필요" : "모의에는 불필요"],
    ["킬스위치 꺼짐", !g.kill_switch_present,
     g.kill_switch_present ? "켜져 있으면 신규 진입 금지" : ""],
  ];
  const canOrder = active && (!isLive || g.live_trading_enabled) && !g.kill_switch_present;
  const cls = isLive ? (canOrder ? "danger" : "box") : "box";
  return {
    canOrder,
    html: `<div class="${cls}">
      <b>${isLive ? "실전투자" : "모의투자"}</b>
      ${isLive && canOrder ? ' <span class="bad">실제 자금이 나갑니다</span>' : ""}
      <ul class="gates">${rows.map(([n, ok, note]) =>
        `<li><span class="${ok ? "ok" : "bad"}">${ok ? "OK" : "차단"}</span>
         ${esc(n)}${note ? ` <span class="sub">— ${esc(note)}</span>` : ""}</li>`).join("")}
      </ul></div>`,
  };
}

function orderForm(env, canOrder) {
  if (!canOrder) {
    return `<div class="sub">이 환경에서는 주문할 수 없다 (위 게이트 참고).
      환경 전환은 <code>.env</code> 의 <code>KIS_ENV</code> 로만 한다.</div>`;
  }
  return `<form data-order="${env}">
    <label>심볼 <input name="symbol" value="AAPL" size="8"></label>
    <label>방향 <select name="side"><option>BUY</option><option>SELL</option></select></label>
    <label>수량 <input name="qty" value="1" size="5"></label>
    <label>지정가 <input name="limit_price" value="" size="8" placeholder="필수"></label>
    <button type="submit">미리보기</button>
    <span data-status="${env}"></span>
  </form>
  <div data-confirm="${env}"></div>`;
}

// -- 계좌 (예수금 · 보유종목 · 수익률) --------------------------------
// 서버가 보내는 돈은 전부 **문자열**이다 (Decimal 을 float 로 바꾸지 않는다, D-007).
// 그래서 색을 정할 때만 Number 로 바꾸고, 화면에 찍는 것은 받은 문자열 그대로다.
// ==== 표시 헬퍼 시작 (테스트가 이 구간만 떼어 node 로 검증한다) ====
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, c =>
  ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));

// 전략 선택 목록. **미검증 전략도 보여준다.**
// 목록에서 지우면 "내가 만든 전략이 왜 안 보이지"가 된다 — 실제로 겪은 문제다.
// 대신 자동매매를 시작할 수 없다는 것을 이름에 적는다(그룹 게이트 5가 막는다).
// TF 를 붙이는 이유: 티커 TF 와 전략 TF 가 다르면 그룹이 시작되지 않는데,
// 이름만 봐서는 그걸 알 수 없다.
function presetOptions(presets) {
  return presets.map(p => {
    const tf = p.timeframe ? ` · ${p.timeframe}` : "";
    // ★ 게이트 5 는 **출처가 java 인 기록만** 인정한다 (D-019). 없앤 파이썬
    // 엔진의 기록으로 "검증됨"이라고 보여 주면 시작 버튼에서야 막힌다.
    const src = p.backtest && p.backtest.source;
    const mark = !p.validated ? " — 미검증(시작 불가)"
      : src === "java" ? ""
      : " — 출처 없음(시작 불가, 자바에서 다시 검증할 것)";
    return `<option value="${esc(p.name)}">` +
      `${esc((p.label || p.name) + tf + mark)}</option>`;
  }).join("");
}

// KIS 는 자릿수를 채워서 보낸다: "324.770000", "1466.30000000", "0.000000".
// 뒤의 0 만 지운다 — **반올림하지 않는다.** 돈을 반올림해 보여주면 합계가 안 맞는
// 화면이 된다. 정수·비숫자는 그대로 둔다.
function trim(v) {
  const s = String(v ?? "");
  // 문자클래스로 쓴다 — 이 템플릿은 raw 문자열이 아니라서 `\\d` 같은 이스케이프가
  // 파이썬 DeprecationWarning 을 낸다. `[0-9]`·`[.]` 는 백슬래시가 없다.
  if (!/^-?[0-9]+[.][0-9]+$/.test(s)) return s;
  return s.replace(/0+$/, "").replace(/[.]$/, "");
}
function pnlCls(v) {
  const n = Number(v);
  if (!isFinite(n) || n === 0) return "";
  return n > 0 ? "up" : "down";
}
// ==== 표시 헬퍼 끝 ====

function pnlCell(v, suffix) {
  if (v === null || v === undefined) return "—";
  return `<span class="${pnlCls(v)}">${esc(trim(v))}${suffix || ""}</span>`;
}
// 모의계좌가 현재가·평가금액을 채워 보내지 않을 수 있다. 0 을 그대로 찍으면
// "가격이 0원"으로 읽히므로 모르는 값으로 표시한다. 수량·평단은 항상 온다.
const zeroDash = (v) => (Number(v) === 0 ? "—" : esc(trim(v)));

function cashBox(a) {
  if (!a.cash || !a.cash.length) return '<div class="sub">현금 정보가 없다.</div>';
  const table = `<table><thead><tr><th>통화</th><th>예수금</th><th>사용가능</th>
      <th>출금가능</th><th>환율</th></tr></thead><tbody>` +
    a.cash.map(c => `<tr><td>${esc(c.currency)}</td>
      <td class="num">${esc(trim(c.deposit))}</td>
      <td class="num">${esc(trim(c.available))}</td>
      <td class="num">${esc(trim(c.withdrawable))}</td>
      <td class="num">${esc(trim(c.exchange_rate))}</td></tr>`).join("") +
    "</tbody></table>";
  // 원화 통합증거금 계좌는 외화예수금이 실제로 0 이다(실측). 0 을 그냥 두면
  // "돈이 없다"로 읽혀 주문이 안 될 거라 생각하게 된다 — 실제로는 주문된다.
  const usd = a.cash.find(c => c.currency === "USD");
  const zeroUsd = usd && Number(usd.deposit) === 0 && Number(usd.available) === 0;
  const note = zeroUsd
    ? `<div class="sub">이 표는 <b>외화</b> 기준이다. 계좌가 원화 통합증거금이면
       외화예수금은 0 이고, 실제로 살 수 있는 돈은 <b>맨 위의 주문가능금액</b>이다
       (KIS_NOTES §5).</div>`
    : "";
  return orderableBox(a.orderable) + table + note;
}

// ★ 사용자가 "잔고"라고 부르는 숫자. 예수금이 아니라 이것이다.
//   외화예수금 0 · 주문가능금액 $99,335 인 계좌를 보고 "잔고가 0으로 나온다"는
//   보고를 받았다 — 큰 글씨로 맨 위에 둔다.
function orderableBox(o) {
  if (!o) {
    return `<div class="sub">주문가능금액을 조회하지 못했다.
      아래 예수금은 외화 기준이라 실제 매수 여력과 다를 수 있다.</div>`;
  }
  return `<div class="big">주문가능금액
    <b>${esc(trim(o.amount))} ${esc(o.currency)}</b>
    <span class="sub">환율 ${esc(trim(o.exchange_rate))}</span></div>`;
}

function engineBox(e) {
  if (!e || !e.snapshot) {
    return `<div class="sub">엔진 스냅샷 없음 — 아직 세션을 돌린 적이 없다.
      위 숫자는 전부 증권사가 알려준 값이다.</div>`;
  }
  // ★ 조회하지 않았으면(다른 환경·조회 실패) 대조 결과가 없다. 빈 잔고와 빈
  //   스냅샷이 공허하게 같다고 "일치"를 찍으면, 확인한 적 없는 것을 확인했다고
  //   말하는 화면이 된다.
  if (e.matches === null || e.matches === undefined) {
    return `<div class="sub">엔진 스냅샷: 현금 ${esc(trim(e.cash_usd))},
      실현손익 ${esc(trim(e.realized_pnl))} · 증권사 잔고와 대조하지 않았다.</div>`;
  }
  if (e.matches) {
    return `<div class="sub"><span class="ok">일치</span>
      엔진이 아는 보유 = 증권사 잔고 (엔진 현금 ${esc(e.cash_usd)},
      실현손익 ${esc(e.realized_pnl)}).</div>`;
  }
  return `<div class="box"><b>엔진이 아는 보유와 증권사 잔고가 다르다</b>
    <div class="sub">놀랄 일이 아닐 수 있다: 우리 전략이 사지 않은 <b>기존 보유</b>가
      계좌에 있으면 항상 다르게 나온다. 결제 시차로도 잠시 다를 수 있다.
      전략이 산 종목이 계속 다르면 세션 로그의
      <code>position drift alert</code> 를 볼 것.</div>` +
    table(e.diff, [
      {label: "심볼", key: "symbol"},
      {label: "증권사", key: "broker_qty", num: true},
      {label: "엔진", key: "engine_qty", num: true}]) + "</div>";
}

function positionsBox(a) {
  if (!a.positions.length) return '<div class="sub">보유 종목이 없다.</div>';
  const rows = a.positions.map(p => `<tr>
    <td>${esc(p.symbol)}</td><td>${esc(p.name)}</td>
    <td class="num">${esc(trim(p.qty))}</td>
    <td class="num">${esc(trim(p.avg_price))}</td>
    <td class="num">${zeroDash(p.last_price)}</td>
    <td class="num">${zeroDash(p.eval_amount)}</td>
    <td class="num">${pnlCell(p.pnl_amount)}</td>
    <td class="num">${pnlCell(p.pnl_pct, "%")}</td></tr>`).join("");
  const totals = (a.totals || []).map(t => `<tr class="total">
    <td colspan="5">합계 (${esc(t.currency)}) · 매입 ${esc(trim(t.cost_amount))}</td>
    <td class="num">${esc(trim(t.eval_amount))}</td>
    <td class="num">${pnlCell(t.pnl_amount)}</td>
    <td class="num">${pnlCell(t.pnl_pct, "%")}</td></tr>`).join("");
  return `<table><thead><tr><th>심볼</th><th>종목명</th><th>수량</th><th>평단</th>
      <th>현재가</th><th>평가금액</th><th>평가손익</th><th>수익률</th></tr></thead>
    <tbody>${rows}${totals}</tbody></table>`;
}

async function loadAccount(env) {
  const box = $(`${env}-account`);
  const held = $(`${env}-positions`);
  box.innerHTML = '<div class="sub">계좌 조회 중…</div>';
  let a;
  try {
    a = await api(`/api/account?env=${encodeURIComponent(env)}`);
  } catch (err) {
    box.innerHTML = `<div class="err">계좌 조회 실패: ${esc(err.message)}</div>`;
    held.innerHTML = "";
    return;
  }
  if (!a.available) {
    box.innerHTML = `<div class="sub">${esc(a.reason)}</div>` + engineBox(a.engine);
    held.innerHTML = '<div class="sub">조회하지 않았다.</div>';
    return;
  }
  box.innerHTML = cashBox(a) +
    `<div class="sub"><b>예수금</b>은 계좌에 있는 돈, <b>사용가능</b>은 지금 주문에
      쓸 수 있는 돈이다. 미결제 매수가 있으면 둘이 갈린다.
      조회시각 ${esc(a.as_of || "방금")}</div>` + engineBox(a.engine);
  held.innerHTML = positionsBox(a);
}

async function loadTradeTab(env) {
  const d = OVERVIEW || (await loadOverview());
  const g = d.gates;
  const gate = gateBox(env, g);
  $(`${env}-gate`).innerHTML = gate.html;
  $(`${env}-order`).innerHTML = orderForm(env, gate.canOrder);
  wireOrderForm(env);

  // 계좌는 KIS 에 물어보므로 느리다. **탭을 막지 않는다** — 나머지를 먼저 그리고
  // 도착하면 채운다. 실패해도 게이트·그룹·주문 폼은 그대로 보여야 한다.
  loadAccount(env).catch(() => {});

  await loadGroups(env);

  // ★ 코드 전략 목록이 아니라 **내가 만든 프리셋**을 보여준다.
  //   그룹에 넣을 수 있는 것은 프리셋이지 코드 클래스가 아니다.
  const presets = await api("/api/presets");
  $(`${env}-strategies`).innerHTML = presets.length
    ? table(presets, [
        {label: "ID", key: "name"}, {label: "이름", key: "label"},
        {label: "TF", key: "timeframe"},
        {label: "검증", get: p => {
          if (!p.validated) return "미검증 — 그룹에 못 넣음";
          const src = p.backtest && p.backtest.source;
          if (src !== "java") return "출처 없음 — 그룹에 못 넣음 (자바에서 다시 검증할 것)";
          return p.backtest.rules_matched ? "자바 검증됨 · 규칙 대조됨"
            : "자바 검증됨 · 규칙 대조 안 됨";
        }},
        {label: "수익률", num: true,
         get: p => p.backtest ? p.backtest.total_return_pct + "%" : "—"},
        {label: "규칙", get: p => describeRules(p.rules)}])
    : `<div class="sub">아직 만든 전략이 없다.
        <b>"전략 만들기"</b> 탭에서 지표를 조합해 만든다.</div>`;

  const o = await api("/api/orders");
  const cols = [
    {label: "주문ID", key: "client_order_id"}, {label: "심볼", key: "symbol"},
    {label: "방향", key: "side"}, {label: "수량", key: "qty", num: true},
    {label: "상태", key: "status"}, {label: "지정가", key: "limit_price", num: true}];
  $(`${env}-orders`).innerHTML =
    "<b>미체결</b>" + table(o.open, cols) + "<b>UNKNOWN</b>" + table(o.unknown, cols);

  const f = await api("/api/fills");
  $(`${env}-fills`).innerHTML = table(f, [
    {label: "시각", key: "ts"}, {label: "심볼", key: "symbol"},
    {label: "방향", key: "side"}, {label: "수량", key: "qty", num: true},
    {label: "가격", key: "price", num: true}, {label: "수수료", key: "fee", num: true}]);
}

// -- 자동매매 그룹 -----------------------------------------------------
async function loadGroups(env) {
  const sec = $(env);
  const sessionBox = sec.querySelector("[data-session-box]");
  const groupsBox = sec.querySelector("[data-groups]");

  const st = await api("/api/session");
  // ★ 재시작 횟수를 반드시 보여준다. Phase 4 DoD 가 "4주간 **크래시 0회**"인데,
  // 자동으로 되살아난 것을 감추면 그 조건을 사람이 확인할 방법이 없다.
  const restarts = (st.session && st.session.restarts) || 0;
  const crashNote = restarts
    ? `<div class="err"><b>자동 재시작 ${restarts}회</b> — 무중단이 아니었다.
        최초 시작 ${esc(st.session.first_started_at)},
        마지막 크래시 ${esc(st.session.last_crash_at || "-")}.
        <b>로그를 확인할 것.</b></div>`
    : "";
  if (st.running) {
    sessionBox.innerHTML = `<div class="danger"><b>세션 실행 중</b> — 그룹
        <b>${esc(st.session.group)}</b>
        (${esc(st.session.env)}, PID ${esc(st.session.pid)}, 시작 ${esc(st.session.started_at)})
        <button data-stop-session>중지</button>
        <span data-stop-status></span>
        <div class="sub">중지는 킬스위치로 한다 — 세션이 스냅샷을 저장하고 스스로 나간다.</div>
       </div>${crashNote}`;
  } else if (st.crashed) {
    // 죽은 기록을 지우지 않으므로 여기까지 온다. 감독자가 되살리는 중일 수도,
    // 포기했을 수도 있다 — 어느 쪽인지 말해 준다.
    const gaveUp = st.session.give_up_reason;
    sessionBox.innerHTML = `<div class="err"><b>세션이 죽어 있다</b> — 그룹
        <b>${esc(st.session.group)}</b> (PID ${esc(st.session.pid)})
        <div class="sub">${gaveUp
          ? "<b>자동 재시작을 포기했다: " + esc(gaveUp) + "</b> 사람이 봐야 한다."
          : "대시보드가 떠 있으면 잠시 뒤 자동으로 되살린다 (게이트를 다시 통과해야 한다)."}</div>
       </div>${crashNote}`;
  } else {
    sessionBox.innerHTML = '<div class="box sub">돌고 있는 세션이 없다.</div>';
  }
  const stopBtn = sessionBox.querySelector("[data-stop-session]");
  if (stopBtn) stopBtn.onclick = async () => {
    const out = sessionBox.querySelector("[data-stop-status]");
    out.textContent = " 중지 중…";
    try {
      const r = await api("/api/groups/stop", {method: "POST",
        headers: {"Content-Type": "application/json"}, body: "{}"});
      out.innerHTML = r.stopped ? ' <span class="ok">멈췄다</span>'
                                : ` <span class="warn">${esc(r.reason)}</span>`;
      loadGroups(env);
    } catch (err) { out.innerHTML = ` <span class="err">${esc(err.message)}</span>`; }
  };

  const groups = (await api("/api/groups")).filter(g => g.env === env);
  groupsBox.innerHTML = groups.length ? `<table><thead><tr>
    <th>ID</th><th>이름</th><th>전략</th><th>티커</th><th>TF</th>
    <th>기간</th><th>상태</th><th></th></tr></thead><tbody>` +
    groups.map(g => `<tr>
      <td><b>${esc(g.name)}</b></td><td>${esc(g.label)}</td>
      <td>${esc(g.presets.join(" "))}</td>
      <td>${g.tickers.map(t => esc(t.symbol) + " " + t.weight_pct + "%").join("<br>")}</td>
      <td>${esc(g.timeframes.join(" "))}</td>
      <td>${esc(g.start)}${g.start === g.end ? " (하루)" : " ~ " + esc(g.end)}</td>
      <td>${g.issues.length ? `<span class="bad">${esc(g.issues.join(", "))}</span>`
                            : '<span class="ok">준비됨</span>'}${
        // ★ 검증을 건너뛴 그룹은 목록에서 바로 보여야 한다. 안 보이면 검증된
        //   전략으로 4주 돌렸다고 착각한 채 DoD 를 통과시키게 된다.
        g.allow_unvalidated ? '<br><span class="bad">검증 건너뜀</span>' : ""}</td>
      <td><button data-check-group="${esc(g.name)}">확인</button>
          <button data-start-group="${esc(g.name)}"
            ${st.running || g.issues.length ? "disabled" : ""}>시작</button>
          <button data-edit-group="${esc(g.name)}">수정</button>
          <button data-del-group="${esc(g.name)}">삭제</button></td>
    </tr>`).join("") + "</tbody></table>"
    : '<div class="sub">이 환경의 그룹이 없다.</div>';

  groupsBox.querySelectorAll("[data-edit-group]").forEach(b => b.onclick = () => {
    const g = groups.find(x => x.name === b.dataset.editGroup);
    const form = sec.querySelector("[data-group-form]");
    if (g && form.loadGroup) form.loadGroup(g);
  });

  groupsBox.querySelectorAll("[data-check-group]").forEach(b => b.onclick = async () => {
    try {
      const c = await api("/api/groups/check", {method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({name: b.dataset.checkGroup})});
      // TA-Lib 을 요구하는 프리셋이 있으면 그것도 알려준다 (게이트 8).
      // 여기까지 왔다면 설치는 확인된 상태다 — 다른 기계로 옮길 때 필요한 정보다.
      const needs = (c.requires_talib && c.requires_talib.length)
        ? `\nTA-Lib 필요: ${c.requires_talib.join(", ")}` : "";
      // ★ 게이트를 통과했다고 오늘 매수가 되는 것은 아니다. 종료일부터는 새 진입이
      //   막히는데 게이트는 종료일을 포함해 통과시킨다 — 그 차이를 여기서 말한다.
      //   말하지 않으면 "시작은 됐는데 하루 종일 아무 일도 없는" 상태가 된다.
      const open = c.entry_open || [];
      const entry = open.length
        ? `\n오늘 매수 가능: ${open.join(", ")}`
        : `\n\n※ 오늘 새로 매수할 수 있는 티커가 없다 (종료일이 지났거나 오늘이다).` +
          `\n   종료일은 정리하는 날이라 그날부터는 새로 사지 않는다.` +
          `\n   계속 매매하려면 종료일을 미룰 것.`;
      // ★ 검증을 건너뛰고 통과한 것이면 "통과"라고만 말하면 안 된다.
      const skipped = (c.unvalidated_presets && c.unvalidated_presets.length)
        ? `\n\n※ 검증을 건너뛴 전략: ${c.unvalidated_presets.join(", ")}` +
          `\n   자바에서 확인한 성적이 없다. 배선 점검용으로만 쓸 것.`
        : "";
      alert(`돌릴 수 있다\n\n환경: ${c.env}\n실전: ${c.is_live}\n` +
            `티커: ${c.symbols.join(", ")}\n거래소: ${JSON.stringify(c.exchanges)}\n` +
            `기간: ${c.window} (남은 ${c.days_left}일)\n주문유형: ${c.order_type}` +
            entry + needs + skipped);
    } catch (err) { alert("돌릴 수 없다\\n\\n" + err.message); }
  });

  groupsBox.querySelectorAll("[data-start-group]").forEach(b => b.onclick = async () => {
    const name = b.dataset.startGroup;
    if (!confirm(`그룹 "${name}" 자동매매를 시작한다.\n` +
                 `장중에 전략이 스스로 주문을 낸다. 계속할까?`)) return;
    b.disabled = true; b.textContent = "…";
    try {
      await api("/api/groups/start", {method: "POST",
        headers: {"Content-Type": "application/json"}, body: JSON.stringify({name})});
      loadGroups(env);
    } catch (err) {
      b.disabled = false; b.textContent = "시작";
      alert("시작할 수 없다\\n\\n" + err.message);
    }
  });

  groupsBox.querySelectorAll("[data-del-group]").forEach(b => b.onclick = async () => {
    await api("/api/groups/delete", {method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({name: b.dataset.delGroup})});
    loadGroups(env);
  });

  await wireGroupForm(env);
}

// 전략 목록을 **탭을 열 때마다** 다시 받는다.
//
// ★ 실측 버그 ★ 예전에는 폼을 처음 배선할 때 한 번만 받았다. 그래서 대시보드를
// 켠 뒤 "전략 만들기"에서 새 전략을 만들고 돌아오면, 목록에 예전 것만 남아
// **방금 만든 전략을 고를 수 없었다.** 새로고침해야만 나타난다 — 화면 안에서
// 만든 것이 화면 안에서 안 보이는 것이 가장 나쁘다.
//
// 이미 만들어진 행의 목록도 갈아끼운다. 선택은 값(name)으로 보존한다.
async function refreshPresets(form) {
  const presets = await api("/api/presets");
  form.dataset.presets = JSON.stringify(presets);
  form.querySelectorAll('[data-t="presets"]').forEach(sel => {
    const chosen = new Set([...sel.selectedOptions].map(o => o.value));
    sel.innerHTML = presetOptions(presets);
    [...sel.options].forEach(o => { o.selected = chosen.has(o.value); });
  });
  return presets;
}

//: 폼에 저장된 최신 전략 목록. 핸들러가 배선 시점의 값을 클로저로 붙들면 다시
//: 낡는다 — 그게 위 버그의 원인이었다.
const presetsOf = (form) => JSON.parse(form.dataset.presets || "[]");

async function wireGroupForm(env) {
  const form = $(env).querySelector("[data-group-form]");
  // ★ 배선은 한 번, 전략 목록은 매번. 순서가 중요하다 — 아래 early return 앞이다.
  const presets = await refreshPresets(form);
  if (form.dataset.wired) return;
  form.dataset.wired = "1";

  fillTfSelect(form.elements["timeframe"], "1d");

  form.querySelector("[data-add-ticker]").onclick = () => addTickerRow(form);
  addTickerRow(form);   // 티커 없는 그룹은 저장되지 않는다 — 한 줄은 띄워 둔다

  // 기존 그룹을 폼에 불러오기. 수정이 "지우고 다시 쓰기"가 되면 티커별 설정을
  // 매번 전부 다시 입력해야 한다.
  form.loadGroup = (g) => {
    form.elements["name"].value = g.name || "";
    form.elements["label"].value = g.label || "";
    form.elements["cash"].value = g.cash || "100000";
    form.elements["allow_unvalidated"].checked = !!g.allow_unvalidated;
    const tickers = g.tickers || [];
    if (tickers.length) {
      form.elements["timeframe"].value = tickers[0].timeframe || "1d";
      form.elements["order_type"].value = tickers[0].order_type || "LIMIT";
      form.elements["start"].value = tickers[0].start || "";
      form.elements["end"].value = tickers[0].end || "";
    }
    form.querySelector("[data-tickers]").innerHTML = "";
    (tickers.length ? tickers : [null]).forEach(t => addTickerRow(form, t));
    form.closest("details").open = true;
  };

  form.onsubmit = async (e) => {
    e.preventDefault();
    const status = $(env).querySelector("[data-group-status]");
    status.textContent = " 저장 중…";
    try {
      // form.name 은 **폼의 name 속성**이지 이름이 "name" 인 입력칸이 아니다.
      // elements[...] 로 명시해야 입력값을 얻는다 (form.label 도 마찬가지).
      const f = (n) => form.elements[n].value;
      await api("/api/groups/save", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          name: f("name"), label: f("label"), env, cash: f("cash"),
          defaults: {
            order_type: f("order_type"), timeframe: f("timeframe"),
            start: f("start"), end: f("end"), weight_pct: f("weight_pct"),
          },
          tickers: readTickers(form),
          // 체크박스는 **불리언으로** 보낸다. 서버가 문자열을 거부하므로
          // (`_flag`) 여기서 `"on"` 을 흘려보내면 저장이 실패한다.
          allow_unvalidated: form.elements["allow_unvalidated"].checked,
        })});
      status.innerHTML = ' <span class="ok">저장됨</span>';
      loadGroups(env);
    } catch (err) {
      status.innerHTML = ` <span class="err">${esc(err.message)}</span>`;
    }
  };
}

// -- 티커별 설정 행 ---------------------------------------------------
// 비워 둔 칸은 서버에서 그룹 defaults 로 채워진다. 그래서 placeholder 가 "기본"이다.
//: datalist 는 id 로 연결되므로 행마다 고유해야 한다. 같은 id 를 쓰면 모든 행이
//: 첫 행의 후보를 보게 된다.
let TICKER_LIST_SEQ = 0;

function tickerRow(presets) {
  const listId = `tsym-${++TICKER_LIST_SEQ}`;
  // 전략이 하나도 없을 때 빈 상자만 두면 "고장났나"가 된다. 어디서 만드는지 적는다.
  const opts = presetOptions(presets) ||
    '<option disabled>전략이 없다 — "전략 만들기" 탭에서 먼저 만들 것</option>';
  const scale = (kind) => `<label>${kind === "entry" ? "매수" : "매도"} 회차
      <input data-t="${kind}_count" value="1" size="2"></label>
    <label>트리거 <select data-t="${kind}_trigger">
      <option value="signal">신호 재발생</option>
      <option value="drawdown">추가 하락</option>
      <option value="rise">추가 상승</option>
    </select></label>
    <label>간격% <input data-t="${kind}_step" value="0" size="3"></label>`;
  return `<div class="box" data-ticker>
    <label>티커 <input data-t="symbol" size="9" placeholder="AAPL"
      autocomplete="off" list="${listId}"></label>
    <datalist id="${listId}"></datalist>
    <label>전략 <select data-t="presets" multiple size="5">${opts}</select></label>
    <span class="sub">여러 개 고를 수 있다 (Ctrl+클릭)</span>
    <label>비율% <input data-t="weight_pct" size="4" placeholder="기본"></label>
    <label>TF <select data-t="timeframe"><option value="">기본</option></select></label>
    <label>주문유형 <select data-t="order_type">
      <option value="">기본</option>
      <option value="LIMIT">지정가</option>
      <option value="MARKETABLE_LIMIT">즉시체결형</option>
    </select></label>
    <label>시작 <input data-t="start" type="date"></label>
    <label>종료 <input data-t="end" type="date"></label>
    <button type="button" data-del-ticker>삭제</button>
    <div class="sub">${scale("entry")}</div>
    <div class="sub">${scale("exit")}</div>
    <div class="sub">매도 조건
      <label><input type="checkbox" data-t="stop" checked> 손절</label>
      <label><input type="checkbox" data-t="strategy" checked> 전략</label>
      <label><input type="checkbox" data-t="end_of_window" checked> 종료일 청산</label>
    </div>
    <div>
      <label>손절% <input data-t="stop_pct" size="4" placeholder="예: 5"></label>
      <label>익절% <input data-t="take_profit_pct" size="4" placeholder="비우면 안 씀"></label>
      <label>트레일링% <input data-t="trailing_pct" size="4" placeholder="고점 대비"></label>
      <label>최대보유(봉) <input data-t="max_bars_held" size="4" placeholder="예: 20"></label>
    </div>
    <div>
      <label>ATR기간 <input data-t="atr_period" size="4" placeholder="예: 14"></label>
      <label>ATR손절× <input data-t="atr_stop_mult" size="4" placeholder="예: 2"></label>
      <label>ATR트레일× <input data-t="atr_trailing_mult" size="4" placeholder="예: 3"></label>
      <label>샹들리에× <input data-t="chandelier_mult" size="4" placeholder="예: 3"></label>
    </div>
    <div class="sub"><b>ATR 배수는 퍼센트가 아니라 배수다</b> — 2 는 "ATR 의 2배"다.
      변동성이 큰 종목에 고정 퍼센트를 쓰면 노이즈에 털리고, 작은 종목에는 손절이
      너무 멀다. <b>ATR기간을 비우면 세 배수 모두 동작하지 않는다.</b>
      트레일 기준 고점은 직전 200봉, 샹들리에는 100봉이다(자바와 같은 값).</div>
    <div class="sub"><b>비율을 비우면 그 조건은 동작하지 않는다</b> — 체크만 해서는
      아무 일도 일어나지 않는다. 손절·트레일링은 저가가, 익절은 고가가 선에 닿으면
      <b>전량</b> 판다. 신호는 마감 봉에서 나고 체결은 다음 봉 시가라
      <b>선 가격에 정확히 체결되지는 않는다</b>(갭이 뜨면 더 나쁘게).</div>
  </div>`;
}

// 심볼 자동완성. 기존 "전략·거래소" 탭의 검색 API 를 그대로 쓴다 — 검색 규칙이
// 두 벌이 되면 한쪽에서 찾은 종목이 다른 쪽에서 안 나온다.
//
// 주문 불가 종목(예: ARCA)도 **숨기지 않고 이유를 붙여** 보여준다. 검색해도 안
// 나오면 사용자는 "왜 없지"에서 멈추지만, 이유가 보이면 거기서 끝난다.
// 입력칸 하나에 자동완성을 붙인다. datalist 가 없으면 만들어 끼운다.
// `multi` 는 쉼표 목록용 — 마지막 조각으로 검색하고, 고른 값을 그 조각만 바꾼다.
function attachSuggest(input, multi) {
  if (!input || input.dataset.suggest) return;
  input.dataset.suggest = "1";
  input.setAttribute("autocomplete", "off");
  const list = document.createElement("datalist");
  list.id = `sug-${++TICKER_LIST_SEQ}`;
  input.setAttribute("list", list.id);
  input.after(list);
  wireSymbolSuggest(input, list, multi);
}

function wireSymbolSuggest(input, list, multi) {
  let timer = null;
  let last = "";
  const tail = () => input.value.split(",").pop().trim();
  input.oninput = () => {
    const q = multi ? tail() : input.value.trim();
    if (timer) clearTimeout(timer);
    if (q.length < 1 || q === last) return;
    // 한 글자마다 부르면 yfinance 로 요청이 쏟아진다. 입력이 멎으면 부른다.
    timer = setTimeout(async () => {
      last = q;
      try {
        const rows = await api("/api/symbols/search?q=" + encodeURIComponent(q));
        // 쉼표 목록이면 앞 조각을 붙여 둔다 — datalist 는 값을 통째로 바꾸므로
        // 이렇게 해야 고른 순간 앞서 적은 종목이 날아가지 않는다.
        const head = multi ? input.value.slice(0, input.value.lastIndexOf(",") + 1) : "";
        list.innerHTML = rows.map(r => {
          const note = r.supported ? (r.name || "") : `${r.name || ""} — 주문 불가: ${r.reason}`;
          return `<option value="${esc(head + r.symbol)}">${esc(note)}</option>`;
        }).join("");
      } catch (err) {
        list.innerHTML = "";   // 검색 실패가 입력을 막지 않는다
      }
    }, 250);
  };
}

function addTickerRow(form, values) {
  const box = form.querySelector("[data-tickers]");
  // 목록은 **폼에서** 읽는다. 클로저로 붙들면 나중에 만든 전략이 새 행에도 안 뜬다.
  box.insertAdjacentHTML("beforeend", tickerRow(presetsOf(form)));
  const row = box.lastElementChild;
  fillTfSelect(row.querySelector('[data-t="timeframe"]'), "");
  row.querySelector('[data-t="timeframe"]').insertAdjacentHTML("afterbegin",
    '<option value="">기본</option>');
  row.querySelector('[data-t="timeframe"]').value = "";
  row.querySelector("[data-del-ticker]").onclick = () => row.remove();
  wireSymbolSuggest(row.querySelector('[data-t="symbol"]'), row.querySelector("datalist"), false);
  if (values) fillTickerRow(row, values);
  return row;
}

function fillTickerRow(row, t) {
  const set = (key, value) => {
    const el = row.querySelector(`[data-t="${key}"]`);
    if (el && value !== undefined && value !== null) el.value = value;
  };
  set("symbol", t.symbol);
  set("weight_pct", t.weight_pct);
  set("timeframe", t.timeframe);
  set("order_type", t.order_type);
  set("start", t.start);
  set("end", t.end);
  const sel = row.querySelector('[data-t="presets"]');
  [...sel.options].forEach(o => { o.selected = (t.presets || []).includes(o.value); });
  const entry = t.entry || {}, exit = t.exit || {};
  set("entry_count", entry.count); set("entry_trigger", entry.trigger);
  set("entry_step", entry.step_pct);
  set("exit_count", exit.count); set("exit_trigger", exit.trigger);
  set("exit_step", exit.step_pct);
  // 저장은 소수, 화면은 퍼센트 (0.05 -> 5)
  [["stop_pct", "stop_pct"], ["take_profit_pct", "take_profit_pct"],
   ["trailing_pct", "trailing_pct"]].forEach(([key, from]) => {
    const el = row.querySelector(`[data-t="${key}"]`);
    if (el && exit[from] !== undefined && exit[from] !== null && exit[from] !== "") {
      el.value = trim(String(Number(exit[from]) * 100));
    }
  });
  // 봉 수·기간·배수는 **그대로** 싣는다 (퍼센트 변환을 하지 않는다).
  ["max_bars_held", "atr_period", "atr_stop_mult", "atr_trailing_mult",
   "chandelier_mult"].forEach(k => {
    if (exit[k] === undefined || exit[k] === null || exit[k] === "") return;
    const el = row.querySelector(`[data-t="${k}"]`);
    if (el) el.value = exit[k];
  });
  ["stop", "strategy", "end_of_window"].forEach(k => {
    const el = row.querySelector(`[data-t="${k}"]`);
    if (el && exit[k] !== undefined) el.checked = !!exit[k];
  });
}

function readTickers(form) {
  return [...form.querySelectorAll("[data-ticker]")].map(row => {
    const v = (key) => {
      const el = row.querySelector(`[data-t="${key}"]`);
      return el ? el.value.trim() : "";
    };
    const on = (key) => row.querySelector(`[data-t="${key}"]`).checked;
    const scale = (kind) => ({
      count: Number(v(kind + "_count") || 1),
      trigger: v(kind + "_trigger") || "signal",
      step_pct: v(kind + "_step") || "0",
    });
    const t = {
      symbol: v("symbol"),
      presets: [...row.querySelector('[data-t="presets"]').selectedOptions].map(o => o.value),
      entry: scale("entry"),
      exit: {...scale("exit"), stop: on("stop"), strategy: on("strategy"),
             end_of_window: on("end_of_window")},
    };
    // 보호 청산 비율은 **퍼센트로 입력받아 소수로 보낸다** (5 -> 0.05).
    // 화면은 사람이 읽는 단위, 저장은 계산 단위. 섞이면 5% 가 500% 가 된다.
    [["stop_pct", "stop_pct"], ["take_profit_pct", "take_profit_pct"],
     ["trailing_pct", "trailing_pct"]].forEach(([key, out]) => {
      const raw = v(key);
      if (raw) t.exit[out] = String(Number(raw) / 100);
    });
    // 보유기간(봉 수)·ATR 기간·ATR 배수는 퍼센트가 아니다. 100 으로 나누면
    // "ATR 2배"가 "ATR 0.02배"가 되어 진입 즉시 청산된다.
    ["max_bars_held", "atr_period", "atr_stop_mult", "atr_trailing_mult",
     "chandelier_mult"].forEach(k => {
      if (v(k)) t.exit[k] = v(k);
    });
    // 빈 칸은 아예 보내지 않는다 — 서버가 defaults 로 채운다.
    ["weight_pct", "timeframe", "order_type", "start", "end"].forEach(k => {
      if (v(k)) t[k] = v(k);
    });
    return t;
  }).filter(t => t.symbol);
}

// -- 주문: 미리보기 → 확인 문구 → 전송 --------------------------------
function wireOrderForm(env) {
  const form = document.querySelector(`form[data-order="${env}"]`);
  if (!form) return;
  const status = document.querySelector(`[data-status="${env}"]`);
  const box = document.querySelector(`[data-confirm="${env}"]`);

  form.onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(form);
    const body = {env, symbol: fd.get("symbol"), side: fd.get("side"),
                  qty: fd.get("qty"), limit_price: fd.get("limit_price")};
    status.textContent = " 확인 중…";
    box.innerHTML = "";
    try {
      const p = await api("/api/order/preview", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body)});
      status.textContent = "";
      box.innerHTML = `<div class="${p.is_live ? "danger" : "box"}">
        <b>${p.is_live ? "실전 주문 — 실제 자금" : "모의 주문"}</b>
        <div class="kv">
          <div>심볼</div><div>${esc(p.symbol)} (${esc(p.exchange)})</div>
          <div>방향/수량</div><div>${esc(p.side)} ${esc(p.qty)}주</div>
          <div>지정가</div><div>$${esc(p.limit_price)}</div>
          <div>주문금액</div><div>$${esc(p.notional)} (한도 $${esc(p.max_order_notional_usd)})</div>
        </div>
        <div class="sub">보내려면 아래 문구를 <b>직접 입력</b>한다:
          <b>${esc(p.confirm_phrase)}</b></div>
        <input data-phrase="${env}" size="24" placeholder="여기에 위 문구를 입력">
        <button data-send="${env}" disabled>주문 전송</button>
        <span data-sent="${env}"></span>
      </div>`;
      // 문구가 정확히 일치할 때만 버튼을 연다. **편의일 뿐 방어선이 아니다** —
      // 서버(trading.py)가 같은 검사를 다시 하며, 그쪽이 진짜 게이트다.
      const phraseInput = box.querySelector(`[data-phrase="${env}"]`);
      const sendBtn = box.querySelector(`[data-send="${env}"]`);
      phraseInput.oninput = () => {
        sendBtn.disabled = phraseInput.value.trim() !== p.confirm_phrase;
      };
      sendBtn.onclick = async () => {
        const typed = phraseInput.value;
        const sent = box.querySelector(`[data-sent="${env}"]`);
        sent.textContent = " 전송 중…";
        try {
          const r = await api("/api/order/submit", {
            method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({...body, confirm: typed})});
          sent.innerHTML = ` <span class="ok">접수됨 ${esc(r.status)}
            (${esc(r.broker_order_id || r.client_order_id)})</span>`;
          loadTradeTab(env);
        } catch (err) {
          sent.innerHTML = ` <span class="err">${esc(err.message)}</span>`;
        }
      };
    } catch (err) {
      status.textContent = "";
      box.innerHTML = `<div class="err">${esc(err.message)}</div>`;
    }
  };
}

// -- 차트 (SVG 직접 그리기) -------------------------------------------
function drawChart(d) {
  const bars = d.bars;
  if (!bars.length) return '<div class="sub">봉이 없다</div>';
  const W = 1000, H = 320, PAD = 40;
  const highs = bars.map(b => +b.high), lows = bars.map(b => +b.low);
  const hi = Math.max(...highs), lo = Math.min(...lows);
  const span = (hi - lo) || 1;
  const x = i => PAD + (i * (W - PAD * 2)) / Math.max(1, bars.length - 1);
  const y = v => H - PAD - ((v - lo) / span) * (H - PAD * 2);
  const bw = Math.max(1, (W - PAD * 2) / bars.length * 0.6);

  const candles = bars.map((b, i) => {
    const o = +b.open, c = +b.close;
    const up = c >= o;
    const col = up ? "#197d19" : "#c02020";
    const top = y(Math.max(o, c)), bot = y(Math.min(o, c));
    return `<line x1="${x(i)}" y1="${y(+b.high)}" x2="${x(i)}" y2="${y(+b.low)}"
              stroke="${col}" stroke-width="1"/>
            <rect x="${x(i) - bw / 2}" y="${top}" width="${bw}"
              height="${Math.max(1, bot - top)}" fill="${col}"/>`;
  }).join("");

  const lineFor = (vals, col) => {
    let path = "", started = false;
    vals.forEach((v, i) => {
      if (v === null) { started = false; return; }
      path += (started ? "L" : "M") + x(i).toFixed(1) + "," + y(v).toFixed(1) + " ";
      started = true;
    });
    return path ? `<path d="${path}" fill="none" stroke="${col}" stroke-width="1.2"/>` : "";
  };
  const inds = Object.entries(d.indicators)
    .filter(([k]) => k.startsWith("sma"))
    .map(([k, v], n) => lineFor(v, n === 0 ? "#1f6feb" : "#a371f7")).join("");

  // 체결 마커: 차트 구간 안의 것만
  const t0 = new Date(bars[0].ts).getTime();
  const t1 = new Date(bars[bars.length - 1].ts).getTime();
  const marks = (d.fills || []).map(f => {
    const t = new Date(f.ts).getTime();
    if (t < t0 || t > t1) return "";
    const i = Math.round(((t - t0) / Math.max(1, t1 - t0)) * (bars.length - 1));
    const py = y(+f.price);
    const col = f.side === "BUY" ? "#1f6feb" : "#d29922";
    return `<circle cx="${x(i)}" cy="${py}" r="4" fill="${col}"
              stroke="#fff" stroke-width="1"><title>${esc(f.side)} ${esc(f.qty)}
              @ ${esc(f.price)}</title></circle>`;
  }).join("");

  const axis = `<line x1="${PAD}" y1="${H - PAD}" x2="${W - PAD}" y2="${H - PAD}"
      stroke="#8886"/><line x1="${PAD}" y1="${PAD}" x2="${PAD}" y2="${H - PAD}" stroke="#8886"/>
    <text x="4" y="${y(hi) + 4}" font-size="10" fill="#888">${hi.toFixed(2)}</text>
    <text x="4" y="${y(lo) + 4}" font-size="10" fill="#888">${lo.toFixed(2)}</text>`;

  return `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">
    ${axis}${candles}${inds}${marks}</svg>
    <div class="sub">캔들 ${bars.length}개 · 파란/보라선 = SMA ·
      점 = 체결(파랑 매수, 주황 매도)</div>`;
}

$("ch-form").onsubmit = async (e) => {
  e.preventDefault();
  $("ch-status").textContent = " 불러오는 중…";
  try {
    const d = await api(`/api/chart?symbol=${encodeURIComponent($("ch-symbol").value)}` +
      `&tf=${encodeURIComponent($("ch-tf").value)}&limit=${encodeURIComponent($("ch-limit").value)}`);
    $("ch-status").textContent = "";
    kv($("ch-meta"), {심볼: d.symbol, 타임프레임: d.timeframe,
      "표시 봉": d.count, "저장된 봉": d.total_stored,
      구간: `${d.bars[0].ts} ~ ${d.bars[d.bars.length - 1].ts}`});
    $("ch-plot").innerHTML = drawChart(d);

    const last = (arr) => {
      for (let i = arr.length - 1; i >= 0; i--) if (arr[i] !== null) return arr[i];
      return null;
    };
    $("ch-ind").innerHTML = table(
      Object.entries(d.indicators).map(([k, v]) => ({
        name: k, value: last(v) === null ? "—" : (+last(v)).toFixed(4),
        valid: v.filter(x => x !== null).length})),
      [{label: "지표", key: "name"}, {label: "최근값", key: "value", num: true},
       {label: "유효 봉", key: "valid", num: true}]);

    $("ch-fills").innerHTML = table(d.fills, [
      {label: "시각", key: "ts"}, {label: "방향", key: "side"},
      {label: "수량", key: "qty", num: true}, {label: "가격", key: "price", num: true},
      {label: "수수료", key: "fee", num: true}]);
  } catch (err) {
    $("ch-status").textContent = "";
    $("ch-meta").innerHTML = ""; $("ch-ind").innerHTML = ""; $("ch-fills").innerHTML = "";
    const box = noBarsBox(err);
    $("ch-plot").innerHTML = "";
    if (box) $("ch-plot").append(box);
    else $("ch-plot").innerHTML = `<div class="err">${esc(err.message)}</div>`;
  }
};

// -- 전략 빌더 ---------------------------------------------------------
let RULE_META = null;

function operandFields(side) {
  // 피연산자 하나: 종류 → 이름 → 인자.
  //
  // ★ 지표 13개와 TA-Lib 99개를 **한 목록**에 담는다. 예전에는 종류를 TA-Lib
  // 함수로 바꿔야 99개가 나왔는데, 사용자가 그 단계를 찾지 못하면 지표가
  // 13개뿐인 것과 같다. 있는 것을 못 찾으면 없는 것이다.
  //
  // 값에 종류를 접두사로 넣어(`indicator:rsi` / `talib:CCI`) 서버로 보낼 때
  // 갈린다 — 사용자는 그 구분을 몰라도 된다.
  // 오른쪽 기본값은 **상수**다. 양쪽 다 지표로 두면 `adx < adx` 로 시작하는데,
  // 그건 항상 거짓이라 **절대 걸리지 않는 규칙**이고 "지표를 두 개 골라야 하나"로
  // 읽힌다. 가장 흔한 조건은 `지표 < 상수`(RSI < 30)다.
  const right = side === "r";
  return `<select data-f="${side}-kind">
      <option value="indicator"${right ? "" : " selected"}>지표</option>
      <option value="price">가격</option>
      <option value="const"${right ? " selected" : ""}>상수</option>
    </select>
    <select data-f="${side}-ind">${indicatorOptions()}</select>
    <select data-f="${side}-price" style="display:none">${RULE_META.prices.map(p =>
      `<option>${esc(p)}</option>`).join("")}</select>
    <input data-f="${side}-const" size="6" value="${right ? 30 : 0}"
      style="display:${right ? "" : "none"}">
    <select data-f="${side}-taout" style="display:none"></select>
    <span data-f="${side}-args"></span>
    <span data-f="${side}-shared" style="display:none">
      <label title="N봉 전의 값을 쓴다. 0 이면 현재 봉.">
        ←<input data-f="${side}-offset" size="2" value="0"></label>
      <label title="계열에 곱할 배수. 1 이면 그대로.">
        ×<input data-f="${side}-mult" size="4" value="1"></label>
    </span>`;
}

function indicatorOptions() {
  // 그룹은 `<optgroup>` 으로 나눈다 — 112개를 평평하게 늘어놓으면 못 찾는다.
  const ind = RULE_META.indicators;
  // 구간 항목을 맨 앞에 둔다 — 돌파 전략의 재료이고, TA-Lib 99개에 묻히면 못 찾는다.
  const win = RULE_META.windows || [];
  let html = win.length
    ? `<optgroup label="구간 ${win.length}개 (직전 N봉, 현재 봉 제외)">` +
      win.map(w => {
        const what = w === "highest" ? "최고가" : w === "lowest" ? "최저가" : "평균 거래량";
        return `<option value="window:${esc(w)}">${esc(w)} — 직전 N봉의 ${what}</option>`;
      }).join("") + `</optgroup>`
    : "";
  html += `<optgroup label="지표 ${ind.length}개 (numpy·TA-Lib 값 일치)">` +
    ind.map(i => `<option value="indicator:${esc(i)}">${esc(i)}</option>`).join("") +
    `</optgroup>`;
  // 차트 패턴 — 자바에서 옮긴 20종. 성립하면 ±100 이라 상수 0 과 비교해 쓴다.
  // 구간 항목과 마찬가지로 TA-Lib 99개에 묻히지 않게 지표 바로 뒤에 둔다.
  const pat = Object.keys(RULE_META.patterns || {});
  if (pat.length) {
    html += `<optgroup label="차트 패턴 ${pat.length}개 (성립 시 ±100 → 0과 비교)">` +
      pat.map(pn => `<option value="pattern:${esc(pn)}">${esc(pn)}</option>`).join("") +
      `</optgroup>`;
  }
  // 캔들패턴 — 자바에서 고를 수 있는 것을 여기서도 고를 수 있어야 한다.
  // TA-Lib 미설치면 서버가 빈 목록을 주므로 그룹 자체가 안 나온다.
  // 재무 지표 — 봉이 아니라 분기 실적에서 온다. 인자가 없다.
  const fun = RULE_META.fundamentals || [];
  if (fun.length) {
    html += `<optgroup label="재무 ${fun.length}개 · FMP 키 필요 (분기 실적 기준)">` +
      fun.map(f => `<option value="fundamental:${esc(f)}">${esc(f)} — ` +
        `${f === "per" ? "주가수익비율 (종가 ÷ TTM EPS)" : "주당순이익 (TTM)"}</option>`
      ).join("") + `</optgroup>`;
  }
  const cdl = Object.keys(RULE_META.candles || {});
  if (cdl.length) {
    html += `<optgroup label="캔들패턴 ${cdl.length}개 · TA-Lib (성립 시 ±100 → 0과 비교)">` +
      cdl.map(cn => `<option value="candle:${esc(cn)}">${esc(cn)}</option>`).join("") +
      `</optgroup>`;
  }
  const ta = RULE_META.talib;
  if (!ta.available) return html;
  ta.groups.forEach(g => {
    const fns = ta.functions.filter(f => f.group === g);
    html += `<optgroup label="${esc(g)} — TA-Lib ${fns.length}개">` +
      fns.map(f => {
        const label = f.display_name ? `${f.name} · ${f.display_name}` : f.name;
        return `<option value="talib:${esc(f.name)}">${esc(label)}</option>`;
      }).join("") + `</optgroup>`;
  });
  return html;
}

function talibInfo(name) {
  // 서버가 준 메타데이터에서 함수 하나를 찾는다. 없으면 null.
  const list = RULE_META.talib.functions;
  for (let i = 0; i < list.length; i++) if (list[i].name === name) return list[i];
  return null;
}

function condRow(kind, idx) {
  return `<div class="sub" data-cond="${kind}" data-idx="${idx}"
      style="margin-bottom:6px">
    ${operandFields("l")}
    <select data-f="op">${RULE_META.operators.map(o =>
      `<option>${esc(o)}</option>`).join("")}</select>
    ${operandFields("r")}
    <button type="button" data-del>삭제</button>
  </div>`;
}

function wireCondRow(row) {
  ["l", "r"].forEach(side => {
    const kindSel = row.querySelector(`[data-f="${side}-kind"]`);
    const indSel = row.querySelector(`[data-f="${side}-ind"]`);
    const priceSel = row.querySelector(`[data-f="${side}-price"]`);
    const constIn = row.querySelector(`[data-f="${side}-const"]`);
    const taOutSel = row.querySelector(`[data-f="${side}-taout"]`);
    const argsBox = row.querySelector(`[data-f="${side}-args"]`);

    // 기존 13개: 인자 이름만 서버가 주므로 기본값은 여기서 정한다.
    // 구간 항목(`window:highest`)도 인자가 `period` 하나뿐이라 같은 경로를 쓴다.
    const renderIndicatorArgs = (name) => {
      const names = (RULE_META.indicator_args[name]
        || (RULE_META.window_args || {})[name] || []);
      taOutSel.style.display = "none";
      argsBox.innerHTML = names.map(n => {
        // 기본값 표. `mult` 는 1(배수 없음)이 기본이다.
        const DEFAULTS = {mult: 1, nbdev: 2, period: 20, fast: 12, slow: 26,
                          signal: 9, fastk: 14};
        const def = DEFAULTS[n] !== undefined ? DEFAULTS[n] : 3;
        return ` ${esc(n)}<input data-arg="${esc(n)}" size="4" value="${def}">`;
      }).join("");
    };
    // TA-Lib: 기본값을 추측하지 않는다. 서버 메타데이터가 실물 기본값을 준다.
    const renderTalibArgs = (name) => {
      const info = talibInfo(name);
      if (!info) { argsBox.innerHTML = ""; taOutSel.style.display = "none"; return; }
      // 출력이 여러 개인 함수는 성분을 골라야 한다 (MACD.macdsignal).
      taOutSel.innerHTML = info.outputs.map(o => `<option>${esc(o)}</option>`).join("");
      taOutSel.style.display = info.outputs.length > 1 ? "" : "none";
      argsBox.innerHTML = Object.keys(info.parameters).map(n => {
        const choices = info.param_enums[n];
        // matype 처럼 뜻이 있는 정수는 이름으로 고르게 한다. 저장은 정수 그대로다.
        if (choices)
          return ` ${esc(n)}<select data-arg="${esc(n)}">${choices.map(c =>
            `<option value="${c.value}">${esc(c.short)}</option>`).join("")}</select>`;
        const def = esc(String(info.parameters[n]));
        return ` ${esc(n)}<input data-arg="${esc(n)}" size="5" value="${def}">`;
      }).join("");
    };
    // 패턴: TA-Lib 과 같이 **기본값을 추측하지 않는다.** 서버가 자바 `RuleFactory`
    // 의 실물 기본값을 주므로, 사용자가 자바에서 본 값과 다른지 눈으로 볼 수 있다.
    const renderPatternArgs = (name) => {
      const defaults = (RULE_META.patterns || {})[name] || {};
      taOutSel.style.display = "none";
      argsBox.innerHTML = Object.keys(defaults).map(pn =>
        ` ${esc(pn)}<input data-arg="${esc(pn)}" size="5" value="${esc(String(defaults[pn]))}">`
      ).join("");
    };
    // 캔들패턴: 61개 중 7개만 penetration 을 받는다. 나머지는 인자 칸이 없다.
    const renderCandleArgs = (name) => {
      const defaults = (RULE_META.candles || {})[name] || {};
      taOutSel.style.display = "none";
      argsBox.innerHTML = Object.keys(defaults).map(cn =>
        ` ${esc(cn)}<input data-arg="${esc(cn)}" size="5" value="${esc(String(defaults[cn]))}">`
      ).join("");
    };
    const renderArgs = () => {
      const [kind, name] = splitPick(indSel.value);
      if (kind === "talib") renderTalibArgs(name);
      else if (kind === "pattern") renderPatternArgs(name);
      else if (kind === "candle") renderCandleArgs(name);
      // 재무 지표는 인자가 없다. 기간을 고를 수 있는 것처럼 보이면 안 된다.
      else if (kind === "fundamental") { taOutSel.style.display = "none"; argsBox.innerHTML = ""; }
      else renderIndicatorArgs(name);
    };
    const sharedBox = row.querySelector(`[data-f="${side}-shared"]`);
    const sync = () => {
      const k = kindSel.value;
      // `offset`(N봉 전)·`mult`(배수)는 상수를 뺀 모든 종류가 받는다.
      // 패턴류는 ±100 이라 배수가 뜻이 없으므로 배수 칸만 감춘다.
      const [pickKind] = splitPick(indSel.value);
      sharedBox.style.display = k === "const" ? "none" : "";
      const multBox = sharedBox.querySelector(`[data-f="${side}-mult"]`).parentElement;
      const isPat = k === "indicator" && (pickKind === "pattern" || pickKind === "candle");
      multBox.style.display = isPat ? "none" : "";
      indSel.style.display = k === "indicator" ? "" : "none";
      argsBox.style.display = k === "indicator" ? "" : "none";
      priceSel.style.display = k === "price" ? "" : "none";
      constIn.style.display = k === "const" ? "" : "none";
      if (k === "indicator") renderArgs();
      else taOutSel.style.display = "none";
    };
    kindSel.onchange = sync;
    indSel.onchange = renderArgs;
    sync();
  });
  row.querySelector("[data-del]").onclick = () => row.remove();
}

// `indicator:rsi` / `talib:CCI` → [종류, 이름].
function splitPick(value) {
  const at = value.indexOf(":");
  return at < 0 ? ["indicator", value] : [value.slice(0, at), value.slice(at + 1)];
}

// `offset`·`mult` 는 상수를 뺀 모든 피연산자에 붙는다. 기본값이면 싣지 않는다 —
// 프리셋 YAML 에 `offset: 0` 이 잔뜩 쌓이면 읽기 어려워진다.
function withShared(row, side, operand) {
  const off = Number(row.querySelector(`[data-f="${side}-offset"]`).value || 0);
  const mul = Number(row.querySelector(`[data-f="${side}-mult"]`).value || 1);
  if (off) operand.offset = off;
  if (mul && mul !== 1 && operand.kind !== "pattern" && operand.kind !== "candle") {
    operand.mult = mul;
  }
  return operand;
}

function readOperand(row, side) {
  const k = row.querySelector(`[data-f="${side}-kind"]`).value;
  if (k === "const")
    return {kind: "const", value: Number(row.querySelector(`[data-f="${side}-const"]`).value)};
  if (k === "price")
    return withShared(row, side,
      {kind: "price", name: row.querySelector(`[data-f="${side}-price"]`).value});

  const args = {};
  row.querySelectorAll(`[data-f="${side}-args"] [data-arg]`).forEach(i => {
    args[i.dataset.arg] = Number(i.value);
  });
  // 목록은 하나지만 서버로는 종류가 갈려 나간다 — 값의 접두사가 그 답이다.
  const [kind, name] = splitPick(row.querySelector(`[data-f="${side}-ind"]`).value);
  if (kind === "window") return withShared(row, side, {kind: "window", name, args});
  if (kind === "pattern") return withShared(row, side, {kind: "pattern", name, args});
  if (kind === "candle") return withShared(row, side, {kind: "candle", name, args});
  if (kind === "fundamental") return withShared(row, side, {kind: "fundamental", name});
  if (kind !== "talib") return withShared(row, side, {kind: "indicator", name, args});

  const info = talibInfo(name);
  // 출력이 하나면 성분을 붙이지 않는다. 여러 개면 반드시 붙인다 — 서버가
  // 성분 없는 다중 출력을 거부한다(어느 계열인지 알 수 없으므로).
  const out = row.querySelector(`[data-f="${side}-taout"]`).value;
  return withShared(row, side, {
    kind: "talib",
    name: (info && info.outputs.length > 1) ? name + "." + out : name,
    args,
  });
}

function readConditions(kind) {
  return [...document.querySelectorAll(`#bd-${kind} [data-cond]`)].map(row => ({
    left: readOperand(row, "l"),
    op: row.querySelector('[data-f="op"]').value,
    right: readOperand(row, "r"),
  }));
}

function addCond(kind) {
  const box = $(`bd-${kind}`);
  const idx = box.children.length;
  box.insertAdjacentHTML("beforeend", condRow(kind, idx));
  wireCondRow(box.lastElementChild);
}

async function loadBuilder() {
  if (!RULE_META) {
    RULE_META = await api("/api/rules/meta");
    fillTfSelect($("bd-tf"), "1d");
    document.querySelectorAll("[data-add-cond]").forEach(b =>
      b.onclick = () => addCond(b.dataset.addCond));
    addCond("entry");   // 진입 조건은 최소 1개 필요하다
    addCond("exit");
    $("bd-create").onclick = createPreset;
  }
  await loadPresets();
}

async function createPreset() {
  $("bd-status").textContent = " 저장 중…";
  $("bd-result").innerHTML = "";
  try {
    const r = await api("/api/presets/create", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        name: $("bd-name").value, label: $("bd-label").value,
        // 종목·기간·자본은 백테스트의 인자다. 전략에는 넣지 않는다.
        timeframe: $("bd-tf").value, stop_pct: $("bd-stop").value,
        rules: {entry: readConditions("entry"), exit: readConditions("exit")},
      })});
    $("bd-status").innerHTML = ' <span class="ok">저장됨</span>';
    $("bd-result").innerHTML = `<div class="box">
      <b>${esc(r.preset)}</b> 저장됨 — 아직 <span class="warn">미검증</span>이다.
      <div class="sub">자동매매에 넣으려면 <b>전략 검증</b> 탭에서 이 전략을 골라
        자바에서 본 성적을 옮겨 적을 것. 그때 검증 기록이 붙는다.</div></div>`;
    await loadPresets();
  } catch (err) {
    $("bd-status").textContent = "";
    $("bd-result").innerHTML = `<div class="err">${esc(err.message)}</div>`;
  }
}

async function loadPresets() {
  const rows = await api("/api/presets");
  $("bd-presets").innerHTML = rows.length ? `<table><thead><tr>
    <th>ID</th><th>이름</th><th>TF</th><th>심볼</th><th>검증</th>
    <th>수익률</th><th>규칙</th><th></th></tr></thead><tbody>` +
    rows.map(p => `<tr>
      <td><b>${esc(p.name)}</b></td><td>${esc(p.label)}</td>
      <td>${esc(p.timeframe)}</td><td>${esc((p.symbols || []).join(" "))}</td>
      <td>${p.validated ? '<span class="ok">OK</span>'
                        : '<span class="warn">미검증</span>'}</td>
      <td class="num">${p.backtest ? esc(p.backtest.total_return_pct) + "%" : "—"}</td>
      <td class="sub">${esc(describeRules(p.rules))}</td>
      <td><button data-del-preset="${esc(p.name)}">삭제</button></td>
    </tr>`).join("") + "</tbody></table>"
    : '<div class="sub">저장된 전략이 없다</div>';
  document.querySelectorAll("[data-del-preset]").forEach(b => b.onclick = async () => {
    await api("/api/presets/delete", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({name: b.dataset.delPreset})});
    loadPresets();
  });
}

function describeRules(rules) {
  const one = (o) => o.kind === "const" ? o.value
    : o.kind === "price" ? o.name
    : `${o.name}(${Object.values(o.args || {}).join(",")})`;
  const part = (cs) => (cs || []).map(c => `${one(c.left)} ${c.op} ${one(c.right)}`).join(" AND ");
  return `진입: ${part(rules.entry) || "—"} / 청산: ${part(rules.exit) || "—"}`;
}

// -- 백테스트 ---------------------------------------------------------
$("dl-form").onsubmit = async (e) => {
  e.preventDefault();
  const status = $("dl-status"), out = $("dl-result");
  const symbol = $("dl-symbol").value.trim();
  if (!symbol) { status.innerHTML = ' <span class="err">심볼을 입력할 것</span>'; return; }
  status.textContent = " 받는 중… (종목·기간에 따라 수십 초)";
  out.innerHTML = "";
  try {
    const r = await api("/api/data/sync", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({symbol, tf: $("dl-tf").value, from: $("dl-from").value}),
    });
    status.innerHTML = ' <span class="ok">완료</span>';
    out.innerHTML = `<div class="box"><b>${esc(r.symbol)}</b> ${esc(r.tf)} —
      받은 봉 ${r.fetched}, 저장 ${r.stored}
      ${r.note ? "(" + esc(r.note) + ")" : ""}
      ${r.vendor ? '<div class="sub">벤더 ' + esc(r.vendor) + ' · ' +
        esc(String(r.start).slice(0, 10)) + ' ~ ' + esc(String(r.end).slice(0, 10)) + '</div>' : ''}
      </div>`;
    loadData();
  } catch (err) {
    status.innerHTML = ` <span class="err">${esc(err.message)}</span>`;
  }
};

async function loadBacktest() {
  // 백테스트 실행은 자바가 한다. 여기 남은 것은 **자바 결과 가져오기** 뿐이다.
  const presets = await api("/api/presets");
  // ★ 맨 위에 "새로 만들기". 자바 규칙 JSON 만 있으면 전략을 손으로 만들 필요가
  // 없다 — 옮겨 적는 단계가 없으면 오타가 날 자리도 없다.
  const NEW = "__new__";
  $("imp-preset").innerHTML =
    `<option value="${NEW}">➕ 자바 규칙으로 새 전략 만들기</option>` +
    presets.map(p => {
      const src = !p.backtest ? " · 미검증"
        : p.backtest.source === "java" ? " · 자바 검증됨"
        : " · 출처 없음(시작 불가)";
      return `<option value="${esc(p.name)}">${esc(p.label || p.name)}` +
        ` (${esc(p.timeframe)})${src}</option>`;
    }).join("");
  if (!$("imp-new-tf").options.length) fillTfSelect($("imp-new-tf"), "1d");
  const syncNew = () => {
    $("imp-new-box").style.display = $("imp-preset").value === NEW ? "" : "none";
  };
  $("imp-preset").onchange = syncNew;
  syncNew();
}

// -- 데이터 -----------------------------------------------------------
async function loadData() {
  // 받기 폼 배선 — 탭에 처음 들어올 때 한 번만.
  if (!$("dl-tf").options.length) fillTfSelect($("dl-tf"), "1d");
  attachSuggest($("dl-symbol"), false);
  const d = await api("/api/data");
  $("stored").innerHTML = table(d, [
    {label: "심볼", key: "symbol"}, {label: "TF", key: "timeframe"},
    {label: "연도", key: "years"}, {label: "파일", key: "files", num: true},
    {label: "크기(KB)", num: true, get: r => Math.round(r.bytes / 1024)}]);
  const o = OVERVIEW || (await loadOverview());
  kv($("market"), o.market);
  kv($("config"), o.config);
}

// -- 전략·거래소 ------------------------------------------------------
$("sym-form").onsubmit = async (e) => {
  e.preventDefault();
  const q = $("sym-q").value.trim();
  if (!q) return;
  $("sym-status").textContent = " 검색 중…";
  $("sym-results").innerHTML = "";
  try {
    const rows = await api("/api/symbols/search?q=" + encodeURIComponent(q));
    $("sym-status").textContent = ` ${rows.length}건`;
    $("sym-results").innerHTML = rows.length ? `<table><thead><tr>
      <th>심볼</th><th>이름</th><th>거래소</th><th>Yahoo</th><th>등록</th></tr></thead><tbody>` +
      rows.map(r => `<tr>
        <td><b>${esc(r.symbol)}</b></td>
        <td>${esc(r.name)}</td>
        <td>${r.supported ? `<span class="ok">${esc(r.kis_exchange)}</span>`
                          : `<span class="warn">불가</span>`}</td>
        <td>${esc(r.yf_exchange)} / ${esc(r.quote_type)}</td>
        <td>${r.supported
              ? `<button data-add="${esc(r.symbol)}">추가</button>`
              : `<span class="sub">${esc(r.reason)}</span>`}</td>
      </tr>`).join("") + "</tbody></table>"
      : '<div class="sub">결과 없음</div>';
    document.querySelectorAll("#sym-results button[data-add]").forEach(b => {
      b.onclick = async () => {
        b.disabled = true; b.textContent = "…";
        try {
          const res = await api("/api/symbols/add", {
            method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({symbol: b.dataset.add})});
          b.textContent = res.already_present ? "이미 있음" : `${res.exchange} 등록됨`;
          loadCatalogExchanges();
        } catch (err) {
          b.textContent = "실패";
          b.parentElement.innerHTML += `<div class="err">${esc(err.message)}</div>`;
        }
      };
    });
  } catch (err) {
    $("sym-status").textContent = "";
    $("sym-results").innerHTML = `<div class="err">${esc(err.message)}</div>`;
  }
};

async function loadCatalogExchanges() {
  const e = await api("/api/exchanges");
  $("exchanges").innerHTML = e.error
    ? `<div class="err">${esc(e.error)}</div>`
    : `<div class="sub">총 ${esc(e.total)}개</div>` + table(
        Object.entries(e.by_exchange).map(
          ([k, v]) => ({ex: k, n: v.length, syms: v.join(" ")})),
        [{label: "거래소", key: "ex"}, {label: "수", key: "n", num: true},
         {label: "심볼", key: "syms"}]);
}

async function loadCatalog() {
  const s = await api("/api/strategies");
  $("strategies").innerHTML = table(s, [
    {label: "이름", key: "name"}, {label: "클래스", key: "class"},
    {label: "파라미터", get: r => r.error ? "ERROR: " + r.error
       : (r.params || []).map(p => `${p.name}:${p.type}=${p.default}`).join(", ")}]);
  await loadCatalogExchanges();
  const u = await api("/api/universe");
  $("universe").innerHTML = u.error
    ? `<div class="err">${esc(u.error)}</div>`
    : table(Object.entries(u.groups).map(([k, v]) => ({g: k, n: v})),
        [{label: "그룹", key: "g"}, {label: "심볼 수", key: "n", num: true}]);
}

// -- 리포트 -----------------------------------------------------------
async function loadReports() {
  const r = await api("/api/reports");
  $("reports-list").innerHTML = table(r, [
    {label: "파일", get: x => x.name},
    {label: "크기(KB)", num: true, get: x => Math.round(x.bytes / 1024)},
    {label: "생성", key: "modified"}]);
  document.querySelectorAll("#reports-list tbody tr").forEach((tr, i) => {
    const name = r[i].name;
    tr.cells[0].innerHTML =
      `<a href="/reports/${encodeURIComponent(name)}" target="_blank">${esc(name)}</a>`;
  });
}

// -- 자바 검증 결과 가져오기 ------------------------------------------
// 게이트 5를 **열지 않고** 통과시키는 유일한 경로다. 값은 사람이 옮겨 적으므로
// 서버가 다시 검사한다(0체결·MDD -100% 이하·봉수보다 많은 체결).
$("imp-form").onsubmit = async (e) => {
  e.preventDefault();
  const st = $("imp-status");
  st.textContent = " 가져오는 중…";
  const val = (id) => $(id).value.trim();
  try {
    const r = await api("/api/presets/import-backtest", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        // "새로 만들기"면 입력한 이름으로 만든다. 서버가 없는 이름을 보면
        // 규칙 JSON 으로 전략을 만들고 검증 기록까지 붙인다.
        preset: val("imp-preset") === "__new__" ? val("imp-new-name") : val("imp-preset"),
        timeframe: val("imp-new-tf"),
        // 화면은 퍼센트, 저장은 소수 (5 -> 0.05).
        stop_pct: val("imp-new-stop") ? String(Number(val("imp-new-stop")) / 100) : "",
        symbol: val("imp-symbol"),
        bars: val("imp-bars"), fills: val("imp-fills"),
        total_return_pct: val("imp-ret"), max_drawdown_pct: val("imp-mdd"),
        win_rate_pct: val("imp-win"), sharpe: val("imp-sharpe"),
        start: val("imp-start"), end: val("imp-end"), note: val("imp-note"),
        // 빈 문자열이면 서버가 "대조 안 함"으로 처리한다.
        rules: val("imp-rules"),
      })});
    const matched = r.created
      ? '<span class="ok">자바 규칙으로 전략을 만들었다 — 옮겨 적기 자체가 없다</span>'
      : r.rules_matched
      ? '<span class="ok">규칙 대조됨</span>'
      : '<span class="warn">규칙 대조 안 됨 — 옮겨 적기가 맞는지 아무도 확인하지 않았다</span>';
    st.innerHTML = ` <span class="ok">${esc(r.preset)} 검증됨 (출처 ${esc(r.source)})` +
      ` — 자동매매에 넣을 수 있다</span> · ${matched}`;
    loadBacktest();
  } catch (err) {
    st.innerHTML = ` <span class="err">${esc(err.message)}</span>`;
  }
};

const LOADERS = {
  live: () => loadTradeTab("live"), paper: () => loadTradeTab("paper"),
  chart: async () => {
    if (!$("ch-tf").options.length) fillTfSelect($("ch-tf"), "1d");
    attachSuggest($("ch-symbol"), false);
  },
  builder: loadBuilder,
  backtest: loadBacktest, data: loadData, catalog: loadCatalog, reports: loadReports,
};

async function load(tab) {
  try { await loadOverview(); await LOADERS[tab](); }
  catch (err) {
    const el = $(tab).querySelector("div") || $(tab);
    el.innerHTML = `<div class="err">${esc(err.message)}</div>`;
  }
}

load("live");
setInterval(() => loadOverview().catch(() => {}), 15000);
</script>
</body>
</html>
"""


#: `.format()` 이 아니라 `replace` 로 끼운다 — 본문의 JS 가 `${...}` 템플릿 리터럴과
#: `{c}` 같은 중괄호를 잔뜩 쓰므로 포맷 문자열로 다루면 전부 깨진다.
PAGE_HTML = (
    _PAGE_TEMPLATE.replace("{GROUP_FORM}", GROUP_FORM)
    .replace("{ACCOUNT_BLOCK_LIVE}", ACCOUNT_BLOCK.replace("{ENV}", "live"))
    .replace("{ACCOUNT_BLOCK_PAPER}", ACCOUNT_BLOCK.replace("{ENV}", "paper"))
)
