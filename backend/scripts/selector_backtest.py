"""Test the automatic strategy choice on past prices, and write the record it starts from.

    cd backend
    python -m scripts.selector_backtest IN daily/ niftybees.csv
    python -m scripts.selector_backtest US daily/ spy.csv --write    # updates app/stocks/tryout_record.json

daily/ holds one SYMBOL.csv for each stock with date,open,high,low,close,volume. The fund file is optional.
Only stocks that were liquid on the day are used, so later winners can't leak in. The choice for a month uses
the months before it. The strategies themselves were written on prices up to October 2022 (India) and
February 2018 (US), so only the period after that is a fair test of them.
"""
from __future__ import annotations

import argparse
import csv
import functools
import glob
import json
import os
import random
import statistics
from collections import Counter, defaultdict
from datetime import date
from multiprocessing import Pool
from pathlib import Path

from app.scanner.engine import LIQUID
from app.stocks import fund, selector, tryouts
from app.stocks.backtest import clean
from app.stocks.costs import order_charges
from app.stocks.markets import MARKETS
from app.stocks.selector import MONTHS, Month
from app.stocks.sizing import size_position
from app.stocks.strategies import (STOCK_STRATEGIES as STRATEGIES, TARGET_R, Bar, Entry, day_exit, find_entry, should_exit,
                                   trailing_stop)
from scripts.scanner_backtest import STARTS, is_fund

DESK = {"IN": (25_000.0, 500.0, 2), "US": (263.0, 10.5, 1)}  # the desk's default capital, risk and positions
WINDOW = max(s.warmup for s in STRATEGIES.values()) + 5
RANDOM_RUNS = 100
_job: dict = {}


def read(path: str) -> list[Bar]:
    out = []
    with open(path, newline="") as f:
        for raw in csv.DictReader(f):
            r = {k.strip().lower(): v for k, v in raw.items() if k}
            try:
                out.append(Bar(date.fromisoformat(r["date"][:10]), *(float(r[k]) for k in ("open", "high", "low", "close", "volume"))))
            except ValueError:
                continue
    return clean([b for b in out if b.day.year >= 2010])


def values(path: str) -> list[tuple[date, float]]:
    return [(b.day, b.close * b.volume) for b in read(path) if b.close >= _job["lowest"]]


def signals(path: str) -> tuple[list, list]:
    """Each strategy's entry signals on the days the stock was liquid, and whether it was above its 200-day average."""
    bars, symbol, found, trend, total = read(path), os.path.basename(path)[:-4], [], [], [0.0]
    for b in bars:
        total.append(total[-1] + b.close)
    for i in range(WINDOW - 1, len(bars)):
        b = bars[i]
        if b.close < _job["lowest"] or b.close * b.volume < _job["cutoff"].get(b.day, float("inf")):
            continue
        above = b.close > (total[i + 1] - total[i - 199]) / 200
        trend.append((b.day, above))
        if above:
            for name, s in STRATEGIES.items():
                if e := find_entry(bars[i - WINDOW + 1:i + 1], s):
                    found.append((b.day, name, symbol, e))
    return found, trend


