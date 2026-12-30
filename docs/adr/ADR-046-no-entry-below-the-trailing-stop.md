# ADR-046: No entry below the trailing stop

- **Status**: Implemented
- **Date**: 2026-12-24
- **Last Updated**: 2026-12-30
- **Author**: Aditya Zagade

## Context

A holding is sold when its last close is below its trailing stop: the
highest close of the last 40 sessions less `EXIT_MULTIPLE`, 5, times the
20-day ATR. `exit_check` applies the test every week. Nothing applies it
when the run buys, and it can fail there in two ways.

**On the last close.** `disqualification()` has five tests: the series,
the price band, the trend average, the ATR ceiling and the gap. A name can
pass all five, rank in the top fifth, and have closed below its stop. The
run buys it, and at the next run the exit step reads the same kind of
snapshot.

**At the price the run pays.** A run decides on candles through the day
before (ADR-037), so it cannot see a fall of its own day. On 2026-12-30
three of the 25 names the rules would open had fallen below their stops by
the early afternoon:

| | Last close | Stop | Price at 09:19 | Price at 13:42 |
| --- | --- | --- | --- | --- |
| CUPID | 379.30 | 356.74 | 365.75 | 273.00 |
| SBC | 78.39 | 68.20 | 78.29 | 66.43 |
| STYLEBAAZA | 567.70 | 525.49 | 555.80 | 510.95 |

None of the three was below its stop at 09:19. The later the run, the more
of the day it has not looked at.

**What it comes to.** These are estimates of the outside engine of
ADR-044, under today's universe and sizing rules (ADR-052), with
`RISK_FACTOR` at 0.001 and a rebalance every 12 days, over five weekdays
of 2016 to 2026 on Rs 1 lakh and NSE's files with the delisted companies.
"At the open" is a run that trades at the day's first price, and "at the
close" one that trades at its last. Both decide on the closes through the
day before.

| New positions | At the open | At the close |
| --- | --- | --- |
| All | 6,448 | 6,446 |
| Last close below the stop | 221 | 224 |
| ... sold whole at the next run | 70% | 69% |
| Only the price below the stop | 12 | 47 |
| ... sold whole at the next run | 33% | 47% |
| No sign of either kind: sold whole at the next run | 4% | 3% |

"No sign" leaves out as well the 9 and 24 entries at a price 15% from the
last close or at or under the 100-day average (Option 4). An entry below
the stop is not always a loss. Taken as a whole, from the entry to the
last share sold and after every charge, 41% to 42% of the positions opened
with the last close below the stop made money. Of the completed positions
with no sign it was 45%; 125 of those were still open at the end of each
replay and are not counted.

**No return is claimed for either test.** The return a year after costs
and tax, the mean of the five weekdays, and in brackets the worst fall of
the worst weekday:

| Prices, period, capital, trading | Today | The close tested | The close and the price |
| --- | --- | --- | --- |
| NSE, 2016-2026, Rs 1 lakh, open | 6.4% (-34%) | 6.6% (-33%) | 6.6% (-33%) |
| NSE, 2016-2026, Rs 1 lakh, close | 6.9% (-31%) | 7.1% (-31%) | 7.3% (-27%) |
| NSE, 2016-2026, Rs 10 lakh, open | 9.1% (-33%) | 9.2% (-32%) | 9.2% (-32%) |
| NSE, 2016-2026, Rs 10 lakh, close | 9.5% (-29%) | 9.5% (-29%) | 9.8% (-24%) |
| NSE, 2011-2015, Rs 1 lakh, open | 1.3% (-26%) | 1.3% (-27%) | 1.3% (-27%) |
| NSE, 2011-2015, Rs 1 lakh, close | 0.8% (-27%) | 0.8% (-28%) | 0.9% (-27%) |
| Kite, 2016-2026, Rs 1 lakh, open | 6.9% (-35%) | 6.9% (-35%) | 6.8% (-35%) |
| Kite, 2016-2026, Rs 1 lakh, close | 7.0% (-33%) | 7.1% (-33%) | 7.4% (-30%) |

