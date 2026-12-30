# ADR-045: Separate cut-offs for entry and for holding

- **Status**: Implemented
- **Date**: 2026-12-24
- **Last Updated**: 2026-12-31
- **Author**: Aditya Zagade

## Context

`CUT_OFF_PCT`, 0.20, does two jobs. A name is bought only while it ranks in
the top fifth, and a holding is sold as `rank_cutoff` in the first run that
finds it outside the top fifth. With 499 names ranked that line is place 99
for both. A holding at place 98 one week and 101 the next is sold.

**The two jobs read the number from two places.** `exit_check` takes it from
the run's `StrategyParams`. `buy_candidates` takes it from the settings. In a
live run the two are the same number. In a backtest, `--set
cut_off_pct=0.35` reaches the parameters and not the settings, so that
replay sells at 35% and still buys at 20%. The flag does something other
than it says.

**That other thing is a real proposal**, and an outside review of the
research made it: buy from the top 20%, sell only outside the top 35%. This
ADR first proposed it for a paper account, on figures of another
configuration. It was measured again on 2026-12-31, on the rules and
defaults of ADR-055, with the question, the rules and the reading of the
answer written down before the first run. Three ways to sell on rank:

- **20%**: today's rule.
- **35%**: the rule of this ADR.
- **Moving**: the limit goes with the place a holding was bought at. One
  bought at place 1 is sold past 20, one bought at 50 is sold past 75. It
  was run as one and a half times the place at purchase, and 20 at least.

After tax, a year, the mean of five weekdays, and in brackets the worst fall
of the worst weekday on daily marks:

| Files, period, capital | 20% | 35% | Moving |
| --- | --- | --- | --- |
| NSE, 2016-2026, Rs 1 lakh | 15.2% (-45%) | 18.7% (-39%) | 16.1% (-42%) |
| NSE, 2016-2026, Rs 10 lakh | 16.4% (-42%) | 18.9% (-37%) | 17.1% (-43%) |
| NSE, 2011-2015, Rs 1 lakh | 10.4% (-33%) | 11.2% (-30%) | 7.5% (-35%) |
| NSE, 2011-2015, Rs 10 lakh | 12.6% (-32%) | 12.9% (-28%) | 8.5% (-36%) |
| Kite, 2016-2026, Rs 1 lakh | 17.8% (-41%) | 20.9% (-36%) | 17.1% (-41%) |
| Kite, 2016-2026, Rs 10 lakh | 18.5% (-37%) | 21.2% (-36%) | 17.9% (-40%) |

These are simulations of the research engine outside this repository. It has
its own store of NSE's files, its own treatment of corporate actions and one
rule for a share that stops trading. Its figures stand beside each other and
not beside the package's. The reviewer wrote the moving rule and the table of
single positions below in code of their own, on the same engine and the same
files. Every figure the two have in common agrees.

**The names it was measured on** are the 500 most traded of the whole
exchange on each date, which is what a run ranks with
`USE_FULL_NIFTY_UNIVERSE=1`. Without that a run ranks the NIFTY 500's
constituents. Their past lists are not in either set of files. On today's
list, which knows which companies did well, and on Kite's candles, 35% was
ahead over 2016-2026 by 2.3 points at Rs 1 lakh and 1.7 at Rs 10 lakh. At
Rs 10 lakh it was behind by 0.4 over 2022-2026. So the gain is not
established for that narrower list.

**What holds up for 35%, on NSE's files:**

- Over 2016-2026 it is ahead of 20% on all five weekdays, at both capitals.
  Started afresh in 2016 and in 2022, its mean is ahead in both halves.
- It is a plateau. Over 2016-2026 at Rs 1 lakh a hold at 25% gives 17.0%, at
  30% 18.7%, at 40% 19.2%, at 50% 18.1%, and no sale on rank at all 16.9%.
- Leaving out a random fifth of the companies, a hundred times over, it is
  ahead in all hundred, by 1.8 to 4.1 points in the middle eighty. The
  moving rule is ahead of 20% in fifty and of 35% in none. The draws share
  the files they test: they say that the result does not hang on which
  companies happen to be in them, and nothing about the years to come.
