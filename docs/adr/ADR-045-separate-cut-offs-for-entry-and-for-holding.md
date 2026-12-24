# ADR-045: Separate cut-offs for entry and for holding

- **Status**: Proposed
- **Date**: 2026-12-24
- **Last Updated**: 2026-12-24
- **Author**: Aditya Zagade

## Context

`CUT_OFF_PCT`, 0.20, does two jobs. A name is bought only while it ranks
in the top fifth, and a holding is sold as `rank_cutoff` the week it
leaves the top fifth.

**The two jobs read the number from two places.** `exit_check` takes it
from the run's `StrategyParams`. `buy_candidates` takes it from the
settings. In a live run the two are the same number. In a backtest,
`--set cut_off_pct=0.35` reaches the parameters and not the settings, so
that replay sells at 35% and still buys at 20%. The harness cannot run
the test its flag describes, and runs a different one without saying so.

**That different one is a real proposal.** An outside review of the
research report suggested it: buy from the top 20% as today, sell only
when a holding leaves the top 35%. Replayed outside the repository, after
tax, Rs 1 lakh / Rs 10 lakh, mean of five weekdays:

| Price source, period | Hold top 20% | Hold top 35% | Gain |
| --- | --- | --- | --- |
| Kite's candles, 2016-2026 | 18.7% / 18.9% | 22.7% / 22.1% | +3.9 / +3.2 |
| NSE's files, 2016-2026 | 16.4% / 16.7% | 19.3% / 19.6% | +2.9 / +2.9 |
| NSE's files, December 2021 to 2026 | 14.1% / 14.0% | 18.0% / 17.1% | +3.9 / +3.1 |
| **NSE's files, 2011-2015** | 11.6% / 13.3% | 11.8% / 13.3% | **+0.2 / 0.0** |

Every row is a fully invested variant: the 500 most traded names
(ADR-044), `RISK_FACTOR=0.002`, no size rebalance (ADR-043), no entry
below the stop (ADR-046), idle cash in a liquid fund. **None of it was
measured on today's configuration.**

What holds up, on Kite's candles and Rs 1 lakh:

- It is the hold side. Entry at 35% with the hold at 20% adds 0.1.
- It is a plateau: a hold at 30% adds 2.8, 35% adds 3.9, 40% adds 3.6,
  45% adds 4.0, 50% adds 2.2.
- It is ahead on all five weekdays, in both halves of 2016-2026, at
  twice the slippage, and on 300, 750 and 1,000 names.

What does not:

- **The five years before the sample show nothing**, the last row above.
- **It needs this score.** Ranked by twelve-month return the wider hold
  loses 1.3 points; by NSE's own momentum score, 1.1.
- **The names it keeps are not better names.** A stock the 20% rule sold
  while still in the top 35% went on to do no better than the average
  new buy: +0.4% after 20 sessions, -0.8% after 40, -1.3% after 120.
- **The money is in a few stocks.** On Rs 10 lakh one stock is 36% of
  the difference, three are 58%, ten are 89%, and without the top twenty
  it is negative.

What is structural is small: 163 trades a year where there were 192,
cost of 1.5% of a Rs 1 lakh account where it was 1.9%, and 19% of gains
taxed as long-term where it was 6.5%. That is about 0.4 points a year
from cost and 0.4 from tax. The rest is a few long holds that ran in
2016-2026 and did not come in 2011-2015.

## Decision

Two cut-offs, equal until the owner says otherwise, and one place to
read them from.

1. **`HOLD_CUT_OFF_PCT`**, a new setting, default 0, which means "the
   same as `CUT_OFF_PCT`". When set it must be at least `CUT_OFF_PCT`
   and at most 1; a hold cut-off tighter than the entry cut-off is
   refused, in the settings and wherever a parameter set is built.
2. **`CUT_OFF_PCT` keeps its name and its value** and is described as
   the entry threshold: a name is bought only inside it.
3. **The exit reads the hold cut-off.** `StrategyParams` gains
   `hold_cut_off_pct` with the same meaning of 0, and `exit_check`
   compares a holding's percentile with it. The reason in `exits.csv`
   stays `rank_cutoff`.
4. **The buy step reads the entry cut-off from the run's parameters**,
   as every other rule does, and no longer from the settings. In a
   backtest `--set cut_off_pct=0.35` then moves both sides, which is what
   it says, and `--set hold_cut_off_pct=0.35` moves the hold alone.

The value proposed for trial is `HOLD_CUT_OFF_PCT=0.35`, **in a paper
account for a year**, beside the live run and under its own `RUNS_DIR`
(`ONBOARDING.md` section 2). This ADR does not propose it for the live
account. The expectation to hold it to is under a point a year.

