"""The symbols the strategy may hold, and what the exchange lets it open (ADR-020, ADR-034).

NSE series codes and their parsing, the instrument filter that turns a list
of base symbols into Kite instruments, the ``UniverseSource`` protocol with
its two implementations — a fixed set, and the NSE archives fetch with a
last-good copy under the cache directory — and, on the same pattern, NSE's
daily price-band list, which says which names may be opened (ADR-034).
The list also says each symbol's ISIN and series, which the source keeps
for the comparison with the broker's holdings (ADR-042).
"""

from __future__ import annotations

import csv
import fcntl
import io
import logging
import math
import os
import secrets
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Literal, Protocol

import pandas as pd

from stocks_on_the_move.broker import Instrument
from stocks_on_the_move.context import RunContext, ist_now
from stocks_on_the_move.settings import Settings

logger = logging.getLogger(__name__)


# recognised NSE equity series codes
SERIES_CODES: set[str] = {
    "EQ",
    "BE",
    "BL",
    "BZ",
    "BT",
    "IL",
    "IQ",
    "SM",
    "ST",
    "SZ",  # SME, issuer non-compliant (ADR-034)
    "GC",
    "GS",
    # debt / partly-paid / rights etc.
    "PP",
    "RE",
    "WD",
    "N1",
    "N2",
    "N3",
}


NO_MARKET_SERIES = {"BE", "BZ", "BT", "IL", "IQ", "SM", "ST"}

# Trade-for-trade because the issuer failed its listing obligations, not because the exchange put it under
# surveillance: BZ on the main board, SZ on the SME platform (ADR-034). Never opened; BE is not in this set.
NON_COMPLIANT_SERIES = {"BZ", "SZ"}


def series_of(ts: str) -> str:
    """Extract recognised 2-char NSE series code from a tradingsymbol."""
    ts = ts.upper()
    if "-" in ts:
        _, maybe_series = ts.rsplit("-", 1)
        if maybe_series in SERIES_CODES:
            return maybe_series
    return "EQ"


def base_symbol(ts: str) -> str:
    """Remove trailing '-XX' only when XX is a known NSE series code."""
    ts = ts.upper()
    if "-" in ts:
        root, maybe_series = ts.rsplit("-", 1)
        if maybe_series in SERIES_CODES:
            return root
    return ts


def get_universe(ctx: RunContext, symbols: set[str]) -> list[Instrument]:
    """Universe = NSE equity instruments whose base symbols are in *symbols*."""
    return [
        i
        for i in ctx.broker.instruments("NSE")
        if i.instrument_type == "EQ" and i.segment == "NSE" and base_symbol(i.tradingsymbol) in symbols
    ]


@dataclass(frozen=True)
class Listing:
    """What NSE's list says of a symbol beside its name (ADR-042): empty where the list did not say."""

    isin: str
    series: str


def _cell(value: object) -> str:
    return value.strip().upper() if isinstance(value, str) else ""


def listings_from(df: pd.DataFrame, *, symbol: str, isin: str, series: str) -> dict[str, Listing]:
    """``symbol -> Listing`` from one of NSE's two lists (ADR-042).

    The symbols are the ones the list has always given: its symbol column,
    upper-cased. The ISIN and the series are read from columns named with or
    without spaces around the name, as ``EQUITY_L.csv`` has them, and are
    empty where the list has no such column: the symbols never depend on them.
    A symbol the list names twice keeps only what its rows agree on, so that
    the order of the rows never decides which security a symbol is.
    """
    symbols = df[symbol].str.upper().tolist()
    named = {str(column).strip(): column for column in df.columns}

    def column(name: str) -> list[object]:
        return df[named[name]].tolist() if name in named else [None] * len(symbols)

    if isin not in named:
        logger.warning("NSE's list has no '%s' column; a holding can only be matched by its trading symbol", isin)
    out: dict[str, Listing] = {}
    unsure: set[str] = set()
    for sym, code, ser in zip(symbols, column(isin), column(series), strict=True):
        if not isinstance(sym, str):
            continue
        listing = Listing(_cell(code), _cell(ser))
        seen = out.get(sym)
        if seen is not None and seen != listing:
            unsure.add(sym)
            listing = Listing(
                seen.isin if seen.isin == listing.isin else "", seen.series if seen.series == listing.series else ""
            )
        out[sym] = listing
    if unsure:
        logger.warning(
            "NSE's list names %d symbol(s) more than once and says different things of them; what differs is left "
            "out: %s",
            len(unsure),
            ", ".join(sorted(unsure)),
        )
    return out


