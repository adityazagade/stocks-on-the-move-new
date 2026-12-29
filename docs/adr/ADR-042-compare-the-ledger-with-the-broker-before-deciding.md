# ADR-042: Compare the ledger with the broker before deciding, and keep hold of a holding the exchange moved

- **Status**: Superseded by [ADR-051](ADR-051-block-buys-and-the-moved-holding-go-live-before-the-quantity-check.md)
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
- **An order whose outcome the run never learnt.** A live order is
  sent, the connection fails while the run waits for the verdict, and
  the run fails. `orders.csv` says `PLACED`, nothing is booked, and the
  order may have filled. If the connection fails on the send itself
  there is not even a row: an order is never sent twice (ADR-036).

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
   settable answers. The replay's broker is passed where a `Broker` is
   asked for, so it gets both too. A replay never calls them (point
   8), and each raises as its order calls do: a replay has no account.
2. **A holding's ISIN comes from NSE's list.** The source of step 4's
   list keeps each symbol's ISIN and series, and saves them in a file
   of their own beside its last-good copy. The copy keeps its form,
   one symbol a line, for everything else that reads it. A holding
   whose own symbol is in `EQ`, `BE` or `BZ` has the ISIN the list
   gives its base symbol. A holding in any other series has none from
   the list: `base_symbol` makes `XYZ` of `XYZ-N1`, and a bond is not
   the share. Nothing more is downloaded, and the symbols the list
   gives the run, the backtest and `warm` are the ones it gives today.
   A run on a fixed list, as the tests have, has ISINs only if the
   list is given them. A holding without an ISIN is matched by its
   trading symbol and is never followed.
