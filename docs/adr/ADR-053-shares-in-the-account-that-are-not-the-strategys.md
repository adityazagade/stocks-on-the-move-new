# ADR-053: Shares in the account that are not the strategy's

- **Status**: Implemented
- **Date**: 2026-12-30
- **Last Updated**: 2026-12-30
- **Author**: Aditya Zagade

## Context

The strategy may trade in an account that also holds shares it did not
buy. The comparison of ADR-042, carried forward by ADR-051, counts each of
them as "a holding at the broker that the ledger does not have", and under
`block_buys` that holds back every buy. ADR-042 says so in its Negative
section: such an account runs under `warn`. But `warn` lets every other
cause through as well: a wrong quantity, a cash shortfall, a failed read.

Two more things are open in such an account, under any setting:

- **Nothing stops a buy of a stock the account already holds.** The buy
  step asks the ledger alone what is held. The quantities then never
  agree again, and a sale takes the oldest shares first for tax,
  whoever bought them.
- **The program cannot say whose a holding is.** A share the ledger does
  not have may be the owner's. It may also be a purchase that was never
  booked, a snapshot that was not promoted, or the new company of a
  demerger, and these are what the comparison is there to find.

The owner wants no list kept by hand. Kite's order tag cannot do the job:
an order has a tag and a holding has none, the order book covers one day,
and the tags of Zerodha's Console are a separate set that the API does not
give (References).

## Decision

The program keeps a record of the holdings that are not the strategy's.
The owner confirms them with one command. A run never writes the record,
and what is neither in it nor in the ledger still holds back the buys.

### The record

1. **`outside_holdings.json`**, a sixth state file at the root of
   `RUNS_DIR`, with a setting `OUTSIDE_HOLDINGS_FILE` like the others. It
   has the account's client id at Zerodha and, for each holding, `isin`,
   `symbol` (as Kite gave it), `nse_symbol` (without the series; empty
   where there is none) and `confirmed`, the date. No quantity, price or
   value. It is written whole and renamed into place, readable by its
   owner alone (mode 0600). There is no other switch: an account that
   never had a record runs as before but for point 5.
2. **It belongs to one account.** The broker object gives the client id as
   Kite gave it for the session in use: from the answer to the login, or
   from the profile that is read already to see whether a cached session is
   alive. No call is added. Where that answer had none, or not the one the
   cached session was saved with, the account is not known.
3. **A record that is needed and cannot be relied on ends the run**, at
   step 2, before the cash flow is booked and before any order, as
   `failed:OutsideRecordError`:
   - a file that is there and cannot be read as such a record;
   - a record of another account, or an account that is not known;
   - no file where there should be one. The command leaves a mark in
     `strategy_state.json` before it writes the first record. Nothing
     takes it away: a record nobody needs any more is an empty one, not a
     missing one. Whatever writes the state file keeps the mark, and sets
     it where there is a record without one;
   - no file, and a state file that is there and cannot be read: it does
     not say that there never was a record.

   A kill switch ends the same way. There is no override: point 13 says
   how a lost record is made again, and what cannot wait is sold by hand
   in Kite.
4. **It applies to a run that could send orders and to a plan of one.** A
   paper run and a replay neither read it nor ask for it. A replay's
   setting points into its own directory all the same. A paper run does
   write the state file, so an unreadable one ends it too.

### What a run does with it

5. **The strategy opens no position in a stock the account already
   holds.** A buy of a name the ledger does not have is refused as
   `SKIP:outside_portfolio` when it is the same security as one in the
   record, or as one in any row of the broker's holdings, on whatever
   exchange and whatever the row's quantity. Same means the same ISIN, or
   the same NSE symbol without the series. The buy step goes on down the
   ranking. This needs no record: wherever the holdings were read it
   holds, under `warn` as under `block_buys`.
6. **What cannot be told apart is not bought.** Two ISINs tell two
   securities apart. So do two NSE symbols, but only against a row of
   today, for a symbol in the record may since have changed. A name that
   these do not tell from every row and every entry of the record, because
   NSE's list gives it no ISIN or a row has none, reads `SKIP:no_isin`.
   With a record and no answer to the holdings read, nothing new is
   bought: `SKIP:ownership_unresolved`.
