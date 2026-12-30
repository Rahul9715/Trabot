"""Buying one Nifty option for the day: levels, entry, targets, stops, limits and the first trades' setup."""
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import history, main
from app.scanner import api, costs, rules
from app.scanner.engine import TRAINED
from app.scanner.settings import FIRST_STOCK_TRADES, FIRST_TRADES, LABELS, OPTION_DAY, STYLES, ScannerSettings
from app.stocks import api as stocks_api, lessons
from app.stocks.settings import DeskSettings
from tests.test_scanner import World, chain, show_chain, world  # noqa: F401

NIFTY = "NSE_INDEX|Nifty 50"
MORNING = {("CE", 25_700): 900_000, ("PE", 25_500): 800_000, ("CE", 25_850): 500_000}


def show(world, spot, oi=MORNING):  # noqa: F811
    rows = chain(spot)
    for r in rows:
        for kind in ("CE", "PE"):
            r[kind]["oi"] = oi.get((kind, r["strike"]), 1_000)
    world.feeds["IN"].live[NIFTY] = {"price": float(spot)}
    world.feeds["IN"].chains = {NIFTY: (spot, rows)}
    show_chain(world.feeds["IN"], rows)
    return rows


def ready(world, **limits):  # noqa: F811
    world.scanner.update_settings({**FIRST_TRADES, **limits})
    world.scanner.switch(True)
    show(world, 25_600)
    world.cycle("2027-02-01T09:30:10+05:30")
    return world


def broken(world, when="2027-02-01T10:00:00+05:30", left=700_000):  # noqa: F811
    show(world, 25_720, {**MORNING, ("CE", 25_700): left})
    world.cycle(when)
    return world.trades(style=OPTION_DAY)


def option(world, t, price):  # noqa: F811
    key = json.loads(t["legs"])[0]["key"]
    world.feeds["IN"].live[key] = {"price": price, "bid": price, "ask": price + 1}


def test_walls_are_the_fullest_strikes_on_each_side():
    rows = [{"strike": k, "CE": {"oi": c}, "PE": {"oi": p}} for k, c, p in
            ((100, 9, 5), (150, 9, 7), (200, 50, 60), (250, 8, 9), (300, 12, 9))]
    assert rules.walls(rows, 200) == {1: (300, 12), -1: (150, 7)}  # the strike at the price itself is on neither side
    assert rules.walls([{"strike": 100, "CE": {"oi": None}}], 90) == {1: None, -1: None}
    assert rules.walls([], 90) == {1: None, -1: None}


def test_a_break_needs_the_price_and_sellers_leaving():
    assert rules.wall_break(1, 25_700, 100, 25_720, 90).direction == 1
    assert rules.wall_break(1, 25_700, 100, 25_705, 90) is None     # not far enough through
    for oi in (100, 110, None, 0):
        assert rules.wall_break(1, 25_700, 100, 25_720, oi) is None
    assert rules.wall_break(-1, 25_500, 100, 25_480, 90).direction == -1


def test_buys_one_lot_with_the_next_wall_as_target(world):  # noqa: F811
    ready(world)
    assert world.scanner.store.get("walls")["levels"] == [[1, 25_700, 900_000], [-1, 25_500, 800_000]]
    assert world.scanner.store.get("walls")["expiry"] == "2027-02-02" and not world.trades()
    t = broken(world)[0]
    leg, = json.loads(t["legs"])
    assert (leg["strike"], leg["kind"], t["qty"], t["level"], t["goal"]) == (25_700, "CE", 65, 25_700, 25_850)
    assert t["entry"] == leg["ask"] and t["stop"] == pytest.approx(0.75 * t["entry"]) and t["target"] is None
    assert t["max_loss"] <= 3_000 and t["tied"] == pytest.approx(65 * t["entry"] + costs.option("BUY", t["entry"], 65))
    assert "sellers closed 22%" in world.setups(OPTION_DAY)["NIFTY"]["why"]
    world.cycle("2027-02-01T10:01:00+05:30", times=3)
    assert len(world.trades(style=OPTION_DAY)) == 1


def test_a_fall_buys_a_put(world):  # noqa: F811
    ready(world)
    show(world, 25_480, {**MORNING, ("PE", 25_500): 700_000, ("PE", 25_300): 400_000})
    world.cycle("2027-02-01T11:00:00+05:30")
    t = world.trades(style=OPTION_DAY)[0]
    assert json.loads(t["legs"])[0]["kind"] == "PE" and t["goal"] == 25_300 and t["direction"] == 1  # a bought option gains when its price rises
    world.feeds["IN"].live[NIFTY]["price"] = 25_299.0
    world.cycle("2027-02-01T11:30:00+05:30")
    assert world.trades(id=t["id"])[0]["exit_reason"].startswith("Target reached: Nifty at 25300")


