# Trabot — Application, Configuration & Deployment Runbook

> **Historical document (v2.0).** The intraday engine it describes has been removed. See `README.md` and `ARCHITECTURE.md` for the current design.

**Document purpose:** Single handover document describing the repository currently available, configuration locations, Windows setup/run commands, operational controls, and the difference between implemented, scaffolded, and planned capabilities.

**Repository:** https://github.com/Rahul9715/Trabot  
**Branch inspected:** `main`  
**Inspected baseline:** repository tree SHA `65e484447eaac53cef4068fc2976952a67aa54c3`  
**Application version in source:** `2.0.0`  
**Status:** Development prototype. **Paper mode only. Not approved for funded/live trading.**

> Accuracy rule: This document reports what was visible in the GitHub repository and prior project discussions. It does not claim that a component is installed or operational on a particular PC unless that was verified. Secrets and local runtime files are intentionally not reproduced.

---

## 1. Executive summary

Trabot is an NSE-oriented local trading desk with:

- React + Vite browser dashboard.
- FastAPI backend.
- SQLite append-only audit ledger with SHA-256 hash chaining.
- Candidate creation and approve/reject/watchlist workflow.
- Paper trade lifecycle and suggested-versus-actual price fields.
- Risk checks, daily-loss lock, bot controls, autonomy toggle and emergency kill switch.
- Upstox OAuth and Market Data Feed V3 integration scaffolding.
- OpenAI Responses API research and global-to-India market-intelligence prompt.
- A deliberately disabled live-order endpoint.

**Critical safety status:** `/api/orders/live` returns HTTP 501 even when the configuration gate is satisfied. The repository README explicitly says live order placement is not implemented. The Upstox sandbox order route exists in source, but real broker order/fill lifecycle and end-to-end sandbox behaviour have not been verified in the review report.

The repository does **not** contain a SearXNG deployment, Docker Compose file, or SearXNG configuration. SearXNG was discussed separately for a second PC; installation on that PC is not confirmed. The current Trabot intelligence feature uses the OpenAI Responses API `web_search` tool when enabled; it is not configured to call SearXNG.

## 2. Repository layout and file locations

Repository root on the previously reported Windows development machine: `C:\\Users\\Dell\\Trabot`. Confirm the actual clone location on each PC.

```text
Trabot/
├── .gitattributes
├── .gitignore
├── AGENTS.md                  # project safety and coding instructions
├── CODEX.md                   # same project instructions in current tree
├── README.md                  # setup and status overview
├── ARCHITECTURE.md            # high-level architecture
├── CHANGELOG.md               # v2.0 changes
├── REVIEW_REPORT.md           # recorded test/review results and gaps
├── SECURITY.md                # security policy
├── DEPLOYMENT_RUNBOOK.md      # this handover/runbook
├── backend/
│   ├── .env.example           # safe template; copy to .env locally
│   ├── config.properties.example # reference only; Python does not load this file
│   ├── requirements.txt       # Python dependencies
│   ├── app/
│   │   ├── __init__.py
│   │   ├── main.py            # FastAPI app and API routes
│   │   ├── config.py          # reads environment/.env values
│   │   ├── schemas.py         # Pydantic request models
│   │   ├── state.py           # in-memory runtime state and safety flags
│   │   ├── risk.py            # trade validation and P&L checks
│   │   ├── audit.py           # SQLite ledger and hash-chain verification
│   │   ├── upstox.py          # OAuth and Upstox order API wrapper
│   │   └── feed.py            # Upstox MarketDataStreamerV3 wrapper
│   └── tests/
│       ├── test_api_audit.py
│       └── test_audit.py
└── frontend/
    ├── index.html
    ├── package.json
    └── src/
        ├── main.jsx
        ├── App.jsx            # dashboard and API calls
        └── style.css
```

### Local-only files created when running

These are expected at runtime and are ignored by Git:

- `backend/.env` — local credentials and settings; create manually from `.env.example`.
- `backend/.venv/` — Python virtual environment.
- `backend/data/audit.db` plus SQLite WAL/SHM files — audit ledger. The default relative path is resolved from the backend working directory.
- `frontend/node_modules/` — installed Node packages.
- `frontend/dist/` — generated production build, if built.

The root `.gitignore` excludes `.env`, virtual environments, databases, logs, `node_modules`, and build output. Do not weaken these exclusions.

