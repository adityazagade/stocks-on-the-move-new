"""Tests for what a run does with the shares in the account that are not the strategy's (ADR-053, points 5 to 9).

Whole runs against ``FakeBroker``, whose account holds the strategy's shares
and the owner's. Every name, ISIN and quantity here is made up; ``OWNED``
and the quantities 4,321 and 8,642 are the owner's, and are looked for in
everything a run leaves.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from fakes import FakeBroker, trending_closes
from stocks_on_the_move import backtest as bt
from stocks_on_the_move import pipeline
from stocks_on_the_move.broker import BrokerError, Funds, Holding, Quote
from stocks_on_the_move.execution import safe_buy, safe_sell
from stocks_on_the_move.ledger import read_portfolio, write_portfolio
from stocks_on_the_move.outside import Entry, OutsideRecord, write_record
from stocks_on_the_move.ownership import Ownership, share_symbol
from stocks_on_the_move.pipeline import run
from stocks_on_the_move.reconcile import compare
from stocks_on_the_move.universe import Listing, StaticUniverse
from test_reconcile import DRIFTS, LAST_SESSION, LOG, A, B, C, X, bull_market, entry, held, read_table, reads

D, E, OWN, N = "INE000000052", "INE000000060", "INE999000017", "INE999000033"
ISINS = {"AAA": A, "BBB": B, "CCC": C, "DDD": D, "EEE": E, "XYZ": X}
LISTINGS = {symbol: Listing(isin, "EQ") for symbol, isin in ISINS.items()}
MEMBERS = {*DRIFTS, "XYZ"}
CASH = 100_000.0
# One holding to top up, one to cut down and one to exit; CCC is there to be bought (the top three of five)
POSITIONS = {"AAA": 10, "BBB": 400, "EEE": 7}
OWNED = held("OWNED", 4_321, isin=OWN)  # the owner's, and no stock of the strategy's universe
UNHINDERED = [("EEE", "SELL"), ("BBB", "SELL"), ("AAA", "BUY"), ("CCC", "BUY")]


def on_record(*entries: tuple[str, str]) -> OutsideRecord:
    """A record of these ISINs, each with its NSE symbol; empty for a security NSE does not name."""
    return OutsideRecord("FAKE01", tuple(Entry(i, n or "NOTNSE", n, date(2026, 9, 1)) for i, n in entries))


def account(broker: FakeBroker, *more: Holding, positions: dict[str, int] | None = None, cash: float = CASH):
    """The ledger's holdings as the broker has them, each with its ISIN, and whatever else is there."""
    held_by_us = POSITIONS if positions is None else positions
    rows = [held(sym, qty, isin=LISTINGS[sym].isin) for sym, qty in held_by_us.items()]
    broker.set_account([*rows, *more], Funds(None, None, None, cash))
    return broker


def ready(make_context, broker: FakeBroker, record: OutsideRecord | None, positions=None, listings=None, **overrides):
    settings = {"allow_kite_execution": True, "artifacts": True, "cut_off_pct": 0.6, "reconcile": "block_buys"}
    ctx = make_context(broker, **(settings | overrides))
    ctx.universe = StaticUniverse(MEMBERS, LISTINGS if listings is None else listings)
    write_portfolio(ctx.settings.portfolio_file, POSITIONS if positions is None else positions)
    if record is not None:
        write_record(Path(ctx.settings.outside_holdings_file), record)
    return ctx


def sent(broker: FakeBroker) -> list[tuple[str, str]]:
    return [(order.symbol, order.side) for order in broker.orders]


def decisions(ctx, table: str) -> dict[str, str]:
    column = {"sizing": "action", "trims": "action"}.get(table, "decision")
    return {row["symbol"]: row[column] for row in read_table(ctx.artifacts.path / f"{table}.csv")}


def left_by(ctx, caplog) -> str:
    """Everything the run wrote and said."""
    files = [p.read_text() for p in sorted(ctx.artifacts.path.rglob("*")) if p.is_file()]
    return "\n".join([caplog.text, *files])


def tells(text: str, *quantities: int) -> list[int]:
    """Which of the quantities stand in ``text`` as numbers of their own, with a thousands separator or without."""
    return [q for q in quantities if re.search(rf"(?<![\d.,])({q}|{q:,})(?![\d])", text)]


# ── what counts as the owner's, and holds nothing back ───────────────────
def test_a_recorded_holding_is_counted_and_holds_nothing_back(make_context, caplog):
    broker = account(bull_market(DRIFTS), OWNED)
    ctx = ready(make_context, broker, on_record((OWN, "OWNED"), (N, "")))
    with caplog.at_level(logging.DEBUG, logger=LOG):
        run(ctx)
    assert sent(broker) == UNHINDERED
    got = entry(ctx)
    assert (got["causes"], got["buys_held_back"], got["broker_only"]) == ([], False, 0)
    assert (got["outside"], got["outside_gone"], got["holdings_claimed"]) == (1, 1, 0)
    assert "1 holding(s) of the account are on record as the owner's own" in caplog.text
    assert "1 holding(s) on record as the owner's own are no longer in the account" in caplog.text
    said = left_by(ctx, caplog)
    assert not [word for word in ("OWNED", "INE999", "FAKE01") if word in said] and not tells(said, 4_321)


