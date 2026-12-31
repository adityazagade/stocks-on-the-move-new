"""Idle cash in a liquid fund: when units are sold, and for what (ADR-056).

Units are cash that earns. The portfolio carries them beside the positions,
and this module is the one that trades them. ``start`` decides once, before
the run trades, whether an order in a fund may go out at all: a live run and
a plan of one need the broker's word that the units are the ledger's and
free, and no order of the day may be unsettled. From then on:

- ``spendable`` is what a step may count on for a purchase: the cash, and
  what the units would bring after their charges;
- ``buy`` makes a purchase of a stock, and sells the fewest units that cover
  what the cash is short of once every other test has let the purchase
  through. After the run's first sale of units a purchase waits until the
  broker's funds show its money. Where they do not, the run buys no more;
- ``raise_cash`` sells units for a withdrawal, before any stock is sold, and
  ``sell_all`` all there are, for ``PARK_CASH_IN=sell`` and the kill switch;
- ``park_cash`` buys units with what the run leaves, last of all.

Every order in a fund is a LIMIT order at the top of the opposite side of
the book, and never goes by the last price. Nothing here writes a figure of
the account's to the log: only the ledger's own, and verdicts.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import Any

from stocks_on_the_move.broker import TERMINAL_STATUSES, Side
from stocks_on_the_move.charges import rate
from stocks_on_the_move.context import Fill, RunContext, TradeIntent, strategy_params
from stocks_on_the_move.execution import (
    PARK,
    UNPARK,
    gross_cost_for_buy,
    net_proceeds_for_sell,
    ownership_refusal,
    quantity_to_raise,
    sendable,
    trade,
    worth,
)
from stocks_on_the_move.funds import FUNDS, LiquidFund, fund_of
from stocks_on_the_move.ledger import sides_today
from stocks_on_the_move.reconcile import CASH_FIGURE, Account, open_in_a_fund, unsettled_orders
from stocks_on_the_move.reporting import PARKING_COLUMNS

logger = logging.getLogger(__name__)

# The widest book a purchase of units, or a sale that pays for a stock, goes out in: the ask less the bid over
# their mean. A withdrawal, ``sell`` and the kill switch sell at any bid
MAX_SPREAD = Fraction(5, 10_000)

CENT = 1e-6  # what two sums of rupees may differ by and still be one, as everywhere cash is compared


@dataclass
class Parking:
    """What a run knows of the funds, and what it did with them. Only where units or the setting are in play."""

    doubts: Mapping[str, str]  # fund -> why no order in it goes out this run, found at the start (point 5)
    sellable: dict[str, int]  # fund -> the settled units found at the start, less what this run has sold
    sent: bool = False  # a sale of units went out this run: from here on a purchase waits for the credit
    not_credited: bool = False  # and one waited in vain: the run buys nothing more
    credit: float = math.inf  # what the last look at the funds covered
    before: dict[str, int] = field(default_factory=dict)  # the units the run started with
    rows: list[dict[str, Any]] = field(default_factory=list)  # parking.csv


# ── whether an order in a fund may go out (point 5) ──────────────────────
def start(ctx: RunContext, account: Account | None) -> Parking | None:
    """The run's ``Parking``, once the account is read and compared; ``None`` with no units and the setting off."""
    s, pf = ctx.settings, ctx.portfolio
    asked = fund_of(s.park_cash_in)
    funds = [FUNDS[symbol] for symbol in sorted({*pf.units, *([asked.symbol] if asked else [])})]
    if not funds and s.park_cash_in == "none":
        return None
    if not s.allow_kite_execution:  # a paper run, or a plan of one: its units are its own and settled
        return Parking({}, dict(pf.units), before=dict(pf.units))
    earlier = unsettled_orders(ctx, (ctx.started or ctx.now()).date())
    doubts: dict[str, str] = {}
    sellable: dict[str, int] = {}
    for fund in funds:
        reason = _doubt(ctx, fund, account, earlier)
        if reason is None:
            assert account is not None and account.holdings is not None  # what _doubt asked first
            sellable[fund.symbol] = sum(row.quantity for row in account.holdings if row.isin == fund.isin)
            continue
        doubts[fund.symbol] = reason
        logger.warning(
            "PARKING %s: no order in it goes out this run (%s): %s",
            fund.symbol,
            reason,
            "its units stay and count in the equity" if fund.symbol in pf.units else "idle cash stays cash",
        )
    return Parking(doubts, sellable, before=dict(pf.units))


