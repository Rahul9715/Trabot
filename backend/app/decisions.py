"""What Trabot found, took and skipped, why, and what the skipped trades would have made. Read-only."""
from __future__ import annotations

from collections import Counter
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Query

from . import legacy
from .scanner import api as scanner_api
from .scanner.engine import TRAINED
from .scanner.settings import INTRADAY, LABELS, MARKET_OF, OPTION_DAY, OPTIONS, STYLES
from .stocks import api as stocks_api, lessons
from .stocks.markets import MARKETS
from .stocks.strategies import STRATEGIES

router = APIRouter(prefix="/api/decisions", tags=["decisions"])

ENOUGH = lessons.ENOUGH     # finished trades before an average says anything
TAKEN, PENDING = "TAKEN", "WAITING"
REASONS = {
    TAKEN: "Traded", PENDING: "Waiting for its session",
    "WEAK": "Most stocks were in a downtrend",
    "RECORD": "Its strategy hasn't done well enough",
    "OTHER": "Another strategy is chosen",
    "LESSON": "Skipped by something it learned",
    "HELD": "Already held or planned",
    "FULL": "No place left within your limits",
    "COST": "Too costly or too large for your limits",
    "LIMIT": "A loss limit was reached",
    "PRICE": "The price moved away",
    "OFF": "Trading was off",
    "DECLINED": "You declined it",
    "LATE": "Not bought in time",
    "BROKER": "Upstox didn't fill the order",
    "LISTED": "This kind is only listed, not traded",
    "DATA": "Prices were missing or late",
}
# The start of a note -> the reason it belongs to. Notes come from the two engines.
NOTES = [("Learned:", "LESSON"), ("Declined by you", "DECLINED"), ("Listed only", "LISTED"), ("Paper trading is off", "OFF"), ("Desk ", "OFF"),
         ("Switched to", "OFF"), ("Better-ranked", "FULL"), ("All position slots", "FULL"), ("Waiting: all position", "FULL"),
         ("Daily trade limit", "FULL"), ("Daily entry limit", "FULL"), ("Daily loss", "LIMIT"), ("Stopped at", "LIMIT"),
         ("Already holding", "HELD"), ("Moved too far", "PRICE"), ("The price moved back", "PRICE"), ("No usable price", "DATA"), ("One lot", "COST"), ("Waiting for fresh", "DATA"), ("Waiting for ", "PRICE"), ("Not traded in", "PRICE"),
         ("Too close to its circuit", "PRICE"), ("Entry window passed", "LATE"),
         ("The order never reached", "BROKER"), ("Upstox: ", "BROKER"), ("Waiting: another real", "FULL"),
         ("Waiting: too close", "LATE"), ("Waiting: Upstox has", "COST"), ("Confirm the suspected", "DATA"),
         ("The option chain", "DATA")]


def _code(note: str) -> str:
    if "is set to list only" in note:
        return "LISTED"
    if "USD/INR" in note:
        return "DATA"
    if note.startswith("Waiting: ") and " is above the " in note:
        return "PRICE"
    if code := next((c for start, c in NOTES if note.startswith(start)), None):
        return code
    return "DATA" if note.startswith("Waiting") or "price" in note and "Invalid" not in note else "COST"


def _stocks(desk, market: str, since: str) -> list[dict]:
    rows = desk.store.all(
        "SELECT c.*, o.status order_status, o.note order_note, t.net/(t.entry*t.qty) actual FROM chances c "
        "LEFT JOIN orders o ON o.idem_key=c.ref "
        "LEFT JOIN trades t ON t.id=(SELECT MAX(id) FROM trades WHERE market=c.market AND symbol=c.symbol AND "
        "strategy=c.strategy AND substr(opened_at,1,10)=c.session_day AND c.ref IS NOT NULL) "
        "WHERE c.source='STOCKS' AND c.market=? AND c.session_day>=?", market, since)
    for r in rows:
        if r["reason"] == "PLANNED":
            if r["order_status"] == "FILLED":
                r["reason"] = TAKEN
            elif r["order_status"] in ("PROPOSED", "APPROVED", "SENT"):
                r["reason"] = PENDING
            else:
                r["note"] = r["order_note"] or "Not bought"
                r["reason"] = _code(r["note"]) if r["order_note"] else "LATE"
        r["rule"] = STRATEGIES[r["strategy"]].label if r["strategy"] in STRATEGIES else r["strategy"]
    return rows


