"""Read-only market data for the scanner. Nothing here can place an order.

India: Upstox instrument lists, quotes, daily bars and option chains.
US: the list of stocks Upstox offers, with prices from Alpaca.
Missing data stays missing. No price is ever filled in.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Iterable
from urllib.parse import quote

import httpx

from ..stocks.data import AlpacaUS, DataError, UpstoxIndia, _sane_book, instrument_rows, previous_close
from ..stocks.markets import INDIA
from ..stocks.strategies import Bar

ASSETS = "https://assets.upstox.com/market-quote/instruments/exchange"


@dataclass(frozen=True)
class Tick:
    price: float
    at: datetime
    bid: float | None = None
    ask: float | None = None
    open: float | None = None
    high: float | None = None
    low: float | None = None
    volume: float = 0.0
    lower: float | None = None  # circuit limits
    upper: float | None = None
    previous: float | None = None  # the last session's close, adjusted for a split or bonus
    traded: bool = True         # False when the time is only that of the answer, because the exchange gave no last trade


@dataclass(frozen=True)
class Underlying:
    symbol: str
    key: str
    kind: str                       # INDEX or STOCK
    lots: dict[date, int] = field(default_factory=dict)  # expiry -> lot size


@dataclass(frozen=True)
class Universe:
    keys: dict[str, str]            # stock symbol -> instrument key
    shortable: frozenset[str] = frozenset()
    underlyings: dict[str, Underlying] = field(default_factory=dict)


def parse_india(rows: Iterable[dict], intraday: Iterable[dict]) -> Universe:
    keys, lots = {}, {}
    for r in rows:
        kind = r.get("instrument_type")
        # ISINs starting with INF are fund units. A cash fund barely moves, which momentum mistakes for strength.
        if r.get("segment") == "NSE_EQ" and kind == "EQ" and r.get("security_type", "NORMAL") == "NORMAL" \
                and not r["instrument_key"].startswith("NSE_EQ|INF"):
            keys[r["trading_symbol"]] = r["instrument_key"]
        elif r.get("segment") == "NSE_FO" and kind in ("CE", "PE") and r.get("underlying_key") and r.get("lot_size"):
            day = datetime.fromtimestamp(r["expiry"] / 1000, INDIA.tz).date()
            lots.setdefault((r["underlying_symbol"], r["underlying_key"]), {})[day] = int(r["lot_size"])
    short = frozenset(r["trading_symbol"] for r in intraday if r.get("instrument_type") == "EQ")
    # A stock underlying uses the stock's own symbol, so one set of daily bars serves both.
    names = {k: s for s, k in keys.items()}
    found = {}
    for (symbol, key), sizes in lots.items():
        index = key.startswith("NSE_INDEX|")
        if index or key in names:
            symbol = symbol if index else names[key]
            found[symbol] = Underlying(symbol, key, "INDEX" if index else "STOCK", dict(sorted(sizes.items())))
    return Universe(keys, short, found)


# The US list has no reliable type for funds, so go by the names their issuers use.
US_FUND = re.compile(r"\b(ETF|ETN|FUND|ISHARES|SPDR|PROSHARES|DIREXION|VANGUARD|INVESCO QQQ|GRANITESHARES|WISDOMTREE)\b", re.I)


def parse_us(rows: Iterable[dict]) -> Universe:
    return Universe({r["trading_symbol"]: r["instrument_key"] for r in rows
                     if r.get("tradable", True) and not US_FUND.search(r.get("name") or "") and re.fullmatch(r"[A-Z]{1,5}(\.[A-Z])?", r.get("trading_symbol", ""))})


def _num(value) -> float | None:
    return float(value) if value else None


def _chunks(items, size: int):
    items = list(items)
    return (items[i:i + size] for i in range(0, len(items), size))


class IndiaFeed:
    def __init__(self, token: str = "", transport: httpx.BaseTransport | None = None, api: UpstoxIndia | None = None):
        self.api = api or UpstoxIndia(token, transport)  # the stock desk's, so each price is fetched once
        self.configured = self.api.configured
        self._universe: Universe | None = None
        self._loaded: date | None = None

    def _get(self, url: str, params: dict | None = None) -> dict:
        return self.api.http.get(url, self.api._headers(), params).json()

    def universe(self, day: date) -> Universe:
        if self._loaded != day:
            listed = instrument_rows(self.api.http.get(f"{ASSETS}/NSE.json.gz").content)
            try:
                intraday = list(instrument_rows(self.api.http.get(f"{ASSETS}/NSE_MIS.json.gz").content))
            except DataError:
                intraday = []  # without the list, nothing counts as shortable
            self._universe, self._loaded = parse_india(listed, intraday), day
        return self._universe

    def ticks(self, keys: Iterable[str]) -> dict[str, Tick]:
        """Live quotes by instrument key."""
        out = {}
        for part in _chunks(dict.fromkeys(keys), 250):
            page = self._get(f"{self.api.BASE}/market-quote/quotes", {"instrument_key": ",".join(part)})
            for q in (page.get("data") or {}).values():
                day, depth = q.get("ohlc") or {}, q.get("depth") or {}
                key, traded = q.get("instrument_token") or "", q.get("last_trade_time")
                dated = bool(traded and int(traded) > 0)
                if dated:
                    at = datetime.fromtimestamp(int(traded) / 1000, timezone.utc)
                elif q.get("timestamp") and key.startswith(("NSE_INDEX|", "NSE_FO|")):
                    at = datetime.fromisoformat(q["timestamp"])  # an index has no trades of its own
                    at = at if at.tzinfo else at.replace(tzinfo=INDIA.tz)
                else:
                    continue
                if not q.get("last_price"):
                    continue
                bid, ask = (((depth.get(side) or [{}])[0]).get("price") for side in ("buy", "sell"))
                if bid and ask and bid > ask:  # one side alone is kept: an option can be sold to a buyer without a seller
                    bid = ask = None
                out[key] = Tick(
                    float(q["last_price"]), at, _num(bid), _num(ask), _num(day.get("open")), _num(day.get("high")), _num(day.get("low")),
                    float(q.get("volume") or day.get("volume") or 0),
                    _num(q.get("lower_circuit_limit")), _num(q.get("upper_circuit_limit")),
                    previous_close(q), dated)
        return out

    def bars(self, keys: dict[str, str], start: date, end: date) -> dict[str, list[Bar]]:
        return self.api.histories(keys, start, end)

    def minutes(self, key: str, day: date) -> list[tuple[float, float, float, float, float]]:
        """A finished session's one-minute bars: (minutes after the open, open, high, low, close)."""
        base, opened = f"{self.api.BASE}/historical-candle", INDIA.session(day).open
        name = quote(key, safe="")
        today = INDIA.local_date(self.api.clock()) == day
        page = self._get(f"{base}/intraday/{name}/minutes/1" if today else f"{base}/{name}/minutes/1/{day}/{day}")
        rows = sorted((datetime.fromisoformat(c[0]), *map(float, c[1:5])) for c in (page.get("data") or {}).get("candles", []))
        return [((at - opened).total_seconds() / 60, *prices) for at, *prices in rows if INDIA.local_date(at) == day]

    def chain(self, key: str, expiry: date) -> tuple[float | None, list[dict]]:
        """(underlying price, rows for rules.debit_spread)"""
        page = self._get("https://api.upstox.com/v2/option/chain", {"instrument_key": key, "expiry_date": str(expiry)})
        spot, rows = None, []
        for r in page.get("data") or []:
            spot = r.get("underlying_spot_price") or spot
            row = {"strike": float(r["strike_price"])}
            for side, kind in (("call_options", "CE"), ("put_options", "PE")):
                leg = r.get(side) or {}
                book = leg.get("market_data") or {}
                if leg.get("instrument_key"):
                    row[kind] = {"key": leg["instrument_key"], "bid": book.get("bid_price"), "ask": book.get("ask_price"),
                                 "oi": book.get("oi")}
            rows.append(row)
        return spot, rows


