import pandas as pd
import pytest

from app.research.costs import (UPSTOX_DELIVERY_EQ, UPSTOX_INTRADAY_EQ, CostModel,
                                SlippageModel, order_charges)
from app.research.data import clean_bars
from app.research.metrics import summarize
from app.research.simulator import PortfolioRules, run_portfolio, simulate_exits
from app.research.walkforward import monthly_folds

NO_SLIP = SlippageModel(bps=0.0, min_ticks=0.0)


def test_intraday_round_trip_charges_match_hand_calculation():
    # ₹1,00,000 bought and sold flat: hand-computed from the published rates.
    buy = order_charges(UPSTOX_INTRADAY_EQ, "BUY", 500.0, 200)
    sell = order_charges(UPSTOX_INTRADAY_EQ, "SELL", 500.0, 200)
    assert buy.brokerage == pytest.approx(20.0)  # 0.1% of 1L = 100, capped at 20
    assert buy.stt == 0 and sell.stt == pytest.approx(25.0)
    assert buy.stamp == pytest.approx(3.0) and sell.stamp == 0
    assert buy.exchange == pytest.approx(3.07)
    assert buy.sebi == pytest.approx(0.10)
    expected_gst = 0.18 * (20 + 3.07 + 0.10 + 0.0001)
    assert buy.gst == pytest.approx(expected_gst, rel=1e-6)
    total = (buy + sell).total
    assert total == pytest.approx(82.68, abs=0.01)


def test_small_orders_pay_percentage_brokerage():
    c = order_charges(UPSTOX_INTRADAY_EQ, "BUY", 100.0, 50)  # ₹5,000 order
    assert c.brokerage == pytest.approx(5.0)


def test_delivery_charges_include_stt_both_sides_and_dp_on_sell():
    buy = order_charges(UPSTOX_DELIVERY_EQ, "BUY", 500.0, 40)
    sell = order_charges(UPSTOX_DELIVERY_EQ, "SELL", 500.0, 40)
    assert buy.stt == pytest.approx(20.0) and sell.stt == pytest.approx(20.0)
    assert sell.dp == 20.0 and buy.dp == 0.0


def test_delivery_cannot_be_shorted():
    with pytest.raises(ValueError):
        CostModel(UPSTOX_DELIVERY_EQ).round_trip("SELL", 100, 99, 10)


def test_slippage_is_charged_against_the_trader_on_both_sides():
    m = CostModel(slippage=SlippageModel(bps=10.0))
    long_ = m.round_trip("BUY", 1000.0, 1000.0, 10)
    short = m.round_trip("SELL", 1000.0, 1000.0, 10)
    assert long_["slippage"] == pytest.approx(20.0)  # 1 rupee/share each side
    assert short["slippage"] == pytest.approx(20.0)
    assert long_["net"] < -20.0 and short["net"] < -20.0


def test_breakeven_shrinks_with_order_size():
    m = CostModel(slippage=NO_SLIP)
    assert m.breakeven_move_pct(500, 40) > m.breakeven_move_pct(500, 200)


def _bars(rows):
    df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
    out, _ = clean_bars(df)
    return out


def _cand(signal_idx, side, stop, target, symbol="T"):
    return pd.DataFrame([{"symbol": symbol, "date": None, "signal_idx": signal_idx, "side": side,
                          "stop_dist": stop, "target_dist": target, "score": 1.0}])


def test_bar_touching_stop_and_target_counts_as_stop():
    df = _bars([
        ("2024-01-02 09:30", 100, 100, 100, 100, 10),
        ("2024-01-02 09:31", 100, 100.5, 99.5, 100, 10),  # entry bar
        ("2024-01-02 09:32", 100, 103, 97, 100, 10),  # touches both
    ])
    out = simulate_exits(df, _cand(0, 1, 2.0, 2.0))
    assert out.iloc[0]["reason"] == "stop" and out.iloc[0]["exit"] == pytest.approx(98.0)


def test_gap_through_stop_fills_at_open():
    df = _bars([
        ("2024-01-02 09:30", 100, 100, 100, 100, 10),
        ("2024-01-02 09:31", 100, 100.5, 99.5, 100, 10),
        ("2024-01-02 09:32", 95, 96, 94, 95, 10),
    ])
    out = simulate_exits(df, _cand(0, 1, 2.0, 2.0))
    assert out.iloc[0]["exit"] == pytest.approx(95.0)


