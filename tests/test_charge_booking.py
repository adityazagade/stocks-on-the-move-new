"""Booking and planning with the broker's charge schedule (ADR-040): the row, the DP charge, the withdrawal sale."""

from __future__ import annotations

import csv
import logging
import math
from datetime import timedelta

import pytest

from fakes import EVEN_WEEK_WEDNESDAY, FakeBroker
from stocks_on_the_move.broker import Order, Quote
from stocks_on_the_move.charges import SCHEDULE, charges, label, sell_proceeds
from stocks_on_the_move.context import Fill, RunContext
from stocks_on_the_move.execution import book, net_proceeds_for_sell, quantity_to_raise, safe_buy, safe_sell
from stocks_on_the_move.ledger import TRADE_COLUMNS, init_cash_balance, record_trade, sold_today
from stocks_on_the_move.pipeline import raise_cash_if_needed
from stocks_on_the_move.rules import RankItem
from stocks_on_the_move.settings import Settings, SettingsError

LOG = "stocks_on_the_move"
DP = SCHEDULE.dp_charge
SELL_RATE = SCHEDULE.rate("SELL")


def ledger_rows(path: str) -> list[dict]:
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def rank(symbol: str) -> RankItem:
    return RankItem(symbol, 1.0, 0.5, 0.9, 100.0, 90.0)


def funded(ctx: RunContext, cash: float = 10_000.0, **ltps: float) -> RunContext:
    """Ledgers initialised, last prices set, cash forced to ``cash``."""
    init_cash_balance(ctx)
    broker = ctx.broker
    assert isinstance(broker, FakeBroker)
    broker.ltps.update({f"NSE:{sym}": price for sym, price in ltps.items()})
    ctx.portfolio.cash = cash
    return ctx


def quoted(ctx: RunContext, **prices: float) -> RunContext:
    """A bid and an ask for each: a series without market orders is traded at them (ADR-034)."""
    broker = ctx.broker
    assert isinstance(broker, FakeBroker)
    broker.quotes.update({f"NSE:{sym}": Quote(last_price=p, best_bid=p, best_ask=p) for sym, p in prices.items()})
    return ctx


def charge_of(row: dict) -> float:
    """The rupees a ledger row was charged, from its own columns."""
    return float(row["qty"]) * float(row["price"]) * float(row["fees_pct"])


# ── the setting ──────────────────────────────────────────────────────────


def test_the_schedule_is_the_default_and_flat_is_the_other_choice(make_settings):
    assert make_settings().charge_model == "schedule"
    assert make_settings(charge_model="flat").charge_model == "flat"
    assert label(make_settings()) == f"schedule {SCHEDULE.read_on.isoformat()}"
    assert label(make_settings(charge_model="flat")) == "flat"


def test_a_charge_model_that_is_neither_is_refused(monkeypatch):
    monkeypatch.setenv("KITE_API_KEY", "k")
    monkeypatch.setenv("KITE_API_SECRET", "s")
    monkeypatch.setenv("CHARGE_MODEL", "broker")
    with pytest.raises(SettingsError, match="CHARGE_MODEL"):
        Settings.from_env()


# ── the row ──────────────────────────────────────────────────────────────


def test_a_buy_books_its_value_and_the_schedules_charges(ctx):
    funded(ctx, TCS=100.0)
    safe_buy(ctx, "TCS", 10)
    (row,) = ledger_rows(ctx.settings.trades_ledger_file)
    cost = 1_000.0 * (1 + ctx.settings.slippage_pct) + charges("BUY", 1_000.0)
    assert float(row["cash_delta"]) == pytest.approx(-cost, abs=0.005)
    assert float(row["fees_pct"]) == pytest.approx(SCHEDULE.rate("BUY"), abs=1e-10)
    assert len(row["fees_pct"].split(".")[1]) == 10  # ten decimals: six lose forty paise on a ten-lakh buy
    assert ctx.portfolio.cash == pytest.approx(10_000.0 - cost)