The five weekdays of one cell lie 1.3 to 2.3 points apart, which is more
than any difference between columns. At the open the price test does
nothing that can be measured: it refuses about one buy a year. At the
close it refuses two to four, most of them top-ups. The smaller fall at
the close was looked into for Rs 1 lakh on NSE's files: it is one episode,
the fall that ended in March and April 2020, on two of the five weekdays.
These rows are comparable with each other and are not a forecast of the
account; ADR-043 says how the engine differs from the package.

## Decision

The run does not buy what its own trailing stop would sell: not on the
close it decides from, and not at the price it would pay.

1. **The last close.** `disqualification()` gains a sixth test,
   `trailing_stop`: a name whose last close is below its stop may not be
   opened. It is the test `exit_check` makes, from the same function, with
   the same `EXIT_MULTIPLE` and windows.
   - A name that has no stop may not be opened either, with the reason
     `no_stop`: too few candles for the high or no ATR, so that the level
     is no finite number. The run does not buy what it could not stop out
     of. A level below nought is a level like any other. At the default
     `ATR_PERIOD` every name with a score has a stop. The high looks back
     twice that period, so a long one can leave some names, or all of
     them, without a stop, by the candles a run has read of each: at 70 it
     takes 140. The run then passes those names over and says why. Today
     it buys them, and no stop ever sells them.
   - The two are the last tests in the order, so a name that fails an
     earlier one keeps that reason in every table.
   - The name stays in the ranking (ADR-033) with `qualified` false.
     `ranking.csv` and `universe.csv` give the reason, and
     `candidates.csv` reads `SKIP:disqualified:` and the reason.
   - A holding is not topped up on either ground. A disqualified holding
     is already refused an increase (ADR-034), and so is one the ranking
     does not hold while `UNIVERSE_MOST_TRADED` is set (ADR-044). With it
     at 0 and an empty ranking, neither is known and the rebalance still
     runs. So the rebalance makes both tests itself for a holding that the
     ranking does not hold and that has no reason yet, and `sizing.csv`
     reads `SKIP:disqualified:trailing_stop` or `:no_stop`.
2. **The price.** A new position or an increase whose price is below the
   stop is not sent. No sale is held back by it.
   - **The price** is the one the order would go out at: the last traded
     price, or for the series without market orders the best ask
     (ADR-034). For a buy it must be a finite number above nought, or
     there is `no_price`. `sendable()` reads it, for the live, the paper
     and the plan executor and for the replay's, so they all make the
     test, and no call to the broker is added. It is a reference and not
     the fill: a market order can fill elsewhere, and a paper order reads
     the last price again.
   - **The level** is the stop at the last close, the one point 1 uses. It
     is not worked out again for the run's own day.
   - **The test** is `price < level`, as on the close. At the level the
     buy goes. Without a level it does not, with the reason `no_stop`.
     Point 1 has refused such a name already, so this is a second line.
   - **What comes before it**: `min_shares`, `empty_book`, `spread` and
     `no_price`. **After it**: `no_cash`. In a replay a name with no
     candle on the run date reads `no_price`, as today, and one that has a
     candle is tested for its stop before `locked` and before the cash.
     The buy step and the rebalance make their own tests first, so
     `SKIP:reconcile` stands where the comparison holds back the buys
     (ADR-042), and so does the rebalance's own `SKIP:no_cash`.
   - A refused buy has the reason `below_stop`: `candidates.csv` and
     `sizing.csv` read `SKIP:below_stop`, an INFO line names the price and
     the level, and a replay writes a row in `refusals.csv`. Nothing is
     sent, and the next name down the ranking is looked at with the cash
     and the place still free.
   - `safe_buy()`, the helper that buys outside any step and that no run
     calls, is not tested.
3. **No exit rule changes.** A holding is sold on its last close, as
   today. A price below the stop does not cause a sale. The other exits,
   the rebalance's decreases and the trim (ADR-043) go on as they are.
4. **No setting.** Point 1 is the exit's own test and point 2 its own
   level, so a switch would let the run buy what it means to sell.

