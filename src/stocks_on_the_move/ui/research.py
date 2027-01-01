"""Reading ``runs/backtests/`` (ADR-023, ADR-038, ADR-039) for the research page. Read-only."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from stocks_on_the_move.ui.runs import Table, aligned_chart, epoch_seconds, read_csv

BACKTEST_RE = re.compile(r"^[A-Za-z0-9._-]+$")
# How a summary says it was made (ADR-038), and what one written before that ADR, which says none of it, is read as.
MADE_FIELDS: dict[str, Any] = {
    "fill": "close",
    "locked": "fill",
    "slippage": "flat",
    "slippage_scale": 1.0,
    "charges": "flat",
    "weekday": None,
    "measured_from": "first_mark",
}
# What a summary was made from (ADR-039), and what one that names no source is read as: a replay of the Kite cache.
SOURCE_FIELDS: dict[str, Any] = {
    "source": "kite",
    "store": None,
    "scheme_fall": None,
    "stopped_recovery": None,
    "write_down_after": None,
    "write_off_after": None,
}
STORE_FIELDS = [  # what a replay of a store says of it, shown below ``source`` when a summary on the page has them
    "store",
    "store_to",
    "scheme_fall",
    "stopped_recovery",
    "write_down_after",
    "write_off_after",
    "gaps",
    "gap_days",
]
SUMMARY_FIELDS = [  # the display order of summary.json (ADR-023); the note is pinned above the table
    "from",
    "to",
    "weeks",
    *MADE_FIELDS,
    "source",
    "start_equity",
    "end_equity",
    "cagr",
    "annual_volatility",
    "return_over_volatility",
    "max_drawdown",
    "max_drawdown_peak",
    "max_drawdown_trough",
    "avg_positions",
    "max_positions",
    "avg_exposure",
    "trades",
    "trades_per_year",
    "turnover_per_year",
]
LATER_FIELDS = [  # ADR-038's, then a store's account (ADR-039), in this order when a summary on the page has them
    "cost_per_year",
    "max_drawdown_daily",
    "max_drawdown_daily_peak",
    "max_drawdown_daily_trough",
    "largest_position",
    "largest_position_symbol",
    "largest_position_date",
    "refused_locked_buys",
    "refused_locked_sells",
    "refused_no_price",
    "refused_no_cash",
    "refused_unsettled",
    "count_changes",
    "received_fractions",
    "received_rights",
    "received_schemes",
    "received_recoveries",
    "write_downs",
    "write_downs_ended",
    "write_offs",
    "written_off",
    "written_down_at_end",
    "written_down_at_end_value",
    "held_through_unresolved",
    "held_through_late",
    "held_through_unread",
    "sold_before_credit",
    "sold_before_credit_value",
]


@dataclass(frozen=True)
class Backtest:
    path: Path
    name: str
    summary: dict[str, Any]
    modified: float

    @property
    def label(self) -> str:
        return str(self.summary.get("label") or self.name)

    @property
    def note(self) -> str:
        return str(self.summary.get("note") or "")


def backtests_dir(runs_dir: Path) -> Path:
    return runs_dir / "backtests"


def load_backtest(runs_dir: Path, name: str) -> Backtest | None:
    if not BACKTEST_RE.match(name):
        return None
    path = backtests_dir(runs_dir) / name
    summary_path = path / "summary.json"
    if not summary_path.is_file():
        return None
    try:
        summary = json.loads(summary_path.read_text())
    except ValueError:
        summary = {}
    if not isinstance(summary, dict):
        summary = {}
    return Backtest(path=path, name=name, summary=summary, modified=summary_path.stat().st_mtime)


def list_backtests(runs_dir: Path) -> list[Backtest]:
    """Every result directory with a summary, newest first by the summary's modification time, as ``compare`` sorts."""
    root = backtests_dir(runs_dir)
    if not root.is_dir():
        return []
    found = [load_backtest(runs_dir, p.name) for p in root.iterdir() if p.is_dir()]
    return sorted((b for b in found if b is not None), key=lambda b: b.modified, reverse=True)


def equity_curve(bt: Backtest) -> dict[str, float]:
    curve: dict[str, float] = {}
    for row in read_csv(bt.path / "equity.csv").rows:
        try:
            curve[row["date"]] = float(row["equity"])
        except (KeyError, ValueError):
            continue
    return curve


def weekly(bt: Backtest) -> Table:
    return read_csv(bt.path / "weekly.csv")


def trades(bt: Backtest) -> Table:
    return read_csv(bt.path / "trades.csv")


