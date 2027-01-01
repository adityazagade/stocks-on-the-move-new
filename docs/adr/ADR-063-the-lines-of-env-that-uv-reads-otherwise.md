# ADR-063: The lines of `.env` that uv reads otherwise

- **Status**: Proposed
- **Date**: 2027-01-01
- **Last Updated**: 2027-01-01
- **Author**: Aditya Zagade

## Context

ADR-061 lets the console read and change one `.env`. It lists the lines that
the console takes, refuses the whole file for any other, and says: "uv reads
what is accepted in the same way". For two kinds of line on that list this is
not so. The reviewer found them in the source of uv's reader, and uv 0.13.5
confirms both:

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

Either way the next line is read as part of this one. uv warns that it could
not parse the file, uses none of it from there on, and starts the command all
the same. `ALLOW_KITE_EXECUTION=0` is gone, and its default sends orders. The
console, with the same file, would say *paper*. It could also write the first
kind itself, for a value that ends in a backslash.

Nothing of this was released. ADR-061 is accepted, so its text stays as it is.

Tried on lines made at random out of spaces, tabs, quotes, `#`, `\`, `$`, `=`
and letters, 700 to a file, each taken by the console and then read by uv: with
ADR-061's list uv read every one of 20 files otherwise. With the list below it
read all of 60 files, 42,000 lines, as the console does.

## Decision

The console takes fewer lines. Of ADR-061's list, two things are refused:

- **a backslash in a value**, in single quotes too, as it is already bare and
  in double quotes;
- **a quote mark or a backslash in a comment that stands behind a value**,
  however many spaces are before it. A comment on a line of its own may hold
  anything, as before: uv passes over such a line without reading it.

As with any other line that is not taken, the whole file is refused, by the
line's number. The message says which of the two it is, since both look right.

It writes neither: a value with a backslash is refused like one with a single
quote in it.

The test that holds the console's reading against uv's gets both lines above,
each with a setting after it, and a file of lines made at random from a fixed
seed.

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
