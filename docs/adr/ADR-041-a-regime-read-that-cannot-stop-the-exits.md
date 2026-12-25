# ADR-041: A regime read that survives holidays and refuses stale or incomplete data

- **Status**: Implemented
- **Date**: 2026-12-24
- **Last Updated**: 2026-12-25
- **Author**: Aditya Zagade

## Context

Step 5 reads the regime: the index's last close against its 200-day
average. `Regime`'s own docstring says what it is for: "`bull` gates new
buys, never sells". It is also the first candle read of a run, and a read
that fails there ends the run. On too few candles `regime()` raises,
nothing in `run()` catches it, and `main()` records `failed:ValueError`.
Steps 6 to 12 never happen: no exit is evaluated, no trailing stop, no
withdrawal covered.

That stop comes when it should not, and does not come when it should.

**It comes for a count of holidays.** `index_snapshot` asks the candle
store for `regime_ma_period` candles, 200. `candles.window` turns that
into a calendar window of 300 days ending the day before the run
(ADR-037), and `regime()` refuses fewer than 200 candles. Three hundred
calendar days hold a little over 200 sessions, and sometimes fewer.
Counted on NIFTY 50's daily candles, for a run on each of the 4,701
sessions from January 2008 to 23 December 2026:

| | Sessions on which the window held fewer than 200 candles |
| --- | --- |
| All | 243 |
| By year | 2008: 4, 2009: 116, 2010: 2, 2014: 38, 2015: 65, 2019: 8, 2020: 10 |
| Wednesdays only | 50 of 944 |
| The most recent | 8 June 2020 |
| Fewest candles since 2022 | 201 |
| Candles on each of the last five sessions | 203 |

The margin today is three candles, and since 2022 it has been as thin as
one. A year with a few more holidays than 2026 has the run failing for as
long as the window stays thin: in 2009 that was 116 sessions, about five
months of them. In those weeks the account has no exit rule at all.

**It is worth having when the candles cannot be trusted.** Every
snapshot is read from the same endpoint, and what the exits do with a bad
read is sell. A holding whose own candle read fails is sold as
`unranked:error:...`, and one whose frame is short as
`unranked:history`, as any holding without a score is (ADR-033). The
guard is an empty ranking, and one name that can still be ranked lifts
it: a holding with 100 candles beside a single rankable name comes out of
`decide_exits` as `exit:unranked:history`. A run that ends at the index,
before any name's candles are read, is what stands in front of that.

**It comes for an error, and for a stale file only by accident.**

- When the store refreshes a cached file and Kite answers with no rows,
  the store takes it as "no new data": it serves the cached candles and
  puts the token on the day's checklist (ADR-037), so a second run that
  day does not ask again. The refresh asks from 30 days before the last
  cached candle. A healthy answer therefore always has rows, and an empty
  one is never "no new data".
- Today the thin margin catches that for the index. The owner's cache
  ends on 22 December. An empty answer on a run of 30 December leaves 199
  candles in the 300-day window, and the run ends. Under a 390-day window
  the same read returns 260 candles and a regime from a close eight days
  old, and the run goes on. With a cache 61 days old the counts are 165
  and 225.
- The count is of rows, not of closes. The average skips a missing
  value: 200 rows with one close missing give the mean of 199 and no
  error. A missing last close makes "last above average" false, which
  reads as a bear regime.

So a wider window alone trades one fault for another. The checks the
index read has been making by accident have to be made on purpose.

## Decision

The index read asks for enough candles that the calendar cannot leave it
short, and it is believed only when it passes four checks. A read that
fails one ends the run where a failed read ends it today, before anything
is decided. No path that trades is added or changed.

1. **Ask for more index candles.** `index_snapshot` asks for
   `regime_ma_period + 60`, a new property `regime_history_days` on
   `StrategyParams`. The calendar window becomes 390 days; since 2008 it
   has never held fewer than 255 sessions. Only the index's request
   changes. `window()` is shared by every stock frame and is left alone.
