"""Independent checks of the stock desk's costs, sizing, rules and backtest, with expected values worked out by hand.

The last test runs the paper desk and the backtest over the same made-up prices and compares every trade.
"""
import random
from datetime import date, timedelta

import pytest

from app import audit
from app.stocks import backtest
from app.stocks.costs import order_charges, round_trip
from app.stocks.data import Quote
from app.stocks.engine import Desk
from app.stocks.markets import INDIA, US
from app.stocks.settings import DeskSettings, MarketSettings
from app.stocks.sizing import size_position
from app.stocks.store import Store
from app.stocks.strategies import (STRATEGIES, Bar, atr, day_exit, find_entry, market_healthy, should_exit, sma,
                                   trailing_stop)
from tests.test_stocks_desk import at

MOMENTUM, BREAKOUT = STRATEGIES["MOMENTUM"], STRATEGIES["BREAKOUT"]


def sessions(last: date, n: int) -> list[date]:
    out, d = [], last
    while len(out) < n:
        if d.weekday() < 5 and (d < INDIA.covered_from or INDIA.is_session(d)):
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def rising(n=260, start=100.0, step=0.5, last=date(2027, 1, 4), volume=1e6) -> list[Bar]:
    """Closes rise by alternating amounts, so volatility isn't zero. Each bar opens at the previous close."""
    out, price = [], start
    for i, day in enumerate(sessions(last, n)):
        before = price
        price += step + (0.4 if i % 2 else -0.4)
        out.append(Bar(day, before, max(before, price) + 0.5, min(before, price) - 0.5, price, volume))
    return out


# ── charges ─────────────────────────────────────────────────────────────────

def test_india_delivery_charges_by_hand():
    # Rs 50,000 bought: 20 + 1.535 exchange + 0.05 SEBI, 18% GST on those, 50 STT, 7.50 stamp
    assert order_charges("IN", "BUY", 500, 100) == pytest.approx(21.585 * 1.18 + 57.5, abs=0.01)
    # Sold: Rs 20 depository fee instead of stamp duty
    assert order_charges("IN", "SELL", 500, 100) == pytest.approx(41.585 * 1.18 + 50, abs=0.01)


def test_us_charges_by_hand():
    # $10,000 sold in 1,000 shares: 10 brokerage, 0.50 IFSCA, 18% GST, 0.01 CAT, 0.21 SEC, 0.20 TAF
    assert order_charges("US", "SELL", 10, 1000) == pytest.approx(10.5 * 1.18 + 0.01 + 0.21 + 0.20, abs=0.01)
    assert order_charges("US", "BUY", 10, 1000) == pytest.approx(10.5 * 1.18 + 0.01, abs=0.01)
    # The TAF stops at $9.79 an order
    more, less = order_charges("US", "SELL", 1, 200_000), order_charges("US", "BUY", 1, 200_000)
    assert more - less == pytest.approx(9.79 + 200_000 * 0.0000206, abs=0.02)


@pytest.mark.parametrize("args", [("IN", "HOLD", 100, 1), ("IN", "BUY", 0, 1), ("US", "SELL", 100, 0), ("IN", "BUY", 100, -1)])
def test_impossible_orders_have_no_price(args):
    with pytest.raises(ValueError):
        order_charges(*args)


def test_a_round_trip_counts_both_orders_and_slippage_twice():
    both = order_charges("IN", "BUY", 500, 100) + order_charges("IN", "SELL", 500, 100)
    assert round_trip("IN", 500, 100, 5) == pytest.approx(both + 50)


def test_small_trades_cost_a_larger_share():
    share = [round_trip("IN", 100, value / 100, 5) / value for value in (5_000, 12_500, 25_000, 50_000)]
    assert share == sorted(share, reverse=True)
    assert 0.008 < share[1] < 0.010 and share[3] < 0.006


# ── sizing ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("risk, cash, cap, expected", [
    (500, 1e6, 1e6, 100),      # Rs 5 at risk a share
    (1e6, 1e6, 12_500, 125),   # position cap
    (1e6, 10_000, 1e6, 99),    # cash: 100 shares would leave nothing for charges
])
def test_the_tightest_limit_sets_the_size(risk, cash, cap, expected):
    size = size_position(INDIA, 100, 5, risk, cash, cap, 0.5, 5)
    assert size.reason is None and size.qty == expected


