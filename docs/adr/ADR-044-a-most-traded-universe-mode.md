# ADR-044: A most-traded universe mode

- **Status**: Superseded by [ADR-052](ADR-052-the-most-traded-500-by-default-and-no-floor-in-shares.md)
- **Date**: 2026-12-24
- **Last Updated**: 2026-12-30
- **Author**: Aditya Zagade

## Context

`USE_FULL_NIFTY_UNIVERSE` chooses the list the strategy ranks: the
NIFTY 500 constituents, or every NSE equity. The owner runs the second.
The plan of 2026-12-23 ranked 2,355 names, so `CUT_OFF_PCT=0.20` meant
the top 471.

The only liquidity rule is `MIN_VOLUME`, 10,000 shares a day on average.
It counts shares, not rupees: on 2026-12-23, 2,164 of 2,632 names passed
it, 629 of those traded under Rs 1 crore a day, and MRF, which traded
Rs 54 crore a day in 4,154 shares, failed it. ADR-034's Notes asked for a
turnover rule in rupees and left it to an ADR of its own. In the owner's
saved replay 26% of buys were in names trading under Rs 1 crore a day.

What the wide list has cost, replayed outside the repository with
realistic fills (ADR-038) on NSE's own price files, delisted companies
included (ADR-039). A year's return after costs and tax on Rs 1 lakh /
Rs 10 lakh, each the mean of five weekdays. In brackets, the worst fall
of the worst weekday on Rs 1 lakh:

| Today's rules | 500 most traded | Every NSE equity |
| --- | --- | --- |
| 2016-2026, `RISK_FACTOR=0.001` | 6.4% / 9.0% (-34%) | 1.7% / 4.6% (-49%) |
| 2016-2026, `RISK_FACTOR=0.002` | 14.3% / 15.5% (-44%) | 7.1% / 9.5% (-66%) |
| 2011-2015, `RISK_FACTOR=0.001` | 1.2% / 4.8% (-26%) | 2.1% / 5.9% (-24%) |
| 2011-2015, `RISK_FACTOR=0.002` | 6.2% / 10.8% (-33%) | 7.7% / 10.9% (-36%) |

These replace the figures of the first draft, which came from an engine
that broke one of this ADR's own rules (Notes, *What the review found in
the engine*).

Under today's rules the 500 were well ahead in 2016-2026. In 2011-2015
they were behind, by 0.1 to 1.5 points a year. Costs differ in step: on
Rs 1 lakh, trading took 7.4% of the account a year on the whole exchange
and 3.9% on the 500 in 2016-2026, and 7.9% against 6.3% in 2011-2015. The
runs show that costs and returns both differ. They do not show how much
of the one is the other.

The count itself, after tax on Rs 1 lakh / Rs 10 lakh, at
`RISK_FACTOR=0.001`:

| Most traded | 2016-2026 | 2011-2015 |
| --- | --- | --- |
| 100 | 1.9% / 3.8% | -2.6% / 0.0% |
| 200 | 4.3% / 7.0% | -2.2% / 1.7% |
| 300 | 6.6% / 9.2% | -1.8% / 1.9% |
| 500 | 6.4% / 9.0% | 1.2% / 4.8% |
| 750 | 5.3% / 7.6% | 2.1% / 5.7% |
| 1,000 | 3.9% / 6.3% | 3.7% / 7.5% |
| Every one | 1.7% / 4.6% | 2.1% / 5.9% |

No count is best in both periods. The counts of 300 and fewer lost money
on Rs 1 lakh in 2011-2015.

**The live run may already have part of this.** No replay has the live
price-band rule (ADR-034), which refuses a name in a 2% band. A stand-in
for it lifted the whole-exchange result on Kite's candles from 4.9% to
6.4% a year on Rs 1 lakh and from 7.2% to 8.8% on Rs 10 lakh. The 500
most traded made 6.9% and 9.3% on the same candles. The stand-in was not
run on NSE's files, and its cost and its worst fall were not recorded.

