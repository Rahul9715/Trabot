"""HTTP routes for the options strategies (paper only)."""
from __future__ import annotations

from datetime import date
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..audit import record_event
from ..state import state
from . import engine
from . import risk as orisk
from .config import options_config, events, DEFAULT_OPTIONS_CONFIG
from .costs import CURRENT_RATES, strategy_costs

router = APIRouter(prefix="/api/options", tags=["options"])

StrategyName = Literal["DEBIT_SPREAD", "BREAKOUT_BUY", "EVENT_STRADDLE", "CREDIT_SPREAD"]


class Underlying(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    key: str = Field(min_length=3, max_length=80)          # Upstox instrument key
    expiry_rule: Literal["nearest", "monthly"] = "nearest"


class OptionsConfigPatch(BaseModel):
    enabled: bool | None = None
    scan_interval_seconds: int | None = Field(default=None, ge=15, le=3600)
    underlyings: list[Underlying] | None = None
    strategies: dict[StrategyName, bool] | None = None
    max_quote_age_seconds: int | None = Field(default=None, ge=5, le=120)
    execute_max_age_seconds: int | None = Field(default=None, ge=10, le=300)
    max_spread_pct: float | None = Field(default=None, gt=0, le=20)
    cooldown_minutes: float | None = Field(default=None, ge=1, le=1440)
    debit_width_steps: int | None = Field(default=None, ge=1, le=10)
    debit_max_lots: int | None = Field(default=None, ge=1, le=5)
    debit_min_reward_risk: float | None = Field(default=None, ge=0.2, le=5)
    breakout_lookback_ticks: int | None = Field(default=None, ge=10, le=1000)
    breakout_pct: float | None = Field(default=None, gt=0, le=5)
    breakout_otm_steps: int | None = Field(default=None, ge=0, le=5)
    breakout_stop_pct: float | None = Field(default=None, ge=5, le=60)
    breakout_target_pct: float | None = Field(default=None, ge=5, le=300)
    breakout_max_lots: int | None = Field(default=None, ge=1, le=5)
    breakout_max_capital_pct: float | None = Field(default=None, gt=0, le=60)
    event_window_days: int | None = Field(default=None, ge=0, le=10)
    event_otm_steps: int | None = Field(default=None, ge=0, le=5)
    event_max_capital_pct: float | None = Field(default=None, gt=0, le=40)
    event_min_days_between: int | None = Field(default=None, ge=1, le=60)
    credit_short_otm_steps: int | None = Field(default=None, ge=1, le=15)
    credit_width_steps: int | None = Field(default=None, ge=1, le=10)
    credit_min_credit_to_width: float | None = Field(default=None, ge=0.05, le=0.9)


class ScanRequest(BaseModel):
    underlyings: list[str] | None = None
    strategies: list[StrategyName] | None = None
    # Optional manual view; otherwise taken from the underlying's tick trend.
    view: Literal["BULLISH", "BEARISH"] | None = None


class EventIn(BaseModel):
    underlying: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=2, max_length=200)
    date: date


@router.get("/config")
def get_config():
    return {**options_config, "data_connected": engine.data_provider() is not None,
            "cost_rates": CURRENT_RATES.__dict__, "limits": orisk.effective_limits(state),
            "capital_in_use": orisk.capital_in_use(state)}


@router.patch("/config")
def patch_config(p: OptionsConfigPatch):
    changes = p.model_dump(exclude_none=True)
    if "strategies" in changes:
        changes["strategies"] = {**options_config["strategies"], **changes["strategies"]}
    if "underlyings" in changes:
        changes["underlyings"] = [dict(u) for u in changes["underlyings"]]
    options_config.update(changes)
    record_event("OPTIONS_CONFIG_UPDATED", changes)
    return get_config()


@router.post("/config/reset")
def reset_config():
    options_config.clear()
    options_config.update({k: (v.copy() if isinstance(v, (dict, list)) else v) for k, v in DEFAULT_OPTIONS_CONFIG.items()})
    record_event("OPTIONS_CONFIG_RESET", {})
    return get_config()


@router.get("/events")
def list_events():
    return events


@router.post("/events")
def add_event(e: EventIn):
    item = {"underlying": e.underlying.upper(), "name": e.name, "date": e.date.isoformat()}
    events.append(item)
    record_event("OPTIONS_EVENT_ADDED", item)
    return events


@router.delete("/events/{index}")
def delete_event(index: int):
    if not 0 <= index < len(events):
        raise HTTPException(404, "Event not found.")
    item = events.pop(index)
    record_event("OPTIONS_EVENT_REMOVED", item)
    return events


@router.post("/scan")
def scan(req: ScanRequest):
    created = engine.scan(req.underlyings, req.strategies, req.view)
    return {"created": created, "data_connected": engine.data_provider() is not None}


@router.get("/candidates")
def candidates():
    return sorted(engine.option_candidates.values(), key=lambda c: c["created_at"], reverse=True)


@router.post("/candidates/{candidate_id}/paper-execute")
def paper_execute(candidate_id: str):
    try:
        order = engine.paper_execute(candidate_id)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"accepted": True, "mode": "PAPER", "order": order}


@router.post("/candidates/{candidate_id}/reject")
def reject(candidate_id: str):
    c = engine.option_candidates.get(candidate_id)
    if not c:
        raise HTTPException(404, "Options candidate not found.")
    if c["status"] == "PENDING":
        c["status"] = "REJECTED"
        record_event("OPTIONS_CANDIDATE_REJECTED", {"candidate_id": candidate_id}, entity_id=candidate_id)
    return c


class CostPreview(BaseModel):
    legs: list[dict]


@router.post("/costs/preview")
def cost_preview(p: CostPreview):
    """Charges for legs the user supplies (side, premium, quantity). No prices are filled in."""
    try:
        return strategy_costs(p.legs)
    except (KeyError, ValueError) as e:
        raise HTTPException(400, f"Each leg needs side, premium and quantity: {e}")
