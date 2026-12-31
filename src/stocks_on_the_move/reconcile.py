"""What the account holds, set against the ledger before the run decides (ADR-042).

A live run, and a plan of one, reads the account's holdings and funds at
step 3 and compares them with the portfolio file and the ledger's cash at
step 4, as soon as NSE's list is read. A kill-switch run ends before the
list is read, so it compares at step 3, by trading symbol alone. A paper
run does not compare: its ledger records trades that were never sent.

The comparison reports: ``reconcile.csv`` for the ledger's holdings, an
entry in ``run.json``, one WARNING per difference and one INFO line when
there is none. A read that fails is an ERROR and ``failed`` in
``run.json``. Nothing here stops a run, a kill switch among them: every
failure is caught, logged by its type and left behind.

Under ``RECONCILE=warn`` nothing is held back, and one thing still changes
what the run trades: a holding the instrument list no longer names is
carried under its new series (below). Under ``block_buys`` a run that finds
a difference, or cannot look, sends no buy and no top-up besides:
``report`` returns the causes, and the size rebalance and the buy step
write ``SKIP:reconcile`` where every other rule let a buy through. Exits
and decreases go. Each cause is settled here, before the run trades, so a
run's own exits never hold back its own buys. The causes: a read that
failed, a cash figure Kite did not give, a cash shortfall beyond
``RECONCILE_CASH_TOLERANCE``, a quantity that differs, a holding at the
broker that neither the ledger nor the record of outside holdings has, a
holding of the ledger that is on that record or is not known not to be
(ADR-053), a holding the instrument list no longer names that could not be
followed, a trade booked today by an earlier run, and an order of an
earlier live run today whose row in that run's ``orders.csv`` does not say
finally that nothing filled.

What may be written of the broker's answers is what CLAUDE.md rule 9
allows and nothing else: the broker's quantity for a holding the ledger
has and the exchange Kite reports it under, the count of those holdings
with shares in the T+1 quantity, the count of holdings the ledger does not
have, the count of those the record of outside holdings has and of its
entries that are gone, and the equity segment's funds figures. A holding the
ledger does not have is counted, and never named, counted in shares or
valued. One the ledger has that may be the owner's is named, without the
broker's quantity. An error is logged by its type alone: its message may
quote Kite's answer.

A holding the instrument list no longer names is followed to the one
symbol the list has for its base symbol, on the evidence of the broker's
row: ``follow`` says which, and the run carries the holding under that
symbol from the comparison on. ``FOLLOWS_MOVED_HOLDINGS`` switches it. It
is on since ADR-051, which set it and the default before the run of
ADR-042's plan step 5 had borne out the quantities both rest on. ADR-054
says how that check is still made.

``compare`` is the pure part: positions, the broker's rows, the list's
ISINs and the sides booked today in, rows and counts out. The day's trades
are read for it afresh and kept nowhere: the run's own record of them
(ADR-048) is taken when a step first asks, as it was before there was a
comparison, so that looking changes no decision.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import logging
import os
import stat
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from stocks_on_the_move.broker import TERMINAL_STATUSES, Broker, Funds, Holding, Instrument, share_count
from stocks_on_the_move.context import RunContext
from stocks_on_the_move.files import read_regular
from stocks_on_the_move.funds import fund_of
from stocks_on_the_move.ledger import read_booked_today
from stocks_on_the_move.settings import Settings
from stocks_on_the_move.universe import Listing, UniverseSource, base_symbol, known_isin, series_of

logger = logging.getLogger(__name__)

RECONCILE_COLUMNS = ["symbol", "ledger_qty", "broker_qty", "exchange", "matched_by", "verdict"]

# The series NSE's two lists have. Only a holding in one of them takes its base symbol's ISIN from the list:
# ``base_symbol`` makes XYZ of XYZ-N1 too, and a bond is not the share.
LISTED_SERIES = frozenset({"EQ", "BE", "BZ"})

# The broker's cash is ``live_balance``: the ADR's reading until its last validation run says otherwise.
CASH_FIGURE = "live_balance"

# The statuses that say an order ended, where the row's filled quantity is nought, without a share changing hands:
# the broker's two, and REFUSED, which a send answered with a 4xx leaves.
NOTHING_FILLED = frozenset({"REFUSED", "REJECTED", "CANCELLED"})

# Whether a run that compares follows a holding the instrument list no longer names (the ADR's point 6).
# On since the commit that made ``block_buys`` the default, before the quantities were checked (ADR-051); that
# check is ADR-054's.
# Never set anywhere else.
FOLLOWS_MOVED_HOLDINGS = True

Verdict = Literal["match", "fewer", "more", "absent", "traded_today", "conflict", "unresolved"]

# The verdict of a holding that is on record as the owner's, or is not known not to be, by the reason no order is
# sent for it (ADR-053). The graver first, for holdings that are counted together
CLAIMS: dict[str, Verdict] = {"ownership_conflict": "conflict", "ownership_unresolved": "unresolved"}

# Why a holding the instrument list no longer names was not followed
Unresolved = Literal[
    "holding_series",  # the holding is a bond, a rights entitlement, an SME share: never followed into a share
    "no_candidate",  # no NSE instrument shares its base symbol
    "several_candidates",  # more than one does
    "candidate_series",  # the one that does is no share in EQ, BE or BZ
    "no_isin",  # NSE's list gives the base symbol no ISIN to look for
    "no_row",  # the broker has no holding with that ISIN
    "not_adding_up",  # the portfolio's positions of that base symbol are not the broker's quantity together
]


@dataclass(frozen=True)
class Move:
    """Positions of one base symbol, carried from here on as the one symbol the instrument list has for it.

    ``was`` is every position the move takes the place of: the holdings the
    list no longer names, and the one already under ``to`` where the
    portfolio had it. ``quantity`` is their sum.
    """

    to: str
    was: tuple[str, ...]
    quantity: int

    @property
    def gone(self) -> list[str]:
        return [symbol for symbol in self.was if symbol != self.to]


@dataclass(frozen=True)
class Row:
    """One holding of the ledger beside what the broker has of it.

    ``broker_qty`` is the settled plus the T+1 quantity of every row of the
    broker's that is this holding's, and ``None`` where there is no such
    row. ``fewer`` and ``more`` say what the broker has against the ledger.
    Holdings of the ledger that share an ISIN are counted together: each
    keeps its own ``ledger_qty``, and they share the broker's quantity and
    the verdict of the two sums. ``counted`` is the ledger's side of that
    sum, for the log line; the table has the six columns before it.
    ``conflict`` and ``unresolved`` say that the shares at the broker may be
    the owner's (ADR-053). They have no quantity of the broker's, and nor
    does any holding that is counted with them.
    """

    symbol: str
    ledger_qty: int
    broker_qty: int | None
    exchange: str
    matched_by: Literal["isin", "symbol", ""]
    verdict: Verdict
    counted: int = field(default=0, compare=False)

    def as_row(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "ledger_qty": self.ledger_qty,
            "broker_qty": "" if self.broker_qty is None else self.broker_qty,
            "exchange": self.exchange,
            "matched_by": self.matched_by,
            "verdict": self.verdict,
        }


@dataclass(frozen=True)
class Comparison:
    """The ledger's holdings, each with its verdict, and the counts that are not in the rows."""

    rows: tuple[Row, ...]
    with_t1: int  # holdings compared whose rows at the broker had shares in the T+1 quantity
    broker_only: int  # rows of the broker's, with shares, that neither a holding of the ledger nor the record matched
    outside: int = 0  # and those the record has: what the owner said is not the strategy's (ADR-053)
    outside_gone: int | None = 0  # the entries of the record in no row; ``None`` where a row without an ISIN may be one

    @property
    def traded_today(self) -> list[Row]:
        return [row for row in self.rows if row.verdict == "traded_today"]

    @property
    def compared(self) -> list[Row]:
        return [row for row in self.rows if row.verdict in ("match", "fewer", "more", "absent")]

    @property
    def differing(self) -> list[Row]:
        return [row for row in self.rows if row.verdict in ("fewer", "more", "absent")]


