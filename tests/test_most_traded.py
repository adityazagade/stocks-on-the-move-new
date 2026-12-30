"""The most-traded universe (ADR-044, ADR-052), each rule through a run or the step it is about."""

from __future__ import annotations

import csv
import dataclasses
import itertools
import logging
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from fakes import LAST_SESSION, FakeBroker, make_candles, trending_closes
from stocks_on_the_move import backtest as bt
from stocks_on_the_move.broker import Instrument, KiteBroker
from stocks_on_the_move.context import RunContext, build_token_cache
from stocks_on_the_move.ledger import init_cash_balance, write_portfolio
from stocks_on_the_move.params import StrategyParams
from stocks_on_the_move.pipeline import raise_cash_if_needed, rank_step, resize_positions, run
from stocks_on_the_move.settings import Settings, SettingsError
from stocks_on_the_move.universe import StaticUniverse

NIFTY = Instrument(256265, "NIFTY 50", "NSE", "INDICES", "EQ")
BUSIEST = 4**12  # the volume of the first place by turnover; each place after it trades a quarter of the one before


@dataclass(frozen=True)
class Name:
    """A name of the fake exchange: its place by turnover, how it has moved, and what sets it apart."""

    place: int
    daily: float = 0.001
    closes: list[float] | None = None
    volume: int | None = None
    listed: bool = True
    extra: dict = field(default_factory=dict)

    def candles(self) -> list:
        closes = trending_closes(260, daily=self.daily) if self.closes is None else self.closes
        volume = BUSIEST // 4 ** (self.place - 1) if self.volume is None else self.volume
        return make_candles(closes, end=LAST_SESSION, volume=volume)


def exchange(names: dict[str, Name]) -> FakeBroker:
    broker = FakeBroker(instruments=[NIFTY])
    broker.candles[NIFTY.token] = make_candles(trending_closes(260, start=20_000.0, daily=0.001), end=LAST_SESSION)
    for token, (symbol, name) in enumerate(names.items(), start=1):
        candles = name.candles()
        broker.add_equity(symbol, token, [c["close"] for c in candles], end=LAST_SESSION)
        broker.candles[token] = candles
    return broker


@pytest.fixture
def ready(make_context, tmp_path):
    """``ready(names, held, **settings)`` -> a context over that exchange, holding ``held``, its account written.

    Each has a directory of its own, for the candles as for the ledgers: a test may make two and compare them.
    """
    made = itertools.count()

    def make(names: dict[str, Name], held: dict[str, int] | None = None, **settings) -> RunContext:
        own = tmp_path / f"account-{next(made)}"
        values = {"universe_most_traded": 4, "cut_off_pct": 0.5, "force_resize": True} | settings
        ctx = make_context(
            exchange(names),
            artifacts=True,
            state_files=False,
            runs_dir=own / "runs",
            cache_dir=own / "candles",
            **values,
        )
        ctx.universe = StaticUniverse({symbol for symbol, name in names.items() if name.listed})
        Path(ctx.settings.portfolio_file).parent.mkdir(parents=True, exist_ok=True)
        write_portfolio(ctx.settings.portfolio_file, held or {})
        ctx.portfolio.positions = dict(held or {})
        return ctx

    return make


def table(ctx: RunContext, name: str) -> list[dict]:
    assert ctx.artifacts.path is not None
    with open(ctx.artifacts.path / f"{name}.csv", newline="") as f:
        return list(csv.DictReader(f))


def by_symbol(ctx: RunContext, name: str) -> dict[str, dict]:
    return {row["symbol"]: row for row in table(ctx, name)}


def ranked(ctx: RunContext) -> list[str]:
    """The names with a place in the ranking, best first."""
    return [row["symbol"] for row in table(ctx, "ranking") if row["rank"]]


# four names in the set, best momentum first, and room below them
SET = {"AAA": Name(1, 0.004), "BBB": Name(2, 0.003), "CCC": Name(3, 0.002), "DDD": Name(4, 0.001)}