def _setups(scanner, style: str, since: str) -> list[dict]:
    """The scanner's setups. A stock that is listed again while it is still being followed counts once."""
    rows = scanner.store.all(
        "SELECT s.id, s.symbol, s.rule, s.session_day, s.direction, s.why, s.note, s.status setup_status, c.status, c.share, "
        "c.net, c.risked, c.leave, c.closed, c.opened, g.id followed, g.closed_at ended, g.closed_day, g.exit_reason, g.pnl shadow, "
        "g.entry*g.qty paid, g.max_loss, p.exit_reason own_reason, p.closed_day own_day, p.pnl/p.max_loss own_risked, CASE WHEN p.closed_at IS NULL THEN NULL ELSE p.pnl/p.fx/(p.entry*p.qty) END actual "
        "FROM setups s LEFT JOIN chances c ON c.ref=s.id LEFT JOIN paper_trades p ON p.setup_id=s.id "
        "LEFT JOIN shadow_trades g ON g.setup_id=s.id WHERE s.style=? AND s.session_day>=?", style, since)
    out = []
    for r in rows:
        if style not in (OPTIONS, OPTION_DAY, INTRADAY) and r["status"] is None and r["setup_status"] != "TRADED":
            continue
        if r["followed"] and r["setup_status"] != "TRADED":  # an option followed on live prices, as if it had been bought
            r.update(status="DONE" if r["ended"] else "OPEN", share=r["shadow"] / r["paid"], risked=r["shadow"] / r["max_loss"],
                     leave=r["exit_reason"], closed=r["closed_day"])
        if style in (OPTIONS, OPTION_DAY) and r["actual"] is not None:  # its own result, to compare the skipped ones with
            r.update(status="DONE", share=r["actual"], risked=r["own_risked"], leave=r["own_reason"], closed=r["own_day"])
        r["reason"] = {"TRADED": TAKEN, "WAITING": PENDING, "LISTED": "LISTED"}.get(r["setup_status"]) or _code(r["note"])
        out.append(r)
    return out


def _by_reason(rows: list[dict]) -> list[dict]:
    """Open trades count at their latest price. Losers end sooner, so finished trades alone would look too bad."""
    out = []
    for code, n in Counter(r["reason"] for r in rows).most_common():
        shares = [r["share"] for r in rows if r["reason"] == code and r["share"] is not None]
        ended = sum(r["reason"] == code and r["status"] == "DONE" for r in rows)
        out.append({"code": code, "label": REASONS[code], "found": n, "followed": len(shares), "ended": ended,
                    "open": sum(r["reason"] == code and r["status"] == "OPEN" for r in rows),
                    "never": sum(r["reason"] == code and r["status"] == "MISSED" for r in rows),
                    "won": sum(x > 0 for x in shares), "average": sum(shares) / len(shares) if shares else None,
                    "enough": ended >= ENOUGH})
    return out


def _by_day(rows: list[dict]) -> list[dict]:
    days: dict[str, Counter] = {}
    for r in rows:
        kind = {TAKEN: "taken", PENDING: "waiting"}.get(r["reason"], "skipped")
        days.setdefault(r["session_day"], Counter())[kind] += 1
    return [{"day": d, **{k: n[k] for k in ("taken", "skipped", "waiting")}} for d, n in sorted(days.items())]


def _lessons(state: dict, log: list, keys: list[str], through: str | None = None, label: str = "") -> dict:
    def view(key: str) -> dict:
        x = state[key]
        return {"lesson": lessons.describe(key, label), "since": x["since"], **{k: x["evidence"][k] for k in ("trades", "others", "average", "other_average", "t")}}
    # Before the first change on this server, everything it knows comes from past prices.
    return {"used": [view(k) for k, x in state.items() if x["status"] == "USED"],
            "noticed": [view(k) for k, x in state.items() if x["status"] == "NOTICED"], "checked": len(keys),
            "past_prices_to": through, "enough": lessons.ENOUGH, "weeks": lessons.WEEKS,
            "changes": [{**{k: c[k] for k in ("day", "from", "to")}, "lesson": lessons.describe(c["lesson"], label),
                         "average": c["evidence"]["average"], "other_average": c["evidence"]["other_average"],
                         "trades": c["evidence"]["trades"]} for c in log[:20]]}