@dataclass(frozen=True)
class Account:
    """What the two reads of step 3 returned: ``None`` where a read failed, which ``failed`` names."""

    holdings: tuple[Holding, ...] | None
    funds: Funds | None
    failed: tuple[str, ...] = ()


def blocks(settings: Settings) -> bool:
    """Whether a cause holds back this run's buys: under ``block_buys``, and never in a kill switch, which buys none."""
    return settings.reconcile == "block_buys" and not settings.kill_switch


def compares(settings: Settings) -> bool:
    """Whether this run compares: a live run and a plan of one, unless ``RECONCILE=off``.

    The settings say it, not the broker in the context: a plan runs over a
    paper broker whichever run it plans, and a plan made with
    ``ALLOW_KITE_EXECUTION=0`` plans a paper run.
    """
    return settings.reconcile != "off" and settings.allow_kite_execution


def isin_of(symbol: str, listings: Mapping[str, Listing]) -> str:
    """The ISIN NSE's list gives a holding: its base symbol's, and only for a holding in EQ, BE or BZ.

    A liquid fund's is the table's (ADR-056): NSE's list of shares has none.
    """
    if (fund := fund_of(symbol)) is not None:
        return fund.isin
    if series_of(symbol) not in LISTED_SERIES:
        return ""
    listing = listings.get(base_symbol(symbol))
    return listing.isin if listing is not None else ""


