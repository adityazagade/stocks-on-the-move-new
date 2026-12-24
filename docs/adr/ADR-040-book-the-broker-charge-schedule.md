# ADR-040: Book the broker's charge schedule, not a flat fee

- **Status**: Proposed
- **Date**: 2026-12-24
- **Last Updated**: 2026-12-24
- **Author**: Aditya Zagade

## Context

`record_trade` books every trade at `FEES_PCT`, 0.15% of its value, on
either side and at any size. Cash is never stored: every run rebuilds it
by summing the `cash_delta` column of the trades ledger. The fee estimate
is therefore the account's cash from then on, and an error in it never
washes out. It only adds up.

What Zerodha charges on an NSE delivery trade, as its charges page read
in December 2026:

| Charge | Buy | Sell |
| --- | --- | --- |
| Brokerage | 0 | 0 |
| Securities transaction tax | 0.1% | 0.1% |
| Exchange transaction charge | 0.00297% | 0.00297% |
| SEBI fee | 0.0001% | 0.0001% |
| Stamp duty | 0.015% | none |
| GST, 18% of brokerage, exchange charge and SEBI fee | 0.00055% | 0.00055% |
| **Share of the trade's value** | **0.1186%** | **0.1036%** |
| DP charge, for each stock sold on a day, whatever the quantity | none | Rs 15.34 |

The flat rate is wrong in both directions. It is too high on any buy and
on a large sale, and too low on a small sale: the two meet at a sale of
Rs 33,060. Below that the Rs 15.34 dominates; a Rs 2,000 trim costs 0.87%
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
  the charges as a fraction of that row's value, so `cash_delta` still
  follows from the row's own columns, to rounding. Rows already in the
  ledger are never rewritten.
- **Planning uses the same function.** `gross_cost_for_buy` and
  `net_proceeds_for_sell` call it, keeping `SLIPPAGE_PCT` as the cushion
  they have today, so what a step thinks a trade costs is what the ledger
  then books.
- **`CHARGE_MODEL`**, a new setting: `schedule`, the default, or `flat`,
  which books `FEES_PCT` exactly as today. `FEES_PCT` keeps its value and
  is read only under `flat`.
- **Keeping the schedule current** is a commit that names this ADR,
  changes the rate, its date and the test's table, and says so in its
  body. It needs no ADR of its own.

This changes default behaviour. From the first run after it lands, a buy
is booked at 0.1186% where it was 0.15%, and a sale at 0.1036% plus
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

- The golden files move: `fees_pct` and `cash_delta` in every row of
  `trades.csv`, `est_cost` and `cash_after` in `candidates.csv`.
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

### Neutral

- Account-level debits stay outside: the annual maintenance charge,
  pledge fees, interest. The owner enters those as rows in the cash
  ledger, as a withdrawal is entered.
- The trades ledger holds no row today, so nothing is left booked at the
  old rate.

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
   table-driven test of each line of the schedule, the Rs 33,060
   break-even, and the DP charge due and not due.
2. **Booking and planning**, one commit: `record_trade`,
   `gross_cost_for_buy`, `net_proceeds_for_sell`, the inline cost in
   `buy_candidates`; `CHARGE_MODEL`; `.env.example` regenerated. Tests:
   a second sale of one symbol on one date books no second DP charge; a
   plan books the same figures and writes nothing; `flat` reproduces
   today's rows byte for byte.
3. **The golden files**, regenerated with `--update-golden`, the diff
   reviewed by the owner before it is committed.
4. **Docs**: `ONBOARDING.md` on friction and the ledger's columns.
5. **Validation before Implemented.** Suite green, `uv run ty check`
   clean. Then, after the owner's first live trading day: the charges
   booked equal the contract note's for the same trades to within its
   rounding, and the DP charges equal the debit on Zerodha's funds
   statement. A larger difference goes back into the schedule.

## References

- ADR-007 (settings), ADR-009 (the golden files), ADR-019 (a live fill's
  price holds its slippage), ADR-022 (one place books a trade), ADR-038
  (the backtest's costs), ADR-042 (the comparison with the broker)
- `src/stocks_on_the_move/ledger.py` (`record_trade`), `execution.py`
  (`gross_cost_for_buy`, `net_proceeds_for_sell`), `pipeline.py`
  (`buy_candidates`), `settings.py` (`fees_pct`)
- Zerodha, *Charges*: <https://zerodha.com/charges>
- Kite Connect, *Virtual contract note*:
  <https://kite.trade/docs/connect/v3/margins/> (read 2026-12-24)
- The research kit beside this checkout,
  `../stocks-on-the-move-research/`: `REPORT.md` section 12.2,
  `research/check_ledger_drift.py`

## Notes

What we do not know:

- **Whether the schedule matches a contract note of the owner's.** None
  exists yet. Step 5 is the check.

Put to the owner:

1. **On by default, or opt-in.** The Decision makes the schedule the
   default, because the flat fee is an error and not a preference. The
   alternative is `CHARGE_MODEL=flat` as the default and one line in
   `.env` to switch.
2. **The DP charge.** Rs 15.34 is Rs 3.50 to CDSL, Rs 9.50 to Zerodha and
   GST. If the owner's account is charged differently, the schedule
   takes the owner's figure.
