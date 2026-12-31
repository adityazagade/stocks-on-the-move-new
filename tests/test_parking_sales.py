"""When units of a liquid fund are sold, for what, and what waits for their money (ADR-056, points 5 to 7, 9, 10, 13).

Whole live runs against ``parking_kit.Bank``, an account that moves with the
orders. Every figure is made up.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from fakes import EVEN_WEEK_WEDNESDAY
from parking_kit import FUND, ISIN, PRICE, Bank
from stocks_on_the_move import parking as pk
from stocks_on_the_move.broker import Funds, Holding, OrderStatus, Quote, _order_status_from
from stocks_on_the_move.charges import FUND_SCHEDULE
from stocks_on_the_move.context import TradeIntent
from stocks_on_the_move.execution import gross_cost_for_buy, net_proceeds_for_sell, safe_buy, safe_sell, trade
from stocks_on_the_move.funds import FUNDS
from stocks_on_the_move.ledger import read_portfolio, write_portfolio
from stocks_on_the_move.outside import write_record
from stocks_on_the_move.ownership import Ownership
from stocks_on_the_move.pipeline import raise_cash_if_needed, run
from stocks_on_the_move.reconcile import open_in_a_fund
from stocks_on_the_move.universe import StaticUniverse
from test_block_buys import earlier_run, order_row
from test_outside_run import ISINS, LISTINGS, on_record
from test_reconcile import DRIFTS, LOG, bull_market, entry, read_table

UNITS = 87
CASH = 500.0
SELLS_FUND = (FUND, "SELL")
OTHER = "LIQUIDADD"


def bank(shares: dict[str, int] | None = None, cash: float = CASH) -> Bank:
    b = Bank(ISINS).like(bull_market(DRIFTS)).list_fund()
    return b.has({FUND: UNITS} if shares is None else shares, cash)


def ready(make_context, broker: Bank, shares: dict[str, int] | None = None, cash: float = CASH, **overrides):
    """A live run over the account as it is, the ledger agreeing with it: a bull market with three names to buy."""
    settings = {
        "allow_kite_execution": True,
        "artifacts": True,
        "cut_off_pct": 0.6,
        "starting_cash": cash,
        "resize_after_days": 0,
        "trim_above_weight": 0.15,
    }
    ctx = make_context(broker, **(settings | overrides))
    ctx.universe = StaticUniverse(set(DRIFTS), LISTINGS)
    write_portfolio(ctx.settings.portfolio_file, {FUND: UNITS} if shares is None else shares)
    return ctx


def meta(ctx) -> dict:
    return json.loads((ctx.artifacts.path / "run.json").read_text())


def decisions(ctx) -> dict[str, str]:
    return {row["symbol"]: row["decision"] for row in read_table(ctx.artifacts.path / "candidates.csv")}


def parked(ctx) -> list[tuple[str, str, str]]:
    path = ctx.artifacts.path / "parking.csv"
    return [(r["side"], r["purpose"], r["decision"]) for r in read_table(path)] if path.exists() else []


def kinds(broker: Bank) -> list[str]:
    """What the broker was asked for, in order, without the reads of the market."""
    out = []
    for kind, what in broker.calls:
        if kind == "place_order":
            out.append(f"{what.side} {what.symbol}")
        elif kind == "funds":
            out.append(kind)
    return out


# ── a purchase of a stock (point 6) ──────────────────────────────────────
def test_each_purchase_sells_the_fewest_units_that_cover_it_and_waits_for_the_money(make_context):
    broker = bank()
    ctx = ready(make_context, broker)

    run(ctx)

    # step 3's read, and then one before each purchase, for a purchase the cash covers too
    assert kinds(broker)[0] == "funds"
    assert [k for k in kinds(broker)[1:] if k != "SELL LIQUID1"] == [
        "funds", "BUY AAA", "funds", "BUY BBB", "funds", "BUY CCC",
    ]  # fmt: skip
    assert all(k == "SELL LIQUID1" for i, k in enumerate(kinds(broker)) if kinds(broker)[i + 1 : i + 2] == ["funds"])
    assert decisions(ctx) == {
        "AAA": "BUY", "BBB": "BUY", "CCC": "BUY", "DDD": "SKIP:beyond_cutoff", "EEE": "SKIP:beyond_cutoff",
    }  # fmt: skip
    # walked by hand: what each purchase was short of, and that one unit fewer would not have done
    s, cash, first = ctx.settings, CASH, True
    for i, (symbol, side, qty) in enumerate(broker.sent()):
        if side == "SELL":
            stock, _, wanted = broker.sent()[i + 1]
            short = gross_cost_for_buy(s, broker.ltps[f"NSE:{stock}"], wanted) - cash
            assert net_proceeds_for_sell(s, PRICE, qty, dp_due=first, symbol=FUND) >= short
            assert net_proceeds_for_sell(s, PRICE, qty - 1, dp_due=first, symbol=FUND) < short
            cash += qty * PRICE - FUND_SCHEDULE.charges("SELL", qty * PRICE, dp_due=first)
            first = False  # several sales on a day pay one DP charge
        else:
            value = qty * broker.ltps[f"NSE:{symbol}"]
            cash -= value * (1 + 0.0011874)
    assert ctx.portfolio.cash == pytest.approx(cash, abs=0.5) and ctx.portfolio.cash >= 0
    assert ctx.portfolio.units == {FUND: broker.settled[FUND]}
    assert read_portfolio(ctx.settings.out_file) == ctx.portfolio.held
    assert parked(ctx) == [("SELL", name, "SELL") for name in ("AAA", "BBB", "CCC")][: len(parked(ctx))]


def test_the_units_go_out_as_limit_orders_at_the_best_bid(make_context):
    broker = bank()
    broker.quote_fund(1_139.98, 1_140.02)
    broker.ltps[f"NSE:{FUND}"] = 1_200.0  # the last price is no price of theirs
    run(ready(make_context, broker))
    sales = [order for order in broker.orders if order.symbol == FUND]
    assert sales and {(o.order_type, o.limit_price) for o in sales} == {("LIMIT", 1_139.98)}


def test_a_purchase_that_is_refused_sells_nothing(make_context):
    broker = bank()
    broker.ltps["NSE:AAA"] = 1.0  # below its trailing stop: the executor's test, the last there is
    ctx = ready(make_context, broker)
    run(ctx)
    assert decisions(ctx)["AAA"] == "SKIP:below_stop"
    assert "AAA" not in {purpose for _, purpose, _ in parked(ctx)} and broker.sent()[0][1] == "SELL"
    assert broker.sent()[1][0] == "BBB"  # the first units went for the next name


def test_a_purchase_that_is_held_back_sells_nothing(make_context):
    broker = bank(cash=5_000.0)
    ctx = ready(make_context, broker, cash=CASH + 5_000.0)  # the ledger has Rs 500 the account does not
    run(ctx)
    assert entry(ctx)["causes"] == ["cash_shortfall"]
    assert decisions(ctx)["AAA"] == "SKIP:reconcile" and broker.sent() == []


def test_a_bear_regime_sells_nothing(make_context):
    broker = bank().turn(bull=False)
    ctx = ready(make_context, broker)
    run(ctx)
    assert not meta(ctx)["regime"]["bull"] and broker.sent() == []


def test_only_settled_units_are_sold(make_context):
    broker = bank()
    broker.settled, broker.bought = {FUND: 4}, {FUND: UNITS - 4}  # bought the trading day before
    ctx = ready(make_context, broker)
    run(ctx)
    assert sum(qty for sym, side, qty in broker.sent() if (sym, side) == SELLS_FUND) == 4


def test_a_new_position_is_cut_to_what_the_units_brought_and_an_increase_is_not(make_context):
    broker = bank()
    broker.script_fills(FUND, ("CANCELLED", 3, PRICE))  # three of the five the first purchase asked for, and final
    ctx = ready(make_context, broker)
    run(ctx)
    [first] = [row for row in read_table(ctx.artifacts.path / "candidates.csv") if row["symbol"] == "AAA"]
    bought = next(qty for sym, side, qty in broker.sent() if sym == "AAA")
    assert first["decision"] == "BUY" and int(first["qty"]) == bought < int(first["target_qty"])
    assert parked(ctx)[0] == ("SELL", "AAA", "SELL:partial")


def test_an_increase_the_units_do_not_cover_in_full_is_not_made(make_context):
    shares = {FUND: UNITS, "AAA": 5}
    broker = bank(shares)
    ctx = ready(make_context, broker, shares, force_resize=True, max_positions=1)
    broker.script_fills(FUND, ("CANCELLED", 2, PRICE))  # enough for more than half of it
    run(ctx)
    [row] = [row for row in read_table(ctx.artifacts.path / "sizing.csv") if row["symbol"] == "AAA"]
    assert broker.sent()[0][:2] == SELLS_FUND and broker.sent()[0][2] in (3, 4)
    price = broker.ltps["NSE:AAA"]
    assert ctx.portfolio.cash > gross_cost_for_buy(ctx.settings, price, int(row["delta"]) // 2 + 1)
    assert row["action"] == "SKIP:no_cash" and "BUY" not in {side for _, side, _ in broker.sent()}


def test_what_did_not_fill_may_still_be_sold_for_the_next_purchase(make_context):
    broker = bank({FUND: 6})
    ctx = ready(make_context, broker, {FUND: 6})
    ctx.portfolio.take({FUND: 6})
    ctx.parking = pk.Parking({}, {FUND: 6})
    broker.script_fills(FUND, ("CANCELLED", 1, PRICE))
    pk.raise_cash(ctx, 5_000.0, "first")
    broker.fills.clear()
    pk.raise_cash(ctx, 50_000.0, "second")
    assert broker.sent() == [(FUND, "SELL", 5), (FUND, "SELL", 5)] and ctx.portfolio.units == {}


def test_a_purchase_is_paid_from_two_funds_where_one_does_not_reach(make_context):
    other = "LIQUIDADD"
    shares = {FUND: 2, other: 50}
    broker = bank(shares).list_fund(other, 9_002, 1_100.0)
    broker.quote_fund(1_100.0, 1_100.01, other)
    ctx = ready(make_context, broker, shares)
    run(ctx)
    assert [(sym, side) for sym, side, _ in broker.sent()[:3]] == [SELLS_FUND, (other, "SELL"), ("AAA", "BUY")]


def test_the_days_first_sale_alone_pays_the_dp_charge(make_context):
    ctx = make_context(bank(), allow_kite_execution=False)
    ctx.portfolio.take({FUND: 20})
    ctx.parking = pk.start(ctx, None)
    s = ctx.settings
    pk.raise_cash(ctx, net_proceeds_for_sell(s, PRICE, 3, dp_due=True, symbol=FUND) - 0.01, "first")
    assert ctx.portfolio.units == {FUND: 17}
    pk.raise_cash(ctx, net_proceeds_for_sell(s, PRICE, 3, dp_due=False, symbol=FUND) - 0.01, "second")
    assert ctx.portfolio.units == {FUND: 14}  # with a second DP charge it would take four


def test_an_increase_of_the_rebalance_is_paid_with_units_and_goes_whole(make_context):
    broker = bank({FUND: UNITS, "AAA": 5})
    ctx = ready(make_context, broker, {FUND: UNITS, "AAA": 5}, force_resize=True, max_positions=1)
    run(ctx)
    [row] = [row for row in read_table(ctx.artifacts.path / "sizing.csv") if row["symbol"] == "AAA"]
    assert row["action"] == "BUY" and broker.sent()[1] == ("AAA", "BUY", int(row["delta"]))
    assert ctx.portfolio.positions["AAA"] == int(row["target_qty"])


def test_a_cut_position_must_still_be_enough_of_its_target(make_context):
    broker = bank()
    broker.script_fills(FUND, ("CANCELLED", 1, PRICE))
    ctx = ready(make_context, broker, min_position_fraction=0.9)
    run(ctx)
    assert decisions(ctx)["AAA"] == "SKIP:below_min_fraction"


class Moving(Bank):
    """A bank whose price of one stock changes with the first sale of units."""

    move: tuple[str, float] = ("AAA", 1.0)

    def place_order(self, order):
        order_id = super().place_order(order)
        if order.symbol == FUND:
            self.ltps[f"NSE:{self.move[0]}"] *= self.move[1]
        return order_id


@pytest.mark.parametrize("moved, decision", [(1.5, "BUY"), (0.5, "SKIP:below_stop"), (0.99, "BUY")])
def test_the_stock_is_priced_and_tested_again_after_the_sale(make_context, moved, decision):
    broker = Moving(ISINS)
    broker.like(bank()).has({FUND: UNITS}, CASH)
    broker.move = ("AAA", moved)
    ctx = ready(make_context, broker)
    run(ctx)
    [row] = [row for row in read_table(ctx.artifacts.path / "candidates.csv") if row["symbol"] == "AAA"]
    assert row["decision"] == decision
    if moved > 1:  # dearer: fewer shares, for no more than what was covered
        assert int(row["qty"]) < int(row["target_qty"])
    elif decision == "BUY":  # cheaper: never more than was planned
        assert int(row["qty"]) == int(row["target_qty"])
    assert ctx.portfolio.cash >= 0


# ── the credit ───────────────────────────────────────────────────────────
def test_a_late_credit_is_waited_for(make_context):
    broker = bank()
    broker.looks = 7
    waits: list[float] = []
    ctx = ready(make_context, broker)
    ctx.sleep = waits.append
    run(ctx)
    assert decisions(ctx)["AAA"] == "BUY"
    assert waits[:6] == [ctx.settings.fill_poll_seconds] * 6  # step 3 had the first look, and the seventh was enough


def test_without_the_credit_the_run_buys_nothing_more_and_goes_on(make_context, caplog):
    held_before = {FUND: UNITS, "EEE": 7}
    broker = bank(held_before, cash=9_100.0)
    broker.never = True
    ctx = ready(make_context, broker, held_before, cash=9_100.0, fill_timeout_seconds=20, fill_poll_seconds=2)
    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)
    # the exit, a purchase the cash paid for before any unit was sold, and the units for the next
    assert [(sym, side) for sym, side, _ in broker.sent()] == [("EEE", "SELL"), ("AAA", "BUY"), SELLS_FUND]
    got = decisions(ctx)
    assert (got["AAA"], got["BBB"], got["CCC"]) == ("BUY", "SKIP:not_credited", "SKIP:not_credited")
    # CCC the cash alone would have paid for
    row = next(r for r in read_table(ctx.artifacts.path / "candidates.csv") if r["symbol"] == "CCC")
    assert float(row["est_cost"]) < ctx.portfolio.cash
    assert kinds(broker).count("funds") == 1 + 10  # step 3's, and as long as a fill is waited for: once, not for each
    assert read_portfolio(ctx.settings.out_file) == ctx.portfolio.held and meta(ctx)["status"] == "completed"
    assert "do not show the money of a sale of units for BBB" in caplog.text


def test_after_a_sale_without_a_verdict_a_purchase_waits_for_the_funds_too(make_context):
    held_before = {FUND: UNITS, "EEE": 7}
    broker = bank(held_before, cash=9_100.0)
    broker.deaf = {FUND}
    broker.script_fills(FUND, ("OPEN", 0, 0.0))
    ctx = ready(make_context, broker, held_before, cash=9_100.0)
    run(ctx)
    # BBB is cut to the cash there is, and even that waits until the account shows it
    assert decisions(ctx)["BBB"] == "BUY"
    assert kinds(broker)[-4:] == ["BUY AAA", "SELL LIQUID1", "funds", "BUY BBB"]


def test_a_new_price_never_makes_the_purchase_larger_than_what_was_shown(make_context):
    """The ledger may have a little more than the account shows. The dearer purchase goes by the account."""

    class Dearer(Bank):
        def funds(self) -> Funds:
            got = super().funds()
            if self.orders and len(self.orders) == 1:  # the look for the first purchase: its price moves right after
                s, planned = ctx.settings, 18
                one = gross_cost_for_buy(s, 1.0, planned)
                self.ltps["NSE:AAA"] = (ctx.portfolio.cash - 45.0) / one  # between what is shown and the ledger's
            return got

    broker = Dearer(ISINS).like(bank())
    broker.has({FUND: UNITS}, CASH - 90.0)  # within what the comparison lets pass
    ctx = ready(make_context, broker)
    run(ctx)
    [row] = [row for row in read_table(ctx.artifacts.path / "candidates.csv") if row["symbol"] == "AAA"]
    assert int(row["target_qty"]) == 18 and int(row["qty"]) == 17 and row["decision"] == "BUY"


def test_a_credit_that_covers_the_first_purchase_and_not_the_second(make_context):
    broker = bank()

    class Once(Bank):
        def funds(self) -> Funds:
            self.never = any(order.side == "BUY" for order in self.orders)  # nothing shows after the first purchase
            return super().funds()

    broker = Once(ISINS).like(broker)
    broker.has({FUND: UNITS}, CASH)
    ctx = ready(make_context, broker)
    run(ctx)
    got = decisions(ctx)
    assert (got["AAA"], got["BBB"], got["CCC"]) == ("BUY", "SKIP:not_credited", "SKIP:not_credited")


@pytest.mark.parametrize("answer", [None, math.nan, math.inf, RuntimeError("SECRET 4711")], ids=repr)
def test_a_read_that_fails_or_gives_no_figure_covers_nothing(make_context, caplog, answer):
    class Dumb(Bank):
        def funds(self) -> Funds:
            got = super().funds()
            if not self.orders:
                return got
            if isinstance(answer, Exception):
                raise answer
            return Funds(99_999.0, 99_999.0, 99_999.0, answer)  # and no other figure stands in for it

    broker = Dumb(ISINS).like(bank())
    broker.has({FUND: UNITS}, CASH)
    ctx = ready(make_context, broker)
    run(ctx)
    assert decisions(ctx)["AAA"] == "SKIP:not_credited" and "4711" not in caplog.text


def test_the_credit_is_a_ceiling_and_never_adds_to_the_ledgers_cash(make_context):
    broker = bank(cash=CASH + 80_000.0)  # the owner's money, which the ledger does not have
    ctx = ready(make_context, broker)
    run(ctx)
    assert sum(1 for sym, side, _ in broker.sent() if (sym, side) == SELLS_FUND) >= 1
    assert ctx.portfolio.cash >= 0


# ── no order in the fund on a doubt (point 5) ────────────────────────────
def no_order_in_the_fund(ctx, broker: Bank, reason: str, caplog) -> None:
    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)
    assert FUND not in {sym for sym, _, _ in broker.sent()}
    assert ctx.portfolio.units == {FUND: UNITS} and ctx.parking.doubts == {FUND: reason}
    assert f"PARKING {FUND}: no order in it goes out this run ({reason})" in caplog.text


PURPOSES = {
    "a purchase": {"reconcile": "warn"},
    "sell": {"park_cash_in": "sell", "reconcile": "warn"},
    "a withdrawal": {"env_cashflow": -20_000.0, "reconcile": "warn"},
    "the kill switch": {"kill_switch": True, "reconcile": "warn"},
}


@pytest.fixture(params=PURPOSES)
def purpose(request) -> dict:
    return PURPOSES[request.param]


def test_nothing_is_sold_where_the_holdings_are_not_read(make_context, caplog, purpose):
    class Blind(Bank):
        def holdings(self):
            raise RuntimeError("SECRET 4711")

    broker = Blind(ISINS).like(bank())
    broker.has({FUND: UNITS}, CASH)
    no_order_in_the_fund(ready(make_context, broker, **purpose), broker, "holdings_not_read", caplog)
    assert "4711" not in caplog.text


def test_nothing_is_sold_with_the_comparison_off(make_context, caplog, purpose):
    if "park_cash_in" in purpose:
        pytest.skip("refused by the settings")
    broker = bank()
    ctx = ready(make_context, broker, **(purpose | {"reconcile": "off"}))
    no_order_in_the_fund(ctx, broker, "not_compared", caplog)


@pytest.mark.parametrize("there", [UNITS - 1, UNITS + 1, 0])
def test_nothing_is_sold_where_the_units_are_not_the_brokers_quantity(make_context, caplog, purpose, there):
    broker = bank({FUND: there})
    no_order_in_the_fund(ready(make_context, broker, **purpose), broker, "units_differ", caplog)


@pytest.mark.parametrize("pledged", [1, None])
def test_nothing_is_sold_beside_a_pledge_or_where_nobody_says(make_context, caplog, purpose, pledged):
    broker = bank()
    broker.pledged = {FUND: pledged}
    no_order_in_the_fund(ready(make_context, broker, **purpose), broker, "pledged", caplog)


@pytest.mark.parametrize("reason, symbol, isin", [("other_symbol", "LIQUIDX", ISIN), ("other_isin", FUND, "INF0")])
def test_nothing_is_sold_where_the_broker_names_the_fund_otherwise(make_context, caplog, purpose, reason, symbol, isin):
    class Renamed(Bank):
        def holdings(self):
            rows = super().holdings()
            other = [Holding(symbol, "BSE", isin or "", 3, 0)] if reason == "other_isin" else []
            return [replace(r, tradingsymbol=symbol) for r in rows] + other

    broker = Renamed(ISINS).like(bank())
    broker.has({FUND: UNITS}, CASH)
    no_order_in_the_fund(ready(make_context, broker, **purpose), broker, reason, caplog)


def test_nothing_is_sold_where_kite_no_longer_lists_the_fund(make_context, caplog, purpose):
    broker = bank()
    broker._instruments = [i for i in broker._instruments if i.tradingsymbol != FUND]
    no_order_in_the_fund(ready(make_context, broker, **purpose), broker, "not_listed", caplog)


def test_nothing_is_sold_that_may_be_the_owners(make_context, caplog, purpose, tmp_path):
    broker = bank()
    ctx = ready(make_context, broker, **purpose)
    write_record(Path(ctx.settings.outside_holdings_file), on_record((ISIN, FUND)))
    no_order_in_the_fund(ctx, broker, "ownership_conflict", caplog)


@pytest.mark.parametrize("row", [order_row("COMPLETE", 5), order_row("SENDING"), order_row("COMPLETE", "")])
def test_nothing_is_sold_after_an_earlier_order_of_the_day_that_may_have_filled(make_context, caplog, purpose, row):
    broker = bank()
    ctx = ready(make_context, broker, **purpose)
    earlier_run(ctx, "091500-live", [row])  # of any stock
    no_order_in_the_fund(ctx, broker, "orders_today", caplog)


def test_an_earlier_order_that_ended_without_a_share_is_no_doubt(make_context):
    broker = bank()
    ctx = ready(make_context, broker, reconcile="warn")
    earlier_run(ctx, "091500-live", [order_row("REJECTED")])
    run(ctx)
    assert broker.sent()[0][:2] == SELLS_FUND


@pytest.mark.parametrize("step", [("OPEN", 0, 0.0), ("COMPLETE", None, 100.0)], ids=["never final", "no quantity"])
def test_nothing_is_sold_once_an_order_of_the_run_has_no_verdict(make_context, step):
    held_before = {FUND: UNITS, "EEE": 7}
    broker = bank(held_before)

    class Stuck(Bank):
        def cancel_order(self, order_id: str) -> None:
            self.calls.append(("cancel_order", order_id))  # and it stays as it is

    broker = Stuck(ISINS).like(broker)
    broker.has(held_before, CASH)
    broker.script_fills("EEE", step)  # the exit's order: a stock's
    ctx = ready(make_context, broker, held_before)
    run(ctx)
    assert broker.sent() == [("EEE", "SELL", 7)] and decisions(ctx)["AAA"] in (
        "SKIP:no_cash",
        "SKIP:below_min_fraction",
    )


# ── one direction a day, and what the paper run does (points 9, 14) ──────
def test_units_bought_earlier_on_the_date_are_not_sold(make_context):
    broker = bank()
    ctx = ready(make_context, broker, allow_kite_execution=False)
    day = EVEN_WEEK_WEDNESDAY.isoformat()
    with open(ctx.settings.trades_ledger_file, "w") as f:
        f.write("timestamp,side,symbol,qty,price,fees_pct,slippage_pct,cash_delta\n")
        f.write(f"{day},BUY,{FUND},5,1140,0,0,0.00\n")
    run(ctx)
    assert [i.symbol for i, _ in ctx.portfolio.intents if i.symbol == FUND] == []


@pytest.mark.parametrize(
    "more", [{"allow_kite_execution": False}, {"plan_only": True}, {"plan_only": True, "park_cash_in": "sell"}], ids=str
)
def test_a_paper_run_and_a_plan_take_a_sale_as_filled_and_credited(make_context, more: dict[str, Any]):
    broker = bank()
    broker.never = True
    ctx = ready(make_context, broker, **more)
    run(ctx)
    assert decisions(ctx)["AAA"] == "BUY"
    assert kinds(broker).count("funds") == (1 if ctx.settings.allow_kite_execution else 0)  # nothing is waited for
    assert broker.orders == [] or not ctx.settings.plan_only
    assert ctx.portfolio.units.get(FUND, 0) < UNITS and ctx.portfolio.cash >= -0.01


def test_a_plan_of_a_live_run_has_the_live_runs_doubts(make_context, caplog):
    broker = bank({FUND: UNITS + 1})
    no_order_in_the_fund(ready(make_context, broker, plan_only=True), broker, "units_differ", caplog)


# ── a withdrawal, ``sell`` and the kill switch (points 7, 10, 13) ────────
def test_a_withdrawal_takes_cash_then_units_then_stocks(make_context):
    shares = {FUND: 10, "AAA": 20, "BBB": 20}
    broker = bank(shares, cash=2_000.0)
    broker.quote_fund(1_100.0, None)  # any bid will do
    ctx = ready(
        make_context,
        broker,
        shares,
        cash=2_000.0,
        env_cashflow=-7_000.0,
        reconcile="warn",
        max_positions=2,
        trim_above_weight=1,
    )
    run(ctx)
    assert broker.sent() == [(FUND, "SELL", 5)]  # 4 bring 4,400 of the 5,000

    broker = bank(shares, cash=2_000.0)
    ctx = ready(
        make_context,
        broker,
        shares,
        cash=2_000.0,
        env_cashflow=-15_000.0,
        reconcile="warn",
        max_positions=2,
        trim_above_weight=1,
    )
    with open(ctx.settings.cash_ledger_file, "w"):  # the first run's withdrawal is no part of this one
        pass
    with open(ctx.settings.trades_ledger_file, "w"):
        pass
    for left in (ctx.artifacts.path.parent).glob("*/orders.csv"):
        left.unlink()
    run(ctx)
    assert broker.sent()[0] == (FUND, "SELL", 10) and broker.sent()[1][:2] == ("BBB", "SELL")  # the worse placed
    assert ctx.portfolio.cash >= 0 and ctx.portfolio.units == {}


def test_no_stock_is_sold_on_top_of_units_without_a_verdict(make_context, caplog):
    shares = {FUND: 10, "AAA": 20}

    class Stuck(Bank):
        def cancel_order(self, order_id: str) -> None:
            self.calls.append(("cancel_order", order_id))

    broker = Stuck(ISINS).like(bank())
    broker.has(shares, 2_000.0).script_fills(FUND, ("OPEN", 1, PRICE))
    ctx = ready(
        make_context,
        broker,
        shares,
        cash=2_000.0,
        env_cashflow=-7_000.0,
        reconcile="warn",
        max_positions=1,
        trim_above_weight=1,
    )
    run(ctx)
    assert broker.sent() == [(FUND, "SELL", 5)]
    assert "Short by 3875" in caplog.text and "no stock is sold on top of it" in caplog.text


FUND_ROW = {"symbol": FUND, "side": "SELL", "requested_qty": 2}


@pytest.mark.parametrize(
    "row, sold",
    [
        (order_row("OPEN", 0, **FUND_ROW), set()),
        (order_row("SENDING", 0, **FUND_ROW), set()),
        (order_row("COMPLETE", "", **FUND_ROW), set()),
        (order_row("COMPLETE", "x", **FUND_ROW), set()),
        (order_row("COMPLETE", "1.5", **FUND_ROW), set()),
        (order_row("COMPLETE", "-1", **FUND_ROW), set()),
        (order_row("COMPLETE", "nan", **FUND_ROW), set()),
        (order_row("COMPLETE", 3, **FUND_ROW), set()),
        (order_row("COMPLETE", 2, **FUND_ROW | {"requested_qty": ""}), set()),
        (order_row("SENDING", 0, **FUND_ROW | {"symbol": ""}), set()),
        (order_row("COMPLETE", 2, **FUND_ROW | {"symbol": " "}), set()),
        (order_row("COMPLETE", 2, **FUND_ROW), {"AAA"}),  # it has its verdict: what is still short, stocks bring
        (order_row("REFUSED", 0, **FUND_ROW), {FUND, "AAA"}),  # its unit, and what one does not bring
        (order_row("OPEN", 0), {"AAA"}),  # a stock's: a sale of it is booked or it is not, as before ADR-056
    ],
    ids=[
        "open",
        "sending",
        "no quantity",
        "no number",
        "a part of a unit",
        "below nought",
        "nan",
        "more than was asked",
        "nobody says what was",
        "nobody says of what",
        "nor of what it filled in",
        "filled",
        "refused",
        "a stock's",
    ],
)
@pytest.mark.parametrize("units", [1, 0])  # with none left and parking off, the earlier run's order is as open
def test_no_stock_is_sold_on_top_of_an_earlier_runs_units_without_a_verdict(make_context, row, sold, units):
    shares = {FUND: units, "AAA": 20} if units else {"AAA": 20}
    broker = bank(shares, 2_000.0)
    short = {"cash": 2_000.0, "env_cashflow": -4_000.0, "trim_above_weight": 1}
    ctx = ready(make_context, broker, shares, reconcile="warn", max_positions=1, **short)
    earlier_run(ctx, "091500-live", [row])
    run(ctx)
    assert (ctx.parking is None) == (units == 0)
    assert {sym for sym, side, _ in broker.sent() if side == "SELL"} == (sold if units else sold - {FUND})


@pytest.mark.parametrize("units", [1, 0])
def test_no_stock_is_sold_on_top_of_an_earlier_table_nobody_can_read(make_context, caplog, units):
    shares = {FUND: units, "AAA": 20} if units else {"AAA": 20}
    broker = bank(shares, 2_000.0)
    short = {"cash": 2_000.0, "env_cashflow": -4_000.0, "trim_above_weight": 1}
    ctx = ready(make_context, broker, shares, reconcile="warn", max_positions=1, **short)
    (earlier_run(ctx, "091500-live", []) / "orders.csv").write_text("no,such,table\n")
    run(ctx)
    assert broker.sent() == [] and "Short by 2000" in caplog.text


# a withdrawal of exactly what whole units bring: no charge, no cushion, and nothing for a hair's sake
FREE: dict[str, Any] = {"charge_model": "flat", "fees_pct": 0.0, "slippage_pct": 0.0}


@pytest.mark.parametrize("units, short, sold", [(2, PRICE, 1), (1, PRICE, 1), (2, 2 * PRICE, 2), (3, PRICE + 0.01, 2)])
def test_a_withdrawal_sells_not_a_unit_and_not_a_stock_too_many(make_context, units, short, sold):
    shares = {FUND: units, "AAA": 20}
    broker = bank(shares, 0.0)
    more = {"env_cashflow": -short, "reconcile": "warn", "max_positions": 1, "trim_above_weight": 1}
    ctx = ready(make_context, broker, shares, cash=0.0, **(FREE | more))
    run(ctx)
    assert broker.sent() == [(FUND, "SELL", sold)]
    assert ctx.portfolio.cash == pytest.approx(sold * PRICE - short, abs=1e-6)


@pytest.mark.parametrize("units", [5, 1])  # nor a unit of the next fund
@pytest.mark.parametrize("costs", [FREE, {"slippage_pct": 0.0}], ids=["free", "with charges"])
def test_a_sum_that_is_a_hair_off_is_one_that_is_covered(make_context, units, costs):
    """0.1 + 0.2 is no 0.3: what floats add to what is short, or leave of it, costs no unit and no stock."""
    shares = {FUND: units, OTHER: 5, "AAA": 20}
    broker = bank(shares, 0.0).list_fund(OTHER, 9_002)
    ctx = ready(make_context, broker, shares, cash=0.0, reconcile="warn", trim_above_weight=1, **costs)
    ctx.portfolio.take(shares)
    ctx.parking = pk.Parking({}, {FUND: units, OTHER: 5})
    ctx.ownership = Ownership(None, (), {})
    ctx.portfolio.cash = -(net_proceeds_for_sell(ctx.settings, PRICE, 1, dp_due=True, symbol=FUND) + 5e-7)
    raise_cash_if_needed(ctx, [])
    assert broker.sent() == [(FUND, "SELL", 1)] and pk.covered(-ctx.portfolio.cash)


# ── one order's doubt stops the next, whichever fund (point 5) ───────────


@pytest.mark.parametrize("purpose", PURPOSES, ids=str)
def test_after_an_order_without_a_verdict_no_other_fund_is_sold_either(make_context, purpose):
    shares = {FUND: 5, OTHER: 5}
    broker = bank(shares, 100.0).list_fund(OTHER, 9_002)
    broker.script_fills(FUND, ("COMPLETE", None, PRICE)).script_fills(OTHER, ("COMPLETE", None, PRICE))
    ctx = ready(make_context, broker, shares, cash=100.0, **PURPOSES[purpose])
    run(ctx)
    assert [sym for sym, _, _ in broker.sent()] in ([FUND], [OTHER])  # the first, and never the second
    assert ctx.portfolio.units == shares and ctx.parking.sent


# ── what a fill has to say to be booked (points 5, 6) ────────────────────
class Odd(Bank):
    """An account whose answer on an order in the fund is a row of Kite's, read as every such row is."""

    answer: tuple[object, object] = (0, 0.0)

    def order_status(self, order_id: str) -> OrderStatus:
        order = self._placed[order_id]
        if order.symbol != FUND:
            return super().order_status(order_id)
        filled, average = self.answer
        return _order_status_from(order_id, {"status": "COMPLETE", "filled_quantity": filled, "average_price": average})


