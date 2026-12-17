"""Options scan and paper execution.

``scan`` fetches verified option chains, runs the enabled strategies and
stores candidates. In full-auto mode, candidates that pass every risk check
are paper-executed right away ("execute when profit potential is found").
In semi-auto mode they wait for a click. Nothing here places a broker order.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone, timedelta, date

from ..audit import record_event
from ..config import UPSTOX_ACCESS_TOKEN
from ..state import state
from . import risk as orisk
from .chain import UpstoxOptionData
from .config import options_config, events
from .strategies import (build_debit_spread, build_breakout_buy, build_event_straddle,
                         build_credit_spread, blocked, trend_view, breakout_signal, event_in_window)

# candidate_id -> candidate
option_candidates: dict[str, dict] = {}
_last_scan = {"at": 0.0}


def data_provider():
    """The broker data source, or None when no access token is configured."""
    return UpstoxOptionData(UPSTOX_ACCESS_TOKEN) if UPSTOX_ACCESS_TOKEN else None


def _prices(underlying_key: str) -> list[float]:
    return [float(h["ltp"]) for h in state.tick_history.get(underlying_key, [])]


def _cooling_down(strategy: str, underlying: str, minutes: float) -> bool:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    for c in option_candidates.values():
        if c["strategy"] == strategy and c["underlying"] == underlying and c["status"] != "BLOCKED":
            if c["status"] == "PENDING" or datetime.fromisoformat(c["created_at"]) > cutoff:
                return True
    return False


def _recent_event_trade(days: int) -> bool:
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    return any(o.get("strategy") == "EVENT_STRADDLE" and datetime.fromisoformat(o["created_at"]) > cutoff
               for o in state.orders)


def generate_for(snap, u: dict, cfg: dict, strategies: list[str], view_override: str | None,
                 provider=None) -> list[dict]:
    """Run the strategies for one underlying's snapshot. Returns candidates."""
    lim = orisk.effective_limits(state)
    risk_budget = lim["max_risk_per_trade"]
    capital = float(state.cfg_starting_capital)
    prices = _prices(u["key"])
    view = view_override or trend_view(prices, state.ema_fast, state.ema_slow, cfg["trend_min_ticks"])
    out = []
    for name in strategies:
        if not cfg["strategies"].get(name):
            continue
        if _cooling_down(name, u["name"], cfg["cooldown_minutes"]):
            continue
        if name == "DEBIT_SPREAD" and view in ("BULLISH", "BEARISH"):
            out.append(build_debit_spread(snap, view, cfg, risk_budget))
        elif name == "CREDIT_SPREAD" and view in ("BULLISH", "BEARISH"):
            margin_fn = provider.margin if provider is not None else None
            out.append(build_credit_spread(snap, view, cfg, margin_fn))
        elif name == "BREAKOUT_BUY":
            sig = breakout_signal(prices, cfg["breakout_lookback_ticks"], cfg["breakout_pct"])
            if sig:
                out.append(build_breakout_buy(snap, sig, cfg, risk_budget, capital))
        elif name == "EVENT_STRADDLE":
            if _recent_event_trade(cfg["event_min_days_between"]):
                continue
            for ev in events:
                if ev["underlying"].upper() == u["name"].upper() and event_in_window(ev, snap.expiry, cfg["event_window_days"]):
                    out.append(build_event_straddle(snap, ev, cfg, risk_budget))
                    break
    return out


def scan(underlyings: list[str] | None = None, strategies: list[str] | None = None,
         view: str | None = None, provider=None, auto_execute: bool | None = None) -> list[dict]:
    cfg = options_config
    provider = provider if provider is not None else data_provider()
    strategies = strategies or list(cfg["strategies"].keys())
    targets = [u for u in cfg["underlyings"] if not underlyings or u["name"].upper() in [x.upper() for x in underlyings]]
    created = []
    for u in targets:
        if provider is None:
            cands = [blocked(s, ["No verified option-chain data: UPSTOX_ACCESS_TOKEN is not set, so option "
                                 "prices, lot size and margin cannot be read. Nothing is estimated."],
                             underlying=u["name"], underlying_key=u["key"], view=view)
                     for s in strategies if cfg["strategies"].get(s)]
        else:
            try:
                snap = provider.chain(u["name"], u["key"], u.get("expiry_rule", "nearest"))
            except Exception as e:
                cands = [blocked(s, [f"Option chain fetch failed for {u['key']}: {e}"],
                                 underlying=u["name"], underlying_key=u["key"], view=view)
                         for s in strategies if cfg["strategies"].get(s)]
            else:
                cands = generate_for(snap, u, cfg, strategies, view, provider)
        for c in cands:
            if c["status"] != "BLOCKED":
                reasons = orisk.check(c, state, cfg)
                c["risk_check"] = {"passed": not reasons, "reasons": reasons,
                                   "limits": orisk.effective_limits(state)}
            option_candidates[c["candidate_id"]] = c
            record_event("OPTIONS_CANDIDATE_CREATED", c, entity_id=c["candidate_id"])
            created.append(c)
    _last_scan["at"] = time.time()
    if auto_execute is None:
        auto_execute = bool(state.autonomous_mode)
    if auto_execute:
        for c in created:
            if c["status"] == "PENDING" and c.get("risk_check", {}).get("passed"):
                try:
                    paper_execute(c["candidate_id"], actor_auto=True)
                except ValueError:
                    pass
    return created


