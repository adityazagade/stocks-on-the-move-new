"""The broker boundary (ADR-008).

``Broker`` is the whole of what the strategy asks of the outside world:
instruments, last prices, quotes with depth, daily candles, orders, what
became of an order and its cancellation (ADR-019), the account's holdings
and funds (ADR-042), and the profile check the login uses. Results are our
own small types, never raw Kite dicts.
``KiteBroker`` adapts ``KiteConnect`` to the protocol and owns the request
spacing, the jittered backoff on "too many requests" and the retry limit that
``kite_call`` used to have; after the last retry it raises ``BrokerError``
instead of returning ``None``. Since ADR-036 it paces each kind of call by
its own rule, tries a read that lost its connection again, and counts what
it did. ``PaperBroker`` wraps any broker, delegates
every read, turns ``place_order`` into a log line and reports every paper
order filled in full on the first poll. Tests use ``tests/fakes.FakeBroker``.
"""

from __future__ import annotations

import logging
import math
import random
import time
import traceback
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal, Protocol, TypedDict

from kiteconnect.exceptions import DataException, KiteException, NetworkException
from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import Timeout as RequestsTimeout

logger = logging.getLogger(__name__)

Side = Literal["BUY", "SELL"]
OrderType = Literal["MARKET", "LIMIT"]


class BrokerError(RuntimeError):
    """The broker kept refusing after every configured retry."""


@dataclass(frozen=True)
class Instrument:
    token: int
    tradingsymbol: str
    exchange: str
    segment: str
    instrument_type: str


@dataclass(frozen=True)
class Quote:
    last_price: float
    best_bid: float | None  # top of the buy side of the depth, None when the book is empty
    best_ask: float | None


class Candle(TypedDict):
    date: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int | None  # None when the broker gave none, or one that is not a finite number (ADR-052)


@dataclass(frozen=True)
class Order:
    """What the strategy wants done. Only the adapter knows the broker's own vocabulary."""

    symbol: str
    side: Side
    quantity: int
    order_type: OrderType
    limit_price: float | None = None
    exchange: str = "NSE"

    def __post_init__(self) -> None:
        if self.side not in ("BUY", "SELL"):
            raise ValueError(f"side must be BUY or SELL, not {self.side!r}")
        if self.quantity < 1:
            raise ValueError(f"quantity must be at least 1, not {self.quantity}")
        if self.order_type == "LIMIT" and (self.limit_price is None or self.limit_price <= 0):
            raise ValueError("a LIMIT order needs a positive limit_price")
        if self.order_type == "MARKET" and self.limit_price is not None:
            raise ValueError("a MARKET order takes no limit_price")


# The statuses after which the broker will not change an order again (ADR-019).
TERMINAL_STATUSES = frozenset({"COMPLETE", "REJECTED", "CANCELLED"})


@dataclass(frozen=True)
class OrderStatus:
    """What the broker says became of an order (ADR-019).

    ``status`` keeps Kite's spelling: ``COMPLETE``, ``REJECTED``, ``CANCELLED``,
    ``OPEN`` and the interim states. These five fields are all the strategy ever
    reads of the broker's answer, and all it ever logs: Kite's sentence on why
    an order was rejected is not among them, and Kite's order book is where it
    is read (ADR-050). ``filled_known`` is ours: false when the answer gave no
    filled quantity that is a whole number of shares, so that the nought
    booked for it is not written down as the broker's word that nothing
    filled (ADR-042).
    """

    order_id: str
    status: str
    filled_quantity: int
    pending_quantity: int
    average_price: float  # 0 until something filled
    filled_known: bool = field(default=True, kw_only=True)  # by name only: a sixth value by position is a mistake

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES


@dataclass(frozen=True)
class Holding:
    """One row of the account's holdings (ADR-042).

    ``quantity`` is what has settled and ``t1_quantity`` what was bought and
    has not; ``owned`` is their sum, which is a reading of Kite's fields that
    the check of ADR-054 is there to test. ``exchange`` is the one the broker
    reports the row under, which need not be the one the shares were bought
    on, so the ``isin`` is what says which security it is.
    ``collateral_quantity`` is what is pledged, ``None`` where Kite did not
    say: no unit of a liquid fund is sold beside a pledge (ADR-056), and
    nothing else asks. These six fields are all the strategy ever reads of
    a row.
    """

    tradingsymbol: str
    exchange: str
    isin: str
    quantity: int
    t1_quantity: int
    collateral_quantity: int | None = 0

    @property
    def owned(self) -> int:
        return self.quantity + self.t1_quantity


