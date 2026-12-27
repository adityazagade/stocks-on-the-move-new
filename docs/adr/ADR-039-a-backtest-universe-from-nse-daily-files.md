# ADR-039: A backtest universe with the delisted companies, from NSE's daily files

- **Status**: Proposed
- **Date**: 2026-12-24
- **Last Updated**: 2026-12-27
- **Author**: Aditya Zagade

## Context

The harness replays today's list of companies over the whole range.
ADR-023 named that as survivorship bias, judged it "not fixable without
historical constituents, which NSE does not publish in a usable form",
and counted on it to "flatter every variant alike".

Kite lists only what trades today. Of the 500 most traded NSE names on a
date, the share Kite has no candles for:

| Period | Missing from Kite |
| --- | --- |
| 2011-2015 | 22.2% (140 names at the start, 74 at the end) |
| 2016-2026 | 5.9% (72 at the start, none at the end) |
| December 2021 to 2026 | 1.7% |

What that does to a result was measured by replaying the same rules on
one price source twice, once with only the companies that survive to
today and once with every company. Points a year lost when the dead
companies are put back, after tax, on Rs 1 lakh and Rs 10 lakh:

| Variant | 2016-2026 | 2011-2015 |
| --- | --- | --- |
| The owner's setup today, every NSE equity | 2.0 / 1.7 | |
| 500 most traded, today's rules | 0.3 / 0.2 | |
| 500 most traded, fully invested | 1.0 to 1.9 / 0.9 to 1.5 | 7.3 / 6.4 |
| Every NSE equity, `RISK_FACTOR=0.002` | 4.2 / 3.7 | |

The bias is 0.2 points for one variant and 7 for another. It decides
comparisons, and it is largest where the owner's question is: how wide
the universe should be, and how far back a test may go.

**These figures are indicative.** They come from a build in the research
kit that has three faults, found in review and set out below. The
direction is not in doubt; the sizes are to be measured again on the
build this ADR decides.

NSE does publish what is needed, though not as a constituents list:

- a **daily price file** for every session, with every security that
  traded: symbol, series, open, high, low, close, volume, and since 2011
  the ISIN;
- a **symbol-change list**;
- a **corporate-action file** in each day's "PR" bundle: splits, bonuses,
  consolidations, rights, demergers.

The research build read about 4,300 files and 1 GB for the 4,212
sessions from 2010-01-04 to 2026-12-23: 3,939 symbols, 3,507 companies
once 432 renames are linked, 849 of them absent from Kite's list.

**What is wrong with that build:**

1. **It puts every price on the last day's share basis.** A split in
   2025 halves the prices of 2019 and doubles their volumes. `MIN_VOLUME`
   is a count of shares and a position is a whole number of them, so a
   decision of 2019 depends on a split nobody could know of. Kite's
   candles are adjusted the same way, so today's replays share the
   fault.
2. **It adjusts moves that have no record.** An open more than 20% from
   the last close, with the close still beyond it, is treated as a
   corporate action even when NSE recorded none: 161 such moves, and 10
   more with a record only nearby. A real overnight loss of that size
   is taken out of the price. Where it reads a factor from a price it
   may use the ex-date's close, which no order at that open knew.
3. **Its agreement with Kite does not test that rule.** The Kite panel it
   was compared with repairs the same kind of gap by the same rule. The
   comparison, over the 1,000 most traded names priced at Rs 10 or
   more: daily returns differ by more than 2 points on 1,095 of 927,777
   name-days from 2010-06-01 to 2015-12-31 (0.118%), and on 842 of
   2,667,320 from 2015-01-01 (0.032%).

**Three facts of the files the first draft passed over:**

- **A share can stop trading and start again.** FORCEMOT did not trade
  for 76 sessions after 2023-10-25, when it closed at Rs 3,352.35, and
  opened at Rs 4,400.00 on 2024-02-14. Among the main-board ISINs since
  2011, 187 halts of 60 sessions or more ended in a resumption: 95 of
  them within 124 sessions, 43 within 249, and 49 after 250 or more.
- **The series changes from one session to the next.** In 2026 alone
  1,336 times for the same ISIN, 9 of them into `BZ`. SHRENIK was `EQ`
  on 2026-01-01 and `BZ` on 2026-01-02.
- **A missing file looks like a day on which nothing traded.** Nothing
  in the first draft told one from the other.

The harness cannot book a share that stops trading as it stands: the
executor refuses an order for a name with no candle, `record_trade`
ignores a zero price, and the replay expects one trade row for each
filled intent.

## Decision

