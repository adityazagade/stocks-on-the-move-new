# ADR-043: A resize interval that can be switched off, and a trim above a hard cap

- **Status**: Superseded by [ADR-055](ADR-055-an-account-that-is-invested-by-default.md)
- **Date**: 2026-12-24
- **Last Updated**: 2026-12-30
- **Author**: Aditya Zagade

## Context

Every twelve days or more, step 9 moves each holding back to its ATR
target (ADR-027). The interval is a constant in `StrategyParams`. A
backtest can change it with `--set resize_after_days=`; a live run
cannot.

The size rebalance does two things, and only one of them is its purpose.

**It trades a great deal.** In the replays below it is 57% to 65% of all
trades, and the first sale of a stock on a day pays the Rs 15.34 DP charge
whatever its size (ADR-040). These are estimates of the outside engine of
ADR-044, under today's universe and sizing rules (ADR-052), on NSE's files
with the delisted companies: a year's return after costs and tax, the mean
of five weekdays, and in brackets the worst fall of the worst weekday,
with a rebalance due after 12, 28 or 91 days or never. The last two
columns are 12 days and never:

| Period, `RISK_FACTOR`, capital | 12 days | 28 days | 91 days | Never | Trades a year | Cost a year |
| --- | --- | --- | --- | --- | --- | --- |
| 2016-2026, 0.001, Rs 1 lakh | 6.4% (-34%) | 7.3% (-34%) | 8.1% (-35%) | 9.3% (-33%) | 537, 231 | 3.9%, 1.9% |
| 2016-2026, 0.001, Rs 10 lakh | 9.1% (-33%) | 9.3% (-34%) | 9.6% (-36%) | 10.5% (-35%) | 651, 229 | 1.6%, 1.2% |
| 2016-2026, 0.002, Rs 1 lakh | 14.1% (-48%) | 14.8% (-46%) | 16.0% (-44%) | 15.6% (-43%) | 487, 199 | 3.4%, 2.1% |
| 2016-2026, 0.002, Rs 10 lakh | 15.7% (-38%) | 15.8% (-42%) | 16.9% (-41%) | 16.0% (-38%) | 518, 195 | 2.2%, 1.6% |
| 2011-2015, 0.001, Rs 1 lakh | 1.3% (-26%) | 2.4% (-24%) | 4.7% (-21%) | 5.7% (-22%) | 510, 208 | 6.3%, 3.1% |
| 2011-2015, 0.001, Rs 10 lakh | 5.6% (-21%) | 5.7% (-21%) | 6.9% (-21%) | 7.5% (-23%) | 590, 208 | 2.4%, 1.7% |
| 2011-2015, 0.002, Rs 1 lakh | 6.7% (-32%) | 8.5% (-32%) | 11.0% (-32%) | 11.1% (-32%) | 449, 174 | 6.3%, 3.4% |
| 2011-2015, 0.002, Rs 10 lakh | 11.3% (-30%) | 10.5% (-30%) | 12.4% (-31%) | 12.8% (-31%) | 468, 172 | 3.2%, 2.3% |

Never is ahead of 12 days in every row, by 0.3 to 4.5 points a year. At
0.001 it is ahead on each of the five weekdays in all four rows, by 1.1 to
5.1. At 0.002 it is not ahead on 5 of the 20, and the spread between
weekdays, 1.5 to 7.5 points, is as wide as the gain. The weekdays share
their prices, so they are not separate trials. The saving in trades and
in cost shows in every row.

The engine is not the package. It writes off a holding that has stopped
trading after an interval of its own, shorter than ADR-039's, and does not
follow the rest of ADR-039's accounting. The rows are comparable with each
other, and are not a forecast of the account.

**It is the only rule that sells a winner down.** `MAX_WEIGHT` caps a
position when it is opened and at each rebalance, and nowhere else. The
largest share of the account one holding reached at a day's close, on any
weekday, in the same replays:

| Prices | Every 12 days | Never | Never, with the trim below |
| --- | --- | --- | --- |
| NSE's files, 2011-2026 | 12% | 15% | 15% |
| Kite's candles, 2016-2026 | 12% | 25% | 17% |

