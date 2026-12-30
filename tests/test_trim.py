"""Tests for the trim: a holding that is too much of the account is sold down (ADR-043).

What it sells and what it leaves alone, step by step and in whole runs; the
sale that filled and was never booked; and what the settings accept of
``RESIZE_AFTER_DAYS``, ``TRIM_ABOVE_WEIGHT`` and ``MAX_WEIGHT`` together.
"""

from __future__ import annotations

import json
import logging
import math
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from fakes import EVEN_WEEK_WEDNESDAY, LAST_SESSION, FakeBroker, make_candles, trending_closes
from stocks_on_the_move import backtest as bt
from stocks_on_the_move import execution, pipeline, reconcile
from stocks_on_the_move.broker import BrokerError
from stocks_on_the_move.context import TradeIntent, build_token_cache
from stocks_on_the_move.ledger import init_cash_balance, read_portfolio, save_state
from stocks_on_the_move.params import StrategyParams
from stocks_on_the_move.pipeline import gather_snapshots, resize_positions, run, trim_positions
from stocks_on_the_move.reporting import TRIM_COLUMNS
from stocks_on_the_move.settings import Settings, SettingsError
from stocks_on_the_move.universe import Listing, StaticUniverse
from test_backtest import RUN_DAY, candles_frame, tiny_replay
from test_block_buys import CASH, agreeing, earlier_run, live_run, order_row
from test_moved_holding import MEMBERS, X, live, market
from test_reconcile import DRIFTS, LISTED, LOG, NIFTY, A, bull_market, entry, held, read_table, todays_ledger

TRIMMING: dict[str, Any] = {
    "resize_after_days": 0,
    "trim_above_weight": 0.15,
}  # no size rebalance, and the line that was tried


def step(make_context, prices: dict[str, float], positions: dict[str, int], cash: float, **settings):
    """A context at the end of step 9: the quotes, the holdings and the cash as a test gives them."""
    broker = FakeBroker(ltp={f"NSE:{sym}": price for sym, price in prices.items()})
    ctx = make_context(broker, artifacts=True, **(TRIMMING | settings))
    init_cash_balance(ctx)
    ctx.portfolio.positions = dict(positions)
    ctx.portfolio.cash = cash
    return ctx


def trims(ctx) -> dict[str, dict]:
    return {row["symbol"]: row for row in read_table(ctx.artifacts.path / "trims.csv")}


def actions(ctx) -> dict[str, str]:
    return {sym: row["action"] for sym, row in trims(ctx).items()}


def sold(ctx) -> dict[str, int]:
    """What was asked for by a trim, by stock."""
    return {intent.symbol: intent.quantity for intent, _ in ctx.portfolio.intents if intent.reason == "trim"}


def trim_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "TRIM" in r.message]


# ── what it sells ────────────────────────────────────────────────────────
def test_a_holding_above_the_line_is_sold_down_to_the_cap_and_one_at_it_is_left(make_context):
    held_now = {"OVER": 160, "UNDER": 140, "AT": 150}  # 16%, 14% and 15% of Rs 1,00,000
    ctx = step(make_context, dict.fromkeys(held_now, 100.0), held_now, 55_000.0)

    trim_positions(ctx)

    assert ctx.portfolio.positions == {"OVER": 100, "UNDER": 140, "AT": 150}
    assert [(t["symbol"], t["side"], t["qty"]) for t in ctx.portfolio.trades] == [("OVER", "SELL", 60)]
    assert [intent.reason for intent, _ in ctx.portfolio.intents] == ["trim"]
    assert (ctx.artifacts.path / "trims.csv").read_text().splitlines()[0] == ",".join(TRIM_COLUMNS)
    rows = trims(ctx)
    assert [(rows["OVER"][c]) for c in ("qty", "target_qty", "action")] == ["160", "100", "SELL"]
    assert (float(rows["OVER"]["price"]), float(rows["OVER"]["weight"])) == (100.0, 0.16)
    assert {sym: (row["target_qty"], row["action"]) for sym, row in rows.items() if sym != "OVER"} == {
        "UNDER": ("", "HOLD"),
        "AT": ("", "HOLD"),
    }


@pytest.mark.parametrize(
    ("price", "qty", "others", "sells"),
    [
        (506.6, 237, 680_363.8, False),  # exactly fifteen hundredths of the equity, and a hair more to a float
        (506.6, 237, 680_363.79, True),  # a paisa less of cash, and it is above the line
        (1139.45, 219, 1_414_057.45, False),
        (1139.45, 219, 1_414_057.44, True),
        (2545.05, 634, 9_143_516.3, False),
        (2545.05, 634, 9_143_516.29, True),
    ],
)
def test_at_the_line_is_not_above_it_whatever_a_float_makes_of_the_price(make_context, price, qty, others, sells):
    ctx = step(make_context, {"AAA": price}, {"AAA": qty}, others)
    trim_positions(ctx)
    assert (sold(ctx) != {}) is sells and actions(ctx)["AAA"] == ("SELL" if sells else "HOLD")