It is not a finding that small names are worse. With the size rebalance
off (ADR-043) and the account fully invested, the whole exchange
returned as much as the 500 or more: over 2016-2026 16.9% / 18.5%
against 16.9% / 16.7%, at a worst fall of 61% against 39% and with one
holding reaching 34% of the account against 15%, and over 2011-2015
16.1% / 17.9% against 11.6% / 13.3%. Those runs have no slippage stress,
in the names where slippage matters most.

So the narrower list is a decision about risk, cost and what can be
measured. It is not a claim of more return. As first published, none of
the 2016-2026 rows was ahead of a momentum index fund at equal
volatility; the nearest was 0.2 points a year behind. That comparison
was not redone.

## Decision

A mode that ranks only the most traded names of the list the owner
already chose. It is off by default, and off it changes no decision.

### Three settings

- **`UNIVERSE_MOST_TRADED`**, a whole number, default 0, which is off.
  It narrows whichever list `USE_FULL_NIFTY_UNIVERSE` names.
- **`UNIVERSE_HOLD_RANK`**, a whole number, default 0, which means one
  and a half times `UNIVERSE_MOST_TRADED`, rounded down: 750 for 500,
  451 for 301. A value above 0 and below `UNIVERSE_MOST_TRADED` is
  refused. The same value as `UNIVERSE_MOST_TRADED` is allowed and
  leaves no buffer.
- **`UNIVERSE_MIN_PRICE`**, rupees, default 10. A finite number, 0 or
  more; 0 is no floor.

With the mode off the other two are read and do nothing. The values to
validate are 500, 750 and Rs 10, with `USE_FULL_NIFTY_UNIVERSE=1`.

All three are fields of `StrategyParams` under the same names in lower
case. `StrategyParams.from_settings` copies them and the rules read them
from the parameters alone, never from the settings, so that a backtest's
`--set universe_most_traded=500` moves everything the setting moves. A
hold rank left at 0 follows the count it is given, there as well. The
refusal of a hold rank below the count is made in the settings and
wherever a `StrategyParams` is built, `--set` included.

### Turnover, and the rank by it

- **Turnover** is the median of close times volume over the name's own
  last 126 candles. They are the candles its snapshot is built on, all
  dated before the run (ADR-037), on the share basis they are served in.
  A session on which the name has no candle is not one of the 126 and is
  not counted as a zero. `Snapshot` gains it as `median_turnover`.
- **There is a figure only when** the snapshot has 126 candles and their
  median is a finite number above zero. Otherwise there is none. With
  the lookbacks as they are a snapshot sees the 203 calendar days before
  the run. They held 132 to 144 sessions over 2010-2026, so a name with a
  figure missed at most 18 of them.
- **`turnover_rank`** places the names of the list that have a figure,
  1 for the highest. Equal figures go by symbol, in alphabetical order.
  A holding that is not on the list takes no place.
- The figure and the rank are worked out on every run, the mode on or
  off. Only the mode reads them.

126 is a constant of the strategy, `turnover_lookback`, beside the gap
filter's 90.

**The candles a snapshot needs** stay at 127 with the lookbacks as they
are. A backtest can shorten those: `--set lookback_long=90` asks for 100
candles and reads 176 calendar days, which held at most 125 sessions
over 2010-2026, so no name would have a figure and every ranking would be
empty. With the mode on, `history_days` is therefore never under
`turnover_lookback`. With it off, `history_days` is what it is today.

### The buyable set and the ranking

- **The buyable set** is the names with a `turnover_rank` of
  `UNIVERSE_MOST_TRADED` or better and a last close of
  `UNIVERSE_MIN_PRICE` or more. A name the price keeps out is not
  replaced by the next one down.
