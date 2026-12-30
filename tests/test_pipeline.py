"""The strategy above the pure helpers, run against FakeBroker and a frozen clock (ADR-008)."""

from __future__ import annotations

import csv
import dataclasses
import json
import logging
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from fakes import EVEN_WEEK_WEDNESDAY, FULL_HISTORY, LAST_SESSION, FakeBroker, make_candles, trending_closes
from stocks_on_the_move import pipeline as m
from stocks_on_the_move.backtest import parse_overrides
from stocks_on_the_move.broker import Instrument, Order, Quote
from stocks_on_the_move.candles import CandleStore
from stocks_on_the_move.charges import charges
from stocks_on_the_move.context import Fill, RunContext, build_token_cache, token_of
from stocks_on_the_move.execution import ltp_map, safe_buy, safe_sell
from stocks_on_the_move.ledger import (
    TRADE_COLUMNS,
    init_cash_balance,
    last_resize_date,
    load_state,
    read_portfolio,
    save_state,
    write_portfolio,
)
from stocks_on_the_move.params import StrategyParams
from stocks_on_the_move.pipeline import (
    gather_snapshots,
    prune_portfolio,
    raise_cash_if_needed,
    rank_step,
    resize_positions,
    run,
)
from stocks_on_the_move.reporting import EXIT_COLUMNS, SIZING_COLUMNS
from stocks_on_the_move.rules import RankItem, RegimeReadError
from stocks_on_the_move.settings import Settings, SettingsError
from stocks_on_the_move.universe import NO_BANDS, PriceBands, StaticUniverse

TODAY = EVEN_WEEK_WEDNESDAY.date()
NIFTY = Instrument(256265, "NIFTY 50", "NSE", "INDICES", "EQ")
LOG = "stocks_on_the_move"  # the package logger: the pipeline's lines come from several modules now


def ledger_rows(path: str) -> list[dict]:
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def rank(symbol: str, *, close: float = 100.0, ma100: float = 90.0) -> RankItem:
    return RankItem(symbol, 0.5, 0.3, 0.9, close, ma100)


def booked(fill: Fill | None) -> float:
    """The price a trade was booked at; fails the test when nothing was sent (ADR-019)."""
    assert fill is not None
    return fill.price


# ── prices and tokens ────────────────────────────────────────────────────


def test_ltp_map_strips_the_exchange_prefix(ctx):
    ctx.broker.ltps.update({"NSE:TCS": 100.0, "NSE:INFY": 50.0})
    assert ltp_map(ctx.broker, ["TCS", "INFY", "NOPE"]) == {"TCS": 100.0, "INFY": 50.0}
    assert ltp_map(ctx.broker, []) == {}
    assert not ctx.broker.calls[-1:] or ctx.broker.calls[-1][0] == "ltp"


def test_token_of_uses_the_cache_then_the_instruments_then_fails(ctx):
    ctx.broker.add_equity("TCS", 11, [100, 101], end=LAST_SESSION)
    ctx.broker._instruments.append(NIFTY)
    build_token_cache(ctx)
    assert ctx.tokens["NSE:TCS"] == 11
    assert token_of(ctx, "TCS", "NSE") == 11
    assert token_of(ctx) == NIFTY.token  # the regime index by default
    with pytest.raises(KeyError, match="NSE:NOPE"):
        token_of(ctx, "NOPE", "NSE")


# ── orders ───────────────────────────────────────────────────────────────


def test_market_buy_books_the_trade_the_cash_and_the_ledger_row(ctx):
    init_cash_balance(ctx)
    ctx.broker.ltps["NSE:TCS"] = 100.0
    ctx.portfolio.cash = 10_000.0

    assert booked(safe_buy(ctx, "TCS", 10)) == 100.0

    assert ctx.broker.orders == [Order("TCS", "BUY", 10, "MARKET")]
    cost = 1_000 * (1 + ctx.settings.slippage_pct) + charges("BUY", 1_000.0)  # the schedule, not FEES_PCT (ADR-040)
    assert ctx.portfolio.cash == pytest.approx(10_000 - cost)
    (row,) = ledger_rows(ctx.settings.trades_ledger_file)
    assert (row["side"], row["symbol"], row["qty"], row["price"]) == ("BUY", "TCS", "10", "100.0000")
    assert row["timestamp"] == EVEN_WEEK_WEDNESDAY.isoformat(timespec="seconds")


def test_buy_is_refused_when_cash_is_short(ctx, caplog):
    init_cash_balance(ctx)
    ctx.broker.ltps["NSE:TCS"] = 100.0
    ctx.portfolio.cash = 500.0
    with caplog.at_level(logging.INFO, logger=LOG):
        assert safe_buy(ctx, "TCS", 10) is None
    assert ctx.broker.orders == []
    assert ctx.portfolio.cash == 500.0
    assert "Not enough cash" in caplog.text


def test_market_sell_credits_cash_net_of_friction(ctx):
    init_cash_balance(ctx)
    ctx.broker.ltps["NSE:TCS"] = 100.0
    ctx.portfolio.cash = 0.0
    assert booked(safe_sell(ctx, "TCS", 10)) == 100.0
    assert ctx.broker.orders == [Order("TCS", "SELL", 10, "MARKET")]
    proceeds = 1_000 * (1 - ctx.settings.slippage_pct) - charges("SELL", 1_000.0, dp_due=True)
    assert ctx.portfolio.cash == pytest.approx(proceeds)


def test_no_market_series_trade_with_limit_orders_at_the_top_of_the_book(ctx):
    init_cash_balance(ctx)
    ctx.broker.quotes["NSE:IDEA-BE"] = Quote(last_price=10.0, best_bid=9.9, best_ask=10.1)
    ctx.broker.quotes["NSE:THIN-BZ"] = Quote(last_price=5.0, best_bid=None, best_ask=None)

    assert booked(safe_buy(ctx, "IDEA-BE", 100)) == 10.1
    assert booked(safe_sell(ctx, "IDEA-BE", 100)) == 9.9
    assert booked(safe_sell(ctx, "THIN-BZ", 10)) == 5.0  # empty book: last price

    assert ctx.broker.orders == [
        Order("IDEA-BE", "BUY", 100, "LIMIT", limit_price=10.1),
        Order("IDEA-BE", "SELL", 100, "LIMIT", limit_price=9.9),
        Order("THIN-BZ", "SELL", 10, "LIMIT", limit_price=5.0),
    ]


def test_a_trade_without_a_price_is_skipped_with_a_warning(ctx, caplog):
    init_cash_balance(ctx)
    with caplog.at_level(logging.WARNING, logger=LOG):
        assert safe_buy(ctx, "GHOST", 5) is None
        assert safe_sell(ctx, "GHOST", 5) is None
    assert ctx.broker.orders == []
    assert caplog.text.count("No price for GHOST") == 2


def test_tiny_quantities_are_ignored(ctx):
    assert safe_buy(ctx, "TCS", 0) is None
    assert safe_sell(ctx, "TCS", 0) is None
    assert ctx.broker.calls == []


def test_trade_lines_keep_the_paper_label(make_context, caplog):
    # the second order is a live one, which needs its row; the mode is named, as ADR-042 asks of a live test
    ctx = make_context(artifacts=True, reconcile="off")
    init_cash_balance(ctx)
    ctx.broker.ltps["NSE:TCS"] = 100.0
    with caplog.at_level(logging.INFO, logger=LOG):
        safe_buy(ctx, "TCS", 1)
        ctx.paper = False
        safe_sell(ctx, "TCS", 1)
    assert "PAPER BUY TCS" in caplog.text
    assert "SELL TCS" in caplog.text and "PAPER SELL" not in caplog.text


# ── exits ────────────────────────────────────────────────────────────────


def test_prune_sells_unranked_holdings_and_skips_on_an_empty_ranking(make_context, caplog):
    broker = FakeBroker()
    broker.add_equity("KEEP", 1, trending_closes(120, daily=0.002), end=LAST_SESSION)
    broker.add_equity("DROP", 2, trending_closes(120, daily=0.002), end=LAST_SESSION)
    ctx = make_context(broker, cut_off_pct=1.0)
    init_cash_balance(ctx)
    build_token_cache(ctx)
    ctx.portfolio.positions = {"KEEP": 5, "DROP": 3}

    prune_portfolio(ctx, [rank("KEEP")])

    assert [(o.symbol, o.side, o.quantity) for o in broker.orders] == [("DROP", "SELL", 3)]
    assert ctx.portfolio.positions == {"KEEP": 5}
    assert ctx.portfolio.sold == {"DROP"}

    with caplog.at_level(logging.WARNING, logger=LOG):
        prune_portfolio(ctx, [])
    assert "Ranking empty" in caplog.text
    assert ctx.portfolio.positions == {"KEEP": 5}


# ── resize and cash management ───────────────────────────────────────────


def test_resize_skips_when_the_last_one_was_under_twelve_days_ago_unless_forced(make_context):
    for forced in (False, True):
        broker = FakeBroker()
        broker.add_equity("AAA", 1, trending_closes(120), end=LAST_SESSION)
        ctx = make_context(broker, force_resize=forced)
        save_state(ctx.settings.state_file, {"last_resize_date": (TODAY - timedelta(days=7)).isoformat()})
        init_cash_balance(ctx)
        build_token_cache(ctx)
        ctx.portfolio.positions = {"AAA": 1000}
        resize_positions(ctx, bull=True)
        touched = any(c[0] in ("ltp", "historical_data", "place_order") for c in broker.calls)
        assert touched is forced
        # forcing rewrites the date; skipping leaves it
        expected = TODAY if forced else TODAY - timedelta(days=7)
        assert last_resize_date(load_state(ctx.settings.state_file)) == expected


