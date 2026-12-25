# ADR-038: A backtest that fills at the open, refuses locked days and reports daily marks

- **Status**: Implemented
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
conventions changed. All four of those runs were on today's NIFTY 500
list. None was on the whole exchange, which is the first row of the
table. Each figure is the mean of five replays, one per weekday. What
moves them, largest first:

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

The realistic columns carry a fault the engine shares with the live
pipeline (ADR-047): after a sale refused on a locked day, the size
rebalance of the same run could add to the holding it had just tried to
leave. What that did to the ten-year figures was not measured. Over one
year in the harness it happened once and moved the result by Rs 56
(Notes).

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
  order is written to `refusals.csv` (Report), the holding or the cash
  stays, and the next run decides again. `--locked fill` switches the
  rule off.
- **What the rule stands for.** The order went out at the open, met a
  book with nobody on the other side, and did not fill. A live run
  learns that from the empty book or within `FILL_TIMEOUT_SECONDS`, and
  carries on. The replay does the same: after a refused buy it considers
  the next candidate, and after a refused sale it has less cash for the
  buys that follow. A refusal therefore changes the orders after it in
  the same run, as an unfilled order changes a live run's, and none
  before it.
- **What the rule cannot see is the time.** A daily candle does not say
  when a lock held. The rule reads one price all day as locked when the
  order went, and a day that opened locked and traded freely later as a
  fill at the open. Consequences has what each reading costs, and Notes
  the counts.
- **A sale refused this way leaves a holding the run wanted out of.**
  ADR-047 keeps the size rebalance of the same run from adding to it,
  and is implemented before this rule.
- **A decision reads the run date's open**, where the live run reads the
  last price: in the equity behind a size and in the cash test. The
  locked-day rule reads the high and the low as well, and through a
  refusal they reach the orders after it. Two tests hold the replay to
  that. Changing the run date's close or volume changes no decision and
  no fill of that date. Changing only one name's high and low, so that
  its day reads as locked, leaves every order before that name's as it
  was, refuses that one, and changes after it only what the refusal
  frees or withholds.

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
  CAGR, volatility and `max_drawdown` are computed from them.
- **Return and falls are measured from the cash the replay started
  with**, where today they are measured from the first weekly mark. That
  mark is the close of the first run date. It already holds the first
  day's charges and, with fills at the open, the move from the open to
  the close of everything bought that morning, so today's figures leave
  the first day out. `start_equity` becomes the starting cash, and `cagr`
  the growth from it to the last mark over the same dates as today.
  `max_drawdown` and `max_drawdown_daily` take the starting cash as their
  first peak, dated the first run date. `annual_volatility` keeps its
  definition: it is computed from the changes between weekly marks, and
  the first day is not a week. `return_over_volatility` moves with
  `cagr`.
- `refusals.csv`: one row for every order the run formed and the replay
  did not fill, with `date`, `side`, `symbol`, `qty`, the intent's
  `reason`, the `refusal` (`locked`, `no_price`, `no_cash` or another of
  the live reasons), `price` and `prev_close`. The price is the one the
  order was tested at, the run date's quote; for `no_price` it is the
  last close the name is marked at. A buy the pipeline itself passed
  over for cash never became an order and is not in the file: the
  replay keeps none of a run's decision tables.
- `summary.json` gains `max_drawdown_daily`, with a `_peak` and a
  `_trough` date as `max_drawdown` has; `largest_position`, the highest
  share of equity one holding reached at any daily mark, with
  `largest_position_symbol` and `largest_position_date`;
  `cost_per_year`, charges and slippage as a fraction of mean equity;
  and four counts of the rows of `refusals.csv`: `refused_locked_buys`,
  `refused_locked_sells`, `refused_no_price` and `refused_no_cash`. Each
  field holds one plain value, because the console prints a field as it
  finds it. Existing fields keep their names. `start_equity`, `cagr`,
  `return_over_volatility` and `max_drawdown` change their definition as
  above. The rest keep theirs: under the old-conventions flags their
  values change only where a holding had no candle on a run date,
  because the mark does.
- **The summary says how it was made.** `fill`, `locked`, `slippage`,
  `slippage_scale`, `charges`, `weekday` and `measured_from` are fields
  of `summary.json`. `compare` and the console's research page print
  them as rows, and the console shows the note of each run selected,
  where today it shows the first one's. A summary without them was
  written before this ADR and is read as close fills, locked days
  filled, flat slippage, flat charges, and return measured from the
  first mark. `compare` says so in a line of its own when the summaries
  it prints were made differently.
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
- Every order the replay refuses is in a file with its reason, so what a
  fill assumption costs can be counted and not only believed.