3. **The comparison.** The two reads are made at step 3, after the
   portfolio, the cash and the instrument list are loaded and before the
   kill switch. The comparison is made at step 4, as soon as the list is
   read.
   - **Which row is a holding's.** By ISIN where the list gives the
     holding one: the broker's row with that ISIN, under whatever
     exchange and trading symbol Kite reports it. If Kite reports two
     rows with it, their quantities are added, each row once. Without
     an ISIN, by trading symbol among the rows reported under NSE.
   - **In this order.** Each holding's row is found, a moved holding
     is followed (point 6), and then the quantities are compared.
   - **Quantity.** The ledger's against the row's settled plus T+1
     quantity. Holdings of the ledger that share an ISIN are counted
     together. That sum is a reading of Kite's fields. The owner's run
     of plan step 5 tests it before anything is held back on it.
   - **A name traded today.** A day's purchases are in Kite's
     positions and reach its holdings the next trading day (Notes). So
     a holding with a trade booked today (ADR-048's record) cannot be
     checked. It is `traded_today`: its figures are written, and the
     broker's row for a name sold out today is not counted below. It
     is counted on its own, not among those that differ, and the run
     logs one WARNING for all of them. It is no `match` either: see
     point 5.
   - **What is left over.** The broker's rows that no holding of the
     ledger matched are counted.
   - **Cash.** The ledger's figure against the broker's.

   A live run compares, and so does a plan of one. A paper run does
   not: its ledger records trades that were never sent. Nor does a
   plan made with `ALLOW_KITE_EXECUTION=0`, which plans a paper run. A
   kill-switch run ends before the list is read, so it compares at
   step 3, by trading symbol alone.
4. **What is written and logged, and nothing else** (CLAUDE.md rule 9):
   - `reconcile.csv`: `symbol`, `ledger_qty`, `broker_qty`, `exchange`
     (the one Kite reports the row under; `BSE|NSE`, in that order,
     where rows under both were added), `matched_by` (`isin`, `symbol`
     or blank) and `verdict` (`match`, `fewer`, `more`, `absent`,
     `traded_today`), for the ledger's holdings only;
   - in `run.json`: the mode, the ledger's cash, the broker's cash,
     their difference whatever its size, how many holdings were
     compared, how many of them had shares in the T+1 quantity, how
     many differ and how many traded today, the **count** of holdings
     at the broker that the ledger does not have, and whether buys
     were held back, with each cause;
   - one WARNING per difference, and one INFO line when there is none.

   Holdings the ledger does not know are never named, counted in shares
   or valued, in a log or in a file. A read that fails is an ERROR in
   the log and `failed` in `run.json`. It never stops a run, and never a
   kill switch.

   Rule 9 forbids logging "the contents of a Kite response". The commit
   that first writes these figures amends it to allow them and nothing
   else, in a run's log and its own files (ADR-014): the broker's
   quantity for a holding the ledger has and the exchange Kite reports
   it under, the count of those holdings that had shares in the T+1
   quantity, the count of holdings the ledger does not have, and the
   equity segment's funds figures.
5. **`RECONCILE`**, a new setting:
   - `block_buys`, the default: each of these holds back every buy and
     top-up for the run:
     - a quantity that differs;
     - a holding at the broker that the ledger does not have;
     - a holding that point 6 leaves `unresolved`;
     - a trade booked today by an earlier run, whether or not the
       portfolio file has it: what it did to the account cannot be
       checked until the next trading day;
     - an order of an earlier live run today, unless its row in that
       run's `orders.csv` says finally that nothing filled. A row
       with no final verdict may have filled, a row that filled may
       not have been booked, and a fill of today is not in the
       holdings yet. An `orders.csv` that cannot be read counts as
       such an order;
     - a cash shortfall beyond `RECONCILE_CASH_TOLERANCE` (default
       Rs 100);
     - a read that failed.

     Each cause is settled at the comparison, before the run trades. A
     run's own exits never hold back its own buys. "Today" is the date
     in IST: an order or a trade holds back the buys of the runs that
     start on its date, and from the next date the comparison has the
     fill.

     So that every live order leaves a row, the row is written before the
     order is sent, as `SENDING`, and an order whose row cannot be written
     is not sent. That holds in every live run, whatever `RECONCILE` is: a
     run under `warn` or `off` has to leave the same evidence for a later
     run under `block_buys`. The row becomes `PLACED` with the broker's
     id. It becomes `REFUSED`, a final verdict, when Kite answers the send
     with a 4xx status: the request was at fault and no order was taken. A
     5xx, an answer that cannot be read and no answer at all prove
     nothing, and the row stays `SENDING`.

     `orders.csv` is rewritten whole each time a row changes. Every
     rewrite, the one at the end of the run included, goes to a new
     file beside it, which is flushed to the disk and then renamed over
     it. A rewrite that is cut short leaves the table as it was, and
     never a shorter one that still reads. The rule that an order needs
     its row has no exception: an exit, a decrease and a kill switch's
     sale need theirs as a buy does. A row that cannot be brought up to
     date after the send keeps the last status that reached the disk,
     `SENDING` or `PLACED`: the run logs an ERROR, goes on to the
     verdict and the booking, and a later run that day does not buy.

     Exits and decreases go, as they do in a bear regime. What was held
     back reads `SKIP:reconcile` in `sizing.csv` and `candidates.csv`.
     The regime in the log and in `run.json` stays the index's.
   - `warn`: report, and go on exactly as today.
   - `off`: neither call is made.

   The run never corrects anything. A quantity is corrected by the owner
   in `current_portfolio.csv`, which is the owner's file to write; cash
   by a dated row in the cash ledger. A fill that was never booked is
   corrected the same way: its shares in the file, what they cost as a
   row in the cash ledger, and the trades ledger left alone (rule 7).
6. **A holding the instrument list no longer names is followed to its
   new series, on evidence.** The lookup is part of the comparison and
   comes after the reads. The run follows the holding when all of this
   holds:
   - the holding's own symbol is in `EQ`, `BE` or `BZ`, the three
     series the run's universe has: 2,468, 162 and 33 names on
     2026-12-27. `base_symbol` also reads bonds, government securities,
     rights entitlements, partly paid shares and the SME series: it
     makes `XYZ` of `XYZ-N1` and of `XYZ-RE`. A holding in one of those
     is never followed into a share;
   - exactly one NSE instrument shares its base symbol;
   - that instrument is in `EQ`, `BE` or `BZ` too;
   - the broker holds that security: a row with the ISIN that NSE's
     list gives the base symbol.

   The run then carries the holding under the new trading symbol, in
   its candles, its exits, its orders and the portfolio file it writes
   at step 12, with a WARNING and `moved` in `run.json`.

   If the portfolio has other positions with that base symbol in those
   three series, under the new symbol or an older one, all of them are
   added only when together they add up to the broker's quantity. When
   they do not, the same shares may be in the file twice, and each is
   left as it is.

   Anything else is `unresolved`, and the holding is left as it is: a
   holding or a candidate in another series, no candidate or several,
   no ISIN in the list, no row at the broker with it, or positions that
   do not add up. A run with no row or no list
   to go by follows nothing: a paper run, a run under `RECONCILE=off`,
   a run whose read failed, and a kill-switch run, which has no list.
7. **A holding with no live price is valued at the last close in its
   snapshot**, in every valuation from step 9 on: those that size
   something, at steps 9 to 11, and the closing equity of step 12. By
   then the rank step has read every holding's candles. It is named in
   a WARNING and under `unpriced` in `run.json`. With no
   snapshot either, it counts for nothing, as today. The opening figure
   at step 3 comes before the candles and before the kill switch, and is
   computed as today. An order still needs a live price.

   "No price" is a quote that did not come back, and what counts as one
   is the broker's to say. `KiteBroker`'s last-price call returns a
   last price of zero, or a missing one, as `0.0` today. From here it
   returns no quote for it. Every reader takes a missing quote and
   `0.0` alike, so nothing else changes. Its call for a quote with
   depth is left as it is: the bid and the ask it returns price an
   order in a series without market orders (ADR-034).

   The replay's broker gives every holding a quote: its last close
   where it did not trade (ADR-038), written down where ADR-039 says
   so, to nought if the replay asks for that. Such a quote stands, so
   this rule has nothing to act on in a replay.
8. **A replay makes neither call and follows no holding.** It runs the
   pipeline as a plan, so "a plan compares" would reach it. Its settings
   set `RECONCILE=off`.

Under `warn`, points 1 to 5 change no trade but one: in a live run,
whatever the setting, an order whose row cannot be written is not sent.
Under the default they change one thing more: a run that finds a
difference, or cannot look, does not buy. Point 6 changes behaviour where
a run compares: a moved holding becomes one it can exit. Point 7 changes
it in every run but a replay: a holding without a price no longer shrinks
the account for a week.

## Consequences

### Positive

- A split, a bonus, a demerger, a manual trade and a drift in cash are
  each seen in the first run after they happen, in one table.
- A holding that Kite reports under BSE is still found. The comparison
  goes by ISIN, not by the row's exchange or symbol.
- A holding the exchange moved to trade-for-trade can be sold. Today it
  cannot, and the only notice is a WARNING that repeats.
- One missing quote no longer lowers every size in the run.
- The default stops the worst cases: a second position bought on top
  of a split one, on top of a purchase whose snapshot was never
  promoted, or by a second run on a day whose first was cut short.

### Negative

- Two more Kite calls at the start of every live and plan run.
- The default can cost a week's buys for a difference that is the
  comparison's own: a quantity of Kite's read wrongly, a holding NSE's
  list does not have, a read that failed. A plan shows it before the
  live run, and `RECONCILE=warn` lets a run through.
- In an account that holds anything else of the owner's, the default
  never buys: each such holding is one the ledger does not have. Such
  an account runs under `warn`, where the split case still trades
  wrongly and is only visible.
- The match is as good as NSE's list. A holding the list does not have
  is matched by trading symbol, and reads `absent` if Kite reports it
  under BSE. So is a holding in a series other than `EQ`, `BE` and
  `BZ`. With the NIFTY 500 as the universe, that is every holding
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
- On a day with a trade already booked, or an order whose outcome is
  not known, a second run does not buy under the default, whatever the
  reason for running again. A retry of a live run that failed after
  its first order is such a run.
- A run now reads one thing an earlier run left under its own
  directory: the `orders.csv` of the day's live runs. Until now a run
  read the state files alone.
- A live run that has no run directory, or cannot write `orders.csv`,
  sends no order, under any setting of `RECONCILE`. That includes an
  exit and a kill switch's sale: the
  run ends with an ERROR, and the shares stay until the directory can
  be written or the owner sells them in Kite. Until now a file of the
  run directory that could not be written never stopped anything
  (ADR-006). Option 7 is the other way.
- A sale can still be sent twice in a day: the comparison holds back
  buys alone. A second run works from the same portfolio file. It
  does not repeat a size decrease, because the rebalance's date is
  written before the first one trades (ADR-027); under `FORCE_RESIZE`
  it does. A sale to raise cash that the first run sent and never
  booked is sized and sent again. The order's row tells the second
  run, and a plan before it, that the order went out. It does not
  stop the sale. A guard is left to an ADR of its own (Notes).
- `block_buys` waits for the owner's run on a quiet day (step 5 of the
  plan), and the setting defaults to `warn` until then. Its cash figure
  stays a reading until a run on a day with something unsettled.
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
- `runs/` gains one small table per run, and `orders.csv` two
  statuses, `SENDING` and `REFUSED`. A send the broker refuses still
  ends the run as it does today.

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