@pytest.mark.parametrize(
    ("price", "kept", "cash"),
    [
        (10.05, 222, 15_617.7),
        (177.05, 222, 275_135.7),
        (2050.55, 60, 861_231.0),
        (2232.3, 225, 3_515_872.5),
        (100.0, 100, 70_000.0),
    ],
)
def test_a_target_that_is_a_whole_number_of_shares_is_kept_whole(make_context, price, kept, cash):
    # a tenth of the equity is the kept shares to the paisa, and a hair under them to a float, all but the last
    ctx = step(make_context, {"AAA": price}, {"AAA": 3 * kept}, cash)
    trim_positions(ctx)
    assert trims(ctx)["AAA"]["target_qty"] == str(kept) and ctx.portfolio.positions == {"AAA": kept}


def test_cash_that_a_run_added_up_in_floats_counts_to_the_paisa(make_context):
    ctx = step(make_context, {"AAA": 100.0}, {"AAA": 150}, math.nextafter(85_000.0, 0))  # a hair under
    trim_positions(ctx)
    assert actions(ctx) == {"AAA": "HOLD"}


class DriftingBroker(FakeBroker):
    """Every price doubles after each time it is asked for."""

    def ltp(self, keys):
        out = super().ltp(keys)
        self.ltps.update({key: 2 * price for key, price in out.items()})
        return out


def test_every_weight_and_quantity_comes_of_one_valuation_made_before_the_first_sale(make_context):
    broker = DriftingBroker(ltp={"NSE:AAA": 100.0, "NSE:BBB": 50.0})
    ctx = make_context(broker, artifacts=True, **TRIMMING)
    init_cash_balance(ctx)
    ctx.portfolio.positions = {"AAA": 200, "BBB": 600}
    ctx.portfolio.cash = 50_000.0  # 1,00,000 of equity: 20% and 30%

    trim_positions(ctx)

    assert sold(ctx) == {"AAA": 100, "BBB": 400}  # each down to 10% of the account as it was, at the first price
    rows = trims(ctx)
    assert [(float(rows[s]["price"]), float(rows[s]["weight"])) for s in ("AAA", "BBB")] == [(100.0, 0.2), (50.0, 0.3)]
    assert [t["price"] for t in ctx.portfolio.trades] != [100.0, 50.0]  # the orders went out at their own price


def test_a_share_dearer_than_the_cap_is_closed_and_not_bought_back(make_context):
    for plan in (True, False):
        broker = bull_market(DRIFTS)
        broker.ltps["NSE:AAA"] = 20_000.0  # one share is 17% of the account; the run would like to own AAA
        ctx = make_context(broker, artifacts=True, cut_off_pct=0.6, plan_only=plan, allow_kite_execution=False)
        ctx.params = StrategyParams(cut_off_pct=0.6, hold_cut_off_pct=0, **TRIMMING)
        ctx.universe = StaticUniverse(DRIFTS, LISTED)
        Path(ctx.settings.portfolio_file).write_text("AAA,1\n")

        run(ctx)

        assert (trims(ctx)["AAA"]["target_qty"], trims(ctx)["AAA"]["action"]) == ("0", "SELL"), plan
        candidates = {row["symbol"]: row["decision"] for row in read_table(ctx.artifacts.path / "candidates.csv")}
        assert candidates["AAA"] == "SKIP:sold_this_run" and "AAA" not in ctx.portfolio.positions, plan
        assert candidates["BBB"] == "BUY", plan  # the regime is bull and the run buys


@pytest.mark.parametrize("plan", [True, False])
def test_a_name_trimmed_in_part_is_held_and_not_bought_again(make_context, plan):
    broker = bull_market(DRIFTS)
    ctx = make_context(broker, artifacts=True, cut_off_pct=0.6, plan_only=plan, allow_kite_execution=False, **TRIMMING)
    ctx.universe = StaticUniverse(DRIFTS, LISTED)
    Path(ctx.settings.portfolio_file).write_text("AAA,300\n")

    run(ctx)

    kept = int(trims(ctx)["AAA"]["target_qty"])
    assert 0 < kept < 300 and ctx.portfolio.positions["AAA"] == kept
    candidates = {row["symbol"]: row["decision"] for row in read_table(ctx.artifacts.path / "candidates.csv")}
    assert candidates["AAA"] == "SKIP:held"


