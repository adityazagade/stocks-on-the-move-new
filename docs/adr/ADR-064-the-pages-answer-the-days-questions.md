# ADR-064: The pages answer the day's questions

- **Status**: Proposed
- **Date**: 2027-01-01
- **Last Updated**: 2027-01-01
- **Author**: Aditya Zagade

## Context

ADR-062 gave the console one set of parts. Its pages were then reviewed as
pages, by walking through the owner's Wednesday: a plan about 08:40, the live
run at 09:20, and the promote before the next week. They are legible, and they
leave the questions of those minutes to the owner:

- **A plan that says "completed" in green can have found something.** The plan
  of 2026-12-31 recorded that its requests left from an address that Kite does
  not have, and that a shortfall held back every buy. Both are in `run.json`.
  Neither is on Today or on the plan's page.
- **A run's page does not say what it would sell and buy**, or what became of
  its orders. That is in one of thirteen tabs.
- **The three steps read as one sequence**, where the newest booking run can be
  older than the newest plan.
- **A run that is going is a box of text.** The login link in it comes too
  late: `kite_auth.py` prints it without flushing, and into the console's pipe
  it arrives when the wait for the login is over. With `KITE_OPEN_BROWSER=0`
  there is then no way to log in. This was reproduced.
- **Enter in the `LIVE` field starts a plan**: Plan is the first button of the
  one form. This was reproduced as well.
- **A page that asks again every two or three seconds replaces what is being
  read**: the output jumps to its end, the focus can be lost, and a run's steps
  go on while the figures below them stay.
- **Promote** hides the filled quantity past the edge of the table, and says
  that the broker confirmed a portfolio that can come from a paper run.
- **A deposit that is recorded gives no sign of it**, and the cash above is the
  last run's, so the same deposit is easily recorded twice. `1,5` is taken as
  15.

ADR-062 covers order, words and what stands on a page. It does not cover a
change in `kite_auth.py`, a stricter amount, a picked set of columns, what
Enter does, or how a page that is going refreshes.

## Decision

**What a run found stands before what it decided.** A reader in the console
makes *findings* of what the run wrote: `run.json` and `orders.csv`. They are
shown on the run's page above its steps, and for the newest plan on Today.

- Findings are: an address that did not match or could not be looked up; buys
  and top-ups held back, with the causes in words; a comparison with the broker
  that failed or found a difference; a holding whose exit is by hand or that
  had no price; a fund that gets no order; a run that failed, was aborted or
  went silent; and orders that were refused, rejected, filled in part, or have
  no final verdict.
- **What was not looked at is said, never passed over.** Beside the findings
  stand the two checks, the address and the comparison with the broker, each
  with what the run recorded: matched, off, failed, or "not on record".
- A finding is that run's, at its time, and says so. Nothing is asked of the
  broker. A finding names symbols of the strategy, causes and verdicts. It
  carries no address, no balance and no amount.
- An order has no final verdict where its status is none that ends an order, or
  its filled quantity is none it can have. That is the run's own definition,
  written again in the console, which imports nothing of the strategy
  (ADR-031), and a test holds the two equal. So with the causes' names. The
  console says to look in Kite, and not whether the order filled.

**What a run would do, or what became of it, stands on its first page.** A plan
shows the proposed sells and the proposed buys, a booking run its orders, those
that need a look first. These are rows of `orders.csv`, with a picked set of
its columns under their names. A sell has its `reasons` from `exits.csv`. Every
column and the file's order stay on the orders tab. An empty file, a missing
one and a run that stopped are told apart.

**Today.**

- The steps are the *latest plan*, the *latest booking run* and the promote.
  A booking run that is older than the plan says so.
- The newest plan's findings and orders stand on the page.
- Plan and booking are two forms. In the booking's, what to look at, what the
  press will do and the field for `LIVE` come before the button. Enter in that
  field starts nothing. On a day that is not the trading weekday the button is
  off and says why. The server's checks stay as they are.
