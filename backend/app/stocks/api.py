"""HTTP routes for the stock desk.

There are two books, paper and real, each with its own database. Routes work on the book given by
?book=, or on the one that is switched on. Whatever turns on real money or loosens its limits lives
under /live and needs a recent authenticator code. Stopping, halting and selling never do.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, ValidationError

from .. import config
from ..friendly import sentence
from .broker import BrokerSession, UpstoxBroker
from .data import AlpacaUS, FrankfurterFx, UpstoxIndia
from .engine import Desk, DeskError
from .live import SCHEMA as LIVE_SCHEMA, LiveDesk
from .markets import MARKETS, CalendarError
from .runner import Runner
from .score import score
from .store import Store
from .strategies import STRATEGIES

router = APIRouter(prefix="/api/stocks", tags=["stocks"])
_desk: Desk | None = None
_live: LiveDesk | None = None
_runners: list[Runner] = []
_init = threading.RLock()
Book = Literal["PAPER", "LIVE"]

try:
    from ..auth import require_recent_mfa
except ModuleNotFoundError as e:
    if e.name != "app.auth":
        raise

    def require_recent_mfa():
        raise HTTPException(403, "Real money needs the authenticator login, which isn't installed.")


def desk() -> Desk:
    """The paper desk."""
    global _desk
    with _init:
        if _desk is None:
            _desk = Desk(Store(config.STOCKS_DB_PATH),
                         {"IN": UpstoxIndia(config.UPSTOX_ANALYTICS_TOKEN),
                          "US": AlpacaUS(config.ALPACA_API_KEY_ID, config.ALPACA_API_SECRET_KEY)},
                         FrankfurterFx())
        return _desk


def live_desk() -> LiveDesk:
    global _live
    with _init:
        if _live is None:
            paper = desk()
            _live = LiveDesk(Store(config.STOCKS_LIVE_DB_PATH, LIVE_SCHEMA), paper,
                             UpstoxBroker(BrokerSession(config.UPSTOX_SESSION_PATH)), config.LIVE_TRADING_ENABLED,
                             config.LIVE_MAX_ORDER_INR, config.LIVE_MAX_BUYS_PER_DAY)
        return _live


def _book(book: Book | None) -> Desk:
    live = live_desk()
    return live if book == "LIVE" or (book is None and live.active) else desk()


def live_markets() -> list[str]:
    return [code for code in MARKETS if live_desk().live_in(code)]


def save_broker_login(token: str) -> None:
    live_desk().broker.session.save(token)


def start() -> None:
    if config.STOCKS_ENGINE_ENABLED:
        _runners[:] = [Runner(live_desk()), Runner(desk())]
        for runner in _runners:
            runner.start()


def stop() -> None:
    for runner in _runners:
        runner.stop()


def heartbeat_ages() -> dict[str, int | None]:
    """Seconds since each market's engines last ran, for the paper or real engine that is further behind.

    None until one has run; empty if the engine is off.
    """
    if not config.STOCKS_ENGINE_ENABLED:
        return {}
    ages = {}
    for code in MARKETS:
        beats = [(d.clock(), d.store.get(f"heartbeat:{code}")) for d in (desk(), live_desk())]
        ages[code] = max((int((now - datetime.fromisoformat(b)).total_seconds()) for now, b in beats if b),
                         default=None)
    return ages


def stop_losses() -> list[dict]:
    """The stop-loss settings of each book for the dashboard. The real one is listed once real money is in use."""
    live = live_desk()
    books = [desk()] + ([live] if live.active or live.store.one("SELECT 1 FROM positions") else [])
    return [{"book": d.book, "off_until": d.stops_off_until, "max_pct": d.settings.max_stop_loss_pct,
             "target_r": d.settings.target_r} for d in books]


def emergency_halt() -> None:
    """Called by the dashboard's emergency kill switch. Halts both books, real money first."""
    try:
        live_desk().halt("Emergency kill switch pressed")
    finally:
        desk().halt("Emergency kill switch pressed")


def _do(action):
    try:
        return action()
    except DeskError as e:
        raise HTTPException(409, str(e))
    except ValidationError as e:
        raise HTTPException(422, sentence(e))
    except ValueError as e:
        raise HTTPException(422, str(e))


