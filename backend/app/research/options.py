"""Same-day Nifty debit-spread study on 1-minute option candles.

Input: "rolling" files of the form
    {index, from, to, series: {"ATM_CALL" | "ATM+k_CALL" | "ATM-k_PUT" ...:
        {open, high, low, close, volume, iv, oi, strike, spot, timestamp}}}
where each series follows the strike that is k steps from at-the-money, minute
by minute, for the nearest expiry. We rebuild fixed-strike prices from them:
the price of strike K at minute m is taken from whichever series had strike K
at that minute. A spread is only valued at minutes where both strikes exist.

Only same-day trades are tested: entry and exit on the same session. Holding
overnight would need each contract's expiry, which the rolling files do not
state, so multi-day spreads are out of scope here.
"""
from __future__ import annotations

import gzip
import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from .costs import ChargeSchedule, Product, order_charges

NIFTY_LOT = 65  # from 2025-12-30 (NSE lot revision)
STRIKE_STEP = 50

UPSTOX_INDEX_OPTIONS = ChargeSchedule(
    source="https://upstox.com/brokerage-charges/",
    checked_on="2026-12-17",
    product=Product.INTRADAY,
    brokerage_flat=20.0,
    brokerage_pct=None,
    stt_buy_pct=0.0,
    stt_sell_pct=0.0015,  # on premium, from 2026-04-01
    exchange_txn_pct=0.0003553,  # on premium, NSE from 2026-03-01
    sebi_per_crore=10.0,
    stamp_buy_pct=0.00003,
    ipft_per_crore=0.01,
    gst_pct=0.18,
)


def load_rolling_days(folder: str | Path, index: str = "NIFTY") -> dict[pd.Timestamp, pd.DataFrame]:
    """Return {session date: long DataFrame(minute, kind, strike, close, spot)}."""
    days: dict[pd.Timestamp, list[pd.DataFrame]] = {}
    for f in sorted(Path(folder).glob(f"{index}_*.json.gz")):
        with gzip.open(f) as fh:
            d = json.load(fh)
        series = d.get("series") or {}
        for name, s in series.items():
            n = len(s.get("timestamp", []))
            if n == 0 or any(len(s.get(k, [])) != n for k in ("close", "strike", "spot")):
                continue
            kind = "CE" if name.endswith("CALL") else "PE"
            ts = pd.to_datetime(np.asarray(s["timestamp"], dtype="int64"), unit="s", utc=True).tz_convert("Asia/Kolkata").tz_localize(None)
            df = pd.DataFrame({"ts": ts, "kind": kind, "strike": np.asarray(s["strike"], dtype=float),
                               "close": np.asarray(s["close"], dtype=float),
                               "spot": np.asarray(s["spot"], dtype=float)})
            df = df[(df["close"] > 0) & df["strike"].notna()]
            for date, g in df.groupby(df["ts"].dt.normalize()):
                days.setdefault(date, []).append(g)
    out = {}
    for date, parts in days.items():
        g = pd.concat(parts, ignore_index=True).drop_duplicates(["ts", "kind", "strike"])
        g["minute"] = ((g["ts"].dt.hour * 60 + g["ts"].dt.minute) - (9 * 60 + 15)).astype(int)
        g = g[(g["minute"] >= 0) & (g["minute"] <= 374)]
        if g["minute"].nunique() >= 300:  # skip badly incomplete sessions
            out[date] = g
    return out


@dataclass(frozen=True)
class SpreadParams:
    or_minutes: int = 30  # signal: spot breaks the opening range after this many minutes
    width_steps: int = 2  # short strike this many 50-point steps OTM from the long strike
    target_frac: float = 0.5  # take profit when spread value is +50% of debit
    stop_frac: float = 0.5  # stop when spread value is -50% of debit
    last_entry_minute: int = 180  # 12:15
    exit_minute: int = 360  # 15:15


