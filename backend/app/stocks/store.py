"""Durable SQLite state for the stock desk: orders, fills, cash, positions, trades and settings.

Everything needed to resume after a crash or restart lives here. Fills and the
cash ledger are the record of truth; reconcile() checks positions against them.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS orders (
  id TEXT PRIMARY KEY, idem_key TEXT NOT NULL UNIQUE, market TEXT NOT NULL, symbol TEXT NOT NULL,
  side TEXT NOT NULL CHECK (side IN ('BUY','SELL')), qty REAL NOT NULL, limit_price REAL,
  status TEXT NOT NULL CHECK (status IN ('PROPOSED','APPROVED','SENT','FILLED','REJECTED','EXPIRED','CANCELLED')),
  strategy TEXT, signal_day TEXT, session_day TEXT NOT NULL, stop_distance REAL, score REAL,
  rationale TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS orders_open ON orders (market, status);
CREATE TABLE IF NOT EXISTS fills (
  id INTEGER PRIMARY KEY, order_id TEXT NOT NULL UNIQUE REFERENCES orders(id), market TEXT NOT NULL,
  symbol TEXT NOT NULL, signed_qty REAL NOT NULL, price REAL NOT NULL, charges REAL NOT NULL,
  quote_price REAL NOT NULL, quote_at TEXT NOT NULL, quote_source TEXT NOT NULL, filled_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS splits (
  id INTEGER PRIMARY KEY, market TEXT NOT NULL, symbol TEXT NOT NULL, qty_delta REAL NOT NULL,
  ratio REAL NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cash (
  id INTEGER PRIMARY KEY, market TEXT NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('FUND','TRADE')),
  amount REAL NOT NULL, inr REAL, settles_on TEXT NOT NULL, ref TEXT, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS positions (
  market TEXT NOT NULL, symbol TEXT NOT NULL, qty REAL NOT NULL CHECK (qty > 0), entry REAL NOT NULL,
  entry_charges REAL NOT NULL, stop REAL NOT NULL, high_close REAL NOT NULL, last_close REAL NOT NULL,
  mark REAL NOT NULL, mark_at TEXT NOT NULL, strategy TEXT NOT NULL, opened_at TEXT NOT NULL,
  exit_reason TEXT, frozen TEXT, target REAL, PRIMARY KEY (market, symbol));
CREATE TABLE IF NOT EXISTS trades (
  id INTEGER PRIMARY KEY, market TEXT NOT NULL, symbol TEXT NOT NULL, strategy TEXT NOT NULL, qty REAL NOT NULL,
  entry REAL NOT NULL, exit REAL NOT NULL, charges REAL NOT NULL, net REAL NOT NULL,
  opened_at TEXT NOT NULL, closed_at TEXT NOT NULL, reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS equity (
  market TEXT NOT NULL, session_day TEXT NOT NULL, equity REAL NOT NULL, pnl REAL NOT NULL, at TEXT NOT NULL,
  PRIMARY KEY (market, session_day));
CREATE TABLE IF NOT EXISTS benchmark (
  market TEXT NOT NULL, session_day TEXT NOT NULL, ret REAL NOT NULL, PRIMARY KEY (market, session_day));
CREATE TABLE IF NOT EXISTS scans (
  market TEXT NOT NULL, session_day TEXT NOT NULL, at TEXT NOT NULL, result TEXT NOT NULL,
  PRIMARY KEY (market, session_day));
CREATE TABLE IF NOT EXISTS alerts (
  market TEXT NOT NULL, code TEXT NOT NULL, level TEXT NOT NULL, message TEXT NOT NULL,
  since TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY (market, code));
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path: str | Path, extra_schema: str = ""):
        self.path = Path(path)
        self._local = threading.local()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(_SCHEMA + extra_schema)
            for table in ("positions", "chances"):
                columns = {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
                if columns and "target" not in columns:  # made by an older version
                    c.execute(f"ALTER TABLE {table} ADD COLUMN target REAL")
            if "asked" not in {r["name"] for r in c.execute("PRAGMA table_info(orders)")}:
                # Whether a cancelled order was still waiting for your approval. Unknown (NULL) counts as yes.
                c.execute("ALTER TABLE orders ADD COLUMN asked INTEGER")

    @contextmanager
    def _connection(self):
        c = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA synchronous=FULL")
        c.execute("PRAGMA foreign_keys=ON")
        try:
            yield c
        finally:
            c.close()

    @contextmanager
    def tx(self):
        """All-or-nothing write transaction. Nested use joins the outer transaction."""
        active = getattr(self._local, "conn", None)
        if active is not None:
            yield active
            return
        with self._connection() as c:
            c.execute("BEGIN IMMEDIATE")
            self._local.conn = c
            try:
                yield c
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
            finally:
                self._local.conn = None

    def all(self, sql: str, *args) -> list[dict]:
        active = getattr(self._local, "conn", None)
        if active is not None:
            return [dict(r) for r in active.execute(sql, args)]
        with self._connection() as c:
            return [dict(r) for r in c.execute(sql, args)]

    def one(self, sql: str, *args) -> dict | None:
        rows = self.all(sql, *args)
        return rows[0] if rows else None

    def run(self, sql: str, *args) -> int:
        with self.tx() as c:
            return c.execute(sql, args).rowcount

    def get(self, key: str, default=None):
        row = self.one("SELECT v FROM kv WHERE k=?", key)
        return json.loads(row["v"]) if row else default

    def put(self, key: str, value) -> None:
        self.run("INSERT INTO kv VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", key, json.dumps(value))

    # ── cash ────────────────────────────────────────────────────────────────
    def cash(self, market: str, settled_by: str | None = None) -> float:
        """Total cash, or only cash settled on or before a local date."""
        row = self.one("SELECT COALESCE(SUM(amount),0) s FROM cash WHERE market=? AND settles_on<=?",
                       market, settled_by or "9999-12-31")
        return round(row["s"], 6)

    def funded(self, market: str) -> tuple[float, float]:
        """Net money put in, as (local currency, rupees)."""
        row = self.one("SELECT COALESCE(SUM(amount),0) a, COALESCE(SUM(inr),0) i FROM cash "
                       "WHERE market=? AND kind='FUND'", market)
        return row["a"], row["i"]

    # ── alerts ──────────────────────────────────────────────────────────────
    def alert(self, market: str, code: str, message: str, level: str = "WARN") -> None:
        now = utcnow()
        self.run("INSERT INTO alerts VALUES (?,?,?,?,?,?) ON CONFLICT(market,code) DO UPDATE SET "
                 "level=excluded.level, message=excluded.message, updated_at=excluded.updated_at",
                 market, code, level, message[:500], now, now)

    def clear(self, market: str, code: str) -> None:
        if self.one("SELECT 1 FROM alerts WHERE market=? AND code=?", market, code):
            self.run("DELETE FROM alerts WHERE market=? AND code=?", market, code)

    # ── integrity ───────────────────────────────────────────────────────────
    def reconcile(self) -> list[str]:
        """Compare positions and cash with the fill history. Returns the differences found."""
        problems = []
        expected: dict[tuple, float] = {}
        for r in self.all("SELECT market, symbol, SUM(q) q FROM (SELECT market, symbol, signed_qty q FROM fills "
                          "UNION ALL SELECT market, symbol, qty_delta FROM splits) GROUP BY market, symbol"):
            if abs(r["q"]) > 1e-6:
                expected[(r["market"], r["symbol"])] = r["q"]
        actual = {(p["market"], p["symbol"]): p["qty"] for p in self.all("SELECT * FROM positions")}
        for key in sorted(expected.keys() | actual.keys()):
            if abs(expected.get(key, 0) - actual.get(key, 0)) > 1e-6:
                problems.append(f"{key[0]} {key[1]}: holding {actual.get(key, 0)}, fills say {expected.get(key, 0)}")
        flows = {r["market"]: r["f"] for r in
                 self.all("SELECT market, SUM(-signed_qty*price-charges) f FROM fills GROUP BY market")}
        ledger = {r["market"]: r["f"] for r in
                  self.all("SELECT market, SUM(amount) f FROM cash WHERE kind='TRADE' GROUP BY market")}
        for m in sorted(flows.keys() | ledger.keys()):
            if abs(flows.get(m, 0) - ledger.get(m, 0)) > 0.01:
                problems.append(f"{m} cash: ledger {ledger.get(m, 0):.2f}, fills say {flows.get(m, 0):.2f}")
        return problems
