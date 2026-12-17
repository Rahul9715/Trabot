"""Verified option-chain data.

Option prices, Greeks, lot sizes and margins come only from the broker
(Upstox API v2). Nothing in this package estimates or invents them. When the
data is missing, stale or incomplete, ``verify_legs`` returns reasons and the
candidate is blocked.

Upstox endpoints used (documented at https://upstox.com/developer/api-documentation/):
- GET  /v2/option/contract?instrument_key=...           -> expiries and lot_size
- GET  /v2/option/chain?instrument_key=...&expiry_date=  -> bid/ask/ltp/oi + Greeks
- POST /v2/charges/margin                                -> broker margin (with hedge benefit)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone, date

import httpx

UPSTOX_API = "https://api.upstox.com/v2"
VERIFIED_SOURCE = "upstox_api_v2"


@dataclass
class OptionQuote:
    instrument_key: str
    strike: float
    option_type: str            # "CE" | "PE"
    bid: float | None
    ask: float | None
    ltp: float | None
    oi: float | None = None
    volume: float | None = None
    greeks: dict | None = None  # as reported by the broker, never computed here


@dataclass
class OptionChainSnapshot:
    underlying: str             # display name, e.g. NIFTY
    underlying_key: str         # e.g. "NSE_INDEX|Nifty 50"
    expiry: str                 # YYYY-MM-DD
    spot: float | None
    lot_size: int | None
    fetched_at: str             # ISO UTC
    source: str
    quotes: dict = field(default_factory=dict)   # (strike, "CE"/"PE") -> OptionQuote

    def strikes(self) -> list[float]:
        return sorted({k[0] for k in self.quotes})

    def quote(self, strike: float, option_type: str) -> OptionQuote | None:
        return self.quotes.get((float(strike), option_type))

    def age_seconds(self, now: datetime | None = None) -> float:
        now = now or datetime.now(timezone.utc)
        return (now - datetime.fromisoformat(self.fetched_at)).total_seconds()

    def atm_strike(self) -> float | None:
        if self.spot is None or not self.quotes:
            return None
        return min(self.strikes(), key=lambda s: (abs(s - self.spot), s))

    def strike_step(self) -> float | None:
        s = self.strikes()
        diffs = [round(b - a, 4) for a, b in zip(s, s[1:]) if b - a > 0]
        return min(diffs) if diffs else None

    def strike_offset(self, base: float, steps: int) -> float | None:
        """Strike ``steps`` listed strikes away from ``base`` (positive = higher)."""
        s = self.strikes()
        if base not in s:
            return None
        i = s.index(base) + steps
        return s[i] if 0 <= i < len(s) else None


def verify_snapshot(snap: OptionChainSnapshot | None, max_age_seconds: float) -> list[str]:
    if snap is None:
        return ["No verified option-chain data. Connect Upstox (UPSTOX_ACCESS_TOKEN) and scan again."]
    problems = []
    if snap.source != VERIFIED_SOURCE:
        problems.append(f"Option data source '{snap.source}' is not a verified broker feed.")
    if not snap.lot_size or snap.lot_size <= 0:
        problems.append("Lot size not reported by the broker contract list.")
    if snap.spot is None or snap.spot <= 0:
        problems.append("Underlying spot price missing from the option chain.")
    age = snap.age_seconds()
    if age > max_age_seconds:
        problems.append(f"Option-chain data is {age:.0f}s old (limit {max_age_seconds:.0f}s). Scan again.")
    if not snap.quotes:
        problems.append("Option chain returned no strikes.")
    return problems


def verify_leg_quote(q: OptionQuote | None, side: str, max_spread_pct: float) -> list[str]:
    if q is None:
        return ["Strike not present in the option chain."]
    problems = []
    if not q.bid or not q.ask or q.bid <= 0 or q.ask <= 0:
        problems.append(f"{q.instrument_key}: no live bid/ask (market closed or illiquid).")
        return problems
    if q.ask < q.bid:
        problems.append(f"{q.instrument_key}: crossed quote (ask < bid).")
        return problems
    mid = (q.bid + q.ask) / 2
    spread_pct = (q.ask - q.bid) / mid * 100
    if spread_pct > max_spread_pct:
        problems.append(f"{q.instrument_key}: bid/ask spread {spread_pct:.1f}% exceeds {max_spread_pct}%.")
    return problems


def fill_price(q: OptionQuote, side: str) -> float:
    """Conservative paper fill: pay the ask when buying, receive the bid when selling."""
    return float(q.ask if side.upper() == "BUY" else q.bid)


# ── Upstox parsing ───────────────────────────────────────────────────────────

def _num(v):
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def parse_upstox_chain(payload: dict, underlying: str, underlying_key: str, expiry: str,
                       lot_size: int | None, fetched_at: str | None = None,
                       source: str = VERIFIED_SOURCE) -> OptionChainSnapshot:
    """Parse the GET /v2/option/chain response into a snapshot."""
    rows = payload.get("data") or []
    spot = None
    quotes = {}
    for row in rows:
        strike = _num(row.get("strike_price"))
        if strike is None:
            continue
        spot = _num(row.get("underlying_spot_price")) or spot
        for key, typ in (("call_options", "CE"), ("put_options", "PE")):
            leg = row.get(key) or {}
            md = leg.get("market_data") or {}
            ik = leg.get("instrument_key")
            if not ik:
                continue
            greeks = leg.get("option_greeks") or None
            quotes[(strike, typ)] = OptionQuote(
                instrument_key=ik, strike=strike, option_type=typ,
                bid=_num(md.get("bid_price")), ask=_num(md.get("ask_price")), ltp=_num(md.get("ltp")),
                oi=_num(md.get("oi")), volume=_num(md.get("volume")), greeks=greeks)
    return OptionChainSnapshot(underlying=underlying, underlying_key=underlying_key, expiry=expiry,
                               spot=spot, lot_size=lot_size,
                               fetched_at=fetched_at or datetime.now(timezone.utc).isoformat(),
                               source=source, quotes=quotes)


def pick_expiry(contracts: list[dict], rule: str, today: date | None = None) -> tuple[str | None, int | None]:
    """Choose an expiry from the /v2/option/contract list. Returns (expiry, lot_size).

    rule "nearest": the first expiry on or after today.
    rule "monthly": the last expiry in the month of the nearest expiry.
    """
    today = today or date.today()
    by_expiry: dict[str, int | None] = {}
    for c in contracts:
        exp = str(c.get("expiry", ""))[:10]
        if not exp:
            continue
        try:
            if date.fromisoformat(exp) < today:
                continue
        except ValueError:
            continue
        lot = c.get("lot_size")
        by_expiry.setdefault(exp, int(lot) if lot else None)
    if not by_expiry:
        return None, None
    ordered = sorted(by_expiry)
    chosen = ordered[0]
    if rule == "monthly":
        month = chosen[:7]
        chosen = [e for e in ordered if e[:7] == month][-1]
    return chosen, by_expiry[chosen]


class UpstoxOptionData:
    """Reads option data from Upstox with the user's own access token."""

    def __init__(self, token: str, timeout: float = 10.0):
        self.token = token
        self.timeout = timeout

    def _headers(self):
        return {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}

    def contracts(self, underlying_key: str) -> list[dict]:
        with httpx.Client(timeout=self.timeout) as c:
            r = c.get(f"{UPSTOX_API}/option/contract", params={"instrument_key": underlying_key},
                      headers=self._headers())
            r.raise_for_status()
            return r.json().get("data") or []

    def chain(self, underlying: str, underlying_key: str, expiry_rule: str) -> OptionChainSnapshot:
        expiry, lot = pick_expiry(self.contracts(underlying_key), expiry_rule)
        if not expiry:
            raise RuntimeError(f"No upcoming expiry found for {underlying_key}.")
        with httpx.Client(timeout=self.timeout) as c:
            r = c.get(f"{UPSTOX_API}/option/chain",
                      params={"instrument_key": underlying_key, "expiry_date": expiry},
                      headers=self._headers())
            r.raise_for_status()
            payload = r.json()
        return parse_upstox_chain(payload, underlying, underlying_key, expiry, lot)

    def margin(self, legs: list[dict]) -> dict:
        """Broker margin for a basket of legs (hedge benefit included in final_margin)."""
        body = {"instruments": [{"instrument_key": l["instrument_key"], "quantity": int(l["quantity"]),
                                 "product": "D", "transaction_type": l["side"],
                                 "price": float(l["premium"])} for l in legs]}
        with httpx.Client(timeout=self.timeout) as c:
            r = c.post(f"{UPSTOX_API}/charges/margin", json=body,
                       headers={**self._headers(), "Content-Type": "application/json"})
            r.raise_for_status()
            data = r.json().get("data") or {}
        final = _num(data.get("final_margin"))
        if final is None:
            raise RuntimeError("Broker margin response had no final_margin.")
        return {"final_margin": final, "required_margin": _num(data.get("required_margin")),
                "source": VERIFIED_SOURCE, "fetched_at": datetime.now(timezone.utc).isoformat()}