The trim is a rule that sells any holding above 15% of the account back to
10%. Averaged over the five weekdays, a replay made between 0 and 0.2
trims on NSE's files, and between 0 and 1 on Kite's candles. It moved a
row's return by 0.3 points at most, and on NSE's files by less than 0.01.
What it buys is a limit on one holding, and not a return.

The engine trimmed before its rebalance and had none of the refusals
below, so these figures are of a rule close to the one decided here.

## Decision

Two settings, both defaulting to what the run does today. This ADR
supersedes ADR-027, whose Decision fixes the twelve days and what a
missing state file means. The rest of ADR-027 is carried forward and
written out in point 1.

1. **`RESIZE_AFTER_DAYS`**, a whole number, 0 or more, default 12.
   - Above 0 the rule is ADR-027's with the number in the setting. A
     rebalance is due when `strategy_state.json` records none, when the
     run date is at least that many days after `last_resize_date`, or when
     `FORCE_RESIZE=1`.
   - **`0` switches the rebalance off**, with a state file and without
     one. Step 9 writes an empty `sizing.csv`, records
     `resize_performed: false` and leaves `last_resize_date` alone.
     `FORCE_RESIZE=1` still forces one.
   - Carried forward from ADR-027: the state file and `STATE_FILE`; the
     date is written when a rebalance was performed, whether or not it
     traded, and before its first trade; `run.json` records it before and
     after. A plan reads the file and never writes it, also when the
     rebalance is forced.
2. **`TRIM_ABOVE_WEIGHT`**, 0 to 1, default 0, which is off. Between 0 and
   1, every run sells a holding worth more than that fraction of equity
   down to `MAX_WEIGHT` of equity, right after step 9 and before the new
   buys. It is a safeguard on the day of a run. It is no ceiling between
   runs, after a sale that did not fill, or for a holding it had to leave.
   - **One valuation.** One batch of quotes is read for all holdings
     before the first trim, and every weight and the equity are cut from
     it. A holding's price is its quote, or its last close where no quote
     came back (ADR-042). Equity is cash and the holdings at those prices.
     An order still goes out at the price the executor reads for it.
   - **A quote of nought** never comes from Kite: the adapter takes it for
     no quote. From a replay it is a holding written down to nothing, and
     it stands. The holding then counts for nothing, weighs nothing and is
     not trimmed, and the last close is not put in its place. A quote
     below nought, or one that is no finite number, is no quote.
   - **The quantity.** What is kept is `MAX_WEIGHT` of equity at the
     holding's quote, rounded down. A share dearer than that is kept at
     none: the position is closed, as a rebalance closes it.
   - **It is a sale**, with the reason `trim`. It goes in any regime, with
     an empty ranking, and whatever holds back the buys, as a decrease of
     step 9 does. A name trimmed is not bought back that day (ADR-048).
   - **When the valuation cannot be trusted nothing is trimmed**, and a
     WARNING says why. `SKIP:unvalued`: a holding has neither a quote nor
     a usable close, so the account looks smaller than it is and every
     other holding larger. `SKIP:no_equity`: the equity is not a finite
     number above 0. Every holding's row reads it, with no weight. This
     looks at the trim's own prices, and not at what an earlier step of
     the run found.
   - **A holding above the line is left alone** in these cases, and the
     first that applies is what its row reads:
     1. `SKIP:no_price`: it has no quote of its own. A last close counts
        in the equity and does not sell.
     2. `SKIP:orders_today`: an earlier live run of the same day left an
        order that may have filled, of any stock, or a table that cannot
        be read. This is ADR-042's reading of the day's `orders.csv`, made
        here whatever `RECONCILE` says.
     3. `SKIP:unconfirmed`: the comparison with the broker (ADR-042), as
        it was made before this run's first trade, does not bear out the
        ledger's count. Its verdict on the holding is `fewer`, `absent` or
        `traded_today`; or the holding is one the instrument list no
        longer names and that could not be followed; or the holdings
        could not be read, or the comparison itself failed. `match` and
        `more` let the trim through. So do a failed read of the funds
        alone, and a run that compares nothing: `RECONCILE=off`, a paper
        run, a replay.
     4. `SKIP:sold_today`: a sale of it is booked on the run's date.
     5. `SKIP:sale_tried`: this run has tried to sell it and nothing
        filled.

     The next run looks at it again. The second and third are there
     because a run can die after its sale fills and before it is booked.
     The ledger then has the old count, and the next run would sell the
     same shares again. An exit has that gap today. A rebalance's date
     closes it for the length of the interval, unless one is forced, and
     a trim has no date.
   - **The table.** `trims.csv` has a row for every holding: `symbol`,
     `qty`, `price`, `weight`, `target_qty`, `action`. `price` is the one
     used in the valuation. `target_qty` is filled for a holding above the
     line that has a quote. At or under the line the action is `HOLD`.
     What cannot be worked out is empty. With the setting at 0 or 1 the
     table is not written.
   - The kill switch path has no trim.
