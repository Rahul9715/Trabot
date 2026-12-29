"""The intraday engine's switches, day roll, feed, research and broker calls, with a pretend network."""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
import upstox_client
from fastapi.testclient import TestClient

from app import feed as feed_module
from app import llm, main, searxng, state as state_module, strategy, upstox
from tests.test_hardening import order


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


@pytest.fixture
def engine(monkeypatch):
    """A new engine for each test, as after a restart, in every module that holds it."""
    old, fresh = main.state, state_module.RuntimeState()
    for name, module in list(sys.modules.items()):
        if name.startswith("app") and getattr(module, "state", None) is old:
            monkeypatch.setattr(module, "state", fresh)
    return fresh


@pytest.fixture
def client(engine):
    return TestClient(main.app)


@pytest.fixture
def ready(engine, monkeypatch):
    monkeypatch.setattr(main, "readiness", lambda: {"ready": True})
    engine.bot_enabled, engine.kill_switch = True, False


def approve(client, engine, **limits):
    engine.bot_enabled, engine.kill_switch = True, False
    engine.ticks["K"] = {"ltp": 100.0, "received_at": now()}
    body = {"symbols": ["T"], "max_risk_per_trade": 100, "max_daily_loss": 1000, "max_trades": 50, **limits}
    assert client.post("/api/approval/session", json=body).status_code == 200


def events() -> list[str]:
    return [e["event_type"] for e in main.list_events(100)]


# ── after a restart, and on a new day ───────────────────────────────────────
def test_starts_stopped_with_the_kill_switch_on(engine):
    assert engine.kill_switch and not engine.bot_enabled and not engine.autonomous_mode
    assert engine.approval is None and engine.execution_mode == "PAPER"


def test_a_new_day_clears_permissions_and_the_days_result(engine):
    engine.daily_date, engine.daily_realised_pnl = "2020-01-01", -500.0
    engine.approval, engine.kill_switch = {"max_trades": 1}, False
    engine.autonomous_mode, engine.autonomous_daily_loss_limit, engine.daily_loss_lock = True, 100.0, True
    engine.reset_daily_counters_if_needed()
    assert (engine.approval, engine.kill_switch, engine.autonomous_mode) == (None, True, False)
    assert (engine.autonomous_daily_loss_limit, engine.daily_loss_lock, engine.daily_realised_pnl) == (None, False, 0.0)


def test_the_same_day_keeps_everything(engine):
    engine.kill_switch, engine.daily_realised_pnl = False, 42.0
    engine.reset_daily_counters_if_needed()
    assert not engine.kill_switch and engine.daily_realised_pnl == 42.0


def test_price_history_keeps_only_the_newest(engine):
    engine.max_tick_history = 50
    for i in range(70):
        engine.tick("K", {"ltp": float(i), "received_at": now()})
    kept = [t["ltp"] for t in engine.tick_history["K"]]
    assert kept == [float(i) for i in range(20, 70)] and engine.ticks["K"]["ltp"] == 69.0


# ── agent, autonomy and the daily loss lock ─────────────────────────────────
def test_stopping_the_agent_blocks_orders(client, engine):
    approve(client, engine)
    engine.autonomous_mode = True
    assert client.post("/api/bot", json={"enabled": False}).json()["status"] == "STOPPED"
    assert engine.kill_switch and not engine.autonomous_mode
    assert client.post("/api/orders/paper", json=order(1)).status_code == 403


@pytest.mark.parametrize("path, on, off", [
    ("/api/autonomy", {"enabled": True}, {"enabled": False}),
    ("/api/bot/mode", {"mode": "full"}, {"mode": "semi"})])
