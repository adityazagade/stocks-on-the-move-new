"""Tests for the backtest harness (ADR-023): replay data, run dates, overrides, simulation, metrics, the command."""

from __future__ import annotations

import csv
import dataclasses
import errno
import io
import json
import logging
import math
import os
import shutil
import traceback
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta
from datetime import time as dtime
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from kiteconnect.exceptions import PermissionException

from fakes import FakeBroker, business_days, make_candles, trending_closes
from stocks_on_the_move import backtest as bt
from stocks_on_the_move.broker import Instrument, Order
from stocks_on_the_move.charges import SCHEDULE, buy_cost, charges, label
from stocks_on_the_move.context import RunContext, TradeIntent
from stocks_on_the_move.execution import live_value, trade
from stocks_on_the_move.ledger import write_portfolio
from stocks_on_the_move.logging_setup import ConsoleHandler
from stocks_on_the_move.params import StrategyParams
from stocks_on_the_move.pipeline import run as run_pipeline
from stocks_on_the_move.ui import research
from stocks_on_the_move.ui.app import create_app
from stocks_on_the_move.ui.configuration import Configuration
from stocks_on_the_move.universe import StaticUniverse
from test_broker import KITES_ERRORS

GOLDEN = Path(__file__).parent / "fixtures" / "golden"
PINNED = Path(__file__).parent / "fixtures" / "backtest"  # what a replay wrote before ADR-038 changed its fills
PINNED_TABLES = ("equity.csv", "weekly.csv", "trades.csv", "equity_daily.csv")
WEDNESDAY = 2


def read_table(path: Path) -> list[dict]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


@pytest.fixture
def replay(tmp_path, make_settings):
    """The golden fixtures as a warm cache: 37 instruments, a year of candles, the NIFTY 500 list."""
    cache = tmp_path / "cache"
    cache.mkdir()
    for f in (GOLDEN / "candles").glob("*.csv"):
        shutil.copy(f, cache / f.name)
    shutil.copy(GOLDEN / "instruments.csv", cache / bt.INSTRUMENTS_FILE)
    universe_lines = (GOLDEN / "nifty500.txt").read_text().split()
    (cache / "universe-nifty500.txt").write_text("# saved 2026-09-13\n" + "\n".join(universe_lines) + "\n")
    meta = json.loads((GOLDEN / "meta.json").read_text())
    settings = make_settings(**meta["settings"], cache_dir=cache, runs_dir=tmp_path / "runs")
    universe = set((GOLDEN / "nifty500.txt").read_text().split())
    instruments = bt.load_instruments(cache / bt.INSTRUMENTS_FILE)
    wanted = bt.universe_instruments(instruments, universe, settings)
    candles = bt.ReplayCandles.load(cache, [i.token for i in wanted])
    index_token = next(i.token for i in wanted if i.tradingsymbol == settings.index_symbol)
    return settings, instruments, universe, candles, index_token


def build(
    replay,
    start: date,
    end: date,
    label: str = "test",
    overrides=(),
    conventions: bt.Conventions = bt.DEFAULT_CONVENTIONS,
    cash: float | None = None,
    charge_model: str | None = None,
) -> bt.Backtest:
    settings, instruments, universe, candles, index_token = replay
    if charge_model is not None:
        settings = bt._changed(settings, charge_model=charge_model)
    dates = bt.run_dates(candles.trading_days(index_token), start, end, settings.trading_weekday)
    params = bt.parse_overrides(overrides, StrategyParams.from_settings(settings))
    return bt.Backtest(settings, params, frozenset(universe), instruments, candles, dates, label, conventions, cash)


def with_candles(replay, edit: Callable[[int, pd.DataFrame], pd.DataFrame]):
    """The same replay over a cache whose candle files went through ``edit(token, frame)``."""
    settings, instruments, universe, _, index_token = replay
    cache = Path(settings.cache_dir)
    wanted = bt.universe_instruments(instruments, universe, settings)
    for inst in wanted:
        path = cache / f"{inst.token}.csv"
        if path.exists():
            edit(inst.token, pd.read_csv(path)).to_csv(path, index=False)
    return settings, instruments, universe, bt.ReplayCandles.load(cache, [i.token for i in wanted]), index_token


def on_day(frame: pd.DataFrame, day: date) -> pd.Series:
    """The rows of a candle file that fall on ``day``, as a mask."""
    return frame["date"].astype(str).str.startswith(day.isoformat())


RUN_DAY = date(2026, 9, 16)  # a Wednesday
Row = tuple[float, float, float, float, int]  # open, high, low, close, volume


def candles_frame(rows: Sequence[Row], *, end: date) -> pd.DataFrame:
    """One candle per row on consecutive weekdays, the last on ``end``."""
    days = business_days(end, len(rows))
    frame = pd.DataFrame(rows, columns=["open", "high", "low", "close", "volume"])
    frame.insert(0, "date", [datetime.combine(d, dtime.min, tzinfo=bt.IST) for d in days])
    return frame


def tiny_replay(
    make_context, frames: dict[str, pd.DataFrame], day: date = RUN_DAY, conventions=bt.DEFAULT_CONVENTIONS, **overrides
) -> tuple[RunContext, bt.ReplayBroker]:
    """A context over hand-built candles with the replay's broker and executor on ``day``, as ``simulate`` builds it."""
    instruments = [
        Instrument(256265 if sym == "NIFTY 50" else n, sym, "NSE", "INDICES" if sym == "NIFTY 50" else "NSE", "EQ")
        for n, sym in enumerate(frames, start=1)
    ]
    candles = bt.ReplayCandles({i.token: frames[i.tradingsymbol] for i in instruments})
    broker = bt.ReplayBroker(instruments, candles, conventions.fill)
    candles.as_of = broker.as_of = day
    ctx = make_context(broker, now=lambda: datetime.combine(day, dtime(10), tzinfo=bt.IST), plan_only=True, **overrides)
    ctx.candles = candles
    ctx.executor = bt.ReplayExecutor(ctx, broker, conventions)
    return ctx, broker


def intent(symbol: str, side: str, qty: int) -> TradeIntent:
    return TradeIntent(symbol, side, qty, "direct", math.nan)  # ty: ignore[invalid-argument-type]


# ── data ─────────────────────────────────────────────────────────────────


def test_replay_candles_never_show_the_run_date_or_anything_after_it(replay):
    _, _, _, candles, index_token = replay
    for d in (date(2026, 8, 5), date(2026, 9, 16), date(2026, 9, 23)):
        candles.as_of = d
        frame = candles.get(index_token, 200)
        last = frame["date"].max().date()
        assert last < d and len(frame) >= 200
    candles.as_of = None
    assert candles.get(index_token, 200).empty


def test_replay_broker_prices_at_the_run_dates_open_or_its_close_and_sends_nothing(replay):
    _, instruments, _, candles, index_token = replay
    broker = bt.ReplayBroker(instruments, candles)
    assert broker.ltp(["NSE:ALPHA"]) == {}  # no run date yet
    broker.as_of = date(2026, 9, 16)
    price = broker.ltp(["NSE:ALPHA", "NSE:NOPE"])
    open_, _, _, close = candles.bar_on(1001, date(2026, 9, 16))
    assert set(price) == {"NSE:ALPHA"} and price["NSE:ALPHA"] == open_ != close  # the first price after the decision
    assert broker.quote(["NSE:ALPHA"])["NSE:ALPHA"].best_bid == price["NSE:ALPHA"]
    at_close = bt.ReplayBroker(instruments, candles, fill="close")
    at_close.as_of = date(2026, 9, 16)
    assert at_close.ltp(["NSE:ALPHA"]) == {"NSE:ALPHA": close == candles.close_on(1001, date(2026, 9, 16)) and close}
    assert broker.historical_data(1001, date(2026, 1, 1), date(2026, 2, 1)) == []
    assert [i.tradingsymbol for i in broker.instruments("NSE")][:2] == ["ALPHA", "BRAVO"]
    with pytest.raises(RuntimeError, match="sends no orders"):
        broker.place_order(Order("ALPHA", "BUY", 1, "MARKET"))
    for read in (broker.holdings, broker.funds):  # a replay never compares with an account (ADR-042)
        with pytest.raises(RuntimeError, match="no account"):
            read()


def test_run_dates_follow_the_weekday_and_move_to_the_next_trading_day():
    trading = [date(2026, 9, d) for d in (1, 2, 3, 4, 7, 8, 10, 11, 21, 22, 23, 24)]  # 9 Sep shut; 14 to 18 shut
    dates = bt.run_dates(trading, date(2026, 9, 1), date(2026, 9, 30), WEDNESDAY)
    assert dates == [date(2026, 9, 2), date(2026, 9, 10), date(2026, 9, 23)]
    assert bt.run_dates(trading, date(2026, 10, 1), date(2026, 10, 31), WEDNESDAY) == []


# ── overrides ────────────────────────────────────────────────────────────


def test_overrides_are_typed_by_the_field_they_name():
    params = bt.parse_overrides(["lookback_short=21", "weight_short=0.5", "atr_period=14"], StrategyParams())
    assert (params.lookback_short, params.weight_short, params.atr_period) == (21, 0.5, 14)
    assert params.lookback_mid == 63  # untouched fields keep their defaults
    with pytest.raises(ValueError, match="choose one of"):
        bt.parse_overrides(["nope=1"], StrategyParams())
    with pytest.raises(ValueError, match="expected int"):
        bt.parse_overrides(["lookback_short=x"], StrategyParams())
    assert bt.parse_overrides(["score=slope"], StrategyParams()).score == "slope"
    with pytest.raises(ValueError, match="choose one of blend, slope"):
        bt.parse_overrides(["score=magic"], StrategyParams())
    with pytest.raises(ValueError, match="turnover_lookback"):
        bt.parse_overrides(["turnover_lookback=0"], StrategyParams())


# ── the simulation ───────────────────────────────────────────────────────


def test_a_replay_over_the_fixtures_trades_carries_state_and_writes_its_files(replay, tmp_path):
    run = build(replay, date(2026, 8, 5), date(2026, 9, 23))
    assert len(run.dates) == 8 and run.dates[0] == date(2026, 8, 5) and run.dates[-1] == date(2026, 9, 23)

    summary = bt.simulate(run, tmp_path / "out")

    equity = read_table(tmp_path / "out" / "equity.csv")
    weekly = read_table(tmp_path / "out" / "weekly.csv")
    trades = read_table(tmp_path / "out" / "trades.csv")
    assert [r["date"] for r in equity] == [d.isoformat() for d in run.dates]
    assert float(equity[0]["cash"]) < run.settings.starting_cash  # the first date bought something
    assert int(equity[-1]["positions"]) > 0 and float(equity[-1]["exposure"]) > 0
    assert {r["bull"] for r in weekly} == {"true"} and all(int(r["ranked"]) > 0 for r in weekly)
    assert trades and {t["reason"] for t in trades} >= {"new_position"}
    assert all(t["date"] in {d.isoformat() for d in run.dates} for t in trades)
    assert summary["weeks"] == 8 and summary["trades"] == len(trades)
    assert summary["note"] == bt.summary_note(run.conventions, label(run.settings))
    assert summary["note"].startswith(bt.SUMMARY_NOTE)
    assert set(bt.COMPARE_FIELDS) <= set(summary)
    params = json.loads((tmp_path / "out" / "params.json").read_text())
    assert params["params"]["lookback_short"] == 21 and "KITE_API_KEY" not in params["settings"]
    assert params["universe_size"] == len(run.universe) > 30  # the list it ranked on every date
    assert json.loads((tmp_path / "out" / "summary.json").read_text()) == summary
    # the state files it carried between dates stayed inside its own directory
    assert (tmp_path / "out" / "state" / "trades_ledger.csv").exists()
    assert not (tmp_path / "trades_ledger.csv").exists() and not (tmp_path / "next_portfolio.csv").exists()