def follow(
    positions: Mapping[str, int],
    instruments: Sequence[Instrument],
    listings: Mapping[str, Listing],
    holdings: Sequence[Holding],
) -> tuple[list[Move], dict[str, Unresolved]]:
    """Which holdings the instrument list no longer names are followed, and why each of the others is not.

    A holding is followed when its own symbol is in EQ, BE or BZ, exactly
    one NSE instrument shares its base symbol, that instrument is a share
    in one of those series too, and the broker has a holding with the ISIN
    NSE's list gives the base symbol, under whatever exchange and symbol
    Kite reports it. Where the portfolio has more than one position of that
    base symbol in those series, the one already under the new symbol among
    them, they are followed only when together they are the broker's
    quantity: when they are not, the same shares may be in the file twice,
    and each is left as it is.

    Returns the moves and, for each holding left as it is, the reason. It
    changes nothing, and its result does not depend on the order of the
    positions, the instruments or the rows.
    """
    named: set[str] = set()
    sharing: dict[str, list[Instrument]] = {}
    for instrument in instruments:
        symbol = instrument.tradingsymbol.upper()
        named.add(symbol)
        sharing.setdefault(base_symbol(symbol), []).append(instrument)
    owned: dict[str, int] = {}
    for row in holdings:
        if row.isin:
            owned[row.isin] = owned.get(row.isin, 0) + row.owned
    held = {symbol.upper(): qty for symbol, qty in positions.items()}
    lost = sorted(symbol for symbol in held if symbol not in named)

    moves: list[Move] = []
    unresolved: dict[str, Unresolved] = {}
    for base in sorted({base_symbol(symbol) for symbol in lost}):
        ours = [symbol for symbol in lost if base_symbol(symbol) == base]
        shares = [symbol for symbol in ours if series_of(symbol) in LISTED_SERIES]
        unresolved.update({symbol: "holding_series" for symbol in ours if symbol not in shares})
        if not shares:
            continue
        candidates = sharing.get(base, [])
        listing = listings.get(base)
        isin = listing.isin if listing is not None else ""
        together = sorted(s for s in held if base_symbol(s) == base and series_of(s) in LISTED_SERIES)
        quantity = sum(held[symbol] for symbol in together)
        reason: Unresolved
        if not candidates:
            reason = "no_candidate"
        elif len(candidates) > 1:
            reason = "several_candidates"
        elif not _is_listed_share(candidates[0]):
            reason = "candidate_series"
        elif not isin:
            reason = "no_isin"
        elif owned.get(isin, 0) <= 0:  # a row without a share is no holding
            reason = "no_row"
        elif len(together) > 1 and quantity != owned[isin]:
            reason = "not_adding_up"
        else:
            moves.append(Move(candidates[0].tradingsymbol.upper(), tuple(together), quantity))
            continue
        unresolved.update(dict.fromkeys(shares, reason))
    return moves, unresolved


def _is_listed_share(instrument: Instrument) -> bool:
    """An NSE equity instrument in EQ, BE or BZ: what the run's universe is made of."""
    return (
        instrument.instrument_type == "EQ"
        and instrument.segment == "NSE"
        and series_of(instrument.tradingsymbol) in LISTED_SERIES
    )


