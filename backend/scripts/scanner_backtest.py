"""Replay the scanner's own rules on historical prices.

    cd backend
    python -m scripts.scanner_backtest short-term IN 1500 50000 daily/ niftybees.csv
        # market, risk per trade, largest position (dollars for US), folder of SYMBOL.csv with
        # date,open,high,low,close,volume, and the fund to compare with
    python -m scripts.scanner_backtest momentum 50000 2 daily/ niftybees.csv         # capital, positions
    python -m scripts.scanner_backtest intraday minutes/                    # SYMBOL.csv: timestamp,open,high,low,close,volume
    python -m scripts.scanner_backtest options rolling/                     # NIFTY_*.json.gz, format in docs/SCANNER.md

Results are split into an earlier and a later half.
"""
from __future__ import annotations

import csv
import functools
import glob
import gzip
import json
import math
import os
import statistics
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from multiprocessing import Pool

from app.scanner import costs, rules
from app.scanner.engine import LIQUID
from app.stocks.strategies import Bar, raise_stop

IST = timezone(timedelta(hours=5, minutes=30))
NIFTY_LOT = 65


def report(name: str, trades: list[tuple], split=None) -> None:
    """trades: (date, net rupees or fraction, planned loss)"""
    trades.sort(key=lambda t: t[0])
    split = split or trades[len(trades) // 2][0]
    for label, part in (("earlier", [t for t in trades if t[0] < split]), ("later", [t for t in trades if t[0] >= split])):
        nets = [t[1] / t[2] for t in part]
        if len(nets) < 3:
            print(f"{name:14} {label:8} {len(nets)} trades")
            continue
        weekly = defaultdict(list)
        for t in part:
            weekly[t[0].isocalendar()[:2]].append(t[1] / t[2])
        w = [statistics.mean(v) for v in weekly.values()]
        t_stat = statistics.mean(w) / statistics.stdev(w) * math.sqrt(len(w)) if len(w) > 2 else float("nan")
        print(f"{name:14} {label:8} {part[0][0]} to {part[-1][0]}: {len(part)} trades, "
              f"{sum(n > 0 for n in nets) / len(nets):.0%} won, average {statistics.mean(nets):+.3f}R, "
              f"total {sum(t[1] for t in part):+,.0f}, t={t_stat:.2f}")


# ── short-term stocks ────────────────────────────────────────────────────────
STARTS = {"IN": date(2022, 11, 1), "US": date(2018, 3, 1)}  # the rules were written while looking at earlier prices only
_job: dict = {}


def read_daily(path: str) -> list[Bar]:
    bars = {}
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            r = {k.strip().lower(): v for k, v in r.items() if k}
            try:
                b = Bar(date.fromisoformat(r["date"][:10]), *(float(r[k]) for k in ("open", "high", "low", "close", "volume")))
            except ValueError:
                continue
            if r.get("series", "EQ") == "EQ" and 0 < b.low <= min(b.open, b.close) + 1e-6 * b.low and b.high >= max(b.open, b.close) - 1e-6 * b.high:
                bars[b.day] = b
    return [bars[d] for d in sorted(bars)]


def traded_values(path: str) -> list[tuple[date, float]]:
    return [(b.day, b.close * b.volume) for b in read_daily(path) if b.day >= _job["start"] and b.close >= _job["lowest"]]


def short_term_one(path: str) -> list[tuple]:
    market, risk, cap, cutoff = (_job[k] for k in ("market", "risk", "cap", "cutoff"))
    style = "SWING" if market == "IN" else "SWING_US"
    bars = read_daily(path)
    out, i = [], next((n for n, b in enumerate(bars) if b.day >= _job["start"]), len(bars))
    i = max(i, rules.WARMUP - 1)
    while i < len(bars) - 1:
        last = bars[i]
        i += 1
        if last.close < _job["lowest"] or last.close * last.volume < cutoff.get(last.day, math.inf):
            continue
        s = rules.short_term(bars[i - rules.WARMUP:i])
        if not s or bars[i].open > s.price:
            continue
        entry = bars[i].open * (1 + costs.SLIPPAGE)
        qty, refusal = rules.stock_size(style, entry, s.stop_distance, risk, cap)
        if refusal:
            continue
        stop, high, held, leave, exit_ = entry - s.stop_distance, entry, 0, None, None
        target = entry + rules.STOCK_TARGET_R * s.stop_distance
        for j in range(i, len(bars)):
            b = bars[j]
            if abs(b.close / bars[j - 1].close - 1) > 0.3:
                break  # split or bad data: drop the trade
            if leave or (j > i and not stop < b.open < target):
                exit_ = b.open
            elif b.low <= stop:
                exit_ = stop
            elif b.high >= target:
                exit_ = target
            if exit_:
                break
            held += 1
            window = bars[j - 20:j + 1]
            leave = rules.short_term_exit(s.rule, window, held)
            stop, high = raise_stop(stop, high, b.high)
        if exit_:
            exit_ *= 1 - costs.SLIPPAGE
            net = (exit_ - entry) * qty - costs.charges(style, "BUY", entry, qty) - costs.charges(style, "SELL", exit_, qty)
            out.append((s.rule, bars[i].day, net, qty * s.stop_distance, s.score, bars[j].day))
        i = j
    return out


def short_term(market: str, risk: float, cap: float, folder: str, hold: str) -> None:
    paths = sorted(glob.glob(os.path.join(folder, "*.csv")))
    count, lowest, turnover = LIQUID[market]
    _job.update(market=market, risk=risk, cap=cap, start=STARTS[market], lowest=lowest)
    values = defaultdict(list)
    with Pool() as pool:
        for part in pool.imap_unordered(traded_values, paths, chunksize=16):
            for day, value in part:
                values[day].append(value)
    # The stocks the scanner would have looked at on each day, not today's list.
    _job["cutoff"] = {d: max(turnover, sorted(v, reverse=True)[:count][-1]) for d, v in values.items()}
    with Pool() as pool:
        found = [t for part in pool.imap_unordered(short_term_one, paths, chunksize=16) for t in part]
    if not found:
        return print("Every trade was refused: costs are too large for this trade size")
    days = sorted(t[1] for t in found)
    print(f"{len(paths)} files, {days[0]} to {days[-1]}")
    for rule in (rules.PULLBACK, rules.BREAKOUT):
        mine = [t for t in found if t[0] == rule]
        report(rule, [t[1:4] for t in mine], days[len(days) // 2])
        # One position at a time, the best-ranked signal first, as the paper account trades it.
        free, picked = date.min, []
        for t in sorted(mine, key=lambda t: (t[1], -t[4])):
            if t[1] > free:
                picked.append(t[2])
                free = t[5]
        print(f"{rule:14} one position of up to {cap:,.0f}: {len(picked)} trades, "
              f"{sum(picked):+,.0f} in total ({sum(picked) / cap:+.0%} of one position, not compounded)")
    prices = [b.close for b in read_daily(hold) if days[0] <= b.day <= max(t[5] for t in found)]
    print(f"Buy and hold {os.path.basename(hold)[:-4]}: {prices[-1] / prices[0] - 1:+.1%}")


# ── monthly momentum ─────────────────────────────────────────────────────────
def is_fund(symbol: str, folder: str) -> bool:
    """The daily data's own symbol list sits beside its folder. ISINs starting with INF are fund units."""
    if " " in symbol:  # an index
        return True
    if folder not in _isins:
        path = os.path.join(os.path.dirname(os.path.normpath(folder)), "isin_symbol_map.json")
        listed = json.load(open(path))["sym2isin"] if os.path.exists(path) else {}
        _isins[folder] = {s.lower() for s, isin in listed.items() if isin.startswith("INF")}
    return symbol.lower() in _isins[folder]


_isins: dict = {}


def month_ends(path: str) -> tuple[str, list[tuple]]:
    bars, out = read_daily(path), []
    for i in range(200, len(bars) - 1):
        if bars[i].day.month != bars[i + 1].day.month and bars[i].day.year >= 2011:
            past = bars[max(0, i - rules.MOMENTUM_WARMUP + 1):i + 1]
            turnover = statistics.median(b.close * b.volume for b in past[-20:])
            if past[-1].close >= 20 and turnover >= rules.MIN_TURNOVER / 10:
                out.append((bars[i].day, turnover, past[-1].close > rules.sma(past, 200), rules.momentum(past)))
    return os.path.basename(path)[:-4], out


def momentum(capital: float, slots: int, folder: str, hold: str) -> None:
    by_month = defaultdict(dict)
    with Pool() as pool:
        paths = [p for p in sorted(glob.glob(os.path.join(folder, "*.csv"))) if not is_fund(os.path.basename(p)[:-4], folder)]
        for symbol, rows in pool.imap_unordered(month_ends, paths, chunksize=16):
            for day, *row in rows:
                by_month[(day.year, day.month)][symbol] = (day, *row)
    fund = read_daily(hold)
    where = {b.day: i for i, b in enumerate(fund)}
    bars = functools.lru_cache(maxsize=None)(lambda s: {b.day: b for b in read_daily(os.path.join(folder, s + ".csv"))})
    ends = [i for i in range(200, len(fund) - 1) if fund[i].day.month != fund[i + 1].day.month and fund[i].day.year >= 2011]
    ranks = {}
    for i in ends:
        today = fund[i].day
        ranks[i] = rules.rank([(s, *r[1:]) for s, r in by_month[(today.year, today.month)].items() if r[0] == today])
    # One start proves little when a few trades decide the result, so start in every month.
    for label, low, high in (("earlier", date.min, STARTS["IN"]), ("later", STARTS["IN"] - timedelta(5), date.max)):
        runs = []
        for n in range(len(ends) - START_MONTHS):
            if low <= fund[ends[n]].day and fund[ends[n + START_MONTHS]].day < high:
                curve, _ = momentum_run(capital, slots, fund, ends[n:n + START_MONTHS + 1], ranks, bars)
                first, last = fund[where[curve[0][0]]].open, fund[where[curve[-1][0]]].close
                runs.append((curve[-1][1] / capital - 1, last / first - 1))
        if runs:
            own = sorted(r[0] for r in runs)
            print(f"MOMENTUM {label:8} started in each of {len(runs)} months and held for {START_MONTHS}: median "
                  f"{statistics.median(own):+.0%}, worst {own[0]:+.0%}, best {own[-1]:+.0%}, against a median of "
                  f"{statistics.median(r[1] for r in runs):+.0%} for the fund. Beat it in {sum(a > b for a, b in runs) / len(runs):.0%}")
    curve, trades = momentum_run(capital, slots, fund, [*ends, len(fund) - 1], ranks, bars)
    momentum_report(curve, trades, fund, where, hold)


START_MONTHS = 36


def momentum_run(capital: float, slots: int, fund: list[Bar], ends: list[int], ranks: dict, bars) -> tuple[list, list]:
    cash, held, curve, trades = capital, {}, [], []

    def sell(symbol: str, price: float, day: date) -> None:
        nonlocal cash
        p = held.pop(symbol)
        price *= 1 - costs.SLIPPAGE
        fee = costs.charges("MONTHLY", "SELL", price, p["qty"])
        cash += price * p["qty"] - fee
        trades.append((day, (price - p["entry"]) * p["qty"] - fee - p["fee"]))

    for n, i in enumerate(ends[:-1]):  # the last one only ends the run
        ranked = ranks[i]
        last = ends[n + 1]
        for j in range(i + 1, last + 1):
            day = fund[j].day
            for s in list(held):
                b = bars(s).get(day)
                if b and j == i + 1 and s not in ranked[:rules.MOMENTUM_KEEP]:
                    sell(s, b.open, day)
                elif b and b.low <= held[s]["stop"]:
                    sell(s, min(b.open, held[s]["stop"]), day)
                elif b and b.high >= held[s]["target"]:
                    sell(s, max(b.open, held[s]["target"]), day)
                elif b:
                    held[s]["mark"] = b.close
                    held[s]["stop"], held[s]["high"] = raise_stop(held[s]["stop"], held[s]["high"], b.high)
            if j == i + 2 or (j == i + 1 and len(held) < slots and not trades):  # sale money is free a day later
                equity = cash + sum(p["qty"] * p["mark"] for p in held.values())
                for s in ranked[:rules.MOMENTUM_KEEP]:
                    b = bars(s).get(day)
                    if len(held) < slots and s not in held and b:
                        price = b.open * (1 + costs.SLIPPAGE)
                        value = min(cash, equity / slots)
                        qty, refusal = rules.stock_size("MONTHLY", price, rules.MOMENTUM_STOP * price, 0.1 * equity, value)
                        if not refusal:
                            fee = costs.charges("MONTHLY", "BUY", price, qty)
                            cash -= price * qty + fee
                            held[s] = {"qty": qty, "entry": price, "fee": fee, "stop": price * (1 - rules.MOMENTUM_STOP),
                                       "target": price * (1 + rules.STOCK_TARGET_R * rules.MOMENTUM_STOP), "high": price, "mark": b.close}
            curve.append((day, cash + sum(p["qty"] * p["mark"] for p in held.values())))
    return curve, trades


def momentum_report(curve: list, trades: list, fund: list[Bar], where: dict, hold: str) -> None:
    for label, low, high in (("earlier", date(2011, 1, 1), STARTS["IN"]), ("later", STARTS["IN"], date.max)):
        part = [c for c in curve if low <= c[0] < high]
        peak = drop = 0.0
        for _, v in part:
            peak = max(peak, v)
            drop = max(drop, 1 - v / peak)
        excess, month = [], {}
        for d, v in part:
            month[(d.year, d.month)] = (v, fund[where[d]].close)
        values = [(part[0][1], fund[where[part[0][0]]].close), *month.values()]
        for a, b in zip(values, values[1:]):
            excess.append(b[0] / a[0] - b[1] / a[1])
        done = [t for t in trades if low <= t[0] < high]
        print(f"MOMENTUM {label:8} {part[0][0]} to {part[-1][0]}: {part[-1][1] / part[0][1] - 1:+.0%} against "
              f"{values[-1][1] / values[0][1] - 1:+.0%} for {os.path.basename(hold)[:-4]}, worst fall {drop:.0%}, "
              f"{len(done)} trades, {sum(t[1] > 0 for t in done) / max(1, len(done)):.0%} won, "
              f"t of monthly difference {statistics.mean(excess) / statistics.stdev(excess) * math.sqrt(len(excess)):.2f}")


# ── intraday stocks ──────────────────────────────────────────────────────────
def intraday_days(path: str) -> list[dict]:
    days = defaultdict(list)
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            t = datetime.fromisoformat(r["timestamp"])
            minute = t.hour * 60 + t.minute - 555
            o, h, l, c, v = (float(r[k]) for k in ("open", "high", "low", "close", "volume"))
            if 0 <= minute < 375 and 0 < l <= min(o, c) and h >= max(o, c):
                days[t.date()].append((minute, o, h, l, c, v))
    out, past = [], []
    for day in sorted(days):
        bars = sorted(days[day])
        first = [b for b in bars if b[0] < rules.RANGE_MINUTES]
        if len(past) >= 21 and len(first) >= 12 and len(bars) > 300:
            usual = statistics.mean(b.volume for b in past[-20:])
            if statistics.median(b.volume * b.close for b in past[-20:]) >= rules.MIN_TURNOVER:
                s = rules.opening_range(first[0][1], max(b[2] for b in first), min(b[3] for b in first), first[-1][4],
                                        sum(b[5] for b in first), usual, rules.atr(past))
                if s:
                    out.append({"day": day, "signal": s, "bars": bars[len(first):]})
        past.append(Bar(day, bars[0][1], max(b[2] for b in bars), min(b[3] for b in bars), bars[-1][4], sum(b[5] for b in bars)))
    return out


def intraday_trade(x: dict, risk: float = 500, cap: float = 25_000) -> tuple | None:
    s, bars, side = x["signal"], x["bars"], x["signal"].direction
    hit = next((i for i, b in enumerate(bars) if b[0] <= rules.LAST_ENTRY_MINUTE
                and (b[2] >= s.price if side > 0 else b[3] <= s.price)), None)
    if hit is None:
        return None
    level = max(s.price, bars[hit][1]) if side > 0 else min(s.price, bars[hit][1])
    entry = level * (1 + side * costs.SLIPPAGE)
    if abs(entry - s.price) > 0.5 * s.stop_distance:
        return None
    qty, refusal = rules.stock_size("INTRADAY", entry, s.stop_distance, risk, cap)
    if refusal:
        return None
    stop, target, exit_ = entry - side * s.stop_distance, entry + side * rules.INTRADAY_TARGET_R * s.stop_distance, bars[-1][4]
    best = entry
    for i, (minute, o, h, l, c, _) in enumerate(bars[hit:]):
        if i and side * (o - stop) <= 0:
            exit_ = o
        elif (l <= stop) if side > 0 else (h >= stop):  # if one bar touches both, the stop counts
            exit_ = stop
        elif i and ((h >= target) if side > 0 else (l <= target)):
            exit_ = target
        elif minute >= rules.SQUARE_OFF_MINUTE:
            exit_ = o
        else:
            stop, best = raise_stop(stop, best, h if side > 0 else l, side)
            continue
        break
    exit_ *= 1 - side * costs.SLIPPAGE
    fee = costs.intraday("BUY" if side > 0 else "SELL", entry, qty) + costs.intraday("SELL" if side > 0 else "BUY", exit_, qty)
    return x["day"], side * (exit_ - entry) * qty - fee, qty * s.stop_distance


def intraday(folder: str) -> None:
    by_day = defaultdict(list)
    with Pool() as pool:
        for part in pool.imap_unordered(intraday_days, glob.glob(os.path.join(folder, "*.csv"))):
            for x in part:
                by_day[x["day"]].append(x)
    trades = []
    for found in by_day.values():
        found.sort(key=lambda x: -x["signal"].score)
        trades += [t for x in found[:rules.INTRADAY_CANDIDATES] if (t := intraday_trade(x))]
    report("OPENING_RANGE", trades)


# ── index options ────────────────────────────────────────────────────────────
CHECKS = {5, 370, *range(15, 376, 15)}  # minutes after 9:15


def option_file(path: str) -> dict:
    with gzip.open(path) as f:
        series = json.load(f).get("series") or {}
    out = {}
    for name, s in series.items():
        kind = "CE" if name.endswith("CALL") else "PE"
        if len({len(s.get(k, [])) for k in ("timestamp", "close", "strike", "spot")}) != 1:
            continue
        for stamp, price, strike, spot in zip(s["timestamp"], s["close"], s["strike"], s["spot"]):
            t = datetime.fromtimestamp(stamp, IST)
            minute = t.hour * 60 + t.minute - 555
            if minute in CHECKS and price and strike:
                out.setdefault((t.date(), minute), (spot, {}))[1][(kind, strike)] = price
    return out


def options(folder: str) -> None:
    book: dict = {}
    with Pool() as pool:
        for part in pool.imap_unordered(option_file, glob.glob(os.path.join(folder, "NIFTY_*.json.gz")), chunksize=8):
            for k, (spot, prices) in part.items():
                book.setdefault(k, (spot, {}))[1].update(prices)
    minutes = defaultdict(list)
    for d, m in sorted(book):
        minutes[d].append(m)
    days = [d for d in sorted(minutes) if len(minutes[d]) >= 15 and d.weekday() < 5]
    known = set(days)

    def bar(d):
        spots = [book[(d, m)][0] for m in minutes[d]]
        return Bar(d, spots[0], max(spots), min(spots), spots[-1], 0)

    def expiry(d):  # Nifty weeklies: Thursdays until August 2025, Tuesdays since; a holiday moves it a day earlier
        e = d + timedelta(((3 if d < date(2025, 8, 29) else 1) - d.weekday()) % 7)
        return e - timedelta(1) if e not in known and e - timedelta(1) in known and e > d else e

    def quote(price):  # there is no order book in this data, so assume half a percent either side
        half = max(0.1, price * 0.005)
        return {"bid": max(price - half, 0.05), "ask": price + half}

    bars, trades, free, refused = [bar(d) for d in days], [], 0, 0
    for i in range(20, len(days) - 1):
        d, s = days[i + 1], rules.trend(bars[max(0, i - 30):i + 1])
        # Out in the last session before expiry. The live scanner takes the next week's options when too few sessions are
        # left, but this data only has the nearest expiry, so those days are left out.
        left = [x for x in days[i + 1:i + 8] if x < expiry(d)]
        if i + 1 <= free or not s or len(left) < rules.OPTION_MIN_SESSIONS or (d, 15) not in book:
            continue
        spot, prices = book[(d, 15)]
        chain = defaultdict(dict)
        for (kind, strike), p in prices.items():
            chain[strike][kind] = {"key": f"{kind}{strike}", **quote(p)}
        deal = rules.debit_spread([{"strike": k, **v} for k, v in chain.items()], spot, s.direction, NIFTY_LOT, 5_000, 50_000, "INDEX")
        if isinstance(deal, str):
            refused += 1
            continue
        paid = rules.fees(deal.legs, deal.qty, False)
        points, last = abs(deal.legs[0].strike - deal.legs[1].strike), None
        stop, high = deal.debit * (1 - rules.OPTION_STOP), deal.debit
        for j in range(i + 1, min(i + 1 + rules.OPTION_MAX_SESSIONS, len(days))):
            if days[j] > left[-1]:
                break
            for m in minutes[days[j]]:
                now = [book[(days[j], m)][1].get((g.kind, g.strike)) for g in deal.legs]
                if None in now or (j == i + 1 and m <= 15):
                    continue
                legs = [rules.Leg(g.key, g.kind, g.strike, g.side, **quote(p)) for g, p in zip(deal.legs, now)]
                value = legs[0].exit - legs[1].exit
                gain, (stop, high) = (value - deal.debit) * deal.qty, raise_stop(stop, high, value)
                last = (gain - paid - rules.fees(legs, deal.qty, True), j)
                if gain >= rules.OPTION_TAKE * (points - deal.debit) * deal.qty or \
                        value <= stop or (days[j] == left[-1] and m >= rules.SQUARE_OFF_MINUTE):
                    break
            else:
                continue
            break
        if last:
            trades.append((d, last[0], deal.max_loss))
            free = last[1]
    print(f"{refused} signals refused by the limits")
    report("TREND_SPREAD", trades)


if __name__ == "__main__":
    kind, *rest = sys.argv[1:] or [""]
    if kind == "short-term" and len(rest) == 5:
        short_term(rest[0], float(rest[1]), float(rest[2]), rest[3], rest[4])
    elif kind == "momentum" and len(rest) == 4:
        momentum(float(rest[0]), int(rest[1]), rest[2], rest[3])
    elif kind == "intraday" and rest:
        intraday(rest[0])
    elif kind == "options" and rest:
        options(rest[0])
    else:
        sys.exit(__doc__)
