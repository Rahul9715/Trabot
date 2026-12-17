"""Tests for the paper-only options strategies.

The option-chain payloads below are synthetic test fixtures shaped like the
Upstox /v2/option/chain response. They test the arithmetic and the safety
gates only; they are not market data.
"""
from datetime import datetime, timezone, timedelta, date

import pytest
from fastapi.testclient import TestClient

import app.audit as audit
import app.main as main
from app.state import state
from app.options import engine, strategies as S
from app.options.chain import parse_upstox_chain, pick_expiry, verify_snapshot, VERIFIED_SOURCE
from app.options.config import options_config, events, DEFAULT_OPTIONS_CONFIG
from app.options.costs import order_charges, strategy_costs
from app.options.payoff import analyse, find_naked_shorts
from app.options import risk as orisk

EXPIRY = (date.today() + timedelta(days=5)).isoformat()
LOT = 65


def _row(strike, ce, pe, spot=24000.0):
    def leg(t, p):
        if p is None:
            return {"instrument_key": f"NSE_FO|{t}{int(strike)}", "market_data": {"ltp": 0, "bid_price": 0, "ask_price": 0}}
        bid, ask = p
        return {"instrument_key": f"NSE_FO|{t}{int(strike)}",
                "market_data": {"ltp": (bid + ask) / 2, "bid_price": bid, "ask_price": ask, "oi": 1000, "volume": 500},
                "option_greeks": {"delta": 0.5 if t == "CE" else -0.5, "iv": 12.0}}
    return {"expiry": EXPIRY, "strike_price": strike, "underlying_key": "NSE_INDEX|Nifty 50",
            "underlying_spot_price": spot, "call_options": leg("CE", ce), "put_options": leg("PE", pe)}


# Fixture chain: strikes 23700..24300 step 100, spot 24000.
FIXTURE = {"status": "success", "data": [
    _row(23700, (330.0, 331.0), (28.0, 28.5)),
    _row(23800, (245.0, 246.0), (42.0, 42.5)),
    _row(23900, (170.0, 171.0), (65.0, 65.5)),
    _row(24000, (110.0, 110.5), (104.0, 104.5)),
    _row(24100, (64.0, 64.5), (158.0, 159.0)),
    _row(24200, (35.0, 35.5), (229.0, 230.0)),
    _row(24300, (17.0, 17.5), (311.0, 312.0)),
]}


def snap(fetched_at=None, payload=FIXTURE, lot=LOT, source=VERIFIED_SOURCE):
    return parse_upstox_chain(payload, "NIFTY", "NSE_INDEX|Nifty 50", EXPIRY, lot, fetched_at, source)