FIELDS = ("id", "symbol", "rule", "session_day", "reason", "note", "why", "status", "share", "risked", "leave", "closed", "actual")


@router.get("/latest")
def latest(show: Literal["ALL", "TRADED", "NOT_TRADED"] = "ALL", limit: int = Query(20, ge=1, le=500)):
    """The newest potential trades of every list together, with what was decided and why. For the Dashboard."""
    paper, live, rows = stocks_api.desk(), stocks_api.live_desk(), []
    since = (MARKETS["IN"].local_date(paper.clock()) - timedelta(days=366)).isoformat()
    for code in MARKETS:
        rows += [{**r, "source": f"Stocks, {'US' if code == 'US' else 'India'}", "real": False} for r in _stocks(paper, code, since)]
        rows += [{**r, "source": f"Stocks, {'US' if code == 'US' else 'India'}", "real": True} for r in _stocks(live, code, since)]
    for style in STYLES:
        rows += [{**r, "source": LABELS[style], "real": False} for r in _setups(scanner_api.scanner(), style, since)]
    for r in rows:
        r["reason_label"] = REASONS[r["reason"]]
    rows += [{**r, "real": False} for r in legacy.considered()]
    traded = sum(r["reason"] == TAKEN for r in rows)
    waiting = sum(r["reason"] == PENDING for r in rows)
    if show != "ALL":
        rows = [r for r in rows if (r["reason"] == TAKEN) == (show == "TRADED") and r["reason"] != PENDING]
    rank = {TAKEN: 3, PENDING: 2, "LISTED": 0}  # the ones that are only listed are many, so they come last each day
    rows.sort(key=lambda r: (r["session_day"], rank.get(r["reason"], 1)), reverse=True)
    out = {"total": len(rows), "traded": traded, "waiting": waiting, "rows": [
        {**{k: r[k] for k in ("symbol", "rule", "session_day", "reason", "reason_label", "note", "why", "source", "real")},
         "id": f"{r['source']}-{r['real']}-{r['id']}"} for r in rows[:limit]]}
    return out


@router.get("")
def decisions(source: str = "STOCKS_IN", days: int = 30):
    days = max(1, min(days, 366))
    names = {f"STOCKS_{c}": f"Stocks tab, {m.name}" for c, m in MARKETS.items()}
    live = stocks_api.live_desk()
    names |= {f"REAL_{c}": f"Real money, {m.name}" for c, m in MARKETS.items()
              if live.store.one("SELECT 1 FROM chances WHERE market=?", c)}
    names |= {s: f"Scanner: {LABELS[s]}" for s in STYLES}
    if source not in names:
        raise HTTPException(404, "There is no such list")
    kind, _, code = source.partition("_")
    desk, stocks = live if kind == "REAL" else stocks_api.desk(), kind in ("STOCKS", "REAL")
    market = code if stocks else MARKET_OF[source]
    since = (MARKETS[market].local_date(desk.clock()) - timedelta(days=days)).isoformat()
    rows = _stocks(desk, market, since) if stocks else _setups(scanner_api.scanner(), source, since)
    rows.sort(key=lambda r: (r["session_day"], r["reason"] == TAKEN, r["risked"] is not None and r["status"] == "DONE"), reverse=True)
    if stocks:
        learned = _lessons(desk.lessons(market), desk.store.get(f"lesson_log:{market}", []), lessons.KEYS,
                           lessons.shipped().get(market, {}).get("through"))
    else:
        store, known = scanner_api.scanner().store, scanner_api.scanner().lessons
        mine = lambda key: key.startswith(f"{source}:")
        learned = _lessons({k: x for k, x in known.items() if mine(k)},
                           [c for c in store.get("lesson_log", []) if mine(c["lesson"])],
                           [k for k in lessons.SCANNER_KEYS if mine(k)], TRAINED["through"] if source == OPTION_DAY else None, LABELS[source])
    return {"sources": [{"id": k, "label": v} for k, v in names.items()], "source": source, "market": market,
            "days": _by_day(rows), "reasons": _by_reason(rows), "total": len(rows),
            "rows": [{**{k: r[k] for k in FIELDS}, "reason_label": REASONS[r["reason"]]} for r in rows[:150]],
            "lessons": learned}
