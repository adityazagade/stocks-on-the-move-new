"""From a decision to a booked trade (ADR-008, ADR-019, ADR-020, ADR-022).

A step decides a ``TradeIntent``. ``trade`` hands it to the context's executor,
which answers with what the broker did as a ``Fill`` (or ``None`` when nothing
was sent), and ``book`` writes the ledger row and applies the fill to the
portfolio, the one place a position changes. ``BrokerExecutor`` sends the order
and waits for its verdict; ``PlanExecutor`` sends nothing and reports every
sendable intent filled in full at the price it would have gone out at, which
is plan mode. An intent that is not sent at all leaves its reason in
``portfolio.refusals``, which ``outcome_for`` reads for the tables (ADR-034).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Literal, Protocol

from stocks_on_the_move.broker import Broker, Order, OrderStatus, OrderType, Side, refused
from stocks_on_the_move.charges import buy_cost, dp_charge, rate, sell_proceeds
from stocks_on_the_move.context import Fill, RunContext, TradeIntent, strategy_params, take_snapshot
from stocks_on_the_move.funds import fund_of
from stocks_on_the_move.ledger import record_trade
from stocks_on_the_move.outside import applies
from stocks_on_the_move.rules import price_refusal, stop_level
from stocks_on_the_move.settings import Settings
from stocks_on_the_move.universe import NO_MARKET_SERIES, series_of

logger = logging.getLogger(__name__)

DIRECT = "direct"  # the reason of a trade made outside any step: ``safe_buy`` and ``safe_sell``


class OrderNotRecorded(RuntimeError):
    """A live order was not sent, because its row could not be written to ``orders.csv`` first (ADR-042)."""


ORDER_COLUMNS = [  # every order this run sent and what the broker did with it (ADR-019)
    "order_id",
    "symbol",
    "side",
    "order_type",
    "limit_price",
    "requested_qty",
    "status",
    "filled_qty",
    "average_price",
    "status_message",  # ours alone: the type of the error on a REFUSED row. Kite's sentence is not read (ADR-050)
    "polls",
    "waited_s",
]


def ltp_map(broker: Broker, syms: Iterable[str]) -> dict[str, float]:
    """Batch-fetch LTP for NSE symbols. Returns {sym: last_price}."""
    syms = list(syms)
    if not syms:
        return {}
    data = broker.ltp([f"NSE:{s}" for s in syms])
    return {key.split(":", 1)[1]: price for key, price in data.items() if ":" in key}


def live_value(ctx: RunContext, *, last_close: bool = False) -> float:
    """Mark-to-market portfolio value using LTP (batched), by ``held_prices``."""
    return worth(ctx.portfolio.held, held_prices(ctx, last_close=last_close))


def held_prices(ctx: RunContext, *, last_close: bool = False) -> dict[str, float | None]:
    """What each thing held is valued at now, by its symbol; ``None`` for one that counts for nothing.

    ``last_close`` is for the valuations from step 9 on, by when the rank
    step has read every holding's candles (ADR-042): a holding the broker
    gave no quote for is valued at the last close in its snapshot, and not
    at nothing, which shrank the account and every size cut from it. A
    quote that came back stands, nought included. Without ``last_close``,
    or with no close to go by, such a holding counts for nothing. The units
    of a liquid fund have their last close at any time (ADR-056).
    """
    held = ctx.portfolio.held
    prices: dict[str, float | None] = {**ltp_map(ctx.broker, held)}
    for sym in held:
        if sym not in prices:
            prices[sym] = (last_close_for(ctx, sym) or None) if last_close or fund_of(sym) is not None else None
    return prices


def worth(held: Mapping[str, int], prices: Mapping[str, float | None]) -> float:
    """What is held comes to at these prices, and nothing for one without."""
    return float(sum(qty * (prices.get(sym) or 0.0) for sym, qty in held.items()))


def last_close_for(ctx: RunContext, sym: str) -> float:
    """What a holding without a quote is valued at: its snapshot's last close, or nothing; said once a run.

    A liquid fund's candles are read here where no step has read them: at
    the start, on the kill switch's path and for units bought this run.
    """
    snap = take_snapshot(ctx, sym) if fund_of(sym) is not None else ctx.snapshots.get(sym)
    close = snap.last if snap is not None else math.nan
    usable = math.isfinite(close) and close > 0
    seen = ctx.portfolio.unpriced
    if sym not in seen:
        seen[sym] = close if usable else None
        if usable:
            logger.warning("No live price for %s: valued at its last close, %.2f", sym, close)
        else:
            logger.warning("No live price for %s and no close to value it at: it counts for nothing", sym)
        ctx.artifacts.record(unpriced=dict(sorted(seen.items())))
    return close if usable else 0.0


def gross_cost_for_buy(settings: Settings, price: float, qty: int, *, symbol: str = "") -> float:
    """What a step expects a buy to take out of cash: what the ledger books, with ``SLIPPAGE_PCT`` as the cushion."""
    return buy_cost(settings, price, qty, settings.slippage_pct, symbol=symbol)


def net_proceeds_for_sell(settings: Settings, price: float, qty: int, *, dp_due: bool, symbol: str = "") -> float:
    """What a step expects a sale to bring in; ``dp_due`` when the stock has no sale booked that date (ADR-040)."""
    return sell_proceeds(settings, price, qty, settings.slippage_pct, dp_due=dp_due, symbol=symbol)


def quantity_to_raise(
    settings: Settings, price: float, held: int, need: float, *, dp_due: bool, symbol: str = ""
) -> int:
    """The fewest of ``held`` shares whose sale at ``price`` brings in ``need``; all of them when none does.

    Sized on the whole sale: the DP charge is paid once, whatever the
    quantity, so it is added to what is needed and not taken off each share
    (ADR-040). Zero when even the whole holding would bring in nothing after
    its charges, which leaves it for another day.
    """
    if net_proceeds_for_sell(settings, price, held, dp_due=dp_due, symbol=symbol) <= 0:
        return 0
    per_share = price * (1.0 - rate(settings, "SELL", symbol=symbol) - settings.slippage_pct)
    fixed = dp_charge(settings, symbol=symbol) if dp_due else 0.0
    return min(held, int(math.ceil((need + fixed) / per_share)))


# ── the executor: from an intent to what the broker did ─────────────────
Checked = tuple[float, OrderType]  # the price and the type an order goes out with, once every test is passed

PARK, UNPARK = "park", "unpark:"  # the reasons of an order in a liquid fund, the second with what it is sold for


class Executor(Protocol):
    def execute(self, intent: TradeIntent, checked: Checked | None = None) -> Fill | None:
        """What became of the intent; ``None`` when nothing was sent. Books nothing.

        ``checked`` is ``sendable``'s answer where the caller has just had it, and it is not asked again.
        """
        ...


def price_for(ctx: RunContext, sym: str, side: Side, qty: int) -> tuple[float, OrderType] | str:
    """The price a trade goes out at and the order type that implies, or the reason there is none.

    Series without market orders (BE, BZ, ...) get a LIMIT at the top of the
    opposite side of the book. A BUY there is refused as ``empty_book`` when
    there is no ask, as ``no_price`` when the ask is no finite number
    (ADR-046), and as ``spread`` when the ask sits more than
    ``MAX_ENTRY_SLIPPAGE_PCT`` above the last price — the top of a thin book
    can be the circuit. A SELL is not refused here and falls back to the last
    price when the book is empty: an exit that does not go out leaves the
    risk on (ADR-034). Everything else is a MARKET order at the last traded
    price, ``no_price`` when there is none.
    """
    if series_of(sym) in NO_MARKET_SERIES:
        key = f"NSE:{sym}"
        q = ctx.broker.quote([key]).get(key)
        if q is None:
            return "no_price"
        if side == "SELL":
            return (q.best_bid if q.best_bid is not None else q.last_price), "LIMIT"
        if q.best_ask is None:
            logger.info("%s: no ask in the book; BUY x%d not sent (ADR-034)", sym, qty)
            return "empty_book"
        if not math.isfinite(q.best_ask):  # no figure to measure a spread by (ADR-046)
            return "no_price"
        cap = ctx.settings.max_entry_slippage_pct
        if q.last_price > 0 and q.best_ask > q.last_price * (1.0 + cap):
            logger.info(
                "%s: the best ask %.2f is %.1f%% above the last %.2f, over MAX_ENTRY_SLIPPAGE_PCT=%.2f; "
                "BUY x%d not sent (ADR-034)",
                sym,
                q.best_ask,
                100 * (q.best_ask / q.last_price - 1),
                q.last_price,
                cap,
                qty,
            )
            return "spread"
        return q.best_ask, "LIMIT"
    price = ltp_map(ctx.broker, [sym]).get(sym, 0.0)
    return (price, "MARKET") if price > 0 else "no_price"


def ownership_refusal(ctx: RunContext, sym: str, side: Side) -> str | None:
    """Why whose the stock is keeps this order from going, or ``None`` (ADR-053).

    For a holding of the ledger it is a WARNING too, since the kill switch
    and the sale for a withdrawal have no table. For a stock the ledger does
    not have it is in the step's table alone. A context whose orders could
    leave, and that has not looked, sends none.
    """
    if ctx.ownership is None:
        if not applies(ctx.settings):  # a paper run and a replay: nothing of theirs reaches the account
            return None
        logger.error("%s: no %s is sent: whose the account's holdings are has not been looked at (ADR-053)", sym, side)
        return "ownership_unresolved"
    held = ctx.portfolio.held
    reason = ctx.ownership.refusal(sym, side, held)
    if reason is not None and (side == "SELL" or sym in held):
        logger.warning(
            "%s: no %s is sent (%s): %s",
            sym,
            side,
            reason,
            "the record of outside holdings has it"
            if reason == "ownership_conflict"
            else "it cannot be told whether the record of outside holdings has it",
        )
    return reason


def sendable(ctx: RunContext, intent: TradeIntent, *, budget: Callable[[], float] | None = None) -> Checked | str:
    """The price and order type the intent would go out at, or the reason it is not sent, logged.

    Whose the stock is comes before its price (ADR-053), so that every step's
    orders are asked, a kill switch's among them.

    A strategy's buy is not sent at a price below the name's trailing stop,
    ``below_stop``, nor for a name that has none, ``no_stop`` (ADR-046): the
    candles end the day before the run, and this price is the one thing read
    here that knows of a fall since. No sale is held back by it, and neither
    is ``safe_buy``, which no step calls.

    ``budget`` is what a buy may cost where that is not the cash: asked only
    when the cash does not cover it, for the units of a liquid fund that
    would be sold for it (ADR-056). A fund itself is never sent from here,
    where it would go as a MARKET order at the last price: ``parking.py``
    prices it.
    """
    sym, side, qty = intent.symbol, intent.side, intent.quantity
    if fund_of(sym) is not None:
        logger.error("%s: no %s is sent: a liquid fund is traded by the parking alone (ADR-056)", sym, side)
        return "liquid_fund"
    if qty < strategy_params(ctx).min_shares:
        return "min_shares"
    if (reason := ownership_refusal(ctx, sym, side)) is not None:
        return reason
    priced = price_for(ctx, sym, side, qty)
    if isinstance(priced, str):
        if priced == "no_price":
            logger.warning("No price for %s; %s x%d skipped", sym, side, qty)
        return priced
    price_used, order_type = priced
    if price_used <= 0 or (side == "BUY" and not math.isfinite(price_used)):
        logger.warning("No price for %s; %s x%d skipped", sym, side, qty)
        return "no_price"
    if side == "BUY" and intent.reason != DIRECT:
        snap, params = ctx.snapshots.get(sym), strategy_params(ctx)
        if (reason := price_refusal(snap, price_used, params)) is not None:
            level = stop_level(snap, params)
            stop = "it has no trailing stop" if level is None else f"below its trailing stop, {level:.2f}"
            logger.info("%s: %.2f, %s; BUY x%d not sent (ADR-046)", sym, price_used, stop, qty)
            return reason
    if side == "BUY":
        need = gross_cost_for_buy(ctx.settings, price_used, qty)
        if need > ctx.portfolio.cash + 1e-6 and (budget is None or need > budget() + 1e-6):
            logger.info("Not enough cash for BUY %s x%d (need %.2f, have %.2f)", sym, qty, need, ctx.portfolio.cash)
            return "no_cash"
    return price_used, order_type


def answer_for(ctx: RunContext, intent: TradeIntent, checked: Checked | None) -> Checked | str:
    """What an executor goes by: the answer the caller has had from ``sendable``, or ``sendable``'s now.

    An order in a liquid fund comes only with an answer, ``parking.py``'s,
    and only as what that sends: a purchase to ``park`` and a sale to
    ``unpark``, as a LIMIT order at a price (ADR-056).
    """
    if checked is None:
        return sendable(ctx, intent)
    if fund_of(intent.symbol) is None:
        return checked
    price, order_type = checked
    side = "BUY" if intent.reason == PARK else "SELL" if intent.reason.startswith(UNPARK) else None
    if intent.side == side and order_type == "LIMIT" and math.isfinite(price) and price > 0 and intent.quantity > 0:
        return checked
    logger.error(
        "%s: no %s %s x%d is sent for %s: that is no order of the parking's (ADR-056)",
        intent.symbol,
        order_type,
        intent.side,
        intent.quantity,
        intent.reason,
    )
    return "liquid_fund"


def await_fill(ctx: RunContext, order_id: str) -> tuple[OrderStatus, int, float]:
    """Poll the broker until the order is terminal, cancelling what has not filled by the timeout (ADR-019).

    Polls every ``FILL_POLL_SECONDS`` for up to ``FILL_TIMEOUT_SECONDS``, counted
    in polls so a test with a no-op ``sleep`` walks the same path. Past the
    timeout the order is cancelled and polled again for as long; a cancel that
    races a fill comes back COMPLETE and is booked as such. Returns the last
    status, the polls made and the seconds asked of ``ctx.sleep``.
    """
    s = ctx.settings
    interval = s.fill_poll_seconds
    budget = max(1, math.ceil(s.fill_timeout_seconds / interval))
    polls = 0
    waited = 0.0

    def poll(*, sleep_first: bool) -> OrderStatus:
        nonlocal polls, waited
        for i in range(budget):
            if i or sleep_first:
                ctx.sleep(interval)
                waited += interval
            status = ctx.broker.order_status(order_id)
            polls += 1
            if status.terminal or i == budget - 1:
                return status
        raise AssertionError("unreachable: the budget is at least one poll")

    status = poll(sleep_first=False)
    if status.terminal:
        return status, polls, waited
    logger.warning(
        "Order %s still %s after %d poll(s) over %.0fs; cancelling what has not filled",
        order_id,
        status.status,
        polls,
        waited,
    )
    ctx.broker.cancel_order(order_id)
    status = poll(sleep_first=True)
    if not status.terminal:
        logger.warning(
            "Order %s neither filled nor cancelled after %d polls; the broker's order book is the truth. "
            "Booking the %d filled so far",
            order_id,
            polls,
            status.filled_quantity,
        )
    return status, polls, waited


def write_orders(ctx: RunContext) -> bool:
    """Rewrite ``orders.csv`` whole from the run's rows; whether it reached the disk. Never raises (ADR-042)."""
    try:
        return bool(ctx.artifacts.replace_table("orders", ORDER_COLUMNS, ctx.portfolio.orders))
    except Exception as exc:  # whatever the sink is, a failed write is a row that did not reach the disk
        logger.warning("Could not write orders.csv (%s)", type(exc).__name__)
        return False


