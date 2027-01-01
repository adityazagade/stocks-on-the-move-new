"""NSE's own daily files, fetched and kept whole (ADR-039).

Three files a day from ``nsearchives.nseindia.com``, where the exchange
published them: the price file on its old path and on its new one, and the
"PR" bundle that holds the corporate-action records and the NIFTY 50's own
row. ``fetch`` asks for every calendar day of a range, one request at a time,
and keeps what comes under ``NSE_FILES_DIR``, beside a log of what the archive
answered. ``build`` reads them into the store a replay will use: the
calendar, ``coverage.csv``, which says for each day whether it was a session,
a holiday or a gap; ``index.csv``, the NIFTY 50 as the exchange printed it;
the companies, their links and the factors of their corporate actions; and
each company's candles, unadjusted; and ``manifest.json``, a digest of each of
those files and of the tables the build was given. ``Store`` reads a store
back as of a date: the companies, the sessions and each company's candles on
that date's share basis, from nothing of a later day. ``check`` is what the
owner reads before trusting a store: each check ends as passed, as differs,
or as not run where what it compares with is missing, and a check that could
not be made in full has not passed. So far it holds the calendar, and the
index beside the Kite cache's own candles of it. ``update`` is a ``fetch``
from the first day ever asked for to yesterday and then a ``build``, which is
what the console's NSE data page starts (ADR-060). One of the four works on
the files at a time: each holds ``nse.lock`` while it does.

Never part of a run. Nothing the weekly run imports reaches this module, and
this module imports neither the broker nor a ledger: it reads public files
and writes a cache that can be fetched again. ``check`` reads the Kite
cache's files as files, and writes its reports beside the store.

    python -m stocks_on_the_move.nse_history fetch --from 2010-01-01
    python -m stocks_on_the_move.nse_history build
    python -m stocks_on_the_move.nse_history update
    python -m stocks_on_the_move.nse_history check
"""

from __future__ import annotations

import argparse
import bisect
import csv
import hashlib
import io
import itertools
import json
import logging
import math
import re
import shutil
import time
import urllib.error
import urllib.request
import zipfile
from array import array
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta
from fractions import Fraction
from pathlib import Path
from typing import Literal, get_args
from zoneinfo import ZoneInfo

from stocks_on_the_move.files import locked
from stocks_on_the_move.logging_setup import configure_logging
from stocks_on_the_move.settings import Settings, SettingsError

# Named in full, not by __name__: run with `python -m` the module is `__main__`, a logger outside the package's,
# and every INFO line of the command would be dropped.
logger = logging.getLogger("stocks_on_the_move.nse_history")

IST = ZoneInfo("Asia/Kolkata")

ARCHIVE = "https://nsearchives.nseindia.com"
OLD_PRICE_URL = ARCHIVE + "/content/historical/EQUITIES/{year}/{month}/cm{day:02d}{month}{year}bhav.csv.zip"
NEW_PRICE_URL = ARCHIVE + "/content/cm/BhavCopy_NSE_CM_0_0_0_{ymd}_F_0000.csv.zip"
BUNDLE_URL = ARCHIVE + "/archives/equities/bhavcopy/pr/PR{dmy}.zip"
SYMBOL_CHANGES_URL = ARCHIVE + "/content/equities/symbolchange.csv"
# The archive's own spelling of a month, whatever the locale of the machine.
MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")

# The old path's last file. A request for a later day is not answered with a 404: it hangs.
OLD_PRICE_LAST = date(2024, 7, 5)
# The new path's first file. Both paths are asked for the 187 days they share, so the two formats can be compared.
NEW_PRICE_FIRST = date(2024, 1, 1)

SETTLE_DAYS = 7  # a "no such file" for a younger day is asked again: a file published late must not read as a holiday
ATTEMPTS = 3  # for one file, before it is logged as failed
BACKOFF_SECONDS = 2.0  # times the attempt: 2 s after the first, 4 s after the second
STOP_AFTER_FAILURES = 10  # files in a row: the archive or the network is refusing, and more requests will not help
DEFAULT_PAUSE = 0.5  # seconds between two requests
MIN_PAUSE = 0.2
FETCH_TIMEOUT = 30.0  # an answer takes under a second; a path that has no file for a day can hang instead
MAX_BYTES = 64 * 1024 * 1024  # a bundle is under 1 MB; a body past this is not one of these files
MIN_LIST_ROWS = 500  # the symbol-change list holds over a thousand; fewer is an error page or a cut-off body
# The agent universe.py sends. The archive holds a connection from Python's default agent open indefinitely.
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
)

LOCK_FILE = "nse.lock"  # held by whichever command is at work on the files (ADR-060)
LOG_FILE = "fetch_log.csv"
LOG_COLUMNS = ("day", "kind", "answer", "asked_on", "detail")
SYMBOL_CHANGES_FILE = "symbol-changes.csv"
COVERAGE_COLUMNS = ("day", "state", "price", "bundle")
INDEX_COLUMNS = ("date", "open", "high", "low", "close", "name")
STORE_DIR = "store"
BUILDING_DIR = "store.building"  # a build is written here and renamed, so the store is one build's files or another's
REFUSED_FILE = "coverage-refused.csv"  # the calendar of a build that refused, beside the store and never in it
COVERAGE_FILE = "coverage.csv"
INDEX_FILE = "index.csv"
COMPANIES_FILE = "companies.csv"
LINKS_FILE = "links.csv"
NOTES_FILE = "link-notes.csv"
COMPANY_COLUMNS = ("company", "symbol", "series", "first", "last")
LINK_COLUMNS = ("date", "kind", "company", "old", "new", "absorbed")
NOTE_COLUMNS = ("date", "what", "symbol", "other")
FACTORS_FILE = "factors.csv"
CANDLES_DIR = "candles"  # one file for each company id, named by it
MANIFEST_FILE = "manifest.json"
# Moved by hand with any change here that could change a byte of a store built from the same files.
BUILDER_VERSION = 3
CANDLE_COLUMNS = ("date", "open", "high", "low", "close", "volume", "symbol", "series")
RECORD_NOTES_FILE = "record-notes.csv"
WAITING_FILE = "records-waiting.csv"
CHECK_DIR = "check"  # the reports of ``check``, beside the store and never in it: the manifest is of a build's files
CHECKS_FILE = "checks.csv"
CHECK_COLUMNS = ("kind", "name", "outcome", "found", "said")
# The Kite cache's two kinds of file, as ``backtest warm`` and the weekly run write them, and the store's index as
# Kite names it. Named here and not imported: this module brings in nothing of a run. A test holds each to its writer.
KITE_INSTRUMENTS_FILE = "instruments-nse.csv"
KITE_INDEX = "NIFTY 50"
# Weekday holidays in a row that ``check`` lists: where a file that is missing would pass for a quiet day.
HOLIDAY_RUN = 3
# Rupees. A rights issue whose face value no bundle gives is listed with its factor at each of these.
FACE_VALUES = (1, 10)
MOST_FIRST = 3  # the days on which the most companies first trade that ``check`` names
TICK = 0.05  # rupees: the step of a price, by which an open at the edge of its band may lie past it
# What ``check`` allows between the store's index and Kite's, by the owner's ruling of 2026-12-28 (ADR-039): the
# furthest a close of Kite's may lie from the store's, and the closes of the average the regime is read from. The
# second is the strategy's ``regime_ma_period``, named here and not imported: a test holds it, and the rule, to it.
INDEX_TOLERANCE_PAISE = 6
REGIME_SESSIONS = 200
FACTOR_COLUMNS = (
    "session",
    "ex_date",
    "company",
    "symbol",
    "status",
    "count",
    "rights",
    "scheme",
    "open",
    "last_close",
    "last_session",
    "paid",
    "records",
)
RECORD_NOTE_COLUMNS = ("date", "what", "symbol", "ex_date", "purpose", "other")
WAITING_COLUMNS = ("ex_date", "symbol", "purpose", "published")
# What the owner has checked against a source. Empty at first; this build reads its links.
OVERRIDES_TABLE = Path("docs/nse-overrides.csv")
OVERRIDE_COLUMNS = ("kind", "date", "symbol", "other", "value", "source")

# The main board's equity series. Funds trade in EQ too, and are told apart row by row.
KEPT_SERIES = frozenset({"EQ", "BE", "BZ"})
# The first price file that carries an ISIN. Before it a fund is known by the table in docs/.
FIRST_ISIN_DAY = date(2011, 6, 22)
FUNDS_TABLE = Path("docs/nse-funds-before-isin.csv")
# How many sessions before a new symbol's first an old one may have stopped and still be its predecessor.
# By NSE's list or by the same ISIN the share is the same one: as long as a stopped holding is kept.
RENAME_WINDOW = 250
# By the issuer's part of the ISIN alone the share itself has changed, and after a longer halt the price with it.
ISSUER_WINDOW = 10
ISSUER_LENGTH = 9  # the issuer's part of an ISIN: a new face value changes what follows it
# A rights entitlement trades under its company's symbol with -RE after it, and -RE1, -RE2 for a second and third.
RIGHTS_ENTITLEMENT = re.compile(r"-RE\d*$")
# The names the NIFTY 50 has carried in the bundle's price file, compared whole and without regard to case.
INDEX_NAMES = frozenset({"s&p cnx nifty", "cnx nifty", "nifty 50"})
LISTED = 20  # days named in the closing report before it says how many more

Kind = Literal["old", "new", "bundle"]
Answer = Literal["held", "absent", "failed"]  # of one request: the file is kept, the archive has none, neither
InHand = Literal["held", "absent", "unsettled", "failed"]  # of one day's price file or bundle, over all it was asked on
Get = Callable[[str], tuple[int, bytes]]
Sleep = Callable[[float], None]

# What a day's price file and its bundle were found to hold. The first two of each need the file read.
# ``too_recent``: the archive said it has no such file, too soon after the day for that to stand.
PriceFound = Literal["kept", "none_kept", "absent", "too_recent", "failed", "unreadable"]
# ``other_day``: the archive gave, for this day, a bundle whose files are named for another one.
# ``owner_index``: it holds no bundle of the day's own, and a row of the owner's table gives the index.
BundleFound = Literal[
    "index", "no_index", "many_index", "other_day", "owner_index", "absent", "too_recent", "failed", "unreadable"
]
State = Literal["session", "holiday", "missing", "unreadable"]

# Each value by its own spelling, to read one back from a file as the type it is.
_KINDS: dict[str, Kind] = {value: value for value in get_args(Kind)}
_ANSWERS: dict[str, Answer] = {value: value for value in get_args(Answer)}
_PRICE_FOUND: dict[str, PriceFound] = {value: value for value in get_args(PriceFound)}
_BUNDLE_FOUND: dict[str, BundleFound] = {value: value for value in get_args(BundleFound)}


# ── what is asked for, and where it is kept ──────────────────────────────────


@dataclass(frozen=True)
class Wanted:
    """One file of one day: where the archive keeps it and where it is kept here."""

    day: date
    kind: Kind
    url: str
    path: Path


def wanted(files_dir: Path, day: date) -> tuple[Wanted, ...]:
    """The files asked for ``day``: the price file on each path that could hold it, then the bundle."""
    ymd, month = f"{day:%Y%m%d}", MONTHS[day.month - 1]
    out: list[Wanted] = []
    if day <= OLD_PRICE_LAST:
        url = OLD_PRICE_URL.format(year=day.year, month=month, day=day.day)
        out.append(Wanted(day, "old", url, files_dir / "prices" / f"{ymd}_old.zip"))
    if day >= NEW_PRICE_FIRST:
        out.append(Wanted(day, "new", NEW_PRICE_URL.format(ymd=ymd), files_dir / "prices" / f"{ymd}_new.zip"))
    out.append(Wanted(day, "bundle", BUNDLE_URL.format(dmy=f"{day:%d%m%y}"), files_dir / "bundles" / f"{ymd}.zip"))
    return tuple(out)


def days_between(start: date, end: date) -> Iterator[date]:
    """Every calendar day from ``start`` to ``end``, weekends too: the exchange has held sessions on them."""
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)


# ── the fetch log ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Asked:
    """One answer of the archive, as the fetch log keeps it. The last row for a file is the one that stands."""

    day: date
    kind: Kind
    answer: Answer
    asked_on: date
    detail: str = ""

    @property
    def final(self) -> bool:
        """An ``absent`` stands only when the day was ``SETTLE_DAYS`` old on the day it was asked."""
        return self.answer == "absent" and (self.asked_on - self.day).days >= SETTLE_DAYS


def read_log(path: Path) -> dict[tuple[date, Kind], Asked]:
    """The last answer for each file. A row that does not read, as a run cut short can leave, is skipped."""
    out: dict[tuple[date, Kind], Asked] = {}
    if not path.exists():
        return out
    skipped = 0
    with path.open(newline="") as handle:
        for raw in csv.DictReader(handle):
            kind, answer = _KINDS.get(raw.get("kind") or ""), _ANSWERS.get(raw.get("answer") or "")
            try:
                day = date.fromisoformat(raw.get("day") or "")
                asked_on = date.fromisoformat(raw.get("asked_on") or "")
            except ValueError:
                kind = None
            if kind is None or answer is None:
                skipped += 1
                continue
            out[(day, kind)] = Asked(day, kind, answer, asked_on, raw.get("detail") or "")
    if skipped:
        logger.warning("%d rows of %s do not read and were skipped; those files are asked for again", skipped, path)
    return out


def append_log(path: Path, row: Asked) -> None:
    """One row, written at once: a fetch that is stopped has still said what it learned."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = not path.exists() or path.stat().st_size == 0
    with path.open("a", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        if fresh:
            writer.writerow(LOG_COLUMNS)
        writer.writerow([row.day.isoformat(), row.kind, row.answer, row.asked_on.isoformat(), row.detail])


def needs_asking(want: Wanted, log: Mapping[tuple[date, Kind], Asked], *, again: bool = False) -> bool:
    """Not when the file is held, and not when the archive has finally said it has none, unless asked ``again``."""
    if want.path.exists():
        return False
    if again:
        return True
    last = log.get((want.day, want.kind))
    return last is None or not last.final


# ── one request ──────────────────────────────────────────────────────────────


def http_get(url: str) -> tuple[int, bytes]:
    """The status and the body. A status the archive answers with is returned; a transport failure raises."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT) as response:
            return response.status, response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        exc.close()
        return exc.code, b""


def zip_problem(body: bytes) -> str | None:
    """Why ``body`` is not kept as one of the archive's zips; ``None`` when every member of it reads."""
    if len(body) > MAX_BYTES:
        return "too large"
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            if not archive.namelist():
                return "empty zip"
            damaged = archive.testzip()
    except zipfile.BadZipFile:
        return "not a zip"
    except Exception as exc:  # a member that cannot be read through: cut short, or packed in a way zipfile cannot open
        return f"unreadable zip ({type(exc).__name__})"
    return None if damaged is None else "damaged zip"


def keep(path: Path, body: bytes) -> None:
    """Write under a temporary name and rename: a file with this name is always a whole one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_bytes(body)
    part.replace(path)


def brief(exc: BaseException) -> str:
    """An exception as one short line for the log."""
    text = " ".join(str(exc).split())[:80]
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def ask(want: Wanted, *, get: Get, sleep: Sleep) -> tuple[Answer, str]:
    """Ask the archive for one file, up to ``ATTEMPTS`` times, and keep it when it is a whole zip.

    A 404 is the archive saying it has no such file, and is not asked twice.
    Anything else that is not a whole zip is a failure, tried again after a
    wait that grows.
    """
    detail = ""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            status, body = get(want.url)
        except Exception as exc:  # a timeout, a reset, a name that does not resolve
            detail = brief(exc)
        else:
            if status == 404:
                return "absent", ""
            if status == 200:
                problem = zip_problem(body)
                if problem is None:
                    keep(want.path, body)
                    return "held", f"{len(body)} bytes"
                detail = problem
            else:
                detail = f"HTTP {status}"
        if attempt < ATTEMPTS:
            sleep(BACKOFF_SECONDS * attempt)
    return "failed", detail


# ── the fetch ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class FetchCounts:
    """What one ``fetch`` asked for and was answered. ``stopped``: it gave up after too many failures in a row."""

    asked: int = 0
    held: int = 0
    absent: int = 0
    failed: int = 0
    stopped: bool = False


def fetch(
    files_dir: Path,
    start: date,
    end: date,
    *,
    today: date,
    get: Get = http_get,
    sleep: Sleep = time.sleep,
    pause: float = DEFAULT_PAUSE,
    again: bool = False,
) -> FetchCounts:
    """Ask the archive for every file of ``start`` to ``end`` that is not in hand, one request at a time.

    Each answer goes to the log as it comes, so the fetch can be stopped and
    run again: it asks for nothing it holds and nothing the archive has
    finally said it lacks. ``again`` asks once more for those too, for a day
    whose two files do not agree. ``STOP_AFTER_FAILURES`` failed files in a row
    end it.
    """
    log_path = files_dir / LOG_FILE
    log = read_log(log_path)
    total = {"held": 0, "absent": 0, "failed": 0}
    month = dict.fromkeys(total, 0)
    in_a_row = 0
    for day in days_between(start, end):
        for want in wanted(files_dir, day):
            if not needs_asking(want, log, again=again):
                continue
            answer, detail = ask(want, get=get, sleep=sleep)
            append_log(log_path, Asked(day, want.kind, answer, today, detail))
            total[answer] += 1
            month[answer] += 1
            in_a_row = in_a_row + 1 if answer == "failed" else 0
            if in_a_row >= STOP_AFTER_FAILURES:
                logger.error(
                    "Stopped at %s: %d files in a row failed, the last with %s. Run the same command again later.",
                    day,
                    in_a_row,
                    detail or "no reason given",
                )
                return FetchCounts(sum(total.values()), total["held"], total["absent"], total["failed"], stopped=True)
            sleep(pause)
        if (day == end or (day + timedelta(days=1)).month != day.month) and any(month.values()):
            logger.info(
                "%s: %d files kept, %d the archive does not have, %d failed",
                f"{day:%Y-%m}",
                month["held"],
                month["absent"],
                month["failed"],
            )
            month = dict.fromkeys(total, 0)
    return FetchCounts(sum(total.values()), total["held"], total["absent"], total["failed"])


def fetch_symbol_changes(files_dir: Path, *, get: Get = http_get) -> str | None:
    """Refresh the copy of NSE's symbol-change list. The reason when it could not be, and the copy held stands."""
    try:
        status, body = get(SYMBOL_CHANGES_URL)
    except Exception as exc:
        return brief(exc)
    if status != 200:
        return f"HTTP {status}"
    rows = [line for line in body.decode("utf-8", "replace").splitlines() if line.count(",") >= 3]
    if body.lstrip()[:1] == b"<" or len(rows) < MIN_LIST_ROWS:
        return "the answer is not the list"
    keep(files_dir / SYMBOL_CHANGES_FILE, body)
    return None


# ── what is in hand ──────────────────────────────────────────────────────────


def in_hand(wants: Sequence[Wanted], log: Mapping[tuple[date, Kind], Asked]) -> InHand:
    """One day's price file, or its bundle, over every path it is asked on.

    ``held`` on any of them; ``absent`` when the archive has finally said so
    on all of them; ``unsettled`` when it has said so on all, on some too soon
    to stand; ``failed`` when a request failed or was never made.
    """
    if any(want.path.exists() for want in wants):
        return "held"
    last = [log.get((want.day, want.kind)) for want in wants]
    if any(row is None or row.answer != "absent" for row in last):
        return "failed"
    return "absent" if all(row is not None and row.final for row in last) else "unsettled"


def files_of(files_dir: Path, day: date, log: Mapping[tuple[date, Kind], Asked]) -> tuple[InHand, InHand]:
    """The day's price file and its bundle, as ``in_hand`` reads each."""
    wants = wanted(files_dir, day)
    prices = [want for want in wants if want.kind != "bundle"]
    bundles = [want for want in wants if want.kind == "bundle"]
    return in_hand(prices, log), in_hand(bundles, log)