@pytest.mark.parametrize(
    ("script", "left", "action"),
    [
        ([("OPEN", 0, 0.0)], 200, "SKIP:no_fill"),
        ([("REJECTED", 0, 0.0)], 200, "SKIP:no_fill"),
        ([("OPEN", 30, 100.0)], 170, "SELL:partial"),
    ],
    ids=["not filled", "rejected", "filled in part"],
)
def test_what_does_not_fill_stays(make_context, script, left, action):
    ctx = step(make_context, {"AAA": 100.0}, {"AAA": 200}, 80_000.0)
    ctx.broker.script_fills("AAA", *script)

    trim_positions(ctx)

    assert ctx.portfolio.positions == {"AAA": left}
    assert (trims(ctx)["AAA"]["target_qty"], trims(ctx)["AAA"]["action"]) == ("100", action)


# ── when it goes ─────────────────────────────────────────────────────────
def a_bear_regime(ctx, broker, monkeypatch):
    broker.candles[NIFTY.token] = make_candles(trending_closes(260, start=20_000.0, daily=-0.001), end=LAST_SESSION)


def an_empty_ranking(ctx, broker, monkeypatch):
    monkeypatch.setattr(pipeline, "rank_step", lambda ctx_, universe: [])


def the_buys_are_held_back(ctx, broker, monkeypatch):
    broker.account_holdings.append(held("OTHER", 3, isin="INE000000086"))


@pytest.mark.parametrize("arrange", [a_bear_regime, an_empty_ranking, the_buys_are_held_back])
def test_it_goes_when_nothing_is_bought(make_context, monkeypatch, arrange):
    positions = {"AAA": 300}
    broker = agreeing(bull_market(DRIFTS), positions)
    ctx = live_run(make_context, broker, positions, **TRIMMING)
    arrange(ctx, broker, monkeypatch)

    run(ctx)

    assert [(order.symbol, order.side) for order in broker.orders] == [("AAA", "SELL")]
    assert actions(ctx) == {"AAA": "SELL"}


def test_a_plan_shows_it_and_writes_nothing(make_context, caplog):
    positions = {"AAA": 300}
    broker = agreeing(bull_market(DRIFTS), positions)
    ctx = live_run(make_context, broker, positions, plan_only=True, **TRIMMING)
    files = [Path(getattr(ctx.settings, f)) for f in ("portfolio_file", "out_file", "trades_ledger_file", "state_file")]
    before = [f.read_bytes() if f.exists() else None for f in files]

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    assert broker.orders == [] and actions(ctx) == {"AAA": "SELL"} and sold(ctx)["AAA"] > 0
    assert "1 trim" in caplog.text
    assert [f.read_bytes() if f.exists() else None for f in files] == before


def test_the_kill_switch_has_no_trim(make_context):
    broker = FakeBroker(ltp={"NSE:AAA": 100.0})
    ctx = make_context(broker, allow_kite_execution=True, kill_switch=True, artifacts=True, **TRIMMING)
    Path(ctx.settings.portfolio_file).write_text("AAA,2000\n")

    run(ctx)

    assert [(o.symbol, o.quantity) for o in broker.orders] == [("AAA", 2000)] and sold(ctx) == {}
    assert not (ctx.artifacts.path / "trims.csv").exists()


@pytest.mark.parametrize("line", [0, 1])
def test_at_nought_and_at_one_nothing_is_looked_at_with_cash_below_nothing_as_well(make_context, line):
    ctx = step(
        make_context, {"AAA": 100.0}, {"AAA": 1000}, -20_000.0, resize_after_days=12 if line == 0 else 0,
        trim_above_weight=line,
    )  # fmt: skip
    trim_positions(ctx)
    assert ctx.broker.calls == [] and ctx.portfolio.positions == {"AAA": 1000}
    assert not (ctx.artifacts.path / "trims.csv").exists()


def test_without_a_holding_the_table_is_empty(make_context, caplog):
    ctx = step(make_context, {}, {}, 0.0)
    with caplog.at_level(logging.WARNING, logger=LOG):
        trim_positions(ctx)
    assert trims(ctx) == {} and trim_lines(caplog) == []


# ── beside the size rebalance of the same run ────────────────────────────
def after_a_rebalance(make_context, *, quote: float | None, qty: int):
    """Step 9 and the trim over AAA and cash, AAA's quote being its close or the figure given."""
    broker = FakeBroker()
    broker.add_equity("AAA", 1, trending_closes(260, daily=0.001), end=LAST_SESSION)
    close = broker.ltps["NSE:AAA"]
    if quote is not None:
        broker.ltps["NSE:AAA"] = quote * close
    settings = {"resize_after_days": 12, "trim_above_weight": 0.15, "risk_factor": 1.0}  # the cap sizes it
    ctx = make_context(broker, artifacts=True, universe_most_traded=0, **settings)
    init_cash_balance(ctx)
    build_token_cache(ctx)
    ctx.portfolio.positions = {"AAA": qty}
    gather_snapshots(ctx, ())
    resize_positions(ctx, bull=True)
    trim_positions(ctx)
    return ctx


