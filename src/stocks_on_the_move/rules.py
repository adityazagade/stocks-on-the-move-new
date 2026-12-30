"""The strategy's rules as pure functions of a snapshot and the parameters (ADR-020, ADR-021).

Regime, the filter chain and the ranking, the exit rules with the trailing
stop, ATR sizing. Nothing here reads candles, prices, settings or the broker;
the pipeline gathers one ``Snapshot`` per instrument and hands it in, with
the price bands the entry rules read (ADR-034). A backtest calls the same
functions.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

import numpy as np

from stocks_on_the_move.indicators import Snapshot, SnapshotError
from stocks_on_the_move.params import StrategyParams
from stocks_on_the_move.universe import NO_BANDS, NO_MARKET_SERIES, NON_COMPLIANT_SERIES, PriceBands, series_of

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RankItem:
    """One ranked instrument: its score, the regression it came from, and the closes the exit rules read.

    ``qualified`` is whether the entry filters let it be bought, and ``reason``
    the first one it failed if they did not (ADR-033). A disqualified name still
    takes the place its momentum earns it; only the buy step reads the flag.
    """

    symbol: str
    score: float
    annual_slope: float
    r2: float
    close: float
    ma100: float
    qualified: bool = True
    reason: str | None = None


# ── 1 ▸ index regime ─────────────────────────────────────────────────────
@dataclass(frozen=True)
class Regime:
    """The index against its long moving average: ``bull`` gates new buys, never sells."""

    bull: bool
    last: float
    ma200: float


RegimeCheck = Literal["answered", "enough", "complete", "recent"]


class SizingError(ValueError):
    """A name cannot be sized. A class of the package's own, so that its line in the log keeps its words (ADR-050)."""


class RegimeReadError(ValueError):
    """The index read cannot be believed, so the run has no regime to decide on and ends there (ADR-041).

    ``check`` names the one it failed. ``enough`` and ``complete`` are made here, on the snapshot;
    ``answered`` and ``recent`` need the candle source and the run's date, and the pipeline makes them.
    """

    def __init__(self, check: RegimeCheck, message: str) -> None:
        super().__init__(message)
        self.check: RegimeCheck = check


def missing_closes(index: Snapshot, params: StrategyParams) -> int:
    """How many of the closes the regime's average is taken over are not a finite number (ADR-041)."""
    wanted = min(index.rows, params.regime_ma_period)
    held = index.closes[-wanted:] if wanted else index.closes[:0]
    return wanted - int(np.isfinite(held).sum())


def regime(index: Snapshot, params: StrategyParams) -> Regime:
    """Bull when the index's last close is above its ``regime_ma_period``-day simple moving average (ADR-024).

    The average is of exactly that many closes, the last ones, however long the frame. A frame with fewer
    candles, or with a close among them that is not a number, is refused: a mean of the closes that came
    is a different average, and a missing last close would read as a bear (ADR-041).
    """
    period = params.regime_ma_period
    if index.rows < period:
        raise RegimeReadError(
            "enough", f"not enough index candles for the {period}-day average: {index.rows} of {period}"
        )
    missing = missing_closes(index, params)
    if missing:
        raise RegimeReadError("complete", f"{missing} of the last {period} index closes missing")
    return Regime(index.last > index.ma200, index.last, index.ma200)


# ── 2 ▸ filter chain and ranking ─────────────────────────────────────────
@dataclass(frozen=True)
class Evaluation:
    """Why an instrument was ranked or excluded, with the metrics known at that point (universe.csv).

    ``turnover`` is the snapshot's median rupee turnover, whatever became of the name, ``None`` where it has no
    figure; ``turnover_rank`` is its place by it, which only ``by_turnover`` can give (ADR-044). ``outside`` is
    the score of a name ``most_traded`` leaves out: it has one, and no place in the ranking, so ``rank`` is ``None``.
    """

    symbol: str
    token: int
    rank: RankItem | None = None
    reason: str | None = None
    last: float | None = None
    ma100: float | None = None
    avg_vol_20: float | None = None
    atr: float | None = None
    atr_pct: float | None = None
    max_gap: float | None = None
    turnover: float | None = None
    turnover_rank: int | None = None
    outside: RankItem | None = None

    @property
    def status(self) -> str:
        """``ranked`` when it may be bought, ``disqualified`` when it has a score but failed an entry filter,
        ``excluded`` when there is no score to place it by at all (ADR-033), or it is outside the most-traded
        names and is not placed (ADR-044)."""
        if self.rank is None:
            return "excluded"
        return "ranked" if self.rank.qualified else "disqualified"

    def row(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "token": self.token,
            "status": self.status,
            "reason": self.reason,
            "last": self.last,
            "ma100": self.ma100,
            "avg_vol_20": self.avg_vol_20,
            "atr": self.atr,
            "atr_pct": self.atr_pct,
            "max_gap": self.max_gap,
            "turnover": self.turnover,
            "turnover_rank": self.turnover_rank,
        }


