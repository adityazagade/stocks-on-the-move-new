# ADR-050: An error of Kite's is logged by its type and status

- **Status**: Proposed
- **Date**: 2026-12-29
- **Last Updated**: 2026-12-29
- **Author**: Aditya Zagade

## Context

Rule 9 of `CLAUDE.md` says a run never logs or prints a credential, nor
"the contents of a Kite response". ADR-015 records the same of its
logging: "Nothing logs a token, a secret or a Kite response body".

An error that Kite's client raises carries a response in its text:

- **For an answer the client could read**, the text is the `message` of
  Kite's error answer: a sentence Kite wrote, about the request it was
  sent.
- **For an answer it could not read**, the client raises a
  `DataException` whose text is the whole body it was sent. If the
  answer to the login's exchange of the request token were cut short,
  that body would hold the access token.

The run logs that text in five places:

1. **The run's last line.** `main` logs `Run failed: <text>` with the
   traceback, whose last line repeats the text, and so does the line of
   every error chained to it. It goes to the console and to `run.log`.
2. **A name whose candle read failed**: `<symbol> skipped – <type>:
   <text>`, at WARNING. The snapshot keeps `<type>: <text>`, and the
   two `size calc error` lines log it again when the name comes to be
   sized.
3. **The login**: `Kite rejected the request token (<text>)`.
4. **`BrokerError`**, raised when the retries of a rate limit run out,
   holds the last error's text in its own, and reaches line 1.
5. **A send that failed** reaches line 1 too. ADR-042 keeps the text
   out of the order's row and out of its own log lines; the reviewer
   of ADR-042 found on 2026-12-29 that it then leaves through line 1,
   with a marker in the text of a `DataException`, of a
   `PermissionException` and of an exhausted retry each turning up on
   the console and in `run.log`.

None of this is new: line 1 is as ADR-015 left it. The tests of
ADR-015 hold that the two test credentials are in neither the console
nor the file; none raises an error of Kite's through `main`.

What the type and the status say without the text: the client's class
names the kind of failure (`TokenException`, `PermissionException`,
`InputException`, `OrderException`, `NetworkException`, `DataException`,
`GeneralException`), and `code` is the HTTP status of the answer.

## Decision

1. **An error of Kite's client is logged as its type and its HTTP
   status, and never as its text**: `PermissionException (HTTP 403)`.
   One pure function in `broker.py` gives that description for a
   `KiteException` and the type and text, as today, for any other
   error: ours, the operating system's and the HTTP library's carry no
   answer of Kite's.
2. **Wherever the run logs an error that may be Kite's, or keeps its
   text to log later, it uses that description.** The places known
   today are the five above: the run's last line, the skipped name and
   what its snapshot keeps, the two size lines and the login's line. A
   place found later falls under the same rule.
3. **The run's last line keeps its traceback**: the frames, and each
   error in the chain by the same description. Python's own formatting
   prints the text, so the lines are built from the frames.
4. **An error of ours holds no text of Kite's.** `BrokerError` for
   exhausted retries names the last error's type and status. The
   others were read on 2026-12-29 and hold none: `RegimeReadError`
   takes the text of `NoAnswerError`, which is ours.
5. **A test raises each of Kite's errors through `main`** with a marker
   in its text, and through each of the other four places, and holds
   that the marker is in neither the console nor `run.log`.

## Consequences

### Positive

- The code does what rule 9 says. A log can be pasted or shared
  without first reading it for what Kite wrote into an error.
- The path from a cut-short login answer to a token in `run.log` is
  closed.
- One description for an error of Kite's, where five lines had each
  its own.

### Negative

- **The reason Kite gives is no longer in the log.** `InputException
  (HTTP 400)` says the request was at fault and not how. The owner
  finds the reason at Kite, or by making the failing call by hand. For
  the refusal most likely here, an order from an address that is not
  registered, ADR-035's check says so before the login.
- The traceback is ours to build, a few lines that Python's logging
  did for nothing.

### Neutral

- `run.json` already records a failure by its type alone, and the
  tables record `error:<type>`.
- No setting, no table and no golden row changes. A paper run and a
  plan log the same way.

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

## Implementation Plan

1. The description in `broker.py` and its tests. `BrokerError`'s text.
2. The five places, and the traceback of the run's last line. The
   tests of point 5, beside those of ADR-015 in `tests/test_logging.py`.
3. `ONBOARDING.md` where it describes what a run logs.

## References

- `CLAUDE.md` rule 9; ADR-015, the logging and its level policy.
- ADR-042, whose review found it; ADR-035, the address check.
- `src/stocks_on_the_move/momentum.py` (`main`), `pipeline.py`
  (`gather_snapshots`, `_describe`), `indicators.py`
  (`Snapshot.failed`), `kite_auth.py`, `broker.py`.

## Notes

One thing of the same kind is left where it is, for the owner to say:
an order's status message (ADR-019). It is Kite's sentence on why an
order was rejected, it is logged and written to `orders.csv`, and it is
the only record of that reason. Rule 9 as worded does not allow for it.
