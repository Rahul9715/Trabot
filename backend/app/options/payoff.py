"""Expiry payoff, max profit/loss, break-evens and the naked-short guard.

All legs in a structure share one underlying and one expiry. Payoff is
piecewise linear in the underlying price, so it is exact to evaluate it at 0,
at every strike, and to look at the slope beyond the highest strike.
"""
from __future__ import annotations


def _intrinsic(option_type: str, strike: float, s: float) -> float:
    return max(0.0, s - strike) if option_type == "CE" else max(0.0, strike - s)


def payoff_at(legs: list[dict], s: float) -> float:
    total = 0.0
    for l in legs:
        sign = 1 if l["side"] == "BUY" else -1
        total += sign * l["quantity"] * (_intrinsic(l["option_type"], l["strike"], s) - l["premium"])
    return total


def find_naked_shorts(legs: list[dict]) -> list[str]:
    """Every short leg must be covered by long legs of the same type and expiry
    with at least the same total quantity. (Any strike caps the loss: a
    further-OTM long makes a credit spread, a nearer one a debit spread.)"""
    problems = []
    longs = [l for l in legs if l["side"] == "BUY"]
    used: dict[int, int] = {}
    for short in (l for l in legs if l["side"] == "SELL"):
        need = short["quantity"]
        for i, lg in enumerate(longs):
            if lg["option_type"] != short["option_type"] or lg.get("expiry") != short.get("expiry"):
                continue
            free = lg["quantity"] - used.get(i, 0)
            take = min(free, need)
            if take > 0:
                used[i] = used.get(i, 0) + take
                need -= take
            if need == 0:
                break
        if need > 0:
            problems.append(f"Naked short {short['option_type']} {short['strike']:g}: not fully covered by a long option of the same type and expiry.")
    return problems


def analyse(legs: list[dict]) -> dict:
    if not legs:
        raise ValueError("No legs")
    strikes = sorted({float(l["strike"]) for l in legs})
    points = [0.0] + strikes
    values = [payoff_at(legs, p) for p in points]
    # Slope above the highest strike: only calls contribute.
    upper_slope = sum((1 if l["side"] == "BUY" else -1) * l["quantity"] for l in legs if l["option_type"] == "CE")
    unlimited_loss = upper_slope < 0
    unlimited_profit = upper_slope > 0
    max_profit = None if unlimited_profit else max(values)
    max_loss = None if unlimited_loss else -min(values)
    if max_loss is not None:
        max_loss = max(0.0, max_loss)
    # Break-evens: sign changes between evaluation points, and beyond the top strike.
    bes = []
    for (a, va), (b, vb) in zip(zip(points, values), zip(points[1:], values[1:])):
        if va == 0:
            bes.append(a)
        elif va * vb < 0:
            bes.append(a + (b - a) * (-va) / (vb - va))
    top, vtop = points[-1], values[-1]
    if vtop == 0 and top not in bes:
        bes.append(top)
    elif upper_slope != 0 and vtop * upper_slope < 0:
        bes.append(top - vtop / upper_slope)
    return {
        "max_profit": None if max_profit is None else round(max_profit, 2),
        "max_loss": None if max_loss is None else round(max_loss, 2),
        "unlimited_profit": unlimited_profit,
        "unlimited_loss": unlimited_loss,
        "break_evens": [round(b, 2) for b in sorted(set(bes))],
    }
