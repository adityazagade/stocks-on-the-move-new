"""Tests for the trailing stop at entry: the run buys nothing its own stop would sell (ADR-046).

On the last close, among the entry filters and in the rebalance; and at the
price an order would go out at, in every kind of run and in a replay.
"""

from __future__ import annotations

import csv
import dataclasses
import math
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from fakes import EVEN_WEEK_WEDNESDAY, LAST_SESSION, FakeBroker, make_candles, trending_closes
from stocks_on_the_move.broker import Quote
from stocks_on_the_move.context import TradeIntent, build_token_cache
from stocks_on_the_move.execution import safe_buy, safe_sell, sendable, trade
from stocks_on_the_move.indicators import Snapshot
from stocks_on_the_move.ledger import init_cash_balance, record_trade, write_portfolio
from stocks_on_the_move.params import StrategyParams
from stocks_on_the_move.pipeline import buy_candidates, gather_snapshots, rank_step, resize_positions, run
from stocks_on_the_move.rules import (
    disqualification,
    evaluate,
    exit_check,
    price_refusal,
    stop_disqualification,
    stop_level,
    trailing_stop,
)
from stocks_on_the_move.universe import StaticUniverse
from test_backtest import RUN_DAY, tiny_replay
from test_reconcile import bull_market
from test_rules import banded

P = StrategyParams()
TODAY = EVEN_WEEK_WEDNESDAY.date()


def falling_from(closes: list[float], fall: float, days: int) -> list[float]:
    """The series, and then ``days`` sessions that each close ``fall`` lower."""
    return closes + [closes[-1] * (1 - fall) ** n for n in range(1, days + 1)]


RISING = trending_closes(256, daily=0.006)
DIPPED = falling_from(RISING, 0.04, 4)  # 15% under its high, no day of 15%, and far above its 100-day average


def snapshot(symbol: str, closes: list[float], params: StrategyParams = P, **candles: Any) -> Snapshot:
    frame = pd.DataFrame(make_candles(closes, end=TODAY, **candles))
    return Snapshot.from_candles(symbol, 1, frame, params)


def level_of(snap: Snapshot, params: StrategyParams = P) -> float:
    level = stop_level(snap, params)
    assert level is not None
    return level


def rows(ctx, name: str) -> dict[str, dict[str, str]]:
    with (ctx.artifacts.path / f"{name}.csv").open(newline="") as f:
        return {row["symbol"]: row for row in csv.DictReader(f)}


# ── the last close, among the entry filters ──────────────────────────────


def test_a_name_that_closed_below_its_stop_is_ranked_and_may_not_be_bought():
    found = evaluate(snapshot("DIPPED", DIPPED), P)
    assert (found.status, found.reason) == ("disqualified", "trailing_stop")
    assert found.rank is not None and found.rank.qualified is False and found.rank.score > 0
    assert evaluate(snapshot("RISING", RISING), P).reason is None


def test_the_entry_and_the_exit_read_one_level():
    snap = snapshot("DIPPED", DIPPED)
    level = level_of(snap)
    assert trailing_stop(snap, P) == (True, level)
    check = exit_check(snap, evaluate(snap, P).rank, 0.01, P)
    assert check.reasons == ("trailing_stop",) and check.stop_level == level
    for last, reason in ((level, None), (math.nextafter(level, 0), "trailing_stop")):
        at = dataclasses.replace(snap, last=last)
        assert disqualification(at, P) == reason and trailing_stop(at, P)[0] is (reason is not None)


@pytest.mark.parametrize(
    ("symbol", "closes", "candles", "band", "reason"),
    [
        ("DIP-BZ", DIPPED, {}, 20.0, "non_compliant"),
        ("DIP", DIPPED, {}, 2.0, "price_band"),
        ("DIP", falling_from(RISING, 0.09, 6), {}, 20.0, "below_ma100"),
        ("DIP", falling_from(trending_closes(256, daily=0.02), 0.12, 5), {"spread": 0.03}, 20.0, "atr_pct"),
        ("DIP", falling_from(RISING, 0.16, 1), {}, 20.0, "gap"),
    ],
)
def test_a_name_that_fails_an_earlier_test_keeps_that_reason(symbol, closes, candles, band, reason):
    snap = snapshot(symbol, closes, **candles)
    assert stop_disqualification(snap, P) == "trailing_stop"
    assert disqualification(snap, P, banded((symbol, band))) == reason


