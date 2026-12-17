"""Run the cost-aware strategy study and write a results file.

Usage (from backend/):
    python -m scripts.run_strategy_research --data /path/to/1min_csv_folder --out ../docs/research_results.json

The data folder holds one file per symbol (SYMBOL.csv, .csv.gz or .xlsx) with
timestamp, open, high, low, close, volume columns. No market data is committed.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from dataclasses import asdict
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.research.costs import CostModel, SlippageModel  # noqa: E402
from app.research.data import liquid_universe, load_folder  # noqa: E402
from app.research.metrics import summarize  # noqa: E402
from app.research.simulator import PortfolioRules, run_portfolio  # noqa: E402
from app.research.strategies import ORBParams, PullbackParams, VWAPRevParams  # noqa: E402
from app.research.walkforward import grid, in_sample_best, walk_forward, with_rules  # noqa: E402

GRIDS = {
    "orb": grid(ORBParams, or_minutes=[15, 30], reward_risk=[1.0, 2.0, 3.0],
                volume_mult=[1.0, 1.5], min_or_width_pct=[0.004, 0.008]),
    "vwap_reversion": grid(VWAPRevParams, band_k=[2.0, 2.5, 3.0], stop_k=[1.0, 2.0],
                           target_frac=[0.5, 1.0]),
    "trend_pullback": grid(PullbackParams, reward_risk=[1.5, 2.0, 3.0],
                           min_stop_pct=[0.0015, 0.004], swing_lookback=[10, 20]),
}

# Account profiles to compare. "small_scalp" is the many-small-trades idea as
# asked; "wider" trades fewer, larger moves so fixed costs are a smaller share.
PROFILES = {
    "small_scalp": PortfolioRules(capital=20_000, leverage=5, risk_per_trade=100,
                                  max_trades_per_day=5, max_daily_loss=300, cost_gate_mult=2.0),
    "wider": PortfolioRules(capital=20_000, leverage=5, risk_per_trade=200,
                            max_trades_per_day=2, max_daily_loss=400, cost_gate_mult=4.0),
}


def clean(obj):
    if isinstance(obj, float):
        return None if math.isnan(obj) or math.isinf(obj) else round(obj, 4)
    if isinstance(obj, dict):
        return {k: clean(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [clean(v) for v in obj]
    return obj


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--universe", type=int, default=30)
    ap.add_argument("--universe-month", default=None,
                    help="YYYY-MM used to rank liquidity (default: first month in data)")
    ap.add_argument("--robustness", action="store_true",
                    help="also re-run the best-looking walk-forward result with other universe sizes and training windows")
    args = ap.parse_args()

    t0 = time.time()
    data, reports = load_folder(args.data)
    all_dates = pd.concat([df["date"] for df in data.values()]).drop_duplicates().sort_values()
    first_month = args.universe_month or all_dates.iloc[0].strftime("%Y-%m")
    m_start = pd.Period(first_month, "M").start_time
    m_end = (pd.Period(first_month, "M") + 1).start_time
    symbols = liquid_universe(data, args.universe, m_start, m_end)
    trading_dates = pd.Series(all_dates.to_numpy())

    result = {
        "data": {
            "folder_files": len(reports),
            "first_bar": str(min(r.first for r in reports)),
            "last_bar": str(max(r.last for r in reports)),
            "trading_days": int(len(trading_dates)),
            "rows_dropped_as_malformed_or_out_of_session": int(sum(r.dropped_bad_rows for r in reports)),
            "universe_rank_window": f"{m_start.date()}..{(m_end - pd.Timedelta(days=1)).date()}",
            "universe": symbols,
        },
        "cost_model": "Upstox equity intraday, rates checked 2026-12-17; see app/research/costs.py",
        "profiles": {k: asdict(v) for k, v in PROFILES.items()},
        "strategies": {},
    }

    base_costs = CostModel(slippage=SlippageModel(bps=2.0))
    cache: dict = {}
    for strat, param_grid in GRIDS.items():
        print(f"[{time.time() - t0:6.0f}s] {strat}: {len(param_grid)} parameter sets", flush=True)
        sres = {}
        for pname, rules in PROFILES.items():
            wf = walk_forward(strat, param_grid, data, symbols, rules, base_costs,
                              trading_dates, cache=cache)
            ib_params, ib_sum = in_sample_best(strat, param_grid, data, symbols, rules, base_costs, cache)
            oos = wf["oos_trades"]
            # Same walk-forward choices, re-costed: zero costs shows the raw (gross) edge.
            sens = {}
            for label, cm in {
                "zero_costs_zero_slippage": None,
                "slippage_0bps": CostModel(slippage=SlippageModel(bps=0.0, min_ticks=0)),
                "slippage_5bps": CostModel(slippage=SlippageModel(bps=5.0)),
            }.items():
                if oos.empty:
                    sens[label] = None
                    continue
                if cm is None:
                    sens[label] = round(float(oos["gross"].sum()), 2)
                else:
                    re = sum(cm.round_trip("BUY" if r.side == 1 else "SELL", r.entry, r.exit, r.qty)["net"]
                             for r in oos.itertuples())
                    sens[label] = round(float(re), 2)
            sres[pname] = {
                "walk_forward_oos": wf["oos_summary"],
                "folds": wf["folds"],
                "oos_net_under_other_costs": sens,
                "oos_exit_reasons": oos["reason"].value_counts().to_dict() if not oos.empty else {},
                "in_sample_best_params": asdict(ib_params),
                "in_sample_best_summary": ib_sum,
            }
        result["strategies"][strat] = sres
    if args.robustness:
        rob = []
        for n in (20, 30, 50):
            uni = liquid_universe(data, n, m_start, m_end)
            for tm in (1, 2, 3):
                print(f"[{time.time() - t0:6.0f}s] robustness universe={n} train_months={tm}", flush=True)
                wf = walk_forward("trend_pullback", GRIDS["trend_pullback"], data, uni, PROFILES["wider"],
                                  base_costs, trading_dates, train_months=tm, cache={})
                s = wf["oos_summary"]
                rob.append({"strategy": "trend_pullback", "profile": "wider", "universe": n,
                            "train_months": tm, "trades": s["trades"], "net_total": s["net_total"],
                            "expectancy": s["expectancy"], "t_stat": s["t_stat"],
                            "max_drawdown": s["max_drawdown"],
                            "fold_test_net": [f["test_net"] for f in wf["folds"]]})
        result["robustness"] = rob
    print(f"[{time.time() - t0:6.0f}s] done", flush=True)
    result["runtime_seconds"] = round(time.time() - t0, 1)
    Path(args.out).write_text(json.dumps(clean(result), indent=2, default=str))


if __name__ == "__main__":
    main()
