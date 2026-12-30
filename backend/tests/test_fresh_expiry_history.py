"""Holidays announced late, fresh option prices, leaving before expiry, listed splits, and learning from every paper trade."""
import json
from datetime import date, timedelta

import httpx
import pytest

from app.scanner import rules
from app.scanner.feeds import IndiaFeed, Tick
from app.scanner.settings import INTRADAY, OPTIONS, SWING
from app.stocks import events, holidays, lessons, markets
from app.stocks.data import AlpacaUS, DataError, UpstoxIndia
from app.stocks.events import Event
from app.stocks.markets import INDIA
from app.stocks.store import Store
from tests.test_live_orders import w  # noqa: F401
from tests.test_scanner import MONTH_END, NEXT, at, bought, chain, option_trade, scanned, series, show_chain  # noqa: F401
from tests.test_scanner import world as scan_world  # noqa: F401
from tests.test_stocks_desk import trend, world  # noqa: F401

TUESDAY = date(2027, 1, 5)


@pytest.fixture(autouse=True)
def calendar(monkeypatch):
    monkeypatch.setattr(markets, "EXTRA_HOLIDAYS", {"IN": frozenset(), "US": frozenset()})
    monkeypatch.setattr(holidays, "EXTRA_HOLIDAYS", markets.EXTRA_HOLIDAYS)


# ── holidays ────────────────────────────────────────────────────────────────
def test_a_holiday_announced_late_stops_trading_in_both_tabs(world, scan_world, tmp_path):  # noqa: F811
    world.data["IN"].holidays = lambda: {TUESDAY: "Election", date(2027, 1, 26): "Republic Day"}
    world.desk.update_settings({"mode": "AUTO"})
    world.desk.switch(True)
    world.go("2027-01-04T17:00:00+05:30")
    assert {o["session_day"] for o in world.orders()} == {"2027-01-06"}  # planned for the day after
    world.data["IN"].prices = {"AAA": world.data["IN"].bars["AAA"][-1].close}
    world.go("2027-01-05T09:21:00+05:30")
    assert not world.position()
    assert "Election" in world.desk.store.one("SELECT message FROM alerts WHERE code='new-holiday'")["message"]
    world.go("2027-01-06T09:21:00+05:30")
    assert world.position() and "new-holiday" not in world.alerts()
    markets.EXTRA_HOLIDAYS["IN"] = frozenset()
    world.open_desk()  # known again after a restart
    assert not INDIA.is_session(TUESDAY)

    scan_world.feeds["IN"].holidays = lambda: {NEXT: "Election"}
    scanned(scan_world)
    scan_world.scanner.switch(True)
    scan_world.cycle("2027-02-01T09:21:00+05:30")
    assert not scan_world.trades()


def test_a_bad_holiday_list_changes_nothing(world):  # noqa: F811
    world.data["IN"].holidays = lambda: {date(2027, 1, 5) + timedelta(days=i): "x" for i in range(40)}
    world.buy()
    assert "holidays" in world.alerts() and INDIA.is_session(date(2027, 1, 6))

    def down():
        raise DataError("down")
    world.data["IN"].holidays = down
    world.go("2027-01-05T11:00:00+05:30")
    assert "unprotected:AAA" not in world.alerts() and world.position()


def test_a_wrongly_listed_closed_day_cannot_open_the_market():
    assert not INDIA.is_session(date(2027, 1, 26))