def step_six(ctx: RunContext) -> list:
    """The rank step alone, on a context whose tokens and cash are loaded."""
    init_cash_balance(ctx)
    build_token_cache(ctx)
    assert ctx.universe is not None
    symbols = ctx.universe.symbols()
    return rank_step(ctx, [i for i in ctx.broker.instruments("NSE") if i.tradingsymbol in symbols])


# ── off ──────────────────────────────────────────────────────────────────


def test_off_changes_nothing_whatever_the_other_two_settings_are(ready):
    names = SET | {"QUIET": Name(9, 0.005), "PENNY": Name(5, closes=trending_closes(260, start=2.0, daily=0.002))}
    names["BARE"] = Name(8, closes=trending_closes(126))
    held = {"QUIET": 5, "PENNY": 40, "DDD": 3, "BARE": 1}
    tables = ("universe", "ranking", "exits", "sizing", "candidates", "trades", "orders")
    seen = []
    for others in ({}, {"universe_hold_rank": 1, "universe_min_price": 5_000}):
        ctx = ready(names, held, universe_most_traded=0, **others)
        run(ctx)
        seen.append([table(ctx, name) for name in tables])
        assert ctx.unplaced == {}
    assert seen[0] == seen[1]
    assert len(ranked(ctx)) == 6  # every name on the list that has a score
    assert {r["reason"] for r in seen[0][0]} == {"", "history"}


# ── the set and the ranking ──────────────────────────────────────────────


def test_the_name_after_the_count_is_not_ranked_and_not_bought(ready):
    names = SET | {"FAST": Name(5, 0.006)}  # the best momentum of all, and fifth by turnover
    whole = ready(names, universe_most_traded=0)
    run(whole)
    assert ranked(whole)[0] == "FAST" and "FAST" in whole.portfolio.positions

    ctx = ready(names)
    run(ctx)

    assert ranked(ctx) == ["AAA", "BBB", "CCC", "DDD"]
    assert [row["pct_rank"] for row in table(ctx, "ranking")] == ["0.250000", "0.500000", "0.750000", "1.000000"]
    row = by_symbol(ctx, "universe")["FAST"]
    assert (row["status"], row["reason"], row["turnover_rank"]) == ("excluded", "turnover", "5")
    assert row["last"] != "" and row["ma100"] != ""  # its numbers are still there to read
    assert "FAST" not in by_symbol(ctx, "candidates") and "FAST" not in by_symbol(ctx, "ranking")
    assert set(ctx.portfolio.positions) == {"AAA", "BBB"}  # the top half of four, not of five


def test_the_count_ends_between_two_equal_turnovers_in_alphabetical_order(ready):
    twins = {s: Name(4, 0.001) for s in ("TWIN-B", "TWIN-C", "TWIN-A")}
    ctx = ready({k: SET[k] for k in ("AAA", "BBB", "CCC")} | twins)
    step_six(ctx)
    assert ranked(ctx) == ["AAA", "BBB", "CCC", "TWIN-A"]
    assert by_symbol(ctx, "universe")["TWIN-B"]["turnover_rank"] == "5"


def test_a_name_that_trades_nothing_most_days_has_no_place_however_well_it_moves(ready):
    ctx = ready(SET | {"STILL": Name(0, 0.006, volume=0)}, universe_most_traded=10)
    step_six(ctx)
    row = by_symbol(ctx, "universe")["STILL"]
    assert (row["status"], row["reason"], row["turnover"], row["turnover_rank"]) == ("excluded", "turnover", "", "")
    assert ranked(ctx) == ["AAA", "BBB", "CCC", "DDD"]


def test_an_entry_filter_still_speaks_for_a_name_in_the_set_and_no_longer_for_one_outside_it(ready):
    faller = trending_closes(260, daily=-0.002)
    ctx = ready({**SET, "CCC": Name(3, closes=faller), "FAR": Name(9, closes=faller), "NEW": Name(2, closes=[1.0])})
    step_six(ctx)
    rows = {s: (r["status"], r["reason"]) for s, r in by_symbol(ctx, "universe").items()}
    assert rows["CCC"] == ("disqualified", "below_ma100")
    assert rows["FAR"] == ("excluded", "turnover")
    assert rows["NEW"] == ("excluded", "history")


