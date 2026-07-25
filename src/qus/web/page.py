"""대시보드 HTML 한 장.

**디자인은 목적이 아니다.** 기능이 전부 닿는지 확인하는 화면이므로, 스타일은
읽을 수 있을 만큼만 두고 빌드 도구·프레임워크·외부 CDN 을 쓰지 않는다.
파일 하나로 끝나야 `python -m qus.cli web` 만으로 뜬다.

문자열로 들고 있는 이유: 패키지 데이터 파일을 추가하면 wheel 빌드 설정
(`[tool.hatch.build]`)까지 건드려야 한다. 화면 한 장에 그만한 값이 없다.
"""

PAGE_HTML = """<!DOCTYPE html>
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
  h2 { font-size: 14px; margin: 20px 0 6px; border-bottom: 1px solid #8888; padding-bottom: 3px; }
  .sub { opacity: .7; font-size: 12px; margin-bottom: 12px; }
  nav button { margin: 0 4px 4px 0; padding: 4px 10px; cursor: pointer; }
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
  form { font-size: 12px; margin-bottom: 10px; }
  label { display: inline-block; margin: 0 10px 6px 0; }
  input, select { font-family: inherit; font-size: 12px; padding: 2px 4px; }
  pre { font-size: 12px; background: #8881; padding: 8px; overflow-x: auto; max-height: 340px; }
  .err { color: #c02020; white-space: pre-wrap; font-size: 12px; }
  .banner { border: 2px solid; padding: 8px; margin-bottom: 12px; font-size: 13px; }
</style>
</head>
<body>
<h1>qus dashboard</h1>
<div class="sub">로컬 전용(127.0.0.1). <b>주문 기능 없음</b>
  — 페이퍼/실전 세션은 CLI 로만 시작한다.</div>

<div id="banner" class="banner">로딩 중…</div>

<nav>
  <button data-tab="overview" class="on">상태</button>
  <button data-tab="backtest">백테스트</button>
  <button data-tab="account">계좌</button>
  <button data-tab="data">데이터</button>
  <button data-tab="catalog">전략·거래소</button>
  <button data-tab="reports">리포트</button>
</nav>

<section id="overview" class="on">
  <h2>안전 게이트</h2><div id="gates" class="kv"></div>
  <h2>시장</h2><div id="market" class="kv"></div>
  <h2>유효 설정 (비밀 마스킹)</h2><div id="config" class="kv"></div>
</section>

<section id="backtest">
  <h2>백테스트 실행</h2>
  <div class="sub">CLI 와 <b>같은 엔진·같은 체결 모델</b>로 돈다.
    저장된 봉만 쓴다(네트워크 없음).</div>
  <form id="bt-form">
    <label>전략 <select id="bt-strategy"></select></label>
    <label>심볼 <input id="bt-symbol" value="AAPL" size="8"></label>
    <label>TF <select id="bt-tf"></select></label>
    <label>자본 <input id="bt-cash" value="100000" size="10"></label>
    <label>from <input id="bt-from" placeholder="YYYY-MM-DD" size="10"></label>
    <label>to <input id="bt-to" placeholder="YYYY-MM-DD" size="10"></label>
    <br>
    <label>파라미터(JSON)
      <input id="bt-params" placeholder='{"fast": 10, "slow": 30}' size="40"></label>
    <button type="submit">실행</button>
    <span id="bt-status"></span>
  </form>
  <div id="bt-params-hint" class="sub"></div>
  <div id="bt-result"></div>
</section>

<section id="account">
  <h2>엔진 스냅샷</h2>
  <div class="sub">엔진이 아는 상태다. KIS 잔고와의 대조는 세션의 reconcile 이 한다.</div>
  <div id="pf" class="kv"></div>
  <div id="pf-positions"></div>
  <h2>미체결 / UNKNOWN 주문</h2>
  <div class="sub">UNKNOWN 이 있으면 <b>그 심볼은 신규 주문이 막혀 있다</b>.</div>
  <div id="orders"></div>
  <h2>체결 기록</h2><div id="fills"></div>
</section>

<section id="data">
  <h2>저장된 봉</h2>
  <div class="sub">data/parquet 를 훑는다. 없으면 <code>data sync</code> 로 수집.</div>
  <div id="stored"></div>
</section>

<section id="catalog">
  <h2>등록된 전략</h2><div id="strategies"></div>
  <h2>심볼 검색 · 등록</h2>
  <div class="sub">Yahoo Finance 로 찾아 <b>거래소를 자동 확인</b>해 등록한다.
    NYSE Arca(SPY·IWM 등)는 KIS 코드 미확인이라 등록할 수 없다.</div>
  <form id="sym-form">
    <label>검색 <input id="sym-q" placeholder="tesla 또는 TSLA" size="24"></label>
    <button type="submit">검색</button>
    <span id="sym-status"></span>
  </form>
  <div id="sym-results"></div>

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
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, c =>
  ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));

async function api(path, opts) {
  const res = await fetch(path, opts);
  const text = await res.text();
  let data;
  try { data = JSON.parse(text); } catch { throw new Error(text.slice(0, 500)); }
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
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

// -- 탭 -------------------------------------------------------------
document.querySelectorAll("nav button").forEach(b => b.onclick = () => {
  document.querySelectorAll("nav button").forEach(x => x.classList.remove("on"));
  document.querySelectorAll("section").forEach(x => x.classList.remove("on"));
  b.classList.add("on");
  $(b.dataset.tab).classList.add("on");
  load(b.dataset.tab);
});

// -- 로더 -----------------------------------------------------------
async function loadOverview() {
  const d = await api("/api/overview");
  kv($("gates"), d.gates);
  kv($("market"), d.market);
  kv($("config"), d.config);

  const g = d.gates, m = d.market;
  const cls = g.is_live ? "bad" : "ok";
  const mode = g.is_live ? "실전 (LIVE)" : `모의 (${esc(g.kis_env)})`;
  let extra = "";
  if (g.kill_switch_present) extra += ' <span class="bad">킬스위치 ON</span>';
  if (g.paper_lock_present)
    extra += ` <span class="warn">세션 실행 중 (PID ${esc(g.paper_lock_pid)})</span>`;
  extra += m.is_open_now ? ' <span class="ok">장중</span>' : ' <span class="warn">장 마감</span>';
  $("banner").className = "banner " + cls;
  $("banner").innerHTML =
    `<b>${mode}</b> · LIVE_TRADING_ENABLED=${esc(g.live_trading_enabled)}${extra}`;
}

async function loadBacktest() {
  const list = await api("/api/strategies");
  const sel = $("bt-strategy");
  if (!sel.options.length) {
    sel.innerHTML = list.map(s =>
      `<option value="${esc(s.name)}">${esc(s.name)}</option>`).join("");
    $("bt-tf").innerHTML = ["1m","3m","5m","15m","1h","1d","1w"]
      .map(t => `<option${t === "1d" ? " selected" : ""}>${t}</option>`).join("");
    sel.onchange = () => showParams(list);
  }
  showParams(list);
}
function showParams(list) {
  const s = list.find(x => x.name === $("bt-strategy").value);
  if (!s) return;
  $("bt-params-hint").innerHTML = s.error
    ? `<span class="err">${esc(s.error)}</span>`
    : "받는 파라미터: " + (s.params || []).map(p =>
        `${esc(p.name)}:${esc(p.type)}=${esc(p.default)}`).join(" · ");
}

$("bt-form").onsubmit = async (e) => {
  e.preventDefault();
  $("bt-status").textContent = " 실행 중…";
  $("bt-result").innerHTML = "";
  let params = {};
  const raw = $("bt-params").value.trim();
  if (raw) {
    try { params = JSON.parse(raw); }
    catch (err) {
      $("bt-status").innerHTML =
        ` <span class="err">파라미터 JSON 오류: ${esc(err.message)}</span>`;
      return;
    }
  }
  try {
    const r = await api("/api/backtest", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        strategy: $("bt-strategy").value, symbol: $("bt-symbol").value,
        tf: $("bt-tf").value, cash: $("bt-cash").value,
        from: $("bt-from").value, to: $("bt-to").value, params,
      }),
    });
    $("bt-status").textContent = " 완료";
    const pct = (x) => (x * 100).toFixed(2) + "%";
    $("bt-result").innerHTML = `
      <div class="kv">
        <div>구간</div><div>${esc(r.start)} ~ ${esc(r.end)} (${esc(r.bars)}봉)</div>
        <div>자산</div><div>$${esc(r.initial_cash)} → $${esc(r.final_equity)}</div>
        <div>총수익률</div><div>${esc(r.total_return_pct)}%</div>
        <div>CAGR / Sharpe</div><div>${pct(r.cagr)} / ${r.sharpe.toFixed(2)}</div>
        <div>MDD / 승률</div><div>${pct(r.max_drawdown)} / ${pct(r.win_rate)}</div>
        <div>체결 / 거래</div><div>${esc(r.fills)} / ${esc(r.trade_count)}</div>
        <div>거부</div><div>${esc(r.rejections)} ${JSON.stringify(r.rejection_rules)}</div>
        <div>digest</div><div>${esc(r.digest)}</div>
        <div>리포트</div><div><a href="/reports/${encodeURIComponent(r.report)}"
          target="_blank">${esc(r.report)}</a></div>
      </div>`;
  } catch (err) {
    $("bt-status").textContent = "";
    $("bt-result").innerHTML = `<div class="err">${esc(err.message)}</div>`;
  }
};

async function loadAccount() {
  const p = await api("/api/portfolio");
  kv($("pf"), {exists: p.exists, snapshot: p.snapshot ?? false,
               cash_usd: p.cash_usd, realized_pnl: p.realized_pnl});
  $("pf-positions").innerHTML = table(p.positions, [
    {label: "심볼", key: "symbol"}, {label: "수량", key: "qty", num: true},
    {label: "평단", key: "avg_price", num: true}, {label: "진입", key: "opened_at"}]);

  const o = await api("/api/orders");
  const cols = [
    {label: "주문ID", key: "client_order_id"}, {label: "심볼", key: "symbol"},
    {label: "방향", key: "side"}, {label: "수량", key: "qty", num: true},
    {label: "상태", key: "status"}, {label: "지정가", key: "limit_price", num: true},
    {label: "생성", key: "created_at"}];
  $("orders").innerHTML =
    "<b>미체결</b>" + table(o.open, cols) + "<b>UNKNOWN</b>" + table(o.unknown, cols);

  const f = await api("/api/fills");
  $("fills").innerHTML = table(f, [
    {label: "시각", key: "ts"}, {label: "심볼", key: "symbol"},
    {label: "방향", key: "side"}, {label: "수량", key: "qty", num: true},
    {label: "가격", key: "price", num: true}, {label: "수수료", key: "fee", num: true}]);
}

async function loadData() {
  const d = await api("/api/data");
  $("stored").innerHTML = table(d, [
    {label: "심볼", key: "symbol"}, {label: "TF", key: "timeframe"},
    {label: "연도", key: "years"}, {label: "파일", key: "files", num: true},
    {label: "크기(KB)", num: true, get: r => Math.round(r.bytes / 1024)}]);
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

// -- 심볼 검색 · 등록 ------------------------------------------------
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
            body: JSON.stringify({symbol: b.dataset.add}),
          });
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

const LOADERS = {overview: loadOverview, backtest: loadBacktest, account: loadAccount,
                 data: loadData, catalog: loadCatalog, reports: loadReports};

async function load(tab) {
  try { await LOADERS[tab](); }
  catch (err) {
    const el = $(tab).querySelector("div") || $(tab);
    el.innerHTML = `<div class="err">${esc(err.message)}</div>`;
  }
}

load("overview");
setInterval(() => {           // 게이트·장 상태는 계속 갱신한다
  if ($("overview").classList.contains("on")) loadOverview().catch(() => {});
}, 15000);
</script>
</body>
</html>
"""
