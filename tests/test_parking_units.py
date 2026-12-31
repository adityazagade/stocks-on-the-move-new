"""The units of a liquid fund beside the positions: what sees them and what does not (ADR-056, point 4).

Every quantity here is made up, and the fund stands for any of the table's.
"""

from __future__ import annotations

import json
import logging
import math

import pytest

from fakes import LAST_SESSION, FakeBroker, trending_closes
from stocks_on_the_move import confirm_outside as cmd
from stocks_on_the_move import files
from stocks_on_the_move.broker import Holding
from stocks_on_the_move.context import Fill, Portfolio
from stocks_on_the_move.execution import held_prices, live_value, ownership_refusal
from stocks_on_the_move.funds import FUNDS
from stocks_on_the_move.ledger import read_portfolio, write_portfolio
from stocks_on_the_move.ownership import Ownership
from stocks_on_the_move.pipeline import gather_snapshots, run, trim_positions
from stocks_on_the_move.reconcile import compare
from stocks_on_the_move.universe import get_universe
from test_block_buys import EVERYTHING, POSITIONS, agreeing, decisions, live_run, sent
from test_confirm_outside import YESTERDAY, Desk
from test_outside_run import LISTINGS, on_record
from test_reconcile import DRIFTS, LOG, bull_market, entry, held, read_table
from test_trim import actions, step

FUND, PRICE = "LIQUID1", 1_140.0
ISIN = FUNDS[FUND].isin
UNITS = 50


def with_units(broker: FakeBroker, units: int = UNITS, *, positions=None, row: Holding | None = None) -> FakeBroker:
    """The account as ``agreeing`` has it, with units of the fund, listed and quoted."""
    agreeing(broker, POSITIONS if positions is None else positions)
    broker.add_equity(FUND, 9_001, [PRICE - 1.0 + i / 200 for i in range(201)], end=LAST_SESSION, ltp=PRICE)
    broker.account_holdings.append(held(FUND, units, isin=ISIN) if row is None else row)
    return broker


def meta(ctx) -> dict:
    return json.loads((ctx.artifacts.path / "run.json").read_text())


# ── the portfolio ────────────────────────────────────────────────────────
@pytest.mark.parametrize("symbol", sorted(FUNDS))
def test_a_row_with_a_symbol_of_the_table_is_units(symbol):
    pf = Portfolio()
    pf.take({"TCS": 3, symbol: 40})
    assert (pf.positions, pf.units, pf.held) == ({"TCS": 3}, {symbol: 40}, {"TCS": 3, symbol: 40})


def test_a_fill_in_the_fund_moves_the_units_and_marks_nothing_sold():
    pf = Portfolio({"TCS": 3}, 1_000.0, {FUND: 40})
    pf.apply(Fill(FUND, "BUY", "1", "COMPLETE", 5, 5, PRICE), -5_700.0)
    assert (pf.positions, pf.units, pf.cash) == ({"TCS": 3}, {FUND: 45}, -4_700.0)
    pf.apply(Fill(FUND, "SELL", "2", "COMPLETE", 45, 45, PRICE), 51_300.0, exit=True)
    assert (pf.positions, pf.units, pf.cash, pf.sold) == ({"TCS": 3}, {}, 46_600.0, set())


def test_the_units_count_in_the_accounts_value_as_a_holding_does(make_context):
    broker = FakeBroker(ltp={"NSE:TCS": 100.0, f"NSE:{FUND}": PRICE})
    ctx = make_context(broker)
    ctx.portfolio.take({"TCS": 3, FUND: 40})
    assert live_value(ctx) == 300.0 + 40 * PRICE
    broker.ltps.pop(f"NSE:{FUND}")
    assert live_value(ctx) == 300.0  # with no candles either
    assert held_prices(ctx) == {"TCS": 100.0, FUND: None}