### Option 6: A third read, of the day's positions

Kite's positions show what was bought and sold today, which its
holdings do not.

**Pros:**

- A name traded today could be checked the same day.

**Cons:**

- A third set of the broker's fields to map, for the one case of two
  runs on a day. Holding back the second run's buys covers it with
  what the trades ledger already knows.

### Option 7: Ask for the order's row before a buy alone

An exit, a decrease and a kill switch's sale would be sent when their
row cannot be written.

**Pros:**

- A directory that cannot be written never keeps a kill switch from
  selling.
- A sale nobody recorded cannot lead to a second purchase: the holding
  is still in the file, and the cash a later run believes it has is
  less than the account's, not more.

**Cons:**

- A sale nobody recorded can be made again where shares remain: a
  sale of part of a holding, or one that filled in part. The broker
  refuses only a sale of more than the account holds. With no row,
  nothing tells the later run, or a plan before it, that an order
  went out.
- The run directory and the ledgers are under the one `RUNS_DIR`. A
  run that cannot write a row there can rarely book the sale either,
  so the sale would leave a ledger that is wrong until the owner
  mends it by hand.
- Two rules where one will do.

## Implementation Plan

1. **The protocol**, one commit: `Holding`, `Funds`, the two methods on
   `Broker`, `KiteBroker`, `PaperBroker`, `FakeBroker` and the replay's
   broker, with tests on the field mapping that never print a response.
2. **The list keeps the ISIN and the series**, one commit: both NSE
   sources, and a file beside the last-good copy that holds them. The
   file is used only when it has the copy's date and the copy's
   symbols. A copy without it, or with one that is of another date,
   lists other symbols or cannot be read, reads as symbols without
   ISINs. Each of the two is written through a new file renamed over
   the old one. The copy itself, `symbols()` and `saved_symbols()`,
   which the backtest's cache and `warm` read, are what they are
   today. Tests on both lists' columns, on a copy with the file and
   without, and on a refresh cut short between the two files.
3. **The comparison, reporting only**, one commit: the step, the table,
   the `run.json` entry, `RECONCILE` with `warn` and `off`, and `warn`
   the default until step 6. `.env.example` is regenerated with the
   setting: a test holds it to the settings. It writes each of the
   four funds figures of the Notes beside the ledger's cash. It is the
   first commit to write a figure of the broker's, so it amends
   CLAUDE.md rule 9 (ADR-014). Tests: a match; fewer, more and absent;
   a row under BSE found by its ISIN; rows under both exchanges with
   one ISIN, added once and shown as `BSE|NSE`; a holding without an
   ISIN; a holding in another series, which is given none; two
   holdings with one ISIN; a name traded today; a failed
   read; paper mode and a replay make no call; the kill switch is
   never held back; no name outside the ledger reaches a log or a
   file.
4. **The unpriced holding**, one commit. It does not wait for step 5.
   Tests: `KiteBroker` returns no quote for a last price of zero, and
   its quote with depth still carries a bid and an ask beside one; a
   holding with no quote is valued at its last close and the run's
   sizes do not change with it; a replay's figures do not move.
5. **The gate.** The owner's run on a quiet day with `PLAN_ONLY=1`,
   `ALLOW_KITE_EXECUTION=1`, `RECONCILE=warn` and `KILL_SWITCH=0`,
   read against Kite's holdings and funds pages. It tests the reading
   of point 3, that settled plus T+1 is the number of shares owned,
   and shows whether this account's rows come back under BSE. It
   cannot choose the funds figure: with nothing in use the four are
   expected to be one (Notes). What it shows is recorded under
   Implementation Status, and nothing else in this ADR is rewritten
   for it:
   - **Borne out**: both reads succeeded, the ledger has at least one
     holding, and every holding reads `match` once the owner has set
     right what truly differed. Steps 6 and 7 are built as written.
     If no holding had shares in the T+1 quantity, the run has tested
     the settled quantity alone, and the record says so.
   - **Inconclusive**: a read failed, the comparison was not made, or
     the ledger has no holding. Nothing is concluded, and nothing
     more is built until a run that is conclusive.
   - **Not borne out**: a holding that Kite's page shows in the
     ledger's quantity reads otherwise. Steps 6 and 7 are not built,
     and `RECONCILE` keeps `warn` and `off` with `warn` its default.
     A new ADR decides the quantities and what is held back on them.
     It supersedes this one, which is then marked Superseded and
     otherwise left as written (ADR-001).
