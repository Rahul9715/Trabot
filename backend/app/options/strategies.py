"""The four options strategies. Each builder turns a verified option-chain
snapshot into a trade candidate showing legs, max loss, max profit,
break-evens, lot size, capital/margin and full F&O costs.

Builders never invent prices. If a leg has no live bid/ask, the candidate is
returned BLOCKED with the reason and without payoff numbers.
"""
from __future__ import annotations

import math
import uuid
from datetime import datetime, timezone, date

from .chain import OptionChainSnapshot, verify_snapshot, verify_leg_quote, fill_price
from .costs import strategy_costs
from .payoff import analyse, find_naked_shorts

STRATEGY_VERSIONS = {
    "DEBIT_SPREAD": "OPT-DEBIT-v1",
    "BREAKOUT_BUY": "OPT-BREAKOUT-v1",
    "EVENT_STRADDLE": "OPT-EVENT-v1",
    "CREDIT_SPREAD": "OPT-CREDIT-v1",
}


# ── Signals from the underlying's own tick history ──────────────────────────

def _ema(prices, period):
    if len(prices) < period:
        return None
    k = 2.0 / (period + 1)
    e = sum(prices[:period]) / period
    for p in prices[period:]:
        e = p * k + e * (1 - k)
    return e


def trend_view(prices: list[float], fast: int, slow: int, min_ticks: int) -> str | None:
    if len(prices) < max(min_ticks, slow + 5):
        return None
    f, s, last = _ema(prices, fast), _ema(prices, slow), prices[-1]
    if f is None or s is None:
        return None
    if f > s and last > f:
        return "BULLISH"
    if f < s and last < f:
        return "BEARISH"
    return None


def breakout_signal(prices: list[float], lookback: int, pct: float) -> str | None:
    if len(prices) < lookback + 1:
        return None
    window, last = prices[-lookback - 1:-1], prices[-1]
    if last > max(window) * (1 + pct / 100):
        return "UP"
    if last < min(window) * (1 - pct / 100):
        return "DOWN"
    return None


# ── Candidate assembly ──────────────────────────────────────────────────────

def _new_id(strategy: str, underlying: str) -> str:
    return f"OPT-{strategy[:5]}-{underlying[:6]}-{uuid.uuid4().hex[:8]}".upper()