def test_a_fund_has_its_last_close_at_any_time_and_a_stock_only_when_asked(make_context):
    broker = FakeBroker()
    for token, symbol in ((1, "TCS"), (9_001, FUND)):
        broker.add_equity(symbol, token, [PRICE] * 30, end=LAST_SESSION)
    broker.ltps.clear()
    ctx = make_context(broker)
    ctx.portfolio.take({"TCS": 3, FUND: 40})
    assert held_prices(ctx) == {"TCS": None, FUND: PRICE} and "TCS" not in ctx.snapshots
    gather_snapshots(ctx, ())
    assert held_prices(ctx) == {"TCS": None, FUND: PRICE} and live_value(ctx) == 40 * PRICE
    assert held_prices(ctx, last_close=True) == {"TCS": PRICE, FUND: PRICE}


def test_no_fund_is_a_stock_of_the_universe_whatever_the_source_supplies(make_context):
    broker = FakeBroker()
    for token, symbol in enumerate(["TCS", "INFY-BE", *FUNDS, "LIQUID1-BE"], start=1):
        broker.add_equity(symbol, token, [100.0] * 5, end=LAST_SESSION)
    ctx = make_context(broker)
    assert [i.tradingsymbol for i in get_universe(ctx, {"TCS", "INFY", *FUNDS})] == ["TCS", "INFY-BE"]


def test_the_portfolio_file_is_replaced_whole_or_not_at_all(tmp_path, monkeypatch):
    path = tmp_path / "next_portfolio.csv"
    write_portfolio(str(path), {"TCS": 3, FUND: 40, "ABB": 1})
    assert path.read_bytes() == f"ABB,1\r\n{FUND},40\r\nTCS,3\r\n".encode()  # as the csv module has always written it

    def full(fd):
        raise OSError("no space left")

    with monkeypatch.context() as m:
        m.setattr(files.os, "fsync", full)
        with pytest.raises(OSError, match="no space left"):
            write_portfolio(str(path), {"TCS": 4})
    assert read_portfolio(str(path)) == {"TCS": 3, FUND: 40, "ABB": 1} and [*tmp_path.iterdir()] == [path]

    link = tmp_path / "link.csv"
    link.symlink_to(path)
    write_portfolio(str(link), {"TCS": 5})
    assert link.is_symlink() and read_portfolio(str(path)) == {"TCS": 5}


# ── whole runs: what sees the units ──────────────────────────────────────
def test_a_run_carries_the_units_and_no_rule_for_stocks_sees_them(make_context, caplog):
    broker = with_units(bull_market(DRIFTS))
    ctx = live_run(make_context, broker, {**POSITIONS, FUND: UNITS}, max_positions=3, trim_above_weight=0.15)

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    # three positions are the most there may be, and with the exit made there is room for one: the units are none
    assert sent(broker) == EVERYTHING
    out = ctx.artifacts.path
    for table in ("universe", "ranking", "exits", "sizing", "trims", "candidates"):
        assert FUND not in {row["symbol"] for row in read_table(out / f"{table}.csv")}, table
    # one file for both, before and after, so that one promotion moves both
    assert read_portfolio(ctx.settings.out_file)[FUND] == UNITS
    assert f"{FUND},{UNITS}" in (out / "portfolio_before.csv").read_text()
    assert f"{FUND},{UNITS}" in (out / "portfolio_after.csv").read_text()
    assert FUND not in meta(ctx)["positions_before"] and FUND not in meta(ctx)["positions_after"]
    assert "agree: 4 holding(s)" in caplog.text


def test_every_figure_of_the_equity_has_the_units_once(make_context):
    plain = live_run(make_context, agreeing(bull_market(DRIFTS)), force_resize=True)
    run(plain)
    broker = with_units(bull_market(DRIFTS))
    ctx = live_run(make_context, broker, {**POSITIONS, FUND: UNITS}, force_resize=True)
    for path in ("trades_ledger_file", "cash_ledger_file"):  # the first run's rows are no part of the second's
        with open(getattr(ctx.settings, path), "w"):
            pass
    run(ctx)
    got, was = meta(ctx), meta(plain)
    assert got["equity_before"] - was["equity_before"] == pytest.approx(UNITS * PRICE)
    # the sizes are taken of an account that much larger
    size, before = (
        {row["symbol"]: int(row["target_qty"]) for row in read_table(c.artifacts.path / "sizing.csv")}
        for c in (ctx, plain)
    )
    larger = got["equity_before"] / was["equity_before"]
    assert all(size[sym] == pytest.approx(before[sym] * larger, abs=2) for sym in before if before[sym])
    assert size != before
    held_after = sum(qty * broker.ltps[f"NSE:{sym}"] for sym, qty in {**ctx.portfolio.positions, FUND: UNITS}.items())
    assert got["equity_after"] == pytest.approx(got["cash_after"] + held_after)


