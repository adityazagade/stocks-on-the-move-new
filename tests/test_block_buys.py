"""Tests for ``RECONCILE=block_buys`` and for the row every live order leaves (ADR-042).

Three things: what holds back a run's buys and what does not; the
``orders.csv`` an earlier live run of the day left, which a later run reads;
and the send path that writes an order's row before the order goes. The
account is ``FakeBroker``'s, never Kite's, and every name here is made up.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import threading
from datetime import timedelta
from pathlib import Path

import pytest
from kiteconnect.exceptions import (
    DataException,
    GeneralException,
    InputException,
    NetworkException,
    OrderException,
    PermissionException,
    TokenException,
)
from pydantic import ValidationError
from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import Timeout as RequestsTimeout

from fakes import EVEN_WEEK_WEDNESDAY, LAST_SESSION, FakeBroker, make_candles, trending_closes
from stocks_on_the_move import execution, pipeline, reconcile
from stocks_on_the_move.artifacts import NoArtifacts, RunArtifacts
from stocks_on_the_move.broker import BrokerError, Funds, refused
from stocks_on_the_move.execution import ORDER_COLUMNS, OrderNotRecorded, safe_buy, safe_sell, write_orders
from stocks_on_the_move.files import read_regular
from stocks_on_the_move.ledger import init_cash_balance, write_portfolio
from stocks_on_the_move.ownership import Ownership
from stocks_on_the_move.pipeline import run
from stocks_on_the_move.universe import StaticUniverse
from test_reconcile import DRIFTS, LISTED, LOG, NIFTY, A, bull_market, entry, held, read_table, todays_ledger

CASH = 100_000.0  # the ledger's cash in these tests: the starting cash, with no row in either ledger
# One holding to top up, one to cut down and one to exit; CCC is there to be bought (the top three of five)
POSITIONS = {"AAA": 10, "BBB": 400, "EEE": 7}
DAY = EVEN_WEEK_WEDNESDAY.date().isoformat()


def agreeing(broker: FakeBroker, positions: dict[str, int] = POSITIONS, cash: float = CASH) -> FakeBroker:
    """The account as the ledger has it: every holding in its quantity, and the cash."""
    rows = [held(sym, qty, isin=LISTED[sym].isin if sym in LISTED else "") for sym, qty in positions.items()]
    return broker.set_account(rows, Funds(None, None, None, cash))


def live_run(make_context, broker: FakeBroker, positions: dict[str, int] = POSITIONS, **overrides):
    """A live run's context under ``block_buys``, with a run directory, over the test's one set of ledgers."""
    settings = {"allow_kite_execution": True, "artifacts": True, "cut_off_pct": 0.6, "reconcile": "block_buys"}
    ctx = make_context(broker, **(settings | overrides))
    ctx.universe = StaticUniverse(DRIFTS, LISTED)
    write_portfolio(ctx.settings.portfolio_file, positions)
    return ctx


def sent(broker: FakeBroker) -> list[tuple[str, str]]:
    return [(order.symbol, order.side) for order in broker.orders]


def meta(ctx) -> dict:
    return json.loads((ctx.artifacts.path / "run.json").read_text())


def decisions(ctx, table: str, column: str) -> dict[str, str]:
    return {row["symbol"]: row[column] for row in read_table(ctx.artifacts.path / f"{table}.csv")}


def warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "RECONCILE" in r.message]


EVERYTHING = [("EEE", "SELL"), ("BBB", "SELL"), ("AAA", "BUY"), ("CCC", "BUY")]  # what the run sends unhindered
SELLS = [("EEE", "SELL"), ("BBB", "SELL")]  # its exit and its decrease


# ── the setting ──────────────────────────────────────────────────────────
def test_the_setting_takes_block_buys_and_a_tolerance_that_is_not_below_nought(make_settings):
    s = make_settings()
    assert (s.reconcile, s.reconcile_cash_tolerance) == ("block_buys", 100.0)  # the default (ADR-051)
    assert make_settings(reconcile="block_buys", reconcile_cash_tolerance=0).reconcile_cash_tolerance == 0.0
    with pytest.raises(ValidationError, match="reconcile_cash_tolerance"):
        make_settings(reconcile_cash_tolerance=-0.01)
    for endless in ("inf", "1e999", "nan", float("inf")):  # a tolerance without end would let any shortfall through
        with pytest.raises(ValidationError, match="reconcile_cash_tolerance"):
            make_settings(reconcile_cash_tolerance=endless)
    with pytest.raises(ValidationError, match="reconcile"):
        make_settings(reconcile="block")


# ── what holds back the buys ─────────────────────────────────────────────
def test_an_account_that_agrees_holds_nothing_back_and_a_runs_own_sales_do_not_either(make_context, caplog):
    broker = agreeing(bull_market(DRIFTS))
    ctx = live_run(make_context, broker)

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    # the run sold out of one name and cut another down, and then bought: every cause was settled before it traded
    assert sent(broker) == EVERYTHING
    got = entry(ctx)
    assert (got["mode"], got["buys_held_back"], got["causes"]) == ("block_buys", False, [])
    assert "RECONCILE: the ledger and the broker agree: 3 holding(s), cash within Rs 100" in caplog.text
    assert warnings(caplog) == []


def earlier_run(ctx, name: str, rows: list[dict], *, live: bool = True, plan: bool = False, day: str = DAY) -> Path:
    """The directory an earlier run of the day left: its ``run.json`` settings and its ``orders.csv``."""
    run_dir = Path(ctx.settings.runs_dir) / day / name
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(json.dumps({"settings": {"ALLOW_KITE_EXECUTION": live, "PLAN_ONLY": plan}}))
    RunArtifacts(run_dir, meta={}).write_table("orders", ORDER_COLUMNS, rows)
    return run_dir


def order_row(status: str, filled: object = 0, **more) -> dict:
    return {"order_id": "X-1", "symbol": "ZZZ", "side": "BUY", "status": status, "filled_qty": filled} | more


def unsettled_orders(ctx) -> int:
    """The day's earlier orders as the comparison counts them, for the date the context's clock gives."""
    return reconcile.unsettled_orders(ctx, ctx.now().date())


def within(seconds: float, fn, *args):
    """What ``fn`` returns, or a failure if it has not returned in ``seconds``: for a read that must never wait."""
    got: list = []

    def work() -> None:
        try:
            got.append((fn(*args), None))
        except BaseException as exc:  # handed back to the test's own thread, and raised there
            got.append((None, exc))

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(seconds)
    assert not worker.is_alive(), f"{fn.__name__} was still waiting after {seconds}s"
    answer, error = got[0]
    if error is not None:
        raise error
    return answer


def a_pipe_at(path: Path):
    """Put a pipe nobody writes to where ``path`` is; returns what lets a reader held by it go."""
    path.unlink(missing_ok=True)
    os.mkfifo(path)

    def let_go() -> None:
        with contextlib.suppress(OSError):  # an error when nobody was held by it
            os.close(os.open(path, os.O_WRONLY | os.O_NONBLOCK))  # a writer that comes and goes ends the read

    return let_go


def a_quantity_differs(ctx, broker, monkeypatch):
    agreeing(broker, POSITIONS | {"AAA": 9})


def the_broker_holds_something_else(ctx, broker, monkeypatch):
    broker.account_holdings.append(held("OTHER", 3, isin="INE000000086"))


def the_cash_is_short(ctx, broker, monkeypatch):
    agreeing(broker, cash=CASH - 100.01)


def kite_gives_no_cash_figure(ctx, broker, monkeypatch):
    broker.account_funds = Funds(1.0, 2.0, 3.0, None)


def the_reads_fail(ctx, broker, monkeypatch):
    broker.account_error = BrokerError("Kite's holdings could not be read: a row is not in the form expected")


def the_comparison_breaks(ctx, broker, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("SECRET-MARKER")

    monkeypatch.setattr(reconcile, "compare", broken)


def a_holding_was_traded_today(ctx, broker, monkeypatch):
    todays_ledger(ctx, ("BUY", "AAA", 5))  # booked by an earlier run, and the name is in the portfolio file


def a_name_not_in_the_file_was_traded_today(ctx, broker, monkeypatch):
    todays_ledger(ctx, ("BUY", "UNPROMOTED", 5))  # booked by an earlier run whose snapshot was never promoted


def an_earlier_order_may_have_filled(ctx, broker, monkeypatch):
    earlier_run(ctx, "090000-live", [order_row("PLACED")])


CAUSES = [
    (a_quantity_differs, "quantity_differs"),
    (the_broker_holds_something_else, "broker_only"),
    (the_cash_is_short, "cash_shortfall"),
    (kite_gives_no_cash_figure, "no_cash_figure"),
    (the_reads_fail, "read_failed"),
    (the_comparison_breaks, "read_failed"),
    (a_holding_was_traded_today, "traded_today"),
    (a_name_not_in_the_file_was_traded_today, "traded_today"),
    (an_earlier_order_may_have_filled, "orders_today"),
]


@pytest.mark.parametrize("arrange, cause", CAUSES, ids=[arrange.__name__ for arrange, _ in CAUSES])
def test_each_cause_holds_back_every_buy_and_top_up_and_lets_the_sales_go(
    make_context, caplog, monkeypatch, arrange, cause
):
    broker = agreeing(bull_market(DRIFTS))
    ctx = live_run(make_context, broker)
    arrange(ctx, broker, monkeypatch)

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    assert sent(broker) == SELLS  # the exit and the decrease go, as they do in a bear regime; no buy does
    assert decisions(ctx, "sizing", "action") == {"AAA": "SKIP:reconcile", "BBB": "SELL"}
    assert decisions(ctx, "candidates", "decision")["CCC"] == "SKIP:reconcile"
    assert decisions(ctx, "exits", "decision")["EEE"] == "SELL"
    got = entry(ctx)
    assert got["buys_held_back"] is True and got["causes"] == [cause]
    assert (
        f"RECONCILE: no buy and no top-up is sent this run ({cause}); it holds back no exit and no decrease. "
        "RECONCILE=warn lets a run through"
    ) in warnings(caplog)
    assert "No new buys – 1 candidate(s) held back by the comparison with the broker (ADR-042)" in caplog.text
    # the regime is the index's, in the log and in run.json
    assert meta(ctx)["regime"]["bull"] is True and "→ BULL" in caplog.text
    assert meta(ctx)["status"] == "completed" and "SECRET-MARKER" not in caplog.text
    assert set(ctx.portfolio.positions) == {"AAA", "BBB"}  # the file it writes has what it holds, and no more
    assert ctx.portfolio.positions["AAA"] == 10


@pytest.mark.parametrize("arrange, cause", CAUSES, ids=[arrange.__name__ for arrange, _ in CAUSES])
def test_under_warn_each_cause_is_named_and_changes_no_trade(make_context, monkeypatch, arrange, cause):
    broker = agreeing(bull_market(DRIFTS))
    ctx = live_run(make_context, broker, reconcile="warn")
    arrange(ctx, broker, monkeypatch)

    run(ctx)

    assert sent(broker) == EVERYTHING
    got = entry(ctx)
    assert got["buys_held_back"] is False and got["causes"] == [cause]  # what block_buys would have held back on
    assert "SKIP:reconcile" not in (ctx.artifacts.path / "sizing.csv").read_text()
    assert "SKIP:reconcile" not in (ctx.artifacts.path / "candidates.csv").read_text()


def test_several_causes_are_named_in_one_order(make_context, monkeypatch):
    broker = agreeing(bull_market(DRIFTS))
    ctx = live_run(make_context, broker)
    for arrange in (an_earlier_order_may_have_filled, a_holding_was_traded_today, the_broker_holds_something_else):
        arrange(ctx, broker, monkeypatch)
    agreeing(broker, POSITIONS | {"BBB": 399}, cash=CASH - 5_000.0)
    broker.account_holdings.append(held("OTHER", 3, isin="INE000000086"))

    run(ctx)

    assert entry(ctx)["causes"] == ["cash_shortfall", "quantity_differs", "broker_only", "traded_today", "orders_today"]
    assert sent(broker) == SELLS


@pytest.mark.parametrize(
    "tolerance, difference, held_back, warned",
    [
        (100.0, -100.0, False, False),  # at the tolerance: inside it
        (100.0, -100.01, True, True),  # a paisa beyond it
        (100.0, 5_000.0, False, True),  # the broker has more: said, and nothing is held back on it
        (0.0, -0.01, True, True),
        (500.0, -400.0, False, False),
    ],
)
def test_a_cash_shortfall_holds_back_the_buys_only_beyond_the_tolerance(
    make_context, caplog, tolerance, difference, held_back, warned
):
    broker = agreeing(bull_market(DRIFTS), cash=CASH + difference)
    ctx = live_run(make_context, broker, reconcile_cash_tolerance=tolerance)

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    got = entry(ctx)
    assert (got["cash_difference"], got["cash_tolerance"]) == (difference, tolerance)
    assert got["buys_held_back"] is held_back and got["causes"] == (["cash_shortfall"] if held_back else [])
    assert sent(broker) == (SELLS if held_back else EVERYTHING)
    assert any("RECONCILE cash" in line for line in warnings(caplog)) is warned


def test_a_bear_regime_keeps_its_own_word_for_what_it_holds_back(make_context, caplog):
    broker = agreeing(bull_market(DRIFTS))
    broker.candles[NIFTY.token] = make_candles(trending_closes(260, start=20_000.0, daily=-0.001), end=LAST_SESSION)
    broker.account_holdings.append(held("OTHER", 3, isin="INE000000086"))
    ctx = live_run(make_context, broker)

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    assert meta(ctx)["regime"]["bull"] is False and "→ BEAR" in caplog.text
    assert decisions(ctx, "sizing", "action") == {"AAA": "SKIP:bear", "BBB": "SELL"}
    assert read_table(ctx.artifacts.path / "candidates.csv") == []  # a bear regime visits no candidate
    assert entry(ctx)["buys_held_back"] is True and all(side == "SELL" for _, side in sent(broker))


def test_a_kill_switch_sells_everything_and_holds_nothing_back(make_context):
    broker = FakeBroker(ltp={"NSE:AAA": 100.0, "NSE:BBB": 50.0})
    broker.set_account([held("AAA", 3, isin=A), held("OTHER", 9, isin="INE000000086")], Funds(0.0, 0.0, 0.0, 0.0))
    ctx = make_context(broker, allow_kite_execution=True, kill_switch=True, artifacts=True, reconcile="block_buys")
    write_portfolio(ctx.settings.portfolio_file, {"AAA": 10, "BBB": 4})

    run(ctx)

    assert sent(broker) == [("AAA", "SELL"), ("BBB", "SELL")] and ctx.portfolio.positions == {}
    got = entry(ctx)  # it buys nothing, so nothing is held back; what it found is still named
    assert got["buys_held_back"] is False and got["causes"] == ["cash_shortfall", "quantity_differs", "broker_only"]


def test_a_paper_run_under_block_buys_compares_nothing_and_buys(make_context):
    broker = bull_market(DRIFTS).set_account([held("OTHER", 3, isin="INE000000086")])
    ctx = live_run(make_context, broker, allow_kite_execution=False)

    run(ctx)

    assert entry(ctx) == {"mode": "block_buys", "status": "not_compared", "reason": "paper"}
    assert sent(broker) == EVERYTHING


def test_a_plan_shows_what_a_live_run_would_hold_back(make_context):
    broker = agreeing(bull_market(DRIFTS))
    broker.account_holdings.append(held("OTHER", 3, isin="INE000000086"))
    ctx = live_run(make_context, broker, plan_only=True)

    run(ctx)

    assert entry(ctx)["buys_held_back"] is True and entry(ctx)["causes"] == ["broker_only"]
    assert decisions(ctx, "sizing", "action")["AAA"] == "SKIP:reconcile"
    assert decisions(ctx, "candidates", "decision")["CCC"] == "SKIP:reconcile"
    planned = [(row["symbol"], row["side"]) for row in read_table(ctx.artifacts.path / "orders.csv")]
    assert planned == SELLS and broker.orders == []


# ── the day's earlier orders ─────────────────────────────────────────────
def scan(make_context):
    """A context of the day with a run directory of its own, to read the day's earlier runs from."""
    return make_context(FakeBroker(), allow_kite_execution=True, artifacts=True)


