from app.strategy import _reject_reason, _store
from app.state import state


def hist(prices):
    return [{"ltp": p, "ts": "2026-01-01T04:00:00+00:00", "volume": 1} for p in prices]


def cand(side, strat, entry=100.0, target=101.0):
    return {"candidate_id": "X1", "symbol": "ABC", "side": side, "entry": entry, "target": target,
            "strategy_version": strat, "confidence": 60.0, "rationale": "", "created_at": "t"}


def test_tiny_target_rejected():
    assert "min" in _reject_reason(cand("BUY", "ORB-v2", target=100.1), hist([100] * 30))


def test_counter_trend_mean_reversion_rejected():
    down = hist([120 - i for i in range(40)])
    assert "counter-trend" in _reject_reason(cand("BUY", "RSI-v2"), down)


def test_breakout_against_trend_rejected_and_aligned_boosted():
    up = hist([100 + i * 0.5 for i in range(40)])
    assert _reject_reason(cand("SELL", "ORB-v2"), up)
    c = cand("BUY", "EMA-v2")
    assert _store(c, up) and c["confidence"] == 65.0
    state.candidates.pop("X1", None)