@dataclass(frozen=True)
class OptionCosts:
    schedule: ChargeSchedule = UPSTOX_INDEX_OPTIONS
    slip_frac: float = 0.005  # half-spread per leg as a fraction of premium
    slip_min: float = 0.10  # at least two ticks per leg

    def slip(self, price: float) -> float:
        return max(self.slip_min, self.slip_frac * price)


def _panel(g: pd.DataFrame) -> tuple[pd.DataFrame, pd.Series]:
    px = g.pivot_table(index="minute", columns=["kind", "strike"], values="close", aggfunc="last")
    spot = g.groupby("minute")["spot"].median()
    return px, spot


def spread_trade(date, g: pd.DataFrame, p: SpreadParams, costs: OptionCosts, lots: int = 1) -> dict | None:
    px, spot = _panel(g)
    or_spot = spot[spot.index < p.or_minutes]
    if len(or_spot) < p.or_minutes * 0.8:
        return None
    hi, lo = or_spot.max(), or_spot.min()
    after = spot[(spot.index >= p.or_minutes) & (spot.index <= p.last_entry_minute)]
    brk = after[(after > hi) | (after < lo)]
    if brk.empty:
        return None
    sig_min = int(brk.index[0])
    bull = brk.iloc[0] > hi
    kind = "CE" if bull else "PE"
    entry_min = sig_min + 1
    s0 = spot.get(entry_min, spot.get(sig_min))
    atm = round(s0 / STRIKE_STEP) * STRIKE_STEP
    k_long = atm
    k_short = atm + (p.width_steps * STRIKE_STEP if bull else -p.width_steps * STRIKE_STEP)
    if (kind, k_long) not in px.columns or (kind, k_short) not in px.columns:
        return None
    legs = px[[(kind, k_long), (kind, k_short)]].dropna()
    legs = legs[legs.index >= entry_min]
    if legs.empty or legs.index[0] > entry_min + 2:
        return None
    long0, short0 = legs.iloc[0]
    qty = NIFTY_LOT * lots
    long_fill = long0 + costs.slip(long0)
    short_fill = short0 - costs.slip(short0)
    debit = long_fill - short_fill
    width = p.width_steps * STRIKE_STEP
    if debit <= 0 or debit >= width:
        return None
    value = legs.iloc[:, 0] - legs.iloc[:, 1]
    tgt = debit * (1 + p.target_frac)
    stp = debit * (1 - p.stop_frac)
    path = value[(value.index > legs.index[0]) & (value.index <= p.exit_minute)]
    hit = path[(path >= tgt) | (path <= stp)]
    if not hit.empty:
        xm = int(hit.index[0])
        reason = "target" if hit.iloc[0] >= tgt else "stop"
    else:
        xm = int(path.index[-1]) if len(path) else int(legs.index[0])
        reason = "time"
    l_x, s_x = legs.loc[xm]
    long_exit = l_x - costs.slip(l_x)
    short_exit = s_x + costs.slip(s_x)
    gross_mid = ((l_x - s_x) - (long0 - short0)) * qty
    after_slip = ((long_exit - short_exit) - debit) * qty
    ch = (order_charges(costs.schedule, "BUY", long_fill, qty) + order_charges(costs.schedule, "SELL", short_fill, qty)
          + order_charges(costs.schedule, "SELL", long_exit, qty) + order_charges(costs.schedule, "BUY", short_exit, qty))
    return {"date": date, "side": "bull_call" if bull else "bear_put", "entry_minute": int(legs.index[0]),
            "exit_minute": xm, "long_strike": k_long, "short_strike": k_short, "debit": debit,
            "max_loss": debit * qty, "qty": qty, "order_value": debit * qty, "reason": reason,
            "gross": gross_mid, "slippage": gross_mid - after_slip, "charges": ch.total,
            "net": after_slip - ch.total}


def run_spreads(days: dict, p: SpreadParams, costs: OptionCosts = OptionCosts()) -> pd.DataFrame:
    rows = [t for d in sorted(days) if (t := spread_trade(d, days[d], p, costs)) is not None]
    return pd.DataFrame(rows)
