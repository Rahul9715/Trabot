"""Potential trades: the log, what they would have made, what Trabot learns from them, and the Decisions tab."""
import json
import random
import sqlite3
from datetime import date, timedelta

import pytest

from app import decisions
from app.scanner import rules
from app.scanner.settings import INTRADAY, SWING
from app.stocks import chances, lessons
from app.stocks.costs import order_charges
from app.stocks.engine import Desk
from app.stocks.strategies import STRATEGIES, TARGET_R, Bar
from tests.test_auto_strategy import auto, own_record  # noqa: F401
from tests.test_live_orders import w  # noqa: F401
from tests.test_scanner import MONTH_END, scanned, world as scan_world  # noqa: F401
from tests.test_stocks_desk import trend, world  # noqa: F401
from tests.test_strategy_lineup import months

D = date(2027, 1, 4)
FLAT = chances.Rules(lambda bars, stop, high, opened: (stop, high, None), lambda side, p, q: order_charges("IN", side, p, q))


def bar(i, open_=100.0, high=None, low=None, close=None):
    close = open_ if close is None else close
    return Bar(D + timedelta(days=i), open_, high or max(open_, close) + 1, low or min(open_, close) - 1, close, 1e6)


def chance(**more):
    return {"id": 1, "status": "WAITING", "seen": D.isoformat(), "mark": 100.0, "limit_price": 103.0, "stop_distance": 10.0, "direction": 1,
            "value": 10_000.0, "entry": None, "stop": None, "target": None, "high": None, "leave": None, "opened": None, "closed": None,
            "net": None, "share": None, "risked": None, **more}


def follow(c, bars, rules_=FLAT):
    return chances.follow(c, bars, bars[-1].day, rules_)


# ── following a trade ───────────────────────────────────────────────────────
def test_a_followed_trade_ends_at_its_stop_after_costs():
    c = follow(chance(), [bar(0), bar(1), bar(2, 95, low=80)])
    entry, out = 100 * 1.0005, (100 * 1.0005 - 10) * 0.9995
    qty = 10_000 / entry
    net = (out - entry) * qty - order_charges("IN", "BUY", entry, qty) - order_charges("IN", "SELL", out, qty)
    assert (c["status"], c["leave"], c["closed"]) == ("DONE", "Stop hit", "2027-01-06")
    assert c["net"] == pytest.approx(net, abs=0.01) and c["share"] == pytest.approx(net / 10_000) and c["risked"] < -1


def test_a_followed_trade_ends_at_its_target_unless_the_stop_was_touched_the_same_day():
    rules = FLAT._replace(target_r=2)
    entry = 100 * 1.0005
    c = follow(chance(), [bar(0), bar(1), bar(2, high=125)], rules)
    assert (c["status"], c["leave"]) == ("DONE", "Target reached") and c["target"] == pytest.approx(entry + 20)
    assert c["mark"] == pytest.approx(entry + 20) and 1.8 < c["risked"] < 2
    assert follow(chance(), [bar(0), bar(1), bar(2, 130)], rules)["mark"] == 130  # it opened above the target
    assert follow(chance(), [bar(0), bar(1), bar(2, high=125, low=80)], rules)["leave"] == "Stop hit"
    assert follow(chance(), [bar(0), bar(1), bar(2, high=125)])["status"] == "OPEN"  # no target


def test_a_database_made_before_targets_still_works(world, tmp_path):  # noqa: F811
    world.desk.cycle("IN")
    path = tmp_path / "stocks.db"
    with sqlite3.connect(path) as c:
        c.execute("ALTER TABLE chances DROP COLUMN target")
    world.open_desk()
    world.data["IN"].bars = {"AAA": trend(date(2027, 1, 5)), "BBB": trend(date(2027, 1, 5), step=0.2)}
    world.go("2027-01-05T17:00:00+05:30")
    assert any(x["status"] == "OPEN" for x in world.desk.store.all("SELECT * FROM chances"))


