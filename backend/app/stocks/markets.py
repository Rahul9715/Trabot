"""Market definitions, trading calendars and session clock for India and the US.

Calendars are explicit date lists and fail closed: a date outside the covered
range raises CalendarError instead of guessing that the market is open.

Sources
  NSE 2027: circular NSE/CMTR/78111 dated 2026-12-22.
  NYSE 2026-2028: NYSE Group holiday and early-closing calendar.
Diwali Muhurat trading (a short special session) is treated as closed.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo


# Closed days an exchange announced after its calendar was published. holidays.py fills this in.
EXTRA_HOLIDAYS: dict[str, frozenset[date]] = {"IN": frozenset(), "US": frozenset()}


class CalendarError(RuntimeError):
    """The calendar does not cover the requested date."""


def _dates(*values: str) -> frozenset[date]:
    return frozenset(date.fromisoformat(v) for v in values)


@dataclass(frozen=True)
class Session:
    day: date
    open: datetime   # UTC
    close: datetime  # UTC


@dataclass(frozen=True)
class Market:
    code: str
    name: str
    currency: str
    tz: ZoneInfo
    open_time: time
    close_time: time
    quantity_decimals: int  # 0 = whole shares only
    covered_from: date
    covered_to: date
    holidays: frozenset[date]
    early_close: frozenset[date] = field(default_factory=frozenset)
    early_close_time: time | None = None

    def is_session(self, day: date) -> bool:
        if not self.covered_from <= day <= self.covered_to:
            raise CalendarError(
                f"{self.code} calendar covers {self.covered_from} to {self.covered_to}, not {day}. "
                "Update app/stocks/markets.py with the exchange's published holidays.")
        return day.weekday() < 5 and day not in self.holidays and day not in EXTRA_HOLIDAYS[self.code]

    def session(self, day: date) -> Session:
        if not self.is_session(day):
            raise ValueError(f"{day} is not a {self.code} trading day")
        close = self.early_close_time if day in self.early_close else self.close_time
        return Session(day,
                       datetime.combine(day, self.open_time, self.tz).astimezone(timezone.utc),
                       datetime.combine(day, close, self.tz).astimezone(timezone.utc))

    def local_date(self, now: datetime) -> date:
        return now.astimezone(self.tz).date()

    def current_session(self, now: datetime) -> Session | None:
        """The session in progress right now, if any."""
        day = self.local_date(now)
        if not self.is_session(day):
            return None
        s = self.session(day)
        return s if s.open <= now < s.close else None

    def last_completed(self, now: datetime) -> Session:
        day = self.local_date(now)
        while True:
            if self.is_session(day):
                s = self.session(day)
                if s.close <= now:
                    return s
            day -= timedelta(days=1)

    def next_session(self, after: date) -> Session:
        day = after + timedelta(days=1)
        while not self.is_session(day):
            day += timedelta(days=1)
        return self.session(day)

    def round_quantity(self, qty: float) -> float:
        """Round down to a tradable quantity."""
        scale = 10 ** self.quantity_decimals
        floored = int(qty * scale + 1e-9) / scale
        return int(floored) if self.quantity_decimals == 0 else floored


INDIA = Market(
    code="IN", name="India (NSE)", currency="INR", tz=ZoneInfo("Asia/Kolkata"),
    open_time=time(9, 15), close_time=time(15, 30), quantity_decimals=0,
    covered_from=date(2026, 12, 24), covered_to=date(2027, 12, 31),
    holidays=_dates("2026-12-25",
                    "2027-01-26", "2027-03-10", "2027-03-22", "2027-03-26", "2027-04-14",
                    "2027-04-15", "2027-04-19", "2027-05-17", "2027-06-16", "2027-10-29"),
)

US = Market(
    code="US", name="United States (NYSE and Nasdaq)", currency="USD", tz=ZoneInfo("America/New_York"),
    open_time=time(9, 30), close_time=time(16, 0), quantity_decimals=4,
    covered_from=date(2026, 1, 1), covered_to=date(2028, 12, 31),
    holidays=_dates("2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
                    "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
                    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
                    "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
                    "2028-01-17", "2028-02-21", "2028-04-14", "2028-05-29", "2028-06-19",
                    "2028-07-04", "2028-09-04", "2028-11-23", "2028-12-25"),
    early_close=_dates("2026-11-27", "2026-12-24", "2027-11-26", "2028-07-03", "2028-11-24"),
    early_close_time=time(13, 0),
)

MARKETS: dict[str, Market] = {"IN": INDIA, "US": US}
