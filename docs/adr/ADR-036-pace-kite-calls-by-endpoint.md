# ADR-036: Pace Kite calls by endpoint

- **Status**: Superseded by [ADR-049](ADR-049-a-send-is-tried-again-only-on-a-429-by-its-status.md)
- **Date**: 2026-12-21
- **Last Updated**: 2026-12-29
- **Author**: Aditya Zagade

## Context

A run takes about 26 minutes, and 25 of them are the candle download. The
run of 2026-12-20 spent 25 min 12 s between the price bands and the ranking,
and 33 seconds on everything after it. The download is one
`historical_data` request per name, because a weekly run finds every cache
file a week stale, and the universe is about 2,650 names.

The download is not slow; it is paced. `KiteBroker` holds every Kite call,
of any kind, to one gap (ADR-008):

- `KITE_RPS=2` makes the gap 0.5 s, and `_throttle` adds up to a quarter of
  it again as jitter: 0.5625 s on average.
- `CandleStore` then sleeps `CANDLE_SLEEP_SEC=0.15` after each download.
  Today that pause fits inside the gap and costs nothing.
- A "too many requests" answer is retried with a backoff, up to
  `KITE_MAX_RETRIES` attempts. Any other failure propagates.

The run logs under `runs/` show the pacing directly. Time from the regime
line to the ranking line, divided by the names in the universe:

| Run | Names | Candle phase | Per name |
| --- | --- | --- | --- |
| 2026-09-16 live | 2,571 | 24 min 15 s | 0.57 s |
| 2026-09-23 live | 2,583 | 24 min 29 s | 0.57 s |
| 2026-09-30 live | 2,592 | 24 min 36 s | 0.57 s |
| 2026-10-07 live | 2,599 | 24 min 41 s | 0.57 s |
| 2026-10-30 plan | 2,620 | 25 min 04 s | 0.57 s |
| 2026-11-11 plan, 08:09 | 2,633 | 27 min 46 s | 0.63 s |
| 2026-11-11 live, 09:27 | 2,633 | 13 min 19 s | 0.30 s |
| 2026-11-18 live | 2,632 | 60 min 19 s | 1.38 s |
| 2026-12-01 plan | 2,640 | 25 min 30 s | 0.58 s |
| 2026-12-10 plan | 2,646 | 25 min 01 s | 0.57 s |
| 2026-12-20 plan | 2,658 | 25 min 12 s | 0.57 s |

Kite does not limit every call alike. Its published limits, read from the
Kite Connect documentation on 2026-12-21:

| Endpoint | Limit |
| --- | --- |
| Quote | 1 request per second |
| Historical candle | 3 requests per second |
| Order placement | 10 requests per second, 400 orders a minute, 5,000 a day |
| All other endpoints | 10 requests per second |

A request over a limit is answered with HTTP 429. Set against that table,
the one gap is wrong in both directions:

- **Candles run at 1.75 a second against an allowance of 3.** This is the
  whole cost of a run.
- **Quote calls run at up to 2 a second against an allowance of 1.** The
  buy step makes two for every pick that fills, the price of the pick and
  then the value of the portfolio, and one for a pick that is refused. In
  the plan run of 2026-12-20 that was 58 calls in 32 seconds, and in the
  one of 2026-12-01, 50 calls in 27 seconds: about 1.8 a second, with no
  429 either time. Either the last-price call is not counted against the
  quote limit, or the limit is looser than the table says. The
  documentation does not settle it.

Three more things in the logs bear on the decision:

- **No run has ever logged a 429.** Not one of the fourteen logs holds the
  "Kite rate limited" warning, and eleven of them got as far as the
  download. The retry has therefore never met a real 429, and what it
  matches on is a guess: a `NetworkException` whose message contains "too
  many requests" or "429". The documentation promises the status code and
  names no exception type. `kiteconnect` builds the exception class from
  the `error_type` in the answer's body and puts the HTTP status on the
  exception's `code`.
- **A dropped connection drops a name.** On 2026-11-18, on a poor link, two
  downloads ended in `ConnectionError`. `gather_snapshots` turned each
  into a failed snapshot with a WARNING, `universe.csv` shows both as
  `error:ConnectionError`, and neither name could be ranked that week.
  Nothing retried them.
