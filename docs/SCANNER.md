# Scanner

The **Scanner** tab looks at every liquid instrument, lists trade setups and paper-trades them. It lives in
`backend/app/scanner/` and has its own database. **It only uses paper money.** It has no order code and no
broker client, and the real-money switches in the Stocks tab don't affect it.

## What it covers

| Style | Instruments | Rule | Paper trading |
|---|---|---|---|
| Intraday | The liquid NSE stocks from the last scan | Break of the first 15 minutes' range in the 3 stocks with the most unusual volume, long or short. Closed by 15:10. | Allowed |
| Held for days, India | Every NSE stock that trades ₹5 crore a day and costs ₹20 or more, about 1,000 | 20-day high on heavy volume, or a sharp dip in an uptrend. Held for up to 15 sessions. | List only |
| Held for days, US | The 1,000 most traded US stocks that Upstox offers | The same two rules | List only |
| Reviewed monthly, India | The 200 most traded NSE stocks | Twelve-month momentum. Holds the best 5, and keeps a stock while it ranks in the top 20. | Allowed |
| Options, India | Every NSE index and stock with listed options | One-lot debit spread with the 20-day trend | Nifty only. The rest are listed, because the rule was only tested on Nifty |

Paper trading as a whole starts switched off. Turn it on in the tab.

Not offered: US options and futures, which Indian residents can't trade through the remittance route, and US
intraday trades, where costs and next-day settlement rule them out at this account size.

"Every liquid stock" leaves out funds and thinly traded stocks. In December 2026 about 1,000 of 3,500 NSE stocks passed,
and they made up 98% of all trading by value. The rest can move a lot between two trades, so a stop or a small
paper fill there would mean little.

The Stocks tab checks the same list by default on paper, and the Options tab can analyse any NSE stock or index with
options. Real money keeps its own short list unless you choose all stocks for it, which needs an authenticator code.

## Setup

It uses the same read-only keys as the stock desk: `UPSTOX_ANALYTICS_TOKEN`, and `ALPACA_API_KEY_ID` with
`ALPACA_API_SECRET_KEY` for the US. `SCANNER_ENABLED=false` turns it off completely.

## How it works

1. **After the close** (30 minutes later) it takes quotes for every listed stock, keeps the most traded ones,
   and reads daily bars in batches of 60 per cycle. A restart carries on where it stopped. An evening that was
   missed is caught up the next time it runs.
2. **In the session** it enters setups at live prices, best-ranked first, and records why any setup was skipped.
3. **Every 15 seconds** it checks open trades. Stops, targets and time limits work even when trading is off,
   halted or locked, and even if another step fails. A stop keeps its starting percentage from the best price
   since the trade opened, so it only moves in the trade's favour. Only the monthly picks' stop stays put, 20% below the purchase price.
   Every trade also closes at its target:

   | Style | Target |
   |---|---|
   | Intraday | 2 times the planned loss |
   | Held for days, and monthly | 5 times the planned loss. With the monthly stop of 20%, that is double the purchase price |
   | Options | 60% of the spread's largest possible profit |

Each style has its own ₹50,000 paper account, so their results can be compared. That is more paper money in
total than the real account would hold.

### Safety
- One setup can open at most one trade, enforced by the database.
- A price older than two minutes never opens or closes a trade. An alert says the stop can't be checked.
- An option spread also needs a trade in both options within two minutes, because an index quote always looks live.
- A holiday that NSE announces during the year is read from Upstox and added to the calendar.
- An entry needs a working audit ledger. An exit doesn't.
- A 30% overnight jump, or a previous close that the exchange has changed by more than 8%, pauses the trade until
  you say whether it was a split or bonus. The second check only works for Indian stocks. When a bonus or split that
  Upstox or Alpaca lists fits the change, the trade is adjusted by itself.
- Index options are sold at 3:10 PM on the last session before expiry day, and stock options a week before expiry. If that
  was missed, they go 15 minutes into the next session. An index spread needs 3 sessions until then to be bought.
- Close to expiry, an option that nobody bids for and that is worth nothing counts as zero, so the trade can still end.
- An option trade that can't be sold before expiry is closed at what the options were worth, from the underlying's
  closing price that day. NSE settles on the last half hour's average, so the real amount can differ a little.
- Each style stops for the day at the daily loss limit, and stops completely at the drawdown limit.
  Monthly picks stop at 45% below their best instead, because they fell 30% to 40% in every version tested.
