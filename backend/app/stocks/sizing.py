"""Position sizing and the pre-trade cost gate. Pure functions, local currency."""
from __future__ import annotations

from dataclasses import dataclass

from .costs import order_charges, round_trip
from .markets import Market


@dataclass(frozen=True)
class Size:
    qty: float
    risk: float
    cost: float
    reason: str | None = None  # set when the trade is refused


def size_position(market: Market, price: float, stop_distance: float, risk_budget: float,
                  cash: float, max_value: float, max_cost_to_risk: float, slippage_bps: float) -> Size:
    """Largest quantity inside the risk budget, cash and position cap, or a refusal with the reason."""
    if price <= 0 or stop_distance <= 0 or stop_distance >= price:
        return Size(0, 0, 0, "Invalid price or stop distance")
    qty = market.round_quantity(min(risk_budget / stop_distance, max_value / price, cash / price))
    # Leave room for buy charges.
    while qty > 0 and qty * price + order_charges(market.code, "BUY", price, qty) > cash:
        qty = market.round_quantity(
            min(qty * 0.999, (cash - order_charges(market.code, "BUY", price, qty)) / price))
    if qty <= 0:
        return Size(0, 0, 0, "One share doesn't fit the risk budget, position cap or settled cash")
    risk, cost = qty * stop_distance, round_trip(market.code, price, qty, slippage_bps)
    if cost > max_cost_to_risk * risk:
        return Size(0, risk, cost, f"Costs of {cost:.2f} are {cost / risk * 100:.0f}% of the amount at risk "
                                   f"(limit {max_cost_to_risk * 100:.0f}%)")
    return Size(qty, risk, cost)
