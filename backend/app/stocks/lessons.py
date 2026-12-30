"""What Trabot changes in its own choices after seeing how potential trades turned out.

There is a short, fixed list of things it may learn, so it can't go looking for patterns until one fits by luck.
A lesson has to pass twice: once to be noticed, and once more on trades found only after that. The second test is
made a single time, when there are enough new trades. A lesson in use is tested again and again, and dropped when
the later trades no longer agree. The rule was fixed before it was tried on past prices (docs/SKIPPED_TRADES.md).

A lesson can skip a kind of trade, or allow a strategy to trade on paper while most stocks are in a downtrend. It
can't change a limit, a stop, the choice between a strategy and cash, or anything about real money except to skip.
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Mapping, NamedTuple

from .strategies import STOCK_STRATEGIES, STRATEGIES

ENOUGH = 30             # trades with the trait, and without it
WEEKS = 12              # different weeks the trades were found in. Trades of one week move together
PASS = 2.0              # standard errors
HIGHEST = 5.0           # a result above this many times the risk counts as this, so one lucky trade can't decide
WEAK = "WEAK"
TRAITS = {              # name -> (what it says, test on a trade's traits)
    "JUMPY": ("stocks that move more than 4% on a usual day", lambda t: t["swing"] > 0.04),
    "STRETCHED": ("stocks more than 40% above their 200-day average", lambda t: t["above"] > 0.40),
    "NARROW": ("evenings when fewer than 60% of stocks are in an uptrend", lambda t: t["breadth"] < 0.60),
    "LOWER": ("signals outside the strategy's five best that evening", lambda t: t["place"] > 5),
    "SHORT": ("trades that bet on a fall", lambda t: t["short"]),
    "LATE": ("trades found after noon", lambda t: t["late"]),
}
RECORD = Path(__file__).with_name("lessons_record.json")
KEYS = [f"{s}:{x}" for s in STOCK_STRATEGIES for x in ("JUMPY", "STRETCHED", "NARROW", "LOWER", WEAK)]
# The Scanner's ways of trading, on paper only. An option trade is only followed when it is taken.
SCANNER_KEYS = ["INTRADAY:JUMPY", "INTRADAY:SHORT", "SWING:JUMPY", "SWING:STRETCHED", "SWING_US:JUMPY", "SWING_US:STRETCHED",
                "MONTHLY:JUMPY", "MONTHLY:STRETCHED", "OPTIONS:SHORT", "OPTION_DAY:SHORT", "OPTION_DAY:LATE"]


class Seen(NamedTuple):
    """A potential trade that was followed, whether or not it was taken."""
    strategy: str
    day: date               # of the signal
    result: float           # after costs, in units of the planned loss
    weak: bool              # found while most stocks were in a downtrend
    traits: Mapping


@lru_cache(1)
def shipped() -> dict:
    """What the same two tests gave on past prices, for each market: {"through": day, "lessons": state}."""
    return json.loads(RECORD.read_text())


def describe(key: str, label: str = "") -> str:
    """label: the name of a way of trading that isn't one of the Stocks tab's strategies."""
    name, trait = key.split(":")
    label = label or STRATEGIES[name].label
    if trait == WEAK:
        return f"{label}: trade on paper even when most stocks are in a downtrend"
    return f"{label}: skip {TRAITS[trait][0]}"


def _clustered(rows: Iterable[tuple[date, float]]) -> float:
    """Standard error of a sum of deviations, treating trades found in the same week as one."""
    weeks = defaultdict(float)
    for day, x in rows:
        weeks[day.isocalendar()[:2]] += x
    n = len(weeks)
    return math.sqrt(sum(x * x for x in weeks.values()) * n / (n - 1)) if n > 1 else 0.0


def test(key: str, trades: Iterable[Seen]) -> dict:
    """How the trades a lesson is about compare with the others. "t" is how clearly they speak for the lesson."""
    name, trait = key.split(":")
    mine = [x for x in trades if x.strategy == name]
    if trait == WEAK:
        a, b = [x for x in mine if x.weak], []
    else:
        mine = [x for x in mine if not x.weak]
        has = TRAITS[trait][1]
        a, b = [x for x in mine if has(x.traits)], [x for x in mine if not has(x.traits)]
    average = [sum(x.result for x in g) / len(g) if g else None for g in (a, b)]
    out = {"trades": len(a), "others": len(b), "average": average[0], "other_average": average[1], "weeks": len({x.day.isocalendar()[:2] for x in a}), "t": None}
    out["enough"] = len(a) >= ENOUGH and out["weeks"] >= WEEKS and (trait == WEAK or len(b) >= ENOUGH)
    if out["enough"]:
        cut = [[(x.day, min(x.result, HIGHEST)) for x in g] for g in (a, b)]
        mean = [sum(y for _, y in g) / len(g) if g else 0.0 for g in cut]
        error = _clustered([(day, (y - m) / len(g) * sign) for g, m, sign in zip(cut, mean, (1, -1)) for day, y in g])
        gap = mean[0] if trait == WEAK else mean[1] - mean[0]
        out["t"] = gap / error if error else 0.0
    out["passed"] = bool(out["enough"] and out["t"] >= PASS and (trait == WEAK or out["average"] < 0))
    return out


def learn(state: Mapping[str, dict], trades: Iterable[Seen], today: date, keys: Iterable[str] = KEYS) -> tuple[dict[str, dict], list[dict]]:
    """The new state, and what changed. Each lesson only reads trades found after its last decision."""
    trades, new, changes = list(trades), dict(state), []
    for key in keys:
        old = state.get(key, {"status": "OPEN", "since": None})
        since = date.fromisoformat(old["since"]) if old["since"] else date.min
        found = test(key, [x for x in trades if x.day > since])
        if not found["enough"]:
            continue
        if old["status"] == "OPEN":
            status = "NOTICED" if found["passed"] else None
        elif old["status"] == "NOTICED":
            status = "USED" if found["passed"] else "OPEN"
        else:
            status = "USED" if found["t"] > 0 else "OPEN"
        if status is None:
            continue
        new[key] = {"status": status, "since": today.isoformat(), "evidence": found}
        if status != old["status"]:
            changes.append({"lesson": key, "from": old["status"], "to": status, "day": today.isoformat(), "evidence": found})
    return new, changes


def skipped_by(state: Mapping[str, dict], strategy: str, traits: Mapping) -> str | None:
    """The lesson in use that says to skip this trade."""
    return next((k for x, (_, has) in TRAITS.items()
                 if state.get(k := f"{strategy}:{x}", {}).get("status") == "USED" and has(traits)), None)


def trades_when_weak(state: Mapping[str, dict], strategy: str) -> bool:
    return state.get(f"{strategy}:{WEAK}", {}).get("status") == "USED"
