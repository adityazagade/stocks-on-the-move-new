"""What the account holds, set against the ledger before the run decides (ADR-042).

A live run, and a plan of one, reads the account's holdings and funds at
step 3 and compares them with the portfolio file and the ledger's cash at
step 4, as soon as NSE's list is read. A kill-switch run ends before the
list is read, so it compares at step 3, by trading symbol alone. A paper
run does not compare: its ledger records trades that were never sent.

The comparison reports and changes nothing: ``reconcile.csv`` for the
ledger's holdings, an entry in ``run.json``, one WARNING per difference and
one INFO line when there is none. A read that fails is an ERROR and
``failed`` in ``run.json``. Nothing here stops a run, and never a kill
switch: every failure is caught, logged by its type and left behind.

What may be written of the broker's answers is what CLAUDE.md rule 9
allows and nothing else: the broker's quantity for a holding the ledger
has and the exchange Kite reports it under, the count of those holdings
with shares in the T+1 quantity, the count of holdings the ledger does not
have, and the equity segment's funds figures. A holding the ledger does not
have is counted, and never named, counted in shares or valued. An error is
logged by its type alone: its message may quote Kite's answer.

``compare`` is the pure part: positions, the broker's rows, the list's
ISINs and the sides booked today in, rows and counts out. The day's trades
are read for it afresh and kept nowhere: the run's own record of them
(ADR-048) is taken when a step first asks, as it was before there was a
comparison, so that looking changes no decision.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from stocks_on_the_move.broker import Funds, Holding
from stocks_on_the_move.context import RunContext
from stocks_on_the_move.ledger import read_booked_today
from stocks_on_the_move.settings import Settings
from stocks_on_the_move.universe import Listing, UniverseSource, base_symbol, series_of

logger = logging.getLogger(__name__)

RECONCILE_COLUMNS = ["symbol", "ledger_qty", "broker_qty", "exchange", "matched_by", "verdict"]

# The series NSE's two lists have. Only a holding in one of them takes its base symbol's ISIN from the list:
# ``base_symbol`` makes XYZ of XYZ-N1 too, and a bond is not the share.
LISTED_SERIES = frozenset({"EQ", "BE", "BZ"})

# The broker's cash is ``live_balance``: the ADR's reading until its last validation run says otherwise.
CASH_FIGURE = "live_balance"

# A cash difference larger than this is a WARNING. Reporting only: the setting that holds back buys on a
# shortfall, with this as its default, comes with the buy gate.
CASH_WARN_RS = 100.0

Verdict = Literal["match", "fewer", "more", "absent", "traded_today"]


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
    """The ledger's holdings, each with its verdict, and the three counts that are not in the rows."""

    rows: tuple[Row, ...]
    with_t1: int  # holdings compared whose rows at the broker had shares in the T+1 quantity
    broker_only: int  # rows of the broker's, with shares, that no holding of the ledger matched

    @property
    def traded_today(self) -> list[Row]:
        return [row for row in self.rows if row.verdict == "traded_today"]

    @property
    def compared(self) -> list[Row]:
        return [row for row in self.rows if row.verdict != "traded_today"]

    @property
    def differing(self) -> list[Row]:
        return [row for row in self.rows if row.verdict in ("fewer", "more", "absent")]


@dataclass(frozen=True)
class Account:
    """What the two reads of step 3 returned: ``None`` where a read failed, which ``failed`` names."""

    holdings: tuple[Holding, ...] | None
    funds: Funds | None
    failed: tuple[str, ...] = ()


def compares(settings: Settings) -> bool:
    """Whether this run compares: a live run and a plan of one, unless ``RECONCILE=off``.

    The settings say it, not the broker in the context: a plan runs over a
    paper broker whichever run it plans, and a plan made with
    ``ALLOW_KITE_EXECUTION=0`` plans a paper run.
    """
    return settings.reconcile != "off" and settings.allow_kite_execution


def isin_of(symbol: str, listings: Mapping[str, Listing]) -> str:
    """The ISIN NSE's list gives a holding: its base symbol's, and only for a holding in EQ, BE or BZ."""
    if series_of(symbol) not in LISTED_SERIES:
        return ""
    listing = listings.get(base_symbol(symbol))
    return listing.isin if listing is not None else ""


