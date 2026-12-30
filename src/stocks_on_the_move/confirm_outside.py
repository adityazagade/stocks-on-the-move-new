"""``stocks-on-the-move-outside``: the owner says what in the account is not the strategy's (ADR-053).

The one writer of ``outside_holdings.json``. It logs in as a run does,
reads the account's holdings, NSE's list and the strategy's own files, and
prints to the terminal the holdings it would put on the record and those it
would take off. It writes only what the owner has seen and typed ``yes`` to.
It sends no order, writes no ledger and makes no run directory.

- ``read_inputs`` reads everything it goes by, exactly or not at all: a file
  that is not wholly readable is a ``Refused``, and nothing is written.
- ``propose`` is the pure part: from those inputs, what would go on the
  record, what would come off, and what is not offered and why.
- ``confirm`` asks the owner, takes the lock no run holds then, reads every
  input again, and writes the mark and the record if nothing has changed.

A symbol of the account's is printed to the terminal and to nothing else, and
no quantity of it is printed at all (CLAUDE.md rule 9).
"""

from __future__ import annotations

import argparse
import csv
import io
import logging
import os
import re
import stat
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import IO, Any

from stocks_on_the_move.broker import TERMINAL_STATUSES, Broker, Holding, describe, traced
from stocks_on_the_move.context import ist_now
from stocks_on_the_move.execution import ORDER_COLUMNS
from stocks_on_the_move.files import read_regular
from stocks_on_the_move.ledger import OUTSIDE_MARK, TRADE_COLUMNS, read_state, save_state
from stocks_on_the_move.logging_setup import configure_logging
from stocks_on_the_move.momentum import authenticate
from stocks_on_the_move.outside import (
    NAME,
    Entry,
    OutsideRecord,
    OutsideRecordError,
    exclusively,
    read_record,
    text_of,
    write_record,
)
from stocks_on_the_move.ownership import Ownership, nse_symbol_of, share_symbol
from stocks_on_the_move.reconcile import nothing_filled, read_holdings, read_listings, sent_orders
from stocks_on_the_move.settings import Settings, SettingsError
from stocks_on_the_move.universe import Listing, NseArchives, UniverseSource

logger = logging.getLogger(__name__)

Ask = Callable[[str], str]
Say = Callable[[str], None]

_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_WHOLE = re.compile(r"[0-9]+")


class Refused(RuntimeError):
    """Nothing is written, and why. The words are ours and the names the strategy's own, never an answer of Kite's."""


# ── what it goes by, read exactly ────────────────────────────────────────
@dataclass(frozen=True)
class Trade:
    """A row of the trades ledger, as far as it is read here."""

    day: date
    side: str
    symbol: str


@dataclass(frozen=True)
class SentOrder:
    """A row of a live run's ``orders.csv``. ``filled`` is ``None`` where the row leaves the quantity blank."""

    run: str  # the run's directory: <date>/<time>-<mode>
    row: int  # its place in the table, the first being 1
    day: date
    order_id: str
    symbol: str
    side: str
    quantity: int
    status: str
    filled: int | None
    unfilled: bool  # it says finally that nothing filled

    @property
    def settled(self) -> bool:
        """Whether the row says finally what became of the order, whatever that is."""
        return self.unfilled or (self.status in TERMINAL_STATUSES and self.filled is not None)


@dataclass(frozen=True)
class Inputs:
    """Everything the command decides by. Two readings that are equal say the same; ``repr`` shows none of it."""

    day: date
    account: str = field(repr=False)
    rows: tuple[Holding, ...] = field(repr=False)
    listings: Mapping[str, Listing] = field(repr=False)
    record: OutsideRecord | None = field(repr=False)
    state: Mapping[str, Any] = field(repr=False)
    current: Mapping[str, int] | None = field(repr=False)  # current_portfolio.csv; None where there is none
    after: Mapping[str, int] | None = field(repr=False)  # next_portfolio.csv
    trades: tuple[Trade, ...] = field(repr=False)
    orders: tuple[SentOrder, ...] = field(repr=False)
    texts: Mapping[str, str] = field(repr=False)  # each of these files as it was, so that no change to one is missed

    @property
    def ledger(self) -> Mapping[str, int]:
        return self.current or {}

    @property
    def lost(self) -> bool:
        """A record was made once, and there is none now."""
        return self.record is None and OUTSIDE_MARK in self.state


