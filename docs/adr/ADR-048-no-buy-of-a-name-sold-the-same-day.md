# ADR-048: No buy of a name sold the same day

- **Status**: Implemented
- **Date**: 2026-12-25
- **Last Updated**: 2026-12-27
- **Author**: Aditya Zagade

## Context

A run sells in three steps and buys in two. Step 7 sends the exits,
step 8 sells to cover a withdrawal larger than the cash, and step 9, the
size rebalance, trims. Step 9 then increases holdings below their
target, and step 11 opens new positions.

Two rules keep a run from buying what it has sold:

- **Step 11** passes over a name with the sold-this-run mark. The mark
  is set by a sale that closes a position and by any exit that filled.
- **Step 9** does not increase a holding the run tried to exit
  (ADR-047).

They leave two ways open:

- **A withdrawal sale sets no mark and is no exit.** It sells part of
  the worst-ranked holding. If the rebalance is due, its trims bring in
  cash, and the holding it has just sold from, now further below its
  target, is bought back up.
- **A second run on the same date knows nothing of the first.** The
  mark and the intents live in one run. A name the morning's run sold
  on its trailing stop, still ranked inside the cut-off, is a candidate
  for a run later that day. ADR-046 would close that one case by
  another route.

The first, on the pipeline as it stands, against `FakeBroker`: two
holdings on the same price series, 1,000 FAT and 40 LOW, LOW ranked
last, cash Rs 1,000 short after a withdrawal.

| Step | Order | LOW held after |
| --- | --- | --- |
| 8, the withdrawal sale | Sell 8 LOW | 32 |
| 9, the trim | Sell 948 FAT | 32 |
| 9, the increase | Buy 20 LOW | 52 |

The second was read off step 11 and not reproduced.

What it costs:

- **Two sets of charges for nothing.** Sold and bought back, the eight
  shares pay the sale's charges, a DP charge of Rs 15.34 and the buy's
  charges, to end where they began.
- **Intraday brokerage.** Zerodha does not treat it as delivery. Its
  support page: when holdings are sold and bought back the same day
  under CNC, "intraday charges will be applicable for both orders,
  regardless of the quantity bought back". That is 0.03% of each order,
  or Rs 20 if that is less, plus GST. Its example is 100 shares held,
  50 sold in the morning and 25 bought back after noon.
- **A ledger that cannot follow.** ADR-040 books the delivery schedule.
  A round trip is charged otherwise, in ways the page does not fully
  state, so the ledger's cash and the account's part company.

How often: rarely. The first way needs a withdrawal above the cash, a
rebalance that is due, a bull regime, and the sold holding below its
target. The account has had no withdrawal. None of the nine replays
saved under `runs/backtests/` has a withdrawal sale, because a replay
has no cash flows. The second way needs two runs that trade on one
date. It is still an order a run should not send.

## Decision

**A run buys no name that has a sale booked on the run's date.**

- **The test is the ledger's rows and the run's own.** A name is sold
  today when a SELL row dated the run's IST date is in the trades
  ledger or among the rows this run has booked. A row exists only for
  what filled. This is the same reading ADR-040 uses to book the DP
  charge once a stock a day.
- **Step 9 passes over the increase.** The holding's row in
  `sizing.csv` reads `SKIP:sold_today`. It is the last test before the
  order, after ADR-047's, so a row that reads `SKIP:exit_wanted` keeps
  that reason.
- **Step 11 passes over the candidate.** Its row in `candidates.csv`
  reads `SKIP:sold_today`. A name with this run's own mark still reads
  `SKIP:sold_this_run`.
- **A sale is never held back.** An exit, a withdrawal sale, a trim or
  the kill switch sells a name bought earlier that day. That round trip
  is charged as intraday too. It is rarer still, and a run that will
  not sell is the worse fault.
- **A plan counts its own sales and nothing else's.** `PLAN_ONLY=1`
  writes no ledger row, so an earlier plan of the same day bars
  nothing, and a plan after a real run sees that run's rows.
- **No setting.** The next run, on a later date, sizes and buys the
  name as any other.