def compare(
    positions: Mapping[str, int],
    holdings: Sequence[Holding],
    listings: Mapping[str, Listing],
    booked: Mapping[str, Collection[str]] | None = None,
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
        if key in traded_keys:
            verdict = "traded_today"
        elif broker_qty is None:
            verdict = "absent"
        elif broker_qty == ledger_qty:
            verdict = "match"
        else:
            verdict = "fewer" if broker_qty < ledger_qty else "more"
        if verdict != "traded_today" and any(row.t1_quantity > 0 for row in theirs):
            with_t1 += len(symbols)
        exchange = "|".join(sorted({row.exchange for row in theirs if row.exchange}))
        rows.extend(
            Row(symbol, held[symbol], broker_qty, exchange, key[0] if theirs else "", verdict, ledger_qty)
            for symbol in symbols
        )

    # a row without a share is no holding; one with shares that nothing matched is one the ledger does not have
    broker_only = sum(1 for i, row in enumerate(holdings) if i not in taken and row.owned > 0)
    return Comparison(tuple(sorted(rows, key=lambda row: row.symbol)), with_t1, broker_only)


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
        holdings = tuple(ctx.broker.holdings())
    except Exception as exc:
        failed.append("holdings")
        logger.error("RECONCILE: the account's holdings could not be read (%s): not compared", type(exc).__name__)
    try:
        funds = ctx.broker.funds()
    except Exception as exc:
        failed.append("funds")
        logger.error("RECONCILE: the account's funds could not be read (%s): not compared", type(exc).__name__)
    return Account(holdings, funds, tuple(failed))


def report(ctx: RunContext, account: Account | None, source: UniverseSource | None) -> None:
    """Compare and report: the table, the ``run.json`` entry and the log lines. Changes nothing, raises nothing.

    ``source`` is where step 4's list came from, whose ISINs the holdings
    take; ``None`` for a kill-switch run, which has read no list and
    matches by trading symbol alone.
    """
    if account is None:
        return
    try:
        _report(ctx, account, source.listings() if source is not None else {})
    except Exception as exc:
        logger.error("RECONCILE: the comparison could not be made (%s); the run goes on", type(exc).__name__)
        ctx.artifacts.record(
            reconcile={"mode": ctx.settings.reconcile, "status": "failed", "failed": [*account.failed, "comparison"]}
        )


def _difference(figure: float | None, ledger_cash: float) -> float | None:
    """The broker's figure less the ledger's cash; ``None`` where Kite gave no figure, never against nought."""
    return None if figure is None else round(figure - ledger_cash, 2)


def _report(ctx: RunContext, account: Account, listings: Mapping[str, Listing]) -> None:
    pf = ctx.portfolio
    warned = bool(account.failed)
    entry: dict[str, Any] = {
        "mode": ctx.settings.reconcile,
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
        funds=figures,
        funds_less_ledger=None if figures is None else {k: _difference(v, pf.cash) for k, v in figures.items()},
    )
    if figures is not None and difference is None:
        warned = True
        logger.warning("RECONCILE cash: Kite gave no %s; the ledger's %.2f is not compared", CASH_FIGURE, pf.cash)
    elif difference is not None and abs(difference) > CASH_WARN_RS:
        warned = True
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
    )
    if account.holdings is not None:
        result = compare(pf.positions, account.holdings, listings, read_booked_today(ctx))
        ctx.artifacts.write_table("reconcile", RECONCILE_COLUMNS, [row.as_row() for row in result.rows])
        counts.update(
            holdings_compared=len(result.compared),
            holdings_with_t1=result.with_t1,
            holdings_differ=len(result.differing),
            holdings_traded_today=len(result.traded_today),
            broker_only=result.broker_only,
        )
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
        if result.traded_today:
            warned = True
            logger.warning(
                "RECONCILE: %d holding(s) with a trade booked today cannot be checked until the next trading day: %s",
                len(result.traded_today),
                ", ".join(row.symbol for row in result.traded_today),
            )
        if result.broker_only:
            warned = True
            logger.warning("RECONCILE: the broker has %d holding(s) the ledger does not have", result.broker_only)
    # this commit reports and holds nothing back; the buy gate brings the causes
    entry.update(counts, buys_held_back=False, causes=[])
    ctx.artifacts.record(reconcile=entry)
    if not warned:
        logger.info(
            "RECONCILE: the ledger and the broker agree: %d holding(s), cash within Rs %.0f",
            counts["holdings_compared"],
            CASH_WARN_RS,
        )


def _ledger(row: Row) -> tuple[str, str]:
    """A holding and the ledger's quantity of it, and of all that are counted with it where there are others."""
    if row.counted == row.ledger_qty:
        return row.symbol, str(row.ledger_qty)
    return row.symbol, f"{row.ledger_qty} ({row.counted} with the others of its ISIN)"