def band_disqualification(symbol: str, params: StrategyParams, bands: PriceBands) -> str | None:
    """``price_band`` when the daily band is below the floor; the series stands in when no bands came (ADR-034).

    With the floor at zero the rule is off. On the fallback rung — no fresh
    list and no copy — every series without market orders is refused as
    ``price_band:fallback``, stricter than the rule it stands in for and
    saying so. A name the list does not know passes: the list covers the
    universe, and a miss is a symbol quirk, not a band.
    """
    if params.min_price_band_pct <= 0:
        return None
    if bands.fallback:
        return "price_band:fallback" if series_of(symbol) in NO_MARKET_SERIES else None
    band = bands.band_of(symbol)
    if band is not None and band < params.min_price_band_pct:
        return "price_band"
    return None


def disqualification(snap: Snapshot, params: StrategyParams, bands: PriceBands = NO_BANDS) -> str | None:
    """The first entry filter a scoreable name fails, or ``None`` when it may be bought.

    In order: the issuer's series and the price band, which say whether the
    exchange will trade the name at all (ADR-034); then close above the trend
    average (ADR-024), ATR as a fraction of price, the gap filter (ADR-025),
    and the trailing stop (ADR-046). These say whether a name is worth opening
    a position in. The trend average, the gap rule and the stop also say
    something about closing one (ADR-033), and the run does not buy on a close
    its own stop would sell on.
    """
    if series_of(snap.symbol) in NON_COMPLIANT_SERIES:
        return "non_compliant"
    if (reason := band_disqualification(snap.symbol, params, bands)) is not None:
        return reason
    if snap.last <= snap.ma100:
        return "below_ma100"
    if math.isnan(snap.atr) or (snap.last > 0 and snap.atr / snap.last > params.max_atr_pct):
        return "atr_pct"
    if not math.isnan(snap.max_gap) and snap.max_gap >= params.max_gap_pct:
        return "gap"
    return stop_disqualification(snap, params)


def stop_disqualification(snap: Snapshot | None, params: StrategyParams) -> str | None:
    """Why the trailing stop keeps new money out of a name, on its last close; ``None`` when it does not (ADR-046).

    ``trailing_stop`` when the last close is below the level, as the exit has
    it, and ``no_stop`` when there is no level: what the run could not stop
    out of, it does not buy.
    """
    level = stop_level(snap, params)
    if snap is None or level is None:
        return "no_stop"
    return "trailing_stop" if snap.last < level else None


def evaluate(snap: Snapshot, params: StrategyParams, bands: PriceBands = NO_BANDS) -> Evaluation:
    """Score one snapshot, and say whether the entry filters let it be bought (ADR-033, ADR-034).

    A name is *rankable* when there is a momentum score to place it by. When
    there is not — the snapshot failed to build (``error:<type>``), the history
    is short (``history``), or the score came back ``nan``
    (``insufficient_data``) — it is excluded, carries no ``RankItem``, and a
    holding in that state exits as ``unranked:<cause>``. A rankable name always
    gets its ``RankItem``, with ``qualified`` and the first entry filter it
    failed, if any, recorded on it rather than used to drop it.
    """
    sym, tok = snap.symbol, snap.token
    last: float | None = None
    ma100: float | None = None
    avg_vol_20: float | None = None
    atr_value: float | None = None
    atr_pct: float | None = None
    max_gap: float | None = None
    turnover = None if math.isnan(snap.median_turnover) else snap.median_turnover

    def verdict(*, rank: RankItem | None = None, reason: str | None = None) -> Evaluation:
        return Evaluation(sym, tok, rank, reason, last, ma100, avg_vol_20, atr_value, atr_pct, max_gap, turnover)

    if snap.error is not None:
        return verdict(reason=f"error:{snap.error_type}")
    if not snap.enough_history:
        return verdict(reason="history")

    # Every metric, whatever fails: a disqualified name still reports its numbers in universe.csv
    last = snap.last
    ma100 = snap.ma100
    avg_vol_20 = snap.avg_vol_20
    atr_value = snap.atr
    atr_pct = atr_value / last if last > 0 else math.nan
    max_gap = snap.max_gap

    if math.isnan(snap.score):
        logger.warning("Not enough data to rank for %s", sym)
        return verdict(reason="insufficient_data")
    reason = disqualification(snap, params, bands)
    item = RankItem(
        sym,
        float(snap.score),
        float(snap.annual_slope),
        float(snap.r2),
        last,
        ma100,
        qualified=reason is None,
        reason=reason,
    )
    return verdict(rank=item, reason=reason)


