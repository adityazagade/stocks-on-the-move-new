# ADR-039: A backtest universe with the delisted companies, from NSE's daily files

- **Status**: Implemented
- **Date**: 2026-12-24
- **Last Updated**: 2026-12-29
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
kit that has seven faults, found in review and set out below. The
direction is not in doubt; the sizes are to be measured again on the
build this ADR decides.

NSE does publish what is needed, though not as a constituents list:

- a **daily price file** for every session, with every security that
  traded: symbol, series, open, high, low, close, volume, and since 2011
  the ISIN;
- a **symbol-change list**;
- a **corporate-action file** in each day's "PR" bundle: splits, bonuses,
  consolidations, rights, demergers;
- the **NIFTY 50's own row**, in the same bundle: the day's open, high,
  low and close of the index the regime rule reads.

The research build read about 4,300 price files, 0.4 GB, and two small
files from each day's bundle, for the 4,212 sessions from 2010-01-04
to 2026-12-23: 3,939 symbols, 3,507 companies
once 432 renames are linked, 849 of them absent from Kite's list. Its
store leaves out the 236 symbols under which rights entitlements trade
for a few days: 3,703 symbols, 3,271 companies, 613 of them absent from
the Kite panel.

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

4. **Who a company is depends on the store's last day.** A rename that
   NSE's list lacks is linked by ISIN only when the old symbol stopped
   more than 30 days before the store ends. PHILIPCARB last traded on
   2022-01-12 and PCBL began the next day with the same ISIN. A store
   that ends on 2022-01-14 holds two companies; one that ends on
   2022-02-18 holds one, with one price history.
5. **A rights issue is read from half a record.** NSE's record gives
   the ratio and the premium, as in `RIGHTS 50:189 @PRM RS152` for
   UGROCAP. The price paid is the premium and the face value, which
   the record lacks. The build guesses a face value between Rs 1 and
   Rs 10 and lets the price move decide.

6. **Whether a symbol is a fund depends on later files.** Its parser
   drops a symbol's whole history once any file shows it under a
   fund's ISIN, one that begins `INF`. The files carry no ISIN before
   2011-06-22. Read alone, the file of 2010-05-16, a Sunday session
   for gold funds, keeps 7 securities; read with the files of 2011 it
   keeps none. Of the 1,585 symbols in the kept series before that
   date, 32 are funds by a later file. Two more, FTCPOF3YDV and
   FTCPOF3YGR, stopped trading in May 2010 and never carry an ISIN;
   they are named like two of the 32, and the parser keeps them as
   companies.
7. **It drops a rights entitlement by the length of its life**: a
   symbol ending in `-RE` with fewer than 90 rows in the whole store.
   None of the 236 has more than 18, but the test reads the store's
   end.

**Facts of the files the earlier drafts passed over:**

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
- **A record can fall on a day its company does not trade.** Ten
  recorded splits and bonuses do. ABMINTLTD's bonus of 5:1 is recorded
  for 2017-03-15, and the share next traded on 2017-03-16.
- **Records share a date.** A split and a bonus 72 times. Once a bonus
  and a demerger: AHLEAST on 2022-10-06, with a bonus of 1:2. Its last
  close of Rs 350.35 is Rs 233.57 after the bonus, and it opened at
  Rs 185.00.
- **A record is published ahead, nearly always.** Of 1,462 recorded
  splits, bonuses and consolidations, 1,457 are in a bundle dated
  before the ex-date and 5 first in the bundle of the ex-date itself.
  Of 341 rights records 3 are first in that bundle; of 351 scheme
  records 3, and 1 later still.
- **The last close and the day's price can be on two bases.**
  SHAKTIPUMP closed at Rs 4,724.30 on 2024-11-22 and traded at one
  price, Rs 826.75, on 2024-11-25, the ex-date of a 5:1 bonus. Against
  the close as printed that is a fall, and the replay's locked-day
  rule refuses a sale. Against Rs 787.38, the same close after the
  bonus, it is a rise of 5%, and the rule refuses a purchase.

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

So what the store holds for a session is made from the files of that
session and of earlier ones, and from tables kept in the repository. No
rule reads the length of a company's life, its last session, or what a
later file says of its symbol.

### The module

`nse_history.py`, with three commands behind
`python -m stocks_on_the_move.nse_history`:

- **`fetch --from YYYY-MM-DD`**: each day's price file and PR bundle
  from `nsearchives.nseindia.com` into `NSE_FILES_DIR`. One request at
  a time, paced, resumable, and it asks for nothing it already holds.
  It asks for every calendar day: the exchange has held sessions on
  weekends. It records whether the archive said it has no such file
  or the request failed. It keeps each bundle whole, and a copy of
  the symbol-change list.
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
- **`factors.csv`**: one row per action: company, ex-date, the session
  it took effect, its count, rights and scheme factors, the records
  it was read from, and the open and last close it was tested on.
- **`companies.csv`**: an id per company, every symbol and series it
  carried with the dates, its first and last session.
- **`index.csv`**: the NIFTY 50's open, high, low and close for each
  session, from the bundle's own row, with the name it carried.
- **`coverage.csv`**: one row per day asked for, with what was found.
- **Kept**: the main board's equity series, `EQ`, `BE` and `BZ`. Left
  out: funds and ETFs, the SME platform, debt, rights entitlements.
- **Each row is classed by itself.** A fund's unit by its own ISIN,
  which begins `INF`. A rights entitlement by its symbol, which ends
  in `-RE`, or in `-RE` and a number. A row with no ISIN is kept.
- **Before 2011-06-22 the files carry no ISIN**, and a symbol is a
  fund's when `docs/nse-funds-before-isin.csv` names it, each row
  with its source: for 32 symbols the first file that shows it under
  a fund's ISIN. The table is fixed in the repository, so a longer
  store classes those days as a shorter one does.
- **85 symbols of those days never carry an ISIN**: they stopped
  trading before the files had one. `check` lists them. They are
  companies unless the table says otherwise, and FTCPOF3YDV and
  FTCPOF3YGR go into it once a source for them is found.

### A company is who it was known to be

A company gets its id on the first session of its first symbol, and
keeps it. A link is an event with a date: **the first session on which
everything it rests on has happened.** No file of a later day is read
to make it, and none unmakes it.

- **From NSE's symbol-change list.** In force on the first session by
  which the row's date has come, the new symbol has traded, and the
  old symbol is absent from the day's file. The old symbol's last
  session must lie within the 250 before the new one's first.
- **From the ISIN.** In force on the first session of a new symbol,
  when another symbol carried the same ISIN on its last session, that
  session was among the 250 before, and the other symbol does not
  trade that day. PHILIPCARB and PCBL link on 2022-01-13, wherever the
  store ends.
- **From the issuer's part of the ISIN**, its first nine characters,
  by the same test with ten sessions in place of 250: a rename that
  came with a change of face value.
- **Why two windows.** One ISIN is one share, and a row of NSE's
  list names the pair, so a long halt changes nothing. 250 sessions
  is as long as a stopped holding is kept before it is written off;
  it is a constant of the store, whatever `--write-off-after` says.
  A new ISIN under the same issuer means the share itself changed.
  Beyond ten sessions every such pair in the files comes with a
  consolidation, a scheme or a reduction of capital, and the price
  steps with it. Those the owner settles in the overrides table.
- **A symbol that goes on trading is the same company**, whatever its
  ISIN becomes.
- **A symbol that comes back after an absence** is the same company
  under the same issuer's ISIN, and a new company under another's or
  once its company has moved to another symbol. Before 2011 the files
  hold no ISIN, and a symbol is its company unless NSE's list says
  otherwise.
- **Before a link's date the two are two companies.** From it, the
  successor carries the predecessor's candles and its holding.
- **What these rules get wrong** is listed by `check`: a link that
  later files contradict, a change of issuer with no break in
  trading. The owner settles one with a dated row in
  `docs/nse-overrides.csv`, and the link holds from that row's date.

### Adjustments need a record

- **A record is used when a bundle dated before the session it takes
  effect on carries it.** One first published on that session or
  later is listed as late and not applied.
- **The records of one company that take effect on one session are
  one action.** A record repeated for each series, or under another
  wording, counts once.
- **The count factor** of an action is its split or consolidation
  ratio times its bonus ratio. Two different ratios of one kind are a
  conflict, and the action is unresolved.
- **The rights factor** needs the ratio and the price paid, and is
  taken on the last close after the count factor. NSE's record gives
  a premium. The price paid is the premium plus the face value, where
  a bundle dated before the session gives the face value; the bundle
  of 2026-12-22 does, in its market-capitalisation file. Otherwise
  the action is unresolved, and `check` lists it with the factor at a
  face value of Rs 1 and of Rs 10, so that the owner sees which ones
  matter. A price paid at or above that close gives no factor.
- **The scheme factor**, for a scheme, a demerger or a capital
  reduction, is the session's open over the last close after the
  factors before it. The record gives no ratio. A replay applies it
  only when the open is more than 10% below that close. A smaller
  fall is left in the price, as the day's own move would be. A rise
  is unresolved: shares were cancelled, and the record does not say
  how many.
- **The 10% is a setting of the replay, not of the store.** The store
  keeps the ratio at the open for every scheme record. `--scheme-fall`
  takes a percentage, default 10, or `off`, which pays for no scheme
  and leaves every fall in the price. Runs at 3 and at `off` say how
  much rests on the choice.
- **The count factor is tested at the session's open.** The open over
  the last close must lie within 20% of the factor, the widest daily
  band, and nearer to the factor than to 1. Without the second half a
  bonus of 1:10 passes on any quiet morning. Where a scheme record
  shares the session only a higher open fails: the open then holds
  the scheme's fall as well. An action that fails is listed as
  unresolved, and nothing of it is applied.
- **The rights factor has no such test.** It lies too near 1 for an
  open to tell it from the day's own move. It rests on the record.
- **A record given a new date.** Where the bundles carry two records
  of one company, of one kind and ratio, with ex-dates within 60 days
  of each other, the one first published later stands. Published
  before the other's session, it withdraws the other. Published after
  the other took effect, it is a repeat: listed, not applied. For a
  scheme the kind alone is compared.
- **A record with a record date and no ex-date** is dated by its
  record date, where it gives a split, a consolidation or a bonus
  and nothing else. It then waits and is tested as any record: it
  takes effect at the open of its company's first session on or
  after that date, and one that fails the count test is unresolved.
  A scheme that shares its session excuses no part of that test. A
  rights issue or a scheme with no ex-date makes no action, alone
  or beside a ratio: nothing at the open tests it. Nor does a record
  with a book closure and no record date. NSE's own record of the
  same under an ex-date within 60 days stands in its place while
  it waits, whichever was published first: the one with no ex-date
  is then noted and makes no action. Once either has taken effect
  the other makes none. After NSE's ex-date has failed its test, a
  record date published later is tried.
- **A record is not dropped for leaving the bundles.** The bundles
  carry a record for some days and then stop, whether or not it holds.
- **Nothing else.** A large move with no record stays in the price,
  whatever its size, and `check` lists it as unexplained.
- **`docs/nse-overrides.csv`**, in the repository and empty at first:
  what the owner has checked against a source. A factor NSE's records
  miss, the price paid in a rights issue, a late record, the true
  date of one that failed its test, a link, the index's prices for
  a session whose bundle the archive lacks. Each row names its
  source.
- **A record of the owner's** is the row for three of those: the
  factor NSE's records miss, the late record and the true date. It
  is written in the wording NSE's record would carry. It takes
  effect at the open of its date and on no later session, and is
  put to the count test as any record. On that session its ratio
  stands over NSE's ratios of its kind, where two would be a
  conflict. A record of NSE's that says the same within 60 days,
  for that date or another, makes no action, whether or not the
  owner's then makes one.
- **Dividends** are left in the price.
- **No factor is read from a close, or from a later session.**

### When an action takes effect

- **On the first session, on or after the ex-date, on which the
  company trades.** For a record dated by its record date, on or
  after that date. Until then nothing changes: not the count of a
  holding, not its mark at the last close, not a candle. A store that
  ends inside that wait holds the record and applies nothing.
- **At that session's open, before a run of that session.** A
  replay's decision reads the run date's open (ADR-038): it is the
  quote behind the equity and the cash test. An action is established
  from the same open, so the run sees one basis throughout: the
  earlier candles scaled, the new count, the cash, and the open as
  its quote. It reads no more of its own date than ADR-038 lets it.
- **The run date's close and volume still change no decision and no
  fill of that date**, the test ADR-038 set.

### Prices as of the replay date

- **On a run date the rules see candles on that date's share basis.**
  An earlier candle is scaled by the factors that took effect after
  it, up to the run date and no further. Volumes are scaled the other
  way, by the count factor alone: a rights issue or a demerger leaves
  the number of shares a holder has as it was.
- **Every price a session compares is on that session's basis.** The
  last close that marks a holding, the previous close of the
  locked-day test, the candles of the gap filter and of the trailing
  stop. On SHAKTIPUMP's ex-date the locked-day test reads Rs 787.38,
  refuses a purchase and fills a sale.
- **A one-price session whose factor comes from its own open** shows
  no direction: the open is the rebased close by construction. No
  order in that company fills that session; it is refused as
  `locked`.
- **A holding marked at its last close is on that close's basis.** No
  factor takes effect on a session without a trade, so the count and
  the close never part.
- **The rupee turnover behind the slippage tier** is read from the
  candles as printed.
- **Nothing else needs rebasing.** The ledgers keep the prices of their
  own dates, the state file keeps only the last resize date, and no
  report pairs a sale with its purchase.

### What a holder receives

It goes to the shares held at the last close before the action's
session, and to no others. A share bought on that session gets nothing.

- **The count first.** The shares held are divided by the count factor
  and rounded down. The fraction of a new share is paid in cash, at
  the last close times the count factor.
- **Then cash on each share of the new count**: the last close on the
  new basis, less that close times the rights and scheme factors. For
  AHLEAST that is three shares for every two held, and Rs 48.57 on
  each: Rs 233.57 less the open of Rs 185.00.
- **Both are in place before the session's run.** The run sees the new
  count and can sell it. The cash is in its equity, which sizes every
  position, and in that day's mark.
- **The cash cannot be spent until the next session.** Nothing was
  sold that morning to produce it. On the action's session the
  replay's executor refuses a purchase that would need it, as
  `unsettled`.
- **It is told apart from the proceeds of sales.** It enters the
  replay's cash ledger and never the trades ledger, and `summary.json`
  totals the cash a replay received other than from a sale, by kind:
  rights, schemes, fractions of a share, recoveries.
- **What that assumes.** That a rights entitlement is sold at its
  theoretical value, and the shares of a demerged company at the fall
  they caused. Neither sale is charged.
- **And that new shares can be sold at once.** They cannot. A bonus
  share is credited and cleared for trading some days after the
  record date: two working days for issues announced from 2024-10-01,
  under SEBI's circular of 2024-09-16, and more before. The replay
  lets the whole new count be sold from the action's session. The
  summary counts the sales that sold more than the old count within
  seven sessions of a split or bonus, and their value.

### One calendar, and a refusal

- **A session is a day with both**: a price file that holds a row the
  store keeps, and a bundle that holds the NIFTY 50's row. The row is
  known by one of three names, S&P CNX Nifty, CNX Nifty and Nifty 50,
  and a bundle must hold exactly one of them. The same row twice,
  equal in every column, is one row.
- **A bundle is a day's only if its files are named for that day.**
  NSE's archive holds another day's bundle under two dates. Such a
  bundle is not read for the day it stands under, and that day is
  what it would be had the archive held none: a holiday without a
  price file, `missing` with one. A session whose records or face
  values are named for another day is `unreadable`.
- **Where the archive holds no bundle of the day's own**, a row of
  `docs/nse-overrides.csv` may give the NIFTY 50's open, high, low
  and close, with its source. With a price file the day is then a
  session, and `coverage.csv` says `owner_index`. No record is read
  for it. The row is never used beside a bundle's own row, nor
  where a request failed or its answer is too recent to stand.
  2018-01-02 is such a day, and its row is from NSE's index file.
- **`coverage.csv` gives each day one of four states**: `session`;
  `holiday`, when it has neither; `missing`, when it has one without
  the other or a request failed; `unreadable`. It says what was found
  of each file, so that the reason can be read.
- **`build` refuses** a range that holds a day in any state but
  `session` or `holiday`, and names the days. `backtest run` refuses
  the same over its own range, warm-up included. So no replay reads
  an index with a hole in it.
- **`--allow-gaps`** on either goes ahead, and the summary says which
  days were missing.
- **Kite's index is the independent witness.** `check` compares the
  store's sessions and index closes with the Kite cache's index
  candles on every day both hold, and lists a session one of them
  lacks and a close that differs.
- **Six paise are allowed between the two closes.** The index passes
  when four things hold. Every session of the store has Kite's
  candle, and Kite has none on another day of the store. No close of
  Kite's is more than six paise from the store's. And the regime
  reads the same on both: on no session is the close above the
  average of the 200 closes that end with it in one and not in the
  other. A close that differs within the six paise is listed all the
  same. A session on which the regime reads otherwise fails the
  check, however near the two closes are.
- **`backtest warm --index-only` fetches Kite's index and no share.**
  It asks for the regime index as far back as `--history-days`
  reaches, and merges the answer into the cache's file of it as
  `warm` always merges. Every other file of the cache stays as it
  is. The owner runs it, and it logs in to Kite as `warm` does.
- **`check` lists every run of three or more weekday holidays.**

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
  live run knows. The `BZ` rule (ADR-034) reads that series. Of the
  run date's row a decision reads this, the open, and whether the
  company trades, and nothing else.
- **A holding follows its company** through a rename or a change of
  series, as the shares in a demat account do.
- **The regime index is NSE's own**, from `index.csv`. The regime rule
  reads its closes. A replay under `--source nse` reads nothing from
  the Kite cache.
- **The sessions of the replay are the store's.**

### A share that stops trading

No order can be filled without a candle, so this is not a trade. The
harness books it itself, and only under `--source nse`. Both thresholds
count completed sessions, and both act at a close. They are 60 and 250
unless `--write-down-after` and `--write-off-after` say otherwise; a
run at 125 and 500 beside the default says how much rests on them.

- **Until 60 sessions have passed without a trade** the holding is
  marked at its last close, as ADR-038 marks it today. An exit the run
  forms for it is refused as `no_price`.
- **At the close of the 60th it is written down**: marked at its last
  close times `--stopped-recovery`, a number from 0 to 1, default 0.5.
  It stays in the portfolio and no cash moves. From the next session
  the run's own equity, which sizes the other positions, uses the
  same mark.
- **If it trades again on or before the 250th session** the write-down
  ends. It is marked at the market and the rules apply to it as to any
  holding. FORCEMOT is this case.
- **At the close of the 250th it is written off.** The holding leaves
  the portfolio and its written-down value enters cash, which a run
  can spend from the next session. No charge is booked: nothing was
  sold through the broker. With a recovery of 0 the holding goes and
  no cash comes.
- **A write-off stands.** If the company trades again later it is a
  candidate like any other.
- **A record that falls inside a halt waits** for the first session of
  trading, as any record does. The mark keeps the old count and the
  old close together. If the holding is written off first, the record
  never reaches it.
- **Where it shows.** A row in `closures.csv` for each write-down, each
  return to trading and each write-off. `trades.csv` holds none of
  them, and the trade count does not include them. `summary.json` gains
  the count, the value written off and the value recovered.
- **The half is an assumption**, not a measurement. Runs at 0 and at 1
  give the two bounds.

### The account between two runs

Today the replay holds positions and cash still from one run date to
the next, and marks them each day. Under `--source nse` they can change
on any session: a new share count, cash for a rights issue or a
demerger, a write-down, a write-off.

- **The harness walks the sessions between two runs in order** and
  applies each session's events to the replay's own portfolio and
  cash: an action at the open, a write-down or a write-off at the
  close.
- **The daily marks read the account of their own session.**
- **A new count is written to the replay's portfolio file; cash goes
  into the replay's cash ledger**, as a row whose note names the
  event. The next run rebuilds the same cash from the two ledgers, as
  every run does.
- **None of it enters the trades ledger.** So the reading of the day's
  booked sales (ADR-040, ADR-048) cannot take a write-off or a credit
  for a sale: no DP charge, and no bar on a purchase.
- **It is not money the owner put in.** The return is measured from
  the starting cash, and counts these rows as the gain or loss they
  are.
- **`events.csv`** lists each one with its session, company, kind,
  share count before and after, and cash.

### A result says what it was made from

- **`manifest.json` in the store** holds a digest of each company's
  candle file, of `companies.csv` with its links and series, of
  `factors.csv`, of `docs/nse-overrides.csv`, of `coverage.csv`, of the
  copy of the symbol-change list, and the builder's version. Changing
  one candle changes it.
- **The fields ADR-038 writes into every summary** (`fill`, `locked`,
  `slippage`, `charges` and the rest) gain `source`, `kite` or `nse`.
  A summary without the field is `kite`.
- **Under `nse` they also gain** `store`, the last session it holds and
  the digest of its manifest; `stopped_recovery`, `write_down_after`
  and `write_off_after`; `scheme_fall`; and `gaps`, whether
  `--allow-gaps` was needed.
- **Both comparisons learn the new fields**: `backtest compare`, and
  the console's own list in `ui/research.py`, which ADR-031 keeps
  apart from the harness.
- **A summary counts what the rules left in the price**: the holdings
  that were held through an unresolved or a late action of their
  company. `events.csv` lists each, so that a result resting on one
  can be seen to.

## Consequences

### Positive

- A test before 2022, or one on the whole exchange, stops being a test
  of the companies that happened to survive.
- No decision of the past is made with knowledge of a later split, and
  a test in the suite holds that.
- A real loss stays a loss: nothing is adjusted without a record.
- A missing file stops a build instead of passing for a quiet day.
- Who a company is on a date does not depend on where the store ends.
- A trade on an ex-date neither makes nor loses the holder's due.
- Every factor takes effect by one rule of timing, and every price a
  session compares is on one basis.
- A replay on the new source needs nothing from Kite: not the
  candles, not the instrument list, not the index. Its range is the
  store's, from late 2010 once the regime has its 200 sessions.
- Each assumption with a number in it is a setting, and the runs that
  bound it are part of the validation.
- ADR-023's note on a name whose candles end, "stays held with no price
  ... a total loss", is replaced under `--source nse` by a stated rule
  with a dial, and a halt that ends is no longer booked as a loss.

### Negative

- The largest piece of new code since the harness: the fetch, three file
  layouts, the dated links, the corporate-action reader, the as-of
  reader, the walk of the account between runs, the stopped-trading
  event, the tests' fixture files.
- **More is left for the owner to settle by hand.** Of 1,146 recorded
  splits, bonuses and consolidations that the parsed files can test,
  1,080 pass at their own session's open and 66 do not; 3 more give
  two ratios of one kind. Of 341 rights records, how many give a
  price paid is not counted. Twelve records are late: 5 splits or
  bonuses, 3 rights issues, 4 schemes. Each of these stays in the
  price until a row in the overrides file names a source.
- **A new share is sold before it could be.** The size of that is not
  measured here; each replay counts its own cases.
- **Cash for a demerger is not the shares.** The holder of the parent
  no longer follows the company that left.
- **It errs the other way.** An unrecorded split now stays in the price
  as a fall of half, and the gap rule and the trailing stop will act
  on it. The 171 moves the research build adjusted without a record on
  the day are the candidates. Each has to be read, and the real ones
  entered in `docs/nse-overrides.csv`.
- **The figures in Context cannot be reproduced to rounding.** The new
  build differs from the research build on purpose, in most of its
  rules.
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
- About 2 GB on disk, most of it the bundles kept whole, and some
  12,400 requests to NSE's archive for the first fetch, most of them
  for days with no file.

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
  by scripts no ADR governs. The faults in Context were found in such
  scripts.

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

### Option 8: Let an action take effect after its session's run

The run decides on the old basis, and the count and the candles change
after that morning's orders.

**Pros:**

- A run would know nothing that a decision made the evening before
  could not.

**Cons:**

- The replay has no such run. It quotes every name at the run date's
  open, so the run would hold the old count at the new price, and its
  equity, which sizes every other position, would be wrong by the
  factor.
- An order sized on the old basis fills on the new one.

## Implementation Plan

1. **Prerequisites**: ADR-038, Implemented, so that a result on the new
   source is not read through close fills.
2. **Fetch and coverage**, one commit: the three archive paths, the
   pacing, `coverage.csv` and its four states; tested against a fake
   fetch, no network.
3. **Build**, two or three commits: both file formats, the dated links,
   the actions from records, the two tables in `docs/`, the manifest,
   the refusal on an incomplete range. Tested on small fixture files
   that hold:
   - a rename on NSE's list, a rename by ISIN, a symbol used again, a
     change of ISIN;
   - a fund before the files carry an ISIN and after, and a rights
     entitlement;
   - a split, a bonus, a split and a bonus on one date, two ratios of
     one kind on one date;
   - a rights issue with its price and one without;
   - a demerger, a bonus and a demerger on one date with AHLEAST's
     prices, a fall of less than 10% beside a scheme record;
   - a record on a day its company does not trade, a record first
     published on its ex-date, a record whose move falls a day late;
   - a large move with no record, a missing day and a delisting;
   - the index row under each of its three names, a bundle with no
     such row and a bundle with two.

   Changing one candle changes the manifest's digest.
4. **Candles as of a date**, one commit: the reader that scales a
   company's candles to a date's basis. Its test cuts the fixture
   store at every one of its sessions and asks each cut for the
   companies, the sessions and the candles of the days it holds: all
   agree with the whole store. That covers a later split, a rename 1,
   5 and 11 sessions before the cut, a record waiting for its
   company's next trade, and the day the files begin to carry an
   ISIN.
5. **`--source nse`** in the harness, one commit: the instruments of a
   date, the series in force, holdings that follow their company, the
   fields in the summary, and both comparisons. Its test is the
   property itself: every cut of step 4 replays to the decisions,
   holdings, cash and equity of the whole store, up to its cut.
6. **The account between two runs**, one or two commits: the walk, what
   a holder receives, the write-down, the return to trading, the
   write-off, `events.csv` and `closures.csv`. Tested on:
   - a whole sale, a part sale and a purchase on an action's session:
     the holder of the last close keeps the due, and the purchase is
     credited nothing;
   - a bonus and a demerger on one session: the count first, then
     cash on the rebased close, and no value made or lost;
   - a record on a day without a trade: a store cut on the ex-date
     and one that goes on give the same count and equity up to the
     cut;
   - SHAKTIPUMP's prices: on a one-price session after a bonus a
     purchase is refused as locked and a sale fills;
   - a one-price session whose factor comes from its open: neither
     side fills;
   - a record inside a halt, and a holding written off before it;
   - a capital change between two weekly runs, after which the daily
     equity and the next run's cash agree;
   - the cash of a demerger: in the equity of its session's run, not
     spendable by it, where a purchase that needs it is refused as
     `unsettled`, and spendable the session after;
   - a fall of 5% beside a scheme record, paid for at `--scheme-fall 3`
     and not at the default, and nothing paid at `off`;
   - a sale of more than the old count within seven sessions of a
     bonus, which the summary counts;
   - a recovery of 0, of a half and of 1;
   - trading that resumes on the 250th session, which is not written
     off, and on the 251st, which is; the same at other thresholds.