def test_a_sale_books_its_value_less_the_charges_and_the_dp_charge(ctx):
    funded(ctx, TCS=100.0)
    safe_sell(ctx, "TCS", 20)
    (row,) = ledger_rows(ctx.settings.trades_ledger_file)
    proceeds = 2_000.0 * (1 - ctx.settings.slippage_pct) - 2_000.0 * SELL_RATE - DP
    assert float(row["cash_delta"]) == pytest.approx(proceeds, abs=0.005)
    assert float(row["fees_pct"]) == pytest.approx(SELL_RATE + DP / 2_000.0, abs=1e-10)  # 0.87% of a Rs 2,000 trim
    assert round(100 * float(row["fees_pct"]), 2) == 0.87


def test_a_second_sale_of_one_stock_on_one_date_books_no_second_dp_charge(ctx):
    funded(ctx, TCS=100.0, INFY=50.0)
    safe_sell(ctx, "TCS", 10)
    safe_sell(ctx, "TCS", 10)
    safe_sell(ctx, "INFY", 10)
    first, second, other = ledger_rows(ctx.settings.trades_ledger_file)
    assert charge_of(first) == pytest.approx(1_000.0 * SELL_RATE + DP, abs=0.005)
    assert charge_of(second) == pytest.approx(1_000.0 * SELL_RATE, abs=0.005)  # the day's DP charge is paid
    assert charge_of(other) == pytest.approx(500.0 * SELL_RATE + DP, abs=0.005)  # another stock pays its own


def test_a_sale_booked_by_an_earlier_run_of_the_day_has_paid_the_dp_charge(make_context):
    first = funded(make_context(), TCS=100.0)
    safe_sell(first, "TCS", 10)

    second = funded(make_context(), TCS=100.0)  # a second run the same day, over the same ledger
    assert sold_today(second, "TCS") and not sold_today(second, "INFY")
    safe_sell(second, "TCS", 10)

    morning, later = ledger_rows(second.settings.trades_ledger_file)
    assert charge_of(morning) - charge_of(later) == pytest.approx(DP, abs=0.005)


def test_a_sale_under_the_symbol_a_holding_was_carried_from_has_paid_its_dp_charge(make_context):
    """The comparison carried TCS as TCS-BE this run (ADR-042): the morning's sale of TCS was a sale of this stock."""
    first = funded(make_context(), TCS=100.0)
    safe_sell(first, "TCS", 10)

    second = quoted(funded(make_context()), **{"TCS-BE": 100.0, "INFY-BE": 50.0})
    assert not sold_today(second, "TCS-BE")
    second.portfolio.followed["TCS-BE"] = ("TCS",)
    assert second.portfolio.booked_today is not None  # the day's record was taken before the move, and still serves
    assert sold_today(second, "TCS-BE") and sold_today(second, "TCS") and not sold_today(second, "INFY-BE")
    safe_sell(second, "TCS-BE", 10)
    safe_sell(second, "INFY-BE", 10)
    assert second.portfolio.booked_today["TCS-BE"] == {"SELL"}  # this run's sale is kept under the symbol it has now

    morning, later, other = ledger_rows(second.settings.trades_ledger_file)
    assert [row["symbol"] for row in (morning, later, other)] == ["TCS", "TCS-BE", "INFY-BE"]  # each as it was booked
    assert charge_of(morning) - charge_of(later) == pytest.approx(DP, abs=0.005)
    assert charge_of(other) == pytest.approx(500.0 * SELL_RATE + DP, abs=0.005)  # another stock pays its own


def test_a_buy_after_a_sale_under_the_symbol_left_is_said_to_be_a_round_trip(make_context, caplog):
    first = funded(make_context(), TCS=100.0)
    safe_sell(first, "TCS", 10)

    second = quoted(funded(make_context()), **{"TCS-BE": 100.0})
    second.portfolio.followed["TCS-BE"] = ("TCS",)
    with caplog.at_level(logging.WARNING, logger=LOG):
        safe_buy(second, "TCS-BE", 10)
    assert "TCS-BE is bought and sold on" in caplog.text


