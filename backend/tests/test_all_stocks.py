"""Scanning every liquid stock: the shared price cache, the instrument list, and the desk's own scan."""
import gzip
import json
import tracemalloc
from datetime import date, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.scanner import api as scanner_api
from app.scanner.feeds import Underlying, Universe
from app.stocks import data, engine
from app.stocks.data import DataError, UpstoxIndia, instrument_rows
from tests.test_live_orders import w  # noqa: F401
from tests.test_stocks_desk import trend, world  # noqa: F401

DAY = date(2027, 1, 5)


def pack(rows):
    return gzip.compress(json.dumps(rows).encode())


def test_the_instrument_list_is_read_in_pieces_without_losing_any():
    rows = [{"n": i, "name": 'M&M "}{" ₹ ' + "x" * (i % 90), "deep": [{"a": {}}]} for i in range(9000)]
    raw = pack(rows)
    assert list(instrument_rows(raw)) == rows and list(instrument_rows(pack([]))) == []
    tracemalloc.start()
    for _ in instrument_rows(raw):
        pass
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 4e6 and list(instrument_rows(gzip.compress(json.dumps(rows, indent=1).encode()))) == rows


@pytest.mark.parametrize("text", ['[{"a":1},{"b":', '[{"a":1}', "<html>", ""])
def test_a_cut_off_instrument_list_is_an_error(text):
    with pytest.raises(DataError):
        list(instrument_rows(gzip.compress(text.encode())))


@pytest.fixture
def upstox(monkeypatch):
    monkeypatch.setattr(data, "MIN_GAP", 0)
    asked, last = [], {"day": DAY}

    def answer(r: httpx.Request):
        if r.url.host == "assets.upstox.com":
            return httpx.Response(200, content=pack([{"segment": "NSE_EQ", "instrument_type": "EQ", "trading_symbol": s,
                                                       "instrument_key": f"NSE_EQ|{s}"} for s in "ABCDE"]))
        asked.append(r.url.path.split("/")[-5].split("|")[-1])
        days = [last["day"] - timedelta(days=i) for i in range(4)]
        return httpx.Response(200, json={"data": {"candles": [[f"{d}T00:00:00+05:30", 10, 12, 9, 11, 100, 0] for d in days]}})
    u = UpstoxIndia("tok", httpx.MockTransport(answer))
    u.asked, u.last = asked, last
    return u


def test_each_stock_is_fetched_once_a_day_for_every_user_of_the_prices(upstox):
    long, short = DAY - timedelta(days=3), DAY - timedelta(days=1)
    assert len(upstox.daily_bars(["A"], long, DAY)["A"]) == 4
    again = upstox.daily_bars(["A"], short, DAY)["A"]
    assert [b.day for b in again] == [short, DAY] and again[0].close == 11 and upstox.asked == ["A"]
    upstox.daily_bars(["A"], long - timedelta(days=9), DAY)  # a longer history isn't in the cache
    upstox.daily_bars(["A"], long, DAY + timedelta(days=1))
    assert upstox.asked == ["A"] * 3 and len(upstox._bars) == 1


def test_a_late_price_is_asked_for_again_later(upstox, monkeypatch):
    upstox.last["day"] = DAY - timedelta(days=1)
    upstox.history("NSE_EQ|A", DAY, DAY)
    upstox.history("NSE_EQ|A", DAY, DAY)
    assert len(upstox.asked) == 1
    monkeypatch.setattr(data, "BARS_RETRY", -1)
    upstox.history("NSE_EQ|A", DAY, DAY)
    assert len(upstox.asked) == 2


def test_warming_works_in_batches(upstox):
    left = [upstox.warm("ABCDE?", DAY, DAY, 2) for _ in range(4)]
    assert left == [3, 1, 0, 0] and len(upstox.asked) == 5


# ── the desk ────────────────────────────────────────────────────────────────

def scan_all(world, liquid):  # noqa: F811
    world.desk.update_settings({"mode": "AUTO", "IN": {"universe": "ALL", "symbols": ["NOTUSED"]}})
    world.desk.liquid = liquid
    world.desk.switch(True)


def test_the_desk_can_scan_every_liquid_stock(world):  # noqa: F811
    asked = []
    scan_all(world, lambda code, day: asked.append((code, day)) or ["AAA", "BBB"])
    world.go("2027-01-04T17:00:00+05:30")
    assert asked == [("IN", date(2027, 1, 4))] and {o["symbol"] for o in world.orders()} == {"AAA", "BBB"}


def test_it_waits_quietly_for_the_scanner_then_warns(world):  # noqa: F811
    ready = []
    scan_all(world, lambda code, day: ready or None)
    world.go("2027-01-04T17:00:00+05:30")
    assert not world.orders() and "scan" not in world.alerts()
    world.go("2027-01-04T18:30:00+05:30")
    assert "scan" in world.alerts()
    ready.append("AAA")
    world.go("2027-01-04T18:46:00+05:30")
    assert world.orders() and "scan" not in world.alerts()


def test_prices_are_read_a_batch_at_a_time_so_stops_keep_running(world):  # noqa: F811
    left = [120, 60, 0]
    world.data["IN"].warm = lambda symbols, start, end, limit: left.pop(0)
    scan_all(world, lambda code, day: ["AAA"])
    for minute in range(3):
        assert not world.orders()
        world.go(f"2027-01-04T17:0{minute}:00+05:30")
    assert world.orders() and not left


def test_without_the_scanner_it_says_what_to_do(world):  # noqa: F811
    scan_all(world, None)
    world.go("2027-01-04T17:00:00+05:30")
    alert = world.desk.store.one("SELECT message FROM alerts WHERE code='scan'")
    assert "Choose your own list" in alert["message"]


def test_paper_uses_every_stock_by_default_and_real_money_never_does(w):  # noqa: F811
    saved = w.paper.store.get("settings")
    del saved["IN"]["universe"], saved["US"]["universe"]  # settings saved before this choice existed
    w.paper.store.put("settings", saved)
    assert w.paper.settings.IN.universe == "ALL" == w.paper.settings.US.universe
    assert w.live.settings.IN.universe == "LIST"
    w.live.go_live("IN")
    assert w.live.settings.IN.universe == "LIST" and w.paper.settings.IN.universe == "ALL"


# ── the Options tab ─────────────────────────────────────────────────────────

def test_options_can_be_analysed_for_any_listed_stock(monkeypatch):
    from app import upstox as v2
    feed = type("F", (), {"universe": lambda self, day: Universe({}, frozenset(), {
        "SBIN": Underlying("SBIN", "NSE_EQ|INE1", "STOCK")})})()
    fake = type("S", (), {"feeds": {"IN": feed}, "clock": lambda self: engine.datetime.now(engine.timezone.utc)})()
    monkeypatch.setattr(scanner_api, "_scanner", fake)
    asked = []

    async def expiries(key):
        asked.append(key)
        raise RuntimeError("stop here")
    monkeypatch.setattr(v2, "option_expiries", expiries)
    web = TestClient(main.app)
    assert web.get("/api/scanner/underlyings").json() == {"underlyings": ["SBIN"]}
    web.post("/api/options/analyze", json={"underlying": "sbin"})
    web.post("/api/options/analyze", json={"underlying": "NIFTY"})
    r = web.post("/api/options/analyze", json={"underlying": "NOPE"})
    assert asked == ["NSE_EQ|INE1", "NIFTY"] and "no options on NOPE" in r.json()["detail"]
