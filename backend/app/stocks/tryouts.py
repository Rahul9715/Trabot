"""A pretend account that follows one strategy every day, so there is a fair record to choose by.

A desk that holds one or two positions says little about its strategy, because one lucky trade decides
the result. A try-out holds up to ten positions of a fixed size, and runs whether or not its strategy
was chosen. It uses the desk's own signals, sizing and charges, on daily bars: buy at the next open,
stops and targets during the day, trailing stops and exits at the close.

scripts/selector_backtest.py runs this same class on past prices.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Callable, Mapping, Sequence

from . import fund
from .costs import order_charges
from .markets import MARKETS, Market
from .selector import Month
from .sizing import size_position
from .strategies import STRATEGIES, TARGET_R, Bar, Entry, day_exit, should_exit, trailing_stop

SLOTS = 10
SIZE = {"IN": (12_500.0, 500.0), "US": (263.0, 10.5)}  # largest position and planned loss, in local currency
SLIPPAGE_BPS = 5.0
MAX_COST_TO_RISK = 0.25
GONE_DAYS = 20      # calendar days without a price before a stock counts as delisted
MISSED_DAYS = 4     # a month with more unfollowed sessions than this is left out of the record
VERSION = 3         # of the saved state
ADJUSTED = 0.02     # yesterday's close changed by this much in the data: a split or bonus


class Tryout:
    """State is plain JSON, so it can be saved between days."""

    def __init__(self, market: str, strategy: str, state: dict | None = None):
        self.market, self.strategy = market, STRATEGIES[strategy]
        self.s = state or {"version": VERSION, "day": None, "held": {}, "pending": [], "realised": 0.0, "value": 0.0, "months": {}}

    @property
    def symbols(self) -> list[str]:
        return [*self.s["held"], *(e["symbol"] for e in self.s["pending"])]

    def _sell(self, symbol: str, price: float, month: str) -> None:
        p = self.s["held"].pop(symbol)
        fill = price * (1 - SLIPPAGE_BPS / 1e4)
        fee = order_charges(self.market, "SELL", fill, p["qty"])
        net = (fill - p["entry"]) * p["qty"] - fee - p["fee"]
        self.s["realised"] += net
        m = self._month(month)
        m["trades"] += 1
        m["wins"] += net > 0
        m["won" if net > 0 else "lost"] += net / (p["entry"] * p["qty"])

    def _month(self, month: str) -> dict:
        return self.s["months"].setdefault(month, {"return": 0.0, "trades": 0, "wins": 0, "won": 0.0, "lost": 0.0,
                                                 "days": 0})

    def step(self, day: date, bars: Callable[[str], Sequence[Bar] | None], signals: Sequence[tuple[str, Entry]] | None) -> None:
        """Move on by one session. bars(symbol) ends on that day, or is None when there is no price.

        signals is None when the day's signals are unknown. Exits still run, but the day doesn't count as followed.
        """
        if self.s["day"] and day.isoformat() <= self.s["day"]:
            return
        size, risk = SIZE[self.market]
        month, held = day.isoformat()[:7], self.s["held"]
        today = {s: b for s in dict.fromkeys(self.symbols) if (b := bars(s)) and b[-1].day == day}
        for s, p in held.items():
            # Prices are re-read every day, so a split changes the past ones too.
            if s in today and len(today[s]) > 1 and today[s][-2].day.isoformat() == p["seen"] \
                    and abs((r := today[s][-2].close / p["mark"]) - 1) > ADJUSTED:
                p["qty"] /= r
                for k in ("entry", "stop", "target", "high", "mark"):
                    p[k] *= r
        for s in [s for s in held if held[s]["leave"] and s in today]:
            self._sell(s, today[s][-1].open, month)
        for e in self.s["pending"]:
            s = e["symbol"]
            if len(held) >= SLOTS:
                break
            price = today[s][-1].open * (1 + SLIPPAGE_BPS / 1e4) if s in today and s not in held else None
            if not price or price > e["limit"]:
                continue
            got = size_position(MARKETS[self.market], price, e["stop_distance"], risk, 2 * size, size,
                                MAX_COST_TO_RISK, SLIPPAGE_BPS)
            if not got.reason:
                held[s] = {"qty": got.qty, "entry": price, "fee": order_charges(self.market, "BUY", price, got.qty),
                           "stop": price - e["stop_distance"],
                           "target": price + TARGET_R * e["stop_distance"], "high": price, "mark": price, "leave": False,
                           "opened": day.isoformat(), "seen": day.isoformat()}
        for s in list(held):
            p = held[s]
            if s not in today:
                if (day - date.fromisoformat(p["seen"])).days > GONE_DAYS:
                    self._sell(s, p["mark"], month)
                continue
            b = today[s][-1]
            if out := day_exit(b, p["stop"], p["target"], p["opened"] == day.isoformat()):
                self._sell(s, out[0], month)
                continue
            p["mark"], p["seen"] = b.close, day.isoformat()
            p["stop"], p["high"] = trailing_stop(today[s], self.strategy, p["stop"], p["high"])
            p["leave"] = bool(should_exit(today[s], self.strategy, date.fromisoformat(p["opened"])))
        self.s["pending"] = [{"symbol": s, "limit": e.limit, "stop_distance": e.stop_distance}
                             for s, e in [x for x in signals or [] if x[0] not in held][:2 * SLOTS]]
        value = self.s["realised"] + sum((p["mark"] - p["entry"]) * p["qty"] - p["fee"] for p in held.values())
        self._month(month)["return"] += (value - self.s["value"]) / (SLOTS * size)
        self._month(month)["days"] += signals is not None
        self.s["value"], self.s["day"] = value, day.isoformat()


def record(market: str, shipped: Mapping, strategy: str, state: dict | None) -> dict[str, Month]:
    """The months on record: the shipped record from past prices, then this server's own months.

    A month that wasn't followed almost every day is left out. Its result would be missing trades.
    """
    through = shipped.get("through", "")
    out = {m: Month(*x) for m, x in shipped.get("strategies", {}).get(strategy, {}).items()}
    own = (state or {}).get("months") or {}
    for month in sorted({*own, through[:7]} - {""}):
        x = own.get(month, {"days": 0})
        mine = Month(*(x.get(k, 0) for k in ("return", "trades", "wins", "won", "lost")))
        out[month] = Month(*map(sum, zip(out.get(month, Month(0.0)), mine)))  # the shipped record's last month is in both
        if strategy == fund.NAME:
            out[month] = Month(*fund.month_row(out[month].result))
        if sessions_after(MARKETS[market], month, through) - x["days"] > MISSED_DAYS:
            del out[month]
    return out


def sessions_after(market: Market, month: str, through: str) -> int:
    """How many sessions of a month come after a date."""
    day, n = max(date.fromisoformat(month + "-01"), market.covered_from), 0
    while day.isoformat()[:7] == month and day <= market.covered_to:
        n += day.isoformat() > through and market.is_session(day)
        day += timedelta(days=1)
    return n
