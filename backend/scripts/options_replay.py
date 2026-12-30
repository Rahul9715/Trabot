"""Replay past Nifty and Sensex sessions minute by minute and see what each way of trading options would have made.

    cd backend
    python -m scripts.options_replay build rolling/ out/    # NIFTY_*.json.gz and SENSEX_*.json.gz, see docs/OPTIONS_REPLAY.md
    python -m scripts.options_replay compare out/           # every way of trading that was tried
    python -m scripts.options_replay live out/              # the rule the Scanner uses, through the Scanner's own code
    python -m scripts.options_replay learn out/             # writes app/scanner/option_record.json

The rules were written down before the first run. Trades up to CUT were used to compare them, later ones only to check.
There is no bid or ask in the data, so every fill is SLIP worse than the last price. When a strike left the data's range
(10 strikes either side of the price), its price is modelled from the strikes that are left. Leaving those minutes out
hides the largest losses, because they happen exactly when the price runs away.
Needs numpy, which the app itself doesn't use here.
"""
from __future__ import annotations

import glob
import gzip
import json
import math
import os
import pickle
import sys
from datetime import date, timedelta
from functools import partial
from multiprocessing import Pool
from pathlib import Path

import numpy as np

from app.scanner import costs, rules
from app.scanner.settings import FIRST_TRADES, OPTION_DAY
from app.stocks import lessons
from app.stocks.strategies import raise_stop

CUT = date(2024, 6, 30)
STEP, LOT = {"NIFTY": 50, "SENSEX": 100}, {"NIFTY": 65, "SENSEX": 20}
SLIP, CASH, END, WIDTH = 0.005, 25_000, rules.SQUARE_OFF_MINUTE, 4
CALL, PUT, OPEN, CLOSE, OI = 0, 1, 0, 1, 2
RECORD = Path(__file__).parents[1] / "app/scanner/option_record.json"


# ── data: {day: (375 index prices, {(call or put, strike): 3 rows of open, close and open interest})} ────────────
def read(path: str) -> tuple[str, dict]:
    name, out = os.path.basename(path).split("_")[0], {}
    try:
        with gzip.open(path) as f:
            series = json.load(f).get("series") or {}
    except (OSError, ValueError):
        return name, {}
    fields = ("timestamp", "open", "close", "oi", "strike", "spot")
    for label, s in series.items():
        if not s or len({len(s.get(k) or []) for k in fields}) != 1:
            continue
        side = CALL if label.endswith("CALL") else PUT
        for stamp, open_, close, held, strike, spot in zip(*(s[k] for k in fields)):
            local = int(stamp + 19_800)
            day, minute = local // 86_400, local % 86_400 // 60 - 555
            if not 0 <= minute < 375 or not strike or not close:
                continue
            spots, book = out.setdefault(day, ([0] * 375, {}))
            if spot:
                spots[minute] = spot
            book.setdefault((side, int(strike)), np.full((3, 375), np.nan, np.float32))[:, minute] = open_ or close, close, held or np.nan
    return name, out


def build(folder: str, target: str) -> None:
    every: dict = {name: {} for name in STEP}
    with Pool() as pool:
        for name, days in pool.imap(read, sorted(glob.glob(os.path.join(folder, "*.json.gz"))), chunksize=8):
            for day, (spots, book) in days.items():
                have = every[name].setdefault(day, [np.zeros(375), {}])
                have[0] = np.where(np.array(spots) > 0, spots, have[0])
                for k, a in book.items():
                    have[1][k] = np.where(np.isnan(have[1][k]), a, have[1][k]) if k in have[1] else a
    for name, days in every.items():
        out = {}
        for n in sorted(days):
            (spots, book), day = days[n], date(1970, 1, 1) + timedelta(n)
            if (spots > 0).sum() >= 350 and day.weekday() < 5:
                last = np.maximum.accumulate(np.where(spots > 0, np.arange(375), 0))
                filled = spots[last]
                out[day] = np.where(filled > 0, filled, spots[spots > 0][0]), book
        with open(os.path.join(target, f"{name}.pkl"), "wb") as f:
            pickle.dump(out, f, 4)
        print(name, len(out), "sessions", min(out), "to", max(out))


