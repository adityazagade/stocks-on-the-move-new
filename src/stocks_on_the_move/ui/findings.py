"""What a run found, what it would do and what became of its orders, as it wrote them down (ADR-064).

All of it is read from ``run.json`` and the run's tables. It is that run's, at
its time: nothing is asked of the broker, and nothing is concluded that the
files do not say. What a record does not settle is said to be not on record. A
finding names symbols of the strategy, causes and verdicts, and never an
address, a balance or an amount.
"""

from __future__ import annotations

import csv
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from stocks_on_the_move.ui.runs import RunInfo, Table, read_table

# The console imports nothing of the strategy (ADR-031), so the run's words are written out again here. The tests hold
# them to what ``broker``, ``parking``, ``egress`` and ``reconcile`` say.
FINAL_STATUSES = frozenset({"COMPLETE", "REJECTED", "CANCELLED", "REFUSED", "PLANNED"})
TURNED_DOWN = frozenset({"REJECTED", "REFUSED"})
CAUSES: dict[str, str] = {
    "read_failed": "a read of the account failed, or the comparison could not be made",
    "no_cash_figure": "Kite gave no cash figure to compare",
    "cash_shortfall": "Kite had less cash than the ledger",
    "quantity_differs": "Kite had another quantity of a holding than the ledger",
    "broker_only": "Kite had a holding that the ledger does not have",
    "ownership_conflict": "a holding is in the ledger and on record as your own as well",
    "ownership_unresolved": "it could not be told whether a holding is on record as your own",
    "unresolved": "a holding that the instrument list no longer names could not be followed",
    "traded_today": "a trade was booked earlier that day, and Kite shows it on the next trading day",
    "orders_today": "an order of an earlier live run that day may have filled",
}
# What of these is a difference that was found. The rest is what could not be compared, or not yet
DIFFERS = frozenset({"cash_shortfall", "quantity_differs", "broker_only", "ownership_conflict"})
DOUBTS: dict[str, str] = {
    "not_compared": "its units were not compared with Kite, by RECONCILE=off",
    "holdings_not_read": "the holdings could not be read",
    "other_symbol": "Kite has its units under another symbol",
    "other_isin": "Kite has another fund under its symbol",
    "not_listed": "the instrument list does not have it",
    "units_differ": "Kite had another number of units than the strategy",
    "pledged": "some of its units are pledged, or Kite did not say",
}
STOPPED: dict[str, str] = {
    "egress_ip": "its requests left from an address that is not registered with Kite. Nothing was sent",
    "egress_unknown": "the address its requests left from could not be determined. Nothing was sent",
    "empty_universe": "the list of stocks came back empty",
}

NOT_ASKED_YET = frozenset({"SENDING", "PLACED"})  # its filled quantity is the nought the run began the row with
# What a start says, or ends with, that never came to a run: the weekday guard, and a setting that is refused
NO_RUN_SAYS, NO_RUN_CODE = "Not scheduled trading weekday", 2

Level = Literal["bad", "look"]
UNCERTAIN = "Order outcome uncertain"
PROPOSED = ("symbol", "requested_qty", "average_price", "order_type", "limit_price", "status")
RESULTS = ("symbol", "side", "requested_qty", "filled_qty", "status", "average_price", "status_message")
LEADING = ("symbol", "side", "requested_qty", "filled_qty", "status", "average_price")  # on Promote, the rest after
ONLY_IF_SAID = frozenset({"limit_price", "reasons", "status_message"})  # left out where every row has it blank


@dataclass(frozen=True)
class Finding:
    level: Level
    title: str
    text: str
    orders: tuple[Mapping[str, str], ...] = ()  # the rows it is about
    tab: str = ""  # where the rest of it is
    open: bool = False  # an order that Kite may have, and nobody has said what became of it


@dataclass(frozen=True)
class Check:
    """One of the two checks that always stand there, with what the run recorded of it."""

    name: str
    state: Literal["ok", "look", "none"]  # none: nothing was looked at, or nothing of it is on record
    said: str


@dataclass(frozen=True)
class Group:
    title: str
    table: Table


@dataclass(frozen=True)
class Orders:
    groups: tuple[Group, ...]
    nothing: str = ""  # why there is no order to show
    pending: int = 0  # of a run that is going: orders on their way


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _table(run: RunInfo, name: str) -> Table | None:
    """The table, without rows where it is not there, and ``None`` where it does not read."""
    try:
        return read_table(run, name)
    except (OSError, UnicodeDecodeError, csv.Error):
        return None


