"""The maximum stop-loss, the on/off button, and releasing the kill switch."""
from datetime import datetime, timedelta, timezone

import pytest

from app import main, stop_loss
from app.stocks import api, engine
from tests.test_hardening import approve, client, order  # noqa: F401
from tests.test_live_orders import w, web  # noqa: F401
from tests.test_stocks_desk import at, world  # noqa: F401


# ── stock desk ──────────────────────────────────────────────────────────────

def test_default_is_on_at_20_percent_and_never_loosens_a_tighter_stop(world):
    p = world.buy()
    assert world.desk.settings.max_stop_loss_pct == 20 and world.desk.stops_off_until is None
    assert p["stop"] > p["entry"] * 0.8 and world.desk.stop_price(p) == p["stop"]


def test_a_lower_maximum_protects_positions_already_held(world):
    p = world.buy()
    world.desk.update_settings({"max_stop_loss_pct": 1})
    assert world.desk.stop_price(p) == pytest.approx(p["entry"] * 0.99) and p["entry"] * 0.985 > p["stop"]
    world.data["IN"].prices["AAA"] = p["entry"] * 0.985
    world.go("2027-01-05T11:00:00+05:30")
    assert world.position() is None
    assert "Stop hit" in world.desk.store.one("SELECT reason FROM trades")["reason"]


def test_a_new_trade_is_sized_on_the_stop_it_will_have(world):
    world.desk.update_settings({"max_stop_loss_pct": 1.4, "max_cost_to_risk": 0.5})
    p = world.buy()
    assert p["qty"] > 500 / (p["entry"] - p["stop"])  # more shares than the strategy's wider stop would allow
    assert p["qty"] * (p["entry"] - world.desk.stop_price(p)) <= 500 * 1.001


@pytest.mark.parametrize("pct", [0, 0.5, 51, float("nan")])
def test_the_maximum_has_limits(world, pct):
    with pytest.raises(ValueError):
        world.desk.update_settings({"max_stop_loss_pct": pct})


def test_off_lasts_until_8_am_and_then_a_passed_stop_sells(world):
    p = world.buy()
    world.go("2027-01-05T10:00:00+05:30")
    world.desk.set_stops(False)
    assert datetime.fromisoformat(world.desk.stops_off_until) == at("2027-01-06T08:00:00+05:30")
    world.data["IN"].prices["AAA"] = p["stop"] * 0.99
    world.go("2027-01-05T11:00:00+05:30")
    assert world.position()
    world.open_desk()  # a restart keeps the choice
    world.go("2027-01-05T11:01:00+05:30")
    assert world.position()
    world.go("2027-01-06T09:16:00+05:30")
    assert world.desk.stops_off_until is None and world.position() is None


def test_off_after_midnight_covers_the_us_session_that_is_still_open(world):
    world.now = at("2027-01-06T00:30:00+05:30")
    world.desk.set_stops(False)
    assert datetime.fromisoformat(world.desk.stops_off_until) == at("2027-01-06T08:00:00+05:30")


def test_selling_by_hand_works_while_stops_are_off(world):
    world.buy()
    world.desk.set_stops(False)
    world.desk.request_close("IN", "AAA")
    world.go("2027-01-05T11:00:00+05:30")
    assert world.position() is None


def test_a_broken_ledger_blocks_off_but_not_on(world, monkeypatch):
    world.desk.set_stops(False)

    def broken(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(engine, "record_event", broken)
    world.desk.set_stops(True)
    assert world.desk.stops_off_until is None
    with pytest.raises(OSError):
        world.desk.set_stops(False)
    assert world.desk.stops_off_until is None


def test_real_money_has_its_own_switch_behind_the_authenticator(web, w):
    web.app.dependency_overrides[api.require_recent_mfa] = lambda: None
    w.held()
    assert [b["book"] for b in api.stop_losses()] == ["PAPER", "LIVE"]
    assert web.post("/api/stocks/stops?book=PAPER", json={"on": False}).status_code == 200
    assert w.live.stops_off_until is None  # paper never changes real stops
    assert web.post("/api/stocks/stops?book=LIVE", json={"on": False}).status_code == 403
    assert w.live.stops_off_until is None
    assert web.post("/api/stocks/live/stops-off").status_code == 200
    w.crash_to_stop()
    assert w.position() and len(w.upstox.sent) == 1
    assert web.post("/api/stocks/stops?book=LIVE", json={"on": True}).status_code == 200
    w.go("2027-01-05T11:01:00+05:30")
    w.go("2027-01-05T11:01:15+05:30")
    assert w.position() is None


# ── the Dashboard's paper trades ────────────────────────────────────────────

def tick(price, age=0):
    at_ = datetime.now(timezone.utc) - timedelta(seconds=age)
    main.state.ticks["K"] = {"ltp": price, "received_at": at_.isoformat()}


@pytest.fixture
def trade(client):  # noqa: F811
    approve(client)
    assert client.post("/api/orders/paper", json=order(1)).status_code == 200
    return main.state.orders[0]


def test_a_paper_trade_closes_at_its_stop_even_with_the_kill_switch_on(client, trade):  # noqa: F811
    before = main.state.daily_realised_pnl
    tick(99.5)
    stop_loss.check(main.state)
    assert trade["status"] == "OPEN"
    main.state.kill_switch = True
    tick(98.9)
    stop_loss.check(main.state)
    assert trade["status"] == "CLOSED" and trade["actual_exit"] == 98.9 and trade["exit_reason"] == "Stop hit at 99.00"
    assert trade["charges"] > 0 and trade["net_pnl"] == pytest.approx(-1.1 - trade["charges"], abs=0.01)
    stop_loss.check(main.state)
    assert main.state.daily_realised_pnl == pytest.approx(before + trade["net_pnl"])


def test_an_old_price_or_stops_off_closes_nothing(client, trade):  # noqa: F811
    tick(90, age=60)
    stop_loss.check(main.state)
    assert client.post("/api/stocks/stops", json={"on": False}).status_code == 200
    tick(90)
    stop_loss.check(main.state)
    assert trade["status"] == "OPEN"
    assert client.get("/api/status").json()["stop_losses"][0]["off_until"]
    assert client.post("/api/stocks/stops", json={"on": True}).status_code == 200
    stop_loss.check(main.state)
    assert trade["status"] == "CLOSED"


def test_the_maximum_applies_on_both_sides_and_is_shown(client, trade):  # noqa: F811
    assert stop_loss.level({"side": "BUY", "entry": 100, "stop_loss": 70}, 20) == 80
    assert stop_loss.level({"side": "SELL", "entry": 100, "stop_loss": 130}, 20) == 120
    assert stop_loss.level({"side": "SELL", "entry": 100, "stop_loss": 101}, 20) == 101
    trade["actual_stop_loss"] = 50
    assert client.get("/api/orders").json()[0]["stop_now"] == 80


def test_a_broken_ledger_does_not_block_a_stop(client, trade, monkeypatch):  # noqa: F811
    def broken(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(stop_loss, "record_event", broken)
    tick(98)
    stop_loss.check(main.state)
    assert trade["status"] == "CLOSED"


def test_the_kill_switch_can_be_released_before_the_agent_starts(client):  # noqa: F811
    main.state.bot_enabled, main.state.kill_switch = False, True
    r = client.post("/api/kill-switch/reset", json={})
    assert r.status_code == 200 and "agent is still off" in r.json()["message"]
    assert not main.state.kill_switch and not main.state.bot_enabled
    assert client.post("/api/orders/paper", json=order(1)).status_code == 403
