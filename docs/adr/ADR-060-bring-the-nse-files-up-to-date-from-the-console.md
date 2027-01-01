# ADR-060: Bring the NSE files up to date from the console

- **Status**: Implemented
- **Date**: 2027-01-01
- **Last Updated**: 2027-01-01
- **Author**: Aditya Zagade

## Context

A replay of NSE's own files reads a store that two commands make (ADR-039):
`nse_history fetch --from <day>`, which asks the archive for what is not in
hand, and `nse_history build`, which reads it all into the store. Both are
typed in a shell, in that order, whenever the store should reach a later
day. `fetch` needs the first day given each time, though its own log holds
it. Nothing on the console says how far the files or the store reach. The
owner asks for an option on the console that brings them up to date.

Three facts shape it:

- **Going over the whole range again costs nothing.** `fetch` asks for no
  file it holds and for none the archive has finally said it lacks. Over the
  6,209 days in hand on 2027-01-01 that walk takes under a second, and it
  asks again for any file that failed before.
- **A build is a minute of one core and 0.83 GB at its largest** (measured
  that day, 66 seconds over 2010-2026), and writes the store whole.
- **The store can end before the files.** A "no such file" counts once the
  day is seven days old (ADR-039), and a build stops before the first day
  still waiting. On that Friday the files reached 2026-12-31 and the store
  2026-12-25, because of the weekend between.

ADR-039 says of the fetch: by hand, not on the morning of a run, and with the
tunnel of ADR-035 off. A press of a button is by hand. The other two are the
owner's to see to still.

ADR-031 gives the console three writes, "nothing else", and "one child at a
time", and its Settings page is read-only. An update is a fourth act and a
second child, so its Decision has to change for it.

## Decision

1. **A command that does both, `nse_history update`.** It takes no argument.
   It does what `fetch --from <the earliest day in the fetch log>` does,
   through yesterday in IST, and, if that fetch would have ended with 0, what
   `build` does with no argument. What ends a fetch with 0 is not decided
   anew: one function says it for both commands, as it stands. So a day of
   2024 whose price file is held from one path, while the other path failed,
   does not stop the build, as it does not fail a fetch. `--allow-gaps` is
   never passed on.
   - Where the fetch does not end with 0, or the build refuses, the command
     ends with 1, its log says why, and the store is as it was.
   - A build that is cut off while it puts the new store in the old one's
     place can leave none, as now. The files are in hand, and the next build
     makes the store.
   - Where nothing was ever fetched it asks for nothing, names the first
     `fetch` to run, and ends with 1.
2. **One at a time.** `fetch`, `build`, `update` and `check` each hold
   `NSE_FILES_DIR/nse.lock`, by `files.locked`, from before their first
   request or read to after their last write. A second one waits up to ten
   seconds for it, then says that another holds the files and ends with 1,
   having written nothing.
   Until now two builds would each have cleared the other's
   `store.building`, and two checks could mix their reports. `nse_history`
   imports `files` for it, a third module of the package beside the settings
   and the logging; `files` itself imports none. A replay takes no lock.
   Replacing the store can stop one that still needs a file of it: each file
   it reads must agree with the manifest it opened (ADR-039). A replay that
   stops is made again.
3. **A page, NSE data, with the state and one button.**
   - From `fetch_log.csv`: the first and the last day asked for, and the date
     on which a day's file was last asked for. A last line still being written
     is passed over.
   - From `store/coverage.csv`: the store's first and last day and its
     sessions. From `store/manifest.json`: when it was built, by the file's
     modification time, and the digest that a replay's summary names it by.
     The two are shown together only when the manifest names the coverage that
     was read. Where it does not, the page reads both once more, and then says
     that the store is being replaced or is not whole.
   - Whether the last day asked for is yesterday. Where the store ends before
     the files, the seven-day rule, in words.
   - Where the last build refused, the days it named, from
     `coverage-refused.csv`.
   - Beside the button, ADR-039's two conditions: the tunnel off, and not on
     the morning of a run. On `TRADING_WEEKDAY` the second stands out.

   A file that is missing or does not read is said to be so where its figures
   would stand. The console reads all of them as plain files and does not
   import `nse_history` (the test of ADR-039 stands).
4. **The button starts `python -m stocks_on_the_move.nse_history update`** as
   a child of the console, with the console's environment and nothing laid
   over it. Its output is shown as it comes and its exit code when it ends.
   It is a POST behind the token.
5. **It never holds a run back.** The update has a child's place of its own, so
   a run starts while one is going. An update is refused while another is
   going, and while a run is: the console's own child, for as long as it
   lives, or a run directory whose display status is `running`, so that an
   abandoned one does not count (ADR-031). A run started elsewhere a moment
   later is not seen, and nothing of it is harmed.
6. **The button is not offered before the first fetch.** That one is 2 GB and
   some hours, with a first day to choose. The page gives the command.

