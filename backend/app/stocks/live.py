"""Real-money desk. Each market switches between paper and real on its own. Same signals, limits and halt as the paper desk, but orders go to Upstox.

It keeps its own database, so paper and real trades never mix. How an order is kept safe:
  1. It is written to broker_orders before it is sent. The database allows one open order per stock.
  2. It is sent once. If the answer is lost, the order is looked up by its tag, never resent.
  3. It becomes a position only from the quantity and price that Upstox reports as filled.
  4. If its outcome can't be established, the desk halts and asks the user.
Indian purchases carry their stop and target with them, held by Upstox. guards.py looks after those.
"""
from __future__ import annotations

import logging
import math
import sqlite3
import uuid
from datetime import datetime, timedelta

from . import fund, lessons
from .broker import BrokerRejected, BrokerUnknown, LoginNeeded, OrderState, UpstoxBroker
from .costs import order_charges
from .data import DataError, Quote
from .engine import Desk, DeskError
from . import guards
from .guards import GUARD_WAIT, Guards
from .markets import MARKETS, Market
from .settings import DeskSettings
from .store import Store, utcnow

log = logging.getLogger("trabot.stocks.live")

SCHEMA = """
CREATE TABLE IF NOT EXISTS broker_orders (
  id TEXT PRIMARY KEY, order_id TEXT, market TEXT NOT NULL, symbol TEXT NOT NULL, instrument_key TEXT NOT NULL,
  side TEXT NOT NULL CHECK (side IN ('BUY','SELL')), qty REAL NOT NULL CHECK (qty > 0), limit_price REAL,
  status TEXT NOT NULL CHECK (status IN ('SENDING','WORKING','DONE','FAILED')), broker_id TEXT,
  filled_qty REAL NOT NULL DEFAULT 0, average_price REAL NOT NULL DEFAULT 0, reason TEXT NOT NULL DEFAULT '',
  message TEXT NOT NULL DEFAULT '', session_day TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_order ON broker_orders (market, symbol)
  WHERE status IN ('SENDING','WORKING');
""" + guards.SCHEMA
OPEN = "status IN ('SENDING','WORKING')"

ORDER_LIFE = timedelta(seconds=90)     # cancel what hasn't filled by then
LOOKUP_WAIT = timedelta(minutes=2)     # how long a sent order may take to show in the order book
SELL_RETRY = timedelta(minutes=5)      # after a refused sale
CLOSE_MARGIN = timedelta(minutes=2)    # an order sent too near the close could be queued for the next day
HOLDINGS_LAG = timedelta(minutes=15)   # a new purchase may not show in holdings at once