def _base(strategy, snap: OptionChainSnapshot | None, view, rationale, underlying=None, underlying_key=None):
    return {
        "candidate_id": _new_id(strategy, (snap.underlying if snap else underlying) or "NA"),
        "kind": "OPTIONS",
        "mode": "PAPER",
        "strategy": strategy,
        "strategy_version": STRATEGY_VERSIONS[strategy],
        "underlying": snap.underlying if snap else underlying,
        "underlying_key": snap.underlying_key if snap else underlying_key,
        "expiry": snap.expiry if snap else None,
        "view": view,
        "rationale": rationale,
        "legs": [],
        "lot_size": snap.lot_size if snap else None,
        "lots": None, "quantity": None,
        "net_premium_per_unit": None, "net_type": None,
        "max_profit": None, "max_loss": None,
        "max_profit_net_of_costs": None, "max_loss_incl_costs": None,
        "break_evens": [], "costs": None,
        "required_capital": None, "margin": None,
        "risk_rupees": None, "risk_basis": None, "reward_risk": None,
        "confidence": None,
        "confidence_note": "No calibrated win probability exists for these rules; none is shown.",
        "data": {"source": snap.source if snap else None, "fetched_at": snap.fetched_at if snap else None,
                 "spot": snap.spot if snap else None},
        "data_problems": [],
        "block_reasons": [],
        "status": "PENDING",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


def blocked(strategy, reasons, underlying=None, underlying_key=None, view=None, snap=None, rationale=""):
    c = _base(strategy, snap, view, rationale or "Blocked before pricing.", underlying, underlying_key)
    c["data_problems"] = list(reasons)
    c["block_reasons"] = list(reasons)
    c["status"] = "BLOCKED"
    return c


def assemble(strategy, snap: OptionChainSnapshot, spec: list[tuple], lots: int, view, rationale,
             cfg: dict) -> dict:
    """spec: [(strike, "CE"/"PE", "BUY"/"SELL"), ...]"""
    c = _base(strategy, snap, view, rationale)
    problems = verify_snapshot(snap, cfg["max_quote_age_seconds"])
    legs = []
    for strike, typ, side in spec:
        if strike is None:
            problems.append(f"Required {typ} strike is outside the listed chain.")
            continue
        q = snap.quote(strike, typ)
        problems += verify_leg_quote(q, side, cfg["max_spread_pct"])
        if q is None:
            continue
        legs.append({"instrument_key": q.instrument_key, "option_type": typ, "strike": strike,
                     "side": side, "expiry": snap.expiry, "bid": q.bid, "ask": q.ask, "ltp": q.ltp,
                     "oi": q.oi, "greeks": q.greeks, "greeks_source": snap.source if q.greeks else None})
    c["legs"] = legs
    if problems:
        c["data_problems"] = problems
        c["block_reasons"] = list(problems)
        c["status"] = "BLOCKED"
        return c
    price_legs(c, snap.lot_size, lots)
    return c


def price_legs(c: dict, lot_size: int, lots: int) -> dict:
    """Fill prices, payoff and costs for ``lots`` lots of every leg."""
    lots = max(1, int(lots))
    qty = lot_size * lots
    for l in c["legs"]:
        l["lots"], l["quantity"] = lots, qty
        l["premium"] = fill_price_from_leg(l)
    naked = find_naked_shorts(c["legs"])
    p = analyse(c["legs"])
    costs = strategy_costs(c["legs"])
    net = sum((l["premium"] if l["side"] == "BUY" else -l["premium"]) for l in c["legs"])
    c.update({
        "lots": lots, "quantity": qty,
        "net_premium_per_unit": round(abs(net), 2), "net_type": "DEBIT" if net > 0 else "CREDIT",
        "max_profit": p["max_profit"], "max_loss": p["max_loss"],
        "unlimited_profit": p["unlimited_profit"], "unlimited_loss": p["unlimited_loss"],
        "break_evens": p["break_evens"], "costs": costs,
        "max_profit_net_of_costs": None if p["max_profit"] is None else round(p["max_profit"] - costs["round_trip_total"], 2),
        "max_loss_incl_costs": None if p["max_loss"] is None else round(p["max_loss"] + costs["round_trip_total"], 2),
        "naked_short_problems": naked,
    })
    if net > 0:
        c["required_capital"] = round(net * qty + costs["entry"]["total"], 2)
        c["margin"] = {"basis": "Premium paid (long options need no further margin).",
                       "amount": c["required_capital"], "verified": True}
    c["risk_rupees"] = c["max_loss_incl_costs"]
    c["risk_basis"] = "Maximum loss at expiry plus round-trip costs."
    if c["max_loss_incl_costs"] and c["max_profit_net_of_costs"] is not None:
        c["reward_risk"] = round(c["max_profit_net_of_costs"] / c["max_loss_incl_costs"], 2)
    return c


def fill_price_from_leg(l: dict) -> float:
    return float(l["ask"] if l["side"] == "BUY" else l["bid"])


def per_lot_loss(c: dict) -> float | None:
    return c["max_loss_incl_costs"] / c["lots"] if c.get("max_loss_incl_costs") and c.get("lots") else None


def size_lots(c: dict, risk_budget: float, max_lots: int, capital_budget: float | None = None) -> dict:
    """Re-price with the largest lot count within the risk and capital budgets
    (at least 1 lot, so the risk check can show why a trade does not fit)."""
    if c["status"] == "BLOCKED" or not c.get("lot_size"):
        return c
    best = 1
    for n in range(1, max(1, max_lots) + 1):
        price_legs(c, c["lot_size"], n)
        risk_ok = (c["risk_rupees"] or math.inf) <= risk_budget
        cap_ok = capital_budget is None or (c.get("required_capital") or 0) <= capital_budget
        if risk_ok and cap_ok:
            best = n
        else:
            break
    return price_legs(c, c["lot_size"], best)


# ── 1. Debit spreads ────────────────────────────────────────────────────────

def build_debit_spread(snap, view, cfg, risk_budget):
    atm = snap.atm_strike()
    w = cfg["debit_width_steps"]
    if view == "BULLISH":
        spec = [(atm, "CE", "BUY"), (snap.strike_offset(atm, w), "CE", "SELL")]
        name = "Bull call spread"
    else:
        spec = [(atm, "PE", "BUY"), (snap.strike_offset(atm, -w), "PE", "SELL")]
        name = "Bear put spread"
    rationale = (f"{name} on {snap.underlying} ({snap.expiry}): {view.lower()} trend on the underlying. "
                 f"Buy the ATM strike, sell {w} strikes further out. The net debit is the most this can lose.")
    c = assemble("DEBIT_SPREAD", snap, spec, 1, view, rationale, cfg)
    return size_lots(c, risk_budget, cfg["debit_max_lots"])


# ── 2. Breakout option buying ───────────────────────────────────────────────

def build_breakout_buy(snap, direction, cfg, risk_budget, capital):
    atm = snap.atm_strike()
    steps = cfg["breakout_otm_steps"]
    if direction == "UP":
        spec, view = [(snap.strike_offset(atm, steps), "CE", "BUY")], "BULLISH"
    else:
        spec, view = [(snap.strike_offset(atm, -steps), "PE", "BUY")], "BEARISH"
    stop_pct, tgt_pct = cfg["breakout_stop_pct"], cfg["breakout_target_pct"]
    rationale = (f"Breakout {direction.lower()} on {snap.underlying}: price cleared its {cfg['breakout_lookback_ticks']}-tick "
                 f"range by {cfg['breakout_pct']}%. Buy a slightly out-of-the-money "
                 f"{'call' if direction == 'UP' else 'put'}. Strict stop at -{stop_pct:g}% of premium, "
                 f"target +{tgt_pct:g}%.")
    c = assemble("BREAKOUT_BUY", snap, spec, 1, view, rationale, cfg)
    if c["status"] == "BLOCKED":
        return c
    cap_budget = capital * cfg["breakout_max_capital_pct"] / 100
    best = 1
    for n in range(1, max(1, cfg["breakout_max_lots"]) + 1):
        _apply_breakout_stop(c, n, stop_pct, tgt_pct)
        if c["risk_rupees"] <= risk_budget and c["required_capital"] <= cap_budget:
            best = n
        else:
            break
    return _apply_breakout_stop(c, best, stop_pct, tgt_pct)


def _apply_breakout_stop(c, lots, stop_pct, tgt_pct):
    price_legs(c, c["lot_size"], lots)
    prem, qty = c["net_premium_per_unit"], c["quantity"]
    stop = round(prem * (1 - stop_pct / 100), 2)
    target = round(prem * (1 + tgt_pct / 100), 2)
    rt = c["costs"]["round_trip_total"]
    stop_loss_rupees = round((prem - stop) * qty + rt, 2)
    target_profit = round((target - prem) * qty - rt, 2)
    c.update({
        "stop_premium": stop, "target_premium": target,
        "risk_rupees": stop_loss_rupees,
        "risk_basis": (f"Loss if the -{stop_pct:g}% premium stop fills, plus costs. A gap can skip the stop: "
                       f"the full premium (max_loss_incl_costs) is the worst case."),
        "planned_profit_at_target": target_profit,
        "reward_risk": round(target_profit / stop_loss_rupees, 2) if stop_loss_rupees > 0 else None,
    })
    return c


# ── 3. Event straddles / strangles ──────────────────────────────────────────

def build_event_straddle(snap, event, cfg, risk_budget):
    atm = snap.atm_strike()
    k = cfg["event_otm_steps"]
    spec = [(snap.strike_offset(atm, k), "CE", "BUY"), (snap.strike_offset(atm, -k), "PE", "BUY")]
    kind = "straddle" if k == 0 else "strangle"
    rationale = (f"Event {kind} on {snap.underlying} for '{event['name']}' on {event['date']}. "
                 f"Small, occasional trade (1 lot): option premiums are usually already high before events, "
                 f"so this is the weakest of the four strategies. Exit soon after the event.")
    c = assemble("EVENT_STRADDLE", snap, spec, 1, "VOLATILITY", rationale, cfg)
    c["event"] = event
    return c


# ── 4. Hedged credit spreads ────────────────────────────────────────────────

def build_credit_spread(snap, view, cfg, margin_fn=None):
    atm = snap.atm_strike()
    s, w = cfg["credit_short_otm_steps"], cfg["credit_width_steps"]
    if view == "BULLISH":
        short = snap.strike_offset(atm, -s)
        spec = [(short, "PE", "SELL"), (snap.strike_offset(short, -w) if short is not None else None, "PE", "BUY")]
        name = "Bull put spread"
    else:
        short = snap.strike_offset(atm, s)
        spec = [(short, "CE", "SELL"), (snap.strike_offset(short, w) if short is not None else None, "CE", "BUY")]
        name = "Bear call spread"
    rationale = (f"{name} on {snap.underlying} ({snap.expiry}): {view.lower()} trend. Sell {s} strikes out of the money, "
                 f"buy the hedge {w} strikes further out. Defined risk; one position at most; broker margin required.")
    c = assemble("CREDIT_SPREAD", snap, spec, 1, view, rationale, cfg)
    if c["status"] == "BLOCKED":
        return c
    width = abs(c["legs"][0]["strike"] - c["legs"][1]["strike"])
    c["credit_to_width"] = round(c["net_premium_per_unit"] / width, 3) if width else None
    margin = None
    if margin_fn is not None:
        try:
            margin = margin_fn(c["legs"])
        except Exception as e:  # network / auth / API error
            margin = None
            c["margin_error"] = str(e)
    if margin is None:
        reason = ("Broker margin unavailable, so the hedged margin is unverified. "
                  "Check the exact figure in Upstox's margin calculator; this candidate stays blocked.")
        c["margin"] = {"verified": False, "amount": None, "basis": reason}
        c["block_reasons"].append(reason)
        c["status"] = "BLOCKED"
        return c
    c["margin"] = {"verified": True, "amount": margin["final_margin"],
                   "required_margin_without_hedge_benefit": margin.get("required_margin"),
                   "basis": "Upstox /v2/charges/margin final_margin (hedge benefit included).",
                   "fetched_at": margin.get("fetched_at")}
    c["required_capital"] = round(margin["final_margin"] + c["costs"]["entry"]["total"], 2)
    return c


def event_in_window(event: dict, expiry: str, window_days: int, today: date | None = None) -> bool:
    today = today or date.today()
    try:
        d = date.fromisoformat(event["date"])
        exp = date.fromisoformat(expiry)
    except (KeyError, ValueError):
        return False
    return today <= d <= exp and (d - today).days <= window_days
