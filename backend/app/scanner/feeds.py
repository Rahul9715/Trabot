"""Read-only market data for the scanner. Nothing here can place an order.

India: Upstox instrument lists, quotes, daily bars and option chains.
US: the list of stocks Upstox offers, with prices from Alpaca.
Missing data stays missing. No price is ever filled in.
"""
from __future__ import annotations

import gzip
import json
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Iterable
from urllib.parse import quote as urlquote

import httpx

from ..stocks.backtest import clean
from ..stocks.data import AlpacaUS, DataError, UpstoxIndia, _sane_book
from ..stocks.markets import INDIA
from ..stocks.strategies import Bar

ASSETS = "https://assets.upstox.com/market-quote/instruments/exchange"
MIN_GAP = 0.14  # seconds between Upstox calls, below its limit of 500 a minute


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


def _rows(raw: bytes) -> list[dict]:
    return json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)


def parse_india(rows: Iterable[dict], intraday: Iterable[dict]) -> Universe:
    keys, lots = {}, {}
    for r in rows:
        kind = r.get("instrument_type")
        if r.get("segment") == "NSE_EQ" and kind == "EQ" and r.get("security_type", "NORMAL") == "NORMAL":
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


def parse_us(rows: Iterable[dict]) -> Universe:
    return Universe({r["trading_symbol"]: r["instrument_key"] for r in rows
                     if r.get("tradable", True) and re.fullmatch(r"[A-Z]{1,5}(\.[A-Z])?", r.get("trading_symbol", ""))})


def _num(value) -> float | None:
    return float(value) if value else None


def _chunks(items, size: int):
    items = list(items)
    return (items[i:i + size] for i in range(0, len(items), size))


class IndiaFeed:
    def __init__(self, token: str, transport: httpx.BaseTransport | None = None):
        self.api = UpstoxIndia(token, transport)
        self.configured = self.api.configured
        self._universe: Universe | None = None
        self._loaded: date | None = None
        self._pace = threading.Lock()
        self._last = 0.0

    def _get(self, url: str, params: dict | None = None) -> dict:
        with self._pace:
            time.sleep(max(0.0, self._last + MIN_GAP - time.monotonic()))
            self._last = time.monotonic()
        return self.api.http.get(url, self.api._headers(), params).json()

    def universe(self, day: date) -> Universe:
        if self._loaded != day:
            listed = _rows(self.api.http.get(f"{ASSETS}/NSE.json.gz").content)
            try:
                intraday = _rows(self.api.http.get(f"{ASSETS}/NSE_MIS.json.gz").content)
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
                if traded and int(traded) > 0:
                    at = datetime.fromtimestamp(int(traded) / 1000, timezone.utc)
                elif q.get("timestamp") and key.startswith(("NSE_INDEX|", "NSE_FO|")):
                    at = datetime.fromisoformat(q["timestamp"])  # an index has no trades of its own
                    at = at if at.tzinfo else at.replace(tzinfo=INDIA.tz)
                else:
                    continue
                if not q.get("last_price"):
                    continue
                bid, ask = (((depth.get(side) or [{}])[0]).get("price") for side in ("buy", "sell"))
                if not (bid and ask and 0 < bid <= ask):
                    bid = ask = None
                out[key] = Tick(
                    float(q["last_price"]), at, _num(bid), _num(ask), _num(day.get("open")), _num(day.get("high")), _num(day.get("low")),
                    float(q.get("volume") or day.get("volume") or 0),
                    _num(q.get("lower_circuit_limit")), _num(q.get("upper_circuit_limit")))
        return out

    def bars(self, keys: dict[str, str], start: date, end: date) -> dict[str, list[Bar]]:
        out = {}
        for symbol, key in keys.items():
            page = self._get(f"{self.api.BASE}/historical-candle/{urlquote(key, safe='')}/days/1/{end}/{start}")
            out[symbol] = clean([Bar(date.fromisoformat(c[0][:10]), *map(float, c[1:6]))
                                 for c in (page.get("data") or {}).get("candles", [])])
        return out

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
                    row[kind] = {"key": leg["instrument_key"], "bid": book.get("bid_price"), "ask": book.get("ask_price")}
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
            self._universe, self._loaded = parse_us(_rows(self.api.http.get(f"{ASSETS}/US.json.gz").content)), day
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
