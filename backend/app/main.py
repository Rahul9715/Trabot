import secrets
from datetime import datetime, timezone, date, timedelta
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, ValidationError
from .schemas import Approval, Signal, ResearchRequest, ConfigPatch, BotModeUpdate
from .state import state
from .risk import validate, current_daily_pnl
from .upstox import UpstoxClient
from .feed import feed
from .config import (OPENAI_API_KEY, OPENAI_MODEL,
                     LIVE_TRADING_ENABLED, LIVE_TRADING_ACK, UPSTOX_MODE,
                     AI_WEB_SEARCH_ENABLED, INTELLIGENCE_MAX_AGE_MINUTES)
from .audit import init_audit, record_event, list_events, verify_chain, audit_health
from .schemas import (Candidate, CandidateDecision, TradeUpdate, RiskLimitsUpdate,
                      TradingModeChange, ExecutionModeChange, REAL_MODE_CONFIRMATION)
from .config import (MAX_RISK_PER_TRADE_CEILING, MAX_TRADES_PER_DAY_CEILING,
                     MAX_DAILY_LOSS_CEILING)

app = FastAPI(title="NSE AI Trading Platform", version="2.0.0")
init_audit()
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
upstox = UpstoxClient()
oauth_states = set()

class AutonomyConfig(BaseModel):
    enabled: bool
    max_daily_loss: float | None = Field(default=None, gt=0)

class BotControl(BaseModel):
    enabled: bool

class IntelligenceRefresh(BaseModel):
    extra_context: str = Field(default="", max_length=5000)

LIVE_EXECUTION_IMPLEMENTED = False  # /api/orders/live always returns 501 in this build.


def live_gate_blockers():
    """Reasons real-money mode cannot be selected. Empty list means gates pass."""
    blockers = []
    if not LIVE_TRADING_ENABLED:
        blockers.append("LIVE_TRADING_ENABLED is false in the local .env.")
    if not LIVE_TRADING_ACK:
        blockers.append("LIVE_TRADING_ACK is not set in the local .env.")
    if UPSTOX_MODE != "live":
        blockers.append("UPSTOX_MODE is not 'live'.")
    if state.kill_switch:
        blockers.append("Emergency kill switch is active.")
    if state.daily_loss_lock:
        blockers.append("Daily loss lock is active.")
    return blockers


def revert_to_paper(reason: str):
    if state.execution_mode != "PAPER":
        record_event("EXECUTION_MODE_CHANGED", {"from": state.execution_mode, "to": "PAPER", "reason": reason})
        state.execution_mode = "PAPER"


def readiness():
    now = datetime.now(timezone.utc)
    intel_ok = False
    intel_age = None
    if state.intelligence_updated_at:
        try:
            updated = datetime.fromisoformat(state.intelligence_updated_at)
            intel_age = (now - updated).total_seconds()
            intel_ok = intel_age <= INTELLIGENCE_MAX_AGE_MINUTES * 60
        except Exception:
            pass
    feed_ok = bool(state.connected and state.last_feed_at)
    if feed_ok:
        try:
            feed_age = (now - datetime.fromisoformat(state.last_feed_at)).total_seconds()
            feed_ok = feed_age <= 10
        except Exception:
            feed_ok = False
    audit_ok = audit_health()["available"]
    ready = bool(state.bot_enabled and intel_ok and feed_ok and audit_ok and not state.kill_switch and not state.daily_loss_lock)
    return {
        "ready": ready,
        "status": "READY" if ready else ("STARTING" if state.bot_enabled else "STOPPED"),
        "checks": {
            "bot_enabled": state.bot_enabled,
            "market_feed_connected_and_fresh": feed_ok,
            "global_intelligence_updated": intel_ok,
            "kill_switch_released": not state.kill_switch,
            "daily_loss_lock_clear": not state.daily_loss_lock,
            "audit_ledger_available": audit_ok
        },
        "intelligence_age_seconds": round(intel_age, 1) if intel_age is not None else None,
        "feed_last_update": state.last_feed_at,
        "intelligence_last_update": state.intelligence_updated_at
    }


