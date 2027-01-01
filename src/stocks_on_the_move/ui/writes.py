"""The console's three file writes: promote the next portfolio, record a cashflow (ADR-031), save ``.env`` (ADR-061).

Everything else in the package reads. ``tests/test_ui.py`` scans the package
for calls that write and expects them in this module alone, so no path that
was not meant to can touch the ledger cash is reconstructed from, the
strategy's own state file or a run directory; the ledger of fills is not even
named here, and the test checks that too.
"""

from __future__ import annotations

import csv
import os
import re
import shutil
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal

from stocks_on_the_move.files import locked, read_regular, write_atomically
from stocks_on_the_move.ledger import append_cashflow
from stocks_on_the_move.ui.configuration import digest_of
from stocks_on_the_move.ui.runs import RunInfo, newest_booking_run, read_csv

RUN_GOING = "a booking run is going; it rewrites the next portfolio when it finishes"


class NotAPortfolio(ValueError):
    """The file is there and does not read as rows of a symbol and a quantity."""


def _portfolio(path: Path) -> dict[str, str]:
    """The quantity of each symbol, as the next run would read it, and empty for a file that is not there.

    Stricter than the run: a line with more or less than a symbol and a whole
    number, a blank one, or a symbol named twice is no portfolio. The run
    would stop at some of these and pass over others, and a copy of either
    is not to be made from here.
    """
    found: dict[str, str] = {}
    try:
        with path.open(newline="") as handle:
            for name, quantity in csv.reader(handle):
                symbol, held = name.strip().upper(), int(quantity)
                if not symbol or symbol in found or held < 0:
                    raise ValueError(name)
                found[symbol] = str(held)
    except FileNotFoundError:
        return {}
    except (ValueError, OSError, csv.Error):
        raise NotAPortfolio(f"{path.name} does not read as a portfolio: look at the file") from None
    return found


def holdings(after: dict[str, object], current_path: Path, next_path: Path) -> list[dict[str, str]]:
    """One row per symbol of any of the three: what the run left, the current portfolio and the next one.

    ``after`` has the units of a liquid fund beside the stocks, as the two files do (ADR-056).
    """
    left = {symbol: str(quantity) for symbol, quantity in after.items()}
    current, following = _portfolio(current_path), _portfolio(next_path)
    return [
        {
            "symbol": symbol,
            "after that run": left.get(symbol, ""),
            "current": current.get(symbol, ""),
            "next": following.get(symbol, ""),
        }
        for symbol in sorted({*left, *current, *following})
    ]


def portfolio_diff(current_path: Path, next_path: Path) -> list[dict[str, str]]:
    """One row per symbol in either file: its current and next quantity and the kind of change."""
    current, following = _portfolio(current_path), _portfolio(next_path)
    rows = []
    for symbol in sorted(set(current) | set(following)):
        before, after = current.get(symbol, ""), following.get(symbol, "")
        if before == after:
            change = "same"
        elif not before:
            change = "new"
        elif not after:
            change = "closed"
        else:
            change = "changed"
        rows.append({"symbol": symbol, "current": before, "next": after, "change": change})
    return rows


@dataclass(frozen=True)
class Promotion:
    """Whether the copy is offered, and the reason when it is not, with what kind of reason it is."""

    allowed: bool
    reason: str
    kind: Literal["due", "done", "not_yet", "refused"]  # refused: something is to be looked at first
    going: str = ""  # the booking run that holds it back, by its identity


