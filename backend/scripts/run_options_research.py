"""Walk-forward study of same-day Nifty debit spreads.

Usage (from backend/):
    python -m scripts.run_options_research --data /path/to/rolling_folder --out ../docs/options_results.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import asdict
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.research.metrics import summarize  # noqa: E402
from app.research.options import NIFTY_LOT, OptionCosts, SpreadParams, load_rolling_days, run_spreads  # noqa: E402
from app.research.walkforward import grid  # noqa: E402
from scripts.run_strategy_research import clean  # noqa: E402

GRID = grid(SpreadParams, or_minutes=[15, 30], width_steps=[2, 4],
            target_frac=[0.5, 1.0], stop_frac=[0.3, 0.5])
CAPITAL = 50_000.0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--train-months", type=int, default=6)
    args = ap.parse_args()
    t0 = time.time()
    days = load_rolling_days(args.data)
    result = {"data": {"sessions": len(days), "first": str(min(days).date()), "last": str(max(days).date())},
              "lot_size": NIFTY_LOT, "capital": CAPITAL}
    for label, costs in {"base": OptionCosts(),
                         "low_slippage": OptionCosts(slip_frac=0.001, slip_min=0.05)}.items():
        result[label] = study(days, costs, args.train_months)
    result["runtime_seconds"] = round(time.time() - t0, 1)
    Path(args.out).write_text(json.dumps(clean(result), indent=2, default=str))
    print("done", round(time.time() - t0))


def study(days, costs: OptionCosts, train_months: int) -> dict:
    trades = {p: run_spreads(days, p, costs) for p in GRID}
    months = sorted(pd.Series(list(days)).dt.to_period("M").unique())
    oos, folds = [], []
    for i in range(train_months, len(months)):
        tr_s, tr_e, te_e = months[i - train_months].start_time, months[i].start_time, (months[i] + 1).start_time
        best, best_net = None, None
        for p, t in trades.items():
            w = t[(t["date"] >= tr_s) & (t["date"] < tr_e)]
            if len(w) >= 30 and (best_net is None or w["net"].sum() > best_net):
                best, best_net = p, float(w["net"].sum())
        traded = best is not None and best_net > 0
        te = pd.DataFrame()
        if traded:
            t = trades[best]
            te = t[(t["date"] >= tr_e) & (t["date"] < te_e)]
            oos.append(te)
        folds.append({"test_month": str(months[i]), "params": asdict(best) if best else None,
                      "train_net": best_net, "traded": traded, "test_trades": int(len(te)),
                      "test_net": float(te["net"].sum()) if len(te) else 0.0})
    oos_t = pd.concat(oos, ignore_index=True) if oos else pd.DataFrame()
    per_params = {}
    for p, t in trades.items():
        s = summarize(t, CAPITAL)
        per_params[json.dumps(asdict(p))] = {k: s[k] for k in ("trades", "win_rate", "expectancy", "gross_total",
                                                                "costs_total", "net_total", "max_drawdown")}
    return {
        "costs": {"schedule": costs.schedule.source + " checked " + costs.schedule.checked_on,
                  "slippage_per_leg": f"max({costs.slip_min}, {costs.slip_frac:.1%} of premium)"},
        "walk_forward_oos": summarize(oos_t, CAPITAL),
        "oos_gross_no_costs": float(oos_t["gross"].sum()) if not oos_t.empty else 0.0,
        "folds": folds,
        "all_params_full_period": per_params,
    }


if __name__ == "__main__":
    main()
