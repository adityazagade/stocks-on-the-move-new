# ADR-054: The checks of the quantities and the cash still owed

- **Status**: Accepted
- **Date**: 2026-12-30
- **Last Updated**: 2026-12-30
- **Author**: Aditya Zagade

## Context

ADR-053 supersedes ADR-051. ADR-051 was Accepted and not Implemented,
because two checks on the owner's account were still to be made: that
Kite's settled and T+1 quantities together are the shares owned, and that
`live_balance` is the ledger's cash on a day with something unsettled.
ADR-051's status records that neither has been made.

They decide whether the ledger agrees with the broker, and they have
nothing to do with whose a share is. Carried inside ADR-053 they would
keep it from Implemented for a reason that is not its own. Left in an ADR
that reads Superseded they would be forgotten.

## Decision

Both checks are carried here as they were written, with their outcomes.
ADR-053 changes neither how a quantity is read nor how it is compared.

1. **The quantities.** The first run that can make the check makes it: a
   live run, or a plan of one, in which both reads succeeded and the
   ledger has at least one holding. The owner reads its `reconcile.csv`
   against Kite's holdings page. A holding that ADR-053 calls a conflict
   or unresolved is not compared, and counts as one that was not. Every
   run falls under exactly one of these:
   - **Not borne out**: a holding that was compared, and that Kite's page
     shows in the ledger's quantity, reads `fewer` or `more`. One that
     reads `absent` does not show it. `RECONCILE` then goes back to `warn`
     by default and `FOLLOWS_MOVED_HOLDINGS` to false, in one commit that
     names this ADR, and a new ADR decides the quantities (point 3).
     Until that commit the owner runs under `RECONCILE=off`.
   - **Borne out**: the reading is not shown wrong as above, and every
     holding of the ledger was compared and reads `match`, once the owner
     has set right what truly differed. If no holding had shares in the
     T+1 quantity, the settled quantity alone is tested, and the T+1 part
     stays owed.
   - **Inconclusive**: everything else. Nothing is concluded and the check
     stays owed.
2. **The cash.** On a day with something unsettled, the day after a sale or
   a second run on a trading day, each of the four funds figures is set
   against the ledger's cash with the one tolerance, and Kite has to have
   given all four. In an account that is shared, the owner first accounts
   for the cash that is not the strategy's, on that day and before: a
   figure that agrees by chance shows nothing.
   - **Borne out**: `live_balance` agrees and at least one of the others
     does not.
   - **Not borne out**: `live_balance` does not agree and another figure
     does, once the ledger has been looked into against the contract notes
     and the funds statement. A new ADR names the figure (point 3). Until
     it is built the cash cause can hold back a day's buys wrongly. A plan
     shows it before the live run, and `RECONCILE=warn` lets a run through.
   - **Inconclusive**: a figure is missing, the comparison was not made,
     all four agree, or none does. Where none agrees the ledger is looked
     into first, against the contract notes and the funds statement: a
     difference in the ledger does not show the figure to be the wrong
     one. The run is then made again on another such day.
3. **An ADR that follows from a check not borne out supersedes this one**,
   and carries forward in its own text whichever check is still owed, the
   new reading's own check included. ADR-053 is superseded only if what
   it decides about whose a share is changes as well.
4. **This ADR stays Accepted until both are borne out**, the T+1 quantity
   included, and is then marked Implemented. What each run shows is
   recorded under Implementation Status and nothing else is rewritten.

## Consequences

### Positive

- The checks have one place, and the index shows that they are open.

### Negative

- One more ADR that builds nothing.

### Neutral

- No code changes with it but the ADR numbers in comments and documents.

## Alternatives Considered

### Option 1: Status quo, leave them in ADR-051

- **Pros**: nothing to write.
- **Cons**: ADR-053 changes decisions that ADR-051 carries, and ADR-001
  then has the old ADR read Superseded. An open check does not belong in
  one.

### Option 2: Carry them inside ADR-053

- **Pros**: one ADR.
- **Cons**: it would stay Accepted, long after it is built, for a check
  that is not of its subject.

## Implementation Plan

1. The comments in the code and `ONBOARDING.md` that name ADR-051 for a
   check name this ADR, with the documents of ADR-053.
2. The two checks, by the owner's runs.

## References

- [ADR-051](ADR-051-block-buys-and-the-moved-holding-go-live-before-the-quantity-check.md)
  point 2,
  [ADR-042](ADR-042-compare-the-ledger-with-the-broker-before-deciding.md)
  plan steps 5 and 9,
  [ADR-053](ADR-053-shares-in-the-account-that-are-not-the-strategys.md)

## Implementation Status

Accepted on 2026-12-30 on the reviewer's word, as ADR-053 records: "I
accept ADR-054 as it stands, with both outstanding validation checks and
their failure outcomes preserved."

Neither check has been made.
