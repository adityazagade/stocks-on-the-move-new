# ADR-061: Edit `.env` from the Settings page

- **Status**: Superseded by [ADR-063](ADR-063-the-lines-of-env-that-uv-reads-otherwise.md)
- **Date**: 2027-01-01
- **Last Updated**: 2027-01-01
- **Author**: Aditya Zagade

## Context

The Settings page shows what a run would see and changes nothing. To change
one setting the owner opens `.env`, stops the console and starts it again.
The owner asks to edit the file on the page.

The file decides whether orders are sent, so what reads it matters. uv does,
through `--env-file` (ADR-007), before Python starts. Tried with uv 0.13.5:

- **A line uv cannot read ends the file there.** An unquoted
  `INDEX_SYMBOL=NIFTY 50` gave a warning, and every name below it stayed
  unset. `ALLOW_KITE_EXECUTION` is 1 where nothing sets it, so a file broken
  above `ALLOW_KITE_EXECUTION=0` is a live environment.
- **What the shell has set wins** over the file, and of two lines with one
  name **the first wins**.
- **The process is told neither** which file was read, nor which of its
  variables came from it.

The last of these decides the design. A console that uv gave its environment
cannot know whether `ALLOW_KITE_EXECUTION=0` is the file's or the shell's. If
it is the shell's as well, an edit of the file to 1 would change nothing after
a restart, and a console that took the edit for the whole truth would be live
where a restart is paper.

The console holds its settings from its start, and its children get its
environment from then. Without more, a changed file would leave the page
saying one thing and the next run from a shell doing another.

## Decision

**Where the environment comes from.** `uv run --no-env-file
stocks-on-the-move-ui --env-file .env`: the last flag is the console's own,
and the first keeps uv from reading a file, `UV_ENV_FILE`'s among them. The
console keeps the environment it was started with, *what was set outside*, and
reads the one file named. Its settings, and its children's environment, are
what was set outside, and every name of the file that was not. That is what uv
would have made of the same two.

- A name set outside wins, whatever the file says, and the page marks it and
  offers no edit.
- The file has one loader, the console. Where uv loads the same file as well,
  each of its names is one set outside, with the value it had then: marked as
  such, not to be edited, and not changed by a Reload. The guides give the
  command that does not do this. Another file, as in the layered recipe of
  `ONBOARDING.md`, may go to uv: `uv run --env-file .env.paper
  stocks-on-the-move-ui --env-file .env`. What it sets wins.
- Without the console's flag the console is as it was: the environment as
  given, and a Settings page that is read-only and names the command that
  edits.

**A setting's name in other than capitals** is refused wherever it stands,
before the console serves a page, with the flag or without: in the environment
it was started with, and in the file. `Settings` reads names without regard to
case, and the later of two wins. Tried by the reviewer: `plan_only=0` in the
shell beats the `PLAN_ONLY=1` that the Plan button lays over the environment,
and the plan is then a booking run. So each setting has one spelling in what a
child receives, and it is the one the console writes. The console ends with
status 2 and names the variable.

**What the console reads of the file.** UTF-8, lines ended by LF or CRLF.
A line is blank, a comment, or `NAME=value`, with spaces or tabs allowed
before it, around the `=` and after it, and `export` before the name. A value
is one of:

- nothing at all;
- bare: one or more of the letters and digits of ASCII and `_ . / : , + @ %
  ~ = -`;
- in single quotes: anything but a single quote or a control character;
- in double quotes: the same without `"`, `\` and `$`.

A comment after a value has a space or a tab before its `#`. Any other line,
a name given twice, or a setting's name in other than capitals, and the whole
file is refused, by the line's number and never its text. No part of it is
used. uv reads what is accepted in the same way, and a test that runs uv
holds the two together.

- *At the start* a refused file, and one that `Settings` refuses, ends the
  console with status 2, as a bad environment does today.
- *Later* it leaves the console's settings as they were and blocks its acts,
  see below.