def test_a_sale_on_a_later_date_pays_the_dp_charge_again(make_context):
    funded(make_context(), TCS=100.0)
    safe_sell(funded(make_context(), TCS=100.0), "TCS", 10)

    week_later = EVEN_WEEK_WEDNESDAY + timedelta(days=7)
    ctx = funded(make_context(now=lambda: week_later), TCS=100.0)
    assert not sold_today(ctx, "TCS")
    safe_sell(ctx, "TCS", 10)

    rows = ledger_rows(ctx.settings.trades_ledger_file)
    assert [charge_of(r) for r in rows] == [pytest.approx(1_000.0 * SELL_RATE + DP, abs=0.005)] * 2


@pytest.mark.parametrize(
    ("side", "qty", "price"),
    [("BUY", 10_000, 100.0), ("SELL", 20, 100.0), ("BUY", 7, 1_234.55), ("SELL", 3, 17.35)],
    ids=["a ten-lakh buy", "a two-thousand sale", "an odd buy", "a small sale"],
)
def test_a_row_gives_back_its_charge_to_the_paisa(make_context, side, qty, price):
    ctx = funded(make_context(), cash=20_00_000.0)
    record_trade(ctx, side, "TCS", qty, price)
    (row,) = ledger_rows(ctx.settings.trades_ledger_file)
    booked = charges(side, qty * price, dp_due=True)
    assert abs(charge_of(row) - booked) < 0.005
    six_decimals = qty * price * float(f"{float(row['fees_pct']):.6f}")
    if side == "BUY" and qty == 10_000:
        assert abs(six_decimals - booked) > 0.30  # what the old width would have lost


def test_cash_is_the_sum_of_the_cash_delta_column(make_context):
    ctx = funded(make_context(), cash=0.0, TCS=100.0, INFY=1_500.0)
    ctx.portfolio.cash = 50_000.0
    safe_buy(ctx, "TCS", 37)
    safe_buy(ctx, "INFY", 4)
    safe_sell(ctx, "INFY", 1)
    rows = ledger_rows(ctx.settings.trades_ledger_file)
    assert ctx.portfolio.cash == pytest.approx(50_000.0 + sum(float(r["cash_delta"]) for r in rows), abs=0.02)


def test_a_plan_books_the_same_figures_and_writes_nothing(make_context):
    paper = funded(make_context(), TCS=100.0)
    safe_buy(paper, "TCS", 10)
    safe_sell(paper, "TCS", 4)
    written = ledger_rows(paper.settings.trades_ledger_file)

    plan = make_context(plan_only=True)
    init_cash_balance(plan)
    plan.broker.ltps["NSE:TCS"] = 100.0
    plan.portfolio.cash = 10_000.0
    safe_buy(plan, "TCS", 10)
    safe_sell(plan, "TCS", 4)

    assert ledger_rows(plan.settings.trades_ledger_file) == written  # the paper run's two rows, and no third
    figures = ("side", "symbol", "qty", "price", "fees_pct", "slippage_pct", "cash_delta")
    assert {k: str(plan.portfolio.trades[0][k]) for k in figures} == {k: written[0][k] for k in figures}
    # the paper run's sale was the day's first; the plan reads that row and owes no second DP charge
    assert charge_of(written[1]) - charge_of(plan.portfolio.trades[1]) == pytest.approx(DP, abs=0.005)


def test_flat_books_every_row_as_it_was_booked_before(make_context):
    ctx = funded(make_context(charge_model="flat"), cash=5_00_000.0)
    s = ctx.settings
    trades = [
        ("BUY", "TCS", 37, 1_234.55),
        ("SELL", "TCS", 3, 17.35),
        ("SELL", "TCS", 11, 99.95),
        ("BUY", "INFY", 1, 0.05),
    ]
    for side, sym, qty, price in trades:
        record_trade(ctx, side, sym, qty, price)

    rows = ledger_rows(s.trades_ledger_file)
    for row, (side, _, qty, price) in zip(rows, trades, strict=True):
        if side == "BUY":  # the two expressions record_trade held before ADR-040, term for term
            old = -qty * price * (1.0 + s.fees_pct + s.slippage_pct)
        else:
            old = +qty * price * (1.0 - s.fees_pct - s.slippage_pct)
        assert row["fees_pct"] == f"{s.fees_pct:.6f}"  # the setting, six decimals, down the column
        assert row["cash_delta"] == f"{old:.2f}"
    assert list(rows[0]) == TRADE_COLUMNS