def real_orders(run: RunInfo) -> bool | None:
    """Whether the run could send orders to Kite, by the settings it recorded; ``None`` where they do not say."""
    if run.mode == "plan":
        return False
    settings = _mapping(run.meta.get("settings"))
    live, plan = settings.get("ALLOW_KITE_EXECUTION"), settings.get("PLAN_ONLY", False)
    if not isinstance(live, bool) or not isinstance(plan, bool):
        return {"live": True, "paper": False}.get(run.mode)
    return live and not plan


def unsettled(order: Mapping[str, str]) -> bool:
    """An order without a final verdict: a status that ends none, or no filled quantity that it can have."""
    try:
        filled, asked = float(order.get("filled_qty") or "nan"), float(order.get("requested_qty") or "nan")
    except ValueError:
        return True
    return order.get("status") not in FINAL_STATUSES or not 0 <= filled <= asked


def turned_down(order: Mapping[str, str]) -> bool:
    return not unsettled(order) and order.get("status") in TURNED_DOWN and float(order["filled_qty"]) == 0


def short_filled(order: Mapping[str, str]) -> bool:
    """A final verdict for less than was asked, other than one that turned all of it down."""
    if unsettled(order) or turned_down(order) or order.get("status") == "PLANNED":
        return False
    return float(order["filled_qty"]) < float(order["requested_qty"])


def fill(order: Mapping[str, str]) -> str:
    """What is known of how much of it was filled: a quantity without a verdict is the last that was recorded."""
    if not unsettled(order):
        return f"{order['filled_qty']} of {order['requested_qty']} filled"
    asked = f"{order.get('requested_qty') or 'an unknown number'} requested"
    return (
        f"{asked}, {'fill' if so_far(order) is None else f'{so_far(order)} filled when last seen, final fill'} unknown"
    )


def so_far(order: Mapping[str, str]) -> str | None:
    """Of an order without a verdict: the quantity that came back for it, where one did."""
    return None if order.get("status") in NOT_ASKED_YET else order.get("filled_qty") or None


def made_no_run(said: Sequence[str], returncode: int | None) -> bool:
    """Whether a start that has ended is known to have come to no run. That it named none does not say so.

    A run names its directory at INFO, and under another ``LOG_LEVEL`` it can have sent its orders without.
    """
    return returncode == NO_RUN_CODE or (returncode == 0 and any(NO_RUN_SAYS in line for line in said))


# -- the two checks -------------------------------------------------------------
def checks(run: RunInfo) -> tuple[Check, Check]:
    return _address(run), _comparison(run)


def _address(run: RunInfo) -> Check:
    name, verdict = "Address", _mapping(run.meta.get("egress")).get("verdict")
    if verdict == "match":
        return Check(name, "ok", "registered with Kite")
    if verdict == "mismatch":
        return Check(name, "look", "not registered with Kite")
    if verdict == "unknown":
        return Check(name, "look", "could not be determined")
    # a run records nothing of a check that is off (ADR-035): only its settings say so
    registered = _mapping(run.meta.get("settings")).get("KITE_REGISTERED_IPS")
    return Check(name, "none", "off: KITE_REGISTERED_IPS is empty" if registered == "" else "not on record")


def _comparison(run: RunInfo) -> Check:
    name, said = "Ledger against Kite", _mapping(run.meta.get("reconcile"))
    status, causes = said.get("status"), said.get("causes")
    if status == "not_compared":
        why = {"off": "not compared: RECONCILE=off", "paper": "not compared: a paper run"}
        return Check(name, "none", why.get(str(said.get("reason")), "not compared"))
    if status == "failed":
        return Check(name, "look", "could not be made in full")
    if status == "compared":
        cash = _cash(said)
        if _differs(causes) or cash in ("less", "more") or said.get("moved"):
            return Check(name, "look", "compared: something differs")
        if causes:
            return Check(name, "look", "not compared in full")
        if causes == [] and cash == "within" and isinstance(said.get("holdings_compared"), int):
            return Check(name, "ok", "compared: agree")
        return Check(name, "none", "compared; not all it found is on record")
    return Check(name, "none", "not on record")


def _differs(causes: object) -> bool:
    """Whether a difference is among them, and not only what could not be compared, or not yet."""
    return isinstance(causes, list) and bool(DIFFERS & set(map(str, causes)))


def _cash(said: Mapping[str, Any]) -> Literal["within", "less", "more", "not on record"]:
    """Kite's cash against the ledger's, by the difference and the tolerance that the run recorded.

    The run has no cause for a surplus, since it holds nothing back for one, and warns of it all the same.
    """
    difference, tolerance = said.get("cash_difference"), said.get("cash_tolerance")
    if not isinstance(difference, int | float) or not isinstance(tolerance, int | float):
        return "not on record"
    return "within" if abs(difference) <= tolerance else "less" if difference < 0 else "more"