@pytest.mark.parametrize(
    "rows, expected",
    [
        ([order_row("COMPLETE", 10)], 1),  # filled, and perhaps never booked
        ([order_row("CANCELLED", 4)], 1),  # filled in part
        ([order_row("SENDING")], 1),  # the send got no answer
        ([order_row("PLACED")], 1),  # the run died waiting
        ([order_row("OPEN")], 1),
        ([order_row("UNKNOWN")], 1),
        ([order_row("REJECTED", "")], 1),  # no quantity to go by
        ([order_row("REJECTED", "nan")], 1),
        ([order_row("REJECTED", "none")], 1),
        ([order_row("REJECTED", "1e-400")], 1),  # read exactly: a float would make nought of it
        ([order_row("REJECTED", "sNaN"), order_row("REJECTED")], 1),
        ([order_row("REJECTED", "-0")], 0),
        ([order_row("REFUSED"), order_row("REJECTED"), order_row("CANCELLED")], 0),  # each final, with nothing filled
        ([order_row("rejected", "0.000000")], 0),
        ([], 0),  # a table with its header and no row
        ([order_row("REFUSED"), order_row("PLACED"), order_row("COMPLETE", 3)], 2),
        ([order_row("CANCELLED", None)], 1),  # the verdict gave no filled quantity: the row leaves it blank
    ],
)
def test_an_order_counts_unless_its_row_says_finally_that_nothing_filled(make_context, rows, expected):
    ctx = scan(make_context)
    earlier_run(ctx, "090000-live", rows)
    assert unsettled_orders(ctx) == expected


