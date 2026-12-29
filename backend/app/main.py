import functools
import secrets
import time
from datetime import datetime, timezone, date, timedelta
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import Field
from .schemas import (Approval, Signal, ResearchRequest, ConfigPatch, BotModeUpdate,
                      ExecutionModeUpdate, SessionApprovalRequest, StrategyConfigPatch,
                      StrictModel, MAX_MONEY)
from .state import state
from .risk import validate, current_daily_pnl
from .upstox import UpstoxClient
from .feed import feed
from . import auth, keeper, llm, searxng
from .security import SecurityMiddleware
from .config import (OPENAI_API_KEY, OPENAI_MODEL,
                     LIVE_TRADING_ENABLED, LIVE_TRADING_ACK, UPSTOX_MODE,
                     AI_WEB_SEARCH_ENABLED, INTELLIGENCE_MAX_AGE_MINUTES)
from .audit import init_audit, record_event, list_events, verify_chain, audit_health
from .schemas import Candidate, CandidateDecision, TradeUpdate
from . import decisions
from .scanner import api as scanner_api
from .stocks import api as stocks_api
from . import stop_loss

from contextlib import asynccontextmanager
import asyncio as _asyncio

@asynccontextmanager
async def _lifespan(app):
    from .strategy import run_strategies
    auth.announce_setup()
    helper = keeper.Keeper(lambda: refresh_intelligence(IntelligenceRefresh()))
    helper.start()
    async def _loop():
        while True:
            try:
                run_strategies()
            except Exception:
                pass
            stop_loss.check(state)
            await _asyncio.sleep(1)
    task = _asyncio.create_task(_loop())
    stocks_api.start()
    scanner_api.start()
    yield
    task.cancel()
    await _asyncio.to_thread(scanner_api.stop)
    await _asyncio.to_thread(stocks_api.stop)
    await _asyncio.to_thread(helper.stop)

app = FastAPI(title="NSE AI Trading Platform", version="2.1.0", lifespan=_lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
init_audit()
app.include_router(stocks_api.router)
app.include_router(scanner_api.router)
app.include_router(decisions.router)
upstox = UpstoxClient()
oauth_states: dict[str, tuple[float, str]] = {}   # state -> (expiry, session that asked)

def one_order_at_a_time(fn):
    """Check limits and record the result as one step."""
    @functools.wraps(fn)
    def locked(*args, **kwargs):
        with state.order_lock:
            return fn(*args, **kwargs)
    return locked

class AutonomyConfig(StrictModel):
    enabled: bool
    max_daily_loss: float | None = Field(default=None, gt=0, le=MAX_MONEY)

class BotControl(StrictModel):
    enabled: bool

class IntelligenceRefresh(StrictModel):
    extra_context: str = Field(default="", max_length=5000)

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
    feed_now = keeper.feed_status(now)
    feed_ok = feed_now["state"] == "LIVE"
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
        "feed_state": feed_now["state"],
        "market_opens_at": feed_now["opens_at"],
        "feed_last_update": state.last_feed_at,
        "intelligence_last_update": state.intelligence_updated_at
    }


# These stop trading or sell, so they must work even when nothing can be recorded. Where one of them
# can also start something, its own route records that first and fails if it can't.
_WORKS_WITHOUT_AUDIT = {("POST", "/api/bot"), ("POST", "/api/kill-switch"), ("DELETE", "/api/approval/session"),
                        ("POST", "/api/stocks/halt"), ("POST", "/api/stocks/switch"), ("POST", "/api/stocks/live/off"),
                        ("POST", "/api/scanner/halt"), ("POST", "/api/scanner/switch")}

def works_without_audit(method: str, path: str) -> bool:
    return (method, path) in _WORKS_WITHOUT_AUDIT or (
        method == "POST" and path.startswith(("/api/stocks/positions/", "/api/scanner/trades/")) and path.endswith("/close"))

_WORKS_WITHOUT_AUDIT.add(("POST", "/api/stocks/stops"))  # turning stops off records that first, or fails

