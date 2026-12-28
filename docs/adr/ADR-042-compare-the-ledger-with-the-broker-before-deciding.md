# ADR-042: Compare the ledger with the broker before deciding, and keep hold of a holding the exchange moved

- **Status**: Proposed
- **Date**: 2026-12-24
- **Last Updated**: 2026-12-29
- **Author**: Aditya Zagade

## Context

A run takes its quantities from `current_portfolio.csv` and rebuilds its
cash from the two ledgers. The `Broker` protocol has no call for holdings
or for funds, so nothing ever sets either against the account. The two
part company in ways the code cannot see.

- **A split or a bonus.** The depository changes the share count; nothing
  here does. After a 1:5 split the file says 100 shares and the account
  holds 500. The candle cache sees the adjusted history and refetches it,
  so the run prices the name at a fifth. It then values the holding at a
  fifth of what it is, and the next size rebalance finds a position far
  under its target and, in a bull regime with cash to spend, buys the
  difference. The account ends with the old holding and a second one on
  top. On the way out, the exit sells 100.
- **A demerger** credits shares of a new company that no file knows.
- **Charges and the account's own debits.** The schedule of ADR-040
  books Zerodha's charges on a trade to within rounding, and a run under
  `CHARGE_MODEL=flat` books one flat rate. Neither books what the
  account is debited outside a trade of the strategy's.
- **A change of series.** NSE moves a name to trade-for-trade and Kite
  lists `XYZ` as `XYZ-BE`. `token_of` matches the trading symbol exactly.
  The holding has no token, so its snapshot fails; an exit is wanted as
  `unranked:error:KeyError`; no price comes back for `NSE:XYZ`; and the
  log says "exit wanted ... but no price came back; the holding stays".
  That repeats every week while the shares sit in the account under the
  new symbol. The names a momentum ranking likes are the names
  surveillance moves: the run of 2026-09-14 had 263 `-BE` and `-BZ` names
  in its universe (ADR-034).
- **A holding with no price**, for that reason or any other, is valued
  at zero: `live_value` prices a symbol with no quote at `0.0`. Equity
  falls by the holding's value and every size computed from equity falls
  with it.
- **A snapshot nobody promoted.** Step 12 writes `next_portfolio.csv`
  and the owner copies it over `current_portfolio.csv` by hand. After a
  live buy whose snapshot was not copied, the trades ledger has the
  purchase, so cash agrees with the account. The portfolio file lacks
  the holding, and the next run can buy the same company again.

Kite offers both reads: `GET /portfolio/holdings` and
`GET /user/margins/equity`. Neither is an order call, and Zerodha checks
the registered address on order calls only (ADR-035).

**A holding belongs to no exchange, and Kite's row names one.** In
Zerodha's own sample response SBIN, a share listed on NSE, is under
`BSE`, with a token that is not the one NSE's list gives it. So the
exchange, the trading symbol and the token of a row do not say what is
held. Its `isin` does. Kite's instrument list has no ISIN among its
twelve columns. NSE's lists have: `EQUITY_L.csv` gives each symbol its
series and its ISIN, and the NIFTY 500's list does the same. Step 4
downloads one of the two and keeps the symbols alone.

**The instrument list calls more than shares `EQ`.** The copy cached on
2026-12-23 has 10,374 instruments of type `EQ` in segment `NSE`. Among
them are 132 government securities under `-GS`, 150 bonds under `-N1`
to `-N3`, and 6,115 more under suffixes `base_symbol` does not know. In
that copy no base symbol belongs to a share and to something else, so a
lookup by base symbol would not land on a bond today. Nothing in the
list keeps it so.

## Decision

Before it decides anything, a run establishes what it holds.

1. **Two reads on the `Broker` protocol.** `holdings()` returns our own
   `Holding`: trading symbol, exchange, ISIN, settled quantity and T+1
   quantity. `funds()` returns our own `Funds`, the equity segment's
   figures that the Notes name. `KiteBroker` reads those fields and no
   others, through the same paced call as every other read (ADR-036).
   `PaperBroker` passes both through, and `tests/fakes.FakeBroker` gets
   settable answers.
2. **A holding's ISIN comes from NSE's list.** The source of step 4's
   list keeps each symbol's ISIN and series, in the list and in its
   last-good copy. A holding's ISIN is the one the list gives its base
   symbol. Nothing more is downloaded, and the symbols the list gives
   the run, the backtest and `warm` are the ones it gives today. A run
   on a fixed list, as the tests have, has ISINs only if the list is
   given them. Without, it matches by trading symbol and follows no
   holding.
