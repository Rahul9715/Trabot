"""Stops and targets that Upstox holds, and the watcher that keeps them in step. Pretend broker only."""
from datetime import timedelta

import httpx
import pytest

from app.stocks.broker import BrokerUnknown
from app.stocks.strategies import raise_stop
from tests.test_live_orders import _broker, w  # noqa: F401
from tests.test_stocks_desk import at, world  # noqa: F401

DAY = "2027-01-05T"


def guard(w):
    return w.live.guards.get("IN", "AAA")


def rules(w):
    [g] = w.upstox.gtts.values()
    return {r["strategy"]: r for r in g["rules"]}


def price(w, value, when):
    w.data["IN"].prices["AAA"] = value
    w.go(DAY + when)


def trades(w):
    return w.live.store.all("SELECT * FROM trades")


# ── the trail ───────────────────────────────────────────────────────────────

def test_a_stop_5_percent_below_stays_5_percent_below_the_highest_price():
    stop, high = 95.0, 100.0
    for p, want in ((110, 104.5), (90, 104.5), (109, 104.5), (120, 114)):
        stop, high = raise_stop(stop, high, p)
        assert stop == pytest.approx(want)
    assert raise_stop(105.0, 100.0, 90, side=-1) == (pytest.approx(94.5), 90)  # a short sale trails down
    assert raise_stop(105.0, 100.0, 110, side=-1) == (105.0, 100.0)


def test_paper_stop_trails_live_prices_and_never_falls(world):
    p = world.buy()
    share = p["stop"] / p["entry"]
    world.data["IN"].prices["AAA"] = top = p["entry"] * 1.03
    world.go(DAY + "10:00:00+05:30")
    raised = world.position()["stop"]
    assert raised == pytest.approx(top * share)
    world.data["IN"].prices["AAA"] = raised + 0.5
    world.go(DAY + "10:01:00+05:30")
    assert world.position()["stop"] == raised
    world.data["IN"].prices["AAA"] = raised - 0.01
    world.go(DAY + "10:02:00+05:30")
    assert world.position() is None and "Stop hit" in world.desk.store.one("SELECT reason FROM trades")["reason"]


def test_paper_sells_at_the_target_even_with_stops_off(world):
    p = world.buy()
    assert p["target"] == pytest.approx(p["entry"] + world.desk.settings.target_r * (p["entry"] - p["stop"]))
    world.desk.set_stops(False)
    world.desk.store.run("UPDATE positions SET target=?", p["entry"] * 1.02)
    world.data["IN"].prices["AAA"] = p["entry"] * 1.021
    world.go(DAY + "11:00:00+05:30")
    assert "Target reached" in world.desk.store.one("SELECT reason FROM trades")["reason"]


def test_no_target_when_it_is_set_to_zero(world):
    world.desk.update_settings({"target_r": 0})
    assert world.buy()["target"] is None


# ── placing ─────────────────────────────────────────────────────────────────

def test_a_buy_carries_its_stop_and_target(w):
    p = w.held()
    r = rules(w)
    assert set(r) == {"ENTRY", "STOPLOSS", "TARGET"} and len(w.upstox.sent) == 1
    assert r["STOPLOSS"]["trigger_price"] == pytest.approx(p["stop"], abs=1) and r["STOPLOSS"]["trailing_gap"] > 0
    assert r["TARGET"]["trigger_price"] == pytest.approx(p["target"], abs=3)
    for x in r.values():
        assert round(x["trigger_price"] / 0.05, 6) % 1 == 0
    assert w.live.guards.held("IN", "AAA")["trails"] and not w.upstox.gtt_changes


def test_a_part_filled_buy_gets_a_stop_for_the_shares_it_has(w):
    w.ready()
    w.upstox.fill = 0.5
    for t in ("09:21:00", "09:23:00", "09:23:15", "09:23:30", "09:23:45"):
        w.go(f"{DAY}{t}+05:30")
    p, g = w.position(), guard(w)
    assert g["kind"] == "STOP" and g["qty"] == p["qty"] < w.upstox.sent[0]["quantity"]
    assert [k for k, _ in w.upstox.gtt_changes] == ["cancel", "place"] and len(w.upstox.gtts) == 1
    assert rules(w)["ENTRY"]["trigger_type"] == "BELOW" and rules(w)["ENTRY"]["transaction_type"] == "SELL"