_AUDIT_SKIP_GET = {"/api/status", "/api/account", "/api/orders", "/api/candidates",
                   "/api/market/latest", "/api/intelligence/latest", "/api/config",
                   "/api/strategy/config", "/api/approval", "/api/stocks/overview", "/api/stocks/score",
                   "/api/scanner/overview"}
@app.middleware("http")
async def audit_api_requests(request, call_next):
    path = request.url.path
    method = request.method
    is_write = method in ("POST", "PUT", "PATCH", "DELETE")
    is_trade_path = path.startswith("/api/orders/")
    # Logins write their own events, limited in number, so guessing cannot flood the ledger.
    needs_audit = is_write and not works_without_audit(method, path)
    should_audit = path.startswith("/api/") and not path.startswith(("/api/audit/", "/api/auth/")) and (is_write or path not in _AUDIT_SKIP_GET)
    result = {}
    if should_audit:
        try:
            result = record_event("API_REQUEST", {"method": method, "path": path}, actor="api")
        except Exception:
            if needs_audit:
                return JSONResponse(status_code=503, content={"detail": "Audit ledger unavailable; trading actions are fail-closed."})
    response = await call_next(request)
    if should_audit:
        try:
            record_event("API_RESPONSE", {"method": method, "path": path, "status_code": response.status_code}, actor="api", entity_id=result.get("event_id"))
        except Exception:
            if is_trade_path:
                return JSONResponse(status_code=503, content={"detail": "Audit ledger unavailable; trading actions are fail-closed."})
    return response

@app.get("/api/health")
def health():
    """Open without a login, for uptime checks. Keep account and trading details out of it."""
    return {"status": "ok", "mode": "paper", "bot_status": state.bot_status,
            "stock_engine_age_seconds": stocks_api.heartbeat_ages(),
            "scanner_age_seconds": scanner_api.heartbeat_ages()}

@app.get("/api/status")
def status():
    state.reset_daily_counters_if_needed()
    return {
        "mode": "paper", "live_orders_enabled": bool(stocks_api.live_markets()), "live_markets": stocks_api.live_markets(),  # mode is the intraday engine
        "feed_connected": state.connected, "last_feed_at": state.last_feed_at,
        "ai_configured": bool(llm.provider()), "broker": "Upstox integration target",
        "kill_switch": state.kill_switch, "bot_enabled": state.bot_enabled,
        "bot_status": state.bot_status, "autonomous_mode": state.autonomous_mode,
        "autonomous_daily_loss_limit": state.autonomous_daily_loss_limit,
        "daily_loss_lock": state.daily_loss_lock,
        "daily_pnl": round(current_daily_pnl(state), 2),
        "readiness": readiness(), "intelligence_status": state.intelligence_status,
        "last_error": state.last_error,
        "execution_mode": state.execution_mode,
        "operating_mode": state.operating_mode,
        "ai_provider": llm.provider(),
        "ai_model": llm.model_name(),
        "web_search": AI_WEB_SEARCH_ENABLED,
        "strategy_enabled": state.strategy_enabled,
        "strategy_name": state.strategy_name,
        "stop_losses": stocks_api.stop_losses(),
        "approval_active": state.approval is not None,
        "approval_expires": state.approval.get("expires_at") if state.approval else None,
    }

@app.post("/api/bot")
def bot_control(c: BotControl):
    state.reset_daily_counters_if_needed()
    if not c.enabled:
        # Stop first, then record: a broken ledger must not leave anything running.
        state.bot_enabled = False
        state.bot_status = "STOPPED"
        state.autonomous_mode = False
        state.kill_switch = True
        record_event("BOT_STOPPED", {"autonomy_revoked": True})
        return {"bot_enabled": False, "status": "STOPPED", "autonomous_mode": False}
    record_event("BOT_STARTED", {"mode": "paper"})
    state.bot_enabled = True
    state.bot_status = "STARTING"
    state.kill_switch = False
    return {"bot_enabled": True, "status": "STARTING",
            "message": "Bot started. It shows READY while the market is open and every check passes. Global intelligence refreshes by itself."}

