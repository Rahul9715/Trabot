"""Every limit and control on the dashboard, checked by its effect on trades and not only by its saved value."""
import sqlite3
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app import audit, history, main
from app.scanner import api as scanner_api
from app.stocks import api
from app.stocks.engine import DeskError
from app.stocks.markets import MARKETS
from app.stocks.settings import DeskSettings
from app.scanner.settings import ScannerSettings
from tests.test_live_orders import w  # noqa: F401
from tests.test_stocks_desk import trend, world  # noqa: F401

EVENING, MORNING = "2027-01-04T17:00:00+05:30", "2027-01-05T09:21:00+05:30"
NAMES = [f"N{i}" for i in range(6)]


def six(world, **market):  # noqa: F811
    """Six stocks that all signal, with room for all of them unless a limit says otherwise."""
    world.data["IN"].bars = {n: trend(date(2027, 1, 4), step=0.2 + i * 0.05) for i, n in enumerate(NAMES)}
    world.data["IN"].prices = {n: b[-1].close for n, b in world.data["IN"].bars.items()}
    world.desk.update_settings({"mode": "AUTO", "max_cost_to_risk": 0.5, "IN": {
        "symbols": NAMES, "capital": 500_000, "risk_per_trade": 5000, "daily_loss_limit": 50_000,
        "max_positions": 6, "max_entries_per_day": 6, **market}})
    world.desk.switch(True)
    world.go(EVENING)


def held(world):  # noqa: F811
    return world.desk.store.all("SELECT * FROM positions")


def morning(world, minutes=4):  # noqa: F811
    world.go(MORNING)
    for _ in range(minutes):
        world.now += timedelta(minutes=1)
        world.desk.cycle("IN")
    return held(world)


# ── limits on new trades ────────────────────────────────────────────────────
@pytest.mark.parametrize("limit", (1, 2, 4))
def test_open_positions_and_trades_per_day_are_never_exceeded(world, limit):  # noqa: F811
    six(world, max_positions=limit)
    assert len(morning(world)) == limit


@pytest.mark.parametrize("limit", (1, 2, 4))
def test_trades_per_day_are_never_exceeded_even_after_a_sale(world, limit):  # noqa: F811
    six(world, max_entries_per_day=limit)
    assert len(morning(world)) == limit
    world.desk.request_close("IN", held(world)[0]["symbol"])
    assert len(morning(world)) == limit - 1
    bought = [o for o in world.orders(status="FILLED") if o["side"] == "BUY"]
    assert len(bought) == limit


@pytest.mark.parametrize("risk", (500, 2000, 9000))
def test_risk_and_capital_bound_every_position(world, risk):  # noqa: F811
    six(world, risk_per_trade=risk)
    positions = morning(world)
    assert positions
    for p in positions:
        assert p["qty"] * (p["entry"] - p["stop"]) <= risk * 1.001
        assert p["qty"] * p["entry"] <= 500_000 / 6 * 1.001
    assert sum(p["qty"] * p["entry"] for p in positions) <= 500_000


def test_a_lower_risk_also_applies_to_trades_already_planned(world):  # noqa: F811
    six(world)
    world.desk.update_settings({"IN": {"risk_per_trade": 500}})
    assert all(p["qty"] * (p["entry"] - p["stop"]) <= 500.5 for p in morning(world))


def test_the_cost_limit_refuses_trades(world):  # noqa: F811
    world.desk.update_settings({"mode": "AUTO", "max_cost_to_risk": 0.02})
    world.desk.switch(True)
    world.go(EVENING)
    assert not world.orders()


def test_a_closer_maximum_stop_is_used_at_the_purchase(world):  # noqa: F811
    six(world)
    world.desk.update_settings({"max_stop_loss_pct": 1})
    assert all(p["stop"] == pytest.approx(p["entry"] * 0.99) for p in morning(world))


@pytest.mark.parametrize("r", (0, 2))
def test_the_target_setting_is_used_and_zero_means_none(world, r):  # noqa: F811
    six(world)
    world.desk.update_settings({"target_r": r})
    for p in morning(world):
        want = p["entry"] + r * (p["entry"] - p["stop"]) if r else None
        assert p["target"] == (pytest.approx(want) if r else None)


# ── controls that change what is already waiting ────────────────────────────
def test_a_market_that_is_turned_off_drops_its_waiting_trades_and_they_return(world):  # noqa: F811
    six(world)
    assert world.orders(status="APPROVED")
    world.desk.update_settings({"IN": {"enabled": False}})
    assert not world.orders(status="APPROVED") and not morning(world)
    world.now = world.now.replace(hour=4, minute=0)  # 9:30 AM in India
    world.desk.update_settings({"IN": {"enabled": True}})
    assert morning(world)