- A gap in Kite's history no longer takes a holding out of the account
  for the weeks it lasts.
- The engine outside the repository becomes a cross-check, not the place
  where evidence is made.

### Negative

- Summaries written before this change are not comparable with new ones.
  `--fill close --locked fill --slippage flat` reproduces the old
  conventions. It reproduces an old result's weekly files and trades
  exactly only where no holding lacked a candle on a run date, and never
  the four summary fields that are now measured from the starting cash.
  Three of the owner's four saved 4.5-year replays held FORCEMOT through
  its gap and will differ by the mark. Baselines are run again.
- The locked-day rule is an assumption, and it is wrong in two ways. On
  a one-price day some shares do trade, a daily candle cannot say how
  many, and the rule refuses the whole order: that errs against the
  strategy. On a day that opens locked and trades away from the band
  later, the replay fills at the open an order that may have waited past
  `FILL_TIMEOUT_SECONDS`. Which way that errs is not known: the fill is
  at the day's worst price for the order, and a live run that missed it
  would have moved on or held another week. In the saved replays such a
  day is at most 2 of 149 buys and none of 151 sales on the whole
  exchange, and 7 of 1,081 and 1 of 1,062 on NIFTY 500 (Notes). The
  summary's note says so.
- The slippage table is a guess with no fill of the owner's behind it.
  `orders.csv` (ADR-019) is where the real figure will come from.
- A buy that takes the last of the cash is sized by the pipeline with
  the flat `SLIPPAGE_PCT`, as in a live run, and tested by the executor
  with the table's rate. In a name the table charges more for, it is
  refused whole as `no_cash` where an order a few shares smaller would
  have filled. `refused_no_cash` counts these, together with the new
  buys an open above the previous close made too dear: the pipeline
  sizes a new buy at the previous close and the executor tests it at the
  quote. The one-year measurement in Notes, with close fills and flat
  slippage, had none.
- The table cannot be checked trade for trade against the outside
  engine. That engine applies it only with the broker's schedule, and
  sizes such a buy with the table's rate, so it buys the fewer shares.
  ADR-040 keeps the flat cushion in the sizing, so this stays true after
  it. The table has unit tests, and step 6 cross-checks everything else
  with flat slippage.
- The outside engine is a cross-check only where its conventions are the
  harness's. It fills a missing close forward for up to ten sessions
  before it computes an indicator, where the harness computes from the
  candles a name has, so on a cache with gaps the two can differ with
  neither at fault. It has been matched to the harness on NIFTY 500
  only, and its rebalance lacks ADR-047's guard. Step 6 asks for the
  same trades where every name has complete history, and elsewhere for
  the cause of each difference.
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

ADR-047 is implemented first. The locked-day rule lets a replay refuse a
sale, and without that guard the rebalance of the same run can add to
the holding.

1. **Pin today's output first**, one commit, before anything else
   changes: a replay over a hand-built cache in which every holding has
   a candle on every run date, with its `equity.csv`, `weekly.csv`,
   `trades.csv` and the fields of today's `summary.json` kept as a
   fixture.
2. **Fills, costs and the account**, one commit: the quote by `--fill`
   and the last close for a name with no candle, `ReplayExecutor` with
   the locked-day rule, `refusals.csv` and its counts, the rate on the
   fill and the cash test on it, `--cash`, the flags in `params.json`
   and in `summary.json`. Tests: the open is quoted; a holding with no
   candle is valued at its last close and an order in it refused; a day
   locked up refuses the buy and fills the sell, and the mirror image; a
   holding whose exit is refused on a day locked down, on a rebalance
   date, is not added to; each edge of the slippage table; a buy the
   cash covers before slippage and not after is refused, and no rate is
   booked twice; the run date's close and volume change nothing; one
   name's high and low change that name's order and, after it, only what
   the refusal frees or withholds; every refused order is a row of
   `refusals.csv` and the counts agree with the rows; a replay with no
   cash stops; and `--fill close --locked fill --slippage flat`
   reproduces the pinned files, and the pinned fields of the summary,
   byte for byte.
