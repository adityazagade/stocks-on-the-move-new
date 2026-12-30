"""Tests for the comparison of the ledger with the broker (ADR-042): what it reports.

What it holds back under ``RECONCILE=block_buys``, and the row every live
order leaves, are in ``test_block_buys.py``. The account is
``FakeBroker``'s, never Kite's. Every name, ISIN and quantity here is made
up.
"""

from __future__ import annotations

import csv
import itertools
import json
import logging
from pathlib import Path

import pytest
from kiteconnect.exceptions import TokenException

from fakes import EVEN_WEEK_WEDNESDAY, LAST_SESSION, FakeBroker, make_candles, trending_closes
from stocks_on_the_move import backtest as bt
from stocks_on_the_move import pipeline, reconcile
from stocks_on_the_move.broker import BrokerError, Funds, Holding, Instrument
from stocks_on_the_move.ledger import TRADE_COLUMNS, write_portfolio
from stocks_on_the_move.pipeline import run
from stocks_on_the_move.reconcile import RECONCILE_COLUMNS, Row, compare, compares, isin_of
from stocks_on_the_move.universe import Listing, StaticUniverse

LOG = "stocks_on_the_move"
NIFTY = Instrument(256265, "NIFTY 50", "NSE", "INDICES", "EQ")
DRIFTS = {"AAA": 0.004, "BBB": 0.003, "CCC": 0.002, "DDD": 0.001, "EEE": 0.0005}

A, B, C, X = "INE000000011", "INE000000029", "INE000000037", "INE000000045"
LISTED = {"AAA": Listing(A, "EQ"), "BBB": Listing(B, "EQ"), "CCC": Listing(C, "BE"), "XYZ": Listing(X, "EQ")}


def held(symbol: str, qty: int, *, isin: str = "", exchange: str = "NSE", t1: int = 0) -> Holding:
    return Holding(symbol, exchange, isin, qty, t1)


def verdicts(result: reconcile.Comparison) -> dict[str, str]:
    return {row.symbol: row.verdict for row in result.rows}


# ── which run compares ───────────────────────────────────────────────────
@pytest.mark.parametrize(
    "overrides, expected",
    [
        ({"allow_kite_execution": True}, True),  # a live run
        ({"allow_kite_execution": True, "plan_only": True}, True),  # and a plan of one
        ({"allow_kite_execution": True, "kill_switch": True}, True),
        ({"allow_kite_execution": False}, False),  # a paper run: its ledger records trades that were never sent
        ({"allow_kite_execution": False, "plan_only": True}, False),  # a plan of a paper run
        ({"allow_kite_execution": True, "reconcile": "off"}, False),
    ],
)
def test_a_live_run_and_a_plan_of_one_compare_and_no_other(make_settings, overrides, expected):
    assert compares(make_settings(**overrides)) is expected


def test_the_setting_is_block_buys_unless_told_and_a_replay_has_it_off(make_settings, tmp_path):
    live = make_settings(allow_kite_execution=True)
    assert live.reconcile == "block_buys"
    replay = bt._sim_settings(live, tmp_path / "state", 100_000.0)
    assert replay.reconcile == "off" and not compares(replay)


# ── the ISIN a holding takes from the list ───────────────────────────────
def test_only_a_holding_in_eq_be_or_bz_takes_its_base_symbols_isin():
    assert isin_of("XYZ", LISTED) == X
    assert isin_of("XYZ-BE", LISTED) == X and isin_of("XYZ-BZ", LISTED) == X
    # base_symbol makes XYZ of each of these too, and a bond or an entitlement is not the share
    assert [isin_of(symbol, LISTED) for symbol in ("XYZ-N1", "XYZ-RE", "XYZ-SM", "XYZ-GS")] == ["", "", "", ""]
    assert isin_of("NOTLISTED", LISTED) == ""
    assert isin_of("AAA", {}) == ""


# ── the comparison ───────────────────────────────────────────────────────
def test_a_holding_the_broker_has_in_the_ledgers_quantity_is_a_match():
    result = compare({"AAA": 10}, [held("AAA", 10, isin=A)], LISTED)
    assert result.rows == (Row("AAA", 10, 10, "NSE", "isin", "match"),)
    assert (result.with_t1, result.broker_only) == (0, 0)
    assert len(result.compared) == 1 and result.differing == [] and result.traded_today == []


def test_fewer_more_and_absent_say_what_the_broker_has_against_the_ledger():
    result = compare({"AAA": 10, "BBB": 10, "CCC": 10}, [held("AAA", 7, isin=A), held("BBB", 12, isin=B)], LISTED)
    assert result.rows == (
        Row("AAA", 10, 7, "NSE", "isin", "fewer"),
        Row("BBB", 10, 12, "NSE", "isin", "more"),
        Row("CCC", 10, None, "", "", "absent"),
    )
    assert [row.symbol for row in result.differing] == ["AAA", "BBB", "CCC"]
    assert result.rows[2].as_row() == {
        "symbol": "CCC",
        "ledger_qty": 10,
        "broker_qty": "",  # no row: blank, not nought
        "exchange": "",
        "matched_by": "",
        "verdict": "absent",
    }
    assert list(result.rows[0].as_row()) == RECONCILE_COLUMNS