- **The ranking is taken over that set and nothing else** (ADR-033). It
  holds the set's names that have a score, or with
  `rank_scope=qualified` those that also pass the entry filters.
  `CUT_OFF_PCT` divides that count. The top fifth is then at most 100
  names of 500, where it is 471 of 2,355. The narrowing happens in the
  rank step. A turnover test inside `disqualification()` would leave
  every illiquid name in the ranking and the cut-off as wide as it is.
- **Nothing outside the ranking is bought.** Step 11 reads the ranking
  and is not changed.

### A holding outside the set

A holding with a score that is outside the set for either reason is
**kept** while its `turnover_rank` is `UNIVERSE_HOLD_RANK` or better. The
price floor is a rule of entry: a holding under it is kept on the same
terms.

- **It never counts in the ranking.** It is not in the list and not in
  the count that the cut-off divides, so no other name's place depends on
  it.
- **Its percentile is the one its score would have**: one more than the
  number of ranked names with a strictly higher score, over the count of
  the ranking, and never more than 1.
- **The usual exits judge it** at that percentile: `rank_cutoff`,
  `below_ma100`, `gap` and `trailing_stop`.
- **It is never increased.** With the mode on, the size rebalance skips
  an increase of every holding that is not in the ranking, kept or not,
  as `SKIP:disqualified:<reason>`. The reason is the one `universe.csv`
  gives the name: `turnover` or `price` for a kept one, `history` for one
  with too few candles for a score. It is `not_in_universe` for a holding
  that is not on the list. A decrease goes. Today's rule, which refuses
  an increase only to a name the ranking marks as disqualified, would let
  all of these through.
- **A withdrawal sells it at its place.** Step 8 sells the worst
  percentile first, a kept holding by its own percentile, and before a
  ranked one that has the same. A holding with no place at all goes
  first, as it does today.

A holding on the list with a score, and with a `turnover_rank` beyond
`UNIVERSE_HOLD_RANK` or no figure, is sold as `unranked:turnover`.

What a run says of a holding today it still says, and first: a snapshot
that failed is `unranked:error:<type>`, a short history
`unranked:history`, no score `unranked:insufficient_data`, and a name
that is not on the list is judged as now. A name with a score has the
candles for a figure, so it lacks one only when its median is not a
number above zero.

**An empty ranking** is one with no name in it, however many holdings are
outside the set. Each step then does what it does today, but for one:

- step 7 judges no holding and forms no exit;
- step 8 still raises cash for a withdrawal, every holding being one with
  no place;
- step 9 still decreases, and with the mode on it increases nothing;
- step 11 buys nothing.

A kept holding's percentile has nothing to be a share of. It is blank in
`ranking.csv`.

### What the tables say

- `universe.csv` gains two columns at its end, `turnover` in rupees and
  `turnover_rank`, for every name, the mode on or off. With the mode on,
  a name that has a score and is outside the set reads `excluded`, with
  the reason `turnover`, or `price` when only the price keeps it out.
  That comes after the reasons there is no score and before the entry
  filters.
- `ranking.csv` has the ranked names; then, with the mode on, the kept
  holdings by percentile, with their score and percentile, no `rank`,
  `qualified` false and the reason `turnover` or `price`; then the names
  with no score, as today. A name outside the set that is not held is in
  `universe.csv` alone.
- `exits.csv` gives a kept holding its percentile, close and average, and
  no `rank`. The run's log has one line with the size of the set, the
  turnover of its last place, and the kept holdings by name.

### What it leaves alone

- **`MIN_VOLUME` stays as it is.** On 2026-12-23 it kept MRF out of the
  500 and nothing else. Taking it away is a test of its own.
- **`RISK_FACTOR`**, which is the owner's line in `.env`. The second row
  of the first table is why it should not be raised on the whole
  exchange under today's rules: 7.1% and 9.5% with a 66% fall.
- The kill switch, the regime, the comparison with the broker (ADR-042,
  ADR-051) and the sizing.

