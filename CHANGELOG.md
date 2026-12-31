# Changelog

## Unreleased: paper trading on by itself, realistic defaults and saved setups
- **Paper trading starts by itself**, in Stocks (in automatic mode) and the Scanner. After this update each is turned on once. A halt or "off" that you choose later stays, through restarts too. Real money still starts off and in approval mode.
- **Paper trading no longer stops itself for good.** Passing the overall fall limit gives a warning, in Stocks and in each Scanner style. The daily loss limit still pauses new trades until the next session. Damaged trade records still stop paper Stocks trading, now with an alert. Real money keeps every halt.
- One paper trade that waits for you to confirm a split no longer holds up the others.
- **Reset to defaults** on the Dashboard: realistic limits for ₹30,000 in total. A new installation starts with them. Limits you saved before are kept until you press it.
- **Up to five setups of your own:** save the paper limits in use under a name, and switch, replace or delete them. Before a switch you see every number that will change. It passes the same checks as Save and never touches real money.
- Limits that are too high for the capital are explained beside their own field, with the highest amount allowed. "Risk per trade" now says that it is the most you plan to lose, not the money used.
- The Options tab uses plain words, starts at one lot and a 40% chance of profit, and keeps your last numbers.

## Unreleased: options bought for the day, a ₹30,000 setup, and a replay of past option sessions
- New Scanner style, on paper only: it buys one Nifty option when the index breaks through the strike with the most open contracts and sellers there are leaving. Target: the next such strike. Stop: back behind the level, or 25% below the option's highest price. Always sold by 3:10 PM, never bought on expiry day. It is on by default, and trades once the Scanner's paper trading is on.
- **It lost money on past prices**, like every other way of trading options that was tried. `docs/OPTIONS_REPLAY.md` has the results, how large traders set targets and stops, and which data is free.
- **Skipped options now get a result:** Trabot follows them on live prices by the same rules, and the Decisions tab shows what each would have made. Before, they never had one.
- Recommended limits for the first paper trades with ₹30,000 in total: ₹20,000 for bought options and ₹10,000 for Indian stocks.
- `scripts/options_replay.py` replays 1,197 Nifty and 861 Sensex sessions. What it learned counts as the first of the two tests a lesson needs.
- Fixed: the published results for the option spread left out minutes with missing prices. They are replaced. The Scanner tab now says the spread lost money.
- The Dashboard's starting capital leaves out a market where new trades are off, and names the Scanner styles that trade.

## Unreleased: controls, statuses, past trades and considered trades on the Dashboard
- The Dashboard again has the controls for trading: paper or real money, approval or automatic mode, turn on or off, halt and clear, capital, risk per trade, trades per day, trades open at once, daily loss limit, the overall fall that halts everything, stop-losses and the Scanner's limits. They are the same settings as in the Stocks and Scanner tabs, and the engine enforces them.
- System status: green, amber or red for trading, price feeds, stop-losses, loss limits, news and open problems.
- Past trades includes the trades of the removed Dashboard engine, read from the audit ledger.
- Trades considered lists every potential trade, traded or not, with the reason. An empty list says why it is empty.
- Fixed: the Stocks result included changes in the dollar rate on the US money, so it could show a profit without any trade. The two are now separate, and the limit on the overall fall counts trading only.
- Fixed: after the kill switch, the page had no button to clear the halt of the real-money book.

## Unreleased: the dashboard shows when it is out of date
- After an update, the browser could keep showing the old dashboard, with buttons that no longer worked and "Backend not reachable". The server now tells browsers to check for a newer page each time.
- A page left open through an update shows a message with a button that loads the new version.

## Unreleased: monthly picks keep a fixed stop
- The stop of the Scanner's monthly picks (paper only) stays 20% below the purchase price again, because a trailing stop did worse on past prices: −4% instead of +26% from Nov 2022 to Dec 2026, both with the target. Every other stop still trails.