7. **Docs**: `ONBOARDING.md`, `.env.example`, `.gitignore`.
8. **Validation before Implemented**, in five separate checks. Suite
   green and `uv run ty check` clean throughout.
   - **The index, before anything rests on it.** Each of the 4,212
     sessions has exactly one index row, under one of the three names.
     Its close is within six paise of Kite's on every session, it is
     above its 200-session average in both or in neither, and the
     two calendars agree. The owner warms the cache's index back to
     2010 for this, once, with `warm --index-only`.
   - **The data.** `coverage.csv` holds only `session` and `holiday`
     from 2010-01-04 to 2026-12-23, and 4,212 sessions. The files as
     parsed hold 3,939 symbols; the store, without the 236 symbols of
     rights entitlements, holds 3,703. A symbol the new rule classes
     otherwise than the research parser, fund or share, is listed.
     The research build links them
     into 3,271 companies with 432 links. The new rules may link
     otherwise: each company or link that differs is listed with its
     reason. `check` lists every factor beside the move it explains,
     every unresolved record, and every unexplained move with Kite's
     return for the day where the cache has one. The owner reads the
     unresolved and the unexplained.
   - **The engine, on the same candles.** A store exported from the
     Kite cache, with no factors and no renames, replayed under
     `--source nse`, makes the trades `--source kite` makes. The
     cache's index is that store's `index.csv`. The companies and the
     range are chosen so that every one trades on every session:
     neither the five-session rule nor the stopped rule can act. This
     tests the new path and nothing about the data.
   - **The differences, explained.** One variant from December 2021,
     where Kite lacks 1.7% of the names, replayed on both sources. Each
     differing trade is put down to a company Kite lacks, a factor, a
     move left in the price, a stopped holding, a link or a series.
     What is left unexplained is listed in this ADR. Agreement to
     rounding is not asked for.

   - **What rests on the assumptions.** One variant, replayed beside
     its default at a recovery of 0 and of 1, at thresholds of 125 and
     500 sessions, and at a scheme fall of 3% and of `off`. The six
     results are recorded in this ADR.

   The owner's Kite cache holds few names before 2024-12-23, so the
   comparison of companies' candles with Kite reaches as far back as
   the cache does. ADR-041 is needed before a replay can cross the
   thin dates of 2014-2015 and 2019-2020.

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
  and `bhav_store.py` (the build whose parsing this ADR brings in,
  and whose links and adjustment rules it does not),
  `bhav_gate1.py` and `bhav_validate2.py` (its checks);
  `out/survivorship/gate1_from_2010.log`, `store_build.log`,
  `validate2.log` and `validate2_2010_2015.log` (the counts above)

## Implementation Status

Accepted by the owner on 2026-12-27, after three reviews and the
owner's answers to the twelve questions in Notes. Implemented on
2026-12-29, on the owner's word: the twelfth part of step 8. All
eight steps are built, and the guard that keeps a replay of one
source from writing over a result of the other. Step 8 built
`check`, with the calendar, the index and ten lists to read, and
`warm --index-only`, with which the owner brought Kite's index into
the cache. Its five checks have run, and *Where step 8 stands* gives
each. The index differs from Kite's on 168 closes, by one to six
paise. The owner allowed six paise on 2026-12-28, with the regime
read on both, and under that rule the index passes. The owner read
the unresolved and the unexplained on 2026-12-29 and gave three rows
for the overrides table: the tenth part. The seventh and eighth
parts were of the store before those rows, and were repeated on the
new one: the eleventh part. The note of a store's summary begins
"Rests on assumptions" where it began "Not validated yet". Four
follow-ups stay open, and none is this ADR's to build: two of
step 6, which *What step 6 leaves open now* names, and two of the
longer index, which *Two things a longer index changes* names. *What
step 8 turned up* lists what the checks found for the owner to read,
DUCON's bonus among it.

**Step 1.** ADR-038 is Implemented.

**Step 2, fetch and coverage.** `nse_history.py` with its `fetch`
command, the setting `NSE_FILES_DIR`, the ignore rule for `.cache_nse/`
and `tests/test_nse_history.py`. Files are kept as
`prices/YYYYMMDD_old.zip`, `prices/YYYYMMDD_new.zip` and
`bundles/YYYYMMDD.zip`, each written under a temporary name and renamed
once every member of the zip reads.

What the build settled that the Decision left open:

- **The day's state is a rule here; what a file holds comes with step
  3.** `day_state` takes what was found of the price file and of the
  bundle and gives one of the four states, tested for all thirty
  pairs. Whether a price file holds a kept row, and how many index
  rows a bundle holds, need the readers of step 3. So `coverage.csv`
  has its writer and no `build` to call it yet.
- **A bundle with more than one index row is `unreadable`.**
- **A "no such file" stands only for a day seven days old when asked.**
  For a younger day it is asked again on the next fetch: a file
  published late must not become a holiday, which `build` would not
  refuse. `--to` defaults to yesterday and refuses today.
- **Both price paths are asked for the 187 days they share**,
  2024-01-01 to 2024-07-05, so that the two formats can be compared
  on real days. The old path is never asked for a later day: it hangs
  there. The first fetch is 12,595 requests, not the 12,400 of
  Consequences.
- **The fetch has its own log**, `fetch_log.csv`, beside the files and
  outside `store/`. When a file came is kept out of `coverage.csv`,
  which the manifest digests.
- **Ten files failing in a row end the fetch**, each after three
  attempts. The same command picks up where it stopped.
- **`fetch --again`** asks once more for every file of its range that
  is not in hand, whatever the archive said before. It is for a day
  whose two files do not agree.
- **The command loads the settings as the others do**, so it is run
  with `--env-file .env`. It reads `NSE_FILES_DIR` and the log level.
  A test holds that the module imports neither the broker nor Kite,
  and that nothing else in the package imports the module.

Checked against the archive on 2026-12-27, in twenty-five requests
over ten days, into a scratch directory:

- A day with no session answers 404 on all three paths, at once.
- The two days on which only gold funds traded, 2010-05-16 and
  2012-11-11, have a price file of 7 and of 14 rows and a bundle with
  no index row. With no kept row the rule calls each a `holiday`.
- Five of six files kept are, byte for byte, the copies the research
  kit holds. The sixth, the old-format price file of 2024-07-05, is a
  different zip of the same CSV: the member's digest is equal and its
  timestamp is two seconds apart. The archive serves more than one
  zip of a file. Nothing may take the digest of a zip; the manifest
  takes it of the store's own files.

Suite: 642 pass, 40 of them new. Twelve faults put into the module one
at a time each fail a test.

Not done: the fetch itself, which is the owner's to run.

**Step 3, first part: the files, read.** The reader of a price file in
either format, the test of whether a row is a company's share, the
reader of the index row, and a `build` command that so far writes two
of the store's files: `coverage.csv` and `index.csv`. The table
`docs/nse-funds-before-isin.csv` is in the repository: 32 symbols,
each with the fund's ISIN and the date of the first file that shows it
under one.

What the build settled:

- **A rights entitlement ends in `-RE` or in `-RE` and a number.** The
  Decision said `-RE` alone. Of the 236 symbols it counted, 45 end in
  `-RE1`, `-RE2` or `-RE3`; with `-RE` alone the store would hold 3,748
  symbols and not the 3,703 of Validation. The sentence in the
  Decision is corrected.
- **Where both formats are held the old one is read**, as the research
  build read them, and the new one where it is alone.
- **A row that closed at zero is passed over**, as in the research
  build.
- **A build that refuses leaves the store as it was.** Its calendar
  goes beside the store, as `coverage-refused.csv`, so that the refusal
  can be read, and it says how far the range is whole.
- **A build is written to a directory of its own and renamed.** No
  file of an earlier build stays among a later one's.
- **`build` takes its range from the fetch log** unless `--from` and
  `--to` say otherwise. With no `--to` it ends the day before the
  first one whose "no such file" came too soon to stand, and says when
  a fetch will settle those days. There is always such a day in the
  week before a fetch.
- **That finding has its own name, `too_recent`**, so the calendar
  says why such a day is missing. The rule of step 2 is now tested for
  all forty-two pairs.

Checked on the research kit's files on 2026-12-27:

- **The reader, over 4,342 price files of 4,214 days.** None is
  unreadable. Its rows are the research parser's rows, 7,022,310 of
  them with entitlements left out by `-RE` alone on both sides, and
  equal in all nine columns. By the corrected rule there are 7,022,020
  rows of 3,703 symbols.
- **What is left out**: 408,884 rows of funds by their ISIN, 8,520 by
  the table, 1,632 of rights entitlements.
- **No symbol shows in two kept series on one day.**
- **Two days hold a price file and no company's row**: 2010-05-16 and
  2012-11-11.
- **The two formats, on the 128 days held in both.** The same rows on
  125. On three days one row differs, in its ISIN alone: CUPID on
  2024-04-04, BDL on 2024-05-24 and KAMOPAINTS on 2024-06-14, each the
  day of a split. The new format carries the new ISIN that day and
  the old format the old one. A symbol that goes on trading is the
  same company whatever its ISIN becomes, so no link moves.
- **`build` over the ten days fetched in step 2**: four sessions and
  six holidays, the two gold-fund days among them, and the four index
  closes equal Kite's.

Suite: 674 pass, 32 of them new. Sixteen more faults put into the
module one at a time each fail a test.

**Step 3, second part: the companies and their links.** The rules of
*A company is who it was known to be*, run session by session, and
the readers of NSE's symbol-change list and of the owner's table.
`build` now writes `companies.csv`, `links.csv` and `link-notes.csv`.
`docs/nse-overrides.csv` is in the repository with its header and no
row.

**The ten sessions were an open question for the owner**, settled
in the fourth part below. The Decision gave all three rules a
window of ten sessions. The research build,
whose 432 links Validation cites, gave the rule of the issuer's part
of the ISIN 45 calendar days. The draft of this ADR lost that
difference. A change of face value usually comes with a halt longer
than ten sessions: of 365 stopped symbols that share an issuer with a
symbol starting within ten sessions, 358 kept their ISIN. Measured on
the research kit's files:

| Window, sessions | Links | Real renames of the research build left out |
|---|---|---|
| 10, as accepted | 407 | 25 |
| 20 | 423 | 9 |
| 35 | 432 | 3 |
| 60 | 447 | 3 |

- **The 25 at ten sessions**: 20 by the issuer's part of the ISIN
  after a halt of 11 to 32 sessions, CASTROL to CASTROLIND and
  TUBEINVEST to TIFIN among them. Two rows of NSE's list at 11 and 12
  sessions with the ISIN unchanged: ANANDAMRUB to BALAXI, SHARRESLTD
  to CREST. Three rows of the list after 264, 509 and 740 sessions:
  NTL to NEUEON, SPENTEX to CLCIND, INDOSOLAR to WAAREEINDO. No window
  reaches those three; they are rows for the overrides table.
- **A wider window also makes links the research build did not**: 3
  at 35 sessions, 18 at 60. Each shares the issuer's part of its ISIN
  with the symbol that stopped. In none of the pairs beyond ten
  sessions was another symbol of the issuer trading that day. Their
  names can be read once the bundles are fetched: each bundle carries
  the security's name.
- **What a missing link costs a replay**: the old symbol reads as a
  share that stopped, to be written down and then off, and the new
  one as a company with no history, not ranked for 127 sessions.
- **What a link costs without its factor.** A new ISIN under the same
  issuer means the share itself changed: a new face value, a
  consolidation, a reduction of capital. The table below counts the
  links a window of 250 sessions would make, by the length of the
  halt. Of 56 by the issuer's part, 42 open more than 20% from the
  old symbol's last close, and 13 of those after a halt of more than
  ten sessions open at about ten times it: SIGNET closed at 6.50 and
  SIGIND opened at 66.00. Linked with no factor, a holding is marked
  at ten times its worth that morning. Not linked, it is written
  down, which errs the other way and by less.
- **The same ISIN carries no such step.** Of 16 such links, 14 open
  within 20% of the last close. The other two follow halts of 170
  and 233 sessions, PERIATEA and TTKHEALTH, with no change in the
  share: the price moved while it did not trade. Seven of the 16 are
  made by neither build at ten sessions: AVANTI to AVANTIFEED,
  LAKSHMIFIN to LFIC, THEBYKE to BYKE and VIPUL to VIPULLTD after 50
  to 56 sessions, and PERIATEA to PKTEA, PILANIINV to PILANIINVS and
  TTKHEALTH to TTKHLTCARE after 170 to 233.

| Sessions from the last trade to the new symbol's first | 1–10 | 11–35 | 36–60 | 61–250 |
|---|---|---|---|---|
| Links from NSE's list | 393 | 2 | 0 | 0 |
| Links by the same ISIN | 8 | 1 | 4 | 3 |
| of which open beyond 20% of the last close | 0 | 0 | 0 | 2 |
| Links by the issuer's part of the ISIN | 6 | 22 | 11 | 17 |
| of which open beyond 20% of the last close | 5 | 15 | 8 | 14 |

- **So the three rules want three windows**, and the one for the
  issuer's part is best chosen once the factors are built. Then each
  such link either has a record whose factor passes its test at the
  open, or is listed. The research kit holds the corporate-action
  file of every session's bundle, so that does not wait for the
  owner's download.
- **Built at ten in this part**, with one constant. The candles
  were not to be built on the links until the owner had chosen.

What the build settled:

- **`links.csv` and `link-notes.csv` are files the Decision did not
  list.** A link is a dated row: date, rule, company, old symbol, new
  symbol, and the id the new symbol had until then where its date
  came late. Rows stand in the order they came into force, so a store
  that ends sooner holds the first rows of a longer one. The notes
  are what `check` will list.
- **`companies.csv` has one row per company, symbol and series**, with
  the first and the last session of that. Ids are given in the order
  of first sessions, and by symbol within a session.
- **A row of NSE's list is judged once**: on the first session, on or
  after its date, on which its new symbol trades. It makes a link or
  the note `list_unmet`. A row naming a symbol that never traded in a
  kept series makes neither.
- **A row whose date comes after the new symbol's first session**
  joins the two companies from that day. The predecessor's id stays,
  and the link names the id taken in. It needs the old symbol to have
  stopped within the list's window before that first session, ten
  sessions in this part and 250 since, and the new symbol to have
  no predecessor yet.
- **"Unless NSE's list says otherwise"**: a symbol back after an
  absence is the company of a list row's old symbol where the row
  fits that day. Otherwise it is tested by its issuer alone, never
  linked to another symbol by ISIN: a second line of an issuer's
  shares misses sessions too.
- **Where the rules cannot say, no link is made**, and a note says
  why. `ambiguous:` and a rule's name: two symbols could be the
  predecessor. `ambiguous:rules`: two rules name two. `contested`: two
  new symbols of one session have the same predecessor. Where the
  list or the same ISIN names one of two the issuer leaves open, that
  one is taken.
- **The other notes**: `returned`, a symbol trades again after its
  company moved to another; `reused`, a symbol is back under another
  issuer's ISIN; `issuer_changed`, the issuer changed with no break
  in trading.
- **A link of the owner's settles it**, whatever the rules would say,
  and takes the predecessor where another new symbol wants it. Two of
  the owner's rows that clash make no link, are noted once, and are
  named by `build` as unused.
- **A row for two symbols that are one company already says
  nothing.** The list's date can come after the same ISIN made the
  link.
- **A file with no ISIN does not wipe the one a symbol had.**
- **A symbol with a row in two kept series on one day makes the day
  unreadable**: a company has one candle a session.
- **The overrides table**: `kind`, `date`, `symbol`, `other`, `value`,
  `source`. `link` makes `other` the company `symbol` goes on as. It
  holds from the first session, on or after its date, on which the
  new symbol trades and the old one does not; `build` names a link
  that never held. `no_link` keeps the rules from linking a pair,
  which the Decision did not name and a link that later files
  contradict needs. A row with no source, a date that does not read
  or a kind this build does not know stops the build.
- **`build` refuses a symbol-change list of fewer than 500 rows that
  read**, and counts the rows that do not. A change in NSE's layout
  would otherwise take every list link away in silence.
- **A fault of step 2, corrected.** Run with `python -m`, as this ADR
  tells the owner to run it, the command printed its warnings and
  errors and none of its other lines: no progress by month, no
  closing report. Its logger was named after `__main__`, outside the
  package's. `fetch` kept and logged every file all the same.

Checked on the research kit's files on 2026-12-27, 4,212 sessions:

- **3,297 companies and 407 links**: 393 from NSE's list, 8 by the
  same ISIN, 6 by the issuer's part of it.
- **NSE's list**: 1,095 lines, of which 11 name one symbol twice and
  1,084 read. 260 are dated before the first session. 405 name two
  symbols that never trade in a kept series, 20 an old symbol that
  never does, one a new symbol that never does. 393 make a link and 5
  a note. None is dropped in silence.
- **Against the research build's 432 links**: 406 are the same pairs.
  Seven of them come into force after the list's date, on the new
  symbol's first session.
- **One link is made here alone**: DTIL to DPTL on 2010-07-26. The
  research build missed it because DTIL is another company's symbol
  from 2015-01-20, which is here the one note `returned`.
- **26 are the research build's alone.** One is its error: it linked
  STAMPEDE to GATECHDVR, where the list renames each line of shares,
  STAMPEDE to GATECH and SCAPDVR to GATECHDVR, as is done here. The
  other 25 are the renames named above.
- **Paths the real files never took**: a row whose date comes late, a
  symbol reused, two candidates, a contest, two rules that disagree,
  a change of issuer with no break, an override. Each rests on a test
  of its own.
- **A store cut at each session of a test history** is the start of
  the longer one in every file: the same ids, the same links on the
  same dates, the same notes.
- **`build` over four of the days fetched in step 2**: two sessions,
  2,662 companies, no link.

Suite: 724 pass, 50 of them new. Thirty-seven faults put into the
rules one at a time each fail a test.

**Step 3, third part: the records and their factors.** The readers of
a bundle's corporate-action file and of its market-capitalisation
file, the wording of a record read into a split, a bonus, a rights
issue or a scheme, and the rules of *Adjustments need a record* and
*When an action takes effect*, run session by session beside the
links. `build` now writes `factors.csv`, `record-notes.csv` and
`records-waiting.csv`.

Still to come in step 3: the candles, the other kinds of row in the
overrides table, and the manifest. The link window was ten
sessions in this part; the figures the owner asked for are at the
end of it.

**What the build settled**, where the Decision left room:

- **`factors.csv` has a status.** A row is an action that reached its
  session. `ok`: its factors are established. Any other is
  unresolved, and nothing of it is to be applied: `count_test`,
  `conflict`, `wording`, `no_premium`, `premium_cut`,
  `no_face_value`, `no_open`. The count factor is written as a
  fraction, 1/5 or 2/3, since a holding is divided by it and rounded
  down. Each record is written with its ex-date and the date of the
  first bundle that carried it.
- **Two files the Decision did not name.** `record-notes.csv`: the
  records that made no action, each dated by the session that settled
  it. `records-waiting.csv`: the records whose company has not traded
  on or after the ex-date when the files end. It is the one file of
  the store that a longer store does not begin with.
- **A record's company is asked on each session**, by the record's
  symbol, and not on the day it was published. By the ex-date the
  company may trade under another symbol, the symbol may not have
  traded yet, or it may be another company's.
- **A premium that ends where NSE's field ends is not taken**
  (`premium_cut`). NSE prints 25 characters of a wording and cuts the
  rest. `RIGHTS 10:21 @ PREM  RS 4` is HCL-INSYS on 2017-10-31: it
  closed at Rs 48.10 and opened at Rs 47.85, which fits a price paid
  near Rs 47 and not one of Rs 6. A ratio cut short fails the count
  test; a premium has no test. 22 rights records fill the field and
  end in a digit, TATAMOTORS's of 2015 among them. Most are whole.
  The file cannot say which.
- **A missing premium is never read as nothing to pay**
  (`no_premium`): nine records. `AT PAR` is read as a premium of
  zero.
- **A record dated before its company's first session makes no
  action** and is noted, `first_session`: there is no earlier candle
  and no holder for it to change. Two in the files, KMSUGAR and
  VASWANI.
- **"Took effect" is read as "was applied".** A record published with
  a new date after the first one failed its test stands, and is
  tested on its own session. Three in the files, each a bonus that
  then passes: RUBYMILLS, SARVESHWAR, KBCGLOBAL. Read the other way
  each would stay in the price as a fall by half or more.
- **Two dates first published in one bundle both stand**: neither is
  the later one. None in the files.
- **A new date that itself comes late still withdraws the old one**,
  and neither is applied. SYMPHONY's split was recorded for
  2012-02-16 and HAL's for 2023-09-29; each took place a session
  earlier, and the bundle of that session moved the date. Both are
  rows for the overrides table.
- **A record under another wording, or under the company's new
  symbol, for the same date is the same record.**
- **"Nearer to the factor than to 1" is by difference**, and an open
  halfway between fails.
- **A split on the session of a rights issue leaves the face value
  unknown** (`no_face_value`): no bundle before it gives the new one.
  None in the files.
- **A wording that reads in part makes its action unresolved**
  (`wording`). One that looks like a change of capital and does not
  read at all is noted as `unread` with what it looked like: a bonus
  of debentures or of another class of share, rights to anything but
  a fully paid share, a split cut before its second number.
- **Plain `MERGER` is not a scheme record**, as in the research
  build: 44 records.
- **Records are read from the rows of the kept series.** NSE repeats
  a record for each series of a symbol. 266 records stand only under
  another series, the SME platform's most of them, and none is a
  main-board company's.
- **The ex-date reads in three formats**: 14/01/2010 until 2025,
  05-05-2016 on 46 rows of April and May 2016, 2026-12-24 since.
- **A record with no ex-date is noted with its record date**
  (`no_ex_date`), and makes no action: the Decision dates an action
  by its ex-date. NSE gives a record date alone where a share is
  suspended for a consolidation or a reduction of capital and trades
  again in its new form, often under a new symbol.
- **A scheme's rise is kept as its ratio, under `ok`.** The Decision
  calls a rise unresolved. The store keeps every ratio and the
  replay pays for a fall alone, so a rise changes nothing; `check`
  is to list it. A later step that reads `ok` as "apply the ratio"
  would be wrong for a rise.
- **A session's bundle with no corporate-action file is unreadable**,
  and so is a row with fewer cells than the header. An empty file is
  no records, with a warning and a note, `no_records`: NSE's file of
  2022-01-10 is empty. A bundle with no index row is not asked for
  its records.

Checked on the research kit's files on 2026-12-27: 4,212 sessions and
the corporate-action file of each. The kit holds no
market-capitalisation file, so **no rights factor could be
established here**: those figures wait for the owner's download.

- **The wordings.** 1,986 distinct records of a kept series look like
  a change of capital and carry an ex-date, in 237 wordings. 1,916
  read whole, one in part, 25 not at all, and 44 are plain `MERGER`.
  Another 198 carry no ex-date: 180 schemes, 18 splits, bonuses or
  consolidations. 194 of them carry a record date and 4 a book
  closure.
- **1,638 actions reached their session**, and 1,303 are established.
  Unresolved: 39 fail the count test, 4 give two ratios of one kind,
  and 292 are rights issues, of which 261 wait for a face value, 22
  have a premium that may be cut and 9 have none.
- **The count factor**: 1,131 actions, 68 of them a split and a bonus
  together. 1,092 pass at their open.
- **The scheme factor**: 212 actions. The open is more than 10% below
  the rebased close in 140, 3% to 10% below in 32, within 3% in 35,
  and above it by more than 3% in 5.
- **The notes**: 7 late records, 24 dates withdrawn for a new one, 3
  repeats, 2 before a first session, 25 unread, 198 with no ex-date,
  one empty file.
- **184 records still wait when the files end.** 108 are scheme
  records of companies that stopped before the date, as a company
  merged away does. 70 name a symbol that is not a company of the
  store, a fund's among them.
  Five are consolidations of companies that stopped the session
  before. One is a bonus dated after the files end.
- **Against the research loader's 1,257 split, bonus and
  consolidation dates for the store's companies**: 1,123 are actions
  here, 3 are conflicts, 3 late, 19 withdrawn, 1 before a first
  session, 6 waiting. The other 102 are records of the SME platform,
  dated before the symbol's first session in a kept series. Nine
  actions here are records the research loader did not read.
- **Against the figures above in this ADR.** Five splits or bonuses
  first published on their ex-date, as the Context has: LITL,
  SYMPHONY, HAL and two of SHRENIK. Two rights records, where it has
  three. No scheme record is late here, where it has four: three are
  repeats of one that had taken effect. A split and a bonus share a
  session 68 times, where it has 72 dates. Those three differences
  were not traced record by record: the Context counted every
  symbol of the research parser, funds and the SME platform's among
  them. AHLEAST's bonus and demerger give a count factor of 2/3, a
  scheme factor of 0.792 and Rs 48.57 a share. Twelve actions take
  effect after their ex-date: ten splits and bonuses, as the Context
  has, and two consolidations.
- **39 fail the count test, where the Consequences have 66 of
  1,146.** The same 1,146 dates stand here as 1,084 established, 39
  failing, 19 withdrawn for a new date and so not tested, 3 late and
  1 before a first session. Which of the 66 pass here was not traced
  record by record.
- **On the real files fetched in step 2.** `build` over 2026-12-19
  to 22: two sessions, no action, and three records waiting for the
  23rd and the 24th. The bundle of 2010-01-04 gives one record and
  no face value, that of 2024-07-05 eight records and 1,981 face
  values. The Sundays of 2010-05-16 and 2012-11-11, whose bundles
  hold neither an index row nor a corporate-action file, stay
  holidays.

**The link window, by rule.** The links a window of 250 sessions
would add to the 407 made at ten, and what the records say of the
price step across each:

| Rule | Links added | No record | A consolidation | A scheme or a reduction of capital |
|---|---|---|---|---|
| NSE's list | 2 | 2 | 0 | 0 |
| The same ISIN | 8 | 8 | 0 | 0 |
| The issuer's part | 50 | 0 | 8 | 42 |

- **The list and the same ISIN add plain renames.** No record stands
  beside any of the ten, and eight open within 20% of the last
  close. The other two are PERIATEA and TTKHEALTH, after 170 and 233
  sessions without a trade.
- **The issuer's part adds none.** Every one of the 50 comes with a
  record of a change in the share.
- **Eight consolidations.** Four have an ex-date, and their count
  factor passes on the new symbol's first open: SIGNET, NANDAN,
  SUJANATOW, CILNOVA. Four have a record date and no ex-date, and
  open at 10 to 11.3 times the last close after a consolidation of
  ten to one: NISSAN, WINSOMYARN, DYNASYS, ARL.
