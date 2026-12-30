"""The scanner's trading rules as pure functions. The live scanner and the backtest both call these.

None of these rules has a proven edge: docs/SCANNER.md has the backtest results. A score only
ranks setups against each other. It is not a win probability.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Sequence

from ..stocks.strategies import Bar, atr, raise_stop, rsi2, sma
from . import costs

MAX_COST_TO_RISK = 0.25         # stocks: round-trip cost against the planned loss
MAX_FEE_TO_RISK = 0.05          # options: fees against the maximum loss
MIN_REWARD_TO_RISK = 1.0        # options: maximum profit against maximum loss, both after fees

# ── Indian stocks held for a month or more: twelve-month momentum ────────────
# Ranked on the last session of each month. Listing and exits happen only then, so costs stay low.
MOMENTUM = "MOMENTUM"
MOMENTUM_WARMUP = 253
MOMENTUM_UNIVERSE = 200         # the most traded stocks
MOMENTUM_KEEP = 20              # a held stock stays while it ranks this high
MOMENTUM_STOP = 0.20            # below the entry price
MOMENTUM_MIN_BREADTH = 0.5      # share of the universe above its 200-day average


def momentum(bars: Sequence[Bar]) -> float | None:
    """Gain over the past year, leaving out the latest month, against day-to-day swings."""
    if len(bars) < MOMENTUM_WARMUP:
        return None
    gain = bars[-22].close / bars[-253].close - 1
    if gain <= 0 or bars[-1].close <= sma(bars, 200):
        return None
    moves = [b.close / a.close - 1 for a, b in zip(bars[-253:], bars[-252:])]
    if max(map(abs, moves)) > 0.35:  # a one-day jump like this is usually a split or a single event
        return None
    swing = statistics.stdev(moves[-126:])
    return gain / swing if swing > 0 else None


MOMENTUM_REVIEW = 21            # sessions from one monthly review to the next


def rank(universe: Sequence[tuple[str, float, bool, float | None]]) -> list[str]:
    """Best first, from (symbol, usual daily turnover, above its 200-day average, momentum).

    Empty when fewer than half of the most traded stocks are in an uptrend.
    """
    top = sorted(universe, key=lambda x: -x[1])[:MOMENTUM_UNIVERSE]
    if not top or sum(x[2] for x in top) < MOMENTUM_MIN_BREADTH * len(top):
        return []
    return [x[0] for x in sorted((x for x in top if x[3] is not None), key=lambda x: -x[3])]


# ── short setups of days to weeks, from completed daily bars. Listed, not traded: they lost money ──
PULLBACK, BREAKOUT = "PULLBACK", "BREAKOUT"
MAX_SESSIONS = {PULLBACK: 10, BREAKOUT: 15}
STOP_ATR = 2.5
STOCK_TARGET_R = 5.0            # days-long and monthly stock trades sell at this many times the planned loss
MAX_GAP_ATR = 0.5
WARMUP = 201


@dataclass(frozen=True)
class Signal:
    rule: str
    direction: int        # 1 up, -1 down
    price: float          # the trigger or limit price
    stop_distance: float
    score: float
    why: str


def short_term(bars: Sequence[Bar]) -> Signal | None:
    """A long setup on the last completed bar, for the next open. Uptrends only."""
    if len(bars) < WARMUP:
        return None
    last, trend, vol = bars[-1], sma(bars, 200), atr(bars)
    if last.close <= trend or vol <= 0:
        return None
    limit, stop = last.close + MAX_GAP_ATR * vol, STOP_ATR * vol
    high, usual = max(b.high for b in bars[-21:-1]), sum(b.volume for b in bars[-21:-1]) / 20
    if last.close > high and usual > 0 and last.volume > 1.5 * usual:
        return Signal(BREAKOUT, 1, limit, stop, last.volume / usual,
                      f"Closed at {last.close:.2f}, above its 20-day high of {high:.2f}, on "
                      f"{last.volume / usual:.1f}x its usual volume.")
    strength = rsi2(bars)
    if strength < 10:
        return Signal(PULLBACK, 1, limit, stop, (10 - strength) / 10,
                      f"Sharp dip (2-day RSI {strength:.0f}) in a stock above its 200-day average of {trend:.2f}.")
    return None


def short_term_exit(rule: str, bars: Sequence[Bar], sessions_held: int) -> str | None:
    """Exit at the next open, separate from the stop."""
    if rule == PULLBACK and bars[-1].close > sma(bars, 5):
        return "Bounced above its 5-day average"
    if sessions_held >= MAX_SESSIONS[rule]:
        return f"Held for {sessions_held} sessions"
    return None


# ── intraday stocks: opening-range breakout in the day's most active names ───
RANGE_MINUTES = 15
LAST_ENTRY_MINUTE = 180         # 12:15 IST
SQUARE_OFF_MINUTE = 355         # 15:10 IST, before the broker's own 15:20 square-off
MIN_RELATIVE_VOLUME = 0.08      # opening volume against a usual full day
MIN_TURNOVER = 5e7              # rupees a day
INTRADAY_STOP_ATR = 0.5
INTRADAY_TARGET_R = 2.0
INTRADAY_CANDIDATES = 3


def opening_range(open_: float, high: float, low: float, last: float, volume: float,
                  usual_volume: float, daily_atr: float) -> Signal | None:
    """Trade the break of the first 15 minutes' range, in the direction those minutes moved."""
    if usual_volume <= 0 or daily_atr <= 0 or last == open_ or not 0 < low <= high:
        return None
    relative = volume / usual_volume
    stop = INTRADAY_STOP_ATR * daily_atr
    if relative < MIN_RELATIVE_VOLUME or stop < 0.002 * last:
        return None
    side = 1 if last > open_ else -1
    return Signal("OPENING_RANGE", side, high if side > 0 else low, stop, relative,
                  f"Traded {relative:.0%} of a usual day's volume in the first 15 minutes, moving "
                  f"{'up' if side > 0 else 'down'} from {open_:.2f} to {last:.2f}.")


