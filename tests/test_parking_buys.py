"""What a run leaves is parked last, and what it says of it (ADR-056, points 2, 3, 8, 9, 14, 15).

Whole runs against ``parking_kit.Bank``. Every figure is made up.
"""

from __future__ import annotations

import json
import logging
import math
from pathlib import Path
from typing import Any

import pytest

from fakes import EVEN_WEEK_WEDNESDAY
from parking_kit import FUND, ISIN, PRICE, Bank
from stocks_on_the_move import files
from stocks_on_the_move.charges import FUND_SCHEDULE
from stocks_on_the_move.ledger import read_portfolio
from stocks_on_the_move.outside import write_record
from stocks_on_the_move.pipeline import run
from stocks_on_the_move.reporting import PARKING_COLUMNS
from stocks_on_the_move.universe import StaticUniverse
from test_block_buys import earlier_run, order_row
from test_outside_run import ISINS, on_record
from test_parking_sales import bank, decisions, meta, parked, ready
from test_reconcile import LOG, read_table

CASH = 60_000.0
ASK = PRICE + 0.01
OTHER = "LIQUIDADD"
EMPTY: dict[str, int] = {}


def parks(make_context, broker: Bank, shares: dict[str, int] | None = None, cash: float = CASH, **overrides):
    settings: dict[str, Any] = {"park_cash_in": FUND, **overrides}
    return ready(make_context, broker, EMPTY if shares is None else shares, cash, **settings)


def purchase(ctx) -> dict[str, str]:
    [row] = [row for row in read_table(ctx.artifacts.path / "parking.csv") if row["purpose"] == "park"]
    return row


# ── the purchase (point 8) ───────────────────────────────────────────────
def test_what_a_run_leaves_buys_whole_units_after_every_stock(make_context):
    broker = bank(EMPTY, CASH)
    ctx = parks(make_context, broker)
    run(ctx)

    *stocks, (fund, side, units) = broker.sent()
    assert [sym for sym, _, _ in stocks] == ["AAA", "BBB", "CCC"] and (fund, side) == (FUND, "BUY")
    order = broker.orders[-1]
    assert (order.order_type, order.limit_price) == ("LIMIT", ASK)
    # the most the cash pays for with its charges, and no more: worked out from what the stocks left
    cost = units * ASK + FUND_SCHEDULE.charges("BUY", units * ASK)
    left = ctx.portfolio.cash + cost
    one_more = (units + 1) * ASK + FUND_SCHEDULE.charges("BUY", (units + 1) * ASK)
    assert cost <= left < one_more and ctx.portfolio.cash >= 0
    assert ctx.portfolio.units == {FUND: units} and FUND not in ctx.portfolio.positions
    assert read_portfolio(ctx.settings.out_file) == ctx.portfolio.positions | {FUND: units}
    assert parked(ctx) == [("BUY", "park", "BUY")]
    assert [i.reason for i, _ in ctx.portfolio.intents if i.symbol == FUND] == ["park"]


def test_a_bear_regime_parks_as_a_bull_one_does(make_context):
    broker = bank(EMPTY, CASH).turn(bull=False)
    ctx = parks(make_context, broker)
    run(ctx)
    units = math.floor(CASH / (ASK * (1 + FUND_SCHEDULE.rate("BUY"))))
    assert broker.sent() == [(FUND, "BUY", units)]
    said = meta(ctx)["parked"]
    assert said["units_before"] == {} and said["units_after"] == {FUND: units}
    assert said["setting"] == FUND and said["value_after"] == pytest.approx(units * PRICE)
    assert said["doubts"] == {} and said["not_credited"] is False
    assert meta(ctx)["positions_after"] == {}  # units are cash that earns, and no position
    assert meta(ctx)["equity_after"] == pytest.approx(ctx.portfolio.cash + units * PRICE, abs=0.01)