**This supersedes ADR-031.** Carried forward as it is written there: all of it
but what this list replaces.

- *What the console does.* Start a run, promote, and record a cashflow, as
  ADR-031 has them, and bring the NSE files up to date. Nothing else, until an
  ADR adds to this list, which does not supersede this one.
- *Children.* One run at a time and one update at a time. The environment a
  child receives is the console's current configuration, which is the one it
  was started with unless an ADR provides for replacing it. All that is laid
  over it for the weekly command is still `PLAN_ONLY`.
- *One act at a time.* Every POST that acts takes one lock of the console's
  before its first check and holds it until it has acted, so that two presses
  cannot both pass the same check.
- *Pages.* One more, NSE data. The Settings page is read-only until an ADR
  says otherwise.

On acceptance ADR-031 is marked Superseded by this ADR, in its status line and
in the index, and is otherwise left as written.

## Consequences

### Positive

- One press, or one command without an argument, where there were two with a
  date to look up.
- The page says how old the files and the store are, and why the two differ.
- Two commands that write can no longer meet in the same directory.

### Negative

- Every update builds the whole store again, a minute, though a week was
  added. ADR-039 writes a store whole on purpose.
- A file that fails for good would keep `update` from building. None of the
  6,209 days does today. The log names the days, and `build` by hand with
  `--allow-gaps` stays.
- The console can have two children. The update's output is gone when the
  console ends. What it did is in the log and the store.
- A replay that is going when an update puts its store in place may be lost.

### Neutral

- The store still ends up to about a week and a half before the files.
  Changing that is a change to ADR-039's rule, and is not made here.
- A store made from more days has another digest, so a replay made before and
  one made after may name different stores. The Research page says so already.

## Alternatives Considered

### Option 1: Status quo, two commands in a shell

**Pros:**

- Nothing to build.

**Cons:**

- It is what the owner asks to be rid of. How far the store reaches is only
  found by opening its files.

### Option 2: The console runs `fetch` and then `build` itself

**Pros:**

- No change to `nse_history`.

**Cons:**

- The order, the first day and the condition between the two would live in
  the console, away from the module that owns the rules. If the console ended
  between the two, the build would never come. The shell would gain nothing.

### Option 3: Fetch from the last day held, not the first

**Pros:**

- Less to walk.

**Cons:**

- The walk takes under a second. Days that failed or were too recent the last
  time lie before that day and would be left out.

### Option 4: One child for both, as ADR-031 has it

**Pros:**

- The rule stays as it is.

**Cons:**

- An update pressed at 09:19 would hold back the run of 09:20.

### Option 5: A schedule

**Pros:**

- No press at all.

**Cons:**

- ADR-031 leaves scheduling out, and nothing needs a store that is a day old.

## Implementation Plan

1. `update` and the lock, with the fake archive of `tests/test_nse_history.py`:
   the range it asks for; no build after a fetch that fails; the day of 2024
   with one path failed and the other held; a refused build; nothing fetched
   yet; the lock against each of the four; the import test with `files` added.
2. The page and the launcher, with a stub command: the figures against the
   files, each file missing or cut short in turn, a coverage the manifest does
   not name, the token, a second update refused, an update refused while a run
   goes and not for an abandoned one, a run started while an update goes, two
   presses at once.
3. One update over a scratch copy of the owner's log with the files linked
   read-only and the archive faked. The first against the archive is the
   owner's press of the button.

`README.md`, `ONBOARDING.md` and the module's own text say what changed.

## References

- ADR-031 (the console), ADR-039 (the files, the store, the seven days),
  ADR-042 (`files.locked`), ADR-062 (how the page looks)

## Implementation Status

Accepted on 2027-01-01. The owner asked for it to be done "with codex as
reviewer", and the reviewer, after two rounds: "Accepted on the owner's
behalf."

**Implemented on 2027-01-01**: the command and the lock in `ead893f`, the page
and the console's one lock in `de88802`, the reviewer's corrections in
`174e9a8`. The reviewer, there: "ADR-060's build is approved on the owner's
behalf."

Two readings the code goes by, both agreed with the reviewer:

- Only `fetch` makes the directory. Where there is none, `build`, `update` and
  `check` run nothing, since there is nothing to hold the lock in.
- "Brought up to yesterday" is what the page says: *Asked through yesterday*.
  A day whose request failed was asked for too, and the command's output and
  the store's last day say the rest.

Step 3 of the plan was made on a scratch copy of the owner's log, each file
linked and the archive faked: to 2027-01-02 with 4,217 sessions and no gap,
with the day of 2024 whose price file is missing among them. One with a
request that failed ended with 1 and left the store as it was. The button was
pressed in a browser against the archive itself, on a small scratch directory.

**Left to the owner**: the first update of their own files.
