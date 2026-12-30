"""Test doubles for the broker boundary (ADR-008). No network anywhere."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np

from stocks_on_the_move.broker import Candle, Funds, Holding, Instrument, Order, OrderStatus, Quote
from stocks_on_the_move.params import StrategyParams

# Kite hands back datetimes with a fixed +05:30 offset; the CSV cache round-trips the same.
IST_OFFSET = timezone(timedelta(hours=5, minutes=30))


def business_days(end: date, count: int) -> list[date]:
    """The last ``count`` weekdays up to and including ``end`` (or the weekday before it)."""
    days: list[date] = []
    d = end
    while len(days) < count:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    return days[::-1]


def make_candles(
    closes: Sequence[float],
    *,
    end: date,
    volume: int = 1_000_000,
    spread: float = 0.01,
) -> list[Candle]:
    """One daily candle per close, ending on ``end``, high/low a ``spread`` fraction around the close."""
    days = business_days(end, len(closes))
    out: list[Candle] = []
    for d, close in zip(days, closes, strict=True):
        close = float(close)
        out.append(
            Candle(
                date=datetime.combine(d, time.min, tzinfo=IST_OFFSET),
                open=close,
                high=close * (1 + spread),
                low=close * (1 - spread),
                close=close,
                volume=volume,
            )
        )
    return out


# Candles a name needs before every rule will look at it: StrategyParams.history_days, with room to spare.
# Tie it to the parameters rather than a literal, so a change to the lookbacks moves the fixtures with it.
FULL_HISTORY = StrategyParams().history_days + 25


def trending_closes(n: int, *, start: float = 100.0, daily: float = 0.002, seed: int = 0, noise: float = 0.0):
    """Log-linear closes with optional multiplicative noise; positive ``daily`` is an uptrend."""
    rng = np.random.default_rng(seed)
    steps = np.full(n, float(daily))
    if noise:
        steps = steps + rng.normal(0, noise, n)
    return [float(v) for v in start * np.exp(np.cumsum(steps))]


# One scripted answer to ``order_status``: (status, filled quantity, average price[, status message]).
# A filled quantity of None is an answer that gave none.
FillStep = tuple[str, int | None, float]  # the status, what filled (None: not given), the average price


class FakeBroker:
    """Canned instruments, candles per token, an LTP map and a quote map; records orders.

    Every order fills in full on the first poll, at its limit price or the LTP,
    unless ``script_fills`` scripted the symbol: then each poll consumes one step
    and the last step repeats. A step that is terminal wins over a cancellation,
    which is how a cancel that races a fill is modelled (ADR-019).

    The account is empty with no cash figures until ``set_account`` says what
    it holds; ``account_error`` is what both of its reads raise, when a test
    sets one (ADR-042). ``send_error`` is what ``place_order`` raises, when a
    test sets one: the call is recorded and no order is taken.
    """

    def __init__(
        self,
        *,
        instruments: Iterable[Instrument] = (),
        candles: dict[int, list[Candle]] | None = None,
        ltp: dict[str, float] | None = None,
        quotes: dict[str, Quote] | None = None,
    ) -> None:
        self._instruments = list(instruments)
        self.candles: dict[int, list[Candle]] = dict(candles or {})
        self.ltps: dict[str, float] = dict(ltp or {})
        self.quotes: dict[str, Quote] = dict(quotes or {})
        self.orders: list[Order] = []
        self.calls: list[tuple[str, Any]] = []
        self.fills: dict[str, list[FillStep]] = {}  # symbol -> scripted status per poll; the last repeats
        self._placed: dict[str, Order] = {}
        self._polls: dict[str, int] = {}
        self._cancelled: set[str] = set()
        self._last: dict[str, OrderStatus] = {}
        self.account_holdings: list[Holding] = []
        self.account_funds = Funds(None, None, None, None)
        self.account_error: Exception | None = None
        self.account_id = "FAKE01"
        self.send_error: Exception | None = None

    # -- helpers for tests --------------------------------------------------
    def set_account(self, holdings: Iterable[Holding] = (), funds: Funds | None = None):
        """What ``holdings`` and ``funds`` answer from here on (ADR-042)."""
        self.account_holdings = list(holdings)
        if funds is not None:
            self.account_funds = funds
        return self

    def script_fills(self, symbol: str, *steps: FillStep):
        """What ``order_status`` answers, poll by poll, for the next orders on ``symbol``."""
        self.fills[symbol] = list(steps)
        return self

    def add_equity(self, symbol: str, token: int, closes: Sequence[float], *, end: date, ltp: float | None = None):
        self._instruments.append(Instrument(token, symbol, "NSE", "NSE", "EQ"))
        self.candles[token] = make_candles(closes, end=end)
        self.ltps[f"NSE:{symbol}"] = float(closes[-1]) if ltp is None else ltp
        return self

    # -- Broker protocol ----------------------------------------------------
    def instruments(self, exchange: str) -> list[Instrument]:
        self.calls.append(("instruments", exchange))
        return [i for i in self._instruments if i.exchange == exchange]

    def ltp(self, keys: Iterable[str]) -> dict[str, float]:
        keys = list(keys)
        self.calls.append(("ltp", keys))
        return {k: self.ltps[k] for k in keys if k in self.ltps}

    def quote(self, keys: Iterable[str]) -> dict[str, Quote]:
        keys = list(keys)
        self.calls.append(("quote", keys))
        return {k: self.quotes[k] for k in keys if k in self.quotes}

    def historical_data(self, token: int, from_date: date, to_date: date, interval: str = "day") -> list[Candle]:
        self.calls.append(("historical_data", (token, from_date, to_date, interval)))
        return [c for c in self.candles.get(token, []) if from_date <= c["date"].date() <= to_date]

    def place_order(self, order: Order) -> str:
        self.calls.append(("place_order", order))
        if self.send_error is not None:
            raise self.send_error
        self.orders.append(order)
        order_id = f"FAKE-{len(self.orders):04d}"
        self._placed[order_id] = order
        return order_id

    def order_status(self, order_id: str) -> OrderStatus:
        self.calls.append(("order_status", order_id))
        order = self._placed[order_id]
        poll = self._polls.get(order_id, 0)
        self._polls[order_id] = poll + 1
        script = self.fills.get(order.symbol)
        if script:
            step = script[min(poll, len(script) - 1)]
            filled = step[1] or 0  # None in the script: the broker's answer gave no filled quantity
            status = OrderStatus(
                order_id, step[0], filled, order.quantity - filled, step[2], filled_known=step[1] is not None
            )
        else:
            key = f"{order.exchange}:{order.symbol}"
            price = order.limit_price if order.limit_price is not None else self.ltps.get(key, 0.0)
            status = OrderStatus(order_id, "COMPLETE", order.quantity, 0, price)
        if order_id in self._cancelled and not status.terminal:
            filled = status.filled_quantity
            status = OrderStatus(order_id, "CANCELLED", filled, order.quantity - filled, status.average_price)
        self._last[order_id] = status
        return status

    def cancel_order(self, order_id: str) -> None:
        self.calls.append(("cancel_order", order_id))
        self._cancelled.add(order_id)

    def holdings(self) -> list[Holding]:
        self.calls.append(("holdings", None))
        if self.account_error is not None:
            raise self.account_error
        return list(self.account_holdings)

    def funds(self) -> Funds:
        self.calls.append(("funds", None))
        if self.account_error is not None:
            raise self.account_error
        return self.account_funds

    def profile(self) -> dict[str, Any]:
        self.calls.append(("profile", None))
        return {"user_id": self.account_id}

    def account(self) -> str:
        return self.account_id


# ── a frozen clock ───────────────────────────────────────────────────────
IST = ZoneInfo("Asia/Kolkata")


def _wednesday(even_week: bool) -> datetime:
    d = datetime(2026, 9, 16, 10, 0, tzinfo=IST)  # a Wednesday
    while (d.isocalendar().week % 2 == 0) != even_week:
        d += timedelta(days=7)
    return d


EVEN_WEEK_WEDNESDAY = _wednesday(even_week=True)  # resize runs
ODD_WEEK_WEDNESDAY = _wednesday(even_week=False)  # resize skipped
# The last day whose candle a run on EVEN_WEEK_WEDNESDAY may see: a run decides on candles dated before
# its own date (ADR-037). A series a test means to be read in full ends here, not on the run date.
LAST_SESSION = EVEN_WEEK_WEDNESDAY.date() - timedelta(days=1)