**The first run after the switch** sells, in one run, every holding
beyond rank 750 by turnover, and judges the rest against a cut-off of at
most 100 names where it was 471. For a portfolio built on the whole
exchange that can be most of it. It is read as a `PLAN_ONLY=1` run first.

## Consequences

### Positive

- The cut-off is never wider than `CUT_OFF_PCT` of the count, 100 names
  of 500 at the default, and it hardly moves: 480 to 500 names were
  ranked on every run date of the replays over 2016-2026, 469 to 495 over
  2011-2015. They are names an order of the owner's size can trade: on 2026-12-23 the 500th traded Rs 21.8 crore a
  day, the 750th Rs 9.8 crore, the 1,000th Rs 4.8 crore.
- Under today's rules the replay's cost over 2016-2026 is 3.9% of a
  Rs 1 lakh account a year in place of 7.4%, and its worst fall 34% in
  place of 49%.
- The universe is chosen with past data only, inside the pipeline, so
  the harness replays it over NSE's files without hindsight. Today's
  NIFTY 500 list applied to the past cannot be. Over the Kite cache the
  mode still ranks only companies that trade today, and that bias stays.
- A liquidity rule in rupees, as ADR-034's Notes asked for.

### Negative

- It gives up whatever the small names offer. Over 2011-2015 they were
  worth about 4.5 points a year to the fully invested variant, and up to
  1.5 to today's rules.
- Five hundred is a round number, not a tuned one, and the second table
  does not single it out.
- The run still reads every name's candles: the rank by turnover needs
  them. The first run of a day is no shorter (ADR-036).
- A recent listing cannot be bought for 126 sessions, about six months.
  Today it needs 127 candles, the same wait.
- On a day many downloads fail, the names that failed have no figure, and
  others move up into the set. Today they drop out of the ranking and the
  cut-off shrinks.
- Three settings, one more snapshot field, and two more columns in
  `universe.csv`.

### Neutral

- With the default no decision changes. The golden files move by the two
  new columns of `universe.csv` and nothing else; regenerated once, the
  diff reviewed (ADR-009).
- The NIFTY 500 list stays available. It is ranked by market value, not
  turnover: 393 names were in both on 2026-12-23.
- ETFs are not in question. The all-NSE list is NSE's `EQUITY_L.csv`,
  which holds none, and the replay left them out as well.

## Alternatives Considered

### Option 1: Status quo, every NSE equity above 10,000 shares a day

**Pros:**

- The widest field; nothing to build. Ahead of the 500 in 2011-2015.

**Cons:**

- The first two rows of the first table, and a cut-off of 471 names of
  which hundreds trade under Rs 1 crore a day.

### Option 2: `USE_FULL_NIFTY_UNIVERSE=0`, the NIFTY 500 list

**Pros:**

- Exists today. NSE maintains it.

**Cons:**

- It cannot be tested without hindsight: Kite has no index membership of
  the past. Today's list applied to 2016-2026 showed today's rules 4.5
  to 4.8 points a year better than a list chosen with past data alone.
  That is an upper bound on the hindsight, because the two lists are
  also built differently. Over June 2024 to December 2026 a fully
  invested variant made 0.3% a year on the turnover list and 8.4% on
  today's NIFTY 500 list, and how much of that is hindsight is not
  known. These runs are the first draft's and were not redone.

### Option 3: A rupee turnover floor as one more entry filter

In `disqualification()`, beside `MIN_VOLUME`.

**Pros:**

- A few lines; the ADR-034 shape.

**Cons:**

- Every illiquid name stays in the ranking, so the cut-off stays at 471
  names and a holding is kept while it is anywhere in them. That is a
  different strategy from the one replayed, and it was not tested.

### Option 4: A count other than 500

**Pros:**

- 750 and 1,000 did better in 2011-2015, 300 as well in 2016-2026.

**Cons:**

- Each did worse in the other period. The setting takes any count.

### Option 5: One setting with three values for the list

`UNIVERSE=nifty500|all|most_traded` in place of a count on top.

