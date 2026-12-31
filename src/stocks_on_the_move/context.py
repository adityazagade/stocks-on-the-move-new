"""The run's context: everything a run needs, assembled once by ``main()`` (ADR-008, ADR-020).

``RunContext`` carries the settings, the broker, the candle store, the clock, the
portfolio, the token cache and the artifacts sink. ``Portfolio`` is the state a
run mutates, and ``Portfolio.apply`` the one place a position changes (ADR-022);
``TradeIntent`` is what a step wants done; ``Fill`` is what the broker did with
one order (ADR-019).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from stocks_on_the_move.artifacts import Artifacts, NoArtifacts
from stocks_on_the_move.broker import Broker, Side, describe
from stocks_on_the_move.candles import CandleSource
from stocks_on_the_move.funds import fund_of
from stocks_on_the_move.indicators import Snapshot
from stocks_on_the_move.params import StrategyParams
from stocks_on_the_move.settings import Settings

if TYPE_CHECKING:
    from stocks_on_the_move.execution import Executor
    from stocks_on_the_move.outside import OutsideRecord
    from stocks_on_the_move.ownership import Ownership
    from stocks_on_the_move.parking import Parking
    from stocks_on_the_move.rules import Unplaced
    from stocks_on_the_move.universe import PriceBands, UniverseSource

logger = logging.getLogger(__name__)

# Timezone: run scheduling and the rebalance cadence in IST
IST = ZoneInfo("Asia/Kolkata")


def ist_now() -> datetime:
    """Convenience: current time in IST."""
    return datetime.now(IST)


@dataclass(frozen=True)
class Fill:
    """What the broker did with one order (ADR-019).

    ``filled`` is what the account actually gained or lost, and ``price`` the
    broker's average for it. ``filled`` below ``requested`` is a partial fill;
    zero means the order ended without a trade. ``safe_buy`` and ``safe_sell``
    return ``None`` instead when nothing was sent at all.

    ``slippage_pct`` is named only by the backtest's executor (ADR-038): the
    rate the booking takes in place of ``SLIPPAGE_PCT``. ``None``, which every
    live and every paper fill carries, books as it always has.
    """

    symbol: str
    side: Side
    order_id: str
    status: str
    requested: int
    filled: int
    price: float
    slippage_pct: float | None = None

    @property
    def partial(self) -> bool:
        return 0 < self.filled < self.requested


def filled_qty(fill: Fill | None) -> int:
    """The shares a trade attempt actually moved: zero for nothing sent and for nothing filled."""
    return 0 if fill is None else fill.filled


@dataclass(frozen=True)
class TradeIntent:
    """What a step wants done, before any order exists (ADR-022).

    ``reason`` is the step's word for it: ``exit:<rules>``, ``raise_cash``,
    ``resize``, ``new_position``, ``kill_switch``, ``unpark:<what for>`` and
    ``park`` for the units of a liquid fund (ADR-056), or ``direct`` for a
    trade outside any step. ``reference_price`` is the price the decision was made at,
    a candle close or a live last price; ``nan`` when the step had none. The
    executor decides the price the order actually goes out at.
    """

    symbol: str
    side: Side
    quantity: int
    reason: str
    reference_price: float


@dataclass
class Portfolio:
    """Positions, the cash reconstructed from the ledgers, and the names sold this run.

    ``units`` is cash held in a liquid fund, beside the positions (ADR-056).
    A step that walks the stocks reads ``positions``, and what asks for all
    that is held reads ``held``: the account's value, the comparison with
    the broker, whose a holding is, the files.
    """

    positions: dict[str, int] = field(default_factory=dict)
    cash: float = 0.0
    units: dict[str, int] = field(default_factory=dict)  # a fund of the table -> the units of it (ADR-056)
    sold: set[str] = field(default_factory=set)
    trades: list[dict[str, Any]] = field(default_factory=list)  # the rows appended to the ledger this run
    orders: list[dict[str, Any]] = field(default_factory=list)  # every order sent this run (ADR-019)
    intents: list[tuple[TradeIntent, Fill | None]] = field(default_factory=list)  # every intent and its fate
    refusals: dict[TradeIntent, str] = field(default_factory=dict)  # why an intent was not sent at all (ADR-034)
    # the sides booked for each stock on the run's date, the ledger's rows and this run's; None until asked (ADR-040)
    booked_today: dict[str, set[str]] | None = None
    # holdings the broker gave no quote for, and the last close each was valued at; None with no close (ADR-042)
    unpriced: dict[str, float | None] = field(default_factory=dict)
    # the symbols a position was carried from this run, by the symbol it has now: a trade booked today under
    # one of them is a trade of the same stock (ADR-042)
    followed: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # the holdings whose count the comparison with the broker did not bear out, or could not look at: the trim
    # leaves them alone (ADR-043). Empty where the run compares nothing
    unconfirmed: set[str] = field(default_factory=set)

    @property
    def held(self) -> dict[str, int]:
        """Everything the portfolio files have a row for: the positions and the units."""
        return {**self.positions, **self.units}

    def take(self, rows: Mapping[str, int]) -> None:
        """The rows of a portfolio file as positions and units: a fund's symbol is units, whatever the settings say."""
        self.positions = {symbol: qty for symbol, qty in rows.items() if fund_of(symbol) is None}
        self.units = {symbol: qty for symbol, qty in rows.items() if fund_of(symbol) is not None}

    def apply(self, fill: Fill, cash_delta: float, *, exit: bool = False) -> None:
        """The one place a position changes (ADR-022): by what filled, never by what was asked.

        A buy adds the filled quantity, a sell removes it and drops the position
        at zero; a position sold to zero, or any sell made as an ``exit``, marks
        the symbol sold this run. ``cash_delta`` is what the ledger booked for
        the fill. A fill of nothing changes nothing. A fill in a liquid fund
        moves its units, and marks nothing sold (ADR-056).
        """
        if fill.filled <= 0:
            return
        self.cash += cash_delta
        fund = fund_of(fill.symbol)
        moved = self.positions if fund is None else self.units
        held = moved.get(fill.symbol, 0)
        after = held + fill.filled if fill.side == "BUY" else held - fill.filled
        if after > 0:
            moved[fill.symbol] = after
        else:
            moved.pop(fill.symbol, None)
        if fund is None and fill.side == "SELL" and (exit or after <= 0):
            self.sold.add(fill.symbol)