def fetch_index_listings(index: str, retries: int = 3) -> dict[str, Listing]:
    """Fetch current constituents for a given NSE index from NSE archives, each with its ISIN and series.

    Keyed by upper-cased symbol; empty if all retries fail.
    """
    url = f"https://archives.nseindia.com/content/indices/ind_{index.lower().replace(' ', '')}list.csv"
    for attempt in range(1, retries + 1):
        try:
            return listings_from(pd.read_csv(url), symbol="Symbol", isin="ISIN Code", series="Series")
        except Exception as exc:
            logger.warning("%s fetch failed (%s) – attempt %d/%d", index, exc, attempt, retries)
            time.sleep(1)
    logger.error("Giving up – empty universe filter")
    return {}


def fetch_nifty_listings(retries: int = 3) -> dict[str, Listing]:
    """Fetch the full list of NSE equities from NSE archives, each with its ISIN and series."""
    # https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv
    url = "https://archives.nseindia.com/content/equities/EQUITY_L.csv"
    for _attempt in range(1, retries + 1):
        try:
            return listings_from(pd.read_csv(url), symbol="SYMBOL", isin="ISIN NUMBER", series="SERIES")
        except Exception as exc:
            logger.error("NIFTY full constituents fetch failed (%s) – empty universe", exc)
            time.sleep(1)
    logger.error("Giving up – empty universe")
    return {}


def nse_universe_listings(settings: Settings) -> dict[str, Listing]:
    """The base symbols the strategy may hold, each with what NSE's list says of it (ADR-042).

    The NIFTY 500 constituents, or every NSE equity.
    """
    if settings.use_full_nifty_universe:
        listed = fetch_nifty_listings()
        logger.info("Using full NIFTY universe: %d symbols", len(listed))
        return listed
    return fetch_index_listings("NIFTY 500")


def nse_universe_symbols(settings: Settings) -> set[str]:
    """Base symbols the strategy may hold: the NIFTY 500 constituents, or every NSE equity."""
    return set(nse_universe_listings(settings))


# ── where the list comes from ────────────────────────────────────────────
class UniverseSource(Protocol):
    def symbols(self) -> set[str]:
        """The base symbols the strategy may hold; empty when none could be found."""
        ...

    def listings(self) -> Mapping[str, Listing]:
        """What the list said of each symbol at the last ``symbols()``; empty where it gave none (ADR-042)."""
        ...


class StaticUniverse:
    """A fixed set of base symbols: the tests' universe, or a hand-picked list.

    It has ISINs only if it is given them (ADR-042): ``listings`` says what
    NSE's list would of any of the members.
    """

    def __init__(self, members: Iterable[str], listings: Mapping[str, Listing] | None = None) -> None:
        self._members = frozenset(m.upper() for m in members)
        self._listings = {symbol.upper(): listing for symbol, listing in (listings or {}).items()}

    def symbols(self) -> set[str]:
        return set(self._members)

    def listings(self) -> dict[str, Listing]:
        return dict(self._listings)


STALE_DAYS = 30
_COPY_HEADER = "# saved "


_LISTING_COLUMNS = ["symbol", "isin", "series"]


def write_atomically(path: Path, text: str) -> None:
    """Write ``text`` to a new file beside ``path`` and rename it over ``path`` (ADR-042).

    A write that is cut short leaves ``path`` as it was, never a shorter file
    that still reads. The new file has a name of its own, so two writers at
    once each rename a whole file and the later one stands.
    """
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)  # the mode a plain write asks for
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


LOCK_WAIT_S = 10.0  # how long a save waits for another run's; after that it gives up, and the run goes on


@contextmanager
def locked(path: Path) -> Iterator[None]:
    """Hold the lock file at ``path`` for the block: one holder at a time, in this process or another (ADR-042).

    The wait is bounded, so a run never hangs on one that is stuck: past
    ``LOCK_WAIT_S`` it raises ``TimeoutError``, which is an ``OSError``.
    The lock goes when the file is closed, and so when its holder dies.
    """
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        deadline = time.monotonic() + LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"{path.name} is held by another run") from None
                time.sleep(0.02)
        yield
    finally:
        os.close(fd)