class UsFeed:
    def __init__(self, key: str, secret: str, transport: httpx.BaseTransport | None = None):
        self.api = AlpacaUS(key, secret, transport)
        self.configured = self.api.configured
        self._universe: Universe | None = None
        self._loaded: date | None = None

    def universe(self, day: date) -> Universe:
        if self._loaded != day:
            self._universe, self._loaded = parse_us(instrument_rows(self.api.http.get(f"{ASSETS}/US.json.gz").content)), day
        return self._universe

    def ticks(self, keys: Iterable[str]) -> dict[str, Tick]:
        out = {}
        for part in _chunks(dict.fromkeys(k.split("|")[-1] for k in keys), 400):
            page = self.api.http.get(f"{self.api.BASE}/snapshots", self.api._headers(),
                                     {"symbols": ",".join(part), "feed": "iex"}).json()
            for symbol, snap in page.items():
                snap = snap or {}
                trade, day, book = snap.get("latestTrade") or {}, snap.get("dailyBar") or {}, snap.get("latestQuote") or {}
                if trade.get("p"):
                    bid, ask = _sane_book(book.get("bp"), book.get("ap"))
                    at = re.sub(r"(\.\d{6})\d+", r"\1", trade["t"]).replace("Z", "+00:00")
                    out[f"US_EQ|{symbol}"] = Tick(float(trade["p"]), datetime.fromisoformat(at), bid, ask,
                                                  _num(day.get("o")), _num(day.get("h")), _num(day.get("l")),
                                                  float(day.get("v") or 0))
        return out

    def bars(self, keys: dict[str, str], start: date, end: date) -> dict[str, list[Bar]]:
        return self.api.daily_bars(list(keys), start, end) if keys else {}