ADR-037 stands. It decides on closes and names what is read from live
prices, which are the order's price, the account's value and the fill.
Point 2 adds one use of the order's price: to refuse a buy, as ADR-034
does with a wide spread. It ranks nothing, sizes nothing and sells
nothing.

This changes default behaviour from the first run after it lands.

## Consequences

### Positive

- The run stops opening positions its own exit would close on the same
  evidence. Seven in ten of them were sold whole at the next run.
- A run made late in the day no longer buys a name that has collapsed
  since the close it was ranked on.
- The reason is in the tables, name by name, and a plan shows it.

### Negative

- A default change with no measured return. It is a consistency fix.
- It gives up entries that worked: of those below the stop on the close,
  41% made money.
- The price test is the weaker of the two. The fall itself widens the ATR
  and lowers the level by the next run, and a price can recover by the
  close. Of the new positions it would refuse, a third at the open and a
  half at the close were sold whole at the next run; of the top-ups, 50%
  and 63%.
- When the price the order goes by equals the last close, as it can before
  the market opens, the price test refuses nothing that the first test let
  through. A limit buy goes by the best ask, which may differ. The price
  it fills at is not known when the order is sent.
- A plan and the live run after it read the price at different times. A
  name can be bought in one and refused in the other.
- A name passed over this week may have left the top fifth by the time it
  is back above its stop.
- The golden files move. CLIFF is ranked first and held in both fixture
  weeks and is sold on its stop: its `qualified` and `reason` cells in
  `ranking.csv` and its `status` and `reason` in `universe.csv` change. Its
  row in `candidates.csv` still reads `SKIP:sold_this_run`, which comes
  first. No trade is expected to move there or in the pinned replay. If
  one does, the diff says which and the commit says why (ADR-009).

### Neutral

- Under `rank_scope="qualified"`, which no live run uses, a name below its
  stop on the close leaves the ranking altogether, as any disqualified
  name does. That moves the places of the names below it, and with them
  the exits by rank.
- ADR-030, still Proposed, retires the trailing stop and `EXIT_MULTIPLE`.
  If it is accepted, both tests go with them.
- A run made at the open, which is what the replays model, is changed by
  point 1 and almost never by point 2.

## Alternatives Considered

### Option 1: Status quo

**Pros:**

- No change to a rule that has no measured cost.

**Cons:**

- About one entry in thirty is a position the exit rule already disowns,
  and a run late in the day can buy a name after a collapse.

### Option 2: The same tests behind a setting

**Pros:**

- The owner could go back without reverting a commit, and a replay could
  compare the two.

**Cons:**

- A switch that lets the entry rule and the exit rule disagree, which is
  what is being fixed, and one more line of `.env` to explain.

### Option 3: The last close alone, as first proposed

**Pros:**

- Nothing reads a live price to decide anything, so a plan and the live
  run after it judge a name alike.

**Cons:**

- None of the three names of 2026-12-30 is refused.

### Option 4: Every exit rule at the price the run pays

Refuse a buy also when the price is 15% or more from the last close, or at
or under the 100-day average: what a close at that price would sell on.

**Pros:**

- The whole of the exit's test, and not one rule of it.

**Cons:**

- In the replays it refuses about one buy more a year than the stop alone
  at the close, and less than one at the open. No row's mean return a year
  moves by 0.1 points.
- The gap rule counts a rise as well as a fall, so it would turn away a
  name up 15% on the day by a price that can be anything by the close.
- All three names of 2026-12-30 are refused without it.

### Option 5: Work the stop out again with the day's own prices

**Pros:**

- Nearer to what the next run will use.

**Cons:**

- It needs the day's high and low so far, which is another read and a
  partial candle, and ADR-037 is there to keep partial candles out.

### Option 6: Sell on the price as well

**Cons:**

- It would make an exit of a moment's price, which is a different
  strategy, with no run behind it.

## Implementation Plan