def odd(filled: object, average: object) -> Odd:
    """Five units and Rs 100 in a bear market, and what is answered on an order for the units."""
    broker = Odd(ISINS)
    broker.like(bank().turn(bull=False)).has({FUND: 5}, 100.0)
    broker.answer = (filled, average)
    return broker


@pytest.mark.parametrize(
    "filled", [1.5, "1.5", None, "", "x", math.nan, "NaN", math.inf, -1, "-1", True, 6, 10**9, [5]], ids=repr
)
def test_a_quantity_that_cannot_be_books_nothing_and_leaves_the_order_open(make_context, caplog, filled):
    """Five units are asked for."""
    broker = odd(filled, PRICE)
    ctx = ready(make_context, broker, {FUND: 5}, cash=100.0, park_cash_in="sell", reconcile="warn")
    run(ctx)
    assert broker.sent() == [(FUND, "SELL", 5)] and ctx.portfolio.units == {FUND: 5}
    assert ctx.portfolio.cash == 100.0 and read_table(Path(ctx.settings.trades_ledger_file)) == []
    assert ctx.parking.sellable == {FUND: 5} and ctx.parking.sent and pk.unsettled(ctx, in_a_fund=True)
    [row] = read_table(ctx.artifacts.path / "orders.csv")
    assert (row["status"], row["filled_qty"]) == ("COMPLETE", "") and open_in_a_fund(row)
    assert parked(ctx) == [("SELL", "sell", "SKIP:no_fill:unsettled")]
    assert "nothing is booked for it" in caplog.text


