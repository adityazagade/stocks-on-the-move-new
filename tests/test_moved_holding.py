"""Tests for a holding the instrument list no longer names (ADR-042, point 6).

The run follows it to the one symbol the list has for its base symbol, on
the evidence of the broker's row, and carries it under that symbol from the
comparison on. The lookup has a switch, on since ``block_buys`` became the
default; the tests of it set the switch themselves, and the last few hold
what it does off. ``XYZ`` and its series are made up.
"""

from __future__ import annotations

import itertools
import json
import logging
from pathlib import Path

import pytest

from fakes import LAST_SESSION, FakeBroker, trending_closes
from stocks_on_the_move import pipeline, reconcile
from stocks_on_the_move.broker import BrokerError, Funds, Instrument, Quote
from stocks_on_the_move.ledger import read_portfolio, write_portfolio
from stocks_on_the_move.pipeline import run
from stocks_on_the_move.reconcile import Move, follow
from stocks_on_the_move.universe import Listing, StaticUniverse
from test_reconcile import DRIFTS, LISTED, LOG, A, X, bull_market, entry, held, read_table, todays_ledger

CASH = 100_000.0  # the ledger's cash: the tests' starting cash, with no row in either ledger
MEMBERS = {*DRIFTS, "XYZ"}  # NSE's list has the base symbol, whatever series the share trades in


def share(symbol: str) -> Instrument:
    return Instrument(900, symbol, "NSE", "NSE", "EQ")


@pytest.fixture
def following(monkeypatch):
    """The switch on, whatever the module has it at."""
    monkeypatch.setattr(reconcile, "FOLLOWS_MOVED_HOLDINGS", True)


def market(*listed: str, falling: bool = True) -> FakeBroker:
    """The five names of every comparison test, and ``listed``: the symbols the instrument list has for XYZ."""
    broker = bull_market(DRIFTS)
    for token, symbol in enumerate(listed, start=900):
        closes = trending_closes(260, daily=-0.003 if falling else 0.006)
        broker.add_equity(symbol, token, closes, end=LAST_SESSION)
        last = float(closes[-1])  # a series without market orders is sold at the bid (ADR-034)
        broker.quotes[f"NSE:{symbol}"] = Quote(last_price=last, best_bid=last, best_ask=last)
    return broker


def live(make_context, broker: FakeBroker, positions: dict[str, int], rows=(), **overrides):
    """A live run under ``block_buys`` whose account is ``rows`` and the ledger's cash."""
    broker.set_account(rows, Funds(None, None, None, CASH))
    settings = {"allow_kite_execution": True, "artifacts": True, "cut_off_pct": 0.5, "reconcile": "block_buys"}
    ctx = make_context(broker, **(settings | overrides))
    ctx.universe = StaticUniverse(MEMBERS, LISTED)
    write_portfolio(ctx.settings.portfolio_file, positions)
    return ctx


def sent(broker: FakeBroker) -> list[tuple[str, str, int]]:
    return [(order.symbol, order.side, order.quantity) for order in broker.orders]


def warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "RECONCILE" in r.getMessage()]


# ── the run ──────────────────────────────────────────────────────────────
def test_a_holding_moved_to_another_series_is_followed_and_exited_under_its_new_symbol(make_context, following, caplog):
    broker = market("XYZ-BE")  # the list has XYZ-BE and no XYZ; the share has fallen below its average
    ctx = live(make_context, broker, {"XYZ": 10}, [held("XYZ-BE", 10, isin=X)])

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    assert ("XYZ-BE", "SELL", 10) in sent(broker) and not any(symbol == "XYZ" for symbol, _, _ in sent(broker))
    orders = read_table(ctx.artifacts.path / "orders.csv")
    assert [(row["symbol"], row["side"], row["status"]) for row in orders][0] == ("XYZ-BE", "SELL", "COMPLETE")
    kept = read_portfolio(ctx.settings.out_file)
    assert "XYZ" not in kept and "XYZ-BE" not in kept  # sold out, under the symbol the exchange has for it
    got = entry(ctx)
    assert got["moved"] == [{"from": ["XYZ"], "to": "XYZ-BE", "quantity": 10}] and got["unresolved"] == []
    assert (got["buys_held_back"], got["causes"], got["holdings_differ"]) == (False, [], 0)
    assert warnings(caplog) == [
        "RECONCILE XYZ: the instrument list no longer names it, and the broker has a holding with its ISIN: "
        "the run carries it as XYZ-BE from here on (10 share(s))"
    ]
    assert "the ledger and the broker agree" not in caplog.text  # a move is said, and it is no plain agreement
    (row,) = read_table(ctx.artifacts.path / "reconcile.csv")
    assert (row["symbol"], row["ledger_qty"], row["broker_qty"], row["matched_by"], row["verdict"]) == (
        "XYZ-BE",
        "10",
        "10",
        "isin",
        "match",
    )


