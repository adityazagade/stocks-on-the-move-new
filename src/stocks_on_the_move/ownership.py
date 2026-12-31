"""Whose a stock is, asked before an order goes out (ADR-053).

The account holds the strategy's shares and may hold the owner's.
``Ownership`` is what one run knows of it: the record of what is not the
strategy's, the broker's holdings, and NSE's list for the ISINs. It answers
one question for the executor, ``refusal``:

- a stock the ledger does not have is not bought where the account or the
  record has it, ``outside_portfolio``, nor where it cannot be told from
  something there, ``no_isin``;
- a holding of the ledger is neither sold nor increased where the record
  has it, ``ownership_conflict``, nor where it cannot be told whether it
  has, ``ownership_unresolved``. Without an entry in the record this is
  never asked.

Two ISINs tell two securities apart, except two of one NSE share, which is a
share whose ISIN has changed. A trading symbol says which share a row of
the broker's is only under NSE, and only for a share in EQ, BE or BZ:
``XYZ-N1`` is a bond.

NSE's list of shares has no liquid fund. The table of ``funds.py`` gives the
ISIN of each (ADR-056), so that a unit is asked for as a share is.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from stocks_on_the_move.broker import Holding, Side
from stocks_on_the_move.context import RunContext
from stocks_on_the_move.funds import FUNDS
from stocks_on_the_move.outside import OutsideRecord, applies
from stocks_on_the_move.reconcile import LISTED_SERIES, Account, read_holdings, read_listings
from stocks_on_the_move.universe import Listing, NseArchives, base_symbol, series_of

logger = logging.getLogger(__name__)

HoldingRefusal = Literal["ownership_conflict", "ownership_unresolved"]
Refusal = Literal["outside_portfolio", "no_isin"] | HoldingRefusal


def share_symbol(symbol: str) -> str:
    """The NSE symbol of a share without its series; empty for what is no share in EQ, BE or BZ."""
    return base_symbol(symbol) if series_of(symbol) in LISTED_SERIES else ""


def nse_symbol_of(row: Holding, listings: Mapping[str, Listing]) -> str:
    """The NSE symbol an entry made from this row has: the share's own, or the one NSE's list has under its ISIN.

    Empty for what is no share in EQ, BE or BZ: a bond ``XYZ-N1`` on record
    must not be taken for the strategy's ``XYZ``.
    """
    if row.exchange == "NSE":
        return share_symbol(row.tradingsymbol)
    named = [symbol for symbol, listing in listings.items() if row.isin and listing.isin == row.isin]
    return named[0] if len(named) == 1 else ""


@dataclass(frozen=True)
class Ownership:
    """What this run knows of whose a stock is. ``rows`` is ``None`` where the holdings were not read.

    Nothing of it is shown by ``repr``: the rows and the record are the
    account's.
    """

    record: OutsideRecord | None = field(repr=False)
    rows: tuple[Holding, ...] | None = field(repr=False)
    listings: Mapping[str, Listing] = field(repr=False)

    def refusal(self, symbol: str, side: Side, positions: Collection[str]) -> Refusal | None:
        """Why an order for ``symbol`` is not sent; ``None`` when nothing here speaks against it.

        ``positions`` is the ledger's holdings as they are when the order would go.
        """
        if side == "SELL" or symbol in positions:
            return self.of_holding(symbol)
        return self.of_new(symbol)

    def claims(self, positions: Collection[str]) -> dict[str, HoldingRefusal]:
        """The holdings no order is sent for, each with the reason."""
        found = {symbol.upper(): self.of_holding(symbol) for symbol in positions}
        return {symbol: reason for symbol, reason in found.items() if reason is not None}

    def same_as(self, isins: Iterable[str], names: Iterable[str]) -> tuple[set[str], set[str]]:
        """Every ISIN and every NSE symbol of the security these are of, by what the list and the broker's rows say.

        Each entry of the list and each row under NSE ties an ISIN to a
        symbol, without its series, and whatever is tied to one of these is
        of the same security, however many ties away. A bond's row has a
        symbol of its own and ties nothing to its company's share.
        """
        ties = [(listing.isin, symbol) for symbol, listing in self.listings.items()]
        ties += [(fund.isin, fund.symbol) for fund in FUNDS.values()]
        ties += [(row.isin, share_symbol(row.tradingsymbol)) for row in self.rows or () if row.exchange == "NSE"]
        known, called = {isin for isin in isins if isin}, {name for name in names if name}
        while True:
            tied = [(isin, name) for isin, name in ties if isin in known or name in called]
            more = {isin for isin, _ in tied if isin} - known, {name for _, name in tied if name} - called
            if not any(more):
                return known, called
            known, called = known | more[0], called | more[1]

    def known_as(self, symbol: str) -> tuple[set[str], set[str]]:
        """The ISINs and the NSE symbols of the security that a symbol of the strategy's stands for."""
        symbol = symbol.upper()
        rows = [row.isin for row in self.rows or () if row.exchange == "NSE" and row.tradingsymbol == symbol]
        return self.same_as(rows, [share_symbol(symbol)])

    def of_holding(self, symbol: str) -> HoldingRefusal | None:
        """Why a holding of the ledger is left as it is: it is on record, or it is not known not to be.

        Two holdings that are one security get one answer, since each is
        known by the ISINs and the symbols of both.
        """
        entries = self.record.entries if self.record is not None else ()
        if not entries:
            return None
        isins, names = self.known_as(symbol)
        if any(entry.isin in isins or entry.nse_symbol in names for entry in entries):
            return "ownership_conflict"
        return None if len(isins) == 1 else "ownership_unresolved"

    def of_new(self, symbol: str) -> Refusal | None:
        """Why a stock the ledger does not have is not bought."""
        isins, names = self.known_as(symbol)
        told_apart = True
        for entry in self.record.entries if self.record is not None else ():
            if entry.isin in isins or entry.nse_symbol in names:
                return "outside_portfolio"
            told_apart = told_apart and bool(isins)  # a symbol on record may have changed since: it tells nothing apart
        for row in self.rows or ():
            same = _same(row, symbol, isins, names)
            if same:
                return "outside_portfolio"
            told_apart = told_apart and same is False
        if self.record is not None and self.rows is None:
            return "ownership_unresolved"
        return None if told_apart else "no_isin"