@pytest.mark.parametrize("average", [math.nan, "NaN", math.inf, 0.0, -1.0, None, "", "N/A", True, [1_140.0]], ids=repr)
def test_an_average_that_is_no_price_is_booked_at_the_price_the_order_went_out_at(make_context, average):
    broker = odd(5, average)
    ctx = ready(make_context, broker, {FUND: 5}, cash=100.0, park_cash_in="sell", reconcile="warn")
    run(ctx)
    [row] = read_table(Path(ctx.settings.trades_ledger_file))
    assert (row["symbol"], row["qty"], float(row["price"])) == (FUND, "5", PRICE) and ctx.portfolio.units == {}
    worth = 5 * PRICE - FUND_SCHEDULE.charges("SELL", 5 * PRICE) - 15.34
    assert ctx.portfolio.cash == pytest.approx(100.0 + worth, abs=0.01)


def test_a_stock_filled_for_more_than_was_asked_is_no_verdict_to_trade_a_fund_on(make_context):
    held_before = {FUND: UNITS, "EEE": 7}
    broker = bank(held_before)
    broker.settled["EEE"] = 9
    broker.script_fills("EEE", ("COMPLETE", 8, 100.0))  # seven were
    ctx = ready(make_context, broker, held_before, reconcile="warn")
    run(ctx)
    assert broker.sent() == [("EEE", "SELL", 7)] and pk.unsettled(ctx) and not pk.unsettled(ctx, in_a_fund=True)
    # and what is booked of a stock is what ADR-019 and ADR-042 say, as before
    assert [row["qty"] for row in read_table(Path(ctx.settings.trades_ledger_file))] == ["8"]
    assert [row["filled_qty"] for row in read_table(ctx.artifacts.path / "orders.csv")] == ["8"]


