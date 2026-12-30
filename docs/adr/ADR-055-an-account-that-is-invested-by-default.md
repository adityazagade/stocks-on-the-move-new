# ADR-055: An account that is invested by default

- **Status**: Implemented
- **Date**: 2026-12-30
- **Last Updated**: 2026-12-30
- **Author**: Aditya Zagade

## Context

Three defaults still say what they said before the research: `RISK_FACTOR`
0.001, `RESIZE_AFTER_DAYS` 12 and `TRIM_ABOVE_WEIGHT` 0. ADR-043 built the
last two and left their defaults to "an ADR of its own". ADR-044 and
ADR-052 left `RISK_FACTOR` alone. The owner asks for all three to move.

**0.001 leaves about half the account in cash.** A position is
`RISK_FACTOR` of equity divided by its ATR, so a share whose ATR is 2.5% of
its price gets 4% of the account, and `MAX_POSITIONS` stops the buying at
25. At 0.002 the same share gets 8%. One whose ATR is 1.25% gets 8% and then
10%, where `MAX_WEIGHT` caps it. The risk budget doubles, and a position
doubles only where the cap, the cash and whole shares let it.

**The rebalance trades a great deal.** It is 57% to 65% of all trades at 12
days (ADR-043), and the first sale of a stock on a day pays a fixed charge.

These are estimates of the outside engine, from its table in ADR-043: the
500 most traded names on NSE's files with the delisted companies, a year's
return after costs and tax, the mean of five weekdays, and in brackets the
worst fall of the worst weekday. They were made under the rules before
ADR-046, which keeps a buy from going in below its stop. The first column
is today's defaults and the last is what is proposed, but for the trim,
which moved a row on these files by less than 0.01 points:

| Period, capital | 0.001, 12 days | 0.002, 12 days | 0.002, 91 days | 0.002, never |
| --- | --- | --- | --- | --- |
| 2016-2026, Rs 1 lakh | 6.4% (-34%) | 14.1% (-48%) | 16.0% (-44%) | 15.6% (-43%) |
| 2016-2026, Rs 10 lakh | 9.1% (-33%) | 15.7% (-38%) | 16.9% (-41%) | 16.0% (-38%) |
| 2011-2015, Rs 1 lakh | 1.3% (-26%) | 6.7% (-32%) | 11.0% (-32%) | 11.1% (-32%) |
| 2011-2015, Rs 10 lakh | 5.6% (-21%) | 11.3% (-30%) | 12.4% (-31%) | 12.8% (-31%) |

And what the rebalance costs at 0.002, trades a year and cost a year:

| Period, capital | 12 days | Never |
| --- | --- | --- |
| 2016-2026, Rs 1 lakh | 487, 3.4% | 199, 2.1% |
| 2016-2026, Rs 10 lakh | 518, 2.2% | 195, 1.6% |
| 2011-2015, Rs 1 lakh | 449, 6.3% | 174, 3.4% |
| 2011-2015, Rs 10 lakh | 468, 3.2% | 172, 2.3% |

**The package's own harness agrees on the risk and on the trades**, on one
weekday, before tax and under today's rules. NSE's files, Wednesdays,
2016-01-06 to 2026-12-23, Rs 1 lakh:

| `RISK_FACTOR` | Rebalance, trim | A year | Worst fall, daily | Invested | Holdings | Trades a year | Cost a year |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 0.001 | 12 days, none | 6.8% | 32% | 48% | 20.5 | 506 | 4.0% |
| 0.002 | 12 days, none | 16.0% | 41% | 81% | 17.6 | 479 | 3.4% |
| 0.001 | none, 15% | 8.7% | 30% | 52% | 20.5 | 227 | 2.1% |
| 0.002 | none, 15% | 15.7% | 40% | 82% | 17.8 | 196 | 2.1% |

Here never rebalancing was behind by 0.3 points a year at 0.002 and ahead by
1.9 at 0.001. The two replays with a trim made one between them. The note
every figure of that table goes with:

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

**What each change is good for**, since they are not the same kind of thing:

