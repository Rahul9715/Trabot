"""Performance metrics computed on NET (after-cost) trade P&L."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd


def summarize(trades: pd.DataFrame, capital: float, trading_days: int | None = None) -> dict:
    if trades is None or trades.empty:
        return {"trades": 0, "net_total": 0.0, "expectancy": 0.0, "win_rate": 0.0,
                "profit_factor": float("nan"), "max_drawdown": 0.0, "max_drawdown_pct": 0.0,
                "gross_total": 0.0, "costs_total": 0.0, "t_stat": float("nan")}
    net = trades["net"].to_numpy(dtype=float)
    wins, losses = net[net > 0], net[net <= 0]
    equity = capital + np.cumsum(net)
    peak = np.maximum.accumulate(np.concatenate([[capital], equity]))[1:]
    dd = equity - peak
    daily = trades.groupby("date")["net"].sum()
    days = trading_days or len(daily)
    daily_full = np.concatenate([daily.to_numpy(), np.zeros(max(days - len(daily), 0))])
    sd_day = daily_full.std(ddof=1) if len(daily_full) > 1 else float("nan")
    costs_total = float(trades["charges"].sum() + trades["slippage"].sum())
    gross_total = float(trades["gross"].sum())
    sd_trade = net.std(ddof=1) if len(net) > 1 else float("nan")
    return {
        "trades": int(len(net)),
        "trading_days": int(days),
        "trades_per_day": len(net) / days if days else 0.0,
        "win_rate": float(len(wins) / len(net)),
        "avg_win": float(wins.mean()) if len(wins) else 0.0,
        "avg_loss": float(losses.mean()) if len(losses) else 0.0,
        "expectancy": float(net.mean()),
        "t_stat": float(net.mean() / (sd_trade / math.sqrt(len(net)))) if sd_trade and sd_trade > 0 else float("nan"),
        "profit_factor": float(wins.sum() / -losses.sum()) if losses.sum() < 0 else float("inf"),
        "gross_total": gross_total,
        "costs_total": costs_total,
        "costs_pct_of_gross_abs": float(costs_total / max(abs(gross_total), 1e-9)),
        "net_total": float(net.sum()),
        "return_pct": float(net.sum() / capital * 100),
        "max_drawdown": float(dd.min()),
        "max_drawdown_pct": float(dd.min() / capital * 100),
        "worst_day": float(daily.min()),
        "best_day": float(daily.max()),
        "positive_days_pct": float((daily > 0).sum() / days * 100) if days else 0.0,
        "daily_sharpe_annualised": float(daily_full.mean() / sd_day * math.sqrt(250)) if sd_day and sd_day > 0 else float("nan"),
        "avg_order_value": float(trades["order_value"].mean()),
    }


def after_income_tax(net_total: float, slab_rate: float) -> float:
    """Yearly net profit after income tax at the person's marginal slab (losses are not taxed)."""
    return net_total * (1 - slab_rate) if net_total > 0 else net_total