def report(files_dir: Path, start: date, end: date) -> bool:
    """Say what is in hand for the range, by day. ``True`` when no request of it is failed or unmade."""
    log = read_log(files_dir / LOG_FILE)
    both = neither = 0
    one_only: list[str] = []
    unsettled: list[str] = []
    failed: list[str] = []
    for day in days_between(start, end):
        price, bundle = files_of(files_dir, day, log)
        if "failed" in (price, bundle):
            failed.append(day.isoformat())
        elif "unsettled" in (price, bundle):
            unsettled.append(day.isoformat())
        elif price == bundle == "held":
            both += 1
        elif price == bundle == "absent":
            neither += 1
        else:
            one_only.append(f"{day} ({'price file, no bundle' if price == 'held' else 'bundle, no price file'})")
    logger.info(
        "In hand for %s to %s: %d days with a price file and a bundle, %d with neither",
        start,
        end,
        both,
        neither,
    )
    for label, days in (
        ("with one and not the other", one_only),
        ("too recent for the archive's 'no such file' to stand; run again in a week", unsettled),
        ("with a request that failed or was not made; run again", failed),
    ):
        if days:
            more = f" and {len(days) - LISTED} more" if len(days) > LISTED else ""
            logger.warning("%d days %s: %s%s", len(days), label, ", ".join(days[:LISTED]), more)
    return not failed


# ── what a day's files amount to ─────────────────────────────────────────────


@dataclass(frozen=True)
class CoverageRow:
    """One day of ``coverage.csv``: its state, and what was found of each file so that the reason can be read."""

    day: date
    state: State
    price: PriceFound
    bundle: BundleFound


def day_state(price: PriceFound, bundle: BundleFound) -> State:
    """One of four states from what the day's two files hold (ADR-039, "One calendar, and a refusal").

    A session has both: a price file with a row the store keeps, and a bundle
    with exactly one NIFTY 50 row, or the owner's row where the archive holds
    no bundle of the day's own. A holiday has neither, and a bundle of
    another day is none of this one's. A file in hand that cannot be read, a
    bundle with two such rows that differ among them, is ``unreadable``.
    Everything else is ``missing``: a request that failed, a "no such file"
    too recent to stand, or one of the two without the other.
    """
    if price == "unreadable" or bundle in ("unreadable", "many_index"):
        return "unreadable"
    if price in ("failed", "too_recent") or bundle in ("failed", "too_recent"):
        return "missing"
    if price == "kept" and bundle in ("index", "owner_index"):
        return "session"
    if price in ("none_kept", "absent") and bundle in ("no_index", "absent", "other_day"):
        return "holiday"
    return "missing"


def coverage_row(day: date, price: PriceFound, bundle: BundleFound) -> CoverageRow:
    return CoverageRow(day, day_state(price, bundle), price, bundle)


def gaps(rows: Iterable[CoverageRow]) -> list[CoverageRow]:
    """The days a build or a replay refuses: every one that is neither a session nor a holiday."""
    return [row for row in rows if row.state not in ("session", "holiday")]


def write_coverage(path: Path, rows: Iterable[CoverageRow]) -> None:
    """``coverage.csv``, in date order, with nothing of when a file was fetched: the same files give the same bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(COVERAGE_COLUMNS)
        for row in sorted(rows, key=lambda r: r.day):
            writer.writerow([row.day.isoformat(), row.state, row.price, row.bundle])


def read_coverage(path: Path) -> list[CoverageRow]:
    """The rows of a ``coverage.csv``. The state is worked out again from what was found, never taken on trust."""
    with path.open(newline="") as handle:
        return [
            coverage_row(date.fromisoformat(raw["day"]), _PRICE_FOUND[raw["price"]], _BUNDLE_FOUND[raw["bundle"]])
            for raw in csv.DictReader(handle)
        ]


# ── what a file holds ────────────────────────────────────────────────────────


class Unreadable(Exception):
    """A file in hand that cannot be read as what it is. The day is ``unreadable``, never guessed at."""


class OtherDay(Unreadable):
    """A file of a bundle is named for another day than the one the archive gave the bundle for."""


@dataclass(frozen=True)
class PriceRow:
    """One row of a price file in a kept series, as the exchange printed it."""

    symbol: str
    series: str
    isin: str  # empty where the file carries none
    open: float
    high: float
    low: float
    close: float
    prev_close: float
    volume: int  # shares
    turnover: float  # rupees


@dataclass(frozen=True)
class IndexRow:
    """The NIFTY 50's row of one bundle, with the name it carried that day."""

    name: str
    open: float
    high: float
    low: float
    close: float


# A price file's columns by what they hold, in the old format and in the new.
_OLD_COLUMNS = {
    "symbol": "SYMBOL",
    "series": "SERIES",
    "open": "OPEN",
    "high": "HIGH",
    "low": "LOW",
    "close": "CLOSE",
    "prev_close": "PREVCLOSE",
    "volume": "TOTTRDQTY",
    "turnover": "TOTTRDVAL",
}
_NEW_COLUMNS = {
    "symbol": "TckrSymb",
    "series": "SctySrs",
    "open": "OpnPric",
    "high": "HghPric",
    "low": "LwPric",
    "close": "ClsPric",
    "prev_close": "PrvsClsgPric",
    "volume": "TtlTradgVol",
    "turnover": "TtlTrfVal",
}
_INDEX_COLUMNS = ("SERIES", "SYMBOL", "SECURITY", "OPEN_PRICE", "HIGH_PRICE", "LOW_PRICE", "CLOSE_PRICE")


def _member(path: Path, prefix: str = "", day: date | None = None) -> list[list[str]] | None:
    """The rows of the zip's CSV whose name begins with ``prefix``, whatever its case; ``None`` when it has none.

    Given a ``day``, the file must be named for it, as ``Pd040110.csv`` or
    ``pd22122026.csv`` is: NSE's archive holds the bundle of 2019-01-02 under
    2018-01-02 as well, and that of 2024-06-04 under 2024-04-06.
    """
    try:
        with zipfile.ZipFile(path) as archive:
            names = [
                name
                for name in archive.namelist()
                if name.rsplit("/", 1)[-1].lower().startswith(prefix) and name.lower().endswith(".csv")
            ]
            if not names:
                return None
            if len(names) > 1:
                raise Unreadable(f"{path.name} holds {len(names)} files where one was expected")
            stem = names[0].rsplit("/", 1)[-1].lower().removesuffix(".csv")[len(prefix) :]
            if day is not None and stem not in (f"{day:%d%m%y}", f"{day:%d%m%Y}"):
                raise OtherDay(f"{path.name} holds {names[0]}, a file of another day; it is not read")
            text = archive.read(names[0]).decode("utf-8-sig", "replace")
    except (zipfile.BadZipFile, OSError, EOFError) as exc:
        raise Unreadable(f"{path.name}: {brief(exc)}") from None
    return list(csv.reader(io.StringIO(text)))


def _number(text: str, what: str, where: str) -> float:
    try:
        return float(text)
    except ValueError:
        raise Unreadable(f"{where}: {what} is {text.strip()[:20]!r}") from None


def read_price_rows(path: Path) -> list[PriceRow]:
    """The rows of a price file, old format or new, that are in a kept series and closed above zero.

    The other rows, of debt, of the SME platform and of the rest, are passed
    over unread. A file whose header is neither format's, or whose kept row
    holds a price that is not a number, is ``Unreadable``.
    """
    rows = _member(path)
    if not rows:
        raise Unreadable(f"{path.name} holds no CSV")
    header = [cell.strip() for cell in rows[0]]
    columns = _OLD_COLUMNS if "SYMBOL" in header else _NEW_COLUMNS
    if any(name not in header for name in columns.values()):
        raise Unreadable(f"{path.name}: the header is not a price file's")
    at = {field: header.index(name) for field, name in columns.items()}
    isin_at = header.index("ISIN") if "ISIN" in header else None
    segment_at = header.index("Sgmt") if "Sgmt" in header else None
    width = max(at.values())
    out: list[PriceRow] = []
    for row in rows[1:]:
        if len(row) <= width:
            if any(cell.strip() for cell in row):
                raise Unreadable(f"{path.name}: a row of {len(row)} cells")
            continue
        series = row[at["series"]].strip()
        if series not in KEPT_SERIES or (segment_at is not None and row[segment_at].strip() != "CM"):
            continue
        symbol = row[at["symbol"]].strip()
        where = f"{path.name} {symbol}"
        close = _number(row[at["close"]], "the close", where)
        if close <= 0:
            continue
        out.append(
            PriceRow(
                symbol=symbol,
                series=series,
                isin=row[isin_at].strip() if isin_at is not None and len(row) > isin_at else "",
                open=_number(row[at["open"]], "the open", where),
                high=_number(row[at["high"]], "the high", where),
                low=_number(row[at["low"]], "the low", where),
                close=close,
                prev_close=_number(row[at["prev_close"]], "the previous close", where),
                volume=int(_number(row[at["volume"]], "the volume", where)),
                turnover=_number(row[at["turnover"]], "the turnover", where),
            )
        )
    return out


def read_funds_table(path: Path = FUNDS_TABLE) -> frozenset[str]:
    """The symbols that were a fund's before the files carried an ISIN, from the table in the repository."""
    try:
        with path.open(newline="") as handle:
            return frozenset(row["symbol"].strip() for row in csv.DictReader(handle) if row.get("symbol"))
    except OSError as exc:
        raise FileNotFoundError(f"no funds table at {path}: run from the checkout ({brief(exc)})") from None


def is_company(row: PriceRow, day: date, funds_before_isin: frozenset[str]) -> bool:
    """Whether a row of a kept series is a company's share: each row is classed by itself (ADR-039).

    Not a fund's unit, which its own ISIN says, beginning ``INF``, or the
    table says for a day before the files carried one. Not a rights
    entitlement, whose symbol ends in ``-RE`` or in ``-RE`` and a number. A
    row with no ISIN is kept.
    """
    if RIGHTS_ENTITLEMENT.search(row.symbol) or row.isin.startswith("INF"):
        return False
    return not (day < FIRST_ISIN_DAY and row.symbol in funds_before_isin)


def read_index_rows(path: Path, day: date | None = None) -> list[IndexRow]:
    """The NIFTY 50's rows in a bundle's price file: one on a session, none where the index was not computed.

    The same row twice is one row: the bundle of 2022-03-07 repeats it whole.
    Given a ``day``, a price file named for another raises ``OtherDay``.
    """
    rows = _member(path, "pd", day)
    if not rows:
        return []
    header = [cell.strip() for cell in rows[0]]
    if any(name not in header for name in _INDEX_COLUMNS):
        raise Unreadable(f"{path.name}: the header of its price file is not one")
    series, symbol, security, *prices = (header.index(name) for name in _INDEX_COLUMNS)
    out: list[IndexRow] = []
    for row in rows[1:]:
        if len(row) <= max(prices) or row[series].strip() or row[symbol].strip():
            continue
        name = " ".join(row[security].split())
        if name.lower() not in INDEX_NAMES:
            continue
        open_, high, low, close = (_number(row[at], "an index price", f"{path.name} {name}") for at in prices)
        found = IndexRow(name, open_, high, low, close)
        if found not in out:
            out.append(found)
    return out


def price_file(files_dir: Path, day: date) -> Path | None:
    """The day's price file in hand: the old format where both are held, as the research build read them."""
    held = [want.path for want in wanted(files_dir, day) if want.kind != "bundle" and want.path.exists()]
    return held[0] if held else None


def _unheld(state: InHand) -> Literal["absent", "too_recent", "failed"]:
    return "absent" if state == "absent" else "too_recent" if state == "unsettled" else "failed"


@dataclass(frozen=True)
class Surveyed:
    """What a day's two files hold: its state, and for a session what the build reads from them."""

    coverage: CoverageRow
    index: IndexRow | None = None  # the NIFTY 50's row, where the bundle has exactly one
    shares: tuple[PriceRow, ...] = ()  # the companies' rows of the price file
    records: tuple[RecordRow, ...] | None = ()  # the capital records of the bundle; None where its file is empty
    faces: Mapping[str, Fraction] | None = None  # the face values its market-capitalisation file gives


def survey_day(
    files_dir: Path,
    day: date,
    log: Mapping[tuple[date, Kind], Asked],
    funds_before_isin: frozenset[str],
    owner_index: Mapping[date, IndexRow] | None = None,
) -> Surveyed:
    """Read the day's price file and its bundle, and say which of the four states the day is in.

    ``owner_index`` is the owner's row for the NIFTY 50, by day. One is used
    only where the archive holds no bundle of the day's own and the price
    file holds a company's row: never beside a bundle's own row, nor where a
    request failed or its answer is too recent to stand.
    """
    price_state, bundle_state = files_of(files_dir, day, log)
    price: PriceFound
    bundle: BundleFound
    index: IndexRow | None = None
    shares: list[PriceRow] = []
    records: list[RecordRow] | None = []
    faces: dict[str, Fraction] = {}
    path = price_file(files_dir, day)
    if price_state != "held" or path is None:
        price = _unheld(price_state)
    else:
        try:
            rows = read_price_rows(path)
        except Unreadable as exc:
            logger.warning("%s", exc)
            price = "unreadable"
        else:
            shares = [row for row in rows if is_company(row, day, funds_before_isin)]
            twice = sorted(symbol for symbol, count in Counter(row.symbol for row in shares).items() if count > 1)
            if twice:  # one candle a session is all a company has: which row would it be?
                logger.warning("%s: %s has a row in more than one kept series", path.name, ", ".join(twice))
                price, shares = "unreadable", []
            else:
                price = "kept" if shares else "none_kept"
    if bundle_state != "held":
        bundle = _unheld(bundle_state)
    else:
        held = wanted(files_dir, day)[-1].path
        try:
            try:
                found = read_index_rows(held, day)
            except OtherDay as exc:  # the archive has none of this day's: what it gave is another day's whole
                logger.warning("%s", exc)
                bundle = "other_day"
            else:
                bundle = "index" if len(found) == 1 else "many_index" if found else "no_index"
                if bundle == "index":  # a session's bundle: its records and face values are read with it
                    listed = read_records(held, day)
                    if listed is None:
                        logger.warning("%s: its corporate-action file is empty; no record is read from it", held.name)
                    index, records, faces = found[0], listed, read_face_values(held, day)
        except Unreadable as exc:
            logger.warning("%s", exc)
            bundle = "unreadable"
    if price == "kept" and bundle in ("absent", "other_day") and owner_index and day in owner_index:
        logger.info("%s: the NIFTY 50 is the owner's row in %s; no record is read for the day", day, OVERRIDES_TABLE)
        bundle, index, records = "owner_index", owner_index[day], None
    listed = None if records is None else tuple(records)
    return Surveyed(coverage_row(day, price, bundle), index, tuple(shares), listed, faces)


# ── a company is who it was known to be ──────────────────────────────────────

LinkKind = Literal["list", "isin", "issuer", "override"]


@dataclass(frozen=True)
class SymbolChange:
    """One row of NSE's symbol-change list, or a link the owner has settled: the old symbol, the new, the date."""

    old: str
    new: str
    day: date
    settled: bool = False  # the owner's row: it holds from its date, whatever the ten sessions say


@dataclass(frozen=True)
class Link:
    """A link in force from ``day``: ``new`` is the company ``old`` was. ``absorbed``: the id ``new`` had until then."""

    day: date
    kind: LinkKind
    company: int
    old: str
    new: str
    absorbed: int | None = None


@dataclass(frozen=True)
class Note:
    """Something the rules could not settle or may have got wrong, dated by the session that showed it."""

    day: date
    what: str
    symbol: str
    other: str = ""


@dataclass
class _Life:
    """A symbol's standing as one company's: when it began, when it last traded, and the ISIN it last carried."""

    company: int
    first: int  # the number of its first session
    last: int
    isin: str
    born: bool  # it began a company of its own, with no predecessor


def read_symbol_changes(path: Path) -> list[SymbolChange]:
    """The rows of NSE's symbol-change list: company, old symbol, new symbol, date as 23-JAN-2023.

    A row that names one symbol twice is passed over: the list has a few.
    Any other row that does not read is counted and logged, so that a change
    in the file's layout cannot take every list link away in silence.
    """
    out: list[SymbolChange] = []
    unread = 0
    with path.open(newline="", encoding="utf-8-sig", errors="replace") as handle:
        for number, row in enumerate(csv.reader(handle)):
            cells = [cell.strip() for cell in row]
            if number == 0 or not any(cells):
                continue  # the header, or a blank line
            parts = cells[3].upper().split("-") if len(cells) >= 4 else []
            if len(parts) != 3 or parts[1] not in MONTHS or not cells[1] or not cells[2]:
                unread += 1
                continue
            if cells[1] == cells[2]:
                continue
            try:
                when = date(int(parts[2]), MONTHS.index(parts[1]) + 1, int(parts[0]))
            except ValueError:
                unread += 1
                continue
            out.append(SymbolChange(cells[1], cells[2], when))
    if unread:
        logger.warning("%d rows of %s did not read as a change of symbol and were left out", unread, path.name)
    return out


def same_issuer(one: str, other: str) -> bool:
    """Whether two ISINs are one issuer's. Where either is missing nothing says they are not."""
    return not one or not other or one[:ISSUER_LENGTH] == other[:ISSUER_LENGTH]


@dataclass(frozen=True)
class Overrides:
    """What ``docs/nse-overrides.csv`` settles: links, pairs never to link, an index row, a price, a record."""

    links: tuple[SymbolChange, ...] = ()
    unlinked: frozenset[tuple[str, str]] = frozenset()
    # the NIFTY 50's row for a session whose bundle the archive lacks, by its day
    index: Mapping[date, IndexRow] = field(default_factory=dict)
    # the rupees paid for one rights share, by the symbol and the ex-date of the rights record
    paid: Mapping[tuple[str, date], Fraction] = field(default_factory=dict)
    # the owner's records: an action NSE's records miss, a record that came late, the true date of one
    records: tuple[Record, ...] = ()


def _owner_index(when: str, name: str, other: str, value: str, where: str) -> tuple[date, IndexRow]:
    """An ``index`` row of the owner's table: its day, and the NIFTY 50's row as the owner's source gives it."""
    try:
        day = date.fromisoformat(when)
    except ValueError:
        raise Unreadable(f"{where}: an index row needs its day, as YYYY-MM-DD") from None
    shown = " ".join(name.split())
    if shown.lower() not in INDEX_NAMES or other:
        raise Unreadable(f"{where}: an index row names the NIFTY 50 under symbol, as NSE did, and nothing under other")
    try:
        open_, high, low, close = (float(price) for price in value.split())
    except ValueError:
        raise Unreadable(f"{where}: an index row gives four prices under value: open, high, low and close") from None
    if not (0 < low <= min(open_, close) and max(open_, close) <= high and math.isfinite(high)):
        raise Unreadable(f"{where}: the low and the high of an index row must bound its open and its close")
    return day, IndexRow(shown, open_, high, low, close)


def _owner_paid(when: str, symbol: str, other: str, value: str, where: str) -> tuple[tuple[str, date], Fraction]:
    """A ``paid`` row of the owner's table: the rights record it is for, and the rupees paid for one share."""
    try:
        ex = date.fromisoformat(when)
    except ValueError:
        raise Unreadable(f"{where}: a price paid needs the ex-date of its rights record, as YYYY-MM-DD") from None
    if not symbol or other:
        raise Unreadable(f"{where}: a price paid names the symbol of its rights record, and nothing under other")
    if not re.fullmatch(r"\d+(\.\d+)?", value) or Fraction(value) <= 0:
        raise Unreadable(f"{where}: a price paid gives, under value, the rupees paid for one share: 162 or 34.80")
    return (symbol, ex), Fraction(value)


def _owner_record(when: str, symbol: str, other: str, value: str, where: str) -> Record:
    """A ``record`` row of the owner's table: what NSE's record would say, and the date it is true of."""
    try:
        ex = date.fromisoformat(when)
    except ValueError:
        raise Unreadable(f"{where}: a record needs the ex-date it takes effect from, as YYYY-MM-DD") from None
    if not symbol or other:
        raise Unreadable(f"{where}: a record names its symbol, and nothing under other")
    terms = parse_purpose(value, printed=False)
    if not terms.capital or terms.unread:
        raise Unreadable(
            f"{where}: a record says under value what NSE's would, and all of it must read: BONUS 1:1, "
            "FV SPLIT RS 10 TO RS 2, RIGHTS 1:5 @ PREMIUM RS 90, DEMERGER"
        )
    return Record(date.min, symbol, ex, " ".join(value.upper().split()), terms, owner=True)