@pytest.mark.parametrize(
    "row, record, broker_only",
    [
        (OWNED, None, 1),  # no record: as before
        (OWNED, on_record(), 1),  # nor does an empty one say anything of it
        (OWNED, on_record((N, "OWNED")), 1),  # by its ISIN alone: a share whose ISIN changed is confirmed again
        (held("OWNED", 4_321), on_record((OWN, "OWNED")), 1),  # a row without an ISIN is always this kind
        (held("540000", 4_321, isin=OWN, exchange="BSE"), on_record((OWN, "OWNED")), 0),  # whatever the exchange
        (held("OWNED", 0, isin=N), None, 0),  # and a row without a share is no holding
    ],
)
def test_what_neither_the_ledger_nor_the_record_has_still_holds_back_the_buys(
    make_context, caplog, row, record, broker_only
):
    broker = account(bull_market(DRIFTS), row)
    ctx = ready(make_context, broker, record)
    with caplog.at_level(logging.DEBUG, logger=LOG):
        run(ctx)
    assert entry(ctx)["broker_only"] == broker_only
    assert entry(ctx)["causes"] == (["broker_only"] if broker_only else [])
    assert sent(broker) == ([("EEE", "SELL"), ("BBB", "SELL")] if broker_only else UNHINDERED)
    assert "OWNED" not in left_by(ctx, caplog)


# ── no position in what the account holds already ────────────────────────
@pytest.mark.parametrize("mode", ["warn", "block_buys"])
@pytest.mark.parametrize(
    "row",
    [
        held("CCC", 4_321, isin=C),
        held("CCC-BE", 4_321, isin=C),
        held("CCC", 4_321),  # by its symbol, where the row has no ISIN
        held("CCC", 4_321, isin=N),  # and where it has another: its ISIN has changed
        held("540001", 4_321, isin=C, exchange="BSE"),
        held("CCC", 0, isin=C),  # whatever the quantity: sold today, and still a row
    ],
)
def test_a_stock_the_account_holds_is_not_bought_and_the_step_goes_on_down_the_ranking(make_context, caplog, row, mode):
    broker = account(bull_market(DRIFTS), row)
    ctx = ready(make_context, broker, None, cut_off_pct=0.8, reconcile=mode)  # no record is needed for this
    with caplog.at_level(logging.DEBUG, logger=LOG):
        run(ctx)
    got = decisions(ctx, "candidates")
    if mode == "block_buys" and row.owned:
        assert (got["CCC"], got["DDD"]) == ("SKIP:reconcile", "SKIP:reconcile")  # the step's own reason comes first
    else:
        assert (got["CCC"], got["DDD"]) == ("SKIP:outside_portfolio", "BUY")
    assert "CCC" not in dict(sent(broker))
    assert not tells(left_by(ctx, caplog), 4_321)
    assert not [m for m in caplog.messages if "CCC" in m and not m.startswith("Top ")]  # its row in the table says it


@pytest.mark.parametrize("record", [on_record((C, "CCC")), on_record((C, "")), on_record((N, "CCC"))])
def test_a_recorded_stock_is_not_bought_whatever_the_account_says_of_it_today(make_context, record):
    for rows in ([], [held("CCC", 4_321, isin=C)]):
        broker = account(bull_market(DRIFTS), *rows)
        ctx = ready(make_context, broker, record, cut_off_pct=0.8, reconcile="warn")
        run(ctx)
        assert decisions(ctx, "candidates")["CCC"] == "SKIP:outside_portfolio" and "CCC" not in dict(sent(broker))
        assert decisions(ctx, "candidates")["DDD"] == "BUY"


NO_ISIN_FOR_CCC = {sym: listing for sym, listing in LISTINGS.items() if sym != "CCC"}


@pytest.mark.parametrize(
    "row, record, decision",
    [
        (held("OWNED", 5), None, "BUY"),  # two NSE symbols, today: two securities
        (held("OWNED", 5, isin=OWN), None, "BUY"),
        (held("540000", 5, isin=OWN, exchange="BSE"), None, "SKIP:no_isin"),  # nothing says it is not CCC
        (None, on_record((OWN, "OWNED")), "SKIP:no_isin"),  # the symbol on record may have changed since
        (None, on_record(), "BUY"),
        (None, None, "BUY"),
    ],
)
def test_a_name_without_an_isin_is_bought_only_where_a_symbol_of_today_tells_it_apart(
    make_context, row, record, decision
):
    positions: dict[str, int] = {}
    broker = account(bull_market(DRIFTS), *([] if row is None else [row]), positions=positions)
    ctx = ready(make_context, broker, record, positions, NO_ISIN_FOR_CCC, reconcile="warn")
    run(ctx)
    assert decisions(ctx, "candidates")["CCC"] == decision
    assert decisions(ctx, "candidates")["AAA"] == "BUY"  # which has one


def test_a_row_under_bse_without_an_isin_keeps_every_new_name_out(make_context):
    broker = account(bull_market(DRIFTS), held("540000", 5, exchange="BSE"))
    ctx = ready(make_context, broker, None, cut_off_pct=0.8, reconcile="warn")
    run(ctx)
    assert (decisions(ctx, "candidates")["CCC"], decisions(ctx, "candidates")["DDD"]) == ("SKIP:no_isin",) * 2
    assert sent(broker) == [("EEE", "SELL"), ("BBB", "SELL"), ("AAA", "BUY")]  # what the ledger has goes on


# ── the ledger's holdings: neither sold nor increased unless known not to be the owner's ──
CONFLICT, UNRESOLVED = "SKIP:ownership_conflict", "SKIP:ownership_unresolved"


