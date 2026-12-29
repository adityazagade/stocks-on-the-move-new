# ADR-050: An error of Kite's is logged by its type and code

- **Status**: Implemented
- **Date**: 2026-12-29
- **Last Updated**: 2026-12-29
- **Author**: Aditya Zagade

## Context

Rule 9 of `CLAUDE.md` says a run never logs or prints a credential, nor
"the contents of a Kite response". ADR-015 records the same of its
logging: "Nothing logs a token, a secret or a Kite response body".

Kite's words reach a run's log and its files three ways.

**In an error that Kite's client raises.** The error carries a response
in its text:

- **For an answer the client could read**, the text is the `message` of
  Kite's error answer: a sentence Kite wrote, about the request it was
  sent.
- **For an answer it could not read**, the client raises a
  `DataException` whose text is the whole body it was sent. If the
  answer to the login's exchange of the request token were cut short,
  that body would hold the access token.

**In an error raised while an answer of Kite's is being read.** Python
puts the value it could not read into the error's text: `int()` of a
field that is no number raises a `ValueError` that quotes the field.
Such an error is Python's own, and nothing in it says where the value
came from. The reviewer of this ADR's first draft put a marker into an
order's `filled_quantity` and found it in that text (2026-12-29).

**In an order's status message.** ADR-019 reads Kite's `status_message`
for an order, logs it where nothing filled and writes it to
`orders.csv`. It is Kite's sentence on why an order was rejected, and
what it may name of the request or the account is not ours to know.

The run logs an error's text in these places:

1. **The run's last line.** `main` logs `Run failed: <text>` with the
   traceback, whose last line repeats the text, and so does the line of
   every error chained to it. It goes to the console and to `run.log`.
2. **A name whose candle read failed**: `<symbol> skipped – <type>:
   <text>`, at WARNING. The snapshot keeps `<type>: <text>`,
   `SnapshotError` carries it on, and the two `size calc error` lines
   log it again when the name comes to be sized.
3. **The login**: `Kite rejected the request token (<text>)`.
4. **`BrokerError`**, raised when the retries of a rate limit run out,
   holds the last error's text in its own, and reaches line 1.
5. **A send that failed** reaches line 1 too. ADR-042 keeps the text
   out of the order's row and out of its own log lines; the reviewer
   of ADR-042 found on 2026-12-29 that it then leaves through line 1,
   with a marker in the text of a `DataException`, of a
   `PermissionException` and of an exhausted retry each turning up on
   the console and in `run.log`.

One other command logs in: the replay's `warm`. An error it does not
catch is left to Python, which prints the text on the console.

None of this is new: line 1 is as ADR-015 left it. The tests of
ADR-015 hold that the two test credentials are in neither the console
nor the file; none raises an error of Kite's through `main`.

What the type and the code say without the text: the client's class
names the kind of failure (`TokenException`, `PermissionException`,
`InputException`, `OrderException`, `NetworkException`, `DataException`,
`GeneralException`), and the error carries a `code`. **The code is not
always the HTTP status.** It is the status where the client could read
the answer as an error of Kite's. Where it could not, it is the
client's own figure for the class: the reviewer fed the installed
client a body that would not parse under a 200 and under a 429, and
both gave a `DataException` with code 502 (2026-12-29).

## Decision

1. **An error is described by whose words its text is.**
   - **An error of a class this package defines**: its type and its
     text. The package writes that text (point 4).
   - **An error of Kite's client**: its type and the client's error
     code, and never its text: `PermissionException (code 403)`,
     `DataException (code 502)`. The line calls it the code, since it
     is not always the status.
   - **Any other error**, Python's own, the operating system's or a
     library's: **its type alone**. It may have been raised while an
     answer of Kite's was being read.

   One pure function gives that description, beside `refused` in
   `broker.py`.
2. **Wherever the run logs an error that may have come from a call to
   Kite or from reading its answer, or keeps that error to log later,
   it uses the description, or the error's type alone.** The places
   known today are the run's last line, the skipped name and what its
   snapshot keeps, the two size lines, the login's line, and the
   replay's `warm`: an error it does not catch, at the login or in the
   download, ends it as the run ends, and the command still exits
   with a failure. A line that logs less than the description stays as
   it is: the comparison of ADR-042 names a failed read by its type
   alone. A place found later falls under the same rule. A line that
   logs an error of the file system or of NSE's site stays as it is:
   no answer of Kite's passes through it.