def test_upstox_and_alpaca_answers_are_read():
    pages = {
        "/v2/market/holidays": {"data": [
            {"date": "2027-02-03", "description": "Election", "holiday_type": "TRADING_HOLIDAY", "closed_exchanges": ["NSE", "BSE"]},
            {"date": "2027-02-04", "description": "Bank", "holiday_type": "SETTLEMENT_HOLIDAY", "closed_exchanges": []},
            {"date": "2027-02-05", "description": "MCX", "holiday_type": "TRADING_HOLIDAY", "closed_exchanges": ["MCX"]}]},
        "/v2/fundamentals/INE1/corporate-actions": {"data": [
            {"name": "Bonus", "expiry_date": "2027-02-02", "ratio": "1:2"}, {"name": "Split", "expiry_date": "02-02-2027", "ratio": "1:5"},
            {"name": "Dividend", "expiry_date": "2027-02-02", "ratio": None}, {"name": "Bonus", "expiry_date": "2019-02-02", "ratio": "1:1"}]},
        "/v2/news": {"data": {"NSE_EQ|INE1": [{"heading": "ABC board to consider bonus issue"}, {"heading": "ABC wins an order"},
                                             {"heading": "ABC announces Diwali bonus for employees"}]}},
        "/v1/corporate-actions": {"corporate_actions": {
            "forward_splits": [{"symbol": "XYZ", "new_rate": 4, "old_rate": 1, "ex_date": "2027-02-02"}],
            "reverse_splits": [{"symbol": "XYZ", "new_rate": 1, "old_rate": 10, "ex_date": "2027-02-03"}],
            "stock_dividends": [{"symbol": "XYZ", "rate": 0.05, "ex_date": "2027-02-04"}]}}}
    net = httpx.MockTransport(lambda r: httpx.Response(200, json=pages[r.url.path]))
    india = UpstoxIndia("t", net)
    assert india.holidays() == {date(2027, 2, 3): "Election"}
    got = india.events({"ABC": "NSE_EQ|INE1"}, date(2027, 1, 1), date(2027, 3, 1))["ABC"]
    assert [(e.day, e.ratio) for e in got] == [(date(2027, 2, 2), 1.5), (date(2027, 2, 2), 5), (None, None)]
    assert "bonus issue" in got[2].text
    got = AlpacaUS("k", "s", net).events({"XYZ": "XYZ"}, date(2027, 1, 1), date(2027, 3, 1))["XYZ"]
    assert [e.ratio for e in got] == [4, 0.1, 1.05]


# ── listed bonuses and splits ───────────────────────────────────────────────
def list_event(data, symbol, day, ratio, text="1:1 bonus issue, ex-date."):
    data.events = lambda held, start, end: {s: [Event(text, day, ratio)] if s == symbol else [] for s in held}


def test_a_listed_bonus_is_applied_on_paper(world):  # noqa: F811
    list_event(world.data["IN"], "AAA", date(2027, 1, 6), 2.0)
    p = world.buy()
    assert "event:AAA" in world.alerts()  # said before it happens
    for s, step in (("AAA", 0.4), ("BBB", 0.2)):
        world.data["IN"].bars[s] = trend(TUESDAY, step=step)
    world.go("2027-01-05T17:00:00+05:30")
    before = world.position()
    world.data["IN"].prices["AAA"] = world.data["IN"].previous["AAA"] = before["last_close"] / 2
    world.go("2027-01-06T09:16:00+05:30")
    after = world.position()
    assert not after["frozen"] and after["qty"] == 2 * p["qty"] and after["stop"] == pytest.approx(before["stop"] / 2)
    assert "frozen:AAA" not in world.alerts() and world.desk.store.reconcile() == []
    world.go("2027-01-06T09:17:00+05:30")
    assert world.position(), world.desk.store.all("SELECT * FROM trades")
    assert world.position()["qty"] == 2 * p["qty"]  # only once


def test_a_crash_is_not_taken_for_a_listed_split(world):  # noqa: F811
    list_event(world.data["IN"], "AAA", date(2027, 1, 6), 5.0)
    p = world.buy()
    world.data["IN"].prices["AAA"] = p["entry"] * 0.6
    world.go("2027-01-06T09:16:00+05:30")
    assert world.position()["frozen"] and world.position()["qty"] == p["qty"]  # paused for you, as before


def test_a_small_listed_bonus_needs_the_adjusted_close(tmp_path):
    clock = lambda: at("2027-01-06T10:00:00+05:30")  # noqa: E731
    store = Store(tmp_path / "x.db")
    api = type("Api", (), {})()
    list_event(api, "AAA", date(2027, 1, 6), 1.1)
    watch = events.Watch(store, {"IN": api}, clock)
    watch.check("IN", {"AAA": "k"})
    ask = lambda opened, price, previous, after=None: watch.split("IN", "AAA", opened, after, 110, price, previous)  # noqa: E731
    assert ask(date(2027, 1, 4), 100, 100)[0] == 1.1
    assert ask(date(2027, 1, 4), 110, 110) is None              # the price hasn't changed
    assert ask(date(2027, 1, 6), 100, 100) is None              # bought after the ex-date
    assert ask(date(2027, 1, 4), 100, 100, "2027-01-06") is None  # already counted