def read_inputs(settings: Settings, broker: Broker, source: UniverseSource, now: Callable[[], datetime]) -> Inputs:
    """Every input, read now; ``Refused`` for the first that says nothing may be written (point 11)."""
    s = settings
    day = now().date()
    account = broker.account()
    if not account:
        raise Refused("Kite did not say whose account this is: log in again with KITE_FORGET_SESSION=1")
    path = Path(s.outside_holdings_file)
    try:
        record = read_record(path)
    except OutsideRecordError as exc:
        raise Refused(f"{exc}. Put it back from a backup, or move it away and make it again") from None
    if record is not None and record.account != account:
        raise Refused(f"{path} is the record of another account")
    try:
        state = read_state(s.state_file)
    except (OSError, ValueError, RecursionError) as exc:
        raise _unreadable(s.state_file, exc) from None

    texts: dict[str, str] = {}
    current, after = read_exactly(s.portfolio_file, texts), read_exactly(s.out_file, texts)
    trades = read_trades(s.trades_ledger_file, texts)
    if current is None and (after or trades):
        what = s.out_file if after else s.trades_ledger_file
        raise Refused(f"there is no {s.portfolio_file}, and {what} says that the strategy has traded")
    orders = tuple(live_orders(Path(s.runs_dir), texts))
    if any(trade.day >= day for trade in trades):
        raise Refused("a trade was booked today, and the account does not show it until the next trading day")
    if any(order.day >= day and not order.unfilled for order in orders):
        raise Refused("an order of a live run today may have filled, and the account shows it only from the next day")

    try:
        rows = read_holdings(broker)
    except Exception as exc:
        raise Refused(f"the account's holdings could not be read: {describe(exc)}") from None
    listings = read_listings(source, fetch=True)
    if not listings or not any(listing.isin for listing in listings.values()):
        raise Refused("NSE's list could not be read, or has no ISINs")
    rows = tuple(sorted(rows, key=repr))
    return Inputs(day, account, rows, listings, record, state, current, after, trades, orders, texts)


def _unreadable(path: str | Path, why: Exception | str) -> Refused:
    return Refused(f"{path} cannot be read exactly ({why if isinstance(why, str) else type(why).__name__})")


def _text_of(path: str | Path, texts: dict[str, str], *, through_links: bool = True) -> str | None:
    """The file's text, which ``texts`` keeps too; ``None`` where nothing is there."""
    try:
        texts[str(path)] = text = read_regular(Path(path), through_links=through_links)
        return text
    except FileNotFoundError as exc:
        if os.path.islink(path):
            raise _unreadable(path, exc) from None
        return None
    except (OSError, ValueError) as exc:
        raise _unreadable(path, exc) from None


def _shares(cell: str) -> int:
    """A quantity of shares above nought; ``ValueError`` for anything else."""
    if not _WHOLE.fullmatch(cell) or int(cell) == 0:
        raise ValueError("a quantity that is no whole number of shares")
    return int(cell)


def _symbol(cell: str) -> str:
    if not NAME.fullmatch(cell):
        raise ValueError("a symbol that is none")
    return cell


def read_exactly(path: str, texts: dict[str, str]) -> dict[str, int] | None:
    """A portfolio file's holdings, ``None`` without a file; ``Refused`` for one with a row that is not one holding."""
    text = _text_of(path, texts)
    if text is None:
        return None
    held: dict[str, int] = {}
    try:
        for row in csv.reader(io.StringIO(text, newline=""), strict=True):
            symbol, quantity = (cell.strip().upper() for cell in row)
            if symbol in held:
                raise ValueError("a symbol twice")
            held[_symbol(symbol)] = _shares(quantity)
    except (csv.Error, ValueError) as exc:
        raise _unreadable(path, exc) from None
    return held


def _table(path: str | Path, text: str, columns: Iterable[str]) -> list[dict[str, str]]:
    """The rows of a table that has these columns; ``ValueError`` where a column or a cell is missing, or is over."""
    reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
    names = reader.fieldnames
    if names is None or len(set(names)) != len(names) or not set(columns) <= set(names):
        raise ValueError(f"a column is missing or twice in {path}")
    rows = list(reader)
    if any(None in row or None in row.values() for row in rows):
        raise ValueError(f"a row with a cell too many or too few in {path}")
    return rows


def _side(cell: str) -> str:
    side = cell.strip().upper()
    if side not in ("BUY", "SELL"):
        raise ValueError("a side that is neither BUY nor SELL")
    return side