3. **Daily marks, the starting cash and the new summary fields**, one
   commit, with tests on a hand-built series that includes a holding
   with a missing day, one that the weekly rows are the daily rows of
   the run dates, and one that a fall on the first day is in `cagr` and
   in both falls. The pinned summary is regenerated in this commit. Of
   the fields it had, only `start_equity`, `cagr`,
   `return_over_volatility`, `max_drawdown` and the dates of its peak
   and its trough may differ in the diff.
4. **Weekdays, benchmarks, `compare` and the console**, one commit, with
   tests that a five-weekday result opens in `compare` and in the
   console, and that both show two summaries made differently as such.
5. **Docs**: the backtest section of `ONBOARDING.md`, the paragraph in
   `README.md`, the module docstring.
6. **Validation before Implemented.** Suite green, `uv run ty check`
   clean. Then four comparisons on the owner's warm cache, with
   `RUNS_DIR` pointed at a scratch directory so that nothing of the
   account is read or written, and their results put to the owner:
   - A configuration in which no holding lacked a candle (the saved
     NIFTY 500 one-year run, or the 4.5-year NIFTY 500 run with 12
     positions), on the code before this ADR and on the code after it
     with the old-conventions flags: the weekly files and the trades
     are identical, and so is every old summary field once the four
     measured from the start are recomputed from the first mark by the
     code before this ADR.
   - The same pair for a configuration that held FORCEMOT through its
     gap. The difference is the mark's, in those 15 weeks and in what
     follows from them. It is reported, and not expected to be nothing.
   - **Against the outside engine, where the two can agree.** One
     variant with open fills, the locked-day rule and `--slippage flat`,
     over a range the cache holds (the saved runs start on 2022-07-06),
     on a copy of the cache without the 193 names that lack a session,
     so that every name has complete history. Most of the whole
     exchange's locked days remain: of the 14 orders the rule refused in
     the one-year measurement in Notes, 11 were in such names. The
     engine is brought to the same rules first, outside this repository:
     its last-close mark on, and ADR-047's guard in its rebalance. The
     same trades, and the same final equity to the rupee. A difference
     here is a bug in one of them or a convention this ADR has not
     named, and it is found and written down before the ADR closes.
   - **The same variant on the whole cache.** The two are expected to
     differ where a name has a gap. Each difference is traced to its
     first differing trade and given a cause in this ADR's
     Implementation Status. One without a cause blocks the ADR.

   An earlier start needs a longer `warm`. ADR-041, which a replay needs
   to cross the thin dates of 2019-2020, is in.

## References

- ADR-023 (the harness), ADR-019 (`orders.csv`), ADR-037 (the live run
  decides on the day before, as the replay does), ADR-039 (the companies
  Kite no longer lists), ADR-040 (the charge schedule), ADR-041 (the
  index read a long replay needs), ADR-047 (no size increase in a
  holding the run tried to exit, a prerequisite of the locked-day rule)
