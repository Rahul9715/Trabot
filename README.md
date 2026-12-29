# NSE AI Trading Desk — Development Release 2.0

> **Status: development prototype only.** This repository is the v2.0 baseline, not a production release. Paper trading is the default. The stock desk can place real Upstox orders once the owner enables it (see `docs/LIVE_TRADING.md`); it has not yet been tested against a real account. `/api/orders/live` returns HTTP 501.

## Repository conventions

- Keep credentials and local runtime state out of Git. Use `backend/.env.example` as a template and create an ignored `backend/.env` on your own PC.
- SQLite databases, logs, virtual environments, `node_modules/` and build output must not be committed.
- Read `CODEX.md` for project-specific development and safety invariants.

## Safety status

- The application starts in paper mode.
- Upstox integration is a scaffold; do not assume production broker execution is implemented.
- Autonomous scanner/scheduler, portfolio optimiser, continuous position monitor, broker fill reconciliation and production-grade recovery are incomplete.
- Before connecting a funded account, complete the checklist in `docs/LIVE_TRADING.md`.
- Never put credentials, OAuth tokens, passwords or client secrets in source control, screenshots or chat.

## Source baseline

The v2.0 development baseline includes a FastAPI backend, React/Vite frontend, SQLite append-only audit ledger with SHA-256 hash chain, candidate review fields, paper-trade suggested-versus-actual values, daily-loss reset controls, and light/dark dashboard theme.

## Stock desk (Indian and US stocks)

The **Stocks** tab paper-trades NSE and US stocks from daily signals, with its own saved positions, limits and restart recovery. It needs free read-only price keys in `backend/.env`. Setup, design and backtest results are in [docs/STOCKS_DESK.md](docs/STOCKS_DESK.md).

## Scanner (all liquid stocks and NSE options)

The **Scanner** tab checks every liquid NSE and US stock and every NSE option underlying for intraday, short-term and option setups, and trades them with paper money only. What it covers and how each rule did in tests is in [docs/SCANNER.md](docs/SCANNER.md).

The **Decisions** tab shows which potential trades were taken or skipped, why, what the skipped ones would have made, and what Trabot learned from them. See [docs/SKIPPED_TRADES.md](docs/SKIPPED_TRADES.md).

## Local setup

Backend (Python 3.10+):

```bash
cd backend
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
# Copy .env.example to .env and edit locally. Never commit .env.
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Frontend (Node.js 20+ recommended):

```bash
cd frontend
npm install
npm run dev
```

Dashboard: http://127.0.0.1:5173

The first time, the backend prints a setup code. Enter it in the dashboard to create your login (password plus an authenticator app). See `docs/SECURITY_TEST.md` for how the login works and what to do if you lose your phone.

Backend tests:

```bash
cd backend
python -m pytest -q tests
python -m compileall -q app
```

See `ARCHITECTURE.md`, `CHANGELOG.md`, `REVIEW_REPORT.md`, `CODEX.md` and `SECURITY.md` before changing execution, risk or audit code.

## Running 24x7 on a free server

See [`deploy/oracle/README.md`](deploy/oracle/README.md) for an Oracle Cloud Always Free setup (paper mode, private dashboard, backups and downtime alerts).

## Outstanding work

Durable event-sourced recovery, autonomous NSE scan and strategy scheduling, statistically calibrated confidence, portfolio allocation, genuinely independent review, complete broker order/fill lifecycle, asynchronous evidence archival, UI end-to-end testing, and compliance review remain outstanding.

A passing health/readiness check is not proof of production readiness and is not a trade signal.