@pytest.mark.parametrize(
    "name, live, plan, expected",
    [
        ("090000-live", True, False, 1),
        ("090000-kill", True, False, 1),  # a kill switch that sold in the account
        ("090000-kill", False, False, 0),  # and one that sold on paper: the name does not say which
        ("090000-paper", False, False, 0),
        ("090000-plan", True, True, 0),  # a plan sends nothing, whatever it plans
        ("090000-plan", False, True, 0),
        ("090000-live-2", True, False, 1),
    ],
)
def test_only_a_run_that_could_send_orders_is_read(make_context, name, live, plan, expected):
    ctx = scan(make_context)
    earlier_run(ctx, name, [order_row("COMPLETE", 10)], live=live, plan=plan)
    assert unsettled_orders(ctx) == expected


@pytest.mark.parametrize(
    "run_json",
    [None, "", "not json", "[]", "{}", '{"settings": {}}', '{"settings": {"ALLOW_KITE_EXECUTION": "false"}}']
    + ['{"settings": {"ALLOW_KITE_EXECUTION": false, "PLAN_ONLY": "no"}}', '{"settings": null}', "\x00\xff"],
)
def test_a_run_whose_settings_cannot_be_read_counts_as_one_that_could_send(make_context, run_json):
    ctx = scan(make_context)
    run_dir = earlier_run(ctx, "090000-paper", [order_row("COMPLETE", 10)], live=False)
    if run_json is None:
        (run_dir / "run.json").unlink()
    else:
        (run_dir / "run.json").write_bytes(run_json.encode("latin-1"))
    assert unsettled_orders(ctx) == 1


