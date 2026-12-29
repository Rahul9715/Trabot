"""Follows potential trades that Trabot found, whether or not it took them, to see what each would have made.

Every trade is worked out the same way, so taken and skipped ones can be compared: bought at the next open unless
the price is above the limit, stops and targets during the day (the stop counts if one day touches both), trailing stops
and exits at the close, and the usual costs.
Only daily prices are used, so a real trade in the same stock can end differently.
"""
from __future__ import annotations

from datetime import date
from typing import Callable, NamedTuple, Sequence

from .strategies import Bar, day_exit

SLIPPAGE = 5 / 1e4
GONE_DAYS = 20      # calendar days without a price before a stock counts as delisted
ADJUSTED = 0.02     # a past close changed by this much in the data: a split or bonus
WAITING, OPEN, DONE, MISSED = "WAITING", "OPEN", "DONE", "MISSED"

SCHEMA = """
CREATE TABLE IF NOT EXISTS chances (
  id INTEGER PRIMARY KEY, source TEXT NOT NULL, market TEXT NOT NULL, symbol TEXT NOT NULL, strategy TEXT NOT NULL,
  signal_day TEXT NOT NULL, session_day TEXT NOT NULL, reason TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
  why TEXT NOT NULL DEFAULT '', traits TEXT NOT NULL DEFAULT '{}', again INTEGER NOT NULL DEFAULT 0,
  value REAL NOT NULL, stop_distance REAL NOT NULL, limit_price REAL NOT NULL, direction INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL CHECK (status IN ('WAITING','OPEN','DONE','MISSED')),
  entry REAL, stop REAL, target REAL, high REAL, mark REAL NOT NULL, leave TEXT, seen TEXT NOT NULL, opened TEXT, closed TEXT,
  net REAL, share REAL, risked REAL, ref TEXT, UNIQUE (source, market, signal_day, strategy, symbol));
CREATE INDEX IF NOT EXISTS chances_open ON chances (source, status);
CREATE INDEX IF NOT EXISTS chances_ref ON chances (ref);
"""
FOLLOWED = ("status", "entry", "stop", "target", "high", "mark", "leave", "seen", "opened", "closed", "net", "share", "risked",
            "stop_distance", "limit_price")


class Rules(NamedTuple):
    """after_close(bars, stop, highest price, day bought) -> (stop, highest price, reason to leave at the next open)"""
    after_close: Callable[[Sequence[Bar], float, float, date], tuple[float, float, str | None]]
    charges: Callable[[str, float, float], float]   # side, price, quantity
    target_r: float = 0.0   # sell at a gain of this many times the planned loss; 0 means no target


def result(c: dict, price: float, rules: Rules) -> dict:
    """The result after costs if the trade ended at this price: in money, as a share of the money in it, and
    in units of its planned loss."""
    side, qty = c["direction"], c["value"] / c["entry"]
    price *= 1 - side * SLIPPAGE
    first, last = ("BUY", "SELL") if side > 0 else ("SELL", "BUY")
    net = side * (price - c["entry"]) * qty - rules.charges(first, c["entry"], qty) - rules.charges(last, price, qty)
    return {"net": round(net, 2), "share": net / c["value"], "risked": net / (qty * c["stop_distance"])}


def follow(c: dict, bars: Sequence[Bar] | None, today: date, rules: Rules) -> dict:
    """Move a trade on to the last bar. Prices are read again every day, so a split changes the past ones too."""
    c = dict(c)
    seen = date.fromisoformat(c["seen"])
    new = next((i for i, b in enumerate(bars or []) if b.day > seen), None)
    if new is None:
        if (today - seen).days > GONE_DAYS:
            c.update(status=DONE, closed=c["seen"], leave="No more prices") if c["status"] == OPEN else c.update(status=MISSED)
        return c
    if new and bars[new - 1].day == seen and abs((r := bars[new - 1].close / c["mark"]) - 1) > ADJUSTED:
        c.update({k: c[k] * r for k in ("entry", "stop", "target", "high", "mark", "stop_distance", "limit_price") if c[k]})
    for i in range(new, len(bars)):
        b = bars[i]
        c["seen"], day = b.day.isoformat(), b.day
        if c["status"] == WAITING:
            price = b.open * (1 + SLIPPAGE)
            if price > c["limit_price"]:
                return {**c, "status": MISSED}
            c.update(status=OPEN, entry=price, stop=price - c["stop_distance"], high=price,
                     target=price + rules.target_r * c["stop_distance"] if rules.target_r else None, opened=c["seen"])
        elif c["leave"]:
            return _end(c, b.open, rules)
        if out := day_exit(b, c["stop"], c["target"], c["opened"] == c["seen"]):
            c["leave"] = "Stop hit" if out[1] == "Stop" else "Target reached"
            return _end(c, out[0], rules)
        c["stop"], c["high"], c["leave"] = rules.after_close(bars[:i + 1], c["stop"], c["high"], date.fromisoformat(c["opened"]))
        c["mark"] = b.close
    return {**c, **result(c, c["mark"], rules)}


def _end(c: dict, price: float, rules: Rules) -> dict:
    return {**c, **result(c, price, rules), "status": DONE, "mark": price, "closed": c["seen"]}


def save(c, row: dict) -> None:
    """Write back what follow() changed. c is a database connection."""
    c.execute(f"UPDATE chances SET {','.join(k + '=?' for k in FOLLOWED)} WHERE id=?", (*(row[k] for k in FOLLOWED), row["id"]))


def add(c, **row) -> None:
    row = {"status": WAITING, "seen": row["signal_day"], **row}
    c.execute(f"INSERT OR IGNORE INTO chances ({','.join(row)}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
