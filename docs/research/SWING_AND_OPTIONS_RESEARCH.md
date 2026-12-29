# Swing strategies and Nifty debit spreads on ₹50,000

Status: research only, paper mode. Nothing here places orders or changes the
risk validator or live execution. Same-model work, not independently reviewed.
Follows on from `STRATEGY_RESEARCH.md` (intraday study on ₹20,000).

## Short answer

None of the four ideas made money after costs in out-of-sample testing.

* **Swing trades (delivery):** trend pullback and tight-base breakout both
  lost money in walk-forward tests. Short-term mean reversion lost in every
  training window, so the walk-forward rule never traded it. Over the same
  years, simply holding the same 50 stocks made **+₹23,062** on ₹50,000.
* **Nifty debit spreads (same day):** about ₹200 of costs per trade (four
  orders) against a small gross edge. Walk-forward result: **−₹13,719**
  (−₹4,577 even with optimistic slippage).

The best result anywhere was the breakout strategy with parameters picked
in hindsight: +₹18,438 over 5.8 years. That is overfit, not statistically
significant (t = 1.2), and still less than buy-and-hold.

## 1. Data

| Use | Source | Period | Notes |
|---|---|---|---|
| Swing | Public GitHub dataset `Ram9219/NIFTY-50-Stock-Market-Data-2000---2022-` (daily OHLCV, Yahoo-style) | 2012-10-10 to 2022-10-07 | 50 stocks that were in the Nifty 50 in 2022 |
| Options | Public GitHub dataset `Ved-Aghera-15/dhan-nifty-sensex-options-1min`, release `data-v1`, 2023 and 2024 files (SHA-256 checked) | 2023-01-02 to 2025-01-01, 493 sessions | 1-minute Nifty option candles, ATM±10 strikes, nearest expiry, collected from the DhanHQ API |

Both are third-party and unverified. Neither is committed here.

Known biases:

* **Survivorship:** the swing universe is the 2022 Nifty 50, so stocks that
  dropped out of the index are missing. This flatters both the strategies and
  the buy-and-hold benchmark.
* Overnight gaps over 25% are treated as corporate actions or data errors, and
  trades spanning them are dropped (2 such days: ADANIENT 2015, HDFC 2015).
* The option files don't state each contract's expiry, so only same-day
  spreads could be tested. Multi-day spreads weren't tested.

## 2. Costs

Upstox rates as checked on 2026-12-17 (`app/research/costs.py`,
`app/research/options.py`).

**Equity delivery (CNC):** ₹20 brokerage per order, 0.1% STT on buy and sell,
0.015% stamp duty on buy, NSE 0.00307%, ₹20 DP charge on sell, 18% GST, plus
3 bps slippage per fill.

| Position size | Round trip cost | As % of position |
|---|---|---|
| ₹10,000 | ₹99 | 0.99% |
| ₹17,000 | ₹119 | 0.70% |
| ₹25,000 | ₹141 | 0.57% |
| ₹50,000 | ₹212 | 0.42% |

As a sensitivity check, the same trades were re-costed with ₹0 delivery
brokerage, keeping STT and DP charges. That is hypothetical, not any broker's
quoted rate.

**Tax:** swing profits on shares held under 12 months are short-term capital
gains, taxed at 20% (`after_stcg_tax_net` in the JSON). With no profits,
there was nothing to tax.

**Nifty options:** ₹20 per order, 0.15% STT on sold premium, NSE 0.03553% on
premium, 0.003% stamp duty on buy, 18% GST. Lot size is 65 (from 2025-12-30).
Base slippage per leg is max(₹0.10, 0.5% of premium). The optimistic variant
uses max(₹0.05, 0.1%). A debit spread has four orders (two to open, two to
close), so brokerage alone is ₹80 + GST per trade.

## 3. Swing strategies

All signals use the day's close. Entry is at the next day's open, long only.
Stops gapped through fill at the open. If one day touches both the stop and
the target, the stop is assumed first.

1. **Trend pullback:** close above a rising 50-day average with the 20-day
   above the 50-day. The day's low touches the 20-day average and it closes
   above it as an up day. Stop is the 5-day low minus 0.5 to 1 ATR. Target is
   1.5R to 3R. Maximum hold is 5 or 10 days.
2. **Tight-base breakout:** close above the prior 20 or 40-day high, with
   that base no wider than 8 to 12% of price. Volume is at least 1.5× its
   20-day average, and price is above the 200-day average. Stop is the higher
   of the base low or 2 ATR. Target is 2R or 3R. Maximum hold is 10 or 20 days.
3. **Short-term mean reversion:** above the 200-day average, 2-day RSI under
   5 or 10, after 2 or 3 down closes. Exit at the next open once the close
   recovers above the 5-day average. Stop is 2 or 3 ATR. Maximum hold is 3 or
   5 days.

Account rules on ₹50,000 (cash, no leverage, one position per stock):

| Profile | Risk/trade | Max positions | Max position | Min order | Cost gate |
|---|---|---|---|---|---|
| `three_positions` | ₹500 (1%) | 3 | ₹17,000 | ₹5,000 | target ≥ 3× cost |
| `two_large_positions` | ₹1,000 (2%) | 2 | ₹25,000 | ₹15,000 | target ≥ 3× cost |

**Walk-forward:** parameters are chosen on the previous 3 calendar years and
traded on the next unseen year, for 2017 to 2022 (2022 runs to October). A
year is skipped if the chosen parameters lost money in training.

