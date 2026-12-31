"""An account at the broker that moves with the orders, for the tests of the parking (ADR-056).

``Bank`` is ``FakeBroker`` with holdings and funds of its own: what fills
changes them, a purchase is T+1 until the next day, and the money of a sale
shows as soon as ``credits`` lets it. Every figure is made up.
"""

from __future__ import annotations

from collections.abc import Iterable

from fakes import LAST_SESSION, FakeBroker, make_candles, trending_closes
from stocks_on_the_move.broker import Funds, Holding, OrderStatus, Quote
from stocks_on_the_move.funds import FUNDS
from test_reconcile import NIFTY

FUND, PRICE = "LIQUID1", 1_140.0
ISIN = FUNDS[FUND].isin


class Bank(FakeBroker):
    """The account: settled and T+1 shares, and a balance that shows a sale's money after ``looks`` reads."""

    def __init__(self, isins: dict[str, str], **canned) -> None:
        super().__init__(**canned)
        self.isins = {**isins, **{symbol: fund.isin for symbol, fund in FUNDS.items()}}
        self.settled: dict[str, int] = {}
        self.bought: dict[str, int] = {}
        self.balance = 0.0
        self.pending: list[float] = []  # the money of sales that no read has shown yet
        self.looks = 0  # how many reads of the funds pass before it does; None for never
        self.never = False
        self.never_after_a_purchase = False
        self.deaf: set[str] = set()  # the symbols whose orders a cancellation does not reach
        self.pledged: dict[str, int | None] = {}
        self.executed: list[tuple[str, str, int, float]] = []  # every fill: symbol, side, shares, price
        self._applied: dict[str, int] = {}
        self._looked = 0
        self._bought = False  # since the last next_day

    # -- what a test says ---------------------------------------------------
    def like(self, broker: FakeBroker) -> Bank:
        """The market of another fake: its instruments, candles, prices and quotes."""
        self._instruments, self.candles = list(broker._instruments), dict(broker.candles)
        self.ltps, self.quotes = dict(broker.ltps), dict(broker.quotes)
        return self

    def list_fund(self, symbol: str = FUND, token: int = 9_001, price: float = PRICE, closes=None) -> Bank:
        self.add_equity(symbol, token, closes or [price] * 200, end=LAST_SESSION, ltp=price)
        return self.quote_fund(price, price + 0.01, symbol)

    def quote_fund(self, bid: float | None, ask: float | None, symbol: str = FUND) -> Bank:
        self.quotes[f"NSE:{symbol}"] = Quote(PRICE, bid, ask)
        return self

    def turn(self, *, bull: bool) -> Bank:
        """The index above its 200-day average, or below it."""
        self.candles[NIFTY.token] = make_candles(
            trending_closes(260, start=20_000.0, daily=0.001 if bull else -0.001), end=LAST_SESSION
        )
        return self

    def has(self, shares: dict[str, int], balance: float) -> Bank:
        """The account as it is before a run: every share settled."""
        self.settled, self.bought, self.balance = dict(shares), {}, balance
        return self

    def next_day(self, balance: float | None = None) -> Bank:
        """What was bought is settled, and what was sold is paid; ``balance`` is the figure after the day's charges."""
        for symbol, qty in self.bought.items():
            self.settled[symbol] = self.settled.get(symbol, 0) + qty
        self.balance += sum(self.pending)
        self.bought, self.pending, self._looked, self._bought = {}, [], 0, False
        if balance is not None:
            self.balance = balance
        return self

    # -- the broker ---------------------------------------------------------
    def order_status(self, order_id: str) -> OrderStatus:
        status = super().order_status(order_id)
        order, new = self._placed[order_id], status.filled_quantity - self._applied.get(order_id, 0)
        self._applied[order_id] = status.filled_quantity
        if new:
            self.executed.append((order.symbol, order.side, new, status.average_price))
        if new and order.side == "SELL":
            self.settled[order.symbol] = self.settled.get(order.symbol, 0) - new
            assert self.settled[order.symbol] >= 0, f"{order.symbol}: more sold than was settled"
            self.pending.append(new * status.average_price)
            self._looked = 0
        elif new:
            self._bought = True
            self.bought[order.symbol] = self.bought.get(order.symbol, 0) + new
            self.balance -= new * status.average_price
        return status

    def cancel_order(self, order_id: str) -> None:
        if self._placed[order_id].symbol in self.deaf:
            self.calls.append(("cancel_order", order_id))
        else:
            super().cancel_order(order_id)

    def holdings(self) -> list[Holding]:
        super().holdings()
        symbols: Iterable[str] = sorted({*self.settled, *self.bought})
        return [
            Holding(
                sym, "NSE", self.isins[sym], self.settled.get(sym, 0), self.bought.get(sym, 0), self.pledged.get(sym, 0)
            )
            for sym in symbols
            if self.settled.get(sym, 0) + self.bought.get(sym, 0)
        ]

    def funds(self) -> Funds:
        super().funds()
        self._looked += 1
        never = self.never or (self.never_after_a_purchase and self._bought)
        if self.pending and not never and self._looked > self.looks:
            self.balance += sum(self.pending)
            self.pending = []
        return Funds(None, None, None, self.balance)

    def total(self) -> dict[str, int]:
        return {s: self.settled.get(s, 0) + self.bought.get(s, 0) for s in {*self.settled, *self.bought}}

    def sent(self) -> list[tuple[str, str, int]]:
        return [(order.symbol, order.side, order.quantity) for order in self.orders]
