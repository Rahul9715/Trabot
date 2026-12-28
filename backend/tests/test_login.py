import os
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import audit, auth, config, main
from app.stocks import api

pytestmark = pytest.mark.real_login
PASSWORD = "copper lantern orbit 58"


@pytest.fixture
def clock(monkeypatch, tmp_path):
    monkeypatch.setattr(audit, "DB_PATH", tmp_path / "audit.db")
    monkeypatch.setattr(config, "STOCKS_DB_PATH", str(tmp_path / "stocks.db"))
    monkeypatch.setattr(api, "_desk", None)
    now = {"t": time.time()}
    monkeypatch.setattr(auth, "_clock", lambda: now["t"])
    return now


def new_client():
    return TestClient(main.app)


def code_now(clock, offset=0):
    with auth._db() as c:
        return auth.totp(auth._get(c, "totp"), int(clock["t"] // 30) + offset)


def set_up(clock):
    client, code = new_client(), auth.new_setup_code("startup")
    pair = client.post("/api/auth/setup/start", json={"setup_code": code}).json()
    assert pair["qr"].startswith("data:image/svg+xml")
    r = client.post("/api/auth/setup/finish", json={
        "setup_code": code, "password": PASSWORD, "code": auth.totp(pair["secret"], int(clock["t"] // 30))})
    assert r.status_code == 200, r.text
    clock["t"] += 30
    return client, r.json()["recovery_codes"]


def sign_in(client, clock, password=PASSWORD, code=None, **kw):
    return client.post("/api/auth/login", json={"password": password, "code": code or code_now(clock)}, **kw)


def test_totp_matches_rfc_6238():
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    for at, expected in ((59, "287082"), (1111111109, "081804"), (20000000000, "353130")):
        assert auth.totp(secret, at // 30) == expected


def test_every_route_needs_a_login_except_the_listed_ones(clock):
    client, checked = new_client(), 0
    # Read from the generated description, so routes added by any router are included.
    for path, methods in main.app.openapi()["paths"].items():
        for method in methods:
            checked += 1
            if (method.upper(), path) not in auth.PUBLIC:
                assert client.request(method, path.replace("{", "").replace("}", "")).status_code == 401, path
    assert checked > 35
    for path in ("/docs", "/openapi.json", "/nothing", "/api//status", "/api/health/"):
        assert client.get(path, follow_redirects=False).status_code == 401
    assert set(client.get("/api/health").json()) == {"status", "mode", "bot_status", "stock_engine_age_seconds",
                                                     "scanner_age_seconds"}
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/market") as ws:
            ws.receive_json()


def test_setup_needs_the_code_from_the_machine_and_works_once(clock):
    client = new_client()
    assert client.post("/api/auth/setup/start", json={"setup_code": "AAAA-AAAA-AAAA-AAAA"}).status_code == 401
    client, _ = set_up(clock)
    assert client.get("/api/status").status_code == 200
    again = auth.new_setup_code("startup")
    assert new_client().post("/api/auth/setup/start", json={"setup_code": again}).status_code == 409


def test_a_restart_keeps_the_code_printed_by_reset(clock, capsys):
    set_up(clock)
    auth._main(["reset"])
    code = capsys.readouterr().out.split()[-1]
    auth.announce_setup()
    assert new_client().post("/api/auth/setup/start", json={"setup_code": code}).status_code == 200


def test_login_needs_both_parts_and_gives_nothing_away(clock):
    set_up(clock)
    client = new_client()
    wrong_password = sign_in(client, clock, password="wrong password here")
    wrong_code = sign_in(client, clock, code="000000")
    assert wrong_password.status_code == wrong_code.status_code == 401
    assert wrong_password.json() == wrong_code.json()
    assert client.get("/api/status").status_code == 401
    assert sign_in(client, clock).status_code == 200
    assert client.get("/api/status").status_code == 200


def test_codes_work_once(clock):
    _, recovery = set_up(clock)
    code = code_now(clock)
    assert sign_in(new_client(), clock, code=code).status_code == 200
    assert sign_in(new_client(), clock, code=code).status_code == 401
    assert sign_in(new_client(), clock, code=recovery[0].lower().replace("-", " ")).status_code == 200
    assert sign_in(new_client(), clock, code=recovery[0]).status_code == 401


def test_parallel_replay_of_one_code_signs_in_once(clock):
    set_up(clock)
    code = code_now(clock)
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda _: sign_in(new_client(), clock, code=code).status_code, range(8)))
    assert results.count(200) == 1


def test_guessing_is_slowed_and_does_not_affect_who_is_signed_in(clock):
    owner, _ = set_up(clock)
    attacker = new_client()
    for _ in range(auth.FREE_FAILURES):
        assert sign_in(attacker, clock, password="guess guess guess").status_code == 401
    blocked = sign_in(attacker, clock)      # even the right password waits
    assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) > 0
    before = audit.verify_chain()["verified_events"]
    for _ in range(20):
        sign_in(attacker, clock)
    assert audit.verify_chain()["verified_events"] == before    # cannot flood the ledger
    assert owner.post("/api/kill-switch").status_code == 200
    clock["t"] += 31
    assert sign_in(attacker, clock, password="guess guess guess").status_code == 401
    clock["t"] += 31
    assert sign_in(attacker, clock).status_code == 429      # the wait grows
    auth._main(["unlock"])
    assert sign_in(attacker, clock).status_code == 200


def test_sessions_end(clock):
    client, _ = set_up(clock)
    clock["t"] += auth.IDLE_SECONDS + 1
    assert client.get("/api/status").status_code == 401
    assert sign_in(client, clock).status_code == 200
    for _ in range(auth.MAX_SECONDS // 3600 + 1):       # busy all day, still ends
        clock["t"] += 3600
        last = client.get("/api/status").status_code
    assert last == 401
    clock["t"] += 30
    sign_in(client, clock)
    cookies = dict(client.cookies)
    assert client.post("/api/auth/logout").status_code == 200
    copied = TestClient(main.app, cookies=cookies)
    assert copied.get("/api/status").status_code == 401


def test_cookie_flags(clock):
    set_up(clock)
    host = {"Host": "trabot.example.ts.net", "Origin": "https://trabot.example.ts.net"}
    cookie = sign_in(new_client(), clock, headers=host).headers["set-cookie"]
    assert cookie.startswith("__Host-trabot_session=")
    for flag in ("HttpOnly", "Secure", "SameSite=lax", "Path=/"):
        assert flag in cookie
    if os.name == "posix":
        assert auth.DB_PATH.stat().st_mode & 0o077 == 0
    raw = auth.DB_PATH.read_bytes()
    assert cookie.split("=", 1)[1].split(";")[0].encode() not in raw and PASSWORD.encode() not in raw


def test_other_websites_cannot_send_requests(clock):
    client, _ = set_up(clock)
    for headers in ({"Origin": "https://evil.example"}, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"}):
        assert client.post("/api/kill-switch/reset", headers=headers).status_code == 403
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/market", headers={"Origin": "https://evil.example"}) as ws:
            ws.receive_json()
    assert client.post("/api/kill-switch", headers={"Origin": "http://testserver"}).status_code == 200


def test_open_price_stream_stops_after_sign_out(clock):
    client, _ = set_up(clock)
    with client.websocket_connect("/ws/market", headers={"Origin": "http://testserver"}) as ws:
        assert "ticks" in ws.receive_json()
        client.post("/api/auth/logout?everywhere=true")
        with pytest.raises(WebSocketDisconnect):
            for _ in range(3):
                ws.receive_json()


def test_real_money_switch_needs_a_fresh_code(clock):
    client, _ = set_up(clock)
    clock["t"] += auth.RECENT_MFA_SECONDS + 1
    live = {"mode": "LIVE_SELECTED"}
    r = client.post("/api/execution-mode", json=live)
    assert r.status_code == 403 and r.headers["x-trabot-mfa"] == "required"
    assert client.post("/api/execution-mode", json={"mode": "PAPER"}).status_code == 200
    assert client.post("/api/auth/step-up", json={"code": code_now(clock)}).status_code == 200
    assert client.post("/api/execution-mode", json=live).status_code == 200
    client.post("/api/execution-mode", json={"mode": "PAPER"})


def test_guessing_the_fresh_code_ends_the_session(clock):
    client, _ = set_up(clock)
    for _ in range(auth.FREE_FAILURES):
        assert client.post("/api/auth/step-up", json={"code": "000000"}).status_code == 400
    assert client.get("/api/status").status_code == 401


def test_password_change_signs_out_other_devices(clock):
    client, _ = set_up(clock)
    other = new_client()
    sign_in(other, clock)
    clock["t"] += 30
    assert client.post("/api/auth/password", json={"current_password": PASSWORD, "new_password": "short"}).status_code == 400
    new = "violet harbour mosaic 91"
    assert client.post("/api/auth/password", json={"current_password": PASSWORD, "new_password": new}).status_code == 200
    assert other.get("/api/status").status_code == 401 and client.get("/api/status").status_code == 200
    assert sign_in(new_client(), clock).status_code == 401
    assert sign_in(new_client(), clock, password=new).status_code == 200


def test_login_works_and_trading_stops_without_the_audit_ledger(clock, monkeypatch):
    client, _ = set_up(clock)

    def broken(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(audit, "record_event", broken)
    monkeypatch.setattr(main, "record_event", broken)
    assert sign_in(new_client(), clock).status_code == 200
    assert client.patch("/api/config", json={"max_open_positions": 9}).status_code == 503
    main.state.kill_switch = False
    main.state.bot_enabled = True
    TestClient(main.app, cookies=dict(client.cookies), raise_server_exceptions=False).post("/api/kill-switch")
    assert main.state.kill_switch is True


def test_selling_and_stopping_never_wait_for_the_audit_ledger():
    for path in ("/api/kill-switch", "/api/stocks/halt", "/api/stocks/live/off", "/api/stocks/stops",
                 "/api/stocks/positions/IN/SBIN/close"):
        assert main.works_without_audit("POST", path)
    for path in ("/api/orders/paper", "/api/stocks/live/on", "/api/stocks/positions/IN/SBIN/split", "/api/config"):
        assert not main.works_without_audit("POST", path)


def test_health_shows_a_stalled_stock_engine(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    monkeypatch.setattr(config, "STOCKS_DB_PATH", str(tmp_path / "stocks.db"))
    monkeypatch.setattr(config, "STOCKS_ENGINE_ENABLED", True)
    monkeypatch.setattr(api, "_desk", None)
    api.desk().store.put("heartbeat:IN", (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat())
    ages = new_client().get("/api/health").json()["stock_engine_age_seconds"]
    assert 600 <= ages["IN"] < 610 and ages["US"] is None