# ── Upstox sells ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("leg,word", [("STOPLOSS", "Stop hit"), ("TARGET", "Target reached")])
def test_a_sale_by_upstox_is_booked_once_and_trabot_sends_nothing(w, leg, word):
    p = w.held()
    sold_at = p["stop"] - 0.5 if leg == "STOPLOSS" else p["target"] + 0.5
    w.upstox.trigger(leg, sold_at)
    price(w, sold_at, "11:00:00+05:30")
    price(w, sold_at, "11:01:00+05:30")
    [t] = trades(w)
    assert w.position() is None and t["exit"] == pytest.approx(sold_at, abs=0.001) and t["qty"] == p["qty"] and word in t["reason"]
    assert len(w.upstox.sent) == 1 and w.live.store.reconcile() == [] and not w.live.halted


def test_trabot_waits_30_seconds_for_upstox_then_cancels_before_selling(w):
    p = w.held()
    w.upstox.price = p["stop"] - 1
    price(w, p["stop"] - 1, "11:00:00+05:30")
    assert len(w.upstox.sent) == 1 and guard(w)
    price(w, p["stop"] - 1, "11:00:30+05:30")
    assert w.upstox.sent[-1]["order_type"] == "MARKET" and w.upstox.gtt_changes[-1][0] == "cancel" and not w.upstox.gtts
    price(w, p["stop"] - 1, "11:00:45+05:30")
    assert w.position() is None and len(trades(w)) == 1


def test_trabot_never_sells_while_upstox_may_still_sell(w):
    p = w.held()
    w.upstox.gtt_cancel_error = "Order can't be cancelled"
    for s in ("00:00", "00:45", "01:00", "05:00"):
        price(w, p["stop"] - 1, f"11:{s}+05:30")
    assert len(w.upstox.sent) == 1 and w.position() and "guard:AAA" in w.alerts()
    w.upstox.trigger("STOPLOSS", p["stop"] - 2)  # it fires after all
    price(w, p["stop"] - 2, "11:06:00+05:30")
    assert w.position() is None and len(w.upstox.sent) == 1


def test_your_own_sale_and_a_trigger_at_the_same_moment_sell_once(w):
    p = w.held()
    w.live.request_close("IN", "AAA")
    real = w.live.broker.cancel_gtt

    def fires_first(gtt_id):
        w.upstox.trigger("STOPLOSS", p["stop"])
        w.upstox.gtt_cancel_error = "Already triggered"
        real(gtt_id)
    w.live.broker.cancel_gtt = fires_first
    price(w, p["stop"] + 0.1, "11:00:00+05:30")
    price(w, p["stop"] + 0.1, "11:00:15+05:30")
    assert len(w.upstox.sent) == 1 and len(trades(w)) == 1 and w.position() is None


def test_an_unfilled_sale_by_upstox_is_cancelled_and_trabot_finishes_it(w):
    p = w.held()
    oid = w.upstox.trigger("STOPLOSS", 0, filled=0, status="open")
    w.upstox.price = p["stop"] * 0.97
    price(w, p["stop"] * 0.97, "11:00:00+05:30")
    price(w, p["stop"] * 0.97, "11:00:30+05:30")
    assert len(w.upstox.sent) == 1 and not w.upstox.cancels
    price(w, p["stop"] * 0.97, "11:01:15+05:30")
    assert w.upstox.cancels == [oid]
    price(w, p["entry"], "11:01:30+05:30")  # even though the price is back
    price(w, p["entry"], "11:01:45+05:30")
    assert w.position() is None and len(w.upstox.sent) == 2 and len(trades(w)) == 1


def test_a_part_filled_sale_by_upstox_leaves_the_rest_to_trabot(w):
    p = w.held()
    w.upstox.trigger("STOPLOSS", p["stop"], filled=0.5, status="cancelled")
    w.upstox.price = p["stop"]
    for s in ("00", "15", "30"):
        price(w, p["stop"], f"11:00:{s}+05:30")
    assert w.position() is None and sum(t["qty"] for t in trades(w)) == p["qty"] and w.live.store.reconcile() == []