def read_overrides(path: Path = OVERRIDES_TABLE) -> Overrides:
    """The owner's rows: ``link`` makes ``other`` the company ``symbol`` goes on as, from the row's date.

    ``no_link`` keeps the rules from linking the two. ``index`` gives the
    NIFTY 50's open, high, low and close, under ``value``, for a session
    whose bundle the archive lacks. ``paid`` gives the rupees paid for one
    share of the rights issue that ``symbol`` has a record of for that
    ex-date. ``record`` is a record of the owner's, with under ``value`` the
    wording NSE's would carry: an action NSE's records miss, one whose
    record came late, or the true date of one. Nothing in this file is
    passed over: a row of a kind not known here, one with no source or a
    date that does not read is an error, and nothing is built.
    """
    links: list[SymbolChange] = []
    unlinked: set[tuple[str, str]] = set()
    index: dict[date, IndexRow] = {}
    paid: dict[tuple[str, date], Fraction] = {}
    records: list[Record] = []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.reader(handle))
    if not rows or tuple(cell.strip() for cell in rows[0]) != OVERRIDE_COLUMNS:
        raise Unreadable(f"{path}: the first line must be {','.join(OVERRIDE_COLUMNS)}")
    for number, row in enumerate(rows[1:], start=2):
        cells = [cell.strip() for cell in row]
        if not any(cells):
            continue
        where = f"{path}, line {number}"
        if len(cells) != len(OVERRIDE_COLUMNS):
            raise Unreadable(f"{where}: {len(cells)} fields where {len(OVERRIDE_COLUMNS)} are wanted")
        kind, when, symbol, other, value, source = cells
        if not source:
            raise Unreadable(f"{where}: a row names its source")
        if kind == "index":
            day, row = _owner_index(when, symbol, other, value, where)
            if day in index:
                raise Unreadable(f"{where}: a second index row for {day}")
            index[day] = row
            continue
        if kind == "paid":
            key, price = _owner_paid(when, symbol, other, value, where)
            if key in paid:
                raise Unreadable(f"{where}: a second price paid for {key[0]} on {key[1]}")
            paid[key] = price
            continue
        if kind == "record":
            record = _owner_record(when, symbol, other, value, where)
            for other_record in records:
                near = abs((record.ex - other_record.ex).days) <= REDATED_WITHIN
                if near and (record.symbol, record.said) == (other_record.symbol, other_record.said):
                    raise Unreadable(
                        f"{where}: a second record of {record.symbol} that says what the one of {other_record.ex} "
                        f"says, within {REDATED_WITHIN} days of it: one record has one date"
                    )
            records.append(record)
            continue
        if not symbol or not other or symbol == other:
            raise Unreadable(f"{where}: a {kind or 'row'} names the new symbol and, under other, the old one")
        if kind == "no_link":
            unlinked.add((other, symbol))
        elif kind == "link":
            try:
                links.append(SymbolChange(other, symbol, date.fromisoformat(when), settled=True))
            except ValueError:
                raise Unreadable(f"{where}: a link needs the date it holds from, as YYYY-MM-DD") from None
        else:
            raise Unreadable(f"{where}: this build does not know the kind {kind!r}")
    return Overrides(tuple(links), frozenset(unlinked), index, paid, tuple(records))


class Identity:
    """Which company each symbol is, session by session, from that session's file and the ones before it.

    ``session`` is called once for each session, in order, with the ISIN of
    every symbol that traded. It reads nothing of a later day, so a store
    that ends sooner names its companies and dates its links as a longer one
    does. A link is in force on the first session on which all it rests on
    has happened (ADR-039, "A company is who it was known to be").

    A row of the list is judged once: on the first session, on or after its
    date, on which its new symbol trades. It makes a link or a note.
    """

    def __init__(self, changes: Iterable[SymbolChange] = (), unlinked: Iterable[tuple[str, str]] = ()) -> None:
        self._to: dict[str, list[SymbolChange]] = {}  # the rows not yet judged, by their new symbol
        for change in sorted(changes, key=lambda change: (change.day, change.old, change.new, change.settled)):
            self._to.setdefault(change.new, []).append(change)
        self._unlinked = frozenset(unlinked)
        self._lives: dict[str, _Life] = {}
        self._moved: set[str] = set()  # symbols whose company has gone on under another
        self._given_up: list[SymbolChange] = []  # the owner's links that cannot hold: two of them want one thing
        self._sessions = 0
        self._companies = 0
        self.links: list[Link] = []
        self.notes: list[Note] = []

    @property
    def companies(self) -> int:
        """How many companies have been given an id, those since taken into another among them."""
        return self._companies

    def company_of(self, symbol: str) -> int | None:
        """The company a symbol is, or last was; ``None`` for one that has not traded in a kept series."""
        life = self._lives.get(symbol)
        return None if life is None else life.company

    def unused(self) -> list[SymbolChange]:
        """The owner's links not in force: the new symbol has not traded with the old one gone, or two rows clash."""
        waiting = [change for rows in self._to.values() for change in rows if change.settled]
        return sorted([*self._given_up, *waiting], key=lambda change: (change.day, change.old, change.new))

    def session(self, day: date, isins: Mapping[str, str]) -> dict[str, int]:
        """The company of each symbol that traded on ``day``, given each one's ISIN, empty where the file has none."""
        number = self._sessions
        claims: dict[str, tuple[LinkKind, str]] = {}
        unsettled: list[str] = []  # symbols that did not trade the session before
        for symbol in sorted(isins):
            life = self._lives.get(symbol)
            if life is not None and symbol not in self._moved and life.last == number - 1:
                if not same_issuer(life.isin, isins[symbol]):
                    self.notes.append(Note(day, "issuer_changed", symbol, f"{life.isin} {isins[symbol]}"))
                life.last, life.isin = number, isins[symbol] or life.isin  # it goes on trading: the same company
                continue
            unsettled.append(symbol)
            claim = self._claim(symbol, isins[symbol], day, number, isins, by_isin=not self._is_back(symbol, isins))
            if claim is not None:
                claims[symbol] = claim
        wanted_by = Counter(old for _, old in claims.values())
        owners = Counter(old for kind, old in claims.values() if kind == "override")
        for symbol in unsettled:
            isin, life, claim = isins[symbol], self._lives.get(symbol), claims.get(symbol)
            # two new symbols, one predecessor: neither takes it, unless the owner gave it to one of them
            if claim is not None and wanted_by[claim[1]] > 1 and (claim[0] != "override" or owners[claim[1]] > 1):
                self.notes.append(Note(day, "contested", symbol, claim[1]))
                self._judged(symbol, day, {claim[1]}, given_up={claim[1]} if claim[0] == "override" else ())
                claim = None
            if claim is not None:
                kind, old = claim
                company = self._lives[old].company
                self._moved.add(old)
                self._moved.discard(symbol)
                self._judged(symbol, day, {old}, met={old})
                self._lives[symbol] = _Life(company, number, number, isin, born=False)
                self.links.append(Link(day, kind, company, old, symbol))
            elif life is not None and self._is_back(symbol, isins):
                life.last, life.isin = number, isin or life.isin  # back after an absence, as the same issuer's
            else:
                if life is not None:  # back under another issuer's ISIN, or after its company moved to another symbol
                    self.notes.append(Note(day, "returned" if symbol in self._moved else "reused", symbol))
                self._companies += 1
                self._moved.discard(symbol)
                self._lives[symbol] = _Life(self._companies, number, number, isin, born=True)
        for symbol in sorted(isins):
            if symbol in self._to:
                self._late(symbol, day, isins)
        self._sessions += 1
        return {symbol: self._lives[symbol].company for symbol in isins}

    def _is_back(self, symbol: str, today: Mapping[str, str]) -> bool:
        """Whether a symbol that has traded before is still its company: not moved on, and no other issuer's ISIN."""
        life = self._lives.get(symbol)
        return life is not None and symbol not in self._moved and same_issuer(life.isin, today[symbol])

    def _due(self, symbol: str, day: date) -> list[SymbolChange]:
        return [change for change in self._to.get(symbol, ()) if change.day <= day]

    def _judged(
        self, symbol: str, day: date, olds: Iterable[str] = (), *, met: Iterable[str] = (), given_up: Iterable[str] = ()
    ) -> None:
        """Take rows to ``symbol`` whose date has come out of those still to judge.

        The list's rows from ``olds`` go: each has made its link or its
        note. An owner's row goes only when its link holds, ``met``, or
        cannot, ``given_up``; until then it waits, and ``unused`` names it.
        """
        gone, held, lost = set(olds), set(met), set(given_up)
        left: list[SymbolChange] = []
        for change in self._to.get(symbol, ()):
            if change.day > day:
                left.append(change)
            elif not change.settled:
                if change.old not in gone:
                    left.append(change)
            elif change.old in lost:
                self._given_up.append(change)
            elif change.old not in held:
                left.append(change)
        if left:
            self._to[symbol] = left
        else:
            self._to.pop(symbol, None)

    def _stopped(self, old: str, new: str, before: int, today: Mapping[str, str], window: int) -> bool:
        """Whether ``old`` may be what ``new`` was: it stopped within ``window`` sessions before, and does not trade."""
        life = self._lives.get(old)
        return (
            life is not None
            and before - window <= life.last < before
            and old != new
            and old not in today
            and old not in self._moved
            and (old, new) not in self._unlinked
        )

    def _free(self, old: str, new: str, today: Mapping[str, str]) -> bool:
        """Whether a link the owner settled can hold today: the old symbol has traded, and does not trade now."""
        return old in self._lives and old != new and old not in today and old not in self._moved

    def _claim(
        self, symbol: str, isin: str, day: date, number: int, today: Mapping[str, str], *, by_isin: bool
    ) -> tuple[LinkKind, str] | None:
        """The one predecessor a symbol has on the first session of a spell, and by which rule.

        A link of the owner's settles it, whatever the rules would say.
        """
        due = self._due(symbol, day)
        owners = sorted({c.old for c in due if c.settled and self._free(c.old, symbol, today)})
        if len(owners) == 1:
            return "override", owners[0]

        def stopped(olds: Iterable[str], window: int) -> list[str]:
            return sorted(old for old in set(olds) if self._stopped(old, symbol, number, today, window))

        found: list[tuple[LinkKind, list[str]]] = [
            ("override", owners),
            ("list", stopped((c.old for c in due if not c.settled), RENAME_WINDOW)),
        ]
        if by_isin and isin:
            issuer = isin[:ISSUER_LENGTH]
            same = [old for old, life in self._lives.items() if life.isin[:ISSUER_LENGTH] == issuer]
            # one ISIN is one share, so a long halt changes nothing; the issuer's part alone names another share
            found.append(("isin", stopped((old for old in same if self._lives[old].isin == isin), RENAME_WINDOW)))
            found.append(("issuer", stopped(same, ISSUER_WINDOW)))
        sure = [(kind, olds[0]) for kind, olds in found if len(olds) == 1]
        if not owners and len({old for _, old in sure}) == 1:
            return sure[0]  # the rules that name one predecessor name the same one: a rule that names two is settled
        if not owners and sure:  # two rules, two predecessors: no link is made, and the owner settles it
            self.notes.append(Note(day, "ambiguous:rules", symbol, " ".join(f"{kind}:{old}" for kind, old in sure)))
        for kind, olds in found:
            if len(olds) > 1:  # two of the owner's rows that clash make no link either, and none of the rules is taken
                self.notes.append(Note(day, f"ambiguous:{kind}", symbol, " ".join(olds)))
        self._judged(symbol, day, found[1][1], given_up=owners)
        return None

    def _late(self, symbol: str, day: date, today: Mapping[str, str]) -> None:
        """Judge the rows whose date has come for a symbol trading today that no link was made for today.

        A row whose date came after the symbol's first session makes the two
        companies one from today, where the old symbol had stopped within the
        250 sessions before that first one. Any other row of the list is
        noted as unmet. A link of the owner's waits for the old symbol to go,
        and then holds whatever the list says.
        """
        new = self._lives[symbol]
        one = {
            c.old for c in self._due(symbol, day) if c.old in self._lives and self._lives[c.old].company == new.company
        }
        self._judged(symbol, day, one, met=one)  # the two are one company already: the row has nothing to add
        due = self._due(symbol, day)
        owners = sorted({c.old for c in due if c.settled and self._free(c.old, symbol, today)})
        listed = sorted(
            {
                c.old
                for c in due
                if not c.settled and new.born and self._stopped(c.old, symbol, new.first, today, RENAME_WINDOW)
            }
        )
        kind: LinkKind = "override" if owners else "list"
        olds = owners or listed
        taken = olds[0] if len(olds) == 1 else None
        if len(olds) > 1:
            self.notes.append(Note(day, f"ambiguous:{kind}", symbol, " ".join(olds)))
        for change in due:
            passed_over = change.old != taken and not (kind == "list" and change.old in olds)
            if not change.settled and passed_over and change.old in self._lives:
                self.notes.append(Note(day, "list_unmet", symbol, change.old))
        self._judged(
            symbol,
            day,
            {change.old for change in due if not change.settled},
            met={taken} if taken is not None else (),
            given_up=owners if len(owners) > 1 else (),
        )
        if taken is None:
            return
        keeps, goes = self._lives[taken].company, new.company
        for life in self._lives.values():
            if life.company == goes:
                life.company = keeps
        self.links.append(Link(day, kind, keeps, taken, symbol, absorbed=goes))
        new.born = False
        self._moved.add(taken)


# ── adjustments need a record ────────────────────────────────────────────────

_NUM = r"(\d+(?:\.\d+)?)"
_TO = r"[^0-9]*?" + _NUM + r"[^0-9]*?TO[^0-9]*?" + _NUM  # "FRM RS 10 TO RS 2", "RS.10/- TO RE.1/-", "100TO1"
_SPLIT = re.compile(r"(?:SPLI?T|SPTL?|SUB-?\s?DIV\w*|FV\s?-?\s?SPL|\bSPL|FVS)" + _TO)
_SPLIT_WORD = re.compile(r"SPLI?T|SPTL?|SUB-?\s?DIV|FV\s?-?\s?SPL|FVS\b")
# The word ends where its letters do: in "CNSLDATNRS10 TO RS1000" the 10 is the old face value, not part of the word.
_CONSOLIDATION = re.compile(r"(?:CONSOL[A-Z]*|CNSL[A-Z]*)" + _TO)  # "CONSOLIDATION-RE1 TO RS10", "CNSLDATNRE1 TO RS10"
_CONSOLIDATION_WORD = re.compile(r"CONSO|CNSL")
_BONUS = re.compile(r"BON(?:US|S)?(?:\s?ISSUE)?\s?[-@:]?\s?(\d+)\s?:\s?(\d+)")
# NSE prints 25 characters, and shortens the word to fit: RIGHTS, RGHTS, RGTS, RIGTS, RHTS, and RH before a ratio.
_RIGHTS_WORD = re.compile(r"RI?GH?TS?|RHTS?|\bRH(?=\d)")
_RIGHTS = re.compile(r"(?:" + _RIGHTS_WORD.pattern + r")\s?[-@:]?\s?(\d+)\s?:\s?(\d+)")
_PREMIUM = re.compile(r"P(?:RE?M\w*?|ERM|RIUM|REUM)\s?R[SE]\.?\s?" + _NUM)
_AT_PAR = re.compile(r"(?:\bAT|@)\s?PAR\b")
# Rights to something other than a fully paid share: the record does not say what a holder's right is worth.
_NOT_A_SHARE = re.compile(r"CCD|NCD|CCPS|NCRPS|WRNT|WARR|DEB|DVR|PARTLY|PRTLY|FULLY")
_SCHEME = re.compile(r"SCH|DE-?MERG|ARRANG|ARRNG|ARNG|AGMT|REDUC|RED[CT]{0,2}N\b|CAP\s?RED|AMALG|RESTRUCT|SPIN")
_RECORD_DATES = (re.compile(r"(\d\d)/(\d\d)/(\d{4})"), re.compile(r"(\d\d)-(\d\d)-(\d{4})"))
_ISO_DATE = re.compile(r"(\d{4})-(\d\d)-(\d\d)")
PURPOSE_WIDTH = 25  # the characters NSE prints of a record's wording
RECORD_TAIL = ["RECORD_DT", "BC_STRT_DT", "BC_END_DT", "EX_DT", "ND_STRT_DT", "ND_END_DT", "PURPOSE"]
COUNT_BAND = 0.20  # the widest daily price band: how far an open may lie from the count factor
REDATED_WITHIN = 60  # days between two ex-dates of one record given a new date
SCHEME_FALL = 10.0  # per cent: how far below the rebased close an open must lie for a replay to pay for a scheme


@dataclass(frozen=True)
class Terms:
    """What a record's wording says of the share. A factor multiplies every earlier price."""

    split: Fraction | None = None  # a split or a consolidation: the new face value over the old
    bonus: Fraction | None = None  # a bonus of a for every b held: b over a + b
    rights: tuple[int, int, Fraction | None] | None = None  # a new for every b held, and the premium where given
    scheme: bool = False  # a scheme, a demerger, a reduction of capital: the record gives no ratio
    unread: str = ""  # what looks like a change of capital and did not read
    cut: bool = False  # the wording fills NSE's 25 characters and ends in the premium: digits may be missing

    @property
    def capital(self) -> bool:
        return self.split is not None or self.bonus is not None or self.rights is not None or self.scheme


def parse_purpose(text: str, *, printed: bool = True) -> Terms:
    """Read a record's wording in any of the ways NSE has written it.

    NSE prints 25 characters and cuts the rest. A ratio cut short is caught
    at the open, where the count factor is tested. A premium has no test:
    one that ends where the field ends is not taken, as "PREM  RS 4" was
    printed for a premium of Rs 45. ``printed`` is false for a wording the
    owner wrote: nothing cut it.
    """
    filled = printed and len(text.strip()) >= PURPOSE_WIDTH
    text = " ".join(text.upper().split())
    unread: list[str] = []
    split = bonus = None
    rights: tuple[int, int, Fraction | None] | None = None
    scheme = bool(_SCHEME.search(text))
    cut = False

    parted, joined = _SPLIT.search(text), _CONSOLIDATION.search(text)
    if parted and not joined:
        old, new = Fraction(parted.group(1)), Fraction(parted.group(2))
        split = new / old if 0 < new < old else None
    elif joined:
        old, new = Fraction(joined.group(1)), Fraction(joined.group(2))
        split = new / old if 0 < old < new and not parted else None
    if split is None and (parted or _SPLIT_WORD.search(text)):
        unread.append("split")
    elif split is None and (joined or (_CONSOLIDATION_WORD.search(text) and not scheme)):
        unread.append("consolidation")
    elif split is None and re.search(r"\bFV\b|FACE", text) and not scheme:
        unread.append("face value")

    match = _BONUS.search(text)
    if match and int(match.group(1)) > 0 and int(match.group(2)) > 0:
        new, held = int(match.group(1)), int(match.group(2))
        bonus = Fraction(held, new + held)
    elif "BON" in text and not scheme:  # a bonus of debentures or of another class of share, or a ratio cut short
        unread.append("bonus")

    match = _RIGHTS.search(text)
    if match and int(match.group(1)) > 0 and int(match.group(2)) > 0 and not _NOT_A_SHARE.search(text):
        premium = _PREMIUM.search(text, match.end())
        cut = premium is not None and filled and premium.end() == len(text)
        paid = None
        if premium and not cut:
            paid = Fraction(premium.group(1))
        elif not premium and _AT_PAR.search(text, match.end()):
            paid = Fraction(0)
        rights = (int(match.group(1)), int(match.group(2)), paid)
    elif _RIGHTS_WORD.search(text):
        unread.append("rights")
    return Terms(split, bonus, rights, scheme, "+".join(unread), cut)


@dataclass(frozen=True)
class RecordRow:
    """One record of a bundle's corporate-action file: a symbol, the ex-date where it reads, the wording.

    NSE gives some records a record date and no ex-date: a share suspended
    for a consolidation or a reduction of capital, to trade again in its
    new form. ``recorded`` is that date, or the first day of the book
    closure, kept for a record with no ex-date so that the owner can settle it.
    ``record_date`` is the record date alone: a record of a split, a
    consolidation or a bonus is dated by it where NSE gives no ex-date.
    """

    symbol: str
    ex: date | None
    purpose: str
    terms: Terms
    recorded: date | None = None
    record_date: date | None = None