def test_approving_says_no_when_the_market_is_off(world):  # noqa: F811
    world.desk.switch(True)
    world.go(EVENING)
    order = world.orders(status="PROPOSED")[0]
    world.desk.store.run("UPDATE orders SET status='PROPOSED'")
    world.desk.update_settings({"IN": {"enabled": False}})
    world.desk.store.run("UPDATE orders SET status='PROPOSED'")
    with pytest.raises(DeskError, match="off for that market"):
        world.desk.decide(order["id"], True)


def test_approving_says_no_after_the_daily_loss_limit(world):  # noqa: F811
    world.desk.switch(True)
    world.go(EVENING)
    order = world.orders(status="PROPOSED")[0]
    world.desk.store.put("lock:IN", order["session_day"])
    with pytest.raises(DeskError, match="daily loss limit"):
        world.desk.decide(order["id"], True)


def test_another_strategy_replaces_the_waiting_trades(world):  # noqa: F811
    six(world)
    assert {o["strategy"] for o in world.orders(status="APPROVED")} == {"MOMENTUM"}
    world.desk.update_settings({"IN": {"strategy": "STEADY"}})
    assert not world.orders(status="APPROVED")
    world.go("2027-01-04T17:05:00+05:30")
    waiting = world.orders(status="APPROVED")
    assert waiting and {o["strategy"] for o in waiting} == {"STEADY"}
    assert all(o["stop_distance"] > 0 and o["limit_price"] > 0 for o in waiting)


def test_a_stock_taken_off_the_list_is_not_bought(world):  # noqa: F811
    six(world)
    world.desk.update_settings({"IN": {"symbols": NAMES[:2]}})
    world.go("2027-01-04T17:05:00+05:30")
    assert {p["symbol"] for p in morning(world)} <= set(NAMES[:2])


def test_automatic_mode_trades_what_was_waiting_and_approval_mode_asks_again(world):  # noqa: F811
    world.desk.switch(True)
    world.go(EVENING)
    declined, *_ = world.orders(status="PROPOSED")
    world.desk.decide(declined["id"], False)
    waiting = {o["id"] for o in world.orders(status="PROPOSED")}
    assert waiting
    world.desk.update_settings({"mode": "AUTO"})
    assert {o["id"] for o in world.orders(status="APPROVED")} == waiting    # the declined one stays declined
    world.desk.update_settings({"mode": "SEMI"})
    assert {o["id"] for o in world.orders(status="PROPOSED")} == waiting


# ── ceilings and defaults ───────────────────────────────────────────────────
def test_the_overall_halt_cant_be_set_out_of_reach():
    client = TestClient(main.app)
    r = client.patch("/api/stocks/settings", json={"max_drawdown": 15_001})
    assert r.status_code == 422 and "30%" in r.json()["detail"]
    assert client.patch("/api/stocks/settings", json={"max_drawdown": 15_000}).status_code == 200


def test_old_saved_limits_still_load(world):  # noqa: F811
    saved = world.desk.settings.model_dump()
    world.desk.store.put("settings", {**saved, "max_drawdown": 999_999})
    assert world.desk.settings.max_drawdown == 999_999


def test_the_defaults_start_with_50000_and_fit_together():
    d, s = DeskSettings(), ScannerSettings()
    assert d.IN.capital + d.US.capital == 50_000 and s.capital == 50_000
    for m in (d.IN, d.US):
        assert m.risk_per_trade <= 0.04 * m.capital and m.risk_per_trade * m.max_positions <= m.daily_loss_limit * 1.001
        assert m.daily_loss_limit <= 0.06 * m.capital and m.strategy == "AUTO"
    assert d.mode == "SEMI" and d.max_drawdown == 5000 and d.target_r > 1
    assert d.IN.daily_loss_limit + d.US.daily_loss_limit <= d.max_drawdown


# ── every closed trade is kept and shown ────────────────────────────────────
def test_history_has_every_closed_trade_of_both_tabs_newest_first():
    add = api.desk().store.run
    for i in range(60):
        add("INSERT INTO trades (market,symbol,strategy,qty,entry,exit,charges,net,opened_at,closed_at,reason) VALUES "
            "('IN',?,'MOMENTUM',5,100,110,2,?,'2027-01-01',?,'Stop hit')", f"T{i}", 48 if i % 2 else -48, f"2027-02-{i // 24 + 1:02d}T{i % 24:02d}")
    client = TestClient(main.app)
    first = client.get("/api/history?limit=25").json()
    assert first["total"] == 60 and first["won"] == 30 and first["trades"][0]["symbol"] == "T59"
    everything = client.get("/api/history?limit=100000").json()["trades"]
    assert len(everything) == 60 and client.get("/api/history?limit=25&offset=50").json()["trades"] == everything[50:]
    assert client.get("/api/history?book=LIVE").json()["total"] == 0