- **Forty-two schemes and reductions of capital**, 30 with an ex-date
  and 12 with a record date alone. Of the 30, the open is more than
  20% above the last close in 16, up to 12.6 times it: a rise the
  Decision leaves unresolved, so a linked holding would be marked up
  by it. It is more than 10% below in 6, and within those bounds in
  8.
- **At ten sessions** the records of the first four consolidations
  wait and are never applied; the old symbol is written down as a
  share that stopped.

Suite: 897 pass, 173 of them new. Eighty-two faults put into the
readers and the rules one at a time each fail a test.

**The owner's download, and two faults it showed.** The owner
fetched 2010-01-01 to 2026-12-24 on 2026-12-27: 4,216 bundles and
4,343 price files. `build` refused two days, and reading every file
found a third that it had passed.

- **NSE's archive holds two bundles under a wrong day.** It gives
  the bundle of 2019-01-02 for 2018-01-02, and that of 2024-06-04
  for 2024-04-06, a Saturday: the same bytes, the files inside
  named for the other day. For 2018-01-02 both of NSE's archive
  hosts give it. The build read them. 2018-01-02 took the NIFTY 50
  of a year later, a close of 10,792.50 between 10,435.55 and
  10,443.20, and that bundle's records a year before they were
  published.
- **A bundle's file is now read for a day only when it is named
  for it**, as `Pd040110.csv` or `pd22122026.csv` is. Where the
  bundle's price file is another day's, the bundle is `other_day`
  in `coverage.csv`, and the day is what it would be had the
  archive held none: 2024-04-06 a holiday, 2018-01-02 `missing`. A
  session whose records or face values are named for another day
  is `unreadable`. No other bundle of the 4,216 fails this. Every
  price file carries its own day in its rows: read once for this,
  and not a check the build makes.
- **2018-01-02 is a session with no bundle of its own**, so `build`
  refused the range. `--allow-gaps` builds without the session.
  Kite's index history has its close, 10,442.20. The owner has
  since settled the day with a row for the index: the fifth part
  below.
- **The same row twice is one row.** The bundle of 2022-03-07 holds
  the NIFTY 50's row twice, the same in every column, where the
  Decision asks for exactly one. Read as one it gives the close
  Kite has, 15,863.15. Two rows that differ are still `many_index`.
- **Both rules were the build's own reading** of *One calendar,
  and a refusal*: a bundle of another day counted as none, and
  the same row twice as one. The owner has since accepted both,
  and the Decision is amended.
- **Checked on the owner's files**, built into a scratch directory:
  4,212 sessions, 1,989 holidays and one day missing. The sessions
  are the research kit's without 2018-01-02 and with 2026-12-24.

Suite: 912 pass, 15 of them new. Twelve faults put into the new
reading one at a time each fail a test.

**Step 3, fourth part: a window for each rule.** The owner chose,
and the Decision is amended: 250 sessions for a link from NSE's
list or by the same ISIN, ten for one by the issuer's part of the
ISIN. `RENAME_WINDOW` and `ISSUER_WINDOW` are the two constants.

- **On the owner's files**: 417 links, 395 from the list, 16 by the
  same ISIN and 6 by the issuer's part, and 3,291 companies. The
  407 links made at ten sessions all stand, with their dates and
  their rules. Ten are added, the ten the table above counts. By
  the list: SHARRESLTD to CREST and ANANDAMRUB to BALAXI. By the
  same ISIN: SIGNETIND to SIGNET, AVANTI to AVANTIFEED, THEBYKE to
  BYKE, LAKSHMIFIN to LFIC, VIPUL to VIPULLTD, PERIATEA to PKTEA,
  TTKHEALTH to TTKHLTCARE and PILANIINV to PILANIINVS.
- **Nothing else moves.** Two `list_unmet` notes go and no note is
  new. Every action, every note on a record and every waiting
  record is as it was at ten sessions. The research kit's files
  give the same ten.
- **The two windows can name two predecessors**, which one window
  could not: the same ISIN names a symbol that stopped long ago,
  and the issuer's part another that stopped within ten sessions.
  Then no link is made, and the note is `ambiguous:rules`. The
  files hold no such day.
- **Still for the overrides table**: the 50 pairs by the issuer's
  part beyond ten sessions, CASTROL to CASTROLIND and TUBEINVEST to
  TIFIN among them, and the three rows of the list beyond 250
  sessions, NTL to NEUEON, SPENTEX to CLCIND and INDOSOLAR to
  WAAREEINDO.
- **The actions on the owner's files**: 1,639, of which 1,422 are
  established. The market-capitalisation file begins on
  2024-02-01. So 114 rights issues have a factor, from 2024-02-22
  on: the open is within 10% of the price the factor gives in 107
  of them, and within 20% in all. Four more were priced at or
  above the last close and have none. The 143 up to 2024-02-01
  get no face value from any bundle: each needs the owner's row
  for the price paid, a kind of row that is not built yet.

Suite: 922 pass, 10 of them new. Twelve faults put into the two
windows one at a time each fail a test, and the 82 of the third
part still do.

**Step 3, fifth part: the owner's row for a missing index.** The
owner chose, and the Decision is amended. `docs/nse-overrides.csv`
holds its first row.

- **The row**: `index`, the day, the index's name under `symbol` as
  NSE wrote it, nothing under `other`, and under `value` the open,
  the high, the low and the close. A row whose low and high do not
  bound its open and close, a second row for a day, or one with no
  source is an error, and nothing is built.
- **Where it stands**: on a day whose price file holds a company's
  row and for which the archive holds no bundle, or another day's.
  `coverage.csv` then says `session`, `kept`, `owner_index`, and the
  day has the note `no_records`. Beside a bundle of the day's own it
  is never used, whatever that bundle holds, nor where the request
  failed or its "no such file" is too recent.
- **A row of the built range that is not used is said**, with what
  the day is. One outside the range is passed over in silence.
- **2018-01-02**: 10,477.55, 10,495.20, 10,404.65, 10,442.20, from
  NSE's daily index file of that day, read on 2026-12-27. The same
  file's row for 2018-01-03 equals that day's bundle in all four
  prices. Its change of 6.65 points is the close less the close of
  2018-01-01's bundle.
- **On the owner's files a plain `build` now goes through**: 4,213
  sessions and 1,989 holidays, no day missing or unreadable. The
  links, the actions and every company's spells are those of the
  build that left the day out; one `no_records` note is added.
- **Against the research kit's Kite history**, which ends on
  2026-12-23: the two calendars hold the same 4,212 sessions. 4,043
  closes agree to the paisa. 115 differ by one paisa, in 2010 to
  2012, 2014, 2015 and 2020 to 2022. 53 differ by 5 or 6 paise, all
  in 2013 and 2015. In each of the 168 Kite's close is the lower.
  (Corrected on 2026-12-28. This said that 4,158 agree to the paisa:
  that count took a difference of one paisa for agreement.) The
  kit's last day differs by 66 points, and there the
  kit's candle is the stale one: NSE's index file of 2026-12-23 and
  the owner's Kite cache, fetched four days later, both give the
  bundle's four prices. `check` makes this comparison against the
  owner's cache in step 8.

Suite: 946 pass, 24 of them new. Twenty-six faults put into the row
and its use one at a time each fail a test.

**Step 3, sixth part: the candles.** `store/candles/` holds one file
for each company id, named by it.

- **A row for each session the company traded**: the date, the open,
  the high, the low, the close, the volume in shares, and the symbol
  and series of that session. Prices are to the paisa, as every file
  has them, and in full should one ever carry more. None is
  adjusted: on both sides of a split the file holds what the
  exchange printed.
- **No row for a day without a trade**, and none for a day that is
  not a session, `--allow-gaps` or not.
- **A row stands under the id its symbol had on that session**, as a
  spell of `companies.csv` does. So a file only grows at its end, and
  a store that ends sooner holds the start of each file of a longer
  one.
- **Where a link takes one id into another**, the symbol's rows
  before the link's date stay in the file of the id taken in. Before
  that date the two are two companies, and a store that ended then
  has them so. The reader of step 4 joins the two files from the
  link's date, by `absorbed` in `links.csv`.
- **Only the Decision's columns.** No turnover, previous close or
  ISIN: the harness takes turnover as the close times the volume.
- **Two symbols of one company on one session stop the build**, and
  the store stays as it was. The links never make it so; the check
  is there so that no row is lost in silence if one ever does.
- **The rows are held until the range is known whole**, so a build
  that refuses still writes nothing.

On the owner's files, built into a scratch directory on 2026-12-27:

- **3,291 files and 7,024,663 rows.** That is the 7,022,020
  companies' rows the first part counted on the 4,212 sessions the
  research kit shares, and the 2,643 of 2026-12-24.
- **The spells read back from the candle files are those of
  `companies.csv`**, all 6,212. No row is out of order, and none is
  on a day that is no session.
- **Every other file of the store is byte for byte what it was.**
- **PHILIPCARB and PCBL are in one file. CASTROL and CASTROLIND are
  in two**, until the owner's row links them. No link there takes
  an id in, so no company's rows are in two files.
- **The store is 376 MB on disk**, where it was under 1 MB. The
  build takes 69 seconds and 0.84 GB of memory at its peak.
- **Against the owner's Kite cache, two names from 2025-01-01.**
  RELIANCE's candles equal the store's on all 492 sessions, prices
  and volume. INFY's equal it from 2026-11-03. Before that day
  Kite's prices are 2.2% lower, and before 2026-06-10 4.3% lower.
  Those are the ex-dates of two dividends, Rs 26 and Rs 25 a share,
  both in the bundles. The Decision leaves a dividend in the price,
  so the store is as decided, and Kite's history is scaled for
  them. `check` cannot ask that such a name's candles equal Kite's.

Suite: 950 pass, 4 of them new. Thirty faults put into the candles
one at a time each fail a test, and the 82 of the third part still
do.

**Step 3, seventh part: the manifest.** `store/manifest.json`, written
last and before the store is put in place, so that a store and its
manifest are always one build's.

- **What it holds**: the builder's version, the digest of each table
  the build was given, and the digest of each file of the store,
  each company's candle file among them. A digest is the SHA-256 of
  the file's bytes.
- **What names a store** is the SHA-256 of the manifest's own bytes.
  `build` says it as it ends, and a result will carry it (step 5).
  One paisa in one candle changes it, and in the manifest only that
  company's entry differs.
- **Nothing in it differs between two builds of the same files**: no
  time, no path of the machine, nothing of the fetch log. Its keys
  are sorted.
- **The tables are digested as the command reads them**: the funds
  table, the overrides table and the copy of NSE's symbol-change
  list. A table that changes while it is read stops the build. The
  function `build` reads no table: given no digest it writes none,
  and never the repository's.
- **The builder's version is a number in the module**, 1 now, moved
  by hand with any change that could change a byte of a store built
  from the same files. Two tests hold the digest of a fixture store
  each, so such a change fails them and says to move the number.
  The package's version never moves, and a commit's hash would move
  with every commit to the documents.
- **Beyond the Decision's list**, which names the candles,
  `companies.csv` with its links, `factors.csv`, `coverage.csv`, the
  overrides table and the list: `index.csv`, the two files of notes,
  the waiting records and the funds table. The regime reads the
  index, and the funds table says which rows are a company's, so a
  store that differs in either is another store. This adds to the
  list and takes nothing from it.
- **Not in it**: the last session, and whether gaps were allowed.
  `coverage.csv` says both.

On the owner's files, built into two scratch directories on
2026-12-27:

- **Two builds under two hash seeds wrote the same store**, file for
  file, and the same manifest: 3,299 files, 303 KB, named
  `7388eed50bb9949547b59449ffd5589200f4e8dba13fc3cddcf0e5dc7f529efb`.
- **`shasum` agrees**: on the manifest, on the three tables, and on
  each of the 3,299 files as the build of the sixth part wrote them.
- **The build takes 65 seconds**, as before within the noise.
- **The owner's own build should give the same name**: the scratch
  copy of the list is the owner's, byte for byte. A later fetch
  brings new days and a new list, and a new row in either table
  under `docs/` changes that table's digest: each gives another
  name.

Suite: 959 pass, 9 of them new. Thirty-six faults put into the
manifest one at a time each fail a test, and the 30 of the candles
and the 82 of the third part still do.

**Step 3, eighth part: the owner's price paid for a rights share.**
The first of the four kinds of row still owed. The Decision names
the kind and leaves the row open, so its layout is this build's.

- **The row**: `paid`, the ex-date of the rights record, the record's
  symbol, nothing under `other`, and under `value` the rupees paid
  for one share, as 162 or 34.80. A second row for one symbol and
  date, a price that is not a plain number above zero, or a row with
  no source is an error, and nothing is built.
- **What it settles**: the price paid, for the rights record of that
  company with that ex-date. The ratio stays the record's. With the
  row an action is not `no_face_value`, `no_premium` or
  `premium_cut`. A price at or above the last close gives no factor,
  as any does.
- **It stands over the record.** Where the premium read whole and a
  bundle gave the face value, the owner's price is still the one
  taken: the owner has a source, the build a wording of 25
  characters.
- **Two records that differ in their premium alone are one offer**
  with the owner's price: SKIPPER on 2024-01-12, Rs 194 and Rs 193
  for one in ten. Two ratios stay a conflict.
- **It settles nothing else.** An action that fails its count test
  or holds two ratios stays unresolved, and no price is written.
- **A row is matched as a record is**: by the company its symbol is
  on the session the record takes effect on. It may name the symbol
  before a rename or after it. Two rows that give one company two
  prices for one date give none.
- **`factors.csv` marks it in the cell of the records**, after them:
  `2022-03-05 PRICE PAID 165.5 (owner)`, with `owner` where a
  record's first bundle goes. No column is added. A store built with
  no such row has the bytes it had, and the builder's version stays
  at 1.
- **A row of the built range that met no record is said** by
  `build`. One dated outside the range is passed over in silence.

On the owner's files, in scratch, on 2026-12-27:

- **A plain build gives the store of the seventh part**, by its
  name. The repository's table holds no such row yet.
- **With a scratch table of five trial rows**, their prices assumed
  and not from a source: RELIGARE of 2010-01-15 and LAKSHVILAS of
  2014-07-25 get a factor; ADANIENT of 2010-03-23 gets none, at
  Rs 475 against a close of Rs 465.70; SKIPPER is no longer a
  conflict; the fifth, dated a day off, is named as unused. 1,426
  actions are established where 1,422 were.
- **175 actions of the plain build wait for such a row**: 143
  `no_face_value`, 22 `premium_cut`, 9 `no_premium`, and SKIPPER's
  conflict. Who writes the rows, and from which source, is the
  owner's to say.

Suite: 1,000 pass, 41 of them new. Thirty-nine faults put into the
price paid one at a time each fail a test, and the 82 of the third
part still do.

**Step 3, ninth part: the owner's record.** The three kinds of row
that were still owed are one kind here: a factor NSE's records miss,
a record that came late, and the true date of one that failed its
test. Each is a record of the owner's. The layout and the rules
below are this build's; the Decision names the uses and no more.

- **The row**: `record`, the ex-date, the symbol, nothing under
  `other`, and under `value` the wording NSE's record would carry:
  `BONUS 1:1`, `FV SPLIT RS 10 TO RS 2`, `RIGHTS 1:5 @ PREMIUM
  RS 90`, `DEMERGER`. All of it must read, or nothing is built. It
  is not cut at 25 characters: the owner wrote it.
- **It makes its action as a record does**, at the open of its
  date, and is put to the count test there. The test is not waived.
  A row that fails it stays unresolved, and `build` names it.
- **It is never late.** It is held from the first session, so the
  record that came on its own ex-date has its action.
- **It takes effect on its date and on no later session.** NSE's
  record waits for its company to trade. The owner's does not: no
  test stands over a rights issue or a scheme on a later day. A row
  whose company does not trade on its date, under a symbol known by
  then, makes no action. It is noted as `not_traded` and named.
- **It stands for NSE's record of the same.** A record of NSE's
  that says what the owner's says, for the same company and within
  60 days, for that date or another, makes no action. It is noted
  as `overridden`, with the owner's date. This is the true date.
  It holds even where the owner's row then makes no action: a row
  with a wrong date takes NSE's record out of `factors.csv` and
  puts nothing in its place. `build` names the row; the record it
  set aside is in `record-notes.csv`.
- **It stands over NSE's ratios on its session.** Where the owner's
  record gives a split, a bonus or a rights ratio, NSE's ratios of
  that kind are not counted, and a wording of NSE's that did not
  read for that kind does not hold the action open.
- **One record has one date.** Two rows for one symbol that say the
  same within 60 days are an error.
- **A rights record of the owner's needs its price as NSE's does**:
  its premium and a face value from an earlier bundle, or a `paid`
  row.
- **The store marks it** with `owner` where a record's first bundle
  goes, in `factors.csv` and in `records-waiting.csv`.
  `record-notes.csv` has the two new kinds of note. No column is
  added. A store built with no such row has the bytes it had, and
  the builder's version stays at 1.
- **Every row is held, whatever the range.** One dated after the
  range waits. `build` names a row of the range that made no action,
  and passes over one outside it.

On the owner's files, in scratch, on 2026-12-27:

- **A plain build gives the store of the seventh part**, by its
  name. The repository's table holds no such row.
- **Trial rows in a scratch table**, their terms taken from NSE's
  own records and from no other source. SYMPHONY of 2012-02-15 and
  HAL of 2023-09-28, whose records came on the day, each have one
  action on that day and none the day after: an open of 265 after
  1,326.80, and of 1,934.80 after 3,837.70. GRUH of 2012-07-24 and
  CUB of 2017-07-13 are no longer conflicts.
- **A true date**: NSE dated KRITIKA's split 2022-08-29, and the
  open of 2022-08-30 shows it, 29.50 after 140.50. With a row for
  the 30th the action is established there, and none is made on the
  29th.
- **Two rows meant to fail**: a bonus for HAL on 2023-09-29 fails
  its test, and a demerger dated a Saturday makes no action. `build`
  names both.
- **What the trial showed of the seven late records**: SHRENIK's two
  were a second wording of a record that had come in time and was
  applied. LITL's is of the files' first day, with no earlier candle
  to change. SYMPHONY, HAL, AURUM and MARSHALL are left for the
  owner to check against a source.

Whether a row of the owner's may waive the count test is left for
the owner. Many of the 39 failures look like small bonuses whose
open moved less than the factor.

Suite: 1,053 pass, 53 of them new. Fifty-five faults put into the
owner's record one at a time each fail a test, and the 39 of the
price paid and the 82 of the third part still do.

With this part every table of the store is built. The owner has
since accepted the four rules of the owner's record that went
beyond the Decision; they are in it now, and under Notes.

**Step 4: the store, read as of a date.** `Store` in
`nse_history.py` reads a store back for a replay. Every question
names the date it is asked as of, and the answer is made from
nothing after it.

- **What it answers**: the sessions and the NIFTY 50 up to a date;
  the companies that have traded by it, each with its first and
  last session and the symbol and series of the last; a company's
  candles as printed and on the date's share basis; and the
  actions applied to reach that basis.
- **The basis**: a candle's prices are multiplied by the factors of
  the actions whose session lies after it and on or before the
  date. Its volume is divided by their count factors alone. The
  session an action took effect on is what counts, not its
  ex-date. A candle of the date itself is as printed.
- **What is applied of an action** is one function, for step 6 to
  share. Nothing unless it is `ok`. The count and the rights
  factor. The scheme ratio only where it lies below 1 less the
  replay's setting, 10% by default. At the setting itself, above
  it, for a rise, or with the setting off, the ratio is passed
  over and the rest of the action stands.
- **A link that took one id into another** joins the two from its
  date: one series of candles, and each one's actions scale the
  earlier candles of both. Before that date they are two
  companies. From it the id taken in is refused, and the reader
  says which company carries it. The owner's files hold no such
  link; the fixture does.
- **A date outside the store is refused.** Past its end a longer
  store would know more of that day. A store may end on a holiday
  and answers for it.
- **Beyond the Decision, and this build's**: the reader checks
  each file against the manifest as it reads it, and refuses one
  that differs and a store of another builder's version. It sits
  in `nse_history.py`, on the standard library alone, and gives
  plain rows. The frames a replay wants are step 5's, which will
  have to let the harness import the module.

The plan's test, on a fixture built for it:

- **Thirty-three days of June and July 2011**, across the day the
  files begin to carry an ISIN. A split and a bonus of one
  company; a rights issue; four schemes, a fall of 20%, of 5%, of
  10% and a rise; a bonus whose company is away on its ex-date; an
  action that fails its test; a rename by each of the three
  rules, with 21 sessions after the first; the same issuer eleven
  sessions on, which is another company; a link that takes in an
  id; a fund and a rights entitlement.
- **The store is cut at each of the 33 days**, at three scheme
  settings, and each cut is asked for every day it holds. The
  sessions, the index, the companies, the candles scaled and
  printed and the actions applied equal the whole store's. A day
  the cut does not hold is refused.
- **Values worked by hand** stand beside it, since a reader that
  scaled nothing would pass that test: each kind of factor, each
  scheme at seven settings, the day before and the day of each
  action, and the joined company before and after its link.

On the owner's files, in scratch, on 2026-12-27:

- **A store cut at 2019-06-28 against the whole one**, as of
  twelve dates. Every answer is equal for every company: 2,003
  companies and 3,471,760 candles on the last of them. The day
  after the cut is refused.
- **Kite as a witness for the direction and the boundary.** Of
  the splits and bonuses since 2025-01-15 with no other factor,
  140 are of a name in the owner's Kite cache. On the days before
  the action, 134 agree with Kite's candles within 0.5% on every
  close. Six differ.
- **Four of the six differ by 2 to 4.5%.** Kite has a further
  small step the store has no count for. TECHM's comes each July,
  as INFY's dividends showed in the sixth part. HDFCAMC, LICI and
  SHARDAMOTR show steps of the same kind and were not traced.
- **DELPHIFX was a fault of step 3's reading.** NSE words its
  rights issue of 2025-10-14 as `RGHTS 23:49@PRM RS 181/-`. The
  build read the shortened word as no change of capital, so the
  record made no action and no note. The paragraph after this
  step's has the fault's whole extent and its correction.
- **The sixth is AGIIL.** Its price halves on 2025-02-07, from a
  close of 1,785.55 to an open of 905.00. Kite scales it. No
  bundle from 2025-01-10 to 2025-02-12 carries a record of it, and
  the store has none. It is a factor NSE's records miss: a row for
  the owner's table, once a source is found.
- **Cost**: the store opens in 0.02 s. The first question that
  needs every company reads the 3,291 candle files in 11 s, and
  the process holds 0.5 GB. Scaling all 7,024,663 candles to the
  last day takes 6.5 s.

Suite: 1,122 pass, 69 of them new. Seventy-six faults put into
the reader one at a time each fail a test.

**Step 3, corrected: the words NSE shortens.** Found by step 4's
check against Kite, and corrected before step 5. NSE prints 25
characters of a wording, and shortens a word to fit. The reading
knew `RIGHTS`, `CONSOLIDATION` and `SPLIT` in several spellings,
and passed over the rest in silence: no action, and no note.

- **The extent, in the owner's files**: 54 distinct wordings, 56
  records. Fifty are of a rights issue, under `RGHTS`, `RGHT`,
  `RGTS`, `RIGTS`, `RHTS`, `RHT` and `RH`: one rights record in
  eight. Three are of a consolidation, under `CNSLDATN`, and one
  of a split, `STK SPT10 TO1`. The rights records come in two
  runs: 17 from 2010 to 2013, and 29 since 2022, of which 11 are
  of 2026.
- **The correction**: each of those spellings reads as its whole
  word does. One that carries no ratio the reading takes is
  `unread`, as `RIGHTS 1:5 PARTLY PAID` is, never passed over.
  `RH` is read only before a ratio. The premium is read as
  before: `PRM@55` and `PRM30` give none, and the action waits
  for the owner's price.
- **A second fault, found on the way**: the consolidation word
  took the digits that follow it. `CNSLDATNRS10 TO RS1000` would
  have read as Rs 0 to Rs 1,000. The word now ends where its
  letters do.
- **How the set was held to what was meant**: all 5,904 distinct
  wordings of the files were read before and after. The 54 that
  read otherwise were each read by eye, ratio and premium. No
  other wording changed.
- **Not read, by choice**: `CON` alone. Its one record is of
  ZEEL's preference shares. `MERGER`, call money and conversions
  are passed over as before.
- **The builder's version is 2.** The same files now give another
  store, so the number moved, and the two pinned digests with it.
  The reader refuses a store of version 1 and says to build
  again.

On the owner's files, in scratch, on 2026-12-27:

- **The plain build's name has moved**, from `7388eed5…` to
  `39522128…`. It holds 1,686 actions where it held 1,639: 1,441
  established and 245 unresolved. No earlier action changed and
  none went.
- **Nineteen of the 47 new actions are established.** DWARKESH's
  split of 2017-08-10: an open of 0.098 of the close, for a factor
  of a tenth. Two consolidations, SHEKHAWATI and VERTOZ: opens of
  9.8 and 10.5 times the close, for a factor of ten. Sixteen
  rights issues, each factor between 0.74 and 1 and near its
  open's move; DELPHIFX's is 0.9305 beside an open of 0.9261.
- **Twenty-eight are unresolved** and wait for the owner's price:
  19 `no_face_value`, 4 `no_premium`, 4 `premium_cut`, and
  EIHOTEL's two premiums, a conflict as SKIPPER's is. With them
  203 actions wait for a `paid` row, where 175 did.
- **Five new notes.** SADBHAV's rights with warrants did not
  read. Four consolidations carry a record date and no ex-date.
- **Three of those four still make no action**: KAUSHALYA of
  2024-01-12, CCAVENUE of 2026-10-13 and MITTAL of 2026-12-15.
  KAUSHALYA's last close before it is 9.85 and its next is
  965.50, which a replay reads as a gain. Whether such a record
  takes effect from its record date is still the owner's to say;
  until then a `record` row settles each.
- **The cut store was built again**, and step 4's check of it
  against the whole store repeated: equal on all twelve dates.

**What this does not mend.** A spelling NSE has not used yet
will be passed over as these were. The survey that found them is
the check: `check`, in step 8, should list each wording that
carries a ratio or a pair of face values and reads as nothing.

Suite: 1,154 pass, 32 of them new. Fifteen faults put into the
new reading one at a time each fail a test, and every fault of
the earlier parts still finds its line.

**Step 3, amended: a record date in place of an ex-date.** The
owner's rule of 2026-12-27, now in the Decision. It takes the
place of two lines above: that a record with no ex-date makes no
action, and that the rule was the owner's to say. The owner asked
for the cases to be measured first.

- **The measurement.** 202 records carry no ex-date. 180 are
  rights issues or schemes, and WINDSOR's is a split beside a
  reduction of capital: all left out. Twenty-one give a split, a
  consolidation or a bonus alone. The owner was told "about 28":
  that was a search of the wordings, and wrong.
