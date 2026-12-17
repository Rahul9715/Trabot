"""Parameter grids, cached candidate generation and rolling walk-forward tests."""
from __future__ import annotations

import itertools
from dataclasses import asdict, dataclass, replace

import pandas as pd

from .costs import CostModel
from .metrics import summarize
from .simulator import PortfolioRules, run_portfolio, simulate_exits
from .strategies import STRATEGIES


def grid(params_cls, **axes) -> list:
    keys = list(axes)
    return [params_cls(**dict(zip(keys, combo))) for combo in itertools.product(*axes.values())]


def outcomes_for(strategy: str, params, data: dict[str, pd.DataFrame], symbols: list[str]) -> pd.DataFrame:
    fn, _ = STRATEGIES[strategy]
    frames = []
    for sym in symbols:
        df = data[sym]
        cands = fn(sym, df, params)
        out = simulate_exits(df, cands)
        if not out.empty:
            frames.append(out)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _between(outcomes: pd.DataFrame, start, end) -> pd.DataFrame:
    if outcomes.empty:
        return outcomes
    d = pd.to_datetime(outcomes["date"])
    return outcomes[(d >= pd.Timestamp(start)) & (d < pd.Timestamp(end))]


@dataclass
class Fold:
    train_start: pd.Timestamp
    train_end: pd.Timestamp
    test_end: pd.Timestamp


def monthly_folds(dates: pd.Series, train_months: int = 2) -> list[Fold]:
    months = sorted(pd.to_datetime(dates).dt.to_period("M").unique())
    folds = []
    for i in range(train_months, len(months)):
        folds.append(Fold(months[i - train_months].start_time,
                          months[i].start_time,
                          (months[i] + 1).start_time))
    return folds


def walk_forward(strategy: str, param_grid: list, data, symbols, rules: PortfolioRules,
                 costs: CostModel, trading_dates: pd.Series, train_months: int = 2,
                 min_train_trades: int = 20, cache: dict | None = None) -> dict:
    """Pick params on each training window, trade them on the next unseen month.

    If no parameter set made money in training, the fold stands aside (no trades):
    a 'do not trade' decision is part of the method, not a failure.
    """
    cache = {} if cache is None else cache
    for p in param_grid:
        key = (strategy, p)
        if key not in cache:
            cache[key] = outcomes_for(strategy, p, data, symbols)
    folds = monthly_folds(trading_dates, train_months)
    oos, log = [], []
    for f in folds:
        best, best_score, best_sum = None, None, None
        for p in param_grid:
            tr = run_portfolio(_between(cache[(strategy, p)], f.train_start, f.train_end), rules, costs)
            s = summarize(tr, rules.capital)
            if s["trades"] < min_train_trades:
                continue
            score = s["net_total"]
            if best_score is None or score > best_score:
                best, best_score, best_sum = p, score, s
        traded = best is not None and best_score > 0
        te = pd.DataFrame()
        if traded:
            te = run_portfolio(_between(cache[(strategy, best)], f.train_end, f.test_end), rules, costs)
            if not te.empty:
                oos.append(te)
        log.append({
            "train": f"{f.train_start.date()}..{(f.train_end - pd.Timedelta(days=1)).date()}",
            "test": f"{f.train_end.date()}..{(f.test_end - pd.Timedelta(days=1)).date()}",
            "params": asdict(best) if best is not None else None,
            "train_net": best_sum["net_total"] if best_sum else None,
            "train_trades": best_sum["trades"] if best_sum else 0,
            "traded": traded,
            "test_net": float(te["net"].sum()) if not te.empty else 0.0,
            "test_trades": int(len(te)),
        })
    oos_trades = pd.concat(oos, ignore_index=True) if oos else pd.DataFrame()
    test_days = trading_dates[pd.to_datetime(trading_dates) >= folds[0].train_end].nunique() if folds else 0
    return {"folds": log, "oos_trades": oos_trades,
            "oos_summary": summarize(oos_trades, rules.capital, int(test_days)),
            "cache": cache}


def in_sample_best(strategy: str, param_grid: list, data, symbols, rules, costs, cache) -> tuple:
    """The best parameter set over the WHOLE period: an optimistic, overfit upper bound."""
    best = None
    for p in param_grid:
        key = (strategy, p)
        if key not in cache:
            cache[key] = outcomes_for(strategy, p, data, symbols)
        s = summarize(run_portfolio(cache[key], rules, costs), rules.capital)
        if best is None or s["net_total"] > best[1]["net_total"]:
            best = (p, s)
    return best


def with_rules(rules: PortfolioRules, **kw) -> PortfolioRules:
    return replace(rules, **kw)