def price(book: dict, side: int, strike: float, minute: int, row: int = CLOSE) -> float | None:
    a = book.get((side, int(strike)))
    if a is not None:
        for m in range(minute, max(-1, minute - 3), -1):
            if not np.isnan(a[row, m]):
                return float(a[row, m])
    return None


def load(folder: str, name: str) -> tuple[list, list[bool]]:
    """The sessions, and which are expiry days: the options nearest the price are worth almost nothing at the close."""
    with open(os.path.join(folder, f"{name}.pkl"), "rb") as f:
        days = [(d, *x) for d, x in sorted(pickle.load(f).items())]
    ends = []
    for _, spots, book in days:
        # A few index prices are plainly wrong for a minute, such as 60,016 between two of 80,540. Keep the one before.
        usual = np.median(np.lib.stride_tricks.sliding_window_view(np.pad(spots, 5, "edge"), 11), 1)
        for m in np.flatnonzero(np.abs(spots / usual - 1) > 0.02):
            spots[m] = spots[m - 1] if m else usual[0]
        k = round(spots[372] / STEP[name]) * STEP[name]
        both = [price(book, side, k, 372) for side in (CALL, PUT)]
        ends.append(None not in both and sum(both) < 0.0025 * spots[372])
    return days, ends


# ── modelled prices for strikes that left the data's range ───────────────────────────────────────────────────────
def black(side: int, forward: float, strike: float, swing: float) -> float:
    if swing <= 1e-6:
        return max(0.0, (forward - strike) * (1 if side == CALL else -1))
    d, n = math.log(forward / strike) / swing + swing / 2, lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))
    call = forward * n(d) - strike * n(d - swing)
    return call if side == CALL else call - forward + strike


def implied(side: int, forward: float, strike: float, paid: float) -> float | None:
    low, high = 1e-5, 2.0
    if paid <= black(side, forward, strike, low):
        return None
    for _ in range(35):
        mid = (low + high) / 2
        low, high = (mid, high) if black(side, forward, strike, mid) < paid else (low, mid)
    return low


_smiles: dict = {}


def modelled(book: dict, spot: float, side: int, strike: float, minute: int, step: int) -> float | None:
    """The real price, or one from the volatility of the farthest strikes on the same side of the price."""
    real = price(book, side, strike, minute)
    if real is not None:
        return real
    if (id(book), minute) not in _smiles:
        atm = round(spot / step) * step
        pairs = ((k, price(book, CALL, k, minute), price(book, PUT, k, minute)) for k in (atm, atm + step, atm - step))
        forward, wings = next((k + c - p for k, c, p in pairs if c is not None and p is not None), spot), {}
        for wing in (CALL, PUT):
            points = []
            for i in range(10, 2, -1):
                k = atm + (i if wing == CALL else -i) * step
                paid = price(book, wing, k, minute)
                if len(points) < 4 and paid is not None and paid > 0.05 and (v := implied(wing, forward, k, paid)):
                    points.append((k, v))
            wings[wing] = points
        if len(_smiles) > 200_000:
            _smiles.clear()
        _smiles[id(book), minute] = forward, wings
    forward, wings = _smiles[id(book), minute]
    points = wings[CALL if strike >= forward else PUT]
    if len(points) < 2:
        return None
    ks, vs = np.array(points).T
    swing = vs.mean() if len(points) < 3 else np.clip(np.polyval(np.polyfit(ks - ks[0], vs, 1), strike - ks[0]), vs.min() * 0.9, vs.max() * 1.5)
    return max(0.05, black(side, forward, strike, float(swing)))


def fill(value: float, buying: bool) -> float:
    half = max(0.1, value * SLIP)
    return value + half if buying else max(0.05, value - half)


def walls(book: dict, spot: float, minute: int, step: int) -> dict:
    """rules.walls on this data: the strikes option sellers defend."""
    atm = round(spot / step) * step
    chain = [{"strike": k, **{kind: {"oi": held(book, side, k, minute)} for side, kind in ((CALL, "CE"), (PUT, "PE"))}}
             for k in range(int(atm - 8 * step), int(atm + 8 * step) + 1, step)]
    return rules.walls(chain, spot)