1. **The last close**, one commit: the level as a function of a snapshot
   and the parameters, used by `trailing_stop()`; the two tests in
   `disqualification()` and its docstring; the rebalance's own test for a
   holding the ranking does not hold. The golden files are regenerated
   with `--update-golden`, and the commit body explains the diff. Tests:
   - a name below its stop that passes all else is ranked, not qualified,
     with the reason `trailing_stop`; one that also fails an earlier test
     keeps the earlier reason; one at its level is bought; the level is
     the one `exit_check` reports for the same snapshot;
   - a name without a finite level reads `no_stop`, with `ATR_PERIOD=70`
     and 127 candles for one, and one with a level below nought is bought;
   - such a name reads `SKIP:disqualified:` and its reason in
     `candidates.csv`, and the next name is bought;
   - a holding is not topped up: one in the ranking, and with
     `UNIVERSE_MOST_TRADED=0` and an empty ranking one whose price is back
     above its stop, and one without a level. A holding refused for
     another reason keeps it, and a decrease goes;
   - under `rank_scope="qualified"` the name is out of the ranking.
2. **The price**, one commit: a pure rule of a snapshot, a price and the
   parameters, asked by `sendable()` for a new position and an increase.
   Tests, through whole runs where they can be:
   - a price below the level is refused, one at it and one above it go,
     for a new position and for an increase; a sale and `safe_buy()` go at
     any price;
   - a plan, a paper run, a live run and a replay all refuse it, the live
     run sends no order for it, and the broker is asked for no more quotes
     than before;
   - the best ask is what counts for a name without market orders, and an
     ask that is no finite number is `no_price`;
   - no level, no buy: `no_stop`;
   - the next name is bought in its place, with the cash it left;
   - the order of the reasons: each of `min_shares`, `empty_book`,
     `spread` and `no_price` before the stop, `no_cash` after it; in a
     replay `no_price` without a candle, and the stop before `locked` and
     `no_cash`; `SKIP:reconcile` where the buys are held back;
   - a holding below its level at the price and not on its close is not
     sold for that, and is sold for another exit, decreased and trimmed as
     before.
3. **Docs**, one commit: `ONBOARDING.md` on the entry filters, the buy
   step, the reasons in the tables and what a run reads from live prices.
4. **Validation before Implemented.**
   - The suite passes on Python 3.13 and 3.12, with `uv run ty check` and
     the hooks. The reviewer reads the golden diff with the code.
   - The package and the outside engine make the same trades, refusals and
     equity over one-year replays on Kite's candles. The engine is first
     given the refusals in the package's form and order. Among what is
     compared there is at least one name passed over for its last close,
     one new position refused for its price and one top-up refused for its
     price; the record says which replay had each.
   - Beside the code before it, over ADR-052's pair on NSE's files. The
     two portfolios part at the first refusal, and `ranking.csv` marks the
     holdings and lists those kept outside it, so the files cannot be the
     same. On every date the ranked names, their scores and their places
     are the same, and so is every row of `universe.csv`, but for names
     that now read `disqualified` for `trailing_stop` or `no_stop` and
     were qualified before. The first decision that differs is traced to
     one of the two tests.

   **Follow-up, by hand:** the owner's `PLAN_ONLY=1` run before the next
   live run.

## Implementation Status

- 2026-12-30: Accepted. The owner asked that day for this ADR to be
  revised to test the live price as well, agreed with the reviewer, built
  and pushed, on the terms of ADR-043: it is accepted when the reviewer
  says so. The reviewer accepted the fourth draft as it stood.
- 2026-12-30: Built, reviewed and Implemented, as the plan has it: the last
  close, the price and the documents, one commit each, and a fourth with
  the reviewer's four corrections. None of the four changed what is bought.
  An infinite best ask read `spread` and now reads `no_price`. A replay's
  log could name the stop for a buy its table refused as `no_price`. The
  line a plan ends on said that a refused buy could not be priced or
  afforded. And `ONBOARDING.md` said more of the next run than is known.
  The reviewer then approved the code, and agreed to this status once the
  replays below did.

