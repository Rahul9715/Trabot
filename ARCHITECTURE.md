# Architecture v1

React dashboard -> FastAPI -> two desks, each with its own rules, limits, runner and SQLite database: the stock desk and the scanner. Beside them are a live NSE price feed, news research and an options analyser, which place no orders. The Dashboard tab only reads both desks (`/api/stocks/overview`, `/api/scanner/overview`) and has the kill switch, which halts them.

Upstox integration:
- OAuth 2.0 login URL and callback exchange
- Upstox Python SDK MarketDataStreamerV3 for V3 protobuf WebSocket stream
- Order endpoints: only the stock desk (`backend/app/stocks/live.py`) submits real orders, off by default

AI:
- OpenAI Responses API
- User-supplied timestamped market context
- Explicit instruction to separate facts, assumptions, uncertainty and missing data

Real execution is limited to the stock desk and gated by a server setting, an authenticator code, a daily broker login and the switch in the Stocks tab. See `docs/LIVE_TRADING.md`. The scanner has no real execution.

## v2.0 audit and safety additions

- `backend/app/audit.py` provides an append-only SQLite ledger, WAL, FULL synchronous commits, update/delete guards and SHA-256 event chaining.
- The dashboard supports a light and a dark theme.
- Audit ledger persistence is not equivalent to durable trading-state recovery. Full event-sourced replay, external hash anchoring and production hardening remain outstanding.

## Stock desk (`backend/app/stocks/`)

A self-contained paper desk for Indian and US stocks. It has its own durable SQLite database, background runner and `/api/stocks` routes. The dashboard's emergency kill switch halts it too. See [docs/STOCKS_DESK.md](docs/STOCKS_DESK.md).

## Scanner (`backend/app/scanner/`)

Scans all liquid NSE and US stocks and all NSE option underlyings, and paper-trades the setups. It reuses the stock desk's calendars, data clients and SQLite store class, but has its own database, runner and `/api/scanner` routes. `rules.py` holds pure functions shared with `scripts/scanner_backtest.py`. It has no order code, so it can't place real orders. See [docs/SCANNER.md](docs/SCANNER.md).
