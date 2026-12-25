# ADR-042: Compare the ledger with the broker before deciding, and keep hold of a holding the exchange moved

- **Status**: Proposed
- **Date**: 2026-12-24
- **Last Updated**: 2026-12-25
- **Author**: Aditya Zagade

## Context

A run takes its quantities from `current_portfolio.csv` and rebuilds its
cash from the two ledgers. The `Broker` protocol has no call for holdings
or for funds, so nothing ever sets either against the account. The two
part company in ways the code cannot see.

- **A split or a bonus.** The depository changes the share count; nothing
  here does. After a 1:5 split the file says 100 shares and the account
  holds 500. The candle cache sees the adjusted history and refetches it,
  so the run prices the name at a fifth. It then values the holding at a
  fifth of what it is, and the next size rebalance finds a position far
  under its target and, in a bull regime with cash to spend, buys the
  difference. The account ends with the old holding and a second one on
  top. On the way out, the exit sells 100.
- **A demerger** credits shares of a new company that no file knows.
- **Charges** booked at a flat rate (ADR-040), and the account's own
  debits.
- **A change of series.** NSE moves a name to trade-for-trade and Kite
  lists `XYZ` as `XYZ-BE`. `token_of` matches the trading symbol exactly.
  The holding has no token, so its snapshot fails; an exit is wanted as
  `unranked:error:KeyError`; no price comes back for `NSE:XYZ`; and the
  log says "exit wanted ... but no price came back; the holding stays".
  That repeats every week while the shares sit in the account under the
  new symbol. The names a momentum ranking likes are the names
  surveillance moves: the run of 2026-09-14 had 263 `-BE` and `-BZ` names
  in its universe (ADR-034).
- **A holding with no price**, for that reason or any other, is valued
  at zero: `live_value` prices a symbol with no quote at `0.0`. Equity
  falls by the holding's value and every size computed from equity falls
  with it.

Kite offers both reads: `GET /portfolio/holdings` and
`GET /user/margins/equity`. Neither is an order call, and Zerodha checks
the registered address on order calls only (ADR-035).

## Decision

Before it decides anything, a run establishes what it holds.