def test_the_desk_follows_with_its_own_target(world):  # noqa: F811
    assert Desk._rules("IN", "SURGE").target_r == TARGET_R
    seen = []
    world.desk._rules = lambda *a: seen.append(a) or Desk._rules(*a)
    world.desk.update_settings({"target_r": 0})
    world.desk.cycle("IN")
    world.data["IN"].bars = {"AAA": trend(date(2027, 1, 5)), "BBB": trend(date(2027, 1, 5), step=0.2)}
    world.go("2027-01-05T17:00:00+05:30")
    assert seen and all(a[2] == 0 for a in seen)
    assert all(x["target"] is None for x in world.desk.store.all("SELECT * FROM chances"))


def test_following_day_by_day_gives_the_same_answer_as_all_at_once():
    s = Desk._rules("IN", "PULLBACK")
    x = trend(D + timedelta(days=30), n=300)
    start = next(i for i, b in enumerate(x) if b.day >= D)
    c = chance(seen=x[start].day.isoformat(), mark=x[start].close, limit_price=1e9)
    once = follow(c, x, s)
    for i in range(start + 1, len(x)):
        c = follow(c, x[:i + 1], s) if c["status"] != "DONE" else c
    assert c == once and c["status"] == "DONE"


def test_a_price_above_the_limit_means_it_would_not_have_been_bought():
    assert follow(chance(), [bar(0), bar(1, 104)])["status"] == "MISSED"


def test_a_split_is_not_a_loss():
    c = follow(chance(), [bar(0), bar(1)])
    halved = [b._replace(open=b.open / 2, high=b.high / 2, low=b.low / 2, close=b.close / 2) for b in (bar(0), bar(1), bar(2))]
    after = follow(c, halved)
    assert after["status"] == "OPEN" and after["share"] == pytest.approx(c["share"], abs=1e-4) and after["risked"] == pytest.approx(c["risked"], abs=1e-3)


def test_a_stock_without_prices_ends_at_its_last_one():
    c = follow(chance(), [bar(0), bar(1)])
    assert chances.follow(c, None, D + timedelta(days=10), FLAT)["status"] == "OPEN"
    gone = chances.follow(c, None, D + timedelta(days=40), FLAT)
    assert gone["status"] == "DONE" and gone["closed"] == c["seen"] and gone["share"] == c["share"]


# ── learning ────────────────────────────────────────────────────────────────
def seen(day, result, weak=False, strategy="SURGE", **traits):
    return lessons.Seen(strategy, day, result, weak, {"swing": 0.02, "above": 0.1, "breadth": 0.7, "place": 1, **traits})


