# Stock desk: Indian and US stocks

Paper trading is the default. Real orders are a separate switch with its own books: see [LIVE_TRADING.md](LIVE_TRADING.md).

**The strategies aren't proven.** In backtests neither beat simply holding the same stocks, and both lost money in India from 2018 to 2022. Use the desk to collect paper results, not as a reason to fund an account.

## Set up

1. **Indian prices:** in Upstox Developer Apps, open **Analytics**, generate a token and set `UPSTOX_ANALYTICS_TOKEN` in `backend/.env`. It is read-only and lasts one year, so there is no daily login. ([Upstox docs](https://upstox.com/developer/api-documentation/analytics-token/))
2. **US prices:** create a free paper-only [Alpaca](https://docs.alpaca.markets/us/docs/paper-trading) account with an email address and set `ALPACA_API_KEY_ID` and `ALPACA_API_SECRET_KEY`.
3. Restart the backend, open the **Stocks** tab and choose **Turn on**.

USD/INR comes from [Frankfurter](https://frankfurter.dev/) and needs no key.

## What it does each day

| When | What happens |
|---|---|
| 30 minutes after a market closes | Loads completed daily bars, raises trailing stops, marks rule exits, and proposes trades for the next session |
| 5 to 60 minutes after the next open | Fills approved trades if the live price is at or below the limit |
| All session, about every 15 seconds | Raises trailing stops, and checks stops, targets and loss limits against live prices |

**Indian prices in the evening:** Upstox adds a day's candle early the next morning. Until then, Trabot uses the finished session's open, high, low, last price and volume from Upstox's quotes. The last price can differ slightly from the official close, and the official candle replaces it at the next evening's check. If a stock's previous close doesn't match its last candle, as after a bonus issue, its price for the day stays missing. If you hold that stock, the check waits for the official candle.

In **approval** mode you approve each trade. In **automatic** mode the desk approves its own trades within your limits. On paper, switching to automatic also approves trades that are already waiting. With real money, those still need your approval. If you change limits, the quantities of waiting trades follow at the next check, but in approval mode they never grow past what you approved. If a scan can't get complete prices, it retries every 15 minutes. After 60 minutes, unfilled trades expire.

**Strategies** (long only, daily bars):
- **Momentum leaders:** up over six months, above the 50-day and 200-day averages, ranked by gain per unit of volatility. Exits below the 100-day average or at the stop.
- **Trend breakout:** closes above the 55-day high on at least 1.3 times normal volume, above the 200-day average.
- **Steady climbers:** the calmest stocks that rose at least 5% in six months. Wider stops, and the same exit as Momentum.
- **Dip in an uptrend:** a sharp two-day fall in a stock above its 200-day average. Sells on the bounce, or after 10 sessions.
- **Quiet base breakout:** a 20-day high after a spell of unusually small daily moves. Exits below the 50-day average.
- **Big move on heavy volume:** up at least 4% on three times its usual volume, closing near the high. Sells after 40 sessions at the latest.

- **Nifty 50 fund** (India, paper only): holds NIFTYBEES, a fund that owns the whole Nifty 50, for as long as it is chosen. Also in weak markets. Its stop is 20% below its highest price since the purchase, and it has no target.

None of the stock strategies beat cash after costs on past prices ([STRATEGY_SELECTION.md](STRATEGY_SELECTION.md)).

**Which strategy:** every evening each strategy puts forward its best trade. By default Trabot only trades the strategies that qualified for the month, best first, or stays in cash when none has a good enough record. See [STRATEGY_SELECTION.md](STRATEGY_SELECTION.md).

**Stocks to check:** paper trading checks every liquid stock by default (about 1,000 in each market), using the list and prices the [Scanner](SCANNER.md) reads each evening. You can choose your own list of up to 100 instead. Real money starts with your own list.

**Stop and target:** the stop starts 3.5 ATR (usual daily moves) below the purchase price, or 5 for Steady climbers. It keeps that percentage below the highest price since the purchase, so it only moves up. A position is also sold at its target, a gain of 5 times the planned loss. [How this compares with the earlier stops](#trailing-stops-and-targets-compared).

New trades need at least half the watchlist to be above its 200-day average.

## Default limits (₹50,000)

| | India | US |
|---|---|---|
| Capital | ₹25,000 | ₹25,000 |
| Risk per trade | ₹500 | ₹1,000 |
| Daily loss limit | ₹1,000 | ₹1,500 |
| Open positions | 2 | 1 |

All are editable in the Stocks tab and on the Dashboard. These are the built-in values. The Dashboard's **Reset to defaults** uses the setup for ₹30,000 in total instead, and a new installation starts with it. You can save up to five setups of your own there. After a ₹5,000 fall from the best trading result, real money halts, while paper money only warns and goes on. Changes in the dollar rate don't count towards it, and the Dashboard shows them on their own line. A trade is skipped if its round-trip cost exceeds 25% of the amount at risk. At ₹500 of risk that rule blocked every US trade in the backtest, because the US brokerage minimum is $1 per order. That's why the US default is ₹1,000 and one position.

### Stop-loss controls (Dashboard tab)

- **Maximum stop-loss** is 20% below the highest price since the purchase by default, and can be 1% to 50%. The stop is the strategy's own or this maximum, whichever is closer.
- **Target** is 5 times the planned loss by default. 0 means no target, otherwise it must be at least 1. A change applies to new trades.
- A changed maximum also applies to open positions, so lowering it can sell one at the next price.
- At 20% it rarely matters: in the India backtest from November 2022 to December 2026 it changed no trade. The strategies' own stops were closer.
- A maximum closer than the strategy's stop also changes the size of new trades, because risk per trade stays the same in rupees. Very low values make most trades fail the cost check.
- **Turn off for this session** stops all stop-loss sales until 8 AM India time, which covers the India day and the US night after it. Then stops come back on, and a position already past its stop is sold at the next live price. Rule exits, selling by hand, loss limits and halts keep working.
- Paper and real money have separate settings. Real Indian positions also have their stop and target [at Upstox](LIVE_TRADING.md#stops-and-targets-held-at-upstox-india).

A stop limits a loss, it doesn't cap it. If a stock gaps below its stop, the sale fills at the lower price.

### Trailing stops and targets compared

Average of the six strategies' try-outs after costs, on every stock that was liquid on the day. Each is a sum on a fixed amount of money, so it can pass −100%.

| Stop and target | India 2011 to Oct 2022 | India Nov 2022 to Dec 2026 | US 2011 to Feb 2018 | US Mar 2018 to Dec 2026 |
|---|---|---|---|---|
| Before: starts at 2.5 ATR, trails by 3.5 ATR | −62% | −28% | −75% | −99% |
| Starts at 2.5 ATR and keeps that percentage | −119% | −49% | −104% | −133% |
| Starts at 3.5 ATR and keeps that percentage, no target | −67% | −24% | −79% | −98% |
| **The same with a target of 5 times the planned loss (now used)** | −72% | −29% | −79% | −97% |
| The same with a target of 3 times | −73% | −32% | −81% | −98% |

- Keeping the old starting stop made results much worse, because it sold rising stocks too early. So a trade now starts with the distance the old stop trailed at. It risks the same rupees, with fewer shares.
- The version now used did about as well as before since 2022 in India and 2018 in the US, and somewhat worse in the earlier years.
- A target did not help overall. It is there so that Upstox can hold one, and set far away so that it seldom cuts a gain short.
- Every version loses money on average, so none of this is an edge. Trabot's automatic choice stays in cash with the new stops too.
- Daily prices don't show whether a day's high came before its low. Assuming the worse order on falling days changed the averages by 3 points or less.

## Design

```text
Upstox (India) ─┐
Alpaca (US) ────┼─> data.py ─> engine.py ─> store.py (SQLite) ─> api.py ─> Stocks tab
Frankfurter FX ─┘                 │
        markets.py  strategies.py  sizing.py  costs.py   (pure rules, shared with backtest.py)
```

| Risk | What the desk does |
|---|---|
| Crash or restart | Each state change is one database transaction. On start, positions and cash are checked against the fill history, and a mismatch halts the desk and shows an alert, on paper too |
| Same signal traded twice | Unique key per market, stock and signal day |
| Two copies running | A 90-second lease lets one process trade |
| One market's data fails | Markets run separately, and a failed scan can't stop stop-loss checks |
| Old or missing price | No fill. An unprotected position raises an alert |
| Split mistaken for a crash | A move over 30%, or a previous close the exchange changed by more than 8% (India only, as in a bonus issue), pauses the position until you confirm the ratio. If a listed bonus or split fits the change, a paper position is adjusted by itself, and a real one shows the ratio to confirm |
| Holiday announced late | NSE's list is read four times a day through Upstox and added to the calendar. The US has only the built-in calendar and the age of prices |
| Audit ledger fails | No new entries. Exits still run and raise an alert |
| Unknown trading calendar | Fails closed |

Turning the desk off, a halt or a loss lock stops new entries only. Exits keep running while the backend is running and has prices.

## Backtest

Same rules, sizing, costs and 5 bps slippage per fill as the desk. Signals use the close and fill at the next open. The rules were set once and not tuned. "Hold" is the equal-weight return of the same stocks before costs.

| Market and settings | Strategy | Period | Trades | Win rate | Return | Max drawdown | Hold |
|---|---|---|---|---|---|---|---|
| India, ₹25,000, ₹500 risk, 2 positions | Momentum | Oct 2013 to Dec 2017 | 54 | 44% | +56.5% | 11.2% | +186.4% |
| | Momentum | Jan 2018 to Oct 2022 | 76 | 29% | **−27.2%** | 29.3% | +84.7% |
| | Breakout | Oct 2013 to Dec 2017 | 49 | 31% | +12.3% | 22.9% | +186.4% |
| | Breakout | Jan 2018 to Oct 2022 | 64 | 23% | **−22.2%** | 30.5% | +84.7% |
| US, $263, $10.50 risk, 1 position | Momentum | Dec 2013 to Dec 2015 | 13 | 54% | +8.9% | 21.7% | +12.0% |
| | Momentum | Jan 2016 to Feb 2018 | 7 | 57% | +24.3% | 15.0% | +40.4% |
| | Breakout | Dec 2013 to Dec 2015 | 11 | 46% | +0.2% | 25.4% | +12.0% |
| | Breakout | Jan 2016 to Feb 2018 | 9 | 33% | −0.7% | 18.3% | +40.4% |

No result is statistically significant (every t-statistic is between −1.4 and 1.7). The US runs have too few trades to conclude anything.

**Data:** India is `Ram9219/NIFTY-50-Stock-Market-Data-2000---2022-` (50 stocks). US is `all_stocks_5yr.csv` from `plotly/datasets`, limited to the 50 stocks with the highest traded value in the first 60 sessions. Both are third-party, unverified and old, and are not committed here. The lists contain only companies that survived into later index lists, which flatters every number, including Hold. Newer prices are tested below.

### Newer, unseen prices

The same rules on prices they were not written with, after costs:

| Market | Strategy | Period | Trades | Return | Holding the same stocks |
|---|---|---|---|---|---|
| India, current watchlist | Momentum | Nov 2022 to Dec 2026 | 64 | −1.0% | +54.7% |
| | Breakout | Nov 2022 to Dec 2026 | 56 | −36.5% | +54.7% |
| US, 14 of the 35 watchlist stocks | Momentum | Mar 2018 to Dec 2026 | | +44% | +622% |
| | Breakout | Mar 2018 to Dec 2026 | | +114% | +622% |

| India, every liquid stock | Momentum | Nov 2022 to Dec 2026 | 65 | +27.8% | +46% (Nifty 50 fund) |
| | Breakout | Nov 2022 to Dec 2026 | 66 | +21.4% | +46% (Nifty 50 fund) |

Checking every liquid stock did better than the short list, but the difference could be chance (t = 0.6 for both). With slightly different handling of missing prices, Momentum made +37% and Breakout lost 18%, which shows how much luck is involved. The backtest leaves out the desk's drawdown halt, and it still trailed a Nifty 50 fund.

Both strategies trailed simply holding in both markets. The watchlists were chosen recently, which flatters every column. The other 21 US stocks weren't in the data. Sources are in [SCANNER.md](SCANNER.md#data).

Run it on your own data: `cd backend && python -m app.stocks.backtest IN <folder-of-SYMBOL.csv> --strategy MOMENTUM --from 2018-01-01`

## Is it beating buy-and-hold?

The Stocks tab compares each market's paper results with holding an equal amount in every watchlist stock. Holding is shown before costs and dividends. Scoring starts with the first scan, and each session is added after its scan.

| Result | Meaning |
|---|---|
| Too early to tell | Fewer than 126 sessions or 30 closed trades |
| Behind holding | Returned the same as holding or less |
| Could be luck | Ahead of holding, but lost money or has under 95% confidence |
| Ahead of holding | Made money, beat holding, and has at least 95% confidence |

Confidence is the probabilistic Sharpe ratio of the daily difference from holding, checked against [QuantStats](https://github.com/ranaroussi/quantstats). It assumes days are independent, and trying many strategies until one passes makes it meaningless. A real but modest edge can take years to reach 95%. The score is information only: it doesn't switch anything on or off. It always covers the paper desk, even while real money is on, and days when the paper desk is off still count.

In the India backtests above, confidence was 1% to 2% for Momentum and 0.1% to 1.2% for Breakout, so all four runs would show **Behind holding**. That comparison averages daily watchlist returns, so its holding figures differ from the table's.

## Rules and costs checked on 2026-12-28

- Indian residents can hold US stocks under the Liberalised Remittance Scheme, up to $250,000 a year. [Shorting and margin aren't permitted](https://interactivebrokers.co.uk/en/trading/india-faqs.php), so the desk is long only and uses settled cash.
- Upstox [launched US order APIs on 17 November 2026](https://upstox.com/developer/api-documentation/announcements/us-stocks-apis), but US quotes are still marked as coming soon. That is why US prices come from Alpaca.
- [India charges](https://upstox.com/brokerage-charges/) and [US charges](https://upstox.com/us-stocks/) are in `costs.py`. Holidays are from the [NSE circular for 2027](https://nsearchives.nseindia.com/content/circulars/CMTR78111.pdf) and the [NYSE calendar for 2026 to 2028](https://ir.theice.com/press/news-details/2025/NYSE-Group-Announces-2026-2027-and-2028-Holiday-and-Early-Closings-Calendar/default.aspx).

## Limits to know about

- The adapters are tested against sample responses in the documented format, not yet against live Upstox, Alpaca or Frankfurter accounts.
- Not included in P&L: income tax, dividends, tax collected on remittances above ₹10 lakh a year, and the bank's currency conversion spread.
- Paper fills assume the whole order fills. Alpaca's free live prices come from one exchange (IEX), so they can differ slightly from the full market.
- The NSE calendar ends on 31 December 2027, and special sessions such as Muhurat trading are skipped. Add new dates in `markets.py`.
- The API has no login. Keep it on your own computer until authentication is added.