- **The pacing is not always the bound.** That same run took 1.38 s a name:
  the requests themselves were slow, and no gap setting would have helped.

One request per name sets a floor. At 3 requests a second, 2,650 names take
14.8 minutes however the calls are paced. This ADR moves a run from about
25 minutes towards that floor. Going below it means making fewer requests,
which is a different decision (see Notes).

## Decision

`KiteBroker` paces each kind of call by its own rule. The gap between two
calls of any kind stays; candle downloads leave it and get their own, and
quote calls get a second, longer one.

| Call | Waits until |
| --- | --- |
| `historical_data` | `1 / KITE_HISTORICAL_RPS` since the previous candle request. Nothing else. |
| `quote`, `ltp` | `1 / KITE_QUOTE_RPS` since the previous quote or last-price call, and `1 / KITE_RPS` since the previous call of any kind. |
| Everything else | `1 / KITE_RPS` since the previous call of any kind, as today. |

"Everything else" is `place_order`, `cancel_order`, `order_status`,
`instruments` and `profile`. A candle request stands outside the general
gap altogether: it does not wait for it, and the call after it does not
wait on it.

1. **Two new settings, one removed.**
   - `KITE_HISTORICAL_RPS`, default 2.75, greater than 0 and at most 3.
   - `KITE_QUOTE_RPS`, default 1, greater than 0 and at most 2.
   - `KITE_RPS` keeps its default of 2 and its meaning for every call but
     the candle download.
   - `CANDLE_SLEEP_SEC` is removed, from `CandleStore` and from the
     backtest's `warm_cache`. The broker's gap is the only pacing.
   - A value above its ceiling is refused at startup, like any other bad
     setting (ADR-007). The candle ceiling is Kite's published limit. The
     quote ceiling is 2, the pace our runs have kept without a 429: the
     default follows the documentation, and the owner can go back to
     today's pace from `.env`.
2. **No jitter on the gap.** There is one caller, so there is nothing to
   spread out. The jitter on the backoff after a 429 stays.
3. **A 429 is recognised by its status.** Any `KiteException` whose `code`
   is 429 is a rate limit, as is what matches today. The backoff and
   `KITE_MAX_RETRIES` are unchanged, and so is `BrokerError` when they run
   out.
4. **A read that loses its connection is tried again.** For
   `historical_data`, `quote`, `ltp`, `instruments`, `order_status` and
   `profile`, a `requests` `ConnectionError` or `Timeout` is retried with
   the same backoff, three attempts in all; after the third the original
   exception propagates as it does today.
   **`place_order` and `cancel_order` are never retried this way.** A
   connection lost after the request left may have reached the broker, and
   a second `place_order` would be a second order.
5. **The broker counts what it did.** Per kind of call: requests, 429s,
   connection retries, seconds spent inside requests and seconds spent
   waiting. `main()` writes the counts to `run.json` as `kite_calls` when
   the run ends, however it ends, and logs one INFO line. Counts only:
   nothing from a response and no credential.

What does not change:

- **The order path**, but for two small things. The gap between reading a
  price and sending the order at it, and the gaps between the order and
  the polls after it, are 0.5 s, where today they are 0.5 s plus up to
  0.125 s of jitter. And two quote or last-price calls with nothing
  between them are 1 s apart, not 0.5 s. The buy step makes such a pair
  after every pick that fills: the value of the portfolio, then the price
  of the next pick.
- **The `Broker` protocol** (ADR-008), `PaperBroker` and `FakeBroker`.
- **How many requests a run makes**, and the cache's rules for when to
  make one.

With the defaults the candle gap is 0.364 s. The run of 2026-12-20 made
about 2,660 candle requests, counting the index and the names fetched
twice after a mismatch, so its download would take about 16 minutes where
it took 25.

That holds only while a request completes inside the gap. The logs bound
it: a name takes 0.567 s where the pacing alone averages 0.5625 s, so the
request, the work on its answer and the 0.15 s pause fit inside 0.5 s, and
the request with its work takes under about 0.35 s on an ordinary day,
through the tunnel included. That is inside the new gap, though not by
much. On a slow link the requests set the pace, as they did on
2026-11-18.

