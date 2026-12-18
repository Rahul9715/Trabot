"""
Strategy engine — 4 NSE intraday strategies running on live tick data.
Generates trade candidates automatically; each still requires human approval
(semi-autonomous mode) or passes risk validation (full-autonomy mode).

Strategies:
  ORB      — Opening Range Breakout (first N minutes high/low)
  VWAP     — VWAP Mean Reversion (price deviation from intraday VWAP)
  RSI      — RSI crossover at oversold/overbought levels
  MOMENTUM — EMA crossover (fast vs slow, golden/death cross)
"""
import uuid
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from .state import state

IST = ZoneInfo("Asia/Kolkata")
_MARKET_OPEN_H, _MARKET_OPEN_M = 9, 15
_NO_NEW_TRADES_H, _NO_NEW_TRADES_M = 15, 0   # no signals after 15:00 IST


# ── Indicators ──────────────────────────────────────────────────────────────

def _ema(prices: list[float], period: int) -> float | None:
    if len(prices) < period:
        return None
    k = 2.0 / (period + 1)
    ema = sum(prices[:period]) / period
    for p in prices[period:]:
        ema = p * k + ema * (1 - k)
    return ema

def _rsi(prices: list[float], period: int = 14) -> float | None:
    if len(prices) < period + 1:
        return None
    changes = [prices[i] - prices[i - 1] for i in range(1, len(prices))]
    gains = [max(0.0, c) for c in changes[-period:]]
    losses = [abs(min(0.0, c)) for c in changes[-period:]]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0
    return round(100 - 100 / (1 + avg_gain / avg_loss), 2)

def _vwap(history: list[dict]) -> float | None:
    total_pv = sum(h["ltp"] * max(1, h.get("volume", 1)) for h in history)
    total_v = sum(max(1, h.get("volume", 1)) for h in history)
    return total_pv / total_v if total_v > 0 else None


# ── Helpers ──────────────────────────────────────────────────────────────────

_CLOCK = None   # backtests inject a callable returning the simulated IST time

def _ist_now() -> datetime:
    return _CLOCK() if _CLOCK else datetime.now(IST)

def _in_market_hours() -> bool:
    n = _ist_now()
    after_open = (n.hour, n.minute) >= (_MARKET_OPEN_H, _MARKET_OPEN_M)
    before_close = (n.hour, n.minute) < (_NO_NEW_TRADES_H, _NO_NEW_TRADES_M)
    return after_open and before_close

def _has_pending(symbol: str) -> bool:
    return any(c["symbol"] == symbol and c["status"] == "PENDING"
               for c in state.candidates.values())

def _recent_exists(symbol: str, strategy_prefix: str, minutes: int = 10) -> bool:
    cutoff = _ist_now().astimezone(timezone.utc) - timedelta(minutes=minutes)
    for c in state.candidates.values():
        if c["symbol"] != symbol:
            continue
        if not c.get("strategy_version", "").startswith(strategy_prefix):
            continue
        try:
            if datetime.fromisoformat(c["created_at"]) > cutoff:
                return True
        except Exception:
            pass
    return False

def _auto_quantity(entry: float, stop_loss: float) -> int:
    risk_per_share = abs(entry - stop_loss)
    if risk_per_share <= 0:
        return 1
    max_risk = state.cfg_max_risk_per_trade
    pct_risk = state.cfg_starting_capital * state.position_size_pct / 100
    allowed = min(max_risk, pct_risk)
    qty = max(1, int(allowed / risk_per_share))
    return min(qty, 500)  # hard cap at 500 shares

def _candidate(symbol, instrument_key, side, entry, stop_loss, target, confidence, rationale, strategy):
    qty = _auto_quantity(entry, stop_loss)
    rr = abs(target - entry) / abs(entry - stop_loss) if abs(entry - stop_loss) > 0 else 0
    cid = f"{strategy[:3].upper()}-{symbol[:6].upper()}-{uuid.uuid4().hex[:8].upper()}"
    return {
        "candidate_id": cid,
        "symbol": symbol,
        "instrument_token": instrument_key,
        "side": side,
        "entry": round(entry, 2),
        "stop_loss": round(stop_loss, 2),
        "target": round(target, 2),
        "quantity": qty,
        "confidence": round(min(95, max(40, confidence)), 1),
        "rationale": rationale,
        "target_rationale": f"R:R = {rr:.1f}:1 | Target {target:.2f}",
        "stop_loss_rationale": f"Stop {abs(entry-stop_loss)/entry*100:.2f}% from entry | ₹{abs(entry-stop_loss)*qty:.0f} risk",
        "strategy_version": strategy,
        "review_1": {"reviewer": "strategy-engine", "verdict": "auto-generated", "note": f"Confidence: {confidence:.0f}%"},
        "review_2": {},
        "evidence": {"strategy": strategy, "entry_price": entry, "ltp_at_signal": entry},
        "status": "PENDING",
        "created_at": _ist_now().astimezone(timezone.utc).isoformat(),
    }



