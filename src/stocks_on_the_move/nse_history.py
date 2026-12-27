"""NSE's own daily files, fetched and kept whole (ADR-039).

Three files a day from ``nsearchives.nseindia.com``, where the exchange
published them: the price file on its old path and on its new one, and the
"PR" bundle that holds the corporate-action records and the NIFTY 50's own
row. ``fetch`` asks for every calendar day of a range, one request at a time,
and keeps what comes under ``NSE_FILES_DIR``, beside a log of what the archive
answered. The store a replay reads is built from these files by a later step;
what a day's files amount to, a session or a holiday or a gap, is decided
here by ``day_state``.

Never part of a run. Nothing the weekly run imports reaches this module, and
this module imports neither the broker nor a ledger: it reads public files
and writes a cache that can be fetched again.

    python -m stocks_on_the_move.nse_history fetch --from 2010-01-01
"""

from __future__ import annotations

import argparse
import csv
import io
import logging
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal, get_args
from zoneinfo import ZoneInfo

from stocks_on_the_move.logging_setup import configure_logging
from stocks_on_the_move.settings import Settings, SettingsError

logger = logging.getLogger(__name__)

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

LOG_FILE = "fetch_log.csv"
LOG_COLUMNS = ("day", "kind", "answer", "asked_on", "detail")
SYMBOL_CHANGES_FILE = "symbol-changes.csv"
COVERAGE_COLUMNS = ("day", "state", "price", "bundle")
LISTED = 20  # days named in the closing report before it says how many more

Kind = Literal["old", "new", "bundle"]
Answer = Literal["held", "absent", "failed"]  # of one request: the file is kept, the archive has none, neither
InHand = Literal["held", "absent", "unsettled", "failed"]  # of one day's price file or bundle, over all it was asked on
Get = Callable[[str], tuple[int, bytes]]
Sleep = Callable[[float], None]

# What a day's price file and its bundle were found to hold. The first two of each need the file read.
PriceFound = Literal["kept", "none_kept", "absent", "failed", "unreadable"]
BundleFound = Literal["index", "no_index", "many_index", "absent", "failed", "unreadable"]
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
    with exactly one NIFTY 50 row. A holiday has neither. A file in hand that
    cannot be read, a bundle with more than one such row among them, is
    ``unreadable``. Everything else is ``missing``: a request that failed, or
    one of the two without the other.
    """
    if price == "unreadable" or bundle in ("unreadable", "many_index"):
        return "unreadable"
    if price == "failed" or bundle == "failed":
        return "missing"
    if price == "kept" and bundle == "index":
        return "session"
    if price in ("none_kept", "absent") and bundle in ("no_index", "absent"):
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
    args = parser.parse_args(argv)

    configure_logging("INFO")
    try:
        settings = Settings.from_env()
    except SettingsError as exc:
        logger.error("%s", exc)
        return 2
    configure_logging(settings.log_level)

    today = datetime.now(IST).date()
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

    files_dir = Path(settings.nse_files_dir)
    refused = fetch_symbol_changes(files_dir, get=http_get)
    if refused is None:
        logger.info("Symbol-change list saved to %s", files_dir / SYMBOL_CHANGES_FILE)
    else:
        logger.warning("Symbol-change list not refreshed (%s); the copy in hand, if any, stands", refused)
    counts = fetch(
        files_dir, args.start, end, today=today, get=http_get, sleep=time.sleep, pause=args.pause, again=args.again
    )
    logger.info(
        "Asked for %d files: %d kept, %d the archive does not have, %d failed",
        counts.asked,
        counts.held,
        counts.absent,
        counts.failed,
    )
    settled = report(files_dir, args.start, end)
    return 0 if settled and refused is None and not counts.stopped else 1


if __name__ == "__main__":
    raise SystemExit(main())