def intraday_result(signal: dict, bars: Sequence[tuple]) -> tuple[float, float, str] | str:
    """(entry, exit, why it ended) from the day's one-minute bars, or why it was never entered.

    bars are (minutes after the open, open, high, low, close). When one minute touches both the stop and the target,
    the stop counts. The stop then trails the best price for the next minutes. signal has direction, limit_price (the
    trigger) and stop_distance.
    """
    side, trigger, stop = signal["direction"], signal["limit_price"], signal["stop_distance"]
    entry = level = best = None
    for minute, open_, high, low, close in bars:
        if entry is None:
            if minute < RANGE_MINUTES:
                continue
            if minute >= LAST_ENTRY_MINUTE:
                break
            if side * ((high if side > 0 else low) - trigger) < 0:
                continue
            price = open_ if side * (open_ - trigger) > 0 else trigger
            if side * (price - trigger) > 0.5 * stop:
                return "Moved too far past its trigger before it could be entered"
            entry = best = price * (1 + side * costs.SLIPPAGE)
            level = entry - side * stop
            open_ = price
        elif minute >= SQUARE_OFF_MINUTE:
            return entry, open_, "Closed before the end of the day"
        if side * ((low if side > 0 else high) - level) <= 0:
            return entry, min(open_, level) if side > 0 else max(open_, level), "Stop hit"
        if side * ((high if side > 0 else low) - (entry + side * INTRADAY_TARGET_R * stop)) >= 0:
            return entry, entry + side * INTRADAY_TARGET_R * stop, "Target reached"
        level, best = raise_stop(level, best, high if side > 0 else low, side)
    return "Never reached its trigger" if entry is None else (entry, bars[-1][4], "Closed before the end of the day")


# ── options: a debit spread in the direction of the underlying's trend ───────
OPTION_TESTED = "NIFTY"        # the only underlying in the backtest, so the only one traded
OPTION_MIN_SESSIONS = 3        # sessions an index option can be held at entry, counting the first and the last
STOCK_OPTION_MIN_DAYS = 12      # stock options settle in shares, so they are closed a week before expiry
STOCK_OPTION_EXIT_DAYS = 7
INDEX_OPTION_EXIT_DAYS = 1      # index options are never held into their expiry day
OPTION_MAX_SESSIONS = 7
OPTION_TAKE = 0.6               # of the maximum profit
OPTION_STOP = 0.5               # of the maximum loss
MAX_WIDTH = 4                   # strikes between the two legs
MAX_LEG_SPREAD = 0.05
# NSE's extreme loss margin on the sold leg's contract value. The total is an estimate: a broker may ask for more.
# https://www.nseindia.in/static/products-services/equity-derivatives-margins (read 2026-12-28)
EXPOSURE = {"INDEX": 0.02, "STOCK": 0.035}


def trend(bars: Sequence[Bar]) -> Signal | None:
    """Price and the 20-day average moving the same way."""
    if len(bars) < 21:
        return None
    now, before, vol = sma(bars, 20), sma(bars[:-1], 20), atr(bars)
    last = bars[-1].close
    side = 1 if last > now > before else -1 if last < now < before else 0
    if not side or vol <= 0:
        return None
    return Signal("TREND_SPREAD", side, last, 0.0, abs(last - now) / vol,
                  f"{'Up' if side > 0 else 'Down'}trend: closed at {last:.2f}, {'above' if side > 0 else 'below'} a "
                  f"{'rising' if side > 0 else 'falling'} 20-day average of {now:.2f}.")