def read_trades(path: str, texts: dict[str, str]) -> tuple[Trade, ...]:
    """The trades ledger's rows; none without a file, and ``Refused`` for one that is not wholly readable."""
    text = _text_of(path, texts)
    if text is None:
        return ()
    trades = []
    try:
        for row in _table(path, text, TRADE_COLUMNS):
            _shares(row["qty"].strip())
            day = datetime.fromisoformat(row["timestamp"].strip()).date()
            trades.append(Trade(day, _side(row["side"]), _symbol(row["symbol"].strip().upper())))
    except (csv.Error, ValueError) as exc:
        raise _unreadable(path, exc) from None
    return tuple(trades)


def live_orders(runs_dir: Path, texts: dict[str, str]) -> list[SentOrder]:
    """Every order in the ``orders.csv`` of every run on disk that could send one, by date and time.

    A run whose ``run.json`` does not say that it was a paper run or a plan
    counts as one that could, as it does for a run (ADR-042). A directory
    that cannot be looked at is ``Refused``: what is deleted from ``runs/``
    is the one thing this cannot see.
    """
    if not os.path.lexists(runs_dir):
        return []
    orders: list[SentOrder] = []
    try:
        days = sorted(name for name in os.listdir(runs_dir) if _DAY.fullmatch(name))
        dirs = [runs_dir / day / name for day in days for name in sorted(os.listdir(runs_dir / day))]
    except OSError as exc:
        raise _unreadable(runs_dir, exc) from None
    for run_dir in dirs:
        try:
            a_run = stat.S_ISDIR(os.stat(run_dir).st_mode)
        except OSError as exc:
            raise _unreadable(run_dir, exc) from None
        if a_run and sent_orders(run_dir):
            orders += _orders_of(run_dir, texts)
    return orders


def _orders_of(run_dir: Path, texts: dict[str, str]) -> list[SentOrder]:
    path = run_dir / "orders.csv"
    run = f"{run_dir.parent.name}/{run_dir.name}"
    text = _text_of(path, texts, through_links=False)
    if text is None:
        return []  # a live run sends no order without its row
    orders = []
    try:
        day = date.fromisoformat(run_dir.parent.name)
        for i, row in enumerate(_table(path, text, ORDER_COLUMNS), start=1):
            filled = row["filled_qty"].strip()
            if filled and not _WHOLE.fullmatch(filled):
                raise ValueError("a filled quantity that is no whole number of shares")
            status = row["status"].strip().upper()
            if not status:
                raise ValueError("a row without a status")
            orders.append(
                SentOrder(
                    run,
                    i,
                    day,
                    row["order_id"].strip(),
                    _symbol(row["symbol"].strip().upper()),
                    _side(row["side"]),
                    _shares(row["requested_qty"].strip()),
                    status,
                    int(filled) if filled else None,
                    nothing_filled(row),
                )
            )
    except (csv.Error, ValueError) as exc:
        raise _unreadable(path, exc) from None
    return orders


# ── what would be written ────────────────────────────────────────────────
@dataclass(frozen=True)
class Withheld:
    """A holding the strategy's own records have a purchase of: not offered, unless the owner names it."""

    entry: Entry = field(repr=False)
    where: tuple[str, ...]  # the records that have the purchase
    orders: tuple[SentOrder, ...]  # those of the purchases whose row does not say what became of them


@dataclass(frozen=True)
class Proposal:
    add: tuple[Entry, ...] = field(repr=False)
    drop: tuple[Entry, ...] = field(repr=False)
    withheld: tuple[Withheld, ...] = field(repr=False)
    mine: Withheld | None = field(repr=False)  # the one the owner named; it is in ``add`` too
    notes: tuple[str, ...] = field(repr=False)