@pytest.mark.parametrize("cash, units", [(9_999.0, 0), (10_267.0, 0), (10_268.0, 9), (11_407.0, 9), (11_408.0, 10)])
def test_the_least_worth_buying_is_the_value_of_the_whole_units(make_context, cash, units):
    # nine units are worth 10,260.09, and a step expects them to take 10,267.14 with the charges and SLIPPAGE_PCT's
    # cushion; eight are worth 9,120.08, which is under the 10,000. Ten are expected to take 11,407.94
    broker = bank(EMPTY, cash).turn(bull=False)
    ctx = parks(make_context, broker, cash=cash)
    run(ctx)
    assert broker.sent() == ([(FUND, "BUY", units)] if units else [])
    assert purchase(ctx)["decision"] == ("BUY" if units else "SKIP:below_minimum")


def test_a_minimum_of_nought_still_buys_only_whole_units(make_context):
    for cash, sent in ((1_139.0, []), (1_141.0, [(FUND, "BUY", 1)])):
        broker = bank(EMPTY, cash).turn(bull=False)
        ctx = parks(make_context, broker, cash=cash, park_min_value=0.0)
        run(ctx)
        assert broker.sent() == sent


def test_units_are_added_to_the_units_there_are(make_context):
    broker = bank({FUND: 5}, CASH).turn(bull=False)
    ctx = parks(make_context, broker, {FUND: 5})
    run(ctx)
    [(_, _, units)] = broker.sent()
    assert ctx.portfolio.units == {FUND: 5 + units}


# ── what holds it back ───────────────────────────────────────────────────
def kept(ctx, broker: Bank, reason: str) -> None:
    run(ctx)
    assert (FUND, "BUY") not in {(sym, side) for sym, side, _ in broker.sent()}
    assert purchase(ctx)["decision"] == f"SKIP:{reason}" and meta(ctx)["status"] == "completed"


def test_nothing_is_parked_where_the_runs_buys_are_held_back(make_context):
    broker = bank(EMPTY, CASH - 5_000.0)
    kept(parks(make_context, broker), broker, "reconcile")


def test_nothing_is_parked_where_the_ledger_is_short(make_context):
    broker = bank({"AAA": 20}, 0.0).turn(bull=False)
    broker.ltps.pop("NSE:AAA")  # a stock that cannot be sold for the withdrawal
    ctx = parks(make_context, broker, {"AAA": 20}, 0.0, env_cashflow=-50_000.0, reconcile="warn")
    run(ctx)
    assert ctx.portfolio.cash < 0 and purchase(ctx)["decision"] == "SKIP:below_minimum"


def test_nothing_is_parked_where_the_money_of_a_sale_was_waited_for_in_vain(make_context):
    broker = bank({FUND: 87}, 500.0)
    broker.never = True
    kept(parks(make_context, broker, {FUND: 87}, 500.0, park_min_value=0.0), broker, "not_credited")


def test_nothing_is_parked_on_a_day_with_a_sale_of_units(make_context):
    broker = bank({FUND: 87}, 500.0)
    ctx = parks(make_context, broker, {FUND: 87}, 500.0, park_min_value=0.0)
    run(ctx)
    assert decisions(ctx)["AAA"] == "BUY" and broker.sent()[0][:2] == (FUND, "SELL")
    assert purchase(ctx)["decision"] == "SKIP:sold_today"


def test_a_sale_of_one_fund_parks_nothing_in_another_that_day(make_context):
    """The last unit goes for a withdrawal, and what it brings beyond that is not confirmed for a unit of the next."""
    broker = bank({OTHER: 1}, 0.0).turn(bull=False).list_fund(OTHER, 9_002).list_fund(price=100.0)
    broker.never = True
    ctx = parks(make_context, broker, {OTHER: 1}, 0.0, env_cashflow=-300.0, reconcile="warn", park_min_value=0)
    run(ctx)
    assert broker.sent() == [(OTHER, "SELL", 1)] and ctx.portfolio.units == {} and ctx.portfolio.cash > 800
    assert purchase(ctx)["decision"] == "SKIP:sold_today"