def ending_at(price: float) -> list[float]:
    closes = trending_closes(260, daily=0.006)
    return [c * price / closes[-1] for c in closes[:-1]] + [price]


def test_the_price_floor_keeps_a_name_out_and_none_takes_its_place(ready):
    cheap, at_floor = Name(2, closes=ending_at(9.99), volume=10**9), Name(1, closes=ending_at(10.0), volume=2 * 10**9)
    names = {"CHEAP": cheap, "FLOOR": at_floor, "AAA": Name(3, 0.002), "BBB": Name(4, 0.001), "NEXT": Name(5, 0.004)}
    ctx = ready(names)
    run(ctx)

    rows = by_symbol(ctx, "universe")
    assert {s: r["turnover_rank"] for s, r in rows.items() if s in ("CHEAP", "FLOOR")} == {"CHEAP": "2", "FLOOR": "1"}
    assert (rows["CHEAP"]["status"], rows["CHEAP"]["reason"]) == ("excluded", "price")
    assert rows["NEXT"]["reason"] == "turnover"  # fifth, and it stays out
    assert ranked(ctx) == ["FLOOR", "AAA", "BBB"]
    assert "FLOOR" in ctx.portfolio.positions and "CHEAP" not in ctx.portfolio.positions

    no_floor = ready(names, universe_min_price=0)
    step_six(no_floor)
    assert "CHEAP" in ranked(no_floor)


def test_the_qualified_scope_ranks_the_part_of_the_set_that_may_be_bought(ready):
    names = {**SET, "CCC": Name(3, closes=trending_closes(260, daily=-0.002)), "FAST": Name(5, 0.006)}
    ctx = ready(names, {"FAST": 5})
    ctx.params = dataclasses.replace(StrategyParams.from_settings(ctx.settings), rank_scope="qualified")
    step_six(ctx)
    assert ranked(ctx) == ["AAA", "BBB", "DDD"]
    assert ctx.unplaced["FAST"].pct_rank == pytest.approx(1 / 3)


# ── a holding outside the set ────────────────────────────────────────────

STEADY = trending_closes(260, daily=0.0035)  # a score between AAA's and BBB's


@pytest.mark.parametrize(
    ("closes", "reasons"),
    [
        (STEADY, ""),
        (trending_closes(260, daily=0.0015), "rank_cutoff"),  # behind three of the four
        (STEADY[:-1] + [STEADY[-1] * 0.8], "below_ma100;gap;trailing_stop"),
        (STEADY[:-40] + [c * 1.2 for c in STEADY[-40:]], "gap"),
        (STEADY[:-9] + [STEADY[-9] * 0.975**n for n in range(1, 10)], "rank_cutoff;below_ma100;trailing_stop"),
    ],
)
def test_a_kept_holding_is_judged_by_each_usual_exit_and_moves_no_other_name(ready, closes, reasons):
    without = ready(SET)
    run(without)
    ctx = ready(SET | {"KEPT": Name(6, closes=closes)}, {"KEPT": 5}, max_gap_pct=0.15)
    run(ctx)

    row = by_symbol(ctx, "exits")["KEPT"]
    assert row["reasons"] == reasons and row["decision"] == ("SELL" if reasons else "HOLD")
    above = sum(1 for r in table(ctx, "ranking") if r["rank"] and float(r["score"]) > ctx.unplaced["KEPT"].kept.score)
    assert float(row["pct_rank"]) == pytest.approx(min((above + 1) / 4, 1.0))
    assert row["rank"] == "" and float(row["close"]) == pytest.approx(closes[-1]) and row["ma100"] != ""

    def places(c: RunContext) -> list[tuple]:
        return [(r["rank"], r["symbol"], r["pct_rank"], r["score"]) for r in table(c, "ranking") if r["rank"]]

    assert places(ctx) == places(without)


def test_a_kept_holding_behind_every_name_has_the_percentile_1_and_a_cut_off_of_1_keeps_it(ready):
    ctx = ready(SET | {"SLOW": Name(5, 0.0002)}, {"SLOW": 5}, cut_off_pct=1.0)
    run(ctx)
    row = by_symbol(ctx, "exits")["SLOW"]
    assert (row["pct_rank"], row["decision"], row["reasons"]) == ("1.000000", "HOLD", "")


