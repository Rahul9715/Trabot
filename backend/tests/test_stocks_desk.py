"""Stock desk: calendars, costs, sizing, signals, order lifecycle, limits, recovery and failure handling."""
import gzip
import json
import time
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.audit as audit
from app.stocks import api, backtest, engine
from app.stocks.costs import order_charges
from app.stocks.data import AlpacaUS, DataError, FrankfurterFx, Quote, UpstoxIndia
from app.stocks.engine import Desk, DeskError
from app.stocks.markets import INDIA, US, CalendarError
from app.stocks.runner import Runner
from app.stocks.settings import DeskSettings
from app.stocks.sizing import size_position
from app.stocks.store import Store
from app.stocks.strategies import STRATEGIES, Bar, find_entry, trailing_stop

UTC = timezone.utc


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC)


def trend(last: date, n=420, start=100.0, step=0.4, volume=1e6) -> list[Bar]:
    """A noisy uptrend ending on `last`, using weekdays only."""
    days, d = [], last
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    out, price = [], start
    for i, day in enumerate(reversed(days)):
        price += step + (1.5 if i % 2 else -1.5)
        out.append(Bar(day, price - 0.5, price + 2, price - 2, price, volume))
    return out


class FakeData:
    def __init__(self, clock):
        self.clock, self.bars, self.prices, self.age, self.error = clock, {}, {}, timedelta(seconds=5), None
        self.previous = {}

    def configured(self):
        return None

    def daily_bars(self, symbols, start, end):
        if self.error:
            raise self.error
        return {s: [b for b in self.bars[s] if b.day <= end] for s in symbols if s in self.bars}

    def quotes(self, symbols):
        return {s: Quote(self.prices[s], self.clock() - self.age, "test", previous=self.previous.get(s)) for s in symbols if s in self.prices}


class FakeFx:
    rate, day = 95.0, date(2027, 1, 4)

    def usd_inr(self):
        return self.rate, self.day


class World:
    """A desk with a movable clock. Monday 2027-01-04 has closed; Tuesday is the entry session."""

    def __init__(self, path):
        self.now = at("2027-01-04T17:00:00+05:30")
        self.path = path
        self.fx = FakeFx()
        self.data = {c: FakeData(lambda: self.now) for c in ("IN", "US")}
        self.data["IN"].bars = {"AAA": trend(date(2027, 1, 4)), "BBB": trend(date(2027, 1, 4), step=0.2)}
        self.data["US"].bars = {"XYZ": trend(date(2027, 1, 4), start=20)}
        self.open_desk()
        self.desk.update_settings({"IN": {"symbols": ["AAA", "BBB"], "universe": "LIST", "strategy": "MOMENTUM"},
                                   "US": {"symbols": ["XYZ"], "universe": "LIST", "strategy": "MOMENTUM"}})

    def open_desk(self):
        self.desk = Desk(Store(self.path), self.data, self.fx, clock=lambda: self.now)
        return self.desk

    def go(self, text, code="IN"):
        self.now = at(text)
        self.desk.cycle(code)

    def orders(self, **where):
        rows = self.desk.store.all("SELECT * FROM orders ORDER BY created_at, score DESC")
        return [r for r in rows if all(r[k] == v for k, v in where.items())]

    def position(self, symbol="AAA"):
        return self.desk.store.one("SELECT * FROM positions WHERE symbol=?", symbol)

    def alerts(self):
        return {a["code"] for a in self.desk.store.all("SELECT code FROM alerts")}

    def buy(self):
        """Take AAA through a full automatic entry and return the position."""
        self.desk.update_settings({"mode": "AUTO", "IN": {"max_positions": 1}})
        self.desk.switch(True)
        self.go("2027-01-04T17:00:00+05:30")
        price = self.data["IN"].bars["AAA"][-1].close
        self.data["IN"].prices = {"AAA": price, "BBB": 1e9}
        self.go("2027-01-05T09:21:00+05:30")
        assert self.position(), self.orders()
        return self.position()


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "DB_PATH", tmp_path / "audit.db")
    return World(tmp_path / "stocks.db")


# ── calendars ───────────────────────────────────────────────────────────────

def test_sessions_follow_us_daylight_saving_and_early_closes():
    assert US.session(date(2027, 1, 5)).open == at("2027-01-05T14:30:00+00:00")
    assert US.session(date(2027, 7, 6)).open == at("2027-07-06T13:30:00+00:00")
    assert US.session(date(2027, 11, 26)).close == at("2027-11-26T18:00:00+00:00")
    assert INDIA.session(date(2027, 1, 5)).open == at("2027-01-05T03:45:00+00:00")