def ledger_row(ctx, side: str, symbol: str) -> None:
    with open(ctx.settings.trades_ledger_file, "w") as f:
        f.write("timestamp,side,symbol,qty,price,fees_pct,slippage_pct,cash_delta\n")
        f.write(f"{EVEN_WEEK_WEDNESDAY.isoformat()},{side},{symbol},5,1140,0,0,0.00\n")


@pytest.mark.parametrize("symbol", [FUND, OTHER])
def test_nor_does_one_that_an_earlier_run_of_the_day_booked(make_context, symbol):
    ctx = parks(make_context, broker := bank(EMPTY, CASH).turn(bull=False), reconcile="warn")
    ledger_row(ctx, "SELL", symbol)
    run(ctx)
    assert broker.sent() == [] and purchase(ctx)["decision"] == "SKIP:sold_today"


@pytest.mark.parametrize("symbol", [FUND, OTHER])
def test_and_no_fund_is_sold_on_a_day_one_was_bought(make_context, symbol):
    broker = bank({FUND: 5}, 100.0).turn(bull=False)
    ctx = parks(make_context, broker, {FUND: 5}, 100.0, park_cash_in="sell")
    ledger_row(ctx, "BUY", symbol)
    run(ctx)
    assert broker.sent() == [] and ctx.portfolio.units == {FUND: 5}


def test_nothing_is_parked_beside_units_of_another_fund(make_context):
    other = "LIQUIDADD"
    broker = bank({other: 3}, CASH).turn(bull=False).list_fund(other, 9_002, 1_100.0)
    kept(parks(make_context, broker, {other: 3}), broker, "other_fund")


@pytest.mark.parametrize("step", [("OPEN", 0, 0.0), ("COMPLETE", None, 100.0)], ids=["never final", "no quantity"])
def test_nothing_is_parked_after_a_stock_order_without_a_verdict(make_context, step):
    class Stuck(Bank):
        def cancel_order(self, order_id: str) -> None:
            self.calls.append(("cancel_order", order_id))

    broker = Stuck(ISINS).like(bank(EMPTY, CASH))
    broker.has(EMPTY, CASH).script_fills("CCC", step)
    kept(parks(make_context, broker), broker, "order_unsettled")


def test_a_stock_order_that_is_rejected_holds_nothing_back(make_context):
    broker = bank(EMPTY, CASH)
    broker.script_fills("CCC", ("REJECTED", 0, 0.0))
    ctx = parks(make_context, broker)
    run(ctx)
    assert broker.sent()[-1][:2] == (FUND, "BUY")


def test_nothing_is_parked_in_a_fund_the_owner_may_have(make_context, caplog):
    broker = bank({FUND: 9}, CASH)  # at the broker, and not in the ledger
    ctx = parks(make_context, broker, EMPTY, reconcile="warn")  # block_buys holds back every purchase for it
    with caplog.at_level(logging.INFO, logger=LOG):
        kept(ctx, broker, "outside_portfolio")  # ADR-053: what the ledger does not have is not the strategy's
    assert caplog.text.count("idle cash stays cash") == 1


def test_nothing_is_parked_in_a_fund_on_record_as_the_owners_and_the_stocks_are_bought(make_context):
    broker = bank({FUND: 9}, CASH)
    ctx = parks(make_context, broker, EMPTY)
    write_record(Path(ctx.settings.outside_holdings_file), on_record((ISIN, FUND)))
    kept(ctx, broker, "outside_portfolio")
    assert [sym for sym, _, _ in broker.sent()] == ["AAA", "BBB", "CCC"]


def test_nothing_is_parked_after_an_order_of_an_earlier_run_of_the_day(make_context):
    broker = bank(EMPTY, CASH)
    ctx = parks(make_context, broker, reconcile="warn")
    earlier_run(ctx, "091500-live", [order_row("COMPLETE", 5)])
    kept(ctx, broker, "orders_today")