@app.post("/api/autonomy")
def autonomy(c: AutonomyConfig):
    state.reset_daily_counters_if_needed()
    if c.enabled:
        if not state.bot_enabled:
            raise HTTPException(409, "Start the bot first.")
        if c.max_daily_loss is None:
            raise HTTPException(400, "Enter a maximum daily loss limit before enabling autonomous mode.")
        if state.daily_loss_lock:
            raise HTTPException(409, "Daily loss lock is active. Reset it explicitly before enabling autonomy.")
        if not readiness()["ready"]:
            raise HTTPException(409, "Bot is not READY. Update global intelligence and establish a fresh market feed first.")
        new_baseline = current_daily_pnl(state)
        record_event("AUTONOMY_ENABLED", {"daily_loss_limit": float(c.max_daily_loss), "baseline_pnl": new_baseline})
        state.autonomous_daily_loss_limit = float(c.max_daily_loss)
        state.autonomous_mode = True
        state.daily_loss_baseline = new_baseline
        state.kill_switch = False
        return {"autonomous_mode": True, "max_daily_loss": state.autonomous_daily_loss_limit,
                "message": "Autonomous paper-trading permission enabled within today's approved loss limit."}
    state.autonomous_mode = False
    record_event("AUTONOMY_DISABLED", {})
    return {"autonomous_mode": False, "message": "Autonomous mode disabled."}

@app.post("/api/bot/mode")
def set_bot_mode(m: BotModeUpdate):
    state.reset_daily_counters_if_needed()
    if m.mode == "full":
        if not state.bot_enabled:
            raise HTTPException(409, "Start the agent first.")
        if m.max_daily_loss is None:
            raise HTTPException(400, "Enter a daily loss limit for full autonomy.")
        if state.daily_loss_lock:
            raise HTTPException(409, "Daily loss lock is active. Reset it before enabling full autonomy.")
        if not readiness()["ready"]:
            raise HTTPException(409, "System is not READY. Update global intelligence and market feed first.")
        state.operating_mode = "FULL"
        state.autonomous_mode = True
        state.autonomous_daily_loss_limit = float(m.max_daily_loss)
        state.daily_loss_baseline = current_daily_pnl(state)
        state.kill_switch = False
        record_event("OPERATING_MODE_CHANGED", {"mode": "FULL", "max_daily_loss": float(m.max_daily_loss)})
        return {"operating_mode": "FULL", "autonomous_mode": True, "max_daily_loss": state.autonomous_daily_loss_limit}
    state.operating_mode = "SEMI"
    state.autonomous_mode = False
    record_event("OPERATING_MODE_CHANGED", {"mode": "SEMI"})
    return {"operating_mode": "SEMI", "autonomous_mode": False}

@app.post("/api/execution-mode")
def set_execution_mode(m: ExecutionModeUpdate, request: Request):
    if m.mode == "LIVE_SELECTED":
        auth.require_recent_mfa(request)
        state.execution_mode = "LIVE_SELECTED"
        record_event("EXECUTION_MODE_SET", {"mode": "LIVE_SELECTED", "note": "Label only: this engine has no real orders"})
        return {"execution_mode": "LIVE_SELECTED", "note": "This engine stays on paper. Real orders are in the Stocks tab."}
    state.execution_mode = "PAPER"
    record_event("EXECUTION_MODE_SET", {"mode": "PAPER"})
    return {"execution_mode": "PAPER"}

@app.post("/api/kill-switch")
def kill():
    state.kill_switch = True
    state.autonomous_mode = False
    try:
        try:
            stocks_api.emergency_halt()
        finally:
            scanner_api.emergency_halt()
    finally:
        record_event("EMERGENCY_KILL_SWITCH", {"reason": "user_action"})
    return {"kill_switch": True, "autonomous_mode": False,
            "message": "Kill switch engaged. All new order submissions blocked."}

