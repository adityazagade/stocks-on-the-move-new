# ADR-052: The most-traded 500 by default, and no floor in shares

- **Status**: Implemented
- **Date**: 2026-12-30
- **Last Updated**: 2026-12-30
- **Author**: Aditya Zagade

## Context

ADR-044 built `UNIVERSE_MOST_TRADED`, which ranks only the names with the
highest median rupee turnover, and left it off by default. It also left
the older rule alone: `MIN_VOLUME`, 10,000 shares a day on average over 20
sessions, below which a name is not bought. It said that taking the
second away is a test of its own.

The owner has read two plans with the mode on, on 2026-12-30, and asks
for both: the mode on by default at 500, and `MIN_VOLUME` removed.

**What the floor does once the mode is on.** It counts shares, so among
names already picked for their turnover it falls mostly on expensive ones.
In ADR-044's replays of the 500 on NSE's files, 2,824 run dates of
2016-2026 on five weekdays, it was the first entry filter that a ranked
name failed 6,750 times, 2.4 a date, for 56 names. Their median price was
Rs 8,031, and the most frequent were MRF, Procter & Gamble Hygiene,
Honeywell Automation, TTK Prestige and 3M India. 1,548 of the 6,750, 0.55
a date, were inside the top fifth that may be bought. These are not
orders it stopped: a name may fail another filter as well, or be out of
reach of the cash or the size. On the plan of 2026-12-30 it was the
reason for one of the 499 ranked names, MRF, which trades about Rs 41
crore a day in about 2,800 shares.

**What taking it away does to the result.** The outside engine of
ADR-044, corrected as described there, on NSE's files with the delisted
companies: the 500 most traded, today's rules, a year's return after
costs and tax, the mean of five weekdays. In brackets the worst fall of
the worst weekday:

| | With the floor | Without |
| --- | --- | --- |
| 2016-2026, 0.001, Rs 1 lakh | 6.4% (-34%) | 6.4% (-34%) |
| 2016-2026, 0.001, Rs 10 lakh | 9.0% (-33%) | 9.1% (-33%) |
| 2016-2026, 0.002, Rs 1 lakh | 14.3% (-44%) | 14.1% (-48%) |
| 2016-2026, 0.002, Rs 10 lakh | 15.5% (-41%) | 15.7% (-38%) |
| 2011-2015, 0.001, Rs 1 lakh | 1.2% (-26%) | 1.3% (-26%) |
| 2011-2015, 0.001, Rs 10 lakh | 4.8% (-21%) | 5.6% (-21%) |
| 2011-2015, 0.002, Rs 1 lakh | 6.2% (-33%) | 6.7% (-32%) |
| 2011-2015, 0.002, Rs 10 lakh | 10.8% (-31%) | 11.3% (-30%) |

0.001 and 0.002 are the `RISK_FACTOR`. The differences, from -0.2 to +0.8
points, are inside the spread between weekdays, which is 1.5 to 7.5
points. Few trades are behind them. By the mean of the five weekdays a
replay made 1,100 to 3,600 buys, and 0.6 to 13 of them were of a name the
floor would have refused. So no return is claimed for removing it. The
reason is that a count of shares is the wrong measure beside a turnover in
rupees: it keeps out MRF.

The engine's 20-day average counts a session without a candle as a zero,
where the repository takes the name's own last 20 candles. The two put a
ranked name on different sides of 10,000 four times, and each of the four
was under its moving average and could not be bought either way.

The case for the default is ADR-044's own. Over 2016-2026 the 500 were
well ahead of the whole exchange, with about half its costs and a smaller
worst fall, and over 2011-2015 they were behind by 0.1 to 1.5 points a
year. It is a decision about risk, cost and what can be measured.

## Decision

1. **`UNIVERSE_MOST_TRADED` defaults to 500.** `UNIVERSE_HOLD_RANK` stays
   0, which is then 750, and `UNIVERSE_MIN_PRICE` stays 10. 0 is still
   accepted and is the whole list. `StrategyParams` takes its default
   from the setting, as it does now, so a backtest starts from 500 as
   well.
2. **`MIN_VOLUME` is removed**: the setting, the parameter, the test in
   `disqualification()` and the reason `volume`. It goes whether the mode
   is on or off. A `MIN_VOLUME` left in `.env` is not read, like any
   variable that is no setting.
3. **`avg_vol_20` stays in `universe.csv`**, as a figure to read. Nothing
   decides on it, so it can no longer cost a name anything: where one of
   the 20 volumes is not a number the figure is blank. Today such a volume
   fails the whole snapshot, and a failed snapshot sells the holding.
