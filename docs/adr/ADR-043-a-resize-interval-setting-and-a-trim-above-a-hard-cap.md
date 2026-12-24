# ADR-043: A resize interval that can be switched off, and a trim above a hard cap

- **Status**: Proposed
- **Date**: 2026-12-24
- **Last Updated**: 2026-12-24
- **Author**: Aditya Zagade

## Context

Every twelve days or more, step 9 moves each holding back to its ATR
target (ADR-027). The interval is a constant in `StrategyParams`. A
backtest can change it with `--set resize_after_days=`; a live run
cannot.

The size rebalance does two things, and only one of them is its purpose.

**It trades a great deal.** In the owner's saved replay over every NSE
equity it is 57% of all trades. Each sale it makes, of any size, pays the
Rs 15.34 DP charge (ADR-040). Replayed outside the repository over
2016-2026 on the 500 most traded names, before tax, with realistic fills
(ADR-038), mean of five weekdays:

| `RISK_FACTOR` | Size rebalance | Trades a year | Cost a year, Rs 1 lakh | CAGR, Rs 1 lakh | CAGR, Rs 10 lakh |
| --- | --- | --- | --- | --- | --- |
| 0.001 | every 12 days | 541 | 3.9% | 8.7% | 11.8% |
| 0.001 | never | 230 | 1.9% | 12.7% | 14.0% |
| 0.002 | every 12 days | 493 | 3.1% | 20.3% | 21.1% |
| 0.002 | never | 193 | 1.9% | 21.8% | 21.9% |

The saving in trades and cost shows in every row. The gain in return
does not: at 0.002 it is inside the spread between weekdays, and over
2022-2026 it went the other way, 16.0% with the rebalance and 15.0%
without. These rows are on Kite's candles, which hold only the companies
that survive today (ADR-039). The last row also carries the entry test of
ADR-046, which by itself moved the second row by 0.1.

**It is the only rule that sells a winner down.** `MAX_WEIGHT` caps a
position when it is opened and at each rebalance, and nowhere else. With
the rebalance off in the replay, at `RISK_FACTOR=0.002`, the largest
single holding reached:

| Price source, universe | Largest holding, share of the account |
| --- | --- |
| Kite's candles, 500 most traded | 25% |
| NSE's files with the delisted companies, 500 most traded | 15% |
| NSE's files, every equity | 34% |

A rule that sells any holding above 15% of the account back to 10% was
tried beside it. On Kite's candles it cut the peak from 25% to 17% and
left the after-tax return where it was: 18.7% to 18.8% on Rs 1 lakh,
18.9% to 18.9% on Rs 10 lakh. On NSE's files with the delisted companies
it never fired.

## Decision

Two settings, both defaulting to what the run does today.

1. **`RESIZE_AFTER_DAYS`**, default 12. The constant becomes a setting
   with the same value and the same meaning: a size rebalance is due when
   that many days have passed since the last (ADR-027). **`0` switches
   the rebalance off**: step 9 writes an empty `sizing.csv`, records
   `resize_performed: false` and leaves `last_resize_date` alone.
   `FORCE_RESIZE=1` still forces one.
2. **`TRIM_ABOVE_WEIGHT`**, default 0, which is off. When set, on every
   run, after the exits and the cash raised for a withdrawal and before
   the size rebalance: a holding worth more than that fraction of equity
   is sold down to `MAX_WEIGHT` of equity. Both are measured at the
   prices the run values the portfolio at. The intent's reason is
   `trim`; it is a sale, so it goes in any regime; its verdicts go to a
   table of their own, `trims.csv`. It is a `StrategyParams` field, as
   `resize_after_days` is, so a backtest can vary the pair with `--set`.
3. **The two are tied in the settings.** `TRIM_ABOVE_WEIGHT`, when set,
   must be above `MAX_WEIGHT`. `RESIZE_AFTER_DAYS=0` with
   `TRIM_ABOVE_WEIGHT=0` refuses to start, naming both: with the
   rebalance off nothing else limits a holding after entry. An owner who
   wants exactly that sets `TRIM_ABOVE_WEIGHT=1`, which can never fire,
   and has said so in `.env`.

The values tried were `RESIZE_AFTER_DAYS=0` with
`TRIM_ABOVE_WEIGHT=0.15`.

**This ADR does not touch `RISK_FACTOR`.** It is the owner's line in
`.env`. On every NSE equity with today's rules, 0.002 replayed at 7.1% a
year on Rs 1 lakh and 9.5% on Rs 10 lakh after tax, with a worst fall of
66%. The table above is the case for settling this ADR and the universe
(ADR-044) before that line is changed.