INTEL_QUERIES = [
    "Nifty Sensex market outlook today", "India stock market FII DII flows today", "RBI policy rupee dollar INR today",
    "crude oil Brent price geopolitics today", "US Fed rates Wall Street overnight", "Asian markets Gift Nifty today",
    "geopolitical conflict sanctions shipping markets", "India sector news banks IT pharma energy today",
]

def _research_brief(task: str, queries: list[str], extra: str = "", time_range: str = "day"):
    """SearXNG evidence -> LLM synthesis. Falls back to a plain sources digest if no LLM key."""
    got = searxng.gather(queries, time_range=time_range)
    if not got["sources"]:
        raise HTTPException(502, "SearXNG returned no results (" + "; ".join(got["errors"][:2]) + "). Is the trabot-searxng container up on SEARXNG_URL?")
    text = searxng.format_sources(got["sources"])
    if llm.provider():
        body = llm.synthesize(task, text, extra)
        mode = "SYNTHESISED"
    else:
        body = "LLM not configured (set NVIDIA_API_KEY). Raw SearXNG evidence only:\n\n" + text
        mode = "SOURCES_ONLY"
    return body, got, mode

@app.post("/api/intelligence/refresh")
def refresh_intelligence(req: IntelligenceRefresh):
    state.intelligence_status = "UPDATING"
    task = ("Prepare a timestamped global-to-India market intelligence brief for the current trading session: "
            "geopolitics & sanctions, commodities (crude, gold, metals), US/Europe/Asia markets, rates/dollar/INR, "
            "India policy/flows/results, and sector transmission to Indian equities. For each material item give the "
            "source ref, what happened, transmission channel to India, and what would invalidate it.")
    try:
        body, got, mode = _research_brief(task, INTEL_QUERIES, req.extra_context)
        state.intelligence = body
        state.intelligence_updated_at = datetime.now(timezone.utc).isoformat()
        state.intelligence_status = "UPDATED" if mode == "SYNTHESISED" else "SOURCES_ONLY"
        state.last_error = None
        record_event("GLOBAL_INTELLIGENCE_BRIEF", {"brief": body, "model": llm.model_name(), "mode": mode,
                     "sources": [{"ref": x["ref"], "url": x["url"], "published": x["published"]} for x in got["sources"]],
                     "updated_at": state.intelligence_updated_at})
        return {"status": state.intelligence_status, "updated_at": state.intelligence_updated_at,
                "brief": body, "sources": got["sources"], "readiness": readiness()}
    except HTTPException as e:
        state.intelligence_status = "ERROR"; state.last_error = str(e.detail); raise
    except Exception as e:
        state.intelligence_status = "ERROR"; state.last_error = str(e)
        raise HTTPException(502, f"Global intelligence refresh failed: {e}")

@app.get("/api/intelligence/latest")
def latest_intelligence():
    return {"status":state.intelligence_status, "updated_at":state.intelligence_updated_at,
            "brief":state.intelligence, "readiness":readiness()}