def _doubt(ctx: RunContext, fund: LiquidFund, account: Account | None, earlier: int) -> str | None:
    """Why a run that could send an order sends none in this fund; ``None`` where nothing speaks against it."""
    units = ctx.portfolio.units.get(fund.symbol, 0)
    if account is None:  # RECONCILE=off
        return "not_compared"
    if account.holdings is None:
        return "holdings_not_read"
    if (claim := ownership_refusal(ctx, fund.symbol, "SELL" if units else "BUY")) is not None:
        return claim
    rows = [row for row in account.holdings if row.isin == fund.isin]
    if any(row.tradingsymbol != fund.symbol for row in rows):
        return "other_symbol"
    if any(row.tradingsymbol == fund.symbol and row.isin != fund.isin for row in account.holdings):
        return "other_isin"
    if f"NSE:{fund.symbol}" not in ctx.tokens:
        return "not_listed"
    if sum(row.owned for row in rows) != units:
        return "units_differ"
    if any(row.collateral_quantity != 0 for row in rows):  # None: Kite did not say
        return "pledged"
    return "orders_today" if earlier else None


def unsettled(ctx: RunContext, *, in_a_fund: bool = False) -> bool:
    """Whether an order of this run has no verdict: a status that is not final, or no filled quantity it can have."""
    final = TERMINAL_STATUSES | {"REFUSED", "PLANNED"}
    return any(
        row["status"] not in final or row["filled_qty"] is None or not 0 <= row["filled_qty"] <= row["requested_qty"]
        for row in ctx.portfolio.orders
        if not in_a_fund or fund_of(row["symbol"]) is not None
    )


def order_open(ctx: RunContext) -> bool:
    """Whether an order in a fund has no verdict, one of this run's or of an earlier live run of the day (point 7).

    An earlier run's counts whatever this one is set to and holds: its
    settings and the snapshot may have changed since.
    """
    if not ctx.settings.allow_kite_execution:
        return False
    day = (ctx.started or ctx.now()).date()
    return unsettled(ctx, in_a_fund=True) or unsettled_orders(ctx, day, open_in_a_fund) > 0


def _against(ctx: RunContext, parking: Parking, fund: LiquidFund, side: Side) -> str | None:
    """Why no order in the fund goes out now: the start's doubt, an order without a verdict, or the other side."""
    if fund.symbol in parking.doubts:
        return parking.doubts[fund.symbol]
    if unsettled(ctx):
        return "order_unsettled"
    # one direction a day, across its runs and the funds (point 9): the money of one fund's sale is confirmed for a
    # purchase of the other no more than for one of its own
    booked = {done for symbol in FUNDS for done in sides_today(ctx, symbol)}
    if side == "SELL" and "BUY" in booked:
        return "bought_today"
    return "sold_today" if side == "BUY" and "SELL" in booked else None


# ── the price (point 10) ─────────────────────────────────────────────────
def price_of(ctx: RunContext, fund: LiquidFund, side: Side, *, any_bid: bool = False) -> float | str:
    """What an order in the fund goes out at, read now, or why there is no price.

    The best ask for a purchase and the best bid for a sale, from a book
    that has both, in their order, and no further apart than ``MAX_SPREAD``.
    ``any_bid`` asks for no more than a bid. The last price is never one. A
    price off the fund's grid goes down for a sale and up for a purchase, and
    what it becomes is asked the same.
    """
    key = f"NSE:{fund.symbol}"
    try:
        quote = ctx.broker.quote([key]).get(key)
    except Exception as exc:  # units are never worth ending a run for
        logger.warning("PARKING %s: its quote could not be read (%s)", fund.symbol, type(exc).__name__)
        return "no_price"
    if quote is None:
        return "no_price"
    bid, ask = quote.best_bid, quote.best_ask
    needed = [bid] if any_bid else [bid, ask]
    if any(price is None for price in needed):
        return "empty_book"
    if any(not math.isfinite(price) or price <= 0 for price in needed if price is not None):
        return "no_price"
    assert bid is not None
    tick = _exact(fund.tick)
    low = math.floor(_exact(bid) / tick) * tick
    if low <= 0:
        return "no_price"
    if any_bid:
        return float(low)
    assert ask is not None
    if bid > ask:
        return "crossed_book"
    high = math.ceil(_exact(ask) / tick) * tick
    if (high - low) * 2 > MAX_SPREAD * (high + low):
        return "spread"
    return float(low if side == "SELL" else high)


