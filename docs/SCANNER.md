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
| Reviewed monthly, India | The 200 most traded NSE stocks | Twelve-month momentum. Holds the best 2, and keeps a stock while it ranks in the top 20. | Allowed |
| Options, India | Every NSE index and stock with listed options | One-lot debit spread with the 20-day trend | Allowed |

Paper trading as a whole starts switched off. Turn it on in the tab.

Not offered: US options and futures, which Indian residents can't trade through the remittance route, and US
intraday trades, where costs and next-day settlement rule them out at this account size.

"Every liquid stock" leaves out only thinly traded ones. In December 2026 about 1,000 of 3,500 NSE stocks passed,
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
   halted or locked, and even if another step fails.

Each style has its own ₹50,000 paper account, so their results can be compared. That is more paper money in
total than the real account would hold.

### Safety
- One setup can open at most one trade, enforced by the database.
- A price older than two minutes never opens or closes a trade. An alert says the stop can't be checked.
- An entry needs a working audit ledger. An exit doesn't.
- A 30% overnight jump pauses the trade until you say whether it was a split.
- Each style stops for the day at the daily loss limit, and stops completely at the drawdown limit.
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
2018 (US). Everything after that was unseen. They were run on it once, and not adjusted afterwards.

| Rule | Unseen period | Result | Buy and hold |
|---|---|---|---|
| Monthly momentum, 2 stocks | Nov 2022 to Dec 2026 | **+130%**, worst fall 39%, 24 trades. Holding 1, 3 or 4 stocks instead: +14% to +58% | +46% (Nifty 50 fund) |
| 20-day high, India, one ₹50,000 position | Nov 2022 to Dec 2026 | −15%, 71 trades | +46% |
| Dip in an uptrend, India, one ₹50,000 position | Nov 2022 to Dec 2026 | −11%, 215 trades | +46% |
| 20-day high, US | Mar 2018 to Dec 2026 | −0.10R a trade, t = −3.5 and −4.3 in the two halves | |
| Dip in an uptrend, US | Mar 2018 to Dec 2026 | −0.05R to −0.07R a trade, t about −2 | |
| Stock desk momentum, India | Nov 2022 to Dec 2026 | −1%, 64 trades | +55% (same 35 stocks) |
| Stock desk breakout, India | Nov 2022 to Dec 2026 | −36%, 56 trades | +55% (same 35 stocks) |

R is the planned loss. The results for a single position don't compound.

The days-long rules above were tested on the 500 most traded stocks, not 1,000.

**Monthly momentum is a lead, not a proven edge.**
- Its monthly lead over the fund has t = 0.93. About 2 is the usual bar.
- Four versions were compared (6 or 12 months, 2 or 5 stocks). Both 6-month versions lost to the fund in both
  periods. The 12-month version was chosen because it did best before November 2022, but the later results were
  on screen at the same time, so that period is not perfectly clean.
- The default holds 2 stocks, which did best of the four settings below. Expect something nearer the others. A
  spread that wide is a sign of luck.

  | Stocks held | 2011 to Oct 2022 (fund: +259%) | Unseen, Nov 2022 to Dec 2026 (fund: +46%) | Worst fall, unseen | Trades, unseen | t, unseen |
  |---|---|---|---|---|---|
  | 1 | +298% | +14% | 26% | 12 | −0.29 |
  | **2 (default)** | +553% | +130% | 39% | 24 | 0.93 |
  | 3 | +503% | +55% | 39% | 42 | 0.29 |
  | 4 | +462% | +58% | 29% | 57 | 0.31 |

- The worst fall before November 2022 was 47%. The data drops stocks a year after they are delisted, which
  flatters older results.
- The default ₹10,000 drawdown limit would have stopped it during falls that size.
- The same idea lost to an equal-weight list of liquid US stocks in both periods, so it isn't used there.

**Intraday:** 119 trades in 99 stocks, September 2023 to February 2024. +0.10R a trade in the first half and
−0.01R in the second. That is break-even, on too little data to say more. The rule was picked from 12 versions.

**Options:** 297 Nifty spreads, February 2022 to November 2026. −0.05R a trade in the first half (−₹35,813) and
+0.05R in the second (+₹33,998). Break-even, with large swings. The rule was picked from about 24 versions. The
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
- The live Upstox and Alpaca connections haven't been tested with real keys. Tests use made-up answers in the
  documented format.
- Alpaca's free quotes come from one exchange (IEX), so US volume ranking is approximate.
- If the opening 15 minutes are missed, there are no intraday trades that day.
- Prices are checked every 15 seconds, so a fast move can close a trade beyond its stop.
- Dividends, rights issues and changes to option contracts after a corporate action aren't handled.
- Events such as results and budgets aren't considered.
- The NSE calendar ends on 31 December 2027.
- There has been no independent review.