3. **What the settings accept**, in `Settings` and again in
   `StrategyParams`, where `--set` is held to it on the values as they end
   up together.
   - `MAX_WEIGHT` is finite, above 0 and at most 1, as the setting is
     already.
   - A `TRIM_ABOVE_WEIGHT` between 0 and 1 is above `MAX_WEIGHT`.
   - `RESIZE_AFTER_DAYS=0` with `TRIM_ABOVE_WEIGHT=0` refuses to start,
     naming both: with the rebalance off nothing else limits a holding
     after entry.
   - `TRIM_ABOVE_WEIGHT=1` is the way to say that this is wanted. It never
     trims, whatever the cash.

The pair that was tried is `RESIZE_AFTER_DAYS=0` with
`TRIM_ABOVE_WEIGHT=0.15`.

**The defaults do not move here.** The table makes a case for switching the
rebalance off. That changes what the account trades, so it is the
owner's decision, taken in `.env` or by an ADR of its own. This ADR does
not touch `RISK_FACTOR` either.

**After a rebalance** a holding can still be above the line. Step 9 sizes
on the close before the run and the trim weighs at the quote, so a
holding topped up in a run can be sold down in the same one if its price
has risen far enough in between. With the default `MAX_WEIGHT` and a line
at 15% that is a rise of about half. It costs a round trip, and the
rule is left as it is.

**The first run after a switch.** `RESIZE_AFTER_DAYS=0` trades nothing by
itself. `TRIM_ABOVE_WEIGHT=0.15` sells down, in one run, whatever is above
15% that day. Setting `RESIZE_AFTER_DAYS` back from 0 makes a rebalance
due as soon as the last one is that old, as a rule at once, and every
holding is resized in that run. Each of the three is read as a
`PLAN_ONLY=1` run first.

## Consequences

### Positive

- The owner can stop the trades that cost the most for what they do,
  with two lines in `.env` and no code change.
- A holding's size can be limited on every run without the rebalance.
- A longer interval can be chosen as well, live and in a backtest.

### Negative

- With the rebalance off, a holding that has fallen far below its target
  is never topped up, and one that has grown is cut only at the trim's
  line. Position sizes stop tracking volatility after entry. That is the
  trade being offered.
- The case for never over 91 days is thin: at 0.002 over 2016-2026 the 91
  days were ahead.
- The trim's evidence is one threshold and one target, on a handful of
  sales.
- The trim sells on a valuation. A holding whose quote is already on a
  split's new basis while the ledger has the old count is valued at a part
  of its worth until the owner corrects it, and every other holding looks
  larger by that much.
- A second live run on a day trims nothing if the first sent an order that
  may have filled, for whichever stock. A holding above the line then
  waits for the next run day.
- With `RECONCILE=off`, a trim that filled and was not booked can be sent
  again on a later day. Nothing the run reads then would show it.
- Two more settings, and a combination that refuses to start.
- `0` changes meaning for a backtest. Today `--set resize_after_days=0`
  makes a rebalance due on every run, because the test is "fewer days
  than that". Here it means never, and every run is `1`.
- ADR-027 reads Superseded in the index though most of it stands. Point 1
  says what is carried forward.

### Neutral

- With the defaults no trade changes, no table is added and the golden
  files do not move.
