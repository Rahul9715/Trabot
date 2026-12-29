from datetime import datetime, timedelta, timezone

import pytest

from app import keeper, main
from app.state import state

OPEN = datetime(2026, 12, 29, 5, 0, tzinfo=timezone.utc)      # Tuesday 10:30 IST
CLOSED = datetime(2026, 12, 28, 19, 0, tzinfo=timezone.utc)   # Tuesday 00:30 IST


@pytest.fixture
def rig(monkeypatch):
    for name, value in {"connected": False, "last_feed_at": None, "bot_enabled": False, "kill_switch": True,
                        "intelligence_updated_at": None, "intelligence_status": "NOT_REFRESHED"}.items():
        monkeypatch.setattr(state, name, value)
    monkeypatch.setattr(keeper, "UPSTOX_ANALYTICS_TOKEN", "test-token")
    starts, refreshes, now = [], [], [OPEN]
    monkeypatch.setattr(keeper.feed, "start", starts.append)
    monkeypatch.setattr(keeper.feed, "keys", [])
    k = keeper.Keeper(lambda: refreshes.append(now[0]), clock=lambda: now[0])
    k.starts, k.refreshes, k.now = starts, refreshes, now
    return k


def seen(at, seconds_ago):
    state.connected, state.last_feed_at = True, (at - timedelta(seconds=seconds_ago)).isoformat()


@pytest.mark.parametrize("at,ago,expected", [
    (OPEN, 2, "LIVE"), (OPEN, 11, "WAITING"), (CLOSED, 2, "MARKET_CLOSED"), (CLOSED, 500, "MARKET_CLOSED")])
def test_a_closed_market_is_never_live_and_never_flickers(rig, at, ago, expected):
    seen(at, ago)
    assert keeper.feed_status(at)["state"] == expected


def test_disconnected_and_missing_token(rig, monkeypatch):
    assert keeper.feed_status(OPEN)["state"] == "DISCONNECTED"
    monkeypatch.setattr(keeper, "UPSTOX_ANALYTICS_TOKEN", "")
    assert keeper.feed_status(OPEN)["state"] == "NO_TOKEN"
    rig.keep_feed()
    assert rig.starts == []


@pytest.mark.parametrize("at,opens", [
    (CLOSED, "2026-12-29T03:45:00+00:00"), (OPEN, None),
    (datetime(2027, 1, 25, 12, 0, tzinfo=timezone.utc), "2027-01-27T03:45:00+00:00")])   # after the close, holiday next
def test_next_opening_time(rig, at, opens):
    assert keeper.feed_status(at)["opens_at"] == opens


def test_dates_outside_the_calendar_still_need_a_fresh_price(rig):
    later = datetime(2029, 1, 2, 5, 0, tzinfo=timezone.utc)
    seen(later, 2)
    assert keeper.feed_status(later) == {"state": "LIVE", "opens_at": None}


def test_feed_connects_by_itself_and_waits_between_attempts(rig):
    rig.keep_feed()
    rig.keep_feed()
    assert rig.starts == [keeper.INDEX_KEYS]
    rig.now[0] += timedelta(seconds=21)
    rig.keep_feed()
    assert len(rig.starts) == 2


def test_silent_feed_reconnects_only_while_the_market_is_open(rig):
    seen(OPEN, 61)
    rig.keep_feed()
    assert len(rig.starts) == 1
    rig.feed_tried, rig.now[0] = None, CLOSED
    seen(CLOSED, 5000)
    rig.keep_feed()
    assert len(rig.starts) == 1


def test_intelligence_refreshes_only_while_the_agent_is_on(rig):
    rig.keep_intelligence()
    assert rig.refreshes == []
    state.bot_enabled = True
    rig.keep_intelligence()
    rig.keep_intelligence()   # it did not succeed, so wait before trying again
    assert len(rig.refreshes) == 1
    state.intelligence_updated_at = OPEN.isoformat()
    rig.now[0] = OPEN + timedelta(minutes=14)
    rig.keep_intelligence()
    assert len(rig.refreshes) == 1
    rig.now[0] = OPEN + timedelta(minutes=16)
    rig.keep_intelligence()
    assert len(rig.refreshes) == 2


