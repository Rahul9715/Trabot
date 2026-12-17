"""Runtime settings for the options strategies (paper only).

Kept in this module rather than ``state.py`` so the options work stays
self-contained. Values can be changed at runtime through
``PATCH /api/options/config``.
"""
from copy import deepcopy

DEFAULT_OPTIONS_CONFIG = {
    # The background engine scans only when this is on (and the bot is on).
    "enabled": False,
    "scan_interval_seconds": 60,
    # Every option underlying is approved by default (Rahul, 2026-12-17), so the
    # session-approval symbol list is not applied to these. All other limits are.
    "underlyings": [
        {"name": "NIFTY", "key": "NSE_INDEX|Nifty 50", "expiry_rule": "nearest"},
        {"name": "BANKNIFTY", "key": "NSE_INDEX|Nifty Bank", "expiry_rule": "monthly"},
    ],
    "strategies": {"DEBIT_SPREAD": True, "BREAKOUT_BUY": True,
                   "EVENT_STRADDLE": True, "CREDIT_SPREAD": True},
    # Data quality gates
    "max_quote_age_seconds": 30,      # at scan time
    "execute_max_age_seconds": 90,    # candidate must be this fresh to paper-execute
    "max_spread_pct": 5.0,            # per-leg bid/ask spread as % of mid
    "cooldown_minutes": 15,           # per strategy + underlying
    # Trend view (debit and credit spreads) from the underlying's tick history
    "trend_min_ticks": 30,
    # 1. Debit spreads
    "debit_width_steps": 2,
    "debit_max_lots": 2,
    "debit_min_reward_risk": 1.0,
    # 2. Breakout option buying
    "breakout_lookback_ticks": 60,
    "breakout_pct": 0.2,
    "breakout_otm_steps": 1,
    "breakout_stop_pct": 30.0,        # exit if premium falls 30%
    "breakout_target_pct": 60.0,      # take profit at +60% premium
    "breakout_max_lots": 1,
    "breakout_max_capital_pct": 30.0,
    # 3. Event straddles / strangles (small, occasional)
    "event_window_days": 2,
    "event_otm_steps": 1,             # 0 = ATM straddle, >0 = strangle
    "event_max_capital_pct": 20.0,
    "event_min_days_between": 7,
    # 4. Hedged credit spreads (one position at most)
    "credit_short_otm_steps": 3,
    "credit_width_steps": 2,
    "credit_min_credit_to_width": 0.25,
    "credit_max_open": 1,
}

options_config = deepcopy(DEFAULT_OPTIONS_CONFIG)

# Registered events for the straddle strategy: {"underlying", "name", "date"}
events: list[dict] = []