def test_resize_is_due_with_no_record_or_twelve_days_after_the_last_and_writes_the_date(make_context):
    for last, due in ((None, True), (TODAY - timedelta(days=12), True), (TODAY - timedelta(days=11), False)):
        broker = FakeBroker()
        broker.add_equity("AAA", 1, trending_closes(120), end=LAST_SESSION)
        ctx = make_context(broker, artifacts=True)
        if last is not None:
            save_state(ctx.settings.state_file, {"last_resize_date": last.isoformat(), "note": "kept"})
        init_cash_balance(ctx)
        build_token_cache(ctx)
        ctx.portfolio.positions = {"AAA": 1000}
        resize_positions(ctx, bull=True)
        meta = json.loads((ctx.artifacts.path / "run.json").read_text())
        assert meta["resize_performed"] is due
        assert meta["last_resize_date_before"] == (last.isoformat() if last else None)
        state = load_state(ctx.settings.state_file)
        if due:
            assert last_resize_date(state) == TODAY and meta["last_resize_date_after"] == TODAY.isoformat()
        else:
            assert last is not None  # only a dated record can be too recent
            assert last_resize_date(state) == last and meta["last_resize_date_after"] == last.isoformat()
        if last is not None:
            assert state["note"] == "kept"  # other keys survive a rewrite


def resize_alone(make_context, *, last: date | None, **settings):
    """Step 9 on a holding far over its target: the context, whether the state file changed, and what run.json says."""
    broker = FakeBroker()
    broker.add_equity("AAA", 1, trending_closes(120), end=LAST_SESSION)
    ctx = make_context(broker, artifacts=True, **settings)
    file = Path(ctx.settings.state_file)
    file.unlink(missing_ok=True)  # an earlier call of the same test may have left one
    if last is not None:
        save_state(str(file), {"last_resize_date": last.isoformat(), "note": "kept"})
    before = file.read_bytes() if file.exists() else None
    init_cash_balance(ctx)
    build_token_cache(ctx)
    ctx.portfolio.positions = {"AAA": 1000}
    resize_positions(ctx, bull=True)
    changed = (file.read_bytes() if file.exists() else None) != before
    return ctx, changed, json.loads((ctx.artifacts.path / "run.json").read_text())


@pytest.mark.parametrize("last", [None, TODAY - timedelta(days=400)], ids=["no state file", "a rebalance long ago"])
def test_an_interval_of_nought_switches_the_rebalance_off(make_context, caplog, last):
    with caplog.at_level(logging.INFO, logger=LOG):
        ctx, changed, meta = resize_alone(make_context, last=last, resize_after_days=0, trim_above_weight=1)

    assert ctx.portfolio.positions == {"AAA": 1000} and ctx.portfolio.intents == [] and not changed
    assert (ctx.artifacts.path / "sizing.csv").read_text() == ",".join(SIZING_COLUMNS) + "\n"
    on = last.isoformat() if last else None
    assert meta["resize_performed"] is False
    assert (meta["last_resize_date_before"], meta["last_resize_date_after"]) == (on, on)
    assert f"Size rebalance off (RESIZE_AFTER_DAYS=0; last on {on or 'no date'})" in caplog.text


@pytest.mark.parametrize("last", [None, TODAY - timedelta(days=1)], ids=["no state file", "a rebalance yesterday"])
def test_force_resize_makes_one_with_the_rebalance_off_and_a_plan_of_it_writes_no_date(make_context, last):
    forced = {"resize_after_days": 0, "trim_above_weight": 1, "force_resize": True}
    plan, changed, meta = resize_alone(make_context, last=last, plan_only=True, **forced)
    assert plan.portfolio.positions["AAA"] < 1000 and not changed  # the sale is planned, and no date written
    assert (meta["resize_performed"], meta["last_resize_date_after"]) == (True, TODAY.isoformat())

    ctx, changed, meta = resize_alone(make_context, last=last, **forced)
    assert ctx.portfolio.positions == plan.portfolio.positions and changed and meta["resize_performed"] is True
    assert last_resize_date(load_state(ctx.settings.state_file)) == TODAY


@pytest.mark.parametrize("days", [1, 12, 28])
def test_a_rebalance_is_due_when_the_last_is_the_interval_old(make_context, days):
    for age, due in ((days, True), (days - 1, False)):
        last = TODAY - timedelta(days=age)
        ctx, changed, meta = resize_alone(make_context, last=last, resize_after_days=days)
        assert meta["resize_performed"] is due and changed is due, (days, age)
        assert (ctx.portfolio.positions["AAA"] < 1000) is due, (days, age)
    assert resize_alone(make_context, last=None, resize_after_days=days)[2]["resize_performed"] is True


@pytest.mark.parametrize("bad", ["-1", "1.5", "nan"])
def test_an_interval_that_is_no_count_of_days_is_refused_by_the_settings_and_by_set(monkeypatch, bad):
    with pytest.raises(ValueError, match="resize_after_days"):
        parse_overrides([f"resize_after_days={bad}"], StrategyParams())
    monkeypatch.setenv("KITE_API_KEY", "k")
    monkeypatch.setenv("KITE_API_SECRET", "s")
    monkeypatch.setenv("RESIZE_AFTER_DAYS", bad)
    with pytest.raises(SettingsError, match="RESIZE_AFTER_DAYS"):
        Settings.from_env()


def test_an_unreadable_state_file_is_a_warning_and_no_date_and_is_not_written_over(make_context, caplog):
    """A run has ended at step 2 by then, unless a record of outside holdings says what the file does not (ADR-053)."""
    ctx = make_context(artifacts=True)
    state = Path(ctx.settings.state_file)
    state.write_text("{not json")
    with caplog.at_level(logging.WARNING, logger=LOG):
        resize_positions(ctx, bull=True)
    assert "Ignoring the state file" in caplog.text and "No size rebalance" in caplog.text
    assert json.loads((ctx.artifacts.path / "run.json").read_text())["resize_performed"] is False
    assert state.read_text() == "{not json"

    Path(ctx.settings.outside_holdings_file).write_text("whatever it holds, it is there")
    resize_positions(ctx, bull=True)
    assert json.loads((ctx.artifacts.path / "run.json").read_text())["resize_performed"] is True
    assert json.loads(state.read_text())["last_resize_date"] == ctx.now().date().isoformat()


def test_resize_sells_down_and_buys_up_toward_atr_targets(make_context):
    broker = FakeBroker()
    broker.add_equity("FAT", 1, trending_closes(120, start=100.0), end=LAST_SESSION)
    broker.add_equity("THIN", 2, trending_closes(120, start=100.0), end=LAST_SESSION)
    ctx = make_context(broker, universe_most_traded=0)  # the step alone, with no ranking
    init_cash_balance(ctx)
    build_token_cache(ctx)
    ctx.portfolio.positions = {"FAT": 1000, "THIN": 1}
    ctx.portfolio.cash = 100_000.0

    resize_positions(ctx, bull=True)

    sides = {(o.symbol, o.side) for o in broker.orders}
    assert sides == {("FAT", "SELL"), ("THIN", "BUY")}
    assert 1 < ctx.portfolio.positions["FAT"] < 1000
    assert ctx.portfolio.positions["THIN"] > 1
    assert ctx.portfolio.positions["FAT"] == ctx.portfolio.positions["THIN"]  # same price series, same target


def test_raise_cash_sells_the_worst_ranked_holding_first(ctx):
    init_cash_balance(ctx)
    ctx.broker.ltps.update({"NSE:BEST": 100.0, "NSE:WORST": 100.0})
    ctx.portfolio.positions = {"BEST": 10, "WORST": 10}
    ctx.portfolio.cash = -500.0

    raise_cash_if_needed(ctx, [rank("BEST"), rank("WORST")])

    assert ctx.broker.orders == [Order("WORST", "SELL", 6, "MARKET")]  # five bring in Rs 483.89 after the DP charge
    assert ctx.portfolio.positions == {"BEST": 10, "WORST": 4}
    proceeds = 600.0 * (1 - ctx.settings.slippage_pct) - charges("SELL", 600.0, dp_due=True)
    assert ctx.portfolio.cash == pytest.approx(-500.0 + proceeds)
    assert ctx.portfolio.cash >= 0


# ── the whole routine ────────────────────────────────────────────────────


def bull_market(drifts: dict[str, float]) -> FakeBroker:
    broker = FakeBroker()
    broker._instruments.append(NIFTY)
    broker.candles[NIFTY.token] = make_candles(trending_closes(260, start=20_000.0, daily=0.001), end=LAST_SESSION)
    for token, (sym, drift) in enumerate(drifts.items(), start=1):
        broker.add_equity(sym, token, trending_closes(260, daily=drift), end=LAST_SESSION)
    return broker


DRIFTS = {"AAA": 0.004, "BBB": 0.003, "CCC": 0.002, "DDD": 0.001, "EEE": 0.0005}


def test_run_buys_the_top_ranked_names_in_a_bull_market(make_context, caplog):
    broker = bull_market(DRIFTS)
    ctx = make_context(broker, cut_off_pct=0.5)  # top 2 of 5
    ctx.universe = StaticUniverse(DRIFTS)

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    buys = [o for o in broker.orders if o.side == "BUY"]
    assert [o.symbol for o in buys] == ["AAA", "BBB"]  # best first, strongest drift ranks highest
    assert all(o.order_type == "MARKET" for o in buys)
    assert set(ctx.portfolio.positions) == {"AAA", "BBB"}
    assert all(q >= 1 for q in ctx.portfolio.positions.values())
    assert read_portfolio(ctx.settings.out_file) == ctx.portfolio.positions
    assert 0 < ctx.portfolio.cash < ctx.settings.starting_cash
    assert [r["side"] for r in ledger_rows(ctx.settings.trades_ledger_file)] == ["BUY", "BUY"]
    assert "→ BULL" in caplog.text
    assert caplog.text.index("Top AAA") < caplog.text.index("Top BBB") < caplog.text.index("Top CCC")
    assert "PAPER BUY AAA" in caplog.text
    assert "Done. Final" in caplog.text