def propose(inputs: Inputs, *, remove: str = "", mine: str = "") -> Proposal:
    """What would go on the record and what would come off it (points 10 and 12). Writes nothing and asks nothing."""
    own = Ownership(inputs.record, inputs.rows, inputs.listings)
    entries = inputs.record.entries if inputs.record is not None else ()
    known = {symbol: _may_be(own, (), [symbol]) for symbol in inputs.ledger}
    ours = {isin for isins, _ in known.values() for isin in isins}
    our_symbols = {name for _, symbols in known.values() for name in symbols}
    # Identified as a run would identify it, and nothing else that may be it: the wider reading adds doubt alone
    unresolved = sorted(s for s, (isins, _) in known.items() if not own.known_as(s)[0] or len(isins) != 1)
    notes: list[str] = []

    def settle_first(entry: Entry) -> bool:
        """An entry that is a holding of the ledger, or may be one: it is never dropped."""
        return bool(unresolved) or entry.isin in ours or bool(_forms(entry.symbol, entry.nse_symbol) & our_symbols)

    drop: list[Entry] = []
    removed: set[str] = set()  # every ISIN of the stock the owner takes off, which this use does not offer again
    if remove:
        named = [entry for entry in entries if remove.upper() in (entry.symbol, entry.nse_symbol, entry.isin)]
        if len(named) != 1:
            raise Refused(f"--remove {remove} names {len(named)} entries of the record, and must name exactly one")
        if settle_first(named[0]):
            raise Refused(
                f"--remove {remove}: it is a holding of the ledger, or cannot be told from one. "
                "Settle the portfolio file first"
            )
        drop.append(named[0])
        removed, _ = _may_be(own, [named[0].isin], [named[0].symbol, named[0].nse_symbol])
    there = {row.isin for row in inputs.rows}
    gone = [entry for entry in entries if entry.isin not in there and entry not in drop]
    if gone and "" in there:
        notes.append("A row of the account has no ISIN, so nothing is taken off the record for being gone.")
    elif gone:
        kept = [entry for entry in gone if settle_first(entry)]
        drop += [entry for entry in gone if entry not in kept]
        if kept:
            notes.append(
                "No longer in the account, and kept on the record: it is a holding of the ledger, or cannot be told "
                f"from one. Settle the portfolio file first: {_names(entry.symbol for entry in kept)}"
            )

    recorded = {entry.isin for entry in entries}
    offered: dict[str, Entry] = {}
    for row in sorted(inputs.rows, key=lambda row: (row.exchange != "NSE", row.tradingsymbol)):  # NSE's symbol first
        nse_symbol = nse_symbol_of(row, inputs.listings)
        if row.owned <= 0 or row.isin in ours | recorded | removed:
            continue
        if not row.isin or not NAME.fullmatch(row.tradingsymbol):
            notes.append(f"Without an ISIN or a symbol, so not offered: {row.tradingsymbol or 'a row without a name'}")
            continue
        offered.setdefault(row.isin, Entry(row.isin, row.tradingsymbol, nse_symbol, inputs.day))
    if unresolved and offered:
        notes.append(
            "Nothing is added while a holding of the ledger has no ISIN, or two: a holding of the account may be it "
            f"under another name: {_names(unresolved)}"
        )
        offered = {}
    absent = sorted(symbol for symbol, (isins, _) in known.items() if not isins & there)
    if absent and offered:
        notes.append(f"In the ledger and not in the account, under this name or another: {_names(absent)}")

    withheld = [found for entry in offered.values() if (found := _purchases_of(inputs, own, entry)) is not None]
    unnamed = [symbol for symbol in _bought(inputs) if not own.known_as(symbol)[0]]
    if unnamed and offered:
        notes.append(
            "The strategy's records have purchases that today's list gives no ISIN for. If a holding below is one of "
            f"them under a new name, it is the strategy's: {_names(unnamed)}"
        )
    chosen: Withheld | None = None
    if mine:
        matching = [w for w in withheld if mine.upper() in (w.entry.symbol, w.entry.nse_symbol, w.entry.isin)]
        if len(matching) != 1:
            raise Refused(f"--mine {mine} names {len(matching)} of the holdings not offered, and must name exactly one")
        chosen = matching[0]
        withheld.remove(chosen)
    not_offered = {w.entry.isin for w in withheld}
    add = tuple(entry for isin, entry in offered.items() if isin not in not_offered)
    return Proposal(add, tuple(drop), tuple(withheld), chosen, tuple(notes))


def _forms(*symbols: str) -> set[str]:
    """The symbols as they are and, of each that is a share's, without its series."""
    return {form for symbol in symbols for form in (symbol, share_symbol(symbol)) if form}


def _may_be(own: Ownership, isins: Iterable[str], symbols: Iterable[str]) -> tuple[set[str], set[str]]:
    """Every ISIN and every symbol of what may be the stock these are of, whatever the exchange.

    It goes further than a run does (``Ownership.same_as``), which takes a
    symbol for a stock's only under NSE. Here a symbol of BSE's counts as
    well, with its series or without: to take one stock for another costs the
    owner a question, and to miss one could put the strategy's on record.
    """
    known, called = {isin for isin in isins if isin}, _forms(*symbols)
    while True:
        more, names = own.same_as(known, map(share_symbol, called))
        rows = [row for row in own.rows or () if row.isin in more or _forms(row.tradingsymbol) & called]
        more = more | {row.isin for row in rows if row.isin}
        names = called | names | _forms(*(row.tradingsymbol for row in rows))
        if (more, names) == (known, called):
            return known, called
        known, called = more, names


