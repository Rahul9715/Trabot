"""Multi-day (swing) strategies on daily bars, costed at equity DELIVERY rates.

Signals are computed on the close of day t and filled at the OPEN of day t+1.
Exit rules, checked from the entry day onward on daily bars:
  * stop: if the day's low reaches the stop, exit at the stop, or at the open
    if the stock gapped below it (worse fill);
  * target: if the day's high reaches the target, exit at the target, or at the
    open if it gapped above it;
  * if one bar touches both, the stop is assumed to fill first;
  * time / signal exit: exit at the next day's open.
Only long trades: equity delivery cannot be shorted.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import pandas as pd

from .costs import UPSTOX_DELIVERY_EQ, CostModel, SlippageModel

DELIVERY_COSTS = CostModel(UPSTOX_DELIVERY_EQ, SlippageModel(bps=3.0))
# Sensitivity only: the same statutory charges with ₹0 delivery brokerage, as some
# brokers advertise. DP charges and STT still apply. Not a quote from any broker.
ZERO_BROKERAGE_DELIVERY = CostModel(replace(UPSTOX_DELIVERY_EQ, brokerage_flat=0.0,
                                            source="hypothetical: Upstox statutory rates, brokerage set to 0"),
                                    SlippageModel(bps=3.0))


# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------
def load_daily_csv(path: Path) -> pd.DataFrame:
    """Read a daily OHLCV file (Date, Open, High, Low, Close, Volume; extra columns ignored)."""
    raw = pd.read_csv(path)
    raw.columns = [c.strip().lower().replace(" ", "_") for c in raw.columns]
    d = raw["date"].astype(str)
    # Some files use dd-mm-yyyy, others yyyy-mm-dd.
    dayfirst = d.str.match(r"^\d{2}-\d{2}-\d{4}$").mean() > 0.5
    df = pd.DataFrame({"date": pd.to_datetime(d, dayfirst=dayfirst, errors="coerce")})
    for c in ["open", "high", "low", "close", "volume"]:
        df[c] = pd.to_numeric(raw[c], errors="coerce")
    df = df.dropna()
    df = df[(df["low"] > 0) & (df["high"] >= df["low"]) & (df["volume"] > 0)]
    df = df[(df["low"] <= df[["open", "close"]].min(axis=1) + 1e-6)
            & (df["high"] >= df[["open", "close"]].max(axis=1) - 1e-6)]
    return df.sort_values("date").drop_duplicates("date").reset_index(drop=True)


def load_daily_folder(folder: str | Path) -> dict[str, pd.DataFrame]:
    out = {}
    for p in sorted(Path(folder).glob("*.csv")):
        df = load_daily_csv(p)
        if len(df) > 250:
            out[p.stem.upper()] = df
    return out


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    c = df["close"]
    prev_c = c.shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev_c).abs(), (df["low"] - prev_c).abs()], axis=1).max(axis=1)
    df["atr14"] = tr.rolling(14).mean()
    for n in (5, 20, 50, 200):
        df[f"sma{n}"] = c.rolling(n).mean()
    df["vol20"] = df["volume"].rolling(20).mean()
    delta = c.diff()
    up = delta.clip(lower=0).ewm(alpha=1 / 2, adjust=False).mean()
    dn = (-delta.clip(upper=0)).ewm(alpha=1 / 2, adjust=False).mean()
    df["rsi2"] = 100 - 100 / (1 + up / dn.replace(0, np.nan))
    # Overnight gaps this large are almost always corporate actions (splits,
    # demergers) or data errors in unadjusted files; trades across them are dropped.
    df["data_break"] = (df["open"] / prev_c - 1).abs() > 0.25
    df["down_streak"] = (c < prev_c).astype(int).groupby((c >= prev_c).cumsum()).cumsum()
    return df


# --------------------------------------------------------------------------
# Strategies: each returns rows (signal_idx, stop, target, max_hold, exit_on_sma5, score)
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class SwingPullbackParams:
    reward_risk: float = 2.0
    stop_atr: float = 1.0  # stop = recent 5-day low minus this many ATRs
    max_hold: int = 10
    slope_days: int = 10


def swing_pullback(df: pd.DataFrame, p: SwingPullbackParams) -> pd.DataFrame:
    trend = (df["close"] > df["sma50"]) & (df["sma50"] > df["sma50"].shift(p.slope_days)) & (df["sma20"] > df["sma50"])
    touch = (df["low"] <= df["sma20"]) & (df["close"] > df["sma20"]) & (df["close"] > df["open"])
    sig = trend & touch
    stop_px = df["low"].rolling(5).min() - p.stop_atr * df["atr14"]
    risk = df["close"] - stop_px
    return _rows(df, sig, df["close"] - risk, df["close"] + p.reward_risk * risk, p.max_hold, False,
                 (df["close"] / df["sma50"] - 1))


@dataclass(frozen=True)
class BaseBreakoutParams:
    base_days: int = 30
    max_base_width: float = 0.12  # (base high - base low) / close
    volume_mult: float = 1.5
    reward_risk: float = 3.0
    stop_atr: float = 2.0  # stop = max(base low, close - stop_atr * ATR)
    max_hold: int = 20


def base_breakout(df: pd.DataFrame, p: BaseBreakoutParams) -> pd.DataFrame:
    hi = df["high"].rolling(p.base_days).max().shift(1)
    lo = df["low"].rolling(p.base_days).min().shift(1)
    width = (hi - lo) / df["close"]
    sig = (df["close"] > hi) & (width <= p.max_base_width) & (df["volume"] > p.volume_mult * df["vol20"]) \
        & (df["close"] > df["sma200"])
    stop_px = np.maximum(lo, df["close"] - p.stop_atr * df["atr14"])
    risk = df["close"] - stop_px
    return _rows(df, sig, stop_px, df["close"] + p.reward_risk * risk, p.max_hold, False,
                 df["volume"] / df["vol20"])


@dataclass(frozen=True)
class MeanReversionParams:
    rsi_max: float = 10.0
    min_down_days: int = 2
    stop_atr: float = 3.0
    max_hold: int = 5


def mean_reversion(df: pd.DataFrame, p: MeanReversionParams) -> pd.DataFrame:
    sig = (df["close"] > df["sma200"]) & (df["rsi2"] < p.rsi_max) & (df["down_streak"] >= p.min_down_days)
    stop_px = df["close"] - p.stop_atr * df["atr14"]
    # No fixed target: exit when the close recovers above the 5-day average.
    return _rows(df, sig, stop_px, pd.Series(np.inf, index=df.index), p.max_hold, True, -df["rsi2"])


SWING_STRATEGIES = {
    "swing_pullback": (swing_pullback, SwingPullbackParams),
    "base_breakout": (base_breakout, BaseBreakoutParams),
    "mean_reversion": (mean_reversion, MeanReversionParams),
}


def _rows(df, sig, stop_px, target_px, max_hold, exit_on_sma5, score) -> pd.DataFrame:
    sig = sig.fillna(False) & (df["close"] - stop_px > 0) & df["atr14"].notna()
    idx = np.flatnonzero(sig.to_numpy())
    close = df["close"].to_numpy()
    return pd.DataFrame({
        "signal_idx": idx,
        # Distances from the signal close; re-anchored to the actual entry open.
        "stop_dist": close[idx] - np.asarray(stop_px)[idx],
        "target_dist": np.asarray(target_px)[idx] - close[idx],
        "max_hold": max_hold,
        "exit_on_sma5": exit_on_sma5,
        "score": np.asarray(score)[idx],
    })


# --------------------------------------------------------------------------
# Exit simulation
# --------------------------------------------------------------------------
def simulate_swing(symbol: str, df: pd.DataFrame, cands: pd.DataFrame) -> pd.DataFrame:
    o, h, l, c = (df[k].to_numpy() for k in ("open", "high", "low", "close"))
    sma5 = df["sma5"].to_numpy()
    dates = df["date"].to_numpy()
    brk = df["data_break"].to_numpy() if "data_break" in df else np.zeros(len(df), bool)
    n = len(df)
    out = []
    for r in cands.itertuples(index=False):
        e = int(r.signal_idx) + 1
        if e >= n:
            continue
        entry = float(o[e])
        stop = entry - float(r.stop_dist)
        target = entry + float(r.target_dist)
        if stop <= 0:
            continue
        exit_px, x, reason = None, None, None
        last = min(e + int(r.max_hold) - 1, n - 1)
        for i in range(e, last + 1):
            if l[i] <= stop:
                exit_px, x, reason = (min(o[i], stop) if i > e else stop), i, "stop"
                break
            if h[i] >= target:
                exit_px, x, reason = (max(o[i], target) if i > e else target), i, "target"
                break
            if r.exit_on_sma5 and c[i] > sma5[i] and i + 1 < n:
                exit_px, x, reason = float(o[i + 1]), i + 1, "signal"
                break
        if exit_px is None:
            x = min(last + 1, n - 1)
            exit_px, reason = float(o[x]), "time"
        if brk[e:x + 1].any():
            continue
        out.append({"symbol": symbol, "signal_date": dates[e - 1], "entry_date": dates[e],
                     "exit_date": dates[x], "entry": entry, "exit": float(exit_px),
                     "stop_dist": float(r.stop_dist), "target_dist": float(r.target_dist),
                     "score": float(r.score), "reason": reason, "days_held": int(x - e)})
    return pd.DataFrame(out)


def swing_outcomes(strategy: str, params, data: dict[str, pd.DataFrame]) -> pd.DataFrame:
    fn, _ = SWING_STRATEGIES[strategy]
    frames = [simulate_swing(sym, df, fn(df, params)) for sym, df in data.items()]
    frames = [f for f in frames if not f.empty]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


# --------------------------------------------------------------------------
# Portfolio replay (cash account, no leverage)
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class SwingRules:
    capital: float = 50_000.0
    risk_per_trade: float = 500.0  # 1% of capital lost if the stop is hit, before costs
    max_positions: int = 3
    max_position_value: float = 25_000.0
    cost_gate_mult: float = 3.0  # expected target profit must be >= this x round-trip cost
    min_order_value: float = 5_000.0  # tiny delivery orders are dominated by the flat ₹20 + DP fee


def run_swing_portfolio(outcomes: pd.DataFrame, rules: SwingRules, costs: CostModel = DELIVERY_COSTS) -> pd.DataFrame:
    if outcomes.empty:
        return pd.DataFrame()
    o = outcomes.sort_values(["entry_date", "score"], ascending=[True, False]).reset_index(drop=True)
    open_pos: list[tuple] = []  # (exit_date, symbol, value)
    realised = 0.0
    taken = []
    for r in o.itertuples(index=False):
        still = []
        for pos in open_pos:
            if pos[0] <= r.entry_date:
                realised += pos[3]
            else:
                still.append(pos)
        open_pos = still
        if len(open_pos) >= rules.max_positions or any(p[1] == r.symbol for p in open_pos):
            continue
        cash = rules.capital + realised - sum(p[2] for p in open_pos)
        qty = int(rules.risk_per_trade // r.stop_dist)
        qty = min(qty, int(min(rules.max_position_value, cash) // r.entry))
        if qty < 1 or qty * r.entry < rules.min_order_value:
            continue
        flat_cost = -costs.round_trip("BUY", r.entry, r.entry, qty)["net"]
        expected = r.target_dist if np.isfinite(r.target_dist) else r.stop_dist
        if expected * qty < rules.cost_gate_mult * flat_cost:
            continue
        rt = costs.round_trip("BUY", r.entry, r.exit, qty)
        taken.append({**r._asdict(), "date": r.exit_date, "qty": qty, "order_value": qty * r.entry,
                      "gross": rt["gross"], "slippage": rt["slippage"], "charges": rt["charges"],
                      "net": rt["net"]})
        open_pos.append((r.exit_date, r.symbol, qty * r.entry, rt["net"]))
    return pd.DataFrame(taken)


def buy_and_hold(data: dict[str, pd.DataFrame], start, end, capital: float,
                 costs: CostModel = DELIVERY_COSTS) -> float:
    """Net rupee result of splitting capital equally across all symbols on `start` and selling on `end`."""
    syms = [s for s, d in data.items() if (d["date"] >= start).any() and (d["date"] < end).any()
            and d["date"].iloc[0] <= pd.Timestamp(start) + pd.Timedelta(days=10)]
    if not syms:
        return 0.0
    per = capital / len(syms)
    total = 0.0
    for s in syms:
        d = data[s]
        d = d[(d["date"] >= start) & (d["date"] < end)]
        entry, exit_ = float(d["open"].iloc[0]), float(d["close"].iloc[-1])
        qty = int(per // entry)
        if qty < 1:
            continue
        total += costs.round_trip("BUY", entry, exit_, qty)["net"]
    return total
