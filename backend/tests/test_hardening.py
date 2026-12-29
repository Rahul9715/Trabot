import pytest
from fastapi.testclient import TestClient

from app import main

JSON = {"Content-Type": "application/json"}


@pytest.fixture
def client():
    return TestClient(main.app)


@pytest.mark.parametrize("value", ["Infinity", "NaN", "1e999", '"inf"', '"Infinity"', "1" + "0" * 400])
def test_limits_cannot_be_infinite(client, value):
    for path, field in (("/api/stocks/settings", "max_drawdown"), ("/api/scanner/settings", "daily_loss_limit")):
        r = client.patch(path, content='{"%s":%s}' % (field, value), headers=JSON)
        assert r.status_code in (400, 422), path


def test_unusual_encoding_cannot_hide_infinity(client):
    r = client.patch("/api/stocks/settings", content='{"max_drawdown":Infinity}'.encode("utf-16"), headers=JSON)
    assert r.status_code == 400 and "finite" in r.json()["detail"]


def test_ordinary_text_is_not_mistaken_for_a_bad_number(client, monkeypatch):
    monkeypatch.setattr(main, "_research_brief", lambda *a: ("brief", {"sources": [], "retrieved_at": "", "errors": []}, "x"))
    r = client.post("/api/research", json={"instruments": "NaN Infinity Ltd", "question": "code 1e999"})
    assert r.status_code == 200


def test_large_bodies_are_refused(client):
    assert client.post("/api/research", content=b"x" * (1024 * 1024 + 1), headers=JSON).status_code == 413
    assert client.post("/api/auth/login", content=b"x" * 9000, headers=JSON).status_code == 413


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