def test_a_rebalance_that_fills_at_the_close_leaves_nothing_to_trim(make_context):
    ctx = after_a_rebalance(make_context, quote=None, qty=600)  # sold down to the cap, and there it is
    assert [i.reason for i, _ in ctx.portfolio.intents] == ["resize"] and actions(ctx) == {"AAA": "HOLD"}
    assert float(trims(ctx)["AAA"]["weight"]) <= 0.101


def test_a_holding_topped_up_past_the_line_is_trimmed_in_the_same_run(make_context):
    ctx = after_a_rebalance(make_context, quote=1.7, qty=1)  # sized on the close, and 70% dearer since
    assert [(i.side, i.reason) for i, _ in ctx.portfolio.intents] == [("BUY", "resize"), ("SELL", "trim")]
    row = trims(ctx)["AAA"]
    assert float(row["weight"]) > 0.15 and row["action"] == "SELL"
    assert ctx.portfolio.positions == {"AAA": int(row["target_qty"])}


# ── what it leaves alone ─────────────────────────────────────────────────
def test_a_holding_without_a_quote_counts_at_its_close_and_is_not_sold(make_context, caplog):
    broker = bull_market(DRIFTS)
    close = broker.ltps.pop("NSE:AAA")
    ctx = make_context(broker, artifacts=True, **TRIMMING)
    init_cash_balance(ctx)
    build_token_cache(ctx)
    ctx.portfolio.positions = {"AAA": 300, "BBB": 200}
    gather_snapshots(ctx, ())

    with caplog.at_level(logging.WARNING, logger=LOG):
        trim_positions(ctx)

    equity = CASH + 300 * close + 200 * broker.ltps["NSE:BBB"]
    row = trims(ctx)["AAA"]
    assert (float(row["price"]), row["target_qty"], row["action"]) == (pytest.approx(close), "", "SKIP:no_price")
    assert float(row["weight"]) == pytest.approx(300 * close / equity)
    assert int(trims(ctx)["BBB"]["target_qty"]) == math.floor(equity * 0.10 / broker.ltps["NSE:BBB"])  # of the whole
    assert actions(ctx)["BBB"] == "SELL" and set(sold(ctx)) == {"BBB"}
    assert any(line.startswith("TRIM AAA: ") and line.endswith("(no_price)") for line in trim_lines(caplog))


@pytest.mark.parametrize("quote", [None, -1.0, math.nan, math.inf])
def test_with_a_holding_nobody_can_price_nothing_is_trimmed(make_context, caplog, quote):
    ctx = step(make_context, {"AAA": 100.0}, {"AAA": 300, "GHOST": 5}, 70_000.0)  # GHOST: no candle and no quote
    if quote is not None:
        ctx.broker.ltps["NSE:GHOST"] = quote

    with caplog.at_level(logging.WARNING, logger=LOG):
        trim_positions(ctx)

    assert sold(ctx) == {} and actions(ctx) == {"AAA": "SKIP:unvalued", "GHOST": "SKIP:unvalued"}
    assert [(row["weight"], row["target_qty"]) for row in trims(ctx).values()] == [("", ""), ("", "")]
    assert trims(ctx)["GHOST"]["price"] == "" and float(trims(ctx)["AAA"]["price"]) == 100.0
    assert trim_lines(caplog) == [
        "TRIM: no holding can be weighed (no price for GHOST): nothing is trimmed this run"
    ]  # fmt: skip


def test_what_an_earlier_step_could_not_price_does_not_count_against_the_trims_own_prices(make_context):
    ctx = step(make_context, {"AAA": 100.0}, {"AAA": 300}, 70_000.0)
    ctx.portfolio.unpriced = {"AAA": None}  # no quote came back in step 9, and one has now
    trim_positions(ctx)
    assert sold(ctx) == {"AAA": 200}


@pytest.mark.parametrize("cash", [-30_000.0, -30_001.0, math.nan])
def test_an_equity_that_is_not_above_nought_trims_nothing(make_context, caplog, cash):
    ctx = step(make_context, {"AAA": 100.0}, {"AAA": 300}, cash)
    with caplog.at_level(logging.WARNING, logger=LOG):
        trim_positions(ctx)
    row = trims(ctx)["AAA"]
    assert sold(ctx) == {} and (row["weight"], row["target_qty"], row["action"]) == ("", "", "SKIP:no_equity")
    assert len(trim_lines(caplog)) == 1 and "the equity is not above nought" in trim_lines(caplog)[0]