@dataclass(frozen=True)
class Funds:
    """The equity segment's four cash figures (ADR-042); ``None`` where the broker's answer had none.

    Which of them is the ledger's cash is not known yet: ``live_balance`` is
    the ADR's reading until a run on a day with something unsettled.
    """

    net: float | None
    cash: float | None
    opening_balance: float | None
    live_balance: float | None


class Broker(Protocol):
    def instruments(self, exchange: str) -> list[Instrument]: ...

    def ltp(self, keys: Iterable[str]) -> dict[str, float]:
        """``{"NSE:TCS": last_price}`` for every key the broker answered."""
        ...

    def quote(self, keys: Iterable[str]) -> dict[str, Quote]: ...

    def historical_data(self, token: int, from_date: date, to_date: date, interval: str = "day") -> list[Candle]: ...

    def place_order(self, order: Order) -> str:
        """Returns the broker's order id. Of an error it raises, ``refused`` says whether no order was taken."""
        ...

    def order_status(self, order_id: str) -> OrderStatus:
        """The order's latest state; ``terminal`` once the broker will not change it again."""
        ...

    def cancel_order(self, order_id: str) -> None:
        """Cancel a regular order that has not (fully) filled."""
        ...

    def holdings(self) -> list[Holding]:
        """What the account holds, a row per security and exchange as the broker reports it (ADR-042)."""
        ...

    def funds(self) -> Funds:
        """The equity segment's cash figures (ADR-042)."""
        ...

    def profile(self) -> dict[str, Any]: ...

    def account(self) -> str:
        """The client id Kite gave for the session in use, empty where it did not say. Never logged (ADR-053)."""
        ...


# ═════════════════════════════════════════════════════════════════════════
# Kite adapter
# ═════════════════════════════════════════════════════════════════════════
# How a call is paced and counted (ADR-036): candle downloads, quote and last-price calls, and the rest.
Kind = Literal["candles", "quotes", "other"]
KINDS: tuple[Kind, ...] = ("candles", "quotes", "other")

CONNECTION_ATTEMPTS = 3  # a read that loses its connection is tried this many times in all
_LOST_CONNECTION = (RequestsConnectionError, RequestsTimeout)


def refused(exc: BaseException) -> bool:
    """Whether the error a send raised says Kite answered it with a 4xx status (ADR-042).

    Then the request was at fault and no order was taken. Kite's client
    puts the answer's HTTP status on the error it raises for an answer it
    could read. For an answer it could not read it raises its own error,
    which carries a 5xx; for no answer at all the error is not Kite's.
    Neither proves anything. ``BrokerError`` after the retries of a rate
    limit is no refusal here either: the row of such a send stays
    ``SENDING`` (ADR-049).
    """
    code = getattr(exc, "code", None)
    return isinstance(exc, KiteException) and type(code) is int and 400 <= code <= 499


PACKAGE = __name__.partition(".")[0]


def describe(exc: BaseException) -> str:
    """An error as a log line may name it, by whose words its text is (ADR-050).

    - An error of a class this package defines: its type and its text. The
      package writes that text, from its own words and from this description
      of a cause, and never from another error's text.
    - An error of Kite's client: its type and the client's error code, and
      never its text, which is Kite's sentence or the whole body of an answer
      the client could not read. The code is the HTTP status where the client
      read the answer as an error of Kite's, and the client's own figure for
      the class where it did not: 502 for a body that would not parse,
      whatever the status was.
    - Any other error, Python's own, the operating system's or a library's:
      its type alone. It may have been raised while an answer of Kite's was
      being read, and Python quotes the value it could not read.
    """
    name = type(exc).__name__
    if isinstance(exc, KiteException):
        code = getattr(exc, "code", None)
        return f"{name} (code {code})" if type(code) is int else f"{name} (no code)"
    if type(exc).__module__.partition(".")[0] == PACKAGE:
        text = str(exc)
        return f"{name}: {text}" if text else name
    return name