## Consequences

### Positive

- A run is about nine minutes shorter, a third of its length, with no
  change to what it decides.
- By default quote calls keep to the limit Kite publishes, where today
  they run at nearly twice it.
- A name is no longer dropped from a week's ranking by one lost connection.
  `order_status` gains the same protection: today a connection lost during
  a poll ends the run with an order at the broker and nothing booked.
- `run.json` says how many requests the run made, how many were refused and
  how long they took. That is the evidence the next decision needs.
- The backtest's cache warm-up, which makes several candle requests per
  name, speeds up by the same ratio.

### Negative

- Candle requests run at 92% of the published limit. If Kite counts
  arrivals and the network bunches them, some will be answered 429. Each
  costs a backoff of about 0.3 s and one repeated request. We do not know
  whether Kite penalises an API key that keeps drawing 429s.
- The buy step slows down. Its quote calls go out at one a second where
  they went at nearly two: half a second more for each pick that fills in
  a live run, and about half a minute more for a plan run like that of
  2026-12-20. The two plan runs measured suggest the old pace was
  tolerated.
- On a dead link every read now fails three times before the name is given
  up, where today it fails once. A run that cannot reach Kite takes three
  times as long to say so for each name. Stopping such a run early is not
  part of this decision.
- `broker.py` names two `requests` exception types, so `requests` becomes
  a declared dependency. It is installed already, through `kiteconnect`.
- Two more settings, and a line in the owner's `.env` that no longer does
  anything if `CANDLE_SLEEP_SEC` is set there.

### Neutral

- The golden test does not move: it runs against `FakeBroker`, which has no
  pacing.
- `KITE_RPS` in an existing `.env` keeps working, with a narrower reach.
- ADR-008 said `KiteBroker` owns the spacing, the backoff and the retry
  limit. It still does; this ADR changes their shape, not their home.

## Alternatives Considered

### Option 1: Status quo

One gap for every call, 0.5 s plus jitter, and a pause after each download.

**Pros:**

- Nothing to change, and no 429 in any of the eleven runs that reached
  the download.

**Cons:**

- 25 minutes a run, nine of them owed to nothing Kite asks for.
- Quote calls run above the published limit.
- A lost connection silently costs a name.

### Option 2: Change the settings only

`KITE_RPS=3` and `CANDLE_SLEEP_SEC=0` in `.env`; no code.

**Pros:**

- Available today. About 17 minutes a run, the jitter still included.

**Cons:**

- Raises every call to 3 a second, quotes included, against a limit of 1.
- Shortens the gap between an order and the poll after it, which this ADR
  leaves alone.
- Keeps the unverified 429 match while making a 429 more likely.
- Reasonable for a plan run in the meantime; not for a live one.

### Option 3: An independent limit for each of Kite's four rows

One gap per row of Kite's table and no gap between calls of different
kinds: candles at 3, quotes at 1, orders and the rest at 10.

**Pros:**

- Mirrors the documentation exactly.
- The order phase gets faster too.

**Cons:**

- The order phase is 33 seconds; there is nothing worth winning there.
- With no gap after `place_order`, the first status poll leaves at once.
  An order that has not filled by then waits for the next poll, two
  seconds later (ADR-019), so an order could take longer, not shorter.
- It changes the timing of the one path that moves money, for no gain.

### Option 4: Download in parallel

Two or three workers behind one shared limiter.

**Pros:**

- The only remedy when the requests, not the gap, are the bound, as on
  2026-11-18.

**Cons:**

- `CandleStore.get` is called one name at a time from `gather_snapshots`;
  parallel downloads need a separate warming pass, a lock on the limiter,
  and a store that remembers what it checked this run.
- On an ordinary day a request already fits inside the new gap, so
  workers would buy nothing; they pay only on a slow link. The counts this
  ADR adds will say how often that is. Worth its own ADR once they do.

### Option 5: Make fewer requests

Change when a cache file counts as current, or fill the week's gap from
the exchange's daily files.

**Pros:**