def test_the_first_reason_that_applies_is_the_one_named(make_context, caplog):
    def fresh(name: str, **settings):
        ctx = step(make_context, {"AAA": 100.0}, {"AAA": 300}, 70_000.0, runs_dir=root / name, **settings)
        ctx.portfolio.intents.append((TradeIntent("AAA", "SELL", 5, "exit:rank_cutoff", 100.0), None))
        return ctx

    root = Path(make_context().settings.runs_dir)
    everything = fresh("all")
    todays_ledger(everything, ("SELL", "AAA", 5))
    everything.portfolio.unconfirmed = {"AAA"}
    earlier_run(everything, "090000-live", [order_row("PLACED")])
    trim_positions(everything)
    assert actions(everything) == {"AAA": "SKIP:orders_today"}

    no_order = fresh("no order")  # the ledger still has the sale of today
    no_order.portfolio.unconfirmed = {"AAA"}
    trim_positions(no_order)
    assert actions(no_order) == {"AAA": "SKIP:unconfirmed"}

    booked = fresh("booked")
    trim_positions(booked)
    assert actions(booked) == {"AAA": "SKIP:sold_today"}

    Path(booked.settings.trades_ledger_file).unlink()
    tried = fresh("tried")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=LOG):
        trim_positions(tried)
    row = trims(tried)["AAA"]
    assert (float(row["weight"]), row["target_qty"], row["action"]) == (0.3, "100", "SKIP:sale_tried")
    assert trim_lines(caplog) == ["TRIM AAA: 30.0% of equity, and left alone (sale_tried)"]
    assert all(sold(ctx) == {} for ctx in (everything, no_order, booked, tried))


@pytest.mark.parametrize(("side", "action"), [("SELL", "SKIP:sold_today"), ("BUY", "SELL")])
def test_a_sale_of_the_same_run_leaves_the_holding_alone_and_a_purchase_does_not(make_context, side, action):
    ctx = step(make_context, {"AAA": 100.0}, {"AAA": 300}, 70_000.0)
    execution.trade(ctx, TradeIntent("AAA", side, 10, "resize", 100.0))
    trim_positions(ctx)
    assert actions(ctx) == {"AAA": action}


FLAT = (100.0, 100.0, 100.0, 100.0, 1_000_000)  # a candle that did not move


# ── a replay ─────────────────────────────────────────────────────────────
def test_a_holding_a_replay_wrote_down_to_nothing_weighs_nothing_and_is_not_valued_at_its_close(make_context):
    frames = {
        "GONE": candles_frame([FLAT] * 5, end=RUN_DAY - timedelta(days=1)),  # nothing traded on the run date
        "KEPT": candles_frame([FLAT] * 5, end=RUN_DAY),
    }
    ctx, broker = tiny_replay(make_context, frames, artifacts=True, **TRIMMING)
    broker._written_down = {1: 0.0}
    init_cash_balance(ctx)
    ctx.portfolio.positions = {"GONE": 500, "KEPT": 200}
    ctx.portfolio.cash = 80_000.0

    trim_positions(ctx)

    rows = trims(ctx)
    assert [float(rows["GONE"][c]) for c in ("price", "weight")] == [0.0, 0.0] and rows["GONE"]["action"] == "HOLD"
    assert float(rows["KEPT"]["weight"]) == 0.2 and rows["KEPT"]["target_qty"] == "100"  # of 1,00,000, not 1,50,000
    assert ctx.portfolio.unpriced == {} and sold(ctx) == {"KEPT": 100}


def test_a_replay_does_not_trim_a_holding_that_did_not_trade_that_day(make_context):
    idle = candles_frame([FLAT] * 5, end=RUN_DAY - timedelta(days=1))
    ctx, _ = tiny_replay(make_context, {"IDLE": idle}, artifacts=True, **TRIMMING)
    init_cash_balance(ctx)
    ctx.portfolio.positions = {"IDLE": 200}
    ctx.portfolio.cash = 80_000.0

    trim_positions(ctx)

    assert ctx.portfolio.positions == {"IDLE": 200} and actions(ctx)["IDLE"].startswith("SKIP:")


# ── what the comparison with the broker found ────────────────────────────
def fewer(broker, ctx, monkeypatch):
    agreeing(broker, {"AAA": 299})


def absent(broker, ctx, monkeypatch):
    agreeing(broker, {})


def traded_today(broker, ctx, monkeypatch):
    todays_ledger(ctx, ("BUY", "AAA", 5))


def the_holdings_fail(broker, ctx, monkeypatch):
    monkeypatch.setattr(broker, "holdings", failing)