def unreadable_tables():
    def not_text(path: Path):
        path.write_bytes(b"\xff\xfe\x00\x81status,filled_qty\n")

    def other_columns(path: Path):
        path.write_text("order_id,symbol\nX-1,ZZZ\n")

    def nothing_in_it(path: Path):
        path.write_text("")

    def a_quote_never_closed(path: Path):
        path.write_text('status,filled_qty\n"REJECTED,0\n')

    def a_directory(path: Path):
        path.unlink()
        path.mkdir()

    def no_permission(path: Path):
        path.chmod(0)

    def the_status_named_twice(path: Path):
        path.write_text("status,filled_qty,status\nREJECTED,0,REJECTED\n")  # which of the two is the order's?

    def the_quantity_named_twice(path: Path):
        path.write_text("status,filled_qty,filled_qty\nREJECTED,5,0\n")

    def another_column_named_twice(path: Path):
        path.write_text("symbol,status,filled_qty,symbol\nZZZ,REJECTED,0,ZZZ\n")

    def a_link_to_a_table(path: Path):
        good = path.with_name("elsewhere.csv")
        path.rename(good)  # a table that reads, with nothing filled: what stands in its place is still a link
        path.symlink_to(good)

    def a_link_to_nothing(path: Path):
        path.unlink()
        path.symlink_to(path.with_name("gone.csv"))

    return [
        not_text,
        other_columns,
        nothing_in_it,
        a_quote_never_closed,
        a_directory,
        no_permission,
        the_status_named_twice,
        the_quantity_named_twice,
        another_column_named_twice,
        a_link_to_a_table,
        a_link_to_nothing,
    ]


@pytest.mark.parametrize("spoil", unreadable_tables(), ids=lambda f: f.__name__)
def test_a_table_that_cannot_be_read_counts_as_an_order(make_context, spoil):
    ctx = scan(make_context)
    run_dir = earlier_run(ctx, "090000-live", [order_row("REJECTED")])
    assert unsettled_orders(ctx) == 0
    spoil(run_dir / "orders.csv")
    if spoil.__name__ == "no_permission" and os.access(run_dir / "orders.csv", os.R_OK):
        pytest.skip("this user reads a file without permission to")
    try:
        assert unsettled_orders(ctx) == 1
    finally:
        if (run_dir / "orders.csv").is_file():
            (run_dir / "orders.csv").chmod(0o644)


@pytest.mark.parametrize(
    "line, expected",
    [
        ("X-1,ZZZ,BUY,REJECTED,0,1", 0),
        ("X-1,ZZZ,BUY,REJECTED,0,1,7", 1),  # a cell too many: which cell is the quantity is a guess
        ("X-1,ZZZ,BUY,REJECTED,0", 1),  # and a cell too few, though the two cells read here are there
        ("X-1,ZZZ,BUY,REJECTED", 1),
        ("REJECTED,0", 1),
        ("X-1,ZZZ,BUY,REJECTED,0,1\nX-2,ZZZ,BUY,REJECTED,0", 1),
    ],
)
def test_a_row_with_a_cell_too_many_or_too_few_counts_as_an_order(make_context, line, expected):
    ctx = scan(make_context)
    run_dir = earlier_run(ctx, "090000-live", [])
    (run_dir / "orders.csv").write_text(f"order_id,symbol,side,status,filled_qty,polls\n{line}\n")
    assert unsettled_orders(ctx) == expected


@pytest.mark.parametrize("name", ["orders.csv", "run.json"])
def test_a_pipe_where_a_runs_file_belongs_counts_as_an_order_and_is_never_waited_on(make_context, name):
    ctx = scan(make_context)
    run_dir = earlier_run(ctx, "090000-paper", [order_row("REJECTED")], live=name == "orders.csv")
    assert unsettled_orders(ctx) == 0
    let_go = a_pipe_at(run_dir / name)
    try:
        # as run.json it hides that the run was a paper one, and the table is then read; as orders.csv it is the table
        assert within(5.0, unsettled_orders, ctx) == (1 if name == "orders.csv" else 0)
        if name == "run.json":
            (run_dir / "orders.csv").write_text("status,filled_qty\nPLACED,0\n")
            assert within(5.0, unsettled_orders, ctx) == 1
    finally:
        let_go()


def test_a_link_where_a_runs_settings_belong_is_not_followed(make_context):
    ctx = scan(make_context)
    run_dir = earlier_run(ctx, "090000-paper", [order_row("COMPLETE", 10)], live=False)
    assert unsettled_orders(ctx) == 0  # a paper run's order
    (run_dir / "run.json").rename(run_dir / "paper.json")
    (run_dir / "run.json").symlink_to(run_dir / "paper.json")
    assert unsettled_orders(ctx) == 1  # what the link points to says paper, and it is not what the run wrote


def test_only_a_regular_file_is_read(tmp_path):
    whole = tmp_path / "whole.txt"
    whole.write_bytes(b"a,b\r\n1,2\r\n")
    assert read_regular(whole) == "a,b\r\n1,2\r\n"  # as it is on the disk, line ends and all

    with pytest.raises(FileNotFoundError):
        read_regular(tmp_path / "absent.txt")
    (tmp_path / "link").symlink_to(whole)
    (tmp_path / "dangling").symlink_to(tmp_path / "absent.txt")
    (tmp_path / "folder").mkdir()
    let_go = a_pipe_at(tmp_path / "pipe")
    try:
        for name in ("link", "dangling", "folder", "pipe"):
            with pytest.raises(OSError) as refused_it:
                within(5.0, read_regular, tmp_path / name)
            assert not isinstance(refused_it.value, FileNotFoundError), name  # there is something there
    finally:
        let_go()
    (tmp_path / "binary").write_bytes(b"\xff\xfe")
    with pytest.raises(UnicodeDecodeError):
        read_regular(tmp_path / "binary")


def test_a_run_directory_that_cannot_be_entered_counts_as_an_order(make_context):
    ctx = scan(make_context)
    run_dir = earlier_run(ctx, "090000-paper", [order_row("REJECTED")], live=False)
    assert unsettled_orders(ctx) == 0
    run_dir.chmod(0)
    try:
        if os.access(run_dir / "orders.csv", os.R_OK):
            pytest.skip("this user enters a directory without permission to")
        assert unsettled_orders(ctx) == 1  # neither its settings nor its table can be looked at
    finally:
        run_dir.chmod(0o755)


