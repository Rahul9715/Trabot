"""Market data adapters. Read-only: nothing in this module can place an order.

India uses Upstox. US prices come from Alpaca's free data plan, because the
Upstox US API doesn't offer quotes yet. USD/INR is Frankfurter's daily rate.
Missing data stays missing; no adapter fills a gap with an invented price.
"""
from __future__ import annotations

import gzip
import json
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Protocol
from urllib.parse import quote as urlquote
from zoneinfo import ZoneInfo

import httpx

from .backtest import clean
from .strategies import Bar


class DataError(RuntimeError):
    """Data is unavailable or unusable. The message is safe to show in the dashboard."""


@dataclass(frozen=True)
class Quote:
    price: float
    at: datetime  # when the market produced it, not when it was received
    source: str
    bid: float | None = None
    ask: float | None = None


class StockData(Protocol):
    def configured(self) -> str | None: ...  # None when ready, else what is missing
    def daily_bars(self, symbols: Iterable[str], start: date, end: date) -> dict[str, list[Bar]]: ...
    def quotes(self, symbols: Iterable[str]) -> dict[str, Quote]: ...


def _sane_book(bid, ask) -> tuple[float | None, float | None]:
    """Ignore a one-sided, crossed or very wide book."""
    if bid and ask and 0 < bid <= ask and (ask - bid) / ask <= 0.01:
        return float(bid), float(ask)
    return None, None


def _utc(stamp: str) -> datetime:
    # Alpaca sends nanoseconds, which Python 3.10 can't parse.
    return datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", stamp).replace("Z", "+00:00"))


class _Http:
    def __init__(self, transport: httpx.BaseTransport | None = None):
        self.client = httpx.Client(timeout=20, transport=transport, follow_redirects=True)

    def get(self, url: str, headers: dict | None = None, params: dict | None = None) -> httpx.Response:
        host = httpx.URL(url).host
        for attempt in range(3):
            try:
                r = self.client.get(url, headers=headers, params=params)
            except httpx.HTTPError as e:
                if attempt == 2:
                    raise DataError(f"{host} can't be reached ({type(e).__name__})") from e
            else:
                if r.status_code in (401, 403):
                    raise DataError(f"{host} refused the login ({r.status_code}). Check or renew the token.")
                if r.status_code < 400:
                    return r
                if (r.status_code != 429 and r.status_code < 500) or attempt == 2:
                    raise DataError(f"{host} answered with error {r.status_code}")
            time.sleep(0.5 * 2 ** attempt)
        raise DataError(f"{host} can't be reached")


class UpstoxIndia:
    BASE = "https://api.upstox.com/v3"
    INSTRUMENTS = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"

    def __init__(self, token: str, transport: httpx.BaseTransport | None = None):
        self.http = _Http(transport)
        self.token = token
        self._keys: dict[str, str] = {}
        self._ticks: dict[str, float] = {}
        self._keys_at = 0.0

    def configured(self) -> str | None:
        return None if self.token else "Set UPSTOX_ANALYTICS_TOKEN in backend/.env to get Indian prices."

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}

    def keys(self) -> dict[str, str]:
        if not self._keys or time.monotonic() - self._keys_at > 86400:
            raw = self.http.get(self.INSTRUMENTS).content
            rows = json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)
            rows = [r for r in rows if r.get("segment") == "NSE_EQ" and r.get("instrument_type") == "EQ"]
            self._keys = {r["trading_symbol"]: r["instrument_key"] for r in rows}
            # The file gives the price step in paise.
            self._ticks = {r["trading_symbol"]: float(r["tick_size"]) / 100 for r in rows if r.get("tick_size")}
            self._keys_at = time.monotonic()
        return self._keys

    def tick(self, symbol: str) -> float | None:
        """Smallest price step in rupees, or None if the instrument file doesn't say."""
        self.keys()
        return self._ticks.get(symbol)

    def daily_bars(self, symbols, start, end):
        keys, out = self.keys(), {}
        for s in symbols:
            if s not in keys:
                continue
            r = self.http.get(f"{self.BASE}/historical-candle/{urlquote(keys[s], safe='')}/days/1/{end}/{start}",
                              self._headers())
            out[s] = clean([Bar(date.fromisoformat(c[0][:10]), *map(float, c[1:6]))
                            for c in r.json().get("data", {}).get("candles", [])])
        return out

    def quotes(self, symbols):
        keys = {s: k for s, k in self.keys().items() if s in set(symbols)}
        if not keys:
            return {}
        by_key = {k: s for s, k in keys.items()}
        r = self.http.get(f"{self.BASE}/market-quote/quotes", self._headers(),
                          {"instrument_key": ",".join(by_key)})
        out = {}
        for q in (r.json().get("data") or {}).values():
            symbol, traded = by_key.get(q.get("instrument_token")), q.get("last_trade_time")
            if not symbol or not q.get("last_price") or not traded:
                continue
            depth = q.get("depth") or {}
            bid, ask = (((depth.get(side) or [{}])[0]).get("price") for side in ("buy", "sell"))
            out[symbol] = Quote(float(q["last_price"]), datetime.fromtimestamp(int(traded) / 1000, timezone.utc),
                                "Upstox", *_sane_book(bid, ask))
        return out