3. **The run's last line keeps its traceback**: the frames, and each
   error in the chain by the same description. Python's own formatting
   prints the text, so the lines are built from the frames. An error
   Python would not show in the chain is not shown.
4. **The text of an error of the package's own is made of two things
   only: words the package wrote, and the description of its cause.**
   It never copies the text of an error that is not the package's own,
   nor a word of an answer of Kite's. Three break this today and are
   changed: `BrokerError` for exhausted retries, `SnapshotError`, and
   what a failed snapshot keeps. The others were read on 2026-12-29
   and keep it: `RegimeReadError` carries the text of `NoAnswerError`,
   an error of the package's own whose words the package wrote.
5. **A failed snapshot keeps the error's type apart from its
   description.** The tables go on recording `error:<type>` with the
   class's name alone, as today, whatever the description says.
6. **Four errors that the package raises in its own words under a type
   of Python's get a class of the package**, a subclass of the type
   they have today, so that their words stay in the log: the two of
   the login (no terminal to log in from; a login not finished in
   time) and the two of sizing (too few candles for the ATR; an ATR of
   nought). The token lookup's `KeyError` stays what it is: its type is
   what the tables record, and the line that logs it names the symbol.
7. **Kite's status message for an order is not read.** `OrderStatus`
   loses the field, and nothing logs it. The `status_message` column of
   `orders.csv` stays, for the files of earlier runs and for the
   console, and holds only what the run writes there itself: the type
   of the error on a `REFUSED` row (ADR-042). The line for an order
   that filled nothing names its status and says that Kite's order book
   has the reason.
8. **Tests hold it with a marker**, in the console, in `run.log` and
   in every file of the run directory:
   - each of Kite's errors raised through `main`, and through each of
     the other places;
   - an answer that would not parse, fed to the installed client under
     a 200 and under a 429: `DataException (code 502)`, and no word of
     the body;
   - an error raised while an answer is read, the marker in a field of
     the answer, through `main` and through the skipped name;
   - an error chained to another, as its cause and as its context;
   - a rejected order whose status message holds the marker;
   - and a failed snapshot of an error of Kite's still gives
     `error:<type>` in the tables, as it did.

**Point 7 replaces two things in ADR-019**: the `status_message` field
of `OrderStatus`, and the status message in the WARNING for a
rejection and in `orders.csv`. **Everything else ADR-019 decided is
carried forward as it is written there.** On acceptance ADR-019 is
marked Superseded by this ADR, in its status line and in the index, as
ADR-001 asks where an accepted decision changes; its text is left as
written.

ADR-015 is not changed. Its decision asks for the exception's type in
the WARNING of a skipped name, and its sentence on what nothing logs is
the one this ADR makes the code keep.

## Consequences

### Positive

- The code does what rule 9 says of an error and of an order's status
  message: Kite's words are in no line of the log and in no file of
  the run directory.
- The path from a cut-short login answer to a token in `run.log` is
  closed.
- The rule is closed at the one place a description is made. It does
  not rest on a list of the places that read an answer, which the next
  such place would not be on.

### Negative

- **The reason Kite gives is no longer in the log.** `InputException
  (code 400)` says the request was at fault and not how. For a read,
  the owner can make the call again by hand and see the answer. **An
  order or a cancel is never made again to learn why it failed**: the
  owner looks at Kite's order book first, as under ADR-049. For the
  refusal most likely here, an order from an address that is not
  registered, ADR-035's check says so before the login.
- **Nor is the reason an order was rejected**, in the log or in
  `orders.csv`. The row has the order's id and its status, and Kite's
  order book has the sentence.
- **An error of Python's, of the operating system or of a library
  loses its words in these lines**: `OSError`, and not which file or
  why; `KeyError` for an index that the instrument list does not name.
  The frames of the traceback say where it was raised. An error whose
  words matter keeps them by being given a class of the package, as
  four are here.
- The traceback is ours to build, a few lines that Python's logging
  did for nothing.