6. **`block_buys`, and the default**, one commit, built only if step 5
   bears the quantities out: the buy gate, the tolerance,
   `SKIP:reconcile`, the order's row written before it is sent under every
   setting of `RECONCILE`, and `block_buys` as the setting's default, with
   `.env.example` regenerated for the tolerance and the default. Its cash
   cause compares `live_balance`. Tests: each of its causes but the one
   step 7 brings; a trade booked today holds back the buys with the name
   in the portfolio file and without it; a run's own sale does not hold
   back its buys; a live run that fails while it waits for an order's
   verdict, one whose send gets no answer, one that fails between an
   order's fill and its booking, and one that completed with an order
   still open, each hold back the buys of a run later that day; so does an
   `orders.csv` that cannot be read; a send answered with a 4xx is
   `REFUSED` and one answered with a 5xx stays `SENDING`; an order whose
   row cannot be written is not sent, a kill switch's sale among them; a
   rewrite of `orders.csv` that is cut short leaves the earlier table
   whole, its `SENDING` row included, and so does the rewrite at the end
   of the run; a row that cannot be brought up to date keeps its last
   status and the order is still confirmed and booked; a live run under
   `warn` and one under `off` leave the same rows; a refused send, a paper
   run's order and an order of the day before hold back nothing; a
   shortfall inside and outside the tolerance; exits and decreases go; the
   regime is untouched. A test of a live run that is not about the
   comparison names the mode it runs under.
7. **The moved holding**, one commit, built only with step 6: adding
   positions rests on the same quantities. Tests: `XYZ` held with only
   `XYZ-BE` listed and the broker's row agreeing is exited as `XYZ-BE`;
   without the row, with two candidates, or with `XYZ-N1` or `XYZ-SM`
   alone it stays `unresolved`; `XYZ-N1` and `XYZ-RE` held are not
   followed to `XYZ`; positions of one base symbol are added when together
   they are the broker's quantity, and each stays as it is when they are
   not; an `unresolved` holding holds back the buys.
8. **Docs**: `ONBOARDING.md` section 3 (the new step) and section 5 (how
   a quantity and cash are corrected, and when to run under `warn`).
9. **Validation before Implemented.** Suite green, golden files
   untouched, `uv run ty check` clean. The check of the quantities is
   step 5, inside the build. One run is left after the last commit: on
   a day with something unsettled, the day after a sale or a second
   run on a trading day. It shows whether `live_balance` is the
   ledger's cash on such a day, and where the day's own trades appear.
   It decides whether the ledger's cash agrees with the broker's, so
   this ADR stays Accepted until it is made, as ADR-040 waits for its
   contract note. What it shows is recorded under Implementation
   Status. Each of the four figures is set against the ledger's cash
   with the one tolerance, and Kite has to have given all four:
   - **Borne out**: `live_balance` agrees and at least one of the
     other three does not. This ADR is marked Implemented.
   - **Inconclusive**: a figure is missing or the comparison was not
     made; or all four agree, so the day could not tell them apart;
     or none agrees. Where none agrees the ledger is looked into
     first, against the contract notes and the funds statement: a
     difference in the ledger does not show the figure to be the
     wrong one. The run is made again on another such day.
   - **Not borne out**: `live_balance` does not agree and another of
     the figures does, once the ledger has been looked into in the
     same way. A new ADR names the figure. It supersedes this one,
     which is then marked Superseded and otherwise left as written
     (ADR-001). Until that one is built the cash cause can hold back
     a day's buys wrongly. A plan shows it before the live run, and
     `RECONCILE=warn` lets the run through.

## References

