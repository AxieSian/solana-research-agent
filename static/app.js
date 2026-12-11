const I18N = {
  en: {title:"Solana Research Agent", lang:"繁中", run:"Run agent", running:"Running…",
    sub:"Give the agent a mission. It plans tool calls against CoinGecko + Solana on-chain data, shows its trace, and writes a brief where every number is traceable.",
    m1t:"Narrative rotation brief", m1d:"Where is attention rotating across CoinGecko categories?",
    m2t:"Solana anomaly scan", m2d:"Biggest movers and volume churn in the Solana ecosystem",
    m3t:"New-pool risk brief", m3d:"Scout the newest Solana pools and flag visible risks",
    m4t:"Token due-diligence", m4d:"Search CoinGecko and summarise one token with evidence",
    q:"Token ticker or name (for due-diligence), e.g. jupiter",
    trace:"Agent trace — tool calls", evidence:"Evidence — every figure traces to a tool result",
    item:"Item", metric:"Metric", value:"Value", extra:"Detail", how:"How this agent works",
    howText:"Deterministic, rule-based tool calling — no LLM, no trading, no buy/sell advice. The server holds the CoinGecko API key (environment variable only) and executes each planned call; if a live call fails, that tool falls back to clearly labelled SAMPLE data. A lower risk score means fewer visible flags, never “safe”.",
    disclaimer:"Rule-based research agent. Not financial advice.",
    live:"● LIVE DATA", mixed:"◐ MIXED DATA", sample:"⚠ SAMPLE DATA", rows:"rows"},
  zh: {title:"Solana 研究 Agent", lang:"EN", run:"執行 Agent", running:"執行中…",
    sub:"給 Agent 一個任務：它會規劃對 CoinGecko 與 Solana 鏈上數據的工具呼叫、顯示完整軌跡，並寫出每個數字都可追溯的簡報。",
    m1t:"敘事輪動簡報", m1d:"注意力正在 CoinGecko 類別間如何輪動？",
    m2t:"Solana 異常波動掃描", m2d:"Solana 生態的最大波動與成交量周轉",
    m3t:"新池風險簡報", m3d:"偵察最新 Solana 池並標示可見風險",
    m4t:"代幣快查", m4d:"搜尋 CoinGecko 並以證據彙整單一代幣",
    q:"代幣代號或名稱（快查用），例如 jupiter",
    trace:"Agent 軌跡 — 工具呼叫", evidence:"證據表 — 每個數字都追溯到工具結果",
    item:"項目", metric:"指標", value:"數值", extra:"細節", how:"這個 Agent 如何運作",
    howText:"確定性、規則式工具呼叫——沒有 LLM、不交易、不給買賣建議。伺服器保管 CoinGecko API key（只從環境變數讀）並執行每個規劃好的呼叫；即時呼叫失敗時，該工具降級為清楚標示的 SAMPLE 數據。風險分數低只代表可見紅旗較少，永遠不代表「安全」。",
    disclaimer:"規則式研究 Agent，非投資建議。",
    live:"● 即時數據", mixed:"◐ 混合數據", sample:"⚠ 範例數據", rows:"列"}
};
let lang = "en", mission = "narrative", last = null;
const $ = id => document.getElementById(id);

function applyLang() {
  const t = I18N[lang];
  document.documentElement.lang = lang === "zh" ? "zh-Hant" : "en";
  $("title").textContent = t.title; $("subtitle").textContent = t.sub;
  $("lang-btn").textContent = t.lang; $("run-btn").textContent = t.run;
  $("query").placeholder = t.q; $("how-text").textContent = t.howText;
  $("disclaimer").textContent = t.disclaimer;
  document.querySelectorAll("[data-i18n]").forEach(el => {
    if (t[el.dataset.i18n]) el.textContent = t[el.dataset.i18n];
  });
  if (last) render(last);
}

function esc(s) { return String(s ?? "").replace(/[&<>"]/g,
  c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c])); }

function render(r) {
  last = r;
  const t = I18N[lang];
  const badge = $("mode-badge");
  badge.textContent = t[r.mode] || r.mode;
  badge.className = "badge" + (r.mode === "live" ? "" : " " + r.mode);
  $("trace").innerHTML = r.trace.map(s =>
    `<li><span class="tool">${esc(s.tool)}</span> <span class="dim">${esc(s.label)}</span>` +
    (Object.keys(s.args || {}).length ? ` <span class="dim">${esc(JSON.stringify(s.args))}</span>` : "") +
    ` → <span class="src-${s.source}">${s.source.toUpperCase()}</span>` +
    ` <span class="dim">${s.rows} ${t.rows} · ${s.ms}ms</span></li>`).join("");
  $("brief-title").textContent = lang === "zh" ? r.title_zh : r.title_en;
  $("brief").innerHTML = (lang === "zh" ? r.brief_zh : r.brief_en)
    .map(p => `<p>${esc(p)}</p>`).join("");
  $("meta").textContent = `${r.generated_at} · ${r.attribution}`;
  $("evidence").innerHTML = r.evidence.map(e =>
    `<tr><td>${e.url ? `<a href="${esc(e.url)}" target="_blank" rel="noopener">${esc(e.item)}</a>` : esc(e.item)}</td>` +
    `<td>${esc(e.metric)}</td><td>${esc(e.value)}</td><td>${esc(e.extra)}</td></tr>`).join("");
  $("output").classList.remove("hidden");
}

async function run() {
  const btn = $("run-btn");
  btn.disabled = true; btn.textContent = I18N[lang].running;
  try {
    const resp = await fetch("/api/run", {method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({mission, query: $("query").value.trim()})});
    render(await resp.json());
  } finally {
    btn.disabled = false; btn.textContent = I18N[lang].run;
  }
}

document.querySelectorAll(".mission").forEach(b => b.addEventListener("click", () => {
  document.querySelectorAll(".mission").forEach(x => x.classList.remove("active"));
  b.classList.add("active"); mission = b.dataset.mission;
  if (mission === "token" && !$("query").value.trim()) $("query").value = "jupiter";
  run();
}));
$("run-btn").addEventListener("click", run);
$("query").addEventListener("keydown", e => { if (e.key === "Enter") { mission = "token";
  document.querySelectorAll(".mission").forEach(x =>
    x.classList.toggle("active", x.dataset.mission === "token")); run(); } });
$("lang-btn").addEventListener("click", () => { lang = lang === "en" ? "zh" : "en"; applyLang(); });
applyLang();
run();
