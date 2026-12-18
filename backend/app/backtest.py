"""Event-driven backtest harness that replays the LIVE strategy code on historical candles.

Design rules (so results can be trusted rather than flattered):
 * Uses the same strategy functions and filters as live trading, driven by a simulated clock.
 * Signal on bar close -> fill at NEXT bar open +/- slippage (no look-ahead).
 * If stop and target both sit inside one bar, the STOP is assumed hit first (pessimistic).
 * Realistic NSE intraday equity costs are applied; flat at EOD cut-off.
 * Reports in-sample vs out-of-sample (chronological split) so over-fitting is visible.
 * Past performance is not predictive; a tiny sample is flagged as such.

CLI:  python -m app.backtest data.csv SYMBOL [--strategy ALL] [--capital 100000]
CSV columns: timestamp,open,high,low,close,volume  (ISO timestamps, IST or tz-aware)
"""
import argparse, csv, math
from collections import defaultdict
from datetime import datetime, timedelta
from . import strategy as S
from .state import RuntimeState

EOD_EXIT = (15, 15)


def trade_costs(entry: float, exit_: float, qty: int, side: str, slip_bps: float = 0.0) -> float:
    """Zerodha/Upstox-style intraday equity charges (approximate)."""
    buy_v = (entry if side == "BUY" else exit_) * qty
    sell_v = (exit_ if side == "BUY" else entry) * qty
    turnover = buy_v + sell_v
    brokerage = min(20.0, buy_v * 0.0003) + min(20.0, sell_v * 0.0003)
    stt = sell_v * 0.00025
    exch = turnover * 0.0000297
    sebi = turnover * 0.000001
    stamp = buy_v * 0.00003
    gst = 0.18 * (brokerage + exch + sebi)
    return brokerage + stt + exch + sebi + stamp + gst


def load_csv(path: str):
    rows = []
    with open(path, newline="", encoding="utf8") as f:
        for r in csv.DictReader(f):
            rows.append((r["timestamp"], float(r["open"]), float(r["high"]), float(r["low"]),
                         float(r["close"]), float(r.get("volume") or 0)))
    return sorted(rows, key=lambda x: x[0])


def _stats(trades: list[dict], capital: float) -> dict:
    if not trades:
        return {"trades": 0, "note": "no trades generated"}
    pnl = [t["net"] for t in trades]
    wins, losses = [x for x in pnl if x > 0], [x for x in pnl if x <= 0]
    gross_w, gross_l = sum(wins), -sum(losses)
    eq, peak, mdd = capital, capital, 0.0
    for x in pnl:
        eq += x
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)
    daily = defaultdict(float)
    for t in trades:
        daily[t["exit_ts"][:10]] += t["net"]
    d = list(daily.values())
    mean = sum(d) / len(d)
    sd = math.sqrt(sum((x - mean) ** 2 for x in d) / (len(d) - 1)) if len(d) > 1 else 0
    return {"trades": len(trades), "win_rate": round(len(wins) / len(trades), 3),
            "net_pnl": round(sum(pnl), 2), "gross_pnl": round(sum(t["gross"] for t in trades), 2),
            "costs": round(sum(t["costs"] for t in trades), 2),
            "avg_win": round(gross_w / len(wins), 2) if wins else 0,
            "avg_loss": round(-gross_l / len(losses), 2) if losses else 0,
            "expectancy_per_trade": round(sum(pnl) / len(pnl), 2),
            "profit_factor": round(gross_w / gross_l, 2) if gross_l > 0 else None,
            "max_drawdown": round(mdd, 2), "return_pct": round(sum(pnl) / capital * 100, 2),
            "daily_sharpe_like": round(mean / sd * math.sqrt(252), 2) if sd > 0 else None,
            "trading_days": len(d),
            "sample_warning": "fewer than 30 trades — statistically weak" if len(trades) < 30 else None}


