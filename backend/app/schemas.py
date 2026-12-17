from pydantic import BaseModel, Field, model_validator
from typing import Literal
from .config import (MAX_RISK_PER_TRADE_CEILING, MAX_TRADES_PER_DAY_CEILING,
                     MAX_DAILY_LOSS_CEILING)

# Phrase the user must type to select real-money mode from the dashboard.
REAL_MODE_CONFIRMATION = "I UNDERSTAND REAL MONEY IS AT RISK"


class Approval(BaseModel):
    session_id: str = Field(min_length=8, max_length=80)
    symbols: list[str]
    max_risk_per_trade: float = Field(gt=0, le=MAX_RISK_PER_TRADE_CEILING)
    max_daily_loss: float = Field(gt=0, le=MAX_DAILY_LOSS_CEILING)
    max_trades: int = Field(ge=1, le=MAX_TRADES_PER_DAY_CEILING)
    expires_at: str


class RiskLimitsUpdate(BaseModel):
    """Dashboard-editable risk limits. Bounds come from server-side ceilings."""
    max_risk_per_trade: float = Field(gt=0, le=MAX_RISK_PER_TRADE_CEILING)
    max_trades_per_day: int = Field(ge=1, le=MAX_TRADES_PER_DAY_CEILING)
    max_daily_loss: float = Field(gt=0, le=MAX_DAILY_LOSS_CEILING)
    reason: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def per_trade_within_daily(self):
        if self.max_daily_loss < self.max_risk_per_trade:
            raise ValueError("Daily loss cap must be at least the per-trade risk limit.")
        return self


class TradingModeChange(BaseModel):
    mode: Literal["SEMI_AUTO", "FULL_AUTO"]


class ExecutionModeChange(BaseModel):
    # LIVE_SELECTED is accepted as an alias for REAL from the older dashboard.
    mode: Literal["PAPER", "REAL", "LIVE_SELECTED"]
    confirmation: str = Field(default="", max_length=200)

    @model_validator(mode="after")
    def normalise(self):
        if self.mode == "LIVE_SELECTED":
            self.mode = "REAL"
        return self

class Signal(BaseModel):
    signal_id: str = Field(min_length=8, max_length=80)
    symbol: str
    instrument_token: str
    side: Literal["BUY", "SELL"]
    entry: float = Field(gt=0)
    stop_loss: float = Field(gt=0)
    target: float = Field(gt=0)
    quantity: int = Field(gt=0)
    product: Literal["D", "I"] = "D"
    rationale: str = ""
    confidence: float = Field(default=0, ge=0, le=100)
    target_rationale: str = ""
    stop_loss_rationale: str = ""
    evidence: dict = Field(default_factory=dict)

class ResearchRequest(BaseModel):
    market_context: str = Field(default="Multi-asset research request.", min_length=1, max_length=15000)
    question: str = "Identify market regime, risks, sectors to watch and conditional trade setups. Do not invent prices or claim certainty."
    asset_class: str = Field(default="both", max_length=40)
    region: str = Field(default="", max_length=200)
    instruments: str = Field(default="", max_length=1000)
    horizon: str = Field(default="intraday", max_length=20)


class CandidateDecision(BaseModel):
    decision: Literal["APPROVED", "REJECTED", "WATCHLIST"]
    reason: str = Field(default="", max_length=4000)

class Candidate(BaseModel):
    candidate_id: str = Field(min_length=8, max_length=80)
    symbol: str
    instrument_token: str
    side: Literal["BUY", "SELL"]
    entry: float = Field(gt=0)
    stop_loss: float = Field(gt=0)
    target: float = Field(gt=0)
    confidence: float = Field(ge=0, le=100)
    rationale: str = Field(min_length=1, max_length=12000)
    target_rationale: str = ""
    stop_loss_rationale: str = ""
    evidence: dict = Field(default_factory=dict)
    strategy_version: str = "unversioned"
    review_1: dict = Field(default_factory=dict)
    review_2: dict = Field(default_factory=dict)


class BotModeUpdate(BaseModel):
    mode: Literal["semi", "full"]
    max_daily_loss: float | None = Field(default=None, gt=0)

class ConfigPatch(BaseModel):
    starting_capital: float | None = Field(default=None, gt=0, le=1e8)
    # Range checks for risk fields happen in RiskLimitsUpdate (server ceilings).
    max_risk_per_trade: float | None = Field(default=None, gt=0)
    max_trades_per_day: int | None = Field(default=None, ge=1)
    max_daily_loss: float | None = Field(default=None, gt=0)
    max_open_positions: int | None = Field(default=None, ge=1, le=10)

class TradeUpdate(BaseModel):
    actual_entry: float | None = Field(default=None, gt=0)
    actual_stop_loss: float | None = Field(default=None, gt=0)
    actual_target: float | None = Field(default=None, gt=0)
    actual_exit: float | None = Field(default=None, gt=0)
    charges: float = Field(default=0, ge=0)
    exit_reason: str = Field(default="", max_length=2000)