def _update_orders(ctx: RunContext, order: Order, status: str) -> None:
    """Bring ``orders.csv`` up to date after a send; a row that cannot be written keeps its last status on the disk.

    The run goes on to the verdict and the booking either way. Where the
    order was a real one the run says so at ERROR: the table then tells a
    later run of the day less than happened, and that run does not buy
    (ADR-042).
    """
    if not write_orders(ctx) and not ctx.paper:
        logger.error(
            "orders.csv could not be brought up to date: the row of %s %s x%d keeps its last status there, not %s",
            order.side,
            order.symbol,
            order.quantity,
            status,
        )


def _place(ctx: RunContext, sym: str, side: Side, qty: int, price: float, order_type: OrderType) -> Fill:
    """Record the order, send it, wait for the broker's verdict, return what filled (ADR-019). Books nothing.

    The order's row is written before the order is sent, as ``SENDING``, so
    that a send which gets no answer still leaves a row for a later run of
    the day to read (ADR-042). An order that really leaves needs that row:
    where it cannot be written the order is not sent and the run ends, for a
    buy, an exit and a kill switch's sale alike. ``ctx.paper`` is the run's
    word that nothing leaves; a context that does not say so is taken at
    the stricter reading.

    The row becomes ``PLACED`` with the broker's id, and then what the
    broker made of the order. It becomes ``REFUSED``, a final verdict, when
    the broker answered the send with a 4xx status: the request was at fault
    and no order was taken. Any other error proves nothing, and the row
    stays ``SENDING``. The error itself leaves as it came. A verdict that
    gives no filled quantity that can be read leaves the row's quantity
    blank: what is booked is what was always booked (ADR-019), and the row
    does not say that nothing filled. Of an order in a liquid fund nothing is
    booked then, nor of one that filled for more than was asked: only what is
    confirmed moves the cash that pays for the next order (ADR-056).
    """
    pf = ctx.portfolio
    limit = price if order_type == "LIMIT" else None
    order = Order(sym, side, qty, order_type, limit_price=limit)
    row: dict[str, Any] = {
        "order_id": None,
        "symbol": sym,
        "side": side,
        "order_type": order_type,
        "limit_price": limit,
        "requested_qty": qty,
        "status": "SENDING",
        "filled_qty": 0,
        "average_price": None,
        "status_message": None,
        "polls": 0,
        "waited_s": 0.0,
    }
    pf.orders.append(row)
    if not write_orders(ctx) and not ctx.paper:
        pf.orders.pop()  # the row just added: nothing was sent, and nothing of it is on the disk
        raise OrderNotRecorded(
            f"{side} {sym} x{qty} was not sent: its row could not be written to orders.csv, and an order "
            "that leaves no row is not sent (ADR-042)"
        )
    try:
        order_id = ctx.broker.place_order(order)
    except Exception as exc:
        if refused(exc):  # answered with a 4xx: nothing was taken. The row says so, and never what the answer said
            row.update(status="REFUSED", status_message=type(exc).__name__)
            _update_orders(ctx, order, "REFUSED")
        elif not ctx.paper:
            logger.error(
                "The send of %s %s x%d got no answer that says what became of it (%s): its row stays SENDING, "
                "and the order may have been taken",
                side,
                sym,
                qty,
                type(exc).__name__,
            )
        raise
    row.update(order_id=order_id, status="PLACED")
    _update_orders(ctx, order, "PLACED")  # a crash mid-wait still leaves the order id

    status, polls, waited = await_fill(ctx, order_id)
    if not status.filled_known and not ctx.paper:
        logger.error(
            "The verdict on %s %s x%d (%s) gave no filled quantity that is a whole number of shares: its row "
            "leaves the quantity blank, and a later run today does not take it that nothing filled",
            side,
            sym,
            qty,
            status.status,
        )
    filled, known = status.filled_quantity, status.filled_known
    doubted = fund_of(sym) is not None and not (known and 0 <= filled <= qty)
    if doubted:
        logger.error("%s: what came back as filled of %s x%d cannot be: nothing is booked for it", sym, side, qty)
        filled, known = 0, False
    row.update(
        status=status.status,
        filled_qty=filled if known else None,  # blank: never a nought nobody gave
        average_price=status.average_price,
        polls=polls,
        waited_s=round(waited, 1),
    )
    _update_orders(ctx, order, status.status)

    if doubted:
        return Fill(sym, side, order_id, status.status, qty, 0, 0.0)
    if filled <= 0:
        # the status, and never Kite's sentence on it, which the run does not read (ADR-050)
        logger.warning(
            "%s %s x%d: nothing filled (%s); nothing booked. Kite's order book has the reason",
            side,
            sym,
            qty,
            status.status,
        )
        return Fill(sym, side, order_id, status.status, qty, 0, 0.0)
    book_price = status.average_price
    if not (math.isfinite(book_price) and book_price > 0):
        # filled, but no average came back that is a price; the price seen is the best record there is
        logger.warning("%s %s: %d filled but no average price came back; booking at %.2f", side, sym, filled, price)
        book_price = price
    if filled < qty:
        logger.warning("%s %s: %d of %d filled (%s); booking the part that did", side, sym, filled, qty, status.status)
    return Fill(sym, side, order_id, status.status, qty, filled, book_price)


