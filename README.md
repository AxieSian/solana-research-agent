# Solana Research Agent

A bilingual (English / 繁體中文) **research agent** for Solana markets,
built for the CoinGecko × Superteam Long Tail hackathon, **AI Agents**
track. Give it a mission; it plans a sequence of tool calls against the
CoinGecko API and Solana on-chain data, executes them server-side,
shows the full tool-call trace, and writes a structured brief in which
every figure is traceable to an evidence table.

![Agent overview](docs/screenshot-overview.png)

## Missions

1. **Narrative rotation brief** — CoinGecko categories ranked by 24h
   market-cap change plus trending searches: where is attention rotating?
2. **Solana anomaly scan** — biggest 24h movers and volume-vs-market-cap
   churn among top Solana-ecosystem coins.
3. **New-pool risk brief** — scouts the newest Solana DEX pools
   (GeckoTerminal), scores transparent red flags (liquidity, age, churn,
   price swing, transaction count), and reports median liquidity and the
   high/extreme-flag share.
4. **Token due-diligence** — searches CoinGecko for a ticker/name, then
   summarises price, size, momentum, categories and platforms with evidence.

## Screenshots

- `docs/screenshot-overview.png` — mission picker + agent trace + brief
- `docs/screenshot-trace.png` — tool-call trace with live/sample source per call
- `docs/screenshot-evidence.png` — evidence table behind the brief
- `docs/screenshot-zh.png` — Traditional Chinese interface

## How CoinGecko API is used

CoinGecko is the core data source and drives every mission:
`/coins/categories` (narrative rotation), `/coins/markets?category=solana-ecosystem`
(anomaly scan), `/search/trending` (attention), `/search` + `/coins/{id}`
(token due-diligence). The API key is read from the `COINGECKO_API_KEY`
environment variable only, used server-side, and never sent to the
browser. `COINGECKO_API_PLAN=pro` selects the pro endpoint (hackathon
Analyst access); `demo` selects the public endpoint. Responses are
cached briefly (default 120s) to respect rate limits.

## How Solana is used

Solana on-chain data is substantive, not decorative: the new-pool scout
reads freshly created Solana DEX pools via GeckoTerminal (CoinGecko's
on-chain product) — reserve/liquidity, pool age, 24h volume, price
change and transaction counts for real Solana pools across pump.fun,
Raydium, Meteora and others — and each evidence row links to the pool's
GeckoTerminal page for independent verification. The anomaly scan is
scoped to CoinGecko's `solana-ecosystem` category.

## Agent design & honesty constraints

- **Deterministic, rule-based tool calling.** No LLM, no trading, no
  buy/sell advice, no return promises. The "agent" is the planner +
  tool executor + brief writer; its trace is shown to the user.
- **Grounded numbers only.** Brief sentences are generated from tool
  results; the evidence table lists the figures behind them.
- **Labelled degradation.** If a live call fails (missing key, rate
  limit, network), that tool falls back to clearly labelled SAMPLE data
  and the trace says so. Sample numbers are never presented as live.
- A lower pool risk score means fewer *visible* flags, never "safe".

## How this differs from our Analytics-track entry

Our Analytics entry (Solana Narrative & New-Pool Risk Radar) is a
passive dashboard you read. This is a separate project and codebase: an
agent you *task*. It plans and executes tool calls, exposes its trace,
and produces a written brief with evidence — a different product form,
built for the AI Agents track's "does it act reliably on its own, and
are its answers grounded in data?" lens. No code or UI is shared beyond
the zero-dependency Python pattern.

## Setup

```bash
cp .env.example .env   # paste your CoinGecko key into .env (never commit it)
./start.sh             # http://127.0.0.1:8766
```

No dependencies beyond Python 3. Without a key it still runs: keyless
public endpoints are attempted and failures degrade to labelled SAMPLE
data. `FORCE_SAMPLE_DATA=1` forces sample mode (offline demo/testing).

Deploy: `render.yaml` is a free-tier Render Blueprint; set
`COINGECKO_API_KEY` in Render's private environment settings
(`sync: false`, never in git).

## Attribution

Data provided by CoinGecko and GeckoTerminal. Not financial advice.