def swapped(**isins: str) -> dict[str, Listing]:
    """NSE's list with these ISINs for its own; an empty one is a name the list has no ISIN for."""
    return LISTINGS | {sym: Listing(isin, "EQ") for sym, isin in isins.items()}


def with_isin(broker: FakeBroker, symbol: str, isin: str) -> FakeBroker:
    """The account with another ISIN, or none, in the broker's row of ``symbol``."""
    rows = broker.account_holdings
    return broker.set_account([replace(r, isin=isin) if r.tradingsymbol == symbol else r for r in rows])


# (the record, what the list says otherwise, the row's ISIN otherwise, what the holding reads)
CLAIMS = {
    "by its ISIN on the list": (lambda s: on_record((LISTINGS[s].isin, "")), {}, None, CONFLICT),
    "by its symbol": (lambda s: on_record((N, s)), {}, None, CONFLICT),
    "by the row's ISIN": (lambda s: on_record((N, "")), {}, N, CONFLICT),
    "by the row's ISIN alone": (lambda s: on_record((N, "")), "", N, CONFLICT),
    "two ISINs that differ": (lambda s: on_record((OWN, "OWNED")), {}, N, UNRESOLVED),
    "no ISIN at all": (lambda s: on_record((OWN, "OWNED")), "", "", UNRESOLVED),
    "known not to be, by the list": (lambda s: on_record((OWN, "OWNED")), {}, "", None),
    "known not to be, by the row": (lambda s: on_record((OWN, "OWNED")), "", None, None),
}


@pytest.mark.parametrize("mode", ["off", "warn", "block_buys"])
@pytest.mark.parametrize("record, listed, row_isin, reads_as", CLAIMS.values(), ids=CLAIMS)
@pytest.mark.parametrize(
    "symbol, table, side", [("EEE", "exits", "SELL"), ("BBB", "sizing", "SELL"), ("AAA", "sizing", "BUY")]
)
def test_an_exit_a_decrease_and_a_top_up_go_only_for_what_is_known_not_to_be_the_owners(
    make_context, caplog, symbol, table, side, record, listed, row_isin, reads_as, mode
):
    broker = account(bull_market(DRIFTS))
    if row_isin is not None:
        with_isin(broker, symbol, row_isin)
    listings = LISTINGS if listed == {} else swapped(**{symbol: ""})
    ctx = ready(make_context, broker, record(symbol), None, listings, reconcile=mode)
    with caplog.at_level(logging.DEBUG, logger=LOG):
        run(ctx)

    got = decisions(ctx, table)[symbol]
    held_back = mode == "block_buys" and side == "BUY" and entry(ctx)["buys_held_back"]
    if reads_as is None:
        assert got == ("SKIP:reconcile" if held_back else side) and ((symbol, side) in sent(broker)) is not held_back
        return
    assert got == ("SKIP:reconcile" if held_back else reads_as)  # a step's own reason comes before it
    assert symbol not in dict(sent(broker)) and read_portfolio(ctx.settings.out_file)[symbol] == POSITIONS[symbol]
    assert {("EEE", "SELL"), ("BBB", "SELL")} - {(symbol, side)} <= set(sent(broker))  # every other holding is traded
    if not held_back:
        reason = reads_as.removeprefix("SKIP:")
        assert f"{symbol}: no {side} is sent ({reason})" in caplog.text
    if mode != "off":
        assert reads_as.removeprefix("SKIP:") in entry(ctx)["causes"]
        assert entry(ctx)["buys_held_back"] is (mode == "block_buys")


def test_an_empty_record_asks_nothing_of_the_ledgers_holdings(make_context):
    broker = account(bull_market(DRIFTS))
    ctx = ready(make_context, broker, on_record(), None, {}, reconcile="warn")  # no list, and so no ISIN for any
    run(ctx)
    assert {("EEE", "SELL"), ("BBB", "SELL"), ("AAA", "BUY")} <= set(sent(broker))


def test_a_holding_in_conflict_is_no_cause_of_an_exit_that_never_was(make_context, caplog):
    """The quantities have no say in it, and nor has whether the run would have traded it: it is a cause."""
    positions = {"AAA": 10, "CCC": 1}
    broker = account(bull_market(DRIFTS), positions=positions)  # the quantities agree
    ctx = ready(make_context, broker, on_record((A, "AAA")), positions, resize_after_days=0, trim_above_weight=1)
    with caplog.at_level(logging.DEBUG, logger=LOG):
        run(ctx)
    got = entry(ctx)
    assert (got["causes"], got["holdings_claimed"], got["holdings_compared"]) == (["ownership_conflict"], 1, 1)
    assert decisions(ctx, "candidates")["BBB"] == "SKIP:reconcile" and broker.orders == []
    rows = {row["symbol"]: row for row in read_table(ctx.artifacts.path / "reconcile.csv")}
    assert (rows["AAA"]["verdict"], rows["AAA"]["broker_qty"], rows["AAA"]["ledger_qty"]) == ("conflict", "", "10")
    assert (rows["CCC"]["verdict"], rows["CCC"]["broker_qty"]) == ("match", "1")
    assert "the ledger has it and so has the record of outside holdings" in caplog.text


