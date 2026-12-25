# ADR-040: Book the broker's charge schedule, not a flat fee

- **Status**: Proposed
- **Date**: 2026-12-24
- **Last Updated**: 2026-12-25
- **Author**: Aditya Zagade

## Context

`record_trade` books every trade at `FEES_PCT`, 0.15% of its value, on
either side and at any size. Cash is never stored: every run rebuilds it
by summing the `cash_delta` column of the trades ledger. The fee estimate
is therefore the account's cash from then on, and an error in it never
washes out. It only adds up.

What Zerodha charges on an NSE delivery trade, as its charges page read
on 2026-12-25:

| Charge | Buy | Sell |
| --- | --- | --- |
| Brokerage | 0 | 0 |
| Securities transaction tax | 0.1% | 0.1% |
| Exchange transaction charge | 0.00307% | 0.00307% |
| SEBI fee | 0.0001% | 0.0001% |
| Stamp duty | 0.015% | none |
| GST, 18% of brokerage, exchange charge and SEBI fee | 0.00057% | 0.00057% |
| **Share of the trade's value** | **0.1187%** | **0.1037%** |
| DP charge, for each stock sold on a day, whatever the quantity | none | Rs 15.34 |

The flat rate is wrong in both directions. It is too high on any buy and
on a large sale, and too low on a small sale: the two meet at a sale of
Rs 33,161. Below that the Rs 15.34 dominates; a Rs 2,000 trim costs 0.87%
of its value, not 0.15%.

No live trade has been booked yet, so the size of the error is a
projection from the replays in the research kit, not a measurement:

| Rules, account | Ledger cash against the account's, a year |
| --- | --- |
| Today's setup, Rs 1 lakh | about Rs 4,200 too high |
| Fully invested, no size rebalance, Rs 1 lakh | about Rs 200 too high |
| The same, Rs 10 lakh | about Rs 12,000 too low |

Too high is the dangerous side: the run sizes buys against cash the
account does not have, and the broker rejects the last of them. Too low
leaves money idle.

The same percentage is also what the run plans with:
`gross_cost_for_buy` and `net_proceeds_for_sell` decide whether a buy is
affordable and how much to sell to cover a withdrawal.

A fixed sum per sale, and a schedule that is for delivery only, reach
three places a percentage did not:

- **The withdrawal sale is sized from one share.**
  `raise_cash_if_needed` divides the cash it needs by the proceeds of
  one share. Put Rs 15.34 into that figure and a shortfall of Rs 900 at
  Rs 100 a share sells 11 shares where 10 cover it. A share priced below
  Rs 15.34 has proceeds below nothing and is never sold.
- **The backtest has a cash test of its own** since ADR-038, at
  `FEES_PCT`, and its summary says `charges: flat`. With Rs 1,001.80 of
  cash it refuses a Rs 1,000 buy that the schedule covers.
- **A stock bought and sold on one day is not a delivery trade.**
  Zerodha charges intraday brokerage, 0.03% of the order or Rs 20 if
  that is less, on both orders, when holdings are sold and bought back
  the same day or a stock is bought and sold the same day, whatever the
  quantity. The pipeline can do the first within one run (ADR-048).

## Decision

Book what the broker charges.

- **A schedule in code.** A new module, `charges.py`, holds a frozen
  `ChargeSchedule` with the rates above, the date they were read and the
  page they were read from, and one pure function,
  `charges(side, value, *, dp_due)`, returning rupees.
- **`record_trade` books it.** A buy costs its value plus its charges; a
  sale brings in its value less its charges. Paper mode still adds
  `SLIPPAGE_PCT`; a live fill's price already holds its slippage
  (ADR-019).
- **The DP charge is booked once for a stock and an IST date**: on the
  first sale of that symbol among this run's rows and the ledger's rows
  of the same date.
- **The ledger's columns do not change.** `fees_pct` holds, for each row,
  the charges as a fraction of that row's value. Under `schedule` it is
  written to ten decimals, where six lose Rs 0.41 on a Rs 10 lakh buy,
  so `cash_delta` follows from the row's own columns to the paisa. Rows
  already in the ledger are never rewritten.
- **Planning uses the same function.** `gross_cost_for_buy` and
  `net_proceeds_for_sell` call it, keeping `SLIPPAGE_PCT` as the cushion
  they have today, so what a step thinks a trade costs is what the ledger
  then books. A buy has no fixed charge, so the quantity that cash
  affords is still a division, at the buy rate.
- **A withdrawal sale is sized on the whole sale.** It sells the
  smallest quantity whose proceeds cover what is needed, after the
  percentage charges, the cushion, and the DP charge where that stock
  has no sale booked that date. Where no quantity covers it, the whole
  holding goes and the next is tried, as today. A holding whose whole
  sale would bring in nothing after its charges is passed over.