@pytest.mark.parametrize("spot,price,when,reason", [
    (25_851, 200, "11:00", "Target reached: Nifty at 25850"), (25_670, 150, "11:00", "Nifty went back below 25700"),
    (25_720, 100, "11:00", "Stop hit"), (25_720, 160, "15:10", "Closed before the end of the day")])
def test_every_way_out(world, spot, price, when, reason):  # noqa: F811
    t = broken(ready(world))[0]
    world.feeds["IN"].live[NIFTY]["price"] = float(spot)
    option(world, t, price)
    world.scanner.switch(False)  # exits don't depend on the switch
    world.cycle(f"2027-02-01T{when}:00+05:30")
    done = world.trades(id=t["id"])[0]
    assert done["exit_reason"].startswith(reason) and done["exit"] == price
    assert done["pnl"] == pytest.approx((price - t["entry"]) * 65 - t["entry_charges"] - costs.option("SELL", price, 65))


def test_it_stays_open_between_its_levels_and_the_stop_only_rises(world):  # noqa: F811
    t = broken(ready(world))[0]
    option(world, t, 240)
    world.cycle("2027-02-01T11:00:00+05:30")
    assert world.trades(id=t["id"])[0]["stop"] == pytest.approx(180)
    option(world, t, 200)
    world.cycle("2027-02-01T11:01:00+05:30")
    now = world.trades(id=t["id"])[0]
    assert now["stop"] == pytest.approx(180) and now["closed_at"] is None


def test_a_missed_close_is_made_the_next_morning(world):  # noqa: F811
    t = broken(ready(world))[0]
    world.cycle("2027-02-02T09:20:00+05:30")
    assert world.trades(id=t["id"])[0]["exit_reason"] == "Closed before the end of the day"


def test_no_trade_on_expiry_day_or_when_the_levels_were_missed(world):  # noqa: F811
    ready(world)
    world.cycle("2027-02-02T09:31:00+05:30")
    assert "expire today" in world.scanner.store.get("walls")["note"]
    assert not broken(world, "2027-02-02T10:00:00+05:30")
    world.cycle("2027-02-03T09:40:00+05:30")
    assert "missed" in world.scanner.store.get("walls")["note"]
    assert not broken(world, "2027-02-03T10:00:00+05:30") and not world.setups(OPTION_DAY)


def test_sellers_who_stay_and_late_breaks_are_not_traded(world):  # noqa: F811
    ready(world)
    assert not broken(world, left=950_000)
    assert not broken(world, "2027-02-01T13:45:00+05:30") and not world.setups(OPTION_DAY)
    assert broken(world, "2027-02-01T13:44:00+05:30")


def test_old_prices_wait_and_then_skip(world):  # noqa: F811
    ready(world)
    rows = show(world, 25_720, {**MORNING, ("CE", 25_700): 1})
    key = next(r["CE"]["key"] for r in rows if r["strike"] == 25_700)
    world.feeds["IN"].live[key]["traded"] = False
    world.cycle("2027-02-01T10:00:00+05:30")
    assert "no trade today" in world.setups(OPTION_DAY)["NIFTY"]["note"]
    world.cycle("2027-02-01T10:06:00+05:30")
    x = world.setups(OPTION_DAY)["NIFTY"]
    assert x["status"] == "SKIPPED" and "no trade today" in x["note"] and not world.trades()


def test_levels_wait_for_a_live_chain(world):  # noqa: F811
    world.scanner.update_settings(FIRST_TRADES)
    show(world, 25_600)
    world.feeds["IN"].chains = {NIFTY: (25_000, chain(25_000))}
    world.cycle("2027-02-01T09:30:10+05:30")
    assert "behind the market" in world.alerts()["option_day"] and not world.scanner.store.get("walls")
    show(world, 25_600)
    world.cycle("2027-02-01T09:31:00+05:30")
    assert world.scanner.store.get("walls")["levels"] and "option_day" not in world.alerts()


@pytest.mark.parametrize("limits,note", [
    ({OPTION_DAY: {"trade": True, "risk_per_trade": 1_500}}, "at its stop, over the ₹1,500 limit"),
    ({OPTION_DAY: {"trade": False}}, "set to list only")])
def test_limits_skip_and_say_why(world, limits, note):  # noqa: F811
    assert not broken(ready(world, **limits)) and note in world.setups(OPTION_DAY)["NIFTY"]["note"]


