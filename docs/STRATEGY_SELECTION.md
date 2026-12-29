# Automatic strategy choice

The Stocks tab weighs six strategies for each market, and in India also a plain Nifty 50 fund. It trades the best one, or stays in **cash**, which means no new
trades. This is the default on paper. The strategies are described in [STOCKS_DESK.md](STOCKS_DESK.md). The code is `backend/app/stocks/selector.py` and `tryouts.py`.

**It does not find an edge, because none of the strategies has shown one.** What it does is keep the money out of
strategies that haven't earned a place. Going by the record up to December 2026, both markets start in cash.

## How it works

1. **Try-outs.** Each strategy has a pretend account in each market that follows all its signals every day, whether
   or not it is chosen. It holds up to 10 positions of a fixed size, so one lucky trade doesn't decide the result.
   Charges and slippage are included. Try-outs never place orders, on paper or for real.
2. **Record.** Trabot ships with five years of monthly try-out results from past prices (`tryout_record.json`). The
   server adds its own results to it. After missed evenings it replays them with the prices of the time, up to about
   six weeks back. A month with more than 4 sessions it couldn't follow is left out.
3. **Choice.** On the last evening of a month, a strategy qualifies for the next month if, over the 36 months before:
   - at least 33 of those months are on record, with at least 20 closed trades, and
   - it beat cash (6% a year in India, 3% in the US) by a clear margin: a lead of at least 1.59 standard errors
     in the US and 1.66 in India, where there is one more option.

   Those that qualify are ranked by chance of closing in profit and by risk (largest fall of the try-out). If none
   does, the desk stays in cash.
4. **Plans.** Every evening each strategy puts forward its best trade for the next session. The Stocks tab shows them
   side by side: the stock, the share of the strategy's past trades that closed in profit, its usual win and loss, the
   planned loss, and the average result of a trade that size. The best strategy that qualified is traded. If it leaves
   places empty, the next one that qualified is used. The other plans are only shown.

The choice and its reasons are written to the audit ledger and shown on the Stocks tab. No ledger, no new trades.

### What it can't do
- It can't switch a market between paper and real money, change a limit, or place an order.
- It doesn't close positions. A position keeps the exit rules of the strategy that opened it. The one exception is the
  Nifty 50 fund, which is sold when it is no longer chosen.
- Real money has its own strategy setting. The first time you switch a market to real money, it copies the paper
  setting, so it starts on Automatic if paper is on Automatic. Changing it later needs an authenticator code.
- It doesn't cover the Scanner, where every style already runs side by side in its own paper account.
- The try-outs need "All liquid stocks" and the Scanner. With your own list they pause, the record goes out of date,
  and the choice becomes cash.

## The Nifty 50 fund as a seventh option

India only. NIFTYBEES owns the whole Nifty 50. When it is chosen, the paper desk buys it and holds it until it is no
longer chosen.

**It would not be chosen now.** Over the 36 months to December 2026 it made about +22%, against +18% for a deposit. That
lead is 0.15 standard errors, and 1.66 are needed. So India still starts in cash.

- **Same rule as the strategies.** It was not changed after seeing the results. 36 months, at least 33 on record, and a clear lead over cash. Each
  month counts as one trade, because holding a fund has no separate trades. With seven options the lead needed goes up
  from 1.59 to 1.66, also for the six strategies.
- **On past prices,** it would have qualified in 9 of 167 months: January 2015, April to October 2023, and July 2025.

| Choosing only between the fund and cash (6% a year) | Feb 2013 to Dec 2026 | Largest fall |
|---|---|---|
| **The rule** | +154% | 3% |
| Always the fund | +373% | 29% |
| Always cash | +130% | 0% |

- **A looser rule** that takes any lead over cash was also run: +248%, with a fall of 29%. It would hold the fund almost
  always, so it isn't really a choice. It isn't used.
- **The rule is cautious, and that has a price.** The fund was the better choice over the whole period, but with one fall
  of 29%. Over 36 months, a rising index is hard to tell from luck. Holding it for the long term is a decision about
  how much of a fall you accept, and this rule doesn't make that decision for you.
- **It holds in weak markets** too, unlike the stock strategies. Its stop is 20% below its highest price. After it is
  sold, it isn't bought again in the same month.
- **The amount is small.** Your limits also apply to the fund: with ₹500 of risk per trade and a 20% stop, it buys about
  ₹2,300 worth. Charges for buying and selling that are about ₹78, or 3.4%, because Upstox charges a fixed amount per order.
- **Paper only.** Real money can't choose it or buy it.
- Dividends aren't counted separately, and the fund's own fee is already in its price. The record and
  the table leave out the charges above, which flatters the fund a little. Falls are measured at month ends.

## The six-strategy rule, fixed before testing

This section was written and committed before the four new strategies were run on any prices.

- **Strategies.** Momentum and Breakout, plus Steady climbers, Dip in an uptrend, Quiet base breakout and Big move on
  heavy volume. Each has one version with round-number settings. None of them will be adjusted after the test.
