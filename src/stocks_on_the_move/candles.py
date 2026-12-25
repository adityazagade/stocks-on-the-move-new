"""Per-instrument daily-candle cache with incremental, self-correcting fetches (ADR-008).

This is ``momentum.candles_df`` as a class that owns its broker and its cache
directory, so the strategy no longer reaches for module state to get candles.
The store does not pace its downloads: the broker does (ADR-036). It serves
only candles dated before the run's date, and asks Kite about a token once per
date (ADR-037).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from stocks_on_the_move.broker import Broker

logger = logging.getLogger(__name__)

EXTRA_DAYS_PAD = 75
OVERLAP_DAYS_FOR_CHECK = 30
CHECKLIST_PREFIX = "checked-"  # checked-YYYY-MM-DD.txt: the tokens checked against Kite on that date (ADR-037)


IST = ZoneInfo("Asia/Kolkata")


def _ist_today() -> date:
    """The date in IST, the one clock the whole program keeps (ADR-018)."""
    return datetime.now(IST).date()


def _ist_days(df: pd.DataFrame) -> pd.Series:
    return pd.to_datetime(df["date"], utc=True).dt.tz_convert("Asia/Kolkata").dt.date


def slice_by_date(df: pd.DataFrame, start_d: date, end_d: date) -> pd.DataFrame:
    if df.empty:
        return df
    d = _ist_days(df)
    return df[(d >= start_d) & (d <= end_d)].reset_index(drop=True)


def before(df: pd.DataFrame, day: date) -> pd.DataFrame:
    """The candles dated before ``day``: the only ones a run on ``day`` may see or keep (ADR-037)."""
    if df.empty:
        return df
    return df[_ist_days(df) < day].reset_index(drop=True)


def last_day(df: pd.DataFrame) -> date | None:
    """The IST date of the frame's last candle, the one a snapshot's ``last`` is the close of; ``None`` when empty."""
    return None if df.empty else _ist_days(df.tail(1)).iloc[0]


class NoAnswerError(RuntimeError):
    """Kite had no rows for the refresh of a cached file, and the caller asked not to be served the file (ADR-041)."""


class CandleSource(Protocol):
    """Where the pipeline reads candles: the cache below, or a replay over it (ADR-023).

    ``must_answer`` is for a read the run will not decide on unless somebody vouched for it today: with it
    the store raises ``NoAnswerError`` where it would have served a cached file Kite gave nothing new for
    (ADR-041). A source that asks nobody takes the keyword and ignores it.
    """

    def get(self, token: int, days: int, *, must_answer: bool = False) -> pd.DataFrame: ...


def window(days: int, end_d: date) -> tuple[date, date]:
    """The calendar window ``get(token, days)`` slices: ``days`` plus a pad, ending on ``end_d``.

    ``end_d`` is the day before the run's date, for the store and for the replay alike (ADR-037).
    """
    extra = max(days // 2, EXTRA_DAYS_PAD)
    return end_d - timedelta(days=days + extra), end_d


class CandleStore:
    """``get(token, days)`` returns about ``days`` daily candles dated before today, served from a CSV per token.

    A run decides on the candles that were complete before its date (ADR-037):
    the window ends the day before ``today()``, Kite is never asked for today's
    candle, and none is returned or written. Each token is checked against Kite
    once per date and then named on that date's checklist in the cache
    directory, ``checked-YYYY-MM-DD.txt``; a token on today's checklist is
    served from its file with no broker call. A file is current because it was
    checked today, never because of the date of its last row. ``refresh`` throws
    today's checklist away when the store first looks at it, so every token is
    checked once more (``REFRESH_CANDLES``).

    - Checked today, and the file is there: no broker call.
    - No cache: fetch the full window and write it. The checklist is not taken
      on trust for a file that is missing.
    - Cache from an earlier date: re-fetch the last 30 cached days plus the gap
      and compare the first overlapping close; a mismatch means a split or bonus
      rewrote history, so the file is deleted and the full window fetched again.
      Otherwise merge.
    - Cache from an earlier date, and Kite answers that re-fetch with no rows:
      the cached candles are served, stale by as long as the file is old, and
      the token goes on the checklist. The re-fetch reaches 30 days behind the
      last cached candle, so a healthy answer always has rows. With
      ``must_answer`` the store raises ``NoAnswerError`` instead, serves
      nothing and leaves the token off the checklist, so the next read asks
      again. The regime's index is read that way (ADR-041); the stocks are not.
    """

    def __init__(
        self,
        broker: Broker,
        cache_dir: Path,
        *,
        today: Callable[[], date] = _ist_today,
        refresh: bool = False,
    ) -> None:
        self._broker = broker
        self._cache_dir = cache_dir
        self._today = today
        self._refresh = refresh
        self._checked: set[int] = set()
        self._checked_on: date | None = None  # the date ``_checked`` was read for
        self._checklist_lost = False  # a checklist that could not be written is not tried again

    @property
    def cache_dir(self) -> Path:
        return self._cache_dir

    # -- the checklist: which tokens were checked against Kite on a date --------
    def checklist_path(self, day: date) -> Path:
        return self._cache_dir / f"{CHECKLIST_PREFIX}{day.isoformat()}.txt"

    def _checked_today(self, today: date) -> set[int]:
        if self._checked_on != today:
            self._checked, self._checked_on = self._read_checklist(today), today
        return self._checked

    def _read_checklist(self, today: date) -> set[int]:
        path = self.checklist_path(today)
        if self._refresh:
            logger.info("REFRESH_CANDLES is set: every candle file is checked against Kite again")
        try:
            if not path.exists():
                return set()
            if self._refresh:
                path.unlink()
                return set()
            complete, _, fragment = path.read_text().rpartition("\n")
            if fragment:
                # A run that died while writing left half a line. It names no token, and the next line
                # written must not join it.
                path.write_text(f"{complete}\n" if complete else "")
            return {int(line) for line in complete.split() if line.isdigit()}
        except OSError as exc:
            logger.warning("Could not read the candle checklist %s (%s); every file is checked again", path, exc)
            return set()

    def _mark_checked(self, token: int, today: date) -> None:
        """Name the token on today's checklist; other dates' checklists go when today's is first written."""
        self._checked_today(today).add(token)
        if self._checklist_lost:
            return
        path = self.checklist_path(today)
        try:
            if not path.exists():
                for old in self._cache_dir.glob(f"{CHECKLIST_PREFIX}*.txt"):
                    old.unlink()
            with path.open("a") as fh:
                fh.write(f"{token}\n")
        except OSError as exc:  # the checklist only saves requests; losing it must not lose the candles
            self._checklist_lost = True
            logger.warning(
                "Could not write the candle checklist %s (%s); the next run today will download again", path, exc
            )

    # -- fetching -------------------------------------------------------------
    def _fetch(self, token: int, start_d: date, end_d: date, today: date) -> pd.DataFrame:
        df = pd.DataFrame(self._broker.historical_data(token, start_d, end_d, "day"))
        if not df.empty:
            df["date"] = pd.to_datetime(df["date"])
            df = before(df, today)  # asked for nothing later; never keep it if it comes
        return df

    def _fetch_full(self, token: int, start_d: date, end_d: date, today: date) -> pd.DataFrame:
        logger.info("No cache for token %d. Fetching full history.", token)
        df = self._fetch(token, start_d, end_d, today)
        if not df.empty:
            df.to_csv(self._cache_dir / f"{token}.csv", index=False)
        self._mark_checked(token, today)
        return df

    def get(self, token: int, days: int, *, must_answer: bool = False) -> pd.DataFrame:
        today = self._today()
        start_d, end_d = window(days, today - timedelta(days=1))
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file = self._cache_dir / f"{token}.csv"
        checked = token in self._checked_today(today)

        # --- Path 1: No cache exists; the checklist is not believed about a file that is not there ---
        if not cache_file.exists():
            return self._fetch_full(token, start_d, end_d, today)

        # --- Path 2: Cache exists, load it ---
        try:
            df_cached = pd.read_csv(cache_file, parse_dates=["date"])
        except pd.errors.EmptyDataError:
            logger.warning("Cache file for token %d is empty. Deleting and re-fetching.", token)
            cache_file.unlink()
            return self._fetch_full(token, start_d, end_d, today)

        # A row for today or later is a candle taken part of the way through its day by a run before
        # ADR-037; it is never used and never written back.
        df_cached = before(df_cached, today)
        if df_cached.empty:
            cache_file.unlink()
            return self._fetch_full(token, start_d, end_d, today)

        # Checked against Kite today already: no API call is needed.
        if checked:
            return slice_by_date(df_cached, start_d, end_d)

        # --- Path 3: Validate and update a cache last checked on an earlier date ---
        last_cached_date = df_cached["date"].max().date()
        validation_start_d = last_cached_date - timedelta(days=OVERLAP_DAYS_FOR_CHECK)
        df_recent = self._fetch(token, validation_start_d, end_d, today)

        if df_recent.empty:
            if must_answer:
                # Nobody vouched for this file today, so it is not served, and the token stays off the
                # checklist: the next read asks Kite again (ADR-041).
                raise NoAnswerError(
                    f"Kite returned no candles for token {token} between {validation_start_d} and {end_d}; "
                    f"the cache holds {len(slice_by_date(df_cached, start_d, end_d))} candles in the window, "
                    f"the last dated {last_cached_date}, and none is served"
                )
            # No new data from the API, return what we have in the cache.
            self._mark_checked(token, today)
            return slice_by_date(df_cached, start_d, end_d)

        # Merge to find the overlapping data for validation.
        merged = (
            pd.merge(df_cached, df_recent, on="date", suffixes=("_cached", "_fresh"), how="inner")
            .sort_values(by="date")
            .reset_index(drop=True)
        )

        # Validate the first day of the overlap. A mismatch implies a corporate action.
        if not merged.empty:
            first_day_cached = merged.at[0, "close_cached"]
            first_day_fresh = merged.at[0, "close_fresh"]

            if not np.isclose(first_day_cached, first_day_fresh):
                mismatch_date = merged.at[0, "date"].date()
                logger.warning(
                    "Mismatch on %s for token %d (Cached: %.2f vs Fresh: %.2f). "
                    "Invalidating cache due to likely corporate action.",
                    mismatch_date,
                    token,
                    first_day_cached,
                    first_day_fresh,
                )
                cache_file.unlink()
                return self._fetch_full(token, start_d, end_d, today)  # on the checklist only after this

        # --- Path 4: No mismatch found, perform a standard incremental update ---
        df_updated = (
            pd.concat([df_cached, df_recent], ignore_index=True)
            .drop_duplicates(subset="date", keep="last")
            .sort_values(by="date")
            .reset_index(drop=True)
        )
        df_updated.to_csv(cache_file, index=False)
        self._mark_checked(token, today)

        return slice_by_date(df_updated, start_d, end_d)