@dataclass(frozen=True)
class Leg:
    key: str
    kind: str       # CE or PE
    strike: float
    side: int       # 1 bought, -1 sold
    bid: float
    ask: float

    @property
    def entry(self) -> float:
        return self.ask if self.side > 0 else self.bid

    @property
    def exit(self) -> float:
        return self.bid if self.side > 0 else self.ask


@dataclass(frozen=True)
class Spread:
    legs: tuple[Leg, Leg]
    qty: int
    debit: float        # per unit
    max_loss: float     # with entry and estimated exit fees
    max_profit: float   # after the same fees
    fees: float
    margin: float       # estimated cash tied up


def usable(bid, ask) -> bool:
    return bool(bid and ask and 0 < bid <= ask and ask - bid <= max(0.1, MAX_LEG_SPREAD * ask))


def fees(legs: Sequence[Leg], qty: int, leaving: bool) -> float:
    return sum(costs.option("SELL" if (leg.side > 0) == leaving else "BUY", leg.exit if leaving else leg.entry, qty)
               for leg in legs)


def debit_spread(chain: Sequence[dict], spot: float, direction: int, lot: int, max_risk: float,
                 cash: float, underlying: str) -> Spread | str:
    """The widest one-lot spread that fits every limit, or the reason there is none.

    chain rows: {"strike", "CE": {"key", "bid", "ask"}, "PE": {...}} from live quotes.
    """
    rows = sorted(chain, key=lambda r: r["strike"])
    if not rows or spot <= 0 or lot <= 0:
        return "The option chain is empty or incomplete"
    kind = "CE" if direction > 0 else "PE"
    atm = min(range(len(rows)), key=lambda i: abs(rows[i]["strike"] - spot))

    def leg(i: int, side: int) -> Leg | None:
        q = rows[i].get(kind) if 0 <= i < len(rows) else None
        if not q or not usable(q.get("bid"), q.get("ask")):
            return None
        return Leg(q["key"], kind, rows[i]["strike"], side, q["bid"], q["ask"])

    long = leg(atm, 1)
    if not long:
        return "The nearest strike has no tight two-sided price"
    reason = "No strike to sell has a tight two-sided price"
    for width in range(MAX_WIDTH, 0, -1):
        short = leg(atm + direction * width, -1)
        if not short:
            continue
        legs, points = (long, short), abs(short.strike - long.strike)
        debit = long.entry - short.entry
        if not 0 < debit < points:
            reason = "The two prices don't make a valid spread"
            continue
        fee = fees(legs, lot, False) + fees(legs, lot, True)
        loss, profit = debit * lot + fee, (points - debit) * lot - fee
        margin = debit * lot + fee + EXPOSURE[underlying] * short.strike * lot
        if loss > max_risk:
            reason = f"One lot could lose ₹{loss:,.0f}, over the ₹{max_risk:,.0f} limit"
        elif margin > cash:
            reason = f"One lot needs about ₹{margin:,.0f} of margin, and ₹{cash:,.0f} is free"
        elif fee > MAX_FEE_TO_RISK * loss:
            reason = f"Fees of ₹{fee:,.0f} are {fee / loss:.0%} of the maximum loss (limit {MAX_FEE_TO_RISK:.0%})"
        elif profit < MIN_REWARD_TO_RISK * loss:
            reason = f"The most it could make (₹{profit:,.0f}) is less than it could lose (₹{loss:,.0f})"
        else:
            return Spread(legs, lot, debit, round(loss, 2), round(profit, 2), round(fee, 2), round(margin, 2))
    return reason


# ── one bought option for the day: a break of the level that option sellers defend ──
# The strike with the most open contracts is where option sellers have most at stake, so many traders treat it as
# support or resistance. The trade opens when the index passes that strike and sellers are closing contracts there.
WALL_BREAK = "WALL_BREAK"
WALL_STRIKES = 8                # how far from the price to look for those strikes
WALL_PASS = 0.0005              # past the strike by this share before it counts as broken
WALL_BACK = 0.001               # back behind it by this share: the reason for the trade is gone
WALL_LAST_MINUTE = 270          # 1:45 PM, the latest entry
WALL_WAIT = 5                   # minutes to get usable prices after the break
DAY_OPTION_STOP = 0.25          # below the option's highest price since it was bought
LATE_MINUTE = 165               # noon, for what it can learn