@app.middleware("http")
async def audit_api_requests(request, call_next):
    if request.url.path.startswith("/api/") and not request.url.path.startswith("/api/audit/"):
        try:
            result = record_event("API_REQUEST", {"method": request.method, "path": request.url.path}, actor="api")
        except Exception:
            if request.url.path.startswith("/api/orders/"):
                return JSONResponse(status_code=503, content={"detail": "Audit ledger unavailable; trading actions are fail-closed."})
        response = await call_next(request)
        try:
            record_event("API_RESPONSE", {"method": request.method, "path": request.url.path, "status_code": response.status_code}, actor="api", entity_id=result.get("event_id") if 'result' in locals() else None)
        except Exception:
            if request.url.path.startswith("/api/orders/"):
                return JSONResponse(status_code=503, content={"detail": "Audit ledger unavailable; trading actions are fail-closed."})
        return response
    return await call_next(request)

@app.get("/api/status")
def status():
    state.reset_daily_counters_if_needed()
    return {
        "mode": state.execution_mode.lower(), "execution_mode": state.execution_mode,
        "trading_mode": state.trading_mode, "risk_limits": state.risk_limits,
        "live_orders_enabled": False, "live_execution_implemented": LIVE_EXECUTION_IMPLEMENTED,
        "feed_connected": state.connected, "last_feed_at": state.last_feed_at,
        "ai_configured": bool(OPENAI_API_KEY), "broker": "Upstox integration target",
        "kill_switch": state.kill_switch, "bot_enabled": state.bot_enabled,
        "bot_status": state.bot_status, "autonomous_mode": state.autonomous_mode,
        "autonomous_daily_loss_limit": state.autonomous_daily_loss_limit,
        "daily_loss_lock": state.daily_loss_lock,
        "daily_pnl": round(current_daily_pnl(state), 2),
        "readiness": readiness(), "intelligence_status": state.intelligence_status,
        "last_error": state.last_error,
        "operating_mode": state.operating_mode,
        "ai_provider": "OpenAI" if OPENAI_API_KEY else None,
        "ai_model": OPENAI_MODEL if OPENAI_API_KEY else None,
        "web_search": AI_WEB_SEARCH_ENABLED,
    }

@app.post("/api/bot")
def bot_control(c: BotControl):
    state.reset_daily_counters_if_needed()
    if not c.enabled:
        state.bot_enabled = False
        record_event("BOT_STOPPED", {"autonomy_revoked": True})
        state.bot_status = "STOPPED"
        state.autonomous_mode = False
        state.kill_switch = True
        revert_to_paper("bot_stopped")
        return {"bot_enabled": False, "status": "STOPPED", "autonomous_mode": False}
    record_event("BOT_STARTED", {"mode": state.execution_mode.lower()})
    state.bot_enabled = True
    state.bot_status = "STARTING"
    state.kill_switch = False
    return {"bot_enabled": True, "status": "STARTING",
            "message": "Bot started. It will show READY only after fresh market feed and global intelligence checks pass."}

def enable_autonomy(max_daily_loss: float | None):
    if not state.bot_enabled:
        raise HTTPException(409, "Start the bot first.")
    cap = float(state.risk_limits["max_daily_loss"])
    if max_daily_loss is None:
        max_daily_loss = cap
    if max_daily_loss > cap:
        raise HTTPException(400, f"Autonomous loss allowance cannot exceed the daily loss cap of ₹{cap:.2f}.")
    if state.daily_loss_lock:
        raise HTTPException(409, "Daily loss lock is active. Reset it explicitly before enabling autonomy.")
    if not readiness()["ready"]:
        raise HTTPException(409, "Bot is not READY. Update global intelligence and establish a fresh market feed first.")
    new_baseline = current_daily_pnl(state)
    record_event("AUTONOMY_ENABLED", {"daily_loss_limit": float(max_daily_loss), "baseline_pnl": new_baseline,
                                      "risk_limits": state.risk_limits})
    state.autonomous_daily_loss_limit = float(max_daily_loss)
    state.autonomous_mode = True
    state.daily_loss_baseline = new_baseline
    state.kill_switch = False
    return {"autonomous_mode": True, "max_daily_loss": state.autonomous_daily_loss_limit,
            "message": "Autonomous paper-trading permission enabled within today's approved loss limit."}


