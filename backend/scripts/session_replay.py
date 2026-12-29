"""Replay real past sessions one at a time: plan trades, book the best or stay in cash, see what happened, learn.

    cd backend
    python -m scripts.news_history news.json 2013-04-01 2026-12-28
    python -m scripts.session_replay IN daily/ news.json

Each evening the learner sees prices up to that close and the news of the day before. A trade teaches it only once it
has closed. Sessions before STARTS are for learning, later ones for checking. docs/STRATEGY_SELECTION.md has the
rules, which were written before the first run, and the results.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
from collections import Counter, defaultdict
from datetime import date, timedelta
from multiprocessing import Pool
from typing import NamedTuple

from app.stocks import tryouts
from app.stocks.costs import order_charges
from app.stocks.markets import MARKETS
from app.stocks.sizing import size_position
from app.stocks.strategies import STOCK_STRATEGIES as STRATEGIES, TARGET_R, Entry, day_exit, should_exit, trailing_stop
from scripts.learner import Learner, news_inputs, stock_inputs
from scripts.scanner_backtest import STARTS
from scripts.selector_backtest import DESK, WINDOW, Past

FIRST = date(2013, 4, 2)    # the news starts the day before
LEARN_FROM = 20             # each strategy's best signals of a day that teach
PLANS = 3                   # each strategy's best signals of a day that may be booked
NEEDED = 0.1                # smallest predicted result worth a trade, in units of planned risk
ENOUGH = 200                # closed trades to learn from before the first booking


class Trade(NamedTuple):
    day: date               # the evening it was planned
    strategy: str
    symbol: str
    place: int              # among the strategy's signals that evening
    inputs: list
    result: float | None    # after costs, in units of planned risk. None: never bought
    closed: date | None


def outcome(past: Past, symbol: str, day: date, strategy: str, e: Entry) -> tuple[float | None, date | None]:
    """What really happened to a planned trade: bought at the next open, sold by its own stop or exit rule."""
    bars, where = past._bars(symbol)
    i, rules, slip = where[day] + 1, STRATEGIES[strategy], tryouts.SLIPPAGE_BPS / 1e4
    if i >= len(bars):
        return None, None
    price = bars[i].open * (1 + slip)
    size, risk = tryouts.SIZE[past.market]
    got = size_position(MARKETS[past.market], price, e.stop_distance, risk, 2 * size, size,
                        tryouts.MAX_COST_TO_RISK, tryouts.SLIPPAGE_BPS)
    if price > e.limit or got.reason:
        return None, None
    stop, high, leave, out = price - e.stop_distance, price, False, None
    for j in range(i, len(bars)):
        b = bars[j]
        if leave:
            out = b.open
        elif hit := day_exit(b, stop, price + TARGET_R * e.stop_distance, j == i):
            out = hit[0]
        if out:
            break
        seen = bars[max(0, j - WINDOW + 1):j + 1]
        stop, high = trailing_stop(seen, rules, stop, high)
        leave = bool(should_exit(seen, rules, bars[i].day))
    if not out:
        if (past.days[-1] - b.day).days <= tryouts.GONE_DAYS:
            return None, date.max  # still open when the prices end
        out = b.close  # delisted
    out *= 1 - slip
    net = (out - price) * got.qty - sum(order_charges(past.market, *x, got.qty) for x in (("BUY", price), ("SELL", out)))
    return net / (got.qty * e.stop_distance), b.day


def _one_stock(job: tuple[str, list]) -> list[Trade]:
    symbol, plans = job
    busy: dict[str, date] = {}
    out = []
    for day, strategy, place, e, breadth in sorted(plans, key=lambda x: (x[0], x[1])):
        if busy.get(strategy, date.min) > day:
            continue  # the strategy already holds it
        result, closed = outcome(_past, symbol, day, strategy, e)
        if closed:
            busy[strategy] = closed
        if closed != date.max:
            out.append(Trade(day, strategy, symbol, place, stock_inputs(_past.bars(symbol, day), breadth), result, closed))
    _past._bars.cache_clear()
    return out


def trades(past: Past) -> list[Trade]:
    global _past
    _past = past
    jobs = defaultdict(list)
    for day in past.days:
        for name in STRATEGIES if day >= FIRST else ():
            for place, (symbol, e) in enumerate(past.signals(day, name)[:LEARN_FROM]):
                jobs[symbol].append((day, name, place, e, past.breadth[day]))
    with Pool() as pool:
        return [t for part in pool.imap_unordered(_one_stock, jobs.items(), 4) for t in part]


def replay(market: str, days: list[date], found: list[Trade], news: dict) -> tuple[Learner, list, list]:
    """Returns the learner, every closed trade with its prediction, and what was booked on each session."""
    planned, closing = defaultdict(list), defaultdict(list)
    for t in found:
        planned[t.day].append(t)
    learner, predicted, booked, held = Learner(), [], [], []
    dates, year, k = sorted(news), [], 0
    for day in days:
        for x, result in closing.pop(day, []):
            learner.update(x, result)
        while k < len(dates) and dates[k] < day.isoformat():  # published by this evening
            year.append(news[dates[k]])
            k += 1
        year = year[-366:]
        fresh = k and dates[k - 1] >= (day - timedelta(days=5)).isoformat()
        inputs = news_inputs(market, year[-1] if fresh else None, year[:-1]) if news else []
        held, options = [c for c in held if c > day], []
        for t in planned[day]:
            x = learner.inputs(t.strategy, t.inputs, inputs)
            guess = learner.predict(x)
            if t.result is not None:
                closing[t.closed].append((x, t.result))
                predicted.append((t, guess))
            if t.place < PLANS and guess[0] >= NEEDED and learner.s["trades"] >= ENOUGH:
                options.append((guess[1], guess[0], t))
        best = max(options, key=lambda o: o[:2], default=None)
        booked.append((day, best[2] if best else None, len(held) < DESK[market][2]))
        if best and best[2].closed and booked[-1][2]:
            held.append(best[2].closed)
    return learner, predicted, booked


def lead(rows: list[tuple[date, float]]) -> float:
    """The average in standard errors, from monthly averages, because trades of the same weeks move together."""
    months = defaultdict(list)
    for day, r in rows:
        months[day.isoformat()[:7]].append(r)
    x = [statistics.mean(v) for v in months.values()]
    return statistics.mean(x) / statistics.stdev(x) * math.sqrt(len(x)) if len(x) > 2 else math.nan


def line(rows: list[tuple[date, float]]) -> str:
    if not rows:
        return "no trades"
    x = [r for _, r in rows]
    wins, losses = [r for r in x if r > 0], [r for r in x if r <= 0]
    return (f"{len(x)} trades, {len(wins) / len(x):.0%} in profit, average win {statistics.mean(wins or [0]):+.2f}, average "
            f"loss {statistics.mean(losses or [0]):+.2f}, average {statistics.mean(x):+.3f}, total {sum(x):+.1f}, {lead(rows):.1f} standard errors")


def report(market: str, result: tuple) -> None:
    learner, predicted, booked = result
    print(f"learned from {learner.s['trades']:,} closed trades")
    for name, inside in (("LEARNING", lambda d: d < STARTS[market]), ("CHECKING", lambda d: d >= STARTS[market])):
        sessions = [b for b in booked if inside(b[0])]
        rows = sorted(((g, t) for t, g in predicted if inside(t.day)), key=lambda x: x[0][0])
        tenth = len(rows) // 10
        print(f"{name}: {len(sessions)} sessions, {sessions[0][0]} to {sessions[-1][0]}; "
              f"cash on {sum(t is None for _, t, _ in sessions)}")
        print("  every plan:            ", line([(t.day, t.result) for _, t in rows]))
        print("  best-looking tenth:    ", line([(t.day, t.result) for _, t in rows[-tenth:]]))
        print("  one booking a session: ", line([(d, t.result) for d, t, _ in sessions if t and t.closed]))
        print("  bookings that fit desk:", line([(d, t.result) for d, t, free in sessions if t and t.closed and free]))
        print("  booked:", dict(Counter(t.strategy for _, t, _ in sessions if t)))
        rows.sort(key=lambda x: x[0][1])
        print("  chance predicted, then real:", ", ".join(
            f"{statistics.mean(g[1] for g, _ in part):.0%} {statistics.mean(t.result > 0 for _, t in part):.0%}"
            for part in (rows[i * 2 * tenth:(i + 1) * 2 * tenth] for i in range(5))))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("market", choices=sorted(MARKETS))
    ap.add_argument("folder")
    ap.add_argument("news")
    a = ap.parse_args()
    past = Past(a.market, a.folder)
    found, days = trades(past), [d for d in past.days if d >= FIRST]
    for name in STRATEGIES:
        for label, inside in (("learning", lambda d: d < STARTS[a.market]), ("checking", lambda d: d >= STARTS[a.market])):
            print(f"{name}, {label}:", line([(t.day, t.result) for t in found if t.strategy == name and t.closed and inside(t.day)]))
    with open(a.news) as f:
        news = json.load(f)
    for title, use in (("WITH NEWS", news), ("WITHOUT NEWS", {})):
        print(f"\n{a.market} {title}")
        report(a.market, replay(a.market, days, found, use))


if __name__ == "__main__":
    main()
