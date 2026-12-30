"""What the Dashboard reads, and its kill switch."""
import pytest
from fastapi.testclient import TestClient

from app import audit, legacy, main
from app.scanner import api as scanner_api
from app.stocks import api
from tests.test_live_orders import w, web  # noqa: F401
from tests.test_stocks_desk import world  # noqa: F401


@pytest.fixture
def client():
    return TestClient(main.app)


def desks(client):
    return {(d["id"], d["book"]): (d["on"], bool(d["halted"])) for d in client.get("/api/status").json()["desks"]}


def test_a_new_installation_trades_nothing(client):
    got = client.get("/api/status").json()
    assert not got["live_orders_enabled"] and got["live_markets"] == []
    assert not any(on for on, _ in desks(client).values())
    assert ("STOCKS", "LIVE") not in desks(client)


def test_the_kill_switch_halts_every_desk_and_a_restart_does_not_release_it(client, monkeypatch):
    api.desk().switch(True)
    scanner_api.scanner().switch(True)
    assert desks(client) == {("STOCKS", "PAPER"): (True, False), ("SCANNER", "PAPER"): (True, False)}
    assert client.post("/api/kill-switch").json()["halted"]
    for module, name in ((api, "_desk"), (api, "_live"), (scanner_api, "_scanner")):    # as after a restart
        monkeypatch.setattr(module, name, None)
    assert desks(client) == {("STOCKS", "PAPER"): (False, True), ("SCANNER", "PAPER"): (False, True)}
    assert api.live_desk().halted
    for path in ("/api/stocks/switch", "/api/scanner/switch"):
        assert client.post(path, json={"on": True}).status_code == 409      # clear the halt first
    assert "EMERGENCY_KILL_SWITCH" in [e["event_type"] for e in audit.list_events(100)]


def test_one_broken_desk_does_not_save_the_other_from_the_kill_switch(monkeypatch):
    def broken(*a):
        raise OSError("disk full")
    monkeypatch.setattr(api, "emergency_halt", broken)
    scanner_api.scanner().switch(True)
    TestClient(main.app, raise_server_exceptions=False).post("/api/kill-switch")
    assert scanner_api.scanner().halted


def test_the_real_book_is_listed_once_it_is_used(web, w):  # noqa: F811
    w.held()
    assert ("STOCKS", "LIVE") in desks(TestClient(main.app))


@pytest.mark.parametrize("method, path", [
    ("POST", "/api/bot"), ("POST", "/api/autonomy"), ("POST", "/api/orders/paper"), ("POST", "/api/orders/live"),
    ("POST", "/api/orders/upstox-sandbox"), ("POST", "/api/approval/session"), ("GET", "/api/candidates"),
    ("PATCH", "/api/strategy/config"), ("POST", "/api/backtest/run"), ("POST", "/api/kill-switch/reset")])
def test_the_old_engine_cannot_be_reached(client, method, path):
    assert client.request(method, path, json={}).status_code == 404


# ── past trades and what was considered ─────────────────────────────────────
OLD = {"symbol": "RELIANCE", "side": "BUY", "entry": 100.0, "stop_loss": 98.0, "target": 104.0, "quantity": 5, "rationale": "Range broke"}


@pytest.fixture
def old_engine():
    """The events that the removed Dashboard engine wrote."""
    legacy._read.cache_clear()
    order = {**OLD, "status": "OPEN", "actual_entry": 100.0, "actual_exit": None, "created_at": "2026-12-18T05:00:00+00:00"}
    audit.record_event("PAPER_ORDER_ACCEPTED", order, entity_id="sig-won")
    audit.record_event("PAPER_TRADE_CLOSED", {"before": order, "changes": {"actual_exit": 104.0, "net_pnl": 18.5, "status": "CLOSED", "exit_reason": "Target", "closed_at": "2026-12-18T07:00:00+00:00"}}, entity_id="sig-won")
    audit.record_event("PAPER_ORDER_ACCEPTED", {**order, "symbol": "SBIN"}, entity_id="sig-lost-on-restart")
    audit.record_event("TRADE_ORDER_REJECTED", {"signal": {**OLD, "symbol": "TCS"}, "reason": "Risk is above the approved limit"}, entity_id="sig-no")
    audit.record_event("TRADE_CANDIDATE_CREATED", {**OLD, "symbol": "INFY"}, entity_id="cand-1")
    audit.record_event("TRADE_CANDIDATE_DECISION", {"candidate": {**OLD, "symbol": "INFY"}, "decision": "REJECTED", "reason": "Too risky"}, entity_id="cand-1")
    audit.record_event("PAPER_TRADE_CLOSED", {"unexpected": 1}, entity_id="broken")
    yield
    legacy._read.cache_clear()


def test_the_old_engines_trades_are_still_in_the_history(client, old_engine):
    got = client.get("/api/history").json()
    assert (got["total"], got["won"]) == (2, 1)
    by = {t["symbol"]: t for t in got["trades"]}
    assert (by["RELIANCE"]["result"], by["RELIANCE"]["exit"], by["RELIANCE"]["reason"]) == (18.5, 104.0, "Target")
    assert by["SBIN"]["result"] is None and by["SBIN"]["closed_at"] is None and "restarted" in by["SBIN"]["reason"]
    assert client.get("/api/history?book=LIVE").json()["total"] == 0


def test_every_considered_trade_is_listed_with_its_reason(client, old_engine):
    got = client.get("/api/decisions/latest").json()
    assert {(r["symbol"], r["reason_label"], r["note"]) for r in got["rows"]} == {
        ("RELIANCE", "Traded", ""), ("SBIN", "Traded", ""), ("TCS", "Refused by a safety check", "Risk is above the approved limit"),
        ("INFY", "You declined it", "Too risky")}
    assert got["traded"] == 2
    assert {r["symbol"] for r in client.get("/api/decisions/latest?show=NOT_TRADED").json()["rows"]} == {"TCS", "INFY"}
    assert len(client.get("/api/decisions/latest?limit=1").json()["rows"]) == 1


def test_considered_trades_of_the_desk_say_why_even_when_it_is_off(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(api, "_desk", world.desk)
    legacy._read.cache_clear()
    world.go("2027-01-04T17:00:00+05:30")
    got = TestClient(main.app).get("/api/decisions/latest").json()
    assert got["rows"] and got["traded"] == 0
    assert all(r["reason_label"] and r["source"].startswith("Stocks, ") for r in got["rows"])
    assert "OFF" in {r["reason"] for r in got["rows"]}
