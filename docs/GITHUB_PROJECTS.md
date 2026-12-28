# GitHub projects reviewed for Trabot

Checked on 2026-12-28. "Proven" here means two different things: well-tested software, or a strategy with evidence that it makes money. Stars only hint at the first.

**No reviewed project comes with evidence of a strategy that beats buy-and-hold after costs.** So no strategy was merged.

## Used

Both are test-only. Nothing new is installed on the server or runs beside broker keys.

| Project | Licence | Stars | What it does here |
|---|---|---|---|
| [pandas_market_calendars](https://github.com/rsheftel/pandas_market_calendars) 5.7.3 | MIT | 1,027 | Checks our NSE and NYSE holidays and hours. All 1,009 sessions match, including open and close times |
| [QuantStats](https://github.com/ranaroussi/quantstats) 0.0.86 | Apache-2.0 | 8,160 | Checks the maths behind the "Is it beating buy-and-hold?" score. No QuantStats code is copied |

## Left out

| Project | Licence | Why |
|---|---|---|
| [trader-skill](https://github.com/Jakeschincariol/trader-skill) | MIT | US only and built for manual use, with no performance evidence. Its cash buffer and SEC filing check are reasonable later additions |
| [NautilusTrader](https://github.com/nautechsystems/nautilus_trader), [LEAN](https://github.com/QuantConnect/Lean) | LGPL-3.0, Apache-2.0 | Mature engines, but adopting one means rewriting the desk |
| [OpenAlgo](https://github.com/marketcalls/openalgo) | AGPL-3.0 | Indian broker gateway. A second server holding broker keys, for one broker we already reach directly |
| [Freqtrade](https://github.com/freqtrade/freqtrade) | GPL-3.0 | Built for crypto |
| [backtesting.py](https://github.com/kernc/backtesting.py), [vectorbt](https://github.com/polakowo/vectorbt), [Backtrader](https://github.com/mementum/backtrader) | AGPL-3.0, non-standard, GPL-3.0 | We already have a backtest that shares its rules with the desk. Backtrader's last push was in August 2024 |
| [TradingAgents](https://github.com/TauricResearch/TradingAgents), [ai-hedge-fund](https://github.com/virattt/ai-hedge-fund) | Apache-2.0, MIT | The most starred, but popularity isn't profit. A [wider, longer test](https://arxiv.org/html/2505.07078v5) of two similar AI strategies found their reported advantages "deteriorate significantly" |
| [Qlib](https://github.com/microsoft/qlib), [FinRL](https://github.com/AI4Finance-Foundation/FinRL) | MIT | Machine-learning research kits. They need far more data and computing than the free server has |
| [NseIndiaApi](https://github.com/BennyThadikaran/NseIndiaApi) | GPL-3.0 | Unofficial NSE website client, so it can break without notice |
| [edgartools](https://github.com/dgunning/edgartools) | MIT | Good SEC filings library, but heavy for the 2 GB server. First choice if US earnings checks are added |
| [vectorbt-backtesting-skills](https://github.com/marketcalls/vectorbt-backtesting-skills) | None found | No licence, so its code can't be reused |

Licences and maintenance were checked for every project. Source code was read only in part, and only for QuantStats and trader-skill.

## Strategy evidence

- Backtests are weak evidence. Across [888 Quantopian strategies](https://quantpedia.com/quantopians-academic-paper-about-in-vs-out-of-sample-performance-of-trading-alg/), the backtest Sharpe ratio explained under 2.5% of later results.
- The best-supported idea found is an index, not a repository. [Nifty200 Momentum 30](https://www.niftyindices.com/docs/default-source/indices/nifty200-momentum-30/momentum-strategy-whitepaper_2026.pdf) returned 18.2% a year against 14.4% for the Nifty 200 over five years to February 2026, all after its [launch in August 2020](https://www.niftyindices.com/Factsheet/Factsheet_Nifty200_Momentum30.pdf). It holds 30 stocks, its history includes a 68% fall, and index figures leave out fund costs. Index funds track it. Trabot's Momentum strategy holds two stocks with stops, so this isn't evidence for it.