The repository gets its own build of that history, and the harness can
replay over it. One property governs the design:

> **Adding later files never changes an earlier replay.** A store that
> ends on a date, and a store that goes on past it, give the same
> decisions, holdings, cash and equity up to that date, byte for byte.

### The module

`nse_history.py`, with three commands behind
`python -m stocks_on_the_move.nse_history`:

- **`fetch --from YYYY-MM-DD`**: each day's price file and PR bundle
  from `nsearchives.nseindia.com` into `NSE_FILES_DIR`. One request at
  a time, paced, resumable, and it asks for nothing it already holds.
  It asks for every calendar day: the exchange has held sessions on
  weekends. It records whether the archive said it has no such file
  or the request failed.
- **`build`**: the store under `NSE_FILES_DIR/store/`, described below.
- **`check`**: the reports the owner reads before trusting a store,
  listed under Validation.

`NSE_FILES_DIR` is a new setting, default `.cache_nse`, git-ignored. It
is a cache: everything in it can be fetched and built again.

**Never part of a run.** `fetch` is run by hand, not on the morning of a
run, and with the tunnel of ADR-035 off. Nothing in the weekly run
imports the module.

### The store

- **Candles as the exchange printed them**, one file per company:
  open, high, low, close, volume, with the symbol and series of each
  session. No price in the store is adjusted.
- **`factors.csv`**: one row per capital change: company, ex-date,
  factor, the record it was read from, the overnight move it explains,
  and whether the factor came from the record or from a price.
- **`companies.csv`**: an id per company, every symbol and series it
  carried with the dates, its first and last session.
- **`coverage.csv`**: one row per day asked for, with what was found.
- **Kept**: the main board's equity series, `EQ`, `BE` and `BZ`. Left
  out: funds and ETFs, the SME platform, debt, rights entitlements.

### Adjustments need a record

- **Splits, bonuses and consolidations**: the factor NSE recorded,
  applied where the price shows it, on the ex-date or the session
  beside it, within a day's band of the recorded factor. A record the
  price does not show is listed and not applied.
- **Rights issues**: the ex-rights factor from the record's ratio and
  premium.
- **Schemes, demergers and capital reductions**: the record gives no
  ratio, so the factor is the ex-date's open over the last close. It is
  read only on the ex-date of such a record or within three sessions
  of it.
- **Nothing else.** A large move with no record stays in the price,
  whatever its size, and `check` lists it as unexplained.
- **`docs/nse-overrides.csv`**, in the repository and empty at first:
  a factor the owner has checked against a source, for a capital
  change NSE's records miss. Each row names its source.
- **Dividends** are left in the price.
- **No factor is read from a close.** One that comes from a price comes
  from the ex-date's open.

### Prices as of the replay date

- **On a run date the rules see candles on that date's share basis.**
  An earlier candle is scaled by the factors whose ex-dates lie after
  it, up to the run date and no further. Volumes are scaled the other
  way. That is the candle the live run would have fetched that
  morning.
- **A factor from a record is in force from its ex-date**: it was
  announced before. **A factor from a price is in force from the next
  session**: no run sees a ratio before the open that made it.
- **A holding changes quantity on the ex-date.** The shares held are
  divided by the factor and rounded down, and the fraction is paid in
  cash at that session's open, uncharged. The daily marks use the new
  quantity from that session. A run on the ex-date of a factor read
  from a price decides and trades on the old basis, and the holding
  changes after it.
- **What that assumes.** For a rights issue, that the entitlement is
  sold at its theoretical value; for a demerger, that the new
  company's shares are sold at the open. Both proceeds go back into
  the holding. Neither is charged.
- **Nothing else needs rebasing.** The ledgers keep the prices of their
  own dates, the state file keeps only the last resize date, and the
  trailing stop is computed from the candles.

### One calendar, and a refusal

- **`coverage.csv` gives each day one of five states**: `session`
  (price file and PR bundle both read), `holiday` (the archive says it
  has no price file), `missing` (the request failed, or the regime
  index disagrees), `unreadable`, and `no_actions` (prices read, the
  PR bundle not).
- **The regime index is the second witness**, as far back as the cache
  holds it. A session without an index candle, or an index candle on
  a day the archive calls a holiday, is `missing`. Before the index's
  first candle a holiday rests on the archive's answer alone, and
  `check` lists every run of three or more weekday holidays.
- **The sessions of a replay under `--source nse` are the store's.**
- **`build` refuses** a range that holds a day in any state but
  `session` or `holiday`, and names the days. `backtest run` refuses
  the same over its own range, warm-up included.
