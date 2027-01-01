"""What is in hand of NSE's daily files and of the store built from them, read as plain files (ADR-060).

The console does not import ``nse_history``, which makes these files: the
names and the words of it that are needed here are written out again, and
``tests/test_ui.py`` holds them to the module's own.

A build takes the store away and puts the new one in its place, so a read can
fall between the two. The manifest names each file of its store by digest: the
coverage and the manifest are shown together only where one names the other.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from stocks_on_the_move.context import IST

LOG_FILE = "fetch_log.csv"
STORE_DIR = "store"
COVERAGE_FILE = "coverage.csv"
MANIFEST_FILE = "manifest.json"
REFUSED_FILE = "coverage-refused.csv"
KINDS = ("old", "new", "bundle")  # what a row of the log can be about, and what the archive can have answered
ANSWERS = ("held", "absent", "failed")
SETTLED_STATES = ("session", "holiday")  # the two that a build takes; any other day is one it refuses
SETTLE_DAYS = 7  # how old a day is when the archive's "no such file" for it stands
NAMED = 20  # refused days named on the page before it says how many more


@dataclass(frozen=True)
class Fetched:
    """What the fetch log says was asked for."""

    first: date
    last: date
    asked_on: date  # when a day's file was last asked for


@dataclass(frozen=True)
class Store:
    first: date
    last: date
    sessions: int
    built: datetime
    digest: str  # of the manifest: what a replay's summary names the store by


@dataclass(frozen=True)
class Refused:
    """The days the last build would not take, each as its calendar has it."""

    days: list[tuple[str, str]]  # the day, and what it is: "missing (price file kept, bundle absent)"

    @property
    def named(self) -> list[tuple[str, str]]:
        return self.days[:NAMED]

    @property
    def more(self) -> int:
        return max(len(self.days) - NAMED, 0)


@dataclass(frozen=True)
class Held:
    """The page's figures. Where one is ``None`` the sentence beside it says why."""

    fetched: Fetched | None
    fetched_said: str
    store: Store | None
    store_said: str
    refused: Refused | None
    refused_said: str

    def asked_through(self, yesterday: date) -> bool:
        """Whether yesterday was asked for. What the archive answered is the log's to say, and the store's."""
        return self.fetched is not None and self.fetched.last == yesterday

    @property
    def store_is_behind(self) -> bool:
        return self.fetched is not None and self.store is not None and self.store.last < self.fetched.last


class _NotReadable(Exception):
    """What the page says where the file's figures would stand."""


def held(files_dir: Path) -> Held:
    """What ``files_dir`` holds now. Nothing here raises for a file that is missing or does not read."""
    fetched = store = refused = None
    fetched_said = store_said = refused_said = ""
    try:
        fetched = _fetched(files_dir / LOG_FILE)
        fetched_said = "" if fetched else "Nothing was ever fetched."
    except _NotReadable as exc:
        fetched_said = str(exc)
    try:
        store = _store(files_dir / STORE_DIR)
        store_said = "" if store else "No store was built yet."
    except _NotReadable as exc:
        store_said = str(exc)
    try:
        refused = _refused(files_dir / REFUSED_FILE)
    except _NotReadable as exc:
        refused_said = str(exc)
    return Held(fetched, fetched_said, store, store_said, refused, refused_said)


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _NotReadable(f"{path.name} does not read: {exc.strerror or type(exc).__name__}.") from None


def _rows(path: Path, body: bytes, needed: tuple[str, ...]) -> list[dict[str, str]]:
    """The rows of a CSV. A last line with no end to it is still being written, and is passed over."""
    try:
        whole = body[: body.rfind(b"\n") + 1]  # cut as bytes: the end can fall inside a character
        reader = csv.DictReader(whole.decode("utf-8").splitlines())
        rows = [{key: value or "" for key, value in row.items() if key is not None} for row in reader]
        names = reader.fieldnames or []
    except (ValueError, csv.Error):
        raise _NotReadable(f"{path.name} does not read as a table.") from None
    if not set(needed) <= set(names):
        raise _NotReadable(f"{path.name} does not have the columns it is known by.")
    return rows


def _fetched(path: Path) -> Fetched | None:
    body = _read(path)
    if not body:
        return None
    days: list[date] = []
    asked: list[date] = []
    for row in _rows(path, body, ("day", "kind", "answer", "asked_on")):
        if row["kind"] not in KINDS or row["answer"] not in ANSWERS:
            continue
        try:
            day, asked_on = date.fromisoformat(row["day"]), date.fromisoformat(row["asked_on"])
        except ValueError:
            continue  # as ``nse_history`` passes over it: a row cut short is asked for again
        days.append(day)
        asked.append(asked_on)
    return Fetched(min(days), max(days), max(asked)) if days else None


def _store(store: Path) -> Store | None:
    """Both files of one build, or the reason there is none to show. Read twice where they do not agree."""
    for _ in range(2):
        found = _coverage_and_manifest(store)
        if found is not None:
            coverage, manifest, built = found
            break
    else:
        if not (store / COVERAGE_FILE).exists() and not (store / MANIFEST_FILE).exists():
            return None
        raise _NotReadable("The store is being replaced, or is not whole: its manifest does not name its calendar.")
    days: list[date] = []
    sessions = 0
    for row in _rows(store / COVERAGE_FILE, coverage, ("day", "state")):
        try:
            days.append(date.fromisoformat(row["day"]))
        except ValueError:
            raise _NotReadable(f"{COVERAGE_FILE} has a day that does not read.") from None
        sessions += row["state"] == "session"
    if not days:
        raise _NotReadable(f"{COVERAGE_FILE} holds no day.")
    return Store(min(days), max(days), sessions, built, hashlib.sha256(manifest).hexdigest())


def _coverage_and_manifest(store: Path) -> tuple[bytes, bytes, datetime] | None:
    """The bytes of the two and when the manifest was written; ``None`` where one is missing or names another."""
    coverage = _read(store / COVERAGE_FILE)
    try:
        with (store / MANIFEST_FILE).open("rb") as handle:  # the time is of the file that is read, not of the next one
            manifest = handle.read()
            built = datetime.fromtimestamp(os.fstat(handle.fileno()).st_mtime, tz=IST)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _NotReadable(f"{MANIFEST_FILE} does not read: {exc.strerror or type(exc).__name__}.") from None
    try:
        named = json.loads(manifest)["files"][COVERAGE_FILE]
    except (ValueError, KeyError, TypeError):
        return None
    if coverage is None or named != hashlib.sha256(coverage).hexdigest():
        return None
    return coverage, manifest, built


def _refused(path: Path) -> Refused | None:
    """The days of the last build's refusal; ``None`` when the last build did not refuse, and left no such file."""
    body = _read(path)
    if body is None:
        return None
    return Refused(
        [
            (row["day"], f"{row['state']} (price file {row['price']}, bundle {row['bundle']})".replace("_", " "))
            for row in _rows(path, body, ("day", "state", "price", "bundle"))
            if row["state"] not in SETTLED_STATES
        ]
    )