3. **The comparison.** The two reads are made at step 3, after the
   portfolio, the cash and the instrument list are loaded and before the
   kill switch. The comparison is made at step 4, as soon as the list is
   read.
   - **Which row is a holding's.** By ISIN where the list gives the
     holding one: the broker's row with that ISIN, under whatever
     exchange and trading symbol Kite reports it. Without an ISIN, by
     trading symbol among the rows reported under NSE.
   - **In this order.** Each holding's row is found, a moved holding
     is followed (point 6), and then the quantities are compared.
   - **Quantity.** The ledger's against the row's settled plus T+1
     quantity. Holdings of the ledger that share an ISIN are counted
     together.
   - **A name traded today.** A holding with a trade booked today
     (ADR-048's record) is `traded_today`. Its figures are written and
     it is no difference, and the broker's row for a name sold out
     today is not counted below. Where Kite shows the day's own buys
     and sales is not known (Notes).
   - **What is left over.** The broker's rows that no holding of the
     ledger matched are counted.
   - **Cash.** The ledger's figure against the broker's.

   A live run and a plan compare. A paper run does not: its ledger
   records trades that were never sent. A kill-switch run ends before
   the list is read, so it compares at step 3, by trading symbol alone.
4. **What is written and logged, and nothing else** (CLAUDE.md rule 9):
   - `reconcile.csv`: `symbol`, `ledger_qty`, `broker_qty`,
     `matched_by` (`isin`, `symbol` or blank) and `verdict` (`match`,
     `fewer`, `more`, `absent`, `traded_today`), for the ledger's
     holdings only;
   - in `run.json`: the mode, the ledger's cash, the broker's cash,
     their difference whatever its size, how many holdings were compared
     and how many differ, the **count** of holdings at the broker that
     the ledger does not have, and whether buys were held back;
   - one WARNING per difference, and one INFO line when there is none.

   Holdings the ledger does not know are never named, counted in shares
   or valued, in a log or in a file. A read that fails is an ERROR in
   the log and `failed` in `run.json`. It never stops a run, and never a
   kill switch.
5. **`RECONCILE`**, a new setting:
   - `warn`, the default: report, and go on exactly as today.
   - `block_buys`: each of these holds back every buy and top-up for
     the run:
     - a quantity that differs;
     - a holding at the broker that the ledger does not have;
     - a holding that point 6 leaves `unresolved`;
     - a cash shortfall beyond `RECONCILE_CASH_TOLERANCE` (default
       Rs 100);
     - a read that failed.

     Exits and decreases go, as they do in a bear regime. What was held
     back reads `SKIP:reconcile` in `sizing.csv` and `candidates.csv`.
     The regime in the log and in `run.json` stays the index's.
   - `off`: neither call is made.

   The run never corrects anything. A quantity is corrected by the owner
   in `current_portfolio.csv`, which is the owner's file to write; cash
   by a dated row in the cash ledger.
6. **A holding the instrument list no longer names is followed to its
   new series, on evidence.** The lookup is part of the comparison and
   comes after the reads. The run follows the holding when all of this
   holds:
   - exactly one NSE instrument shares its base symbol;
   - that instrument is in `EQ`, `BE` or `BZ`, the three series the
     run's universe has: 2,468, 162 and 33 names on 2026-12-27.
     `base_symbol` also reads bonds, government securities, rights
     entitlements, partly paid shares and the SME series, and none of
     those is a candidate;
   - the broker holds that security: a row with the ISIN that NSE's
     list gives the base symbol.

   The run then carries the holding under the new trading symbol, in
   its candles, its exits, its orders and the portfolio file it writes
   at step 12, with a WARNING and `moved` in `run.json`. If the
   portfolio already has a position under the new symbol, the two
   quantities are added and nothing is overwritten.

   Anything else is `unresolved`, and the holding is left as it is: no
   candidate or several, a candidate in another series, no ISIN in the
   list, or no row at the broker with it. A run with no row or no list
   to go by follows nothing: a paper run, a run under `RECONCILE=off`,
   a run whose read failed, and a kill-switch run, which has no list.
7. **A holding with no live price is valued at the last close in its
   snapshot**, in every valuation that sizes something: steps 9 to 11,
   by which time the rank step has read every holding's candles. It is
   named in a WARNING and under `unpriced` in `run.json`. With no
   snapshot either, it counts for nothing, as today. The opening figure
   at step 3 comes before the candles and before the kill switch, and is
   computed as today. An order still needs a live price.

   "No price" is a quote that did not come back, and what counts as one
   is the broker's to say. `KiteBroker` returns a last price of zero,
   or a missing one, as `0.0` today. From here it returns no quote for
   it. Every reader takes a missing quote and `0.0` alike, so nothing
   else changes. The replay's broker gives every holding a quote: its
   last close where it did not trade (ADR-038), written down where
   ADR-039 says so, to nought if the replay asks for that. Such a quote
   stands, so this rule has nothing to act on in a replay.
8. **A replay makes neither call and follows no holding.** It runs the
   pipeline as a plan, so "a plan compares" would reach it. Its settings
   set `RECONCILE=off`.

Points 1 to 5 change no trade under the default. Points 6 and 7 change
behaviour: a moved holding becomes one the run can exit, and a holding
without a price no longer shrinks the account for a week.

## Consequences

### Positive

- A split, a bonus, a demerger, a manual trade and a drift in cash are
  each seen in the first run after they happen, in one table.
- A holding that Kite reports under BSE is still found. The comparison
  goes by ISIN, not by the row's exchange or symbol.
- A holding the exchange moved to trade-for-trade can be sold. Today it
  cannot, and the only notice is a WARNING that repeats.
- One missing quote no longer lowers every size in the run.
- The strict mode stops the two worst cases: a second position bought
  on top of a split one, and one bought on top of a purchase whose
  snapshot was never promoted.

### Negative

- Two more Kite calls at the start of every live and plan run.
- Under `warn` the split case still trades wrongly; it is only visible.
  The default is the mode that moves nothing, not the safe one.
- Under `block_buys` an account that holds anything else of the owner's
  never buys: each such holding is one the ledger does not have. The
  strict mode is for an account the strategy has to itself.
- The match is as good as NSE's list. A holding the list does not have
  is matched by trading symbol, and reads `absent` if Kite reports it
  under BSE. With the NIFTY 500 as the universe, that is every holding
  that has left the index. `EQUITY_L.csv` has no SME share and no ETF:
  the strategy buys neither today, and one put in the file by hand is
  matched the same way.
- Point 6 changes a key in the portfolio. Three things have to agree
  first: Kite's instrument list, NSE's list and the broker's own row. A
  plan shows the move before a live run makes it.
- A paper run and a kill-switch run follow no move. A holding that
  moved since the last live run stays unsold in a kill switch, as it
  does today.
- A rename to a different symbol is not a change of series and is not
  followed. It shows as `absent`, and the owner renames it in the file.
- A second run on one day compares less than the first: the names
  traded that day are set aside.
- `block_buys` waits for the owner's run on a quiet day (step 5 of the
  plan). Its cash figure stays a reading until a run on a day with
  something unsettled.
