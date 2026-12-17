"""Dashboard risk-limit, trading-mode and execution-mode controls."""
from datetime import datetime, timedelta, timezone
import pytest
from fastapi.testclient import TestClient
import app.audit as audit
import app.main as main
from app.risk import validate
from app.schemas import Signal, REAL_MODE_CONFIRMATION
from app.state import default_risk_limits


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "DB_PATH", tmp_path / "controls-audit.db")
    audit.init_audit()
    s = main.state
    s.risk_limits = default_risk_limits()
    s.execution_mode = "PAPER"
    s.autonomous_mode = False
    s.autonomous_daily_loss_limit = None
    s.kill_switch = True
    s.bot_enabled = False
    s.daily_loss_lock = False
    s.orders.clear()
    s.daily_realised_pnl = 0.0
    yield TestClient(main.app)
    s.risk_limits = default_risk_limits()
    s.execution_mode = "PAPER"
    s.autonomous_mode = False


def event_types():
    return [e["event_type"] for e in audit.list_events(100)]


def test_defaults_are_paper_and_semi_auto(client):
    body = client.get("/api/settings").json()
    assert body["execution_mode"] == "PAPER"
    assert body["trading_mode"] == "SEMI_AUTO"
    assert body["risk_limits"] == {"max_risk_per_trade": 50.0, "max_trades_per_day": 2, "max_daily_loss": 100.0}
    assert body["starting_capital"] == 50000
    assert body["real_mode"]["live_execution_implemented"] is False


def test_risk_limits_update_is_validated_and_audited(client):
    r = client.put("/api/settings/risk-limits", json={"max_risk_per_trade": 75, "max_trades_per_day": 5, "max_daily_loss": 300})
    assert r.status_code == 200
    assert main.state.risk_limits == {"max_risk_per_trade": 75.0, "max_trades_per_day": 5, "max_daily_loss": 300.0}
    assert "RISK_LIMITS_UPDATED" in event_types()
    assert audit.verify_chain()["valid"] is True


@pytest.mark.parametrize("payload", [
    {"max_risk_per_trade": 0, "max_trades_per_day": 2, "max_daily_loss": 100},
    {"max_risk_per_trade": 101, "max_trades_per_day": 2, "max_daily_loss": 200},   # above ceiling
    {"max_risk_per_trade": 50, "max_trades_per_day": 0, "max_daily_loss": 100},
    {"max_risk_per_trade": 50, "max_trades_per_day": 21, "max_daily_loss": 100},    # above ceiling
    {"max_risk_per_trade": 50, "max_trades_per_day": 2, "max_daily_loss": 501},     # above ceiling
    {"max_risk_per_trade": 80, "max_trades_per_day": 2, "max_daily_loss": 60},      # daily < per-trade
])
def test_risk_limits_out_of_bounds_rejected(client, payload):
    before = dict(main.state.risk_limits)
    assert client.put("/api/settings/risk-limits", json=payload).status_code == 422
    assert main.state.risk_limits == before


def test_cannot_raise_limits_in_full_auto_but_can_tighten(client):
    main.state.autonomous_mode = True
    main.state.autonomous_daily_loss_limit = 100.0
    r = client.put("/api/settings/risk-limits", json={"max_risk_per_trade": 60, "max_trades_per_day": 2, "max_daily_loss": 100})
    assert r.status_code == 409
    assert "RISK_LIMITS_CHANGE_REJECTED" in event_types()
    r = client.put("/api/settings/risk-limits", json={"max_risk_per_trade": 40, "max_trades_per_day": 1, "max_daily_loss": 80})
    assert r.status_code == 200
    assert main.state.autonomous_daily_loss_limit == 80.0


def test_full_auto_requires_ready_bot(client):
    r = client.post("/api/trading-mode", json={"mode": "FULL_AUTO"})
    assert r.status_code == 409
    assert main.state.trading_mode == "SEMI_AUTO"


def test_full_auto_uses_daily_loss_cap_and_switches_back(client, monkeypatch):
    main.state.bot_enabled = True
    main.state.kill_switch = False
    monkeypatch.setattr(main, "readiness", lambda: {"ready": True})
    r = client.post("/api/trading-mode", json={"mode": "FULL_AUTO"})
    assert r.status_code == 200
    assert main.state.autonomous_mode is True
    assert main.state.autonomous_daily_loss_limit == 100.0
    r = client.post("/api/trading-mode", json={"mode": "SEMI_AUTO"})
    assert r.status_code == 200
    assert main.state.autonomous_mode is False
    assert event_types().count("TRADING_MODE_CHANGED") == 2


def test_autonomy_allowance_cannot_exceed_daily_cap(client, monkeypatch):
    main.state.bot_enabled = True
    monkeypatch.setattr(main, "readiness", lambda: {"ready": True})
    r = client.post("/api/autonomy", json={"enabled": True, "max_daily_loss": 1000})
    assert r.status_code == 400
    assert main.state.autonomous_mode is False


def test_real_mode_needs_confirmation(client):
    r = client.post("/api/execution-mode", json={"mode": "REAL", "confirmation": "yes"})
    assert r.status_code == 400
    assert main.state.execution_mode == "PAPER"
    assert "EXECUTION_MODE_CHANGE_REJECTED" in event_types()