def compare(
    positions: Mapping[str, int],
    holdings: Sequence[Holding],
    listings: Mapping[str, Listing],
    booked: Mapping[str, Collection[str]] | None = None,
    *,
    recorded: Collection[str] = (),
    claims: Mapping[str, str] | None = None,
) -> Comparison:
    """Set the ledger's holdings against the broker's rows.

    A holding's rows are the broker's rows with its ISIN, under whatever
    exchange and trading symbol Kite reports them, where NSE's list gives
    the holding one; without an ISIN, the rows under NSE with its trading
    symbol. A holding with an ISIN is never matched by its symbol. Each row
    of the broker's is taken once: the ISINs first, then the symbols over
    what is left. The quantity is the settled plus the T+1 quantity, added
    over a holding's rows.

    ``booked`` gives the sides booked today for each name that has a trade
    booked today. A holding with one cannot be checked until the next
    trading day: it reads ``traded_today``. The broker's rows for a name
    sold out today, one the ledger no longer holds and has a sale booked
    for, are set aside, so that they are not counted among the rows the
    ledger does not have. A purchase alone sets nothing aside: shares at
    the broker that the portfolio file does not have are counted.

    ``recorded`` is the ISINs on record as not the strategy's (ADR-053): a
    row with one of them that no holding of the ledger matched is counted as
    ``outside`` and not as one the ledger does not have. A row without an
    ISIN is never that. ``claims`` gives, for a holding of the ledger that
    no order is sent for because it may be the owner's, the reason: it is
    not compared, traded today or not, and nor is one counted with it.

    The result does not depend on the order of the rows or of the positions.
    """
    held = {symbol.upper(): qty for symbol, qty in positions.items()}

    def key_of(symbol: str) -> tuple[Literal["isin", "symbol"], str]:
        isin = isin_of(symbol, listings)
        return ("isin", isin) if isin else ("symbol", symbol)

    by_key: dict[tuple[str, str], list[int]] = {}
    for i, row in enumerate(holdings):
        if row.isin:
            by_key.setdefault(("isin", row.isin), []).append(i)
        if row.exchange == "NSE" and row.tradingsymbol:
            by_key.setdefault(("symbol", row.tradingsymbol), []).append(i)

    groups: dict[tuple[Literal["isin", "symbol"], str], list[str]] = {}
    for symbol in sorted(held):
        groups.setdefault(key_of(symbol), []).append(symbol)
    sides: dict[str, set[str]] = {}
    for symbol, its in (booked or {}).items():
        sides.setdefault(symbol.upper(), set()).update(side.upper() for side in its)
    traded_keys = {key_of(symbol) for symbol in sides}
    sold_out = {key_of(symbol) for symbol, its in sides.items() if "SELL" in its} - set(groups)

    taken: set[int] = set()
    found: dict[tuple[str, str], list[int]] = {}
    # the ISINs before the symbols, each in a fixed order; then what was sold out today, which gets no row
    for key in sorted(groups, key=lambda k: (k[0] != "isin", k[1])) + sorted(sold_out):
        found[key] = [i for i in by_key.get(key, []) if i not in taken]
        taken.update(found[key])

    rows: list[Row] = []
    with_t1 = 0
    for key, symbols in groups.items():
        theirs = [holdings[i] for i in found[key]]
        ledger_qty = sum(held[symbol] for symbol in symbols)
        broker_qty = sum(row.owned for row in theirs) if theirs else None
        verdict: Verdict
        claimed = {(claims or {}).get(symbol) for symbol in symbols}
        claim = next((verdict for reason, verdict in CLAIMS.items() if reason in claimed), None)
        if claim is not None:
            verdict, broker_qty = claim, None
        elif key in traded_keys:
            verdict = "traded_today"
        elif broker_qty is None:
            verdict = "absent"
        elif broker_qty == ledger_qty:
            verdict = "match"
        else:
            verdict = "fewer" if broker_qty < ledger_qty else "more"
        if verdict != "traded_today" and claim is None and any(row.t1_quantity > 0 for row in theirs):
            with_t1 += len(symbols)
        exchange = "|".join(sorted({row.exchange for row in theirs if row.exchange}))
        rows.extend(
            Row(symbol, held[symbol], broker_qty, exchange, key[0] if theirs else "", verdict, ledger_qty)
            for symbol in symbols
        )

    # a row without a share is no holding; one with shares that nothing matched is one the ledger does not have
    left = [row for i, row in enumerate(holdings) if i not in taken and row.owned > 0]
    gone = len(set(recorded) - {row.isin for row in holdings})
    outside = sum(1 for row in left if row.isin and row.isin in recorded)
    return Comparison(
        tuple(sorted(rows, key=lambda row: row.symbol)),
        with_t1,
        broker_only=len(left) - outside,
        outside=outside,
        outside_gone=None if gone and any(not row.isin for row in holdings) else gone,
    )


def read_holdings(broker: Broker) -> tuple[Holding, ...]:
    """The broker's rows, each with its ISIN or with none: one that has not the form of an ISIN tells nothing."""
    return tuple(replace(row, isin=known_isin(row.isin)) for row in broker.holdings())


def read_listings(source: UniverseSource, *, fetch: bool = False) -> dict[str, Listing] | None:
    """What NSE's list says of each symbol, with an ISIN or with none; ``None``, and an ERROR, where it is not read.

    ``fetch`` asks for the list first, for a kill switch, which has read none.
    """
    try:
        if fetch:
            source.symbols()  # or its last-good copy, when NSE gives no answer
        said = source.listings()
        return {symbol: replace(listing, isin=known_isin(listing.isin)) for symbol, listing in said.items()}
    except Exception as exc:
        logger.error("NSE's list could not be read for the holdings' ISINs (%s)", type(exc).__name__)
        return None