class AlpacaUS:
    BASE = "https://data.alpaca.markets/v2/stocks"
    TZ = ZoneInfo("America/New_York")

    def __init__(self, key: str, secret: str, transport: httpx.BaseTransport | None = None):
        self.http = _Http(transport)
        self.key, self.secret = key, secret

    def configured(self) -> str | None:
        if self.key and self.secret:
            return None
        return "Set ALPACA_API_KEY_ID and ALPACA_API_SECRET_KEY in backend/.env to get US prices."

    def _headers(self) -> dict:
        return {"APCA-API-KEY-ID": self.key, "APCA-API-SECRET-KEY": self.secret}

    def daily_bars(self, symbols, start, end):
        # The free plan serves full-market history once it is at least 15 minutes old.
        now = datetime.now(timezone.utc)
        until = min(now - timedelta(minutes=16), datetime(end.year, end.month, end.day, tzinfo=timezone.utc)
                    + timedelta(days=1))
        params = {"symbols": ",".join(symbols), "timeframe": "1Day", "adjustment": "split", "feed": "sip",
                  "start": start.isoformat(), "end": until.strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": 10000}
        out: dict[str, list[Bar]] = {}
        while True:
            page = self.http.get(f"{self.BASE}/bars", self._headers(), params).json()
            for s, rows in (page.get("bars") or {}).items():
                out.setdefault(s, []).extend(
                    Bar(_utc(b["t"]).astimezone(self.TZ).date(),
                        *(float(b[k]) for k in "ohlcv")) for b in rows)
            if not page.get("next_page_token"):
                return {s: clean([b for b in rows if b.day <= end]) for s, rows in out.items()}
            params["page_token"] = page["next_page_token"]

    def quotes(self, symbols):
        symbols = list(symbols)
        if not symbols:
            return {}
        page = self.http.get(f"{self.BASE}/snapshots", self._headers(),
                             {"symbols": ",".join(symbols), "feed": "iex"}).json()
        out = {}
        for s, snap in page.items():
            trade, book = (snap or {}).get("latestTrade"), (snap or {}).get("latestQuote") or {}
            if not trade or not trade.get("p"):
                continue
            price, at = float(trade["p"]), _utc(trade["t"])
            bid, ask = _sane_book(book.get("bp"), book.get("ap"))
            if bid and ask and _utc(book["t"]) > at:  # a live book beats an older last trade
                price, at = (bid + ask) / 2, _utc(book["t"])
            out[s] = Quote(price, at, "Alpaca IEX", bid, ask)
        return out


class FrankfurterFx:
    URL = "https://api.frankfurter.dev/v2/rate/usd/inr"

    def __init__(self, transport: httpx.BaseTransport | None = None):
        self.http = _Http(transport)

    def usd_inr(self) -> tuple[float, date]:
        r = self.http.get(self.URL).json()
        rate, day = float(r["rate"]), date.fromisoformat(r["date"])
        if not 40 < rate < 250:
            raise DataError(f"USD/INR rate of {rate} looks wrong, so it was ignored")
        return rate, day
