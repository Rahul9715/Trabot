"""Market data adapters. Read-only: nothing in this module can place an order.

India uses Upstox. US prices come from Alpaca's free data plan, because the
Upstox US API doesn't offer quotes yet. USD/INR is Frankfurter's daily rate.
Missing data stays missing; no adapter fills a gap with an invented price.
"""
from __future__ import annotations

import codecs
import gzip
import io
import json
import re
import threading
import time
from array import array
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Iterator, Protocol
from urllib.parse import quote as urlquote
from zoneinfo import ZoneInfo

import httpx

from .backtest import clean
from .events import Event, india_ratio, is_news
from .markets import INDIA
from .strategies import Bar


UPSTOX_API = "api.upstox.com"
MIN_GAP = 0.14                   # seconds between Upstox calls, below its limit of 500 a minute
QUOTES_PER_CALL = 500
ADJUSTED = 0.02                  # the previous close differs by this much from the last candle: a split or bonus
BARS_RETRY = 14 * 60             # seconds before asking again for a stock whose latest bar was missing


class DataError(RuntimeError):
    """Data is unavailable or unusable. The message is safe to show in the dashboard."""


@dataclass(frozen=True)
class Quote:
    price: float
    at: datetime  # when the market produced it, not when it was received
    source: str
    bid: float | None = None
    ask: float | None = None
    previous: float | None = None  # the last session's close, adjusted by the exchange for a split or bonus


def previous_close(q: dict) -> float | None:
    """From an Upstox quote, where net_change is the move since the previous close."""
    change = q.get("net_change")
    return None if change is None else (float(q["last_price"]) - float(change) or None)


def _session_bar(q: dict, day: date) -> Bar | None:
    """A finished session's daily bar from an Upstox quote, or None if the quote is from another day or incomplete."""
    ohlc, traded = q.get("ohlc") or {}, q.get("last_trade_time")
    index = (q.get("instrument_token") or "").startswith("NSE_INDEX|")  # an index has no trades of its own
    stamp = ohlc.get("ts") if index else traded
    if not stamp or INDIA.local_date(datetime.fromtimestamp(int(stamp) / 1000, timezone.utc)) != day:
        return None
    prices = [ohlc.get("open"), ohlc.get("high"), ohlc.get("low"), q.get("last_price")]
    volume = q.get("volume") or ohlc.get("volume") or 0
    if not all(prices) or not (volume or index):
        return None
    return Bar(day, *map(float, prices), float(volume))


class StockData(Protocol):
    def configured(self) -> str | None: ...  # None when ready, else what is missing
    def daily_bars(self, symbols: Iterable[str], start: date, end: date) -> dict[str, list[Bar]]: ...
    def quotes(self, symbols: Iterable[str]) -> dict[str, Quote]: ...


def _sane_book(bid, ask) -> tuple[float | None, float | None]:
    """Ignore a one-sided, crossed or very wide book."""
    if bid and ask and 0 < bid <= ask and (ask - bid) / ask <= 0.01:
        return float(bid), float(ask)
    return None, None


def _day(value) -> date | None:
    """A date written as 2027-02-01, 01-02-2027, 01 Feb 2027 or milliseconds."""
    text = str(value or "").strip()
    if text.isdigit() and len(text) >= 12:
        return INDIA.local_date(datetime.fromtimestamp(int(text) / 1000, timezone.utc))
    for size, form in ((10, "%Y-%m-%d"), (10, "%d-%m-%Y"), (10, "%d/%m/%Y"), (11, "%d %b %Y"), (11, "%d-%b-%Y")):
        try:
            return datetime.strptime(text[:size], form).date()
        except ValueError:
            pass
    return None


def _utc(stamp: str) -> datetime:
    # Alpaca sends nanoseconds, which Python 3.10 can't parse.
    return datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", stamp).replace("Z", "+00:00"))


def instrument_rows(raw: bytes) -> Iterator[dict]:
    """Read a gzipped JSON list one object at a time. NSE's list is about 60 MB unpacked, and loading it whole
    needs over 200 MB, which is too much for a small server."""
    decoder, text, buffer = json.JSONDecoder(), codecs.getincrementaldecoder("utf-8")(), ""
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as f:
        while chunk := f.read(1 << 18):
            buffer += text.decode(chunk)
            at = 0
            while (start := buffer.find("{", at)) >= 0:
                try:
                    row, at = decoder.raw_decode(buffer, start)
                except ValueError:
                    break  # the rest of this object is in the next chunk
                yield row
            buffer = buffer[at:]
    if buffer.strip(" \r\n\t,") not in ("]", "[]"):
        raise DataError("The instrument list is incomplete")