**The first run after a switch.** Setting `RESIZE_AFTER_DAYS=0` trades
nothing by itself. Setting `TRIM_ABOVE_WEIGHT=0.15` sells down, in one
run, whatever is above 15% that day; today the account holds nothing.
Setting `RESIZE_AFTER_DAYS` back from 0 makes a rebalance due at once,
because the last date is by then old: every holding is resized in that
run. Each of the three is read as a `PLAN_ONLY=1` run first.

## Consequences

### Positive

- The owner can stop the trades that cost the most for what they do,
  with a line in `.env` and no code change.
- A holding has a ceiling that does not depend on the rebalance.
- The interval can also be lengthened, which nobody has tested and which
  the harness can now be asked about.

### Negative

- With the rebalance off, a holding that has fallen far below its target
  is never topped up, and one that has grown is cut only at the trim's
  line. Position sizes stop tracking volatility after entry. That is the
  trade being offered.
- The return side of the evidence is weak, as Context says. The owner is
  choosing fewer trades and lower cost, not a tested gain.
- The trim's evidence is thinner still: one threshold, one target, and
  on the fuller data it did nothing because nothing reached 15%.
- Two more settings, and a combination that refuses to start.
- `0` changes meaning for a backtest. Today `--set resize_after_days=0`
  makes a rebalance due on every run, because the test is "fewer days
  than that". Here it means never, and every run is `1`. The owner's
  saved no-resize replay used 100000 and is unaffected.

### Neutral

- With the defaults no trade changes and the golden files do not move.
- `resize_after_days` stays a `StrategyParams` field, so an existing
  `--set resize_after_days=` backtest keeps working for any value but 0
  (Negative).
- ADR-027 is not superseded: the state file, the elapsed-time rule and
  `FORCE_RESIZE` stand. Its twelve days becomes a default.

## Alternatives Considered

### Option 1: Status quo, twelve days in code

**Pros:**

- The book's cadence; nothing to configure wrongly.

**Cons:**

- More than half of all trades, each sale paying a fixed charge, with
  no way for the owner to choose otherwise.

### Option 2: The setting without the trim

**Pros:**

- One setting, not two.

**Cons:**

- The 25% and 34% holdings in Context. The 10% cap would become a cap at
  entry only, without anyone having decided that.

### Option 3: Resize only a position that is far from its target

A tolerance band: act when a holding is 25% or 50% off.

**Pros:**

- Keeps sizes near their targets with fewer trades.

**Cons:**

- In the report's first edition it landed between the two rows above on
  both trades and return. One more number to choose, for a middle
  result.

### Option 4: A longer interval and no off switch

**Cons:**

- Untested. The setting in the Decision allows it without ruling out
  the case that was tested.

### Option 5: Switch it off with a very large interval

As the owner's saved no-resize replay did, with 100000.

**Pros:**

- `0` keeps the meaning it has today.

**Cons:**

- A magic number in `.env`, and the settings cannot tell "off" from
  "rarely", so they cannot ask for a trim beside it.

## Implementation Plan

1. **The setting for the interval**, one commit: `RESIZE_AFTER_DAYS` in
   `settings.py` and through `StrategyParams.from_settings`; the off case
   in `resize_positions`; `FORCE_RESIZE`'s description; `.env.example`
   regenerated. Tests: 0 skips with and without a state file and writes
   no date; `FORCE_RESIZE=1` overrides 0; 12 behaves as today.
2. **The trim**, one commit: `TRIM_ABOVE_WEIGHT`, the step, `trims.csv`,
   the two checks in the settings. Tests: a holding at 16% is sold to
   10% and one at 14% is left; it runs in a bear regime; a sale that
   does not fill leaves the holding; a plan shows it and writes nothing;
   the refused combinations name their variables.
3. **Docs**: `ONBOARDING.md` on sizing and in the glossary; `CLAUDE.md`
   is unaffected.
4. **Validation before Implemented.** Suite green, golden files
   untouched, `uv run ty check` clean. Then the owner's `PLAN_ONLY=1`
   run with the defaults, whose tables match the plan before the change.

## References

- ADR-027 (the cadence this makes configurable), ADR-034 (a top-up is
  new money and follows the entry filters), ADR-038 (the fills the table
  was replayed with), ADR-039 (the two price sources), ADR-040 (the DP
  charge), ADR-044 (the universe)
- `src/stocks_on_the_move/params.py` (`resize_after_days`),
  `pipeline.py` (`resize_positions`), `rules.py` (`size`), `settings.py`
  (`force_resize`, `max_weight`)
- The research kit beside this checkout,
  `../stocks-on-the-move-research/`: `REPORT.md` sections 3, 4 and 12.3;
  `out/report_v2/` and `out/survivorship/` for the runs

## Notes

Put to the owner:

1. **Refuse `RESIZE_AFTER_DAYS=0` without a trim, or only warn.** The
   Decision refuses. A warning on every run is the softer form.
2. **The trim's numbers.** 15% and back to `MAX_WEIGHT` are the pair
   that was tried. Nothing says they are the best pair.
