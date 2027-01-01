# ADR-064: The pages answer the day's questions

- **Status**: Implemented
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
  had no price; a fund for which `run.json` records a doubt; a run that failed,
  was aborted or went silent; and orders that were refused, rejected, cancelled
  or filled in part, or that have no final verdict.
- **What was not looked at is said, never passed over.** Beside the findings
  stand two checks, each with what the run recorded. The address matched,
  differed, could not be determined, or was off, by the run's own settings. The
  comparison with the broker was made, failed, or was not made, with the reason;
  one that found differences says so. Where the record does not settle it, the
  page says "not on record". Only what is adverse is marked as a warning.
- A finding is that run's, at its time, and says so. Nothing is asked of the
  broker. A finding names symbols of the strategy, causes and verdicts. It
  carries no address, no balance and no amount.
- An order has no final verdict where its status is none that ends an order, or
  its filled quantity is none it can have. That is the run's own definition,
  written again in the console, which imports nothing of the strategy
  (ADR-031), and a test holds the two equal. So with the causes' names. While
  the run goes, such an order is pending. Once it has stopped, the order is
  called out: where the run could have sent it to Kite, the console says to look
  there, and a simulated one is said to be simulated. The console never supplies
  the verdict that is missing.

**What a run would do, or what became of it, stands on its first page.** A plan
shows the proposed sells and the proposed buys, a booking run its orders, those
that need a look first. These are rows of `orders.csv`, with a picked set of
its columns under their names. Where a sell can be identified as an exit, its
recorded `reasons` stand beside it; no other order is given a reason. Every
column and the file's order stay on the orders tab. An empty file, a missing
one and a run that stopped are told apart.

**Today.**

- The steps are the *latest plan*, the *latest booking run* and the promote.
  A booking run that is older than the plan says so.
- The newest plan's findings and orders stand on the page.
- Plan and booking are two forms. In the booking's, what to look at, what the
  press will do and the field for `LIVE` come before the button. Enter in that
  field starts nothing. On a day that is not the trading weekday the button is
  off and the reason stands beside it; a page that is open over midnight offers
  the new day. The server's checks stay as they are.
- While `.env` is not the one that was read, what would be refused is off.
- While a run goes, it is what the page opens with. One that was started here
  has its steps, the last line it wrote, its output, and the login as a button
  while it is asked for; the login's address is still on the page once, as a
  link, and never as text. One that is found on disk is named and linked, with
  the steps its files establish. The run that holds the promote back is named and
  linked as soon as its directory is known.
- The run that a start made is known by the line in which the run names its
  directory, and not by comparing times. Without that line the page says that it
  does not know which run it was.
- A run that ended is reported by what it did. An exit without a run says so.

**A page that refreshes itself leaves the reader in place.** Under the same
configuration, and for what is still there after it, the focus, how far a box is
scrolled, what is unfolded, what is typed above a table and the switch to the
file's own text hold over a refresh. A changed configuration still brings the
whole page anew (ADR-061). An output follows its end only for someone who is at
its end, with a button to go there. On a run that is going the summary refreshes
as a whole, and a table says when it was read and offers to read it again.

**Promote** names the newest completed booking run and its mode, real or
simulated by that run's settings, and says whether the next portfolio is what
that run left; where that cannot be established, it says why. One from a paper
run is said to be simulated, and louder while the console is live. Orders open with `symbol`, `side`, `requested_qty`, `filled_qty`,
`status` and `average_price`; the other columns follow. Whether the copy is
offered, and why not, stands above the comparison, the button below it. The
page claims nothing about the broker.

**A cashflow gets a receipt.** After it is recorded the page opens at the cash
ledger and shows the row that was appended, as the file has it, and says that
the figures above are the last run's. A refused one comes back as it was typed.
An amount is a decimal number that is not nought: a `+` or a `-` or neither,
digits, and at most two decimals. Commas, where there are any, follow the Indian
or the western grouping. One that the ledger's writer would not put down to the
paise is refused. The form carries how many rows the ledger had when it was
drawn, and the console counts them again under its lock, right before it
appends. If there are others by then, nothing is written, and the page shows the
ledger and asks to look at its last rows first.

