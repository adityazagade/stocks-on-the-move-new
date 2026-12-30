# ADR-051: block_buys and the moved holding go live before the quantity check

- **Status**: Superseded by [ADR-053](ADR-053-shares-in-the-account-that-are-not-the-strategys.md)
- **Date**: 2026-12-29
- **Last Updated**: 2026-12-30
- **Author**: Aditya Zagade

## Context

ADR-042 sets the ledger against the broker before a run decides. Two of
its decisions act on what the comparison finds: `block_buys` as the
default of `RECONCILE` (Decision 5), and the lookup that carries a
holding the exchange moved under its new symbol (Decision 6).

Both rest on one reading of Kite's fields: that a holding's settled
quantity and its T+1 quantity together are the shares owned (Decision
3). ADR-042 calls it a reading and has it tested first: "The owner's
run of plan step 5 tests it before anything is held back on it." Its
plan builds the default "only if step 5 bears the quantities out", the
lookup "only with step 6", and says of a run that is inconclusive that
"nothing more is built until a run that is conclusive".

That run is the owner's plan on a quiet day, read against Kite's
holdings page. It is conclusive only where both reads succeeded and
the ledger has at least one holding. So it cannot be made on any day
one likes: it waits for a day on which the strategy holds something
and has booked no trade.

By 2026-12-29 everything else was built. Steps 6 to 8 were built ahead
of the gate, with `warn` still the default and the lookup switched
off, and the commit that sets both was prepared on a branch and
reviewed, waiting for the run.

The owner decided that day not to wait: "Let's not wait for quiet day
plan. Let's just go ahead with changes in adr-042-activation".

The gate is part of ADR-042's Decision, so setting it aside changes an
accepted decision, and that takes a new ADR (ADR-001). The reviewer
read it so too. ADR-005's status records plan steps that the owner
waived, but those were steps of its plan and no words of its Decision.

## Decision

1. **`RECONCILE` defaults to `block_buys` and `FOLLOWS_MOVED_HOLDINGS`
   is true**, from the commit that implements this ADR, without the run
   of ADR-042's plan step 5 having been made.
2. **The check of the quantities is still owed, and the first run that
   can make it makes it.** That is a live run, or a plan of one, in
   which both reads succeeded and the ledger has at least one
   holding. The owner reads its `reconcile.csv` against Kite's
   holdings page. ADR-042's three outcomes stand, and every run falls
   under exactly one:
   - **Not borne out**: a holding that was compared, and that Kite's
     page shows in the ledger's quantity, reads `fewer` or `more`. A
     holding that reads `absent` does not show it: its row was not
     found, which says nothing of how the quantities add up. The
     default then goes back to `warn` and the switch to false, in one
     commit that names this ADR, and a new ADR decides the quantities
     and what is held back on them, as ADR-042 said. Until that
     commit is made the owner runs under `RECONCILE=off`.
   - **Borne out**: the reading is not shown wrong as above, and
     every holding of the ledger was compared and reads `match`, once
     the owner has set right what truly differed. Every holding: one
     that agrees does not speak for the rest. If no holding had shares
     in the T+1 quantity, the run has tested the settled quantity
     alone, the record says so, and the T+1 part stays owed until a
     run has such a holding.
   - **Inconclusive**: everything else. A read failed, the comparison
     was not made, the ledger has no holding, or a holding reads
     `traded_today` and so was not compared, though every other reads
     `match`. Nothing is concluded. The default and the switch stay as
     point 1 sets them, and the check stays owed.

   What the run shows is recorded in this ADR's Implementation Status,
   and nothing else in it is rewritten for it.
3. **`RECONCILE=off` is the setting under which nothing is compared
   and nothing is followed.** It makes neither read. It does not give
   back the run of before ADR-042 in everything: an order still
   leaves its row before it is sent, and a holding without a price is
   still valued at its last close. `warn` holds back no trade and
   still follows a moved holding, so it is no longer a run that
   changes no trade.

**This replaces two things in ADR-042**: the sentence of its Decision
3 that has the run of plan step 5 come "before anything is held back
on it", and the conditions in steps 5 to 7 of its Implementation Plan
that have the default and the lookup wait for that run. **Everything
else ADR-042 decided is carried forward as it is written there**: the
two reads, how a holding's row is found, the causes, the row an order
leaves before it is sent, the conditions of the lookup, the holding
without a price, the replay, and the run of its plan step 9. ADR-042
is marked Superseded by this ADR and is otherwise left as written
(ADR-001).

This ADR stays Accepted, and is not marked Implemented, until the
check of point 2 is borne out, for the T+1 quantity as for the
settled one, and ADR-042's plan step 9 is borne out too. A run of
either that is inconclusive leaves it Accepted.

## Consequences

### Positive

- A difference between the ledger and the broker holds back the buys
  from the first live run, and not from some later day on which the
  gate could be run.
- A holding the exchange moved to another series can be exited from
  the first run that compares.
- The check costs no run of its own: the first run with a holding
  makes it.

### Negative

- Until the check is borne out, a `quantity_differs` may be the
  reading's fault and not the ledger's. The run then buys nothing
  though the ledger is right. The log names the cause, and the owner
  looks at Kite's holdings page.