def params(bt: Backtest) -> str:
    path = bt.path / "params.json"
    return path.read_text() if path.is_file() else ""


WEEK = 7 * 86400  # seconds: how far the last week of a ribbon goes, where the chart goes on


@dataclass(frozen=True)
class Week:
    day: str
    bull: bool
    at: float  # where on the chart's days it begins and how much of them it takes, in per cent of their width
    wide: float


@dataclass(frozen=True)
class Ribbon:
    marks: tuple[Week, ...] = ()

    @property
    def first(self) -> str:
        return self.marks[0].day

    @property
    def last(self) -> str:
        return self.marks[-1].day


def regime_ribbon(bts: list[Backtest]) -> Ribbon:
    """The first backtest's weeks, from ``weekly.csv``, each where its days stand on the chart of them all (ADR-062)."""
    drawn = [epoch_seconds(day) for bt in bts for day in equity_curve(bt)]
    weeks = [(row.get("date", ""), row.get("bull", "") == "true") for row in weekly(bts[0]).rows] if bts else []
    if not weeks or not drawn or min(drawn) == max(drawn):
        return Ribbon()
    begin, span = min(drawn), max(drawn) - min(drawn)
    starts = [epoch_seconds(day) - begin for day, _ in weeks]
    ends = [*starts[1:], starts[-1] + WEEK]
    marks = []
    for (day, bull), start, end in zip(weeks, starts, ends, strict=True):
        at, until = (min(max(moment / span * 100, 0.0), 100.0) for moment in (start, end))
        marks.append(Week(day, bull, round(at, 4), round(until - at, 4)))
    return Ribbon(tuple(marks))


def made_how(bt: Backtest) -> dict[str, Any]:
    """How the summary says it was made and from what, with what an older one is read as where it does not say."""
    return {name: bt.summary.get(name, default) for name, default in {**MADE_FIELDS, **SOURCE_FIELDS}.items()}


def made_differently(bts: list[Backtest]) -> list[str]:
    """The conventions the backtests do not share. The weekday is not one: it is a replay's own, and has its row."""
    made = [made_how(b) for b in bts]
    names = [*MADE_FIELDS, *SOURCE_FIELDS]
    return [name for name in names if name != "weekday" and len({str(m[name]) for m in made}) > 1]


def says_how(bt: Backtest) -> bool:
    """False for a summary written before ADR-038, which names no convention. Naming no source is not that."""
    return all(name in bt.summary for name in MADE_FIELDS)


def notes(bts: list[Backtest]) -> list[tuple[str, str]]:
    """Each distinct note with the labels that carry it, in the order the backtests are shown."""
    grouped: dict[str, list[str]] = {}
    for title, b in zip(titles(bts), bts, strict=True):
        if b.note:
            grouped.setdefault(b.note, []).append(title)
    return [(", ".join(labels), note) for note, labels in grouped.items()]


def titles(bts: list[Backtest]) -> list[str]:
    """What each is called beside the others: its label, or its directory's name where two share the label.

    A label can be another's directory name too, and then each goes by its directory's.
    """
    often = Counter(b.label for b in bts)
    called = [b.label if often[b.label] == 1 else b.name for b in bts]
    return called if len(set(called)) == len(called) else [b.name for b in bts]


def comparison(bts: list[Backtest]) -> list[tuple[str, list[Any]]]:
    """The side-by-side rows: a field and one cell per backtest.

    The summary's fields first, with how each was made and from what near the top, a store's own below
    its source; then ADR-038's where a summary has them; then any other field, sorted.
    """
    present = {k for b in bts for k in b.summary}
    store = [f for f in STORE_FIELDS if f in present]
    later = [f for f in LATER_FIELDS if f in present]
    extra = sorted(present - set(SUMMARY_FIELDS) - set(STORE_FIELDS) - set(LATER_FIELDS) - {"note", "label"})
    after_source = SUMMARY_FIELDS.index("source") + 1
    fields = [*SUMMARY_FIELDS[:after_source], *store, *SUMMARY_FIELDS[after_source:], *later, *extra]
    made = [made_how(b) for b in bts]
    return [
        (f, [_cell(how[f] if f in how else b.summary.get(f)) for b, how in zip(bts, made, strict=True)]) for f in fields
    ]


def _cell(value: Any) -> Any:
    """A field as it is shown: a number stays one, so that the page knows it from a text that looks like one."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return value if isinstance(value, int | float) else str(value)


def chart_data(bts: list[Backtest]) -> dict[str, Any]:
    return aligned_chart({title: equity_curve(b) for title, b in zip(titles(bts), bts, strict=True)})