@app.post("/api/autonomy")
def autonomy(c: AutonomyConfig):
    state.reset_daily_counters_if_needed()
    if c.enabled:
        return enable_autonomy(c.max_daily_loss)
    state.autonomous_mode = False
    record_event("AUTONOMY_DISABLED", {})
    return {"autonomous_mode": False, "message": "Autonomous mode disabled."}


@app.get("/api/settings")
def get_settings():
    state.reset_daily_counters_if_needed()
    blockers = live_gate_blockers()
    return {
        "risk_limits": state.risk_limits,
        "ceilings": {"max_risk_per_trade": MAX_RISK_PER_TRADE_CEILING,
                     "max_trades_per_day": MAX_TRADES_PER_DAY_CEILING,
                     "max_daily_loss": MAX_DAILY_LOSS_CEILING},
        "starting_capital": state.cfg_starting_capital,
        "trading_mode": state.trading_mode,
        "execution_mode": state.execution_mode,
        "real_mode": {"gates_pass": not blockers, "blockers": blockers,
                      "live_execution_implemented": LIVE_EXECUTION_IMPLEMENTED,
                      "confirmation_phrase": REAL_MODE_CONFIRMATION},
    }


@app.put("/api/settings/risk-limits")
def update_risk_limits(u: RiskLimitsUpdate):
    state.reset_daily_counters_if_needed()
    apply_risk_limits(u)
    return {"risk_limits": state.risk_limits, "message": "Risk limits updated."}


def apply_risk_limits(u: RiskLimitsUpdate):
    """Single validated path for changing risk limits (settings and /api/config)."""
    before = dict(state.risk_limits)
    after = {"max_risk_per_trade": float(u.max_risk_per_trade),
             "max_trades_per_day": int(u.max_trades_per_day),
             "max_daily_loss": float(u.max_daily_loss)}
    raised = [k for k in after if after[k] > before[k]]
    if state.autonomous_mode and raised:
        record_event("RISK_LIMITS_CHANGE_REJECTED", {"before": before, "requested": after, "reason": "raise_while_full_auto"})
        raise HTTPException(409, "Switch to semi-automated mode before raising any limit. Limits can be tightened at any time.")
    record_event("RISK_LIMITS_UPDATED", {"before": before, "after": after, "reason": u.reason,
                                         "trading_mode": state.trading_mode})
    state.risk_limits = after
    if state.autonomous_mode and state.autonomous_daily_loss_limit is not None:
        state.autonomous_daily_loss_limit = min(state.autonomous_daily_loss_limit, after["max_daily_loss"])


@app.post("/api/trading-mode")
def set_trading_mode(c: TradingModeChange):
    state.reset_daily_counters_if_needed()
    if c.mode == state.trading_mode:
        return {"trading_mode": state.trading_mode, "message": f"Already in {c.mode}."}
    if c.mode == "FULL_AUTO":
        enable_autonomy(None)
        record_event("TRADING_MODE_CHANGED", {"from": "SEMI_AUTO", "to": "FULL_AUTO",
                                              "daily_loss_limit": state.autonomous_daily_loss_limit})
        return {"trading_mode": "FULL_AUTO", "max_daily_loss": state.autonomous_daily_loss_limit,
                "message": "Fully automated mode on. Entries are allowed without per-candidate approval, within your limits."}
    state.autonomous_mode = False
    record_event("AUTONOMY_DISABLED", {"via": "trading_mode"})
    record_event("TRADING_MODE_CHANGED", {"from": "FULL_AUTO", "to": "SEMI_AUTO"})
    return {"trading_mode": "SEMI_AUTO", "message": "Semi-automated mode on. Each candidate needs your approval."}


@app.post("/api/execution-mode")
def set_execution_mode(c: ExecutionModeChange):
    state.reset_daily_counters_if_needed()
    if c.mode == "PAPER":
        revert_to_paper("user_selected_paper")
        return {"execution_mode": "PAPER", "message": "Paper trading selected."}
    if c.confirmation.strip() != REAL_MODE_CONFIRMATION:
        record_event("EXECUTION_MODE_CHANGE_REJECTED", {"requested": "REAL", "reason": "confirmation_missing"})
        raise HTTPException(400, f"Type the confirmation phrase exactly: {REAL_MODE_CONFIRMATION}")
    blockers = live_gate_blockers()
    if blockers:
        record_event("EXECUTION_MODE_CHANGE_REJECTED", {"requested": "REAL", "reason": "safety_gates", "blockers": blockers})
        raise HTTPException(409, {"message": "Real-money mode is blocked by safety gates.", "blockers": blockers})
    record_event("EXECUTION_MODE_CHANGED", {"from": state.execution_mode, "to": "REAL",
                                            "live_execution_implemented": LIVE_EXECUTION_IMPLEMENTED})
    state.execution_mode = "REAL"
    return {"execution_mode": "REAL", "live_execution_implemented": LIVE_EXECUTION_IMPLEMENTED,
            "message": "Real-money mode selected, but live order execution is not implemented in this build. No orders will be placed until you switch back to paper."}


