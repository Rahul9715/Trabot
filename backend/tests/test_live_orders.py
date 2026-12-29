"""Real-money desk, against a pretend Upstox. Nothing here can reach a real broker (see backend/conftest.py)."""
import json
import stat
from datetime import timedelta

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.audit as audit
import app.main as main
from app.stocks import api, engine
from app.stocks.broker import BrokerRejected, BrokerSession, BrokerUnknown, LoginNeeded, UpstoxBroker, token_expiry
from app.stocks.data import DataError
from app.stocks.engine import DeskError
from app.stocks.live import SCHEMA, LiveDesk
from app.stocks.store import Store
from tests.test_stocks_desk import World, at

KEYS = {"AAA": "NSE_EQ|AAA", "BBB": "NSE_EQ|BBB"}


class FakeUpstox:
    """Answers the documented Upstox routes and keeps an order book."""

    def __init__(self):
        self.orders, self.sent, self.cancels = {}, [], []
        self.held, self.funds = {}, 1e6
        self.fill = 1.0            # share of each order that fills
        self.price = None          # fill price; default is the order's limit
        self.place_error = None    # (status code, body), or "timeout before" / "timeout after" it is placed
        self.down = False
        self.drop_tags = False
        self.gtts, self.gtt_changes, self.gtt_error = {}, [], None
        self.gtt_cancel_error = None

    def __call__(self, r: httpx.Request) -> httpx.Response:
        assert r.headers["authorization"] == "Bearer day-token"
        if self.down:
            raise httpx.ConnectError("down")
        path, us = r.url.path, "/us/" in r.url.path
        ok = lambda data: httpx.Response(200, json={"status": "success", "data": data})  # noqa: E731
        if "/order/gtt" in path:
            return self.gtt(r, path, ok)
        if path.endswith("/order/place"):
            body = json.loads(r.content)
            self.sent.append(body)
            if self.place_error == "timeout before":
                raise httpx.ReadTimeout("slow")
            if isinstance(self.place_error, tuple):
                return httpx.Response(self.place_error[0], json=self.place_error[1])
            oid = f"o{len(self.orders) + 1}"
            key = body.get("instrument_token") or body["instrument_key"]
            done = body["quantity"] * self.fill
            done = done if us else int(done)
            self.orders[oid] = {
                "order_id": oid, "tag": None if self.drop_tags else body["tag"], "quantity": body["quantity"],
                "filled_quantity": done, "average_price": (self.price or body.get("price")) if done else 0,
                "status": "complete" if self.fill == 1 else "open", "transaction_type": body["transaction_type"],
                "instrument_key" if us else "instrument_token": key, "status_message": ""}
            self.held[key] = self.held.get(key, 0) + (done if body["transaction_type"] == "BUY" else -done)
            if self.place_error == "timeout after":
                raise httpx.ReadTimeout("slow")
            return ok({"order_id": oid} if us else {"order_ids": [oid]})
        if path.endswith("/order/cancel"):
            o = self.orders[r.url.params["order_id"]]
            self.cancels.append(o["order_id"])
            o["status"] = "cancelled"
            return ok({"order_id": o["order_id"]})
        if path.endswith("/order/details"):
            o = self.orders.get(r.url.params["order_id"])
            return ok(o) if o else httpx.Response(404, json={"errors": [{"message": "Order not found"}]})
        if path.endswith("/order/retrieve-all"):
            return ok(list(self.orders.values()))
        if path.endswith("/holdings") or path.endswith("/long-term-holdings"):
            return ok([{"instrument_key" if us else "instrument_token": k, "quantity": q, "t1_quantity": 0}
                       for k, q in self.held.items()])
        if path.endswith("/short-term-positions"):
            return ok([])
        if path.endswith("/us/funds"):
            return ok({"available_to_trade": self.funds})
        if path.endswith("/get-funds-and-margin"):
            return ok({"available_to_trade": {"cash_available_to_trade": {"total": self.funds}}})
        if path.endswith("/historical-trades"):
            return ok(self.history)
        raise AssertionError(f"Unexpected request {r.method} {r.url}")

    history = ()

    def gtt(self, r, path, ok):
        """Orders that Upstox holds. A purchase inside one is also written to self.sent, like any other order."""
        if r.method == "GET":
            want = r.url.params.get("gtt_order_id")
            return ok([g for g in self.gtts.values() if want in (None, g["gtt_order_id"])])
        body = json.loads(r.content)
        if path.endswith("/cancel"):
            if self.gtt_cancel_error:
                return httpx.Response(400, json={"errors": [{"message": self.gtt_cancel_error}]})
            self.gtt_changes.append(("cancel", body["gtt_order_id"]))
            self.gtts.pop(body["gtt_order_id"], None)
            return ok({"gtt_order_ids": [body["gtt_order_id"]]})
        if path.endswith("/modify"):
            g = self.gtts[body["gtt_order_id"]]
            assert body["quantity"] == g["quantity"] and [x["strategy"] for x in body["rules"]] == [x["strategy"] for x in g["rules"]]
            self.gtt_changes.append(("modify", body))
            for old, new in zip(g["rules"], body["rules"]):
                old.update(new)
            return ok({"gtt_order_ids": [g["gtt_order_id"]]})
        entry = body["rules"][0]
        assert entry["strategy"] == "ENTRY" and body["product"] == "D" and body["type"] == ("MULTIPLE" if len(body["rules"]) > 1 else "SINGLE")
        buy, error = body["transaction_type"] == "BUY", self.place_error if body["transaction_type"] == "BUY" else self.gtt_error
        if buy:
            self.sent.append({**body, "order_type": "LIMIT", "price": entry["trigger_price"]})
        else:
            self.gtt_changes.append(("place", body))
        if error == "timeout before":
            raise httpx.ReadTimeout("slow")
        if isinstance(error, tuple):
            return httpx.Response(error[0], json=error[1])
        gid, oid = f"GTT-{len(self.sent) + len(self.gtt_changes)}", None
        if buy:
            oid = f"o{len(self.orders) + 1}"
            done = int(body["quantity"] * self.fill)
            self.orders[oid] = {"order_id": oid, "tag": None, "quantity": body["quantity"], "filled_quantity": done,
                                "average_price": (self.price or entry["trigger_price"]) if done else 0,
                                "status": "complete" if self.fill == 1 else "open", "transaction_type": "BUY",
                                "instrument_token": body["instrument_token"], "status_message": ""}
            self.held[body["instrument_token"]] = self.held.get(body["instrument_token"], 0) + done
        if not self.hide_gtts:
            self.gtts[gid] = {"gtt_order_id": gid, "quantity": body["quantity"], "instrument_token": body["instrument_token"], "rules": [
                {**x, "transaction_type": "BUY" if buy and x["strategy"] == "ENTRY" else "SELL", "message": "",
                 "status": "COMPLETED" if x["trigger_type"] == "IMMEDIATE" and x["strategy"] == "ENTRY" else "SCHEDULED",
                 "order_id": oid if x["strategy"] == "ENTRY" else None} for x in body["rules"]]}
        if error == "timeout after":
            raise httpx.ReadTimeout("slow")
        return ok({"gtt_order_ids": [gid]})

    hide_gtts = False

    def trigger(self, strategy, price, filled=1.0, status="complete"):
        """The exchange price reaches a stop or target, and Upstox sends the sale."""
        [g] = self.gtts.values()
        leg = next(x for x in g["rules"] if x["strategy"] == strategy)
        oid, done = f"s{len(self.orders) + 1}", int(g["quantity"] * filled)
        self.orders[oid] = {"order_id": oid, "tag": None, "quantity": g["quantity"], "filled_quantity": done,
                            "average_price": price if done else 0, "status": status, "transaction_type": "SELL",
                            "instrument_token": g["instrument_token"], "status_message": ""}
        self.held[g["instrument_token"]] -= done
        leg.update(order_id=oid, status="TRIGGERED")
        return oid


