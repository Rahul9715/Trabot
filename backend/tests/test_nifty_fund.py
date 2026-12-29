"""The plain Nifty 50 fund as a choice: its record, when it is bought and sold, and that it stays on paper."""
import json
from datetime import date, timedelta

import pytest

import app.audit as audit  # noqa: F401
from app.stocks import fund, selector, tryouts
from app.stocks.engine import DeskError
from app.stocks.settings import DeskSettings
from app.stocks.strategies import STOCK_STRATEGIES, STRATEGIES, Bar, find_entry, names_for, should_exit, trailing_stop
from tests.test_auto_strategy import flat, own_record, rec  # noqa: F401
from tests.test_live_orders import w  # noqa: F401
from tests.test_stocks_desk import trend, world  # noqa: F401

CHOSEN = {n: rec(-0.01, before="2027-01") for n in STOCK_STRATEGIES} | {fund.NAME: rec(0.03, before="2027-01")}
JAN, FEB = date(2027, 1, 4), date(2027, 1, 29)


def prices(world, last, down=False):  # noqa: F811
    world.data["IN"].bars = {"AAA": trend(last, step=-0.1 if down else 0.4), "BBB": trend(last, step=-0.1 if down else 0.2),
                             fund.SYMBOL: flat(last, 280.0, n=60)}
    world.data["IN"].prices = {fund.SYMBOL: 280.0, "AAA": 1e9, "BBB": 1e9}


def start(world, record=CHOSEN, down=False):  # noqa: F811
    prices(world, JAN, down)
    world.desk.update_settings({"mode": "AUTO", "IN": {"strategy": "AUTO"}})
    selector.shipped()["IN"] = {"strategies": record}
    world.desk.switch(True)
    world.desk.cycle("IN")


def scan(world):  # noqa: F811
    return json.loads(world.desk.store.one("SELECT result FROM scans WHERE market='IN' ORDER BY session_day DESC LIMIT 1")["result"])


# ── record ──────────────────────────────────────────────────────────────────
def test_the_record_is_the_funds_own_monthly_result():
    days = [date(2026, 11, 27), date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 31), date(2027, 1, 4)]
    bars = [Bar(d, c, c, c, c, 1) for d, c in zip(days, (90, 100, 105, 110, 99))]
    got = fund.record(bars)
    assert got == {"2026-12": [pytest.approx(0.1), 1, 1, pytest.approx(0.1), 0.0], "2027-01": [pytest.approx(-0.1), 1, 0, 0.0, pytest.approx(-0.1)]}


def test_following_it_daily_gives_the_same_record_through_a_gap_and_a_split():
    bars = trend(date(2027, 3, 31), n=80)
    halved = [b._replace(close=b.close / 2) for b in bars]
    t = fund.FundTryout(tryouts.VERSION)
    for i, b in enumerate(bars[20:], 20):
        seen = (halved if i > 50 else bars)[:i + 1]
        t.step(b.day, lambda s: None if i in (30, 31) else seen)
    assert t.s["day"] == "2027-03-31" and json.loads(json.dumps(t.s)) == t.s
    whole = fund.record(bars)
    for m in ("2027-02", "2027-03"):
        assert t.s["months"][m]["return"] == pytest.approx(whole[m][0])
        assert t.s["months"][m]["trades"] == 1
    assert sum(m["days"] for m in t.s["months"].values()) == 58
    before = json.dumps(t.s)
    t.step(bars[-1].day, lambda s: bars)
    assert json.dumps(t.s) == before


def test_a_missing_price_doesnt_make_the_catch_up_repeat(world):  # noqa: F811
    world.desk.liquid = lambda code, day: ["AAA", "BBB"]
    world.desk.update_settings({"IN": {"strategy": "AUTO", "universe": "ALL"}})
    world.desk.cycle("IN")
    t = world.desk.store.get(f"tryout:IN:{fund.NAME}")
    assert t["day"] == "2027-01-04" and t["months"] == {}
    kept = tryouts.record("IN", selector.shipped()["IN"], fund.NAME, t)
    assert "2027-01" not in kept


# ── rules ───────────────────────────────────────────────────────────────────
def test_only_india_can_choose_it_and_stock_signals_never_come_from_it():
    assert fund.NAME in names_for("IN") and fund.NAME not in names_for("US")
    assert find_entry(trend(JAN), STRATEGIES[fund.NAME]) is None
    with pytest.raises(ValueError):
        DeskSettings().patched({"US": {"strategy": fund.NAME}})


