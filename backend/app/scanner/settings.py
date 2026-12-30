"""Scanner settings. All of it is paper money, in rupees.

Each trading style has its own paper account of the same size. Their results can be
compared, and one style can't use up the money another one needs.
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

INTRADAY, SWING, SWING_US, MONTHLY, OPTIONS = STYLES = ("INTRADAY", "SWING", "SWING_US", "MONTHLY", "OPTIONS")
LABELS = {INTRADAY: "Intraday stocks (India)", SWING: "Stocks held for days (India)",
          SWING_US: "Stocks held for days (US)", MONTHLY: "Stocks reviewed monthly (India)", OPTIONS: "Options (India)"}
MARKET_OF = {INTRADAY: "IN", SWING: "IN", SWING_US: "US", MONTHLY: "IN", OPTIONS: "IN"}
# Monthly picks fell 30% to 40% from their best in every version tested, so the rupee limit would stop them for good.
MONTHLY_MAX_FALL = 0.45
MAX_RISK_SHARE = {INTRADAY: 0.02, SWING: 0.05, SWING_US: 0.05, MONTHLY: 0.10, OPTIONS: 0.10}


class StyleSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trade: bool                                        # off: setups are listed but not traded
    risk_per_trade: float = Field(ge=100, le=100_000)  # planned loss at the stop; for options, the maximum loss
    max_positions: int = Field(ge=1, le=10)
    max_entries_per_day: int = Field(ge=1, le=20)


class ScannerSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capital: float = Field(default=50_000, ge=10_000, le=10_000_000)  # for each style
    daily_loss_limit: float = Field(default=3_000, ge=100)            # for each style
    max_drawdown: float = Field(default=10_000, ge=500)                # for each style except MONTHLY
    INTRADAY: StyleSettings = StyleSettings(trade=True, risk_per_trade=500, max_positions=2, max_entries_per_day=3)
    # Off in both markets: these lost money after costs on years of prices they had never seen.
    SWING: StyleSettings = StyleSettings(trade=False, risk_per_trade=1_500, max_positions=1, max_entries_per_day=1)
    SWING_US: StyleSettings = StyleSettings(trade=False, risk_per_trade=1_500, max_positions=1,
                                                 max_entries_per_day=1)
    # Five equal positions, each with a stop 20% below its price. The risk grows and shrinks with the account.
    MONTHLY: StyleSettings = StyleSettings(trade=True, risk_per_trade=2_000, max_positions=5, max_entries_per_day=5)
    # One Nifty spread can lose about this much. Narrower spreads did clearly worse, because fees are fixed.
    OPTIONS: StyleSettings = StyleSettings(trade=True, risk_per_trade=5_000, max_positions=1, max_entries_per_day=1)

    @model_validator(mode="after")
    def _limits(self):
        for name in STYLES:
            if self.style(name).risk_per_trade > MAX_RISK_SHARE[name] * self.capital:
                raise ValueError(f"{LABELS[name]}: risk per trade can't be more than "
                                 f"₹{MAX_RISK_SHARE[name] * self.capital:,.0f}, which is {MAX_RISK_SHARE[name]:.0%} of "
                                 f"the ₹{self.capital:,.0f} capital for each style")
        if self.daily_loss_limit > self.max_drawdown:
            raise ValueError("The daily loss limit can't be more than the fall that stops a style")
        if self.max_drawdown > 0.3 * self.capital:
            raise ValueError(f"The fall that stops a style can't be more than ₹{0.3 * self.capital:,.0f}, which is 30% of capital")
        return self

    def style(self, name: str) -> StyleSettings:
        return getattr(self, name)

    def patched(self, changes: dict) -> "ScannerSettings":
        merged = self.model_dump()
        for key, value in changes.items():
            merged[key] = {**merged[key], **value} if key in STYLES and isinstance(value, dict) else value
        return ScannerSettings.model_validate(merged)
