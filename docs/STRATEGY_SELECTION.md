# Automatic strategy choice

The Stocks tab can choose its own strategy for each market: Momentum, Breakout, or **cash**, which means no new
trades. This is the default on paper. The code is `backend/app/stocks/selector.py` and `tryouts.py`.

**It does not find an edge, because the strategies have none to find.** What it does is keep the money out of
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
   - it beat cash (6% a year in India, 3% in the US) by a clear margin: a lead of at least one standard error.

   The strongest one that qualifies is used all month. If none does, the desk stays in cash.

The choice and its reasons are written to the audit ledger and shown on the Stocks tab. No ledger, no new trades.

### What it can't do
- It can't switch a market between paper and real money, change a limit, or place an order.
- It doesn't close positions. A position keeps the exit rules of the strategy that opened it.
- Real money has its own strategy setting. The first time you switch a market to real money, it copies the paper
  setting, so it starts on Automatic if paper is on Automatic. Changing it later needs an authenticator code.
- It doesn't cover the Scanner, where every style already runs side by side in its own paper account.
- The try-outs need "All liquid stocks" and the Scanner. With your own list they pause, the record goes out of date,
  and the choice becomes cash.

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

## Test results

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
Not very. In a simulation of two strategies that only ever match cash, one of them qualified by luck in about 30% of
months, and at least once in three years about 76% of the time. A chosen strategy is worth trying on paper. It is not
proof that it works. A stricter rule would almost never choose anything with only 36 months to go by.

### Limits of this test
- An earlier draft used one small account as the record. It was replaced because the account shrank until costs
  blocked every trade. That was before the numbers above, but on the same prices.
- The later periods had already been used to test the strategies, so they are not fresh.
- The US data is third-party and may include some funds. No US fund was available to compare with.
- The India data drops stocks a year after they are delisted, which flatters older results.

Reproduce it with `python -m scripts.selector_backtest` from `backend/`. Data sources are in [SCANNER.md](SCANNER.md).