class NseArchives:
    """The NSE archives list, with a last-good copy under the cache directory (ADR-020).

    A fetch that succeeds writes the list to ``<CACHE_DIR>/universe-<name>.txt``
    with the date on its first line. A fetch that comes back empty falls back to
    that copy with a WARNING naming its age, and a second WARNING past
    ``STALE_DAYS``. With no copy either, the result is empty and the run aborts
    as it always has.

    The ISIN and the series the list gives each symbol are saved in a file of
    their own beside the copy, ``universe-<name>-isin.csv``, and the copy keeps
    its form, one symbol a line, for everything else that reads it (ADR-042).
    That file is used only when it has the copy's date and the copy's symbols;
    otherwise the copy reads as symbols without ISINs.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        fetch: Callable[[Settings], Mapping[str, Listing] | Iterable[str]] = nse_universe_listings,
        today: Callable[[], date] = lambda: ist_now().date(),
    ) -> None:
        self._settings = settings
        self._fetch = fetch
        self._today = today
        self._listings: dict[str, Listing] = {}

    @property
    def copy_path(self) -> Path:
        name = "all-nse" if self._settings.use_full_nifty_universe else "nifty500"
        return Path(self._settings.cache_dir) / f"universe-{name}.txt"

    @property
    def listings_path(self) -> Path:
        return self.copy_path.with_name(f"{self.copy_path.stem}-isin.csv")

    @property
    def lock_path(self) -> Path:
        return self.copy_path.with_name(f"{self.copy_path.stem}.lock")

    def symbols(self) -> set[str]:
        fetched = self._fetch(self._settings)
        fresh = set(fetched)
        if fresh:
            self._listings = dict(fetched) if isinstance(fetched, Mapping) else {}
            self._save(fresh, self._listings)
            return fresh
        self._listings = {}
        saved = self._load()
        if saved is None:
            logger.error("NSE archives unreachable and no saved copy at %s", self.copy_path)
            return set()
        saved_on, members = saved
        age = (self._today() - saved_on).days
        logger.warning(
            "NSE archives unreachable; using the %d symbols saved on %s (%d days old)", len(members), saved_on, age
        )
        if age > STALE_DAYS:
            logger.warning("That copy is more than %d days old; the index may have changed since", STALE_DAYS)
        self._listings = self._load_listings(saved_on, members)
        return members

    def listings(self) -> dict[str, Listing]:
        """What the list said of each symbol at the last ``symbols()``: from the fetch, or from beside the copy."""
        return dict(self._listings)

    def saved_symbols(self) -> set[str] | None:
        """The last-good copy's members without a fetch, for tools that must not go online (ADR-023)."""
        saved = self._load()
        return None if saved is None else saved[1]

    def _save(self, members: set[str], listings: Mapping[str, Listing]) -> None:
        """Save the list as one pair of files, one run at a time; the fetch is done before the lock is asked for."""
        try:
            self.copy_path.parent.mkdir(parents=True, exist_ok=True)
            with locked(self.lock_path):
                self._write_pair(members, listings)
        except OSError as exc:
            logger.warning("Could not save the universe copy to %s (%s)", self.copy_path, exc)

    def _write_pair(self, members: set[str], listings: Mapping[str, Listing]) -> None:
        # The ISINs beside the copy belong to the list it holds now. They go before the new copy is in
        # place, so that they are never read with it: on the same day, with the same symbols, nothing
        # else would tell them apart. If they cannot be removed, the copy and they stay as they were.
        self.listings_path.unlink(missing_ok=True)
        lines = [f"{_COPY_HEADER}{self._today().isoformat()}", *sorted(members)]
        write_atomically(self.copy_path, "\n".join(lines) + "\n")
        if not listings:  # a list fetched as symbols alone has no ISINs to save
            return
        try:
            out = io.StringIO()
            out.write(f"{_COPY_HEADER}{self._today().isoformat()}\n")
            writer = csv.writer(out, lineterminator="\n")
            writer.writerow(_LISTING_COLUMNS)
            writer.writerows((symbol, listings[symbol].isin, listings[symbol].series) for symbol in sorted(listings))
            write_atomically(self.listings_path, out.getvalue())
        except OSError as exc:
            logger.warning("Could not save the universe's ISINs to %s (%s)", self.listings_path, exc)

    def _load(self) -> tuple[date, set[str]] | None:
        try:
            text = self.copy_path.read_text()
        except OSError:
            return None
        head, _, body = text.partition("\n")
        if not head.startswith(_COPY_HEADER):
            logger.warning("Ignoring the universe copy at %s: no date line", self.copy_path)
            return None
        try:
            saved_on = date.fromisoformat(head[len(_COPY_HEADER) :].strip())
        except ValueError:
            logger.warning("Ignoring the universe copy at %s: unreadable date line", self.copy_path)
            return None
        return saved_on, {line.strip().upper() for line in body.splitlines() if line.strip()}

    def _load_listings(self, saved_on: date, members: set[str]) -> dict[str, Listing]:
        """The ISINs saved beside the copy, when they are the copy's: its date and its symbols (ADR-042)."""
        read = self._read_listings(saved_on, members)
        if isinstance(read, str):
            logger.warning(
                "The saved universe has no ISINs to go with it (%s: %s); a holding can only be matched by its "
                "trading symbol",
                self.listings_path.name,
                read,
            )
            return {}
        return read

    def _read_listings(self, saved_on: date, members: set[str]) -> dict[str, Listing] | str:
        """The file's listings, or the reason it is not the copy's."""
        try:
            text = self.listings_path.read_text()
        except FileNotFoundError:
            return "no such file"
        except (OSError, UnicodeDecodeError):
            return "it cannot be read"
        head, _, body = text.partition("\n")
        if not head.startswith(_COPY_HEADER) or head[len(_COPY_HEADER) :].strip() != saved_on.isoformat():
            return "not saved with the copy"
        out: dict[str, Listing] = {}
        try:
            rows = csv.DictReader(io.StringIO(body), strict=True)
            if rows.fieldnames != _LISTING_COLUMNS:
                return "not in the form expected"
            for row in rows:
                symbol, isin, series = (row.get(name) for name in _LISTING_COLUMNS)
                if not symbol or isin is None or series is None or None in row:
                    return "not in the form expected"
                key = symbol.strip().upper()
                if key in out:
                    return "it names a symbol twice"
                out[key] = Listing(isin.strip().upper(), series.strip().upper())
        except csv.Error:
            return "not in the form expected"
        if set(out) != members:
            return "it lists other symbols than the copy"
        return out