**What can be edited** is a list the server holds to, in the groups of
`.env.example`, each with its description, range and default:

- Every setting but those below. An empty field means that the file does not
  say, and the default holds.
- `RUNS_DIR`, with a review that gives each of the six account files as it
  would become, whether from `RUNS_DIR` or pinned elsewhere, and whether the
  directory is there.
- Only to be taken out, where the file has them: `KILL_SWITCH`,
  `FORCE_RESIZE`, `ENV_CASHFLOW` and `CASHFLOW_NOTE`, which are for one run.
- Shown, and changed by hand: the six account files' own settings,
  `KITE_SESSION_FILE`, `CACHE_DIR` and `NSE_FILES_DIR`. The console and the
  commands write, replace or delete what these name, and a cash ledger that
  names the trades ledger would be written to.
- `KITE_API_KEY` and `KITE_API_SECRET` are on no form and in no answer of this
  page, its review and its save. The page says whether each is set (CLAUDE.md,
  rule 9). They are changed by hand. The link to the Kite login on the Today
  page carries the key, as ADR-031 has it.
- Names of the file that no setting reads are listed as such, without their
  values, and passed on to the children, as uv does.

An emptied field takes the line out. Where the file has `NAME=` with nothing
after it, the page says so, and an empty field changes nothing.

**Edit, review, save.** The first press writes nothing. It checks the whole
and shows each change, old value and new, and what a booking run would become.
The reviewed change stays with the console, under an identity. The second press
carries that identity, the token and the word, and no value, so what is written
is what was reviewed. The console keeps one review. A newer one, a save, a
Reload or a changed file drops it. A save is refused, with the reason:

- where the file is not, by its digest, the one that was reviewed;
- while a child of the console is running;
- where a value has a control character, a line's end or a single quote in it;
- where `Settings` refuses the whole of the result, its rules across fields
  included. Its message names the setting and not the value;
- where the result makes a booking run live and it was not so before, by
  whatever change, a kill switch taken out included, and the word `LIVE` was
  not typed.

**How it is written.** Only the changed names' lines change. A name the file
has keeps its line, its place and its comment. A new one goes under its own
commented line, `# NAME=`, where there is one, and otherwise at the end. Every
other byte stays. A value that is not bare is put in single quotes. The result
is read back, and must hold the old values with these changes and nothing else,
before it is written beside the file and renamed over it
(`files.write_atomically`), from `ui/writes.py`. The file keeps its mode: the
new one is never more open than it, and is set to it whatever the umask. A
link is followed first.
`.gitignore` gains `.env.*`, except `.env.example`, for the file beside it.

**It holds at once.** The console makes its settings anew from what was set
outside and the file, so a name taken out is gone, and what follows from
another, as the account's files from `RUNS_DIR`, follows. The settings, the
band, the children's environment, the token and the configuration's identity
are replaced together, under the one lock that every act of the console takes
before its first check (ADR-060). So no act begins under one configuration and
ends under another, and a page drawn before has a token that is no longer
taken. A part of a page that asks for itself anew says which configuration it
was drawn under, and where that has gone the whole page is loaded again, never
a new form under an old band. A child keeps the name of the mode and the
`RUNS_DIR` it was started with.

**A file changed by hand** is noticed by its digest on every page and before
every act. The band says so, and every act but Reload is refused until it is
pressed or the console is restarted. Reload reads the file as at the start,
behind the token, and not while a child is running. It asks for no word: a
live run asks for its own. Where it fails, everything stays as it was and
stays blocked.

**What this replaces.** It adds two acts to ADR-060's list, save and Reload,
and makes its Settings page one that edits. It supersedes:

- **ADR-007**, for "uv stays the only `.env` loader". The console reads the
  one file it is given. A run, and every other command, reads none, and
  `env_file=None` stays.
- **ADR-032**, for the command in the `console` row, which becomes `uv run
  --no-env-file stocks-on-the-move-ui --env-file .env --open`.

