# ADR-037: Decide on candles through the day before the run

- **Status**: Implemented
- **Date**: 2026-12-21
- **Last Updated**: 2026-12-29
- **Author**: Aditya Zagade

## Context

The owner's rule for the strategy is that a run decides on the data that
was complete before the run day: a run on Wednesday decides on candles
through Tuesday. The code does not hold to it. `CandleStore.get` ends
every candle window on the run's IST date (ADR-018) and asks Kite for
candles up to and including that date. What comes back for the run date
depends on the time of day:

- **Before the market opens**, there is no candle for the run date, and
  the run decides on the previous close. This is the rule, by accident.
- **During market hours**, Kite returns a candle for the run date built
  from the session so far, and the run decides on it.
- **After the close, the same evening**, Kite returns the day's candle,
  but not yet the one it will keep.

The run artifacts show which case each run was. `universe.csv` records the
last close each name was evaluated on; the table sets that against the
closes in the candle cache as it stands today.

| Run | Started | Names | Last = the previous close | Last = the run day's final close | Neither |
| --- | --- | --- | --- | --- | --- |
| 2026-09-16 live | 09:26 | 2,221 | 142 | 67 | 2,012 |
| 2026-09-23 live | 10:46 | 2,225 | 77 | 101 | 2,047 |
| 2026-09-30 live | 13:43 | 2,232 | 59 | 140 | 2,033 |
| 2026-10-07 live | 08:50 | 2,237 | 2,202 | 0 | 35 |
| 2026-10-30 plan | 13:51 | 2,343 | 78 | 160 | 2,105 |
| 2026-11-11 plan | 08:09 | 2,347 | 2,331 | 0 | 16 |
| 2026-11-11 live | 09:27 | 2,347 | 190 | 74 | 2,083 |
| 2026-11-18 live | 22:20 | 2,345 | 64 | 285 | 1,996 |
| 2026-12-01 plan | 13:40 | 2,350 | 82 | 162 | 2,106 |
| 2026-12-10 plan | 11:57 | 2,353 | 98 | 124 | 2,131 |
| 2026-12-20 plan | 20:21 | 2,356 | 2,356 | 0 | 0 |
| 2026-12-21 plan | 00:53 | 2,356 | 2,356 | 0 | 0 |

"Neither" is a price that was never a day's close: a candle taken part of
the way through its day. The two runs before the open show how much of
that column is noise from later adjustments to the cache: 16 and 35 names.
Read against that:

- **Eight of the twelve runs decided on a candle for the run day itself.**
  Seven of them ran in market hours. The live run of 2026-09-16 started
  eleven minutes after the open; the last prices it ranked on were a
  median 1.2% from the previous close and 1.3% from where that day ended.
- **The evening run decided on a candle Kite later changed.** At 22:20 on
  2026-11-18 only 285 of 2,345 last prices matched what the cache now holds
  for that day; the median difference was 0.24%, and one name in ten
  differed by more than 1%.
- **By the next morning the candle is the final one.** The runs at 08:50
  and 08:09 match the previous day's final close for all but the noise.

Three more facts frame the decision:

- **The backtest already follows the rule.** `ReplayCandles.get` ends its
  window at `as_of - 1 day` and prices trades at the run date's close
  (ADR-023). The live run and the backtest that is meant to predict it
  disagree about which candles a decision may see.
- **A partial candle is written into the cache.** The next run's overlap
  fetch replaces it, so the cache heals; until then a second run on the
  same day reads it back.
- **Every run downloads everything again.** A cache file counts as current
  only when it holds a candle for the run date. Before the open, and on a
  day with no session, that is never true, so a second run on such a day
  repeats the whole download: 2,659 requests and 16 minutes (ADR-036).
  Under the owner's rule nothing new can exist for a run until the date
  changes.

## Decision

1. **A run decides only on candles dated before its IST date.**
   `CandleStore.get` asks Kite for candles up to the day before the run
   date, and returns nothing dated on the run date or later. The rule is
   about the date, not the weekday or the hour: on a Monday the latest
   candle is Friday's, after a holiday it is the last session's, and a run
   after the close still leaves that day's candle out.
2. **The cache never holds a candle dated on or after the day it was
   written.** A row from an older file that breaks this is dropped when
   the file is next read.