@dataclass
class RunContext:
    """Everything a run needs, assembled once by ``main()`` (ADR-008).

    ``paper`` is the run's word that no order leaves: ``main`` sets it with
    the choice of a ``PaperBroker`` as ``broker``. It labels the trade log
    lines, and it is what excuses an order from needing its row in
    ``orders.csv`` before it is sent (ADR-042); a context that does not say
    paper needs the row. ``started`` is the moment ``main`` took as the
    run's start, the one that names its directory: the comparison with the
    broker takes "today" from it, so that a run which crosses midnight keeps
    the date it started on. ``None`` where nothing fixed one, and the date
    is then read from ``now``. ``universe`` supplies the base symbols
    the strategy may hold; ``None`` means the NSE archives with their last-good
    copy (ADR-020), per settings.
    ``artifacts`` receives every table the run writes (ADR-006); the default
    writes nothing. ``sleep`` is what the wait for a fill sleeps with (ADR-019);
    tests pass a no-op. ``snapshots`` is filled once per run by the pipeline's
    gather step (ADR-021), and ``unplaced`` by its rank step: the holdings the
    ranking does not hold, with the most-traded universe on (ADR-044);
    ``params`` overrides the parameters built from the
    settings, for a backtest's variants; ``executor`` overrides the one the
    settings imply, the broker's or the plan's (ADR-022). ``bands`` is the
    price-band lookup the entry rules read (ADR-034): ``None`` means NSE's
    daily list with its last-good copy, which ``run`` resolves once; tests
    and the backtest inject a static lookup.
    """

    settings: Settings
    broker: Broker
    candles: CandleSource
    now: Callable[[], datetime] = ist_now
    started: datetime | None = None
    paper: bool = False
    portfolio: Portfolio = field(default_factory=Portfolio)
    tokens: dict[str, int] = field(default_factory=dict)  # "EXCH:SYMBOL" -> instrument_token
    universe: UniverseSource | None = None
    artifacts: Artifacts = field(default_factory=NoArtifacts)
    sleep: Callable[[float], None] = time.sleep
    snapshots: dict[str, Snapshot] = field(default_factory=dict)  # symbol -> what the rules read (ADR-021)
    unplaced: dict[str, Unplaced] = field(default_factory=dict)  # holding -> why it is not ranked (ADR-044)
    params: StrategyParams | None = None
    executor: Executor | None = None
    bands: PriceBands | None = None  # the price bands (ADR-034); None is NSE's list, resolved by the run
    outside: OutsideRecord | None = None  # what the owner said is not the strategy's; None without a record (ADR-053)
    ownership: Ownership | None = None  # and what the run knows of whose a stock is; None where no order can leave
    parking: Parking | None = None  # the units of a liquid fund and what may be done with them; None without (ADR-056)


def strategy_params(ctx: RunContext) -> StrategyParams:
    """The run's parameters: the context's override, else the ones its settings imply."""
    return ctx.params if ctx.params is not None else StrategyParams.from_settings(ctx.settings)


def build_token_cache(ctx: RunContext) -> None:
    """Populate the context's token map from instruments("NSE") once per run."""
    for inst in ctx.broker.instruments("NSE"):
        ctx.tokens[f"NSE:{inst.tradingsymbol}"] = inst.token


def token_of(ctx: RunContext, sym: str | None = None, exch: str | None = None) -> int:
    """Resolve instrument_token for EXCH:SYMBOL (default: the regime index) from the token map."""
    sym = ctx.settings.index_symbol if sym is None else sym
    exch = ctx.settings.index_exchange if exch is None else exch
    key = f"{exch}:{sym}"
    if key in ctx.tokens:
        return ctx.tokens[key]
    # Fallback: scan the instruments of that exchange once if missing
    for inst in ctx.broker.instruments(exch):
        if inst.tradingsymbol == sym:
            ctx.tokens[key] = inst.token
            return inst.token
    raise KeyError(f"Cannot resolve instrument_token for {key}")


def take_snapshot(ctx: RunContext, sym: str, token: int | None = None) -> Snapshot:
    """The symbol's ``Snapshot``, read from the candle store once a run and kept in ``ctx.snapshots`` (ADR-021).

    A fetch or a build that throws becomes a failed snapshot with the error
    on it, and a WARNING.
    """
    if sym in ctx.snapshots:
        return ctx.snapshots[sym]
    params = strategy_params(ctx)
    try:
        known = token_of(ctx, sym, "NSE") if token is None else token
        ctx.snapshots[sym] = Snapshot.from_candles(sym, known, ctx.candles.get(known, params.history_days), params)
    except Exception as exc:
        logger.warning("%s skipped – %s", sym, describe(exc))  # never an error's text that may be Kite's
        ctx.snapshots[sym] = Snapshot.failed(sym, token or 0, exc)
    return ctx.snapshots[sym]