def test_the_quantity_is_the_settled_plus_the_t1_quantity_and_the_count_says_which_holdings_had_t1_shares():
    result = compare({"AAA": 10, "BBB": 5}, [held("AAA", 6, isin=A, t1=4), held("BBB", 5, isin=B)], LISTED)
    assert verdicts(result) == {"AAA": "match", "BBB": "match"}
    assert result.rows[0].broker_qty == 10
    assert result.with_t1 == 1


def test_a_row_under_bse_is_found_by_its_isin_whatever_its_trading_symbol():
    result = compare({"AAA": 10}, [held("AAAIND", 10, isin=A, exchange="BSE")], LISTED)
    assert result.rows == (Row("AAA", 10, 10, "BSE", "isin", "match"),)
    assert result.broker_only == 0


def test_rows_under_both_exchanges_with_one_isin_are_added_each_once():
    rows = [held("AAA", 6, isin=A), held("AAAIND", 4, isin=A, exchange="BSE")]
    result = compare({"AAA": 10}, rows, LISTED)
    assert result.rows == (Row("AAA", 10, 10, "BSE|NSE", "isin", "match"),)
    assert result.broker_only == 0


def test_a_holding_without_an_isin_is_matched_by_its_trading_symbol_among_the_rows_under_nse():
    result = compare({"NOLIST": 10}, [held("NOLIST", 10, isin="INE000000099")], LISTED)
    assert result.rows == (Row("NOLIST", 10, 10, "NSE", "symbol", "match"),)

    bse_only = compare({"NOLIST": 10}, [held("NOLIST", 10, isin="INE000000099", exchange="BSE")], LISTED)
    assert bse_only.rows == (Row("NOLIST", 10, None, "", "", "absent"),)  # the name alone says nothing under BSE
    assert bse_only.broker_only == 1


def test_a_holding_in_another_series_is_given_no_isin_and_never_takes_the_shares_row():
    share, bond = held("XYZ", 5, isin=X), held("XYZ-N1", 3, isin="INE000000052")
    result = compare({"XYZ-N1": 3}, [share, bond], LISTED)
    assert result.rows == (Row("XYZ-N1", 3, 3, "NSE", "symbol", "match"),)
    assert result.broker_only == 1  # the share is the broker's alone

    without_the_bond = compare({"XYZ-N1": 3}, [share], LISTED)
    assert without_the_bond.rows == (Row("XYZ-N1", 3, None, "", "", "absent"),)
    assert without_the_bond.broker_only == 1


def test_a_holding_with_an_isin_is_never_matched_by_its_symbol():
    result = compare({"AAA": 10}, [held("AAA", 10, isin="")], LISTED)  # the broker's row says no ISIN
    assert result.rows == (Row("AAA", 10, None, "", "", "absent"),)
    assert result.broker_only == 1


def test_two_holdings_with_one_isin_are_counted_together():
    moved = [held("XYZ-BE", 10, isin=X)]
    result = compare({"XYZ": 6, "XYZ-BE": 4}, moved, LISTED)
    assert result.rows == (
        Row("XYZ", 6, 10, "NSE", "isin", "match"),  # each its own quantity; the broker's is of both
        Row("XYZ-BE", 4, 10, "NSE", "isin", "match"),
    )
    assert result.broker_only == 0

    twice = compare({"XYZ": 10, "XYZ-BE": 10}, moved, LISTED)  # the same shares in the file twice
    assert verdicts(twice) == {"XYZ": "fewer", "XYZ-BE": "fewer"}
    assert [row.counted for row in twice.rows] == [20, 20] and [row.counted for row in result.rows] == [10, 10]
    assert compare({"XYZ": 6, "XYZ-BE": 4}, [held("XYZ-BE", 6, isin=X, t1=4)], LISTED).with_t1 == 2


def test_a_name_traded_today_cannot_be_checked_and_is_counted_on_its_own():
    rows = [held("AAA", 4, isin=A), held("BBB", 10, isin=B)]
    result = compare({"AAA": 10, "BBB": 10}, rows, LISTED, booked={"AAA": {"BUY"}})
    assert result.rows == (
        Row("AAA", 10, 4, "NSE", "isin", "traded_today"),  # its figures are written all the same
        Row("BBB", 10, 10, "NSE", "isin", "match"),
    )
    assert [row.symbol for row in result.traded_today] == ["AAA"]
    assert [row.symbol for row in result.compared] == ["BBB"] and result.differing == []

    no_row_yet = compare({"AAA": 10}, [], LISTED, booked={"aaa": ["buy"]})  # bought today: not in the holdings yet
    assert no_row_yet.rows == (Row("AAA", 10, None, "", "", "traded_today"),)
    assert compare({"AAA": 10}, [held("AAA", 6, isin=A, t1=4)], LISTED, booked={"AAA": {"SELL"}}).with_t1 == 0