def _record_date(text: str) -> date | None:
    """The file's date in each of the three ways NSE has written it: 14/01/2010, 05-05-2016, 2026-12-24."""
    text = text.strip()
    try:
        for pattern in _RECORD_DATES:
            if found := pattern.fullmatch(text):
                return date(int(found.group(3)), int(found.group(2)), int(found.group(1)))
        if found := _ISO_DATE.fullmatch(text):
            return date(int(found.group(1)), int(found.group(2)), int(found.group(3)))
    except ValueError:
        return None
    return None


def kept_records(rows: Sequence[Sequence[str]], where: str) -> Iterator[tuple[Sequence[str], str, Terms]]:
    """Each row of a corporate-action file under a kept series: the row, its wording, and what the wording says."""
    header = [cell.strip().upper() for cell in rows[0]] if rows else []
    if header[:2] != ["SERIES", "SYMBOL"] or header[-7:] != RECORD_TAIL:
        raise Unreadable(f"{where}: the header of its corporate-action file is not one")
    for row in rows[1:]:
        if len(row) < len(header):
            if any(cell.strip() for cell in row):
                raise Unreadable(f"{where}: a row of {len(row)} cells in its corporate-action file")
            continue
        if row[0].strip() in KEPT_SERIES:
            yield row, " ".join(row[-1].upper().split()), parse_purpose(row[-1])


def read_record_rows(rows: Sequence[Sequence[str]], where: str) -> list[RecordRow]:
    """The rows of a corporate-action file that say something of a share's capital, each wording once.

    Only rows of a kept series are read: NSE repeats a record for every
    series of the symbol, and no record of a company stands only under
    another. A row with more fields than the header has a comma in its name;
    the date and the wording are counted from the end.
    """
    out: dict[tuple[str, date | None, str], RecordRow] = {}
    for row, purpose, terms in kept_records(rows, where):
        if terms.capital or terms.unread:
            symbol, ex = row[1].strip(), _record_date(row[-4])
            record_date = None if ex else _record_date(row[-7])
            recorded = None if ex else record_date or _record_date(row[-6])
            out.setdefault((symbol, ex, purpose), RecordRow(symbol, ex, purpose, terms, recorded, record_date))
    return [out[key] for key in sorted(out, key=lambda key: (key[0], key[1] or date.min, key[2]))]


def read_records(path: Path, day: date | None = None) -> list[RecordRow] | None:
    """The capital records of a bundle; ``None`` where its corporate-action file is missing or empty.

    A bundle with no such file is not one that says "no records": that is
    ``Unreadable``. NSE's own file of 2022-01-10 is empty, and that is told
    apart from a file with a header and no record of a kept series.
    """
    rows = _member(path, "bc", day)
    if rows is None:
        raise Unreadable(f"{path.name} has no corporate-action file")
    return read_record_rows(rows, path.name) if rows else None


def read_face_values(path: Path, day: date | None = None) -> dict[str, Fraction]:
    """Each symbol's face value from a bundle's market-capitalisation file; empty where the bundle has none."""
    rows = _member(path, "mcap", day)
    if not rows:
        return {}
    header = [cell.strip().lower() for cell in rows[0]]
    if "symbol" not in header or "face value(rs.)" not in header:
        raise Unreadable(f"{path.name}: the header of its market-capitalisation file is not one")
    symbol, face = header.index("symbol"), header.index("face value(rs.)")
    series = header.index("series") if "series" in header else None
    out: dict[str, Fraction] = {}
    for row in rows[1:]:
        if len(row) <= max(symbol, face) or (series is not None and row[series].strip() not in KEPT_SERIES):
            continue
        try:
            value = Fraction(row[face].strip())
        except (ValueError, ZeroDivisionError):
            continue
        if value > 0:
            out[row[symbol].strip()] = value
    return out


def count_test(ratio: float, factor: float, *, scheme: bool = False) -> bool:
    """Whether a session's open over the last close shows the count factor.

    It must lie within 20% of the factor, and nearer to the factor than to
    1, by difference. Where a scheme record shares the session the open
    holds the scheme's fall as well, and only an open too high fails.
    """
    nearer_one = abs(ratio - 1) <= abs(ratio - factor)
    high = ratio > factor * (1 + COUNT_BAND) or (factor < 1 and ratio > factor and nearer_one)
    low = ratio < factor * (1 - COUNT_BAND) or (factor > 1 and ratio < factor and nearer_one)
    return not high and (scheme or not low)


def rights_at(new: int, held: int, paid: float, base: float) -> float | None:
    """What an offer of ``new`` shares for every ``held``, at ``paid`` each, makes of every earlier price.

    ``base`` is the last close on the session's share count. A share offered
    at or above it gives nothing, and the answer is ``None``.
    """
    if paid < base:
        return (held * base + new * paid) / ((new + held) * base)
    return None


ActionStatus = Literal[
    "ok", "wording", "conflict", "count_test", "no_premium", "premium_cut", "no_face_value", "no_open"
]
NoteKind = Literal[
    "unread", "no_ex_date", "late", "repeat", "withdrawn", "overridden", "not_traded", "first_session", "no_records"
]
# What a wording that did not read looked like, by the kind of change the owner's record would settle.
_UNREAD_KIND = {"split": "split", "consolidation": "split", "face value": "split", "bonus": "bonus", "rights": "rights"}
Said = tuple[Fraction | None, Fraction | None, tuple[int, int, Fraction | None] | None, bool, str]


@dataclass(frozen=True)
class Record:
    """A record with the date of the first bundle that carried it.

    ``owner`` marks a row of the owner's table. It is held from the first
    session, so it is never late, and it stands over NSE's records: over
    another ratio of its kind on its session, and over a record that says
    the same, for its date or another. It takes effect on its date and on
    no later session, and is put to the count test as any other.

    ``by_record_date`` marks a record NSE gave a record date and no
    ex-date: ``ex`` is then that record date. Only a record of a split, a
    consolidation or a bonus is taken so, since the open tests it. NSE's
    record of the same under an ex-date stands in its place.
    """

    published: date
    symbol: str
    ex: date
    purpose: str
    terms: Terms
    owner: bool = False
    by_record_date: bool = False

    @property
    def said(self) -> Said:
        """What it says, apart from its date: two records that say the same are one, whatever the wording."""
        return (self.terms.split, self.terms.bonus, self.terms.rights, self.terms.scheme, self.terms.unread)


def _said[T](records: Iterable[Record], of: Callable[[Terms], T | None]) -> set[T]:
    """What records say of one kind of change: the owner's word alone, where the owner has given one."""
    given = [(of(record.terms), record.owner) for record in records]
    owned = {value for value, owner in given if owner and value is not None}
    return owned or {value for value, _ in given if value is not None}


@dataclass(frozen=True)
class Action:
    """The records of one company that took effect on one session, and what its open showed.

    Nothing of an action is applied unless ``status`` is ``ok``. ``scheme``
    is the open over the last close after the other factors, whatever its
    size: a replay decides how large a fall it pays for.
    """

    session: date
    company: int
    symbol: str
    status: ActionStatus
    count: Fraction | None  # the split or consolidation ratio times the bonus ratio
    rights: float | None
    scheme: float | None
    open: float
    last_close: float
    last_session: date
    paid: Fraction | None  # the price paid for a rights share: the premium and the face value
    records: tuple[Record, ...]
    owner_paid: bool = False  # the price paid is a row of the owner's table, whatever the record gives

    @property
    def ex(self) -> date:
        """The earliest ex-date among its records: the session is later where the company did not trade on it."""
        return min(record.ex for record in self.records)


def _no_ex_date(day: date, record: Record) -> RecordNote:
    """The note of a record with no ex-date that makes no action, with its record date."""
    return RecordNote(day, "no_ex_date", record.symbol, None, record.purpose, record.ex.isoformat())


def _count_alone(terms: Terms) -> bool:
    """Whether a wording gives a split, a consolidation or a bonus and nothing else: all of it is tested at the open."""
    counted = terms.split is not None or terms.bonus is not None
    return counted and terms.rights is None and not terms.scheme and not terms.unread


@dataclass(frozen=True)
class RecordNote:
    """A record that made no action, dated by the session that settled it."""

    day: date
    what: NoteKind
    symbol: str
    ex: date | None
    purpose: str
    other: str = ""


@dataclass
class _Held:
    record: Record
    state: Literal["waiting", "applied", "unresolved", "withdrawn"] = "waiting"


class Actions:
    """The records of the bundles, each brought to the session on which it takes effect.

    For each session, in order: ``merge`` for a link that joined two
    companies, ``session`` with the day's rows, then ``publish`` with the
    day's bundle. A record is used when a bundle dated before its session
    carried it, so the day's own bundle is taken in after the day's actions.
    Nothing of a later day is read (ADR-039, "Adjustments need a record").

    A record names a symbol. Which company that is, is asked on each session
    and not when the record is published: by its ex-date the company may
    trade under another symbol, or the symbol may not have traded yet.

    ``owned`` are the owner's records, held from the first session. One
    takes effect at the open of the session of its date, where its company
    trades that day, and is tested there. The owner has checked the date:
    a row whose company does not trade on it makes no action on a later
    session, where nothing would test a rights issue or a scheme.
    """

    def __init__(self, paid: Mapping[tuple[str, date], Fraction] | None = None, owned: Iterable[Record] = ()) -> None:
        self._held: list[_Held] = [_Held(record) for record in owned]
        self._seen: set[tuple[str, date | None, str, bool]] = set()  # each record as NSE worded and dated it
        # and by what it says: another wording counts once. True while only a record with no ex-date has said it.
        self._told: dict[tuple[str, date, Said], bool] = {}
        self._last: dict[int, tuple[date, float]] = {}  # each company's last session and its close
        self._face: dict[str, Fraction] = {}
        self._paid = dict(paid or {})  # the owner's price for a rights share, by symbol and ex-date
        self._priced: set[tuple[str, date]] = set()  # those of them that have met their record
        self.actions: list[Action] = []
        self.notes: list[RecordNote] = []

    def waiting(self) -> list[Record]:
        """The records whose company has not traded on or after the ex-date, as far as the files go."""
        held = [held.record for held in self._held if held.state == "waiting"]
        return sorted(held, key=lambda record: (record.ex, record.symbol, record.purpose))

    def idle(self) -> list[Record]:
        """The owner's records that have made no action: the company did not trade on the date, or first traded then."""
        acted = {record for action in self.actions for record in action.records if record.owner}
        idle = [held.record for held in self._held if held.record.owner and held.record not in acted]
        return sorted(idle, key=lambda record: (record.ex, record.symbol, record.purpose))

    def unpriced(self) -> list[tuple[str, date]]:
        """The owner's prices that have met no rights record: none of that ex-date has taken effect for the company."""
        return sorted(set(self._paid) - self._priced, key=lambda key: (key[1], key[0]))

    def _owner_price(
        self, company: int, records: Iterable[Record], company_of: Callable[[str], int | None]
    ) -> Fraction | None:
        """The owner's price for the rights record of this company that takes effect today, where there is one.

        A row is matched as a record is: by the company its symbol is on the
        session, and by the record's ex-date. Two rows that give one company
        two prices give none.
        """
        dates = {record.ex for record in records if record.terms.rights is not None}
        rows = [key for key in self._paid if key[1] in dates and company_of(key[0]) == company]
        prices = {self._paid[key] for key in rows}
        if len(prices) != 1:
            return None
        self._priced.update(rows)
        return prices.pop()

    def merge(self, goes: int, keeps: int) -> None:
        """Two companies are one from today: the last close of the one taken in is the other's."""
        if goes in self._last:
            gone = self._last.pop(goes)
            self._last[keeps] = max(self._last.get(keeps, gone), gone)

    def session(self, day: date, rows: Mapping[int, PriceRow], company_of: Callable[[str], int | None]) -> None:
        """Establish at the open each action whose company trades today, then keep each company's close."""
        due: dict[int, list[_Held]] = {}
        for held in self._held:
            if held.state != "waiting":
                continue
            record = held.record
            if record.owner and record.ex < day:  # its date has passed, and its company did not trade on it
                held.state = "unresolved"
                self.notes.append(RecordNote(day, "not_traded", record.symbol, record.ex, record.purpose))
                continue
            company = company_of(record.symbol)
            if company is not None and company in rows and record.ex <= day:  # the owner's: on its date alone
                due.setdefault(company, []).append(held)
        for company in sorted(due):
            records = sorted((held.record for held in due[company]), key=lambda r: (r.ex, r.published, r.purpose))
            last = self._last.get(company)
            if last is None:  # the company's first session: no earlier candle, and no holder, for it to change
                self.notes.extend(RecordNote(day, "first_session", r.symbol, r.ex, r.purpose) for r in records)
                status = "unresolved"
            else:
                price = self._owner_price(company, records, company_of)
                action = self._establish(day, company, rows[company], last, records, price)
                self.actions.append(action)
                status = "applied" if action.status == "ok" else "unresolved"
            for held in due[company]:
                held.state = status
        for company, row in rows.items():
            self._last[company] = (day, row.close)

    def _establish(
        self,
        day: date,
        company: int,
        row: PriceRow,
        last: tuple[date, float],
        records: list[Record],
        price: Fraction | None = None,
    ) -> Action:
        splits = _said(records, lambda terms: terms.split)
        bonuses = _said(records, lambda terms: terms.bonus)
        rights = _said(records, lambda terms: terms.rights)
        # A wording of NSE's that did not read holds the action open, unless the owner's record says that kind.
        settled = {
            kind
            for record in records
            if record.owner
            for kind, value in (
                ("split", record.terms.split),
                ("bonus", record.terms.bonus),
                ("rights", record.terms.rights),
            )
            if value is not None
        }
        unread = {_UNREAD_KIND[part] for record in records for part in record.terms.unread.split("+") if part}
        # With the owner's price paid, two records that differ in their premium alone are one offer.
        offers = {(new, held) for new, held, _ in rights} if price is not None else rights
        scheme = any(record.terms.scheme for record in records)
        # A record dated by its record date rests on the open alone: a scheme beside it excuses no part of the test.
        allowed = scheme and not any(record.by_record_date for record in records)
        count: Fraction | None = None
        if (splits or bonuses) and len(splits) < 2 and len(bonuses) < 2:
            count = Fraction(1)
            for factor in (*splits, *bonuses):
                count *= factor
        status: ActionStatus = "ok"
        if row.open <= 0:
            status = "no_open"
        elif unread - settled:
            status = "wording"
        elif len(splits) > 1 or len(bonuses) > 1 or len(offers) > 1:
            status = "conflict"
        elif count is not None and not count_test(row.open / last[1], float(count), scheme=allowed):
            status = "count_test"
        base = last[1] * float(count or 1)  # the last close on the new count
        rights_factor = paid = scheme_factor = None
        if len(offers) == 1 and status == "ok":
            new, held, premium = next(iter(rights))
            # A split on the same session changes the face value, and no bundle before it gives the new one.
            face = None if splits else self._face.get(row.symbol)
            if price is not None:  # the owner's, from a source: it stands whatever the record and the bundle give
                paid = price
            elif premium is None:
                status = "premium_cut" if any(record.terms.cut for record in records) else "no_premium"
            elif face is None:
                status = "no_face_value"
            else:
                paid = premium + face
            if paid is not None:  # a share offered at or above the market gives nothing
                rights_factor = rights_at(new, held, float(paid), base)
        if scheme and row.open > 0:
            scheme_factor = row.open / (base * (rights_factor or 1.0))
        return Action(
            session=day,
            company=company,
            symbol=row.symbol,
            status=status,
            count=count,
            rights=rights_factor,
            scheme=scheme_factor,
            open=row.open,
            last_close=last[1],
            last_session=last[0],
            paid=paid,
            records=tuple(records),
            owner_paid=paid is not None and price is not None,
        )

    def publish(
        self,
        day: date,
        rows: Iterable[RecordRow] | None,
        company_of: Callable[[str], int | None],
        faces: Mapping[str, Fraction] | None = None,
    ) -> None:
        """Take in the session's bundle: each record not seen before is first published today.

        ``rows`` is ``None`` where the bundle's file was empty: a record
        NSE published that day is then first seen a session late, and the
        day is noted so that one can be traced to it.
        """
        if rows is None:
            self.notes.append(RecordNote(day, "no_records", "", None, ""))
        for row in rows or ():
            when = row.ex
            if when is None and _count_alone(row.terms):  # no ex-date: the record date, for what the open tests
                when = row.record_date
            key = (row.symbol, when, row.purpose, row.ex is None)
            if key in self._seen:
                continue
            self._seen.add(key)
            if when is None:
                recorded = "" if row.recorded is None else row.recorded.isoformat()
                self.notes.append(RecordNote(day, "no_ex_date", row.symbol, None, row.purpose, recorded))
            elif not row.terms.capital:
                self.notes.append(RecordNote(day, "unread", row.symbol, when, row.purpose, row.terms.unread))
            else:
                record = Record(day, row.symbol, when, row.purpose, row.terms, by_record_date=row.ex is None)
                told = (row.symbol, when, record.said)
                if told not in self._told:
                    self._told[told] = record.by_record_date
                    self._take(record, company_of)
                elif record.by_record_date and not self._told[told]:  # NSE dated the same itself, on that day
                    self.notes.append(_no_ex_date(day, record))
                elif self._told[told] and not record.by_record_date:
                    self._told[told] = False
                    self._dated(record, company_of)
        self._face.update(faces or {})

    def _dated(self, record: Record, company_of: Callable[[str], int | None]) -> None:
        """NSE gives as an ex-date the day a record was dated by as its record date: the record is NSE's from here.

        One that waits is NSE's from now on, and the one with no ex-date is
        noted as any other. One that has made its action keeps it. One that
        was set aside leaves this record to be taken as any record is.
        """
        told = (record.symbol, record.ex, record.said)
        undated = [
            held
            for held in self._held
            if held.record.by_record_date and (held.record.symbol, held.record.ex, held.record.said) == told
        ]
        waiting = [held for held in undated if held.state == "waiting"]
        for held in waiting:
            self.notes.append(_no_ex_date(record.published, held.record))
            held.record = record
        if not waiting and all(held.state == "withdrawn" for held in undated):
            noted = len(self.notes)
            self._take(record, company_of)  # the record with no ex-date may have left the same note: once is enough
            self.notes[noted:] = [note for note in self.notes[noted:] if note not in self.notes[:noted]]

    def _take(self, record: Record, company_of: Callable[[str], int | None]) -> None:
        """A record first published today: one given a new date, one that came too late, or one to wait for."""
        company = company_of(record.symbol)

        def same_company(symbol: str) -> bool:
            return symbol == record.symbol or (company is not None and company_of(symbol) == company)

        mine = [
            held.record
            for held in self._held
            if held.record.owner
            and held.record.said == record.said
            and abs((held.record.ex - record.ex).days) <= REDATED_WITHIN
            and same_company(held.record.symbol)
        ]
        if mine:  # the owner's record says the same: it stands, and this one makes no action of its own
            true = str(min(owned.ex for owned in mine))
            self.notes.append(
                RecordNote(record.published, "overridden", record.symbol, record.ex, record.purpose, true)
            )
            return

        def before(other: Record) -> bool:
            """Published before this one. In one bundle, a record with an ex-date and one without count as before."""
            if other.published != record.published:
                return other.published < record.published
            return other.by_record_date != record.by_record_date

        twins = [
            held
            for held in self._held
            if held.record.said == record.said
            and before(held.record)
            and held.record.ex != record.ex
            and abs((held.record.ex - record.ex).days) <= REDATED_WITHIN
            and same_company(held.record.symbol)
        ]
        applied = [held.record.ex for held in twins if held.state == "applied"]
        if applied:  # the same thing again, after it took effect
            note = RecordNote(record.published, "repeat", record.symbol, record.ex, record.purpose, str(min(applied)))
            self.notes.append(note)
            return
        waiting = [held for held in twins if held.state == "waiting"]
        if record.by_record_date and not all(held.record.by_record_date for held in waiting):
            self.notes.append(_no_ex_date(record.published, record))  # NSE's record under an ex-date stands
            return
        for held in waiting:
            held.state = "withdrawn"
            old = held.record
            if old.by_record_date and not record.by_record_date:  # NSE's record under an ex-date stands
                note = _no_ex_date(record.published, old)
            else:  # the record has a new date: the one published later stands
                note = RecordNote(record.published, "withdrawn", old.symbol, old.ex, old.purpose, str(record.ex))
            self.notes.append(note)
        last = self._last.get(company) if company is not None else None
        if last is not None and last[0] >= record.ex:  # its company has traded on or after the ex-date already
            self.notes.append(RecordNote(record.published, "late", record.symbol, record.ex, record.purpose))
            return
        self._held.append(_Held(record))