@app.post("/api/market/connect")
def connect_market(payload: dict):
    try:
        keys = payload.get("instrument_keys", [])
        if (not isinstance(keys, list) or not 1 <= len(keys) <= 100
                or not all(isinstance(k, str) and 0 < len(k) <= 100 for k in keys)):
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
    asset_label = {"both": "equities, commodities and currencies", "equities": "equities",
                   "commodities": "commodities", "currencies": "currencies/FX"}.get(req.asset_class, req.asset_class)
    focus = " ".join(x for x in (req.instruments, req.region) if x).strip() or "India"
    queries = [f"{focus} {req.question[:80]}", f"{focus} news today", f"{focus} outlook {req.horizon}",
               f"{focus} technical analysis support resistance"]
    if req.asset_class in ("both", "commodities"):
        queries.append(f"{focus} commodity crude gold price today")
    if req.asset_class in ("both", "currencies"):
        queries.append(f"{focus} USD INR currency today")
    task = (f"Scope: {asset_label} | Region: {req.region or 'India'} | Instruments: {req.instruments or 'n/a'} | "
            f"Horizon: {req.horizon}\nQuestion: {req.question}")
    try:
        body, got, mode = _research_brief(task, queries, "User context:\n" + req.market_context,
                                          "day" if req.horizon == "intraday" else "week")
        record_event("AD_HOC_AI_RESEARCH", {"question": req.question, "asset_class": req.asset_class,
                     "instruments": req.instruments, "horizon": req.horizon, "response": body, "mode": mode,
                     "model": llm.model_name(), "source_urls": [x["url"] for x in got["sources"]]})
        return {"research": body, "model": llm.model_name(), "mode": mode, "sources": got["sources"],
                "retrieved_at": got["retrieved_at"], "errors": got["errors"]}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"Research request failed: {e}")

@app.get("/api/research/health")
def research_health():
    try:
        n = len(searxng.search("nifty", 3, None))
        sx = {"ok": n > 0, "results": n}
    except Exception as e:
        sx = {"ok": False, "error": str(e)}
    return {"searxng": sx, "llm_provider": llm.provider(), "llm_model": llm.model_name()}

class OptionsRequest(StrictModel):
    underlying: str = "NIFTY"
    expiry: str | None = None            # YYYY-MM-DD; default = nearest expiry >= 2 days out
    view: str = "auto"                   # auto | bullish | bearish | neutral | volatile
    lots: int = Field(default=1, ge=1, le=50)
    max_risk: float | None = None        # ₹ per structure; default = configured max risk per trade
    min_oi: int = 1000
    max_spread_pct: float = 6.0
    min_pop: float = 0.30
    lot_size: int | None = None
    chain: list[dict] | None = None      # optional manual chain (testing / offline)
    spot: float | None = None
    dte_days: float | None = None

@app.post("/api/options/analyze")
async def options_analyze(req: OptionsRequest):
    """Rank defined-risk options structures for a view. Analysis only — never places orders."""
    from . import options as opt
    from .upstox import INDEX_KEYS, option_chain, option_expiries
    chain, spot, lot, dte, expiry = req.chain, req.spot, req.lot_size, req.dte_days, req.expiry
    if chain is None:
        try:
            key = req.underlying
            if key.upper() not in INDEX_KEYS:
                key = (await _asyncio.to_thread(scanner_api.underlyings)).get(key.upper())
                if not key:
                    raise RuntimeError(f"NSE has no options on {req.underlying}.")
            exps, lot_api = await option_expiries(key)
            lot = lot or lot_api
            today = datetime.now(timezone.utc).date()
            if not expiry:
                expiry = next((e for e in exps if (date.fromisoformat(e) - today).days >= 2), None)
            if not expiry:
                raise RuntimeError("No usable expiry returned by Upstox.")
            chain, spot = await option_chain(key, expiry)
            dte = (date.fromisoformat(expiry) - today).days + 0.5
        except Exception as e:
            raise HTTPException(503, f"Option chain unavailable: {e}")
    if not (chain and spot and lot and dte is not None):
        raise HTTPException(400, "Need chain, spot, lot_size and dte_days.")
    view, conviction, why = req.view, 0.0, "user-specified view"
    if view == "auto":
        sym = req.underlying.upper()
        series = next((v for k, v in state.tick_history.items() if sym in k.upper().replace(" ", "")), [])
        det = opt.view_from_prices([h["ltp"] for h in series])
        view, conviction, why = det["view"], det["conviction"], det["reason"]
    max_risk = req.max_risk if req.max_risk is not None else float(state.cfg_max_risk_per_trade)
    res = opt.analyze(chain, float(spot), float(dte), int(lot), view, conviction, max_risk, req.lots,
                      req.min_oi, req.max_spread_pct, req.min_pop)
    res.update({"underlying": req.underlying, "expiry": expiry, "view_reason": why, "max_risk_budget": max_risk})
    record_event("OPTIONS_ANALYSIS", {"underlying": req.underlying, "expiry": expiry, "view": view,
                 "top": [{"strategy": r["strategy"], "ev": r["ev"], "max_loss": r["max_loss"]} for r in res["results"][:3]]})
    return res

