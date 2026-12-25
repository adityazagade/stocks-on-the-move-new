"""Tests for the backtest harness (ADR-023): replay data, run dates, overrides, simulation, metrics, the command."""

from __future__ import annotations

import csv
import json
import logging
import os
import shutil
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from fakes import FakeBroker, make_candles, trending_closes
from stocks_on_the_move import backtest as bt
from stocks_on_the_move.broker import Instrument, Order
from stocks_on_the_move.params import StrategyParams

GOLDEN = Path(__file__).parent / "fixtures" / "golden"
PINNED = Path(__file__).parent / "fixtures" / "backtest"  # what a replay wrote before ADR-038 changed its fills
PINNED_TABLES = ("equity.csv", "weekly.csv", "trades.csv")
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


def build(replay, start: date, end: date, label: str = "test", overrides=()) -> bt.Backtest:
    settings, instruments, universe, candles, index_token = replay
    dates = bt.run_dates(candles.trading_days(index_token), start, end, settings.trading_weekday)
    params = bt.parse_overrides(overrides, StrategyParams.from_settings(settings))
    return bt.Backtest(settings, params, frozenset(universe), instruments, candles, dates, label)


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


def test_replay_broker_prices_at_the_run_dates_close_and_sends_nothing(replay):
    _, instruments, _, candles, index_token = replay
    broker = bt.ReplayBroker(instruments, candles)
    assert broker.ltp(["NSE:ALPHA"]) == {}  # no run date yet
    broker.as_of = date(2026, 9, 16)
    price = broker.ltp(["NSE:ALPHA", "NSE:NOPE"])
    assert set(price) == {"NSE:ALPHA"} and price["NSE:ALPHA"] == candles.close_on(1001, date(2026, 9, 16))
    assert broker.quote(["NSE:ALPHA"])["NSE:ALPHA"].best_bid == price["NSE:ALPHA"]
    assert broker.historical_data(1001, date(2026, 1, 1), date(2026, 2, 1)) == []
    assert [i.tradingsymbol for i in broker.instruments("NSE")][:2] == ["ALPHA", "BRAVO"]
    with pytest.raises(RuntimeError, match="sends no orders"):
        broker.place_order(Order("ALPHA", "BUY", 1, "MARKET"))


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
    assert summary["weeks"] == 8 and summary["trades"] == len(trades) and summary["note"] == bt.SUMMARY_NOTE
    assert set(bt.COMPARE_FIELDS) <= set(summary)
    params = json.loads((tmp_path / "out" / "params.json").read_text())
    assert params["params"]["lookback_short"] == 21 and "KITE_API_KEY" not in params["settings"]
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


def test_a_replay_over_the_fixtures_reproduces_the_pinned_output(replay, tmp_path, update_golden):
    """ADR-038, step 1: the three tables and the summary's numbers as the harness wrote them, byte for byte.

    The pin is good only where every holding has a candle on every run date, so that is checked first.
    ``--update-golden`` rewrites the pinned files; review the diff.
    """
    _, instruments, _, candles, _ = replay
    run = build(replay, date(2026, 7, 8), date(2026, 9, 23), "pinned")  # every Wednesday the fixture index allows
    summary = bt.simulate(run, tmp_path / "out")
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
    assert summary == json.loads((PINNED / "summary.json").read_text())


def test_an_override_changes_the_replay(replay, tmp_path):
    base = bt.simulate(build(replay, date(2026, 8, 5), date(2026, 9, 9)), tmp_path / "base")
    other = bt.simulate(
        build(replay, date(2026, 8, 5), date(2026, 9, 9), "long", ["lookback_short=21"]), tmp_path / "long"
    )
    assert json.loads((tmp_path / "long" / "params.json").read_text())["params"]["lookback_short"] == 21
    assert base["weeks"] == other["weeks"]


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


# ── the command ──────────────────────────────────────────────────────────


def test_compare_table_lines_up_the_summaries():
    a = {"label": "a", "from": "2021-01-06", "to": "2026-09-09", "weeks": 296, "cagr": 0.1234, "max_drawdown": -0.2}
    b = {"label": "book", "from": "2021-01-06", "to": "2026-09-09", "weeks": 296, "cagr": 0.2, "max_drawdown": -0.15}
    table = bt.compare_table([a, b]).splitlines()
    assert table[0].split() == ["a", "book"]
    cagr = next(line for line in table if line.startswith("cagr"))
    assert cagr.split() == ["cagr", "0.1234", "0.2000"]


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
