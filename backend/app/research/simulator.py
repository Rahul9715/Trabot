"""Bar-by-bar exit simulation and portfolio replay with Indian costs.

Fill assumptions (deliberately conservative):
  * entry at the OPEN of the bar after the signal bar;
  * stop and target are fixed distances from that entry price;
  * if a bar touches both stop and target, the stop is assumed to fill first;
  * a stop gapped through fills at the bar open (worse than the stop);
  * a target fills at the target price, never better;
  * any open position is squared off at the open of the 15:15 bar (MIS);
  * slippage and every statutory charge are applied to each fill (see costs.py).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .costs import CostModel

SQUARE_OFF_MINUTE = 360  # 15:15 IST


def simulate_exits(df: pd.DataFrame, cands: pd.DataFrame, last_entry_minute: int = 330) -> pd.DataFrame:
    """Turn one symbol's candidates into per-share trade outcomes."""
    if cands.empty:
        return pd.DataFrame()
    o, h, l = df["open"].to_numpy(), df["high"].to_numpy(), df["low"].to_numpy()
    minute = df["minute"].to_numpy()
    dates = df["date"].to_numpy()
    ts = df["timestamp"].to_numpy()
    n = len(df)
    rows = []
    for c in cands.itertuples(index=False):
        e = int(c.signal_idx) + 1
        if e >= n or dates[e] != dates[c.signal_idx] or minute[e] > last_entry_minute:
            continue
        side = int(c.side)
        entry = float(o[e])
        stop = entry - side * float(c.stop_dist)
        target = entry + side * float(c.target_dist)
        # Last bar we may hold through: same day, before square-off.
        end = e
        while end + 1 < n and dates[end + 1] == dates[e] and minute[end + 1] < SQUARE_OFF_MINUTE:
            end += 1
        seg = slice(e, end + 1)
        if side == 1:
            stop_hit = l[seg] <= stop
            tgt_hit = h[seg] >= target
        else:
            stop_hit = h[seg] >= stop
            tgt_hit = l[seg] <= target
        si = int(np.argmax(stop_hit)) if stop_hit.any() else None
        ti = int(np.argmax(tgt_hit)) if tgt_hit.any() else None
        if si is not None and (ti is None or si <= ti):
            x = e + si
            gap_through = (o[x] <= stop) if side == 1 else (o[x] >= stop)
            exit_px, reason = (float(o[x]) if gap_through else stop), "stop"
        elif ti is not None:
            x = e + ti
            exit_px, reason = target, "target"
        else:
            x = end + 1 if (end + 1 < n and dates[end + 1] == dates[e]) else end
            exit_px = float(o[x]) if x != end else float(df["close"].iat[end])
            reason = "square_off"
        rows.append({
            "symbol": c.symbol, "date": dates[e], "side": side,
            "entry_time": ts[e], "exit_time": ts[x], "entry": entry, "exit": exit_px,
            "stop_dist": float(c.stop_dist), "target_dist": float(c.target_dist),
            "score": float(c.score), "reason": reason,
        })
    return pd.DataFrame(rows)


@dataclass(frozen=True)
class PortfolioRules:
    capital: float = 20_000.0
    leverage: float = 5.0  # MIS intraday margin is 20% => up to 5x exposure
    risk_per_trade: float = 100.0  # rupees lost if the stop is hit, before costs
    max_open: int = 1
    max_trades_per_day: int = 5
    max_daily_loss: float = 300.0  # stop opening trades once the day's net reaches -this
    cost_gate_mult: float = 2.0  # target profit must be >= this x round-trip cost
    min_order_value: float = 0.0


def run_portfolio(outcomes: pd.DataFrame, rules: PortfolioRules, costs: CostModel) -> pd.DataFrame:
    """Replay trades in time order under the account rules; returns taken trades with net P&L."""
    if outcomes.empty:
        return pd.DataFrame()
    o = outcomes.sort_values(["entry_time", "score"], ascending=[True, False]).reset_index(drop=True)
    taken = []
    open_exits: list = []
    day = None
    day_count = 0
    for r in o.itertuples(index=False):
        if r.date != day:
            day, day_count, open_exits = r.date, 0, []
        open_exits = [t for t in open_exits if t > r.entry_time]
        if len(open_exits) >= rules.max_open or day_count >= rules.max_trades_per_day:
            continue
        # The loss cap sees only trades already closed, as a live cap would.
        if _realised_before(taken, day, r.entry_time) <= -rules.max_daily_loss:
            continue
        qty = int(rules.risk_per_trade // r.stop_dist)
        qty = min(qty, int(rules.capital * rules.leverage // r.entry))
        if qty < 1 or qty * r.entry < rules.min_order_value:
            continue
        side_str = "BUY" if r.side == 1 else "SELL"
        flat = costs.round_trip(side_str, r.entry, r.entry, qty)
        cost_estimate = -flat["net"]
        if r.target_dist * qty < rules.cost_gate_mult * cost_estimate:
            continue
        rt = costs.round_trip(side_str, r.entry, r.exit, qty)
        taken.append({**r._asdict(), "qty": qty, "order_value": qty * r.entry,
                      "gross": rt["gross"], "slippage": rt["slippage"],
                      "charges": rt["charges"], "net": rt["net"]})
        day_count += 1
        open_exits.append(r.exit_time)
    return pd.DataFrame(taken)


def _realised_before(taken: list[dict], day, when) -> float:
    return sum(t["net"] for t in taken if t["date"] == day and t["exit_time"] <= when)
