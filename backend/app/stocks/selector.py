"""Chooses a strategy for each market from its after-cost record, or cash when none is good enough.

The rule was fixed before it was tested, and is deliberately strict. On past prices, picking whatever
did well recently was no better than not picking (docs/STRATEGY_SELECTION.md), so cash is the default
and a strategy has to earn its place. It only ever decides which entry signals are used. It can't
switch a market to real money, change a limit or touch an open position.
"""
from __future__ import annotations

import json
import math
import statistics
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import Mapping

from .strategies import STRATEGIES

MONTHS = 36                             # length of the record that counts
MAX_MISSING = 3                         # months the server may have missed
MIN_TRADES = 20
MIN_T = 1.0                             # average lead over cash, in standard errors
CASH = {"IN": 0.06, "US": 0.03}         # what safe deposits pay a year, roughly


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


@lru_cache(1)
def shipped() -> dict:
    """The try-outs' results on past prices, written by scripts/selector_backtest.py."""
    return json.loads(Path(__file__).with_name("tryout_record.json").read_text())


def months_before(month: str, n: int) -> list[str]:
    """The n calendar months that end just before this one, oldest first."""
    y, m = map(int, month.split("-"))
    k = y * 12 + m - 1
    return [f"{i // 12}-{i % 12 + 1:02d}" for i in range(k - n, k)]


def judge(market: str, strategy: str, record: Mapping[str, tuple[float, int]], month: str) -> Verdict:
    """How a strategy did in the months before `month`. Nothing from that month or later is read."""
    label, cash = STRATEGIES[strategy].label, CASH[market] / 12
    rows = [record[m] for m in months_before(month, MONTHS) if m in record]
    total, trades = sum(r for r, _ in rows), sum(n for _, n in rows)
    known = dict(strategy=strategy, months=len(rows), trades=trades, total=total if rows else None, cash=cash * len(rows))
    if len(rows) < MONTHS - MAX_MISSING:
        return Verdict(**known, good=False, t=None, why=f"{label}: only {len(rows)} of the last {MONTHS} months are on record")
    lead = [r - cash for r, _ in rows]
    spread = statistics.stdev(lead)
    t = statistics.mean(lead) / spread * math.sqrt(len(rows)) if spread else 0.0
    result = f"{label}: {total:+.0%} after costs over {len(rows)} months, against {cash * len(rows):+.0%} for cash"
    if trades < MIN_TRADES:
        return Verdict(**known, good=False, t=t, why=f"{result}, but from only {trades} trades")
    if t >= MIN_T:
        return Verdict(**known, good=True, t=t, why=f"{result}. That is a clear enough lead")
    return Verdict(**known, good=False, t=t, why=f"{result}. " + (
        "That is not better than cash" if t <= 0 else "The lead is too small to tell from luck"))


def choose(market: str, records: Mapping[str, Mapping[str, tuple[float, int]]], month: str) -> dict:
    """The choice for a month. "strategy" is None for cash."""
    verdicts = [judge(market, s, r, month) for s, r in records.items()]
    best = max((v for v in verdicts if v.good), key=lambda v: v.t, default=None)
    return {"month": month, "strategy": best.strategy if best else None, "verdicts": [asdict(v) for v in verdicts]}
