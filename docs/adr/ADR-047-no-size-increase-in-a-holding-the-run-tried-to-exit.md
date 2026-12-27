# ADR-047: No size increase in a holding the run tried to exit

- **Status**: Implemented
- **Date**: 2026-12-25
- **Last Updated**: 2026-12-27
- **Author**: Aditya Zagade

## Context

Step 7 of a run decides the exits and sends a sale for each. A sale can
fail to close the position:

- **Nothing is sent**, because there is no price for the name (ADR-017).
- **The order is sent and nothing fills**: the broker rejects it, or it
  waits out `FILL_TIMEOUT_SECONDS` with no buyer and is cancelled, as it
  would in a stock at its lower band (ADR-019).
- **It fills in part**, on a thin book.

In each case the shares that were not sold stay in the portfolio and the
next run decides again. That much is intended: a position is what
filled, not what was asked.

Step 9, the size rebalance, then treats those shares as it treats any
holding. It computes a target for every holding and buys the difference
where the holding is below it. Its one guard is the entry filters
(ADR-034): an increase into a name they refuse is skipped. A holding
that is being sold for its rank alone, or on its trailing stop alone,
passes them. So on a run where the rebalance is due, a holding the run
has just tried to exit can be added to.

On the pipeline as it stands, with a ten-share holding ranked below the
cut-off, a target of 44 shares, and the outcome of the exit's sale set by
hand:

| The exit's sale | The rebalance, same run | Held after |
| --- | --- | --- |
| Fills in full | Nothing to do | 0 |
| Is refused | Buys 34 | 44 |
| Fills 4 of 10 | Buys 38 | 44 |

In the third row the portfolio had marked the name as sold this run.
That mark is what keeps step 11 from buying a name back. Step 9 does not
read it.

How often it can happen:

- **Live**, it needs four things together: an exit that does not fill in
  full, a run on which the rebalance is due (every second weekly run), a
  bull regime with cash, and a holding below its target. A holding is
  below its target after a buy that cash limited (ADR-026 lets a
  position open at half its target, `MIN_POSITION_FRACTION`), after a
  deposit, which raises every target, or after its ATR has fallen.
- **In the backtest** a sale can be refused once ADR-038's locked-day
  rule is in. Measured with that rule added to the harness as it stands,
  in a scratch copy of the process with nothing in the repository
  changed: over one year of every NSE equity the rule refused six
  exits, and one of them was followed by an increase. On 2026-11-18 the
  exit of 22 VALIANTLAB on its trailing stop was refused, and the
  rebalance of the same run bought 10 more. With the guard below, the
  replay ended Rs 56 higher on about Rs 96,000. So it is rare and, in
  that year, small. It is still an order the run should not send.

ADR-046 would close the trailing-stop case by another route: a name
below its stop would fail the entry filters. An exit for rank would stay
open.

## Decision

**The size rebalance does not increase a holding that this run decided
to exit.** Whether the exit's sale was refused, went unfilled or filled
in part makes no difference: the run wanted the position closed, and no
later step of the same run adds to it.

- **The test is the run's own record.** `Portfolio.intents` holds every
  intent of the run and what became of it. A holding with an exit intent
  there is passed over for an increase. No state is added, and nothing is
  carried between runs.
- **`sizing.csv` says so.** The holding's row reads `SKIP:exit_wanted`.
- **It is the last test before the order.** A row that reads `SKIP:bear`,
  `SKIP:disqualified:<reason>` or `SKIP:no_cash` today keeps that reason.
  The new one appears only where the run would otherwise have tried the
  buy.
- **A decrease still goes.** A trim moves the holding the way the exit
  meant to, and ADR-034's rule that a decrease always goes stands.
- **Nothing else changes.** Step 11 already passes over a name that is
  held or was sold this run. The next run decides the exit again, as
  today.

This changes behaviour only on a run where an exit did not fill in full
and the rebalance is due. Every other run trades as it does today.

## Consequences

### Positive

- A run no longer buys what it has just tried to sell.
- The backtest can refuse a sale on a locked day (ADR-038) without the
  replay then adding to that holding and counting the result as the
  strategy's.
- The reason is in `sizing.csv`, name by name.

### Negative

- A holding whose exit failed stays below its target until the exit
  succeeds or the exit rules let go of it. If it climbs back inside the
  cut-off, its top-up waits for the next rebalance, up to two weeks.
- One more value the `action` column of `sizing.csv` can hold.
- A default change with no switch. An owner who disagrees reverts the
  commit.

### Neutral

- The golden files should not move. In both fixture weeks every exit
  fills in full, and the two holdings the rebalance sizes had no exit.
  If one moves, the diff says which holding (ADR-009).
- The kill switch is not affected. It sells everything and ends the run
  before step 7.
- The replay engine outside the repository rebalances the same way, so
  the replays in the research report include this behaviour. Its effect
  there was not measured; the one year in Context is the only count.

## Alternatives Considered

### Option 1: Status quo

**Pros:**

- No change to the live pipeline.

**Cons:**

- The table in Context.

### Option 2: Guard it in the backtest only

The replay's executor refuses a buy in a name whose sale it refused.

**Pros:**

- The live pipeline is not touched.

**Cons:**

- The live run has the same hole. A replay that behaves better than the
  run it replays is what ADR-023's reuse of the live functions is there
  to prevent.

### Option 3: Leave such a holding out of the rebalance altogether

No increase and no decrease.

**Pros:**

- One order fewer in a name where one has just failed.

**Cons:**