def test_the_brokers_row_for_a_name_sold_out_today_is_not_counted_among_those_the_ledger_lacks():
    rows = [held("AAA", 10, isin=A), held("GONE", 25, isin="INE000000060"), held("BBB", 8, isin=B)]
    result = compare(
        {"AAA": 10}, rows, LISTED, booked={"GONE": {"SELL"}, "BBB": {"BUY", "SELL"}}
    )  # one not in the list
    assert result.rows == (Row("AAA", 10, 10, "NSE", "isin", "match"),)
    assert result.broker_only == 0

    assert compare({"AAA": 10}, rows, LISTED).broker_only == 2  # on another day both are the broker's alone


def test_a_purchase_booked_today_sets_no_row_aside_only_a_sale_does():
    """Shares at the broker for a name bought today and missing from the portfolio file are the broker's alone."""
    rows = [held("AAA", 10, isin=A), held("BBB", 8, isin=B), held("NOLIST", 5)]
    bought = compare({"AAA": 10}, rows, LISTED, booked={"BBB": {"BUY"}, "NOLIST": ["buy"]})
    assert bought.rows == (Row("AAA", 10, 10, "NSE", "isin", "match"),)
    assert bought.broker_only == 2

    sold = compare({"AAA": 10}, rows, LISTED, booked={"BBB": {"BUY", "SELL"}, "NOLIST": ["sell"]})
    assert sold.broker_only == 0  # a sale is booked for each: sold out today


def test_a_holding_whose_other_series_traded_today_cannot_be_checked_either():
    result = compare({"XYZ-BE": 4}, [held("XYZ-BE", 10, isin=X)], LISTED, booked={"XYZ": {"SELL"}})  # same ISIN
    assert result.rows == (Row("XYZ-BE", 4, 10, "NSE", "isin", "traded_today"),)


def test_a_row_without_a_share_is_no_holding():
    rows = [held("AAA", 0, isin=A), held("EMPTY", 0, isin="INE000000078"), held("OTHER", 3, isin="INE000000086")]
    result = compare({"AAA": 10}, rows, LISTED)
    assert result.rows == (Row("AAA", 10, 0, "NSE", "isin", "fewer"),)  # a row, with nothing in it
    assert result.broker_only == 1


def test_an_empty_ledger_and_an_empty_account_agree():
    assert compare({}, [], LISTED) == reconcile.Comparison((), 0, 0)
    assert compare({}, [held("OTHER", 3, isin="INE000000086")], LISTED).broker_only == 1


def test_no_list_matches_every_holding_by_its_trading_symbol():
    rows = [held("AAA", 10, isin=A), held("BBB", 9, isin=B), held("CCCIND", 5, isin=C, exchange="BSE")]
    result = compare({"AAA": 10, "BBB": 10, "CCC": 5}, rows, {})
    assert result.rows == (
        Row("AAA", 10, 10, "NSE", "symbol", "match"),
        Row("BBB", 10, 9, "NSE", "symbol", "fewer"),
        Row("CCC", 5, None, "", "", "absent"),
    )
    assert result.broker_only == 1


SCRAMBLED_POSITIONS = {"AAA": 10, "BBB": 10, "CCC": 5, "XYZ": 6, "XYZ-BE": 4, "XYZ-N1": 3, "NOLIST": 2}
SCRAMBLED_ROWS = [
    held("AAA", 6, isin=A),
    held("AAAIND", 4, isin=A, exchange="BSE"),
    held("BBB", 7, isin=B, t1=1),
    held("XYZ-BE", 10, isin=X),
    held("XYZ-N1", 3, isin="INE000000052"),
    held("NOLIST", 2),
    held("NOLIST", 2, exchange="BSE"),
    held("OTHER", 3, isin="INE000000086"),
    held("GONE", 25, isin="INE000000060"),
]


@pytest.mark.parametrize("seed", range(12))
def test_the_result_does_not_depend_on_the_order_of_the_rows_or_of_the_positions(seed):
    expected = compare(SCRAMBLED_POSITIONS, SCRAMBLED_ROWS, LISTED, booked={"GONE": ["SELL"], "CCC": ["BUY"]})
    assert verdicts(expected) == {
        "AAA": "match",
        "BBB": "fewer",
        "CCC": "traded_today",
        "NOLIST": "match",
        "XYZ": "match",
        "XYZ-BE": "match",
        "XYZ-N1": "match",
    }
    assert (expected.with_t1, expected.broker_only) == (1, 2)  # NOLIST under BSE and OTHER; GONE is set aside

    rows = list(itertools.islice(itertools.permutations(SCRAMBLED_ROWS), seed * 30_011, seed * 30_011 + 1))[0]
    positions = dict(sorted(SCRAMBLED_POSITIONS.items(), key=lambda item: hash((seed, item[0]))))
    listed = dict(reversed(list(LISTED.items()))) if seed % 2 else LISTED
    assert compare(positions, rows, listed, booked={"CCC": ["BUY"], "GONE": ["SELL"]}) == expected


# ── the run ──────────────────────────────────────────────────────────────
def bull_market(drifts: dict[str, float]) -> FakeBroker:
    broker = FakeBroker()
    broker._instruments.append(NIFTY)
    broker.candles[NIFTY.token] = make_candles(trending_closes(260, start=20_000.0, daily=0.001), end=LAST_SESSION)
    for token, (sym, drift) in enumerate(drifts.items(), start=1):
        broker.add_equity(sym, token, trending_closes(260, daily=drift), end=LAST_SESSION)
    return broker


