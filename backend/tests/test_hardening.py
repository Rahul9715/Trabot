import asyncio
import csv
import io
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import audit, main, upstox

JSON = {"Content-Type": "application/json"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "DB_PATH", tmp_path / "audit.db")
    s = main.state
    saved = (s.bot_enabled, s.kill_switch, s.approval, s.cfg_max_open_positions, s.daily_realised_pnl)
    s.orders.clear(); s.candidates.clear()
    yield TestClient(main.app)
    s.orders.clear(); s.candidates.clear(); s.ticks.clear()
    s.bot_enabled, s.kill_switch, s.approval, s.cfg_max_open_positions, s.daily_realised_pnl = saved


def approve(client):
    main.state.bot_enabled, main.state.kill_switch, main.state.cfg_max_open_positions = True, False, 1
    main.state.ticks["K"] = {"ltp": 100.0, "received_at": datetime.now(timezone.utc).isoformat()}
    assert client.post("/api/approval/session", json={"symbols": ["T"], "max_risk_per_trade": 100,
                                                      "max_daily_loss": 1000, "max_trades": 50}).status_code == 200


def order(i):
    return {"signal_id": f"signal-{i:04}", "symbol": "T", "instrument_token": "K", "side": "BUY",
            "entry": 100, "stop_loss": 99, "target": 103, "quantity": 1}


def slow_audit(monkeypatch):
    real = audit.record_event

    def slow(*a, **k):
        time.sleep(0.02)        # widens the gap between the check and the write
        return real(*a, **k)
    monkeypatch.setattr(main, "record_event", slow)


def test_parallel_orders_cannot_pass_the_position_limit(client, monkeypatch):
    approve(client)
    slow_audit(monkeypatch)
    with ThreadPoolExecutor(12) as pool:
        codes = list(pool.map(lambda i: client.post("/api/orders/paper", json=order(i)).status_code, range(12)))
    assert codes.count(200) == 1


def test_a_trade_closes_once(client, monkeypatch):
    approve(client)
    client.post("/api/orders/paper", json=order(1))
    slow_audit(monkeypatch)
    before = main.state.daily_realised_pnl
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda _: client.patch("/api/orders/signal-0001", json={"actual_exit": 110}).status_code, range(8)))
    assert codes.count(200) == 1 and main.state.daily_realised_pnl - before == 10


def test_failed_broker_order_releases_its_place(client, monkeypatch):
    approve(client)

    async def fail(*a, **k):
        raise RuntimeError("broker down")
    monkeypatch.setattr(main.upstox, "place_order", fail)
    monkeypatch.setattr(main, "UPSTOX_MODE", "sandbox")
    assert client.post("/api/orders/upstox-sandbox", json=order(1)).status_code == 400
    assert main.state.orders == []


@pytest.mark.parametrize("value", ["Infinity", "NaN", "1e999", '"inf"', '"Infinity"', "1" + "0" * 400, "1e300"])
def test_limits_cannot_be_infinite(client, value):
    for path, body in (("/api/approval/session", '{"symbols":["T"],"max_risk_per_trade":10,"max_trades":1,"max_daily_loss":%s}'),
                       ("/api/bot/mode", '{"mode":"full","max_daily_loss":%s}'),
                       ("/api/autonomy", '{"enabled":true,"max_daily_loss":%s}')):
        assert client.post(path, content=body % value, headers=JSON).status_code in (400, 422), path


def test_unusual_encoding_cannot_hide_infinity(client):
    body = '{"candidate_id":"candidate-9","evidence":{"x":Infinity}}'.encode("utf-16")
    r = client.post("/api/candidates", content=body, headers=JSON)
    assert r.status_code == 400 and "finite" in r.json()["detail"]


def test_ordinary_text_is_not_mistaken_for_a_bad_number(client):
    r = client.post("/api/candidates", json={
        "candidate_id": "candidate-1", "symbol": "NaN Infinity Ltd", "instrument_token": "K", "side": "BUY",
        "entry": 1, "stop_loss": 1, "target": 1, "confidence": 1, "rationale": "code 1e999"})
    assert r.status_code == 200


def test_large_bodies_are_refused(client):
    assert client.post("/api/candidates", content=b"x" * (1024 * 1024 + 1), headers=JSON).status_code == 413
    assert client.post("/api/auth/login", content=b"x" * 9000, headers=JSON).status_code == 413


def test_csv_export_cannot_carry_formulas(client):
    client.post("/api/candidates", json={"candidate_id": "candidate-1", "symbol": '=HYPERLINK("http://x")',
                "instrument_token": "K", "side": "BUY", "entry": 1, "stop_loss": 1, "target": 1, "confidence": 1, "rationale": "@SUM(1)"})
    row = next(csv.DictReader(io.StringIO(client.get("/api/candidates/export").text)))
    assert row["symbol"].startswith("'=") and row["rationale"].startswith("'@") and row["entry"] == "1.0"


@pytest.mark.parametrize("interval,start", [("../../user/profile?x=", "2026-01-01"), ("day", "../../x"), ("day", "2026-01-01?x")])
def test_history_request_cannot_be_pointed_at_other_broker_pages(interval, start):
    with pytest.raises(ValueError):
        asyncio.run(upstox.historical_candles("NSE_EQ|X", interval, start, "2026-01-02"))


def test_upstox_sign_in_belongs_to_the_session_that_started_it(client, monkeypatch):
    monkeypatch.setattr(main.upstox, "login_url", lambda s: s)

    async def exchange(code):
        return {"access_token": "x"}
    monkeypatch.setattr(main.upstox, "exchange_code", exchange)
    state = client.get("/api/broker/upstox/login").json()["state"]
    main.oauth_states[state] = (main.oauth_states[state][0], "someone else")
    url = f"/api/broker/upstox/callback?code=x&state={state}"
    assert client.get(url).status_code == 400
    state = client.get("/api/broker/upstox/login").json()["state"]
    url = f"/api/broker/upstox/callback?code=x&state={state}"
    assert client.get(url).status_code == 200
    assert client.get(url).status_code == 400       # one use


def test_responses_carry_security_headers(client):
    headers = client.get("/api/status").headers
    assert headers["cache-control"] == "no-store" and headers["x-frame-options"] == "DENY"
    assert "access-control-allow-origin" not in client.get("/api/status", headers={"Origin": "http://evil.example"}).headers