@app.post("/api/bot/mode")
def set_bot_mode(m: BotModeUpdate):
    """Operating-mode selector (semi / full). Same gates as /api/trading-mode."""
    state.reset_daily_counters_if_needed()
    if m.mode == "full":
        enable_autonomy(m.max_daily_loss)
        record_event("TRADING_MODE_CHANGED", {"from": "SEMI_AUTO", "to": "FULL_AUTO", "via": "bot_mode",
                                              "daily_loss_limit": state.autonomous_daily_loss_limit})
        return {"operating_mode": "FULL", "autonomous_mode": True, "max_daily_loss": state.autonomous_daily_loss_limit}
    was = state.trading_mode
    state.autonomous_mode = False
    record_event("AUTONOMY_DISABLED", {"via": "bot_mode"})
    if was != "SEMI_AUTO":
        record_event("TRADING_MODE_CHANGED", {"from": was, "to": "SEMI_AUTO", "via": "bot_mode"})
    return {"operating_mode": "SEMI", "autonomous_mode": False}

@app.post("/api/kill-switch")
def kill():
    state.kill_switch = True
    state.autonomous_mode = False
    record_event("EMERGENCY_KILL_SWITCH", {"reason": "user_action"})
    revert_to_paper("kill_switch")
    return {"kill_switch": True, "autonomous_mode": False,
            "message": "Kill switch engaged. All new order submissions blocked."}

@app.post("/api/intelligence/refresh")
def refresh_intelligence(req: IntelligenceRefresh):
    if not OPENAI_API_KEY:
        state.intelligence_status = "CONFIGURATION_REQUIRED"
        raise HTTPException(503, "Set OPENAI_API_KEY locally to refresh global market intelligence.")
    state.intelligence_status = "UPDATING"
    prompt = f'''
Prepare a timestamped global-to-India market intelligence brief for the current trading session.
Search broadly; do not limit geopolitical coverage to US-China. Include:
1) Active geopolitical conflicts, military escalations, sanctions, shipping chokepoints, diplomatic tensions and policy changes globally, including Middle East (Israel, US, Iran and regional actors), Russia-Ukraine, US-China, Taiwan, North Korea, Europe, South Asia and any other material flashpoint.
2) Crude oil, natural gas, LNG, coal, gold, silver, copper, aluminium, steel, agri commodities, freight/shipping and supply-chain developments.
3) US, Europe and Asian market trends; central banks, rates, bond yields, dollar, currencies, inflation and major macro releases.
4) India-specific developments: RBI, government policy, budget/tax/regulation, corporate results, flows, rupee, crude sensitivity and domestic macro.
5) Sector transmission to Indian equities: banks, IT, pharma, defence, energy, aviation, chemicals, metals, autos, FMCG, infrastructure, logistics and any other affected sector.
For each material item provide source, publication/update time, what happened, confidence, direct/indirect transmission channel to India, likely beneficiaries/risks and what would invalidate the assessment.
Separate verified facts, interpretation and uncertainty. No fabricated FII/DII figures or prices. If data is unavailable, say so.
Extra user context: {req.extra_context}
'''
    try:
        from openai import OpenAI
        client = OpenAI(api_key=OPENAI_API_KEY)
        tools = [{"type":"web_search"}] if AI_WEB_SEARCH_ENABLED else []
        response = client.responses.create(
            model=OPENAI_MODEL,
            tools=tools,
            input=[
                {"role":"system","content":"You are a rigorous global macro, geopolitics and Indian equities research analyst. Cite source names and timestamps in prose. Distinguish facts from analysis. Never claim certainty or invent market data."},
                {"role":"user","content":prompt}
            ]
        )
        state.intelligence = response.output_text
        state.intelligence_updated_at = datetime.now(timezone.utc).isoformat()
        state.intelligence_status = "UPDATED"
        state.last_error = None
        record_event("GLOBAL_INTELLIGENCE_BRIEF", {"brief": state.intelligence, "model": OPENAI_MODEL, "updated_at": state.intelligence_updated_at})
        return {"status":"UPDATED", "updated_at":state.intelligence_updated_at,
                "brief":state.intelligence, "readiness":readiness()}
    except Exception as e:
        state.intelligence_status = "ERROR"
        state.last_error = str(e)
        raise HTTPException(502, f"Global intelligence refresh failed: {str(e)}")