- `src/stocks_on_the_move/backtest.py` (`ReplayBroker.ltp`, `simulate`,
  `metrics`, `find_summary`, `compare_table`, `SUMMARY_NOTE`),
  `execution.py` (`Executor`, `PlanExecutor`, `_sendable`, `live_value`,
  `book`), `ledger.py` (`record_trade`), `ui/research.py` and
  `ui/templates/research.html` (the console's reading of a result)
- The research kit beside this checkout,
  `../stocks-on-the-move-research/`: `REPORT.md` sections 4 and 12.1 for
  the tables, `research/rs_sim.py` for the engine and its locked-day,
  slippage and last-close rules, `research/rs_data.py`
  (`compute_indicators`) for its forward fill of a missing close,
  `research/validate_vs_harness.py` for the comparison with this harness
- The counts in Context and in Notes: the saved replays under
  `runs/backtests/` and the candle cache, as they stood on 2026-12-25

## Implementation Status

Accepted by the owner on 2026-12-25, as revised twice that day. ADR-047,
which the plan puts first, was built and pushed that day.

What was built, step by step:

1. **The pin** (2026-12-25). `tests/fixtures/backtest/` holds the three
   tables and the summary's numbers of a replay over the golden cache:
   12 Wednesdays from 2026-07-08 to 2026-09-23 and 31 trades of every
   kind, written by the harness before anything else changed. The test
   that compares them first checks that every holding has a candle on
   every run date. `--update-golden` rewrites them. The summary's note
   is not pinned: it is prose, and step 4 rewrites it.
2. **Fills, costs and the account** (2026-12-25).
   - `ReplayBroker` quotes the run date's open, or its close under
     `--fill close`, and the last close before it for a name with no
     candle that day. The weekly mark no longer comes from the quote: it
     is the close, or that last close.
   - `ReplayExecutor` runs the live checks, then refuses a name with no
     candle as `no_price`, an order on a locked day as `locked`, and a
     buy the cash does not cover as `no_cash`. It fills the rest in full
     at the quote and names the slippage rate on the fill.
   - **The live path changed in two places.** A fill may carry a
     `slippage_pct`, and the booking takes it in place of `SLIPPAGE_PCT`
     when it is there. No live or paper fill carries one, and a test
     books one of each both ways. The function behind the live checks
     lost the underscore of its name so that the replay can call it.
   - `refusals.csv` and its four counts; `--fill`, `--locked`,
     `--slippage`, `--slippage-scale` and `--cash`; `cash` and the
     conventions in `params.json`; and in `summary.json` `fill`,
     `locked`, `slippage`, `slippage_scale`, `charges`, `weekday` and
     `measured_from`, which reads `first_mark` until step 3 changes what
     the return is measured from. The summary's note is written from the
     flags as of this step.
   - A replay with no cash stops with a message before it creates its
     directory. The owner's `.env` has `STARTING_CASH=0`, so a replay
     there now needs `--cash`.

   Four points the text left open, and how the build settled them:
   - **The replay's cash test replaces the live one**, which counts the
     flat `SLIPPAGE_PCT`. Under the default flags no tier is below that
     setting, so the replay's test is the stricter of the two. Where a
     tier is below it, under `--slippage-scale` less than 1 or a higher
     setting, a buy the booking covers is filled.
   - `--slippage flat` with a `--slippage-scale` other than 1 is refused
     with a message: the scale multiplies the table and would do
     nothing.
   - A one-price day at exactly the previous close fills both sides.
   - An order below `MIN_SHARES` keeps that reason when the name also
     has no candle, as in a live run.

   Tests, in `tests/test_backtest.py` and `tests/test_fills.py`: every
   one the plan names. The one for ADR-047 fails when the guard is taken
   out of the pipeline: the rebalance then buys the holding whose exit
   was refused. Checked on 2026-12-25: 530 tests pass, the old-convention
   flags reproduce the pinned files and the pinned fields of the summary
   byte for byte, and `ruff` and `uv run ty check` are clean.
3. **Daily marks, the starting cash and the new summary fields**
   (2026-12-25).
   - `equity_daily.csv` holds the account at every session's close from
     the first run date to the last. The sessions are the regime index's
     trading days. A weekly row is now built from the daily mark of its
     run date, so the two cannot differ.
   - `start_equity`, `cagr`, `return_over_volatility` and `max_drawdown`
     start from the starting cash, and `measured_from` reads
     `starting_cash`. `metrics` still measures from the first mark when
     it is given no starting cash, so the old figure stays reachable.
   - New in `summary.json`: `max_drawdown_daily` with its two dates,
     `largest_position` with its symbol and date, and `cost_per_year`.

   Three points the text left open, and how the build settled them:
   - **One run date has no annual return.** There is no time to
     annualise over, so `cagr` stays 0 as it was, and the day's fall is
     in both `max_drawdown` fields.
   - `cost_per_year` divides by the mean of the weekly marks, as
     `turnover_per_year` does.
   - A replay that never held anything reports a `largest_position` of
     0 with no symbol and no date.

   The pin was regenerated. Of the fields it had, three moved:
   `start_equity` from 499,405.99 to 500,000.00, `cagr` from 0.450945
   to 0.442792 and `return_over_volatility` from 15.0707 to 14.7983.
   `max_drawdown` did not: the first day's fall, 0.12%, is smaller than
   the deepest one. The three tables are byte for byte what they were.
   `equity_daily.csv` and the summary's new fields joined the pin.

   Tests: daily marks on a hand-built week in which one holding has no
   candle on the third day; the weekly rows are the daily rows of the
   run dates, one row a session; a fall on the first day is in `cagr`
   and in both falls and leaves the volatility alone; one run date; the
   largest position and the cost. Checked on 2026-12-25: 535 tests
   pass, and `ruff` and `uv run ty check` are clean.
4. **Weekdays, benchmarks, `compare` and the console** (2026-12-25).
   - `run --weekdays 0,1,2,3,4` builds every replay before it writes
     one, then writes each under the label with `-mon` to `-fri` added
     and a combined `summary.json` under the plain label. The cache is
     loaded once for all of them.
   - `warm --index NAME` and `run --benchmark NAME`. A benchmark is held
     from the first run date's quote, its open or its close as the
     replay fills, and marked at each session's close. Its three fields
     are `benchmark_<name>_cagr`, `_annual_volatility` and
     `_max_drawdown_daily`, the name in lower case with underscores.
   - `compare` prints how each summary was made as rows, then the
     numbers, with a dash where a summary has no such field, and one
     line first when the summaries were not made the same way. The
     console's research page does the same, and shows each distinct
     note with the labels it belongs to.

   Five points the text left open, and how the build settled them:
   - **The combined summary has no plain `cagr`.** It has `cagr_mean`,
     `cagr_worst` and `cagr_best`, each extreme with its weekday, so a
     mean is never read as one replay's return. Its `weekday` is the
     list, `mon,tue,wed,thu,fri`.
   - **The combined directory holds its summary and nothing else.** It
     is named from the earliest first date to the latest last date of
     the replays. A plain replay's tables left under that name are
     removed when the combined summary is written.
   - **Another weekday is not another convention.** The line about
     summaries made differently leaves the weekday out; its row shows
     it.
   - A benchmark the cache cannot price on the first run date stops the
     run before anything is written.
   - **The console keeps its own copy of what an older summary is read
     as**, because ADR-031 does not let it import the backtest. A test
     holds the two copies equal.

   Tests: the plan's two, and beside them the benchmark's arithmetic on
   a hand-built week, `warm --index`, and a combined summary written
   over a plain replay's files. Checked on 2026-12-25: 545 tests pass,
   and `ruff` and `uv run ty check` are clean.
5. **Docs** (2026-12-25). The backtest section of `ONBOARDING.md` is
   rewritten: the three refusals, the costs, the files, the options of
   `run`, and what the numbers cannot say. Its table of files gained the
   replay's directory, and its paragraphs on the tests the pin.
   `README.md` names this ADR beside the module. The module's docstring
   was rewritten with steps 2 and 4.
6. **Validation**, done on 2026-12-25. The first two comparisons were
   made on the owner's cache with `RUNS_DIR` in a
   scratch directory: the code of `8b3fdda`, the last before a fill
   changed, against the code of step 5 under
   `--fill close --locked fill --slippage flat`.

   | NIFTY 500 configuration | Run dates | The three tables | End equity |
   | --- | --- | --- | --- |
   | One year, 25 positions | 53 | identical | Rs 1,05,947.40 in both |
   | 4.5 years, 12 positions | 233 | identical | Rs 2,04,087.34 in both |
   | 4.5 years, 25 positions | 233 | differ from 2023-11-01 | Rs 2,12,718.00 and Rs 2,13,746.23 |

   - **The two without a gap are the same byte for byte**: `equity.csv`,
     `weekly.csv` and `trades.csv`. They also equal the copies saved
     under `runs/backtests/` on 2026-12-23. In the one-year run
     `start_equity`, `cagr` and `return_over_volatility` moved, because
     the first mark was Rs 99,841.41 against Rs 1,00,000 of cash: `cagr`
     goes from 6.13% to 5.96%. Recomputed from the first mark, all are
     the old figures. In the 12-position run no old field moved: nothing
     was bought on the first date, so its first mark is its cash.
   - **The third held FORCEMOT through its gap**, as the plan expected.
     One share, bought on 2023-10-25, had no candle on the 15 run dates
     from 2023-11-01 to 2024-02-07. Its exit was refused as `no_price`
     on each of them, before and after. The code before counted the
     share as nothing; the code after marks it at its last close,
     Rs 3,352.35. Equity is higher by that much from 2023-11-01, and the
     first trade to differ is of that date: 93 NMDC bought where 90
     were. After the sale on 2024-02-14 the difference is Rs 551, and at
     the end Rs 1,028, or 0.5%. 1,936 trades are in both replays, 207
     only before and 210 only after.
   - **The new fields, on those three runs.** The deepest fall on daily
     marks is 7.3%, 13.0% and 10.4%, against 6.1%, 12.1% and 9.6% on
     weekly ones. The largest holding reached 8.1%, 11.5% and 7.8% of
     equity, the second over a `MAX_WEIGHT` of 10%.

**The two comparisons against the outside engine**, run on 2026-12-25
on the code of `b8c693d`. One variant: `--fill open --locked refuse
--slippage flat --cash 100000`, every NSE equity, 25 positions,
`RISK_FACTOR` 0.001, Wednesdays from 2022-07-06 to 2026-12-16, 233 run
dates. The engine was brought to the same rules first, outside this
repository, behind flags that are off by default: the replay's
locked-day test, ADR-047's guard with the two tests the rebalance makes
before it, cash rebuilt from the ledger, and its last-close mark. With
the flags off it still reproduces the four saved NIFTY 500 replays.

**What the cache holds.** The index starts on 2021-09-14. Of the 2,659
equity files, two more than Context counted, 484 start before
2024-12-23, 1,562 on that day and 613 after it. So the whole cache
ranks 424 to 483 names until 2025-06-25, and 2,007 to 2,355 on the 77
run dates from 2025-07-02: a third of the range is the whole exchange.
193 files still lack a session. The copy without them holds 2,466.

| | Package | Engine | Agree |
| --- | --- | --- | --- |
| No-gap copy: trades | 2,247 | 2,247 | the same, in order |
| No-gap copy: orders refused | 29 | 29 | the same, in order |
| No-gap copy: final equity | Rs 175,625.49 | Rs 175,625.49 | yes |
| Whole cache: trades | 2,248 | 2,248 | the same, in order |
| Whole cache: orders refused | 51 | 51 | the same, in order |
| Whole cache: final equity | Rs 159,517.84 | Rs 159,517.84 | yes |

**On the copy without the 193 names the two agree.** The same trades
with the same quantities and prices, the same 29 refusals, and cash,
equity, positions and the count of ranked names equal on each of the
233 run dates, the money to the sixth decimal. All 29 refusals are
locked days, 20 buys and 9 sales in 18 names, and all fall after
2025-07-02. A control replay with `--fill close --locked fill` on the
same copy agrees too: 2,296 trades, Rs 192,629.43.

**Each rule was switched off in the engine once**, to see that the
agreement depends on it. Without the locked-day test the engine parts
at trade 1,670, on 2025-07-23, where it buys 58 KHAICHEM at 110.55 on a
day locked up. Without ADR-047's guard it parts at trade 1,746, on
2025-08-28, where its rebalance adds 12 UNITEDPOLY after the exit was
refused. Without the last-close mark nothing changes on the copy: no
holding there lacked a candle on a run date.

**On the whole cache the two agree once the engine computes its
indicators as the package does**, over the candles a name has. The 51
refusals are 36 locked days in 20 names and 15 sales of FORCEMOT with
no candle. Without the last-close mark the engine parts at trade 769,
on 2023-11-01, where it buys 90 NMDC and the package 92.

**The engine as the research used it differs in 8 trades of 2,248**,
and ends Rs 114.00 higher, at Rs 159,631.84. It fills a missing close
forward for up to ten sessions, and a filled session has no range, so
ATR(20) comes out lower and a target one share off. Started on each run
date from the package's own account, it orders differently on three:

- **2026-01-14, the first differing trade (number 2,012).** The package
  sells 1 PARIN at 582.20 in the rebalance and the engine does not.
  PARIN has no candle on six of the sixty sessions before. ATR is 31.10
  over its own candles and 26.33 forward-filled.
- **2026-01-28.** The same: the package sells 1 PARIN at 659.00.
- **2026-02-11.** The package sells 1 ARHAM at 131.00 and the engine
  buys 1. ARHAM has no candle on 2026-02-04. ATR is 6.95 and 6.42.

The other five follow from these. On 2025-11-26 the package ranks 2,065
names and the engine 2,064: EUROTEXIND-BE last traded on 2025-11-10,
beyond the ten sessions, and still has 127 candles in the window. No
trade came of it. No difference is left without a cause.

**One convention this ADR had not named.** A run starts from cash
rebuilt from the trades ledger, where each amount is rounded to the
paisa. Many amounts end on half a paisa. An engine that keeps the
unrounded cash makes the same trades and ends Rs 0.12 apart.

**What these comparisons do not show.** No buy was refused for cash in
either replay, so the cash test at the open was not exercised. The
no-candle refusal and the last-close mark rest on one name, FORCEMOT.
The whole exchange is ranked on 77 of the 233 run dates. Only flat
slippage was compared, only Wednesdays, and only the weekly marks: the
engine has no daily ones. Reasons were compared by the rule's name. No
fault was found in the harness.

**Implemented on 2026-12-25.** The four comparisons of step 6 are made:
545 tests pass, and `ruff` and `uv run ty check` are clean. The engine's
changes, its copy from before them and the output quoted above are in
the research kit beside this checkout, under `out/adr-038-step6/`.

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

Revised again on 2026-12-25, still before acceptance, after an outside
review of that revision. Each of its five findings was checked against
the code and holds. What changed:

- **What the locked-day rule assumes is written down**, with both ways
  it can be wrong and their counts. The revision said the rule decides
  whether an order fills and not what to order. That was false: a
  refusal changes the orders after it in the same run.
- **ADR-047 is a prerequisite.** A refused exit could be followed, in
  the same run, by a rebalance buy of the same holding. The reviewer
  showed it and a second reproduction confirmed it. The fault is the
  live pipeline's, so the fix has an ADR of its own.
- **Return and falls are measured from the starting cash.** The
  revision kept the first weekly mark, which leaves the first day out.
- **`refusals.csv` and four counts in the summary.** The revision
  recorded fills only, so a refused order left no trace.
- **The engine cross-check asks for the same trades only where every
  name has complete history**, and for a cause for each difference
  elsewhere. The revision asked for the same trades on the whole cache,
  where the engine's forward fill of a missing close makes them differ.
- **Context says what the engine was matched on**, NIFTY 500 only, and
  that its realistic columns carry the fault of ADR-047.

The locked-day rule's timing, counted on the run-date candles of the
fills of two saved replays. Those replays filled at the close, so the
table counts days of each shape and not fills this ADR would make:

| | Every NSE equity, one year | NIFTY 500, 2022-2026 |
| --- | --- | --- |
| Buys | 149 | 1,081 |
| ... one price all day, above the previous close | 4 | 0 |
| ... opened at the day's high above the previous close, lower later | 8 | 52 |
| ... of those, opened at a band | 2 | 7 |
| Sales | 151 | 1,062 |
| ... one price all day, below the previous close | 5 | 0 |
| ... opened at the day's low below the previous close, higher later | 6 | 17 |
| ... of those, opened at a band | 0 | 1 |

The rule refuses the second and the sixth row. "At a band" is an open
within 0.06 of a percentage point, plus one tick of Rs 0.05, of 2, 5, 10
or 20% from the previous close. A name's band on a past date is not in
the candles, so the fourth and the eighth row are an upper limit on the
opening locks the rule lets through.

The rule in the harness as it stands, measured in a scratch copy of the
process with nothing in the repository changed: one year of every NSE
equity, 2025-12-17 to 2026-12-16, with close fills. Without the rule the
process reproduced the saved replay's 300 trades exactly.

| | Trades | Final equity |
| --- | --- | --- |
| The harness as it is | 300 | Rs 97,266 |
| With the locked-day rule | 296 | Rs 95,810 |
| With the rule and ADR-047's guard | 295 | Rs 95,866 |

The rule refused 14 orders: 6 new buys, 6 exits and 2 rebalance sales.
One refused exit was followed by a rebalance buy of the same holding,
which the guard stops. Context counts fewer, 4 buys and 5 sales, because
it counts the trades the saved replay made. A replay with the rule
refuses more: a refused order is decided again at the next run, and
four names were refused on two run dates.

What we do not know:

- **How much of a locked day trades.** The rule treats all of it as
  untradable in the direction of the lock.
- **What the engine's top-up of a refused exit did to the realistic
  columns of Context.** Over one year in the harness it was one trade
  and Rs 56. The ten-year replays were not run again.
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

The questions put to the owner, and how acceptance left them:

1. **Open as the default fill.** The alternative is the close with the
   other changes (Option 3). The owner runs on the morning of the run
   date, before or at the open, and accepted the open.
2. **Five weekdays as an option, not the default.** It keeps a plain
   `run` as quick as it is today; a strategy ADR that cites the harness
   would be expected to cite the five. Accepted as an option.
3. **No stricter locked-day mode.** A third value of `--locked` could
   also refuse an order whose day opened at a band against it. The
   Decision leaves it out: the counts above are small, and without the
   bands of the day the test would also refuse an ordinary gap that
   happens to be 5%. Accepted without it.