def _exact(figure: float) -> Fraction:
    """A finite figure as the decimal number it is written as."""
    return Fraction(repr(float(figure)))


# ── selling units ────────────────────────────────────────────────────────
def spendable(ctx: RunContext) -> float:
    """What a purchase may count on: the cash, and what the units this run may sell would bring after their charges."""
    parking = ctx.parking
    cash = ctx.portfolio.cash
    if parking is None:
        return cash
    for fund, units in _to_sell(ctx, parking):
        if isinstance(price := price_of(ctx, fund, "SELL"), str):
            continue
        cash += max(0.0, _proceeds(ctx, fund, price, units))
    return cash


def _to_sell(ctx: RunContext, parking: Parking) -> Iterator[tuple[LiquidFund, int]]:
    """The funds a sale may go out in, each with the whole lots of it that may be sold.

    One at a time, and each is asked about when its turn comes: what became
    of the order in the one before may have left a doubt.
    """
    for fund in [FUNDS[symbol] for symbol in parking.sellable]:
        units = parking.sellable[fund.symbol] // fund.lot * fund.lot
        if units > 0 and _against(ctx, parking, fund, "SELL") is None:
            yield fund, units


def _dp_due(ctx: RunContext, fund: LiquidFund) -> bool:
    return "SELL" not in sides_today(ctx, fund.symbol)


def _proceeds(ctx: RunContext, fund: LiquidFund, price: float, units: int) -> float:
    return net_proceeds_for_sell(ctx.settings, price, units, dp_due=_dp_due(ctx, fund), symbol=fund.symbol)


def _sell(ctx: RunContext, parking: Parking, fund: LiquidFund, units: int, price: float, purpose: str) -> None:
    """One sale of units at ``price``, booked and written down. What may be sold shrinks by what filled."""
    fill = trade(ctx, TradeIntent(fund.symbol, "SELL", units, UNPARK + purpose, price), checked=(price, "LIMIT"))
    filled = 0 if fill is None else fill.filled
    parking.sellable[fund.symbol] -= filled
    if filled or unsettled(ctx, in_a_fund=True):
        parking.sent = True
    _write(ctx, parking, fund.symbol, "SELL", purpose, units, price, _verdict(ctx, "SELL", units, fill))


def covered(short: float) -> bool:
    """Whether what is short is no more than two sums of rupees may differ by."""
    return short <= CENT