class Past:
    def __init__(self, market: str, folder: str):
        self.market, self.folder = market, folder
        count, _job["lowest"], turnover = LIQUID[market]
        paths = [p for p in sorted(glob.glob(os.path.join(folder, "*.csv")))
                 if market != "IN" or not is_fund(os.path.basename(p)[:-4], folder)]
        traded, self.found, breadth = defaultdict(list), defaultdict(list), defaultdict(lambda: [0, 0])
        with Pool() as pool:
            for part in pool.imap_unordered(values, paths, 16):
                for day, v in part:
                    traded[day].append(v)
        _job["cutoff"] = {d: max(turnover, sorted(v, reverse=True)[:count][-1]) for d, v in traded.items()}
        with Pool() as pool:
            for found, trend in pool.imap(signals, paths, 8):
                for day, name, symbol, e in found:
                    self.found[day, name].append((symbol, e))
                for day, above in trend:
                    breadth[day][0] += above
                    breadth[day][1] += 1
        self.healthy = {d: up >= 0.5 * n for d, (up, n) in breadth.items()}
        self.breadth = {d: up / n for d, (up, n) in breadth.items()}
        self.days = sorted(d for d, (_, n) in breadth.items() if n >= 20)
        for v in self.found.values():
            v.sort(key=lambda x: -x[1].score)

    @functools.lru_cache(maxsize=None)
    def _bars(self, symbol: str) -> tuple[list[Bar], dict[date, int]]:
        bars = read(os.path.join(self.folder, symbol + ".csv"))
        return bars, {b.day: i for i, b in enumerate(bars)}

    def bars(self, symbol: str, day: date) -> list[Bar] | None:
        bars, where = self._bars(symbol)
        i = where.get(day)
        return None if i is None else bars[max(0, i - WINDOW + 1):i + 1]

    def signals(self, day: date, strategy: str) -> list[tuple[str, Entry]]:
        return self.found.get((day, strategy), []) if self.healthy[day] else []

    def tryout(self, strategy: str) -> dict:
        t = tryouts.Tryout(self.market, strategy)
        for day in self.days:
            t.step(day, lambda s: self.bars(s, day), self.signals(day, strategy))
        return t.s

    def desk(self, choice) -> tuple[list[tuple[date, float]], list[tuple[date, float]]]:
        """The desk with its default money and limits. choice(month) lists the strategies for new trades, best first."""
        capital, risk, slots = DESK[self.market]
        cash, unsettled, held, pending, curve, trades = capital, 0.0, {}, [], [], []

        def sell(symbol: str, price: float, day: date) -> None:
            nonlocal unsettled
            p = held.pop(symbol)
            price *= 1 - tryouts.SLIPPAGE_BPS / 1e4
            fee = order_charges(self.market, "SELL", price, p["qty"])
            unsettled += price * p["qty"] - fee
            trades.append((day, (price - p["entry"]) * p["qty"] - fee - p["fee"]))

        for n, day in enumerate(self.days):
            cash, unsettled = cash + unsettled, 0.0
            now = {s: self.bars(s, day) for s in [*held, *(s for _, s, _ in pending)]}
            for s in [s for s, p in held.items() if p["leave"] and now[s]]:
                sell(s, now[s][-1].open, day)
            equity = cash + unsettled + sum(p["qty"] * p["mark"] for p in held.values())
            for strategy, s, e in pending:
                if len(held) >= slots:
                    break
                price = now[s][-1].open * (1 + tryouts.SLIPPAGE_BPS / 1e4) if now[s] else None
                if not price or price > e.limit:
                    continue
                size = size_position(MARKETS[self.market], price, e.stop_distance, risk, cash, equity / slots,
                                     tryouts.MAX_COST_TO_RISK, tryouts.SLIPPAGE_BPS)
                if not size.reason:
                    fee = order_charges(self.market, "BUY", price, size.qty)
                    cash -= price * size.qty + fee
                    held[s] = {"qty": size.qty, "entry": price, "fee": fee, "stop": price - e.stop_distance,
                               "target": price + TARGET_R * e.stop_distance,
                               "high": price, "mark": price, "leave": False, "opened": day, "seen": day,
                               "rules": STRATEGIES[strategy]}  # a position keeps its own strategy's exits
            for s, p in list(held.items()):
                if not now.get(s):
                    if (day - p["seen"]).days > tryouts.GONE_DAYS:
                        sell(s, p["mark"], day)
                    continue
                b = now[s][-1]
                if out := day_exit(b, p["stop"], p["target"], p["opened"] == day):
                    sell(s, out[0], day)
                    continue
                p["mark"], p["seen"] = b.close, day
                p["stop"], p["high"] = trailing_stop(now[s], p["rules"], p["stop"], p["high"])
                p["leave"] = bool(should_exit(now[s], p["rules"], p["opened"]))
            curve.append((day, cash + unsettled + sum(p["qty"] * p["mark"] for p in held.values())))
            following = self.days[n + 1] if n + 1 < len(self.days) else day
            pending = []
            if len(held) < slots or any(p["leave"] for p in held.values()):
                pending = [(n, s, e) for n in choice(following.isoformat()[:7]) for s, e in self.signals(day, n)
                           if s not in held][:2 * slots]
        return curve, trades