def test_the_money_of_a_withdrawals_sale_waits_for_the_credit_before_it_pays_for_a_stock(make_context):
    broker = bank()
    broker.never = True
    ctx = ready(make_context, broker, env_cashflow=-1_000.0, reconcile="warn")
    run(ctx)
    assert decisions(ctx)["AAA"] == "SKIP:not_credited"


def test_sell_sells_every_unit_at_any_bid_and_the_run_buys_with_the_money(make_context):
    broker = bank()
    broker.quote_fund(1_100.0, 1_200.0)
    ctx = ready(make_context, broker, park_cash_in="sell")
    run(ctx)
    assert broker.sent()[0] == (FUND, "SELL", UNITS) and decisions(ctx)["AAA"] == "BUY"
    assert ctx.portfolio.units == {} and FUND not in read_portfolio(ctx.settings.out_file)
    assert [sym for sym, side, _ in broker.sent() if side == "BUY"] == ["AAA", "BBB", "CCC"]


def test_the_kill_switch_sells_the_units_after_the_stocks_and_names_what_is_left(make_context, caplog):
    shares = {FUND: UNITS, "AAA": 20}
    broker = bank(shares)
    broker.settled, broker.bought = {FUND: 80, "AAA": 20}, {FUND: 7}
    broker.quote_fund(1_100.0, None)
    ctx = ready(make_context, broker, shares, kill_switch=True)
    run(ctx)
    assert broker.sent() == [("AAA", "SELL", 20), (FUND, "SELL", 80)]
    assert f"units still held after the sale of all (kill_switch): {FUND} x7" in caplog.text
    assert read_portfolio(ctx.settings.out_file) == {FUND: 7}
    said = meta(ctx)["parked"]
    assert said["units_before"] == {FUND: UNITS} and said["units_after"] == {FUND: 7}


