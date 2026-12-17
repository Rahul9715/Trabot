"""Candidate intraday strategies on 1-minute bars.

Each strategy reads one symbol's bars and returns *candidates*: the bar where a
signal is confirmed, the side, and stop/target distances in rupees. A
candidate only uses information available at the close of its signal bar; the
simulator fills it at the next bar's open. Sizing, costs and the portfolio
rules (one position at a time, daily caps) are applied later.

These are research hypotheses, not recommendations. Their measured,
out-of-sample results are in docs/STRATEGY_RESEARCH.md.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import numpy as np
import pandas as pd

CANDIDATE_COLUMNS = ["symbol", "date", "signal_idx", "side", "stop_dist", "target_dist", "score"]

# Last minute-of-session (minutes after 09:15) at which a new entry may be signalled.
# 300 == 14:15, leaving time for the trade to work before the 15:15 square-off.
DEFAULT_LAST_ENTRY_MINUTE = 300


def _empty() -> pd.DataFrame:
    return pd.DataFrame(columns=CANDIDATE_COLUMNS)


def _day_vwap(df: pd.DataFrame) -> pd.Series:
    typical = (df["high"] + df["low"] + df["close"]) / 3.0
    pv = (typical * df["volume"]).groupby(df["date"]).cumsum()
    vol = df["volume"].groupby(df["date"]).cumsum()
    return (pv / vol.replace(0, np.nan)).ffill().fillna(df["close"])


def _first_per_day(mask: pd.Series, df: pd.DataFrame) -> pd.Index:
    idx = df.index[mask.fillna(False).to_numpy()]
    if len(idx) == 0:
        return idx
    dates = df.loc[idx, "date"]
    return pd.Index(dates.groupby(dates).head(1).index)


def _with_cooldown(rows: np.ndarray, dates: np.ndarray, minutes: np.ndarray,
                   cooldown: int, max_per_day: int) -> list[int]:
    kept, last_min, last_date, count = [], -10_000, None, 0
    for r in rows:
        d = dates[r]
        if d != last_date:
            last_date, last_min, count = d, -10_000, 0
        if count >= max_per_day or minutes[r] - last_min < cooldown:
            continue
        kept.append(int(r))
        last_min, count = minutes[r], count + 1
    return kept


def _frame(symbol, df, rows, side, stop, target, score) -> pd.DataFrame:
    if len(rows) == 0:
        return _empty()
    rows = np.asarray(rows, dtype=int)
    out = pd.DataFrame({
        "symbol": symbol,
        "date": df["date"].to_numpy()[rows],
        "signal_idx": rows,
        "side": np.asarray(side)[rows] if np.ndim(side) else side,
        "stop_dist": np.asarray(stop)[rows],
        "target_dist": np.asarray(target)[rows],
        "score": np.asarray(score)[rows],
    })
    return out[(out["stop_dist"] > 0) & (out["target_dist"] > 0)]


# --------------------------------------------------------------------------
# 1. Opening-range breakout with volume confirmation
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class ORBParams:
    or_minutes: int = 15
    reward_risk: float = 1.5
    volume_mult: float = 1.5
    min_or_width_pct: float = 0.004  # skip days with a tiny range: targets would not clear costs
    max_or_width_pct: float = 0.02
    last_entry_minute: int = 120  # 11:15


def orb(symbol: str, df: pd.DataFrame, p: ORBParams) -> pd.DataFrame:
    in_or = df["minute"] < p.or_minutes
    g = df["date"]
    orh = df["high"].where(in_or).groupby(g).transform("max")
    orl = df["low"].where(in_or).groupby(g).transform("min")
    or_vol = df["volume"].where(in_or).groupby(g).transform("mean")
    width = (orh - orl) / df["close"]
    window = (df["minute"] >= p.or_minutes) & (df["minute"] <= p.last_entry_minute)
    ok = window & width.between(p.min_or_width_pct, p.max_or_width_pct) & (df["volume"] > p.volume_mult * or_vol)
    long_ = ok & (df["close"] > orh)
    short = ok & (df["close"] < orl)
    first = _first_per_day(long_ | short, df)
    side = np.where(long_.to_numpy(), 1, -1)
    mid = (orh + orl) / 2.0
    stop = (df["close"] - mid).abs().to_numpy()
    return _frame(symbol, df, first, side, stop, stop * p.reward_risk, (width / 1).to_numpy())


# --------------------------------------------------------------------------
# 2. VWAP mean reversion
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class VWAPRevParams:
    band_k: float = 2.0  # entry when price is band_k std-devs away from VWAP
    stop_k: float = 1.0  # extra std-devs beyond entry for the stop
    target_frac: float = 1.0  # fraction of the distance back to VWAP taken as target
    start_minute: int = 30
    last_entry_minute: int = DEFAULT_LAST_ENTRY_MINUTE
    cooldown: int = 20
    max_per_day: int = 2


def vwap_reversion(symbol: str, df: pd.DataFrame, p: VWAPRevParams) -> pd.DataFrame:
    vwap = _day_vwap(df)
    dev = df["close"] - vwap
    # Expanding std of the deviation within the day (uses only bars so far).
    sd = dev.groupby(df["date"]).transform(lambda s: s.expanding(min_periods=20).std())
    turn_up = df["close"] > df["open"]
    turn_dn = df["close"] < df["open"]
    window = (df["minute"] >= p.start_minute) & (df["minute"] <= p.last_entry_minute) & (sd > 0)
    long_ = window & (dev < -p.band_k * sd) & turn_up
    short = window & (dev > p.band_k * sd) & turn_dn
    rows = np.flatnonzero((long_ | short).fillna(False).to_numpy())
    rows = _with_cooldown(rows, df["date"].to_numpy(), df["minute"].to_numpy(), p.cooldown, p.max_per_day)
    side = np.where(long_.to_numpy(), 1, -1)
    target = (dev.abs() * p.target_frac).to_numpy()
    stop = (sd * p.stop_k).to_numpy()
    return _frame(symbol, df, rows, side, stop, target, (dev.abs() / sd).to_numpy())


# --------------------------------------------------------------------------
# 3. Trend pullback (EMA trend + VWAP side + pullback to fast EMA)
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class PullbackParams:
    fast: int = 20
    slow: int = 50
    reward_risk: float = 1.5
    swing_lookback: int = 10
    min_stop_pct: float = 0.0015
    start_minute: int = 45
    last_entry_minute: int = DEFAULT_LAST_ENTRY_MINUTE
    cooldown: int = 30
    max_per_day: int = 2


def trend_pullback(symbol: str, df: pd.DataFrame, p: PullbackParams) -> pd.DataFrame:
    g = df.groupby("date")["close"]
    ema_f = g.transform(lambda s: s.ewm(span=p.fast, adjust=False).mean())
    ema_s = g.transform(lambda s: s.ewm(span=p.slow, adjust=False).mean())
    vwap = _day_vwap(df)
    lows = df.groupby("date")["low"].transform(lambda s: s.rolling(p.swing_lookback, min_periods=1).min())
    highs = df.groupby("date")["high"].transform(lambda s: s.rolling(p.swing_lookback, min_periods=1).max())
    window = (df["minute"] >= p.start_minute) & (df["minute"] <= p.last_entry_minute)
    up = (ema_f > ema_s) & (df["close"] > vwap)
    dn = (ema_f < ema_s) & (df["close"] < vwap)
    long_ = window & up & (df["low"] <= ema_f) & (df["close"] > ema_f) & (df["close"] > df["open"])
    short = window & dn & (df["high"] >= ema_f) & (df["close"] < ema_f) & (df["close"] < df["open"])
    rows = np.flatnonzero((long_ | short).fillna(False).to_numpy())
    rows = _with_cooldown(rows, df["date"].to_numpy(), df["minute"].to_numpy(), p.cooldown, p.max_per_day)
    side = np.where(long_.to_numpy(), 1, -1)
    floor = df["close"] * p.min_stop_pct
    stop = np.where(side == 1, df["close"] - lows, highs - df["close"])
    stop = np.maximum(stop, floor.to_numpy())
    strength = ((ema_f - ema_s).abs() / df["close"]).to_numpy()
    return _frame(symbol, df, rows, side, stop, stop * p.reward_risk, strength)


StrategyFn = Callable[[str, pd.DataFrame, object], pd.DataFrame]

STRATEGIES: dict[str, tuple[StrategyFn, type]] = {
    "orb": (orb, ORBParams),
    "vwap_reversion": (vwap_reversion, VWAPRevParams),
    "trend_pullback": (trend_pullback, PullbackParams),
}