2. **The regime's numbers do not move.** `ma200` is the mean of the last
   200 closes and `last` is the last close, whatever the length of the
   frame. A test holds a frame of 203 candles and one of 260 to the same
   `Regime`.
3. **The read is checked four ways.**
   - **Answered.** The index is read with a new keyword on
     `CandleSource.get`, `must_answer`. With it, an empty answer to the
     refresh of a cached file is a failed read: the store raises, serves
     nothing from the cache, and leaves the token off the day's
     checklist, so the next run that day asks Kite again. A token already
     on today's checklist was answered today and is served from its file,
     as now. The replay's source takes the keyword and ignores it: a
     replay asks nobody. Stock reads do not pass it (Notes).
   - **Enough.** At least 200 candles, as today.
   - **Complete.** Each of the last 200 closes is a finite number. The
     check is made in `regime()`, on the snapshot's closes, and not in
     `_sma`, which the stocks' averages share.
   - **Recent.** The last candle is dated no more than 7 days before the
     run's date (ADR-018). Since 2008 the longest gap between two
     sessions is 6 days. This is the backstop for what the first check
     cannot see: a replay over a cache with a hole in it, and an answer
     that came with rows but without the latest.
4. **A read that fails a check ends the run** at step 5, as
   `failed:RegimeReadError` with exit status 1. The ERROR line names the
   check and gives the count of candles, the date of the last and the
   count of missing closes. `RegimeReadError` is a `ValueError`. A fetch
   that raises ends the run under the broker's own error, as today.
5. **The run records what it read.** In `run.json`, `regime` gains
   `rows` and `last_candle` beside `index_close`, `ma200` and `bull`.
   There is no new state. A run either has a regime or ended before
   deciding, so the console's run page, the backtest's weekly table and
   the research ribbon need no change.

## Consequences

### Positive

- The run no longer fails for a count of holidays. The window that
  failed on 243 sessions since 2008 fails on none.
- The stop at the index becomes a check made on purpose. An empty
  answer, a stale file, a missing close and a hole in a replay's cache
  each end the run before it ranks or sells anything. Today only an
  error does, and a stale file does by the accident of three candles.
- After an empty answer the next run of the day asks Kite again. Today
  the checklist serves the same stale file until `REFRESH_CANDLES=1`.
- A replay that reaches back before 2021 can cross the thin dates. Today
  it would stop on the first: the harness reads the index through the
  same function and the same window, and catches nothing. The owner's
  cache starts in September 2021, after the last of them.
- Nothing downstream has a new state to show.

### Negative

- A failed index read still stops the exits, as today. This ADR removes
  the cause that is not a fault and keeps the stop for the causes that
  are. In an outage that lasts, the owner acts by hand.
- The recency check sees staleness only beyond 7 days. Inside that, the
  answered check catches an empty answer and nothing else. An answer
  that has rows but lacks the latest sessions passes both, and so does a
  replay over a cache with a hole of a week or less.
- Seven days is one more than the longest gap since 2008. After a longer
  closure the first run ends as stale; a run the next day, with one new
  candle, passes.
- One more keyword on `CandleSource.get`, carried by the store, the
  replay's source and the tests' double.
- A short frame's status changes from `failed:ValueError` to
  `failed:RegimeReadError`. Nothing in the repository matches on the old
  text.
- With `INDEX_SYMBOL` set to an index younger than 200 sessions, every
  run fails, as today.
- The stock reads keep both faults (Notes).

### Neutral

- The golden files do not move. The fixtures give the index 254 and 259
  candles before the two run dates, the last of them the day before, and
  the numbers read from it are the same.
- The unit tests that build an index for a run give it 260 candles
  ending the day before the run, and none runs on a later clock. The
  replay tests read the golden fixtures, whose index has no gap longer
  than 3 days.
- The owner's saved backtests are unaffected: their ranges start in
  2022, and the index file in the cache has no gap longer than 5 days.