class LiveWorld(World):
    allowed = True
    max_order, max_buys = 30000, 5

    def __init__(self, folder):
        self.folder, self.upstox = folder, FakeUpstox()
        super().__init__(folder / "paper.db")
        self.paper = self.desk
        self.data["IN"].keys = lambda: KEYS
        self.data["IN"].tick = lambda s: 0.05
        self.paper.update_settings({"IN": {"max_positions": 1}})
        self.open_live()
        self.live.broker.session.save("day-token")

    def open_live(self):
        clock = lambda: self.now  # noqa: E731
        broker = UpstoxBroker(BrokerSession(self.folder / "login.json", clock), httpx.MockTransport(self.upstox))
        self.live = self.desk = LiveDesk(Store(self.folder / "live.db", SCHEMA), self.paper, broker,
                                         self.allowed, self.max_order, self.max_buys, clock=clock)
        return self.live

    def relogin(self):
        self.live.broker.session.save("day-token")

    def ready(self):
        """Real money on, one approved AAA trade, and the clock inside the entry window."""
        self.live.go_live("IN")
        self.go("2027-01-04T17:00:00+05:30")
        order = next(o for o in self.orders() if o["symbol"] == "AAA")
        self.live.decide(order["id"], True)
        self.data["IN"].prices = {"AAA": self.data["IN"].bars["AAA"][-1].close}
        self.now = at("2027-01-05T09:21:00+05:30")
        self.relogin()

    def held(self):
        self.ready()
        self.go("2027-01-05T09:21:00+05:30")
        self.go("2027-01-05T09:21:15+05:30")
        assert self.position(), (self.orders(), self.broker_rows(), self.alerts())
        return self.position()

    def broker_rows(self):
        return self.live.store.all("SELECT * FROM broker_orders ORDER BY created_at")

    def crash_to_stop(self, when="2027-01-05T11:00:00+05:30"):
        price = self.position()["stop"] - 1
        self.data["IN"].prices["AAA"] = self.upstox.price = round(price, 2)
        # Upstox gets 30 seconds to act on its own stop. Here it doesn't, so Trabot takes over.
        self.now = at(when) - timedelta(seconds=45)
        self.live.cycle("IN")
        self.go(when)