class BrokerExecutor:
    """Sends the intent through the context's broker and waits for the verdict (ADR-019).

    Paper mode is this executor over ``PaperBroker``.
    """

    def __init__(self, ctx: RunContext) -> None:
        self._ctx = ctx

    def execute(self, intent: TradeIntent, checked: Checked | None = None) -> Fill | None:
        answer = answer_for(self._ctx, intent, checked)
        if isinstance(answer, str):
            self._ctx.portfolio.refusals[intent] = answer
            return None
        price, order_type = answer
        return _place(self._ctx, intent.symbol, intent.side, intent.quantity, price, order_type)


class PlanExecutor:
    """Sends nothing: every sendable intent is reported filled in full at the price it would go out at (ADR-022)."""

    def __init__(self, ctx: RunContext) -> None:
        self._ctx = ctx

    def execute(self, intent: TradeIntent, checked: Checked | None = None) -> Fill | None:
        ctx = self._ctx
        answer = answer_for(ctx, intent, checked)
        if isinstance(answer, str):
            ctx.portfolio.refusals[intent] = answer
            return None
        price, order_type = answer
        pf = ctx.portfolio
        order_id = f"PLAN-{len(pf.orders) + 1:04d}"
        pf.orders.append(
            {
                "order_id": order_id,
                "symbol": intent.symbol,
                "side": intent.side,
                "order_type": order_type,
                "limit_price": price if order_type == "LIMIT" else None,
                "requested_qty": intent.quantity,
                "status": "PLANNED",
                "filled_qty": intent.quantity,
                "average_price": price,
                "status_message": None,
                "polls": 0,
                "waited_s": 0.0,
            }
        )
        write_orders(ctx)
        return Fill(intent.symbol, intent.side, order_id, "PLANNED", intent.quantity, intent.quantity, price)