def test_the_units_are_in_what_a_trim_weighs_a_holding_against(make_context):
    prices = {"OVER": 100.0, FUND: 1_000.0}
    alone = step(make_context, prices, {"OVER": 200}, 60_000.0)  # Rs 20,000 of 80,000
    trim_positions(alone)
    assert actions(alone) == {"OVER": "SELL"}
    ctx = step(make_context, prices, {"OVER": 200}, 60_000.0)
    ctx.portfolio.units = {FUND: 60}  # and of 1,40,000
    trim_positions(ctx)
    assert actions(ctx) == {"OVER": "HOLD"}
    assert ctx.portfolio.units == {FUND: 60}


def test_units_that_cannot_be_valued_stop_the_trim_and_are_named(make_context):
    ctx = step(make_context, {"OVER": 100.0}, {"OVER": 800}, 20_000.0)
    ctx.portfolio.units = {FUND: 1}
    trim_positions(ctx)
    assert actions(ctx) == {"OVER": "SKIP:unvalued"}
    assert meta(ctx)["unpriced"] == {FUND: None}


def test_units_without_a_quote_are_valued_at_the_last_close_of_the_funds_own_candles(make_context):
    broker = with_units(bull_market(DRIFTS))
    broker.ltps.pop(f"NSE:{FUND}")
    ctx = live_run(make_context, broker, {**POSITIONS, FUND: UNITS})
    run(ctx)
    assert meta(ctx)["unpriced"] == {FUND: PRICE}
    rest = sum(qty * broker.ltps[f"NSE:{sym}"] for sym, qty in ctx.portfolio.positions.items())
    assert meta(ctx)["equity_after"] == pytest.approx(ctx.portfolio.cash + rest + UNITS * PRICE)


def test_a_fund_with_a_short_history_still_has_a_last_close(make_context):
    broker = FakeBroker().add_equity(FUND, 9_001, [1_139.5, 1_139.7], end=LAST_SESSION)
    ctx = make_context(broker)
    ctx.portfolio.units = {FUND: 3}
    gather_snapshots(ctx, ())
    assert ctx.snapshots[FUND].last == 1_139.7 and not ctx.snapshots[FUND].enough_history
    assert math.isnan(ctx.snapshots[FUND].score)


# ── the comparison ───────────────────────────────────────────────────────
def test_the_units_are_compared_by_the_tables_isin_under_whatever_exchange(make_context):
    rows = [held(FUND, 30, t1=20, isin=ISIN, exchange="BSE")]
    got = compare({FUND: 50}, rows, {})
    [row] = got.rows
    assert (row.verdict, row.broker_qty, row.matched_by, got.with_t1, got.broker_only) == ("match", 50, "isin", 1, 0)
    assert compare({FUND: 51}, rows, {}).rows[0].verdict == "fewer"
    other = compare({FUND: 50}, [held(FUND, 50, isin="INF000000000")], {})  # the symbol alone is not the fund
    assert (other.rows[0].verdict, other.broker_only) == ("absent", 1)


def test_units_that_differ_hold_back_the_buys(make_context):
    broker = with_units(bull_market(DRIFTS), UNITS + 1)
    ctx = live_run(make_context, broker, {**POSITIONS, FUND: UNITS})
    run(ctx)
    assert entry(ctx)["causes"] == ["quantity_differs"]
    assert decisions(ctx, "candidates", "decision")["CCC"] == "SKIP:reconcile"