def test_the_stop_trails_by_a_fifth_and_only_moves_up():
    s, bars = STRATEGIES[fund.NAME], flat(JAN, 100.0)
    top = bars[-1].high
    assert trailing_stop(bars, s, 72, 90) == pytest.approx((0.8 * top, top))
    assert trailing_stop(bars, s, 96, 120) == (96, 120)
    assert should_exit(trend(JAN, step=-0.1), s, date(2020, 1, 1)) is None


def test_the_record_that_ships_doesnt_choose_it():
    past = selector.shipped()["IN"]
    got = selector.choose("IN", {n: tryouts.record("IN", past, n, None) for n in names_for("IN")}, "2026-12")
    v = next(v for v in got["verdicts"] if v["strategy"] == fund.NAME)
    assert v["trades"] == 36
    assert got["order"] == [] and v["months"] == 36 and "luck" in v["why"]


# ── the desk ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("down", (False, True))
def test_when_chosen_it_is_bought_within_the_limits_even_in_a_weak_market(world, down):  # noqa: F811
    start(world, down=down)
    order, = world.orders()
    assert order["symbol"] == fund.SYMBOL and order["status"] == "APPROVED" and scan(world)["healthy"] is not down
    world.go("2027-01-05T09:21:00+05:30")
    p = world.position(fund.SYMBOL)
    assert p["target"] is None and p["stop"] == pytest.approx(0.8 * p["high_close"], rel=0.02)
    assert p["strategy"] == fund.NAME and 0 < p["qty"] * p["entry"] * 0.2 <= 500 * 1.01
    plan = next(x for x in scan(world)["plans"] if x["strategy"] == fund.NAME)
    assert plan["used"] and plan["symbol"] == fund.SYMBOL
    assert not world.desk.store.all("SELECT * FROM chances WHERE strategy=?", fund.NAME)


def test_it_isnt_bought_when_it_hasnt_earned_it(world):  # noqa: F811
    start(world, CHOSEN | {fund.NAME: rec(0.005, before="2027-01")})
    assert not world.orders() and scan(world)["strategy"] is None


def test_it_is_kept_while_chosen_and_sold_when_it_no_longer_is(world):  # noqa: F811
    start(world)
    world.go("2027-01-05T09:21:00+05:30")
    prices(world, date(2027, 1, 5))
    world.go("2027-01-05T17:00:00+05:30")
    assert world.position(fund.SYMBOL)["exit_reason"] is None and len(world.orders()) == 1
    selector.shipped()["IN"] = {"strategies": {n: rec(-0.01, before="2027-02") for n in CHOSEN}}
    prices(world, FEB)
    world.go("2027-01-29T17:00:00+05:30")  # the last evening of January decides February
    assert "no longer the choice" in world.position(fund.SYMBOL)["exit_reason"]
    world.go("2027-02-01T09:21:00+05:30")
    assert world.position(fund.SYMBOL) is None


def test_after_its_stop_it_waits_for_the_next_month(world):  # noqa: F811
    start(world)
    world.go("2027-01-05T09:21:00+05:30")
    world.data["IN"].prices[fund.SYMBOL] = 222.0
    world.go("2027-01-05T10:30:00+05:30")
    assert world.position(fund.SYMBOL) is None
    prices(world, date(2027, 1, 5))
    world.go("2027-01-05T17:00:00+05:30")
    assert len([o for o in world.orders() if o["side"] == "BUY"]) == 1
    selector.shipped()["IN"] = {"strategies": {n: rec(0.03 if n == fund.NAME else -0.01, before="2027-02") for n in CHOSEN}}
    prices(world, FEB)
    world.go("2027-01-29T17:00:00+05:30")
    assert len([o for o in world.orders() if o["side"] == "BUY"]) == 2


def test_real_money_cant_choose_or_buy_it(w):  # noqa: F811
    w.paper.update_settings({"IN": {"strategy": fund.NAME}})
    w.live.go_live("IN")
    assert w.live.settings.IN.strategy == "AUTO"
    with pytest.raises(DeskError):
        w.live.update_settings({"IN": {"strategy": fund.NAME}})
    selector.shipped()["IN"] = {"strategies": CHOSEN}
    prices(w, JAN)
    w.live.cycle("IN")
    assert w.live.choice("IN", "2027-01")["order"] == [fund.NAME]
    assert not w.live.store.all("SELECT * FROM orders")
    got = json.loads(w.live.store.one("SELECT result FROM scans WHERE market='IN' ORDER BY session_day DESC LIMIT 1")["result"])
    assert "only traded on paper" in got["note"]