- A cache whose index file is younger than 390 days serves what it has,
  which is never less than the 300-day window served. The owner's file
  starts on 2021-09-14.
- One request's worth of data more on a cache with no index file: 390
  days in place of 300, in the same single request.

## Alternatives Considered

### Option 1: Status quo

**Pros:**

- A failed regime read is impossible to miss.

**Cons:**

- It is impossible to miss because the run did nothing, including the
  exits, and the margin against that is three candles.
- The stop a stale file gets today is an accident of the same margin.

### Option 2: Widen the window and add no checks

Points 1 and 2 alone.

**Pros:**

- Removes the cause that has been measured, with the smallest change.

**Cons:**

- The wider window passes what the thin one stops. A week-old index file
  with an empty answer is 199 candles under the 300-day window and 260
  under the 390-day one. The run would go on with a regime eight days
  old and, in an outage that reaches every name, with every stock frame
  as stale.

### Option 3: Carry a short frame on as a run that only sells

The first draft of this ADR. A frame that came back with candles, but
fewer than 200, would stop the buys and nothing else, and `run.json`
would record the regime as not known.

**Pros:**

- The regime gates buys and never sells, to the letter: a short frame
  could not stop an exit.

**Cons:**

- With 260 candles asked for, no calendar since 2008 leaves the frame
  short. A short frame then means a fault in the data, and on a fault in
  the data the exits are what goes wrong: the holding with 100 candles
  in Context is sold.
- It needs a rule for which exits may go out on doubtful data, and a
  third state carried wherever a regime is shown. The run page prints
  BULL or BEAR, and the backtest's weekly table and the research ribbon
  read `bull` alone; each would call an unknown regime a bear.

### Option 4: Go on as bear after any failure, a failed fetch included

**Pros:**

- Nothing about the index can stop an exit.

**Cons:**

- It removes the check that stops a run while the candle endpoint is
  failing. In an outage that reaches some names and not others, the
  holdings whose candles did not load would be sold as
  `unranked:error:...`, where today nothing is sold.

### Option 5: The recency check without the answered check

**Pros:**

- No change to the candle store.

**Cons:**

- It sees nothing inside 7 days. After any run between two Wednesdays an
  empty answer passes, with every stock frame stale by the same days.
- The empty answer puts the token on the day's checklist, so a run that
  was stopped stays stopped that day unless `REFRESH_CANDLES=1`.

### Option 6: Refuse an empty answer for every token

**Pros:**

- One rule, and it closes the same fault for the stocks.

**Cons:**

- A stock read that raises becomes a failed snapshot, and a holding with
  a failed snapshot is sold (ADR-033). The rule would turn a stale frame
  into a sale. It wants a decision on the exits first (Notes).

### Option 7: Give `window()` a larger pad for every frame

**Pros:**

- One change covers the index and the stocks.

**Cons:**

- Every stock frame grows, and with it the count of names that have
  "enough history" on a thin date. That is a change to the ranking, with
  golden files to move, for a problem the stocks have not had (Notes).

### Option 8: Average the candles that came

Use the mean of 195 closes when 195 came.

**Cons:**

- A different average from the one the rule names, used silently, on
  exactly the dates nobody is watching. It is what a missing close does
  today.

## Implementation Plan

1. **The request and the checks**, one commit: `regime_history_days`;
   `index_snapshot` (the request, `must_answer`, the recency check);
   `regime()` (enough and complete, `RegimeReadError`); the keyword on
   `CandleSource`, `CandleStore` and `ReplayCandles`; `rows` and
   `last_candle` in the record. Tests:
   - the request asks for 260, and frames of 203 and 260 candles give
     the same `Regime`;
   - 199 candles, a missing close among the last 200, and a missing last
     close each raise;
   - **an empty refresh with an existing cache**: with an index file a
     week old, and again with one checked the day before, the run ends
     `failed:RegimeReadError`, writes no ranking and no trade, the token
     is not on the checklist, and a second read asks the broker again;
   - the same empty refresh for a stock token still serves its cache;
   - a last candle 8 days before the run date fails, and one 7 days
     before passes;
   - a run whose index fetch raises ends as today;
   - a replay over a hand-built index with a thin stretch, fewer than
     200 candles in 300 days and 200 or more in 390, crosses it.