# ── Quality filters (fewer, better signals) ──────────────────────────────────
MIN_TARGET_PCT = 0.25        # target must clear ~costs+slippage; smaller moves are noise
STRONG_TREND_PCT = 0.15      # |EMA9-EMA21| spread above which mean-reversion fights the trend

def _trend_spread_pct(history: list[dict]) -> float | None:
    prices = [h["ltp"] for h in history]
    f, s_ = _ema(prices, 9), _ema(prices, 21)
    if f is None or s_ is None or s_ == 0:
        return None
    return (f - s_) / s_ * 100

def _reject_reason(c: dict, history: list[dict]) -> str | None:
    entry, target = c["entry"], c["target"]
    if entry > 0 and abs(target - entry) / entry * 100 < MIN_TARGET_PCT:
        return f"target {abs(target-entry)/entry*100:.2f}% < {MIN_TARGET_PCT}% min (costs/slippage)"
    strat = c["strategy_version"]
    spread = _trend_spread_pct(history)
    if spread is not None and strat.startswith(("VWAP", "RSI")):
        # mean-reversion: do not buy a falling knife / short a rocket in a strong trend
        if c["side"] == "BUY" and spread < -STRONG_TREND_PCT:
            return f"counter-trend BUY in strong downtrend (EMA spread {spread:.2f}%)"
        if c["side"] == "SELL" and spread > STRONG_TREND_PCT:
            return f"counter-trend SELL in strong uptrend (EMA spread {spread:.2f}%)"
    if spread is not None and strat.startswith(("ORB", "EMA")):
        # momentum/breakout: require trend agreement to cut false breakouts
        if c["side"] == "BUY" and spread < 0:
            return f"breakout BUY against EMA trend ({spread:.2f}%)"
        if c["side"] == "SELL" and spread > 0:
            return f"breakout SELL against EMA trend ({spread:.2f}%)"
    return None

def _store(c: dict, history: list[dict]) -> bool:
    why = _reject_reason(c, history)
    if why:
        state.filtered_signals = (getattr(state, "filtered_signals", []) + [
            {"at": c["created_at"], "symbol": c["symbol"], "strategy": c["strategy_version"],
             "side": c["side"], "reason": why}])[-50:]
        return False
    spread = _trend_spread_pct(history)
    if spread is not None:
        aligned = (c["side"] == "BUY" and spread > 0) or (c["side"] == "SELL" and spread < 0)
        if aligned:
            c["confidence"] = round(min(95, c["confidence"] + 5), 1)
            c["rationale"] += f" Trend filter: EMA9/21 spread {spread:+.2f}% agrees (+5 confidence)."
    state.candidates[c["candidate_id"]] = c
    return True

# ── Strategy runners ─────────────────────────────────────────────────────────

def _run_orb(instrument_key: str, symbol: str, ltp: float, history: list[dict]):
    if _has_pending(symbol) or _recent_exists(symbol, "ORB"):
        return
    n = _ist_now()
    market_open = n.replace(hour=_MARKET_OPEN_H, minute=_MARKET_OPEN_M, second=0, microsecond=0)
    orb_end = market_open + timedelta(minutes=state.orb_minutes)
    if n < orb_end:
        return  # still forming the opening range

    orb_prices = [
        h["ltp"] for h in history
        if datetime.fromisoformat(h["ts"]).astimezone(IST) >= market_open
        and datetime.fromisoformat(h["ts"]).astimezone(IST) < orb_end
    ]
    if len(orb_prices) < 5:
        return

    orb_high, orb_low = max(orb_prices), min(orb_prices)
    orb_range = orb_high - orb_low
    if orb_range / orb_high < 0.001:  # range too tight, skip
        return

    bp = state.orb_breakout_pct / 100
    sp = state.orb_stop_pct / 100
    rr = state.risk_reward_ratio

    if ltp > orb_high * (1 + bp):
        entry = ltp
        sl = max(orb_low, entry * (1 - sp))
        risk = entry - sl
        if risk <= 0:
            return
        target = entry + risk * rr
        conf = 60 + min(25, orb_range / ltp * 100 * 10)
        c = _candidate(symbol, instrument_key, "BUY", entry, sl, target, conf,
            f"ORB BUY breakout: price ₹{ltp:.2f} cleared ORB high ₹{orb_high:.2f} "
            f"(+{bp*100:.2f}% threshold). Opening range {orb_low:.2f}–{orb_high:.2f} "
            f"({orb_range:.2f} pts, {orb_range/orb_high*100:.2f}%). "
            f"Momentum driven by range expansion above resistance. "
            f"Stop below ORB low at ₹{sl:.2f}. Target ₹{target:.2f} ({rr}:1 R:R). "
            f"First {state.orb_minutes}min range break strategy.",
            "ORB-v2")
        _store(c, history)

    elif ltp < orb_low * (1 - bp):
        entry = ltp
        sl = min(orb_high, entry * (1 + sp))
        risk = sl - entry
        if risk <= 0:
            return
        target = entry - risk * rr
        if target <= 0:
            return
        conf = 60 + min(25, orb_range / ltp * 100 * 10)
        c = _candidate(symbol, instrument_key, "SELL", entry, sl, target, conf,
            f"ORB SELL breakdown: price ₹{ltp:.2f} broke below ORB low ₹{orb_low:.2f} "
            f"(-{bp*100:.2f}% threshold). Opening range {orb_low:.2f}–{orb_high:.2f}. "
            f"Bearish breakdown below morning support. "
            f"Stop above ORB high at ₹{sl:.2f}. Target ₹{target:.2f} ({rr}:1 R:R). "
            f"First {state.orb_minutes}min range break strategy.",
            "ORB-v2")
        _store(c, history)


