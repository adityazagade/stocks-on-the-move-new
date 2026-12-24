# ADR-039: A backtest universe with the delisted companies, from NSE's daily files

- **Status**: Proposed
- **Date**: 2026-12-24
- **Last Updated**: 2026-12-24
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

NSE does publish what is needed, though not as a constituents list:

- a **daily price file** for every session, with every security that
  traded: symbol, series, open, high, low, close, volume, and since 2011
  the ISIN;
- a **symbol-change list**;
- a **corporate-action file** in each day's "PR" bundle: splits, bonuses,
  consolidations, rights, demergers.

A build from these exists in the research kit outside the repository:
about 4,300 files and 1 GB for the 4,212 sessions from January 2010,
3,507 companies once 432 renames are linked, 849 of them absent from
Kite's list today. Checked against Kite's candles where both have a name:
daily returns differ by more than 2 points on 0.118% of name-days in
2010-2015 and on 0.031% since. Of the 73 one-day moves beyond -20% or
+25% the build leaves in place for 2010-2015, 41 are confirmed by Kite,
30 are in names Kite lacks, and 2 are the build's own: a Rs 360 special
dividend, which is left in the price by design, and one rights issue it
missed.

## Decision

The repository gets its own build of that history, and the harness can
replay over it.

- **A module, `nse_history.py`, with three commands** behind
  `python -m stocks_on_the_move.nse_history`:
  - `fetch --from YYYY-MM-DD`: each session's price file and PR bundle
    from `nsearchives.nseindia.com` into `NSE_FILES_DIR`. Resumable,
    paced, and it asks for nothing it already holds.
  - `build`: one candle file per company under
    `NSE_FILES_DIR/store/`, in the candle cache's columns, and
    `companies.csv`: an id per company, every symbol and series it
    carried with the dates, its first and last session.
  - `check`: every adjustment factor beside the overnight move it
    explains; the large moves left unadjusted, to be read; and, against
    the Kite cache, the share of name-days that differ.
- **`NSE_FILES_DIR`**, a new setting, default `.cache_nse`, git-ignored.
  It is a cache: everything in it can be fetched and built again.
- **Kept**: the main board's equity series, `EQ`, `BE` and `BZ`. Left
  out: funds and ETFs, the SME platform, debt, rights entitlements.
- **Adjusted**: splits, bonuses, consolidations and rights issues from
  NSE's records, each checked against the price move it should explain.
  A move beyond any price band that sits beside a scheme, demerger or
  capital-reduction record is adjusted by its own overnight ratio.
  Dividends are left in the price.
- **`backtest run --source nse`**; the default stays `kite`. With `nse`:
  - the instruments on a run date are the companies that traded in the
    five sessions before it, each under the symbol and series it had
    then, so the `BZ` rule (ADR-034) applies on the dates it applied;
  - the universe is all of them. NSE's files carry no index membership:
    a NIFTY 500 of the past cannot be rebuilt from either source, and the
    most-traded rule of ADR-044 is the point-in-time way to narrow it;
  - a holding follows its company through a rename or a change of
    series, as the shares in a demat account do;
  - a holding with no trade for 60 sessions is closed at half its last
    close and booked with the reason `stopped_trading`.
    `--stopped-recovery` takes 0 to 1, and the summary lists every such
    closure, so the two bounds are one more run each;
  - the regime index still comes from the Kite cache. The price files
    hold no index.
- **Never part of a run.** `fetch` is run by hand. Nothing in the weekly
  run imports the module.

## Consequences

### Positive

- A test before 2022, or one on the whole exchange, stops being a test
  of the companies that happened to survive.
- The evidence for a universe or sizing decision can be made, and made
  again, from the repository.
- ADR-023's note on a name whose candles end, "stays held with no price
  ... a total loss", is replaced under `--source nse` by a stated rule
  with a dial.

### Negative

- The largest piece of new code since the harness: the fetch, three file
  layouts, the rename links, the corporate-action reader, the tests'
  fixture files.