def test_real_mode_blocked_by_default_gates(client):
    r = client.post("/api/execution-mode", json={"mode": "REAL", "confirmation": REAL_MODE_CONFIRMATION})
    assert r.status_code == 409
    blockers = r.json()["detail"]["blockers"]
    assert any("LIVE_TRADING_ENABLED" in b for b in blockers)
    assert main.state.execution_mode == "PAPER"


def test_real_mode_when_gates_pass_blocks_paper_orders_and_kill_switch_reverts(client, monkeypatch):
    monkeypatch.setattr(main, "LIVE_TRADING_ENABLED", True)
    monkeypatch.setattr(main, "LIVE_TRADING_ACK", "local-ack")
    monkeypatch.setattr(main, "UPSTOX_MODE", "live")
    main.state.kill_switch = False
    main.state.bot_enabled = True
    r = client.post("/api/execution-mode", json={"mode": "REAL", "confirmation": REAL_MODE_CONFIRMATION})
    assert r.status_code == 200
    assert r.json()["live_execution_implemented"] is False
    assert main.state.execution_mode == "REAL"
    signal = {"signal_id": "sig-real-0001", "symbol": "RELIANCE", "instrument_token": "NSE_EQ|X",
              "side": "BUY", "entry": 100, "stop_loss": 99, "target": 102, "quantity": 1}
    assert client.post("/api/orders/paper", json=signal).status_code == 409
    # Live endpoint is still unimplemented even with every gate satisfied.
    assert client.post("/api/orders/live?ack=local-ack", json=signal).status_code == 501
    client.post("/api/kill-switch", json={})
    assert main.state.execution_mode == "PAPER"
    assert audit.verify_chain()["valid"] is True


def _approval(**over):
    a = {"symbols": ["RELIANCE"], "max_risk_per_trade": 100, "max_daily_loss": 500, "max_trades": 10,
         "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}
    a.update(over)
    return a


def _signal(qty):
    return Signal(signal_id="sig-risk-0001", symbol="RELIANCE", instrument_token="NSE_EQ|X",
                  side="BUY", entry=100, stop_loss=99, target=102, quantity=qty)


def _ticks():
    return {"NSE_EQ|X": {"ltp": 100, "received_at": datetime.now(timezone.utc).isoformat()}}


def test_validate_applies_stricter_dashboard_per_trade_limit():
    limits = {"max_risk_per_trade": 30, "max_trades_per_day": 10, "max_daily_loss": 500}
    assert validate(_signal(30), _approval(), _ticks(), [], 0, limits=limits) == 30
    with pytest.raises(ValueError, match="per-trade limit"):
        validate(_signal(31), _approval(), _ticks(), [], 0, limits=limits)


def test_validate_applies_dashboard_trade_count_and_daily_loss():
    limits = {"max_risk_per_trade": 100, "max_trades_per_day": 1, "max_daily_loss": 50}
    done = [{"status": "CLOSED", "created_at": datetime.now(timezone.utc).isoformat()}]
    with pytest.raises(ValueError, match="trade count"):
        validate(_signal(1), _approval(), _ticks(), done, 0, limits=limits)
    limits["max_trades_per_day"] = 5
    with pytest.raises(ValueError, match="Daily loss"):
        validate(_signal(1), _approval(), _ticks(), [], -50, limits=limits)


def test_config_patch_uses_same_ceilings_and_audit(client):
    r = client.patch("/api/config", json={"max_risk_per_trade": 5000})
    assert r.status_code == 422
    assert main.state.risk_limits["max_risk_per_trade"] == 50.0
    r = client.patch("/api/config", json={"max_risk_per_trade": 80, "max_daily_loss": 200, "max_open_positions": 2})
    assert r.status_code == 200
    assert r.json()["max_risk_per_trade"] == 80.0
    assert main.state.cfg_max_open_positions == 2
    assert "RISK_LIMITS_UPDATED" in event_types()
    main.state.cfg_max_open_positions = 1


def test_legacy_live_selected_goes_through_real_mode_gates(client):
    r = client.post("/api/execution-mode", json={"mode": "LIVE_SELECTED"})
    assert r.status_code == 400
    r = client.post("/api/execution-mode", json={"mode": "LIVE_SELECTED", "confirmation": REAL_MODE_CONFIRMATION})
    assert r.status_code == 409
    assert main.state.execution_mode == "PAPER"


def test_bot_mode_full_cannot_exceed_daily_cap(client, monkeypatch):
    main.state.bot_enabled = True
    monkeypatch.setattr(main, "readiness", lambda: {"ready": True})
    assert client.post("/api/bot/mode", json={"mode": "full", "max_daily_loss": 1000}).status_code == 400
    r = client.post("/api/bot/mode", json={"mode": "full", "max_daily_loss": 80})
    assert r.status_code == 200
    assert main.state.operating_mode == "FULL"
    assert client.post("/api/bot/mode", json={"mode": "semi"}).json()["operating_mode"] == "SEMI"
    assert main.state.autonomous_mode is False