7. **A holding of the ledger is sold or increased only when it is known
   not to be in the record.** This applies where the record has an entry.
   The holding's ISIN is the one NSE's list gives it and the one of the
   broker's NSE row with its symbol. If either is in the record, or its
   NSE symbol is, it is a **conflict**: `SKIP:ownership_conflict`. If
   there is neither, or there are both and they differ, it is
   `SKIP:ownership_unresolved`. The run sends no order for such a
   holding: no exit, no decrease, no sale for a withdrawal, no trim, no
   top-up, none in a kill switch. Every other holding is traded as usual.
   The quantities have no say in it: they can agree and the shares still
   be the owner's.
   - The question is asked with the symbol the order would go out under,
     so a holding that was followed to a new series is asked again.
   - It does not depend on the comparison having been made, nor on
     `RECONCILE`. Under `off` a run with a record makes the one read of
     the holdings for it, and compares and reports nothing.
   - A kill switch reads NSE's list, or its last-good copy, only when
     the broker's rows leave a holding without an ISIN.
8. **The comparison tells three kinds of holding apart.** One the ledger
   has is compared as before. One the ledger does not have and the record
   has, by ISIN, is counted as `outside` and is no cause. One that neither
   has is `broker_only`, as before, and holds back the buys; a row without
   an ISIN is always this kind. A holding in conflict or unresolved is
   found here, before the run trades, and is a cause of its own under
   `block_buys`, `ownership_conflict` or `ownership_unresolved`, whether
   or not anything would have been done with it. Its row in
   `reconcile.csv` reads `conflict`, or `unresolved`, and has no quantity
   of the broker's, for part of it may be the owner's.
9. **The refusals are made in one place**, where every order passes before
   its price is asked for, so a step added later has them too. A step's
   own reasons come before it, `SKIP:reconcile` among them. Steps 3.5 and
   8 have no table, so a refusal there is a WARNING that names the holding
   and the reason, and step 8 asks before it prices the sale. A kill
   switch that leaves holdings reports their value in its closing equity,
   where it reported the cash alone.

### The command

10. **`stocks-on-the-move-outside`** logs in as a run does, sends no order,
    writes no ledger and makes no run directory. It prints to the terminal
    the symbols it would add and those it would drop, and writes only
    when the owner types `yes`.
    - **To add**: each row with a quantity and an ISIN that neither the
      ledger nor the record has. While a holding of the ledger has no
      ISIN, or two (point 7), nothing is added: a row may be that holding
      under another name.
    - **To drop**: an entry whose ISIN is in no row of the broker's whole
      answer, before anything is taken away from it, and only when every
      row has an ISIN. `--remove SYMBOL` drops one that is still there. It
      must name exactly one entry, and the same use does not offer that
      stock again.
    - An entry that is the same security as a holding of the ledger, or
      cannot be told from one, is **never dropped**. The owner first
      settles the portfolio file.
11. **It writes nothing and says why** when any of these holds:
    - the holdings or NSE's list cannot be read, the account is not known,
      or the record is unreadable or of another account. It never writes
      over a record it could not read: that one is put back from a backup,
      or moved away, and then it is lost (point 13);
    - a trade was booked today, or an order of a live run today may have
      filled;
    - a portfolio file, the trades ledger, the state file or a live run's
      `orders.csv` cannot be read exactly: a column missing, a quantity
      that is no whole number, a symbol twice in a portfolio file. A blank
      filled quantity in `orders.csv` is no such fault. It is an order
      without a verdict (point 12);
    - there is no `current_portfolio.csv` though `next_portfolio.csv` has
      a holding or the trades ledger a trade. With neither, the strategy
      has not traded yet, and that is no reason to refuse.

    When the two portfolio files are there and differ, it shows the
    strategy's holdings in which they do and asks the owner to type
    `promoted`: that the last run's result was promoted and what differs
    since is a correction. A file's date is no evidence of it.