- NSE's archive has changed its paths and its file format inside the
  period, and may again. The builder reads two formats today.
- The two sources do not agree. On the same surviving companies a fully
  invested variant makes about a point a year less on NSE's files than
  on Kite's, and on the whole exchange the gap is 3.5 points that nobody
  has traced. A result has to name its source.
- What a share is worth when it stops trading cannot be known in
  advance. Over 2011-2015 a fully invested variant on the whole exchange
  made, on Rs 1 lakh, 13.8% a year with such shares worth nothing and
  19.1% with them at their last price.
- The build starts in January 2010. Earlier files were not tried.
- About 1 GB on disk, and some 8,600 requests to NSE's archive for the
  first fetch.

### Neutral

- The live run, the candle cache and the golden files are not touched.
- The store has its own ids. A Kite token is never needed for a company
  Kite does not list.

## Alternatives Considered

### Option 1: Status quo, today's list over the whole range

**Pros:**

- No new code and no new data.

**Cons:**

- Overstates a 2016-2026 result by up to 4 points a year and a 2011-2015
  one by 6 to 7, differently for each variant.

### Option 2: Keep the build in the research kit; the harness only reads its store

**Pros:**

- Far less code in the repository.

**Cons:**

- The repository would decide on a store it cannot rebuild or test, made
  by scripts no ADR governs.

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

## Implementation Plan

1. **Prerequisite**: ADR-038, so that a result on the new source is not
   read through close fills.
2. **Fetch**, one commit: the three archive paths, the pacing, the
   status file; tested against a fake fetch, no network.
3. **Build and check**, one or two commits: parsing both file formats,
   the rename links, the adjustments, the store; tested on small fixture
   files that hold a rename, a split, a bonus, a demerger, a suspension
   and a delisting.
4. **`--source nse`** in the harness, one commit: the as-of instrument
   list, holdings that follow their company, the stopped-trading rule.
5. **Docs**: `ONBOARDING.md`, `.env.example`, `.gitignore`.
6. **Validation before Implemented.** Suite green, `uv run ty check`
   clean. The owner's build reproduces the research build's counts for
   the same end date, and `check` reports no more disagreement with Kite
   than the figures in Context. One variant replayed on this build and
   on the research build agrees to rounding. The regime index comes from
   the Kite cache, which starts in September 2021: a replay from before
   July 2022 needs the index warmed further back (ADR-038's
   `warm --index`), and ADR-041 before it can cross the thin dates of
   2014-2015 and 2019-2020.

## References

- ADR-023 (the harness, and the note this replaces), ADR-034 (the `BZ`
  rule), ADR-038 (fills and marks), ADR-044 (the most-traded rule)
- NSE archives: `https://nsearchives.nseindia.com/content/cm/` and
  `/content/historical/EQUITIES/` (the daily price files, new and old
  format), `/archives/equities/bhavcopy/pr/` (the PR bundles),
  `/content/equities/symbolchange.csv`
- The research kit beside this checkout,
  `../stocks-on-the-move-research/`: `REPORT.md` sections 5, 7 and 14;
  `research/fetch_bhav.py`, `fetch_pr.py`, `bhav_parse.py`, `bhav_lib.py`
  and `bhav_store.py` (the build this ADR would bring in),
  `bhav_gate1.py` and `bhav_validate2.py` (its checks)

## Notes

What we do not know:

- **Why the two sources differ by a point.** Kite's own errors account
  for some of it (HINDPETRO in 2013, and jumps dated 2015-01-01); the
  rest is untraced.
- **Whether NSE's corporate-action records are complete in the early
  years.** The one miss found, a rights issue, is from 2011.

Put to the owner:

1. **In the repository, or beside it** (Option 2).
2. **Half as the default recovery** for a share that stops trading. It
   is the middle of two bounds, not a measurement.
3. **Where the fetch runs from.** The weekly run reads the price-band
   file from the same host (ADR-034). A long download from the address
   registered for orders (ADR-035) risks that host slowing it down on a
   Wednesday; the fetch is better run with the tunnel off.