- It trades less: 164 trades a year where there were 193, and 1.6% of a
  Rs 1 lakh account in costs where it was 2.0%.

**What does not:**

- **2011-2015 adds little**: 0.9 and 0.3 points, on four and three weekdays
  of five. 35% was first picked on 2016-2026, and these five years are the
  only ones it was not picked on.
- **Most of the difference is a few stocks.** At Rs 1 lakh, ten companies
  are most of what 35% makes above 20%. Both rules were run again on each
  weekday without the ten companies that had earned either of them the most
  that weekday, 11 to 15 names together. The lead is then 1.5 points where
  it was 3.5, and at Rs 10 lakh 1.7 where it was 2.5.
- **It is not ahead every year.** Before tax it was behind in 4 of the 16
  calendar years: 2015, 2016, 2018 and 2025.
- **It needs this score.** On an earlier configuration, ranked by
  twelve-month return the wider hold lost 1.3 points; by NSE's own momentum
  score, 1.1.

**Does a leader give back more before it is sold?** That is the plain
objection: a stock bought at place 1 now stays until place 174. It does.
Every purchase of the 20% rule at Rs 1 lakh was followed on its own until
each rule would have sold it, all other exits as they are. From the highest
close while it was held to the sale, one bought at places 1 to 5 fell:

| Period | 20% | 35% | Moving |
| --- | --- | --- | --- |
| 2016-2026 | 15.5% | 16.9% | 12.8% |
| 2011-2015 | 12.2% | 14.3% | 10.3% |

**What it earns is another question**, since a holding kept longer also
rises for longer. The mean result of a position against today's rule, in
points, net of trading costs and before income tax, with what was still held
on the last day taken at its close:

| Place at purchase | Share of purchases, 2016-2026 | 35%, 2016-2026 | 35%, 2011-2015 | Moving, 2016-2026 | Moving, 2011-2015 |
| --- | --- | --- | --- | --- | --- |
| 1 to 5 | 10% | -0.4 | +1.4 | +1.0 | -1.7 |
| 6 to 25 | 65% | +1.5 | +1.4 | -2.1 | -2.1 |
| 26 to 50 | 23% | +1.7 | +1.7 | -1.2 | -1.6 |
| 51 to 100 | 2% | +2.8 | +0.1 | +0.6 | -0.7 |

So 35% earns less on the first five places in one period and more in the
other, and more on every other place in both. Over 2016-2026 a
position it kept longer ended lower more often than higher, 54 times in 100,
and by less: 6.6 points where the others gained 15.1. The other exits do not
wait for the rank. The 100-day average, the gap and the trailing stop sell a
falling stock under all three rules.

**The package's own harness agrees**, on one weekday and before tax. NSE's
files, Wednesdays, 2016-01-06 to 2026-12-23, Rs 1 lakh:

| Hold | A year | Worst fall, daily | Invested | Trades a year | Cost a year |
| --- | --- | --- | --- | --- | --- |
| 20% | 15.7% | 40% | 82% | 196 | 2.1% |
| 35% | 20.1% | 32% | 83% | 168 | 1.7% |

The note both rows go with:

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

**What to expect.** The lower cost, about 0.4 points a year at Rs 1 lakh and
0.3 at Rs 10 lakh in these replays, is the most credible part, and no
promise. The rest may come smaller than it did, or not at all.

## Decision

Two cut-offs, read from one place, and 35% for a holding by default.

1. **`HOLD_CUT_OFF_PCT`**, a new setting, default **0.35**: a holding is sold
   as `rank_cutoff` only when its percentile is worse than this. 0 means
   "the same as `CUT_OFF_PCT`", which is the rule of before. 1 never sells
   on rank.
2. **`CUT_OFF_PCT` keeps its name and its 0.20** and is the entry threshold:
   nothing is bought beyond it.
