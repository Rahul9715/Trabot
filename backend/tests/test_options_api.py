from fastapi.testclient import TestClient
from tests.test_options import make_chain


def _client(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_DB_PATH", str(tmp_path / "a.db"))
    from app.main import app
    return TestClient(app)


def test_options_analyze_with_manual_chain(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    r = c.post("/api/options/analyze", json={"view": "neutral", "chain": make_chain(), "spot": 24000,
                                             "lot_size": 25, "dte_days": 7, "max_risk": 100000, "min_pop": 0.0})
    assert r.status_code == 200 and r.json()["ok"]


def test_options_without_token_fails_closed(tmp_path, monkeypatch):
    import app.upstox as u
    monkeypatch.setattr(u, "_data_token", lambda: "")
    c = _client(tmp_path, monkeypatch)
    assert c.post("/api/options/analyze", json={}).status_code == 503


def test_backtest_endpoint_offline(tmp_path, monkeypatch):
    from tests.test_backtest import synthetic
    c = _client(tmp_path, monkeypatch)
    r = c.post("/api/backtest/run", json={"candles": {"T": [list(x) for x in synthetic(2)]}})
    assert r.status_code == 200 and "overall" in r.json() and "disclaimer" in r.json()
    assert c.post("/api/backtest/run", json={}).status_code == 400
