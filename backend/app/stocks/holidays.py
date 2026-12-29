"""Keeps the trading calendar up to date with holidays the exchange announces during the year.

The dates in markets.py are the published calendar. NSE sometimes closes on other days at short notice, for example
for an election. Its list is read a few times a day. It can only add closed days, never open one that markets.py closes.
If it can't be read, the published calendar still applies, and no trade is opened without a fresh price anyway.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from .markets import EXTRA_HOLIDAYS, MARKETS

log = logging.getLogger("trabot.stocks")
REFRESH, RETRY = timedelta(hours=6), timedelta(minutes=30)
MOST_NEW = 10   # more new days than this in one list means the answer is wrong, not that the exchange is closing


def load(store) -> None:
    """Use what was read before the last restart."""
    for code in MARKETS:
        saved = store.get(f"holidays:{code}") or {}
        EXTRA_HOLIDAYS[code] = EXTRA_HOLIDAYS[code] | {date.fromisoformat(d) for d in saved.get("days", {})}


def refresh(store, api, code: str, now: datetime) -> None:
    """Raises nothing: a failure is a warning, and the last known list stays in use."""
    if not hasattr(api, "holidays"):
        return
    key, market = f"holidays:{code}", MARKETS[code]
    saved = store.get(key) or {"days": {}, "next": None}
    if saved["next"] and now < datetime.fromisoformat(saved["next"]):
        return
    today, wait = market.local_date(now), REFRESH
    try:
        listed = {d: why for d, why in api.holidays().items() if market.covered_from <= d <= market.covered_to
                  and d.weekday() < 5 and d not in market.holidays}
        if len(listed) > MOST_NEW:
            raise ValueError(f"it lists {len(listed)} unknown holidays")
        past = {d: why for d, why in saved["days"].items() if d < today.isoformat()}
        days = {**past, **{d.isoformat(): why for d, why in listed.items() if d >= today}}
        EXTRA_HOLIDAYS[code] = frozenset(map(date.fromisoformat, days))
        saved["days"] = days
        store.clear(code, "holidays")
    except Exception as e:
        log.warning("The %s holiday list could not be read: %s", code, e)
        wait = RETRY
        store.alert(code, "holidays", f"The exchange's holiday list couldn't be read ({e}). Trabot is using its own calendar.")
    store.put(key, {**saved, "next": (now + wait).isoformat()})
    coming = [f"{date.fromisoformat(d):%d %b %Y} ({why})" for d, why in sorted(saved["days"].items()) if d >= today.isoformat()]
    if coming:
        store.alert(code, "new-holiday", f"The exchange has added a holiday: {', '.join(coming)}. Trabot won't trade then.")
    else:
        store.clear(code, "new-holiday")