def test_run_sits_out_a_bear_market(make_context, caplog):
    broker = bull_market(DRIFTS)
    broker.candles[NIFTY.token] = make_candles(trending_closes(260, start=20_000.0, daily=-0.002), end=LAST_SESSION)
    ctx = make_context(broker, cut_off_pct=0.5)
    ctx.universe = StaticUniverse(DRIFTS)

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    assert broker.orders == []
    assert ctx.portfolio.positions == {}
    assert "→ BEAR" in caplog.text and "No new buys" in caplog.text


# ── the regime's index read: answered, enough, complete and recent, or the run ends (ADR-041) ──


def index_closes(*, count: int = 260, missing_at: int | None = None) -> list[float]:
    closes = trending_closes(count, start=20_000.0, daily=0.001)
    if missing_at is not None:
        closes[missing_at] = float("nan")
    return closes


def index_fetches(broker: FakeBroker) -> list:
    return [c[1] for c in broker.calls if c[0] == "historical_data" and c[1][0] == NIFTY.token]


def run_refused(ctx: RunContext, caplog) -> RegimeReadError:
    """Run until the index read is refused. By then nothing may have been ranked, ordered or written."""
    with caplog.at_level(logging.ERROR, logger=LOG), pytest.raises(RegimeReadError) as stop:
        run(ctx)
    assert type(stop.value) is RegimeReadError  # the name main() puts in the status: failed:RegimeReadError
    assert f"Index read refused on the '{stop.value.check}' check" in caplog.text
    path, broker = ctx.artifacts.path, ctx.broker
    assert path is not None and isinstance(broker, FakeBroker)
    assert not any((path / f"{name}.csv").exists() for name in ("universe", "ranking", "exits", "orders", "trades"))
    assert "regime" not in json.loads((path / "run.json").read_text())
    assert broker.orders == [] and ctx.portfolio.trades == [] and ctx.snapshots == {}
    assert ledger_rows(ctx.settings.trades_ledger_file) == [] and not Path(ctx.settings.out_file).exists()
    return stop.value


def test_the_index_read_asks_for_a_window_no_calendar_leaves_short(make_context):
    broker = bull_market(DRIFTS)
    ctx = make_context(broker)
    build_token_cache(ctx)

    index, last = m.index_snapshot(ctx)

    ((_, start, end, _),) = index_fetches(broker)
    assert (end - start).days == 390 and end == LAST_SESSION  # 260 candles asked for, with candles.window's pad
    assert (index.rows, last) == (260, LAST_SESSION)


def test_a_run_records_how_much_index_it_read_and_through_which_day(make_context):
    broker = bull_market(DRIFTS)
    ctx = make_context(broker, artifacts=True, cut_off_pct=0.5)
    ctx.universe = StaticUniverse(DRIFTS)

    run(ctx)

    record = json.loads((ctx.artifacts.path / "run.json").read_text())["regime"]
    assert set(record) == {"index_close", "ma200", "bull", "rows", "last_candle"}
    assert (record["rows"], record["last_candle"], record["bull"]) == (260, LAST_SESSION.isoformat(), True)


@pytest.mark.parametrize("days_ago", [7, 1], ids=["a file a week old", "a file checked the day before"])
def test_an_index_refresh_kite_answers_with_nothing_ends_the_run(make_context, caplog, days_ago):
    """The stale file holds 260 candles and would pass for a regime; it is refused because nobody answered for it."""
    broker = bull_market(DRIFTS)
    earlier = EVEN_WEEK_WEDNESDAY - timedelta(days=days_ago)
    before = make_context(broker, now=lambda: earlier)
    build_token_cache(before)
    m.index_snapshot(before)  # an earlier run leaves the index file behind, checked on its own date
    broker.candles[NIFTY.token] = []  # today Kite answers the refresh with no rows
    broker.calls.clear()
    ctx = make_context(broker, artifacts=True, cut_off_pct=0.5)
    ctx.universe = StaticUniverse(DRIFTS)

    stop = run_refused(ctx, caplog)

    assert stop.check == "answered" and "none is served" in str(stop)
    assert isinstance(ctx.candles, CandleStore)
    assert not ctx.candles.checklist_path(TODAY).exists()  # the index is on no checklist for today
    assert len(index_fetches(broker)) == 1
    with pytest.raises(RegimeReadError):
        m.index_snapshot(ctx)
    assert len(index_fetches(broker)) == 2  # a second read asks Kite again


def test_a_stocks_empty_refresh_still_serves_its_cache(make_context):
    """ADR-041 changes the index read alone: a stock Kite has nothing new for is read from its file, as before."""
    broker = FakeBroker()
    closes = trending_closes(FULL_HISTORY)
    broker.add_equity("AAA", 1, closes, end=LAST_SESSION - timedelta(days=7))
    week_before = EVEN_WEEK_WEDNESDAY - timedelta(days=7)
    gather_snapshots(make_context(broker, now=lambda: week_before), broker.instruments("NSE"))
    broker.candles[1] = []  # today Kite answers the refresh with no rows
    ctx = make_context(broker)

    gather_snapshots(ctx, broker.instruments("NSE"))

    snap = ctx.snapshots["AAA"]
    assert snap.error is None and snap.enough_history and snap.last == pytest.approx(closes[-1])
    assert isinstance(ctx.candles, CandleStore)
    assert ctx.candles.checklist_path(TODAY).read_text().split() == ["1"]


def test_an_index_candle_seven_days_old_is_recent_enough(make_context):
    broker = bull_market(DRIFTS)
    week_ago = TODAY - timedelta(days=7)
    broker.candles[NIFTY.token] = make_candles(index_closes(), end=week_ago)
    ctx = make_context(broker, artifacts=True, cut_off_pct=0.5)
    ctx.universe = StaticUniverse(DRIFTS)

    run(ctx)

    record = json.loads((ctx.artifacts.path / "run.json").read_text())["regime"]
    assert (record["rows"], record["last_candle"], record["bull"]) == (260, week_ago.isoformat(), True)
    assert [o.symbol for o in broker.orders] == ["AAA", "BBB"]


def test_an_index_candle_eight_days_old_ends_the_run_before_it_ranks(make_context, caplog):
    broker = bull_market(DRIFTS)
    stale = TODAY - timedelta(days=8)
    broker.candles[NIFTY.token] = make_candles(index_closes(), end=stale)
    ctx = make_context(broker, artifacts=True, cut_off_pct=0.5)
    ctx.universe = StaticUniverse(DRIFTS)

    stop = run_refused(ctx, caplog)

    assert stop.check == "recent" and f"more than 7 days before the run's date, {TODAY}" in str(stop)
    assert f"(candles: 260, last candle: {stale}, closes missing: 0)" in caplog.text


@pytest.mark.parametrize(
    ("closes", "check", "read"),
    [
        (index_closes(count=199), "enough", "candles: 199, last candle: 2026-09-15, closes missing: 0"),
        (index_closes(missing_at=-120), "complete", "candles: 260, last candle: 2026-09-15, closes missing: 1"),
        (index_closes(missing_at=-1), "complete", "candles: 260, last candle: 2026-09-15, closes missing: 1"),
    ],
    ids=["199 candles", "a close missing", "the last close missing"],
)
def test_an_index_frame_that_is_short_or_has_a_close_missing_ends_the_run(make_context, caplog, closes, check, read):
    broker = bull_market(DRIFTS)
    broker.candles[NIFTY.token] = make_candles(closes, end=LAST_SESSION)
    ctx = make_context(broker, artifacts=True, cut_off_pct=0.5)
    ctx.universe = StaticUniverse(DRIFTS)

    stop = run_refused(ctx, caplog)

    assert stop.check == check and read in caplog.text


def test_an_index_fetch_that_raises_ends_the_run_under_the_brokers_own_error(make_context):
    """A stock's failed fetch is an error row; the index's ends the run, as it did before ADR-041."""

    class IndexDown(FakeBroker):
        def historical_data(self, token, *args, **kwargs):
            if token == NIFTY.token:
                raise ConnectionError("the historical endpoint is down")
            return super().historical_data(token, *args, **kwargs)

    source = bull_market(DRIFTS)
    broker = IndexDown(instruments=source.instruments("NSE"), candles=source.candles, ltp=source.ltps)
    ctx = make_context(broker, artifacts=True, cut_off_pct=0.5)
    ctx.universe = StaticUniverse(DRIFTS)

    with pytest.raises(ConnectionError, match="the historical endpoint is down"):
        run(ctx)

    assert broker.orders == [] and not (ctx.artifacts.path / "ranking.csv").exists()
    assert isinstance(ctx.candles, CandleStore) and not ctx.candles.checklist_path(TODAY).exists()


def test_run_kill_switch_liquidates_everything(make_context):
    broker = FakeBroker(ltp={"NSE:AAA": 100.0, "NSE:BBB": 50.0})
    ctx = make_context(broker, kill_switch=True)
    write_portfolio(ctx.settings.portfolio_file, {"AAA": 10, "BBB": 4})

    run(ctx)

    assert broker.orders == [Order("AAA", "SELL", 10, "MARKET"), Order("BBB", "SELL", 4, "MARKET")]
    assert ctx.portfolio.positions == {}
    assert read_portfolio(ctx.settings.out_file) == {}
    slip = ctx.settings.slippage_pct
    aaa = 1_000.0 * (1 - slip) - charges("SELL", 1_000.0, dp_due=True)
    bbb = 200.0 * (1 - slip) - charges("SELL", 200.0, dp_due=True)  # a DP charge for each stock sold (ADR-040)
    assert ctx.portfolio.cash == pytest.approx(ctx.settings.starting_cash + aaa + bbb)


def test_run_aborts_on_an_empty_universe(ctx, caplog):
    ctx.universe = StaticUniverse(())
    with caplog.at_level(logging.ERROR, logger=LOG):
        run(ctx)
    assert "Empty universe" in caplog.text
    assert ctx.broker.orders == []
    assert not any(c[0] == "historical_data" for c in ctx.broker.calls)


