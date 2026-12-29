"""Closes the intraday engine's paper trades at their stop-loss. The stock desk checks its own stops.

The stop is the trade's own, or the maximum stop-loss if that is closer to the entry. Both the
maximum and the on/off button are the stock desk's paper settings, so one control covers all paper trades.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from .audit import record_event
from .backtest import trade_costs
from .stocks import api as stocks_api

log = logging.getLogger(__name__)


def level(order: dict, max_pct: float) -> float:
    entry = float(order.get("actual_entry") or order["entry"])
    own = float(order.get("actual_stop_loss") or order["stop_loss"])
    if order["side"] == "BUY":
        return max(own, entry * (1 - max_pct / 100))
    return min(own, entry * (1 + max_pct / 100))


def check(state) -> None:
    """Runs every second, also when the agent is off or the kill switch is on. Raises nothing."""
    try:
        if not any(o.get("status") == "OPEN" for o in list(state.orders)):
            return
        desk = stocks_api.desk()
        if desk.stops_off_until:
            return
        max_pct = desk.settings.max_stop_loss_pct
        with state.order_lock:
            for order in state.orders:
                if order.get("status") == "OPEN":
                    _check_one(state, order, max_pct)
    except Exception:
        log.exception("Stop-losses on intraday paper trades could not be checked")


def _check_one(state, order: dict, max_pct: float) -> None:
    tick = state.ticks.get(order.get("instrument_token"))
    if not tick:
        return
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(tick["received_at"])).total_seconds()
    if age > state.cfg_stale_tick_seconds:
        return
    price, stop, buy = float(tick["ltp"]), level(order, max_pct), order["side"] == "BUY"
    if price > stop if buy else price < stop:
        return
    entry, qty = float(order.get("actual_entry") or order["entry"]), int(order["quantity"])
    gross = round((price - entry) * qty * (1 if buy else -1), 2)
    charges = round(trade_costs(entry, price, qty, order["side"]), 2)
    net = round(gross - charges, 2)
    changes = {"actual_exit": price, "gross_pnl": gross, "charges": charges, "net_pnl": net, "realised_pnl": net,
               "status": "CLOSED", "exit_reason": f"Stop hit at {stop:.2f}",
               "closed_at": datetime.now(timezone.utc).isoformat()}
    before = order.copy()
    order.update(changes)
    state.daily_realised_pnl += net
    try:
        record_event("PAPER_TRADE_CLOSED", {"before": before, "changes": changes}, entity_id=order["signal_id"])
    except Exception:  # an exit lowers risk, so a broken ledger must not block it
        log.exception("A stop-loss exit was not written to the audit ledger")