- **`RISK_FACTOR` is exposure, not skill.** The account is some 80%
  invested where it was half. The same ranking and entry rules earn more in
  a rising decade and lose more in a fall. Over 2016-2026 the worst fall
  goes from a third of the account to between 38% and 48%. The NIFTY 500
  itself fell 38% in the same years.
- **Never rebalancing is fewer trades and less cost.** That shows in every
  row. No return is claimed for it at 0.002. There the outside engine had it
  behind 12 days on 5 of 20 weekday rows, and on Kite's candles over
  2022-2026 by 1.0 point before tax (15.0% beside 16.0%, Rs 1 lakh).
- **The trim is a limit on one holding**, now that nothing else sells a
  winner down, and it is not a return either.

**It does not make the strategy better than a fund.** Bought and held over
2016-2026 for Rs 1 lakh and taxed at the end, NSE's price index NIFTY500
Momentum 50 gives 15.9% a year and Midcap150 Momentum 50 gives 18.2%. These
are simulations on the indices, without a fund's expenses or its tracking
error, and for part of the years the indices are NSE's own back-calculation.

## Decision

1. **`RISK_FACTOR` defaults to 0.002.**
2. **`RESIZE_AFTER_DAYS` defaults to 0**: no size rebalance, unless
   `FORCE_RESIZE=1` asks for one.
3. **`TRIM_ABOVE_WEIGHT` defaults to 0.15**: every run that reaches step 9.5
   tries to sell a holding worth more than 15% of equity down to
   `MAX_WEIGHT`, 10% by default, with ADR-043's refusals and ADR-053's
   question of whose the holding is.
4. `StrategyParams` takes its defaults from the settings, as it does now, so
   a backtest starts from the same three.
5. `MAX_WEIGHT`, `MAX_POSITIONS`, `MIN_POSITION_FRACTION`, `CUT_OFF_PCT` and
   every rule stay as they are.
6. **The message that refuses a trim at or under `MAX_WEIGHT`** offers 0 as a
   way out. With the rebalance off that leads to a second refusal, so it
   says that 0 needs `RESIZE_AFTER_DAYS` above 0.

**This replaces one thing in ADR-043**: the defaults of its two settings.
**Everything else ADR-043 decided is carried forward as it is written
there**: what the two settings mean, what of ADR-027 it carried forward, the
trim's one valuation, its refusals and its table, and what the settings
accept. On acceptance ADR-043 is marked Superseded by this ADR, in its
status line and in the index, and is otherwise left as written.

**What an `.env` says still stands**, and goes before a default. The rules
of ADR-043 on what goes together now meet other defaults, in the settings
and in `--set`:

| Set alone | Today | From here |
| --- | --- | --- |
| `RISK_FACTOR=0.001` | is the default | the old risk, no rebalance, the trim |
| `RESIZE_AFTER_DAYS=12` | is the default | the rebalance, and the trim as well |
| `RESIZE_AFTER_DAYS=0` | refused: nothing limits a holding | is the default |
| `TRIM_ABOVE_WEIGHT=0` | is the default | refused, for the same reason |
| `TRIM_ABOVE_WEIGHT=1` | the rebalance, no trim | neither |
| `MAX_WEIGHT=0.1499` | accepted | accepted |
| `MAX_WEIGHT` from 0.15 to 1 | accepted | refused: the trim would sell what a run may buy |

A refusal stops the run before its login and names the variable to set. The
environment is read before a replay's `--set`, so what the environment gets
wrong is refused whatever `--set` says.

**The strategy of before** is three lines together: `RISK_FACTOR=0.001`,
`RESIZE_AFTER_DAYS=12` and `TRIM_ABOVE_WEIGHT=0`.

**The first run after this lands.** A holding bought at 0.001 stays the size
it is: nothing tops it up, and new names are sized at the new risk beside
it. `FORCE_RESIZE=1` on one run asks for a rebalance of all of them, with
its usual refusals. The trim tries to sell a holding above 15% of the
account down to `MAX_WEIGHT`. An account with no holding of the strategy's
buys its first ones at the new size, and shares on the owner's record
(ADR-053) count in none of this. Whichever it is, the owner reads a plan
first, `PLAN_ONLY=1` with `ALLOW_KITE_EXECUTION=1` and `KILL_SWITCH=0`, so
that it asks what a live run would. Its `run.json` says which three values
were in force.