# ── the price bands: what the exchange lets us open (ADR-034) ────────────
BandSource = Literal["fresh", "copy", "fallback", "static"]
BandTable = dict[tuple[str, str], float]


@dataclass(frozen=True)
class PriceBands:
    """The operative daily price band per ``(symbol, series)``, in percent, from NSE's ``sec_list`` (ADR-034).

    ``math.inf`` is "No Band", the F&O names. ``as_of`` is the date of the file
    the bands came from and ``source`` the rung that produced them: ``fresh``
    from the archive, ``copy`` from the last-good file under the cache
    directory, ``fallback`` when neither could be had and the rules stand in
    with the series, or ``static`` for a lookup a test or a backtest supplied.
    """

    bands: Mapping[tuple[str, str], float]
    as_of: date | None
    source: BandSource

    @property
    def fallback(self) -> bool:
        return self.source == "fallback"

    def band_of(self, tradingsymbol: str) -> float | None:
        """The band for a Kite tradingsymbol, matched on base symbol and series; ``None`` when unknown.

        When the exact pair is missing — Kite and the list can disagree on the
        series for a day around a transfer — the symbol alone decides if it
        names exactly one row.
        """
        symbol = base_symbol(tradingsymbol)
        exact = self.bands.get((symbol, series_of(tradingsymbol)))
        if exact is not None:
            return exact
        matches = [band for (sym, _), band in self.bands.items() if sym == symbol]
        return matches[0] if len(matches) == 1 else None


NO_BANDS = PriceBands({}, None, "static")  # permissive: nothing is banded and nothing falls back to the series

BAND_URL = "https://nsearchives.nseindia.com/content/equities/sec_list_{ddmmyyyy}.csv"
BAND_WALKBACK_DAYS = 7  # the run date's file appears after the day: a Monday reaches Friday, a long weekend further
BAND_STALE_DAYS = 10  # one weekly surveillance review plus a run's grace: the file is daily and the run weekly
_FETCH_TIMEOUT = 15.0
# NSE's archive holds a connection from Python's default agent open indefinitely; a browser's returns at once.
_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
)
_BAND_HEADER = "# as of "


def fetch_text(url: str) -> str:
    """The body at ``url`` as text; ``urllib.error.HTTPError`` on a 404, ``URLError`` or ``OSError`` on transport."""
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT, "Accept": "text/csv,*/*"})
    with urllib.request.urlopen(request, timeout=_FETCH_TIMEOUT) as response:
        return response.read().decode("utf-8-sig")


def parse_bands(text: str) -> BandTable:
    """``(symbol, series) -> band`` from the list's CSV; "No Band" is ``inf``, an unreadable band skips its row."""
    out: BandTable = {}
    for raw in csv.DictReader(io.StringIO(text)):
        row = {(key or "").strip(): (value or "").strip() for key, value in raw.items()}
        symbol, series, band = row.get("Symbol", "").upper(), row.get("Series", "").upper(), row.get("Band", "")
        if not symbol or not series:
            continue
        if band.lower().startswith("no band"):
            out[(symbol, series)] = math.inf
            continue
        try:
            out[(symbol, series)] = float(band)
        except ValueError:
            logger.debug("Price-band row for %s-%s has no readable band (%r); skipped", symbol, series, band)
    return out