### Results, out of sample (2017 to Oct 2022, about 5.8 years)

| Strategy | Profile | Trades | Win rate | Net per trade | Net total | Max drawdown | Gross before costs | With ₹0 brokerage |
|---|---|---|---|---|---|---|---|---|
| Trend pullback | three_positions | 0 (lost in every training window) | | | ₹0 | | | |
| Trend pullback | two_large_positions | 174 | 40% | −₹91 | **−₹15,874** | −₹29,081 | +₹6,503 | −₹7,661 |
| Base breakout | three_positions | 143 | 36% | −₹107 | **−₹15,343** | −₹15,343 | −₹562 | −₹8,593 |
| Base breakout | two_large_positions | 147 | 42% | −₹67 | **−₹9,859** | −₹14,811 | +₹9,183 | −₹2,921 |
| Mean reversion | both | 0 (lost in every training window) | | | ₹0 | | | |
| **Buy-and-hold, same 50 stocks** | equal weight | | | | **+₹23,062** | | | |

Buy-and-hold by year: 2017 +₹11,167, 2018 −₹2,660, 2019 +₹507,
2020 +₹2,436, 2021 +₹11,510, 2022 (to Oct) +₹103.

### Best parameters in hindsight (optimistic upper bound)

| Strategy | Profile | Trades | Net total | Costs | t-stat |
|---|---|---|---|---|---|
| Trend pullback | three_positions | 476 | −₹27,940 | ₹45,519 | −3.0 |
| Trend pullback | two_large_positions | 393 | −₹14,398 | ₹51,473 | −0.8 |
| Base breakout | three_positions | 195 | +₹3,718 | ₹20,209 | 0.4 |
| Base breakout | two_large_positions | 139 | +₹18,438 | ₹18,332 | 1.2 |
| Mean reversion | three_positions | 462 | −₹31,292 | ₹41,901 | −7.4 |
| Mean reversion | two_large_positions | 197 | −₹14,436 | ₹23,847 | −2.5 |

Takeaways:

* Larger, fewer positions consistently did better, because the flat ₹20
  brokerage and ₹20 DP charge are a smaller share of a bigger order.
* The breakout strategy has some gross edge, but costs took about all of it.
  Even with ₹0 brokerage, it lost money out of sample.
* Mean reversion had a 42 to 51% win rate and lost money anyway. Its bounces
  are too small to pay roughly 0.6% in round-trip costs.

## 4. Nifty debit spreads (same day)

**Rule:** after the first 15 or 30 minutes, the first time Nifty spot breaks
the opening range (up to 12:15), buy the ATM option in that direction and
sell the option 2 or 4 strikes (100 or 200 points) further out. That is a
bull call spread on an upside break and a bear put spread on a downside
break. The trade exits at +50% or +100% of the debit, at −30% or −50% of the
debit, or at 15:15. Strikes are rebuilt from the rolling series minute by
minute, and a trade is skipped if either leg is missing. Size is one lot
(65). The average debit was about ₹2,600 to ₹4,500, which is also the most a
single trade can lose.

**Walk-forward:** choose from 16 parameter sets on the previous 6 months
(at least 30 trades), trade the next month only if training was profitable.

| Slippage | OOS trades | Win rate | Net per trade | Net total | Max drawdown | Gross before costs | Costs |
|---|---|---|---|---|---|---|---|
| Base (0.5% per leg) | 124 | 40% | −₹111 | **−₹13,719** | −₹28,720 | +₹15,314 | ₹29,033 |
| Optimistic (0.1% per leg) | 224 | 40% | −₹20 | **−₹4,577** | −₹23,639 | +₹28,155 | ₹32,731 |

Over the full two years, all 16 parameter sets lost money at base costs.
Trading every signal day, the best set lost ₹88,884, or ₹54,716 with
optimistic slippage. A drawdown of ₹24k to ₹29k is half of the ₹50,000 account.

## 5. What this means

1. On this data, none of the "fewer, bigger trades" ideas beat simply holding
   the same stocks. Over these years, a buy-and-hold or index-fund approach
   would have done better than every strategy tested.
2. Costs are the main obstacle. At ₹50k, a delivery round trip costs 0.4% to
   1% and an option spread about ₹200. A strategy needs a gross edge several
   times larger than that, and none here had it.
3. Keep Trabot in paper mode. If you want to keep researching, the most
   promising lead is base breakout with large positions and low-brokerage
   delivery. Test it on newer data, with a survivorship-free universe, before
   paper trading it.

## 6. Reproduce

```bash
cd backend
pip install -r requirements-research.txt
python -m scripts.run_swing_research --data /path/to/daily_csvs --out ../docs/swing_results.json
python -m scripts.run_options_research --data /path/to/rolling --out ../docs/options_results.json
python -m pytest -q tests/test_research_swing_options.py
```

The swing study runs in about 15 seconds. The options study takes about 3
minutes for two years of files.

## 7. Limits

* Swing data ends in October 2022 and is limited to large caps. Newer data
  from the broker's historical API would be the best next step.
* The drawdown figures use closed-trade equity. Mark-to-market drawdowns on
  open swing positions would be somewhat larger.
* Options: same-day only, a single breakout signal, and only nearest-expiry
  contracts. It doesn't model margin or the extra cost of the short leg on
  expiry days.
* The STCG figure is a per-year approximation. Actual tax depends on
  set-offs and the full year.