def test_a_replay_crosses_a_stretch_the_narrower_index_window_fell_short_on(replay, tmp_path):
    """ADR-041: a year of many holidays left under 200 index candles in the 300 days a run used to ask for."""
    settings, instruments, universe, _, index_token = replay
    run_day = date(2026, 9, 16)
    # a hand-built index that loses every other Friday to a holiday: thin, with no gap longer than four days
    days = [
        d.date()
        for d in pd.bdate_range(end="2026-09-23", periods=310)
        if not (d.weekday() == 4 and d.isocalendar().week % 2)
    ]
    closes = trending_closes(len(days), start=20_000.0, daily=0.001)
    cache = Path(settings.cache_dir)
    pd.DataFrame(
        {
            "date": [f"{d.isoformat()} 00:00:00+05:30" for d in days],
            "open": closes,
            "high": closes,
            "low": closes,
            "close": closes,
            "volume": 0,
        }
    ).to_csv(cache / f"{index_token}.csv", index=False)
    wanted = bt.universe_instruments(instruments, universe, settings)
    candles = bt.ReplayCandles.load(cache, [i.token for i in wanted])
    candles.as_of = run_day
    assert len(candles.get(index_token, 200)) < 200 <= len(candles.get(index_token, 260))  # the thin stretch

    run = build((settings, instruments, universe, candles, index_token), run_day, run_day)
    summary = bt.simulate(run, tmp_path / "out")  # raised "not enough index candles" before the wider request

    (week,) = read_table(tmp_path / "out" / "weekly.csv")
    assert (week["date"], week["bull"]) == (run_day.isoformat(), "true") and int(week["ranked"]) > 0
    assert summary["weeks"] == 1


def test_a_replay_is_deterministic(replay, tmp_path):
    a = bt.simulate(build(replay, date(2026, 8, 5), date(2026, 9, 9)), tmp_path / "a")
    b = bt.simulate(build(replay, date(2026, 8, 5), date(2026, 9, 9)), tmp_path / "b")
    assert a == b
    for name in ("equity.csv", "weekly.csv", "trades.csv", "params.json"):
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes()


def test_a_replay_asked_to_park_its_cash_says_no_and_is_the_replay_it_was(replay, tmp_path, caplog):
    """ADR-056: the request stays in the record, and nothing else of the replay knows of it."""
    dates = date(2026, 8, 5), date(2026, 9, 9)
    bt.simulate(build(replay, *dates), tmp_path / "a")
    assert "PARK_CASH_IN" not in caplog.text
    settings = bt._changed(replay[0], park_cash_in="LIQUID1", park_min_value=500)
    bt.simulate(build((settings, *replay[1:]), *dates), tmp_path / "b")
    assert "PARK_CASH_IN=LIQUID1 is not supported in a replay" in caplog.text
    asked = json.loads((tmp_path / "b" / "params.json").read_text())
    plain = json.loads((tmp_path / "a" / "params.json").read_text())
    assert (asked["settings"].pop("PARK_CASH_IN"), plain["settings"].pop("PARK_CASH_IN")) == ("LIQUID1", "none")
    assert (asked["settings"].pop("PARK_MIN_VALUE"), plain["settings"].pop("PARK_MIN_VALUE")) == (500.0, 10_000.0)
    assert asked == plain
    others = sorted(p.name for p in (tmp_path / "a").glob("*.*") if p.name != "params.json")
    assert {"equity.csv", "trades.csv", "weekly.csv", "summary.json"} <= set(others)
    for name in others:
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes(), name


