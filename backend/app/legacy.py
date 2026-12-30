"""Trades and suggestions of the Dashboard's first engine, which was removed on 29 December 2026.

It kept its trades in memory only, but wrote each one to the audit ledger, which is never deleted. This reads them
back. Nothing writes these events any more, so they are read once.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from functools import lru_cache

from . import audit

log = logging.getLogger("trabot")
DESK = "Old Dashboard engine"
ACCEPTED, CLOSED, REFUSED = "PAPER_ORDER_ACCEPTED", "PAPER_TRADE_CLOSED", "TRADE_ORDER_REJECTED"
SUGGESTED, DECIDED = "TRADE_CANDIDATE_CREATED", "TRADE_CANDIDATE_DECISION"
DECISION = {"APPROVED": "You approved it", "REJECTED": "You declined it", "WATCHLIST": "You put it on the watchlist"}


@lru_cache(maxsize=2)
def _read(path) -> tuple[list[dict], list[dict]]:
    with sqlite3.connect(path, timeout=10) as c:
        rows = c.execute("SELECT entity_id, event_type, occurred_at, payload_json FROM audit_events WHERE event_type IN "
                         "(?,?,?,?,?) ORDER BY seq", (ACCEPTED, CLOSED, REFUSED, SUGGESTED, DECIDED)).fetchall()
    trades: dict[str, dict] = {}
    seen: dict[str, dict] = {}
    for entity, kind, at, text in rows:
        try:
            x = json.loads(text)
            if kind == ACCEPTED:
                trades[entity] = _trade(entity, x, at)
                seen[f"o{entity}"] = _seen(entity, x, at, "TAKEN", "Traded", "")
            elif kind == CLOSED:
                trades[entity] = _trade(entity, {**x["before"], **x["changes"]}, at)
            elif kind == REFUSED:
                seen[f"o{entity}"] = _seen(entity, x["signal"], at, "REFUSED", "Refused by a safety check", str(x.get("reason") or ""))
            elif kind == SUGGESTED:
                seen[f"c{entity}"] = _seen(entity, x, at, "UNDECIDED", "Suggested, and never decided", "")
            else:
                seen[f"c{entity}"] = _seen(entity, x["candidate"], at, "DECIDED", DECISION.get(x["decision"], str(x["decision"])),
                                           str(x.get("reason") or ""))
        except (KeyError, TypeError, ValueError):
            log.warning("An old %s event could not be read", kind)
    return list(trades.values()), list(seen.values())


def _trade(entity: str, o: dict, at: str) -> dict:
    done = o.get("status") == "CLOSED"
    return {"id": f"old-{entity}", "desk": DESK, "symbol": o["symbol"],
            "trade": f"{'Bought' if o['side'] == 'BUY' else 'Sold short'} {o['quantity']}", "price_currency": "INR",
            "entry": o.get("actual_entry") or o["entry"], "exit": o.get("actual_exit"),
            "result": o.get("net_pnl", o.get("realised_pnl")) if done else None, "result_currency": "INR",
            "reason": o.get("exit_reason") or "Closed" if done else "No close was recorded. This engine forgot its open trades when it restarted",
            "opened_at": o.get("created_at") or at, "closed_at": o.get("closed_at") or at if done else None}


def _seen(entity: str, s: dict, at: str, code: str, label: str, note: str) -> dict:
    return {"id": f"old-{code}-{entity}", "source": DESK, "symbol": s["symbol"], "rule": s.get("strategy_version") or "",
            "session_day": at[:10], "reason": code, "reason_label": label, "note": note, "why": s.get("rationale") or ""}


def _all() -> tuple[list[dict], list[dict]]:
    try:
        return _read(audit.DB_PATH)
    except sqlite3.Error:  # no ledger yet, or it can't be read; the other lists still work
        return [], []


def trades() -> list[dict]:
    return _all()[0]


def considered() -> list[dict]:
    return _all()[1]
