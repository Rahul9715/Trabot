"""Every past trade of the Stocks and Scanner tabs and of the old Dashboard engine, newest first. Nothing is ever deleted."""
from __future__ import annotations

import json
from typing import Literal

from fastapi import APIRouter, Query

from . import legacy
from .scanner import api as scanner_api
from .scanner.settings import LABELS
from .stocks import api as stocks_api
from .stocks.markets import MARKETS


def _qty(n: float) -> str:
    return f"{n:.6f}".rstrip("0").rstrip(".")


router = APIRouter(prefix="/api/history", tags=["history"])


def _stock(t: dict) -> dict:
    return {"id": f"stocks-{t['id']}", "desk": f"Stocks, {'US' if t['market'] == 'US' else 'India'}", "symbol": t["symbol"],
            "trade": f"Bought {_qty(t['qty'])}", "price_currency": MARKETS[t["market"]].currency, "entry": t["entry"],
            "exit": t["exit"], "result": t["net"], "result_currency": MARKETS[t["market"]].currency,
            "reason": t["reason"], "opened_at": t["opened_at"], "closed_at": t["closed_at"]}


def _scanned(t: dict) -> dict:
    what = f"{'Bought' if t['direction'] > 0 else 'Sold short'} {_qty(t['qty'])}"
    if t["legs"]:
        legs = ", ".join(f"{'bought' if g['side'] > 0 else 'sold'} {g['strike']:g} {g['kind']}" for g in json.loads(t["legs"]))
        what = f"{legs[0].upper()}{legs[1:]}, {_qty(t['qty'])} units"
    return {"id": f"scanner-{t['id']}", "desk": LABELS[t["style"]], "symbol": t["symbol"], "trade": what,
            "price_currency": MARKETS[t["market"]].currency, "entry": t["entry"], "exit": t["exit"],
            "result": round(t["pnl"], 2), "result_currency": "INR", "reason": t["exit_reason"],
            "opened_at": t["opened_at"], "closed_at": t["closed_at"]}


@router.get("")
def history(book: Literal["PAPER", "LIVE"] = "PAPER", limit: int = Query(25, ge=1, le=100_000), offset: int = Query(0, ge=0)):
    """The Scanner trades on paper only, so real money has stock trades alone."""
    stocks = (stocks_api.live_desk() if book == "LIVE" else stocks_api.desk()).store
    parts = [(stocks, "trades", "1=1", "net", _stock)]
    if book == "PAPER":
        parts.append((scanner_api.scanner().store, "paper_trades", "closed_at IS NOT NULL", "pnl", _scanned))
    rows, total, won = [], 0, 0
    for store, table, closed, result, view in parts:
        n = store.one(f"SELECT COUNT(*) n, COALESCE(SUM({result}>0),0) won FROM {table} WHERE {closed}")
        total, won = total + n["n"], won + n["won"]
        rows += map(view, store.all(f"SELECT * FROM {table} WHERE {closed} ORDER BY closed_at DESC, id LIMIT ?", offset + limit))
    if book == "PAPER":
        old = legacy.trades()
        total, won = total + len(old), won + sum((t["result"] or 0) > 0 for t in old)
        rows += old
    rows.sort(key=lambda t: t["closed_at"] or t["opened_at"], reverse=True)
    return {"book": book, "total": total, "won": won, "trades": rows[offset:offset + limit]}