def test_news_that_cant_be_read_is_only_a_warning(world):  # noqa: F811
    def down(*a):
        raise DataError("down")
    world.data["IN"].events = down
    world.buy()
    row = world.desk.store.one("SELECT level FROM alerts WHERE code='events'")
    assert row["level"] == "WARN" and world.position()


def test_real_shares_wait_for_you_with_the_ratio_filled_in(w):  # noqa: F811
    list_event(w.data["IN"], "AAA", date(2027, 1, 6), 2.0)
    p = w.held()
    w.live.cycle("IN")
    w.data["IN"].prices["AAA"] = w.data["IN"].previous["AAA"] = p["last_close"] / 2
    w.now = at("2027-01-06T09:20:00+05:30")
    w.relogin()
    w.live.cycle("IN")
    now = w.position()
    assert now["qty"] == p["qty"] and "2 new shares for each old one" in now["frozen"]
    assert not [o for o in w.broker_rows() if o["side"] == "SELL"]


def test_the_scanner_applies_a_listed_split(scan_world):  # noqa: F811
    t = bought(scan_world)[0]
    feed = scan_world.feeds["IN"]
    list_event(feed, t["symbol"], date(2027, 2, 2), 2.0)
    scan_world.cycle("2027-02-01T16:30:00+05:30")
    feed.live[t["key"]].update(price=t["last_close"] / 2, previous=t["last_close"] / 2)
    scan_world.cycle("2027-02-02T09:16:00+05:30")
    now = scan_world.trades(id=t["id"])[0]
    assert now["qty"] == 2 * t["qty"] and not now["frozen"] and not now["closed_at"]


# ── options ─────────────────────────────────────────────────────────────────
def test_options_need_a_trade_in_both_legs_just_now(scan_world):  # noqa: F811
    scanned(scan_world)
    scan_world.scanner.switch(True)
    feed, rows = scan_world.feeds["IN"], chain(25600)
    feed.chains = {"NSE_INDEX|Nifty 50": (25600, rows), "NSE_EQ|S01": (0, [])}
    show_chain(feed, rows)
    calls = [k for k in feed.live if k.startswith("NSE_FO|")]
    for k in calls:
        feed.live[k]["traded"] = False
    scan_world.cycle("2027-02-01T09:31:00+05:30")
    assert not scan_world.trades(style=OPTIONS) and "no trade today" in scan_world.setups(OPTIONS)["NIFTY"]["note"]
    for k in calls:
        feed.live[k].update(traded=True, at=at("2027-01-29T15:29:00+05:30"))
    scan_world.cycle("2027-02-01T09:32:00+05:30")
    assert not scan_world.trades(style=OPTIONS) and "min old" in scan_world.setups(OPTIONS)["NIFTY"]["note"]
    for k in calls:
        feed.live[k].pop("at")
    scan_world.cycle("2027-02-01T09:33:00+05:30")
    assert len(scan_world.trades(style=OPTIONS)) == 1


def test_a_quote_without_a_last_trade_is_marked():
    q = lambda key, traded: {"instrument_token": key, "last_price": 5, "last_trade_time": traded, "timestamp": "2027-02-01T10:00:00+05:30",  # noqa: E731
                             "depth": {"buy": [{"price": 0}], "sell": [{"price": 5.1}]}}
    page = {"data": {"a": q("NSE_FO|1", None), "b": q("NSE_FO|2", "1801456200000")}}
    ticks = IndiaFeed("t", httpx.MockTransport(lambda r: httpx.Response(200, json=page))).ticks(["NSE_FO|1", "NSE_FO|2"])
    assert not ticks["NSE_FO|1"].traded and ticks["NSE_FO|2"].traded
    assert ticks["NSE_FO|1"].bid is None and ticks["NSE_FO|1"].ask == 5.1


