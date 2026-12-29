"""Stops and targets that Upstox holds for real Indian positions, so they work while Trabot is down.

A buy is sent as one Upstox GTT order with three legs: the purchase, a trailing stop and a target. If one exit leg
is triggered, Upstox cancels the other. Where that isn't possible (a part-filled buy, or an order that Upstox dropped),
a plain stop is placed for the shares already held, and Trabot watches the target itself.

The watcher runs on every cycle. The rules it keeps:
  - Trabot and Upstox never both sell. Before Trabot sells, the Upstox order must be confirmed gone.
  - A stop at Upstox only moves up.
  - An order is recorded before it is sent, and never sent again while its outcome is unknown.
  - Only one Upstox stop exists for each stock. The database enforces it.
  - The kill switch and the switch back to paper leave these orders in place.

Upstox's US service has no stop or GTT orders, so US positions depend on Trabot alone.
"""
from __future__ import annotations

import logging
import math
import sqlite3
import uuid
from datetime import datetime, timedelta

from .broker import BrokerRejected, Gtt, LoginNeeded
from .data import DataError, Quote
from .markets import MARKETS, Market

log = logging.getLogger("trabot.stocks.guards")

SCHEMA = """
CREATE TABLE IF NOT EXISTS guards (
  id TEXT PRIMARY KEY, gtt_id TEXT, market TEXT NOT NULL, symbol TEXT NOT NULL, instrument_key TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('BUY','STOP')), qty REAL NOT NULL CHECK (qty > 0), entry REAL,
  stop REAL NOT NULL, target REAL, gap REAL,
  status TEXT NOT NULL CHECK (status IN ('SENDING','ACTIVE','CANCELLING','DONE')),
  note TEXT NOT NULL DEFAULT '', triggered_at TEXT, seen_at TEXT NOT NULL, created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS one_guard ON guards (market, symbol) WHERE status != 'DONE';
"""

GUARD_WAIT = timedelta(seconds=30)      # how long Upstox gets to act on a price past the stop or target
FILL_WAIT = timedelta(seconds=60)       # how long its triggered sale may stay unfilled
LOOKUP_WAIT = timedelta(minutes=2)
RETRY = timedelta(minutes=5)            # after a refused stop order
AFTER_CLOSE = timedelta(minutes=30)     # a sale just before the close is still booked the same day
STEP = 1.002                            # smaller improvements aren't worth a change
GAP_STEP = 1.02
ROOM = 0.997                            # Upstox needs a trigger at least 0.25% away from the price