def executor_for(ctx: RunContext) -> Executor:
    """The context's executor, else the one its settings imply: the plan executor or the broker."""
    if ctx.executor is not None:
        return ctx.executor
    return PlanExecutor(ctx) if ctx.settings.plan_only else BrokerExecutor(ctx)


# ── booking: the one path from a fill to the ledger and the portfolio ───
Mode = Literal["live", "paper", "plan"]

# Trade lines keep the wording earlier runs logged, so runs can be compared line by line.
_TRADE_LINE: dict[tuple[Mode, Side], str] = {
    ("live", "BUY"): "BUY  %-10s x%4d @ %.2f   (cash → %.2f)",
    ("live", "SELL"): "SELL %-10s x%4d @ %.2f   (cash → %.2f)",
    ("paper", "BUY"): "PAPER BUY %-10s x%4d @ %.2f   (cash → %.2f)",
    ("paper", "SELL"): "PAPER SELL %-9s x%4d @ %.2f   (cash → %.2f)",
    ("plan", "BUY"): "PLAN  BUY %-10s x%4d @ %.2f   (cash → %.2f)",
    ("plan", "SELL"): "PLAN  SELL %-9s x%4d @ %.2f   (cash → %.2f)",
}


def trade_mode(ctx: RunContext) -> Mode:
    if ctx.settings.plan_only:
        return "plan"
    return "paper" if ctx.paper else "live"