def test_history_includes_scanner_trades():
    scan = scanner_api.scanner().store
    names = {r["name"] for r in scan.all("PRAGMA table_info(paper_trades)")}
    row = {"id": "x", "setup_id": "y", "style": "OPTIONS", "market": "IN", "symbol": "NIFTY", "key": "k", "rule": "r", "direction": 1,
           "qty": 65, "legs": '[{"strike":25000,"kind":"CE","side":1},{"strike":25200,"kind":"CE","side":-1}]', "fx": 1, "entry": 80, "entry_charges": 30,
           "stop": 40, "high": 80, "last_close": 80, "max_loss": 5000, "tied": 5000, "mark": 120, "mark_at": "2027-02-01", "pnl": 2500,
           "opened_day": "2027-02-01", "opened_at": "2027-02-01", "closed_day": "2027-02-02", "closed_at": "2027-02-02", "exit": 120,
           "exit_reason": "Target reached"}
    assert set(row) <= names
    with sqlite3.connect(scan.path) as c:  # a plain connection, so the trade needs no setup beside it
        c.execute(f"INSERT INTO paper_trades ({','.join(row)}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
    got = TestClient(main.app).get("/api/history").json()["trades"]
    assert [(t["trade"], t["result"], t["result_currency"]) for t in got] == [("Bought 25000 CE, sold 25200 CE, 65 units", 2500, "INR")]


# ── found by the two reviews of pull request 28 ─────────────────────────────
def test_automatic_mode_never_approves_real_trades_that_were_already_waiting(w):  # noqa: F811
    w.live.go_live("IN")
    w.go(EVENING)
    waiting = w.live.store.all("SELECT * FROM orders WHERE status='PROPOSED'")
    assert waiting
    w.live.update_settings({"mode": "AUTO"})
    assert not w.live.store.all("SELECT * FROM orders WHERE status='APPROVED'")
    w.data["IN"].prices = {s: b[-1].close for s, b in w.data["IN"].bars.items()}
    w.go(MORNING)
    assert w.upstox.sent == []


@pytest.mark.parametrize("change", ["stocks", "switch", "old database"])
def test_real_trades_planned_again_in_automatic_mode_still_need_the_approval_they_waited_for(w, change):  # noqa: F811
    w.live.go_live("IN")
    w.go(EVENING)
    waiting = {o["id"] for o in w.live.store.all("SELECT * FROM orders WHERE status='PROPOSED'")}
    w.live.update_settings({"mode": "AUTO"})
    if change == "stocks":
        w.live.update_settings({"IN": {"symbols": w.live.settings.IN.symbols[::-1]}})
    else:
        w.live.switch(False)
        if change == "old database":
            w.live.store.run("UPDATE orders SET asked=NULL")
        w.live.switch(True)
    w.go("2027-01-04T17:05:00+05:30")
    again = {o["id"]: o["status"] for o in w.live.store.all("SELECT * FROM orders")}
    assert waiting and all(again[i] == "PROPOSED" for i in waiting)
    w.data["IN"].prices = {s: b[-1].close for s, b in w.data["IN"].bars.items()}
    w.go(MORNING)
    assert w.upstox.sent == []


def test_real_trades_automatic_mode_planned_itself_return_approved(w):  # noqa: F811
    w.live.go_live("IN")
    w.live.update_settings({"mode": "AUTO"})
    w.go(EVENING)
    before = {o["id"] for o in w.live.store.all("SELECT * FROM orders WHERE status='APPROVED'")}
    w.live.switch(False)
    w.live.switch(True)
    w.go("2027-01-04T17:05:00+05:30")
    assert before and before == {o["id"] for o in w.live.store.all("SELECT * FROM orders WHERE status='APPROVED'")}


def test_approval_mode_returns_even_if_the_audit_ledger_is_broken(w, monkeypatch):  # noqa: F811
    w.live.go_live("IN")
    w.live.update_settings({"mode": "AUTO"})
    w.go(EVENING)

    def broken(*a, **k):
        raise sqlite3.DatabaseError("broken")
    monkeypatch.setattr("app.stocks.engine.record_event", broken)
    monkeypatch.setattr(main, "record_event", broken)
    monkeypatch.setattr(api, "_live", w.live)
    web = TestClient(main.app)
    assert web.patch("/api/stocks/settings", json={"slippage_bps": 6}).status_code == 503  # the ledger really is broken
    assert web.post("/api/stocks/live/ask-first").json() == {"mode": "SEMI"}
    assert w.live.settings.mode == "SEMI"
    assert {o["status"] for o in w.live.store.all("SELECT * FROM orders")} == {"PROPOSED"}
    assert any("audit" in a["message"] for a in w.live.store.all("SELECT * FROM alerts"))


@pytest.mark.parametrize("approved", [False, True])
def test_a_waiting_trade_the_new_limits_refuse_is_cancelled_with_the_reason(world, approved):  # noqa: F811
    world.desk.switch(True)
    world.go(EVENING)
    waiting = [o for o in world.orders() if o["market"] == "IN"]
    if approved:
        world.desk.decide(waiting[0]["id"], True)
    world.desk.update_settings({"max_cost_to_risk": 0.02})
    world.go("2027-01-04T17:05:00+05:30")
    after = [o for o in world.orders() if o["market"] == "IN"]
    assert waiting and {o["status"] for o in after} == {"CANCELLED"} and all("cost" in o["note"].lower() for o in after)
    with pytest.raises(DeskError):
        world.desk.decide(waiting[0]["id"], True)
    world.desk.update_settings({"max_cost_to_risk": 0.25})
    world.go("2027-01-04T17:06:00+05:30")
    assert {o["status"] for o in world.orders() if o["market"] == "IN"} == {"PROPOSED"}


def test_a_target_below_one_saved_by_an_older_version_still_loads(world):  # noqa: F811
    world.desk.store.put("settings", {**world.desk.settings.model_dump(), "target_r": 0.5})
    assert world.desk.settings.target_r == 1
    assert world.desk.update_settings({"slippage_bps": 6}).target_r == 1


def test_settings_changed_during_a_scan_are_used(world):  # noqa: F811
    six(world)
    world.desk._rescan("IN")
    world.desk.store.run("DELETE FROM orders")
    real, data = world.data["IN"].daily_bars, world.data["IN"]

    def slow(*a):
        data.daily_bars = real
        world.desk.update_settings({"IN": {"symbols": NAMES[:2]}})
        return real(*a)
    data.daily_bars = slow
    world.go("2027-01-04T17:05:00+05:30")
    assert not world.orders()
    world.go("2027-01-04T17:06:00+05:30")
    assert world.orders() and {o["symbol"] for o in world.orders()} <= set(NAMES[:2])


def test_the_real_fall_limit_counts_only_real_markets(w):  # noqa: F811
    w.paper.update_settings({"max_drawdown": 15_000})
    w.live.go_live("IN")
    assert w.live.settings.max_drawdown == 7_500
    with pytest.raises(ValueError, match="real money"):
        w.live.update_settings({"max_drawdown": 7_501})
    w.live.go_live("US")
    w.live.update_settings({"max_drawdown": 15_000})
    w.live.go_paper("US")
    assert w.live.settings.max_drawdown == 7_500


def test_an_old_high_fall_limit_blocks_no_other_change(world):  # noqa: F811
    world.desk.store.put("settings", {**world.desk.settings.model_dump(), "mode": "AUTO", "max_drawdown": 20_000})
    assert world.desk.update_settings({"mode": "SEMI"}).mode == "SEMI"
    with pytest.raises(ValueError):
        world.desk.update_settings({"IN": {"capital": 20_000}})
    assert world.desk.update_settings({"max_drawdown": 9_000}).max_drawdown == 9_000


def test_waiting_quantities_follow_the_limits_but_never_grow_past_an_approval(world):  # noqa: F811
    world.desk.switch(True)
    world.go(EVENING)
    before = {o["id"]: o["qty"] for o in world.orders(status="PROPOSED")}
    first = next(iter(before))
    world.desk.decide(first, True)
    world.desk.update_settings({"max_cost_to_risk": 0.5, "IN": {"risk_per_trade": 250}})
    world.go("2027-01-04T17:05:00+05:30")
    lower = {o["id"]: o["qty"] for o in world.orders() if o["market"] == "IN"}
    assert before.keys() == lower.keys() and all(lower[i] < before[i] for i in before)
    world.desk.update_settings({"IN": {"risk_per_trade": 500}})
    world.go("2027-01-04T17:06:00+05:30")
    again = {o["id"]: (o["status"], o["qty"]) for o in world.orders()}
    assert again[first] == ("APPROVED", lower[first])
    assert all(v == ("PROPOSED", before[i]) for i, v in again.items() if i != first)


def test_a_refused_change_is_not_recorded(world):  # noqa: F811
    world.buy()
    count = lambda: sum(e["event_type"] == "STOCKS_SETTINGS_CHANGED" for e in audit.list_events(500))
    before = count()
    with pytest.raises(DeskError):
        world.desk.update_settings({"IN": {"capital": 1_000, "risk_per_trade": 40, "daily_loss_limit": 100}})
    assert count() == before and world.desk.settings.IN.capital == 25_000


def test_real_trades_are_sized_inside_the_servers_order_limit(w):  # noqa: F811
    w.paper.update_settings({"max_cost_to_risk": 0.5, "IN": {"capital": 50_000, "risk_per_trade": 2500, "daily_loss_limit": 5000, "max_positions": 1}})
    w.live.go_live("IN")
    w.live.max_order_inr = 5_000
    w.go(EVENING)
    waiting = w.live.store.all("SELECT * FROM orders WHERE status='PROPOSED'")
    assert waiting and all(0 < o["qty"] * o["limit_price"] <= 5_100 for o in waiting)


@pytest.mark.parametrize("path, body, words", (
    ("stocks", {"IN": {"risk_per_trade": 0}}, "India, Risk per trade must be more than 0"),
    ("stocks", {"IN": {"capital": 5}}, "India, Capital must be at least 1,000"),
    ("stocks", {"US": {"capital": None}}, "US, Capital must be a number"),
    ("stocks", {"IN": {"max_positions": 1.5}}, "India, Max open trades must be a whole number"),
    ("stocks", {"IN": {"risk_per_trade": 5000}}, "India: Risk per trade can't exceed 5%"),
    ("stocks", {"target_r": 0.5}, "Target: use 0 for no target, or 1 and above"),
    ("scanner", {"SWING_US": {"max_positions": 99}}, "Stocks held for days (US), Max open trades can't be more than 10"),
    ("scanner", {"daily_loss_limit": 20_000}, "The daily loss limit can't be more than")))
def test_a_refused_limit_is_explained_in_the_pages_own_words(path, body, words):
    r = TestClient(main.app).patch(f"/api/{path}/settings", json=body)
    assert r.status_code == 422 and r.json()["detail"].startswith(words), r.json()


def test_quantities_in_the_history_are_exact():
    assert [history._qty(n) for n in (1234567, 123.4567, 100, 0.25)] == ["1234567", "123.4567", "100", "0.25"]


@pytest.mark.parametrize("bad", ({"lots": 0}, {"max_risk": -5}, {"min_pop": 5}))
def test_the_options_tab_refuses_impossible_numbers(bad):
    assert TestClient(main.app).post("/api/options/analyze", json={"underlying": "NIFTY", **bad}).status_code == 422


def test_the_dollar_rate_is_neither_a_trading_result_nor_a_loss(world):  # noqa: F811
    d, s = world.desk, world.desk.store
    d.switch(True)
    world.go(EVENING)
    before = {"rate": 90.0, "day": "2027-01-04", "source": "test"}
    s.put("fx", before)
    d._fund("US", 25_000)
    s.put("fx", {**before, "rate": before["rate"] * 1.01})
    assert d.total_pnl() == pytest.approx(0, abs=0.01) and d.currency_pnl() == pytest.approx(250)
    # A peak saved by an older version counted the dollar rate. That part is taken off.
    s.run("DELETE FROM kv WHERE k='peak_trading_pnl'")
    s.put("peak_pnl", 250.0)
    assert d._peak() == pytest.approx(0, abs=0.01)
    s.put("fx", {**before, "rate": before["rate"] * 0.7})
    assert d._peak() == 250  # and a fall in the dollar doesn't raise it
    d._check_limits(MARKETS["IN"], "2027-01-05")
    assert d.currency_pnl() == pytest.approx(-7_500) and "drawdown" not in world.alerts()
    # A trading loss of that size does count, whatever the dollar did.
    s.put("peak_trading_pnl", d.settings.max_drawdown + 1)
    d._check_limits(MARKETS["IN"], "2027-01-05")
    assert "drawdown" in world.alerts() and not d.halted


def test_the_same_fall_still_halts_real_money(w):  # noqa: F811
    w.held()
    w.live.store.put("peak_trading_pnl", w.live.total_pnl() + w.live.settings.max_drawdown + 1)
    w.live._check_limits(MARKETS["IN"], "2027-01-05")
    assert w.live.halted.startswith("Drawdown of") and not w.live.is_on
