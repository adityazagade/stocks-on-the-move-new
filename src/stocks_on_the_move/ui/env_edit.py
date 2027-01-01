"""What of ``.env`` can be changed from the Settings page, and the review of a change before it is made (ADR-061).

Nothing here writes: a review is the whole of what a save would do, worked
out beforehand, and ``writes.env_file`` is given its text.
"""

from __future__ import annotations

import secrets
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from stocks_on_the_move.artifacts import settings_snapshot
from stocks_on_the_move.settings import EXAMPLE_SECTIONS
from stocks_on_the_move.ui import envfile
from stocks_on_the_move.ui.configuration import SETTING_NAMES, Configuration, made_from

CREDENTIALS = ("KITE_API_KEY", "KITE_API_SECRET")  # on no form and in no answer; the page says whether each is set
FOR_ONE_RUN = ("KILL_SWITCH", "FORCE_RESIZE", "ENV_CASHFLOW", "CASHFLOW_NOTE")  # to be taken out, and never put in
ACCOUNT_FILES = (
    "PORTFOLIO_FILE",
    "OUT_FILE",
    "CASH_LEDGER_FILE",
    "TRADES_LEDGER_FILE",
    "STATE_FILE",
    "OUTSIDE_HOLDINGS_FILE",
)
# The console and the commands write, replace or delete what these name, so they are changed by hand.
BY_HAND = (*ACCOUNT_FILES, "KITE_SESSION_FILE", "CACHE_DIR", "NSE_FILES_DIR")
EDITABLE = tuple(
    name.upper()
    for _, names in EXAMPLE_SECTIONS
    for name in names
    if name.upper() not in {*CREDENTIALS, *FOR_ONE_RUN, *BY_HAND}
)


def shown(value: Any) -> str:
    """A value as it is typed in the file."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


class NotAChange(ValueError):
    """What was sent is not a change that this page makes. The message names a setting and never a value."""


@dataclass(frozen=True)
class Change:
    """One name of the file. ``None`` is a name that the file does not have."""

    name: str
    before: str | None
    after: str | None


@dataclass(frozen=True)
class AccountFile:
    name: str
    before: str
    after: str
    pinned: bool  # by a setting of its own, and not by RUNS_DIR


@dataclass(frozen=True)
class Review:
    """A change as it was shown, kept by the console until it is saved or dropped."""

    after: Configuration = field(repr=False)  # the console as it would be, its file's text with it
    over: str  # the digest of the file that the change is to
    changes: tuple[Change, ...]
    follows: tuple[Change, ...]  # settings that nobody typed and that come out otherwise
    account: tuple[AccountFile, ...]  # where RUNS_DIR is changed: each of the six
    runs_dir_is_there: bool
    mode_before: str
    mode_after: str
    identity: str = field(default_factory=lambda: secrets.token_hex(16))

    @property
    def needs_the_word(self) -> bool:
        """A booking run would be live and is not now, whatever it is that makes it so."""
        return self.mode_after == "live" and self.mode_before != "live"

    @property
    def typed(self) -> dict[str, str]:
        return {change.name: change.after or "" for change in self.changes}


def asked_for(c: Configuration, posted: Mapping[str, str], take_out: Iterable[str]) -> dict[str, str | None]:
    """The names to change, each with its new value or ``None`` to take its line out. ``NotAChange`` for any other."""
    if c.file is None:
        raise NotAChange("The console was started without --env-file, and edits none.")
    written = c.file.text.values
    changes: dict[str, str | None] = {}
    for name, typed in posted.items():
        _may_change(c, name, EDITABLE)
        before = written.get(name, "")
        if typed == before:
            continue
        if not envfile.can_be_written(typed):
            raise NotAChange(f"{name}: {envfile.CANNOT_BE_WRITTEN}.")
        value = typed.strip()
        if value != before.strip():
            changes[name] = value or None
    for name in take_out:
        _may_change(c, name, FOR_ONE_RUN)
        if name in written:
            changes[name] = None
    if not changes:
        raise NotAChange("Nothing was changed.")
    return changes


def _may_change(c: Configuration, name: str, allowed: Collection[str]) -> None:
    if name not in allowed:
        raise NotAChange(f"{name if name in SETTING_NAMES else 'A name that was sent'} is not changed from this page.")
    if name in c.outside:
        raise NotAChange(f"{name} was set outside the file, and that wins over what the file says.")


def review(c: Configuration, changes: Mapping[str, str | None]) -> Review:
    """The whole of the change, worked out. ``EnvFileError`` or ``SettingsError`` where it cannot be made."""
    assert c.file is not None
    text = envfile.changed(c.file.text, changes, SETTING_NAMES)
    after = made_from(c.outside, replace(c.file, text=text))
    written = c.file.text.values
    was, becomes = settings_snapshot(c.settings), settings_snapshot(after.settings)
    moved = "RUNS_DIR" in changes
    return Review(
        after=after,
        over=c.file.digest,
        changes=tuple(Change(name, written.get(name), value) for name, value in changes.items()),
        follows=tuple(
            Change(name, shown(was[name]), shown(value))
            for name, value in becomes.items()
            if name not in changes and not (moved and name in ACCOUNT_FILES) and value != was[name]
        ),
        account=tuple(
            AccountFile(name, shown(was[name]), shown(becomes[name]), pinned=name in after.environment)
            for name in ACCOUNT_FILES
        )
        if moved
        else (),
        runs_dir_is_there=Path(after.settings.runs_dir).is_dir(),
        mode_before=c.band.booking_mode,
        mode_after=after.band.booking_mode,
    )
