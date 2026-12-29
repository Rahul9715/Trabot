"""Keeps the NSE price feed connected and the global intelligence brief fresh, without anyone clicking.

This only fetches information. It never starts the agent, releases the kill switch or places an order.
"""
import threading
from datetime import datetime, timedelta, timezone

from . import llm
from .config import INTELLIGENCE_MAX_AGE_MINUTES, UPSTOX_ANALYTICS_TOKEN
from .feed import feed
from .state import state
from .stocks.markets import INDIA, US, CalendarError

INDEX_KEYS = ["NSE_INDEX|Nifty 50", "NSE_INDEX|Nifty Bank"]
FRESH_SECONDS = 10       # a price older than this does not count as live
SILENT_SECONDS = 60      # connected but no price for this long while the market is open: reconnect
RECONNECT_SECONDS = 20   # wait between connection attempts
REFRESH_SECONDS = max(60, INTELLIGENCE_MAX_AGE_MINUTES * 60 - 600)   # renew ten minutes before it expires
MARKET_REFRESH_SECONDS = min(900, REFRESH_SECONDS)   # every 15 minutes around Indian and US trading hours
BEFORE_OPEN = timedelta(hours=1)
RETRY_SECONDS = 600      # wait after a failed intelligence refresh


def age(stamp: str | None, now: datetime) -> float | None:
    try:
        return (now - datetime.fromisoformat(stamp)).total_seconds() if stamp else None
    except ValueError:
        return None


def market_open(now: datetime) -> bool | None:
    """None when the calendar does not cover the date."""
    try:
        return INDIA.current_session(now) is not None
    except CalendarError:
        return None


def refresh_seconds(now: datetime) -> int:
    """Slower at night so the free news search isn't blocked, and with OpenAI, which charges for each brief."""
    if llm.provider() == "openai":
        return REFRESH_SECONDS
    for market in (INDIA, US):
        try:
            if market.current_session(now) or market.current_session(now + BEFORE_OPEN):
                return MARKET_REFRESH_SECONDS
        except CalendarError:
            pass
    return REFRESH_SECONDS


def feed_status(now: datetime) -> dict:
    """LIVE is the only state that counts as ready. A price that arrives while the market is closed is an old one."""
    seen, is_open, opens = age(state.last_feed_at, now), market_open(now), None
    if not state.connected:
        code = "DISCONNECTED" if UPSTOX_ANALYTICS_TOKEN else "NO_TOKEN"
    elif is_open is False:
        code = "MARKET_CLOSED"
    else:
        code = "LIVE" if seen is not None and seen <= FRESH_SECONDS else "WAITING"
    if is_open is False:
        try:
            today = INDIA.local_date(now)
            session = INDIA.session(today) if INDIA.is_session(today) else None
            opens = (session if session and session.open > now else INDIA.next_session(today)).open.isoformat()
        except CalendarError:
            pass
    return {"state": code, "opens_at": opens}


class Keeper:
    def __init__(self, refresh_intelligence, clock=lambda: datetime.now(timezone.utc)):
        self.refresh_intelligence, self.clock = refresh_intelligence, clock
        self.feed_tried = self.intelligence_tried = None
        self._stop, self._threads = threading.Event(), []

    def _waiting(self, last: datetime | None, seconds: int) -> bool:
        return last is not None and (self.clock() - last).total_seconds() < seconds

    def keep_feed(self) -> None:
        now = self.clock()
        if not UPSTOX_ANALYTICS_TOKEN or self._waiting(self.feed_tried, RECONNECT_SECONDS):
            return
        seen = age(state.last_feed_at, now)
        silent = market_open(now) and (seen is None or seen > SILENT_SECONDS)
        if state.connected and not silent:
            return
        self.feed_tried = now
        feed.start(feed.keys or INDEX_KEYS)

    def keep_intelligence(self) -> None:
        """Only while the agent is on, because each refresh uses the search service and any AI key."""
        now = self.clock()
        seen = age(state.intelligence_updated_at, now)
        if (not state.bot_enabled or state.intelligence_status == "UPDATING"
                or (seen is not None and seen < refresh_seconds(now))
                or self._waiting(self.intelligence_tried, RETRY_SECONDS)):
            return
        self.intelligence_tried = now
        self.refresh_intelligence()

    def _run(self, step) -> None:
        while not self._stop.wait(5):
            try:
                step()
            except Exception as e:
                state.last_error = str(getattr(e, "detail", e))

    def start(self) -> None:
        for step in (self.keep_feed, self.keep_intelligence):   # apart, so a slow search can't delay the feed
            t = threading.Thread(target=self._run, args=(step,), daemon=True)
            self._threads.append(t)
            t.start()

    def stop(self) -> None:
        self._stop.set()
        feed.stop()
