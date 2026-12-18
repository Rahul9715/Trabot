from app.options import analyze, bs_price, implied_vol, view_from_prices, metrics, _leg


def make_chain(spot=24000, step=50, iv=0.15, dte=7):
    T = dte / 365
    rows = []
    for i in range(-20, 21):
        k = spot + i * step
        ce, pe = bs_price(spot, k, T, iv, "CE"), bs_price(spot, k, T, iv, "PE")
        q = lambda p: {"ltp": round(max(p, 0.05), 2), "bid": round(max(p, 0.05) * 0.995, 2),
                       "ask": round(max(p, 0.05) * 1.005, 2), "oi": 50000, "volume": 1000}
        rows.append({"strike": float(k), "ce": q(ce), "pe": q(pe)})
    return rows


def test_iv_roundtrip():
    p = bs_price(24000, 24100, 7 / 365, 0.18, "CE")
    assert abs(implied_vol(p, 24000, 24100, 7 / 365, "CE") - 0.18) < 1e-3


def test_put_call_parity_sane():
    c, p = bs_price(100, 100, 1, 0.2, "CE", 0), bs_price(100, 100, 1, 0.2, "PE", 0)
    assert abs(c - p) < 1e-6


def test_bull_call_spread_defined_risk():
    chain = make_chain()
    res = analyze(chain, 24000, 7, 25, view="bullish", conviction=1.0, max_risk=100000, min_pop=0.0)
    assert res["ok"]
    for r in res["results"]:
        assert r["max_loss"] > 0 and not r["unbounded_loss"]
        assert r["ev"] > 0


def test_risk_budget_enforced():
    chain = make_chain()
    res = analyze(chain, 24000, 7, 25, view="neutral", max_risk=1, min_pop=0.0)
    assert res["results"] == []


def test_iron_condor_max_loss_is_width_minus_credit():
    chain = make_chain()
    rows = {r["strike"]: r for r in chain}
    legs = [_leg(rows[24100.0], "CE", -1), _leg(rows[24200.0], "CE", 1),
            _leg(rows[23900.0], "PE", -1), _leg(rows[23800.0], "PE", 1)]
    m = metrics(legs, 24000, 7 / 365, 0.15, 25)
    credit = -sum(l["side"] * l["price"] for l in legs)
    assert abs(m["max_loss"] - (100 - credit) * 25) < 1.0
    assert not m["unbounded_loss"]


def test_view_detection():
    up = [100 + i * 0.5 for i in range(40)]
    assert view_from_prices(up)["view"] == "bullish"
    assert view_from_prices([100.0] * 40)["view"] == "neutral"
    assert view_from_prices([1.0] * 5)["conviction"] == 0.0


def test_no_chain_fails_closed():
    assert analyze([], 24000, 7, 25)["ok"] is False