@pytest.mark.parametrize("bid", [None, 0.0, -1.0, math.inf, math.nan])
def test_without_a_bid_that_is_a_price_nothing_is_sold_whoever_asks(make_context, purpose, bid):
    broker = bank()
    broker.quote_fund(bid, 1_140.0)
    ctx = ready(make_context, broker, **purpose)
    run(ctx)
    assert FUND not in {sym for sym, _, _ in broker.sent()}


# ── the price (point 10) ─────────────────────────────────────────────────
BOOKS = [
    (1_139.99, 1_140.00, 1_139.99, 1_140.00),
    (1_140.00, 1_140.00, 1_140.00, 1_140.00),  # locked, not crossed
    (3_999.0, 4_001.0, 3_999.0, 4_001.0),  # 2 over a mean of 4,000: five hundredths of a per cent to the hair
    (3_999.0, 4_001.01, "spread", "spread"),
    (1_140.01, 1_140.00, "crossed_book", "crossed_book"),
    (None, 1_140.00, "empty_book", "empty_book"),
    (1_140.00, None, "empty_book", "empty_book"),
    (0.0, 1_140.00, "no_price", "no_price"),
    (1_140.00, math.inf, "no_price", "no_price"),
    (math.nan, 1_140.00, "no_price", "no_price"),
    (-1.0, 1_140.00, "no_price", "no_price"),
    (1_139.995, 1_140.005, 1_139.99, 1_140.01),  # off the grid: down for a sale, up for a purchase
    (1_140.004, 1_140.001, "crossed_book", "crossed_book"),  # and on the grid they would not cross
    (10.009, 10.011, "spread", "spread"),  # two hundredths of a per cent off the grid, and two tenths on it
    (0.009, 0.009, "no_price", "no_price"),  # there is nothing below a paisa to go out at
]