- **Training sessions:** India up to October 2022, US up to February 2018.
- **Validation sessions:** everything after that. No result from them is used to set anything. They are not fully fresh:
  Momentum, Breakout and a similar dip rule were already judged on them.
- **Earning a place.** The rule stays the same: 36 months, at least 33 on record, at least 20 closed trades, and a clear
  lead over cash. With more strategies, one of them looks good by luck more often. So the lead needed goes up from 1.0 to
  1.59 standard errors, which keeps the chance of a lucky pick the same as with two strategies.
- **Choosing among those that qualify.** They are ranked by chance of closing in profit (share of closed trades that
  made money after costs) and by risk (largest fall of the try-out). The best sum of the two ranks wins. A tie goes to
  the larger lead over cash. If the winner has no trade that evening, the next one is used.
- **Learned estimate for each trade.** A model is trained on the training sessions to predict a trade's chance of profit
  and its result after costs. It gets a say only if, on the validation sessions, the tenth of trades it likes best made
  money with a lead of at least 2 standard errors, and did better than the average trade. The lead is measured on
  monthly averages, because trades of the same weeks move together.

### Learning one session at a time, with the news of the day

Also written before running it.

- **Replay.** Trabot goes through real past sessions in order. Each evening it sees prices up to that close, and the news
  of the day before (GDELT, a free archive that stamps each article with the day it was first seen; a day's file is
  published the next morning). Every strategy puts forward its best trades. Trabot takes the best one or stays in cash.
- **Learning.** When a trade closes, its real result after costs is compared with the prediction, and the model is
  updated before the next session. It learns from every strategy's trades, not only the one it booked. No result is used
  before the day the trade closed.
- **Model.** Ridge regression, updated trade by trade. It predicts the result in units of planned risk, and the chance of
  closing in profit. Inputs: the strategy, the stock's own numbers, the share of stocks in an uptrend, and the news (its
  tone, conflict, and the share about business, oil, interest rates, tariffs and crashes), each compared with the
  year before. No language model is used: it could already know how those days ended.
- **Decision.** A trade needs a predicted result of at least 0.1 times the planned risk, after costs. Among those, the
  highest chance of closing in profit wins. Every trade risks the same amount, so risk is equal by design.
- **Learning sessions and checking sessions** are the training and validation sessions above, and are reported
  separately. In the checking sessions it keeps learning, but only from trades that have already closed.
- The same replay is run without news, to see whether news helps.

## Results with six strategies

> These tables were made with the stops used until 29 December 2026, which trailed by ATR. Stops now keep their starting
> percentage, and trades have a target. With the new exits, both markets still stay in cash in every month from 2014 on.
> The shipped record uses the new exits. The comparison is in [STOCKS_DESK.md](STOCKS_DESK.md#trailing-stops-and-targets-compared).
> The learning session by session wasn't repeated.

**None of the six earns a place, so both markets stay in cash.** Learning from past sessions and news did not change that.

### The automatic choice
After costs, on every stock that was liquid on the day. "Try-out" is the 10-position account the choice reads. "Desk" is
one account with the default money and limits, so a few lucky trades can decide it.

| | India try-out, Nov 2022 to Dec 2026 | Closed in profit | India desk | US try-out, Mar 2018 to Dec 2026 | Closed in profit | US desk |
|---|---|---|---|---|---|---|
| Momentum | +28% | 33% | +37% | −49% | 26% | −65% |
| Steady climbers | −5% | 30% | +13% | −16% | 29% | +116%, 24 trades |
| Big move on heavy volume | −21% | 27% | −39% | −81% | 28% | −82% |
| Breakout | −24% | 28% | +44% | −18% | 33% | −3% |
| Quiet base breakout | −38% | 19% | −7% | −64% | 23% | +30% |
| Dip in an uptrend | −107% | 44% | −9% | −365% | 34% | −65% |
| **Automatic** | | | **0%, always cash** | | | **0%, always cash** |
| Random choice each month, median | | | −11% | | | −72% |
| Nifty 50 fund | | | +46% | | | |

- Try-out figures are sums on a fixed amount of money, so they can go below −100%.
- **Winning often is not enough.** Dip in an uptrend closed in profit most often in India, and lost the most money. Its
  usual win over the last 36 months was 2.4% and its usual loss 4.3%.
- The choice was cash in every month from 2014 on, in both markets.
- Six other settings were run. One traded in India (1 of 50 months, +1%) and two in the US (3 and 5 of 106 months, −13%
  and −11%). The rule was not changed because of them.

### Learning session by session, with news
News: 4,996 days of GDELT files from April 2013 to December 2026. 24 days are missing, most of them in June 2025.
Results are in units of planned risk: −0.1 means losing a tenth of the amount risked on each trade, on average.

| | India learning | **India checking** | US learning | **US checking** |
|---|---|---|---|---|
| Sessions | 2,370 (Apr 2013 to Oct 2022) | **1,030** (Nov 2022 to Dec 2026) | 1,238 (Apr 2013 to Feb 2018) | **2,209** (Mar 2018 to Dec 2026) |
| Sessions it stayed in cash | 1,938 | 838 | 1,190 | 2,189 |
| Average of every plan | −0.07 | −0.11 | −0.14 | −0.21 |
| Average of the tenth it liked best | −0.09 | +0.11 | −0.14 | −0.21 |
| ... lead in standard errors (2 needed) | −1.6 | **−0.3** | 0.4 | **−4.6** |
| Its bookings | 264, 32% in profit | 82, 27% in profit | 25, 32% in profit | 5, 20% in profit |
| Average of its bookings | −0.06 | +0.09 (0.0 standard errors) | −0.67 | −0.50 |
| Without news: bookings, average | 248, +0.25 | 25, 0.00 | 20, −0.09 | none |

- **It failed the test set beforehand, so it gets no say in any trade.** It is not part of the running app.
- What it did learn is to stay out: it kept to cash on most sessions, because most plans lose money after costs.
- Its chance of profit was honest. In India's checking sessions, trades it gave 22%, 28%, 32%, 38% and 46% closed in
  profit 21%, 26%, 32%, 38% and 44% of the time. But a strategy's own past share of winners was about as accurate, so the
  Stocks tab shows that simpler number.
- News did not clearly help. In India the trades it liked best did better with news, but that came from a few busy months.

### Limits of these tests
- The checking sessions are not fully fresh, as said above. Truly unseen evidence only comes from here on.
- The news measures are broad: tone, conflict and topics by country, from the words in article addresses. They don't say
  which company an article is about.
- GDELT changed how it scores tone in early 2015, which blurs the tone inputs for the year after. That is inside the
  learning sessions.
- Trades still open when the prices end are left out of the replay.
- A stock is skipped in the replay while the same strategy already holds it.

## Earlier test: Momentum and Breakout only

This was the first version, with two strategies and a lead of 1.0 standard error.

After costs, with the desk's default money and limits (₹25,000 and 2 positions in India, $263 and 1 position in the
US), on every stock that was liquid on the day. The choice for a month only used earlier months.

