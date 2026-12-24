# ADR-038: A backtest that fills at the open, refuses locked days and reports daily marks

- **Status**: Proposed
- **Date**: 2026-12-24
- **Last Updated**: 2026-12-24
- **Author**: Aditya Zagade

## Context

The harness of ADR-023 replays the live rules over the candle cache. Its
decisions are sound: a run date sees candles strictly before it, which is
what the live run does too since ADR-037. Its fills and its report are
not. Every intent fills in full at the run date's close at a flat
`FEES_PCT` plus `SLIPPAGE_PCT`, equity is marked once a week, and one
weekday is replayed. ADR-023 accepted that because the conventions
"flatter every variant alike", and the module's docstring says the same
of the universe.

They do not. The owner's rules over 2016-2026, before tax, on Kite's
candles for every NSE equity listed today, replayed with the harness's
conventions and with fills an order could get (the run date's open, the
broker's real charges, slippage by turnover, no fill on a locked day):

| Universe | Harness, Rs 1 lakh | Realistic, Rs 1 lakh | Harness, Rs 10 lakh | Realistic, Rs 10 lakh |
| --- | --- | --- | --- | --- |
| Every NSE equity | 21.9% | 6.3% | 21.9% | 9.2% |
| Today's NIFTY 500 list | 16.8% | 13.2% | 17.4% | 16.6% |
| 500 most traded, chosen with past data only | 12.7% | 8.7% | 13.2% | 11.8% |

The harness puts the whole exchange first by five points a year. With
realistic fills it is last. A tool that reverses the order of the variants
cannot choose between them.

The figures are from a replay engine kept outside the repository
(References). In the harness's own mode it reproduces the harness to the
rupee on four of the owner's saved runs (final equity 212,718 in both,
over 2,143 trades); the realistic columns are the same engine with the
conventions changed. Each figure is the mean of five replays, one per
weekday. What moves them, largest first:

- **Fills on locked days.** A stock locked at its upper band all day has
  buyers and no sellers, and a buy order does not fill. The harness fills
  it at the close. In the owner's saved replay 9 of 97 buys were on such
  days. With real costs in both, allowing those fills turns 6.3% into
  15.3% on Rs 1 lakh.
- **Costs.** The harness books 0.15% plus 0.05% a side. Zerodha charges
  about 0.12% of a buy and 0.10% of a sale, plus Rs 15.34 for each stock
  sold on a day whatever the size (ADR-040), and slippage in a name that
  trades under Rs 1 crore a day is not 0.05%. On Rs 1 lakh spread over
  every NSE equity, costs come to 6.5% of the account a year where the
  harness models 1.4%.
- **One weekday.** Under the same rules the five weekdays differ by 1.5
  to 5 points a year, more than most rule changes are worth. ADR-028's
  evidence was 218 Wednesdays.
- **Weekly marks.** For one fully invested variant the worst fall was 34%
  on weekly marks averaged over the weekdays, and 37% to 38% on daily
  marks for the worst weekday.
- **No largest holding.** With the size rebalance switched off in the
  replay, one holding reached 25% of the account against a `MAX_WEIGHT`
  of 10%, and no number in the summary showed it (ADR-043).

The remaining convention, today's list of companies applied to the past,
has an ADR of its own (ADR-039).

## Decision

The replay keeps its decisions and changes its fills, its costs and its
report. Each assumption becomes a flag whose default is the realistic one,
so its size can be measured inside the harness.

**Fills.**

- `ReplayBroker` quotes the run date's **open** for `ltp` and `quote`.
  Inside `run()` the equity a size is a fraction of, the cash test and
  the fill then share one price, the first that exists after the
  decision. `--fill close` keeps the old quote.
- A `ReplayExecutor` in `backtest.py` replaces the borrowed `PlanExecutor`
  (ADR-023 called it `SimExecutor`). It applies the live sendability
  checks, then refuses a fill on a **locked day**: a run date whose high
  equals its low. A BUY is refused when that price is above the previous
  close, a SELL when it is below. The refusal reason is `locked`, the
  tables read `SKIP:locked`, the holding or the cash stays, and the next
  run decides again. `--locked fill` switches the rule off.
- No number a decision reads comes from the run date's candle. A test
  asserts that changing the run date's close or volume changes no
  decision and no fill of that date.

**Costs.**

- Charges come from the function the ledger books with: the flat
  `FEES_PCT` today, the broker's schedule once ADR-040 is in.
- Slippage is carried in the fill price, as a live fill's average price
  carries it (ADR-019), and follows the name's 20-day mean rupee turnover
  through the day before:

  | Turnover a day | Slippage a side |
  | --- | --- |
  | Rs 50 crore or more | 0.05% |
  | Rs 10 crore to 50 crore | 0.10% |
  | Rs 2 crore to 10 crore | 0.20% |
  | Rs 50 lakh to 2 crore | 0.40% |
  | Less, or unknown | 1.00% |

  `--slippage flat` keeps `SLIPPAGE_PCT`; `--slippage-scale N` multiplies
  the table, for a stress run.

**Report.**

- `equity_daily.csv`: one row per session from the first run date to the
  last, cash plus holdings at that session's close. A holding with no
  candle that day keeps its last close.
- `summary.json` gains `max_drawdown_daily` with its dates,
  `largest_position` (the highest share of equity one holding reached at
  any daily mark, with the name and the date) and `cost_per_year` (charges
  and slippage as a fraction of mean equity). Existing fields keep their
  definitions.
- `run --weekdays 0,1,2,3,4` replays each weekday into its own
  subdirectory and writes a combined summary: the mean, the worst and the
  best CAGR, the deepest `max_drawdown_daily`, the largest position.
  `compare` prints those when a label has them. Without the option the
  replay runs the configured `TRADING_WEEKDAY`, as today.
