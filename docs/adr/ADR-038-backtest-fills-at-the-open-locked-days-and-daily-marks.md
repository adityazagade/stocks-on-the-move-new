# ADR-038: A backtest that fills at the open, refuses locked days and reports daily marks

- **Status**: Proposed
- **Date**: 2026-12-24
- **Last Updated**: 2026-12-25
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
  it at the close. In the owner's saved one-year replay of every NSE
  equity, 9 of 97 new buys fell on a day with one price: 4 above the
  previous close, where a buy does not fill, and 5 below it, where it
  does. Of its 151 sales, 5 fell on a day locked below the previous
  close. The saved NIFTY 500 replays have no such fill in either
  direction. Over 2016-2026, with real costs in both, allowing those
  fills turns 6.3% into 15.3% on Rs 1 lakh.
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

Read against the owner's saved replays, the harness has two faults that
the table does not show:

- **A holding with no candle on the run date is worth nothing.** The
  replay's broker has no price for it, and `live_value` counts a missing
  price as zero: in the weekly mark, and in the equity every size of
  that run is a fraction of. Kite's history for FORCEMOT has no candle
  for the 76 sessions between 2023-10-25 and 2024-02-14. The saved
  4.5-year NIFTY 500 replay held it through them, and on 15 weekly marks
  the account was short of the holding, about 2% of equity. A holding at
  `MAX_WEIGHT` would have shown a fall of 10% that never happened. Of
  the 2,657 equity files in the cache, 193 lack a session between their
  first and last candle, 45 lack five or more in a row and 7 lack twenty
  or more. The outside engine marks at zero too unless a flag tells it
  to keep the last close, which is how it matched that replay to the
  rupee.
- **A replay can start with no cash.** A replay takes its cash from
  `STARTING_CASH`. The owner's `.env` has it at 0, because the account's
  money came in through the cash ledger, which a replay does not read.
  A replay from that `.env` buys nothing and writes a summary all the
  same.

The remaining convention, today's list of companies applied to the past,
has an ADR of its own (ADR-039).

## Decision

The replay keeps its decisions and changes its fills, its costs and its
report. Each assumption becomes a flag whose default is the realistic one,
so its size can be measured inside the harness.

**Fills.**

- `ReplayBroker` quotes the run date's **open** for `ltp` and `quote`,
  the first price that exists after the decision. `--fill close` keeps
  the old quote.
- **A name with no candle on the run date is quoted at its last close
  before that date**, the last price it traded at, so its value counts
  in the equity a size is a fraction of. An order in it is refused as
  `no_price`, as it is today: nothing traded that day to fill it.
- A `ReplayExecutor` in `backtest.py` replaces the borrowed `PlanExecutor`
  (ADR-023 called it `SimExecutor`). It applies the live sendability
  checks, then refuses a fill on a **locked day**: a run date whose high
  equals its low. A BUY is refused when that price is above the previous
  close, a SELL when it is below. The refusal reason is `locked`, the
  tables read `SKIP:locked`, the holding or the cash stays, and the next
  run decides again. `--locked fill` switches the rule off.
- **A decision reads one number of the run date's candle, its open**,
  where the live run reads the last price: in the equity behind a size
  and in the cash test. The locked-day rule reads the high and the low to
  say whether an order would have filled, not what to order. A test
  asserts that changing the run date's close or volume changes no
  decision and no fill of that date.

**Costs.**

- Charges come from the function the ledger books with: the flat
  `FEES_PCT` today, the broker's schedule once ADR-040 is in. Until then
  a replay has no DP charge: Rs 15.34 on each of the 151 sales of the
  saved one-year replay is Rs 2,316, 2.3% of Rs 1 lakh. The realistic
  columns in Context need both ADRs.
- **Slippage is a rate booked beside the charge**, in the ledger's
  `slippage_pct` column, as a paper run books `SLIPPAGE_PCT` today. The
  price of a fill stays the quote. The executor names the rate on the
  fill it reports and the booking uses it in place of `SLIPPAGE_PCT`; a
  fill that names none is booked as today, so the rows of a live or a
  paper run do not move.
- **The executor's cash test is made on the amount the booking will
  take**, slippage included. A buy the cash does not cover is refused as
  `no_cash`.
