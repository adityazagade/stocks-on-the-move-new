"""Replay the weekly pipeline over the candle cache, or a store of NSE's daily files, with the live rules.

Three commands behind ``python -m stocks_on_the_move.backtest``:

- ``warm``: log in once and fetch years of daily candles for the universe and
  the regime index into the same per-token cache the live run reads, plus the
  instrument list the replay needs. ``--index NAME`` fetches a further index,
  for a benchmark. ``--index-only`` fetches the indices and no share, and
  leaves every other file of the cache as it is: what ``nse_history check``
  compares a store's index with (ADR-039). Everything after this is offline.
- ``run``: walk every configured trading weekday from ``--from`` to ``--to``.
  For each run date the pipeline sees candles strictly before that date, and
  ``ReplayExecutor`` fills an intent in full at that date's open or refuses
  it: on a day with one price that moved against the order, in a name with no
  candle that day, or when the cash does not cover it. Charges are booked as
  a paper run books them, by the broker's schedule of today on every date
  unless ``CHARGE_MODEL=flat`` (ADR-040), and slippage by the name's
  turnover. The harness
  carries the positions and the trade ledger to the next date in files under
  its output directory, and marks the account at every session's close.
  ``--set NAME=VALUE`` overrides a ``StrategyParams`` field; ``--fill``,
  ``--locked``, ``--slippage`` and ``--slippage-scale`` switch each
  convention back; ``--cash`` sets the money the replay starts with;
  ``--weekdays 0,1,2,3,4`` replays each weekday under its own label and
  combines them; ``--benchmark NAME`` measures an index over the same dates.
  ``--source nse`` replays the store ``nse_history build`` made of NSE's
  daily files in place of the cache, and reads nothing of the cache: each
  run date ranks the companies that traded in the five sessions before it,
  under the names of that date, and the regime index is NSE's own. It
  refuses a range with a day that is neither a session nor a holiday unless
  ``--allow-gaps`` says to go ahead, and ``--scheme-fall`` says how far an
  open must fall for a scheme to be paid for. Its account is walked through
  every session: a holding's share count follows a split, a consolidation
  and a bonus at the open of the session it takes effect, the part of a new
  share is paid in cash, and so is what a rights issue or a demerger took
  out of the price. ``events.csv`` lists each. A holding whose company stops
  trading is written down at the close of its 60th session without a trade,
  to its last close times ``--stopped-recovery``, and written off at the
  close of the 250th, when that value enters cash; ``--write-down-after`` and
  ``--write-off-after`` move the two. One that trades again on or before the
  250th is marked at the market from that open. ``closures.csv`` lists each.
  The summary counts the holdings held through an action NSE's records did not
  establish, which ``events.csv`` lists too, and the sales that sold the new
  shares of a split or a bonus within seven sessions of it. A result's
  directory is named by its dates and its label, on either source: a command
  that would write into one that holds a result of the other source is
  refused before it writes anything.
- ``compare``: the summaries of several labelled runs side by side, with how
  each was made, and a line when they were not made the same way.

ADR-023 is the harness, ADR-038 its fills and marks, ADR-039 the store. Over
the cache the universe is today's constituents over the whole range, with no
company that has since been delisted. Over a store it is each date's own,
and until the store is validated (ADR-039, step 8) a summary's note says so:
a figure of it is quoted with that note and not without. The fill
conventions are assumptions, and the summary names the ones it was made
with: the numbers compare variants, they do not predict live returns.
"""

from __future__ import annotations

import argparse
import bisect
import csv
import dataclasses
import json
import logging
import math
import re
import statistics
from collections.abc import Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from datetime import time as dtime
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal, get_args, get_origin, get_type_hints
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from stocks_on_the_move import charges, nse_history
from stocks_on_the_move.artifacts import NoArtifacts, settings_snapshot
from stocks_on_the_move.broker import (
    Broker,
    Candle,
    Funds,
    Holding,
    Instrument,
    Order,
    OrderStatus,
    Quote,
    describe,
    traced,
)
from stocks_on_the_move.candles import before, window
from stocks_on_the_move.charges import buy_cost
from stocks_on_the_move.context import Fill, RunContext, TradeIntent, strategy_params
from stocks_on_the_move.execution import Checked, sendable
from stocks_on_the_move.indicators import numbers
from stocks_on_the_move.ledger import TRADE_COLUMNS, append_cashflow, save_state, write_portfolio
from stocks_on_the_move.logging_setup import configure_logging
from stocks_on_the_move.momentum import authenticate
from stocks_on_the_move.params import StrategyParams
from stocks_on_the_move.pipeline import run
from stocks_on_the_move.settings import Settings, SettingsError
from stocks_on_the_move.universe import NO_BANDS, NseArchives, StaticUniverse, base_symbol

logger = logging.getLogger(__name__)

IST = ZoneInfo("Asia/Kolkata")
INSTRUMENTS_FILE = "instruments-nse.csv"
CHUNK_DAYS = 1900  # Kite serves at most 2,000 days of daily candles per request
SUMMARY_NOTE = "Relative comparison only: today's constituents over the whole range (survivorship bias), no delistings."
# What a replay over a store of NSE's daily files says of itself (ADR-039): what its figures rest on, where it
# parts from the weekly run, and how a figure of it is quoted. Until the store's validation, step 8, was done
# its lead was "Not validated yet", which a summary written before 2026-12-29 still carries.
STORE_NOTE = (
    "Rests on assumptions: NSE's daily files, each run date ranking the companies that traded in the five sessions "
    "before it. A holding's share count follows a split, a consolidation and a bonus, and it is paid in cash "
    "what a rights issue or a demerger took out of its price. A share that stops trading is written down and "
    "then written off at a recovery that is an assumption, not a measurement. The summary counts the "
    "holdings held through an action that NSE's records did not establish, and events.csv lists them. A "
    "company that traded in none of those five sessions is not bought and, if held, is asked to leave, a "
    "rule the weekly run does not have. Quote a figure of this summary only with this note."
)
INSTRUMENT_COLUMNS = ["instrument_token", "tradingsymbol", "exchange", "segment", "instrument_type"]
REFUSAL_COLUMNS = ["date", "side", "symbol", "qty", "reason", "refusal", "price", "prev_close"]
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

# Slippage a side by the name's mean rupee turnover over its last 20 candles before the run date (ADR-038).
# A guess with no fill of the owner's behind it; ``orders.csv`` (ADR-019) is where the real figure will come from.
SLIPPAGE_TIERS: tuple[tuple[float, float], ...] = (
    (50e7, 0.0005),  # Rs 50 crore a day or more
    (10e7, 0.0010),  # Rs 10 crore to 50 crore
    (2e7, 0.0020),  # Rs 2 crore to 10 crore
    (50e5, 0.0040),  # Rs 50 lakh to 2 crore
)
SLIPPAGE_THIN = 0.0100  # less than Rs 50 lakh a day, or unknown
TURNOVER_SESSIONS = 20

FillAt = Literal["open", "close"]
LockedDays = Literal["refuse", "fill"]
SlippageModel = Literal["tiered", "flat"]


@dataclass(frozen=True)
class Conventions:
    """How a replay fills an order and what it charges for slippage (ADR-038). The defaults are the realistic ones.

    ``fill`` is the price of the run date an order fills at: its ``open``, the
    first price after the decision, or its ``close``. ``locked`` says what
    becomes of an order on a day with one price that moved against it:
    ``refuse``, or ``fill`` as if it had traded. ``slippage`` is ``tiered`` by
    the name's turnover or the ``flat`` ``SLIPPAGE_PCT``; ``slippage_scale``
    multiplies the tiers, for a stress run.
    """

    fill: FillAt = "open"
    locked: LockedDays = "refuse"
    slippage: SlippageModel = "tiered"
    slippage_scale: float = 1.0

    def __post_init__(self) -> None:
        if not self.slippage_scale > 0:
            raise ValueError(f"cannot scale slippage by {self.slippage_scale}: it must be above zero")
        if self.slippage == "flat" and self.slippage_scale != 1.0:
            raise ValueError("--slippage-scale multiplies the turnover tiers; it does nothing to --slippage flat")


DEFAULT_CONVENTIONS = Conventions()
OLD_CONVENTIONS = Conventions(fill="close", locked="fill", slippage="flat")  # what every replay before ADR-038 did


def slippage_rate(turnover: float | None) -> float:
    """The tier's slippage a side for a mean rupee turnover a day; the thin rate when it is unknown."""
    if turnover is None or not math.isfinite(turnover):
        return SLIPPAGE_THIN
    for floor, rate in SLIPPAGE_TIERS:
        if turnover >= floor:
            return rate
    return SLIPPAGE_THIN


def summary_note(conventions: Conventions, charged: str = "flat", caveat: str = SUMMARY_NOTE) -> str:
    """The caveat a summary carries, with the conventions and the charges it was made under (ADR-038, ADR-040)."""
    locked = (
        "an order on a one-price day that moved against it is refused, which is an assumption"
        if conventions.locked == "refuse"
        else "one-price days fill like any other"
    )
    slippage = (
        f"slippage by turnover tier, a guess, times {conventions.slippage_scale:g}"
        if conventions.slippage == "tiered"
        else "the flat SLIPPAGE_PCT on every name"
    )
    fees = (
        "flat charges"
        if charged == "flat"
        else f"the broker's charges as read on {charged.removeprefix('schedule ')}, on every date"
    )
    return f"{caveat} Fills at the run date's {conventions.fill}; {locked}; {slippage}; {fees}."


# ── the instrument list, saved once by warm-up ───────────────────────────
def instruments_path(settings: Settings) -> Path:
    return Path(settings.cache_dir) / INSTRUMENTS_FILE