# ── the store ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Built:
    """What ``build`` found: the calendar, and whether it wrote the store or refused the range."""

    coverage: list[CoverageRow]
    refused: list[CoverageRow]  # the days that are neither a session nor a holiday
    written: bool
    companies: int = 0  # ids given, those a later link took into another company among them
    links: tuple[Link, ...] = ()
    notes: tuple[Note, ...] = ()
    unused: tuple[SymbolChange, ...] = ()  # the owner's links that never came into force
    unused_index: tuple[CoverageRow, ...] = ()  # the days of the range whose index row of the owner's was not used
    actions: tuple[Action, ...] = ()
    record_notes: tuple[RecordNote, ...] = ()
    waiting: tuple[Record, ...] = ()  # records whose company has not traded on or after the ex-date
    candles: int = 0  # the rows of the candle files: one for each company on each session it traded
    # the owner's prices paid, dated in the range, that met no rights record: its symbol and its ex-date
    unused_paid: tuple[tuple[str, date], ...] = ()
    # the owner's records, dated in the range, that made no action: no trade that day, or the company's first
    unused_records: tuple[Record, ...] = ()
    manifest: str = ""  # the digest of the manifest of the store it wrote: what a result names its store by

    @property
    def sessions(self) -> int:
        return sum(1 for row in self.coverage if row.state == "session")

    @property
    def whole_to(self) -> date | None:
        """The last day before the first gap: a range ending here is not refused. ``None`` when the first day is one."""
        if not self.refused:
            return self.coverage[-1].day if self.coverage else None
        first = self.refused[0].day
        return first - timedelta(days=1) if first > self.coverage[0].day else None


def _price(value: float) -> str:
    """A price to the paisa, as every file prints it; in full, should one ever carry more than two decimals."""
    text = f"{value:.2f}"
    return text if float(text) == value else repr(value)


def _cell(text: str) -> str:
    """One cell as ``csv`` writes it: in quotes where it holds a comma, a quote or a line break."""
    out = io.StringIO()
    csv.writer(out, lineterminator="").writerow([text])
    return out.getvalue()


class Candles:
    """Each company's candles as the exchange printed them, a row a session and no price adjusted.

    A row stands under the id its symbol had on that session, as a spell of
    ``companies.csv`` does. So a file only ever grows at its end, and a store
    that ends sooner holds the start of each file of a longer one. Where a
    link takes one id into another, the rows before the link's date stay
    under the id taken in: the reader joins the two from that date.
    """

    def __init__(self) -> None:
        self._lines: dict[int, bytearray] = {}
        self._symbols: dict[str, str] = {}  # each symbol as its cell is written
        self.rows = 0

    def session(self, day: date, rows: Mapping[int, PriceRow]) -> None:
        """Add the row each company traded on ``day``."""
        stamp = day.isoformat()
        for company, row in rows.items():
            symbol = self._symbols.get(row.symbol)
            if symbol is None:
                symbol = self._symbols[row.symbol] = _cell(row.symbol)
            prices = f"{_price(row.open)},{_price(row.high)},{_price(row.low)},{_price(row.close)}"
            line = f"{stamp},{prices},{row.volume},{symbol},{row.series}\n"
            self._lines.setdefault(company, bytearray()).extend(line.encode())
        self.rows += len(rows)

    def write(self, directory: Path) -> None:
        """``candles/<id>.csv`` for every id that has traded."""
        directory.mkdir(parents=True, exist_ok=True)
        head = (",".join(CANDLE_COLUMNS) + "\n").encode()
        for company, lines in self._lines.items():
            (directory / f"{company}.csv").write_bytes(head + lines)


def digest_of(path: Path) -> str:
    """The SHA-256 of a file's bytes, in hex."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass(frozen=True)
class MadeFrom:
    """The digest of each table a build was given, taken as the table was read; ``None`` where it was given none."""

    funds_before_isin: str | None = None
    overrides: str | None = None
    symbol_changes: str | None = None


def write_manifest(store: Path, made_from: MadeFrom) -> str:
    """``manifest.json``: the builder's version, the tables it was given and each file of the store, by digest.

    Returns the digest of the manifest itself, which is what names the store:
    change one candle and it changes. Nothing in the file differs between two
    builds of the same files: it holds no time and no path of this machine.
    """
    files = sorted(path for path in store.rglob("*") if path.is_file() and path.name != MANIFEST_FILE)
    manifest = {
        "builder": BUILDER_VERSION,
        "tables": asdict(made_from),
        "files": {path.relative_to(store).as_posix(): digest_of(path) for path in files},
    }
    written = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    (store / MANIFEST_FILE).write_bytes(written)
    return hashlib.sha256(written).hexdigest()


def write_index(path: Path, rows: Iterable[tuple[date, IndexRow]]) -> None:
    """``index.csv``: the NIFTY 50's four prices for each session as the bundle printed them, and its name that day."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(INDEX_COLUMNS)
        for day, row in sorted(rows, key=lambda pair: pair[0]):
            writer.writerow(
                [day.isoformat(), *(f"{value:.2f}" for value in (row.open, row.high, row.low, row.close)), row.name]
            )


def write_companies(path: Path, spells: Mapping[tuple[int, str, str], tuple[date, date]]) -> None:
    """``companies.csv``: each symbol and series a company traded under, with its first and last session as that."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(COMPANY_COLUMNS)
        for (company, symbol, series), (first, last) in sorted(spells.items(), key=lambda item: (item[0][0], item[1])):
            writer.writerow([company, symbol, series, first.isoformat(), last.isoformat()])


def write_links(path: Path, links: Iterable[Link]) -> None:
    """``links.csv``: each link in the order it came into force. A store that ends sooner holds the same first rows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(LINK_COLUMNS)
        for link in links:
            taken = "" if link.absorbed is None else link.absorbed
            writer.writerow([link.day.isoformat(), link.kind, link.company, link.old, link.new, taken])


def write_notes(path: Path, notes: Iterable[Note]) -> None:
    """``link-notes.csv``: what the rules could not settle or may have got wrong, for the owner to read."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(NOTE_COLUMNS)
        for note in notes:
            writer.writerow([note.day.isoformat(), note.what, note.symbol, note.other])


def _decimal(value: float | None) -> str:
    return "" if value is None else f"{value:.10g}"


def _first_in(record: Record) -> str:
    """The date of the first bundle that carried a record; ``owner`` for a row of the owner's table.

    ``record date`` after it marks a record NSE gave no ex-date: its date is its record date.
    """
    if record.owner:
        return "owner"
    return f"{record.published} record date" if record.by_record_date else record.published.isoformat()


def _read_from(action: Action) -> list[str]:
    """What an action was read from: each record with its ex-date and the date of the first bundle that had it.

    The owner's price paid is written after them, in the same form, with
    ``owner`` where a record's first bundle goes.
    """
    said = [f"{record.ex} {record.purpose} ({_first_in(record)})" for record in action.records]
    if action.owner_paid and action.paid is not None:
        ex = min(record.ex for record in action.records if record.terms.rights is not None)
        said.append(f"{ex} PRICE PAID {_decimal(float(action.paid))} (owner)")
    return said


def write_factors(path: Path, actions: Iterable[Action]) -> None:
    """``factors.csv``: each action in the order it took effect, with what it was read from and tested on.

    The count factor is written as a fraction, 1/5 or 2/3: a holding is
    divided by it and rounded down, and a rounded decimal would lose a share.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(FACTOR_COLUMNS)
        for action in actions:
            writer.writerow(
                [
                    action.session.isoformat(),
                    action.ex.isoformat(),
                    action.company,
                    action.symbol,
                    action.status,
                    "" if action.count is None else f"{action.count.numerator}/{action.count.denominator}",
                    _decimal(action.rights),
                    _decimal(action.scheme),
                    _decimal(action.open),
                    _decimal(action.last_close),
                    action.last_session.isoformat(),
                    "" if action.paid is None else _decimal(float(action.paid)),
                    " | ".join(_read_from(action)),
                ]
            )


def write_record_notes(path: Path, notes: Iterable[RecordNote]) -> None:
    """``record-notes.csv``: the records that made no action, and why, in the order the bundles settled them."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(RECORD_NOTE_COLUMNS)
        for note in notes:
            ex = "" if note.ex is None else note.ex.isoformat()
            writer.writerow([note.day.isoformat(), note.what, note.symbol, ex, note.purpose, note.other])


def write_waiting(path: Path, records: Iterable[Record]) -> None:
    """``records-waiting.csv``: the records still to take effect when the files end. A longer store holds fewer."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(WAITING_COLUMNS)
        for record in records:
            writer.writerow([record.ex.isoformat(), record.symbol, record.purpose, _first_in(record)])


def build(
    files_dir: Path,
    start: date,
    end: date,
    *,
    funds_before_isin: frozenset[str],
    changes: Iterable[SymbolChange] = (),
    overrides: Overrides | None = None,
    made_from: MadeFrom | None = None,
    allow_gaps: bool = False,
) -> Built:
    """Read the files of ``start`` to ``end`` into the store under ``files_dir``.

    The store is written only when every day is a session or a holiday, or
    ``allow_gaps`` says to go ahead. It is written whole to a directory of its
    own and renamed, so no file of an earlier build stays among a later one's.
    A build that refuses leaves the store as it was and writes its calendar
    beside it, as ``coverage-refused.csv``, so that the refusal can be read.

    ``made_from`` holds the digests of the tables the caller read
    ``funds_before_isin``, ``changes`` and ``overrides`` from. They go into
    the manifest as given: this function reads no table itself.
    """
    log = read_log(files_dir / LOG_FILE)
    settled = overrides or Overrides()
    identity = Identity([*changes, *settled.links], settled.unlinked)
    actions = Actions(settled.paid, settled.records)
    candles = Candles()
    coverage: list[CoverageRow] = []
    index: list[tuple[date, IndexRow]] = []
    spells: dict[tuple[int, str, str], tuple[date, date]] = {}
    for day in days_between(start, end):
        found = survey_day(files_dir, day, log, funds_before_isin, settled.index)
        coverage.append(found.coverage)
        if found.coverage.state != "session" or found.index is None:
            continue  # the rules count sessions, and only a session's rows are a company's candles
        index.append((day, found.index))
        linked = len(identity.links)
        company_of = identity.session(day, {share.symbol: share.isin for share in found.shares})
        for link in identity.links[linked:]:
            if link.absorbed is not None:
                actions.merge(link.absorbed, link.company)
        traded = {company_of[share.symbol]: share for share in found.shares}
        if len(traded) != len(found.shares):  # one candle a session is all a company has
            twice = Counter(company_of[share.symbol] for share in found.shares)
            names = sorted(share.symbol for share in found.shares if twice[company_of[share.symbol]] > 1)
            raise RuntimeError(f"{day}: {', '.join(names)} trade as one company on one session")
        actions.session(day, traded, identity.company_of)
        actions.publish(day, found.records, identity.company_of, found.faces)
        candles.session(day, traded)
        for share in found.shares:
            key = (company_of[share.symbol], share.symbol, share.series)
            spells[key] = (spells.get(key, (day, day))[0], day)
    refused = gaps(coverage)
    found_out = Built(
        coverage,
        refused,
        written=False,
        companies=identity.companies,
        links=tuple(identity.links),
        notes=tuple(identity.notes),
        unused=tuple(identity.unused()),
        unused_index=tuple(row for row in coverage if row.day in settled.index and row.bundle != "owner_index"),
        actions=tuple(actions.actions),
        record_notes=tuple(actions.notes),
        waiting=tuple(actions.waiting()),
        candles=candles.rows,
        unused_paid=tuple(key for key in actions.unpriced() if start <= key[1] <= end),
        unused_records=tuple(record for record in actions.idle() if start <= record.ex <= end),
    )
    if refused and not allow_gaps:
        write_coverage(files_dir / REFUSED_FILE, coverage)
        return found_out
    fresh, store = files_dir / BUILDING_DIR, files_dir / STORE_DIR
    if fresh.exists():  # a build that was cut short
        shutil.rmtree(fresh)
    write_coverage(fresh / COVERAGE_FILE, coverage)
    write_index(fresh / INDEX_FILE, index)
    write_companies(fresh / COMPANIES_FILE, spells)
    write_links(fresh / LINKS_FILE, identity.links)
    write_notes(fresh / NOTES_FILE, identity.notes)
    write_factors(fresh / FACTORS_FILE, actions.actions)
    write_record_notes(fresh / RECORD_NOTES_FILE, actions.notes)
    write_waiting(fresh / WAITING_FILE, actions.waiting())
    candles.write(fresh / CANDLES_DIR)
    manifest = write_manifest(fresh, made_from or MadeFrom())  # last, and before the store is put in place
    if store.exists():
        shutil.rmtree(store)
    fresh.replace(store)
    (files_dir / REFUSED_FILE).unlink(missing_ok=True)
    return replace(found_out, written=True, manifest=manifest)


# ── the store, read as of a date ─────────────────────────────────────────────


class NotHeld(LookupError):
    """A question a store cannot answer: a date outside its range, or a company it does not hold on that date."""


@dataclass(frozen=True)
class Candle:
    """One session of one company: as the exchange printed it, or on the share basis of a later date."""

    day: date
    open: float
    high: float
    low: float
    close: float
    volume: float
    symbol: str
    series: str


@dataclass(frozen=True)
class Listing:
    """A company as of a date: its first session, its last by then, and the symbol and series of that last one."""

    company: int
    symbol: str
    series: str
    first: date
    last: date


@dataclass(frozen=True)
class Factor:
    """A row of ``factors.csv`` as it is read back: an action, what was established of it, and what it was tested on."""

    session: date
    company: int
    symbol: str
    status: str
    count: Fraction | None
    rights: float | None
    scheme: float | None
    open: float
    last_close: float
    last_session: date
    paid: float | None = None  # the price paid for a rights share, where one was established
    records: str = ""  # what it was read from, as the builder wrote it


@dataclass(frozen=True)
class Applied:
    """What a replay applies of one action. A factor it has none of, or passes over, is 1."""

    session: date
    company: int
    count: Fraction  # the shares held are divided by it, and so is an earlier volume
    rights: float
    scheme: float

    @property
    def price(self) -> float:
        """What every earlier price is multiplied by."""
        return float(self.count) * self.rights * self.scheme


@dataclass(frozen=True)
class Left:
    """What a company's price carries from a session on, because no record established it (ADR-039).

    ``what`` says which: the status of an action of which nothing was
    applied; ``rise`` for a scheme whose open rose, where shares were
    cancelled and the record does not say how many; ``late`` for a record
    first published on its session or after it; ``unread`` for a wording
    that did not read. ``known`` is the first date a replay can know of it:
    the session, or the day of the bundle that first carried a record that
    came after it.

    ``close`` is the last close before the session, as printed, and
    ``ratio`` the session's open over it. For a rise the ratio is the
    scheme's own: the open over that close after the factors that were
    applied.
    """

    session: date
    known: date
    company: int
    what: str
    close: float
    ratio: float


_LEFT_NOTES = ("late", "unread")  # the records that made no action and whose change the price carries all the same


def _would_give(purpose: str) -> frozenset[str]:
    """Which factors a record's wording is about, read or not: ``count``, ``rights``, ``scheme``."""
    terms = parse_purpose(purpose)
    kinds = {_UNREAD_KIND[part] for part in terms.unread.split("+") if part}
    if terms.split is not None or terms.bonus is not None or kinds & {"split", "bonus"}:
        kinds.add("count")
    if terms.rights is not None:
        kinds.add("rights")
    if terms.scheme:
        kinds.add("scheme")
    return frozenset(kinds - {"split", "bonus"})


def _gave(factor: Factor) -> frozenset[str]:
    """Which factors an established action gave."""
    given = (("count", factor.count), ("rights", factor.rights), ("scheme", factor.scheme))
    return frozenset(kind for kind, value in given if value is not None)


def _a_fall(scheme_fall: float | None) -> None:
    if scheme_fall is not None and not 0 <= scheme_fall < 100:
        raise ValueError(f"a scheme fall is a percentage from 0 up to 100, or None for no scheme: {scheme_fall}")


def applied(factor: Factor, scheme_fall: float | None = SCHEME_FALL) -> Applied | None:
    """What a replay applies of an action of the store; ``None`` where it applies nothing.

    Nothing of an action that is not ``ok``. Of one that is: its count
    factor, its rights factor, and its scheme ratio only where the open fell
    more than ``scheme_fall`` per cent below the rebased close. A smaller
    fall is left in the price and a rise changes nothing: the store keeps the
    ratio for every scheme record, so ``ok`` does not say "apply it".
    ``scheme_fall`` of ``None`` pays for no scheme (ADR-039, "Adjustments
    need a record").
    """
    _a_fall(scheme_fall)
    if factor.status != "ok":
        return None
    paid_for = factor.scheme is not None and scheme_fall is not None and factor.scheme < (100 - scheme_fall) / 100
    made = Applied(
        factor.session,
        factor.company,
        Fraction(1) if factor.count is None else factor.count,
        1.0 if factor.rights is None else factor.rights,
        factor.scheme if paid_for and factor.scheme is not None else 1.0,
    )
    return None if (made.count, made.rights, made.scheme) == (1, 1.0, 1.0) else made


@dataclass
class _Printed:
    """One candle file in columns: the days as ordinals, the prices, and from which row each symbol and series holds."""

    days: array[int] = field(default_factory=lambda: array("l"))
    open: array[float] = field(default_factory=lambda: array("d"))
    high: array[float] = field(default_factory=lambda: array("d"))
    low: array[float] = field(default_factory=lambda: array("d"))
    close: array[float] = field(default_factory=lambda: array("d"))
    volume: array[float] = field(default_factory=lambda: array("d"))
    spells: list[tuple[int, str, str]] = field(default_factory=list)

    def named(self, row: int) -> tuple[str, str]:
        """The symbol and series of a row."""
        _, symbol, series = self.spells[bisect.bisect_right(self.spells, row, key=lambda spell: spell[0]) - 1]
        return symbol, series


_LISTED_TABLES = {
    COMPANIES_FILE: COMPANY_COLUMNS,
    LINKS_FILE: LINK_COLUMNS,
    NOTES_FILE: NOTE_COLUMNS,
    WAITING_FILE: WAITING_COLUMNS,
}


