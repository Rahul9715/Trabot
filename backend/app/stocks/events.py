"""Bonus issues, share splits and related news for the stocks that are held.

India: the corporate actions and news that Upstox lists. US: Alpaca's corporate actions. A listed bonus or split is only
believed once the price has changed by the same ratio, so a wrong or misread entry can't change a trade.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from typing import NamedTuple

from .markets import MARKETS

log = logging.getLogger("trabot.stocks")
REFRESH, RETRY = timedelta(hours=6), timedelta(minutes=30)
AHEAD, RECENT = timedelta(days=45), timedelta(days=10)
PREVIOUS_FIT, PRICE_FIT = 0.05, 0.15    # how closely the exchange's adjusted close, or the price, must match
NEWS = re.compile(r"\b(bonus (issue|share|ratio)|bonus|stock split|share split|sub-?division of shares|splits? (its )?(shares|stock)|"
                  r"demerger|rights issue)\b", re.I)
# "bonus" is also what staff are paid.
NOT_NEWS = re.compile(r"\b(employees?|staff|festive|festival|diwali|performance) bonus|\bbonus(es)? (to|for) (its )?(employees|staff)", re.I)


class Event(NamedTuple):
    text: str
    day: date | None = None         # the first day without the right to it
    ratio: float | None = None      # shares after for each share before, for a bonus or split


def _pair(text) -> tuple[float, float] | None:
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(?::|/|for)\s*(\d+(?:\.\d+)?)\s*", str(text or ""))
    a, b = (float(m[1]), float(m[2])) if m else (0, 0)
    return (a, b) if a > 0 and b > 0 else None


def india_ratio(kind: str, ratio) -> float | None:
    """A 1:2 bonus gives one new share for every two held. A split may be written either way round."""
    if not (pair := _pair(ratio)):
        return None
    a, b = pair
    return 1 + a / b if kind == "bonus" else max(a, b) / min(a, b) if kind == "split" and a != b else None


def is_news(title: str) -> bool:
    return bool(NEWS.search(title)) and not NOT_NEWS.search(title)


class Watch:
    def __init__(self, store, data: dict, clock):
        self.store, self.data, self.clock = store, data, clock

    def check(self, code: str, held: dict[str, str]) -> None:
        """Read what is listed for held stocks (symbol -> instrument key), a few times a day. Raises nothing."""
        api, now = self.data[code], self.clock()
        if not hasattr(api, "events"):
            return
        saved = self.store.get(f"events:{code}") or {"next": None, "found": {}}
        gone = [s for s in saved["found"] if s not in held]
        due = not saved["next"] or now >= datetime.fromisoformat(saved["next"])
        if not gone and not (held and (due or any(s not in saved["found"] for s in held) and not saved.get("failed"))):
            return
        found, failed = {s: v for s, v in saved["found"].items() if s in held}, False
        today = MARKETS[code].local_date(now)
        if held:
            try:
                got = api.events(held, today - RECENT, today + AHEAD)
                found.update({s: [[e.text, e.day.isoformat() if e.day else None, e.ratio] for e in got.get(s, [])] for s in held})
                self.store.clear(code, "events")
            except Exception as e:
                log.warning("Bonus and split news for %s could not be read: %s", code, e)
                failed = True
                self.store.alert(code, "events", f"Bonus and split news for your stocks couldn't be read ({e}). A sudden "
                                                 "price change still pauses a trade.")
        self.store.put(f"events:{code}", {"next": (now + (RETRY if failed else REFRESH)).isoformat(), "found": found, "failed": failed})
        for s in gone:
            self.store.clear(code, f"event:{s}")
        for s, events in found.items():
            if events:
                self.store.alert(code, f"event:{s}", f"{s}: " + " ".join(e[0] for e in events[:3]))
            else:
                self.store.clear(code, f"event:{s}")

    def split(self, code: str, symbol: str, opened: date, after: str | None, last_close: float, price: float,
              previous: float | None) -> tuple[float, str] | None:
        """(new shares per old share, what is listed) if a listed bonus or split explains the change since last_close.

        after: the day that last_close is from, or that a split was last confirmed. Older events are already counted.
        """
        found = (self.store.get(f"events:{code}") or {"found": {}})["found"].get(symbol, [])
        today = MARKETS[code].local_date(self.clock())
        for text, day, ratio in found:
            if not day or not ratio or day <= opened.isoformat() or (after and day <= after) \
                    or not (today - RECENT).isoformat() <= day <= today.isoformat():
                continue
            seen = [(last_close / price, PRICE_FIT), *([(last_close / previous, PREVIOUS_FIT)] if previous else [])]
            if any(abs(change / ratio - 1) <= min(fit, abs(ratio - 1) / 3) for change, fit in seen):
                return ratio, text
        return None