@pytest.fixture
def w(tmp_path):
    return LiveWorld(tmp_path)


# ── the switch ──────────────────────────────────────────────────────────────

def test_paper_is_the_default_and_never_calls_the_broker(w):
    w.paper.update_settings({"mode": "AUTO"})
    w.paper.switch(True)
    w.desk = w.paper
    w.go("2027-01-04T17:00:00+05:30")
    w.data["IN"].prices = {"AAA": w.data["IN"].bars["AAA"][-1].close}
    w.go("2027-01-05T09:21:00+05:30")
    w.live.cycle("IN")
    assert w.position() and not w.live.active and w.upstox.sent == []


def test_going_live_needs_the_server_setting_a_login_and_no_halt(w):
    w.live.allowed = False
    with pytest.raises(DeskError, match="LIVE_TRADING_ENABLED"):
        w.live.go_live("IN")
    w.live.allowed = True
    w.live.broker.session.clear()
    with pytest.raises(DeskError, match="Log in"):
        w.live.go_live("IN")
    w.relogin()
    w.live.halt("test")
    with pytest.raises(DeskError, match="halt"):
        w.live.go_live("IN")
    assert not w.live.active


def test_going_live_copies_limits_and_starts_in_approval_mode(w):
    w.paper.update_settings({"mode": "AUTO", "IN": {"risk_per_trade": 450}})
    w.paper.switch(True)
    w.live.go_live("IN")
    assert w.live.enters("IN") and not w.live.enters("US")
    assert w.paper.enters("US") and not w.paper.enters("IN")
    assert w.live.settings.mode == "SEMI" and w.live.settings.IN.risk_per_trade == 450


def test_going_live_fails_if_the_account_is_not_ready(w):
    w.upstox.down = True
    with pytest.raises(DeskError, match="isn't ready"):
        w.live.go_live("IN")
    assert not w.live.active


def test_the_desk_cannot_be_turned_on_around_the_switch(w):
    with pytest.raises(DeskError, match="real money"):
        w.live.switch(True)
    w.live.store.put("on", True)
    assert not w.live.is_on


def test_real_money_survives_a_restart_but_not_the_server_setting(w):
    w.ready()
    assert w.open_live().is_on
    w.allowed = False
    assert not w.open_live().active
    w.go("2027-01-05T09:22:00+05:30")
    assert w.upstox.sent == []


# ── one switch for each market ──────────────────────────────────────────────

def test_one_market_can_be_real_while_the_other_stays_on_paper(w):
    w.paper.update_settings({"mode": "AUTO"})
    w.paper.switch(True)
    w.live.go_live("IN")
    w.now = at("2027-01-04T16:45:00-05:00")  # both markets have closed
    w.relogin()
    for desk in (w.paper, w.live):
        for code in ("IN", "US"):
            desk.cycle(code)
    markets = lambda d: {o["market"] for o in d.store.all("SELECT market FROM orders")}  # noqa: E731
    assert markets(w.paper) == {"US"} and markets(w.live) == {"IN"}
    w.data["US"].prices = {"XYZ": w.data["US"].bars["XYZ"][-1].close}
    w.now = at("2027-01-05T09:37:00-05:00")
    w.relogin()
    for desk in (w.paper, w.live):
        desk.cycle("US")
    assert w.paper.store.one("SELECT market FROM positions")["market"] == "US" and w.upstox.sent == []


def test_switching_a_market_cancels_its_waiting_paper_trades_only(w):
    w.paper.switch(True)
    w.now = at("2027-01-04T16:45:00-05:00")
    w.relogin()
    for code in ("IN", "US"):
        w.paper.cycle(code)
    w.live.go_live("IN")
    status = {o["market"]: o["status"] for o in w.paper.store.all("SELECT market, status FROM orders")}
    assert status == {"IN": "CANCELLED", "US": "PROPOSED"}
    waiting = w.paper.store.one("SELECT id FROM orders WHERE market='IN'")
    with pytest.raises(DeskError):
        w.paper.decide(waiting["id"], True)