def read_table(path) -> list[dict]:
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def entry(ctx) -> dict:
    return json.loads((ctx.artifacts.path / "run.json").read_text())["reconcile"]


def reads(broker: FakeBroker) -> list[str]:
    return [name for name, _ in broker.calls if name in ("holdings", "funds")]


def plan_of_a_live_run(make_context, broker: FakeBroker, positions: dict[str, int], **overrides):
    """A plan of a live run: it compares as the live run would, sends nothing and writes no state.

    Under ``warn`` unless a test says otherwise: these tests are about what
    the comparison reports, and ``test_block_buys.py`` has what it holds back.
    """
    settings = {"reconcile": "warn"} | overrides
    ctx = make_context(broker, allow_kite_execution=True, plan_only=True, cut_off_pct=0.5, artifacts=True, **settings)
    ctx.universe = StaticUniverse(DRIFTS, LISTED)
    write_portfolio(ctx.settings.portfolio_file, positions)
    return ctx


def test_a_plan_of_a_live_run_reads_the_account_once_and_reports_that_it_agrees(make_context, caplog):
    broker = bull_market(DRIFTS)
    cash = 100_000.0  # the ledger's cash: the tests' starting cash, with no row in either ledger
    broker.set_account(
        [held("AAA", 10, isin=A), held("BBBIND", 4, isin=B, exchange="BSE", t1=1)],
        Funds(net=cash + 40.0, cash=cash - 5_000.0, opening_balance=cash - 5_000.0, live_balance=cash + 40.0),
    )
    ctx = plan_of_a_live_run(make_context, broker, {"AAA": 10, "BBB": 5})

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    assert reads(broker) == ["holdings", "funds"]  # once each
    first_candles = next(i for i, (name, _) in enumerate(broker.calls) if name == "historical_data")
    assert broker.calls.index(("funds", None)) < first_candles  # read at step 3, before anything is decided
    assert read_table(ctx.artifacts.path / "reconcile.csv") == [
        {"symbol": "AAA", "ledger_qty": "10", "broker_qty": "10", "exchange": "NSE", "matched_by": "isin"}
        | {"verdict": "match"},
        {"symbol": "BBB", "ledger_qty": "5", "broker_qty": "5", "exchange": "BSE", "matched_by": "isin"}
        | {"verdict": "match"},
    ]
    assert entry(ctx) == {
        "mode": "warn",
        "status": "compared",
        "failed": [],
        "ledger_cash": cash,
        "broker_cash": cash + 40.0,
        "cash_difference": 40.0,
        "cash_tolerance": 100.0,
        "funds": {"net": cash + 40.0, "cash": cash - 5_000.0, "opening_balance": cash - 5_000.0}
        | {"live_balance": cash + 40.0},
        "funds_less_ledger": {"net": 40.0, "cash": -5_000.0, "opening_balance": -5_000.0, "live_balance": 40.0},
        "holdings_compared": 2,
        "holdings_with_t1": 1,
        "holdings_differ": 0,
        "holdings_traded_today": 0,
        "broker_only": 0,
        "holdings_claimed": 0,
        "outside": 0,  # there is no record of outside holdings, and nothing is taken for the owner's (ADR-053)
        "outside_gone": 0,
        "moved": [],  # the lookup was made, and every holding is in the instrument list
        "unresolved": [],
        "traded_today": 0,
        "orders_unsettled": 0,
        "buys_held_back": False,
        "causes": [],
    }
    assert "RECONCILE: the ledger and the broker agree: 2 holding(s), cash within Rs 100" in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING and "RECONCILE" in r.getMessage()]
    assert json.loads((ctx.artifacts.path / "run.json").read_text())["status"] == "completed"


def test_each_difference_is_a_warning_and_the_run_goes_on_as_it_would_have(make_context, caplog):
    def plan(account: bool):
        broker = bull_market(DRIFTS)
        if account:
            broker.set_account(
                [held("AAA", 7, isin=A), held("BBB", 12, isin=B), held("OTHER", 3, isin="INE000000086")],
                Funds(net=None, cash=None, opening_balance=None, live_balance=100_000.0 - 250.5),
            )
        ctx = plan_of_a_live_run(make_context, broker, {"AAA": 10, "BBB": 10, "CCC": 10})
        if not account:
            ctx.settings = ctx.settings.model_copy(update={"reconcile": "off"})
        run(ctx)
        return ctx

    with caplog.at_level(logging.INFO, logger=LOG):
        ctx = plan(account=True)

    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "RECONCILE" in r.message]
    assert warnings == [
        "RECONCILE cash: the ledger has 100000.00, the broker 99749.50 (live_balance): the broker has 250.50 less",
        "RECONCILE AAA: the ledger has 10, the broker 7 under NSE (matched by isin)",
        "RECONCILE BBB: the ledger has 10, the broker 12 under NSE (matched by isin)",
        "RECONCILE CCC: the ledger has 10, the broker has no such holding",
        "RECONCILE: the broker has 1 holding(s) the ledger does not have",
    ]
    assert "the ledger and the broker agree" not in caplog.text
    got = entry(ctx)
    assert (got["holdings_compared"], got["holdings_differ"], got["broker_only"]) == (3, 3, 1)
    # what would hold back the buys under block_buys is named, and under warn nothing is held back
    assert got["cash_difference"] == -250.5 and got["buys_held_back"] is False
    assert got["causes"] == ["cash_shortfall", "quantity_differs", "broker_only"]
    assert got["funds_less_ledger"] == {"net": None, "cash": None, "opening_balance": None, "live_balance": -250.5}

    # reporting only: the run decided what it decides with the comparison switched off
    without = plan(account=False)
    for table in ("orders.csv", "trades.csv", "exits.csv", "sizing.csv", "candidates.csv", "portfolio_after.csv"):
        assert (ctx.artifacts.path / table).read_text() == (without.artifacts.path / table).read_text(), table
    assert [o["side"] for o in read_table(ctx.artifacts.path / "orders.csv")].count("BUY") >= 1  # buys still go