class _Http:
    _pace, _last = threading.Lock(), 0.0  # shared, because Upstox counts calls for the whole account
    def __init__(self, transport: httpx.BaseTransport | None = None):
        self.client = httpx.Client(timeout=20, transport=transport, follow_redirects=True)

    def get(self, url: str, headers: dict | None = None, params: dict | None = None) -> httpx.Response:
        host = httpx.URL(url).host
        for attempt in range(3):
            if host == UPSTOX_API:
                with _Http._pace:
                    time.sleep(max(0.0, _Http._last + MIN_GAP - time.monotonic()))
                    _Http._last = time.monotonic()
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

    def __init__(self, token: str, transport: httpx.BaseTransport | None = None,
                 clock=lambda: datetime.now(timezone.utc)):
        self.http = _Http(transport)
        self.token, self.clock = token, clock
        self._closed: tuple[date | None, dict[str, tuple]] = (None, {})  # day -> key -> (its bar, previous close)
        self._keys: dict[str, str] = {}
        self._ticks: dict[str, float] = {}
        self._keys_at = 0.0
        self._bars: dict[str, tuple] = {}  # key -> (start, end, when fetched, numbers), for the latest end day only

    def configured(self) -> str | None:
        return None if self.token else "Set UPSTOX_ANALYTICS_TOKEN in backend/.env to get Indian prices."

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}

    def keys(self) -> dict[str, str]:
        if not self._keys or time.monotonic() - self._keys_at > 86400:
            raw = self.http.get(self.INSTRUMENTS).content
            rows = [r for r in instrument_rows(raw) if r.get("segment") == "NSE_EQ" and r.get("instrument_type") == "EQ"]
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
        keys = self.keys()
        return self.histories({s: keys[s] for s in symbols if s in keys}, start, end)

    def histories(self, keys: dict[str, str], start: date, end: date) -> dict[str, list[Bar]]:
        """Daily bars by symbol. Asks for the day's quotes together, which saves a call for each stock."""
        self._read_close([k for k in keys.values() if self._kept(k, start, end) is None], end)
        return {s: self.history(k, start, end) for s, k in keys.items()}

    def _read_close(self, keys: Iterable[str], day: date) -> None:
        """Upstox adds a day's candle early the next morning. Until then, its quotes have the finished session's prices.

        The close is the last traded price, which can differ slightly from the official one. The official candle
        replaces it when the bars are read again for the next session.
        """
        if self._closed[0] != day:
            self._closed = (day, {})
        found = self._closed[1]
        if not INDIA.is_session(day) or self.clock() < INDIA.session(day).close:
            return
        todo = [k for k in dict.fromkeys(keys) if not found.get(k)]
        for i in range(0, len(todo), QUOTES_PER_CALL):
            part = todo[i:i + QUOTES_PER_CALL]
            page = self.http.get(f"{self.BASE}/market-quote/quotes", self._headers(), {"instrument_key": ",".join(part)}).json()
            for q in (page.get("data") or {}).values():
                if bar := _session_bar(q, day):
                    found[q["instrument_token"]] = bar, previous_close(q)

    def _add_close(self, key: str, bars: list[Bar], day: date) -> list[Bar]:
        """The bars with the day's own added, if the last candle isn't there yet and the quote fits the ones before it."""
        if not bars or bars[-1].day >= day:
            return bars
        got = self._closed[1].get(key)
        # A split changes the previous close, but not yet the older candles. Wait for the official ones then.
        if not got or not got[1] or abs(got[1] / bars[-1].close - 1) > ADJUSTED:
            return bars
        return clean([*bars, got[0]])

    def _kept(self, key: str, start: date, end: date) -> array | None:
        """Bars already fetched for this end day, by the stock desk or the scanner."""
        first, last, at, numbers = self._bars.get(key, (None, None, 0, None))
        if last != end or first > start:
            return None
        complete = len(numbers) and numbers[-6] == end.toordinal()
        return numbers if complete or time.monotonic() - at < BARS_RETRY else None

    def history(self, key: str, start: date, end: date) -> list[Bar]:
        numbers = self._kept(key, start, end)
        if numbers is None:
            r = self.http.get(f"{self.BASE}/historical-candle/{urlquote(key, safe='')}/days/1/{end}/{start}", self._headers())
            bars = clean([Bar(date.fromisoformat(c[0][:10]), *map(float, c[1:6]))
                          for c in (r.json().get("data") or {}).get("candles", [])])
            bars = self._add_close(key, bars, end)
            # Plain numbers take about 14 MB for every liquid stock. Bar objects would take several times that.
            numbers = array("d", (n for b in bars for n in (b.day.toordinal(), *b[1:])))
            for old in [k for k, kept in list(self._bars.items()) if kept[1] < end]:
                self._bars.pop(old, None)
            self._bars[key] = (start, end, time.monotonic(), numbers)
            return bars
        first = start.toordinal()
        return [Bar(date.fromordinal(int(numbers[i])), *numbers[i + 1:i + 6])
                for i in range(0, len(numbers), 6) if numbers[i] >= first]

    def warm(self, symbols, start, end, limit: int) -> int:
        """Fetch up to `limit` stocks that daily_bars would still have to ask for. Returns how many are left."""
        keys = self.keys()
        todo = [keys[s] for s in symbols if s in keys and self._kept(keys[s], start, end) is None]
        self._read_close(todo[:limit], end)
        for key in todo[:limit]:
            self.history(key, start, end)
        return max(0, len(todo) - limit)

    def holidays(self) -> dict[date, str]:
        """Days NSE is closed this year, as Upstox lists them now."""
        page = self.http.get("https://api.upstox.com/v2/market/holidays", self._headers()).json()
        return {date.fromisoformat(h["date"][:10]): str(h.get("description") or "holiday")[:60] for h in page.get("data") or []
                if h.get("holiday_type") == "TRADING_HOLIDAY" and "NSE" in (h.get("closed_exchanges") or [])}

    def events(self, held: dict[str, str], start: date, end: date) -> dict[str, list[Event]]:
        """Listed bonus issues, splits and rights issues between two days, then the past week's news about them."""
        out: dict[str, list[Event]] = {s: [] for s in held}
        failed = None
        for symbol, key in held.items():
            try:
                page = self.http.get(f"https://api.upstox.com/v2/fundamentals/{key.split('|')[-1]}/corporate-actions", self._headers()).json()
            except DataError as e:
                failed = e
                continue
            for a in page.get("data") or []:
                kind, day = str(a.get("name") or "").strip().lower(), _day(a.get("expiry_date"))
                if kind in ("bonus", "split", "rights") and day and start <= day <= end:
                    out[symbol].append(Event(f"{a.get('ratio') or ''} {kind}{' issue' if kind != 'split' else ''}, ex-date {day:%d %b %Y}.".strip(),
                                             day, india_ratio(kind, a.get("ratio"))))
        names = {k: s for s, k in held.items()}
        for part in (list(names)[i:i + 30] for i in range(0, len(names), 30)):
            page = self.http.get("https://api.upstox.com/v2/news", self._headers(),
                                 {"category": "instrument_keys", "instrument_keys": ",".join(part)}).json()
            for key, items in (page.get("data") or {}).items():
                titles = dict.fromkeys(" ".join(str(n.get("heading") or "").split())[:160] for n in items or [])
                if key in names:
                    out[names[key]] += [Event(f"News: {t}.") for t in titles if is_news(t)][:2]
        if failed:
            raise failed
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
                                "Upstox", *_sane_book(bid, ask), previous_close(q))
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
        symbols = list(symbols)
        if len(symbols) > 400:  # keep the address of each request short
            return {s: b for i in range(0, len(symbols), 400)
                    for s, b in self.daily_bars(symbols[i:i + 400], start, end).items()}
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

    def events(self, held: dict[str, str], start: date, end: date) -> dict[str, list[Event]]:
        """Splits and stock dividends between two days."""
        page = self.http.get("https://data.alpaca.markets/v1/corporate-actions", self._headers(), {
            "symbols": ",".join(held), "types": "forward_split,reverse_split,stock_dividend", "limit": 1000,
            "start": start.isoformat(), "end": end.isoformat()}).json()
        out: dict[str, list[Event]] = {s: [] for s in held}
        for kind, rows in (page.get("corporate_actions") or {}).items():
            for a in rows or []:
                symbol, day = a.get("symbol"), _day(a.get("ex_date"))
                if symbol not in out or not day:
                    continue
                new, old, rate = (float(a.get(k) or 0) for k in ("new_rate", "old_rate", "rate"))
                ratio = 1 + rate if kind.startswith("stock_dividend") and rate else new / old if new and old else None
                what = f"{new:g} for {old:g} split" if new and old else "split" if "split" in kind else "stock dividend"
                out[symbol].append(Event(f"{what}, ex-date {day:%d %b %Y}.", day, ratio))
        return out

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