# ── the same-day round trip ──────────────────────────────────────────────


def test_a_stock_booked_on_both_sides_of_one_date_is_warned_about_and_booked_as_delivery(ctx, caplog):
    funded(ctx, TCS=100.0, INFY=50.0)
    with caplog.at_level(logging.WARNING, logger=LOG):
        safe_sell(ctx, "TCS", 10)
        safe_buy(ctx, "INFY", 10)
        assert "same-day round trip" not in caplog.text  # two stocks, one side each
        safe_buy(ctx, "TCS", 5)
    assert "TCS is bought and sold on" in caplog.text and "same-day round trip" in caplog.text
    assert "ADR-040" in caplog.text
    sale, _, buy_back = ledger_rows(ctx.settings.trades_ledger_file)
    assert charge_of(sale) == pytest.approx(1_000.0 * SELL_RATE + DP, abs=0.005)
    assert charge_of(buy_back) == pytest.approx(charges("BUY", 500.0), abs=0.005)  # delivery charges, no brokerage


def test_a_buy_then_a_sale_of_one_stock_is_warned_about_too(ctx, caplog):
    funded(ctx, TCS=100.0)
    with caplog.at_level(logging.WARNING, logger=LOG):
        book(ctx, Fill("TCS", "BUY", "X-1", "COMPLETE", 10, 10, 100.0))
        book(ctx, Fill("TCS", "SELL", "X-2", "COMPLETE", 10, 10, 100.0))
    assert caplog.text.count("same-day round trip") == 1


# ── the withdrawal sale ──────────────────────────────────────────────────


def test_a_shortfall_of_900_at_100_a_share_sells_ten_not_eleven(make_settings):
    s = make_settings()
    assert quantity_to_raise(s, 100.0, 50, 900.0, dp_due=True) == 10
    per_share_with_the_dp_charge_in_it = net_proceeds_for_sell(s, 100.0, 1, dp_due=True)
    assert math.ceil(900.0 / per_share_with_the_dp_charge_in_it) == 11  # what sizing from one share would sell
    assert net_proceeds_for_sell(s, 100.0, 10, dp_due=True) >= 900.0 > net_proceeds_for_sell(s, 100.0, 9, dp_due=True)


def test_a_share_priced_below_the_dp_charge_is_sold_when_the_quantity_covers_it(make_settings):
    s = make_settings()
    assert net_proceeds_for_sell(s, 10.0, 1, dp_due=True) < 0  # one share cannot pay the DP charge
    qty = quantity_to_raise(s, 10.0, 500, 900.0, dp_due=True)
    assert qty == 92
    assert (
        net_proceeds_for_sell(s, 10.0, qty, dp_due=True) >= 900.0 > net_proceeds_for_sell(s, 10.0, qty - 1, dp_due=True)
    )


def test_a_stock_already_sold_that_date_is_sized_with_no_dp_charge(make_settings):
    s = make_settings()
    assert quantity_to_raise(s, 100.0, 50, 990.0, dp_due=True) == 11
    assert quantity_to_raise(s, 100.0, 50, 990.0, dp_due=False) == 10


def test_a_holding_too_small_to_cover_goes_whole_and_one_that_nets_nothing_is_left(make_settings):
    s = make_settings()
    assert quantity_to_raise(s, 100.0, 5, 900.0, dp_due=True) == 5  # all of it, and the next holding is tried
    assert quantity_to_raise(s, 10.0, 1, 900.0, dp_due=True) == 0  # Rs 10 of stock against a Rs 15.34 charge
    assert quantity_to_raise(s, 10.0, 1, 900.0, dp_due=False) == 1  # the charge is paid: the share is worth selling