- **Four make an action, and each passes the count test.**
  SEZALGLASS on 2011-11-22, at 27.95 after 2.55. RESURGERE on
  2012-06-27, at 2.10 after 0.20. KAUSHALYA on 2024-02-06, at
  965.50 after 9.85, for a hundred to one. CCAVENUE on 2026-10-19,
  at 135.65 after 13.83. None of the 21 fails the test.
- **Nine have NSE's own record under an ex-date** within 60 days,
  and stay notes. For four that record made its action: SEINVEST,
  PALREDTECH, SHEKHAWATI, POWERMECH. For five it waits, as it
  did, for a company that never trades again under its symbol:
  CORALHUB, NANDAN, SUJANATOW, CILNOVA, SIGNET.
- **Six now wait** in `records-waiting.csv`. MITTAL's date,
  2026-12-15, is past its last trade. LGBROS, WINSOMYARN, NISSAN,
  DYNASYS and ARL never trade again under their symbol.
- **Two carry a book closure and no record date**, and stay
  notes: ASHCO of 2010 and NIVINFRA of 2014.
- **Twelve came back under a new symbol**, which the store takes
  for a new company: the ten that never trade again, ASHCO and
  NIVINFRA. For eleven a company with a like name starts 10 to
  42 sessions later at about the factor times the last close:
  LGBBROSLTD, ASHCONIUL, CORAL-HUB, WINSOME, NCOPPER, DSSL,
  NANDANEXIM, ARVINDREM, SUJANATWR, CNOVAPETRO, SIGIND.
  NIVINFRA's is not clear. These are names and prices, not
  sources. Each needs a `link` row of the owner's; its record is
  then put to the test at the new symbol's first open. ASHCO and
  NIVINFRA need a `record` row as well. The eleven have their
  rows now: *Step 3: eleven links and a record of the owner's*.
- **The marks.** `factors.csv` writes such a record as
  `2024-01-12 CNSLDATNRS10 TO RS1000 (2024-01-09 record date)`:
  the record date, the wording, the first bundle. The last column
  of `records-waiting.csv` ends in the same two words.
- **The same files give another store: builder version 3.** The
  plain build's name moves from `39522128…` to `033422fc…`. It
  holds 1,690 actions, 1,445 established and 245 unresolved, 256
  notes, and 190 records that wait. Against the build before:
  four actions are new, none changed and none is gone. Ten notes
  are gone, those of the four and of the six, none is new, and
  the rest keep their order.
- **The cut store was built again**, and step 4's check of it
  against the whole store repeated: equal on all twelve dates.

**Beyond the owner's words, and the build's own.**

- **A book closure's first day is not a record date.** The owner
  said the record date. Two cases, both waiting on a link.
- **NSE's record under an ex-date stands over one with none.**
  Eight of the nine repeat a record NSE had dated, with the same
  record date and the ex-date left out: SEINVEST's of 2011 has
  ex 4 October and record date 5 October. A share that trades on
  through its ex-date would fail at the record date, and by the
  rule for a new date the later record would withdraw the one
  that holds. None of the eight shows it: each share was
  suspended over both dates, or the two dates are one. The rule
  is a guard: a build loses no action it had before. Where the
  two give one date they are one record, and NSE's.
- **A scheme on the same session excuses no part of the test.**
  Beside an ex-date an open below the count factor passes. A
  record dated by its record date rests on the open alone.
- **Such a record is a record in the other rules**: late where
  its company has traded past the date, a repeat after the same
  took effect, set aside for the owner's record of the same.

The owner accepted the first three on 2026-12-27, and the fourth
on 2026-12-28: a record dated by its record date follows the
rules of lateness, of repeats and of the owner's override as one
with an ex-date does.

**What this does not mend.**

- **A new date given by a record date alone.** While NSE's
  record under an ex-date waits, it stands. If NSE then moves
  the date in a record with no ex-date, and never gives the new
  ex-date, the old date fails its test and the true one makes no
  action. That is as it was before the rule. POWERMECH's bonus
  of 2024 went this way for five days: ex 27 September, then a
  record date of 8 October alone, then 8 October as the ex-date.
  A first build of the rule lost that action; a rebuild on the
  real files showed it, and a test now holds the case.
- **An ex-date before the record date.** Until 2023 the ex-date
  fell a session or more before the record date. A share that
  trades on its new basis before its record date fails there and
  stays unresolved. None of the four did: each last traded
  before its record date and next traded on its new basis.
- **The twelve links** above. Eleven are the owner's rows now,
  below. NIVINFRA's is not.

Suite: 1,197 pass, 43 of them new. Forty-three faults put into
the rule one at a time each fail a test. Fourteen faults of the
earlier parts had lost their lines to the rewrite. Ten were
pointed at the new lines and each fails a test; four have their
like among the forty-three. The other 72 faults of the actions
part were run again and each fails. The faults of the remaining
parts were checked for their lines and not run.

**Step 3: eleven links and a record of the owner's.** The owner
gave the rows on 2026-12-27, for eleven of the twelve, checked
against NSE's price files. They are in `docs/nse-overrides.csv`,
after the index row: eleven of kind `link` and one of kind
`record`. Nothing in the module changed.

- **A correction to the list above.** It named NDL and NTL.
  Those are later names of the two companies. NANDAN came back
  as NANDANEXIM and SUJANATOW as SUJANATWR, and the links name
  those. The list is corrected in place.
- **What each link rests on.** The old symbol's last price file
  and the new symbol's first, both named in the row. In all
  eleven NSE's own previous close for the new symbol is the old
  symbol's last close times the record's factor, to the paisa:
  227.50 after 22.75 for LGBBROSLTD, and 20.00 after 10.00 for
  CNOVAPETRO, whose record says Rs 5 to Rs 10. Neither symbol
  is in the other's file. Each row was read again here in the
  owner's download, and each file says what its row says.
- **Eight also keep the issuer's part of the ISIN**, with the
  next serial after it: WINSOME, NCOPPER, DSSL, NANDANEXIM,
  ARVINDREM, SUJANATWR, CNOVAPETRO, SIGIND. They are the eight
  consolidations of *The link window, by rule*, which ten
  sessions leave out. LGBBROSLTD, ASHCONIUL and CORAL-HUB date
  from before the files held an ISIN. They rest on the name and
  the previous close.
- **ASHCO's record.** NSE's own record, `AGM/CONSOLDTN
  RE.1TORS.10`, carries a book closure from 2010-09-23 and no
  record date, so it stays a note. The owner's row dates the
  consolidation 2010-10-04, ASHCONIUL's first session, and
  cites NSE's press release of 2010-09-29. That page did not
  answer when it was asked for here: the row stands on its
  source as the owner gave it. The price files agree with the
  row: 0.75 on 2010-09-20, and a previous close of 7.50 on
  2010-10-04.
- **NIVINFRA stays unresolved**, as the owner asked. It last
  traded on 2014-01-06, three days before its book closure, and
  the owner's rows name no successor in the files. It has no
  link and no record.
- **The store they give.** 1,701 actions, 1,456 established and
  245 unresolved, 256 notes, 180 records that wait, 428 links
  and 3,280 companies. Against the build before: eleven actions
  are new, none changed and none is gone. Each of the eleven
  passes the count test: its open is between 10.0% below and
  16.1% above the factor times the last close. Ten records no
  longer wait, and the eleventh action is the owner's record.
  No note is new or gone.
- **The candles.** Twenty-two files became eleven, each the old
  two end to end. No other file's content changed. Read as of
  its link's date, each of the eleven is one history on one
  share basis: LGBBROSLTD's last close before it reads 227.50,
  and its open 258.00.
- **An id belongs to its store.** A company gets its id at its
  first session. Eleven companies fewer move the id of every
  company that came after the first of the eleven: 1,934 that
  the links do not touch. `factors.csv` follows the ids within a
  session, so NDL's row changed places in two sessions. A
  holding carried from one store to another cannot go by its
  id. That is step 6's to settle.
- **The store's name** moves from `033422fc…` to `b750fa22…`,
  the name the owner's own build of these rows gave. Builder
  version 3 stands. The cut store was built again, and step 4's
  check of it against the whole store repeated: equal on all
  twelve dates.
- **A test read the repository's table.** The tests that run
  `build` as a command read `docs/nse-overrides.csv` itself.
  With the new rows one of them failed: in its store of 2022
  ASHCO's record is noted `not_traded`, and each link is named
  as never in force. Those tests now run on a table with no
  rows, and a test holds them to it.

Suite: 1,198 pass, one of them new.

**Step 5, first part: the candles and the instruments of a run
date.** Step 5 is built in three parts. This one reads a store for
a run date. The second is the replay: each date's own list, a
holding that follows its company, and the plan's test of every
cut. The third is the command: the refusal, the summary's fields
and both comparisons. No replay reads a store yet: `simulate` and
`main` are as they were.

- **The store's reader takes a window.** `candles` and `printed`
  take `since`, a first day, and `last`, a count from the end. A
  candle in a window is scaled as it is among all of them, by
  every action up to the date. A replay reads about 130 candles
  of each company on each run date, and a company's whole
  history is 2,100 on average.
- **No price is multiplied outside the reader.** The harness asks
  for a window and gives it the shape of a file of the cache. So
  its test is equality with the reader's own answer, less the
  date's row, and step 4's property is its own.
- **`StoreCandles`** answers what the replay asks of the Kite
  cache, as of the date asked. The rules' candles are the window
  the weekly run reads, ending the day before the run date, on
  the run date's share basis. The bar of the date is as printed.
  The previous close is on the date's basis. The mark and the
  rupee turnover are as printed.
- **Nothing is kept between two questions.** The replays of
  `--weekdays` share one source, and each starts again at its
  first date: no basis of one can stay for the next.
- **A token is a company's id.** The index's is -1: ids start at
  1, and 0 is the pipeline's "no token". A token is followed to
  the company a link has taken it into by the day asked.
- **`listed_on` gives the instruments of a date**: each company
  that traded in the five sessions before it, under the symbol
  and series the Decision names, with `-BE` or `-BZ` after the
  symbol as Kite writes them. A company the replay holds has its
  instrument whenever it last traded, under the company it has
  become, and is not ranked for being held. The universe is the
  symbols of the ranked ones.

**Beyond the Decision's words, in this part.**

- **The five sessions are the ones before the date.** A company
  that trades on the run date after six sessions away is not
  ranked that day. The Decision lets a decision read, of the
  date's row, the name, the open and whether the company trades.
  It does not let that rank it.
- **Two instruments of a date under one symbol stop the
  replay.** The rules know a share by its symbol, with or
  without its series. In the owner's store no session ranks two
  companies under one symbol, and no company's last symbol is
  ever another's later. So it cannot happen there, holdings
  included.
- **A symbol that ends as a series does is refused**, since
  `ACME-BE` would read as ACME in `BE`. Sixteen symbols of the
  owner's store hold a hyphen, as BAJAJ-AUTO does, and none ends
  so.
- **A company that has not traded by the date is not held.** The
  reader names the heir of an id that first trades later, where
  a store cut at the date refuses the id. No replay asks. The
  harness refuses it either way.
- **The index's volume is 0**, as in Kite's candles.

The owner accepted the first three on 2026-12-28, with one
clarification: a company back after five sessions away is not
ranked, and a holding stays open to valuation and to exit. The
second part builds that.

**On the owner's files**, the store `b750fa22…`:

- **Ten run dates from 2012 to 2026.** 1,504 to 2,663 companies
  are ranked. Their candles, 190,000 to 350,000 of them, are
  read in 0.5 to 0.9 seconds; the list takes about 0.02. The first
  read of a store takes 14 seconds: every candle file is read
  once and checked against the manifest. Weekly from 2010 that
  is some ten minutes of reading for a replay. The cache's
  candles are in memory and cost less. The reading is a third of
  a run date: the second part measured the whole.
- **Every session's list was made**: 4,213, and none refused.
- **Something for step 8.** 424 companies first trade in 2026,
  100 of them in April and 154 in August, against 178 in all of
  2025. The check of the data should say what they are.

**The import rule changed, as planned.** Only `backtest.py`
imports the module. Neither the weekly run nor the console
brings in the module or the harness, and a test walks their
imports to hold that. The two fixture stores of the reader's
tests are now served by plain functions, so that the harness's
tests build the same ones.

Suite: 1,217 pass, 19 of them new. Sixty-six faults put into
this part one at a time each fail a test. Two of them passed at
first, and the tests were tightened for both. Three of the 76
faults of step 4's reader had lost their lines to the window:
pointed at the new lines, each fails. The other 73 were run
again and each fails.

**Step 5, second part: the replay over a store.** `simulate`
replays a store when its `Backtest` holds one, and `over_store`
assembles such a replay. No command reaches it yet: `main` is as
it was, and that is the third part. A replay of the Kite cache
writes what it wrote before: the pinned output has not moved.

- **Each run date has its own instruments.** `listed_on` is asked
  on every run date, with the companies held, and the run's
  broker and universe are made from its answer.
- **The replay keeps its holdings by company.** A name is only a
  run date's. Before each run the portfolio file is written under
  that date's names, so a holding follows its company through a
  rename, a change of series and a link. After the run each name
  is read back to its company.
- **The marks between two runs** ask for the same companies as of
  each session, whatever each has become by then.
- **The summary says it is no result yet.** In place of the
  cache's caveat about today's constituents, the note says that a
  holding keeps its share count through a split, a bonus, a
  rights issue and a demerger, that a share that stops is held at
  its last close for good, and that no figure is to be quoted.
  Step 6 ends both. `params.json` gives the universe no size:
  each date has its own.

**What becomes of a holding that stops trading, as built.** Two
rules act on it: the five sessions of the replay's list, and the
run's own rule that a share needs 127 candles in its window. The
owner's clarification covers the first.

- **For five sessions after its last trade** the company is still
  ranked, on its last candles. An order in it is refused as
  `no_price`.
- **After that it is not among the ranked.** The run forms its
  exit on every run date, as `unranked`, and none can fill.
- **The run's own history rule soon takes over.** The window of
  127 candles is 202 days of the calendar. In the owner's store
  it holds 5 to 16 sessions more than the 127, and 11 at the
  median. A share that has missed more than that is short of
  history, ranked or not, in the replay and in the weekly run
  alike. Its exit is `unranked:history`.
- **If it trades again on a run date**, the exit is an order like
  any other. It fills at that open, unless the day is locked
  against a sale. No sale is forced.
- **A sale for the five sessions alone** is then of a share away
  for six sessions or more, and no more than the window spares,
  that is back on a run date. The weekly run would not make it:
  it has no rule of five sessions, and ranks whatever its list
  names on the candles Kite gives. None filled on the owner's
  files to 2019. The stopped-share rules of step 6 are where to
  look at it again.

**Beyond the Decision's words, in this part.**

- **Two holdings that a link makes one company become one
  holding** of both counts. NSE's list can name a pair after the
  new symbol has traded as a company of its own, and a replay
  can hold both by then. The owner's store has no such link.
- **A position that no instrument of its date names stops the
  replay.** None should exist. The cache's replay marks such a
  name at nothing, and says nothing.

The owner accepted both on 2026-12-28, and with them the sale of
a share that is back, with one clarification. That sale is the
run's own `unranked` exit and nothing more: an order under the
executor's usual refusals. No sale is to be forced. It stays
open for step 6, since it can differ from what the weekly run
does.

**The plan's test, and what it runs on.** The plan asks that
every cut of step 4 replay as the whole store does. Step 4's
fixture cannot show it: its prices are flat, and no rule buys.

- **A second fixture.** Thirty-five weekdays of 2022 with a
  rising index and shares that trend. One is renamed under its
  ISIN, one moves to BE, one is named by NSE's list eight
  sessions late, one splits one into five, one falls, one is
  away seven sessions, one in BZ has the best score.
- **The rules' windows are cut to five sessions** for it. No
  fixture of this size holds the 200 sessions of the regime.
- **What its replay holds** is asserted first: a buy under each
  old name and a sale under each new one, a rule's exit that
  fills, exits that cannot, the two holdings made one, and the
  BZ share never bought.
- **Each store that ends on a session**, from the seventh to the
  last, is replayed beside the whole store over the same run
  dates: every third session counted back from its last day,
  and every session too for four cuts about the split and the
  link. Trades, refusals, daily marks, weekly rows and the last
  portfolio are equal.
- **ADR-038's test of the run date, over a store.** The date's
  close and volume are changed in the price file and the store
  built again. Trades, refusals and portfolio are the same, on
  the ex-date of a held share, on a resize with a refused sale,
  and on the day a share is back and is sold at its open. Only
  the mark moves.

**On the owner's files.** One weekday, Wednesday, from 2010-10-20
to 2019-06-28: 455 run dates, the last being the day the cut
store ends on.

- **The whole store and the store cut at 2019-06-28 replay
  alike**, byte for byte: 4,654 trades, 2,016 refusals, 2,154
  daily marks, the weekly rows and the 25 holdings at the end.
  No date stopped either replay.
- **Holdings changed their names.** 28 names were sold that were
  never bought. Each was bought under another name of the same
  company: 23 changed series, and five changed symbol.
- **Eight shares stopped while they were held**, and 1,814 of
  the refusals are their exits. Seven are held to the end and
  keep seven of the 25 places, which is what step 6's rules end.
- **Two `unranked:history` exits filled**: one of a share back
  after 55 sessions away, one of a share that had missed single
  sessions here and there. No sale filled for the five-session
  rule alone.
- **A run date takes 1.5 seconds**, 11 minutes for the 455, and
  1.4 to 2.4 seconds from 2012 to 2026 as the list grows. Two
  thirds of it is the rules' own work on each company's
  candles, and a third the reading. A weekly replay from 2010
  is some 25 minutes a weekday.
- **No return is quoted**, and none should be before step 6.

**Left for the third part**: the command and its refusal of a
range with gaps, `--scheme-fall`, the summary's fields, both
comparisons, the first date the regime can be judged on, and a
benchmark that is not the store's index, whose refusal speaks of
the cache today.

Suite: 1,225 pass, eight of them new. Twenty-eight faults put
into this part one at a time each fail a test. One passed at
first: nothing held the universe size a cache replay writes,
and a test now does. A twenty-ninth was the same program and
was left out.

**Step 5, third part: the command.** `backtest run --source nse`
replays the store under `NSE_FILES_DIR`. The default stays
`kite`.

- **One store for a command.** It is opened once, with the scheme
  fall asked for, and the replays of `--weekdays` share it. The
  cache is not read: in the test its directory does not exist,
  before the run or after it.
- **The run dates are the store's sessions**: the settings'
  weekday, from the first date the store's own index can judge
  the regime on. `--set`, the fill conventions, `--cash` and
  `--weekdays` reach a store's replay as they reach the cache's.
- **A range with a gap is refused, by the replay itself.** Its
  own range runs from the first day of the widest window the
  first run date reads to the last run date. That window is the
  regime's: 260 candles asked for, 390 days of the calendar. The
  refusal names the days, twenty at most, and says how many
  more. `--allow-gaps` goes ahead.
- **A day outside that range is none of the replay's.** A gap
  after the last run date neither refuses nor is counted. So a
  store that ends on the last run date and a longer one say the
  same, which the plan's test asks of everything else.
- **`Store.gaps` is the reader's new question**: the days up to
  a date that are neither a session nor a holiday. The builder
  is untouched and its version is still 3, so the owner's store
  keeps its name.
- **`--scheme-fall`** takes a percentage from 0 up to 100, or
  `off`, and is given to the store's reader. Today it changes
  the candles the rules read. A scheme's cash is step 6's.
- **The summary's fields.** Every summary gains `source`. Under
  `nse` it also gains `store`, the digest of the manifest;
  `store_to`, the last session the store holds; `scheme_fall`,
  a number or `off`; and `gaps`, a count, with `gap_days` where
  there is one. The three fields of the stopped-share rule wait
  for step 6. `params.json` gains `source`.
- **Both comparisons.** `source`, `store` and `scheme_fall` are
  part of how a summary was made, in `backtest compare` and in
  the console. A summary that names no source is read as
  `kite`. Two that differ in one of the three are said not to be
  made the same way. The sentence about a summary from before
  ADR-038 is kept for that ADR's seven fields: a summary that
  only names no source is not one. A test holds the console's
  defaults equal to the harness's.
- **A combined summary** keeps what its replays were made from,
  and counts each day that was a gap in any of them.

**Beyond the Decision's words, in this part.**

- **Two fields for the store, and two for the gaps.** The
  Decision gives `store` the digest and the last session, and
  `gaps` whether `--allow-gaps` was needed and which days. A
  summary's fields are plain values, so each became two.
- **`compare` prints each summary's own note**, with its labels
  where the notes differ. It printed the cache's caveat over
  every summary, and under that a store's replay would be read
  as a result.
- **An option that does nothing is refused**: `--scheme-fall`
  and `--allow-gaps` under `kite`, as ADR-038 refuses
  `--slippage-scale` beside flat slippage.
- **`INDEX_SYMBOL` must be NIFTY 50 under `nse`.** The store
  holds that index alone. Under another name the regime would
  be judged on an index the settings do not state.
- **A benchmark is the store's own index, or none.** Another is
  refused before anything is written, in words that do not send
  the owner to `warm`.
- **A store that is missing, of another builder, or changed
  since it was built** ends the command with one line and
  status 1. A candle file is read when a date first asks for
  it, so a changed one can stop a replay midway. No result is
  written for that replay.
- **The table `run` prints still holds the return rows.** The
  note leads, there, in `compare` and on both pages of the
  console, and it says to quote no figure. The numbers stay in
  `summary.json`: step 6 is measured against them.
- **The terminal's table shows twelve characters of the
  digest.** The summary holds it whole, and the console shows
  it whole.
- **The note is reworded.** It said a holding's value is wrong
  through a rights issue and a demerger. There the share count
  rightly stays, and what is missing is the cash.

**On the owner's files.** One run of the command over the store
`b750fa22…`: Wednesdays from 2010-10-20 to 2011-10-26, 54 run
dates in 81 seconds, 14 of them the store's first read. Asked to
start on 2010-01-04, it started on the first date the regime
could be judged on. Its trades, refusals, daily marks and weekly
rows are the first rows of the second part's replay, line for
line: 409 trades, 74 refusals, 255 marks. `gaps` is 0. The cache
directory it was pointed at was never made.

**Deferred by the owner on 2026-12-28**, until step 6's account
is built: any speed-up of the replay, and the reporting of
returns.

**Not this ADR's.** The harness's progress lines do not print
under `python -m`: that fault of its logger is older than this
ADR and needs one of its own. Warnings and refusals do print.

Suite: 1,235 pass, ten of them new. Eighty-three faults put
into this part one at a time each fail a test. One passed at
first: nothing held that the console shows a store's field
once, and a test now does.

**Accepted by the owner on 2026-12-28**, of the third part: that
`INDEX_SYMBOL` must be NIFTY 50 under `nse`, that the two
options of a store are refused under `kite`, and that `compare`
prints each summary's own note. The return rows stay in the
table under the note, for diagnosis. No return is reported
until step 6 is complete.

**A follow-up the owner asked to have recorded.** A result's
directory is named by its range and its label, and by nothing
of its source. A replay of the cache and one of a store, with
one label over the same dates, write into one directory, and
the later replaces the earlier. Nothing guards that yet. It is
to be closed before step 8: by a refusal, or by the source in
the directory's name, as the owner chooses. One thing is done
now: a replay of the cache removes an `events.csv` it finds in
its directory, so that it never carries a store's.

**Step 6 is built in four parts**, each reported to the owner
before the next is begun:

1. the walk through every session, and the share count;
2. the cash of a rights issue and of a demerger, the totals by
   kind, and the one-price session;
3. the share that stops trading: the write-down, the return,
   the write-off and `closures.csv`, with their three options;
4. what the summary counts, the note's last wording, the sale
   of a share that is back, and a replay of the whole range.

**The plan's tests of step 6, by part.** First part: a part
sale, a whole sale and a purchase on an action's session, for
the count; a record on a day without a trade; a capital change
between two weekly runs. Second part: the same sales for the
cash that is due; a bonus and a demerger on one session;
SHAKTIPUMP's prices; the one-price session whose factor comes
from its open; the cash of a demerger, unsettled and then
spendable; the scheme fall at 3%, at the default and at `off`.
Third part: a record inside a halt and a holding written off
before it; a recovery of 0, of a half and of 1; trading that
resumes on the 250th session and on the 251st. Fourth part: a
sale of more than the old count within seven sessions of a
bonus.

**Step 6, first part: the walk and the share count.** Over a
store, `simulate` walks every session from the first run date
to the last. On each, before anything else of that session:

- each holding is put under the company that carries it that
  day, so two that a link has made one are one holding;
- the count factors of the actions that take effect on the
  session divide the shares held at the last close, rounded
  down; the old shares that make no whole new one are paid for
  in cash at that close;
- the cash is written to the replay's cash ledger, with a note
  such as `fraction:AWAY`, and to no trades ledger;
- then the session's run, where it is a run date, and then
  its mark.

A run date's own actions are in place before its portfolio
file is written: the run sees the new count and can sell it. A
share bought on the session is not among the shares held at
the last close, and gets nothing. The executor is told the
cash credited that morning. A buy that the cash covers only
with it is refused as `unsettled`; one it does not cover even
so is `no_cash`, as before. On the next session nothing is
unsettled. `events.csv` lists each change, and a replay of the
cache writes none.

**Beyond the Decision's words, in this part.**

- **One division a session.** Where two actions of a company
  take effect on one session, their count factors multiply
  first. The holding is divided and rounded once.
- **The fraction, in old shares.** The Decision pays the part
  of a new share at the last close times the count factor.
  That is the old shares left over, at the last close as
  printed. The code computes it so, in exact fractions.
- **A holding that makes no whole share goes**, paid for in
  full. Six shares of a ten-to-one consolidation are an
  example.
- **`events.csv` has two kinds of row so far**: `count`, with
  the shares before and after and no cash; and `fraction`,
  with the cash. Each also holds the last close and the
  factor, so a row can be checked from itself. The later
  parts add kinds and no column. A company is named as its
  session names it, with its series, and never by its id.
- **Cash is rounded to the paisa** before it is booked, as
  the ledger holds it. The marks add the same amount.
- **Three fields in a store's summary**: `count_changes`,
  `received_fractions` and `refused_unsettled`. Both
  comparisons show them. A combined summary holds none, as
  it holds no count of refusals.
- **A link that the count cannot be carried through stops
  the replay.** From a link's date the store reads two ids
  as one company on one share basis. A holding of either
  comes with its own count. That is wrong where the other
  had an action after the holding last traded and before the
  link's session: the action never reached the holding. The
  replay stops there and says which holding. Every holding
  is tested on every session: a company's own action cannot
  fall in that gap, since it takes effect on a session the
  company trades on. The owner's store has no link that
  takes one id into another, so this cannot arise on it
  today. An action on the link's own session is applied to
  the sum of both holdings.
- **`nse_history.py` is untouched**: the walk asks the store
  only what a run date already asked it.
- **A mark names its largest holding as its own session
  does.** It was named as the last run date named it.
