# ADR-046: No entry below the trailing stop

- **Status**: Proposed
- **Date**: 2026-12-24
- **Last Updated**: 2026-12-24
- **Author**: Aditya Zagade

## Context

A holding is sold when its last close is below its trailing stop: the
highest close of the last 40 sessions less `EXIT_MULTIPLE`, 5, times the
20-day ATR. `exit_check` applies it every week.

Nothing applies it at entry. `disqualification()` has six tests: the
series, the price band, the trend average, volume, the ATR ceiling and
the gap. A name can pass all six, rank in the top fifth, and sit below
its stop. The run buys it. A week later it is a holding, the exit step
reads the same kind of snapshot, and if the name has not recovered it is
sold.

In the owner's saved replays:

| | Every NSE equity, one year | NIFTY 500, 2022-2026 |
| --- | --- | --- |
| Entries | 97 | 477 |
| Bought below the stop | 19 | 14 |
| ... sold whole at the next run | 14 | 11 |
| ... of those, sold at a profit | 5 | 5 |
| ... average result of those round trips | -2.0% | -1.3% |

So it is not always a loss: 10 of the 25 made money. Each of the 25
still paid two sets of charges for a position the rules did not mean to
keep, and the Rs 15.34 DP charge on the way out (ADR-040).

**It has no measured return.** In the long replay outside the
repository, on the 500 most traded names over 2016-2026 before tax,
adding the test moved the result from 12.7% to 12.8% a year on Rs 1 lakh
and from 14.0% to 14.1% on Rs 10 lakh, and trades from 230 to 225 a
year. The spread between weekdays in the same table is 1.5 points or
more. On the whole exchange, where the first column says it happens to
one entry in five, the long replay was not run with and without it.

## Decision

The entry test and the exit test agree on the same snapshot.

- **`disqualification()` gains a seventh test, `trailing_stop`**: a name
  whose last close is below its stop level may not be opened. It calls
  the same `trailing_stop()` the exit calls, with the same
  `EXIT_MULTIPLE` and the same windows. There is no new setting.
- **It is the last test in the order**, so no reason already written in
  a table changes: a name that fails an earlier filter keeps that
  reason.
- **The name stays in the ranking** (ADR-033) with `qualified` false and
  the reason `trailing_stop`. `universe.csv` reads `disqualified`;
  `candidates.csv` reads `SKIP:disqualified:trailing_stop`.
- **A holding is unaffected.** Its exit already fires on the same test.
  A top-up of a disqualified holding is already refused (ADR-034).

This changes default behaviour: from the first run after it lands, a
name below its stop is passed over and the next name down the ranking is
considered.

## Consequences

### Positive

- The run stops opening positions that its own exit rule would close on
  the same evidence.
- Fewer one-week round trips. In the all-NSE replay 19 of 97 entries
  were below the stop, and 14 of those were sold at the next run.
- The reason is in the tables, name by name.

### Negative

- No return is claimed for it. It is a consistency fix.
- It also gives up the entries that worked: 10 of the 25 above.
- A name passed over this week may have left the top fifth by the time
  it is back above its stop.
- The golden files move. CLIFF is ranked first and held in both fixture
  weeks and is sold on its stop: its `qualified` cell in `ranking.csv`
  and its `status` and `reason` in `universe.csv` change. No trade is
  expected to move. If one does, a fixture name was being bought below
  its stop, and the diff says which (ADR-009).
- A default change with no switch. An owner who disagrees reverts the
  commit.

### Neutral

- Under `rank_scope="qualified"`, which no live run uses, such a name
  leaves the ranking altogether, as any disqualified name does.
- ADR-030, still Proposed, retires the trailing stop and
  `EXIT_MULTIPLE`. If it is accepted, this test goes with them.

## Alternatives Considered

### Option 1: Status quo

**Pros:**

- No change to a rule that has no measured cost on liquid names.

**Cons:**

- One entry in five on the whole exchange is a position the exit rule
  already disowns.

### Option 2: The same test behind a setting, off by default

**Pros:**

- No default change; the golden files stay.

**Cons:**

- A switch that lets the entry rule and the exit rule disagree, which is
  the thing being fixed, and one more line of `.env` to explain.

### Option 3: A separate, tighter test at entry

For instance, no entry within two ATRs of the stop.

**Cons:**

- A new parameter with no run behind it.

### Option 4: Leave it for ADR-030

**Pros:**

- If the stop is retired the question goes away.

**Cons:**

- ADR-030 has been Proposed since September and may stay so. Until it is
  decided the round trips continue.

## Implementation Plan

1. **The test**, one commit: `disqualification()` and its docstring.
   Tests in `tests/test_rules.py`: a name below its stop that passes all
   else is ranked, not qualified, with the reason `trailing_stop`; a name
   that also fails an earlier filter keeps the earlier reason; the level
   is the one `exit_check` reports for the same snapshot. In
   `tests/test_pipeline.py`: such a name is not bought, reads
   `SKIP:disqualified:trailing_stop`, and the next name is.
2. **The golden files**, regenerated with `--update-golden`, the diff
   reviewed by the owner before it is committed.
3. **Docs**: `ONBOARDING.md`, the list of entry filters.
4. **Validation before Implemented.** Suite green, `uv run ty check`
   clean. Then the owner's `PLAN_ONLY=1` run: `candidates.csv` shows the
   new reason only on names inside the cut-off that pass every earlier
   filter, and no exit decision differs from the plan before the change.

## References

- ADR-021 (pure rules over one snapshot), ADR-033 (rank the universe,
  qualify for entry), ADR-034 (a top-up follows the entry filters),
  ADR-030 (the proposal that retires the stop), ADR-009
- `src/stocks_on_the_move/rules.py` (`disqualification`,
  `trailing_stop`, `exit_check`), `pipeline.py` (`buy_candidates`,
  `resize_positions`), `params.py` (`stop_window`, `exit_multiple`)
- The research kit beside this checkout,
  `../stocks-on-the-move-research/`: `REPORT.md` sections 4 and 12.3;
  `research/check_stop_entries.py` and `entry_vs_stop.py` for the counts

## Notes

- The research report's first edition called such an entry "a round trip
  that cannot win". That was wrong and is withdrawn there: 10 of 25 won.

Put to the owner:

1. **A switch or not.** The Decision has none. Option 2 is the form with
   one.
