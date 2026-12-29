import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.state import RuntimeState
from app.stocks.store import Store

LIB = Path(__file__).parents[2] / "deploy" / "oracle" / "lib"
NOW = datetime(2026, 12, 29, 5, 0, tzinfo=timezone.utc)


def load(name):
    spec = importlib.util.spec_from_file_location(name, LIB / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


attention, healthcheck = load("attention"), load("healthcheck")


def book(path, *alerts, halt=None):
    store = Store(str(path))
    for code, level, since, updated in alerts:
        store.run("INSERT INTO alerts VALUES ('IN',?,?,?,?,?)", code, level, "RELIANCE 10 shares",
                  (NOW - timedelta(minutes=since)).isoformat(), (NOW - timedelta(minutes=updated)).isoformat())
    if halt:
        store.put("halt", halt)


@pytest.mark.parametrize("alerts,halt,expected", [
    ([], None, ""),
    ([("setup", "SETUP", 90, 0), ("login", "WARN", 90, 0)], None, ""),
    ([("login", "ERROR", 0, 0)], None, "REAL MONEY: 1 open problem"),
    ([("sell:TCS", "ERROR", 900, 900), ("gate", "ERROR", 1, 1)], None, "REAL MONEY: 2 open problems"),
    ([("quotes", "ERROR", 2, 0)], None, ""),                       # a blip
    ([("quotes", "ERROR", 12, 0)], None, "REAL MONEY: 1 open problem"),
    ([("scan", "ERROR", 600, 5)], None, ""),                       # waiting for the evening's prices
    ([("scan", "ERROR", 1000, 5)], None, "REAL MONEY: 1 open problem"),
    ([("cycle", "ERROR", 900, 600)], None, ""),                    # stopped long ago
    ([], "Halted by you", ""),
    ([], "Drawdown of ₹5,000 reached the ₹5,000 limit", "REAL MONEY: trading was halted automatically")])
def test_what_needs_attention(tmp_path, alerts, halt, expected):
    book(tmp_path / "stocks-live.db", *alerts, halt=halt)
    assert attention.summary(tmp_path, NOW) == expected


def test_real_money_comes_first_and_other_databases_are_ignored(tmp_path):
    import sqlite3
    book(tmp_path / "stocks.db", ("frozen:TCS", "ERROR", 5, 5))
    book(tmp_path / "stocks-live.db", ("sell:TCS", "ERROR", 5, 5))
    sqlite3.connect(tmp_path / "audit.db").execute("CREATE TABLE audit (id)")
    assert attention.summary(tmp_path, NOW) == "REAL MONEY: 1 open problem; paper: 1 open problem"


@pytest.mark.parametrize("found,ok,body", [
    ("", True, "OK"), ("REAL MONEY: 1 open problem", False, "REAL MONEY: 1 open problem. Open the Trabot dashboard.")])
def test_trade_problems_go_to_their_own_check(monkeypatch, found, ok, body):
    sent = []
    monkeypatch.setenv("HEALTHCHECK_TRADES_URL", "https://hc.example/trades")
    monkeypatch.setattr(healthcheck, "check_backend", lambda: ([], "STOPPED"))
    monkeypatch.setattr(healthcheck, "check_server", lambda: [])
    monkeypatch.setattr(healthcheck, "restart_if_stuck", lambda ok: None)
    monkeypatch.setattr(healthcheck, "check_trades", lambda: found)
    monkeypatch.setattr(healthcheck, "ping", lambda *a: sent.append(a))
    assert healthcheck.main() == 0   # a trade problem is not a server problem
    assert sent == [(True, "OK. Bot status: STOPPED"), (ok, body, "HEALTHCHECK_TRADES_URL")]


def test_unreadable_alerts_count_as_a_problem(monkeypatch):
    def missing(*a, **k):
        raise FileNotFoundError
    monkeypatch.setattr(healthcheck.subprocess, "run", missing)
    assert healthcheck.check_trades() == "the alerts could not be read"


def test_volume_is_what_traded_between_two_messages():
    """Upstox sends the day's total so far, as text."""
    s = RuntimeState()
    for price, total in ((100, "5000"), (101, "5300"), (102, "5300"), (103, "5450")):
        s.tick("X", {"ltp": price, "received_at": "t", "raw": {"fullFeed": {"marketFF": {"vtt": total}}}})
    s.tick("INDEX", {"ltp": 25000, "received_at": "t", "raw": {"fullFeed": {"indexFF": {}}}})
    assert [h["volume"] for h in s.tick_history["X"]] == [0, 300, 0, 150]
    assert s.tick_history["INDEX"][0]["volume"] == 0