**The validation of step 4**, on the corrected code. The suite of 2,069
tests passes on Python 3.13 and 3.12, with `uv run ty check` and the
hooks. Of 25 small wrong changes tried against the new code a test notices
every one. In the golden files only CLIFF moves, in both weeks: it is
ranked first, closed below its stop, and now reads `trailing_stop` in
`ranking.csv` and `universe.csv`. It was held and is sold as before.

Beside the outside engine, in five one-year replays on Kite's candles with
flat charges and slippage, the package made the same trades in the same
order, the same refusals and the same equity to the paisa:

| Run dates | Trades | Passed over on the close | New positions refused | Top-ups refused |
|---|---|---|---|---|
| Wednesdays, July 2016 to June 2017 | 654 | 6 | 0 | 3 |
| Wednesdays, July 2019 to June 2020 | 401 | 2 | 0 | 1 |
| Thursdays, July 2021 to June 2022 | 478 | 16 | 1 | 1 |
| Thursdays, July 2023 to June 2024 | 630 | 11 | 1 | 2 |
| Wednesdays, July 2025 to June 2026 | 444 | 9 | 0 | 1 |

"Passed over on the close" counts a name not held, inside the cut-off and
ranked above a name bought new on that date, once for every date. The last
two columns are `below_stop`. RENUKA is an example of both: passed over on
2021-07-22, and refused at the price on 2021-07-29. The engine without the
two tests made other trades in all five.

Beside the code before it, at the defaults:

| Pair | Run dates | Ranked rows | Now `trailing_stop` | Trades before | Trades after |
|---|---|---|---|---|---|
| NSE's files, 2016-01-06 to 2026-12-23 | 573 | 284,302 | 1,794 | 5,610 | 5,551 |
| Kite's candles, 2025-12-24 to 2026-12-23 | 53 | 26,459 | 160 | 223 | 220 |

Every ranked name, place, percentile and score is the same, and so is every
field of `universe.csv` that was kept: the name, the verdict and its reason,
the last close, the turnover and its place. The exception is the names in
the fourth column, which were qualified before. The five columns of
indicators were not kept; the code that works them out has not changed.
None reads `no_stop`. The first decision that differs was traced in each
pair, with the stop worked out by hand from the candles:

- On NSE's files, the price test. On 2016-08-03 CASTEXTECH opened at 12.00
  under a stop of 12.48, after a close of 12.60, and MFSL was bought.
- On Kite's candles, the last close. On 2025-12-24 CHENNPETRO had closed at
  825.80 under a stop of 881.70, and VEDL was bought.

Over the 573 dates the code before opened 48 positions in a name that had
closed below its stop, and the new code none. The price test refused 13
buys there, two new positions and 11 top-ups, and none on Kite's 53 dates.
These counts say what the rule does and claim no return.

**Follow-up, by hand:** the owner's `PLAN_ONLY=1` run before the next live
run.

## References

- ADR-021 (pure rules over one snapshot), ADR-033 (rank the universe,
  qualify for entry), ADR-034 (a top-up follows the entry filters; the
  limit price a buy may pay), ADR-037 (closes through the day before),
  ADR-047 and ADR-048 (what the run does not buy back), ADR-030 (the
  proposal that retires the stop), ADR-009
- `src/stocks_on_the_move/rules.py` (`disqualification`,
  `trailing_stop`, `exit_check`), `execution.py` (`price_for`,
  `sendable`), `pipeline.py` (`buy_candidates`, `resize_positions`),
  `params.py` (`stop_window`, `exit_multiple`)
- The research kit beside this checkout,
  `../stocks-on-the-move-research/`: `REPORT.md` sections 4 and 12.3;
  `research/check_stop_entries.py` and `entry_vs_stop.py`

## Notes

- The first draft of 2026-12-24 had point 1 alone. Its counts came from
  the owner's saved replays under the rules of the time: 19 of 97 entries
  below the stop on every NSE equity over one year, 14 of 477 on the
  NIFTY 500 over 2022 to 2026. The tables above replace them.
- On 2026-12-30, after a plan made that afternoon, the owner asked for the
  live price to be tested too.
- The research report's first edition called an entry below the stop "a
  round trip that cannot win". That was wrong and is withdrawn there.