def raise_cash(ctx: RunContext, need: float, purpose: str, *, any_bid: bool = False) -> None:
    """Sell the fewest whole units that bring in ``need`` after their charges, or all that may be sold if none do."""
    parking = ctx.parking
    if parking is None:
        return
    for fund, units in _to_sell(ctx, parking):
        if covered(need):
            return
        price = price_of(ctx, fund, "SELL", any_bid=any_bid)
        if isinstance(price, str):
            _write(ctx, parking, fund.symbol, "SELL", purpose, 0, None, f"SKIP:{price}")
            continue
        # a hair less than what is needed covers it, and never costs a unit more
        n = quantity_to_raise(ctx.settings, price, units, need - CENT, dp_due=_dp_due(ctx, fund), symbol=fund.symbol)
        n = min(units, -(-n // fund.lot) * fund.lot)
        if n <= 0:  # what there is would bring in nothing after its charges
            continue
        before = ctx.portfolio.cash
        _sell(ctx, parking, fund, n, price, purpose)
        need -= ctx.portfolio.cash - before


def sell_all(ctx: RunContext, purpose: str) -> None:
    """Sell every unit that may be sold, at any bid, and say what is left."""
    parking = ctx.parking
    if parking is None:
        return
    for fund, units in _to_sell(ctx, parking):
        price = price_of(ctx, fund, "SELL", any_bid=True)
        if isinstance(price, str):
            _write(ctx, parking, fund.symbol, "SELL", purpose, 0, None, f"SKIP:{price}")
        else:
            _sell(ctx, parking, fund, units, price, purpose)
    left = ", ".join(f"{symbol} x{units}" for symbol, units in sorted(ctx.portfolio.units.items()))
    if left:
        logger.warning("PARKING: units still held after the sale of all (%s): %s", purpose, left)


# ── buying a stock with them (point 6) ───────────────────────────────────
def buy(ctx: RunContext, intent: TradeIntent, *, target: int | None = None) -> tuple[TradeIntent, Fill | None]:
    """Buy a stock, with units sold for what the cash is short of. The intent as it went out, and its fill.

    Without units or the setting it is ``trade`` and nothing else. Otherwise
    the purchase is priced and passes every test of the executor's first, and
    only then are units sold. A new position names the ``target`` it was
    sized for and is cut to the cash there turns out to be, if that is still
    enough of it (ADR-026). An increase names none and goes whole or not at
    all.
    """
    parking, pf = ctx.parking, ctx.portfolio
    if parking is None:
        return intent, trade(ctx, intent)
    if parking.not_credited:
        return _refuse(ctx, intent, "not_credited")
    checked = sendable(ctx, intent, budget=lambda: spendable(ctx))
    if isinstance(checked, str):
        return _refuse(ctx, intent, checked)
    short = _cost(ctx, intent, checked[0]) - pf.cash
    if not covered(short):
        raise_cash(ctx, short, intent.symbol)
    elif not parking.sent:
        return intent, trade(ctx, intent, checked=checked)

    # Units were sold in this run: only confirmed money counts. The purchase is cut to the ledger's cash, waits for
    # the broker to show that much, and is priced and tested once more, for never more than what was shown
    intent, refusal = _cut(ctx, intent, checked[0], pf.cash, target)
    if refusal is not None:
        return _refuse(ctx, intent, refusal)
    if parking.sent and not ctx.paper and not _credited(ctx, parking, _cost(ctx, intent, checked[0])):
        parking.not_credited = True
        logger.warning(
            "PARKING: the account's funds do not show the money of a sale of units for %s x%d: the run buys nothing "
            "more, stock or units",
            intent.symbol,
            intent.quantity,
        )
        return _refuse(ctx, intent, "not_credited")
    checked = sendable(ctx, intent, budget=lambda: math.inf)
    if isinstance(checked, str):
        return _refuse(ctx, intent, checked)
    intent, refusal = _cut(ctx, intent, checked[0], min(pf.cash, parking.credit), target)
    if refusal is not None:
        return _refuse(ctx, intent, refusal)
    return intent, trade(ctx, intent, checked=checked)


def _refuse(ctx: RunContext, intent: TradeIntent, reason: str) -> tuple[TradeIntent, None]:
    """What the executor leaves of an intent it does not send, for one that did not reach it."""
    ctx.portfolio.refusals[intent] = reason
    ctx.portfolio.intents.append((intent, None))
    return intent, None


def _cost(ctx: RunContext, intent: TradeIntent, price: float) -> float:
    return gross_cost_for_buy(ctx.settings, price, intent.quantity)


def _cut(
    ctx: RunContext, intent: TradeIntent, price: float, money: float, target: int | None
) -> tuple[TradeIntent, str | None]:
    """The purchase as ``money`` pays for it at ``price``, or why it is not made."""
    if _cost(ctx, intent, price) <= money + CENT:
        return intent, None
    params = strategy_params(ctx)
    if target is None:
        return intent, "no_cash"
    affordable = math.floor(money / (price * (1.0 + rate(ctx.settings, "BUY") + ctx.settings.slippage_pct)))
    if affordable < params.min_shares:
        return intent, "no_cash"
    if affordable < params.min_position_fraction * target:
        return intent, "below_min_fraction"
    return replace(intent, quantity=affordable), None


def _credited(ctx: RunContext, parking: Parking, cost: float) -> bool:
    """Whether the account's funds come to show ``cost``, looked at for as long as a fill is waited for.

    A look that fails or gives no figure covers nothing. The figure is a
    ceiling on this purchase and never adds to the ledger's cash.
    """
    s = ctx.settings
    for look in range(max(1, math.ceil(s.fill_timeout_seconds / s.fill_poll_seconds))):
        if look:
            ctx.sleep(s.fill_poll_seconds)
        try:
            shown = getattr(ctx.broker.funds(), CASH_FIGURE)
        except Exception as exc:
            logger.warning("PARKING: the account's funds could not be read (%s)", type(exc).__name__)
            continue
        if shown is not None and math.isfinite(shown) and shown + CENT >= cost:
            parking.credit = shown
            return True
    return False


# ── buying units with what is left (point 8) ─────────────────────────────
def park_cash(ctx: RunContext, held_back: Sequence[str] = ()) -> None:
    """Buy whole units of the fund ``PARK_CASH_IN`` names with the cash a run leaves; or say why not in one row.

    ``held_back`` is what holds back the run's buys (ADR-042), and holds this
    one back too. What is bought here is no part of what the run may sell.
    """
    parking, s = ctx.parking, ctx.settings
    fund = fund_of(s.park_cash_in)
    if parking is None or fund is None:
        return
    units, price, reason = _to_buy(ctx, parking, fund, held_back)
    if reason is not None or price is None:
        logger.info("PARKING %s: the cash the run leaves stays cash (%s)", fund.symbol, reason)
        _write(ctx, parking, fund.symbol, "BUY", "park", units, price, f"SKIP:{reason}")
        return
    fill = trade(ctx, TradeIntent(fund.symbol, "BUY", units, PARK, price), checked=(price, "LIMIT"))
    _write(ctx, parking, fund.symbol, "BUY", "park", units, price, _verdict(ctx, "BUY", units, fill))


def _to_buy(
    ctx: RunContext, parking: Parking, fund: LiquidFund, held_back: Sequence[str]
) -> tuple[int, float | None, str | None]:
    """The units the cash pays for, the price they go out at, and why they are not bought after all."""
    s, cash = ctx.settings, ctx.portfolio.cash
    if held_back:
        return 0, None, "reconcile"
    if parking.not_credited:
        return 0, None, "not_credited"
    if any(symbol != fund.symbol for symbol in ctx.portfolio.units):  # one fund at a time
        return 0, None, "other_fund"
    if (reason := _against(ctx, parking, fund, "BUY")) is not None:
        return 0, None, reason
    if not (cash > 0 and cash >= s.park_min_value):  # no number of units is worth more than the cash that pays for it
        return 0, None, "below_minimum"
    price = price_of(ctx, fund, "BUY")
    if isinstance(price, str):
        return 0, None, price
    one = gross_cost_for_buy(s, price, fund.lot, symbol=fund.symbol)
    lots = math.floor(cash / one)
    while lots > 0 and gross_cost_for_buy(s, price, lots * fund.lot, symbol=fund.symbol) > cash:
        lots -= 1  # a hair of a float's
    units = lots * fund.lot
    if units <= 0 or units * price < s.park_min_value:
        return units, price, "below_minimum"
    return units, price, None


# ── the report ───────────────────────────────────────────────────────────
def _verdict(ctx: RunContext, side: Side, units: int, fill: Fill | None) -> dict[str, Any]:
    if fill is None:
        return {"decision": "SKIP:not_placed"}
    decision = side if fill.filled == units else f"{side}:partial" if fill.filled else "SKIP:no_fill"
    if unsettled(ctx, in_a_fund=True):
        decision += ":unsettled"
    return {"filled": fill.filled, "average_price": fill.price if fill.filled else None, "decision": decision}


def _write(
    ctx: RunContext,
    parking: Parking,
    symbol: str,
    side: Side,
    purpose: str,
    units: int,
    price: float | None,
    outcome: str | dict[str, Any],
) -> None:
    """One row of ``parking.csv``, written as it happens."""
    row: dict[str, Any] = {"symbol": symbol, "side": side, "purpose": purpose, "qty": units, "price": price}
    row |= outcome if isinstance(outcome, dict) else {"decision": outcome}
    parking.rows.append(row)
    ctx.artifacts.write_table("parking", PARKING_COLUMNS, parking.rows)


def record(ctx: RunContext, prices: Mapping[str, float | None]) -> None:
    """``parked`` in ``run.json``: the units before and after, what they are worth, and what kept them as they are.

    Worth it at ``prices``, the run's closing valuation. Units without a
    price count for nothing in the equity, and here their value is ``null``.
    """
    parking, pf = ctx.parking, ctx.portfolio
    if parking is None:
        return
    unknown = any(prices.get(symbol) is None for symbol in pf.units)
    ctx.artifacts.record(
        parked={
            "setting": ctx.settings.park_cash_in,
            "units_before": dict(sorted(parking.before.items())),
            "units_after": dict(sorted(pf.units.items())),
            "value_after": None if unknown else worth(pf.units, prices),
            "doubts": dict(parking.doubts),
            "not_credited": parking.not_credited,
        }
    )