- `run.json` names a failed login by the new class, where it said
  `failed:RuntimeError`.

### Neutral

- This is about Kite's words in an error and in a status message. A
  log still holds the account's trades, quantities and prices, and is
  no more fit to publish than it was.
- An order's id, its status word, its quantities and its price are
  read, logged and written as ADR-019 decided: the run works with
  them.
- `run.json` already records a failure by its type alone, and the
  tables record `error:<type>`.
- No setting and no golden row changes. `orders.csv` keeps its
  columns. A paper run and a plan log the same way.

## Alternatives Considered

### Option 1: The status quo

**Pros:**

- Nothing to change, and Kite's own sentence is in the log.

**Cons:**

- Rule 9 is not kept, and a body that could not be read is logged
  whole.

### Option 2: Keep Kite's `message`, drop only the body

Log the text of an error whose answer the client could read; log a
`DataException` by its type alone.

**Pros:**

- The reason for a failure stays in the log.

**Cons:**

- Rule 9 would need an exception written into it. The `message` is
  Kite's to word, and what it may name of the request or the account
  is not ours to know. No test can hold a line that is drawn through
  what Kite may write.

### Option 3: Change the run's last line alone

**Pros:**

- The smallest change that answers the reviewer's finding.

**Cons:**

- The same text goes on being logged for a skipped name, at sizing and
  at the login.

### Option 4: Keep the text of every error but Kite's, and make the reads safe

Every place in `broker.py` that reads a field of an answer raises an
error of ours in its stead, and any other error keeps its text.

**Pros:**

- An error of the operating system keeps its words in the last line.

**Cons:**

- It rests on the list of places that read an answer being complete,
  now and after every change. The first draft of this ADR rested on
  less, and a marker went through it.

### Option 5: Keep the status message, or a word of ours for it

Log Kite's sentence as ADR-019 does, or match the sentences known and
log a reason of ours for each.

**Pros:**

- A rejection says why, in the run's own files.

**Cons:**

- The sentence is an answer of Kite's like any other, and rule 9 has
  no exception for it. The sentences Kite uses are not documented, so
  a match on them would be a guess. A reason of ours can be added
  later by an ADR of its own, on sentences that runs have met.

## Implementation Plan

1. The description in `broker.py` and its tests. `BrokerError`'s text.
   The four classes of point 6.
2. The snapshot: its type and its description apart, `SnapshotError`,
   the skipped name and the two size lines, with the regression test of
   `error:<type>`.
3. The run's last line and its traceback, the login's line, and
   `warm`. The marker tests of point 8, beside those of ADR-015 in
   `tests/test_logging.py`.
4. The status message: `OrderStatus`, `KiteBroker`, the fakes, the
   order's row and its line, with the marker test.
5. `ONBOARDING.md` where it describes what a run logs and what
   `orders.csv` holds. ADR-019 marked Superseded with the acceptance.

## References

- `CLAUDE.md` rule 9; ADR-015, the logging and its level policy.
- ADR-019, the order's status; ADR-001, the lifecycle.
- ADR-042, whose review found it; ADR-035, the address check.
- `src/stocks_on_the_move/momentum.py` (`main`), `pipeline.py`
  (`gather_snapshots`, `_describe`), `indicators.py`
  (`Snapshot.failed`, `SnapshotError`), `rules.py` (`size`),
  `kite_auth.py`, `broker.py`, `execution.py`, `backtest.py` (`warm`).

## Implementation Status

Accepted on 2026-12-29, after two revisions. The reviewer found three
things in the first draft and three in the second, and then recommended
accepting this text as it stands. The owner did not accept it in so
many words: on the same day they had left the acceptance of an ADR to
the reviewer, as ADR-042 records. The status rests on that and is the
owner's to undo.

ADR-019 is marked Superseded by this ADR from the same commit.

Built on 2026-12-29, in one commit.

- **The description and the traceback**: `describe` and `traced` in
  `broker.py`. `BrokerError` for exhausted retries names the last error
  by its description.
- **The snapshot** keeps `error_type`, the class's name, apart from
  `error`, the description. `SnapshotError` carries the description,
  and the skipped name and the two size lines log it.
