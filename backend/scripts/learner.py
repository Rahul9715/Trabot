"""Learns, trade by trade, what tends to close in profit. Plain ridge regression in plain Python.

For each planned trade it predicts two things from what was known that evening: the result after costs in units of
the planned risk, and the chance of closing in profit. update() takes a trade's real result once it has closed, so
a prediction can only ever use trades that were over by then. scripts/session_replay.py trains and checks it.
"""
from __future__ import annotations

import math
from typing import Sequence

from app.stocks.strategies import STOCK_STRATEGIES as STRATEGIES, Bar, atr, rsi2, sma

NEWS = ("tone_WORLD", "tone_{m}", "business_tone_WORLD", "business_tone_{m}", "conflict_WORLD", "conflict_{m}",
        "business", "oil", "rates", "tariffs", "fear")
PRIOR = 200.0       # how many trades' worth of doubt it starts with
HIGHEST = 5.0       # a result above this many times the risk counts as this, so one lucky trade can't lead
SPREAD = 3.0        # inputs are cut off at this many standard deviations
STOCK = ((0.03, 0.015), (0.2, 0.2), (0.3, 0.4), (0.6, 0.35), (0.4, 0.7), (-0.06, 0.07), (0.06, 0.12), (0.65, 0.1))


def stock_inputs(bars: Sequence[Bar], breadth: float) -> list[float]:
    """The stock on the evening of the signal, roughly scaled to average 0 and spread 1."""
    last, usual = bars[-1], sum(b.volume for b in bars[-21:-1]) / 20
    raw = (atr(bars) / last.close, last.close / sma(bars, 200) - 1, bars[-6].close / bars[-132].close - 1,
           rsi2(bars) / 100, math.log(max(0.05, min(20, last.volume / usual))) if usual > 0 else 0.0,
           last.close / max(b.high for b in bars[-201:]) - 1, last.close / bars[-21].close - 1, breadth)
    return [_cut((x - middle) / spread) for x, (middle, spread) in zip(raw, STOCK)]


def news_inputs(market: str, today: dict | None, year: Sequence[dict]) -> list[float]:
    """The day's news against the year before it. All zero when there is no news or too little history."""
    names = [n.format(m=market) for n in NEWS]
    if not today or len(year) < 60:
        return [0.0] * len(names)
    out = []
    for n in names:
        past = [d[n] for d in year]
        mean = sum(past) / len(past)
        sd = math.sqrt(sum((x - mean) ** 2 for x in past) / len(past))
        out.append(_cut((today[n] - mean) / sd) if sd > 0 else 0.0)
    return out


def _cut(x: float) -> float:
    return max(-SPREAD, min(SPREAD, x))


class Learner:
    """State is plain JSON. The result and the chance share one matrix, as both use the same inputs."""

    def __init__(self, state: dict | None = None):
        self.s = state or {"trades": 0, "p": None, "result": None, "chance": None}

    @staticmethod
    def inputs(strategy: str, stock: Sequence[float], news: Sequence[float] = ()) -> list[float]:
        return [1.0, *(float(strategy == s) for s in STRATEGIES), *stock, *news]

    def predict(self, x: Sequence[float]) -> tuple[float, float]:
        """(result in units of planned risk, chance of closing in profit)."""
        if not self.s["trades"]:
            return 0.0, 0.0
        chance = sum(a * b for a, b in zip(self.s["chance"], x))
        return sum(a * b for a, b in zip(self.s["result"], x)), max(0.0, min(1.0, chance))

    def update(self, x: Sequence[float], result: float) -> None:
        """Learn from a closed trade: result is its profit or loss after costs, divided by its planned risk."""
        n, s = len(x), self.s
        if s["p"] is None:
            s.update(p=[[(1 / PRIOR if i == j else 0.0) for j in range(n)] for i in range(n)],
                     result=[0.0] * n, chance=[0.0] * n)
        px = [sum(row[j] * x[j] for j in range(n) if x[j]) for row in s["p"]]
        gain = 1 + sum(a * b for a, b in zip(x, px))
        k = [v / gain for v in px]
        for name, actual in (("result", min(result, HIGHEST)), ("chance", float(result > 0))):
            miss = actual - sum(a * b for a, b in zip(s[name], x))
            s[name] = [w + a * miss for w, a in zip(s[name], k)]
        for i, row in enumerate(s["p"]):
            for j in range(n):
                row[j] -= k[i] * px[j]
        s["trades"] += 1