class LiveDesk(Desk):
    book = "LIVE"
    buys_funds = False
    runs_tryouts = False       # the paper desk keeps the record that both books choose by
    default_universe = "LIST"  # real money looks at every stock only if you choose that

    def __init__(self, store: Store, paper: Desk, broker: UpstoxBroker, allowed: bool,
                 max_order_inr: float, max_buys_per_day: int, **kwargs):
        self.paper, self.broker, self.allowed = paper, broker, allowed
        self.max_order_inr, self.max_buys_per_day = max_order_inr, max_buys_per_day
        self.guards = Guards(self)  # first, because a failed start-up check halts the desk
        super().__init__(store, paper.data, paper.fx, **kwargs)
        self._past_stop: dict[str, datetime] = {}  # when a price first passed a stop or target that Upstox holds
        paper.traded_elsewhere = self.live_in
        self.liquid = paper.liquid

    def choice(self, code: str, month: str) -> dict:
        """The paper desk's choice. It decides which signals are used, and never whether real money is on."""
        return self.paper.choice(code, month)

    def lessons(self, code: str) -> dict[str, dict]:
        """Real money uses what the paper desk learned to skip. It never uses a lesson that allows more trades."""
        return {k: v for k, v in self.paper.lessons(code).items() if not k.endswith(lessons.WEAK)}

    def update_settings(self, changes: dict) -> DeskSettings:
        if self.settings.patched(changes).IN.strategy == fund.NAME:
            raise DeskError("The Nifty 50 fund is only available with paper money for now.")
        return super().update_settings(changes)

    def choice_view(self, code: str) -> dict:
        return self.paper.choice_view(code)

    # ── the paper/real switches, one for each market ─────────────────────────
    def live_in(self, code: str) -> bool:
        return self.allowed and bool(self.store.get(f"active:{code}", False))

    @property
    def active(self) -> bool:
        """Real money is on in at least one market."""
        return any(self.live_in(code) for code in MARKETS)

    @property
    def is_on(self) -> bool:
        return self.active and bool(self.store.get("on", False))

    def enters(self, code: str) -> bool:
        return self.live_in(code) and super().enters(code)

    def switch(self, on: bool) -> None:
        if on and not self.active:
            raise DeskError("Switch a market to real money first.")
        super().switch(on)
        if not on:
            self._cancel_buys()

    def _fund(self, code: str, target_inr: float) -> None:
        if self.store.get(f"limits:{code}"):  # a market that was never real holds no money here
            super()._fund(code, target_inr)

    def _capital_markets(self) -> list[str]:
        """Only markets on real money count. With none on, the ones that would come back."""
        return [c for c in MARKETS if self.store.get(f"active:{c}", False)] or \
            [c for c in MARKETS if self.store.get(f"limits:{c}")] or list(MARKETS)

    def _most_value(self, cfg, account: dict) -> float:
        """Also inside the server's limit for one order, less 1% for rounding up to a valid price step."""
        return min(super()._most_value(cfg, account), 0.99 * self.max_order_inr / account["fx"])

    def ask_first(self) -> None:
        """Back to approving each trade. This only makes things safer, so it needs no authenticator code."""
        with self.store.tx():
            if self.settings.mode == "SEMI":
                return
            self.store.put("settings", {**self.settings.model_dump(), "mode": "SEMI"})
            self._set_status("APPROVED", "PROPOSED", "Switched to approval mode")
        # Afterwards, because a broken audit ledger must not keep automatic mode on.
        self._event_or_alert("IN", "STOCKS_SETTINGS_CHANGED", {"changes": {"mode": "SEMI"}}, actor="user")

    def blockers(self) -> list[str]:
        """What still stops a switch to real money in any market, without asking Upstox."""
        out = []
        if not self.allowed:
            out.append("LIVE_TRADING_ENABLED is off on this server. Follow docs/LIVE_TRADING.md. On the Oracle server, run: sudo trabot live on")
        if not self.broker.session.expires:
            out.append("Log in to Upstox.")
        if self.halted:
            out.append(f"Clear the real-money halt: {self.halted}")
        if self.active and not self.store.get("on", False):
            out.append("The real-money desk is turned off. Turn it on, so that this doesn't also restart your other market.")
        return out

    def go_live(self, code: str) -> None:
        """Move one market to real money. The other market stays as it is."""
        if self.live_in(code):
            raise DeskError(f"{MARKETS[code].name} already uses real money.")
        problems = self.blockers()
        if missing := self.data[code].configured():
            problems.append(missing)
        if problems:
            raise DeskError(" ".join(problems))
        try:
            self.broker.funds(code)  # proves that the login works and the segment is active
        except DataError as e:
            raise DeskError(f"{MARKETS[code].name} isn't ready: {e}") from e
        with self.lock, self.store.tx():
            already_on = self.is_on
            self.store.put(f"active:{code}", True)
            limits = self.paper.settings
            changes: dict = {"mode": "SEMI"}  # always start in approval mode
            if self.store.get("settings") is None:
                changes.update(limits.model_dump(exclude={"mode", *MARKETS}))
            if not self.store.get(f"limits:{code}"):  # the first time, start from this market's paper limits
                changes[code] = {**limits.market(code).model_dump(), "universe": "LIST"}
                if changes[code]["strategy"] == fund.NAME:  # paper only
                    changes[code]["strategy"] = "AUTO"
                self.store.put(f"limits:{code}", True)
            changes[code] = {**changes.get(code, {}), "enabled": True}
            planned = self.settings.patched(changes)
            changes["max_drawdown"] = min(planned.max_drawdown, self.most_drawdown(planned))
            self.update_settings(changes)
            self._event("STOCKS_REAL_MONEY_ON", {"market": code}, actor="user")
            if already_on:
                self._rescan(code)
            else:
                self.switch(True)
        self.paper._cancel_open(f"{MARKETS[code].name} switched to real money", code)

    def go_paper(self, code: str | None = None) -> None:
        """Stop new real trades in one market, or in both. Real positions stay, and their stops keep running."""
        codes = [code] if code else list(MARKETS)
        with self.store.tx():
            for c in codes:
                self.store.put(f"active:{c}", False)
                self._cancel_open("Switched to paper", c)
            if not self.active:
                self.store.put("on", False)
            elif self.settings.max_drawdown > (most := self.most_drawdown()):  # less capital is on real money now
                self.store.put("settings", {**self.settings.model_dump(), "max_drawdown": most})
        for c in codes:
            self._cancel_buys(c)
            self.paper._rescan(c)  # paper trading takes over again if the paper desk is on
            self._event_or_alert(c, "STOCKS_BACK_TO_PAPER", {"market": c}, actor="user")

    def halt(self, reason: str) -> None:
        super().halt(reason)
        self._cancel_buys()

    def _cancel_buys(self, code: str | None = None) -> None:
        """Ask Upstox to cancel working buys now. If this fails, the next cycle repeats it."""
        for row in self.store.all("SELECT * FROM broker_orders WHERE side='BUY' AND status='WORKING' "
                                  "AND market=COALESCE(?,market)", code):
            self._try_cancel(row)
        for g in self.store.all("SELECT g.* FROM guards g JOIN broker_orders b ON b.id=g.id WHERE b.status='SENDING' "
                                "AND g.gtt_id IS NOT NULL AND g.status!='DONE' AND b.market=COALESCE(?,b.market)", code):
            self.guards.cancel_entry(g)

    def _try_cancel(self, row: dict) -> None:
        try:
            self.broker.cancel(row["market"], row["broker_id"])
        except DataError as e:  # it may have just filled; the next status check decides
            log.warning("Cancel of %s not confirmed: %s", row["id"], e)

    # ── the cycle ───────────────────────────────────────────────────────────
    def open_orders(self, code: str | None = None) -> list[dict]:
        return self.store.all(f"SELECT * FROM broker_orders WHERE {OPEN} AND market=COALESCE(?,market) "
                              "ORDER BY created_at", code)

    def cycle(self, code: str) -> None:
        with self.lock:
            self.store.put(f"heartbeat:{code}", self.clock().isoformat())  # also when there is nothing to do
            held = self.store.all("SELECT symbol FROM positions WHERE market=?", code)
            busy = held or self.open_orders(code)
            if not self.live_in(code) and not busy:
                for alert in ("gate", "login"):
                    self.store.clear(code, alert)
                return
            if not self.allowed:
                self.store.alert(code, "gate", "Real orders are turned off on the server, so Trabot's stops on real "
                                               "positions aren't running." + self._still_held(code), "ERROR")
                return
            self.store.clear(code, "gate")
            if self.broker.session.expires:
                self.store.clear(code, "login")
            else:
                self.store.alert(code, "login", "Log in to Upstox. Until then "
                                 + ("Trabot can't sell your real positions." + self._still_held(code)
                                    if busy else "no real trades can be placed"),
                                 "ERROR" if busy else "WARN")
            try:
                failed = [str(e) for row in self.open_orders(code) if (e := self._check_order(row))]
                if failed:
                    self.store.alert(code, "broker", f"Order status not confirmed: {failed[0]}", "ERROR")
                else:
                    self.store.clear(code, "broker")
            except Exception as e:
                self._fail(code, "broker", e)
            try:
                self.guards.check(code)
            except Exception as e:
                self._fail(code, "guards", e)
            else:
                self.store.clear(code, "guards")
            self.store.run("DELETE FROM alerts WHERE market=? AND code LIKE 'buy:%' AND updated_at<?",
                           code, (self.clock() - timedelta(days=1)).isoformat())
            super().cycle(code)

    def at_broker(self, p: dict) -> dict | None:
        return self.guards.held(p["market"], p["symbol"])

    def _still_held(self, code: str) -> str:
        names = [g["symbol"] for g in self.guards.working(code) if g["gtt_id"]]
        return f" Upstox still holds the stop for {', '.join(names)}." if names else ""

    def _find_entry(self, row: dict, g: dict, overnight: bool, age: timedelta) -> OrderState | None:
        """The purchase inside an order that Upstox holds. None while there is nothing to follow yet."""
        if not g["gtt_id"]:
            found = self.guards.match(g)
            if len(found) == 1:
                self.guards._set(g, gtt_id=found[0].id, status="ACTIVE")
            elif found or overnight:
                self._stuck(row)
                return None
            elif age > LOOKUP_WAIT:
                # Its order may exist even if the held order isn't listed any more.
                if self.broker.find(row["market"], row["instrument_key"], "BUY", row["qty"], row["id"])[1]:
                    self._stuck(row)
                else:
                    self._not_placed(row, "The order never reached Upstox")
                return None
            else:
                return None
        gtt = self.broker.gtt(g["gtt_id"])
        entry = gtt and gtt.entry
        if entry and entry.order_id:
            return self.broker.order(row["market"], entry.order_id)
        if entry and not entry.alive and entry.status != "completed":
            self._not_placed(row, entry.message or f"Upstox: order {entry.status}")
        elif overnight or age > LOOKUP_WAIT:
            self._stuck(row)
        return None

    def _check_order(self, row: dict) -> Exception | None:
        """Bring one open order up to date. Returns the problem if Upstox can't say."""
        market = MARKETS[row["market"]]
        overnight = row["session_day"] != market.local_date(self.clock()).isoformat()
        age = self.clock() - datetime.fromisoformat(row["created_at"])
        try:
            if row["status"] == "SENDING":
                g = self.store.one("SELECT * FROM guards WHERE id=?", row["id"])
                if g:
                    state, lookalikes = self._find_entry(row, g, overnight, age), []
                    if state is None:
                        return None
                else:
                    state, lookalikes = self.broker.find(row["market"], row["instrument_key"], row["side"],
                                                         row["qty"], row["id"])
                if state is None:
                    if overnight or lookalikes:
                        self._stuck(row)
                    elif age > LOOKUP_WAIT:
                        self._not_placed(row, "The order never reached Upstox")
                    return None
                self.store.run("UPDATE broker_orders SET status='WORKING', broker_id=?, updated_at=? WHERE id=? "
                               "AND status='SENDING'", state.broker_id, utcnow(), row["id"])
                row = {**row, "status": "WORKING", "broker_id": state.broker_id}
            else:
                state = self.broker.order(row["market"], row["broker_id"])
        except LoginNeeded as e:
            return e
        except BrokerRejected as e:
            if overnight:  # Upstox drops India orders at the end of the day
                self._stuck(row)
                return None
            return e
        except BrokerUnknown as e:
            return e
        if state.done:
            try:
                self._settle(row, state)
            except DataError as e:
                return e
        elif overnight:
            self._stuck(row)
        elif age > ORDER_LIFE or (row["side"] == "BUY" and self._entries_stopped(row)):
            self._try_cancel(row)
        return None

    def _entries_stopped(self, row: dict) -> bool:
        return not self.enters(row["market"]) or self.store.get(f"lock:{row['market']}") == row["session_day"]

    def _stuck(self, row: dict) -> None:
        self.store.alert(row["market"], f"stuck:{row['id']}",
                         f"Trabot can't confirm what happened to the order to {row['side'].lower()} {row['qty']:g} "
                         f"{row['symbol']}. Check it in Upstox, then enter what was filled under Orders sent to Upstox.", "ERROR")
        if not self.halted:
            self.halt(f"The outcome of a real {row['symbol']} order is unknown")

    # ── order results ───────────────────────────────────────────────────────
    def _settle(self, row: dict, state: OrderState) -> None:
        filled = min(state.filled, row["qty"])
        if filled <= 0 and state.status == "complete":
            raise DataError(f"Upstox says the {row['symbol']} order is complete but shows no filled quantity")
        if filled <= 0:
            self._not_placed(row, state.message or f"Upstox: order {state.status}")
            return
        if state.average_price <= 0:
            raise DataError(f"Upstox shows no fill price yet for {row['symbol']}")
        code, price = row["market"], round(state.average_price, 4)
        q = Quote(price, self.clock(), "Upstox fill")
        position = self.store.one("SELECT * FROM positions WHERE market=? AND symbol=?", code, row["symbol"])
        if row["side"] == "SELL" and not position:
            raise DataError(f"A {row['symbol']} sale filled, but Trabot holds no such position")
        with self.store.tx() as c:
            if c.execute(f"UPDATE broker_orders SET status='DONE', filled_qty=?, average_price=?, message=?, "
                         f"updated_at=? WHERE id=? AND {OPEN}",
                         (filled, price, state.message, utcnow(), row["id"])).rowcount != 1:
                return
            if row["side"] == "BUY":
                order = dict(c.execute("SELECT * FROM orders WHERE id=?", (row["order_id"],)).fetchone())
                fee = order_charges(code, "BUY", price, filled)
                c.execute("UPDATE orders SET status='FILLED', qty=?, note=?, updated_at=? WHERE id=?",
                          (filled, "" if filled >= row["qty"] - 1e-9 else f"Part filled: {filled:g} of {row['qty']:g}",
                           utcnow(), order["id"]))
                self._open_position(c, order, filled, price, fee, q, row["session_day"])
            else:
                self._book_sell(MARKETS[code], position, filled, price, q, row["reason"], ref=f":{row['id']}")
        for alert in (f"stuck:{row['id']}", f"{row['side'].lower()}:{row['symbol']}"):
            self.store.clear(code, alert)
        if row["side"] == "BUY":
            self._event_or_alert(code, "STOCKS_LIVE_BUY", {
                "market": code, "symbol": row["symbol"], "qty": filled, "price": price,
                "broker_id": state.broker_id}, entity_id=row["order_id"])

    def _not_placed(self, row: dict, message: str) -> None:
        """The order ended with nothing filled."""
        if "edis" in message.lower() or "tpin" in message.lower():
            message += " Turn on DDPI in your Upstox profile so Trabot can sell."
        with self.store.tx() as c:
            if c.execute(f"UPDATE broker_orders SET status='FAILED', message=?, updated_at=? WHERE id=? AND {OPEN}",
                         (message, self.clock().isoformat(), row["id"])).rowcount != 1:
                return
            c.execute("UPDATE orders SET status='REJECTED', note=?, updated_at=? WHERE id=? AND status='SENT'",
                      (message, utcnow(), row["order_id"]))
            # Nothing was sent if Upstox gave it no number. Otherwise the watcher makes sure its exits are gone.
            c.execute("UPDATE guards SET status='DONE', note='Not bought' WHERE id=? AND gtt_id IS NULL", (row["id"],))
        self.store.clear(row["market"], f"stuck:{row['id']}")
        if row["side"] == "SELL":
            self.store.alert(row["market"], f"sell:{row['symbol']}",
                             f"{row['symbol']} was NOT sold and is still held. {message}", "ERROR")
        else:
            self.store.alert(row["market"], f"buy:{row['symbol']}", f"{row['symbol']} was not bought. {message}")
        self._event_or_alert(row["market"], "STOCKS_LIVE_ORDER_FAILED", {
            "symbol": row["symbol"], "side": row["side"], "message": message}, entity_id=row["id"])

    # ── sending ─────────────────────────────────────────────────────────────
    def _key(self, market: Market, symbol: str) -> str:
        if market.code == "US":
            return f"US_EQ|{symbol}"
        key = self.data["IN"].keys().get(symbol)
        if not key:
            raise DataError(f"Upstox has no NSE instrument called {symbol}")
        return key

    def _near_close(self, market: Market) -> bool:
        return market.current_session(self.clock() + CLOSE_MARGIN) is None

    def _missing_shares(self, market: Market, p: dict) -> str | None:
        """Why Upstox disagrees with a position, if it holds fewer shares than Trabot expects."""
        held = self.broker.shares(market.code, self._key(market, p["symbol"]))
        if held >= p["qty"] - 1e-6 or self.clock() - datetime.fromisoformat(p["opened_at"]) < HOLDINGS_LAG:
            self.store.clear(market.code, f"shares:{p['symbol']}")
            return None
        return (f"Upstox holds {held:g} {p['symbol']} but Trabot expected {p['qty']:g}. If you sold some yourself, "
                "record that sale at the top of the Stocks tab.")

    def _manage(self, market: Market, p: dict, q: Quote | None) -> None:
        code, symbol = market.code, p["symbol"]
        if any(o["symbol"] == symbol for o in self.open_orders(code)):
            return  # an order for this stock is already at Upstox
        super()._manage(market, p, q)
        now = self.store.one("SELECT * FROM positions WHERE market=? AND symbol=?", code, symbol)
        if code != "IN" or not now or self._stale(q) or now["frozen"] or self.open_orders(code):
            return
        if q.price > self.stop_price(now) and not (now["target"] and q.price >= now["target"]):
            self._past_stop.pop(symbol, None)
        try:
            if g := self.guards.get(code, symbol):
                self.guards.follow_price(g, now, q.price)
            elif not self._near_close(market):
                self.guards.protect(market, now, q.price)
        except LoginNeeded:
            pass  # the login alert says so
        except DataError as e:  # Upstox keeps the stop it has, and Trabot's own keeps running
            log.warning("The %s stop at Upstox was not updated: %s", symbol, e)
            self.store.alert(code, f"guard:{symbol}", f"The {symbol} stop at Upstox wasn't updated: {e}", "WARN")

    def _explain_split(self, market: Market, p: dict, ratio: float, text: str) -> None:
        """With real shares you confirm the split, because only Upstox knows how many you now hold."""
        why = (f"{p['symbol']}: {text} That fits the price change. Check your holdings in Upstox, then confirm with "
               f"{ratio:g} new shares for each old one. Its stop is paused until then.")
        self.store.run("UPDATE positions SET frozen=? WHERE market=? AND symbol=?", why, market.code, p["symbol"])
        self.store.alert(market.code, f"frozen:{p['symbol']}", why, "ERROR")

    def _enter(self, market: Market, o: dict, q: Quote | None, day: str) -> None:
        if self.open_orders(market.code):  # one at a time, so cash and position limits always hold
            return self._wait(o, "Waiting: another real order is still open")
        super()._enter(market, o, q, day)

    def _buy(self, market: Market, o: dict, q: Quote, day: str, price: float, qty: float) -> None:
        code, symbol = market.code, o["symbol"]
        if self._near_close(market):
            return self._wait(o, "Waiting: too close to the end of the session")
        sent = self.store.one("SELECT COUNT(*) n FROM broker_orders WHERE side='BUY' AND created_at>=?",
                              (self.clock() - timedelta(hours=24)).isoformat())["n"]
        if sent >= self.max_buys_per_day:
            return self._reject(o, f"Server limit of {self.max_buys_per_day} real buy orders in 24 hours reached")
        tick = (self.data["IN"].tick(symbol) or 0.05) if code == "IN" else (0.01 if price >= 1 else 0.0001)
        # Round up to a valid price step, but never above the limit that was approved.
        limit = round(min(math.ceil(price / tick - 1e-9), math.floor(o["limit_price"] / tick + 1e-9)) * tick, 4)
        value = qty * limit
        if value * self.fx_rate(code) > self.max_order_inr:
            return self._reject(o, f"Above the server's limit of ₹{self.max_order_inr:,.0f} for one real order")
        for p in self.store.all("SELECT * FROM positions WHERE market=?", code):
            problem = self._missing_shares(market, p)
            if problem and self.guards.get(code, p["symbol"]):  # Upstox may have sold it just now
                return self._wait(o, f"Waiting: checking whether Upstox sold {p['symbol']}")
            if problem:
                self.store.alert(code, f"shares:{p['symbol']}", problem, "ERROR")
                return self.halt(f"{p['symbol']} share count doesn't match Upstox")
        funds, need = self.broker.funds(code), value + order_charges(code, "BUY", limit, qty)
        if funds < need:
            return self._wait(o, f"Waiting: Upstox has {funds:,.2f} {market.currency} ready, "
                                 f"this trade needs {need:,.2f}")
        self._send(market, "BUY", symbol, qty, limit, o["rationale"], day, o,
                   self.guards.for_buy(symbol, limit, self._distance(o, limit)) if code == "IN" else None)

    def _sell(self, market: Market, p: dict, q: Quote, reason: str) -> None:
        """Send a market order for the whole position. It stays open until Upstox confirms the sale."""
        code, symbol = market.code, p["symbol"]
        g = self.guards.get(code, symbol)
        if g and g["status"] == "ACTIVE" and g["gtt_id"] and not p["exit_reason"] and (
                reason.startswith("Stop hit") or (g["target"] and reason.startswith("Target reached"))):
            if self.clock() - self._past_stop.setdefault(symbol, self.clock()) < GUARD_WAIT:
                return  # Upstox acts on this price itself
        # Remember the reason, so the exit is finished even if the price recovers.
        self.store.run("UPDATE positions SET exit_reason=COALESCE(exit_reason,?) WHERE market=? AND symbol=?",
                       reason, code, symbol)
        last = self.store.one("SELECT updated_at FROM broker_orders WHERE market=? AND symbol=? AND side='SELL' "
                              "AND status='FAILED' ORDER BY updated_at DESC LIMIT 1", code, symbol)
        if last and self.clock() - datetime.fromisoformat(last["updated_at"]) < SELL_RETRY:
            return
        if self._near_close(market):
            self.store.alert(code, f"sell:{symbol}", f"{symbol} will be sold at the next open: too close to the "
                                                     "end of the session", "ERROR")
            return
        if g and not self.guards.release(market, g):
            return  # never sell while Upstox might sell too
        try:
            problem = self._missing_shares(market, p)
        except LoginNeeded:
            raise
        except DataError as e:  # a failed holdings check must not hold up a stop
            log.warning("Holdings not checked before selling %s: %s", symbol, e)
            problem = None
        if problem:
            self.store.alert(code, f"shares:{symbol}", problem, "ERROR")
            if not self.halted:
                self.halt(f"{symbol} share count doesn't match Upstox")
            return
        self._send(market, "SELL", symbol, p["qty"], None, reason, market.local_date(self.clock()).isoformat(), None)

    def _send(self, market: Market, side: str, symbol: str, qty: float, limit: float | None, reason: str,
              day: str, order: dict | None, exits: dict | None = None) -> None:
        """Send one order. exits is the stop and target that Upstox keeps for an Indian purchase."""
        code, key, tag = market.code, self._key(market, symbol), "tb" + uuid.uuid4().hex[:18]
        self.broker.session.token()  # no login: stop here, before anything is recorded
        intent = {"market": code, "symbol": symbol, "side": side, "qty": qty, "limit": limit, "reason": reason,
                  **(exits or {})}
        if order:
            self._event("STOCKS_LIVE_ORDER_SENDING", intent, entity_id=tag)  # raises: no audit, no entry
        else:
            self._event_or_alert(code, "STOCKS_LIVE_ORDER_SENDING", intent, entity_id=tag)
        now = self.clock().isoformat()
        try:
            with self.store.tx() as c:
                if order and (not self.enters(code) or c.execute(
                        "UPDATE orders SET status='SENT', qty=?, note='', updated_at=? WHERE id=? AND "
                        "status='APPROVED'", (qty, now, order["id"])).rowcount != 1):
                    return
                c.execute("INSERT INTO broker_orders (id,order_id,market,symbol,instrument_key,side,qty,limit_price,"
                          "status,reason,session_day,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,'SENDING',?,?,?,?)",
                          (tag, order and order["id"], code, symbol, key, side, qty, limit, reason, day, now, now))
                if exits:
                    Guards.record(c, tag, code, symbol, key, "BUY", qty, limit, exits, now)
        except sqlite3.IntegrityError:
            return  # another order for this stock is open
        row = self.store.one("SELECT * FROM broker_orders WHERE id=?", tag)
        try:
            if exits:
                g = self.guards.get(code, symbol)
                gtt_id = self.broker.place_gtt(key, side, qty, self.guards.legs(g, g["stop"], g["gap"]))
            else:
                broker_id = self.broker.place(code, key, side, qty, limit, tag)
        except BrokerRejected as e:
            self._not_placed(row, str(e))
            return
        except Exception as e:
            log.exception("Order %s has no clear answer", tag)
            self.store.alert(code, "broker", f"No clear answer for the {symbol} order, so Trabot is looking it up: {e}",
                             "ERROR")
            return
        if exits:  # the next check follows the purchase inside it
            self.guards._set(g, gtt_id=gtt_id, status="ACTIVE")
            self.store.clear(code, f"buy:{symbol}")
            if self._entries_stopped(row):  # halted while the order was on its way
                self.guards.cancel_entry(g)
            return
        self.store.run("UPDATE broker_orders SET status='WORKING', broker_id=?, updated_at=? WHERE id=? AND "
                       "status='SENDING'", broker_id, now, tag)
        self.store.clear(code, f"{side.lower()}:{symbol}")
        if order and self._entries_stopped(row):  # halted while the order was on its way
            self._try_cancel({**row, "broker_id": broker_id})

    # ── corrections by the user ─────────────────────────────────────────────
    def resolve_order(self, order_id: str, filled: float, price: float) -> None:
        """Record the outcome of an order that Trabot couldn't confirm, as shown in Upstox."""
        with self.lock:
            row = self.store.one(f"SELECT * FROM broker_orders WHERE id=? AND {OPEN}", order_id)
            if not row or not self.store.one("SELECT 1 FROM alerts WHERE code=?", f"stuck:{order_id}"):
                raise DeskError("That order doesn't need your input.")
            if not 0 <= filled <= row["qty"] or (filled > 0 and price <= 0):
                raise DeskError(f"Enter a quantity from 0 to {row['qty']:g} and the average price.")
            if MARKETS[row["market"]].round_quantity(filled) != filled:
                raise DeskError("Enter whole shares, or up to 4 decimals for US stocks.")
            self._event("STOCKS_LIVE_ORDER_RESOLVED", {"symbol": row["symbol"], "filled": filled, "price": price},
                        actor="user", entity_id=order_id)
            self._settle(row, OrderState(row["broker_id"] or "", "entered by you", filled, price, "Entered by you"))

    def record_outside_sale(self, code: str, symbol: str, qty: float, price: float) -> None:
        """Record shares the user sold in Upstox, so the books match again."""
        with self.lock:
            p = self._position(code, symbol)
            if any(o["symbol"] == symbol for o in self.open_orders(code)):
                raise DeskError("Wait until the open order for this stock has finished.")
            if not 0 < qty <= p["qty"] or price <= 0 or MARKETS[code].round_quantity(qty) != qty:
                raise DeskError(f"Enter a quantity up to {p['qty']:g} and the price you sold at.")
            self._event("STOCKS_LIVE_OUTSIDE_SALE", {"market": code, "symbol": symbol, "qty": qty, "price": price},
                        actor="user")
            self._book_sell(MARKETS[code], p, qty, price, Quote(price, self.clock(), "Entered by you"),
                            "Sold by you in Upstox", ref=f":{uuid.uuid4().hex}")
            self.store.clear(code, f"shares:{symbol}")