- An exit for more shares than the account holds is still refused by
  the broker and the holding stays. The comparison says why; it does not
  cap the order.

### Neutral

- The golden files are expected not to move: every fixture holding has a
  price and an instrument, and the fixtures run in paper mode. If a row
  moves, the change reaches further than this ADR says.
- A replay's figures do not move. It makes neither call, and its broker
  already quotes a holding with no candle at its last close (ADR-038)
  and a stopped one written down (ADR-039).
- `runs/` gains one small table per run.

## Alternatives Considered

### Option 1: Status quo, the ledger alone

**Pros:**

- No new calls; the run never depends on the holdings endpoint.

**Cons:**

- Every case in Context goes unseen until the owner notices it in Kite.

### Option 2: Take positions and cash from the broker

Drop the portfolio file; the account is the truth.

**Pros:**

- Nothing to reconcile, and corporate actions arrive for free.

**Cons:**

- Everything else in the account becomes the strategy's to sell. Paper
  mode, plan mode and the backtest need a ledger regardless, so there
  would be two sources of positions, not one.

### Option 3: Correct the ledger to the broker's figures automatically

**Cons:**

- It absorbs the errors it should expose: a manual sale, a wrong fill, a
  demerger. A correction is the owner's decision, and rule 7 keeps the
  trades ledger out of anyone's hands but `record_trade`'s.

### Option 4: Follow corporate actions from NSE's own records

Adjust quantities on the ex-date from the corporate-action file.