3. **What is accepted is the same in the settings and wherever a parameter
   set is built**, `--set` included: a finite `CUT_OFF_PCT` above 0 and at
   most 1, a finite `HOLD_CUT_OFF_PCT` from 0 to 1, and one above 0 only
   from `CUT_OFF_PCT` up. A tighter one would sell what the run may buy, and
   the message that refuses it names both variables.
4. **The exit reads the hold cut-off.** `StrategyParams` gains
   `hold_cut_off_pct` with the same meaning of 0, and `exit_check` compares
   a holding's percentile with it. The reason in `exits.csv` stays
   `rank_cutoff`, and its `pct_rank` says how far down the holding was.
5. **The buy step reads the entry cut-off from the run's parameters**, as
   every other rule does, and no longer from the settings.
6. **A rebalance adds nothing beyond the entry cut-off.** Until now a holding
   beyond it was one the run tried to sell, so ADR-047 kept a rebalance from
   adding to it. Now it may be a holding the run keeps. The increase of a
   ranked holding beyond `CUT_OFF_PCT` is not made and `sizing.csv` reads
   `SKIP:beyond_cutoff`. Every refusal there is today is asked first, the
   stop's included, and keeps its word; only `SKIP:reconcile` comes after.
   A holding the ranking does not hold is treated as ADR-052 has it. A
   reduction is made as before. This matters only with `RESIZE_AFTER_DAYS`
   above 0 or `FORCE_RESIZE=1`.

**What an `.env` or a `--set` says goes before a default**, and meets another
one from here:

| Set alone | Today | From here |
| --- | --- | --- |
| `CUT_OFF_PCT=0.10` | buys and holds in the top 10% | buys in 10%, holds in 35% |
| `CUT_OFF_PCT` from 0.35 up | buys and holds in it | at 0.35 the same; above it refused |
| `HOLD_CUT_OFF_PCT=0` | is no setting | the rule of before |
| `--set cut_off_pct=0.35` | buys at 20%, holds at 35% | buys and holds at 35% |
| `--set hold_cut_off_pct=0` | is no parameter | the rule of before |

The environment is read before a replay's `--set`, so what the environment
gets wrong is refused whatever `--set` says.

**The first run after this lands** has no sale on rank that the tighter rule
would not have had, and keeps some that it would have sold. The other exits
are as they were. Setting `HOLD_CUT_OFF_PCT=0` later asks, on the next run
whose ranking is not empty, for the sale of every holding between the two
lines. The owner reads a plan before the first live run, as after ADR-055.

**It is the default, and not a trial first.** The reviewer advised equal
cut-offs by default and a year on paper beside the live run. The owner
decides for the default. The reading here is that a paper year could check
the trades and the cost and could not settle the return: the wider hold was
behind in 4 years of 16 in which it was ahead by the end.

## Consequences

### Positive

- Fewer trades and less cost, and a holding that slips a few places for a
  week is not sold and bought again.
- In every row of the first table, more return and a smaller worst fall than
  today's rule.
- `--set cut_off_pct` and `--set hold_cut_off_pct` each do what they say.

### Negative

- **The case for more return rests on one decade and a small number of long
  holds.** The five years before it add little.
- A stock that falls through the ranking slowly, above its average and its
  stop, is kept for longer and gives back more of what it had made.
- A slot is freed later, so fewer new names are bought.
- An `.env` with `CUT_OFF_PCT` above 0.35 and nothing else refuses to start.
- An existing backtest command with `--set cut_off_pct=` gives another
  result, and a backtest saved before this differs in the hold from one made
  after it. `params.json` has both numbers.
- One more setting.

### Neutral

- With `HOLD_CUT_OFF_PCT=0` a run decides what it did, to the byte. So does a
  replay, but for one whose `--set cut_off_pct` differed from the setting.
- Where the walk down `candidates.csv` reaches a holding between the two
  lines, it reads `SKIP:beyond_cutoff`, as a name that ranks there does, and
  not `SKIP:held`.
- A holding kept outside the most-traded names (ADR-052) is placed by its
  score and judged against the hold cut-off like any other.
