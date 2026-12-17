"""Walk-forward study of multi-day swing strategies at delivery rates.

Usage (from backend/):
    python -m scripts.run_swing_research --data /path/to/daily_csv_folder --out ../docs/swing_results.json

The folder holds one daily OHLCV CSV per symbol (Date, Open, High, Low, Close, Volume).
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

from app.research.metrics import after_income_tax, summarize  # noqa: E402
from app.research.swing import (DELIVERY_COSTS, ZERO_BROKERAGE_DELIVERY, BaseBreakoutParams,  # noqa: E402
                                MeanReversionParams, SwingPullbackParams, SwingRules, add_indicators,
                                buy_and_hold, load_daily_folder, run_swing_portfolio, swing_outcomes)
from app.research.walkforward import grid  # noqa: E402
from scripts.run_strategy_research import clean  # noqa: E402

GRIDS = {
    "swing_pullback": grid(SwingPullbackParams, reward_risk=[1.5, 2.0, 3.0], stop_atr=[0.5, 1.0],
                           max_hold=[5, 10]),
    "base_breakout": grid(BaseBreakoutParams, base_days=[20, 40], max_base_width=[0.08, 0.12],
                          reward_risk=[2.0, 3.0], max_hold=[10, 20]),
    "mean_reversion": grid(MeanReversionParams, rsi_max=[5.0, 10.0], min_down_days=[2, 3],
                           stop_atr=[2.0, 3.0], max_hold=[3, 5]),
}

PROFILES = {
    # 1% risk per trade, up to 3 positions.
    "three_positions": SwingRules(capital=50_000, risk_per_trade=500, max_positions=3,
                                  max_position_value=17_000, cost_gate_mult=3.0),
    # Fewer, larger orders so the flat ₹20 brokerage + DP charge is a smaller share.
    "two_large_positions": SwingRules(capital=50_000, risk_per_trade=1_000, max_positions=2,
                                      max_position_value=25_000, cost_gate_mult=3.0,
                                      min_order_value=15_000),
}

STCG_RATE = 0.20  # short-term capital gains on listed equity held < 12 months (from 2024-07-23)


def between(df: pd.DataFrame, col: str, start, end) -> pd.DataFrame:
    if df.empty:
        return df
    return df[(df[col] >= pd.Timestamp(start)) & (df[col] < pd.Timestamp(end))]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--train-years", type=int, default=3)
    args = ap.parse_args()
    t0 = time.time()

    data = {k: add_indicators(v) for k, v in load_daily_folder(args.data).items()}
    first = min(d["date"].iloc[0] for d in data.values())
    last = max(d["date"].iloc[-1] for d in data.values())
    # Indicators need 200 days; the first full year after that starts the training.
    start_year = (first + pd.Timedelta(days=300)).year + 1
    test_years = list(range(start_year + args.train_years, last.year + 1))

    result = {"data": {"symbols": sorted(data), "first_bar": str(first.date()), "last_bar": str(last.date()),
                       "data_breaks_excluded": int(sum(d["data_break"].sum() for d in data.values()))},
              "test_years": test_years, "profiles": {k: asdict(v) for k, v in PROFILES.items()},
              "cost_model": DELIVERY_COSTS.schedule.source + " checked " + DELIVERY_COSTS.schedule.checked_on,
              "slippage_bps": DELIVERY_COSTS.slippage.bps, "strategies": {}, "benchmark": {}}

    for y in test_years:
        result["benchmark"][str(y)] = round(buy_and_hold(data, pd.Timestamp(f"{y}-01-01"),
                                                         pd.Timestamp(f"{y + 1}-01-01"), 50_000), 2)
    oos_start = pd.Timestamp(f"{test_years[0]}-01-01")
    result["benchmark_note"] = ("Equal-weight buy-and-hold of the same stocks, bought on the first trading day "
                                "of each test year and sold on its last day, delivery costs included.")

    cache = {}
    for strat, param_grid in GRIDS.items():
        print(f"[{time.time() - t0:5.0f}s] {strat}", flush=True)
        for p in param_grid:
            cache[(strat, p)] = swing_outcomes(strat, p, data)
        sres = {}
        for pname, rules in PROFILES.items():
            oos, folds = [], []
            for y in test_years:
                tr_s, tr_e = pd.Timestamp(f"{y - args.train_years}-01-01"), pd.Timestamp(f"{y}-01-01")
                te_e = pd.Timestamp(f"{y + 1}-01-01")
                best, best_net, best_n = None, None, 0
                for p in param_grid:
                    t = run_swing_portfolio(between(cache[(strat, p)], "entry_date", tr_s, tr_e), rules)
                    if len(t) < 15:
                        continue
                    net = float(t["net"].sum())
                    if best_net is None or net > best_net:
                        best, best_net, best_n = p, net, len(t)
                traded = best is not None and best_net > 0
                te = pd.DataFrame()
                if traded:
                    te = run_swing_portfolio(between(cache[(strat, best)], "entry_date", tr_e, te_e), rules)
                    if not te.empty:
                        oos.append(te)
                folds.append({"test_year": y, "params": asdict(best) if best else None,
                              "train_net": best_net, "train_trades": best_n, "traded": traded,
                              "test_trades": int(len(te)), "test_net": float(te["net"].sum()) if len(te) else 0.0,
                              "benchmark_net": result["benchmark"][str(y)]})
            oos_t = pd.concat(oos, ignore_index=True) if oos else pd.DataFrame()
            summ = summarize(oos_t, rules.capital)
            # Same trades re-costed under other assumptions.
            sens = {}
            if not oos_t.empty:
                sens["gross_no_costs"] = float(oos_t["gross"].sum())
                sens["zero_brokerage_delivery"] = float(sum(
                    ZERO_BROKERAGE_DELIVERY.round_trip("BUY", r.entry, r.exit, r.qty)["net"] for r in oos_t.itertuples()))
            yearly = oos_t.groupby(pd.to_datetime(oos_t["date"]).dt.year)["net"].sum() if not oos_t.empty else pd.Series(dtype=float)
            sres[pname] = {
                "walk_forward_oos": summ,
                "after_stcg_tax_net": sum(after_income_tax(v, STCG_RATE) for v in yearly.to_list()),
                "oos_net_under_other_costs": sens,
                "exit_reasons": oos_t["reason"].value_counts().to_dict() if not oos_t.empty else {},
                "avg_days_held": float(oos_t["days_held"].mean()) if not oos_t.empty else None,
                "folds": folds,
            }
            # Hindsight reference: best fixed parameters over the whole OOS span.
            hs = max(((p, summarize(run_swing_portfolio(between(cache[(strat, p)], "entry_date", oos_start,
                                                                     pd.Timestamp("2100-01-01")), rules), rules.capital))
                      for p in param_grid), key=lambda x: x[1]["net_total"])
            sres[pname]["hindsight_best"] = {"params": asdict(hs[0]), "summary": hs[1]}
        result["strategies"][strat] = sres
    result["benchmark_total"] = round(sum(result["benchmark"].values()), 2)
    result["runtime_seconds"] = round(time.time() - t0, 1)
    Path(args.out).write_text(json.dumps(clean(result), indent=2, default=str))
    print(f"[{time.time() - t0:5.0f}s] done", flush=True)


if __name__ == "__main__":
    main()
