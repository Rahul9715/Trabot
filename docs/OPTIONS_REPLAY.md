# Options: how large traders set targets and stops, and a replay of past sessions

**Short version:** no way of trading options that was tried earned a meaningful profit after costs on the later prices. Smaller
targets won more often and still lost. The Scanner now trades one of them on paper, to collect real practice
results. That is a test, not a recommendation to use real money.

## How large option traders set targets and stops
- **They mostly sell options, hedged, by computer.** SEBI's [study of August 2026](https://www.sebi.gov.in/sebi_data/attachdocs/aug-2026/1787233506209.pdf)
  found that 87% of individual index-option traders lost money in the year to March 2026. Trading firms made about ₹44,000 crore
  before costs, almost all through algorithms. [Agarwal and others](https://www.cfr-cologne.de/download/workingpaper/cfr-25-09.pdf)
  put the losses of Indian individuals from 2007 to 2021 at ₹506 billion, mostly on one-way, unhedged bets.
- **Levels:** the strike with the most open contracts is where sellers have most at stake. Traders treat it as
  [support or resistance](https://fyers.in/community/t/nifty-50/17472), and as the place to take a profit. If the price breaks
  through while contracts there are being closed, sellers are giving up that level.
- **Stops:** the trade ends when its reason is gone, so when the index is back behind the level. A fixed percentage of the option's price is a second line.
- **Targets for sellers:** a common rule is to close at [half of the largest profit](https://www.tastylive.com/concepts-strategies/managing-winners).
- Nobody can see where large traders really place their orders. This is what studies, open interest and published rules show.

## The replay
`backend/scripts/options_replay.py` goes through 1,197 Nifty sessions (3 January 2022 to 13 November 2026) and 861 Sensex
sessions (16 May 2023 to 13 November 2026), minute by minute. The rules were written down before the first run. Trades up to 30
June 2024 were used to compare them, and later ones only to check. One lot at a time, at most ₹25,000 for a bought option,
Upstox's charges, and fills half a percent worse than the last price. No option is bought on expiry days.

Results on Nifty in rupees, after all costs:

| Bought option, by reason | Exit | To June 2024 | Later | Won, later |
|---|---|---|---|---|
| Move beyond the usual for that time of day | Reason gone | +66,357 (265 trades) | −100,252 (282) | 23% |
| | 15% target, 15% stop | −46,400 | −71,014 | 38% |
| Break of the first 15 minutes' range | Reason gone | +15,484 (484) | −142,271 (467) | 22% |
| | 15% target, 15% stop | −80,917 | −73,009 | 43% |
| **Break of the sellers' level** | Reason gone | +22,463 (116) | −21,331 (150) | 34% |
| | 15% target, 15% stop | −18,546 | −37,373 | 43% |
| | Next level, 25% stop | −21,622 | −27,458 | 32% |
| Bounce from the sellers' level | Reason gone | −38,720 (236) | −78,222 (263) | 32% |
| | 15% target, 15% stop | −73,596 | −59,530 | 43% |
| Last half hour, in the day's direction | Reason gone | −47,634 (321) | −70,990 (316) | 39% |
| First half hour agrees with the 20-day trend | Reason gone | −35,937 (210) | −38,866 (207) | 22% |

| Sold with protection, or a spread | To June 2024 | Later | Won, later |
|---|---|---|---|
| Iron fly, overnight | −212,344 | −202,123 | 13% |
| Condor at the sellers' levels, overnight | −136,370 | −118,461 | 36% |
| Iron fly, within the day | −230,062 | −207,931 | 26% |
| One-sided spread at the sellers' level, up to a week | −18,051 | −41,184 | 60% |
| Condor at the sellers' levels, up to a week, out at half the profit | −90,443 | −41,582 | 53% |
| The Scanner's debit spread with the trend, as it trades now | −31,815 | −12,493 | 33% |

`compare` prints all 60 combinations. On later Sensex prices 28 of 30 lost, and the other two came out near zero (+₹1,809
and +₹2,618, with t below 0.2). The best rule on the earlier Nifty years was the worst or nearly the worst later, which is what luck looks like.

- **Smaller targets don't help.** A 15% target won 38% to 45% of trades, more than any other exit on the same reasons, and
  still lost. Charges and the bid-ask gap are the same size for a small win as for a large one.
- **Choosing by itself doesn't help either.** Each month the script picked the way of buying with the best record so far.
  It lost ₹95,680 on later Nifty prices. With a bar high enough for 24 candidates it never traded.
- **Selling** mostly loses to costs on four legs, and one lot needs about ₹66,000 of margin.

## What the Scanner does on paper
The style "Options bought for the day" uses the sellers' levels and Trabot's own rules for stops, through the same code as the replay:

1. At 9:30 AM it notes the strike above Nifty with the most open calls, and the one below with the most open puts, among eight each way.
2. Until 1:45 PM it waits for Nifty to pass one of them by 0.05% while fewer contracts are open there than at 9:30 AM.
3. It buys one lot of the option nearest the price, for this week's expiry. Not on expiry day.
4. **Target:** Nifty reaches the next level with the most open contracts.
5. **Stop:** Nifty goes 0.1% back behind the level it broke, or the option falls 25% below its highest price since it was bought.
6. It is always sold by 3:10 PM, so it is never held overnight.

| With the ₹30,000 setup's limits | Trades | Won | Result after costs | Before charges |
|---|---|---|---|---|
| Nifty, to June 2024 | 113 | 28% | −₹33,575 | −₹26,501 |
| Nifty, later | 118 | 32% | −₹10,552 | −₹2,858 |
| Sensex, later (not traded, only a check) | 118 | 31% | −₹25,645 | −₹17,968 |

- By year on Nifty: 2022 +₹10,268, 2023 −₹21,621, 2024 −₹7,151, 2025 −₹9,758, 2026 −₹15,865.
- That is about ₹190 lost a trade, and about one trade a week. The planned loss is around ₹1,800, and the worst trade lost ₹3,010.
- **Expect it to fall past ₹6,000 at some point.** That gives a warning, and paper trading goes on. The largest fall in the replay was ₹76,196.
- It was chosen because it follows what large traders watch, fits the money and never holds overnight, not because it had the best result.

**What it learned:** the replay is the first of the two tests a lesson has to pass. Breaks after noon did clearly worse on the later trades (65 trades, −0.41 of the planned loss, against +0.06 for the others), so that is noted.
It didn't show in the earlier years. It only changes trades once at least 30 new paper trades after noon, and 30 others, agree. Breaks downwards passed no test.

## The first ₹30,000
These are the recommended limits (`FIRST_TRADES` and `FIRST_STOCK_TRADES` in `backend/app/scanner/settings.py`).

| | Money | Trades |
|---|---|---|
| Scanner | ₹20,000 | One bought Nifty option at a time, one a day, planned loss up to ₹3,000. Stops for the day after −₹3,000 and warns at −₹6,000 |
| Stocks tab, India | ₹10,000 | The automatic choice, up to ₹500 risk a trade. Warns at −₹3,000. It has been staying in cash |
| All other styles, and US stocks | None | Listed only, or off |

Spreads and option selling don't fit: one lot of a Nifty spread needs about ₹35,000, because of the margin on the sold option.

## The data, and what isn't available for free
- Used: [dhan-nifty-sensex-options-1min](https://github.com/Ved-Aghera-15/dhan-nifty-sensex-options-1min). One-minute prices and open interest, the
  nearest expiry, ten strikes either side of the price. A third-party copy, not checked against the exchanges.
- Not found for free: bid and ask prices, later expiries, stock options, and Bank Nifty options.
- Options that move out of the ten strikes disappear from the data. An earlier version of this test skipped those minutes, which hid
  the largest losses: a condor looked like +₹81,377 on later prices and really lost. Those prices are now
  modelled from the strikes that are left. On prices that are known, the model was about ₹1 off for Nifty.
- 362 Sensex index prices were plainly wrong for a minute and were replaced by the one before. One of them had produced a false profit of ₹3.8 lakh.
- All prices to November 2026 have now been looked at, so new ideas need new prices. That is what paper trading gives.

## Limitations
- Lot size (65) and charges are today's for all years.
- The live open interest from Upstox may arrive later than in the data. That hasn't been tested with a real connection.
- The live rule buys within seconds of a break, the replay a minute later.
- Stops are checked every 15 seconds. A fast move can lose more than planned.
