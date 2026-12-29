"""A plain Nifty 50 fund as a choice next to the stock strategies: bought and held for as long as it is chosen.

Its record is simply the fund's own monthly result, and each month counts as one trade. It ignores the filter for weak
markets, because holding through them is part of the idea. If its stop is hit, it isn't bought again that month.
India only, and paper only for now.
"""
from __future__ import annotations

from datetime import date
from typing import Callable, Sequence

from .strategies import FUND_STOP, STRATEGIES, Bar, Entry, atr

NAME = "NIFTY50"
SYMBOL = STRATEGIES[NAME].fund


def signal(bars: Sequence[Bar] | None, day: date) -> list[tuple[str, Entry]]:
    """Buy at the next open, unless it jumps more than 2%."""
    if not bars or bars[-1].day != day or len(bars) < 15:
        return []
    close = bars[-1].close
    return [(SYMBOL, Entry(NAME, day, close, atr(bars), FUND_STOP * close, close * 1.02, 0.0,
                           "Holds the whole Nifty 50 in one fund, for as long as the fund is Trabot's choice."))]


def record(bars: Sequence[Bar]) -> dict[str, list]:
    """Each month's result: [return, trades, wins, sum of gains, sum of losses], as in selector.Month."""
    last: dict[str, float] = {}
    for b in bars:
        last[b.day.isoformat()[:7]] = b.close
    months = sorted(last)
    return {m: month_row(last[m] / last[p] - 1) for p, m in zip(months, months[1:])}


def month_row(result: float) -> list:
    return [result, 1, int(result > 0), max(result, 0.0), min(result, 0.0)]


class FundTryout:
    """The same interface as tryouts.Tryout, for a fund that is always held. State is plain JSON."""

    def __init__(self, version: int, state: dict | None = None):
        self.s = state or {"version": version, "day": None, "held": {SYMBOL: {}}, "pending": [], "seen": None, "months": {}}

    @property
    def symbols(self) -> list[str]:
        return [SYMBOL]

    def step(self, day: date, bars: Callable[[str], Sequence[Bar] | None], signals=None) -> None:
        """Move on by one session. A session without a price isn't counted as followed, and the next price covers it."""
        if self.s["day"] and day.isoformat() <= self.s["day"]:
            return
        self.s["day"] = day.isoformat()
        x = bars(SYMBOL)
        if not x or x[-1].day != day or len(x) < 2:
            return
        # Both closes come from today's prices, so a split doesn't look like a loss.
        before = next((b.close for b in reversed(x) if b.day.isoformat() == self.s["seen"]), x[-2].close)
        m = self.s["months"].setdefault(day.isoformat()[:7], {"return": 0.0, "days": 0})
        m.update(zip(("return", "trades", "wins", "won", "lost"), month_row((1 + m["return"]) * x[-1].close / before - 1)))
        m["days"] += 1
        self.s["seen"] = day.isoformat()