def held(book: dict, side: int, strike: float, minute: int) -> float:
    a = book.get((side, int(strike)))
    return 0.0 if a is None or np.isnan(a[OI, minute]) else float(a[OI, minute])


# ── six reasons to buy: (minute, direction, whether the reason is gone at a later minute) ────────────────────────
def noise(days, i, step):
    """A move beyond what is usual for that time of day (Zarattini, Aziz and Barbon 2024)."""
    spots = days[i][1]
    if i < 15:
        return None
    usual, before = np.mean([np.abs(days[j][1] / days[j][1][0] - 1) for j in range(i - 14, i)], 0), days[i - 1][1][-1]
    up, low = max(spots[0], before) * (1 + usual), min(spots[0], before) * (1 - usual)
    mean = np.cumsum(spots) / np.arange(1, 376)
    for m in range(30, 300, 30):
        if spots[m] > up[m]:
            return m, 1, lambda x: x % 30 == 0 and spots[x] < max(up[x], mean[x])
        if spots[m] < low[m]:
            return m, -1, lambda x: x % 30 == 0 and spots[x] > min(low[x], mean[x])


def first_range(days, i, step):
    """The first 15 minutes' range."""
    spots = days[i][1]
    high, low = spots[:15].max(), spots[:15].min()
    for m in range(15, 240):
        if spots[m] > high:
            return m, 1, lambda x: spots[x] < (high + low) / 2
        if spots[m] < low:
            return m, -1, lambda x: spots[x] > (high + low) / 2


def wall_break(days, i, step):
    """Through the strike with the most open interest while its sellers leave."""
    _, spots, book = days[i]
    levels = [(s, *w) for s, w in walls(book, spots[15], 15, step).items() if w]
    for m in range(16, rules.WALL_LAST_MINUTE):
        for s, k, start in levels:
            if s * (spots[m] - k) > rules.WALL_PASS * k and rules.wall_break(s, k, start, spots[m], held(book, CALL if s > 0 else PUT, k, m)):
                return m, s, lambda x, k=k, s=s: rules.day_option_exit(s, spots[x], k, None) is not None


def wall_bounce(days, i, step):
    """Back from that strike while its sellers add."""
    _, spots, book = days[i]
    for m in range(30, 270, 5):
        for s, w in walls(book, spots[m - 5], m - 5, step).items():
            if w and abs(spots[m - 5] / w[0] - 1) < 0.001 and -s * (spots[m] - spots[m - 5]) > 0.0005 * w[0]:
                k, side = w[0], CALL if s > 0 else PUT
                if held(book, side, k, m) > held(book, side, k, 15) > 0:
                    return m, -s, lambda x, k=k, s=-s: s * (spots[x] - k) < -0.001 * k


def last_half_hour(days, i, step):
    """The day's direction at 2:45 PM (Gao and others 2018)."""
    if i and abs(move := days[i][1][330] / days[i - 1][1][-1] - 1) > 0.003:
        return 330, 1 if move > 0 else -1, lambda x: False


def with_trend(days, i, step):
    """The first half hour agrees with the 20-day trend."""
    spots = days[i][1]
    if (s := trend(days, i)) and s * (spots[30] - spots[0]) > 0:
        return 30, s, lambda x: s * (spots[x] - spots[0]) < 0


def trend(days, i) -> int:
    if i < 21:
        return 0
    closes = [days[j][1][-1] for j in range(i - 21, i)]
    now, before = np.mean(closes[1:]), np.mean(closes[:-1])
    return 1 if closes[-1] > now > before else -1 if closes[-1] < now < before else 0


REASONS = {f.__name__: f for f in (noise, first_range, wall_break, wall_bounce, last_half_hour, with_trend)}
EXITS = {"reason gone": (None, None), "15% target, 15% stop": (0.15, 0.15), "40% target, 20% stop": (0.40, 0.20), "next wall, 25% stop": ("wall", 0.25)}