## Consequences

### Positive

- The account holds about what the research recommends, but for the liquid
  fund for idle cash and the wider hold (ADR-045), without a variable that
  has to be remembered.
- Fewer than half the trades of the same risk with the rebalance.
- A larger position is a smaller fixed charge on each rupee sold, and a
  dearer share can still be bought.

### Negative

- **It can lose more.** Of Rs 1 lakh at a peak, the outside engine's worst
  fall over 2016-2026 took Rs 43,000 where it took Rs 34,000. The regime
  gate does not prevent that: it stops buys and sells nothing.
- Fewer and larger positions, about 18 where the replays above had 21. One
  company matters more.
- Sizes stop following volatility after entry. A holding that has fallen
  far below its target is not topped up.
- The case for never over 91 days is thin. 91 days was ahead over 2016-2026.
- The trim sells on a valuation, with the gaps ADR-043 lists, and is now on
  for everyone who has not switched it off.
- Two lines that were fine alone in an `.env` now refuse to start.
- A backtest saved before this and one made after it differ in all three.
  `params.json` has them.

### Neutral

- No rule changes. With the three old values set, a run decides what it did,
  to the byte.
- A run that reaches step 9.5 writes `trims.csv`. A kill switch and a run
  that ended before it do not. `sizing.csv` is empty but for a forced
  rebalance, and the console shows step 9 as `not performed`.
- `strategy_state.json` keeps the date of the last rebalance, and only a
  forced one moves it. Setting `RESIZE_AFTER_DAYS` above 0 later makes one
  due by that date, so as a rule at once.
- ADR-043 reads Superseded in the index though nearly all of it stands.

## Alternatives Considered

### Option 1: Status quo, and the owner sets three lines in `.env`

**Pros:**

- No code, and nothing changes for a run without them.

**Cons:**

- The account the owner means to run depends on a file that is not
  versioned, and a backtest without the lines tests another strategy.

### Option 2: `RISK_FACTOR` 0.0015

**Pros:**

- A middle: on Kite's candles over 2016-2026 for Rs 1 lakh, the 500 with a
  rebalance every 12 days and the floor in shares ADR-052 has since removed,
  12.2% a year after tax beside 6.9% at 0.001 and 16.4% at 0.002.

**Cons:**

- The fall was no smaller: 37% beside 35%, by the mean of the weekdays'
  daily marks. It has not been replayed on NSE's files.

### Option 3: A rebalance every 91 days

**Pros:**

- Ahead of never at 0.002 over 2016-2026, by 0.3 and 0.8 points a year, and
  sizes still follow volatility.

**Cons:**

- Behind it over 2011-2015, by 0.2 and 0.4. The differences are inside the
  spread between weekdays, and are taken before the rounding above. It
  trades more, and each rebalance is a run that touches every holding.

### Option 4: `RISK_FACTOR` alone

**Pros:**

- The larger part of the difference, and one default.

**Cons:**

- More than twice the trades of the same risk without the rebalance, and
  over 2016-2026 the deepest fall of the four columns at Rs 1 lakh.

### Option 5: Equal weights

**Pros:**

- As invested, without a volatility in the size.

**Cons:**

- A new rule for the same exposure. In the research it did no better.

## Implementation Plan

1. **The defaults**, one commit: the three in `settings.py` with their
   descriptions, `.env.example` regenerated, the message of point 6, the text
   of the code that says what is on by default. Tests:
   - `Settings` and `StrategyParams` built with nothing say 0.002, 0 and
     0.15; each row of the table in the Decision, from the environment and
     from `--set`; the three old lines together are accepted;
   - a whole run with nothing set makes no rebalance with a state file and
     without one, writes `trims.csv` and no size, trims a holding above 15%,
     and buys at the new size;
   - a whole run of an account with no holding of the strategy's and one on
     the owner's record, which ranks among the names it could buy: the
     holding counts nothing in the equity, gets no order, and another name
     is bought at the size the new defaults give;
   - the golden files get a third config, `as_shipped`. It names none of the
     three, in the fixture or in the suite's shared settings, and compares
     `trims.csv` as well, so that what ships is pinned. The two weeks that
     are there name all three and do not move, and neither does the pinned
     replay. They keep the rebalance covered;
   - the suite's shared settings name the three old values, so that a test
     written for the rebalance still tests it.