**Pros:**

- The split is handled before it can do harm, not reported after.

**Cons:**

- The reader for those records exists since ADR-039, and the weekly run
  may not import it (ADR-039). Its store is built by hand from files
  the owner fetches, so it is as old as the last build.
- It would still not see a manual trade or a cash drift. A candidate
  for a later ADR, on top of this one.

### Option 5: Match a holding by its trading symbol alone

The first draft of this ADR.

**Pros:**

- No ISIN, and nothing kept from NSE's list.

**Cons:**

- A holding that Kite reports under BSE reads `absent` while the shares
  are in the account, and under `block_buys` the run never buys again.
- A moved holding is followed on the instrument list's word alone.

## Implementation Plan

1. **The protocol**, one commit: `Holding`, `Funds`, the two methods on
   `Broker`, `KiteBroker`, `PaperBroker` and `FakeBroker`, with tests on
   the field mapping that never print a response.
2. **The list keeps the ISIN and the series**, one commit: both NSE
   sources and the last-good copy. A copy in the old form reads as
   symbols without ISINs. `symbols()` and `saved_symbols()`, which the
   backtest's cache and `warm` read, return what they return today.
   Tests on both lists' columns and on a copy in each form.
3. **The comparison, reporting only**, one commit: the step, the table,
   the `run.json` entry, `RECONCILE` with `warn` and `off`. It writes
   each of the four funds figures of the Notes beside the ledger's
   cash. Tests: a match; fewer, more and absent; a row under BSE found
   by its ISIN; a holding without an ISIN; two holdings with one ISIN;
   a name traded today; a failed read; paper mode and a replay make no
   call; the kill switch is never held back; no name outside the ledger
   reaches a log or a file.
4. **The moved holding and the unpriced holding**, one commit. It does
   not wait for step 5. Tests: `XYZ` held with only `XYZ-BE` listed and
   the broker's row agreeing is exited as `XYZ-BE`; without the row,
   with two candidates, or with `XYZ-N1` or `XYZ-SM` alone it stays
   `unresolved`; a position already under the new symbol is added to;
   `KiteBroker` returns no quote for a last price of zero; a holding
   with no quote is valued at its last close and the run's sizes do not
   change with it; a replay's figures do not move.
5. **The gate.** The owner's `PLAN_ONLY=1` run on a quiet day, read
   against Kite's holdings and funds pages. It settles which quantities
   add up to the shares owned, and shows whether this account's rows
   come back under BSE. It cannot choose the funds figure: with nothing
   in use the four are expected to be one (Notes). This ADR is amended
   with what the run shows.
6. **`block_buys`**, one commit, on the quantities of step 5: the buy
   gate, the tolerance, `SKIP:reconcile`. Its cash cause compares
   `live_balance`. Tests: each of its five causes; a shortfall inside
   and outside the tolerance; exits and decreases go; the regime is
   untouched.
7. **Docs**: `ONBOARDING.md` section 3 (the new step) and section 5 (how
   a quantity and cash are corrected); `.env.example` regenerated;
   CLAUDE.md rule 9 if the owner's answer to question 4 changes it
   (ADR-014).
8. **Validation.** Suite green, golden files untouched, `uv run ty
   check` clean. The check against the account is step 5, inside the
   build. One thing stays open after the last commit and is recorded
   as a follow-up: a run on a day with something unsettled, the day
   after a sale or a second run on a trading day, which confirms
   `live_balance` or changes it, and shows where the day's own trades
   appear.

## References

- ADR-008 (the `Broker` protocol and the fakes), ADR-014 (CLAUDE.md
  follows a rule change), ADR-019 (fills are confirmed, so an unfilled
  order is not a cause of drift), ADR-022 (a plan writes nothing),
  ADR-029 (the state files), ADR-034 (series and trade-for-trade),
  ADR-035 (which calls are address-checked), ADR-036 (pacing), ADR-038
  (a replay's quote without a candle), ADR-039 (write-downs, the
  reader), ADR-040 (charges), ADR-048 (what was booked today)
- `src/stocks_on_the_move/broker.py` (`Broker`), `context.py`
  (`token_of`), `execution.py` (`live_value`), `pipeline.py` (`run`,
  `gather_snapshots`, `resize_positions`), `universe.py` (`base_symbol`,
  the two NSE lists), `ledger.py` (`booked_today`), `backtest.py`
  (`ReplayBroker`, `_sim_settings`), `candles.py` (the overlap check
  that refetches an adjusted history)