- **`--allow-gaps`** on either goes ahead, and the summary says which
  days were missing.

### The replay

`backtest run --source nse`; the default stays `kite`.

- **Who is ranked.** The companies that traded in the five sessions
  before the run date. The universe is all of them: NSE's files carry
  no index membership, a NIFTY 500 of the past cannot be rebuilt from
  either source, and the most-traded rule of ADR-044 is the
  point-in-time way to narrow it.
- **Under which symbol and series.** Those of the run date's own row
  when the company trades that day, and of its last session when it
  does not. The exchange announces a change of series before it takes
  effect and Kite's list carries it that morning, so this is what the
  live run knows. The `BZ` rule (ADR-034) reads that series. Nothing
  else of the run date's row is read before the fill.
- **A holding follows its company** through a rename or a change of
  series, as the shares in a demat account do.
- **The regime index** still comes from the Kite cache. The price files
  hold no index.

### A share that stops trading

No order can be filled without a candle, so this is not a trade. The
harness books it itself, and only under `--source nse`.

- **Until 60 sessions without a trade** the holding is marked at its
  last close, as ADR-038 marks it today. An exit the run forms for it
  is refused as `no_price`.
- **From the 60th session it is written down**: marked at its last
  close times `--stopped-recovery`, a number from 0 to 1, default 0.5.
  It stays in the portfolio and no cash moves. The run's own equity,
  which sizes the other positions, uses the same mark.
- **If it trades again before the 250th session** the write-down ends.
  It is marked at the market and the rules apply to it as to any
  holding. FORCEMOT is this case.
- **At the 250th session it is written off.** The holding leaves the
  portfolio and its written-down value enters cash, before that date's
  run, which can spend it. No charge is booked: nothing was sold
  through the broker. With a recovery of 0 the holding goes and no
  cash comes.
- **A write-off stands.** If the company trades again later it is a
  candidate like any other.
- **Where it shows.** A row in `closures.csv` for each write-down, each
  return to trading and each write-off. `trades.csv` holds none of
  them, and the trade count does not include them. `summary.json` gains
  the count, the value written off and the value recovered.
- **The half is an assumption**, not a measurement. Runs at 0 and at 1
  give the two bounds.

### A result says what it was made from

The fields ADR-038 writes into every summary (`fill`, `locked`,
`slippage`, `charges` and the rest) gain:

- `source`: `kite` or `nse`. A summary without the field is `kite`.
- Under `nse`: `store`, the last session it holds and a digest of
  `factors.csv` and `coverage.csv`; `stopped_recovery`; `gaps`, whether
  `--allow-gaps` was needed.

`compare` already names the fields in which two summaries differ.

## Consequences

### Positive

- A test before 2022, or one on the whole exchange, stops being a test
  of the companies that happened to survive.
- No decision of the past is made with knowledge of a later split, and
  a test in the suite holds that.
- A real loss stays a loss: nothing is adjusted without a record.
- A missing file stops a build instead of passing for a quiet day.
- ADR-023's note on a name whose candles end, "stays held with no price
  ... a total loss", is replaced under `--source nse` by a stated rule
  with a dial, and a halt that ends is no longer booked as a loss.

### Negative

- The largest piece of new code since the harness: the fetch, three file
  layouts, the rename links, the corporate-action reader, the as-of
  reader, the stopped-trading event, the tests' fixture files.
- **It errs the other way.** An unrecorded split now stays in the price
  as a fall of half, and the gap rule and the trailing stop will act
  on it. The 171 moves the research build adjusted without a record on
  the day are the candidates. Each has to be read, and the real ones
  entered in `docs/nse-overrides.csv`.
- **The figures in Context cannot be reproduced to rounding.** The new
  build differs from the research build on purpose, in three rules.
- A replay cannot adjust one panel once: it scales each company's
  candles on each run date. Slower, by how much is not measured.
- NSE's archive has changed its paths and its file format inside the
  period, and may again. The builder reads two formats today.
- The two sources do not agree. On the same surviving companies a fully
  invested variant made about a point a year less on NSE's files than
  on Kite's in the research build, and on the whole exchange the gap
  was 3.5 points that nobody has traced.
- What a share is worth when it stops trading cannot be known in
  advance. Over 2011-2015 a fully invested variant on the whole exchange
  made, on Rs 1 lakh, 13.8% a year with such shares worth nothing and
  19.1% with them at their last price, in the research build.
- A written-down holding still fills one of `MAX_POSITIONS` until it is
  written off, as it would in the account.
- The build starts in January 2010. Earlier files were not tried.
- About 1 GB on disk, and some 12,400 requests to NSE's archive for the
  first fetch, most of them for days with no file.

