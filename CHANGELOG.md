# Changelog

## Unreleased — Dashboard trading controls
- Per-trade risk limit, daily trade count cap and daily total loss cap are editable from the dashboard (`PUT /api/settings/risk-limits`). The server rejects values above `MAX_RISK_PER_TRADE_CEILING`, `MAX_TRADES_PER_DAY_CEILING` and `MAX_DAILY_LOSS_CEILING`, and requires daily loss cap >= per-trade risk. Limits can only be tightened while fully automated.
- The risk engine applies the stricter of the daily strategy approval and the dashboard limits. The Approval schema no longer hardcodes ₹50 / 2 trades; it uses the configured ceilings.
- One-click semi-automated / fully automated switch (`POST /api/trading-mode`), built on the existing autonomy gate. Fully automated uses the daily loss cap as the autonomous loss allowance.
- One-click paper / real switch (`POST /api/execution-mode`) with a typed confirmation phrase. Real mode is refused unless LIVE_TRADING_ENABLED, LIVE_TRADING_ACK, UPSTOX_MODE=live, kill switch released and daily loss lock clear. Live execution is still unimplemented: while Real is selected, paper orders are refused and `/api/orders/live` still returns 501. Kill switch, bot stop and day rollover revert to Paper.
- Every change and every rejected change is recorded in the audit ledger (`RISK_LIMITS_UPDATED`, `RISK_LIMITS_CHANGE_REJECTED`, `TRADING_MODE_CHANGED`, `EXECUTION_MODE_CHANGED`, `EXECUTION_MODE_CHANGE_REJECTED`).
- Default `STARTING_CAPITAL` is now 50000. New `MAX_DAILY_LOSS` (default 100) setting.
- Merged with the main-branch operating-mode / execution-mode / runtime-config work: `/api/bot/mode`, `/api/execution-mode` (`LIVE_SELECTED` is accepted as an alias for `REAL`) and `PATCH /api/config` now go through the same validated, gated and audited paths. `/api/config` also exposes `max_daily_loss` and the ceilings.
- Known limitation: dashboard-edited limits are held in memory and revert to `.env` values on restart.

## 2.0.0 — Development milestone
- Added SQLite append-only audit ledger with SHA-256 hash chaining and integrity verification endpoint.
- Added audit records for candidate creation/decisions, AI research, bot controls, paper orders and paper trade closure/modification.
- Added trade candidate confidence, rationale, evidence, strategy version and dual-review fields.
- Added suggested-versus-actual paper trade price fields and paper exit P&L with charges.
- Replaced daily loss hard lock/kill-switch conflation with a separate daily loss lock and explicit reset baseline.
- Added one-click daily lock reset without erasing cumulative P&L or re-enabling autonomy.
- Added dashboard light/dark theme and candidate/audit panels.
- Live order route remains deliberately disabled.