12. **It does not offer a stock the strategy's own records have a purchase
    of**: in the trades ledger, in `next_portfolio.csv`, or in a live run's
    `orders.csv` where the row does not say finally that nothing filled.
    It says which record, and that the shares may belong in the portfolio
    file. If they are the owner's all the same, `--mine SYMBOL` offers that
    one stock. For each order without a final verdict it then shows the
    run, the row, the date, the quantity and the order id, which an order
    whose send got no answer does not have, and asks what became of it:
    `nothing filled`, or `booked`, that it filled and its shares have been
    accounted for since. No other answer goes on. Kite's order book covers
    one day, so for an older order the owner looks in Console's tradebook
    or the contract note, and the command says so. What was deleted from
    `runs/` it cannot look at, and it says that too.
13. **A lost record is not a first one.** Where the mark is there and the
    record is not, a stock that was in both the record and the ledger
    would be taken for the strategy's, since the ledger has it. So the
    command first shows every holding of the ledger, where it has any, and
    asks the owner to type `strategy`: that all of these shares are the
    strategy's. If some are not, the owner settles the portfolio file
    first. A record put back from a backup needs none of this.
14. **The command and a run do not overlap.** A run that is not a plan holds
    a shared lock from step 2, before it looks for the record, to its end.
    The command takes the lock alone, reads every input again, writes the
    mark and the record, and lets go. If an input has changed since the
    preview, nothing is written. Either waits ten seconds at most and then
    gives up, saying so: a run without the lock ends as in point 3. The
    lock goes with the process that holds it. The preview and the owner's
    answers are outside it.

### Rules and earlier decisions

15. **CLAUDE.md** is amended in the commits that need it (ADR-014). Rules 4
    and 5: six state files. Rule 9 allows, besides what it allows now: the
    client id, the ISINs and the symbols in the record; the symbols on the
    command's screen; the counts of point 8 and of the record's entries no
    longer in the account; `SKIP:outside_portfolio` beside a candidate in
    the run's own files; and the name of a ledger holding in conflict. The
    quantities, prices and values of what is not the strategy's stay
    forbidden everywhere.
16. **This supersedes ADR-051.** Carried forward as they are written there
    are its points 1 and 3 and everything it carries from ADR-042, except:
    a holding of the record is no cause (point 8); a run may refuse a
    sale, in a kill switch too (points 3 and 7); under `warn` a stock the
    account holds is not bought (point 5); and `off` makes one read where
    there is a record (point 7). ADR-034's "a SELL is never refused" is
    about its price and stands. **ADR-051's check of the quantities, and
    the check of the cash it carries, are still owed, and are ADR-054's
    from here.** Nothing here says they passed.

## Consequences

### Positive

- An account shared with the owner's own shares can run under
  `block_buys`, with every other protection on.
- Where the holdings were read, or there is a record, a buy of the
  strategy's does not make the two hold the same stock, but for what the
  owner does on the day itself (below).
- A missed booking, a snapshot that was not promoted and a demerger still
  hold back the buys, because nothing is taken for the owner's until the
  owner says so.
- The program sends no order for a stock in the record.

### Negative

- **An account that has made no record is only partly protected.** Under
  `off`, or under `warn` when the holdings could not be read, a stock the
  account holds can still be bought, as before.
- A purchase the owner makes by hand holds back the strategy's buys until
  it is confirmed. A plan on the day before shows it in time.
- **A purchase or an order the owner makes today is not seen.** Holdings
  show it from the next trading day. On a run day the owner keeps away
  from the stocks the strategy might trade, open orders included.
- **One case is not covered**: the strategy sold a stock, the snapshot was
  not promoted, and the owner then bought the same stock by hand. The old
  portfolio file still claims the shares, the quantities may even agree,
  and nothing is in the record, so a run may sell them. A guard against an
  unpromoted snapshot is a decision of its own.
- A damaged or missing record stops an exit and a kill switch too, until
  the command has been run. If the record and the state file are both
  lost, nothing says that there was one.
- A state file that cannot be read now ends a run without a record, where
  it cost a WARNING and an early rebalance.
