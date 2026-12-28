"""HTTP routes for the stock desk. Paper only: there is no route that reaches a broker's order API."""
from __future__ import annotations

import json
import threading
from datetime import datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, ValidationError

from .. import config
from .data import AlpacaUS, FrankfurterFx, UpstoxIndia
from .engine import Desk, DeskError
from .markets import MARKETS, CalendarError
from .runner import Runner
from .store import Store
from .strategies import STRATEGIES

router = APIRouter(prefix="/api/stocks", tags=["stocks"])
_desk: Desk | None = None
_runner: Runner | None = None
_init = threading.Lock()


def desk() -> Desk:
    global _desk
    with _init:
        if _desk is None:
            _desk = Desk(Store(config.STOCKS_DB_PATH),
                         {"IN": UpstoxIndia(config.UPSTOX_ANALYTICS_TOKEN),
                          "US": AlpacaUS(config.ALPACA_API_KEY_ID, config.ALPACA_API_SECRET_KEY)},
                         FrankfurterFx())
        return _desk


def start() -> None:
    global _runner
    if config.STOCKS_ENGINE_ENABLED:
        _runner = Runner(desk())
        _runner.start()


def stop() -> None:
    if _runner:
        _runner.stop()


def heartbeat_ages() -> dict[str, int | None]:
    """Seconds since each market's engine last ran. None until its first run; empty if the engine is off."""
    if not config.STOCKS_ENGINE_ENABLED:
        return {}
    d, ages = desk(), {}
    for code in MARKETS:
        beat = d.store.get(f"heartbeat:{code}")
        ages[code] = int((d.clock() - datetime.fromisoformat(beat)).total_seconds()) if beat else None
    return ages


def emergency_halt() -> None:
    """Called by the dashboard's emergency kill switch."""
    desk().halt("Emergency kill switch pressed")


def _do(action):
    try:
        return action()
    except DeskError as e:
        raise HTTPException(409, str(e))
    except ValidationError as e:
        first = e.errors()[0]
        raise HTTPException(422, f"{'.'.join(map(str, first['loc']))}: {first['msg'].removeprefix('Value error, ')}".lstrip(": "))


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
    return {**view, "account": d.account(code), "day_pnl": d.day_pnl(code, day),
            "locked_today": d.store.get(f"lock:{code}") == day,
            "heartbeat": d.store.get(f"heartbeat:{code}"),
            "last_scan": {**json.loads(scan["result"]), "day": scan["session_day"]} if scan else None}


@router.get("/overview")
def overview():
    d = desk()
    s = d.store
    return {"mode": "PAPER", "on": d.is_on, "halted": d.halted, "settings": d.settings.model_dump(),
            "strategies": {k: v.label for k, v in STRATEGIES.items()},
            "fx": s.get("fx"), "total_pnl_inr": d.total_pnl(),
            "markets": [_market_view(d, c) for c in MARKETS],
            "positions": s.all("SELECT * FROM positions ORDER BY market, symbol"),
            "orders": s.all("SELECT * FROM orders WHERE side='BUY' ORDER BY created_at DESC, score DESC LIMIT 40"),
            "trades": s.all("SELECT * FROM trades ORDER BY id DESC LIMIT 50"),
            "alerts": s.all("SELECT * FROM alerts ORDER BY level, since"),
            "server_time": datetime.now().astimezone().isoformat()}


class Switch(BaseModel):
    on: bool


class Decision(BaseModel):
    approve: bool


class Split(BaseModel):
    ratio: float = Field(gt=0)


@router.post("/switch")
def switch(body: Switch):
    _do(lambda: desk().switch(body.on))
    return {"on": desk().is_on}


@router.patch("/settings")
def patch_settings(changes: dict):
    return _do(lambda: desk().update_settings(changes)).model_dump()


@router.post("/halt")
def halt():
    desk().halt("Halted by you")
    return {"halted": desk().halted}


@router.post("/halt/clear")
def clear_halt():
    _do(desk().clear_halt)
    return {"halted": None}


@router.post("/orders/{order_id}/decision")
def decide(order_id: str, body: Decision):
    return _do(lambda: desk().decide(order_id, body.approve))


@router.post("/positions/{market}/{symbol}/close")
def close_position(market: str, symbol: str):
    _do(lambda: desk().request_close(market, symbol))
    return {"requested": True}


@router.post("/positions/{market}/{symbol}/split")
def resolve_split(market: str, symbol: str, body: Split):
    _do(lambda: desk().resolve_split(market, symbol, body.ratio))
    return {"resolved": True}
