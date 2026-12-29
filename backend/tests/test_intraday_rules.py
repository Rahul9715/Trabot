"""Independent checks of the intraday indicators, sizing and entry limits, and of the option payoff maths."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app import options, strategy
from app.risk import calculate_unrealised_pnl, validate
from app.state import RuntimeState


@pytest.fixture
def desk(monkeypatch):
    """The intraday engine with its own state and a clock that the test moves."""
    s = RuntimeState()
    s.bot_enabled, s.kill_switch, s.strategy_enabled = True, False, True
    s.cfg_starting_capital, s.cfg_max_risk_per_trade = 50_000, 500
    monkeypatch.setattr(strategy, "state", s)
    monkeypatch.setattr(strategy, "_CLOCK", lambda: s.now)
    return s


# ── indicators ──────────────────────────────────────────────────────────────

def test_ema_by_hand():
    assert strategy._ema([1, 2], 3) is None
    assert strategy._ema([1, 2, 3, 5], 3) == pytest.approx(3.5)  # starts at the mean of 2, then moves half way to 5


def test_rsi_by_hand():
    assert strategy._rsi([10, 11, 12], 3) is None
    assert strategy._rsi([10, 12, 11, 13], 3) == pytest.approx(80)  # gains 4, losses 1
    assert strategy._rsi([10, 11, 12, 13], 3) == 100


def test_vwap_weighs_by_volume():
    assert strategy._vwap([{"ltp": 100, "volume": 1}, {"ltp": 110, "volume": 3}]) == pytest.approx(107.5)
    assert strategy._vwap([]) is None


# ── sizing ──────────────────────────────────────────────────────────────────

def test_size_uses_the_smaller_of_the_two_risk_limits(desk):
    assert strategy._auto_quantity(1000, 990) == 50  # Rs 500 a trade, which is also 1% of capital
    desk.position_size_pct = 0.5
    assert strategy._auto_quantity(1000, 1010) == 25  # the same distance counts for a short trade
    desk.cfg_max_risk_per_trade = 100
    assert strategy._auto_quantity(1000, 990) == 10


# ── opening range ───────────────────────────────────────────────────────────

def play(desk, after: list[float]):
    """One price a minute: 15 minutes between 995 and 1005, then the given prices."""
    start = datetime(2026, 12, 29, 9, 15, tzinfo=strategy.IST)
    for i, price in enumerate([995.0, 1005.0, 1000.0] * 5 + after):
        desk.now = start + timedelta(minutes=i)
        desk.tick("NSE_EQ|X", {"ltp": price, "received_at": desk.now.isoformat()})
        strategy.run_strategies()
    return list(desk.candidates.values())


def test_opening_range_waits_for_a_clear_break(desk):
    assert play(desk, [1005.0, 1007.0, 1008.0]) == []  # the trigger is 0.3% above 1005, at 1008.02


def test_opening_range_break_sets_the_stop_target_and_size(desk):
    c, = play(desk, [1006.0, 1010.0])
    assert (c["side"], c["entry"], c["status"]) == ("BUY", 1010.0, "PENDING")
    assert c["stop_loss"] == pytest.approx(1010 * 0.995, abs=0.01)
    assert c["target"] == pytest.approx(1010 + 2 * 1010 * 0.005, abs=0.01)
    assert c["quantity"] * (c["entry"] - c["stop_loss"]) <= 500


@pytest.mark.parametrize("field, value", [("kill_switch", True), ("bot_enabled", False), ("strategy_enabled", False)])
def test_no_signals_while_anything_is_off(desk, field, value):
    setattr(desk, field, value)
    assert play(desk, [1006.0, 1010.0]) == []


# ── the last check before a paper order ─────────────────────────────────────

def order(**changes):
    return SimpleNamespace(**{"symbol": "SBIN", "side": "BUY", "entry": 100.0, "stop_loss": 99.0, "target": 102.0,
                              "quantity": 100, "instrument_token": "K", **changes})


def check(signal, orders=(), pnl=0.0, ltp=100.0, age=0, **approval):
    now = datetime.now(timezone.utc)
    allowed = {"expires_at": (now + timedelta(hours=1)).isoformat(), "symbols": ["SBIN"], "max_trades": 2,
               "max_daily_loss": 500, "max_risk_per_trade": 100, **approval}
    tick = {"ltp": ltp, "received_at": (now - timedelta(seconds=age)).isoformat()}
    return validate(signal, allowed, {"K": tick}, list(orders), pnl)


def past(status):
    return {"status": status, "created_at": datetime.now(timezone.utc).isoformat()}


def test_an_order_inside_every_limit_returns_its_risk():
    assert check(order()) == 100
    assert check(order(side="SELL", stop_loss=101.0, target=98.0)) == 100


@pytest.mark.parametrize("signal, kwargs, message", [
    (order(quantity=101), {}, "exceeds approval limit"),
    (order(symbol="TCS"), {}, "not in approved universe"),
    (order(stop_loss=101.0), {}, "stop_loss < entry"),
    (order(side="SELL"), {}, "target < entry"),
    (order(instrument_token="other"), {}, "No live market quote"),
    (order(), {"pnl": -500.0}, "Daily loss limit"),
    (order(), {"orders": [past("CLOSED")] * 2}, "Daily trade count"),
    (order(), {"orders": [past("OPEN")] * 2}, "Maximum open positions"),
    (order(), {"ltp": 100.6}, "moved"),
    (order(), {"age": 30}, "stale"),
    (order(), {"expires_at": "2026-01-01T00:00:00Z"}, "expired"),
])
def test_each_limit_refuses_the_order(signal, kwargs, message):
    with pytest.raises(ValueError, match=message):
        check(signal, **kwargs)


def test_open_profit_counts_both_directions_and_ignores_closed_trades():
    held = {"status": "OPEN", "instrument_token": "K", "entry": 100, "actual_entry": 101, "quantity": 10}
    orders = [{**held, "side": "BUY"}, {**held, "side": "SELL", "quantity": 4}, {**held, "side": "BUY", "status": "CLOSED"}]
    assert calculate_unrealised_pnl(orders, {"K": {"ltp": 106}}) == pytest.approx(5 * 10 - 5 * 4)


# ── options ─────────────────────────────────────────────────────────────────

def test_option_prices_obey_put_call_parity_and_give_back_their_volatility():
    s, k, t, vol, r = 25_000, 25_200, 7 / 365, 0.13, 0.065
    call, put = (options.bs_price(s, k, t, vol, kind, r) for kind in ("CE", "PE"))
    assert call - put == pytest.approx(s - k * options.math.exp(-r * t), abs=1e-6)
    assert options.implied_vol(put, s, k, t, "PE", r) == pytest.approx(vol, abs=1e-4)


def test_a_spreads_best_and_worst_result_by_hand():
    legs = [{"kind": "CE", "strike": 25_000, "side": 1, "price": 150.0}, {"kind": "CE", "strike": 25_200, "side": -1, "price": 70.0}]
    m = options.metrics(legs, 25_000, 7 / 365, 0.13, 65)
    assert (m["max_loss"], m["max_profit"], m["unbounded_loss"]) == (80 * 65, 120 * 65, False)
    assert m["breakevens"] == [pytest.approx(25_080, abs=7)]
    assert m["net_premium"] == -80 * 65