class FakeProvider:
    def __init__(self, margin=40000.0, fail_margin=False, payload=FIXTURE):
        self._margin, self.fail_margin, self.payload = margin, fail_margin, payload

    def chain(self, name, key, rule):
        return parse_upstox_chain(self.payload, name, key, EXPIRY, LOT)

    def margin(self, legs):
        if self.fail_margin:
            raise RuntimeError("margin API unavailable")
        return {"final_margin": self._margin, "required_margin": self._margin * 3,
                "fetched_at": datetime.now(timezone.utc).isoformat()}


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "DB_PATH", tmp_path / "opt-audit.db")
    audit.init_audit()
    options_config.clear()
    options_config.update({k: (v.copy() if isinstance(v, (dict, list)) else v) for k, v in DEFAULT_OPTIONS_CONFIG.items()})
    options_config["cooldown_minutes"] = 1
    events.clear()
    engine.option_candidates.clear()
    state.orders.clear()
    state.approval = {"session_id": "test-session", "symbols": [], "max_risk_per_trade": 12000,
                      "max_daily_loss": 10000, "max_trades": 5,
                      "expires_at": (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat()}
    state.cfg_max_risk_per_trade = 12000
    state.cfg_max_trades_per_day = 5
    state.cfg_max_open_positions = 2
    state.cfg_starting_capital = 50000
    state.bot_enabled, state.kill_switch, state.daily_loss_lock = True, False, False
    state.autonomous_mode = False
    state.execution_mode = "PAPER"
    state.daily_realised_pnl = 0.0
    state.daily_loss_baseline = 0.0
    state.tick_history.clear()
    yield
    state.orders.clear()
    state.approval = None
    state.kill_switch, state.bot_enabled = True, False


# ── Costs ───────────────────────────────────────────────────────────────────

def test_order_charges_sell_side():
    c = order_charges(100.0, 65, "SELL")      # turnover 6,500
    assert c["brokerage"] == 20
    assert c["stt"] == pytest.approx(9.75)    # 0.15%
    assert c["stamp_duty"] == 0
    assert c["exchange_txn"] == pytest.approx(2.31, abs=0.01)
    assert c["gst"] == pytest.approx((20 + 6500 * 0.0003553 + 6500 * 0.000005 + 6500 * 0.00000001) * 0.18, abs=0.01)


def test_order_charges_buy_side_has_stamp_no_stt():
    c = order_charges(100.0, 65, "BUY")
    assert c["stt"] == 0
    assert c["stamp_duty"] == pytest.approx(0.195, abs=0.01)


def test_round_trip_costs_count_every_order():
    legs = [{"side": "BUY", "premium": 110.5, "quantity": 65}, {"side": "SELL", "premium": 35.0, "quantity": 65}]
    c = strategy_costs(legs)
    assert c["orders"] == 4
    assert c["round_trip_total"] > 80      # four Rs 20 orders plus GST and taxes


# ── Payoff and naked-short guard ────────────────────────────────────────────

def test_bull_call_spread_payoff():
    legs = [{"side": "BUY", "option_type": "CE", "strike": 24000, "premium": 110.5, "quantity": 65},
            {"side": "SELL", "option_type": "CE", "strike": 24200, "premium": 35.0, "quantity": 65}]
    p = analyse(legs)
    assert p["max_loss"] == pytest.approx(75.5 * 65)
    assert p["max_profit"] == pytest.approx((200 - 75.5) * 65)
    assert p["break_evens"] == [pytest.approx(24075.5)]
    assert not find_naked_shorts(legs)


def test_naked_short_and_unlimited_loss_detected():
    legs = [{"side": "SELL", "option_type": "CE", "strike": 24000, "premium": 110, "quantity": 65}]
    assert find_naked_shorts(legs)
    assert analyse(legs)["unlimited_loss"] is True
    # A long put does not cover a short call
    legs2 = legs + [{"side": "BUY", "option_type": "PE", "strike": 23800, "premium": 42, "quantity": 65}]
    assert find_naked_shorts(legs2)


def test_long_straddle_two_break_evens():
    legs = [{"side": "BUY", "option_type": "CE", "strike": 24000, "premium": 110, "quantity": 65},
            {"side": "BUY", "option_type": "PE", "strike": 24000, "premium": 104, "quantity": 65}]
    p = analyse(legs)
    assert p["break_evens"] == [pytest.approx(23786), pytest.approx(24214)]
    assert p["max_loss"] == pytest.approx(214 * 65)
    assert p["unlimited_profit"] is True


# ── Data verification ───────────────────────────────────────────────────────

def test_no_token_blocks_every_candidate():
    created = engine.scan(provider=None) if engine.data_provider() is None else []
    assert created and all(c["status"] == "BLOCKED" for c in created)
    assert all(c["max_loss"] is None and not c["legs"] for c in created)


def test_stale_or_unverified_chain_blocked():
    old = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    assert any("old" in r for r in verify_snapshot(snap(fetched_at=old), 30))
    assert any("not a verified" in r for r in verify_snapshot(snap(source="manual"), 30))
    assert any("Lot size" in r for r in verify_snapshot(snap(lot=None), 30))


def test_leg_without_live_quote_blocks_candidate():
    payload = {"data": [r for r in FIXTURE["data"]]}
    payload["data"][5] = _row(24200, None, (229.0, 230.0))     # no CE 24200 quote
    c = S.build_debit_spread(snap(payload=payload), "BULLISH", options_config, 5000)
    assert c["status"] == "BLOCKED"
    assert c["max_loss"] is None
    assert any("no live bid/ask" in r for r in c["block_reasons"])


def test_pick_expiry_rules():
    contracts = [{"expiry": "2026-12-22", "lot_size": 65}, {"expiry": "2026-12-29", "lot_size": 65},
                 {"expiry": "2027-01-05", "lot_size": 65}, {"expiry": "2026-12-15", "lot_size": 65}]
    assert pick_expiry(contracts, "nearest", date(2026, 12, 17)) == ("2026-12-22", 65)
    assert pick_expiry(contracts, "monthly", date(2026, 12, 17)) == ("2026-12-29", 65)


# ── Strategies ──────────────────────────────────────────────────────────────

def test_debit_spread_candidate_fields_and_paper_execution():
    cands = engine.scan(strategies=["DEBIT_SPREAD"], view="BULLISH", provider=FakeProvider(), auto_execute=False)
    c = cands[0]
    assert c["status"] == "PENDING", c["block_reasons"]
    assert [(l["strike"], l["option_type"], l["side"]) for l in c["legs"]] == [(24000, "CE", "BUY"), (24200, "CE", "SELL")]
    assert c["legs"][0]["premium"] == 110.5 and c["legs"][1]["premium"] == 35.0   # pays ask, receives bid
    assert c["lot_size"] == LOT
    assert c["max_loss"] == pytest.approx(75.5 * LOT * c["lots"])
    assert c["max_loss_incl_costs"] == pytest.approx(c["max_loss"] + c["costs"]["round_trip_total"])
    assert c["break_evens"] == [pytest.approx(24075.5)]
    assert c["margin"]["verified"] is True
    assert c["risk_check"]["passed"] is True
    order = engine.paper_execute(c["candidate_id"])
    assert order["kind"] == "OPTIONS" and order["mode"] == "PAPER" and order["side"] == "BUY"
    assert state.orders[-1]["capital_blocked"] == c["required_capital"]


def test_debit_spread_blocked_by_per_trade_limit():
    state.cfg_max_risk_per_trade = 500
    c = engine.scan(strategies=["DEBIT_SPREAD"], view="BULLISH", provider=FakeProvider(), auto_execute=False)[0]
    assert c["lots"] == 1
    assert c["risk_check"]["passed"] is False
    assert any("per-trade limit" in r for r in c["risk_check"]["reasons"])
    with pytest.raises(ValueError):
        engine.paper_execute(c["candidate_id"])


def test_trend_view_drives_spreads_without_override():
    state.tick_history["NSE_INDEX|Nifty 50"] = [{"ltp": 23800 + i * 5, "ts": "x"} for i in range(60)]
    cands = engine.scan(strategies=["DEBIT_SPREAD"], provider=FakeProvider(), auto_execute=False)
    assert cands and cands[0]["view"] == "BULLISH"


def test_credit_spread_requires_verified_margin():
    options_config["credit_short_otm_steps"] = 1
    options_config["credit_width_steps"] = 1
    c = engine.scan(strategies=["CREDIT_SPREAD"], view="BULLISH", provider=FakeProvider(fail_margin=True), auto_execute=False)[0]
    assert c["status"] == "BLOCKED"
    assert c["margin"]["verified"] is False
    assert any("margin calculator" in r for r in c["block_reasons"])


def test_credit_spread_bear_call_and_one_position_limit():
    options_config["credit_short_otm_steps"] = 1
    options_config["credit_width_steps"] = 1
    c = engine.scan(strategies=["CREDIT_SPREAD"], view="BEARISH", provider=FakeProvider(), auto_execute=False)[0]
    assert [(l["strike"], l["option_type"], l["side"]) for l in c["legs"]] == [(24100, "CE", "SELL"), (24200, "CE", "BUY")]
    assert not c["naked_short_problems"]
    assert c["net_type"] == "CREDIT"
    assert c["max_loss"] == pytest.approx((100 - (64.0 - 35.5)) * LOT)
    assert c["required_capital"] > 40000
    assert c["risk_check"]["passed"] is True, c["risk_check"]["reasons"]
    engine.paper_execute(c["candidate_id"])
    options_config["cooldown_minutes"] = 0.0001
    import time; time.sleep(0.01)
    c2 = engine.scan(strategies=["CREDIT_SPREAD"], view="BEARISH", provider=FakeProvider(margin=1000), auto_execute=False)[0]
    assert any("Credit spread limit" in r for r in c2["risk_check"]["reasons"])


def test_breakout_buy_uses_strict_stop():
    prices = [24000.0] * 60 + [24100.0]
    state.tick_history["NSE_INDEX|Nifty 50"] = [{"ltp": p, "ts": "x"} for p in prices]
    c = engine.scan(strategies=["BREAKOUT_BUY"], provider=FakeProvider(), auto_execute=False)[0]
    assert c["view"] == "BULLISH"
    assert c["legs"][0]["strike"] == 24100 and c["legs"][0]["option_type"] == "CE"
    assert c["stop_premium"] == pytest.approx(64.5 * 0.7, abs=0.01)
    assert c["risk_rupees"] < c["max_loss_incl_costs"]
    assert c["risk_check"]["passed"] is True, c["risk_check"]["reasons"]


def test_event_straddle_only_near_registered_event():
    assert engine.scan(strategies=["EVENT_STRADDLE"], provider=FakeProvider(), auto_execute=False) == []
    events.append({"underlying": "NIFTY", "name": "RBI policy", "date": (date.today() + timedelta(days=1)).isoformat()})
    c = engine.scan(strategies=["EVENT_STRADDLE"], provider=FakeProvider(), auto_execute=False)[0]
    assert c["lots"] == 1
    assert all(l["side"] == "BUY" for l in c["legs"])
    assert len(c["break_evens"]) == 2


def test_real_mode_and_kill_switch_block_execution():
    state.execution_mode = "REAL"
    c = engine.scan(strategies=["DEBIT_SPREAD"], view="BULLISH", provider=FakeProvider(), auto_execute=False)[0]
    assert any("paper-only" in r for r in c["risk_check"]["reasons"])
    state.execution_mode = "PAPER"
    state.kill_switch = True
    with pytest.raises(ValueError, match="Kill switch"):
        engine.paper_execute(c["candidate_id"])


def test_no_daily_loss_cap_blocks():
    state.approval = None
    state.autonomous_daily_loss_limit = None
    c = engine.scan(strategies=["DEBIT_SPREAD"], view="BULLISH", provider=FakeProvider(), auto_execute=False)[0]
    assert any("daily loss cap" in r for r in c["risk_check"]["reasons"])


def test_full_auto_executes_only_when_ready(monkeypatch):
    state.autonomous_mode = True
    state.autonomous_daily_loss_limit = 10000
    monkeypatch.setattr(main, "readiness", lambda: {"ready": True})
    c = engine.scan(strategies=["DEBIT_SPREAD"], view="BULLISH", provider=FakeProvider())[0]
    assert c["status"] == "EXECUTED_PAPER", c.get("risk_check")
    assert state.orders[-1]["actor"] == "options-engine-auto"


def test_api_scan_without_token_and_config():
    client = TestClient(main.app)
    r = client.get("/api/options/config")
    assert r.status_code == 200 and "limits" in r.json()
    if engine.data_provider() is None:
        r = client.post("/api/options/scan", json={"strategies": ["DEBIT_SPREAD"]})
        assert r.status_code == 200
        assert r.json()["created"][0]["status"] == "BLOCKED"
    r = client.post("/api/options/costs/preview", json={"legs": [{"side": "BUY", "premium": 100, "quantity": 65}]})
    assert r.status_code == 200 and r.json()["orders"] == 2
