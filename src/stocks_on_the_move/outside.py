"""The record of the shares in the account that are not the strategy's (ADR-053).

``outside_holdings.json``, a state file at the root of ``RUNS_DIR``, has the
client id of the account it belongs to and, for each holding the owner has
confirmed as not the strategy's, its ISIN, the symbol Kite gave it, its NSE
symbol without the series and the date it was confirmed. It holds no
quantity, no price and no value, and what is in it is never logged.

A run reads it and never writes it. ``needed`` is a run's question at step
2: the record, ``None`` where the account never had one, or an
``OutsideRecordError`` that ends the run where one is needed and cannot be
relied on. ``exclusively`` is the lock the command holds while it writes, and
``beside_the_command`` the one a run holds from step 2 to its end.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from stocks_on_the_move.context import RunContext
from stocks_on_the_move.files import locked, read_regular, write_atomically
from stocks_on_the_move.ledger import OUTSIDE_MARK, read_state
from stocks_on_the_move.settings import Settings
from stocks_on_the_move.universe import ISIN

logger = logging.getLogger(__name__)

VERSION = 1
NAME = re.compile(r"[A-Z0-9&*._-]+")  # a trading symbol as Kite and NSE spell them, upper-cased
_ENTRY_KEYS = {"isin", "symbol", "nse_symbol", "confirmed"}


class OutsideRecordError(RuntimeError):
    """The record of what is not the strategy's is needed and cannot be relied on: no run goes on without it."""


@dataclass(frozen=True)
class Entry:
    """A security the owner has confirmed as not the strategy's."""

    isin: str
    symbol: str  # as Kite gave it on the day
    nse_symbol: str  # without the series; empty for a security NSE does not name
    confirmed: date


@dataclass(frozen=True)
class OutsideRecord:
    """The entries, and the account they are of. Neither is ever shown by ``repr``."""

    account: str = field(repr=False)
    entries: tuple[Entry, ...] = field(default=(), repr=False)

    def to_json(self) -> str:
        entries = [
            {"isin": e.isin, "symbol": e.symbol, "nse_symbol": e.nse_symbol, "confirmed": e.confirmed.isoformat()}
            for e in sorted(self.entries, key=lambda e: (e.symbol, e.isin))
        ]
        return json.dumps({"version": VERSION, "account": self.account, "holdings": entries}, indent=2) + "\n"

    @classmethod
    def from_json(cls, text: str) -> OutsideRecord:
        """The record ``text`` holds; ``ValueError`` for anything that is not exactly one. The error quotes nothing."""
        data = json.loads(text, object_pairs_hook=_no_key_twice)
        if not isinstance(data, dict) or set(data) != {"version", "account", "holdings"}:
            raise ValueError("not a record of outside holdings")
        if type(data["version"]) is not int or data["version"] != VERSION:
            raise ValueError("a record of another version")
        account, rows = data["account"], data["holdings"]
        if not isinstance(account, str) or not account.strip() or not isinstance(rows, list):
            raise ValueError("a record without its account or its holdings")
        entries = tuple(_entry(row) for row in rows)
        if len({entry.isin for entry in entries}) != len(entries):
            raise ValueError("a record that names an ISIN twice")
        return cls(account, entries)