def test_the_brokers_quantity_of_a_holding_that_may_be_the_owners_is_nowhere(make_context, caplog):
    positions = {"AAA": 10, "BBB": 5}
    broker = bull_market(DRIFTS)
    rows = [held("AAA", 4_321, isin=A, t1=4_321), held("BBB", 8_642, isin=N)]
    broker.set_account(rows, Funds(None, None, None, CASH))
    ctx = ready(make_context, broker, on_record((A, "AAA")), positions)
    with caplog.at_level(logging.DEBUG, logger=LOG):
        run(ctx)
    verdicts = {row["symbol"]: row["verdict"] for row in read_table(ctx.artifacts.path / "reconcile.csv")}
    assert verdicts == {"AAA": "conflict", "BBB": "unresolved"}
    # BBB's row has an ISIN that neither the ledger nor the record has: it is counted as such besides
    assert entry(ctx)["causes"] == ["broker_only", "ownership_conflict", "ownership_unresolved"]
    assert (entry(ctx)["holdings_with_t1"], entry(ctx)["holdings_differ"]) == (0, 0)
    assert not tells(left_by(ctx, caplog), 4_321, 8_642)


def test_a_withdrawal_is_not_raised_from_a_holding_in_conflict_and_it_is_not_even_priced(make_context, caplog):
    broker = account(bull_market(DRIFTS), cash=0.0)
    ctx = ready(make_context, broker, on_record((B, "BBB")), env_cashflow=-CASH - 5_000.0, reconcile="warn")
    asked: list[str] = []
    priced = pipeline.price_for

    def watching(ctx, sym, side, qty):
        asked.append(sym)
        return priced(ctx, sym, side, qty)

    with pytest.MonkeyPatch.context() as patch, caplog.at_level(logging.WARNING, logger=LOG):
        patch.setattr(pipeline, "price_for", watching)
        run(ctx)
    assert asked == ["AAA"]  # EEE went at step 7, and BBB is the worst of what is left
    assert "BBB: no SELL is sent (ownership_conflict)" in caplog.text
    assert "BBB" not in dict(sent(broker)) and ("AAA", "SELL") in sent(broker)
    assert "Could not fully raise cash for withdrawal" in caplog.text


@pytest.mark.parametrize("mode, reads_as", [("off", CONFLICT), ("warn", "SKIP:unconfirmed")])
def test_a_trim_leaves_a_holding_in_conflict_alone(make_context, mode, reads_as):
    positions = {"AAA": 400, "BBB": 400}
    broker = account(bull_market(DRIFTS), positions=positions)
    trims = {"resize_after_days": 0, "trim_above_weight": 0.15, "max_weight": 0.10}
    ctx = ready(make_context, broker, on_record((A, "AAA")), positions, reconcile=mode, **trims)
    run(ctx)
    assert decisions(ctx, "trims") == {"AAA": reads_as, "BBB": "SELL"}
    assert [order for order in sent(broker) if order[1] == "SELL"] == [("BBB", "SELL")]


# ── the kill switch ──────────────────────────────────────────────────────
class CountedUniverse(StaticUniverse):
    asked = 0

    def symbols(self):
        self.asked += 1
        return super().symbols()


def killed(make_context, broker, record, listings=None, **overrides):
    ctx = ready(make_context, broker, record, kill_switch=True, **overrides)
    ctx.universe = CountedUniverse(MEMBERS, LISTINGS if listings is None else listings)
    return ctx


def run_json(ctx) -> dict:
    return json.loads((ctx.artifacts.path / "run.json").read_text())


@pytest.mark.parametrize("mode", ["off", "warn", "block_buys"])
def test_a_kill_switch_leaves_what_may_be_the_owners_and_says_what_it_is_worth(make_context, caplog, mode):
    broker = account(bull_market(DRIFTS), OWNED)
    ctx = killed(make_context, broker, on_record((B, "BBB")), reconcile=mode)
    with caplog.at_level(logging.WARNING, logger=LOG):
        run(ctx)
    assert sorted(sent(broker)) == [("AAA", "SELL"), ("EEE", "SELL")]
    assert "BBB: no SELL is sent (ownership_conflict): the record of outside holdings has it" in caplog.text
    assert "KILL SWITCH could not sell 1 position(s), still held: BBB x400" in caplog.text
    assert read_portfolio(ctx.settings.out_file) == {"BBB": 400}
    got = run_json(ctx)
    assert got["status"] == "completed"
    assert got["equity_after"] == pytest.approx(got["cash_after"] + 400 * broker.ltps["NSE:BBB"])
    assert ctx.universe.asked == 0  # every holding has its ISIN from the broker's row
    assert reads(broker) == (["holdings"] if mode == "off" else ["holdings", "funds"])


def test_a_kill_switch_reads_the_list_only_for_a_holding_the_rows_leave_without_an_isin(make_context, caplog):
    def account_of(isin_of_bbb: str) -> FakeBroker:
        return with_isin(account(bull_market(DRIFTS)), "BBB", isin_of_bbb)

    # the row does not say, and the list does: it is not the owner's
    broker = account_of("")
    ctx = killed(make_context, broker, on_record((OWN, "OWNED")))
    run(ctx)
    assert ctx.universe.asked == 1 and sorted(dict(sent(broker))) == ["AAA", "BBB", "EEE"]
    # nor does the list: it stays
    broker = account_of("")
    ctx = killed(make_context, broker, on_record((OWN, "OWNED")), swapped(BBB=""))
    run(ctx)
    assert ctx.universe.asked == 1 and sorted(dict(sent(broker))) == ["AAA", "EEE"]
    # without an entry there is nothing to tell a holding from, with a record or without one
    for record in (on_record(), None):
        broker = account_of("")
        ctx = killed(make_context, broker, record, {})
        if record is None:
            Path(ctx.settings.outside_holdings_file).unlink()
        run(ctx)
        assert ctx.universe.asked == 0 and sorted(dict(sent(broker))) == ["AAA", "BBB", "EEE"]