## Unreleased: late holidays, options closed before expiry, listed splits, and learning from Scanner trades
- **Holidays:** Trabot reads NSE's holiday list from Upstox four times a day, so a holiday announced during the year, such as an election day, stops trading in both tabs. The list can only add closed days. If it can't be read, the published calendar applies.
- **Fresh prices:** an option spread opens only when both options traded in the last two minutes. Before, the index quote was the only check, and an index looks live even when the market is shut. US Scanner trades also wait when the USD/INR rate is more than five days old.
- **Expiry:** index options are closed on the afternoon before expiry day (3:10 PM), and need at least 3 sessions until then to be bought. Before, they could be held into expiry morning. Open trades get the new rule when Trabot starts. On past prices this didn't raise profits, see `docs/SCANNER.md`.
- Fixed: an option trade could get stuck when only one side of a quote was missing. Closing now needs a buyer for the option held and a seller for the other. On the last day, a worthless option nobody bids for counts as zero.
- **Bonuses and splits:** for held stocks Trabot reads listed bonus issues, splits and news about them. When a listed one fits the price change, paper trades are adjusted by themselves. With real money it shows the ratio and waits for you.
- **Learning:** the Scanner tests nine changes of its own on every followed setup and closed paper trade, with the same double test as the Stocks tab. A trade that was really made counts with its real result in both tabs, unless you closed it yourself.
- The Scanner's days-long and monthly setups are followed with the target that real ones have.

## Unreleased: every Scanner trade has a target
- Stock trades held for days and monthly picks had no target. They now close at 5 times their planned loss, like the Stocks tab. Intraday trades (2 times) and option spreads (60% of the largest profit) already had one.
- Open trades without a target get one when Trabot starts.

## Unreleased: every limit checked, starting capital and full trade history on the Dashboard
- Fixed: a waiting trade survived a change of strategy, a stock taken off your list, or turning a market off. It is now dropped, and the plan is made again with the new settings.
- Fixed: a trade planned again after a change kept its old strategy, stop and price limit.
- Fixed: on paper, switching to automatic mode left waiting trades asking for approval until they expired. They are now approved. Declined trades stay declined. With real money, waiting trades still need your approval, and automatic mode asks for confirmation first.
- Fixed: a setting changed while the evening check was reading prices was ignored until the next evening. The check now starts again with the new settings.
- Fixed: a page left open could undo limits changed somewhere else. Forms now send only what you edited and show the saved value everywhere else.
- Going back to approval mode with real money no longer needs an authenticator code, and works even if the audit ledger is broken.
- Real trades that were waiting for your approval still need it after they are cancelled and planned again, for example after turning the desk off and on.
- A waiting trade that your new limits refuse is cancelled with the reason, instead of staying open for approval with its old quantity.
- A target between 0 and 1 saved by an older version is raised to 1 when it loads.
- Quantities of waiting trades follow a change of limits, but in approval mode they never grow past what you approved.
- Real trades are sized to fit the server's limit for one order, instead of being refused.
- Errors and confirmations of limits appear beside Save, in the page's own words.
- A target must be 0 (none) or at least 1 time the planned loss.
- Fixed: Approve is refused, with the reason, when the market is off or its daily loss limit was reached. Before, it did nothing.
- Fixed: a confirmed split left a Scanner trade's target at the old price.
- The fall that halts everything can't be set above 30% of the capital: of both markets on paper, and of the markets on real money.
- The Dashboard shows each tab's starting capital (₹50,000 for the Stocks tab: ₹25,000 for each market), its mode, and every closed trade since the start, with a download (`/api/history`).
- `backend/tests/test_limits_enforced.py` checks each limit by the trades it allows.

## Unreleased: a plain Nifty 50 fund as a seventh option
- India's automatic choice can now pick NIFTYBEES, a fund that owns the whole Nifty 50, on paper only. It is held for as long as it is chosen, also in weak markets.
- It must pass the same rule as the strategies. On the record to December 2026 it doesn't: +22% against +18% for a deposit over 36 months, which is too close to call. India stays in cash.
- With seven options, the lead needed in India goes up from 1.59 to 1.66 standard errors.

## Unreleased: skipped trades are logged, followed and learned from
- A new **Decisions** tab charts how many potential trades Trabot found, took and skipped, why it skipped them, and what they would have made after costs.
- After every close, Trabot tests a fixed list of changes to its own choices on those results. A change must pass twice, the second time only on later trades, and is dropped when later trades no longer agree. The tab lists each change.
- On past prices no change passes twice with the new stops and targets, so Trabot starts without any. Six are marked as noticed and need a second pass on live trades. Details are in `docs/SKIPPED_TRADES.md`.