@app.get("/api/intelligence/latest")
def latest_intelligence():
    return {"status":state.intelligence_status, "updated_at":state.intelligence_updated_at,
            "brief":state.intelligence, "readiness":readiness()}

@app.post("/api/market/connect")
def connect_market(payload: dict):
    try:
        keys = payload.get("instrument_keys", [])
        if not keys or len(keys) > 100:
            raise ValueError("Supply 1–100 valid Upstox instrument keys.")
        feed.start(keys)
        record_event("MARKET_FEED_CONNECT_REQUESTED", {"instrument_keys": keys})
        return {"started": True, "instrument_keys": keys}
    except Exception as e:
        raise HTTPException(400, str(e))

@app.get("/api/market/latest")
def latest():
    return {"connected": state.connected, "ticks": state.ticks, "last_feed_at": state.last_feed_at}

@app.websocket("/ws/market")
async def market_ws(ws: WebSocket):
    await ws.accept()
    try:
        while True:
            await ws.send_json({"connected":state.connected,"ticks":state.ticks,
                                "last_feed_at":state.last_feed_at,"readiness":readiness()})
            import asyncio
            await asyncio.sleep(1)
    except WebSocketDisconnect:
        pass

@app.post("/api/research")
def research(req: ResearchRequest):
    if not OPENAI_API_KEY:
        raise HTTPException(503, "AI research not configured. Set OPENAI_API_KEY locally.")
    try:
        from openai import OpenAI
        client = OpenAI(api_key=OPENAI_API_KEY)
        asset_label = {"both": "equities, commodities and currencies", "equities": "equities", "commodities": "commodities", "currencies": "currencies/FX"}.get(req.asset_class, req.asset_class)
        scope_parts = [f"Asset class: {asset_label}"]
        if req.region: scope_parts.append(f"Region/venues: {req.region}")
        if req.instruments: scope_parts.append(f"Instruments: {req.instruments}")
        scope_parts.append(f"Horizon: {req.horizon}")
        scope = " | ".join(scope_parts)
        user_prompt = f"Scope — {scope}\n\nQuestion: {req.question}\n\nMarket context (user supplied):\n{req.market_context}"
        response = client.responses.create(
            model=OPENAI_MODEL,
            tools=([{"type":"web_search"}] if AI_WEB_SEARCH_ENABLED else []),
            input=[
                {"role":"system","content":"You are a cautious Indian-market research assistant. Separate verified facts from hypotheses. Never invent prices, FII/DII numbers, news, or probabilities. Highlight missing timestamps and data. Do not issue guaranteed-return claims."},
                {"role":"user","content":user_prompt}
            ]
        )
        record_event("AD_HOC_AI_RESEARCH", {"question": req.question, "asset_class": req.asset_class, "region": req.region, "instruments": req.instruments, "horizon": req.horizon, "response": response.output_text, "model": OPENAI_MODEL})
        return {"research":response.output_text,"model":OPENAI_MODEL}
    except Exception as e:
        raise HTTPException(502, f"AI research request failed: {str(e)}")