- `MAX_POSITIONS` is read from the settings in the buy step and is not a
  strategy parameter. It is left as it is.

## Alternatives Considered

### Option 1: Status quo

One cut-off, read from the parameters by the exit and from the settings by
the buy step.

**Pros:**

- One number; the book's rule.

**Cons:**

- Behind in every row of the first table, and a flag that does something
  other than it says.

### Option 2: The setting, off by default

**Pros:**

- Nothing changes until somebody asks for it, and a paper account can go
  first.

**Cons:**

- The account the owner means to run then depends on a line in a file that
  is not versioned, and a backtest without it tests another strategy
  (ADR-055 has the same argument).

### Option 3: A limit that moves with the place at purchase

**Pros:**

- It protects the first five places best over 2016-2026: 1.0 points a
  position better than today's rule.

**Cons:**

- Nearly everywhere else it sells too early. Of its sales on rank alone 98
  in 100 are of names still inside the top fifth, and it makes 267 trades a
  year.
- Behind today's rule over 2011-2015 by 2.8 and 4.1 points. Two other ways
  to write the same two examples were run, and both from the best place
  since the purchase as well: none was ahead of 35% in any row of the first
  table.
- It needs a place remembered for each holding, which is state the
  strategy does not have.

### Option 4: 40%

**Pros:**

- Ahead of 35% over 2016-2026, by 0.5 and 0.9 points.

**Cons:**

- Ahead over 2011-2015 at one capital and behind at the other. To move the
  number to the best of its neighbours is to fit it to the files.

### Option 5: Never sell on rank

**Pros:**

- The fewest trades, and ahead of 35% over 2011-2015, by 2.6 and 1.1 points.

**Cons:**

- Behind 35% by 1.7 and 2.2 points over 2016-2026, and a holding that goes
  nowhere keeps its slot for as long as its price stays above its average.

### Option 6: A count of places, not a fraction

**Cons:**

- With 500 names ranked the fraction is already a count, and with a list of
  another size the fraction still means something.

## Implementation Plan

1. **The parameter, the two readers and the rebalance**, one commit, with the
   setting and its default: `HOLD_CUT_OFF_PCT` in `settings.py` with its
   check and both descriptions, `.env.example` regenerated,
   `hold_cut_off_pct` on `StrategyParams`, `exit_check`, `buy_candidates`,
   `resize_positions`. Tests:
   - `Settings` and `StrategyParams` built with nothing say 0.20 and 0.35;
     each row of the table in the Decision, from the environment and from
     `--set`; the refusals, and that their message names both variables;
   - a holding at the hold line is kept and one place beyond it is sold; one
     between the two lines is kept, and is not bought when it is not held;
   - a rebalance: the increase of a holding between the lines that nothing
     else refuses reads `SKIP:beyond_cutoff`, and its reduction is made; one
     whose exit on rank failed reads `SKIP:exit_wanted` and a disqualified
     one its own reason, as before;
   - with the hold at 0 the same holding is sold, as before;
   - a parameter set moves the end of the ranking it names, whatever the
     settings say: `cut_off_pct` the buys, and the exits with them only when
     the hold is 0, and `hold_cut_off_pct` the exits alone;
   - the golden files keep their three configs. The two weeks and the pinned
     replay name the hold of before and do not move. `as_shipped` leaves both
     cut-offs to the settings, where it had the fixture's 0.40 for a buy: a
     holding of its at place 8 of 30 is between the two lines and is kept.
     Its `candidates.csv` moves with the entry cut-off, and the diff is read;
   - the suite's shared settings name the hold of before, so that a test
     written for one cut-off still tests it.