def test_env_cashflow_is_booked_once_at_start(make_context):
    ctx = make_context(env_cashflow=2_500.0, cashflow_note="salary")
    init_cash_balance(ctx)
    (row,) = ledger_rows(ctx.settings.cash_ledger_file)
    assert (row["date"], row["amount"], row["note"]) == (TODAY.isoformat(), "2500.00", "salary")
    assert ctx.portfolio.cash == ctx.settings.starting_cash + 2_500.0


# ── ADR-006: reasons and artifacts ───────────────────────────────────────


def read_table(path) -> list[dict]:
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def test_a_candle_fetch_that_throws_is_an_error_row_not_a_crash(make_context):
    class BrokenBroker(FakeBroker):
        def historical_data(self, *args, **kwargs):
            raise RuntimeError("boom")

    broker = BrokenBroker()
    broker.add_equity("X", 1, [1.0], end=LAST_SESSION)
    ctx = make_context(broker, artifacts=True)
    assert rank_step(ctx, broker.instruments("NSE")) == []
    (row,) = read_table(ctx.artifacts.path / "universe.csv")
    assert (row["symbol"], row["status"], row["reason"]) == ("X", "excluded", "error:RuntimeError")
    # the type for the table, and no word of an error that is not the package's own (ADR-050)
    assert (ctx.snapshots["X"].error, ctx.snapshots["X"].error_type) == ("RuntimeError", "RuntimeError")


def test_a_long_gathering_says_how_far_it_has_got_once_a_minute(make_context, caplog):
    broker = FakeBroker()
    for n in range(6):
        broker.add_equity(f"S{n}", n + 1, trending_closes(FULL_HISTORY), end=LAST_SESSION)
    clock = {"now": EVEN_WEEK_WEDNESDAY}
    ctx = make_context(broker, now=lambda: clock["now"])
    store = ctx.candles

    class SlowCandles:
        def get(self, token: int, days: int, *, must_answer: bool = False):
            clock["now"] += timedelta(seconds=25)  # each download takes 25 seconds
            return store.get(token, days, must_answer=must_answer)

    ctx.candles = SlowCandles()

    with caplog.at_level(logging.INFO, logger="stocks_on_the_move.pipeline"):
        gather_snapshots(ctx, broker.instruments("NSE"))

    said = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Candles:")]
    assert said == ["Candles: 3 of 6 names read"]  # 75 s in; the next minute is not up when the last name is read
    assert len(ctx.snapshots) == 6


def test_a_quick_gathering_says_nothing_about_its_progress(make_context, caplog):
    broker = FakeBroker()
    broker.add_equity("AAA", 1, trending_closes(FULL_HISTORY), end=LAST_SESSION)
    ctx = make_context(broker)  # the clock stands still, as it does in every other test
    with caplog.at_level(logging.INFO, logger="stocks_on_the_move.pipeline"):
        gather_snapshots(ctx, broker.instruments("NSE"))
    assert "Candles:" not in caplog.text


def test_gather_covers_the_universe_and_the_holdings_once(make_context):
    broker = FakeBroker()
    broker.add_equity("AAA", 1, trending_closes(FULL_HISTORY), end=LAST_SESSION)
    broker.add_equity("HELD", 2, trending_closes(FULL_HISTORY), end=LAST_SESSION)
    ctx = make_context(broker)
    build_token_cache(ctx)
    ctx.portfolio.positions = {"HELD": 5, "GHOST": 1}  # GHOST has no instrument

    gather_snapshots(ctx, [i for i in broker.instruments("NSE") if i.tradingsymbol == "AAA"])
    fetches = [c for c in broker.calls if c[0] == "historical_data"]

    assert set(ctx.snapshots) == {"AAA", "HELD", "GHOST"}
    assert ctx.snapshots["AAA"].enough_history and ctx.snapshots["HELD"].enough_history
    assert ctx.snapshots["GHOST"].error.startswith("KeyError")
    assert len(fetches) == 2
    gather_snapshots(ctx, broker.instruments("NSE"))  # a second call fetches nothing new
    assert len([c for c in broker.calls if c[0] == "historical_data"]) == 2


def test_a_run_reads_the_close_before_its_date_not_the_run_days_candle(make_context):
    """In market hours the broker has a candle for the run date, part of the way through its day (ADR-037)."""
    closes = trending_closes(FULL_HISTORY)
    crash = closes[-1] / 2  # the run day so far: the name has halved since yesterday's close
    broker = FakeBroker()
    broker.add_equity("AAA", 1, [*closes, crash], end=TODAY, ltp=crash)
    ctx = make_context(broker)
    build_token_cache(ctx)

    gather_snapshots(ctx, broker.instruments("NSE"))

    snap = ctx.snapshots["AAA"]
    assert snap.last == pytest.approx(closes[-1])  # decided on yesterday's close
    assert max(c[1][2] for c in broker.calls if c[0] == "historical_data") == LAST_SESSION
    assert ltp_map(ctx.broker, ["AAA"]) == {"AAA": crash}  # while an order is still priced live


def test_a_second_run_the_same_day_reads_the_cache_and_sees_the_same_candles(make_context, tmp_path):
    """The plan run and the live run after it: one download, identical data (ADR-037)."""
    closes = trending_closes(FULL_HISTORY)
    broker = FakeBroker()
    broker.add_equity("AAA", 1, closes, end=LAST_SESSION)
    cache = tmp_path / "shared-cache"
    plan = make_context(broker, cache_dir=cache)
    build_token_cache(plan)
    gather_snapshots(plan, broker.instruments("NSE"))
    broker.candles[1] = make_candles([c * 3 for c in closes], end=LAST_SESSION)  # whatever the broker says later
    broker.calls.clear()

    live = make_context(broker, cache_dir=cache)
    build_token_cache(live)
    gather_snapshots(live, broker.instruments("NSE"))

    assert [c for c in broker.calls if c[0] == "historical_data"] == []
    assert live.snapshots["AAA"].last == plan.snapshots["AAA"].last == pytest.approx(closes[-1])


def test_record_trade_mirrors_the_ledger_into_trades_csv(make_context):
    ctx = make_context(artifacts=True)
    init_cash_balance(ctx)
    ctx.broker.ltps["NSE:TCS"] = 100.0
    safe_buy(ctx, "TCS", 3)
    safe_sell(ctx, "TCS", 1)
    artifact_rows = read_table(ctx.artifacts.path / "trades.csv")
    assert artifact_rows == ledger_rows(ctx.settings.trades_ledger_file)
    assert [r["side"] for r in artifact_rows] == ["BUY", "SELL"]


def test_prune_writes_a_verdict_per_holding(make_context):
    broker = FakeBroker()
    broker.add_equity("KEEP", 1, trending_closes(FULL_HISTORY, daily=0.002), end=LAST_SESSION)
    broker.add_equity("DROP", 2, trending_closes(FULL_HISTORY, daily=0.002), end=LAST_SESSION)
    ctx = make_context(broker, cut_off_pct=1.0, artifacts=True)
    init_cash_balance(ctx)
    build_token_cache(ctx)
    ctx.portfolio.positions = {"KEEP": 5, "DROP": 3}

    prune_portfolio(ctx, [rank("KEEP", close=120.0, ma100=100.0)])

    rows = {r["symbol"]: r for r in read_table(ctx.artifacts.path / "exits.csv")}
    assert (rows["KEEP"]["decision"], rows["KEEP"]["reasons"], rows["KEEP"]["rank"]) == ("HOLD", "", "1")
    assert rows["KEEP"]["stop_level"] != "" and rows["KEEP"]["price"] == ""
    assert (rows["DROP"]["decision"], rows["DROP"]["reasons"], rows["DROP"]["rank"]) == (
        "SELL",
        "unranked:not_in_universe",  # it passes every filter; it is simply not in the ranking it was given (ADR-025)
        "",
    )
    assert float(rows["DROP"]["price"]) == pytest.approx(broker.ltps["NSE:DROP"])

    prune_portfolio(ctx, [])
    assert (ctx.artifacts.path / "exits.csv").read_text() == ",".join(EXIT_COLUMNS) + "\n"


def test_a_bad_volume_of_months_ago_does_not_sell_the_holding(make_context):
    """It leaves the name without a turnover. A snapshot that failed on it would be an exit (ADR-044)."""
    broker = FakeBroker()
    broker.add_equity("HELD", 1, trending_closes(FULL_HISTORY), end=LAST_SESSION)
    broker.add_equity("OTHER", 2, trending_closes(FULL_HISTORY), end=LAST_SESSION)
    bad: Any = "n/a"
    broker.candles[1][60]["volume"] = bad
    ctx = make_context(broker, cut_off_pct=1.0, universe_most_traded=0, artifacts=True)
    init_cash_balance(ctx)
    build_token_cache(ctx)
    ctx.portfolio.positions = {"HELD": 5}

    prune_portfolio(ctx, rank_step(ctx, broker.instruments("NSE")))

    assert ctx.portfolio.positions == {"HELD": 5}
    rows = {r["symbol"]: r for r in read_table(ctx.artifacts.path / "universe.csv")}
    assert (rows["HELD"]["status"], rows["HELD"]["turnover"], rows["HELD"]["turnover_rank"]) == ("ranked", "", "")
    assert rows["OTHER"]["turnover_rank"] == "1"


def test_skipped_resize_leaves_a_header_and_a_flag(make_context):
    ctx = make_context(artifacts=True)
    save_state(ctx.settings.state_file, {"last_resize_date": (TODAY - timedelta(days=7)).isoformat()})
    ctx.portfolio.positions = {"AAA": 10}
    resize_positions(ctx, bull=True)
    assert (ctx.artifacts.path / "sizing.csv").read_text() == ",".join(SIZING_COLUMNS) + "\n"
    assert json.loads((ctx.artifacts.path / "run.json").read_text())["resize_performed"] is False


