"""What the console goes by, as one object that is replaced whole (ADR-061).

The environment the console was started with, *what was set outside*, and the
one ``.env`` it was given make the settings, the band, what a child receives
and the token. A page and an act take the object once and go by it to their
end, so neither is half under one configuration and half under the next.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from stocks_on_the_move.artifacts import settings_snapshot
from stocks_on_the_move.files import read_regular
from stocks_on_the_move.settings import Settings, SettingsError, describe_errors
from stocks_on_the_move.ui import envfile, security
from stocks_on_the_move.ui.envfile import EnvFileError, EnvText

SETTING_NAMES = frozenset(name.upper() for name in Settings.model_fields)
DECIDE_IF_REAL = ("PLAN_ONLY", "KILL_SWITCH", "ALLOW_KITE_EXECUTION")  # what a run is, and where its orders go
PATH_SETTINGS = tuple(name for name, field in Settings.model_fields.items() if field.annotation is Path)


@dataclass(frozen=True)
class Band:
    """The mode band every page carries: what a booking run from this environment would be, and where the account is."""

    booking_mode: str  # paper | live | kill
    real_orders: bool  # what a run sends goes to Kite; a kill switch sells for real, or on paper, by the same setting
    runs_dir: str
    strategy: str | None
    trading_weekday: int
    plan_only_env: bool  # PLAN_ONLY=1 in the environment; the console's booking run overrides it for that run
    shell_is_real: bool  # a run from the shell, which goes by PLAN_ONLY as well, sends orders to Kite
    env_cashflow: float  # a non-zero ENV_CASHFLOW appends a ledger row on every booking run


def _booking_mode(settings: Settings) -> str:
    """What a run with PLAN_ONLY=0 from this environment is: the console never raises it (ADR-031)."""
    if settings.kill_switch:
        return "kill"
    return "live" if settings.allow_kite_execution else "paper"


def band_for(settings: Settings) -> Band:
    snapshot = settings_snapshot(settings)
    strategy = snapshot.get("STRATEGY")
    return Band(
        booking_mode=_booking_mode(settings),
        real_orders=settings.allow_kite_execution,
        runs_dir=str(settings.runs_dir),
        strategy=str(strategy) if strategy else None,
        trading_weekday=settings.trading_weekday,
        plan_only_env=settings.plan_only,
        shell_is_real=settings.allow_kite_execution and not settings.plan_only,
        env_cashflow=settings.env_cashflow,
    )


@dataclass(frozen=True)
class EnvFile:
    """The ``.env`` as it was read: its text, and the digest by which a later change is noticed."""

    path: Path
    text: EnvText

    @property
    def digest(self) -> str:
        return digest_of(self.text.text)


def digest_of(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Configuration:
    """One state of the console. ``identity`` is what a page says that it was drawn under."""

    settings: Settings
    environment: Mapping[str, str] = field(repr=False)  # what a child receives; it holds the credentials
    outside: Mapping[str, str] = field(repr=False)
    file: EnvFile | None = field(default=None, repr=False)  # none: the console was given no file, and edits none
    token: str = field(default_factory=security.new_token, repr=False)
    identity: str = field(default_factory=lambda: secrets.token_hex(8))
    file_changed: bool = False  # it was seen to be another than this was made from: no act but Reload, until then

    @property
    def band(self) -> Band:
        return band_for(self.settings)

    @property
    def band_by_the_file(self) -> Band | None:
        """What a run is that goes by this file without what was set outside here; ``None`` where it would not start.

        The file can be another's as well: the paper layer of ``ONBOARDING.md``
        is set outside over the ``.env`` that the live command reads.
        """
        written = self.file.text.values if self.file is not None else {}
        rest = {name: value for name, value in self.environment.items() if name not in DECIDE_IF_REAL}
        try:
            return band_for(settings_from({**rest, **{n: written[n] for n in DECIDE_IF_REAL if n in written}}))
        except SettingsError:
            return None

    def file_is_as_read(self) -> bool:
        if self.file is None:
            return True
        try:
            return digest_of(read_regular(self.file.path, through_links=True)) == self.file.digest
        except (OSError, ValueError):
            return False


def at_home(value: str, environment: Mapping[str, str]) -> Path:
    """``Settings``' own steps from a text to a path, with the home of a process that has ``environment``.

    ``HOME`` can be one of the file's names, and then it is the child's and
    not the console's own. The steps are in its order, and the result is a
    path and no text, so that none of them is made twice: stripped, then a
    path, then ``~`` put in full.
    """
    path = Path(value.strip())
    if path.parts[:1] == ("~",) and "HOME" in environment:
        return Path(environment["HOME"].rstrip("/") or "/", *path.parts[1:])
    return path.expanduser()


def settings_from(environment: Mapping[str, str]) -> Settings:
    """What ``Settings.from_env()`` makes of ``environment`` in a child. Every setting's name there is in capitals."""
    if any(part.startswith("~") for part in Path(environment.get("HOME", "/")).parts[:1]):
        raise SettingsError("Configuration error in the environment:\n  HOME: a home directory does not begin with ~")
    values: dict[str, Any] = {name.lower(): environment[name] for name in SETTING_NAMES & environment.keys()}
    for name in PATH_SETTINGS:
        try:
            values[name] = at_home(values.get(name, str(Settings.model_fields[name].default)), environment)
        except RuntimeError:
            why = "the home directory that ~ stands for is not known"
            raise SettingsError(f"Configuration error in the environment:\n  {name.upper()}: {why}") from None
    try:
        return Settings.from_values(**values)
    except ValidationError as exc:
        raise SettingsError(describe_errors(exc)) from None


def read_env_file(path: Path) -> EnvFile:
    """The file, whole and understood, or ``EnvFileError``."""
    try:
        text = read_regular(path, through_links=True)
    except UnicodeDecodeError as exc:
        line = exc.object[: exc.start].count(b"\n") + 1
        raise EnvFileError(f"{path}: line {line} is not UTF-8") from None
    except OSError as exc:
        raise EnvFileError(f"{path} does not read: {exc.strerror or type(exc).__name__}") from None
    return EnvFile(path, parsed(path, text))


def parsed(path: Path, text: str) -> EnvText:
    try:
        return envfile.parse(text, SETTING_NAMES)
    except EnvFileError as exc:
        raise EnvFileError(f"{path}: {exc}") from None


def made_from(outside: Mapping[str, str], file: EnvFile | None) -> Configuration:
    """What was set outside, and every name of the file that was not."""
    for name in outside:
        if envfile.misspelled(name, SETTING_NAMES):
            raise SettingsError(f"{name} in the environment: a setting's name is in capitals, {name.lower().upper()}")
    environment = {**(file.text.values if file is not None else {}), **outside}
    return Configuration(settings_from(environment), environment, dict(outside), file)


def load(outside: Mapping[str, str], path: Path | None) -> Configuration:
    """As at the start: ``EnvFileError`` or ``SettingsError`` where the file or the whole is refused."""
    return made_from(outside, read_env_file(path) if path is not None else None)
