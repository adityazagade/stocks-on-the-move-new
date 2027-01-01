"""How a page writes what a file holds (ADR-062). Writing a number, never making one: no figure is derived here.

A table's numbers are shown with at most four decimals, a tile's with two and
thousands separators, and a backtest's headline fractions in per cent. Where
what is shown is not the file's own text, the cell carries that text in its
title, and ``static/app.js`` can put it in the cell's place.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Context, Decimal
from pathlib import Path
from typing import Any

from stocks_on_the_move.ui.runs import Table, is_number

DECIMALS = 4  # the most a table shows
# The columns that hold words, names and dates: their text is never read as a number, whatever it looks like.
TEXT_COLUMNS = frozenset(
    {
        "action", "date", "decision", "held", "note", "order_id", "order_type", "purpose", "qualified", "reason",
        "reasons", "side", "status", "status_message", "symbol", "timestamp", "token",
    }
)  # fmt: skip
# What a backtest's page opens with (ADR-062). A ratio, a count and a turnover are not fractions of something.
PERCENT_FIELDS = frozenset({"cagr", "annual_volatility", "max_drawdown", "max_drawdown_daily", "avg_exposure"})
HEADLINE_FIELDS: tuple[tuple[str, str], ...] = (
    ("cagr", "Annualised return"),
    ("annual_volatility", "Annualised volatility"),
    ("return_over_volatility", "Return over volatility"),
    ("max_drawdown_daily", "Maximum drawdown, daily closes"),  # ADR-038: weekly marks can miss most of a fall
    ("max_drawdown", "Maximum drawdown, weekly marks"),
    ("avg_exposure", "Average exposure"),
    ("trades", "Trades"),
)

_DECIMAL = re.compile(r"-?\d+\.\d+")


def number(text: str) -> str:
    """A number with a decimal point, at most ``DECIMALS`` of them and no closing noughts; any other text as it is.

    One that is not nought and would read as nought is left as the file has it. A text of any length will do.
    """
    if not _DECIMAL.fullmatch(text):
        return text
    value = Decimal(text)
    short = value.quantize(Decimal(1).scaleb(-DECIMALS), context=Context(prec=len(text) + DECIMALS))
    if short == 0:
        return text if value else "0"
    return f"{short:f}".rstrip("0").rstrip(".")


def money(value: Any) -> str:
    """Two decimals with thousands separators for the floats in ``run.json``; anything else as it is."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        return f"{value:,.2f}"
    return "" if value is None else str(value)


def percent(value: Any) -> str:
    """A fraction in per cent, to one decimal, or as many as keep one that is not nought from reading as nought."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        shown = (f"{value:.{decimals}%}" for decimals in range(1, 13))
        return next((text for text in shown if not value or re.search(r"[1-9]", text)), str(value))
    return "" if value is None else str(value)


def clock(stamp: str) -> str:
    """``2026-12-31T09:02:31+05:30`` as ``2026-12-31 09:02``; a text of another shape as it is."""
    found = re.fullmatch(r"(\d{4}-\d\d-\d\d)T(\d\d:\d\d)(:\d\d.*)?", stamp)
    return f"{found[1]} {found[2]}" if found else stamp


def day_of(stamp: str) -> str:
    """``2026-12-31T09:02:31+05:30`` as ``Thu 31 Dec``; a text of another shape as it is."""
    try:
        return f"{datetime.fromisoformat(stamp):%a %-d %b}"
    except ValueError:
        return stamp


def time_of(stamp: str) -> str:
    """The same as ``09:02``, and as nothing where it is of another shape."""
    found = re.fullmatch(r"\d{4}-\d\d-\d\dT(\d\d:\d\d)(:\d\d.*)?", stamp)
    return found[1] if found else ""


def message_of(line: str) -> str:
    """What a line of a run says, without the time and the level; any other line as it is.

    The log in its directory names the place in the code as well, and its output does not.
    """
    found = re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\s+[A-Z]+\s+(?:\S+ \S+:\d+ )?(.*)", line)
    return found[1] if found else line


def warnings(found: int | Sequence[object]) -> str:
    count = found if isinstance(found, int) else len(found)
    return f"{count} warning{'' if count == 1 else 's'}"


def short_path(path: object) -> str:
    """A path with the home directory as ``~``."""
    text, home = str(path), str(Path.home())
    return f"~{text[len(home) :]}" if text == home or text.startswith(f"{home}/") else text


@dataclass(frozen=True)
class Cell:
    shown: str
    raw: str  # the file's own text
    numeric: bool
    pad: int = 0  # the decimals this number has fewer than its column's longest, so that the points line up
    pointless: bool = False  # it has no decimal point where others of its column have one

    @property
    def changed(self) -> bool:
        return self.shown != self.raw


@dataclass(frozen=True)
class Column:
    name: str
    numeric: bool  # every cell of it that says something is a number


def columns(table: Table) -> list[Column]:
    found = []
    for name in table.columns:
        said = [row[name] for row in table.rows if row.get(name)]
        found.append(Column(name, name not in TEXT_COLUMNS and bool(said) and all(is_number(v) for v in said)))
    return found


def cells(table: Table) -> list[tuple[dict[str, str], list[Cell]]]:
    """Each row of the file with its cells as they are shown, in the table's order of columns."""
    shown = [{c: _written(c, row.get(c, "")) for c in table.columns} for row in table.rows]
    longest = {c: min(max((_decimals(row[c]) for row in shown), default=0), DECIMALS) for c in table.columns}
    return [
        (row, [_cell(c, row.get(c, ""), short[c], longest[c]) for c in table.columns])
        for row, short in zip(table.rows, shown, strict=True)
    ]


def _written(column: str, text: str) -> str:
    return text if column in TEXT_COLUMNS else number(text)


def _decimals(text: str) -> int:
    return len(text.partition(".")[2]) if _DECIMAL.fullmatch(text) else 0


def _cell(column: str, raw: str, shown: str, longest: int) -> Cell:
    if column in TEXT_COLUMNS or not is_number(raw):
        return Cell(shown, raw, numeric=False)
    own = _decimals(shown)
    return Cell(shown, raw, numeric=True, pad=max(longest - own, 0), pointless=longest > 0 and own == 0)


def one_cell(value: Any) -> Cell:
    """A value that stands in no column of its like: a field of a summary, a number only where the summary has one."""
    raw = "" if value is None else str(value)
    numeric = isinstance(value, int | float) and not isinstance(value, bool)
    return Cell(number(raw) if numeric else raw, raw, numeric=numeric)


@dataclass(frozen=True)
class Headline:
    label: str
    shown: str
    raw: str


def headlines(summary: dict[str, Any], fields: Iterable[tuple[str, str]] = HEADLINE_FIELDS) -> list[Headline]:
    """The figures a backtest's page opens with, those its summary has."""
    found = []
    for name, label in fields:
        value = summary.get(name)
        if value is not None:
            shown = percent(value) if name in PERCENT_FIELDS else number(str(value))
            found.append(Headline(label, shown, str(value)))
    return found