## Unreleased: the Dashboard shows the Stocks and Scanner trades
- Removed the old intraday engine: its strategies, agent switch, autonomy, session approvals, suggested trades, runtime settings, backtest and sandbox orders, with their routes. It kept trades only in memory and couldn't turn a suggestion into a trade.
- The Dashboard now shows each desk's state and result, open, waiting and latest closed trades, and problems. Paper and real money are never added together.
- The kill switch halts the Stocks tab (both books) and the Scanner. The halt survives restarts, and is cleared in each tab. There is no separate daily kill switch to release any more.
- Global intelligence refreshes by itself all the time. Before, the agent had to be on.
- The Options tab uses `UPSTOX_ANALYTICS_TOKEN`, so no second token is needed, and its default budget is the Scanner's options limit.
- An error message stays until the next action, instead of disappearing after a few seconds.
- Settings no longer used: `STARTING_CAPITAL`, `MAX_RISK_PER_TRADE`, `MAX_TRADES_PER_DAY`, `MAX_OPEN_POSITIONS`, `UPSTOX_MODE`, `UPSTOX_SANDBOX_TOKEN`, `LIVE_TRADING_ACK`. They can stay in an existing settings file.

## Unreleased: stops and targets held at Upstox, and trailing stops
- A real Indian purchase carries a trailing stop and a target that Upstox holds, so they work while Trabot is down. A watcher raises the stop, books sales that Upstox made and replaces orders that Upstox dropped (`backend/app/stocks/guards.py`). Upstox has no stop orders for US stocks. Not yet tested against a real account.
- Every stop in the Stocks and Scanner tabs keeps its starting percentage below the highest price since the purchase and never moves down. Stock desk stops start further away, at the distance they used to trail.
- Stock desk trades have a target, 5 times the planned loss by default. It is set beside the stop-loss on the Dashboard.
- The try-outs start again with the new exits, and their shipped record was rebuilt. Comparison in `docs/STOCKS_DESK.md`.

## Unreleased: six strategies side by side
- Four new stock strategies: Steady climbers, Dip in an uptrend, Quiet base breakout and Big move on heavy volume. The automatic choice weighs all six.
- Every evening each strategy puts forward its best trade. The Stocks tab shows them side by side, with the share of past trades that closed in profit, the usual win and loss, and the planned loss.
- Strategies that clearly beat cash are ranked by chance of profit and largest fall. With six to choose from, the lead needed is larger, so luck isn't mistaken for skill more often.
- `scripts/session_replay.py` replays past sessions with the news of the day (`scripts/news_history.py`, from GDELT) and learns from each result. Results are in `docs/STRATEGY_SELECTION.md`.

## Unreleased: automatic strategy choice
- The stock desk chooses Momentum, Breakout or cash for each market once a month, from after-cost results over 36 months. It is the default on paper, and existing paper settings move to it once. Real money keeps its strategy, or copies the paper setting the first time a market is switched.
- On the record so far, both markets start in cash. Test results are in `docs/STRATEGY_SELECTION.md`.
- Each strategy has a daily try-out account, so its record keeps growing even when it isn't used.

## Unreleased: scanner for all instruments
- Added a Scanner tab (`backend/app/scanner/`, `/api/scanner`) covering every liquid NSE and US stock and every NSE option underlying. It trades on paper only.
- Styles: intraday, stocks held for days (list only, because they lost money in tests), monthly momentum, and option debit spreads. Each has its own paper account and limits.
- The Stocks tab checks every liquid stock on paper, not a fixed list of 35. The Options tab can analyse any NSE stock or index with options.
- Fits a 1 GB server: the instrument list is read in pieces, and the Stocks tab and scanner share prices.
- Tested the rules, and the stock desk's, on recent prices they had never seen. The stock desk's two strategies lost to buy-and-hold in India; see `docs/SCANNER.md`.
- Stock desk fixes, for paper and real positions: a bonus issue pauses the position instead of selling it, a suspended stock no longer stops the rest of the market, and a passed error clears its alert.
- The emergency kill switch halts the scanner too. `/api/health` reports `scanner_age_seconds`.

## Unreleased: India's evening check works at 4 PM
- Upstox adds a day's candle early the next morning, so the 4 PM check of the Stocks and Scanner tabs waited all night. It now takes the finished session's prices from Upstox's quotes until the official candle arrives.
- A stock stays without a price for that day if it didn't trade, or if its previous close doesn't match its last candle, as after a bonus issue.