def _names(symbols: Iterable[str]) -> str:
    return ", ".join(sorted(symbols))


def _bought(inputs: Inputs) -> set[str]:
    """Every symbol the strategy's own records have a purchase of, or one that may have been made."""
    return (
        {trade.symbol for trade in inputs.trades if trade.side == "BUY"}
        | set(inputs.after or {})
        | {order.symbol for order in inputs.orders if order.side == "BUY" and not order.unfilled}
    )


def _purchases_of(inputs: Inputs, own: Ownership, entry: Entry) -> Withheld | None:
    """The purchases of this stock in the strategy's own records, under any symbol of its; ``None`` for none."""
    isins, symbols = _may_be(own, [entry.isin], [entry.symbol, entry.nse_symbol])
    same = {s for s in _bought(inputs) if _forms(s) & symbols or _may_be(own, (), [s])[0] & isins}

    where: list[str] = []
    if any(trade.side == "BUY" and trade.symbol in same for trade in inputs.trades):
        where.append("the trades ledger")
    if same & set(inputs.after or {}):
        where.append("next_portfolio.csv")
    orders = [o for o in inputs.orders if o.side == "BUY" and not o.unfilled and o.symbol in same]
    where += sorted({f"orders.csv of {order.run}" for order in orders})
    if not where:
        return None
    return Withheld(entry, tuple(where), tuple(order for order in orders if not order.settled))


# ── the owner's answers, and the write ───────────────────────────────────
def confirm(
    settings: Settings,
    broker: Broker,
    source: UniverseSource,
    *,
    ask: Ask,
    say: Say,
    now: Callable[[], datetime] = ist_now,
    remove: str = "",
    mine: str = "",
) -> bool:
    """Show what would change, ask, and write it; whether a record was written. ``Refused`` where none may be."""
    seen = read_inputs(settings, broker, source, now)
    plan = propose(seen, remove=remove, mine=mine)
    for note in plan.notes:
        say(note)
    for withheld in plan.withheld:
        symbol = withheld.entry.symbol
        say(
            f"{symbol}: not offered. The strategy has a purchase of it on record ({', '.join(withheld.where)}), so the "
            f"shares may belong in {settings.portfolio_file}. If they are yours all the same: --mine {symbol}"
        )
    if not (plan.add or plan.drop or seen.lost):
        say("Nothing to write.")
        return False

    _ask_promoted(settings, seen, ask, say)
    _ask_strategy(seen, ask, say)
    if plan.mine is not None:
        _ask_orders(plan.mine, ask, say)

    if plan.add:
        say(f"Not the strategy's, and to go on the record ({len(plan.add)}): {_names(e.symbol for e in plan.add)}")
    if plan.drop:
        say(f"To come off the record ({len(plan.drop)}): {_names(e.symbol for e in plan.drop)}")
    if not plan.add and not plan.drop:
        say("The record is made again, with no holding on it.")
    say("No run buys or sells a stock on the record. What was deleted from the runs directory was not looked at.")
    if ask("Type yes to write it: ") != "yes":
        raise Refused("it was not confirmed")

    kept = [e for e in (seen.record.entries if seen.record is not None else ()) if e not in plan.drop]
    record = OutsideRecord(seen.account, (*kept, *plan.add))
    with exclusively(settings):
        if read_inputs(settings, broker, source, now) != seen:
            raise Refused("something it goes by has changed since it was shown. Start again")
        _write(settings, seen, record)
    say(f"Written: {len(record.entries)} holding(s) on record in {settings.outside_holdings_file}.")
    return True


def _write(settings: Settings, seen: Inputs, record: OutsideRecord) -> None:
    """The mark before the first record, then the record: a write cut short between them reads as a lost record."""
    try:
        text_of(record)  # one that could not be read back is refused before the mark says that there is one
        if OUTSIDE_MARK not in seen.state:
            save_state(settings.state_file, {**seen.state, OUTSIDE_MARK: True})
        write_record(Path(settings.outside_holdings_file), record)
    except (OSError, ValueError) as exc:
        raise Refused(f"it could not be written ({type(exc).__name__}). Use the command again") from None


