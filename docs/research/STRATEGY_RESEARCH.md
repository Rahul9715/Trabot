# Cost-aware strategy research: many small trades on ₹20,000

Status: research only, paper mode. Nothing here places orders, changes the
risk validator or touches live execution. Same-model work: these results have
not been independently reviewed.

## Question

Can a ₹20,000 account make many small profits a day on NSE equities **after**
brokerage, taxes, exchange fees and slippage?

## Short answer

Not with the three intraday strategies tested here. On six months of real
1-minute data, every strategy had a gross edge close to zero, and costs were
several times larger than that edge. The "many small trades" setup lost money
in every training window, so the walk-forward test refused to trade it at all.
The only variant that was positive out of sample (trend pullback, fewer and
larger trades) made ₹1,211 over about three months, which is not statistically
different from zero, and it turned negative when the stock universe or the
training window changed. **No strategy here should be trusted with real money.**

The structural reason: costs are mostly a fixed percentage of the order value,
so a small target means costs eat a large share of every win.

## 1. Cost model

Rates are Upstox's published equity charges, checked on 2026-12-17
(<https://upstox.com/brokerage-charges/>). They live in
`backend/app/research/costs.py` as dated, editable schedules.

| Charge (intraday equity, MIS) | Rate |
|---|---|
| Brokerage | ₹20 or 0.1% per executed order, whichever is lower |
| STT | 0.025% on the sell side |
| NSE transaction charge | 0.00307% each side (from 2026-03-01) |
| SEBI fee | ₹10 per crore each side |
| Stamp duty | 0.003% on the buy side |
| IPFT | ₹0.01 per crore |
| GST | 18% on brokerage + exchange charge + SEBI fee + IPFT |
| Slippage (model) | max(1 tick, 2 bps) per fill, against the trader |

Delivery (CNC) uses ₹20 brokerage, 0.1% STT on both sides, 0.015% stamp duty
and a ₹20 DP charge on sells.

Income tax is not deducted per trade. Intraday equity profit is speculative
business income taxed at the person's slab rate on the year's total, so apply
your slab to the yearly net (`metrics.after_income_tax`).

### What a round trip costs

Price ₹500, buy and sell at the same price, 2 bps slippage:

| Order value | Charges | Slippage | Move needed just to break even |
|---|---|---|---|
| ₹5,000 | ₹13.57 | ₹2 | 0.31% |
| ₹10,000 | ₹27.15 | ₹4 | 0.31% |
| ₹20,000 | ₹54.29 | ₹8 | 0.31% |
| ₹50,000 | ₹64.94 | ₹20 | 0.17% |
| ₹1,00,000 (5x MIS on ₹20k) | ₹82.68 | ₹40 | 0.12% |
| ₹20,000 delivery (CNC) | ₹115.30 | ₹8 | 0.62% |

Below ₹20,000 per order the 0.1% brokerage applies, so the break-even move is
flat at about 0.31%. A "small profit" target of 0.2% on a ₹20k order loses
money even when it hits.

## 2. Data

* Source: public GitHub repository `Kaustubh-Rathi/NIFTY_500_DATA_OF_1MINUTE`
  (1-minute OHLCV bars for 99 NSE stocks). It is third-party data with no
  stated provenance; it was checked for malformed bars (high < low, out of
  session) and 5,938 rows were dropped. It is not committed here.
* Period: 2023-08-07 to 2024-02-12, 128 trading days. That is short and was a
  mostly rising market, so results may not carry over to other conditions.
* Universe: the 30 most liquid stocks priced ₹50 to ₹5,000, ranked on August
  2023 turnover only, so later test months did not influence the choice.
* No bid/ask data, so spread is modelled through slippage.

## 3. Strategies

All signals use only bars that have closed; fills happen at the next bar's
open. Exits: fixed stop and target; if one bar touches both, the stop is
assumed first; gap-throughs fill at the open; everything is squared off at
15:15.

1. **Opening-range breakout** (`orb`): break of the first 15 or 30 minutes'
   range on above-average volume; stop at the range midpoint; target at 1R to 3R.
2. **VWAP reversion** (`vwap_reversion`): price stretched 2 to 3 standard
   deviations from VWAP with a reversal candle; target back toward VWAP.
3. **Trend pullback** (`trend_pullback`): 20/50 EMA trend agreeing with
   price vs VWAP, entry on a pullback to the 20 EMA; stop below the recent swing.

The smarter parts are in the account layer (`simulator.run_portfolio`):

* **Cost gate**: a trade is skipped unless its target profit is at least N
  times its estimated round-trip cost at the planned size.
* **Risk-based sizing**: quantity = risk per trade / stop distance, capped
  at capital × 5 (MIS margin).
* One position at a time, a daily trade cap and a daily loss cap that only
  counts closed trades (as a live cap would).
* **Walk-forward stand-aside**: parameters are chosen on the previous two
  months and traded on the next unseen month, and only if they made money
  in training. Otherwise that month is not traded.

Two account profiles were tested:

| Profile | Risk per trade | Max trades/day | Daily loss cap | Cost gate |
|---|---|---|---|---|
| `small_scalp` (the requested idea) | ₹100 | 5 | ₹300 | target ≥ 2× cost |
| `wider` | ₹200 | 2 | ₹400 | target ≥ 4× cost |

## 4. Results

All figures are net of all charges and 2 bps slippage, on ₹20,000 capital.
Out-of-sample (OOS) months are October 2023 to February 2024 (about 90
trading days). Full numbers are in `docs/research/research_results.json`.

### Walk-forward, out of sample

| Strategy | Profile | Trades | Win rate | Net expectancy / trade | Net total | Max drawdown | Gross (before any cost) | t-stat |
|---|---|---|---|---|---|---|---|---|
| ORB | small_scalp | 0 (lost in every training window) | | | ₹0 | | | |
| ORB | wider | 31 | 23% | −₹129 | −₹3,988 | −₹4,070 | −₹1,811 | −3.0 |
| VWAP reversion | small_scalp | 0 (lost in every training window) | | | ₹0 | | | |
| VWAP reversion | wider | 11 | 55% | −₹4 | −₹41 | −₹493 | +₹584 | −0.05 |
| Trend pullback | small_scalp | 0 (lost in every training window) | | | ₹0 | | | |
| Trend pullback | wider | 55 | 58% | +₹22 | +₹1,211 | −₹1,078 | +₹4,789 | 0.70 |

### Best parameters chosen with hindsight over the whole period

This is the optimistic, overfit upper bound. Even picking the best settings
after seeing all the data, the small-trade profile lost money in every case.

| Strategy | Profile | Trades | Win rate | Net total | Gross | Costs |
|---|---|---|---|---|---|---|
| ORB | small_scalp | 188 | 33% | −₹5,696 | +₹1,789 | ₹7,485 |
| VWAP reversion | small_scalp | 202 | 58% | −₹4,457 | +₹730 | ₹5,187 |
| Trend pullback | small_scalp | 293 | 44% | −₹13,627 | +₹3,360 | ₹16,987 |
| Trend pullback | wider | 106 | 49% | −₹2,323 | +₹4,738 | ₹7,061 |

Note the VWAP small_scalp row: a 58% win rate and still a large loss. Win
rate on its own says nothing about profitability after costs.

### Robustness of the one positive result

Trend pullback, `wider` profile, re-run with other universe sizes and
training-window lengths:

| Universe | Train months | OOS trades | Net total | t-stat |
|---|---|---|---|---|
| 20 | 1 | 62 | −₹6,539 | −2.99 |
| 20 | 2 | 16 | −₹1,185 | −1.22 |
| 20 | 3 | 0 | ₹0 | |
| 30 | 1 | 91 | −₹1,033 | −0.45 |
| **30** | **2** | **55** | **+₹1,211** | **0.70** |
| 30 | 3 | 33 | +₹121 | 0.09 |
| 50 | 1 | 62 | −₹2,564 | −1.40 |
| 50 | 2 | 30 | −₹1,088 | −0.81 |
| 50 | 3 | 0 | ₹0 | |

Seven of nine variants were flat or negative. The +₹1,211 result is most
likely luck in the chosen settings, not an edge.

## 5. What this means for a ₹20,000 account

1. **Many small trades is the most expensive way to trade.** Each intraday
   round trip costs about 0.12% to 0.31% of the order value before any profit.
   With ₹20k, small targets need either 5x leverage (bigger losses too) or a
   strategy whose average move is several times the cost. None tested here
   had that.
2. **Fewer, larger trades are less bad.** Every strategy's results improved
   when risk per trade went up and the trade count went down. That is the
   direction to keep researching.
3. **Stand aside is a valid output.** The walk-forward rule that refuses to
   trade a losing setup saved the full loss in the small-trade profile.
4. **Do not go live on any of this.** Paper-trade a candidate for at least
   several months and compare paper fills against this model before risking
   money.

## 6. Reproduce

```bash
cd backend
pip install -r requirements-research.txt
python -m scripts.run_strategy_research --data /path/to/1min_folder --out ../docs/research_results.json --robustness
python -m pytest -q tests/test_research.py
```

Runtime was about 14 minutes for 99 symbols on the machine that produced the committed results.

## 7. Limits and next steps

* Six months of data from one market regime. More history, ideally from the
  broker's own historical API, is the most valuable next step.
* No order-book data: real slippage on 1-minute breakouts can be worse than
  2 bps. Paper fills from the live feed should be used to calibrate it.
* Options buying and index futures were not tested (no data here, and one
  NIFTY futures lot needs far more margin than ₹20k).
* Untested ideas worth a look: multi-day swing trades in delivery (fewer
  trades, larger moves), and only trading on days with high expected range.
* The cost model could feed a pre-trade check in the risk validator (reject
  a signal whose target does not clear N× cost). That file is being changed in
  another piece of work, so it was left alone here.