def test_an_entry_of_the_day_that_cannot_be_looked_at_counts_as_an_order(make_context):
    ctx = scan(make_context)
    earlier_run(ctx, "090000-live", [order_row("REJECTED")])
    assert unsettled_orders(ctx) == 0
    day_dir = Path(ctx.settings.runs_dir) / DAY
    day_dir.chmod(0o444)  # its names can be listed, and nothing in it can be reached
    try:
        if os.access(day_dir / "090000-live", os.R_OK):
            pytest.skip("this user reaches into a directory without permission to")
        assert unsettled_orders(ctx) == 2  # the earlier run's directory, and this run's own, which it cannot tell
    finally:
        day_dir.chmod(0o755)


def test_what_is_read_is_the_days_and_not_this_runs_own(make_context, tmp_path):
    ctx = scan(make_context)
    assert unsettled_orders(ctx) == 0  # its own directory is there, with no table yet
    RunArtifacts(ctx.artifacts.path, meta={}).write_table("orders", ORDER_COLUMNS, [order_row("PLACED")])
    assert unsettled_orders(ctx) == 0  # its own orders are not an earlier run's

    yesterday = (EVEN_WEEK_WEDNESDAY - timedelta(days=1)).date().isoformat()
    earlier_run(ctx, "090000-live", [order_row("PLACED")], day=yesterday)
    assert unsettled_orders(ctx) == 0  # from the next date the comparison has the fill

    day_dir = Path(ctx.settings.runs_dir) / DAY
    (day_dir / "notes.txt").write_text("not a run")
    (day_dir / "090000-live").mkdir()  # a live run that ended before its first order: no table, no order
    assert unsettled_orders(ctx) == 0
    earlier_run(ctx, "091500-live", [order_row("PLACED")])
    earlier_run(ctx, "093000-live", [order_row("COMPLETE", 5), order_row("OPEN")])
    assert unsettled_orders(ctx) == 3


def test_a_day_that_cannot_be_listed_counts_as_an_order_and_a_day_with_no_run_as_none(make_context, tmp_path):
    ctx = make_context(FakeBroker(), allow_kite_execution=True)  # no run directory at all
    assert unsettled_orders(ctx) == 0
    runs = Path(ctx.settings.runs_dir)
    runs.mkdir(parents=True, exist_ok=True)
    (runs / DAY).write_text("a file where the day's directory belongs")
    assert unsettled_orders(ctx) == 1


# ── a run later the same day ─────────────────────────────────────────────
def first_run(make_context, broker: FakeBroker, **overrides):
    """An earlier live run of the day with one candidate to buy, AAA; whatever ``run`` raises is returned."""
    ctx = live_run(make_context, agreeing(broker, {}), {}, cut_off_pct=0.2, reconcile="warn", **overrides)
    try:
        run(ctx)
    except Exception as exc:
        return ctx, exc
    return ctx, None


def later_run(make_context, **overrides):
    """A live run later that day, over the same ledgers, under ``block_buys``."""
    broker = agreeing(bull_market(DRIFTS), {})
    ctx = live_run(make_context, broker, {}, cut_off_pct=0.2, **overrides)
    run(ctx)
    return ctx, broker


def its_row(ctx) -> dict:
    (row,) = read_table(ctx.artifacts.path / "orders.csv")
    return row


def assert_held_back(make_context) -> None:
    ctx, broker = later_run(make_context)
    assert broker.orders == []
    assert decisions(ctx, "candidates", "decision")["AAA"] == "SKIP:reconcile"
    got = entry(ctx)
    assert got["buys_held_back"] is True and got["causes"] == ["orders_today"] and got["orders_unsettled"] == 1


def test_a_run_that_fails_waiting_for_a_verdict_holds_back_a_later_runs_buys(make_context):
    class DyingLine(FakeBroker):
        def order_status(self, order_id: str):
            raise RequestsConnectionError("connection reset")

    broker = bull_market(DRIFTS)
    broker.__class__ = DyingLine
    first, error = first_run(make_context, broker)

    assert isinstance(error, RequestsConnectionError)
    row = its_row(first)
    assert (row["symbol"], row["side"], row["status"], row["order_id"]) == ("AAA", "BUY", "PLACED", "FAKE-0001")
    assert read_table(first.settings.trades_ledger_file) == []  # nothing was booked, so no trade says it either
    assert_held_back(make_context)


def test_a_send_that_gets_no_answer_holds_back_a_later_runs_buys(make_context, caplog):
    broker = bull_market(DRIFTS)
    broker.send_error = RequestsTimeout("SECRET-MARKER read timed out")
    with caplog.at_level(logging.INFO, logger=LOG):
        first, error = first_run(make_context, broker)

    assert isinstance(error, RequestsTimeout)
    row = its_row(first)
    assert (row["symbol"], row["status"], row["order_id"], row["status_message"]) == ("AAA", "SENDING", "", "")
    assert (
        "The send of BUY AAA x18 got no answer that says what became of it (Timeout): its row stays SENDING, "
        "and the order may have been taken"
    ) in caplog.text
    assert "SECRET-MARKER" not in caplog.text
    assert_held_back(make_context)


def test_a_run_that_fails_between_a_fill_and_its_booking_holds_back_a_later_runs_buys(make_context, monkeypatch):
    def disk_full(*args, **kwargs):
        raise OSError("no space left on device")

    with monkeypatch.context() as patched:
        patched.setattr(execution, "record_trade", disk_full)
        first, error = first_run(make_context, bull_market(DRIFTS))

    assert isinstance(error, OSError)
    row = its_row(first)
    assert (row["status"], row["filled_qty"]) == ("COMPLETE", "18")  # the account has the shares; the ledger has not
    assert read_table(first.settings.trades_ledger_file) == []
    assert_held_back(make_context)


def test_a_run_that_completed_with_an_order_still_open_holds_back_a_later_runs_buys(make_context):
    class Deaf(FakeBroker):
        def cancel_order(self, order_id: str) -> None:
            self.calls.append(("cancel_order", order_id))  # asked, and the order stays as it was

    broker = bull_market(DRIFTS)
    broker.__class__ = Deaf
    broker.script_fills("AAA", ("OPEN", 0, 0.0))
    first, error = first_run(make_context, broker, fill_poll_seconds=1.0, fill_timeout_seconds=1)

    assert error is None and meta(first)["status"] == "completed"
    assert (its_row(first)["status"], its_row(first)["filled_qty"]) == ("OPEN", "0")
    assert_held_back(make_context)