def test_holidays_and_weekends_are_closed():
    assert INDIA.current_session(at("2027-01-26T11:00:00+05:30")) is None
    assert INDIA.next_session(date(2027, 3, 19)).day == date(2027, 3, 23)
    assert US.last_completed(at("2027-01-04T20:59:00+00:00")).day == date(2026, 12, 31)


def test_calendar_fails_closed_outside_its_range():
    with pytest.raises(CalendarError):
        INDIA.current_session(at("2028-01-04T11:00:00+05:30"))


# ── costs and sizing ────────────────────────────────────────────────────────

def test_india_and_us_charges():
    # Rs 25,000: 20 brokerage, 25 STT, 3.75 stamp, 0.77 exchange, 0.025 SEBI, 18% GST on 20.79
    assert order_charges("IN", "BUY", 1000, 25) == pytest.approx(53.29, abs=0.02)
    assert order_charges("IN", "SELL", 1000, 25) > order_charges("IN", "BUY", 1000, 25)
    # $200: $1 minimum brokerage, $0.01 IFSCA, $0.01 CAT, 18% GST
    assert order_charges("US", "BUY", 200, 1) == pytest.approx(1.20, abs=0.01)
    assert order_charges("US", "BUY", 200, 100) == pytest.approx(20 + 1 + 0.01 + 0.18 * 21, abs=0.01)


def test_size_respects_risk_cash_and_whole_shares():
    s = size_position(INDIA, 100, 5, 500, 25000, 12500, 0.5, 5)
    assert s.qty == 100 and s.reason is None
    s = size_position(INDIA, 100, 20, 500, 1000, 12500, 0.99, 0)
    assert s.qty * 100 + order_charges("IN", "BUY", 100, s.qty) <= 1000
    assert size_position(INDIA, 30000, 900, 500, 25000, 12500, 0.5, 5).qty == 0
    assert 0 < size_position(US, 500, 20, 10.5, 263, 263, 0.5, 5).qty < 1


def test_cost_gate_refuses_a_small_us_trade():
    s = size_position(US, 100, 5, 5.26, 263, 263, 0.25, 5)
    assert s.qty == 0 and "at risk" in s.reason


# ── strategies and backtest ─────────────────────────────────────────────────

def test_momentum_wants_an_uptrend_and_breakout_wants_volume():
    up, down = trend(date(2027, 1, 4)), trend(date(2027, 1, 4), start=400, step=-0.4)
    assert find_entry(up, STRATEGIES["MOMENTUM"]) and not find_entry(down, STRATEGIES["MOMENTUM"])
    assert find_entry(up[:100], STRATEGIES["MOMENTUM"]) is None
    top = up[-1]._replace(close=up[-1].close + 10, high=up[-1].high + 10)
    assert find_entry([*up[:-1], top], STRATEGIES["BREAKOUT"]) is None
    assert find_entry([*up[:-1], top._replace(volume=3e6)], STRATEGIES["BREAKOUT"])


def test_trailing_stop_never_moves_down():
    bars, s = trend(date(2027, 1, 4)), STRATEGIES["MOMENTUM"]
    raised, high = trailing_stop(bars, s, 1.0, 1.0)
    assert raised == high == bars[-1].high
    assert trailing_stop(bars[:-20], s, raised, high)[0] >= raised


def test_backtest_does_not_look_ahead_and_adds_up():
    bars = trend(date(2027, 1, 4))
    args = ("IN", STRATEGIES["MOMENTUM"], 25000, 500, 1)
    full = backtest.run(args[0], {"AAA": bars}, *args[1:])
    assert full["trades"] >= 1
    assert full["net"] == pytest.approx(sum(t["net"] for t in full["trades_list"]), abs=0.1)
    # Changing only the future must not change trades already closed.
    crash = [b._replace(low=1.0) if i > 350 else b for i, b in enumerate(bars)]
    again = backtest.run(args[0], {"AAA": crash}, *args[1:])
    cut = bars[350].day.isoformat()
    assert [t for t in full["trades_list"] if t["closed"] < cut] == \
           [t for t in again["trades_list"] if t["closed"] < cut]


# ── order lifecycle ─────────────────────────────────────────────────────────