## Unreleased: real orders for the stock desk
- The Stocks tab has separate paper and real money switches for India and the US. Paper stays the default. Real trades have their own database, limits and halt (`docs/LIVE_TRADING.md`).
- Orders are recorded before sending, sent once, looked up by tag if the answer is lost, and booked only from fills that Upstox reports.
- The Upstox login page no longer shows the access token. It is saved in a private file on the server.
- Removed the old "Real money" pop-up, which only changed a label. The header now shows the stock desk's real state.
- Limits reject Infinity and NaN.

## Unreleased: stop-loss controls
- The Dashboard has a maximum stop-loss (20% of the money used in a trade by default) and a button to turn stop-losses off for a session. Real money has its own, and turning it off needs an authenticator code.
- The Dashboard's intraday paper trades now close at their stop. Before, the stop was only recorded.
- The kill switch can be released before the agent is started. This doesn't start the agent.

## Unreleased: stock desk for India and the US
- Added a paper desk for NSE and US stocks (`backend/app/stocks/`, Stocks tab, `/api/stocks`): daily momentum and breakout signals, approval or automatic mode, trailing stops, and per-market limits.
- Orders, fills, cash and positions survive a restart and are checked against the fill history on start.
- Rupee and dollar accounts are separate, with real broker charges, next-day settlement and a USD/INR rate.
- Added a portfolio backtest that runs the same rules. Neither strategy showed a reliable edge; see `docs/STOCKS_DESK.md`.
- The emergency kill switch also halts the stock desk. Live orders remain HTTP 501.

## Unreleased: feed and intelligence look after themselves
- The NSE price feed connects on start and reconnects by itself, using `UPSTOX_ANALYTICS_TOKEN`. Global intelligence refreshes by itself while the agent is on. It refreshes every 15 minutes from one hour before each Indian or US session until its close, and about every 50 minutes otherwise or when OpenAI, which is paid, writes the brief.
- While NSE is closed, the feed check says so instead of flickering. READY now needs the market to be open, so an old price sent on connecting no longer counts as live.
- The Upstox SDK skipped certificate checks on the price stream. Trabot now turns them on.

## 2.0.0 — Development milestone
- Added SQLite append-only audit ledger with SHA-256 hash chaining and integrity verification endpoint.
- Added audit records for candidate creation/decisions, AI research, bot controls, paper orders and paper trade closure/modification.
- Added trade candidate confidence, rationale, evidence, strategy version and dual-review fields.
- Added suggested-versus-actual paper trade price fields and paper exit P&L with charges.
- Replaced daily loss hard lock/kill-switch conflation with a separate daily loss lock and explicit reset baseline.
- Added one-click daily lock reset without erasing cumulative P&L or re-enabling autonomy.
- Added dashboard light/dark theme and candidate/audit panels.
- Live order route remains deliberately disabled.

## Unreleased: trade alerts by email
- The server can email you while a trade needs attention, through a second Healthchecks.io check (`HEALTHCHECK_TRADES_URL`).
- VWAP now uses the shares traded between two prices. The volume was read from the wrong place, so it was a plain average.

## v2.1 (uncommitted dev build)
- Research/intelligence now use SearXNG (docker, `SEARXNG_URL`) for evidence; synthesis via NVIDIA NIM (`NVIDIA_API_KEY`, OpenAI-compatible) with OpenAI fallback; sources-only mode when no LLM key.
- New options engine (`backend/app/options.py`, `/api/options/analyze`): defined-risk structures, Black-Scholes IV/Greeks, lognormal POP/EV after charges, liquidity + risk-budget filters. Analysis only; no order placement.
- Equity strategies: trend-regime filter, minimum-target filter, trend-alignment confidence boost; filtered signals kept in `state.filtered_signals`.
- Frontend: Options and Backtest tabs, redesigned dashboard (sticky nav, KPI cards, tokens), research source list.
- Backtest harness (`backend/app/backtest.py`, `/api/backtest/run`): replays live strategy code, next-bar fills, slippage, NSE costs, in/out-of-sample split.
- Not validated: no backtest; POP/EV are model outputs, not guaranteed or calibrated returns. Option chain needs a live `UPSTOX_ACCESS_TOKEN`.
- Oracle Cloud Always Free deployment (`deploy/oracle/`): installer, systemd services, private dashboard through Tailscale, twice-daily verified backups, downtime alerts, and nightly deployment from `main` once its GitHub checks pass, with automatic rollback.
- Dashboard login with a password and authenticator app; all API routes need it except `/api/health`. The dashboard and API now share one address, so cross-origin access (CORS) and `/docs` are gone. Security test and fixes: `docs/SECURITY_TEST.md`.