def bad_when_jumpy(start, weeks, rng, gap=1.0):
    out = []
    for i in range(weeks * 5):
        day = start + timedelta(days=7 * (i // 5) + i % 5)
        for swing in (0.02, 0.08):
            out.append(seen(day, 0.3 - gap * (swing > 0.04) + rng.gauss(0, 1), swing=swing))
    return out


def test_a_lesson_must_pass_twice_and_the_second_time_only_on_later_trades():
    rng, key = random.Random(1), "SURGE:JUMPY"
    first = bad_when_jumpy(date(2025, 1, 6), 30, rng)
    state, changes = lessons.learn({}, first, date(2025, 9, 1))
    assert state[key]["status"] == "NOTICED" and [c["lesson"] for c in changes] == [key]
    assert lessons.skipped_by(state, "SURGE", {"swing": 0.08, "above": 0, "breadth": 1, "place": 1}) is None  # not used yet
    assert lessons.learn(state, first, date(2025, 9, 2)) == (state, [])  # the same trades can't confirm it
    later = bad_when_jumpy(date(2025, 9, 8), 30, rng)
    used, changes = lessons.learn(state, [*first, *later], date(2026, 5, 1))
    assert used[key]["status"] == "USED" and changes[0]["to"] == "USED"
    assert lessons.skipped_by(used, "SURGE", {"swing": 0.08, "above": 0, "breadth": 1, "place": 1}) == key
    assert lessons.skipped_by(used, "SURGE", {"swing": 0.02, "above": 0, "breadth": 1, "place": 1}) is None
    turned = bad_when_jumpy(date(2026, 5, 4), 30, rng, gap=-1.0)
    dropped, changes = lessons.learn(used, turned, date(2027, 1, 4))
    assert dropped[key]["status"] == "OPEN" and changes[0]["to"] == "OPEN"


def test_a_lesson_that_fails_its_second_test_is_dropped():
    rng = random.Random(2)
    state, _ = lessons.learn({}, bad_when_jumpy(date(2025, 1, 6), 30, rng), date(2025, 9, 1))
    state, _ = lessons.learn(state, bad_when_jumpy(date(2025, 9, 8), 30, rng, gap=0), date(2026, 5, 1))
    assert state["SURGE:JUMPY"]["status"] == "OPEN"


def test_too_few_trades_or_weeks_teach_nothing():
    rng = random.Random(3)
    few = bad_when_jumpy(date(2025, 1, 6), 5, rng, gap=9)
    crowded = [seen(date(2025, 1, 6), r, swing=s) for r, s in ((-1.0, 0.08), (1.0, 0.02)) for _ in range(100)]
    assert lessons.learn({}, few, date(2025, 9, 1)) == lessons.learn({}, crowded, date(2025, 9, 1)) == ({}, [])


def test_trades_that_profit_in_a_weak_market_can_earn_a_place():
    rng = random.Random(4)
    good = lambda start: [seen(start + timedelta(days=7 * i + j), 0.6 + rng.gauss(0, 1), weak=True) for i in range(30) for j in range(5)]  # noqa: E731
    a, b = good(date(2025, 1, 6)), good(date(2025, 9, 8))
    state, _ = lessons.learn({}, a, date(2025, 9, 1))
    assert not lessons.trades_when_weak(state, "SURGE")
    state, _ = lessons.learn(state, [*a, *b], date(2026, 5, 1))
    assert lessons.trades_when_weak(state, "SURGE") and not lessons.trades_when_weak(state, "STEADY")


def test_the_shipped_lessons_are_known_and_passed_their_tests():
    for code in ("IN", "US"):
        kept = lessons.shipped()[code]
        assert date.fromisoformat(kept["through"]) and set(kept["lessons"]) <= set(lessons.KEYS)
        assert all(x["evidence"]["passed"] for x in kept["lessons"].values() if x["status"] != "OPEN")


# ── the desk ────────────────────────────────────────────────────────────────
def log(world, **where):  # noqa: F811
    rows = world.desk.store.all("SELECT * FROM chances ORDER BY id")
    return [r for r in rows if all(r[k] == v for k, v in where.items())]


def cash(world):  # noqa: F811
    auto(world, {s: months(-0.01, 1) for s in STRATEGIES})


def picks(world, *names, **settings):  # noqa: F811
    auto(world, {**{s: months(-0.01, 1) for s in STRATEGIES}, **{n: months(0.03, 1) for n in names}})
    world.desk.update_settings({"mode": "AUTO", "IN": {"max_positions": 1, **settings}})


def test_every_signal_is_logged_with_the_reason_it_was_skipped(world):  # noqa: F811
    cash(world)
    world.desk.cycle("IN")
    rows = log(world, strategy="MOMENTUM")
    assert {r["symbol"] for r in rows} == {"AAA", "BBB"} and {r["reason"] for r in rows} == {"RECORD"}
    assert "after costs" in rows[0]["note"] and not world.orders()
    assert {r["session_day"] for r in rows} == {"2027-01-05"} and all(r["value"] > 0 for r in rows)


def test_a_stock_still_being_followed_is_not_logged_again(world):  # noqa: F811
    cash(world)
    world.desk.cycle("IN")
    first = log(world)
    for s in ("AAA", "BBB"):
        last = world.data["IN"].bars[s][-1]
        world.data["IN"].bars[s].append(Bar(date(2027, 1, 5), last.close, last.close + 2, last.close - 1, last.close + 1, 1e6))
    world.go("2027-01-05T17:00:00+05:30")
    rows = log(world, strategy="MOMENTUM")
    assert len(rows) == len([r for r in first if r["strategy"] == "MOMENTUM"]) and {r["status"] for r in rows} == {"OPEN"}
    assert all(r["share"] is not None and r["seen"] == "2027-01-05" for r in rows)


def test_repeating_a_scan_replaces_its_log(world):  # noqa: F811
    cash(world)
    world.desk.cycle("IN")
    n = len(log(world))
    world.desk.update_settings({"IN": {"risk_per_trade": 400}})
    world.desk.cycle("IN")
    assert len(log(world)) == n > 0


def test_a_weak_market_is_a_reason_and_its_trades_are_still_followed(world):  # noqa: F811
    picks(world, "MOMENTUM")
    falling = [b._replace(open=300 - b.open, high=300 - b.low, low=300 - b.high, close=300 - b.close) for b in trend(D, step=0.3)]
    world.data["IN"].bars.update({f"F{i}": falling for i in range(3)})
    world.desk.liquid = lambda code, day: ["AAA", "BBB", "F0", "F1", "F2"]
    world.desk.update_settings({"IN": {"universe": "ALL"}})
    world.desk.cycle("IN")
    rows = log(world, strategy="MOMENTUM")
    assert rows and {r["reason"] for r in rows} == {"WEAK"} and not world.orders()
    assert "40%" in rows[0]["note"] and json.loads(rows[0]["traits"])["weak"]
    # The try-outs, which decide between strategies and cash, still sit weak markets out.
    assert not world.desk._tryout("IN", "MOMENTUM").s["pending"]
    # After learning that it pays, the paper desk trades there too.
    world.desk.store.put("lessons:IN", {"MOMENTUM:WEAK": {"status": "USED", "since": "2026-12-31", "evidence": {}}})
    world.desk._rescan("IN")
    world.desk.cycle("IN")
    assert {o["strategy"] for o in world.orders()} == {"MOMENTUM"}


def test_a_lesson_in_use_skips_the_trade_but_keeps_following_it(world):  # noqa: F811
    picks(world, "MOMENTUM")
    world.desk.store.put("lessons:IN", {"MOMENTUM:LOWER": {"status": "USED", "since": "2026-12-31", "evidence": {}},
                                        "MOMENTUM:JUMPY": {"status": "USED", "since": "2026-12-31", "evidence": {}}})
    world.data["IN"].bars["AAA"] = [b._replace(high=b.high + 9, low=b.low - 9) for b in trend(D)]
    world.desk.liquid = lambda code, day: ["AAA", "BBB"]
    world.desk.update_settings({"IN": {"universe": "ALL"}})
    world.desk.cycle("IN")
    rows = {r["symbol"]: r for r in log(world, strategy="MOMENTUM")}
    assert rows["AAA"]["reason"] == "LESSON" and "more than 4%" in rows["AAA"]["note"]
    assert rows["BBB"]["reason"] == "PLANNED" and {o["symbol"] for o in world.orders()} == {"BBB"}
    assert [e["symbol"] for e in world.desk._tryout("IN", "MOMENTUM").s["pending"]] == ["BBB"]


def test_results_teach_the_desk_and_an_unwritten_audit_stops_the_change(world, monkeypatch):  # noqa: F811
    cash(world)
    world.desk.store.put("lessons:IN", {"STEADY:WEAK": {"status": "OPEN", "since": "2026-01-01", "evidence": {}}})
    rng = random.Random(1)
    with world.desk.store.tx() as c:
        for i, x in enumerate(bad_when_jumpy(date(2026, 3, 2), 30, rng)):
            chances.add(c, source="STOCKS", market="IN", symbol=f"X{i}", strategy=x.strategy, signal_day=x.day.isoformat(), session_day="",
                        reason="RECORD", value=1, stop_distance=1, limit_price=1, mark=1, status="DONE", risked=x.result,
                        traits=json.dumps({**x.traits, "weak": False}))
    before = world.desk.lessons("IN")
    from app.stocks import engine
    monkeypatch.setattr(engine, "record_event", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        world.desk._learn(engine.MARKETS["IN"], D)
    assert world.desk.lessons("IN") == before
    monkeypatch.setattr(engine, "record_event", lambda *a, **k: None)
    world.desk._learn(engine.MARKETS["IN"], D)
    assert world.desk.lessons("IN")["SURGE:JUMPY"]["status"] == "NOTICED"


def test_real_money_only_uses_lessons_that_skip(w):  # noqa: F811
    w.paper.store.put("lessons:IN", {"SURGE:WEAK": {"status": "USED"}, "SURGE:JUMPY": {"status": "USED"}})
    assert set(w.live.lessons("IN")) == {"SURGE:JUMPY"}


# ── the scanner ─────────────────────────────────────────────────────────────
def day_bars(*prices):
    """One-minute bars from (minute, low, high)."""
    return [(m, (lo + hi) / 2, hi, lo, (lo + hi) / 2) for m, lo, hi in prices]


def test_an_intraday_setup_is_replayed_minute_by_minute():
    up = {"direction": 1, "limit_price": 100.0, "stop_distance": 2.0}
    calm = [(m, 98, 99) for m in range(0, 20)]
    assert rules.intraday_result(up, day_bars(*calm)) == "Never reached its trigger"
    entry, out, why = rules.intraday_result(up, day_bars(*calm, (20, 99.5, 100.5), (21, 97, 99)))
    assert entry == pytest.approx(100.05) and out <= 98.05 and why == "Stop hit"
    assert rules.intraday_result(up, day_bars(*calm, (20, 99.5, 100.5), (21, 101, 105)))[1:] == (pytest.approx(104.05), "Target reached")
    assert rules.intraday_result(up, day_bars(*calm, (20, 99.5, 100.5), (21, 97, 105)))[2] == "Stop hit"  # both in one minute
    assert rules.intraday_result(up, day_bars(*calm, (20, 99.5, 100.5), (355, 100.6, 100.8)))[1:] == (pytest.approx(100.7), "Closed before the end of the day")
    entry, out, why = rules.intraday_result(up, day_bars(*calm, (20, 99.5, 100.5), (21, 101, 103), (22, 100, 103)))
    assert why == "Stop hit" and entry < out < 101.1  # the stop had followed the price up
    assert "too far" in rules.intraday_result(up, day_bars(*calm, (20, 101.5, 102))) and rules.intraday_result(up, day_bars(*calm, (200, 99, 101))) == "Never reached its trigger"
    down = {"direction": -1, "limit_price": 100.0, "stop_distance": 2.0}
    entry, out, why = rules.intraday_result(down, day_bars((20, 99.5, 100.5), (21, 95, 99)))
    assert entry < 100 and out < entry and why == "Target reached"


def test_listed_scanner_setups_are_followed_until_they_end(scan_world):  # noqa: F811
    feed = scan_world.feeds["IN"]
    last = feed.history["S30"][-1]
    feed.history["S30"][-1] = last._replace(high=last.close + 9, close=last.close + 8, volume=9e6)  # a breakout
    scanned(scan_world)
    store = scan_world.scanner.store
    row = store.one("SELECT * FROM chances WHERE source=? AND symbol='S30'", SWING)
    assert row["status"] == "WAITING" and row["signal_day"] == MONTH_END.isoformat() and row["ref"]
    for h in feed.history.values():
        b = h[-1]
        h.append(b._replace(day=date(2027, 2, 1), open=b.close, high=b.close + 1, low=b.close - 60, close=b.close - 50))
    scan_world.cycle("2027-02-01T17:00:00+05:30", times=4)
    row = store.one("SELECT * FROM chances WHERE id=?", row["id"])
    assert row["status"] == "DONE" and row["share"] < 0 and row["leave"] == "Stop hit"


def test_intraday_results_wait_for_prices_and_then_settle(scan_world):  # noqa: F811
    s, feed = scan_world.scanner, scan_world.feeds["IN"]
    with s.store.tx() as c:
        s._list(c, INTRADAY, "IN", "S05", "NSE_EQ|S05", rules.Signal("OPENING_RANGE", 1, 100.0, 2.0, 1, ""), MONTH_END, found=(MONTH_END, 100.0))
    feed.minutes = lambda key, day: []
    scan_world.cycle()
    assert "S05" in scan_world.alerts()["results"]
    feed.minutes = lambda key, day: day_bars((20, 99.5, 100.5), (21, 101, 105))
    scan_world.cycle("2027-01-29T18:00:00+05:30")
    row = s.store.one("SELECT * FROM chances WHERE source=?", INTRADAY)
    assert row["status"] == "DONE" and row["share"] == pytest.approx(0.04, abs=0.003) and "results" not in scan_world.alerts()


# ── the Decisions tab ───────────────────────────────────────────────────────
def view(monkeypatch, desk=None, scanner=None, live=None, **query):
    monkeypatch.setattr(decisions.stocks_api, "desk", lambda: desk)
    monkeypatch.setattr(decisions.stocks_api, "live_desk", lambda: live or desk)
    monkeypatch.setattr(decisions.scanner_api, "scanner", lambda: scanner)
    return decisions.decisions(**query)


def test_the_tab_counts_taken_and_skipped_trades(world, monkeypatch):  # noqa: F811
    picks(world, "MOMENTUM")
    world.desk.cycle("IN")
    before = view(monkeypatch, world.desk)
    assert before["days"][0]["waiting"] == 1 or before["days"][0]["waiting"] == 2
    price = world.data["IN"].bars["AAA"][-1].close
    world.data["IN"].prices = {"AAA": price, "BBB": 1e9}
    world.go("2027-01-05T09:21:00+05:30")
    world.go("2027-01-05T10:30:00+05:30")
    v = view(monkeypatch, world.desk)
    reasons = {r["code"]: r for r in v["reasons"]}
    assert reasons["TAKEN"]["found"] == 1 and v["days"][0]["taken"] == 1 and v["days"][0]["waiting"] == 0
    assert sum(r["found"] for r in v["reasons"]) == v["total"] == sum(v["days"][0][k] for k in ("taken", "skipped", "waiting"))
    assert v["rows"][0]["reason_label"] == "Traded" and v["lessons"]["noticed"] and not reasons["TAKEN"]["enough"]


def test_the_tab_shows_scanner_setups_and_says_when_results_cant_be_known(scan_world, world, monkeypatch):  # noqa: F811
    scanned(scan_world)
    v = view(monkeypatch, world.desk, scan_world.scanner, source="OPTIONS")
    assert v["total"] and not v["followed"] and v["lessons"]["checked"] == 1 and all(r["status"] is None for r in v["rows"])
    assert {r["code"] for r in v["reasons"]} <= set(decisions.REASONS)
    with pytest.raises(decisions.HTTPException):
        view(monkeypatch, world.desk, source="NOPE")


@pytest.mark.parametrize("note,code", [
    ("Declined by you", "DECLINED"), ("Waiting: 101.00 is above the 100.00 limit", "PRICE"), ("Entry window passed", "LATE"),
    ("Waiting: last price is 4 min old", "DATA"), ("Costs of 12.00 are 40% of the amount at risk (limit 25%)", "COST"),
    ("Intraday stocks (India) is set to list only", "LISTED"), ("All position slots are in use", "FULL"),
    ("One lot could lose ₹6,000, over the ₹5,000 limit", "COST"), ("Desk halted", "OFF"), ("Daily loss limit reached", "LIMIT"),
    ("Upstox: order rejected", "BROKER"), ("Waiting for a USD/INR rate", "DATA"), ("Invalid price or stop distance", "COST")])
def test_engine_notes_land_under_the_right_reason(note, code):
    assert decisions._code(note) == code