## 3. Runtime architecture

```text
Browser (React/Vite, 127.0.0.1:5173)
        |
        | HTTP JSON requests; dashboard polls every 2.5 seconds
        v
FastAPI (127.0.0.1:8000)
        |
        +-- Runtime state (currently in-memory)
        +-- Risk validation
        +-- SQLite audit ledger (backend/data/audit.db)
        +-- OpenAI Responses API (optional research/web search)
        +-- Upstox OAuth wrapper
        +-- Upstox MarketDataStreamerV3 (feed scaffold)
        +-- Paper order workflow
        +-- Upstox sandbox order route (not end-to-end certified)

Live broker execution: intentionally disabled / HTTP 501.
```

The dashboard currently requests status, account, orders, latest market ticks, latest intelligence, recent audit events and candidates. The dashboard includes bot start/stop, kill switch, feed-connect action, intelligence refresh, candidate decisions, daily-loss-lock reset, autonomy control and light/dark theme.

## 4. Software prerequisites

Install on Windows 10/11:

1. Git for Windows.
2. Python 3.10 or newer (Python 3.11 is a sensible choice for a fresh environment).
3. Node.js 20 or newer and npm.
4. A current web browser.
5. Docker Desktop only if separately deploying SearXNG.

Check versions in PowerShell:

```powershell
git --version
python --version
py --version
node --version
npm --version
```

The repository README specifies Python 3.10+ and recommends Node.js 20+.

## 5. Fresh-PC installation — Trabot

Open PowerShell.

### 5.1 Clone the repository

```powershell
cd $HOME
git clone https://github.com/Rahul9715/Trabot.git
cd .\\Trabot
git status
```

If the repository is already cloned, use `cd C:\\Users\\Dell\\Trabot` or the actual clone path and run `git pull` only after preserving any local changes.

### 5.2 Configure the backend

```powershell
cd .\\backend
py -3 -m venv .venv
.\\.venv\\Scripts\\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env
```

If PowerShell blocks virtual-environment activation, use this for the current PowerShell process only, then activate again:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\\.venv\\Scripts\\Activate.ps1
```

Edit `backend/.env` locally. Do not paste it into chat, commit it, or take screenshots that reveal its contents.

### 5.3 Backend environment variables

The checked-in `backend/.env.example` currently contains:

| Variable | Current template value | Purpose / notes |
|---|---:|---|
| `APP_MODE` | `paper` | Code accepts `paper` or `sandbox`; keep paper for development. |
| `STARTING_CAPITAL` | `10000` | Dashboard/account starting capital in INR. |
| `MAX_RISK_PER_TRADE` | `50` | Config default; approval schema also caps per-trade risk at ₹50 in this source version. |
| `MAX_TRADES_PER_DAY` | `2` | Config default; approved strategy schema allows at most 2. |
| `MAX_OPEN_POSITIONS` | `1` | Maximum open positions enforced by risk validation. |
| `OPENAI_API_KEY` | blank | Required for AI research/global intelligence. Keep secret. |
| `OPENAI_MODEL` | `gpt-5` | Model name used by the current source default; verify account/model availability before running research. |
| `AI_WEB_SEARCH_ENABLED` | `true` | Enables Responses API web-search tool in the research calls. This is not SearXNG. |
| `UPSTOX_CLIENT_ID` | blank | Upstox app/client ID. |
| `UPSTOX_CLIENT_SECRET` | blank | Upstox OAuth client secret. Never disclose. |
| `UPSTOX_REDIRECT_URI` | `http://127.0.0.1:8000/api/broker/upstox/callback` | Must match the redirect URI configured in the Upstox developer app. |
| `UPSTOX_ACCESS_TOKEN` | blank | User access token; required by the current feed wrapper. Treat as secret. |
| `UPSTOX_MODE` | `sandbox` | Code accepts `sandbox` or `live`; keep sandbox for development. |
| `UPSTOX_SANDBOX_TOKEN` | blank | Sandbox token used by the Upstox order wrapper when mode is sandbox. |
| `LIVE_TRADING_ENABLED` | `false` | Keep false. Live endpoint remains unimplemented regardless. |
| `LIVE_TRADING_ACK` | blank | Additional acknowledgement gate in source; does not enable live execution. |
| `AUDIT_DB_PATH` | `./data/audit.db` | SQLite audit DB path; when launched from `backend`, resolves to `backend/data/audit.db`. |