def test_a_followed_holding_that_is_kept_is_written_under_its_new_symbol(make_context, following):
    broker = market("XYZ-BE", falling=False)  # the strongest name there is: it is kept
    ctx = live(make_context, broker, {"XYZ": 10}, [held("XYZBE", 10, isin=X, exchange="BSE")])

    run(ctx)

    assert not any(symbol.startswith("XYZ") and side == "SELL" for symbol, side, _ in sent(broker))
    kept = read_portfolio(ctx.settings.out_file)
    assert "XYZ" not in kept and kept["XYZ-BE"] >= 10  # the row was under BSE and another symbol: the ISIN says so
    ranked = {row["symbol"] for row in read_table(ctx.artifacts.path / "ranking.csv")}
    assert "XYZ-BE" in ranked and "XYZ" not in ranked  # its candles were read under the new symbol


def unfollowed():
    """Each way a holding stays as it is: (the instrument list's symbols for XYZ, the broker's rows, the reason)."""
    row = held("XYZ-BE", 10, isin=X)
    return [
        pytest.param(["XYZ-BE"], [], "no_row", id="no row at the broker"),
        pytest.param(["XYZ-BE"], [held("XYZ-BE", 0, isin=X)], "no_row", id="a row without a share"),
        pytest.param(["XYZ-BE"], [held("XYZ-BE", 10)], "no_row", id="a row without the ISIN"),
        pytest.param(["XYZ-BE", "XYZ-BZ"], [row], "several_candidates", id="two candidates"),
        pytest.param(["XYZ-BE", "XYZ-N1"], [row], "several_candidates", id="a share and a bond"),
        pytest.param(["XYZ-N1"], [row], "candidate_series", id="a bond alone"),
        pytest.param(["XYZ-SM"], [row], "candidate_series", id="an SME share alone"),
        pytest.param([], [row], "no_candidate", id="no candidate"),
    ]


@pytest.mark.parametrize("listed, rows, reason", unfollowed())
def test_a_holding_that_cannot_be_followed_is_left_as_it_is_and_holds_back_the_buys(
    make_context, following, caplog, listed, rows, reason
):
    broker = market(*listed)
    ctx = live(make_context, broker, {"XYZ": 10}, rows)

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    got = entry(ctx)
    assert got["moved"] == [] and got["unresolved"] == [{"symbol": "XYZ", "reason": reason}]
    assert got["buys_held_back"] is True and "unresolved" in got["causes"]
    assert all(side == "SELL" for _, side, _ in sent(broker))  # no buy and no top-up went
    assert not any(symbol.startswith("XYZ") for symbol, _, _ in sent(broker))  # and nothing of XYZ under any symbol
    assert read_portfolio(ctx.settings.out_file)["XYZ"] == 10
    assert (
        f"RECONCILE XYZ: the instrument list no longer names it, and it is not followed ({reason}): it is left as it is"
    ) in warnings(caplog)


def test_an_unresolved_holding_holds_back_nothing_under_warn_and_is_still_named(make_context, following):
    broker = market("XYZ-BE", "XYZ-BZ")
    ctx = live(make_context, broker, {"XYZ": 10}, [held("XYZ-BE", 10, isin=X)], reconcile="warn")

    run(ctx)

    got = entry(ctx)
    assert got["unresolved"] == [{"symbol": "XYZ", "reason": "several_candidates"}]
    assert got["buys_held_back"] is False and "unresolved" in got["causes"]
    assert any(side == "BUY" for _, side, _ in sent(broker))