- ADR-006 (the run directory, whose files never stopped a run),
  ADR-008 (the `Broker` protocol and the fakes), ADR-014 (CLAUDE.md
  follows a rule change), ADR-019 (fills are confirmed, and an order's
  row is written), ADR-022 (a plan writes nothing), ADR-029 (the state
  files), ADR-034 (series and trade-for-trade), ADR-035 (which calls
  are address-checked), ADR-036 (pacing, and why an order is never
  sent twice), ADR-038 (a replay's quote without a candle), ADR-039
  (write-downs, the reader), ADR-040 (charges), ADR-048 (what was
  booked today)
- `src/stocks_on_the_move/broker.py` (`Broker`), `context.py`
  (`token_of`), `execution.py` (`live_value`, `_place`, `await_fill`),
  `pipeline.py` (`run`, `gather_snapshots`, `resize_positions`),
  `universe.py` (`base_symbol`, the two NSE lists), `ledger.py`
  (`booked_today`), `backtest.py` (`ReplayBroker`, `_sim_settings`),
  `candles.py` (the overlap check that refetches an adjusted history)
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

## Implementation Status

Accepted on 2026-12-29, after six revisions. The owner did not accept
it in so many words. Asked whether they did, they answered that the
reviewer could settle that question and that it should not need
them. Earlier that day they had asked for the ADRs and the code to be
reviewed with the reviewer, and said that an accepted ADR is not
changed. The reviewer gave its technical sign-off of this text the
same day, and did not call that an acceptance. The status rests on
the owner's words and is the owner's to undo.

Once this ADR is accepted, its Context, Decision, Consequences,
Alternatives, Implementation Plan and Notes are not changed. A change
to a decision is a new ADR (ADR-001). Three things are still written:
the status line with its date, the row in the index, and this section,
which records what each step built and what the owner's two runs
showed.

What was built, step by step:

1. **The protocol** (2026-12-29). `broker.py` has `Holding`: trading
   symbol, exchange, ISIN, settled and T+1 quantity, and `owned`,
   their sum. It has `Funds`: `net`, `cash`, `opening_balance` and
   `live_balance`. `Broker` has `holdings()` and `funds()`.
   `KiteBroker` makes both through the paced call, as reads, so a
   lost connection is tried again. Nothing calls either yet. What the
   build settled:
   - **A row that cannot be read is a `BrokerError` that quotes
     nothing of it**, and its traceback has no chain to the error
     that would. The same goes for an answer the SDK could not parse:
     its own error quotes the body, so it is replaced.
   - **Only an empty list is an empty account.** No answer, or one
     that is not a list of rows, is an error.
   - **A quantity is a whole number of shares, read exactly**, not
     through a float, and a name is text. Anything else is a row
     that cannot be read.
   - **A cash figure that is missing, not a number or not finite is
     `None`**, never nought.
   - **`FakeBroker`'s account is empty, with no figures, until a test
     sets it**, and `account_error` is what both reads then raise.

   The reviewer's reading of the first commit brought the second,
   third and fourth of these, and the SDK's error in the first.
2. **The list keeps the ISIN and the series** (2026-12-29).
   `universe.py` has `Listing`: an ISIN and a series. `UniverseSource`
   has `listings()` beside `symbols()`: what the list said of each
   symbol at the last `symbols()`. `NseArchives` saves them in
   `universe-<name>-isin.csv` beside the copy, each of the two
   through a rename, and reads that file only with the copy's date
   and the copy's symbols. A `StaticUniverse` takes listings as its
   second argument. What the build settled:
   - **The symbols do not depend on the two new columns.** A list
     without an ISIN column gives its symbols as before, with a
     WARNING.
   - **A list fetched as symbols alone writes no file**, and a file
     left from an earlier list is told apart by its symbols.
   - **The two fetch functions return listings** where they returned
     symbols, and `nse_universe_symbols` gives the set it gave.
   - **A refresh removes the file before it puts the new copy in
     place**, so the ISINs of the list before are never read with
     it. If they cannot be removed, both files stay as they were.
   - **A symbol the list names twice keeps only what its rows agree
     on**, and a saved file that names a symbol twice is not used.
   - **A saved file that cannot be parsed is not used**: bytes that
     are not text, a quote never closed, a field too long.
   - **Each write goes to a file with a name of its own**, so two
     runs writing at once each rename a whole file.
   - **One run saves at a time.** A save holds
     `universe-<name>.lock` while it removes the file and writes the
     two, so what is left is one run's pair. The fetch is done
     before the lock is asked for. A save that waits ten seconds for
     it gives up with a WARNING, and the run goes on.

   The reviewer's reading of the first commit brought the last five.
3. **The comparison, reporting only** (2026-12-29). `reconcile.py`
   has the two reads of step 3, the comparison and its report, and
   `RECONCILE` is `warn` or `off`, with `warn` the default.
   `CLAUDE.md` rule 9 names what may be written. What the build
   settled:
   - **`fewer` and `more` say what the broker has** against the
     ledger. `broker_qty` is blank, not nought, where no row was
     found.
   - **Holdings that share an ISIN keep each its own `ledger_qty`**
     and share the broker's quantity and the verdict of the two sums.
   - **A holding with an ISIN from the list is never matched by its
     symbol.** If Kite's row has no ISIN the holding reads `absent`
     and the row is counted as one the ledger does not have.
   - **A row of the broker's with no share in it is no holding**: it
     is not counted among those the ledger does not have.
   - **A group is `traded_today` when any name with its ISIN, or its
     symbol, has a trade booked today**, held or sold out.
   - **A name is sold out today when the ledger no longer holds it
     and a sale of it is booked today.** A purchase alone sets no row
     aside: shares at the broker that the portfolio file does not
     have are counted.
   - **The comparison reads the day's trades itself and keeps them
     nowhere.** The run's own record of them (ADR-048) is taken when
     a step first asks, as before, so that comparing changes no
     decision.
   - **Holdings compared** are those not `traded_today`.
   - **The broker's cash is `live_balance`**, and the difference is
     the broker's figure less the ledger's. A figure Kite did not
     give leaves the difference empty: nothing is set against nought.
     `run.json` has each of the four figures and each one's
     difference from the ledger's cash.
   - **A cash difference above Rs 100 is a WARNING.** The setting
     for it comes with step 6.
   - **`run.json` says so when a run does not compare**, with the
     reason: `paper` or `off`.
   - **One read failing leaves the other compared**, and the entry
     reads `failed` with the read's name. So does a comparison that
     breaks: it is caught, logged by its type, and the run goes on.
   - **An error is logged by its type alone.** Its message may quote
     Kite's answer.
   - **With an empty list the comparison is still made**, before the
     run ends for want of a universe, by trading symbol.

   The reviewer's reading of the first commit brought the two on
   the day's trades.
4. **The unpriced holding** (2026-12-29). `KiteBroker`'s last-price
   call gives no quote for a last price that is not above nought.
   From step 9 on, `live_value` values a holding no quote came back
   for at the last close in its snapshot. What the build settled:
   - **"No quote" is a symbol the broker's answer does not have.** A
     quote of nought that came back stands, which is how a replay's
     write-down is left alone.
   - **Kite's last price is no quote unless it is a finite number
     above nought.** Nought, a missing one, one below nought, a flag,
     text that is no number and a number too large are none, and the
     other names asked for with it keep their quotes.
   - **The WARNING is logged once a run for each such holding**, and
     `run.json` has `unpriced`: each name and the close it was
     valued at, empty where it had none. It is written when the
     first such holding is met, so a run that fails later has it,
     and again at step 12, where a run with every quote has it
     empty. A kill-switch run, and a run that ended before it met
     one, do not have it.
   - **Four valuations use it**: step 9's, step 10's, the one after
     each purchase at step 11 and step 12's closing equity. Step 3's
     opening figure is computed as before.

   The reviewer's reading of the first commit brought the flag and
   the number too large.

   Checked on NSE's two lists as fetched that day into a scratch
   directory: `EQUITY_L.csv` gave 2,666 symbols with 2,666 distinct
   ISINs, in the series EQ, BE and BZ; the NIFTY 500's list gave 500
   with 500. The symbols are those of the copies saved two and six
   days before, and three listed since.

On 2026-12-29, the owner instructed that the remaining implementation
steps be built together, ahead of the account validation in step 5.
The implementation sequence therefore changed. The validation
requirements remain outstanding. The quantity-dependent behaviour
awaits successful validation under step 5, and step 9 remains
necessary before this ADR is marked Implemented.

So steps 6 to 8 were built before the run of step 5, and what rests
on Kite's quantities is built and left switched off until that run
bears them out: `RECONCILE` keeps `warn` as its default, with
`block_buys` there to be chosen. If the run does not bear them out,
the default is not changed, and the new ADR that step 5 asks for
decides what becomes of what was built.

6. **`block_buys`, and the order's row** (2026-12-29), with `warn`
   still the default. `RECONCILE` takes `block_buys`, and
   `RECONCILE_CASH_TOLERANCE` is a setting. The comparison returns
   its causes to the run, and the size rebalance and the buy step
   write `SKIP:reconcile`. `execution.py` writes an order's row
   before the order is sent. What the build settled:
   - **An order with no row ends the run.** The send is not made,
     the run fails as `OrderNotRecorded`, and no later order is
     tried: none could be recorded either.
   - **The run's own word says whether an order leaves.** A context
     that does not say it is a paper run needs the row.
   - **`REFUSED` is an error of Kite's with a status from 400 to
     499.** Kite's client gives an answer it could not read a 5xx of
     its own. A rate limit that outlasts its retries leaves
     `SENDING`: it is told by its message too, which proves no
     status. The row has the error's type and nothing of its
     message, and the error leaves as it came, so the run ends with
     the status it always had.
   - **Every rewrite of `orders.csv` goes through the one write**, a
     paper run's and a plan's too. The bytes are what they were.
   - **Which run could send orders is read from its `run.json`**:
     `ALLOW_KITE_EXECUTION` set and `PLAN_ONLY` not. A kill-switch
     run's directory is named alike whether it sold in the account
     or on paper. A `run.json` that cannot be read, or does not say,
     counts as a run that could.
   - **No table is no order, and a table that cannot be read is
     one.** So is a day's directory that cannot be listed, and an
     entry in it that cannot be looked at. A row holds nothing back
     when its status is `REFUSED`, `REJECTED` or `CANCELLED` and its
     filled quantity is nought, read exactly.
   - **A cash figure Kite did not give holds back the buys**, as a
     read that failed does: the run cannot look. So does a
     comparison that breaks.
   - **`run.json` names the causes under `warn` too**, with
     `buys_held_back` false: what `block_buys` would have held back
     on. They are `read_failed`, `no_cash_figure`, `cash_shortfall`,
     `quantity_differs`, `broker_only`, `traded_today` and
     `orders_today`. The entry also has the tolerance, the number of
     names with a trade booked today, and the number of the day's
     earlier orders that may have filled.
   - **`SKIP:reconcile` is written where a buy would have been
     sent**, after every rule of the strategy's. A bear regime and a
     want of cash keep their own words. Nothing is bought, so each
     candidate is judged against the cash the run has, and more of
     them can read `SKIP:reconcile` than would have been bought.
   - **A kill-switch run holds nothing back**: it buys nothing. Its
     entry still names what it found.
   - **One WARNING covers the day's trades**: how many names have a
     trade booked today, and which holdings were left uncompared. It
     takes the place of step 3's line for those holdings.
   - **The write that replaces a file whole moved to `files.py`**,
     which the run directory and the universe share. The console
     imports the run directory's module and nothing of the
     strategy's (ADR-031).
   - **A test's context is a live one when its settings are**, as
     `main` makes it, and the two tests that sent a live order
     without a run directory were given one.

   The reviewer's findings on that commit, corrected in the next
   (2026-12-29):
   - **`REFUSED` only where every attempt of the send was answered
     with a 4xx.** A send is tried again after a rate limit, and a
     rate limit is told by its message as well as by its status
     (ADR-036), so the attempt before may have been taken. An error
     of a later attempt then leaves as a `BrokerError`, the row
     stays `SENDING` and the run ends `failed:BrokerError`; a later
     attempt that goes through is logged at ERROR. Whether a send is
     tried again at all after such an answer is ADR-036's rule, and
     ADR-049 proposes the change to it.
   - **A verdict with no filled quantity leaves the row's quantity
     blank.** Absent, null or not a whole number of shares: what is
     booked is what ADR-019 always booked, the run logs an ERROR,
     and a later run that day does not take it that nothing filled.
     An order the order book does not show yet reads the same.
   - **What is read of an earlier run is a regular file**, opened
     without following a link and without waiting. A link or a pipe
     where `orders.csv` belongs is a table that cannot be read, and
     where `run.json` belongs a run that could send. A table that
     names a column twice cannot be read, and a row with a cell too
     many or too few is an order that may have filled.
   - **"Today" is the date the run started on**, the one that names
     its directory. `main` hands it to the context, and the
     comparison reads the day's trades and the day's orders by it,
     so a run that crosses midnight keeps its day's evidence. Where
     nothing fixed a start the date is read from the clock once.
   - **`RECONCILE_CASH_TOLERANCE` is a finite number.**

   The reviewer also found that the last line a failed run logs
   carries the text of Kite's error, as it has since ADR-015. That
   is not this ADR's to change, and ADR-050 proposes it.

   Both ADRs were accepted and built the same day. ADR-049 took the
   first point further: a send is tried again only on a 429 by its
   status, so no attempt that proves nothing is followed by another,
   and the `BrokerError` and the ERROR line of that point are gone.
   ADR-050 changed the last line, and with it an order's verdict:
   Kite's status message is no longer read, and the row's
   `status_message` holds only the error's type on a `REFUSED` row.

7. **The moved holding** (2026-12-29), built and switched off. The
   lookup is `reconcile.follow`, made in the comparison after the
   reads and before the quantities are compared. The quantities are
   compared as the moves would leave the positions, and the moves
   are applied to the run's positions once the comparison is made
   and written. It runs only when the
   constant `FOLLOWS_MOVED_HOLDINGS` in `reconcile.py` is true. The
   constant is false, so no run follows anything yet: the commit
   that makes `block_buys` the default after step 5 sets it. What
   the build settled:
   - **"The instrument list no longer names" a holding** when no NSE
     instrument has its trading symbol. Every NSE instrument that
     shares the base symbol counts towards "exactly one", and the
     one must be an equity instrument of the NSE segment in `EQ`,
     `BE` or `BZ`.
   - **A row without a share is no row.** The broker "holds that
     security" when its rows with the ISIN own at least one share,
     settled and T+1 together.
   - **A single holding is followed whatever the broker's
     quantity**, and the comparison then reports the difference.
     Only where the portfolio has more than one position of the base
     symbol must they be the broker's quantity together.
   - **Both reads decide.** A run whose holdings or whose funds
     could not be read follows nothing. The rows that were read are
     compared all the same.
   - **`run.json` has `moved` and `unresolved` where the lookup was
     made**, empty where it found nothing, and neither where it was
     not made. `moved` gives the symbols left, the symbol taken and
     the quantity carried; `unresolved` the holding and one of seven
     reasons: `holding_series`, `no_candidate`, `several_candidates`,
     `candidate_series`, `no_isin`, `no_row`, `not_adding_up`. The
     cause that holds back the buys is `unresolved`.
   - **The opening figure of step 3 is taken before the lookup**, as
     it is before the candles. A holding is in it under the symbol
     the portfolio file has: one whose old symbol the broker still
     quotes is counted, one already held under the new symbol is
     counted, and one with no quote is valued as point 7 values it.

   The reviewer's findings on that commit, corrected (2026-12-29):
   - **A failed funds read let a move through.** The first build
     followed whenever the holdings were read. The Decision says a
     run whose read failed follows nothing, and that is either read.
   - **A move outlived a comparison that failed.** The positions
     were changed before the quantities were compared, so an error
     after that left `run.json` saying `failed`, with no `moved`,
     and the run trading under the new symbol. The moves are now
     staged, compared, and applied last. The table is written after
     the entry and before the moves, once every part of the
     comparison is made: a second review found it written early,
     naming a move that a later failure then left unmade.

     Two limits are left, and the reviewer accepted them as those
     of diagnostics that are written as well as they can be
     (ADR-006). A write of the entry or of the table that fails
     inside the run directory is a WARNING there and stops nothing,
     so the move is made without it. And a run interrupted between
     the entry and the move leaves a `run.json` that names a move
     the run did not make.
   - **A sale booked today under the old symbol did not hold back a
     buy under the new one.** The day's record is kept by symbol
     (ADR-048), and the comparison alone knew the two were one
     stock. The portfolio now keeps the symbols a position was
     carried from, and the day's sides of a stock are read under its
     symbol and under those: the buy is passed over as
     `SKIP:sold_today`, and a second sale pays no second DP charge
     (ADR-040). The day's record is still read when a step first
     asks, and no row of the ledger is rewritten.

## Notes

What we do not know, and the owner's own account settles (steps 5 and
9 of the plan):

