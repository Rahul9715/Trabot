# Changelog

## Unreleased: feed and intelligence look after themselves
- The NSE price feed connects on start and reconnects by itself, using `UPSTOX_ANALYTICS_TOKEN`. Global intelligence refreshes by itself while the agent is on.
- While NSE is closed, the feed check says so instead of flickering. READY now needs the market to be open, so an old price sent on connecting no longer counts as live.
- The Upstox SDK skipped certificate checks on the price stream. Trabot now turns them on.

## Unreleased: real orders for the stock desk
- The Stocks tab has separate paper and real money switches for India and the US. Paper stays the default. Real trades have their own database, limits and halt (`docs/LIVE_TRADING.md`).
- Orders are recorded before sending, sent once, looked up by tag if the answer is lost, and booked only from fills that Upstox reports.
- The Upstox login page no longer shows the access token. It is saved in a private file on the server.
- Removed the old "Real money" pop-up, which only changed a label. The header now shows the stock desk's real state.
- Limits reject Infinity and NaN.

## Unreleased: stock desk for India and the US
- Added a paper desk for NSE and US stocks (`backend/app/stocks/`, Stocks tab, `/api/stocks`): daily momentum and breakout signals, approval or automatic mode, trailing stops, and per-market limits.
- Orders, fills, cash and positions survive a restart and are checked against the fill history on start.
- Rupee and dollar accounts are separate, with real broker charges, next-day settlement and a USD/INR rate.
- Added a portfolio backtest that runs the same rules. Neither strategy showed a reliable edge; see `docs/STOCKS_DESK.md`.
- The emergency kill switch also halts the stock desk. Live orders remain HTTP 501.

## 2.0.0 — Development milestone
- Added SQLite append-only audit ledger with SHA-256 hash chaining and integrity verification endpoint.
- Added audit records for candidate creation/decisions, AI research, bot controls, paper orders and paper trade closure/modification.
- Added trade candidate confidence, rationale, evidence, strategy version and dual-review fields.
- Added suggested-versus-actual paper trade price fields and paper exit P&L with charges.
- Replaced daily loss hard lock/kill-switch conflation with a separate daily loss lock and explicit reset baseline.
- Added one-click daily lock reset without erasing cumulative P&L or re-enabling autonomy.
- Added dashboard light/dark theme and candidate/audit panels.
- Live order route remains deliberately disabled.

## v2.1 (uncommitted dev build)
- Research/intelligence now use SearXNG (docker, `SEARXNG_URL`) for evidence; synthesis via NVIDIA NIM (`NVIDIA_API_KEY`, OpenAI-compatible) with OpenAI fallback; sources-only mode when no LLM key.
- New options engine (`backend/app/options.py`, `/api/options/analyze`): defined-risk structures, Black-Scholes IV/Greeks, lognormal POP/EV after charges, liquidity + risk-budget filters. Analysis only; no order placement.
- Equity strategies: trend-regime filter, minimum-target filter, trend-alignment confidence boost; filtered signals kept in `state.filtered_signals`.
- Frontend: Options and Backtest tabs, redesigned dashboard (sticky nav, KPI cards, tokens), research source list.
- Backtest harness (`backend/app/backtest.py`, `/api/backtest/run`): replays live strategy code, next-bar fills, slippage, NSE costs, in/out-of-sample split.
- Not validated: no backtest; POP/EV are model outputs, not guaranteed or calibrated returns. Option chain needs a live `UPSTOX_ACCESS_TOKEN`.
- Oracle Cloud Always Free deployment (`deploy/oracle/`): installer, systemd services, private dashboard through Tailscale, twice-daily verified backups, downtime alerts, and nightly deployment from `main` once its GitHub checks pass, with automatic rollback.
- Dashboard login with a password and authenticator app; all API routes need it except `/api/health`. The dashboard and API now share one address, so cross-origin access (CORS) and `/docs` are gone. Security test and fixes: `docs/SECURITY_TEST.md`.
