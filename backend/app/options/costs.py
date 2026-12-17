"""Indian F&O (NSE options) transaction costs, per executed order.

Rates are from the Upstox brokerage-charges page (https://upstox.com/brokerage-charges/),
checked on 2026-12-17. Statutory rates change: re-check them and update
``CURRENT_RATES`` (with its ``checked_on`` date) when the exchange, SEBI or the
Budget revises them.

- Brokerage: flat Rs 20 per executed order.
- STT: 0.15% of premium on the sell side (from 1 Apr 2026; it was 0.1% before).
  STT on exercised options (0.15% of the settlement value) is NOT included:
  every strategy here plans to square off before expiry.
- Exchange transaction charge (NSE): 0.03553% of premium (from 1 Mar 2026).
- IPFT: Rs 0.50 per lakh of premium (Upstox lists this; it may already be
  folded into the transaction charge, so including it is slightly conservative).
- SEBI turnover fee: Rs 10 per crore.
- Stamp duty: 0.003% of premium on the buy side.
- GST: 18% on brokerage + transaction charge + IPFT + SEBI fee.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict


@dataclass(frozen=True)
class FnoOptionRates:
    brokerage_per_order: float = 20.0
    stt_sell_pct: float = 0.15
    exchange_txn_pct: float = 0.03553
    ipft_pct: float = 0.0005          # Rs 0.50 per lakh
    sebi_fee_pct: float = 0.000001 * 100  # Rs 10 per crore, as a percent
    stamp_buy_pct: float = 0.003
    gst_pct: float = 18.0
    source: str = "https://upstox.com/brokerage-charges/"
    checked_on: str = "2026-12-17"


CURRENT_RATES = FnoOptionRates()


def order_charges(premium: float, quantity: int, side: str,
                  rates: FnoOptionRates = CURRENT_RATES) -> dict:
    """Charges for one executed option order (one leg, one direction)."""
    if premium < 0 or quantity <= 0:
        raise ValueError("premium must be >= 0 and quantity > 0")
    side = side.upper()
    if side not in ("BUY", "SELL"):
        raise ValueError("side must be BUY or SELL")
    turnover = premium * quantity
    brokerage = rates.brokerage_per_order
    stt = turnover * rates.stt_sell_pct / 100 if side == "SELL" else 0.0
    txn = turnover * rates.exchange_txn_pct / 100
    ipft = turnover * rates.ipft_pct / 100
    sebi = turnover * rates.sebi_fee_pct / 100
    stamp = turnover * rates.stamp_buy_pct / 100 if side == "BUY" else 0.0
    gst = (brokerage + txn + ipft + sebi) * rates.gst_pct / 100
    total = brokerage + stt + txn + ipft + sebi + stamp + gst
    return {
        "turnover": round(turnover, 2), "brokerage": round(brokerage, 2),
        "stt": round(stt, 2), "exchange_txn": round(txn, 2), "ipft": round(ipft, 4),
        "sebi_fee": round(sebi, 4), "stamp_duty": round(stamp, 2), "gst": round(gst, 2),
        "total": round(total, 2),
    }


def strategy_costs(legs: list[dict], rates: FnoOptionRates = CURRENT_RATES) -> dict:
    """Entry costs plus an estimated exit (square-off) at the same premiums.

    Each leg needs ``side`` (BUY/SELL at entry), ``premium`` and ``quantity``.
    The exit estimate reverses every leg at its entry premium. Real exit
    premiums differ, but brokerage (the largest part) is fixed per order.
    """
    entry = [order_charges(l["premium"], l["quantity"], l["side"], rates) for l in legs]
    exit_ = [order_charges(l["premium"], l["quantity"],
                           "SELL" if l["side"].upper() == "BUY" else "BUY", rates) for l in legs]

    def _sum(items):
        keys = ("brokerage", "stt", "exchange_txn", "ipft", "sebi_fee", "stamp_duty", "gst", "total")
        return {k: round(sum(i[k] for i in items), 2) for k in keys}

    entry_sum, exit_sum = _sum(entry), _sum(exit_)
    return {
        "entry": entry_sum,
        "exit_estimate": exit_sum,
        "round_trip_total": round(entry_sum["total"] + exit_sum["total"], 2),
        "orders": len(legs) * 2,
        "assumptions": ("Exit estimated by reversing every leg at its entry premium. "
                        "Excludes STT on exercise (positions are squared off before expiry) "
                        "and slippage beyond the bid/ask used for pricing."),
        "rates": asdict(rates),
    }