# ── Trabot was down ─────────────────────────────────────────────────────────

def test_a_sale_while_trabot_was_down_is_found_the_next_day(w):
    p = w.held()
    oid = w.upstox.trigger("STOPLOSS", p["stop"])
    w.upstox.gtts.clear()               # finished orders aren't listed
    w.upstox.orders.pop(oid)            # and the order book is empty the next day
    w.upstox.history = [{"instrument_token": "NSE_EQ|AAA", "transaction_type": "SELL", "quantity": p["qty"], "price": p["stop"]}]
    w.open_live()
    w.now = at("2027-01-06T10:00:00+05:30")
    w.relogin()
    w.live.cycle("IN")
    [t] = trades(w)
    assert t["exit"] == pytest.approx(p["stop"], abs=0.001) and w.position() is None and not w.live.halted


def test_a_sale_that_cannot_be_matched_halts_and_asks(w):
    w.held()
    w.upstox.gtts.clear()
    w.upstox.held.clear()
    w.now = at("2027-01-06T10:00:00+05:30")
    w.relogin()
    w.live.cycle("IN")
    assert w.live.halted and "shares:AAA" in w.alerts() and w.position() and len(w.upstox.sent) == 1


def test_without_a_login_the_alert_says_upstox_still_holds_the_stop(w):
    w.held()
    w.live.broker.session.clear()
    w.go(DAY + "11:00:00+05:30")
    assert "Upstox still holds the stop for AAA" in w.live.store.one("SELECT message FROM alerts WHERE code='login'")["message"]


# ── the watcher ─────────────────────────────────────────────────────────────

def test_the_stop_at_upstox_follows_the_price_up_only(w):
    p = w.held()
    first = rules(w)["STOPLOSS"]["trigger_price"]
    price(w, p["entry"] * 1.03, "10:00:00+05:30")
    r = rules(w)
    raised = r["STOPLOSS"]["trigger_price"]
    assert raised > first and raised == pytest.approx(w.position()["stop"], abs=0.5)
    assert r["TARGET"]["trigger_price"] == guard(w)["target"] and r["STOPLOSS"]["trailing_gap"] == guard(w)["gap"]
    n = len(w.upstox.gtt_changes)
    price(w, p["entry"] * 1.02, "10:01:00+05:30")
    price(w, p["entry"] * 1.0301, "10:02:00+05:30")
    assert len(w.upstox.gtt_changes) == n and rules(w)["STOPLOSS"]["trigger_price"] == raised


def test_a_stop_that_upstox_trailed_further_is_not_lowered(w):
    p = w.held()
    rules(w)["STOPLOSS"]["trigger_price"] = higher = round(p["entry"] * 1.02, 0)
    price(w, p["entry"] * 1.04, "10:00:00+05:30")
    assert rules(w)["STOPLOSS"]["trigger_price"] >= higher


def test_a_tighter_maximum_moves_the_stop_at_upstox(w):
    p = w.held()
    w.live.update_settings({"max_stop_loss_pct": 1})
    price(w, p["entry"], "10:00:00+05:30")
    assert rules(w)["STOPLOSS"]["trigger_price"] == pytest.approx(p["entry"] * 0.99, abs=0.1)
    w.live.update_settings({"max_stop_loss_pct": 20})
    price(w, p["entry"], "10:01:00+05:30")
    assert rules(w)["STOPLOSS"]["trigger_price"] == pytest.approx(p["entry"] * 0.99, abs=0.1)


def test_a_dropped_order_is_replaced_by_a_plain_stop(w):
    p = w.held()
    for r in rules(w).values():
        r["status"] = "CANCELLED"
    w.upstox.gtts.clear()  # no longer listed, and the shares are still there
    price(w, p["entry"], "10:00:00+05:30")
    g = guard(w)
    assert g["kind"] == "STOP" and g["qty"] == p["qty"] and g["stop"] <= p["stop"] + 1e-6
    price(w, p["entry"] * 1.03, "10:01:00+05:30")
    assert rules(w)["ENTRY"]["trigger_price"] > g["stop"]