def test_a_kill_switch_whose_reads_all_fail_sells_nothing_it_cannot_tell_and_still_ends(make_context, caplog):
    class Unreachable(StaticUniverse):
        def symbols(self):
            raise ConnectionError("SECRET-MARKER")

    broker = account(bull_market(DRIFTS))
    broker.account_error = BrokerError("SECRET-MARKER")
    ctx = killed(make_context, broker, on_record((OWN, "OWNED")))
    ctx.universe = Unreachable(MEMBERS, LISTINGS)
    with caplog.at_level(logging.DEBUG, logger=LOG):
        run(ctx)
    assert broker.orders == [] and run_json(ctx)["status"] == "completed"
    assert "NSE's list could not be read for the holdings' ISINs (ConnectionError)" in caplog.text
    assert "SECRET-MARKER" not in left_by(ctx, caplog)


# ── what was read, and what was not ──────────────────────────────────────
def test_with_reconcile_off_a_record_makes_one_read_of_the_holdings_and_reports_nothing(make_context, caplog):
    broker = account(bull_market(DRIFTS), held("CCC", 4_321, isin=C))
    ctx = ready(make_context, broker, on_record(), reconcile="off")  # any record, an empty one too
    with caplog.at_level(logging.DEBUG, logger=LOG):
        run(ctx)
    assert reads(broker) == ["holdings"]
    assert decisions(ctx, "candidates")["CCC"] == "SKIP:outside_portfolio"
    assert entry(ctx) == {"mode": "off", "status": "not_compared", "reason": "off"}
    assert not (ctx.artifacts.path / "reconcile.csv").exists() and not tells(left_by(ctx, caplog), 4_321)


def test_with_reconcile_off_and_no_record_nothing_is_read_and_nothing_is_refused(make_context):
    broker = account(bull_market(DRIFTS), held("CCC", 4_321, isin=C))
    ctx = ready(make_context, broker, None, reconcile="off")
    run(ctx)
    assert reads(broker) == [] and sent(broker) == UNHINDERED


@pytest.mark.parametrize("mode", ["off", "warn"])
@pytest.mark.parametrize("record", [on_record((A, "AAA")), on_record(), None], ids=["entry", "empty", "none"])
def test_a_holdings_read_that_fails_keeps_every_new_name_out_and_the_ledgers_holdings_go_by_the_list(
    make_context, caplog, mode, record
):
    broker = account(bull_market(DRIFTS))
    broker.account_error = BrokerError("SECRET-MARKER")
    ctx = ready(make_context, broker, record, reconcile=mode)
    with caplog.at_level(logging.DEBUG, logger=LOG):
        run(ctx)
    assert decisions(ctx, "candidates")["CCC"] == ("BUY" if record is None else UNRESOLVED)
    assert {("EEE", "SELL"), ("BBB", "SELL")} <= set(sent(broker))
    assert decisions(ctx, "sizing")["AAA"] == (CONFLICT if record is not None and record.entries else "BUY")
    assert "SECRET-MARKER" not in left_by(ctx, caplog)
    assert ("nothing new is bought" in caplog.text) is (record is not None)


def test_a_comparison_that_fails_leaves_the_refusals_as_they_are(make_context, monkeypatch, caplog):
    def broken(*args, **kwargs):
        raise RuntimeError("SECRET-MARKER")

    monkeypatch.setattr("stocks_on_the_move.reconcile.compare", broken)
    broker = account(bull_market(DRIFTS), held("CCC", 4_321, isin=C))
    ctx = ready(make_context, broker, on_record((E, "EEE")), reconcile="warn")
    with caplog.at_level(logging.DEBUG, logger=LOG):
        run(ctx)
    assert entry(ctx)["status"] == "failed"
    assert (
        decisions(ctx, "exits")["EEE"] == CONFLICT and decisions(ctx, "candidates")["CCC"] == "SKIP:outside_portfolio"
    )
    assert sent(broker) == [("BBB", "SELL"), ("AAA", "BUY")]


@pytest.mark.parametrize(
    "record, moved_and_sold",
    [(on_record((OWN, "OWNED")), True), (on_record((X, "")), False), (on_record((N, "XYZ")), False)],
)
def test_a_moved_holding_is_asked_again_under_the_symbol_its_order_goes_out_under(make_context, record, moved_and_sold):
    broker = bull_market(DRIFTS)
    broker.add_equity("XYZ-BE", 900, trending_closes(260, daily=-0.003), end=LAST_SESSION)
    last = broker.ltps["NSE:XYZ-BE"]
    broker.quotes["NSE:XYZ-BE"] = Quote(last_price=last, best_bid=last, best_ask=last)
    broker.set_account([held("XYZ-BE", 10, isin=X)], Funds(None, None, None, CASH))
    ctx = ready(make_context, broker, record, {"XYZ": 10})
    run(ctx)
    assert entry(ctx)["moved"] == [{"from": ["XYZ"], "to": "XYZ-BE", "quantity": 10}]
    assert decisions(ctx, "exits")["XYZ-BE"] == ("SELL" if moved_and_sold else CONFLICT)
    assert (("XYZ-BE", "SELL") in sent(broker)) is moved_and_sold
    assert entry(ctx)["causes"] == ([] if moved_and_sold else ["ownership_conflict"])