def traced(exc: BaseException) -> str:
    """The traceback of an error for the log: its frames, and each error of its chain by ``describe`` (ADR-050).

    Python's own formatting ends every block with the error's text, so the
    blocks are built here from the frames. The chain is the one Python
    shows: a cause, or else the error that was being handled, unless that
    was suppressed.
    """
    chain: list[tuple[BaseException, str]] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    link = ""
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append((current, link))
        if current.__cause__ is not None:
            current = current.__cause__
            link = "The above exception was the direct cause of the following exception:"
        elif current.__context__ is not None and not current.__suppress_context__:
            current = current.__context__
            link = "During handling of the above exception, another exception occurred:"
        else:
            current = None
    blocks: list[str] = []
    for error, link_to_next in reversed(chain):
        frames = "".join(traceback.format_tb(error.__traceback__))
        blocks.append(f"Traceback (most recent call last):\n{frames}{describe(error)}")
        if link_to_next:
            blocks.append(link_to_next)
    return "\n\n".join(blocks)


def _is_rate_limit(exc: KiteException, *, read: bool) -> bool:
    """HTTP 429 on the exception, whatever its type; and for a read, what Kite has been assumed to send (ADR-036).

    A call that is no read is tried again on the status alone (ADR-049).
    A 429 says the request was turned away. The words without the status
    come with a 5xx, which does not say the request was not taken, and a
    second ``place_order`` would be a second order.
    """
    if getattr(exc, "code", None) == 429:
        return True
    if not read or not isinstance(exc, NetworkException):
        return False
    msg = str(exc).lower()
    return "too many requests" in msg or "429" in msg


@dataclass
class CallCounts:
    """What the broker did for one kind of call. Counts and seconds only, never anything from a response."""

    requests: int = 0
    rate_limited: int = 0
    connection_retries: int = 0
    seconds_in_requests: float = 0.0
    seconds_waiting: float = 0.0


def _order_status_from(order_id: str, row: Mapping[str, Any]) -> OrderStatus:
    """Our ``OrderStatus`` from one entry of Kite's order history; nothing else is read.

    Not its ``status_message``: Kite's sentence stays at Kite (ADR-050).
    No figure in it ends the run: an order is with the broker by now, and
    what became of it is written down. A quantity that cannot be read is not
    known, and an average that is no number is none.
    """
    filled = share_count(row.get("filled_quantity"))
    return OrderStatus(
        order_id=order_id,
        status=str(row.get("status") or "UNKNOWN").upper(),
        filled_quantity=_as_ever(row.get("filled_quantity")) if filled is None else filled,
        pending_quantity=share_count(row.get("pending_quantity")) or 0,
        average_price=_figure(row.get("average_price")) or 0.0,
        filled_known=filled is not None,
    )


def share_count(value: Any) -> int | None:
    """A field that is a whole number of shares, nought included; ``None`` for one absent, null or anything else."""
    if value is None or value == "":
        return None
    try:
        return _shares(value)
    except (TypeError, ArithmeticError, ValueError):
        return None


def _as_ever(value: Any) -> int:
    """What is booked of a stock's quantity that is no whole number: what always was (ADR-019), or nothing."""
    try:
        return int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


MAX_SHARES = 10**12  # no holding is a million million shares: a larger figure is not a quantity


def _shares(value: Any) -> int:
    """A quantity as a whole number of shares, read exactly: nought when the row has none, an error otherwise.

    Through ``Decimal`` and never through a float, which would round
    ``1.0000000000000001`` to one share and ``1e-400`` to none.
    """
    if value is None or value == "":
        return 0
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise TypeError("a quantity is a number")
    number = Decimal(value.strip()) if isinstance(value, str) else Decimal(value)
    if not number.is_finite() or number != number.to_integral_value() or not 0 <= number <= MAX_SHARES:
        raise ValueError("a quantity is a whole number of shares")
    return int(number)


def _name(value: Any) -> str:
    """A trading symbol, an exchange or an ISIN: text, upper-cased; empty when the row has none."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise TypeError("a name is text")
    return value.strip().upper()


def _holding_from(row: Mapping[str, Any]) -> Holding:
    """Our ``Holding`` from one row of Kite's holdings; nothing else is read."""
    return Holding(
        tradingsymbol=_name(row.get("tradingsymbol")),
        exchange=_name(row.get("exchange")),
        isin=_name(row.get("isin")),
        quantity=_shares(row.get("quantity")),
        t1_quantity=_shares(row.get("t1_quantity")),
        collateral_quantity=share_count(row.get("collateral_quantity")),  # one that cannot be read fails no other
    )


def _figure(value: Any) -> float | None:
    """A figure as a float; ``None`` when the answer had none, or one that is not a finite number."""
    if value is None or isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _volume(value: Any) -> int | None:
    """The shares traded in a candle; ``None`` when the answer had none, or one that is not a finite number.

    A volume that raised here lost the name all its candles, and a name without candles is sold (ADR-052).
    """
    number = _figure(value)
    if number is None:
        return None
    return value if isinstance(value, int) else int(number)


