# ADR-040: Book the broker's charge schedule, not a flat fee

- **Status**: Accepted
- **Date**: 2026-12-24
- **Last Updated**: 2026-12-27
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
  so the charge in rupees is recovered from a row to the paisa.
  `cash_delta` stays the authority: cash is its sum. The other columns
  explain it and are not promised to re-derive it to the paisa, because
  a price is written to four decimals and a live average price can have
  more. Rows already in the ledger are never rewritten.
- **Planning uses the same function.** `gross_cost_for_buy` and
  `net_proceeds_for_sell` call it, keeping `SLIPPAGE_PCT` as the cushion
  they have today, so what a step thinks a trade costs is what the ledger
  then books. A buy has no fixed charge, so the quantity that cash
  affords is still a division, at the buy rate.
- **A withdrawal sale is sized on the whole sale, at the price the
  order goes out at.** It sells the smallest quantity whose proceeds
  cover what is needed, after the percentage charges, the cushion, and
  the DP charge where that stock has no sale booked that date. The
  price is the executor's: the best bid for a series without market
  orders (ADR-034), the last price otherwise. Today the step sizes at
  the last price whatever the order will be. Where no quantity covers
  it, the whole holding goes and the next is tried, as today. A holding
  whose whole sale would bring in nothing after its charges is passed
  over.
- **The backtest books the same schedule.** The replay's cash test
  (ADR-038) asks the same function, with the fill's own slippage rate:
  the tiers stay. A replay books today's schedule on every date.
- **A result says which schedule made it.** A summary's `charges` field
  holds `flat`, or `schedule` with the date the rates were read, as in
  `schedule 2026-12-25`, and its note says the same. `params.json`
  holds the rates. A rate change moves the date, so `compare` and the
  console say when two results differ in it, by the test they already
  make. A live run's `run.json` records the same two things.
  `cost_per_year` is calculated as today, from each row's `fees_pct`
  and `slippage_pct`: ten decimals keep it true.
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

- For an ordinary delivery trade, a buy that is kept and a sale of
  shares held from an earlier day, the ledger's cash tracks the
  account's to within the rounding on a contract note, at any account
  size and trade size. The exceptions are under Negative.
- A step that asks whether a buy is affordable asks at the broker's
  own rates.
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
- The DP charge is taken twice for one stock on one day in two cases
  Zerodha names: a sale in the normal market and another in the
  auction market, and, on a settlement holiday, a sale of settled
  shares and another of shares not yet settled. The schedule books it
  once. Neither is a trade this strategy sends on purpose.
- A replay of 2016 books the charges of 2026.

### Neutral

- Account-level debits stay outside: the annual maintenance charge,
  pledge fees, interest. The owner enters those as rows in the cash
  ledger, as a withdrawal is entered.
- The trades ledger holds no row today, so nothing is left booked at the
  old rate.
- The backtest's pinned fixture (ADR-038) runs under `CHARGE_MODEL=flat`
  and does not move, its summary included: it pins the replay as it was
  before that ADR.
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
   - a holding in a series without market orders, last price Rs 100
     and best bid Rs 95, sells 11 for a shortfall of Rs 980, not 10;
   - a row under `schedule` gives back its charge in rupees to the
     paisa, on a Rs 10 lakh buy and a Rs 2,000 sale, and the sum of
     `cash_delta` is the cash;
   - a plan books the same figures and writes nothing;
   - `flat` reproduces today's rows byte for byte.
3. **The backtest**, one commit: the cash test in
   `ReplayExecutor.execute`; `summary_note` and the `charges` field of
   `made_with`, with the schedule's date; the rates in `params.json`.
   `cost_per_year` is not touched. `BEFORE_ADR_038` and the console's
   copy keep `flat` as what an older summary is read as. The pinned
   fixture is given `CHARGE_MODEL=flat` and must not move, in its four
   tables or its summary. Tests: a Rs 1,000 buy with Rs 1,001.80 of
   cash fills under `schedule` and is refused under `flat`; two sales
   of one stock on one run date book one DP charge; `compare` says when
   two summaries differ in `charges`, between `flat` and a schedule and
   between two schedules of different dates.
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

## Implementation Status

Accepted by the owner on 2026-12-27, as revised after its two reviews.

What was built, step by step:

1. **The schedule and its function** (2026-12-27). `charges.py` holds
   `SCHEDULE`, a frozen `ChargeSchedule` with the page's rates, the day
   they were read and the page, and `charges(side, value, dp_due=)`.
   Nothing calls it yet. `tests/test_charges.py` holds the page's table
   line by line, and fails when the schedule gains a line the table
   lacks. It derives the break-even sale, Rs 33,161, from the unrounded
   rates.
2. **Booking and planning** (2026-12-27). `CHARGE_MODEL` is a setting,
   `schedule` by default. `record_trade`, `gross_cost_for_buy`,
   `net_proceeds_for_sell` and the division in `buy_candidates` ask
   `charges.py`, which holds one function for what a buy takes out of
   cash and one for what a sale brings in. What the build settled:
   - **`flat` keeps the old expressions term for term**, and six
     decimals of `fees_pct`. A rewritten sum can move a row by a paisa.
   - **The day's booked sides are read once a run**, from the ledger's
     rows of the run's IST date, and kept on the portfolio, where each
     booking adds its own. The DP charge, the WARNING and the
     withdrawal sale all read that one record. A plan writes no row and
     is counted in it all the same.
   - **The WARNING is logged under either model.** The round trip is
     the broker's fact, not the schedule's.
   - **The withdrawal sale prices each holding as the executor does**,
     one at a time, where it read every last price in one call. A
     holding with no price is passed over with no intent recorded.
   - **`net_proceeds_for_sell` must be told whether the DP charge is
     due.** It has no default.
   - **`run.json` gained `charges`**: the model, and under `schedule`
     the date read, the page, both rates and the DP charge.
   - **Two pins for this step.** The golden test's settings name
     `flat`, and its files did not move: that is the test that `flat`
     books as before. The replay is held to `flat` until step 3. One
     year of NIFTY 500 on the owner's cache wrote the same five files
     byte for byte as before this step.
   - **The older tests that assumed `FEES_PCT`** now state the
     schedule's figures. `tests/test_charge_booking.py` holds the new
     ones, the two reviews' cases among them: Rs 900 at Rs 100 sells
     10, and Rs 980 at a bid of Rs 95 sells 11.

   Checked: 591 tests pass, and `ruff` and `uv run ty check` are clean.
