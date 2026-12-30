"""The strategy's parameters as one frozen value (ADR-021).

Two kinds of number meet here. The constants the code fixes: the momentum
lookbacks and their weights, the regression window, the two moving-average
periods, trading days in a year, the share floor. And the knobs the operator
sets through ``Settings`` (ADR-007): the ATR period, the risk factor, the
weight cap, the rebalance's interval and the trim's line (ADR-043), the
two ranking cut-offs, for a buy and for a holding (ADR-045), the stop multiple,
the ATR and gap filters, the price-band floor (ADR-034), the most-traded
universe (ADR-044, ADR-052).
A rule is a function of a snapshot and one of these, so the live run builds
one from its settings and a backtest builds variants without touching the
environment.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

from stocks_on_the_move.settings import (
    HOLD_CUT_OFF_TOO_LOW,
    HOLD_RANK_TOO_LOW,
    NOTHING_LIMITS_A_HOLDING,
    TRIM_TOO_LOW,
    Settings,
)


def _setting_default(name: str) -> Any:
    """The default ``Settings`` gives a knob, so the two never drift apart."""
    return Settings.model_fields[name].default


@dataclass(frozen=True)
class StrategyParams:
    # ── fixed by the strategy; changing one is a strategy ADR with backtest evidence (ADR-016) ──
    # The blend's lookbacks and weights: a plain sum of the three returns, without R², since e5fe55e.
    # Only score="blend" weighs the returns; lookback_long also sets the history a name needs under either score.
    lookback_short: int = 21
    lookback_mid: int = 63
    lookback_long: int = 126
    weight_short: float = 1
    weight_mid: float = 1
    weight_long: float = 1
    reg_lookback: int = 90
    # Which momentum score ranks the universe: the book's annualised regression slope times R², the live default
    # since 4d5c7ab (2026-09-14), or the trailing-return blend that was used before it. The backtest compares them.
    # ADR-028, which proposed the slope, is Rejected and ADR-030 is Proposed: the default is ahead of its record.
    score: Literal["blend", "slope"] = "slope"
    # Which names the ranking list holds: every name that has a score, each carrying whether it may be
    # bought, or only those that pass every entry filter (ADR-033). The universe scope is the live default:
    # a name's place is its momentum, and the qualification only decides whether step 11 may open it.
    rank_scope: Literal["qualified", "universe"] = "universe"
    gap_lookback: int = 90  # trading days the gap filter looks back over (ADR-025)
    turnover_lookback: int = 126  # the name's own candles the median turnover is taken over (ADR-044)
    trend_ma_period: int = 100  # a stock must close above this simple moving average to be ranked (ADR-024)
    regime_ma_period: int = 200  # the index must close above this simple moving average for buys
    trading_days_yr: int = 250
    min_shares: int = 1

    # ── the operator's knobs, from Settings (ADR-007) ──
    atr_period: int = _setting_default("atr_period")
    risk_factor: float = _setting_default("risk_factor")
    max_weight: float = _setting_default("max_weight")
    # a size rebalance is due this many days after the last; 0 switches it off (ADR-043)
    resize_after_days: int = _setting_default("resize_after_days")
    # a holding above this fraction of equity is sold down to max_weight of it; 0 and 1 never trim (ADR-043)
    trim_above_weight: float = _setting_default("trim_above_weight")
    cut_off_pct: float = _setting_default("cut_off_pct")  # nothing is bought beyond this fraction of the ranking
    # a holding is sold beyond this one; 0 is the same as cut_off_pct, and `hold_cut_off` reads it (ADR-045)
    hold_cut_off_pct: float = _setting_default("hold_cut_off_pct")
    exit_multiple: float = _setting_default("exit_multiple")
    max_atr_pct: float = _setting_default("max_atr_pct")
    max_gap_pct: float = _setting_default("max_gap_pct")
    min_position_fraction: float = _setting_default("min_position_fraction")
    min_price_band_pct: float = _setting_default("min_price_band_pct")
    # The most-traded universe (ADR-052): with a count of 0 it is off, and the other two then do nothing
    universe_most_traded: int = _setting_default("universe_most_traded")
    universe_hold_rank: int = _setting_default("universe_hold_rank")
    universe_min_price: float = _setting_default("universe_min_price")

    def __post_init__(self) -> None:
        """What a rule cannot be asked with, however the value came: ``--set`` passes no setting (ADR-044)."""
        if self.turnover_lookback < 1:
            raise ValueError("turnover_lookback is a number of candles, 1 or more")
        # a whole number, whoever builds this: half a day would be due on every run, and True is an int
        if not isinstance(self.resize_after_days, int) or isinstance(self.resize_after_days, bool):
            raise ValueError("resize_after_days is a whole number of days")
        if self.resize_after_days < 0:
            raise ValueError("resize_after_days is a number of days, 0 or more")
        if not 0 < self.max_weight <= 1:  # refuses what is no number as well, which compares with nothing
            raise ValueError("max_weight is a fraction of equity, above 0 and at most 1")
        if not 0 <= self.trim_above_weight <= 1:
            raise ValueError("trim_above_weight is a fraction of equity, from 0 to 1")
        if 0 < self.trim_above_weight < 1 and self.trim_above_weight <= self.max_weight:
            raise ValueError(TRIM_TOO_LOW)
        if self.resize_after_days == 0 and self.trim_above_weight == 0:
            raise ValueError(NOTHING_LIMITS_A_HOLDING)
        if not 0 < self.cut_off_pct <= 1:
            raise ValueError("cut_off_pct is a fraction of the ranking, above 0 and at most 1")
        if not 0 <= self.hold_cut_off_pct <= 1:
            raise ValueError("hold_cut_off_pct is a fraction of the ranking, from 0 to 1")
        if 0 < self.hold_cut_off_pct < self.cut_off_pct:
            raise ValueError(HOLD_CUT_OFF_TOO_LOW)
        if self.universe_most_traded < 0 or self.universe_hold_rank < 0:
            raise ValueError("universe_most_traded and universe_hold_rank are 0 or more")
        if not (math.isfinite(self.universe_min_price) and self.universe_min_price >= 0):
            raise ValueError("universe_min_price is a finite number of rupees, 0 or more")
        if 0 < self.universe_hold_rank < self.universe_most_traded:
            raise ValueError(HOLD_RANK_TOO_LOW)

    @classmethod
    def from_settings(cls, settings: Settings) -> StrategyParams:
        """The live run's parameters: the code's constants and the operator's knobs."""
        return cls(
            atr_period=settings.atr_period,
            risk_factor=settings.risk_factor,
            max_weight=settings.max_weight,
            resize_after_days=settings.resize_after_days,
            trim_above_weight=settings.trim_above_weight,
            cut_off_pct=settings.cut_off_pct,
            hold_cut_off_pct=settings.hold_cut_off_pct,
            exit_multiple=settings.exit_multiple,
            max_atr_pct=settings.max_atr_pct,
            max_gap_pct=settings.max_gap_pct,
            min_position_fraction=settings.min_position_fraction,
            min_price_band_pct=settings.min_price_band_pct,
            universe_most_traded=settings.universe_most_traded,
            universe_hold_rank=settings.universe_hold_rank,
            universe_min_price=settings.universe_min_price,
        )

    @property
    def trims(self) -> bool:
        """Whether a run looks for holdings to trim: 0 is off, and 1 says that no limit is wanted (ADR-043)."""
        return 0 < self.trim_above_weight < 1

    @property
    def hold_cut_off(self) -> float:
        """The worst percentile a holding is kept at: the one given, else the entry's (ADR-045)."""
        return self.hold_cut_off_pct or self.cut_off_pct

    @property
    def hold_rank(self) -> int:
        """The last place by turnover a holding is kept at: the one given, else one and a half times the count."""
        return self.universe_hold_rank or self.universe_most_traded * 3 // 2

    @property
    def history_days(self) -> int:
        """Candles a stock needs before any rule looks at it, and the window one snapshot is built from.

        With the most-traded universe on, never fewer than the turnover is taken over: a shorter window would
        leave every name without a figure, and the ranking empty (ADR-044).
        """
        turnover = self.turnover_lookback if self.universe_most_traded else 0
        return max(self.trend_ma_period, self.lookback_long + 1, self.reg_lookback + 1, turnover)

    @property
    def regime_history_days(self) -> int:
        """Candles the regime's index read asks for: the average's period and 60 more (ADR-041).

        The store turns a count of candles into a calendar window. The window for the period alone has held
        fewer sessions than the period in a year of many holidays; with 60 more it never has since 2008.
        """
        return self.regime_ma_period + 60

    @property
    def score_history(self) -> int:
        """Closes the composite score needs."""
        return max(self.lookback_long, self.reg_lookback) + 1

    @property
    def stop_window(self) -> int:
        """Closes the trailing stop's rolling high looks back over."""
        return max(self.atr_period, 2 * self.atr_period)
