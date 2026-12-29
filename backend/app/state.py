"""What the price feed and the news refresh last brought in. Trades live in each desk's own database."""
from datetime import datetime, timezone

MAX_TICK_HISTORY = 500   # prices kept per instrument, for the Options tab's automatic view


class RuntimeState:
    def __init__(self):
        self.ticks: dict = {}
        self.tick_history: dict = {}
        self.connected = False
        self.last_feed_at = None
        self.intelligence = None
        self.intelligence_updated_at = None
        self.intelligence_status = "NOT_REFRESHED"
        self.last_error = None

    def tick(self, instrument_key: str, data: dict):
        self.ticks[instrument_key] = data
        self.last_feed_at = datetime.now(timezone.utc).isoformat()
        hist = self.tick_history.setdefault(instrument_key, [])
        hist.append({"ltp": data["ltp"], "ts": data["received_at"]})
        del hist[:-MAX_TICK_HISTORY]


state = RuntimeState()
