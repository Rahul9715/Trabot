import os, httpx, urllib.parse
from datetime import date
from .config import (
    UPSTOX_CLIENT_ID, UPSTOX_CLIENT_SECRET, UPSTOX_REDIRECT_URI,
    UPSTOX_ACCESS_TOKEN, UPSTOX_MODE, UPSTOX_SANDBOX_TOKEN
)

class UpstoxClient:
    AUTH = "https://api.upstox.com/v2"
    LIVE_ORDERS = "https://api-hft.upstox.com/v3"
    SANDBOX_ORDERS = "https://sandbox.upstox.com/v3"

    def login_url(self, state: str):
        if not UPSTOX_CLIENT_ID:
            raise RuntimeError("Set UPSTOX_CLIENT_ID first.")
        params = {
            "client_id": UPSTOX_CLIENT_ID,
            "redirect_uri": UPSTOX_REDIRECT_URI,
            "response_type": "code",
            "state": state,
        }
        return "https://api.upstox.com/v2/login/authorization/dialog?" + urllib.parse.urlencode(params)

    async def exchange_code(self, code: str):
        data = {
            "code": code, "client_id": UPSTOX_CLIENT_ID,
            "client_secret": UPSTOX_CLIENT_SECRET,
            "redirect_uri": UPSTOX_REDIRECT_URI,
            "grant_type": "authorization_code",
        }
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.post(f"{self.AUTH}/login/authorization/token", data=data,
                                  headers={"Accept":"application/json"})
            r.raise_for_status()
            return r.json()

    def token(self):
        if UPSTOX_MODE == "sandbox":
            if not UPSTOX_SANDBOX_TOKEN:
                raise RuntimeError("Set UPSTOX_SANDBOX_TOKEN for sandbox API calls.")
            return UPSTOX_SANDBOX_TOKEN
        if not UPSTOX_ACCESS_TOKEN:
            raise RuntimeError("Set UPSTOX_ACCESS_TOKEN. Do not paste it into chat.")
        return UPSTOX_ACCESS_TOKEN

    async def place_order(self, order: dict, sandbox: bool = True):
        base = self.SANDBOX_ORDERS if sandbox else self.LIVE_ORDERS
        payload = {
            "quantity": order["quantity"],
            "product": order["product"],
            "validity": "DAY",
            "price": order.get("limit_price", 0),
            "tag": order["tag"][:20],
            "instrument_token": order["instrument_token"],
            "order_type": order.get("order_type", "LIMIT"),
            "transaction_type": order["side"],
            "disclosed_quantity": 0,
            "trigger_price": order.get("trigger_price", 0),
            "is_amo": False,
            "slice": False,
        }
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.post(f"{base}/order/place", json=payload,
                headers={"Authorization": f"Bearer {self.token()}",
                         "Accept":"application/json","Content-Type":"application/json"})
            r.raise_for_status()
            return r.json()


# ── Read-only market data (option chain). Never places orders. ───────────────
INDEX_KEYS = {"NIFTY": "NSE_INDEX|Nifty 50", "BANKNIFTY": "NSE_INDEX|Nifty Bank",
              "FINNIFTY": "NSE_INDEX|Nifty Fin Service", "MIDCPNIFTY": "NSE_INDEX|NIFTY MID SELECT"}


def _data_token() -> str:
    # Option-chain data needs a live data token; sandbox token only works on sandbox order APIs.
    return UPSTOX_ACCESS_TOKEN or UPSTOX_SANDBOX_TOKEN or ""


async def _get(path: str, params: dict):
    tok = _data_token()
    if not tok:
        raise RuntimeError("No Upstox token: set UPSTOX_ACCESS_TOKEN (read-only market data).")
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.get(f"https://api.upstox.com/v2{path}", params=params,
                        headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"})
        r.raise_for_status()
        return r.json().get("data", [])


async def option_expiries(underlying: str):
    """Returns (sorted expiry dates, lot_size) from the option contract list."""
    key = INDEX_KEYS.get(underlying.upper(), underlying)
    rows = await _get("/option/contract", {"instrument_key": key})
    expiries = sorted({str(r["expiry"])[:10] for r in rows if r.get("expiry")})
    lot = next((int(r["lot_size"]) for r in rows if r.get("lot_size")), None)
    return expiries, lot


async def option_chain(underlying: str, expiry: str):
    """Normalise Upstox chain into [{strike, ce:{ltp,bid,ask,oi,volume,iv,key}, pe:{...}}] and spot."""
    key = INDEX_KEYS.get(underlying.upper(), underlying)
    rows = await _get("/option/chain", {"instrument_key": key, "expiry_date": expiry})
    chain, spot = [], None

    def q(side):
        md, g = side.get("market_data", {}), side.get("option_greeks", {})
        return {"ltp": md.get("ltp"), "bid": md.get("bid_price"), "ask": md.get("ask_price"),
                "oi": md.get("oi"), "volume": md.get("volume"), "iv": g.get("iv"),
                "key": side.get("instrument_key")}

    for r in rows:
        spot = r.get("underlying_spot_price") or spot
        chain.append({"strike": float(r["strike_price"]), "ce": q(r.get("call_options", {})),
                      "pe": q(r.get("put_options", {}))})
    return sorted(chain, key=lambda x: x["strike"]), spot


async def historical_candles(instrument_key: str, interval: str, from_date: str, to_date: str):
    """Returns [(iso_ts, o, h, l, c, v)] ascending. interval e.g. '1minute','30minute','day'."""
    # These become part of the URL path of a request that carries the broker token.
    if interval not in {"1minute", "30minute", "day", "week", "month"}:
        raise ValueError("interval must be 1minute, 30minute, day, week or month.")
    from_date, to_date = (date.fromisoformat(d).isoformat() for d in (from_date, to_date))
    k = urllib.parse.quote(instrument_key, safe="")
    headers = {"Accept": "application/json"}
    if _data_token():
        headers["Authorization"] = f"Bearer {_data_token()}"
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.get(f"https://api.upstox.com/v2/historical-candle/{k}/{interval}/{to_date}/{from_date}", headers=headers)
        r.raise_for_status()
    rows = r.json().get("data", {}).get("candles", [])
    return sorted([(x[0], x[1], x[2], x[3], x[4], x[5]) for x in rows], key=lambda x: x[0])
