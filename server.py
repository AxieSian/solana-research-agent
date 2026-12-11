#!/usr/bin/env python3
"""
Solana Research Agent — CoinGecko Long Tail (AI Agents track).

A rule-based research agent: the user picks a mission (or types a token
query), the agent plans a sequence of tool calls against the CoinGecko
API (core) and GeckoTerminal Solana on-chain data, executes them
server-side, and returns a structured bilingual brief in which every
figure is traceable to a tool result shown in the evidence table.

Honesty constraints, by design:
* This is a deterministic tool-calling workflow, not an LLM and not a
  trading bot. It never places trades and never gives buy/sell advice.
* The CoinGecko API key is read from the COINGECKO_API_KEY environment
  variable only and never reaches the browser.
* If a live call fails (no key, rate limit, network), that tool falls
  back to clearly labelled SAMPLE data; sample numbers are never
  presented as live.

Zero dependencies: Python 3 standard library only.
Run:  python3 server.py   ->  http://127.0.0.1:8766
"""

import json
import os
import statistics
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
SAMPLE_PATH = ROOT / "data" / "sample_data.json"


def load_env_file():
    env_path = ROOT / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


load_env_file()
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8766"))
CACHE_TTL = int(os.environ.get("CACHE_TTL_SECONDS", "120"))
FORCE_SAMPLE = os.environ.get("FORCE_SAMPLE_DATA", "").strip() in ("1", "true", "yes")
HTTP_TIMEOUT = 10
CG_KEY = os.environ.get("COINGECKO_API_KEY", "").strip()
CG_PLAN = os.environ.get("COINGECKO_API_PLAN", "demo").strip().lower()
if CG_PLAN not in ("demo", "pro"):
    CG_PLAN = "demo"
CG_BASE = ("https://pro-api.coingecko.com/api/v3" if CG_PLAN == "pro"
           else "https://api.coingecko.com/api/v3")
GT_BASE = "https://api.geckoterminal.com/api/v2"
_cache = {}  # url -> (expires_at, payload); bounded, see fetch_json
_failures = {}  # url -> retry_not_before epoch (429 cooldown)
_cache_lock = threading.Lock()
CACHE_MAX_ENTRIES = 200
UPSTREAM_COOLDOWN = 60
MAX_UPSTREAM_BYTES = 2_000_000
MAX_POST_BYTES = 16_384