# ── which runs ───────────────────────────────────────────────────────────
def test_a_plan_decides_as_the_run_would_and_writes_nothing_of_the_account(make_context):
    broker = account(bull_market(DRIFTS), held("CCC", 4_321, isin=C))
    ctx = ready(make_context, broker, on_record((C, "CCC"), (B, "BBB")), reconcile="warn", plan_only=True)
    before = Path(ctx.settings.outside_holdings_file).read_bytes()
    run(ctx)
    assert (
        decisions(ctx, "candidates")["CCC"] == "SKIP:outside_portfolio" and decisions(ctx, "sizing")["BBB"] == CONFLICT
    )
    assert broker.orders == [] and Path(ctx.settings.outside_holdings_file).read_bytes() == before
    assert not Path(ctx.settings.out_file).exists()


def test_a_paper_run_and_a_replay_go_by_no_record_and_no_holding(make_context, tmp_path):
    broker = account(bull_market(DRIFTS), held("CCC", 4_321, isin=C))
    ctx = ready(make_context, broker, on_record((C, "CCC"), (B, "BBB")), allow_kite_execution=False)
    ctx.paper = True
    run(ctx)
    assert sent(broker) == UNHINDERED and reads(broker) == [] and ctx.ownership is None
    replay = bt._sim_settings(ctx.settings, tmp_path / "replay", CASH)
    assert not replay.allow_kite_execution


def test_no_run_writes_the_record(make_context):
    for overrides in ({}, {"kill_switch": True}, {"plan_only": True}, {"allow_kite_execution": False}):
        broker = account(bull_market(DRIFTS), OWNED)
        ctx = ready(make_context, broker, on_record((OWN, "OWNED"), (N, "")), **overrides)
        path = Path(ctx.settings.outside_holdings_file)
        before = (path.read_bytes(), path.stat().st_ino)
        run(ctx)
        assert (path.read_bytes(), path.stat().st_ino) == before


# ── the pure parts ───────────────────────────────────────────────────────
def test_a_symbol_is_a_shares_only_in_eq_be_and_bz():
    assert [share_symbol(s) for s in ("XYZ", "XYZ-BE", "XYZ-BZ", "BAJAJ-AUTO")] == ["XYZ", "XYZ", "XYZ", "BAJAJ-AUTO"]
    assert [share_symbol(s) for s in ("XYZ-N1", "XYZ-RE", "XYZ-SM", "XYZ-GS")] == [""] * 4


def test_a_companys_bond_in_the_account_does_not_make_its_share_the_owners():
    bond = held("CCC-N1", 5, isin="INE000007016")
    assert Ownership(None, (bond,), LISTINGS).of_new("CCC") is None  # two ISINs
    assert (
        Ownership(None, (bond,), {}).of_new("CCC") == "outside_portfolio"
    )  # and without them its symbol is all there is
    recorded = on_record(("INE000007016", ""))
    assert Ownership(recorded, (bond, held("CCC", 5, isin=C)), LISTINGS).of_holding("CCC") is None


def test_two_rows_of_one_symbol_that_name_two_isins_leave_a_holding_unresolved():
    rows = (held("AAA", 5, isin=A), held("AAA", 5, isin=N))
    assert Ownership(on_record((OWN, "")), rows, {}).of_holding("AAA") == "ownership_unresolved"
    assert Ownership(on_record((OWN, "")), rows[:1], {}).of_holding("AAA") is None
    assert Ownership(on_record((OWN, "")), (held("AAA", 5, isin=N, exchange="BSE"),), {}).of_holding("AAA") is not None


def test_a_repr_shows_nothing_of_the_account():
    assert repr(Ownership(on_record((OWN, "OWNED")), (OWNED,), LISTINGS)) == "Ownership()"


def test_a_holding_counted_with_one_that_is_claimed_is_not_compared_either():
    rows = [held("AAA", 20, isin=A), OWNED, held("OTHER", 1, isin=N)]
    result = compare(
        {"AAA": 10, "AAA-BE": 10, "BBB": 5},
        rows,
        LISTINGS,
        recorded=[OWN, "GONE"],
        claims={"AAA-BE": "ownership_conflict"},
    )
    assert {row.symbol: (row.verdict, row.broker_qty) for row in result.rows} == {
        "AAA": ("conflict", None),
        "AAA-BE": ("conflict", None),
        "BBB": ("absent", None),
    }
    assert (result.broker_only, result.outside, result.outside_gone) == (1, 1, 1)
    assert [row.symbol for row in result.compared] == ["BBB"]


def test_a_claim_outranks_a_trade_of_the_day_and_the_graver_claim_the_other():
    both = {"AAA": "ownership_unresolved", "AAA-BE": "ownership_conflict"}
    result = compare({"AAA": 1, "AAA-BE": 1}, [held("AAA", 2, isin=A)], LISTINGS, {"AAA": {"BUY"}}, claims=both)
    assert [row.verdict for row in result.rows] == ["conflict", "conflict"] and result.traded_today == []