- **Which of Kite's quantities add up to the shares owned at the start
  of a run.** The documentation calls `quantity` "Realised Quantity(T+2)"
  and `t1_quantity` "Quantity on T+1 day after order execution". The
  sample response has six more, among them `used_quantity`,
  `opening_quantity` and `collateral_quantity`, and an `mtf` object with
  two of its own. Nothing read says where a sale made earlier the same
  day, or pledged shares, appear. A day's purchases are in positions
  until the next trading day: so Kite's documentation says, as the
  second review cites it and a search summarises it. Neither page was
  opened from here: Kite's site refuses the request.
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
  names the run that would settle the figure (step 9).
- **Smaller ones.** A replay is told apart from a plan (point 8); a
  quote of nought in a replay stands (point 7); `SKIP:reconcile` is
  the reason a held-back buy shows (point 5). Three statements of the
  draft were out of date and are corrected: that charges are booked at
  a flat rate, that a replay counts a name without a candle for
  nothing, and that no reader of NSE's corporate actions exists.

Revised again on 2026-12-29 after the second review, which found two
things in the first revision and corrected the plan in one place.

- **A trade booked today slipped through.** A name traded today was
  set aside, so an unpromoted purchase and a second run the same day
  met no check. A trade booked today now holds back the buys of a
  later run that day (point 5).