def test_leaving_real_money_in_one_market_keeps_the_other(w):
    w.live.go_live("US")
    w.ready()
    w.upstox.fill = 0
    w.go("2027-01-05T09:21:00+05:30")
    w.live.go_paper("US")
    assert w.live.enters("IN") and not w.live.enters("US") and w.upstox.cancels == []
    w.live.go_paper("IN")
    assert w.upstox.cancels == ["o1"] and not w.live.active and not w.live.is_on
    w.live.go_live("US")
    assert w.live.enters("US") and not w.live.enters("IN")


def test_adding_a_market_copies_its_limits_and_leaves_the_other_ones_alone(w):
    w.live.go_live("IN")
    w.live.update_settings({"mode": "AUTO", "IN": {"risk_per_trade": 300}})
    w.paper.update_settings({"IN": {"risk_per_trade": 700}, "US": {"risk_per_trade": 800}})
    assert w.live.store.funded("US") == (0, 0)
    w.live.go_live("US")
    s = w.live.settings
    assert s.mode == "SEMI" and s.IN.risk_per_trade == 300 and s.US.risk_per_trade == 800
    w.live.go_paper("US")
    w.live.update_settings({"US": {"risk_per_trade": 600}})
    w.live.go_live("US")
    assert w.live.settings.US.risk_per_trade == 600  # only the first switch copies


def test_adding_a_market_does_not_restart_one_that_was_turned_off(w):
    w.live.go_live("IN")
    w.live.switch(False)
    with pytest.raises(DeskError, match="turned off"):
        w.live.go_live("US")
    assert not w.live.live_in("US") and not w.live.is_on


def test_the_us_switch_does_not_need_india_to_be_ready_and_the_reverse(w, monkeypatch):
    monkeypatch.setattr(w.data["US"], "configured", lambda: "Set the US keys")
    w.live.go_live("IN")
    with pytest.raises(DeskError, match="US keys"):
        w.live.go_live("US")


# ── buying ──────────────────────────────────────────────────────────────────

def test_an_unapproved_trade_is_not_sent(w):
    w.live.go_live("IN")
    w.go("2027-01-04T17:00:00+05:30")
    w.data["IN"].prices = {"AAA": w.data["IN"].bars["AAA"][-1].close}
    w.relogin()
    w.go("2027-01-05T09:21:00+05:30")
    assert w.orders(status="PROPOSED") and w.upstox.sent == []


def test_buy_sends_one_limit_order_and_books_the_real_fill(w):
    w.upstox.price = 260.0
    p = w.held()
    [sent] = w.upstox.sent
    order = w.orders(symbol="AAA")[0]
    assert sent["order_type"] == "LIMIT" and sent["product"] == "D" and sent["transaction_type"] == "BUY"
    assert sent["price"] <= order["limit_price"] and round(sent["price"] / 0.05, 6) % 1 == 0
    assert p["entry"] == 260.0 and p["qty"] == sent["quantity"] and order["status"] == "FILLED"
    assert w.live.store.reconcile() == [] and audit.verify_chain()["valid"]
    kinds = [e["event_type"] for e in audit.list_events(50)]
    assert kinds.index("STOCKS_LIVE_BUY") < kinds.index("STOCKS_LIVE_ORDER_SENDING")  # newest first
    w.go("2027-01-05T09:22:00+05:30")
    assert len(w.upstox.sent) == 1


def test_a_lost_answer_is_looked_up_and_never_resent(w):
    w.ready()
    w.upstox.place_error = "timeout after"
    w.go("2027-01-05T09:21:00+05:30")
    assert w.broker_rows()[0]["status"] == "SENDING" and w.position() is None
    w.go("2027-01-05T09:21:15+05:30")
    assert w.position() and len(w.upstox.sent) == 1


def test_a_crash_while_sending_recovers_after_restart(w, monkeypatch):
    w.ready()
    real = w.live.broker.place_gtt

    def crash(*a):
        real(*a)
        raise KeyboardInterrupt
    monkeypatch.setattr(w.live.broker, "place_gtt", crash)
    with pytest.raises(KeyboardInterrupt):
        w.go("2027-01-05T09:21:00+05:30")
    w.open_live()
    w.go("2027-01-05T09:21:30+05:30")
    assert w.position() and len(w.upstox.sent) == 1


def test_an_order_that_never_arrived_is_dropped_after_a_wait(w):
    w.ready()
    w.upstox.place_error = "timeout before"
    w.go("2027-01-05T09:21:00+05:30")
    w.go("2027-01-05T09:22:00+05:30")
    assert w.broker_rows()[0]["status"] == "SENDING"
    w.go("2027-01-05T09:23:30+05:30")
    assert w.broker_rows()[0]["status"] == "FAILED" and len(w.upstox.sent) == 1
    assert w.orders(symbol="AAA")[0]["status"] == "REJECTED"


