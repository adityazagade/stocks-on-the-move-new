"""Reading ``runs/backtests/`` (ADR-023, ADR-038) for the research page. Read-only."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from stocks_on_the_move.ui.runs import Table, aligned_chart, read_csv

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
SUMMARY_FIELDS = [  # the display order of summary.json (ADR-023); the note is pinned above the table
    "from",
    "to",
    "weeks",
    *MADE_FIELDS,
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
LATER_FIELDS = [  # ADR-038's, shown in this order when a summary on the page has them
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


def regime_ribbon(bt: Backtest) -> list[tuple[str, bool]]:
    """One (date, bull) per run date of the replay, from ``weekly.csv``."""
    return [(row.get("date", ""), row.get("bull", "") == "true") for row in weekly(bt).rows]


def made_how(bt: Backtest) -> dict[str, Any]:
    """How the summary says it was made, with what an older one is read as where it does not say (ADR-038)."""
    return {name: bt.summary.get(name, default) for name, default in MADE_FIELDS.items()}


def made_differently(bts: list[Backtest]) -> list[str]:
    """The conventions the backtests do not share. The weekday is not one: it is a replay's own, and has its row."""
    made = [made_how(b) for b in bts]
    return [name for name in MADE_FIELDS if name != "weekday" and len({str(m[name]) for m in made}) > 1]


def says_how(bt: Backtest) -> bool:
    """False for a summary written before ADR-038, which names no convention."""
    return all(name in bt.summary for name in MADE_FIELDS)


def notes(bts: list[Backtest]) -> list[tuple[str, str]]:
    """Each distinct note with the labels that carry it, in the order the backtests are shown."""
    grouped: dict[str, list[str]] = {}
    for b in bts:
        if b.note:
            grouped.setdefault(b.note, []).append(b.label)
    return [(", ".join(labels), note) for note, labels in grouped.items()]


def comparison(bts: list[Backtest]) -> list[tuple[str, list[str]]]:
    """The side-by-side rows: a field and one cell per backtest.

    The summary's fields first, with how each was made near the top; then ADR-038's where a summary has
    them; then any other field, sorted.
    """
    present = {k for b in bts for k in b.summary}
    later = [f for f in LATER_FIELDS if f in present]
    extra = sorted(present - set(SUMMARY_FIELDS) - set(LATER_FIELDS) - {"note", "label"})
    made = [made_how(b) for b in bts]
    return [
        (f, [_cell(how[f] if f in MADE_FIELDS else b.summary.get(f)) for b, how in zip(bts, made, strict=True)])
        for f in [*SUMMARY_FIELDS, *later, *extra]
    ]


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def chart_data(bts: list[Backtest]) -> dict[str, Any]:
    return aligned_chart({b.label: equity_curve(b) for b in bts})