@pytest.mark.parametrize("bid, ask, sale, purchase", BOOKS)
def test_a_book_gives_a_price_only_where_it_has_both_and_close_together(make_context, bid, ask, sale, purchase):
    ctx = make_context(bank().quote_fund(bid, ask))
    fund = FUNDS[FUND]
    assert pk.price_of(ctx, fund, "SELL") == sale
    assert pk.price_of(ctx, fund, "BUY") == purchase


def test_a_sale_that_takes_any_bid_asks_for_nothing_but_the_bid(make_context):
    ctx = make_context(broker := bank())
    for bid, ask in ((1_000.0, None), (1_000.0, 1_140.0), (1_150.0, 1_140.0), (1_000.0, math.nan)):
        broker.quote_fund(bid, ask)
        assert pk.price_of(ctx, FUNDS[FUND], "SELL", any_bid=True) == bid
    broker.quote_fund(1_000.009, None)
    assert pk.price_of(ctx, FUNDS[FUND], "SELL", any_bid=True) == 1_000.0
    broker.quote_fund(0.009, None)
    assert pk.price_of(ctx, FUNDS[FUND], "SELL", any_bid=True) == "no_price"
    broker.quotes.clear()
    assert pk.price_of(ctx, FUNDS[FUND], "SELL", any_bid=True) == "no_price"