def test_a_bond_and_a_rights_entitlement_are_not_followed_into_the_share(make_context, following):
    broker = market("XYZ")  # the share itself is listed; what is held are XYZ's bond and its entitlement
    ctx = live(make_context, broker, {"XYZ-N1": 5, "XYZ-RE": 7}, [held("XYZ", 12, isin=X)])

    run(ctx)

    got = entry(ctx)
    assert got["moved"] == []
    assert got["unresolved"] == [
        {"symbol": "XYZ-N1", "reason": "holding_series"},
        {"symbol": "XYZ-RE", "reason": "holding_series"},
    ]
    kept = read_portfolio(ctx.settings.out_file)
    assert (kept["XYZ-N1"], kept["XYZ-RE"]) == (5, 7) and "XYZ" not in kept
    assert got["broker_only"] == 1  # the broker's XYZ is no holding of the ledger's


def test_positions_of_one_base_symbol_are_added_when_together_they_are_the_brokers_quantity(
    make_context, following, caplog
):
    broker = market("XYZ-BE", falling=False)
    ctx = live(make_context, broker, {"XYZ": 6, "XYZ-BE": 4}, [held("XYZ-BE", 10, isin=X)])

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    got = entry(ctx)
    assert got["moved"] == [{"from": ["XYZ"], "to": "XYZ-BE", "quantity": 10}] and got["unresolved"] == []
    kept = read_portfolio(ctx.settings.out_file)
    assert "XYZ" not in kept and kept["XYZ-BE"] >= 10
    assert (
        "RECONCILE XYZ: the instrument list no longer names it, and the broker has a holding with its ISIN: "
        "the run carries it as XYZ-BE from here on (10 share(s), with the XYZ-BE the portfolio already had)"
    ) in warnings(caplog)
    assert got["holdings_differ"] == 0 and "quantity_differs" not in got["causes"]


@pytest.mark.parametrize("at_the_broker", [6, 4, 9, 11])
def test_positions_that_do_not_add_up_to_the_brokers_quantity_each_stay_as_they_are(
    make_context, following, at_the_broker
):
    # 6 and 4 in the file against 6 at the broker: the same shares may be in the file twice
    broker = market("XYZ-BE", falling=False)
    ctx = live(make_context, broker, {"XYZ": 6, "XYZ-BE": 4}, [held("XYZ-BE", at_the_broker, isin=X)])

    run(ctx)

    got = entry(ctx)
    assert got["moved"] == [] and got["unresolved"] == [{"symbol": "XYZ", "reason": "not_adding_up"}]
    kept = read_portfolio(ctx.settings.out_file)
    assert (kept["XYZ"], kept["XYZ-BE"]) == (6, 4)
    assert got["buys_held_back"] is True and {"unresolved", "quantity_differs"} <= set(got["causes"])


def test_a_single_holding_is_followed_whatever_the_brokers_quantity_and_the_difference_is_then_reported(
    make_context, following
):
    broker = market("XYZ-BE", falling=False)
    ctx = live(make_context, broker, {"XYZ": 10}, [held("XYZ-BE", 7, isin=X)])

    run(ctx)

    got = entry(ctx)
    assert got["moved"] == [{"from": ["XYZ"], "to": "XYZ-BE", "quantity": 10}]
    assert got["causes"] == ["quantity_differs"] and got["buys_held_back"] is True
    (row,) = read_table(ctx.artifacts.path / "reconcile.csv")
    assert (row["symbol"], row["ledger_qty"], row["broker_qty"], row["verdict"]) == ("XYZ-BE", "10", "7", "fewer")


def test_a_plan_of_a_live_run_follows_as_the_live_run_would_and_writes_no_portfolio(make_context, following):
    broker = market("XYZ-BE")
    ctx = live(make_context, broker, {"XYZ": 10}, [held("XYZ-BE", 10, isin=X)], plan_only=True)

    run(ctx)

    assert entry(ctx)["moved"] == [{"from": ["XYZ"], "to": "XYZ-BE", "quantity": 10}]
    planned = [(row["symbol"], row["side"]) for row in read_table(ctx.artifacts.path / "orders.csv")]
    assert ("XYZ-BE", "SELL") in planned and broker.orders == []
    assert read_portfolio(ctx.settings.portfolio_file) == {"XYZ": 10}  # a plan writes nothing


# ── a run with no row or no list to go by follows nothing ────────────────
def assert_nothing_followed(ctx, broker: FakeBroker) -> None:
    meta = json.loads((ctx.artifacts.path / "run.json").read_text())["reconcile"]
    assert "moved" not in meta and "unresolved" not in meta
    assert not any(symbol == "XYZ-BE" and side == "SELL" for symbol, side, _ in sent(broker))