- **The backtest books the same schedule.** The replay's cash test
  (ADR-038) asks the same function, with the fill's own slippage rate:
  the tiers stay. A summary's `charges` field holds the run's
  `CHARGE_MODEL`, and its note says which. `cost_per_year` is taken
  from each row's `cash_delta` against its value, not rebuilt from
  `fees_pct`. A replay books today's schedule on every date.
- **A same-day round trip is booked as delivery, and the run says so.**
  The schedule knows delivery charges only. When a row is booked for a
  stock that has a row of the other side on the same date,
  `record_trade` logs a WARNING that names it: the contract note will
  differ. ADR-048 keeps a run from buying such a name. A sale of a name
  bought the same day still goes.
- **`CHARGE_MODEL`**, a new setting: `schedule`, the default, or `flat`,
  which books `FEES_PCT` exactly as today. `FEES_PCT` keeps its value and
  is read only under `flat`.
- **Keeping the schedule current** is a commit that names this ADR,
  changes the rate, its date and the test's table, and says so in its
  body. It needs no ADR of its own.

This changes default behaviour. From the first run after it lands, a buy
is booked at 0.1187% where it was 0.15%, and a sale at 0.1037% plus
Rs 15.34. Quantities can move by a share where cash was the limit.

## Consequences

### Positive

- The ledger's cash tracks the account's to within the rounding on a
  contract note, at any account size and trade size.
- A step that asks whether a buy is affordable gets the answer the
  broker will give.
- Paper runs and the backtest (ADR-038) book the same schedule through
  the same function, so the cost of small trades shows up where it is
  decided.
- The comparison with the broker's funds (ADR-042) has a small
  difference to explain, not a growing one.

### Negative

- The golden files move: `fees_pct`, now ten decimals wide, and
  `cash_delta` in every row of `trades.csv`, `est_cost` and `cash_after`
  in `candidates.csv`.
  Regenerated once and the diff reviewed (ADR-009): every changed cell
  should be a fee or a cash figure, and a changed quantity is either
  explained by a cash limit or a bug.
- The schedule is Zerodha's for NSE delivery, in code. Another broker or
  another segment is `CHARGE_MODEL=flat` or a change to the module.
- Rates change by regulation and by the broker. Nothing here notices.
  The comparison in ADR-042 is what would show it.
- `fees_pct` stops being one number down the column. Anything that read
  it as the setting's value reads a per-row figure.
- The ledger books unrounded charges; the contract note rounds some of
  them to the rupee. The two differ by paise a trade.
- A same-day round trip is booked wrong: by the brokerage, up to
  Rs 23.60 an order with GST, and by whatever the taxes on it differ.
  Which way the sum falls is not known (Notes), so no sign is claimed.
- A replay of 2016 books the charges of 2026.

### Neutral

- Account-level debits stay outside: the annual maintenance charge,
  pledge fees, interest. The owner enters those as rows in the cash
  ledger, as a withdrawal is entered.
- The trades ledger holds no row today, so nothing is left booked at the
  old rate.
- The backtest's pinned fixture (ADR-038) runs under `CHARGE_MODEL=flat`
  and does not move: it pins the replay as it was before that ADR.
  ADR-038's comparisons with the code before it and with the outside
  engine were made under the flat fee and stand as made.
- A summary written before this ADR names `charges: flat` or nothing,
  and is read as `flat`, as today.
- The schedule shows what a small trim costs. Whether to send one is
  ADR-043's question, not this one's.

## Alternatives Considered

### Option 1: Status quo, `FEES_PCT` on every trade

**Pros:**

- One number; the golden files stay.

**Cons:**

- The projections in Context. The error has a sign that depends on the
  account's size and the rules, so no single value of `FEES_PCT` fixes
  it.

### Option 2: Two percentages and a per-sale charge as three settings

`BUY_FEES_PCT`, `SELL_FEES_PCT`, `DP_CHARGE`.

**Pros:**

- The owner corrects a rate in `.env` with no commit.

**Cons:**

- Three numbers to keep right by hand, with no date or source beside
  them, and a default of each to argue about in an ADR anyway (ADR-001).

### Option 3: Read the charges from the broker after each fill

Kite documents a "virtual contract note", `POST /charges/orders`, that
returns an order's brokerage, transaction tax, exchange and SEBI charges,
stamp duty and GST.

**Pros:**

- The broker's own figure, rounding and all.

**Cons:**

- One more call per order on the live path, and an answer that a
  backtest cannot get for a trade of 2016. Its response has no DP charge,
  which is the item the flat fee gets most wrong. Worth a look once
  ADR-042 shows how big the leftover difference is.

### Option 4: Keep the flat fee and correct cash by hand from the broker's statement

**Cons:**

- The plan a run makes is still made with the wrong cost, and the
  correction is a chore that is skipped in exactly the weeks it matters.

## Implementation Plan

1. **The schedule and its function**, one commit: `charges.py`, with a
   table-driven test of each line of the schedule, the DP charge due and
   not due, and the break-even sale, Rs 33,161, derived in the test from
   the unrounded rates.