def test_approval_mode_waits_for_the_user(world):
    world.desk.switch(True)
    world.go("2027-01-04T17:00:00+05:30")
    proposed = world.orders(status="PROPOSED")
    assert {o["symbol"] for o in proposed} == {"AAA", "BBB"}
    assert proposed[0]["session_day"] == "2027-01-05"
    aaa = next(o for o in proposed if o["symbol"] == "AAA")
    world.data["IN"].prices = {"AAA": world.data["IN"].bars["AAA"][-1].close}
    world.go("2027-01-05T09:21:00+05:30")
    assert world.position() is None
    world.desk.decide(aaa["id"], True)
    world.go("2027-01-05T09:22:00+05:30")
    assert world.position()["qty"] == aaa["qty"]
    with pytest.raises(DeskError):
        world.desk.decide(aaa["id"], True)
    world.go("2027-01-05T10:16:00+05:30")
    assert [o["symbol"] for o in world.orders(status="EXPIRED")] == ["BBB"]


def test_entry_cost_cash_and_audit(world):
    p = world.buy()
    d = world.desk
    assert d.store.cash("IN") == pytest.approx(25000 - p["qty"] * p["entry"] - p["entry_charges"], abs=0.01)
    assert p["stop"] < p["entry"] and p["qty"] == int(p["qty"])
    assert d.store.reconcile() == []
    assert "STOCKS_PAPER_BUY" in {e["event_type"] for e in audit.list_events(50)}
    assert audit.verify_chain()["valid"]


def test_no_entry_without_a_fresh_price_or_above_the_limit(world):
    d = world.desk
    d.update_settings({"mode": "AUTO"})
    d.switch(True)
    world.go("2027-01-04T17:00:00+05:30")
    close = world.data["IN"].bars["AAA"][-1].close
    world.go("2027-01-05T09:21:00+05:30")                      # no price at all
    world.data["IN"].prices = {"AAA": close}
    world.data["IN"].age = timedelta(minutes=10)               # old price
    world.go("2027-01-05T09:22:00+05:30")
    world.data["IN"].age, world.data["IN"].prices = timedelta(0), {"AAA": close * 1.1}  # gapped up
    world.go("2027-01-05T09:23:00+05:30")
    assert world.position() is None
    assert "above" in world.orders(symbol="AAA")[0]["note"]


