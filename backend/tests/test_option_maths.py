"""Independent checks of the option payoff maths, by hand."""
import pytest

from app import options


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
