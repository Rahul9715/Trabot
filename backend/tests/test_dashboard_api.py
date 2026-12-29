"""What the Dashboard reads, and its kill switch."""
import pytest
from fastapi.testclient import TestClient

from app import audit, main
from app.scanner import api as scanner_api
from app.stocks import api
from tests.test_live_orders import w, web  # noqa: F401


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