- Kite Connect, *Portfolio*:
  <https://kite.trade/docs/connect/v3/portfolio/>, and *User*, funds and
  margins: <https://kite.trade/docs/connect/v3/user/> (read 2026-12-24;
  both refused the request on 2026-12-29)
- Zerodha's samples, `holdings.json`, `margins_equity.json` and
  `instruments_nse.csv`: <https://github.com/zerodha/kiteconnect-mocks>,
  and its Go client's `Holding` and `Margins`:
  <https://github.com/zerodha/gokiteconnect> (read 2026-12-29)
- NSE, `EQUITY_L.csv` and `ind_nifty500list.csv`, the lists of
  `universe.py` (headers read 2026-12-29)

## Notes

What we do not know, and the owner's own account settles (steps 5 and
8 of the plan):

- **Which of Kite's quantities add up to the shares owned at the start
  of a run.** The documentation calls `quantity` "Realised Quantity(T+2)"
  and `t1_quantity` "Quantity on T+1 day after order execution". The
  sample response has six more, among them `used_quantity`,
  `opening_quantity` and `collateral_quantity`, and an `mtf` object with
  two of its own. Nothing read says where a sale made earlier the same
  day, or pledged shares, appear.
- **Which funds figure is the ledger's cash.** The sample response
  offers `net`, and under `available`: `cash`, `opening_balance` and
  `live_balance`. The documentation calls `opening_balance` "Opening
  balance at the day start" and `live_balance` "Current available
  balance". In the sample `cash` equals `opening_balance`, `net` equals
  `live_balance`, and the two pairs differ by `utilised.debits`. So
  with nothing in use the four are one figure, and a quiet day cannot
  choose among them. The day after a sale, with settlement still to
  come, they may differ. `live_balance` is this ADR's reading until
  such a day: it is cash alone, net of what the day has used.
- **Under which exchange this account's holdings come back.** That a
  row can be under BSE is in Zerodha's sample. That a share bought on
  NSE comes back so is what threads on Kite's forum report; the forum
  refused the request, and none was read.

Revised on 2026-12-29 after an outside review of the draft. Each
finding was checked against the code, the cached instrument list and
Zerodha's published samples.

- **Matching by symbol.** Now by ISIN (points 2 and 3, Option 5).
- **The lookup by base symbol.** The review counted the bonds and
  government securities in the instrument list, and the counts are
  right. No base symbol in that list is shared with a share today.
  Point 6 now names the series it may follow, asks for the broker's
  row, and adds to a position where it would have overwritten one.
- **A holding at the broker alone** now holds back buys in the strict
  mode (point 5).
- **The cash figure** cannot be settled from here, and not on a quiet
  day either. The plan has a gate for the quantities (step 5) and
  names the run that would settle the figure (step 8).
- **Smaller ones.** A replay is told apart from a plan (point 8); a
  quote of nought in a replay stands (point 7); `SKIP:reconcile` is
  the reason a held-back buy shows (point 5). Three statements of the
  draft were out of date and are corrected: that charges are booked at
  a flat rate, that a replay counts a name without a candle for
  nothing, and that no reader of NSE's corporate actions exists.

Put to the owner:

1. **Is the Zerodha account the strategy's alone?** If it is,
   `block_buys` is the mode to run. If it also holds other shares or
   other cash, `warn` is: every other holding would hold back the buys,
   and the cash comparison can only ever say "at least".
2. **Should the run follow a change of series itself** (point 6), or
   only report it and wait for the file to be edited?
3. **The cash tolerance.** Rs 100 is a guess at contract-note rounding
   over a few weeks.
4. **CLAUDE.md rule 9** says a run never logs "the contents of a Kite
   response". Point 4 writes two things that come from one: the broker's
   quantity for a holding the ledger already has, and the broker's
   funds figures, four of them until one is confirmed. If the owner
   reads the rule as covering those, either they are left out and only
   the verdict is written, or this ADR amends the rule in the same
   commit (ADR-014).
5. **The default.** `warn` changes no trade. The review would have a
   live run hold back its buys unless told otherwise.
6. **A snapshot nobody promoted** can also be seen without the broker,
   by setting the last booking run's `next_portfolio.csv` beside
   `current_portfolio.csv`. That would work in a shared account and in
   paper mode. It is not designed here; is it wanted, here or in an ADR
   of its own?
