# ADR-041: A regime read that cannot stop the exits

- **Status**: Proposed
- **Date**: 2026-12-24
- **Last Updated**: 2026-12-24
- **Author**: Aditya Zagade

## Context

Step 5 reads the regime: the index's last close against its 200-day
average. `Regime`'s own docstring says what it is for: "`bull` gates new
buys, never sells".

The read can fail, and when it does it stops the sells too.
`index_snapshot` asks the candle store for `regime_ma_period` candles,
200. `candles.window` turns that into a calendar window of 300 days
ending the day before the run (ADR-037). `regime()` raises `ValueError`
when fewer than 200 candles come back. Nothing in `run()` catches it, so
`main()` ends the run as `failed:ValueError` at step 5. Steps 6 to 12
never happen: no exit is evaluated, no trailing stop, no withdrawal
covered.

**The candles can come and be too few.** Three hundred calendar days hold
a little over 200 sessions, and sometimes fewer. Counted on NIFTY 50's
daily candles, for a run on each of the 4,701 sessions from January 2008
to 23 December 2026:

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

**The candles can also not come**: a fetch that errors, an `INDEX_SYMBOL`
that does not resolve. The run stops the same way, and here stopping does
a job. Every snapshot is read from the same endpoint, and a holding whose
own candle read fails is sold as `unranked:error:...`, as any holding
without a score is (ADR-033). The index is the first candle read of a
run. On a day the endpoint is failing, the run stops there, before it
can sell anything on missing data.

## Decision

1. **Ask for more index candles.** `index_snapshot` asks for
   `regime_ma_period + 60`, a new property `regime_history_days` on
   `StrategyParams`. The calendar window becomes 390 days; since 2008 it
   has never held fewer than 255 sessions. Only the index's request
   changes. `window()` is shared by every stock frame and is left alone.
2. **The regime's numbers do not move.** `ma200` is the mean of the last
   200 closes and `last` is the last close, whatever the length of the
   frame. A test holds a frame of 203 candles and one of 260 to the same
   `Regime`.
3. **A frame that came back with candles, but too few, stops the buys
   and nothing else.** `run()` logs an ERROR with the count and goes on
   as it would in a bear regime: exits, cash raised for a withdrawal,
   size decreases and trims go out; no new position is opened and no
   holding is topped up. `regime()` itself still raises on a short
   frame: the rule is not loosened, that one failure is handled.
4. **A read that fails, or comes back empty, still ends the run**, as
   today, for the reason in Context.
5. **The run says so.** `run.json` records
   `regime: {"bull": false, "known": false, "rows": <count>}`; with a
   regime that was read, `known` is `true`. Such a run ends `completed`.

## Consequences

### Positive

- The exits no longer depend on a count of holidays. The window that
  failed on 243 sessions since 2008 fails on none, and if a thinner year
  ever comes the exits still run.
- A short frame costs the week's buys, which is what a bear regime
  costs, and not the week's exits.
- A replay that reaches back before 2021 can cross the thin dates. Today
  it would stop on the first: the harness reads the index through the
  same function and the same window, and catches nothing. The owner's
  cache starts in September 2021, after the last of them.

### Negative

- A run with a short frame ends `completed`, where today it ends
  `failed` with exit status 1. The loud signal becomes an ERROR line and
  a field in `run.json`. An operator who reads only the status misses
  that the buys were held back.
- A failed index read still stops the exits. A wrong `INDEX_SYMBOL` is
  loud and fixed in a minute; an outage that lasts is the owner's to act
  on by hand.
- With `INDEX_SYMBOL` set to an index younger than 200 sessions, every
  run completes without buying. It says so each time.
- One more candle request's worth of data on a cache with no index file:
  390 days in place of 300, in the same single request.

### Neutral

- The golden files do not move: the fixtures' index has enough candles
  either way, and the numbers read from it are the same.