3. **The backtest** (2026-12-27). The replay's cash test asks the same
   function as the booking, with the fill's own slippage rate, and the
   pin of step 2 is lifted: a replay books the schedule unless
   `CHARGE_MODEL=flat`. A summary's `charges` field holds `flat` or
   `schedule 2026-12-25`, its note says the same in words, and
   `params.json` holds the model with its rates. `cost_per_year`,
   `BEFORE_ADR_038` and the console's copy are untouched. What the
   build settled and showed:
   - **The pinned fixture names `flat` itself** and did not move, in
     its four tables or its summary. The other replay tests run under
     the schedule.
   - **`flat` is still the old replay.** 4.5 years of NIFTY 500 with
     12 positions, on the owner's cache under the old conventions,
     wrote the same four tables byte for byte as the code before
     ADR-038 did.
   - **No slower.** Three such replays side by side took 79 seconds,
     as four took 78 before: the ledger is read once a run date.
   - **What the schedule changes in that replay**, under ADR-038's
     conventions and Rs 1 lakh:

     | | `flat` | `schedule` |
     | --- | --- | --- |
     | Return a year | 15.2% | 14.3% |
     | Cost a year, of equity | 1.2% | 2.3% |
     | Deepest fall, daily marks | 16.2% | 15.7% |
     | Trades | 1,129 | 1,127 |

     Buys were charged Rs 2,233 where the flat fee took Rs 2,821, and
     sales Rs 10,418 where it took Rs 2,797. 394 of the 553 sales were
     under Rs 5,000, 340 of them trims of the size rebalance, and
     their charges came to 1.05% of their value. That is ADR-043's
     subject.

   Checked: 595 tests pass, and `ruff` and `uv run ty check` are clean.
4. **The golden files** (2026-12-27), after step 5 and once the owner
   had read the diff. The golden test's settings no longer name `flat`,
   and its files were regenerated under the schedule. That `flat`
   books as before was shown against the old files at `16f48ec`.
   - **Across the 16 trade rows only `fees_pct` and `cash_delta`
     changed**, and `est_cost` and `cash_after` in the eight rows of
     `candidates.csv` that have them. No quantity, price, side,
     decision or action moved, in either week.
   - **One change the Consequences did not name.** `risk_qty` and
     `cap_qty` moved in the two rows of the even week's `sizing.csv`,
     by five parts in a hundred thousand. They are the unrounded
     sizes, and the exits before the rebalance left Rs 57.65 more
     cash: CLIFF's sale of Rs 1.93 lakh is charged Rs 215.28 where the
     flat fee took Rs 289.10. `target_qty` is the same.
   - **The small sale shows.** 500 IDEAX-BE for Rs 3,680 is charged
     Rs 19.16 where it was Rs 5.52, and its `fees_pct` reads 0.52%.
   - The golden test now asserts that `run.json` names the schedule
     with its date and rates.
5. **Docs** (2026-12-27), ahead of step 4. `ONBOARDING.md` has the
   charges in place of the flat fee where it describes booking, the
   withdrawal step and the backtest's costs, and names `charges.py`
   among the modules, as `README.md` does.

Checked after step 4: 595 tests pass, and `ruff` and `uv run ty check`
are clean.

Step 6, the validation, is not done yet: it needs the owner's first
live day with a delivery sale in it, the contract note for that day and
Zerodha's funds statement. This ADR stays Accepted until then.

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

Revised again on 2026-12-27 after its second review, which found four
things in the first revision:

- **`cost_per_year` taken from `cash_delta` would have moved the
  pinned summary**, from 0.009572 to 0.009573, because each row's
  `cash_delta` is rounded to the paisa. Recomputed here on the pinned
  trades: Rs 1,055.47 one way and Rs 1,055.48 the other. The
  calculation is left as it is.
- **The withdrawal sale was sized at the last price**, and a series
  without market orders sells at the bid. Its figures, checked here by
  arithmetic: Rs 980 needed, bid Rs 95, 10 shares bring Rs 933.20.
- **Ten decimals of `fees_pct` do not make a row re-derive its cash**,
  with the price at four. The promise is now the charge, not the cash.
- **Two schedules of different dates read alike** in a summary. The
  date is now in the field.

It also asked that the claim of accuracy be kept to ordinary delivery
trades, and pointed to the two cases of a second DP charge.

The questions put to the owner, and how acceptance left them:

1. **On by default, or opt-in.** The alternative was `CHARGE_MODEL=flat`
   as the default and one line in `.env` to switch. Accepted as the
   Decision has it: the schedule is the default, because the flat fee
   is an error and not a preference.
2. **The DP charge.** Rs 15.34 is Rs 3.50 to CDSL, Rs 9.50 to Zerodha and
   GST. A female first holder pays Rs 15.05. Accepted at Rs 15.34. If
   the owner's funds statement shows another figure, the schedule takes
   it (step 6).