class Guards:
    """The part of the real-money desk that looks after the orders Upstox holds."""

    def __init__(self, desk):
        self.desk = desk

    @property
    def store(self):
        return self.desk.store

    @property
    def broker(self):
        return self.desk.broker

    # ── records ─────────────────────────────────────────────────────────────
    def get(self, code: str, symbol: str) -> dict | None:
        return self.store.one("SELECT * FROM guards WHERE market=? AND symbol=? AND status!='DONE'", code, symbol)

    def working(self, code: str) -> list[dict]:
        return self.store.all("SELECT * FROM guards WHERE market=? AND status!='DONE' ORDER BY created_at", code)

    def _set(self, g: dict, **changes) -> None:
        g.update(changes, updated_at=self.desk.clock().isoformat())
        keys = [*changes, "updated_at"]
        self.store.run(f"UPDATE guards SET {', '.join(f'{k}=?' for k in keys)} WHERE id=?", *(g[k] for k in keys), g["id"])

    def _done(self, g: dict, note: str) -> None:
        self._set(g, status="DONE", note=note)
        self.store.clear(g["market"], f"guard:{g['symbol']}")

    def _alert(self, g: dict, message: str, level: str = "ERROR") -> None:
        self.store.alert(g["market"], f"guard:{g['symbol']}", message, level)

    def held(self, code: str, symbol: str) -> dict | None:
        """What Upstox holds for a position, for the dashboard."""
        g = self.get(code, symbol)
        return {"stop": g["stop"], "target": g["target"], "trails": bool(g["gap"])} if g and g["status"] == "ACTIVE" and g["gtt_id"] else None

    # ── prices ──────────────────────────────────────────────────────────────
    def _tick(self, symbol: str) -> float:
        return self.desk.data["IN"].tick(symbol) or 0.05

    def _step(self, symbol: str, price: float, up: bool = False) -> float:
        tick = self._tick(symbol)
        return round((math.ceil(price / tick - 1e-6) if up else math.floor(price / tick + 1e-6)) * tick, 4)

    def for_buy(self, symbol: str, limit: float, distance: float) -> dict:
        """The exit legs for a purchase at this price."""
        stop, r = self._step(symbol, limit - distance), self.desk.settings.target_r
        return {"stop": stop, "gap": self._step(symbol, limit - stop, up=True),
                "target": self._step(symbol, limit + r * distance, up=True) if r else None}

    @staticmethod
    def record(c, tag: str, market: str, symbol: str, key: str, kind: str, qty: float, entry: float | None,
               legs: dict, now: str) -> None:
        c.execute("INSERT INTO guards (id,market,symbol,instrument_key,kind,qty,entry,stop,target,gap,status,seen_at,"
                  "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,'SENDING',?,?,?)",
                  (tag, market, symbol, key, kind, qty, entry, legs["stop"], legs.get("target"), legs.get("gap"), now, now, now))

    # ── the watcher ─────────────────────────────────────────────────────────
    def check(self, code: str) -> None:
        """Bring every order that Upstox holds up to date. Runs before Trabot looks at its own stops."""
        now, market = self.desk.clock(), MARKETS[code]
        busy = market.current_session(now) or market.current_session(now - AFTER_CLOSE)
        for g in self.working(code):
            if not busy and g["status"] == "ACTIVE" and g["gtt_id"] and not self.desk.stops_off_until:
                continue  # nothing can trigger while the exchange is closed
            if any(o["symbol"] == g["symbol"] and o["side"] == "BUY" for o in self.desk.open_orders(code)):
                continue  # the purchase itself is still being followed
            try:
                self._check(market, g)
            except LoginNeeded:
                return  # the login alert says so
            except DataError as e:
                self._alert(g, f"Trabot can't check the {g['symbol']} stop that Upstox holds: {e}")

    def _check(self, market: Market, g: dict) -> None:
        if not g["gtt_id"] and not self._locate(g):
            return
        gtt = self.broker.gtt(g["gtt_id"])
        if gtt is None:
            if g["status"] == "CANCELLING":
                self._done(g, "Cancelled")
            else:
                self._vanished(market, g)
            return
        exits = [leg for leg in gtt.legs if leg.side == "SELL"]
        ordered = [leg for leg in exits if leg.order_id]
        if ordered:  # the other leg, which Upstox cancels, comes last
            return self._follow(market, g, min(ordered, key=lambda leg: not leg.alive and leg.status != "completed"))
        if exits and any(leg.status == "completed" for leg in exits):
            return self._vanished(market, g)
        if not any(leg.alive for leg in exits):
            why = next((leg.message for leg in exits if leg.message), "") or "no reason given"
            mine = g["status"] == "CANCELLING"
            self._done(g, "Cancelled" if mine else f"Dropped by Upstox: {why}")
            if not mine:
                log.warning("Upstox dropped the %s stop: %s", g["symbol"], why)
            return
        self._set(g, seen_at=self.desk.clock().isoformat())
        p = self.position(g)
        if p and p["frozen"]:
            return
        if not p or p["qty"] != g["qty"] or self.desk.stops_off_until or g["status"] == "CANCELLING":
            self.release(market, g, check=False)
        elif not p["exit_reason"]:
            self.store.clear(g["market"], f"guard:{g['symbol']}")

    def position(self, g: dict) -> dict | None:
        return self.store.one("SELECT * FROM positions WHERE market=? AND symbol=?", g["market"], g["symbol"])

    def _locate(self, g: dict) -> bool:
        """Find an order whose answer was lost, by what was sent. Upstox keeps no tag for GTT orders."""
        found = self.match(g)
        if len(found) == 1:
            self._set(g, gtt_id=found[0].id, status="ACTIVE")
            return True
        age = self.desk.clock() - datetime.fromisoformat(g["created_at"])
        if found:
            self._alert(g, f"Upstox holds {len(found)} matching orders for {g['symbol']}. Keep one and cancel the others in Upstox.")
        elif age > LOOKUP_WAIT:
            self._done(g, "Never reached Upstox")
        return False

    def match(self, g: dict) -> list[Gtt]:
        known = {r["gtt_id"] for r in self.store.all("SELECT gtt_id FROM guards WHERE gtt_id IS NOT NULL")}
        price, side = (g["entry"], "BUY") if g["kind"] == "BUY" else (g["stop"], "SELL")
        return [x for x in self.broker.gtts() if x.id not in known and x.key == g["instrument_key"] and x.qty == g["qty"]
                and x.entry and x.entry.side == side and abs(x.entry.price - price) < 1e-6
                and (len(x.legs) > 1) == (g["kind"] == "BUY")]

    # ── a stop or target that Upstox acted on ───────────────────────────────
    def _follow(self, market: Market, g: dict, leg) -> None:
        state = self.broker.order(market.code, leg.order_id)
        what = "Target reached" if leg.strategy == "TARGET" else "Stop hit"
        reason = f"{what} at {leg.price:.2f}, sold by Upstox"
        if not state.done:
            since = g["triggered_at"]
            if not since:
                self._set(g, triggered_at=self.desk.clock().isoformat())
            elif self.desk.clock() - datetime.fromisoformat(since) > FILL_WAIT:
                self.broker.cancel(market.code, leg.order_id)  # Upstox sells at a limit, so a fast fall can leave it unfilled
            return
        if state.filled > 0 and state.average_price <= 0:
            raise DataError(f"Upstox shows no price yet for the {g['symbol']} sale")
        p = self.position(g)
        if state.filled > 0:
            self._book(market, g, p, state.filled, state.average_price, reason)
        elif p:
            self._finish(p, f"{what} at {leg.price:.2f}")
            self._done(g, f"Upstox's sale didn't fill: {state.message or state.status}")
        else:
            self._done(g, "Not needed")

    def _finish(self, p: dict, reason: str) -> None:
        """Let Trabot sell what is left, even if the price recovers."""
        self.store.run("UPDATE positions SET exit_reason=COALESCE(exit_reason,?) WHERE market=? AND symbol=?",
                       reason, p["market"], p["symbol"])

    def _book(self, market: Market, g: dict, p: dict | None, qty: float, price: float, reason: str) -> None:
        if not p:
            self._done(g, reason)
            self.desk.halt(f"Upstox sold {qty:g} {g['symbol']}, but Trabot holds no such position")
            return
        sold = min(qty, p["qty"])
        with self.store.tx():
            self._set(g, status="DONE", note=reason)
            self._finish(p, reason)
            self.desk._book_sell(market, p, sold, round(price, 4), Quote(price, self.desk.clock(), "Upstox fill"), reason, ref=f":{g['id']}")
        for alert in ("guard", "sell", "shares"):
            self.store.clear(market.code, f"{alert}:{g['symbol']}")
        if qty > sold:
            self.desk.halt(f"Upstox sold {qty:g} {g['symbol']}, more than the {sold:g} Trabot held")

    def _vanished(self, market: Market, g: dict) -> None:
        """Upstox no longer lists the order. It leaves out finished ones, so look for the sale."""
        p = self.position(g)
        if not p:
            return self._done(g, "Not needed")
        own = {r["broker_id"] for r in self.store.all("SELECT broker_id FROM broker_orders WHERE broker_id IS NOT NULL")}
        since = min(market.local_date(datetime.fromisoformat(g["seen_at"])), market.local_date(self.desk.clock()))
        qty, price = self.broker.sold(g["instrument_key"], since, market.local_date(self.desk.clock()), own)
        if abs(qty - g["qty"]) < 1e-6 or 0 < qty < g["qty"]:
            target = g["target"] and price >= g["target"] * 0.99
            return self._book(market, g, p, qty, price, f"{'Target' if target else 'Stop'} order sold by Upstox")
        shares = self.broker.shares(market.code, g["instrument_key"])
        if qty == 0 and shares >= p["qty"] - 1e-6:
            return self._done(g, "No longer at Upstox")  # still held, so protect() places a new stop
        self._done(g, "Unclear")
        self.store.alert(market.code, f"shares:{g['symbol']}",
                         f"Upstox no longer holds the {g['symbol']} stop, and the sale can't be matched. Look in Upstox. If the "
                         "shares were sold, record that sale at the top of the Stocks tab.", "ERROR")
        self.desk.halt(f"A {g['symbol']} sale at Upstox can't be matched")

    # ── changes ─────────────────────────────────────────────────────────────
    def release(self, market: Market, g: dict, check: bool = True) -> bool:
        """Take the order away from Upstox. True only once it is confirmed gone, so that Trabot may sell."""
        if not g["gtt_id"]:
            return False  # still being looked up
        if check:
            gtt = self.broker.gtt(g["gtt_id"])
            if gtt is None and g["status"] != "CANCELLING" or gtt and any(leg.order_id for leg in gtt.legs if leg.side == "SELL"):
                return False  # Upstox is selling, or has sold. The next check follows that sale.
        try:
            self.broker.cancel_gtt(g["gtt_id"])
            self._set(g, status="CANCELLING")
        except LoginNeeded:
            raise
        except DataError as e:  # it may have triggered just now; the check below decides
            if g["status"] != "CANCELLING":
                self._alert(g, f"Upstox didn't confirm cancelling the {g['symbol']} stop, so Trabot won't sell yet: {e}. "
                               "If this stays, cancel it in Upstox.")
        if check:
            row = self.store.one("SELECT * FROM guards WHERE id=?", g["id"])
            gtt = self.broker.gtt(g["gtt_id"])
            if row["status"] == "CANCELLING" and (gtt is None or not any(
                    leg.alive or leg.order_id or leg.status == "completed" for leg in gtt.legs if leg.side == "SELL")):
                self._done(row, "Cancelled")
        return not self.store.one("SELECT 1 FROM guards WHERE id=? AND status!='DONE'", g["id"])

    def follow_price(self, g: dict, p: dict, price: float) -> None:
        """Move the stop at Upstox up with the trail. Upstox trails by a fixed amount, so the gap is updated too."""
        if g["status"] != "ACTIVE" or not g["gtt_id"] or p["exit_reason"]:
            return
        symbol, own = p["symbol"], self.desk.stop_price(p)
        gap = self._step(symbol, p["high_close"] - own, up=True) if g["gap"] else None
        want = max(own, g["stop"], p["high_close"] - g["gap"] if g["gap"] else 0)
        stop = self._step(symbol, want)
        if stop > price * ROOM or (stop < g["stop"] * STEP and (not gap or gap < g["gap"] * GAP_STEP)):
            return
        gtt = self.broker.gtt(g["gtt_id"])
        leg = gtt and next((x for x in gtt.legs if x.side == "SELL" and x.strategy != "TARGET"), None)
        if not leg or not leg.alive or leg.order_id:
            return  # the next check deals with it
        stop = max(stop, leg.price)  # Upstox may have trailed it further
        if stop > price * ROOM:
            return
        self.desk._event_or_alert(p["market"], "STOCKS_LIVE_STOP_MOVED", {
            "market": p["market"], "symbol": symbol, "from": leg.price, "to": stop, "gap": gap}, entity_id=g["id"])
        self.broker.modify_gtt(g["gtt_id"], g["qty"], self.legs(g, stop, gap))
        self._set(g, stop=stop, gap=gap)

    @staticmethod
    def legs(g: dict, stop: float, gap: float | None) -> list[dict]:
        if g["kind"] == "STOP":
            return [{"strategy": "ENTRY", "trigger_type": "BELOW", "trigger_price": stop}]
        out = [{"strategy": "ENTRY", "trigger_type": "IMMEDIATE", "trigger_price": g["entry"]},
               {"strategy": "STOPLOSS", "trigger_type": "IMMEDIATE", "trigger_price": stop, "trailing_gap": gap}]
        if g["target"]:
            out.append({"strategy": "TARGET", "trigger_type": "IMMEDIATE", "trigger_price": g["target"]})
        return out

    def protect(self, market: Market, p: dict, price: float) -> None:
        """Place a plain stop for a held position that has none at Upstox."""
        code, symbol, desk = market.code, p["symbol"], self.desk
        stop = self._step(symbol, desk.stop_price(p))
        if p["exit_reason"] or p["frozen"] or desk.stops_off_until or stop > price * ROOM or self.get(code, symbol):
            return
        last = self.store.one("SELECT updated_at FROM guards WHERE market=? AND symbol=? AND note LIKE 'Refused%' "
                              "ORDER BY updated_at DESC LIMIT 1", code, symbol)
        if last and desk.clock() - datetime.fromisoformat(last["updated_at"]) < RETRY:
            return
        if problem := desk._missing_shares(market, p):
            self.store.alert(code, f"shares:{symbol}", problem, "ERROR")
            return
        tag, now, key = "tb" + uuid.uuid4().hex[:18], desk.clock().isoformat(), desk._key(market, symbol)
        self.broker.session.token()
        desk._event_or_alert(code, "STOCKS_LIVE_STOP_SENDING", {"market": code, "symbol": symbol, "qty": p["qty"], "stop": stop}, entity_id=tag)
        try:
            with self.store.tx() as c:
                self.record(c, tag, code, symbol, key, "STOP", p["qty"], None, {"stop": stop}, now)
        except sqlite3.IntegrityError:
            return
        g = self.get(code, symbol)
        try:
            gtt_id = self.broker.place_gtt(key, "SELL", p["qty"], self.legs(g, stop, None))
        except BrokerRejected as e:
            self._done(g, f"Refused: {e}")
            self._alert(g, f"Upstox refused to hold a stop for {symbol}, so only Trabot protects it: {e}")
            return
        except DataError as e:
            log.warning("The %s stop has no clear answer: %s", symbol, e)
            return
        self._set(g, gtt_id=gtt_id, status="ACTIVE")
        self.store.clear(code, f"guard:{symbol}")

    def cancel_entry(self, g: dict) -> None:
        """Stop a purchase that was sent but isn't followed yet."""
        try:
            gtt = self.broker.gtt(g["gtt_id"])
            if gtt and gtt.entry and gtt.entry.order_id:
                self.broker.cancel(g["market"], gtt.entry.order_id)
            else:
                self.broker.cancel_gtt(g["gtt_id"])
        except DataError as e:
            log.warning("Cancel of %s not confirmed: %s", g["id"], e)