# ── what the review of the code found ────────────────────────────────────
def test_a_holding_in_one_series_is_known_by_the_brokers_row_in_another(make_context):
    """The ledger has XYZ-BE and the broker XYZ, with an ISIN on record that the list no longer gives it."""
    for overrides in ({"kill_switch": True}, {"reconcile": "off"}, {"reconcile": "warn"}, {}):
        broker = bull_market(DRIFTS)
        broker.add_equity("XYZ-BE", 900, trending_closes(260, daily=-0.003), end=LAST_SESSION)
        broker.set_account([held("XYZ", 10, isin=OWN)], Funds(None, None, None, CASH))
        ctx = ready(make_context, broker, on_record((OWN, "")), {"XYZ-BE": 10}, **overrides)
        run(ctx)
        assert ("XYZ-BE", "SELL") not in sent(broker), overrides
        assert read_portfolio(ctx.settings.out_file)["XYZ-BE"] == 10
    assert Ownership(on_record((OWN, "")), (held("XYZ-N1", 1, isin=OWN),), LISTINGS).of_holding("XYZ") is None


def test_a_holding_is_known_by_every_symbol_its_isin_goes_by():
    """The list still has XYZ, the broker has its ISIN under NEWXYZ, and that is the symbol on record."""
    own = Ownership(on_record((OWN, "NEWXYZ")), (held("NEWXYZ-BE", 5, isin=X),), LISTINGS)
    assert own.known_as("xyz") == ({X}, {"XYZ", "NEWXYZ"}) and own.of_holding("XYZ") == "ownership_conflict"
    assert own.of_holding("AAA") is None


def test_a_buy_is_refused_by_the_same_evidence_as_a_sale():
    """NSE lists OLD and NEW under one ISIN, and the broker and the record know OLD by another."""
    listings = LISTINGS | {"OLD": Listing(X, "EQ"), "NEW": Listing(X, "EQ")}
    for rows, record in (((held("OLD", 5, isin=OWN),), (OWN, "")), ((), (OWN, "OLD"))):
        own = Ownership(on_record(record), rows, listings)
        assert own.refusal("NEW", "SELL", ["NEW"]) == "ownership_conflict"
        assert own.refusal("NEW", "BUY", []) == "outside_portfolio"
        assert own.refusal("AAA", "BUY", []) is None
    # and by a row without an ISIN, under the symbol the security had
    own = Ownership(None, (held("OLD-BE", 5),), listings)
    assert own.refusal("NEW", "BUY", []) == "outside_portfolio" and own.refusal("AAA", "BUY", []) is None


def test_a_sale_is_asked_about_as_a_holding_and_a_buy_by_whether_the_ledger_has_the_stock():
    own = Ownership(on_record((OWN, "")), (held("AAA", 5, isin=A),), LISTINGS)
    assert own.refusal("AAA", "SELL", []) is None and own.refusal("AAA", "BUY", ["AAA"]) is None
    assert own.refusal("AAA", "BUY", []) == "outside_portfolio"


def test_a_holding_in_a_series_nses_list_is_not_asked_for_is_known_by_its_own_row():
    for isin, refusal in ((X, None), (OWN, "ownership_conflict"), ("", "ownership_unresolved")):
        own = Ownership(on_record((OWN, "")), (held("XYZ-SM", 5, isin=isin),), LISTINGS)
        assert own.of_holding("XYZ-SM") == refusal


@pytest.mark.parametrize("mode", ["off", "warn", "block_buys"])
def test_what_speaks_against_one_holding_speaks_against_every_one_of_the_same_security(make_context, mode):
    """The list gives BBB and EEE one ISIN, and the broker's row of EEE has the one on record."""
    broker = with_isin(account(bull_market(DRIFTS)), "EEE", OWN)
    ctx = ready(make_context, broker, on_record((OWN, "")), None, swapped(EEE=B), reconcile=mode)
    run(ctx)
    assert (decisions(ctx, "exits")["EEE"], decisions(ctx, "sizing")["BBB"]) == (CONFLICT, CONFLICT)
    assert not {"BBB", "EEE"} & set(dict(sent(broker)))
    if mode != "off":
        rows = {row["symbol"]: row["verdict"] for row in read_table(ctx.artifacts.path / "reconcile.csv")}
        assert rows == {"AAA": "match", "BBB": "conflict", "EEE": "conflict"}


NO_ISINS = ["N/A", "-", "INE0000000", "ine", "0"]


@pytest.mark.parametrize("no_isin", NO_ISINS)
def test_a_kill_switch_asks_the_list_where_what_the_row_has_is_no_isin(make_context, no_isin):
    broker = with_isin(account(bull_market(DRIFTS)), "BBB", no_isin)
    ctx = killed(make_context, broker, on_record((B, "")))
    run(ctx)
    assert ctx.universe.asked == 1 and sorted(dict(sent(broker))) == ["AAA", "EEE"]


@pytest.mark.parametrize("no_isin", NO_ISINS)
def test_what_has_not_the_form_of_an_isin_tells_nothing_apart_and_makes_no_two_the_same(make_context, caplog, no_isin):
    broker = account(bull_market(DRIFTS), held("540000", 4_321, isin=no_isin, exchange="BSE"), positions={})
    ctx = ready(make_context, broker, None, {}, swapped(CCC=no_isin), reconcile="warn")
    with caplog.at_level(logging.DEBUG, logger=LOG):
        run(ctx)
    assert decisions(ctx, "candidates")["CCC"] == "SKIP:no_isin" and broker.orders == []
    # the ledger's holding and the owner's row have the same that is none: the one is not taken for the other
    broker = account(bull_market(DRIFTS), held("540000", 4_321, isin=no_isin, exchange="BSE"), positions={})
    ctx = ready(make_context, broker, None, {"DDD": 1}, swapped(DDD=no_isin), reconcile="warn")
    with caplog.at_level(logging.DEBUG, logger=LOG):
        run(ctx)
    (row,) = read_table(ctx.artifacts.path / "reconcile.csv")
    assert (row["verdict"], row["broker_qty"]) == ("absent", "") and not tells(left_by(ctx, caplog), 4_321)


