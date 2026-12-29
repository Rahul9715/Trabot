import httpx, urllib.parse
from .config import (
    UPSTOX_CLIENT_ID, UPSTOX_CLIENT_SECRET, UPSTOX_REDIRECT_URI,
    UPSTOX_ANALYTICS_TOKEN
)

class UpstoxClient:
    AUTH = "https://api.upstox.com/v2"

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


# ── Read-only market data (option chain). Never places orders. ───────────────
INDEX_KEYS = {"NIFTY": "NSE_INDEX|Nifty 50", "BANKNIFTY": "NSE_INDEX|Nifty Bank",
              "FINNIFTY": "NSE_INDEX|Nifty Fin Service", "MIDCPNIFTY": "NSE_INDEX|NIFTY MID SELECT"}


def _data_token() -> str:
    return UPSTOX_ANALYTICS_TOKEN


async def _get(path: str, params: dict):
    tok = _data_token()
    if not tok:
        raise RuntimeError("No Upstox token: set UPSTOX_ANALYTICS_TOKEN (read-only market data).")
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