def test_a_replay_over_the_fixtures_reproduces_the_pinned_output(replay, tmp_path, update_golden):
    """ADR-038: under the old conventions a replay writes what the harness wrote before them, byte for byte.

    Close fills, one-price days filled, flat slippage: ``equity.csv``, ``weekly.csv`` and ``trades.csv`` are
    the files the harness wrote before ADR-038 changed a fill. The daily marks and the summary are pinned
    beside them as that ADR left them; what the summary measures from the starting cash is the one part of
    it that moved. The pin is good only where every holding has a candle on every run date, so that is
    checked first. ``--update-golden`` rewrites the pinned files; review the diff.
    """
    _, instruments, _, candles, _ = replay
    run = build(
        replay, date(2026, 7, 8), date(2026, 9, 23), "pinned", conventions=bt.OLD_CONVENTIONS, charge_model="flat"
    )  # the flat fee, as every replay was charged before ADR-040
    summary = bt.simulate(run, tmp_path / "out")  # every Wednesday the fixture index allows
    summary.pop("note")  # prose about the conventions, not a number

    token_of = {i.tradingsymbol: i.token for i in instruments}
    trades = read_table(tmp_path / "out" / "trades.csv")
    held: dict[str, int] = {}
    for d in run.dates:
        for t in (t for t in trades if t["date"] == d.isoformat()):
            held[t["symbol"]] = held.get(t["symbol"], 0) + int(t["qty"]) * (1 if t["side"] == "BUY" else -1)
        assert all(candles.close_on(token_of[sym], d) is not None for sym, qty in held.items() if qty), d
    assert {t["reason"].split(":")[0] for t in trades} >= {"new_position", "exit", "resize"}  # every kind of trade

    if update_golden:
        PINNED.mkdir(parents=True, exist_ok=True)
        for name in PINNED_TABLES:
            shutil.copy(tmp_path / "out" / name, PINNED / name)
        (PINNED / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        return
    for name in PINNED_TABLES:
        assert (tmp_path / "out" / name).read_bytes() == (PINNED / name).read_bytes(), name
    pinned = json.loads((PINNED / "summary.json").read_text())
    assert {k: summary.get(k) for k in pinned} == pinned  # a field added since is not a difference; a lost one is


def test_an_override_changes_the_replay(replay, tmp_path):
    base = bt.simulate(build(replay, date(2026, 8, 5), date(2026, 9, 9)), tmp_path / "base")
    other = bt.simulate(
        build(replay, date(2026, 8, 5), date(2026, 9, 9), "long", ["lookback_short=21"]), tmp_path / "long"
    )
    assert json.loads((tmp_path / "long" / "params.json").read_text())["params"]["lookback_short"] == 21
    assert base["weeks"] == other["weeks"]


# ── fills, costs and the account (ADR-038) ───────────────────────────────


def test_a_name_with_no_candle_on_the_run_date_keeps_its_last_close_and_cannot_be_traded(make_context):
    quiet = [(50.0, 50.5, 49.5, 50.0, 1_000_000)] * 30
    ctx, broker = tiny_replay(make_context, {"GAP": candles_frame(quiet, end=RUN_DAY - timedelta(days=1))})
    ctx.portfolio.positions = {"GAP": 10}
    ctx.portfolio.cash = 10_000.0

    assert broker.ltp(["NSE:GAP"]) == {"NSE:GAP": 50.0} and broker.mark(ctx.portfolio.positions) == 500.0
    assert live_value(ctx) == 500.0  # the equity a size is a fraction of still counts the holding
    for side in ("SELL", "BUY"):
        order = intent("GAP", side, 5)
        assert trade(ctx, order) is None and ctx.portfolio.refusals[order] == "no_price"  # nothing traded to fill it
    assert ctx.portfolio.positions == {"GAP": 10} and ctx.portfolio.cash == 10_000.0


@pytest.mark.parametrize(
    ("price", "refused", "filled"),
    [(105.0, "BUY", "SELL"), (95.0, "SELL", "BUY")],
    ids=["locked up", "locked down"],
)
def test_a_one_price_day_refuses_the_order_it_moved_against_and_fills_the_other_side(
    make_context, price, refused, filled
):
    rows = [(100.0, 101.0, 99.0, 100.0, 10_000_000)] * 30 + [(price, price, price, price, 5_000)]
    frames = {"ONE": candles_frame(rows, end=RUN_DAY)}
    ctx, _ = tiny_replay(make_context, frames)
    ctx.portfolio.positions = {"ONE": 10}
    ctx.portfolio.cash = 100_000.0

    against = intent("ONE", refused, 5)
    assert trade(ctx, against) is None and ctx.portfolio.refusals[against] == "locked"
    fill = trade(ctx, intent("ONE", filled, 5))
    assert fill is not None and (fill.filled, fill.price) == (5, price)

    ctx, _ = tiny_replay(make_context, frames, conventions=dataclasses.replace(bt.DEFAULT_CONVENTIONS, locked="fill"))
    ctx.portfolio.positions = {"ONE": 10}
    ctx.portfolio.cash = 100_000.0
    fill = trade(ctx, against)  # --locked fill switches the rule off
    assert fill is not None and (fill.filled, fill.price) == (5, price)


def test_a_buy_that_only_cash_credited_that_morning_covers_is_refused_as_unsettled(make_context):
    """ADR-039, "What a holder receives": the cash is in the run's equity and cannot be spent until the next session."""
    rows = [(100.0, 101.0, 99.0, 100.0, 10_000_000)] * 31
    ctx, broker = tiny_replay(make_context, {"ONE": candles_frame(rows, end=RUN_DAY)})
    order, sale = intent("ONE", "BUY", 50), intent("ONE", "SELL", 5)
    need = buy_cost(ctx.settings, 100.0, 50, bt.ReplayExecutor(ctx, broker, bt.DEFAULT_CONVENTIONS).slippage("ONE"))
    assert 5_000 < need < 5_100

    def outcome(cash: float, unsettled: float, wanted: TradeIntent = order) -> str:
        ctx.portfolio.positions, ctx.portfolio.cash = {"ONE": 10}, cash
        ctx.portfolio.refusals.clear()
        fill = bt.ReplayExecutor(ctx, broker, bt.DEFAULT_CONVENTIONS, unsettled).execute(wanted)
        return "filled" if fill is not None and fill.filled == wanted.quantity else ctx.portfolio.refusals[wanted]

    assert outcome(need + 4_000, 4_000.0) == "filled"  # covered without the credit
    assert outcome(need + 4_000 - 0.01, 4_000.0) == "unsettled"  # covered only with it
    assert outcome(need, 4_000.0) == "unsettled"
    assert outcome(need - 0.01, 4_000.0) == "no_cash"  # not covered even with it: the refusal it always was
    assert outcome(need, 0.0) == "filled" and outcome(need - 0.01, 0.0) == "no_cash"  # nothing credited: as ever
    assert outcome(need, need) == "unsettled"  # all of it credited that morning
    assert outcome(0.0, 4_000.0, sale) == "filled"  # a sale needs no cash
    assert bt.ReplayExecutor(ctx, broker, bt.DEFAULT_CONVENTIONS)._unsettled == 0.0  # the replay of the cache


def test_a_one_price_day_at_the_previous_close_fills_both_sides(make_context):
    rows = [(100.0, 101.0, 99.0, 100.0, 10_000_000)] * 30 + [(100.0, 100.0, 100.0, 100.0, 5_000)]
    ctx, _ = tiny_replay(make_context, {"ONE": candles_frame(rows, end=RUN_DAY)})
    ctx.portfolio.positions = {"ONE": 10}
    ctx.portfolio.cash = 100_000.0
    assert [trade(ctx, intent("ONE", side, 5)) is not None for side in ("BUY", "SELL")] == [True, True]


def test_a_one_price_day_with_no_close_before_it_fills_both_sides(make_context):
    """A name's first candle: nothing says which way its one price moved, and the cache's close is no open's."""
    ctx, broker = tiny_replay(make_context, {"NEW": candles_frame([(100.0, 100.0, 100.0, 100.0, 5_000)], end=RUN_DAY)})
    ctx.portfolio.positions = {"NEW": 10}
    ctx.portfolio.cash = 100_000.0
    assert broker.prev_close("NEW") is None and not broker.from_open("NEW") and not broker.from_open("NOSUCH")
    assert [trade(ctx, intent("NEW", side, 5)) is not None for side in ("BUY", "SELL")] == [True, True]


def test_each_edge_of_the_slippage_table():
    crore, lakh = 1e7, 1e5
    assert [bt.slippage_rate(t) for t in (50 * crore, 10 * crore, 2 * crore, 50 * lakh)] == [
        0.0005,
        0.0010,
        0.0020,
        0.0040,
    ]
    assert [bt.slippage_rate(t - 1) for t in (50 * crore, 10 * crore, 2 * crore, 50 * lakh)] == [
        0.0010,
        0.0020,
        0.0040,
        0.0100,
    ]
    assert bt.slippage_rate(None) == bt.slippage_rate(math.nan) == bt.slippage_rate(0.0) == 0.0100  # unknown is thin
    assert bt.slippage_rate(math.inf) == 0.0100  # no figure either, and not the busiest name of all


def test_turnover_is_the_mean_of_the_last_twenty_candles_before_the_run_date():
    rows = [(10.0, 10.0, 10.0, 10.0, 1)] * 5 + [(100.0, 100.0, 100.0, 100.0, 1_000)] * 20 + [(1.0, 1.0, 1.0, 1.0, 9)]
    candles = bt.ReplayCandles({1: candles_frame(rows, end=RUN_DAY)})
    assert candles.turnover_before(1, RUN_DAY) == 100.0 * 1_000  # not the run date's own candle, nor the 21st back
    assert candles.turnover_before(1, RUN_DAY - timedelta(days=60)) is None  # before its first candle
    assert candles.turnover_before(2, RUN_DAY) is None and candles.bar_on(2, RUN_DAY) is None  # a name it never saw
    assert candles.close_before(1, RUN_DAY) == 100.0 and candles.mark_price(1, RUN_DAY) == 1.0
    assert candles.bar_on(1, RUN_DAY) == (1.0, 1.0, 1.0, 1.0) and candles.bar_on(1, RUN_DAY + timedelta(days=1)) is None
    assert candles.mark_price(1, RUN_DAY + timedelta(days=1)) == 1.0  # no candle that day: its last close


@pytest.mark.parametrize("bad", ["n/a", None, math.nan, math.inf])
def test_a_volume_that_is_not_a_number_stops_no_replay_and_is_charged_as_unknown(bad):
    deep = [(100.0, 100.0, 100.0, 100.0, 10_000_000)] * 30
    frame = candles_frame(deep, end=RUN_DAY)
    frame["volume"] = [bad if n == 5 else v for n, v in enumerate(frame["volume"])]
    candles = bt.ReplayCandles({1: frame})
    assert bt.slippage_rate(candles.turnover_before(1, RUN_DAY)) == 0.0005  # the 24th back: not one of the twenty
    assert bt.slippage_rate(candles.turnover_before(1, business_days(RUN_DAY, 5)[0])) == 0.0100


def test_a_fill_names_its_turnovers_rate_and_the_booking_takes_it_once(make_context):
    thin = [(100.0, 101.0, 99.0, 100.0, 1_000)] * 31  # Rs 1 lakh a day: the thin tier, 1% a side
    liquid = [(100.0, 101.0, 99.0, 100.0, 10_000_000)] * 31  # Rs 100 crore a day: 0.05%
    frames = {"THIN": candles_frame(thin, end=RUN_DAY), "DEEP": candles_frame(liquid, end=RUN_DAY)}
    ctx, _ = tiny_replay(make_context, frames)
    ctx.portfolio.cash = 100_000.0
    fee = charges("BUY", 1_000.0)  # the schedule's charge on each buy (ADR-040)

    fills = [trade(ctx, intent(sym, "BUY", 10)) for sym in ("THIN", "DEEP")]

    assert [f is not None and f.slippage_pct for f in fills] == [0.0100, 0.0005]
    assert [t["slippage_pct"] for t in ctx.portfolio.trades] == ["0.010000", "0.000500"]
    spent = 1_000.0 * (1 + 0.0100) + fee + 1_000.0 * (1 + 0.0005) + fee  # each rate once, beside the charge
    assert ctx.portfolio.cash == pytest.approx(100_000.0 - spent)

    doubled = dataclasses.replace(bt.DEFAULT_CONVENTIONS, slippage_scale=2.0)
    ctx, _ = tiny_replay(make_context, frames, conventions=doubled)
    ctx.portfolio.cash = 100_000.0
    fill = trade(ctx, intent("THIN", "BUY", 10))
    assert fill is not None and fill.slippage_pct == 0.0200  # --slippage-scale multiplies the table


def test_a_buy_the_cash_covers_before_slippage_and_not_after_is_refused(make_context):
    frames = {"THIN": candles_frame([(100.0, 101.0, 99.0, 100.0, 1_000)] * 31, end=RUN_DAY)}
    ctx, _ = tiny_replay(make_context, frames)
    s = ctx.settings
    flat_cost = 1_000.0 * (1 + s.slippage_pct) + charges("BUY", 1_000.0)  # at the flat SLIPPAGE_PCT
    ctx.portfolio.cash = flat_cost + 3.0  # the live check passes it; at the tier's 1% it costs about 9.5 more

    order = intent("THIN", "BUY", 10)
    assert trade(ctx, order) is None and ctx.portfolio.refusals[order] == "no_cash"

    flat = dataclasses.replace(bt.DEFAULT_CONVENTIONS, slippage="flat")
    ctx, _ = tiny_replay(make_context, frames, conventions=flat)
    ctx.portfolio.cash = flat_cost + 3.0
    fill = trade(ctx, intent("THIN", "BUY", 10))
    assert fill is not None and fill.slippage_pct == s.slippage_pct  # --slippage flat books SLIPPAGE_PCT
    assert ctx.portfolio.cash == pytest.approx(3.0)


def test_the_cash_test_is_the_bookings_even_where_the_flat_setting_would_ask_for_more(make_context):
    liquid = {"DEEP": candles_frame([(100.0, 101.0, 99.0, 100.0, 10_000_000)] * 31, end=RUN_DAY)}  # the 0.05% tier
    ctx, _ = tiny_replay(make_context, liquid, slippage_pct=0.02)
    booked = 1_000.0 * (1 + 0.0005) + charges("BUY", 1_000.0)
    ctx.portfolio.cash = booked + 1.0  # short of the 2% the live test would count, enough for what is booked

    fill = trade(ctx, intent("DEEP", "BUY", 10))

    assert fill is not None and (fill.filled, fill.price, fill.slippage_pct) == (10, 100.0, 0.0005)
    assert ctx.portfolio.cash == pytest.approx(1.0)
    short = intent("DEEP", "BUY", 10)  # and one rupee is not ten more shares
    assert trade(ctx, short) is None and ctx.portfolio.refusals[short] == "no_cash"


def test_the_conventions_refuse_a_scale_that_does_nothing_or_is_not_positive():
    with pytest.raises(ValueError, match="above zero"):
        bt.Conventions(slippage_scale=0.0)
    with pytest.raises(ValueError, match="does nothing"):
        bt.Conventions(slippage="flat", slippage_scale=2.0)
    assert bt.Conventions(fill="close", locked="fill", slippage="flat") == bt.OLD_CONVENTIONS


DRIFTS = {"AAA": 0.004, "BBB": 0.003, "CCC": 0.002, "DDD": 0.001, "EEE": 0.0005}


def test_an_exit_refused_on_a_day_locked_down_is_not_topped_up_by_the_same_runs_resize(make_context):
    """ADR-047 through the replay: the sale is refused as locked, the rebalance is due, and no buy follows it."""
    frames = {
        sym: pd.DataFrame(make_candles(trending_closes(261, daily=drift), end=RUN_DAY)) for sym, drift in DRIFTS.items()
    }
    frames["NIFTY 50"] = pd.DataFrame(make_candles(trending_closes(261, start=20_000.0, daily=0.001), end=RUN_DAY))
    last = len(frames["EEE"]) - 1
    locked_at = float(frames["EEE"]["close"].iloc[last - 1]) * 0.95  # one price all day, 5% under the previous close
    frames["EEE"].loc[last, ["open", "high", "low", "close"]] = locked_at
    ctx, _ = tiny_replay(make_context, frames, cut_off_pct=0.5, max_positions=2, force_resize=True)
    ctx.universe = StaticUniverse(DRIFTS)
    write_portfolio(ctx.settings.portfolio_file, {"AAA": 1, "EEE": 10})  # both far below their ATR targets

    run_pipeline(ctx)

    pf = ctx.portfolio
    orders = [(i.symbol, i.side, i.reason.split(":")[0], fill is not None) for i, fill in pf.intents]
    assert ("EEE", "SELL", "exit", False) in orders  # the exit, refused
    assert [reason for i, reason in pf.refusals.items() if i.symbol == "EEE"] == ["locked"]
    assert not [o for o in orders if o[:2] == ("EEE", "BUY")]  # a buy on a day locked down would have filled
    assert pf.positions["EEE"] == 10 and pf.positions["AAA"] > 1  # the other holding is topped up as before


def test_the_run_dates_close_and_volume_change_no_decision_and_no_fill(replay, tmp_path):
    day = date(2026, 7, 8)
    bt.simulate(build(replay, day, day), tmp_path / "a")

    def another_close(token: int, frame: pd.DataFrame) -> pd.DataFrame:
        frame.loc[on_day(frame, day), "close"] *= 1.07
        frame.loc[on_day(frame, day), "volume"] *= 3
        return frame

    bt.simulate(build(with_candles(replay, another_close), day, day), tmp_path / "b")

    assert read_table(tmp_path / "a" / "trades.csv")  # the date trades
    for name in ("trades.csv", "refusals.csv"):
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes(), name
    marks = [read_table(tmp_path / d / "equity.csv")[0]["market_value"] for d in ("a", "b")]
    assert marks[0] != marks[1]  # the close is read for the mark, and for nothing else


def test_one_names_high_and_low_change_its_own_order_and_after_it_only_what_the_refusal_frees(replay, tmp_path):
    settings, instruments, _, candles, _ = replay
    day = date(2026, 7, 8)
    base_summary = bt.simulate(build(replay, day, day), tmp_path / "a")
    base = read_table(tmp_path / "a" / "trades.csv")
    token_of = {i.tradingsymbol: i.token for i in instruments}
    gapped_up = [
        n
        for n, t in enumerate(base[:-1])  # not the last buy: something must come after it
        if candles.bar_on(token_of[t["symbol"]], day)[0] > candles.close_before(token_of[t["symbol"]], day)
    ]
    assert base_summary["refused_locked_buys"] == 0 and gapped_up, "the fixture needs a buy that opened above its close"
    at = gapped_up[0]
    name = base[at]["symbol"]

    def one_price(token: int, frame: pd.DataFrame) -> pd.DataFrame:
        if token == token_of[name]:  # its day now reads as locked: the high and the low are its open
            frame.loc[on_day(frame, day), ["high", "low"]] = float(frame.loc[on_day(frame, day), "open"].iloc[0])
        return frame

    summary = bt.simulate(build(with_candles(replay, one_price), day, day), tmp_path / "b")
    after = read_table(tmp_path / "b" / "trades.csv")

    assert after[:at] == base[:at]  # every order before it is as it was
    assert name not in {t["symbol"] for t in after}
    (refused,) = read_table(tmp_path / "b" / "refusals.csv")
    assert (refused["date"], refused["side"], refused["symbol"], refused["refusal"]) == (
        day.isoformat(),
        "BUY",
        name,
        "locked",
    )
    assert (refused["qty"], refused["reason"]) == (base[at]["qty"], "new_position")  # the order it would have sent
    assert float(refused["price"]) > float(refused["prev_close"])  # the open it was tested at, above the last close
    # after it, only what the refusal frees: the same names in the same order, none smaller, then whoever is next
    later = [t["symbol"] for t in base[at + 1 :]]
    assert [t["symbol"] for t in after[at:]][: len(later)] == later
    assert all(int(n["qty"]) >= int(o["qty"]) for n, o in zip(after[at:], base[at + 1 :], strict=False))
    assert len(after) >= len(base) - 1
    assert (summary["refused_locked_buys"], summary["refused_locked_sells"]) == (1, 0)


def test_a_holding_without_a_candle_keeps_its_value_and_its_refused_exit_is_on_file(replay, tmp_path):
    start, end = date(2026, 7, 8), date(2026, 9, 23)
    bt.simulate(build(replay, start, end), tmp_path / "a")
    exits = [t for t in read_table(tmp_path / "a" / "trades.csv") if t["reason"].startswith("exit")]
    assert exits, "the fixture needs an exit"
    name, day = exits[0]["symbol"], date.fromisoformat(exits[0]["date"])
    _, instruments, _, _, _ = replay
    token = next(i.token for i in instruments if i.tradingsymbol == name)

    def no_candle(tok: int, frame: pd.DataFrame) -> pd.DataFrame:
        return frame[~on_day(frame, day)] if tok == token else frame

    gapped = with_candles(replay, no_candle)
    summary = bt.simulate(build(gapped, start, end), tmp_path / "b")

    refusals = read_table(tmp_path / "b" / "refusals.csv")
    row = next(r for r in refusals if (r["date"], r["symbol"]) == (day.isoformat(), name))
    assert (row["side"], row["refusal"]) == ("SELL", "no_price") and row["reason"].startswith("exit")
    assert row["price"] == row["prev_close"]  # no quote that day: the last close it is marked at
    equity = {r["date"]: r for r in read_table(tmp_path / "b" / "equity.csv")}
    before = equity[max(d for d in equity if d < day.isoformat())]
    assert int(equity[day.isoformat()]["positions"]) == int(before["positions"])  # still held
    assert float(equity[day.isoformat()]["equity"]) == pytest.approx(float(before["equity"]), rel=0.05)  # and counted
    # every refused order is a row, and the summary's counts are counts of the rows
    assert summary["refused_no_price"] == sum(r["refusal"] == "no_price" for r in refusals) >= 1
    assert summary["refused_no_cash"] == sum(r["refusal"] == "no_cash" for r in refusals)
    assert summary["refused_locked_buys"] + summary["refused_locked_sells"] == sum(
        r["refusal"] == "locked" for r in refusals
    )
    sold_later = [t for t in read_table(tmp_path / "b" / "trades.csv") if t["symbol"] == name and t["side"] == "SELL"]
    assert any(t["date"] > day.isoformat() and t["reason"].startswith("exit") for t in sold_later)  # decided again


def test_a_replay_says_how_it_was_made_and_starts_with_the_cash_it_is_given(replay, tmp_path):
    day = date(2026, 7, 8)
    (tmp_path / "out").mkdir()
    for name in ("events.csv", "closures.csv"):
        (tmp_path / "out" / name).write_text("left by a replay of a store under the same label and dates\n")
    summary = bt.simulate(build(replay, day, day, cash=250_000.0), tmp_path / "out")

    made = {
        k: summary[k] for k in ("fill", "locked", "slippage", "slippage_scale", "charges", "weekday", "measured_from")
    }
    assert made == {
        "fill": "open",
        "locked": "refuse",
        "slippage": "tiered",
        "slippage_scale": 1.0,
        "charges": f"schedule {SCHEDULE.read_on.isoformat()}",  # with the day its rates were read (ADR-040)
        "weekday": "wed",
        "measured_from": "starting_cash",
    }
    # and what it was made from (ADR-039): the cache, which has no store, no scheme fall and no calendar
    assert summary["source"] == "kite" and not summary.keys() & {"store", "store_to", "scheme_fall", "gaps", "gap_days"}
    # nor an account that changes between two runs: no count of its changes, and no file of them, not another's
    account = {"count_changes", "received_fractions", "received_rights", "received_schemes", "refused_unsettled"}
    assert not summary.keys() & account
    assert not (tmp_path / "out" / "events.csv").exists()
    # nor a share that stops trading: nothing is written down, the summary says no recovery, and no file lists one
    stopped = {"stopped_recovery", "write_down_after", "write_off_after", "received_recoveries", "write_downs"}
    stopped |= {"write_downs_ended", "write_offs", "written_off", "written_down_at_end", "written_down_at_end_value"}
    assert not summary.keys() & stopped and not (tmp_path / "out" / "closures.csv").exists()
    # nor a record that established nothing, nor new shares of a split to sell too soon: the cache is adjusted
    counted = {"held_through_unresolved", "held_through_late", "held_through_unread", "sold_before_credit"}
    assert not summary.keys() & (counted | {"sold_before_credit_value"})
    assert summary["start_equity"] == 250_000.0  # the cash it began with, not the first close
    assert "run date's open" in summary["note"] and "refused" in summary["note"] and "tier" in summary["note"]
    assert f"the broker's charges as read on {SCHEDULE.read_on.isoformat()}, on every date" in summary["note"]
    params = json.loads((tmp_path / "out" / "params.json").read_text())
    assert params["cash"] == 250_000.0 and params["conventions"] == dataclasses.asdict(bt.DEFAULT_CONVENTIONS)
    assert params["source"] == "kite"
    assert params["charges"] == {
        "model": "schedule",
        "read_on": SCHEDULE.read_on.isoformat(),
        "source": SCHEDULE.source,
        "buy_rate": SCHEDULE.rate("BUY"),
        "sell_rate": SCHEDULE.rate("SELL"),
        "dp_charge": SCHEDULE.dp_charge,
    }
    (first,) = read_table(tmp_path / "out" / "equity.csv")
    assert float(first["equity"]) == pytest.approx(250_000.0, rel=0.02)  # the cash it was given, less a day's trading
    assert (tmp_path / "out" / "refusals.csv").exists()


def test_a_replay_under_the_flat_fee_says_so(replay, tmp_path):
    day = date(2026, 7, 8)
    summary = bt.simulate(build(replay, day, day, charge_model="flat"), tmp_path / "out")
    assert summary["charges"] == "flat" and summary["note"].endswith("; flat charges.")
    params = json.loads((tmp_path / "out" / "params.json").read_text())
    assert params["charges"] == {"model": "flat", "fees_pct": replay[0].fees_pct}
    assert {t["fees_pct"] for t in read_table(tmp_path / "out" / "trades.csv")} == {f"{replay[0].fees_pct:.6f}"}


def test_the_replays_cash_test_asks_the_schedule(make_context):
    liquid = {"DEEP": candles_frame([(100.0, 101.0, 99.0, 100.0, 10_000_000)] * 31, end=RUN_DAY)}  # the 0.05% tier
    order = intent("DEEP", "BUY", 10)

    ctx, _ = tiny_replay(make_context, liquid)
    ctx.portfolio.cash = 1_001.80  # the schedule and the tier ask Rs 1,001.69 for Rs 1,000 of stock
    fill = trade(ctx, order)
    assert fill is not None and fill.filled == 10
    assert ctx.portfolio.cash == pytest.approx(1_001.80 - 1_000.0 * 1.0005 - charges("BUY", 1_000.0))

    ctx, _ = tiny_replay(make_context, liquid, charge_model="flat")
    ctx.portfolio.cash = 1_001.80  # FEES_PCT and the tier ask Rs 1,002.00
    assert trade(ctx, order) is None and ctx.portfolio.refusals[order] == "no_cash"


def test_two_sales_of_one_stock_on_one_run_date_book_one_dp_charge(make_context):
    liquid = [(100.0, 101.0, 99.0, 100.0, 10_000_000)] * 31
    frames = {"DEEP": candles_frame(liquid, end=RUN_DAY), "WIDE": candles_frame(liquid, end=RUN_DAY)}
    ctx, _ = tiny_replay(make_context, frames)
    ctx.portfolio.positions = {"DEEP": 30, "WIDE": 30}

    for sym in ("DEEP", "DEEP", "WIDE"):
        assert trade(ctx, intent(sym, "SELL", 10)) is not None

    first, second, other = (float(t["qty"]) * float(t["price"]) * float(t["fees_pct"]) for t in ctx.portfolio.trades)
    assert first - second == pytest.approx(SCHEDULE.dp_charge, abs=0.005)  # the stock's first sale of the date pays it
    assert other == pytest.approx(first, abs=0.005)  # and another stock pays its own


def test_compare_says_when_two_replays_were_charged_differently():
    made = {
        "fill": "open",
        "locked": "refuse",
        "slippage": "tiered",
        "slippage_scale": 1.0,
        "measured_from": "starting_cash",
    }
    flat = {**made, "charges": "flat"}
    read_in_2026 = {**made, "charges": "schedule 2026-12-25"}
    read_in_2027 = {**made, "charges": "schedule 2027-04-01"}

    assert bt.made_differently([read_in_2026, read_in_2026]) == []
    assert bt.made_differently([flat, read_in_2026]) == ["charges"]
    assert bt.made_differently([read_in_2026, read_in_2027]) == ["charges"]  # a rate change moves the date
    line = bt.differently_line([read_in_2026, read_in_2027])
    assert line is not None and "differ in charges" in line and "before ADR-038" not in line
    old = {"cagr": 0.1}  # a summary from before ADR-038 says nothing, and is read as the flat fee
    assert "charges" in bt.made_differently([old, read_in_2026])
    assert "charges" not in bt.made_differently([old, flat])


@pytest.mark.parametrize("cash", [0.0, -5.0])
def test_a_replay_with_no_cash_stops_before_it_writes_anything(replay, tmp_path, cash):
    with pytest.raises(ValueError, match="buy nothing: pass --cash"):
        bt.simulate(build(replay, date(2026, 7, 8), date(2026, 7, 8), cash=cash), tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_the_run_command_takes_the_conventions_and_the_cash_and_stops_without_cash(replay, monkeypatch, caplog):
    settings = replay[0]
    monkeypatch.setattr(bt.Settings, "from_env", classmethod(lambda cls: settings))
    monkeypatch.setattr(bt, "configure_logging", lambda level: None)
    out = bt.backtests_dir(settings)
    day = ["--from", "2026-07-08", "--to", "2026-07-08"]

    with caplog.at_level(logging.ERROR, logger="stocks_on_the_move.backtest"):
        assert bt.main(["run", *day, "--label", "broke", "--cash", "0"]) == 1
        assert bt.main(["run", *day, "--label", "idle", "--slippage", "flat", "--slippage-scale", "2"]) == 1
    assert "buy nothing: pass --cash" in caplog.text and "does nothing to --slippage flat" in caplog.text
    assert not out.exists()  # neither wrote anything

    old = ["--fill", "close", "--locked", "fill", "--slippage", "flat"]
    assert bt.main(["run", *day, "--label", "old", "--cash", "250000", *old]) == 0
    assert bt.main(["run", *day, "--label", "stress", "--cash", "250000", "--slippage-scale", "3"]) == 0
    params = {
        label: json.loads((out / f"2026-07-08_2026-07-08-{label}" / "params.json").read_text())
        for label in ("old", "stress")
    }
    assert params["old"]["conventions"] == dataclasses.asdict(bt.OLD_CONVENTIONS) and params["old"]["cash"] == 250_000.0
    assert params["stress"]["conventions"] == dataclasses.asdict(bt.Conventions(slippage_scale=3.0))
    rates = {
        label: {t["slippage_pct"] for t in read_table(out / f"2026-07-08_2026-07-08-{label}" / "trades.csv")}
        for label in ("old", "stress")
    }
    assert rates["old"] == {f"{settings.slippage_pct:.6f}"}  # the flat setting on every name
    assert rates["stress"] and all(float(r) >= 3 * 0.0005 for r in rates["stress"])  # three times a tier


# ── daily marks and what the summary measures from (ADR-038) ─────────────


def test_day_marks_hold_the_account_at_each_close_and_keep_a_missing_days_last_close(make_context):
    week_of = business_days(RUN_DAY, 5)  # five sessions ending on the run day
    steady = candles_frame([(10.0, 10.0, 10.0, c, 1_000) for c in (10.0, 11.0, 12.0, 13.0, 14.0)], end=RUN_DAY)
    gappy = candles_frame([(50.0, 50.0, 50.0, c, 1_000) for c in (50.0, 52.0, 54.0, 56.0, 58.0)], end=RUN_DAY)
    gappy = gappy.drop(index=2).reset_index(drop=True)  # no candle on the third session
    _, broker = tiny_replay(make_context, {"STEADY": steady, "GAPPY": gappy})

    marks = bt.day_marks(broker, {"STEADY": 100, "GAPPY": 10}, 1_000.0, week_of)

    assert [m.date for m in marks] == week_of and {m.cash for m in marks} == {1_000.0}
    assert [m.market_value for m in marks] == [
        100 * 10.0 + 10 * 50.0,
        100 * 11.0 + 10 * 52.0,
        100 * 12.0 + 10 * 52.0,  # GAPPY did not trade: it keeps the close of the day before
        100 * 13.0 + 10 * 56.0,
        100 * 14.0 + 10 * 58.0,
    ]
    assert [m.equity for m in marks] == [m.market_value + 1_000.0 for m in marks]
    assert [m.positions for m in marks] == [2] * 5 and marks[0].exposure == pytest.approx(1_500 / 2_500)
    assert [(m.top, round(m.top_share, 4)) for m in marks][-1] == ("STEADY", round(1_400 / 2_980, 4))
    assert bt.day_marks(broker, {}, 1_000.0, week_of[:1])[0] == bt.DayMark(week_of[0], 1_000.0, 0.0, 1_000.0, 0, 0.0)


def test_the_weekly_rows_are_the_daily_rows_of_the_run_dates(replay, tmp_path):
    _, _, _, candles, index_token = replay
    run = build(replay, date(2026, 7, 8), date(2026, 9, 23))
    summary = bt.simulate(run, tmp_path / "out")

    daily = read_table(tmp_path / "out" / "equity_daily.csv")
    weekly = read_table(tmp_path / "out" / "equity.csv")
    by_date = {row["date"]: row for row in daily}
    index_days = [d for d in candles.trading_days(index_token) if run.dates[0] <= d <= run.dates[-1]]
    assert [row["date"] for row in daily] == [d.isoformat() for d in index_days]  # every session, once, in order
    assert len(daily) > 4 * len(weekly)
    assert [by_date[row["date"]] for row in weekly] == weekly  # the same row, whatever the fill
    assert [r["equity"] for r in read_table(tmp_path / "out" / "weekly.csv")] == [r["equity"] for r in weekly]
    # between two run dates nothing trades: the cash and the count stand still while the holdings move
    first, second = (d.isoformat() for d in run.dates[:2])
    between = [row for row in daily if first <= row["date"] < second]
    assert len({row["cash"] for row in between}) == 1 and len({row["market_value"] for row in between}) > 1
    # the daily fall is at least as deep as the weekly one, and the largest holding is a real one
    assert summary["max_drawdown_daily"] <= summary["max_drawdown"] <= 0
    assert summary["max_drawdown_daily_peak"] <= summary["max_drawdown_daily_trough"]
    held = {t["symbol"] for t in read_table(tmp_path / "out" / "trades.csv")}
    assert summary["largest_position_symbol"] in held and 0 < summary["largest_position"] < 0.25
    assert summary["largest_position_date"] in by_date
    assert summary["cost_per_year"] > 0


def test_a_fall_on_the_first_day_is_in_the_return_and_in_both_falls():
    weeks = [week(0, 95.0), week(7, 96.0), week(14, 98.0)]
    days = [(0, 95.0), (1, 93.0), (7, 96.0), (14, 98.0)]
    daily = [bt.DayMark(date(2026, 1, 1) + timedelta(days=n), 0.0, e, e, 5, 1.0, "AAA", 0.3) for n, e in days]

    old = bt.metrics(weeks, [])  # from the first mark, as before ADR-038: the first day is nowhere
    assert old["start_equity"] == 95.0 and old["cagr"] > 0 and old["max_drawdown"] == 0.0

    m = bt.metrics(weeks, [], start=100.0, daily=daily)
    assert m["start_equity"] == 100.0 and m["end_equity"] == 98.0
    assert m["cagr"] == pytest.approx(0.98 ** (365 / 14) - 1, rel=1e-6) and m["cagr"] < 0
    assert m["max_drawdown"] == pytest.approx(-0.05) and m["max_drawdown_daily"] == pytest.approx(-0.07)
    assert (m["max_drawdown_peak"], m["max_drawdown_trough"]) == ("2026-01-01", "2026-01-01")  # the cash it began with
    assert (m["max_drawdown_daily_peak"], m["max_drawdown_daily_trough"]) == ("2026-01-01", "2026-01-02")
    assert m["annual_volatility"] == old["annual_volatility"]  # between weekly marks: the first day is not a week
    assert m["return_over_volatility"] == pytest.approx(m["cagr"] / m["annual_volatility"], rel=1e-3)


def test_one_run_date_has_no_annual_return_and_still_counts_its_fall():
    m = bt.metrics([week(0, 97.0)], [], start=100.0, daily=[bt.DayMark(date(2026, 1, 1), 0.0, 97.0, 97.0, 5, 1.0)])
    assert m["cagr"] == 0.0 and m["max_drawdown"] == pytest.approx(-0.03) == m["max_drawdown_daily"]
    assert (m["largest_position"], m["largest_position_symbol"], m["largest_position_date"]) == (0.0, None, None)


def test_the_largest_position_and_the_cost_of_trading_are_in_the_summary():
    weeks = [week(0, 100.0), week(365, 100.0)]
    daily = [
        bt.DayMark(date(2026, 1, 1), 0.0, 100.0, 100.0, 2, 1.0, "AAA", 0.31),
        bt.DayMark(date(2026, 1, 2), 0.0, 100.0, 100.0, 2, 1.0, "BBB", 0.42),
        bt.DayMark(date(2026, 1, 5), 0.0, 100.0, 100.0, 2, 1.0, "AAA", 0.40),
    ]
    trades = [
        {"qty": 10, "price": "10.0000", "fees_pct": "0.001500", "slippage_pct": "0.010000"},
        {"qty": 5, "price": "20.0000", "fees_pct": "0.001500", "slippage_pct": "0.000500"},
    ]
    m = bt.metrics(weeks, trades, start=100.0, daily=daily)
    assert (m["largest_position"], m["largest_position_symbol"], m["largest_position_date"]) == (
        0.42,
        "BBB",
        "2026-01-02",
    )
    assert m["cost_per_year"] == pytest.approx((100 * 0.0115 + 100 * 0.002) / 100.0, rel=1e-4)  # of mean equity, a year


# ── benchmarks and weekdays (ADR-038) ────────────────────────────────────


@pytest.mark.parametrize(("fill", "start"), [("open", 100.0), ("close", 104.0)])
def test_a_benchmark_is_held_from_the_first_run_dates_quote_and_marked_at_each_close(make_settings, fill, start):
    days = business_days(RUN_DAY, 6)  # Wednesday to Wednesday
    closes = (104.0, 98.0, 96.0, 101.0, 103.0, 110.0)
    index = Instrument(900, "MOMO 30", "NSE", "INDICES", "EQ")
    candles = bt.ReplayCandles({900: candles_frame([(100.0, 111.0, 95.0, c, 0) for c in closes], end=RUN_DAY)})
    settings = make_settings()
    run = bt.Backtest(
        settings,
        StrategyParams.from_settings(settings),
        frozenset(),
        [index],
        candles,
        [days[0], days[-1]],
        "bench",
        bt.Conventions(fill=fill),
        benchmarks=("MOMO 30",),
    )

    fields = bt.benchmark_fields(run, "MOMO 30", days)

    assert fields == {
        "benchmark_momo_30_cagr": round((110.0 / start) ** (365 / 7) - 1, 6),
        "benchmark_momo_30_annual_volatility": 0.0,  # one week is one change: nothing to take a deviation of
        "benchmark_momo_30_max_drawdown_daily": round(96.0 / 104.0 - 1, 6),  # from the first close down to the third
    }
    with pytest.raises(ValueError, match="no candle of the benchmark 'NIFTY 50'"):
        bt.benchmark_start(run, "NIFTY 50")  # not in the instrument list
    early = dataclasses.replace(run, dates=[days[0] - timedelta(days=7), days[-1]])
    with pytest.raises(ValueError, match="no candle of the benchmark 'MOMO 30'"):
        bt.benchmark_start(early, "MOMO 30")  # the cache does not reach the first run date


def test_five_weekdays_are_five_ordinary_results_and_a_combined_one_that_compare_and_the_console_open(
    replay, monkeypatch, capsys
):
    settings = replay[0]
    monkeypatch.setattr(bt.Settings, "from_env", classmethod(lambda cls: settings))
    monkeypatch.setattr(bt, "configure_logging", lambda level: None)
    out = bt.backtests_dir(settings)
    command = ["run", "--from", "2026-07-06", "--to", "2026-07-24", "--label", "five", "--cash", "500000"]

    assert bt.main([*command, "--weekdays", "0,1,2,3,4", "--benchmark", "NIFTY 50"]) == 0

    days = dict(zip(("mon", "tue", "wed", "thu", "fri"), range(6, 11), strict=True))
    names = {wd: f"2026-07-{day:02d}_2026-07-{day + 14:02d}-five-{wd}" for wd, day in days.items()}
    combined_dir = out / "2026-07-06_2026-07-24-five"
    assert {p.name for p in out.iterdir()} == {*names.values(), combined_dir.name}
    summaries = {wd: json.loads((out / name / "summary.json").read_text()) for wd, name in names.items()}
    for wd, name in names.items():  # each an ordinary result, of its own weekday
        assert {"equity.csv", "equity_daily.csv", "weekly.csv", "trades.csv", "refusals.csv", "params.json"} <= {
            p.name for p in (out / name).iterdir()
        }
        assert (summaries[wd]["weekday"], summaries[wd]["weeks"], summaries[wd]["label"]) == (wd, 3, f"five-{wd}")
        assert json.loads((out / name / "params.json").read_text())["benchmarks"] == ["NIFTY 50"]
        assert {k for k in summaries[wd] if k.startswith("benchmark_")} == {
            "benchmark_nifty_50_cagr",
            "benchmark_nifty_50_annual_volatility",
            "benchmark_nifty_50_max_drawdown_daily",
        }
    combined = json.loads((combined_dir / "summary.json").read_text())
    assert [p.name for p in combined_dir.iterdir()] == ["summary.json"]
    cagrs = {wd: s["cagr"] for wd, s in summaries.items()}
    assert combined["cagr_mean"] == pytest.approx(sum(cagrs.values()) / 5, abs=1e-6)
    assert (combined["cagr_worst"], combined["cagr_worst_weekday"]) == min((c, wd) for wd, c in cagrs.items())
    assert (combined["cagr_best"], combined["cagr_best_weekday"]) == max((c, wd) for wd, c in cagrs.items())
    assert combined["max_drawdown_daily"] == min(s["max_drawdown_daily"] for s in summaries.values())
    assert combined["largest_position"] == max(s["largest_position"] for s in summaries.values())
    assert combined["largest_position_symbol"] and combined["largest_position_weekday"] in days
    assert (combined["weekday"], combined["replays"], combined["label"]) == ("mon,tue,wed,thu,fri", 5, "five")
    assert (combined["from"], combined["to"], combined["fill"]) == ("2026-07-06", "2026-07-24", "open")
    assert combined["source"] == "kite" and "store" not in combined and "gaps" not in combined
    assert all(not isinstance(v, (dict, list)) for v in combined.values())  # each field one plain value
    printed = capsys.readouterr().out
    assert "five-mon" in printed and "cagr_mean" in printed

    # compare opens the combined result beside a weekday's
    assert bt.main(["compare", "five", "five-wed"]) == 0
    printed = capsys.readouterr().out
    # each under its own note, which says what it is a replay of
    assert printed.splitlines()[:2] == [f"five: {combined['note']}", f"five-wed: {summaries['wed']['note']}"]
    assert summaries["wed"]["note"].startswith(bt.SUMMARY_NOTE)
    rows = {line.split()[0]: line.split()[1:] for line in printed.splitlines()[2:] if not line.startswith(" ")}
    assert rows["source"] == ["kite", "kite"] and "store" not in rows
    assert rows["cagr_mean"] == [f"{combined['cagr_mean']:.4f}", "-"] and rows["cagr"][0] == "-"
    assert rows["weekday"] == ["mon,tue,wed,thu,fri", "wed"] and rows["benchmark_nifty_50_cagr"][0] == "-"
    assert "Not made the same way" not in printed

    # and so does the console
    client = TestClient(create_app(Configuration(settings, {}, {}), allowed_hosts=["testserver"]))
    page = client.get("/research")
    assert page.status_code == 200 and ">five<" in page.text and ">five-mon<" in page.text
    assert "cagr_mean" in page.text and "Not made the same way" not in page.text
    for name in (combined_dir.name, names["mon"]):
        assert client.get(f"/research/{name}").status_code == 200
    assert "cagr_worst_weekday" in client.get(f"/research/{combined_dir.name}").text


def other_sources(out: Path) -> dict[str, bytes]:
    """A result's directory as a replay of a store left it; every file of it, byte for byte."""
    (out / "state").mkdir(parents=True)
    (out / "summary.json").write_text(json.dumps({"label": "theirs", "source": "nse", "store": "a digest"}))
    (out / "events.csv").write_text("a store's events\n")
    (out / "state" / "trades_ledger.csv").write_text("a store's ledger\n")
    return {str(p.relative_to(out)): p.read_bytes() for p in sorted(out.rglob("*")) if p.is_file()}


def test_a_replay_of_the_cache_does_not_write_over_a_result_of_a_store_and_replaces_one_of_its_own(
    replay, monkeypatch, caplog
):
    """ADR-039: a result's directory is named by its dates and its label, and by nothing of its source."""
    settings = replay[0]
    monkeypatch.setattr(bt.Settings, "from_env", classmethod(lambda cls: settings))
    monkeypatch.setattr(bt, "configure_logging", lambda level: None)
    out = bt.backtests_dir(settings)
    day = ["--from", "2026-07-08", "--to", "2026-07-08", "--cash", "250000"]
    taken = out / "2026-07-08_2026-07-08-taken"
    before = other_sources(taken)

    with caplog.at_level(logging.ERROR, logger="stocks_on_the_move.backtest"):
        assert bt.main(["run", *day, "--label", "taken"]) == 1
    assert {str(p.relative_to(taken)): p.read_bytes() for p in sorted(taken.rglob("*")) if p.is_file()} == before
    assert [p.name for p in out.iterdir()] == [taken.name]  # and nothing else was written
    assert f"A result of a store of NSE's daily files is already in {taken}. " in caplog.text
    assert "This replay is of the Kite cache and would replace it" in caplog.text
    assert "Nothing is written. Pass another --label" in caplog.text

    # other dates under the same label name another directory, and go ahead
    week_later = ["--from", "2026-07-15", "--to", "2026-07-15", "--cash", "250000"]
    assert bt.main(["run", *week_later, "--label", "taken"]) == 0
    assert (taken / "events.csv").read_text() == "a store's events\n"

    # a summary that names no source was written when the cache was the one source: it is the cache's, and replaced
    old = out / "2026-07-08_2026-07-08-old"
    old.mkdir()
    (old / "summary.json").write_text(json.dumps({"label": "stale", "cagr": 0.1}))
    assert bt.main(["run", *day, "--label", "old"]) == 0
    first = json.loads((old / "summary.json").read_text())
    assert (first["label"], first["source"]) == ("old", "kite")
    # and so is one that names the cache, as every replay of it has been
    (old / "summary.json").write_text(json.dumps({**first, "label": "stale"}))
    assert bt.main(["run", *day, "--label", "old"]) == 0
    assert json.loads((old / "summary.json").read_text()) == first


@pytest.mark.parametrize(
    "name",
    ["2026-07-10_2026-07-24-five-fri", "2026-07-06_2026-07-24-five"],
    ids=["the last weekday's", "the combined's"],
)
def test_a_command_by_weekday_over_the_cache_looks_at_every_directory_before_it_writes_one(
    replay, monkeypatch, caplog, name
):
    settings = replay[0]
    monkeypatch.setattr(bt.Settings, "from_env", classmethod(lambda cls: settings))
    monkeypatch.setattr(bt, "configure_logging", lambda level: None)
    out = bt.backtests_dir(settings)
    before = other_sources(out / name)
    command = ["run", "--from", "2026-07-06", "--to", "2026-07-24", "--label", "five", "--cash", "500000"]

    with caplog.at_level(logging.ERROR, logger="stocks_on_the_move.backtest"):
        assert bt.main([*command, "--weekdays", "0,1,2,3,4"]) == 1
    assert [p.name for p in out.iterdir()] == [name]  # Monday's replay was not begun
    held = {str(p.relative_to(out / name)): p.read_bytes() for p in sorted((out / name).rglob("*")) if p.is_file()}
    assert held == before and f"A result of a store of NSE's daily files is already in {out / name}. " in caplog.text


def test_a_combined_summary_stands_alone_in_its_directory(tmp_path):
    out = tmp_path / "2026-07-06_2026-07-24-five"
    out.mkdir()
    for name in ("equity.csv", "trades.csv", "events.csv", "closures.csv", "params.json"):
        (out / name).write_text("left by a plain replay of the same label\n")
    (out / "state").mkdir()

    bt.write_combined(out, {"label": "five", "cagr_mean": 0.1})

    assert sorted(p.name for p in out.iterdir()) == ["state", "summary.json"]
    assert json.loads((out / "summary.json").read_text()) == {"label": "five", "cagr_mean": 0.1}


def test_a_benchmark_the_cache_does_not_hold_stops_the_run_before_it_writes(replay, monkeypatch, caplog):
    settings = replay[0]
    monkeypatch.setattr(bt.Settings, "from_env", classmethod(lambda cls: settings))
    monkeypatch.setattr(bt, "configure_logging", lambda level: None)
    command = ["run", "--from", "2026-07-08", "--to", "2026-07-08", "--label", "b", "--cash", "500000"]
    with caplog.at_level(logging.ERROR, logger="stocks_on_the_move.backtest"):
        assert bt.main([*command, "--benchmark", "NIFTY MIDCAP 150"]) == 1
    assert "no instrument named 'NIFTY MIDCAP 150'" in caplog.text
    assert not bt.backtests_dir(settings).exists()


# ── metrics ──────────────────────────────────────────────────────────────


def week(day: int, equity: float, positions: int = 5) -> bt.WeekResult:
    return bt.WeekResult(
        date(2026, 1, 1) + __import__("datetime").timedelta(days=day),
        0.0,
        equity,
        equity,
        positions,
        1.0,
        True,
        10,
        0,
        0,
        False,
    )


def test_metrics_on_a_known_series():
    weeks = [week(0, 100.0), week(7, 110.0), week(14, 99.0), week(21, 120.0)]
    m = bt.metrics(weeks, [{"qty": 10, "price": 12.0}])
    assert m["cagr"] == pytest.approx(1.2 ** (365 / 21) - 1, rel=1e-6)
    assert m["max_drawdown"] == pytest.approx(99 / 110 - 1, rel=1e-6)
    assert (m["max_drawdown_peak"], m["max_drawdown_trough"]) == ("2026-01-08", "2026-01-15")
    assert m["weeks"] == 4 and m["trades"] == 1 and m["avg_positions"] == 5.0
    assert m["annual_volatility"] > 0 and m["return_over_volatility"] > 0


def test_metrics_on_one_flat_week_do_not_divide_by_zero():
    m = bt.metrics([week(0, 100.0)], [])
    assert m["cagr"] == 0.0 and m["annual_volatility"] == 0.0 and m["return_over_volatility"] is None
    assert m["max_drawdown"] == 0.0 and m["turnover_per_year"] == 0.0


# ── warm-up ──────────────────────────────────────────────────────────────


def test_warm_cache_chunks_long_requests_and_merges_into_the_cache(make_settings, tmp_path):
    settings = make_settings(cache_dir=tmp_path / "cache")
    broker = FakeBroker()
    broker.add_equity("AAA", 1, trending_closes(30), end=date(2026, 9, 12))
    broker._instruments.append(Instrument(256265, "NIFTY 50", "NSE", "INDICES", "EQ"))
    broker.candles[256265] = make_candles(trending_closes(30, start=20_000.0), end=date(2026, 9, 12))
    broker.add_equity("OUTSIDE", 2, trending_closes(30), end=date(2026, 9, 12))  # not in the universe

    counts = bt.warm_cache(broker, settings, {"AAA"}, history_days=4000, today=date(2026, 9, 12))

    fetched = [c for c in broker.calls if c[0] == "historical_data"]
    assert counts == {"instruments": 3, "tokens": 2, "requests": 6}  # 4000 days is three chunks per token
    assert {c[1][0] for c in fetched} == {1, 256265}
    assert all((c[1][2] - c[1][1]).days < bt.CHUNK_DAYS for c in fetched)
    cached = read_table(tmp_path / "cache" / "1.csv")
    assert len(cached) == 30 and cached[-1]["date"].startswith("2026-09-11")  # 12 Sep 2026 is a Saturday
    assert not (tmp_path / "cache" / "2.csv").exists()
    assert [i.tradingsymbol for i in bt.load_instruments(bt.instruments_path(settings))] == [
        "AAA",
        "NIFTY 50",
        "OUTSIDE",
    ]

    bt.warm_cache(broker, settings, {"AAA"}, history_days=10, today=date(2026, 9, 12))
    assert len(read_table(tmp_path / "cache" / "1.csv")) == 30  # a second warm merges, never duplicates


def test_warm_also_fetches_an_index_named_for_a_benchmark(make_settings, tmp_path, caplog):
    settings = make_settings(cache_dir=tmp_path / "cache")
    broker = FakeBroker()
    broker.add_equity("AAA", 1, trending_closes(30), end=date(2026, 9, 12))
    for token, name in ((256265, "NIFTY 50"), (900, "NIFTY200MOMENTM30")):
        broker._instruments.append(Instrument(token, name, "NSE", "INDICES", "EQ"))
        broker.candles[token] = make_candles(trending_closes(30, start=20_000.0), end=date(2026, 9, 12))

    with caplog.at_level(logging.WARNING, logger="stocks_on_the_move.backtest"):
        counts = bt.warm_cache(
            broker,
            settings,
            {"AAA"},
            history_days=30,
            today=date(2026, 9, 12),
            indices=["NIFTY200MOMENTM30", "NIFTY 50", "NO SUCH INDEX"],
        )

    assert counts["tokens"] == 3  # the regime index is not fetched twice for being named
    assert len(read_table(tmp_path / "cache" / "900.csv")) == len(read_table(tmp_path / "cache" / "256265.csv")) > 0
    assert "'NO SUCH INDEX'" in caplog.text and "nothing fetched" in caplog.text


def test_warm_cache_never_asks_for_or_keeps_a_candle_for_the_day_it_runs(make_settings, tmp_path):
    """A warm-up in market hours would otherwise write that day's unfinished candle into the replay's data (ADR-037)."""
    settings = make_settings(cache_dir=tmp_path / "cache")
    today = date(2026, 9, 16)  # a Wednesday, with a candle of its own at the broker
    broker = FakeBroker()
    broker.add_equity("AAA", 1, trending_closes(30), end=today)
    (tmp_path / "cache").mkdir()
    # what an earlier warm-up or run left: the same history, and a part-day candle for today
    left = make_candles([*trending_closes(30)[:-1], 999.0], end=today)
    pd.DataFrame(left).to_csv(tmp_path / "cache" / "1.csv", index=False)

    bt.warm_cache(broker, settings, {"AAA"}, history_days=100, today=today)

    fetched = [c for c in broker.calls if c[0] == "historical_data"]
    assert max(c[1][2] for c in fetched) == date(2026, 9, 15)
    cached = read_table(tmp_path / "cache" / "1.csv")
    assert len(cached) == 29 and cached[-1]["date"].startswith("2026-09-15")
    assert all(float(row["close"]) != 999.0 for row in cached)


# ── a warm of the index alone (ADR-039) ──────────────────────────────────

NIFTY = Instrument(256265, "NIFTY 50", "NSE", "INDICES", "EQ")
MONDAY_28 = date(2026, 12, 28)  # the day these warms run on; the last candle Kite has is of Thursday the 24th


def kite_with_the_index(sessions: int = 30) -> FakeBroker:
    """Kite with two shares and the NIFTY 50, the index's candles ``sessions`` weekdays back from 2026-12-24."""
    broker = FakeBroker()
    broker.add_equity("AAA", 1, trending_closes(30), end=date(2026, 12, 24))
    broker.add_equity("NEW", 2, trending_closes(30), end=date(2026, 12, 24))
    broker._instruments.append(NIFTY)
    broker.candles[NIFTY.token] = make_candles(
        trending_closes(sessions, start=5000.0, daily=0.0004), end=date(2026, 12, 24)
    )
    return broker


def asked_for(broker: FakeBroker) -> list[tuple[int, date, date]]:
    return [(c[1][0], c[1][1], c[1][2]) for c in broker.calls if c[0] == "historical_data"]


def cache_files(cache: Path, *, but: str = "") -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(cache.iterdir()) if p.name != but}


def a_cache_warmed_some_time_ago(cache: Path) -> None:
    """What a warm of the whole universe left: a list, two shares' candles, the saved universe and a checklist.

    The list names a share Kite has since dropped, and not the one it has since listed.
    """
    cache.mkdir()
    listed = [Instrument(1, "AAA", "NSE", "NSE", "EQ"), Instrument(9, "GONE", "NSE", "NSE", "EQ"), NIFTY]
    bt.save_instruments(cache / bt.INSTRUMENTS_FILE, listed)
    for token in (1, 9):
        pd.DataFrame(make_candles(trending_closes(30), end=date(2026, 9, 11))).to_csv(
            cache / f"{token}.csv", index=False
        )
    (cache / "universe-nifty500.txt").write_text("# saved 2026-09-13\nAAA\nGONE\n")
    (cache / "checked-2026-12-27.txt").write_text("1\n256265\n")


def test_a_warm_of_the_index_alone_fetches_no_share_and_leaves_every_other_file_of_the_cache_as_it_is(
    make_settings, tmp_path
):
    cache = tmp_path / "cache"
    settings = make_settings(cache_dir=cache)
    broker = kite_with_the_index(sessions=4450)  # back to December 2009
    a_cache_warmed_some_time_ago(cache)
    # the index as the cache holds it: a candle older than any Kite gives, one Kite now gives otherwise, and one
    # of the day itself, which an earlier run left
    held = [make_candles([close], end=day)[0] for day, close in ((date(2004, 6, 1), 1500.0), (date(2026, 12, 23), 1.0))]
    pd.DataFrame([*held, *make_candles([2.0], end=MONDAY_28)]).to_csv(cache / "256265.csv", index=False)
    others = cache_files(cache, but="256265.csv")

    counts = bt.warm_cache(broker, settings, {"AAA", "NEW"}, history_days=6400, today=MONDAY_28, index_only=True)

    asked = asked_for(broker)
    assert {token for token, _, _ in asked} == {NIFTY.token}  # no share, though the universe given names both
    assert counts == {"instruments": 3, "tokens": 1, "requests": 4}
    # back to 2010: four requests Kite accepts, one after the other, up to the day before the warm
    assert asked[0][1] == MONDAY_28 - timedelta(days=6400) < date(2010, 1, 1) and asked[-1][2] == date(2026, 12, 27)
    assert all((end - start).days < bt.CHUNK_DAYS for _, start, end in asked)
    assert all(later[1] == earlier[2] + timedelta(days=1) for earlier, later in zip(asked, asked[1:], strict=False))
    # the list, the shares' candles, the saved universe and the checklist are byte for byte what they were
    assert cache_files(cache, but="256265.csv") == others

    rows = read_table(cache / "256265.csv")
    days = [row["date"][:10] for row in rows]
    kites = {c["date"].date().isoformat(): c["close"] for c in broker.candles[NIFTY.token]}
    assert days == sorted(set(days)) and days == ["2004-06-01", *kites]  # the old candle stays, beside all Kite gave
    assert "2010-01-04" in days and days[-1] == "2026-12-24"  # and none of the day itself (ADR-037)
    closes = {row["date"][:10]: float(row["close"]) for row in rows}
    assert closes["2004-06-01"] == 1500.0
    # a candle held for a day Kite answers again is Kite's afterwards, as after any warm
    assert closes["2026-12-23"] == pytest.approx(kites["2026-12-23"]) and closes["2026-12-23"] != 1.0


def test_a_warm_of_the_index_alone_writes_the_instrument_list_where_the_cache_holds_none(make_settings, tmp_path):
    settings = make_settings(cache_dir=tmp_path / "cache")

    bt.warm_cache(kite_with_the_index(), settings, set(), history_days=60, today=MONDAY_28, index_only=True)

    assert [i.tradingsymbol for i in bt.load_instruments(bt.instruments_path(settings))] == ["AAA", "NEW", "NIFTY 50"]
    assert sorted(p.name for p in (tmp_path / "cache").iterdir()) == ["256265.csv", bt.INSTRUMENTS_FILE]


def test_a_warm_of_the_index_alone_also_fetches_an_index_named_beside_it(make_settings, tmp_path):
    settings = make_settings(cache_dir=tmp_path / "cache")
    broker = kite_with_the_index()
    broker._instruments.append(Instrument(900, "NIFTY200MOMENTM30", "NSE", "INDICES", "EQ"))
    broker.candles[900] = make_candles(trending_closes(30, start=20_000.0), end=date(2026, 12, 24))

    counts = bt.warm_cache(
        broker, settings, {"AAA"}, history_days=60, today=MONDAY_28, indices=["NIFTY200MOMENTM30"], index_only=True
    )

    assert counts["tokens"] == 2 and {token for token, _, _ in asked_for(broker)} == {NIFTY.token, 900}
    assert len(read_table(tmp_path / "cache" / "900.csv")) == 30 and not (tmp_path / "cache" / "1.csv").exists()


@pytest.mark.parametrize(
    ("listed", "named", "lacking"),
    [
        (False, [], "'NIFTY 50'"),
        (True, ["NO SUCH INDEX"], "'NO SUCH INDEX'"),
        (False, ["NO SUCH INDEX", "NOR THIS"], "'NIFTY 50', 'NO SUCH INDEX', 'NOR THIS'"),
    ],
    ids=["the regime index", "an index named beside it", "each of them"],
)
def test_a_warm_of_the_index_alone_stops_before_it_writes_when_kites_list_lacks_an_index_it_is_asked_for(
    make_settings, tmp_path, listed, named, lacking
):
    settings = make_settings(cache_dir=tmp_path / "cache")
    broker = kite_with_the_index()
    if not listed:
        broker._instruments.remove(NIFTY)

    with pytest.raises(bt.NoIndexFetched) as stopped:
        bt.warm_cache(broker, settings, {"AAA"}, history_days=60, today=MONDAY_28, indices=named, index_only=True)

    assert str(stopped.value) == f"Kite's list names no {lacking} on NSE: nothing is fetched"
    assert not (tmp_path / "cache").exists() and asked_for(broker) == []  # no list, no candle, no request for one


def test_a_warm_of_the_index_alone_that_kite_gives_no_candle_for_says_so_and_leaves_the_cache_as_it_was(
    make_settings, tmp_path
):
    cache = tmp_path / "cache"
    settings = make_settings(cache_dir=cache)
    a_cache_warmed_some_time_ago(cache)
    pd.DataFrame(make_candles([21_000.0], end=date(2026, 12, 23))).to_csv(cache / "256265.csv", index=False)
    held = cache_files(cache)
    broker = kite_with_the_index()
    broker.candles[NIFTY.token] = []

    said = "Kite gave no candle of NIFTY 50 from 2026-10-29 to 2026-12-27: nothing is written for it"
    with pytest.raises(bt.NoIndexFetched, match=said):
        bt.warm_cache(broker, settings, set(), history_days=60, today=MONDAY_28, index_only=True)
    assert cache_files(cache) == held

    # a warm of the universe says nothing of it, as before, and is not stopped by it
    assert bt.warm_cache(broker, settings, {"AAA"}, history_days=60, today=MONDAY_28)["tokens"] == 2
    assert cache_files(cache, but=bt.INSTRUMENTS_FILE).keys() == held.keys() - {bt.INSTRUMENTS_FILE}


@pytest.fixture
def warm_command(make_settings, monkeypatch, tmp_path):
    """The ``warm`` command on a fixed Monday over a fake Kite: its settings, the broker, each read of NSE's list."""
    settings = make_settings(cache_dir=tmp_path / "cache")
    broker = kite_with_the_index()
    read: list[str] = []

    class Archives:
        def __init__(self, settings) -> None:
            pass

        def symbols(self) -> set[str]:
            read.append("universe")
            return {"AAA"}

    class Monday(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 28, 8, 30, tzinfo=tz)

    monkeypatch.setattr(bt.Settings, "from_env", classmethod(lambda cls: settings))
    monkeypatch.setattr(bt, "configure_logging", lambda level: None)
    monkeypatch.setattr(bt, "authenticate", lambda settings: broker)
    monkeypatch.setattr(bt, "NseArchives", Archives)
    monkeypatch.setattr(bt, "datetime", Monday)
    return settings, broker, read


def test_the_warm_command_for_the_index_alone_reads_no_universe_and_writes_only_the_index(warm_command, caplog):
    settings, broker, read = warm_command
    cache = Path(settings.cache_dir)
    a_cache_warmed_some_time_ago(cache)
    others = cache_files(cache)

    with caplog.at_level(logging.INFO, logger="stocks_on_the_move.backtest"):
        assert bt.main(["warm", "--index-only", "--history-days", "6400"]) == 0

    assert read == []  # NSE's list is neither fetched nor saved again
    asked = asked_for(broker)
    assert {token for token, _, _ in asked} == {NIFTY.token} and len(asked) == 4
    assert asked[0][1] == MONDAY_28 - timedelta(days=6400) and asked[-1][2] == date(2026, 12, 27)
    assert cache_files(cache, but="256265.csv") == others and len(read_table(cache / "256265.csv")) == 30
    assert (
        f"Warm of the index alone: 1 tokens fetched in 4 requests into {cache}. No share was asked for" in caplog.text
    )


def test_the_warm_command_without_the_option_is_as_it_was(warm_command, caplog):
    settings, broker, read = warm_command
    cache = Path(settings.cache_dir)
    a_cache_warmed_some_time_ago(cache)

    with caplog.at_level(logging.INFO, logger="stocks_on_the_move.backtest"):
        assert bt.main(["warm", "--history-days", "60"]) == 0

    assert read == ["universe"]
    assert {token for token, _, _ in asked_for(broker)} == {1, NIFTY.token}  # the universe's share and the index
    # the list is written again, with what Kite lists today
    assert [i.tradingsymbol for i in bt.load_instruments(cache / bt.INSTRUMENTS_FILE)] == ["AAA", "NEW", "NIFTY 50"]
    assert f"Warm: 3 instruments saved, 2 tokens fetched in 2 requests into {cache}" in caplog.text
    assert "the index alone" not in caplog.text


@pytest.mark.parametrize(
    ("lost", "said"),
    [
        ("the index", "Kite's list names no 'NIFTY 50' on NSE: nothing is fetched"),
        ("its candles", "Kite gave no candle of NIFTY 50 from 2023-12-29 to 2026-12-27: nothing is written for it"),
    ],
)
def test_the_warm_command_for_the_index_alone_ends_badly_when_nothing_came(warm_command, caplog, lost, said):
    settings, broker, read = warm_command
    if lost == "the index":
        broker._instruments.remove(NIFTY)
    else:
        broker.candles[NIFTY.token] = []

    with caplog.at_level(logging.INFO, logger="stocks_on_the_move.backtest"):
        assert bt.main(["warm", "--index-only", "--history-days", "1095"]) == 1

    assert said in caplog.text and "Warm of the index alone" not in caplog.text and read == []
    assert not (Path(settings.cache_dir) / "256265.csv").exists()


@pytest.mark.parametrize("where", ["at the login", "in the download"])
@pytest.mark.parametrize(("kites", "code"), KITES_ERRORS, ids=[e.__name__ for e, _ in KITES_ERRORS])
def test_the_warm_command_ends_an_error_of_kites_by_its_type_and_code_and_still_fails(
    warm_command, monkeypatch, caplog, capsys, where, kites, code
):
    settings, broker, read = warm_command
    error = kites("SECRET-MARKER said Kite", code=code)

    def refuse(*args, **kwargs):
        raise error

    if where == "at the login":
        monkeypatch.setattr(bt, "authenticate", refuse)
    else:
        monkeypatch.setattr(broker, "historical_data", refuse)

    with caplog.at_level(logging.DEBUG, logger="stocks_on_the_move"):
        assert bt.main(["warm", "--index-only", "--history-days", "1095"]) == 1  # the command still fails

    assert f"Warm failed: {kites.__name__} (code {code})\nTraceback (most recent call last):" in caplog.text
    assert "in refuse\n" in caplog.text  # the frames say where
    printed = capsys.readouterr()
    assert "SECRET-MARKER" not in caplog.text + printed.out + printed.err  # Python would have printed the text


def test_the_warm_command_interrupted_while_an_error_of_kites_is_handled_leaves_without_it(warm_command, monkeypatch):
    def interrupted(settings):
        try:
            raise PermissionException("SECRET-MARKER said Kite", code=403)
        except PermissionException:
            raise KeyboardInterrupt  # noqa: B904  (the point: Ctrl-C while the error is being handled)

    monkeypatch.setattr(bt, "authenticate", interrupted)
    with pytest.raises(KeyboardInterrupt) as raised:
        bt.main(["warm", "--index-only", "--history-days", "1095"])
    assert raised.value.__context__ is None  # Python prints an error with the ones before it
    assert "SECRET-MARKER" not in "".join(traceback.format_exception(raised.value))


def test_the_warm_command_interrupted_while_its_failure_is_reported_leaves_without_kites_error(
    warm_command, monkeypatch
):
    def refused(settings):
        raise PermissionException("SECRET-MARKER said Kite", code=403)

    def interrupted(error):
        raise KeyboardInterrupt  # as the last line is put together

    monkeypatch.setattr(bt, "authenticate", refused)
    monkeypatch.setattr(bt, "traced", interrupted)
    with pytest.raises(KeyboardInterrupt) as raised:
        bt.main(["warm", "--index-only", "--history-days", "1095"])
    assert raised.value.__context__ is None
    assert "SECRET-MARKER" not in "".join(traceback.format_exception(raised.value))


def test_the_warm_command_whose_console_cannot_be_written_prints_nothing_of_the_error_being_handled(
    warm_command, monkeypatch, capsys
):
    class ClosedPipe(io.StringIO):
        def write(self, text: str) -> int:
            raise BrokenPipeError(errno.EPIPE, "Broken pipe")

    def refused(settings):
        try:
            raise PermissionException("SECRET-MARKER said Kite", code=403)
        except PermissionException:
            logging.getLogger("stocks_on_the_move.kite_auth").error("logged while the error is handled")
            raise

    console = ConsoleHandler(ClosedPipe())
    package = logging.getLogger("stocks_on_the_move")
    monkeypatch.setattr(package, "handlers", [console])
    monkeypatch.setattr(bt, "authenticate", refused)

    assert bt.main(["warm", "--index-only", "--history-days", "1095"]) == 1

    printed = capsys.readouterr()
    assert "SECRET-MARKER" not in printed.out + printed.err
    assert printed.err.count("a line for the console could not be written (BrokenPipeError)") == 1


# ── the command ──────────────────────────────────────────────────────────


def test_compare_table_lines_up_the_summaries():
    a = {"label": "a", "from": "2021-01-06", "to": "2026-09-09", "weeks": 296, "cagr": 0.1234, "max_drawdown": -0.2}
    b = {"label": "book", "from": "2021-01-06", "to": "2026-09-09", "weeks": 296, "cagr": 0.2, "max_drawdown": -0.15}
    table = bt.compare_table([a, b]).splitlines()
    assert table[0].split() == ["a", "book"]
    cagr = next(line for line in table if line.startswith("cagr"))
    assert cagr.split() == ["cagr", "0.1234", "0.2000"]
    rows = {line.split()[0]: line.split()[1:] for line in table[1:]}
    # summaries written before ADR-038 say nothing of how they were made: read as the old conventions
    assert (rows["fill"], rows["locked"], rows["slippage"]) == (["close", "close"], ["fill", "fill"], ["flat", "flat"])
    assert rows["measured_from"] == ["first_mark", "first_mark"] and rows["weekday"] == ["-", "-"]
    assert rows["annual_volatility"] == ["-", "-"]  # a dash where a summary has no such field
    assert "max_drawdown_daily" not in rows and "cagr_mean" not in rows  # no summary has them
    assert rows["source"] == ["kite", "kite"] and "store" not in rows  # one that names no source is of the cache
    assert bt.differently_line([a, b]) is None


def test_compare_names_what_two_summaries_made_differently_differ_in():
    old = {"label": "old", "from": "2021-01-06", "to": "2026-09-09", "weeks": 296, "cagr": 0.21}
    new = {
        **old,
        "label": "new",
        "cagr": 0.09,
        **{"fill": "open", "locked": "refuse", "slippage": "tiered", "slippage_scale": 1.0, "charges": "flat"},
        "weekday": "wed",
        "measured_from": "starting_cash",
        "max_drawdown_daily": -0.31,
        "refused_locked_buys": 4,
        "benchmark_nifty_50_cagr": 0.12,
    }
    assert bt.made_differently([old, new]) == ["fill", "locked", "slippage", "measured_from"]
    line = bt.differently_line([old, new])
    assert line is not None and "differ in fill, locked, slippage, measured_from" in line
    assert "before ADR-038" in line  # one of them does not say, and the line says what it is read as
    friday = {**new, "label": "fri", "weekday": "fri"}
    assert bt.differently_line([new, friday]) is None  # another weekday is another replay, not another convention
    stressed = {**new, "label": "x3", "slippage_scale": 3.0}
    line = bt.differently_line([new, stressed])
    assert line is not None and "differ in slippage_scale" in line and "before ADR-038" not in line

    rows = {r.split()[0]: r.split()[1:] for r in bt.compare_table([old, new]).splitlines()[1:]}
    assert rows["fill"] == ["close", "open"] and rows["weekday"] == ["-", "wed"]
    assert rows["max_drawdown_daily"] == ["-", "-0.3100"] and rows["refused_locked_buys"] == ["-", "4"]
    assert rows["benchmark_nifty_50_cagr"] == ["-", "0.1200"]


def test_the_console_reads_an_older_summary_as_compare_does():
    assert research.MADE_FIELDS == bt.BEFORE_ADR_038  # ADR-031 keeps the console from importing the backtest
    assert research.SOURCE_FIELDS == bt.BEFORE_ADR_039  # and a summary that names no source is of the cache in both
    assert research.STORE_FIELDS[:-1] == bt.STORE_ROWS  # the console also lists the days of the gaps


def test_weekdays_are_parsed_once_each_in_the_order_given():
    assert bt._weekdays("0,1,2,3,4") == [0, 1, 2, 3, 4] and bt._weekdays("4,2") == [4, 2]
    for bad in ("", "1,1", "7", "mon", "1,,2"):
        with pytest.raises(bt.argparse.ArgumentTypeError):
            bt._weekdays(bad)


def test_run_refuses_without_a_warm_cache(make_settings, tmp_path):
    settings = make_settings(cache_dir=tmp_path / "empty")
    with pytest.raises(FileNotFoundError, match="warm"):
        bt._build(settings, date(2026, 1, 1), date(2026, 2, 1), "x", [])


def test_run_dates_needs_a_full_index_history_before_the_first_date():
    days = [date(2025, 1, 1) + __import__("datetime").timedelta(days=i) for i in range(250)]
    assert bt.first_feasible_date(days, StrategyParams()) == days[200]
    assert bt.first_feasible_date(days[:200], StrategyParams()) is None


def test_build_starts_where_the_cache_can_judge_the_regime_and_warns_on_a_weekend_weekday(replay, caplog):
    settings, _, _, candles, index_token = replay
    earliest = bt.first_feasible_date(candles.trading_days(index_token), StrategyParams.from_settings(settings))
    assert earliest is not None and earliest > date(2025, 10, 1)

    with caplog.at_level(logging.WARNING, logger="stocks_on_the_move.backtest"):
        run = bt._build(settings, date(2025, 10, 1), date(2026, 9, 23), "x", [])
    assert run.dates[0] >= earliest and "starting at" in caplog.text
    assert run.dates[0].weekday() == WEDNESDAY

    caplog.clear()
    saturday = settings.model_copy(update={"trading_weekday": 5})
    with (
        caplog.at_level(logging.WARNING, logger="stocks_on_the_move.backtest"),
        pytest.raises(ValueError, match="no run dates"),
    ):
        bt._build(saturday, date(2026, 8, 5), date(2026, 9, 23), "x", [])
    assert "weekend day" in caplog.text


def test_compare_prefers_the_newest_result_with_a_label(make_settings, tmp_path):
    settings = make_settings(runs_dir=tmp_path / "runs")
    older = tmp_path / "runs" / "backtests" / "2023-11-12_2026-02-01-blend"
    newer = tmp_path / "runs" / "backtests" / "2022-07-13_2026-09-09-blend"
    for d, stamp in ((older, 1_000), (newer, 2_000)):
        d.mkdir(parents=True)
        (d / "summary.json").write_text(json.dumps({"label": "blend", "weeks": stamp}))
        os.utime(d / "summary.json", (stamp, stamp))
    assert bt.find_summary(settings, "blend") == newer / "summary.json"