def test_a_paper_run_follows_nothing(make_context, following):
    broker = market("XYZ-BE")
    ctx = live(make_context, broker, {"XYZ": 10}, [held("XYZ-BE", 10, isin=X)], allow_kite_execution=False)
    run(ctx)
    assert_nothing_followed(ctx, broker)
    assert read_portfolio(ctx.settings.out_file)["XYZ"] == 10


def test_a_run_under_reconcile_off_follows_nothing(make_context, following):
    broker = market("XYZ-BE")
    ctx = live(make_context, broker, {"XYZ": 10}, [held("XYZ-BE", 10, isin=X)], reconcile="off")
    run(ctx)
    assert_nothing_followed(ctx, broker)
    assert read_portfolio(ctx.settings.out_file)["XYZ"] == 10


def test_a_run_whose_holdings_could_not_be_read_follows_nothing(make_context, following):
    broker = market("XYZ-BE")
    ctx = live(make_context, broker, {"XYZ": 10}, [held("XYZ-BE", 10, isin=X)])
    broker.account_error = BrokerError("the read failed")
    run(ctx)
    assert_nothing_followed(ctx, broker)
    assert entry(ctx)["causes"][0] == "read_failed" and read_portfolio(ctx.settings.out_file)["XYZ"] == 10


@pytest.mark.parametrize("mode", ["warn", "block_buys"])
def test_a_run_whose_funds_alone_could_not_be_read_follows_nothing_and_still_compares_the_rows(
    make_context, following, monkeypatch, mode
):
    broker = market("XYZ-BE")
    ctx = live(make_context, broker, {"XYZ": 10}, [held("XYZ-BE", 10, isin=X)], reconcile=mode)

    def no_funds() -> Funds:
        broker.calls.append(("funds", None))
        raise BrokerError("the read failed")

    monkeypatch.setattr(broker, "funds", no_funds)

    run(ctx)

    assert_nothing_followed(ctx, broker)  # "a run whose read failed": either of the two
    got = entry(ctx)
    assert (got["status"], got["failed"], got["causes"][0]) == ("failed", ["funds"], "read_failed")
    (row,) = read_table(ctx.artifacts.path / "reconcile.csv")  # the rows that were read are compared all the same
    assert (row["symbol"], row["ledger_qty"], row["broker_qty"]) == ("XYZ", "10", "10")
    assert read_portfolio(ctx.settings.out_file)["XYZ"] == 10


@pytest.mark.parametrize("step", ["compare", "unsettled_orders", "the table"])
def test_a_comparison_that_fails_leaves_every_position_as_it_was(make_context, following, monkeypatch, caplog, step):
    broker = market("XYZ-BE")
    ctx = live(make_context, broker, {"XYZ": 10}, [held("XYZ-BE", 10, isin=X)], reconcile="warn")
    write_table = ctx.artifacts.write_table

    def broken(*args, **kwargs):
        raise RuntimeError("a bug in the comparison")

    def no_table_of_the_comparison(name, *args, **kwargs):
        return broken() if name == "reconcile" else write_table(name, *args, **kwargs)

    if step == "the table":  # the last thing written before the moves are made
        monkeypatch.setattr(ctx.artifacts, "write_table", no_table_of_the_comparison)
    else:  # before the quantities are compared, or after
        monkeypatch.setattr(reconcile, step, broken)

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    assert_nothing_followed(ctx, broker)  # the move was found, and it waits for a comparison that is made
    got = entry(ctx)
    assert (got["status"], got["failed"]) == ("failed", ["comparison"])
    assert "the run carries it as" not in caplog.text
    assert read_portfolio(ctx.settings.out_file)["XYZ"] == 10 and ctx.portfolio.followed == {}
    assert not (ctx.artifacts.path / "reconcile.csv").exists()  # no table that names a move the run did not make


def test_a_kill_switch_follows_nothing(make_context, following):
    broker = market("XYZ-BE")
    ctx = live(make_context, broker, {"XYZ": 10, "AAA": 3}, [held("XYZ-BE", 10, isin=X)], kill_switch=True)
    run(ctx)
    assert_nothing_followed(ctx, broker)
    assert ("AAA", "SELL", 3) in sent(broker) and ctx.portfolio.positions == {"XYZ": 10}  # as it was without a list


