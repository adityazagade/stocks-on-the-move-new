"""Pure computations on price series, and the snapshot that holds them (ADR-020, ADR-021).

Nothing here touches the broker, the candle store or the settings. A
``Snapshot`` is built once per instrument per run from its candle frame and
carries every derived value a rule reads, so the rules in ``rules.py`` are
functions of a snapshot and a ``StrategyParams`` and nothing else.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from stocks_on_the_move.broker import describe
from stocks_on_the_move.params import StrategyParams


def atr(df: pd.DataFrame, period: int) -> float:
    """Average True Range over *period* (simple mean), guarded for tiny frames."""
    if df.empty:
        return float("nan")
    h, lo, c = df["high"], df["low"], df["close"]
    prev_c = c.shift(1)
    tr = pd.concat([(h - lo).abs(), (h - prev_c).abs(), (lo - prev_c).abs()], axis=1).max(axis=1)
    tr = tr.iloc[1:]  # drop first NaN due to shift
    if tr.empty:
        return float("nan")
    n = min(period, len(tr))
    return float(tr.tail(n).mean())


def annualise(slope_day: float, trading_days_yr: int = 250) -> float:
    """Convert daily log-price slope to annualised simple return."""
    return math.exp(slope_day * trading_days_yr) - 1.0


def composite_momentum(closes: pd.Series, params: StrategyParams) -> tuple[float, float, float]:
    """Return (score, annual_slope, r2) or (nan, nan, nan) if insufficient data.

    With ``params.score == "slope"``, the default and the book's: the slope of a
    log-linear fit over ``reg_lookback`` days, annualised, times the fit's R²
    (ADR-028). With ``"blend"``: w_short·R_short + w_mid·R_mid + w_long·R_long, a
    weighted sum of the simple returns over the three lookbacks, without R².
    annual_slope and r2 are returned either way.
    """
    if len(closes) < params.score_history:
        return math.nan, math.nan, math.nan

    last = float(closes.iloc[-1])
    r_short = (last / float(closes.iloc[-(params.lookback_short + 1)])) - 1.0
    r_mid = (last / float(closes.iloc[-(params.lookback_mid + 1)])) - 1.0
    r_long = (last / float(closes.iloc[-(params.lookback_long + 1)])) - 1.0
    comp = params.weight_short * r_short + params.weight_mid * r_mid + params.weight_long * r_long

    y = np.log(closes.iloc[-params.reg_lookback :])
    x = np.arange(len(y), dtype=float)
    slope, intercept = np.polyfit(x, y, 1)
    y_hat = intercept + slope * x
    ss_res = float(((y - y_hat) ** 2).sum())
    ss_tot = float(((y - y.mean()) ** 2).sum())
    r2 = 1 - ss_res / ss_tot if ss_tot else 0.0

    annual = annualise(float(slope), params.trading_days_yr)
    score = comp if params.score == "blend" else annual * r2
    return score, annual, float(r2)


def _sma(closes: pd.Series, period: int) -> float:
    """The mean of the last ``period`` closes; ``nan`` when there are fewer (ADR-024)."""
    return float(closes.iloc[-period:].mean()) if len(closes) >= period else math.nan


def _max_gap(closes: pd.Series, lookback: int) -> float:
    """The largest absolute close-to-close daily return over the last ``lookback`` returns (ADR-025)."""
    tail = closes.iloc[-(lookback + 1) :]
    if len(tail) < 2:
        return math.nan
    return float(tail.pct_change().abs().iloc[1:].max())


def _number(value: Any) -> float:
    if isinstance(value, bool | np.bool_):
        return math.nan
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return math.nan


def numbers(values: pd.Series) -> np.ndarray:
    """The values as floats, ``nan`` for each that is no finite number: nothing, text, a flag, one too large (ADR-052).

    It never raises. A column that is all numbers, as nearly every one is, is converted in one go.
    """
    plain = isinstance(values.dtype, np.dtype) and values.dtype.kind in "iuf"
    out = values.to_numpy(dtype=float) if plain else np.array([_number(v) for v in values], dtype=float)
    return np.where(np.isfinite(out), out, math.nan)


def average_volume(frame: pd.DataFrame, candles: int = 20) -> float:
    """The mean shares traded a day over the frame's last ``candles`` candles, a figure to read (ADR-052).

    No rule decides on it, so it costs a name nothing: with a volume among them that is not a finite number it is
    ``nan``, which is no figure, and the snapshot stands.
    """
    with np.errstate(over="ignore"):
        figure = float(numbers(frame["volume"].iloc[-candles:]).mean())
    return figure if math.isfinite(figure) else math.nan


def median_turnover(frame: pd.DataFrame, lookback: int) -> float:
    """The median rupees traded a day, close times volume, over the frame's last ``lookback`` candles (ADR-044).

    They are the name's own candles: a session it has none for is not one of them, and is not counted as a
    zero. ``nan``, which is no figure, with fewer candles than that, with one among them whose close or volume is
    not a finite number, or with a median that is not finite and above zero. A bad volume costs the name its figure and
    nothing else: it never fails the snapshot, for a failed one sells the holding.
    """
    if len(frame) < lookback:
        return math.nan
    tail = frame.iloc[-lookback:]
    with np.errstate(over="ignore"):
        traded = numbers(tail["close"]) * numbers(tail["volume"])
        if not np.isfinite(traded).all():
            return math.nan
        figure = float(np.median(traded))
    return figure if math.isfinite(figure) and figure > 0 else math.nan


class SnapshotError(RuntimeError):
    """A snapshot could not be built; ``str(exc)`` is the description the snapshot keeps of the cause (ADR-050)."""


@dataclass(frozen=True)
class Snapshot:
    """Everything the rules read about one instrument, computed once from its candle frame (ADR-021).

    Fields are ``nan`` where the frame is too short for them. ``enough_history``
    is the filter chain's first rule. ``error`` is set, and every number ``nan``,
    when the frame could not be fetched or built; ``evaluate`` turns that into
    an ``error:<type>`` exclusion. ``error_type`` is the error's class name,
    which is what the tables record, and ``error`` is what a log line may say
    of it: never the text of an error that is not the package's own, which
    may be Kite's (ADR-050).
    """

    symbol: str
    token: int
    rows: int
    last: float
    ma100: float  # the trend filter's simple moving average, nan until trend_ma_period closes exist (ADR-024)
    ma200: float  # the regime's simple moving average, nan until regime_ma_period closes exist
    atr: float
    avg_vol_20: float
    median_turnover: float  # rupees a day over the name's last turnover_lookback candles, nan for no figure (ADR-044)
    rolling_high: float  # the highest close over the trailing stop's window
    max_gap: float  # the largest one-day close-to-close move over the gap window, nan with fewer than two closes
    score: float
    annual_slope: float
    r2: float
    enough_history: bool
    closes: np.ndarray = field(repr=False, compare=False, default_factory=lambda: np.array([], dtype=float))
    error: str | None = None
    error_type: str | None = None

    @classmethod
    def from_candles(cls, symbol: str, token: int, frame: pd.DataFrame, params: StrategyParams) -> Snapshot:
        rows = len(frame)
        if rows == 0:
            return cls.empty(symbol, token)
        closes = frame["close"]
        score, slope, r2 = composite_momentum(closes, params)
        return cls(
            symbol=symbol,
            token=token,
            rows=rows,
            last=float(closes.iloc[-1]),
            ma100=_sma(closes, params.trend_ma_period),
            ma200=_sma(closes, params.regime_ma_period),
            atr=atr(frame, params.atr_period),
            avg_vol_20=average_volume(frame),
            median_turnover=median_turnover(frame, params.turnover_lookback),
            rolling_high=float(closes.rolling(params.stop_window).max().iloc[-1]),
            max_gap=_max_gap(closes, params.gap_lookback),
            score=score,
            annual_slope=slope,
            r2=r2,
            enough_history=rows >= params.history_days,
            closes=closes.to_numpy(dtype=float),
        )

    @classmethod
    def empty(cls, symbol: str, token: int, *, error: str | None = None, error_type: str | None = None) -> Snapshot:
        """No rows: every number ``nan``, nothing enough for any rule."""
        nan = math.nan
        return cls(
            symbol=symbol,
            token=token,
            rows=0,
            last=nan,
            ma100=nan,
            ma200=nan,
            atr=nan,
            avg_vol_20=nan,
            median_turnover=nan,
            rolling_high=nan,
            max_gap=nan,
            score=nan,
            annual_slope=nan,
            r2=nan,
            enough_history=False,
            error=error,
            error_type=error_type,
        )

    @classmethod
    def failed(cls, symbol: str, token: int, exc: BaseException) -> Snapshot:
        """The snapshot of a read or a build that threw: the error's type, and apart from it its description."""
        return cls.empty(symbol, token, error=describe(exc), error_type=type(exc).__name__)