def promotion_check(current_path: Path, next_path: Path, runs: Iterable[RunInfo]) -> Promotion:
    """The copy is offered only for the file the newest completed booking run wrote, with no booking run going."""
    runs = list(runs)
    going = next((r.id for r in runs if r.books and r.display_status == "running"), "")
    if going:
        return Promotion(False, RUN_GOING, "not_yet", going)
    newest = newest_booking_run(runs)
    if newest is None:
        return Promotion(False, "no completed booking run yet", "not_yet")
    if not next_path.is_file():
        return Promotion(False, f"{next_path} does not exist", "refused")
    if "portfolio_after.csv" not in newest.files:
        why = f"the newest completed booking run ({newest.id}) left no portfolio_after.csv to hold {next_path.name} to"
        return Promotion(False, why, "refused")
    try:
        following, current = _portfolio(next_path), _portfolio(current_path)
        left = _portfolio(newest.path / "portfolio_after.csv")
    except NotAPortfolio as exc:
        return Promotion(False, str(exc), "refused")
    if left != following:
        why = f"{next_path.name} is not what the newest completed booking run ({newest.id}) wrote"
        return Promotion(False, why, "refused")
    if current_path.is_file() and current_path.stat().st_mtime >= next_path.stat().st_mtime:
        why = f"{current_path.name} is newer than {next_path.name}: nothing new to promote"
        return Promotion(False, why, "done" if current == following else "refused")
    return Promotion(True, f"copies {next_path} over {current_path}", "due")


def promote(current_path: Path, next_path: Path) -> None:
    """Copy next over current: the operator's act between step 12 and the next run's step 2, the same bytes."""
    current_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(next_path, current_path)


# Plain, or with commas as they are put in India (12,34,567) or in the west (1,234,567), and at most two decimals
AMOUNT = re.compile(r"[+-]?(?:\d+|\d{1,2}(?:,\d{2})*,\d{3}|\d{1,3}(?:,\d{3})+)(?:\.\d{1,2})?", re.ASCII)


class NoNote(ValueError):
    """A cash flow that says nothing of what it is."""


class LedgerMoved(RuntimeError):
    """The cash ledger has not the rows that the form was drawn over."""


def amount_of(text: str) -> float:
    """The amount that was typed, or a refusal: one that is read as another is worse than none (ADR-064)."""
    typed = text.strip()
    if not AMOUNT.fullmatch(typed):
        raise ValueError(f"{typed or 'nothing'!r} is no amount. Write it like 25000, 1,25,000.50 or -1500")
    exact = Decimal(typed.replace(",", ""))
    if exact == 0:
        raise ValueError("the amount is nought: a deposit is above it, a withdrawal below")
    if Decimal(f"{float(exact):.2f}") != exact:  # what the ledger's writer would put down
        raise ValueError(f"{typed} is too large to be recorded to the paise")
    return float(exact)


def record_cashflow(path: Path, day: date, amount: str, note: str, *, over: int) -> int:
    """Append one deposit (+) or withdrawal (-) row through the ledger module; its number in the ledger, from 1.

    ``over`` is how many rows the form was drawn over. The caller holds the
    lock of the console's acts, so the same form sent twice appends one row.
    """
    value = amount_of(amount)
    if not note.strip():
        raise NoNote("a note is required: it is all that explains the row")
    if len(read_csv(path).rows) != over:
        raise LedgerMoved
    append_cashflow(str(path), day, value, note.strip())
    return over + 1


class EnvFileMoved(RuntimeError):
    """The file is not the one that was reviewed."""


def env_file(path: Path, text: str, *, over: str) -> None:
    """Put ``text`` in the place of the ``.env`` at ``path``, where that still has the digest ``over``.

    A link is followed first, so it goes on pointing at the file, and two
    consoles that reach it by two names share its lock: the later of them
    finds the earlier one's text. An editor takes no lock, so all is looked at
    once more when the new one is whole and only the rename is left: that
    ``path`` still leads to this file, its text, and its mode. The new one is
    made beside it, with that mode, and never more open than it.
    """
    real = Path(os.path.realpath(path))

    def mode_as_reviewed() -> int:
        try:
            if Path(os.path.realpath(path)) == real and digest_of(read_regular(real)) == over:
                return stat.S_IMODE(real.stat().st_mode)
        except (OSError, UnicodeDecodeError):
            pass  # gone, or none that reads: not the one that was reviewed either
        raise EnvFileMoved

    replaced = False
    try:
        with locked(real.with_name(f"{real.name}.lock")):
            mode = mode_as_reviewed()

            def last_look() -> None:
                if mode_as_reviewed() != mode:
                    raise EnvFileMoved

            write_atomically(real, text, newline="", mode=mode, exact=True, encoding="utf-8", last_look=last_look)
            replaced = True
    except OSError:
        if not replaced:  # to let the lock go is the one step after the rename, and no error of it undoes that
            raise
