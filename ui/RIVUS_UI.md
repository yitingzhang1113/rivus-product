# Rivus UI

AI-powered prediction market research and trading platform. Conversational AI meets clean trading UX — think Claude meets Robinhood.

## Quick Start

**Terminal 1 — Backend**
```bash
cd /path/to/test-rsi-crypto-rh
source .venv/bin/activate
python -m rivus
```
Starts the API server on **http://localhost:8000**

**Terminal 2 — Frontend**
```bash
cd rivus/ui
npm install   # first time only
npm run dev
```
Opens the UI at **http://localhost:5173**

---

## Architecture

```
rivus/
├── server.py          FastAPI backend (port 8000)
├── auth.py            HMAC token auth for REST + WebSocket
├── agent/
│   ├── session.py     Session manager (in-memory)
│   ├── claude_sdk_backend.py Claude SDK session backend
│   ├── rivus_actions.py      Product action registry
│   └── tool_schema.py        Action schema helpers
├── mcp/
│   └── tools.py       Legacy module path for product action implementations
└── ui/
    ├── src/           React frontend
    └── vite.config.js Proxy config (all /api/* routes → :8000)
```

### Frontend stack
- **React 18** + **Vite 6**
- **JetBrains Mono** — monospace font throughout
- Bloomberg Terminal color palette: dark background, amber accents, red/green signals
- No external UI framework — pure CSS in `index.css`

---

## Views

| View | Nav shortcut | Endpoint | Description |
|------|-------------|----------|-------------|
| **Chat** | default | WS `/ws/chat/:id` | AI agent chat (auto-connects selected backend) |
| **Sessions** | Sessions | `GET /sessions` | Active agent sessions |
| **Strategies** | Strategies | `GET /strategies` (falls back to `/strategies/list`) | Deployed strategies with health metrics |
| **Alphas** | Alphas | `GET /api/findings` or `/alphas` | Alpha signal research findings |
| **Backtests** | Backtests | `GET /backtests` | Backtest job history with Sharpe/return |
| **Research** | Research | — | Interactive backtest launcher (ResearchWorkspace) |
| **Alpha Pool** | Alpha Pool | `GET /alpha-pool` | Full alpha pool (436 signals from campaigns) |
| **Fund** | Fund | `GET /fund` | Fund overview: strategies, backtests, research counts |
| **Live P&L** | Live P&L | `GET /api/portfolio/pnl` | Equity curve for the caller's own engines |
| **Macro** | Macro | `GET /macro` | Macro calendar (crypto + traditional events) |

### Graceful degradation
Views fall back cleanly when endpoints are unavailable:
- **Strategies**: falls back to `/strategies/list` (filtered registry view) if primary endpoint is 404
- **Alphas**: falls back to `/alphas` (76 registered signals) if findings endpoint is 404
- **Live P&L**: shows informational empty state (not error banners)

---

## Chat / Agent Integration

The Chat view auto-connects after login using the backend returned by
`GET /api/settings/agent-runtime`:

1. `POST /sessions {"backend": "<selected backend>", "provider_auth": {...}}` → `{session_id, token}`
2. WebSocket `ws://localhost:5173/ws/chat/{session_id}?token={token}`
3. Backend creates an agent session with curated Rivus skills/tools and an in-process action bridge
4. Messages stream back as JSON frames: `{type: "delta"|"done"|"error", content: "..."}`

### BYOK payload (provider_auth)

`createSession()` supports passing provider credentials per session:

```json
{
  "backend": "claude_agent_sdk",
  "provider_auth": {
    "provider": "anthropic",
    "api_key": "sk-...",
    "base_url": "https://custom-gateway.example/v1"
  }
}
```

Secret refs are also supported:

```json
{
  "backend": "claude_agent_sdk",
  "provider_auth": {
    "provider": "anthropic",
    "secret_ref": {
      "source": "env",
      "provider": "default",
      "id": "MY_ANTHROPIC_KEY"
    }
  }
}
```

Legacy `api_key` at top-level `/sessions` payload remains supported for compatibility.

### Billing API endpoints

Rivus now exposes usage summaries:

- `GET /api/billing/sessions/{session_id}`
- `GET /api/billing/users/{user_id}`
- `GET /api/billing/sessions`
- `GET /api/billing/users`

The Rivus action bridge exposes trading tools to Claude SDK sessions:
- `get_strategies()` — list registered strategies
- `get_strategy_params(strategy_id)` — get tunable parameter schema
- `configure_strategy(strategy_id, params)` — validate params and return a ready config JSON
- `run_backtest(strategy_id, start_date, end_date, ...)` — queue a backtest job, returns `job_id`
- `get_research_results(job_id)` — poll job/campaign status and results
- `start_research_campaign(family, universe, max_iterations)` — create a multi-hypothesis campaign
- `start_paper_engine(strategy_id, config)` — start a paper trading subprocess
- `get_portfolio_status(engine_id)` — live positions/equity for a paper engine
- `get_signals(engine_id, since)` — recent signals from a paper engine

---

## Backtest Flow

```
ResearchWorkspace → POST /backtests → background thread → flow_framework.v3 subprocess
                                                        ↓
                  ← GET /backtests/:id (poll every 2s) ← summary.json
```

Config defaults applied to every backtest job:
- `max_historical_bars: 1000`
- `limit_order_ttl_bars: 4`
- `bar_frequencies: ["1h"]`
- `initial_capital: 100000`
- `fees_bps: 5`, `slippage_bps: 5`

---

## Vite Proxy

All API routes are proxied from the Vite dev server (:5173) to the backend (:8000):

```js
// vite.config.js
proxy: {
  "/sessions", "/strategies", "/alphas", "/backtests",
  "/research", "/fund", "/macro", "/alpha-pool", "/wiki", "/api"
  → "http://localhost:8000"

  "/ws" → "ws://localhost:8000"  (WebSocket, changeOrigin: true)
}
```

---

## Auth

Tokens are HMAC-SHA256 signed with `RIVUS_SERVER_SECRET` (env var).  
If not set, a random secret is generated at startup — **tokens do not survive server restarts**.

Set a stable secret for persistent sessions:
```bash
export RIVUS_SERVER_SECRET="your-secret-here"
python -m rivus
```

---

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `RIVUS_SERVER_SECRET` | random (new each start) | HMAC secret for token signing |
| `RIVUS_MAX_SESSIONS` | `50` | Max concurrent agent sessions |
| `ANTHROPIC_API_KEY` | optional legacy | Preferred: pass credentials in `provider_auth` via `POST /sessions` |
| `RIVUS_BILLING_DIR` | `<TRADING_BOT_ROOT>/rivus/billing` | Billing ledger directory (JSONL append-only store) |
| `TRADING_BOT_ROOT` | `./data/` | Root for backtest output |