3. **A name is checked against Kite once per IST date.** After a file has
   been fetched and validated, the store appends the token to a checklist
   for that date in the cache directory, `checked-YYYY-MM-DD.txt`. A file
   whose token is on today's checklist is served with no request. A file
   is current because it was checked today, never because of the date of
   its last row. Checklists for other dates are deleted when the store
   first writes today's.
4. **The backtest's warm-up follows the same rule.** `warm_cache` stops at
   the day before it runs.
5. **`REFRESH_CANDLES=1` forces a fresh download.** A run given it throws
   today's checklist away, checks every file against Kite again and builds
   the checklist anew. Off by default. The owner chose a setting over
   deleting the file by hand, at acceptance.

What a run decides from the candles, and so from the day before:

- the regime: the index against its 200-day average;
- the ranking and every entry filter: momentum, the 100-day average, gaps,
  volume, ATR;
- the exits, the ATR sizes and the size rebalance.

What stays on live prices, because it is what the order trades at or what
the account is worth now:

- the price an order goes out at, and its limit (ADR-019, ADR-034);
- the value of the portfolio, and through it the equity a size is a
  fraction of;
- the fill.

The effect on a run's length follows from point 3. The first run of a date
downloads as it does today, about 16 minutes. Any later run that date,
plan or live, reads the cache: a live run after a plan run the same
morning takes a minute or two, and it decides on the candles the plan
showed. A run that died during the download picks up where it stopped.

## Consequences

### Positive

- A run decides on the same candles whatever hour it starts, and on the
  ones the backtest assumes.
- No decision rests on a candle eleven minutes old, or on one Kite has not
  finished.
- A plan run and the live run after it on the same day see identical
  candles. The plan is a rehearsal of that run, not of a similar one.
- The second and later runs of a day make no candle requests.

### Negative

- A run in market hours no longer sees the run day at all. A holding that
  gaps down at the open is judged on yesterday's close, and its exit waits
  for next week's run. That is the rule, stated as its cost.
- The golden files change. The fixtures run at 10:00 on a day that has a
  candle, so every expected table moves to what the day before implies.
- A candle fetched early in the morning is kept for the rest of that date.
  If Kite corrects it at 11:00, the run at 11:30 does not see the
  correction. `REFRESH_CANDLES=1` forces a fresh download.
- One more file in the cache directory and one more setting, and their
  meaning to learn.

### Neutral

- ADR-018 is not superseded. It chose the clock that says what today is,
  and that stands; this ADR changes where the window ends relative to it.
- The first run of a date is no faster. This ADR does not reduce the 16
  minutes; it stops them being paid twice.
- A corporate action reaches the cache as it does today: the adjusted
  history arrives with a new date, the new date has an empty checklist,
  and the overlap check runs against fresh data.

## Alternatives Considered

### Option 1: Status quo

The window ends on the run date, and a file is current when it holds that
date's candle.

**Pros:**

- Nothing to change. A run in market hours reacts to the morning's moves.

**Cons:**

- What a run decides on depends on when it was started.
- The live run and the backtest read different candles.
- Every run on a morning or a holiday downloads everything again.

### Option 2: Keep the run day's candle, reuse the cache within the day

Leave the window alone and add only the checklist.

**Pros:**

- The speed without the change in strategy.

**Cons:**

- A candle taken at 09:26 would be reused at 14:00 as if it were current:
  the partial candle with its age hidden. The code already does this in
  market hours, where the morning's file counts as current; this option
  would make it the rule.

### Option 3: A file is current when it reaches the last completed session

Fetch the index first, and treat any file whose last row is that session
as current, whenever it was fetched.

**Pros:**

- No checklist. A plan the evening before could make the next morning's
  live run free.

**Cons:**

- The evening before, the last session's candle is not final (the 22:20
  run above), and it would never be fetched again.
- A split or bonus with its ex-date on the run day is adjusted in Kite's
  history that morning. A file fetched the evening before holds the
  unadjusted series, and nothing would check it: sizes computed on one
  price scale, orders sent on another.
- Under the owner's rule the evening plan decides through the day before
  it anyway, so it could not stand in for the morning run.

### Option 4: Use the modified time of the cache file

