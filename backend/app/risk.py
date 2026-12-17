from datetime import datetime, timezone
from zoneinfo import ZoneInfo

def calculate_unrealised_pnl(orders, ticks):
    total = 0.0
    for order in orders:
        if order.get("status") != "OPEN":
            continue
        tick = ticks.get(order.get("instrument_token"))
        if not tick:
            continue
        ltp = float(tick["ltp"])
        # Use actual_entry (fill price) not signal entry for accurate P&L
        actual_entry = float(order.get("actual_entry") or order.get("entry", 0))
        direction = 1 if order["side"] == "BUY" else -1
        total += (ltp - actual_entry) * int(order["quantity"]) * direction
    return total

def current_daily_pnl(state):
    return float(state.daily_realised_pnl) + calculate_unrealised_pnl(state.orders, state.ticks)

def validate(signal, approval, ticks, orders, daily_pnl, max_open_positions=2,
             entry_tolerance_pct=0.5, stale_tick_seconds=5):
    if not approval:
        raise ValueError("No session approval active. Create a session approval first.")
    expiry = datetime.fromisoformat(approval["expires_at"].replace("Z", "+00:00"))
    if datetime.now(timezone.utc) >= expiry:
        raise ValueError("Session approval expired. Create a new one.")
    if signal.symbol.upper() not in [s.upper() for s in approval["symbols"]]:
        raise ValueError(f"Symbol {signal.symbol} not in approved universe: {approval['symbols']}")
    if len([o for o in orders if o["status"] == "OPEN"]) >= max_open_positions:
        raise ValueError(f"Maximum open positions ({max_open_positions}) reached.")
    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    todays_orders = [
        o for o in orders
        if datetime.fromisoformat(o["created_at"]).astimezone(ZoneInfo("Asia/Kolkata")).date() == today
    ]
    if len(todays_orders) >= approval["max_trades"]:
        raise ValueError(f"Daily trade count limit ({approval['max_trades']}) reached.")
    if daily_pnl <= -approval["max_daily_loss"]:
        raise ValueError("Daily loss limit reached.")
    if signal.side == "BUY":
        if not signal.stop_loss < signal.entry < signal.target:
            raise ValueError("BUY requires stop_loss < entry < target.")
        per_share = signal.entry - signal.stop_loss
    else:
        if not signal.target < signal.entry < signal.stop_loss:
            raise ValueError("SELL requires target < entry < stop_loss.")
        per_share = signal.stop_loss - signal.entry
    risk = per_share * signal.quantity
    if risk > approval["max_risk_per_trade"]:
        raise ValueError(f"Trade risk ₹{risk:.2f} exceeds approval limit ₹{approval['max_risk_per_trade']}.")
    tick = ticks.get(signal.instrument_token)
    if not tick:
        raise ValueError("No live market quote for this instrument. Connect market feed first.")
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(tick["received_at"])).total_seconds()
    if age > stale_tick_seconds:
        raise ValueError(f"Market data is stale ({age:.1f}s > {stale_tick_seconds}s limit). Reconnect feed.")
    ltp = float(tick["ltp"])
    tolerance = entry_tolerance_pct / 100
    if abs(ltp - signal.entry) / signal.entry > tolerance:
        raise ValueError(
            f"Live price ₹{ltp:.2f} moved {abs(ltp-signal.entry)/signal.entry*100:.2f}% from "
            f"signal entry ₹{signal.entry:.2f} (tolerance: {entry_tolerance_pct}%)."
        )
    return round(risk, 2)