- The rate follows the name's 20-day mean rupee turnover through the day
  before:

  | Turnover a day | Slippage a side |
  | --- | --- |
  | Rs 50 crore or more | 0.05% |
  | Rs 10 crore to 50 crore | 0.10% |
  | Rs 2 crore to 10 crore | 0.20% |
  | Rs 50 lakh to 2 crore | 0.40% |
  | Less, or unknown | 1.00% |

  `--slippage flat` books `SLIPPAGE_PCT` for every name;
  `--slippage-scale N` multiplies the table, for a stress run.

**The account.**

- `run --cash N` sets the cash the replay starts with. Without it the
  replay uses `STARTING_CASH`. A replay that would start with no cash
  stops before its first date with a message, and writes nothing.

**Report.**

- `equity_daily.csv`: one row per session from the first run date to the
  last, cash plus holdings at that session's close. A holding with no
  candle that day keeps its last close.
- **The weekly files keep the close.** `equity.csv` and `weekly.csv` hold
  the values of `equity_daily.csv` on the run dates, whatever the fill.
  CAGR, volatility and `max_drawdown` are computed from them as today.
- `summary.json` gains `max_drawdown_daily`, with a `_peak` and a
  `_trough` date as `max_drawdown` has; `largest_position`, the highest
  share of equity one holding reached at any daily mark, with
  `largest_position_symbol` and `largest_position_date`; and
  `cost_per_year`, charges and slippage as a fraction of mean equity.
  Each field holds one plain value, because the console prints a field
  as it finds it. Existing fields keep their names and their
  definitions. Their values change where a holding had no candle on a
  run date, because the mark does.
- **The summary says how it was made.** `fill`, `locked`, `slippage`,
  `slippage_scale`, `charges` and `weekday` are fields of
  `summary.json`. `compare` and the console's research page print them
  as rows, and the console shows the note of each run selected, where
  today it shows the first one's. A summary without them was written
  before this ADR and is read as close fills, locked days filled, flat
  slippage and flat charges. `compare` says so in a line of its own when
  the summaries it prints were made differently.
- `run --weekdays 0,1,2,3,4` replays each weekday into a result directory
  of its own: an ordinary one, under the label with `-mon` to `-fri`
  added, which `compare` and the console open like any other. One more
  directory, under the plain label, holds the combined summary: the
  mean, the worst and the best CAGR, the deepest `max_drawdown_daily`,
  the largest position. `compare` prints those when a label has them.
  Without the option the replay runs the configured `TRADING_WEEKDAY`,
  as today.
- `warm --index NAME`, repeatable, also fetches that index;
  `run --benchmark NAME`, repeatable, adds its CAGR, volatility and worst
  daily fall over the same dates. These are price indices: a fund that
  tracks one also receives the dividends.
- `params.json` records every flag. `SUMMARY_NOTE` and the module
  docstring are written from them, and no longer say the conventions
  flatter every variant alike.

Unchanged: the rules, the as-of discipline, the output directory of a
plain `run`, the byte-identical repeat of a replay, and the survivorship
of Kite's list.

## Consequences

### Positive

- The order of two variants no longer depends on fills no order can get.
  Universe and cost questions, which the harness could not be trusted
  with, can be put to it.
- The summary carries the numbers a decision turns on: the worst
  weekday, the worst fall on daily marks, the largest holding, the cost.
- Each convention can be switched back alone, so the next reader can
  measure it and need not take this ADR's table on trust.
- Two results made differently cannot be read side by side without the
  difference on the page.
- A gap in Kite's history no longer takes a holding out of the account
  for the weeks it lasts.
- The engine outside the repository becomes a cross-check, not the place
  where evidence is made.

### Negative

- Summaries written before this change are not comparable with new ones.
  `--fill close --locked fill --slippage flat` reproduces the old
  conventions, and an old result exactly only where no holding lacked a
  candle on a run date. Three of the owner's four saved 4.5-year replays
  held FORCEMOT through its gap and will differ by the mark. Baselines
  are run again.
- The locked-day rule is an assumption. Some one-price days do trade, and
  a daily candle cannot say how much. The rule errs against the strategy
  when it wants to buy at an upper band or sell at a lower one. The
  summary's note says so.