Everything else of both is carried forward as it is written there. On
acceptance each is marked Superseded by this ADR, in its status line and in
the index, and is otherwise left as written. The console's imports gain
`files`.

## Consequences

### Positive

- A setting is changed where its description, range and default stand, and
  is refused before it is written, not when Wednesday's run starts.
- After a save the console is what a restart would make it, what was set
  outside being the same, and it does nothing while it and the file differ. Today the two can differ unseen, from
  the moment the file is saved in an editor.
- A file that uv would read only in part starts no console.
- A plan started from the console is a plan, whatever the shell holds.

### Negative

- The browser can now turn paper into live, at the price of the token, a
  review and a typed word. To send an order still takes a start with `LIVE`
  typed.
- The console has a small reader of `.env`, which has to agree with uv's.
  It is narrower on purpose, and refuses lines that uv would take.
- The command that starts the console changes. The old one still works and
  edits nothing.
- Nothing keeps the old file. Each run's `run.json` records the settings it
  had.

### Neutral

- Comments in `.env` stay as they are, stale ones too.

## Alternatives Considered

### Option 1: Status quo, by hand and a restart

**Pros:**

- No new way to write the file that decides whether orders are sent.

**Cons:**

- A bad line is found by the next run, or, as above, not at all.

### Option 2: Write the file, and ask for a restart

**Pros:**

- The environment stays the one the console was started from, and no value
  that holds depends on the console's reader.

**Cons:**

- Between the save and the restart the band names a mode the file no longer
  has, and every act must be refused meanwhile. The owner goes to the terminal
  after each edit, which is half of what they ask to be rid of. The file must
  be read for the edit in any case.

### Option 3: Keep uv as the loader, and compare the file with the environment

Where a variable has the file's value, take it for the file's.

**Pros:**

- The command that starts the console stays.

**Cons:**

- It is a guess, and wrong where the shell says the same as the file, which
  is the case in Context.

### Option 4: One text area with the whole file

**Pros:**

- The smallest form, and every line can be edited.

**Cons:**

- It would show the two credentials. It has no range and no description, and
  leaves the unquoted space as easy as it is now.

### Option 5: The credentials too, to be written and never shown

**Pros:**

- The whole file from one page.

**Cons:**

- They would pass through a form and a browser that offers to remember them,
  for a change made about once a year.

## Implementation Plan

1. `ui/envfile.py`: the reader and the changed text. Tests line by line, and
   against uv where it is installed.
2. The configuration as one object, replaced whole; `--env-file`; the lock
   over every act; the identity a page was drawn under; the changed file and
   Reload. Tests: what was set outside wins, also where it says the same as
   the file; a setting in small letters outside, in either order and under
   both overlays, by what the child's `Settings` make of it; a name taken out;
   derived paths; an old tab; an act that waits while a save is made.
3. The page, the review and the save. Each refusal is tested, each name that
   is not on the list posted all the same, and no credential in any answer.
4. By hand, on a scratch `.env` and a scratch `RUNS_DIR`: paper to live and
   back, a broken line, a file changed meanwhile, two tabs; and the settings
   after each save against `uv run --env-file ... settings --check`.

`README.md`, `ONBOARDING.md`, `mprocs.yaml` and `CLAUDE.md` say what changed
where they describe the page or the start of the console.

## References

- ADR-005 (credentials), ADR-007 (settings, uv as the loader), ADR-031 and
  ADR-060 (the console), ADR-032 (the cockpit), ADR-042 (`write_atomically`)
- uv, environment files: https://docs.astral.sh/uv/concepts/configuration-files/#env

## Implementation Status

Accepted on 2027-01-01 by the reviewer on the owner's behalf, superseded by
ADR-063 on the same day before it was finished, and built as that ADR carries
it forward. What was built, and the readings of this Decision that the code
goes by, are in ADR-063's Implementation Status.