class BacktestRequest(StrictModel):
    symbols: list[str] = Field(default=["RELIANCE", "HDFCBANK", "INFY"], max_length=50)   # NSE_EQ symbols; instrument keys looked up by caller if needed
    instrument_keys: dict[str, str] = {}                     # optional symbol -> "NSE_EQ|INE..." key
    from_date: str | None = None
    to_date: str | None = None
    interval: str = "1minute"
    strategy: str = "ALL"
    capital: float = 100000
    slippage_bps: float = 2.0
    max_trades_per_day: int = 5
    candles: dict[str, list[list]] | None = None            # offline: {SYM: [[ts,o,h,l,c,v],...]}

@app.post("/api/backtest/run")
async def backtest_run(req: BacktestRequest):
    """Replay live strategy code on history. Simulation only; results are not predictive."""
    import asyncio
    from . import backtest as bt
    from .upstox import historical_candles
    data = {}
    if req.candles:
        data = {k: [tuple(r) for r in v] for k, v in req.candles.items()}
    else:
        today = datetime.now(timezone.utc).date()
        to_d = req.to_date or today.isoformat()
        from_d = req.from_date or (today - timedelta(days=25)).isoformat()
        missing = [x for x in req.symbols if x not in req.instrument_keys]
        if missing:
            raise HTTPException(400, f"Supply instrument_keys (Upstox ISIN keys, e.g. NSE_EQ|INE002A01018) for: {missing}, or pass candles inline.")
        try:
            for sym in req.symbols:
                data[sym] = await historical_candles(req.instrument_keys[sym], req.interval, from_d, to_d)
        except ValueError as e:
            raise HTTPException(400, str(e))
        except Exception as e:
            raise HTTPException(503, f"Historical data unavailable: {e}")
    if not any(data.values()):
        raise HTTPException(400, "No candles to test.")
    res = await asyncio.to_thread(bt.run, data, req.strategy, req.capital, None, req.slippage_bps, req.max_trades_per_day)
    record_event("BACKTEST_RUN", {"params": res["params"], "overall": res["overall"]})
    return res

@app.post("/api/orders/paper")
@one_order_at_a_time
def paper_order(s: Signal):
    state.reset_daily_counters_if_needed()
    if not state.bot_enabled:
        raise HTTPException(403, "Bot is OFF.")
    if state.kill_switch:
        raise HTTPException(403, "Kill switch active.")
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
        risk = validate(s,state.approval,state.ticks,state.orders,current_daily_pnl(state),
                        state.cfg_max_open_positions,state.cfg_entry_tolerance_pct,state.cfg_stale_tick_seconds)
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
    pct = stocks_api.desk().settings.max_stop_loss_pct
    return [{**o, "stop_now": round(stop_loss.level(o, pct), 2)} if o.get("status") == "OPEN" else o for o in state.orders]


@app.patch("/api/orders/{signal_id}")
@one_order_at_a_time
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
            "orders_today":len(state.orders),"mode":"PAPER"}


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


@app.get("/api/approval")
def get_approval():
    if not state.approval:
        return {"active": False}
    exp = state.approval.get("expires_at","")
    expired = datetime.fromisoformat(exp.replace("Z","+00:00")) < datetime.now(timezone.utc) if exp else True
    return {"active": not expired, "approval": state.approval}