- With a record, a holding that neither NSE's list nor the broker's NSE
  rows identify is not sold. With the NIFTY 500 as the universe that can
  be one that left the index and that Kite reports under BSE. So can one
  whose ISIN has just changed, while the two give different ones. It is
  sold by hand.
- The cash is shared too, and is not separated here. The broker's cash
  must still cover the ledger's, or `cash_shortfall` holds back the buys.
- A split or a consolidation gives a share a new ISIN. The owner's then
  counts as unknown, and is confirmed again.
- `SKIP:outside_portfolio` tells a reader of the run's files that the
  account holds that stock.

### Neutral

- What is ranked and sized is the same. A holding in conflict still counts
  in the ledger's equity, as it did.
- Under `block_buys` an account with nothing of the owner's sees two
  changes. A row with no shares left in it, as after a sale of the day,
  now keeps that stock from being bought. And a name without an ISIN in
  NSE's list is not bought while the account has a row under BSE.
- A live or paper run leaves a lock file beside the record.

## Alternatives Considered

### Option 1: Status quo, `RECONCILE=warn`

- **Pros**: nothing to build.
- **Cons**: gives up every other protection for the sake of one count, and
  lets the strategy buy what the owner holds.

### Option 2: The strategy's records decide

A holding the strategy never ordered is the owner's.

- **Pros**: nothing to confirm.
- **Cons**: a demerger gives the strategy shares it never ordered, and a
  record that is missing is what the comparison is there to find. Absence
  of evidence would become evidence.

### Option 3: Zerodha's tags

- **Pros**: the owner may use them already.
- **Cons**: a holding carries no tag in the API. A tag on each order would
  help to tell the day's orders apart and is left to an ADR of its own.

### Option 4: A second demat account for the owner's shares

- **Pros**: separates them at the broker, first in first out for each, and
  may need no code.
- **Cons**: a yearly charge, a charge for each stock moved, a day's wait
  before a sale, and every later purchase has to be moved as well. It
  stays open to the owner and needs nothing from this ADR.

### Option 5: Take `broker_only` off the causes

- **Pros**: one line.
- **Cons**: a missed booking would no longer hold back a second purchase,
  in every account.

### Option 6: Read each day's orders and learn the owner's purchases

- **Pros**: nothing to confirm on most days.
- **Cons**: needs a job every trading day, and a day it misses leaves the
  same question. It can be added to this record later.

### Option 7: An emergency override for a missing record

- **Pros**: a kill switch always sells.
- **Cons**: the one moment it is used is the one at which nothing says
  which shares are the owner's.

## Implementation Plan

1. **The record**, one commit: the module that reads and writes it, the
   setting, a replay's own path, the client id on the `Broker` protocol,
   the mark, the lock a run holds, point 3, and CLAUDE.md rules 4 and 5.
   Nothing writes the file yet. `strategy_state.json` is written whole and
   renamed from here on.
2. **The run**, one commit: points 5 to 9 and CLAUDE.md rule 9.
3. **The command**, one commit, last of the code, so that no record can be
   made before a run respects it.
4. **The documents**, one commit: `ONBOARDING.md` and `README.md`.
5. **Validation before Implemented.** The suite on both Python versions,
   `ty` and the hooks. The golden files unmoved. A ten-year replay on
   NSE's files and one year on Kite's candles, before and after: every
   file the same to the byte but for the new setting in `params.json`.
   Small wrong changes to the new code, each of which a test must notice.
   Among the tests:
   - whole runs against the fake broker for each kind of holding, each
     kind of sale, a plan, a kill switch and each setting of `RECONCILE`;
   - a recorded stock that changed its symbol, that the ledger has under
     the new one, and that Kite reports under BSE; a moved holding; a
     comparison that fails; a holdings read that fails;
   - each state of point 11, the first use among them, and a lost record
     with a stock in the ledger that is the owner's;
   - a record replaced by a write that is cut short; two uses of the
     command at once; the command beside a run, each first; an input that
     changes during the preview; a rebalance that writes the state file.

   By hand afterwards, and no condition of the status: the owner's first
   use of the command, and a plan after it.