**Pros:**

- One line says which list is ranked.

**Cons:**

- It still needs the count, the buffer and the floor. It retires a
  setting the owner's `.env` has, for no change in what a run can do.

### Option 6: Turnover over the calendar's sessions, a missing one a zero

What the outside engine did.

**Pros:**

- A name that trades one day in two reads as illiquid at once.

**Cons:**

- A snapshot knows its own candles and no calendar. The two differ
  little: over 792 weekly dates, 2011-2026, on NSE's files, the 500 of
  the one lacked 0.05 names of the other on average, and 2 at most.

## Implementation Plan

1. **The snapshot field and the columns**, one commit:
   `median_turnover`, and `turnover` and `turnover_rank` at the end of
   `universe.csv`. The golden files are regenerated for the two columns
   alone: with them dropped, each file is byte for byte the old one.
2. **The mode**, one commit: the three settings and parameters,
   `.env.example`, the buyable set in the rank step, the kept holdings in
   steps 7, 8 and 9, the two tables, the log line. Tests, each through a
   run or the step it is about:
   - off changes nothing, whatever the other two settings are;
   - the 501st name by turnover is not in the ranking and is not bought;
     equal turnover goes by symbol; fewer than 126 candles, or a median
     of zero or not a number, gives no figure and no rank; a session
     without a candle is not a zero;
   - a name under the price floor is not bought and not replaced; one at
     the floor is bought;
   - a holding inside the buffer is judged by each usual exit at the
     percentile its score has, with the ranking's count unchanged by it;
     one under the floor is kept; one past the buffer is sold as
     `unranked:turnover`; a failed snapshot, a short history and a name
     off the list keep their reasons;
   - neither kind is increased, and both are decreased; nor is a holding
     with exactly 126 candles, which has a turnover figure and an ATR size
     and no score;
   - with an empty ranking no exit is formed, a withdrawal is raised, a
     decrease goes, no holding is increased and nothing is bought;
   - a withdrawal sells in the order of the percentiles;
   - with `--set lookback_long=90` and the mode on, names have figures;
     with the mode off, `history_days` is 100 as it was;
   - a hold rank below the count is refused from the environment and from
     `--set`, and one left at 0 follows a count given with `--set`.
3. **Docs**, one commit: `ONBOARDING.md` sections 1, 3 and 4.
4. **Validation, before Implemented.** All of it runs without the owner's
   account.
   - The suite, `uv run ty check` and the hooks are green. A replay with
     the mode off writes the files the commit before step 1 wrote, byte
     for byte, on either source. `params.json` alone may differ, by the
     new parameters and settings and nothing else.
   - **Beside the outside engine**, over the Kite candles of the research
     kit and at least three years of run dates, with the engine's two
     faults corrected, its indicators over each name's own candles, and
     flat charges and slippage in both. The trades, the refusals and the
     number of ranked names are compared one by one. Every difference is
     traced and recorded, and one that is the package's is fixed. These
     candles hold survivors only: the comparison is of mechanics, and no
     return is read from it.
   - **Over the store of NSE's files**, 2016-2026, a separate program
     rebuilds each run date's candles from the store's tables, on that
     date's share basis: the printed candles, the links up to the date and
     the factors in force on it. An earlier price carries every factor and
     an earlier volume the count factors alone, as a replay reads them.
     From those it works out the turnover ranks, the buyable set and the
     kept holdings, and they are the run's. Every new position was in the
     set. No increase went to a holding outside the ranking. Every
     `unranked:turnover` sale was of a holding beyond the hold rank or
     without a figure. A replay keeps no ranking tables, so the check runs
     it with a recorder that captures them. The recorder is the check's
     and not the package's.
   - The figures of that replay, the mode on and off, are recorded in
     Implementation Status with their summary's note. No level of them is
     a condition: the store pays for rights and demergers, writes down
     what stops trading and charges by ADR-040's schedule, and the
     engine of Context does each of these differently.

