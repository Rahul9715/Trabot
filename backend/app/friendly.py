"""Turns a refused setting into a sentence for the dashboard, with the field's name as the page shows it."""
from __future__ import annotations

from pydantic import ValidationError

from .scanner.settings import LABELS

NAMES = {"IN": "India", "US": "US", **LABELS, "capital": "Capital", "risk_per_trade": "Risk per trade",
         "daily_loss_limit": "Daily loss limit", "max_drawdown": "The fall that stops trading",
         "max_positions": "Max open trades", "max_entries_per_day": "Max new trades per day",
         "max_cost_to_risk": "Costs as a share of the risk", "max_stop_loss_pct": "Maximum stop-loss",
         "target_r": "Target", "slippage_bps": "Slippage", "symbols": "My list", "strategy": "Strategy",
         "universe": "Stocks to check", "mode": "Trading mode", "enabled": "Look for new trades", "trade": "Paper trade these setups"}


def _reason(e: dict) -> str:
    ctx = e.get("ctx") or {}
    kind = e["type"]
    if kind == "greater_than_equal":
        return f"must be at least {ctx['ge']:,g}"
    if kind == "less_than_equal":
        return f"can't be more than {ctx['le']:,g}"
    if kind == "greater_than":
        return f"must be more than {ctx['gt']:,g}"
    if kind.startswith("int_from"):
        return "must be a whole number"
    if kind.startswith(("float", "int", "finite")):
        return "must be a number"
    if kind == "too_short":
        return "needs at least one stock"
    if kind == "too_long":
        return f"can't have more than {ctx['max_length']} stocks"
    if kind == "extra_forbidden":
        return "isn't a setting"
    if kind in ("literal_error", "bool_parsing", "bool_type"):
        return "isn't one of the choices"
    return e["msg"].removeprefix("Value error, ")


def sentence(error: ValidationError) -> str:
    first = error.errors()[0]
    where = ", ".join(NAMES.get(x, str(x)) for x in first["loc"] if isinstance(x, str))
    if not where:
        return _reason(first)
    return f"{where}: {_reason(first)}" if first["type"] == "value_error" else f"{where} {_reason(first)}"
