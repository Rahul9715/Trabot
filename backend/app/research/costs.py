"""Indian equity transaction cost model (NSE, discount-broker pricing).

Rates are taken from Upstox's published charges page, read on 2026-12-17
(https://upstox.com/brokerage-charges/). They change over time: the schedule
records the date it was checked, and every rate is a field so a newer schedule
can be passed in without editing code.

What is modelled per executed order:
  * brokerage (flat or percentage cap, per order)
  * STT (securities transaction tax)
  * exchange transaction charges (NSE)
  * SEBI turnover fee
  * stamp duty (buy side only)
  * IPFT (investor protection fund trust) charge
  * GST at 18% on brokerage + exchange charges + SEBI fee + IPFT
  * DP charge (delivery sells only)
  * slippage: an explicit, configurable price penalty per side

What is NOT modelled here: income tax. Intraday equity profit is speculative
business income and delivery gains are capital gains; both depend on the
person's slab and the whole year's P&L, so tax is applied as a separate,
configurable haircut on yearly net profit in the report, not per trade.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

CRORE = 10_000_000.0


class Product(str, Enum):
    INTRADAY = "intraday"  # MIS, squared off the same day
    DELIVERY = "delivery"  # CNC


@dataclass(frozen=True)
class ChargeSchedule:
    """Statutory and broker rates. Percentages are fractions (0.001 == 0.1%)."""

    source: str
    checked_on: str
    product: Product
    brokerage_flat: float  # rupees per executed order
    brokerage_pct: float | None  # if set, brokerage = min(flat, pct * value)
    stt_buy_pct: float
    stt_sell_pct: float
    exchange_txn_pct: float  # both sides
    sebi_per_crore: float  # both sides
    stamp_buy_pct: float
    ipft_per_crore: float
    gst_pct: float
    dp_charge_per_sell: float = 0.0  # delivery sells only, GST applied on top


UPSTOX_INTRADAY_EQ = ChargeSchedule(
    source="https://upstox.com/brokerage-charges/",
    checked_on="2026-12-17",
    product=Product.INTRADAY,
    brokerage_flat=20.0,
    brokerage_pct=0.001,
    stt_buy_pct=0.0,
    stt_sell_pct=0.00025,
    exchange_txn_pct=0.0000307,  # NSE, from 2026-03-01
    sebi_per_crore=10.0,
    stamp_buy_pct=0.00003,
    ipft_per_crore=0.01,
    gst_pct=0.18,
)

UPSTOX_DELIVERY_EQ = ChargeSchedule(
    source="https://upstox.com/brokerage-charges/",
    checked_on="2026-12-17",
    product=Product.DELIVERY,
    brokerage_flat=20.0,
    brokerage_pct=None,
    stt_buy_pct=0.001,
    stt_sell_pct=0.001,
    exchange_txn_pct=0.0000307,
    sebi_per_crore=10.0,
    stamp_buy_pct=0.00015,
    ipft_per_crore=0.01,
    gst_pct=0.18,
    dp_charge_per_sell=20.0,
)


@dataclass(frozen=True)
class SlippageModel:
    """Price penalty applied to every fill, against the trader.

    penalty per share = max(ticks * tick_size, bps / 10_000 * price).
    Backtests use bar prices, which already ignore the bid/ask spread, so a
    non-zero value is the honest default.
    """

    bps: float = 2.0
    min_ticks: float = 1.0
    tick_size: float = 0.05

    def per_share(self, price: float) -> float:
        return max(self.min_ticks * self.tick_size, self.bps / 10_000.0 * price)


@dataclass(frozen=True)
class ChargeBreakdown:
    brokerage: float = 0.0
    stt: float = 0.0
    exchange: float = 0.0
    sebi: float = 0.0
    stamp: float = 0.0
    ipft: float = 0.0
    dp: float = 0.0
    gst: float = 0.0

    @property
    def total(self) -> float:
        return (self.brokerage + self.stt + self.exchange + self.sebi + self.stamp
                + self.ipft + self.dp + self.gst)

    def __add__(self, other: "ChargeBreakdown") -> "ChargeBreakdown":
        return ChargeBreakdown(**{k: getattr(self, k) + getattr(other, k)
                                  for k in self.__dataclass_fields__})


def order_charges(schedule: ChargeSchedule, side: str, price: float, quantity: int) -> ChargeBreakdown:
    """Charges for one executed order. side is 'BUY' or 'SELL'."""
    if quantity <= 0 or price <= 0:
        return ChargeBreakdown()
    side = side.upper()
    if side not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")
    value = price * quantity
    if schedule.brokerage_pct is None:
        brokerage = schedule.brokerage_flat
    else:
        brokerage = min(schedule.brokerage_flat, schedule.brokerage_pct * value)
    stt = value * (schedule.stt_buy_pct if side == "BUY" else schedule.stt_sell_pct)
    exchange = value * schedule.exchange_txn_pct
    sebi = value * schedule.sebi_per_crore / CRORE
    stamp = value * schedule.stamp_buy_pct if side == "BUY" else 0.0
    ipft = value * schedule.ipft_per_crore / CRORE
    dp = schedule.dp_charge_per_sell if side == "SELL" else 0.0
    gst = schedule.gst_pct * (brokerage + exchange + sebi + ipft + dp)
    return ChargeBreakdown(brokerage, stt, exchange, sebi, stamp, ipft, dp, gst)


@dataclass(frozen=True)
class CostModel:
    schedule: ChargeSchedule = UPSTOX_INTRADAY_EQ
    slippage: SlippageModel = field(default_factory=SlippageModel)

    def round_trip(self, side: str, entry: float, exit: float, quantity: int) -> dict:
        """Net result of an entry + exit pair, with slippage applied to both fills.

        side is the entry side: 'BUY' for a long, 'SELL' for a short.
        Returns gross (at signal prices), slippage cost, charges and net, in rupees.
        """
        side = side.upper()
        direction = 1 if side == "BUY" else -1
        if side == "SELL" and self.schedule.product is Product.DELIVERY:
            raise ValueError("Equity delivery cannot be shorted.")
        entry_fill = entry + direction * self.slippage.per_share(entry)
        exit_fill = exit - direction * self.slippage.per_share(exit)
        exit_side = "SELL" if side == "BUY" else "BUY"
        charges = (order_charges(self.schedule, side, entry_fill, quantity)
                   + order_charges(self.schedule, exit_side, exit_fill, quantity))
        gross = (exit - entry) * direction * quantity
        after_slip = (exit_fill - entry_fill) * direction * quantity
        return {
            "gross": gross,
            "slippage": gross - after_slip,
            "charges": charges.total,
            "breakdown": charges,
            "net": after_slip - charges.total,
            "entry_fill": entry_fill,
            "exit_fill": exit_fill,
        }

    def breakeven_move_pct(self, price: float, quantity: int) -> float:
        """Price move (as a fraction of price) a long needs just to cover all costs."""
        rt = self.round_trip("BUY", price, price, quantity)
        return -rt["net"] / (price * quantity)