**A follow-up, which does not hold Implemented**: the owner's
`PLAN_ONLY=1` run with the mode on. `universe.csv` shows at most 500
names that are not `excluded`, and the 500th name's turnover is near the
figure above. The mode stays off in `.env` until the owner turns it on.

## Implementation Status

Accepted on 2026-12-29, on the owner's instruction: they asked for the
ADR to be settled with the reviewer, accepted once the two agreed, and
built in steps with a review after each. The reviewer had four findings
and five smaller corrections on the first draft, and three further points
and two figures on the second. It recommended accepting the third as it
stands. One point went the other way: it withdrew its answer for a
shorter lookback in favour of the one in the Decision.

What was built:

- **Step 1, the figure and the two columns** (2026-12-29).
  `median_turnover` in `indicators.py` and the snapshot's field of that
  name; `turnover_lookback` in `StrategyParams`; `by_turnover` in
  `rules.py`, which gives each name with a figure its place; `turnover`
  and `turnover_rank` at the end of `universe.csv`. No decision reads
  either yet. The two golden `universe.csv` files were written again for
  these columns. With the two columns dropped each is byte for byte the
  file before it, and no other golden file moved. The review found that
  one volume in the 126 that is not a number failed the snapshot, and a
  failed snapshot sells the holding. It now costs the name its figure
  alone. A lookback under 1 is refused.
- **Step 2, the mode** (2026-12-29). The three settings, with the same
  three fields in `StrategyParams`, which refuses the values the settings
  refuse. `most_traded` in `rules.py` takes the names outside the set out
  of the ranking and `unplaced` gives each holding the ranking does not
  hold its reason and, for a kept one, its percentile. The rank step puts
  those on the run's context, where steps 7, 8 and 9 read them. With the
  mode off there are none and every step decides as it did.
- **Step 3, the docs** (2026-12-29). `ONBOARDING.md` sections 1, 3 and 4.
- **Step 4, the validation** (2026-12-29), below.

### The validation

**With the mode off nothing moved.** Four replays with the code of step 2
wrote the files that the code before step 1 wrote, byte for byte: the
second halves of 2016 and 2024 and the last quarter of 2026 on Kite's
candles, and the first half of 2019 on NSE's files. `params.json` alone
differs, by the new parameters and settings and by the scratch directory
each replay was given, which the comparison sets aside. The source has
changed since step 2 in comments and docstrings only.

**Beside the outside engine**, over the Kite candles, eleven replays of a
year each, with every year of 2017-2025 in at least one: 574 run dates.
The settings were 500/750 with the Rs 10 floor in five of them, 100/120
with a floor of Rs 100 in three, 500/500 in two and 100/100 in one. All
5,528 trades are the engine's, in its order. So are the 15 refusals, the
number of ranked names on every date and the equity, to the paisa. There
is no difference to trace. The engine refused 12 increases of a holding
outside the ranking and made 26 sales of one beyond the hold rank. The
three replays with no buffer were added because the other eight had no
such sale.

**Over the store of NSE's files**, the separate program, on every run date
of 2016-2026:

| Settings | Run dates | Trades | New positions | Kept (for the price) | Increases refused | Sold beyond the hold rank | Differences |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 500/750, Rs 10, five weekdays | 2,824 | 28,049 | 6,523 | 920 (37) | 186 | 0 | 0 |
| 500/500, Rs 10, Wednesdays | 573 | 5,689 | 1,347 | 4 (4) | 0 | 44 | 0 |
| 100/120, Rs 100, Wednesdays | 573 | 3,224 | 927 | 189 (33) | 33 | 1 | 0 |

The program was itself tested. Seven faults planted in copies of the
source, one at a time, each gave differences. The one that lets an
increase of a holding outside the ranking through gave none on the first
two windows tried, since no such increase came up there with the right
source either; the refusals are counted in the table for that reason. The
first version did not see four alterations of a finished replay, three of
them the review's. The program was corrected and finds all four: among
other things it now rebuilds the holdings a run opens with from the
replay's own account.