def walls(chain: Sequence[dict], spot: float) -> dict[int, tuple[float, float] | None]:
    """{1: the strike above the price with the most open calls, -1: the one below with the most open puts}, each
    with its open interest."""
    rows = sorted(chain, key=lambda r: r["strike"])
    out: dict[int, tuple[float, float] | None] = {1: None, -1: None}
    if not rows or spot <= 0:
        return out
    atm = min(range(len(rows)), key=lambda i: abs(rows[i]["strike"] - spot))
    for side, kind in ((1, "CE"), (-1, "PE")):
        found = [((r.get(kind) or {}).get("oi") or 0, r["strike"]) for r in rows[max(0, atm - WALL_STRIKES):atm + WALL_STRIKES + 1]
                 if side * (r["strike"] - spot) > 0]
        if found and max(found)[0] > 0:
            out[side] = max(found)[1], max(found)[0]
    return out


def wall_break(side: int, strike: float, start_oi: float, spot: float, oi: float | None) -> Signal | None:
    """side 1: up through the calls' strike. -1: down through the puts' strike. start_oi is from 9:30 AM."""
    if side * (spot - strike) <= WALL_PASS * strike or not oi or oi >= start_oi:
        return None
    return Signal(WALL_BREAK, side, strike, 0.0, 1 - oi / start_oi,
                  f"Nifty at {spot:.2f} went {'above' if side > 0 else 'below'} {strike:.0f}, where most {'calls' if side > 0 else 'puts'} were "
                  f"open this morning, and sellers closed {1 - oi / start_oi:.0%} of the contracts there.")


def day_option_exit(side: int, spot: float, level: float, goal: float | None) -> str | None:
    """The index levels that end the trade, apart from the option's own stop."""
    if goal and side * (spot - goal) >= 0:
        return f"Target reached: Nifty at {goal:.0f}, the next level sellers defend"
    if side * (spot - level) < -WALL_BACK * level:
        return f"Nifty went back {'below' if side > 0 else 'above'} {level:.0f}, so the reason for the trade is gone"
    return None


@dataclass(frozen=True)
class Bought:
    leg: Leg
    qty: int
    max_loss: float     # planned, at the stop, with fees. A fast move can lose more
    fees: float
    cost: float


def buy_option(chain: Sequence[dict], spot: float, direction: int, lot: int, max_risk: float, cash: float) -> Bought | str:
    """One lot of the option nearest the price, or why not."""
    if not chain or spot <= 0 or lot <= 0:
        return "The option chain is empty or incomplete"
    kind = "CE" if direction > 0 else "PE"
    row = min(chain, key=lambda r: abs(r["strike"] - spot))
    q = row.get(kind)
    if not q or not usable(q.get("bid"), q.get("ask")):
        return "The nearest strike has no tight two-sided price"
    leg = Leg(q["key"], kind, row["strike"], 1, q["bid"], q["ask"])
    fee_in = costs.option("BUY", leg.ask, lot)
    fee = fee_in + costs.option("SELL", leg.ask * (1 - DAY_OPTION_STOP), lot)
    loss, cost = DAY_OPTION_STOP * leg.ask * lot + fee, leg.ask * lot + fee_in
    if loss > max_risk:
        return f"One lot could lose ₹{loss:,.0f} at its stop, over the ₹{max_risk:,.0f} limit"
    if cost > cash:
        return f"One lot costs ₹{cost:,.0f}, and ₹{cash:,.0f} is free"
    return Bought(leg, lot, round(loss, 2), round(fee_in, 2), round(cost, 2))


# ── sizing for stocks ────────────────────────────────────────────────────────
def stock_size(style: str, price: float, stop_distance: float, risk: float, max_value: float) -> tuple[float, str | None]:
    """(quantity, refusal). Money is in the stock's own currency."""
    if price <= 0 or not 0 < stop_distance < price:
        return 0, "Invalid price or stop"
    qty = min(risk / stop_distance, max_value / (price * 1.004))  # room for charges
    qty = int(qty * 10_000) / 10_000 if style == "SWING_US" else int(qty)
    if qty <= 0:
        return 0, "One share doesn't fit the risk limit or free cash"
    cost = (costs.charges(style, "BUY", price, qty) + costs.charges(style, "SELL", price, qty)
            + 2 * costs.SLIPPAGE * price * qty)
    at_risk = qty * stop_distance
    if cost > MAX_COST_TO_RISK * at_risk:
        return 0, f"Costs would be {cost / at_risk:.0%} of the planned loss (limit {MAX_COST_TO_RISK:.0%})"
    return qty, None