- The dashboard's emergency kill switch halts the scanner too.

### Costs
Fills are at the ask or bid plus 0.05% for stocks, and at the ask or bid for options. Published Upstox charges
are taken on every order. A stock trade is refused if costs exceed 25% of its planned loss. An option spread is
refused if fees exceed 5% of its maximum loss.

Option margin is an estimate: the debit plus NSE's extreme loss margin on the sold leg (2% of contract value for
an index, 3.5% for a stock). A broker can ask for more. NSE contracts are worth about ₹15 lakh or more, so with
₹50,000 most stock-option spreads are refused, and the tab shows the reason for each one it priced.

### Server load
Tested with made-up data for 1,005 NSE stocks and 1,000 US stocks, with the Stocks tab scanning them too:
- Memory peaked at about 150 MB, so it fits a 1 GB server. The instrument list is read in pieces, because loading it
  whole needed over 200 MB.
- One India evening took about 1,020 Upstox requests over 17 cycles, about 7 minutes. Upstox allows 2,000 in 30
  minutes and 500 a minute. The scanner and the Stocks tab share prices, so nothing is fetched twice.
- Prices come from ordinary requests of up to 250 stocks each, not a live stream, so stream limits don't apply.

## Test results

All results are after costs. Reproduce them with `python -m scripts.scanner_backtest` from `backend/`; the data
isn't in the repository.

The rules for days-long and stock-desk trades were written using prices up to October 2022 (India) and February
2018 (US). Everything after that was unseen. They were run on it once, and not adjusted afterwards, except for monthly momentum (see below).

| Rule | Unseen period | Result | Buy and hold |
|---|---|---|---|
| Monthly momentum, 5 stocks | Nov 2022 to Dec 2026 | +43%, worst fall 37%, 78 trades | +46% (Nifty 50 fund) |
| 20-day high, India, one ₹50,000 position | Nov 2022 to Dec 2026 | −15%, 71 trades | +46% |
| Dip in an uptrend, India, one ₹50,000 position | Nov 2022 to Dec 2026 | −11%, 215 trades | +46% |
| 20-day high, US | Mar 2018 to Dec 2026 | −0.10R a trade, t = −3.5 and −4.3 in the two halves | |
| Dip in an uptrend, US | Mar 2018 to Dec 2026 | −0.05R to −0.07R a trade, t about −2 | |
| Stock desk momentum, India | Nov 2022 to Dec 2026 | −1%, 64 trades | +55% (same 35 stocks) |
| Stock desk breakout, India | Nov 2022 to Dec 2026 | −36%, 56 trades | +55% (same 35 stocks) |

R is the planned loss. The results for a single position don't compound.

The days-long rules above were tested on the 500 most traded stocks, not 1,000.

Trailing stops and targets were checked for the days-long rules in India on about 1,000 stocks, November 2022 to December
2026, with one ₹50,000 position. They still lose, so they stay list only. These weren't tested again for the US.

| Rule | Before | Trailing stop | Trailing stop and target (now used) |
|---|---|---|---|
| 20-day high | −78% | −86% | −86% |
| Dip in an uptrend | +15% | +16% | +12% |

The dip rule's single position was lucky: over all its trades it lost 0.08R a trade in the later half.

**Monthly momentum is a lead, not a proven edge.** A review found that the first result published here, +130% with
2 stocks, came from two trades (CUPID and RVNL). Without those two stocks it lost 38%. It also bought cash funds,
which look strong to this rule because they hardly move, and the live limits would have stopped it early. Funds are
now left out, the position size follows the account, and it stops at a 45% fall instead of ₹10,000.

To see how much depends on luck, the test below starts with ₹50,000 in every month and runs for 36 months:

| Stocks held | Started 2011 to 2019: median (range) | Nifty fund, median | Started Oct 2022 to Nov 2023: median (range) | Nifty fund, median |
|---|---|---|---|---|
| 2 | +72% (−4% to +176%) | +41% | +115% (+46% to +227%) | +32% |
| **5 (default)** | +67% (−2% to +148%) | +41% | +33% (−1% to +65%) | +32% |

- One continuous run with 5 stocks made +43% from Nov 2022 to Dec 2026, against +46% for the fund, and fell 37%.
  Its monthly lead over the fund has t = 0.14. About 2 is the usual bar. With 2 stocks it made +174%, with t = 1.22.
