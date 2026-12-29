"""User-editable desk settings, validated and persisted. Amounts are rupees for both markets."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .strategies import TARGET_R

MAX_DRAWDOWN_SHARE = 0.30
_SYMBOL = re.compile(r"^[A-Z0-9&.\-]{1,20}$")

# Large, liquid names as a starting point. This is a watchlist, not a recommendation.
INDIA_LIST = ("RELIANCE HDFCBANK ICICIBANK SBIN AXISBANK KOTAKBANK BAJFINANCE BHARTIARTL INFY TCS HCLTECH "
              "WIPRO TECHM ITC HINDUNILVR NESTLEIND TITAN ASIANPAINT MARUTI M&M EICHERMOT SUNPHARMA CIPLA "
              "DRREDDY LT NTPC POWERGRID ONGC COALINDIA TATASTEEL JSWSTEEL HINDALCO ULTRACEMCO GRASIM "
              "ADANIPORTS").split()
US_LIST = ("AAPL MSFT NVDA GOOGL AMZN META AVGO TSLA JPM V MA BAC UNH LLY JNJ ABBV MRK PG KO PEP COST WMT "
           "HD MCD XOM CVX CAT GE HON ORCL CRM AMD NFLX CSCO DIS").split()


class MarketSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    enabled: bool = True
    capital: float = Field(ge=1000, le=1e8)
    risk_per_trade: float = Field(gt=0)
    daily_loss_limit: float = Field(gt=0)
    max_positions: int = Field(ge=1, le=10)
    max_entries_per_day: int = Field(ge=1, le=10)
    strategy: Literal["AUTO", "MOMENTUM", "BREAKOUT", "STEADY", "PULLBACK", "SQUEEZE", "SURGE", "NIFTY50"] = "AUTO"  # AUTO: see selector.py
    universe: Literal["ALL", "LIST"] | None = None  # None: the book's default (see Desk.settings)
    symbols: list[str] = Field(min_length=1, max_length=100)

    @field_validator("symbols")
    @classmethod
    def _symbols(cls, value: list[str]) -> list[str]:
        out = list(dict.fromkeys(s.strip().upper() for s in value if s.strip()))
        bad = [s for s in out if not _SYMBOL.match(s)]
        if bad or not out:
            raise ValueError(f"Invalid symbols: {', '.join(bad) or 'list is empty'}")
        return out

    @model_validator(mode="after")
    def _ceilings(self):
        if self.risk_per_trade > 0.05 * self.capital:
            raise ValueError("Risk per trade can't exceed 5% of this market's capital")
        if self.daily_loss_limit > 0.20 * self.capital:
            raise ValueError("Daily loss limit can't exceed 20% of this market's capital")
        return self


class DeskSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    mode: Literal["SEMI", "AUTO"] = "SEMI"
    max_drawdown: float = Field(default=5000, gt=0)
    max_cost_to_risk: float = Field(default=0.25, ge=0.02, le=0.5)
    slippage_bps: float = Field(default=5, ge=0, le=100)
    max_stop_loss_pct: float = Field(default=20, ge=1, le=50)  # of the money used in a trade; a tighter stop still wins
    target_r: float = Field(default=TARGET_R, ge=0, le=20)  # sell at this many times the planned loss; 0 means no target
    IN: MarketSettings = Field(default_factory=lambda: MarketSettings(
        capital=25000, risk_per_trade=500, daily_loss_limit=1000, max_positions=2,
        max_entries_per_day=2, symbols=INDIA_LIST))
    US: MarketSettings = Field(default_factory=lambda: MarketSettings(
        capital=25000, risk_per_trade=1000, daily_loss_limit=1500, max_positions=1,
        max_entries_per_day=1, symbols=US_LIST))

    @model_validator(mode="after")
    def _fund(self):
        if self.US.strategy == "NIFTY50":
            raise ValueError("The Nifty 50 fund is only for the Indian market")
        return self

    def market(self, code: str) -> MarketSettings:
        return getattr(self, code)

    def patched(self, changes: dict) -> "DeskSettings":
        """A new validated copy with a partial update applied. Raises on unknown or invalid fields."""
        data = self.model_dump()
        for key, value in changes.items():
            if key in ("IN", "US") and isinstance(value, dict):
                data[key] = {**data[key], **value}
            else:
                data[key] = value
        new = DeskSettings.model_validate(data)
        # Checked on changes only, so limits saved by an older version still load.
        if new.max_drawdown > MAX_DRAWDOWN_SHARE * (new.IN.capital + new.US.capital):
            raise ValueError(f"The fall that halts everything can't be more than {MAX_DRAWDOWN_SHARE:.0%} of the capital "
                             "of both markets")
        return new
