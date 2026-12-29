# ADR-049: A send is tried again only on a 429 by its status

- **Status**: Implemented
- **Date**: 2026-12-29
- **Last Updated**: 2026-12-29
- **Author**: Aditya Zagade

## Context

`KiteBroker.call` tries a request again when Kite answers it with a rate
limit, with a backoff, up to `KITE_MAX_RETRIES` attempts. ADR-036 decided
what a rate limit is (Decision 3): any `KiteException` whose `code` is
429, "as is what matches today". What matched before it was a
`NetworkException` whose message contains "too many requests" or "429".
ADR-036 called that match a guess: no run has ever logged a rate limit,
and Kite's documentation promises the status and names no exception.

The retry is the same for every call, `place_order` and `cancel_order`
among them. For a lost connection ADR-036 made those two an exception
(Decision 4): "A connection lost after the request left may have reached
the broker, and a second `place_order` would be a second order."

The same holds for the guess. Kite's client takes the exception's class
from the `error_type` in the answer and puts the HTTP status on `code`.
Its own description of a `NetworkException` is "a network issue between
Kite and the backend Order Management System", with 503 as the default
status. An answer of that kind does not say the order was not taken. If
its message happens to hold "429", the send is made again today.

The reviewer of ADR-042 reproduced it on 2026-12-29: a `place_order`
answered with a `NetworkException` of status 503 whose message held
"429", and then with a 403. Two sends went out. Under ADR-042's first
build the row then read `REFUSED`, and a later run that day bought
again. ADR-042's correction keeps that row `SENDING` and ends the run
with a `BrokerError`. It could not stop the second send, which is this
rule's, and where the second send goes through, an ERROR line is all
that tells of the first: ADR-042 gives every order a row, and an order
the first attempt left at the broker would have none.

A 429 by its status is different. Kite answers a request over a limit
with HTTP 429, so the request was turned away and no order was taken.
ADR-042 reads every 4xx on a send that way already.

## Decision

1. **A call that is no read is tried again only when the error's `code`
   is 429.** For `place_order` and `cancel_order`, a rate limit told by
   its message alone is no rate limit: the error leaves as it came,
   after one attempt.
2. **Reads are unchanged.** Both tests of ADR-036's Decision 3, the
   backoff and `KITE_MAX_RETRIES` stay as they are for every call that
   changes nothing at Kite.
3. **What ADR-042's correction added for the doubt is taken out.** After
   point 1 no attempt that proves nothing is followed by another, so
   the note of it in `call`, the `BrokerError` it raised and its ERROR
   line can never be reached. `refused` is unchanged: a send answered
   with a 429 through every attempt still ends as a `BrokerError`, and
   its row stays `SENDING`.

**This replaces Decision 3 of ADR-036 for `place_order` and
`cancel_order`**, the two calls that are no reads. **Everything else
ADR-036 decided is carried forward as it is written there**: the pacing
of each kind of call and its settings, Decision 3 for every read, the
backoff and `KITE_MAX_RETRIES`, the retry of a read that lost its
connection, the rule that a send is never tried again on one, and the
counts in `run.json`.

On acceptance ADR-036 is marked Superseded by this ADR, in its status
line and in the index, as ADR-001 asks where an accepted decision
changes. Its text is left as written, and it is where the decisions
carried forward are read.

## Consequences

### Positive

- No second order goes out on a guess. An unanswered send is one
  attempt, and its one row, `SENDING`, is all there is to look into.
- ADR-042's rule that every live order leaves a row holds without an
  exception for a retried send.
- One rule for a call that changes something at Kite, whatever went
  wrong: it is tried again only on proof that it was not taken.

### Negative

- If Kite does report a rate limit on a send the assumed way, with the
  words and without the status, the send is no longer tried again. The
  run ends `failed:NetworkException` with the row `SENDING`, and under
  `RECONCILE=block_buys` a later run that day does not buy. The owner
  looks at the order book. Orders go out one at a time against a limit
  of ten a second, and no run has logged a rate limit of any kind.