class Unsteady(StaticUniverse):
    """A list that answers only the ``good`` time it is asked for its ISINs."""

    def __init__(self, good: int) -> None:
        super().__init__(MEMBERS, LISTINGS)
        self.good, self.asked = good, 0

    def listings(self):
        self.asked += 1
        if self.asked != self.good:
            raise ConnectionError("SECRET-MARKER")
        return super().listings()


@pytest.mark.parametrize("good, status", [(1, "compared"), (2, "failed")])
def test_the_list_is_asked_once_and_the_refusals_and_the_comparison_go_by_the_same(make_context, caplog, good, status):
    broker = bull_market(DRIFTS)
    rows = [held("BBB", 400, isin=N), held("540002", 4_321, isin=B, exchange="BSE")]
    broker.set_account(rows, Funds(None, None, None, CASH))
    ctx = ready(make_context, broker, on_record((B, "")), {"BBB": 400}, reconcile="warn")
    ctx.universe = Unsteady(good)
    with caplog.at_level(logging.DEBUG, logger=LOG):
        run(ctx)
    assert ctx.universe.asked == 1 and entry(ctx)["status"] == status
    assert not tells(left_by(ctx, caplog), 4_321) and "SECRET-MARKER" not in left_by(ctx, caplog)
    if status == "failed":
        assert entry(ctx)["causes"] == ["read_failed"] and entry(ctx)["failed"] == ["comparison"]
    else:
        assert decisions(ctx, "sizing")["BBB"] == CONFLICT and "BBB" not in dict(sent(broker))


def test_a_context_whose_orders_could_leave_and_that_has_not_looked_sends_none(make_context, caplog):
    for overrides in ({}, {"plan_only": True}, {"reconcile": "off"}):
        broker = account(bull_market(DRIFTS))
        ctx = ready(make_context, broker, None, **overrides)
        ctx.portfolio.positions, ctx.portfolio.cash = {"AAA": 10}, CASH
        assert safe_sell(ctx, "AAA", 10) is None and safe_buy(ctx, "CCC", 1) is None and safe_buy(ctx, "AAA", 1) is None
        assert set(ctx.portfolio.refusals.values()) == {"ownership_unresolved"} and broker.orders == []
        ctx.ownership = Ownership(None, None, {})  # looked at, and there is no record
        assert safe_sell(ctx, "AAA", 1) is not None
    assert "whose the account's holdings are has not been looked at" in caplog.text
    paper = ready(make_context, account(bull_market(DRIFTS)), None, allow_kite_execution=False)
    paper.portfolio.positions = {"AAA": 10}
    assert safe_sell(paper, "AAA", 10) is not None


@pytest.mark.parametrize("fails", ["holdings", "comparison"])
def test_a_conflict_the_record_and_the_list_alone_show_is_in_the_report_of_a_run_that_could_not_compare(
    make_context, monkeypatch, caplog, fails
):
    def broken(*args, **kwargs):
        raise RuntimeError("SECRET-MARKER")

    broker = account(bull_market(DRIFTS))
    if fails == "holdings":
        broker.account_error = BrokerError("SECRET-MARKER")
    else:
        monkeypatch.setattr("stocks_on_the_move.reconcile.compare", broken)
    ctx = ready(make_context, broker, on_record((B, "BBB")), None, swapped(EEE=""))
    with_isin(broker, "EEE", "")
    with caplog.at_level(logging.DEBUG, logger=LOG):
        run(ctx)
    got = entry(ctx)
    assert (got["status"], got["holdings_claimed"], got["buys_held_back"]) == ("failed", 2, True)
    assert got["causes"] == ["read_failed", "ownership_conflict", "ownership_unresolved"]
    assert "RECONCILE BBB: the ledger has it and so has the record of outside holdings" in caplog.text
    assert "RECONCILE EEE: it cannot be told whether the record of outside holdings has it" in caplog.text
    if fails == "holdings":
        rows = read_table(ctx.artifacts.path / "reconcile.csv")
        assert [(row["symbol"], row["broker_qty"], row["verdict"]) for row in rows] == [
            ("BBB", "", "conflict"),
            ("EEE", "", "unresolved"),
        ]


def test_an_entry_is_said_to_be_gone_only_where_every_row_has_an_isin(make_context, caplog):
    broker = account(bull_market(DRIFTS), held("540000", 5, exchange="BSE"))
    ctx = ready(make_context, broker, on_record((OWN, "OWNED")), reconcile="warn")
    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)
    assert entry(ctx)["outside_gone"] is None and "no longer in the account" not in caplog.text
    assert "it cannot be told whether every holding on record as the owner's own is still in the account" in caplog.text
    # an entry that is there is there, whatever the other rows are
    assert compare({}, [OWNED, held("540000", 5, exchange="BSE")], {}, recorded=[OWN]).outside_gone == 0