- **The run forms its orders with the unsettled cash in its
  cash**, as the Decision says. Where it sizes a buy by the
  cash it has, the whole order is then refused. It is not
  cut down to what can be spent.
- **The note is reworded** to say what this part mends and
  what is still missing: the cash of a rights issue and of a
  demerger, and the share that stops trading.

**What the count mends, seen on the fixture.** With the old
count, a share that split five for one looked to have fallen
four fifths. The marks fell with it, and the next resize
bought more of it. That purchase is gone, and the marks show
no fall.

**On the owner's files**, the store `b750fa22…`, in scratch.

- **The command, over the year of the third part's check**:
  Wednesdays from 2010-10-20 to 2011-10-26. Four counts
  change: PFOCUS ten for one on 2010-10-29, ELGIEQUIP two
  for one, SUJANATOW in series `BE` five for one, HEXAWARE
  two for one. Each is the store's factor on its session, at
  the store's last close. Up to 2010-10-28 the marks are the
  third part's, digit for digit. On 2010-10-29 that run's
  marks fell by nine tenths of its PFOCUS holding, and this
  one's do not. From the next run date the two trade
  differently, as they must. No count of that year leaves a
  fraction, and no consolidation falls on a holding.
- **So the count was run on every count factor the store has
  established**: 1,111 of them, each on a holding of 1, of 7
  and of 101 shares. In all 3,333 holdings the new count is
  the exact quotient rounded down, the holding is worth what
  it was to half a paisa with its cash, and the session
  before changes nothing. 640 are paid a fraction, 57 of
  them in a consolidation, and 36 holdings go altogether.
- **The walk costs no time that shows**: 0.06 seconds for
  that year's 255 sessions and twenty-five holdings, timed
  apart from the weekly runs, which take the command's
  hundred seconds.

**Left for the fourth part, as the owner asked on 2026-12-28:**
the sale of a share that is back, which can differ from what
the weekly run does.

Suite: 1,244 pass, nine of them new. Seventy faults put into
this part one at a time each fail a test. One passed at first:
no test held the count of unsettled refusals apart from the
count of `no_cash`, and one now does. Another showed a branch
that changed nothing: the walk first asked the store which
links fell on a session, and tested only the holdings they
joined. Testing every holding gives the same answers, so the
question and the reader's method for it were taken out. A
float in place of the exact fraction was tried on ten factors
at every count up to 300,000 and loses no share, so no test
can hold it; the code keeps the exact fraction.

**Accepted by the owner on 2026-12-28**, of the first part: that
a link which leaves the share count uncertain stops the replay;
that a purchase which needs unsettled cash is refused whole,
with the credit kept in the equity that sizes positions; and
that the count factors of one session multiply before one
division and one rounding. **With one clarification for the
second part:** the link's safeguard also covers a cash
entitlement that a rights issue or a demerger leaves uncertain.

**Step 6, second part: the cash of a rights issue and of a
demerger.** At a session's open, after the count:

- the rights factors of the session's actions leave something
  out of the last close as the count left it. That, on each
  share of the new count, is paid in cash;
- then the scheme factors, on what the rights left;
- each payment is a row of `events.csv`, of kind `rights` or
  `scheme`, and a row of the cash ledger with a note such as
  `rights:STEADY` or `scheme:PCBL`;
- on a run date the cash is unsettled for that run, as the
  cash for a part of a share is.

The two payments add up to the Decision's cash: the last close
on the new basis, less that close times both factors. With
AHLEAST's prices the test reads the Decision's figures: three
shares for every two held, and Rs 48.57 on each. A scheme is
paid for where the store applies it at the replay's
`--scheme-fall`. A fall of 5% is paid for at 3; at the default
and at `off` it is left in the price. `off` leaves the counts
and the rights issues as they are. The summary totals the cash
by kind: `received_rights` and `received_schemes`, beside
`received_fractions`.

**The session of one price.** The executor asks whether a
factor of the run date was read from that date's open. Only a
scheme that is paid for is. Where that session has one price,
no order in the company fills: a purchase or a sale, of a
share that is held or of one that is not. Each is refused as
`locked`. `--locked fill` fills them, as it fills every locked
day. A count and a rights factor come from a record, so their
sessions take the test as before. With SHAKTIPUMP's prices the
test reads Rs 787.38, refuses a purchase and fills a sale. A
scheme that is not paid for is no factor: its session is
tested against the close as printed.

**Beyond the Decision's words, in this part.**

- **Two payments, in the order the factors are taken.** The
  Decision gives one sum. It is paid as the rights' part, on
  the close after the count, and the scheme's part, on what
  the rights left. The summary can then total each kind.
- **What a `rights` or a `scheme` row holds.** Its
  `last_close` is the close its factor was taken on. That is
  the printed close only where no factor came before it. Its
  `factor` is what the price was multiplied by. The shares
  before and after are both the new count. The cash is the
  shares times that close times what the factor left out, so
  the row still checks from itself. No column was added.
- **Each payment is rounded to the paisa on its own**, and
  has its own row in the ledger.
- **Nothing is paid on a share that was not made.** A holding
  that makes no whole share is paid for in full as the part
  of a share, at the last close as printed. That close holds
  the value of what was demerged.
- **No row takes cash away.** A factor of one or more pays
  nothing. The store establishes none: a rise beside a scheme
  is unresolved, and a price paid at or above the close gives
  no rights factor.
- **The factors of one session multiply, kind by kind**, as
  the counts do.
- **The link's safeguard needed a test and a word, and no new
  code.** It reads the actions the store applies. Those list
  a rights issue and a scheme that is paid for, beside a
  count. The message now ends "or what cash it was due". A
  scheme that is not paid for at the replay's fall stops
  nothing, since nothing was due. The same files read at 3%
  stop.
- **An action the store could not establish is another
  matter.** It is applied to no holding, with a link or
  without one, so the replay does not stop for it. The fourth
  part counts the holdings held through one.
- **Before this part the direction on such a session was
  noise.** The rebased close is the close times a ratio kept
  to ten digits, and misses the open by a part in a billion.
  On the fixture a price of Rs 80.80 read as a fall from
  Rs 80.800000000665: a sale was refused and a purchase
  filled.
- **A resize on a demerger's session buys.** On the fixture
  the Monday run on the session of ALOKTEXT's bonus and
  demerger used to sell a part. The holding is now worth a
  fifth less than it was sized for, and the run buys more.
  What it buys is paid nothing.
- **The broker answers one more question**, `from_open`. The
  cache's reader answers no: its candles come adjusted.
- **The note is reworded.** The cash is paid, and a share
  that stops trading is still held at its last close for
  good.

**The unsettled purchase, from the files to `refusals.csv`.**
No replay had produced one, so a fixture of its own now does.
Two shares are held at a third of the account each, and one
demerges a fifth on session 20. A third share is ranked for
the first time on that session. The run wants a third of the
account of it, sized on equity with the credit in it. The
cash covers that only with the credit, and the order is
refused whole, as `unsettled`. On the session after, it
fills. With `--scheme-fall off` nothing is credited: the
account falls by what was demerged, and the rules sell the
share for the gap.

**On the owner's files**, the store `b750fa22…`, in scratch.

- **Every action a replay applies, at each fall**, on a
  holding of 1, of 7 and of 101 shares. At the default that
  is 1,379 actions: 1,111 with a count, 130 with a rights
  factor and 139 with a scheme that is paid for. In all 4,137
  holdings the holding is worth what it was with its cash, to
  half a paisa a payment. Each `rights` and `scheme` row
  checks from itself. Where a scheme is paid for, what the
  factors leave of the last close is the session's open, to
  two parts in a billion. Every factor paid on lies between 0
  and 1. At 3%, 172 schemes are paid for. At `off` none is,
  and the counts and the rights issues are as they were.
- **What they take.** At the default the median action with
  cash takes 16% of the price. 49 schemes take more than
  half, and three leave a twentieth: PIRLIFE on 2011-12-23,
  SUVEN on 2020-01-21 and KESORAMIND on 2025-03-10. 17 rights
  issues take more than a fifth. The largest is SADHNANIQ's
  of 2026-02-18, at 73%: its factor is 0.270, and the share
  opened at 0.296 of its last close. TIL's of 2024-03-26 is
  next, at 72%.
- **The session of a scheme that is paid for.** Three of the
  139 have one price: RADIOCITY on 2023-01-13, GREENPLY on
  2014-11-26 and ZUARIAGRO on 2012-04-09. No order fills
  there. On 15 sessions the close is more than 5% above the
  open that gave the factor, and on 19 more than 5% below.
  PIRLIFE closed 51% above it, and SINTEX on 2017-05-25 44%.
  The Decision reads the factor from the open and from
  nothing later, so that move is the holder's, as any
  session's is.
- **For step 8 to check.** PIRLIFE and KESORAMIND opened
  within a paisa of a twentieth of the last close, and SUVEN
  within fifteen paise of it. Such an open may be a floor of
  the session that reopens a share, and not a price the
  market found. If it is, the cash paid there is too much.
- **The command, over three ranges.** The year of the first
  part's check holds no rights issue and no scheme on a
  holding: its trades, marks and events are that part's, byte
  for byte. Nor does 2024-06-05 to 2025-06-25, with four
  counts. From 2025-07-02 to 2026-12-23 a holding of 236
  LLOYDSENT is paid Rs 1,616.60 for a rights issue on
  2025-08-14, and one of 30 VEDL Rs 14,523.00 for a scheme on
  2026-04-30. Each is the store's factor on its session, at
  the store's last close, on the shares the trades had left.
  The cash of the marks rises by each on its day, and the
  cash ledger holds the two rows. Neither fell on a run date,
  so the owner's files have still refused no purchase as
  `unsettled`.

Suite: 1,256 pass, twelve of them new. 119 faults put into
the first two parts one at a time each fail a test: the first
part's were put in again, against the tests as this part
changed them. Two passed at first. No test held a one-price
day with no close before it, which fills both sides, and one
now does. The console's test did not see the two new totals
listed out of their place: its summary now holds a field the
console does not know, which must come after them.

**Accepted by the owner on 2026-12-28**, of the second part:
three readings of the link's safeguard. The replay stops when
a holding missed an action the replay applies. It goes on when
a demerger's fall does not exceed the replay's threshold, or
when no scheme is paid for at all. And it goes on past an
action the records did not establish: the fourth part counts
the holdings held through one. **The three opens at a
twentieth of the last close**, PIRLIFE's, SUVEN's and
KESORAMIND's, stay with step 8, as the owner asked.

**Step 6, third part: the share that stops trading.** For
each holding a replay over a store counts the sessions that
have passed without a trade since its company's last candle.
The count is read from the store on every session. Nothing is
kept from one session to the next that could say otherwise.

- **At the close of the 60th such session the holding is
  written down.** From that close it is marked at its last
  close times the recovery. It stays in the portfolio and no
  cash moves. The run of that session still read the last
  close whole. The next run reads the write-down, in the
  equity that sizes every position.
- **When it trades again the write-down is over**, at that
  session's open. It is quoted at the market, and a record
  that waited inside the halt takes effect there, on the
  count held throughout.
- **At the close of the 250th session it is written off.**
  The holding leaves the portfolio. Its shares at the
  written-down close enter the cash ledger under a note of
  their own, and the next session's run can spend them. At a
  recovery of 0 the holding goes and no row is written.
- **`closures.csv`** has a row for each of the three, and
  `events.csv` one for each write-down and each write-off.
  `trades.csv` has none, and the trade count does not move.
- **`--stopped-recovery`, `--write-down-after` and
  `--write-off-after`** set the three numbers. A summary
  names them as `stopped_recovery`, `write_down_after` and
  `write_off_after`. Both comparisons show them, and tell two
  replays apart by them. Over the cache each is refused.

**The 250th session and the 251st.** A company that trades on
a session has gone no session without a trade. So a share
that trades again on its 250th session is back in time: its
write-down ends at that open, and that close writes nothing
off. Its row in `closures.csv` gives 249 sessions, the ones
that passed without a trade. A share that first trades again
on the 251st was written
off the evening before, and that stands. The replay holds
none of it. A record that waited inside the halt never
reaches it. The company is ranked again like any other, once
it has traded in the five sessions before a run date. The
same holds at any other pair of thresholds.

**Temporary and final.** A write-down changes a mark and
nothing else. The shares, the cash and the ledgers are as
they were, and a return to trading undoes it whole. A
write-off changes the account: the shares go and cash comes.
It moves no equity, because the loss was taken at the
write-down. The summary keeps the two apart:

- `write_downs`, `write_downs_ended` and `write_offs` count
  each;
- `written_off` is what the holdings written off were worth
  at their last close, and `received_recoveries` the cash
  they brought. A write-down that ended in a return is in
  neither;
- `written_down_at_end` and `written_down_at_end_value` are
  the holdings still written down at the last close. Their
  loss is in the end equity, and no write-off has made it
  final.

**Beyond the Decision's words, in this part.**

- **A link ends a write-down as a trade does.** From the
  link's session the holding is the other company's. If that
  one has traded within the threshold, the write-down is
  over: at its open, or at its last close when it does not
  trade that day. The row is under the new name.
- **A holding written off before a link is not carried
  through it.** The link's safeguard then has nothing to
  stop.
- **A return's row gives the price as printed.** When an
  action took effect at that open, the price is of the new
  count and the row's shares are the old. `events.csv` has
  the count on the same date.
- **A write-off pays what the holding was marked at**,
  rounded to the paisa: one recovery, from the write-down to
  the write-off.
- **`events.csv` names no return.** A return moves neither
  shares nor cash.
- **The two fields of what is still written down** are not
  the Decision's. Without them a replay that ends inside a
  halt carries a loss its summary does not name.
- **A summary of a store written before this part** names
  none of the three numbers. Both comparisons read it as made
  otherwise: it held a stopped share at its last close for
  good.
- **Each option is refused over the cache**, even at its
  default value. A recovery outside 0 to 1, a write-down
  after no session, and a write-off not after the write-down
  are refused before anything is written.
- **A refusal's row** gives a stopped holding's written-down
  quote as `price`, and its last close as `prev_close`. The
  rules ask to sell such a holding at every run. Each order
  is refused as `no_price`, and `refused_no_price` counts
  them all.
- **The portfolio file** is written again when the last run
  date's own close writes a holding off.
- **The note** now says that a stopped share is written down
  and off at an assumed recovery. It still says what is
  missing: the count of the holdings held through an action
  the records did not establish.

**On the owner's files**, the store `b750fa22…`, in scratch.

- **Every halt, walked as a replay walks a holding**: 100
  shares, from the last candle on. 210 halts of 55 sessions
  or more ended in a trade. 16 of them were back before the
  60th session, and nothing is booked. 139 are written down
  and back in time. 55 are written off, and the company
  traded again later. Those 194 are counted by the store's
  company, and Context's 187 by ISIN. 581 more are written
  off and never
  traded again. 20 are still written down when the store
  ends. Each row agrees with the store in its last candle,
  its count, its price and its cash, and so does each day's
  mark.
- **About the 60th session the files hold both sides.**
  Three halts lasted 59 sessions, and nothing is written
  down. Two lasted 60: written down at that close, and back
  at the next open.
- **About the 250th they hold neither.** No halt lasted 249
  sessions or 250. The nearest lasted 248. A fixture alone
  shows the 250th and the 251st.
- **FORCEMOT** is written down at the close of 2024-01-19,
  to Rs 1,676.175 a share. It is back on 2024-02-14, after
  76 sessions, at Rs 4,400.00. It is never written off.
- **At 125 and 500 sessions**: 58 written down and back, 41
  written off that traded again, 557 that did not, and 36
  still written down at the end.
- **None of this store's 428 links takes one company's id
  into another's**, as the store reads them. So no holding
  changes company at a link here, and a fixture alone shows
  a return by a link.
- **The command.** From 2010-10-20 to 2011-10-26 one holding
  stops for long enough: 368 COMSYS, last traded on
  2010-11-24 at Rs 56.50. It is written down on 2011-02-18,
  and that day's mark is Rs 10,396.00 below the second
  part's. Every file is the second part's up to that date.
  Run on to 2012-01-25, the holding is written off on
  2011-11-28, and Rs 10,396.00 enters the cash ledger. At 5
  and 20 sessions and a recovery of a quarter it is written
  down on 2010-12-01 and off on 2010-12-23, for Rs 5,198.00.
  At a recovery of 1 the trades, the refusals and the marks
  are the second part's, byte for byte, and `events.csv`
  adds the write-down's row. At 0 that day's mark is
  Rs 20,792.00 below it, and the runs go on for eight months
  with the holding quoted at nought. Each of the range's 62
  orders refused for no price is quoted as its count says:
  20 at the last close, and 42 at half of it.
  The two later ranges of the second part's check hold no
  closure, and their files are that part's. A year takes as
  long to replay as it did.
- **Not seen through the command on these files**: a return
  to trading.

Suite: 1,278 pass, 22 of them new. 123 faults put into this
part one at a time each fail a test, at the first attempt.
One was a syntax error as first written, and was put in again
in a form that runs. 32 faults of the first two parts lay in
code this part changed: the walk's loop, the mark, the
summary's fields and the note. 31 were written again for it,
with one more of the walk's loop, and each of the 32 fails a
test as the tests now are. The one of the note's old wording
gave way to this part's two. The other 87 were not put in
again: their code is as it was.

**Accepted by the owner on 2026-12-28**, of the third part:
three readings.

- A write-off is valued at the holding's last close, and the
  cash it recovers is counted apart from it.
- A link ends a write-down when the company it joins the
  holding to has traded within the threshold.
- The summary keeps both fields of what is still written down
  at the end.

The answer came after the fourth part's first slice was
built. That slice rests on none of the three. **The fourth
part's readings were a separate decision**, as the owner
said. It follows the slice below.

**Step 6, fourth part, first slice: what the summary counts.**
The store's reader now says what its records left in a price,
for a session of a company:

- **an action of which nothing was applied**, under the
  status of its row in `factors.csv`: `no_face_value`,
  `count_test`, `premium_cut`, `no_premium` or `conflict`;
- **a scheme whose open rose**, as `rise`: "shares were
  cancelled, and the record does not say how many";
- **a record that came late**, as `late`;
- **a record whose wording did not read**, as `unread`.

Each is known from its session, or from the day its record
first came where that is later. The reader says nothing of one
before that day. A cut store says of each what the whole store
says, up to its cut.

A replay over a store lists in `events.csv` each holding that
was held into such a session. The row's kind is
`unresolved:<status>`, `unresolved:rise`, `late` or `unread`.
Its shares are those of the close before the session, the same
before and after. Its cash is nought. `last_close` is that
close and `factor` the session's open over it, as printed. For
a rise `factor` is the scheme's ratio, after the factors that
were applied. The summary counts the rows as
`held_through_unresolved`, `held_through_late` and
`held_through_unread`.

**New shares sold too soon.** From the session a split or a
bonus raises a holding's count, the replay keeps what a holder
could deliver: the count before it, and what was bought since,
less what was sold since. A sale beyond that, within seven
sessions, is counted. `sold_before_credit` is the number of
such sales. `sold_before_credit_value` is the shares beyond at
each sale's price, summed. The plan's test holds: a sale of
more than the old count within seven sessions of a bonus is
counted.

Both comparisons and the console show the five fields, after
`written_down_at_end_value`. A replay over the cache has none
of them. The note now says that these holdings are counted and
listed. It still says what is missing: how a share that is
back from a halt is sold.

**Nothing else moves.** A row changes no count, no cash and no
mark, and neither does a counted sale. On the owner's files
the trades and every day's mark are the third part's, byte for
byte, as given below.

**Beyond the Decision's words, in this slice.**

- **A wording that did not read is counted**, as a kind of
  its own. The Decision names the unresolved and the late. An
  unread bonus is in the price as they are.
- **A rise is counted with the unresolved**, as the Decision
  calls it, though its row in `factors.csv` is `ok`.
- **A late or an unread record is not counted where an action
  of its session gave every factor its wording is about.** It
  is then another wording of what was applied. An action of
  another session covers nothing, and neither does one that
  gave a part: a count, where the record is of a bonus and a
  rights issue.
- **Held through is held into the session.** A holding sold
  at that open counts: it carried the last close into it. One
  bought at that open does not.
- **A row is dated the day the replay could know of it.** For
  a record that came after its session that is the day it
  came. The shares are still those of the session's open, and
  the name is the one the session's prices were printed under.
- **A record without an ex-date is not counted**: no session
  can be named for it. Nor is a record that was withdrawn or
  repeated, nor one whose company has no close before it.
- **At a link.** The owner accepted of the second part that
  a holding carried past such an action is counted. Where and
  how is this slice's: on the link's session, under the new
  name, once for each such thing of that company since the
  holding's own last candle. An action on the link's own
  session is listed once, as any holding's.
- **Not listed, and it should be**: such a holding, where the
  other company's record is first published after the link.
  On the link's session the record had not come, and when it
  comes the holding is the new company's. A test holds this as
  it is. The owner's store has no record that came after its
  session, and no link that joins two ids.
- **A record's session is its symbol's first from the
  ex-date, in the company as a link has made it.** Where the
  symbol traded as a company of its own before a link joined
  it to an older one, the session is that company's, and not
  the link's.
- **Seven sessions** are the session of the action and the
  seven after it. Read as that session and six more, the
  owner's files give 9 sales where this reading gives 13:
  four fall on the seventh session after.
- **A second rise inside the seven sessions** starts them
  again from the whole count before it, the first rise's new
  shares among them. That counts too little.
- **A rise in the count is a split or a bonus.** A
  consolidation starts nothing, and a rights issue raises no
  count in a replay.
- **`events.csv` has no row for a counted sale.** The sale is
  in `trades.csv`, and the count's row in `events.csv`.
- **The count is of holdings.** A share that was not held is
  not counted, and its price was still read by the ranking as
  printed. Where the open fell by more than the gap rule
  allows, that rule keeps the share out for its 90 sessions.
- **The five names of the fields** are not the Decision's.

**On the owner's files**, the store `b750fa22…`, in scratch.

- **The reader finds 283 sessions of a company**, each under
  one kind: 245 unresolved actions, 16 rises, 18 unread
  records and 4 late ones. The unresolved are 162
  `no_face_value`, 39 `count_test`, 26 `premium_cut`, 13
  `no_premium` and 5 `conflict`. None is known later than its
  session. 76 open more than 10% from the last close, 93
  between 3% and 10%, and 114 nearer.
- **Of the 7 late notes 4 are counted.** SHRENIK's two are
  another wording of an action that was applied, and LITL has
  no close before its date. **Of the 26 unread notes 19 are
  counted**, as 18 sessions: ZUARI's two say the same of one.
  The other seven are of HDFC's funds, which are no company
  of the store. Every late or unread note with an ex-date is
  one of these.
- **The large ones that no record established.** SYMPHONY on
  2012-02-15 and KSCL on 2014-01-27 open at a fifth of the
  last close. INFY on 2015-06-15, CONCOR on 2018-06-26 and HAL
  on 2023-09-28 open at a half. AURUM on 2022-04-12 opens 21%
  down. SYMPHONY's, HAL's and AURUM's records were first
  published on their session. In the other three NSE's field
  cut the wording short: `FV SPLIT FROM RS10 TO RS`,
  `AGM/DIV-RS 29.50/BONUS`, `FV SPLT FRM RS 10/- TO RS`. Among
  the rises are UEL at 3.5 times, SUMEETINDS at 10.9 and
  EASTSILK at 13.3. Each is a candidate for a row of the
  owner's in `docs/nse-overrides.csv`. None is added here: a
  row needs a source the owner has checked.
- **Records without an ex-date**: of 192, nine have a session
  on or after their record date. Four of those open more than
  10% from the last close and are not another wording of an
  action. Two are the rises of SUMEETINDS and EASTSILK, which
  are counted. DSKULKARNI 2026-08-03 and BURNPUR 2026-08-11
  are not.
- **The whole range, replayed on the third part's commit and
  on this slice**: 2010-10-20 to 2026-12-23, 845 run dates
  and 4,011 sessions, on a starting cash of Rs 10,00,000.
  `trades.csv`,
  `refusals.csv`, `closures.csv`, `equity.csv`,
  `equity_daily.csv`, `weekly.csv` and the ledgers are the
  same, byte for byte. `events.csv` has three rows more and
  the others as they were. The summary differs in the five
  fields and the note.
- **Three holdings were held through an unresolved action**,
  all in 2022: NGIL on 03-30 and HILTON on 10-20, each
  `no_face_value`, and DUCON on 04-18, `count_test`. Their
  opens are 8.9%, 5.2% and 2.0% below the last close. None
  was held through a late or an unread record, a rise, or one
  of the 76 that open more than 10% away.
- **The three, counted apart from the harness.** The
  positions were built again from `trades.csv`, the count
  rows of `events.csv` and the write-offs of `closures.csv`,
  by every name a company was printed under, and tested
  against all 283 sessions. A share was held into these three
  and no other.
- **13 sales sold new shares too soon**, of the 46 counts a
  split or a bonus raised: 7 exits and 6 resizes, for
  Rs 2,56,931.08 of shares beyond what could be delivered,
  among 10,282 trades. The same 13 and the same sum come from
  the replay's own `trades.csv` and `events.csv`, counted
  apart from the harness. The four on the seventh session
  after are Rs 24,429.68 of it. Two of the
  exits were for a gap, and the gap was the market's: each
  share closed about 20% up on the session of its split.
- **Not seen through the command on these files**: a row for
  a late record, an unread one or a rise, and a row at a
  link. Fixtures alone show them.
- **Nothing is claimed of the time a replay takes.** Each of
  the three ran beside other work.

Suite: 1,292 pass, 14 of them new. 115 faults put into this
slice one at a time each fail a test. Of the first 110, nine
passed at first.

- Two were of the reader. No fixture had an action on one
  session and a late record on another, nor a record of two
  things of which an action gave one. One now has both.
- One was of a row's name: a company is now renamed before
  its late record comes.
- Four were of the link. The test now holds an action on the
  old symbol's last session and one on the link's own.
- One was a guard that did nothing, and it is gone.
- One was the session's number, which a call could give
  wrongly. The open now numbers itself.

The guard's fault went with the guard. Four were added, and
all 113 were put in against the tests as they now are.

**One fault no planted fault showed.** A scratch fixture of a
record first published after a link found the record twice:
on its own session, and again on the link's, against the
older company's last close before its halt. The reader now
looks for the symbol's first session from the ex-date in the
company as the link has made it, and a test holds it. Two
faults of that line each fail it, and the reader's 45 others
were put in again. On the owner's store the reader's answer
is the same 283, line for line, so the replays above stand.

Six faults of the earlier parts lay in text this slice
changed: the console's list, the note and the summary's
fields. Five were put in again as the code now reads, and
each fails a test. The sixth, of the note's old wording, gave
way to this slice's two.

**Accepted by the owner on 2026-12-28**, of the fourth part's
first slice: three readings.

- A wording that did not read is counted apart, as
  `held_through_unread`.
- A record without an established session of effect is not
  counted. **DSKULKARNI 2026-08-03 and BURNPUR 2026-08-11
  stay with step 8**, as the owner asked.