def _run_vwap(instrument_key: str, symbol: str, ltp: float, history: list[dict]):
    if _has_pending(symbol) or _recent_exists(symbol, "VWAP"):
        return
    today = _ist_now().date()
    today_hist = [h for h in history
                  if datetime.fromisoformat(h["ts"]).astimezone(IST).date() == today]
    if len(today_hist) < 20:
        return

    vwap = _vwap(today_hist)
    if not vwap:
        return

    dev_pct = state.vwap_deviation_pct / 100
    rr = state.risk_reward_ratio
    deviation = (ltp - vwap) / vwap

    if deviation < -dev_pct:
        entry = ltp
        sl = entry * (1 - state.orb_stop_pct / 100)
        risk = entry - sl
        if risk <= 0:
            return
        target = vwap + (vwap - entry) * 0.5  # target halfway back to and through VWAP
        target = max(target, entry + risk * rr)
        conf = 55 + min(25, abs(deviation) * 1000)
        c = _candidate(symbol, instrument_key, "BUY", entry, sl, target, conf,
            f"VWAP Mean Reversion BUY: ₹{ltp:.2f} is {abs(deviation)*100:.2f}% BELOW VWAP ₹{vwap:.2f}. "
            f"Oversold relative to intraday average. Mean reversion entry. "
            f"Stop ₹{sl:.2f}. Target ₹{target:.2f} ({rr}:1 R:R). "
            f"Based on {len(today_hist)} intraday ticks.",
            "VWAP-v2")
        _store(c, history)

    elif deviation > dev_pct:
        entry = ltp
        sl = entry * (1 + state.orb_stop_pct / 100)
        risk = sl - entry
        if risk <= 0:
            return
        target = vwap - (entry - vwap) * 0.5
        target = min(target, entry - risk * rr)
        if target <= 0:
            return
        conf = 55 + min(25, abs(deviation) * 1000)
        c = _candidate(symbol, instrument_key, "SELL", entry, sl, target, conf,
            f"VWAP Mean Reversion SELL: ₹{ltp:.2f} is {abs(deviation)*100:.2f}% ABOVE VWAP ₹{vwap:.2f}. "
            f"Overbought relative to intraday average. Reversion short entry. "
            f"Stop ₹{sl:.2f}. Target ₹{target:.2f} ({rr}:1 R:R). "
            f"Based on {len(today_hist)} intraday ticks.",
            "VWAP-v2")
        _store(c, history)