The source also reads `INTELLIGENCE_MAX_AGE_MINUTES` with default `60`, although it is not currently listed in `.env.example`. It is the maximum age accepted for the global-intelligence readiness check.

**Important configuration mismatch to resolve deliberately:** The project’s previously discussed risk preference was up to ₹100 planned loss per trade, but the current checked-in source template defaults `MAX_RISK_PER_TRADE=50`, and the Pydantic approval schema has `le=50`. Do not simply change one value: update config, schemas, tests, UI assumptions and the risk review together, then retest. For the present ₹10,000 account, keep risk conservative and do not treat the historical preference as permission to raise limits.

### 5.4 Start backend

Keep the virtual environment active. Run from the `backend` directory:

```powershell
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Backend URLs:

- Health check (no login needed): http://127.0.0.1:8000/api/health
- The first start prints a setup code for creating the dashboard login. Every other page needs that login.

Leave this terminal open.

### 5.5 Start frontend in a second PowerShell window

```powershell
cd $HOME\\Trabot\\frontend
npm install
npm run dev
```

Open:

- Dashboard: http://127.0.0.1:5173

The dashboard calls the API at its own address. In development, `frontend/vite.config.js` passes `/api` and `/ws` to `http://127.0.0.1:8000`; set `TRABOT_BACKEND` to use another address.

### 5.6 Run backend tests

Open a third PowerShell window:

```powershell
cd $HOME\\Trabot\\backend
.\\.venv\\Scripts\\Activate.ps1
python -m pytest -q tests
python -m compileall -q app
```

The repository review report records five backend tests passing at the time of that review. Always rerun locally; do not assume the result on a different PC.

### 5.7 Optional frontend production build

```powershell
cd $HOME\\Trabot\\frontend
npm install
npm run build
```

The existing review report says frontend dependency installation/build was not completed in the review environment. This must be validated on the target PC.

## 6. Normal daily startup and shutdown

### Startup

1. Start Docker Desktop only if using SearXNG.
2. Start backend in PowerShell (backend directory, venv active).
3. Start frontend in another PowerShell (frontend directory).
4. Open dashboard at `http://127.0.0.1:5173`.
5. Confirm `/api/status` reports paper mode and live orders disabled.
6. Sign in, open the Audit Ledger tab and select **Verify chain**.
7. Keep bot stopped until data, research, risk and audit checks have been inspected.

### Shutdown

1. Use dashboard Stop Bot / Kill Switch.
2. Stop the backend with Ctrl+C.
3. Stop the frontend with Ctrl+C.
4. Do not delete `backend/data/audit.db`; it contains the local audit history.

## 7. Current API route inventory

The following routes are present in `backend/app/main.py`:

| Method | Route | Purpose |
|---|---|---|
| GET | `/api/status` | Bot, feed, kill-switch, autonomy, intelligence and readiness status. |
| POST | `/api/bot` | Start/stop bot control; stopping re-engages kill switch and revokes autonomy. |
| POST | `/api/autonomy` | Enable/disable paper autonomy; enabling requires bot started, daily loss limit and readiness. |
| POST | `/api/kill-switch` | Emergency stop for new orders; disables autonomy. |
| POST | `/api/intelligence/refresh` | OpenAI global macro/geopolitical research refresh. |
| GET | `/api/intelligence/latest` | Latest intelligence brief/status. |
| POST | `/api/market/connect` | Starts Upstox MarketDataStreamerV3 for supplied instrument keys. |
| GET | `/api/market/latest` | Latest ticks held in runtime memory. |
| WS | `/ws/market` | WebSocket stream of runtime ticks/status. |
| POST | `/api/research` | Ad-hoc OpenAI research using user-supplied context. |
| POST | `/api/orders/paper` | Validated paper order creation. |
| GET | `/api/orders` | Runtime orders list. |
| PATCH | `/api/orders/{signal_id}` | Modify or close a paper trade; closing calculates P&L/charges. |
| GET | `/api/account` | Capital, P&L, open positions, daily loss state. |
| POST | `/api/daily-lock/reset` | Resets daily-loss comparison baseline; does not erase cumulative P&L or re-enable autonomy. |
| POST | `/api/candidates` | Create trade candidate. |
| GET | `/api/candidates` | List runtime candidates. |
| POST | `/api/candidates/{candidate_id}/decision` | Approve/reject/watchlist candidate. |
| GET | `/api/audit/events` | Read audit events. |
| GET | `/api/audit/verify` | Verify SHA-256 audit chain. |
| GET | `/api/broker/upstox/login` | Generate Upstox OAuth login URL/state. |
| GET | `/api/broker/upstox/callback` | OAuth code exchange callback. |
| POST | `/api/orders/upstox-sandbox` | Sandbox order submission route in source; not certified end-to-end. |
| POST | `/api/orders/live` | Deliberately returns HTTP 501; live execution not implemented. |