def book(ctx: RunContext, fill: Fill, *, exit: bool = False) -> None:
    """Write the ledger row for a fill and apply it to the portfolio (ADR-019, ADR-022)."""
    cash_delta = record_trade(ctx, fill.side, fill.symbol, fill.filled, fill.price, fill.slippage_pct)
    ctx.portfolio.apply(fill, cash_delta, exit=exit)
    logger.info(_TRADE_LINE[(trade_mode(ctx), fill.side)], fill.symbol, fill.filled, fill.price, ctx.portfolio.cash)


def trade(ctx: RunContext, intent: TradeIntent, *, exit: bool = False, checked: Checked | None = None) -> Fill | None:
    """Run one intent through the executor and book what filled: the pipeline's only way to trade.

    ``exit`` marks the symbol sold this run even on a partial fill, so the buy
    step does not buy back into a name the strategy wanted out of. ``checked``
    is the price and the type the order goes out with, where they are known.
    """
    executor = executor_for(ctx)
    fill = executor.execute(intent) if checked is None else executor.execute(intent, checked)
    ctx.portfolio.intents.append((intent, fill))
    if fill is not None and fill.filled > 0:
        book(ctx, fill, exit=exit)
    return fill


def outcome(intent: TradeIntent, fill: Fill | None, *, not_sent: str = "SKIP:not_placed") -> str:
    """The decision value the tables print for what became of an intent."""
    if fill is None:
        return not_sent
    if fill.filled <= 0:
        return "SKIP:no_fill"
    return intent.side if fill.filled == intent.quantity else f"{intent.side}:partial"


