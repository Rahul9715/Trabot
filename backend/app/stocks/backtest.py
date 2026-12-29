"""Portfolio backtest over daily bars using the same rules, sizing and costs as the live desk.

Signals use a completed close and fill at the next open. If that open is above
the entry limit the trade is skipped. A stop or target that gaps fills at the open, and if one day touches both, the stop counts. Sale
proceeds settle on the next session. Results are not predictive.

CLI: python -m app.stocks.backtest IN <folder-or-csv> [--strategy MOMENTUM] [--from 2015-01-01] [--to ...]
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from bisect import bisect_right
from collections import defaultdict
from datetime import date
from pathlib import Path

from .costs import order_charges
from .markets import MARKETS
from .sizing import size_position
from .strategies import (STOCK_STRATEGIES, STRATEGIES, TARGET_R, Bar, Strategy, day_exit, find_entry, market_healthy,
                         should_exit, trailing_stop)


def clean(bars: list[Bar]) -> list[Bar]:
    """Sort, drop duplicates and impossible bars."""
    out: dict[date, Bar] = {}
    for b in bars:
        if min(b.open, b.high, b.low, b.close) > 0 and b.high >= max(b.open, b.close) - 1e-6 * b.high \
                and b.low <= min(b.open, b.close) + 1e-6 * b.low and all(map(math.isfinite, b[1:])):
            out[b.day] = b
    return [out[d] for d in sorted(out)]


def load(path: str) -> dict[str, list[Bar]]:
    """A folder of SYMBOL.csv files, or one CSV with a Name column. Headers are case-insensitive."""
    p = Path(path)
    data: dict[str, list[Bar]] = defaultdict(list)
    for f in (sorted(p.glob("*.csv")) if p.is_dir() else [p]):
        with open(f, newline="", encoding="utf-8") as fh:
            for raw in csv.DictReader(fh):
                r = {k.lower(): v for k, v in raw.items() if k}
                try:
                    data[r.get("name") or f.stem].append(
                        Bar(date.fromisoformat(r["date"][:10]), *(float(r[k]) for k in
                                                                  ("open", "high", "low", "close", "volume"))))
                except ValueError:
                    continue  # blank or malformed row
    return {s: clean(b) for s, b in data.items()}


def run(market_code: str, data: dict[str, list[Bar]], strategy: Strategy, capital: float,
        risk: float, max_positions: int, max_cost_to_risk: float = 0.25, slippage_bps: float = 5.0,
        max_stop_loss_pct: float = 20, target_r: float = TARGET_R,
        start: date | None = None, end: date | None = None) -> dict:
    market = MARKETS[market_code]
    window = strategy.warmup + 20
    index = {s: [b.day for b in bars] for s, bars in data.items()}
    days = sorted({d for ds in index.values() for d in ds
                   if (start is None or d >= start) and (end is None or d <= end)})
    slip = slippage_bps / 1e4
    cash, unsettled = capital, 0.0
    held: dict[str, dict] = {}
    pending: list[tuple[str, object]] = []
    trades, curve, blocked = [], [], defaultdict(int)

    def sell(sym: str, price: float, day: date, reason: str):
        nonlocal unsettled
        p = held.pop(sym)
        fill = price * (1 - slip)
        fee = order_charges(market_code, "SELL", fill, p["qty"])
        unsettled += fill * p["qty"] - fee
        net = (fill - p["entry"]) * p["qty"] - fee - p["fee"]
        trades.append({"symbol": sym, "opened": p["day"].isoformat(), "closed": day.isoformat(),
                       "entry": round(p["entry"], 4), "exit": round(fill, 4), "qty": p["qty"],
                       "charges": round(fee + p["fee"], 2), "net": round(net, 2), "reason": reason})

    for day in days:
        cash, unsettled = cash + unsettled, 0.0
        today: dict[str, Bar] = {}
        history: dict[str, list[Bar]] = {}
        for sym, bars in data.items():
            i = bisect_right(index[sym], day)
            if i and bars[i - 1].day == day:
                today[sym] = bars[i - 1]
                history[sym] = bars[max(0, i - window):i]
        # 1. Open: rule exits, then entries signalled on an earlier close.
        for sym in [s for s, p in held.items() if p["exit"] and s in today]:
            sell(sym, today[sym].open, day, held[sym]["exit"])
        equity = cash + unsettled + sum(p["qty"] * p["mark"] for p in held.values())
        for sym, e in pending:
            if len(held) >= max_positions:
                break
            if sym in held or sym not in today:
                continue
            price = today[sym].open * (1 + slip)
            if price > e.limit:
                blocked["opened above limit"] += 1
                continue
            distance = min(e.stop_distance, price * max_stop_loss_pct / 100)
            size = size_position(market, price, distance, risk, cash, equity / max_positions,
                                 max_cost_to_risk, slippage_bps)
            if size.reason:
                blocked["cost gate" if size.cost else "too small"] += 1
                continue
            fee = order_charges(market_code, "BUY", price, size.qty)
            cash -= price * size.qty + fee
            held[sym] = {"qty": size.qty, "entry": price, "fee": fee, "stop": price - distance,
                         "target": price + target_r * distance if target_r else None,
                         "high": price, "day": day, "exit": None, "mark": price}
        # 2. During the day: stops and targets.
        for sym in list(held):
            p = held[sym]
            if sym in today and (out := day_exit(today[sym], p["stop"], p["target"], p["day"] == day)):
                sell(sym, out[0], day, out[1])
        # 3. Close: trail stops and look for tomorrow's entries.
        for sym, p in held.items():
            if sym in history:
                p["mark"] = today[sym].close
                p["stop"], p["high"] = trailing_stop(history[sym], strategy, p["stop"], p["high"])
                p["exit"] = should_exit(history[sym], strategy, p["day"])
        pending = []
        if len(held) < max_positions or any(p["exit"] for p in held.values()):
            if market_healthy(list(history.values()), strategy.trend_days)[0]:
                found = [(s, e) for s, h in history.items() if s not in held and (e := find_entry(h, strategy))]
                pending = sorted(found, key=lambda x: -x[1].score)[:max_positions * 2]
        curve.append((day, cash + unsettled + sum(p["qty"] * p["mark"] for p in held.values())))
    open_at_end = len(held)
    for sym in list(held):  # liquidate so exit costs are counted
        sell(sym, held[sym]["mark"], days[-1], "End of test")
    final = cash + unsettled
    if curve:
        curve[-1] = (days[-1], final)
    return {"market": market_code, "strategy": strategy.name, "open_at_end": open_at_end,
            "blocked": dict(blocked), **summarise(trades, curve, capital),
            "buy_and_hold_return_pct": buy_and_hold(data, days), "trades_list": trades}


def summarise(trades: list[dict], curve: list[tuple[date, float]], capital: float) -> dict:
    peak, drawdown = capital, 0.0
    for _, v in curve:
        peak = max(peak, v)
        drawdown = max(drawdown, 1 - v / peak)
    nets = [t["net"] for t in trades]
    wins, losses = sum(n for n in nets if n > 0), -sum(n for n in nets if n < 0)
    final = curve[-1][1] if curve else capital
    years = max((curve[-1][0] - curve[0][0]).days / 365.25, 0.01) if curve else 1
    n = len(nets)
    mean = sum(nets) / n if n else 0.0
    sd = math.sqrt(sum((x - mean) ** 2 for x in nets) / (n - 1)) if n > 1 else 0.0
    return {"trades": n, "win_rate": round(sum(x > 0 for x in nets) / n, 3) if n else None,
            "net": round(final - capital, 2), "return_pct": round((final / capital - 1) * 100, 1),
            "annual_pct": round(((final / capital) ** (1 / years) - 1) * 100, 1) if final > 0 else -100.0,
            "max_drawdown_pct": round(drawdown * 100, 1),
            "charges": round(sum(t["charges"] for t in trades), 2),
            "profit_factor": round(wins / losses, 2) if losses else None,
            "t_stat": round(mean / (sd / math.sqrt(n)), 2) if sd else None, "years": round(years, 1)}


def buy_and_hold(data: dict[str, list[Bar]], days: list[date]) -> float | None:
    """Equal-weight return of the same list, before costs and dividends."""
    rets = []
    for bars in data.values():
        inside = [b for b in bars if days and days[0] <= b.day <= days[-1]]
        if len(inside) > 1:
            rets.append(inside[-1].close / inside[0].close - 1)
    return round(sum(rets) / len(rets) * 100, 1) if rets else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("market", choices=sorted(MARKETS))
    ap.add_argument("path")
    ap.add_argument("--strategy", choices=sorted(STOCK_STRATEGIES), default="MOMENTUM")
    ap.add_argument("--capital", type=float, help="local currency")
    ap.add_argument("--risk", type=float, help="local currency per trade")
    ap.add_argument("--positions", type=int, default=2)
    ap.add_argument("--from", dest="start", type=date.fromisoformat)
    ap.add_argument("--to", dest="end", type=date.fromisoformat)
    a = ap.parse_args()
    capital = a.capital or (25000 if a.market == "IN" else 263)
    res = run(a.market, load(a.path), STRATEGIES[a.strategy], capital, a.risk or capital * 0.04,
              a.positions, start=a.start, end=a.end)
    res.pop("trades_list")
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