def read_account(ctx: RunContext) -> Account | None:
    """Step 3's two reads, where this run compares; ``None``, and the reason in ``run.json``, where it does not.

    Neither read can stop the run: whatever one raises is logged by its
    type, never by its message, and named in ``failed``.
    """
    s = ctx.settings
    if not compares(s):
        reason = "off" if s.reconcile == "off" else "paper"
        ctx.artifacts.record(reconcile={"mode": s.reconcile, "status": "not_compared", "reason": reason})
        logger.info("RECONCILE: the ledger is not compared with the broker (%s)", reason)
        return None
    holdings: tuple[Holding, ...] | None = None
    funds: Funds | None = None
    failed: list[str] = []
    try:
        holdings = read_holdings(ctx.broker)
    except Exception as exc:
        failed.append("holdings")
        logger.error("RECONCILE: the account's holdings could not be read (%s): not compared", type(exc).__name__)
    try:
        funds = ctx.broker.funds()
    except Exception as exc:
        failed.append("funds")
        logger.error("RECONCILE: the account's funds could not be read (%s): not compared", type(exc).__name__)
    return Account(holdings, funds, tuple(failed))


def sent_orders(run_dir: Path) -> bool:
    """Whether the run that left ``run_dir`` could send an order, by the settings in its ``run.json``.

    A kill-switch run is named alike whether it sold in the account or on
    paper, so the directory's name does not say. A ``run.json`` that cannot
    be read, or does not say, counts as a run that could; so does one that
    is no regular file, which is never opened to be waited on.
    """
    try:
        settings = json.loads(read_regular(run_dir / "run.json"))["settings"]
        live, plan = settings["ALLOW_KITE_EXECUTION"], settings["PLAN_ONLY"]
    except Exception:
        return True
    if not isinstance(live, bool) or not isinstance(plan, bool):
        return True
    return live and not plan


def nothing_filled(row: Mapping[str, Any]) -> bool:
    """Whether an order's row says finally that nothing filled: a final status, and a filled quantity of nought.

    The quantity is read exactly, never through a float, which would make
    nought of ``1e-400``. One that is no number says nothing, and nor does
    a row with a cell too many or too few: which cell is which is then a
    guess.
    """
    if None in row or any(cell is None for cell in row.values()):
        return False
    try:
        unfilled = Decimal(str(row.get("filled_qty")).strip()) == 0
    except ArithmeticError:
        return False
    return unfilled and str(row.get("status")).strip().upper() in NOTHING_FILLED


def may_have_filled(row: Mapping[str, Any]) -> bool:
    """Whether an order may have changed the account: without a final verdict, or filled and perhaps not booked."""
    return not nothing_filled(row)


def open_in_a_fund(row: Mapping[str, Any]) -> bool:
    """Whether an order is one in a liquid fund that has no verdict (ADR-056).

    That is no final status, or a filled quantity that is no whole number of
    units or more than was asked. A row that cannot be read as an order
    counts as one, and so does one that does not say what it is an order in.
    """
    if None in row or any(cell is None for cell in row.values()) or not str(row.get("symbol", "")).strip():
        return True
    if fund_of(str(row["symbol"])) is None:
        return False
    final = str(row.get("status")).strip().upper() in TERMINAL_STATUSES | {"REFUSED"}
    filled, asked = share_count(row.get("filled_qty")), share_count(row.get("requested_qty"))
    return not final or filled is None or asked is None or filled > asked


def _orders_that(run_dir: Path, counts: Callable[[Mapping[str, Any]], bool]) -> int:
    """How many orders in the run's ``orders.csv`` ``counts`` says yes to; one for a table that cannot be read.

    No table is no order: a live run sends none without its row. A table that
    cannot be read is one that is no regular file (a link, a pipe), is not
    text, has no header, names a column twice or lacks the two columns read
    here.
    """
    try:
        text = read_regular(run_dir / "orders.csv")
    except FileNotFoundError:
        return 0
    except Exception:
        return 1
    try:
        reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
        names = reader.fieldnames
        if names is None or len(set(names)) != len(names) or not {"status", "filled_qty"} <= set(names):
            return 1
        return sum(1 for row in reader if counts(row))
    except Exception:
        return 1


