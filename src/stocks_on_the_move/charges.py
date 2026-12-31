"""What the broker charges on a trade (ADR-040).

``SCHEDULE`` is Zerodha's schedule for an NSE delivery trade, with the day it
was read and the page it was read from. ``charges`` turns a trade's value
into rupees. A rate that changes is changed here, with ``read_on`` and the
table in ``tests/test_charges.py``, in a commit that names ADR-040.

The schedule knows a delivery trade only: a buy that is kept, and a sale of
shares held from an earlier day. A stock bought and sold on one day is
charged intraday brokerage by the broker and is not modelled here.

A liquid fund's unit is charged as a share without STT (ADR-056): the
functions below take the symbol where it may be a fund's, and one that names
none is charged as a share.

``buy_cost`` and ``sell_proceeds`` are what a trade does to cash under the
run's ``CHARGE_MODEL``. The ledger books them, and every step that asks what
a trade would cost asks them, so a plan and its booking cannot differ. Under
``flat`` they are the expressions the code had before ADR-040, term for
term: a rewritten sum can move a row by a paisa.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from typing import TYPE_CHECKING

from stocks_on_the_move.funds import fund_of

if TYPE_CHECKING:
    from stocks_on_the_move.settings import Settings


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


# Zerodha's page on a liquid ETF: "all other charges except STT will be charged" as for a share (ADR-056)
FUND_SCHEDULE = replace(
    SCHEDULE,
    read_on=date(2026, 12, 31),
    source=(
        "https://support.zerodha.com/category/account-opening/resident-individual/ri-charges/articles/"
        "what-are-the-charges-for-trading-in-liquidbees"
    ),
    stt=0.0,
)


def schedule_of(symbol: str = "") -> ChargeSchedule:
    """The schedule a trade in ``symbol`` is charged by: a liquid fund's own, and a share's for anything else."""
    return SCHEDULE if fund_of(symbol) is None else FUND_SCHEDULE


def charges(side: str, value: float, *, dp_due: bool = False, symbol: str = "") -> float:
    """Rupees the broker charges on a delivery trade of ``value`` in ``symbol``, a share where none is named."""
    return schedule_of(symbol).charges(side, value, dp_due=dp_due)


# ── under the run's CHARGE_MODEL ─────────────────────────────────────────
def rate(settings: Settings, side: str, *, symbol: str = "") -> float:
    """The part of a trade's charges that grows with its value, as a fraction: ``FEES_PCT`` under ``flat``."""
    return settings.fees_pct if settings.charge_model == "flat" else schedule_of(symbol).rate(side)


def dp_charge(settings: Settings, *, symbol: str = "") -> float:
    """Rupees a day's first sale of a stock costs on top of its rate: nothing under ``flat``."""
    return 0.0 if settings.charge_model == "flat" else schedule_of(symbol).dp_charge


def buy_cost(settings: Settings, price: float, qty: int, slippage: float, *, symbol: str = "") -> float:
    """What a buy takes out of cash: its value, ``slippage`` as a fraction of it, and its charges."""
    if settings.charge_model == "flat":
        return qty * price * (1.0 + settings.fees_pct + slippage)
    value = qty * price
    return value * (1.0 + slippage) + charges("BUY", value, symbol=symbol)


def sell_proceeds(
    settings: Settings, price: float, qty: int, slippage: float, *, dp_due: bool, symbol: str = ""
) -> float:
    """What a sale brings into cash; ``dp_due`` when it is the stock's first sale of the day."""
    if settings.charge_model == "flat":
        return qty * price * (1.0 - settings.fees_pct - slippage)
    value = qty * price
    return value * (1.0 - slippage) - charges("SELL", value, dp_due=dp_due, symbol=symbol)


def label(settings: Settings) -> str:
    """How a result names what it was charged: ``flat``, or ``schedule`` and the day the rates were read."""
    return "flat" if settings.charge_model == "flat" else f"schedule {SCHEDULE.read_on.isoformat()}"


def described(settings: Settings) -> dict[str, object]:
    """The charge model and, under ``schedule``, its rates, for a run's or a replay's record."""
    if settings.charge_model == "flat":
        return {"model": "flat", "fees_pct": settings.fees_pct}
    return {
        "model": "schedule",
        "read_on": SCHEDULE.read_on.isoformat(),
        "source": SCHEDULE.source,
        "buy_rate": SCHEDULE.rate("BUY"),
        "sell_rate": SCHEDULE.rate("SELL"),
        "dp_charge": SCHEDULE.dp_charge,
    }
