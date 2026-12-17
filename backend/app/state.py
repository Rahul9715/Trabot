from datetime import datetime, timezone, date
from zoneinfo import ZoneInfo
from .config import (STARTING_CAPITAL, MAX_RISK_PER_TRADE, MAX_TRADES_PER_DAY,
                     MAX_DAILY_LOSS, MAX_OPEN_POSITIONS)


def default_risk_limits() -> dict:
    return {"max_risk_per_trade": float(MAX_RISK_PER_TRADE),
            "max_trades_per_day": int(MAX_TRADES_PER_DAY),
            "max_daily_loss": float(MAX_DAILY_LOSS)}

class RuntimeState:
    def __init__(self):
        self.approval = None
        self.ticks = {}
        self.orders = []
        self.candidates = {}
        self.daily_realised_pnl = 0.0
        self.daily_date = datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
        self.connected = False
        self.last_feed_at = None
        self.kill_switch = True
        self.bot_enabled = False
        self.bot_status = "STOPPED"
        self.autonomous_mode = False
        self.autonomous_daily_loss_limit = None
        self.daily_loss_lock = False
        self.daily_loss_baseline = 0.0
        self.intelligence = None
        self.intelligence_updated_at = None
        self.intelligence_status = "NOT_REFRESHED"
        self.last_error = None
        # Dashboard-editable limits; start from .env values on every restart.
        # Validated against .env ceilings in the API layer.
        self.risk_limits = default_risk_limits()
        # PAPER is always the default. REAL can only be selected when every
        # live-trading gate passes, and live execution is still unimplemented.
        self.execution_mode = "PAPER"   # "PAPER" | "REAL"
        # Runtime-mutable config — overridable via /api/config without restart
        self.cfg_starting_capital: float = STARTING_CAPITAL
        self.cfg_max_open_positions: int = MAX_OPEN_POSITIONS

    @property
    def trading_mode(self) -> str:
        return "FULL_AUTO" if self.autonomous_mode else "SEMI_AUTO"

    @property
    def operating_mode(self) -> str:
        return "FULL" if self.autonomous_mode else "SEMI"

    @property
    def cfg_max_risk_per_trade(self) -> float:
        return self.risk_limits["max_risk_per_trade"]

    @property
    def cfg_max_trades_per_day(self) -> int:
        return self.risk_limits["max_trades_per_day"]

    def tick(self, symbol: str, data: dict):
        self.ticks[symbol] = data
        self.last_feed_at = datetime.now(timezone.utc).isoformat()

    def reset_daily_counters_if_needed(self):
        today = datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
        if today != self.daily_date:
            self.daily_date = today
            self.daily_realised_pnl = 0.0
            self.autonomous_mode = False
            self.autonomous_daily_loss_limit = None
            self.daily_loss_lock = False
            self.daily_loss_baseline = 0.0
            self.approval = None
            self.kill_switch = True
            self.execution_mode = "PAPER"

state = RuntimeState()