- Seven sessions are the action's session and the seven after
  it. The 13 early sales stand, and not the 9.

**A follow-up, as the owner asked**: the count that is too
low where a second rise falls inside the seven sessions of a
first. Nothing is built for it yet. The slice's other readings
were not put to the owner one by one, the unlisted holding at
a link among them. They stand as written above.

**Step 6, fourth part, second slice: the sale of a share that
is back.** A measurement. No rule is changed, and no code.

**Where a replay and the weekly run can part.** For a holding
still held, in one place. The replay ranks the companies that
traded in the five sessions before a run date, and the weekly
run ranks what its list names. A holding the replay's list
has dropped is asked to leave as `unranked`, before any other
rule is looked at. The order can fill only on a run date on
which the share trades again, after five sessions or more
away. Its reason says whose rule it is:

- `unranked:history`: the share is short of the run's 127
  candles. The weekly run sells it by the same rule.
- `unranked:below_ma100` and `unranked:gap`: the list dropped
  it, and the weekly run's own rule of that name sells it too.
- `unranked:not_in_universe`, and `unranked:` with any other
  entry filter, as `volume` or `non_compliant`: a cause the
  weekly run lacks, called the five sessions alone below.
  The weekly run would rank the share. Whether its rank
  cut-off or its trailing stop would then sell it was not
  evaluated: the replay looks at neither for such a holding.
  Under `not_in_universe` the share fails no entry filter,
  so the trend average and the gap rule would keep it. Under
  `volume` it is above its trend average, and its gap was
  not looked at. Under `non_compliant` nothing was.

**A holding written off is the other place.** The weekly run
would still hold the shares if the company traded again. In
the five replays below 40 holdings were written off, of 11
companies. None of the 11 has a candle after its write-off.

**Method.** The whole range was replayed on each weekday, on
a starting cash of Rs 10,00,000. Wednesday's is the first
slice's last replay, made before that slice's last two edits:
a docstring, and one line of the reader, which reads the same
283 on this store. The other four are on the code as pushed.
Each summary names the store `b750fa22…`.
For each replay the positions were built again from its
`trades.csv`, the count rows of `events.csv` and the
write-offs of `closures.csv`, and each holding's sessions
without a trade were read from the store's candles. On every
weekday the halts of 60 sessions or more are as many as the
write-downs of `closures.csv`, and those of 250 as many as
its write-offs.

|                                    | Mon    | Tue    | Wed    | Thu    | Fri    |
|------------------------------------|--------|--------|--------|--------|--------|
| Run dates                          | 844    | 845    | 845    | 837    | 790    |
| Trades                             | 10,165 | 10,104 | 10,282 | 10,090 | 9,890  |
| Halts of a holding                 | 37     | 28     | 28     | 32     | 22     |
| of them back while it was held     | 30     | 20     | 18     | 23     | 16     |
| of them after six sessions or more | 7      | 5      | 1      | 4      | 1      |
| of them written off                | 7      | 8      | 10     | 9      | 6      |
| Orders for the five sessions alone | 16     | 13     | 11     | 18     | 9      |
| refused, the share had no price    | 15     | 12     | 11     | 18     | 9      |
| refused, the day was locked        | 1      | 1      | 0      | 0      | 0      |
| filled                             | 0      | 0      | 0      | 0      | 0      |
| Sales as `unranked:history`        | 8      | 5      | 3      | 3      | 4      |

**What the five replays show.**

- **No sale was made for the five sessions alone.** The five
  replays made 50,531 trades and formed 67 such orders: 51
  as `not_in_universe`, 9 as `non_compliant` and 7 as
  `volume`. 65 found no price: the share was still away, and
  no rule could have sold it. One more order, on a Friday,
  read `unranked:below_ma100`, and found no price either.
- **Two found the share back on the run date itself**, and
  were refused because the day was locked against a sale:
  SABEVENTS on Monday 2022-01-24, back after nine sessions,
  and SHEKHAWATI on Tuesday 2024-09-10, back after nine
  sessions and a consolidation of ten into one. These are the
  only two orders under such a cause that met a price. Both
  read `not_in_universe`: the trend average and the gap rule
  would have kept the share that day, and the rank cut-off
  and the trailing stop were not evaluated. In both, the
  run's own rules asked for the sale from the next run date:
  `unranked:history` for the one, the trailing stop for the
  other. Each was refused for weeks more, locked or without
  a price.
- **23 sales were made as `unranked:history`**, of shares
  with 77 to 126 candles of the 127. 22 had traded in the
  five sessions before. One, VIPULLTD on Thursday 2015-04-23,
  was back that day after 55 sessions, out of the list and
  short of history at once. The weekly run would make all
  23, on candles that hold the same sessions. Kite's candles
  were not compared.
- **After a halt of five sessions or fewer** a holding was
  kept, resized, sold by an ordinary rule or as short of
  history, or its order was refused on a locked day.
- **No holding came back from a write-down**, on any
  weekday. Each one written down was written off: 7, 8, 10,
  9 and 6. A return from a write-down is still shown by
  fixtures alone.

**Across the whole store**, whatever a replay holds. Since
2010-10-19 a company traded again after five sessions or more
away 6,385 times. On 176 of them it had its 127 candles: 105
Mondays, 31 Tuesdays, 16 Wednesdays, 14 Thursdays and 10
Fridays, of 160 companies. Only on such a day, where it is a
run date, can the five sessions alone sell a holding. The
five replays held a share on two of them, the two above.

**Not measured.** On those same days the replay cannot buy a
share that the weekly run could rank. It is in the list again
at the next run date. Whether any of the 176 would have been
bought was not looked at. Nor was any setting but the
default, or any threshold of the stopped share but 60 and
250.

**The note is as it was.** It still says that the sale of a
share that is back has not been looked at. Its last wording
is the next slice, with the owner's word on when a figure may
be quoted. No return is quoted here, and nothing is claimed
of the time a replay takes.

**Accepted by the owner on 2026-12-28: the sale of a share
that is back stays as built.** No rule is changed. No sale
was made for the five sessions alone among 50,531 trades, and
the owner took that as enough. It closes what was left open
for step 6 when the owner first accepted that sale. Three
limits are recorded beside it, as the owner asked:

- **The 67 exit orders are a possible divergence from live
  trading.** They are those of five replays of the whole
  range, at the default settings, on the store `b750fa22…`.
  Other settings and another store were not replayed.
- **What the weekly run's other rules would have decided is
  not measured**: its rank cut-off and its trailing stop, for
  a holding the replay asked to leave.
- **Whether a share that is back would have been bought is
  not measured.** The replay does not rank it on the run date
  on which it first trades again.

**Step 6, fourth part, third slice: the note's last
wording.** The note that a store's summary carries is
reworded. Nothing else is changed: no rule, no field, and
nothing a replay writes but the note in `summary.json`.

- **Its lead is "Not validated yet"**, in place of "Not a
  result yet". The account between two runs is built. What a
  figure still waits for is step 8, none of whose five checks
  has been run.
- **Its body is as it was**: each date's own companies, the
  share count, the cash of a rights issue and of a demerger,
  the write-down and the write-off at a recovery that is an
  assumption, and what the summary counts.
- **One sentence is new**, in place of the one that said the
  sale of a share that is back had not been looked at. It
  gives the rule and not the measurement above, since the
  note goes with every replay, at any settings: a company
  that traded in none of the five sessions is not bought and,
  if held, is asked to leave, a rule the weekly run does not
  have. The sentence points at no file. An `unranked` reason
  in `trades.csv` is not that rule's mark: all 23 such sales
  of the five replays were short of history, which the weekly
  run sells too. The second slice says how each cause reads.
- **Its last sentence is "Quote a figure of this summary only
  with this note"**, in place of "Quote no figure of this
  summary".

**Put to the owner: the last sentence.** The owner deferred
the reporting of a return three times: twice until step 6 was
complete, once without a term, and never to step 8. With this
slice the four parts of step 6 are built. So the note no
longer forbids a figure. It asks that one be quoted with the
note, whose lead says that the store is not validated. If the
owner would keep every figure back until step 8, the last
sentence goes back to what it was, and the lead stays.

**No figure is quoted here.** The five replays of the second
slice carry the old note, and Wednesday's is of the earlier
code. A figure, once the owner asks for one, comes from a
replay of the code as pushed.

**The suite**: 1,292 tests pass, as many as before, with
`ruff`, `ty` and the hooks. The test of the note pins its
lead, each sentence of its body and its last sentence, and
that the three old wordings are gone. The table `run` prints,
`compare` and both pages of the console are tested on the new
lead. No replay of the owner's files was made for this slice:
it changes one constant.

**What step 6 leaves open.** Nothing of the plan's. Three
follow-ups stand, none of them built:

- the count of new shares sold too soon is too low where a
  second rise falls within seven sessions of a first, which
  the owner asked to have kept;
- a holding that a link carried past a session whose record
  was first published after the link is not listed;
- nothing yet guards a replay of one source against writing
  over the results of another. It is to be closed before
  step 8.

The reporting of returns and the time a replay takes come
next. The owner deferred both until step 6 was done.

**Accepted by the owner on 2026-12-28: the note's three
wordings, and step 6 as complete.** A figure of a store's
replay may now be quoted, labelled as preliminary and
unvalidated. Until step 8 is complete:

- every reported figure goes with the summary's note;
- a figure may be used for research and for comparisons;
- none is presented as validated performance, or as evidence
  that anything is ready to trade live.

The three follow-ups above stay recorded, as the owner asked.

**Step 7, docs.** Of the plan's three files, one needed
writing.

- **`.env.example` and `.gitignore` needed nothing.** Step 2
  gave the first its setting, `NSE_FILES_DIR`, and the second
  its rule for `.cache_nse/`. The example is still what the
  settings generate, and git ignores a file of the store.
- **`ONBOARDING.md` has the module in its table**, and among
  the decisions not to undo: the import boundary, prices as
  of the date, no adjustment without a record, a source for
  every row of the overrides table, a result that names its
  store, and the four cases that stop a replay, each of
  which the owner accepted.
- **Its table of files** has what `fetch` and `build` write,
  the two tables in `docs/`, and `events.csv` and
  `closures.csv` of a replay.
- **Under Backtesting** it has the three commands, what each
  refuses, and that each loads the settings, so that the two
  Kite fields must be set though nothing is asked of Kite.
  A `fetch` leaves the days of the last week unsettled, and
  a `build` ends before them: the guide says so. Then the
  account between two runs, the list that is not the weekly
  run's, the owner's rule for quoting a figure, and the trap
  of one label for two sources.
- **It says that `check` is not built.** The Decision names
  it as the module's third command. It belongs to step 8.
- **Beyond the plan's three files**: the module list of
  `README.md` gains the module, and the glossary two words.
- **The docs hold no figure of a replay**, no time one takes
  and no digest of a store.

**Accepted by the owner on 2026-12-28: step 7, and how the
guard is to work.** A refusal, with a directory's name left
as it is. Four rules, as the owner gave them:

- the same source under the same label and dates replaces
  what is there, as before;
- another source under the same label and dates is refused,
  with an error that says to choose another label;
- a summary that names no source is read as Kite's;
- under `--weekdays` every destination is looked at before
  anything is written, the combined summary's among them.

**The guard, as built.** It closes the follow-up recorded in
step 5's third part.

- **One list of what a command writes**: the directory of
  each replay and, under `--weekdays`, the combined
  summary's. The command looks at each, and then writes into
  that same list.
- **It looks after every replay is built and before the
  first is begun.** A replay empties its `state/` as it
  starts, so a later look would find the other's result
  already damaged.
- **What a directory holds is what its `summary.json`
  says**: its `source`, and Kite's where it names none.
- **The refusal** names each directory that is taken and
  both sources. It says that nothing is written and to pass
  another `--label`, and the command ends with status 1.
- **It acts on both sources.** A replay of the cache is
  refused a directory that holds a store's result, as a
  store's is refused the cache's.
- **A replay of one store over a result of another store**
  is of the same source, and goes ahead.

**Beyond the owner's four rules**, three readings:

- **A directory with no `summary.json` holds no result**,
  whatever a replay that stopped left in it. The command
  goes ahead.
- **A summary that does not read stops the command.** It
  cannot say what it is a result of, and may be the other
  source's. The message names the file, and says to move the
  directory away or to pass another label.
- **One label over other dates on the other source is not
  guarded.** It names another directory, so nothing is
  replaced. `compare` still finds a result by its label and
  takes the newest, whatever its source. The guide says to
  give a store's replays labels of their own.

**The suite**: 1,305 tests pass, 13 of them new, with
`ruff`, `ty` and the hooks. The new ones plant a summary by
hand in a destination and run the command, on each source.
The refused command leaves that directory byte for byte, its
`state/` too, and makes no other. Seven faults planted by
hand each fail a test: the comparison turned round; a summary
without a source read as a store's; the combined directory
not looked at; only the first looked at; each looked at only
as its replay begins; a directory with no summary refused;
and a summary that does not read taken for the command's own.
No replay of the owner's files was made.

**What step 6 leaves open now**: two follow-ups, neither
built. The count of new shares sold too soon is too low where
a second rise falls within seven sessions of a first. A
holding that a link carried past a session whose record was
first published after the link is not listed.

**Accepted by the owner on 2026-12-28: the guard's three
readings**, and the overwrite follow-up is closed. Step 8
begins with `check`. The owner's rule for it: a check that
passed, a check that found a difference, and a check that
could not run because what it compares with is missing are
three things, told apart. A Kite cache that is missing is
never reported as a validation that succeeded. The warm of
Kite's index waits until the command is ready. The two
follow-ups of step 6 stay open, and so does the rule for
quoting a figure.

**Step 8, first part: `check`, the calendar and the index.**
The module's third command. It reads the store and the Kite
cache, and writes into neither.

- **Three outcomes a check**: `passed`, `differs` and
  `not run`. The last line counts each. The command ends
  with status 0 only when every check ran and passed, and
  with 1 otherwise.
- **`calendar`**, of the store alone: every day from its
  first to its last is a session or a holiday, and the
  NIFTY 50 has its row under one of its three names. A day
  that is neither is listed with what was found of its two
  files.
- **`index-kite`**, the store's index beside the Kite
  cache's candles of the NIFTY 50. From the cache's first
  candle to its last, as far as the store reaches, it lists
  a session the cache has no candle of, a candle on a day
  that is no session, and a close that differs at the paisa.
- **What is missing is `not run`**: no instrument list in
  `CACHE_DIR`; a list that does not read, or names no index
  called NIFTY 50; no candle file under the index's token; a
  file with no candle, or one that does not read. The line
  names the file.
- **The reports** are in `NSE_FILES_DIR/check/`, beside the
  store and never in it: `checks.csv`, and a file a check
  with what it found. Each run writes them again. The first
  line printed and the first row of `checks.csv` name the
  store that was read, by the digest of its manifest.
- **It imports nothing of a run.** The module still brings
  in only the settings and the logging, so it reads the
  cache's two kinds of file as the CSV they are. A test
  holds the names it reads to those `backtest warm` writes,
  and runs the check on a cache that `warm` wrote.

**Beyond the owner's words, seven readings**:

- **A part of the range is `not run`**, however well it
  agrees. `index-kite` passes only when every session of the
  store was compared. Sessions that the cache's candles do
  not reach were not, and the line counts them.
- **A cache with no day of the store** compares nothing, and
  is `not run`.
- **A difference in the part compared is `differs`**, and
  the same line counts the sessions that were not compared.
- **A check has one outcome.** So on the owner's files the
  last line says `not run 0` while 2,902 sessions were not
  compared: `index-kite` differs, and its own line counts
  them.
- **No tolerance.** Closes are compared at the paisa. A
  tolerance is the owner's to rule.
- **A list is not a check.** The runs of three or more
  weekday holidays are printed with a count and no verdict,
  and do not move the status: nothing says how many there
  should be. A weekend neither lengthens a run nor ends it.
  A session ends it, and so does a day that is neither a
  session nor a holiday.
- **Only an index of the NSE is taken** from the instrument
  list. The harness falls back on any instrument of the
  name. A share that goes by it is no witness of the index.

**What it says of the owner's files**, run on a scratch copy
of store `b750fa22` beside the owner's Kite cache, which was
only read. The command ended with status 1.

- **`calendar` passed**: 6,202 days from 2010-01-01 to
  2026-12-24, with 4,213 sessions and 1,989 holidays. The
  index is S&P CNX Nifty on 794 sessions, CNX Nifty on 662
  and Nifty 50 on 2,757.
- **`index-kite` differs.** The cache holds the NIFTY 50
  from 2021-09-14 to 2026-12-24. Each of the store's 1,311
  sessions of that span has a candle, and no candle is on
  another day. 1,294 closes agree. 17 differ, each Kite's
  one paisa below NSE's, all from 2021-09-27 to 2022-02-07.
- **2,902 sessions were not compared**, 2010-01-04 to
  2021-09-13: the cache does not reach them. So the index is
  not validated, and would not be if the 17 agreed.
- **One run of weekday holidays**: 2014-10-02 to 2014-10-06.
- **The 17 are Kite's, and not this cache's alone.** The
  research kit's Kite history, fetched on 2026-12-23, gives
  the same 17 closes. Against that history, which reaches
  back to 2005, 168 closes of the store differ at the paisa:
  115 by one paisa and 53 by 5 or 6 paise, each Kite's the
  lower. So a warm back to 2010 is expected to end as
  `differs`.
- **`warm` replaces a candle it holds** with the one it
  fetches for the same day. The 17 stay only if Kite still
  gives them.
- **An observation, and not a cause**: each of the 115 is
  what NSE's close becomes when it is held as a 32-bit
  number and cut at two decimals. 1,534 other closes would
  be cut the same way, and agree.
- **A correction above**: step 3's record of the index said
  that 4,158 closes agree to the paisa with the kit's
  history. 4,043 do. It is corrected where it stands.

**The suite**: 1,325 tests pass, 20 of them new, with `ruff`,
`ty` and the hooks. The new ones build a store and a cache to
order and run the command. 30 faults planted by hand each
fail a test. Among them: a cache that is missing passing; a
part of the range passing; a paisa let through; a session or
a candle that one side lacks not listed; a check not run
ending the command well; and the reports written into the
store.

**What step 8 leaves to do**: the index back to 2010, once
Kite's candles of it are in the cache; the lists of the data,
which are the factors beside their moves, the unresolved
records, the unexplained moves, the links and the comparisons
with the research build; the engine on the same candles; the
differences explained; and the six sensitivity runs.

**Accepted by the owner on 2026-12-28: three readings of
`check`, with one clarification, and an option to warm the
index alone.**

- **The three**: a part of the range that agrees is
  `not run`; closes are compared at the paisa, with no
  tolerance; a check has one outcome.
- **The clarification**: a partial comparison that finds a
  difference is `differs`, and one that finds none is
  `not run`. The shortfall of what was compared is always
  shown. That is what is built, so `check` does not change.
- **Three readings stay the build's**, and are not ruled on:
  a cache with no day of the store is `not run`; a list is
  not a check; only an index of the NSE is taken.
- **The one-paisa differences wait.** The owner assesses
  them once the whole history is in hand. Until then prices
  are compared exactly, and no criterion is relaxed.
- **`backtest warm --index-only`**, for the owner to run.
  Three requirements: it fetches the index and downloads no
  share; it keeps what the cache holds, and `warm` without
  the option stays as it is; and it reaches back to 2010.
  The cache is not warmed by the build.

**Step 8, second part: `warm --index-only`.** For the owner
to run. The build did not run it, and did not log in to
Kite.

- **It asks Kite for its instrument list and for the
  index**, in requests of 1,900 days, up to the day before it
  runs. `--history-days 6400` is four requests for the index,
  and from 2026-12-28 reaches back to 2009-06-20.
- **NSE's list is not read**, so the saved universe is not
  written again.
- **Every other file of the cache stays byte for byte**: the
  instrument list, each share's candles, the saved universe
  and the day's checklist.
- **The index's file is merged as `warm` always merges.**
  Candles outside what Kite answered stay. A candle of the
  day itself is dropped (ADR-037).
- **`warm` without the option is as it was.** Its tests are
  unchanged, and the command without the option now has a
  test of its own.
- **Every index it is asked for must come, or it ends with
  status 1.** Where Kite's list lacks the regime index or
  one named with `--index`, it stops before anything is
  written. Where Kite gave no candle for one, it says which.

**Beyond the owner's three requirements, five readings**:

- **A candle the cache holds for a day Kite answers again is
  replaced by Kite's.** That is how `warm` merges, and the
  option does not change it. Every other row is kept.
- **An instrument list the cache holds is not written
  again.** A replay over the cache reads that list beside
  the shares' candles, and none of those was fetched. Where
  the cache holds no list, one is written: `check` and a
  replay find the index by it.
- **"The index" is the regime index**, `INDEX_SYMBOL`. That
  is the NIFTY 50 unless the settings say otherwise, and
  `check` reads the NIFTY 50.
- **`--index NAME` beside the option** fetches that index
  too, and still no share.
- **An index that does not come is an error.** A warm of
  the universe warns of an `--index` that Kite does not
  list, and passes over a name Kite gave no candle for. It
  still does both.

**Two things a longer index changes**, read in the code and
not mended:

- **`run --source kite` starts where it is asked.** A replay
  over the cache is moved forward to the index's 201st
  candle, which is 2022-07-04 on the owner's cache today.
  With the index back to 2010 a `--from` before that day
  stands, and the first run dates fall where the shares' own
  candles are few. No such replay was made.
- **A weekly run can cut the file back.** When the close of
  the first day it compares with Kite's differs, it deletes
  the candle file and fetches its own window. `check` then
  counts the sessions it could not compare, and the warm is
  run again.

**A rehearsal of the owner's check**, in scratch: the copy
of store `b750fa22` beside an index file put together from
the research kit's Kite history, up to 2021-09-13, and the
owner's cache after it. `calendar` passed. `index-kite`
differs: each of the 4,213 sessions has a candle, no candle
is on another day, and 168 closes differ, by 6 paise at
most. That is what to expect of the owner's warm if Kite
answers as it did on 2026-12-23: `differs`, with nothing
left uncompared.

**The suite**: 1,336 tests pass, 11 of them new, with
`ruff`, `ty` and the hooks. A fake Kite stands in for the
login. 19 faults planted by hand each fail a test. Among
them: a share fetched all the same; the list written again;
a held candle thrown away; NSE's list read; an index that
did not come ending the command well; and `warm` without the
option changed.

**Accepted by the owner on 2026-12-28: how `warm --index-only`
merges, and two follow-ups.**

- **The merge is accepted**, with what it replaces: a candle
  the cache holds for a day Kite answers again is Kite's
  latest answer from then on.
- **Two follow-ups are open**, both from *Two things a longer
  index changes*, above. A weekly run can cut the lengthened
  index back to its own window, which the owner names in
  particular. A `run --source kite` with an early `--from` is
  no longer moved forward.
- **Nothing is relaxed.** Closes are compared exactly, and
  the criteria of the Validation stand as written.
- **The rest of step 8 goes in one push.** The owner asked on
  the same day that no part of it wait for a yes.

**The owner's check, on 2026-12-28.** The owner ran `build`,
`warm --index-only` and `check` on the real files and Kite.

- **The store** is `b750fa22…456c`, as the scratch build
  named it.
- **`calendar` passed.**
- **`index-kite` differs, in full.** All 4,213 sessions were
  compared and none is missing on either side. 4,045 closes
  are equal. 168 differ: 115 by one paisa, 45 by five and 8
  by six, and in each Kite's close is the lower. The command
  ended with status 1.
- **It is the rehearsal's list.** The owner's report file,
  `index-kite.csv`, was read here: it is the rehearsal's,
  byte for byte.
- **The owner's own statement**: the 1,311 candles the cache
  held before the warm are unchanged.
- **So the first of the five checks has run and has not
  passed.** The plan asks for equal closes. In the owner's
  words the history's coverage is confirmed and "strict
  price validation remains open". What a paisa or six is
  worth is the owner's to rule.

**Step 8, third part: the lists of the store's own tables.**
`check` makes seven more lists. Each reads the store and
nothing else, has a count and no verdict, and leaves the
command's status as the checks set it.

- **`factors`**: every action that was established, beside
  the move from its last close to its open. `applied` is
  what a replay multiplies an earlier price by, at a scheme
  fall of 10%. `left` is the move over that: the market's
  own, or what no factor explains. `last_session` shows a
  move across a halt.
- **`unresolved`**: every action of which nothing is
  applied, with its status, its move and the count its
  records gave. A rights issue with no face value has its
  factor at a face value of Rs 1 and of Rs 10, as *Adjustments
  need a record* asks; `none` is an offer at or above the
  close.
- **`record-notes`** and **`waiting`**: the records that
  made no action, as the store notes them, and those still
  waiting when it ends. Each waiting record says why: its
  ex-date is after the store, the store holds no company
  under its symbol, or the symbol has not traded since.
- **`link-notes`**: what the links left open, with the
  links counted by kind.
- **`no-isin`**: the symbols that stopped trading before
  2011-06-22, as *The store* asks, each with the last
  session of its company under any symbol.
- **`first-sessions`**: each company with its first
  session. The line names the three days after the store's
  first on which the most first trade.

**Readings beyond the Decision, and this build's**:

- **The rights factor is one function now.** The builder
  and the list both call it. The store built again in
  scratch from the owner's files is `b750fa22`, byte for
  byte. Before that the list's reading was put to the
  store: it gives the stored factor for each of the 134
  established rows with a price paid.
- **The two factors are given only to an action that waits
  for its face value alone.** One that also failed at the
  open, or whose premium was cut, has its offer and no
  factor.
- **A move is shown to six figures**, and a factor as the
  store holds it, to ten.
- **"Unresolved record" is read as three lists**: the
  actions of another status, the notes, and the waiting
  records.
- **A table the lists cannot read** ends the command with
  an error and no report, as a store that does not read
  does.
- **`traded_since`**, a waiting record whose symbol has
  traded from its ex-date on, is what this builder never
  leaves. It is looked for all the same.

**What the lists say of store `b750fa22`**:

- **1,456 actions established**: 1,111 with a count factor,
  130 with a rights factor, 212 with a scheme's ratio. Of
  the schemes a replay pays for 139, and leaves in the
  price 57 that fell less or not at all and 16 that rose.
- **The three openings kept for this step** are there:
  PIRLIFE on 2011-12-23 at 0.0500 of its last close, SUVEN
  on 2020-01-21 at 0.0504, KESORAMIND on 2025-03-10 at
  0.0500. Each is paid for. Whether such an open is a floor
  and not a price is not settled by a list.
- **245 actions unresolved**: 162 with no face value, 39
  that failed at the open, 26 with a premium cut, 13 with
  none, 5 in conflict. Of the 162, six give no factor at
  either face value, and for 72 the factor at Rs 10 is below
  0.95. The largest gaps between the two values are
  GISOLUTION on 2023-04-18, 0.47 against 0.92, and ASHIMASYN
  on 2015-10-30, 0.34 against 0.77.