def _market_view(d: Desk, code: str) -> dict:
    m, now = MARKETS[code], d.clock()
    day = m.local_date(now).isoformat()
    view = {"code": code, "name": m.name, "is_open": False, "opens_at": None, "closes_at": None}
    try:
        current = m.current_session(now)
        if current:
            view.update(is_open=True, closes_at=current.close.isoformat())
        else:
            view["opens_at"] = m.next_session(m.last_completed(now).day).open.isoformat()
    except CalendarError:
        pass  # the engine raises the alert
    scan = d.store.one("SELECT * FROM scans WHERE market=? ORDER BY session_day DESC LIMIT 1", code)
    try:
        view["choice"] = d.choice_view(code) if d.settings.market(code).strategy == "AUTO" else None
    except CalendarError:
        view["choice"] = None
    return {**view, "account": d.account(code), "day_pnl": d.day_pnl(code, day),
            "locked_today": d.store.get(f"lock:{code}") == day,
            "heartbeat": d.store.get(f"heartbeat:{code}"),
            "last_scan": {**json.loads(scan["result"]), "day": scan["session_day"]} if scan else None}


def _live_view(d: LiveDesk) -> dict:
    s = d.store
    return {"active": d.active, "allowed": d.allowed, "blockers": d.blockers(), "halted": d.halted,
            "login_until": d.broker.session.expires,
            "markets": {c: {"active": d.live_in(c), "used": bool(s.get(f"limits:{c}")), "positions": s.one(
                "SELECT COUNT(*) n FROM positions WHERE market=?", c)["n"]} for c in MARKETS},
            "max_order_inr": d.max_order_inr, "max_buys_per_day": d.max_buys_per_day,
            "alerts": s.one("SELECT COUNT(*) n FROM alerts WHERE level='ERROR'")["n"],
            "broker_orders": s.all(
                "SELECT id, market, symbol, side, qty, limit_price, status, filled_qty, average_price, message, "
                "created_at, EXISTS (SELECT 1 FROM alerts a WHERE a.code='stuck:'||broker_orders.id) needs_input "
                "FROM broker_orders ORDER BY created_at DESC LIMIT 30")}


@router.get("/overview")
def overview(book: Book | None = None):
    d, live = _book(book), live_desk()
    s = d.store
    return {"mode": d.book, "live": _live_view(live), "on": d.is_on, "halted": d.halted, "most_drawdown": d.most_drawdown(), "settings": d.settings.model_dump(),
            "strategies": {"AUTO": "Automatic: Trabot chooses, or stays in cash", **{k: v.label for k, v in STRATEGIES.items()}},
            "fx": s.get("fx"), "total_pnl_inr": d.total_pnl(), "currency_pnl_inr": d.currency_pnl(),
            "markets": [_market_view(d, c) for c in MARKETS],
            "stops_off_until": d.stops_off_until,
            "positions": [{**p, "stop": d.stop_price(p), "at_broker": d.at_broker(p), "net_now": d.net_now(p)} for p in s.all("SELECT * FROM positions ORDER BY market, symbol")],
            "orders": s.all("SELECT * FROM orders WHERE side='BUY' ORDER BY session_day DESC, rowid LIMIT 40"),
            "trades": s.all("SELECT * FROM trades ORDER BY id DESC LIMIT 50"),
            "alerts": s.all("SELECT * FROM alerts ORDER BY level, since"),
            "server_time": datetime.now().astimezone().isoformat()}


@router.get("/score")
def scores():
    return {"markets": [score(desk().store, c) for c in MARKETS]}


class Switch(BaseModel):
    on: bool


class Decision(BaseModel):
    approve: bool


class Split(BaseModel):
    ratio: float = Field(gt=0)


class Outcome(BaseModel):
    filled: float = Field(ge=0, allow_inf_nan=False)
    price: float = Field(default=0, ge=0, allow_inf_nan=False)


class GoLive(BaseModel):
    market: Literal["IN", "US"]
    confirm: str