def test_a_list_with_no_isin_for_the_base_symbol_follows_nothing(make_context, following):
    broker = market("XYZ-BE")
    ctx = live(make_context, broker, {"XYZ": 10}, [held("XYZ-BE", 10, isin=X)])
    ctx.universe = StaticUniverse(MEMBERS, {"AAA": Listing(A, "EQ")})  # the list says nothing of XYZ

    run(ctx)

    assert entry(ctx)["unresolved"] == [{"symbol": "XYZ", "reason": "no_isin"}]
    assert read_portfolio(ctx.settings.out_file)["XYZ"] == 10


# ── the day's trades under the symbol left ───────────────────────────────
@pytest.mark.parametrize("booked", ["before the run", "while the run ranks"])
@pytest.mark.parametrize(
    ("sale_under", "bought"),
    [(None, True), ("XYZ", False), ("AAA", True)],
    ids=["no sale today", "a sale under the symbol left", "a sale of another name"],
)
def test_a_sale_booked_today_under_the_symbol_left_holds_back_a_buy_of_the_followed_holding(
    make_context, following, monkeypatch, booked, sale_under, bought
):
    broker = market("XYZ-BE", falling=False)  # the strongest name there is: kept, and topped up by the resize
    ctx = live(make_context, broker, {"XYZ": 10}, [held("XYZ-BE", 10, isin=X)], reconcile="warn")
    Path(ctx.settings.trades_ledger_file).unlink(missing_ok=True)
    real_rank = pipeline.rank_step

    def book() -> None:
        if sale_under is not None:
            todays_ledger(ctx, ("SELL", sale_under, 5))

    def rank_while_another_run_sells(ctx_, universe):
        book()
        return real_rank(ctx_, universe)

    if booked == "before the run":
        book()
    else:  # the day's record is taken when a step first asks, and that is after the move
        monkeypatch.setattr(pipeline, "rank_step", rank_while_another_run_sells)

    run(ctx)

    assert ctx.portfolio.followed == {"XYZ-BE": ("XYZ",)}
    assert (("XYZ-BE", "BUY") in {(symbol, side) for symbol, side, _ in sent(broker)}) is bought
    sizing = {row["symbol"]: row for row in read_table(ctx.artifacts.path / "sizing.csv")}
    assert int(sizing["XYZ-BE"]["delta"]) > 0  # the resize would add to it
    assert sizing["XYZ-BE"]["action"] == ("BUY" if bought else "SKIP:sold_today")
    if sale_under is not None:  # the ledger's row stays as it was booked
        rows = read_table(ctx.settings.trades_ledger_file)
        assert ("SELL", sale_under, "5") in {(row["side"], row["symbol"], row["qty"]) for row in rows}


# ── the switch ───────────────────────────────────────────────────────────
def test_the_lookup_is_on():
    assert reconcile.FOLLOWS_MOVED_HOLDINGS is True


def test_with_the_switch_off_a_moved_holding_is_left_as_every_run_left_it(make_context, caplog, monkeypatch):
    monkeypatch.setattr(reconcile, "FOLLOWS_MOVED_HOLDINGS", False)
    broker = market("XYZ-BE")
    ctx = live(make_context, broker, {"XYZ": 10}, [held("XYZ-BE", 10, isin=X)])

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    assert_nothing_followed(ctx, broker)
    assert read_portfolio(ctx.settings.out_file)["XYZ"] == 10
    assert not any("no longer names" in line for line in warnings(caplog))
    # the comparison still finds the row by its ISIN, so the quantity agrees and nothing is held back on it
    assert entry(ctx)["causes"] == []


# ── the pure part ────────────────────────────────────────────────────────
LISTINGS = {"XYZ": Listing(X, "EQ"), "AAA": Listing(A, "EQ")}


def test_follow_names_nothing_when_every_holding_is_in_the_list():
    assert follow({"AAA": 3, "XYZ-BE": 4}, [share("AAA"), share("XYZ-BE")], LISTINGS, []) == ([], {})
    assert follow({"aaa": 3, "Xyz-be": 4}, [share("Aaa"), share("xyz-BE")], LISTINGS, []) == ([], {})