@pytest.mark.parametrize(("candles", "reason"), [(127, "no_stop"), (139, "no_stop"), (140, None)])
def test_a_name_without_a_stop_may_not_be_bought(candles, reason):
    """The high looks back twice ATR_PERIOD: a long period leaves a name with a score and no level."""
    long = dataclasses.replace(P, atr_period=70)
    snap = snapshot("LONG", trending_closes(candles), long)
    assert snap.enough_history and math.isfinite(snap.atr) and math.isnan(snap.rolling_high) is (reason is not None)
    found = evaluate(snap, long)
    assert found.reason == reason and found.rank is not None
    hit, level = trailing_stop(snap, long)
    assert hit is False and (level is None) is (reason is not None)  # and the exit has none to sell on


def test_a_level_below_nought_is_a_level():
    far = dataclasses.replace(P, exit_multiple=1_000)
    snap = snapshot("UP", RISING, far)
    assert level_of(snap, far) < 0 and evaluate(snap, far).reason is None


def test_no_snapshot_and_a_failed_one_have_no_level():
    for snap in (None, Snapshot.failed("X", 1, KeyError("no token")), snapshot("NEW", trending_closes(P.atr_period))):
        assert stop_level(snap, P) is None and stop_disqualification(snap, P) == "no_stop"


# ── in a run ─────────────────────────────────────────────────────────────


def market(**closes: list[float]) -> FakeBroker:
    """A bull market with these names, each quoted at its last close, and one that hardly rises."""
    broker = bull_market({"SLOW": 0.0001})
    for token, (symbol, series) in enumerate(closes.items(), start=50):
        broker.add_equity(symbol, token, series, end=LAST_SESSION)
    return broker


def ready(make_context, broker: FakeBroker, positions: dict[str, int] | None = None, **settings):
    """A context before step 6, over every name of the broker's list but the index."""
    ctx = make_context(broker, artifacts=True, **({"cut_off_pct": 1.0, "max_positions": 1} | settings))
    ctx.universe = StaticUniverse([i.tradingsymbol for i in broker.instruments("NSE") if i.segment != "INDICES"])
    build_token_cache(ctx)
    init_cash_balance(ctx)
    ctx.portfolio.positions = dict(positions or {})
    return ctx


def ranking(ctx) -> list:
    return rank_step(ctx, [i for i in ctx.broker.instruments("NSE") if i.segment != "INDICES"])


def test_a_run_passes_it_over_and_buys_the_next_name(make_context):
    ctx = ready(make_context, market(DIPPED=DIPPED, NEXT=trending_closes(260, daily=0.002)))
    run(ctx)
    assert list(rows(ctx, "ranking"))[:2] == ["DIPPED", "NEXT"]  # it keeps the place its momentum gives it
    assert (rows(ctx, "ranking")["DIPPED"]["qualified"], rows(ctx, "ranking")["DIPPED"]["reason"]) == (
        "false",
        "trailing_stop",
    )
    assert rows(ctx, "universe")["DIPPED"]["status"] == "disqualified"
    decisions = {sym: row["decision"] for sym, row in rows(ctx, "candidates").items()}
    assert decisions["DIPPED"] == "SKIP:disqualified:trailing_stop" and decisions["NEXT"] == "BUY"
    assert list(ctx.portfolio.positions) == ["NEXT"]


def test_under_the_qualified_scope_it_leaves_the_ranking(make_context):
    ctx = ready(make_context, market(DIPPED=DIPPED, NEXT=trending_closes(260, daily=0.002)))
    ctx.params = dataclasses.replace(StrategyParams.from_settings(ctx.settings), rank_scope="qualified")
    assert [r.symbol for r in ranking(ctx)] == ["NEXT", "SLOW"]


# ── a holding is not added to ────────────────────────────────────────────


def test_a_ranked_holding_below_its_stop_is_not_topped_up(make_context):
    ctx = ready(make_context, market(DIPPED=DIPPED), {"DIPPED": 1, "SLOW": 1})
    resize_positions(ctx, bull=True, ranks=ranking(ctx))
    actions = {sym: row["action"] for sym, row in rows(ctx, "sizing").items()}
    assert actions == {"DIPPED": "SKIP:disqualified:trailing_stop", "SLOW": "BUY"}