def test_resize_records_every_holding_with_its_action(make_context):
    broker = FakeBroker()
    broker.add_equity("FAT", 1, trending_closes(120, start=100.0), end=LAST_SESSION)
    broker.add_equity("THIN", 2, trending_closes(120, start=100.0), end=LAST_SESSION)
    ctx = make_context(broker, artifacts=True)
    init_cash_balance(ctx)
    build_token_cache(ctx)
    ctx.portfolio.positions = {"FAT": 1000, "THIN": 1, "GHOST": 5}
    ctx.portfolio.cash = 100_000.0

    resize_positions(ctx, bull=False)

    rows = {r["symbol"]: r for r in read_table(ctx.artifacts.path / "sizing.csv")}
    assert rows["FAT"]["action"] == "SELL" and int(rows["FAT"]["delta"]) < 0
    assert rows["THIN"]["action"] == "SKIP:bear" and int(rows["THIN"]["delta"]) > 0
    assert rows["GHOST"]["action"] == "SKIP:size_error" and rows["GHOST"]["target_qty"] == ""
    assert int(rows["FAT"]["target_qty"]) == int(rows["FAT"]["qty"]) + int(rows["FAT"]["delta"])


def test_run_writes_the_whole_artifact_set(make_context, caplog):
    broker = bull_market(DRIFTS)
    ctx = make_context(broker, cut_off_pct=0.5, artifacts=True)
    ctx.universe = StaticUniverse(DRIFTS)
    ctx.artifacts.attach_log(logging.getLogger(LOG))

    with caplog.at_level(logging.INFO, logger=LOG):
        run(ctx)

    path = ctx.artifacts.path
    assert sorted(p.name for p in path.iterdir()) == [
        "candidates.csv",
        "exits.csv",
        "orders.csv",
        "portfolio_after.csv",
        "portfolio_before.csv",
        "ranking.csv",
        "run.json",
        "run.log",
        "sizing.csv",
        "trades.csv",
        "universe.csv",
    ]
    assert (ctx.settings.runs_dir / "latest").resolve() == path.resolve()

    ranking = read_table(path / "ranking.csv")
    assert [r["symbol"] for r in ranking] == ["AAA", "BBB", "CCC", "DDD", "EEE"]
    assert [r["rank"] for r in ranking] == ["1", "2", "3", "4", "5"]
    assert ranking[0]["pct_rank"] == "0.200000" and ranking[0]["held"] == "false"
    top_lines = [line for line in caplog.text.splitlines() if "Top " in line]
    assert [line.split("Top ")[1].split(":")[0] for line in top_lines] == [r["symbol"] for r in ranking]

    universe = read_table(path / "universe.csv")
    assert {r["status"] for r in universe} == {"ranked"} and len(universe) == 5
    assert sorted(int(r["turnover_rank"]) for r in universe) == [1, 2, 3, 4, 5]  # each name's place (ADR-044)
    assert all(float(r["turnover"]) > 0 for r in universe)

    candidates = {r["symbol"]: r for r in read_table(path / "candidates.csv")}
    assert candidates["AAA"]["decision"] == "BUY" and candidates["BBB"]["decision"] == "BUY"
    assert {candidates[s]["decision"] for s in ("CCC", "DDD", "EEE")} == {"SKIP:beyond_cutoff"}
    assert float(candidates["AAA"]["cash_after"]) > float(candidates["BBB"]["cash_after"])

    assert read_table(path / "trades.csv") == ledger_rows(ctx.settings.trades_ledger_file)
    orders = read_table(path / "orders.csv")
    assert [(o["symbol"], o["side"], o["status"]) for o in orders] == [
        ("AAA", "BUY", "COMPLETE"),
        ("BBB", "BUY", "COMPLETE"),
    ]
    assert [o["filled_qty"] for o in orders] == [t["qty"] for t in read_table(path / "trades.csv")]
    assert (path / "exits.csv").read_text() == ",".join(EXIT_COLUMNS) + "\n"  # no holdings to judge
    assert (path / "sizing.csv").read_text() == ",".join(SIZING_COLUMNS) + "\n"  # nothing to resize
    assert (path / "portfolio_before.csv").read_text() == ""
    assert read_portfolio(str(path / "portfolio_after.csv")) == ctx.portfolio.positions

    meta = json.loads((path / "run.json").read_text())
    assert meta["status"] == "completed" and meta["finished"] is not None
    assert meta["mode"] == "paper" and meta["regime"]["bull"] is True
    assert (meta["universe_size"], meta["ranked_count"], meta["resize_performed"]) == (5, 5, True)
    assert meta["positions_before"] == {} and meta["positions_after"] == ctx.portfolio.positions
    assert meta["cash_after"] == pytest.approx(ctx.portfolio.cash)
    assert meta["equity_after"] > meta["cash_after"]
    assert "KITE_API_SECRET" not in json.dumps(meta) and "test-secret" not in json.dumps(meta)
    assert "Done. Final" in (path / "run.log").read_text()


def test_run_records_an_aborted_status_on_an_empty_universe(make_context):
    ctx = make_context(artifacts=True)
    ctx.universe = StaticUniverse(())
    run(ctx)
    path = ctx.artifacts.path
    meta = json.loads((path / "run.json").read_text())
    assert meta["status"] == "aborted:empty_universe" and meta["universe_size"] == 0
    assert (path / "portfolio_before.csv").exists() and not (path / "universe.csv").exists()
    assert (path / "trades.csv").read_text() == ",".join(TRADE_COLUMNS) + "\n"


def test_run_kill_switch_uses_the_kill_mode_directory(make_context):
    broker = FakeBroker(ltp={"NSE:AAA": 100.0})
    ctx = make_context(broker, kill_switch=True, artifacts=True)
    write_portfolio(ctx.settings.portfolio_file, {"AAA": 10})
    run(ctx)
    assert ctx.artifacts.path.name.endswith("-kill")
    meta = json.loads((ctx.artifacts.path / "run.json").read_text())
    assert (meta["status"], meta["positions_before"], meta["positions_after"]) == ("completed", {"AAA": 10}, {})
    assert len(read_table(ctx.artifacts.path / "trades.csv")) == 1


# ── ADR-017: a position changes only when a trade was placed ─────────────


def test_prune_keeps_a_holding_it_cannot_price(make_context, caplog):
    broker = FakeBroker()
    broker.add_equity("KEEP", 1, trending_closes(120, daily=0.002), end=LAST_SESSION)
    ctx = make_context(broker, cut_off_pct=1.0, artifacts=True)
    init_cash_balance(ctx)
    build_token_cache(ctx)
    ctx.portfolio.positions = {"KEEP": 5, "GHOST": 3}  # GHOST has no price anywhere
    cash_before = ctx.portfolio.cash

    with caplog.at_level(logging.WARNING, logger=LOG):
        prune_portfolio(ctx, [rank("KEEP", close=120.0, ma100=100.0)])

    assert ctx.portfolio.positions == {"KEEP": 5, "GHOST": 3}
    assert ctx.portfolio.sold == set()
    assert broker.orders == [] and ledger_rows(ctx.settings.trades_ledger_file) == []
    assert ctx.portfolio.cash == cash_before
    rows = {r["symbol"]: r for r in read_table(ctx.artifacts.path / "exits.csv")}
    assert (rows["GHOST"]["decision"], rows["GHOST"]["reasons"], rows["GHOST"]["price"]) == (
        "SKIP:no_price",
        "unranked:error:KeyError",  # no instrument, so no snapshot: the cause is the lookup that failed (ADR-025)
        "",
    )
    assert "GHOST: exit wanted (unranked:error:KeyError) and not sent (no_price)" in caplog.text


def test_resize_leaves_the_quantity_when_the_sell_down_has_no_price(make_context):
    broker = FakeBroker()
    broker.add_equity("FAT", 1, trending_closes(120, start=100.0), end=LAST_SESSION)
    del broker.ltps["NSE:FAT"]  # candles for sizing, but no last price to sell at
    ctx = make_context(broker, artifacts=True)
    init_cash_balance(ctx)
    build_token_cache(ctx)
    ctx.portfolio.positions = {"FAT": 1000}

    resize_positions(ctx, bull=False)

    assert ctx.portfolio.positions == {"FAT": 1000}
    assert broker.orders == []
    rows = {r["symbol"]: r for r in read_table(ctx.artifacts.path / "sizing.csv")}
    assert rows["FAT"]["action"] == "SKIP:no_price"  # the executor's own reason, not a generic not_placed (ADR-034)


def test_raise_cash_skips_a_holding_it_cannot_price_and_sells_the_next(ctx):
    init_cash_balance(ctx)
    ctx.broker.ltps.update({"NSE:BEST": 100.0})  # WORST has no price
    ctx.portfolio.positions = {"BEST": 10, "WORST": 10}
    ctx.portfolio.cash = -500.0

    raise_cash_if_needed(ctx, [rank("BEST"), rank("WORST")])

    assert ctx.portfolio.positions["WORST"] == 10  # untouched: nothing was sent
    assert [o.symbol for o in ctx.broker.orders] == ["BEST"]
    assert ctx.portfolio.positions["BEST"] == 4 and ctx.portfolio.cash > 0


def test_kill_switch_reports_what_it_could_not_sell(make_context, caplog):
    broker = FakeBroker(ltp={"NSE:AAA": 100.0})  # BBB has no price
    ctx = make_context(broker, kill_switch=True, artifacts=True)
    write_portfolio(ctx.settings.portfolio_file, {"AAA": 10, "BBB": 4})

    with caplog.at_level(logging.WARNING, logger=LOG):
        run(ctx)

    assert broker.orders == [Order("AAA", "SELL", 10, "MARKET")]
    assert ctx.portfolio.positions == {"BBB": 4}
    assert read_portfolio(ctx.settings.out_file) == {"BBB": 4}
    assert "could not sell 1 position(s), still held: BBB" in caplog.text
    assert "1 position(s) remain" in caplog.text