1. **Two reads on the `Broker` protocol.** `holdings()` returns our own
   `Holding` (trading symbol, exchange, settled quantity, T+1 quantity)
   and `funds()` our own `Funds` (the equity segment's balance).
   `KiteBroker` reads those fields and no others, through the same
   paced call as every other read (ADR-036). `PaperBroker` passes both
   through; `tests/fakes.FakeBroker` gets settable answers; the replay
   runs with the comparison off.
2. **The comparison**, after the portfolio, the cash and the instrument
   list are loaded and before the kill switch. The lookup of point 5 runs
   first, so a holding the exchange moved is compared under the symbol
   the broker now has it under. For each symbol in the ledger's
   portfolio: its quantity against the broker's settled plus T+1
   quantity. For cash: the ledger's figure against the broker's. A live
   run and a plan compare. A paper run does not: its ledger records
   trades that were never sent.
3. **What is written and logged, and nothing else** (CLAUDE.md rule 9):
   - `reconcile.csv`: `symbol`, `ledger_qty`, `broker_qty`, `verdict`
     (`match`, `fewer`, `more`, `absent`), for the ledger's symbols only;
   - in `run.json`: the mode, the ledger's cash, the broker's cash, their
     difference, how many names were compared and how many differ, and
     the **count** of holdings at the broker that the ledger does not
     have;
   - one WARNING per difference, one INFO line when there is none.
   Holdings the ledger does not know are never named, counted in shares
   or valued, in a log or in a file. A read that fails is an ERROR in
   the log and `failed` in `run.json`. It never stops a run, and never a
   kill switch.
4. **`RECONCILE`**, a new setting:
   - `warn`, the default: report, and go on exactly as today.
   - `block_buys`: any difference in a quantity, a cash shortfall beyond
     `RECONCILE_CASH_TOLERANCE` (default Rs 100), or a read that failed,
     holds back every buy and top-up for the run. Exits and decreases
     go, as they do in a bear regime.
   - `off`: neither call is made.
   The run never corrects anything. A quantity is corrected by the owner
   in `current_portfolio.csv`, which is the owner's file to write; cash
   by a dated row in the cash ledger.
5. **A holding the instrument list no longer names is looked up by its
   base symbol.** If exactly one NSE equity shares it, the series
   changed: the run carries the holding under that trading symbol from
   then on, in its candles, its exits, its orders and the portfolio file
   it writes at step 12, with a WARNING and `moved` in `run.json`. With
   no match or several, the holding is reported as `unresolved` and left
   as it is.
6. **A holding with no live price is valued at the last close in its
   snapshot**, in every valuation that sizes something: steps 9 to 11,
   by which time the rank step has read every holding's candles. It is
   named in a WARNING and under `unpriced` in `run.json`. With no
   snapshot either, it counts for nothing, as today. The opening figure
   at step 3 comes before the candles and before the kill switch, and is
   computed as today. An order still needs a live price.

Points 1 to 4 change no trade under the default. Points 5 and 6 change
behaviour: a moved holding becomes one the run can exit, and a holding
without a price no longer shrinks the account for a week.

## Consequences

### Positive

- A split, a bonus, a demerger, a manual trade and a drift in cash are
  each seen in the first run after they happen, in one table.
- A holding the exchange moved to trade-for-trade can be sold. Today it
  cannot, and the only notice is a WARNING that repeats.
- One missing quote no longer lowers every size in the run.
- The strict mode stops the worst case, a second position bought on top
  of a split one.

### Negative

- Two more Kite calls at the start of every live and plan run.
- Under `warn` the split case still trades wrongly; it is only visible.
  The default is the mode that moves nothing, not the safe one.
- Under `block_buys` an account that also holds the owner's other shares
  in a name the strategy holds reads `more` every week and never buys.
  The strict mode is for an account the strategy has to itself.
- Point 5 changes a key in the portfolio on the instrument list's word.
  A wrong match would move a holding to the wrong symbol; "exactly one
  NSE equity with the same base symbol" is the guard, and a plan shows
  the move before a live run makes it.
- A rename to a different symbol is not a change of series and is not
  followed. It shows as `absent`, and the owner renames it in the file.
- In a replay on Kite's candles, a name whose candles end is carried at
  its last close, for as long as that close is inside the snapshot's
  window, where today it counts for nothing from the first week
  (ADR-023's Notes). The one is too kind and the other too harsh;
  ADR-039 has the rule for it.
- An exit for more shares than the account holds is still refused by
  the broker and the holding stays. The comparison says why; it does not
  cap the order.

### Neutral

- The golden files are expected not to move: every fixture holding has a
  price and an instrument, and the fixtures run in paper mode. If a row
  moves, the change reaches further than this ADR says.
- `runs/` gains one small table per run.

## Alternatives Considered

### Option 1: Status quo, the ledger alone

**Pros:**

- No new calls; the run never depends on the holdings endpoint.

**Cons:**

- Every case in Context goes unseen until the owner notices it in Kite.

### Option 2: Take positions and cash from the broker

Drop the portfolio file; the account is the truth.

**Pros:**

- Nothing to reconcile, and corporate actions arrive for free.

**Cons:**

- Everything else in the account becomes the strategy's to sell. Paper
  mode, plan mode and the backtest need a ledger regardless, so there
  would be two sources of positions, not one.

### Option 3: Correct the ledger to the broker's figures automatically

**Cons:**

- It absorbs the errors it should expose: a manual sale, a wrong fill, a
  demerger. A correction is the owner's decision, and rule 7 keeps the
  trades ledger out of anyone's hands but `record_trade`'s.

### Option 4: Follow corporate actions from NSE's own records

Adjust quantities on the ex-date from the corporate-action file.

**Pros:**

- The split is handled before it can do harm, not reported after.

**Cons:**

- A reader for those records is the larger part of ADR-039 and does not
  exist in the repository yet. It would still not see a manual trade or
  a cash drift. A candidate for a later ADR, on top of this one.

## Implementation Plan

1. **The protocol**, one commit: `Holding`, `Funds`, the two methods on
   `Broker`, `KiteBroker`, `PaperBroker` and `FakeBroker`, with tests on
   the field mapping that never print a response.
2. **The comparison and the setting**, one commit: the step, the table,
   the `run.json` entry, `RECONCILE` and its tolerance, the buy gate.
   Tests: a match; fewer, more and absent; a cash shortfall inside and
   outside the tolerance; a failed read under each mode; paper mode
   makes no call; the kill switch is never held back; no name outside
   the ledger reaches a log or a file.
3. **The moved holding and the unpriced holding**, one commit. Tests:
   `XYZ` held with only `XYZ-BE` listed is exited as `XYZ-BE`; two
   candidates leave it `unresolved`; a holding with no quote is valued
   at its last close and the run's sizes do not change with it.
4. **Docs**: `ONBOARDING.md` section 3 (the new step) and section 5 (how
   a quantity and cash are corrected); `.env.example` regenerated.
5. **Validation before Implemented.** Suite green, golden files
   untouched, `uv run ty check` clean. Then the owner's `PLAN_ONLY=1`
   run: `reconcile.csv` and the cash line read against Kite's own
   holdings and funds pages, by eye.

## References

- ADR-008 (the `Broker` protocol and the fakes), ADR-014 (CLAUDE.md
  follows a rule change), ADR-019 (fills are confirmed, so an unfilled
  order is not a cause of drift), ADR-022 (a plan writes nothing),
  ADR-029 (the state files), ADR-034 (series and trade-for-trade),
  ADR-035 (which calls are address-checked), ADR-036 (pacing), ADR-040
  (charges)
- `src/stocks_on_the_move/broker.py` (`Broker`), `context.py`
  (`token_of`), `execution.py` (`live_value`), `pipeline.py` (`run`,
  `gather_snapshots`, `resize_positions`), `candles.py` (the overlap
  check that refetches an adjusted history)
- Kite Connect, *Portfolio*:
  <https://kite.trade/docs/connect/v3/portfolio/>, and *User*, funds and
  margins: <https://kite.trade/docs/connect/v3/user/> (read 2026-12-24)

## Notes

What we do not know, and step 1 settles against the owner's own account:

- **Which of Kite's quantities add up to the shares owned at the start
  of a run.** The documentation calls `quantity` "Realised Quantity(T+2)"
  and `t1_quantity` "Quantity on T+1 day after order execution". It does
  not say where a sale made earlier the same day, or pledged shares,
  appear.
- **Which funds figure is the ledger's cash.** The documentation offers
  `opening_balance` ("Opening balance at the day start"), `live_balance`
  ("Current available balance"), `cash` and `net`. The day after a sale,
  with settlement still to come, they may differ.

Not yet designed:

- **How a run shows that `block_buys` held its buys back.** An earlier
  draft pointed at ADR-041's unknown regime, which ADR-041 no longer
  has. Held back the way a bear regime holds them, a top-up would read
  `SKIP:bear` in `sizing.csv` and the log would name a bear regime. The
  tables and the console need a reason of their own.

Put to the owner:

1. **Is the Zerodha account the strategy's alone?** If it is,
   `block_buys` is the mode to run. If it also holds other shares or
   other cash, `warn` is, and the cash comparison can only ever say
   "at least".
2. **Should the run follow a change of series itself** (point 5), or
   only report it and wait for the file to be edited?
3. **The cash tolerance.** Rs 100 is a guess at contract-note rounding
   over a few weeks.
4. **CLAUDE.md rule 9** says a run never logs "the contents of a Kite
   response". Point 3 writes two things that come from one: the broker's
   quantity for a name the ledger already holds, and the broker's cash
   figure. If the owner reads the rule as covering those, either they
   are left out and only the verdict is written, or this ADR amends the
   rule in the same commit (ADR-014).