- `resize_after_days` stays a `StrategyParams` field, so an existing
  `--set resize_after_days=` backtest keeps working for any value but 0
  (Negative).
- Twelve days stays what a run does unless told otherwise.
- The console says of such a step 9 `not performed`, where it says
  `not due` today.

## Alternatives Considered

### Option 1: Status quo, twelve days in code

**Pros:**

- The book's cadence; nothing to configure wrongly.

**Cons:**

- More than half of all trades, with a fixed charge on the first sale of
  a stock on a day, and no way for the owner to choose otherwise.

### Option 2: The setting without the trim

**Pros:**

- One setting, not two, and no rule that sells on a valuation. On NSE's
  files the trim did next to nothing.

**Cons:**

- The 25% holding in Context. The 10% cap would become a cap at entry
  only, without anyone having decided that.

### Option 3: Resize only a position that is far from its target

A tolerance band: act when a holding is 25% or 50% off.

**Pros:**

- Keeps sizes near their targets with fewer trades.

**Cons:**

- In the research report's first edition it landed between the two on both
  trades and return. One more number to choose, for a middle result.

### Option 4: A longer interval and no off switch

**Pros:**

- Sizes still follow volatility, a few times a year. 91 days had most of
  the gain in the table.

**Cons:**

- It rules out the case with the fewest trades. The setting in the
  Decision allows both.

### Option 5: Switch it off with a very large interval

**Pros:**

- `0` keeps the meaning it has today.

**Cons:**

- A magic number in `.env`, and the settings cannot tell "off" from
  "rarely", so they cannot ask for a trim beside it.

### Option 6: The trim before the rebalance

**Pros:**

- Its cash is there for the top-ups.

**Cons:**

- On a run that rebalances, a holding above the line is sold twice, to
  `MAX_WEIGHT` and then to its target.

## Implementation Plan

1. **The interval**, one commit: `RESIZE_AFTER_DAYS` in `settings.py` and
   through `StrategyParams.from_settings`; the off case in
   `resize_positions`; `FORCE_RESIZE`'s description; the console's word;
   `.env.example` regenerated. Tests: 0 rebalances nothing with a state
   file and without one, and leaves the file as it was; `FORCE_RESIZE=1`
   overrides 0 and writes the date, and in a plan writes nothing; 12 and
   an interval of another length are due when they were; a negative number
   is refused.
2. **The trim**, one commit: `TRIM_ABOVE_WEIGHT`, the step, `trims.csv` in
   the run directory and the console, the checks of point 3. Until this
   commit `RESIZE_AFTER_DAYS=0` stands alone, so the two go to `main`
   together. Tests:
   - a holding at 16% is sold to 10%, one at 14% is left, and one at the
     line exactly is left;
   - it goes in a bear regime, with an empty ranking and with the buys
     held back;
   - each `SKIP` of point 2, the order among them, and what the row then
     holds; a holding without a quote whose close counts in the equity;
     a replay's holding at a quote of nought, which is not valued at its
     close; every verdict of the comparison, a failed read of the holdings
     and one of the funds alone; a holding topped up by step 9 of the same
     run, which the trim may still sell;
   - a live run that dies after its trim filled and before it was booked:
     a second run that day trims nothing, and one on the next day leaves
     the holding, under its symbol and under one it was followed to;
   - a sale that does not fill, or fills in part, leaves what is left;
   - a share dearer than `MAX_WEIGHT` of equity is closed;
   - a trimmed name is not bought back by step 11, in a run and in a plan;
   - a rebalance that fills in full, at a quote equal to the close,
     leaves it nothing to do; one that tops up a holding whose quote has
     risen past the line is followed by its trim;
   - a plan shows it and writes nothing; the kill switch has none;
   - each refused combination names its variables, from the environment
     and from `--set`, and `MAX_WEIGHT` out of its range is refused from
     `--set`; `TRIM_ABOVE_WEIGHT=1` trims nothing, with cash below nothing
     as well.
3. **Docs**, one commit: `ONBOARDING.md` on the steps, sizing, the files
   and the glossary.
