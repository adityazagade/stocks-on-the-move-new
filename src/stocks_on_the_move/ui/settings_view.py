"""The settings page: what a run would see (ADR-007), and how each setting can be changed (ADR-061).

No credential is here, set or not: the page says of each that it is set.
"""

from __future__ import annotations

import calendar
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from stocks_on_the_move.artifacts import settings_snapshot
from stocks_on_the_move.settings import EXAMPLE_SECTIONS, Settings
from stocks_on_the_move.ui.configuration import PATH_SETTINGS, SETTING_NAMES, Configuration, at_home
from stocks_on_the_move.ui.env_edit import BY_HAND, CREDENTIALS, FOR_ONE_RUN, shown

# edit: a field. take_out: in the file, and to be taken out. by_hand: shown, and changed in the file. outside: set
# outside the file, which wins. one_run: for one run, and not in the file. read: there is no file to edit.
How = Literal["edit", "take_out", "by_hand", "outside", "one_run", "read"]


@dataclass(frozen=True)
class SettingRow:
    name: str  # the environment variable
    value: str  # in force
    default: str
    changed: bool
    description: str
    bounds: str
    how: How
    written: str | None  # as the file has it; ``None`` where the file does not say
    typed: str  # what stands in the field
    choices: tuple[tuple[str, str], ...]  # the value and what to call it, where a setting has only so many


def _default_of(c: Configuration, name: str) -> Any:
    field, settings = Settings.model_fields[name], c.settings
    if field.is_required():
        return None
    # A derived default (the six state files from RUNS_DIR, ADR-029; STARTING_CASH from ACCOUNT_VALUE) is a
    # factory over the validated data, so it gets this settings object's values.
    return field.get_default(call_default_factory=True, validated_data=settings.model_dump())


def _norm(value: Any) -> str:
    """One comparable text for a value however it was typed: ints and floats alike."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)  # and not the other way: an int can be longer than any float
    return json.dumps(value, default=str, sort_keys=True)


def _bounds(schema: Mapping[str, Any]) -> str:
    said = {"minimum": "at least", "exclusiveMinimum": "more than", "maximum": "at most", "exclusiveMaximum": "under"}
    return ", ".join(f"{words} {shown(schema[key])}" for key, words in said.items() if key in schema)


def _choices(name: str, schema: Mapping[str, Any], written: str | None) -> tuple[tuple[str, str], ...]:
    if schema.get("type") == "boolean":
        found = [("1", "1, yes"), ("0", "0, no")]
    elif name == "TRADING_WEEKDAY":
        found = [(str(day), f"{day}, {calendar.day_name[day]}") for day in range(7)]
    else:
        found = [(word, word) for word in schema.get("enum", ())]
    if found and written and written not in dict(found):  # the file's own spelling of one of them, as "true"
        found.append((written, written))
    return tuple(found)


def _how(c: Configuration, name: str) -> How:
    if c.file is None or c.file_changed:
        return "read"
    if name in c.outside:
        return "outside"
    if name in BY_HAND:
        return "by_hand"
    if name in FOR_ONE_RUN:
        return "take_out" if name in c.file.text.values else "one_run"
    return "edit"


def setting_groups(c: Configuration, typed: Mapping[str, str] | None = None) -> list[tuple[str, list[SettingRow]]]:
    """Every setting but the credentials, in the groups of ``.env.example``. ``typed`` is what was sent before."""
    in_force = settings_snapshot(c.settings)
    schema = Settings.model_json_schema()["properties"]
    written = c.file.text.values if c.file is not None else {}
    groups = []
    for title, names in EXAMPLE_SECTIONS:
        rows = []
        for field in names:
            name = field.upper()
            if name in CREDENTIALS:
                continue
            path = field in PATH_SETTINGS
            default, of_it = _default_of(c, field), schema[field]
            rows.append(
                SettingRow(
                    name=name,
                    value=shown(in_force[name]),
                    default=shown(default),
                    changed=_norm(in_force[name]) != _norm(at_home(str(default), c.environment) if path else default),
                    description=Settings.model_fields[field].description or "",
                    bounds=_bounds(of_it),
                    how=_how(c, name),
                    written=written.get(name),
                    typed=(typed or {}).get(name, written.get(name, "")),
                    choices=_choices(name, of_it, written.get(name)),
                )
            )
        if rows:
            groups.append((title, rows))
    return groups


def credentials(c: Configuration) -> list[tuple[str, str]]:
    """Each by its name, and where it comes from. ``Settings`` has refused a console without them."""
    return [(name, "set outside the file" if name in c.outside or c.file is None else "set") for name in CREDENTIALS]


def unread_names(c: Configuration) -> list[str]:
    """The file's names that no setting reads: passed on to what the console starts, as uv does."""
    return [name for name in (c.file.text.values if c.file is not None else {}) if name not in SETTING_NAMES]