@app.post("/api/approval/session")
def create_session_approval(req: SessionApprovalRequest):
    state.reset_daily_counters_if_needed()
    from datetime import timedelta
    expires_at = (datetime.now(timezone.utc) + timedelta(hours=req.hours_valid)).isoformat()
    import uuid as _uuid
    approval = {
        "session_id": f"session-{_uuid.uuid4().hex[:12]}",
        "symbols": [s.strip().upper() for s in req.symbols],
        "max_risk_per_trade": req.max_risk_per_trade,
        "max_daily_loss": req.max_daily_loss,
        "max_trades": req.max_trades,
        "expires_at": expires_at,
    }
    record_event("SESSION_APPROVAL_CREATED", approval)
    state.approval = approval
    return {"active": True, "approval": approval}

@app.delete("/api/approval/session")
def revoke_session_approval():
    state.approval = None
    record_event("SESSION_APPROVAL_REVOKED", {})
    return {"active": False}

@app.get("/api/strategy/config")
def get_strategy_config():
    return {
        "strategy_enabled": state.strategy_enabled,
        "strategy_name": state.strategy_name,
        "orb_minutes": state.orb_minutes,
        "orb_breakout_pct": state.orb_breakout_pct,
        "orb_stop_pct": state.orb_stop_pct,
        "vwap_deviation_pct": state.vwap_deviation_pct,
        "rsi_period": state.rsi_period,
        "rsi_oversold": state.rsi_oversold,
        "rsi_overbought": state.rsi_overbought,
        "rsi_stop_pct": state.rsi_stop_pct,
        "ema_fast": state.ema_fast,
        "ema_slow": state.ema_slow,
        "momentum_stop_pct": state.momentum_stop_pct,
        "risk_reward_ratio": state.risk_reward_ratio,
        "position_size_pct": state.position_size_pct,
        "max_tick_history": state.max_tick_history,
        "entry_tolerance_pct": state.cfg_entry_tolerance_pct,
        "stale_tick_seconds": state.cfg_stale_tick_seconds,
    }

@app.patch("/api/strategy/config")
def patch_strategy_config(p: StrategyConfigPatch):
    changes = p.model_dump(exclude_none=True)
    for k, v in changes.items():
        if k == "entry_tolerance_pct":
            state.cfg_entry_tolerance_pct = v
        elif k == "stale_tick_seconds":
            state.cfg_stale_tick_seconds = v
        else:
            setattr(state, k, v)
    record_event("STRATEGY_CONFIG_UPDATED", changes)
    return get_strategy_config()

@app.get("/api/config")
def get_config():
    return {
        "starting_capital": state.cfg_starting_capital,
        "max_risk_per_trade": state.cfg_max_risk_per_trade,
        "max_trades_per_day": state.cfg_max_trades_per_day,
        "max_open_positions": state.cfg_max_open_positions,
    }

@app.patch("/api/config")
def patch_config(c: ConfigPatch):
    if c.starting_capital is not None: state.cfg_starting_capital = c.starting_capital
    if c.max_risk_per_trade is not None: state.cfg_max_risk_per_trade = c.max_risk_per_trade
    if c.max_trades_per_day is not None: state.cfg_max_trades_per_day = c.max_trades_per_day
    if c.max_open_positions is not None: state.cfg_max_open_positions = c.max_open_positions
    record_event("RUNTIME_CONFIG_UPDATED", get_config())
    return get_config()

@app.post("/api/kill-switch/reset")
def kill_switch_reset():
    """Release only. The agent and autonomous mode stay as they are, and a halted stock desk stays halted."""
    record_event("KILL_SWITCH_RELEASED", {"bot_enabled": state.bot_enabled})
    state.kill_switch = False
    return {"kill_switch": False, "message": "Kill switch released. " + (
        "Autonomous mode stays off until you turn it on." if state.bot_enabled else "The agent is still off until you start it.")}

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
    # A leading quote stops Excel and Sheets from running a cell as a formula.
    w.writerows({k: "'" + v if isinstance(v, str) and v[:1] in "=+-@\t\r" and v else v
                 for k, v in row.items()} for row in rows)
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
def upstox_login(request: Request):
    state_value=secrets.token_urlsafe(24)
    for old in [k for k, (expiry, _) in oauth_states.items() if expiry < time.time()]:
        oauth_states.pop(old, None)
    oauth_states[state_value]=(time.time()+600, request.state.session["token_hash"])
    try:
        return {"authorization_url":upstox.login_url(state_value),"state":state_value}
    except Exception as e:
        raise HTTPException(400,str(e))