@app.post("/api/orders/paper")
def paper_order(s: Signal):
    state.reset_daily_counters_if_needed()
    if not state.bot_enabled:
        raise HTTPException(403, "Bot is OFF.")
    if state.kill_switch:
        raise HTTPException(403, "Kill switch active.")
    if state.execution_mode != "PAPER":
        raise HTTPException(409, "Real-money mode is selected but live execution is not implemented. Switch back to paper to place paper orders.")
    if state.autonomous_mode:
        loss_limit = state.autonomous_daily_loss_limit
        if loss_limit is None:
            state.autonomous_mode = False
            raise HTTPException(403, "Autonomous mode has no configured daily loss limit.")
        if current_daily_pnl(state) - state.daily_loss_baseline <= -loss_limit:
            state.autonomous_mode = False
            state.daily_loss_lock = True
            record_event("DAILY_LOSS_LOCK_TRIGGERED", {"daily_pnl": current_daily_pnl(state), "baseline": state.daily_loss_baseline, "limit": loss_limit})
            raise HTTPException(403, "Daily loss limit reached. Autonomous trading locked until manually reset.")
        if state.daily_loss_lock:
            raise HTTPException(403, "Daily loss lock active. Use the reset control before re-enabling autonomous trading.")
        if not readiness()["ready"]:
            raise HTTPException(403, "Bot is not READY; autonomous orders blocked.")
    try:
        risk = validate(s,state.approval,state.ticks,state.orders,current_daily_pnl(state),state.cfg_max_open_positions,state.risk_limits)
        if any(o.get("signal_id")==s.signal_id for o in state.orders):
            raise ValueError("Duplicate signal_id.")
        order={**s.model_dump(),"status":"OPEN","mode":"PAPER","risk":risk,
               "suggested_entry":s.entry,"suggested_stop_loss":s.stop_loss,"suggested_target":s.target,
               "actual_entry":s.entry,"actual_stop_loss":s.stop_loss,"actual_target":s.target,
               "actual_exit":None,"realised_pnl":None,"created_at":datetime.now(timezone.utc).isoformat()}
        record_event("PAPER_ORDER_ACCEPTED", order, entity_id=s.signal_id)
        state.orders.append(order)
        return {"accepted":True,"mode":"PAPER","risk_rupees":risk,"order":order}
    except Exception as e:
        try: record_event("TRADE_ORDER_REJECTED", {"signal": s.model_dump(), "reason": str(e)}, entity_id=s.signal_id)
        except Exception: pass
        raise HTTPException(400,str(e))

@app.get("/api/orders")
def orders():
    return state.orders


@app.patch("/api/orders/{signal_id}")
def update_paper_trade(signal_id: str, u: TradeUpdate):
    order = next((o for o in state.orders if o.get("signal_id") == signal_id), None)
    if not order:
        raise HTTPException(404, "Trade not found in this runtime session.")
    if order.get("status") != "OPEN":
        raise HTTPException(409, "Only open paper trades can be modified or closed.")
    changes = u.model_dump(exclude_none=True)
    if "actual_exit" in changes:
        exit_price = float(changes["actual_exit"])
        entry_price = float(changes.get("actual_entry", order.get("actual_entry", order["entry"])))
        qty = int(order["quantity"])
        direction = 1 if order["side"] == "BUY" else -1
        gross = round((exit_price - entry_price) * qty * direction, 2)
        charges = float(changes.get("charges", 0))
        net = round(gross - charges, 2)
        changes.update({"gross_pnl": gross, "charges": charges, "net_pnl": net,
                        "realised_pnl": net, "status": "CLOSED",
                        "exit_reason": changes.get("exit_reason", "Manual paper close"),
                        "closed_at": datetime.now(timezone.utc).isoformat()})
        record_event("PAPER_TRADE_CLOSED", {"before": order.copy(), "changes": changes}, entity_id=signal_id)
        state.daily_realised_pnl += net
    else:
        record_event("PAPER_TRADE_MODIFIED", {"before": order.copy(), "changes": changes}, entity_id=signal_id)
    order.update(changes)
    return order

@app.get("/api/account")
def account():
    state.reset_daily_counters_if_needed()
    pnl=current_daily_pnl(state)
    loss_limit=state.autonomous_daily_loss_limit
    if state.autonomous_mode and loss_limit is not None and pnl - state.daily_loss_baseline <= -loss_limit:
        state.autonomous_mode=False
        state.daily_loss_lock=True
        record_event("DAILY_LOSS_LOCK_TRIGGERED", {"daily_pnl": pnl, "baseline": state.daily_loss_baseline, "limit": loss_limit})
    return {"starting_capital":state.cfg_starting_capital,"realised_pnl":state.daily_realised_pnl,
            "unrealised_pnl":round(pnl-state.daily_realised_pnl,2),"daily_pnl":round(pnl,2),
            "autonomous_loss_limit":loss_limit,"daily_loss_lock":state.daily_loss_lock,"daily_loss_baseline":state.daily_loss_baseline,"open_positions":sum(1 for o in state.orders if o["status"]=="OPEN"),
            "orders_today":len(state.orders),"mode":state.execution_mode,
            "risk_limits":state.risk_limits,"trading_mode":state.trading_mode}


