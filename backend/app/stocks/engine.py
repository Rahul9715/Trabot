"""The desk: daily signal scan, order lifecycle, paper fills, exits and risk limits.

One cycle per market runs every few seconds. A cycle is safe to repeat, and safe
to interrupt at any point: each state change is one database transaction, and
every order carries a unique key so the same signal can't be traded twice.

Order lifecycle: PROPOSED -> APPROVED -> FILLED, or REJECTED / EXPIRED / CANCELLED.
SEMI mode waits for the user's approval; AUTO mode approves its own proposals.

Concurrency: self.lock serialises cycles, which wait on the network. User controls
don't take it, so a halt always works at once. They are safe because each one is
a database transaction, and a fill only goes through while its order is APPROVED.

Protecting open positions always comes first. Turning the desk off, a halt or a
daily loss lock stops new entries, but exits keep running.
"""
from __future__ import annotations

from bisect import bisect_right
from time import monotonic
import json
import logging
import threading
import uuid
from datetime import date, datetime, time, timedelta, timezone

from ..audit import record_event
from .costs import order_charges
from . import chances, events, fund, holidays, lessons, selector, tryouts
from .data import DataError, Quote
from .markets import MARKETS, CalendarError, Market, Session
from .settings import MAX_DRAWDOWN_SHARE, DeskSettings
from .sizing import size_position
from .store import Store, utcnow
from .strategies import (STRATEGIES, TARGET_R, Entry, find_entry, market_healthy, names_for, raise_stop, should_exit, sma,
                         trailing_stop)

log = logging.getLogger("trabot.stocks")

ENTRY_DELAY = timedelta(minutes=5)      # let the opening auction settle
ENTRY_WINDOW = timedelta(minutes=60)    # signals are for the open; a late fill is a different trade
SCAN_DELAY = timedelta(minutes=30)      # after the close
SCAN_RETRY = timedelta(minutes=15)
QUOTE_MAX_AGE = timedelta(seconds=120)
FX_MAX_AGE = timedelta(days=5)          # covers a long weekend
FX_REFRESH = timedelta(hours=6)
STOPS_BACK_ON = time(8)                # India time: after the US close and before the India open
JUMP = 0.30                             # a bigger move than this looks like a split
ADJUSTED = 0.08                         # the previous close changed by this much overnight: a split or bonus
ADJUSTED_RETRY = timedelta(minutes=5)   # after a failed look at one stock's own bars
MIN_COVERAGE = 0.8                      # share of the watchlist that must have a complete bar
WARM_BATCH = 60                         # stocks read per cycle, so stops are never left waiting
CATCH_UP_SECONDS = 10                   # work on missed evenings in one cycle
LOGGED = 20                             # a strategy's best signals each evening that count as potential trades
SETTLE_DAYS = 28                        # before a potential trade teaches anything. Stops come early and gains late
WARMUP = max(s.warmup for s in STRATEGIES.values())
LIST_WAIT = timedelta(hours=2)          # how long the scanner may take before it counts as a problem


class DeskError(ValueError):
    """The request can't be carried out in the current state."""


