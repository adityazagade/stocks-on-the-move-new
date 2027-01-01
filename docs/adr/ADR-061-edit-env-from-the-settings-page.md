# ADR-061: Edit `.env` from the Settings page

- **Status**: Proposed
- **Date**: 2027-01-01
- **Last Updated**: 2027-01-01
- **Author**: Aditya Zagade

## Context

The Settings page shows what a run would see and changes nothing. ADR-031
decided that: "Read-only; `.env` is edited by hand", with editing it from the
browser left to an ADR of its own. To change one setting the owner opens the
file, stops the console and starts it again. The owner asks to edit the file
on the page.

The file decides whether orders are sent, so what reads it matters. uv does,
through `--env-file` (ADR-007), before Python starts. Tried with uv 0.13.5:

- **A line uv cannot read ends the file there.** An unquoted
  `INDEX_SYMBOL=NIFTY 50` gave a warning, and every name below it stayed
  unset. `ALLOW_KITE_EXECUTION` is 1 where nothing sets it, so a file broken
  above `ALLOW_KITE_EXECUTION=0` is a live environment.
- **What the shell has set wins** over the file, and of two lines with one
  name **the first wins**. Of two files, the later wins.
- **The process is not told which file was read**, or that one was.

The console holds its settings from its start, and its children get its
environment from then. Without more, a changed file would leave the page
saying one thing and the next run from a shell doing another.

## Decision

This replaces two sentences of ADR-031: that the Settings page is read-only,
and that the console's environment is the one it was started from. It makes
one exception to ADR-007's "uv stays the only `.env` loader": the console
reads the file it edits. A run still reads none. All else in both stands.

**Which file.** `stocks-on-the-move-ui --env-file <path>`, by default `.env`
in the working directory. At the start the console compares the file with its
own environment:

- Every name of the file is in the environment: the file is the one uv read.
- Any name is missing: it is not, or uv stopped early. The page says so and
  offers no edit.
- A name has another value there than in the file, or a setting is in the
  environment and not in the file: it was set outside, and wins. The page
  marks it and does not offer it.

**What the console reads of the file.** Blank lines, comments, and
`NAME=value` with an optional `export`, where the value is bare, in single
quotes, or in double quotes without `\` or `$`, and a comment may follow a
space. Any other line, or a setting's name given twice, and the page names
the line's number, never its text, and offers no edit. What it accepts, uv
reads the same way, and a test that runs uv holds the two together.

**What can be edited.** Every setting, in the groups of `.env.example`, with
its description, its range and its default. An empty field means that the file
does not say and the default holds. Except:

- `KITE_API_KEY` and `KITE_API_SECRET`. The page says only whether each is
  set (CLAUDE.md, rule 9). They are changed by hand.
- `KILL_SWITCH`, `ENV_CASHFLOW` and `CASHFLOW_NOTE`, which are for one run
  (ADR-031 has no kill switch in the console, and the Account page records a
  cashflow). Where the file has one, the page offers to take it out.

**Edit, review, save.** The first press writes nothing. It shows each change,
old value and new, and what the next booking run would become. The second
writes. Both check, and each refuses with the reason:

- the token;
- that the file is still, by its digest, the one the page showed;
- that no child of the console is running;
- that each value fits on one line without a quote or a control character, so
  no field can write a second setting;
- that `Settings` accepts the whole of the result, its rules across fields
  included. Its message names the setting and not the value;
- for a save that makes a booking run live where it was not, the word `LIVE`,
  typed, as for starting one.

**How it is written.** Only the changed names' lines change. A name the file
has keeps its line, its place and its comment. A new one goes under its own
commented line, `# NAME=`, where there is one, and otherwise at the end. An
emptied one loses its line. Every other byte stays. The result is read back,
and must hold the old values with these changes and nothing else, before it
is written beside the file, with its mode, and renamed over it
(`files.write_atomically`), from `ui/writes.py`. A link is followed first.
`.gitignore` gains `.env.*`, except `.env.example`, for the file beside it.

**It holds at once.** After a save the console's settings, its band and the
environment of its next child are those that stopping it and starting it
again with the same command would give: what was set outside, and the file
for the rest. The three are replaced together, and a request uses one set
from its first check to its last act. The token is replaced with them, so a
page drawn before, in another tab, can start, promote or record nothing until
it is loaded again.

**A file changed by hand** while the console runs is noticed by its digest on
every page. The page says so, and the console starts no run and no update
until Reload is pressed, which reads the file under the same rules, or the
console is restarted. A file that does not read or that `Settings` refuses
leaves the console's settings as they were, and still starts nothing.

## Consequences

### Positive

- A setting is changed where its description, range and default stand, and
  is refused before it is written, not when Wednesday's run starts.
- The console and a run from a shell cannot differ unseen. Today they can,
  from the moment the file is saved in an editor.
- A file that uv reads only in part is named as such.

### Negative

- The browser can now turn paper into live, at the price of the token, a
  review and a typed word. To send an order still takes a start with `LIVE`
  typed.
- The console has a small reader of `.env`, which has to agree with uv's.
  It is narrower on purpose: what it does not know it does not touch.
- With two files layered (`ONBOARDING.md`, section 2), a name that both give
  the same value cannot be told from the first file's. An edit to it holds in
  the console, and after a restart the second file's value is back. The band
  shows either.
- Nothing keeps the old file. Each run's `run.json` records the settings it
  had.

### Neutral

- A run that is going has its settings already and is not touched.
- Comments in `.env` stay as they are, stale ones too.

## Alternatives Considered

### Option 1: Status quo, by hand and a restart

**Pros:**

- No new way to write the file that decides whether orders are sent.

**Cons:**

- A bad line is found by the next run, or, as above, not at all.

### Option 2: Write the file, and ask for a restart

**Pros:**

- "The environment the console was started from" stays true as written. No
  reader has to agree with uv's for the values that hold.

**Cons:**

- Between the save and the restart the band names a mode the file no longer
  has, and the console must refuse every start meanwhile. The owner goes to
  the terminal after each edit, which is half of what they ask to be rid of.
  The file must be read for the edit in any case.

### Option 3: The console starts itself again after a save

**Pros:**

- A new process, and nothing to replace in the old one.

**Cons:**

- uv is its parent and is not run again, so the console would still have to
  work out the environment itself. The page loses its server for a moment,
  and the cockpit's row (ADR-032) its process.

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

- They would pass through a form, a review page and a browser that offers to
  remember them, for a change made about once a year.

## Implementation Plan

1. `ui/envfile.py`: the reader, the changed text, the comparison with the
   environment. Tests line by line, and against uv where uv is installed.
2. The settings, the band, the child's environment and the token as one
   object, replaced whole; `--env-file`; the banner and Reload; no start on a
   changed file.
3. The page, the review and the save, each refusal tested, and that no
   credential is on any of them.
4. By hand, on a scratch `.env` and a scratch `RUNS_DIR`: paper to live and
   back, a broken line, a file changed meanwhile, two tabs; and the settings
   after each save against `uv run --env-file ... settings --check`.

`README.md`, `ONBOARDING.md`, `mprocs.yaml` and `CLAUDE.md` say what changed
where they describe the page or the start of the console.

## References

- ADR-005 (credentials), ADR-007 (settings, uv as the loader), ADR-031 (the
  console), ADR-032 (the cockpit), ADR-042 (`write_atomically`)
- uv, environment files: https://docs.astral.sh/uv/concepts/configuration-files/#env
