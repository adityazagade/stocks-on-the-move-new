# ADR-063: The lines of `.env` that uv reads otherwise

- **Status**: Implemented
- **Date**: 2027-01-01
- **Last Updated**: 2027-01-01
- **Author**: Aditya Zagade

## Context

ADR-061 lets the console read and change one `.env`. It lists the lines that
the console takes, refuses the whole file for any other, and says: "uv reads
what is accepted in the same way". For three kinds of line on that list this is
not so. The reviewer found them in the source of uv's reader, and uv 0.13.5
confirms each. Two are these:

```dotenv
RUNS_DIR='cash\'
ALLOW_KITE_EXECUTION=0
```

```dotenv
RISK_FACTOR=0.002  # owner's setting
ALLOW_KITE_EXECUTION=0
```

- In the first, uv's line reader takes the backslash to escape the quote that
  closes the value.
- In the second, the two spaces before the `#` make it miss that a comment
  begins, and the apostrophe then opens a quoted passage.

Either way the next line is read as part of this one. The third is a last line
with one space behind it and no end: the bytes `ALLOW_KITE_EXECUTION=0 ` and
then nothing.

Each time uv warns that it could not parse the file, uses none of it from
there on, and starts the command all the same. `ALLOW_KITE_EXECUTION=0` is
gone, and its default sends orders. The console, with the same file, would say
*paper*. It could also write the first kind itself, for a value that ends in a
backslash.

Nothing of this was released. ADR-061 is accepted, so its text stays as it is.

Tried on files made at random out of spaces, tabs, other white space, quotes,
`#`, `\`, `$`, `=`, letters, both line ends and a last line without one, each
line taken by the console and the file then read by uv. With ADR-061's list uv
read every one of 20 files of 700 lines otherwise. With the list below it read
all of 100 files of 600 lines and 5,000 of three as the console does, without
a warning.

## Decision

The console takes fewer lines. Of ADR-061's list, three things are refused:

- **a backslash in a value**, in single quotes too, as it is already bare and
  in double quotes;
- **a quote mark or a backslash in a comment that stands behind a value**,
  however many spaces are before it. A comment on a line of its own may hold
  anything, as before: uv passes over such a line without reading it;
- **white space of any kind at the end of a last line that has no line end**,
  a line of nothing else among them. A comment on a line of its own is taken
  here too.

A last line without an end is taken otherwise. ADR-061 speaks of "lines ended
by LF or CRLF", and that is what is meant for every line but the last.

As with any other line that is not taken, the whole file is refused, by the
line's number. The message says which of the three it is, since each looks
right.

The console writes none of them: a value with a backslash is refused like one
with a single quote in it, and a line that it puts behind a last one without
an end gives that one its end.

The test that holds the console's reading against uv's gets the three kinds,
each in a file of its own and with a setting after it where one can be: the
last with a space, a tab and a space that does not break, and the same ended
by LF and by CRLF, which are taken. It also gets files made at random from a
fixed seed.

**This supersedes ADR-061** for what the console reads of the file and what it
writes as a value. Everything else of it is carried forward as it is written
there. On acceptance ADR-061 is marked Superseded by this ADR, in its status
line and in the index, and is otherwise left as written.

## Consequences

### Positive

- What the console shows is what a run from the shell gets from the same file,
  `ALLOW_KITE_EXECUTION` above all.

### Negative

- A file with a comment like `# owner's setting` behind a value is refused,
  though uv reads it well with one space before the `#`. The comment goes on a
  line of its own. The owner's file has no such line.
- A value with a backslash cannot be used with the console. No setting wants
  one on a Mac.

### Neutral

- uv's reader can change. The test runs the uv that is installed, here and in
  CI, so a difference shows there.

## Alternatives Considered

### Option 1: Count the spaces

Refuse the quote mark only where an even number of spaces or tabs is before
the `#`, which is when uv misses it.

**Pros:**

- Refuses nothing that uv reads well.

**Cons:**

- The rule follows a fault in another program, and nobody would expect one
  space more to make a file unreadable.

### Option 2: Read the file as uv does, the fault included

**Pros:**

- Every file that uv takes is taken.

**Cons:**

- The console would copy the loss of `ALLOW_KITE_EXECUTION=0` instead of
  refusing the file that causes it.

### Option 3: Leave ADR-061's list and note the two lines

**Pros:**

- No second ADR.

**Cons:**

- A console that says *paper* over a file with which the shell sends orders.

## Implementation Plan

With ADR-061's own steps: the reader, its messages, the writer, and the tests
named above.

## References

- ADR-061 (the console and `.env`), ADR-007 (uv as the loader of a run)
- The line reader that uv uses: https://docs.rs/crate/dotenvy/latest/source/src/iter.rs

## Implementation Status

Accepted on 2027-01-01. The owner asked for it to be done "with codex as
reviewer", and the reviewer, after two rounds: "I accept ADR-063 at `eee6642`
on the owner's behalf."

**Implemented on 2027-01-01**, with what it carries forward of ADR-061: the
reader and the writer in `4fa8638`, the one configuration and `--env-file` in
`548200e`, the page, the review, the save and the three refusals in `241f088`,
the reviewer's corrections in `21c4657`, `df4adc0` and
`d39f061`. The reviewer, there: "ADR-063 may be marked Implemented on the
owner's behalf."

Readings the code goes by, each agreed with the reviewer:

- `LIVE` is asked for wherever a run would send real orders and did not
  before, or would rotate for real and only sold: for a run from the console
  and for one from the shell, and by what the console goes by and by the file
  alone. So it is asked for too where the kill switch stays and its sales
  become real, where `PLAN_ONLY=1` is taken out, and where a console under a
  paper layer makes the `.env` live that the live command reads.
- A change that was seen stands until a Reload that succeeds, or a restart,
  also where the file is the old one again.
- Two consoles over one `.env` take a lock in turn, on an empty file beside
  the one the path leads to. An editor takes none: what it saves before the
  last look is not written over, and between that look and the rename nothing
  keeps it from being so.
- A home directory that begins with `~` is refused.

Step 4 of ADR-061's plan was made in a browser on a scratch `.env` and a
scratch `RUNS_DIR`: paper to live and back, a value that is refused, a change
by hand, an old tab, a broken line. After each of three saves the settings of
the console were those of `uv run --env-file` on the same file, `settings
--check` ended with 0, and uv gave no warning.

**Left to the owner**: to start the console with the new command, and the
first save to their own `.env`.
