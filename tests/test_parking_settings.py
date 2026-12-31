"""The table of liquid funds, what a trade in one is charged, and the two settings (ADR-056)."""

from __future__ import annotations

import csv
from dataclasses import replace
from datetime import date

import pytest
from pydantic import ValidationError

from stocks_on_the_move import charges as c
from stocks_on_the_move.execution import gross_cost_for_buy, net_proceeds_for_sell, quantity_to_raise
from stocks_on_the_move.funds import FUNDS, fund_of
from stocks_on_the_move.ledger import record_trade

# As NSE's list of ETFs and Kite's list of instruments had them on 2026-12-31
READ = {
    "LIQUIDCASE": "INF0R8F01034",
    "LIQUID1": "INF174KA1LV5",
    "LIQUIDADD": "INF740KA1UM0",
    "LIQUIDPLUS": "INF769K01MY5",
}


# ── the table ────────────────────────────────────────────────────────────
def test_the_table_is_what_the_lists_said():
    assert {symbol: fund.isin for symbol, fund in FUNDS.items()} == READ
    assert all(symbol == fund.symbol for symbol, fund in FUNDS.items())
    assert {(fund.tick, fund.lot, fund.read_on) for fund in FUNDS.values()} == {(0.01, 1, date(2026, 12, 31))}


@pytest.mark.parametrize("symbol", ["LIQUID1", "liquid1", " LIQUID1 "])
def test_a_symbol_of_the_table_is_the_fund(symbol):
    assert fund_of(symbol) is FUNDS["LIQUID1"]


@pytest.mark.parametrize("symbol", ["", "TCS", "LIQUID", "LIQUIDBEES", "LIQUID1-BE"])
def test_any_other_symbol_is_a_stock(symbol):
    assert fund_of(symbol) is None


# ── the charges ──────────────────────────────────────────────────────────
def test_a_fund_is_charged_as_a_share_without_stt():
    assert replace(c.SCHEDULE, stt=0.0, read_on=c.FUND_SCHEDULE.read_on, source=c.FUND_SCHEDULE.source) == (
        c.FUND_SCHEDULE
    )
    taxed = 0.0000307 + 0.000001
    assert c.FUND_SCHEDULE.rate("SELL") == pytest.approx(1.18 * taxed)
    assert c.FUND_SCHEDULE.rate("BUY") == pytest.approx(1.18 * taxed + 0.00015)
    both = c.FUND_SCHEDULE.rate("BUY") + c.FUND_SCHEDULE.rate("SELL")
    assert round(100 * both, 4) == 0.0225  # the percentage the ADR quotes
    assert c.FUND_SCHEDULE.dp_charge == 15.34


@pytest.mark.parametrize("symbol", sorted(FUNDS))
def test_every_function_that_asks_by_symbol_leaves_the_stt_out(make_settings, symbol):
    s = make_settings()
    assert c.charges("SELL", 10_000.0, dp_due=True, symbol=symbol) == c.FUND_SCHEDULE.charges(
        "SELL", 10_000.0, dp_due=True
    )
    assert c.rate(s, "BUY", symbol=symbol) == c.FUND_SCHEDULE.rate("BUY")
    assert c.dp_charge(s, symbol=symbol) == 15.34
    stt = 0.001 * 10_000
    assert gross_cost_for_buy(s, 1_000.0, 10) - gross_cost_for_buy(s, 1_000.0, 10, symbol=symbol) == pytest.approx(stt)
    for due in (True, False):
        fund = net_proceeds_for_sell(s, 1_000.0, 10, dp_due=due, symbol=symbol)
        assert fund - net_proceeds_for_sell(s, 1_000.0, 10, dp_due=due) == pytest.approx(stt)