def test_follow_goes_either_way_between_the_three_series():
    row = [held("XYZ", 9, isin=X)]
    assert follow({"XYZ-BE": 9}, [share("XYZ")], LISTINGS, row) == ([Move("XYZ", ("XYZ-BE",), 9)], {})
    assert follow({"XYZ-BZ": 9}, [share("XYZ-BE")], LISTINGS, row) == ([Move("XYZ-BE", ("XYZ-BZ",), 9)], {})
    assert follow({"xyz": 9}, [share("xyz-be")], LISTINGS, row) == ([Move("XYZ-BE", ("XYZ",), 9)], {})


def test_follow_adds_the_brokers_rows_of_one_isin_and_takes_the_t1_quantity_with_the_settled():
    rows = [held("XYZ-BE", 4, isin=X, t1=1), held("XYZBE", 5, isin=X, exchange="BSE")]
    positions = {"XYZ": 6, "XYZ-BE": 4}
    assert follow(positions, [share("XYZ-BE")], LISTINGS, rows) == ([Move("XYZ-BE", ("XYZ", "XYZ-BE"), 10)], {})
    assert follow(positions, [share("XYZ-BE")], LISTINGS, rows[:1]) == ([], {"XYZ": "not_adding_up"})


def test_follow_takes_two_holdings_the_list_lost_together_or_not_at_all():
    row = [held("XYZ-BE", 10, isin=X)]
    positions = {"XYZ": 6, "XYZ-BZ": 4}
    assert follow(positions, [share("XYZ-BE")], LISTINGS, row) == ([Move("XYZ-BE", ("XYZ", "XYZ-BZ"), 10)], {})
    short = [held("XYZ-BE", 9, isin=X)]
    assert follow(positions, [share("XYZ-BE")], LISTINGS, short) == (
        [],
        {"XYZ": "not_adding_up", "XYZ-BZ": "not_adding_up"},
    )


def test_follow_counts_every_nse_instrument_that_shares_the_base_symbol_and_takes_only_a_share():
    row = [held("XYZ-BE", 10, isin=X)]
    an_index = Instrument(901, "XYZ", "NSE", "INDICES", "EQ")
    a_future = Instrument(902, "XYZ-BE", "NSE", "NSE", "FUT")
    elsewhere = Instrument(903, "XYZ", "BSE", "BSE", "EQ")  # the caller passes NSE's instruments; this one is taken
    assert follow({"XYZ-BE": 10}, [an_index], LISTINGS, row) == ([], {"XYZ-BE": "candidate_series"})
    assert follow({"XYZ": 10}, [a_future], LISTINGS, row) == ([], {"XYZ": "candidate_series"})
    assert follow({"XYZ": 10}, [share("XYZ-BE"), share("XYZ-GS")], LISTINGS, row) == (
        [],
        {"XYZ": "several_candidates"},
    )
    assert follow({"XYZ-BE": 10}, [elsewhere], LISTINGS, row) == ([], {"XYZ-BE": "candidate_series"})


def test_follow_leaves_a_holding_in_another_series_and_follows_the_share_beside_it():
    row = [held("XYZ-BE", 10, isin=X)]
    moves, unresolved = follow({"XYZ": 10, "XYZ-N1": 3}, [share("XYZ-BE")], LISTINGS, row)
    assert moves == [Move("XYZ-BE", ("XYZ",), 10)] and unresolved == {"XYZ-N1": "holding_series"}


def test_follow_does_not_depend_on_the_order_of_anything():
    positions = {"XYZ": 6, "XYZ-BE": 4, "AAA": 3, "GONE": 2, "OLD-N1": 1}
    instruments = [share("XYZ-BE"), share("AAA"), share("BBB")]
    rows = [held("XYZ-BE", 4, isin=X), held("XYZBE", 6, isin=X, exchange="BSE"), held("AAA", 3, isin=A)]
    expected = follow(positions, instruments, LISTINGS, rows)
    assert expected == (
        [Move("XYZ-BE", ("XYZ", "XYZ-BE"), 10)],
        {"GONE": "no_candidate", "OLD-N1": "holding_series"},
    )
    for p, i, r in itertools.product(
        itertools.permutations(positions.items()), itertools.permutations(instruments), itertools.permutations(rows)
    ):
        assert follow(dict(p), list(i), LISTINGS, list(r)) == expected