@pytest.mark.parametrize("held_back", [(), ("quantity_differs",)])
def test_a_holding_no_ranking_speaks_for_is_asked_as_well(make_context, held_back):
    """With no most-traded universe and an empty ranking no filter has looked at it, and its price has come back."""
    broker = market(DIPPED=DIPPED, FINE=RISING)
    broker.ltps["NSE:DIPPED"] = RISING[-1]
    ctx = ready(make_context, broker, {"DIPPED": 1, "FINE": 1}, universe_most_traded=0)
    resize_positions(ctx, bull=True, ranks=[], held_back=held_back)
    actions = {sym: row["action"] for sym, row in rows(ctx, "sizing").items()}
    assert actions == {
        "DIPPED": "SKIP:disqualified:trailing_stop",
        "FINE": "SKIP:reconcile" if held_back else "BUY",
    }


def test_a_holding_no_ranking_speaks_for_and_without_a_stop_is_not_topped_up(make_context):
    broker = market(LONG=trending_closes(130, daily=0.002))
    ctx = ready(make_context, broker, {"LONG": 1}, universe_most_traded=0, atr_period=70)
    resize_positions(ctx, bull=True, ranks=[])
    assert rows(ctx, "sizing")["LONG"]["action"] == "SKIP:disqualified:no_stop"


def test_a_reason_it_had_already_stands(make_context):
    def action(prepare, **settings) -> str:
        ctx = ready(make_context, market(DIPPED=DIPPED), {"DIPPED": 1}, **settings)
        prepare(ctx)
        resize_positions(ctx, bull=True, ranks=[])
        Path(ctx.settings.state_file).unlink()  # the next one is due as well
        return rows(ctx, "sizing")["DIPPED"]["action"]

    def tried(ctx):
        ctx.portfolio.intents.append((TradeIntent("DIPPED", "SELL", 1, "exit:rank_cutoff", 1.0), None))

    def sold(ctx):
        record_trade(ctx, "SELL", "DIPPED", 1, 100.0)

    def poor(ctx):
        ctx.portfolio.cash = 1.0
        ctx.portfolio.positions["SLOW"] = 1_000
        ctx.settings = ctx.settings.model_copy(update={"risk_factor": 0.5, "max_weight": 1.0})
        ctx.params = None

    assert action(tried, universe_most_traded=0) == "SKIP:exit_wanted"
    assert action(poor, universe_most_traded=0) == "SKIP:no_cash"
    assert action(sold, universe_most_traded=0) == "SKIP:sold_today"
    assert action(lambda ctx: None) == "SKIP:disqualified:not_in_universe"  # with the most-traded universe on


def test_a_decrease_of_a_holding_below_its_stop_goes(make_context):
    ctx = ready(make_context, market(DIPPED=DIPPED), {"DIPPED": 100_000}, universe_most_traded=0)
    resize_positions(ctx, bull=True, ranks=[])
    assert rows(ctx, "sizing")["DIPPED"]["action"] == "SELL"


# ── the price the order would go out at ──────────────────────────────────
TOP = level_of(snapshot("TOP", RISING))  # the stop of a name that has only risen, about a tenth under its last close
UNDER = math.nextafter(TOP, 0)
MODES: dict[str, dict[str, Any]] = {
    "a paper run": {},
    "a plan": {"plan_only": True},
    "a live run": {"allow_kite_execution": True, "reconcile": "off"},
}
ALL_MODES = pytest.mark.parametrize("settings", MODES.values(), ids=MODES.keys())


def two_names(price: float) -> FakeBroker:
    """TOP is ranked first and has fallen to ``price`` since its last close; NEXT comes after it."""
    broker = market(TOP=RISING, NEXT=trending_closes(260, daily=0.002))
    broker.ltps["NSE:TOP"] = price
    return broker


def asked(ctx, symbol: str) -> int:
    """How often the broker was asked for the price of this one name alone."""
    return sum(1 for name, keys in ctx.broker.calls if name in ("ltp", "quote") and keys == [f"NSE:{symbol}"])


def test_the_rule_is_below_the_level_and_not_at_it():
    snap = snapshot("TOP", RISING)
    assert [price_refusal(snap, price, P) for price in (UNDER, TOP, RISING[-1])] == ["below_stop", None, None]
    assert price_refusal(None, 100.0, P) == "no_stop"