4. **Validation before Implemented.**
   - The suite, `uv run ty check` and the hooks are green, and the golden
     files and the pinned replay are untouched.
   - At the defaults, the new code and the code before it write the same
     files, byte for byte, in the two pairs of replays of ADR-052's
     validation. `params.json` is compared by its fields: it differs in
     the two new settings, the new parameter and the scratch paths, and
     in nothing else.
   - With the rebalance off and the trim on, the package and the outside
     engine make the same trades, refusals and equity over one-year
     replays on Kite's candles. The engine is first given the order and
     the refusals decided here. At least one trim must have filled in
     what is compared. Where 15% gives none, a line nearer to
     `MAX_WEIGHT` is used, and the record says which replay had it.

   **Follow-up, by hand:** the owner's `PLAN_ONLY=1` run before either
   setting is changed in `.env`.

## References

- ADR-027 (superseded by this one), ADR-034 (a top-up is new money and
  follows the entry filters), ADR-040 (the DP charge), ADR-042 and
  ADR-051 (what a holding is valued at, the comparison with the broker,
  the orders of the day), ADR-044 and ADR-052 (the engine, the universe),
  ADR-048 (no buy of a name sold the same day)
- `src/stocks_on_the_move/params.py` (`resize_after_days`),
  `pipeline.py` (`resize_positions`), `reconcile.py`
  (`unsettled_orders`), `rules.py` (`size`), `settings.py`
  (`force_resize`, `max_weight`)

## Implementation Status

- 2026-12-30: Accepted. The owner asked that day for the reviewer to
  review this ADR, for the two of us to agree on it, and for it to be
  accepted once the reviewer said so. The reviewer accepted the third
  revision as it stood. ADR-027 is marked Superseded in the same commit.
- 2026-12-30: Built, reviewed and Implemented, as the plan has it: the
  interval, the trim and the documents, one commit each, and a fourth
  with the reviewer's four corrections. Two of them were unwanted sales.
  In floats a holding at the line came a hair above it, and a target of
  100 shares a hair under 100, so the trim now works in exact fractions.
  And with only the funds read failing, a holding the instrument list no
  longer names passed as confirmed. The reviewer then approved the code
  and agreed to this status once the replays below did.

**The validation of step 4**, on the corrected code. The suite of 2,030
tests passes on Python 3.13 and 3.12, with `uv run ty check` and the
hooks, and the golden files and the pinned replay are untouched. Of 42
small wrong changes tried against the new code a test notices 41. The
other compares the weights as floats instead of the exact values, and no
amount in whole paise that an account could hold tells the two apart.

At the defaults the new code and the code before it wrote the same files,
byte for byte, in both pairs:

| Pair | Run dates | Trades | Refusals | Rows of the rankings |
|---|---|---|---|---|
| NSE's files, 2016-01-06 to 2026-12-23 | 573 | 5,610 | 48 | 359,926 |
| Kite's candles, 2025-12-24 to 2026-12-23 | 53 | 223 | 2 | 51,007 |

The equity, the exits, the sizes and the universe tables are the same as
well. `params.json` differs by the two settings, the new parameter and the
scratch paths.

With the trim on, the package and the outside engine made the same trades
in the same order, the same refusals and the same equity to the paisa in
five one-year replays on Kite's candles, each with `RISK_FACTOR=0.002`:

| Run dates | `RESIZE_AFTER_DAYS` | `TRIM_ABOVE_WEIGHT` | `MAX_WEIGHT` | Trades | Trims |
|---|---|---|---|---|---|
| July 2020 to June 2021 | 0 | 0.15 | 0.10 | 262 | 1 |
| July 2020 to June 2021 | 0 | 0.11 | 0.10 | 265 | 4 |
| July 2025 to June 2026 | 0 | 0.11 | 0.10 | 170 | 2 |
| July 2020 to June 2021 | 0 | 0.07 | 0.06 | 275 | 9 |
| July 2020 to June 2021 | 12 | 0.065 | 0.06 | 693 | 2 |

No trim was refused in them. What the trim leaves alone rests on the
tests, since a replay has no broker to disagree with.

**Follow-up, by hand:** the owner's `PLAN_ONLY=1` run before either
setting is changed in `.env`.