A file written today is current.

**Pros:**

- No new file.

**Cons:**

- A cache restored from a backup carries today's time and last month's
  data, and would be served without a request.
- A file that was checked and found to need no change is not rewritten,
  so its time says nothing.

## Implementation Plan

1. **The window and the store.** `CandleStore.get` with the window ending
   the day before `today()`; rows dated on or after `today()` dropped on
   read; the checklist read at first use, appended after each validated
   file, other dates' checklists removed. Tests in `tests/test_candles.py`:
   - the request ends the day before, and a candle the broker returns for
     the run date is neither returned nor written;
   - an old file with a row for the run date is served without it;
   - a second `get` the same date makes no request, including for a name
     Kite had nothing new for;
   - a new date makes one request per file again and removes the old
     checklist;
   - a mismatch in the overlap still deletes and refetches, and the name is
     on the checklist only after the refetch;
   - a store that stops halfway leaves a checklist a new store resumes
     from.
2. **The warm-up.** `warm_cache` ends the day before.
3. **The golden files.** `uv run pytest --update-golden`, and the diff
   reviewed by the owner before it is committed: the expected tables
   should read as the same strategy decided one session earlier.
4. **Docs.** `ONBOARDING.md` where it describes the candle cache and the
   run's length; the rule, and how to force a fresh download.
5. **Validation before Implemented.** Suite green, `uv run ty check` clean.
   Then by the owner, in market hours: a `PLAN_ONLY=1` run whose
   `universe.csv` last prices are the previous session's closes, and a
   second run straight after it that makes no candle requests
   (`kite_calls` in `run.json`) and writes the same ranking.

## References

- ADR-018 (the clock the window is measured from), ADR-021
  (`gather_snapshots`), ADR-023 (the backtest, which already ends its
  window the day before), ADR-036 (the pacing that makes the download 16
  minutes, and `kite_calls`)
- `src/stocks_on_the_move/candles.py` (`window`, `CandleStore.get`),
  `backtest.py` (`ReplayCandles.get`, `warm_cache`), `pipeline.py`
  (`index_snapshot`, `gather_snapshots`), `execution.py` (`_price_for`,
  `live_value`)
