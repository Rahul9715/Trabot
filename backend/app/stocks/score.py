"""Scores a market's paper results against simply holding its watchlist.

A good run can be luck. confidence() is the probabilistic Sharpe ratio (Bailey and
López de Prado, 2012) of the daily difference between the desk and the holding
benchmark. It allows for sample length, skew and fat tails, and assumes days are
independent. It describes past results and isn't a forecast or a win probability.

The maths follows QuantStats (https://github.com/ranaroussi/quantstats, Apache-2.0),
and tests/test_stocks_score.py checks it against that library. It is written in plain
Python here because QuantStats needs pandas, scipy, matplotlib and yfinance at run time.
"""
from __future__ import annotations

import math
from typing import Sequence

from .store import Store

MIN_DAYS = 126        # about six months of sessions
MIN_TRADES = 30
MIN_CONFIDENCE = 0.95


def confidence(returns: Sequence[float]) -> float | None:
    """Probability that the true mean of these daily returns is above zero. None if it can't be estimated."""
    n = len(returns)
    if n < 4:
        return None
    mean = math.fsum(returns) / n
    m2, m3, m4 = (math.fsum((r - mean) ** k for r in returns) / n for k in (2, 3, 4))
    sd = math.sqrt(m2 * n / (n - 1))
    if sd < 1e-12:
        return None
    # Bias-corrected skew and kurtosis, as pandas computes them. A normal distribution has kurtosis 3.
    skew = m3 / m2 ** 1.5 * math.sqrt(n * (n - 1)) / (n - 2)
    kurtosis = 3 + (n - 1) / ((n - 2) * (n - 3)) * ((n + 1) * (m4 / m2 ** 2 - 3) + 6)
    sharpe = mean / sd
    variance = (1 - skew * sharpe + (kurtosis - 1) / 4 * sharpe ** 2) / (n - 1)
    if variance <= 0:
        return None
    return 0.5 * (1 + math.erf(sharpe / math.sqrt(variance) / math.sqrt(2)))


def growth(returns: Sequence[float]) -> float:
    return math.prod(1 + r for r in returns) - 1


def max_drawdown(returns: Sequence[float]) -> float:
    value = peak = 1.0
    worst = 0.0
    for r in returns:
        value *= 1 + r
        peak = max(peak, value)
        worst = max(worst, 1 - value / peak)
    return worst


def daily_returns(store: Store, market: str) -> list[tuple[str, float, float]]:
    """(day, desk return, holding return) for each session with both. Adding or removing capital isn't a return."""
    bench = store.all("SELECT session_day d, ret FROM benchmark WHERE market=? ORDER BY session_day", market)
    if not bench:
        return []
    first, last = bench[0]["d"], bench[-1]["d"]
    before = store.one("SELECT pnl FROM equity WHERE market=? AND session_day<=? "
                       "ORDER BY session_day DESC LIMIT 1", market, first)
    prev_day, prev_pnl = first, before["pnl"] if before else 0.0
    out = []
    for e in store.all("SELECT session_day d, equity, pnl FROM equity WHERE market=? AND session_day>? "
                       "AND session_day<=? ORDER BY session_day", market, first, last):
        change = e["pnl"] - prev_pnl
        base = e["equity"] - change  # the previous value, plus any capital moved in or out
        # If the desk missed some sessions, holding is compounded over the same gap.
        held = growth([b["ret"] for b in bench if prev_day < b["d"] <= e["d"]])
        if base > 0:
            out.append((e["d"], change / base, held))
        prev_day, prev_pnl = e["d"], e["pnl"]
    return out


def score(store: Store, market: str) -> dict:
    rows = daily_returns(store, market)
    desk, hold = [r[1] for r in rows], [r[2] for r in rows]
    trades = store.one("SELECT COUNT(*) n FROM trades WHERE market=?", market)["n"]
    sure = confidence([d - h for d, h in zip(desk, hold)])
    ret, hold_ret = growth(desk), growth(hold)
    if len(rows) < MIN_DAYS or trades < MIN_TRADES:
        verdict = "COLLECTING"
    elif ret <= hold_ret:
        verdict = "BEHIND"
    elif ret <= 0 or sure is None or sure < MIN_CONFIDENCE:
        verdict = "UNPROVEN"
    else:
        verdict = "AHEAD"
    return {"market": market, "verdict": verdict, "days": len(rows), "trades": trades,
            "since": rows[0][0] if rows else None, "until": rows[-1][0] if rows else None,
            "return_pct": round(ret * 100, 2) if rows else None,
            "hold_return_pct": round(hold_ret * 100, 2) if rows else None,
            "max_drawdown_pct": round(max_drawdown(desk) * 100, 2) if rows else None,
            "hold_max_drawdown_pct": round(max_drawdown(hold) * 100, 2) if rows else None,
            "confidence": round(sure, 3) if sure is not None else None,
            "needs": {"days": MIN_DAYS, "trades": MIN_TRADES, "confidence": MIN_CONFIDENCE}}