# -- the findings ---------------------------------------------------------------
def findings(run: RunInfo) -> list[Finding]:
    """What of this run is to be looked at, the worst first."""
    found = [*_ending(run), *_of_the_orders(run), *_of_the_address(run), *_of_the_comparison(run), *_of_holdings(run)]
    return sorted(found, key=lambda f: f.level != "bad")  # stable: otherwise as they stand above


def _ending(run: RunInfo) -> list[Finding]:
    why = run.status.partition(":")[2]
    if run.display_status == "abandoned":
        text = (
            "run.json still says running, and nothing was written for more than ten minutes. "
            "See that the process has ended before another run is started."
        )
        return [Finding("bad", "No recent activity", text, tab="log")]
    if run.display_status == "aborted":
        return [Finding("bad", "Stopped by the run itself", f"It stopped: {STOPPED.get(why, why)}.", tab="log")]
    if run.display_status == "failed":
        text = f"It ended on {why or 'an error'}, before its last step. What it had written by then is below."
        return [Finding("bad", "The run failed", text, tab="log")]
    return []


def _of_the_orders(run: RunInfo) -> list[Finding]:
    table = _table(run, "orders")
    if table is None:
        text = "Look at the file, and in Kite, before anything else."
        return [Finding("bad", "orders.csv does not read", text, open=real_orders(run) is not False)]
    found = []
    left = tuple(row for row in table.rows if unsettled(row))
    if left and run.display_status != "running":  # while it goes, an order is on its way through these
        if real_orders(run) is False:
            text = "Simulated, so Kite has nothing of it. The run stopped before it wrote down a final verdict."
        else:
            them = "it" if len(left) == 1 else "each of them"
            text = f"Look for {them} in Kite before you do anything else. The run wrote down no final verdict."
        found.append(Finding("bad", UNCERTAIN, text, left, "orders", open=real_orders(run) is not False))
    down = tuple(row for row in table.rows if turned_down(row))
    if down:
        found.append(Finding("bad", "Order turned down", "Nothing was filled.", down, "orders"))
    short = tuple(row for row in table.rows if short_filled(row))
    if short:
        text = "Less was filled than was asked for, or nothing."
        found.append(Finding("look", "Order not filled in full", text, short, "orders"))
    return found


def _of_the_address(run: RunInfo) -> list[Finding]:
    verdict, stopped = _mapping(run.meta.get("egress")).get("verdict"), run.display_status == "aborted"
    if stopped or verdict not in ("mismatch", "unknown"):  # a run that stopped over it has said so
        return []
    what = (
        "The requests of this run left from an address that is not registered with Kite."
        if verdict == "mismatch"
        else "The address that the requests of this run left from could not be determined."
    )
    title = "Address not registered with Kite" if verdict == "mismatch" else "Address not determined"
    return [Finding("bad", title, f"{what} A live run does not start that way: see that the tunnel is on.", tab="log")]


def _of_the_comparison(run: RunInfo) -> list[Finding]:
    said = _mapping(run.meta.get("reconcile"))
    found, causes = [], said.get("causes")
    if isinstance(causes, list) and causes:
        why = "; ".join(CAUSES.get(str(cause), str(cause)) for cause in causes)
        why = f"{why[:1].upper()}{why[1:]}."
        held = said.get("buys_held_back")
        if held is True:
            text = f"{why} The comparison holds back no sell and no reduction."
            found.append(Finding("bad", "Buys and top-ups held back", text, tab="log"))
        else:
            then = "holds back no buy for it" if held is False else "does not say here whether it held back the buys"
            title = "The ledger and Kite differ" if _differs(causes) else "Not compared in full"
            found.append(Finding("look", title, f"{why} The comparison {then}.", tab="log"))
    elif said.get("status") == "failed":
        text = "A read of the account failed. The log says which."
        found.append(Finding("look", "Not compared in full", text, tab="log"))
    cash = _cash(said)
    if cash == "less" and "cash_shortfall" not in (causes if isinstance(causes, list) else []):
        text = "By more than the tolerance. The run did not write down what it did about it."
        found.append(Finding("look", "Kite had less cash than the ledger", text, tab="log"))
    if cash == "more":
        text = (
            "By more than the tolerance. A deposit that the cash ledger does not have looks like this, and so does "
            "cash that is not the strategy's. No buy is held back for it."
        )
        found.append(Finding("look", "Kite had more cash than the ledger", text, tab="log"))
    moved = said.get("moved")
    if isinstance(moved, list) and moved:
        names = ", ".join(f"{_mapping(move).get('from')} is {_mapping(move).get('to')} now" for move in moved)
        text = f"{names}. The run went on with it under the new symbol."
        found.append(Finding("look", "A holding has another symbol", text, tab="log"))
    return found