- A reading that is wrong the other way calls a holding `match` when
  it is not, and the run goes on as it would have under `warn`.
- A moved holding is followed before the reading is tested, under
  `warn` as under `block_buys`. A single holding is followed whatever
  the broker's quantity (ADR-042's status), and its exit is sent for
  the ledger's quantity. The reviewer ran a ledger holding of 10
  against a row of 7 at the broker: both settings sent a sale of 10
  under the new symbol, and `block_buys` held back the buys. What Kite
  does with a sale of more shares than the account holds has not been
  seen in a run.
- `warn` no longer leaves every trade as it was. Only `off` follows
  nothing, and it gives up the comparison with it. Neither gives back
  the run of before ADR-042 in everything (point 3).
- ADR-042 reads Superseded in the index though nearly all of it
  stands.

### Neutral

- A `RECONCILE` line in `.env` or in the shell stands over the default.
- A plan of a live run shows what the run would hold back and follow,
  and sends nothing. A plan made earlier in the day does not count
  against the live run: it could send no order and books no trade.

## Alternatives Considered

### Option 1: Wait for the gate, as ADR-042 is written

The default and the lookup stay off until a quiet day on which the
ledger has a holding.

- **Pros**: nothing acts on a reading that no run has tested.
- **Cons**: until that day every run buys on the ledger alone, which is
  what ADR-042 set out to end; and the day cannot be chosen, since it
  needs the strategy to hold something first.
- **Why not chosen**: the owner decided not to wait.

### Option 2: `block_buys` now, and the lookup after the check

- **Pros**: a wrong reading can then only hold back a buy. It cannot
  move a symbol in the portfolio or send a sale under a new one.
- **Cons**: a holding the exchange moves in the meantime stays
  unsellable, as it was before ADR-042.
- **Why not chosen**: the owner's instruction names the whole commit,
  the default and the lookup together. ADR-042 built the lookup "only
  with step 6" for the same reason: both rest on the same quantities.

### Option 3: Record the waiver in ADR-042's status alone

As ADR-005's status records plan steps the owner waived.

- **Pros**: no new ADR, and ADR-042 keeps its status.
- **Cons**: the gate is in the words of ADR-042's Decision. A status
  entry would leave an Accepted decision saying one thing and the code
  doing another.
- **Why not chosen**: ADR-001. The reviewer asked for this ADR.

## Implementation Plan

1. **The default and the switch**, one commit: `RECONCILE` defaults to
   `block_buys`, `FOLLOWS_MOVED_HOLDINGS` is true, `.env.example` is
   regenerated, and the setting's description and `ONBOARDING.md` say
   what `warn` does now, name a holding that could not be followed
   among the causes, and say that the quantities are not yet checked.
   A test of a live run names the mode it runs under. It is the commit
   that was prepared for ADR-042's steps 6 and 7 and reviewed, with
   every sentence that said the gate had passed rewritten.
2. **The check of point 2**, by the first run that can make it. Its
   outcome is recorded under Implementation Status. Not borne out, it
   is followed by the commit that point 2 names.
3. **ADR-042's plan step 9**, as it is written there, until it is
   borne out.

## References

- [ADR-042](ADR-042-compare-the-ledger-with-the-broker-before-deciding.md):
  the comparison, its gate and everything this ADR carries forward.
- [ADR-001](ADR-001-record-architecture-decisions.md): a change to an
  accepted decision is a new ADR.
- [ADR-005](ADR-005-kite-session-cache-and-local-redirect-capture.md):
  plan steps waived by the owner and recorded in its status.

## Implementation Status

Accepted on 2026-12-29. Point 1 is the owner's own instruction,
quoted in the Context. The rest restates ADR-042: the outcomes of the
check, and what is carried forward. The reviewer asked for this ADR,
had three things corrected while it was Proposed (the outcomes did not
cover every run; what keeps it from Implemented; what `off` gives
back), and then recommended accepting it as it stands. The owner did
not accept this text in so many words: they had left the acceptance
of an ADR to the reviewer that day, as ADR-042 records. The status
rests on that and is the owner's to undo.

ADR-042 is marked Superseded by this ADR from the same commit.

Plan step 1 was built on 2026-12-29, in one commit.

- `RECONCILE` defaults to `block_buys`, and `.env.example` is
  regenerated. `FOLLOWS_MOVED_HOLDINGS` in `reconcile.py` is true.
- The setting's description says that `warn` holds back no trade and
  that a moved holding is followed under `warn` and `block_buys`
  alike. The module's own summary says the same and names a holding
  that could not be followed among the causes. `ONBOARDING.md`
  (sections 4 and 5) says both, and that the quantities are unchecked
  until a run has compared every holding and found each to agree.
- A test of a live run names the mode it runs under: the tests of
  what the comparison reports name `warn`, and the two live-run tests
  that are not about it name theirs. The entry of a run that agrees
  has the two keys of the lookup.
- The reviewer approved the change as code before this ADR was
  written, and its texts after.

The check of point 2 has not been made. No run has compared a holding
with the account yet, so neither the settled nor the T+1 quantity is
borne out, and ADR-042's plan step 9 is open too.