def test_an_equal_score_does_not_push_a_kept_holding_down(ready):
    ctx = ready(SET | {"SAME": Name(5, 0.003)}, {"SAME": 5})  # BBB's closes to the paisa
    run(ctx)
    assert by_symbol(ctx, "exits")["SAME"]["pct_rank"] == "0.500000"


def test_the_ranking_lists_a_kept_holding_after_the_ranked_names_and_before_the_unscored(ready):
    names = SET | {"SLOW": Name(5, 0.0002), "KEPT": Name(6, closes=STEADY), "NEW": Name(3, closes=[50.0] * 30)}
    names["FREE"] = Name(7, 0.005)  # outside the set and not held
    ctx = ready(names, {"SLOW": 5, "KEPT": 5, "NEW": 1}, universe_hold_rank=9)
    step_six(ctx)
    rows = table(ctx, "ranking")
    assert [r["symbol"] for r in rows] == ["AAA", "BBB", "CCC", "DDD", "KEPT", "SLOW", "NEW"]
    kept = rows[4]
    assert (kept["rank"], kept["pct_rank"], kept["qualified"], kept["reason"], kept["held"]) == (
        "",
        "0.500000",
        "false",
        "turnover",
        "true",
    )
    assert float(kept["score"]) > 0 and kept["close"] != ""
    assert (rows[6]["score"], rows[6]["reason"]) == ("", "history")


def test_a_holding_under_the_floor_is_kept(ready):
    names = {"CHEAP": Name(1, closes=ending_at(9.0), volume=10**9), **SET}
    ctx = ready(names, {"CHEAP": 5}, universe_most_traded=5)
    run(ctx)
    assert by_symbol(ctx, "exits")["CHEAP"]["decision"] == "HOLD"
    assert by_symbol(ctx, "ranking")["CHEAP"]["reason"] == "price"


def test_the_hold_rank_is_the_last_place_kept(ready):
    names = SET | {f"H{n}": Name(n, closes=STEADY) for n in (5, 6, 7, 8)}
    held = {f"H{n}": 5 for n in (5, 6, 7, 8)}
    ctx = ready(names, held)  # left at 0: one and a half times four
    run(ctx)
    rows = by_symbol(ctx, "exits")
    assert {s: (r["decision"], r["reasons"]) for s, r in rows.items()} == {
        "H5": ("HOLD", ""),
        "H6": ("HOLD", ""),
        "H7": ("SELL", "unranked:turnover"),
        "H8": ("SELL", "unranked:turnover"),
    }
    assert (rows["H7"]["rank"], rows["H7"]["pct_rank"], rows["H7"]["close"]) == ("", "1.000000", "")
    assert {o.symbol for o in ctx.broker.orders if o.side == "SELL"} == {"H7", "H8"}

    wider = ready(names, held, universe_hold_rank=7)
    run(wider)
    assert {s for s, r in by_symbol(wider, "exits").items() if r["decision"] == "SELL"} == {"H8"}


def test_a_holding_with_a_score_and_no_turnover_is_sold_as_turnover(ready):
    ctx = ready(SET | {"STILL": Name(0, closes=STEADY, volume=0)}, {"STILL": 5})
    run(ctx)
    assert by_symbol(ctx, "exits")["STILL"]["reasons"] == "unranked:turnover"


def test_a_holding_that_was_unranked_before_keeps_the_reason_it_had(ready):
    names = SET | {
        "SHORT": Name(9, closes=trending_closes(126)),
        "GONE": Name(1, closes=STEADY, listed=False),
        "FELL": Name(9, closes=trending_closes(260, daily=-0.002), listed=False),
        "BROKEN": Name(9),
    }
    held = {"SHORT": 1, "GONE": 1, "FELL": 1, "BROKEN": 1}
    reasons = []
    for count in (0, 4):
        ctx = ready(names, held, universe_most_traded=count)
        broken = next(i.token for i in ctx.broker.instruments("NSE") if i.tradingsymbol == "BROKEN")
        ctx.broker.candles[broken][-1]["close"] = "torn"
        run(ctx)
        reasons.append({s: r["reasons"] for s, r in by_symbol(ctx, "exits").items()})
    assert reasons[0] == reasons[1]
    assert reasons[1]["SHORT"] == "unranked:history"
    assert (reasons[1]["GONE"], reasons[1]["FELL"]) == ("unranked:not_in_universe", "unranked:below_ma100")
    assert reasons[1]["BROKEN"].startswith("unranked:error:")
    # a holding off the list takes no place from one on it, however much it trades
    assert "GONE" not in by_symbol(ctx, "universe")
    assert by_symbol(ctx, "universe")["AAA"]["turnover_rank"] == "1"


