"""Tests for the holding no quote came back for (ADR-042): valued at its last close from step 9 on."""

from __future__ import annotations

import csv
import json
import logging
from datetime import timedelta
from pathlib import Path

import pytest

from fakes import LAST_SESSION, FakeBroker, make_candles, trending_closes
from stocks_on_the_move import backtest as bt
from stocks_on_the_move.broker import Instrument
from stocks_on_the_move.context import build_token_cache
from stocks_on_the_move.execution import live_value
from stocks_on_the_move.ledger import init_cash_balance, write_portfolio
from stocks_on_the_move.pipeline import gather_snapshots, run, size_for
from stocks_on_the_move.universe import StaticUniverse
from test_backtest import RUN_DAY, candles_frame, tiny_replay

LOG = "stocks_on_the_move"
NIFTY = Instrument(256265, "NIFTY 50", "NSE", "INDICES", "EQ")
DRIFTS = {"AAA": 0.004, "BBB": 0.003, "CCC": 0.002, "DDD": 0.001, "EEE": 0.0005}
CASH = 100_000.0  # the ledger's cash in these tests: the starting cash, with no row in either ledger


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


def meta(ctx) -> dict:
    return json.loads((ctx.artifacts.path / "run.json").read_text())


def gathered(make_context, broker: FakeBroker, positions: dict[str, int]):
    """A context with its cash, tokens and every holding's snapshot, as a run has them from step 9 on."""
    ctx = make_context(broker)
    init_cash_balance(ctx)
    build_token_cache(ctx)
    ctx.portfolio.positions = dict(positions)
    gather_snapshots(ctx, broker.instruments("NSE"))
    return ctx


def unpriced_warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "No live price" in r.message]


# ── the valuation ────────────────────────────────────────────────────────
def test_a_holding_without_a_quote_is_valued_at_its_last_close_and_said_once(make_context, caplog):
    broker = bull_market(DRIFTS)
    last = broker.ltps.pop("NSE:AAA")  # its last close; from here no quote comes back for it
    ctx = gathered(make_context, broker, {"AAA": 10, "BBB": 5})
    quoted = 5 * broker.ltps["NSE:BBB"]

    assert live_value(ctx) == pytest.approx(quoted)  # the opening figure's way: it counts for nothing
    with caplog.at_level(logging.INFO, logger=LOG):
        assert live_value(ctx, last_close=True) == pytest.approx(quoted + 10 * last)
        assert live_value(ctx, last_close=True) == pytest.approx(quoted + 10 * last)

    assert ctx.snapshots["AAA"].last == last
    assert ctx.portfolio.unpriced == {"AAA": last}
    assert unpriced_warnings(caplog) == [f"No live price for AAA: valued at its last close, {last:.2f}"]  # once


def test_a_quote_that_came_back_stands_nought_included(make_context, caplog):
    broker = bull_market(DRIFTS)
    broker.ltps["NSE:AAA"] = 0.0  # a replay writes a holding down so; its broker says what the price is
    ctx = gathered(make_context, broker, {"AAA": 10, "BBB": 5})

    with caplog.at_level(logging.INFO, logger=LOG):
        assert live_value(ctx, last_close=True) == pytest.approx(5 * broker.ltps["NSE:BBB"])

    assert ctx.snapshots["AAA"].last > 0  # there was a close to fall back on, and it was not used
    assert ctx.portfolio.unpriced == {} and unpriced_warnings(caplog) == []


def test_with_no_close_either_the_holding_counts_for_nothing_and_is_named(make_context, caplog):
    broker = bull_market(DRIFTS)
    ctx = gathered(make_context, broker, {"GHOST": 10, "BBB": 5})  # GHOST: no instrument, so no candles and no quote

    with caplog.at_level(logging.INFO, logger=LOG):
        assert live_value(ctx, last_close=True) == pytest.approx(5 * broker.ltps["NSE:BBB"])

    assert ctx.portfolio.unpriced == {"GHOST": None}
    assert unpriced_warnings(caplog) == ["No live price for GHOST and no close to value it at: it counts for nothing"]


# ── the run ──────────────────────────────────────────────────────────────
def a_run(make_context, account: Path, *, quote_for_aaa: bool):
    """One paper run over an account of its own under ``account``: its ledgers, its state, its run directory."""
    broker = bull_market(DRIFTS)
    last = broker.ltps["NSE:AAA"]
    if not quote_for_aaa:
        del broker.ltps["NSE:AAA"]
    account.mkdir()
    ctx = make_context(
        broker,
        cut_off_pct=0.8,  # the top four of five: AAA and BBB are held, CCC and DDD are there to be bought
        artifacts=True,
        runs_dir=account / "runs",
        portfolio_file=str(account / "current_portfolio.csv"),
        out_file=str(account / "next_portfolio.csv"),
        cash_ledger_file=str(account / "cash_ledger.csv"),
        trades_ledger_file=str(account / "trades_ledger.csv"),
        state_file=str(account / "strategy_state.json"),
    )
    ctx.universe = StaticUniverse(DRIFTS)
    write_portfolio(ctx.settings.portfolio_file, {"AAA": 300, "BBB": 5})  # AAA is most of the account
    run(ctx)
    return ctx, broker, last