# ── ADR-026: a minimum size for a new position ───────────────────────────


def _two_candidates(make_context, **overrides):
    """AAA is calm and expensive to size in full; BBB is volatile, so its ATR target is a quarter of AAA's cost."""
    broker = FakeBroker()
    broker.add_equity("AAA", 1, trending_closes(120, start=100.0), end=LAST_SESSION)
    broker._instruments.append(Instrument(2, "BBB", "NSE", "NSE", "EQ"))
    broker.candles[2] = make_candles(trending_closes(120, start=100.0), end=LAST_SESSION, spread=0.05)
    broker.ltps.update({"NSE:BBB": broker.ltps["NSE:AAA"], "NSE:ZZZ": 1000.0})
    ctx = make_context(broker, cut_off_pct=1.0, artifacts=True, **overrides)
    init_cash_balance(ctx)
    build_token_cache(ctx)
    ctx.portfolio.positions = {"ZZZ": 100}  # most of the equity is held, so cash is the binding constraint
    ctx.portfolio.cash = 2_000.0
    gather_snapshots(ctx, broker.instruments("NSE"))
    close = broker.ltps["NSE:AAA"]
    ranks = [rank("AAA", close=close, ma100=close * 0.9), rank("BBB", close=close, ma100=close * 0.9)]
    return ctx, ranks


def test_a_candidate_the_cash_covers_only_in_part_is_passed_over_for_the_next(make_context):
    ctx, ranks = _two_candidates(make_context)
    m.buy_candidates(ctx, ranks, bull=True, account_equity=ctx.portfolio.cash + 100_000.0)

    rows = {r["symbol"]: r for r in read_table(ctx.artifacts.path / "candidates.csv")}
    aaa, bbb = rows["AAA"], rows["BBB"]
    assert aaa["decision"] == "SKIP:below_min_fraction"
    assert 0 < int(aaa["qty"]) < 0.5 * int(aaa["target_qty"])  # the cash covered under half of AAA's size
    assert bbb["decision"] == "BUY" and bbb["qty"] == bbb["target_qty"]
    assert set(ctx.portfolio.positions) == {"ZZZ", "BBB"}


def test_the_fraction_at_zero_buys_the_fragment_and_at_one_only_full_positions(make_context):
    ctx, ranks = _two_candidates(make_context, min_position_fraction=0.0)
    m.buy_candidates(ctx, ranks, bull=True, account_equity=ctx.portfolio.cash + 100_000.0)
    rows = {r["symbol"]: r for r in read_table(ctx.artifacts.path / "candidates.csv")}
    assert rows["AAA"]["decision"] == "BUY" and int(rows["AAA"]["qty"]) < int(rows["AAA"]["target_qty"])

    ctx, ranks = _two_candidates(make_context, min_position_fraction=1.0)
    m.buy_candidates(ctx, ranks, bull=True, account_equity=ctx.portfolio.cash + 100_000.0)
    rows = {r["symbol"]: r for r in read_table(ctx.artifacts.path / "candidates.csv")}
    assert (rows["AAA"]["decision"], rows["BBB"]["decision"]) == ("SKIP:below_min_fraction", "BUY")


# ── ADR-033: ranked on momentum, bought only when qualified ──────────────


def test_a_disqualified_candidate_is_skipped_and_the_walk_goes_on(make_context):
    """It keeps its place in the ranking; the buy step is the only thing that reads the flag."""
    ctx, ranks = _two_candidates(make_context, min_position_fraction=0.0)
    ranks[0] = dataclasses.replace(ranks[0], qualified=False, reason="gap")  # AAA ranks first, cannot be bought

    m.buy_candidates(ctx, ranks, bull=True, account_equity=ctx.portfolio.cash + 100_000.0)

    rows = {r["symbol"]: r for r in read_table(ctx.artifacts.path / "candidates.csv")}
    assert rows["AAA"]["decision"] == "SKIP:disqualified:gap"
    assert rows["AAA"]["rank"] == "1"  # still first: the skip is not a demotion
    assert rows["BBB"]["decision"] == "BUY"  # and the walk carried on past it
    assert set(ctx.portfolio.positions) == {"ZZZ", "BBB"}


def test_the_ranking_carries_the_qualification_and_lists_the_unscoreable_last(make_context):
    """ranking.csv holds every name: the scored in order, then the ones there was no score for (ADR-033)."""
    broker = bull_market(DRIFTS)
    broker.add_equity("SHORTY", 90, trending_closes(10, daily=0.004), end=LAST_SESSION)  # too little history to score
    broker.add_equity("FALLER", 91, trending_closes(260, daily=-0.003), end=LAST_SESSION)  # scoreable, below its MA100
    universe = {**DRIFTS, "SHORTY": 0.0, "FALLER": 0.0}
    ctx = make_context(broker, cut_off_pct=1.0, artifacts=True)  # every name inside the cut-off, so the flag decides
    ctx.universe = StaticUniverse(universe)  # the universe scope is the default (ADR-033)

    run(ctx)

    rows = read_table(ctx.artifacts.path / "ranking.csv")
    assert [r["symbol"] for r in rows[:5]] == ["AAA", "BBB", "CCC", "DDD", "EEE"]
    assert all(r["qualified"] == "true" and r["reason"] == "" for r in rows[:5])

    faller = next(r for r in rows if r["symbol"] == "FALLER")
    assert faller["qualified"] == "false" and faller["reason"] == "below_ma100"
    assert faller["rank"] == "6" and float(faller["score"]) < 0  # ranked on its own momentum, at the back on merit

    shorty = rows[-1]  # no score, so no rank and no position: listed, never placed
    assert shorty["symbol"] == "SHORTY"
    assert (shorty["rank"], shorty["pct_rank"], shorty["score"]) == ("", "", "")
    assert shorty["qualified"] == "false" and shorty["reason"] == "history"

    # and nothing unbuyable was bought
    decisions = {r["symbol"]: r["decision"] for r in read_table(ctx.artifacts.path / "candidates.csv")}
    assert decisions.get("FALLER") == "SKIP:disqualified:below_ma100"
    assert "SHORTY" not in decisions and "FALLER" not in ctx.portfolio.positions


def test_the_qualified_scope_still_ranks_only_what_can_be_bought(make_context):
    """The opt-out: rank_scope="qualified" keeps the disqualified out of the list, as the strategy once did."""
    broker = bull_market(DRIFTS)
    broker.add_equity("FALLER", 91, trending_closes(260, daily=-0.003), end=LAST_SESSION)
    ctx = make_context(broker, cut_off_pct=0.5, artifacts=True)
    ctx.params = dataclasses.replace(StrategyParams.from_settings(ctx.settings), rank_scope="qualified")
    ctx.universe = StaticUniverse({**DRIFTS, "FALLER": 0.0})

    run(ctx)

    rows = read_table(ctx.artifacts.path / "ranking.csv")
    assert [r["symbol"] for r in rows] == ["AAA", "BBB", "CCC", "DDD", "EEE"]
    assert {r["status"] for r in read_table(ctx.artifacts.path / "universe.csv")} == {"ranked", "disqualified"}


# ── ADR-029: the account lives at the root of runs/ and bootstraps from nothing ──


def test_the_first_paper_run_on_an_absent_runs_dir_creates_the_account(make_context, tmp_path):
    fresh = tmp_path / "fresh"
    ctx = make_context(bull_market(DRIFTS), state_files=False, runs_dir=fresh, cut_off_pct=0.5)
    ctx.universe = StaticUniverse(DRIFTS)
    assert not fresh.exists()

    run(ctx)

    assert (fresh / "cash_ledger.csv").read_text() == "date,amount,note\n"
    assert (fresh / "trades_ledger.csv").read_text().startswith(",".join(TRADE_COLUMNS) + "\n")
    assert last_resize_date(load_state(str(fresh / "strategy_state.json"))) == TODAY
    assert read_portfolio(str(fresh / "next_portfolio.csv")) == ctx.portfolio.positions != {}
    bought = sum(float(r["cash_delta"]) for r in ledger_rows(str(fresh / "trades_ledger.csv")))
    assert ctx.portfolio.cash == pytest.approx(ctx.settings.starting_cash + bought)  # cash began at STARTING_CASH


def test_a_plan_on_an_absent_runs_dir_leaves_only_its_run_directory(make_context, tmp_path):
    fresh = tmp_path / "fresh"
    ctx = make_context(bull_market(DRIFTS), state_files=False, runs_dir=fresh, plan_only=True, artifacts=True)
    ctx.universe = StaticUniverse(DRIFTS)

    run(ctx)

    assert ctx.portfolio.positions != {}  # it decided
    written = sorted(p.name for p in fresh.iterdir())
    assert written == sorted({ctx.artifacts.path.parent.name, "latest"})


# ── ADR-034: the price bands reach the run ───────────────────────────────


def test_the_run_resolves_the_price_bands_through_nse_when_none_are_injected(make_context, monkeypatch):
    """The tripwire: a context with no lookup reaches the live source, never a permissive default."""
    asked = []

    class StubSource:
        def __init__(self, settings):
            asked.append(settings)

        def bands(self):
            return PriceBands({("AAA", "EQ"): 2.0}, TODAY, "fresh")

    monkeypatch.setattr(m, "NsePriceBands", StubSource)
    ctx = make_context(bull_market(DRIFTS), cut_off_pct=0.5, artifacts=True)
    ctx.universe = StaticUniverse(DRIFTS)
    ctx.bands = None  # the fixture injects the permissive lookup; a live context has none

    run(ctx)

    assert asked == [ctx.settings] and ctx.bands is not None and ctx.bands.source == "fresh"
    meta = json.loads((ctx.artifacts.path / "run.json").read_text())
    assert meta["price_bands"] == {"source": "fresh", "as_of": TODAY.isoformat(), "names": 1}