@pytest.mark.parametrize(
    "bid, ask, reason",
    [(1_139.0, 1_141.0, "spread"), (1_141.0, 1_140.0, "crossed_book"), (None, 1_140.0, "empty_book"),
     (1_140.0, None, "empty_book"), (1_140.0, math.inf, "no_price")],
)  # fmt: skip
def test_nothing_is_parked_at_a_bad_price(make_context, bid, ask, reason):
    broker = bank(EMPTY, CASH).quote_fund(bid, ask)
    kept(parks(make_context, broker), broker, reason)


def test_nothing_is_parked_by_the_kill_switch_or_by_none_or_by_sell(make_context):
    runs: list[dict[str, Any]] = [{"kill_switch": True}, {"park_cash_in": "none"}, {"park_cash_in": "sell"}]
    for more in runs:
        broker = bank({"AAA": 20}, CASH)
        ctx = parks(make_context, broker, {"AAA": 20}, **more)
        run(ctx)
        assert FUND not in {sym for sym, _, _ in broker.sent()}


# ── what becomes of the order ────────────────────────────────────────────
def test_a_part_that_fills_is_booked_and_the_rest_stays_cash(make_context):
    broker = bank(EMPTY, CASH).turn(bull=False)
    broker.script_fills(FUND, ("CANCELLED", 7, ASK))
    ctx = parks(make_context, broker)
    run(ctx)
    assert ctx.portfolio.units == {FUND: 7} and purchase(ctx)["decision"] == "BUY:partial"
    assert ctx.portfolio.cash == pytest.approx(CASH - 7 * ASK - FUND_SCHEDULE.charges("BUY", 7 * ASK))


def test_a_second_write_of_the_snapshot_that_is_cut_short_leaves_the_first(make_context, monkeypatch):
    broker = bank(EMPTY, CASH)
    ctx = parks(make_context, broker)
    real, written = files.os.replace, []

    def replace(tmp, path):
        if str(path).endswith("next_portfolio.csv"):
            written.append(path)
            if len(written) == 2:
                raise OSError("the disk is gone")
        real(tmp, path)

    monkeypatch.setattr(files.os, "replace", replace)
    with pytest.raises(OSError, match="the disk is gone"):
        run(ctx)
    bought = {sym: qty for sym, side, qty in broker.sent() if sym != FUND}
    assert set(bought) == {"AAA", "BBB", "CCC"} and read_portfolio(ctx.settings.out_file) == bought
    assert broker.sent()[-1][0] == FUND and not list(Path(ctx.settings.out_file).parent.glob("*.tmp"))


def test_a_purchase_of_units_that_ends_the_run_does_not_cost_the_stocks_their_row(make_context):
    class Breaks(Bank):
        def place_order(self, order):
            if order.symbol == FUND:
                raise KeyboardInterrupt
            return super().place_order(order)

    broker = Breaks(ISINS).like(bank(EMPTY, CASH))
    broker.has(EMPTY, CASH)
    ctx = parks(make_context, broker)
    with pytest.raises(KeyboardInterrupt):
        run(ctx)
    bought = {sym: qty for sym, side, qty in broker.sent()}
    assert set(bought) == {"AAA", "BBB", "CCC"} and read_portfolio(ctx.settings.out_file) == bought


# ── plans and paper runs (point 14) ──────────────────────────────────────
def test_a_plan_says_what_it_would_park_and_writes_no_file_of_the_account(make_context):
    broker = bank(EMPTY, CASH)
    ctx = parks(make_context, broker, plan_only=True)
    run(ctx)
    assert broker.orders == [] and purchase(ctx)["decision"] == "BUY" and int(purchase(ctx)["qty"]) > 0
    assert not Path(ctx.settings.out_file).exists() and not Path(ctx.settings.trades_ledger_file).exists()