def buying(days, ends, name, reason, leave, trail=False) -> list[tuple]:
    """(day, result after costs, money at stake, result before charges) of every trade."""
    step, lot, out, (target, stop) = STEP[name], LOT[name], [], EXITS[leave]
    for i, (day, spots, book) in enumerate(days):
        found = None if ends[i] else REASONS[reason](days, i, step)
        if not found:
            continue
        m, s, gone = found
        side, strike = CALL if s > 0 else PUT, round(spots[m] / step) * step
        entry = price(book, side, strike, m + 1, OPEN)
        if not entry or (entry := fill(entry, True)) * lot > CASH:
            continue
        goal = walls(book, spots[m], m, step)[s] if target == "wall" else None
        last, high = None, entry
        for x in range(m + 2, (372 if reason == "last_half_hour" else END) + 1):
            now = modelled(book, spots[x], side, strike, x, step)
            if now is None:
                continue
            last, high = now, max(high, now) if trail else entry
            if (stop and now <= high * (1 - stop)) or (goal and s * (spots[x] - goal[0]) >= 0) or \
                    (target and target != "wall" and now >= entry * (1 + target)) or gone(x):
                break
        if last is not None:
            leave_at = fill(last, False)
            gross = (leave_at - entry) * lot
            out.append((day, gross - costs.option("BUY", entry, lot) - costs.option("SELL", leave_at, lot), entry * lot, gross))
    return out


# ── selling with protection, and the Scanner's spread ────────────────────────────────────────────────────────────
def structure(kind, days, i, minute, step):
    """Legs as (call or put, strike, 1 bought or -1 sold)."""
    _, spots, book = days[i]
    level = walls(book, spots[minute], minute, step)
    up, down = (level[s] and level[s][0] for s in (1, -1))
    if kind == "fly":
        up = down = round(spots[minute] / step) * step
    elif kind == "vertical":
        s = trend(days, i)
        return [(PUT, down, -1), (PUT, down - WIDTH * step, 1)] if s > 0 and down else \
            [(CALL, up, -1), (CALL, up + WIDTH * step, 1)] if s < 0 and up else None
    if up and down:
        return [(CALL, up, -1), (CALL, up + WIDTH * step, 1), (PUT, down, -1), (PUT, down - WIDTH * step, 1)]


def value(day, legs, minute, step, lot, closing) -> tuple[float, float] | None:
    """(what the legs are worth after slippage, charges)"""
    _, spots, book = day
    worth = fees = 0.0
    for side, strike, sign in legs:
        now = modelled(book, spots[minute], side, strike, minute, step) if closing else price(book, side, strike, minute, OPEN)
        if now is None:
            return None
        buy = (sign > 0) != closing
        now = fill(now, buy)
        worth, fees = worth + sign * now, fees + costs.option("BUY" if buy else "SELL", now, lot)
    return worth, fees


def selling(days, ends, name, kind, hold) -> list[tuple]:
    """Out at half of the largest profit, or at a loss as large as the credit (a quarter of it within a day)."""
    step, lot, out, i = STEP[name], LOT[name], [], 0
    while i < len(days):
        start, i = i, i + 1
        end = next((j for j in range(start, min(start + 8, len(days))) if ends[j]), None)
        if end is None or end - start < {"night": 2, "day": 1, "week": 3}[hold]:
            continue
        enter = {"night": 360, "day": 6, "week": 31}[hold]
        legs = structure(kind, days, start, enter - 1, step)
        got = legs and value(days[start], legs, enter, step, lot, False)
        if not got or got[0] >= 0:
            continue
        credit, last = -got[0], None
        path = [(start + 1, 5)] if hold == "night" else [(start, x) for x in range(enter + 5, END + 1)] if hold == "day" else \
            [(j, x) for j in range(start, end) for x in range(enter + 1 if j == start else 5, END + 1)]
        for j, x in path:
            now = value(days[j], legs, x, step, lot, True)
            if now:
                last, gain = (now, j), credit + now[0]
                if hold != "night" and (gain >= 0.5 * credit or gain <= -(1 if hold == "week" else 0.25) * credit):
                    break
        if last:
            (worth, fees), j = last
            gross = (credit + worth) * lot
            out.append((days[start][0], gross - got[1] - fees, credit * lot, gross))
            i = j + 1 if hold == "week" else i
    return out


