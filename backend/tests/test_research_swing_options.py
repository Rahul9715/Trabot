import gzip
import json

import numpy as np
import pandas as pd
import pytest

from app.research.costs import order_charges
from app.research.options import (UPSTOX_INDEX_OPTIONS, OptionCosts, SpreadParams, load_rolling_days,
                                  spread_trade)
from app.research.swing import (DELIVERY_COSTS, SwingRules, add_indicators, buy_and_hold, load_daily_csv,
                                run_swing_portfolio, simulate_swing)


def _daily(prices, start="2020-01-01"):
    dates = pd.bdate_range(start, periods=len(prices))
    rows = [{"date": d, "open": o, "high": h, "low": l, "close": c, "volume": 1000}
            for d, (o, h, l, c) in zip(dates, prices)]
    df = pd.DataFrame(rows)
    return add_indicators(df)


def _cand(signal_idx, stop, target, max_hold=5, sma5_exit=False):
    return pd.DataFrame([{"signal_idx": signal_idx, "stop_dist": stop, "target_dist": target,
                          "max_hold": max_hold, "exit_on_sma5": sma5_exit, "score": 1.0}])


def test_daily_loader_handles_day_first_dates(tmp_path):
    p = tmp_path / "X.csv"
    p.write_text("Date,Open,High,Low,Close,Adj Close,Volume\n10-10-2012,10,11,9,10.5,10,100\n"
                 "11-10-2012,10.5,11,10,10.8,10,100\n")
    df = load_daily_csv(p)
    assert list(df["date"].dt.strftime("%Y-%m-%d")) == ["2012-10-10", "2012-10-11"]


def test_swing_entry_next_open_and_gap_down_stop_fills_at_open():
    df = _daily([(100, 101, 99, 100), (100, 101, 99, 100), (100, 100.5, 99.5, 100), (90, 91, 89, 90)])
    out = simulate_swing("X", df, _cand(0, stop=5, target=10))
    r = out.iloc[0]
    assert r["entry"] == 100 and r["reason"] == "stop" and r["exit"] == pytest.approx(90)


def test_swing_time_exit_at_next_open():
    df = _daily([(100, 101, 99, 100)] * 4 + [(102, 102, 101, 101.5)])
    out = simulate_swing("X", df, _cand(0, stop=5, target=10, max_hold=2))
    r = out.iloc[0]
    assert r["reason"] == "time" and r["exit_date"] == df["date"].iloc[3] and r["exit"] == 100


def test_trades_across_data_breaks_are_dropped():
    df = _daily([(100, 101, 99, 100), (100, 101, 99, 100), (300, 301, 299, 300), (300, 301, 299, 300)])
    assert simulate_swing("X", df, _cand(0, stop=5, target=500, max_hold=3)).empty


def _swing_outcome(sym, entry_date, exit_date, entry=500.0, exit=520.0, stop=10.0, target=30.0):
    return {"symbol": sym, "signal_date": pd.Timestamp(entry_date), "entry_date": pd.Timestamp(entry_date),
            "exit_date": pd.Timestamp(exit_date), "entry": entry, "exit": exit, "stop_dist": stop,
            "target_dist": target, "score": 1.0, "reason": "target", "days_held": 3}


def test_swing_portfolio_limits_positions_cash_and_duplicates():
    o = pd.DataFrame([
        _swing_outcome("A", "2021-01-04", "2021-01-08"),
        _swing_outcome("A", "2021-01-05", "2021-01-07"),  # same symbol already held
        _swing_outcome("B", "2021-01-05", "2021-01-08"),
        _swing_outcome("C", "2021-01-06", "2021-01-08"),  # over max positions
    ])
    rules = SwingRules(capital=50_000, risk_per_trade=500, max_positions=2, max_position_value=25_000,
                       cost_gate_mult=0, min_order_value=0)
    t = run_swing_portfolio(o, rules)
    assert list(t["symbol"]) == ["A", "B"]
    assert (t["order_value"] <= 25_000).all()
    assert t["qty"].iloc[0] == 50  # 500 risk / 10 stop
    assert (t["net"] < t["gross"]).all()


def test_delivery_round_trip_on_20k_costs_about_0_6_percent():
    rt = DELIVERY_COSTS.round_trip("BUY", 500, 500, 40)
    assert 0.5 < -rt["net"] / 20_000 * 100 < 0.8


def test_buy_and_hold_benchmark_is_net_of_costs():
    df = _daily([(100, 101, 99, 100)] * 5)
    res = buy_and_hold({"X": df}, df["date"].iloc[0], df["date"].iloc[-1] + pd.Timedelta(days=1), 10_000)
    assert res < 0  # flat prices: only costs


def test_option_charges_apply_stt_on_sold_premium():
    c = order_charges(UPSTOX_INDEX_OPTIONS, "SELL", 100.0, 65)
    assert c.stt == pytest.approx(6500 * 0.0015)
    assert c.brokerage == 20.0


def _write_rolling(folder, date="2024-01-02"):
    base = pd.Timestamp(f"{date} 09:15", tz="Asia/Kolkata").tz_convert("UTC").timestamp()
    n = 375
    ts = [int(base + 60 * i) for i in range(n)]
    spot = np.full(n, 22000.0)
    spot[40:] = 22100.0  # breaks above the opening range at minute 40
    def series(strike, prices):
        return {"open": prices, "high": prices, "low": prices, "close": prices, "volume": [1] * n,
                "iv": [0] * n, "oi": [0] * n, "strike": [strike] * n, "spot": spot.tolist(), "timestamp": ts}
    long_px = [100.0] * 41 + [180.0] * (n - 41)
    short_px = [50.0] * 41 + [70.0] * (n - 41)
    d = {"index": "NIFTY", "from": date, "to": date,
         "series": {"ATM_CALL": series(22000.0, long_px), "ATM+2_CALL": series(22100.0, short_px)}}
    with gzip.open(folder / f"NIFTY_{date}.json.gz", "wt") as fh:
        json.dump(d, fh)


def test_spread_skips_when_a_leg_strike_is_missing(tmp_path):
    _write_rolling(tmp_path)
    days = load_rolling_days(tmp_path)
    assert len(days) == 1
    date, g = next(iter(days.items()))
    p = SpreadParams(or_minutes=30, width_steps=2)
    t = spread_trade(date, g, p, OptionCosts(slip_frac=0, slip_min=0))
    # ATM at entry is 22100 and only 22000/22100 exist, so the 22300 short leg is missing: no trade.
    assert t is None


def test_spread_trade_profit_and_costs(tmp_path):
    _write_rolling(tmp_path)
    days = load_rolling_days(tmp_path)
    date, g = next(iter(days.items()))
    # Breakout at minute 40 with spot 22100 -> ATM 22100; re-label so the legs exist at 22100/22300 (width 200 > debit).
    g = g.copy()
    g["strike"] = g["strike"].map({22000.0: 22100.0, 22100.0: 22300.0})
    t = spread_trade(date, g, SpreadParams(or_minutes=30, width_steps=4, target_frac=0.5),
                     OptionCosts(slip_frac=0, slip_min=0))
    assert t is not None and t["side"] == "bull_call"
    assert t["debit"] == pytest.approx(110.0)  # 180 - 70 at entry
    assert t["reason"] == "time" and t["charges"] > 80  # four orders at ₹20 + GST
    assert t["net"] == pytest.approx(t["gross"] - t["charges"])