def test_a_paper_run_parks_and_the_next_one_sells_what_it_bought(make_context):
    broker = bank(EMPTY, 0.0).turn(bull=False)
    ctx = parks(make_context, broker, allow_kite_execution=False)
    run(ctx)
    assert ctx.portfolio.units[FUND] == int(purchase(ctx)["qty"])
    rows = read_table(Path(ctx.settings.trades_ledger_file))
    assert [(r["symbol"], r["side"]) for r in rows] == [(FUND, "BUY")]
    assert rows[0]["timestamp"].startswith(EVEN_WEEK_WEDNESDAY.isoformat())


# ── the report (point 15) ────────────────────────────────────────────────
def test_the_table_and_the_record_are_there_only_when_a_fund_is_in_play(make_context):
    broker = bank(EMPTY, CASH)
    ctx = parks(make_context, broker, park_cash_in="none")
    run(ctx)
    assert "parked" not in meta(ctx) and not (ctx.artifacts.path / "parking.csv").exists()

    ctx = parks(make_context, bank(EMPTY, CASH))
    run(ctx)
    with open(ctx.artifacts.path / "parking.csv") as f:
        assert f.readline().strip().split(",") == PARKING_COLUMNS


def test_units_without_a_price_are_written_down_as_such_and_the_run_still_ends(make_context):
    class Silent(Bank):
        def ltp(self, keys):
            return {k: v for k, v in super().ltp(keys).items() if FUND not in k}

    broker = Silent(ISINS).like(bank({FUND: 5}, 900.0).turn(bull=False))
    broker.has({FUND: 5}, 900.0)
    broker.candles[9_001] = []
    ctx = parks(make_context, broker, {FUND: 5}, 900.0)
    run(ctx)
    got = meta(ctx)
    assert got["status"] == "completed" and got["parked"]["units_after"] == {FUND: 5}
    assert got["parked"]["value_after"] is None and got["unpriced"] == {FUND: None}  # not known, and never nought


class Quoteless(Bank):
    """No last price for the fund before ``back`` reads of it, or never."""

    back, asked = 10**9, 0

    def ltp(self, keys):
        prices = super().ltp(keys)
        if f"NSE:{FUND}" in prices:
            self.asked += 1
            if self.asked <= self.back:
                del prices[f"NSE:{FUND}"]
        return prices


def quoteless(shares: dict[str, int], cash: float, closes: list[float] | None = None) -> Quoteless:
    broker = Quoteless(ISINS)
    broker.like(bank(EMPTY, CASH).turn(bull=False).list_fund(closes=closes)).has(shares, cash)
    return broker


def test_units_bought_this_run_have_their_last_close_too(make_context):
    broker = quoteless(EMPTY, CASH, closes=[PRICE - 2.0] * 200)
    ctx = parks(make_context, broker)
    run(ctx)
    units, got = ctx.portfolio.units[FUND], meta(ctx)
    assert units > 50 and got["unpriced"] == {FUND: PRICE - 2.0}
    assert got["parked"]["value_after"] == units * (PRICE - 2.0)
    assert got["equity_after"] == pytest.approx(got["cash_after"] + units * (PRICE - 2.0))


@pytest.mark.parametrize("more", [{}, {"kill_switch": True}], ids=["a run", "the kill switch"])
def test_the_opening_and_the_kill_switch_have_the_last_close_of_the_units(make_context, more):
    broker = quoteless({FUND: 5}, 900.0)
    broker.quote_fund(None, None)  # so that none is sold
    ctx = parks(make_context, broker, {FUND: 5}, 900.0, **more)
    run(ctx)
    got = meta(ctx)
    assert got["equity_before"] == got["equity_after"] == pytest.approx(900.0 + 5 * PRICE)
    assert got["parked"]["value_after"] == 5 * PRICE and got["unpriced"] == {FUND: PRICE}


def test_a_run_that_ends_at_an_empty_list_says_what_the_units_were_worth_at_its_start(make_context):
    broker = quoteless({FUND: 5}, 900.0)
    ctx = parks(make_context, broker, {FUND: 5}, 900.0)
    ctx.universe = StaticUniverse(set(), {})
    run(ctx)
    got = meta(ctx)
    assert got["status"] == "aborted:empty_universe" and got["parked"]["value_after"] == 5 * PRICE
    assert got["equity_after"] == got["equity_before"] == pytest.approx(900.0 + 5 * PRICE)


