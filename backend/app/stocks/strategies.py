"""Long-only daily strategies as pure functions of completed daily bars.

The live paper engine and the backtest call exactly this code. Nothing here
reads a clock, a database or the network, so a signal can always be replayed.

Long only because Indian residents can't short or use margin on US stocks
through the remittance route, and Indian delivery can't be shorted.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import NamedTuple, Sequence


class Bar(NamedTuple):
    day: date
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True)
class Entry:
    strategy: str
    signal_day: date
    close: float
    atr: float
    stop_distance: float
    limit: float      # do not pay more than this at the next open
    score: float      # ranks candidates against each other; not a win probability
    rationale: str


@dataclass(frozen=True)
class Strategy:
    name: str
    label: str
    stop_atr: float = 2.5
    trail_atr: float = 3.5
    max_gap_atr: float = 0.5
    trend_days: int = 200
    # breakout
    base_days: int = 55
    volume_multiple: float = 1.3
    # momentum
    lookback: int = 126
    exit_days: int = 100

    @property
    def warmup(self) -> int:
        return max(self.trend_days, self.lookback + 6, self.base_days + 1) + 1


STRATEGIES = {
    "BREAKOUT": Strategy("BREAKOUT", "Trend breakout (55-day high)"),
    "MOMENTUM": Strategy("MOMENTUM", "Momentum leaders (6 months)"),
}


def sma(bars: Sequence[Bar], n: int) -> float:
    return sum(b.close for b in bars[-n:]) / n


def atr(bars: Sequence[Bar], n: int = 14) -> float:
    total = 0.0
    for i in range(len(bars) - n, len(bars)):
        prev, b = bars[i - 1].close, bars[i]
        total += max(b.high - b.low, abs(b.high - prev), abs(b.low - prev))
    return total / n


def find_entry(bars: Sequence[Bar], s: Strategy) -> Entry | None:
    """Entry signal on the last completed bar, to be filled at the next open or not at all."""
    if len(bars) < s.warmup:
        return None
    last = bars[-1]
    trend = sma(bars, s.trend_days)
    if last.close <= trend:
        return None
    vol = atr(bars)
    if vol <= 0:
        return None
    if s.name == "BREAKOUT":
        base = max(b.high for b in bars[-s.base_days - 1:-1])
        avg_volume = sum(b.volume for b in bars[-21:-1]) / 20
        if last.close <= base or avg_volume <= 0 or last.volume < s.volume_multiple * avg_volume:
            return None
        score = (last.close - base) / vol
        why = (f"Closed at {last.close:.2f}, above the {s.base_days}-day high of {base:.2f}, on "
               f"{last.volume / avg_volume:.1f}x average volume, and above the {s.trend_days}-day average.")
    elif s.name == "MOMENTUM":
        past, recent = bars[-s.lookback - 6].close, bars[-6].close
        gain = recent / past - 1
        if gain <= 0 or last.close <= sma(bars, 50):
            return None
        window = bars[-s.lookback - 1:]
        rets = [window[i].close / window[i - 1].close - 1 for i in range(1, len(window))]
        mean = sum(rets) / len(rets)
        sd = math.sqrt(sum((r - mean) ** 2 for r in rets) / (len(rets) - 1))
        if sd <= 0:
            return None
        score = gain / (sd * math.sqrt(s.lookback))
        why = (f"Up {gain * 100:.0f}% over about six months, and above its 50-day and "
               f"{s.trend_days}-day averages. Volatility-adjusted score {score:.2f}.")
    else:
        raise ValueError(f"Unknown strategy {s.name}")
    return Entry(s.name, last.day, last.close, vol, s.stop_atr * vol,
                 last.close + s.max_gap_atr * vol, round(score, 4), why)


def trailing_stop(bars: Sequence[Bar], s: Strategy, stop: float, high_close: float) -> tuple[float, float]:
    """New (stop, highest close) after a completed bar. The stop only ever moves up."""
    high = max(high_close, bars[-1].close)
    if len(bars) < 15:
        return stop, high
    return max(stop, high - s.trail_atr * atr(bars)), high


def should_exit(bars: Sequence[Bar], s: Strategy) -> str | None:
    """Rule-based exit at the next open, separate from the stop."""
    if s.name == "MOMENTUM" and len(bars) >= s.exit_days and bars[-1].close < sma(bars, s.exit_days):
        return f"Closed below its {s.exit_days}-day average"
    return None


def market_healthy(universe: Sequence[Sequence[Bar]], trend_days: int = 200) -> tuple[bool, float]:
    """Breadth filter: take new entries only when at least half the list is above its long average."""
    usable = [b for b in universe if len(b) >= trend_days]
    if not usable:
        return False, 0.0
    share = sum(b[-1].close > sma(b, trend_days) for b in usable) / len(usable)
    return share >= 0.5, share