@pytest.mark.parametrize("price, stop", [(0, 5), (100, 0), (100, -1), (100, 100), (100, 150)])
def test_an_impossible_stop_is_refused(price, stop):
    size = size_position(INDIA, price, stop, 500, 25_000, 12_500, 0.25, 5)
    assert size.qty == 0 and "Invalid" in size.reason


def test_no_size_ever_breaks_a_limit():
    rng, filled = random.Random(7), 0
    for _ in range(3000):
        market = rng.choice((INDIA, US))
        price = rng.uniform(5, 5000)
        stop, risk = price * rng.uniform(0.01, 0.3), rng.uniform(10, 3000)
        cash, cap, limit = rng.uniform(100, 60_000), rng.uniform(100, 60_000), rng.uniform(0.05, 0.5)
        size = size_position(market, price, stop, risk, cash, cap, limit, 5)
        if size.reason:
            assert size.qty == 0
            continue
        filled += 1
        assert size.qty * stop <= risk + 1e-6 and size.qty * price <= cap + 1e-6
        assert size.qty * price + order_charges(market.code, "BUY", price, size.qty) <= cash + 1e-6
        assert size.cost <= limit * size.risk and market.round_quantity(size.qty) == size.qty
    assert filled > 500


def test_default_india_settings_refuse_calm_stocks():
    """With Rs 12,500 a position, a stop closer than about 3.5% can't pay for its costs."""
    cfg = DeskSettings()
    def reason(stop_pct):
        return size_position(INDIA, 100, stop_pct, cfg.IN.risk_per_trade, 25_000, 12_500,
                             cfg.max_cost_to_risk, cfg.slippage_bps).reason
    assert "at risk" in reason(3.0) and reason(3.9) is None


# ── rules ───────────────────────────────────────────────────────────────────

def test_average_true_range_counts_gaps():
    d = date(2027, 1, 1)
    bars = [Bar(d, 10, 11, 9, 10, 1)] + [Bar(d, 20, 21, 19, 20, 1)] + [Bar(d, 20, 21, 19, 20, 1)] * 13
    assert atr(bars) == pytest.approx((11 + 13 * 2) / 14)  # the gap from 10 to 21 is 11


def test_an_entry_uses_only_the_bars_it_needs():
    bars = rising(400)
    assert len(bars) > MOMENTUM.warmup
    for s in (MOMENTUM, BREAKOUT):
        assert find_entry(bars[-s.warmup:], s) == find_entry(bars, s)
        assert find_entry(bars[-s.warmup + 1:], s) is None


def test_momentum_levels_and_score():
    bars = rising()
    e, vol = find_entry(bars, MOMENTUM), atr(bars)
    assert e.signal_day == bars[-1].day and e.close == bars[-1].close
    assert e.stop_distance == pytest.approx(3.5 * vol) and e.limit == pytest.approx(e.close + 0.5 * vol)
    # A stronger, smoother rise ranks higher.
    assert find_entry(rising(step=0.8), MOMENTUM).score > e.score


def test_momentum_leaves_out_the_latest_week():
    bars = rising()
    fell_then_jumped = [b._replace(open=80, high=81, low=79, close=80) for b in bars[-6:]]
    fell_then_jumped[-1] = bars[-1]
    assert find_entry(bars, MOMENTUM) and find_entry([*bars[:-6], *fell_then_jumped], MOMENTUM) is None


def test_breakout_needs_a_close_above_the_high_and_enough_volume():
    bars = rising(step=0.05)
    base = max(b.high for b in bars[-56:-1])

    def last(close, volume):
        return find_entry([*bars[:-1], bars[-1]._replace(close=close, high=close + 0.1, volume=volume)], BREAKOUT)
    assert last(base, 2e6) is None                # equal isn't above
    assert last(base + 0.01, 1.29e6) is None
    assert last(base + 0.01, 1.3e6).strategy == "BREAKOUT"


def test_momentum_exits_only_below_its_100_day_average():
    bars = rising()
    mean = sma(bars, 100)
    below = [*bars[:-1], bars[-1]._replace(close=mean * 0.98)]
    assert should_exit(bars, MOMENTUM) is None and "100-day" in should_exit(below, MOMENTUM)
    assert should_exit(below, BREAKOUT) is None and should_exit(below[-99:], MOMENTUM) is None