def test_audit_failure_blocks_entries_but_not_exits(world, monkeypatch):
    d = world.desk
    d.update_settings({"mode": "AUTO", "IN": {"max_positions": 1}})
    d.switch(True)
    world.go("2027-01-04T17:00:00+05:30")
    world.data["IN"].prices = {"AAA": world.data["IN"].bars["AAA"][-1].close}
    working = engine.record_event

    def broken(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(engine, "record_event", broken)
    world.go("2027-01-05T09:21:00+05:30")
    assert world.position() is None and "quotes" in world.alerts()
    monkeypatch.setattr(engine, "record_event", working)
    world.go("2027-01-05T09:22:00+05:30")
    p = world.position()
    monkeypatch.setattr(engine, "record_event", broken)
    world.data["IN"].prices["AAA"] = p["stop"] - 1
    world.go("2027-01-05T09:23:00+05:30")
    assert world.position() is None and "audit" in world.alerts()


# ── exits ───────────────────────────────────────────────────────────────────

def test_stop_fills_at_the_market_price_and_cash_settles_next_day(world):
    p = world.buy()
    gap = p["stop"] * 0.97
    world.data["IN"].prices["AAA"] = gap
    world.go("2027-01-06T09:16:00+05:30")
    t = world.desk.store.one("SELECT * FROM trades")
    assert t["exit"] <= gap < p["stop"]
    assert t["net"] == pytest.approx((t["exit"] - t["entry"]) * t["qty"] - t["charges"], abs=0.01)
    a = world.desk.account("IN")
    assert a["settled_cash"] < a["cash"] == pytest.approx(25000 + t["net"], abs=0.01)
    world.now = at("2027-01-07T09:00:00+05:30")
    assert world.desk.account("IN")["settled_cash"] == pytest.approx(a["cash"])
    assert world.desk.store.reconcile() == []


def test_exits_keep_running_when_the_desk_is_off_or_halted(world):
    p = world.buy()
    world.desk.halt("test")
    world.data["IN"].prices["AAA"] = p["stop"] - 1
    world.go("2027-01-05T11:00:00+05:30")
    assert world.position() is None


def test_stale_price_leaves_the_position_alone_and_warns(world):
    p = world.buy()
    world.data["IN"].prices["AAA"], world.data["IN"].age = p["stop"] - 1, timedelta(minutes=30)
    world.go("2027-01-05T11:00:00+05:30")
    assert world.position() and "unprotected:AAA" in world.alerts()


def test_suspected_split_is_frozen_until_confirmed(world):
    p = world.buy()
    world.data["IN"].prices["AAA"] = p["entry"] / 2
    world.go("2027-01-05T11:00:00+05:30")
    assert world.position()["frozen"] and not world.desk.store.all("SELECT * FROM trades")
    assert world.desk.day_pnl("IN", "2027-01-05") > -200  # an apparent halving is not booked as a loss
    with pytest.raises(DeskError):
        world.desk.request_close("IN", "AAA")
    world.desk.resolve_split("IN", "AAA", 2)
    world.go("2027-01-05T11:01:00+05:30")
    after = world.position()
    assert after["qty"] == 2 * p["qty"] and after["stop"] == pytest.approx(p["stop"] / 2)
    assert world.desk.store.reconcile() == []


def test_a_real_crash_is_counted_and_stopped_out_once_confirmed(world):
    p = world.buy()
    world.data["IN"].prices["AAA"] = p["entry"] * 0.6
    world.go("2027-01-05T11:00:00+05:30")
    world.desk.resolve_split("IN", "AAA", 1)
    world.go("2027-01-05T11:01:00+05:30")
    assert world.desk.store.one("SELECT * FROM trades")["net"] < -0.35 * p["entry"] * p["qty"]


def test_user_close_happens_at_the_next_open_market_price(world):
    world.buy()
    world.desk.request_close("IN", "AAA")
    world.go("2027-01-05T20:00:00+05:30")
    assert world.position()
    world.go("2027-01-06T09:16:00+05:30")
    assert world.desk.store.one("SELECT * FROM trades")["reason"] == "Closed by you"


# ── limits, controls and recovery ───────────────────────────────────────────

def test_daily_loss_lock_blocks_new_entries_for_the_session(world):
    p = world.buy()
    world.desk.update_settings({"IN": {"daily_loss_limit": 100}})
    world.data["IN"].prices["AAA"] = p["stop"] + 0.01
    world.go("2027-01-05T09:30:00+05:30")
    assert world.desk.store.get("lock:IN") == "2027-01-05"
    assert not world.orders(status="APPROVED")
    assert world.position()


def test_a_large_fall_on_paper_warns_and_trading_goes_on(world):
    p = world.buy()
    world.desk.update_settings({"max_drawdown": 100})
    world.data["IN"].prices["AAA"] = p["stop"] + 0.01
    world.go("2027-01-05T09:30:00+05:30")
    d = world.desk
    assert "drawdown" in world.alerts() and d.is_on and not d.halted and d.enters("IN")
    d.update_settings({"max_drawdown": 5_000})
    world.go("2027-01-05T09:31:00+05:30")
    assert "drawdown" not in world.alerts()


def test_clearing_your_halt_keeps_history_and_stays_off(world):
    world.buy()
    d = world.desk
    d.halt("Halted by you")
    with pytest.raises(DeskError):
        d.switch(True)
    before = d.total_pnl()
    d.clear_halt()
    assert d.halted is None and not d.is_on and d.total_pnl() == before


def test_damaged_records_stop_paper_trading_with_an_alert(world):
    world.buy()
    world.desk.store.run("UPDATE positions SET qty=qty+1")
    d = world.open_desk()
    assert "don't match" in d.halted and not d.is_on and "records" in world.alerts()
    with pytest.raises(DeskError):
        d.clear_halt()
    d.store.run("UPDATE positions SET qty=qty-1")
    d.clear_halt()
    assert "records" not in world.alerts()


def test_restart_resumes_without_repeating_anything(world):
    p = world.buy()
    d = world.open_desk()
    assert d.is_on and world.position() == p
    world.go("2027-01-05T09:25:00+05:30")
    assert len(d.store.all("SELECT * FROM fills")) == 1


def test_mismatched_books_halt_on_start(world):
    world.buy()
    world.desk.store.run("UPDATE positions SET qty=qty+1")
    d = world.open_desk()
    assert "don't match" in d.halted
    with pytest.raises(DeskError):
        d.clear_halt()


def test_halt_during_a_fill_wins(world, monkeypatch):
    d = world.desk
    d.update_settings({"mode": "AUTO", "IN": {"max_positions": 1}})
    d.switch(True)
    world.go("2027-01-04T17:00:00+05:30")
    world.data["IN"].prices = {"AAA": world.data["IN"].bars["AAA"][-1].close}
    working = engine.record_event

    def halt_first(kind, *a, **k):
        if kind == "STOCKS_PAPER_BUY":
            d.halt("Emergency kill switch pressed")
        return working(kind, *a, **k)
    monkeypatch.setattr(engine, "record_event", halt_first)
    world.go("2027-01-05T09:21:00+05:30")
    assert world.position() is None and not d.store.all("SELECT * FROM fills")
    assert "STOCKS_PAPER_BUY_ABANDONED" in {e["event_type"] for e in audit.list_events(20)}


def test_turning_the_desk_on_after_the_scan_still_gets_tomorrows_trades(world):
    world.go("2027-01-04T17:00:00+05:30")
    assert not world.orders()
    world.desk.switch(True)
    world.go("2027-01-04T17:01:00+05:30")
    assert len(world.orders(status="PROPOSED")) == 2
    world.desk.switch(False)
    assert len(world.orders(status="CANCELLED")) == 2
    world.desk.switch(True)
    world.go("2027-01-04T17:02:00+05:30")
    assert len(world.orders(status="PROPOSED")) == 2


def test_failed_scan_retries_and_does_not_affect_the_other_market(world):
    world.desk.switch(True)
    world.data["IN"].error = DataError("Upstox is down")
    world.go("2027-01-04T17:00:00+05:30")
    assert "scan" in world.alerts()
    world.data["IN"].error = None
    world.go("2027-01-04T17:05:00+05:30")
    assert not world.orders() and "scan" in world.alerts()
    world.go("2027-01-04T17:16:00+05:30")
    assert world.orders() and "scan" not in world.alerts()
    world.data["IN"].error = DataError("down again")
    world.go("2027-01-04T16:45:00-05:00", "US")
    assert world.orders(market="US")


def test_scan_waits_for_complete_bars(world):
    world.desk.switch(True)
    world.data["IN"].bars["BBB"] = world.data["IN"].bars["BBB"][:-1]
    world.go("2027-01-04T17:00:00+05:30")
    assert not world.orders() and "scan" in world.alerts()


def test_us_trades_in_dollars_with_fractions_and_needs_a_fresh_rate(world):
    d = world.desk
    d.update_settings({"mode": "AUTO"})
    d.switch(True)
    world.go("2027-01-04T16:45:00-05:00", "US")
    assert d.account("US")["cash"] == pytest.approx(25000 / 95)
    o = world.orders(market="US")[0]
    assert o["qty"] != int(o["qty"])
    world.data["US"].prices = {"XYZ": world.data["US"].bars["XYZ"][-1].close}
    d.store.put("fx", {"rate": 95.0, "day": "2026-12-20"})
    d._next_fx = at("2027-02-01T00:00:00+00:00")
    world.go("2027-01-05T09:36:00-05:00", "US")
    assert world.position("XYZ") is None
    d.store.put("fx", {"rate": 95.0, "day": "2027-01-05"})
    world.go("2027-01-05T09:37:00-05:00", "US")
    assert world.position("XYZ")
    assert d.account("IN")["cash"] == 25000


def test_settings_reject_unsafe_values_and_change_capital(world):
    d = world.desk
    for bad in ({"IN": {"risk_per_trade": 5000}}, {"nope": 1}, {"IN": {"symbols": ["A B"]}}, {"mode": "LIVE"}):
        with pytest.raises(ValueError):
            d.update_settings(bad)
    world.go("2027-01-04T17:00:00+05:30")
    d.update_settings({"IN": {"capital": 40000}})
    assert d.account("IN")["cash"] == 40000 and d.account("IN")["pnl"] == 0
    assert DeskSettings().IN.capital + DeskSettings().US.capital == 50000


def test_only_one_runner_holds_the_lease(world):
    a, b = Runner(world.desk), Runner(world.desk)
    assert a.acquire() and a.acquire() and not b.acquire()
    a.stop()
    assert b.acquire()


# ── adapters ────────────────────────────────────────────────────────────────

def test_upstox_adapter():
    def handler(r: httpx.Request):
        if r.url.host == "assets.upstox.com":
            return httpx.Response(200, content=gzip.compress(json.dumps([
                {"segment": "NSE_EQ", "instrument_type": "EQ", "trading_symbol": "INFY",
                 "instrument_key": "NSE_EQ|INE009A01021"}]).encode()))
        assert r.headers["authorization"] == "Bearer tok"
        if "historical-candle" in r.url.path:
            assert b"NSE_EQ%7CINE009A01021/days/1/2027-01-05/2027-01-01" in r.url.raw_path
            return httpx.Response(200, json={"data": {"candles": [
                ["2027-01-05T00:00:00+05:30", 10, 12, 9, 11, 100, 0], ["2027-01-04T00:00:00+05:30", 10, 5, 9, 11, 1, 0]]}})
        return httpx.Response(200, json={"data": {"NSE_EQ:INFY": {
            "instrument_token": "NSE_EQ|INE009A01021", "last_price": 11.0, "last_trade_time": "1799120700000",
            "depth": {"buy": [{"price": 10.99}], "sell": [{"price": 11.01}]}}}})
    u = UpstoxIndia("tok", httpx.MockTransport(handler))
    bars = u.daily_bars(["INFY", "UNKNOWN"], date(2027, 1, 1), date(2027, 1, 5))
    assert [b.day for b in bars["INFY"]] == [date(2027, 1, 5)]  # the impossible bar is dropped
    q = u.quotes(["INFY"])["INFY"]
    assert (q.price, q.bid, q.ask) == (11.0, 10.99, 11.01) and q.at.year == 2027


class EveningUpstox:
    """Upstox after the close: the day's candle isn't in the history yet, but the quotes have its prices."""
    KEYS = {s: f"NSE_EQ|INE{s}" for s in ("AAA", "BONUS", "HALTED", "ODD")}

    def __init__(self):
        self.candle, self.calls = False, []
        self.now = at("2027-01-05T16:00:00+05:30")
        self.api = UpstoxIndia("tok", httpx.MockTransport(self.answer), clock=lambda: self.now)
        self.api._keys, self.api._keys_at = {**self.KEYS, "NIFTY": "NSE_INDEX|Nifty 50"}, time.monotonic()

    def answer(self, r):
        self.calls.append(r.url.path)
        if "historical-candle" in r.url.path:
            rows = [["2027-01-01T00:00:00+05:30", 100, 102, 99, 101, 900, 0], ["2027-01-04T00:00:00+05:30", 101, 103, 100, 102, 900, 0]]
            return httpx.Response(200, json={"data": {"candles": rows + [["2027-01-05T00:00:00+05:30", 102, 106, 101, 104.5, 1100, 0]] * self.candle}})
        ms = lambda text: str(int(at(text).timestamp() * 1000))  # noqa: E731
        def quote(key, traded="2027-01-05T15:59:00+05:30", change=2.0, **more):
            return {"instrument_token": key, "last_price": 104.0, "net_change": change, "volume": 1000, "last_trade_time": ms(traded),
                    "ohlc": {"open": 102, "high": 106, "low": 101, "close": 104, "ts": ms("2027-01-05T09:15:00+05:30")}, **more}
        k = self.KEYS
        quotes = [quote(k["AAA"]), quote(k["BONUS"], change=53.0), quote(k["HALTED"], traded="2027-01-04T15:29:00+05:30"),
                  quote(k["ODD"], last_price=120.0, change=18.0),  # above the day's high
                  {**quote("NSE_INDEX|Nifty 50"), "last_trade_time": None, "volume": None}]
        asked = r.url.params["instrument_key"].split(",")
        return httpx.Response(200, json={"data": {str(i): q for i, q in enumerate(quotes) if q["instrument_token"] in asked}})

    def bars(self, *symbols, end=date(2027, 1, 5)):
        return self.api.daily_bars(symbols, date(2026, 12, 1), end)


def test_the_evening_check_uses_the_finished_sessions_quotes_until_the_candle_arrives():
    up = EveningUpstox()
    got = up.bars(*up.KEYS, "NIFTY")
    assert got["AAA"][-1] == Bar(date(2027, 1, 5), 102, 106, 101, 104, 1000) and len(got["AAA"]) == 3
    assert got["NIFTY"][-1].day == date(2027, 1, 5)
    # A stock that didn't trade, an unconfirmed bonus issue and an impossible price all stay missing.
    assert all(got[s][-1].day == date(2027, 1, 4) for s in ("HALTED", "BONUS", "ODD"))
    assert sum("quotes" in c for c in up.calls) == 1
    up.calls.clear()
    up.bars("AAA", "NIFTY")
    assert not up.calls  # kept for the evening


def test_the_official_candle_wins_and_replaces_the_quote_the_next_day():
    up = EveningUpstox()
    up.bars("AAA")
    up.candle, up.now = True, at("2027-01-06T16:00:00+05:30")
    assert up.bars("AAA", end=date(2027, 1, 6))["AAA"][-1] == Bar(date(2027, 1, 5), 102, 106, 101, 104.5, 1100)
    early = EveningUpstox()
    early.candle = True
    assert early.bars("AAA")["AAA"][-1].close == 104.5


def test_quotes_are_never_a_daily_bar_while_the_session_is_open():
    up = EveningUpstox()
    up.now = at("2027-01-05T15:29:00+05:30")
    assert up.bars("AAA")["AAA"][-1].day == date(2027, 1, 4) and not any("quotes" in c for c in up.calls)


def test_reading_ahead_asks_for_the_quotes_together_and_retries_a_missing_one(monkeypatch):
    up = EveningUpstox()
    assert up.api.warm(["AAA", "BONUS", "HALTED"], date(2026, 12, 1), date(2027, 1, 5), 2) == 1
    assert up.api.warm(["AAA", "BONUS", "HALTED"], date(2026, 12, 1), date(2027, 1, 5), 2) == 0
    assert sum("quotes" in c for c in up.calls) == 2 and sum("historical" in c for c in up.calls) == 3
    up.calls.clear()
    monkeypatch.setattr("app.stocks.data.BARS_RETRY", 0)
    up.bars("AAA", "HALTED")
    assert sum("quotes" in c for c in up.calls) == 1 and sum("historical" in c for c in up.calls) == 1


def test_alpaca_adapter_pages_and_ignores_a_bad_book():
    def handler(r: httpx.Request):
        if r.url.path.endswith("/bars"):
            second = "page_token" in r.url.params
            day = "2027-01-05T05:00:00Z" if second else "2027-01-04T05:00:00Z"
            return httpx.Response(200, json={"bars": {"AAPL": [{"t": day, "o": 1, "h": 2, "l": 1, "c": 2, "v": 9}]},
                                             "next_page_token": None if second else "p2"})
        return httpx.Response(200, json={"AAPL": {
            "latestTrade": {"p": 200.0, "t": "2027-01-05T15:00:00.123456789Z"},
            "latestQuote": {"bp": 0, "ap": 201, "t": "2027-01-05T15:00:01Z"}}})
    a = AlpacaUS("k", "s", httpx.MockTransport(handler))
    assert [b.day.day for b in a.daily_bars(["AAPL"], date(2027, 1, 1), date(2027, 1, 5))["AAPL"]] == [4, 5]
    q = a.quotes(["AAPL"])["AAPL"]
    assert q.price == 200.0 and q.bid is None and q.ask is None


def test_bad_logins_and_rates_are_errors_not_guesses():
    denied = httpx.MockTransport(lambda r: httpx.Response(401))
    with pytest.raises(DataError, match="token"):
        AlpacaUS("k", "s", denied).quotes(["AAPL"])
    silly = httpx.MockTransport(lambda r: httpx.Response(200, json={"date": "2027-01-04", "rate": 0.01}))
    with pytest.raises(DataError):
        FrankfurterFx(silly).usd_inr()


# ── API ─────────────────────────────────────────────────────────────────────

def test_api_round_trip(world, monkeypatch):
    monkeypatch.setattr(api, "_desk", world.desk)
    app = FastAPI()
    app.include_router(api.router)
    c = TestClient(app)
    assert c.post("/api/stocks/switch", json={"on": True}).json() == {"on": True}
    world.go("2027-01-04T17:00:00+05:30")
    o = c.get("/api/stocks/overview").json()
    assert o["mode"] == "PAPER" and len(o["orders"]) == 2 and o["markets"][0]["last_scan"]["signals"] == 2
    assert c.post(f"/api/stocks/orders/{o['orders'][0]['id']}/decision", json={"approve": True}).status_code == 200
    assert c.patch("/api/stocks/settings", json={"IN": {"risk_per_trade": 9999}}).status_code == 422
    assert c.post("/api/stocks/positions/IN/ZZZ/close").status_code == 409
    c.post("/api/stocks/halt")
    assert c.post("/api/stocks/switch", json={"on": True}).status_code == 409


def test_dashboard_kill_switch_halts_the_desk(world, monkeypatch):
    import app.main as main
    monkeypatch.setattr(api, "_desk", world.desk)
    world.desk.switch(True)
    assert TestClient(main.app).post("/api/kill-switch", json={}).status_code == 200
    assert world.desk.halted and not world.desk.is_on


def test_a_suspended_stock_doesnt_stop_the_rest_of_the_market(world):
    world.buy()
    bars = world.data["IN"].bars
    close = world.position()["last_close"]
    bars["BBB"] = trend(date(2027, 1, 5), step=0.2)
    world.go("2027-01-05T17:00:00+05:30")  # one late evening is only a delay, so wait
    assert "scan" in world.alerts() and "noprice:AAA" not in world.alerts()
    bars["BBB"] = trend(date(2027, 1, 6), step=0.2)
    world.go("2027-01-06T17:00:00+05:30")
    assert world.desk.store.one("SELECT 1 FROM scans WHERE session_day='2027-01-06'")
    assert "noprice:AAA" in world.alerts() and "scan" not in world.alerts()
    assert world.position()["last_close"] == close
    bars["AAA"] = trend(date(2027, 1, 7), step=0.3)
    bars["BBB"] = trend(date(2027, 1, 7), step=0.2)
    world.go("2027-01-07T17:00:00+05:30")
    assert "noprice:AAA" not in world.alerts() and world.position()["last_close"] != close


def test_a_bonus_issue_pauses_the_position_but_a_crash_sells(world):
    world.buy()
    for s, step in (("AAA", 0.3), ("BBB", 0.2)):
        world.data["IN"].bars[s] = trend(date(2027, 1, 5), step=step)
    world.go("2027-01-05T17:00:00+05:30")
    close, stop = world.position()["last_close"], world.position()["stop"]
    data = world.data["IN"]
    data.prices["AAA"] = data.previous["AAA"] = close * 0.75  # 1:3 bonus: the exchange lowers the previous close too
    world.go("2027-01-06T09:16:00+05:30")
    assert data.prices["AAA"] < stop and "may be a split" in world.position()["frozen"]
    world.desk.resolve_split("IN", "AAA", 1)  # you say it was no bonus: don't ask again today
    data.prices["AAA"] = close * 0.74
    world.go("2027-01-06T09:17:00+05:30")
    assert world.position() is None or not world.position()["frozen"]


def test_a_real_crash_still_hits_the_stop(world):
    world.buy()
    for s, step in (("AAA", 0.3), ("BBB", 0.2)):
        world.data["IN"].bars[s] = trend(date(2027, 1, 5), step=step)
    world.go("2027-01-05T17:00:00+05:30")
    close = world.position()["last_close"]
    world.data["IN"].previous["AAA"], world.data["IN"].prices["AAA"] = close, close * 0.75
    world.go("2027-01-06T09:16:00+05:30")
    assert world.position() is None


def test_a_passing_error_clears_when_the_next_cycle_works(world, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(world.desk, "_fund", lambda *a: 1 / 0)
        world.go("2027-01-05T11:00:00+05:30")
    assert "cycle" in world.alerts()
    world.go("2027-01-05T11:01:00+05:30")
    assert "cycle" not in world.alerts()


def test_upstox_previous_close_comes_from_the_net_change():
    from app.stocks.data import previous_close
    assert previous_close({"last_price": 75.0, "net_change": -1.0}) == 76.0
    assert previous_close({"last_price": 75.0}) is None


@pytest.mark.parametrize("case", ["bonus", "bonus, bars already adjusted", "crash", "no bars"])
def test_a_bonus_after_a_missed_scan(world, case):
    world.buy()
    data = world.data["IN"]
    for day in (5, 6):
        for s, step in (("AAA", 0.3), ("BBB", 0.2)):
            data.bars[s] = trend(date(2027, 1, day), step=step)
        if day == 5:
            world.go("2027-01-05T17:00:00+05:30")
    data.error = DataError("down")
    world.go("2027-01-06T17:00:00+05:30")  # this scan fails
    data.error = DataError("down") if case == "no bars" else None
    close = data.bars["AAA"][-1].close
    data.previous["AAA"] = close if case in ("crash", "no bars") else close * 0.75
    if "adjusted" in case:
        data.bars["AAA"] = [b._replace(open=b.open * .75, high=b.high * .75, low=b.low * .75, close=b.close * .75) for b in data.bars["AAA"]]
    data.prices["AAA"] = close * 0.75
    data.quotes = lambda symbols: {
        s: Quote(data.prices[s], world.now, "test", previous=data.previous.get(s)) for s in symbols if s in data.prices}
    world.desk._next_scan["IN"] = at("2027-01-08T00:00:00+05:30")
    world.go("2027-01-07T09:16:00+05:30")
    if case.startswith("bonus"):
        assert "may be a split" in world.position()["frozen"]
    else:
        assert world.position() is None