def test_units_the_portfolio_does_not_have_are_a_holding_the_ledger_lacks(make_context):
    ctx = live_run(make_context, with_units(bull_market(DRIFTS)))
    run(ctx)
    assert (entry(ctx)["broker_only"], entry(ctx)["causes"]) == (1, ["broker_only"])


def test_units_are_never_followed_to_another_symbol(make_context, caplog):
    broker = with_units(bull_market(DRIFTS))
    broker._instruments = [i for i in broker._instruments if i.tradingsymbol != FUND]  # Kite no longer names it
    broker.add_equity(f"{FUND}-BE", 9_002, trending_closes(200), end=LAST_SESSION)
    ctx = live_run(make_context, broker, {**POSITIONS, FUND: UNITS})
    run(ctx)
    assert entry(ctx)["moved"] == [] and ctx.portfolio.units == {FUND: UNITS}


# ── whose the units are ──────────────────────────────────────────────────
def test_a_fund_the_owner_has_is_not_the_strategys_to_buy(make_context):
    theirs = held(FUND, 4_321, isin=ISIN, exchange="BSE")
    for own in (
        Ownership(None, (theirs,), LISTINGS),  # in the account, and nobody said whose
        Ownership(on_record((ISIN, FUND)), (theirs,), LISTINGS),
        Ownership(on_record((ISIN, FUND)), (), LISTINGS),
    ):
        assert own.refusal(FUND, "BUY", {}) == "outside_portfolio"
        assert own.refusal("LIQUIDADD", "BUY", {}) is None  # another fund is another security
    assert Ownership(on_record((ISIN, FUND)), None, LISTINGS).refusal("LIQUIDADD", "BUY", {}) == "ownership_unresolved"


def test_units_of_the_ledger_on_the_owners_record_are_in_conflict(make_context):
    broker = with_units(bull_market(DRIFTS))
    ctx = live_run(make_context, broker, {**POSITIONS, FUND: UNITS})
    ctx.portfolio.take({**POSITIONS, FUND: UNITS})
    ctx.ownership = Ownership(on_record((ISIN, FUND)), tuple(broker.account_holdings), LISTINGS)
    assert ownership_refusal(ctx, FUND, "SELL") == ownership_refusal(ctx, FUND, "BUY") == "ownership_conflict"
    ctx.ownership = Ownership(on_record(("INE999000017", "OWNED")), tuple(broker.account_holdings), LISTINGS)
    assert ownership_refusal(ctx, FUND, "SELL") is None  # its ISIN is the table's: it is known not to be theirs


def test_the_outside_command_knows_the_strategys_units(make_settings):
    ours, theirs = held(FUND, UNITS, isin=ISIN, exchange="BSE"), held("OWNED", 7, isin="INE999000017")
    desk = Desk(make_settings(), [ours, theirs], ledger={FUND: UNITS})
    plan = cmd.propose(cmd.read_inputs(desk.settings, desk.broker, desk.source, desk.clock))
    assert [e.symbol for e in plan.add] == ["OWNED"] and not plan.notes  # the units have an ISIN: nothing is in doubt
    # and a purchase of units that the portfolio file does not have yet is the strategy's all the same
    desk = Desk(make_settings(), [ours, theirs], ledger={})
    desk.traded((FUND, "BUY", YESTERDAY))
    plan = cmd.propose(cmd.read_inputs(desk.settings, desk.broker, desk.source, desk.clock))
    assert [e.symbol for e in plan.add] == ["OWNED"] and [w.entry.symbol for w in plan.withheld] == [FUND]


def test_cash_is_the_only_thing_without_units(make_context):
    """With no units and the setting off a live run asks the broker for nothing it did not ask before."""
    broker = agreeing(bull_market(DRIFTS))
    ctx = live_run(make_context, broker)
    run(ctx)
    kinds = [kind for kind, _ in broker.calls]
    assert (kinds.count("holdings"), kinds.count("funds"), kinds.count("quote")) == (1, 1, 0)
    assert not any(FUND in str(what) for _, what in broker.calls)
    assert ctx.portfolio.units == {} and "parked" not in meta(ctx)
