"""HTTP routes for the scanner. Paper only: there is no route here that reaches a broker's order API."""
from __future__ import annotations

import threading
from datetime import datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, ValidationError

from .. import config
from ..friendly import sentence
from ..stocks import api as stocks_api
from ..stocks.data import DataError
from ..stocks.markets import MARKETS, CalendarError
from ..stocks.runner import Runner
from ..stocks.store import Store
from .engine import Scanner, ScannerError
from .feeds import IndiaFeed, UsFeed
from .settings import FIRST_STOCK_TRADES, FIRST_TRADES, LABELS, MARKET_OF, STYLES

router = APIRouter(prefix="/api/scanner", tags=["scanner"])
_scanner: Scanner | None = None
_runner: Runner | None = None
_init = threading.Lock()

def underlyings() -> dict[str, str]:
    """Every NSE index and stock with listed options: symbol -> instrument key."""
    feed = scanner().feeds["IN"]
    return {s: u.key for s, u in sorted(feed.universe(MARKETS["IN"].local_date(scanner().clock())).underlyings.items())}


NOT_OFFERED = [
    "US options and futures: Indian residents can't trade them through the remittance route.",
    "US intraday trades: brokerage is at least $1 per order plus GST, so on ₹50,000 a round trip costs about 0.5%, "
    "and sale money can't be used again until the next day.",
]


def scanner() -> Scanner:
    global _scanner
    with _init:
        if _scanner is None:
            _scanner = Scanner(Store(config.SCANNER_DB_PATH),
                               {"IN": IndiaFeed(api=stocks_api.desk().data["IN"]),
                                "US": UsFeed(config.ALPACA_API_KEY_ID, config.ALPACA_API_SECRET_KEY)},
                               lambda: stocks_api.desk().fresh_fx("US"))
        return _scanner


def start() -> None:
    global _runner
    if config.SCANNER_ENABLED:
        stocks_api.desk().liquid = stocks_api.live_desk().liquid = lambda code, day: scanner().liquid(code, day)
        _runner = Runner(scanner())
        _runner.start()


def stop() -> None:
    if _runner:
        _runner.stop()


def heartbeat_ages() -> dict[str, int | None]:
    """Seconds since each market was last checked. None until the first run; empty if the scanner is off."""
    if not config.SCANNER_ENABLED:
        return {}
    s = scanner()
    beats = {code: s.store.get(f"heartbeat:{code}") for code in MARKETS}
    return {code: int((s.clock() - datetime.fromisoformat(b)).total_seconds()) if b else None for code, b in beats.items()}


def emergency_halt() -> None:
    """Called by the dashboard's emergency kill switch."""
    scanner().halt("Emergency kill switch pressed")


def _do(action):
    try:
        return action()
    except ScannerError as e:
        raise HTTPException(409, str(e))
    except ValidationError as e:
        raise HTTPException(422, sentence(e))


def _scan_view(s: Scanner, code: str) -> dict | None:
    state = s.store.get(f"scan:{code}")
    if not state:
        return None
    return {**{k: state[k] for k in ("day", "listed", "liquid", "underlyings", "checked", "no_data", "finished_at")},
            "total": len(state["keys"])}


def _market_view(s: Scanner, code: str) -> dict:
    try:
        is_open = MARKETS[code].current_session(s.clock()) is not None
    except CalendarError:
        is_open = False  # the engine raises the alert
    return {"code": code, "is_open": is_open, "heartbeat": s.store.get(f"heartbeat:{code}"), "scan": _scan_view(s, code)}


@router.get("/overview")
def overview():
    s = scanner()
    styles = []
    for name in STYLES:
        code = MARKET_OF[name]
        today = MARKETS[code].local_date(s.clock()).isoformat()
        latest = s.store.one("SELECT MAX(session_day) d FROM setups WHERE style=?", name)["d"]
        styles.append({"id": name, "label": LABELS[name], "market": code, **s.account(name),
                       "stopped": s.store.get(f"stopped:{name}"), "locked_today": s.store.get(f"locked:{name}") == today,
                       "setups_day": latest,
                       "setups_total": s.store.one("SELECT COUNT(*) n FROM setups WHERE style=? AND session_day=?", name, latest)["n"],
                       "setups": s.store.all("SELECT * FROM setups WHERE style=? AND session_day=? ORDER BY status='TRADED' DESC, "
                                             "status='WAITING' DESC, score DESC LIMIT 25", name, latest)})
    return {"mode": "PAPER", "on": s.is_on, "halted": s.halted, "settings": s.settings.model_dump(), "styles": styles,
            "markets": [_market_view(s, c) for c in MARKETS], "range": s.store.get("range"), "walls": s.store.get("walls"), "not_offered": NOT_OFFERED,
            "open": s.store.all("SELECT * FROM paper_trades WHERE closed_at IS NULL ORDER BY opened_at"),
            "closed": s.store.all("SELECT * FROM paper_trades WHERE closed_at IS NOT NULL ORDER BY closed_at DESC LIMIT 50"),
            "alerts": s.store.all("SELECT * FROM alerts ORDER BY level, since")}


class Switch(BaseModel):
    on: bool


class Split(BaseModel):
    ratio: float = Field(gt=0)


@router.get("/underlyings")
def list_underlyings():
    try:
        return {"underlyings": list(underlyings())}
    except DataError as e:
        raise HTTPException(503, str(e))


@router.post("/switch")
def switch(body: Switch):
    _do(lambda: scanner().switch(body.on))
    return {"on": scanner().is_on}


@router.patch("/settings")
def patch_settings(changes: dict):
    return _do(lambda: scanner().update_settings(changes)).model_dump()


@router.post("/first-trades")
def first_trades():
    """The first paper trades with ₹30,000 in total. It changes paper limits in both tabs and turns nothing on."""
    stocks_api.patch_settings(FIRST_STOCK_TRADES)
    return _do(lambda: scanner().update_settings(FIRST_TRADES)).model_dump()


@router.post("/halt")
def halt():
    scanner().halt("Halted by you")
    return {"halted": scanner().halted}


@router.post("/halt/clear")
def clear_halt():
    _do(scanner().clear_halt)
    return {"halted": None}


@router.post("/trades/{trade_id}/close")
def close_trade(trade_id: str):
    _do(lambda: scanner().request_close(trade_id))
    return {"requested": True}


@router.post("/trades/{trade_id}/split")
def resolve_split(trade_id: str, body: Split):
    _do(lambda: scanner().resolve_split(trade_id, body.ratio))
    return {"resolved": True}