| | India, 2014 to Oct 2022 | India, Nov 2022 to Dec 2026 | US, 2014 to Feb 2018 | US, Mar 2018 to Dec 2026 |
|---|---|---|---|---|
| **Automatic** | 0%, always cash | 0%, always cash | 0%, always cash | −12%, 3 trades |
| Always Momentum | +77% | +37% | −76% | −65% |
| Always Breakout | −11% | +44% | −19% | −3% |
| Random choice each month, median of 100 | +28% | +15% | −61% | −52% |
| Nifty 50 fund | +208% | +46% | | |

- **India:** cash made nothing while both strategies made money, so the choice cost something here. They still trailed
  a Nifty 50 fund, with falls of up to 64%.
- **US:** it avoided most of the heavy losses of Momentum and of a random choice. Always Breakout still did better.
- Cash earns 0% in this table. A real deposit would earn interest.
- These single-account results swing widely. Breakout made +44% here and lost 18% in a nearly identical run, while its
  10-position try-out lost 24%. That is why the choice uses try-outs.

### Other versions
Six other settings were tried, to see how much the result depends on them. The rule was not changed because of them.

| Record, lead needed (standard errors) | India, Nov 2022 on | US, Mar 2018 on |
|---|---|---|
| **36 months, 1.0 (used)** | 0% | −12% |
| 36 months, 0 | +43% | −7% |
| 36 months, 0.5 | −12% | +14% |
| 36 months, 1.65 | 0% | 0% |
| 12 months, 1.0 | −11% | −16% |
| 24 months, 1.0 | 0% | −2% |
| 60 months, 1.0 | 0% | 0% |

In the Scanner's monthly momentum, months that followed a qualifying record returned 0.9% on average, against 1.7%
for all months. A good recent record did not predict a good next month.

### How strict the rule is
Not very. In a simulation of two strategies that only ever match cash (six with the larger lead come out the same),
one of them qualified by luck in about 30% of
months, and at least once in three years about 76% of the time. A chosen strategy is worth trying on paper. It is not
proof that it works. A stricter rule would almost never choose anything with only 36 months to go by.

### Limits of this test
- An earlier draft used one small account as the record. It was replaced because the account shrank until costs
  blocked every trade. That was before the numbers above, but on the same prices.
- The later periods had already been used to test the strategies, so they are not fresh.
- The US data is third-party and may include some funds. No US fund was available to compare with.
- The India data drops stocks a year after they are delisted, which flatters older results.

Reproduce it with `python -m scripts.selector_backtest` from `backend/`, and the replay with `scripts.news_history` and
`scripts.session_replay`. Data sources are in [SCANNER.md](SCANNER.md).