def test_short_target_and_square_off():
    df = _bars([
        ("2024-01-02 09:30", 100, 100, 100, 100, 10),
        ("2024-01-02 09:31", 100, 100.2, 99.8, 100, 10),
        ("2024-01-02 09:32", 99.5, 99.6, 98.9, 99, 10),
    ])
    out = simulate_exits(df, _cand(0, -1, 2.0, 1.0))
    assert out.iloc[0]["reason"] == "target" and out.iloc[0]["exit"] == pytest.approx(99.0)

    df2 = _bars([
        ("2024-01-02 15:10", 100, 100, 100, 100, 10),
        ("2024-01-02 15:11", 100, 100.1, 99.9, 100, 10),
        ("2024-01-02 15:15", 100.4, 100.5, 100.3, 100.4, 10),
    ])
    out2 = simulate_exits(df2, _cand(0, 1, 5.0, 5.0), last_entry_minute=360)
    assert out2.iloc[0]["reason"] == "square_off" and out2.iloc[0]["exit"] == pytest.approx(100.4)


def _outcome(entry_time, exit_time, entry=100.0, exit=101.0, stop=0.5, target=1.0, date="2024-01-02"):
    return {"symbol": "T", "date": pd.Timestamp(date), "side": 1,
            "entry_time": pd.Timestamp(entry_time), "exit_time": pd.Timestamp(exit_time),
            "entry": entry, "exit": exit, "stop_dist": stop, "target_dist": target,
            "score": 1.0, "reason": "target"}


def test_portfolio_one_position_at_a_time_and_daily_cap():
    o = pd.DataFrame([
        _outcome("2024-01-02 09:30", "2024-01-02 10:00"),
        _outcome("2024-01-02 09:45", "2024-01-02 09:50"),  # overlaps first: skipped
        _outcome("2024-01-02 10:05", "2024-01-02 10:10"),
        _outcome("2024-01-02 10:15", "2024-01-02 10:20"),  # over the 2/day cap
    ])
    rules = PortfolioRules(max_open=1, max_trades_per_day=2, risk_per_trade=100, cost_gate_mult=0)
    t = run_portfolio(o, rules, CostModel())
    assert len(t) == 2
    assert t["qty"].iloc[0] == 200  # 100 risk / 0.5 stop
    assert (t["net"] < t["gross"]).all()


def test_daily_loss_cap_blocks_new_entries_after_realised_losses():
    o = pd.DataFrame([
        _outcome("2024-01-02 09:30", "2024-01-02 09:40", exit=98.0),
        _outcome("2024-01-02 10:00", "2024-01-02 10:10"),
    ])
    rules = PortfolioRules(max_daily_loss=300, risk_per_trade=100, cost_gate_mult=0)
    t = run_portfolio(o, rules, CostModel())
    assert len(t) == 1


def test_cost_gate_skips_targets_too_small_to_beat_costs():
    o = pd.DataFrame([_outcome("2024-01-02 09:30", "2024-01-02 09:40", stop=0.5, target=0.05)])
    t = run_portfolio(o, PortfolioRules(cost_gate_mult=2.0), CostModel())
    assert t.empty


def test_exposure_is_capped_by_capital_and_leverage():
    o = pd.DataFrame([_outcome("2024-01-02 09:30", "2024-01-02 09:40", stop=0.01, target=5.0)])
    t = run_portfolio(o, PortfolioRules(capital=20_000, leverage=5, cost_gate_mult=0), CostModel())
    assert t["order_value"].iloc[0] <= 100_000


def test_metrics_report_drawdown_on_net():
    trades = pd.DataFrame({"date": pd.to_datetime(["2024-01-02"] * 3), "net": [100.0, -300.0, 50.0],
                           "gross": [150.0, -250.0, 100.0], "charges": [40.0] * 3,
                           "slippage": [10.0] * 3, "order_value": [50_000.0] * 3})
    s = summarize(trades, 20_000)
    assert s["net_total"] == pytest.approx(-150.0)
    assert s["max_drawdown"] == pytest.approx(-300.0)
    assert s["win_rate"] == pytest.approx(2 / 3)


def test_monthly_folds_never_overlap_train_and_test():
    dates = pd.Series(pd.date_range("2023-08-01", "2023-12-31", freq="B"))
    folds = monthly_folds(dates, train_months=2)
    assert len(folds) == 3
    for f in folds:
        assert f.train_start < f.train_end < f.test_end


def test_clean_bars_drops_out_of_session_and_malformed_rows():
    df = _bars([
        ("2024-01-02 09:14", 100, 101, 99, 100, 10),  # pre-open
        ("2024-01-02 09:15", 100, 99, 101, 100, 10),  # high < low: malformed
        ("2024-01-02 09:16", 100, 101, 99, 100, 10),
    ])
    assert len(df) == 1 and df["minute"].iloc[0] == 1