def save_instruments(path: Path, instruments: Iterable[Instrument]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(INSTRUMENT_COLUMNS)
        for i in instruments:
            writer.writerow([i.token, i.tradingsymbol, i.exchange, i.segment, i.instrument_type])


def load_instruments(path: Path) -> list[Instrument]:
    with path.open(newline="") as f:
        return [
            Instrument(
                int(r["instrument_token"]), r["tradingsymbol"], r["exchange"], r["segment"], r["instrument_type"]
            )
            for r in csv.DictReader(f)
        ]


def universe_instruments(instruments: Iterable[Instrument], universe: set[str], settings: Settings) -> list[Instrument]:
    """The NSE equities whose base symbol is in the universe, plus the regime index."""
    out = [
        i
        for i in instruments
        if i.instrument_type == "EQ" and i.segment == "NSE" and base_symbol(i.tradingsymbol) in universe
    ]
    index = [
        i for i in instruments if i.tradingsymbol == settings.index_symbol and i.exchange == settings.index_exchange
    ]
    return out + index


def index_instrument(instruments: Iterable[Instrument], name: str, settings: Settings) -> Instrument | None:
    """The instrument called ``name`` on the index exchange, an index before anything else of that name."""
    named = [i for i in instruments if i.tradingsymbol == name and i.exchange == settings.index_exchange]
    return next((i for i in named if i.segment == "INDICES"), named[0] if named else None)


# ── warm-up: years of candles into the same cache the live run reads ─────
class NoIndexFetched(Exception):
    """A warm of the index alone that got nothing for an index it asked for: said, and never a warm that went well."""


def warm_cache(
    broker: Broker,
    settings: Settings,
    universe: set[str],
    *,
    history_days: int,
    today: date,
    indices: Sequence[str] = (),
    index_only: bool = False,
) -> dict[str, int]:
    """Fetch ``history_days`` of daily candles per instrument in chunks Kite accepts, merging into the cache files.

    Writes the instrument list beside them. Returns counts for the log. The
    broker paces the requests (ADR-036). The last candle asked for is the day
    before ``today``, and a row a file already holds for ``today`` or later is
    dropped: a candle for the day itself is not finished (ADR-037). ``indices``
    names further indices to fetch, for ``run --benchmark`` (ADR-038).

    ``index_only`` fetches the regime index and those ``indices``, and no share
    whatever the ``universe`` (ADR-039). It then leaves every other file of the
    cache as it is: an instrument list the cache holds is not written again,
    since a replay over the cache reads that list beside the shares' candles
    and none of those was fetched. Where the cache holds no list it writes one.
    An index's file is merged as any file is: a candle it holds for a day Kite
    answers again is replaced by Kite's, and every other row stays. Every
    index it is asked for must come. It raises ``NoIndexFetched`` when Kite's
    list lacks the regime index or one of the ``indices``, before anything is
    written, and when Kite gave no candle for one of them.
    """
    instruments = broker.instruments("NSE")
    wanted = universe_instruments(instruments, set() if index_only else universe, settings)
    unlisted = [] if wanted else [settings.index_symbol]
    for name in indices:
        extra = index_instrument(instruments, name, settings)
        if extra is None:
            logger.warning("No instrument named %r on %s; nothing fetched for it", name, settings.index_exchange)
            unlisted.append(name)
        elif extra not in wanted:
            wanted.append(extra)
    if index_only and unlisted:
        names = ", ".join(repr(name) for name in unlisted)
        raise NoIndexFetched(f"Kite's list names no {names} on {settings.index_exchange}: nothing is fetched")
    if not (index_only and instruments_path(settings).exists()):
        save_instruments(instruments_path(settings), instruments)
    start = today - timedelta(days=history_days)
    last_day = today - timedelta(days=1)
    cache_dir = Path(settings.cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    requests = 0
    unanswered: list[str] = []
    for inst in wanted:
        frames: list[pd.DataFrame] = []
        chunk_start = start
        while chunk_start <= last_day:
            chunk_end = min(chunk_start + timedelta(days=CHUNK_DAYS - 1), last_day)
            rows: list[Candle] = broker.historical_data(inst.token, chunk_start, chunk_end, "day")
            requests += 1
            if rows:
                frames.append(pd.DataFrame(rows))
            chunk_start = chunk_end + timedelta(days=1)
        if not frames:
            unanswered.append(inst.tradingsymbol)
            continue
        fresh = pd.concat(frames, ignore_index=True)
        fresh["date"] = pd.to_datetime(fresh["date"])
        path = cache_dir / f"{inst.token}.csv"
        if path.exists():
            cached = pd.read_csv(path, parse_dates=["date"])
            fresh = pd.concat([cached, fresh], ignore_index=True)
        merged = fresh.drop_duplicates(subset="date", keep="last").sort_values(by="date").reset_index(drop=True)
        before(merged, today).to_csv(path, index=False)
    if index_only and unanswered:
        raise NoIndexFetched(
            f"Kite gave no candle of {', '.join(unanswered)} from {start} to {last_day}: nothing is written for it"
        )
    return {"instruments": len(instruments), "tokens": len(wanted), "requests": requests}


# ── the replay's data: candles strictly before the run date, prices from the run date's own candle ──
Bar = tuple[float, float, float, float]  # open, high, low, close


def _empty_frame() -> pd.DataFrame:
    return pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"])


class ReplayCandles:
    """``CandleSource`` over frames loaded once from the cache; ``get`` sees only candles before ``as_of``."""

    def __init__(self, frames: dict[int, pd.DataFrame]) -> None:
        self._frames: dict[int, pd.DataFrame] = {}
        self._days: dict[int, Any] = {}
        self._closes: dict[int, dict[date, float]] = {}
        self._day_list: dict[int, list[date]] = {}  # the same days, as a list bisect can search
        self._ohlc: dict[int, Any] = {}  # one row a candle: open, high, low, close
        self._turnover: dict[int, Any] = {}  # close times volume, candle by candle
        for token, frame in frames.items():
            if frame.empty:
                continue
            frame = frame.sort_values(by="date").reset_index(drop=True)
            days = pd.to_datetime(frame["date"], utc=True).dt.tz_convert("Asia/Kolkata").dt.date
            self._frames[token] = frame
            self._days[token] = days.to_numpy()
            self._closes[token] = dict(zip(days, frame["close"].astype(float), strict=True))
            self._day_list[token] = days.tolist()
            self._ohlc[token] = frame[["open", "high", "low", "close"]].to_numpy(dtype=float, copy=True)
            self._turnover[token] = numbers(frame["close"]) * numbers(frame["volume"])  # nan where one is no number
        self.as_of: date | None = None

    @classmethod
    def load(cls, cache_dir: Path, tokens: Iterable[int]) -> ReplayCandles:
        frames = {}
        for token in tokens:
            path = Path(cache_dir) / f"{token}.csv"
            if path.exists():
                frames[token] = pd.read_csv(path, parse_dates=["date"])
        return cls(frames)

    @property
    def tokens(self) -> set[int]:
        return set(self._frames)

    def get(self, token: int, days: int, *, must_answer: bool = False) -> pd.DataFrame:
        """``must_answer`` means nothing here: a replay asks nobody, so there is no answer to be missing (ADR-041)."""
        frame = self._frames.get(token)
        if frame is None or self.as_of is None:
            return _empty_frame()
        start_d, end_d = window(days, self.as_of - timedelta(days=1))
        day = self._days[token]
        mask = (day >= start_d) & (day <= end_d)
        return frame[mask].reset_index(drop=True)

    def close_on(self, token: int, day: date) -> float | None:
        return self._closes.get(token, {}).get(day)

    def bar_on(self, token: int, day: date) -> Bar | None:
        """The day's open, high, low and close; ``None`` when the name has no candle that day."""
        days = self._day_list.get(token, [])
        pos = bisect.bisect_right(days, day)
        if not pos or days[pos - 1] != day:
            return None
        open_, high, low, close = self._ohlc[token][pos - 1].tolist()
        return open_, high, low, close

    def close_before(self, token: int, day: date) -> float | None:
        """The close of the name's last candle before ``day``: the previous close, and the last price it traded at."""
        pos = bisect.bisect_left(self._day_list.get(token, []), day)
        return float(self._ohlc[token][pos - 1, 3]) if pos else None

    def mark_price(self, token: int, day: date) -> float | None:
        """The close on ``day``, or the last close before it when the name did not trade that day (ADR-038)."""
        pos = bisect.bisect_right(self._day_list.get(token, []), day)
        return float(self._ohlc[token][pos - 1, 3]) if pos else None

    def turnover_before(self, token: int, day: date, sessions: int = TURNOVER_SESSIONS) -> float | None:
        """Mean rupees traded a day over the name's last ``sessions`` candles before ``day``; ``None`` with none."""
        pos = bisect.bisect_left(self._day_list.get(token, []), day)
        return float(self._turnover[token][max(0, pos - sessions) : pos].mean()) if pos else None

    def trading_days(self, token: int) -> list[date]:
        return sorted(self._closes.get(token, {}))

    def from_open(self, token: int, day: date) -> bool:
        """The cache's candles come adjusted: no factor of a day is read from that day's open."""
        return False


# ── the same, read from a store built of NSE's daily files (ADR-039) ─────
INDEX_TOKEN = -1  # the NIFTY 50 of a store: a company's id is 1 or more, and 0 is the pipeline's "no token"
STORE_INDEX = "NIFTY 50"  # the one index a store holds, as Kite names it
RANKED_WITHIN = 5  # a company is ranked on a date when it traded in this many sessions before it
CANDLE_COLUMNS = ["date", "open", "high", "low", "close", "volume"]


def _frame(rows: Sequence[tuple[date, float, float, float, float, float]]) -> pd.DataFrame:
    """Candles as a file of the cache gives them: a row a day, dated at that day's midnight in India."""
    if not rows:
        return _empty_frame()
    days, *prices = zip(*rows, strict=True)
    frame = pd.DataFrame(dict(zip(CANDLE_COLUMNS[1:], prices, strict=True)), dtype=float)
    frame.insert(0, "date", pd.DatetimeIndex(np.array(days, dtype="datetime64[D]")).tz_localize("Asia/Kolkata"))
    return frame


class StoreCandles:
    """What ``ReplayCandles`` gives, read from a store of NSE's daily files as of each date asked (ADR-039).

    A token is a company's id, and ``INDEX_TOKEN`` is the NIFTY 50. Every
    answer is the store's own as of the date it is asked for, and nothing is
    kept between two questions: no candle, link or action of a later day can
    be in one. No price is multiplied here. ``get`` and ``close_before`` read
    the store's candles on that date's share basis; the bar, the mark and the
    turnover read them as printed ("Prices as of the replay date").

    A company a link has taken into another is read as that other from the
    link's date: a holding follows its company. One that had not traded by
    the date is not held, which is what a store that ends on it would say.
    """

    def __init__(self, store: nse_history.Store) -> None:
        self.store = store
        self.as_of: date | None = None

    def _company(self, token: int, day: date) -> int:
        """The company a token is on a day: itself, or the one a link has taken it into by then."""
        company = self.store.heir(token, day)
        if not self.store.printed(company, day, last=1):
            raise nse_history.NotHeld(f"company {token} has not traded by {day}")
        return company

    def get(self, token: int, days: int, *, must_answer: bool = False) -> pd.DataFrame:
        """The candles of the window before ``as_of``, on ``as_of``'s share basis. ``must_answer`` means nothing."""
        if self.as_of is None:
            return _empty_frame()
        start_d, end_d = window(days, self.as_of - timedelta(days=1))
        if token == INDEX_TOKEN:
            index = self.store.index(self.as_of)
            return _frame([(d, r.open, r.high, r.low, r.close, 0.0) for d, r in index if start_d <= d <= end_d])
        candles = self.store.candles(self._company(token, self.as_of), self.as_of, since=start_d)
        return _frame([(c.day, c.open, c.high, c.low, c.close, c.volume) for c in candles if c.day <= end_d])

    def bar_on(self, token: int, day: date) -> Bar | None:
        """The day's open, high, low and close as printed; ``None`` when the name has no candle that day."""
        if token == INDEX_TOKEN:
            index = self.store.index(day)
            if not index or index[-1][0] != day:
                return None
            row = index[-1][1]
            return row.open, row.high, row.low, row.close
        found = self.store.printed(self._company(token, day), day, since=day)
        return (found[0].open, found[0].high, found[0].low, found[0].close) if found else None

    def close_on(self, token: int, day: date) -> float | None:
        bar = self.bar_on(token, day)
        return None if bar is None else bar[3]

    def close_before(self, token: int, day: date) -> float | None:
        """The close of the name's last candle before ``day``, on ``day``'s share basis: its previous close."""
        if token == INDEX_TOKEN:
            earlier = [row.close for on, row in self.store.index(day)[-2:] if on < day]
        else:
            earlier = [c.close for c in self.store.candles(self._company(token, day), day, last=2) if c.day < day]
        return earlier[-1] if earlier else None

    def mark_price(self, token: int, day: date) -> float | None:
        """The close on ``day`` as printed, or the last one before it when the name did not trade that day."""
        if token == INDEX_TOKEN:
            index = self.store.index(day)
            return index[-1][1].close if index else None
        return self.store.printed(self._company(token, day), day, last=1)[-1].close

    def turnover_before(self, token: int, day: date, sessions: int = TURNOVER_SESSIONS) -> float | None:
        """Mean rupees traded a day over the name's last ``sessions`` candles before ``day``, as printed."""
        rows = self.store.printed(self._company(token, day), day, last=sessions + 1)
        traded = [c.close * c.volume for c in rows if c.day < day][-sessions:]
        return float(np.array(traded).mean()) if traded else None

    def from_open(self, token: int, day: date) -> bool:
        """Whether a factor that takes effect on the day was read from the day's own open: a scheme that is paid for.

        The previous close on the day's basis is then that open by construction, and says nothing of
        which way the day moved ("Prices as of the replay date").
        """
        if token == INDEX_TOKEN:
            return False
        made = self.store.applied(self._company(token, day), day)
        return any(one.session == day and one.scheme != 1.0 for one in made)

    def trading_days(self, token: int) -> list[date]:
        """The store's sessions. Only the index is asked for its days: a company's are read as of a date."""
        if token != INDEX_TOKEN:
            raise ValueError("only the regime index of a store is asked for its trading days")
        return self.store.sessions(self.store.last)


Candles = ReplayCandles | StoreCandles  # what a replay reads: the Kite cache, or a store of NSE's daily files


def listed_name(symbol: str, series: str) -> str:
    """A symbol and its series as Kite's list names an instrument: the series after a hyphen, unless it is EQ."""
    if base_symbol(symbol) != symbol:
        raise ValueError(
            f"the symbol {symbol} cannot name an instrument: it ends as a series does, or is not in capitals"
        )
    return symbol if series == "EQ" else f"{symbol}-{series}"


@dataclass(frozen=True)
class Listed:
    """What a run date may trade under ``--source nse`` (ADR-039, "The replay")."""

    instruments: tuple[Instrument, ...]  # each company that is ranked, each one held, and the regime index
    universe: frozenset[str]  # the symbols of the ranked ones


def listed_on(store: nse_history.Store, settings: Settings, day: date, held: Iterable[int] = ()) -> Listed:
    """The instruments of a run date: each company that traded in the five sessions before it, and each one held.

    A company is named by the symbol and series of its row of that date, or
    of its last session when it does not trade on it. Only those that traded
    in the five sessions before the date are ranked. A holding outside them
    still has its instrument, under the company it has become, so that it is
    quoted and marked. The rules know a share by its symbol: two instruments
    of one date under one symbol stop the replay.
    """
    sessions = store.sessions(day)
    upto = len(sessions) - (1 if sessions and sessions[-1] == day else 0)
    before = sessions[max(0, upto - RANKED_WITHIN) : upto]
    listings = store.companies(day)
    wanted: dict[int, bool] = {}  # each company to list, and whether it is ranked
    for company, listing in listings.items():
        if not before or listing.last < before[0]:
            continue
        if listing.last < day:
            wanted[company] = True
        else:  # it trades on the date itself: the candle before that one says
            earlier = store.printed(company, day, last=2)[:-1]
            if earlier and earlier[0].day >= before[0]:
                wanted[company] = True
    for token in held:
        company = store.heir(token, day)
        if company not in listings:
            raise nse_history.NotHeld(f"company {token} has not traded by {day}")
        wanted.setdefault(company, False)
    instruments: list[Instrument] = []
    named: dict[str, int] = {}
    for company in sorted(wanted):
        listing = listings[company]
        other = named.setdefault(listing.symbol, company)
        if other != company:
            raise ValueError(
                f"on {day} the companies {other} and {company} of the store both go by {listing.symbol}: "
                "a replay cannot tell their shares apart"
            )
        instruments.append(Instrument(company, listed_name(listing.symbol, listing.series), "NSE", "NSE", "EQ"))
    instruments.append(store_index(settings))
    return Listed(tuple(instruments), frozenset(listings[company].symbol for company in wanted if wanted[company]))


def store_index(settings: Settings) -> Instrument:
    """The regime index of a store, under the name the settings give it: NSE's own NIFTY 50 (ADR-039)."""
    return Instrument(INDEX_TOKEN, settings.index_symbol, settings.index_exchange, "INDICES", "EQ")


def named_holdings(store: nse_history.Store, listed: Listed, held: Mapping[int, int], day: date) -> dict[str, int]:
    """The shares held of each company, under the names of a run date: what its portfolio file holds.

    A holding follows its company through a rename, a change of series and
    a link, as the shares in a demat account do (ADR-039, "The replay").
    ``listed`` is that date's, made with these holdings. Two holdings that a
    link has made one company are one holding of both counts.
    """
    name = {i.token: i.tradingsymbol for i in listed.instruments}
    positions: dict[str, int] = {}
    for company, qty in held.items():
        now = name[store.heir(company, day)]
        positions[now] = positions.get(now, 0) + qty
    return positions


def companies_held(listed: Listed, positions: Mapping[str, int]) -> dict[int, int]:
    """The portfolio a run date left, by company: a name is only that date's, and the next may know another."""
    company = {i.tradingsymbol: i.token for i in listed.instruments if i.token != INDEX_TOKEN}
    unknown = sorted(set(positions) - set(company))
    if unknown:
        raise ValueError(f"the replay holds {', '.join(unknown)}, which no instrument of its run date names")
    return {company[name]: qty for name, qty in positions.items()}


class ReplayBroker:
    """A read-only ``Broker`` over the replay's candles (ADR-038). It never sends an order.

    A name is quoted at the run date's open, the first price after the
    decision, or at its close when ``fill`` says so. A name with no candle on
    the run date is quoted at its last close before it, so that a holding
    keeps its value in the equity a size is a fraction of; ``ReplayExecutor``
    refuses an order in it, since nothing traded that day to fill it. Over a
    store, a holding that has been written down is quoted at that close times
    ``written_down``'s factor for it, as its marks are (ADR-039).
    """

    def __init__(
        self,
        instruments: Sequence[Instrument],
        candles: Candles,
        fill: FillAt = "open",
        written_down: Mapping[int, float] | None = None,
    ) -> None:
        self._instruments = list(instruments)
        self._candles = candles
        self._token_of = {f"{i.exchange}:{i.tradingsymbol}": i.token for i in instruments}
        self._fill = fill
        # by token, which over a store is the company: what the last close of a holding written down is times
        self._written_down = dict(written_down or {})
        self.as_of: date | None = None

    def instruments(self, exchange: str) -> list[Instrument]:
        return [i for i in self._instruments if i.exchange == exchange]

    def ltp(self, keys: Iterable[str]) -> dict[str, float]:
        out: dict[str, float] = {}
        if self.as_of is None:
            return out
        for key in keys:
            token = self._token_of.get(key)
            if token is None:
                continue
            bar = self._candles.bar_on(token, self.as_of)
            if bar is not None:
                price = bar[0 if self._fill == "open" else 3]
            else:
                price = self._candles.close_before(token, self.as_of)
                if price is not None:
                    price *= self._written_down.get(token, 1.0)
            if price is not None:
                out[key] = price
        return out

    # -- what the replay's executor and its marks read, by symbol ------------
    def _token(self, symbol: str) -> int | None:
        return self._token_of.get(f"NSE:{symbol}")

    def price(self, symbol: str) -> float | None:
        """The name's quote on the run date, as ``ltp`` gives it."""
        return self.ltp([f"NSE:{symbol}"]).get(f"NSE:{symbol}")

    def bar(self, symbol: str) -> Bar | None:
        """The run date's candle of the name; ``None`` when it did not trade that day."""
        token = self._token(symbol)
        return self._candles.bar_on(token, self.as_of) if token is not None and self.as_of is not None else None

    def prev_close(self, symbol: str) -> float | None:
        token = self._token(symbol)
        return self._candles.close_before(token, self.as_of) if token is not None and self.as_of is not None else None

    def from_open(self, symbol: str) -> bool:
        """Whether the name's previous close of the run date was made from the run date's own open (ADR-039)."""
        token = self._token(symbol)
        return token is not None and self.as_of is not None and self._candles.from_open(token, self.as_of)

    def turnover(self, symbol: str) -> float | None:
        token = self._token(symbol)
        return (
            self._candles.turnover_before(token, self.as_of) if token is not None and self.as_of is not None else None
        )

    def values(self, positions: Mapping[str, int], day: date) -> dict[str, float]:
        """Each holding at ``day``'s close; a name with no candle that day at its last close (ADR-038)."""
        out: dict[str, float] = {}
        for symbol, qty in positions.items():
            token = self._token(symbol)
            price = self._candles.mark_price(token, day) if token is not None else None
            out[symbol] = qty * (price or 0.0)
        return out

    def mark(self, positions: Mapping[str, int]) -> float:
        """The holdings at the run date's close."""
        return float(sum(self.values(positions, self.as_of).values())) if self.as_of is not None else 0.0

    def quote(self, keys: Iterable[str]) -> dict[str, Quote]:
        return {key: Quote(price, price, price) for key, price in self.ltp(keys).items()}

    def historical_data(self, token: int, from_date: date, to_date: date, interval: str = "day") -> list[Candle]:
        return []  # the replay never fetches; a symbol missing from the cache is simply short of history

    def place_order(self, order: Order) -> str:
        raise RuntimeError("the replay sends no orders; every intent goes through ReplayExecutor")

    def order_status(self, order_id: str) -> OrderStatus:
        raise RuntimeError("the replay sends no orders")

    def cancel_order(self, order_id: str) -> None:
        raise RuntimeError("the replay sends no orders")

    def holdings(self) -> list[Holding]:
        raise RuntimeError("the replay has no account to compare with (ADR-042)")

    def funds(self) -> Funds:
        raise RuntimeError("the replay has no account to compare with (ADR-042)")

    def profile(self) -> dict[str, Any]:
        return {"user_id": "REPLAY"}

    def account(self) -> str:
        return ""  # a replay has none, and asks for no record of what else is in it (ADR-053)


# ── run dates ────────────────────────────────────────────────────────────
class ReplayExecutor:
    """Fills an intent in full at the replay's quote, or refuses it and says why (ADR-038). Sends nothing.

    A name with no candle on the run date is refused first, as ``no_price``,
    since its quote is only its last close and says nothing of the day. Then
    come the live sendability checks, as in a plan, the trailing stop of a buy
    among them (ADR-046). After those, an order on a day with one price is
    refused as ``locked`` when that price is above the previous close for a
    buy or below it for a sell, unless the conventions fill such days. Where
    that close was made from the day's own open, as a scheme's factor is, the
    one price shows no direction and both sides are refused (ADR-039). A
    buy is refused as ``no_cash`` when the cash does not cover it with the
    slippage it will be booked at. That test stands in for the live one,
    which counts the flat ``SLIPPAGE_PCT``. The fill names the rate, and the
    booking takes it in place of ``SLIPPAGE_PCT``.

    ``unsettled`` is the cash the harness credited at this session's open
    (ADR-039, "What a holder receives"). It is in the run's cash, and so in
    its equity. Nothing was sold that morning to produce it, so a buy the
    cash covers only with it is refused as ``unsettled``.
    """

    def __init__(self, ctx: RunContext, broker: ReplayBroker, conventions: Conventions, unsettled: float = 0.0) -> None:
        self._ctx = ctx
        self._broker = broker
        self._conventions = conventions
        self._unsettled = unsettled

    def slippage(self, symbol: str) -> float:
        """The rate a fill in the name is booked at: its turnover's tier, scaled, or the flat setting."""
        if self._conventions.slippage == "flat":
            return self._ctx.settings.slippage_pct
        return slippage_rate(self._broker.turnover(symbol)) * self._conventions.slippage_scale

    def execute(self, intent: TradeIntent, checked: Checked | None = None) -> Fill | None:
        ctx = self._ctx
        pf = ctx.portfolio
        bar = self._broker.bar(intent.symbol)
        if bar is None:  # quoted at its last close for the mark: nothing traded on the run date to fill an order
            pf.refusals[intent] = "min_shares" if intent.quantity < strategy_params(ctx).min_shares else "no_price"
            if pf.refusals[intent] == "no_price":
                logger.warning("No price for %s; %s x%d skipped", intent.symbol, intent.side, intent.quantity)
            return None
        answer = sendable(ctx, intent) if checked is None else checked  # a replay parks nothing: always the first
        if answer == "no_cash":  # the live test, at the flat SLIPPAGE_PCT: what the booking takes decides below
            quote = self._broker.price(intent.symbol)
            answer = (quote, "MARKET") if quote else "no_price"
        if isinstance(answer, str):
            pf.refusals[intent] = answer
            return None
        price, _ = answer
        prev = self._broker.prev_close(intent.symbol)
        if self._conventions.locked == "refuse" and bar[1] == bar[2]:
            if self._broker.from_open(intent.symbol):  # the previous close is this open by construction
                against = True
            else:
                against = prev is not None and (bar[1] > prev if intent.side == "BUY" else bar[2] < prev)
            if against:  # one price all day, and nobody on the other side of it
                pf.refusals[intent] = "locked"
                return None
        rate = self.slippage(intent.symbol)
        if intent.side == "BUY":
            need = buy_cost(ctx.settings, price, intent.quantity, rate)
            if need > pf.cash + 1e-6:  # the amount the booking will take, slippage included
                pf.refusals[intent] = "no_cash"
                return None
            if need > pf.cash - self._unsettled + 1e-6:  # covered only by cash that cannot be spent until tomorrow
                pf.refusals[intent] = "unsettled"
                return None
        order_id = f"REPLAY-{len(pf.intents) + 1:04d}"
        return Fill(intent.symbol, intent.side, order_id, "REPLAYED", intent.quantity, intent.quantity, price, rate)


def first_feasible_date(index_days: Sequence[date], params: StrategyParams) -> date | None:
    """The earliest run date the regime can be judged on: the day of the index's ``regime_ma_period + 1``-th candle.

    A run date sees candles strictly before it, so it needs that many behind it.
    ``None`` when the cache holds too few.
    """
    need = params.regime_ma_period
    return index_days[need] if len(index_days) > need else None


def run_dates(trading_days: Sequence[date], start: date, end: date, weekday: int) -> list[date]:
    """Every ``weekday`` from ``start`` to ``end``, each moved to the next trading day in its week when it has none.

    A week with no trading day left after the weekday is skipped rather than run
    on the following Monday next to that week's own run.
    """
    days = sorted(set(trading_days))
    out: list[date] = []
    d = start
    while d.weekday() != weekday:
        d += timedelta(days=1)
    while d <= end:
        pos = bisect.bisect_left(days, d)
        week_end = d + timedelta(days=6 - d.weekday())
        if pos < len(days) and days[pos] <= min(week_end, end):
            out.append(days[pos])
        d += timedelta(days=7)
    return out


# ── parameter overrides ─────────────────────────────────────────────────
def parse_overrides(pairs: Iterable[str], base: StrategyParams) -> StrategyParams:
    """``NAME=VALUE`` pairs applied to a parameter set, typed by the field they name."""
    hints = get_type_hints(StrategyParams)
    updates: dict[str, Any] = {}
    for pair in pairs:
        name, sep, raw = pair.partition("=")
        if not sep or name not in hints:
            raise ValueError(f"cannot set {pair!r}: choose one of {', '.join(sorted(hints))} as NAME=VALUE")
        kind = hints[name]
        if get_origin(kind) is Literal:
            if raw not in get_args(kind):
                raise ValueError(f"cannot set {name}={raw!r}: choose one of {', '.join(map(str, get_args(kind)))}")
            updates[name] = raw
            continue
        try:
            updates[name] = int(raw) if kind is int else float(raw)
        except ValueError as exc:
            raise ValueError(f"cannot set {name}={raw!r}: expected {kind.__name__}") from exc
    return dataclasses.replace(base, **updates)


# ── the simulation ───────────────────────────────────────────────────────
@dataclass(frozen=True)
class WeekResult:
    date: date
    cash: float
    market_value: float
    equity: float
    positions: int
    exposure: float
    bull: bool | None
    ranked: int | None
    exits: int
    buys: int
    resize_performed: bool | None


@dataclass(frozen=True)
class DayMark:
    """The account at one session's close (ADR-038). ``top`` is its largest holding, ``top_share`` that one's part."""

    date: date
    cash: float
    market_value: float
    equity: float
    positions: int
    exposure: float
    top: str | None = None
    top_share: float = 0.0


EQUITY_COLUMNS = ["date", "cash", "market_value", "equity", "positions", "exposure"]


def mark_of(day: date, values: Sequence[tuple[str, float]], cash: float) -> DayMark:
    """The account at a session's close: each holding's name and value there, and the cash."""
    market_value = float(sum(value for _, value in values))
    equity = cash + market_value
    top, most = max(values, key=lambda held: held[1], default=(None, 0.0))
    return DayMark(
        date=day,
        cash=cash,
        market_value=market_value,
        equity=equity,
        positions=len(values),
        exposure=market_value / equity if equity > 0 else 0.0,
        top=top,
        top_share=most / equity if top is not None and equity > 0 else 0.0,
    )


def day_marks(broker: ReplayBroker, positions: Mapping[str, int], cash: float, days: Iterable[date]) -> list[DayMark]:
    """The account at the close of each of ``days``, holding ``positions`` and ``cash`` throughout (ADR-038)."""
    return [mark_of(day, list(broker.values(positions, day).items()), cash) for day in days]


# ── the account between two runs, over a store (ADR-039) ─────────────────
EVENT_COLUMNS = ["date", "symbol", "kind", "shares_before", "shares_after", "cash", "last_close", "factor"]


@dataclass(frozen=True)
class Event:
    """One change the harness made to a replay's account at a session's open (ADR-039).

    ``count`` is a new share count: the shares held at the last close, divided
    by the count factor and rounded down. ``fraction`` is the cash for the old
    shares that made no whole new one, at that close. For both, ``factor`` is
    what the shares were divided by and ``last_close`` the close they were
    held at, as printed.

    ``rights`` and ``scheme`` are cash on each share of the new count: what a
    rights issue, or a demerger, took out of the price. Their ``factor`` is
    what the price was multiplied by, and their ``last_close`` the close it
    was taken on: the last close after the factors before it, the count
    first and then the rights. The cash is the shares times that close times
    what the factor left out, so a row can be checked from itself.

    ``unresolved:`` and a status, ``unresolved:rise``, ``late`` and ``unread``
    change nothing: each is a holding held into a session on which its price
    took in something no record established ("A result says what it was made
    from"). The shares are those of the close before that session,
    ``last_close`` is that close and ``factor`` the open over it, as printed:
    how much of it the action made is not known. For a rise ``factor`` is
    the scheme's own ratio, after what was applied. The row is dated when
    the replay could know of it, which for a record that came after its
    session is the day it came.

    The company is named as its session names it, never by its id, which is
    a store's own.
    """

    date: date
    symbol: str
    kind: str
    shares_before: int
    shares_after: int
    cash: float
    last_close: float
    factor: str


def carried(store: nse_history.Store, held: Mapping[int, int], day: date) -> dict[int, int]:
    """The holdings under the companies that carry them on a session: a link makes two of them one (ADR-039).

    Each comes with its own count. From the link's date the store reads the two as one company, on
    one share basis: every action of either that took effect after a candle scales it. So the count
    a holding brings is right only when no action took effect after the holding's own last candle
    and before this session. A company's own action cannot, since it takes effect on a session the
    company trades on; one of the company a link joins it to can. The replay stops there, since it
    cannot say how many shares the holding became, or what cash it was due: the action may be a split
    or a bonus, a rights issue, or a scheme that is paid for. An action of this session is applied
    to the sum.
    """
    now: dict[int, int] = {}
    for company, qty in held.items():
        heir = store.heir(company, day)
        # every session is walked, so on the session before this one the holding was under its own company
        last = store.printed(company, store.sessions(day)[-2], last=1)[-1]
        missed = [made.session for made in store.applied(heir, day) if last.day < made.session < day]
        if missed:
            raise ValueError(
                f"on {day} a link has made {listed_name(last.symbol, last.series)} one company with another, "
                f"which has had an action on {missed[0]}, after the holding last traded on {last.day}: "
                "the replay cannot say how many shares the holding became, or what cash it was due"
            )
        now[heir] = now.get(heir, 0) + qty
    return now


def opened(store: nse_history.Store, held: Mapping[int, int], day: date) -> tuple[dict[int, int], list[Event]]:
    """The holdings at a session's open, and what the actions that take effect on it made of them.

    "What a holder receives" (ADR-039). The count first: the shares held at the last close before
    the session are divided by the session's count factors and rounded down, and the old shares
    that make no whole new one are paid for in cash at that close. A holding that makes no whole
    share goes, paid for in full. Then cash on each share of the new count, in the order the factors
    are taken: what the rights factor leaves out of the close as the count left it, then what the
    scheme factor leaves out of the rest. Nothing here reads the session's own candle but that the
    company trades on it; a scheme's factor was read from its open when the store was built.
    """
    now = carried(store, held, day)
    events: list[Event] = []
    for company, qty in list(now.items()):
        last = store.printed(company, day, last=2)
        if len(last) < 2 or last[-1].day != day:
            continue  # an action takes effect on a session its company trades on, and on no other
        made = [one for one in store.applied(company, day) if one.session == day]
        if not made:
            continue
        count = math.prod((one.count for one in made), start=Fraction(1))
        close, name = last[-2].close, listed_name(last[-1].symbol, last[-1].series)
        after = qty
        if count != 1:
            after = math.floor(qty / count)
            events.append(Event(day, name, "count", qty, after, 0.0, close, str(count)))
            cash = round(float(qty - after * count) * close, 2)  # the old shares left over, at the close held at
            if cash > 0:
                events.append(Event(day, name, "fraction", after, after, cash, close, str(count)))
        basis = close * float(count)  # the last close on the new count's basis
        for kind, factor in (
            ("rights", math.prod(one.rights for one in made)),
            ("scheme", math.prod(one.scheme for one in made)),
        ):
            cash = round(after * basis * (1 - factor), 2)
            if cash > 0:
                events.append(Event(day, name, kind, after, after, cash, basis, str(factor)))
            basis *= factor
        if after:
            now[company] = after
        else:
            del now[company]
    return now, events


def credit(ledger: Path, events: Iterable[Event]) -> float:
    """Write each event's cash into the replay's cash ledger, its note naming the event, and give the sum.

    Never into the trades ledger: it is no sale, so it draws no charge and bars no purchase (ADR-040,
    ADR-048). The next run rebuilds its cash from the two ledgers, as every run does.
    """
    total = 0.0
    for event in events:
        if event.cash:
            append_cashflow(str(ledger), event.date, event.cash, f"{event.kind}:{event.symbol}")
            total += event.cash
    return total


def left_kind(what: str) -> str:
    """How ``events.csv`` names what the records left in a price: a late or unread record, or an unresolved action."""
    return what if what in ("late", "unread") else f"unresolved:{what}"


def unestablished(
    store: nse_history.Store, was: Mapping[int, int], opens: Mapping[date, Mapping[int, int]], day: date
) -> list[Event]:
    """The holdings held through what no record established, as a replay comes to know of each (ADR-039).

    "A summary counts what the rules left in the price". A holding counts when it was held into
    the session: one sold that morning does, one bought that morning does not. ``opens`` is what
    each session so far opened with, this one among them: the shares held at the close before it,
    under the companies that carry them on it. ``was`` is the holdings of the close before this
    one as they were then. A holding that a link carries today into another company counts for
    each such thing of that company since the holding's own last candle: the replay goes on with
    the count it has, and cannot say it is the right one.
    """
    rows = []

    def row(one: nse_history.Left, named: nse_history.Candle, qty: int) -> Event:
        name = listed_name(named.symbol, named.series)
        return Event(day, name, left_kind(one.what), qty, qty, 0.0, one.close, str(round(one.ratio, 6)))

    for one in store.learned(day):
        company = store.heir(one.company, one.session)
        qty = opens.get(one.session, {}).get(company, 0)
        if qty:
            rows.append(row(one, store.printed(company, one.session, last=1)[-1], qty))
    upto = store.sessions(day)
    for company, qty in was.items():
        last = store.printed(company, upto[-2], last=1)[-1]  # its own last candle, as the close before this open had it
        heir = store.heir(company, day)
        between = [one for one in store.left(heir, day) if last.day < one.session < day]
        if between:  # as ``carried`` asks of what was applied: only a link puts another's action after its last candle
            now = store.printed(heir, day, last=1)[-1]
            rows.extend(row(one, now, qty) for one in between)
    return rows


NEW_SHARES_WITHIN = 7  # sessions after a split or a bonus in which a sale of the new shares is counted


@dataclass
class NewShares:
    """The shares of a split or a bonus that a replay sells before a holder would have them (ADR-039).

    "And that new shares can be sold at once. They cannot." From the session a count rises, and
    for seven sessions after it, a holder can deliver the count held before it, what was bought
    since, less what was sold since. ``sold`` holds, for each sale that went beyond that, the value
    of the shares beyond it at the sale's price.
    """

    within: int = NEW_SHARES_WITHIN
    sold: list[float] = field(default_factory=list)
    _since: dict[int, tuple[int, int]] = field(default_factory=dict)  # company: the session, what can be delivered

    def raised(self, session: int, company: int, old: int) -> None:
        """A split or a bonus raised a company's count from ``old`` at the open of a session of this number.

        A second rise inside the seven sessions starts them again from the whole count before it,
        the first rise's new shares among them: that counts too little.
        """
        self._since[company] = (session, old)

    def traded(self, session: int, company: int, side: str, qty: int, price: float) -> None:
        """A fill of a run date."""
        since, can = self._since.get(company, (session, 0))
        if company not in self._since or session - since > self.within:
            self._since.pop(company, None)
            return
        if side == "BUY":
            self._since[company] = (since, can + qty)
            return
        if qty > can:
            self.sold.append((qty - can) * price)
        self._since[company] = (since, max(0, can - qty))


def new_shares(before: Mapping[int, int], now: Mapping[int, int]) -> dict[int, int]:
    """The companies whose count a split or a bonus raised at a session's open, each with the count before it.

    ``before`` is the holdings of the close before, under the companies that carry them at this open,
    and ``now`` what ``opened`` made of them.
    """
    return {company: before[company] for company, qty in now.items() if qty > before[company]}


def counted_at_open(
    store: nse_history.Store,
    was: Mapping[int, int],
    held: Mapping[int, int],
    day: date,
    opens: dict[date, dict[int, int]],
    fresh: NewShares,
    number: Mapping[date, int],
) -> list[Event]:
    """What a session's open gives a summary to count, once ``opened`` has made ``held`` of ``was``.

    The new shares of a split or a bonus go to ``fresh`` under the session's number, and what this
    session opened with to ``opens``. The rows are the holdings held through what no record established.
    """
    opens[day] = carried(store, was, day)
    for company, old in new_shares(opens[day], held).items():
        fresh.raised(number[day], company, old)
    return unestablished(store, was, opens, day)


def fills_by_company(listed: Listed, trades: Iterable[Mapping[str, Any]]) -> list[tuple[int, str, int, float]]:
    """The fills of a run date, each as its company, its side, its shares and its price."""
    company = {i.tradingsymbol: i.token for i in listed.instruments}
    return [(company[row["symbol"]], str(row["side"]), int(row["qty"]), float(row["price"])) for row in trades]


@dataclass(frozen=True)
class Stopped:
    """What a replay over a store does with a holding whose company stops trading (ADR-039).

    Both thresholds count the sessions that have passed without a trade since the company's last
    candle, and both act at a close. At the close of ``write_down_after`` the holding is marked at its
    last close times ``recovery``: it stays in the portfolio, no cash moves, and it is marked at the
    market again from the session it next trades on. At the close of ``write_off_after`` it leaves the
    portfolio for good and that value enters cash. The recovery is an assumption: 0 and 1 bound it.
    """

    recovery: float = 0.5
    write_down_after: int = 60
    write_off_after: int = 250

    def __post_init__(self) -> None:
        if not 0 <= self.recovery <= 1:
            raise ValueError(f"a stopped holding recovers from 0 to 1 of its last close, not {self.recovery}")
        if not 1 <= self.write_down_after < self.write_off_after:
            raise ValueError(
                f"a stopped holding is written down after one session or more and written off after more than "
                f"that: not after {self.write_down_after} and {self.write_off_after}"
            )


DEFAULT_STOPPED = Stopped()
CLOSURE_COLUMNS = ["date", "symbol", "kind", "shares", "last_session", "last_close", "sessions", "price", "cash"]


@dataclass(frozen=True)
class Closure:
    """What the replay booked for a holding whose company stopped trading: a row of ``closures.csv``.

    ``write_down`` is at the close of a session: from there the holding is marked at ``price``, its
    last close times the recovery. It is still held, and ``cash`` is nought. ``return`` is at the
    open of a session on which a holding that was written down is no longer one: its company trades
    again, or a link has made it one with a company that has traded since. The write-down is over,
    and ``price`` is what a share is quoted at that morning, as printed: its open, or the last
    close of the company it has become. An action that waited inside the halt takes effect at that
    open and has its own row in ``events.csv``, so the price is then of another count than
    ``shares``. ``write_off`` is at the close of a session: the holding leaves the portfolio and
    ``cash``, its shares at ``price``, enters the cash ledger.

    ``shares`` is what was held when the share stopped. ``last_session`` and ``last_close`` are
    the company's last candle before the halt, as printed, and ``sessions`` the sessions that had
    passed without a trade.
    """

    date: date
    symbol: str
    kind: str
    shares: int
    last_session: date
    last_close: float
    sessions: int
    price: float
    cash: float


def idle(store: nse_history.Store, company: int, sessions: Sequence[date]) -> tuple[int, nse_history.Candle]:
    """How many of the sessions, which end on a day, have passed since a company last traded; and that candle."""
    last = store.printed(company, sessions[-1], last=1)
    if not last:
        raise nse_history.NotHeld(f"company {company} has not traded by {sessions[-1]}")
    return len(sessions) - bisect.bisect_right(sessions, last[-1].day), last[-1]


def returned(store: nse_history.Store, held: Mapping[int, int], day: date, stopped: Stopped) -> list[Closure]:
    """The holdings whose write-down is over at a session's open: written down at the last close, and not now.

    ``held`` is as the session before left it, so a holding is under the company it was written down
    as, with the shares it had. Its company trades on this session, or a link has made it one with a
    company that has traded since. Nothing of the session is read but its open.
    """
    upto = store.sessions(day)
    rows: list[Closure] = []
    for company, qty in held.items():
        was, last = idle(store, company, upto[:-1])
        if was < stopped.write_down_after:
            continue
        now, back = idle(store, store.heir(company, day), upto)
        if now >= stopped.write_down_after:
            continue
        price = back.open if back.day == day else back.close
        name = listed_name(back.symbol, back.series)
        rows.append(Closure(day, name, "return", qty, last.day, last.close, was, price, 0.0))
    return rows


def written_down(store: nse_history.Store, held: Mapping[int, int], day: date, stopped: Stopped) -> dict[int, float]:
    """The holdings a run of a session values written down, each with what its last close is times.

    A write-down acts at a close, so the run of the session it falls on still reads the last close
    whole: only a holding written down at an earlier close is here.
    """
    upto = store.sessions(day)
    return {company: stopped.recovery for company in held if idle(store, company, upto)[0] > stopped.write_down_after}


def closed(
    store: nse_history.Store, held: Mapping[int, int], day: date, stopped: Stopped
) -> tuple[dict[int, int], list[Closure]]:
    """The holdings after a session's close, and what that close booked for those whose company has stopped.

    "A share that stops trading" (ADR-039). The close of the session on which a company held has
    gone ``write_down_after`` sessions without a trade writes the holding down: it stays, and is
    marked lower from here. The close of the session on which it has gone ``write_off_after`` writes
    it off: it leaves, and its shares at the written-down close are cash. A company that trades on
    that session has gone none, so trading that resumes on the last session is in time.

    The count is read from the store on each call, from the company's last candle up to the day.
    Nothing is kept from one session to the next that could say otherwise.
    """
    upto = store.sessions(day)
    now, rows = dict(held), []
    for company, qty in held.items():
        sessions, last = idle(store, company, upto)
        name, price = listed_name(last.symbol, last.series), last.close * stopped.recovery
        if sessions >= stopped.write_off_after:
            rows.append(
                Closure(day, name, "write_off", qty, last.day, last.close, sessions, price, round(qty * price, 2))
            )
            del now[company]
        elif sessions == stopped.write_down_after:
            rows.append(Closure(day, name, "write_down", qty, last.day, last.close, sessions, price, 0.0))
    return now, rows


def closure_events(closures: Iterable[Closure], stopped: Stopped) -> list[Event]:
    """The write-downs and the write-offs as rows of ``events.csv``: the factor is the recovery."""
    return [
        Event(
            row.date,
            row.symbol,
            row.kind,
            row.shares,
            0 if row.kind == "write_off" else row.shares,
            row.cash,
            row.last_close,
            str(stopped.recovery),
        )
        for row in closures
        if row.kind != "return"
    ]


def account_mark(
    store: nse_history.Store, held: Mapping[int, int], cash: float, day: date, stopped: Stopped = DEFAULT_STOPPED
) -> DayMark:
    """The account at a session's close over a store: each company held at its close as printed, or its last.

    A holding whose company has not traded for ``write_down_after`` sessions or more is at that last
    close times the recovery.
    """
    upto = store.sessions(day)
    values = []
    for company, qty in held.items():
        sessions, last = idle(store, company, upto)
        price = last.close * (stopped.recovery if sessions >= stopped.write_down_after else 1.0)
        values.append((listed_name(last.symbol, last.series), qty * price))
    return mark_of(day, values, cash)


def account_fields(
    events: Sequence[Event],
    refusals: Sequence[dict[str, Any]],
    closures: Sequence[Closure] = (),
    left_down: Sequence[tuple[int, float]] = (),
    sold_early: Sequence[float] = (),
) -> dict[str, Any]:
    """What the walk between runs did to a replay's account, as fields of its summary (ADR-039).

    The cash received other than from a sale, by kind; ``received_recoveries`` is what the write-offs
    brought. ``written_off`` is what the holdings written off were worth at their last close, so the
    loss a write-off made final is that less the recoveries. A write-down that ended in a return to
    trading is in neither: it is counted, and its loss went when the share was at the market again.
    ``left_down`` is the holdings still written down at the last close, each as its shares and its
    last close: a loss the end equity holds and no write-off has made final.

    ``held_through_`` counts the holdings held at the open of a session on which their price took
    in what no record established: an unresolved action, a late record, a wording that did not
    read. ``events.csv`` lists each. ``sold_early`` is the value of the new shares of a split or a
    bonus in each sale that sold them within seven sessions of it.
    """

    def received(kind: str) -> float:
        return round(sum((event.cash for event in events if event.kind == kind), 0.0), 2)

    def count(kind: str) -> int:
        return sum(1 for row in closures if row.kind == kind)

    gone = [row for row in closures if row.kind == "write_off"]
    return {
        "count_changes": sum(1 for event in events if event.kind == "count"),
        "received_fractions": received("fraction"),
        "received_rights": received("rights"),
        "received_schemes": received("scheme"),
        "received_recoveries": received("write_off"),
        "refused_unsettled": sum(1 for r in refusals if r["refusal"] == "unsettled"),
        "write_downs": count("write_down"),
        "write_downs_ended": count("return"),
        "write_offs": len(gone),
        "written_off": round(sum((row.shares * row.last_close for row in gone), 0.0), 2),
        "written_down_at_end": len(left_down),
        "written_down_at_end_value": round(sum((shares * close for shares, close in left_down), 0.0), 2),
        "held_through_unresolved": sum(1 for event in events if event.kind.startswith("unresolved:")),
        "held_through_late": sum(1 for event in events if event.kind == "late"),
        "held_through_unread": sum(1 for event in events if event.kind == "unread"),
        "sold_before_credit": len(sold_early),
        "sold_before_credit_value": round(sum(sold_early, 0.0), 2),
    }


def still_down(
    store: nse_history.Store, held: Mapping[int, int], day: date, stopped: Stopped
) -> list[tuple[int, float]]:
    """The holdings written down at a session's close, each as its shares and its last close."""
    upto = store.sessions(day)
    down = []
    for company, qty in held.items():
        sessions, last = idle(store, company, upto)
        if sessions >= stopped.write_down_after:
            down.append((qty, last.close))
    return down


def sessions(bt: Backtest) -> list[date]:
    """Every session from the first run date to the last: the regime index's trading days, and the run dates."""
    s = bt.settings
    index = [i for i in bt.instruments if i.tradingsymbol == s.index_symbol and i.exchange == s.index_exchange]
    days = set(bt.candles.trading_days(index[0].token)) if index else set()
    days.update(bt.dates)
    return sorted(d for d in days if bt.dates[0] <= d <= bt.dates[-1])


@dataclass(frozen=True)
class Backtest:
    """Everything one replay needs, assembled by ``main`` or a test."""

    settings: Settings
    params: StrategyParams
    universe: frozenset[str]
    instruments: Sequence[Instrument]
    candles: Candles
    dates: Sequence[date]
    label: str
    conventions: Conventions = DEFAULT_CONVENTIONS
    cash: float | None = None  # the cash the replay starts with; ``None`` is the settings' STARTING_CASH
    benchmarks: tuple[str, ...] = ()  # indices in the cache to measure over the same dates
    # A store of NSE's daily files (ADR-039). With one, ``candles`` reads it, each run date has its own
    # instruments and universe, and ``instruments`` holds the regime index alone.
    store: nse_history.Store | None = None
    allow_gaps: bool = False  # over a store: replay a range that holds a day that is neither a session nor a holiday
    stopped: Stopped = DEFAULT_STOPPED  # over a store: when a holding that stops trading is written down, and off


def over_store(
    store: nse_history.Store, settings: Settings, params: StrategyParams, dates: Sequence[date], label: str, **more: Any
) -> Backtest:
    """A replay over a store of NSE's daily files, with a reader of its own (ADR-039, "The replay").

    The store holds one index, and the regime is judged on it under whatever name the settings give:
    a setting that names another index is refused, since the replay would not be of the rule it states.
    """
    if settings.index_symbol != STORE_INDEX:
        raise ValueError(
            f"a store of NSE's daily files holds the {STORE_INDEX} and no other index: INDEX_SYMBOL is "
            f"{settings.index_symbol!r}, and its replay cannot judge the regime on that"
        )
    return Backtest(
        settings, params, frozenset(), (store_index(settings),), StoreCandles(store), dates, label, store=store, **more
    )


class _Recorder(NoArtifacts):
    """Keeps what the run records (regime, counts); every table is dropped."""

    def __init__(self) -> None:
        self.fields: dict[str, Any] = {}

    def record(self, **fields: Any) -> None:
        self.fields.update(fields)


@contextmanager
def quiet(level: int = logging.WARNING):
    """Raise the package logger to ``level`` for the block: a replay runs the pipeline hundreds of times."""
    pkg = logging.getLogger("stocks_on_the_move")
    old = pkg.level
    pkg.setLevel(level)
    try:
        yield
    finally:
        pkg.setLevel(old)


def _changed(settings: Settings, **changes: Any) -> Settings:
    """The settings with ``changes``, validated again."""
    values = settings.model_dump()
    for name in ("kite_api_key", "kite_api_secret"):
        values[name] = values[name].get_secret_value()
    values.update(changes)
    return Settings.from_values(**values)


def _sim_settings(settings: Settings, state_dir: Path, cash: float) -> Settings:
    """The live settings, redirected: plan mode, no execution, the replay's cash, state files under its directory.

    A replay has no account to compare its ledger with, so it makes neither
    of the account's reads (ADR-042). Nor does it park its cash (ADR-056):
    its files have no liquid fund. ``params.json`` keeps what was asked for.
    """
    return _changed(
        settings,
        starting_cash=cash,
        plan_only=True,
        allow_kite_execution=False,
        kill_switch=False,
        force_resize=False,
        reconcile="off",
        park_cash_in="none",
        env_cashflow=0.0,
        portfolio_file=str(state_dir / "portfolio.csv"),
        out_file=str(state_dir / "next_portfolio.csv"),
        cash_ledger_file=str(state_dir / "cash_ledger.csv"),
        trades_ledger_file=str(state_dir / "trades_ledger.csv"),
        state_file=str(state_dir / "strategy_state.json"),
        outside_holdings_file=str(state_dir / "outside_holdings.json"),
        runs_dir=state_dir / "runs",
    )


def _append_rows(path: Path, columns: Sequence[str], rows: Iterable[dict[str, Any]]) -> None:
    new = not path.exists() or path.stat().st_size == 0
    with path.open("a", newline="") as f:
        writer = csv.writer(f)
        if new:
            writer.writerow(columns)
        for row in rows:
            writer.writerow([row.get(c, "") for c in columns])


def _write_table(path: Path, columns: Sequence[str], rows: Iterable[dict[str, Any]]) -> None:
    with path.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(columns)
        for row in rows:
            writer.writerow([_cell(row.get(c)) for c in columns])


def _cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, float):
        return "" if math.isnan(value) else f"{value:.6f}"
    if isinstance(value, bool):
        return "true" if value else "false"
    return value


def starting_cash(bt: Backtest) -> float:
    """The cash the replay starts with. With none it would buy nothing and report a summary all the same (ADR-038)."""
    cash = bt.settings.starting_cash if bt.cash is None else bt.cash
    if not cash > 0:
        raise ValueError(
            f"the replay would start with {cash:.2f} in cash and buy nothing: pass --cash N, or set STARTING_CASH"
        )
    return cash


def gaps_in(bt: Backtest) -> list[date]:
    """The days of a store's replay that are neither a session nor a holiday (ADR-039, "One calendar, and a refusal").

    Its own range, warm-up included: from the first day of the widest window the first run date reads
    to the last run date. A day after that is no part of it, so a store that ends on the last run date
    and one that goes on say the same. Raises when there is one and the replay was not told to go
    ahead: the index has a hole on that day. A replay of the cache has no calendar, and none.
    """
    if bt.store is None:
        return []
    since, _ = window(max(bt.params.history_days, bt.params.regime_history_days), bt.dates[0] - timedelta(days=1))
    days = bt.store.gaps(bt.dates[-1], since=since)
    if days and not bt.allow_gaps:
        named = ", ".join(day.isoformat() for day in days[: nse_history.LISTED])
        more = f" and {len(days) - nse_history.LISTED} more" if len(days) > nse_history.LISTED else ""
        raise ValueError(
            f"the store holds {len(days)} days from {since} to {bt.dates[-1]} that are neither a session nor a "
            f"holiday: {named}{more}. `nse_history fetch` asks for them again; --allow-gaps replays over them"
        )
    return days


def simulate(bt: Backtest, out_dir: Path) -> dict[str, Any]:
    """Replay every run date, write the seven output files and a store's two, return the summary.

    The account is marked at every session's close from the first run date to the last; the weekly
    files hold the marks of the run dates. A replay that would start with no cash raises before it
    writes anything, and so does one over a store whose range holds a gap it was not told to cross.
    """
    cash = starting_cash(bt)
    gaps_in(bt)
    for name in bt.benchmarks:
        benchmark_start(bt, name)  # a benchmark the cache cannot price stops the replay here, not after it
    if bt.settings.park_cash_in != "none":
        logger.warning(
            "PARK_CASH_IN=%s is not supported in a replay, which holds its idle cash as cash (ADR-056)",
            bt.settings.park_cash_in,
        )
    conventions = bt.conventions
    state = out_dir / "state"
    state.mkdir(parents=True, exist_ok=True)
    for name in ("portfolio.csv", "next_portfolio.csv", "cash_ledger.csv", "trades_ledger.csv", "strategy_state.json"):
        (state / name).unlink(missing_ok=True)
    sim = _sim_settings(bt.settings, state, cash)
    broker = ReplayBroker(bt.instruments, bt.candles, conventions.fill)
    universe = StaticUniverse(bt.universe)

    weeks: list[WeekResult] = []
    daily: list[DayMark] = []
    trades: list[dict[str, Any]] = []
    refusals: list[dict[str, Any]] = []
    days = sessions(bt)
    held: dict[int, int] = {}  # over a store, the shares held of each company: a name is only a run date's
    events: list[Event] = []  # over a store, what the walk between runs did to the account
    closures: list[Closure] = []  # and what it booked for the holdings whose company stopped trading
    opens: dict[date, dict[int, int]] = {}  # the holdings at each session's open: what a late record is counted on
    fresh = NewShares()  # the new shares of a split or a bonus, and the sales that sold them too soon
    number = {day: n for n, day in enumerate(days)}
    ledger = state / "cash_ledger.csv"
    for n, d in enumerate(bt.dates, start=1):
        bt.candles.as_of = d
        listed = None
        unsettled = 0.0
        if bt.store is not None:
            # what takes effect at this open comes first: the run sees the new count, and the cash in its equity
            was = held
            closures.extend(returned(bt.store, held, d, bt.stopped))
            held, made = opened(bt.store, held, d)
            unsettled = credit(ledger, made)
            events.extend(made)
            events.extend(counted_at_open(bt.store, was, held, d, opens, fresh, number))
            # then the date's own instruments, and the holdings under the names it knows them by. One written
            # down at an earlier close is quoted as it is marked
            listed = listed_on(bt.store, bt.settings, d, held)
            lower = written_down(bt.store, held, d, bt.stopped)
            broker = ReplayBroker(listed.instruments, bt.candles, conventions.fill, lower)
            universe = StaticUniverse(listed.universe)
            with quiet():
                write_portfolio(str(state / "portfolio.csv"), named_holdings(bt.store, listed, held, d))
        broker.as_of = d
        recorder = _Recorder()
        ctx = RunContext(
            settings=sim,
            broker=broker,
            candles=bt.candles,
            now=lambda d=d: datetime.combine(d, dtime(10, 0), tzinfo=IST),
            paper=True,
            universe=universe,
            artifacts=recorder,
            sleep=lambda _: None,
            params=bt.params,
            bands=NO_BANDS,  # today's band list applied to history would be look-ahead; the rule is off (ADR-034)
        )
        ctx.executor = ReplayExecutor(ctx, broker, conventions, unsettled)
        with quiet():
            run(ctx)
            pf = ctx.portfolio
            _append_rows(state / "trades_ledger.csv", TRADE_COLUMNS, pf.trades)  # next date's cash comes from here
            write_portfolio(str(state / "portfolio.csv"), pf.positions)
            if recorder.fields.get("resize_performed"):  # a plan does not write the date; the harness carries it
                save_state(str(state / "strategy_state.json"), {"last_resize_date": d.isoformat()})
        until = bt.dates[n] if n < len(bt.dates) else d + timedelta(days=1)
        if bt.store is None or listed is None:
            # Nothing trades until the next run date: every session up to it is this cash and these holdings.
            marks = day_marks(broker, pf.positions, pf.cash, [day for day in days if d <= day < until])
        else:
            # Over a store the account can change on any session. Each one up to the next run date is walked:
            # what takes effect at its open, what its close books for a holding that has stopped trading, then
            # its mark. The cash is in the ledger for the next run to read.
            held, cash_now = companies_held(listed, pf.positions), pf.cash
            for fill in fills_by_company(listed, pf.trades):
                fresh.traded(number[d], *fill)
            marks = []
            for day in (day for day in days if d <= day < until):
                if day > d:  # the run date's own open came before its run
                    was = held
                    closures.extend(returned(bt.store, held, day, bt.stopped))
                    held, made = opened(bt.store, held, day)
                    cash_now += credit(ledger, made)
                    events.extend(made)
                    events.extend(counted_at_open(bt.store, was, held, day, opens, fresh, number))
                held, shut = closed(bt.store, held, day, bt.stopped)
                made = closure_events(shut, bt.stopped)
                cash_now += credit(ledger, made)  # after the day's run: the next session's can spend it
                closures.extend(shut)
                events.extend(made)
                marks.append(account_mark(bt.store, held, cash_now, day, bt.stopped))
                if day == d and any(row.kind == "write_off" for row in shut):
                    with quiet():  # the file the run left still holds what its own close wrote off
                        write_portfolio(str(state / "portfolio.csv"), named_holdings(bt.store, listed, held, d))
        daily.extend(marks)
        today = marks[0]  # the run date's own close, whatever the fill: the weekly files keep it
        filled = [(intent, fill) for intent, fill in pf.intents if fill is not None and fill.filled > 0]
        for (intent, _), row in zip(filled, pf.trades, strict=True):
            trades.append({**row, "date": d.isoformat(), "reason": intent.reason})
        for intent, fill in pf.intents:
            if fill is None or fill.filled <= 0:  # an order the run formed and the replay did not fill
                refusals.append(
                    {
                        "date": d.isoformat(),
                        "side": intent.side,
                        "symbol": intent.symbol,
                        "qty": intent.quantity,
                        "reason": intent.reason,
                        "refusal": pf.refusals.get(intent, "not_placed"),
                        "price": broker.price(intent.symbol),
                        "prev_close": broker.prev_close(intent.symbol),
                    }
                )
        equity = today.equity
        regime_info = recorder.fields.get("regime") or {}
        weeks.append(
            WeekResult(
                date=d,
                cash=today.cash,
                market_value=today.market_value,
                equity=equity,
                positions=today.positions,
                exposure=today.exposure,
                bull=regime_info.get("bull"),
                ranked=recorder.fields.get("ranked_count"),
                exits=sum(1 for intent, _ in filled if intent.reason.startswith("exit")),
                buys=sum(1 for intent, _ in filled if intent.reason == "new_position"),
                resize_performed=recorder.fields.get("resize_performed"),
            )
        )
        if n % 26 == 0 or n == len(bt.dates):
            logger.info(
                "%s: %d/%d run dates, equity %.0f, %d positions", bt.label, n, len(bt.dates), equity, len(pf.positions)
            )

    summary = {
        "note": summary_note(conventions, charges.label(bt.settings), SUMMARY_NOTE if bt.store is None else STORE_NOTE),
        "label": bt.label,
        "from": bt.dates[0].isoformat(),
        "to": bt.dates[-1].isoformat(),
    }
    summary.update(metrics(weeks, trades, start=cash, daily=daily))
    summary.update(made_with(bt))
    summary.update(refusal_counts(refusals))
    if bt.store is not None:
        left = still_down(bt.store, held, bt.dates[-1], bt.stopped)
        summary.update(account_fields(events, refusals, closures, left, fresh.sold))
    for name in bt.benchmarks:
        summary.update(benchmark_fields(bt, name, days))
    _write_table(out_dir / "equity.csv", EQUITY_COLUMNS, [dataclasses.asdict(w) for w in weeks])
    _write_table(out_dir / "equity_daily.csv", EQUITY_COLUMNS, [dataclasses.asdict(m) for m in daily])
    _write_table(
        out_dir / "weekly.csv",
        ["date", "bull", "ranked", "exits", "buys", "resize_performed", "equity"],
        [dataclasses.asdict(w) for w in weeks],
    )
    _write_table(out_dir / "trades.csv", ["date", *TRADE_COLUMNS, "reason"], trades)
    _write_table(out_dir / "refusals.csv", REFUSAL_COLUMNS, refusals)
    if bt.store is None:
        for name in ("events.csv", "closures.csv"):
            (out_dir / name).unlink(missing_ok=True)  # a replay of the cache has neither, and keeps no other's
    else:
        _write_table(out_dir / "events.csv", EVENT_COLUMNS, [dataclasses.asdict(event) for event in events])
        _write_table(out_dir / "closures.csv", CLOSURE_COLUMNS, [dataclasses.asdict(row) for row in closures])
    (out_dir / "params.json").write_text(
        json.dumps(
            {
                "label": bt.label,
                "from": bt.dates[0].isoformat(),
                "to": bt.dates[-1].isoformat(),
                "run_dates": len(bt.dates),
                "source": source_of(bt),
                "universe_size": len(bt.universe) if bt.store is None else None,  # a store's is each date's own
                "cash": cash,
                "conventions": dataclasses.asdict(conventions),
                "charges": charges.described(bt.settings),
                "benchmarks": list(bt.benchmarks),
                "params": dataclasses.asdict(bt.params),
                "settings": settings_snapshot(bt.settings),
            },
            indent=2,
            default=str,
        )
        + "\n"
    )
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


def source_of(bt: Backtest) -> str:
    """What a replay reads, as its summary names it: the Kite cache, or a store of NSE's daily files (ADR-039)."""
    return "kite" if bt.store is None else "nse"


def made_with(bt: Backtest) -> dict[str, Any]:
    """How a summary was made, as fields of it: a summary without them was written before ADR-038.

    And what it was made from (ADR-039): the Kite cache, or a store of NSE's daily files. A store is
    named by the digest of its manifest, with the last session it holds, the scheme fall its candles
    were read with, what a holding that stopped trading was written down to and when, and the days of
    the replay's range that were neither a session nor a holiday.
    """
    c = bt.conventions
    made: dict[str, Any] = {
        "fill": c.fill,
        "locked": c.locked,
        "slippage": c.slippage,
        "slippage_scale": c.slippage_scale,
        "charges": charges.label(bt.settings),  # flat, or the schedule and the day its rates were read (ADR-040)
        "weekday": WEEKDAYS[bt.settings.trading_weekday],
        "measured_from": "starting_cash",  # where the return and the falls start; "first_mark" before ADR-038
        "source": source_of(bt),
    }
    if bt.store is not None:
        days = gaps_in(bt)
        made["store"] = bt.store.name
        made["store_to"] = bt.store.sessions(bt.store.last)[-1].isoformat()
        made["scheme_fall"] = "off" if bt.store.scheme_fall is None else bt.store.scheme_fall
        made["stopped_recovery"] = bt.stopped.recovery
        made["write_down_after"] = bt.stopped.write_down_after
        made["write_off_after"] = bt.stopped.write_off_after
        made["gaps"] = len(days)
        if days:
            made["gap_days"] = ", ".join(day.isoformat() for day in days)
    return made


# What a summary written before ADR-038 is read as: it says none of this.
BEFORE_ADR_038: dict[str, Any] = {
    "fill": "close",
    "locked": "fill",
    "slippage": "flat",
    "slippage_scale": 1.0,
    "charges": "flat",
    "weekday": None,
    "measured_from": "first_mark",
}


# What a summary that names no source is read as (ADR-039): a replay of the Kite cache, which has no store.
# Nor does it write a stopped holding down: a summary of a store that does not say when it does was written
# before it did, and is read as made otherwise.
BEFORE_ADR_039: dict[str, Any] = {
    "source": "kite",
    "store": None,
    "scheme_fall": None,
    "stopped_recovery": None,
    "write_down_after": None,
    "write_off_after": None,
}
MADE: dict[str, Any] = {**BEFORE_ADR_038, **BEFORE_ADR_039}
# What a replay of a store says of it, as the rows a table shows where a summary has them. The last session and
# the gaps are not among ``MADE``: they follow from the store and the range, which have their rows.
STORE_ROWS = ["store", "store_to", "scheme_fall", "stopped_recovery", "write_down_after", "write_off_after", "gaps"]
STORE_SHOWN = 12  # the characters of a store's digest a table of the terminal shows; the summary holds it whole


def made_how(summary: Mapping[str, Any]) -> dict[str, Any]:
    """How the summary says it was made and from what, with what an older one is read as where it does not say."""
    return {name: summary.get(name, default) for name, default in MADE.items()}


def made_differently(summaries: Sequence[Mapping[str, Any]]) -> list[str]:
    """The conventions the summaries do not share. The weekday is not one: it is a replay's own, and has its row."""
    made = [made_how(s) for s in summaries]
    return [name for name in MADE if name != "weekday" and len({m[name] for m in made}) > 1]


def differently_line(summaries: Sequence[Mapping[str, Any]]) -> str | None:
    """The line ``compare`` prints when its summaries were not made the same way; ``None`` when they were."""
    differ = made_differently(summaries)
    if not differ:
        return None
    line = f"Not made the same way: these summaries differ in {', '.join(differ)}. Read those rows before the numbers."
    if any(name not in s for s in summaries for name in differ if name in BEFORE_ADR_038):
        line += (
            " A summary written before ADR-038 does not say, and is read as close fills, locked days filled,"
            " flat slippage, flat charges and a return measured from the first mark."
        )
    return line


def benchmark_slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def benchmark_start(bt: Backtest, name: str) -> tuple[int, float]:
    """The benchmark's token and the price it is held from, the first run date's quote. Raises when there is none."""
    inst = index_instrument(bt.instruments, name, bt.settings)
    bar = bt.candles.bar_on(inst.token, bt.dates[0]) if inst is not None else None
    start = bar[0 if bt.conventions.fill == "open" else 3] if bar is not None else None
    if inst is None or start is None or not start > 0:
        if bt.store is not None:
            raise ValueError(
                f"the store holds no candle of the benchmark {name!r} on {bt.dates[0]}: a store of NSE's daily "
                f"files holds one index, {bt.settings.index_symbol!r}, and no other can be measured beside its replay"
            )
        raise ValueError(
            f"the cache holds no candle of the benchmark {name!r} on {bt.dates[0]}: "
            f"`warm --index {name!r}` fetches it, as far back as Kite serves it"
        )
    return inst.token, start


def benchmark_fields(bt: Backtest, name: str, days: Sequence[date]) -> dict[str, float]:
    """A price index over the replay's own dates, as three fields of the summary (ADR-038).

    Held from the first run date's quote, its open or its close as the replay fills, and marked at each
    session's close: the return over the same span, the volatility between the run dates and the deepest
    fall on daily marks. No charges and no dividends: a fund that tracks the index pays the first and
    receives the second.
    """
    token, start = benchmark_start(bt, name)
    weekly = [bt.candles.mark_price(token, d) or start for d in bt.dates]
    daily = [(d, bt.candles.mark_price(token, d) or start) for d in days]
    years = max((bt.dates[-1] - bt.dates[0]).days, 1) / 365.0
    cagr = (weekly[-1] / start) ** (1 / years) - 1 if len(bt.dates) > 1 else 0.0
    returns = [weekly[i] / weekly[i - 1] - 1 for i in range(1, len(weekly))]
    volatility = statistics.pstdev(returns) * math.sqrt(52) if len(returns) > 1 else 0.0
    fall, _, _ = deepest_fall(daily, start)
    slug = benchmark_slug(name)
    return {
        f"benchmark_{slug}_cagr": round(cagr, 6),
        f"benchmark_{slug}_annual_volatility": round(volatility, 6),
        f"benchmark_{slug}_max_drawdown_daily": round(fall, 6),
    }


def combine(label: str, summaries: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """One summary over the replays of several weekdays, each field a plain value (ADR-038).

    The mean, the worst and the best return, the deepest fall on daily marks and the largest holding,
    each with the weekday it came from.
    """
    worst = min(summaries, key=lambda s: s["cagr"])
    best = max(summaries, key=lambda s: s["cagr"])
    deepest = min(summaries, key=lambda s: s["max_drawdown_daily"])
    largest = max(summaries, key=lambda s: s["largest_position"])
    first = summaries[0]
    return {
        "note": f"{first['note']} {len(summaries)} replays, one a weekday; each has a directory of its own.",
        "label": label,
        "from": min(s["from"] for s in summaries),
        "to": max(s["to"] for s in summaries),
        "replays": len(summaries),
        "cagr_mean": round(statistics.fmean(s["cagr"] for s in summaries), 6),
        "cagr_worst": worst["cagr"],
        "cagr_worst_weekday": worst["weekday"],
        "cagr_best": best["cagr"],
        "cagr_best_weekday": best["weekday"],
        "max_drawdown_daily": deepest["max_drawdown_daily"],
        "max_drawdown_daily_peak": deepest["max_drawdown_daily_peak"],
        "max_drawdown_daily_trough": deepest["max_drawdown_daily_trough"],
        "max_drawdown_daily_weekday": deepest["weekday"],
        "largest_position": largest["largest_position"],
        "largest_position_symbol": largest["largest_position_symbol"],
        "largest_position_date": largest["largest_position_date"],
        "largest_position_weekday": largest["weekday"],
        **{name: first[name] for name in BEFORE_ADR_038 if name != "weekday"},
        "weekday": ",".join(s["weekday"] for s in summaries),
        **made_from(summaries),
    }


def made_from(summaries: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """What the replays of one command were made from, for their combined summary (ADR-039).

    They share a source, and under ``nse`` one store read with one scheme fall. Their ranges differ by
    days, so the gaps are every day that was one in any of them.
    """
    first = summaries[0]
    made = {name: first[name] for name in (*BEFORE_ADR_039, "store_to") if name in first}
    if "gaps" in first:
        days = sorted({day for s in summaries for day in str(s.get("gap_days", "")).split(", ") if day})
        made["gaps"] = len(days)
        if days:
            made["gap_days"] = ", ".join(days)
    return made


REPLAY_FILES = (
    "equity.csv",
    "equity_daily.csv",
    "weekly.csv",
    "trades.csv",
    "refusals.csv",
    "events.csv",
    "closures.csv",
    "params.json",
)


def write_combined(out_dir: Path, summary: dict[str, Any]) -> None:
    """The combined summary alone in its directory: a plain replay's files under the same name are not its own."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for name in REPLAY_FILES:
        (out_dir / name).unlink(missing_ok=True)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")


def refusal_counts(refusals: Sequence[dict[str, Any]]) -> dict[str, int]:
    """The rows of ``refusals.csv`` the summary counts: the orders each fill assumption turned away."""

    def count(refusal: str, side: str | None = None) -> int:
        return sum(1 for r in refusals if r["refusal"] == refusal and side in (None, r["side"]))

    return {
        "refused_locked_buys": count("locked", "BUY"),
        "refused_locked_sells": count("locked", "SELL"),
        "refused_no_price": count("no_price"),
        "refused_no_cash": count("no_cash"),
    }


def deepest_fall(marks: Sequence[tuple[date, float]], start: float) -> tuple[float, date, date]:
    """The deepest fall below a running peak, with the dates of that peak and of the trough.

    The first peak is ``start``, dated the first mark, so a fall on the first day counts (ADR-038).
    """
    first = marks[0][0]
    peak, running_peak_date = start, first
    deepest, peak_date, trough_date = 0.0, first, first
    for day, equity in marks:
        if equity > peak:
            peak, running_peak_date = equity, day
        fall = equity / peak - 1 if peak > 0 else 0.0
        if fall < deepest:
            deepest, peak_date, trough_date = fall, running_peak_date, day
    return deepest, peak_date, trough_date


def metrics(
    weeks: Sequence[WeekResult],
    trades: Sequence[dict[str, Any]],
    start: float | None = None,
    daily: Sequence[DayMark] = (),
) -> dict[str, Any]:
    """The summary's numbers from the weekly equity series, the daily one and the trades.

    ``start`` is the cash the replay began with. The return and the falls are measured from it, so
    that the first day's charges and moves are in them (ADR-038); ``None`` measures from the first
    weekly mark, as every summary before ADR-038 did. Volatility is of the changes between weekly
    marks either way: the first day is not a week. One run date has no time to annualise over, and
    its ``cagr`` stays zero. The daily fields are there when ``daily`` is.
    """
    equity = [w.equity for w in weeks]
    end = equity[-1]
    if start is None:
        start = equity[0]
    days = max((weeks[-1].date - weeks[0].date).days, 1)
    years = days / 365.0
    cagr = (end / start) ** (1 / years) - 1 if start > 0 and len(weeks) > 1 else 0.0
    returns = [equity[i] / equity[i - 1] - 1 for i in range(1, len(equity)) if equity[i - 1] > 0]
    volatility = statistics.pstdev(returns) * math.sqrt(52) if len(returns) > 1 else 0.0
    max_dd, peak_date, trough_date = deepest_fall([(w.date, w.equity) for w in weeks], start)
    notional = sum(float(t["qty"]) * float(t["price"]) for t in trades)
    cost = sum(
        float(t["qty"]) * float(t["price"]) * (float(t.get("fees_pct", 0.0)) + float(t.get("slippage_pct", 0.0)))
        for t in trades
    )
    mean_equity = statistics.fmean(equity) if equity else 0.0
    daily_fields: dict[str, Any] = {}
    if daily:
        fall, fall_peak, fall_trough = deepest_fall([(m.date, m.equity) for m in daily], start)
        largest = max(daily, key=lambda m: m.top_share)
        held = largest.top is not None and largest.top_share > 0
        daily_fields = {
            "max_drawdown_daily": round(fall, 6),
            "max_drawdown_daily_peak": fall_peak.isoformat(),
            "max_drawdown_daily_trough": fall_trough.isoformat(),
            "largest_position": round(largest.top_share, 4) if held else 0.0,
            "largest_position_symbol": largest.top if held else None,
            "largest_position_date": largest.date.isoformat() if held else None,
        }
    return {
        "weeks": len(weeks),
        "start_equity": round(start, 2),
        "end_equity": round(end, 2),
        "cagr": round(cagr, 6),
        "annual_volatility": round(volatility, 6),
        "return_over_volatility": round(cagr / volatility, 4) if volatility else None,
        "max_drawdown": round(max_dd, 6),
        "max_drawdown_peak": peak_date.isoformat(),
        "max_drawdown_trough": trough_date.isoformat(),
        "avg_positions": round(statistics.fmean(w.positions for w in weeks), 2),
        "max_positions": max(w.positions for w in weeks),
        "avg_exposure": round(statistics.fmean(w.exposure for w in weeks), 4),
        "trades": len(trades),
        "trades_per_year": round(len(trades) / years, 2),
        "turnover_per_year": round(notional / mean_equity / years, 4) if mean_equity else None,
        "cost_per_year": round(cost / mean_equity / years, 6) if mean_equity else None,
        **daily_fields,
    }


# ── the command ──────────────────────────────────────────────────────────
COMPARE_FIELDS = [
    "cagr",
    "annual_volatility",
    "return_over_volatility",
    "max_drawdown",
    "avg_positions",
    "avg_exposure",
    "trades_per_year",
    "turnover_per_year",
]


def backtests_dir(settings: Settings) -> Path:
    return Path(settings.runs_dir) / "backtests"


def find_summary(settings: Settings, label: str) -> Path:
    """The most recently written summary with this label; an older run with a later range name does not shadow it."""
    matches = sorted(backtests_dir(settings).glob(f"*-{label}/summary.json"), key=lambda p: p.stat().st_mtime)
    if not matches:
        raise FileNotFoundError(f"no backtest labelled {label!r} under {backtests_dir(settings)}")
    return matches[-1]


# Printed when a summary has them: those of ADR-038, a store's account (ADR-039), then a combined summary's own.
OPTIONAL_FIELDS = [
    "cost_per_year",
    "max_drawdown_daily",
    "largest_position",
    "refused_locked_buys",
    "refused_locked_sells",
    "refused_no_price",
    "refused_no_cash",
    "refused_unsettled",
    "count_changes",
    "received_fractions",
    "received_rights",
    "received_schemes",
    "received_recoveries",
    "write_downs",
    "write_downs_ended",
    "write_offs",
    "written_off",
    "written_down_at_end",
    "written_down_at_end_value",
    "held_through_unresolved",
    "held_through_late",
    "held_through_unread",
    "sold_before_credit",
    "sold_before_credit_value",
    "cagr_mean",
    "cagr_worst",
    "cagr_best",
]


def notes(summaries: Sequence[Mapping[str, Any]]) -> list[str]:
    """Each distinct note of the summaries, with the labels that carry it where there is more than one.

    A summary's own note says what it is: a replay of the cache, or of a store, with what its figures rest
    on (ADR-039). One with no note is read as a replay of the cache.
    """
    grouped: dict[str, list[str]] = {}
    for s in summaries:
        grouped.setdefault(str(s.get("note") or SUMMARY_NOTE), []).append(str(s["label"]))
    if len(grouped) == 1:
        return list(grouped)
    return [f"{', '.join(labels)}: {note}" for note, labels in grouped.items()]


def compare_table(summaries: Sequence[dict[str, Any]]) -> str:
    """The summaries side by side: how each was made, then its numbers; a dash where a summary has no such field."""
    labels = [str(s["label"]) for s in summaries]
    width = max(24, *(len(label) + 2 for label in labels))
    present = {name for s in summaries for name in s}
    fields = ["from", "to", "weeks", *BEFORE_ADR_038, "source", *(name for name in STORE_ROWS if name in present)]
    fields += COMPARE_FIELDS
    fields += [name for name in OPTIONAL_FIELDS if name in present]
    fields += sorted(name for name in present if name.startswith("benchmark_"))
    first = max(24, *(len(name) + 2 for name in fields))
    lines = [" " * first + "".join(f"{label:>{width}}" for label in labels)]
    for field_name in fields:
        cells = []
        for s in summaries:
            value = made_how(s)[field_name] if field_name in MADE else s.get(field_name)
            text = "-" if value is None else f"{value:.4f}" if isinstance(value, float) else str(value)
            if field_name == "store":
                text = text[:STORE_SHOWN]
            cells.append(f"{text:>{width}}")
        lines.append(f"{field_name:<{first}}" + "".join(cells))
    return "\n".join(lines)


@dataclass(frozen=True)
class Cache:
    """What a replay reads from the cache, loaded once and shared by the replays of one command."""

    instruments: list[Instrument]
    saved: frozenset[str]
    candles: ReplayCandles
    index_days: list[date]


def load_cache(settings: Settings, benchmarks: Sequence[str] = ()) -> Cache:
    path = instruments_path(settings)
    if not path.exists():
        raise FileNotFoundError(f"{path} is missing: run `python -m stocks_on_the_move.backtest warm` first")
    instruments = load_instruments(path)
    saved = NseArchives(settings).saved_symbols()
    if not saved:
        raise FileNotFoundError(f"no saved universe under {settings.cache_dir}: run `warm` first")
    wanted = universe_instruments(instruments, saved, settings)
    extra = []
    for name in benchmarks:
        inst = index_instrument(instruments, name, settings)
        if inst is None:
            raise FileNotFoundError(f"no instrument named {name!r} on {settings.index_exchange} in the saved list")
        extra.append(inst)
    candles = ReplayCandles.load(Path(settings.cache_dir), [i.token for i in [*wanted, *extra]])
    for name, inst in zip(benchmarks, extra, strict=True):
        if inst.token not in candles.tokens:
            raise FileNotFoundError(f"no candles for the benchmark {name!r}: run `warm --index {name!r}` first")
    index = [i for i in wanted if i.tradingsymbol == settings.index_symbol]
    if not index or index[0].token not in candles.tokens:
        raise FileNotFoundError(f"no candles for the regime index {settings.index_symbol!r}: run `warm` first")
    return Cache(instruments, frozenset(saved), candles, candles.trading_days(index[0].token))


def _build(
    settings: Settings,
    start: date,
    end: date,
    label: str,
    overrides: Sequence[str],
    conventions: Conventions = DEFAULT_CONVENTIONS,
    cash: float | None = None,
    benchmarks: Sequence[str] = (),
    cache: Cache | None = None,
) -> Backtest:
    """One replay over the cache: the settings' weekday from ``start`` to ``end``, or as far as the cache lets it."""
    if cache is None:
        cache = load_cache(settings, benchmarks)
    params = parse_overrides(overrides, StrategyParams.from_settings(settings))
    dates = _dates(cache.index_days, settings, params, start, end, "cache")
    return Backtest(
        settings,
        params,
        cache.saved,
        cache.instruments,
        cache.candles,
        dates,
        label,
        conventions,
        cash,
        tuple(benchmarks),
    )


def _dates(
    index_days: Sequence[date], settings: Settings, params: StrategyParams, start: date, end: date, held_in: str
) -> list[date]:
    """The run dates of a replay: the settings' weekday from ``start`` to ``end``, or as far as the index lets it.

    ``index_days`` are the regime index's, and ``held_in`` says where from, the cache or the store.
    """
    earliest = first_feasible_date(index_days, params)
    if earliest is None:
        raise ValueError(
            f"the {held_in} holds {len(index_days)} index candles; the regime needs {params.regime_ma_period}"
        )
    if start < earliest:
        logger.warning(
            "The %s starts %s and the index needs %d candles before a run date; starting at %s, not %s",
            held_in,
            index_days[0],
            params.regime_ma_period,
            earliest,
            start,
        )
        start = earliest
    if settings.trading_weekday >= 5:
        logger.warning(
            "TRADING_WEEKDAY=%d is a weekend day; NSE trades on weekends only in special sessions, so there will be "
            "almost no run dates. Set TRADING_WEEKDAY=2 for Wednesdays",
            settings.trading_weekday,
        )
    dates = run_dates(index_days, start, end, settings.trading_weekday)
    if not dates:
        reach = (
            "is the cache warm that far back?"
            if held_in == "cache"
            else f"the store's sessions are {index_days[0]} to {index_days[-1]}"
        )
        raise ValueError(f"no run dates between {start} and {end} with index candles; {reach}")
    weeks_in_range = (end - start).days // 7 + 1
    if len(dates) < weeks_in_range // 2:
        logger.warning(
            "Only %d run dates over %d weeks; check TRADING_WEEKDAY and the %s", len(dates), weeks_in_range, held_in
        )
    return dates


def open_store(settings: Settings, scheme_fall: float | None = nse_history.SCHEME_FALL) -> nse_history.Store:
    """The store ``nse_history build`` wrote under ``NSE_FILES_DIR``, read with a replay's scheme fall."""
    directory = Path(settings.nse_files_dir) / nse_history.STORE_DIR
    if not (directory / nse_history.MANIFEST_FILE).exists():
        raise FileNotFoundError(
            f"{directory} holds no store: run `python -m stocks_on_the_move.nse_history build` first"
        )
    return nse_history.Store(directory, scheme_fall=scheme_fall)


def _build_store(
    settings: Settings,
    store: nse_history.Store,
    start: date,
    end: date,
    label: str,
    overrides: Sequence[str],
    conventions: Conventions = DEFAULT_CONVENTIONS,
    cash: float | None = None,
    benchmarks: Sequence[str] = (),
    allow_gaps: bool = False,
    stopped: Stopped = DEFAULT_STOPPED,
) -> Backtest:
    """One replay over a store: the settings' weekday from ``start`` to ``end``, or as far as the store lets it.

    The run dates are sessions of the store, the first one late enough for its own index to judge the
    regime. Nothing is read of the Kite cache (ADR-039, "The replay").
    """
    params = parse_overrides(overrides, StrategyParams.from_settings(settings))
    dates = _dates(store.sessions(store.last), settings, params, start, end, "store")
    return over_store(
        store,
        settings,
        params,
        dates,
        label,
        conventions=conventions,
        cash=cash,
        benchmarks=tuple(benchmarks),
        allow_gaps=allow_gaps,
        stopped=stopped,
    )


def _assemble(settings: Settings, args: argparse.Namespace) -> list[Backtest]:
    """Every replay of one ``run`` command, built and checked before one is written. Raises what stops it.

    One replay, or one for each of ``--weekdays``. They share what they read: the cache, or one store.
    """
    conventions = Conventions(args.fill, args.locked, args.slippage, args.slippage_scale)
    of_stopped = {
        "recovery": args.stopped_recovery,
        "write_down_after": args.write_down_after,
        "write_off_after": args.write_off_after,
    }
    if args.source == "nse":
        asked = args.scheme_fall  # not given, a percentage, or off
        stopped = Stopped(**{name: value for name, value in of_stopped.items() if value is not None})
        store = open_store(settings, nse_history.SCHEME_FALL if asked is None else None if asked == "off" else asked)

        def build(its: Settings, label: str) -> Backtest:
            return _build_store(
                its,
                store,
                args.start,
                args.end,
                label,
                args.set,
                conventions,
                args.cash,
                args.benchmark,
                args.allow_gaps,
                stopped,
            )
    else:
        if args.scheme_fall is not None or args.allow_gaps:
            raise ValueError(
                "--scheme-fall and --allow-gaps are of --source nse: a replay of the Kite cache reads no scheme "
                "record, and has no calendar to find a gap in"
            )
        if any(value is not None for value in of_stopped.values()):
            raise ValueError(
                "--stopped-recovery, --write-down-after and --write-off-after are of --source nse: the Kite "
                "cache holds no company that stopped trading, and its replay writes no holding down"
            )
        cache = load_cache(settings, args.benchmark)

        def build(its: Settings, label: str) -> Backtest:
            return _build(its, args.start, args.end, label, args.set, conventions, args.cash, args.benchmark, cache)

    replays = []
    for weekday in args.weekdays or [None]:
        its = settings if weekday is None else _changed(settings, trading_weekday=weekday)
        bt = build(its, args.label if weekday is None else f"{args.label}-{WEEKDAYS[weekday]}")
        starting_cash(bt)  # none to start with: stop here, before anything is written
        gaps_in(bt)
        for name in bt.benchmarks:
            benchmark_start(bt, name)
        replays.append(bt)
    return replays


def _scheme_fall(text: str) -> float | Literal["off"]:
    """``--scheme-fall``: a percentage from 0 up to 100, or ``off`` for no scheme at all."""
    if text == "off":
        return "off"
    try:
        fall = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is neither a percentage nor off") from None
    if not 0 <= fall < 100:
        raise argparse.ArgumentTypeError(f"{text!r}: a scheme fall is a percentage from 0 up to 100, or off")
    return fall


def _weekdays(text: str) -> list[int]:
    """``0,1,2,3,4`` as weekdays, Monday 0: each once, in the order given."""
    try:
        days = [int(part) for part in text.split(",")]
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a list of weekdays like 0,1,2,3,4") from None
    if any(not 0 <= d <= 6 for d in days) or len(set(days)) != len(days):
        raise argparse.ArgumentTypeError(f"{text!r}: each weekday is 0 (Monday) to 6, and named once")
    return days


def result_dir(settings: Settings, first: str, last: str, label: str) -> Path:
    return backtests_dir(settings) / f"{first}_{last}-{label}"


def destinations(settings: Settings, replays: Sequence[Backtest], label: str, *, combined: bool) -> list[Path]:
    """Every directory one ``run`` command writes: one for each replay, then the combined summary's when it has one.

    The command checks this list before it writes anything and then writes into it, so that no
    directory is written that was not looked at.
    """
    dirs = [result_dir(settings, bt.dates[0].isoformat(), bt.dates[-1].isoformat(), bt.label) for bt in replays]
    if combined:  # as ``combine`` names it: from the earliest first run date to the latest last one
        first = min(bt.dates[0] for bt in replays)
        last = max(bt.dates[-1] for bt in replays)
        dirs.append(result_dir(settings, first.isoformat(), last.isoformat(), label))
    return dirs


SOURCE_NAMES = {"kite": "the Kite cache", "nse": "a store of NSE's daily files"}


def held_source(out_dir: Path) -> str | None:
    """The source of the result a directory holds, as its summary says; ``None`` when it holds no summary.

    A summary that names no source was written when there was one source, and is of the Kite cache.
    One that does not read cannot say what it is of, and may be the other source's: that stops the
    command. A directory with no summary holds no result, whatever a replay that stopped left in it.
    """
    path = out_dir / "summary.json"
    if not path.is_file():
        return None
    try:
        summary = json.loads(path.read_text())
    except ValueError:  # not JSON, or not text
        summary = None
    if not isinstance(summary, dict):
        raise ValueError(
            f"{path} does not read as a summary, so what it is a result of cannot be told: nothing is written. "
            "Move that directory away, or pass another --label"
        )
    return str(made_how(summary)["source"])


def refuse_other_source(source: str, dirs: Sequence[Path]) -> None:
    """Stop a command that would write over a result of the other source, before it writes anything (ADR-039).

    A result's directory is named by its dates and its label, and by nothing of its source, so a
    replay of the cache and one of a store can name the same one. A replay of the same source goes
    ahead and replaces what is there, as it always has.
    """
    others = [(out_dir, held) for out_dir in dirs if (held := held_source(out_dir)) not in (None, source)]
    if not others:
        return
    theirs = SOURCE_NAMES.get(others[0][1], others[0][1])
    raise ValueError(
        f"A result of {theirs} is already in {', '.join(str(out_dir) for out_dir, _ in others)}. This replay is "
        f"of {SOURCE_NAMES[source]} and would replace it: a result's directory is named by its dates and its "
        "label alone. Nothing is written. Pass another --label"
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m stocks_on_the_move.backtest", description=(__doc__ or "").split("\n\n")[0]
    )
    sub = parser.add_subparsers(dest="command", required=True)
    warm = sub.add_parser("warm", help="fetch years of candles and the instrument list into the cache (logs in)")
    warm.add_argument(
        "--history-days", type=int, default=5 * 365, help="calendar days of history to fetch (default 1825)"
    )
    warm.add_argument(
        "--index", action="append", default=[], metavar="NAME", help="also fetch this index, for run --benchmark"
    )
    warm.add_argument(
        "--index-only",
        action="store_true",
        help="fetch the regime index and each --index, and no share; the universe is not read, and every other file "
        "of the cache stays as it is (for `nse_history check`)",
    )
    runp = sub.add_parser("run", help="replay the pipeline over the cache or a store and write a labelled result")
    runp.add_argument("--from", dest="start", type=date.fromisoformat, required=True, help="first run date, YYYY-MM-DD")
    runp.add_argument("--to", dest="end", type=date.fromisoformat, required=True, help="last run date, YYYY-MM-DD")
    runp.add_argument("--label", default="baseline", help="name of this variant (default baseline)")
    runp.add_argument(
        "--set", action="append", default=[], metavar="NAME=VALUE", help="override a StrategyParams field"
    )
    runp.add_argument(
        "--fill", choices=get_args(FillAt), default="open", help="the run date's price an order fills at (default open)"
    )
    runp.add_argument(
        "--locked",
        choices=get_args(LockedDays),
        default="refuse",
        help="an order on a one-price day that moved against it: refuse it (default) or fill it",
    )
    runp.add_argument(
        "--slippage",
        choices=get_args(SlippageModel),
        default="tiered",
        help="slippage a side: tiered by the name's turnover (default) or the flat SLIPPAGE_PCT",
    )
    runp.add_argument(
        "--slippage-scale", type=float, default=1.0, metavar="N", help="multiply the turnover tiers by N (default 1)"
    )
    runp.add_argument(
        "--cash", type=float, default=None, metavar="N", help="the cash the replay starts with (default STARTING_CASH)"
    )
    runp.add_argument(
        "--weekdays",
        type=_weekdays,
        default=None,
        metavar="0,1,2,3,4",
        help="replay each of these weekdays (Monday 0) under LABEL-mon ..., and combine them under LABEL",
    )
    runp.add_argument(
        "--benchmark",
        action="append",
        default=[],
        metavar="NAME",
        help="an index to measure over the same dates (a price index: no dividends); repeatable. One in the cache, "
        "or under --source nse the store's own index and no other",
    )
    runp.add_argument(
        "--source",
        choices=("kite", "nse"),
        default="kite",
        help="what to replay: the Kite candle cache (default), or the store `nse_history build` made of NSE's files",
    )
    runp.add_argument(
        "--scheme-fall",
        type=_scheme_fall,
        default=None,
        metavar="N|off",
        help="under --source nse: pay for a scheme whose open fell more than N per cent (default 10), or for none",
    )
    runp.add_argument(
        "--allow-gaps",
        action="store_true",
        help="under --source nse: replay a range that holds a day that is neither a session nor a holiday",
    )
    runp.add_argument(
        "--stopped-recovery",
        type=float,
        default=None,
        metavar="F",
        help="under --source nse: what a holding that stopped trading is written down to, as a part of its last "
        f"close from 0 to 1 (default {DEFAULT_STOPPED.recovery}); an assumption, which 0 and 1 bound",
    )
    runp.add_argument(
        "--write-down-after",
        type=int,
        default=None,
        metavar="N",
        help="under --source nse: write a holding down at the close of its Nth session without a trade "
        f"(default {DEFAULT_STOPPED.write_down_after})",
    )
    runp.add_argument(
        "--write-off-after",
        type=int,
        default=None,
        metavar="N",
        help="under --source nse: write it off at the close of its Nth, and take its written-down value into cash "
        f"(default {DEFAULT_STOPPED.write_off_after})",
    )
    comp = sub.add_parser("compare", help="print the summaries of labelled runs side by side")
    comp.add_argument("labels", nargs="+")
    args = parser.parse_args(argv)

    configure_logging("INFO")
    try:
        settings = Settings.from_env()
    except SettingsError as exc:
        logger.error("%s", exc)
        return 2
    configure_logging(settings.log_level)

    if args.command == "warm":
        universe: set[str] = set()
        if not args.index_only:  # the universe is NSE's list, fetched and saved: a warm of the index reads none
            universe = NseArchives(settings).symbols()
            if not universe:
                logger.error("Empty universe; nothing to warm")
                return 1
        counts: dict[str, int] = {}
        failure: BaseException | None = None
        try:
            broker = authenticate(settings)
            counts = warm_cache(
                broker,
                settings,
                universe,
                history_days=args.history_days,
                today=datetime.now(IST).date(),
                indices=args.index,
                index_only=args.index_only,
            )
        except (Exception, KeyboardInterrupt) as exc:
            # Only kept here, and dealt with below, where no error is being handled: what is raised while
            # one is carries it along, and Python prints the two together, text and all (ADR-050)
            failure = exc
        if isinstance(failure, KeyboardInterrupt):
            raise KeyboardInterrupt  # a new one: the one that came may have landed while an error of Kite's was handled
        if isinstance(failure, NoIndexFetched):
            logger.error("%s", failure)
            return 1
        if failure is not None:
            # The one other command that logs in. An error of Kite's ends it as it ends the weekly run: by its
            # description and its frames, and never by its text, which Python would print (ADR-050)
            logger.error("Warm failed: %s\n%s", describe(failure), traced(failure))
            return 1
        if args.index_only:
            logger.info(
                "Warm of the index alone: %d tokens fetched in %d requests into %s. No share was asked for",
                counts["tokens"],
                counts["requests"],
                settings.cache_dir,
            )
            return 0
        logger.info(
            "Warm: %d instruments saved, %d tokens fetched in %d requests into %s",
            counts["instruments"],
            counts["tokens"],
            counts["requests"],
            settings.cache_dir,
        )
        return 0

    if args.command == "run":
        try:
            replays = _assemble(settings, args)  # every replay is built before one is written
            dirs = destinations(settings, replays, args.label, combined=bool(args.weekdays))
            refuse_other_source(source_of(replays[0]), dirs)  # and every directory looked at
        except (FileNotFoundError, ValueError, nse_history.Unreadable) as exc:
            logger.error("%s", exc)
            return 1
        summaries = []
        for bt, out_dir in zip(replays, dirs[: len(replays)], strict=True):
            logger.info(
                "Replaying %d run dates from %s to %s into %s", len(bt.dates), bt.dates[0], bt.dates[-1], out_dir
            )
            try:
                summaries.append(simulate(bt, out_dir))
            except nse_history.Unreadable as exc:  # a candle file is read when a date first asks for it
                logger.error("%s: stopped, and no result is written: %s", bt.label, exc)
                return 1
        if args.weekdays:
            combined = combine(args.label, summaries)
            write_combined(dirs[-1], combined)
            summaries.append(combined)
        print(summaries[0]["note"])
        print(compare_table(summaries))
        return 0

    summaries = []
    for label in args.labels:
        try:
            summaries.append(json.loads(find_summary(settings, label).read_text()))
        except FileNotFoundError as exc:
            logger.error("%s", exc)
            return 1
    for note in notes(summaries):
        print(note)
    line = differently_line(summaries)
    if line:
        print(line)
    print(compare_table(summaries))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