- While `.env` is not the one that was read, what would be refused is off.
- While a run goes, it is what the page opens with: its steps, the last line it
  wrote, and the login as a button when it is asked for. The output is below.
  The login's address is still on the page once, as a link, and never as text.
- A run that ended is reported by what it did. An exit without a run says so.

**A page that refreshes leaves the reader in place.** The focus, how far a box
is scrolled, what is unfolded and what is typed above a table hold over a
refresh. An output follows its end only for someone who is at its end, with a
button to go there. On a run that is going the summary refreshes as a whole,
and a table says when it was read and offers to read it again.

**Promote** says which run the next portfolio comes from and in which mode.
One from a paper run is said to be simulated, and louder while the console is
live. Orders open with `symbol`, `side`, `requested_qty`, `filled_qty`,
`status` and `average_price`; the other columns follow. Whether the copy is
offered, and why not, stands above the comparison, the button below it. The
page claims nothing about the broker.

**A cashflow gets a receipt.** After it is recorded the page opens at the cash
ledger and shows the row as the file has it. A refused one comes back as it was
typed. An amount is digits with at most two decimals, with or without commas in
the Indian or the western grouping, and anything else is refused. The form
carries how many rows the ledger had when it was drawn; a ledger that has
another number by then is shown first and nothing is written.

**Outside the console, one change**: the login's lines are flushed when they
are printed. What they say does not change.

## Consequences

### Positive

- What would stop a live run is seen at 08:45, on the first page.
- The login works from the console with the browser opening off.
- A double press, or a Back and another press, records one deposit.

### Negative

- The console knows the words of `run.json` and the causes of `reconcile.py`.
  A cause it does not know is shown as it is written.
- A run of before a check existed says "not on record", which is most of the
  old ones.

### Neutral

- No figure is computed, no file is written that was not, no address changes,
  and no dependency or vendored file is added.
- A booking run decides anew. That the plan on the page is what it will do is
  not promised, and the page says so.

## Alternatives Considered

### Option 1: As it is, with the tabs

**Pros:**

- Nothing to build. Every file is there to open.

**Cons:**

- On the morning that matters, the owner has to know where to look. The plan of
  31 December looked fine.

### Option 2: Findings out of the log's warnings

**Pros:**

- Every warning is caught, also of what `run.json` does not have.

**Cons:**

- Prose is no interface, and the log names addresses and balances. The log stays
  one click away.

### Option 3: A readiness check that asks Kite before the live run

**Pros:**

- It would speak of now, and not of the plan's time.

**Cons:**

- The console would talk to the broker, which ADR-031 keeps it from. The run
  makes these checks itself, before its first order.

### Option 4: Run the child with unbuffered output

**Pros:**

- One line in the launcher, for every line a child prints.

**Cons:**

- The child would get more than the configuration and `PLAN_ONLY` (ADR-060).
  Only the login has a reader who must act.

## Implementation Plan

1. The flush, with a test that reads the link while the login still waits.
2. The findings and the orders' views, as readers with tests of their own.
3. The run's page and Today. Then the refresh, Promote and the cashflow.
4. The reviewer's look at the cases below, on scratch accounts, at the width of
   a Mac and at 430 pixels: a booking run older than the plan, a plan with
   findings, a booking run from elsewhere, another weekday, Enter in the `LIVE`
   field; an empty and a missing orders file, an order without a verdict; a
   login that waits, a page that is being read while it refreshes; a promote
   from a paper and from a live run; a deposit, a withdrawal, a malformed
   amount and a refusal.

What the review called worthwhile but not needed is done within ADR-062, where
it fits that decision.

## References

- ADR-031 (the console), ADR-060 (its pages and children), ADR-062 (one set of
  parts), ADR-063 (`.env`), ADR-006 (what a run leaves behind), ADR-042 and
  ADR-053 (the comparison, and what may be shown of it), ADR-022 (plans)

## Implementation Status

- [ ] Not started