- It gives up a trim that may fill where the whole sale did not, and
  puts an exception into ADR-034's rule that a decrease always goes.

### Option 4: Have the rebalance read the sold-this-run mark

**Pros:**

- No new test; the mark exists.

**Cons:**

- It is set only when something filled. It covers the partial fill and
  misses the sale that was refused and the one that went unfilled.

### Option 5: Send the exit again within the run

**Cons:**

- A different question, how hard a run should push an order, with no
  evidence behind any answer. The next run decides again, as today.

## Implementation Plan

1. **The guard**, one commit: `resize_positions` and its docstring. Tests
   in `tests/test_pipeline.py`, against `FakeBroker`, on a rebalance
   date: the three rows of the table; a decrease of such a holding still
   goes; a holding with no exit intent is increased as before; the row
   reads `SKIP:exit_wanted`.
2. **Docs**: `ONBOARDING.md`, step 9.
3. **Validation before Implemented.** Suite green, golden files unmoved,
   `uv run ty check` clean. Then the owner's `PLAN_ONLY=1` run on a
   rebalance date: no order differs from the plan before the change. A
   plan fills every sale it can price, so it cannot show the rule
   stopping a buy; the tests carry that. The one row a plan can show
   differently is a holding whose exit had no price and which is below
   its target: it reads `SKIP:exit_wanted` where it read
   `SKIP:no_price`.

## References

- ADR-017 (nothing changes unless a trade was placed), ADR-019 (a
  position is what filled), ADR-022 (one place a position changes),
  ADR-026 (a position opened below its target), ADR-027 (when the
  rebalance is due), ADR-034 (an increase follows the entry filters, a
  decrease always goes), ADR-038 (the backtest's locked-day rule),
  ADR-046 (the trailing stop as an entry filter)
- `src/stocks_on_the_move/pipeline.py` (`prune_portfolio`,
  `resize_positions`, `buy_candidates`), `context.py` (`Portfolio`),
  `execution.py` (`trade`)
- The research kit beside this checkout,
  `../stocks-on-the-move-research/`: `research/rs_sim.py`, whose
  rebalance has the entry-filter guard only
- The count in Context: the configuration of the saved replay
  `live-1y` under `runs/backtests/` and the candle cache, as they stood
  on 2026-12-25. Without the rule the same process reproduced that
  replay's 300 trades exactly

## Implementation Status

Accepted by the owner on 2026-12-25, as written. Built that day.
Implemented on 2026-12-27, on the owner's plan run, which is recorded at
the end of this section.

What was built:

- **The guard**, in `resize_positions`. The symbols of this run's exit
  intents are read from `Portfolio.intents`, and an increase in one of
  them is passed over as `SKIP:exit_wanted`. It is the last test before
  the order, after the entry filters and the rebalance's own cash test.
  It stands before the executor, so a buy the executor would have
  refused, for no price, an empty book, the spread or the cash at the
  ask, reads `SKIP:exit_wanted` as well.
- **Tests** in `tests/test_pipeline.py`, each a whole run against
  `FakeBroker` with the rebalance forced. The exit fills in full, is
  rejected, or fills four of ten: no buy of that holding goes out, and
  another holding is topped up as before. An exit with no price leaves
  the row reading `SKIP:exit_wanted`. A decrease of such a holding
  still goes. Three of the five cases failed on the pipeline before the
  guard, each for the buy or the row the guard changes.
- **Docs**: step 9 in `ONBOARDING.md`.

Checked on 2026-12-25: 507 tests pass with the golden files unmoved, and
`ruff` and `uv run ty check` are clean.

The owner's plan run of 2026-12-27, `runs/2026-12-27/145245-plan`, ran
the code as built (`e04ca7d`) with `PLAN_ONLY=1` and `CHARGE_MODEL=flat`
and completed. The plan before the change is that of 2026-12-25,
`runs/2026-12-25/124418-plan`, on `310e602`. Both read the candles of
24 December, the last session before each. Both are rebalance runs:
`resize_performed` is true, the last resize being that of 2026-11-11.

| Compared | Result |
| --- | --- |
| `orders.csv` | 25 buys, the same in symbol, order type, limit, quantity and status |
| `trades.csv` | the same in quantity, price, fee and cash |
| `candidates.csv` | 63 names visited, the same decision for each |
| Cash and equity after | the same in both, to the paisa |
| `exits.csv` and `sizing.csv` | empty in both |

No order differs, which is what step 3 asked.

**What this plan could not show.** The account held nothing, so the
rebalance had no holding to size and the guard had nothing to pass
over. The plan shows that the run's orders are what they were. That
the guard stops the buy it is for rests on the tests, as step 3 said
it would.

**The one difference between the two plans is not the code's.** Two
names, MASKINVEST and ASTAR, had exactly the 127 candles a name needs
in the first plan's window and 126 in the second's, which begins two
days later and gained no session. Both went from `below_ma100` to
`history`; neither was buyable in either plan. With 2,354 names ranked
in place of 2,356, the names below the two move up in `rank` and in
`pct_rank`. None of the 63 decisions changed.

## Notes

- Found by an outside review of ADR-038 on 2026-12-25, which reproduced
  the refused sale. The table in Context is a second reproduction, with
  the partial fill added.
- ADR-038 names this ADR as a prerequisite of its locked-day rule.

The questions put to the owner, and how acceptance left them:

1. **The trim stays.** Option 3 is the form without it. The owner
   accepted the Decision as written: a decrease still goes.
2. **A switch or not.** The Decision has none, and the owner accepted it
   without one.