2. **Docs**: `ONBOARDING.md` section 3, step 5, and the store's
   docstring.
3. **Validation before Implemented.** Suite green, golden files
   untouched, `uv run ty check` clean. A `PLAN_ONLY=1` run by the owner
   whose `run.json` shows the same `index_close` and `ma200` as a plan
   of the same date before the change, `rows` of 255 or more, and
   `last_candle` on the last session before the run. A second plan that
   day makes no index request and records the same.

## References

- ADR-018 (the run's date), ADR-021 (the snapshot and the pure rules),
  ADR-023 (the replay), ADR-024 (the 200-day simple average), ADR-033 (a
  holding with no score exits as `unranked:<cause>`), ADR-037 (the
  window ends the day before the run; the checklist)
- `src/stocks_on_the_move/pipeline.py` (`index_snapshot`,
  `gather_snapshots`, `decide_exits`, `prune_portfolio`, step 5 of
  `run`), `candles.py` (`window`, `CandleSource`, `CandleStore.get`),
  `rules.py` (`regime`), `indicators.py` (`_sma`, `Snapshot`),
  `params.py`, `momentum.py` (`main`), `backtest.py` (`simulate`,
  `ReplayCandles.get`)
- For Option 3: `ui/templates/run.html`, `ui/research.py`
  (`regime_ribbon`), `backtest.py` (the weekly row)
- The counts: NIFTY 50 daily candles from Kite, 2005 to 2026, in the
  research kit beside this checkout
  (`../stocks-on-the-move-research/hist/256265.csv`), with the window as
  `candles.window` computes it for a run on each session; the owner's
  candle cache for the stale-file counts

## Implementation Status

Accepted by the owner on 2026-12-25, as revised that day after the
review. Built that day, and Implemented that day on the owner's plan
run, which is recorded at the end of this section.

What was built:

- `params.py`: `regime_history_days`, the average's period and 60 more.
- `candles.py`: `must_answer` on `CandleSource.get` and on
  `CandleStore.get`; `NoAnswerError`, raised where the store would have
  served a cached file on an empty answer, with the token left off the
  checklist; `last_day`.
- `rules.py`: `RegimeReadError`, which carries the name of the check;
  `missing_closes`; `regime()` refuses a frame shorter than the period,
  or one with a close among the last 200 that is not a finite number.
- `pipeline.py`: `index_snapshot` asks for `regime_history_days` with
  `must_answer` and returns the date of the last candle beside the
  snapshot. `index_regime` is step 5: the four checks, the ERROR line,
  and what `run.json` records.
- `backtest.py`: `ReplayCandles.get` takes the keyword and ignores it.
- Tests, 24 of them: seven in `tests/test_rules.py`, four in
  `tests/test_candles.py`, eleven in `tests/test_pipeline.py`, one in
  `tests/test_backtest.py` (the replay over a thin stretch) and one in
  `tests/test_egress.py` (the real pipeline under `main()`, ending
  `failed:RegimeReadError` with exit status 1). The golden files did not
  move.
- `ONBOARDING.md`: step 5, a paragraph in section 4, and the stock
  reads' fault in section 7, which had said nothing was open.

Where the code is more exact than the Decision's text:

- **The recency check is made in `index_regime`, after `regime()`**, and
  not in `index_snapshot` as the plan had it. The checks then run in the
  Decision's order, and one function writes the ERROR line.
- **The run's date is the context's clock**, the date the resize
  schedule and the ledgers already use. In a replay it is the replay
  date.
- **The ERROR line for an unanswered read gives the cache's numbers.**
  Nothing was read, so the line carries the count of candles the cached
  file holds in the window and the date of its last, from the store. The
  count of missing closes is given for the other three checks.
- **An empty answer with no cached file is not the store's to refuse.**
  There is nothing stale to serve. The frame comes back empty and fails
  the check for enough candles.
- **Only the closes the average is taken over are checked.** A close
  missing before the last 200 does not refuse the read.

Checked against real history before the owner's run, with the functions
as built:

- NIFTY 50 since 2008, 4,701 sessions, read as a run on each would read
  it: the old request falls short on 243 and the new one on none; no
  close is missing and no read is stale; the fewest candles read is 255;
  and the regime is the same on every date the old read worked.
- The owner's index cache, 1,109 dates a replay can run on: none
  refused, the regime unchanged on each.
- A copy of that cache with a stub broker: an empty answer one, eight
  and 61 days after its last candle is refused each time, the token is
  on no checklist, and the next read asks again. With an answer, a run
  on 23 December reads 265 candles through the 22nd and gives the close
  and the average the old request gave from 203.

The owner's plan run of 2026-12-25, `runs/2026-12-25/124418-plan`, ran
the code as built (`310e602`) with `PLAN_ONLY=1` and completed. Against
step 3 of the plan:

| Check | Result |
| --- | --- |
| `rows` of 255 or more | 265 |
| `last_candle` on the last session before the run | 2026-12-24; the 25th was a market holiday |
| `index_close` and `ma200` as before the change | 25280.40 and 24019.26, the same; checked offline |
| A second plan asks nothing of the index and records the same | No request, the same record; checked offline |

The last two were not checked the way the plan asked, and the owner took
the offline check in their place:

- **There is no plan of that date on the code before the change.** Step
  5 of that code (`08f4770`) was run on a copy of the cache as the plan
  left it, with a stub broker that answers nothing. It read 203 candles
  and gave the close and the average the plan recorded, to the last
  digit.
- **The owner ran one plan that day.** Step 5 as built, run on the same
  copy, made no request of the broker and gave the same five values.

## Notes

- **The stock frame has the same shape and more room.** `window(127, …)`
  is 202 calendar days. Since 2008 it has never held fewer than 129
  sessions against the 127 a name needs, and never fewer than 135 since
  2022. It is not changed here. Were it ever short, every name would
  read `history`, the ranking would be empty, and `prune_portfolio`'s
  guard would skip the exits for that week.
- **The stock reads keep two faults this ADR names and leaves.** An
  empty answer to a stock's refresh serves its cached candles, stale by
  as long as the file is old. And a holding whose frame is short or
  whose read failed is sold whenever one name can be ranked (ADR-033).
  The index read, checked first, ends a run when the fault reaches the
  index. It does not see a fault that reaches only some stocks. What an
  exit should do with a holding whose read cannot be trusted is a
  decision on the exits, and wants an ADR of its own.
- **Revised on 2026-12-25 after a review of the first draft.** That
  draft carried a short frame on as a run that only sells (Option 3),
  and said a failing endpoint stops the run at the index, which is true
  of an error and not of an empty answer. The review reproduced the
  stale file, the sale of a holding with a short frame, and the missing
  close. Each was reproduced again, on the owner's cache and with the
  repository's own functions, before this revision; the counts in
  Context are from those runs. The file keeps the name it was proposed
  under.
- **The research report first said 349 dates**, counted another way. Its
  section 12.2 now carries this ADR's table.

The questions put to the owner, and how acceptance left them:

1. **The run that only sells is gone** (Option 3). Brought back, it
   would come with a rule for which exits may go out on a short frame,
   and with the unknown state shown wherever a regime is shown. The
   owner confirmed the Decision: it stays out.
2. **Seven days.** One more than the longest gap since 2008. Six is that
   gap with no margin. Ten would never have stopped a run, and would
   miss a file from the week before. The owner confirmed 7.
3. **An ADR for the stock reads**, as the second note describes. The
   owner wants one, after this ADR. None is drafted yet.
