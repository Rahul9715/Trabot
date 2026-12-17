"""Risk checks for options candidates.

Applies the same limits as the equity path (per-trade risk, trades per day,
open positions, daily loss, kill switch, daily loss lock), using the stricter
of the session approval and the dashboard values. Adds option-specific rules:
no naked shorts, no unlimited loss, profit after costs, capital/margin within
the account, and at most one credit spread.

The session-approval symbol list is not applied: every options underlying is
approved by default (Rahul's instruction, 2026-12-17).
"""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from ..risk import current_daily_pnl

IST = ZoneInfo("Asia/Kolkata")


def effective_limits(state) -> dict:
    per_trade = float(state.cfg_max_risk_per_trade)
    trades = int(state.cfg_max_trades_per_day)
    daily_caps = []
    dash = getattr(state, "risk_limits", None)          # dashboard limits (PR 2), if present
    if isinstance(dash, dict) and dash.get("max_daily_loss"):
        daily_caps.append(float(dash["max_daily_loss"]))
    if state.autonomous_daily_loss_limit:
        daily_caps.append(float(state.autonomous_daily_loss_limit))
    appr = state.approval
    if appr:
        try:
            exp = datetime.fromisoformat(appr["expires_at"].replace("Z", "+00:00"))
            active = datetime.now(timezone.utc) < exp
        except Exception:
            active = False
        if active:
            per_trade = min(per_trade, float(appr["max_risk_per_trade"]))
            trades = min(trades, int(appr["max_trades"]))
            daily_caps.append(float(appr["max_daily_loss"]))
    return {"max_risk_per_trade": per_trade, "max_trades_per_day": trades,
            "max_open_positions": int(state.cfg_max_open_positions),
            "max_daily_loss": min(daily_caps) if daily_caps else None}


def capital_in_use(state) -> float:
    return round(sum(float(o.get("capital_blocked") or 0) for o in state.orders
                     if o.get("status") == "OPEN" and o.get("kind") == "OPTIONS"), 2)


def _today_orders(state):
    today = datetime.now(IST).date()
    out = []
    for o in state.orders:
        try:
            if datetime.fromisoformat(o["created_at"]).astimezone(IST).date() == today:
                out.append(o)
        except Exception:
            continue
    return out


def check(c: dict, state, cfg: dict) -> list[str]:
    """Return every reason the candidate may not be paper-executed (empty = passes)."""
    reasons = list(c.get("data_problems") or [])
    if reasons:
        return reasons
    if c.get("naked_short_problems"):
        reasons += c["naked_short_problems"]
    if c.get("unlimited_loss") or c.get("max_loss") is None:
        reasons.append("Unlimited or undefined loss: not allowed.")
    lim = effective_limits(state)
    risk = c.get("risk_rupees")
    if risk is None:
        reasons.append("Risk amount unknown.")
    elif risk > lim["max_risk_per_trade"]:
        reasons.append(f"Risk ₹{risk:,.2f} exceeds the per-trade limit ₹{lim['max_risk_per_trade']:,.2f}.")
    # Profit potential after costs
    if c["strategy"] == "BREAKOUT_BUY":
        if (c.get("planned_profit_at_target") or 0) <= 0:
            reasons.append("No profit at target after costs.")
    elif c["strategy"] != "EVENT_STRADDLE":
        if c.get("max_profit_net_of_costs") is None or c["max_profit_net_of_costs"] <= 0:
            reasons.append("Maximum profit does not cover round-trip costs.")
    if c["strategy"] == "DEBIT_SPREAD" and (c.get("reward_risk") or 0) < cfg["debit_min_reward_risk"]:
        reasons.append(f"Reward/risk {c.get('reward_risk')} is below {cfg['debit_min_reward_risk']}.")
    if c["strategy"] == "CREDIT_SPREAD":
        if (c.get("credit_to_width") or 0) < cfg["credit_min_credit_to_width"]:
            reasons.append(f"Credit is {c.get('credit_to_width')} of spread width; minimum {cfg['credit_min_credit_to_width']}.")
        if not (c.get("margin") or {}).get("verified"):
            reasons.append("Hedged margin not verified by the broker.")
        open_credit = sum(1 for o in state.orders if o.get("status") == "OPEN" and o.get("strategy") == "CREDIT_SPREAD")
        if open_credit >= cfg["credit_max_open"]:
            reasons.append(f"Credit spread limit reached ({cfg['credit_max_open']} open).")
    # Capital
    need = c.get("required_capital")
    free = float(state.cfg_starting_capital) - capital_in_use(state)
    if need is None:
        reasons.append("Required capital/margin unknown.")
    elif need > free:
        reasons.append(f"Needs ₹{need:,.2f} but only ₹{free:,.2f} of capital is free.")
    # Shared account limits
    if len([o for o in state.orders if o.get("status") == "OPEN"]) >= lim["max_open_positions"]:
        reasons.append(f"Maximum open positions ({lim['max_open_positions']}) reached.")
    if len(_today_orders(state)) >= lim["max_trades_per_day"]:
        reasons.append(f"Daily trade limit ({lim['max_trades_per_day']}) reached.")
    if lim["max_daily_loss"] is None:
        reasons.append("No daily loss cap is set. Create a session approval or set the full-auto loss limit.")
    else:
        pnl = current_daily_pnl(state) - float(state.daily_loss_baseline or 0)
        if pnl <= -lim["max_daily_loss"]:
            reasons.append("Daily loss limit reached.")
    if state.kill_switch:
        reasons.append("Kill switch is active.")
    if state.daily_loss_lock:
        reasons.append("Daily loss lock is active.")
    if not state.bot_enabled:
        reasons.append("Bot is OFF.")
    if getattr(state, "execution_mode", "PAPER") != "PAPER":
        reasons.append("Options strategies are paper-only. Switch the execution mode to Paper to simulate them.")
    return reasons