def test_holdings_counted_together_say_so_in_their_warning(make_context, caplog):
    broker = bull_market(DRIFTS).set_account([held("XYZ-BE", 10, isin=X)], Funds(None, None, None, 100_000.0))
    ctx = plan_of_a_live_run(make_context, broker, {"XYZ": 10, "XYZ-BE": 10})  # the same shares in the file twice

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "RECONCILE" in r.message]
    assert warnings == [
        # the instrument list of this test has neither symbol, so each is looked for first, and left as it is
        "RECONCILE XYZ: the instrument list no longer names it, and it is not followed (no_candidate): "
        "it is left as it is",
        "RECONCILE XYZ-BE: the instrument list no longer names it, and it is not followed (no_candidate): "
        "it is left as it is",
        "RECONCILE XYZ: the ledger has 10 (20 with the others of its ISIN), the broker 10 under NSE (matched by isin)",
        "RECONCILE XYZ-BE: the ledger has 10 (20 with the others of its ISIN), the broker 10 under NSE "
        "(matched by isin)",
    ]
    assert list(read_table(ctx.artifacts.path / "reconcile.csv")[0]) == RECONCILE_COLUMNS  # six columns, as decided


def test_a_cash_figure_kite_did_not_give_is_not_compared_with_nought(make_context, caplog):
    broker = bull_market(DRIFTS).set_account([], Funds(net=1.0, cash=2.0, opening_balance=3.0, live_balance=None))
    ctx = plan_of_a_live_run(make_context, broker, {})

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    got = entry(ctx)
    assert got["status"] == "compared" and got["broker_cash"] is None and got["cash_difference"] is None
    assert got["funds_less_ledger"]["live_balance"] is None and got["funds_less_ledger"]["net"] == -99_999.0
    assert "RECONCILE cash: Kite gave no live_balance; the ledger's 100000.00 is not compared" in caplog.text
    assert "the ledger and the broker agree" not in caplog.text


@pytest.mark.parametrize(
    "overrides, reason",
    [
        ({}, "paper"),
        ({"plan_only": True}, "paper"),  # a plan made with ALLOW_KITE_EXECUTION=0 plans a paper run
        ({"allow_kite_execution": True, "plan_only": True, "reconcile": "off"}, "off"),
    ],
)
def test_a_run_that_does_not_compare_makes_neither_read_and_says_why(make_context, caplog, overrides, reason):
    broker = bull_market(DRIFTS).set_account([held("OTHER", 3, isin="INE000000086")])
    ctx = make_context(broker, cut_off_pct=0.5, artifacts=True, **overrides)
    ctx.universe = StaticUniverse(DRIFTS, LISTED)
    write_portfolio(ctx.settings.portfolio_file, {"AAA": 10})

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    assert reads(broker) == []
    assert entry(ctx) == {"mode": ctx.settings.reconcile, "status": "not_compared", "reason": reason}
    assert f"RECONCILE: the ledger is not compared with the broker ({reason})" in caplog.text
    assert not (ctx.artifacts.path / "reconcile.csv").exists()


def test_a_replay_never_asks_its_broker_for_the_account(make_context, monkeypatch):
    asked: list[str] = []
    monkeypatch.setattr(bt.ReplayBroker, "holdings", lambda self: asked.append("holdings"))
    monkeypatch.setattr(bt.ReplayBroker, "funds", lambda self: asked.append("funds"))
    live = make_context(allow_kite_execution=True).settings  # the owner's settings: a replay is made from them
    broker = bull_market(DRIFTS)
    ctx = make_context(broker, cut_off_pct=0.5)
    ctx.settings = bt._sim_settings(live, Path(live.runs_dir) / "replay", 100_000.0)
    ctx.universe = StaticUniverse(DRIFTS)

    run(ctx)

    assert reads(broker) == [] and asked == []


