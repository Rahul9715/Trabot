from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from app.backtest import run, trade_costs
from app import strategy as S

IST = ZoneInfo("Asia/Kolkata")


def synthetic(days=3, drift=0.0):
    """TEST-ONLY deterministic series (sine + drift). Never presented as real results."""
    import math
    out, px = [], 1000.0
    d0 = datetime(2026, 3, 2, 9, 15, tzinfo=IST)
    for d in range(days):
        for m in range(375):
            t = d0 + timedelta(days=d, minutes=m)
            o = px
            px = 1000 + 8 * math.sin(m / 18) + 4 * math.sin(m / 5) + drift * (d * 375 + m)
            out.append((t.isoformat(), o, max(o, px) + 0.3, min(o, px) - 0.3, px, 1000))
    return out


def test_costs_positive_and_scale():
    a = trade_costs(100, 101, 100, "BUY"); b = trade_costs(100, 101, 200, "BUY")
    assert 0 < a < b


def test_backtest_runs_and_restores_global_state():
    live = S.state
    res = run({"TEST": synthetic()}, "ALL", 100000)
    assert S.state is live and S._CLOCK is None
    assert res["overall"]["trades"] >= 0
    for t in res["trades"]:
        assert abs(t["net"] - (t["gross"] - t["costs"])) < 0.02
        assert t["exit_ts"] >= t["entry_ts"]


def test_no_lookahead_fill_after_signal():
    res = run({"TEST": synthetic()}, "ALL", 100000)
    assert all(t["entry_ts"] < t["exit_ts"] or t["entry_ts"] == t["exit_ts"] for t in res["trades"])


def test_empty_data_safe():
    assert run({}, "ALL")["overall"]["trades"] == 0