def test_trailing_stop_keeps_its_percentage_below_the_highest_price():
    bars = rising()
    top = bars[-1].high
    assert trailing_stop(bars, MOMENTUM, 0.95 * top / 2, top / 2) == (pytest.approx(0.95 * top), top)
    assert trailing_stop(bars, MOMENTUM, 2 * top * 0.95, 2 * top) == (2 * top * 0.95, 2 * top)  # no new high


def test_a_day_that_touches_the_stop_and_the_target_counts_as_the_stop():
    b = Bar(date(2027, 1, 1), 100, 120, 90, 110, 1)
    assert day_exit(b, 95, 115, True) == (95, "Stop") and day_exit(b, 85, 115, False) == (115, "Target")
    assert day_exit(b, 105, 200, False) == (100, "Stop") and day_exit(b, 80, 99, False) == (100, "Target")
    assert day_exit(b, 80, None, False) is None


def test_new_trades_need_half_the_list_in_an_uptrend():
    up, down = rising(), rising(start=400, step=-0.5)
    assert market_healthy([up, down]) == (True, 0.5)
    assert market_healthy([up, down, down])[0] is False
    assert market_healthy([up[-50:]]) == (False, 0.0)  # no history is not a healthy market


# ── backtest ────────────────────────────────────────────────────────────────

def run(bars, capital=25_000, risk=500, positions=1, **kwargs):
    data = bars if isinstance(bars, dict) else {"AAA": bars}
    return backtest.run("IN", data, MOMENTUM, capital, risk, positions, max_cost_to_risk=0.5, **kwargs)


def test_entry_is_at_the_next_open_with_slippage_and_charges():
    bars = rising(230, step=1.0)
    t = run(bars)["trades_list"][0]
    i = next(n for n, b in enumerate(bars) if b.day.isoformat() == t["opened"])
    assert find_entry(bars[:i], MOMENTUM) and find_entry(bars[:i - 1], MOMENTUM) is None
    entry, exit_ = bars[i].open * 1.0005, bars[-1].close * 0.9995
    charges = order_charges("IN", "BUY", entry, t["qty"]) + order_charges("IN", "SELL", exit_, t["qty"])
    assert t["entry"] == pytest.approx(entry, abs=1e-3) and t["reason"] == "End of test"
    assert t["net"] == pytest.approx((exit_ - entry) * t["qty"] - charges, abs=0.02)


def test_an_open_far_above_the_signal_is_skipped():
    bars = rising(MOMENTUM.warmup + 1, step=1.0)
    gap = bars[-1]._replace(open=bars[-2].close + 50, high=bars[-2].close + 51, close=bars[-2].close + 50)
    res = run([*bars[:-1], gap])
    assert res["trades"] == 0 and res["blocked"] == {"opened above limit": 1}


def held_then(change):
    """A position bought on the second-last bar, with the last bar changed."""
    bars = rising(MOMENTUM.warmup + 2, step=1.0)
    size = find_entry(bars[:-2], MOMENTUM).stop_distance
    entry = bars[-2].open * 1.0005
    return run([*bars[:-1], change(bars[-1], entry - size)])["trades_list"][0]


def test_a_stop_fills_at_the_stop_or_at_a_worse_open():
    inside = held_then(lambda b, stop: b._replace(low=stop - 3))
    gapped = held_then(lambda b, stop: b._replace(open=stop - 2, high=b.high, low=stop - 3))
    assert inside["reason"] == gapped["reason"] == "Stop"
    assert inside["exit"] - gapped["exit"] >= 2 * 0.9995 - 1e-3  # the open was at least 2 below the stop


def test_a_stop_on_the_day_of_entry_counts():
    bars = rising(MOMENTUM.warmup + 1, step=1.0)
    t = run([*bars[:-1], bars[-1]._replace(low=bars[-1].open - 40)])["trades_list"][0]
    assert t["opened"] == t["closed"] and t["reason"] == "Stop" and t["net"] < 0


def test_no_decision_depends_on_later_prices():
    data = wavy()
    full = run(data, positions=2)["trades_list"]
    assert len(full) > 5
    days = [b.day for b in data["S0"]]
    for cut in days[260::25]:
        part = run({s: [b for b in bars if b.day <= cut] for s, bars in data.items()}, positions=2)["trades_list"]
        done = [t for t in part if t["reason"] != "End of test"]
        assert done == [t for t in full if t["closed"] <= cut.isoformat() and t["reason"] != "End of test"]


