"""Tests for the trailing stop at entry: the run buys nothing its own stop would sell (ADR-046).

On the last close, among the entry filters and in the rebalance.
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
from stocks_on_the_move.context import TradeIntent, build_token_cache
from stocks_on_the_move.indicators import Snapshot
from stocks_on_the_move.ledger import init_cash_balance, record_trade
from stocks_on_the_move.params import StrategyParams
from stocks_on_the_move.pipeline import rank_step, resize_positions, run
from stocks_on_the_move.rules import (
    disqualification,
    evaluate,
    exit_check,
    stop_disqualification,
    stop_level,
    trailing_stop,
)
from stocks_on_the_move.universe import StaticUniverse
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