- The only way below the 15-minute floor.
- A second run on the same day could cost seconds, not 25 minutes.

**Cons:**

- It changes which candle a run sees, which is a strategy question, or
  swaps the source of adjusted prices, which is a correctness one.
- Separate from pacing, and larger. See Notes.

## Implementation Plan

1. **The settings.** `KITE_HISTORICAL_RPS` and `KITE_QUOTE_RPS` on
   `Settings` with their bounds; `CANDLE_SLEEP_SEC` removed, with a test
   that a leftover `CANDLE_SLEEP_SEC` in the environment is ignored and
   does not stop a run. `uv add 'requests>=2.32,<3'`.
2. **The broker.** The three pacing rules, the 429 test, the read retry and
   the counts, in `KiteBroker`. Tests in `tests/test_broker.py` with the
   injected clock and sleep, no network:
   - candle requests spaced by their own gap and not by the general one;
   - two quote calls a second apart; a quote then an order 0.5 s apart;
   - the gap between `place_order` and `order_status` as it is today;
   - a 429 carried on `code` with an unfamiliar exception type is retried;
   - a `ConnectionError` and a `Timeout` on each read are retried and then
     propagate; the same on `place_order` and `cancel_order` propagate at
     once, with the fake called exactly once;
   - the counts after a mixed sequence.
3. **The callers.** `CandleStore` and `warm_cache` lose their pause;
   `main()` builds the broker from the three rates and records
   `kite_calls`.
4. **Docs**, in the last commit: `.env.example` regenerated;
   `ONBOARDING.md` where it describes the throttle (sections 2 and 4) and
   `run.json`.
5. **Validation before Implemented.** Suite green, `uv run ty check` clean,
   golden files unmoved. Then one `PLAN_ONLY=1` run by the owner, checked
   against these:
   - the candle phase takes about 16 minutes;
   - `kite_calls` shows no 429s for candles, or few enough to leave the
     default alone;
   - `universe.csv` has no `error:` rows, as on 2026-12-20;
   - `ranked_count` in `run.json` is in line with the run before it.

## References

- ADR-007 (settings and their validation), ADR-008 (`KiteBroker` and the
  protocol), ADR-019 (the wait for a fill, which this leaves alone),
  ADR-021 (`gather_snapshots`, where a failed download becomes a failed
  snapshot), ADR-022 (plan mode, used for the validation)
- `src/stocks_on_the_move/broker.py` (`KiteBroker._throttle`, `call`,
  `_is_rate_limit`), `candles.py` (`CandleStore.get`), `backtest.py`
  (`warm_cache`), `pipeline.py` (`gather_snapshots`), `momentum.py`
  (`authenticate`, `main`), `settings.py`
- Kite Connect, *Exceptions and errors*, the API rate limit section:
  <https://kite.trade/docs/connect/v3/exceptions/>
- Kite Connect, *Market quotes*:
  <https://kite.trade/docs/connect/v3/market-quotes/>

## Implementation Status

Accepted by the owner on 2026-12-21, with one change to the draft: the
quote ceiling is 2, not 1 (see Notes).

The code and its tests are written (2026-12-21), and the owner's plan run
of the same night, `runs/2026-12-21/005339-plan`, meets every check in
step 5 of the plan:

| Check | Result |
| --- | --- |
| Candle phase | 16 min 18 s, where the run of 2026-12-20 took 25 min 12 s |
| Whole run | 17 min 17 s, where it took about 26 minutes |
| Candle requests | 2,659; none rate-limited, none retried |
| Quote requests | 59; none rate-limited |
| `error:` rows in `universe.csv` | 0 |
| `ranked_count` | 2,356, the same as the run before it |

A candle request took 41 ms on average, far inside the 0.364 s gap, so on
that connection the pacing alone set the speed. The run left over the
direct connection, not the tunnel. Its `run.json` names the commit before
the implementation because it started a minute ahead of that commit, on
the same code.

What was built:

- **The settings** (`settings.py`): `KITE_HISTORICAL_RPS` (2.75, at most
  3) and `KITE_QUOTE_RPS` (1, at most 2), each with its interval as a
  property; `CANDLE_SLEEP_SEC` removed. A leftover `CANDLE_SLEEP_SEC` in
  the environment is ignored, and a test holds that.