def spread(days, ends, name) -> list[tuple]:
    """The Scanner's debit spread with the trend, as it trades now."""
    step, lot, out, i = STEP[name], LOT[name], [], 21
    while i < len(days):
        start, i = i, i + 1
        day, spots, book = days[start]
        end, s = next((j for j in range(start, min(start + 8, len(days))) if ends[j]), None), trend(days, start)
        if not s or end is None or end - start < rules.OPTION_MIN_SESSIONS:
            continue
        deal = rules.debit_spread(chain(book, 16, OPEN), spots[15], s, lot, 5_000, 50_000, "INDEX")
        if isinstance(deal, str):
            continue
        legs = [(CALL if g.kind == "CE" else PUT, g.strike, g.side) for g in deal.legs]
        points, stop, high, last = abs(legs[0][1] - legs[1][1]), deal.debit * (1 - rules.OPTION_STOP), deal.debit, None
        for j, x in ((j, x) for j in range(start, end) for x in range(17 if j == start else 5, END + 1)):
            now = value(days[j], legs, x, step, lot, True)
            if now:
                last, (stop, high) = (now, j), raise_stop(stop, high, now[0])
                if now[0] <= stop or now[0] >= deal.debit + rules.OPTION_TAKE * (points - deal.debit):
                    break
        if last:
            (worth, fees), j = last
            gross = (worth - deal.debit) * lot
            out.append((day, gross - rules.fees(deal.legs, lot, False) - fees, deal.max_loss, gross))
            i = j + 1
    return out


def chain(book, minute, row) -> list[dict]:
    rows: dict = {}
    for (side, strike) in book:
        now = price(book, side, strike, minute, row)
        if now is not None:
            kind = "CE" if side == CALL else "PE"
            rows.setdefault(strike, {"strike": float(strike)})[kind] = {
                "key": f"{kind}{strike}", "bid": fill(now, False), "ask": fill(now, True), "oi": held(book, side, strike, minute)}
    return list(rows.values())


# ── the rule the Scanner uses, through its own functions and the first trades' limits ────────────────────────────
def live(days, ends, name) -> list[tuple]:
    """(day, result, planned loss, result before charges, traits)"""
    step, lot, out, stop_share = STEP[name], LOT[name], [], rules.DAY_OPTION_STOP
    for i, (day, spots, book) in enumerate(days):
        found = None if ends[i] else wall_break(days, i, step)
        if not found:
            continue
        m, s, gone = found
        deal = rules.buy_option(chain(book, m + 1, OPEN), spots[m], s, lot, FIRST_TRADES[OPTION_DAY]["risk_per_trade"], FIRST_TRADES["capital"])
        if isinstance(deal, str):
            continue
        goal, side = walls(book, spots[m], m, step)[s], CALL if s > 0 else PUT
        entry = high = deal.leg.ask
        stop, last = entry * (1 - stop_share), None
        for x in range(m + 2, END + 1):
            now = modelled(book, spots[x], side, deal.leg.strike, x, step)
            if now is None:
                continue
            last = fill(now, False)
            stop, high = raise_stop(stop, high, last)
            if last <= stop or (goal and s * (spots[x] - goal[0]) >= 0) or gone(x):
                break
        if last is not None:
            gross = (last - entry) * lot
            out.append((day, gross - deal.fees - costs.option("SELL", last, lot), deal.max_loss, gross,
                        {"short": s < 0, "late": m >= rules.LATE_MINUTE}))
    return out


# ── reports ──────────────────────────────────────────────────────────────────────────────────────────────────────
def line(trades) -> str:
    if len(trades) < 5:
        return f"{len(trades)} trades"
    a = np.array([t[1] for t in trades])
    return (f"{len(a):4d} trades, {np.mean(a > 0):4.0%} won, ₹{a.mean():+7,.0f} each, ₹{a.sum():+9,.0f}, "
            f"₹{sum(t[3] for t in trades):+9,.0f} before charges, t {a.mean() / a.std(ddof=1) * math.sqrt(len(a)):+.2f}")