### Neutral

- The live run, the candle cache and the golden files are not touched.
- **`--source kite` keeps Kite's share basis**, the one of the day the
  cache was warmed. That fault is named here and not mended.
- The store has its own ids. A Kite token is never needed for a company
  Kite does not list.

## Alternatives Considered

### Option 1: Status quo, today's list over the whole range

**Pros:**

- No new code and no new data.

**Cons:**

- Overstates a 2016-2026 result by up to 4 points a year and a 2011-2015
  one by 6 to 7, differently for each variant, as far as the research
  build can say.

### Option 2: Keep the build in the research kit; the harness only reads its store

**Pros:**

- Far less code in the repository.

**Cons:**

- The repository would decide on a store it cannot rebuild or test, made
  by scripts no ADR governs. The three faults in Context were found in
  such scripts.

### Option 3: Buy a point-in-time dataset

**Pros:**

- Index membership by date, which NSE's files lack; adjustments done by
  someone whose business it is.

**Cons:**

- A cost and a licence for a personal account, and a second vendor's
  adjustments to check against the first. Not ruled out for later.

### Option 4: Start every backtest in 2022

Kite lacks 1.7% of the most traded names from December 2021.

**Pros:**

- Nearly free of the bias with no new data.

**Cons:**

- Five years, one regime. And it is true of the 500 most traded only:
  the whole exchange has more dead names in it.

### Option 5: One panel, adjusted to the last day's share basis

What the research build does, and what Kite's candles are.

**Pros:**

- The adjustment is done once, and the replay is as fast as today's.

**Cons:**

- A later split changes an earlier decision through the volume floor
  and the whole-share size. The property this ADR is built on fails.

### Option 6: Adjust every move no price band allows, record or not

**Pros:**

- Catches the capital changes NSE's records miss, with no list to keep.

**Cons:**

- Takes out a real overnight loss of the same size, which is the event
  a test of delisted companies is there to count.

### Option 7: Close a stopped holding at 60 sessions, for good

The first draft's rule.

**Pros:**

- One threshold and one event.

**Cons:**

- Books a loss of half on a halt that ends. FORCEMOT would have been
  closed at Rs 1,676 some weeks before it opened at Rs 4,400. Of the
  187 halts that ended, 95 ended within 124 sessions.

## Implementation Plan

1. **Prerequisites**: ADR-038, Implemented, so that a result on the new
   source is not read through close fills.
2. **Fetch and coverage**, one commit: the three archive paths, the
   pacing, `coverage.csv` and its five states; tested against a fake
   fetch, no network.
3. **Build**, one or two commits: both file formats, the rename links,
   the factors from records, the overrides file, the refusal on an
   incomplete range; tested on small fixture files that hold a rename,
   a split, a bonus, a rights issue, a demerger, a large move with no
   record, a missing day and a delisting.
4. **Candles as of a date**, one commit: the reader that scales a
   company's candles to a date's basis. Its test cuts a fixture store
   at a date, extends another past it with a later split, and asks for
   the same candles from both.
5. **`--source nse`** in the harness, one commit: the instruments of a
   date, the series in force, holdings that follow their company and
   change quantity on an ex-date, the fields in the summary. Its test
   is the property itself: the two fixture stores of step 4 replay to
   the same decisions, holdings, cash and equity up to the cut.
6. **The stopped-trading event**, one commit: the write-down, the
   return to trading, the write-off, `closures.csv`; tested at a
   recovery of 0, of a half and of 1, and on a halt that ends before
   and after the 250th session.