@app.post("/api/daily-lock/reset")
def reset_daily_lock():
    state.reset_daily_counters_if_needed()
    if not state.daily_loss_lock:
        return {"reset": False, "message": "Daily loss lock is not active."}
    pnl = current_daily_pnl(state)
    record_event("DAILY_LOSS_LOCK_RESET", {"cumulative_daily_pnl": pnl, "new_baseline": pnl, "autonomy_reenabled": False})
    state.daily_loss_baseline = pnl
    state.daily_loss_lock = False
    # Reset never releases emergency kill switch or turns autonomy back on.
    state.autonomous_mode = False
    return {"reset": True, "cumulative_daily_pnl": round(pnl, 2), "new_loss_allowance": state.autonomous_daily_loss_limit, "autonomy_reenabled": False}


@app.get("/api/config")
def get_config():
    return {
        "starting_capital": state.cfg_starting_capital,
        "max_risk_per_trade": state.cfg_max_risk_per_trade,
        "max_trades_per_day": state.cfg_max_trades_per_day,
        "max_daily_loss": state.risk_limits["max_daily_loss"],
        "max_open_positions": state.cfg_max_open_positions,
        "ceilings": {"max_risk_per_trade": MAX_RISK_PER_TRADE_CEILING,
                     "max_trades_per_day": MAX_TRADES_PER_DAY_CEILING,
                     "max_daily_loss": MAX_DAILY_LOSS_CEILING},
    }

@app.patch("/api/config")
def patch_config(c: ConfigPatch):
    state.reset_daily_counters_if_needed()
    if any(v is not None for v in (c.max_risk_per_trade, c.max_trades_per_day, c.max_daily_loss)):
        merged = {**state.risk_limits, **{k: v for k, v in {
            "max_risk_per_trade": c.max_risk_per_trade,
            "max_trades_per_day": c.max_trades_per_day,
            "max_daily_loss": c.max_daily_loss}.items() if v is not None}}
        try:
            limits = RiskLimitsUpdate(**merged)
        except ValidationError as e:
            raise HTTPException(422, "; ".join(err["msg"].replace("Value error, ", "") for err in e.errors()))
        apply_risk_limits(limits)
    if c.starting_capital is not None:
        state.cfg_starting_capital = c.starting_capital
    if c.max_open_positions is not None:
        state.cfg_max_open_positions = c.max_open_positions
    record_event("RUNTIME_CONFIG_UPDATED", {
        "starting_capital": state.cfg_starting_capital,
        "max_risk_per_trade": state.cfg_max_risk_per_trade,
        "max_trades_per_day": state.cfg_max_trades_per_day,
        "max_daily_loss": state.risk_limits["max_daily_loss"],
        "max_open_positions": state.cfg_max_open_positions,
    })
    return get_config()

@app.post("/api/kill-switch/reset")
def kill_switch_reset():
    if not state.bot_enabled:
        raise HTTPException(409, "Start the bot before releasing the kill switch.")
    state.kill_switch = False
    record_event("KILL_SWITCH_RELEASED", {"bot_enabled": state.bot_enabled})
    return {"kill_switch": False, "message": "Kill switch released. Autonomous mode remains off until explicitly re-enabled."}

@app.get("/api/candidates/export")
def export_candidates():
    import csv, io
    from fastapi.responses import StreamingResponse
    rows = list(state.candidates.values())
    fields = ["candidate_id","symbol","side","entry","stop_loss","target","confidence",
              "status","rationale","strategy_version","created_at"]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    buf.seek(0)
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition":"attachment; filename=candidates.csv"})

@app.post("/api/candidates")
def create_candidate(c: Candidate):
    if c.candidate_id in state.candidates:
        raise HTTPException(409, "Duplicate candidate_id.")
    item = {**c.model_dump(), "status": "PENDING", "created_at": datetime.now(timezone.utc).isoformat()}
    record_event("TRADE_CANDIDATE_CREATED", item, entity_id=c.candidate_id)
    state.candidates[c.candidate_id] = item
    return item


