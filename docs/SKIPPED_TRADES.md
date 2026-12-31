# Skipped trades and what Trabot learns from them

After every close, Trabot logs each potential trade, says why it took or skipped it, and follows it to its end.
The **Decisions** tab shows the numbers. Code: `backend/app/stocks/chances.py`, `backend/app/stocks/lessons.py`
and `backend/app/decisions.py`.

## What is logged
- **Stocks tab:** the 20 best signals of each of the six strategies every evening, also when the market is weak or
  the choice is cash. A stock counts once while its last potential trade is still being followed.
- **Scanner tab:** every setup, with the reason it wasn't traded.

## What a skipped trade would have made
Taken and skipped trades are followed the same way, so they can be compared: bought at the next open unless the
price is above the limit, with the strategy's own stops, target and exits, and Upstox's charges.

- Daily prices are used, so a real trade in the same stock can end differently. When a trade touches its
  stop and its target on the same day, or an intraday setup within one minute, the stop counts.
- Monthly scanner picks are followed for 21 sessions or until their stop.
- Open trades count at their latest price. Losing trades end sooner, so finished ones alone would look too bad.
- Skipped **option** trades have no result. There are no past option prices with both a bid and an ask.

## How it learns
The desk tests a fixed list of 30 possible changes for each market after every close: for each strategy, whether to
- skip stocks that move more than 4% on a usual day
- skip stocks more than 40% above their 200-day average
- skip evenings when fewer than 60% of stocks are in an uptrend
- skip signals outside the strategy's five best
- trade even when most stocks are in a downtrend (paper only)

A change has to pass twice. The first pass only marks it as noticed. The second test uses only trades found after
that, and happens once, when there are enough of them. Each test needs:
- at least 30 trades of each kind, from at least 12 weeks, found at least 28 days ago
- a lead of 2 standard errors, with trades of the same week counted together
- a loss on average, for the kind of trade it would skip

A change in use is tested again on every new batch, and dropped when later trades no longer agree. So the first
change learned on the server takes about four months. Each change goes into the audit ledger first, and the tab
lists it.

With made-up traits that mean nothing, eight simulated two-year runs noticed two changes each and used none.

**What it can't change:** your limits, stops, the choice between a strategy and cash, and the switch to real money.
Real money only uses changes that skip trades.
The strategies' try-outs use the skipping changes too, so the monthly choice judges what Trabot would really trade.

## The Scanner learns too
After its evening scan, the Scanner puts nine changes of its own through the same double test: skip stocks that move more
than 4% a day (intraday, days-long, monthly), skip stocks more than 40% above their 200-day average (days-long, monthly), and
skip trades that bet on a fall (intraday, options). It starts with nothing learned. A skipped setup says "Learned:" and why.

## Which result counts
A trade that was really made counts with its own result after costs. Skipped trades, and trades you closed yourself, count
with the result worked out from prices. A skipped option counts with what following it on live prices gave.

**Options:** past option prices have no bid or ask, so an option that isn't bought is followed on live prices from the moment it could
have been bought: same entry, stop, target and costs, but without your limits. It never counts as money. This needs Trabot running and
a usable price at the time. Of the option setups that are only listed, the 10 best a day are followed, and they don't teach anything,
because only Nifty is traded. Options skipped before this was added stay without a result.
All paper trades are kept in `stocks.db` and `scanner.db`. They survive restarts and updates, nothing deletes them, and the
server backs them up twice a day.

## What past prices taught it
**Nothing that it may use yet.** The same rule was run with the first pass on the prices the strategies were written on
(India to October 2022, US to February 2018) and the second on the years after. It followed 74,532 trades in India and
83,403 in the US, with the stops and targets of 29 December 2026.

- Two changes passed the first test in India and three in the US. None passed the second.
- Three changes in each market passed only on the later years, so they are marked as noticed. They still need their
  second pass, on trades the server finds from now on:
  - India: Breakout and Big move, skip stocks that move more than 4% a day. Steady climbers, skip signals outside the
    five best.
  - US: Momentum, skip stocks more than 40% above their 200-day average. Quiet base breakout, the same, and skip stocks
    that move more than 4% a day.
- An earlier run, with the stops used before, had two changes in use: Breakout in India (stocks that move more than 4% a
  day) and in the US (stocks far above their average). With the new stops and targets they no longer pass twice, so they
  are not used. Results this sensitive to the exits were probably partly luck.
- Every strategy still loses money on average, and trading in weak markets passed in neither market.

The list, thresholds and pass mark were set before looking at these results. The prices had been used for other tests
before, so treat the results as a starting point. The live results are the real check.

Rebuild `lessons_record.json` after any change to the strategies, stops or costs:
`python -m scripts.lessons_backtest IN daily/ --write`, and the same with `US`.