@router.post("/switch")
def switch(body: Switch, book: Book | None = None):
    d = _book(book)
    if body.on and d.book == "LIVE":
        raise HTTPException(403, "Use the real-money switch.")
    _do(lambda: d.switch(body.on))
    return {"on": d.is_on}


@router.post("/stops")
def stops(body: Switch, book: Book | None = None):
    d = _book(book)
    if not body.on and d.book == "LIVE":
        raise HTTPException(403, "Use /live/stops-off, which needs an authenticator code.")
    d.set_stops(body.on)
    return {"off_until": d.stops_off_until}


@router.patch("/settings")
def patch_settings(changes: dict):
    """Paper limits. Real-money limits are changed under /live/settings."""
    return _do(lambda: desk().update_settings(changes)).model_dump()


@router.post("/halt")
def halt(book: Book | None = None):
    d = _book(book)
    d.halt("Halted by you")
    return {"halted": d.halted}


@router.post("/halt/clear")
def clear_halt():
    _do(desk().clear_halt)
    return {"halted": None}


@router.post("/orders/{order_id}/decision")
def decide(order_id: str, body: Decision, book: Book | None = None):
    return _do(lambda: _book(book).decide(order_id, body.approve))


@router.post("/positions/{market}/{symbol}/close")
def close_position(market: str, symbol: str, book: Book | None = None):
    _do(lambda: _book(book).request_close(market, symbol))
    return {"requested": True}


@router.post("/positions/{market}/{symbol}/split")
def resolve_split(market: str, symbol: str, body: Split):
    """Paper positions only. Real ones are corrected under /live."""
    _do(lambda: desk().resolve_split(market, symbol, body.ratio))
    return {"resolved": True}


# ── real money ──────────────────────────────────────────────────────────────

@router.post("/live/off")
def live_off(market: Literal["IN", "US"] | None = None):
    """Back to paper in one market, or in both. Open real positions keep their stops."""
    live_desk().go_paper(market)
    return {"live_markets": live_markets()}


@router.post("/live/on", dependencies=[Depends(require_recent_mfa)])
def live_on(body: GoLive):
    if body.confirm != "REAL MONEY":
        raise HTTPException(422, "Type REAL MONEY to confirm.")
    _do(lambda: live_desk().go_live(body.market))
    return {"live_markets": live_markets()}


@router.post("/live/switch-on", dependencies=[Depends(require_recent_mfa)])
def live_switch_on():
    """Allow new real trades again after they were turned off, without leaving real-money mode."""
    _do(lambda: live_desk().switch(True))
    return {"on": True}


@router.post("/live/stops-off", dependencies=[Depends(require_recent_mfa)])
def live_stops_off():
    """Real positions have no stop-loss until 8 AM India time, or until stops are turned on again."""
    live_desk().set_stops(False)
    return {"off_until": live_desk().stops_off_until}


@router.patch("/live/settings", dependencies=[Depends(require_recent_mfa)])
def live_settings(changes: dict):
    return _do(lambda: live_desk().update_settings(changes)).model_dump()


@router.post("/live/ask-first")
def live_ask_first():
    """Approval mode for real money."""
    _do(live_desk().ask_first)
    return {"mode": "SEMI"}


@router.post("/live/halt/clear", dependencies=[Depends(require_recent_mfa)])
def live_clear_halt():
    _do(live_desk().clear_halt)
    return {"halted": None}


@router.post("/live/orders/{order_id}/outcome", dependencies=[Depends(require_recent_mfa)])
def live_outcome(order_id: str, body: Outcome):
    _do(lambda: live_desk().resolve_order(order_id, body.filled, body.price))
    return {"recorded": True}


@router.post("/live/positions/{market}/{symbol}/sold", dependencies=[Depends(require_recent_mfa)])
def live_sold(market: str, symbol: str, body: Outcome):
    _do(lambda: live_desk().record_outside_sale(market, symbol, body.filled, body.price))
    return {"recorded": True}


@router.post("/live/positions/{market}/{symbol}/split", dependencies=[Depends(require_recent_mfa)])
def live_split(market: str, symbol: str, body: Split):
    _do(lambda: live_desk().resolve_split(market, symbol, body.ratio))
    return {"resolved": True}