**Outside the console, one change**: the login's lines are flushed when they
are printed. What they say does not change.

**This supersedes ADR-062** for what Today opens with while a run goes. The
three steps stay on the page, and the rest of ADR-062 stands as it is written.

## Consequences

### Positive

- What the plan found that could stop a live run is seen on the first page.
- The login works from the console with the browser opening off.
- The same form sent twice to a console appends one row.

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

- It would mend the prompt for the console alone. Flushed where it is printed,
  it is mended for everything that reads a run through a pipe.

## Implementation Plan

1. The flush, with a test that reads the link while the login still waits.
2. The findings and the orders' views, as readers with tests of their own.
3. The run's page and Today. Then the refresh, Promote and the cashflow.
4. The reviewer's look at these cases, on scratch accounts with made-up
   children, at the width of a Mac and the critical actions at 430 pixels:

   - *Today*: a paper booking run older than the plan, under LIVE; a plan with
     adverse findings; another booking run going, with its link; the wrong
     weekday; the keyboard in the `LIVE` field, and a start that is meant.
   - *A run's summary*: proposed sells and buys, simulated and actual fills,
     exceptions on record, an empty and a missing orders file, an order without
     a verdict.
   - *Watching*: the progress on record, the login during its wait with the
     browser opening off, focus and scrolling over a refresh, results that go
     with the steps, and an end, also without a run.
   - *Promote*: verdicts and quantities in sight, a live and a paper source, a
     paper source under LIVE, and what is said after the copy.
   - *Cashflow*: a deposit, a withdrawal, a malformed amount, the same form sent
     twice, the receipt, and why the figures above do not change.

What the review called worthwhile but not needed is done within ADR-062, where
it fits that decision.

## References

- ADR-031 (the console), ADR-060 (its pages and children), ADR-062 (one set of
  parts), ADR-063 (`.env`), ADR-006 (what a run leaves behind), ADR-042 and
  ADR-053 (the comparison, and what may be shown of it), ADR-022 (plans)

## Implementation Status

Accepted on 2027-01-01. The owner asked for the design to be reviewed with
Codex and merged once it gives its go-ahead, and the reviewer accepted this
ADR on the owner's behalf.

**Implemented on 2027-01-01**: the flush in `6c79f67`, the findings and the
pages in `e38e87d` and `6169c63`, the reviewer's corrections in `ae5af7e` and
`d2440f5`. The reviewer, there: "Go ahead: merge. Approved on the owner's
behalf. ADR-064 may be marked Implemented."

Readings the code goes by, each agreed with the reviewer:

- The comparison is said to agree only where the recorded causes, the cash
  difference with its tolerance and the count of compared holdings all say so.
  The run records no cause for a surplus of cash, or for a holding that goes on
  under another symbol, and warns of both; so does the page. What could not be
  compared is not said to differ.
- `SENDING` and `PLACED` carry the nought that the run began the row with. The
  pages say that the fill is unknown; the orders tab has the file's text.
- An order without a verdict, in the newest booking run, stays on Today after a
  later plan. What else that run warned of goes with the plan.
- A start is said to have ended without a run only where the weekday guard says
  so or a setting was refused. A run names its directory at INFO, so under
  `LOG_LEVEL=WARNING` one can send its orders and not be known: the page then
  says "run not identified", and to look in Runs and in Kite.
- Today also says when the day was booked already.
- A receipt is shown under the configuration that it was written under, and
  under no other.

Step 4 was made in a browser on scratch accounts with made-up children, at
1440 and at 430 pixels. The staged runs had hidden two faults of the launch
panel, which the run's own formats showed: a relative `RUNS_DIR` was not
recognised in the line that names the directory, and a run's last words lost
their first. Tests hold both to what the run writes.

**Left for later**: an order on two lines on a phone, and whether two booking
runs from different launchers should be kept apart, which would be a rule for
an ADR of its own.

**Left to the owner**: to start the console anew, and the first live run from
it.