def test_the_last_day_moves_back_over_a_holiday(scan_world):  # noqa: F811
    s = scan_world.scanner
    assert s._exit_by(INDIA, date(2027, 1, 27), True) == date(2027, 1, 25)  # the 26th is a holiday
    assert s._exit_by(INDIA, date(2027, 2, 25), False) == date(2027, 2, 18)
    assert [s._far_enough(INDIA, date(2027, 2, d), date(2027, 2, 9), True) for d in (3, 4, 5, 8, 9)] == [True, True, False, False, False]


def test_a_missed_last_afternoon_closes_at_the_first_chance(scan_world):  # noqa: F811
    t = option_trade(scan_world)[0]
    scan_world.cycle("2027-02-09T09:20:00+05:30")
    assert scan_world.trades(id=t["id"])[0]["closed_at"] is None
    scan_world.cycle("2027-02-09T09:30:00+05:30")
    assert scan_world.trades(id=t["id"])[0]["exit_reason"] == "Closed ahead of expiry"


def test_an_older_trade_also_leaves_before_expiry_day(scan_world):  # noqa: F811
    t = option_trade(scan_world)[0]
    scan_world.scanner.store.run("UPDATE paper_trades SET exit_by=expiry")
    scan_world.restart()
    assert scan_world.trades(id=t["id"])[0]["exit_by"] == "2027-02-08"


def test_a_trade_isnt_stuck_when_nobody_wants_a_worthless_option(scan_world):  # noqa: F811
    t = option_trade(scan_world)[0]
    long, short = json.loads(t["legs"])
    live = scan_world.feeds["IN"].live
    live["NSE_INDEX|Nifty 50"].update(price=long["strike"] - 500)
    live[long["key"]].update(bid=None, ask=0.1)
    live[short["key"]].update(bid=None, ask=0.05)
    scan_world.cycle("2027-02-05T10:00:00+05:30")
    assert scan_world.trades(id=t["id"])[0]["closed_at"] is None  # days are left, so wait for a price
    assert f"unprotected:{t['id']}" in scan_world.alerts()
    scan_world.cycle("2027-02-08T15:10:00+05:30")
    done = scan_world.trades(id=t["id"])[0]
    assert done["closed_at"] and done["exit"] == pytest.approx(-0.05)


# ── history and learning ────────────────────────────────────────────────────
def paper(store, style, i, day, risked, direction=1, reason="Stop hit", traits=None, simulated=None):
    ref = f"{style}{i}{day}"
    store.run("INSERT INTO setups VALUES (?,?,'IN',?,'k','R',?,?,100,2,1,'w','TRADED','',?,NULL)", ref, style, f"X{i}", direction, day, day)
    if traits is not None:
        store.run("INSERT INTO chances (source,market,symbol,strategy,signal_day,session_day,reason,traits,value,stop_distance,limit_price,"
                  "status,mark,seen,risked,ref) VALUES (?,'IN',?,'R',?,?,'SETUP',?,1000,2,100,'DONE',100,?,?,?)",
                  style, f"X{i}", day, day, json.dumps(traits), day, simulated, ref)
    if risked is not None:
        store.run("INSERT INTO paper_trades (id,setup_id,style,market,symbol,key,rule,direction,qty,fx,entry,entry_charges,stop,high,"
                  "last_close,max_loss,tied,mark,mark_at,pnl,opened_day,opened_at,exit_reason,closed_day,closed_at) VALUES "
                  "(?,?,?,'IN',?,'k','R',?,1,1,100,0,98,100,100,100,100,100,?,?,?,?,?,?,?)",
                  ref, ref, style, f"X{i}", direction, day, risked * 100, day, day, reason, day, day)


def fill(store, start, weeks, short, long):
    for n in range(weeks):
        for i in range(3):
            day = (start + timedelta(days=7 * n + i)).isoformat()
            wobble = 0.1 * (n % 3 - 1)
            paper(store, OPTIONS, 2 * i, day, short + wobble, -1)
            paper(store, OPTIONS, 2 * i + 1, day, long + wobble, 1)