def test_an_orders_table_that_cannot_be_read_holds_back_a_later_runs_buys(make_context):
    first, error = first_run(make_context, bull_market(DRIFTS).script_fills("AAA", ("REJECTED", 0, 0.0)))
    assert error is None and its_row(first)["status"] == "REJECTED"
    (first.artifacts.path / "orders.csv").write_bytes(b"\xff\xfe\x00\x81")
    assert_held_back(make_context)


@pytest.mark.parametrize("status", ["CANCELLED", "REJECTED"])
def test_a_verdict_that_gives_no_filled_quantity_holds_back_a_later_runs_buys(make_context, caplog, status):
    broker = bull_market(DRIFTS).script_fills("AAA", (status, None, 0.0))
    with caplog.at_level(logging.INFO, logger=LOG):
        first, error = first_run(make_context, broker)

    # nothing is booked, as ever; but the row does not put down a nought that the broker never gave
    assert error is None and read_table(first.settings.trades_ledger_file) == []
    assert (its_row(first)["status"], its_row(first)["filled_qty"]) == (status, "")
    assert (
        f"The verdict on BUY AAA x18 ({status}) gave no filled quantity that is a whole number of shares: its row "
        "leaves the quantity blank, and a later run today does not take it that nothing filled"
    ) in caplog.text
    assert_held_back(make_context)


def test_a_run_that_crosses_midnight_keeps_the_evidence_of_the_day_it_started_on(make_context):
    first, error = first_run(make_context, bull_market(DRIFTS))  # bought AAA and booked it, on the Wednesday
    assert error is None and its_row(first)["status"] == "COMPLETE"
    Path(first.settings.out_file).unlink()  # not promoted: the ledger's portfolio is still empty

    def started_before_midnight(started, now):
        broker = agreeing(bull_market(DRIFTS), {})
        ctx = live_run(make_context, broker, {}, cut_off_pct=0.2, plan_only=True, now=lambda: now)
        ctx.started = started
        init_cash_balance(ctx)
        return reconcile.report(ctx, reconcile.read_account(ctx), ctx.universe.listings())

    late = EVEN_WEEK_WEDNESDAY.replace(hour=23, minute=59)
    after = late + timedelta(minutes=2)  # the comparison is made on the Thursday
    assert started_before_midnight(late, after) == ("traded_today", "orders_today")
    # a run that started on the Thursday has the fill in the holdings it reads: the Wednesday's orders are not its day's
    assert started_before_midnight(after, after) == ()
    # where nothing fixed a start, the date is read from the clock once, and both reads go by it
    assert started_before_midnight(None, late) == ("traded_today", "orders_today")
    assert started_before_midnight(None, after) == ()


def assert_not_held_back(make_context, **overrides) -> None:
    ctx, broker = later_run(make_context, **overrides)
    assert sent(broker) == [("AAA", "BUY")]
    got = entry(ctx)
    assert got["buys_held_back"] is False and got["causes"] == [] and got["orders_unsettled"] == 0


def test_a_send_the_broker_refused_holds_back_nothing(make_context):
    broker = bull_market(DRIFTS)
    broker.send_error = InputException("SECRET-MARKER the order was at fault", code=400)
    first, error = first_run(make_context, broker)

    assert isinstance(error, InputException)  # it ends the run, as it did before
    row = its_row(first)
    assert (row["status"], row["order_id"], row["filled_qty"]) == ("REFUSED", "", "0")
    assert row["status_message"] == "InputException"  # the error's type, and never what Kite said
    assert_not_held_back(make_context)


def test_an_order_the_broker_rejected_or_cancelled_unfilled_holds_back_nothing(make_context):
    first, error = first_run(make_context, bull_market(DRIFTS).script_fills("AAA", ("REJECTED", 0, 0.0)))
    assert error is None and its_row(first)["status"] == "REJECTED"
    assert_not_held_back(make_context)


def test_a_paper_runs_order_holds_back_nothing(make_context):
    first, error = first_run(make_context, bull_market(DRIFTS), allow_kite_execution=False)
    assert error is None and its_row(first)["status"] == "COMPLETE"  # filled, as a paper order always is
    assert meta(first)["mode"] == "paper" and entry(first)["status"] == "not_compared"
    # a paper run books its trades in the ledgers it is given; these are the live account's, so they are put back
    for name in ("trades_ledger_file", "out_file", "state_file"):
        Path(getattr(first.settings, name)).unlink(missing_ok=True)
    assert_not_held_back(make_context)


def test_an_order_of_the_day_before_holds_back_nothing(make_context):
    class DyingLine(FakeBroker):
        def order_status(self, order_id: str):
            raise RequestsConnectionError("connection reset")

    broker = bull_market(DRIFTS)
    broker.__class__ = DyingLine
    first, error = first_run(make_context, broker, now=lambda: EVEN_WEEK_WEDNESDAY - timedelta(days=1))

    assert isinstance(error, RequestsConnectionError) and its_row(first)["status"] == "PLACED"
    assert first.artifacts.path.parent.name != DAY
    assert_not_held_back(make_context)


# ── which errors say that no order was taken ─────────────────────────────
@pytest.mark.parametrize(
    "error, expected",
    [
        (InputException("x", code=400), True),
        (PermissionException("x", code=403), True),  # the address is not the registered one (ADR-035)
        (TokenException("x", code=403), True),
        (OrderException("x", code=400), True),
        (GeneralException("x", code=429), True),
        (GeneralException("x", code=499), True),
        (InputException("x"), True),  # the client's own check, before anything was sent: its default is a 400
        (OrderException("x"), False),  # no status came with it: the client's default is a 500
        (GeneralException("x", code=500), False),
        (GeneralException("x", code=399), False),
        (NetworkException("x", code=503), False),
        (DataException("the answer could not be parsed"), False),
        (GeneralException("x", code=True), False),  # a flag is no status
        (GeneralException("x", code="400"), False),
        (GeneralException("x", code=400.0), False),
        (GeneralException("x", code=None), False),
        (RequestsConnectionError("reset"), False),
        (RequestsTimeout("timed out"), False),
        (BrokerError("Kite kept answering 'too many requests'"), False),  # told by its message too: no proof
        (RuntimeError("anything else"), False),
        (SystemExit(400), False),  # it has a code, and it is not Kite's
        (KeyboardInterrupt(), False),
    ],
)
def test_only_a_4xx_from_kite_says_that_no_order_was_taken(error, expected):
    assert refused(error) is expected


def test_a_rate_limit_through_every_retry_is_no_proof_of_a_refusal():
    try:
        raise BrokerError("Kite kept answering 'too many requests'") from NetworkException("429", code=429)
    except BrokerError as error:
        assert refused(error) is False