- The owner's saved backtests are unaffected: their ranges start in 2022.
- A cache whose index file is younger than 390 days serves what it has,
  which is never less than the 300-day window served. The owner's file
  starts on 2021-09-14.

## Alternatives Considered

### Option 1: Status quo

**Pros:**

- A failed regime read is impossible to miss.

**Cons:**

- It is impossible to miss because the run did nothing, including the
  exits. The margin is three candles.

### Option 2: Widen the window and handle nothing

Points 1 and 2 alone.

**Pros:**

- Removes the cause that has been measured; changes no behaviour.

**Cons:**

- The fix then rests on a margin of 55 sessions read off nineteen years
  of calendar. If it is ever short, the exits stop again.

### Option 3: Go on as bear after any failure, a failed fetch included

**Pros:**

- Nothing about the index can stop an exit.

**Cons:**

- It removes the check that stops a run while the candle endpoint is
  failing. In an outage that reaches some names and not others, the
  holdings whose candles did not load would be sold as
  `unranked:error:...`, where today nothing is sold.

### Option 4: Give `window()` a larger pad for every frame

**Pros:**

- One change covers the index and the stocks.

**Cons:**

- Every stock frame grows, and with it the count of names that have
  "enough history" on a thin date. That is a change to the ranking, with
  golden files to move, for a problem the stocks have not had (Notes).

### Option 5: Average the candles that came

Use the mean of 195 closes when 195 came.

**Cons:**

- A different average from the one the rule names, used silently, on
  exactly the dates nobody is watching.

### Option 6: Treat an unknown regime as bull

**Cons:**

- New money on no evidence. The safe direction for a gate that only
  holds back buys is closed.

## Implementation Plan

1. **The change**, one commit: `regime_history_days`, `index_snapshot`,
   the handler at step 5, the `known` and `rows` fields. Tests: the
   request asks for 260; the two frames in point 2; a run whose index has
   150 candles completes, sells a holding below its stop and opens
   nothing; a run whose index fetch raises, and one whose index frame is
   empty, end `failed` and trade nothing, as today.
2. **Docs**: `ONBOARDING.md` section 3, step 5.
3. **Validation before Implemented.** Suite green, golden files
   untouched, `uv run ty check` clean. A `PLAN_ONLY=1` run by the owner
   whose `run.json` shows `known: true` and the same `index_close` and
   `ma200` as the plan before the change.

## References

- ADR-024 (the 200-day simple average), ADR-037 (the window ends the day
  before the run), ADR-021 (the snapshot and the pure rules), ADR-033 (a
  holding with no score exits as `unranked:<cause>`)
- `src/stocks_on_the_move/pipeline.py` (`index_snapshot`,
  `gather_snapshots`, step 5 of `run`), `candles.py` (`window`),
  `rules.py` (`regime`), `params.py`, `backtest.py` (`simulate`,
  `ReplayCandles.get`)
- The count: NIFTY 50 daily candles from Kite, 2005 to 2026, in the
  research kit beside this checkout
  (`../stocks-on-the-move-research/hist/256265.csv`), with the window as
  `candles.window` computes it for a run on each session

## Notes

- **The stock frame has the same shape and more room.** `window(127, …)`
  is 202 calendar days. Since 2008 it has never held fewer than 129
  sessions against the 127 a name needs, and never fewer than 135 since
  2022. It is not changed here. Were it ever short, every name would
  read `history`, the ranking would be empty, and `prune_portfolio`'s
  guard would skip the exits for that week.
- **That a failed candle read sells a holding** is the standing rule
  for a holding with no score (ADR-033). It is the reason for point 4
  and is not reopened here.
- **The research report first said 349 dates**, counted another way. Its
  section 12.2 now carries this table's figures.

Put to the owner:

1. **Should a failed fetch also go on as bear** (Option 3)? The Decision
   says no: the exits it would save are the ones an outage could get
   wrong.
2. **Should a run with an unknown regime exit non-zero?** It would keep
   a loud signal for whatever watches the command, at the cost of a
   `completed` run that reports failure.