def paper_execute(candidate_id: str, actor_auto: bool = False) -> dict:
    """Record a paper position for a candidate after re-running every check."""
    c = option_candidates.get(candidate_id)
    if not c:
        raise KeyError("Options candidate not found in this runtime session.")
    if c["status"] != "PENDING":
        raise ValueError(f"Candidate is {c['status']}, not PENDING.")
    reasons = []
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(c["data"]["fetched_at"])).total_seconds() \
        if c["data"].get("fetched_at") else None
    if age is None or age > options_config["execute_max_age_seconds"]:
        reasons.append("Option prices are too old to execute against. Scan again.")
    reasons += orisk.check(c, state, options_config)
    if actor_auto:
        if not state.autonomous_mode:
            reasons.append("Full-auto mode is off.")
        try:
            from .. import main as _main
            if not _main.readiness()["ready"]:
                reasons.append("Bot is not READY; autonomous orders blocked.")
        except Exception as e:
            reasons.append(f"Readiness check failed: {e}")
    if reasons:
        c["risk_check"] = {"passed": False, "reasons": reasons, "limits": orisk.effective_limits(state)}
        record_event("OPTIONS_ORDER_REJECTED", {"candidate_id": candidate_id, "reasons": reasons}, entity_id=candidate_id)
        raise ValueError("; ".join(reasons))
    side = "BUY" if c["net_type"] == "DEBIT" else "SELL"
    order = {
        "signal_id": c["candidate_id"], "kind": "OPTIONS", "strategy": c["strategy"],
        "strategy_version": c["strategy_version"], "symbol": c["underlying"],
        # No tick stream exists for a multi-leg position, so unrealised P&L is not
        # marked to market automatically. Close it with PATCH /api/orders/{id}.
        "instrument_token": f"OPTIONS|{c['candidate_id']}",
        "side": side, "quantity": c["quantity"], "lots": c["lots"], "lot_size": c["lot_size"],
        "entry": c["net_premium_per_unit"], "actual_entry": c["net_premium_per_unit"],
        "stop_loss": c.get("stop_premium"), "target": c.get("target_premium"),
        "legs": c["legs"], "expiry": c["expiry"],
        "max_loss_incl_costs": c["max_loss_incl_costs"], "max_profit_net_of_costs": c["max_profit_net_of_costs"],
        "break_evens": c["break_evens"], "estimated_costs": c["costs"],
        "risk": c["risk_rupees"], "capital_blocked": c["required_capital"],
        "status": "OPEN", "mode": "PAPER", "product": "D",
        "actor": "options-engine-auto" if actor_auto else "user",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "exit_note": ("Close with actual_exit = net premium per unit at exit "
                      "(long minus short), and charges = the actual exit + entry charges."),
    }
    record_event("OPTIONS_PAPER_ORDER_ACCEPTED", order, entity_id=c["candidate_id"])
    state.orders.append(order)
    c["status"] = "EXECUTED_PAPER"
    c["executed_at"] = order["created_at"]
    return order


def due_for_scan() -> bool:
    return (options_config["enabled"] and state.bot_enabled and not state.kill_switch
            and time.time() - _last_scan["at"] >= options_config["scan_interval_seconds"])


def in_market_hours(now: datetime | None = None) -> bool:
    from zoneinfo import ZoneInfo
    n = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo("Asia/Kolkata"))
    return n.weekday() < 5 and (9, 20) <= (n.hour, n.minute) < (15, 0)


def background_tick():
    """Called from the app's background loop (in a worker thread)."""
    if due_for_scan() and in_market_hours():
        _last_scan["at"] = time.time()  # claim the slot before the network call
        scan()
