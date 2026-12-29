"""Upstox order API for the stock desk. This is the only module here that can place a real order.

Every call ends in one of three ways, and callers must treat them differently:
  a result          Upstox answered.
  BrokerRejected    Upstox answered no, so nothing was placed or changed.
  BrokerUnknown     No clear answer. The order may exist, so it must be looked up and never resent.

Docs (read 2026-12-28): https://upstox.com/developer/api-documentation/v3/place-order/ (India) and
https://upstox.com/developer/api-documentation/us-stocks/place-order (US). Orders that Upstox holds (read 2026-12-29):
https://upstox.com/developer/api-documentation/place-gtt-order/
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from .data import DataError

IST = ZoneInfo("Asia/Kolkata")
TOKEN_ENDS = time(3, 30)  # Upstox ends every access token at 3:30 AM India time


class BrokerRejected(DataError):
    """Upstox refused the request. Nothing was placed."""


class BrokerUnknown(DataError):
    """Upstox gave no clear answer. The request may have gone through."""


class LoginNeeded(BrokerRejected):
    """There is no valid Upstox login for today."""


def token_expiry(now: datetime) -> datetime:
    local = now.astimezone(IST)
    end = datetime.combine(local.date(), TOKEN_ENDS, IST)
    return end if local < end else end + timedelta(days=1)


class BrokerSession:
    """Today's Upstox access token, in a file only this user can read.

    It is not in the database, so database backups never contain it.
    """

    def __init__(self, path: str | Path, clock=lambda: datetime.now(timezone.utc)):
        self.path, self.clock = Path(path), clock
        self._lock = threading.Lock()

    def save(self, token: str) -> datetime:
        if not token:
            raise ValueError("Upstox returned no access token")
        now = self.clock()
        expires = token_expiry(now)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.unlink(missing_ok=True)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"token": token, "expires": expires.isoformat()}, f)
            os.replace(tmp, self.path)
        return expires

    def clear(self, token: str | None = None) -> None:
        """Forget the login. With token given, only if it is still the current one."""
        with self._lock:
            if token is None or (self._read() or {}).get("token") == token:
                self.path.unlink(missing_ok=True)

    def _read(self) -> dict | None:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return None

    def _current(self) -> dict | None:
        saved = self._read()
        try:
            return saved if saved and self.clock() < datetime.fromisoformat(saved["expires"]) else None
        except (KeyError, ValueError):
            return None

    @property
    def expires(self) -> str | None:
        return (self._current() or {}).get("expires")

    def token(self) -> str:
        saved = self._current()
        if not saved:
            raise LoginNeeded("Log in to Upstox. Its login ends at 3:30 AM India time every day.")
        return saved["token"]


@dataclass(frozen=True)
class OrderState:
    broker_id: str
    status: str
    filled: float
    average_price: float
    message: str = ""

    @property
    def done(self) -> bool:
        # Any status that isn't listed counts as still open, so an order is never dropped by mistake.
        return self.status in {"complete", "rejected", "cancelled", "cancelled after market order",  # India
                               "cancelled_partially", "failed", "failed_partially", "expired"}       # US


@dataclass(frozen=True)
class Leg:
    strategy: str          # ENTRY, STOPLOSS or TARGET
    status: str
    side: str
    price: float           # the trigger
    order_id: str | None   # set once the leg has become an order
    message: str = ""

    @property
    def alive(self) -> bool:
        # Any status that isn't listed counts as alive, so an order is never forgotten by mistake.
        return self.status not in {"cancelled", "expired", "failed", "completed"}


@dataclass(frozen=True)
class Gtt:
    """An order that Upstox holds until its price is reached. Works without a login or Trabot."""
    id: str
    key: str
    qty: float
    legs: tuple[Leg, ...]

    @property
    def entry(self) -> Leg | None:
        return next((x for x in self.legs if x.strategy == "ENTRY"), None)


class UpstoxBroker:
    API = "https://api.upstox.com/v2"
    ORDERS = "https://api-hft.upstox.com/v3"
    GTT = "https://api.upstox.com/v3/order/gtt"

    def __init__(self, session: BrokerSession, transport: httpx.BaseTransport | None = None):
        self.session = session
        self.client = httpx.Client(timeout=15, transport=transport)  # no redirects: an order is sent once

    def _call(self, method: str, url: str, **kwargs):
        """One attempt, never repeated here."""
        token = self.session.token()
        try:
            r = self.client.request(method, url, headers={
                "Authorization": f"Bearer {token}", "Accept": "application/json"}, **kwargs)
        except httpx.HTTPError as e:
            raise BrokerUnknown(f"Upstox can't be reached ({type(e).__name__})") from e
        try:
            body = r.json()
        except ValueError:
            body = None
        if r.status_code == 401:
            self.session.clear(token)
            raise LoginNeeded("Upstox ended the login. Log in to Upstox again.")
        if 400 <= r.status_code < 500 and r.status_code != 408:
            raise BrokerRejected(self._reason(body) or f"Upstox answered with error {r.status_code}")
        if r.status_code != 200 or body is None or (isinstance(body, dict) and body.get("status") == "error"):
            raise BrokerUnknown(self._reason(body) or f"Upstox gave no clear answer (code {r.status_code})")
        return body

    @staticmethod
    def _reason(body) -> str:
        errors = body.get("errors") if isinstance(body, dict) else None
        if not (isinstance(errors, list) and errors and isinstance(errors[0], dict)):
            return ""
        e = errors[0]
        code = e.get("errorCode") or e.get("error_code")
        return f"Upstox: {e.get('message') or 'request refused'}{f' ({code})' if code else ''}"[:300]

    def _data(self, method: str, url: str, **kwargs):
        body = self._call(method, url, **kwargs)
        return body.get("data") if isinstance(body, dict) else body  # the India order book may be a bare list

    # ── orders ──────────────────────────────────────────────────────────────
    def place(self, market: str, key: str, side: str, qty: float, limit: float | None, tag: str) -> str:
        """Send one day order. limit=None is a market order. Returns the Upstox order id."""
        kind = "MARKET" if limit is None else "LIMIT"
        if market == "IN":
            data = self._data("POST", f"{self.ORDERS}/order/place", json={
                "quantity": int(qty), "product": "D", "validity": "DAY", "price": limit or 0, "tag": tag,
                "instrument_token": key, "order_type": kind, "transaction_type": side, "disclosed_quantity": 0,
                "trigger_price": 0, "is_amo": False, "slice": False, "market_protection": -1})
            ids = (data or {}).get("order_ids") or []
            order_id = ids[0] if len(ids) == 1 else None
        else:
            body = {"instrument_key": key, "transaction_type": side, "order_type": kind, "validity": "DAY",
                    "quantity": qty, "tag": tag}
            if limit is not None:
                body["price"] = limit
            order_id = ((self._data("POST", f"{self.API}/us/order/place", json=body)) or {}).get("order_id")
        if not order_id:
            raise BrokerUnknown("Upstox accepted the request but returned no order number")
        return str(order_id)

    def cancel(self, market: str, broker_id: str) -> None:
        url = f"{self.ORDERS}/order/cancel" if market == "IN" else f"{self.API}/us/order/cancel"
        self._call("DELETE", url, params={"order_id": broker_id})

    def order(self, market: str, broker_id: str) -> OrderState:
        prefix = "" if market == "IN" else "/us"
        row = self._data("GET", f"{self.API}{prefix}/order/details", params={"order_id": broker_id})
        if not isinstance(row, dict) or str(row.get("order_id")) != broker_id:
            raise BrokerUnknown("Upstox returned details for a different order")
        return self._state(row)

    def find(self, market: str, key: str, side: str, qty: float, tag: str) -> tuple[OrderState | None, list[str]]:
        """Look for an order by our tag in today's order book.

        Also returns ids of orders with the same stock, side and quantity but no tag. One of those could be
        ours, so the caller must not conclude that the order was never placed.
        """
        prefix = "" if market == "IN" else "/us"
        rows = self._data("GET", f"{self.API}{prefix}/order/retrieve-all")
        if not isinstance(rows, list):
            raise BrokerUnknown("Upstox didn't return an order book")
        for r in rows:
            if r.get("tag") == tag:
                return self._state(r), []
        return None, [str(r.get("order_id")) for r in rows
                      if not r.get("tag") and key in (r.get("instrument_token"), r.get("instrument_key"))
                      and r.get("transaction_type") == side and abs(float(r.get("quantity") or 0) - qty) < 1e-6]

    @staticmethod
    def _state(row: dict) -> OrderState:
        return OrderState(str(row.get("order_id")), str(row.get("status") or "").lower(),
                          float(row.get("filled_quantity") or 0), float(row.get("average_price") or 0),
                          str(row.get("status_message") or row.get("status_message_raw") or "")[:300])

    # ── orders that Upstox holds, India only ─────────────────────────────────
    def place_gtt(self, key: str, side: str, qty: float, rules: list[dict]) -> str:
        """One order with up to three legs. The entry is on the given side, the stop and target on the other."""
        return self._gtt_id(self._data("POST", f"{self.GTT}/place", json={
            "type": "MULTIPLE" if len(rules) > 1 else "SINGLE", "quantity": int(qty), "product": "D", "rules": rules,
            "instrument_token": key, "transaction_type": side}))

    def modify_gtt(self, gtt_id: str, qty: float, rules: list[dict]) -> None:
        self._gtt_id(self._data("PUT", f"{self.GTT}/modify", json={
            "type": "MULTIPLE" if len(rules) > 1 else "SINGLE", "quantity": int(qty), "rules": rules, "gtt_order_id": gtt_id}))

    @staticmethod
    def _gtt_id(data) -> str:
        ids = (data or {}).get("gtt_order_ids") or []
        if len(ids) != 1:
            raise BrokerUnknown("Upstox accepted the request but returned no order number")
        return str(ids[0])

    def cancel_gtt(self, gtt_id: str) -> None:
        self._call("DELETE", f"{self.GTT}/cancel", json={"gtt_order_id": gtt_id})

    def gtts(self, gtt_id: str | None = None) -> list[Gtt]:
        """The orders Upstox still holds. Finished ones are left out."""
        rows = self._data("GET", self.GTT, params={"gtt_order_id": gtt_id} if gtt_id else None)
        if not isinstance(rows, list):
            raise BrokerUnknown("Upstox didn't return a list of the orders it holds")
        try:
            return [Gtt(str(r["gtt_order_id"]), r["instrument_token"], float(r["quantity"]), tuple(
                Leg(x["strategy"], str(x["status"]).lower(), x["transaction_type"], float(x["trigger_price"]),
                    str(x["order_id"]) if x.get("order_id") else None, str(x.get("message") or "")[:300])
                for x in r["rules"])) for r in rows]
        except (KeyError, TypeError, ValueError) as e:
            raise BrokerUnknown("Upstox returned a held order that Trabot can't read") from e

    def gtt(self, gtt_id: str) -> Gtt | None:
        return next((x for x in self.gtts(gtt_id) if x.id == gtt_id), None)

    def sold(self, key: str, since: date, today: date, ignore: set[str]) -> tuple[float, float]:
        """(quantity, average price) of a stock's sales, leaving out orders that Trabot sent.

        Today's order book comes first. It is empty the next day, so earlier sales come from the trade history.
        """
        rows = self._data("GET", f"{self.API}/order/retrieve-all")
        if not isinstance(rows, list):
            raise BrokerUnknown("Upstox didn't return an order book")
        found = [(float(r.get("filled_quantity") or 0), float(r.get("average_price") or 0)) for r in rows
                 if r.get("instrument_token") == key and r.get("transaction_type") == "SELL" and str(r.get("order_id")) not in ignore]
        found = [x for x in found if x[0] > 0]
        if not found and since < today:
            rows = self._data("GET", f"{self.API}/charges/historical-trades", params={
                "segment": "EQ", "start_date": since.isoformat(), "end_date": today.isoformat(), "page_number": 1, "page_size": 1000})
            if not isinstance(rows, list):
                raise BrokerUnknown("Upstox didn't return a trade history")
            found = [(float(r["quantity"]), float(r["price"])) for r in rows
                     if r.get("instrument_token") == key and r.get("transaction_type") == "SELL"]
        qty = sum(q for q, _ in found)
        return qty, sum(q * p for q, p in found) / qty if qty else 0.0

    # ── account ─────────────────────────────────────────────────────────────
    def shares(self, market: str, key: str) -> float:
        """Shares of one stock in the account, including any the user bought themselves."""
        if market == "US":
            rows = self._data("GET", f"{self.API}/us/portfolio/holdings") or []
            return sum(float(r.get("quantity") or 0) for r in rows if r.get("instrument_key") == key)
        held = self._data("GET", f"{self.API}/portfolio/long-term-holdings") or []
        today = self._data("GET", f"{self.API}/portfolio/short-term-positions") or []
        return (sum(float(r.get("quantity") or 0) + float(r.get("t1_quantity") or 0)
                    for r in held if r.get("instrument_token") == key)
                + sum(float(r.get("quantity") or 0)
                      for r in today if r.get("instrument_token") == key and r.get("product") == "D"))

    def funds(self, market: str) -> float:
        """Money ready to trade with, in the market's currency."""
        try:
            if market == "US":
                return float(self._data("GET", f"{self.API}/us/funds")["available_to_trade"])
            data = self._data("GET", "https://api.upstox.com/v3/user/get-funds-and-margin")
            return float(data["available_to_trade"]["cash_available_to_trade"]["total"])
        except (KeyError, TypeError, ValueError) as e:
            raise BrokerUnknown("Upstox returned a funds answer that Trabot can't read") from e
