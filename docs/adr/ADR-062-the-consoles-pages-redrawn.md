# ADR-062: The console's pages, redrawn

- **Status**: Implemented; superseded by [ADR-064](ADR-064-the-pages-answer-the-days-questions.md) for what Today opens with while a run goes
- **Date**: 2027-01-01
- **Last Updated**: 2027-01-01
- **Author**: Aditya Zagade

## Context

The pages of ADR-031 were built to be correct and then left. The owner finds
all of them poor. Looked at with the real `runs/`:

- Every page is one column of text and full-width tables. What one comes for,
  the mode, the cash, what changed, whether a step is due, weighs as much as
  a file path, and paths are printed in full beside most headings.
- Numbers are as the file has them: `65.190000`, `24031.761000000002`, a
  return as `0.18437`. They are set to the left, because a later rule in the
  stylesheet undoes the one for numbers, so no column can be read down.
- Today does not say which step of the week is next: plan, book, promote.
- Settings is a table as wide as the page with its text in the last fifth.
- Research draws all backtests at once, nine today, in six colours.
- Nothing can be searched, in a ranking of 500 rows or anywhere else. There is
  no dark form, and narrow windows cut tables off.

What ADR-031 fixed does not stand in the way: pages made on the server,
htmx, uPlot, no build step, nothing fetched from elsewhere.

## Decision

**Every page is redrawn on one set of parts.** A page may use any reader and
any check the console has already, the promotion's among them, where it did not
before. No new figure of the strategy is computed, and nothing new is written.
ADR-060 and ADR-061 add a page and a form, which use the same parts.

- **The frame.** The pages' list on the left, grouped as the week (Today,
  Promote), the account (Account, Runs) and research (Research, NSE data),
  and Settings; on top in a narrow window. The mode band stays over every
  page, in the mode's colour, and stays the loudest thing on it. It keeps the
  sentence that says what a booking run would do, and `RUNS_DIR`.
- **Today** opens with the week's three steps and where each stands, by the
  files: the newest plan, the newest booking run whatever became of it, and
  whether a promote is due, by the check the Promote page makes.
  Then what to look at before a run (weekday, Kite session, a left-over
  `ENV_CASHFLOW` or `PLAN_ONLY`), the account as the newest *completed*
  booking run left it, with that run named, and the start buttons with the
  output.
- **Account, Run, Promote, Research**: the figures that matter first, as
  tiles, then the tables. Warnings stand above the figures they are about: on
  Research and on a backtest the note of each summary and what the compared
  ones do not share stay pinned on top (ADR-031, ADR-039). A run's steps and a
  table's columns keep their names.
- **Tables** have numbers to the right, a head that stays in sight, and a box
  that hides the rows without the text typed, in the browser, and says how
  many of how many are shown. The Promote page's comparison has no such box:
  none of its changes can be out of sight. Sorting stays the server's, on the
  file's values.
- **How a number is written.** In a table, one with a decimal point is shown
  with at most four decimals and no closing noughts; one that would then read
  as nought is shown as it is. Whole numbers, identifiers, dates and words
  are as in the file. Tiles have thousands separators and two decimals. A
  backtest's headline figures that are fractions are in per cent, by a list of
  fields that are fractions; a ratio is not one. Wherever what is shown is not
  the file's text, the file's text is in the cell's title, and a switch on the
  table shows every cell as it is in the file, for a keyboard or a finger.
  This is writing a number, not making one: no figure is derived, and
  ADR-031's rule on that stands.
- **Research** opens with the newest four backtests chosen, not all.
- **Light and dark**, by what the system asks for, each with enough contrast.
  Colour is never the only sign of a state.
- **One stylesheet and one script of our own**, `static/app.css` and
  `static/app.js`. The vendored files and the dependencies do not change.

**What the tests hold.** Those on what a page may do stay as they are: the
token, `LIVE`, the login address as a link once and never as text, no
credential, the import and write boundaries, a table against its file. The
last reads a cell's title where there is one. Those on how a page looks are
written anew.

## Consequences

### Positive

- The next step, and what is wrong, can be seen without reading.
- Columns of numbers can be compared.
- A page that is added takes its parts from what is there.

### Negative

- About as many lines of CSS and templates again as there are now, and a
  script of our own, which no tool of the repository lints.
- A rounded number on the screen is not the file's. It is one pointer away,
  and `run.json`, the log and the files themselves are untouched.

### Neutral

- Bookmarks hold: no address changes, one is added.

## Alternatives Considered

### Option 1: Status quo

**Pros:**

- It works, and the tests hold it.

**Cons:**

- The owner reads it each week and asks for better.

### Option 2: Mend the stylesheet alone

**Pros:**

- A day's work at most, and no test changes.

**Cons:**

- It mends the alignment and the spacing. The order of things on a page, the
  next step, the form of a number and the full-width text are in the
  templates.

### Option 3: A CSS framework, vendored

**Pros:**

- Parts that are ready and tried.

**Cons:**

- A third vendored file to keep current by hand, most of it unused, and a
  look that has to be fought for a dense table. ADR-031 chose two.

### Option 4: A single-page application

**Cons:**

- ADR-031's Option 4, and its reason holds: a second toolchain for one user.

## Implementation Plan

1. The frame, the parts, the script, and the pages there are, with the tests.
2. The pages of ADR-060 and ADR-061 on the same parts, each in its own ADR's
   commits.
3. Every page looked at, on a scratch copy of `runs/`, wide and narrow, light
   and dark, empty and full.

## References

- ADR-031 (the console) as ADR-060 carries it forward, ADR-039 (the notes of a
  store's replay), ADR-060 (the NSE data page), ADR-061 (the Settings form)

## Implementation Status

Accepted on 2027-01-01. The owner asked for it to be done "with codex as
reviewer", and the reviewer accepted it on their behalf.

**Implemented on 2027-01-01** in `da1707e`, with the reviewer's corrections in
`ebba698`, `de88802` and `174e9a8`. The reviewer, at `de88802`: "approved. It
can be marked Implemented."

Two readings the code goes by, both agreed with the reviewer:

- What is asked for again while something goes on ends in the page's address
  being opened, never in a reload: the page on the screen can be the answer to
  a refused form, and to reload that is to send it again.
- A portfolio is read more strictly than a run reads it. A line at which the
  next run would stop is not promoted.

Every page was looked at on a scratch copy of `runs/`, wide and narrow, light
and dark, empty and full, and driven in a browser: the filter, the sort, the
switch to the file's own text, the chart, and the way back.
