# ADR-060: Bring the NSE files up to date from the console

- **Status**: Proposed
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

ADR-031 gives the console one child process, the weekly command, and lists
what it may import and write. Its Decision names neither this command nor
this page, so they are decided here. Nothing ADR-031 says is replaced.

## Decision

1. **A third command that writes, `nse_history update`.** It takes no
   argument. It does what `fetch --from <the first day in the fetch log>`
   does, through yesterday, and then what `build` does with no argument. The
   build is made only when that fetch would have ended with 0: no file
   failed or was left unasked, and NSE's list of symbol changes came. A build
   that finds a gap refuses, as now; `update` never passes `--allow-gaps`.
   Where either half does not succeed the command ends with 1, its log says
   why, and the store is as it was. Where nothing was ever fetched it asks
   for nothing, names the first `fetch` to run, and ends with 1.
2. **One of them at a time.** `fetch`, `build` and `update` hold a lock on
   `NSE_FILES_DIR/nse.lock` from their first read of the log to their last
   write, by `files.locked`. A second one waits ten seconds, says that
   another holds the files, and ends with 1 having written nothing. Until
   now two at once would each have cleared the other's `store.building`.
   `nse_history` imports `files` for it, a third module of the package beside
   the settings and the logging; `files` imports none itself. `check` and a
   replay take no lock: a store replaced under them is refused by its digests
   already (ADR-039).
3. **A page, NSE data, with the state and one button.**
   - From `fetch_log.csv`: the first and the last day asked for, and when the
     archive was last asked.
   - From `store/coverage.csv`: the store's first and last day and its
     sessions. From `store/manifest.json`: when it was built, by the file's
     modification time, and the digest that a replay's summary names it by.
   - Whether the last day asked for is yesterday. Where the store ends before
     the files, the seven-day rule, in words.
   - Where the last build refused, the days it named, from
     `coverage-refused.csv`.

   A file that is missing or does not read is said to be so, in the place
   where its figures would stand. The console reads all four as plain files
   and does not import `nse_history` (the test of ADR-039 stands).
4. **The button starts `python -m stocks_on_the_move.nse_history update`** as
   a child of the console, with the console's environment and nothing laid
   over it. Its output is shown as it comes and its exit code when it ends.
   It is a POST behind the token, as every write is.
5. **It never holds a run back.** The child has a place of its own beside the
   weekly command's, so a run starts while an update is going. An update does
   not start while a run is going, one this console started or any run
   directory that reads `running`: a run's hour is not the one for a minute of
   load. A second update while one is going is refused.
6. **The button is not offered before the first fetch.** That one is 2 GB and
   some hours, with a first day to choose. The page gives the command.

## Consequences

### Positive

- One press, or one command without an argument, where there were two with a
  date to look up.
- The page says how old the files and the store are, and why the two differ.
- Two writers can no longer meet in the same directory.

### Negative

- Every update builds the whole store again, a minute, though a week was
  added. ADR-039 writes a store whole on purpose.
- A file that fails for good would keep `update` from building. None of the
  6,209 days does today. The log names the days, and `build` by hand with
  `--allow-gaps` stays.
- The console can have two children. Each leaves its own record on disk, and
  the update's output is gone when the console ends.

### Neutral

- The store still ends up to about a week and a half before the files.
  Changing that is a change to ADR-039's rule, and is not made here.
- A new store is a new digest, so a replay made before and one made after
  name different stores. The Research page says so already.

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

### Option 4: A schedule

**Pros:**

- No press at all.

**Cons:**

- ADR-031 leaves scheduling out, and nothing needs a store that is a day old.

## Implementation Plan

1. `update` and the lock, with the fake archive of `tests/test_nse_history.py`:
   the range it asks for; no build after a failed file or a list that did not
   come; a refused build; nothing fetched yet; the lock against each of the
   three; the import test with `files` added.
2. The page and the launcher, with a stub command: the figures against the
   files, each file missing in turn, the token, a second update refused, an
   update refused while a run goes, a run started while an update goes.
3. One update over a scratch copy of the owner's log with the files linked
   read-only and the archive faked. The first against the archive is the
   owner's press of the button.

`README.md`, `ONBOARDING.md` and the module's own text say what changed.

## References

- ADR-031 (the console), ADR-039 (the files, the store, the seven days),
  ADR-042 (`files.locked`), ADR-062 (how the page looks)