def run(candles_by_symbol: dict[str, list[tuple]], strategy: str = "ALL", capital: float = 100000.0,
        max_risk: float | None = None, slippage_bps: float = 2.0, max_trades_per_day: int = 5,
        overrides: dict | None = None, oos_fraction: float = 0.4) -> dict:
    bt = RuntimeState()
    bt.bot_enabled, bt.kill_switch, bt.strategy_enabled, bt.strategy_name = True, False, True, strategy
    bt.cfg_starting_capital = capital
    bt.cfg_max_risk_per_trade = max_risk if max_risk is not None else capital * 0.005
    for k, v in (overrides or {}).items():
        setattr(bt, k, v)
    cur = {"t": None}
    old_state, old_clock = S.state, S._CLOCK
    S.state, S._CLOCK = bt, lambda: cur["t"]
    trades, open_pos, day_count = [], {}, defaultdict(int)
    try:
        merged = sorted(((c[0], sym, c) for sym, cs in candles_by_symbol.items() for c in cs))
        for ts, sym, (_, o, h, l, c, v) in merged:
            t = datetime.fromisoformat(ts).astimezone(S.IST)
            cur["t"] = t
            day = t.date().isoformat()
            key = f"NSE_EQ|{sym}"
            # 1) manage open position on this bar (stop assumed first)
            pos = open_pos.get(sym)
            if pos:
                exit_px = None
                if pos["side"] == "BUY":
                    if l <= pos["sl"]: exit_px = pos["sl"]
                    elif h >= pos["tp"]: exit_px = pos["tp"]
                else:
                    if h >= pos["sl"]: exit_px = pos["sl"]
                    elif l <= pos["tp"]: exit_px = pos["tp"]
                if exit_px is None and (t.hour, t.minute) >= EOD_EXIT:
                    exit_px = c
                if exit_px is not None:
                    slip = exit_px * slippage_bps / 1e4
                    exit_px = exit_px - slip if pos["side"] == "BUY" else exit_px + slip
                    gross = (exit_px - pos["entry"]) * pos["qty"] * (1 if pos["side"] == "BUY" else -1)
                    cost = trade_costs(pos["entry"], exit_px, pos["qty"], pos["side"])
                    trades.append({"symbol": sym, "strategy": pos["strategy"], "side": pos["side"],
                                   "entry": round(pos["entry"], 2), "exit": round(exit_px, 2), "qty": pos["qty"],
                                   "entry_ts": pos["ts"], "exit_ts": ts, "gross": round(gross, 2),
                                   "costs": round(cost, 2), "net": round(gross - cost, 2)})
                    del open_pos[sym]
            # 2) fill candidates created on the PREVIOUS bar at this bar's open
            for cid, cand in list(bt.candidates.items()):
                if cand["status"] != "PENDING" or cand["symbol"] != sym:
                    continue
                if sym in open_pos or day_count[day] >= max_trades_per_day or (t.hour, t.minute) >= EOD_EXIT:
                    cand["status"] = "BT_SKIPPED"; continue
                slip = o * slippage_bps / 1e4
                fill = o + slip if cand["side"] == "BUY" else o - slip
                # preserve the risk distance computed at signal time
                rd = abs(cand["entry"] - cand["stop_loss"]); td = abs(cand["target"] - cand["entry"])
                sl = fill - rd if cand["side"] == "BUY" else fill + rd
                tp = fill + td if cand["side"] == "BUY" else fill - td
                open_pos[sym] = {"side": cand["side"], "entry": fill, "sl": sl, "tp": tp, "qty": cand["quantity"],
                                 "strategy": cand["strategy_version"], "ts": ts}
                day_count[day] += 1
                cand["status"] = "BT_FILLED"
            # 3) feed bar close as tick, run strategies (signals become pending, filled next bar)
            bt.ticks[key] = {"ltp": c, "received_at": t.isoformat()}
            hist = bt.tick_history.setdefault(key, [])
            hist.append({"ltp": c, "ts": t.isoformat(), "volume": v})
            if len(hist) > bt.max_tick_history:
                bt.tick_history[key] = hist[-bt.max_tick_history:]
            S.run_strategies()
    finally:
        S.state, S._CLOCK = old_state, old_clock
    trades.sort(key=lambda x: x["exit_ts"])
    cut = int(len(trades) * (1 - oos_fraction))
    by_strat = defaultdict(list)
    for tr in trades:
        by_strat[tr["strategy"]].append(tr)
    return {"params": {"strategy": strategy, "capital": capital, "slippage_bps": slippage_bps,
                       "max_trades_per_day": max_trades_per_day, "overrides": overrides or {}},
            "overall": _stats(trades, capital),
            "in_sample": _stats(trades[:cut], capital), "out_of_sample": _stats(trades[cut:], capital),
            "by_strategy": {k: _stats(v, capital) for k, v in by_strat.items()},
            "filtered_signals": len(getattr(bt, "filtered_signals", [])),
            "trades": trades[-200:],
            "disclaimer": "Historical simulation with modelled costs/slippage. Not predictive; no guarantee of future returns."}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv"); ap.add_argument("symbol")
    ap.add_argument("--strategy", default="ALL"); ap.add_argument("--capital", type=float, default=100000)
    a = ap.parse_args()
    import json
    res = run({a.symbol: load_csv(a.csv)}, a.strategy, a.capital)
    res.pop("trades")
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
