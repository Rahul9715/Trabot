from pydantic import BaseModel, ConfigDict, Field
from typing import Literal

MAX_PRICE = 1e7
MAX_MONEY = 1e8

class StrictModel(BaseModel):
    """Refuses NaN and Infinity, which would switch off any limit they are compared with."""
    model_config = ConfigDict(allow_inf_nan=False)

class Approval(StrictModel):
    session_id: str = Field(min_length=8, max_length=80)
    symbols: list[str] = Field(max_length=500)
    max_risk_per_trade: float = Field(gt=0, le=10000)
    max_daily_loss: float = Field(gt=0, le=MAX_MONEY)
    max_trades: int = Field(ge=1, le=50)
    expires_at: str

class Signal(StrictModel):
    signal_id: str = Field(min_length=8, max_length=80)
    symbol: str = Field(max_length=60)
    instrument_token: str = Field(max_length=100)
    side: Literal["BUY", "SELL"]
    entry: float = Field(gt=0, le=MAX_PRICE)
    stop_loss: float = Field(gt=0, le=MAX_PRICE)
    target: float = Field(gt=0, le=MAX_PRICE)
    quantity: int = Field(gt=0, le=1_000_000)
    product: Literal["D", "I"] = "D"
    rationale: str = ""
    confidence: float = Field(default=0, ge=0, le=100)
    target_rationale: str = ""
    stop_loss_rationale: str = ""
    evidence: dict = Field(default_factory=dict)

class ResearchRequest(StrictModel):
    market_context: str = Field(default="Multi-asset research request.", min_length=1, max_length=15000)
    question: str = "Identify market regime, risks, sectors to watch and conditional trade setups. Do not invent prices or claim certainty."
    asset_class: str = Field(default="both", max_length=40)
    region: str = Field(default="", max_length=200)
    instruments: str = Field(default="", max_length=1000)
    horizon: str = Field(default="intraday", max_length=20)


class CandidateDecision(StrictModel):
    decision: Literal["APPROVED", "REJECTED", "WATCHLIST"]
    reason: str = Field(default="", max_length=4000)

class Candidate(StrictModel):
    candidate_id: str = Field(min_length=8, max_length=80)
    symbol: str = Field(max_length=60)
    instrument_token: str = Field(max_length=100)
    side: Literal["BUY", "SELL"]
    entry: float = Field(gt=0, le=MAX_PRICE)
    stop_loss: float = Field(gt=0, le=MAX_PRICE)
    target: float = Field(gt=0, le=MAX_PRICE)
    confidence: float = Field(ge=0, le=100)
    rationale: str = Field(min_length=1, max_length=12000)
    target_rationale: str = ""
    stop_loss_rationale: str = ""
    evidence: dict = Field(default_factory=dict)
    strategy_version: str = "unversioned"
    review_1: dict = Field(default_factory=dict)
    review_2: dict = Field(default_factory=dict)


class SessionApprovalRequest(StrictModel):
    symbols: list[str] = Field(min_length=1, max_length=500)
    max_risk_per_trade: float = Field(gt=0, le=10000)
    max_daily_loss: float = Field(gt=0, le=MAX_MONEY)
    max_trades: int = Field(ge=1, le=50)
    hours_valid: int = Field(default=8, ge=1, le=24)

class StrategyConfigPatch(StrictModel):
    strategy_enabled: bool | None = None
    strategy_name: str | None = Field(default=None, max_length=20)
    orb_minutes: int | None = Field(default=None, ge=1, le=60)
    orb_breakout_pct: float | None = Field(default=None, gt=0, le=5)
    orb_stop_pct: float | None = Field(default=None, gt=0, le=10)
    vwap_deviation_pct: float | None = Field(default=None, gt=0, le=10)
    rsi_period: int | None = Field(default=None, ge=2, le=50)
    rsi_oversold: float | None = Field(default=None, ge=10, le=50)
    rsi_overbought: float | None = Field(default=None, ge=50, le=90)
    rsi_stop_pct: float | None = Field(default=None, gt=0, le=10)
    ema_fast: int | None = Field(default=None, ge=2, le=50)
    ema_slow: int | None = Field(default=None, ge=5, le=200)
    momentum_stop_pct: float | None = Field(default=None, gt=0, le=10)
    risk_reward_ratio: float | None = Field(default=None, ge=1.0, le=10.0)
    position_size_pct: float | None = Field(default=None, gt=0, le=10)
    max_tick_history: int | None = Field(default=None, ge=50, le=5000)
    entry_tolerance_pct: float | None = Field(default=None, gt=0, le=5)
    stale_tick_seconds: int | None = Field(default=None, ge=1, le=60)

class BotModeUpdate(StrictModel):
    mode: Literal["semi", "full"]
    max_daily_loss: float | None = Field(default=None, gt=0, le=MAX_MONEY)

class ExecutionModeUpdate(StrictModel):
    mode: Literal["PAPER", "LIVE_SELECTED"]

class ConfigPatch(StrictModel):
    starting_capital: float | None = Field(default=None, gt=0, le=1e8)
    max_risk_per_trade: float | None = Field(default=None, gt=0, le=10000)
    max_trades_per_day: int | None = Field(default=None, ge=1, le=20)
    max_open_positions: int | None = Field(default=None, ge=1, le=10)

class TradeUpdate(StrictModel):
    actual_entry: float | None = Field(default=None, gt=0, le=MAX_PRICE)
    actual_stop_loss: float | None = Field(default=None, gt=0, le=MAX_PRICE)
    actual_target: float | None = Field(default=None, gt=0, le=MAX_PRICE)
    actual_exit: float | None = Field(default=None, gt=0, le=MAX_PRICE)
    charges: float = Field(default=0, ge=0, le=MAX_MONEY)
    exit_reason: str = Field(default="", max_length=2000)
