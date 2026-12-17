# Changelog

## Unreleased — Options strategies (paper only)
- Added four options strategy modules: debit spreads, breakout option buying, event straddles/strangles and hedged credit spreads (`backend/app/options/`).
- Candidates show legs, lot size, max loss and profit, break-evens, capital/margin and full NSE F&O costs, and go through the existing risk limits.
- Option prices, lot sizes and margins come only from the Upstox API; candidates are blocked when verified data is missing or stale. Naked short options are rejected.
- Added an Options tab to the dashboard. See `docs/OPTIONS_STRATEGIES.md`.

## 2.0.0 — Development milestone
- Added SQLite append-only audit ledger with SHA-256 hash chaining and integrity verification endpoint.
- Added audit records for candidate creation/decisions, AI research, bot controls, paper orders and paper trade closure/modification.
- Added trade candidate confidence, rationale, evidence, strategy version and dual-review fields.
- Added suggested-versus-actual paper trade price fields and paper exit P&L with charges.
- Replaced daily loss hard lock/kill-switch conflation with a separate daily loss lock and explicit reset baseline.
- Added one-click daily lock reset without erasing cumulative P&L or re-enabling autonomy.
- Added dashboard light/dark theme and candidate/audit panels.
- Live order route remains deliberately disabled.