def test_full_autonomy_needs_the_agent_a_limit_and_ready(client, engine, monkeypatch, path, on, off):
    limited = {**on, "max_daily_loss": 500}
    assert client.post(path, json=limited).status_code == 409            # agent is off
    engine.bot_enabled = True
    assert client.post(path, json=on).status_code == 400                 # no loss limit
    assert client.post(path, json=limited).status_code == 409            # no feed or intelligence
    monkeypatch.setattr(main, "readiness", lambda: {"ready": True})
    engine.daily_loss_lock = True
    assert client.post(path, json=limited).status_code == 409            # locked after a loss
    assert not engine.autonomous_mode
    engine.daily_loss_lock = False
    assert client.post(path, json=limited).status_code == 200
    assert engine.autonomous_mode and engine.autonomous_daily_loss_limit == 500
    assert client.post(path, json=off).status_code == 200 and not engine.autonomous_mode


def test_daily_loss_locks_autonomy_until_it_is_reset(client, engine, ready):
    approve(client, engine)
    engine.daily_realised_pnl = -200.0                                   # lost before autonomy, so not counted
    client.post("/api/bot/mode", json={"mode": "full", "max_daily_loss": 100})
    assert client.post("/api/orders/paper", json=order(1)).status_code == 200
    engine.daily_realised_pnl = -300.0
    refused = client.post("/api/orders/paper", json=order(2))
    assert refused.status_code == 403 and "loss limit" in refused.json()["detail"]
    assert engine.daily_loss_lock and not engine.autonomous_mode and "DAILY_LOSS_LOCK_TRIGGERED" in events()

    assert client.post("/api/daily-lock/reset").json()["reset"]
    assert not engine.daily_loss_lock and not engine.autonomous_mode     # autonomy never comes back by itself
    assert client.post("/api/daily-lock/reset").json()["reset"] is False


def test_open_losses_trip_the_lock_without_a_new_order(client, engine, ready):
    approve(client, engine)
    client.post("/api/bot/mode", json={"mode": "full", "max_daily_loss": 50})
    client.post("/api/orders/paper", json={**order(1), "quantity": 100})
    engine.ticks["K"]["ltp"] = 99.4
    account = client.get("/api/account").json()
    assert account["unrealised_pnl"] == -60 and account["daily_loss_lock"] and not engine.autonomous_mode


def test_autonomous_orders_stop_when_not_ready(client, engine, ready, monkeypatch):
    approve(client, engine)
    client.post("/api/bot/mode", json={"mode": "full", "max_daily_loss": 500})
    monkeypatch.setattr(main, "readiness", lambda: {"ready": False})
    assert client.post("/api/orders/paper", json=order(1)).status_code == 403


def test_an_old_price_is_not_ready(engine):
    engine.bot_enabled, engine.kill_switch, engine.connected = True, False, True
    engine.intelligence_updated_at = now()
    engine.last_feed_at = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
    checks = main.readiness()["checks"]
    assert not checks["market_feed_connected_and_fresh"] and checks["global_intelligence_updated"]
    engine.intelligence_updated_at = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    assert not main.readiness()["checks"]["global_intelligence_updated"]


def test_revoking_the_approval_blocks_orders(client, engine):
    approve(client, engine)
    assert client.get("/api/approval").json()["active"]
    assert client.delete("/api/approval/session").json() == {"active": False}
    refused = client.post("/api/orders/paper", json=order(1))
    assert refused.status_code == 400 and "approval" in refused.json()["detail"] and engine.orders == []


def test_this_engine_has_no_real_orders_even_with_real_money_allowed(client, engine, monkeypatch):
    approve(client, engine)
    assert client.post("/api/orders/live", json=order(1)).status_code == 403
    for name, value in (("LIVE_TRADING_ENABLED", True), ("LIVE_TRADING_ACK", True), ("UPSTOX_MODE", "live")):
        monkeypatch.setattr(main, name, value)
    assert client.post("/api/orders/live", json=order(1)).status_code == 501
    assert engine.orders == []


