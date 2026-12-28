"""Per-order charges for overnight (delivery) stock trades, in local currency.

Every fill in the paper desk and the backtest pays these. They are published
broker rates, so check them again before relying on them:
  India: https://upstox.com/brokerage-charges/ (read 2026-12-27)
  US:    https://upstox.com/us-stocks/         (read 2026-12-27)

Not modelled: income tax, TCS on remittances above Rs 10 lakh a year, and the
bank's currency conversion spread when money is sent to or from the US.
"""
from __future__ import annotations

import math


def _cent_up(value: float) -> float:
    return math.ceil(value * 100 - 1e-9) / 100 if value > 0 else 0.0


def india_delivery(side: str, price: float, qty: float) -> float:
    value = price * qty
    brokerage = 20.0
    exchange = value * 0.0000307
    sebi = value * 10 / 1e7
    ipft = value * 0.01 / 1e7
    dp = 20.0 if side == "SELL" else 0.0
    stt = value * 0.001
    stamp = value * 0.00015 if side == "BUY" else 0.0
    gst = 0.18 * (brokerage + exchange + sebi + ipft + dp)
    return round(brokerage + exchange + sebi + ipft + dp + stt + stamp + gst, 2)


def us_stock(side: str, price: float, qty: float) -> float:
    value = price * qty
    brokerage = max(1.0, value * 0.001)
    ifsca = value * 0.00005
    cat = _cent_up(qty * 0.000002)
    sec = _cent_up(value * 0.0000206) if side == "SELL" else 0.0
    taf = _cent_up(min(9.79, qty * 0.000195)) if side == "SELL" else 0.0
    gst = 0.18 * (brokerage + ifsca)
    return round(brokerage + ifsca + cat + sec + taf + gst, 2)


_MODELS = {"IN": india_delivery, "US": us_stock}


def order_charges(market: str, side: str, price: float, qty: float) -> float:
    if side not in ("BUY", "SELL"):
        raise ValueError("side must be BUY or SELL")
    if price <= 0 or qty <= 0:
        raise ValueError("price and quantity must be positive")
    return _MODELS[market](side, price, qty)


def round_trip(market: str, price: float, qty: float, slippage_bps: float) -> float:
    """Cost of buying and selling at an unchanged price, slippage on both sides included."""
    return (order_charges(market, "BUY", price, qty) + order_charges(market, "SELL", price, qty)
            + 2 * price * qty * slippage_bps / 1e4)