class Desk:
    book = "PAPER"  # live.py overrides this, and how orders are executed
    default_universe = "ALL"
    runs_tryouts = True
    source = "STOCKS"
    buys_funds = True

    def __init__(self, store: Store, data: dict, fx, clock=lambda: datetime.now(timezone.utc)):
        self.store, self.data, self.fx, self.clock = store, data, fx, clock
        self.lock = threading.RLock()
        self.traded_elsewhere = lambda code: False  # live.py sets this, so a market is in one book at a time
        self.liquid = None  # api.py sets this: (market, day) -> every liquid stock, or None if not ready yet
        with store._connection() as c:
            c.executescript(chances.SCHEMA)
        self._next_scan: dict[str, datetime] = {}
        self._looked: dict[tuple, tuple] = {}
        self.events = events.Watch(store, data, clock)
        holidays.load(store)
        self._next_fx = datetime.min.replace(tzinfo=timezone.utc)
        saved = store.get("settings")
        if self.book == "PAPER" and saved and not store.get("auto_strategy"):
            # Settings saved before automatic choice existed. On paper it replaces the old pick once.
            for code in MARKETS:
                saved[code]["strategy"] = "AUTO"
            store.put("settings", saved)
        if self.book == "PAPER":
            store.put("auto_strategy", True)
        problems = store.reconcile()
        if problems:
            # The one halt that paper money makes by itself: damaged records would also teach it wrong lessons.
            self.halt(why := "Saved positions don't match the fill history: " + "; ".join(problems))
            self.store.alert("IN", "records", why, "ERROR")

    def _event(self, kind: str, payload: dict, **extra) -> None:
        record_event(kind, {"book": self.book, **payload}, **extra)

    # ── settings and controls ───────────────────────────────────────────────
    @property
    def settings(self) -> DeskSettings:
        saved = self.store.get("settings") or DeskSettings().model_dump()
        for code in MARKETS:
            saved[code]["universe"] = saved[code].get("universe") or self.default_universe
        if 0 < saved.get("target_r", 0) < 1:  # an older version allowed this; it must not stop the desk from loading
            saved["target_r"] = 1.0
        return DeskSettings.model_validate(saved)

    def update_settings(self, changes: dict) -> DeskSettings:
        with self.store.tx():
            old, new = self.settings, self.settings.patched(changes)
            # Only when the fall changes or capital goes down, so a value saved by an older version blocks nothing else.
            loosened = new.max_drawdown != old.max_drawdown or any(
                new.market(c).capital < old.market(c).capital for c in MARKETS)
            if loosened and new.max_drawdown > (most := self.most_drawdown(new)):
                raise ValueError(f"The largest fall can't be more than ₹{most:,.0f}, which is "
                                 f"{MAX_DRAWDOWN_SHARE:.0%} of the {'capital on real money' if self.book == 'LIVE' else 'capital of both markets'}")
            self.store.put("settings", new.model_dump())
            for code in MARKETS:
                self._fund(code, new.market(code).capital)
                before, after = old.market(code), new.market(code)
                if not after.enabled and before.enabled:
                    self._cancel_open("New trades are off for this market", code)
                elif any(getattr(before, k) != getattr(after, k) for k in ("strategy", "universe", "symbols")):
                    self._cancel_open("Your choice of strategy or stocks changed", code)  # the scan below plans again
                if after != before or any(getattr(old, k) != getattr(new, k) for k in ("max_cost_to_risk", "max_stop_loss_pct")):
                    self._rescan(code)
            if new.mode == "SEMI" and old.mode == "AUTO":
                self._set_status("APPROVED", "PROPOSED", "Switched to approval mode")
            elif new.mode == "AUTO" and old.mode == "SEMI" and self.book == "PAPER":
                # Real trades that were already waiting still need your approval.
                self._set_status("PROPOSED", "APPROVED", "Switched to automatic mode")
            # Last, so a refused change isn't recorded. If this fails, nothing above is kept.
            self._event("STOCKS_SETTINGS_CHANGED", {"changes": changes}, actor="user")
            return new

    def _capital_markets(self) -> list[str]:
        return list(MARKETS)

    def most_drawdown(self, settings: DeskSettings | None = None) -> float:
        """The largest fall that may be set as the overall halt."""
        s = settings or self.settings
        return MAX_DRAWDOWN_SHARE * sum(s.market(c).capital for c in self._capital_markets())

    @property
    def is_on(self) -> bool:
        return bool(self.store.get("on", False))

    def enters(self, code: str) -> bool:
        """Whether this book may open new trades in a market."""
        return self.is_on and not self.halted and not self.traded_elsewhere(code)

    @property
    def halted(self) -> str | None:
        return self.store.get("halt")

    def switch(self, on: bool, by: str = "user") -> None:
        if on and self.halted:
            raise DeskError("The desk is halted. Clear the halt first.")
        if on:
            self._event("STOCKS_DESK_ON", {}, actor=by)
        with self.store.tx():
            if on and self.halted:
                raise DeskError("The desk was halted just now.")
            self.store.put("on", on)
            if on:
                for code in MARKETS:
                    self._rescan(code)
            else:
                self._cancel_open("Desk turned off")
        if not on:
            self._event("STOCKS_DESK_OFF", {}, actor="user")

    @property
    def stops_off_until(self) -> str | None:
        """When stop-losses come back on, if you turned them off. None while they are on."""
        until = self.store.get("stops_off_until")
        return until if until and self.clock() < datetime.fromisoformat(until) else None

    def set_stops(self, on: bool) -> None:
        """Turn stop-losses on, or off until 8 AM India time. Rule exits, sales by you and limits aren't affected."""
        if on:
            self.store.put("stops_off_until", None)
            self._event_or_alert("IN", "STOCKS_STOPS_ON", {}, actor="user")
            return
        now = self.clock().astimezone(MARKETS["IN"].tz)
        until = datetime.combine(now.date(), STOPS_BACK_ON, now.tzinfo)
        if until <= now:
            until += timedelta(days=1)
        self._event("STOCKS_STOPS_OFF", {"until": until}, actor="user")
        with self.lock, self.store.tx():
            self.store.put("stops_off_until", until.isoformat())
            # Also drop a stop sale that hasn't been sent, for example while waiting to retry.
            self.store.run("UPDATE positions SET exit_reason=NULL WHERE exit_reason LIKE 'Stop hit%'")

    def stop_price(self, p: dict) -> float:
        """The trailing stop, or the maximum stop-loss if that is closer. Both are measured from the highest price
        since the purchase (high_close), so they only move up."""
        return max(p["stop"], p["high_close"] * (1 - self.settings.max_stop_loss_pct / 100))

    def _rescan(self, code: str) -> None:
        """Repeat the latest scan, so a change applies to the next session instead of the one after."""
        self.store.run("DELETE FROM scans WHERE market=? AND session_day="
                       "(SELECT MAX(session_day) FROM scans WHERE market=?)", code, code)
        self._next_scan.pop(code, None)

    def halt(self, reason: str) -> None:
        with self.store.tx():
            self.store.put("halt", reason)
            self.store.put("on", False)
            self._cancel_open("Desk halted")
        try:
            self._event("STOCKS_DESK_HALTED", {"reason": reason})
        except Exception:
            log.exception("The halt is active, but it could not be written to the audit ledger")

    def clear_halt(self) -> None:
        """Clear a halt. P&L history is kept, and the desk stays off until it is switched on."""
        problems = self.store.reconcile()
        if problems:
            raise DeskError("Can't clear the halt: " + "; ".join(problems))
        self._event("STOCKS_HALT_CLEARED", {"was": self.halted}, actor="user")
        with self.store.tx():
            self.store.put("halt", None)
            self.store.clear("IN", "records")
            self.store.put("peak_trading_pnl", self.total_pnl())

    def _cancel_open(self, note: str, code: str | None = None) -> None:
        self._set_status("PROPOSED", "CANCELLED", note, code)
        self._set_status("APPROVED", "CANCELLED", note, code)

    def _set_status(self, old: str, new: str, note: str, code: str | None = None) -> None:
        self.store.run("UPDATE orders SET status=?, asked=(status='PROPOSED'), note=?, updated_at=? "
                       "WHERE status=? AND market=COALESCE(?,market)", new, note, utcnow(), old, code)

    def decide(self, order_id: str, approve: bool) -> dict:
        order = self.store.one("SELECT * FROM orders WHERE id=?", order_id)
        if not order:
            raise DeskError("That order doesn't exist.")
        if approve and not self.enters(order["market"]):
            raise DeskError("This book isn't taking new trades in that market. Turn the desk on first.")
        if approve and not self.settings.market(order["market"]).enabled:
            raise DeskError("Looking for new trades is off for that market. Turn it on in the limits first.")
        if approve and self.store.get(f"lock:{order['market']}") == order["session_day"]:
            raise DeskError("The daily loss limit was reached, so there are no new trades in that market today.")
        self._event("STOCKS_ORDER_APPROVED" if approve else "STOCKS_ORDER_DECLINED",
                     {"symbol": order["symbol"]}, actor="user", entity_id=order_id)
        # An approved order can still be declined until it fills.
        allowed = ("PROPOSED",) if approve else ("PROPOSED", "APPROVED")
        changed = self.store.run(
            f"UPDATE orders SET status=?, note=?, updated_at=? WHERE id=? AND status IN ({','.join('?' * len(allowed))})",
            "APPROVED" if approve else "REJECTED", "Approved by you" if approve else "Declined by you",
            utcnow(), order_id, *allowed)
        if not changed:
            raise DeskError(f"That order is already {order['status'].lower()}.")
        return self.store.one("SELECT * FROM orders WHERE id=?", order_id)

    def request_close(self, market: str, symbol: str) -> None:
        """Sell at the next fresh quote while the market is open."""
        if self._position(market, symbol)["frozen"]:
            raise DeskError("Confirm the suspected split first, so the sale uses the right share count.")
        self._event_or_alert(market, "STOCKS_CLOSE_REQUESTED", {"market": market, "symbol": symbol}, actor="user")
        self.store.run("UPDATE positions SET exit_reason='Closed by you' WHERE market=? AND symbol=?",
                       market, symbol)

    def resolve_split(self, market: str, symbol: str, ratio: float, by: str = "user") -> None:
        """Unfreeze a position after a suspected split. ratio is new shares per old share; 1 means no split."""
        with self.lock:
            p = self._position(market, symbol)
            if not p["frozen"]:
                raise DeskError("That position isn't frozen.")
            if not 0.01 <= ratio <= 100:
                raise DeskError("The split ratio must be between 0.01 and 100.")
            qty = MARKETS[market].round_quantity(p["qty"] * ratio)
            if qty <= 0:
                raise DeskError("That ratio leaves no whole shares.")
            price = self.store.get(f"suspect:{market}:{symbol}", p["mark"])
            self._event("STOCKS_SPLIT_RESOLVED", {"market": market, "symbol": symbol, "ratio": ratio}, actor=by)
            with self.store.tx() as c:
                c.execute("UPDATE positions SET qty=?, entry=entry/?, stop=stop/?, high_close=high_close/?, "
                          "target=target/?, last_close=?, mark=?, frozen=NULL WHERE market=? AND symbol=?",
                          (qty, ratio, ratio, ratio, ratio, price, price, market, symbol))
                if qty != p["qty"]:
                    c.execute("INSERT INTO splits (market,symbol,qty_delta,ratio,at) VALUES (?,?,?,?,?)",
                              (market, symbol, qty - p["qty"], ratio, utcnow()))
            self.store.put(f"checked:{market}:{symbol}", MARKETS[market].local_date(self.clock()).isoformat())
            self.store.clear(market, f"frozen:{symbol}")

    def _position(self, market: str, symbol: str) -> dict:
        p = self.store.one("SELECT * FROM positions WHERE market=? AND symbol=?", market, symbol)
        if not p:
            raise DeskError(f"There is no open {symbol} position.")
        return p

    # ── money ───────────────────────────────────────────────────────────────
    def fx_rate(self, code: str) -> float | None:
        """Rupees per unit of the market's currency. None until a rate has been fetched."""
        if MARKETS[code].currency == "INR":
            return 1.0
        saved = self.store.get("fx")
        return saved["rate"] if saved else None

    def _fx_fresh(self, code: str) -> bool:
        if MARKETS[code].currency == "INR":
            return True
        saved = self.store.get("fx")
        return bool(saved) and self.clock().date() - datetime.fromisoformat(saved["day"]).date() <= FX_MAX_AGE

    def fresh_fx(self, code: str) -> float | None:
        return self.fx_rate(code) if self._fx_fresh(code) else None

    def _refresh_fx(self) -> None:
        now = self.clock()
        if now < self._next_fx:
            return
        try:
            rate, day = self.fx.usd_inr()
        except Exception as e:
            self._next_fx = now + timedelta(minutes=10)
            self.store.alert("US", "fx", f"USD/INR rate not updated: {e}")
            return
        self._next_fx = now + FX_REFRESH
        self.store.put("fx", {"rate": rate, "day": day.isoformat(), "source": "Frankfurter"})
        self.store.clear("US", "fx")

    def _fund(self, code: str, target_inr: float) -> None:
        """Move paper money in or out so net funding matches the capital setting."""
        rate = self.fx_rate(code)
        if rate is None:
            return  # funded on the first cycle that has a rate
        diff = target_inr - self.store.funded(code)[1]
        if abs(diff) < 0.01:
            return
        today = MARKETS[code].local_date(self.clock()).isoformat()
        if diff < 0 and self.store.cash(code, today) < -diff / rate:
            raise DeskError(f"Can't lower {MARKETS[code].name} capital: the money is in open positions or unsettled.")
        self.store.run("INSERT INTO cash (market,kind,amount,inr,settles_on,at) VALUES (?,'FUND',?,?,?,?)",
                       code, diff / rate, diff, today, utcnow())

    def account(self, code: str) -> dict:
        """Equity and P&L in local currency, with open positions valued at their last known price."""
        market, s = MARKETS[code], self.store
        held = s.all("SELECT * FROM positions WHERE market=?", code)
        cash = s.cash(code)
        equity = cash + sum(p["qty"] * p["mark"] for p in held)
        funded, funded_inr = s.funded(code)
        rate = self.fx_rate(code)
        return {"currency": market.currency, "cash": cash,
                "settled_cash": s.cash(code, market.local_date(self.clock()).isoformat()),
                "equity": equity, "pnl": equity - funded, "funded": funded, "fx": rate,
                "pnl_inr": (equity - funded) * rate if rate else 0.0,  # from trading alone
                "currency_inr": funded * rate - funded_inr if rate else 0.0,  # from the dollar rate moving since the money went in
                "equity_inr": equity * rate if rate else None}

    def total_pnl(self) -> float:
        """What trading made in rupees. The dollar rate is left out, so it can't halt trading or hide a loss."""
        return sum(self.account(c)["pnl_inr"] for c in MARKETS)

    def currency_pnl(self) -> float:
        return sum(self.account(c)["currency_inr"] for c in MARKETS)

    def _peak(self) -> float:
        saved = self.store.get("peak_trading_pnl")
        if saved is None:  # an older version's peak also counted the dollar rate
            saved = max(0.0, self.store.get("peak_pnl", 0.0) - max(0.0, self.currency_pnl()))
        return saved

    def day_pnl(self, code: str, day: str) -> float:
        """P&L since the previous session's close, local currency."""
        prev = self.store.one("SELECT pnl FROM equity WHERE market=? AND session_day<? "
                              "ORDER BY session_day DESC LIMIT 1", code, day)
        return self.account(code)["pnl"] - (prev["pnl"] if prev else 0.0)

    # ── the cycle ───────────────────────────────────────────────────────────
    def cycle(self, code: str) -> None:
        """One pass over a market. Raises nothing: failures become alerts."""
        market = MARKETS[code]
        with self.lock:
            self.store.put(f"heartbeat:{code}", self.clock().isoformat())
            if code == "US":
                self._refresh_fx()
            try:
                self._fund(code, self.settings.market(code).capital)
                missing = self.data[code].configured()
                if missing:
                    self.store.alert(code, "setup", missing, "SETUP")
                    return
                self.store.clear(code, "setup")
                holidays.refresh(self.store, self.data[code], code, self.clock())
                session = market.current_session(self.clock())
                self.store.clear(code, "calendar")
            except CalendarError as e:
                self.store.alert(code, "calendar", str(e), "ERROR")
                return
            except Exception as e:
                self._fail(code, "cycle", e)
                return
            self.store.clear(code, "cycle")
            # Separate steps, so a failed scan can never stop position protection.
            for name, step in (("quotes", lambda: self._trade(market, session) if session else None),
                               ("scan", lambda: self._scan_if_due(market)),
                               ("orders", lambda: self._expire(market)),
                               ("events", lambda: self._read_events(code))):
                try:
                    if step() is not False:  # False: still waiting to retry, so keep the alert
                        self.store.clear(code, name)
                except Exception as e:
                    self._fail(code, name, e)

    def _read_events(self, code: str) -> bool:
        held = [p["symbol"] for p in self.store.all("SELECT symbol FROM positions WHERE market=?", code)]
        keys = self.data[code].keys() if held and hasattr(self.data[code], "keys") else {}
        self.events.check(code, {s: keys.get(s, s) for s in held})
        return False  # it sets and clears its own warning

    def _fail(self, code: str, step: str, error: Exception) -> None:
        if not isinstance(error, DataError):
            log.exception("Stock desk step %s failed for %s", step, code)
        self.store.alert(code, step, str(error) or type(error).__name__, "ERROR")

    def _expire(self, market: Market) -> None:
        now, today = self.clock(), market.local_date(self.clock()).isoformat()
        for o in self.store.all("SELECT id, session_day FROM orders WHERE market=? AND status IN "
                                "('PROPOSED','APPROVED') AND session_day<=?", market.code, today):
            opened = market.session(datetime.fromisoformat(o["session_day"]).date()).open
            if now >= opened + ENTRY_WINDOW:
                self.store.run("UPDATE orders SET status='EXPIRED', updated_at=?, note=CASE note WHEN '' THEN "
                               "'Entry window passed' ELSE note END WHERE id=? AND status IN ('PROPOSED','APPROVED')",
                               utcnow(), o["id"])

    # ── scan: completed daily bars -> stops, exits, proposals ───────────────
    def _scan_if_due(self, market: Market) -> bool | None:
        now, done = self.clock(), market.last_completed(self.clock())
        if now < done.close + SCAN_DELAY:
            return None
        if now < self._next_scan.get(market.code, now):
            return False
        if self.store.one("SELECT 1 FROM scans WHERE market=? AND session_day=?", market.code, done.day.isoformat()):
            return None
        self._next_scan[market.code] = now + SCAN_RETRY
        settings = self.settings
        symbols = self._symbols(market, done)
        if symbols is None:
            self._next_scan.pop(market.code)
            return False
        if self.runs_tryouts and self.settings.market(market.code).universe == "ALL":
            try:
                if self._catch_up(market, done, symbols):
                    self._next_scan.pop(market.code)
                    return False
            except Exception:  # the record can wait; stops and exits can't
                log.exception("Catching up the try-outs failed for %s", market.code)
        planned = self._scan(market, done, symbols, settings)
        self._next_scan.pop(market.code, None)
        return None if planned else False

    def _symbols(self, market: Market, done: Session) -> list[str] | None:
        """The stocks to scan, or None to look again on the next cycle."""
        code, cfg = market.code, self.settings.market(market.code)
        if cfg.universe == "LIST":
            return cfg.symbols
        if not self.liquid:
            raise DataError("The Scanner is off, so there is no list of all stocks. Choose your own list instead.")
        symbols = self.liquid(code, done.day)
        if symbols is None:
            if self.clock() > done.close + SCAN_DELAY + LIST_WAIT:
                raise DataError("Waiting for the Scanner to read every stock. Check the Scanner tab.")
            return None
        warm = getattr(self.data[code], "warm", None)
        if warm:
            held = [p["symbol"] for p in self.store.all("SELECT symbol FROM positions WHERE market=?", code)]
            if warm([*held, *self._tried(code), *self._followed(code), *symbols], self._first_bar(done), done.day, WARM_BATCH):
                return None
        return symbols

    @staticmethod
    def _first_bar(done: Session):
        return done.day - timedelta(days=int(max(s.warmup for s in STRATEGIES.values()) * 1.6) + 20)

    # ── automatic strategy choice: try-outs -> records -> ranked strategies or cash ──
    def _tried_state(self, code: str, name: str) -> dict | None:
        """A try-out's saved state. One saved before wins and losses were kept starts again and catches up."""
        saved = self.store.get(f"tryout:{code}:{name}")
        return saved if saved and saved.get("version") == tryouts.VERSION else None

    def _tryout(self, code: str, name: str) -> tryouts.Tryout | fund.FundTryout:
        if STRATEGIES[name].fund:
            return fund.FundTryout(tryouts.VERSION, self._tried_state(code, name))
        return tryouts.Tryout(code, name, self._tried_state(code, name))

    def _tried(self, code: str) -> list[str]:
        """Stocks the try-outs still need prices for."""
        return [s for name in names_for(code) for s in self._tryout(code, name).symbols]

    # ── potential trades: every one is logged, followed to its end and learned from ──
    def _followed(self, code: str) -> list[str]:
        """Stocks whose potential trades haven't ended."""
        return [x["symbol"] for x in self.store.all("SELECT DISTINCT symbol FROM chances WHERE source=? AND market=? AND "
                                                    "status IN ('WAITING','OPEN')", self.source, code)]

    def lessons(self, code: str) -> dict[str, dict]:
        """What Trabot has learned about a market. It starts with what past prices taught it."""
        return self.store.get(f"lessons:{code}") or lessons.shipped().get(code, {}).get("lessons", {})

    @staticmethod
    def _rules(code: str, strategy: str, target_r: float = TARGET_R) -> chances.Rules:
        s = STRATEGIES[strategy]
        return chances.Rules(lambda bars, stop, high, opened: (*trailing_stop(bars, s, stop, high), should_exit(bars, s, opened)),
                             lambda side, price, qty: order_charges(code, side, price, qty), target_r)

    def _follow(self, market: Market, done: Session, bars: dict) -> list[dict]:
        """Every unfinished potential trade, moved on to this session. Worked out before the transaction."""
        return [chances.follow(x, [b for b in bars.get(x["symbol"]) or [] if b.day <= done.day], done.day,
                               self._rules(market.code, x["strategy"], self.settings.target_r))
                for x in self.store.all("SELECT * FROM chances WHERE source=? AND market=? AND status IN ('WAITING','OPEN') "
                                        "AND signal_day<?", self.source, market.code, done.day.isoformat())]

    @staticmethod
    def _traits(e: Entry, bars: list, breadth: float, place: int) -> dict:
        return {"swing": round(e.atr / e.close, 4), "above": round(e.close / sma(bars, 200) - 1, 4),
                "breadth": round(breadth, 4), "place": place}

    def _screen(self, code: str, found: dict[str, list], bars: dict, breadth: float) -> tuple[dict, dict]:
        """(signals left after the lessons in use, {(strategy, symbol): lesson} for the ones they skip)."""
        state, kept, skipped = self.lessons(code), {}, {}
        for n, signals in found.items():
            if not any(state.get(f"{n}:{x}", {}).get("status") == "USED" for x in lessons.TRAITS):
                kept[n] = signals
                continue
            kept[n] = []
            for place, (s, e) in enumerate(signals, 1):
                lesson = lessons.skipped_by(state, n, self._traits(e, bars[s], breadth, place))
                if lesson:
                    skipped[n, s] = lesson
                else:
                    kept[n].append((s, e))
        return kept, skipped

    def _log_chances(self, c, market: Market, cfg, day: str, nxt: Session, found: dict, bars: dict, breadth: float,
                     reasons) -> None:
        """Log each strategy's best signals with the reason for skipping them. reasons(strategy, symbol) -> (code, note).

        A stock that shows up again while its last potential trade is still being followed isn't a new one,
        unless it is planned for a real or paper order this time.
        """
        code, account, rate = market.code, self.account(market.code), self.fx_rate(market.code)
        c.execute("DELETE FROM chances WHERE source=? AND market=? AND signal_day=?", (self.source, code, day))  # a repeat scan
        going = {(x["strategy"], x["symbol"]) for x in self.store.all(
            "SELECT strategy, symbol FROM chances WHERE source=? AND market=? AND status IN ('WAITING','OPEN')", self.source, code)}
        for n, signals in found.items():
            for place, (symbol, e) in enumerate(signals, 1):
                reason, note = reasons(n, symbol)
                again = (n, symbol) in going
                if reason != "PLANNED" and (again or place > LOGGED):
                    continue
                stop = min(e.stop_distance, e.close * self.settings.max_stop_loss_pct / 100)
                value = min(cfg.risk_per_trade / rate / stop * e.close, max(account["equity"], 0) / cfg.max_positions)
                if value <= 0:
                    value = cfg.capital / rate / cfg.max_positions
                chances.add(c, source=self.source, market=code, symbol=symbol, strategy=n, signal_day=day,
                            session_day=nxt.day.isoformat(), reason=reason, note=note, why=e.rationale, again=int(again),
                            traits=_json({**self._traits(e, bars[symbol], breadth, place), "weak": breadth < 0.5}),
                            value=value, stop_distance=stop, limit_price=e.limit, mark=e.close,
                            ref=f"{code}:{symbol}:{day}:BUY" if reason == "PLANNED" else None)

    def _learn(self, market: Market, today) -> None:
        """Test the lessons on every potential trade so far. A change is written to the audit ledger first, or not made."""
        code, old = market.code, self.lessons(market.code)
        # A trade that was really made counts with its real result, unless you closed it yourself.
        rows = self.store.all("SELECT c.strategy, c.signal_day, c.traits, COALESCE((SELECT SUM(t.net)/SUM(t.entry*t.qty)*"
                              "COALESCE(c.entry,c.limit_price)/c.stop_distance FROM trades t WHERE c.ref IS NOT NULL AND t.market=c.market AND t.symbol=c.symbol "
                              "AND t.strategy=c.strategy AND substr(t.opened_at,1,10)=c.session_day AND t.reason!='Closed by you' "
                              "AND NOT EXISTS (SELECT 1 FROM positions p WHERE p.market=t.market AND p.symbol=t.symbol AND "
                              "p.opened_at=t.opened_at)), c.risked) risked FROM chances c WHERE c.source=? AND c.market=? AND "
                              "c.again=0 AND c.signal_day<=?", self.source, code,
                              (today - timedelta(days=SETTLE_DAYS)).isoformat())
        seen = [lessons.Seen(x["strategy"], date.fromisoformat(x["signal_day"]), x["risked"], t["weak"], t)
                for x in rows if x["risked"] is not None and x["strategy"] in STRATEGIES for t in [json.loads(x["traits"])]]
        new, changes = lessons.learn(old, seen, today)
        if changes:
            self._event("STOCKS_LESSONS_CHANGED", {"market": code, "changes": changes})
        if new != old:
            with self.store.tx():
                self.store.put(f"lessons:{code}", new)
                self.store.put(f"lesson_log:{code}", [*changes, *self.store.get(f"lesson_log:{code}", [])][:50])

    def _run_tryouts(self, market: Market, done: Session, bars: dict, signals: dict) -> None:
        """Move each try-out on to this session. They use every liquid stock, so they pause while you use your own list."""
        for name in names_for(market.code):
            t = self._tryout(market.code, name)
            for day in self._missed(market, done, t):  # only after a long gap, or if catching up failed
                t.step(day, lambda s: [b for b in bars.get(s) or [] if b.day <= day], None)
            t.step(done.day, bars.get, signals[name])
            self.store.put(f"tryout:{market.code}:{name}", t.s)

    def _missed(self, market: Market, done: Session, t: tryouts.Tryout) -> list:
        """Sessions before this one that a try-out hasn't followed. A new one starts where the shipped record ends."""
        since = t.s["day"] or selector.shipped().get(market.code, {}).get("through")
        if not since:
            return []
        out, day = [], market.next_session(datetime.fromisoformat(since).date()).day
        while day < done.day:
            out.append(day)
            day = market.next_session(day).day
        return out

    def _catch_up(self, market: Market, done: Session, symbols: list[str]) -> bool:
        """Replay evenings the server missed, a few on each cycle so stops aren't kept waiting. True while there are more.

        The signals are the ones the prices gave at the time. Only the list of liquid stocks is today's.
        """
        code, tries = market.code, {n: self._tryout(market.code, n) for n in names_for(market.code)}
        days = sorted({d for t in tries.values() for d in self._missed(market, done, t)})
        if not days:
            return False
        bars = self.data[code].daily_bars(list(dict.fromkeys([*self._tried(code), *symbols])), self._first_bar(done), done.day)
        days_of = {s: [b.day for b in x] for s, x in bars.items()}
        started = monotonic()
        for i, day in enumerate(days):
            if i and monotonic() - started > CATCH_UP_SECONDS:
                return True
            then = {s: x[:n] for s, x in bars.items() if (n := bisect_right(days_of[s], day))}
            ready = [(s, then[s]) for s in symbols if s in then and then[s][-1].day == day]
            # Too far back, there aren't enough earlier bars left to work out the signals.
            known = sum(len(x) >= WARMUP for _, x in ready) >= MIN_COVERAGE * max(1, len(symbols))
            healthy, breadth = market_healthy([x for _, x in ready]) if known else (False, 0.0)
            found = {n: self._signals(ready, n) if healthy else [] for n in tries}
            kept = self._screen(code, found, then, breadth)[0]
            with self.store.tx():
                for n, t in tries.items():
                    t.step(day, then.get, kept[n] if known else None)
                    self.store.put(f"tryout:{code}:{n}", t.s)
        return False

    @staticmethod
    def _signals(ready: list, name: str) -> list:
        found = [(s, e) for s, x in ready if (e := find_entry(x[-WARMUP:], STRATEGIES[name]))]
        return sorted(found, key=lambda x: -x[1].score)

    def choice(self, code: str, month: str) -> dict:
        """The strategies for new trades in a month, best first. Decided once, from the months before it, and then kept."""
        saved = self.store.get(f"choice:{code}")
        if saved and saved["month"] == month and {v["strategy"] for v in saved["verdicts"]} == set(names_for(code)):
            return saved
        past = selector.shipped().get(code, {})
        return selector.choose(code, {name: tryouts.record(code, past, name, self._tried_state(code, name))
                                      for name in names_for(code)}, month)

    def choice_view(self, code: str) -> dict:
        """The current choice, the record behind it and what each try-out holds, for the dashboard."""
        market = MARKETS[code]
        nxt = market.next_session(market.last_completed(self.clock()).day).day
        held = {}
        for name in names_for(code):
            t = self._tried_state(code, name) or {}
            held[name] = {"open": len(t.get("held", {})), "day": t.get("day")}
        return {**self.choice(code, nxt.isoformat()[:7]), "tryouts": held}

    def _choose(self, code: str, month: str) -> list[str]:
        new, saved = self.choice(code, month), self.store.get(f"choice:{code}")
        if new != saved:
            try:
                self._event("STOCKS_STRATEGY_CHOSEN", {"market": code, **new})
            except Exception:  # no ledger, no new trades; stops must still be updated
                log.exception("The strategy choice could not be written to the audit ledger")
                self.store.alert(code, "audit", "The strategy choice was not written to the audit ledger, so no new "
                                                "trades were proposed", "ERROR")
                return []
            self.store.put(f"choice:{code}", new)
        return new["order"]

    def _scan(self, market: Market, done: Session, symbols: list[str], settings: DeskSettings) -> bool:
        """False if your settings changed while prices were read. The next cycle then plans again with the new ones."""
        code, cfg = market.code, settings.market(market.code)
        held = {p["symbol"]: p for p in self.store.all("SELECT * FROM positions WHERE market=?", code)}
        tried = [*(self._tried(code) if cfg.universe == "ALL" and self.runs_tryouts else []), *self._followed(code)]
        if code == "IN" and self.buys_funds and cfg.strategy in ("AUTO", fund.NAME):
            tried.append(fund.SYMBOL)
        wanted = list(dict.fromkeys([*held, *symbols]))
        bars = self.data[code].daily_bars(list(dict.fromkeys([*wanted, *tried])), self._first_bar(done), done.day)
        ready = {s: bars[s] for s in wanted if bars.get(s) and bars[s][-1].day == done.day}
        late = [s for s in wanted if s not in ready]
        # A stock with no price for the session before either is probably suspended or delisted. Waiting for it would
        # stop the trailing stops and exits of every other position.
        before = market.last_completed(done.open).day
        gone = [s for s in held if s in late and not (bars.get(s) and bars[s][-1].day >= before)]
        for s in held:
            if s in gone:
                self.store.alert(code, f"noprice:{s}", f"{s} has had no daily price since "
                                 f"{bars[s][-1].day if bars.get(s) else 'it was bought'}. It may be suspended or "
                                 "delisted, so its stop can't move. Check it with your broker.", "ERROR")
            else:
                self.store.clear(code, f"noprice:{s}")
        if any(s in late and s not in gone for s in held) or len(ready) < MIN_COVERAGE * (len(wanted) - len(gone)):
            raise DataError(f"Waiting for complete {done.day} prices for {', '.join(late[:8])}"
                            f"{' and more' if len(late) > 8 else ''}")

        if self.fx_rate(code) is None:
            raise DataError("Waiting for a USD/INR rate")
        nxt = market.next_session(done.day)
        trying = self.runs_tryouts and cfg.universe == "ALL"
        healthy, breadth = market_healthy([ready[s] for s in symbols if s in ready])
        # Worked out before the transaction, which would keep the halt button waiting.
        logs = self.book == "PAPER" or self.enters(code)
        listed = [(s, ready[s]) for s in symbols if s in ready]
        found = {n: self._signals(listed, n) for n in (names_for(code) if trying or cfg.strategy == "AUTO" else [cfg.strategy])}
        if fund.NAME in found:
            found[fund.NAME] = self._fund_signal(code, bars, done, nxt)
            if found[fund.NAME]:
                ready[fund.SYMBOL] = bars[fund.SYMBOL]
        kept, taught = self._screen(code, found, ready, breadth)
        signals = {n: kept.get(n, []) if healthy or STRATEGIES[n].fund else [] for n in STRATEGIES}
        followed = self._follow(market, done, bars)
        with self.store.tx() as c:
            if self.settings != settings:
                return False
            for sym, p in held.items():
                if sym in ready:
                    self._update_position(c, market, p, ready[sym])
            self._record_benchmark(c, code, [ready[s] for s in symbols if s in ready])
            for x in followed:
                chances.save(c, x)
            if trying:
                self._run_tryouts(market, done, bars, signals)
            names = self._choose(code, nxt.day.isoformat()[:7]) if cfg.strategy == "AUTO" else [cfg.strategy]
            # In a weak market only a strategy that has learned to trade in one may, and only on paper.
            able = names if healthy else [n for n in names if STRATEGIES[n].fund or (
                self.book == "PAPER" and lessons.trades_when_weak(self.lessons(code), n))]
            self._leave_fund(c, code, cfg, nxt.day.isoformat()[:7])
            # Best strategy first, so the next one is only used for places the best one leaves empty.
            wants = [(s, e) for n in able for s, e in kept.get(n, []) if s not in held]
            outcome, decided = self._propose(c, market, cfg, wants, nxt) if names else ({
                "proposed": 0, "note": "Automatic choice: staying in cash, because no strategy has a good enough record"}, {})
            if names == [fund.NAME] and not self.buys_funds:
                outcome["note"] = "The choice is the Nifty 50 fund, which is only traded on paper for now"
            self._drop_unplanned(c, code, nxt.day.isoformat(), decided, outcome.get("note"))
            plans = self._plans(market, cfg, {n: [x for x in v if x[0] not in held] for n, v in signals.items()},
                                nxt.day.isoformat()[:7], names)
            if logs:
                why = {v["strategy"]: v["why"] for v in self.choice(code, nxt.day.isoformat()[:7])["verdicts"]}

                def reason(n: str, symbol: str) -> tuple[str, str]:
                    if (n, symbol) in decided:
                        return decided[n, symbol]
                    if not healthy and n not in able:
                        return "WEAK", f"Only {breadth:.0%} of stocks were in an uptrend. New trades need at least half"
                    if n not in names:
                        return ("RECORD", why[n]) if cfg.strategy == "AUTO" else (
                            "OTHER", f"You chose {STRATEGIES[cfg.strategy].label}, so other strategies are only watched")
                    if (n, symbol) in taught:
                        return "LESSON", f"Learned: {lessons.describe(taught[n, symbol])}"
                    return "HELD", "Already holding this stock"
                # The fund is always for sale, so it isn't a potential trade that was found or skipped.
                self._log_chances(c, market, cfg, done.day.isoformat(), nxt,
                                  {n: v for n, v in found.items() if not STRATEGIES[n].fund}, ready, breadth, reason)
            c.execute("INSERT INTO scans VALUES (?,?,?,?)", (code, done.day.isoformat(), utcnow(), _json({
                "checked": len(listed), "no_data": late[:20], "above_trend_pct": round(breadth * 100),
                "healthy": healthy, "signals": len(wants), "strategy": names[0] if names else None, "plans": plans,
                **outcome})))
        if trying:
            try:
                self._learn(market, done.day)
            except Exception:  # what it learned can wait for the next evening
                log.exception("Learning from potential trades failed for %s", code)
        return True

    def _fund_signal(self, code: str, bars: dict, done: Session, nxt: Session) -> list:
        """The fund can be bought every evening, but not again in a month in which it was sold."""
        sold = self.store.one("SELECT MAX(session_day) day FROM orders WHERE market=? AND strategy=? AND side='SELL'",
                              code, fund.NAME)["day"]
        if not self.buys_funds or (sold and sold[:7] == nxt.day.isoformat()[:7]):
            return []
        return fund.signal(bars.get(fund.SYMBOL), done.day)

    def _leave_fund(self, c, code: str, cfg, month: str) -> None:
        """A fund is held for as long as it is chosen, so it is sold at the next open when it no longer is."""
        chosen = self.choice(code, month)["order"] if cfg.strategy == "AUTO" else [cfg.strategy]
        if fund.NAME not in chosen:
            c.execute("UPDATE positions SET exit_reason=COALESCE(exit_reason,?) WHERE market=? AND strategy=?",
                      ("The Nifty 50 fund is no longer the choice", code, fund.NAME))

    def _record_benchmark(self, c, code: str, watchlist: list) -> None:
        """Save each session's average watchlist return, so score.py can compare the desk with holding."""
        saved = c.execute("SELECT MAX(session_day) FROM benchmark WHERE market=?", (code,)).fetchone()[0]
        moves: dict[str, list[float]] = {}
        for bars in watchlist:
            for i in range(len(bars) - 1, 0, -1):  # newest first, back to the last saved session
                day = bars[i].day.isoformat()
                if day <= saved if saved else i < len(bars) - 1:
                    break
                move = bars[i].close / bars[i - 1].close - 1
                if abs(move) <= JUMP:  # a bigger one is probably a split
                    moves.setdefault(day, []).append(move)
        c.executemany("INSERT INTO benchmark VALUES (?,?,?)",
                      [(code, day, sum(m) / len(m)) for day, m in moves.items()])

    def _update_position(self, c, market: Market, p: dict, bars: list) -> None:
        last = bars[-1].close
        if p["frozen"]:
            return
        if abs(last / p["last_close"] - 1) > JUMP:
            self._freeze(p, last)
            return
        strategy = STRATEGIES[p["strategy"]]
        opened = market.local_date(datetime.fromisoformat(p["opened_at"]))
        # Live prices already raise the stop. The bar adds highs that were missed, except from before the purchase.
        stop, high = raise_stop(p["stop"], p["high_close"], last if bars[-1].day <= opened else bars[-1].high)
        c.execute("UPDATE positions SET stop=?, high_close=?, last_close=?, exit_reason=COALESCE(exit_reason,?) "
                  "WHERE market=? AND symbol=?",
                  (stop, high, last, should_exit(bars, strategy, opened), market.code, p["symbol"]))

    def _sized(self, market: Market, cfg, e, account: dict):
        """Sized on total equity; settled cash is checked again when the order fills."""
        desk = self.settings
        return size_position(market, e.close, min(e.stop_distance, e.close * desk.max_stop_loss_pct / 100),
                             cfg.risk_per_trade / self.fx_rate(market.code), account["equity"],
                             self._most_value(cfg, account), desk.max_cost_to_risk, desk.slippage_bps)

    def _most_value(self, cfg, account: dict) -> float:
        """The most money in one trade, in local currency."""
        return account["equity"] / cfg.max_positions

    def _plans(self, market: Market, cfg, signals: dict, month: str, names: list[str]) -> list[dict]:
        """Each strategy's best trade for the next session, side by side. Only the ones in `names` may be traded.

        The chance of profit and the usual win and loss are what happened to the strategy's own past trades.
        """
        account, out = self.account(market.code), []
        for v in self.choice(market.code, month)["verdicts"]:
            plan = {"strategy": v["strategy"], "used": v["strategy"] in names, "symbol": None,
                    **{k: v[k] for k in ("chance", "average_win", "average_loss", "fall", "trades", "good")}}
            for symbol, e in signals.get(v["strategy"], [])[:20]:
                size = self._sized(market, cfg, e, account)
                if size.reason:
                    continue
                value = size.qty * e.close
                known = v["chance"] is not None
                typical = v["chance"] * (v["average_win"] or 0) + (1 - v["chance"]) * (v["average_loss"] or 0) if known else None
                plan.update(symbol=symbol, price=e.close, buy_below=round(e.limit, 2), qty=size.qty, value=round(value, 2),
                            stop=round(e.close - size.risk / size.qty, 2), risk=round(size.risk + size.cost, 2),
                            cost=round(size.cost, 2), expected=round(value * typical, 2) if known else None,
                            why=e.rationale)
                break
            out.append(plan)
        return out

    def _propose(self, c, market: Market, cfg, found: list, nxt: Session) -> tuple[dict, dict]:
        """Propose the best trades. Also returns the reason for each signal: {(strategy, symbol): (code, note)}."""
        def none(code: str, note: str) -> tuple[dict, dict]:
            return {"proposed": 0, "note": note}, {(e.strategy, s): (code, note) for s, e in found}

        if not cfg.enabled or not self.enters(market.code):
            note = "Desk or market is off, so no trades were proposed"
            return none("OFF", "This market is on real money, so paper trading is paused" if self.traded_elsewhere(market.code) else note)
        if self.clock() >= nxt.open + ENTRY_WINDOW:
            return none("OFF", "Entry window had already passed")
        staying = self.store.one("SELECT COUNT(*) n FROM positions WHERE market=? AND exit_reason IS NULL",
                                 market.code)["n"]
        if staying >= cfg.max_positions:
            return none("FULL", "All position slots are in use")
        desk, account, proposed, refused, decided, planned = self.settings, self.account(market.code), 0, {}, {}, set()
        for symbol, e in found:
            key = e.strategy, symbol
            if symbol in planned:
                decided[key] = "HELD", "Already planned with another strategy"
                continue
            if proposed >= 2 * cfg.max_positions:
                decided[key] = "FULL", "Better-ranked trades had already filled the plan for that session"
                continue
            size = self._sized(market, cfg, e, account)
            if size.reason:
                refused[symbol] = size.reason
                decided[key] = "COST", size.reason
                continue
            now = utcnow()
            proposed += c.execute(
                "INSERT INTO orders (id,idem_key,market,symbol,side,qty,limit_price,status,strategy,"
                "signal_day,session_day,stop_distance,score,rationale,created_at,updated_at) "
                "VALUES (?,?,?,?,'BUY',?,?,?,?,?,?,?,?,?,?,?) "
                # A repeat scan revives cancelled orders: after a switch-off, a halt or a change of settings. It
                # brings waiting ones up to date, but in approval mode never makes a trade larger than you approved.
                "ON CONFLICT(idem_key) DO UPDATE SET "
                # A real trade that was waiting for your approval when it was cancelled still needs it.
                "status=CASE WHEN orders.status!='CANCELLED' THEN orders.status "
                f"WHEN {int(self.book == 'LIVE')} AND COALESCE(orders.asked,1) THEN 'PROPOSED' ELSE excluded.status END, "
                "qty=CASE WHEN orders.status='APPROVED' AND excluded.status='PROPOSED' THEN MIN(orders.qty,excluded.qty) "
                "ELSE excluded.qty END, note='', "
                "limit_price=excluded.limit_price, strategy=excluded.strategy, stop_distance=excluded.stop_distance, "
                "score=excluded.score, rationale=excluded.rationale, updated_at=excluded.updated_at WHERE orders.status IN ('CANCELLED','PROPOSED','APPROVED')",
                (uuid.uuid4().hex, f"{market.code}:{symbol}:{e.signal_day}:BUY", market.code, symbol, size.qty,
                 round(e.limit, 2), "APPROVED" if desk.mode == "AUTO" else "PROPOSED", e.strategy,
                 e.signal_day.isoformat(), nxt.day.isoformat(), e.stop_distance, e.score, e.rationale,
                 now, now)).rowcount
            planned.add(symbol)
            decided[key] = "PLANNED", ""
        return {"proposed": proposed, "refused": dict(list(refused.items())[:10])}, decided

    @staticmethod
    def _drop_unplanned(c, code: str, day: str, decided: dict, note: str | None) -> None:
        """Cancel waiting trades that this scan no longer plans, so you can't approve numbers your limits refuse."""
        planned = {s for (_, s), (what, _) in decided.items() if what == "PLANNED"}
        why = {s: text for (_, s), (what, text) in decided.items() if what != "PLANNED" and text}
        for o in c.execute("SELECT id, symbol FROM orders WHERE market=? AND session_day=? AND side='BUY' AND status IN "
                           "('PROPOSED','APPROVED')", (code, day)).fetchall():
            if o["symbol"] not in planned:
                c.execute("UPDATE orders SET status='CANCELLED', asked=(status='PROPOSED'), note=?, updated_at=? WHERE id=?",
                          (why.get(o["symbol"]) or note or "No longer planned with your current settings", utcnow(), o["id"]))

    # ── trading: fresh quotes -> marks, exits, entries, limits ──────────────
    def _trade(self, market: Market, session: Session) -> None:
        code, day = market.code, session.day.isoformat()
        held = self.store.all("SELECT * FROM positions WHERE market=?", code)
        now = self.clock()
        in_window = session.open + ENTRY_DELAY <= now < session.open + ENTRY_WINDOW
        orders = self.store.all("SELECT * FROM orders WHERE market=? AND status='APPROVED' AND session_day=? "
                                "ORDER BY rowid", code, day) if in_window else []
        quotes = {}
        if held or orders:
            quotes = self.data[code].quotes({x["symbol"] for x in [*held, *orders]})
        for p in held:
            self._manage(market, p, quotes.get(p["symbol"]))
        self._check_limits(market, day)
        for o in orders:
            self._enter(market, o, quotes.get(o["symbol"]), day)
        a = self.account(code)
        self.store.run("INSERT INTO equity VALUES (?,?,?,?,?) ON CONFLICT(market,session_day) DO UPDATE SET "
                       "equity=excluded.equity, pnl=excluded.pnl, at=excluded.at",
                       code, day, a["equity"], a["pnl"], utcnow())

    def _stale(self, q: Quote | None) -> str | None:
        if q is None:
            return "no price available"
        age = self.clock() - q.at
        if age > QUOTE_MAX_AGE:
            return f"last price is {int(age.total_seconds() // 60)} min old"
        if age < -timedelta(seconds=60):
            return "price has a future timestamp"
        return None

    def _manage(self, market: Market, p: dict, q: Quote | None) -> None:
        code, symbol = market.code, p["symbol"]
        problem = self._stale(q)
        if problem:
            self.store.alert(code, f"unprotected:{symbol}", f"{symbol} stop can't be checked: {problem}", "ERROR")
            return
        self.store.clear(code, f"unprotected:{symbol}")
        listed = self._listed_split(market, p, q)
        if p["frozen"] or listed or abs(q.price / p["last_close"] - 1) > JUMP or self._adjusted(market, p, q):
            if p["frozen"]:
                self.store.put(f"suspect:{code}:{symbol}", q.price)
            else:
                self._freeze(p, q.price)
            if listed:
                self._explain_split(market, p, *listed)
            return
        p["stop"], p["high_close"] = raise_stop(p["stop"], p["high_close"], q.price)
        self.store.run("UPDATE positions SET mark=?, mark_at=?, stop=MAX(stop,?), high_close=MAX(high_close,?) "
                       "WHERE market=? AND symbol=?", q.price, q.at.isoformat(), p["stop"], p["high_close"], code, symbol)
        reason, stop = p["exit_reason"], self.stop_price(p)
        if not reason and q.price <= stop and not self.stops_off_until:
            reason = f"Stop hit at {stop:.2f}"
        elif not reason and p["target"] and q.price >= p["target"]:
            reason = f"Target reached at {p['target']:.2f}"
        if reason:
            self._sell(market, p, q, reason)

    def _listed_split(self, market: Market, p: dict, q: Quote) -> tuple[float, str] | None:
        """A bonus or split that the exchange lists and that fits the price."""
        code, symbol = market.code, p["symbol"]
        checked = self.store.get(f"checked:{code}:{symbol}") or ""
        scanned = "" if p["frozen"] else self.store.one("SELECT MAX(session_day) d FROM scans WHERE market=?", code)["d"] or ""
        opened = market.local_date(datetime.fromisoformat(p["opened_at"]))
        return self.events.split(code, symbol, opened, max(checked, scanned) or None, p["last_close"], q.price, q.previous)

    def _explain_split(self, market: Market, p: dict, ratio: float, text: str) -> None:
        """On paper a listed split that fits the price is applied. live.py only suggests it."""
        try:
            self.resolve_split(market.code, p["symbol"], ratio, by="trabot")
        except Exception:  # it stays paused for you to confirm, and other positions are still checked
            log.exception("The %s split could not be applied", p["symbol"])

    def _adjusted(self, market: Market, p: dict, q: Quote) -> bool:
        """Whether the exchange changed the previous close, as it does for a bonus issue. A crash doesn't change it."""
        today = market.local_date(self.clock())
        if not q.previous or market.local_date(datetime.fromisoformat(p["opened_at"])) == today:
            return False
        if self.store.get(f"checked:{market.code}:{p['symbol']}") == today.isoformat():
            return False  # you already answered today
        scanned = self.store.one("SELECT MAX(session_day) d FROM scans WHERE market=?", market.code)["d"]
        if scanned != market.last_completed(market.session(today).open).day.isoformat():
            return self._adjusted_since(market, p, q, scanned, today)
        return abs(q.previous / p["last_close"] - 1) > ADJUSTED

    def _adjusted_since(self, market: Market, p: dict, q: Quote, scanned: str | None, today) -> bool:
        """The same check after a missed scan, when the saved close is too old to compare. Reads the stock's own bars.

        If they can't be read, the answer is no, so a real crash still sells.
        """
        key, now = (market.code, p["symbol"]), self.clock()
        day, retry, answer = self._looked.get(key, (None, now, False))
        if day == today and (retry is None or now < retry):
            return answer
        self._looked[key] = (today, now + ADJUSTED_RETRY, False)
        last = market.last_completed(market.session(today).open).day
        try:
            bars = self.data[market.code].daily_bars([p["symbol"]], last - timedelta(days=30), last).get(p["symbol"])
        except Exception:
            log.exception("Could not check %s for a split", p["symbol"])
            return False
        if not bars or bars[-1].day != last:
            return False
        # The bars may still be as traded, or already adjusted. Then the close saved on its own day no longer matches.
        opened = market.local_date(datetime.fromisoformat(p["opened_at"])).isoformat()
        then = next((b.close for b in bars if b.day.isoformat() == scanned and scanned >= opened), p["last_close"])
        answer = max(abs(q.previous / bars[-1].close - 1), abs(then / p["last_close"] - 1)) > ADJUSTED
        self._looked[key] = (today, None, answer)
        return answer

    def _freeze(self, p: dict, price: float) -> None:
        """Pause a position. Its value stays at the last trusted price, so a split can't fake a loss."""
        why = (f"{p['symbol']} moved from {p['last_close']:.2f} to {price:.2f}. That may be a split, "
               "so its stop is paused until you confirm.")
        with self.store.tx():
            self.store.run("UPDATE positions SET frozen=? WHERE market=? AND symbol=?",
                           why, p["market"], p["symbol"])
            self.store.put(f"suspect:{p['market']}:{p['symbol']}", price)
            self.store.alert(p["market"], f"frozen:{p['symbol']}", why, "ERROR")

    def _check_limits(self, market: Market, day: str) -> None:
        code, cfg = market.code, self.settings.market(market.code)
        rate = self.fx_rate(code)
        if rate and self.day_pnl(code, day) * rate <= -cfg.daily_loss_limit and self.store.get(f"lock:{code}") != day:
            with self.store.tx():
                self.store.put(f"lock:{code}", day)
                self.store.run("UPDATE orders SET status='CANCELLED', asked=(status='PROPOSED'), note='Daily loss limit reached', updated_at=? "
                               "WHERE market=? AND status IN ('PROPOSED','APPROVED')", utcnow(), code)
            self._event("STOCKS_DAILY_LOSS_LOCK", {"market": code, "day": day, "limit_inr": cfg.daily_loss_limit})
        pnl = self.total_pnl()
        peak = max(self._peak(), pnl)
        self.store.put("peak_trading_pnl", peak)
        fell, most = peak - pnl, self.settings.max_drawdown
        if self.book == "PAPER":  # keeps trading and learning, and says so, until you stop it
            if fell < most:
                self.store.clear("IN", "drawdown")
            elif not self.store.one("SELECT 1 FROM alerts WHERE code='drawdown'"):
                self.store.alert("IN", "drawdown", f"Paper trades in both markets are ₹{fell:,.0f} below their best result, past your "
                                                   f"₹{most:,.0f} limit. Paper trading goes on. Real money would halt.")
                self._event("STOCKS_PAPER_DRAWDOWN", {"fell_inr": round(fell, 2), "limit_inr": most})
        elif fell >= most and not self.halted:
            self.halt(f"Drawdown of ₹{fell:,.0f} reached the ₹{most:,.0f} limit")

    def _enter(self, market: Market, o: dict, q: Quote | None, day: str) -> None:
        code, symbol, desk = market.code, o["symbol"], self.settings
        cfg, rate = desk.market(code), self.fx_rate(code)

        def wait(note: str) -> None:
            self._wait(o, note)

        if not self.enters(code) or not cfg.enabled:
            return
        if self.store.get(f"lock:{code}") == day:
            return self._reject(o, "Daily loss limit reached")
        if not self._fx_fresh(code):
            return wait("Waiting: the USD/INR rate is out of date")
        problem = self._stale(q)
        if problem:
            return wait(f"Waiting: {problem}")
        held = self.store.all("SELECT symbol, frozen FROM positions WHERE market=?", code)
        if self.book == "LIVE" and any(p["frozen"] for p in held):
            return wait("Waiting: confirm the suspected split first")
        if any(p["symbol"] == symbol for p in held):
            return self._reject(o, "Already holding this stock")
        if sum(not p["frozen"] for p in held) >= cfg.max_positions:
            return wait("Waiting: all position slots are in use")
        entered = self.store.one("SELECT COUNT(*) n FROM orders WHERE market=? AND side='BUY' "
                                 "AND status IN ('SENT','FILLED') AND session_day=?", code, day)["n"]
        if entered >= cfg.max_entries_per_day:
            return self._reject(o, "Daily entry limit reached")
        price = round(max(q.price, q.ask or 0) * (1 + desk.slippage_bps / 1e4), 4)
        if price > o["limit_price"]:
            return wait(f"Waiting: {price:.2f} is above the {o['limit_price']:.2f} limit")
        account = self.account(code)
        size = size_position(market, price, self._distance(o, price),
                             cfg.risk_per_trade / rate, account["settled_cash"],
                             self._most_value(cfg, account), desk.max_cost_to_risk, desk.slippage_bps)
        if size.reason:
            return self._reject(o, size.reason)
        self._buy(market, o, q, day, price, min(size.qty, o["qty"]))

    def _buy(self, market: Market, o: dict, q: Quote, day: str, price: float, qty: float) -> None:
        """Paper fill at the given price."""
        code, symbol = market.code, o["symbol"]
        fee = order_charges(code, "BUY", price, qty)
        # Audit first: if the ledger can't be written, this raises and there is no entry.
        self._event("STOCKS_PAPER_BUY", {"market": code, "symbol": symbol, "qty": qty, "price": price,
                                          "charges": fee, "quote_at": q.at, "source": q.source}, entity_id=o["id"])
        now = utcnow()
        with self.store.tx() as c:
            if c.execute("UPDATE orders SET status='FILLED', qty=?, note='', updated_at=? "
                         "WHERE id=? AND status='APPROVED'", (qty, now, o["id"])).rowcount == 1 \
                    and self.store.cash(code, day) >= qty * price + fee:
                self._open_position(c, o, qty, price, fee, q, day)
                return
            c.execute("UPDATE orders SET status='CANCELLED', asked=(status='PROPOSED'), note='Settled cash changed' "
                      "WHERE id=? AND status='FILLED'", (o["id"],))
        self._event("STOCKS_PAPER_BUY_ABANDONED", {"market": code, "symbol": symbol,
                     "reason": "Cancelled, or cash withdrawn, just before the fill"}, entity_id=o["id"])

    def _open_position(self, c, o: dict, qty: float, price: float, fee: float, q: Quote, day: str) -> None:
        self._record_fill(c, o["id"], o["market"], o["symbol"], qty, price, fee, q, day)
        distance = self._distance(o, price)
        held_while_chosen = STRATEGIES[o["strategy"]].fund  # so it has no target
        target = price + self.settings.target_r * distance if self.settings.target_r and not held_while_chosen else None
        c.execute("INSERT INTO positions (market,symbol,qty,entry,entry_charges,stop,high_close,last_close,mark,mark_at,"
                  "strategy,opened_at,target) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (o["market"], o["symbol"], qty, price, fee, price - distance, price, q.price, q.price,
                   q.at.isoformat(), o["strategy"], self.clock().isoformat(), target))

    @staticmethod
    def net_now(p: dict) -> float:
        """The result after all costs if a position was sold at its last price."""
        return round((p["mark"] - p["entry"]) * p["qty"] - p["entry_charges"] - order_charges(p["market"], "SELL", p["mark"], p["qty"]), 2)

    def at_broker(self, p: dict) -> dict | None:
        """The stop and target that the broker itself holds for a position. Paper has none."""
        return None

    def _distance(self, o: dict, price: float) -> float:
        """From the purchase price to the starting stop: the strategy's distance, or the maximum if that is closer."""
        return min(o["stop_distance"], price * self.settings.max_stop_loss_pct / 100)

    def _wait(self, o: dict, note: str) -> None:
        self.store.run("UPDATE orders SET note=?, updated_at=? WHERE id=? AND status='APPROVED'",
                       note, utcnow(), o["id"])

    def _reject(self, o: dict, note: str) -> None:
        self.store.run("UPDATE orders SET status='REJECTED', note=?, updated_at=? WHERE id=? AND status='APPROVED'",
                       note, utcnow(), o["id"])

    def _sell(self, market: Market, p: dict, q: Quote, reason: str) -> None:
        """Paper fill of the whole position."""
        price = round(min(q.price, q.bid or q.price) * (1 - self.settings.slippage_bps / 1e4), 4)
        self._book_sell(market, p, p["qty"], price, q, reason)

    def _book_sell(self, market: Market, p: dict, qty: float, price: float, q: Quote, reason: str,
                   ref: str = "") -> None:
        """Record a sale of all or part of a position. ref tells several sales of one position apart."""
        code, symbol = market.code, p["symbol"]
        fee = order_charges(code, "SELL", price, qty)
        entry_fee = p["entry_charges"] * qty / p["qty"]
        net = (price - p["entry"]) * qty - fee - entry_fee
        order_id, now = uuid.uuid4().hex, utcnow()
        today = market.local_date(self.clock())
        with self.store.tx() as c:
            if qty >= p["qty"] - 1e-9:
                changed = c.execute("DELETE FROM positions WHERE market=? AND symbol=?", (code, symbol)).rowcount
            else:
                changed = c.execute("UPDATE positions SET qty=ROUND(qty-?,9), entry_charges=entry_charges-? "
                                    "WHERE market=? AND symbol=?", (qty, entry_fee, code, symbol)).rowcount
            if changed != 1:
                return
            c.execute("INSERT INTO orders (id,idem_key,market,symbol,side,qty,status,strategy,session_day,rationale,"
                      "created_at,updated_at) VALUES (?,?,?,?,'SELL',?,'FILLED',?,?,?,?,?)",
                      (order_id, f"{code}:{symbol}:{p['opened_at']}:SELL{ref}", code, symbol, qty, p["strategy"],
                       today.isoformat(), reason, now, now))
            # Sale money settles on the next trading day in both markets.
            self._record_fill(c, order_id, code, symbol, -qty, price, fee, q,
                              market.next_session(today).day.isoformat())
            c.execute("INSERT INTO trades (market,symbol,strategy,qty,entry,exit,charges,net,opened_at,closed_at,reason)"
                      " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (code, symbol, p["strategy"], qty, p["entry"], price, round(fee + entry_fee, 2),
                       round(net, 2), p["opened_at"], now, reason))
        # An exit lowers risk, so an audit failure is reported but doesn't block it.
        self._event_or_alert(code, f"STOCKS_{self.book}_SELL",
                             {"market": code, "symbol": symbol, "qty": qty, "price": price, "charges": fee,
                              "net": round(net, 2), "reason": reason, "quote_at": q.at, "source": q.source},
                             entity_id=order_id)

    def _event_or_alert(self, code: str, kind: str, payload: dict, **extra) -> None:
        """Audit something that has already happened, or that must happen even if the ledger is down."""
        try:
            self._event(kind, payload, **extra)
            self.store.clear(code, "audit")
        except Exception:
            log.exception("%s was not audited", kind)
            self.store.alert(code, "audit", f"{payload.get('symbol', 'An event')}: {kind} was not written to the "
                                            "audit ledger", "ERROR")

    @staticmethod
    def _record_fill(c, order_id, code, symbol, signed_qty, price, fee, q: Quote, settles_on: str) -> None:
        now = utcnow()
        c.execute("INSERT INTO fills (order_id,market,symbol,signed_qty,price,charges,quote_price,quote_at,"
                  "quote_source,filled_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (order_id, code, symbol, signed_qty, price, fee, q.price, q.at.isoformat(), q.source, now))
        c.execute("INSERT INTO cash (market,kind,amount,settles_on,ref,at) VALUES (?,'TRADE',?,?,?,?)",
                  (code, -signed_qty * price - fee, settles_on, order_id, now))


def _json(value) -> str:
    return json.dumps(value, default=str)