def test_a_read_that_fails_is_an_error_and_never_stops_the_run(make_context, caplog):
    broker = bull_market(DRIFTS)
    broker.account_error = BrokerError("Kite's holdings could not be read: a row is not in the form expected")
    ctx = plan_of_a_live_run(make_context, broker, {"AAA": 10})

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert errors == [
        "RECONCILE: the account's holdings could not be read (BrokerError): not compared",
        "RECONCILE: the account's funds could not be read (BrokerError): not compared",
    ]
    got = entry(ctx)
    assert got["status"] == "failed" and got["failed"] == ["holdings", "funds"]
    assert got["holdings_compared"] is None and got["broker_only"] is None  # not nought: nothing was compared
    assert got["broker_cash"] is None and got["cash_difference"] is None and got["funds"] is None
    assert not (ctx.artifacts.path / "reconcile.csv").exists()
    assert "the ledger and the broker agree" not in caplog.text
    assert json.loads((ctx.artifacts.path / "run.json").read_text())["status"] == "completed"
    assert {"AAA", "BBB"} <= set(ctx.portfolio.positions)  # the plan went on to its buys


def test_one_read_failing_leaves_the_other_compared(make_context, caplog):
    class NoFunds(FakeBroker):
        def funds(self) -> Funds:
            self.calls.append(("funds", None))
            raise TokenException("SECRET-MARKER in Kite's own words")

    broker = NoFunds()
    broker._instruments.append(NIFTY)
    broker.candles[NIFTY.token] = make_candles(trending_closes(260, start=20_000.0, daily=0.001), end=LAST_SESSION)
    for token, (sym, drift) in enumerate(DRIFTS.items(), start=1):
        broker.add_equity(sym, token, trending_closes(260, daily=drift), end=LAST_SESSION)
    broker.set_account([held("AAA", 10, isin=A)])
    ctx = plan_of_a_live_run(make_context, broker, {"AAA": 10})

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    got = entry(ctx)
    assert got["status"] == "failed" and got["failed"] == ["funds"]
    assert (got["holdings_compared"], got["holdings_differ"]) == (1, 0) and got["funds"] is None
    assert [row["verdict"] for row in read_table(ctx.artifacts.path / "reconcile.csv")] == ["match"]
    assert "could not be read (TokenException)" in caplog.text and "SECRET-MARKER" not in caplog.text
    assert "the ledger and the broker agree" not in caplog.text  # one half was not looked at


def everything_written(ctx, tmp_path: Path) -> str:
    """Every file under the test's directory, the run's own log among them, as one text."""
    return "\n".join(p.read_text(errors="replace") for p in sorted(tmp_path.rglob("*")) if p.is_file())


def test_the_kill_switch_is_never_held_back_whatever_the_account_says_or_fails_to_say(make_context, caplog, tmp_path):
    def kill(broker: FakeBroker):
        ctx = make_context(broker, allow_kite_execution=True, kill_switch=True, artifacts=True, reconcile="warn")
        ctx.artifacts.attach_log()
        write_portfolio(ctx.settings.portfolio_file, {"AAA": 10, "BBB": 4})
        with caplog.at_level(logging.INFO, logger=LOG):
            run(ctx)
        assert [(o.symbol, o.side, o.quantity) for o in broker.orders] == [("AAA", "SELL", 10), ("BBB", "SELL", 4)]
        assert ctx.portfolio.positions == {}
        assert json.loads((ctx.artifacts.path / "run.json").read_text())["status"] == "completed"
        return ctx

    # every holding differs, the broker has one of its own, and the cash is short
    differs = FakeBroker(ltp={"NSE:AAA": 100.0, "NSE:BBB": 50.0})
    differs.set_account([held("AAA", 3, isin=A), held("OTHER", 9, isin="INE000000086")], Funds(0.0, 0.0, 0.0, 0.0))
    ctx = kill(differs)
    assert reads(differs) == ["holdings", "funds"]
    assert differs.calls.index(("funds", None)) < differs.calls.index(("place_order", differs.orders[0]))
    assert read_table(ctx.artifacts.path / "reconcile.csv") == [  # no list is read: by trading symbol alone
        {"symbol": "AAA", "ledger_qty": "10", "broker_qty": "3", "exchange": "NSE", "matched_by": "symbol"}
        | {"verdict": "fewer"},
        {"symbol": "BBB", "ledger_qty": "4", "broker_qty": "", "exchange": "", "matched_by": "", "verdict": "absent"},
    ]
    assert (entry(ctx)["holdings_differ"], entry(ctx)["broker_only"]) == (2, 1)

    # the reads fail with an error that quotes Kite
    failing = FakeBroker(ltp={"NSE:AAA": 100.0, "NSE:BBB": 50.0})
    failing.account_error = TokenException("SECRET-MARKER in Kite's own words")
    ctx = kill(failing)
    assert entry(ctx)["status"] == "failed" and entry(ctx)["failed"] == ["holdings", "funds"]
    assert "SECRET-MARKER" not in caplog.text and "SECRET-MARKER" not in everything_written(ctx, tmp_path)
    assert "could not be read (TokenException)" in (ctx.artifacts.path / "run.log").read_text()