def _ask_promoted(settings: Settings, seen: Inputs, ask: Ask, say: Say) -> None:
    """Where the two portfolio files differ: that the last run's result was promoted, and the rest is a correction."""
    if seen.current is None or seen.after is None or seen.current == seen.after:
        return
    say(f"{settings.portfolio_file} and {settings.out_file} differ in these holdings of the strategy's:")
    for symbol in sorted(seen.current.keys() | seen.after.keys()):
        now_held, after = seen.current.get(symbol, 0), seen.after.get(symbol, 0)
        if now_held != after:
            say(f"  {symbol}: {now_held} in the first, {after} in the second")
    say("A file's date is no evidence of it, so say it: the last run's result was promoted, and this is a correction.")
    if ask("Type promoted if that is so: ") != "promoted":
        raise Refused("the last run's result has first to be promoted to the portfolio file")


def _ask_strategy(seen: Inputs, ask: Ask, say: Say) -> None:
    """Where the record was lost: that every share the ledger has is the strategy's."""
    if not seen.lost:
        return
    say("There was a record of outside holdings, and it is not there. A stock that was on it and is in the ledger")
    say("too would now be taken for the strategy's. A record put back from a backup needs no answer here.")
    if not seen.ledger:
        return
    say("The ledger's holdings:")
    for symbol, quantity in sorted(seen.ledger.items()):
        say(f"  {symbol}: {quantity}")
    if ask("Type strategy if all of these shares are the strategy's: ") != "strategy":
        raise Refused("the portfolio file has first to be settled: only the strategy's own shares belong in it")


def _ask_orders(mine: Withheld, ask: Ask, say: Say) -> None:
    """For each purchase whose row does not say what became of it: what did."""
    for order in mine.orders:
        known_as = f"order id {order.order_id}" if order.order_id else "no order id"
        say(
            f"{order.symbol}: the run {order.run} sent an order to buy {order.quantity} on {order.day.isoformat()} "
            f"(row {order.row} of its orders.csv, {known_as}), "
            "and the row does not say what became of it."
        )
        say("Kite's order book covers one day. For an older order look in Console's tradebook or the contract note.")
        answer = ask("Type nothing filled, or booked if it filled and its shares have been accounted for since: ")
        if answer not in ("nothing filled", "booked"):
            raise Refused("what became of that order has first to be known")


# ── the command ──────────────────────────────────────────────────────────
def _is_terminal(stream: IO[str] | None) -> bool:
    """Whether the stream is a terminal, and nothing that says of itself that it stands for one."""
    try:
        return stream is not None and stream.isatty()
    except ValueError:  # it is closed
        return False


def _asked(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return ""


def main(argv: Sequence[str] | None = None) -> int:
    """``stocks-on-the-move-outside [--remove SYMBOL] [--mine SYMBOL]``. 0 written or nothing to write, 1 refused."""
    parser = argparse.ArgumentParser(
        prog="stocks-on-the-move-outside",
        description="Put on record which holdings of the account are not the strategy's (ADR-053). It shows what it "
        "would write and asks first. It sends no order.",
    )
    parser.add_argument("--remove", metavar="SYMBOL", default="", help="take this one off the record")
    known = "offer this one, though the strategy's own records have a purchase of it"
    parser.add_argument("--mine", metavar="SYMBOL", default="", help=known)
    args = parser.parse_args(argv)
    configure_logging("INFO")
    try:
        settings = Settings.from_env()
    except SettingsError as exc:
        logger.error("%s", exc)
        return 2
    configure_logging(settings.log_level)
    if not _is_terminal(sys.stdin) or not _is_terminal(sys.stdout):
        logger.error("This asks questions, and shows symbols of the account to a terminal only: run it in one")
        return 1

    failure: BaseException | None = None
    try:
        broker = authenticate(settings)
        confirm(settings, broker, NseArchives(settings), ask=_asked, say=print, remove=args.remove, mine=args.mine)
    except (Exception, KeyboardInterrupt) as exc:
        # Only kept here, and dealt with below, where no error is being handled: Python would print the two
        # together, text and all (ADR-050)
        failure = exc
    if isinstance(failure, KeyboardInterrupt):
        raise KeyboardInterrupt
    if isinstance(failure, Refused | OutsideRecordError):
        print(f"The record was not written: {failure}")
        return 1
    if failure is not None:
        logger.error("The record was not written: %s\n%s", describe(failure), traced(failure))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