2. **Booking and planning**, one commit: `record_trade` and its
   WARNING; `gross_cost_for_buy` and its callers, which are the
   executor's cash test, the rebalance and `buy_candidates` with its
   inline division; `net_proceeds_for_sell` and
   `raise_cash_if_needed`; `CHARGE_MODEL`; `.env.example` regenerated.
   Tests, against `FakeBroker`:
   - a second sale of one stock on one date books no second DP charge;
   - a shortfall of Rs 900 at Rs 100 a share sells 10; a share priced
     below the DP charge is sold when the quantity covers it; a holding
     whose sale nets nothing is passed over; a stock already sold that
     date is sized with no DP charge;
   - a row under `schedule` reproduces its `cash_delta` to the paisa
     from its own columns, on a Rs 10 lakh buy and a Rs 2,000 sale;
   - a plan books the same figures and writes nothing;
   - `flat` reproduces today's rows byte for byte.
3. **The backtest**, one commit: the cash test in
   `ReplayExecutor.execute`; `summary_note` and the `charges` field of
   `made_with`; `cost_per_year`. `BEFORE_ADR_038` and the console's copy
   keep `flat` as what an older summary is read as. The pinned fixture
   is given `CHARGE_MODEL=flat` and must not move. Tests: a Rs 1,000 buy
   with Rs 1,001.80 of cash fills under `schedule` and is refused under
   `flat`; two sales of one stock on one run date book one DP charge;
   `compare` says when two summaries differ in `charges`.
4. **The golden files**, regenerated with `--update-golden`, the diff
   reviewed by the owner before it is committed.
5. **Docs**: `ONBOARDING.md` on friction, the ledger's columns, the
   withdrawal sale and the backtest's costs.
6. **Validation before Implemented.** Suite green, `uv run ty check`
   clean. Then, after the owner's first live day with a delivery sale
   in it: the charges booked equal the contract note's for the same
   trades to within its rounding, and the DP charges equal the debit on
   Zerodha's funds statement. A larger difference goes back into the
   schedule. A day of buys alone checks the buy lines and leaves this
   ADR Accepted.

## References

- ADR-007 (settings), ADR-009 (the golden files), ADR-019 (a live fill's
  price holds its slippage), ADR-022 (one place books a trade), ADR-038
  (the backtest's costs), ADR-042 (the comparison with the broker),
  ADR-043 (the trim), ADR-048 (no buy of a name sold the same day)
- `src/stocks_on_the_move/ledger.py` (`record_trade`), `execution.py`
  (`gross_cost_for_buy`, `net_proceeds_for_sell`), `pipeline.py`
  (`raise_cash_if_needed`, `resize_positions`, `buy_candidates`),
  `backtest.py` (`ReplayExecutor`, `summary_note`, `made_with`,
  `metrics`), `settings.py` (`fees_pct`)
- Zerodha, *Charges*: <https://zerodha.com/charges> (read 2026-12-25)
- Zerodha support, *What do DP charges mean?*, for once a stock a day:
  <https://support.zerodha.com/category/account-opening/resident-individual/ri-charges/articles/what-do-dp-charges-mean>
- Zerodha support, *Why was I charged brokerage on delivery trades?*:
  <https://support.zerodha.com/category/account-opening/resident-individual/ri-charges/articles/brokerage-charged-for-partial-delivery>
  (read 2026-12-25)
- Kite Connect, *Virtual contract note*:
  <https://kite.trade/docs/connect/v3/margins/> (read 2026-12-24)
- The research kit beside this checkout,
  `../stocks-on-the-move-research/`: `REPORT.md` section 12.2,
  `research/check_ledger_drift.py`

## Notes

What we do not know:

- **Whether the schedule matches a contract note of the owner's.** None
  exists yet. Step 6 is the check.
- **What a same-day round trip is charged besides the brokerage.**
  Zerodha's page says intraday brokerage applies to both orders. It
  does not say whether the DP charge is taken on a sale that is bought
  back, or which quantity pays transaction tax at which rate.

Revised on 2026-12-25 after an outside review of the first draft. It
found the withdrawal sizing, the backtest's own cash test, the same-day
round trip, the exchange charge of 0.00297% that the page gives as
0.00307%, and the six decimals of `fees_pct`. The sizing figures in
Context are its own; the round trip was reproduced for ADR-048.

Put to the owner:

1. **On by default, or opt-in.** The Decision makes the schedule the
   default, because the flat fee is an error and not a preference. The
   alternative is `CHARGE_MODEL=flat` as the default and one line in
   `.env` to switch.
2. **The DP charge.** Rs 15.34 is Rs 3.50 to CDSL, Rs 9.50 to Zerodha and
   GST. A female first holder pays Rs 15.05. If the owner's account is
   charged differently, the schedule takes the owner's figure.