def wavy(last=date(2027, 10, 28), n=420) -> dict[str, list[Bar]]:
    """Five made-up stocks that trend, fall back and recover at different times."""
    out = {}
    for k in range(5):
        rng, price, bars = random.Random(100 + k), 200.0 + 40 * k, []
        for i, day in enumerate(sessions(last, n)):
            drift = 0.004 if (i + 23 * k) % 120 < 85 else -0.007
            open_ = price * (1 + rng.gauss(0, 0.002))
            price = open_ * (1 + drift + rng.gauss(0, 0.009))
            bars.append(Bar(day, open_, max(open_, price) * (1 + rng.random() * 0.006),
                            min(open_, price) * (1 - rng.random() * 0.006), price, 1e6))
        out[f"S{k}"] = bars
    return out


# ── the desk trades what was tested ─────────────────────────────────────────

class Replay:
    """Serves history up to the clock's day, and quotes set by the test."""

    def __init__(self, bars, clock):
        self.history, self.clock, self.now = bars, clock, {}

    def configured(self):
        return None

    def daily_bars(self, symbols, start, end):
        return {s: [b for b in self.history[s] if start <= b.day <= end] for s in symbols}

    def quotes(self, symbols):
        return {s: Quote(self.now[s], self.clock(), "test") for s in symbols if s in self.now}


def test_the_paper_desk_makes_the_same_trades_as_the_backtest(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "DB_PATH", tmp_path / "audit.db")
    data = wavy()
    clock = [at("2027-01-04T17:00:00+05:30")]
    feed = Replay(data, lambda: clock[0])
    desk = Desk(Store(tmp_path / "stocks.db"), {"IN": feed}, None, clock=lambda: clock[0])
    limits = {"symbols": list(data), "capital": 50_000, "risk_per_trade": 1000, "max_positions": 2,
              "max_entries_per_day": 2, "daily_loss_limit": 10_000, "strategy": "MOMENTUM"}
    if "universe" in MarketSettings.model_fields:  # pull request 10 adds a choice between this list and all stocks
        limits["universe"] = "LIST"
    desk.update_settings({"mode": "AUTO", "max_cost_to_risk": 0.5, "max_drawdown": 1e6, "IN": limits, "US": {"capital": 1e7}})
    desk.switch(True)
    first = date(2027, 1, 5)
    for day in (b.day for b in data["S0"] if b.day >= first):
        today = {s: next(b for b in bars if b.day == day) for s, bars in data.items()}
        feed.now = {s: b.open for s, b in today.items()}
        clock[0] = at(f"{day}T09:21:00+05:30")
        desk.cycle("IN")
        # Later, a stock that touches its stop or target trades there. The others reach their high.
        held = {p["symbol"]: p for p in desk.store.all("SELECT * FROM positions")}
        feed.now = {s: held[s]["stop"] if s in held and b.low <= held[s]["stop"]
                    else held[s]["target"] if s in held and b.high >= held[s]["target"] else b.high for s, b in today.items()}
        clock[0] = at(f"{day}T15:00:00+05:30")
        desk.cycle("IN")
        clock[0] = at(f"{day}T16:05:00+05:30")
        desk.cycle("IN")
    assert desk.halted is None and not desk.store.all("SELECT * FROM alerts WHERE level='ERROR'")

    def key(t):
        return t["symbol"], t["opened"], t["closed"], t["reason"].split()[0]
    paper = [{**t, "opened": INDIA.local_date(at(t["opened_at"])).isoformat()} for t in
             desk.store.all("SELECT * FROM trades ORDER BY id")]
    sold = {(o["symbol"], n): o["session_day"] for n, o in enumerate(
        desk.store.all("SELECT * FROM orders WHERE side='SELL' ORDER BY rowid"))}
    paper = [{**t, "closed": sold[(t["symbol"], n)]} for n, t in enumerate(paper)]
    # The first signal is on 4 January, so the backtest starts there with the same empty account.
    tested = [t for t in run(data, 50_000, 1000, 2, start=date(2027, 1, 4))["trades_list"] if t["reason"] != "End of test"]
    assert len(tested) >= 5 and {"Stop", "Closed"} <= {t["reason"].split()[0] for t in tested}
    assert [key(t) for t in paper] == [key(t) for t in tested]
    for a, b in zip(paper, tested):
        assert a["entry"] == pytest.approx(b["entry"], rel=1e-4) and a["exit"] == pytest.approx(b["exit"], rel=1e-4)
        assert a["qty"] == pytest.approx(b["qty"], rel=0.03, abs=1)  # the desk also caps size at the approved quantity