# ── the size rebalance ───────────────────────────────────────────────────


def test_no_holding_outside_the_ranking_is_increased_and_each_is_decreased(ready):
    names = {
        **SET,
        "KEPT": Name(5, closes=STEADY),
        "CHEAP": Name(1, closes=ending_at(9.0), volume=10**9),
        "FAR": Name(9, closes=STEADY),
        "BARE": Name(6, closes=trending_closes(126)),  # a turnover and an ATR size, and no score
        "GONE": Name(7, closes=STEADY, listed=False),
        "BBB": Name(2, 0.003),
    }
    outside = {"KEPT": "turnover", "CHEAP": "price", "FAR": "turnover", "BARE": "history", "GONE": "not_in_universe"}

    small = ready(names, dict.fromkeys([*outside, "BBB"], 1), universe_most_traded=5)
    resize_positions(small, bull=True, ranks=step_six(small))
    rows = by_symbol(small, "sizing")
    assert {s: rows[s]["action"] for s in outside} == {s: f"SKIP:disqualified:{why}" for s, why in outside.items()}
    assert all(int(rows[s]["delta"]) > 0 for s in outside)
    assert rows["BBB"]["action"] == "BUY"  # and a ranked one is
    assert [o.symbol for o in small.broker.orders] == ["BBB"]

    big = ready(names, dict.fromkeys(outside, 100_000), universe_most_traded=5, risk_factor=0.0001)
    resize_positions(big, bull=True, ranks=step_six(big))
    assert {s: r["action"] for s, r in by_symbol(big, "sizing").items()} == dict.fromkeys(outside, "SELL")


def test_off_a_holding_the_ranking_does_not_hold_is_increased_as_before(ready):
    ctx = ready(SET | {"BARE": Name(6, closes=trending_closes(126))}, {"BARE": 1}, universe_most_traded=0)
    resize_positions(ctx, bull=True, ranks=step_six(ctx))
    assert by_symbol(ctx, "sizing")["BARE"]["action"] == "BUY"


# ── an empty ranking ─────────────────────────────────────────────────────


def test_with_an_empty_ranking_nothing_is_judged_increased_or_bought_and_cash_is_still_raised(ready, caplog):
    unscored = {s: Name(n, closes=trending_closes(126)) for n, s in enumerate(("U1", "U2"), start=1)}
    names = unscored | {"KEPT": Name(3, closes=STEADY), "BIG": Name(4, closes=STEADY), "FREE": Name(5, 0.004)}
    held = {"KEPT": 1, "BIG": 2_000, "U1": 1}
    ctx = ready(names, held, universe_most_traded=2, universe_hold_rank=4, env_cashflow=-150_000)
    with caplog.at_level(logging.WARNING, logger="stocks_on_the_move"):
        run(ctx)

    assert ranked(ctx) == [] and table(ctx, "exits") == [] and "Ranking empty" in caplog.text
    kept = [r for r in table(ctx, "ranking") if r["reason"] == "turnover"]
    assert {(r["symbol"], r["rank"], r["pct_rank"]) for r in kept} == {("KEPT", "", ""), ("BIG", "", "")}
    assert all(r["score"] != "" for r in kept)
    reasons = {(t["symbol"], t["side"]) for t in table(ctx, "trades")}
    assert ("BIG", "SELL") in reasons and not [o for o in ctx.broker.orders if o.side == "BUY"]
    sold_for = {i.reason for i, _ in ctx.portfolio.intents}
    assert sold_for == {"raise_cash", "resize"}  # the withdrawal and the decrease, and no exit
    sizing = by_symbol(ctx, "sizing")
    assert sizing["BIG"]["action"] == "SELL"
    assert ctx.portfolio.cash > 0
    assert {s: r["action"] for s, r in sizing.items() if s != "BIG"} == {
        "KEPT": "SKIP:disqualified:turnover",
        "U1": "SKIP:disqualified:history",
    }
    assert table(ctx, "candidates") == []