- **The broker** (`broker.py`): `KiteBroker.call` takes the kind of call,
  `candles`, `quotes` or `other`, and whether it is a read. `_wait_turn`
  holds the three rules; a retry takes its turn under the same rule as the
  first attempt. `_is_rate_limit` reads the status from the exception's
  `code`. `CONNECTION_ATTEMPTS` is 3. `call_counts()` returns the counts.
- **The callers**: `CandleStore` and `warm_cache` lost their pause and the
  parameters that carried it; `momentum.authenticate` hands the three
  intervals to the broker; `main()` records `kite_calls` in a `finally`.
- **One thing that differs from the Decision's wording.** The INFO line
  with the counts is logged after the run's log file is closed, because
  the pipeline closes it when it finishes. The line reaches the console
  and not `run.log`; `run.json` has the counts either way.
- **`requests`** is declared at `>=2.32,<3`. Writing the lock with a newer
  `uv` also moved its format revision from 3 to 5.
- **Tests**: every row of the plan's step 2 in `tests/test_broker.py`,
  each read and each write against each of three `requests` errors; that
  each rate setting reaches its own rule; the settings' bounds; and
  `main()` recording the counts when a run completes, when it fails, and
  not at all when the login fails. The suite is 452 tests, `ty` clean,
  golden files unmoved.
- **Commits**: one for the implementation where the plan has four steps.
  Removing the setting breaks its callers and their tests, so no step is
  green without the others.
- **Checked against the clock, not against Kite.** With a fake Kite and the
  real clock, 20 candle requests took 7.1 s with never more than 3 in any
  one second, and quote calls came 1.0 s apart. No run has measured the
  download itself yet.

## Notes

The questions put to the owner, settled at acceptance as the Decision has
them: candles at 2.75 a second, `requests` declared, quotes at 1 a second.
On the third the owner changed the draft: the ceiling is 2, not 1.

1. **The default candle rate.** 2.75 a second leaves about 90 ms of slack
   before four requests can land inside one second. 2.5 would leave 200 ms
   and cost a minute and a half more per run. The first validation run
   will show whether 2.75 draws any 429s.
2. **`requests` as a declared dependency.** The alternative is to catch
   `OSError`, which both exception types inherit from. That needs no new
   dependency and is broader than what we mean.
3. **The quote rate.** The default of 1 follows the documentation. Our own
   runs made these calls at about 1.8 a second without a 429, on the
   strength of two plan runs. The draft capped the setting at 1, so that
   going back to today's pace would have taken another ADR; the ceiling is
   2 so that it takes a line in `.env`.

What we do not know:

- **What a real 429 looks like.** None has been logged. The test on `code`
  holds whenever the answer is JSON with an `error_type`. A 429 with any
  other body reaches us as a `DataException` with the status lost; it
  would not be retried, and the name would show as `error:DataException`
  in `universe.csv`.
- **Whether `ltp` counts against the quote limit.** Kite's table says
  "Quote" and no more, and our own runs have made last-price calls at
  nearly 2 a second without a 429. This ADR assumes it counts, because
  the assumption costs half a minute and the other one risks a refused
  price read in the middle of the buy step.
- **How the limits are scoped.** The documentation does not say whether
  they count per API key, per user or per address. A 2016 forum reply,
  apparently from Kite's staff, says both the key and the address.
- **Why the 09:27 run on 2026-11-11 took 13 minutes.** It followed a full
  run 80 minutes earlier, and at 0.30 s a name about half its names can
  have made no request. The log does not say why.

Decisions this one leaves for later:

- **Parallel downloads** (Option 4), once `kite_calls` shows what a request
  costs on an ordinary day and on a bad one.
- **When a cache file is current** (Option 5). `CandleStore` treats a file
  as current only when it holds today's candle. Before the market opens,
  and on any day it does not open, that is never true, so every run on such
  a day downloads everything again: a second plan run on a Sunday costs the
  same 25 minutes as the first.
- **Stopping a run that cannot reach Kite**, which today works through
  every name before it ends.
