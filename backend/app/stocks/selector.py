"""Chooses strategies for each market from their after-cost records, or cash when none is good enough.

The rule was fixed before it was tested, and is deliberately strict. On past prices, picking whatever
did well recently was no better than not picking (docs/STRATEGY_SELECTION.md), so cash is the default
and a strategy has to earn its place. It only ever decides which entry signals are used. It can't
switch a market to real money or change a limit. It doesn't touch open positions either, except that the
Nifty 50 fund (fund.py) is sold when it is no longer chosen.
"""
from __future__ import annotations

import json
import math
import statistics
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from statistics import NormalDist
from typing import Mapping, NamedTuple

from .strategies import STRATEGIES

MONTHS = 36                             # length of the record that counts
MAX_MISSING = 3                         # months the server may have missed
MIN_TRADES = 20
MIN_T = 1.0                             # average lead over cash in standard errors, when choosing between two
CASH = {"IN": 0.06, "US": 0.03}         # what safe deposits pay a year, roughly


class Month(NamedTuple):
    result: float           # change in value, as a share of the try-out's money
    trades: int = 0         # closed
    wins: int = 0           # closed in profit after costs
    won: float = 0.0        # sum of the winners' returns, each as a share of the money in that trade
    lost: float = 0.0       # the same for the losers, negative


@dataclass(frozen=True)
class Verdict:
    strategy: str
    good: bool
    months: int
    trades: int
    total: float | None     # sum of the monthly returns
    cash: float             # what cash would have made
    t: float | None
    why: str
    chance: float | None = None     # share of closed trades that made money after costs
    average_win: float | None = None
    average_loss: float | None = None
    fall: float | None = None       # largest fall of the try-out from a peak


def lead_needed(strategies: int) -> float:
    """The more strategies there are, the more often one looks good by luck. This keeps that chance the same."""
    normal = NormalDist()
    return max(MIN_T, normal.inv_cdf(normal.cdf(MIN_T) ** (2 / max(strategies, 1))))


@lru_cache(1)
def shipped() -> dict:
    """The try-outs' results on past prices, written by scripts/selector_backtest.py."""
    return json.loads(Path(__file__).with_name("tryout_record.json").read_text())


def months_before(month: str, n: int) -> list[str]:
    """The n calendar months that end just before this one, oldest first."""
    y, m = map(int, month.split("-"))
    k = y * 12 + m - 1
    return [f"{i // 12}-{i % 12 + 1:02d}" for i in range(k - n, k)]


def judge(market: str, strategy: str, record: Mapping[str, Month], month: str, needed: float = MIN_T) -> Verdict:
    """How a strategy did in the months before `month`. Nothing from that month or later is read."""
    label, cash = STRATEGIES[strategy].label, CASH[market] / 12
    rows = [record[m] for m in months_before(month, MONTHS) if m in record]
    total, trades, wins = sum(m.result for m in rows), sum(m.trades for m in rows), sum(m.wins for m in rows)
    value = peak = fall = 0.0
    for m in rows:
        value += m.result
        peak = max(peak, value)
        fall = max(fall, peak - value)
    known = dict(strategy=strategy, months=len(rows), trades=trades, total=total if rows else None, cash=cash * len(rows),
                 chance=wins / trades if trades else None, average_win=sum(m.won for m in rows) / wins if wins else None,
                 average_loss=sum(m.lost for m in rows) / (trades - wins) if trades > wins else None,
                 fall=fall if rows else None)
    if len(rows) < MONTHS - MAX_MISSING:
        return Verdict(**known, good=False, t=None, why=f"{label}: only {len(rows)} of the last {MONTHS} months are on record")
    lead = [m.result - cash for m in rows]
    spread = statistics.stdev(lead)
    t = statistics.mean(lead) / spread * math.sqrt(len(rows)) if spread else 0.0
    result = f"{label}: {total:+.0%}{"" if STRATEGIES[strategy].fund else " after costs"} over {len(rows)} months, against {cash * len(rows):+.0%} for cash"
    if trades < MIN_TRADES:
        return Verdict(**known, good=False, t=t, why=f"{result}, but from only {trades} trades")
    if t >= needed:
        return Verdict(**known, good=True, t=t, why=f"{result}. That is a clear enough lead")
    return Verdict(**known, good=False, t=t, why=f"{result}. " + (
        "That is not better than cash" if t <= 0 else "The lead is too small to tell from luck"))


def rank(verdicts: list[Verdict]) -> list[str]:
    """The strategies that qualify, best first: a high chance of closing in profit and a small worst fall.

    Each gets a place for both, and the lowest sum wins. A strategy that often wins can still lose money overall,
    so only strategies that clearly beat cash are ranked at all.
    """
    good = [v for v in verdicts if v.good]
    def place(v: Verdict) -> int:
        return sum(o.chance > v.chance for o in good) + sum(o.fall < v.fall for o in good)
    return [v.strategy for v in sorted(good, key=lambda v: (place(v), -v.t))]


def choose(market: str, records: Mapping[str, Mapping[str, Month]], month: str) -> dict:
    """The choice for a month: "order" has the strategies to trade, best first. "strategy" is the first, or None for cash."""
    needed = lead_needed(len(records))
    verdicts = [judge(market, s, r, month, needed) for s, r in records.items()]
    order = rank(verdicts)
    return {"month": month, "strategy": order[0] if order else None, "order": order,
            "verdicts": [asdict(v) for v in verdicts]}