- The same for `cancel_order`, and there **the order's state is not
  known**: the cancel may have taken effect, the order may have filled,
  in whole or in part, or it may still be open. Nothing catches an
  error around the cancel, so the run ends there. The row stays
  `PLACED` with its order id, and a part that had filled is not booked.
  Kite's order book is where the owner looks. A later run that day
  finds the row, and under `RECONCILE=block_buys` does not buy. One
  rule for both calls is kept for what it costs: `read` goes on meaning
  one thing.

### Neutral

- A plan and a paper run send nothing through this path.
- No setting, no file and no golden row changes.

## Alternatives Considered

### Option 1: The status quo, with ADR-042's correction

The send is tried again on the message match; the row is kept `SENDING`
and the run ends where a later attempt fails.

**Pros:**

- Nothing to change.

**Cons:**

- The second send still goes. Where it goes through, the account may
  hold two orders and the run has a row for one.

### Option 2: Never try a send again, a 429 by its status included

**Pros:**

- Rests on no reading of what a 429 means.

**Cons:**

- A 429 is the one answer that says the request was turned away. A run
  that could have gone on would end with its exits unsent.

### Option 3: The rule for `place_order` only, and `cancel_order` as today

**Pros:**

- A cancel that met the assumed kind of rate limit would still be tried
  again.

**Cons:**

- Two meanings for a call that is no read, one of them resting on the
  guess this ADR sets aside. What Kite answers a second cancel of an
  order the first one cancelled has not been read anywhere.

## Implementation Plan

1. `KiteBroker.call`: for a call that is no read, an error is a rate
   limit only when its `code` is 429; the doubt of ADR-042's correction
   removed. Tests against a fake client, never Kite: a send answered
   with a 503 that holds the words is made once and its error leaves as
   it came; a send answered with a 429 by its status is tried again; a
   read answered with the words is tried again as before; the same two
   for a cancel; `refused` reads each error as it did.
2. `ONBOARDING.md` where it describes the retry.

## References

- ADR-036: the pacing, and what a rate limit is. Superseded by this
  ADR on acceptance; ADR-001, the lifecycle.
- ADR-042: the order's row, `REFUSED`, and the correction this follows.
- `src/stocks_on_the_move/broker.py`: `KiteBroker.call`,
  `_is_rate_limit`, `refused`.

## Implementation Status

Accepted on 2026-12-29. The reviewer recommended accepting it once two
wordings were fixed: what it replaces in ADR-036, and what a cancel
that is not tried again leaves. The commit before the acceptance made
both. The owner did not accept it in so many words: on the same day
they had left the acceptance of an ADR to the reviewer, as ADR-042
records. The status rests on that and is the owner's to undo.

ADR-036 is marked Superseded by this ADR from the same commit. The
reviewer read both wordings and the two status changes afterwards and
approved them as they stand.

Built on 2026-12-29, in one commit.

- `_is_rate_limit` is asked with the call's `read`. For a call that is
  no read only a `code` of 429 is a rate limit; for a read both tests
  of ADR-036 stand.
- The doubt that ADR-042's correction kept in `KiteBroker.call`, the
  `BrokerError` it raised and its ERROR line are gone. `refused` reads
  every error as it did.
- Tests against a fake client, for `place_order` and `cancel_order`
  each: an answer with the words under a 503, with "429" in its text,
  and with no status given, is made once and leaves as it came; a 429
  by its status is tried again; a 429 and then the words is not made a
  third time; a 429 through every attempt is a `BrokerError` and no
  refusal. A read answered with the words is tried again as before.
  Eight wrong versions of the rule each fail a test.
- `ONBOARDING.md`, section 4, says when a send is tried again.

What Kite sends for a rate limit on a send has still not been seen in
a run. If it is the words without the status, the run ends as the
Consequences say, and that run's log is the evidence to decide on.