def test_correcting_a_trade_does_not_close_it(client, engine):
    approve(client, engine)
    client.post("/api/orders/paper", json=order(1))
    fixed = client.patch("/api/orders/signal-0001", json={"actual_entry": 100.5, "actual_stop_loss": 99.5}).json()
    assert fixed["status"] == "OPEN" and fixed["entry"] == 100 and fixed["actual_entry"] == 100.5
    closed = client.patch("/api/orders/signal-0001", json={"actual_exit": 102.5, "charges": 0.5}).json()
    assert (closed["gross_pnl"], closed["net_pnl"], closed["status"]) == (2.0, 1.5, "CLOSED")
    assert client.patch("/api/orders/missing-1", json={"actual_exit": 1}).status_code == 404


# ── market feed ─────────────────────────────────────────────────────────────
class Streamer:
    made: list["Streamer"] = []

    def __init__(self, api_client, keys, mode):
        self.keys, self.on_event, self.stopped = keys, {}, False
        Streamer.made.append(self)

    def on(self, name, fn):
        self.on_event[name] = fn

    def auto_reconnect(self, *args):
        pass

    def connect(self):
        self.on_event["open"]()

    def disconnect(self):
        self.stopped = True


@pytest.fixture
def stream(engine, monkeypatch):
    monkeypatch.setattr(Streamer, "made", [])
    for token in ("UPSTOX_ACCESS_TOKEN", "UPSTOX_ANALYTICS_TOKEN"):      # pull request 13 changes which one is used
        monkeypatch.setattr(feed_module, token, "pretend", raising=False)
    monkeypatch.setattr(upstox_client, "MarketDataStreamerV3", Streamer)
    feed = feed_module.UpstoxFeed()
    feed.start(["K"])
    feed.thread.join(5)
    return feed


def test_feed_reads_share_and_index_prices(engine, stream):
    assert engine.connected
    Streamer.made[0].on_event["message"]({"feeds": {
        "SHARE": {"fullFeed": {"marketFF": {"ltpc": {"ltp": 101.5}}}},
        "INDEX": {"fullFeed": {"indexFF": {"ltpc": {"ltp": 24000}}}},
        "EMPTY": {"fullFeed": {}}}})
    assert {k: t["ltp"] for k, t in engine.ticks.items()} == {"SHARE": 101.5, "INDEX": 24000.0}


def test_an_old_stream_closing_late_leaves_the_new_one_connected(engine, stream):
    stream.start(["K2"])
    stream.thread.join(5)
    old, new = Streamer.made
    assert old.stopped and engine.connected
    old.on_event["close"]()
    assert engine.connected
    new.on_event["close"]()
    assert not engine.connected


# ── web research ────────────────────────────────────────────────────────────
@pytest.fixture
def web(monkeypatch):
    """Pretend search engine: query -> results, or an exception to raise."""
    pages, asked = {}, []

    def get(url, params, timeout):
        asked.append(params["q"])
        found = pages.get(params["q"], [])
        if isinstance(found, Exception):
            raise found
        return httpx.Response(200, json={"results": found}, request=httpx.Request("GET", url))
    monkeypatch.setattr(searxng, "_cache", {})
    monkeypatch.setattr(searxng.httpx, "get", get)
    return SimpleNamespace(pages=pages, asked=asked)


def page(url, **extra):
    return {"title": "News", "url": url, "content": "x" * 900, **extra}


def test_search_drops_unsafe_links_shortens_text_and_remembers(web):
    web.pages["nifty"] = [page("javascript:alert(1)"), page("https://a.example"), page("https://b.example")]
    found = searxng.search("nifty", n=1)
    assert [x["url"] for x in found] == ["https://a.example"] and len(found[0]["snippet"]) == 400
    assert searxng.search("nifty", n=1) == found and web.asked == ["nifty"]


def test_sources_are_numbered_once_and_failures_are_reported(web):
    web.pages.update(a=[page("https://1.example"), page("https://2.example")], b=[page("https://2.example")],
                     c=RuntimeError("engine blocked"))
    got = searxng.gather(["a", "b", "c"])
    assert [(s["ref"], s["url"]) for s in got["sources"]] == [(1, "https://1.example"), (2, "https://2.example")]
    assert got["errors"] == ["c: engine blocked"]
    assert "[2] News | date n/a | https://2.example" in searxng.format_sources(got["sources"])