def _no_key_twice(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a key given twice")
    return out


def _entry(row: Any) -> Entry:
    if not isinstance(row, dict) or set(row) != _ENTRY_KEYS or not all(isinstance(v, str) for v in row.values()):
        raise ValueError("an entry that is not one")
    if not ISIN.fullmatch(row["isin"]) or not NAME.fullmatch(row["symbol"]):
        raise ValueError("an entry without an ISIN or a symbol")
    if row["nse_symbol"] and not NAME.fullmatch(row["nse_symbol"]):
        raise ValueError("an entry whose NSE symbol is none")
    return Entry(row["isin"], row["symbol"], row["nse_symbol"], date.fromisoformat(row["confirmed"]))


def read_record(path: Path) -> OutsideRecord | None:
    """The record at ``path``, ``None`` where nothing is there; an ``OutsideRecordError`` for anything else.

    What stands there is read only if it is a regular file: a link is not
    followed, for what it points at is not the file that was backed up.
    """
    try:
        return OutsideRecord.from_json(read_regular(path))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as exc:  # the type alone: what is in the file is the account's
        why = type(exc).__name__
        raise OutsideRecordError(f"{path} cannot be read as the record of outside holdings ({why})") from None


def text_of(record: OutsideRecord) -> str:
    """The record as it is written; ``ValueError`` for one this module's own reader would not take as it is."""
    text = record.to_json()
    if set(OutsideRecord.from_json(text).entries) != set(record.entries):
        raise ValueError("a record that does not read back as it is")
    return text


def write_record(path: Path, record: OutsideRecord) -> None:
    """Replace the record whole, readable by its owner alone. The caller holds the lock.

    One that would not be read back is a ``ValueError``, and the record that
    was there stays.
    """
    text = text_of(record)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomically(path, text, mode=0o600)


def applies(settings: Settings) -> bool:
    """Whether a run asks for the record: one that could send orders, and a plan of one, a kill switch among them.

    A paper run and a plan of one trade nothing in the account, and a replay
    has none.
    """
    return settings.allow_kite_execution


def needed(ctx: RunContext) -> OutsideRecord | None:
    """The record this run goes by, ``None`` where the account never had one. Step 2's first question (ADR-053).

    Raises ``OutsideRecordError``, after one ERROR line, where a record is
    needed and cannot be relied on: a file that cannot be read, one of
    another account, an account Kite did not name, no file though the state
    file says there was one, and no file with a state file that cannot be
    read and so does not say. A paper run asks one thing alone, whether the
    state file it will write can be read, since writing over one that cannot
    would lose the mark.
    """
    s = ctx.settings
    try:
        if applies(s):
            record = _reliable(Path(s.outside_holdings_file), s.state_file, ctx.broker.account())
            if record is not None:
                logger.info("There is a record of outside holdings, and it is this account's (ADR-053)")
            return record
        if not s.plan_only:
            _marked(s.state_file)
    except OutsideRecordError as exc:
        logger.error("%s. Nothing is sent and nothing is booked (ADR-053)", exc)
        raise
    return None


def _reliable(path: Path, state_file: str, account: str) -> OutsideRecord | None:
    record = read_record(path)
    if record is None:
        if _marked(state_file):
            raise OutsideRecordError(
                f"{path} is not there, and {state_file} says that it was made: put it back from a backup, or make "
                "it again with stocks-on-the-move-outside"
            )
        return None
    if not account:
        raise OutsideRecordError(
            f"Kite did not say whose account this is, so {path} cannot be held against it: log in again with "
            "KITE_FORGET_SESSION=1"
        )
    if account != record.account:
        raise OutsideRecordError(f"{path} is the record of another account")
    return record


def _marked(state_file: str) -> bool:
    """Whether the state file says that a record was made; an error where it is there and does not say."""
    try:
        return OUTSIDE_MARK in read_state(state_file)
    except (OSError, ValueError, RecursionError) as exc:
        raise OutsideRecordError(
            f"{state_file} cannot be read ({type(exc).__name__}), so it does not say whether there is a record of "
            "outside holdings: put it back from a backup, or remove it if there never was one"
        ) from None


# ── the lock ─────────────────────────────────────────────────────────────
def lock_path(settings: Settings) -> Path:
    path = Path(settings.outside_holdings_file)
    return path.with_name(f"{path.name}.lock")


@contextmanager
def beside_the_command(settings: Settings) -> Iterator[None]:
    """Hold a run's share of the lock for the block, so that the record does not change under it (ADR-053).

    A plan takes none: it writes no state, and what it decides is not sent.
    A run that does not get it within the wait ends, since it could not say
    which record it goes by.
    """
    if settings.plan_only:
        yield
        return
    with _taken(settings, shared=True, held_by="stocks-on-the-move-outside is writing the record"):
        yield


@contextmanager
def exclusively(settings: Settings) -> Iterator[None]:
    """Hold the lock alone for the block: no run and no other use of the command goes on beside it."""
    with _taken(settings, shared=False, held_by="a run, or another use of this command, is going"):
        yield


@contextmanager
def _taken(settings: Settings, *, shared: bool, held_by: str) -> Iterator[None]:
    path = lock_path(settings)
    lock = locked(path, shared=shared)
    try:
        os.makedirs(path.parent, exist_ok=True)
        lock.__enter__()
    except OSError as exc:
        why = held_by if isinstance(exc, TimeoutError) else type(exc).__name__
        message = f"{path} could not be locked ({why})"
        logger.error("%s. Nothing is sent and nothing is booked (ADR-053)", message)
        raise OutsideRecordError(message) from None
    try:
        yield
    finally:
        lock.__exit__(None, None, None)
