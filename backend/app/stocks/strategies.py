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
    stop_atr: float = 3.5   # the stop keeps this distance, as a percentage, below the highest price since the purchase
    max_gap_atr: float = 0.5
    trend_days: int = 200
    # breakout
    base_days: int = 55
    volume_multiple: float = 1.3
    # momentum
    lookback: int = 126
    exit_days: int = 0      # leave after a close below the average of this many days
    hold_days: int = 0      # leave after this many sessions
    fund: str = ""          # the one fund it buys, instead of choosing stocks (fund.py)

    @property
    def warmup(self) -> int:
        return max(self.trend_days, self.lookback + 6, self.base_days + 1) + 1


TARGET_R = 5.0  # sell at a gain of this many times the planned loss


STRATEGIES = {
    "BREAKOUT": Strategy("BREAKOUT", "Trend breakout (55-day high)"),
    "MOMENTUM": Strategy("MOMENTUM", "Momentum leaders (6 months)", exit_days=100),
    "STEADY": Strategy("STEADY", "Steady climbers (calmest uptrends)", stop_atr=5, exit_days=100),
    "PULLBACK": Strategy("PULLBACK", "Dip in an uptrend (days)", hold_days=10),
    "SQUEEZE": Strategy("SQUEEZE", "Quiet base breakout (20-day high)", exit_days=50),
    "SURGE": Strategy("SURGE", "Big move on heavy volume", hold_days=40),
    "NIFTY50": Strategy("NIFTY50", "Nifty 50 fund (NIFTYBEES)", fund="NIFTYBEES"),
}
STOCK_STRATEGIES = {n: s for n, s in STRATEGIES.items() if not s.fund}
FUND_STOP = 0.20        # the fund's starting stop, below its price


def names_for(market: str) -> list[str]:
    """The strategies a market can choose from."""
    return list(STRATEGIES if market == "IN" else STOCK_STRATEGIES)


def sma(bars: Sequence[Bar], n: int) -> float:
    return sum(b.close for b in bars[-n:]) / n


def atr(bars: Sequence[Bar], n: int = 14) -> float:
    total = 0.0
    for i in range(len(bars) - n, len(bars)):
        prev, b = bars[i - 1].close, bars[i]
        total += max(b.high - b.low, abs(b.high - prev), abs(b.low - prev))
    return total / n


def rsi2(bars: Sequence[Bar]) -> float:
    up = down = 0.0
    recent = bars[-40:]
    for a, b in zip(recent, recent[1:]):
        change = b.close - a.close
        up, down = (up + max(change, 0)) / 2, (down + max(-change, 0)) / 2
    return 100 * up / (up + down) if up + down else 50.0


def _daily_swing(bars: Sequence[Bar]) -> float:
    """Standard deviation of the daily returns."""
    rets = [bars[i].close / bars[i - 1].close - 1 for i in range(1, len(bars))]
    mean = sum(rets) / len(rets)
    return math.sqrt(sum((r - mean) ** 2 for r in rets) / (len(rets) - 1))


def find_entry(bars: Sequence[Bar], s: Strategy) -> Entry | None:
    """Entry signal on the last completed bar, to be filled at the next open or not at all."""
    if s.fund or len(bars) < s.warmup:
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
    elif s.name in ("MOMENTUM", "STEADY"):
        past, recent = bars[-s.lookback - 6].close, bars[-6].close
        gain = recent / past - 1
        if gain <= 0 or last.close <= sma(bars, 50):
            return None
        sd = _daily_swing(bars[-s.lookback - 1:])
        if sd <= 0:
            return None
        why = f"Up {gain * 100:.0f}% over about six months, and above its 50-day and {s.trend_days}-day averages. "
        if s.name == "MOMENTUM":
            score = gain / (sd * math.sqrt(s.lookback))
            why += f"Volatility-adjusted score {score:.2f}."
        else:
            if gain < 0.05:  # leaves out funds and stocks that barely move
                return None
            score = -100 * sd
            why += f"A calm stock: it usually moves {sd * 100:.1f}% a day."
    elif s.name == "PULLBACK":
        strength = rsi2(bars)
        if strength >= 10:
            return None
        score = (10 - strength) / 10
        why = f"Sharp dip (2-day RSI {strength:.0f}) in a stock above its {s.trend_days}-day average."
    elif s.name == "SQUEEZE":
        base, usual = max(b.high for b in bars[-21:-1]), atr(bars[:-1], 100)
        if last.close <= base or usual <= 0 or (calm := atr(bars[:-1]) / usual) > 0.75:
            return None
        score = 1 - calm
        why = (f"Closed at {last.close:.2f}, above its 20-day high of {base:.2f}, after a quiet spell with daily moves "
               f"{(1 - calm) * 100:.0f}% smaller than usual.")
    elif s.name == "SURGE":
        move, usual = last.close / bars[-2].close - 1, sum(b.volume for b in bars[-21:-1]) / 20
        if move < max(0.04, 2 * atr(bars[:-1]) / bars[-2].close) or usual <= 0 or last.volume < 3 * usual \
                or last.close < last.low + 0.75 * (last.high - last.low):
            return None
        score = last.volume / usual
        why = f"Up {move * 100:.0f}% in a day on {score:.1f}x its usual volume, closing near the day's high."
    else:
        raise ValueError(f"Unknown strategy {s.name}")
    return Entry(s.name, last.day, last.close, vol, s.stop_atr * vol,
                 last.close + s.max_gap_atr * vol, round(score, 4), why)


def raise_stop(stop: float, best: float, price: float, side: int = 1) -> tuple[float, float]:
    """New (stop, best price) after a price.

    The stop keeps its starting percentage from the best price since the trade opened. It follows a new best
    and never moves back. side is -1 for a short sale, where the best price is the lowest.
    """
    if side < 0:
        new = min(best, price)
        return min(stop, stop / best * new), new
    new = max(best, price)
    return max(stop, stop / best * new), new


def trailing_stop(bars: Sequence[Bar], s: Strategy, stop: float, high: float) -> tuple[float, float]:
    """raise_stop for a completed bar."""
    return raise_stop(stop, high, bars[-1].high)


def day_exit(b: Bar, stop: float, target: float | None, opened_today: bool) -> tuple[float, str] | None:
    """Where a daily bar closes a position: (price, reason). If it touches both, the stop counts."""
    if b.low <= stop:
        return (stop if opened_today else min(b.open, stop)), "Stop"
    if target and b.high >= target:
        return (target if opened_today else max(b.open, target)), "Target"
    return None


def should_exit(bars: Sequence[Bar], s: Strategy, opened: date | None = None) -> str | None:
    """Rule-based exit at the next open, separate from the stop. opened is the day the position was bought."""
    if s.exit_days and len(bars) >= s.exit_days and bars[-1].close < sma(bars, s.exit_days):
        return f"Closed below its {s.exit_days}-day average"
    if s.name == "PULLBACK" and bars[-1].close > sma(bars, 5):
        return "Bounced above its 5-day average"
    if s.hold_days and opened and sum(b.day >= opened for b in bars[-s.hold_days:]) >= s.hold_days:
        return f"Held for {s.hold_days} sessions"
    return None


def market_healthy(universe: Sequence[Sequence[Bar]], trend_days: int = 200) -> tuple[bool, float]:
    """Breadth filter: take new entries only when at least half the list is above its long average."""
    usable = [b for b in universe if len(b) >= trend_days]
    if not usable:
        return False, 0.0
    share = sum(b[-1].close > sma(b, trend_days) for b in usable) / len(usable)
    return share >= 0.5, share