def test_a_comparison_that_breaks_is_an_error_and_the_kill_switch_still_sells(make_context, caplog, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("SECRET-MARKER")

    monkeypatch.setattr(reconcile, "compare", broken)
    broker = FakeBroker(ltp={"NSE:AAA": 100.0}).set_account([held("AAA", 10, isin=A)])
    ctx = make_context(broker, allow_kite_execution=True, kill_switch=True, artifacts=True, reconcile="warn")
    write_portfolio(ctx.settings.portfolio_file, {"AAA": 10})

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    assert [(o.symbol, o.side, o.quantity) for o in broker.orders] == [("AAA", "SELL", 10)]
    assert entry(ctx) == {
        "mode": "warn",
        "status": "failed",
        "failed": ["comparison"],
        "holdings_claimed": 0,
        "buys_held_back": False,
        "causes": ["read_failed"],
    }
    assert "RECONCILE: the comparison could not be made (RuntimeError); the run goes on" in caplog.text
    assert "SECRET-MARKER" not in caplog.text


def test_the_comparison_is_made_as_soon_as_the_list_is_read_even_if_the_list_is_empty(make_context):
    broker = bull_market(DRIFTS).set_account([held("AAA", 10, isin=A)], Funds(None, None, None, 100_000.0))
    ctx = plan_of_a_live_run(make_context, broker, {"AAA": 10})
    ctx.universe = StaticUniverse([])

    run(ctx)

    assert json.loads((ctx.artifacts.path / "run.json").read_text())["status"] == "aborted:empty_universe"
    assert entry(ctx)["status"] == "compared" and entry(ctx)["holdings_compared"] == 1
    assert read_table(ctx.artifacts.path / "reconcile.csv")[0]["matched_by"] == "symbol"  # an empty list has no ISINs


def test_a_holding_traded_today_is_one_warning_for_all_of_them(make_context, caplog):
    broker = bull_market(DRIFTS).set_account(
        [held("AAA", 4, isin=A), held("CCC", 10, isin=C), held("GONE", 7_654_321, isin="INE000000060")],
        Funds(None, None, None, 100_000.0 + 4_000.0),
    )
    ctx = plan_of_a_live_run(make_context, broker, {"AAA": 10, "BBB": 5, "CCC": 10})
    stamp = EVEN_WEEK_WEDNESDAY.replace(hour=9, minute=20).isoformat()
    with open(ctx.settings.trades_ledger_file, "w", newline="") as f:  # an earlier run today, by the ledger's rows
        writer = csv.writer(f)
        writer.writerow(TRADE_COLUMNS)
        writer.writerow([stamp, "BUY", "AAA", 6, 100.0, 0.0, 0.0, -600.0])
        writer.writerow([stamp, "BUY", "BBB", 5, 100.0, 0.0, 0.0, -500.0])
        writer.writerow([stamp, "SELL", "GONE", 51, 100.0, 0.0, 0.0, 5_100.0])

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    rows = {row["symbol"]: row for row in read_table(ctx.artifacts.path / "reconcile.csv")}
    assert {symbol: row["verdict"] for symbol, row in rows.items()} == {
        "AAA": "traded_today",
        "BBB": "traded_today",
        "CCC": "match",
    }
    assert (rows["AAA"]["broker_qty"], rows["BBB"]["broker_qty"]) == ("4", "")  # written, and not judged
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "RECONCILE" in r.message]
    assert warnings == [  # one line for the day: the three names booked, and the two holdings left uncompared
        "RECONCILE: 3 name(s) have a trade booked today, which cannot be checked until the next trading day; "
        "holdings not compared: AAA, BBB"
    ]
    got = entry(ctx)
    assert (got["holdings_compared"], got["holdings_differ"], got["holdings_traded_today"]) == (1, 0, 2)
    assert got["traded_today"] == 3 and got["causes"] == ["traded_today"] and got["buys_held_back"] is False
    assert got["broker_only"] == 0  # the name sold out today is set aside, not counted
    assert "the ledger and the broker agree" not in caplog.text


