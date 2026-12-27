"""What the broker charges on a trade (ADR-040).

``SCHEDULE`` is Zerodha's schedule for an NSE delivery trade, with the day it
was read and the page it was read from. ``charges`` turns a trade's value
into rupees. A rate that changes is changed here, with ``read_on`` and the
table in ``tests/test_charges.py``, in a commit that names ADR-040.

The schedule knows a delivery trade only: a buy that is kept, and a sale of
shares held from an earlier day. A stock bought and sold on one day is
charged intraday brokerage by the broker and is not modelled here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class ChargeSchedule:
    """A broker's charges on a delivery trade: fractions of the trade's value, and the DP charge in rupees.

    ``gst`` is levied on the brokerage, the exchange's charge and SEBI's fee,
    not on the taxes. ``dp_charge`` is what a day's sales of one stock cost
    together, GST included, however many shares and however many orders.
    """

    read_on: date
    source: str
    brokerage: float
    stt: float
    exchange: float
    sebi: float
    stamp_buy: float
    gst: float
    dp_charge: float

    def rate(self, side: str) -> float:
        """The charges that grow with a trade's value, as a fraction of it; stamp duty is the buyer's alone."""
        if side not in ("BUY", "SELL"):
            raise ValueError("side must be BUY or SELL")
        taxed = self.brokerage + self.exchange + self.sebi
        rate = self.stt + taxed + self.gst * taxed
        return rate + self.stamp_buy if side == "BUY" else rate

    def charges(self, side: str, value: float, *, dp_due: bool = False) -> float:
        """Rupees charged on a trade of ``value``; ``dp_due`` adds the DP charge to a sale, and never to a buy."""
        fixed = self.dp_charge if dp_due and side == "SELL" else 0.0
        return value * self.rate(side) + fixed


SCHEDULE = ChargeSchedule(
    read_on=date(2026, 12, 25),
    source="https://zerodha.com/charges",
    brokerage=0.0,
    stt=0.001,  # 0.1% on buy and sell
    exchange=0.0000307,  # NSE: 0.00307%
    sebi=0.000001,  # Rs 10 a crore
    stamp_buy=0.00015,  # 0.015% on the buy side
    gst=0.18,
    dp_charge=15.34,  # Rs 3.50 to CDSL and Rs 9.50 to Zerodha, plus 18% GST
)


def charges(side: str, value: float, *, dp_due: bool = False) -> float:
    """Rupees the broker charges on a delivery trade of ``value``, by ``SCHEDULE``."""
    return SCHEDULE.charges(side, value, dp_due=dp_due)