@pytest.mark.parametrize("hour,minute,every", [
    (2, 30, 3000), (3, 0, 900), (9, 0, 900), (11, 0, 3000), (13, 45, 900), (20, 0, 900), (22, 0, 3000)])   # UTC
def test_intelligence_is_faster_around_trading_hours(monkeypatch, hour, minute, every):
    at = datetime(2026, 12, 29, hour, minute, tzinfo=timezone.utc)
    monkeypatch.setattr(keeper.llm, "provider", lambda: None)
    assert keeper.refresh_seconds(at) == every
    assert keeper.refresh_seconds(at + timedelta(days=4)) == 3000   # Saturday
    monkeypatch.setattr(keeper.llm, "provider", lambda: "openai")
    assert keeper.refresh_seconds(at) == 3000


def test_the_keeper_never_starts_trading(rig):
    rig.keep_feed()
    rig.keep_intelligence()
    assert state.kill_switch and not state.bot_enabled


def test_old_price_on_connecting_after_hours_is_not_ready(rig, monkeypatch):
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(keeper, "market_open", lambda at: False)
    monkeypatch.setattr(state, "bot_enabled", True)
    monkeypatch.setattr(state, "kill_switch", False)
    monkeypatch.setattr(state, "daily_loss_lock", False)
    state.intelligence_updated_at = now.isoformat()
    seen(now, 0)
    got = main.readiness()
    assert got["feed_state"] == "MARKET_CLOSED" and not got["ready"]
    monkeypatch.setattr(keeper, "market_open", lambda at: True)
    assert main.readiness()["checks"]["market_feed_connected_and_fresh"]


def test_price_stream_rejects_an_untrusted_certificate(tmp_path):
    """The SDK alone would accept it."""
    import socket, ssl, subprocess, threading
    from types import SimpleNamespace
    from app.feed import check_certificates
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=localhost",
                    "-keyout", tmp_path / "k", "-out", tmp_path / "c"], check=True, capture_output=True)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(tmp_path / "c", tmp_path / "k")
    server = socket.create_server(("127.0.0.1", 0))

    def serve():
        conn = server.accept()[0]
        try:
            ctx.wrap_socket(conn, server_side=True).close()
        except OSError:
            conn.close()
    threading.Thread(target=serve, daemon=True).start()
    module, errors = SimpleNamespace(), []
    check_certificates(module)
    app = module.websocket.WebSocketApp(f"wss://127.0.0.1:{server.getsockname()[1]}",
                                        on_error=lambda ws, e: errors.append(e))
    app.run_forever(sslopt={"cert_reqs": ssl.CERT_NONE, "check_hostname": False}, http_no_proxy=["127.0.0.1"])
    server.close()
    assert isinstance(errors[0], ssl.SSLCertVerificationError)


def test_replaced_stream_cannot_change_the_status(monkeypatch):
    import upstox_client
    from app import feed as feed_module
    made = []

    class Fake:
        def __init__(self, *a): self.on_, self.closed = {}, False; made.append(self)
        def on(self, name, fn): self.on_[name] = fn
        def auto_reconnect(self, enable): self.auto = enable
        def connect(self): pass
        def disconnect(self): self.closed = True; raise RuntimeError("already closed")
    monkeypatch.setattr(upstox_client, "MarketDataStreamerV3", Fake)
    monkeypatch.setattr(feed_module, "UPSTOX_ANALYTICS_TOKEN", "test-token")
    monkeypatch.setattr(state, "connected", False)
    f = feed_module.UpstoxFeed()
    f.start(["A"])
    f.start(["A"])
    old, new = made
    assert old.closed and not new.auto and f.keys == ["A"]
    new.on_["open"]()
    old.on_["close"]()
    old.on_["error"]()
    assert state.connected
    f.stop()
    assert not state.connected