- The slippage table is a guess with no fill of the owner's behind it.
  `orders.csv` (ADR-019) is where the real figure will come from.
- A buy that takes the last of the cash is sized by the pipeline with
  the flat `SLIPPAGE_PCT`, as in a live run, and tested by the executor
  with the table's rate. In a name the table charges more for, it is
  refused whole as `no_cash` where an order a few shares smaller would
  have filled.
- The table cannot be checked trade for trade against the outside
  engine. That engine applies it only with the broker's schedule, and
  sizes such a buy with the table's rate, so it buys the fewer shares.
  ADR-040 keeps the flat cushion in the sizing, so this stays true after
  it. The table has unit tests, and step 6 cross-checks everything else
  with flat slippage.
- Five weekdays are five replays. The harness runs the whole pipeline for
  every run date: about 1.6 seconds each over the 2,663 names of the
  whole exchange, measured while the machine was also making a plan run.
  The 233 weeks of the saved range are then about 6 minutes for one
  weekday and half an hour for five.
- The open is the earliest price a run could get. The owner's live runs
  started at 08:50, 09:26, 09:27, 10:46, 13:43 and 22:20 (ADR-037); a run
  at 13:43 trades at neither the open nor the close, and one at 22:20
  does not trade that day at all. Daily candles cannot model either.

### Neutral

- A live or a paper run books what it books today, and the golden files
  do not move. Two things on its path gain an optional value that only
  the replay sets: the fill, and the function that books it.
- `tests/test_backtest.py` holds no expected output today. It asserts
  the summary's note against a constant and the presence of the fields
  `compare` prints; the first assertion changes. The console's research
  page and its tests change with the note.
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

### Option 5: Carry slippage in the fill price

What this ADR first proposed: the executor reports a price already moved
by the slippage, as a live fill's average price is (ADR-019).

**Pros:**

- Nothing on the booking's path changes, not even by an optional value.

**Cons:**

- The replay runs as a paper run, and a paper booking adds
  `SLIPPAGE_PCT` to the price it is given. The rate would be counted
  twice, or the replay would set `SLIPPAGE_PCT` to zero and lose the
  cushion the planning functions keep in a live run.
- The cash test sees the quote, so a buy could be booked for up to 1%
  more than the cash it was tested against.
- `trades.csv` would hold prices no candle shows, and the cost of
  slippage could not be read from its columns.
- The outside engine adds the rate beside the fee. The two would differ
  on every trade by the product of the two rates, and the validation
  could not ask for the same trades.

## Implementation Plan

1. **Pin today's output first**, one commit, before anything else
   changes: a replay over a hand-built cache in which every holding has
   a candle on every run date, with its `equity.csv`, `weekly.csv`,
   `trades.csv` and the fields of today's `summary.json` kept as a
   fixture.
2. **Fills, costs and the account**, one commit: the quote by `--fill`
   and the last close for a name with no candle, `ReplayExecutor` with
   the locked-day rule, the rate on the fill and the cash test on it,
   `--cash`, the flags in `params.json` and in `summary.json`. Tests:
   the open is quoted; a holding with no candle is valued at its last
   close and an order in it refused; a day locked up refuses the buy and
   fills the sell, and the mirror image; each edge of the slippage
   table; a buy the cash covers before slippage and not after is
   refused, and no rate is booked twice; the run date's close and volume
   change nothing; a replay with no cash stops; and
   `--fill close --locked fill --slippage flat` reproduces the pinned
   files, and the pinned fields of the summary, byte for byte.
3. **Daily marks and the new summary fields**, one commit, with tests on
   a hand-built series that includes a holding with a missing day, and
   one that the weekly rows are the daily rows of the run dates.
4. **Weekdays, benchmarks, `compare` and the console**, one commit, with
   tests that a five-weekday result opens in `compare` and in the
   console, and that both show two summaries made differently as such.
5. **Docs**: the backtest section of `ONBOARDING.md`, the paragraph in
   `README.md`, the module docstring.