## References

- [ADR-051](ADR-051-block-buys-and-the-moved-holding-go-live-before-the-quantity-check.md),
  [ADR-042](ADR-042-compare-the-ledger-with-the-broker-before-deciding.md):
  the comparison and its causes;
  [ADR-054](ADR-054-the-checks-of-the-quantities-and-the-cash-still-owed.md):
  the checks that are owed
- [ADR-029](ADR-029-keep-the-account-state-in-runs-outside-git.md): the state
  files; [ADR-034](ADR-034-tradability-at-entry.md) and
  [ADR-046](ADR-046-no-entry-below-the-trailing-stop.md): refusals made
  where an order is about to go
- Kite Connect: [orders and their tags](https://kite.trade/docs/connect/v3/orders/),
  [holdings](https://kite.trade/docs/connect/v3/portfolio/)
- Zerodha on [a second demat account](https://support.zerodha.com/category/your-zerodha-account/your-profile/general-profile-questions/articles/secondary-demat-faqs)

## Implementation Status

Accepted on 2026-12-30. The owner asked for a solution agreed with the
reviewer, had asked for no list to be kept by hand, and left the
acceptance to the reviewer. The reviewer read three drafts and had these
changed before the last:

- a record belongs to an account, and a lost one is not a first one;
- a sale needs proof that a holding is not the owner's, where the first
  draft needed proof that it is;
- the command and a run hold one lock;
- an order without a verdict is settled one by one;
- ADR-051 is superseded, and the checks it owed are ADR-054's.

Its word on the last: "I accept ADR-053 as it stands, including the
ownership safeguards, recovery procedure and shared locking." ADR-051 is
marked Superseded by this ADR from the same commit.

**Implemented on 2026-12-30.** Built in the steps of the plan, each
reviewed before the next. The reviewer approved the record on the third
reading, the run on the second, the command on the fifth, and the documents
on the third but for one sentence, which reads as it asked. What the review
changed:

- **The record.** A rebalance cannot lose the mark. It is not made where its
  date could not be saved, or it would be made again.
- **The run.** What speaks against one holding speaks against every holding
  of the same security, whatever its series. A run asks NSE's list once, and
  its refusals and its comparison go by the same answer. A run that could
  send orders and has not looked whose the holdings are sends none.
- **The command.** It asks what a run asks, and further: a symbol under BSE
  counts as evidence too, and only ever adds doubt. It needs a real terminal
  at both ends. A change to any cell of the files it read stops the write.
- **The documents.** Only the strategy's own holdings and cash belong in its
  files, where they had said to copy the account's.

**The validation of step 5**, on the finished code:

- The suite of 2,483 tests passes on Python 3.13 and 3.12, with
  `uv run ty check` and the hooks. No golden file moved.
- Of 112 small wrong changes to the new code, each made alone in a copy, a
  test notices every one. Eight had no test at first and got one. Two pieces
  of the code whose change made no difference are gone.
- A replay before and after is the same to the byte in every file, and in
  every row of the four tables kept by date, but for the paths in
  `params.json` and the new setting there. Before is the code of ADR-046,
  `a3ef586`, in both. After is the finished code, `dadbe9f`, on Kite's
  candles. On NSE's files it is the code of step 3, `7653b60`, with three
  comments of step 4 already in: since then a replay's path has changed in
  the words of messages, help and comments alone.

| Pair | Run dates | Trades | Ranked rows |
|---|---|---|---|
| NSE's files, 2016-01-06 to 2026-12-23 | 573 | 5,551 | 284,302 |
| Kite's candles, 2025-12-24 to 2026-12-23 | 53 | 220 | 26,459 |

A replay reads no account, so this shows that the strategy decides as it
did, and nothing of the record. That is what the whole runs against the fake
broker are for.

The reviewer then read the whole against the sixteen points and agreed to
this status, on the condition that the ten-year pair ended the same, as it
did.

**Still by hand, and no condition of the status:** the owner's first use of
the command, and a plan after it. The checks of the quantities and of the
cash are ADR-054's, which stays Accepted.