def test_cash_limits_the_option():
    assert "is free" in rules.buy_option(chain(25_600), 25_600, 1, 65, 5_000, 9_000)
    assert rules.buy_option(chain(25_600), 25_600, 1, 65, 5_000, 20_000).qty == 65
    assert isinstance(rules.buy_option([], 25_600, 1, 65, 5_000, 20_000), str)


def test_daily_loss_and_drawdown_stop_it(world):  # noqa: F811
    t = broken(ready(world))[0]
    option(world, t, 100)
    world.cycle("2027-02-01T11:00:00+05:30", times=2)
    assert world.trades(id=t["id"])[0]["closed_at"]
    assert world.scanner.store.get(f"locked:{OPTION_DAY}") == "2027-02-01"
    world.scanner.store.run("UPDATE paper_trades SET pnl=-6500")
    world.cycle("2027-02-01T11:01:00+05:30")
    assert "below its best" in world.scanner.store.get(f"stopped:{OPTION_DAY}")


# ── the first trades ─────────────────────────────────────────────────────────
def test_first_trades_add_up_to_30000_and_pass_every_rule():
    s, d = ScannerSettings().patched(FIRST_TRADES), DeskSettings().patched(FIRST_STOCK_TRADES)
    assert s.capital + sum(m.capital for m in (d.IN, d.US) if m.enabled) == 30_000
    assert [x for x in STYLES if s.style(x).trade] == [OPTION_DAY]


def test_the_button_changes_both_tabs_and_turns_nothing_on(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(api, "_scanner", world.scanner)
    client = TestClient(main.app)
    before = stocks_api.desk().is_on
    assert client.post("/api/scanner/first-trades", json={}).status_code == 200
    seen = client.get("/api/scanner/overview").json()
    assert seen["settings"]["capital"] == 20_000 and not seen["on"]
    s = stocks_api.desk().settings
    assert (s.IN.capital, s.US.enabled, stocks_api.desk().is_on) == (10_000, False, before)


def test_settings_saved_before_this_style_still_load():
    old = ScannerSettings().model_dump()
    old.pop(OPTION_DAY)
    small = {**old, "capital": 10_000, "daily_loss_limit": 1_000, "max_drawdown": 3_000}
    for x in ("INTRADAY", "SWING", "SWING_US", "MONTHLY", "OPTIONS"):
        small[x] = {**old[x], "risk_per_trade": 200}
    assert ScannerSettings.model_validate(small).OPTION_DAY.risk_per_trade == 1_500
    assert ScannerSettings.model_validate(old).OPTION_DAY.trade is False


# ── records and learning ─────────────────────────────────────────────────────
def test_an_older_database_gets_the_new_columns(world):  # noqa: F811
    with sqlite3.connect(world.path) as c:
        for table, column in (("setups", "traits"), ("paper_trades", "level"), ("paper_trades", "goal")):
            c.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    world.restart()
    world.scanner.store.put("walls", None)
    assert broken(ready(world))[0]["goal"] == 25_850


def test_past_prices_are_the_first_of_two_tests():
    keys = [k for k in lessons.SCANNER_KEYS if k.startswith(OPTION_DAY)]
    assert set(TRAINED["lessons"]) <= set(keys)
    assert all(x["status"] in ("OPEN", "NOTICED") for x in TRAINED["lessons"].values())  # nothing is skipped yet


def test_a_lesson_in_use_skips_a_late_break(world):  # noqa: F811
    world.scanner.store.put("lessons", {f"{OPTION_DAY}:LATE": {"status": "USED", "since": "2027-01-01", "evidence": {}}})
    ready(world)
    assert not broken(world, "2027-02-01T12:30:00+05:30")
    x = world.setups(OPTION_DAY)["NIFTY"]
    assert x["status"] == "SKIPPED" and "after noon" in x["note"] and json.loads(x["traits"]) == {"short": False, "late": True}


def test_closed_trades_teach_it(world, monkeypatch):  # noqa: F811
    t = broken(ready(world))[0]
    option(world, t, 100)
    world.cycle("2027-02-01T11:00:00+05:30")
    got = {}
    monkeypatch.setattr(lessons, "learn", lambda old, seen, today, keys: got.update(seen=seen) or (dict(old), []))
    world.scanner._learn(world.now.date())
    x, = [s for s in got["seen"] if s.strategy == OPTION_DAY]
    assert x.result < -0.9 and x.traits == {"short": False, "late": False}


def test_history_describes_one_and_two_legs(world):  # noqa: F811
    t = broken(ready(world))[0]
    option(world, t, 100)
    world.cycle("2027-02-01T11:00:00+05:30")
    row = history._scanned(world.trades(id=t["id"])[0])
    assert row["trade"] == "Bought 25700 CE, 65 units" and row["desk"] == LABELS[OPTION_DAY]