What these runs do not show:

- **A link that takes one company into another.** None of the 428 links
  of this store does, so the program's joining of two companies' candles
  never ran.
- **The scores.** The program takes them, and which names have none, from
  the run's own tables. The engine works them out for itself.
- **An empty ranking.** It never came up: no date of either source ranked
  fewer than 74 names. The tests cover it.

**The replay's figures, the mode on and off**, 2016-2026, Rs 1 lakh,
`RISK_FACTOR=0.001`, the mean of five weekdays with the lowest and the
highest of them in brackets. After costs and before tax:

| | 500/750, Rs 10 | Off, every NSE equity |
| --- | --- | --- |
| Return a year | 7.3% (6.0 to 8.0) | -0.2% (-1.9 to 1.4) |
| Worst fall, daily closes | 26.4% (22.2 to 32.7) | 45.8% (40.5 to 49.8) |
| Volatility a year | 11.5% (11.1 to 11.8) | 12.1% (11.8 to 12.6) |
| Costs a year, of the account | 4.0% (3.8 to 4.2) | 7.6% (7.0 to 8.1) |
| Trades a year | 512 (505 to 516) | 534 (524 to 543) |
| Invested, on average | 48% (48 to 49) | 43% (43 to 44) |
| Orders refused on a locked day | 30 (27 to 33) | 545 (479 to 590) |
| Holdings written off | 0.0 (0.0 to 0.0) | 3.4 (2.0 to 4.0) |
| Holdings held through an unresolved action | 0.6 (0.0 to 1.0) | 1.4 (1.0 to 3.0) |

The summary's note, which goes with every figure of the table:

> Rests on assumptions: NSE's daily files, each run date ranking the
> companies that traded in the five sessions before it. A holding's share
> count follows a split, a consolidation and a bonus, and it is paid in cash
> what a rights issue or a demerger took out of its price. A share that
> stops trading is written down and then written off at a recovery that is
> an assumption, not a measurement. The summary counts the holdings held
> through an action that NSE's records did not establish, and events.csv
> lists them. A company that traded in none of those five sessions is not
> bought and, if held, is asked to leave, a rule the weekly run does not
> have. Quote a figure of this summary only with this note. Fills at the run
> date's open; an order on a one-price day that moved against it is refused,
> which is an assumption; slippage by turnover tier, a guess, times 1; the
> broker's charges as read on 2026-12-25, on every date.

These are not the figures of Context and are not meant to be. The store
pays for rights and demergers, writes down what stops trading and charges
by ADR-040's schedule, and Context's are after tax. The whole exchange
does worse here than there; which of these lowers it was not traced. As
in Context, no replay has the live price-band rule, which may already
give the owner's runs part of the difference. And it is one period, the
one in which the 500 were ahead in Context as well. In 2011-2015 they
were behind there, and this replay was not run over those years.

### What is left

- **The owner's `PLAN_ONLY=1` run with the mode on**, as the plan has it.
  The mode is off until the owner turns it on.
- **The reason in `exits.csv` for a price band.** With
  `rank_scope=qualified` and `MIN_PRICE_BAND_PCT` set, a holding that its
  band keeps out reads `unranked:not_in_universe` there and `price_band`
  in `universe.csv`. The review found it. It is older than this ADR, the
  holding is sold either way, and it is left as it is.
- **The score's own record.** The code ranks by the regression slope, and
  has since `4d5c7ab`, while ADR-028 is Rejected and ADR-030 Proposed.
  The guide and the comments now say what the code does. The decision to
  write down is the owner's.

## References