def test_the_units_to_sell_are_the_fewest_that_bring_what_is_short(make_settings):
    s = make_settings()
    for due in (True, False):
        for need in (0.5, 1_100.0, 9_999.99, 57_000.0):
            n = quantity_to_raise(s, 1_139.72, 87, need, dp_due=due, symbol="LIQUID1")
            assert net_proceeds_for_sell(s, 1_139.72, n, dp_due=due, symbol="LIQUID1") >= need
            assert net_proceeds_for_sell(s, 1_139.72, n - 1, dp_due=due, symbol="LIQUID1") < need
    # the STT a share would pay asks for one more
    need = net_proceeds_for_sell(s, 1_000.0, 50, dp_due=False, symbol="LIQUID1")
    assert quantity_to_raise(s, 1_000.0, 87, need - 1e-6, dp_due=False, symbol="LIQUID1") == 50
    assert quantity_to_raise(s, 1_000.0, 87, need - 1e-6, dp_due=False) == 51


def test_flat_is_flat_for_a_fund_too(make_settings):
    s = make_settings(charge_model="flat")
    assert c.rate(s, "SELL", symbol="LIQUID1") == s.fees_pct
    assert c.dp_charge(s, symbol="LIQUID1") == 0.0
    assert c.buy_cost(s, 100.0, 7, 0.001, symbol="LIQUID1") == c.buy_cost(s, 100.0, 7, 0.001)
    assert c.sell_proceeds(s, 100.0, 7, 0.001, dp_due=True, symbol="LIQUID1") == c.sell_proceeds(
        s, 100.0, 7, 0.001, dp_due=True
    )


def test_the_ledger_books_a_funds_own_charges(make_context):
    ctx = make_context(slippage_pct=0)
    bought = record_trade(ctx, "BUY", "LIQUID1", 10, 1_000.0)
    share = record_trade(ctx, "BUY", "TCS", 10, 1_000.0)
    assert bought == pytest.approx(-(10_000 + c.FUND_SCHEDULE.charges("BUY", 10_000.0)))
    assert bought - share == pytest.approx(10.0)  # the STT
    with open(ctx.settings.trades_ledger_file, newline="") as f:
        rows = list(csv.DictReader(f, fieldnames=list(ctx.portfolio.trades[0])))
    fees = {row["symbol"]: float(row["fees_pct"]) for row in rows}
    assert fees["LIQUID1"] == pytest.approx(c.FUND_SCHEDULE.rate("BUY"), abs=1e-10)
    assert fees["TCS"] == pytest.approx(c.SCHEDULE.rate("BUY"), abs=1e-10)


# ── the settings ─────────────────────────────────────────────────────────
def test_parking_is_off_by_default(make_settings):
    s = make_settings(shipped=True)
    assert (s.park_cash_in, s.park_min_value) == ("none", 10_000)


@pytest.mark.parametrize(
    ("given", "kept"),
    [("none", "none"), ("NONE", "none"), ("Sell", "sell"), ("liquid1", "LIQUID1"), (" LIQUIDCASE ", "LIQUIDCASE")],
)
def test_the_setting_is_a_word_or_a_fund_of_the_table(make_settings, given, kept):
    assert make_settings(park_cash_in=given).park_cash_in == kept


@pytest.mark.parametrize("given", ["", "TCS", "LIQUIDBEES", "yes", "LIQUID1,LIQUIDADD"])
def test_anything_else_is_refused(make_settings, given):
    with pytest.raises(ValidationError, match="give 'none', 'sell' or one of LIQUIDCASE, LIQUID1"):
        make_settings(park_cash_in=given)


@pytest.mark.parametrize("given", [-1, float("nan"), float("inf"), "a lot"])
def test_the_least_worth_is_finite_and_not_negative(make_settings, given):
    with pytest.raises(ValidationError):
        make_settings(park_min_value=given)
    assert make_settings(park_min_value=0).park_min_value == 0


def test_without_the_comparison_a_fund_and_sell_are_refused_at_the_start(make_settings):
    for asked in ("LIQUID1", "sell"):
        with pytest.raises(ValidationError, match="RECONCILE=off compares nothing"):
            make_settings(park_cash_in=asked, reconcile="off")
        for mode in ("warn", "block_buys"):
            assert make_settings(park_cash_in=asked, reconcile=mode).park_cash_in == asked
    assert make_settings(park_cash_in="none", reconcile="off").park_cash_in == "none"
