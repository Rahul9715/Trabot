# Real orders from the stock desk

**Not yet tested against a real Upstox account.** All tests use a pretend broker built from Upstox's documentation. Neither strategy beat simply holding the same stocks in the [backtests](STOCKS_DESK.md#backtest), so expect that you can lose money.

Real money covers the stock desk only. The intraday and options engines stay on paper.

## Before the first real order

1. **Upstox app:** create an app in Upstox Developer Apps. Set `UPSTOX_CLIENT_ID`, `UPSTOX_CLIENT_SECRET` and `UPSTOX_REDIRECT_URI` on the server. The redirect address must match the app exactly and end in `/api/broker/upstox/callback`.
2. **Static IP:** register the server's public IP in the app. On the Oracle server, `sudo trabot ip` prints it. Upstox [rejects API orders from other addresses](https://upstox.com/developer/api-documentation/announcements/algo-trading-circular), and the IP can change only once a week. Changing it ends the current login.
3. **DDPI:** turn it on in your Upstox profile. Without it, selling shares you hold needs a one-time password each time, so [Upstox recommends DDPI for API sales](https://community.upstox.com/t/getting-an-edis-authorization-error-while-calling-the-order-place-api-with-transaction-type-sell/5996). **Without DDPI, a stop can fail to sell.**
4. **US stocks:** activate them in Upstox and add dollars, or untick the US market in Trabot's limits. Money sent abroad falls under the [Liberalised Remittance Scheme](https://upstox.com/us-stocks/).
5. **Trabot login:** the authenticator login must be installed. Without it the switch refuses.
6. **Server setting:** on the Oracle server, run `sudo trabot live on`. Anywhere else, set `LIVE_TRADING_ENABLED=true` in `backend/.env` and restart. Turning this setting off also stops the stops on real positions, so close those first.
7. **Every trading day:** choose **Log in to Upstox** in the Stocks tab. [The login ends at 3:30 AM India time](https://upstox.com/developer/api-documentation/get-token), so one login after that covers the Indian day and the US night. Do it by 9 AM, before the market opens at 9:15.

Then open **Stocks**, choose **Real money** next to India or the United States and type REAL MONEY. Each market has its own switch, so one can use real money while the other stays on paper.

**First trade:** keep approval mode, one market, one position and a small amount. Compare the quantity, price and order status with Upstox before approving another, check that the stop and target show under GTT orders in the Upstox app, and sell once from Trabot to prove that it can cancel them and exit.

## What each switch does

| | |
|---|---|
| To real money | Affects that market only. Copies its paper limits the first time, puts the real-money desk in approval mode, and stops new paper trades in that market |
| Back to paper | Cancels unfilled real buys in that market and stops new ones. **Real positions stay open and keep their stops** |
| Halt or kill switch | Cancels unfilled real buys and stops new ones in **both** markets. Stops keep running, and the orders held at Upstox stay there |
| Stop-loss off (Dashboard) | Real positions have **no stop-loss** until 8 AM India time or until you turn it on. The orders held at Upstox are cancelled too, so the target is only watched by Trabot from then on. Needs a fresh authenticator code. Turning it on doesn't |

Approval or automatic mode, the fall-from-peak halt and the server ceilings are shared by both real markets. Turning on automatic mode needs a fresh authenticator code, and trades that were already waiting still need your approval, also if they are cancelled and planned again. Going back to approval mode needs no code. The fall that halts everything can be at most 30% of the capital of the markets on real money, and is lowered if a market leaves. Trades are sized to fit the server's limit for one order. Capital, risk per trade, daily loss limit and watchlist are set for each.

Paper and real trades have separate databases, so a paper position can never cause a real sale.

## Stops and targets held at Upstox (India)

An Indian purchase is sent as one Upstox [GTT order](https://upstox.com/developer/api-documentation/place-gtt-order/) with the purchase, a trailing stop and a target. Upstox then holds the stop and target for up to 365 days. If one is triggered, [Upstox cancels the other](https://upstox.com/help-center/what-is-a-good-till-triggered-gtt-order-253080/).

**The watcher** is part of the stock desk and runs about every 15 seconds in market hours. It:
- raises the stop at Upstox when the price rises, and never lowers it. Upstox trails by a fixed number of rupees, so the watcher also widens that gap to keep your percentage
- reacts to live prices, the evening price check, a changed maximum stop-loss, and Sell clicks. News doesn't move stops
- books a sale that Upstox made, including one made while Trabot was down
- places a new plain stop if Upstox dropped the order, or if a purchase was only part filled. Trabot then watches the target itself
- takes over if Upstox doesn't act within 30 seconds, or its sale stays unfilled for a minute. It first gets the Upstox order cancelled, and doesn't sell until that is confirmed

| If this happens | India | US |
|---|---|---|
| Trabot or its server is down | Stop and target still work at Upstox. The stop trails by a fixed number of rupees | **No protection** |
| No Upstox login that day | The same. Upstox's pages don't say this outright, so check it on the first trade | **No protection** |
| Rule-based exits, such as a close below the 100-day average | Wait for Trabot | Wait for Trabot |

**US stocks:** Upstox's US service takes only day orders at the market or a limit. It has no stop orders, so US positions depend on Trabot running and logged in.

## Safety review

| Risk | What the code does |
|---|---|
| Two orders for one signal | Each order is saved before it is sent, and the database allows one open order per stock |
| Lost answer or crash while sending | The order is looked up in Upstox by its tag and never sent again |
| Outcome can't be established | The desk halts and asks you to enter what Upstox shows |
| Wrong price or quantity in the books | A position comes only from the fill Upstox reports. Part fills are kept and the rest is cancelled after 90 seconds |
| Overpaying | Buys are limit orders at or below the price you approved |
| A bug asks for too much | Server ceilings of ₹30,000 per buy and 5 buys in 24 hours, which the dashboard can't change |
| You sold shares yourself | Share counts are compared with Upstox before each order. If Upstox holds fewer, nothing is sent, the desk halts and you can record the sale |
| Trabot and Upstox both sell the same shares | Trabot sells only after Upstox's order is confirmed gone. The database allows one Upstox stop per stock |
| Lost answer for an order Upstox holds | These orders can't carry a tag, so it is found by stock, quantity and price. More than one match, or none for a purchase that may exist, halts the desk |
| Upstox's sale can't be matched | The desk halts and asks you to record it |
| Order rolls into the next day | Nothing is sent in the last two minutes of a session |
| Someone reaches the dashboard | Turning on real money, changing its limits, turning off its stop-losses, clearing its halt and correcting its records need a fresh authenticator code. Stopping never does |
| Broker token leaks | It is stored in a file only the server user can read, is left out of the databases and backups, and is never returned by a route |

## Limits to know about

- **US stops run inside Trabot only.** If the server is down, prices fail or you haven't logged in that day, nothing sells. Check open US positions in Upstox yourself on those days.
- **Upstox's stop sells at a limit price** a little below the stop. If the price falls through it, the sale can stay unfilled, and Upstox cancels it at the end of the day. Trabot steps in only if it is running.
- Upstox's trailing stop is a beta feature. It may cancel held orders the day before a split, bonus or similar event.
- Upstox doesn't document whether the stop and target can be cancelled once the purchase has filled. If it refuses, Trabot doesn't sell, shows an error, and you need to cancel the order in the Upstox app.
- After a part-filled purchase, there can be up to a minute without a stop at Upstox while the order is replaced.
- A stop that Trabot sells goes at the market price, which can be well below the stop after a gap.
- If Upstox refuses a sale, Trabot shows an error and tries again every five minutes.
- Approving a trade needs only the normal dashboard login, not a new code.
- Costs in real P&L are estimates from published rates. Check them against the contract note.
- US prices come from Alpaca's free feed, not from Upstox.
- Upstox doesn't say whether US orders need the registered IP, and offers no practice environment for them.
- This review was done by the same AI that wrote the code. It isn't an independent review.