- ADR-009 (the golden files), ADR-020 (the universe source), ADR-033
  (rank the universe, qualify for entry), ADR-034 (its Notes on a rupee
  turnover rule; no increase of a disqualified holding), ADR-036 (the
  download), ADR-037 (candles before the run's date), ADR-038 and ADR-039
  (what the tables were replayed with), ADR-043 (the size rebalance)
- `src/stocks_on_the_move/universe.py` (`nse_universe_symbols`,
  `get_universe`), `pipeline.py` (`rank_step`, `decide_exits`,
  `raise_cash_if_needed`, `resize_positions`), `indicators.py`
  (`Snapshot`), `rules.py` (`evaluate`, `rank`), `params.py`,
  `settings.py` (`use_full_nifty_universe`, `min_volume`)
- The research kit beside this checkout,
  `../stocks-on-the-move-research/`: `REPORT.md` sections 3, 7 and 12.3;
  `research/exp_lib.py` (`universe`), `rs_store.py` (`liquidity_rank`)
  and `rs_sim.py` (`simulate`) for the rule as it was first replayed

## Notes

**What the review found in the engine, 2026-12-29.** The reviewer read
the outside engine and found two places where it was not this ADR.

1. Its size rebalance added to a holding outside the buyable set. The
   draft said that such a holding is never topped up. In a replay of the
   500 over 2016-2026 it tried to 30 to 38 times, by the row, and filled
   26 to 38 of them, each a mean of five weekdays.
2. Its turnover carried a missing session as a zero, over the calendar's
   126 sessions. The repository's snapshot has only the name's own
   candles.

Both were corrected in a copy of the kit, and the price panels rebuilt.
The engine as it was then gave the first draft's table to the last digit
printed, so the panels are the same. The first correction, in `simulate`,
is one line in the rebalance's buys, `if not members[j]: continue`; the
turnover is `medtv126` of `compute_indicators_own_rows`, kept where the
name has 126 candles in the run's window. The kit itself is as it was.
What moved, in the first draft's figures for the 500 on NSE's files:

| | As drafted | Corrected |
| --- | --- | --- |
| 2016-2026, 0.001 | 6.4% / 9.0% (-34%) | 6.4% / 9.0% (-34%) |
| 2016-2026, 0.002 | 14.1% / 15.5% (-45%) | 14.3% / 15.5% (-44%) |
| 2011-2015, 0.001 | 1.1% / 4.7% (-27%) | 1.2% / 4.8% (-26%) |
| 2011-2015, 0.002 | 7.1% / 11.0% (-33%) | 6.2% / 10.8% (-33%) |

The rebalance is what moved them; the definition of turnover moved none
of these by as much as 0.15 points. ADR-043's two rows with the rebalance
every twelve days come from the same engine and are for that ADR to redo.

**Price times volume across a split.** The figure is right only if a
source restates its volumes with its prices. The store of NSE's files
does. Kite's were compared with NSE's printed turnover over the 40
sessions on each side of 735 recorded splits, bonuses and consolidations.
The ratio of the two is the same on both sides, within 5%, at all 514
from 2021 on. It is not at 40 of the 221 before that, 29 of them in 2019.
A live run reads candles of the last seven months.

What we do not know:

- **Whether 126 sessions and the median are the best measure.** They
  were chosen before the runs and not varied.
- **How much of the gap the live price-band rule already closes**
  (ADR-034). The paragraph in Context is one run with a stand-in, not
  the rule itself.
- **Whether the buffer of one and a half matters.** Over 2011-2026, on
  five weekdays and at both risk factors, the engine sold no holding for
  passing it: the other exits came first each time.

**Questions the draft put to the owner.** The owner passed them to the
reviewer with this ADR on 2026-12-29, and the answers are the reviewer's.

1. **The list it narrows**: keep `USE_FULL_NIFTY_UNIVERSE` in charge of
   the list and add the count on its own (Option 5).
2. **`MIN_VOLUME` once the mode is on**: keep it, and test taking it away
   separately.
3. **The default**: off. The values to validate are 500, 750 and Rs 10.
4. **`RISK_FACTOR`**: unchanged.