def by_turnover(evaluations: Iterable[Evaluation]) -> list[Evaluation]:
    """The same names in the same order, each that has a turnover with its place by it: 1 for the highest (ADR-044).

    Equal figures go by symbol, in alphabetical order. A name with no figure has no place and takes none.
    """
    evaluations = list(evaluations)
    with_figure = [e for e in evaluations if e.turnover is not None]
    with_figure.sort(key=lambda e: (-(e.turnover or 0.0), e.symbol))
    places = {e.symbol: place for place, e in enumerate(with_figure, start=1)}
    return [replace(e, turnover_rank=places.get(e.symbol)) for e in evaluations]


def left_out(turnover_rank: int | None, close: float, params: StrategyParams) -> str | None:
    """Why a name is not one of the most traded that may be bought, or ``None`` when it is (ADR-044).

    ``turnover`` for a place beyond the count or none at all; ``price`` when only the close, under the floor,
    keeps it out. The next name down does not take the place of one the price keeps out.
    """
    if turnover_rank is None or turnover_rank > params.universe_most_traded:
        return "turnover"
    return None if close >= params.universe_min_price else "price"


def most_traded(evaluations: Iterable[Evaluation], params: StrategyParams) -> list[Evaluation]:
    """The same names, those with a score that are outside the most traded taken out of the ranking (ADR-044).

    With the count at 0 the rule is off and nothing changes. A name with no score keeps the reason it has none;
    one the rule takes out reads ``turnover`` or ``price`` in place of whatever an entry filter said of it, and
    its score goes to ``outside``, where a holding is still judged by it.
    """
    if not params.universe_most_traded:
        return list(evaluations)
    narrowed = []
    for e in evaluations:
        if e.rank is not None and (reason := left_out(e.turnover_rank, e.rank.close, params)) is not None:
            e = replace(e, rank=None, reason=reason, outside=replace(e.rank, qualified=False, reason=reason))
        narrowed.append(e)
    return narrowed


def rank(evaluations: Iterable[Evaluation], params: StrategyParams) -> list[RankItem]:
    """The ranking list, best score first (ADR-033).

    Under ``rank_scope="universe"`` it is every name that has a score, each
    carrying whether it may be bought; under ``"qualified"``, the default, only
    the names that pass every entry filter, as the strategy has always ranked.
    """
    ranks = [e.rank for e in evaluations if e.rank is not None]
    if params.rank_scope == "qualified":
        ranks = [r for r in ranks if r.qualified]
    return sorted(ranks, key=lambda r: r.score, reverse=True)


def unrankable(evaluations: Iterable[Evaluation]) -> list[tuple[str, str]]:
    """``(symbol, reason)`` for the names with no score to place them by, for the tail of ranking.csv.

    They are listed, never scored: a fabricated score is a position in the
    ranking that was assigned rather than measured, and where it would land
    moves with the market (ADR-033, Option 4).
    """
    return [(e.symbol, e.reason or "unknown") for e in evaluations if e.rank is None and e.outside is None]


@dataclass(frozen=True)
class Unplaced:
    """A holding on the list that the ranking does not hold, with the most-traded universe on (ADR-044).

    ``reason`` is the one ``universe.csv`` gives it. ``kept`` is its score, for one that is outside the most
    traded and still within the hold rank: it is judged at ``pct_rank``, the percentile that score would have,
    which is ``None`` when the ranking is empty and there is nothing to be a share of.
    """

    reason: str
    kept: RankItem | None = None
    pct_rank: float | None = None


def unplaced(
    evaluations: Iterable[Evaluation], ranks: Sequence[RankItem], held: Collection[str], params: StrategyParams
) -> dict[str, Unplaced]:
    """Every holding on the list that is not in the ranking, by symbol; nothing with the rule off (ADR-044).

    The percentile is one more than the ranked names with a strictly higher score, over the count of the ranking,
    and never more than 1. The holding itself is in neither, so no other name's place depends on it.
    """
    if not params.universe_most_traded:
        return {}
    placed = {r.symbol for r in ranks}
    found = {}
    for e in evaluations:
        if e.symbol not in held or e.symbol in placed:
            continue
        kept = pct = None
        if e.outside is not None and e.turnover_rank is not None and e.turnover_rank <= params.hold_rank:
            kept = e.outside
            above = sum(1 for r in ranks if r.score > kept.score)
            pct = min((above + 1) / len(ranks), 1.0) if ranks else None
        found[e.symbol] = Unplaced(e.reason or "unknown", kept, pct)
    return found