# --- HTTP hardening (security audit 2026-12-12) ---
CSP = ("default-src 'self'; script-src 'self'; "
       "style-src 'self' 'unsafe-inline'; img-src 'self' data: https:; "
       "connect-src 'self'; font-src 'self' data:; object-src 'none'; "
       "base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
SECURITY_HEADERS = [
    ("Content-Security-Policy", CSP),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
]
_rate = {}  # ip -> [timestamps]
_rate_lock = threading.Lock()
RATE_LIMIT = 20  # POST /api/run per IP per minute (each may call upstream)


def rate_limited(ip):
    now = time.time()
    with _rate_lock:
        hits = [t for t in _rate.get(ip, []) if now - t < 60]
        hits.append(now)
        _rate[ip] = hits
        if len(_rate) > 10000:
            _rate.clear()
            _rate[ip] = hits
        return len(hits) > RATE_LIMIT


def log_error(context, exc):
    print(f"[error] {context}: {type(exc).__name__}: {exc}", file=sys.stderr)


def fetch_json(url, headers=None):
    """Bounded cache + 429 cooldown + upstream size cap (audit A1).

    Arbitrary search strings must not grow the cache without limit or
    keep hammering a rate-limited upstream with our API key.
    """
    now = time.time()
    with _cache_lock:
        hit = _cache.get(url)
        cooldown_until = _failures.get(url, 0)
    if hit and hit[0] > now:
        return hit[1]
    if cooldown_until > now:
        raise RuntimeError("upstream_cooldown")
    req = urllib.request.Request(url, headers={
        "Accept": "application/json",
        "User-Agent": "solana-research-agent/0.1 (hackathon)",
        **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            body = resp.read(MAX_UPSTREAM_BYTES + 1)
    except Exception as exc:
        if getattr(exc, "code", None) == 429:
            retry_after = None
            hdrs = getattr(exc, "headers", None)
            if hdrs is not None:
                try:
                    retry_after = float(hdrs.get("Retry-After"))
                except (TypeError, ValueError):
                    retry_after = None
            cooldown = min(max(UPSTREAM_COOLDOWN, retry_after or 0), 1800)
            with _cache_lock:
                _failures[url] = time.time() + cooldown
        raise
    if len(body) > MAX_UPSTREAM_BYTES:
        raise ValueError("upstream response too large")
    payload = json.loads(body.decode("utf-8"))
    with _cache_lock:
        _cache[url] = (time.time() + CACHE_TTL, payload)
        _failures.pop(url, None)
        # Prune expired, then oldest, so the cache stays bounded.
        expired = [k for k, v in _cache.items() if v[0] <= now]
        for k in expired:
            del _cache[k]
        if len(_cache) > CACHE_MAX_ENTRIES:
            for k in sorted(_cache, key=lambda k: _cache[k][0]
                            )[: len(_cache) - CACHE_MAX_ENTRIES]:
                del _cache[k]
    return payload


def cg_headers():
    if not CG_KEY:
        return {}
    return {("x-cg-pro-api-key" if CG_PLAN == "pro" else "x-cg-demo-api-key"): CG_KEY}


def sample():
    return json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))


def num(v):
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- tools
# Each tool returns (rows, source) and never raises: on failure it
# returns the labelled sample rows for that tool.

def tool_categories():
    raw = fetch_json(f"{CG_BASE}/coins/categories?order=market_cap_desc", cg_headers())
    rows = [{"name": c.get("name"), "market_cap": num(c.get("market_cap")),
             "change_24h": num(c.get("market_cap_change_24h")),
             "volume_24h": num(c.get("volume_24h"))} for c in raw[:15]]
    if not rows:
        raise ValueError("empty")
    return rows


def tool_solana_markets():
    qs = urllib.parse.urlencode({"vs_currency": "usd", "category": "solana-ecosystem",
        "order": "market_cap_desc", "per_page": 30, "page": 1,
        "price_change_percentage": "24h,7d"})
    raw = fetch_json(f"{CG_BASE}/coins/markets?{qs}", cg_headers())
    rows = [{"name": c.get("name"), "symbol": (c.get("symbol") or "").upper(),
             "price": num(c.get("current_price")), "market_cap": num(c.get("market_cap")),
             "volume_24h": num(c.get("total_volume")),
             "change_24h": num(c.get("price_change_percentage_24h_in_currency")
                               or c.get("price_change_percentage_24h")),
             "change_7d": num(c.get("price_change_percentage_7d_in_currency"))}
            for c in raw]
    if not rows:
        raise ValueError("empty")
    return rows


def tool_trending():
    raw = fetch_json(f"{CG_BASE}/search/trending", cg_headers())
    rows = []
    for e in (raw.get("coins") or [])[:10]:
        item, data = e.get("item") or {}, (e.get("item") or {}).get("data") or {}
        pc = data.get("price_change_percentage_24h")
        rows.append({"name": item.get("name"),
                     "symbol": (item.get("symbol") or "").upper(),
                     "rank": item.get("market_cap_rank"),
                     "change_24h": num(pc.get("usd")) if isinstance(pc, dict) else None})
    if not rows:
        raise ValueError("empty")
    return rows


def risk(pool):
    score, factors = 0, []
    liq, age = pool.get("reserve_in_usd") or 0, pool.get("age_hours")
    vol, chg = pool.get("volume_usd_h24") or 0, abs(pool.get("price_change_h24") or 0)
    tx = pool.get("txns_h24") or 0
    if liq < 5000: score += 35; factors.append("very_low_liquidity")
    elif liq < 25000: score += 25; factors.append("low_liquidity")
    elif liq < 100000: score += 12; factors.append("thin_liquidity")
    if age is not None:
        if age < 2: score += 25; factors.append("brand_new_pool")
        elif age < 12: score += 15; factors.append("very_young_pool")
        elif age < 48: score += 7; factors.append("young_pool")
    if liq > 0 and vol / liq > 3: score += 15; factors.append("volume_far_exceeds_liquidity")
    elif liq > 0 and vol / liq > 1: score += 7; factors.append("high_churn")
    if chg > 100: score += 15; factors.append("extreme_price_swing_24h")
    elif chg > 40: score += 9; factors.append("large_price_swing_24h")
    if tx < 50: score += 10; factors.append("very_few_transactions")
    elif tx < 200: score += 4; factors.append("few_transactions")
    score = min(score, 100)
    level = ("extreme" if score >= 65 else "high" if score >= 45
             else "elevated" if score >= 25 else "lower_visible_flags")
    return {"risk_score": score, "risk_level": level, "risk_factors": factors}


def tool_new_pools():
    rows = []
    for page in (1, 2):
        raw = fetch_json(f"{GT_BASE}/networks/solana/new_pools?page={page}")
        for item in raw.get("data") or []:
            a = item.get("attributes") or {}
            created = a.get("pool_created_at")
            age = None
            if created:
                try:
                    dt = datetime.fromisoformat(created.replace("Z", "+00:00"))
                    age = max(0.0, (datetime.now(timezone.utc) - dt).total_seconds() / 3600)
                except ValueError:
                    pass
            tx = ((a.get("transactions") or {}).get("h24") or {})
            addr = a.get("address") or ""
            pool = {"name": a.get("name"), "address": addr,
                    "dex": ((item.get("relationships") or {}).get("dex") or {})
                           .get("data", {}).get("id"),
                    "reserve_in_usd": num(a.get("reserve_in_usd")),
                    "volume_usd_h24": num((a.get("volume_usd") or {}).get("h24")),
                    "price_change_h24": num((a.get("price_change_percentage") or {}).get("h24")),
                    "txns_h24": (tx.get("buys") or 0) + (tx.get("sells") or 0),
                    "age_hours": round(age, 2) if age is not None else None,
                    "url": f"https://www.geckoterminal.com/solana/pools/{addr}" if addr else None}
            pool.update(risk(pool))
            rows.append(pool)
    if not rows:
        raise ValueError("empty")
    return rows


def tool_search(query):
    qs = urllib.parse.urlencode({"query": query})
    raw = fetch_json(f"{CG_BASE}/search?{qs}", cg_headers())
    rows = [{"id": c.get("id"), "name": c.get("name"),
             "symbol": (c.get("symbol") or "").upper(),
             "rank": c.get("market_cap_rank")} for c in (raw.get("coins") or [])[:8]]
    if not rows:
        raise ValueError("no matches")
    return rows


def tool_coin(coin_id):
    qs = urllib.parse.urlencode({"localization": "false", "tickers": "false",
        "market_data": "true", "community_data": "false", "developer_data": "false"})
    raw = fetch_json(f"{CG_BASE}/coins/{urllib.parse.quote(coin_id, safe='')}?{qs}", cg_headers())
    md = raw.get("market_data") or {}
    def usd(k):
        v = md.get(k)
        return num(v.get("usd")) if isinstance(v, dict) else num(v)
    return [{"name": raw.get("name"), "symbol": (raw.get("symbol") or "").upper(),
             "rank": raw.get("market_cap_rank"), "price": usd("current_price"),
             "market_cap": usd("market_cap"), "volume_24h": usd("total_volume"),
             "change_24h": num(md.get("price_change_percentage_24h")),
             "change_7d": num(md.get("price_change_percentage_7d")),
             "categories": [c for c in (raw.get("categories") or []) if c][:6],
             "platforms": [p for p in (raw.get("platforms") or {}) if p][:6]}]


TOOLS = {
    "coingecko.categories": ("CoinGecko API · /coins/categories", tool_categories, "categories"),
    "coingecko.solana_markets": ("CoinGecko API · /coins/markets?category=solana-ecosystem",
                                 tool_solana_markets, "solana_markets"),
    "coingecko.trending": ("CoinGecko API · /search/trending", tool_trending, "trending"),
    "geckoterminal.solana_new_pools": ("GeckoTerminal API · /networks/solana/new_pools",
                                       tool_new_pools, "new_pools"),
}


def run_tool(trace, name, fn=None, sample_key=None, label=None, args=None):
    """Execute one tool call, recording it in the trace. Never raises."""
    started = time.time()
    entry = {"step": len(trace) + 1, "tool": name, "label": label or name,
             "args": args or {}, "status": "ok", "source": "live"}
    try:
        if FORCE_SAMPLE:
            raise RuntimeError("FORCE_SAMPLE_DATA=1")
        rows = fn()
    except Exception as exc:  # labelled degradation, never silent
        entry["status"] = "fallback"
        entry["source"] = "sample"
        entry["error"] = "upstream_unavailable"  # detail goes to server log
        log_error(f"tool {name} fell back to SAMPLE", exc)
        rows = sample().get(sample_key, []) if sample_key else []
        if sample_key == "new_pools":
            for p in rows:
                p.update(risk(p))
    entry["rows"] = len(rows)
    entry["ms"] = int((time.time() - started) * 1000)
    trace.append(entry)
    return rows, entry["source"]


def fmt_usd(v):
    if v is None: return "—"
    if abs(v) >= 1e9: return f"${v/1e9:.2f}B"
    if abs(v) >= 1e6: return f"${v/1e6:.1f}M"
    if abs(v) >= 1e3: return f"${v/1e3:.1f}k"
    return f"${v:,.2f}"


def fmt_pct(v):
    return "—" if v is None else f"{v:+.2f}%"


# ------------------------------------------------------------- missions
# Each mission: plan (tool sequence) -> analysis -> bilingual brief.
# Brief lines are built only from tool results above; nothing invented.

def brief_narrative(trace):
    cats, src = run_tool(trace, "coingecko.categories", *TOOLS["coingecko.categories"][1:],
                         label=TOOLS["coingecko.categories"][0])
    trend, src2 = run_tool(trace, "coingecko.trending", *TOOLS["coingecko.trending"][1:],
                           label=TOOLS["coingecko.trending"][0])
    ranked = sorted([c for c in cats if c.get("change_24h") is not None],
                    key=lambda c: c["change_24h"], reverse=True)
    up, down = ranked[:3], ranked[-3:][::-1]
    evidence = ([{"item": c["name"], "metric": "24h mcap change",
                  "value": fmt_pct(c["change_24h"]), "extra": fmt_usd(c["market_cap"])}
                 for c in up + down] +
                [{"item": f"{t['symbol']} {t['name']}", "metric": "trending search",
                  "value": fmt_pct(t["change_24h"]), "extra": f"rank {t['rank'] or '—'}"}
                 for t in trend[:5]])
    en = [f"Strongest 24h narrative rotation: " +
          ", ".join(f"{c['name']} ({fmt_pct(c['change_24h'])})" for c in up) + ".",
          f"Weakest: " + ", ".join(f"{c['name']} ({fmt_pct(c['change_24h'])})" for c in down) + ".",
          "Trending searches right now: " +
          ", ".join(t["symbol"] for t in trend[:5]) +
          ". Attention is not endorsement; rotation describes where attention went, "
          "it does not predict what happens next."]
    zh = [f"24 小時敘事輪動最強：" +
          "、".join(f"{c['name']}（{fmt_pct(c['change_24h'])}）" for c in up) + "。",
          f"最弱：" + "、".join(f"{c['name']}（{fmt_pct(c['change_24h'])}）" for c in down) + "。",
          "目前熱門搜尋：" + "、".join(t["symbol"] for t in trend[:5]) +
          "。關注不等於背書；輪動描述的是注意力去了哪裡，不預測接下來會發生什麼。"]
    return en, zh, evidence, [src, src2]


def brief_anomaly(trace):
    coins, src = run_tool(trace, "coingecko.solana_markets",
                          *TOOLS["coingecko.solana_markets"][1:],
                          label=TOOLS["coingecko.solana_markets"][0])
    movers = sorted([c for c in coins if c.get("change_24h") is not None],
                    key=lambda c: abs(c["change_24h"]), reverse=True)[:6]
    churn = sorted([c for c in coins if c.get("volume_24h") and c.get("market_cap")],
                   key=lambda c: c["volume_24h"] / c["market_cap"], reverse=True)[:3]
    evidence = [{"item": f"{c['symbol']} {c['name']}", "metric": "24h / 7d change",
                 "value": f"{fmt_pct(c['change_24h'])} / {fmt_pct(c['change_7d'])}",
                 "extra": fmt_usd(c["market_cap"])} for c in movers]
    top = movers[0] if movers else {}
    en = [f"Largest 24h moves among top Solana-ecosystem coins: " +
          ", ".join(f"{c['symbol']} {fmt_pct(c['change_24h'])}" for c in movers[:4]) + ".",
          (f"Volume-vs-market-cap churn is highest in " +
           ", ".join(f"{c['symbol']} ({c['volume_24h']/c['market_cap']:.2f}x)" for c in churn) +
           " — high churn can mean attention, distribution, or both; check the evidence "
           "before concluding anything.") if churn else "No churn outliers computed.",
          "This scan flags where to look; it does not explain causality and is not a "
          "buy/sell signal."]
    zh = [f"Solana 生態主要代幣 24 小時波動最大：" +
          "、".join(f"{c['symbol']} {fmt_pct(c['change_24h'])}" for c in movers[:4]) + "。",
          (f"成交量/市值比最高：" +
           "、".join(f"{c['symbol']}（{c['volume_24h']/c['market_cap']:.2f}x）" for c in churn) +
           "——高周轉可能代表關注、派發，或兩者皆是；下結論前先看證據表。")
          if churn else "未算出周轉異常。",
          "這個掃描只指出該看哪裡，不解釋因果，也不是買賣訊號。"]
    return en, zh, evidence, [src]


def brief_pools(trace):
    pools, src = run_tool(trace, "geckoterminal.solana_new_pools",
                          *TOOLS["geckoterminal.solana_new_pools"][1:],
                          label=TOOLS["geckoterminal.solana_new_pools"][0])
    liqs = [p["reserve_in_usd"] for p in pools if p.get("reserve_in_usd")]
    med = statistics.median(liqs) if liqs else None
    risky = [p for p in pools if p.get("risk_level") in ("high", "extreme")]
    share = (len(risky) / len(pools) * 100) if pools else None
    calmest = sorted(pools, key=lambda p: p.get("risk_score", 100))[:5]
    evidence = [{"item": p.get("name") or "?", "metric": f"risk {p.get('risk_score')}/100 "
                 f"({p.get('risk_level')})", "value": fmt_usd(p.get("reserve_in_usd")),
                 "extra": ", ".join(p.get("risk_factors") or []) or "no flags",
                 "url": p.get("url")} for p in calmest]
    en = [f"Scanned {len(pools)} newest Solana pools. Median liquidity is {fmt_usd(med)}; "
          f"{share:.0f}% carry high or extreme red flags." if share is not None
          else f"Scanned {len(pools)} newest Solana pools.",
          "Fewest visible flags: " +
          ", ".join(f"{p.get('name')} ({p.get('risk_score')}/100, "
                    f"{fmt_usd(p.get('reserve_in_usd'))})" for p in calmest[:3]) + ".",
          "A lower score never means 'safe' — it means fewer visible flags. Verify any "
          "pool independently before interacting with it."]
    zh = [f"掃描了 {len(pools)} 個最新 Solana 池，流動性中位數 {fmt_usd(med)}，"
          f"{share:.0f}% 帶高或極高紅旗。" if share is not None
          else f"掃描了 {len(pools)} 個最新 Solana 池。",
          "可見紅旗最少：" +
          "、".join(f"{p.get('name')}（{p.get('risk_score')}/100，"
                    f"{fmt_usd(p.get('reserve_in_usd'))}）" for p in calmest[:3]) + "。",
          "分數低不代表安全，只代表可見紅旗較少。與任何池互動前請獨立驗證。"]
    return en, zh, evidence, [src]


def brief_token(trace, query):
    hits, src = run_tool(trace, "coingecko.search",
                         lambda: tool_search(query), "search",
                         label="CoinGecko API · /search", args={"query": query})
    if not hits:
        return ([f"No CoinGecko match for '{query}'. Try a ticker or full name."],
                [f"CoinGecko 查無「{query}」，請試代號或完整名稱。"], [], [src])
    best = hits[0]
    if src == "sample":
        # Search degraded: best is the fictional SampleCoin. Never send
        # its sample id to the live API, and never present it as the
        # token the user asked about (audit A6).
        detail, src2 = sample().get("coin", []), "sample"
        trace.append({"step": len(trace) + 1, "tool": "coingecko.coin",
                      "label": "CoinGecko API · /coins/{id} (skipped: search degraded)",
                      "args": {}, "status": "fallback", "source": "sample",
                      "error": "upstream_unavailable",
                      "rows": len(detail), "ms": 0})
    else:
        detail, src2 = run_tool(trace, "coingecko.coin",
                                lambda: tool_coin(best["id"]), "coin",
                                label=f"CoinGecko API · /coins/{best['id']}",
                                args={"id": best["id"]})
    d = detail[0] if detail else {}
    evidence = [{"item": f"{d.get('symbol')} {d.get('name')}", "metric": "price",
                 "value": fmt_usd(d.get("price")), "extra": f"rank {d.get('rank') or '—'}"},
                {"item": "market cap / 24h volume", "metric": "size",
                 "value": fmt_usd(d.get("market_cap")), "extra": fmt_usd(d.get("volume_24h"))},
                {"item": "24h / 7d change", "metric": "momentum",
                 "value": f"{fmt_pct(d.get('change_24h'))} / {fmt_pct(d.get('change_7d'))}",
                 "extra": ", ".join(d.get("categories") or []) or "—"}]
    warn_en = ([] if src == "live" and src2 == "live" else
               ["⚠ SAMPLE DATA: live lookup unavailable — the figures below are "
                "fictional sample data, NOT data for the token you searched."])
    warn_zh = ([] if src == "live" and src2 == "live" else
               ["⚠ 範例數據：即時查詢不可用——以下數字是虛構範例，不是你搜尋代幣的資料。"])
    en = warn_en + [f"{d.get('name')} ({d.get('symbol')}) trades at {fmt_usd(d.get('price'))}, "
          f"market cap {fmt_usd(d.get('market_cap'))}, 24h {fmt_pct(d.get('change_24h'))}, "
          f"7d {fmt_pct(d.get('change_7d'))}.",
          f"Categories: {', '.join(d.get('categories') or []) or '—'}. "
          f"Platforms: {', '.join(d.get('platforms') or []) or '—'}.",
          "Due-diligence snapshot only — verify contract addresses and liquidity "
          "on-chain before any decision. Not financial advice."]
    zh = warn_zh + [f"{d.get('name')}（{d.get('symbol')}）現價 {fmt_usd(d.get('price'))}，"
          f"市值 {fmt_usd(d.get('market_cap'))}，24 小時 {fmt_pct(d.get('change_24h'))}，"
          f"7 天 {fmt_pct(d.get('change_7d'))}。",
          f"類別：{', '.join(d.get('categories') or []) or '—'}。"
          f"平台：{', '.join(d.get('platforms') or []) or '—'}。",
          "僅為盡職調查快照——做任何決定前請在鏈上驗證合約地址與流動性。非投資建議。"]
    return en, zh, evidence, [src, src2]


MISSIONS = {
    "narrative": ("Narrative rotation brief", "敘事輪動簡報", brief_narrative),
    "anomaly": ("Solana anomaly scan", "Solana 異常波動掃描", brief_anomaly),
    "pools": ("New-pool risk brief", "新池風險簡報", brief_pools),
    "token": ("Token due-diligence", "代幣快查", None),
}


def run_mission(mission, query):
    trace = []
    # Normalize so trivial variants share one cache entry (audit A1).
    query = " ".join((query or "").lower().split())[:80]
    if mission == "token":
        en, zh, evidence, sources = brief_token(trace, query or "solana")
        title_en, title_zh = MISSIONS["token"][:2]
    else:
        title_en, title_zh, fn = MISSIONS.get(mission, MISSIONS["narrative"])
        en, zh, evidence, sources = fn(trace)
    # Any degraded source => whole brief labelled SAMPLE (audit A6),
    # with an explicit notice at the top of the brief text.
    mode = "live" if all(s == "live" for s in sources) else "sample"
    if mode == "sample" and mission != "token":
        en = ["⚠ SAMPLE DATA: at least one live source was unavailable, so "
              "this brief is labelled SAMPLE overall; figures from the "
              "failed source are fictional sample data."] + en
        zh = ["⚠ 範例數據：至少一個即時來源不可用，整份簡報標示為 SAMPLE；"
              "失敗來源的數字是虛構範例。"] + zh
    return {"mission": mission, "title_en": title_en, "title_zh": title_zh,
            "mode": mode, "trace": trace, "evidence": evidence,
            "brief_en": en, "brief_zh": zh,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "attribution": "Data provided by CoinGecko and GeckoTerminal",
            "disclaimer_en": "Rule-based research agent. Not financial advice.",
            "disclaimer_zh": "規則式研究 Agent，非投資建議。"}


class Handler(BaseHTTPRequestHandler):
    server_version = "Server"
    sys_version = ""
    timeout = 15  # drop slow/stalled connections (slowloris guard)

    def log_message(self, *args):
        pass

    def client_ip(self):
        fwd = self.headers.get("X-Forwarded-For", "")
        return fwd.split(",")[0].strip() or self.client_address[0]

    def send_security_headers(self):
        for name, value in SECURITY_HEADERS:
            self.send_header(name, value)

    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_security_headers()
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/health":
            return self.send_json({"ok": True})
        if path in ("/", "/index.html"):
            path = "/static/index.html"
        target = (ROOT / path.lstrip("/")).resolve()
        if STATIC not in target.parents and target != STATIC:
            return self.send_json({"error": "not found"}, 404)
        if not target.is_file():
            return self.send_json({"error": "not found"}, 404)
        types = {".html": "text/html", ".css": "text/css", ".js": "text/javascript",
                 ".png": "image/png", ".svg": "image/svg+xml",
                 ".ico": "image/x-icon"}
        if target.suffix not in types:
            return self.send_json({"error": "not found"}, 404)
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", types[target.suffix]
                         + ("; charset=utf-8" if target.suffix in (".html", ".css", ".js") else ""))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_security_headers()
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if path != "/api/run":
            return self.send_json({"error": "not found"}, 404)
        if rate_limited(self.client_ip()):
            return self.send_json({"error": "rate_limited"}, 429)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self.send_json({"error": "bad request"}, 400)
        if length < 0:
            return self.send_json({"error": "bad request"}, 400)
        if length > MAX_POST_BYTES:  # audit A2: never read unbounded bodies
            self.close_connection = True
            return self.send_json({"error": "payload too large"}, 413)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError):
            return self.send_json({"error": "bad json"}, 400)
        if not isinstance(payload, dict):  # audit A3
            return self.send_json({"error": "bad request"}, 400)
        mission = payload.get("mission") or "narrative"
        query = payload.get("query") or ""
        if not isinstance(mission, str) or not isinstance(query, str):
            return self.send_json({"error": "bad request"}, 400)
        mission = mission[:32]
        query = query[:80].strip()
        if mission not in MISSIONS:
            mission = "narrative"
        return self.send_json(run_mission(mission, query))


if __name__ == "__main__":
    print(f"Solana Research Agent on http://{HOST}:{PORT} "
          f"(key={'set' if CG_KEY else 'not set'}, plan={CG_PLAN})")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