# ── the row before the send ──────────────────────────────────────────────
def live(make_context, broker: FakeBroker | None = None, *, artifacts: bool = True, **overrides):
    """A funded live context for one order outside any step: ``ctx.paper`` is false, as ``main`` would have it."""
    broker = FakeBroker(ltp={"NSE:TCS": 100.0}) if broker is None else broker
    ctx = make_context(broker, allow_kite_execution=True, artifacts=artifacts, reconcile="off", **overrides)
    ctx.ownership = Ownership(None, None, {})  # looked at, and there is no record (ADR-053)
    init_cash_balance(ctx)
    assert ctx.paper is False
    return ctx


def placed(broker: FakeBroker) -> int:
    return sum(1 for name, _ in broker.calls if name == "place_order")


def table(ctx) -> list[tuple[str, str, str]]:
    return [(r["order_id"], r["status"], r["filled_qty"]) for r in read_table(ctx.artifacts.path / "orders.csv")]


def test_the_row_is_on_the_disk_as_sending_before_the_order_is_sent(make_context):
    seen: list[list[tuple[str, str, str]]] = []

    class Watching(FakeBroker):
        def place_order(self, order):
            seen.append(table(ctx))
            return super().place_order(order)

        def order_status(self, order_id):
            seen.append(table(ctx))
            return super().order_status(order_id)

    ctx = live(make_context, Watching(ltp={"NSE:TCS": 100.0}))
    safe_buy(ctx, "TCS", 10)

    assert seen == [[("", "SENDING", "0")], [("FAKE-0001", "PLACED", "0")]]
    assert table(ctx) == [("FAKE-0001", "COMPLETE", "10")]
    assert not list(ctx.artifacts.path.glob("*.tmp"))  # every rewrite renamed its own file into place


SEND_ERRORS = [
    (InputException("SECRET-MARKER", code=400), "REFUSED"),
    (PermissionException("SECRET-MARKER", code=403), "REFUSED"),
    (GeneralException("SECRET-MARKER", code=500), "SENDING"),
    (NetworkException("SECRET-MARKER", code=503), "SENDING"),
    (DataException("SECRET-MARKER could not be parsed"), "SENDING"),
    (RequestsConnectionError("SECRET-MARKER"), "SENDING"),
    (BrokerError("Kite kept answering 'too many requests' SECRET-MARKER"), "SENDING"),
]


@pytest.mark.parametrize("error, status", SEND_ERRORS, ids=[f"{type(e).__name__}-{s}" for e, s in SEND_ERRORS])
def test_a_send_answered_with_a_4xx_is_refused_and_any_other_error_leaves_it_sending(
    make_context, caplog, tmp_path, error, status
):
    broker = FakeBroker(ltp={"NSE:TCS": 100.0})
    broker.send_error = error
    ctx = live(make_context, broker)
    ctx.artifacts.attach_log()

    with caplog.at_level(logging.DEBUG, logger=LOG), pytest.raises(type(error)) as raised:
        safe_buy(ctx, "TCS", 10)

    assert raised.value is error  # the error leaves as it came, so the run ends as it always did
    assert table(ctx) == [("", status, "0")] and placed(broker) == 1
    (row,) = read_table(ctx.artifacts.path / "orders.csv")
    assert row["status_message"] == (type(error).__name__ if status == "REFUSED" else "")
    assert ctx.portfolio.positions == {} and read_table(ctx.settings.trades_ledger_file) == []
    ctx.artifacts.detach_log()
    written = "\n".join(p.read_text(errors="replace") for p in sorted(tmp_path.rglob("*")) if p.is_file())
    assert "SECRET-MARKER" not in caplog.text and "SECRET-MARKER" not in written  # rule 9
    assert ("got no answer that says what became of it" in caplog.text) is (status == "SENDING")


def test_a_live_order_with_no_run_directory_is_not_sent(make_context):
    broker = FakeBroker(ltp={"NSE:TCS": 100.0})
    ctx = live(make_context, broker, artifacts=False)
    assert isinstance(ctx.artifacts, NoArtifacts)
    ctx.portfolio.positions = {"TCS": 5}

    with pytest.raises(OrderNotRecorded, match="BUY TCS x10 was not sent"):
        safe_buy(ctx, "TCS", 10)
    with pytest.raises(OrderNotRecorded, match="SELL TCS x5 was not sent"):
        safe_sell(ctx, "TCS", 5)  # an exit needs its row as a buy does

    assert placed(broker) == 0 and ctx.portfolio.orders == [] and ctx.portfolio.positions == {"TCS": 5}
    assert read_table(ctx.settings.trades_ledger_file) == []