def test_an_injected_band_lookup_is_used_as_it_is_and_recorded(make_context):
    ctx = make_context(bull_market(DRIFTS), cut_off_pct=0.5, artifacts=True)
    ctx.universe = StaticUniverse(DRIFTS)
    assert ctx.bands is NO_BANDS  # what the fixture gives every test

    run(ctx)

    meta = json.loads((ctx.artifacts.path / "run.json").read_text())
    assert meta["price_bands"] == {"source": "static", "as_of": None, "names": 0}


# ── ADR-034: the band and the series decide what steps 9 and 11 may open ──


def test_a_banded_name_keeps_its_rank_and_is_never_bought(make_context):
    broker = bull_market(DRIFTS)
    broker.add_equity(
        "AUCTION-BE", 93, trending_closes(260, daily=0.006), end=LAST_SESSION
    )  # the strongest name of all
    ctx = make_context(broker, cut_off_pct=1.0, artifacts=True)
    ctx.universe = StaticUniverse({**DRIFTS, "AUCTION": 0.0})
    ctx.bands = PriceBands({("AUCTION", "BE"): 2.0}, TODAY, "fresh")

    run(ctx)

    ranking = {r["symbol"]: r for r in read_table(ctx.artifacts.path / "ranking.csv")}
    assert ranking["AUCTION-BE"]["rank"] == "1"  # its place is its momentum
    assert (ranking["AUCTION-BE"]["qualified"], ranking["AUCTION-BE"]["reason"]) == ("false", "price_band")
    universe = {r["symbol"]: r for r in read_table(ctx.artifacts.path / "universe.csv")}
    assert universe["AUCTION-BE"]["status"] == "disqualified"
    decisions = {r["symbol"]: r["decision"] for r in read_table(ctx.artifacts.path / "candidates.csv")}
    assert decisions["AUCTION-BE"] == "SKIP:disqualified:price_band"
    assert "AUCTION-BE" not in ctx.portfolio.positions and {"AAA", "BBB"} <= set(ctx.portfolio.positions)


def test_a_holding_below_the_band_floor_is_held_reported_and_not_topped_up(make_context, caplog):
    broker = bull_market(DRIFTS)
    broker.add_equity("STUCK-BE", 94, trending_closes(260, daily=0.005), end=LAST_SESSION)
    ctx = make_context(broker, cut_off_pct=1.0, artifacts=True, force_resize=True)
    ctx.universe = StaticUniverse({**DRIFTS, "STUCK": 0.0})
    ctx.bands = PriceBands({("STUCK", "BE"): 2.0}, TODAY, "fresh")
    write_portfolio(ctx.settings.portfolio_file, {"STUCK-BE": 1})  # one share held; its ATR target is far above

    with caplog.at_level(logging.WARNING, logger=LOG):
        run(ctx)

    assert ctx.portfolio.positions["STUCK-BE"] == 1  # held: no exit rule fired, and no top-up went either
    assert "STUCK-BE is held at a 2% price band, below MIN_PRICE_BAND_PCT=5" in caplog.text
    exits = {r["symbol"]: r for r in read_table(ctx.artifacts.path / "exits.csv")}
    assert (exits["STUCK-BE"]["decision"], exits["STUCK-BE"]["band"]) == ("HOLD", "2.000000")
    sizing = {r["symbol"]: r for r in read_table(ctx.artifacts.path / "sizing.csv")}
    assert sizing["STUCK-BE"]["action"] == "SKIP:disqualified:price_band"
    meta = json.loads((ctx.artifacts.path / "run.json").read_text())
    assert meta["stranded"] == {"STUCK-BE": 2.0}


def test_a_resize_decrease_of_a_disqualified_holding_still_goes(make_context):
    broker = bull_market(DRIFTS)
    broker.add_equity("STUCK-BE", 94, trending_closes(260, daily=0.005), end=LAST_SESSION)
    last = broker.ltps["NSE:STUCK-BE"]
    broker.quotes["NSE:STUCK-BE"] = Quote(last_price=last, best_bid=last * 0.99, best_ask=last * 1.01)
    ctx = make_context(broker, cut_off_pct=1.0, artifacts=True, force_resize=True)
    ctx.universe = StaticUniverse({**DRIFTS, "STUCK": 0.0})
    ctx.bands = PriceBands({("STUCK", "BE"): 2.0}, TODAY, "fresh")
    write_portfolio(ctx.settings.portfolio_file, {"STUCK-BE": 1000})  # far above its ATR target

    run(ctx)

    assert 0 < ctx.portfolio.positions["STUCK-BE"] < 1000  # the sell-down went; only new money is refused
    sizing = {r["symbol"]: r for r in read_table(ctx.artifacts.path / "sizing.csv")}
    assert sizing["STUCK-BE"]["action"] == "SELL"


@pytest.mark.parametrize(
    ("filled", "held_after"),
    [(None, 0), (0, 10), (4, 6)],
    ids=["the exit fills in full", "the exit's order is rejected", "the exit fills four of ten"],
)
def test_a_holding_the_run_tried_to_exit_is_not_topped_up_by_the_resize(make_context, filled, held_after):
    broker = bull_market(DRIFTS)
    if filled == 0:
        broker.script_fills("EEE", ("REJECTED", 0, 0.0))  # sent, and nothing came back
    elif filled:
        broker.script_fills("EEE", ("OPEN", filled, broker.ltps["NSE:EEE"]))  # that many, then cancelled at the timeout
    ctx = make_context(broker, cut_off_pct=0.5, max_positions=2, artifacts=True, force_resize=True)
    ctx.universe = StaticUniverse(DRIFTS)
    write_portfolio(ctx.settings.portfolio_file, {"AAA": 1, "EEE": 10})  # both far below their ATR targets

    run(ctx)

    assert [o.side for o in broker.orders if o.symbol == "EEE"] == ["SELL"]  # the exit, and no buy after it (ADR-047)
    assert ctx.portfolio.positions.get("EEE", 0) == held_after
    assert ctx.portfolio.positions["AAA"] > 1  # a holding the run did not try to exit is topped up as before
    sizing = {r["symbol"]: r for r in read_table(ctx.artifacts.path / "sizing.csv")}
    assert sizing["AAA"]["action"] == "BUY"
    if held_after:
        assert (sizing["EEE"]["action"], int(sizing["EEE"]["delta"]) > 0) == ("SKIP:exit_wanted", True)
    else:
        assert "EEE" not in sizing  # sold whole: nothing is left to size


def test_a_holding_whose_exit_had_no_price_reads_exit_wanted_in_the_sizing(make_context):
    broker = bull_market(DRIFTS)
    del broker.ltps["NSE:EEE"]  # candles to rank and size it, no last price to sell it at
    ctx = make_context(broker, cut_off_pct=0.5, max_positions=1, artifacts=True, force_resize=True)
    ctx.universe = StaticUniverse(DRIFTS)
    write_portfolio(ctx.settings.portfolio_file, {"EEE": 10})

    run(ctx)

    assert broker.orders == [] and ctx.portfolio.positions == {"EEE": 10}
    exits = {r["symbol"]: r for r in read_table(ctx.artifacts.path / "exits.csv")}
    assert exits["EEE"]["decision"] == "SKIP:no_price"
    sizing = {r["symbol"]: r for r in read_table(ctx.artifacts.path / "sizing.csv")}
    assert sizing["EEE"]["action"] == "SKIP:exit_wanted"  # the one row a plan can show: it read SKIP:no_price


def test_a_resize_decrease_of_a_holding_the_run_tried_to_exit_still_goes(make_context):
    broker = bull_market(DRIFTS)
    broker.script_fills("EEE", ("OPEN", 4, broker.ltps["NSE:EEE"]))  # every order on it fills four and is cancelled
    ctx = make_context(broker, cut_off_pct=0.5, max_positions=1, artifacts=True, force_resize=True)
    ctx.universe = StaticUniverse(DRIFTS)
    write_portfolio(ctx.settings.portfolio_file, {"EEE": 1000})  # far above its ATR target

    run(ctx)

    assert [(o.symbol, o.side) for o in broker.orders] == [("EEE", "SELL"), ("EEE", "SELL")]  # the exit, then the trim
    assert broker.orders[0].quantity == 1000 and 0 < broker.orders[1].quantity < 996
    assert ctx.portfolio.positions["EEE"] == 992  # each order filled four: the trim moves it the way the exit meant to
    sizing = {r["symbol"]: r for r in read_table(ctx.artifacts.path / "sizing.csv")}
    assert sizing["EEE"]["action"] == "SELL:partial"


# ── no buy of a name sold the same day (ADR-048) ─────────────────────────


def withdrawal_account(make_context, **overrides):
    """Two holdings on one price series, LOW ranked last and below its target, cash Rs 1,000 short of a withdrawal."""
    broker = FakeBroker()
    broker.add_equity("FAT", 1, trending_closes(120, start=100.0), end=LAST_SESSION)
    broker.add_equity("LOW", 2, trending_closes(120, start=100.0), end=LAST_SESSION)
    ctx = make_context(broker, artifacts=True, universe_most_traded=0, **overrides)  # the steps alone, no ranking
    init_cash_balance(ctx)
    build_token_cache(ctx)
    ctx.portfolio.positions = {"FAT": 1000, "LOW": 40}
    ctx.portfolio.cash = -1_000.0
    return ctx