### Current readiness gates

The backend marks itself ready only when:

- Bot is enabled.
- Market feed is connected and last tick is no older than 10 seconds.
- Global intelligence is no older than `INTELLIGENCE_MAX_AGE_MINUTES` (default 60).
- Audit ledger is available.
- Emergency kill switch is released.
- Daily loss lock is clear.

The trade validator additionally requires an approved daily strategy, approved symbol, an open-position slot, remaining daily trade count, acceptable risk, a tick no older than 3 seconds, and LTP within 0.25% of approved entry.

**Feed freshness discrepancy:** readiness allows last feed activity up to 10 seconds, while order validation requires the specific instrument tick to be no older than 3 seconds. A connected WebSocket indicator alone is not enough to authorise a trade.

## 8. Upstox integration — current status and configuration

### Implemented in repository

- OAuth login URL generation.
- OAuth authorization-code exchange.
- Upstox Python SDK `MarketDataStreamerV3` wrapper in `backend/app/feed.py`.
- Feed subscription request from dashboard currently uses:
  - `NSE_INDEX|Nifty 50`
  - `NSE_INDEX|Nifty Bank`
- Feed uses `full` mode and reads LTP from incoming feed messages.
- Upstox API wrapper has separate sandbox and live order base URLs.
- Sandbox order route is present.

### Not verified / not production complete

- Real Upstox OAuth flow on target Windows PC.
- Token refresh/renewal and secure token persistence.
- Real WebSocket feed connection, protobuf decoding compatibility and reconnect under network failures.
- Instrument-key master lookup and dynamic subscription management.
- Candle aggregation (1m/5m), VWAP, opening-range levels and historical candle reconciliation.
- Option-chain, Greeks, OI and bid/ask pipeline.
- Sandbox order placement, order status polling, modifications, cancellations, partial fills and fill reconciliation.
- Production order state machine, recovery after process restart, live exits and broker reconciliation.
- Live order execution is explicitly not implemented.

### Upstox local setup checklist

1. Create/verify the Upstox developer app.
2. Set its redirect URI exactly to `http://127.0.0.1:8000/api/broker/upstox/callback`.
3. Add client ID and client secret to `backend/.env` locally.
4. Keep `UPSTOX_MODE=sandbox`, `APP_MODE=paper`, `LIVE_TRADING_ENABLED=false`.
5. Start the backend and dashboard and sign in, at `http://127.0.0.1:5173` (not `localhost`, or the Upstox return page will not see your session).
6. Call `GET /api/broker/upstox/login`, open the returned authorization URL and complete broker login.
7. The callback response currently returns the access token in its JSON body for local handling. Do not copy it into chat, screenshots or Git. Store it only in a local secret store or local ignored `.env` as `UPSTOX_ACCESS_TOKEN`, then restart backend because configuration is loaded at process start.
8. For the current feed code, `UPSTOX_ACCESS_TOKEN` is required even though the order mode is sandbox. Sandbox token is used by the sandbox order wrapper, not by the current market feed wrapper.
9. From dashboard, request the market feed connection. Verify timestamps and tick updates via `GET /api/market/latest`.
10. Do not send sandbox or live orders until a separate test plan validates all broker responses and failure cases.

The callback currently returns the access token to the browser response; this is a security hardening item. Prefer changing this flow to store the token server-side in a secure local secret store and return only a success status.

## 9. SearXNG on a separate Windows PC — status and separation

**Status:** No SearXNG files or Docker Compose configuration are present in the inspected Trabot repository. The earlier setup discussion suggested running SearXNG in Docker on another PC, locally bound to port 8080. It was not verified as installed, running, or connected to Trabot.

If installed on a second PC, it is a separate service:

- SearXNG web UI: `http://localhost:8080` on that PC.
- Docker Desktop must be running.
- Docker Compose project/config should live in a dedicated directory such as `$HOME\\searxng`, not inside the Trabot backend.
- Previous suggested setup used upstream SearXNG container compose files and a localhost binding. Re-check the current official SearXNG Docker instructions before reusing those commands; do not assume the earlier example `.env` variables or compose file are still valid.
- The earlier example bound to `127.0.0.1:8080`, which means only that PC can access it. A second PC cannot reach it using localhost.
- To let Trabot on another PC use SearXNG, configure a private LAN/VPN route and firewall restrictions, then explicitly implement and test a SearXNG HTTP search adapter in Trabot. Do not expose an unauthenticated SearXNG instance to the public internet.

**Current integration fact:** `AI_WEB_SEARCH_ENABLED=true` selects OpenAI's built-in Responses API web-search tool. It does not point to SearXNG. A SearXNG adapter, URL setting, API client and tests still need to be implemented if SearXNG is to become Trabot's search provider.

## 10. Trading rules and reporting requirements

The project requirements discussed for the trading research workflow:

- Indian markets: NSE and BSE; future extension to US markets, currencies and commodities.
- Consolidated report categories:
  1. Overall market opportunities.
  2. Low-price / low-capital stocks.
  3. Lower-risk / high-potential setups.
  4. Swing and positional trades (typically 2–15 sessions).
  5. Up to five options opportunities across index and stock options, only where contract liquidity, premiums and risk are verified.
- Global-to-India macro research: domestic politics and policy, RBI/SEBI, rates and bonds, crude and commodities, FX, FII/DII flows, global indices/sessions, geopolitics, sanctions, shipping and sector transmission.
- Every setup should show: instrument, BUY/LONG or SELL/SHORT, entry, stop, targets, risk/reward, quantity, capital required, maximum loss, confidence score and rationale.
- Do not fabricate live prices, timestamps, FII/DII data, option premiums, fills, backtest statistics or confidence probabilities.
- Distinguish a research confidence score from an empirically calibrated win probability.
- Reject stale quotes, missed breakouts and trades whose entry/stop/target are no longer valid.
- Do not force a minimum number of trades. No-trade is a valid desk decision.
- User's previously discussed starting capital: ₹10,000. Risk settings must be reconciled with the checked-in source before any live or autonomous use.
- No naked option selling for the small account; options should remain paper-only until chain, spread, lot-size, IV/Greeks, OI, expiry and loss calculations are verified.

The code currently provides a basic risk validator, not the full institutional research/strategy engine described above.

## 11. Audit and safety behaviour

### Audit ledger

`backend/app/audit.py` creates a SQLite table `audit_events` with sequence, event ID, UTC timestamp, event type, actor, entity ID, JSON payload, previous hash and event hash.

- WAL journal mode.
- FULL synchronous commits.
- SHA-256 chain.
- SQLite triggers reject ordinary UPDATE and DELETE on audit rows.
- `GET /api/audit/verify` checks the chain.
- Default DB: `backend/data/audit.db` when launched from backend directory.

Limitations: local administrator can alter the database; there is no external hash anchoring; runtime positions/orders/candidates are in memory and are lost on restart; the audit ledger alone is not full event-sourced recovery.

### Safety controls

- Paper mode default.
- Bot master start/stop.
- Emergency kill switch.
- Autonomy requires an explicit daily max-loss amount.
- Daily loss lock is separate from emergency kill switch.
- Daily lock reset changes the P&L comparison baseline; it does not erase cumulative P&L or re-enable autonomy.
- Audit failures fail closed for order-related API actions.
- Live order endpoint remains HTTP 501.

Do not remove or bypass these controls.

## 12. Known gaps / development backlog

Priority order:

1. **Live data correctness:** validate Upstox V3 WebSocket on Windows, instrument key mapping, feed timestamps, stale-feed detection and reconnect.
2. **Market-data engine:** build 1m/5m candles from ticks, VWAP, volume profiles, opening range, session highs/lows and historical reconciliation.
3. **Options data:** verified option chain, bid/ask, OI/change OI, IV/Greeks, expiry/lot-size validation and liquidity filters.
4. **Trade lifecycle:** broker order state machine, order/modify/cancel, partial fills, fill reconciliation, SL/target monitoring and restart recovery.
5. **Persistence:** durable positions, orders, candidates, approvals and strategy state; replay from audit/event store.
6. **Strategy validation:** backtests with realistic charges/slippage, walk-forward and out-of-sample testing, regime segmentation, drawdown and calibration.
7. **Independent review:** actual independent human/agent review with evidence. The existing review report states its three review passes were performed by the same assistant in separate lenses, not independent reviewers.
8. **Security:** authentication/authorisation, secret storage, callback token handling, CSRF/state protections, rate limits, deployment hardening and external security review.
9. **Frontend:** install/build, API error states, automated UI/E2E tests and configurable API base URL.
10. **Macro intelligence:** persist source URLs/publication times, event taxonomy, sector exposure, realised market response and forecast accuracy.
11. **SearXNG adapter (optional):** only if desired; implement configurable endpoint, safe network access, source normalisation and tests.
12. **Compliance:** broker onboarding, exchange/broker algo-trading requirements, applicable SEBI/exchange circulars, audit retention and legal/compliance review before any live deployment.

An 85% win-rate target is an aspiration, not a promise or acceptance criterion. It must be evaluated on statistically meaningful out-of-sample results with costs and drawdowns included.

## 13. Troubleshooting

| Symptom | Checks |
|---|---|
| Dashboard says backend not reachable | Confirm backend terminal is running on port 8000; open `http://127.0.0.1:8000/api/health`. |
| `ModuleNotFoundError` | Activate `backend\\.venv`; rerun `pip install -r requirements.txt`. |
| PowerShell activation blocked | Use process-scoped execution policy command in section 5.2. |
| Frontend cannot reach API | Confirm the backend is on port 8000, or set `TRABOT_BACKEND` before `npm run dev`. |
| AI research returns 503 | Set `OPENAI_API_KEY` in local `backend/.env`; restart backend. |
| Feed connect says token missing | Set `UPSTOX_ACCESS_TOKEN` locally; restart backend. |
| Feed not fresh / not READY | Verify Upstox OAuth/token validity, instrument keys, WebSocket connectivity and latest tick timestamps. |
| Audit database error | Check write permissions and free disk space under `backend/data`; preserve the DB for investigation. |
| Port already in use | Find the process using 8000 or 5173 and stop it, or deliberately update backend/frontend config together. |
| SearXNG not reachable from other PC | Localhost binding only serves the SearXNG PC; use private LAN/VPN and firewall allowlisting after configuring it securely. |

## 14. Release checklist — before any funded/live trading

Do not enable live trading until every item below has documentary evidence:

- [ ] All backend tests pass on deployment PC.
- [ ] Frontend production build passes.
- [ ] Windows restart/recovery test passes.
- [ ] Upstox OAuth and token lifecycle tested securely.
- [ ] Live feed timestamps and instrument mapping verified against broker UI.
- [ ] Stale/disconnected feed blocks new entries.
- [ ] 1m/5m candles and indicators reconciled against trusted source.
- [ ] Option-chain values and lot sizes verified.
- [ ] Paper trading run across varied market regimes with realistic charges/slippage.
- [ ] Out-of-sample performance, drawdown, expectancy and calibration independently reviewed.
- [ ] Order lifecycle, partial fills, rejects, cancel/replace and broker reconciliation tested.
- [ ] Emergency kill switch and daily loss lock tested under failure conditions.
- [ ] Durable restart recovery and backup/restore tested.
- [ ] Authentication, authorisation and secrets handling hardened.
- [ ] Broker/exchange/regulatory/compliance requirements reviewed.
- [ ] Independent technical, risk and security reviews completed.
- [ ] Explicit user approval documented for any live execution change.

**Until then: paper trading only.**

---

## 15. Official and project references

- Trabot repository: https://github.com/Rahul9715/Trabot
- Upstox developer documentation: https://upstox.com/developer/api-documentation/
- Upstox Market Data Feed V3: https://upstox.com/developer/api-documentation/v3/get-market-data-feed/
- OpenAI API documentation: https://platform.openai.com/docs/
- SearXNG documentation: https://docs.searxng.org/
- SearXNG Docker installation: https://docs.searxng.org/admin/installation-docker.html

**Last repository inspection recorded in this document:** 17 December 2026. Reinspect the default branch before using this runbook after future code changes.