# ── a withdrawal ─────────────────────────────────────────────────────────


def test_a_withdrawal_sells_the_worst_percentile_first_and_a_kept_holding_before_a_ranked_one(ready):
    names = SET | {
        "MID": Name(5, 0.003),  # BBB's score: percentile 0.5, as BBB's own place
        "TAIL-A": Name(6, 0.0005),
        "TAIL-B": Name(7, 0.0002),  # both behind every name: percentile 1, as DDD's
        "BARE": Name(8, closes=trending_closes(126)),
    }
    held = dict.fromkeys(("AAA", "BBB", "MID", "DDD", "TAIL-A", "BARE", "TAIL-B", "CCC"), 10)
    ctx = ready(names, held, universe_hold_rank=9)
    ranks = step_six(ctx)
    ctx.portfolio.cash = -1e9  # more than everything held

    raise_cash_if_needed(ctx, ranks)

    assert [i.symbol for i, _ in ctx.portfolio.intents] == [
        "BARE",
        "TAIL-B",
        "TAIL-A",
        "DDD",
        "CCC",
        "MID",
        "BBB",
        "AAA",
    ]


# ── the parameters ───────────────────────────────────────────────────────


def test_a_shorter_lookback_still_reads_the_candles_the_turnover_needs(ready):
    base = StrategyParams(universe_most_traded=0)
    assert bt.parse_overrides(["lookback_long=90"], base).history_days == 100  # as it was
    on = bt.parse_overrides(["lookback_long=90", "universe_most_traded=4"], base)
    assert on.history_days == 126
    assert bt.parse_overrides(["universe_most_traded=4"], base).history_days == base.history_days == 127

    ctx = ready(SET, universe_most_traded=0)
    ctx.params = dataclasses.replace(on, cut_off_pct=0.5, hold_cut_off_pct=0)
    run(ctx)
    assert ranked(ctx) == ["AAA", "BBB", "CCC", "DDD"] and set(ctx.portfolio.positions) == {"AAA", "BBB"}


def test_the_parameters_carry_the_settings_and_the_hold_rank_follows_the_count(make_settings):
    params = StrategyParams.from_settings(make_settings(shipped=True))
    assert (params.universe_most_traded, params.universe_hold_rank, params.universe_min_price) == (500, 0, 10)
    assert params.hold_rank == 750 and params == StrategyParams()  # the default (ADR-052)
    assert bt.parse_overrides(["universe_most_traded=301"], params).hold_rank == 451  # half a place is dropped
    given = StrategyParams.from_settings(
        make_settings(universe_most_traded=500, universe_hold_rank=500, universe_min_price=0)
    )
    assert (given.hold_rank, given.universe_min_price) == (500, 0)


def test_a_hold_rank_below_the_count_is_refused_wherever_it_comes_from(make_settings, monkeypatch):
    monkeypatch.setenv("KITE_API_KEY", "k")
    monkeypatch.setenv("KITE_API_SECRET", "s")
    monkeypatch.setenv("UNIVERSE_HOLD_RANK", "499")  # alone, beside the default count of 500 (ADR-052)
    with pytest.raises(SettingsError, match="UNIVERSE_HOLD_RANK: .*below UNIVERSE_MOST_TRADED"):
        Settings.from_env()
    monkeypatch.setenv("UNIVERSE_HOLD_RANK", "500")
    assert Settings.from_env().universe_hold_rank == 500
    monkeypatch.setenv("UNIVERSE_HOLD_RANK", "499")
    monkeypatch.setenv("UNIVERSE_MOST_TRADED", "0")  # what the environment says goes before the default
    assert (Settings.from_env().universe_most_traded, Settings.from_env().universe_hold_rank) == (0, 499)

    settings = make_settings(universe_most_traded=500, universe_hold_rank=600)
    with pytest.raises(ValueError, match="below UNIVERSE_MOST_TRADED"):
        bt.parse_overrides(["universe_most_traded=700"], StrategyParams.from_settings(settings))
    with pytest.raises(ValueError, match="below UNIVERSE_MOST_TRADED"):
        bt.parse_overrides(["universe_most_traded=500", "universe_hold_rank=1"], StrategyParams())
    off = StrategyParams(universe_most_traded=0)
    assert bt.parse_overrides(["universe_hold_rank=1"], off).universe_hold_rank == 1  # off: not read