class Store:
    """A store as a replay of a date may read it: nothing of a later day (ADR-039, "Prices as of the replay date").

    Every question names the date it is asked as of. The answer is made from
    the candles, links and actions up to that date and from nothing after
    it, so a store that ends there and one that goes on answer alike. A date
    outside the store's range is refused: past its end a longer store would
    know more.

    Candles come on the asking date's share basis. An earlier candle's
    prices are multiplied by the factors of the actions that took effect
    after it, up to the date; its volume is divided by their count factors
    alone. A candle of the date itself is as printed.

    A company that a link took into another is, from the link's date, part
    of that other: one series of candles, and each one's actions scale the
    earlier candles of both. Before that date they are two companies.

    Each file is checked against the manifest as it is read, so the store's
    name stands for what was read.
    """

    def __init__(self, directory: Path, *, scheme_fall: float | None = SCHEME_FALL) -> None:
        _a_fall(scheme_fall)
        self._directory = Path(directory)
        path = self._directory / MANIFEST_FILE
        try:
            body = path.read_bytes()
            manifest = json.loads(body)
            builder, self._digests = manifest["builder"], dict(manifest["files"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise Unreadable(f"{path} is not a store's manifest: {brief(exc)}") from None
        if builder != BUILDER_VERSION:
            raise Unreadable(
                f"{self._directory} was built by builder {builder} and this reader reads {BUILDER_VERSION}: build again"
            )
        self.name = hashlib.sha256(body).hexdigest()  # what a result names its store by
        self.scheme_fall = scheme_fall

        try:
            calendar = [
                coverage_row(_iso(raw["day"], COVERAGE_FILE), _PRICE_FOUND[raw["price"]], _BUNDLE_FOUND[raw["bundle"]])
                for raw in self._table(COVERAGE_FILE, COVERAGE_COLUMNS)
            ]
        except KeyError as exc:
            raise Unreadable(
                f"{self._directory / COVERAGE_FILE}: {exc.args[0]!r} is not what a file was found as"
            ) from None
        if not calendar:
            raise Unreadable(f"{self._directory / COVERAGE_FILE} holds no day")
        self.first, self.last = calendar[0].day, calendar[-1].day
        self._calendar = calendar
        self._sessions = [row.day for row in calendar if row.state == "session"]
        self._gaps = [row.day for row in gaps(calendar)]
        self._index = [
            (
                _iso(raw["date"], INDEX_FILE),
                IndexRow(
                    raw["name"], *(_number(raw[name], name, INDEX_FILE) for name in ("open", "high", "low", "close"))
                ),
            )
            for raw in self._table(INDEX_FILE, INDEX_COLUMNS)
        ]
        if [day for day, _ in self._index] != self._sessions:
            raise Unreadable(f"{self._directory}: {INDEX_FILE} and {COVERAGE_FILE} do not hold the same sessions")
        # each company a link took into another: from which date, and into which
        try:
            self._taken = {
                int(raw["absorbed"]): (_iso(raw["date"], LINKS_FILE), int(raw["company"]))
                for raw in self._table(LINKS_FILE, LINK_COLUMNS)
                if raw["absorbed"]
            }
        except ValueError:
            raise Unreadable(f"{self._directory / LINKS_FILE}: a company's id does not read") from None
        self._applied: dict[int, list[Applied]] = {}
        self.factors = [_factor(raw) for raw in self._table(FACTORS_FILE, FACTOR_COLUMNS)]
        for factor in self.factors:
            made = applied(factor, scheme_fall)
            if made is not None:
                self._applied.setdefault(made.company, []).append(made)
        self.notes = [
            RecordNote(
                _iso(raw["date"], RECORD_NOTES_FILE),
                _note_kind(raw["what"]),
                raw["symbol"],
                _iso(raw["ex_date"], RECORD_NOTES_FILE) if raw["ex_date"] else None,
                raw["purpose"],
                raw["other"],
            )
            for raw in self._table(RECORD_NOTES_FILE, RECORD_NOTE_COLUMNS)
        ]
        self._left: list[Left] | None = None
        prefix = CANDLES_DIR + "/"
        self._ids = sorted(int(name[len(prefix) : -len(".csv")]) for name in self._digests if name.startswith(prefix))
        self._held = frozenset(self._ids)
        self._printed: dict[int, _Printed] = {}

    # ── reading ──

    def _text(self, name: str) -> str:
        """A file of the store, checked against the digest its manifest gives for it."""
        path = self._directory / name
        try:
            body = path.read_bytes()
        except OSError as exc:
            raise Unreadable(f"{path}: {brief(exc)}") from None
        if hashlib.sha256(body).hexdigest() != self._digests.get(name):
            raise Unreadable(f"{path} is not the file the store's manifest names: build again")
        return body.decode()

    def _table(self, name: str, columns: Sequence[str]) -> list[dict[str, str]]:
        reader = csv.DictReader(io.StringIO(self._text(name), newline=""))
        if tuple(reader.fieldnames or ()) != tuple(columns):
            raise Unreadable(f"{self._directory / name}: its columns are not {', '.join(columns)}")
        return list(reader)

    def table(self, name: str) -> list[dict[str, str]]:
        """A table that no replay reads, as the builder wrote it: the rows ``check`` lists from.

        The symbols each company carried, the links, what the links left open, and the records
        still waiting. Checked against the manifest as every file of the store is.
        """
        return self._table(name, _LISTED_TABLES[name])

    def _candles_of(self, company: int) -> _Printed:
        """A company's candle file in columns, read once."""
        if company not in self._printed:
            name = f"{CANDLES_DIR}/{company}.csv"
            printed = _Printed()
            for raw in self._table(name, CANDLE_COLUMNS):
                day = _iso(raw["date"], name).toordinal()
                if printed.days and day <= printed.days[-1]:
                    raise Unreadable(f"{self._directory / name}: {raw['date']} is not after the row before it")
                if not printed.spells or printed.spells[-1][1:] != (raw["symbol"], raw["series"]):
                    printed.spells.append((len(printed.days), raw["symbol"], raw["series"]))
                printed.days.append(day)
                for column in ("open", "high", "low", "close", "volume"):
                    getattr(printed, column).append(_number(raw[column], column, name))
            self._printed[company] = printed
        return self._printed[company]

    # ── who a company is on a date ──

    def _within(self, as_of: date) -> None:
        if not self.first <= as_of <= self.last:
            raise NotHeld(f"{as_of} is outside the store, which holds {self.first} to {self.last}")

    def heir(self, company: int, as_of: date) -> int:
        """The company that carries ``company`` as of a date: itself, until a link takes it into another."""
        self._within(as_of)
        if company not in self._held:
            raise NotHeld(f"the store holds no company {company}")
        passed: set[int] = set()
        while company in self._taken and self._taken[company][0] <= as_of:
            if company in passed:
                raise Unreadable(f"{self._directory / LINKS_FILE}: company {company} is taken into itself")
            passed.add(company)
            company = self._taken[company][1]
        return company

    def _members(self, company: int, as_of: date) -> list[int]:
        """The ids whose candles are this company's as of a date: its own, and each one a link has taken into it."""
        if (heir := self.heir(company, as_of)) != company:
            raise NotHeld(f"company {company} is part of company {heir} from {self._taken[company][0]}")
        return [
            company,
            *(gone for gone in sorted(self._taken) if gone != company and self.heir(gone, as_of) == company),
        ]

    def _rows(
        self, company: int, as_of: date, since: date | None = None, last: int | None = None
    ) -> list[tuple[_Printed, int]]:
        """The company's candles up to a date, in date order: each as the file that holds it and its row there.

        ``since`` leaves out the ones before a day, and ``last`` all but that
        many at the end. Neither changes which company the rows are of.
        """
        if last is not None and last < 0:
            raise ValueError(f"the last {last} candles of a company cannot be asked for")
        end, start = as_of.toordinal(), 0 if since is None else since.toordinal()
        parts = [
            (printed, bisect.bisect_left(printed.days, start), bisect.bisect_right(printed.days, end))
            for printed in map(self._candles_of, self._members(company, as_of))
        ]
        if len(parts) == 1:
            printed, first, upto = parts[0]
            return [(printed, row) for row in range(first if last is None else max(first, upto - last), upto)]
        rows = sorted(
            (printed.days[row], n, row) for n, (printed, first, upto) in enumerate(parts) for row in range(first, upto)
        )
        for (day, _, _), (after, _, _) in itertools.pairwise(rows):
            if day == after:
                raise Unreadable(
                    f"{self._directory}: company {company} and one a link took into it both hold a candle of "
                    f"{date.fromordinal(day)}"
                )
        return [(parts[n][0], row) for _, n, row in (rows if last is None else rows[max(0, len(rows) - last) :])]

    # ── what a replay asks ──

    def sessions(self, as_of: date) -> list[date]:
        """The sessions up to a date."""
        self._within(as_of)
        return self._sessions[: bisect.bisect_right(self._sessions, as_of)]

    def gaps(self, as_of: date, *, since: date | None = None) -> list[date]:
        """The days up to a date that are neither a session nor a holiday; ``since`` leaves out those before a day.

        A build told to go ahead holds them, and no session of theirs: the index has a hole on each. A replay
        refuses a range with one unless it is told to go ahead too ("One calendar, and a refusal").
        """
        self._within(as_of)
        return [day for day in self._gaps if day <= as_of and (since is None or day >= since)]

    def calendar(self, as_of: date) -> list[CoverageRow]:
        """Each day the store holds up to a date, with its state and what was found of its two files."""
        self._within(as_of)
        return [row for row in self._calendar if row.day <= as_of]

    def index(self, as_of: date) -> list[tuple[date, IndexRow]]:
        """The NIFTY 50 of each session up to a date, as the exchange printed it."""
        return self._index[: len(self.sessions(as_of))]

    def companies(self, as_of: date) -> dict[int, Listing]:
        """Each company that has traded by a date, by its id. One a link has taken into another is part of that one."""
        self._within(as_of)
        end, found = as_of.toordinal(), {}
        for company in self._ids:
            if self.heir(company, as_of) != company:
                continue
            spans = []
            for printed in map(self._candles_of, self._members(company, as_of)):
                if upto := bisect.bisect_right(printed.days, end):
                    spans.append((printed.days[upto - 1], printed.days[0], printed.named(upto - 1)))
            if spans:
                last, _, (symbol, series) = max(spans)
                first = min(first for _, first, _ in spans)
                found[company] = Listing(company, symbol, series, date.fromordinal(first), date.fromordinal(last))
        return found

    def applied(self, company: int, as_of: date) -> list[Applied]:
        """What took effect for a company up to a date, in order: its own actions and those of each id taken into it."""
        made = [made for member in self._members(company, as_of) for made in self._applied.get(member, ())]
        return sorted((one for one in made if one.session <= as_of), key=lambda one: (one.session, one.company))

    def _all_left(self) -> list[Left]:
        """Everything the store's records left in a price, each made from nothing after the date it is known on."""
        if self._left is None:
            found = []
            established: dict[tuple[int, date], frozenset[str]] = {}
            for factor in self.factors:
                if factor.status != "ok":
                    ratio = factor.open / factor.last_close
                    found.append(
                        Left(factor.session, factor.session, factor.company, factor.status, factor.last_close, ratio)
                    )
                    continue
                established[factor.company, factor.session] = _gave(factor)
                if factor.scheme is not None and factor.scheme > 1:
                    found.append(
                        Left(factor.session, factor.session, factor.company, "rise", factor.last_close, factor.scheme)
                    )
            for note in self.notes:
                if note.what not in _LEFT_NOTES or note.ex is None:
                    continue
                kinds = _would_give(note.purpose)
                for company in self._ids:
                    printed = self._candles_of(company)
                    row = bisect.bisect_left(printed.days, note.ex.toordinal())
                    # the first session it trades on from the ex-date, under the record's symbol, with a close before
                    if not 0 < row < len(printed.days) or printed.named(row)[0] != note.symbol:
                        continue
                    session = date.fromordinal(printed.days[row])
                    if self.printed(company, session, since=note.ex)[0].day != session:
                        continue  # an id a link has since taken into this one traded first: the session is that one's
                    if kinds <= established.get((company, session), frozenset()):
                        continue  # an action of that session gave all this record is about: another's wording of it
                    close = printed.close[row - 1]
                    known = max(session, note.day)
                    found.append(Left(session, known, company, note.what, close, printed.open[row] / close))
            # two records of one company that say the same of one session are one thing left in its price
            self._left = sorted(set(found), key=lambda one: (one.known, one.session, one.company, one.what))
        return self._left

    def learned(self, as_of: date) -> list[Left]:
        """What a replay first knows on a date that no record established, for every company (ADR-039).

        An action of which nothing was applied, and a scheme whose open
        rose, on the session they took effect. A record that came late or
        did not read, on the first session its company traded on from its
        ex-date, or on the day of the bundle that first carried it where
        that is later. Not such a record where an action of that session
        gave every factor its wording is about.
        """
        self._within(as_of)
        return [one for one in self._all_left() if one.known == as_of]

    def left(self, company: int, as_of: date) -> list[Left]:
        """The same for one company up to a date: its own, and those of each id taken into it."""
        members = set(self._members(company, as_of))
        return [one for one in self._all_left() if one.known <= as_of and one.company in members]

    def printed(self, company: int, as_of: date, *, since: date | None = None, last: int | None = None) -> list[Candle]:
        """A company's candles up to a date as the exchange printed them: what its rupee turnover is read from.

        ``since`` gives only those on or after a day, and ``last`` only that many at the end.
        """
        return [
            Candle(
                date.fromordinal(printed.days[row]),
                printed.open[row],
                printed.high[row],
                printed.low[row],
                printed.close[row],
                printed.volume[row],
                *printed.named(row),
            )
            for printed, row in self._rows(company, as_of, since, last)
        ]

    def candles(self, company: int, as_of: date, *, since: date | None = None, last: int | None = None) -> list[Candle]:
        """A company's candles up to a date, on that date's share basis.

        ``since`` gives only those on or after a day, and ``last`` only that
        many at the end. Each is scaled as it is among all of them: by every
        action that took effect after it, up to the date.
        """
        actions = self.applied(company, as_of)
        took_effect = [made.session.toordinal() for made in actions]
        # what a candle before each action is scaled by: the factors of that action and of every one after it
        price, count = [1.0], [Fraction(1)]
        for made in reversed(actions):
            price.append(price[-1] * made.price)
            count.append(count[-1] * made.count)
        price.reverse()
        shares = [float(factor) for factor in reversed(count)]
        candles = []
        for printed, row in self._rows(company, as_of, since, last):
            behind = bisect.bisect_right(took_effect, printed.days[row])  # the actions this candle already shows
            by, per = price[behind], shares[behind]
            candles.append(
                Candle(
                    date.fromordinal(printed.days[row]),
                    printed.open[row] * by,
                    printed.high[row] * by,
                    printed.low[row] * by,
                    printed.close[row] * by,
                    printed.volume[row] / per,
                    *printed.named(row),
                )
            )
        return candles


def _iso(text: str, where: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise Unreadable(f"{where}: {text!r} is not a date") from None


def _note_kind(text: str) -> NoteKind:
    for kind in get_args(NoteKind):
        if kind == text:
            return kind
    raise Unreadable(f"{RECORD_NOTES_FILE}: {text!r} is no kind of note")


def _factor(raw: Mapping[str, str]) -> Factor:
    """A row of ``factors.csv``, read back."""
    where = FACTORS_FILE

    def number(name: str) -> float | None:
        return _number(raw[name], name, where) if raw[name] else None

    if raw["status"] not in get_args(ActionStatus):
        raise Unreadable(f"{where}: {raw['status']!r} is no status of an action")
    try:
        count = Fraction(raw["count"]) if raw["count"] else None
        company = int(raw["company"])
    except (ValueError, ZeroDivisionError):
        raise Unreadable(f"{where}: {raw['count']!r} of company {raw['company']!r} does not read") from None
    rights, scheme = number("rights"), number("scheme")
    if any(value is not None and not (value > 0 and math.isfinite(value)) for value in (count, rights, scheme)):
        raise Unreadable(f"{where}: a factor of company {company} on {raw['session']} is not above zero")
    return Factor(
        _iso(raw["session"], where),
        company,
        raw["symbol"],
        raw["status"],
        count,
        rights,
        scheme,
        _number(raw["open"], "open", where),
        _number(raw["last_close"], "last_close", where),
        _iso(raw["last_session"], where),
        number("paid"),
        raw["records"],
    )


def too_recent(files_dir: Path, start: date, end: date) -> list[date]:
    """The days of the range for which the archive's "no such file" came too soon after the day to stand."""
    log = read_log(files_dir / LOG_FILE)
    return [day for day in days_between(start, end) if "unsettled" in files_of(files_dir, day, log)]


def fetched_range(files_dir: Path) -> tuple[date, date] | None:
    """The first and the last day the fetch log holds an answer for; ``None`` when nothing was fetched."""
    days = [day for day, _ in read_log(files_dir / LOG_FILE)]
    return (min(days), max(days)) if days else None


# ── the command ──────────────────────────────────────────────────────────────


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m stocks_on_the_move.nse_history", description=(__doc__ or "").split("\n\n")[0]
    )
    sub = parser.add_subparsers(dest="command", required=True)
    fetching = sub.add_parser("fetch", help="download each day's price file and PR bundle into NSE_FILES_DIR")
    fetching.add_argument("--from", dest="start", type=date.fromisoformat, required=True, metavar="YYYY-MM-DD")
    fetching.add_argument(
        "--to", dest="end", type=date.fromisoformat, default=None, metavar="YYYY-MM-DD", help="default: yesterday"
    )
    fetching.add_argument(
        "--pause",
        type=float,
        default=DEFAULT_PAUSE,
        metavar="SECONDS",
        help=f"between two requests; default {DEFAULT_PAUSE}, at least {MIN_PAUSE}",
    )
    fetching.add_argument(
        "--again",
        action="store_true",
        help="ask once more for every file of the range that is not in hand, whatever the archive said before",
    )
    building = sub.add_parser("build", help="read the files in NSE_FILES_DIR into the store a replay uses")
    building.add_argument(
        "--from", dest="start", type=date.fromisoformat, default=None, metavar="YYYY-MM-DD", help="default: the first"
    )
    building.add_argument(
        "--to", dest="end", type=date.fromisoformat, default=None, metavar="YYYY-MM-DD", help="default: the last"
    )
    building.add_argument(
        "--allow-gaps", action="store_true", help="build over days that are neither a session nor a holiday"
    )
    sub.add_parser(
        "update", help="fetch what is missing from the first day ever asked for to yesterday, then build the store"
    )
    sub.add_parser(
        "check",
        help="what to read before trusting the store: each check passed, differs, or was not run; reads CACHE_DIR",
    )
    args = parser.parse_args(argv)

    configure_logging("INFO")
    try:
        settings = Settings.from_env()
    except SettingsError as exc:
        logger.error("%s", exc)
        return 2
    configure_logging(settings.log_level)
    files_dir = Path(settings.nse_files_dir)
    today = datetime.now(IST).date()
    if args.command != "fetch":
        command = {
            "build": lambda: _build_command(files_dir, args.start, args.end, allow_gaps=args.allow_gaps),
            "update": lambda: _update_command(files_dir, today=today),
            "check": lambda: _check_command(files_dir, Path(settings.cache_dir)),
        }[args.command]
        # with no such directory there is nothing to hold, and the command itself says what is missing
        return _alone(files_dir, command) if files_dir.is_dir() else command()

    end = args.end or today - timedelta(days=1)
    if end >= today:
        logger.error("--to %s: the last day that can be asked for is yesterday; today's files are not all out", end)
        return 2
    if args.start > end:
        logger.error("--from %s is after --to %s", args.start, end)
        return 2
    if args.pause < MIN_PAUSE:
        logger.error("--pause %s: the archive is asked no faster than every %s seconds", args.pause, MIN_PAUSE)
        return 2
    files_dir.mkdir(parents=True, exist_ok=True)
    return _alone(
        files_dir,
        lambda: 0 if _fetch_whole(files_dir, args.start, end, today=today, pause=args.pause, again=args.again) else 1,
    )


def _alone(files_dir: Path, command: Callable[[], int]) -> int:
    """Run one command while no other is at work on the files; 1, and nothing done, where one is (ADR-060)."""
    with ExitStack() as held:
        try:
            held.enter_context(locked(files_dir / LOCK_FILE))
        except TimeoutError:
            logger.error("Another command is at work on the files in %s. Run this one when it has ended", files_dir)
            return 1
        except OSError as exc:
            logger.error("%s cannot be held: %s", files_dir / LOCK_FILE, brief(exc))
            return 1
        return command()


def _fetch_whole(
    files_dir: Path, start: date, end: date, *, today: date, pause: float = DEFAULT_PAUSE, again: bool = False
) -> bool:
    """Fetch the range and say what is in hand. Whether it came whole, which is what ends ``fetch`` with 0."""
    refused = fetch_symbol_changes(files_dir, get=http_get)
    if refused is None:
        logger.info("Symbol-change list saved to %s", files_dir / SYMBOL_CHANGES_FILE)
    else:
        logger.warning("Symbol-change list not refreshed (%s); the copy in hand, if any, stands", refused)
    counts = fetch(files_dir, start, end, today=today, get=http_get, sleep=time.sleep, pause=pause, again=again)
    logger.info(
        "Asked for %d files: %d kept, %d the archive does not have, %d failed",
        counts.asked,
        counts.held,
        counts.absent,
        counts.failed,
    )
    settled = report(files_dir, start, end)
    return settled and refused is None and not counts.stopped


def _update_command(files_dir: Path, *, today: date) -> int:
    """What ``fetch`` does from the first day ever asked for to yesterday, and then what ``build`` does (ADR-060)."""
    fetched = fetched_range(files_dir)
    if fetched is None:
        logger.error(
            "Nothing has been fetched into %s, so there is nothing to bring up to date. The first fetch is about 2 GB "
            "and some hours, with a first day to choose: python -m stocks_on_the_move.nse_history fetch --from "
            "2010-01-01",
            files_dir,
        )
        return 1
    if not _fetch_whole(files_dir, fetched[0], today - timedelta(days=1), today=today):
        logger.error("Not built, and the store is as it was: the fetch did not come whole. Run it again later")
        return 1
    return _build_command(files_dir, None, None, allow_gaps=False)


def _digested[T](path: Path, read: Callable[[Path], T]) -> tuple[T, str]:
    """What ``read`` makes of a table, and the digest of the bytes it made it from."""
    before = digest_of(path) if path.is_file() else None  # a table that is not there is the reader's to say
    found = read(path)
    after = digest_of(path)
    if after != before:
        raise Unreadable(f"{path} changed while it was read: build again")
    return found, after


def _build_command(files_dir: Path, start: date | None, end: date | None, *, allow_gaps: bool) -> int:
    fetched = fetched_range(files_dir)
    if fetched is None:
        logger.error("Nothing has been fetched into %s: run `fetch` first", files_dir)
        return 1
    start = start or fetched[0]
    if end is None:  # the days fetched, as far as the archive's answers stand
        end = fetched[1]
        recent = too_recent(files_dir, start, end)
        if recent:
            end = recent[0] - timedelta(days=1)
            logger.info(
                "Ending at %s: %d later days were asked for too soon for a 'no such file' to stand. "
                "A fetch on or after %s settles them",
                end,
                (fetched[1] - end).days,
                recent[-1] + timedelta(days=SETTLE_DAYS),
            )
            if end < start:
                logger.error("Nothing to build yet: every day fetched from %s is too recent", start)
                return 1
    if start > end:
        logger.error("--from %s is after --to %s", start, end)
        return 2
    try:
        funds, funds_digest = _digested(FUNDS_TABLE, read_funds_table)
        overrides, overrides_digest = _digested(OVERRIDES_TABLE, read_overrides)
        changes, changes_digest = _digested(files_dir / SYMBOL_CHANGES_FILE, read_symbol_changes)
    except (FileNotFoundError, Unreadable) as exc:
        logger.error("%s", exc)
        return 1
    if len(changes) < MIN_LIST_ROWS:  # NSE's list holds over a thousand: fewer is a file that no longer reads
        logger.error(
            "%s reads as %d changes of symbol where at least %d are expected: fetch it again, or its layout changed",
            files_dir / SYMBOL_CHANGES_FILE,
            len(changes),
            MIN_LIST_ROWS,
        )
        return 1
    built = build(
        files_dir,
        start,
        end,
        funds_before_isin=funds,
        changes=changes,
        overrides=overrides,
        made_from=MadeFrom(funds_digest, overrides_digest, changes_digest),
        allow_gaps=allow_gaps,
    )
    states = {state: sum(1 for row in built.coverage if row.state == state) for state in get_args(State)}
    logger.info(
        "%s to %s: %d sessions, %d holidays, %d missing, %d unreadable",
        start,
        end,
        states["session"],
        states["holiday"],
        states["missing"],
        states["unreadable"],
    )
    if built.refused:
        named = ", ".join(f"{row.day} ({row.state}: {row.price}, {row.bundle})" for row in built.refused[:LISTED])
        more = f" and {len(built.refused) - LISTED} more" if len(built.refused) > LISTED else ""
        logger.warning("%d days are neither a session nor a holiday: %s%s", len(built.refused), named, more)
    if not built.written:
        whole = (
            f"The range is whole to {built.whole_to}: pass --to {built.whole_to}, "
            if built.whole_to
            else "Fetch again, "
        )
        logger.error(
            "Not built, and the store is as it was. %sor --allow-gaps. Every day is in %s",
            whole,
            files_dir / REFUSED_FILE,
        )
        return 1
    kinds = Counter(link.kind for link in built.links)
    taken = sum(1 for link in built.links if link.absorbed is not None)
    logger.info(
        "%d companies and %d links: %d from NSE's list, %d by ISIN, %d by the issuer's part of it, %d the owner's",
        built.companies - taken,
        len(built.links),
        kinds["list"],
        kinds["isin"],
        kinds["issuer"],
        kinds["override"],
    )
    logger.info("%d candles in %s/, a file for each of %d company ids", built.candles, CANDLES_DIR, built.companies)
    if built.notes:
        counts = Counter(note.what for note in built.notes)
        said = ", ".join(f"{count} {what}" for what, count in sorted(counts.items()))
        logger.info("%d notes for the owner in %s: %s", len(built.notes), NOTES_FILE, said)
    if built.actions:
        statuses = Counter(action.status for action in built.actions)
        open_ = ", ".join(f"{count} {status}" for status, count in sorted(statuses.items()) if status != "ok")
        logger.info(
            "%d actions in %s: %d established, %d unresolved%s",
            len(built.actions),
            FACTORS_FILE,
            statuses["ok"],
            len(built.actions) - statuses["ok"],
            f" ({open_})" if open_ else "",
        )
    if built.record_notes:
        counts = Counter(note.what for note in built.record_notes)
        said = ", ".join(f"{count} {what}" for what, count in sorted(counts.items()))
        logger.info("%d notes on records in %s: %s", len(built.record_notes), RECORD_NOTES_FILE, said)
    if built.waiting:
        logger.info("%d records wait in %s for their company to trade", len(built.waiting), WAITING_FILE)
    for row in built.unused_index:
        logger.warning(
            "The index row of %s in %s is not used: the day is %s (%s, %s), and a row stands only where the "
            "archive holds no bundle of the day's own beside a price file",
            row.day,
            OVERRIDES_TABLE,
            row.state,
            row.price,
            row.bundle,
        )
    for record in built.unused_records:
        logger.warning(
            "The record of %s on %s in %s (%s) makes no action: its company does not trade that day under a symbol "
            "known by then, or that is its first session in the files",
            record.symbol,
            record.ex,
            OVERRIDES_TABLE,
            record.purpose,
        )
    for action in built.actions:
        if action.status != "ok" and any(record.owner for record in action.records):
            logger.warning(
                "The owner's record of %s on %s in %s is not established: %s, at an open of %s after a close of %s",
                action.symbol,
                action.session,
                OVERRIDES_TABLE,
                action.status,
                _decimal(action.open),
                _decimal(action.last_close),
            )
    for symbol, ex in built.unused_paid:
        logger.warning(
            "The price paid for %s on %s in %s is not used: no rights record of that ex-date has taken effect "
            "for its company, or two rows give it two prices",
            symbol,
            ex,
            OVERRIDES_TABLE,
        )
    for change in built.unused:
        logger.warning(
            "The link %s to %s of %s in %s never came into force: %s has not traded with %s gone",
            change.old,
            change.new,
            change.day,
            OVERRIDES_TABLE,
            change.new,
            change.old,
        )
    logger.info("Built the store in %s", files_dir / STORE_DIR)
    logger.info("The digest of its %s, which names it: %s", MANIFEST_FILE, built.manifest)
    return 0


# ── check: what the owner reads before trusting a store (ADR-039, step 8) ────

Outcome = Literal["passed", "differs", "not_run"]
OUTCOME_SAID: dict[Outcome, str] = {"passed": "passed", "differs": "differs", "not_run": "not run"}


@dataclass(frozen=True)
class Check:
    """What one check came to: one of three outcomes, and a reference that is missing is never the first.

    ``passed``: everything the check asks for was compared, and all of it agrees, or differs by no more
    than the check allows.
    ``differs``: what was compared holds something that does not, and ``rows`` lists it.
    ``not_run``: what the check compares with is missing, in whole or in part, and ``said`` says what.
    A check that compared a part of what it asks for and found nothing has not passed: it is not run.
    ``rows`` lists every difference under any outcome, what the check allows among them: a difference
    that is allowed is never one that is left out.
    """

    name: str
    outcome: Outcome
    said: str
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()


@dataclass(frozen=True)
class ToRead:
    """A list for the owner to read, with a count and no verdict: nothing says what it should hold.

    ``made`` is false where what the list is read from is missing, and ``said`` then says what:
    a list that could not be made is never an empty one.
    """

    name: str
    said: str
    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    made: bool = True


@dataclass(frozen=True)
class Checked:
    """What ``check`` came to for one store, which it names: a report is of the store it read and of no other."""

    store: str  # the digest of the store's manifest
    first: date
    last: date
    checks: tuple[Check, ...]
    lists: tuple[ToRead, ...]


def _span(days: Sequence[date]) -> str:
    return f"{days[0]}" if len(days) == 1 else f"{days[0]} to {days[-1]}"


def check_calendar(store: Store) -> Check:
    """Every day of the store is a session or a holiday, and the NIFTY 50 has its row under a name of its own.

    Of the store alone: it needs nothing to compare with. A store built over days that are neither
    holds them, and each is listed with what was found of its two files. A day with no row at all,
    and the index under another name, are what this builder does not write: they are looked for
    all the same, since the check is of the store and not of the builder.
    """
    calendar = store.calendar(store.last)
    held = {row.day for row in calendar}
    rows = [(day.isoformat(), "no_row", "") for day in days_between(store.first, store.last) if day not in held]
    rows += [
        (row.day.isoformat(), row.state, f"price {row.price}, bundle {row.bundle}")
        for row in calendar
        if row.state not in ("session", "holiday")
    ]
    index = store.index(store.last)
    rows += [(day.isoformat(), "index_name", row.name) for day, row in index if row.name.lower() not in INDEX_NAMES]
    sessions = sum(1 for row in calendar if row.state == "session")
    holidays = sum(1 for row in calendar if row.state == "holiday")
    names = Counter(row.name for _, row in index)
    said = (
        f"{len(calendar)} days from {store.first} to {store.last}: {sessions} sessions and {holidays} holidays. "
        f"The NIFTY 50 has one row a session: {', '.join(f'{n} as {name}' for name, n in names.items())}"
    )
    columns = ("day", "what", "found")
    if rows:
        return Check(
            "calendar",
            "differs",
            f"{said}. Days that are neither a session nor a holiday, or that name the index otherwise: {len(rows)}",
            columns,
            tuple(sorted(rows)),
        )
    return Check("calendar", "passed", f"{said}. No day is missing or unreadable", columns)


def kite_index(cache_dir: Path) -> tuple[dict[date, float], str]:
    """The Kite cache's closes of the NIFTY 50 by day; or none, and why the cache has none to give.

    Read as the files they are: the instrument list ``backtest warm`` saves, and the candle file
    named by the index's token. Nothing is asked of Kite, and nothing is written. Only an index
    of the NSE is taken: a share that goes by the name is no witness of the index.
    """
    listed = cache_dir / KITE_INSTRUMENTS_FILE
    if not listed.is_file():
        return {}, f"the Kite cache holds no instrument list: {listed} is not there"
    try:
        with listed.open(newline="") as handle:
            tokens = [
                int(raw["instrument_token"])
                for raw in csv.DictReader(handle)
                if raw["tradingsymbol"] == KITE_INDEX and raw["segment"] == "INDICES" and raw["exchange"] == "NSE"
            ]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {}, f"{listed} does not read as an instrument list ({brief(exc)})"
    if not tokens:
        return {}, f"{listed} names no index called {KITE_INDEX}"
    path = cache_dir / f"{tokens[0]}.csv"
    if not path.is_file():
        return {}, f"the Kite cache holds no candle of the {KITE_INDEX}: {path} is not there"
    try:
        with path.open(newline="") as handle:
            closes = {date.fromisoformat(raw["date"][:10]): float(raw["close"]) for raw in csv.DictReader(handle)}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {}, f"{path} does not read as candles ({brief(exc)})"
    if not closes or not all(math.isfinite(close) for close in closes.values()):
        return {}, f"{path} holds no candle" if not closes else f"{path} holds a close that is no number"
    return closes, ""


def _paise(close: float) -> int:
    return round(close * 100)


def regime_reads(closes: Sequence[int], period: int) -> list[tuple[bool, float]]:
    """On each session that ends ``period`` closes: whether its close is above their average, and that average.

    The strategy's regime (ADR-024), which this module cannot import: bull when the last close is above the
    simple average of exactly that many closes, the last one among them. The closes come in whole paise and
    are compared as such, so one that equals its average is above it in neither source.
    """
    reads: list[tuple[bool, float]] = []
    total = 0
    for n, close in enumerate(closes):
        total += close - (closes[n - period] if n >= period else 0)
        if n >= period - 1:
            reads.append((close * period > total, total / (100 * period)))
    return reads


def check_index(store: Store, cache_dir: Path) -> Check:
    """The store's sessions and index closes beside the Kite cache's candles of the index (ADR-039).

    Kite's index is the independent witness. From the cache's first candle to its last, as far
    as the store reaches, a session one of the two lacks is listed, and a close that differs at
    the paisa: as ``close_allowed`` within the six paise the owner allows, as ``close`` beyond
    them. Where the two calendars agree, the regime is read on both, and a session on which it
    reads otherwise is listed as ``regime``, however near the two closes are. Only a
    ``close_allowed`` row leaves the check standing. It passes only when every session of the
    store was compared: sessions outside what the cache holds were not, and then it is not run
    in full, however well the rest agrees.
    """
    name = "index-kite"
    columns = ("day", "what", "store_close", "kite_close", "difference", "store_average", "kite_average")
    ours = {day: row.close for day, row in store.index(store.last)}
    theirs, why = kite_index(cache_dir)
    if not theirs:
        return Check(name, "not_run", f"{why}. Nothing was compared", columns)
    first, last = max(store.first, min(theirs)), min(store.last, max(theirs))
    if first > last:
        return Check(
            name,
            "not_run",
            f"the Kite cache holds the {KITE_INDEX} from {min(theirs)} to {max(theirs)} and the store holds "
            f"{store.first} to {store.last}: no day is in both, and nothing was compared",
            columns,
        )
    rows: list[tuple[str, ...]] = []
    furthest = 0
    days = sorted({day for day in (*ours, *theirs) if first <= day <= last})
    for day in days:
        if day not in theirs:
            rows.append((day.isoformat(), "store_only", _decimal(ours[day]), "", "", "", ""))
        elif day not in ours:
            rows.append((day.isoformat(), "kite_only", "", _decimal(theirs[day]), "", "", ""))
        elif apart := _paise(theirs[day]) - _paise(ours[day]):
            furthest = max(furthest, abs(apart))
            what = "close_allowed" if abs(apart) <= INDEX_TOLERANCE_PAISE else "close"
            rows.append(
                (day.isoformat(), what, _decimal(ours[day]), _decimal(theirs[day]), _decimal(apart / 100), "", "")
            )
    kinds = Counter(row[1] for row in rows)
    # the regime is of one calendar: where a session is in one source alone, the two averages are of other days
    same_days = not kinds["store_only"] and not kinds["kite_only"]
    eligible = 0
    if same_days:
        mine = regime_reads([_paise(ours[day]) for day in days], REGIME_SESSIONS)
        kites = regime_reads([_paise(theirs[day]) for day in days], REGIME_SESSIONS)
        eligible = len(mine)
        ending = days[REGIME_SESSIONS - 1 :]
        for day, (above, average), (kite_above, kite_average) in zip(ending, mine, kites, strict=True):
            if above != kite_above:
                gap = _decimal((_paise(theirs[day]) - _paise(ours[day])) / 100)
                found = (_decimal(ours[day]), _decimal(theirs[day]), gap, f"{average:.4f}", f"{kite_average:.4f}")
                rows.append((day.isoformat(), "regime", *found))
        rows.sort(key=lambda row: (row[0], row[1] == "regime"))
        kinds = Counter(row[1] for row in rows)
    allowed = _decimal(INDEX_TOLERANCE_PAISE / 100)
    by_most = f"by {_decimal(furthest / 100)} at most"
    of_regime = f"sessions that end {REGIME_SESSIONS} closes"
    if eligible:
        regime_said = f"On each of the {eligible} {of_regime}, the close is above their average in both or in neither"
    else:
        regime_said = f"No session ends {REGIME_SESSIONS} closes, so the regime was read on none"
    compared = [day for day in ours if first <= day <= last]
    outside = sorted(day for day in ours if not first <= day <= last)
    left_out = ""
    if outside:
        left_out = (
            f"Sessions of the store that the cache's {KITE_INDEX}, {min(theirs)} to {max(theirs)}, does not reach, "
            f"and so not compared: {len(outside)}, {_span(outside)}"
        )
    if len(rows) > kinds["close_allowed"]:
        said = (
            f"of {len(compared)} sessions from {first} to {last}: {kinds['store_only']} not in the Kite cache, "
            f"{kinds['kite_only']} of its candles on a day that is no session, {kinds['close']} closes further apart "
            f"than the {allowed} allowed and {kinds['close_allowed']} within it" + (f", {by_most}" if furthest else "")
        )
        if same_days:
            said += (
                f", and on {kinds['regime']} of the {eligible} {of_regime} the close is above their average in one "
                "and not in the other"
            )
        else:
            said += ". The regime was not compared: the two calendars differ"
        return Check(name, "differs", f"{said}. {left_out}" if outside else said, columns, tuple(rows))
    differing = f"{len(rows)} closes differ, {by_most}, which the {allowed} allowed covers: each is listed"
    if outside:
        agreed = (
            f"Sessions compared, none further apart than the {allowed} allowed: {len(compared)}, {_span(compared)}. "
            f"{differing}"
            if rows
            else f"Sessions compared, all of which agree: {len(compared)}, {_span(compared)}"
        )
        return Check(name, "not_run", f"not in full. {left_out}. {agreed}. {regime_said}", columns, tuple(rows))
    covered = (
        f"all {len(ours)} sessions from {first} to {last} are in the Kite cache, and the cache holds no candle of "
        f"the index on another day of the store. {differing}"
        if rows
        else f"all {len(ours)} sessions from {first} to {last} are in the Kite cache with the same close to the "
        "paisa, and the cache holds no candle of the index on another day of the store"
    )
    return Check(name, "passed", f"{covered}. {regime_said}", columns, tuple(rows))


def holiday_runs(store: Store) -> ToRead:
    """Every run of three or more weekday holidays: where a file that is missing would pass for a quiet day.

    A Saturday or a Sunday without a session neither lengthens a run nor ends it. A session ends
    it, on any day of the week, and so does a day that is neither a session nor a holiday.
    """
    rows: list[tuple[str, ...]] = []
    run: list[date] = []
    for row in (*store.calendar(store.last), None):
        if row is not None and row.state == "holiday":
            if row.day.weekday() < 5:
                run.append(row.day)
            continue
        if len(run) >= HOLIDAY_RUN:
            rows.append((run[0].isoformat(), run[-1].isoformat(), str(len(run))))
        run = []
    said = f"runs of {HOLIDAY_RUN} or more weekday holidays: {len(rows)}"
    return ToRead("holiday-runs", said, ("first", "last", "weekdays"), tuple(rows))


def _counted(kinds: Mapping[str, int]) -> str:
    """How many of each kind, the most first: ``: 3 late, 1 unread``; nothing where there is none."""
    each = sorted(kinds.items(), key=lambda kind: (-kind[1], kind[0]))
    return ": " + ", ".join(f"{n} {name}" for name, n in each) if each else ""


def _fraction(count: Fraction | None) -> str:
    return "" if count is None else f"{count.numerator}/{count.denominator}"


def _ratio(value: float) -> str:
    """A move for the owner to read, to six figures: a factor is read back to ten, and more would show its rounding."""
    return f"{value:.6g}"


def list_factors(store: Store) -> ToRead:
    """Every action that was established, beside the move it explains: the session's open over the last close.

    ``applied`` is what a replay multiplies every earlier price by, at the Decision's scheme fall,
    and ``left`` what is left of the move after it: the market's own, or what no factor explains.
    For a scheme that is paid for nothing is left, since its ratio is read from that open.
    """
    rows: list[tuple[str, ...]] = []
    kinds: Counter[str] = Counter()
    for factor in store.factors:
        if factor.status != "ok":
            continue
        made = applied(factor)
        by = 1.0 if made is None else made.price
        move = factor.open / factor.last_close
        kinds.update(
            kind
            for kind, value in (("count", factor.count), ("rights", factor.rights), ("scheme", factor.scheme))
            if value is not None
        )
        if factor.scheme is not None:
            paid_for = made is not None and made.scheme != 1.0
            kinds["paid_for" if paid_for else "rose" if factor.scheme > 1 else "fell_less"] += 1
        rows.append(
            (
                factor.session.isoformat(),
                factor.symbol,
                str(factor.company),
                factor.last_session.isoformat(),
                _decimal(factor.last_close),
                _decimal(factor.open),
                _ratio(move),
                _fraction(factor.count),
                _decimal(factor.rights),
                _decimal(factor.paid),
                _decimal(factor.scheme),
                _decimal(by),
                _ratio(move / by),
                factor.records,
            )
        )
    said = (
        f"{len(rows)} actions established, each beside the move from its last close to its open: "
        f"{kinds['count']} with a count factor, {kinds['rights']} with a rights factor and {kinds['scheme']} with a "
        f"scheme's ratio. Of the schemes a replay pays for {kinds['paid_for']}, which fell more than {SCHEME_FALL:g}%, "
        f"and leaves in the price {kinds['fell_less']} that fell less or not at all and {kinds['rose']} that rose"
    )
    columns = (
        "session",
        "symbol",
        "company",
        "last_session",
        "last_close",
        "open",
        "move",
        "count",
        "rights",
        "paid",
        "scheme",
        "applied",
        "left",
        "records",
    )
    return ToRead("factors", said, columns, tuple(rows))


_READ_FROM = re.compile(r"(\d{4}-\d\d-\d\d) (.*) \(([^()]*)\)")
_NEXT_RECORD = re.compile(r" \| (?=\d{4}-\d\d-\d\d )")


def read_from(factor: Factor) -> list[Record]:
    """The records an action was read from, back from what ``factors.csv`` says of them.

    Each is there as the builder wrote it: its ex-date, its wording, and in brackets the day of
    the first bundle that carried it, or ``owner``. The owner's price paid stands among them
    and is no record.
    """
    records = []
    for part in _NEXT_RECORD.split(factor.records):
        match = _READ_FROM.fullmatch(part)
        if match is None:
            raise Unreadable(
                f"{FACTORS_FILE}: {part!r}, of {factor.symbol} on {factor.session}, "
                "is not a record as a build writes one"
            )
        ex, purpose, first = match.groups()
        owner = first == "owner"
        if owner and purpose.startswith("PRICE PAID "):
            continue
        records.append(
            Record(
                date.min if owner else _iso(first[:10], FACTORS_FILE),
                factor.symbol,
                _iso(ex, FACTORS_FILE),
                purpose,
                parse_purpose(purpose, printed=not owner),
                owner,
                first.endswith(" record date"),
            )
        )
    return records


def list_unresolved(store: Store) -> ToRead:
    """Every action of which nothing is applied, with its status and the move its session opened with.

    A rights issue whose face value no bundle gave has its factor at a face value of Rs 1 and of
    Rs 10, so that the owner sees which ones matter: the price paid is the premium and the face
    value, on the last close after the count factor. ``none`` is an offer at or above that close.
    """
    rows: list[tuple[str, ...]] = []
    kinds: Counter[str] = Counter()
    at_a_face = 0
    for factor in store.factors:
        if factor.status == "ok":
            continue
        kinds[factor.status] += 1
        offers = _said(read_from(factor), lambda terms: terms.rights)
        offer = premium = ""
        at_each = [""] * len(FACE_VALUES)
        if len(offers) == 1:
            new, held, above = next(iter(offers))
            offer = f"{new}:{held}"
            if factor.status == "no_face_value" and above is not None:
                at_a_face += 1
                premium = _decimal(float(above))
                base = factor.last_close * float(factor.count or 1)
                at_each = [_decimal(rights_at(new, held, float(above + face), base)) or "none" for face in FACE_VALUES]
        rows.append(
            (
                factor.session.isoformat(),
                factor.symbol,
                str(factor.company),
                factor.status,
                factor.last_session.isoformat(),
                _decimal(factor.last_close),
                _decimal(factor.open),
                _ratio(factor.open / factor.last_close),
                _fraction(factor.count),
                offer,
                premium,
                *at_each,
                factor.records,
            )
        )
    faces = " and of ".join(f"Rs {face}" for face in FACE_VALUES)
    said = (
        f"{len(rows)} actions of which nothing is applied{_counted(kinds)}. "
        f"Of the {kinds['no_face_value']} with no face value, {at_a_face} have the rights factor "
        f"at a face value of {faces}"
    )
    columns = (
        "session",
        "symbol",
        "company",
        "status",
        "last_session",
        "last_close",
        "open",
        "move",
        "count",
        "offer",
        "premium",
        *(f"at_face_{face}" for face in FACE_VALUES),
        "records",
    )
    return ToRead("unresolved", said, columns, tuple(rows))


def list_record_notes(store: Store) -> ToRead:
    """Every record that made no action, with why: the store's own notes, counted by their kind."""
    rows = tuple(
        (
            note.day.isoformat(),
            note.what,
            note.symbol,
            "" if note.ex is None else note.ex.isoformat(),
            note.purpose,
            note.other,
        )
        for note in store.notes
    )
    said = f"{len(rows)} notes of records that made no action{_counted(Counter(note.what for note in store.notes))}"
    return ToRead("record-notes", said, RECORD_NOTE_COLUMNS, rows)


@dataclass(frozen=True)
class Spell:
    """A row of ``companies.csv``: a symbol and series a company carried, and its first and last session under them."""

    company: int
    symbol: str
    series: str
    first: date
    last: date


def spells(store: Store) -> list[Spell]:
    """Every symbol and series each company carried, as the builder wrote them."""
    found = []
    for raw in store.table(COMPANIES_FILE):
        try:
            company = int(raw["company"])
        except ValueError:
            raise Unreadable(f"{COMPANIES_FILE}: {raw['company']!r} is no company's id") from None
        first, last = _iso(raw["first"], COMPANIES_FILE), _iso(raw["last"], COMPANIES_FILE)
        found.append(Spell(company, raw["symbol"], raw["series"], first, last))
    return found


def list_waiting(store: Store) -> ToRead:
    """The records still waiting when the store ends, each with why it has met no session.

    ``after_the_store``: its ex-date is past the store's last day. ``symbol_not_held``: the store
    holds no company under its symbol, as with a fund or a share of the SME platform.
    ``not_traded_since``: the symbol last traded before the ex-date. ``traded_since`` is none of
    the three: the symbol has traded from the ex-date on, and the record waits all the same.
    """
    last_of: dict[str, date] = {}
    for spell in spells(store):
        last_of[spell.symbol] = max(last_of.get(spell.symbol, spell.last), spell.last)
    rows: list[tuple[str, ...]] = []
    kinds: Counter[str] = Counter()
    for raw in store.table(WAITING_FILE):
        ex, symbol = _iso(raw["ex_date"], WAITING_FILE), raw["symbol"]
        if ex > store.last:
            why = "after_the_store"
        elif symbol not in last_of:
            why = "symbol_not_held"
        else:
            why = "not_traded_since" if last_of[symbol] < ex else "traded_since"
        kinds[why] += 1
        rows.append((raw["ex_date"], symbol, raw["purpose"], raw["published"], why))
    said = f"{len(rows)} records still waiting for a session when the store ends{_counted(kinds)}"
    return ToRead("waiting", said, (*WAITING_COLUMNS, "why"), tuple(rows))


def list_link_notes(store: Store) -> ToRead:
    """What the links left open: a symbol that came back, a pair of NSE's list that never met, a link in doubt."""
    links = Counter(raw["kind"] for raw in store.table(LINKS_FILE))
    notes = store.table(NOTES_FILE)
    rows = tuple(tuple(raw[column] for column in NOTE_COLUMNS) for raw in notes)
    said = (
        f"{sum(links.values())} links{_counted(links)}. "
        f"Notes of what they left open: {len(rows)}{_counted(Counter(raw['what'] for raw in notes))}"
    )
    return ToRead("link-notes", said, NOTE_COLUMNS, rows)


def list_no_isin(store: Store) -> ToRead:
    """The symbols that stopped trading before the files carried an ISIN: nothing in a file says what each is.

    Each is a company unless ``docs/nse-funds-before-isin.csv`` names it (ADR-039, "The store").
    ``company_last`` is the last session of its company under any symbol, or of the company a
    link has taken it into: one that traded on from that day did so under an ISIN, which is a share's.
    """
    heir = {spell.company: store.heir(spell.company, store.last) for spell in spells(store)}
    ends: dict[int, date] = {}
    of_symbol: dict[str, list[Spell]] = {}
    for spell in spells(store):
        ends[heir[spell.company]] = max(ends.get(heir[spell.company], spell.last), spell.last)
        of_symbol.setdefault(spell.symbol, []).append(spell)
    rows = []
    went_on = 0
    for symbol, under in sorted(of_symbol.items()):
        last = max(spell.last for spell in under)
        if last >= FIRST_ISIN_DAY:
            continue
        company_last = max(ends[heir[spell.company]] for spell in under)
        went_on += company_last >= FIRST_ISIN_DAY
        rows.append(
            (
                symbol,
                " ".join(str(company) for company in sorted({spell.company for spell in under})),
                " ".join(sorted({spell.series for spell in under})),
                min(spell.first for spell in under).isoformat(),
                last.isoformat(),
                company_last.isoformat(),
            )
        )
    said = (
        f"{len(rows)} symbols stopped trading before {FIRST_ISIN_DAY}, the first day the files carry an ISIN: "
        f"{went_on} of a company that traded on from that day under another symbol, "
        f"and {len(rows) - went_on} of one that did not"
    )
    return ToRead("no-isin", said, ("symbol", "company", "series", "first", "last", "company_last"), tuple(rows))


def list_first_sessions(store: Store) -> ToRead:
    """Each company with its first session, and the symbol and series it then carried.

    A day on which many first trade is not many companies coming to the market: the store's
    first session is one, and the others are for the owner to read.
    """
    first_of: dict[int, Spell] = {}
    for spell in spells(store):
        if spell.company not in first_of or spell.first < first_of[spell.company].first:
            first_of[spell.company] = spell
    began = sorted(first_of.values(), key=lambda spell: (spell.first, spell.company))
    on = Counter(spell.first for spell in began)
    at_first = sum(on.pop(day, 0) for day in store.sessions(store.last)[:1])
    most = sorted(on.items(), key=lambda day: (-day[1], day[0]))[:MOST_FIRST]
    said = f"{len(began)} companies, each with its first session: {at_first} on the store's first session"
    if most:
        said += ". The days with the most after it: " + ", ".join(f"{n} on {day}" for day, n in most)
    rows = tuple((spell.first.isoformat(), str(spell.company), spell.symbol, spell.series) for spell in began)
    return ToRead("first-sessions", said, ("first", "company", "symbol", "series"), rows)


def kite_shares(cache_dir: Path) -> tuple[dict[str, int], str]:
    """The Kite cache's token for each share of the NSE, by the name Kite trades it under; or none, and why."""
    listed = cache_dir / KITE_INSTRUMENTS_FILE
    if not listed.is_file():
        return {}, f"the Kite cache holds no instrument list: {listed} is not there"
    try:
        with listed.open(newline="") as handle:
            tokens = {
                raw["tradingsymbol"]: int(raw["instrument_token"])
                for raw in csv.DictReader(handle)
                if raw["exchange"] == "NSE" and raw["segment"] == "NSE" and raw["instrument_type"] == "EQ"
            }
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {}, f"{listed} does not read as an instrument list ({brief(exc)})"
    return tokens, "" if tokens else f"{listed} names no share of the NSE"


def kite_move(cache_dir: Path, token: int, day: date, before: date) -> float | None:
    """A day's open over the close of an earlier day in the cache's candles of a token; ``None`` without both."""
    try:
        with (cache_dir / f"{token}.csv").open(newline="") as handle:
            held = {raw["date"][:10]: raw for raw in csv.DictReader(handle)}
        opened, closed = float(held[day.isoformat()]["open"]), float(held[before.isoformat()]["close"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return opened / closed if opened > 0 and closed > 0 and math.isfinite(opened / closed) else None


def list_unexplained(store: Store, cache_dir: Path) -> ToRead:
    """Every open that no action explains and that lies past the widest daily band from the last close (ADR-039).

    "A large move with no record stays in the price, whatever its size." Large is read here as
    further from the last close than the band of 20% and one tick allow: the edge of a band is
    rounded to the tick, and a share of a few paise moves a tick or not at all. A session with
    an action, established or not, is in the list of factors or of the unresolved, and not here.

    ``sessions_since`` is 1 for the session after the last close, and more after a break.
    ``notes`` are the store's notes of records under the symbol: one that came late, did not
    read or had no ex-date may be what moved the price. ``kite_move`` is the same open over the
    same close in the Kite cache's candles, where it holds both under the company's last
    symbol and series, which is how Kite's list names a share. Kite adjusts its candles for a
    split or a bonus, so a move it does not show is one it has adjusted away, and the store
    has no record of.
    """
    last = store.last
    acted = {(store.heir(factor.company, last), factor.session) for factor in store.factors}
    place = {day: n for n, day in enumerate(store.sessions(last))}
    notes: dict[str, list[str]] = {}
    for note in store.notes:
        if note.symbol:
            other = f" [{note.other}]" if note.other else ""
            notes.setdefault(note.symbol, []).append(f"{note.day} {note.what} {note.purpose}{other}")
    tokens, why = kite_shares(cache_dir)
    rows: list[tuple[str, ...]] = []
    counts: Counter[str] = Counter()
    for company, listing in sorted(store.companies(last).items()):
        held = store._rows(company, last)
        for (earlier, at), (printed, row) in itertools.pairwise(held):
            close, opened = earlier.close[at], printed.open[row]
            if close <= 0 or opened <= 0 or abs(opened - close) <= COUNT_BAND * close + TICK + 1e-9:
                continue
            session, before = date.fromordinal(printed.days[row]), date.fromordinal(earlier.days[at])
            if (company, session) in acted:
                continue
            symbol = printed.named(row)[0]
            since = place[session] - place[before]
            theirs = None
            if symbol == listing.symbol:  # under another symbol Kite's list may name another company
                token = tokens.get(symbol, tokens.get(f"{symbol}-{listing.series}"))  # as it is named today
                theirs = None if token is None else kite_move(cache_dir, token, session, before)
            counts["fell" if opened < close else "rose"] += 1
            counts["next" if since == 1 else "later"] += 1
            if theirs is not None:
                counts["kite"] += 1
                counts["kite_within"] += abs(theirs - 1) <= COUNT_BAND
            rows.append(
                (
                    session.isoformat(),
                    symbol,
                    str(company),
                    before.isoformat(),
                    str(since),
                    _decimal(close),
                    _decimal(opened),
                    _ratio(opened / close),
                    " | ".join(notes.get(symbol, ())),
                    "" if theirs is None else _ratio(theirs),
                )
            )
    said = (
        f"{len(rows)} opens with no action that lie further from the last close than the widest daily band "
        f"and a tick allow, {COUNT_BAND:.0%} and Rs {TICK}: {counts['fell']} fell and {counts['rose']} rose, "
        f"{counts['next']} on the session after that close and {counts['later']} after a break. "
    )
    if tokens:
        said += (
            f"The Kite cache holds both candles for {counts['kite']} of them, and in {counts['kite_within']} "
            "its move is within the band: Kite has adjusted there what the store has no record of"
        )
    else:
        said += f"No move of Kite's is beside them: {why}"
    columns = (
        "session",
        "symbol",
        "company",
        "last_session",
        "sessions_since",
        "last_close",
        "open",
        "move",
        "notes",
        "kite_move",
    )
    return ToRead("unexplained", said, columns, tuple(sorted(rows)))


_A_RATIO = re.compile(r"\d\s?:\s?\d")
_A_PAIR = re.compile(r"\d[^0-9]*\bTO\b[^0-9]*\d")


def list_wordings(store: Store, files_dir: Path) -> ToRead:
    """Each wording that carries a ratio or a pair of values and says nothing of a share's capital (ADR-039).

    A spelling NSE has not used before reads as a dividend does, and its record leaves no trace
    in the store: only the bundles show it. So this list reads the bundle of each session of
    the store, and where none of them is there it is not made.
    """
    sessions = store.sessions(store.last)
    found: dict[tuple[str, str, str], date] = {}
    read = 0
    for day in sessions:
        path = next(want.path for want in wanted(files_dir, day) if want.kind == "bundle")
        try:
            rows = _member(path, "bc", day) if path.is_file() else None
            for row, purpose, terms in kept_records(rows, path.name) if rows else ():
                if not terms.capital and not terms.unread and (_A_RATIO.search(purpose) or _A_PAIR.search(purpose)):
                    ex = _record_date(row[-4])
                    found.setdefault((row[1].strip(), "" if ex is None else ex.isoformat(), purpose), day)
        except Unreadable:
            continue
        read += rows is not None
    columns = ("first_in", "symbol", "ex_date", "purpose")
    if not read:
        where = files_dir / "bundles"
        return ToRead(
            "wordings", f"none of the store's {len(sessions)} sessions has a bundle in {where}", columns, (), False
        )
    said = (
        f"{len(found)} wordings with a ratio or a pair of values that say nothing of a share's capital, "
        f"in the bundles of {read} of the store's {len(sessions)} sessions"
    )
    if read < len(sessions):
        said += f". Bundles that are not there or do not read, of whose records nothing is said: {len(sessions) - read}"
    rows_out = sorted((day.isoformat(), symbol, ex, purpose) for (symbol, ex, purpose), day in found.items())
    return ToRead("wordings", said, columns, tuple(rows_out))


def check(files_dir: Path, cache_dir: Path) -> Checked:
    """The checks of a store that are built so far, and the lists beside them. It reads, and writes nothing."""
    store = Store(files_dir / STORE_DIR)
    checks = (check_calendar(store), check_index(store, cache_dir))
    lists = (
        holiday_runs(store),
        list_factors(store),
        list_unresolved(store),
        list_record_notes(store),
        list_waiting(store),
        list_link_notes(store),
        list_no_isin(store),
        list_first_sessions(store),
        list_unexplained(store, cache_dir),
        list_wordings(store, files_dir),
    )
    return Checked(store.name, store.first, store.last, checks, lists)


def write_checks(out_dir: Path, found: Checked) -> None:
    """The reports of one ``check``: what each came to in ``checks.csv``, and what each found in a file of its own."""
    out_dir.mkdir(parents=True, exist_ok=True)
    said: list[tuple[str, ...]] = [("store", found.store, "", "", f"{found.first} to {found.last}")]
    said += [("check", one.name, one.outcome, str(len(one.rows)), one.said) for one in found.checks]
    said += [
        ("list", one.name, "" if one.made else "not_made", str(len(one.rows)) if one.made else "", one.said)
        for one in found.lists
    ]
    reports: list[tuple[str, Sequence[str], Sequence[tuple[str, ...]]]] = [(CHECKS_FILE, CHECK_COLUMNS, said)]
    for one in (*found.checks, *found.lists):
        if isinstance(one, ToRead) and not one.made:
            (out_dir / f"{one.name}.csv").unlink(missing_ok=True)  # an earlier run's would read as this one's
        else:
            reports.append((f"{one.name}.csv", one.columns, one.rows))
    for name, columns, rows in reports:
        with (out_dir / name).open("w", newline="") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(columns)
            writer.writerows(rows)


def _check_command(files_dir: Path, cache_dir: Path) -> int:
    """Run the checks, print what each came to, and end with status 0 only when each of them ran and passed."""
    try:
        found = check(files_dir, cache_dir)
    except (Unreadable, NotHeld) as exc:  # a store that does not read, or a table that names a company it lacks
        logger.error("%s", exc)
        return 1
    checks, lists = found.checks, found.lists
    out_dir = files_dir / CHECK_DIR
    write_checks(out_dir, found)
    print(f"{'store':<8} {found.store}: {found.first} to {found.last}.")
    for one in checks:
        print(f"{OUTCOME_SAID[one.outcome]:<8} {one.name}: {one.said}.")
    for listed in lists:
        print(f"{'to read' if listed.made else 'not made':<8} {listed.name}: {listed.said}.")
    counts = Counter(one.outcome for one in checks)
    made = sum(listed.made for listed in lists)
    print(
        f"{len(checks)} checks: passed {counts['passed']}, differs {counts['differs']}, not run {counts['not_run']}. "
        f"Lists to read: {made}{f', and {len(lists) - made} not made' if made < len(lists) else ''}. "
        f"Each is in {out_dir}"
    )
    if counts["not_run"]:
        print("A check that was not run has not passed: what it compares with is missing.")
    return 0 if counts["passed"] == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