def show(label: str, trades: list) -> None:
    print(f"{label}\n    to {CUT}: {line([t for t in trades if t[0] <= CUT])}\n    later:         {line([t for t in trades if t[0] > CUT])}")


def job(folder: str, task: tuple) -> tuple:
    name, how, *rest = task
    _smiles.clear()  # its keys are only unique within one load
    days, ends = load(folder, name)
    return task, {"buy": buying, "sell": selling, "spread": spread, "live": live}[how](days, ends, name, *rest)


def run(folder: str, tasks: list) -> dict:
    with Pool(min(4, os.cpu_count() or 1)) as pool:
        return dict(pool.imap(partial(job, folder), tasks))


def compare(folder: str) -> None:
    ways = [("buy", r, e) for r in REASONS for e in EXITS] + [("sell", *x) for x in (
        ("fly", "night"), ("condor", "night"), ("fly", "day"), ("vertical", "week"), ("condor", "week"))] + [("spread",)]
    got = run(folder, [(n, *w) for n in STEP for w in ways])
    for task, trades in got.items():
        show(" / ".join(task), trades)
    # Choosing by itself: each month, the way of buying with the best record on Nifty so far, if it is good enough.
    for bar in (0.0, 1.0, 2.3):
        for name in STEP:
            mine, months = [], sorted({(t[0].year, t[0].month) for k, v in got.items() if k[0] == name for t in v})
            for month in (m for m in months if m >= (2023, 1)):
                best = (bar, None)
                for r in REASONS:
                    for e in EXITS:
                        a = np.array([t[1] for t in got["NIFTY", "buy", r, e] if t[0] < date(*month, 1)])
                        if len(a) >= 30:
                            best = max(best, (a.mean() / a.std(ddof=1) * math.sqrt(len(a)), (r, e)), key=lambda x: x[0])
                if best[1]:
                    mine += [t for t in got[(name, "buy", *best[1])] if (t[0].year, t[0].month) == month]
            show(f"{name} / the best so far each month, t above {bar}", mine)


def live_report(folder: str) -> dict:
    got = run(folder, [(n, "live") for n in STEP])
    for (name, _), trades in got.items():
        show(f"{name} / the Scanner's bought option", trades)
        for year in range(2022, 2027):
            print(f"    {year}: {line([t for t in trades if t[0].year == year])}")
        a = np.array([t[1] for t in trades])
        total = np.r_[0, a.cumsum()]
        print(f"    planned loss ₹{np.median([t[2] for t in trades]):,.0f} in the middle, worst trade ₹{a.min():,.0f}, "
              f"largest fall ₹{(np.maximum.accumulate(total) - total).max():,.0f}")
    return got


def learn(folder: str) -> None:
    """The double test of app/stocks/lessons.py: noticed on the trades to CUT, tested again on the later ones."""
    trades = [t for v in live_report(folder).values() for t in v]
    keys = [k for k in lessons.SCANNER_KEYS if k.startswith(f"{OPTION_DAY}:")]
    seen = [lessons.Seen(OPTION_DAY, t[0], t[1] / t[2], False, t[4]) for t in trades]
    through = max(t[0] for t in trades)
    state, first = lessons.learn({}, [x for x in seen if x.day <= CUT], CUT, keys)
    state, second = lessons.learn(state, [x for x in seen if x.day > CUT], through, keys)
    for k in keys:
        for label, part in (("to", [x for x in seen if x.day <= CUT]), ("after", [x for x in seen if x.day > CUT])):
            print(k, label, CUT, lessons.test(k, part))
    RECORD.write_text(json.dumps({"through": through.isoformat(), "lessons": state}, indent=1) + "\n")
    print(first, second)


if __name__ == "__main__":
    commands = {"build": (build, 2), "compare": (compare, 1), "live": (live_report, 1), "learn": (learn, 1)}
    kind, *rest = sys.argv[1:] or [""]
    if kind not in commands or len(rest) != commands[kind][1]:
        sys.exit(__doc__)
    commands[kind][0](*rest)