@pytest.mark.parametrize(
    ("name", "bad"),
    [
        ("universe_most_traded", "-1"),
        ("universe_hold_rank", "-1"),
        ("universe_min_price", "-0.01"),
        ("universe_min_price", "nan"),
        ("universe_min_price", "inf"),
    ],
)
def test_a_value_no_rule_can_use_is_refused_by_the_settings_and_by_set(name, bad, monkeypatch):
    with pytest.raises(ValueError, match="universe_"):
        bt.parse_overrides([f"{name}={bad}"], StrategyParams())
    monkeypatch.setenv("KITE_API_KEY", "k")
    monkeypatch.setenv("KITE_API_SECRET", "s")
    monkeypatch.setenv(name.upper(), bad)
    with pytest.raises(SettingsError, match=name.upper()):
        Settings.from_env()


# ── the log ──────────────────────────────────────────────────────────────


def test_the_log_says_the_size_of_the_set_its_last_turnover_and_the_holdings_kept(ready, caplog):
    crore = [100.0] * 260
    names = {
        "AAA": Name(1, closes=crore, volume=5_000_000),
        "BBB": Name(2, closes=crore, volume=1_234_000),
        "PENNY": Name(3, closes=[5.0] * 260, volume=10_000_000),
        "KEPT": Name(4, closes=crore, volume=100_000),
        "FAR": Name(9, closes=crore, volume=1_000),
    }
    held = {"KEPT": 1, "PENNY": 1, "FAR": 1}
    ctx = ready(names, held, universe_most_traded=3)
    with caplog.at_level(logging.INFO, logger="stocks_on_the_move"):
        step_six(ctx)
    (line,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Most traded")]
    assert line == (
        "Most traded: 2 of the first 3 names by turnover, the last at Rs 12.34 crore a day; "
        "kept outside them: PENNY, KEPT"
    )
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="stocks_on_the_move"):
        step_six(ready(names, held, universe_most_traded=0))
    assert "Most traded" not in caplog.text


# ── no floor in shares (ADR-052) ─────────────────────────────────────────


@pytest.mark.parametrize("count", [500, 0], ids=["on", "off"])
def test_a_dear_share_that_trades_few_shares_is_bought_and_increased(ready, count):
    """2,800 shares a day at some Rs 7,500 are Rs 2 crore: thin by a count of shares, and not by what is traded."""
    dear = Name(1, closes=trending_closes(260, start=4_500.0, daily=0.002), volume=2_800)
    names = {"DEAR": dear, "SLOW": Name(9, 0.0005)}
    bought = ready(names, universe_most_traded=count, starting_cash=1_000_000)  # step 11 opens it
    run(bought)
    ((wanted, fill),) = bought.portfolio.intents
    assert (wanted.symbol, wanted.side, wanted.reason) == ("DEAR", "BUY", "new_position")
    assert fill is not None and bought.portfolio.positions == {"DEAR": wanted.quantity} and wanted.quantity > 0
    assert by_symbol(bought, "universe")["DEAR"]["avg_vol_20"] == "2800.000000"

    held = ready(names, {"DEAR": 1}, universe_most_traded=count, starting_cash=1_000_000)  # step 9 increases it
    run(held)
    assert by_symbol(held, "sizing")["DEAR"]["action"] == "BUY" and held.portfolio.positions["DEAR"] > 1