6. **Validation before Implemented.** Suite green, `uv run ty check`
   clean. Then three replays on the owner's warm cache, with `RUNS_DIR`
   pointed at a scratch directory so that nothing of the account is read
   or written, and their results put to the owner:
   - A configuration in which no holding lacked a candle (the saved
     NIFTY 500 one-year run, or the 4.5-year NIFTY 500 run with 12
     positions), on the code before this ADR and on the code after it
     with the old-conventions flags: the weekly files, the trades and
     the old summary fields are identical.
   - The same pair for a configuration that held FORCEMOT through its
     gap. The difference is the mark's, in those 15 weeks and in what
     follows from them. It is reported, and not expected to be nothing.
   - One variant with open fills, the locked-day rule and
     `--slippage flat`, over a range the cache holds (the saved runs
     start on 2022-07-06), against the outside engine run the same way
     over the same dates with its last-close mark on: the same trades,
     and the same final equity to the rupee. A difference is a bug in
     one of them and is found before this ADR closes.

   An earlier start needs a longer `warm`. ADR-041, which a replay needs
   to cross the thin dates of 2019-2020, is in.

## References

- ADR-023 (the harness), ADR-019 (`orders.csv`), ADR-037 (the live run
  decides on the day before, as the replay does), ADR-039 (the companies
  Kite no longer lists), ADR-040 (the charge schedule), ADR-041 (the
  index read a long replay needs)
- `src/stocks_on_the_move/backtest.py` (`ReplayBroker.ltp`, `simulate`,
  `metrics`, `find_summary`, `compare_table`, `SUMMARY_NOTE`),
  `execution.py` (`Executor`, `PlanExecutor`, `_sendable`, `live_value`,
  `book`), `ledger.py` (`record_trade`), `ui/research.py` and
  `ui/templates/research.html` (the console's reading of a result)
- The research kit beside this checkout,
  `../stocks-on-the-move-research/`: `REPORT.md` sections 4 and 12.1 for
  the tables, `research/rs_sim.py` for the engine and its locked-day,
  slippage and last-close rules, `research/validate_vs_harness.py` for
  the comparison with this harness
- The counts in Context: the saved replays under `runs/backtests/` and
  the candle cache, as they stood on 2026-12-25

## Notes

Revised on 2026-12-25, before acceptance, after the draft was read
against the code and the owner's saved replays. What changed:

- **The count of locked-day fills.** The draft gave 9 of 97 buys, which
  is the days with one price in either direction. The rule refuses 4 of
  those buys and 5 of 151 sales.
- **A name with no candle** is quoted at its last close and an order in
  it refused. The draft gave it a value in the daily file only.
- **The weekly files keep the close.** The draft said existing fields
  keep their definitions, and did not say how once the quote is the
  open.
- **A decision reads the run date's open.** The draft said no number a
  decision reads comes from the run date's candle, which the open quote
  contradicts.
- **Slippage is a rate beside the charge**, with the cash test on the
  same amount. The draft carried it in the fill price (Option 5).
- **The summary says how it was made**, and `compare` and the console
  show it. The draft left one fixed note over any mix of results.
- **Weekdays get ordinary result directories.** The draft had
  subdirectories, which neither `compare` nor the console can open.
- **`run --cash`**, and no replay without cash.
- **The plan pins today's output before changing it**, and the
  validation is a before and after on one cache. The draft compared with
  an expected summary the tests do not hold, and with a saved summary,
  which the mark's correction changes for three of the four long ones.
- **The DP charge waits for ADR-040**, and with it the realistic columns
  of Context. The draft did not say so.

What we do not know:

- **How much of a locked day trades.** The rule treats all of it as
  untradable in the direction of the lock.
- **What the owner's orders slip by.** No live fill exists yet: the
  trades ledger is empty.
- **Whether a gap in Kite's history is days without a trade or days
  without data.** The replay treats both alike: the last close for the
  mark, and no fill. NSE's own files (ADR-039) can tell them apart.
- **Whether a live run can meet the zero mark.** `live_value` counts a
  missing price as zero there too. Whether Kite ever gives no last price
  for a name the account holds has not been checked.
- **How much history Kite serves for the momentum indices**,
  `NIFTY200MOMENTM30` and `NIFTY500MOMENTM50`, that `--benchmark` is
  meant for. Both are in its instrument list.

Put to the owner:

1. **Open as the default fill.** The alternative is the close with the
   other changes (Option 3).
2. **Five weekdays as an option, not the default.** It keeps a plain
   `run` as quick as it is today; a strategy ADR that cites the harness
   would be expected to cite the five.