@ALL_MODES
def test_a_new_position_at_a_price_below_the_stop_is_not_sent_and_the_next_name_is(make_context, caplog, settings):
    ctx = ready(make_context, two_names(UNDER), **settings)
    with caplog.at_level("INFO", logger="stocks_on_the_move"):
        run(ctx)
    decisions = {sym: row["decision"] for sym, row in rows(ctx, "candidates").items()}
    assert decisions["TOP"] == "SKIP:below_stop" and decisions["NEXT"] == "BUY"
    assert rows(ctx, "ranking")["TOP"]["qualified"] == "true"  # nothing was wrong with it at its last close
    assert list(ctx.portfolio.positions) == ["NEXT"] and "TOP" not in {o.symbol for o in ctx.broker.orders}
    assert "TOP" not in rows(ctx, "orders")
    assert f"below its trailing stop, {TOP:.2f}; BUY" in caplog.text
    assert asked(ctx, "TOP") == 1  # the price it would have paid, read once


@ALL_MODES
def test_a_new_position_at_its_stop_is_bought(make_context, settings):
    ctx = ready(make_context, two_names(TOP), **settings)
    run(ctx)
    assert list(ctx.portfolio.positions) == ["TOP"]


@ALL_MODES
def test_an_increase_below_the_stop_is_not_sent_and_the_holding_stays(make_context, settings):
    ctx = ready(make_context, two_names(UNDER), max_positions=2, **settings)
    write_portfolio(ctx.settings.portfolio_file, {"TOP": 1, "NEXT": 1})
    run(ctx)
    assert {sym: row["action"] for sym, row in rows(ctx, "sizing").items()} == {"TOP": "SKIP:below_stop", "NEXT": "BUY"}
    assert rows(ctx, "exits")["TOP"]["decision"] == "HOLD" and ctx.portfolio.positions["TOP"] == 1


def test_a_price_below_the_stop_holds_back_no_sale(make_context):
    """The decrease, the trim, the exit on another rule and the sale outside any step, all of a collapsed name."""

    def sold(positions: dict[str, int], **settings) -> list[str]:
        ctx = ready(make_context, two_names(UNDER / 2), max_positions=2, **settings)
        write_portfolio(ctx.settings.portfolio_file, positions)
        run(ctx)
        Path(ctx.settings.state_file).unlink(missing_ok=True)
        Path(ctx.settings.trades_ledger_file).unlink()
        return [i.reason for i, fill in ctx.portfolio.intents if i.symbol == "TOP" and fill is not None]

    assert sold({"TOP": 10_000}) == ["resize"]
    assert sold({"TOP": 10_000}, resize_after_days=0, trim_above_weight=0.15) == ["trim"]
    assert sold({"TOP": 10}, cut_off_pct=0.1) == ["exit:rank_cutoff"]
    ctx = ready(make_context, two_names(UNDER), {"TOP": 5})
    assert safe_sell(ctx, "TOP", 5) is not None


def test_a_buy_outside_any_step_is_not_tested(make_context):
    ctx = ready(make_context, two_names(UNDER))
    assert ctx.snapshots == {} and safe_buy(ctx, "TOP", 1) is not None


# ── the order of the reasons ─────────────────────────────────────────────


def buying(symbol: str, qty: int = 1, reason: str = "new_position") -> TradeIntent:
    return TradeIntent(symbol, "BUY", qty, reason, 100.0)


def test_what_comes_before_the_stop_and_what_after_it(make_context):
    ctx = ready(make_context, two_names(UNDER))
    ranking(ctx)
    assert sendable(ctx, buying("TOP", 0)) == "min_shares"
    assert sendable(ctx, buying("TOP", 10**9)) == "below_stop"  # and not no_cash
    assert sendable(ctx, buying("NEXT", 10**9)) == "no_cash"
    for price in (0.0, math.nan, math.inf):
        ctx.broker.ltps["NSE:TOP"] = price
        assert sendable(ctx, buying("TOP")) == "no_price"
    assert sendable(ctx, TradeIntent("TOP", "SELL", 1, "exit:gap", 100.0)) == (math.inf, "MARKET")  # a sale: as ever
    del ctx.broker.ltps["NSE:TOP"]
    assert sendable(ctx, buying("TOP")) == "no_price"
    ctx.snapshots.pop("NEXT")
    assert sendable(ctx, buying("NEXT")) == "no_stop" == sendable(ctx, buying("NEXT", reason="resize"))