def test_a_quote_that_raises_is_no_price_and_no_end_of_the_run(make_context, caplog):
    class Mute(Bank):
        def quote(self, keys):
            raise RuntimeError("SECRET 4711")

    broker = Mute(ISINS).like(bank())
    broker.has({FUND: UNITS}, CASH)
    ctx = ready(make_context, broker)
    run(ctx)
    assert broker.sent() == [] and meta(ctx)["status"] == "completed" and "4711" not in caplog.text


def test_a_fund_never_goes_out_from_the_way_a_stock_does(make_context, caplog):
    broker = bank()
    broker.quotes[f"NSE:{FUND}"] = Quote(PRICE, PRICE, PRICE)
    ctx = ready(make_context, broker)
    ctx.portfolio.take({FUND: UNITS})
    ctx.portfolio.cash = 10_000.0
    assert safe_sell(ctx, FUND, 1) is None and safe_buy(ctx, FUND, 1) is None  # it would be a MARKET order
    assert broker.orders == [] and "a liquid fund is traded by the parking alone" in caplog.text
    assert [*ctx.portfolio.refusals.values()] == ["liquid_fund"] * 2


NOT_THE_PARKINGS = [
    ("SELL", "unpark:sell", 1, (PRICE, "MARKET")),
    ("BUY", "park", 1, (PRICE, "MARKET")),
    ("BUY", "unpark:sell", 1, (PRICE, "LIMIT")),
    ("SELL", "park", 1, (PRICE, "LIMIT")),
    ("SELL", "direct", 1, (PRICE, "LIMIT")),
    ("SELL", "kill_switch", 1, (PRICE, "LIMIT")),
    ("SELL", "unpark:sell", 1, (0.0, "LIMIT")),
    ("SELL", "unpark:sell", 1, (math.nan, "LIMIT")),
    ("SELL", "unpark:sell", 1, (math.inf, "LIMIT")),
    ("SELL", "unpark:sell", 0, (PRICE, "LIMIT")),
]


