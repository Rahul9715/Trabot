"""Try the lessons on past prices, and write what Trabot starts with.

    cd backend
    python -m scripts.lessons_backtest IN daily/
    python -m scripts.lessons_backtest US daily/ --write     # updates app/stocks/lessons_record.json

daily/ is the same folder scripts/selector_backtest.py uses. Every potential trade is followed with the live code
(app/stocks/chances.py). A lesson is noticed on the prices the strategies were written on, and then has to pass once
more on the years after that. What is still only noticed at the end is left for the live server to check.
Run it again after any change to the strategies, their stops or the costs.
"""
from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from datetime import date, timedelta
from multiprocessing import Pool

from app.stocks import chances, lessons, tryouts
from app.stocks.engine import LOGGED, Desk
from scripts import selector_backtest as past

KNOWN_TO = {"IN": date(2022, 10, 31), "US": date(2018, 2, 7)}   # the strategies were written on prices up to here
CHUNK = 260


def follow_all(job: tuple) -> list[tuple[lessons.Seen, date | None]]:
    """One stock's potential trades with their results and the day each ended (None: still open)."""
    market, path, end, signals = job
    past._job["lowest"] = 0
    bars, busy, out = past.read(path), {}, []
    where, (size, risk) = {b.day: i for i, b in enumerate(bars)}, tryouts.SIZE[market]
    for day, strategy, e, breadth, place in sorted(signals, key=lambda x: x[:2]):
        at = where[day]
        if busy.get(strategy, date.min) > day:
            continue
        c = {"status": chances.WAITING, "seen": day.isoformat(), "mark": e.close, "limit_price": e.limit, "direction": 1,
             "stop_distance": e.stop_distance, "value": min(size, risk / e.stop_distance * e.close), "leave": None,
             "risked": None, "closed": None, "entry": None, "stop": None, "target": None, "high": None}
        rules, last = Desk._rules(market, strategy), at
        while c["status"] in (chances.WAITING, chances.OPEN) and last + 1 < len(bars):
            last = min(len(bars) - 1, last + CHUNK)
            c = chances.follow(c, bars[max(0, at - past.WINDOW + 1):last + 1], bars[last].day, rules)
        if c["status"] in (chances.WAITING, chances.OPEN):
            c = chances.follow(c, None, end, rules)
        done = c["closed"] and date.fromisoformat(c["closed"])
        busy[strategy] = date.fromisoformat(c["seen"]) if c["status"] in (chances.DONE, chances.MISSED) else date.max
        if c["risked"] is not None:
            out.append((lessons.Seen(strategy, day, c["risked"], breadth < 0.5, Desk._traits(
                e, bars[max(0, at - past.WINDOW + 1):at + 1], breadth, place)), done))
    return out


def trades(market: str, folder: str) -> list[tuple[lessons.Seen, date | None]]:
    p, jobs = past.Past(market, folder), defaultdict(list)
    known = set(p.days)
    for (day, strategy), found in p.found.items():
        if day in known:
            for place, (symbol, e) in enumerate(found[:LOGGED], 1):
                jobs[symbol].append((day, strategy, e, p.breadth[day], place))
    with Pool() as pool:
        return [x for part in pool.imap_unordered(follow_all, [(market, os.path.join(folder, s + ".csv"), p.days[-1], v)
                                                               for s, v in jobs.items()], 8) for x in part]


def study(market: str, seen: list) -> dict:
    split, end = KNOWN_TO[market], max(t.day for t, _ in seen)
    before = [t for t, done in seen if done and done <= split]
    # Trades too new to have settled are left out, as they are on the server.
    everything = [t for t, _ in seen if t.day <= end - timedelta(days=28)]
    print(f"{market}: {len(seen):,} potential trades from {min(t.day for t, _ in seen)} to {end}")
    show = lambda x: f"{x['trades']:6,} {x['average'] or 0:+.2f} / {x['others']:6,} {x['other_average'] or 0:+.2f}, t {x['t'] or 0:+.1f}{' passed' if x['passed'] else ''}"  # noqa: E731
    for key in lessons.KEYS:
        print(f"  {key:20s} {show(lessons.test(key, before)):46s} | {show(lessons.test(key, [t for t in everything if t.day > split]))}")
    state, first = lessons.learn({}, before, split)
    state, then = lessons.learn(state, everything, end)
    for x in [*first, *then]:
        print(f"  {x['day']} {x['lesson']}: {x['from']} -> {x['to']}")
    for x in state.values():
        x["evidence"] = {k: round(v, 4) if isinstance(v, float) else v for k, v in x["evidence"].items()}
    return {"through": end.isoformat(), "lessons": state}


def main() -> None:
    a = argparse.ArgumentParser()
    a.add_argument("market", choices=list(KNOWN_TO))
    a.add_argument("folder")
    a.add_argument("--write", action="store_true")
    args = a.parse_args()
    out = study(args.market, trades(args.market, args.folder))
    if args.write:
        lessons.RECORD.write_text(json.dumps({**(json.loads(lessons.RECORD.read_text()) if lessons.RECORD.exists() else {}), args.market: out}, indent=1) + "\n")


if __name__ == "__main__":
    main()