**The first run after a switch.** Setting `HOLD_CUT_OFF_PCT=0.35` sells
nothing; it keeps what the tighter rule would have sold. Setting it back
to 0 sells, in one run, every holding ranked between the two lines.

## Consequences

### Positive

- The asymmetric rule can be tried with one line in `.env`, and replayed
  by a flag that says what it does.
- A backtest of a wider or narrower cut-off tests that cut-off on both
  sides. Today it tests it on one.
- Where it is switched on: fewer trades, lower cost, and more of the
  gains held past a year.

### Negative

- The case for more return rests on one decade and a handful of long
  holds. Nothing in 2011-2015 supports it.
- It was not replayed on the whole exchange, at `RISK_FACTOR=0.001`, or
  with the size rebalance on. On the plan of 2026-12-23, which ranked
  2,355 names, 35% is 824 names where 20% is 471.
- A holding kept longer frees its slot later: in the replay the wider
  hold made 163 trades a year against 192.
- An existing backtest command that passes `--set cut_off_pct=` gives a
  different result after this change. The old behaviour is
  `--set hold_cut_off_pct=`.
- One more setting.

### Neutral

- With the default no trade changes and the golden files do not move.
- `MAX_POSITIONS` is read from the settings in the same function and is
  not a strategy parameter. It is left as it is (Notes).
- Under ADR-044's mode, a holding outside the buyable set is placed by
  its score and judged against the hold cut-off like any other.

## Alternatives Considered

### Option 1: Status quo

One cut-off, read from the parameters by the exit and from the settings
by the buy step.

**Pros:**

- One number; the book's rule.

**Cons:**

- The backtest flag does something other than it says, and the one rule
  change an outside review rated most promising needs a code edit to
  try.

### Option 2: Fix the flag and add no setting

Point 4 alone.

**Pros:**

- Removes the trap with the smallest change.

**Cons:**

- The asymmetric rule then cannot be replayed at all, by accident or on
  purpose.

### Option 3: Make 0.35 the default hold cut-off

**Cons:**

- A change to live behaviour on evidence that is absent in the one
  period the rule was not chosen on.

### Option 4: Hold by a count of ranks, not a fraction

Keep a holding while it is in the top N names.

**Pros:**

- Means the same thing whatever the size of the universe.

**Cons:**

- Untested. Under ADR-044 the ranking has a fixed size and the fraction
  is already a count.

### Option 5: Never sell on rank

**Cons:**

- Replayed, it added 1.9 points where 35% added 3.9, and it leaves the
  trend average, the gap and the stop as the only exits.

## Implementation Plan

1. **The parameter and the buy step**, one commit: `hold_cut_off_pct` on
   `StrategyParams`, `exit_check`, `buy_candidates` reading the
   parameters. Tests: with the defaults every existing test passes
   unchanged; an override of `cut_off_pct` moves entries and exits; an
   override of `hold_cut_off_pct` moves exits only; a hold cut-off below
   the entry cut-off is refused.
2. **The setting**, one commit: `HOLD_CUT_OFF_PCT`, its check against
   `CUT_OFF_PCT`, the two descriptions, `.env.example` regenerated.
3. **Docs**: `ONBOARDING.md` on the exits and in the glossary.
4. **Validation before Implemented.** Suite green, golden files
   untouched, `uv run ty check` clean. A replay with
   `--set hold_cut_off_pct=0.35` in which no holding inside the top 35%
   is sold as `rank_cutoff` and no name outside the top 20% is bought.
   Then the owner's `PLAN_ONLY=1` run with the defaults, whose tables
   match the plan before the change.

## References

- ADR-007 (settings), ADR-023 (the harness and `--set`), ADR-033 (what
  the ranking holds, and so what the fraction is a fraction of), ADR-039
  (the two price sources), ADR-043, ADR-044
- `src/stocks_on_the_move/rules.py` (`exit_check`), `pipeline.py`
  (`buy_candidates`), `params.py` (`cut_off_pct`, `from_settings`),
  `backtest.py` (`parse_overrides`), `settings.py` (`cut_off_pct`)
- The research kit beside this checkout,
  `../stocks-on-the-move-research/`: `REPORT.md` section 8;
  `out/review/` and `out/survivorship/` for the runs

## Notes

What we do not know:

- **Whether the gain exists on today's configuration.** Not replayed.
- **Whether 2016-2026's long holds come again.** In 2011-2015 they did
  not.

Put to the owner:

1. **Paper first.** The Decision proposes a year in a paper account. The
   setting does not enforce that.
2. **`MAX_POSITIONS` as a strategy parameter.** It has the same shape of
   problem: a backtest can vary it only through the environment. Not
   changed here.