This changes behaviour only on a run that sells from a holding and
would then add to it, and on a second run of a day on which the first
one sold. Every other run trades as it does today.

## Consequences

### Positive

- A run no longer pays two sets of charges, and intraday brokerage, to
  end where it began.
- ADR-040's delivery schedule holds for every buy a run makes.
- The reason is in `sizing.csv` and `candidates.csv`, name by name.

### Negative

- A holding sold from for a withdrawal stays below its target until the
  next rebalance, up to two weeks.
- A name sold in the morning cannot be bought that day, whatever
  changed by the afternoon. A run decides on the candles through the
  day before (ADR-037), so nothing it reads does change.
- One more value in the `action` and `decision` columns.
- One more read of the trades ledger in a run.
- A default change with no switch. An owner who disagrees reverts the
  commit.

### Neutral

- The golden files should not move: neither fixture week has a
  withdrawal sale or a second run of a date. If one moves, the diff
  says which name (ADR-009).
- A replay is not affected. Each run date is its own date, and a replay
  has no withdrawal.
- The sale after a same-day buy stays possible. ADR-040's WARNING names
  it, and ADR-042's comparison with the broker would show its cost.

## Alternatives Considered

### Option 1: Status quo

**Pros:**

- No change to the live pipeline.

**Cons:**

- The table in Context, and a ledger ADR-040 cannot keep true.

### Option 2: Set the sold-this-run mark on every sale

**Pros:**

- No read of the ledger. Step 11 already honours the mark.

**Cons:**

- Step 9 does not read the mark, so it would need a guard of its own
  all the same. A second run of the day stays open.

### Option 3: Book intraday charges on a round trip

ADR-040's schedule would match the buys of a date against its sales.

**Pros:**

- The ledger follows whatever the run does.

**Cons:**

- Zerodha's page states the brokerage and not the rest: whether the DP
  charge is taken, and which quantity pays which transaction tax. The
  churn is still paid for. Not sending the order needs none of it.

### Option 4: Size the withdrawal sale so that the rebalance agrees

Sell for a withdrawal only what the rebalance would trim.

**Cons:**

- Step 8 would have to run step 9's sizing first. The worst-ranked
  holding is sold first for a reason: it is the one the strategy
  wants least.

### Option 5: Bar the sale of a name bought the same day as well

**Cons:**

- An exit that is not sent is the fault ADR-041 and ADR-047 were
  written against. The cost of the round trip is small beside it.

## Implementation Plan

1. **The guard**, one commit: one function in `ledger.py` that names
   the stocks sold on a date, from the ledger file and the run's rows;
   `resize_positions` and `buy_candidates` and their docstrings. Tests
   in `tests/test_pipeline.py`, against `FakeBroker`:
   - the table in Context ends with LOW at 32 and a row that reads
     `SKIP:sold_today`;
   - a second run on the same date does not buy a name the first sold,
     and a run on the next date does;
   - a decrease of such a holding still goes;
   - a name bought earlier that date is still sold by an exit;
   - a plan counts its own sales and writes nothing;
   - a holding with an exit intent still reads `SKIP:exit_wanted`.
2. **Docs**: `ONBOARDING.md`, steps 9 and 11.
3. **Validation before Implemented.** Suite green, golden files unmoved,
   `uv run ty check` clean. Then the owner's `PLAN_ONLY=1` run: no order
   differs from the plan before the change.

## References

- ADR-017 (nothing changes unless a trade was placed), ADR-019 (a
  position is what filled), ADR-022 (one place books a trade), ADR-027
  (when the rebalance is due), ADR-034 (a decrease always goes),
  ADR-037 (what a run reads), ADR-040 (the charge schedule), ADR-042
  (the comparison with the broker), ADR-046 (the trailing stop as an
  entry filter), ADR-047 (no increase in a holding the run tried to
  exit)
- `src/stocks_on_the_move/pipeline.py` (`raise_cash_if_needed`,
  `resize_positions`, `buy_candidates`), `context.py` (`Portfolio`),
  `ledger.py` (`record_trade`)
- Zerodha support, *Why was I charged brokerage on delivery trades?*:
  <https://support.zerodha.com/category/account-opening/resident-individual/ri-charges/articles/brokerage-charged-for-partial-delivery>
  (read 2026-12-25)