@pytest.mark.parametrize("dp_due", [True, False])
def test_the_quantity_is_the_fewest_shares_that_cover_the_need_by_the_charge_function_itself(make_settings, dp_due):
    s = make_settings()
    for price in (3.7, 15.34, 99.95, 1_234.55, 28_750.0):
        for need in (1.0, 16.0, 480.0, 980.0, 12_345.67, 250_000.0):
            held = 10_000
            qty = quantity_to_raise(s, price, held, need, dp_due=dp_due)
            got = sell_proceeds(s, price, qty, s.slippage_pct, dp_due=dp_due)
            if qty < held:
                assert got >= need, (price, need)
                fewer = sell_proceeds(s, price, qty - 1, s.slippage_pct, dp_due=dp_due) if qty > 1 else 0.0
                assert fewer < need, (price, need)


def test_flat_sizes_the_withdrawal_sale_as_before(make_settings):
    flat = make_settings(charge_model="flat")
    per_share = 1 * 100.0 * (1.0 - flat.fees_pct - flat.slippage_pct)  # the old expression, for one share
    for need in (500.0, 900.0, 980.0, 12_345.67):
        assert quantity_to_raise(flat, 100.0, 10_000, need, dp_due=True) == math.ceil(need / per_share)


def test_the_withdrawal_sale_covers_the_shortfall_with_one_order(ctx):
    funded(ctx, cash=-900.0, BEST=100.0, WORST=100.0)
    ctx.portfolio.positions = {"BEST": 50, "WORST": 50}

    raise_cash_if_needed(ctx, [rank("BEST"), rank("WORST")])

    assert ctx.broker.orders == [Order("WORST", "SELL", 10, "MARKET")]
    assert 0 <= ctx.portfolio.cash < 100.0  # covered, and by no more than a share


def test_a_holding_whose_sale_nets_nothing_is_passed_over_for_the_next(ctx):
    funded(ctx, cash=-500.0, BEST=100.0, DUST=10.0)
    ctx.portfolio.positions = {"BEST": 50, "DUST": 1}

    raise_cash_if_needed(ctx, [rank("BEST"), rank("DUST")])

    assert [o.symbol for o in ctx.broker.orders] == ["BEST"]
    assert ctx.portfolio.positions["DUST"] == 1 and ctx.portfolio.cash >= 0


def test_a_holding_already_sold_from_today_is_sized_without_a_second_dp_charge(ctx):
    funded(ctx, cash=10_000.0, WORST=100.0)
    ctx.portfolio.positions = {"WORST": 60}
    safe_sell(ctx, "WORST", 5)  # a trim earlier in the day pays the DP charge
    ctx.portfolio.positions = {"WORST": 55}
    ctx.portfolio.cash = -990.0

    raise_cash_if_needed(ctx, [rank("WORST")])

    assert ctx.broker.orders[-1] == Order("WORST", "SELL", 10, "MARKET")  # eleven with a DP charge to cover
    assert ctx.portfolio.cash >= 0


def test_a_series_without_market_orders_is_sized_at_the_bid_it_sells_at(ctx):
    init_cash_balance(ctx)
    ctx.broker.quotes["NSE:IDEA-BE"] = Quote(last_price=100.0, best_bid=95.0, best_ask=101.0)
    ctx.broker.ltps["NSE:IDEA-BE"] = 100.0
    ctx.portfolio.positions = {"IDEA-BE": 50}
    ctx.portfolio.cash = -980.0

    raise_cash_if_needed(ctx, [rank("IDEA-BE")])

    # at the last price ten look enough (Rs 983.12) and bring in Rs 933.20 at the bid: eleven cover it
    assert net_proceeds_for_sell(ctx.settings, 100.0, 10, dp_due=True) == pytest.approx(983.12, abs=0.005)
    assert net_proceeds_for_sell(ctx.settings, 95.0, 10, dp_due=True) == pytest.approx(933.20, abs=0.005)
    assert ctx.broker.orders == [Order("IDEA-BE", "SELL", 11, "LIMIT", limit_price=95.0)]
    assert ctx.portfolio.cash >= 0
