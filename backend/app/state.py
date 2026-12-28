import threading
from datetime import datetime, timezone, date
from zoneinfo import ZoneInfo
from .config import STARTING_CAPITAL, MAX_RISK_PER_TRADE, MAX_TRADES_PER_DAY, MAX_OPEN_POSITIONS

class RuntimeState:
    def __init__(self):
        # Hold while checking limits and recording an order, so parallel requests cannot pass the same check.
        self.order_lock = threading.RLock()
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
        self.execution_mode = "PAPER"   # "PAPER" | "LIVE_SELECTED"
        self.operating_mode = "SEMI"    # "SEMI" | "FULL"
        # Runtime-mutable config
        self.cfg_starting_capital: float = STARTING_CAPITAL
        self.cfg_max_risk_per_trade: float = MAX_RISK_PER_TRADE
        self.cfg_max_trades_per_day: int = MAX_TRADES_PER_DAY
        self.cfg_max_open_positions: int = MAX_OPEN_POSITIONS
        self.cfg_entry_tolerance_pct: float = 0.5
        self.cfg_stale_tick_seconds: int = 5
        # Strategy engine config
        self.strategy_enabled: bool = False
        self.strategy_name: str = "ORB"
        self.orb_minutes: int = 15
        self.orb_breakout_pct: float = 0.3
        self.orb_stop_pct: float = 0.5
        self.vwap_deviation_pct: float = 0.5
        self.rsi_period: int = 14
        self.rsi_oversold: float = 30.0
        self.rsi_overbought: float = 70.0
        self.rsi_stop_pct: float = 0.5
        self.ema_fast: int = 9
        self.ema_slow: int = 21
        self.momentum_stop_pct: float = 0.5
        self.risk_reward_ratio: float = 2.0
        self.position_size_pct: float = 1.0
        self.max_tick_history: int = 500
        # Tick history for indicators (capped at max_tick_history per instrument)
        self.tick_history: dict = {}
        self.volume_today: dict = {}   # shares traded so far today, per instrument

    def tick(self, instrument_key: str, data: dict):
        self.ticks[instrument_key] = data
        self.last_feed_at = datetime.now(timezone.utc).isoformat()
        hist = self.tick_history.setdefault(instrument_key, [])
        total = int((data.get("raw") or {}).get("fullFeed", {}).get("marketFF", {}).get("vtt") or 0)
        before = self.volume_today.get(instrument_key, total)   # the first message says nothing about new trades
        if total:   # indices have no volume
            self.volume_today[instrument_key] = total
        hist.append({
            "ltp": data["ltp"],
            "ts": data["received_at"],
            "volume": max(0, total - before),   # traded since the previous message
        })
        cap = self.max_tick_history
        if len(hist) > cap:
            self.tick_history[instrument_key] = hist[-cap:]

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

state = RuntimeState()