def unsettled_orders(ctx: RunContext, day: date, counts: Callable[[Mapping[str, Any]], bool] = may_have_filled) -> int:
    """The orders of the earlier live runs of ``day`` that may have changed the account (ADR-042).

    Or those that another ``counts`` picks out by their row.

    Read from the ``orders.csv`` each run left in its own directory under
    that date's, this run's own left out. A fill of today is not in the
    holdings until the next trading day, so the comparison cannot see what
    such an order did. A paper run's orders and a plan's count for nothing,
    and so does an order of the day before. What cannot be looked at counts
    as one order: the directory of the day, an entry in it, or a run's table.
    """
    day_dir = Path(ctx.settings.runs_dir) / day.isoformat()
    try:
        names = sorted(os.listdir(day_dir))
        own = None if ctx.artifacts.path is None else ctx.artifacts.path.resolve()
    except FileNotFoundError:
        return 0
    except OSError:
        return 1
    count = 0
    for name in names:
        run_dir = day_dir / name
        try:
            if not stat.S_ISDIR(os.stat(run_dir).st_mode) or run_dir.resolve() == own:
                continue
        except OSError:
            count += 1
            continue
        if sent_orders(run_dir):
            count += _orders_that(run_dir, counts)
    return count


def report(ctx: RunContext, account: Account | None, listings: Mapping[str, Listing] | None) -> tuple[str, ...]:
    """Compare and report: the table, the ``run.json`` entry and the log lines. Raises nothing.

    ``listings`` is what step 4's list said of each symbol, whose ISINs the
    holdings take. ``None`` for a kill-switch run, which has read no list
    and matches by trading symbol alone; for any other run it says that the
    list could not be read, and the comparison is one that could not be made.

    Returns the causes that hold back this run's buys and top-ups: none
    unless the run compares under ``RECONCILE=block_buys`` and found one. A
    comparison that could not be made is one, as a read that failed is.
    """
    if account is None:
        return ()
    s = ctx.settings
    try:
        if listings is None and not s.kill_switch:
            raise LookupError("no list to compare by")
        # a kill-switch run has no list to go by, so it follows nothing
        causes = _report(ctx, account, listings or {}, follows=FOLLOWS_MOVED_HOLDINGS and listings is not None)
    except Exception as exc:
        logger.error("RECONCILE: the comparison could not be made (%s); the run goes on", type(exc).__name__)
        causes = ["read_failed"]
        claims: dict[str, str] = {}
        with contextlib.suppress(Exception):  # what is known without the comparison is said without it (ADR-053)
            claims = _claims(ctx, ctx.portfolio.held)
            causes += _say_claims(claims)
        ctx.portfolio.unconfirmed = {symbol.upper() for symbol in ctx.portfolio.positions}
        ctx.artifacts.record(
            reconcile={
                "mode": s.reconcile,
                "status": "failed",
                "failed": [*account.failed, "comparison"],
                "holdings_claimed": len(claims),
                "buys_held_back": blocks(s),
                "causes": causes,
            }
        )
    if not causes or not blocks(s):
        return ()
    logger.warning(
        "RECONCILE: no buy and no top-up is sent this run (%s); it holds back no exit and no decrease. "
        "RECONCILE=warn lets a run through",
        ", ".join(causes),
    )
    return tuple(causes)


def _claims(ctx: RunContext, positions: Collection[str]) -> dict[str, str]:
    """The holdings no order is sent for because they may be the owner's, each with the reason (ADR-053)."""
    return {} if ctx.ownership is None else dict(ctx.ownership.claims(positions))


def _say_claims(claims: Mapping[str, str]) -> list[str]:
    """One WARNING for each such holding; the causes they are. They need no answer to the holdings read."""
    for symbol, reason in sorted(claims.items()):
        logger.warning(
            "RECONCILE %s: %s: it is not compared, and no order is sent for it",
            symbol,
            "the ledger has it and so has the record of outside holdings"
            if reason == "ownership_conflict"
            else "it cannot be told whether the record of outside holdings has it",
        )
    return [reason for reason in CLAIMS if reason in claims.values()]


def _claimed_rows(positions: Mapping[str, int], claims: Mapping[str, str]) -> tuple[Row, ...]:
    """The rows of those holdings alone, for a run whose holdings read gave no answer."""
    held = {symbol.upper(): qty for symbol, qty in positions.items()}
    return tuple(Row(symbol, held[symbol], None, "", "", CLAIMS[reason]) for symbol, reason in sorted(claims.items()))


def _difference(figure: float | None, ledger_cash: float) -> float | None:
    """The broker's figure less the ledger's cash; ``None`` where Kite gave no figure, never against nought."""
    return None if figure is None else round(figure - ledger_cash, 2)


def _staged(positions: Mapping[str, int], moves: Sequence[Move]) -> dict[str, int]:
    """The positions as the moves would leave them. The run's own are not touched."""
    staged = dict(positions)
    for move in moves:
        for symbol in move.was:
            del staged[symbol]
        staged[move.to] = move.quantity
    return staged


