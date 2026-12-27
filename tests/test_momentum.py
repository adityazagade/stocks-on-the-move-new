"""Smoke tests for the pure, broker-independent parts of the strategy."""

from __future__ import annotations

import math

import pandas as pd
import pytest

from stocks_on_the_move.charges import charges
from stocks_on_the_move.execution import gross_cost_for_buy, net_proceeds_for_sell
from stocks_on_the_move.indicators import annualise, atr
from stocks_on_the_move.ledger import read_portfolio, write_portfolio
from stocks_on_the_move.params import StrategyParams
from stocks_on_the_move.universe import base_symbol, series_of

# ── symbol / series helpers ──────────────────────────────────────────────


@pytest.mark.parametrize(
    ("tradingsymbol", "series", "base"),
    [
        ("RELIANCE", "EQ", "RELIANCE"),
        ("RELIANCE-EQ", "EQ", "RELIANCE"),
        ("IDEA-BE", "BE", "IDEA"),
        ("M&M", "EQ", "M&M"),
        ("BAJAJ-AUTO", "EQ", "BAJAJ-AUTO"),  # "-AUTO" is not a series code
        ("nifty-be", "BE", "NIFTY"),  # normalised to upper case
    ],
)
def test_series_and_base_symbol(tradingsymbol, series, base):
    assert series_of(tradingsymbol) == series
    assert base_symbol(tradingsymbol) == base


# ── portfolio CSV round trip ─────────────────────────────────────────────


def test_portfolio_roundtrip_is_sorted(tmp_path):
    path = tmp_path / "pf.csv"
    write_portfolio(str(path), {"TCS": 5, "INFY": 10})
    assert path.read_text().splitlines() == ["INFY,10", "TCS,5"]
    assert read_portfolio(str(path)) == {"INFY": 10, "TCS": 5}


def test_read_portfolio_missing_file_and_bad_rows(tmp_path):
    assert read_portfolio(str(tmp_path / "nope.csv")) == {}
    bad = tmp_path / "bad.csv"
    bad.write_text("tcs,5\nINFY,ten\n")
    assert read_portfolio(str(bad)) == {"TCS": 5}


# ── costs ────────────────────────────────────────────────────────────────


def test_buy_cost_and_sell_proceeds_bracket_the_notional(settings):
    price, qty = 100.0, 10
    cushion = settings.slippage_pct  # the planning helpers keep SLIPPAGE_PCT on top of the charges (ADR-040)
    assert gross_cost_for_buy(settings, price, qty) == pytest.approx(1000 * (1 + cushion) + charges("BUY", 1000.0))
    without_dp = 1000 * (1 - cushion) - charges("SELL", 1000.0)
    assert net_proceeds_for_sell(settings, price, qty, dp_due=False) == pytest.approx(without_dp)
    assert net_proceeds_for_sell(settings, price, qty, dp_due=True) == pytest.approx(without_dp - 15.34)


def test_under_the_flat_model_the_helpers_are_the_old_percentages(make_settings):
    flat = make_settings(charge_model="flat")
    friction = flat.fees_pct + flat.slippage_pct
    assert gross_cost_for_buy(flat, 100.0, 10) == 10 * 100.0 * (1.0 + flat.fees_pct + flat.slippage_pct)
    assert net_proceeds_for_sell(flat, 100.0, 10, dp_due=True) == pytest.approx(1000 * (1 - friction))  # no DP charge


# ── indicators ───────────────────────────────────────────────────────────


def test_annualise_inverts_daily_log_slope():
    days = StrategyParams().trading_days_yr
    daily = math.log(1.5) / days  # +50 % over one trading year
    assert annualise(daily, days) == pytest.approx(0.5)
    assert annualise(0.0) == 0.0


def test_atr_constant_range():
    n = 30
    df = pd.DataFrame({"high": [102.0] * n, "low": [98.0] * n, "close": [100.0] * n})
    assert atr(df, period=20) == pytest.approx(4.0)
    assert math.isnan(atr(pd.DataFrame(), 20))
    assert math.isnan(atr(df.head(1), 20))  # one bar -> no true range after the shift
