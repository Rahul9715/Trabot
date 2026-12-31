import secrets
import time
from datetime import datetime, timezone, date
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import Field
from .schemas import ResearchRequest, StrictModel
from .state import state
from .upstox import UpstoxClient
from .feed import feed
from . import auth, keeper, llm, searxng
from .security import SecurityMiddleware
from .config import AI_WEB_SEARCH_ENABLED
from .audit import init_audit, record_event, list_events, verify_chain
from . import decisions, history, setups
from .scanner import api as scanner_api
from .stocks import api as stocks_api

from contextlib import asynccontextmanager
import asyncio as _asyncio

@asynccontextmanager
async def _lifespan(app):
    auth.announce_setup()
    helper = keeper.Keeper(lambda: refresh_intelligence(IntelligenceRefresh()))
    helper.start()
    setups.start_paper()
    stocks_api.start()
    scanner_api.start()
    yield
    await _asyncio.to_thread(scanner_api.stop)
    await _asyncio.to_thread(stocks_api.stop)
    await _asyncio.to_thread(helper.stop)

app = FastAPI(title="NSE AI Trading Platform", version="2.1.0", lifespan=_lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
init_audit()
app.include_router(stocks_api.router)
app.include_router(scanner_api.router)
app.include_router(decisions.router)
app.include_router(history.router)
app.include_router(setups.router)
upstox = UpstoxClient()
oauth_states: dict[str, tuple[float, str]] = {}   # state -> (expiry, session that asked)

class IntelligenceRefresh(StrictModel):
    extra_context: str = Field(default="", max_length=5000)

# These stop trading or sell, so they must work even when nothing can be recorded. Where one of them
# can also start something, its own route records that first and fails if it can't.
_WORKS_WITHOUT_AUDIT = {("POST", "/api/kill-switch"),
                        ("POST", "/api/stocks/halt"), ("POST", "/api/stocks/switch"), ("POST", "/api/stocks/live/off"),
                        ("POST", "/api/stocks/live/ask-first"),
                        ("POST", "/api/stocks/stops"),   # turning stops off records that first, or fails
                        ("POST", "/api/scanner/halt"), ("POST", "/api/scanner/switch")}

def works_without_audit(method: str, path: str) -> bool:
    return (method, path) in _WORKS_WITHOUT_AUDIT or (
        method == "POST" and path.startswith(("/api/stocks/positions/", "/api/scanner/trades/")) and path.endswith("/close"))

_AUDIT_SKIP_GET = {"/api/status", "/api/market/latest", "/api/intelligence/latest", "/api/stocks/overview",
                   "/api/stocks/score", "/api/scanner/overview", "/api/decisions", "/api/decisions/latest", "/api/history", "/api/setups"}
@app.middleware("http")
async def audit_api_requests(request, call_next):
    path = request.url.path
    method = request.method
    is_write = method in ("POST", "PUT", "PATCH", "DELETE")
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
            pass   # the action is done, and its own event was recorded or refused
    return response

@app.get("/api/health")
def health():
    """Open without a login, for uptime checks. Keep account and trading details out of it."""
    return {"status": "ok", "mode": "paper",
            "stock_engine_age_seconds": stocks_api.heartbeat_ages(),
            "scanner_age_seconds": scanner_api.heartbeat_ages()}

def _desks(books: list[str]) -> list[dict]:
    """Every desk that trades, and whether it may open new trades."""
    rows = [("STOCKS", b, stocks_api.live_desk() if b == "LIVE" else stocks_api.desk()) for b in books]
    return [{"id": name, "book": book, "on": d.is_on, "halted": d.halted}
            for name, book, d in [*rows, ("SCANNER", "PAPER", scanner_api.scanner())]]

@app.get("/api/status")
def status():
    live, stops = stocks_api.live_markets(), stocks_api.stop_losses()   # stops: one entry per stock book in use
    return {
        "live_orders_enabled": bool(live), "live_markets": live,
        "desks": _desks([s["book"] for s in stops]), "stop_losses": stops,
        "feed": keeper.feed_status(datetime.now(timezone.utc)), "last_feed_at": state.last_feed_at,
        "ai_provider": llm.provider(), "ai_model": llm.model_name(), "web_search": AI_WEB_SEARCH_ENABLED,
        "intelligence_status": state.intelligence_status, "intelligence_updated_at": state.intelligence_updated_at,
        "last_error": state.last_error,
    }

@app.post("/api/kill-switch")
def kill():
    """Halt every desk. Each one stays halted, through restarts too, until its own halt is cleared."""
    try:
        try:
            stocks_api.emergency_halt()
        finally:
            scanner_api.emergency_halt()
    finally:
        record_event("EMERGENCY_KILL_SWITCH", {"reason": "user_action"})
    return {"halted": True, "message": "Everything is halted. No new trades will be opened, on paper or with real money."}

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
                "brief": body, "sources": got["sources"]}
    except HTTPException as e:
        state.intelligence_status = "ERROR"; state.last_error = str(e.detail); raise
    except Exception as e:
        state.intelligence_status = "ERROR"; state.last_error = str(e)
        raise HTTPException(502, f"Global intelligence refresh failed: {e}")

@app.get("/api/intelligence/latest")
def latest_intelligence():
    return {"status":state.intelligence_status, "updated_at":state.intelligence_updated_at,
            "brief":state.intelligence}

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
                                "last_feed_at":state.last_feed_at})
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
    max_risk: float | None = Field(default=None, gt=0)  # ₹ per structure; default = the Scanner's options limit
    min_oi: int = 1000
    max_spread_pct: float = 6.0
    min_pop: float = Field(default=0.40, ge=0, le=1)
    lot_size: int | None = None
    chain: list[dict] | None = None      # optional manual chain (testing / offline)
    spot: float | None = None
    dte_days: float | None = None

@app.post("/api/options/analyze")
async def options_analyze(req: OptionsRequest):
    """Rank defined-risk options structures for a view. Analysis only — never places orders."""
    from . import options as opt
    from .upstox import INDEX_KEYS, option_chain, option_expiries
    if req.chain is None:
        setups.remember_analyser(req.lots, req.max_risk, req.min_pop)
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
    max_risk = req.max_risk if req.max_risk is not None else float(scanner_api.scanner().settings.OPTIONS.risk_per_trade)
    res = opt.analyze(chain, float(spot), float(dte), int(lot), view, conviction, max_risk, req.lots,
                      req.min_oi, req.max_spread_pct, req.min_pop)
    res.update({"underlying": req.underlying, "expiry": expiry, "view_reason": why, "max_risk_budget": max_risk})
    record_event("OPTIONS_ANALYSIS", {"underlying": req.underlying, "expiry": expiry, "view": view,
                 "top": [{"strategy": r["strategy"], "ev": r["ev"], "max_loss": r["max_loss"]} for r in res["results"][:3]]})
    return res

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

app.include_router(auth.router)
# Added last so it runs first: nothing above is reached without a session.
app.add_middleware(SecurityMiddleware)