def todays_ledger(ctx, *rows: tuple[str, str, int]) -> str:
    """Write the trades ledger with ``rows`` of (side, symbol, qty) booked today at no cost; return its text."""
    stamp = EVEN_WEEK_WEDNESDAY.replace(hour=9, minute=20).isoformat()
    with open(ctx.settings.trades_ledger_file, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(TRADE_COLUMNS)
        writer.writerows([stamp, side, symbol, qty, 100.0, 0.0, 0.0, 0.0] for side, symbol, qty in rows)
    return Path(ctx.settings.trades_ledger_file).read_text()


def test_a_purchase_that_never_reached_the_portfolio_file_is_still_counted_and_never_named(
    make_context, caplog, tmp_path
):
    broker = bull_market(DRIFTS).set_account(
        [held("AAA", 10, isin=A), held("UNPROMOTED", 7_654_321, isin="INE999999999")],
        Funds(None, None, None, 100_000.0),
    )
    ctx = plan_of_a_live_run(make_context, broker, {"AAA": 10})
    ctx.artifacts.attach_log()
    ours = todays_ledger(ctx, ("BUY", "UNPROMOTED", 3))  # booked by an earlier run; the file was never promoted

    with caplog.at_level(logging.DEBUG, logger=LOG):
        run(ctx)

    got = entry(ctx)
    assert (got["holdings_compared"], got["holdings_differ"], got["broker_only"]) == (1, 0, 1)
    assert "RECONCILE: the broker has 1 holding(s) the ledger does not have" in caplog.text
    assert "the ledger and the broker agree" not in caplog.text
    written = everything_written(ctx, tmp_path).replace(ours, "")
    for secret in ("UNPROMOTED", "INE999999999", "7654321"):
        assert secret not in caplog.text and secret not in written, secret


def test_looking_at_the_days_trades_does_not_fix_when_the_run_takes_its_own_record_of_them(make_context, monkeypatch):
    """Another run books a sale while this one ranks. The run must pass the name over, compared or not."""
    real_rank = pipeline.rank_step

    def plan(mode: str):
        broker = bull_market(DRIFTS).set_account([], Funds(None, None, None, 100_000.0))
        ctx = plan_of_a_live_run(make_context, broker, {}, reconcile=mode)
        Path(ctx.settings.trades_ledger_file).unlink(missing_ok=True)

        def rank_while_another_run_sells(ctx_, universe):
            todays_ledger(ctx_, ("SELL", "AAA", 5))
            return real_rank(ctx_, universe)

        monkeypatch.setattr(pipeline, "rank_step", rank_while_another_run_sells)
        run(ctx)
        return ctx

    compared, not_compared = plan("warn"), plan("off")
    assert entry(compared)["status"] == "compared" and entry(not_compared)["status"] == "not_compared"
    for ctx in (compared, not_compared):
        decisions = {row["symbol"]: row["decision"] for row in read_table(ctx.artifacts.path / "candidates.csv")}
        assert decisions["AAA"] == "SKIP:sold_today", ctx.settings.reconcile
        assert "AAA" not in ctx.portfolio.positions and "BBB" in ctx.portfolio.positions
    for table in ("orders.csv", "trades.csv", "exits.csv", "sizing.csv", "candidates.csv", "portfolio_after.csv"):
        assert (compared.artifacts.path / table).read_text() == (not_compared.artifacts.path / table).read_text()


def test_the_report_leaves_the_runs_record_of_the_days_trades_untaken(make_context):
    broker = FakeBroker(ltp={"NSE:AAA": 100.0}).set_account([held("AAA", 10, isin=A)])
    ctx = make_context(broker, allow_kite_execution=True, plan_only=True, artifacts=True)
    ctx.portfolio.positions = {"AAA": 10}
    todays_ledger(ctx, ("BUY", "AAA", 10))

    reconcile.report(ctx, reconcile.read_account(ctx), {})

    assert entry(ctx)["holdings_traded_today"] == 1  # it read the day's trades
    assert ctx.portfolio.booked_today is None  # and left the run's own record for the step that first asks


def test_no_name_quantity_or_isin_outside_the_ledger_reaches_a_log_or_a_file(make_context, caplog, tmp_path):
    broker = bull_market(DRIFTS).set_account(
        [
            held("AAA", 10, isin=A),
            held("SECRETCO", 7_654_321, isin="INE999999999"),  # the broker's alone
            held("SECRETBSE", 6_543_210, isin="INE888888888", exchange="BSE", t1=5_432_109),
            held("SOLDOUT", 8_765_432, isin="INE777777777"),  # sold out today: set aside, and no more named
        ],
        Funds(None, None, None, 100_000.0),
    )
    ctx = plan_of_a_live_run(make_context, broker, {"AAA": 10})
    ctx.artifacts.attach_log()
    stamp = EVEN_WEEK_WEDNESDAY.replace(hour=9, minute=20).isoformat()
    with open(ctx.settings.trades_ledger_file, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(TRADE_COLUMNS)
        writer.writerow([stamp, "SELL", "SOLDOUT", 1, 100.0, 0.0, 0.0, 0.0])

    with caplog.at_level(logging.DEBUG, logger=LOG):
        run(ctx)

    assert entry(ctx)["broker_only"] == 2
    assert "the broker has 2 holding(s) the ledger does not have" in caplog.text
    ours = (tmp_path / "trades_ledger.csv").read_text()  # the one file the test wrote the sold-out name into
    written = everything_written(ctx, tmp_path).replace(ours, "")
    assert (ctx.artifacts.path / "run.log").stat().st_size > 0
    for secret in ("SECRETCO", "SECRETBSE", "INE999999999", "INE888888888", "INE777777777"):
        assert secret not in caplog.text and secret not in written, secret
    for quantity in ("7654321", "6543210", "5432109", "8765432", "11975319"):  # the last is the BSE row's sum
        assert quantity not in caplog.text and quantity not in written, quantity
    assert "SOLDOUT" not in written  # nor does the comparison name what was sold out


def test_the_step_is_wired_into_the_run_before_the_kill_switch_and_after_the_list(make_context, monkeypatch):
    seen: list[tuple[str, object]] = []
    monkeypatch.setattr(pipeline, "read_account", lambda ctx: seen.append(("read", None)) or "the account")
    monkeypatch.setattr(pipeline, "report_account", lambda ctx, account, listings: seen.append((account, listings)))
    monkeypatch.setattr(pipeline, "liquidate_all", lambda ctx: seen.append(("liquidate", None)))

    killed = make_context(FakeBroker(), kill_switch=True)
    run(killed)
    assert seen == [("read", None), ("the account", None), ("liquidate", None)]

    seen.clear()
    ctx = make_context(bull_market(DRIFTS), cut_off_pct=0.5)
    ctx.universe = StaticUniverse(DRIFTS, LISTED)
    run(ctx)
    assert seen == [("read", None), ("the account", LISTED)]  # once each, with what the list said