4. **With `UNIVERSE_MOST_TRADED=0` no entry filter looks at how much a
   name trades.** The setting's description says so. A live run, and a
   plan of one, with 0 on the whole exchange logs a WARNING that says so.
   It holds nothing back. A paper run, a replay and the kill switch do
   not log it.
5. **`USE_FULL_NIFTY_UNIVERSE` is not changed.** It still chooses the
   list, and its default is the NIFTY 500 constituents. With that list
   the count of 500 leaves out next to nothing. What the new default
   brings such a run is the rest of ADR-044: no new position under
   Rs 10, no increase of a holding the ranking does not hold, a holding
   under that price judged by the usual exits, and one that has a score
   and no turnover figure sold as `unranked:turnover`.

**This replaces two things in ADR-044**: that the mode is off by default,
and that `MIN_VOLUME` stays as it is. **Everything else ADR-044 decided is
carried forward as it is written there**: the three settings, the turnover
and the place by it, the buyable set, the ranking over it alone, the
holdings kept outside it and how each step treats them, the empty ranking
and what the tables say. On acceptance ADR-044 is marked Superseded by
this ADR, in its status line and in the index, as ADR-001 has it, and is
otherwise left as written.

**What an `.env` says still stands.** `UNIVERSE_MOST_TRADED=0` there, or
any other count, goes before the new default. A `UNIVERSE_HOLD_RANK` of 1
to 499 with no count beside it is read today and does nothing; it is then
below the count of 500, and the run refuses to start and says so.

**The first run after this lands** is ADR-044's first run with the mode
on. Unless its ranking is empty it tries to sell every holding beyond rank
750 by turnover, and judges the rest against a cut-off that is at most 100
names at the default `CUT_OFF_PCT` of 0.20. It is read as a `PLAN_ONLY=1`
run first. An account with no holding has nothing to sell.

## Consequences

### Positive

- The run the owner means to make is the one with no variable in front of
  it. Forgetting `UNIVERSE_MOST_TRADED=500` on one Wednesday would today
  rank the whole exchange, and could sell most of a portfolio built on
  the 500.
- One measure of how much a name trades, in rupees, in place of two that
  disagree.
- A high-priced share can be bought when one share fits the size.
- A bad volume no longer fails the snapshot. With the mode on, a missing
  turnover figure still triggers ADR-044's exit rule.

### Negative

- **With the mode off nothing keeps out a name that hardly trades.** A
  replay still charges it more slippage, by its turnover, and buys it. The
  whole-exchange replays of ADR-044 had the floor. Without it the whole
  exchange is a different strategy, which has not been replayed.
- **The floor looked back 20 candles and the turnover looks back 126.** A
  median of 126 can stay high for some 63 candles after trading has
  dropped for good, and longer by the calendar where a name misses
  sessions. The floor caught such a name once it traded under 10,000
  shares, and nothing takes its place. The spread limit is for the series
  that need a limit order, `BE` and the like. An `EQ` share is bought at
  the market.
- A backtest saved before this and one made after it differ in both
  defaults. `params.json` has the count, and the older one also has
  `min_volume`.
- The golden files move, trades included. Tried in a scratch copy: in
  both weeks QUIETLY, third in the ranking and refused for its volume, is
  bought, and DELTA, the last buy before it, no longer fits under the
  ceiling of six positions. One quantity changes by a share with the cash.
  THINLY becomes buyable and is not reached. IDEAX-BE closes under Rs 10,
  so it leaves the ranking, which has 30 names for 31, and is sold for the
  same reasons as before.
- A default change. An owner who disagrees sets `UNIVERSE_MOST_TRADED=0`,
  which gives back the list and not the floor.

### Neutral

- The rule's reason `volume` is in run directories of before. The console
  shows a reason as it finds it.
- ADR-044 reads Superseded in the index though nearly all of it stands.
  This ADR says what is carried forward.

## Alternatives Considered

### Option 1: Status quo, the mode off and the floor in place

**Pros:**

- No golden file moves, and a run without variables does what it did.

**Cons:**

- The owner's intended run depends on a variable typed each week.
- MRF and its like are refused as illiquid.

### Option 2: The default at 500, and the floor kept

**Pros:**

- A backstop on 20 sessions, for a name that has dried up.

**Cons:**

- Of the 6,750 times it applied, the price was under Rs 2,800 in one of
  twenty, and never under Rs 594. It falls mostly on expensive shares.
- Two rules on one matter.

### Option 3: The default at 500, and the floor only with the mode off

**Pros:**

- The whole exchange keeps the one rule it had.

**Cons:**

- A setting that works only when another is 0, for a mode the owner does
  not mean to run.
- The owner asked for it to be removed.