## Implementation Status

Accepted by the owner on 2026-12-27, as written. Built that day, and
Implemented that day on the owner's plan run, which is recorded at the
end of this section.

What was built:

- **The guard**, in `resize_positions` and `buy_candidates`. Both ask
  `sold_today` in `ledger.py`, the reading of the day's booked sales
  that ADR-040 brought for the DP charge: the ledger's rows of the
  run's IST date and the rows the run has booked. In the rebalance it
  is the last test before the order, after ADR-047's. In the buys it
  follows the test of the run's own mark, so `SKIP:sold_this_run`
  reads as before and `SKIP:sold_today` names a sale by an earlier run.
- **Tests** in `tests/test_pipeline.py`, against `FakeBroker`. The
  table in Context ends with LOW at 32 and `SKIP:sold_today`, as a
  paper run and as a plan, which writes no ledger. A second run of the
  date does not buy what the first sold; the next day's run does. An
  earlier plan of the day bars nothing. A decrease of a holding sold
  from that day still goes, a holding not sold from is topped up as
  before, and a name bought earlier that date is still sold by an
  exit, with ADR-040's WARNING. Three of them fail with the guard
  taken out, each for the buy it stops. That an exit intent keeps
  `SKIP:exit_wanted` is held by ADR-047's own test of the partial
  fill, where a sale is booked too.
- **Docs**: steps 9 and 11 in `ONBOARDING.md`.

Checked on 2026-12-27: 602 tests pass with the golden files unmoved,
and `ruff` and `uv run ty check` are clean. A replay of 4.5 years of
NIFTY 500 on the owner's cache wrote the same files byte for byte with
the guard as without it.

The owner's plan run of 2026-12-27, `runs/2026-12-27/145245-plan`, ran
the code as built (`e04ca7d`) with `PLAN_ONLY=1` and `CHARGE_MODEL=flat`
and completed. The plan before the change is that of 2026-12-25,
`runs/2026-12-25/124418-plan`, on `310e602`. Both read the candles of
24 December, the last session before each.

| Compared | Result |
| --- | --- |
| `orders.csv` | 25 buys, the same in symbol, order type, limit, quantity and status |
| `trades.csv` | the same in quantity, price, fee and cash |
| `candidates.csv` | 63 names visited, the same decision for each |
| Cash and equity after | the same in both, to the paisa |
| `exits.csv` and `sizing.csv` | empty in both |

No order differs, which is what step 3 asked.

**What this plan could not show.** The account held nothing and the
ledger holds no sale. Of the 63 names the buys visited, 62 went through
the guard's test and none was barred. The rebalance had no holding to
size. That the guard stops the buy it is for rests on the tests.

**The one difference between the two plans is not the code's.** Two
names, MASKINVEST and ASTAR, had exactly the 127 candles a name needs
in the first plan's window and 126 in the second's, which begins two
days later and gained no session. Both went from `below_ma100` to
`history`; neither was buyable in either plan. With 2,354 names ranked
in place of 2,356, the names below the two move up in `rank` and in
`pct_rank`. None of the 63 decisions changed.

## Notes

- Found by an outside review of ADR-040 on 2026-12-25, which reproduced
  the withdrawal sale and the buy-back. The table in Context is a
  second reproduction.
- This ADR and ADR-040 do not depend on each other. Whichever lands
  first brings the function that reads a date's sales.

What we do not know:

- **What Zerodha charges on a round trip besides the brokerage.** The
  page does not say whether the DP charge is taken on a sale that is
  bought back, or which quantity pays transaction tax at which rate.
- **Whether a second run of a day has ever bought back.** Not looked
  for; the trades ledger holds no row yet.

The questions put to the owner, and how acceptance left them:

1. **The ledger's rows, or this run's alone.** Reading only the run's
   own rows was smaller and left a second run of the day open.
   Accepted as the Decision has it: the ledger's rows of the date and
   the run's own.
2. **A switch or not.** The Decision has none, as ADR-047 has none, and
   the owner accepted it without one.