- `tests/fixtures/golden/meta.json` (the fixtures' run times)

## Implementation Status

Accepted by the owner on 2026-12-21, with one change to the draft: a
fresh download is forced by a setting, `REFRESH_CANDLES`, which is now
point 5 of the Decision.

Built on 2026-12-21. Implemented on 2026-12-29, on the owner's word: an
ADR whose code changes are done is marked Implemented. That sets aside
the condition of step 5 of the plan, the owner's two runs in market
hours. Four plan runs have been made on this code, from 2026-12-21 to
2026-12-27, none in market hours. The owner's run records in `runs/`
show this of the two on 2026-12-29:

- **The last prices are the previous session's closes**: seen in two
  runs, each set beside the candle cache. The run of 2026-12-21 at 22:01
  was made after that day's close. Of the 2,356 rows of its
  `universe.csv` with a last price, 2,351 give the close of 2026-12-18
  and none that of 2026-12-21. In the run of 2026-12-23 at 08:40, 2,352
  of 2,355 give the close of 2026-12-22. Two rows of each are an earlier
  close of a share with no candle on that session. Three rows and one
  are neither, and were not looked into.
- **A second run of a date that makes no candle requests and writes the
  same ranking**: no run on record. Each of the four is the only one of
  its date on this code, and each made about 2,660 candle requests. The
  suite holds the rule against a fake broker. A second run on a day the
  first has run would show it against Kite.

- `candles.py`: `CandleStore.get` ends its window the day before
  `today()`; `before()` drops rows dated on or after a day, applied to
  what Kite returns and to what a cache file holds; the checklist
  (`checklist_path`, `_read_checklist`, `_mark_checked`); `refresh`.
- `backtest.py`: `warm_cache` asks through the day before and writes no
  row for the day it runs.
- `settings.py`: `refresh_candles`; `.env.example` regenerated.
- `momentum.py`: the store is given the run's date and the setting.
- Tests: `tests/test_candles.py` rewritten around the rule and the
  checklist; two tests in `tests/test_pipeline.py` (the run day's candle is
  not read while the order price stays live; a second context over the
  same cache makes no request and reads the same candles); one in
  `tests/test_backtest.py`; three in `tests/test_egress.py`. The other
  tests' candle series now end on `fakes.LAST_SESSION`, the day before
  their run date, so that each is still read in full.
- `ONBOARDING.md`, `README.md`.

Where the code goes further than the Decision says:

- **The run's date is the date the run started on.** `main()` took the
  store's date from the clock at every call. A download that crossed
  midnight would then have decided its later names on one more day than
  its earlier ones, which the old window hid because both ends included
  the same last candle. The store is now given the start date once.
- **The checklist is not believed about a file that is missing.** A file
  deleted by hand to have it fetched again is fetched, whatever the
  checklist says. The cost is that a name Kite has no candles for is
  asked about on every run; the cache holds a file for every name of the
  2,658 in the universe today.
- **A checklist that cannot be read or written costs requests, not the
  run.** The store warns once and goes on. A last line without its
  newline, left by a run that died while writing it, names no token and
  is removed before the next token is written.

Where the day-before close stands in for a price, read from the code
after the change. None of these is new: a run before the open already
worked this way, and in market hours the close was up to a download old.
It is now a session old in every run.

- **The weight cap.** `size()` caps a position at `max_weight` of equity
  divided by the snapshot's last close. The order fills at the live
  price, so a name that opens 3% up is bought to 10.3% of equity, not 10%.
- **The cash a pick is cut to.** When cash is short the buy loop cuts the
  quantity to what the close says is affordable, and `_sendable` then
  checks cash again at the live price. A cut pick whose live price is
  above the close is refused as `no_cash`, not cut further. That was true
  of any rise since the download; it is now any rise since yesterday.
- **`est_cost` in `candidates.csv` and `price` in `sizing.csv`** are at the
  close. `trades.csv` is at the fill.

No check compares the close with the live price to refuse an order:
`MAX_ENTRY_SLIPPAGE_PCT` sets the ask against the quote's own last price.

The golden files were regenerated with `--update-golden`. In both
configurations every `last` in `universe.csv` is now the fixture's close
for the day before the run (2026-09-15 and 2026-09-22; 31 names each, none
equal to the run day's close). The orders are the same names in the same
order with the same sides. What moved:

| | Even week | Odd week |
| --- | --- | --- |
| Orders | 9, as before | 7, as before |
| Quantities that changed | 5 of 9, by 1 to 9 shares | 2 of 7, by 4 and 6 shares |
| Ranking | Same order in the top twelve | CLIFF and ANCHOR swap first and second; ECHO and THINLY swap; CHARLIE enters the twelve for PAPA |
| Universe verdicts | None changed | None changed |
| Portfolio after | Same six names | Same six names |

Checks: `uv run pytest` 478 passed, `uv run ty check` clean, the hooks
clean.

## Notes

What we do not know:

- **When Kite's candle for a day becomes final.** It had not at 22:20 the
  same evening and it had by 08:09 the next morning. A run between
  midnight and the morning after a session may fetch a candle that still
  changes, and under this ADR keep it for the rest of that date. The
  overlap fetch on the next date replaces it.
- **When Kite applies a corporate action to its history.** This ADR
  assumes it is there by the time a run starts on the ex-date. If it is
  applied later in the morning, a run before that sizes on the old scale,
  as it would today.

The questions put to the owner, and how acceptance left them:

1. **A run after the close.** Under the rule a run at 20:00 on Wednesday
   decides through Tuesday, though Wednesday's session is over. The
   alternative, counting a finished session, needs to know both that the
   market has closed and that Kite's candle is final, and the second is
   the thing we cannot tell. This ADR keeps to the date. The owner
   accepted the ADR without changing this; it was not answered in words.
2. **Forcing a fresh download.** The draft had only deleting the checklist
   file. The owner asked for a setting: point 5 of the Decision.

Left for a decision of its own:

- **A run that reaches its orders while the market is closed.** With a
  plan before the open and the live run after it, the hour a run starts
  matters more than it did. Nothing in the code knows the market's hours:
  the live run of 2026-10-07 started at 08:50 and reached its order step
  thirteen seconds after the open. A guard was discussed and the owner
  kept it out of this ADR.