7. **Docs**: `ONBOARDING.md`, `.env.example`, `.gitignore`.
8. **Validation before Implemented**, in three separate checks. Suite
   green and `uv run ty check` clean throughout.
   - **The data.** `coverage.csv` holds only `session` and `holiday`
     from 2010-01-04 to 2026-12-23, and 4,212 sessions. The build
     counts 3,939 symbols, 3,507 companies and 432 rename links for
     that range, as the research build's `gate1_from_2010.log` does.
     `check` lists every factor beside the move it explains, every
     record not seen in the price, and every unexplained move with
     Kite's return for the day where the cache has one. The owner
     reads the unexplained list.
   - **The engine, on the same candles.** A store exported from the
     Kite cache, with no factors and no renames, replayed under
     `--source nse`, makes the trades `--source kite` makes over the
     same range. This tests the new path and nothing about the data.
   - **The differences, explained.** One variant from December 2021,
     where Kite lacks 1.7% of the names, replayed on both sources. Each
     differing trade is put down to a company Kite lacks, a factor, a
     move left in the price, a stopped holding or a series. What is
     left unexplained is listed in this ADR. Agreement to rounding is
     not asked for.

   The owner's Kite cache holds few names before 2024-12-23, so the
   comparison with Kite reaches as far back as the cache does. The
   regime index comes from that cache, which starts in September 2021:
   a replay from before July 2022 needs the index warmed further back
   (ADR-038's `warm --index`), and ADR-041 before it can cross the thin
   dates of 2014-2015 and 2019-2020.

## References

- ADR-023 (the harness, and the note this replaces), ADR-034 (the `BZ`
  rule), ADR-035 (the tunnel), ADR-038 (fills, marks and the summary's
  fields), ADR-040 (charges), ADR-044 (the most-traded rule)
- NSE archives: `https://nsearchives.nseindia.com/content/cm/` and
  `/content/historical/EQUITIES/` (the daily price files, new and old
  format), `/archives/equities/bhavcopy/pr/` (the PR bundles),
  `/content/equities/symbolchange.csv`
- The research kit beside this checkout,
  `../stocks-on-the-move-research/`: `REPORT.md` sections 5, 7 and 14;
  `research/fetch_bhav.py`, `fetch_pr.py`, `bhav_parse.py`, `bhav_lib.py`
  and `bhav_store.py` (the build whose parsing and links this ADR
  brings in, and whose adjustment rules it does not),
  `bhav_gate1.py` and `bhav_validate2.py` (its checks);
  `out/survivorship/gate1_from_2010.log`, `store_build.log`,
  `validate2.log` and `validate2_2010_2015.log` (the counts above)

## Notes

**Revised on 2026-12-27 after a review** by another agent, which the
owner passed on. Its six findings, and what was done with each:

1. **A later corporate action changes an earlier decision.** Read in
   `bhav_store.py`: every factor is carried back to the first candle.
   Now the section *Prices as of the replay date* and Option 5.
2. **A real loss can be adjusted away.** Read in the same file, and in
   `store_build.log`: 161 moves adjusted with no record. The first
   draft's Decision asked for a record and its figures came from a
   build that did not. Now *Adjustments need a record* and Option 6.
3. **The stopped-trading rule cannot use today's booking.** The three
   lines the review names were read. FORCEMOT's halt was reproduced
   from the parsed files. Now *A share that stops trading* and
   Option 7.
4. **A missing file passes for a suspension.** Now *One calendar, and a
   refusal*. The review also reports two NSE sessions absent from the
   Kite index calendar. That was not reproduced: the 4,212 sessions
   are all in the research kit's index history, and every session from
   2021-09-14 is in the owner's cache.
5. **The validation did not match the reference.** The first draft gave
   0.031% for the later period; the log says 0.032%, and its population
   is now stated. The research simulator closes a holding with more
   than 60 sessions since its last trade, on a run date, at no cost.
   Validation is now three checks, and none asks for agreement with
   the research build's results.
6. **Series changes, and what a result says of itself.** The 1,336
   changes of 2026 and SHRENIK were reproduced. Now *The replay* and
   *A result says what it was made from*.

What we do not know:

- **How far the faults moved the figures in Context.** Which of the 171
  moves were real losses was not counted: the research store's
  adjustment log is no longer on disk.
- **Why the two sources differ by a point.** Kite's own errors account
  for some of it (HINDPETRO in 2013, and jumps dated 2015-01-01); the
  rest is untraced.
- **Whether NSE's corporate-action records are complete in the early
  years.** The one miss found, a rights issue, is from 2011.
- **How many halts end.** The count of 187 is by ISIN, and a share's
  ISIN changes when its face value does, so it is a floor.

Put to the owner, with the answer this draft assumes:

1. **In the repository, or beside it** (Option 2). Assumed: in the
   repository. The review says the same.
2. **Half as the default recovery.** Assumed: a half, with runs at 0
   and 1 beside any result that matters. The review says the same.
3. **Where the fetch runs from.** Assumed: by hand, away from the
   weekly run and with the tunnel off.
4. **Is a recovery charged?** Assumed: no. Nothing is sold through the
   broker.
5. **60 sessions to write down, 250 to write off.** Assumed as written.
   A halt that ends before the 250th session costs nothing; 49 of the
   187 that ended did so later.
6. **Unexplained moves stay in the price**, and the owner keeps
   `docs/nse-overrides.csv`. Assumed as written.
7. **Kite's share basis is left as it is** under `--source kite`.
   Assumed: yes, and a separate ADR if the owner wants it mended.
