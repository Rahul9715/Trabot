"""The live price feed, web research and the option prices, with a pretend network."""
import asyncio
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
import upstox_client
from fastapi.testclient import TestClient

from app import feed as feed_module
from app import llm, main, searxng, state as state_module, upstox


@pytest.fixture
def engine(monkeypatch):
    """New shared state for each test, as after a restart, in every module that holds it."""
    old, fresh = main.state, state_module.RuntimeState()
    for name, module in list(sys.modules.items()):
        if name.startswith("app") and getattr(module, "state", None) is old:
            monkeypatch.setattr(module, "state", fresh)
    return fresh


@pytest.fixture
def client(engine):
    return TestClient(main.app)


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
    monkeypatch.setattr(feed_module, "UPSTOX_ANALYTICS_TOKEN", "pretend")
    monkeypatch.setattr(upstox_client, "MarketDataStreamerV3", Streamer)
    feed = feed_module.UpstoxFeed()
    feed.start(["K"])
    feed.thread.join(5)
    return feed


def test_price_history_keeps_only_the_newest(engine):
    for i in range(state_module.MAX_TICK_HISTORY + 20):
        engine.tick("K", {"ltp": float(i), "received_at": datetime.now(timezone.utc).isoformat()})
    kept = [t["ltp"] for t in engine.tick_history["K"]]
    assert len(kept) == state_module.MAX_TICK_HISTORY and kept[0] == 20.0 and engine.ticks["K"]["ltp"] == kept[-1]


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


# ── Upstox option prices ────────────────────────────────────────────────────
@pytest.fixture
def broker(monkeypatch):
    """Pretend Upstox. Set .reply, then read .sent."""
    box = SimpleNamespace(reply={}, sent=[])

    def answer(request):
        box.sent.append(request)
        return httpx.Response(200, json=box.reply)
    real = httpx.AsyncClient
    monkeypatch.setattr(upstox.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer), **kw))
    monkeypatch.setattr(upstox, "UPSTOX_ANALYTICS_TOKEN", "read-token")
    return box


def test_option_chain_is_sorted_and_keeps_missing_prices_missing(broker):
    broker.reply = {"data": [
        {"strike_price": 200, "underlying_spot_price": 150, "call_options": {"market_data": {"bid_price": 1.5}}},
        {"strike_price": 100, "underlying_spot_price": 150}]}
    chain, spot = asyncio.run(upstox.option_chain("NIFTY", "2027-01-07"))
    assert spot == 150 and [r["strike"] for r in chain] == [100, 200]
    assert chain[1]["ce"]["bid"] == 1.5 and chain[0]["ce"]["bid"] is None
    assert broker.sent[0].url.params["instrument_key"] == "NSE_INDEX|Nifty 50"
    assert broker.sent[0].headers["authorization"] == "Bearer read-token"