def test_an_untagged_lookalike_halts_until_the_user_answers(w):
    w.ready()
    w.upstox.place_error, w.upstox.hide_gtts = "timeout after", True
    w.go("2027-01-05T09:21:00+05:30")
    w.go("2027-01-05T09:25:00+05:30")
    row = w.broker_rows()[0]
    assert row["status"] == "SENDING" and "unknown" in w.live.halted
    with pytest.raises(DeskError):
        w.live.resolve_order(row["id"], row["qty"] + 1, 260)
    w.live.resolve_order(row["id"], row["qty"], 260)
    assert w.position()["qty"] == row["qty"] and w.live.store.reconcile() == []
    assert not any(a.startswith("stuck") for a in w.alerts())


def test_a_refused_order_shows_the_reason_and_is_not_repeated(w):
    w.ready()
    w.upstox.place_error = (400, {"status": "error", "errors": [
        {"errorCode": "X1", "message": "Order from an unregistered IP"}]})
    for second in ("00", "15", "30"):
        w.go(f"2027-01-05T09:21:{second}+05:30")
    assert len(w.upstox.sent) == 1 and w.position() is None
    assert "unregistered IP" in w.orders(symbol="AAA")[0]["note"]


def test_a_part_fill_is_kept_and_the_rest_cancelled(w):
    w.ready()
    w.upstox.fill = 0.5
    w.go("2027-01-05T09:21:00+05:30")
    w.go("2027-01-05T09:22:00+05:30")
    assert w.position() is None and not w.upstox.cancels
    w.go("2027-01-05T09:23:00+05:30")
    w.go("2027-01-05T09:23:15+05:30")
    sent = w.upstox.sent[0]["quantity"]
    assert w.upstox.cancels == ["o1"] and w.position()["qty"] == int(sent * 0.5)
    assert "Part filled" in w.orders(symbol="AAA")[0]["note"] and w.live.store.reconcile() == []


@pytest.mark.parametrize("change", ["halt", "off", "paper"])
def test_stopping_cancels_a_working_buy_at_once(w, change):
    w.ready()
    w.upstox.fill = 0
    w.go("2027-01-05T09:21:00+05:30")
    {"halt": lambda: w.live.halt("test"), "off": lambda: w.live.switch(False), "paper": w.live.go_paper}[change]()
    assert w.upstox.cancels == ["o1"]
    w.go("2027-01-05T09:21:15+05:30")
    assert w.broker_rows()[0]["status"] == "FAILED" and w.position() is None


def test_halt_while_the_order_is_being_sent(w, monkeypatch):
    w.ready()
    w.upstox.fill = 0
    real = w.live.broker.place_gtt

    def halt_then_place(*a):
        w.live.halt("Emergency")
        return real(*a)
    monkeypatch.setattr(w.live.broker, "place_gtt", halt_then_place)
    w.go("2027-01-05T09:21:00+05:30")
    assert w.upstox.cancels == ["o1"]


def test_halt_before_sending_sends_nothing(w, monkeypatch):
    w.ready()
    real = engine.record_event

    def halt_first(kind, *a, **k):
        if kind == "STOCKS_LIVE_ORDER_SENDING":
            w.live.halt("Emergency")
        return real(kind, *a, **k)
    monkeypatch.setattr(engine, "record_event", halt_first)
    w.go("2027-01-05T09:21:00+05:30")
    assert w.upstox.sent == [] and w.broker_rows() == []


def test_no_buy_without_audit_funds_login_or_room_under_the_server_limits(w, monkeypatch):
    w.ready()

    def broken(*a, **k):
        raise OSError("disk full")
    with monkeypatch.context() as m:
        m.setattr(engine, "record_event", broken)
        w.go("2027-01-05T09:21:00+05:30")
    w.upstox.funds = 100
    w.go("2027-01-05T09:21:15+05:30")
    assert "Upstox has 100.00 INR" in w.orders(symbol="AAA")[0]["note"]
    w.upstox.funds = 1e6
    w.live.broker.session.clear()
    w.go("2027-01-05T09:21:30+05:30")
    assert "login" in w.alerts()
    w.relogin()
    w.live.max_order_inr = 1000
    monkeypatch.setattr(LiveDesk, "_most_value", engine.Desk._most_value)  # sizing normally keeps to this limit already
    w.go("2027-01-05T09:21:45+05:30")
    assert w.upstox.sent == [] and "server's limit" in w.orders(symbol="AAA")[0]["note"]