def _run_rsi(instrument_key: str, symbol: str, ltp: float, history: list[dict]):
    if _has_pending(symbol) or _recent_exists(symbol, "RSI"):
        return
    period = state.rsi_period
    prices = [h["ltp"] for h in history[-(period + 10):]]
    if len(prices) < period + 2:
        return

    rsi_now = _rsi(prices, period)
    rsi_prev = _rsi(prices[:-1], period)
    if rsi_now is None or rsi_prev is None:
        return

    sp = state.rsi_stop_pct / 100
    rr = state.risk_reward_ratio

    if rsi_prev <= state.rsi_oversold < rsi_now:
        entry = ltp
        sl = entry * (1 - sp)
        risk = entry - sl
        if risk <= 0:
            return
        target = entry + risk * rr
        conf = 55 + min(23, (state.rsi_oversold - rsi_prev) * 0.8)
        c = _candidate(symbol, instrument_key, "BUY", entry, sl, target, conf,
            f"RSI({period}) BUY: RSI crossed up through oversold — {rsi_prev:.1f} → {rsi_now:.1f} "
            f"(threshold {state.rsi_oversold}). Selling pressure exhausted. "
            f"Entry ₹{entry:.2f}, Stop ₹{sl:.2f} ({sp*100:.1f}%), Target ₹{target:.2f}. {rr}:1 R:R.",
            "RSI-v2")
        _store(c, history)

    elif rsi_prev >= state.rsi_overbought > rsi_now:
        entry = ltp
        sl = entry * (1 + sp)
        risk = sl - entry
        if risk <= 0:
            return
        target = entry - risk * rr
        if target <= 0:
            return
        conf = 55 + min(23, (rsi_prev - state.rsi_overbought) * 0.8)
        c = _candidate(symbol, instrument_key, "SELL", entry, sl, target, conf,
            f"RSI({period}) SELL: RSI crossed down through overbought — {rsi_prev:.1f} → {rsi_now:.1f} "
            f"(threshold {state.rsi_overbought}). Buying pressure exhausted. "
            f"Entry ₹{entry:.2f}, Stop ₹{sl:.2f} ({sp*100:.1f}%), Target ₹{target:.2f}. {rr}:1 R:R.",
            "RSI-v2")
        _store(c, history)


def _run_momentum(instrument_key: str, symbol: str, ltp: float, history: list[dict]):
    if _has_pending(symbol) or _recent_exists(symbol, "EMA"):
        return
    fast, slow = state.ema_fast, state.ema_slow
    min_needed = slow + 5
    prices = [h["ltp"] for h in history[-max(min_needed, slow + 10):]]
    if len(prices) < min_needed:
        return

    ema_f_now = _ema(prices, fast)
    ema_s_now = _ema(prices, slow)
    ema_f_prev = _ema(prices[:-1], fast)
    ema_s_prev = _ema(prices[:-1], slow)
    if None in (ema_f_now, ema_s_now, ema_f_prev, ema_s_prev):
        return

    sp = state.momentum_stop_pct / 100
    rr = state.risk_reward_ratio
    spread_pct = abs(ema_f_now - ema_s_now) / ema_s_now * 100

    if ema_f_prev <= ema_s_prev and ema_f_now > ema_s_now:
        entry = ltp
        sl = entry * (1 - sp)
        risk = entry - sl
        if risk <= 0:
            return
        target = entry + risk * rr
        conf = 58 + min(22, spread_pct * 50)
        c = _candidate(symbol, instrument_key, "BUY", entry, sl, target, conf,
            f"EMA({fast}/{slow}) Golden Cross BUY: EMA{fast} ₹{ema_f_now:.2f} crossed above "
            f"EMA{slow} ₹{ema_s_now:.2f} (spread {spread_pct:.3f}%). Upward momentum confirmed. "
            f"Entry ₹{entry:.2f}, Stop ₹{sl:.2f}, Target ₹{target:.2f}. {rr}:1 R:R.",
            "EMA-v2")
        _store(c, history)

    elif ema_f_prev >= ema_s_prev and ema_f_now < ema_s_now:
        entry = ltp
        sl = entry * (1 + sp)
        risk = sl - entry
        if risk <= 0:
            return
        target = entry - risk * rr
        if target <= 0:
            return
        conf = 58 + min(22, spread_pct * 50)
        c = _candidate(symbol, instrument_key, "SELL", entry, sl, target, conf,
            f"EMA({fast}/{slow}) Death Cross SELL: EMA{fast} ₹{ema_f_now:.2f} crossed below "
            f"EMA{slow} ₹{ema_s_now:.2f} (spread {spread_pct:.3f}%). Downward momentum confirmed. "
            f"Entry ₹{entry:.2f}, Stop ₹{sl:.2f}, Target ₹{target:.2f}. {rr}:1 R:R.",
            "EMA-v2")
        _store(c, history)


# ── Main dispatcher ──────────────────────────────────────────────────────────

def run_strategies():
    """Called every second from the background strategy loop in main.py."""
    if not state.bot_enabled or state.kill_switch or not state.strategy_enabled:
        return
    if not _in_market_hours():
        return
    for instrument_key, tick in list(state.ticks.items()):
        history = state.tick_history.get(instrument_key, [])
        if len(history) < 5:
            continue
        symbol = instrument_key.split("|")[-1]
        ltp = float(tick["ltp"])
        active = state.strategy_name
        if active in ("ORB", "ALL"):
            _run_orb(instrument_key, symbol, ltp, history)
        if active in ("VWAP", "ALL"):
            _run_vwap(instrument_key, symbol, ltp, history)
        if active in ("RSI", "ALL"):
            _run_rsi(instrument_key, symbol, ltp, history)
        if active in ("MOMENTUM", "ALL"):
            _run_momentum(instrument_key, symbol, ltp, history)