def test_intelligence_without_an_ai_key_shows_only_sources(client, engine, web, monkeypatch):
    monkeypatch.setattr(main, "INTEL_QUERIES", ["a"])
    monkeypatch.setattr(llm, "provider", lambda: None)
    web.pages["a"] = [page("https://1.example")]
    got = client.post("/api/intelligence/refresh", json={}).json()
    assert got["status"] == "SOURCES_ONLY" and "https://1.example" in got["brief"]
    assert client.get("/api/intelligence/latest").json()["updated_at"] == got["updated_at"]


def test_failed_intelligence_keeps_the_old_brief_and_its_time(client, engine, web, monkeypatch):
    monkeypatch.setattr(main, "INTEL_QUERIES", ["a"])
    web.pages["a"] = RuntimeError("search is down")
    engine.intelligence, engine.intelligence_updated_at = "old brief", "2027-01-01T00:00:00+00:00"
    assert client.post("/api/intelligence/refresh", json={}).status_code == 502
    assert engine.intelligence_status == "ERROR" and "search is down" in engine.last_error
    assert (engine.intelligence, engine.intelligence_updated_at) == ("old brief", "2027-01-01T00:00:00+00:00")


def test_research_gives_the_ai_only_the_sources_found(client, web, monkeypatch):
    given = {}
    monkeypatch.setattr(llm, "provider", lambda: "nvidia")
    monkeypatch.setattr(llm, "complete", lambda system, user: given.update(user=user) or "Unclear [1]")
    web.pages["TCS news today"] = [page("https://1.example")]
    got = client.post("/api/research", json={"instruments": "TCS", "question": "What changed?"}).json()
    assert (got["research"], got["mode"]) == ("Unclear [1]", "SYNTHESISED")
    assert "What changed?" in given["user"] and "https://1.example" in given["user"]


def test_ai_needs_a_key(monkeypatch):
    monkeypatch.setattr(llm, "NVIDIA_API_KEY", "")
    monkeypatch.setattr(llm, "OPENAI_API_KEY", "")
    assert llm.provider() is None and llm.model_name() is None
    with pytest.raises(RuntimeError, match="No LLM configured"):
        llm.complete("s", "u")


# ── Upstox calls of the intraday engine ─────────────────────────────────────
@pytest.fixture
def broker(monkeypatch):
    """Pretend Upstox. Set .reply, then read .sent."""
    box = SimpleNamespace(reply={}, sent=[])

    def answer(request):
        box.sent.append(request)
        return httpx.Response(200, json=box.reply)
    real = httpx.AsyncClient
    monkeypatch.setattr(upstox.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer), **kw))
    monkeypatch.setattr(upstox, "UPSTOX_ACCESS_TOKEN", "read-token")
    return box


def test_option_chain_is_sorted_and_keeps_missing_prices_missing(broker):
    broker.reply = {"data": [
        {"strike_price": 200, "underlying_spot_price": 150, "call_options": {"market_data": {"bid_price": 1.5}}},
        {"strike_price": 100, "underlying_spot_price": 150}]}
    chain, spot = asyncio.run(upstox.option_chain("NIFTY", "2027-01-07"))
    assert spot == 150 and [r["strike"] for r in chain] == [100, 200]
    assert chain[1]["ce"]["bid"] == 1.5 and chain[0]["ce"]["bid"] is None
    assert broker.sent[0].url.params["instrument_key"] == "NSE_INDEX|Nifty 50"


def test_candles_come_back_oldest_first(broker):
    broker.reply = {"data": {"candles": [["2027-01-05", 2, 2, 2, 2, 9, 0], ["2027-01-04", 1, 1, 1, 1, 9, 0]]}}
    rows = asyncio.run(upstox.historical_candles("NSE_EQ|X", "day", "2027-01-01", "2027-01-05"))
    assert [r[0] for r in rows] == ["2027-01-04", "2027-01-05"] and len(rows[0]) == 6