def _carry(ctx: RunContext, moves: Sequence[Move]) -> None:
    """Carry each moved holding under its new symbol from here on (point 6).

    Made once the comparison is made and written, and not before: a
    comparison that fails leaves every position as it was. From here the
    candles, the exits, the orders and the portfolio file the run writes
    all go by the new symbol. The symbols left are kept beside it, since a
    trade booked today under one of them is a trade of the same stock: the
    day's sale still holds back a buy and has paid the DP charge (ADR-048,
    ADR-040). The ledger's rows stay as they were booked.
    """
    if not moves:
        return
    pf = ctx.portfolio
    staged = _staged(pf.positions, moves)
    pf.positions.clear()
    pf.positions.update(staged)
    for move in moves:
        pf.followed[move.to] = tuple(move.gone)
        logger.warning(
            "RECONCILE %s: the instrument list no longer names it, and the broker has a holding with its ISIN: "
            "the run carries it as %s from here on (%d share(s)%s)",
            ", ".join(move.gone),
            move.to,
            move.quantity,
            f", with the {move.to} the portfolio already had" if move.to in move.was else "",
        )


def _report(ctx: RunContext, account: Account, listings: Mapping[str, Listing], *, follows: bool = False) -> list[str]:
    """The comparison and its report; the causes it found that hold back buys under ``block_buys``, in a fixed order."""
    pf = ctx.portfolio
    s = ctx.settings
    tolerance = s.reconcile_cash_tolerance
    warned = bool(account.failed)
    causes: list[str] = ["read_failed"] if account.failed else []
    entry: dict[str, Any] = {
        "mode": s.reconcile,
        "status": "failed" if account.failed else "compared",
        "failed": list(account.failed),
        "ledger_cash": pf.cash,
    }

    # cash: every figure Kite gave beside the ledger's, and the one this ADR reads as the broker's cash
    figures: dict[str, float | None] | None = None
    if account.funds is not None:
        f = account.funds
        figures = {"net": f.net, "cash": f.cash, "opening_balance": f.opening_balance, "live_balance": f.live_balance}
    broker_cash = None if figures is None else figures[CASH_FIGURE]
    difference = _difference(broker_cash, pf.cash)
    entry.update(
        broker_cash=broker_cash,
        cash_difference=difference,
        cash_tolerance=tolerance,
        funds=figures,
        funds_less_ledger=None if figures is None else {k: _difference(v, pf.cash) for k, v in figures.items()},
    )
    if figures is not None and difference is None:
        warned = True
        causes.append("no_cash_figure")  # the read was made and the cash still cannot be looked at
        logger.warning("RECONCILE cash: Kite gave no %s; the ledger's %.2f is not compared", CASH_FIGURE, pf.cash)
    elif difference is not None and abs(difference) > tolerance:
        warned = True
        if difference < 0:  # a shortfall: the ledger would spend cash the account does not have
            causes.append("cash_shortfall")
        logger.warning(
            "RECONCILE cash: the ledger has %.2f, the broker %.2f (%s): the broker has %.2f %s",
            pf.cash,
            broker_cash,
            CASH_FIGURE,
            abs(difference),
            "less" if difference < 0 else "more",
        )

    # holdings: one row for each of the ledger's, and counts for the rest
    counts: dict[str, int | None] = dict.fromkeys(
        ("holdings_compared", "holdings_with_t1", "holdings_differ", "holdings_traded_today", "broker_only")
        + ("holdings_claimed", "outside", "outside_gone")
    )
    # "today" is the date the run started on, taken once: a run that crosses midnight keeps its day's evidence
    day = (ctx.started or ctx.now()).date()
    booked = read_booked_today(ctx, day)
    not_compared: list[str] = []
    followed: dict[str, Any] = {}
    moves: list[Move] = []
    positions: Mapping[str, int] = pf.held  # the units of a liquid fund too, which are followed nowhere (ADR-056)
    result: Comparison | None = None
    # what the trim leaves alone (ADR-043): every holding, unless the rows say more of it
    unconfirmed = {symbol.upper() for symbol in pf.positions}
    # After the reads, both of them, and before the quantities are compared. A run whose funds could not be read has
    # the rows and follows nothing all the same: it is a run whose read failed
    if follows and account.holdings is not None and not account.failed:
        moves, unresolved = follow(pf.positions, ctx.broker.instruments("NSE"), listings, account.holdings)
        for symbol, reason in unresolved.items():
            logger.warning(
                "RECONCILE %s: the instrument list no longer names it, and it is not followed (%s): "
                "it is left as it is",
                symbol,
                reason,
            )
        followed = {
            "moved": [{"from": move.gone, "to": move.to, "quantity": move.quantity} for move in moves],
            "unresolved": [{"symbol": symbol, "reason": reason} for symbol, reason in unresolved.items()],
        }
        warned = warned or bool(moves or unresolved)
        # compared as the moves would leave them, and carried at the end
        positions = {**_staged(pf.positions, moves), **pf.units}
    claims = _claims(ctx, positions)  # asked with the symbols the orders will go out under
    if account.holdings is not None:
        recorded = [entry.isin for entry in ctx.outside.entries] if ctx.outside is not None else []
        result = compare(positions, account.holdings, listings, booked, recorded=recorded, claims=claims)
        unconfirmed = {row.symbol for row in result.rows if row.verdict not in ("match", "more")}
        # and one the instrument list no longer names, whatever its row says: not followed, or, with the funds
        # not read, never looked at. The names carried above are the list's own
        unconfirmed.update(row.symbol for row in result.rows if f"NSE:{row.symbol}" not in ctx.tokens)
        counts.update(
            holdings_compared=len(result.compared),
            holdings_with_t1=result.with_t1,
            holdings_differ=len(result.differing),
            holdings_traded_today=len(result.traded_today),
            broker_only=result.broker_only,
            outside=result.outside,
            outside_gone=result.outside_gone,
        )
        not_compared = [row.symbol for row in result.traded_today]
        for row in result.differing:
            warned = True
            if row.broker_qty is None:
                logger.warning("RECONCILE %s: the ledger has %s, the broker has no such holding", *_ledger(row))
            else:
                logger.warning(
                    "RECONCILE %s: the ledger has %s, the broker %d under %s (matched by %s)",
                    *_ledger(row),
                    row.broker_qty,
                    row.exchange or "no exchange",
                    row.matched_by,
                )
        if result.differing:
            causes.append("quantity_differs")
        if result.broker_only:
            warned = True
            causes.append("broker_only")
            logger.warning("RECONCILE: the broker has %d holding(s) the ledger does not have", result.broker_only)
        if result.outside:
            logger.info("RECONCILE: %d holding(s) of the account are on record as the owner's own", result.outside)
        if result.outside_gone is None:
            logger.info(
                "RECONCILE: it cannot be told whether every holding on record as the owner's own is still in the "
                "account: a row of the broker's has no ISIN"
            )
        elif result.outside_gone:
            logger.info(
                "RECONCILE: %d holding(s) on record as the owner's own are no longer in the account: "
                "stocks-on-the-move-outside offers to take them off it",
                result.outside_gone,
            )
    # whatever became of the holdings read: a holding in conflict by the record and the list alone is one all the same
    counts["holdings_claimed"] = len(claims)
    warned = warned or bool(claims)
    causes += _say_claims(claims)
    if followed.get("unresolved"):
        causes.append("unresolved")

    # the day: what an earlier run booked or sent today is not in the holdings until the next trading day
    if booked:
        warned = True
        causes.append("traded_today")
        logger.warning(
            "RECONCILE: %d name(s) have a trade booked today, which cannot be checked until the next trading day; "
            "holdings not compared: %s",
            len(booked),
            ", ".join(not_compared) or "none",
        )
    unsettled = unsettled_orders(ctx, day)
    if unsettled:
        warned = True
        causes.append("orders_today")
        logger.warning(
            "RECONCILE: %d order(s) of an earlier live run today may have filled, or left a table that cannot "
            "be read: orders.csv in that run's directory says which",
            unsettled,
        )

    entry.update(
        counts,
        **followed,
        traded_today=len(booked),
        orders_unsettled=unsettled,
        buys_held_back=bool(causes) and blocks(s),
        causes=causes,
    )
    # Written only now that every part of the comparison is made: the entry, then the table, then the moves.
    # A comparison that fails on the way leaves no table that names a move the run did not make
    ctx.artifacts.record(reconcile=entry)
    pf.unconfirmed = unconfirmed
    rows = result.rows if result is not None else _claimed_rows(positions, claims)
    if result is not None or rows:
        ctx.artifacts.write_table("reconcile", RECONCILE_COLUMNS, [row.as_row() for row in rows])
    _carry(ctx, moves)
    if not warned:
        logger.info(
            "RECONCILE: the ledger and the broker agree: %d holding(s), cash within Rs %.0f",
            counts["holdings_compared"],
            tolerance,
        )
    return causes


def _ledger(row: Row) -> tuple[str, str]:
    """A holding and the ledger's quantity of it, and of all that are counted with it where there are others."""
    if row.counted == row.ledger_qty:
        return row.symbol, str(row.ledger_qty)
    return row.symbol, f"{row.ledger_qty} ({row.counted} with the others of its ISIN)"