- **256 notes**: 192 with no ex-date, 26 unread, 24
  withdrawn, 7 late, 3 repeated, 2 on a first session, 2
  days without a record file. DSKULKARNI and BURNPUR are
  among those with no ex-date.
- **180 records wait**: 109 whose symbol has not traded
  since, 70 under a symbol the store does not hold, and one
  dated after the store.
- **428 links**: 395 from NSE's list, 16 by ISIN, 11 the
  owner's, 6 by the issuer. Four notes: three pairs of the
  list that never met, and DTIL, which came back.
- **85 symbols without an ISIN**, as the Decision says. 44
  are of a company that traded on under another symbol and
  an ISIN. 41 are not, FTCPOF3YDV and FTCPOF3YGR among
  them: those are the ones to read.
- **3,280 companies.** 1,287 first trade on 2010-01-04. Of
  the 424 that first trade in 2026, 125 do on 2026-08-17
  and 87 on 2026-04-20. NSE's price file gives each of
  those 212 a previous close on that day, and half of each
  day's open within 1.1% and 2.5% of it: shares that had a
  price before NSE's files held them, and no new issue.
  What the exchange did on the two days is not looked up
  here. A company is ranked only once it holds the candles
  the rules ask for, so none is ranked on those days.

**The suite**: 1,352 tests pass, 16 of them new, with
`ruff`, `ty` and the hooks. 42 faults planted by hand each
fail a test. Among them: the builder's factor changed; an
unresolved action among the factors; the scheme left out
of what is applied; the price paid without the face value;
the owner's price paid read as a record; a link not
followed; and a table read without its columns.

**Step 8, fourth part: the moves no action explains, and the
wordings.** `check` makes two more lists, which read more
than the store: one the Kite cache, one the bundles.

- **`unexplained`**: every open that lies further from the
  last close than the widest daily band and one tick allow,
  20% and Rs 0.05, on a session with no action. Beside it:
  the last session and how many sessions lie between, the
  store's notes of records under the symbol, and Kite's
  move, which is the same open over the same close in the
  cache's candles.
- **`wordings`**: every wording in a bundle's record file
  that carries a ratio or a pair of values and says nothing
  of a share's capital. The builder passes such a row over
  as it does a dividend, so the store holds no trace of it.
  The list reads the bundle of each session. It is what
  *What this does not mend* asked of step 8.
- **A list can be `not made`.** Where none of the bundles
  is there, `wordings` says so on its line, in `checks.csv`
  and in the closing count, and has no file. An empty list
  and a list that could not be made are two answers.

**Readings beyond the Decision, and this build's**:

- **"Large" is my reading.** The Decision says a large move
  with no record "stays in the price, whatever its size",
  and names no size. Past the band alone the store holds
  4,682 such opens. 4,316 are on the session after the last
  close: 4,100 of those are of shares that closed below
  Re 1, where a tick or two is more than 20%, and 175 more
  lie within a tick of the band's edge. A tick's allowance
  leaves 143 in all. The research build's cut was a gap of
  20% with a day's return below -25% or above +30%.
- **Kite's move is its open over its close of the store's
  last session.** The plan says "Kite's return for the
  day". An open over a close stands beside the store's own
  move, which a close over a close would not.
- **Kite is asked by the company's last symbol and
  series**, as its list names a share today. Under a symbol
  the company gave up, Kite's list may name another
  company, and no move is given.
- **A session with an action is not listed here**, whatever
  the action's status. It is among the factors or the
  unresolved, with its own move.
- **Without the cache's instrument list** the list is made
  all the same, with no move of Kite's, and its line says
  why. The moves are the store's.
- **A list not made leaves the status alone**, as a list
  does.
- **A record file's rows have one reader now**, which the
  builder and `wordings` both call. The store built again
  in scratch from the owner's files is `b750fa22`, byte for
  byte.

**What the two lists say of store `b750fa22`**, beside the
owner's cache:

- **143 opens**: 81 fell and 62 rose. 41 are on the session
  after the last close. 102 follow a break: 3 of two to
  five sessions, 53 of six to sixty, 10 of 61 to 250, and
  36 of more than 250.
- **Of the 41, forty fell**, and 23 opened at 0.52 of the
  close or less. MAJESCO on 2020-12-23 opened at 0.012.
  DAVANGERE, WEL, MOTISONS and SBGLP opened near 0.10.
  SYMPHONY, KSCL, SHRIRAMFIN, PDSL, KAMOPAINTS and KRITIKA
  opened near 0.20, and INFY, CONCOR, HAL, KILITCH, RPEL
  and AGIIL near 0.50. Those are the sizes of a split, a
  bonus or a payout. The store has no record that
  established any of them, and a replay reads each as a
  loss.
- **Eleven rows carry a note.** SYMPHONY, KSCL, INFY,
  CONCOR, HAL and AURUM each have the record that was
  withdrawn, unread or late. DCMSRIND has a demerger that
  was repeated. BURNPUR, MBECL and MELSTAR have a capital
  reduction after a halt. A note is its symbol's, of any
  date: WINSOME's is of 2026, three years after its move.
- **Kite's move is beside 11 rows**: the cache holds few
  shares before 2024-12-23. In 7 it is within the band
  where the store's is not: 360ONE on 2023-03-02, HAL,
  SHRIRAMFIN, AGIIL, NAVKARURB twice, and SETCO. Kite has
  adjusted those. In 4 Kite moves as the store does:
  FORCEMOT, ASTERDM, BCG and DCMSRIND.
- **The two sessions kept for this step.** BURNPUR on
  2026-08-11 is here: 6.60 to 20.20 after 378 sessions,
  beside its capital reduction with no ex-date. DSKULKARNI
  on 2026-08-03 is among the factors. Its record of
  2023-09-21 waited for the company's next trade, and a
  replay pays for the fall from 13.55 to 8.60.
- **One wording**: `ADD ISSUANCE 9:1` under ICICIMOM30, a
  fund's symbol, with an ex-date of 2022-08-12. 4,212 of
  the 4,213 bundles were read. The one that was not is
  2018-01-02's, which holds NSE's file of 2019-01-02, as
  the build found.

**The suite**: 1,359 tests pass, 7 of them new, with `ruff`,
`ty` and the hooks. 43 faults planted by hand each fail a
test. Among them: the band without its tick; a session with
an action listed; Kite asked under a symbol the company
gave up, or by the series of the move; a wording that
reads, listed; a bundle of another day read; no bundle at
all given as an empty list; and an earlier run's file left
for a list that was not made.

**Step 8, fifth part: the engine on the same candles.** The
third of the five checks has run and passed, in the suite
and on the owner's candles.

- **The export goes through the builder.** The cache's
  candles are written as the price files and bundles NSE
  would have published for them, and `build` reads those.
  Each share is a company under an ISIN made for it, with
  no record, so the store has no factor and no link. The
  exporter is in the tests and is not a command.
- **In the suite**, on the golden fixtures: the 31 shares
  that trade on each of the 260 sessions, two of them in
  `BE`, over eight run dates. First the two readers are
  compared, price for price: the window, the bar, the
  previous close, the mark and the turnover. Then the two
  replays. The five tables and the three state files are
  equal, through purchases, an exit, resizes, a purchase
  refused on a one-price day and a sale filled on one.
- **On the owner's candles**, in scratch: the 1,917 shares
  of the cache that trade on each of the 498 sessions from
  2024-12-23 to 2026-12-24, 98 of them named with a
  series. The copy of the cache was cut to those sessions,
  so neither source reads a candle the other lacks. The
  command replayed both from 2025-10-15, on the defaults
  with Rs 10 lakh: 63 run dates, 457 trades, 17 refusals,
  and 114 trades in a share named with its series.
  `trades.csv`, `refusals.csv`, `weekly.csv`, `equity.csv`,
  `equity_daily.csv` and the three state files are the
  same bytes, and every field the two summaries share is
  equal.
- **My first export differed, by my own mistake.** It took
  a depositary receipt of the fixture, which the harness
  does not rank from the cache, and the store's replay
  bought it. The shares are now chosen by the harness's own
  rule. No difference was found in the engine.
- **What it does not show**: anything of NSE's data, of a
  share that misses a session, of a change of name or of a
  factor. Steps 4 to 6 test those on fixtures.

**The suite**: 1,361 tests pass, 2 of them new. Nine faults
planted in the store's reader each fail one of the two: the
window short of its last candle; the turnover of one
session fewer, or at the open; the mark at the close
before; a bar that closes at its open; a share named
without its series; every factor read from the open; a
ranking window of no session; and the day's own close as
the previous one.

**Step 8, sixth part: the store beside the research build.**
The rest of the second check, read in scratch from store
`b750fa22` and the research kit's files. Nothing is added
to the package. The store ends one session after the plan's
figures, on 2026-12-24: 4,213 sessions where the plan says
4,212.

- **Coverage.** `coverage.csv` holds 4,213 sessions and
  1,989 holidays from 2010-01-01 to 2026-12-24, and no day
  in another state.
- **Symbols.** The research parser holds 3,939 and the
  store 3,707. 236 of the parser's are rights entitlements:
  each ends in `-RE`, or in `-RE` and a digit, and none
  traded for 90 days. That leaves the plan's 3,703. The
  store's other four first traded on 2026-12-24:
  APPLCONTNR, CARLINDIA, HOTELPOLO and UJINPHARMA. No
  symbol is a fund by one rule and a share by the other.
- **Links.** The research build has 432 and the store 428.
  416 are the same pair.
- **16 are the research build's alone.** 13 are by the
  issuer's part of the ISIN, 15 to 44 days after the old
  symbol last traded, where the store allows ten sessions:
  PROVOGUE to PROVOGE, EONELECT to EON, CINEMAX to CINEPRO,
  MORARJETEX to MORARJEE, DUNCANSIND to DUNCANSLTD, CASTROL
  to CASTROLIND, GULFOILCOR to GULFCORP, TUBEINVEST to
  TIFIN, MONNETISPA to AIONJSW, OCLINDIA to DALBHARAT,
  ALOKTEXT to ALOKINDS, SUBEX to SUBEXLTD and STAMPEDE to
  GATECHDVR. Three are rows of NSE's list whose symbols
  never met within 250 sessions, which `links.csv` notes:
  INDOSOLAR to WAAREEINDO, NTL to NEUEON and SPENTEX to
  CLCIND. Pairs of both kinds are left for the overrides
  table, as *What the build settled* says.
- **12 are the store's alone.** Four are the owner's rows:
  LGBROS to LGBBROSLTD, ASHCO to ASHCONIUL, CORALHUB to
  CORAL-HUB and CILNOVA to CNOVAPETRO. Seven are by the
  same ISIN, 76 to 344 days apart, where the research build
  allowed 20 days: THEBYKE to BYKE, AVANTI to AVANTIFEED,
  LAKSHMIFIN to LFIC, VIPUL to VIPULLTD, PERIATEA to PKTEA,
  TTKHEALTH to TTKHLTCARE and PILANIINV to PILANIINVS. One
  is DTIL to DPTL of 2010-07-26, a row of NSE's list. The
  symbol DTIL was used again, and the research build, which
  links whole symbols, cannot make it.
- **Companies.** The research build has 3,271 and the store
  3,280. The four new symbols add four, and the 16 links
  not made add 16. The 12 links only the store makes take
  12 away. DTIL, one symbol of two companies, adds one.
  Over the symbols both hold, 3,232 companies are of the
  same symbols in both.

**Step 8, seventh part: the differences, explained.** The
fourth of the five checks, run in scratch on the source of
`723e8a5` and store `b750fa22`. Nothing is added to the
package. Trades are counted here, and no return is quoted.

- **The plan's run cannot be made on the owner's cache.** No
  share of it holds 127 candles before 2021-12-01, and 391
  do by 2022-04-01. So Kite's side read a scratch cache
  made of the research kit's copy of Kite's candles,
  fetched up to 2026-12-23 and reaching back to 2005: the
  index, and the 2,659 names of the owner's list of
  2026-12-27 that the kit has candles for. That is my
  reading of the step.
- **The plan's 1.7% is of another universe**: the 500 most
  traded names, which the package does not replay. What
  was replayed is every company against the saved list. Of
  the 1,774 companies the store lists on 2021-12-01, the
  Kite cache has no candles for 144, or 8.1%. Of 2,006 on
  2024-06-12 it lacks 69, and of 2,663 on 2026-12-23 ten.
  The other way: of 1,664 shares with a Kite candle in the
  five sessions before 2021-12-01, the store lists no
  company for 41. Of 1,965 on 2024-06-12 it lists none for
  32, and at the end it lists one for each.
- **The two replays**, by the command on the defaults with
  Rs 10 lakh, on Wednesdays from 2021-12-01 to 2026-12-23:
  265 run dates each, and the same regime on every one.
  Kite's makes 3,214 trades and the store's 3,124. A trade
  is matched by run date, company and side. 2,617 are in
  both. 507 are the store's alone and 597 Kite's alone.
- **Of the 2,617, 380 are of the same share count.** The
  two accounts part on the first date, and a count follows
  the account's equity and the share basis. Agreement to
  rounding is not asked for, and none is claimed.
- **Each of the 1,104 is put down by its company's
  candles**: the 127 before the run date, as each source
  gives them. The tests, in order: Kite has no candles for
  the company; one source has it from a later day than the
  other; the series of the two names falls on either side
  of the `BZ` rule; the ratio of the two closes steps, at a
  factor of the store's, at a move in the store's lists, at
  a change of series, or at a dividend in NSE's records;
  the ratio is a constant other than one; a field differs.
  A trade is put to the first that holds. It might have
  differed without it: the two are not told apart.

| Put down to | The store's alone | Kite's alone | Companies |
|---|---|---|---|
| Kite's list lacks the company | 90 | 0 | 17 |
| Kite's candles for it begin later | 10 | 0 | 2 |
| The store lacks its SME period | 0 | 185 | 20 |
| The `BZ` rule, read from the name of another day | 20 | 34 | 8 |
| A step in Kite's candles at a change of series | 20 | 0 | 3 |
| A factor only one source applies | 16 | 3 | 6 |
| A later factor lifts Kite's volume over the floor | 0 | 33 | 7 |
| A move the store leaves in the price | 5 | 10 | 3 |
| A dividend Kite takes out of the price | 3 | 1 | 1 |
| A constant between the two, and nothing else | 86 | 133 | 69 |
| The candles agree in every field | 257 | 198 | 161 |
| All | 507 | 597 | |

- **Kite's list lacks 17 companies**: AURIGROW, CIGNITITEC,
  HINDMOTORS, ISMTLTD, IWEL, JSLHISAR, LGBFORGE,
  MANGCHEFER, MARSHALL, MCDHOLDING, MERCATOR, PRESSMN,
  SABEVENTS, SINTEX, SPTL, SRPL and TECHIN. Each last
  trades in the store between 2022-09-05 and 2026-08-10,
  and the list of 2026-12-27 does not name it. For two
  more, Kite's candles begin on the day the share came
  back: BURNPUR on 2026-08-11, after 378 sessions away, and
  VERTOZ on 2025-07-11, with its consolidation.
- **The store lacks the SME period of 20**: ANNAPURNA,
  ARHAM, BAHETI, BCONCEPTS, INFINIUM, KRISHNADEF, LEMERITE,
  NPST, OLIL, OSWALSEEDS, PAR, PARIN, PRITI, QMSMEDI,
  RMDRIP, SARVESHWAR, SOLEX, SWARAJ, VIVIANA and ZODIAC.
  NSE's price file gives each the series `SM` or `ST` on
  its last day there before the store first has it. The
  store keeps `EQ`, `BE` and `BZ`, by the Decision. Kite's
  candles of a share that moved to the main board run back
  through its SME period, and Kite's replay ranks and
  trades it there.
- **The `BZ` rule, 8 companies.** A share in `BZ` is never
  bought. The store names a share by its series on the run
  date, Kite's list by the series of the day it was saved.
  ANKITMETAL, RHFL, SETUINFRA and SUPREMEENG were in `EQ` or
  `BE` then and are in `BZ` in the list: only the store's
  replay could buy them. ASMS, SUPREMEINF, TIL and UNITECH
  were in `BZ` then and are not in the list: only Kite's
  could.
- **A step at a change of series, 3 companies.** Kite's
  candles hold a move the market did not make. GLOBAL went
  from `EQ` to `BE` on 2022-06-21: NSE's close goes from
  119.55 to 125.00 and Kite's from 23.90 to 50.00, and back
  the same way on 2022-09-13. Kite's `BE` days carry one
  of the two later splits and not the other. GVPTECH on
  2022-12-06 goes from 87.60 to 17.82 in Kite's and from
  91.20 to 92.80 in NSE's. LANDSMILL on 2021-10-12 goes
  from 3.20 to 0.20 in Kite's, and is still at 0.20 three
  sessions later.
- **A factor only one source applies, 6 companies.** Four
  are schemes for which the store rebases the earlier
  prices. Kite's candles do not for KAMDHENU on 2022-09-06,
  NDLVENTURE on 2022-11-22 and BHAGYANGR on 2026-10-08, and
  do by another ratio for VEDL on 2026-04-30. SHEKHAWATI's
  consolidation of ten into one on 2024-09-10 is not in
  Kite's candles. VIJIFIN's rights issue of 2024-05-15 is
  in both prices. Kite's also scales the volume by it,
  0.7430, which the store does for a count alone, and
  rounds a price of Rs 2 to five paise.
- **A later factor over the volume floor, 7 companies.** A
  purchase asks for 10,000 shares a day over 20 sessions.
  Kite's candles are on today's share count, so a split
  after the run date multiplies the volume before it.
  AQYLON, DIACABS, GRPLTD, INDOTHAI, MBAPL, VISHNU and WEL
  were under the floor on the day in the store and over it
  in Kite's, by 4 to 20 times. Kite's replay bought what
  the rule refuses on the day.
- **A move the store leaves in the price, 3 companies, and
  a dividend.** DOLPHIN on 2024-01-29 is in `unexplained`:
  Kite's basis changes by ten there. DUCON's bonus of
  2022-04-18, which failed at the open, and HILTON's rights
  issue of 2022-10-20, with no face value, are in
  `unresolved`. VEDL's dividends of Rs 11 on 2023-12-27 and
  of Rs 16 on 2025-08-26 are taken out of Kite's earlier
  prices. The store leaves a dividend in the price, by the
  Decision.
- **Not explained one by one: 674.** 219 are in 69
  companies whose candles differ by a constant and nothing
  else. The rules read ratios of prices, so a constant
  reaches a trade only through the whole shares of a
  position and the rounding of a rebased price. Which
  trade it reached is not shown. 455 are in 161 companies whose
  candles agree in every field: the prices to 1% and three
  paise and the volume to 5%, on 95 days of 100. Such a
  trade can differ only through the ranking around it or
  through the account.
- **The first date shows how.** Each replay makes 25
  purchases, the cap. 21 are of the same companies. One
  neighbouring pair of them changes places, LSIL and
  21STCENMGM: the store's closes of 21STCENMGM stand
  between 1.04 and 1.20 of Kite's over the window. Eight
  of the 21 fill at another price in Kite's, whose candles
  are rebased for what came later. The store's other four
  are ANKITMETAL, by the `BZ` rule, and MCDHOLDING, SINTEX
  and SPTL, which Kite lacks. Kite's other four are PAR, in
  its SME period until 2021-09-16, and the last three it
  makes: TI, ARVSMART and DCM, which the cap leaves out of
  the store's. From there the two accounts are not the
  same, and what follows from that is not traced.
- **The constant, beside the store's own factors.** Over
  the 69 companies and the seven of the volume floor there
  are 260 pairs of a date and a company. On 232 the
  constant is the product of the store's later factors. The
  other 28 are of seven companies. WEL on 2024-11-12 and
  LANCER on 2026-08-17 are in `unexplained`: Kite's basis
  changes by 10 and by 3. OSWALSEEDS's bonus of 2024-02-02
  and MAGNUM's rights issue of 2024-01-25 are in
  `unresolved`. GNFC's dividends of Rs 30, Rs 16.50 and
  Rs 18 are out of Kite's prices. GNFC on 2026-09-09,
  RSYSTEMS on 2026-10-01 and INDUSTOWER on 2026-08-10 step
  by 3% to 4%, with no record of that ex-date in the
  bundles of the eleven days before.
- **A stopped holding and a link.** The store's replay
  wrote one holding down and off: JSLHISAR, which Kite's
  list lacks. NSE's record for it is a merger, dated
  2023-03-09. No differing trade is put down to a link.
- **The rows** are in `docs/adr-039-differing-trades.csv`:
  1,104, each with its cause and what was seen. Keeping
  that file is my choice. The plan asks for what is left to
  be listed here, and 674 rows are too many for this page.
  The eleventh part made the file again on the store with
  the owner's three rows: it holds that part's 1,068.
- **What it does not show.** A company's candles are
  compared only where a trade differs. Kite's candles are
  the kit's copy and not the owner's cache. Whether the
  weekly run's candles hold the same steps and dividends
  was not looked at.

**Step 8, eighth part: what rests on the assumptions.** The
fifth check. Six replays by the command, in scratch, on the
source of `723e8a5` and store `b750fa22`: every company, on
Wednesdays from 2010-10-20 to 2026-12-23, 845 run dates,
the defaults with Rs 10 lakh. One is on the Decision's
assumptions and five change one of them. The two thresholds
are changed together, in one replay: that is my reading of
the plan's six.

**Every figure of this part is preliminary and
unvalidated.** Each comes with its summary's note, which is
the same in all six: "Not validated yet: NSE's daily files,
each run date ranking the companies that traded in the five
sessions before it. A holding's share count follows a
split, a consolidation and a bonus, and it is paid in cash
what a rights issue or a demerger took out of its price. A
share that stops trading is written down and then written
off at a recovery that is an assumption, not a measurement.
The summary counts the holdings held through an action that
NSE's records did not establish, and events.csv lists them.
A company that traded in none of those five sessions is not
bought and, if held, is asked to leave, a rule the weekly
run does not have. Quote a figure of this summary only with
this note. Fills at the run date's open; an order on a
one-price day that moved against it is refused, which is an
assumption; slippage by turnover tier, a guess, times 1;
the broker's charges as read on 2026-12-25, on every date."

| Replay, preliminary and unvalidated | End equity, Rs | A year | Deepest fall, weekly | Trades | Recovered, Rs | For schemes, Rs |
|---|---|---|---|---|---|---|
| The Decision's: recovery 0.5, 60 and 250 sessions, 10% | 1,727,331 | 3.43% | -41.0% | 10,282 | 177,613 | 36,374 |
| Recovery 0 | 1,467,681 | 2.40% | -42.2% | 10,231 | 0 | 31,465 |
| Recovery 1 | 2,040,064 | 4.50% | -39.6% | 10,307 | 384,078 | 42,735 |
| 125 and 500 sessions | 1,701,075 | 3.34% | -41.5% | 9,992 | 177,570 | 35,951 |
| Scheme fall 3% | 1,713,594 | 3.38% | -41.1% | 10,264 | 176,842 | 36,252 |
| Scheme fall `off` | 1,686,509 | 3.28% | -41.2% | 10,289 | 176,799 | 0 |

- **The same ten holdings stop in all six.** Each is
  written down and then written off, and none comes back:
  `write_downs_ended` is 0 six times. So the thresholds of
  125 and 500 moved the dates of the same ten, and tested
  no share that returns.
- **The recovery moves the result most.** The ten were
  worth Rs 355,227 at their last closes in the first
  replay. Between a recovery of 0 and of 1 the end equity
  differs by Rs 572,383: the replays part on 2011-02-23,
  after the first write-down, and trade differently from
  there.
- **The ten are not ten failures.** ALOKTEXT and SUBEX
  traded on as ALOKINDS and SUBEXLTD, 20 and 15 days
  later: two of the links the research build makes and the
  store does not. NSE's last record for each is a capital
  reduction. COMSYS, VARUNSHIP and JSLHISAR end on a scheme
  of amalgamation, a scheme of arrangement and a merger.
  CHEMPLAST, DENSO, NEOCORP, PANASONIC and ELECTROSL have
  no record of an action in the bundles from 45 days before
  their last session to 11 after. So part of the spread is
  of links and mergers the store does not hold, and not of
  what a failed company returns.
- **The scheme fall.** At 10% the store rebases 139
  schemes, at 3% 172 and at `off` none. The first replay
  and the one at 3% held the same two schemes and were paid
  for both. They part on 2013-04-17 all the same, through
  the candles of the 33 more that are rebased. At `off`
  nothing is paid, and the fall is a loss in the price:
  that replay parts from the first on 2012-03-21.
- **One path each.** A replay that parts from the first
  trades differently from that date on. A difference
  between two rows is the assumption and the path together.
  A second variant was not run.
- **Counted in all six**: three holdings held through an
  unresolved action, 12 to 14 sales before a credit, no
  purchase refused for unsettled cash, and no gap in the
  range.

**Where step 8 stands.** The five checks have run.

- **The index**: the calendar passes. 168 of the 4,213
  closes differ from Kite's, by one to six paise, and
  Kite's is the lower each time. The plan asked for equal
  closes. The owner has since allowed six paise, with the
  regime read on both, and under that rule the check
  passes: the ninth part.
- **The data**: the lists of the third and fourth parts are
  made, and the comparison of the sixth is recorded. The
  plan ends this check with the owner reading the
  unresolved and the unexplained, 245 and 143 rows. The
  owner read them on 2026-12-29, and three rows came of
  it: the tenth part.
- **The engine**: passed, in the suite and on the owner's
  candles.
- **The differences and the assumptions**: recorded, in the
  seventh and eighth parts, and again on the store with the
  owner's three rows, in the eleventh. Neither is a pass or
  a fail.
- **The owner's word** came on 2026-12-29: the ADR is
  Implemented, and the note of a store's summary has a new
  lead. The twelfth part records both.

**What step 8 turned up, for the owner to read.** None of
it is acted on here.

- **Links for the overrides table**: the 13 pairs by the
  issuer's part that the research build makes. Two of
  them, ALOKTEXT and SUBEX, were held and written off in
  the six replays.
- **A merger or a scheme at the end of a company**: COMSYS,
  VARUNSHIP and JSLHISAR were written off at the recovery,
  where a holder may have received another company's
  shares. The store has no rule for that.
- **Moves beside which Kite's basis changes**: WEL on
  2024-11-12 and LANCER on 2026-08-17, after the ones the
  fourth part names. Each would take an owner's row, with a
  source. DOLPHIN's of 2024-01-29 has its row: the tenth
  part.
- **DUCON's bonus of 2022-04-18**, which its annual report
  confirms and the count test refuses. The owner left it
  unresolved, for a decision of its own.
- **Kite's candles**, as the kit holds them: a step at a
  change of series in three shares; dividends taken out of
  VEDL's and GNFC's prices; the SME period of a share that
  moved to the main board; a volume on today's share count;
  and the `BZ` rule read from the saved list's name. A
  replay under `--source kite` meets all five. The weekly
  run reads Kite's candles too: whether the first two reach
  it was not looked at.