- `warm --index NAME`, repeatable, also fetches that index;
  `run --benchmark NAME`, repeatable, adds its CAGR, volatility and worst
  daily fall over the same dates. These are price indices: a fund that
  tracks one also receives the dividends.
- `params.json` records every flag. `SUMMARY_NOTE` and the module
  docstring are written from them, and no longer say the conventions
  flatter every variant alike.

Unchanged: the rules, the as-of discipline, the output directory, the
byte-identical repeat of a replay, and the survivorship of Kite's list.

## Consequences

### Positive

- The order of two variants no longer depends on fills no order can get.
  Universe and cost questions, which the harness could not be trusted
  with, can be put to it.
- The summary carries the numbers a decision turns on: the worst
  weekday, the worst fall on daily marks, the largest holding, the cost.
- Each convention can be switched back alone, so the next reader can
  measure it and need not take this ADR's table on trust.
- The engine outside the repository becomes a cross-check, not the place
  where evidence is made.

### Negative

- Summaries written before this change are not comparable with new ones.
  `--fill close --locked fill --slippage flat` reproduces the old
  conventions; baselines are run again.
- The locked-day rule is an assumption. Some one-price days do trade, and
  a daily candle cannot say how much. The rule errs against the strategy
  when it wants to buy at an upper band or sell at a lower one. The
  summary's note says so.
- The slippage table is a guess with no fill of the owner's behind it.
  `orders.csv` (ADR-019) is where the real figure will come from.
- Five weekdays are five replays. The harness runs the whole pipeline for
  every run date, so a long range over every NSE equity is slow.
- The open is the earliest price a run could get. The owner's live runs
  started at 08:50, 09:26, 09:27, 10:46, 13:43 and 22:20 (ADR-037); a run
  at 13:43 trades at neither the open nor the close, and one at 22:20
  does not trade that day at all. Daily candles cannot model either.

### Neutral

- The live run is not touched and the golden files do not move. The
  expected summary in `tests/test_backtest.py` does.
- ADR-023 is not superseded. Its harness, its as-of rule and its reuse of
  the live functions stand; this ADR changes what a fill and a summary
  are.

## Alternatives Considered

### Option 1: Status quo

Close fills, flat costs, weekly marks, one weekday.

**Pros:**

- Nothing to build; old summaries stay comparable.

**Cons:**

- The table in Context. The harness ranks the owner's universes in the
  reverse of the order realistic fills give.

### Option 2: Adopt the outside engine as the backtest

It reads aligned panels where the harness runs the whole pipeline once
per run date.

**Pros:**

- Fast enough to try many variants: about 200 were run for the report.

**Cons:**

- A second implementation of every rule, which is what ADR-023's Option 2
  was rejected for. It agreed with the harness to the rupee on four runs;
  nothing keeps it agreeing after the next rule change.

### Option 3: Keep the close, add only costs and the locked-day rule

**Pros:**

- Smaller change; marks and fills already share a price.

**Cons:**

- A run decides on the day before and trades that morning. The close is
  the last price of the day, not the first, and a fill there assumes a
  run that starts at 15:29.

### Option 4: Fill at the open of the day after the run date

**Cons:**

- The live run trades on its own date. This would add a day's delay the
  account does not have.

## Implementation Plan

1. **Fills and costs**, one commit: the quote by `--fill`,
   `ReplayExecutor` with the locked-day rule and the slippage table, the
   flags in `params.json`. Tests: the open is quoted; a day locked up
   refuses the buy and fills the sell, and the mirror image; each edge of
   the slippage table; the run date's close and volume change nothing;
   and `--fill close --locked fill --slippage flat` reproduces today's
   expected summary byte for byte.
2. **Daily marks and the new summary fields**, one commit, with tests on
   a hand-built series that includes a holding with a missing day.
3. **Weekdays, benchmarks and `compare`**, one commit.
4. **Docs**: the backtest section of `ONBOARDING.md`, the paragraph in
   `README.md`, the module docstring.
5. **Validation before Implemented.** Suite green, `uv run ty check`
   clean. Then by the owner, on the warm cache: the old-conventions flags
   reproduce one saved summary exactly; and one variant with flat
   charges, over a range the cache holds (the saved runs start on
   2022-07-06), agrees with the outside engine run the same way over the
   same dates, to rounding. A difference is a bug in one of them and is
   found before this ADR closes. An earlier start needs a longer `warm`,
   and ADR-041 before a replay can cross the thin dates of 2019-2020.

## References

- ADR-023 (the harness), ADR-019 (`orders.csv`), ADR-037 (the live run
  decides on the day before, as the replay does), ADR-039 (the companies
  Kite no longer lists), ADR-040 (the charge schedule)
- `src/stocks_on_the_move/backtest.py` (`ReplayBroker.ltp`, `simulate`,
  `metrics`, `SUMMARY_NOTE`), `execution.py` (`Executor`, `PlanExecutor`,
  `_sendable`)
- The research kit beside this checkout,
  `../stocks-on-the-move-research/`: `REPORT.md` sections 4 and 12.1 for
  the tables, `research/rs_sim.py` for the engine and its locked-day and
  slippage rules, `research/validate_vs_harness.py` for the comparison
  with this harness

## Notes

What we do not know:

- **How much of a locked day trades.** The rule treats all of it as
  untradable in the direction of the lock.
- **What the owner's orders slip by.** No live fill exists yet: the
  trades ledger is empty.

Put to the owner:

1. **Open as the default fill.** The alternative is the close with the
   other changes (Option 3).
2. **Five weekdays as an option, not the default.** It keeps a plain
   `run` as quick as it is today; a strategy ADR that cites the harness
   would be expected to cite the five.