def test_without_market_orders_the_best_ask_is_the_price(make_context):
    broker = market(**{"TOP-BE": RISING})
    ctx = ready(make_context, broker)
    ranking(ctx)

    def answer(last: float, ask: float | None) -> object:
        broker.quotes["NSE:TOP-BE"] = Quote(last_price=last, best_bid=last, best_ask=ask)
        return sendable(ctx, buying("TOP-BE"))

    assert answer(UNDER, TOP) == (TOP, "LIMIT")  # what it would pay, and not the last price
    assert answer(UNDER, UNDER) == answer(TOP * 1.01, UNDER) == "below_stop"
    assert answer(UNDER / 2, UNDER) == "spread" and answer(UNDER, None) == "empty_book"
    for ask in (0.0, math.nan, math.inf, -math.inf):  # an ask that is no price has no spread and no stop to pass
        assert answer(UNDER, ask) == answer(TOP * 1.01, ask) == "no_price"


def test_a_buy_the_comparison_holds_back_keeps_that_word(make_context):
    ctx = ready(make_context, two_names(UNDER))
    buy_candidates(ctx, ranking(ctx), True, 100_000.0, held_back=("quantity_differs",))
    assert rows(ctx, "candidates")["TOP"]["decision"] == "SKIP:reconcile" and asked(ctx, "TOP") == 0


# ── in a replay ──────────────────────────────────────────────────────────


def day_of(closes: list[float], *bar: float) -> pd.DataFrame:
    """The candles of a name up to the run date, whose own bar is open, high, low and close; without one it has none."""
    if not bar:
        return pd.DataFrame(make_candles(closes, end=LAST_SESSION))
    frame = pd.DataFrame(make_candles([*closes, closes[-1]], end=RUN_DAY))
    frame.loc[len(closes), ["open", "high", "low", "close"]] = list(bar)
    return frame


def test_a_replay_refuses_it_at_the_open_and_records_it(make_context):
    level = level_of(snapshot("TOP", RISING))
    frames = {
        "TOP": day_of(RISING, level - 1, level + 5, level - 5, level + 5),
        "NEXT": day_of(trending_closes(260, daily=0.002), 168.0, 169.0, 167.0, 168.0),
        "NIFTY 50": pd.DataFrame(make_candles(trending_closes(261, start=20_000.0, daily=0.001), end=RUN_DAY)),
    }
    ctx, _ = tiny_replay(make_context, frames, cut_off_pct=1.0, max_positions=1)
    ctx.universe = StaticUniverse(["TOP", "NEXT"])
    run(ctx)
    assert [(i.symbol, reason) for i, reason in ctx.portfolio.refusals.items()] == [("TOP", "below_stop")]
    assert list(ctx.portfolio.positions) == ["NEXT"]


@pytest.mark.parametrize(
    ("bar", "cash", "refusal"),
    [
        ((), 1e6, "no_price"),  # no candle on the run date: its quote is its last close, below its stop
        ((DIPPED[-1] * 1.01,) * 4, 1e6, "below_stop"),  # one price all day, above the last close: locked, but for that
        ((DIPPED[-1],) * 4, 0.0, "below_stop"),
    ],
)
def test_where_the_stop_stands_among_a_replays_refusals(make_context, caplog, bar, cash, refusal):
    ctx, _ = tiny_replay(make_context, {"DIPPED": day_of(DIPPED, *bar)})
    ctx.portfolio.positions, ctx.portfolio.cash = {"DIPPED": 1}, cash
    gather_snapshots(ctx, ())
    order = buying("DIPPED", reason="resize")
    with caplog.at_level("INFO", logger="stocks_on_the_move"):
        assert trade(ctx, order) is None and ctx.portfolio.refusals[order] == refusal
    said = "No price for DIPPED" if refusal == "no_price" else "below its trailing stop"
    assert [said in record.getMessage() for record in caplog.records] == [True]  # the one reason, and no other
    none = buying("DIPPED", 0, "resize")
    assert trade(ctx, none) is None and ctx.portfolio.refusals[none] == "min_shares"