@pytest.mark.parametrize("plan_only", [False, True], ids=["a paper run", "a plan"])
def test_a_holding_sold_from_for_a_withdrawal_is_not_bought_back_by_the_resize(make_context, plan_only):
    ctx = withdrawal_account(make_context, plan_only=plan_only)

    raise_cash_if_needed(ctx, [rank("FAT"), rank("LOW")])
    assert ctx.portfolio.positions["LOW"] == 32 and ctx.portfolio.sold == set()  # eight sold, and no mark set
    resize_positions(ctx, bull=True)

    filled = [(i.symbol, i.side, i.reason) for i, fill in ctx.portfolio.intents if fill is not None]
    assert filled == [("LOW", "SELL", "raise_cash"), ("FAT", "SELL", "resize")]  # and no buy of LOW after them
    assert ctx.portfolio.positions["LOW"] == 32
    sizing = {r["symbol"]: r for r in read_table(ctx.artifacts.path / "sizing.csv")}
    assert (sizing["LOW"]["action"], int(sizing["LOW"]["delta"]) > 0) == ("SKIP:sold_today", True)
    assert sizing["FAT"]["action"] == "SELL"
    if plan_only:  # a plan counts its own sales and writes nothing
        assert not Path(ctx.settings.trades_ledger_file).exists()
        assert ctx.broker.orders == []


def test_a_holding_not_sold_today_is_topped_up_as_before(make_context):
    ctx = withdrawal_account(make_context)
    ctx.portfolio.cash = 10.0  # no withdrawal to cover: step 8 sells nothing

    raise_cash_if_needed(ctx, [rank("FAT"), rank("LOW")])
    resize_positions(ctx, bull=True)

    assert [(o.symbol, o.side) for o in ctx.broker.orders] == [("FAT", "SELL"), ("LOW", "BUY")]
    assert ctx.portfolio.positions["LOW"] > 40


def test_a_decrease_of_a_holding_sold_from_today_still_goes(make_context):
    ctx = withdrawal_account(make_context)
    ctx.portfolio.cash = 10.0
    assert safe_sell(ctx, "FAT", 5) is not None  # an earlier sale of the day, booked in the ledger
    ctx.portfolio.positions["FAT"] = 995

    resize_positions(ctx, bull=True)

    sizing = {r["symbol"]: r for r in read_table(ctx.artifacts.path / "sizing.csv")}
    assert sizing["FAT"]["action"] == "SELL" and ctx.portfolio.positions["FAT"] < 995  # a sale is never held back


def test_a_second_run_of_the_day_does_not_buy_what_the_first_sold_and_the_next_days_run_does(make_context):
    morning = make_context(bull_market(DRIFTS))
    init_cash_balance(morning)
    assert safe_sell(morning, "AAA", 5) is not None  # the day's first run sold AAA, for whatever reason

    later = make_context(bull_market(DRIFTS), cut_off_pct=0.5, artifacts=True)  # the same ledger, the same date
    later.universe = StaticUniverse(DRIFTS)
    run(later)

    assert "AAA" not in later.portfolio.positions and "BBB" in later.portfolio.positions
    decisions = {r["symbol"]: r["decision"] for r in read_table(later.artifacts.path / "candidates.csv")}
    assert (decisions["AAA"], decisions["BBB"]) == ("SKIP:sold_today", "BUY")
    assert [o.symbol for o in later.broker.orders] == ["BBB"]

    thursday = EVEN_WEEK_WEDNESDAY + timedelta(days=1)
    next_day = make_context(bull_market(DRIFTS), now=lambda: thursday, cut_off_pct=0.5, artifacts=True)
    next_day.universe = StaticUniverse(DRIFTS)
    run(next_day)

    decisions = {r["symbol"]: r["decision"] for r in read_table(next_day.artifacts.path / "candidates.csv")}
    assert decisions["AAA"] == "BUY" and "AAA" in next_day.portfolio.positions  # the sale was yesterday's


def test_an_earlier_plan_of_the_day_bars_nothing(make_context):
    plan = make_context(bull_market(DRIFTS), plan_only=True)
    init_cash_balance(plan)
    assert safe_sell(plan, "AAA", 5) is not None  # planned, and so written nowhere

    later = make_context(bull_market(DRIFTS), cut_off_pct=0.5, artifacts=True)
    later.universe = StaticUniverse(DRIFTS)
    run(later)

    assert {"AAA", "BBB"} <= set(later.portfolio.positions)


def test_a_name_bought_earlier_that_date_is_still_sold_by_an_exit(make_context, caplog):
    morning = make_context(bull_market(DRIFTS))
    init_cash_balance(morning)
    assert safe_buy(morning, "EEE", 10) is not None  # bought by the day's first run

    later = make_context(bull_market(DRIFTS), cut_off_pct=0.5, max_positions=1, artifacts=True)
    later.universe = StaticUniverse(DRIFTS)
    write_portfolio(later.settings.portfolio_file, {"EEE": 10})  # the weakest of five: out on its rank
    with caplog.at_level(logging.WARNING, logger=LOG):
        run(later)

    assert ("EEE", "SELL") in [(o.symbol, o.side) for o in later.broker.orders]  # a sale is never held back
    assert "EEE" not in later.portfolio.positions
    assert "EEE is bought and sold on" in caplog.text  # and the round trip is named (ADR-040)


def test_on_the_fallback_rung_trade_to_trade_names_are_refused_and_the_run_goes_on(make_context):
    broker = bull_market(DRIFTS)
    broker.add_equity("WATCHED-BE", 95, trending_closes(260, daily=0.006), end=LAST_SESSION)
    ctx = make_context(broker, cut_off_pct=1.0, artifacts=True)
    ctx.universe = StaticUniverse({**DRIFTS, "WATCHED": 0.0})
    ctx.bands = PriceBands({}, None, "fallback")

    run(ctx)

    decisions = {r["symbol"]: r["decision"] for r in read_table(ctx.artifacts.path / "candidates.csv")}
    assert decisions["WATCHED-BE"] == "SKIP:disqualified:price_band:fallback"
    assert "WATCHED-BE" not in ctx.portfolio.positions and {"AAA", "BBB"} <= set(ctx.portfolio.positions)
    meta = json.loads((ctx.artifacts.path / "run.json").read_text())
    assert meta["price_bands"]["source"] == "fallback" and meta["stranded"] == {}


# ── ADR-034: the limit price a BUY posts into a thin book ────────────────


def test_a_limit_buy_is_refused_when_the_ask_is_far_from_the_last_and_a_sell_never_is(ctx, caplog):
    init_cash_balance(ctx)
    ctx.broker.quotes["NSE:WIDE-BE"] = Quote(last_price=100.0, best_bid=90.0, best_ask=104.0)  # 4% over the 3% cap
    ctx.broker.quotes["NSE:FAIR-BE"] = Quote(last_price=100.0, best_bid=99.0, best_ask=103.0)  # exactly at the cap
    ctx.broker.quotes["NSE:EMPTY-BE"] = Quote(last_price=100.0, best_bid=None, best_ask=None)

    with caplog.at_level(logging.INFO, logger=LOG):
        assert safe_buy(ctx, "WIDE-BE", 10) is None
        assert safe_buy(ctx, "EMPTY-BE", 10) is None
    assert booked(safe_buy(ctx, "FAIR-BE", 10)) == 103.0
    assert booked(safe_sell(ctx, "WIDE-BE", 5)) == 90.0  # a 10% discount, and it goes: an exit is never held back
    assert booked(safe_sell(ctx, "EMPTY-BE", 5)) == 100.0  # an empty book on a sell: the last price, as before

    sent = [(o.symbol, o.side) for o in ctx.broker.orders]
    assert sent == [("FAIR-BE", "BUY"), ("WIDE-BE", "SELL"), ("EMPTY-BE", "SELL")]
    assert {i.symbol: why for i, why in ctx.portfolio.refusals.items()} == {
        "WIDE-BE": "spread",
        "EMPTY-BE": "empty_book",
    }
    assert "WIDE-BE: the best ask 104.00 is 4.0% above the last 100.00" in caplog.text
    assert "EMPTY-BE: no ask in the book" in caplog.text


def test_the_refusal_reason_reaches_candidates_csv_and_a_missing_quote_is_no_price(make_context):
    broker = FakeBroker()
    broker.add_equity("WIDE-BE", 96, trending_closes(120, start=100.0), end=LAST_SESSION)
    last = broker.ltps["NSE:WIDE-BE"]
    broker.quotes["NSE:WIDE-BE"] = Quote(last_price=last, best_bid=last * 0.99, best_ask=last * 1.05)
    broker.add_equity(
        "GHOST-BE", 97, trending_closes(120, start=100.0), end=LAST_SESSION
    )  # a -BE name with no quote at all
    ctx = make_context(broker, cut_off_pct=1.0, artifacts=True)
    init_cash_balance(ctx)
    build_token_cache(ctx)
    gather_snapshots(ctx, broker.instruments("NSE"))
    ranks = [rank("WIDE-BE", close=last, ma100=last * 0.9), rank("GHOST-BE", close=last, ma100=last * 0.9)]

    m.buy_candidates(ctx, ranks, bull=True, account_equity=ctx.portfolio.cash)

    decisions = {r["symbol"]: r["decision"] for r in read_table(ctx.artifacts.path / "candidates.csv")}
    assert decisions == {"WIDE-BE": "SKIP:spread", "GHOST-BE": "SKIP:no_price"}
    assert ctx.portfolio.positions == {} and broker.orders == []


def test_a_plan_refuses_the_same_buys_the_broker_would(make_context):
    ctx = make_context(plan_only=True)
    init_cash_balance(ctx)
    ctx.broker.quotes["NSE:WIDE-BE"] = Quote(last_price=100.0, best_bid=99.0, best_ask=110.0)
    assert safe_buy(ctx, "WIDE-BE", 10) is None
    assert list(ctx.portfolio.refusals.values()) == ["spread"] and ctx.portfolio.orders == []


def test_the_slippage_cap_is_the_operators(make_context):
    ctx = make_context(max_entry_slippage_pct=0.10)
    init_cash_balance(ctx)
    ctx.broker.quotes["NSE:WIDE-BE"] = Quote(last_price=100.0, best_bid=90.0, best_ask=104.0)
    assert booked(safe_buy(ctx, "WIDE-BE", 10)) == 104.0  # a wider cap lets the same ask through