### Option 4: A floor in rupees over 20 sessions in its place

**Pros:**

- It would catch the name that dries up, and say so in the right unit.

**Cons:**

- A new number nobody has measured. The replays do not show a need: the
  500th name traded Rs 21.86 crore a day on 2026-12-30.

## Implementation Plan

1. **The code**, one commit: the default, the setting and the parameter
   removed, the test and the reason removed, the WARNING of point 4,
   `.env.example`, the golden fixtures' own `min_volume`, and the golden
   files regenerated. The diff is reviewed line by line and is the one
   described above. Tests:
   - the default is 500 in the settings and in the parameters, and 750
     follows from it; a hold rank of 499 alone is refused; 0 in the
     environment is 0;
   - a name with 2,800 shares a day is bought when it is new and
     increased when it is held, each with the mode on and with it off;
   - `MIN_VOLUME` in the environment changes nothing, and
     `--set min_volume=0` is refused as an unknown name;
   - a volume that is not a number among the last 20 leaves the average
     blank and the snapshot whole, and the holding is not sold for it with
     the mode off. With it on the name has no turnover figure and
     ADR-044's rule for that stands;
   - 0 on the whole exchange logs the WARNING in a live run and in a plan
     of one, and holds nothing back; 0 on the NIFTY 500 does not log it,
     nor does a paper run, a replay or the kill switch.
2. **Docs**, one commit: `ONBOARDING.md` sections 1, 3 and 4.
3. **Validation, before Implemented.** The suite, `uv run ty check` and
   the hooks are green. Two pairs of replays, each the new defaults
   beside the code before them with `UNIVERSE_MOST_TRADED=500` and
   `MIN_VOLUME=0`: 2016-2026 over the store of NSE's files on Wednesdays,
   and one year on Kite's candles. In each pair the trades, the refusals,
   the weekly equity and count of ranked names, and every run date's
   ranking are the same, byte for byte. A replay keeps no ranking, so the
   recorder of ADR-044's validation captures it again. `params.json`
   differs by the parameter and the setting that went, and by the scratch
   directories, which are set aside. The replays do not show that a dear
   share was both opened and increased, so the tests of step 1 do.

## Implementation Status

Accepted by the owner on 2026-12-30, as written. Both decisions are
theirs. The reviewer had six corrections to the draft and two of wording
to the second, and then recommended it. ADR-044 is marked Superseded by
this ADR from the same commit.

**Built, reviewed and Implemented on 2026-12-30.** The code is one commit
and `ONBOARDING.md` another, as the plan has it. The reviewer had four
corrections to the first version and approved the second. Every small
wrong change tried against the new code is noticed by a test.

The missing volume of point 3 begins earlier than the draft knew. Kite's
adapter raised on a volume that is no number, which lost the name all its
candles, and a replay raised on it too. Such a volume, or one that Kite
leaves out, is now a missing one in the adapter, the candle file, the
replay and the snapshot, and a replay charges a turnover it cannot read
the thin rate. **With the mode on, which is now the default, one such
volume among a holding's last 126 candles still sells it**, as
`unranked:turnover`. That is ADR-044's rule, carried forward above. No
such volume has been seen from Kite.

The golden files moved as the Consequences say. The replay pinned under
`tests/fixtures/backtest` runs on the same fixtures and moved with them.

**The validation of step 3.** The suite of 1,918 tests passes on Python
3.13 and 3.12, with `uv run ty check` and the hooks. The new defaults and
the code before them with `UNIVERSE_MOST_TRADED=500` and `MIN_VOLUME=0`
gave the same files, byte for byte, in both pairs:

| Pair | Run dates | Trades | Refusals | Rows of the rankings |
|---|---|---|---|---|
| NSE's files, 2016-01-06 to 2026-12-23 | 573 | 5,610 | 48 | 359,926 |
| Kite's candles, 2025-12-24 to 2026-12-23 | 53 | 223 | 2 | 51,007 |

The weekly and the daily equity, the exits, the sizes and every name's
verdict and place by turnover are the same as well. `params.json` differs
by `min_volume` and the scratch directories.

**Follow-up, by hand:** a `PLAN_ONLY=1` run with the new defaults before
the first live run with them.

## References

- ADR-044 (the mode, its replays and the engine's corrections;
  Superseded by this ADR on its acceptance, with what it carries forward
  named above), ADR-034
  (its Notes ask for a turnover rule in rupees), ADR-033 (rank, then
  qualify), ADR-009 (the golden files), ADR-026 (`MIN_POSITION_FRACTION`)
- `src/stocks_on_the_move/settings.py`, `params.py`, `rules.py`
  (`disqualification`), `pipeline.py` (`rank_step`)
