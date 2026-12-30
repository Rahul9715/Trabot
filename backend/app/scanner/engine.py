"""The scanner: finds setups across every liquid instrument and trades them on paper.

After each close it reads daily bars for every liquid stock and option underlying, a batch per
cycle, and lists setups for the next session. During the session it enters and manages paper
trades. Every step can be repeated or interrupted: progress, setups and trades are in SQLite, and
one setup can open at most one trade.

There is no order code here and no broker client. Real orders live in app/stocks and can't be
reached from this package.

Stops come first. Switching off, a halt or a loss limit blocks new trades but never exits.
"""
from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from ..audit import record_event
from ..stocks import chances, events, holidays, lessons
from ..stocks.data import DataError
from ..stocks.markets import MARKETS, CalendarError, Market, Session
from ..stocks.store import Store, utcnow
from ..stocks.strategies import raise_stop
from . import costs, rules
from .feeds import Tick
from .settings import INTRADAY, LABELS, MARKET_OF, MONTHLY, MONTHLY_MAX_FALL, OPTION_DAY, OPTIONS, SWING, SWING_US, STYLES, ScannerSettings

log = logging.getLogger("trabot.scanner")

SCHEMA = """
CREATE TABLE IF NOT EXISTS setups (
  id TEXT PRIMARY KEY, style TEXT NOT NULL, market TEXT NOT NULL, symbol TEXT NOT NULL, key TEXT NOT NULL,
  rule TEXT NOT NULL, direction INTEGER NOT NULL, session_day TEXT NOT NULL, price REAL NOT NULL,
  stop_distance REAL NOT NULL, score REAL NOT NULL, why TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('WAITING','LISTED','TRADED','SKIPPED','EXPIRED')),
  note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, UNIQUE (style, market, symbol, session_day));
CREATE INDEX IF NOT EXISTS setups_day ON setups (session_day, style, status);
CREATE TABLE IF NOT EXISTS paper_trades (
  id TEXT PRIMARY KEY, setup_id TEXT NOT NULL UNIQUE REFERENCES setups(id), style TEXT NOT NULL,
  market TEXT NOT NULL, symbol TEXT NOT NULL, key TEXT NOT NULL, rule TEXT NOT NULL, direction INTEGER NOT NULL,
  qty REAL NOT NULL CHECK (qty > 0), legs TEXT, expiry TEXT, exit_by TEXT, fx REAL NOT NULL,
  entry REAL NOT NULL, entry_charges REAL NOT NULL, stop REAL NOT NULL, target REAL, high REAL NOT NULL,
  last_close REAL NOT NULL, max_loss REAL NOT NULL, tied REAL NOT NULL,
  mark REAL NOT NULL, mark_at TEXT NOT NULL, pnl REAL NOT NULL, opened_day TEXT NOT NULL, opened_at TEXT NOT NULL,
  exit_reason TEXT, frozen TEXT, exit REAL, exit_charges REAL, closed_day TEXT, closed_at TEXT);
CREATE INDEX IF NOT EXISTS paper_trades_open ON paper_trades (closed_at, market);
CREATE TABLE IF NOT EXISTS shadow_trades AS SELECT * FROM paper_trades WHERE 0;
CREATE UNIQUE INDEX IF NOT EXISTS shadow_trades_setup ON shadow_trades (setup_id);
CREATE TABLE IF NOT EXISTS stats (
  market TEXT NOT NULL, symbol TEXT NOT NULL, key TEXT NOT NULL, day TEXT NOT NULL, volume REAL NOT NULL,
  turnover REAL NOT NULL, atr REAL NOT NULL, PRIMARY KEY (market, symbol));
CREATE TABLE IF NOT EXISTS style_pnl (style TEXT NOT NULL, day TEXT NOT NULL, pnl REAL NOT NULL, PRIMARY KEY (style, day));
"""

SCAN_DELAY = timedelta(minutes=30)
SETTLE_DAYS = 28                 # before a setup held for days teaches anything. Stops come early and gains late
SCAN_RETRY = timedelta(minutes=15)
BATCH = 60                       # symbols read per cycle, so a scan never holds up a cycle for long
# Most names, lowest price, lowest turnover. About 1,000 NSE stocks trade ₹5 crore a day, and they are 98% of all trading.
LIQUID = {"IN": (1500, 20.0, 5e7), "US": (1000, 5.0, 0.0)}
QUOTE_MAX_AGE = timedelta(seconds=120)
JUMP = 0.30
ADJUSTED = 0.08                  # the previous close changed by this much overnight: a split or bonus
HISTORY = {"IN": 410, "US": 340}  # calendar days of bars
MONTHLY_SESSIONS = 3             # monthly picks can be bought on the first few sessions of the month
MONTHLY_MAX_GAP = 0.10
STOCK_WINDOW = (5, 60)           # minutes after the open
RANGE_WINDOW = (rules.RANGE_MINUTES, rules.RANGE_MINUTES + 3)
OPTION_WINDOW = (15, 75)
CHAINS_PER_CYCLE = 5
SHADOW_LISTED = 10               # option setups a day that are only listed and still followed, best first
# What replaying past sessions taught before the first live trade (scripts/options_replay.py). "through" is its last session.
TRAINED = json.loads(Path(__file__).with_name("option_record.json").read_text())
NEAR_CIRCUIT = 0.01


class ScannerError(ValueError):
    """The request can't be carried out in the current state."""


def follow_stop(style: str, stop: float, best: float, price: float, side: int = 1) -> tuple[float, float]:
    """raise_stop, except for monthly picks: their stop stays put, because trailing it lost money on past prices."""
    raised, best = raise_stop(stop, best, price, side)
    return (stop if style == MONTHLY else raised), best


class NotLive(DataError):
    """Option prices that can't be trusted right now."""


