"""The liquid funds idle cash may be held in (ADR-056).

A unit of one of these is cash that earns, and no position: it counts in the
account's equity and no rule for stocks sees it. A symbol of ``FUNDS`` is a
unit wherever it is met, whatever ``PARK_CASH_IN`` says.

All four are growth ETFs of overnight money: they pay no dividend, gather
their income in the price, and have no STT on a trade. A fund is added or
changed here with ``read_on``, in a commit that names ADR-056, and none is
ever taken out: a portfolio may still hold it. The instrument token is Kite's
of the day, as every other's.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date

NSE_ETFS = "https://nsearchives.nseindia.com/content/equities/eq_etfseclist.csv"


@dataclass(frozen=True)
class LiquidFund:
    """One fund: what names it at NSE and at the broker, and how its orders are priced and counted.

    ``tick`` is in rupees and ``lot`` in units. Kite's own list of
    instruments gave both, on the day NSE's list of ETFs gave the rest.
    """

    symbol: str
    isin: str
    name: str
    tick: float = 0.01
    lot: int = 1
    read_on: date = date(2026, 12, 31)
    source: str = NSE_ETFS


FUNDS: Mapping[str, LiquidFund] = {
    fund.symbol: fund
    for fund in (
        LiquidFund("LIQUIDCASE", "INF0R8F01034", "Zerodha Nifty 1D Rate Liquid ETF"),
        LiquidFund("LIQUID1", "INF174KA1LV5", "Kotak Nifty 1D Rate Liquid ETF"),
        LiquidFund("LIQUIDADD", "INF740KA1UM0", "DSP BSE Liquid Rate ETF"),
        LiquidFund("LIQUIDPLUS", "INF769K01MY5", "Mirae Asset Nifty 1D Rate Liquid ETF"),
    )
}


def fund_of(symbol: str) -> LiquidFund | None:
    """The fund a symbol is of, and ``None`` for a stock's."""
    return FUNDS.get(symbol.strip().upper())
