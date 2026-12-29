"""Read-only: print Upstox's evening answers for three instruments. Never prints the token."""
import json
import sys
import urllib.parse
import urllib.request

token = next(l.split("=", 1)[1].strip().strip("'\"") for l in sys.stdin if l.startswith("UPSTOX_ANALYTICS_TOKEN="))
BASE = "https://api.upstox.com/v3"
KEYS = ["NSE_EQ|INE002A01018", "NSE_EQ|INE040A01034", "NSE_INDEX|Nifty 50"]


def get(path):
    r = urllib.request.Request(BASE + path, headers={"Authorization": "Bearer " + token, "Accept": "application/json",
                                                     "User-Agent": "Mozilla/5.0"})
    try:
        return json.load(urllib.request.urlopen(r, timeout=20)).get("data")
    except Exception as e:
        return f"{type(e).__name__} {getattr(e, 'code', '')}"


quotes = get("/market-quote/quotes?" + urllib.parse.urlencode({"instrument_key": ",".join(KEYS)}))
for name, q in quotes.items() if isinstance(quotes, dict) else [("quotes", {"error": quotes})]:
    print(name, json.dumps({k: v for k, v in q.items() if k != "depth"}))
for k in KEYS:
    e = urllib.parse.quote(k, safe="")
    print(k, "hist", json.dumps(get(f"/historical-candle/{e}/days/1/2026-12-29/2026-12-23")))
    print(k, "intra", json.dumps(get(f"/historical-candle/intraday/{e}/days/1")))