def test_the_setting_that_is_gone_is_not_read_and_set_does_not_know_it(monkeypatch):
    monkeypatch.setenv("KITE_API_KEY", "k")
    monkeypatch.setenv("KITE_API_SECRET", "s")
    without = Settings.from_env()
    monkeypatch.setenv("MIN_VOLUME", "123456789")
    assert Settings.from_env() == without and not hasattr(without, "min_volume")
    with pytest.raises(ValueError, match="min_volume"):
        bt.parse_overrides(["min_volume=0"], StrategyParams())


class RawKite:
    """Kite's client for candles alone, over what a FakeBroker holds."""

    def __init__(self, broker: FakeBroker) -> None:
        self._answer = broker.historical_data

    def historical_data(self, token, from_date, to_date, interval, continuous=False, oi=False):
        return self._answer(token, from_date, to_date, interval)


@pytest.mark.parametrize("bad", ["n/a", None, float("nan"), float("inf"), 10**450, True, "none at all"])
def test_a_volume_of_this_month_that_is_not_a_number_costs_the_average_and_no_snapshot(ready, monkeypatch, bad):
    """It used to fail the snapshot, in Kite's adapter or after it, and a failed snapshot sells the holding."""

    def with_a_bad_volume(count: int) -> RunContext:
        ctx = ready(SET, {"AAA": 3}, universe_most_traded=count)
        candle = ctx.broker.candles[1][-5]
        candle["volume"] = bad
        if bad == "none at all":
            del candle["volume"]
        adapter = KiteBroker(
            RawKite(ctx.broker), min_interval=0.0, historical_interval=0.0, quote_interval=0.0, max_retries=1
        )
        monkeypatch.setattr(ctx.broker, "historical_data", adapter.historical_data)
        run(ctx)
        assert ctx.snapshots["AAA"].error is None
        kept = ctx.candles.get(1, 126)  # and from the file it was written to
        assert kept["volume"].isna().sum() == 1 and set(kept["volume"].dropna()) == {BUSIEST}
        assert by_symbol(ctx, "universe")["AAA"]["avg_vol_20"] == ""
        assert by_symbol(ctx, "universe")["BBB"]["avg_vol_20"] != ""
        return ctx

    off = with_a_bad_volume(0)
    assert table(off, "exits")[0]["decision"] == "HOLD" and off.portfolio.positions["AAA"] >= 3
    assert ranked(off)[0] == "AAA"
    on = with_a_bad_volume(4)  # no turnover figure, and ADR-044's rule for that
    assert [(i.symbol, i.reason) for i, _ in on.portfolio.intents if i.side == "SELL"] == [
        ("AAA", "exit:unranked:turnover")
    ]


WHOLE_EXCHANGE = {"universe_most_traded": 0, "use_full_nifty_universe": True}
LIVE = {"allow_kite_execution": True, "reconcile": "off"}


@pytest.mark.parametrize(
    ("settings", "said"),
    [
        (WHOLE_EXCHANGE | LIVE, True),
        (WHOLE_EXCHANGE | LIVE | {"plan_only": True}, True),
        (WHOLE_EXCHANGE | LIVE | {"universe_most_traded": 4}, False),
        (WHOLE_EXCHANGE | LIVE | {"use_full_nifty_universe": False}, False),
        (WHOLE_EXCHANGE | LIVE | {"kill_switch": True}, False),
        (WHOLE_EXCHANGE, False),
        (WHOLE_EXCHANGE | {"plan_only": True}, False),  # which is what a replay runs with, too
    ],
    ids=["live", "a plan of one", "a count", "the NIFTY 500", "the kill switch", "paper", "a plan of a paper run"],
)
def test_a_live_run_over_the_whole_exchange_without_a_count_says_so_and_holds_nothing_back(
    ready, caplog, settings, said
):
    ctx = ready(SET, **settings)
    with caplog.at_level(logging.WARNING, logger="stocks_on_the_move"):
        run(ctx)
    lines = [r for r in caplog.records if "no entry filter looks at how much a name trades" in r.getMessage()]
    assert [r.levelno for r in lines] == ([logging.WARNING] if said else [])
    if not settings.get("kill_switch"):
        assert set(ctx.portfolio.positions) == {"AAA", "BBB"}
