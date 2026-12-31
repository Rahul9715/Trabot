"""Recommended limits, and up to five setups of your own to save and switch between.

A setup is a set of numbers for paper trading. It goes through the same checks as the Save buttons.
It never changes real-money limits, paper or real money, approval or automatic mode, whether trading
is on, the strategy or your stock lists.
"""
from __future__ import annotations

import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, StringConstraints, ValidationError

from .friendly import sentence
from .scanner import api as scanner_api
from .scanner.settings import FIRST_STOCK_TRADES, FIRST_TRADES, ScannerSettings
from .stocks import api as stocks_api
from .stocks.engine import DeskError
from .stocks.markets import MARKETS
from .stocks.settings import DeskSettings
from .stocks.store import utcnow

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/setups", tags=["setups"])
MOST = 5
DESK = ("max_drawdown", "max_cost_to_risk", "max_stop_loss_pct", "target_r")
MARKET = ("enabled", "capital", "risk_per_trade", "daily_loss_limit", "max_positions", "max_entries_per_day")

RECOMMENDED = {
    "id": "recommended", "name": "Recommended for ₹30,000",
    "stocks": {**{k: DeskSettings.model_fields[k].default for k in DESK}, **FIRST_STOCK_TRADES},
    "scanner": ScannerSettings().patched(FIRST_TRADES).model_dump(),
    "analyser": {"lots": 1, "max_risk": None, "min_pop": 0.4},
}


class Name(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)]


def _store():
    return stocks_api.desk().store


def analyser() -> dict:
    """The numbers the Options tab starts with: the last ones used there, or the recommended ones."""
    return _store().get("analyser") or RECOMMENDED["analyser"]


def remember_analyser(lots: int, max_risk: float | None, min_pop: float) -> None:
    _store().put("analyser", {"lots": lots, "max_risk": max_risk, "min_pop": min_pop})


def start_paper() -> None:
    """Paper trading is on by itself. Each desk is turned on once, so turning it off or halting it later holds.

    Real money isn't touched. Limits you never saved become the recommended ones.
    """
    for desk, limits, mode in ((stocks_api.desk(), "stocks", {"mode": "AUTO"}), (scanner_api.scanner(), "scanner", {})):
        store = desk.store
        if store.get("started_itself"):
            continue
        try:
            if (desk.halted or "").startswith("Drawdown of"):  # made by an older version, not by you
                desk.clear_halt()
            fresh = store.get("settings") is None
            if fresh or mode:
                desk.update_settings({**(RECOMMENDED[limits] if fresh else {}), **mode})
            if not desk.halted and not desk.is_on:
                desk.switch(True, by="system")
            store.put("started_itself", True)
        except Exception:  # the dashboard must still open. It is tried again at the next start
            log.exception("Paper trading could not be turned on in %s", limits)


def current() -> dict:
    desk, scan = stocks_api.desk().settings.model_dump(), scanner_api.scanner().settings.model_dump()
    return {"stocks": {**{k: desk[k] for k in DESK}, **{m: {k: desk[m][k] for k in MARKET} for m in MARKETS}},
            "scanner": scan, "analyser": analyser()}


def _saved() -> list[dict]:
    return _store().get("setups", [])


def _find(setup_id: str) -> dict:
    found = next((s for s in [RECOMMENDED, *_saved()] if s["id"] == setup_id), None)
    if not found:
        raise HTTPException(404, "That setup no longer exists.")
    return found


def _free(name: str, saved: list[dict], but: str | None = None) -> None:
    if any(s["name"].casefold() == name.casefold() and s["id"] != but for s in [RECOMMENDED, *saved]):
        raise HTTPException(409, f"There is already a setup called {name}.")


@router.get("")
def list_setups():
    return {"current": current(), "recommended": RECOMMENDED, "saved": _saved(), "most": MOST}


@router.post("")
def save_setup(body: Name):
    """Save the numbers in use now under a new name."""
    now = current()
    with _store().tx():
        saved = _saved()
        if len(saved) >= MOST:
            raise HTTPException(409, f"You can keep {MOST} setups. Delete or replace one first.")
        _free(body.name, saved)
        setup = {"id": uuid.uuid4().hex, "name": body.name, "saved_at": utcnow(), **now}
        _store().put("setups", [*saved, setup])
    return setup


@router.put("/{setup_id}")
def replace_setup(setup_id: str, body: Name):
    """Put the numbers in use now into a saved setup, and give it this name."""
    now = current()
    with _store().tx():
        saved = _saved()
        if not any(s["id"] == setup_id for s in saved):
            raise HTTPException(404, "That setup no longer exists.")
        _free(body.name, saved, but=setup_id)
        setup = {"id": setup_id, "name": body.name, "saved_at": utcnow(), **now}
        _store().put("setups", [setup if s["id"] == setup_id else s for s in saved])
    return setup


@router.delete("/{setup_id}")
def delete_setup(setup_id: str):
    with _store().tx():
        saved = _saved()
        left = [s for s in saved if s["id"] != setup_id]
        if len(left) == len(saved):
            raise HTTPException(404, "That setup no longer exists.")
        _store().put("setups", left)
    return {"deleted": True}


@router.post("/{setup_id}/use")
def use_setup(setup_id: str):
    setup = _find(setup_id)
    desk, scan = stocks_api.desk(), scanner_api.scanner()
    try:
        scan.settings.patched(setup["scanner"])  # checked before either one changes
        desk.update_settings(setup["stocks"])
    except ValidationError as e:
        raise HTTPException(422, f"Nothing was changed. {sentence(e)}")
    except DeskError as e:
        raise HTTPException(409, f"Nothing was changed. {e}")
    except ValueError as e:
        raise HTTPException(422, f"Nothing was changed. {e}")
    try:
        scan.update_settings(setup["scanner"])
    except Exception as e:
        raise HTTPException(500, "The Stocks limits were changed, but the Scanner's could not be. Try again.") from e
    remember_analyser(**setup["analyser"])
    return {"used": setup["name"]}