@app.post("/api/candidates/{candidate_id}/decision")
def decide_candidate(candidate_id: str, d: CandidateDecision):
    item = state.candidates.get(candidate_id)
    if not item:
        raise HTTPException(404, "Candidate not found in this runtime session.")
    decision = {"decision": d.decision, "reason": d.reason, "decided_at": datetime.now(timezone.utc).isoformat()}
    record_event("TRADE_CANDIDATE_DECISION", {"candidate": item, **decision}, entity_id=candidate_id)
    item.update(decision); item["status"] = d.decision
    return item


@app.get("/api/candidates")
def candidates():
    return list(state.candidates.values())


@app.get("/api/audit/events")
def audit_events(limit: int = 100, before_seq: int | None = None):
    if limit < 1 or limit > 500:
        raise HTTPException(400, "limit must be between 1 and 500")
    return list_events(limit, before_seq)


@app.get("/api/audit/verify")
def audit_verify():
    return verify_chain()

@app.get("/api/broker/upstox/login")
def upstox_login():
    state_value=secrets.token_urlsafe(24)
    oauth_states.add(state_value)
    try:
        return {"authorization_url":upstox.login_url(state_value),"state":state_value}
    except Exception as e:
        raise HTTPException(400,str(e))

@app.get("/api/broker/upstox/callback")
async def upstox_callback(code: str, state_value: str = None, state: str = None):
    received_state = state or state_value
    if received_state not in oauth_states:
        raise HTTPException(400,"Invalid or expired OAuth state.")
    oauth_states.discard(received_state)
    try:
        result=await upstox.exchange_code(code)
        return {"message":"OAuth exchange successful. Store token locally in a secret store; do not share it in chat.",
                "access_token":result.get("access_token"),"user_id":result.get("user_id")}
    except Exception as e:
        raise HTTPException(400,str(e))

@app.post("/api/orders/upstox-sandbox")
async def upstox_sandbox_order(s: Signal):
    if not state.bot_enabled or state.kill_switch:
        raise HTTPException(403,"Bot is OFF or kill switch is active.")
    if UPSTOX_MODE != "sandbox":
        raise HTTPException(403,"Set UPSTOX_MODE=sandbox.")
    try:
        risk=validate(s,state.approval,state.ticks,state.orders,current_daily_pnl(state),state.cfg_max_open_positions,state.risk_limits)
        if any(o.get("signal_id")==s.signal_id for o in state.orders):
            raise ValueError("Duplicate signal_id.")
        import hashlib
        record_event("BROKER_ORDER_INTENT", {"signal": s.model_dump(), "risk": risk, "broker": "UPSTOX_SANDBOX"}, entity_id=s.signal_id)
        result=await upstox.place_order({"quantity":s.quantity,"product":s.product,
            "limit_price":s.entry,"order_type":"LIMIT","side":s.side,
            "instrument_token":s.instrument_token,"tag":hashlib.sha256(s.signal_id.encode()).hexdigest()[:16]},sandbox=True)
        record={**s.model_dump(),"status":"SUBMITTED_TO_UPSTOX_SANDBOX","mode":"UPSTOX_SANDBOX",
                "risk":risk,"broker_response":result,"created_at":datetime.now(timezone.utc).isoformat()}
        state.orders.append(record)
        record_event("BROKER_ORDER_ACKNOWLEDGED", {"record": record}, entity_id=s.signal_id)
        return {"accepted":True,"mode":"UPSTOX_SANDBOX","risk_rupees":risk,"broker_response":result}
    except Exception as e:
        try: record_event("BROKER_ORDER_FAILED", {"signal": s.model_dump(), "reason": str(e)}, entity_id=s.signal_id)
        except Exception: pass
        raise HTTPException(400,str(e))

@app.post("/api/orders/live")
async def live_order(s: Signal, ack: str):
    if not LIVE_TRADING_ENABLED or LIVE_TRADING_ACK != ack or UPSTOX_MODE != "live":
        raise HTTPException(403,"Live execution disabled. Complete broker onboarding, compliance and explicit local activation.")
    raise HTTPException(501,"Live order execution remains deliberately unimplemented in this development build.")