def test_a_run_sizes_on_the_whole_account_when_a_holding_has_no_quote(make_context, caplog, tmp_path):
    with caplog.at_level(logging.INFO, logger=LOG):
        ctx, broker, last = a_run(make_context, tmp_path / "unquoted", quote_for_aaa=False)
    priced, _, _ = a_run(make_context, tmp_path / "quoted", quote_for_aaa=True)

    # step 9 cut every size from the same account it would have with the quote: cash and both holdings
    account = CASH + 300 * last + 5 * broker.ltps["NSE:BBB"]
    sizing = {row["symbol"]: row for row in read_table(ctx.artifacts.path / "sizing.csv")}
    with_quote = {row["symbol"]: row for row in read_table(priced.artifacts.path / "sizing.csv")}
    for symbol in ("AAA", "BBB"):
        assert int(sizing[symbol]["target_qty"]) == size_for(ctx, symbol, account).target_qty, symbol
        assert sizing[symbol]["target_qty"] == with_quote[symbol]["target_qty"], symbol  # the sizes did not move
    # and not from the account without it, which is what a missing quote used to leave
    shrunk = CASH + 5 * broker.ltps["NSE:BBB"]
    assert size_for(ctx, "BBB", shrunk).target_qty < int(sizing["BBB"]["target_qty"])

    # steps 10 and 11 size the new positions on the whole account too: the first on what step 9 left, the
    # second on what the first one's fill left
    trades = read_table(ctx.artifacts.path / "trades.csv")
    assert [(row["side"], row["symbol"]) for row in trades] == [("BUY", "BBB"), ("BUY", "CCC"), ("BUY", "DDD")]
    price = {symbol: last if symbol == "AAA" else broker.ltps[f"NSE:{symbol}"] for symbol in DRIFTS}
    cash, holding = CASH + float(trades[0]["cash_delta"]), {"AAA": 300, "BBB": 5 + int(trades[0]["qty"])}
    candidates = {row["symbol"]: row for row in read_table(ctx.artifacts.path / "candidates.csv")}
    for bought in trades[1:]:
        account = cash + sum(qty * price[symbol] for symbol, qty in holding.items())
        symbol = bought["symbol"]
        assert int(candidates[symbol]["target_qty"]) == size_for(ctx, symbol, account).target_qty, symbol
        without_aaa = size_for(ctx, symbol, account - 300 * last).target_qty
        assert without_aaa < int(candidates[symbol]["target_qty"]), symbol
        cash, holding[symbol] = cash + float(bought["cash_delta"]), int(bought["qty"])

    # an order still needs a live price: the holding itself is left where it is
    assert sizing["AAA"]["action"] == "SKIP:no_price" and ctx.portfolio.positions["AAA"] == 300
    assert not [o for o in broker.orders if o.symbol == "AAA"]

    got = meta(ctx)
    assert got["unpriced"] == {"AAA": last}
    assert got["equity_before"] == pytest.approx(CASH + 5 * broker.ltps["NSE:BBB"])  # step 3's figure, as it was
    held = ctx.portfolio.positions
    after = ctx.portfolio.cash + sum(q * (last if s == "AAA" else broker.ltps[f"NSE:{s}"]) for s, q in held.items())
    assert got["equity_after"] == pytest.approx(after)  # the closing figure counts it
    assert unpriced_warnings(caplog) == [f"No live price for AAA: valued at its last close, {last:.2f}"]
    assert meta(priced)["unpriced"] == {}  # a run with every quote says so


def test_a_kill_switch_run_values_nothing_by_a_last_close(make_context):
    broker = FakeBroker(ltp={"NSE:BBB": 50.0})
    ctx = make_context(broker, kill_switch=True, artifacts=True)
    write_portfolio(ctx.settings.portfolio_file, {"AAA": 10, "BBB": 4})

    run(ctx)

    assert "unpriced" not in meta(ctx) and ctx.portfolio.unpriced == {}
    assert ctx.portfolio.positions == {"AAA": 10}  # no price, no order: it stays, as before


# ── a replay ─────────────────────────────────────────────────────────────
def test_a_replays_quote_stands_so_the_rule_has_nothing_to_act_on(make_context):
    quiet = [(50.0, 50.5, 49.5, 50.0, 1_000_000)] * 30
    frames = {"GAP": candles_frame(quiet, end=RUN_DAY - timedelta(days=1)), "DOWN": candles_frame(quiet, end=RUN_DAY)}
    ctx, broker = tiny_replay(make_context, frames)
    ctx.portfolio.positions = {"GAP": 10, "DOWN": 10}
    build_token_cache(ctx)
    gather_snapshots(ctx, broker.instruments("NSE"))
    assert ctx.snapshots["GAP"].last == 50.0 and ctx.snapshots["DOWN"].last == 50.0

    assert live_value(ctx, last_close=True) == live_value(ctx) == 1_000.0  # GAP by the broker's own last close

    candles = ctx.candles
    assert isinstance(candles, bt.ReplayCandles)
    written_down = bt.ReplayBroker(
        broker.instruments("NSE"), candles, bt.DEFAULT_CONVENTIONS.fill, written_down={1: 0.0}
    )  # GAP did not trade today and the replay has written it down to nought
    written_down.as_of = RUN_DAY
    ctx.broker = written_down
    assert written_down.ltp(["NSE:GAP"]) == {"NSE:GAP": 0.0}
    assert live_value(ctx, last_close=True) == live_value(ctx) == 500.0  # nought stands: no close is put in its place
    assert ctx.portfolio.unpriced == {}