@pytest.mark.parametrize("more", [{}, {"kill_switch": True}], ids=["a run", "the kill switch"])
def test_the_units_are_worth_in_the_report_what_they_are_in_the_equity(make_context, more):
    """One closing valuation: a price that comes back late, or moves between two reads, is one price."""
    broker = quoteless({FUND: 5}, 900.0)
    broker.candles[9_001] = []  # no close to fall back on: they count for nothing until the price is there
    broker.quote_fund(None, None)
    broker.back = 1 if more else 2  # the opening's read, and the one after the resize
    ctx = parks(make_context, broker, {FUND: 5}, 900.0, **more)
    run(ctx)
    got = meta(ctx)
    assert got["equity_before"] == 900.0 and got["parked"]["value_after"] == 5 * PRICE
    assert got["equity_after"] == pytest.approx(900.0 + 5 * PRICE)

    class Moves(Bank):
        def ltp(self, keys):
            self.ltps[f"NSE:{FUND}"] = self.ltps[f"NSE:{FUND}"] + 1.0
            return super().ltp(keys)

    moving = Moves(ISINS)
    moving.like(bank(EMPTY, CASH).turn(bull=False)).has({FUND: 5}, 900.0).quote_fund(None, None)
    ctx = parks(make_context, moving, {FUND: 5}, 900.0, **more)
    run(ctx)
    got = meta(ctx)
    assert got["parked"]["value_after"] == pytest.approx(got["equity_after"] - got["cash_after"])
    assert got["equity_after"] > got["equity_before"]


def test_the_funds_candles_are_read_only_where_its_price_is_missing(make_context):
    ctx = parks(make_context, broker := bank(EMPTY, CASH).turn(bull=False))
    run(ctx)
    reads = [what[0] for kind, what in broker.calls if kind == "historical_data"]
    assert ctx.portfolio.units and 9_001 not in reads


def test_the_stop_is_not_asked_of_units(make_context):
    """Point 11: a fund whose price is far below its high of forty days is bought and sold like any other."""
    fell = [PRICE] * 180 + [2 * PRICE] * 10 + [PRICE] * 10
    broker = bank(EMPTY, CASH).turn(bull=False).list_fund(closes=fell)
    ctx = parks(make_context, broker)
    run(ctx)
    [(_, side, units)] = broker.sent()
    assert side == "BUY" and ctx.portfolio.units == {FUND: units}


def test_units_far_below_their_high_are_no_exit_and_are_sold_for_a_purchase(make_context):
    fell = [PRICE] * 180 + [2 * PRICE] * 10 + [PRICE] * 10
    broker = bank({FUND: 87}, 500.0).list_fund(closes=fell)
    ctx = parks(make_context, broker, {FUND: 87}, 500.0)
    run(ctx)
    assert FUND not in {row["symbol"] for row in read_table(ctx.artifacts.path / "exits.csv")}
    assert broker.sent()[0][:2] == (FUND, "SELL") and decisions(ctx)["AAA"] == "BUY"


def test_nothing_of_the_accounts_own_figures_is_written_or_logged(make_context, caplog):
    """The balance and the pledge are read for a verdict, and rule 9 lets no more than that out."""
    broker = bank({FUND: 87}, 612_345.67)
    broker.pledged = {FUND: 31_337}
    ctx = parks(make_context, broker, {FUND: 87}, 500.0)
    with caplog.at_level(logging.DEBUG):
        run(ctx)
    said = [json.dumps(meta(ctx)["parked"]), (ctx.artifacts.path / "parking.csv").read_text()]
    said += [r.getMessage() for r in caplog.records if "PARKING" in r.getMessage()]
    assert "pledged" in "".join(said)
    assert not any("31337" in line or "31,337" in line or "612" in line for line in said)