def test_sandbox_orders_go_only_to_the_sandbox(client, engine, broker, monkeypatch):
    approve(client, engine)
    for module in (main, upstox):
        monkeypatch.setattr(module, "UPSTOX_MODE", "sandbox")
    monkeypatch.setattr(upstox, "UPSTOX_SANDBOX_TOKEN", "sandbox-token")
    broker.reply = {"status": "success"}
    assert client.post("/api/orders/upstox-sandbox", json=order(1)).status_code == 200
    assert client.post("/api/orders/upstox-sandbox", json=order(1)).status_code == 400      # same signal twice
    assert [(r.url.host, r.headers["authorization"]) for r in broker.sent] == [
        ("sandbox.upstox.com", "Bearer sandbox-token")]


# ── known problems. Each test says what should happen; delete its mark when it is fixed ─────────────
def known(problem):
    return pytest.mark.xfail(reason=problem, strict=False)


def candidate(client):
    body = {**order(1), "candidate_id": "candidate-1", "confidence": 60, "rationale": "test"}
    body.pop("signal_id"), body.pop("quantity")
    assert client.post("/api/candidates", json=body).status_code == 200


@known("Approving a suggestion changes only its label")
def test_an_approved_suggestion_becomes_a_paper_trade(client, engine):
    approve(client, engine)
    candidate(client)
    client.post("/api/candidates/candidate-1/decision", json={"decision": "APPROVED"})
    assert len(engine.orders) == 1


@known("A decision can be changed after it was made")
def test_a_suggestion_is_decided_once(client, engine):
    candidate(client)
    client.post("/api/candidates/candidate-1/decision", json={"decision": "REJECTED"})
    again = client.post("/api/candidates/candidate-1/decision", json={"decision": "APPROVED"})
    assert again.status_code == 409


@known("The Dashboard's trades-per-day setting is not checked")
def test_trades_per_day_setting_is_enforced(client, engine):
    approve(client, engine)
    engine.cfg_max_open_positions = 5
    client.patch("/api/config", json={"max_trades_per_day": 1})
    assert [client.post("/api/orders/paper", json=order(i)).status_code for i in (1, 2)] == [200, 400]


@known("Only the risk to the stop is limited, not the size")
def test_an_order_cannot_cost_more_than_the_capital(client, engine):
    approve(client, engine)
    huge = {**order(1), "quantity": 90_000, "stop_loss": 99.999}
    assert client.post("/api/orders/paper", json=huge).status_code == 400


@known("Orders are kept only in memory")
def test_paper_trades_survive_a_restart(client, engine):
    approve(client, engine)
    client.post("/api/orders/paper", json=order(1))
    assert len(state_module.RuntimeState().orders) == 1


@known("The mode still says FULL when autonomy has ended")
def test_a_new_day_shows_semi_mode(engine):
    engine.operating_mode, engine.autonomous_mode, engine.daily_date = "FULL", True, "2020-01-01"
    engine.reset_daily_counters_if_needed()
    assert engine.operating_mode == "SEMI"


@known("A suggestion never expires, and blocks new ones for that stock")
def test_an_old_suggestion_stops_blocking(engine):
    old = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
    engine.candidates["old"] = {"symbol": "T", "status": "PENDING", "created_at": old}
    assert not strategy._has_pending("T")


@known("The engine checks only the time of day")
@pytest.mark.parametrize("day", [9, 26])                                 # a Saturday, and Republic Day
def test_the_engine_rests_when_the_market_is_closed(monkeypatch, day):
    monkeypatch.setattr(strategy, "_CLOCK", lambda: datetime(2027, 1, day, 11, 0, tzinfo=strategy.IST))
    assert not strategy._in_market_hours()