def outcome_for(ctx: RunContext, intent: TradeIntent, fill: Fill | None) -> str:
    """``outcome``, naming the executor's own reason when nothing was sent (ADR-034).

    ``SKIP:no_price``, ``SKIP:no_cash``, ``SKIP:min_shares``, ``SKIP:spread``,
    ``SKIP:empty_book``, ``SKIP:below_stop``, ``SKIP:no_stop``, and whose the
    stock is (ADR-053): ``SKIP:outside_portfolio``, ``SKIP:no_isin``,
    ``SKIP:ownership_conflict``, ``SKIP:ownership_unresolved``, and
    ``SKIP:not_credited`` where the money of a sale of units does not show
    (ADR-056);
    ``SKIP:not_placed`` only when no reason was recorded.
    """
    if fill is None:
        reason = ctx.portfolio.refusals.get(intent)
        return outcome(intent, None, not_sent=f"SKIP:{reason}" if reason else "SKIP:not_placed")
    return outcome(intent, fill)


def safe_buy(ctx: RunContext, sym: str, qty: int) -> Fill | None:
    """Buy ``qty`` now, outside any step: one intent, executed and booked. ``None`` when nothing was sent."""
    return trade(ctx, TradeIntent(sym, "BUY", qty, DIRECT, math.nan))


def safe_sell(ctx: RunContext, sym: str, qty: int) -> Fill | None:
    """Sell ``qty`` now, outside any step: one intent, executed and booked. ``None`` when nothing was sent."""
    return trade(ctx, TradeIntent(sym, "SELL", qty, DIRECT, math.nan))