def test_the_scanner_learns_from_its_paper_trades_and_then_skips(scan_world):  # noqa: F811
    s = scan_world.scanner
    fill(s.store, date(2026, 1, 5), 14, -0.6, 0.4)
    s._learn(date(2026, 4, 20))
    assert s.store.get("lessons")["OPTIONS:SHORT"]["status"] == "NOTICED"
    s._learn(date(2026, 4, 21))
    assert s.store.get("lessons")["OPTIONS:SHORT"]["status"] == "NOTICED"  # the same trades can't confirm it
    fill(s.store, date(2026, 5, 4), 14, -0.6, 0.4)
    s._learn(date(2026, 8, 20))
    assert s.store.get("lessons")["OPTIONS:SHORT"]["status"] == "USED"
    assert [c["to"] for c in s.store.get("lesson_log")] == ["USED", "NOTICED"]
    signal = rules.Signal("TREND_SPREAD", -1, 100.0, 0.0, 1.0, "why")
    with s.store.tx() as c:
        s._list(c, OPTIONS, "IN", "NIFTY", "k", signal, NEXT)
        s._list(c, OPTIONS, "IN", "OTHER", "k", rules.Signal("TREND_SPREAD", 1, 100.0, 0.0, 1.0, "why"), NEXT)
    found = scan_world.setups(OPTIONS)
    assert found["NIFTY"]["status"] == "SKIPPED" and found["NIFTY"]["note"] == "Learned: Option spreads (India): skip trades that bet on a fall"
    assert found["OTHER"]["status"] == "WAITING"


def test_what_really_happened_counts_before_the_worked_out_result(scan_world, monkeypatch):  # noqa: F811
    s, got = scan_world.scanner, []
    monkeypatch.setattr(lessons, "learn", lambda state, seen, today, keys: (got.extend(seen), ({}, []))[1])
    jumpy = {"swing": 0.05, "above": 0, "short": False}
    paper(s.store, INTRADAY, 1, "2027-01-04", -1.5, traits=jumpy, simulated=2.0)
    paper(s.store, INTRADAY, 2, "2027-01-04", -1.5, reason="Closed by you", traits=jumpy, simulated=2.0)
    paper(s.store, INTRADAY, 3, "2027-01-04", None, traits=jumpy, simulated=0.5)
    paper(s.store, SWING, 4, "2027-01-20", -1, traits=jumpy, simulated=1)  # too recent
    s._learn(MONTH_END)
    assert [x.result for x in got] == [-1.5, 2.0, 0.5]


def test_the_stocks_tab_learns_from_real_results_too(world, monkeypatch):  # noqa: F811
    from app.stocks import engine
    p, got = world.buy(), []
    world.desk.store.run("UPDATE positions SET exit_reason='Stop hit' WHERE symbol='AAA'")
    world.data["IN"].prices["AAA"] = p["entry"] * 0.95
    world.go("2027-01-05T11:00:00+05:30")
    t = world.desk.store.one("SELECT * FROM trades")
    c = world.desk.store.one("SELECT * FROM chances WHERE symbol='AAA' AND ref IS NOT NULL")
    monkeypatch.setattr(lessons, "learn", lambda state, seen, today: (got.extend(seen), (state, []))[1])
    world.desk._learn(engine.MARKETS["IN"], date(2027, 3, 1))
    [x] = [x for x in got if x.strategy == c["strategy"]]
    assert x.result == pytest.approx(t["net"] / (t["entry"] * t["qty"]) * (c["entry"] or c["limit_price"]) / c["stop_distance"])


def test_paper_history_survives_restarts(world, scan_world):  # noqa: F811
    p = world.buy()
    world.data["IN"].prices["AAA"] = p["stop"] * 0.99
    world.go("2027-01-05T11:00:00+05:30")
    trades, chances = (world.desk.store.all(f"SELECT * FROM {t}") for t in ("trades", "chances"))
    world.open_desk()
    assert trades and trades == world.desk.store.all("SELECT * FROM trades") and chances == world.desk.store.all("SELECT * FROM chances")
    paper(scan_world.scanner.store, OPTIONS, 1, "2027-01-04", -1)
    rows = scan_world.trades()
    scan_world.restart()
    assert rows and rows == scan_world.trades()


def test_followed_scanner_setups_have_the_same_target_as_real_ones(scan_world):  # noqa: F811
    assert scan_world.scanner._rules(SWING, rules.BREAKOUT).target_r == rules.STOCK_TARGET_R