def test_server_limit_on_the_number_of_buys(w):
    w.ready()
    w.live.max_buys_per_day = 0
    w.go("2027-01-05T09:21:00+05:30")
    assert w.upstox.sent == [] and "Server limit" in w.orders(symbol="AAA")[0]["note"]


# ── selling ─────────────────────────────────────────────────────────────────

def test_stop_sends_one_market_sale_and_books_the_real_price(w):
    p = w.held()
    w.crash_to_stop()
    sale = w.upstox.sent[-1]
    assert sale["transaction_type"] == "SELL" and sale["order_type"] == "MARKET" and sale["quantity"] == p["qty"]
    assert w.position()  # still held until Upstox confirms
    w.go("2027-01-05T11:00:15+05:30")
    t = w.live.store.one("SELECT * FROM trades")
    assert w.position() is None and t["exit"] == w.upstox.price and len(w.upstox.sent) == 2
    assert w.live.store.reconcile() == []


@pytest.mark.parametrize("change", ["halt", "off", "paper"])
def test_stops_keep_working_after_halt_off_or_back_to_paper(w, change):
    w.held()
    {"halt": lambda: w.live.halt("test"), "off": lambda: w.live.switch(False), "paper": w.live.go_paper}[change]()
    w.crash_to_stop()
    w.go("2027-01-05T11:00:15+05:30")
    assert w.position() is None