**The suite** is as it was, 1,361 tests: the sixth, seventh
and eighth parts change no code.

**Step 8, ninth part: six paise for the index.** The owner's
ruling of 2026-12-28, as the Decision now has it.

- **Counted in whole paise.** A close of Kite's up to six
  paise from the store's is listed as `close_allowed`.
  Further apart it is a `close`, as before, and the check
  differs. Every row is listed under any outcome: a check
  that passes lists what it allowed, and `checks.csv`
  counts it.
- **The regime, on both.** On each session that ends 200
  closes of the range compared, the close is set against
  their average, in the store's index and in Kite's. A
  session on which it is above in one and not in the other
  is listed as `regime`, with the two averages, and the
  check differs. Every such session is read, and not only
  one whose close differs: a difference moves the average
  of the 199 sessions after it.
- **Coverage is as it was.** A session one of the two lacks
  is a difference, and a part of the range is `not run`.
- **`index-kite.csv` has two more columns**, `store_average`
  and `kite_average`, filled on a `regime` row.

**Readings beyond the owner's words, and this build's**:

- **A part of the range with only allowed differences is
  `not run`**, and lists them.
- **Where the two calendars differ, the regime is not
  compared**, and the line says so: the two averages would
  be of different days.
- **A store of fewer than 200 sessions** has no regime to
  read. It can pass, and its line says that none was read.
- **A close that equals its average is above it in
  neither.** The rule is the strategy's, a close above the
  average, which the module cannot import. Here it is
  counted in whole paise. The strategy reads it in floats,
  where a tie to the paisa could fall either way. A test
  holds the period and the rule to the strategy's.
- **Six paise is a constant**, and not a setting.

**On the owner's files, in scratch.** A copy of store
`b750fa22` beside the owner's cache of the index, which was
read and not written. `index-kite` passed over all 4,213
sessions. It lists 168 closes as `close_allowed`: 115 a
paisa apart, 45 five and 8 six, Kite's the lower each time.
The regime reads the same on each of the 4,014 sessions
that end 200 closes. Both checks passed, and the command
ended with status 0. Those are the owner's own figures.
The run is mine; the owner's own is `check`, on their
files.

**The suite**: 1,372 tests pass, 11 of them new, with
`ruff`, `ty` and the hooks. 29 faults planted by hand each
fail a test. Among them: six paise refused, or seven
allowed; a difference allowed whatever its sign; an allowed
difference left out of the list, or failing the check; a
regime that reads otherwise and passes; the regime read
only where a close differs; a close on its average counted
as above it; the average taken in floats; an average of
199 or of 201 closes; and the regime read where the two
calendars differ.

**Step 8, tenth part: the owner's reading of the two lists,
and three rows.** The plan ends its second check with the
owner reading the unresolved and the unexplained. The owner
read them on 2026-12-29: all 245 actions and all 143 moves,
against the archived prices. The owner also accepted the
five readings of the ninth part, and ran `check` on their
own files: both checks passed, with status 0. Three rows
came of the reading, each with its source. They are in
`docs/nse-overrides.csv`, after the twelve of step 3.
Nothing in the module changed.

- **NGIL, a price paid.** NSE's record of 2022-03-30 is a
  rights issue of one for four at a premium of Rs 110, and
  gives no face value. The row gives Rs 120 a share, from
  the letter of offer. The factor is 0.9022. The share
  opened at 214.00 after 234.80, which the factor makes
  211.84.
- **HILTON, a price paid.** The record of 2022-10-20 is two
  for five at a premium of Rs 45. The row gives Rs 55, from
  the abridged letter of offer. The factor is 0.9401. The
  share opened at 66.00 after 69.60, which the factor makes
  65.43.
- **DOLPHIN, a record.** The store held none for it. The
  row dates a split of Rs 10 into Re 1 on 2024-01-29, from
  NSE's circular CML60253: in force from 2024-01-25, the
  row says, and 2024-01-29 is the share's next session. It
  last traded on 2024-01-24 at 1,830.60 and opened at
  186.70, against a tenth of the close, 183.06. The record
  passes the count test.
- **The sources, as far as they were read here.** HILTON's
  letter opened, and says what its row says: a face value
  of Rs 10, a price of Rs 55 with a premium of Rs 45, two
  for every five held, and a record date of 2022-10-20.
  BSE's page for NGIL's letter refused the request, and
  NSE's circular did not answer. Those two rows stand on
  their sources as the owner gave them, and on the prices
  above.
- **DUCON stays unresolved**, as the owner asked. Its bonus
  of one for ten on 2022-04-18 is in the company's annual
  report, the owner found. The share opened at 29.00 after
  29.60, where a count of 10/11 makes 26.91. The count test
  refuses it, and the table has no row that sets the test
  aside. Whether one should is a separate decision, the
  owner said.
- **The store they give.** 1,702 actions, 1,459 established
  and 243 unresolved. Against the build before: DOLPHIN's is
  new, NGIL's and HILTON's are established where they were
  unresolved, and none is gone. No other row of
  `factors.csv` changed. The companies, the links, the
  coverage, the index, the notes and the waiting records
  are the same files, byte for byte, and so is each of the
  3,280 candle files: a factor is applied on reading. So
  the sixth part stands as it is.
- **Read as of its date**, each of the three is on one
  basis now. DOLPHIN's last close before 2024-01-29 reads
  183.06 where it read 1,830.60, NGIL's 211.84 and HILTON's
  65.43.
- **The lists.** `factors` holds 1,459: 1,112 with a count
  factor, 132 with a rights factor and 212 with a scheme's
  ratio. `unresolved` holds 243: 160 with no face value,
  and the 39, 26, 13 and 5 of before. `unexplained` holds
  142: 80 fell and 62 rose, 41 on the session after the
  last close and 101 after a break. The other lists are as
  they were.
- **The store's name** moves from `b750fa22…` to
  `84ee62a6…`, the name the owner's own build of these rows
  gave. Builder version 3 stands. The build and `check`
  were run here in scratch, on the owner's bundles, which
  were read and not written. Both checks pass on the new
  store as on the old: the calendar, and the index with its
  168 closes allowed and the regime the same on each of
  the 4,014 sessions. The owner's own store is still
  `b750fa22` until the owner builds again.

**The suite** is as it was, 1,372 tests, with `ruff`, `ty`
and the hooks: no test reads the repository's table.

**Step 8, eleventh part: the two comparisons again, on the
store with the three rows.** The seventh and eighth parts
were made on store `b750fa22`. The owner asked for both
again on the new store. They were run in scratch on
`84ee62a6`, by the source of `875ce49`. Since `723e8a5`
that source differs in `check` alone, so a replay runs the
same code, and Kite's replay of the seventh part stands as
it was. Seven replays were made: the December 2021 variant
on the store, and the six of the eighth part. Nothing is
added to the package.

- **Each ran as its twin did**: status 0, the same run
  dates and settings, the same note, and the new store's
  name in its summary.
- **Each makes its twin's trades up to 2022-03-30**, NGIL's
  session and the earliest of the three. That day NGIL's
  holder is credited the rights' part, and the credit
  counts in the equity a position is sized by. In five of
  the seven the first trade that differs is a purchase of
  that day, one share larger. In the other two it is
  NGIL's own sale on 2022-04-06: the same shares at the
  same price, sold by the rank alone, where its twin's
  sale was also for a close below the 100-session average.
- **What the three rows do in a replay.** NGIL's holder is
  paid on 2022-03-30 and HILTON's on 2022-10-20. DUCON is
  still held through its bonus. So a summary counts one
  holding held through an unresolved action where it
  counted three, in all seven.
- **DOLPHIN moves a replay most.** With its split left in
  the price the share read as a fall of nine tenths, and
  no replay of the store bought it before 2024-06-12. Each
  of the seven now buys it on 2024-04-18, where its twin
  bought SOMATEX, and none buys VIJIFIN on 2024-05-02,
  which each twin did.
- **What follows is not traced trade by trade.** A replay
  that parts from its twin trades differently from that
  date on. Of the first replay's trades, matched by run
  date, name and side, 10,238 are in both. 48 are the new
  one's alone and 44 its twin's.

**The December 2021 pair.** Kite's replay makes 3,214
trades, as it did, and the store's 3,130 where it made
3,124. The regime is the same on each of the 265 run
dates. 2,638 trades are in both, and 412 of those are of
the same share count. 492 are the store's alone and 576
Kite's alone: 1,068 where there were 1,104. Each is put
down as the seventh part says.

| Put down to | The store's alone | Kite's alone | Companies |
|---|---|---|---|
| Kite's list lacks the company | 90 | 0 | 17 |
| Kite's candles for it begin later | 9 | 0 | 2 |
| The store lacks its SME period | 0 | 185 | 20 |
| The `BZ` rule, read from the name of another day | 20 | 34 | 8 |
| A step in Kite's candles at a change of series | 20 | 0 | 3 |
| A factor only one source applies | 13 | 3 | 5 |
| A later factor lifts Kite's volume over the floor | 0 | 32 | 7 |
| A move the store leaves in the price | 1 | 1 | 1 |
| A dividend Kite takes out of the price | 3 | 2 | 1 |
| A constant between the two, and nothing else | 84 | 130 | 69 |
| The candles agree in every field | 252 | 189 | 157 |
| All | 492 | 576 | |

- **In the three companies the store's replay now trades
  as Kite's does.** DOLPHIN: all ten trades on the same
  dates, where six differed. HILTON: the sale of 2022-12-21
  in place of one a fortnight earlier. Four of its trades
  still differ and are put down to a constant: its two
  later rights issues, which Kite's candles carry back.
  VIJIFIN: the four trades from 2024-05-02 that Kite's
  replay never made are gone, and with them the sixth
  company of a factor only one source applies. NGIL's
  three trades were on Kite's dates before and are now.
- **DUCON's two trades are the one move left in the
  store's price.**
- **Not explained one by one: 655**, where 674 were. 214
  are in 69 companies whose candles differ by a constant
  and nothing else, and 441 in 157 whose candles agree in
  every field.
- **Between the two lists**: 1,027 rows are in both, 77 in
  the earlier alone and 41 in the new alone.
- **The first date is as it was**: it is before 2022-03-30.
- **The constants beside the store's own factors.** Over
  the 69 companies there are 199 pairs of a date and a
  company. On 183 the constant is the product of the
  store's later factors. The other 16 are of GNFC, LANCER,
  MAGNUM, RSYSTEMS, INDUSTOWER and WEL, six of the seven
  the seventh part names. The same count on the store
  before gives 188 of 204. The seventh part's 260 took in
  the seven companies of the volume floor, and that count
  was not made again.
- **The rows** in `docs/adr-039-differing-trades.csv` are
  these 1,068 now. The 1,104 of the seventh part are in
  the file's history.

**The six of the eighth part.** Every company, on
Wednesdays from 2010-10-20 to 2026-12-23, 845 run dates,
the defaults with Rs 10 lakh, as before.

**Every figure of this part is preliminary and
unvalidated.** Each comes with its summary's note, which is
the eighth part's, word for word, in all six: "Not
validated yet: NSE's daily files, each run date ranking the
companies that traded in the five sessions before it. A
holding's share count follows a split, a consolidation and
a bonus, and it is paid in cash what a rights issue or a
demerger took out of its price. A share that stops trading
is written down and then written off at a recovery that is
an assumption, not a measurement. The summary counts the
holdings held through an action that NSE's records did not
establish, and events.csv lists them. A company that traded
in none of those five sessions is not bought and, if held,
is asked to leave, a rule the weekly run does not have.
Quote a figure of this summary only with this note. Fills
at the run date's open; an order on a one-price day that
moved against it is refused, which is an assumption;
slippage by turnover tier, a guess, times 1; the broker's
charges as read on 2026-12-25, on every date."

| Replay, preliminary and unvalidated | End equity, Rs | A year | Deepest fall, weekly | Trades | Recovered, Rs | For schemes, Rs |
|---|---|---|---|---|---|---|
| The Decision's: recovery 0.5, 60 and 250 sessions, 10% | 1,773,228 | 3.60% | -41.0% | 10,286 | 177,613 | 37,342 |
| Recovery 0 | 1,512,370 | 2.59% | -42.2% | 10,233 | 0 | 31,949 |
| Recovery 1 | 2,098,622 | 4.69% | -39.6% | 10,311 | 384,641 | 43,703 |
| 125 and 500 sessions | 1,747,976 | 3.51% | -41.5% | 9,975 | 177,852 | 36,919 |
| Scheme fall 3% | 1,760,424 | 3.56% | -41.1% | 10,260 | 176,842 | 36,736 |
| Scheme fall `off` | 1,736,857 | 3.47% | -41.2% | 10,267 | 176,799 | 0 |

- **Each row ends Rs 44,688 to Rs 58,558 above its row in
  the eighth part**, preliminary and unvalidated as both
  are. In the first replay the two equities are Rs 2,158
  apart on 2022-03-30, NGIL's credit, and Rs 6,290 on
  2024-01-31. They are Rs 60,636 apart on 2024-06-12,
  after the weeks in which the new replay held DOLPHIN
  and its twin SOMATEX and then VIJIFIN. Which holding
  made how much of that was not worked out. The deepest
  fall is of earlier years, and is the same in each.
- **The rights received fall**, from Rs 23,560 to Rs 7,038
  in the first replay, though two more issues are paid:
  Rs 2,158 on 94 shares of NGIL and Rs 1,306 on 313 of
  HILTON. The twin was paid Rs 20,075 for VIJIFIN's issue
  of 2024-05-15, which the new replay does not hold.
- **What stands from the eighth part.** The same ten
  holdings stop in all six, each written down and then
  written off, and none comes back. The ten were worth
  Rs 355,227 at their last closes in the first replay, as
  before. The schemes are the store's, which did not
  change, and the replays part from one another on the
  dates given there, all before 2022.
- **The recovery still moves the result most.** Between a
  recovery of 0 and of 1 the end equity differs by
  Rs 586,253, where it differed by Rs 572,383.
- **One path each**, as before. A row here differs from
  its row there by the three rows and the path together.
- **Counted in all six**: one holding held through an
  unresolved action, 12 to 14 sales before a credit, no
  purchase refused for unsettled cash, and no gap in the
  range.

**Step 8, twelfth part: Implemented.** The owner's word of
2026-12-29, after the eleventh part: "ADR-039 is complete."

- **The owner's own store is the new one.** The owner built
  it again on their own files and ran `check`: store
  `84ee62a6`, 1,459 actions established, 243 unresolved and
  142 unexplained moves, and both checks passed.
- **The three choices of the eleventh part are accepted**:
  Kite's replay used again, since the code a replay runs
  did not change; the list of differing trades made again
  in its file; and what follows a replay's first difference
  not traced trade by trade. The 655 trades not explained
  one by one stay as they are recorded, "as documented
  limitations": the owner's words.
- **The note's lead.** A store's summary began "Not
  validated yet". It begins "Rests on assumptions". The
  rest of the note is as it was, word for word, with its
  last sentence: "Quote a figure of this summary only with
  this note." The wording was put to the owner, who asked
  for it.
- **A summary keeps the note it was written with.** A
  replay made before this part says "Not validated yet",
  on disk and in the console, and nothing rewrites it.
- **The owner's rule for a figure now.** The label
  "preliminary and unvalidated" is retired for a replay
  made from here on. Every reported performance figure
  still goes with its summary's note. That takes the place
  of the rule of step 6's last slice, which ran until
  step 8 was complete.
- **The figures in this ADR keep their label.** Those of
  the eighth and the eleventh parts are of replays made
  before this part, each under the earlier note.
- **What stays open, recorded and not built here**: the
  two follow-ups of step 6, the two of the longer index,
  DUCON's bonus, and the rest of *What step 8 turned up*.
  Each needs the owner's word, and a rule that changes
  needs an ADR of its own.

**The suite**: 1,372 tests pass, as many as before, with
`ruff`, `ty` and the hooks. Three tests pin the new lead:
in a replay's summary, and in what `run` and `compare`
print. The first also holds that the old lead is gone. The
old lead planted in the source fails all three. The
console shows a summary's note as it was written, so its
two tests pin no lead: their sample carries the new one.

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

**Revised again on 2026-12-27 after a second review** of the draft at
`15d1d1b`. It withdrew the two absent sessions of its first review: it
reports that the files of 2010-05-16 and 2012-11-11 hold gold funds
only. The parsed table has no row of a kept series on either day, and
such a day is now a `holiday`. Its six new findings:

1. **The rename links broke the governing property.** The 30-day test
   was read in `bhav_lib.py`, and PHILIPCARB and PCBL in the parsed
   files. Now *A company is who it was known to be*: a link is in
   force on the first session on which all it rests on has happened.
2. **A trade on an ex-date made or lost value.** The first revision
   changed a holding after that morning's trades, so a share bought at
   the open was paid for a demerger it never held through. Now *What a
   holder receives*: the last close's holding, and cash where the
   factor is read from the open. A recorded factor is no longer
   confirmed by a later session.
3. **A rights issue lacks the price paid.** UGROCAP's record was read
   in the PR file: a premium of Rs 152 and no face value. The review
   gives the price paid as Rs 162; that was not checked here. Now
   unresolved until a source is named.
4. **The 250th session was read before it had closed.** Both
   thresholds now count completed sessions and act at a close. The
   daily marks assumed an account that stands still between runs: now
   *The account between two runs*.
5. **The pinned counts were of the unfiltered files.** The 236 symbols
   and the 3,703 left were counted again here; `store_build.log` has
   the 3,271 companies and the 613.
6. **The digest missed the candles.** Now a manifest of the whole
   store, and both comparisons.

**Revised a third time on 2026-12-27 after a third review**, of the
draft at `3bb3941`. It found five of the second's six findings
resolved, and the entitlements of an ex-date resolved for ordinary
cases. Its five new ones:

1. **A record on a day without a trade.** The ten such records were
   counted here, ABMINTLTD, AROGRANITE and UEL among them. The draft
   named the session of the first trade in one place and the ex-date
   in two others. Now *When an action takes effect*: one session, and
   nothing before it.
2. **The locked-day rule read two bases.** SHAKTIPUMP's prices and the
   executor's test were read here. Now *Prices as of the replay date*.
3. **Two records on one date were taken one by one.** AHLEAST's two
   records and its prices were read here; it is the only session with
   a count record and a scheme record. Now one action: the count
   factor first, the rest on the rebased close.
4. **The parser classed funds by later files.** Read in
   `bhav_parse.py`, and the files to 2011-07-31 were parsed again:
   the 7 securities of 2010-05-16 are gold funds without an ISIN, and
   the 14 of 2012-11-11 carry a fund's ISIN. Now the row's own ISIN,
   and a fixed table for the days without one.
5. **New shares were sellable at once.** They still are, and it is now
   said and counted. SEBI's circular CIR/CFD/PoD/2024/122 was read
   in press reports of it, not in the original; Zerodha's support
   pages give about two working days for the credit and some days
   more for trading approval.

Found while checking it, and not in the review:

- **The draft's timing rested on a wrong premise.** It kept a factor
  read from the open out of that session's run, as if the run decided
  before the open. ADR-038 has the replay's decision read the run
  date's open. Left as it was, the run of a demerger's session would
  have valued the holding at the fallen price without the cash, and
  sized every other position from that equity. Now every factor is in
  force for its session's run, and Option 8 says why not after.
- **The rights-entitlement test read the store's end** (item 7 in
  Context). Now the symbol alone.
- **A factor near 1 passed the test by chance.** Within 20% alone,
  1,111 of the 1,146 pass, and 25 of them have a factor within 20% of
  1. Asked to be nearer the factor than 1, 7 of those 25 pass.
- **A record given a new date was used twice over.** One company,
  kind and ratio under two ex-dates within 60 days: 27 times for a
  split or bonus, 5 for a rights issue, 9 for a scheme. In 23, 3 and
  4 of them the later record is published before the earlier
  ex-date. A stale split fails its test; a stale rights record has no
  test to fail. ALANKIT's bonus of 1:1 on 2016-10-19 and its split in
  half on 2016-12-15 are two real actions of one factor, which is
  why the kind is compared.
- **Reading only the last bundle before the ex-date was tried and
  dropped.** It lacks 46 count actions. Of the 30 the files can test,
  5 pass: real, and gone from the bundles early.
- **The fund table was first counted over six weeks of files** and
  came to 31. Against the whole range it is 32.
- **A record first published on its ex-date** was in force that
  morning. Now it is late.
- **The bundle's `Pd` file carries the NIFTY 50's own row**: seen in
  the bundles of 2010-01-04, 2016-01-06, 2021-10-27 and 2026-12-22.
  The first draft said the files hold no index. Reading the regime
  index from it would end the need for the Kite cache under
  `--source nse`. Not decided then: only four bundles were opened.
  Decided since; see the owner's answers below.

What we do not know:

- **From when the bundles carry the face value.** The one of
  2021-10-27 has no market-capitalisation file; the one of 2026-12-22
  has.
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

**Answered by the owner on 2026-12-27**, before acceptance. The twelve
questions the drafts put, and the answers.

As the draft assumed:

1. **In the repository**, not beside it.
2. **Half as the default recovery**, with runs at 0 and 1.
3. **The fetch runs by hand**, away from the weekly run and with the
   tunnel off.
4. **A recovery is not charged.**
6. **Unexplained moves and unresolved records stay in the price**, and
   the owner keeps `docs/nse-overrides.csv`.
7. **Kite's share basis is left as it is** under `--source kite`.
11. **New shares are sellable from the action's session**, and the
    summary counts the cases.

With a refinement, each now in the Decision:

5. **60 and 250 sessions stand, tested at 125 and 500 as well.** So
   both are flags, and that run is part of the validation.
8. **Cash for a rights issue or a demerger stands, tracked apart from
   the proceeds of sales.** So the summary totals it by kind.
9. **The count and the prices change at the open; the cash of a rights
   issue or a demerger is spendable from the next session.** The
   draft let that morning's run spend it. It stays in the run's
   equity: left out, the run would size every position from an equity
   short by it, and the daily mark would show a fall that did not
   happen. The executor holds it back instead.
10. **10% stands as the default, compared with 3% and with no
    payment.** So it is a setting of the replay, and the store keeps
    every ratio.
12. **Yes: NSE's own NIFTY 50 under `--source nse`, Kite as the
    independent check, all three names, and complete coverage before
    it is used.** The owner compared six bundles with Kite, on both
    sides of the rename of November 2015: the six closes agree
    exactly. In the four bundles opened here the close, the high and
    the low agree to the paisa, and two of the four opens differ by
    one paisa. The regime reads closes. Only S&P CNX Nifty and
    Nifty 50 were seen here; CNX Nifty is on the owner's word.

**Amended on 2026-12-27 with the owner's consent: a window for each
link rule.** The Decision gave all three rules ten sessions. Step 3
measured what ten leaves out and what a wider window brings in, and
the owner chose 250 sessions for NSE's list and for the same ISIN,
and ten for the issuer's part of the ISIN. The figures are in the
Implementation Status, under *The link window, by rule*. ADR-001
asks for a superseding ADR to change an Accepted decision. This ADR
is still being built and the owner approved amending it in place,
so the change is recorded here.

**Amended on 2026-12-27 with the owner's consent: two readings of
the calendar rule.** The owner's download showed a bundle that holds
the NIFTY 50's row twice, 2022-03-07, and two dates under which
NSE's archive holds another day's bundle, 2018-01-02 and 2024-04-06.
The build was changed first, in the commit that got the owner's
refused build through, and the owner accepted both readings
afterwards: the same row twice is one row, and a bundle named for
another day is none of the day's. Both are now in *One calendar, and
a refusal*. As with the link windows, the Decision is amended in
place of a superseding ADR. 2018-01-02 was still refused then: it
has a price file and no bundle of its own.

**Amended on 2026-12-27 with the owner's consent: the index of a
session whose bundle the archive lacks.** NSE's archive holds no
bundle of its own for 2018-01-02, a session with a price file. The
owner chose a row of the overrides table over `--allow-gaps` and
over a new download. The row gives the NIFTY 50's four prices from
NSE's daily index file, `ind_close_all_02012018.csv`. That file's
row for 2018-01-03 equals the bundle's in all four prices, and Kite
has the same close for 2018-01-02. Amended in place of a
superseding ADR, as before.

**Amended on 2026-12-27 with the owner's consent: the owner's
record.** The Decision named three uses of the overrides table
that make or move an action, and left their rows open. Step 3's
ninth part built one kind of row for them, with four rules beyond
the Decision's letter. One kind covers the three uses, in NSE's
wording. The owner's ratio settles two ratios of NSE's, which the
Decision calls a conflict. The row acts on its date and on no
later session. NSE's record of the same is set aside within 60
days, even where the row then makes no action. The build came
first, and the owner accepted the four rules afterwards. They are
now in *Adjustments need a record*. Amended in place of a
superseding ADR, as before. Whether a row may waive the count
test is still open.

**Amended on 2026-12-27 with the owner's consent: a record date
in place of an ex-date.** The Decision dated an action by its
ex-date, and a record with none made no action. KAUSHALYA's
consolidation of 2024 is such a record: 9.85 before it and
965.50 after, which a replay reads as a gain. The owner chose:
the record date as a fallback for splits, consolidations and
bonuses, subject to the opening-price test; a failed test stays
unresolved; rights issues and schemes are left out; the cases
measured first. Implementation Status has the measurement, and
names the four rules that are the build's and not the owner's
words. The owner has since accepted all four.
Now in *Adjustments need a record* and *When an action takes
effect*. Amended in place of a superseding ADR, as before.

**Amended on 2026-12-28 with the owner's consent: `warm` for the
index alone.** The plan had the owner warm the cache's index back
to 2010 with ADR-038's `warm --index`. That option adds an index
to a warm of the whole universe, so it would fetch seventeen years
of every share to reach the one index. The owner chose an option
that fetches the index alone, and gave three requirements: no
share is downloaded; what the cache holds is kept, and `warm`
without the option behaves as before; and it reaches back to 2010.
Now in *One calendar, and a refusal* and in the plan's step 8.
Amended in place of a superseding ADR, as before.

**Amended on 2026-12-28 with the owner's consent: six paise for
the index.** The owner's check of the index ran over all 4,213
sessions and found 168 closes of Kite's below NSE's: 115 by one
paisa, 45 by five and 8 by six. The Decision compared the two
exactly, so the check could not pass. The owner allows six paise,
with four safeguards. Every session is covered on both sides. A
close passes when it is at most Rs 0.06 from the other. Every
difference is still listed, the allowed ones too. And the check
fails if a difference changes the regime read from the 200-session
average, even within the six paise. The owner checked all 4,213
sessions before ruling: the regime reads the same on each of the
4,014 that have their 200 closes, and the nearest that NSE's close
came to its average is 6.875 paise, which is why the fourth
safeguard is there. The ADR stays Accepted until the unresolved and
the unexplained lists have been reviewed, and the rule for
preliminary figures stays. Now in *One calendar, and a refusal* and
in the plan's step 8. Amended in place of a superseding ADR, as
before.