class KiteBroker:
    """``KiteConnect`` behind the ``Broker`` protocol, with pacing, backoff and a retry limit.

    Each kind of call starts no sooner than its own rule allows (ADR-036):

    - a candle download, ``historical_interval`` seconds after the previous
      candle download, and nothing else: it neither waits for the general gap
      nor makes the call after it wait;
    - a quote or last-price call, ``quote_interval`` seconds after the previous
      one, and ``min_interval`` seconds after the previous call that was not a
      candle download;
    - everything else, ``min_interval`` seconds after the previous call that
      was not a candle download.

    HTTP 429 is retried up to ``max_retries`` times with a jittered exponential
    backoff starting at 0.25 s and capped at 8 s; the last failure raises
    ``BrokerError``. A read that loses its connection is tried
    ``CONNECTION_ATTEMPTS`` times in all with the same backoff, then the error
    propagates; a call that changes something at the broker is never tried
    again that way, because the first attempt may have arrived. Any other error
    propagates untouched. ``instruments()`` is fetched once per exchange per run.
    """

    def __init__(
        self,
        kite: Any,
        *,
        min_interval: float,
        historical_interval: float,
        quote_interval: float,
        max_retries: int,
        account: str = "",
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        uniform: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self._kite = kite
        self._min_interval = min_interval
        self._own_interval: dict[Kind, float] = {"candles": historical_interval, "quotes": quote_interval}
        self._max_retries = max_retries
        self._account = account
        self._sleep = sleep
        self._monotonic = monotonic
        self._uniform = uniform
        self._last_general: float | None = None  # the last call that was not a candle download
        self._last_of: dict[Kind, float] = {}
        self._counts: dict[Kind, CallCounts] = {kind: CallCounts() for kind in KINDS}
        self._instruments: dict[str, list[Instrument]] = {}

    @property
    def kite(self) -> Any:
        return self._kite

    def call_counts(self) -> dict[str, dict[str, float]]:
        """Requests, 429s, connection retries and seconds, per kind of call, for ``run.json`` (ADR-036)."""
        return {
            kind: {name: round(value, 2) if isinstance(value, float) else value for name, value in asdict(c).items()}
            for kind, c in self._counts.items()
        }

    # -- the wrapper every request goes through ------------------------------
    def _pause(self, kind: Kind, seconds: float) -> None:
        self._sleep(seconds)
        self._counts[kind].seconds_waiting += seconds

    def _wait_turn(self, kind: Kind) -> float:
        """Sleep until this kind of call may start; return the moment it does."""
        now = self._monotonic()
        due = now
        own = self._own_interval.get(kind)
        if own is not None and kind in self._last_of:
            due = max(due, self._last_of[kind] + own)
        if kind != "candles" and self._last_general is not None:
            due = max(due, self._last_general + self._min_interval)
        if due > now:
            self._pause(kind, due - now)
        started = self._monotonic()
        self._last_of[kind] = started
        if kind != "candles":
            self._last_general = started
        return started

    def call(self, kind: Kind, fn: Callable[..., Any], *args: Any, read: bool, **kwargs: Any) -> Any:
        """Run one Kite request in its turn, retrying 429s and, for a ``read``, a lost connection.

        Raises ``BrokerError`` when the 429 retries run out. ``read`` says the
        call changes nothing at the broker, so sending it twice is harmless.
        A call that is no read is tried again only after a 429 by its status,
        the one answer that says the attempt before was not taken (ADR-049).
        """
        counts = self._counts[kind]
        delay = 0.25
        rate_limited = 0
        lost = 0
        last: Exception | None = None
        while rate_limited < self._max_retries:
            started = self._wait_turn(kind)
            counts.requests += 1
            try:
                return fn(*args, **kwargs)
            except KiteException as exc:
                if not _is_rate_limit(exc, read=read):
                    raise
                last = exc
                rate_limited += 1
                counts.rate_limited += 1
                logger.warning(
                    "Kite rate limited on attempt %d/%d; backing off %.2fs", rate_limited, self._max_retries, delay
                )
            except _LOST_CONNECTION as exc:
                lost += 1
                if not read or lost >= CONNECTION_ATTEMPTS:
                    raise
                counts.connection_retries += 1
                logger.warning(
                    "Kite request lost its connection (%s) on attempt %d/%d; trying again in %.2fs",
                    type(exc).__name__,
                    lost,
                    CONNECTION_ATTEMPTS,
                    delay,
                )
            finally:
                counts.seconds_in_requests += self._monotonic() - started
            self._pause(kind, delay + self._uniform(0, delay * 0.3))
            delay = min(delay * 2, 8.0)
        raise BrokerError(
            f"Kite kept answering 'too many requests' through {self._max_retries} attempts"
            + (f": {describe(last)}" if last is not None else "")  # never the error's text, which is Kite's (ADR-050)
        ) from last

    # -- Broker protocol ----------------------------------------------------
    def instruments(self, exchange: str) -> list[Instrument]:
        if exchange not in self._instruments:
            raw = self.call("other", self._kite.instruments, exchange, read=True)
            self._instruments[exchange] = [
                Instrument(
                    token=int(row["instrument_token"]),
                    tradingsymbol=str(row["tradingsymbol"]),
                    exchange=str(row.get("exchange") or exchange),
                    segment=str(row.get("segment") or ""),
                    instrument_type=str(row.get("instrument_type") or ""),
                )
                for row in raw
                if row.get("instrument_token") and row.get("tradingsymbol")
            ]
        return self._instruments[exchange]

    def ltp(self, keys: Iterable[str]) -> dict[str, float]:
        """The last price of every key Kite priced. A last price of zero, or none, is no quote (ADR-042).

        Kite answers so for a name that is not trading. Every reader takes a
        missing quote and nought alike, but one: the run's valuations, which
        fall back on a holding's last close only where no quote came back.
        """
        keys = list(keys)
        if not keys:
            return {}
        out: dict[str, float] = {}
        for key, val in self.call("quotes", self._kite.ltp, keys, read=True).items():
            # a price is a finite number above nought: not a flag, not text that is no number, not one too large
            price = _figure(val.get("last_price")) if isinstance(val, Mapping) else None
            if price is not None and price > 0:
                out[key] = price
        return out

    def quote(self, keys: Iterable[str]) -> dict[str, Quote]:
        keys = list(keys)
        if not keys:
            return {}
        out: dict[str, Quote] = {}
        for key, val in self.call("quotes", self._kite.quote, keys, read=True).items():
            depth = val.get("depth") or {}
            bids, asks = depth.get("buy") or [], depth.get("sell") or []
            out[key] = Quote(
                last_price=float(val.get("last_price", 0.0)),
                best_bid=float(bids[0]["price"]) if bids else None,
                best_ask=float(asks[0]["price"]) if asks else None,
            )
        return out

    def historical_data(self, token: int, from_date: date, to_date: date, interval: str = "day") -> list[Candle]:
        fetch = self._kite.historical_data
        raw = self.call("candles", fetch, token, from_date, to_date, interval, read=True, continuous=False, oi=False)
        return [
            Candle(
                date=row["date"],
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                volume=_volume(row.get("volume")),
            )
            for row in raw
        ]

    def place_order(self, order: Order) -> str:
        """Send a regular CNC order for the day, and return the broker's id for it.

        Zerodha rejects a MARKET order through the API that names no market
        protection, so every one asks for the broker's own figure, -1: it
        trades within a range around the last price, and what cannot stays
        open as a LIMIT order at the end of the range (ADR-057).
        """
        k = self._kite
        kwargs: dict[str, Any] = {
            "variety": k.VARIETY_REGULAR,
            "exchange": order.exchange,
            "tradingsymbol": order.symbol,
            "transaction_type": k.TRANSACTION_TYPE_BUY if order.side == "BUY" else k.TRANSACTION_TYPE_SELL,
            "quantity": order.quantity,
            "product": k.PRODUCT_CNC,
            "order_type": k.ORDER_TYPE_LIMIT if order.order_type == "LIMIT" else k.ORDER_TYPE_MARKET,
            "validity": k.VALIDITY_DAY,
        }
        if order.order_type == "LIMIT":
            kwargs["price"] = order.limit_price
        else:
            kwargs["market_protection"] = k.MARKET_PROTECTION_AUTO
        # never a second attempt on a lost connection: the first may have reached the exchange (ADR-036)
        return str(self.call("other", k.place_order, read=False, **kwargs))

    def order_status(self, order_id: str) -> OrderStatus:
        history = self.call("other", self._kite.order_history, order_id, read=True)
        if not history:  # not yet visible to the order book; the caller polls again
            return OrderStatus(order_id, "UNKNOWN", 0, 0, 0.0, filled_known=False)
        return _order_status_from(order_id, history[-1])

    def cancel_order(self, order_id: str) -> None:
        self.call("other", self._kite.cancel_order, self._kite.VARIETY_REGULAR, order_id, read=False)

    def _account_read(self, what: str, fn: Callable[..., Any], *args: Any) -> Any:
        """One of the account's two reads, paced and retried like any read (ADR-042).

        The SDK quotes a response it could not parse in the error it raises,
        and that response is the account's. The error that leaves here says
        only that the answer could not be parsed (rule 9).
        """
        try:
            return self.call("other", fn, *args, read=True)
        except DataException:
            raise BrokerError(f"Kite's {what} could not be read: the answer could not be parsed") from None

    def holdings(self) -> list[Holding]:
        rows = self._account_read("holdings", self._kite.holdings)
        # only an empty list says the account holds nothing; no answer, or one of another shape, says nothing
        if not isinstance(rows, list) or not all(isinstance(row, Mapping) for row in rows):
            raise BrokerError("Kite's holdings could not be read: the answer is not a list of rows")
        try:
            return [_holding_from(row) for row in rows]
        except (TypeError, ValueError, ArithmeticError):
            # never the row, and never the error that quotes it: what it holds is the account's (rule 9)
            raise BrokerError("Kite's holdings could not be read: a row is not in the form expected") from None

    def funds(self) -> Funds:
        raw = self._account_read("equity margins", self._kite.margins, "equity")
        if not isinstance(raw, Mapping):
            raise BrokerError("Kite's equity margins could not be read: the answer is not in the form expected")
        available = raw.get("available")
        if not isinstance(available, Mapping):
            available = {}
        return Funds(
            net=_figure(raw.get("net")),
            cash=_figure(available.get("cash")),
            opening_balance=_figure(available.get("opening_balance")),
            live_balance=_figure(available.get("live_balance")),
        )

    def profile(self) -> dict[str, Any]:
        return dict(self.call("other", self._kite.profile, read=True))

    def account(self) -> str:
        return self._account


# ═════════════════════════════════════════════════════════════════════════
# Paper trading
# ═════════════════════════════════════════════════════════════════════════
class PaperBroker:
    """Every read goes to the wrapped broker; ``place_order`` is recorded and logged, never sent.

    A paper order is deemed filled in full the moment it is placed: at its limit
    price, or at the wrapped broker's last price for a MARKET order (ADR-019).
    ``order_status`` reports that on the first poll, so a paper run waits for
    nothing; ``cancel_order`` has nothing to cancel.
    """

    def __init__(self, inner: Broker) -> None:
        self._inner = inner
        self.orders: list[Order] = []
        self._fills: dict[str, tuple[Order, float]] = {}  # order id -> (the order, the price it filled at)

    def instruments(self, exchange: str) -> list[Instrument]:
        return self._inner.instruments(exchange)

    def ltp(self, keys: Iterable[str]) -> dict[str, float]:
        return self._inner.ltp(keys)

    def quote(self, keys: Iterable[str]) -> dict[str, Quote]:
        return self._inner.quote(keys)

    def historical_data(self, token: int, from_date: date, to_date: date, interval: str = "day") -> list[Candle]:
        return self._inner.historical_data(token, from_date, to_date, interval)

    def place_order(self, order: Order) -> str:
        self.orders.append(order)
        order_id = f"PAPER-{len(self.orders):04d}"
        if order.limit_price is not None:
            price = order.limit_price
        else:
            key = f"{order.exchange}:{order.symbol}"
            price = self._inner.ltp([key]).get(key, 0.0)
        self._fills[order_id] = (order, price)
        logger.debug("Paper order %s not sent: %s", order_id, order)
        return order_id

    def order_status(self, order_id: str) -> OrderStatus:
        order, price = self._fills[order_id]
        return OrderStatus(order_id, "COMPLETE", order.quantity, 0, price)

    def cancel_order(self, order_id: str) -> None:
        logger.debug("Paper cancel %s: nothing was sent, nothing to cancel", order_id)

    def holdings(self) -> list[Holding]:
        return self._inner.holdings()

    def funds(self) -> Funds:
        return self._inner.funds()

    def profile(self) -> dict[str, Any]:
        return self._inner.profile()

    def account(self) -> str:
        return self._inner.account()