def _same(row: Holding, symbol: str, isins: Collection[str], names: Collection[str]) -> bool | None:
    """Whether a row is the security ``symbol``, known by these ISINs and NSE symbols; ``None`` where nothing says."""
    known = bool(row.isin and isins)
    if known and row.isin in isins:
        return True
    if row.exchange != "NSE" or not row.tradingsymbol:
        return False if known else None
    if known and "" in (share_symbol(row.tradingsymbol), share_symbol(symbol)):
        return False  # two ISINs, and one of the two is no share: a bond beside its company's share
    return base_symbol(row.tradingsymbol) in {*names, base_symbol(symbol)}


def ownership_of(ctx: RunContext, account: Account | None, listings: Mapping[str, Listing] | None) -> Ownership | None:
    """What this run goes by, once the account and NSE's list are read; ``None`` for a paper run and a replay.

    ``account`` is what the comparison's reads gave. Where the run does not
    compare, ``RECONCILE=off``, and there is a record, the holdings are read
    here, once. ``listings`` is what step 4's list said, the same the
    comparison goes by. It is ``None`` where the list could not be read, and
    for a kill switch, which reads the list here and only when the broker's
    rows leave a holding without an ISIN and the record has an entry. Raises
    nothing: what could not be read is not known.
    """
    s = ctx.settings
    if not applies(s):
        return None
    record = ctx.outside
    rows = account.holdings if account is not None else None
    if account is None and record is not None:
        try:
            rows = read_holdings(ctx.broker)
        except Exception as exc:
            logger.error("The account's holdings could not be read (%s)", type(exc).__name__)
    if record is not None and rows is None:
        logger.warning("There is a record of outside holdings, and the account's were not read: nothing new is bought")
    own = Ownership(record, rows, listings or {})
    unknown = any(not own.known_as(symbol)[0] for symbol in ctx.portfolio.positions)
    if s.kill_switch and record is not None and record.entries and unknown:
        own = Ownership(record, rows, read_listings(ctx.universe or NseArchives(s), fetch=True) or {})
    return own