# ── 3 ▸ ATR position size ────────────────────────────────────────────────
@dataclass(frozen=True)
class Sizing:
    """The ATR position size and the two quantities it was the smaller of (sizing.csv)."""

    price: float
    atr: float
    risk_qty: float
    cap_qty: float
    target_qty: int


def size(snap: Snapshot, account_equity: float, params: StrategyParams) -> Sizing:
    """ATR-based risk parity sizing with the weight cap on dynamic equity.

    risk_qty = account_equity × risk_factor / ATR; cap_qty = account_equity × max_weight / price;
    target_qty = floor(min(risk_qty, cap_qty)), never negative.
    """
    if snap.error is not None:
        raise SnapshotError(snap.error)
    if snap.rows <= params.atr_period:
        raise SizingError("Not enough candles for ATR")
    atr_value = snap.atr
    if not atr_value or atr_value <= 0:
        raise SizingError("ATR zero")
    risk_qty = (account_equity * params.risk_factor) / atr_value
    price = snap.last
    cap_qty = (account_equity * params.max_weight) / price if price > 0 else 0.0
    return Sizing(price, atr_value, risk_qty, cap_qty, max(math.floor(min(risk_qty, cap_qty)), 0))


# ── 4 ▸ exit rules ───────────────────────────────────────────────────────
def stop_level(snap: Snapshot | None, params: StrategyParams) -> float | None:
    """The trailing stop at the last close: the rolling high close less n ATRs, or ``None`` when there is none.

    There is none without a snapshot, with too few candles for the ATR or for
    the high, and without an ATR. A level below nought is one like any other.
    """
    if snap is None or snap.error is not None or snap.rows < params.atr_period + 1:
        return None
    level = snap.rolling_high - params.exit_multiple * snap.atr
    return level if math.isfinite(level) else None


def price_refusal(snap: Snapshot | None, price: float, params: StrategyParams) -> str | None:
    """Why a buy at ``price`` is not made: ``below_stop``, ``no_stop``, or ``None`` when it may be (ADR-046).

    The level is the stop at the last close. ``price`` is what the order goes
    out at, of a day the candles do not reach yet.
    """
    level = stop_level(snap, params)
    if level is None:
        return "no_stop"
    return "below_stop" if price < level else None


def trailing_stop(snap: Snapshot | None, params: StrategyParams) -> tuple[bool, float | None]:
    """(hit, stop level) for the n×ATR trailing stop under the rolling high close."""
    if snap is None or snap.error is not None or snap.rows < params.atr_period + 1:
        logger.warning("Not enough candles for trailing stop")
        return False, None
    level = stop_level(snap, params)
    return level is not None and snap.last < level, level


@dataclass(frozen=True)
class ExitCheck:
    """Which exit rules fired for a holding (exits.csv); ``sell`` when any did."""

    reasons: tuple[str, ...]
    stop_level: float | None = None

    @property
    def sell(self) -> bool:
        return bool(self.reasons)


def exit_check(
    snap: Snapshot | None,
    rank: RankItem | None,
    pct_rank: float,
    params: StrategyParams,
    *,
    unranked_cause: str | None = None,
) -> ExitCheck:
    """Every exit rule, evaluated: ``unranked``, ``rank_cutoff``, ``below_ma100``, ``gap``, ``trailing_stop``.

    All rules are checked so the artifact shows every reason; the decision is the
    OR of them. The percentile is held against the hold cut-off, which is wider
    than the one a buy needs unless it is set otherwise (ADR-045). An unranked
    holding needs no snapshot; when the caller knows why it was excluded, the
    reason reads ``unranked:<cause>`` (ADR-025).

    The gap rule is stated here rather than inherited from the ranking, so that
    a gapped name that now takes its place in the ranking still exits on it
    (ADR-025's Option 4 stays rejected; ADR-033). The ATR ceiling is not here:
    it was chosen to keep a name out of a new position, not as a reason to close
    a working one.
    """
    if rank is None:
        return ExitCheck((f"unranked:{unranked_cause}" if unranked_cause else "unranked",))
    reasons = []
    if pct_rank > params.hold_cut_off:
        reasons.append("rank_cutoff")
    if rank.close <= rank.ma100:
        reasons.append("below_ma100")
    if snap is not None and snap.error is None and not math.isnan(snap.max_gap) and snap.max_gap >= params.max_gap_pct:
        reasons.append("gap")
    hit, level = trailing_stop(snap, params)
    if hit:
        reasons.append("trailing_stop")
    return ExitCheck(tuple(reasons), level)