2. **Docs**, one commit: `ONBOARDING.md` sections 1, 3 and 8, `README.md`.
3. **Validation before Implemented.** The suite on Python 3.13 and 3.12,
   `uv run ty check` and the hooks. Two pairs of replays each way, 2016-2026
   on NSE's files and one year on Kite's candles: the new code with nothing
   set beside the code before it with the three new values set, and the new
   code with the three old values set beside the code before it with
   nothing set. In each pair every file and every run date's tables are the
   same, byte for byte, but for the scratch paths in `params.json`. The
   values are given as settings, not by `--set`, which would leave the
   settings in that file different, and the labels are the same.

By hand afterwards, before the next live run, and no condition of the
status: the owner's plan, whose `run.json` shows that no line in `.env`
holds one of the three back.

## Implementation Status

Accepted on 2026-12-30. Asked whether this ADR should be written with these
three defaults, agreed with the reviewer, built and pushed before the next
live run, the owner answered "yes". The values are theirs, and the
acceptance was the reviewer's to give: "I accept ADR-055 as written at
`fb88121`, with ADR-043 marked Superseded and its remaining decisions
carried forward." It had six corrections to the first draft and none to the
second. ADR-043 is marked Superseded from the same commit.

**Implemented on 2026-12-30**, in the steps of the plan. The reviewer
approved the code as it was and had two corrections beside it: the tests of
the defaults now read an environment that says nothing else, and
`ONBOARDING.md` has the rebalance before the trim, as the run has.

**The validation of step 3.** The suite of 2,499 tests passes on Python
3.13 and 3.12, with `uv run ty check` and the hooks. No golden file that was
there moved, nor the pinned replay. Of 11 small wrong changes to the
defaults, to what the parameters take from them and to the message, the
tests notice every one, the check of `.env.example` left aside.

Each pair below is the code before at the three values and the new code at
the same, once by its defaults and once by the environment. Every file, and
every row of the four tables kept by date, is the same to the byte, but for
the scratch paths in `params.json`. The code before is `fe26603`, and in the
second pair the replay kept from ADR-053's validation, whose code differs
from it on a replay's path in the words of messages, help and comments
alone:

| Pair | New code | Run dates | Trades | Ranking rows |
|---|---|---|---|---|
| NSE's files, 2016-01-06 to 2026-12-23 | nothing set | 573 | 2,148 | 359,901 |
| NSE's files, 2016-01-06 to 2026-12-23 | the three of before | 573 | 5,551 | 359,924 |
| Kite's candles, 2025-12-24 to 2026-12-23 | nothing set | 53 | 88 | 51,005 |
| Kite's candles, 2025-12-24 to 2026-12-23 | the three of before | 53 | 220 | 51,007 |

The reviewer agreed to this status once the two corrections were in, both
suites passed and the four pairs came out the same.

**Still by hand, before the next live run, and no condition of the status:**
the owner's plan, whose `run.json` shows that no line in `.env` holds one of
the three back.

## References

- ADR-043 (the two settings, the replays and the trim; Superseded by this
  ADR on its acceptance, with what it carries forward named above), ADR-052
  (the 500, whose universe the replays use), ADR-045 (the wider hold,
  Proposed), ADR-026, ADR-027, ADR-009
- The research kit beside this checkout,
  `../stocks-on-the-move-research/`: `REPORT.md` sections 1, 4 and 11;
  `out/review/R5_risk.csv` for Option 2
- `src/stocks_on_the_move/settings.py`, `params.py`, `rules.py` (`size`),
  `pipeline.py` (`resize_positions`, `trim_positions`)
