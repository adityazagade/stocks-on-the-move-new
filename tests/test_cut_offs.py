"""One cut-off to buy by and a wider one to hold by (ADR-045).

The rest of the suite was written for one, and ``conftest.make_settings``
gives it a hold cut-off of 0, which is "the same as ``CUT_OFF_PCT``". The
tests here name both, or leave them to the settings.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from fakes import EVEN_WEEK_WEDNESDAY, make_candles, trending_closes
from stocks_on_the_move import backtest as bt
from stocks_on_the_move.context import TradeIntent
from stocks_on_the_move.ledger import record_trade, write_portfolio
from stocks_on_the_move.params import StrategyParams
from stocks_on_the_move.pipeline import resize_positions, run
from stocks_on_the_move.rules import exit_check
from stocks_on_the_move.settings import HOLD_CUT_OFF_TOO_LOW, SettingsError
from stocks_on_the_move.universe import PriceBands, StaticUniverse
from test_reconcile import LAST_SESSION, bull_market, read_table
from test_rules import rank_item, snapshot
from test_stop_entries import DIPPED, RISING, market, ready
from test_trim import from_environment

TODAY = EVEN_WEEK_WEDNESDAY.date()

# ten names, each above its average with no gap and no stop near, so that a place in the ranking is all that differs
TEN = {f"N{place:02d}": 0.0045 - 0.0004 * place for place in range(1, 11)}


def both(of) -> tuple[float, float]:
    return of.cut_off_pct, of.hold_cut_off_pct


# ── what is in force ─────────────────────────────────────────────────────
def test_with_nothing_said_a_fifth_is_bought_from_and_a_third_and_a_little_is_held(monkeypatch, make_settings):
    settings = from_environment(monkeypatch)
    assert both(settings) == both(make_settings(shipped=True)) == (0.20, 0.35)
    assert both(StrategyParams()) == both(StrategyParams.from_settings(settings)) == (0.20, 0.35)
    assert StrategyParams().hold_cut_off == 0.35


ALONE = {
    "a narrower entry": ({"CUT_OFF_PCT": "0.10"}, (0.10, 0.35)),
    "an entry as wide as the hold": ({"CUT_OFF_PCT": "0.35"}, (0.35, 0.35)),
    "the rule of before": ({"HOLD_CUT_OFF_PCT": "0"}, (0.20, 0.20)),
    "the rule of before, in its number": ({"HOLD_CUT_OFF_PCT": "0.2"}, (0.20, 0.20)),
    "never on rank": ({"HOLD_CUT_OFF_PCT": "1"}, (0.20, 1.0)),
    "both wide": ({"CUT_OFF_PCT": "1", "HOLD_CUT_OFF_PCT": "0"}, (1.0, 1.0)),
}


@pytest.mark.parametrize(("values", "in_force"), ALONE.values(), ids=ALONE)
def test_what_a_line_says_from_the_environment_and_from_set(monkeypatch, values, in_force):
    said = bt.parse_overrides([f"{name.lower()}={value}" for name, value in values.items()], StrategyParams())
    read = StrategyParams.from_settings(from_environment(monkeypatch, **values))
    assert both(said) == both(read)
    assert (said.cut_off_pct, said.hold_cut_off) == (read.cut_off_pct, read.hold_cut_off) == in_force


@pytest.mark.parametrize("values", [{"CUT_OFF_PCT": "0.36"}, {"HOLD_CUT_OFF_PCT": "0.19"}], ids=["entry", "hold"])
def test_a_hold_tighter_than_the_entry_is_refused_and_the_message_names_both(monkeypatch, values):
    assert "HOLD_CUT_OFF_PCT" in HOLD_CUT_OFF_TOO_LOW and " CUT_OFF_PCT" in HOLD_CUT_OFF_TOO_LOW
    with pytest.raises(SettingsError) as refused:
        from_environment(monkeypatch, **values)
    assert f"  HOLD_CUT_OFF_PCT: Value error, {HOLD_CUT_OFF_TOO_LOW}" in str(refused.value)
    with pytest.raises(ValueError, match="^" + HOLD_CUT_OFF_TOO_LOW):
        bt.parse_overrides([f"{name.lower()}={value}" for name, value in values.items()], StrategyParams())


def test_an_entry_that_is_no_fraction_is_refused_for_itself_alone(monkeypatch):
    with pytest.raises(SettingsError) as refused:
        from_environment(monkeypatch, CUT_OFF_PCT="1.5")
    assert "\n  CUT_OFF_PCT: " in str(refused.value) and "HOLD_CUT_OFF_PCT" not in str(refused.value)


@pytest.mark.parametrize("bad", ["0", "-0.1", "1.01", "nan"])
def test_a_parameter_set_refuses_an_entry_the_setting_would_refuse(bad):
    with pytest.raises(ValueError, match="^cut_off_pct is a fraction of the ranking, above 0 and at most 1"):
        bt.parse_overrides([f"cut_off_pct={bad}", "hold_cut_off_pct=1"], StrategyParams())


@pytest.mark.parametrize("bad", ["-0.1", "1.01", "nan"])
def test_a_parameter_set_refuses_a_hold_the_setting_would_refuse(bad):
    with pytest.raises(ValueError, match="^hold_cut_off_pct is a fraction of the ranking, from 0 to 1"):
        bt.parse_overrides([f"hold_cut_off_pct={bad}"], StrategyParams())


# ── the exit rule ────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("hold", "place", "sold"),
    [(0.35, 174, False), (0.35, 175, True), (0, 99, False), (0, 100, True), (1, 499, False)],
)
def test_the_exit_is_one_place_beyond_the_hold_cut_off(hold, place, sold):
    params = dataclasses.replace(StrategyParams(), hold_cut_off_pct=hold)
    snap = snapshot("UP", trending_closes(120, daily=0.001))
    check = exit_check(snap, rank_item("UP", close=200.0, ma100=150.0), place / 499, params)
    assert check.reasons == (("rank_cutoff",) if sold else ())


# ── whole runs ───────────────────────────────────────────────────────────
def a_run(make_context, holds: dict[str, int], *, set_too: dict | None = None, **settings):
    """A run over the ten names. ``set_too`` changes the parameters beside the settings, as ``--set`` does."""
    ctx = make_context(bull_market(TEN), artifacts=True, **settings)
    ctx.universe = StaticUniverse(TEN)
    if set_too:
        ctx.params = dataclasses.replace(StrategyParams.from_settings(ctx.settings), **set_too)
    write_portfolio(ctx.settings.portfolio_file, holds)
    run(ctx)
    return ctx


def column(ctx, table: str, name: str) -> dict[str, str]:
    return {row["symbol"]: row[name] for row in read_table(ctx.artifacts.path / f"{table}.csv")}


def test_what_ships_keeps_a_holding_between_the_two_lines_and_buys_none_there(make_context):
    ctx = a_run(make_context, {"N03": 7, "N04": 7}, shipped=True)  # places 3 and 4 of ten: 30% and 40%
    assert list(column(ctx, "ranking", "rank")) == list(TEN)
    assert column(ctx, "exits", "decision") == {"N03": "HOLD", "N04": "SELL"}
    assert column(ctx, "exits", "reasons") == {"N03": "", "N04": "rank_cutoff"}
    assert set(ctx.portfolio.positions) == {"N01", "N02", "N03"} and ctx.portfolio.positions["N03"] == 7
    decisions = column(ctx, "candidates", "decision")
    assert (decisions["N01"], decisions["N02"], decisions["N03"]) == ("BUY", "BUY", "SKIP:beyond_cutoff")


def test_with_the_hold_at_0_the_same_holding_is_sold(make_context):
    ctx = a_run(make_context, {"N03": 7}, shipped=True, hold_cut_off_pct=0)
    assert column(ctx, "exits", "reasons") == {"N03": "rank_cutoff"}
    assert set(ctx.portfolio.positions) == {"N01", "N02"}


SET = {
    "the entry alone": ({"cut_off_pct": 0.35}, {"N01", "N02", "N03"}),
    "the hold alone": ({"hold_cut_off_pct": 0.5}, {"N01", "N02", "N05"}),
    "both": ({"cut_off_pct": 0.1, "hold_cut_off_pct": 0.1}, {"N01"}),
}


@pytest.mark.parametrize(("set_too", "after"), SET.values(), ids=SET)
def test_a_parameter_set_moves_the_end_it_names_whatever_the_settings_say(make_context, set_too, after):
    ctx = a_run(make_context, {"N05": 7}, set_too=set_too, shipped=True)
    assert set(ctx.portfolio.positions) == after


# ── the rebalance ────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("held", "action", "moved"),
    [({"N02": 1}, "BUY", 1), ({"N03": 1}, "SKIP:beyond_cutoff", 0), ({"N03": 900}, "SELL", -1)],
    ids=["inside the entry cut-off", "between the two, too small", "between the two, too large"],
)
def test_a_rebalance_adds_nothing_beyond_the_entry_cut_off_and_still_reduces(make_context, held, action, moved):
    ctx = a_run(make_context, held, shipped=True, force_resize=True, max_positions=1)
    ((symbol, before),) = held.items()
    assert column(ctx, "exits", "decision") == {symbol: "HOLD"}
    assert column(ctx, "sizing", "action") == {symbol: action}
    after = ctx.portfolio.positions[symbol]
    assert (after > before) - (after < before) == moved


def test_a_holding_the_run_tried_to_sell_still_reads_so_in_the_sizing(make_context):
    broker = bull_market(TEN)
    broker.script_fills("N04", ("REJECTED", 0, 0.0))
    ctx = make_context(broker, artifacts=True, shipped=True, force_resize=True, max_positions=1)
    ctx.universe = StaticUniverse(TEN)
    write_portfolio(ctx.settings.portfolio_file, {"N04": 1})
    run(ctx)
    assert column(ctx, "sizing", "action") == {"N04": "SKIP:exit_wanted"}  # ADR-047's reason, as before


def test_the_refusal_comes_after_every_other_but_the_comparisons(make_context):
    def action(prepare=lambda ctx: None, name="FINE", held_back=()) -> str:
        broker = market(FINE=RISING, DIPPED=DIPPED)
        ctx = ready(make_context, broker, {name: 1}, universe_most_traded=0, cut_off_pct=0.5)
        ctx.portfolio.cash = 1_000_000.0
        prepare(ctx)
        ranks = [rank_item("TOP", close=2.0, ma100=1.0), rank_item(name, close=2.0, ma100=1.0)]  # the second of two
        resize_positions(ctx, bull=True, ranks=ranks, held_back=held_back)
        Path(ctx.settings.state_file).unlink()  # the next one is due as well
        return column(ctx, "sizing", "action")[name]

    def tried(ctx):
        ctx.portfolio.intents.append((TradeIntent("FINE", "SELL", 1, "exit:rank_cutoff", 1.0), None))

    assert action() == action(held_back=("cash_shortfall",)) == "SKIP:beyond_cutoff"
    assert action(tried) == "SKIP:exit_wanted"
    assert action(lambda ctx: record_trade(ctx, "SELL", "FINE", 1, 100.0)) == "SKIP:sold_today"
    assert action(name="DIPPED") == "SKIP:disqualified:trailing_stop"


def test_a_disqualified_holding_between_the_lines_keeps_its_own_reason(make_context):
    broker = bull_market({name: drift for name, drift in TEN.items() if name != "N03"})
    broker.add_equity("N03-BE", 93, trending_closes(260, daily=TEN["N03"]), end=LAST_SESSION)
    ctx = make_context(broker, artifacts=True, shipped=True, force_resize=True, max_positions=1)
    ctx.universe = StaticUniverse(TEN)
    ctx.bands = PriceBands({("N03", "BE"): 2.0}, TODAY, "fresh")
    write_portfolio(ctx.settings.portfolio_file, {"N03-BE": 1})
    run(ctx)
    assert column(ctx, "exits", "decision") == {"N03-BE": "HOLD"}
    assert column(ctx, "sizing", "action") == {"N03-BE": "SKIP:disqualified:price_band"}


def test_a_kept_holding_outside_the_most_traded_is_judged_by_the_hold_cut_off(make_context):
    broker = bull_market(TEN)
    token = next(i.token for i in broker._instruments if i.tradingsymbol == "N03")
    broker.candles[token] = make_candles(trending_closes(260, daily=TEN["N03"]), end=LAST_SESSION, volume=10)
    for hold, kept in ((0.35, True), (0, False)):
        settings = {"universe_most_traded": 9, "universe_hold_rank": 10, "universe_min_price": 0.0}
        ctx = make_context(broker, artifacts=True, shipped=True, hold_cut_off_pct=hold, **settings)
        ctx.universe = StaticUniverse(TEN)
        write_portfolio(ctx.settings.portfolio_file, {"N03": 7})  # the least traded: two of the nine score higher
        run(ctx)
        assert column(ctx, "ranking", "rank")["N03"] == ""
        assert float(column(ctx, "exits", "pct_rank")["N03"]) == pytest.approx(3 / 9, abs=1e-6)
        assert ("N03" in ctx.portfolio.positions) is kept