def _of_holdings(run: RunInfo) -> list[Finding]:
    found = []
    if stranded := _mapping(run.meta.get("stranded")):
        text = f"{', '.join(sorted(stranded))}: the price band is too narrow for an order of a run to reach it."
        found.append(Finding("look", "A sale would be by hand", text, tab="exits"))
    if unpriced := _mapping(run.meta.get("unpriced")):
        text = f"{', '.join(sorted(unpriced))}: no quote came back for it in this run."
        found.append(Finding("look", "A holding without a price", text, tab="log"))
    if doubts := _mapping(_mapping(run.meta.get("parked")).get("doubts")):
        words = {**CAUSES, **DOUBTS}
        text = "; ".join(f"{fund}: {words.get(str(why), str(why))}" for fund, why in sorted(doubts.items()))
        found.append(Finding("look", "No order in the liquid fund", f"{text}.", tab="log"))
    return found


# -- the orders -----------------------------------------------------------------
def orders(run: RunInfo) -> Orders:
    """A plan's orders as the sells and the buys it proposes, a booking run's with those to be looked at first."""
    table = _table(run, "orders")
    if table is None:
        return Orders((), "orders.csv does not read.")
    if not table.rows:
        return Orders((), _no_order(run))
    if run.mode != "plan":
        rows = sorted(table.rows, key=lambda row: (not unsettled(row), not _wanting(row)))
        pending = sum(map(unsettled, rows)) if run.display_status == "running" else 0
        return Orders((Group("Orders", pick(Table(table.columns, rows), RESULTS)),), pending=pending)
    sells = [row for row in table.rows if row.get("side") == "SELL"]
    buys = [row for row in table.rows if row.get("side") != "SELL"]
    why = exit_reasons(run, table)
    selling = Table([*table.columns, "reasons"], [{**row, "reasons": why.get(row["symbol"], "")} for row in sells])
    return Orders(
        (
            Group("Proposed sells", pick(selling, (*PROPOSED[:3], "reasons", *PROPOSED[3:]))),
            Group("Proposed buys", pick(Table(table.columns, buys), PROPOSED)),
        )
    )


def _wanting(row: Mapping[str, str]) -> bool:
    return turned_down(row) or short_filled(row)


def _no_order(run: RunInfo) -> str:
    there, going = "orders.csv" in run.files, run.display_status == "running"
    if going:
        return "No order yet."
    if run.display_status != "completed":
        return "The run stopped before its first order." if there else "The run stopped and left no orders.csv."
    if not there:
        return "This run left no orders.csv, so what it ordered is not on record here."
    held_back = _mapping(run.meta.get("reconcile")).get("buys_held_back") is True
    none = "This plan proposes no order" if run.mode == "plan" else "This run sent no order"
    return f"{none}. Its buys and top-ups were held back." if held_back else f"{none}."


def exit_reasons(run: RunInfo, table: Table) -> dict[str, str]:
    """Why a holding is sold, for a sell that is certainly an exit: the symbol's only one, for what exits.csv sells.

    A holding is also sold to be resized, trimmed or to raise cash, and no file says which order was which.
    """
    exits = _table(run, "exits")
    sells = Counter(row.get("symbol") for row in table.rows if row.get("side") == "SELL")
    asked = {row.get("symbol"): row.get("requested_qty") for row in table.rows if row.get("side") == "SELL"}
    return {
        row["symbol"]: row.get("reasons", "")
        for row in (exits.rows if exits else [])
        if row.get("decision") == "SELL" and sells[row.get("symbol")] == 1 and asked[row["symbol"]] == row.get("qty")
    }


def pick(table: Table, names: Sequence[str], *, rest: bool = False) -> Table:
    """The table with these of its columns in this order, and with the ``rest`` after them where they are asked for."""
    said = {name for name in table.columns if any(row.get(name) for row in table.rows)}
    chosen = [n for n in names if n in table.columns and (rest or n in said or n not in ONLY_IF_SAID)]
    return Table([*chosen, *(c for c in table.columns if rest and c not in chosen)], table.rows)


def decisions(run: RunInfo) -> list[tuple[str, list[tuple[str, int]]]]:
    """Of each table that decides: how many of its rows say what, the most first. Rows are counted, nothing else."""
    found = []
    for name, column in (("exits", "decision"), ("sizing", "action"), ("trims", "action"), ("candidates", "decision")):
        table = _table(run, name) if f"{name}.csv" in run.files else None
        if table is not None:
            found.append((name, Counter(row.get(column) or "blank" for row in table.rows).most_common()))
    return found