def fetch_price_bands(today: date, *, get: Callable[[str], str] = fetch_text) -> tuple[date, BandTable] | None:
    """The most recent ``sec_list`` within ``BAND_WALKBACK_DAYS`` of ``today``, with its date; ``None`` when none came.

    A 404 is a weekend, a holiday or a file not yet published, and the walk
    goes on to the day before. Any other failure is the network, not the
    date, so the walk stops there and the caller falls back to its copy.
    """
    for back in range(BAND_WALKBACK_DAYS + 1):
        day = today - timedelta(days=back)
        url = BAND_URL.format(ddmmyyyy=day.strftime("%d%m%Y"))
        try:
            text = get(url)
        except urllib.error.HTTPError as exc:
            logger.debug("No price-band file for %s (HTTP %s)", day, exc.code)
            continue
        except Exception as exc:
            logger.warning("Price-band fetch for %s failed (%s: %s)", day, type(exc).__name__, exc)
            return None
        bands = parse_bands(text)
        if bands:
            return day, bands
        logger.warning("Price-band file for %s held no readable rows", day)
    return None


class NsePriceBands:
    """NSE's daily price-band list, with a last-good copy under the cache directory (ADR-034).

    A fetch that succeeds writes the list to ``<CACHE_DIR>/price-bands.csv``
    with the file's own date on its first line. A fetch that fails uses that
    copy with a WARNING naming its age, and a second WARNING past
    ``BAND_STALE_DAYS``. With no copy either, the result is the ``fallback``
    rung: the rules stand in with the series and the run goes on.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        fetch: Callable[[date], tuple[date, BandTable] | None] = fetch_price_bands,
        today: Callable[[], date] = lambda: ist_now().date(),
    ) -> None:
        self._settings = settings
        self._fetch = fetch
        self._today = today

    @property
    def copy_path(self) -> Path:
        return Path(self._settings.cache_dir) / "price-bands.csv"

    def bands(self) -> PriceBands:
        today = self._today()
        fresh = self._fetch(today)
        if fresh is not None:
            as_of, bands = fresh
            self._save(as_of, bands)
            logger.info("Price bands: %d names as of %s", len(bands), as_of)
            return PriceBands(bands, as_of, "fresh")
        saved = self._load()
        if saved is None:
            logger.error(
                "NSE price bands unreachable and no saved copy at %s; the series stands in for the band this run",
                self.copy_path,
            )
            return PriceBands({}, None, "fallback")
        as_of, bands = saved
        age = (today - as_of).days
        logger.warning(
            "NSE price bands unreachable; using the %d names saved as of %s (%d days old)", len(bands), as_of, age
        )
        if age > BAND_STALE_DAYS:
            logger.warning("That copy is more than %d days old; a name banded since is not in it", BAND_STALE_DAYS)
        return PriceBands(bands, as_of, "copy")

    def _save(self, as_of: date, bands: Mapping[tuple[str, str], float]) -> None:
        try:
            self.copy_path.parent.mkdir(parents=True, exist_ok=True)
            lines = [f"{_BAND_HEADER}{as_of.isoformat()}", "symbol,series,band"]
            lines += [f"{symbol},{series},{band}" for (symbol, series), band in sorted(bands.items())]
            self.copy_path.write_text("\n".join(lines) + "\n")
        except OSError as exc:
            logger.warning("Could not save the price-band copy to %s (%s)", self.copy_path, exc)

    def _load(self) -> tuple[date, BandTable] | None:
        try:
            text = self.copy_path.read_text()
        except OSError:
            return None
        head, _, body = text.partition("\n")
        if not head.startswith(_BAND_HEADER):
            logger.warning("Ignoring the price-band copy at %s: no date line", self.copy_path)
            return None
        try:
            as_of = date.fromisoformat(head[len(_BAND_HEADER) :].strip())
        except ValueError:
            logger.warning("Ignoring the price-band copy at %s: unreadable date line", self.copy_path)
            return None
        bands: BandTable = {}
        for row in csv.DictReader(io.StringIO(body)):
            try:
                bands[(row["symbol"], row["series"])] = float(row["band"])
            except (KeyError, TypeError, ValueError):
                continue
        return as_of, bands