def show(name: str, curve: list, trades: list, spans: list, note: str = "") -> None:
    parts = []
    for low, high in spans:
        part = [v for d, v in curve if low <= d < high]
        if not part:
            continue
        peak = drop = 0.0
        for v in part:
            peak = max(peak, v)
            drop = max(drop, 1 - v / peak)
        parts.append(f"{part[-1] / part[0] - 1:+7.0%}, fell {drop:4.0%}, {sum(low <= d < high for d, _ in trades):3} trades")
    print(f"{name:34}" + " | ".join(parts) + note)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("market", choices=sorted(MARKETS))
    ap.add_argument("folder")
    ap.add_argument("fund", nargs="?")
    ap.add_argument("--write", action="store_true", help="update the record that ships with Trabot")
    a = ap.parse_args()
    past = Past(a.market, a.folder)
    states = {name: past.tryout(name) for name in STRATEGIES}
    records = {name: {m: Month(*(x[k] for k in ("return", "trades", "wins", "won", "lost"))) for m, x in s["months"].items()} for name, s in states.items()}
    months = sorted({d.isoformat()[:7] for d in past.days})
    first = date(past.days[0].year + MONTHS // 12 + 1, 1, 1)  # once a full record exists
    spans = [(first, STARTS[a.market]), (STARTS[a.market], date.max)]
    print(f"{a.market}: from {first} | from {STARTS[a.market]} to {past.days[-1]}")
    for name, s in states.items():
        size = tryouts.SIZE[a.market][0] * tryouts.SLOTS
        for low, high in spans:
            part = [r for m, r in records[name].items() if low.isoformat()[:7] <= m < high.isoformat()[:7]]
            print(f"  try-out {name}: {sum(m.result for m in part):+.0%} of {size:,.0f}, "
                  f"{sum(m.trades for m in part)} trades, {sum(m.wins for m in part) / max(1, sum(m.trades for m in part)):.0%} won", end=" |")
        print()
    for name in STRATEGIES:
        show(f"always {name}", *past.desk(lambda m, name=name: [name]), spans)

    default = selector.MIN_T, selector.MONTHS
    for t, n in (default, (0.0, 36), (0.5, 36), (1.65, 36), (1.0, 12), (1.0, 24), (1.0, 60)):
        selector.MIN_T, selector.MONTHS = t, n
        picks = {m: selector.choose(a.market, records, m)["order"] for m in months}
        later = [picks[m] for m in months if m >= STARTS[a.market].isoformat()[:7]]
        flips = sum(x != y for x, y in zip(later, later[1:]))
        show(f"automatic, {n} months, t >= {t}", *past.desk(lambda m: picks.get(m, [])), spans,
             f" | {dict(Counter(', '.join(p) or 'cash' for p in later))}, {flips} changes")
    selector.MIN_T, selector.MONTHS = default

    ends = defaultdict(list)
    for seed in range(RANDOM_RUNS):
        rng = random.Random(seed)
        picks = {m: rng.choice([[], *([s] for s in STRATEGIES)]) for m in months}
        curve, _ = past.desk(lambda m: picks.get(m, []))
        for k, (low, high) in enumerate(spans):
            part = [v for d, v in curve if low <= d < high]
            ends[k].append(part[-1] / part[0] - 1)
    for k, x in sorted(ends.items()):
        x.sort()
        print(f"random choice, {'before' if k == 0 else 'after'} {STARTS[a.market]}: median {statistics.median(x):+.0%}, "
              f"middle 80% {x[len(x) // 10]:+.0%} to {x[-len(x) // 10 - 1]:+.0%}")
    if a.fund:
        bars = read(a.fund)
        show("fund", [(b.day, b.close) for b in bars], [], spans)
        if a.market == "IN":
            rec = {m: Month(*x) for m, x in fund.record(bars).items()}
            needed, known = selector.lead_needed(len(STRATEGIES) + 1), sorted(rec)[MONTHS:]
            good = [m for m in known if selector.judge("IN", fund.NAME, rec, m, needed).good]
            print(f"the Nifty 50 fund would have qualified in {len(good)} of {len(known)} months: {', '.join(good)}")
    if a.write:
        path = Path(selector.__file__).with_name("tryout_record.json")
        saved = json.loads(path.read_text()) if path.exists() else {}
        if a.market == "IN":
            if not a.fund:
                ap.error("the Indian record needs the NIFTYBEES file, as the Nifty 50 fund is one of the choices")
            records[fund.NAME] = fund.record([b for b in read(a.fund) if b.day <= past.days[-1]])
        saved[a.market] = {"through": past.days[-1].isoformat(), "strategies": {
            name: {m: [round(x, 5) for x in r] for m, r in rec.items() if m >= months[-61]} for name, rec in records.items()}}
        text = json.dumps(saved, separators=(",", ":"))
        path.write_text(text.replace('"strategies":{', '"strategies":{\n').replace("}," + '"', '},\n"') + "\n")


if __name__ == "__main__":
    main()
