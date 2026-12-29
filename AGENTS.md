# Project instructions — NSE AI Trading Desk

## Project status
This repository is a development prototype (v2.0 baseline), not a production trading system. Paper mode is the default. Only the stock desk (`backend/app/stocks/live.py`) can place real orders, and only after the owner switches it to real money. The scanner is paper only, and the options analyser places no orders. Do not claim otherwise.

## Safety invariants
- Never commit credentials, tokens, `.env` files, private keys, broker secrets, account identifiers, or local audit databases.
- Keep `LIVE_TRADING_ENABLED=false` in the repository, examples, tests and deployment defaults. Only the owner sets it to true, on their own server.
- Never switch to real money, place a real order, or use a real broker login while building or testing. Tests use a pretend broker, and `backend/conftest.py` blocks the network.
- Real orders go through `LiveDesk._send`, and the stops and targets that Upstox holds through `backend/app/stocks/guards.py`. Nothing else may send one. Trabot must never sell while an Upstox order for the same shares may still sell, and a stop at Upstox only moves up. Keep these properties: recorded before sending, never resent when the outcome is unknown, one open order and one Upstox stop per stock, halt cancels working buys and leaves the stops at Upstox in place, exits run while halted or off (only the owner's stop-loss switch, which needs `require_recent_mfa` for real money and ends at 8 AM India time, pauses stops), and routes that turn on or loosen real trading need `require_recent_mfa`.
- Do not add real orders to another engine without the owner's explicit authorisation, broker/compliance validation, end-to-end testing and a safety review recorded in `docs/LIVE_TRADING.md`.
- The emergency kill switch halts every desk, also when the audit ledger is broken. Each desk has its own on/off switch and halt. A halt survives restarts and only the owner clears it.
- A new day or a daily loss limit ending must never erase P&L history or clear a halt.
- Audit failure must fail closed for new trades.
- Never fabricate quotes, fills, market timestamps, backtest results, review independence, or confidence probabilities.
- Confidence score is a research score, not a win probability unless empirically calibrated out of sample.

## Engineering workflow
- Read `README.md`, `ARCHITECTURE.md`, `CHANGELOG.md`, and `REVIEW_REPORT.md` before making material changes.
- Run backend tests with `cd backend && python -m pytest -q tests` and compile with `python -m compileall -q app`.
- Run `pip install -r requirements-dev.txt` first to include the checks against independent libraries. Without it those tests are skipped.
- For frontend changes run `npm install` (or `npm ci` only after a lockfile exists) and `npm run build`.
- Add tests for risk, order lifecycle, audit integrity, state recovery, and failure handling.
- Keep `.env.example` non-secret and synchronised with config parsing. Local runtime config belongs in ignored `.env`.
- Document assumptions, data source timestamps, incomplete features, and operational limitations.
- Do not describe same-model reviews as independent peer reviews. Record actual reviewers and evidence separately.