class Scanner:
    def __init__(self, store: Store, feeds: dict, usd_inr=lambda: None, clock=lambda: datetime.now(timezone.utc)):
        self.store, self.feeds, self.usd_inr, self.clock = store, feeds, usd_inr, clock
        self.lock = threading.RLock()
        self._retry: dict[str, datetime] = {}
        self.events = events.Watch(store, {c: getattr(f, "api", f) for c, f in feeds.items()}, clock)
        holidays.load(store)
        with store._connection() as c:
            c.executescript(SCHEMA + chances.SCHEMA)
            # Columns that older databases don't have. level and goal are index prices that end a bought option's trade.
            for table, column in (("setups", "traits TEXT"), ("paper_trades", "level REAL"), ("paper_trades", "goal REAL"),
                                  ("shadow_trades", "level REAL"), ("shadow_trades", "goal REAL")):
                if column.split()[0] not in {r[1] for r in c.execute(f"PRAGMA table_info({table})")}:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
            # Stock trades opened by an older version have no target. Their planned loss gives the starting stop's distance.
            c.execute("UPDATE paper_trades SET target=entry+direction*?*max_loss/(qty*fx) WHERE target IS NULL AND "
                      "legs IS NULL AND closed_at IS NULL", (rules.STOCK_TARGET_R,))
            # Option trades opened by an older version could be held into expiry day.
            for t in c.execute("SELECT id, key, expiry FROM paper_trades WHERE style='OPTIONS' AND closed_at IS NULL").fetchall():
                try:
                    c.execute("UPDATE paper_trades SET exit_by=MIN(exit_by,?) WHERE id=?",
                              (self._exit_by(MARKETS["IN"], date.fromisoformat(t[2]), t[1].startswith("NSE_INDEX|")).isoformat(), t[0]))
                except CalendarError:
                    log.exception("The exit day of an option trade could not be checked")

    # ── settings and controls ───────────────────────────────────────────────
    @property
    def settings(self) -> ScannerSettings:
        saved = self.store.get("settings")
        return ScannerSettings.model_validate(saved) if saved else ScannerSettings()

    def update_settings(self, changes: dict) -> ScannerSettings:
        with self.store.tx():
            new = self.settings.patched(changes)
            record_event("SCANNER_SETTINGS_CHANGED", {"changes": changes}, actor="user")
            self.store.put("settings", new.model_dump())
        return new

    @property
    def is_on(self) -> bool:
        return bool(self.store.get("on", False))

    @property
    def halted(self) -> str | None:
        return self.store.get("halt")

    def switch(self, on: bool) -> None:
        if on:
            if self.halted:
                raise ScannerError("Paper trading is halted. Clear the halt first.")
            record_event("SCANNER_TRADING_ON", {"mode": "PAPER"}, actor="user")
        with self.store.tx():
            if on and self.halted:
                raise ScannerError("Paper trading was halted just now.")
            self.store.put("on", on)
        if not on:
            record_event("SCANNER_TRADING_OFF", {}, actor="user")

    def halt(self, reason: str) -> None:
        with self.store.tx():
            self.store.put("halt", reason)
            self.store.put("on", False)
        try:
            record_event("SCANNER_HALTED", {"reason": reason})
        except Exception:
            log.exception("The halt is active, but it could not be written to the audit ledger")

    def clear_halt(self) -> None:
        """Clear the halt and any style's drawdown stop. Results are kept, and trading stays off."""
        record_event("SCANNER_HALT_CLEARED", {"was": self.halted}, actor="user")
        with self.store.tx():
            self.store.put("halt", None)
            for style in STYLES:
                if self.store.get(f"stopped:{style}"):
                    self.store.put(f"stopped:{style}", None)
                    self.store.put(f"peak:{style}", self.pnl(style))
                    self.store.clear(MARKET_OF[style], f"drawdown:{style}")

    def _open_trade(self, trade_id: str) -> dict:
        t = self.store.one("SELECT * FROM paper_trades WHERE id=? AND closed_at IS NULL", trade_id)
        if not t:
            raise ScannerError("That trade isn't open.")
        return t

    def request_close(self, trade_id: str) -> None:
        if self._open_trade(trade_id)["frozen"]:
            raise ScannerError("Confirm the suspected split first, so the exit uses the right share count.")
        record_event("SCANNER_CLOSE_REQUESTED", {}, actor="user", entity_id=trade_id)
        self.store.run("UPDATE paper_trades SET exit_reason='Closed by you' WHERE id=? AND closed_at IS NULL", trade_id)

    def resolve_split(self, trade_id: str, ratio: float, by: str = "user") -> None:
        """Unfreeze a trade after a suspected split. ratio is new shares per old share; 1 means no split."""
        with self.lock:
            t = self._open_trade(trade_id)
            if not t["frozen"]:
                raise ScannerError("That trade isn't paused.")
            qty = t["qty"] * ratio
            qty = round(qty, 4) if t["market"] == "US" else int(qty + 1e-9)
            if not 0.01 <= ratio <= 100 or qty <= 0:
                raise ScannerError("That ratio leaves no whole shares.")
            record_event("SCANNER_SPLIT_RESOLVED", {"symbol": t["symbol"], "ratio": ratio}, actor=by, entity_id=trade_id)
            self.store.run("UPDATE paper_trades SET qty=?, entry=entry/?, stop=stop/?, high=high/?, target=target/?, last_close=?, "
                           "frozen=NULL WHERE id=?", qty, ratio, ratio, ratio, ratio,
                           self.store.get(f"suspect:{trade_id}", t["last_close"] / ratio), trade_id)
            self.store.put(f"checked:{trade_id}", MARKETS[t["market"]].local_date(self.clock()).isoformat())
            self.store.clear(t["market"], f"frozen:{t['symbol']}")

    # ── money, in rupees ────────────────────────────────────────────────────
    def pnl(self, style: str) -> float:
        """Closed trades plus open ones at their last price, all after costs."""
        return self.store.one("SELECT COALESCE(SUM(pnl),0) p FROM paper_trades WHERE style=?", style)["p"]

    def account(self, style: str) -> dict:
        market = MARKETS[MARKET_OF[style]]
        today = market.local_date(self.clock()).isoformat()
        pnl = self.pnl(style)
        realised = self.store.one("SELECT COALESCE(SUM(pnl),0) p, COUNT(*) n, COALESCE(SUM(pnl>0),0) w FROM "
                                  "paper_trades WHERE style=? AND closed_at IS NOT NULL", style)
        # Money from a sale is free again on the next day, as it is with real settlement.
        tied = self.store.one("SELECT COALESCE(SUM(tied),0) t FROM paper_trades WHERE style=? AND (closed_at IS NULL "
                              "OR (closed_day=? AND style!='INTRADAY'))", style, today)["t"]
        before = self.store.one("SELECT pnl FROM style_pnl WHERE style=? AND day<? ORDER BY day DESC LIMIT 1", style, today)
        capital = self.settings.capital
        return {"equity": capital + pnl, "pnl": pnl, "day_pnl": pnl - (before["pnl"] if before else 0.0),
                "free": max(0.0, capital + realised["p"] - tied), "closed": realised["n"], "won": realised["w"]}

    # ── the cycle ───────────────────────────────────────────────────────────
    def cycle(self, code: str) -> None:
        """One pass over a market. Raises nothing: failures become alerts."""
        market = MARKETS[code]
        with self.lock:
            self.store.put(f"heartbeat:{code}", self.clock().isoformat())
            try:
                missing = self.feeds[code].configured()
                if missing:
                    self.store.alert(code, "setup", missing, "SETUP")
                    return
                self.store.clear(code, "setup")
                holidays.refresh(self.store, self.events.data[code], code, self.clock())
                session = market.current_session(self.clock())
                self.store.clear(code, "calendar")
            except CalendarError as e:
                self.store.alert(code, "calendar", str(e), "ERROR")
                return
            # Separate steps, so a failure in one can never stop position protection.
            steps = [("scan", lambda: self._scan(market))]
            if code == "IN":
                steps.append(("results", lambda: self._intraday_results(market)))
            if session:
                steps = [("quotes", lambda: self._manage(market, session)), ("limits", lambda: self._limits(market, session)),
                         ("stocks", lambda: self._enter_stocks(market, session))] + steps
                if code == "IN":
                    steps[2:2] = [("range", lambda: self._opening_range(market, session)),
                                  ("intraday", lambda: self._enter_intraday(market, session)),
                                  ("options", lambda: self._enter_options(market, session)),
                                  ("option_day", lambda: self._option_day(market, session))]
            for name, step in [*steps, ("expire", lambda: self._expire(market)), ("events", lambda: self._read_events(code))]:
                try:
                    if step() is not False:  # False: still waiting to retry, so keep the alert
                        self.store.clear(code, name)
                except Exception as e:
                    if not isinstance(e, DataError):
                        log.exception("Scanner step %s failed for %s", name, code)
                    self.store.alert(code, name, str(e) or type(e).__name__, "ERROR")

    def _read_events(self, code: str) -> bool:
        self.events.check(code, {t["symbol"]: t["key"] for t in self.store.all(
            "SELECT symbol, key FROM paper_trades WHERE market=? AND closed_at IS NULL AND legs IS NULL", code)})
        return False  # it sets and clears its own warning

    def _minute(self, session: Session) -> float:
        return (self.clock() - session.open).total_seconds() / 60

    def _within(self, session: Session, window: tuple[int, int]) -> bool:
        return window[0] <= self._minute(session) < window[1]

    def _stale(self, t: Tick | None) -> str | None:
        if t is None:
            return "no price available"
        age = self.clock() - t.at
        if age > QUOTE_MAX_AGE:
            return f"last price is {int(age.total_seconds() // 60)} min old"
        return "price has a future timestamp" if age < -timedelta(seconds=60) else None

    def liquid(self, code: str, day: date) -> list[str] | None:
        """Every liquid stock as of a finished scan, for the stock desk. None until that day's scan is done."""
        state = self.store.get(f"scan:{code}")
        return state["stocks"] if state and state["finished_at"] and state["day"] == day.isoformat() else None

    # ── after the close: daily bars -> setups ───────────────────────────────
    def _scan(self, market: Market) -> bool | None:
        code, now, done = market.code, self.clock(), market.last_completed(self.clock())
        if now < done.close + SCAN_DELAY:
            return None
        if now < self._retry.get(code, now):
            return False
        state = self.store.get(f"scan:{code}")
        if not state or state["day"] != done.day.isoformat():
            self._retry[code] = now + SCAN_RETRY
            state = self._start_scan(market, done)
            self._retry.pop(code)
        if not state["todo"]:
            return None
        batch, feed = state["todo"][:BATCH], self.feeds[code]
        keys = {s: state["keys"][s] for s in batch}
        self._retry[code] = now + SCAN_RETRY
        bars = feed.bars(keys, done.day - timedelta(days=HISTORY[code]), done.day)
        ready = {s: b for s, b in bars.items() if b and b[-1].day == done.day}
        if len(ready) < 0.8 * len(batch):
            raise DataError(f"Waiting for complete {done.day} prices ({len(ready)} of {len(batch)} ready)")
        self._retry.pop(code)
        universe, nxt = feed.universe(market.local_date(now)), market.next_session(done.day)
        with self.store.tx() as c:
            for symbol in batch:
                self._follow(c, market, done.day, symbol, ready.get(symbol))
            for symbol, b in ready.items():
                self._after_close(c, market, symbol, b)
                if len(b) < 21:
                    continue
                volume = sum(x.volume for x in b[-20:]) / 20
                turnover = sorted(x.volume * x.close for x in b[-20:])[10]
                c.execute("INSERT OR REPLACE INTO stats VALUES (?,?,?,?,?,?,?)",
                          (code, symbol, keys[symbol], done.day.isoformat(), volume, turnover, rules.atr(b)))
                if symbol in state["stocks"] and (s := rules.short_term(b[-rules.WARMUP:])):
                    self._list(c, SWING_US if code == "US" else SWING, code, symbol, keys[symbol], s, nxt.day,
                               found=(done.day, b[-1].close), traits=self._traits(rules.atr(b), b[-1].close, b))
                if code == "IN" and symbol in state["stocks"]:
                    above = len(b) >= 200 and b[-1].close > rules.sma(b, 200)
                    state["ranks"][symbol] = [turnover, above, rules.momentum(b), b[-1].close,
                                              self._traits(rules.atr(b), b[-1].close, b)]
                if symbol in universe.underlyings and (s := rules.trend(b)):
                    self._list(c, OPTIONS, code, symbol, universe.underlyings[symbol].key, s, nxt.day,
                               symbol == rules.OPTION_TESTED, "Listed only: this rule was only tested on Nifty options")
            state["todo"] = state["todo"][BATCH:]
            state["checked"] += len(ready)
            state["no_data"] += len(batch) - len(ready)
            state["missing"] += [s for s in batch if s not in ready]
            if not state["todo"]:
                state["finished_at"] = utcnow()
                if code == "IN":
                    self._monthly(c, market, state, done.day, nxt.day)
            self.store.put(f"scan:{code}", state)
        if not state["todo"]:
            try:
                self._learn(done.day)
            except Exception:  # what it learned can wait for the next evening
                log.exception("Learning from the scanner's trades failed")
        return None

    # ── learning from every setup that was followed and every paper trade ───
    @property
    def lessons(self) -> dict:
        return {**TRAINED["lessons"], **self.store.get("lessons", {})}

    @staticmethod
    def _traits(vol: float, price: float, bars: list, side: int = 1) -> dict:
        above = bars[-1].close / rules.sma(bars, 200) - 1 if len(bars) >= 200 else 0.0  # unknown for a new listing
        return {"swing": round(vol / price, 4), "above": round(above, 4), "short": side < 0}

    def _learn(self, today: date) -> None:
        """The same double test as the Stocks tab (lessons.py). A change is audited first, or not made."""
        settled = (today - timedelta(days=SETTLE_DAYS)).isoformat()
        # A paper trade counts with its own result. A skipped option counts with what following it on live prices gave.
        rows = self.store.all(
            "SELECT s.style, COALESCE(c.signal_day, s.session_day) day, s.direction, COALESCE(c.traits, s.traits) traits, CASE WHEN p.closed_at IS NOT NULL "
            "AND p.exit_reason!='Closed by you' THEN p.pnl/p.max_loss WHEN g.closed_at IS NOT NULL AND p.id IS NULL THEN g.pnl/g.max_loss "
            "ELSE c.risked END risked FROM setups s "
            "LEFT JOIN chances c ON c.ref=s.id LEFT JOIN paper_trades p ON p.setup_id=s.id "
            "LEFT JOIN shadow_trades g ON g.setup_id=s.id AND s.status!='LISTED' "
            "WHERE (c.id IS NOT NULL OR p.id IS NOT NULL OR g.id IS NOT NULL) AND s.session_day<=?", today.isoformat())
        seen = []
        for x in rows:
            traits = json.loads(x["traits"] or "{}") or ({"short": x["direction"] < 0} if x["style"] == OPTIONS else None)
            if x["risked"] is not None and traits and (x["style"] in (INTRADAY, OPTIONS, OPTION_DAY) or x["day"] <= settled):
                seen.append(lessons.Seen(x["style"], date.fromisoformat(x["day"]), x["risked"], False, traits))
        old = self.lessons
        new, changes = lessons.learn(old, seen, today, lessons.SCANNER_KEYS)
        if changes:
            record_event("SCANNER_LESSONS_CHANGED", {"changes": changes})
        if new != old:  # until then the shipped record stands
            with self.store.tx():
                self.store.put("lessons", new)
                self.store.put("lesson_log", [*changes, *self.store.get("lesson_log", [])][:50])

    def _start_scan(self, market: Market, done: Session) -> dict:
        code, feed = market.code, self.feeds[market.code]
        universe = feed.universe(market.local_date(self.clock()))
        ticks = feed.ticks(universe.keys.values())
        count, lowest, turnover = LIQUID[code]
        # After a missed evening these are the next session's quotes. They still rank the stocks, but a
        # part day's turnover can't be held to a full day's minimum.
        late = market.local_date(self.clock()) != done.day
        turnover = 0.0 if late else turnover
        value = {s: t.price * t.volume for s, k in universe.keys.items()
                 if (t := ticks.get(k)) and t.price >= lowest and market.local_date(t.at) >= done.day}
        stocks = [s for s in sorted(value, key=value.get, reverse=True) if value[s] >= turnover][:count]
        if len(stocks) < 50:
            raise DataError(f"Only {len(stocks)} liquid stocks have {done.day} prices, so the scan will be tried again")
        held = {t["symbol"]: t["key"] for t in self.store.all(
            "SELECT symbol, key FROM paper_trades WHERE market=? AND closed_at IS NULL AND legs IS NULL", code)}
        followed = {x["symbol"]: x["key"] for x in self.store.all(
            "SELECT DISTINCT c.symbol, s.key FROM chances c JOIN setups s ON s.id=c.ref WHERE c.market=? AND c.source!=? "
            "AND c.status IN ('WAITING','OPEN')", code, INTRADAY)}
        keys = {**followed, **held, **{u.symbol: u.key for u in universe.underlyings.values()},
                **{s: universe.keys[s] for s in stocks}}
        state = {"day": done.day.isoformat(), "listed": len(universe.keys), "liquid": len(stocks),
                 "underlyings": len(universe.underlyings), "stocks": stocks, "keys": keys, "todo": list(keys),
                 "checked": 0, "no_data": 0, "missing": [], "ranks": {}, "finished_at": None}
        self.store.put(f"scan:{code}", state)
        return state

    def _monthly(self, c, market: Market, state: dict, done: date, nxt: date) -> None:
        """On the last session of a month, rank the most traded stocks: drop the ones that fell back, list the best."""
        month = nxt.isoformat()[:7]
        early = self._sessions(market, max(nxt.replace(day=1), market.covered_from).isoformat(), nxt) <= MONTHLY_SESSIONS
        saved = self.store.get("monthly")
        # Normally the month's last session. If that scan was missed, the next one in the first few sessions will do.
        if done.month != nxt.month or (early and (not saved or saved["month"] != month)):
            best = rules.rank([(s, *r[:3]) for s, r in state["ranks"].items()])[:rules.MOMENTUM_KEEP]
            self.store.put("monthly", {"month": month, "ranked_on": done.isoformat(), "best": best})
            for t in self.store.all("SELECT id, symbol FROM paper_trades WHERE style='MONTHLY' AND closed_at IS NULL"):
                if best and t["symbol"] in state.get("missing", []):
                    continue  # no price that day, so its rank is unknown
                if t["symbol"] not in best:
                    why = f"No longer among the {rules.MOMENTUM_KEEP} strongest stocks" if best else "Most stocks are in a downtrend"
                    c.execute("UPDATE paper_trades SET exit_reason=COALESCE(exit_reason,?) WHERE id=?", (why, t["id"]))
        saved = self.store.get("monthly")
        if not saved or saved["month"] != month or not early:
            return
        held = {t["symbol"] for t in self.store.all("SELECT symbol FROM paper_trades WHERE style='MONTHLY' AND closed_at IS NULL")}
        for place, symbol in enumerate(saved["best"], 1):
            if symbol in state["ranks"] and symbol not in held:
                close = state["ranks"][symbol][3]
                self._list(c, MONTHLY, market.code, symbol, state["keys"][symbol], rules.Signal(
                    rules.MOMENTUM, 1, close * (1 + MONTHLY_MAX_GAP), close * rules.MOMENTUM_STOP, 1 / place,
                    f"Number {place} for twelve-month momentum on {saved['ranked_on']}, among the "
                    f"{rules.MOMENTUM_UNIVERSE} most traded stocks."), nxt, found=(done, close), traits=(state["ranks"][symbol] + [None])[4])

    def _list(self, c, style: str, code: str, symbol: str, key: str, s: rules.Signal, day: date,
              traded: bool = True, note: str = "", found: tuple[date, float] | None = None,
              traits: dict | None = None) -> None:
        """Save a setup. With found (the day and the price then), it is also followed to see what it would have made."""
        setup_id, status = uuid.uuid4().hex, "WAITING" if traded else "LISTED"
        traits = traits or {"short": s.direction < 0}
        state = self.lessons
        lesson = next((k for k in lessons.SCANNER_KEYS if k.startswith(f"{style}:") and state.get(k, {}).get("status") == "USED"
                       and lessons.TRAITS[k.split(":")[1]][1]({"swing": 0, "above": 0, **traits})), None)
        if traded and lesson:
            status, note = "SKIPPED", f"Learned: {lessons.describe(lesson, LABELS[style])}"
        new = c.execute("INSERT OR IGNORE INTO setups (id,style,market,symbol,key,rule,direction,session_day,price,"
                  "stop_distance,score,why,status,note,created_at,traits) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (setup_id, style, code, symbol, key, s.rule, s.direction, day.isoformat(), s.price,
                   s.stop_distance, s.score, s.why, status, "" if status == "WAITING" else note, utcnow(), json.dumps(traits))).rowcount
        fx = self.usd_inr() if code == "US" else 1.0
        if not new or not found or not fx or c.execute(
                "SELECT 1 FROM chances WHERE source=? AND symbol=? AND strategy=? AND status IN ('WAITING','OPEN')",
                (style, symbol, s.rule)).fetchone():
            return
        cfg = self.settings.style(style)
        room = max(self.account(style)["equity"], 0) or self.settings.capital
        chances.add(c, source=style, market=code, symbol=symbol, strategy=s.rule, signal_day=found[0].isoformat(),
                    session_day=day.isoformat(), reason="SETUP", why=s.why, direction=s.direction, ref=setup_id,
                    value=min(cfg.risk_per_trade / s.stop_distance * s.price, room / cfg.max_positions) / fx,
                    stop_distance=s.stop_distance, limit_price=s.price, mark=found[1], traits=json.dumps(traits))

    # ── what each setup would have made, traded or not ──────────────────────
    def _rules(self, style: str, rule: str) -> chances.Rules:
        def after_close(bars, stop, high, opened):
            stop, high = follow_stop(style, stop, high, bars[-1].high)
            held = sum(b.day >= opened for b in bars[-30:])
            if style == MONTHLY:
                return stop, high, "Next monthly review" if held >= rules.MOMENTUM_REVIEW else None
            return stop, high, rules.short_term_exit(rule, bars, held)
        return chances.Rules(after_close, lambda side, price, qty: costs.charges(style, side, price, qty), rules.STOCK_TARGET_R)

    def _follow(self, c, market: Market, day: date, symbol: str, bars: list | None) -> None:
        for x in self.store.all("SELECT * FROM chances WHERE market=? AND symbol=? AND source!=? AND signal_day<? AND "
                                "status IN ('WAITING','OPEN')", market.code, symbol, INTRADAY, day.isoformat()):
            chances.save(c, chances.follow(x, bars, day, self._rules(x["source"], x["strategy"])))

    def _intraday_results(self, market: Market) -> bool | None:
        """After the close, replay the day's intraday setups on one-minute prices."""
        now, done, late = self.clock(), market.last_completed(self.clock()), []
        if now < done.close + SCAN_DELAY:
            return None
        if now < self._retry.get("results", now):
            return False
        for x in self.store.all("SELECT c.*, s.key FROM chances c JOIN setups s ON s.id=c.ref WHERE c.source=? AND "
                                "c.status='WAITING' AND c.signal_day<=?", INTRADAY, done.day.isoformat()):
            day = date.fromisoformat(x["signal_day"])
            bars = self.feeds["IN"].minutes(x["key"], day)
            if not bars and day == done.day:
                late.append(x["symbol"])
                continue
            got = rules.intraday_result(x, bars) if bars else "No one-minute prices were available"
            if isinstance(got, str):
                x.update(status=chances.MISSED, leave=got)
            else:
                x.update(status=chances.DONE, entry=got[0], mark=got[1], leave=got[2], opened=x["signal_day"], closed=x["signal_day"])
                x.update(chances.result(x, got[1], self._rules(INTRADAY, x["strategy"])))
            with self.store.tx() as c:
                chances.save(c, x)
        if late:
            self._retry["results"] = now + SCAN_RETRY
            raise DataError(f"Waiting for one-minute prices for {', '.join(late)}")
        return None

    def _after_close(self, c, market: Market, symbol: str, bars: list) -> None:
        """Move trailing stops and set rule-based exits for a held stock. Monthly picks leave in _monthly."""
        for t in self.store.all("SELECT * FROM paper_trades WHERE market=? AND symbol=? AND closed_at IS NULL "
                                "AND legs IS NULL", market.code, symbol):
            last = bars[-1].close
            if t["frozen"] or abs(last / t["last_close"] - 1) > JUMP:
                continue  # the next live quote pauses it
            # Live prices already move the stop. The bar adds what was missed, except from before the purchase.
            missed = last if bars[-1].day.isoformat() <= t["opened_day"] else bars[-1].high if t["direction"] > 0 else bars[-1].low
            stop, high = follow_stop(t["style"], t["stop"], t["high"], missed, t["direction"])
            held = sum(b.day.isoformat() >= t["opened_day"] for b in bars[-30:])
            leave = None if t["style"] == MONTHLY else rules.short_term_exit(t["rule"], bars, held)
            c.execute("UPDATE paper_trades SET stop=?, high=?, last_close=?, exit_reason=COALESCE(exit_reason,?) WHERE id=?",
                      (stop, high, last, leave, t["id"]))

    def _expire(self, market: Market) -> None:
        now, today = self.clock(), market.local_date(self.clock())
        self.store.run("UPDATE setups SET status='EXPIRED', note=CASE note WHEN '' THEN 'Not traded in its session' "
                       "ELSE note END WHERE market=? AND status='WAITING' AND session_day<?", market.code, today.isoformat())
        if market.is_session(today) and now >= market.session(today).close:
            self.store.run("UPDATE setups SET status='EXPIRED', note=CASE note WHEN '' THEN 'Not traded in its session' "
                           "ELSE note END WHERE market=? AND status='WAITING' AND session_day=?",
                           market.code, today.isoformat())

    # ── entries ─────────────────────────────────────────────────────────────
    def _blocked(self, style: str, day: str) -> str | None:
        """Why this style can't open a trade right now."""
        cfg = self.settings.style(style)
        if self.halted or not self.is_on:
            return "Paper trading is off"
        if not cfg.trade:
            return f"{LABELS[style]} is set to list only"
        if self.store.get(f"stopped:{style}"):
            return "Stopped at its drawdown limit"
        if self.store.get(f"locked:{style}") == day:
            return "Daily loss limit reached"
        count = self.store.one("SELECT COALESCE(SUM(closed_at IS NULL),0) held, COALESCE(SUM(opened_day=?),0) today, "
                               "COALESCE(SUM(closed_at IS NULL AND frozen IS NOT NULL),0) frozen "
                               "FROM paper_trades WHERE style=?", day, style)
        if count["frozen"]:
            return "Confirm the suspected split first"
        if count["held"] >= cfg.max_positions:
            return "All position slots are in use"
        return "Daily trade limit reached" if count["today"] >= cfg.max_entries_per_day else None

    def _waiting(self, style: str, day: str) -> list[dict]:
        """Today's waiting setups, best first. Empty when the style can't trade, with the reason noted."""
        found = self.store.all("SELECT * FROM setups WHERE style=? AND session_day=? AND status='WAITING' "
                               "ORDER BY score DESC, symbol", style, day)
        blocked = self._blocked(style, day) if found else None
        if blocked:
            self.store.run("UPDATE setups SET note=? WHERE style=? AND session_day=? AND status='WAITING' AND note!=?",
                           blocked, style, day, blocked)
            return []
        return found

    def _note(self, setup: dict, note: str, skip: bool = False) -> None:
        self.store.run("UPDATE setups SET note=?, status=? WHERE id=? AND status='WAITING'",
                       note, "SKIPPED" if skip else "WAITING", setup["id"])

    def _enter_stocks(self, market: Market, session: Session) -> None:
        day = session.day.isoformat()
        for style in ((SWING_US,) if market.code == "US" else (MONTHLY, SWING)):
            if self._within(session, STOCK_WINDOW) and (found := self._waiting(style, day)):
                ticks = self.feeds[market.code].ticks(x["key"] for x in found)
                for x in found:
                    if self._blocked(style, day):
                        break
                    self._enter_stock(style, x, ticks.get(x["key"]), day)

    def _opening_range(self, market: Market, session: Session) -> None:
        """Once a day, right after the first 15 minutes: rank every liquid stock by how active it was."""
        day, minute = session.day.isoformat(), self._minute(session)
        if minute < RANGE_WINDOW[0] or (self.store.get("range") or {}).get("day") == day:
            return
        if minute >= RANGE_WINDOW[1]:
            self.store.put("range", {"day": day, "checked": 0, "note": "The opening range was missed, so there are "
                                     "no intraday trades today"})
            return
        universe = self.feeds["IN"].universe(session.day)
        previous = market.last_completed(session.open).day.isoformat()
        stats = self.store.all("SELECT * FROM stats WHERE market='IN' AND day=? AND turnover>=?", previous, rules.MIN_TURNOVER)
        stats = [s for s in stats if s["symbol"] in universe.keys]
        if not stats:
            self.store.put("range", {"day": day, "checked": 0, "note": "No finished scan from the last session, so "
                                     "there are no intraday trades today"})
            return
        ticks, found = self.feeds["IN"].ticks(s["key"] for s in stats), []
        for s in stats:
            t = ticks.get(s["key"])
            if self._stale(t) or not (t.open and t.high and t.low):
                continue
            signal = rules.opening_range(t.open, t.high, t.low, t.price, t.volume, s["volume"], s["atr"])
            if signal and (signal.direction > 0 or s["symbol"] in universe.shortable):
                found.append((s, signal))
        found.sort(key=lambda x: -x[1].score)
        with self.store.tx() as c:
            for i, (s, signal) in enumerate(found[:10]):
                self._list(c, INTRADAY, "IN", s["symbol"], s["key"], signal, session.day, i < rules.INTRADAY_CANDIDATES,
                           f"Listed only: outside the {rules.INTRADAY_CANDIDATES} most active",
                           found=(session.day, signal.price),
                           traits=self._traits(s["atr"], signal.price, [], signal.direction))
            self.store.put("range", {"day": day, "checked": len(ticks), "note": None})

    def _enter_intraday(self, market: Market, session: Session) -> None:
        day = session.day.isoformat()
        if self._within(session, (rules.RANGE_MINUTES, rules.LAST_ENTRY_MINUTE)) and (found := self._waiting(INTRADAY, day)):
            ticks = self.feeds["IN"].ticks(x["key"] for x in found)
            for x in found:
                t = ticks.get(x["key"])
                if self._blocked(INTRADAY, day):
                    break
                if self._stale(t) or x["direction"] * (t.price - x["price"]) < 0:
                    self._note(x, self._stale(t) or f"Waiting for {x['price']:.2f}")
                elif x["direction"] * (t.price - x["price"]) > 0.5 * x["stop_distance"]:
                    self._note(x, "Moved too far past its trigger before it could be entered", skip=True)
                elif (t.upper and t.price > t.upper * (1 - NEAR_CIRCUIT)) or (t.lower and t.price < t.lower * (1 + NEAR_CIRCUIT)):
                    self._note(x, "Too close to its circuit limit, where it may be impossible to exit", skip=True)
                else:
                    self._enter_stock(INTRADAY, x, t, day)

    def _enter_stock(self, style: str, x: dict, t: Tick | None, day: str) -> None:
        stale, side = self._stale(t), x["direction"]
        if stale:
            return self._note(x, f"Waiting: {stale}")
        book = t.ask if side > 0 else t.bid
        price = (max(t.price, book or 0) if side > 0 else min(t.price, book or t.price)) * (1 + side * costs.SLIPPAGE)
        if style != INTRADAY and price > x["price"]:
            return self._note(x, f"Waiting: {price:.2f} is above the {x['price']:.2f} limit")
        fx = self.usd_inr() if x["market"] == "US" else 1.0
        if not fx:
            return self._note(x, "Waiting for a USD/INR rate")
        cfg, account = self.settings.style(style), self.account(style)
        value = min(account["free"], account["equity"] / cfg.max_positions) / fx
        risk = cfg.risk_per_trade * (account["equity"] / self.settings.capital if style == MONTHLY else 1)
        qty, refusal = rules.stock_size(style, price, x["stop_distance"], risk / fx, value)
        if refusal:
            return self._note(x, refusal, skip=True)
        fee = costs.charges(style, "BUY" if side > 0 else "SELL", price, qty)
        self._open(x, day, qty=qty, fx=fx, entry=price, entry_charges=fee, stop=price - side * x["stop_distance"],
                   target=price + side * (rules.INTRADAY_TARGET_R if style == INTRADAY else rules.STOCK_TARGET_R) * x["stop_distance"],
                   max_loss=qty * x["stop_distance"] * fx, tied=(qty * price + fee) * fx, mark=t.price, mark_at=t.at)

    def _enter_options(self, market: Market, session: Session) -> None:
        day = session.day.isoformat()
        if not self._within(session, OPTION_WINDOW):
            return
        universe, tried = self.feeds["IN"].universe(session.day), 0
        for x in self._waiting(OPTIONS, day):
            if tried >= CHAINS_PER_CYCLE or self._blocked(OPTIONS, day):
                break
            tried += 1
            deal = self._price_spread(market, session, x, universe, self.settings.OPTIONS.risk_per_trade, self.account(OPTIONS)["free"])
            if isinstance(deal, str):
                self._note(x, deal, skip=not deal.startswith("Waiting"))
            else:
                self._open(x, day, **deal)
        self._shadow(OPTIONS, day, CHAINS_PER_CYCLE - tried,
                     lambda x: self._price_spread(market, session, x, universe, float("inf"), float("inf")))

    def _price_spread(self, market: Market, session: Session, x: dict, universe, risk: float, cash: float) -> dict | str:
        """What _open needs, or why not. A reason that starts with "Waiting" may pass."""
        feed, u = self.feeds["IN"], universe.underlyings.get(x["symbol"])
        expiry = next((e for e in u.lots if self._far_enough(market, session.day, e, u.kind == "INDEX")), None) if u else None
        if not expiry:
            return "No suitable expiry is listed"
        try:
            spot, rows, tick = self._live_chain(u.key, expiry)
        except NotLive as e:
            return str(e)
        deal = rules.debit_spread(rows, spot, x["direction"], u.lots[expiry], risk, cash, u.kind)
        if isinstance(deal, str):
            return deal
        if old := self._old_price([leg.key for leg in deal.legs]):
            return old
        points = abs(deal.legs[0].strike - deal.legs[1].strike)
        return dict(qty=deal.qty, fx=1.0, entry=deal.debit, entry_charges=rules.fees(deal.legs, deal.qty, False),
                    stop=deal.debit * (1 - rules.OPTION_STOP), target=deal.debit + rules.OPTION_TAKE * (points - deal.debit),
                    max_loss=deal.max_loss, tied=deal.margin, mark=deal.legs[0].exit - deal.legs[1].exit, mark_at=tick.at,
                    legs=[leg.__dict__ for leg in deal.legs], expiry=expiry.isoformat(),
                    exit_by=self._exit_by(market, expiry, u.kind == "INDEX").isoformat())

    def _live_chain(self, key: str, expiry: date) -> tuple[float, list[dict], Tick]:
        """The chain has no timestamp, so the underlying's own quote shows whether it is live."""
        feed = self.feeds["IN"]
        tick = feed.ticks([key]).get(key)
        spot, rows = feed.chain(key, expiry)
        if self._stale(tick) or not spot or abs(spot / tick.price - 1) > 0.005:
            raise NotLive(f"Waiting: {self._stale(tick) or 'the option chain is behind the market'}")
        return spot, rows, tick

    def _old_price(self, keys: list[str]) -> str | None:
        """An index quote looks live even when the market is shut, so every option must have traded just now."""
        quotes = self.feeds["IN"].ticks(keys)
        old = next((s for k in keys if (s := self._stale(q := quotes.get(k)) or (None if q.traded else "no trade today"))), None)
        return old and f"Waiting for fresh option prices: {old}"

    def _shadow(self, style: str, day: str, room: int, price) -> None:
        """Follow options that weren't bought as if they had been, on live prices and by the same rules, but without your
        limits. It shows what skipping them did. These never count as money, and they raise no alerts."""
        blocked = self._blocked(style, day)
        found = self.store.all("SELECT * FROM setups WHERE style=? AND session_day=? AND status IN ('WAITING','SKIPPED','LISTED') "
                               "AND id NOT IN (SELECT setup_id FROM shadow_trades) ORDER BY status='LISTED', score DESC, symbol", style, day)
        listed = self.store.one("SELECT COUNT(*) n FROM shadow_trades t JOIN setups s ON s.id=t.setup_id "
                                "WHERE s.status='LISTED' AND t.style=? AND t.opened_day=?", style, day)["n"]
        # How often each was tried, so one without usable prices can't hold up the others. 99: it can't be bought at all.
        saved = self.store.get(f"shadowed:{style}") or {}
        tried = saved["ids"] if saved.get("day") == day else {}
        for x in sorted(found, key=lambda x: (x["status"] == "LISTED", tried.get(x["id"], 0))):
            if room <= 0:
                break
            if tried.get(x["id"], 0) >= (3 if x["status"] == "LISTED" else 99) or (x["status"] == "WAITING" and not blocked) or (x["status"] == "LISTED" and listed >= SHADOW_LISTED):
                continue
            room -= 1
            try:
                deal = price(x)
            except DataError as e:  # these are extras, so a failed request mustn't stop the step
                deal = f"Waiting: {e}"
            if isinstance(deal, dict):
                self._open(x, day, **deal, shadow=True)
                listed += x["status"] == "LISTED"
            else:
                tried[x["id"]] = tried.get(x["id"], 0) + 1 if deal.startswith("Waiting") else 99
                self.store.put(f"shadowed:{style}", {"day": day, "ids": tried})

    def _option_day(self, market: Market, session: Session) -> None:
        """Note at 9:30 AM where most options are open. When Nifty breaks through and sellers leave, buy one lot."""
        day, minute, feed = session.day.isoformat(), self._minute(session), self.feeds["IN"]
        state = self.store.get("walls") or {}
        if state.get("day") != day:
            if minute < RANGE_WINDOW[0]:
                return
            state = {"day": day, "note": None, "levels": []}
            u = None if minute >= RANGE_WINDOW[1] else feed.universe(session.day).underlyings.get(rules.OPTION_TESTED)
            expiry = min((e for e in u.lots if e >= session.day), default=None) if u else None
            if minute >= RANGE_WINDOW[1]:
                state["note"] = "The 9:30 AM levels were missed, so no option is bought today"
            elif not expiry:
                state["note"] = "No Nifty options are listed"
            elif expiry == session.day:
                state["note"] = "Nifty options expire today, so none is bought"
            else:
                spot, rows, _ = self._live_chain(u.key, expiry)  # raises until it is fresh, so the next cycle tries again
                state.update(expiry=expiry.isoformat(), key=u.key, lot=u.lots[expiry],
                             levels=[[side, *w] for side, w in rules.walls(rows, spot).items() if w])
                if not state["levels"]:
                    raise DataError("Nifty's option chain has no open interest yet")
            self.store.put("walls", state)
            return
        if state["note"] or minute < RANGE_WINDOW[0] + 1:
            return
        if "broke" not in state:
            if minute >= rules.WALL_LAST_MINUTE:
                return
            tick = feed.ticks([state["key"]]).get(state["key"])
            if self._stale(tick) or not any(s * (tick.price - k) > rules.WALL_PASS * k for s, k, _ in state["levels"]):
                return
            spot, rows, _ = self._live_chain(state["key"], date.fromisoformat(state["expiry"]))
            held = {(r["strike"], kind): (r.get(kind) or {}).get("oi") for r in rows for kind in ("CE", "PE")}
            signal = next((x for s, k, oi in state["levels"]
                           if (x := rules.wall_break(s, k, oi, spot, held.get((k, "CE" if s > 0 else "PE"))))), None)
            if not signal:
                return
            state["broke"] = minute
            with self.store.tx() as c:
                self._list(c, OPTION_DAY, "IN", rules.OPTION_TESTED, state["key"], signal, session.day,
                           traits={"short": signal.direction < 0, "late": minute >= rules.LATE_MINUTE})
                self.store.put("walls", state)
        lot = lambda x, *limits: self._price_day_option(session, x, state, *limits)
        in_time = minute - state["broke"] <= rules.WALL_WAIT
        for x in self._waiting(OPTION_DAY, day):
            deal = lot(x, self.settings.OPTION_DAY.risk_per_trade, self.account(OPTION_DAY)["free"]) if in_time else \
                x["note"] or "No usable price in time"
            if isinstance(deal, dict):
                self._open(x, day, **deal)
            else:
                self._note(x, deal, skip=not in_time or not deal.startswith("Waiting"))
        if in_time:
            self._shadow(OPTION_DAY, day, 1, lambda x: lot(x, float("inf"), float("inf")))

    def _price_day_option(self, session: Session, x: dict, state: dict, risk: float, cash: float) -> dict | str:
        try:
            spot, rows, tick = self._live_chain(x["key"], date.fromisoformat(state["expiry"]))
        except NotLive as e:
            return str(e)
        if rules.day_option_exit(x["direction"], spot, x["price"], None):
            return "The price moved back before it could be bought"
        deal = rules.buy_option(rows, spot, x["direction"], state["lot"], risk, cash)
        if isinstance(deal, str):
            return deal
        if old := self._old_price([deal.leg.key]):
            return old
        goal = rules.walls(rows, spot)[x["direction"]]
        return dict(qty=deal.qty, fx=1.0, entry=deal.leg.ask, entry_charges=deal.fees,
                    stop=deal.leg.ask * (1 - rules.DAY_OPTION_STOP), target=None, max_loss=deal.max_loss, tied=deal.cost,
                    mark=deal.leg.bid, mark_at=tick.at, legs=[deal.leg.__dict__], expiry=state["expiry"],
                    exit_by=session.day.isoformat(), level=x["price"], goal=goal[0] if goal else None)

    @staticmethod
    def _exit_by(market: Market, expiry: date, index: bool) -> date:
        """The last session an option is held in: the one before expiry for an index, a week before for a stock,
        because stock options settle in shares."""
        day = expiry - timedelta(days=rules.INDEX_OPTION_EXIT_DAYS if index else rules.STOCK_OPTION_EXIT_DAYS)
        while not market.is_session(day):
            day -= timedelta(days=1)
        return day

    def _far_enough(self, market: Market, day: date, expiry: date, index: bool) -> bool:
        if not index:
            return (expiry - day).days >= rules.STOCK_OPTION_MIN_DAYS
        return expiry > day and self._sessions(market, day.isoformat(), self._exit_by(market, expiry, True)) >= rules.OPTION_MIN_SESSIONS

    def _open(self, x: dict, day: str, *, qty, fx, entry, entry_charges, stop, target, max_loss, tied, mark, mark_at,
              legs=None, expiry=None, exit_by=None, level=None, goal=None, shadow=False) -> None:
        trade_id = uuid.uuid4().hex
        row = {"id": trade_id, "setup_id": x["id"], "style": x["style"], "market": x["market"], "symbol": x["symbol"],
               "key": x["key"], "rule": x["rule"], "direction": 1 if legs else x["direction"], "qty": qty,
               "legs": json.dumps(legs) if legs else None, "expiry": expiry, "exit_by": exit_by, "fx": fx,
               "entry": entry, "entry_charges": entry_charges, "stop": stop, "target": target, "high": entry,
               "last_close": mark, "max_loss": max_loss, "tied": tied, "mark": mark, "mark_at": mark_at.isoformat(),
               "opened_day": day, "opened_at": utcnow(), "level": level, "goal": goal}
        row["pnl"] = self._value(row, mark, legs)[0]
        columns = f"({','.join(row)}) VALUES ({','.join('?' * len(row))})"
        if shadow:
            self.store.run(f"INSERT OR IGNORE INTO shadow_trades {columns}", *row.values())
            return
        # Audit first: if the ledger can't be written, this raises and there is no trade.
        record_event("SCANNER_PAPER_ENTRY", {k: row[k] for k in ("style", "symbol", "direction", "qty", "entry",
                                                                 "entry_charges", "max_loss", "mark_at", "legs")}, entity_id=trade_id)
        with self.store.tx() as c:
            # Checked again inside the transaction, so a halt that came in meanwhile wins.
            if not self._blocked(x["style"], day) and \
                    c.execute("UPDATE setups SET status='TRADED', note='' WHERE id=? AND status='WAITING'", (x["id"],)).rowcount:
                c.execute(f"INSERT INTO paper_trades {columns}", tuple(row.values()))
                return
        record_event("SCANNER_PAPER_ENTRY_ABANDONED", {"symbol": x["symbol"]}, entity_id=trade_id)

    # ── open trades ─────────────────────────────────────────────────────────
    def _value(self, t: dict, price: float, legs: list[dict] | None) -> tuple[float, float]:
        """(profit in rupees after all costs, exit charges) if the trade closed at this price."""
        if legs:
            fee = rules.fees([rules.Leg(**leg) for leg in legs], t["qty"], True)
        else:
            fee = costs.charges(t["style"], "SELL" if t["direction"] > 0 else "BUY", price, t["qty"])
        return (t["direction"] * (price - t["entry"]) * t["qty"] - t["entry_charges"] - fee) * t["fx"], fee

    def _manage(self, market: Market, session: Session) -> None:
        held = [{**t, "table": table} for table in ("paper_trades", "shadow_trades") for t in
                self.store.all(f"SELECT * FROM {table} WHERE market=? AND closed_at IS NULL", market.code)]
        if not held:
            return
        legs = {t["id"]: json.loads(t["legs"]) for t in held if t["legs"]}
        ticks = self.feeds[market.code].ticks([t["key"] for t in held] + [g["key"] for x in legs.values() for g in x])
        for t in held:
            code = f"unprotected:{t['id']}"
            tick, now_legs = ticks.get(t["key"]), None
            problem = self._stale(tick)
            if not problem and t["legs"]:
                now_legs = self._leg_prices(session, t, legs[t["id"]], ticks, tick.price)
                if isinstance(now_legs, str):
                    problem, now_legs = now_legs, None
            if t["legs"] and (problem or session.day.isoformat() > t["expiry"]) and self._settle(market, session, t, legs[t["id"]]):
                self.store.clear(market.code, code)
                continue
            if problem and t["table"] == "shadow_trades":
                continue
            if problem:
                self.store.alert(market.code, code, f"{t['symbol']} stop can't be checked: {problem}", "ERROR")
                continue
            self.store.clear(market.code, code)
            if now_legs:
                price = now_legs[0]["bid"] - sum(g["ask"] for g in now_legs[1:])
            elif t["frozen"] or (t["opened_day"] != session.day.isoformat() and (
                    self._listed_split(market, t, tick) or
                    abs(tick.price / t["last_close"] - 1) > JUMP or self._adjusted(market, session, t, tick))):
                self._freeze(t, tick.price)
                if listed := self._listed_split(market, t, tick):  # this desk is paper only
                    try:
                        self.resolve_split(t["id"], listed[0], by="trabot")
                    except Exception:  # it stays paused for you to confirm, and other trades are still checked
                        log.exception("The %s split could not be applied", t["symbol"])
                continue
            else:
                price = tick.price
            self._mark(market, session, t, price, tick, now_legs)

    @staticmethod
    def _leg_prices(session: Session, trade: dict, legs: list[dict], ticks: dict, spot: float) -> list[dict] | str:
        """The legs at their live prices, or what is missing. Closing needs a buyer for the one held and a seller for the other."""
        long, *sold = (ticks.get(g["key"]) for g in legs)
        bid = long.bid if long else None
        if long and not bid and session.day.isoformat() >= trade["exit_by"]:
            held = legs[0]
            worthless = (spot - held["strike"]) * (1 if held["kind"] == "CE" else -1) <= 0
            bid = 0.0 if worthless else None  # nobody wants it this close to expiry, so it is left to lapse
        if bid is None:
            return "nobody is bidding for the option it holds"
        if any(not t or not t.ask for t in sold):
            return "nobody is offering the option it has to buy back"
        return [{**legs[0], "bid": bid, "ask": long.ask or bid},
                *({**g, "bid": t.bid or 0.0, "ask": t.ask} for g, t in zip(legs[1:], sold))]

    def _listed_split(self, market: Market, t: dict, tick: Tick) -> tuple[float, str] | None:
        """A bonus or split that the exchange lists and that fits the price."""
        state = self.store.get(f"scan:{market.code}") or {}
        # last_close is from the last finished scan, unless the trade is paused.
        scanned = "" if t["frozen"] or not state.get("day") else state["day"] if state.get("finished_at") else ""
        after = max(self.store.get(f"checked:{t['id']}") or "", scanned)
        return self.events.split(market.code, t["symbol"], date.fromisoformat(t["opened_day"]), after or None,
                                 t["last_close"], tick.price, tick.previous)

    def _adjusted(self, market: Market, session: Session, t: dict, tick: Tick) -> bool:
        """Whether the exchange changed the previous close, as it does for a bonus issue. A crash doesn't change it."""
        if self.store.get(f"checked:{t['id']}") == session.day.isoformat():
            return False  # you already answered today
        state = self.store.get(f"scan:{market.code}") or {}
        fresh = state.get("finished_at") and state["day"] == market.last_completed(session.open).day.isoformat()
        return bool(fresh and tick.previous and abs(tick.previous / t["last_close"] - 1) > ADJUSTED)

    def _settle(self, market: Market, session: Session, t: dict, legs: list[dict]) -> bool:
        """Close an expired option trade at what the options were worth, from the underlying's close on expiry day.

        NSE settles on the average of the last half hour, so the real amount can differ a little.
        """
        expiry = date.fromisoformat(t["expiry"])
        if session.day <= expiry:
            return False
        bars = self.feeds[market.code].bars({t["symbol"]: t["key"]}, expiry, expiry).get(t["symbol"])
        if not bars:
            return False
        worth = [max(0.0, (bars[-1].close - g["strike"]) * (1 if g["kind"] == "CE" else -1)) for g in legs]
        at_expiry = [{**g, "bid": w, "ask": w} for g, w in zip(legs, worth)]
        self._mark(market, session, {**t, "exit_reason": f"Expired with {t['symbol']} at {bars[-1].close:.2f}"},
                   worth[0] - sum(worth[1:]), Tick(bars[-1].close, market.session(expiry).close), at_expiry)
        return True

    def _mark(self, market: Market, session: Session, t: dict, price: float, tick: Tick, legs: list[dict] | None) -> None:
        side, minute = t["direction"], self._minute(session)
        reason = t["exit_reason"]
        t["stop"], t["high"] = follow_stop(t["style"], t["stop"], t["high"], price, side)
        if not reason and side * (price - t["stop"]) <= 0:
            reason = f"Stop hit at {t['stop']:.2f}"
        elif not reason and t["target"] and side * (price - t["target"]) >= 0:
            reason = f"Target reached at {t['target']:.2f}"
        elif not reason and t["style"] == OPTION_DAY and (gone := rules.day_option_exit(
                1 if legs[0]["kind"] == "CE" else -1, tick.price, t["level"], t["goal"])):
            reason = gone
        elif not reason and t["style"] in (INTRADAY, OPTION_DAY) and (minute >= rules.SQUARE_OFF_MINUTE or t["opened_day"] != session.day.isoformat()):
            reason = "Closed before the end of the day"
        elif not reason and legs:
            today = session.day.isoformat()
            # On its last afternoon, or at the first chance if that was missed. Prices are wide in the first minutes.
            if (today == t["exit_by"] and minute >= rules.SQUARE_OFF_MINUTE) or (today > t["exit_by"] and minute >= rules.RANGE_MINUTES):
                reason = "Closed ahead of expiry"
            elif minute >= rules.SQUARE_OFF_MINUTE and self._sessions(market, t["opened_day"], session.day) >= rules.OPTION_MAX_SESSIONS:
                reason = f"Held for {rules.OPTION_MAX_SESSIONS} sessions"
        if not reason:
            pnl, _ = self._value(t, price, legs)
            self.store.run(f"UPDATE {t['table']} SET mark=?, mark_at=?, pnl=?, stop=?, high=? WHERE id=? AND closed_at IS NULL",
                           price, tick.at.isoformat(), pnl, t["stop"], t["high"], t["id"])
            return
        if not legs:
            book = tick.bid if side > 0 else tick.ask
            price = (min(price, book or price) if side > 0 else max(price, book or price)) * (1 - side * costs.SLIPPAGE)
        pnl, fee = self._value(t, price, legs)
        closed = self.store.run(
            f"UPDATE {t['table']} SET exit=?, exit_charges=?, mark=?, mark_at=?, pnl=?, exit_reason=?, closed_day=?, closed_at=? "
            "WHERE id=? AND closed_at IS NULL", price, fee, price, tick.at.isoformat(), pnl, reason,
            session.day.isoformat(), utcnow(), t["id"])
        if closed and t["table"] == "paper_trades":
            try:
                record_event("SCANNER_PAPER_EXIT", {"style": t["style"], "symbol": t["symbol"], "exit": price, "qty": t["qty"],
                                                    "charges": fee, "pnl_inr": round(pnl, 2), "reason": reason}, entity_id=t["id"])
            except Exception:  # an exit must never be blocked by the ledger
                log.exception("An exit was made, but it could not be written to the audit ledger")
                self.store.alert(market.code, "audit", "The audit ledger can't be written, so new trades are blocked", "ERROR")

    @staticmethod
    def _sessions(market: Market, start: str, end: date) -> int:
        day, n = date.fromisoformat(start), 0
        while day <= end:
            n += market.is_session(day)
            day += timedelta(days=1)
        return n

    def _freeze(self, t: dict, price: float) -> None:
        """Pause a trade. Its value stays at the last trusted price, so a split can't fake a loss."""
        self.store.put(f"suspect:{t['id']}", price)
        if not t["frozen"]:
            why = (f"{t['symbol']} moved from {t['last_close']:.2f} to {price:.2f}. That may be a split, "
                   "so its stop is paused until you confirm.")
            with self.store.tx():
                self.store.run("UPDATE paper_trades SET frozen=? WHERE id=?", why, t["id"])
                self.store.alert(t["market"], f"frozen:{t['symbol']}", why, "ERROR")

    def _limits(self, market: Market, session: Session) -> None:
        cfg, day = self.settings, session.day.isoformat()
        for style in (s for s in STYLES if MARKET_OF[s] == market.code):
            a = self.account(style)
            self.store.run("INSERT INTO style_pnl VALUES (?,?,?) ON CONFLICT(style,day) DO UPDATE SET pnl=excluded.pnl",
                           style, day, a["pnl"])
            if a["day_pnl"] <= -cfg.daily_loss_limit and self.store.get(f"locked:{style}") != day:
                self.store.put(f"locked:{style}", day)
                record_event("SCANNER_DAILY_LOSS_LOCK", {"style": style, "day": day, "limit_inr": cfg.daily_loss_limit})
            peak = max(self.store.get(f"peak:{style}", 0.0), a["pnl"])
            self.store.put(f"peak:{style}", peak)
            limit = MONTHLY_MAX_FALL * (cfg.capital + peak) if style == MONTHLY else cfg.max_drawdown
            if peak - a["pnl"] >= limit and not self.store.get(f"stopped:{style}"):
                why = f"{LABELS[style]} stopped: it is ₹{peak - a['pnl']:,.0f} below its best result"
                self.store.put(f"stopped:{style}", why)
                self.store.alert(market.code, f"drawdown:{style}", why, "ERROR")
                record_event("SCANNER_DRAWDOWN_STOP", {"style": style, "limit_inr": round(limit, 2)})