2. **Docs**, one commit: `ONBOARDING.md` sections 1, 3, 6 and 8, `README.md`.
3. **Validation before Implemented.** The suite on Python 3.13 and 3.12,
   `uv run ty check` and the hooks. Two pairs of replays, each over 2016-2026
   on NSE's files and one year on Kite's candles: the new code with
   `HOLD_CUT_OFF_PCT=0` beside the code before it with nothing set, and the
   new code with nothing set beside the code before it with `--set
   cut_off_pct=0.35`, which is the same rule. In each pair every file and
   every run date's tables are the same, byte for byte, but for
   `params.json`, where only the cut-offs and the scratch paths differ. In
   the second pair no name is bought beyond the top 20% and no holding
   inside the top 35% is sold as `rank_cutoff`.

By hand afterwards, before the next live run, and no condition of the
status: the owner's plan, whose `run.json` shows that no line in `.env`
holds the default back.

## Implementation Status

Accepted on 2026-12-31. The owner asked for a proof by backtest of the three
ways to sell, and after it for this ADR to be brought up to those results,
agreed with the reviewer, built and pushed. The default is the owner's:
"Let's enable 35% setting by default". The acceptance was the reviewer's to
give: "I accept ADR-045 as written at commit `3c06b2a`, with the default
entry cut-off of 20% and holding cut-off of 35%." It had six corrections to
the first revision, two figures in the second and none in the third.

**Implemented on 2026-12-31**, in the steps of the plan. The reviewer
approved the code and the documents without a correction.

**The validation of step 3.** The suite of 2,539 tests passes on Python
3.13 and 3.12, with `uv run ty check` and the hooks. Of the golden files
`candidates.csv` of `as_shipped` moved and nothing else: a buy now ends at
place 6 of 30, and the rest read `SKIP:beyond_cutoff` where the run used to
stop at its last free slot. The pinned replay did not move. Of 27 small
wrong changes to the new lines, six of them to the order of the refusals,
the tests notice every one.

Each pair below is the code before and the new code at the same rule. Every
file, and every row of the four tables kept by date, is the same to the
byte, but for `params.json`, where the cut-offs and the scratch paths
differ. The code before is `6a4b918`. In the second pair it is a replay kept
from the study, made with the code of ADR-053's validation and ADR-055's
three values named: the two differ in those defaults and in the words of
messages, help and comments alone:

| Pair | Code before | New code | Run dates | Trades | Ranking rows |
| --- | --- | --- | --- | --- | --- |
| NSE's files, 2016-01-06 to 2026-12-23 | nothing set | hold at 0 | 573 | 2,148 | 359,901 |
| NSE's files, 2016-01-06 to 2026-12-23 | `--set cut_off_pct=0.35` | nothing set | 573 | 1,841 | 359,904 |
| Kite's candles, 2025-12-24 to 2026-12-23 | nothing set | hold at 0 | 53 | 88 | 51,005 |
| Kite's candles, 2025-12-24 to 2026-12-23 | `--set cut_off_pct=0.35` | nothing set | 53 | 76 | 51,005 |

In the second and the fourth no name was bought beyond the top 20% of its
ranking, no holding inside the top 35% was sold as `rank_cutoff`, and every
ranked one beyond it was.

**Still by hand, before the next live run, and no condition of the status:**
the owner's plan, whose `run.json` shows that no line in `.env` holds the
default back.

## References

- ADR-007 (settings), ADR-023 (the harness and `--set`), ADR-033 (what the
  fraction is a fraction of), ADR-034, ADR-046 and ADR-047 (what keeps new
  money out of a holding), ADR-038 and ADR-039 (what a replay assumes),
  ADR-052 (the 500), ADR-055 (the defaults this was measured on)
- `src/stocks_on_the_move/rules.py` (`exit_check`), `pipeline.py`
  (`buy_candidates`, `resize_positions`), `params.py`, `settings.py`,
  `backtest.py` (`parse_overrides`)
- The research kit beside this checkout, `../stocks-on-the-move-research/`:
  `REPORT.md` section 8, for the earlier configuration. The study of
  2026-12-31 is not in the kit yet

## Notes

- **Whether the long holds of 2016-2026 come again** is not known. In
  2011-2015 fewer did.
- **A rebalance with the wider hold was not measured.** All of the above has
  the size rebalance off, as it is by default.