- The default is 5 stocks although 2 did better, because 2 stocks depend on one or two lucky trades. Five also give
  about three times as many trades to judge it by.
- **Trailing the stop makes this rule worse.** The results above are with a stop that stays 20% below the purchase, which is
  what it uses. When the stop trailed 20% below the highest price instead, the same continuous run lost 8% instead of
  making 43%, and the 14 later runs had a median of −10% instead of +33%. Before that, 2011 to October 2022, it made
  +307% instead of +476%.
- **Used now: that fixed stop, and a target of 5 times the planned loss.** The target makes it +26% instead of +43% from
  Nov 2022, and +606% instead of +476% before that. The 14 later runs had a median of +25%, against +32% for the fund.
  With a trailing stop and the same target, it was −4% and +342%.
- Overlapping 36-month runs share most of their trades, so 14 runs are not 14 separate tests.
- Many versions have now been compared on the later period (6 or 12 months, 1 to 10 stocks, with and without funds).
  It is no longer unseen for this rule.
- The data drops stocks a year after they are delisted, which flatters older results.
- The same idea lost to an equal-weight list of liquid US stocks in both periods, so it isn't used there.

**Intraday:** 119 trades in 99 stocks, September 2023 to February 2024. +0.10R a trade in the first half and
−0.01R in the second. That is break-even, on too little data to say more. The rule was picked from 12 versions.

**Options:** 220 Nifty spreads, February 2022 to November 2026, closed the afternoon before expiry and with trailing
stops, as the Scanner trades now. −0.07R a trade in the first half (−₹32,655) and −0.03R in the second (−₹16,306), with
the live limits of ₹5,000 risk and ₹50,000. That is a small loss on average, so this style is worth watching on paper only.

| Version | Trades | First half | Second half |
|---|---|---|---|
| Held to expiry morning, fixed stop (first version) | 293 | −₹30,274 | +₹13,389 |
| Held to expiry morning, trailing stop | 303 | −₹50,534 | +₹24,338 |
| Out the afternoon before, fixed stop | 218 | −₹37,340 | −₹19,544 |
| **Out the afternoon before, trailing stop (now)** | 220 | −₹32,655 | −₹16,306 |

Leaving early avoids the jumps of expiry day and trades that can't be closed. It didn't make more money. The rule was set
before this comparison and wasn't tuned. The data only has the nearest expiry, so days when the Scanner would take the
next week's options are left out. The entry rule was picked from about 24 versions. The
data has no bid or ask, so half a percent either side was assumed. Narrower spreads that risk less money did
clearly worse, because fees are fixed. Stock options were not tested, as no free data was found.

Dividends aren't included on either side. Nothing here predicts future results.

### Data
- India daily to 24 December 2026: [eod2_data](https://github.com/BennyThadikaran/eod2_data), from NSE's daily reports.
- US daily to 11 December 2026: [us_stocks](https://github.com/eshaanmattoo/us_stocks), from Yahoo Finance. Its NYSE list is incomplete.
- Indian 1-minute bars: [NIFTY_500_DATA_OF_1MINUTE](https://github.com/Kaustubh-Rathi/NIFTY_500_DATA_OF_1MINUTE).
- Nifty options: [dhan-nifty-sensex-options-1min](https://github.com/Ved-Aghera-15/dhan-nifty-sensex-options-1min), one
  `NIFTY_<date>.json.gz` per file with series such as `ATM_CALL` and `ATM+1_PUT`.

These are third-party copies and were not checked against the exchanges.

## Limitations
- Only Nifty itself was tested with options. Bonus, split and holiday answers from Upstox and Alpaca were tested with made-up
  answers in the documented format, not with real ones.
- The intraday and days-long results above were measured before their stops trailed. They haven't been repeated.
- The live Upstox and Alpaca connections haven't been tested with real keys. Tests use made-up answers in the
  documented format.
- Alpaca's free quotes come from one exchange (IEX), so US volume ranking is approximate.
- If the opening 15 minutes are missed, there are no intraday trades that day.
- Prices are checked every 15 seconds, so a fast move can close a trade beyond its stop.
- Dividends, rights issues and changes to option contracts after a corporate action aren't handled.
- Events such as results and budgets aren't considered.
- The NSE calendar ends on 31 December 2027.
- Reviews so far were done by other Claude sessions, which can share the same blind spots.