def the_comparison_fails(broker, ctx, monkeypatch):
    monkeypatch.setattr(reconcile, "compare", failing)


def the_same(broker, ctx, monkeypatch):
    pass


def more(broker, ctx, monkeypatch):
    agreeing(broker, {"AAA": 301})


def the_funds_fail(broker, ctx, monkeypatch):
    monkeypatch.setattr(broker, "funds", failing)


def failing(*args, **kwargs):
    raise BrokerError("not read")


@pytest.mark.parametrize("mode", ["block_buys", "warn"])
@pytest.mark.parametrize(
    ("arrange", "goes"),
    [
        (the_same, True),
        (more, True),
        (the_funds_fail, True),
        (fewer, False),
        (absent, False),
        (traded_today, False),
        (the_holdings_fail, False),
        (the_comparison_fails, False),
    ],
)
def test_the_brokers_count_has_to_bear_out_the_ledgers(make_context, monkeypatch, mode, arrange, goes):
    positions = {"AAA": 300}
    broker = agreeing(bull_market(DRIFTS), positions)
    ctx = live_run(make_context, broker, positions, reconcile=mode, **TRIMMING)
    arrange(broker, ctx, monkeypatch)

    run(ctx)

    assert actions(ctx) == {"AAA": "SELL" if goes else "SKIP:unconfirmed"}
    assert (("AAA", "SELL") in {(o.symbol, o.side) for o in broker.orders}) is goes


@pytest.mark.parametrize("settings", [{"reconcile": "off"}, {"allow_kite_execution": False}], ids=["off", "paper"])
def test_a_run_that_compares_nothing_has_no_count_to_wait_for(make_context, settings):
    positions = {"AAA": 300}
    broker = agreeing(bull_market(DRIFTS), {"AAA": 1})
    ctx = live_run(make_context, broker, positions, **(TRIMMING | settings))
    run(ctx)
    assert ctx.portfolio.unconfirmed == set() and actions(ctx) == {"AAA": "SELL"}


@pytest.mark.parametrize("mode", ["block_buys", "warn"])
def test_a_holding_the_list_no_longer_names_is_left_alone_when_the_funds_could_not_be_read(
    make_context, monkeypatch, mode
):
    broker = market("XYZ-BE")
    broker.ltps["NSE:XYZ"] = 100.0  # a quote still comes back for the old symbol, and the broker's count agrees
    monkeypatch.setattr(broker, "funds", failing)
    monkeypatch.setattr(pipeline, "rank_step", lambda ctx_, universe: [])  # so that no exit is tried
    ctx = live(make_context, broker, {"XYZ": 400, "AAA": 300}, [held("XYZ", 400), held("AAA", 300, isin=A)])
    ctx.settings = ctx.settings.model_copy(update={"reconcile": mode, **TRIMMING})
    ctx.universe = StaticUniverse(MEMBERS, {"AAA": Listing(A, "EQ")})

    run(ctx)

    assert ctx.portfolio.followed == {} and ctx.portfolio.unconfirmed == {"XYZ"}  # AAA is borne out as ever
    assert actions(ctx)["XYZ"] == "SKIP:unconfirmed" and "XYZ" not in sold(ctx)


def test_a_moved_holding_nobody_could_follow_is_left_alone(make_context, monkeypatch):
    monkeypatch.setattr(pipeline, "rank_step", lambda ctx_, universe: [])  # so that no exit is tried
    broker = market("XYZ-BE")
    broker.ltps["NSE:XYZ"] = 100.0  # a quote still comes back for the old symbol
    ctx = live(make_context, broker, {"XYZ": 400}, [held("XYZ", 400)], reconcile="warn", **TRIMMING)
    ctx.universe = StaticUniverse(MEMBERS, {"AAA": Listing(LISTED["AAA"].isin, "EQ")})  # no ISIN to follow it by

    run(ctx)

    assert entry(ctx)["unresolved"] == [{"symbol": "XYZ", "reason": "no_isin"}]
    assert ctx.portfolio.unconfirmed == {"XYZ"}  # though a row of the broker's bears out the count
    assert actions(ctx)["XYZ"] == "SKIP:unconfirmed"


