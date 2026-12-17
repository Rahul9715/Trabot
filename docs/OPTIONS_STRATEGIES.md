# Options strategies (paper only)

Four option strategies generate trade candidates. They never place broker
orders; an accepted candidate becomes a **paper** position in `state.orders`.

| Strategy | Trigger | Structure | Risk shown |
|---|---|---|---|
| `DEBIT_SPREAD` | Trend view (EMA fast/slow on the underlying's ticks, or a manual view) | Bull call / bear put: buy ATM, sell `debit_width_steps` strikes out | Net debit + round-trip costs |
| `BREAKOUT_BUY` | Underlying clears its `breakout_lookback_ticks` range by `breakout_pct`% | Buy one slightly OTM call/put (`breakout_otm_steps`) | Strict premium stop (`breakout_stop_pct`) + costs; full premium shown as gap risk |
| `EVENT_STRADDLE` | A registered event within `event_window_days`, before expiry; at most one every `event_min_days_between` days | Long strangle (or straddle with `event_otm_steps=0`), 1 lot | Total premium + costs |
| `CREDIT_SPREAD` | Trend view | Bull put / bear call: sell `credit_short_otm_steps` out, buy hedge `credit_width_steps` further | Width − credit + costs; at most one open; broker margin required |

Every candidate shows legs, lot size, lots, max loss (with costs), max profit
(net of costs), break-evens, capital or margin and the full cost breakdown.

## Data rules
- Prices, Greeks and lot sizes come only from the Upstox API v2
  (`/v2/option/contract`, `/v2/option/chain`). Margin for credit spreads comes
  only from `/v2/charges/margin` (`final_margin`, hedge benefit included).
- Without `UPSTOX_ACCESS_TOKEN`, every candidate is `BLOCKED` with no numbers.
- Chains older than `max_quote_age_seconds`, legs without a live bid/ask, crossed
  quotes and bid/ask spreads above `max_spread_pct` block the candidate.
- Paper fills are conservative: buys at the ask, sells at the bid.
- Greeks are displayed as reported by the broker; no decision uses them.
- No confidence or win probability is shown, because none is calibrated.

## Risk rules
- Same limits as the equity path, using the stricter of the session approval and
  dashboard values: per-trade risk, trades per day, open positions, daily loss,
  kill switch, daily loss lock, bot on/off.
- Options underlyings are approved by default (no symbol list check).
- A daily loss cap must exist (session approval, dashboard cap or full-auto limit).
- No naked short options, no unlimited-loss structures.
- Capital/margin must fit in starting capital minus capital already in open option positions.
- Execution mode must be Paper. In full-auto mode, passing candidates are
  paper-executed automatically only when the bot reports READY.

## Costs (NSE options, Upstox, checked 2026-12-17)
Brokerage ₹20/order; STT 0.15% of premium on sells (from 1 Apr 2026); NSE
transaction 0.03553%; IPFT ₹0.50/lakh; SEBI ₹10/crore; stamp 0.003% on buys;
GST 18% on brokerage + transaction + IPFT + SEBI. Exit costs are estimated by
reversing each leg at its entry premium. STT on exercise is excluded because
positions are meant to be squared off before expiry. Re-check rates in
`backend/app/options/costs.py` when they change.

## Known limitations
- Paper positions are not marked to market and have no automatic exit. Close
  them with `PATCH /api/orders/{id}` (`actual_exit` = net premium per unit,
  `charges` = actual charges).
- Lot size is taken from the broker's contract list. Nifty is 65 and Bank Nifty
  30 since the 2026 contracts; the code never hardcodes them.
- No backtest exists for these rules. Treat every candidate as untested.
- With small per-trade limits (for example the ₹100 ceiling in PR 2), one Nifty
  lot of any of these structures will exceed the limit and be blocked.

## API
`GET/PATCH /api/options/config`, `POST /api/options/config/reset`,
`GET/POST /api/options/events`, `DELETE /api/options/events/{i}`,
`POST /api/options/scan`, `GET /api/options/candidates`,
`POST /api/options/candidates/{id}/paper-execute`,
`POST /api/options/candidates/{id}/reject`, `POST /api/options/costs/preview`.