def test_a_refused_stop_warns_and_waits_before_trying_again(w):
    p = w.held()
    w.upstox.gtts.clear()
    w.upstox.gtt_error = (400, {"errors": [{"message": "Too many GTT orders"}]})
    for t in ("10:00:00", "10:00:15", "10:04:00"):
        price(w, p["entry"], t + "+05:30")
    assert len(w.upstox.gtt_changes) == 1 and "guard:AAA" in w.alerts()
    w.upstox.gtt_error = None
    price(w, p["entry"], "10:06:00+05:30")
    assert guard(w)["status"] == "ACTIVE" and "guard:AAA" not in w.alerts()


def test_a_stop_with_a_lost_answer_is_looked_up_and_never_sent_twice(w):
    p = w.held()
    w.upstox.gtts.clear()
    w.upstox.gtt_error = "timeout after"
    price(w, p["entry"], "10:00:00+05:30")
    assert guard(w)["status"] == "SENDING"
    price(w, p["entry"], "10:00:15+05:30")
    assert guard(w)["status"] == "ACTIVE" and len(w.upstox.gtt_changes) == 1


@pytest.mark.parametrize("change", ["halt", "off", "paper"])
def test_halt_off_and_paper_leave_the_stop_at_upstox(w, change):
    p = w.held()
    {"halt": lambda: w.live.halt("test"), "off": lambda: w.live.switch(False), "paper": w.live.go_paper}[change]()
    price(w, p["entry"], "10:00:00+05:30")
    assert len(w.upstox.gtts) == 1 and not w.upstox.gtt_changes
    price(w, p["entry"] * 1.03, "10:01:00+05:30")
    assert w.upstox.gtt_changes[-1][0] == "modify"  # the watcher keeps working


def test_turning_stops_off_takes_them_away_from_upstox_until_they_are_on_again(w):
    p = w.held()
    w.live.set_stops(False)
    price(w, p["entry"], "10:00:00+05:30")
    price(w, p["entry"], "10:00:15+05:30")
    assert not w.upstox.gtts and guard(w) is None
    w.live.set_stops(True)
    price(w, p["entry"], "10:01:00+05:30")
    assert guard(w)["kind"] == "STOP" and len(w.upstox.gtts) == 1


def test_a_stop_without_a_position_is_removed(w):
    p = w.held()
    w.live.record_outside_sale("IN", "AAA", p["qty"], 250)
    w.go(DAY + "10:00:00+05:30")
    w.go(DAY + "10:00:15+05:30")
    assert not w.upstox.gtts and guard(w) is None


def test_the_watcher_leaves_a_suspected_split_alone(w):
    p = w.held()
    w.live.store.run("UPDATE positions SET frozen='test'")
    price(w, p["entry"] / 2, "10:00:00+05:30")
    assert len(w.upstox.gtts) == 1 and not w.upstox.gtt_changes and len(w.upstox.sent) == 1


def test_an_unreadable_answer_about_a_held_order_is_unknown(tmp_path):
    for body in ({"status": "success", "data": None}, {"status": "success", "data": [{"gtt_order_id": "1"}]}):
        with pytest.raises(BrokerUnknown):
            _broker(tmp_path, lambda r, body=body: httpx.Response(200, json=body)).gtts()


def test_us_positions_are_never_sent_to_the_indian_service(w):
    w.live.go_live("US")
    w.now = at("2027-01-04T16:45:00-05:00")
    w.relogin()
    w.live.cycle("US")
    w.live.decide(w.orders(market="US")[0]["id"], True)
    w.data["US"].prices = {"XYZ": w.data["US"].bars["XYZ"][-1].close}
    w.now = at("2027-01-05T09:37:00-05:00")
    w.relogin()
    for _ in range(3):
        w.live.cycle("US")
        w.now += timedelta(seconds=15)
    assert w.position("XYZ") and not w.upstox.gtts and not w.upstox.gtt_changes and w.live.guards.held("US", "XYZ") is None


def test_a_failed_start_up_check_halts_and_leaves_the_stop_at_upstox(w):
    w.held()
    w.live.store.run("UPDATE positions SET qty=qty+1")
    assert "fill history" in w.open_live().halted and len(w.upstox.gtts) == 1
