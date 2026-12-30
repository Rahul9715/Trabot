"""Charges for one executed order, in rupees (US: dollars), from published Upstox rates.

  Intraday stocks and options: https://upstox.com/brokerage-charges/ (read 2026-12-27)
Delivery and US stock charges come from app/stocks/costs.py. Income tax is not included.
"""
from __future__ import annotations

from ..stocks.costs import order_charges as stock_charges

SLIPPAGE = 0.0005  # per stock fill, on top of the bid or ask


def intraday(side: str, price: float, qty: float) -> float:
    value = price * qty
    brokerage, exchange, sebi = min(20.0, value * 0.001), value * 0.0000307, value / 1e6
    tax = value * 0.00025 if side == "SELL" else value * 0.00003
    return round(brokerage + exchange + sebi + tax + 0.18 * (brokerage + exchange + sebi), 2)


def option(side: str, premium: float, qty: float) -> float:
    value = premium * qty
    fees = 20.0 + value * 0.0003553 + value * 0.000005 + value / 1e6
    tax = value * 0.0015 if side == "SELL" else value * 0.00003
    return round(fees * 1.18 + tax, 2)


def charges(style: str, side: str, price: float, qty: float) -> float:
    if side not in ("BUY", "SELL") or price < 0 or qty <= 0:
        raise ValueError("charges need BUY or SELL, a price and a quantity")
    if style == "INTRADAY":
        return intraday(side, price, qty)
    if style in ("OPTIONS", "OPTION_DAY"):
        return option(side, price, qty)
    return stock_charges("US" if style == "SWING_US" else "IN", side, price, qty)