def test_stop_works_even_if_the_audit_ledger_is_down(w, monkeypatch):
    w.held()

    def broken(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(engine, "record_event", broken)
    w.crash_to_stop()
    w.go("2027-01-05T11:00:15+05:30")
    assert w.position() is None and "audit" in w.alerts()


def test_part_filled_sale_sells_the_rest_even_if_the_price_recovers(w):
    p = w.held()
    w.upstox.fill = 0.5
    w.crash_to_stop()
    w.go("2027-01-05T11:01:45+05:30")   # cancelled after 90 seconds
    w.data["IN"].prices["AAA"] = p["entry"]
    w.upstox.fill = 1.0
    w.go("2027-01-05T11:02:00+05:30")   # part fill booked, rest sent
    w.go("2027-01-05T11:02:15+05:30")
    trades = w.live.store.all("SELECT * FROM trades")
    assert w.position() is None and sum(t["qty"] for t in trades) == p["qty"] and len(trades) == 2
    assert w.live.store.reconcile() == []


def test_refused_sale_keeps_the_position_warns_and_retries_later(w):
    w.held()
    w.upstox.place_error = (400, {"errors": [{"message": "EDIS is not validated"}]})
    w.crash_to_stop()
    w.go("2027-01-05T11:01:00+05:30")
    assert len(w.upstox.sent) == 2 and w.position()
    message = w.live.store.one("SELECT message FROM alerts WHERE code='sell:AAA'")["message"]
    assert "NOT sold" in message and "DDPI" in message
    w.upstox.place_error = None
    w.go("2027-01-05T11:06:00+05:30")
    w.go("2027-01-05T11:06:15+05:30")
    assert w.position() is None and "sell:AAA" not in w.alerts()


def test_shares_sold_outside_trabot_halt_the_desk_and_can_be_recorded(w):
    p = w.held()
    w.live.store.run("UPDATE positions SET opened_at=?", (w.now - timedelta(hours=1)).isoformat())
    w.upstox.held = {}
    w.crash_to_stop()
    assert len(w.upstox.sent) == 1 and "doesn't match" in w.live.halted and "shares:AAA" in w.alerts()
    w.live.record_outside_sale("IN", "AAA", p["qty"], 250)
    assert w.position() is None and "shares:AAA" not in w.alerts() and w.live.store.reconcile() == []


def test_holding_extra_shares_of_your_own_is_fine(w):
    p = w.held()
    w.upstox.held["NSE_EQ|AAA"] += 100
    w.crash_to_stop()
    assert w.upstox.sent[-1]["quantity"] == p["qty"]


def test_no_login_with_a_real_position_is_an_error(w):
    w.held()
    w.now = at("2027-01-06T10:00:00+05:30")  # the login ended at 3:30 AM
    w.live.cycle("IN")
    a = w.live.store.one("SELECT * FROM alerts WHERE code='login'")
    assert a["level"] == "ERROR" and "can't sell" in a["message"]


def test_nothing_is_sent_just_before_the_close(w):
    w.held()
    w.crash_to_stop("2027-01-05T15:29:00+05:30")
    assert len(w.upstox.sent) == 1 and "sell:AAA" in w.alerts()


def test_an_order_left_from_yesterday_needs_the_user(w):
    w.held()
    w.upstox.fill = 0
    w.crash_to_stop()
    w.upstox.orders.clear()  # Upstox clears India orders after the session
    w.now = at("2027-01-06T09:20:00+05:30")
    w.relogin()
    w.live.cycle("IN")
    row = w.broker_rows()[-1]
    assert w.live.halted and f"stuck:{row['id']}" in w.alerts() and len(w.upstox.sent) == 2
    w.live.resolve_order(row["id"], 0, 0)
    assert w.position() and w.broker_rows()[-1]["status"] == "FAILED"


def test_us_orders_use_dollars_fractions_and_the_us_route(w):
    w.live.go_live("US")
    w.now = at("2027-01-04T16:45:00-05:00")
    w.relogin()
    w.live.cycle("US")
    order = w.orders(market="US")[0]
    w.live.decide(order["id"], True)
    w.data["US"].prices = {"XYZ": w.data["US"].bars["XYZ"][-1].close}
    w.now = at("2027-01-05T09:37:00-05:00")
    w.relogin()
    w.live.cycle("US")
    w.live.cycle("US")
    [sent] = w.upstox.sent
    assert sent["instrument_key"] == "US_EQ|XYZ" and sent["quantity"] != int(sent["quantity"])
    assert sent["price"] == round(sent["price"], 2) and w.position("XYZ")


# ── broker adapter ──────────────────────────────────────────────────────────

def _broker(tmp_path, handler):
    s = BrokerSession(tmp_path / "login.json")
    s.save("day-token")
    return UpstoxBroker(s, httpx.MockTransport(handler))


def test_login_file_is_private_and_ends_at_half_past_three(tmp_path):
    now = [at("2027-01-05T09:00:00+05:30")]
    s = BrokerSession(tmp_path / "login.json", lambda: now[0])
    assert s.save("tok") == at("2027-01-06T03:30:00+05:30")
    assert stat.S_IMODE((tmp_path / "login.json").stat().st_mode) == 0o600
    assert s.token() == "tok"
    now[0] = at("2027-01-06T03:30:00+05:30")
    with pytest.raises(LoginNeeded):
        s.token()
    assert token_expiry(at("2027-01-06T02:00:00+05:30")) == at("2027-01-06T03:30:00+05:30")


@pytest.mark.parametrize("code,body,error", [
    (400, {"errors": [{"errorCode": "E", "message": "no"}]}, BrokerRejected),
    (429, None, BrokerRejected), (401, {}, LoginNeeded), (500, {}, BrokerUnknown), (502, None, BrokerUnknown),
    (408, {}, BrokerUnknown), (302, {}, BrokerUnknown), (200, {"status": "error"}, BrokerUnknown),
    (200, {"status": "success", "data": {"order_ids": []}}, BrokerUnknown)])
def test_only_a_clear_refusal_counts_as_not_placed(tmp_path, code, body, error):
    b = _broker(tmp_path, lambda r: httpx.Response(code, json=body) if body is not None else httpx.Response(code))
    with pytest.raises(DataError) as e:
        b.place("IN", "k", "BUY", 1, 10.0, "t")
    assert type(e.value) is error
    assert (b.session.expires is None) == (code == 401)


def test_unknown_statuses_count_as_still_open(tmp_path):
    row = {"order_id": "1", "status": "something new", "filled_quantity": 0}
    b = _broker(tmp_path, lambda r: httpx.Response(200, json={"status": "success", "data": row}))
    assert not b.order("IN", "1").done
    with pytest.raises(BrokerUnknown):
        b.order("IN", "2")


def test_india_order_book_may_be_a_bare_list(tmp_path):
    b = _broker(tmp_path, lambda r: httpx.Response(200, json=[{"order_id": "9", "tag": "t", "status": "open"}]))
    assert b.find("IN", "k", "BUY", 1, "t")[0].broker_id == "9"


# ── API ─────────────────────────────────────────────────────────────────────

GUARDED = [("post", "/live/on"), ("post", "/live/switch-on"), ("patch", "/live/settings"),
           ("post", "/live/stops-off"), ("post", "/live/halt/clear"), ("post", "/live/orders/x/outcome"), ("post", "/live/positions/IN/AAA/sold"),
           ("post", "/live/positions/IN/AAA/split")]


@pytest.fixture
def web(w, monkeypatch):
    monkeypatch.setattr(api, "_desk", w.paper)
    monkeypatch.setattr(api, "_live", w.live)
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app)