def failing_replace(monkeypatch, fails):
    """``os.replace`` raises for ``orders.csv`` while ``fails()`` is true, and works otherwise."""
    real = os.replace

    def replace(src, dst, *args, **kwargs):
        if str(dst).endswith("orders.csv") and fails():
            raise OSError("no space left on device")
        return real(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", replace)


def test_a_live_order_whose_row_cannot_be_written_is_not_sent_and_ends_the_run(make_context, monkeypatch, caplog):
    broker = agreeing(bull_market(DRIFTS))
    ctx = live_run(make_context, broker, reconcile="warn")
    failing_replace(monkeypatch, lambda: True)

    with caplog.at_level(logging.INFO, logger=LOG), pytest.raises(OrderNotRecorded, match="SELL EEE x7 was not sent"):
        run(ctx)

    assert placed(broker) == 0 and ctx.portfolio.positions == POSITIONS  # the exit was the first order: it stays
    assert not (ctx.artifacts.path / "orders.csv").exists()
    assert not list(ctx.artifacts.path.glob("*.tmp"))
    assert "Could not write artifact" in caplog.text


@pytest.mark.parametrize("mode", ["block_buys", "warn", "off"])
def test_a_kill_switchs_sale_needs_its_row_too_under_every_setting(make_context, monkeypatch, mode):
    broker = FakeBroker(ltp={"NSE:AAA": 100.0, "NSE:BBB": 50.0})
    ctx = make_context(broker, allow_kite_execution=True, kill_switch=True, artifacts=True, reconcile=mode)
    write_portfolio(ctx.settings.portfolio_file, {"AAA": 10, "BBB": 4})
    failing_replace(monkeypatch, lambda: True)

    with pytest.raises(OrderNotRecorded, match="SELL AAA x10 was not sent"):
        run(ctx)

    assert placed(broker) == 0 and ctx.portfolio.positions == {"AAA": 10, "BBB": 4}


def test_a_paper_order_is_sent_whether_or_not_its_row_is_written(make_context, monkeypatch):
    broker = FakeBroker(ltp={"NSE:TCS": 100.0})
    ctx = make_context(broker, artifacts=True)
    init_cash_balance(ctx)
    failing_replace(monkeypatch, lambda: True)

    fill = safe_buy(ctx, "TCS", 10)

    assert fill is not None and fill.filled == 10 and ctx.portfolio.positions == {"TCS": 10}  # nothing left the machine


@pytest.mark.parametrize(
    "fails_from, on_disk",
    [
        (2, [("", "SENDING", "0")]),  # the id never reached the disk
        (3, [("FAKE-0001", "PLACED", "0")]),  # nor did the verdict
    ],
)
def test_a_row_that_cannot_be_brought_up_to_date_keeps_its_last_status_and_the_order_is_still_booked(
    make_context, monkeypatch, caplog, fails_from, on_disk
):
    broker = FakeBroker(ltp={"NSE:TCS": 100.0})
    ctx = live(make_context, broker)
    writes = {"n": 0}

    def fails() -> bool:
        writes["n"] += 1
        return writes["n"] >= fails_from

    failing_replace(monkeypatch, fails)
    with caplog.at_level(logging.INFO, logger=LOG):
        fill = safe_buy(ctx, "TCS", 10)

    assert table(ctx) == on_disk  # whole, and as the last write that reached the disk left it
    assert fill is not None and fill.filled == 10 and placed(broker) == 1  # sent once, confirmed and booked
    assert ctx.portfolio.positions == {"TCS": 10}
    assert [row["qty"] for row in read_table(ctx.settings.trades_ledger_file)] == ["10"]
    assert ctx.portfolio.orders[0]["status"] == "COMPLETE"  # the run's own record has the verdict
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert errors[0].startswith("orders.csv could not be brought up to date: the row of BUY TCS x10 keeps its last")
    assert len(errors) == 4 - fails_from
    assert not list(ctx.artifacts.path.glob("*.tmp"))


def test_a_rewrite_that_is_cut_short_leaves_the_earlier_table_whole(make_context, monkeypatch):
    ctx = live(make_context)
    safe_buy(ctx, "TCS", 10)  # one finished order in the table
    before = (ctx.artifacts.path / "orders.csv").read_bytes()
    ctx.portfolio.orders.append(order_row("SENDING", symbol="TCS"))
    assert write_orders(ctx) is True
    with_sending = (ctx.artifacts.path / "orders.csv").read_bytes()
    assert with_sending.startswith(before) and b"SENDING" in with_sending

    real_fsync = os.fsync

    def cut_short(fd):
        os.ftruncate(fd, 40)  # the new file is cut off part of the way through its header
        raise OSError("the disk went away")

    monkeypatch.setattr(os, "fsync", cut_short)
    ctx.portfolio.orders[-1]["status"] = "PLACED"
    assert write_orders(ctx) is False
    monkeypatch.setattr(os, "fsync", real_fsync)

    assert (ctx.artifacts.path / "orders.csv").read_bytes() == with_sending  # its SENDING row included
    assert not list(ctx.artifacts.path.glob("*.tmp"))
    assert table(ctx)[-1][1] == "SENDING"


def test_the_rewrite_at_the_end_of_the_run_leaves_the_table_whole_too(make_context, monkeypatch):
    broker = agreeing(bull_market(DRIFTS))
    ctx = live_run(make_context, broker, reconcile="warn")
    finishing = {"now": False}
    real_finish = pipeline._finish

    def finish(ctx_, status, equity_after):
        finishing["now"] = True
        ctx_.portfolio.orders.append(order_row("NEVER-WRITTEN"))  # so that a rewrite would be seen
        real_finish(ctx_, status, equity_after)

    monkeypatch.setattr(pipeline, "_finish", finish)
    failing_replace(monkeypatch, lambda: finishing["now"])

    run(ctx)

    rows = read_table(ctx.artifacts.path / "orders.csv")
    assert [(r["symbol"], r["side"], r["status"]) for r in rows] == [(s, side, "COMPLETE") for s, side in EVERYTHING]
    assert meta(ctx)["status"] == "completed" and not list(ctx.artifacts.path.glob("*.tmp"))


def test_the_table_is_the_bytes_it_always_was(make_context, tmp_path):
    rows = [order_row("COMPLETE", 10, limit_price=10.1, average_price=None, waited_s=0.0, status_message="a, b")]
    artifacts = RunArtifacts(tmp_path, meta={})
    artifacts.write_table("plain", ORDER_COLUMNS, rows)
    assert artifacts.replace_table("whole", ORDER_COLUMNS, rows) is True
    assert (tmp_path / "whole.csv").read_bytes() == (tmp_path / "plain.csv").read_bytes()
    assert NoArtifacts().replace_table("whole", ORDER_COLUMNS, rows) is False  # nothing reached a disk


def test_a_sink_that_raises_is_a_row_that_was_not_written(make_context):
    class Broken(NoArtifacts):
        def replace_table(self, name, columns, rows) -> bool:
            raise RuntimeError("SECRET-MARKER")

    broker = FakeBroker(ltp={"NSE:TCS": 100.0})
    ctx = live(make_context, broker, artifacts=False)
    ctx.artifacts = Broken()

    assert write_orders(ctx) is False
    with pytest.raises(OrderNotRecorded):
        safe_buy(ctx, "TCS", 10)
    assert placed(broker) == 0


def account_of_its_own(path: Path) -> dict:
    """Settings for a run over ledgers, state and a run directory of its own under ``path``."""
    path.mkdir()
    return {
        "runs_dir": path / "runs",
        "portfolio_file": str(path / "current_portfolio.csv"),
        "out_file": str(path / "next_portfolio.csv"),
        "cash_ledger_file": str(path / "cash_ledger.csv"),
        "trades_ledger_file": str(path / "trades_ledger.csv"),
        "state_file": str(path / "strategy_state.json"),
    }


def test_a_live_run_leaves_the_same_rows_under_every_setting(make_context, tmp_path):
    def rows(mode: str) -> str:
        broker = agreeing(bull_market(DRIFTS))
        ctx = live_run(make_context, broker, reconcile=mode, **account_of_its_own(tmp_path / mode))
        run(ctx)
        assert sent(broker) == EVERYTHING
        return (ctx.artifacts.path / "orders.csv").read_text()

    assert rows("warn") == rows("off") == rows("block_buys")