# ── the sale that filled and was never booked ────────────────────────────
def dies_before_it_is_booked(monkeypatch):
    def died(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(execution, "book", died)


def next_session(broker: FakeBroker) -> None:
    """One more candle for every name: the session of the run date is over."""
    for candles in broker.candles.values():
        candles.append({**candles[-1], "date": candles[-1]["date"] + timedelta(days=1)})


@pytest.mark.parametrize("mode", ["block_buys", "warn", "off"])
def test_a_run_that_died_after_its_trim_filled_does_not_see_it_sold_twice(make_context, monkeypatch, mode):
    positions = {"AAA": 300}
    broker = agreeing(bull_market(DRIFTS), positions)
    settings = TRIMMING | {"reconcile": mode}
    with monkeypatch.context() as patch:
        dies_before_it_is_booked(patch)
        first = live_run(make_context, broker, positions, **settings)
        with pytest.raises(KeyboardInterrupt):
            run(first)
    assert [(o.symbol, o.side) for o in broker.orders] == [("AAA", "SELL")]
    gone = broker.orders[0].quantity
    assert read_portfolio(first.settings.portfolio_file) == positions  # the ledger does not know
    assert read_table(first.settings.trades_ledger_file) == []

    # again the same day, from the same portfolio file: the order's row says it went out, whatever RECONCILE is
    later = EVEN_WEEK_WEDNESDAY + timedelta(hours=1)
    second = live_run(make_context, broker, positions, now=lambda: later, **settings)
    run(second)
    assert actions(second) == {"AAA": "SKIP:orders_today"} and ("AAA", "SELL") not in sells_after(broker, 1)

    # and the day after, when the broker's count has the sale in it: the comparison says so, where there is one
    if mode == "off":
        return
    next_session(broker)
    agreeing(broker, {"AAA": 300 - gone})
    tomorrow = EVEN_WEEK_WEDNESDAY + timedelta(days=1)
    already = len(broker.orders)
    third = live_run(make_context, broker, positions, now=lambda: tomorrow, **settings)
    run(third)
    assert actions(third)["AAA"] == "SKIP:unconfirmed" and ("AAA", "SELL") not in sells_after(broker, already)


def sells_after(broker: FakeBroker, count: int) -> list[tuple[str, str]]:
    return [(o.symbol, o.side) for o in broker.orders[count:]]


def test_the_day_after_it_is_found_under_the_symbol_the_holding_was_followed_to(make_context):
    broker = market("XYZ-BE", falling=False)
    ctx = live(make_context, broker, {"XYZ": 400}, [held("XYZ-BE", 150, isin=X)], reconcile="warn", **TRIMMING)

    run(ctx)

    assert ctx.portfolio.followed == {"XYZ-BE": ("XYZ",)} and ctx.portfolio.unconfirmed == {"XYZ-BE"}
    assert actions(ctx)["XYZ-BE"] == "SKIP:unconfirmed" and ctx.portfolio.positions["XYZ-BE"] == 400


def test_a_plan_after_a_live_run_of_the_day_says_what_a_run_would(make_context):
    positions = {"AAA": 300}
    broker = agreeing(bull_market(DRIFTS), positions)
    ctx = live_run(make_context, broker, positions, plan_only=True, **TRIMMING)
    earlier_run(ctx, "090000-live", [order_row("COMPLETE", 10)])
    run(ctx)
    assert actions(ctx) == {"AAA": "SKIP:orders_today"}


# ── the settings ─────────────────────────────────────────────────────────
def from_environment(monkeypatch, **values: str) -> Settings:
    """The settings of an environment that says this and nothing else, whatever the shell has."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    for name, value in ({"KITE_API_KEY": "k", "KITE_API_SECRET": "s"} | values).items():
        monkeypatch.setenv(name, value)
    return Settings.from_env()


NAMED = {
    "a line under the cap": ({"TRIM_ABOVE_WEIGHT": "0.09"}, "TRIM_ABOVE_WEIGHT: .*under MAX_WEIGHT"),
    "a line at the cap": ({"TRIM_ABOVE_WEIGHT": "0.1"}, "TRIM_ABOVE_WEIGHT: .*under MAX_WEIGHT"),
    "a cap raised to the line": (
        {"TRIM_ABOVE_WEIGHT": "0.15", "MAX_WEIGHT": "0.15"},
        "TRIM_ABOVE_WEIGHT: .*under MAX_WEIGHT",
    ),
    "a cap raised past the default line": ({"MAX_WEIGHT": "0.2"}, "TRIM_ABOVE_WEIGHT: .*under MAX_WEIGHT"),
    "both off": ({"TRIM_ABOVE_WEIGHT": "0"}, "TRIM_ABOVE_WEIGHT: .*RESIZE_AFTER_DAYS=0 with TRIM_ABOVE_WEIGHT=0"),
    "both off, said": (
        {"RESIZE_AFTER_DAYS": "0", "TRIM_ABOVE_WEIGHT": "0"},
        "TRIM_ABOVE_WEIGHT: .*RESIZE_AFTER_DAYS=0 with TRIM_ABOVE_WEIGHT=0",
    ),
    "below nought": ({"TRIM_ABOVE_WEIGHT": "-0.01"}, "TRIM_ABOVE_WEIGHT"),
    "above one": ({"TRIM_ABOVE_WEIGHT": "1.01"}, "TRIM_ABOVE_WEIGHT"),
    "no number": ({"TRIM_ABOVE_WEIGHT": "nan"}, "TRIM_ABOVE_WEIGHT"),
    "without end": ({"TRIM_ABOVE_WEIGHT": "inf"}, "TRIM_ABOVE_WEIGHT"),
    "a cap of nought": ({"MAX_WEIGHT": "0"}, "MAX_WEIGHT"),
    "a cap above one": ({"MAX_WEIGHT": "1.5"}, "MAX_WEIGHT"),
    "a cap that is no number": ({"MAX_WEIGHT": "nan"}, "MAX_WEIGHT"),
}


@pytest.mark.parametrize(("values", "message"), NAMED.values(), ids=NAMED)
def test_what_does_not_go_together_is_refused_by_the_settings_and_by_set(monkeypatch, values, message):
    with pytest.raises(SettingsError, match=message):
        from_environment(monkeypatch, **values)
    with pytest.raises(ValueError) as refused:
        bt.parse_overrides([f"{name.lower()}={value}" for name, value in values.items()], StrategyParams())
    said = str(refused.value).upper()
    together = [{"TRIM_ABOVE_WEIGHT", "MAX_WEIGHT"}] * ("MAX_WEIGHT:" not in message and "under" in message)
    together += [{"TRIM_ABOVE_WEIGHT", "RESIZE_AFTER_DAYS"}] * ("RESIZE" in message)
    for names in together or [set(values)]:
        assert all(name in said for name in names), said


@pytest.mark.parametrize("days", [0.5, 12.0, True, False, math.nan, math.inf, "12", None, -1])
def test_an_interval_that_is_no_whole_number_is_refused_whoever_builds_the_parameters(days):
    with pytest.raises(ValueError, match="resize_after_days"):
        StrategyParams(resize_after_days=days, trim_above_weight=0.15)


@pytest.mark.parametrize(
    "values",
    [
        {},
        {"RESIZE_AFTER_DAYS": "0", "TRIM_ABOVE_WEIGHT": "0.15"},
        {"RESIZE_AFTER_DAYS": "0", "TRIM_ABOVE_WEIGHT": "1"},
        {"RESIZE_AFTER_DAYS": "91", "TRIM_ABOVE_WEIGHT": "0.101"},
        {"RESIZE_AFTER_DAYS": "0", "TRIM_ABOVE_WEIGHT": "1", "MAX_WEIGHT": "1"},
        {"RESIZE_AFTER_DAYS": "12", "TRIM_ABOVE_WEIGHT": "0", "MAX_WEIGHT": "1"},
    ],
    ids=["the defaults", "the pair tried", "no limit wanted", "both", "a cap of one, no limit", "a cap of one"],
)
def test_what_goes_together_is_the_same_from_the_settings_and_from_set(monkeypatch, values):
    params = StrategyParams.from_settings(from_environment(monkeypatch, **values))
    assert params == bt.parse_overrides([f"{n.lower()}={v}" for n, v in values.items()], StrategyParams())
    assert params.trims is (0 < params.trim_above_weight < 1)


def test_set_is_held_to_the_values_as_they_end_up_together(make_settings):
    base = StrategyParams.from_settings(make_settings(**TRIMMING))
    with pytest.raises(ValueError, match="RESIZE_AFTER_DAYS=0 with TRIM_ABOVE_WEIGHT=0"):
        bt.parse_overrides(["trim_above_weight=0"], base)
    with pytest.raises(ValueError, match="under MAX_WEIGHT"):
        bt.parse_overrides(["max_weight=0.2"], base)
    params = bt.parse_overrides(["max_weight=0.2", "trim_above_weight=0.3"], base)
    assert (params.max_weight, params.trim_above_weight, params.resize_after_days) == (0.2, 0.3, 0)


def test_without_a_trim_a_run_has_no_such_table(make_context):
    broker = bull_market(DRIFTS)
    ctx = make_context(broker, artifacts=True)
    ctx.universe = StaticUniverse(DRIFTS, LISTED)
    save_state(ctx.settings.state_file, {"last_resize_date": EVEN_WEEK_WEDNESDAY.date().isoformat()})
    Path(ctx.settings.portfolio_file).write_text("AAA,300\n")  # a quarter of the account, and it stays
    run(ctx)
    assert ctx.portfolio.positions["AAA"] == 300 and not (ctx.artifacts.path / "trims.csv").exists()
    assert json.loads((ctx.artifacts.path / "run.json").read_text())["resize_performed"] is False