def test_real_money_routes_need_the_authenticator(web, w):
    def refuse():
        raise main.HTTPException(403, "Enter your code")
    web.app.dependency_overrides[api.require_recent_mfa] = refuse
    for method, path in GUARDED:
        assert getattr(web, method)("/api/stocks" + path, json={}).status_code == 403, path
    # Every /live route is on the list above, except the way back to paper and to approval mode.
    live = {(next(iter(r.methods)).lower(), r.path) for r in api.router.routes if "/live/" in r.path}
    assert len(live) == len(GUARDED) + 2
    assert web.post("/api/stocks/live/off").status_code == 200
    assert web.post("/api/stocks/live/ask-first").status_code == 200


def test_the_paper_split_route_cannot_change_a_real_position(web, w):
    p = w.held()
    w.live.store.run("UPDATE positions SET frozen='test'")
    assert web.post("/api/stocks/positions/IN/AAA/split?book=LIVE", json={"ratio": 50}).status_code == 409
    assert w.position()["qty"] == p["qty"] and w.position()["stop"] == p["stop"]
    web.app.dependency_overrides[api.require_recent_mfa] = lambda: None
    assert web.post("/api/stocks/live/positions/IN/AAA/split", json={"ratio": 2}).status_code == 200
    assert w.position()["qty"] == 2 * p["qty"]


def test_health_shows_whichever_engine_is_further_behind(web, w):
    assert api.heartbeat_ages() == {"IN": None, "US": None}
    w.paper.cycle("IN")
    w.live.cycle("IN")
    w.now += timedelta(seconds=300)
    w.paper.cycle("IN")
    assert api.heartbeat_ages()["IN"] == 300
    w.live.cycle("IN")
    assert api.heartbeat_ages()["IN"] == 0


def test_switching_through_the_api(web, w):
    web.app.dependency_overrides[api.require_recent_mfa] = lambda: None
    assert web.get("/api/stocks/overview").json()["mode"] == "PAPER"
    assert web.post("/api/stocks/live/on", json={"market": "IN", "confirm": "yes"}).status_code == 422
    assert web.post("/api/stocks/live/on", json={"market": "IN", "confirm": "REAL MONEY"}).status_code == 200
    o = web.get("/api/stocks/overview").json()
    assert o["live"]["markets"]["IN"]["active"] and not o["live"]["markets"]["US"]["active"]
    assert o["mode"] == "LIVE" and o["on"] and "day-token" not in json.dumps(o)
    assert web.get("/api/stocks/overview?book=PAPER").json()["mode"] == "PAPER"
    assert web.post("/api/stocks/switch", json={"on": True}).status_code == 403
    web.patch("/api/stocks/settings", json={"IN": {"risk_per_trade": 400}})
    assert w.live.settings.IN.risk_per_trade == 500  # the unguarded route only reaches paper
    assert web.patch("/api/stocks/live/settings", content='{"max_drawdown": Infinity}').status_code == 422
    assert web.post("/api/stocks/live/off").json() == {"live_markets": []}
    assert web.get("/api/stocks/overview").json()["mode"] == "PAPER"


def test_kill_switch_halts_both_books_and_cancels_real_buys(web, w):
    w.ready()
    w.upstox.fill = 0
    w.go("2027-01-05T09:21:00+05:30")
    assert TestClient(main.app).post("/api/kill-switch", json={}).status_code == 200
    assert w.live.halted and w.paper.halted and w.upstox.cancels == ["o1"]


def test_upstox_login_saves_the_token_without_showing_it(web, w, monkeypatch):
    async def exchange(code):
        return {"access_token": "secret-token", "user_id": "AB1234"}
    monkeypatch.setattr(main.upstox, "exchange_code", exchange)
    monkeypatch.setattr("app.upstox.UPSTOX_CLIENT_ID", "client")
    c = TestClient(main.app)
    state = c.get("/api/broker/upstox/login").json()["state"]
    page = c.get(f"/api/broker/upstox/callback?code=abc&state={state}")
    assert page.status_code == 200 and "secret-token" not in page.text and "AB1234" not in page.text
    assert w.live.broker.session.token() == "secret-token"
    assert c.get(f"/api/broker/upstox/callback?code=abc&state={state}").status_code == 400


def test_parallel_cycles_and_approvals_send_one_order(w):
    from concurrent.futures import ThreadPoolExecutor
    w.live.go_live("IN")
    w.go("2027-01-04T17:00:00+05:30")
    w.data["IN"].prices = {s: w.data["IN"].bars[s][-1].close for s in ("AAA", "BBB")}
    w.now = at("2027-01-05T09:21:00+05:30")
    w.relogin()

    def approve_and_run(order_id):
        try:
            w.live.decide(order_id, True)
        except DeskError:
            pass  # already approved by another thread
        w.live.cycle("IN")
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(approve_and_run, [o["id"] for o in w.orders()] * 4))
    assert len(w.upstox.sent) == 1  # the limit is one position
    assert len(w.live.store.all("SELECT * FROM positions")) <= 1
