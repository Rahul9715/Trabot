"""Options strategy engine (analysis only — never places orders).

Defined-risk structures only (no naked short options). For a given underlying chain it
builds candidate structures for a market view, prices them from live chain quotes,
and ranks them using payoff maths, a lognormal distribution and a cost model.

Honesty notes (also returned in every response):
 * POP/EV come from a lognormal model on ATM implied vol. Under market-implied
   (zero-conviction) assumptions EV is ~ -costs: edge only comes from the *view*.
 * `conviction` (0..1) tilts the drift by up to 0.3 expected-moves. It is an
   assumption, not a calibrated win probability.
 * Charges are an estimate, not a contract note.
"""
import math
from itertools import product

SQRT2 = math.sqrt(2.0)


def _cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / SQRT2))


def bs_price(S: float, K: float, T: float, sigma: float, kind: str, r: float = 0.065) -> float:
    if T <= 0 or sigma <= 0:
        return max(0.0, (S - K) if kind == "CE" else (K - S))
    d1 = (math.log(S / K) + (r + sigma * sigma / 2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    if kind == "CE":
        return S * _cdf(d1) - K * math.exp(-r * T) * _cdf(d2)
    return K * math.exp(-r * T) * _cdf(-d2) - S * _cdf(-d1)


def implied_vol(price: float, S: float, K: float, T: float, kind: str, r: float = 0.065) -> float | None:
    intrinsic = max(0.0, (S - K) if kind == "CE" else (K - S))
    if price <= 0 or T <= 0 or price < intrinsic * 0.999:
        return None
    lo, hi = 0.01, 3.0
    if bs_price(S, K, T, hi, kind, r) < price:
        return None
    for _ in range(60):
        mid = (lo + hi) / 2
        if bs_price(S, K, T, mid, kind, r) > price:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def greeks(S, K, T, sigma, kind, r=0.065) -> dict:
    if T <= 0 or sigma <= 0:
        return {"delta": 1.0 if (kind == "CE" and S > K) else (-1.0 if (kind == "PE" and S < K) else 0.0),
                "theta_day": 0.0, "vega_pt": 0.0}
    sq = math.sqrt(T)
    d1 = (math.log(S / K) + (r + sigma * sigma / 2) * T) / (sigma * sq)
    d2 = d1 - sigma * sq
    pdf = math.exp(-d1 * d1 / 2) / math.sqrt(2 * math.pi)
    delta = _cdf(d1) if kind == "CE" else _cdf(d1) - 1
    theta = -S * pdf * sigma / (2 * sq)
    theta += (-r * K * math.exp(-r * T) * _cdf(d2)) if kind == "CE" else (r * K * math.exp(-r * T) * _cdf(-d2))
    return {"delta": delta, "theta_day": theta / 365.0, "vega_pt": S * pdf * sq / 100.0}


# ── View detection from a price series ───────────────────────────────────────

def _ema(p, n):
    if len(p) < n:
        return None
    k = 2 / (n + 1)
    e = sum(p[:n]) / n
    for x in p[n:]:
        e = x * k + e * (1 - k)
    return e


def view_from_prices(prices: list[float]) -> dict:
    """EMA(9/21) trend + slope. Returns view and conviction in 0..1 (an indicator, not a probability)."""
    f, s = _ema(prices, 9), _ema(prices, 21)
    if f is None or s is None:
        return {"view": "neutral", "conviction": 0.0, "reason": "not enough ticks for EMA(9/21)"}
    spread = (f - s) / s * 100
    if abs(spread) < 0.05:
        return {"view": "neutral", "conviction": 0.0, "reason": f"EMA spread {spread:.3f}% inside noise band"}
    conv = min(1.0, abs(spread) / 0.5)
    return {"view": "bullish" if spread > 0 else "bearish", "conviction": round(conv, 2),
            "reason": f"EMA9-EMA21 spread {spread:+.3f}%"}


# ── Chain helpers ────────────────────────────────────────────────────────────
# chain row: {"strike":float,"ce":{ltp,bid,ask,oi,volume,iv?,key?},"pe":{...}}

def _leg(row, kind, side):
    q = row["ce" if kind == "CE" else "pe"]
    return {"kind": kind, "strike": row["strike"], "side": side, "price": float(q.get("ltp") or 0),
            "bid": q.get("bid"), "ask": q.get("ask"), "oi": q.get("oi") or 0,
            "volume": q.get("volume") or 0, "key": q.get("key")}


def _liquid(leg, min_oi, max_spread_pct) -> bool:
    if leg["price"] <= 0 or leg["oi"] < min_oi:
        return False
    b, a = leg["bid"], leg["ask"]
    if b and a and a > 0:
        mid = (a + b) / 2
        if mid > 0 and (a - b) / mid * 100 > max_spread_pct:
            return False
    return True


def _atm_iv(chain, spot, T):
    row = min(chain, key=lambda r: abs(r["strike"] - spot))
    ivs = []
    for kind, k in (("CE", "ce"), ("PE", "pe")):
        q = row[k]
        iv = q.get("iv")
        if iv and iv > 0:
            ivs.append(iv / 100 if iv > 3 else iv)
        else:
            v = implied_vol(float(q.get("ltp") or 0), spot, row["strike"], T, kind)
            if v:
                ivs.append(v)
    return (sum(ivs) / len(ivs)) if ivs else None


# ── Payoff / metrics ─────────────────────────────────────────────────────────

def _payoff_unit(legs, ST):
    t = 0.0
    for l in legs:
        intrinsic = max(0.0, ST - l["strike"]) if l["kind"] == "CE" else max(0.0, l["strike"] - ST)
        t += l["side"] * (intrinsic - l["price"])
    return t


def estimate_charges(legs, lot_size, lots=1) -> float:
    """Brokerage ₹20/order in+out, plus ~0.1% of premium turnover for STT/exchange/GST/stamp (rough)."""
    turnover = sum(l["price"] * lot_size * lots for l in legs) * 2
    return len(legs) * 2 * 20.0 + turnover * 0.001


def metrics(legs, spot, T, sigma, lot_size, lots=1, conviction=0.0, view="neutral", r=0.065) -> dict:
    lo, hi = spot * math.exp(-5 * sigma * math.sqrt(T)), spot * math.exp(5 * sigma * math.sqrt(T))
    n = 1500
    xs = [lo + (hi - lo) * i / n for i in range(n + 1)]
    em = spot * sigma * math.sqrt(T)
    tilt = {"bullish": 1, "bearish": -1}.get(view, 0) * 0.3 * em * max(0.0, min(1.0, conviction))
    mu = math.log(spot) + (r - sigma * sigma / 2) * T + (tilt / spot)
    sd = sigma * math.sqrt(T)
    dx = (hi - lo) / n
    pop = ev = tot = 0.0
    for x in xs:
        z = (math.log(x) - mu) / sd
        w = math.exp(-z * z / 2) / (x * sd * math.sqrt(2 * math.pi)) * dx
        p = _payoff_unit(legs, x)
        tot += w
        ev += w * p
        if p > 0:
            pop += w
    pop, ev = pop / tot, ev / tot
    # exact extremes: payoff is piecewise linear → check kinks + wings
    pts = sorted({l["strike"] for l in legs} | {0.0, spot * 10})
    vals = [_payoff_unit(legs, x) for x in pts]
    mult = lot_size * lots
    max_profit, max_loss = max(vals) * mult, -min(vals) * mult
    # unbounded check: slope beyond top strike
    slope_hi = sum(l["side"] for l in legs if l["kind"] == "CE")
    unbounded_loss = slope_hi < 0
    bes = []
    fine = [0.5 * spot + spot * i / 4000 for i in range(4001)]
    prev = _payoff_unit(legs, fine[0])
    for a, b in zip(fine, fine[1:]):
        cur = _payoff_unit(legs, b)
        if prev == 0 or prev * cur < 0:
            bes.append(round(a, 1))
        prev = cur
    charges = estimate_charges(legs, lot_size, lots)
    return {"pop": round(pop, 4), "ev": round(ev * mult - charges, 2), "max_profit": round(max_profit, 2),
            "max_loss": round(max_loss, 2), "unbounded_loss": unbounded_loss, "breakevens": bes[:4],
            "charges_est": round(charges, 2),
            "net_premium": round(-sum(l["side"] * l["price"] for l in legs) * mult, 2),
            "expected_move": round(em, 1)}


# ── Strategy builders ────────────────────────────────────────────────────────

def _by_strike(chain):
    return {r["strike"]: r for r in chain}


def build_candidates(chain, spot, view, max_width_steps=4):
    strikes = sorted(r["strike"] for r in chain)
    if len(strikes) < 4:
        return []
    step = min(b - a for a, b in zip(strikes, strikes[1:]))
    rows = _by_strike(chain)
    atm = min(strikes, key=lambda k: abs(k - spot))
    i_atm = strikes.index(atm)

    def at(i):
        return rows[strikes[i]] if 0 <= i < len(strikes) else None

    out = []

    def add(name, legs_spec):
        legs = []
        for row, kind, side in legs_spec:
            if row is None:
                return
            legs.append(_leg(row, kind, side))
        out.append((name, legs))

    widths = range(1, max_width_steps + 1)
    if view == "bullish":
        add("Long Call (ATM)", [(at(i_atm), "CE", 1)])
        for w in widths:
            add(f"Bull Call Spread {strikes[i_atm]:.0f}/{(strikes[i_atm] + w * step):.0f}",
                [(at(i_atm), "CE", 1), (at(i_atm + w), "CE", -1)])
        for off, w in product((1, 2, 3), widths):
            add("Bull Put Spread", [(at(i_atm - off), "PE", -1), (at(i_atm - off - w), "PE", 1)])
    elif view == "bearish":
        add("Long Put (ATM)", [(at(i_atm), "PE", 1)])
        for w in widths:
            add("Bear Put Spread", [(at(i_atm), "PE", 1), (at(i_atm - w), "PE", -1)])
        for off, w in product((1, 2, 3), widths):
            add("Bear Call Spread", [(at(i_atm + off), "CE", -1), (at(i_atm + off + w), "CE", 1)])
    elif view == "volatile":
        add("Long Straddle", [(at(i_atm), "CE", 1), (at(i_atm), "PE", 1)])
        for off in (1, 2, 3):
            add("Long Strangle", [(at(i_atm + off), "CE", 1), (at(i_atm - off), "PE", 1)])
    else:  # neutral
        for off, w in product((1, 2, 3, 4), widths):
            add("Iron Condor", [(at(i_atm + off), "CE", -1), (at(i_atm + off + w), "CE", 1),
                                (at(i_atm - off), "PE", -1), (at(i_atm - off - w), "PE", 1)])
    return out


def analyze(chain: list[dict], spot: float, dte_days: float, lot_size: int, view: str = "neutral",
            conviction: float = 0.0, max_risk: float = 5000.0, lots: int = 1, min_oi: int = 1000,
            max_spread_pct: float = 6.0, min_pop: float = 0.30, top_n: int = 6) -> dict:
    notes = ["The chance of profit and the average result come from a standard price model, not from past trades. The average result is after estimated charges.",
             "Conviction tilts drift by up to 0.3 expected-moves — an assumption, not a calibrated probability.",
             "Analysis only: no orders are placed."]
    if not chain or spot <= 0 or lot_size <= 0:
        return {"ok": False, "error": "Need chain, spot>0 and lot_size>0", "results": [], "notes": notes}
    T = max(dte_days, 0.25) / 365.0
    sigma = _atm_iv(chain, spot, T)
    if not sigma:
        return {"ok": False, "error": "Cannot derive ATM implied vol from chain quotes", "results": [], "notes": notes}
    rejected = {"illiquid": 0, "risk_budget": 0, "low_pop": 0, "negative_ev": 0, "unbounded": 0}
    results = []
    for name, legs in build_candidates(chain, spot, view):
        if not all(_liquid(l, min_oi, max_spread_pct) for l in legs):
            rejected["illiquid"] += 1
            continue
        m = metrics(legs, spot, T, sigma, lot_size, lots, conviction, view)
        if m["unbounded_loss"]:
            rejected["unbounded"] += 1
            continue
        if m["max_loss"] > max_risk or m["max_loss"] <= 0:
            rejected["risk_budget"] += 1
            continue
        if m["pop"] < min_pop:
            rejected["low_pop"] += 1
            continue
        if m["ev"] <= 0:
            rejected["negative_ev"] += 1
            continue
        g = [greeks(spot, l["strike"], T, sigma, l["kind"]) for l in legs]
        net = {k: round(sum(l["side"] * x[k] for l, x in zip(legs, g)), 4) for k in ("delta", "theta_day", "vega_pt")}
        score = m["ev"] / m["max_loss"]
        results.append({"strategy": name, "view": view, "lots": lots, "lot_size": lot_size,
                        "legs": [{"action": "BUY" if l["side"] > 0 else "SELL", "type": l["kind"],
                                  "strike": l["strike"], "price": l["price"], "key": l["key"]} for l in legs],
                        **m, "return_on_risk": round(m["max_profit"] / m["max_loss"], 2),
                        "score": round(score, 4), "net_greeks_per_unit": net})
    results.sort(key=lambda x: x["score"], reverse=True)
    return {"ok": True, "spot": spot, "dte_days": dte_days, "atm_iv": round(sigma, 4), "view": view,
            "conviction": conviction, "rejected": rejected, "results": results[:top_n], "notes": notes}