- **The four classes**: `LoginError` in `kite_auth.py`, `SizingError`
  in `rules.py`, each a subclass of the type it was.
- **The run's last line** is `Run failed: <description>` and the
  traceback built from the frames. `warm` ends an error at the login
  or in the download the same way, and returns 1.
- **The status message**: `OrderStatus` has no such field, and
  `KiteBroker` does not read Kite's. The order's row leaves the column
  blank, and the line for an order that filled nothing names its
  status and Kite's order book.
- **Tests**, with a marker in the console, in `run.log` and in every
  file of the run directory: the seven errors of Kite's client through
  `main`; an answer that would not parse, fed to the installed client
  under a 200 and under a 429; a field that cannot be read, through
  `main` and through the skipped name; a cause, a context and a
  suppressed context; exhausted retries; the login's line; `warm`; a
  rejected order's status message read through `KiteBroker`; and
  `error:<type>` in `universe.csv` for a name Kite refused. Each wrong
  version of the rule that was tried fails a test.
- **`ONBOARDING.md`**, section 6: the logging and the fills.

What the build settled that the text leaves open:

1. **A code is printed only where it is a whole number.** An error of
   Kite's client whose `code` is anything else is `<type> (no code)`.
2. **The login's own line names the error by its type alone**, as
   Decision 2 allows. `kite_auth.py` imports nothing else of the
   package and the console imports it, so it does not import
   `broker.py` for the description. The run's last line then gives
   the description.
3. **Two more places fell under Decision 2.**
   - **The address check's probe** asks Kite's host (ADR-035), and
     its failure was logged with the error's text, which for an HTTP
     error holds the host's own reason line. It now says the error's
     type, the status of an HTTP error, and the type of what a URL
     error wraps: `HTTPError (HTTP 403)`, `URLError (TimeoutError)`.
     ADR-035 decided the verdicts and not that text.
   - **An interrupt that lands while an error is being handled.**
     Python prints an uncaught error with the one before it, text and
     all. `main` and `warm` raise the interrupt anew, without it. The
     correction below took this further.
4. **The last field of `OrderStatus` is given by name only.** With one
   field fewer, a sixth value by position would have been taken for
   `filled_known`.

Left as it is, and worth knowing:

- An order's status word is Kite's and is logged and written, as the
  Consequences say. So are its id, quantities and price.
- The login's redirect listener handed a request it could not parse
  to its DEBUG log through Python's own handler, which quotes the
  request line. The reviewer found the request token there. It is
  ADR-005's rule that was broken, and the correction is recorded in
  that ADR's status.

Corrected on 2026-12-29, on the reviewer's findings. Each printed the
text of an error of Kite's by a way that is Python's and no line of
ours:

1. **A line that could not be written.** `logging` prints the error
   of a failed write with every error before it, and then the
   record. A line logged while an error of Kite's is being handled,
   on a full disk or a closed pipe, printed Kite's text. The console
   handler and the run log's handler are now classes of
   `logging_setup.py`: one that cannot write a line says so on the
   console, once, by the type of the write's error, and prints
   neither an error nor the record.
2. **An interrupt or an error while a failure is reported.** What is
   raised while an error is being handled carries that error with
   it, and Python prints the two together. The handler beside the
   run caught an interrupt that landed in the run, and not one that
   landed while the failure was being reported, nor a second one. In
   `main` and in `warm` the last `except` now only keeps the error.
   The line is logged, the run is finished and the interrupt is
   raised anew after the block, where nothing is being handled, so
   an interrupt or a full disk there has no error before it.

   What is left is the one statement inside that `except`. An
   interrupt that lands on it leaves with the error it interrupted.
   And a run interrupted while its failure is being reported keeps
   no final status in `run.json`, as before this ADR. The reviewer
   accepted both as they are.

Tests: a stream that takes nothing under each handler, through `main`
and through `warm`; a line that cannot be put together; an interrupt
as the last line is built, in both commands; a second interrupt as
the run is finished; a full disk as the run is finished. Each wrong
version that was tried fails a test.

## Notes

The first draft left the order's status message for the owner to say.
The reviewer asked for it to be settled here, and it is not a fact
about the account that only the owner has: it is settled in point 7.