- **Adding two positions could count the same shares twice.** They are
  now added only when they add up to the broker's quantity (point 6).
- **Rule 9** is amended in the commit that first writes a figure of
  the broker's, not with the documents (point 4, step 3 of the plan).

It took the kill-switch run as drafted, and `live_balance` as the cash
figure for now, until a run on an account with something unsettled
(step 9 of the plan).

The first revision put six questions to the owner. On five the second
review made a recommendation. Each is now in the Decision, and is the
owner's to overrule when the ADR is accepted:

- the run follows a change of series itself, on the evidence of
  point 6;
- the cash tolerance is Rs 100, and a setting;
- rule 9 is amended narrowly, for the figures of point 4 alone;
- `block_buys` is the default, for a live run and for a plan;
- a snapshot nobody promoted gets a guard of its own in a separate
  ADR, not drafted yet. It would set the last booking run's
  `next_portfolio.csv` beside `current_portfolio.csv`, and so work in
  a shared account and in paper mode.

Revised a third time on 2026-12-29 after the third review. It agreed
with `block_buys` as the default, with adding positions only when they
add up, and with the status waiting for the run of step 9. It found
two things, each checked against the code.

- **A failed live run could still buy twice.** The rule of the second
  revision needs a trade to have been booked. A run that fails while
  it waits for an order's verdict books nothing: `_place` writes the
  row as `PLACED`, and the error leaves before `record_trade`. The
  review reproduced it with `FakeBroker`. An order without a final
  verdict now holds back the buys of a later run that day (point 5).
  Four things there are this revision's own. The row is written before
  the send, since a send that gets no answer leaves no row today. An
  order whose row cannot be written is not sent, since a failed write
  is swallowed today. `REFUSED` is a 4xx and nothing else. And an
  order holds back the buys unless its row is final with nothing
  filled, since a run can also die between a fill and its booking.