@pytest.mark.parametrize("plan", [False, True], ids=["live", "plan"])
@pytest.mark.parametrize("side, reason, units, checked", NOT_THE_PARKINGS)
def test_what_is_no_order_of_the_parkings_does_not_go_out(make_context, caplog, plan, side, reason, units, checked):
    broker = bank()
    ctx = ready(make_context, broker, plan_only=plan)
    ctx.portfolio.take({FUND: UNITS})
    intent = TradeIntent(FUND, side, units, reason, PRICE)
    assert trade(ctx, intent, checked=checked) is None
    assert broker.orders == [] and ctx.portfolio.orders == [] and ctx.portfolio.units == {FUND: UNITS}
    assert ctx.portfolio.refusals == {intent: "liquid_fund"} and "no order of the parking's" in caplog.text


@pytest.mark.parametrize("side, reason", [("SELL", "unpark:withdrawal"), ("BUY", "park")])
def test_what_is_one_goes_out_as_it_is(make_context, side, reason):
    broker = bank()
    ctx = ready(make_context, broker)
    fill = trade(ctx, TradeIntent(FUND, side, 2, reason, PRICE), checked=(PRICE, "LIMIT"))
    assert fill is not None and fill.filled == 2
    assert [(o.order_type, o.limit_price) for o in broker.orders] == [("LIMIT", PRICE)]