@app.get("/api/broker/upstox/callback")
async def upstox_callback(request: Request, code: str, state_value: str = None, state: str = None):
    received_state = state or state_value
    expiry, owner = oauth_states.pop(received_state, (0, None))
    if expiry < time.time() or owner != request.state.session["token_hash"]:
        raise HTTPException(400,"Invalid or expired OAuth state.")
    try:
        result=await upstox.exchange_code(code)
        stocks_api.save_broker_login(result.get("access_token"))
    except Exception:
        raise HTTPException(400,"The Upstox login failed. Go back to Trabot and try again.")
    # The token is stored on the server and never shown or returned.
    return HTMLResponse("<!doctype html><meta name=viewport content='width=device-width'><title>Trabot</title>"
                        "<p>Upstox is connected until 3:30 AM India time. You can close this page and go back to Trabot.</p>")

@app.post("/api/orders/upstox-sandbox")
async def upstox_sandbox_order(s: Signal):
    if not state.bot_enabled or state.kill_switch:
        raise HTTPException(403,"Bot is OFF or kill switch is active.")
    if UPSTOX_MODE != "sandbox":
        raise HTTPException(403,"Set UPSTOX_MODE=sandbox.")
    reserved=None
    try:
        import hashlib
        with state.order_lock:
            risk=validate(s,state.approval,state.ticks,state.orders,current_daily_pnl(state),
                          state.cfg_max_open_positions,state.cfg_entry_tolerance_pct,state.cfg_stale_tick_seconds)
            if any(o.get("signal_id")==s.signal_id for o in state.orders):
                raise ValueError("Duplicate signal_id.")
            # Count the order before waiting for the broker, so parallel requests see it.
            reserved={**s.model_dump(),"status":"SENDING_TO_UPSTOX_SANDBOX","mode":"UPSTOX_SANDBOX","risk":risk,
                      "created_at":datetime.now(timezone.utc).isoformat()}
            state.orders.append(reserved)
        record_event("BROKER_ORDER_INTENT", {"signal": s.model_dump(), "risk": risk, "broker": "UPSTOX_SANDBOX"}, entity_id=s.signal_id)
        result=await upstox.place_order({"quantity":s.quantity,"product":s.product,
            "limit_price":s.entry,"order_type":"LIMIT","side":s.side,
            "instrument_token":s.instrument_token,"tag":hashlib.sha256(s.signal_id.encode()).hexdigest()[:16]},sandbox=True)
        reserved.update(status="SUBMITTED_TO_UPSTOX_SANDBOX", broker_response=result)
        record_event("BROKER_ORDER_ACKNOWLEDGED", {"record": reserved}, entity_id=s.signal_id)
        return {"accepted":True,"mode":"UPSTOX_SANDBOX","risk_rupees":risk,"broker_response":result}
    except Exception as e:
        if reserved and "broker_response" not in reserved:
            state.orders.remove(reserved)
        try: record_event("BROKER_ORDER_FAILED", {"signal": s.model_dump(), "reason": str(e)}, entity_id=s.signal_id)
        except Exception: pass
        raise HTTPException(400,str(e))

@app.post("/api/orders/live")
async def live_order(s: Signal):
    if not LIVE_TRADING_ENABLED or not LIVE_TRADING_ACK or UPSTOX_MODE != "live":
        raise HTTPException(403,"Live execution disabled. Complete broker onboarding, compliance and explicit local activation.")
    raise HTTPException(501,"This engine can't place real orders. Only the stock desk can, from the Stocks tab.")

app.include_router(auth.router)
# Added last so it runs first: nothing above is reached without a session.
app.add_middleware(SecurityMiddleware)