- **The holding's own series was not checked.** `base_symbol` makes
  `XYZ` of `XYZ-N1` and of `XYZ-RE`, so a bond or a rights entitlement
  in the file could have been followed into the share. Both ends of a
  move are now in `EQ`, `BE` or `BZ` (point 6).

It also asked for the moved holding to be built after the gate, since
adding positions rests on the broker's quantities being read rightly
(step 7 of the plan), and noted that adding was settled for two
positions only. It is now stated for any number.

Revised a fourth time on 2026-12-29 after the fourth review, which
found both safeguards of the third in place, recommended acceptance,
and asked for two things.

- **`orders.csv` is written atomically.** The review cut a rewrite
  short and was left with a table that still read and had lost its
  `SENDING` row, which would undo the rule about a later run. Each
  rewrite now goes to a new file that is renamed over the old one
  (point 5), and the case is among the tests of step 6.
- **A row that cannot be written stops a kill switch's sale too.** It
  followed from the third revision and was not said. It is now in
  point 5 and in the Consequences, and Option 7 is the other way.

The revision was then put to the reviewer, who agreed with it and
corrected it in one place. Its Option 7 said a sale nobody recorded
could not be made twice. It can, where shares remain, and the option
now says so. Reading the code for that showed what the Consequences
now state: the row does not stop a second sale either, since the
comparison holds back buys alone, and a size decrease is kept from
repeating by the rebalance's date, not by this ADR. Three smaller
points were taken as the reviewer put them: the rewrite at the end of
a run is atomic too; a row that cannot be updated keeps its last
status, `SENDING` or `PLACED`; and two rows with one ISIN are added
once and shown as `BSE|NSE`. Dropping a last price of zero touches
the last-price call alone (point 7).

Two lines of the plan were changed after that sign-off, and no rule.
`.env.example` is regenerated in the commits that add or change a
setting, steps 3 and 6, because a test holds it to the settings; the
plan had left it to the documents. And the replay's broker is named
among those that get the two reads (point 1, step 1).

The reviewer took the sale that can be sent twice as a stated limit
of this ADR, and asked for an ADR of its own before a live run is
ever retried unattended. It is not drafted yet. A guard for each name
would not do: the step that raises cash would sell the next holding
against the same shortfall. The whole step would have to wait where
an earlier sale may have filled and not been booked. Exits and the
kill switch stay as they are here.

One thing is this revision's own. The gate is to show whether rows
come back under BSE, and nothing written named a row's exchange.
`reconcile.csv` now has it for the ledger's holdings, and rule 9's
amendment names it (point 4).

Revised a fifth time on 2026-12-29, on the owner's word that day
that an accepted ADR is not changed, which is ADR-001's rule. The
fourth revision still planned its own amendment: the gate was to
amend it, and the last run could change the cash figure. Steps 5 and
9 now say what the build does on each outcome of the owner's two
runs, and neither outcome rewrites this ADR. The Implementation
Status says what is still written after acceptance. Two readings were
made exact so that the build does not have to choose: a plan compares
only where a live run with its settings would (point 3), and a
holding without a price is valued at its last close in the closing
equity too (point 7).

Revised a sixth time on 2026-12-29 after the reviewer read the whole
text for anything the build could force to change. It found five
things and added a sixth.

- **The gate could pass on nothing.** An empty portfolio makes "every
  holding matches" true, and a comparison that failed or was switched
  off shows nothing. Step 5 now names the run's four settings, asks
  for both reads and at least one holding, and has an outcome for a
  run that concludes nothing.
- **A difference in cash does not show the figure to be wrong.** Step
  9 now has an outcome for a day that cannot tell the four figures
  apart, and looks into the ledger before it gives up `live_balance`.
- **A replacement ADR supersedes this one.** The fifth revision would
  have marked this ADR Implemented beside it. ADR-001 says Superseded.
- **A bond in the file was given the share's ISIN.** `base_symbol`
  makes `XYZ` of `XYZ-N1`. Point 6 kept such a holding from being
  moved, and point 2 still compared it with the share's row. Only a
  holding in `EQ`, `BE` or `BZ` now takes the ISIN of its base symbol.
- **The order's row does not depend on `RECONCILE`.** A live run under
  `warn` or `off` has to leave it for a later run under the default
  (point 5).
- **A quiet day may not exercise the T+1 quantity.** `run.json` now
  counts the holdings that had shares in it, and step 5 records a
  gate that tested the settled quantity alone. The reviewer cites a
  thread on Kite's forum for the two quantities, which was not opened
  from here.

One change is this revision's own. The ISINs are saved in a file
beside the last-good copy, and the copy keeps its form. Tests and
scripts outside the package read the copy one symbol a line. The
reviewer agreed and asked that the file be used only with the copy's
date and symbols, and that both be written through a rename (step 2).

It then corrected two things in this revision. The outcomes of step 9
overlapped: all four figures are now set against the ledger with the
one tolerance, the three outcomes cannot hold together, and a run in
which Kite gave fewer than four figures concludes nothing. And rule
9's amendment did not name the count of holdings with shares in the
T+1 quantity, which `run.json` now carries (point 4).

Put to the owner, and answered on 2026-12-29:

1. **Is the Zerodha account the strategy's alone?** There is one
   account, and this ADR is to take it that the strategy's cash is
   kept in it as cash. So the default stands. If the account turns
   out to hold other shares, the run of step 5 shows their count, and
   such an account runs under `RECONCILE=warn`: every other holding
   would hold back the buys, and the cash comparison can only ever
   say "at least".

   The owner also wants idle cash held as units of a liquid ETF. That
   is left to an ADR of its own, not drafted yet. Until it is built,
   units bought by hand would be a holding the ledger does not have
   and a cash shortfall, and the default would hold back every buy.
