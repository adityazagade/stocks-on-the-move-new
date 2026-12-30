"""The harness over a store of NSE's daily files (ADR-039, step 5): what a run date reads, the replay, the command.

The stores of the first part are the ones ``test_nse_history`` builds from its fixture files: thirty-three days
of 2011 with every kind of action and of link, and twelve days of 2022 with renames and changes of series. The
replay has files of its own, served below: thirty-five weekdays of 2022 with a rising index and shares that trend.
The command is run over the same files, and over copies of them that lack a bundle here and there.
"""

from __future__ import annotations

import csv
import dataclasses
import json
import logging
import shutil
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from datetime import time as dtime
from fractions import Fraction
from pathlib import Path

import pandas as pd
import pytest

import test_nse_history as files
from fakes import FakeBroker
from stocks_on_the_move import backtest as bt
from stocks_on_the_move import nse_history as nh
from stocks_on_the_move.broker import Candle, Instrument
from stocks_on_the_move.candles import last_day, window
from stocks_on_the_move.context import RunContext, TradeIntent
from stocks_on_the_move.execution import live_value, trade
from stocks_on_the_move.params import StrategyParams
from stocks_on_the_move.universe import SERIES_CODES, base_symbol, series_of

H = files.H
ALL = 100_000  # a window in days that holds every candle of a fixture


@pytest.fixture
def history(tmp_path) -> tuple[Path, list[date], nh.Store]:
    files_dir = tmp_path / "history"
    days = files.serve_history(files_dir, files.FakeArchive(), [])
    return files_dir, days, files.built_history(files_dir, days[-1])


@pytest.fixture
def renames(tmp_path) -> tuple[list[date], nh.Store]:
    files_dir = tmp_path / "renames"
    days = files.serve_renames(files_dir, files.FakeArchive(), [])
    assert nh.build(files_dir, days[0], days[-1], funds_before_isin=files.FUNDS, changes=files.RENAMES).written
    return days, nh.Store(files_dir / "store")


def rows_of(frame: pd.DataFrame) -> list[tuple]:
    """A frame of candles as plain rows, each with its day in India."""
    if frame.empty:
        return []
    days = pd.to_datetime(frame["date"], utc=True).dt.tz_convert("Asia/Kolkata").dt.date
    columns = [frame[name].astype(float).tolist() for name in ("open", "high", "low", "close", "volume")]
    return list(zip(days, *columns, strict=True))


def plain(candles: list[nh.Candle]) -> list[tuple]:
    return [(c.day, c.open, c.high, c.low, c.close, c.volume) for c in candles]


def everything(candles: bt.StoreCandles, store: nh.Store, settings, day: date) -> tuple:
    """All a run of a date reads of a store through the harness."""
    listed = bt.listed_on(store, settings, day)
    candles.as_of = day
    of_each = {
        company: (
            rows_of(candles.get(company, 60)),
            candles.bar_on(company, day),
            candles.close_before(company, day),
            candles.mark_price(company, day),
            candles.turnover_before(company, day),
        )
        for company in store.companies(day)
    }
    index = (rows_of(candles.get(bt.INDEX_TOKEN, 60)), candles.bar_on(bt.INDEX_TOKEN, day))
    return listed, of_each, index


# ── the candles of a run date ────────────────────────────────────────────────


def test_a_run_date_reads_each_companys_candles_before_it_on_that_dates_share_basis(history, renames):
    """What the rules see on a date is the store's own answer for that date, less the date's row."""
    _, days, with_actions = history
    asked = 0
    for store, its_days in ((with_actions, days), (renames[1], renames[0])):
        candles = bt.StoreCandles(store)
        for day in its_days:
            candles.as_of = day
            for company in store.companies(day):
                frame = candles.get(company, ALL)
                expected = [c for c in store.candles(company, day) if c.day < day]
                assert rows_of(frame) == plain(expected), (day, company)
                assert list(frame.columns) == ["date", "open", "high", "low", "close", "volume"]
                assert last_day(frame) == (expected[-1].day if expected else None)
                asked += bool(expected)
    assert asked > 500
    # and that is not the candles as printed: ACME's split of five for one took effect on the ninth day
    acme = files.named(with_actions, "ACME", days[-1])
    candles = bt.StoreCandles(with_actions)
    candles.as_of = H(8)
    assert [row[1:] for row in rows_of(candles.get(acme, ALL))] == [(20.0, 20.0, 20.0, 20.0, 25000.0)] * 6
    candles.as_of = H(7)
    assert [row[1:] for row in rows_of(candles.get(acme, ALL))] == [(100.0, 100.0, 100.0, 100.0, 5000.0)] * 5


def test_a_frame_is_shaped_as_a_file_of_the_cache_is(renames, tmp_path):
    """The rules read the same columns either way, and the same days out of them."""
    days, store = renames
    infy = files.named(store, "INFY", days[-1])
    path = tmp_path / "cache.csv"
    path.write_text("date,open,high,low,close,volume\n2022-01-10 00:00:00+05:30,100.0,102.0,99.0,101.0,5000\n")
    cached = pd.read_csv(path, parse_dates=["date"])
    candles = bt.StoreCandles(store)
    candles.as_of = days[1]

    frame = candles.get(infy, 5)
    assert rows_of(frame) == rows_of(cached) == [(days[0], 100.0, 102.0, 99.0, 101.0, 5000.0)]
    assert list(frame.columns) == list(cached.columns) and frame["date"].dt.tz is not None
    assert frame["date"].iloc[0] == cached["date"].iloc[0]  # the same instant: that day's midnight in India
    assert [str(kind) for kind in frame.dtypes[1:]] == ["float64"] * 5


def test_the_window_is_the_one_the_weekly_run_reads(history, monkeypatch):
    _, days, store = history
    infy = files.named(store, "INFY", days[-1])
    candles = bt.StoreCandles(store)
    candles.as_of = H(30)
    assert bt.window is window  # the function the weekly run's own store slices by
    first, last = window(4, H(29))
    assert last == H(29) and first < H(0)  # its pad is longer than this fixture: every candle before the date
    assert len(candles.get(infy, 4)) == len(candles.get(infy, ALL)) == 22 == len(candles.get(bt.INDEX_TOKEN, 4))

    asked = []
    monkeypatch.setattr(bt, "window", lambda days, end: asked.append((days, end)) or (end - timedelta(days=days), end))
    frame = candles.get(infy, 7)  # so a narrow one: the seven days up to the day before the date
    assert asked == [(7, H(29))]
    assert [row[0] for row in rows_of(frame)] == [H(n) for n in (22, 23, 24, 25, 28, 29)]
    assert rows_of(frame) == plain([c for c in store.candles(infy, H(30)) if H(22) <= c.day <= H(29)])
    assert [row[0] for row in rows_of(candles.get(bt.INDEX_TOKEN, 2))] == [H(28), H(29)]
    assert [row[0] for row in rows_of(candles.get(infy, 0))] == [H(29)]  # both ends of the window are in it


def test_nothing_is_read_before_a_date_is_set(history):
    _, days, store = history
    candles = bt.StoreCandles(store)
    assert candles.as_of is None and candles.get(1, ALL).empty and candles.get(bt.INDEX_TOKEN, ALL).empty
    assert list(candles.get(1, ALL).columns) == ["date", "open", "high", "low", "close", "volume"]


def test_the_bar_is_the_days_own_candle_as_printed_and_the_previous_close_is_on_its_basis(history, renames):
    _, days, store = history
    acme, beta = files.named(store, "ACME", days[-1]), files.named(store, "BETA", days[-1])
    candles = bt.StoreCandles(store)

    # ACME's split of five for one takes effect at the open of the ninth day
    assert candles.bar_on(acme, H(8)) == (20.0, 21.0, 20.0, 21.0) and candles.close_on(acme, H(8)) == 21.0
    assert candles.close_before(acme, H(8)) == 20.0  # 100 as printed: the locked-day test reads it on the day's basis
    assert candles.close_before(acme, H(7)) == 100.0 and candles.close_before(acme, H(9)) == 21.0
    assert candles.mark_price(acme, H(7)) == 100.0 and candles.mark_price(acme, H(8)) == 21.0
    # a holiday: no bar, and the mark and the previous close are the last close
    assert candles.bar_on(acme, H(5)) is None and candles.close_on(acme, H(5)) is None
    assert candles.mark_price(acme, H(5)) == candles.close_before(acme, H(5)) == 100.0
    assert candles.close_before(acme, H(0)) is None  # its first day: nothing before it

    # BETA is away over its bonus's ex-date: until it trades its last close stands, on that close's basis
    assert candles.mark_price(beta, H(22)) == candles.close_before(beta, H(22)) == 200.0
    assert candles.bar_on(beta, H(22)) is None
    assert candles.close_before(beta, H(23)) == 100.0 and candles.bar_on(beta, H(23)) == (101.0, 102.0, 101.0, 102.0)

    # ZETA closes at 100 and then at 110 before a weekend: the previous close is the later of the two
    zeta = files.named(store, "ZETA", days[-1])
    assert [c.close for c in store.candles(zeta, H(19), last=2)] == [100.0, 110.0]
    assert candles.close_before(zeta, H(19)) == candles.mark_price(zeta, H(19)) == 110.0

    # four prices that differ, so that none can stand in another's place
    days, store = renames
    infy = files.named(store, "INFY", days[-1])
    assert bt.StoreCandles(store).bar_on(infy, days[0]) == (100.0, 102.0, 99.0, 101.0)


def test_the_turnover_is_read_from_the_candles_as_printed(history):
    """ADR-039: the rupees traded are what was printed, whatever a later split makes of the price."""
    _, days, store = history
    acme = files.named(store, "ACME", days[-1])
    candles = bt.StoreCandles(store)

    assert candles.turnover_before(acme, H(8)) == 100 * 5000  # six sessions at 100, 5,000 shares each
    assert candles.turnover_before(acme, H(9)) == pytest.approx((6 * 500_000 + 21 * 5000) / 7)
    assert candles.turnover_before(acme, H(9), sessions=2) == (500_000 + 105_000) / 2
    assert candles.turnover_before(acme, H(9), sessions=1) == 105_000  # the session before, not the day's own
    assert candles.turnover_before(acme, H(24)) != candles.turnover_before(acme, H(23))
    assert candles.turnover_before(acme, H(0)) is None

    # a rights issue scales the earlier prices and not the volumes: the rupees are the printed ones all the same
    ugro = files.named(store, "UGROCAP", days[-1])
    assert candles.turnover_before(ugro, H(11)) == pytest.approx((8 * 200 * 5000 + 192 * 5000) / 9)
    # on a day without a candle of its own the last sessions are still that many: a weekend after two at 192
    assert candles.turnover_before(ugro, H(12), sessions=2) == 192 * 5000
    assert candles.turnover_before(ugro, H(12), sessions=3) == pytest.approx((200 * 5000 + 2 * 192 * 5000) / 3)


def test_a_company_with_no_action_reads_as_the_cache_would_give_it(renames):
    """The engine reads a store through the same questions as the cache: here both answer alike."""
    days, store = renames
    infy = files.named(store, "INFY", days[-1])
    frame = pd.DataFrame(
        [
            {"date": f"{c.day} 00:00:00+05:30", "open": c.open, "high": c.high, "low": c.low, "close": c.close}
            | {"volume": int(c.volume)}
            for c in store.printed(infy, days[-1])
        ]
    )
    frame["date"] = pd.to_datetime(frame["date"])
    cache, candles = bt.ReplayCandles({infy: frame}), bt.StoreCandles(store)

    for day in days:
        cache.as_of = candles.as_of = day
        assert rows_of(candles.get(infy, 3)) == rows_of(cache.get(infy, 3))
        assert rows_of(candles.get(infy, ALL)) == rows_of(cache.get(infy, ALL))
        for ask in ("bar_on", "close_on", "close_before", "mark_price", "turnover_before"):
            assert getattr(candles, ask)(infy, day) == getattr(cache, ask)(infy, day), (ask, day)
    assert candles.turnover_before(infy, days[-1], 2) == cache.turnover_before(infy, days[-1], 2) == 101 * 5000


def test_a_company_a_link_took_into_another_is_read_as_that_other_from_the_links_date(history):
    """A holding follows its company: LATENEW traded two days as a company of its own."""
    _, days, store = history
    late, old = files.named(store, "LATENEW", H(10)), files.named(store, "LATEOLD", H(10))
    assert late != old and store.heir(late, H(14)) == late and store.heir(late, H(15)) == old
    candles = bt.StoreCandles(store)

    candles.as_of = H(14)  # still its own company: two candles, and the bonus of the third day already in them
    assert [row[0] for row in rows_of(candles.get(late, ALL))] == [H(9), H(10), H(11)]
    assert [row[0] for row in rows_of(candles.get(old, ALL))] == [H(n) for n in range(5)]

    candles.as_of = H(16)  # from the link's date the two are one, under either id
    joined = rows_of(candles.get(old, ALL))
    assert [row[0] for row in joined] == [H(n) for n in (0, 1, 2, 3, 4, 9, 10, 11, 14, 15)]
    assert joined == plain([c for c in store.candles(old, H(16)) if c.day < H(16)]) == rows_of(candles.get(late, ALL))
    for ask in (candles.bar_on, candles.close_before, candles.mark_price, candles.turnover_before):
        assert ask(late, H(16)) == ask(old, H(16)) is not None
    assert candles.mark_price(late, H(14)) == 150.0 and candles.mark_price(late, H(15)) == 150.0


def test_a_company_that_has_not_traded_by_the_date_is_not_held_as_a_store_that_ends_there_would_say(history):
    files_dir, days, store = history
    later = files.named(store, "FARINDS", days[-1])  # it first trades on the thirty-second day
    candles = bt.StoreCandles(store)
    candles.as_of = H(30)

    for ask in (
        lambda: candles.get(later, ALL),
        lambda: candles.bar_on(later, H(30)),
        lambda: candles.close_before(later, H(30)),
        lambda: candles.mark_price(later, H(30)),
        lambda: candles.turnover_before(later, H(30)),
    ):
        with pytest.raises(nh.NotHeld, match=f"company {later} has not traded by 2011-07-06"):
            ask()
    assert candles.mark_price(later, H(31)) == 25.0 and candles.bar_on(later, H(31)) is not None
    with pytest.raises(nh.NotHeld, match="holds no company 99"):
        candles.get(99, ALL)
    with pytest.raises(nh.NotHeld, match="is outside the store"):
        candles.mark_price(later, days[-1] + timedelta(days=1))

    cut = bt.StoreCandles(files.built_history(files_dir, H(30)))
    cut.as_of = H(30)
    with pytest.raises(nh.NotHeld):
        cut.get(later, ALL)


def test_an_earlier_date_asked_after_a_later_one_reads_its_own_basis(history):
    """Several replays share one source, and each starts again at its first date: nothing of the last one stays."""
    _, days, store = history
    acme = files.named(store, "ACME", days[-1])
    candles = bt.StoreCandles(store)

    candles.as_of = H(23)  # after the bonus: the first days at a tenth
    assert rows_of(candles.get(acme, ALL))[0][4] == pytest.approx(10.0)
    assert candles.close_before(acme, H(23)) == 10.5
    candles.as_of = H(8)
    again = bt.StoreCandles(store)
    again.as_of = H(8)
    assert rows_of(candles.get(acme, ALL)) == rows_of(again.get(acme, ALL))
    assert rows_of(candles.get(acme, ALL))[0][4] == 20.0 and candles.close_before(acme, H(8)) == 20.0
    assert candles.close_before(acme, H(23)) == 10.5  # and a day past the date set is answered as of itself


def test_the_regime_index_is_the_stores_own_under_a_token_no_company_has(history):
    _, days, store = history
    candles = bt.StoreCandles(store)
    index = store.index(days[-1])
    assert (
        bt.INDEX_TOKEN not in store.companies(days[-1]) and bt.INDEX_TOKEN != 0 and min(store.companies(days[-1])) > 0
    )

    candles.as_of = H(8)
    frame = candles.get(bt.INDEX_TOKEN, ALL)
    assert rows_of(frame) == [(day, row.open, row.high, row.low, row.close, 0.0) for day, row in index if day < H(8)]
    assert last_day(frame) == H(7) and len(frame) == 6
    assert candles.bar_on(bt.INDEX_TOKEN, H(8)) == (5200.9, 5238.45, 5167.1, 5232.2)
    assert candles.close_on(bt.INDEX_TOKEN, H(8)) == candles.mark_price(bt.INDEX_TOKEN, H(8)) == 5232.2
    assert candles.bar_on(bt.INDEX_TOKEN, H(5)) is None and candles.close_on(bt.INDEX_TOKEN, H(5)) is None
    assert candles.mark_price(bt.INDEX_TOKEN, H(5)) == candles.close_before(bt.INDEX_TOKEN, H(5)) == 5232.2
    assert candles.close_before(bt.INDEX_TOKEN, H(0)) is None and candles.close_before(bt.INDEX_TOKEN, H(1)) == 5232.2

    assert candles.trading_days(bt.INDEX_TOKEN) == store.sessions(days[-1]) and len(store.sessions(days[-1])) == 25
    with pytest.raises(ValueError, match="only the regime index"):
        candles.trading_days(1)


def test_what_a_run_date_reads_is_what_a_store_that_ends_on_it_gives(history, make_settings):
    """ADR-039's property, for the harness's reads: a later file changes nothing a date is told."""
    files_dir, days, _ = history
    settings = make_settings()
    whole_dir = files_dir / "whole"
    files.shutil.copytree(files_dir / "store", whole_dir)
    whole = nh.Store(whole_dir)
    expected = {day: everything(bt.StoreCandles(whole), whole, settings, day) for day in days}
    assert len({repr(answer) for answer in expected.values()}) > 25  # each session is told something of its own

    for cut in (H(8), H(15), H(16), H(22), H(23), H(30)):
        store = files.built_history(files_dir, cut)
        candles = bt.StoreCandles(store)
        for day in days:
            if day <= cut:
                assert everything(candles, store, settings, day) == expected[day], (cut, day)
        assert candles.trading_days(bt.INDEX_TOKEN) == [day for day in whole.sessions(days[-1]) if day <= cut]


# ── the instruments of a run date ────────────────────────────────────────────


def names(listed: bt.Listed) -> dict[str, int]:
    return {instrument.tradingsymbol: instrument.token for instrument in listed.instruments}


def test_the_instruments_of_a_date_are_the_companies_that_traded_in_the_five_sessions_before_it(history, make_settings):
    _, days, store = history
    settings = make_settings()
    far = files.named(store, "FARTEXT", days[-1])  # it last trades on the seventeenth day

    # the five sessions before the twenty-fourth day are the 17th to the 23rd: the two days between are a weekend
    listed = bt.listed_on(store, settings, H(23))
    assert names(listed)["FARTEXT"] == far and "FARTEXT" in listed.universe
    after = bt.listed_on(store, settings, H(24))  # and a session later it is outside them
    assert "FARTEXT" not in names(after) and "FARTEXT" not in after.universe

    index = Instrument(bt.INDEX_TOKEN, settings.index_symbol, settings.index_exchange, "INDICES", "EQ")
    assert listed.instruments[-1] == index and settings.index_symbol not in listed.universe
    shares = listed.instruments[:-1]
    assert [i.token for i in shares] == sorted(i.token for i in shares)  # in the order of their ids, whatever comes
    assert {(i.exchange, i.segment, i.instrument_type) for i in shares} == {("NSE", "NSE", "EQ")}
    assert listed.universe == {i.tradingsymbol for i in shares} and len(shares) == 14
    assert not {"GOLDBEES", "UGROCAP-RE"} & set(names(listed))  # a fund and a rights entitlement are no company

    # BETA is away from the 20th to the 23rd day and back on the 24th: ranked while a session of the five holds it
    beta = files.named(store, "BETA", days[-1])
    assert names(bt.listed_on(store, settings, H(22)))["BETA"] == beta  # its last session is the fifth before
    assert names(bt.listed_on(store, settings, H(24)))["BETA"] == beta  # it traded the day before
    # a company is not ranked on its first day, which the date's own row would have to say, and is on its second
    assert "FARINDS" not in names(bt.listed_on(store, settings, H(31)))
    assert "FARINDS" in bt.listed_on(store, settings, H(32)).universe
    # the first session has none before it: nothing to rank, and the index still has its instrument
    first = bt.listed_on(store, settings, H(0))
    assert first.instruments == (index,) and first.universe == frozenset()
    # a holiday is asked as any day: the five sessions before it
    assert names(bt.listed_on(store, settings, H(26))) == names(bt.listed_on(store, settings, H(25)))


def test_a_company_that_trades_on_the_date_is_ranked_by_its_sessions_before_it(history, make_settings):
    """Of the run date's own row a decision reads the name, the open and whether it trades: not that it ranks."""
    _, days, store = history
    settings = make_settings()
    beta = files.named(store, "BETA", days[-1])
    # BETA last traded on the nineteenth day and is back on the twenty-fourth, the fifth session after
    assert [c.day for c in store.printed(beta, H(23), last=2)] == [H(18), H(23)]
    assert store.sessions(H(23))[-6:] == [H(n) for n in (15, 16, 17, 18, 21, 22, 23)][-6:]
    assert "BETA" in bt.listed_on(store, settings, H(23)).universe  # the 19th day is the fourth session before

    # ALOKINDS is ALOKTEXT under a new name, back after six days: its last session is the fourth before too
    alok = files.named(store, "ALOKINDS", days[-1])
    assert [c.day for c in store.printed(alok, H(22), last=2)] == [H(18), H(22)]
    assert names(bt.listed_on(store, settings, H(22)))["ALOKINDS"] == alok
    assert names(bt.listed_on(store, settings, H(21)))["ALOKTEXT"] == alok  # the day before it is still the old name

    # LATENEW comes back on the twenty-fifth day... it trades on, so take a company gone for more than five sessions
    late = files.named(store, "LATEOLD", H(8))
    assert [c.day for c in store.printed(late, H(8))][-1] == H(4)
    assert "LATEOLD" in bt.listed_on(store, settings, H(8)).universe  # the 5th day is the third session before
    assert "LATEOLD" not in names(bt.listed_on(store, settings, H(14)))  # and by the 15th it is six behind


def test_an_instrument_is_named_by_the_symbol_and_series_of_the_date_or_of_its_last_session(renames, make_settings):
    """ADR-039, "The replay": what Kite's list would carry that morning. The ``BZ`` rule reads the series."""
    days, store = renames
    settings = make_settings()
    alok, carb = files.named(store, "ALOKINDS", days[-1]), files.named(store, "PCBL", days[-1])

    def name_of(company: int, day: date) -> str:
        (name,) = [name for name, token in names(bt.listed_on(store, settings, day)).items() if token == company]
        return name

    assert name_of(alok, days[1]) == "ALOKTEXT-BE"  # the run date's own row: it moved to BE that day
    assert name_of(alok, days[2]) == "ALOKTEXT-BE"  # away: the series of its last session
    assert name_of(alok, days[6]) == "ALOKINDS"  # renamed, and back in EQ
    assert name_of(carb, days[3]) == "PCBL" and name_of(carb, days[7]) == "PCBL-BE" and name_of(carb, days[9]) == "PCBL"
    assert series_of(name_of(alok, days[1])) == "BE" and base_symbol(name_of(alok, days[1])) == "ALOKTEXT"
    assert bt.listed_on(store, settings, days[2]).universe >= {"ALOKTEXT", "INFY"}  # a symbol, without its series
    assert nh.KEPT_SERIES <= SERIES_CODES  # each series the store keeps is one the rules can read off a name

    assert bt.listed_name("ACME", "EQ") == "ACME" and bt.listed_name("ACME", "BZ") == "ACME-BZ"
    assert bt.listed_name("BAJAJ-AUTO", "EQ") == "BAJAJ-AUTO" and base_symbol("BAJAJ-AUTO-BE") == "BAJAJ-AUTO"
    for unreadable in ("ACME-BE", "ACME-EQ", "acme"):
        with pytest.raises(ValueError, match="cannot name an instrument"):
            bt.listed_name(unreadable, "EQ")


def test_a_holding_has_its_instrument_whenever_it_last_traded_and_is_not_ranked_for_it(history, make_settings):
    _, days, store = history
    settings = make_settings()
    far = files.named(store, "FARTEXT", days[-1])
    late = files.named(store, "LATENEW", H(10))  # a link takes it into LATEOLD's company on the sixteenth day
    old = files.named(store, "LATEOLD", H(10))

    plain_list = bt.listed_on(store, settings, H(30))
    held = bt.listed_on(store, settings, H(30), held=[far, late, old])
    assert "FARTEXT" not in names(plain_list) and names(held)["FARTEXT"] == far
    assert held.universe == plain_list.universe and "FARTEXT" not in held.universe
    assert len(held.instruments) == len(plain_list.instruments) + 1  # the other two are one company, and listed
    assert names(held)["LATENEW"] == old and [i.token for i in held.instruments].count(old) == 1
    assert [i.token for i in held.instruments[:-1]] == sorted(i.token for i in held.instruments[:-1])

    with pytest.raises(nh.NotHeld, match="has not traded by 2011-07-06"):
        bt.listed_on(store, settings, H(30), held=[files.named(store, "FARINDS", days[-1])])
    with pytest.raises(nh.NotHeld, match="holds no company 99"):
        bt.listed_on(store, settings, H(30), held=[99])


def small_store(files_dir: Path, *sessions) -> tuple[list[date], nh.Store]:
    """A store of a few sessions of January 2022, each given as the shares that trade on it."""
    archive = files.FakeArchive()
    days = files.serve_sessions(archive, files_dir, date(2022, 1, 10), *sessions)
    files.run(files_dir, archive, [], days[0], days[-1])
    assert nh.build(files_dir, days[0], days[-1], funds_before_isin=files.FUNDS).written
    return days, nh.Store(files_dir / "store")


def test_a_company_back_on_the_date_itself_is_ranked_by_its_sessions_before_it(tmp_path, make_settings):
    """The fifth session before the date still counts, and the sixth does not: the date's own row never does."""
    settings = make_settings()
    infy, back, late = (
        files.share("INFY", "INE009A01021"),
        files.share("BACK", files.THIRD),
        files.share("LATE", "INE444D01013"),
    )
    days, store = small_store(
        tmp_path,
        [infy, back, late],
        *([[infy]] * 4),
        [infy, back],  # BACK is back: its last session is the fifth before this one
        None,  # a holiday
        [infy, back, late],  # LATE is back: its last session is the sixth before this one
        [infy, back, late],
    )
    assert len(store.companies(days[-1])) == 3  # each came back as the company it was
    back_id, late_id = files.named(store, "BACK", days[-1]), files.named(store, "LATE", days[-1])

    # the sixth day: the five sessions before it are the first to the fifth, and both last traded on the first.
    # BACK trades on the date too, which says nothing: the candle before that one is what ranks it
    assert store.printed(back_id, days[5], last=2)[0].day == days[0] == store.companies(days[5])[late_id].last
    assert {"BACK", "LATE"} <= bt.listed_on(store, settings, days[5]).universe
    # the holiday after it: the five sessions before are the second to the sixth, and LATE is in none
    on_holiday = bt.listed_on(store, settings, days[6])
    assert "BACK" in on_holiday.universe and "LATE" not in names(on_holiday)
    # the day LATE is back: the same five sessions, and that it trades on the date does not rank it
    at_return = bt.listed_on(store, settings, days[7])
    assert store.printed(late_id, days[7], last=1)[0].day == days[7]
    assert "BACK" in at_return.universe and "LATE" not in names(at_return)
    assert "LATE" in bt.listed_on(store, settings, days[8]).universe  # the day after, it has a session behind it


def test_two_instruments_of_a_date_under_one_symbol_stop_the_replay(tmp_path, make_settings):
    """The rules know a share by its symbol. A symbol that another issuer takes up names two companies."""
    settings = make_settings()
    infy, first, second = (
        files.share("INFY", "INE009A01021"),
        files.share("FOO", files.ACME),
        files.share("FOO", files.OTHER, "BE"),
    )
    days, store = small_store(tmp_path, [infy, first], [infy, first], [infy], [infy, second], *([[infy, second]] * 6))
    gone, taken = sorted(c for c, listing in store.companies(days[-1]).items() if listing.symbol == "FOO")
    assert store.companies(days[-1])[gone].last == days[1] and store.companies(days[-1])[taken].first == days[3]

    assert names(bt.listed_on(store, settings, days[3]))["FOO"] == gone  # the new one is not ranked on its first day
    with pytest.raises(ValueError, match=f"on {days[4]} the companies {gone} and {taken} of the store both go by FOO"):
        bt.listed_on(store, settings, days[4])  # both traded in the five sessions before: FOO and FOO-BE
    assert names(bt.listed_on(store, settings, days[-1])) == {
        "INFY": files.named(store, "INFY", days[-1]),
        "FOO-BE": taken,
        settings.index_symbol: bt.INDEX_TOKEN,
    }
    with pytest.raises(ValueError, match="both go by FOO"):  # a holding in the one that stopped: its name is taken
        bt.listed_on(store, settings, days[-1], held=[gone])


# ── the replay over a store ──────────────────────────────────────────────────

TRENDS_START = date(2022, 1, 3)  # a Monday
TRENDS_DAYS = [day for day in (TRENDS_START + timedelta(days=n) for n in range(47)) if day.weekday() < 5]
T = TRENDS_DAYS.__getitem__  # the fixture's sessions, counted from nought: thirty-five weekdays
# The rules' windows, cut to a week so that thirty-five sessions hold a regime, a ranking, buys and exits.
SHORT = {
    "lookback_short": 2,
    "lookback_mid": 3,
    "lookback_long": 5,
    "reg_lookback": 5,
    "gap_lookback": 5,
    "trend_ma_period": 5,
    "regime_ma_period": 5,
    "atr_period": 3,
    "turnover_lookback": 5,
}
FIRST_RUN = 6  # the first session with six candles of a share before it, which is the history a ranking asks for


@dataclass(frozen=True)
class Line:
    """A company of the fixture: where its price starts, how it moves, and what it is called from which session."""

    start: float
    spans: tuple[tuple[int, int, float], ...]  # first session, last session, each close's growth on the one before
    names: tuple[tuple[int, str, str, str], ...]  # from this session: symbol, series, ISIN
    # an ex-date and a count factor: at the open of the first session it trades on from then, its price is so many
    # times its last close. A fifth is one share made five, three fifths two new shares for three, ten is ten made one
    action: tuple[int, Fraction] | None = None
    # sessions on which its open is so many times what the count alone makes of its last close. A rights issue
    # takes that out of the price and the record says how much; a demerger does, and only the open says
    opens: tuple[tuple[int, float], ...] = ()


TRENDS: dict[str, Line] = {
    "INFY": Line(1500, ((0, 34, 0.0),), ((0, "INFY", "EQ", "INE009A01021"),)),  # flat: never above its average
    # held throughout, and on session 20 it offers one new share for four at Rs 100
    "STEADY": Line(100, ((0, 34, 0.010),), ((0, "STEADY", "EQ", "INE101A01011"),), opens=((20, 0.964),)),
    # renamed under the same ISIN while it is held, and sold under the new name when it falls: on the session
    # it is sold, a fifth of it goes to a company demerged from it
    "CARBON": Line(
        150,
        ((0, 24, 0.012), (25, 28, -0.04), (29, 34, 0.0)),
        ((0, "PHILIPCARB", "EQ", "INE602A01023"), (15, "PCBL", "EQ", "INE602A01023")),
        opens=((26, 0.8),),
    ),
    # moved to another series while it is held, where it later gives one new share for each one held and
    # demerges a fifth of itself on the same session
    "ALOK": Line(
        40,
        ((0, 34, 0.009),),
        ((0, "ALOKTEXT", "EQ", "INE270A01011"), (12, "ALOKTEXT", "BE", "INE270A01011")),
        action=(30, Fraction(1, 2)),
        opens=((30, 0.8),),
    ),
    "ZED": Line(60, ((0, 34, 0.020),), ((0, "ZED", "BZ", "INE303C01017"),)),  # the best of them, and not to be bought
    # stops, comes back as another issuer's symbol, and NSE's list names the pair only eight sessions after that
    "LATE": Line(
        300,
        ((0, 9, 0.011), (13, 34, 0.011)),
        ((0, "LATEOLD", "EQ", "INE121L01017"), (13, "LATENEW", "EQ", "INE454E01013")),
    ),
    "SPLITCO": Line(500, ((0, 34, 0.010),), ((0, "SPLITCO", "EQ", "INE505F01019"),), action=(17, Fraction(1, 5))),
    "FADER": Line(80, ((0, 11, 0.015), (12, 16, -0.05), (17, 34, 0.0)), ((0, "FADER", "EQ", "INE606G01015"),)),
    # away for seven sessions while it is held, and back; its bonus goes ex while it is away
    "AWAY": Line(
        200, ((0, 19, 0.013), (27, 34, 0.013)), ((0, "AWAY", "EQ", "INE707H01011"),), action=(24, Fraction(3, 5))
    ),
    # so dear that a holding is a few shares: ten of them are made one, and the holding makes no whole share
    "DEARCO": Line(15000, ((0, 34, 0.010),), ((0, "DEARCO", "EQ", "INE808J01013"),), action=(23, Fraction(10))),
    "GOLDBEES": Line(2000, ((0, 34, 0.001),), ((0, "GOLDBEES", "EQ", "INF732E01102"),)),  # a fund: never a company
}
TRENDS_CHANGES = [nh.SymbolChange("LATEOLD", "LATENEW", T(21))]
TRENDS_RECORDS = {  # the bundle that first carries each record
    14: [("SPLITCO", 17, "FV SPLT FRM RS 10 TO RS 2")],
    16: [("STEADY", 20, "RIGHTS 1:4 @PRM RS90")],
    20: [("DEARCO", 23, "CONSOLIDATION RE1 TO RS10")],
    21: [("AWAY", 24, "BONUS 2:3")],
    22: [("PCBL", 26, "DEMERGER")],
    26: [("ALOKTEXT", 30, "BONUS 1:1", "BE"), ("ALOKTEXT", 30, "DEMERGER", "BE")],
}
TRENDS_FACES = {16: {"STEADY": "10.00"}}  # the bundle that gives a face value: a rights record gives only a premium
Lines = dict[str, Line]
Edit = Callable[[int, tuple[str, ...]], tuple[str, ...]]  # a session and a row of its price file: the row to serve


def trend_rows(session: int, lines: Lines | None = None) -> list[tuple[str, ...]]:
    """The price file's rows of one session: each company that trades, under the name it has that day."""
    rows = []
    for line in (TRENDS if lines is None else lines).values():
        close, prev, due = line.start, line.start, line.action
        for n in range(session + 1):
            rate = next((rate for first, last, rate in line.spans if first <= n <= last), None)
            if rate is None:
                continue
            prev, open_ = close, close
            if due is not None and due[0] <= n:  # the first session it trades on, on or after its ex-date
                open_, due = round(close * due[1].numerator / due[1].denominator, 2), None
            open_ = round(open_ * dict(line.opens).get(n, 1.0), 2)
            close = round(open_ * (1 + rate), 2)
            if n == session:
                _, symbol, series, isin = [name for name in line.names if name[0] <= n][-1]
                high, low = max(open_, close), min(open_, close)
                rows.append((symbol, series, *map(str, (open_, high, low, close, prev)), "500000", "50500000", isin))
    return rows


def serve_trends(
    files_dir: Path,
    edit: Edit = lambda session, row: row,
    *,
    no_bundle: Collection[int] = (),
    early: date | None = None,
    lines: Lines | None = None,
    records: dict[int, list[tuple]] | None = None,
    faces: dict[int, dict[str, str]] | None = None,
    days: list[date] = TRENDS_DAYS,
) -> None:
    """Thirty-five weekdays of 2022: a rising index, shares that trend, and every way a holding changes its name.

    The archive has no bundle for the sessions of ``no_bundle``, nor for ``early``, a day long before the
    first with a price file of its own: each is a day that is neither a session nor a holiday. Other
    ``lines``, ``records`` and ``faces`` serve other companies over the same days and the same index, or
    over the other ``days`` given.
    """
    records, faces = TRENDS_RECORDS if records is None else records, TRENDS_FACES if faces is None else faces
    archive = files.FakeArchive()
    if early is not None:
        files.serve_day(archive, files_dir, early, files.old_price_file(*trend_rows(0, lines)), None)
    for n, day in enumerate(days):
        level = round(5000 * 1.003**n, 2)
        index = ("Nifty 50", *map(str, (level, level + 20, level - 20, round(level * 1.003, 2))))
        bc = files.record_file(
            *((symbol, T(ex), wording, *series) for symbol, ex, wording, *series in records.get(n, []))
        )
        mcap = files.mcap_file(faces[n]) if n in faces else None
        price = files.old_price_file(*(edit(n, row) for row in trend_rows(n, lines)))
        pr = None if n in no_bundle else files.bundle(index, bc=bc, mcap=mcap)
        files.serve_day(archive, files_dir, day, price, pr)
    files.run(files_dir, archive, [], early or days[0], days[-1])


def trends_store(
    files_dir: Path,
    end: date = TRENDS_DAYS[-1],
    *,
    start: date = TRENDS_DAYS[0],
    allow_gaps: bool = False,
    scheme_fall: float | None = nh.SCHEME_FALL,
    changes: list[nh.SymbolChange] = TRENDS_CHANGES,
) -> nh.Store:
    built = nh.build(files_dir, start, end, funds_before_isin=files.FUNDS, changes=changes, allow_gaps=allow_gaps)
    assert built.written
    return nh.Store(files_dir / "store", scheme_fall=scheme_fall)


def read_table(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def replayed(
    store: nh.Store, settings, dates: list[date], out: Path, stopped: bt.Stopped = bt.DEFAULT_STOPPED
) -> dict[str, list[dict[str, str]]]:
    """A replay of the dates over a store, with the short windows: its tables, and the portfolio it ends with."""
    params = dataclasses.replace(StrategyParams.from_settings(settings), **SHORT)
    bt.simulate(bt.over_store(store, settings, params, dates, "trends", cash=1_000_000.0, stopped=stopped), out)
    names = ("trades", "refusals", "equity_daily", "weekly", "events", "closures")
    tables = {name: read_table(out / f"{name}.csv") for name in names}
    with (out / "state" / "portfolio.csv").open(newline="") as f:
        tables["portfolio"] = [{"symbol": symbol, "qty": qty} for symbol, qty in csv.reader(f)]
    return tables


@pytest.fixture(scope="module")
def trends(tmp_path_factory) -> tuple[Path, nh.Store]:
    """The files of ``serve_trends`` and the store of all of them. No test changes either."""
    files_dir = tmp_path_factory.mktemp("trends")
    serve_trends(files_dir)
    return files_dir, trends_store(files_dir)


def sessions_of(rows: list[dict[str, str]], **where: str) -> list[int]:
    """The sessions of the rows that hold these values, counted as the fixture counts them."""
    return [TRENDS_DAYS.index(date.fromisoformat(r["date"])) for r in rows if all(r[k] == v for k, v in where.items())]


def test_a_holding_is_kept_by_its_company_and_named_as_each_run_date_names_it(renames, make_settings):
    """A holding follows its company through a rename, a change of series and a link."""
    days, store = renames
    settings = make_settings()
    carb, alok = files.named(store, "PHILIPCARB", days[0]), files.named(store, "ALOKTEXT", days[0])
    old, new = files.named(store, "LATEOLD", days[0]), files.named(store, "LATENEW", days[6])

    def named(day: date, held: dict[int, int]) -> dict[str, int]:
        return bt.named_holdings(store, bt.listed_on(store, settings, day, held), held, day)

    held = {carb: 10, alok: 20, old: 3}
    assert named(days[0], held) == {"PHILIPCARB": 10, "ALOKTEXT": 20, "LATEOLD": 3}
    assert named(days[1], held) == {"PHILIPCARB": 10, "ALOKTEXT-BE": 20, "LATEOLD": 3}  # moved to BE that morning
    assert named(days[3], held) == {"PCBL": 10, "ALOKTEXT-BE": 20, "LATEOLD": 3}  # renamed that morning
    assert named(days[6], held) == {"PCBL": 10, "ALOKINDS": 20, "LATEOLD": 3}
    assert named(days[7], held)["PCBL-BE"] == 10
    assert named(days[8], held)["PCBL-BE"] == 10  # it does not trade that day: the name of its last session
    assert named(days[9], held)["PCBL"] == 10

    # LATENEW trades as a company of its own until NSE's list names the pair. Then the two are one holding.
    both = {old: 3, new: 4}
    assert named(days[9], both) == {"LATEOLD": 3, "LATENEW": 4}
    assert named(days[10], both) == {"LATENEW": 7}
    listed = bt.listed_on(store, settings, days[10], both)
    assert bt.companies_held(listed, {"LATENEW": 7}) == {store.heir(new, days[10]): 7} == {old: 7}

    # what a run leaves is read back by the names of its own date, and by no other
    listed = bt.listed_on(store, settings, days[7], held)
    assert bt.companies_held(listed, named(days[7], held)) == held
    assert bt.companies_held(listed, {}) == {}
    for stranger in ("PHILIPCARB", "PCBL", settings.index_symbol):  # an old name, a name without its series, the index
        with pytest.raises(ValueError, match=f"the replay holds {stranger}, which no instrument of its run date names"):
            bt.companies_held(listed, {"PCBL-BE": 10, stranger: 1})


def test_a_replay_over_a_store_is_assembled_around_the_stores_own_index_and_sessions(trends, make_settings):
    _, store = trends
    settings = make_settings()
    params = StrategyParams.from_settings(settings)
    made = bt.over_store(store, settings, params, TRENDS_DAYS[FIRST_RUN:], "trends", cash=5.0, benchmarks=("X",))

    assert made.store is store and isinstance(made.candles, bt.StoreCandles) and made.candles.store is store
    assert list(made.instruments) == [bt.store_index(settings)] and made.universe == frozenset()
    assert bt.store_index(settings) == Instrument(bt.INDEX_TOKEN, "NIFTY 50", "NSE", "INDICES", "EQ")
    assert (made.cash, made.benchmarks, made.label, made.params) == (5.0, ("X",), "trends", params)
    assert bt.sessions(made) == TRENDS_DAYS[FIRST_RUN:]  # the store's sessions, from the first run date to the last
    assert bt.over_store(store, settings, params, [T(8)], "a").candles is not made.candles  # each has its own reader


def test_a_replay_over_a_store_buys_holds_through_every_change_of_name_and_sells(trends, make_settings, tmp_path):
    """Every session a run date. What the fixture is there to show happens, and the cut test below rests on it."""
    _, store = trends
    tables = replayed(store, make_settings(cut_off_pct=0.9), TRENDS_DAYS[FIRST_RUN:], tmp_path)
    trades, refusals = tables["trades"], tables["refusals"]
    bought = {t["symbol"] for t in trades if t["side"] == "BUY"}
    final = {row["symbol"]: int(row["qty"]) for row in tables["portfolio"]}

    def net(*symbols: str) -> int:
        """The shares bought less the shares sold under these names."""
        return sum(int(t["qty"]) * (1 if t["side"] == "BUY" else -1) for t in trades if t["symbol"] in symbols)

    # the first run date buys the eight that trend, by the names of that date
    first = [t["symbol"] for t in trades if t["date"] == T(FIRST_RUN).isoformat()]
    assert sorted(first) == ["ALOKTEXT", "AWAY", "DEARCO", "FADER", "LATEOLD", "PHILIPCARB", "SPLITCO", "STEADY"]
    # the best score of all is a share in BZ: ranked, and never bought. A flat share and a fund are not bought either
    assert not bought & {"ZED", "ZED-BZ", "INFY", "GOLDBEES"}
    assert all(row["ranked"] in ("9", "10") for row in tables["weekly"])
    # a rule's exit that fills
    assert sessions_of(trades, symbol="FADER", side="SELL", reason="exit:below_ma100") == [13]

    # bought as PHILIPCARB, renamed on session 15, resized and then sold as PCBL: nothing is left of either
    assert sessions_of(trades, symbol="PHILIPCARB") == [FIRST_RUN]
    assert sessions_of(trades, symbol="PCBL")[0] == 15 and "PCBL" not in bought
    assert sessions_of(trades, symbol="PCBL", reason="exit:below_ma100") == [26]
    assert net("PHILIPCARB", "PCBL") == 0 and not final.keys() & {"PHILIPCARB", "PCBL"}
    # bought in EQ, moved to BE on session 12, and held to the end under the name with its series. On session 30
    # each share held gets another: the holding is what was traded and as many again as were held that morning
    assert sessions_of(trades, symbol="ALOKTEXT") == [FIRST_RUN] and "ALOKTEXT-BE" not in bought
    bonus, demerged = [e for e in tables["events"] if e["symbol"] == "ALOKTEXT-BE"]
    assert (bonus["date"], bonus["kind"], bonus["factor"]) == (T(30).isoformat(), "count", "1/2")
    assert final["ALOKTEXT-BE"] == net("ALOKTEXT", "ALOKTEXT-BE") + int(bonus["shares_before"]) > 0

    # LATEOLD stops after session 9. For five sessions it is ranked on its last candles and nothing is asked of it;
    # then it is no longer among the ranked, its exit is formed on every run date, and none can fill
    stuck = [r for r in refusals if r["symbol"] == "LATEOLD"]
    assert sessions_of(stuck) == [15, 16, 17, 18, 19, 20]
    assert {(r["side"], r["refusal"], r["reason"]) for r in stuck} == {
        ("SELL", "no_price", "exit:unranked:not_in_universe")
    }
    # LATENEW is a company of its own from session 13, and is bought as one once it has its six candles
    assert sessions_of(trades, symbol="LATENEW", side="BUY") == [19]
    # on session 21 NSE's list makes the two one company: one holding of both counts, under the new name
    positions = {TRENDS_DAYS.index(date.fromisoformat(r["date"])): int(r["positions"]) for r in tables["equity_daily"]}
    assert (positions[20], positions[21]) == (8, 7)
    assert not [r for r in refusals if r["symbol"] in ("LATEOLD", "LATENEW") and sessions_of([r])[0] >= 21]
    assert final["LATENEW"] == net("LATEOLD", "LATENEW") > 0 and "LATEOLD" not in final
    assert sessions_of(trades, symbol="LATENEW", side="SELL") == [25]  # the resize sells a part of the sum

    # AWAY is held and does not trade from session 20 to 26. Its exit is formed once it is out of the ranked, and
    # on the day it is back it is an order like any other: here it fills at that open. No sale is forced. The day
    # after, it is ranked again
    assert sessions_of(refusals, symbol="AWAY", reason="exit:unranked:not_in_universe") == [25, 26]
    assert sessions_of(trades, symbol="AWAY", side="SELL", reason="exit:unranked:not_in_universe") == [27]
    assert sessions_of(trades, symbol="AWAY", side="BUY") == [FIRST_RUN, 28]

    # SPLITCO's share becomes five on session 17. The rules read one basis, so nothing is sold for the fall,
    # and the holding is five times as many shares from that open: what is held is what was traded and what
    # the split made of it
    assert 17 not in sessions_of(trades + refusals, symbol="SPLITCO")
    assert not [t for t in trades if t["symbol"] == "SPLITCO" and t["reason"].startswith("exit")]
    made = {
        (TRENDS_DAYS.index(date.fromisoformat(e["date"])), e["symbol"]): e
        for e in tables["events"]
        if e["kind"] == "count"
    }
    split = made[17, "SPLITCO"]
    assert int(split["shares_after"]) == 5 * int(split["shares_before"]) and split["factor"] == "1/5"
    assert final["SPLITCO"] == net("SPLITCO") + 4 * int(split["shares_before"]) > 0
    assert final["STEADY"] == net("STEADY") > 0
    # each on the session it takes effect, and AWAY's on the first one it trades on after its ex-date
    assert made.keys() == {(17, "SPLITCO"), (23, "DEARCO"), (27, "AWAY"), (30, "ALOKTEXT-BE")}
    # AWAY's exit of sessions 25 and 26 is for the count it had, and the sale of session 27 for the new one
    away = made[27, "AWAY"]
    assert {r["qty"] for r in refusals if r["symbol"] == "AWAY"} == {away["shares_before"]}
    assert [t["qty"] for t in trades if t["symbol"] == "AWAY" and t["side"] == "SELL"][-1] == away["shares_after"]
    # ten DEARCO are made one, and the six held make none: the holding goes, and none of it is a trade
    assert sessions_of(trades, symbol="DEARCO") == [FIRST_RUN] and made[23, "DEARCO"]["shares_after"] == "0"
    assert (positions[22], positions[23]) == (7, 6)
    assert final.keys() == {"ALOKTEXT-BE", "AWAY", "LATENEW", "SPLITCO", "STEADY"}

    # what a rights issue and a demerger take out of a price is paid in cash, on the shares held that morning
    paid = {(sessions_of([e])[0], e["symbol"]): e for e in tables["events"] if e["kind"] in ("rights", "scheme")}
    assert {key: e["kind"] for key, e in paid.items()} == {
        (20, "STEADY"): "rights",
        (26, "PCBL"): "scheme",
        (30, "ALOKTEXT-BE"): "scheme",
    }
    for e in paid.values():
        assert e["shares_before"] == e["shares_after"] and 0 < float(e["factor"]) < 1
        due = int(e["shares_after"]) * float(e["last_close"]) * (1 - float(e["factor"]))
        assert float(e["cash"]) == pytest.approx(due, abs=0.005) and due > 1_000
    # STEADY offers one share for four at Rs 100. Its open is lower by what the offer is worth, the rules read
    # one basis, and nothing is asked of it that session
    assert 20 not in sessions_of(trades + refusals, symbol="STEADY")
    assert float(paid[20, "STEADY"]["factor"]) == pytest.approx((4 * 122.01 + 100) / (5 * 122.01), abs=1e-9)
    # PCBL demerges a fifth on the session it is sold: the cash is for the shares held at the open, all of
    # them are sold that morning at the open as printed, and the cash stays the holder's
    (sold,) = [t for t in trades if t["symbol"] == "PCBL" and sessions_of([t]) == [26]]
    pcbl = paid[26, "PCBL"]
    assert (sold["side"], sold["qty"]) == ("SELL", pcbl["shares_after"])
    assert float(sold["price"]) == pytest.approx(float(pcbl["last_close"]) * float(pcbl["factor"]), abs=0.01)
    # ALOKTEXT's bonus and its demerger share a session: the count first, then the cash on each new share, on
    # the last close as the bonus left it
    assert demerged == paid[30, "ALOKTEXT-BE"] and demerged["shares_after"] == bonus["shares_after"]
    assert float(demerged["last_close"]) == float(bonus["last_close"]) / 2


def test_what_a_replay_over_a_store_writes_says_what_a_figure_rests_on_and_how_one_is_quoted(
    trends, make_settings, tmp_path
):
    _, store = trends
    replayed(store, make_settings(cut_off_pct=0.9), [T(FIRST_RUN), T(17), T(18)], tmp_path)
    note = json.loads((tmp_path / "summary.json").read_text())["note"]

    # SPLITCO is held through its split with five times the count, a holding is paid for a rights issue and a
    # demerger, one that stops trading is written down and then off, and the summary counts the holdings held
    # through an action NSE's records did not establish. The account between two runs is built (step 6) and the
    # store's validation is done (step 8): the lead no longer says otherwise, and a figure still goes with the note
    assert note.startswith("Rests on assumptions: NSE's daily files, each run date ranking the companies that traded")
    assert "Not validated yet" not in note and "Not a result yet" not in note and "Quote no figure" not in note
    assert "Quote a figure of this summary only with this note." in note
    assert "share count follows a split, a consolidation and a bonus" in note and "keeps its share count" not in note
    assert "paid in cash what a rights issue or a demerger took out of its price" in note
    assert "paid nothing" not in note and "still held at its last close for good" not in note
    assert "written down and then written off at a recovery that is an assumption, not a measurement" in note
    assert "are not counted yet" not in note
    assert "an action that NSE's records did not establish, and events.csv lists them" in note
    # the one rule of the replay that the weekly run lacks: said as the rule, since no summary counts it. The
    # note points at no ``unranked`` reason of trades.csv: one short of history is the weekly run's sale too
    assert "A company that traded in none of those five sessions is not bought and, if held, is asked to leave" in note
    assert "asked to leave, a rule the weekly run does not have." in note and "unranked" not in note
    assert "has not been looked at yet" not in note
    assert note.startswith(bt.STORE_NOTE + " Fills at the run date's open; ")  # the caveat whole, then the conventions
    assert "today's constituents" not in note and note.endswith("on every date.")  # the conventions, as ever
    assert bt.summary_note(bt.DEFAULT_CONVENTIONS).startswith(bt.SUMMARY_NOTE)  # a replay of the cache says its own
    assert json.loads((tmp_path / "params.json").read_text())["universe_size"] is None  # each date has its own


CUTS = range(FIRST_RUN, len(TRENDS_DAYS))
SOON = bt.Stopped(0.5, 3, 8)  # a share that stops is written down after three sessions, and off after eight
THROUGH = (16, 17, 20, 21)  # the sessions about the split and about the link, replayed on every session as well


def test_a_store_cut_at_any_session_replays_as_the_whole_store_does_up_to_it(trends, make_settings, tmp_path):
    """The plan's test of step 5: decisions, holdings, cash and equity owe nothing to a day after the last run date.

    Each store that ends on a session is replayed beside the store of all the files, over the same run dates:
    every third session counted back from its last, so that the store's last day is a run date and each session
    is one in some replay. Both write the same trades, refusals, daily marks, weekly rows and portfolio.
    """
    files_dir, whole = trends
    settings = make_settings(cut_off_pct=0.9)
    cut_dir = tmp_path / "files"
    shutil.copytree(files_dir, cut_dir, ignore=shutil.ignore_patterns("store"))
    seen: set[tuple[str, str, str]] = set()
    for n in CUTS:
        cut = trends_store(cut_dir, T(n))
        assert cut.last == T(n) and (cut.name == whole.name) == (n == CUTS[-1])
        for step in (3, 1) if n in THROUGH else (3,):
            dates = TRENDS_DAYS[n : FIRST_RUN - 1 : -step][::-1]
            assert dates[-1] == T(n) and dates[0] >= T(FIRST_RUN)
            ours = replayed(cut, settings, dates, tmp_path / f"cut-{n}-{step}")
            theirs = replayed(whole, settings, dates, tmp_path / f"whole-{n}-{step}")
            assert ours == theirs, (n, step)
            assert [row["date"] for row in ours["equity_daily"]][-1] == T(n).isoformat()  # marked up to its cut
            seen.update((t["symbol"], t["side"], t["reason"].split(":")[0]) for t in ours["trades"])
            seen.update((r["symbol"], r["refusal"], r["reason"].split(":")[0]) for r in ours["refusals"])
            seen.update((e["symbol"], e["kind"], str(sessions_of([e])[0])) for e in ours["events"])
            # AWAY's bonus goes ex on session 24 and takes effect on session 27, the first it trades on: a store
            # that ends in between holds the record and applies nothing, and neither does the whole store by then
            assert bool([e for e in ours["events"] if e["symbol"] == "AWAY"]) == (n >= 27), n
            assert ours["closures"] == []  # at the thresholds a replay has, no share of these stops for long enough
        # and where a share that stops is written down after three sessions and off after eight: a write-down,
        # a write-off and a return owe nothing to a later day either, nor do the marks between them
        dates = TRENDS_DAYS[n : FIRST_RUN - 1 : -3][::-1]
        ours = replayed(cut, settings, dates, tmp_path / f"cut-{n}-soon", SOON)
        assert ours == replayed(whole, settings, dates, tmp_path / f"whole-{n}-soon", SOON), n
        seen.update((row["symbol"], row["kind"], str(sessions_of([row])[0])) for row in ours["closures"])
    # what the replays compared hold: a buy and a sale under each name, an exit that fills, exits that cannot
    assert {
        ("PHILIPCARB", "BUY", "new_position"),
        ("PCBL", "SELL", "exit"),
        ("ALOKTEXT-BE", "SELL", "resize"),
        ("LATEOLD", "no_price", "exit"),
        ("LATENEW", "BUY", "new_position"),
        ("LATENEW", "SELL", "resize"),
        ("AWAY", "no_price", "exit"),
        ("AWAY", "SELL", "exit"),
        ("FADER", "SELL", "exit"),
        ("SPLITCO", "SELL", "resize"),
        # and each change of a count on its session, with the cash for what made no whole share
        ("SPLITCO", "count", "17"),
        ("DEARCO", "count", "23"),
        ("DEARCO", "fraction", "23"),
        ("AWAY", "count", "27"),
        ("AWAY", "fraction", "27"),
        ("ALOKTEXT-BE", "count", "30"),
        # and the cash of a rights issue and of two demergers: a scheme's factor is read from its session's open
        ("STEADY", "rights", "20"),
        ("PCBL", "scheme", "26"),
        ("ALOKTEXT-BE", "scheme", "30"),
        # and, at the short thresholds, what a close booked for a share that had stopped, and a return
        ("LATEOLD", "write_down", "12"),
        ("LATEOLD", "write_off", "17"),
        ("AWAY", "write_down", "22"),
        ("AWAY", "return", "27"),
    } <= seen
    # with the count it had, a share that split looked to have fallen four fifths, and the resize bought more of it
    assert ("SPLITCO", "BUY", "resize") not in seen


@pytest.mark.parametrize(
    "sessions",
    [
        [FIRST_RUN, 17],  # SPLITCO's ex-date, held, and a resize is due: it trades the new count
        list(range(FIRST_RUN, 26)),  # a resize, with a sale refused for want of a candle
        list(range(FIRST_RUN, 27)),  # PCBL demerges a fifth, by that open, and is sold
        list(range(FIRST_RUN, 28)),  # AWAY is back with its bonus and cash for a part of a share, and is sold
    ],
    ids=["an ex-date", "a resize", "a demerger", "a return"],
)
def test_the_run_dates_close_and_volume_change_no_decision_and_no_fill_over_a_store(
    trends, make_settings, tmp_path, sessions
):
    """ADR-038's test, over a store: of its own date a run reads the open, the name, and whether a company trades."""
    _, store = trends
    settings = make_settings(cut_off_pct=0.9)
    dates = [T(n) for n in sessions]
    last = sessions[-1]

    def another_close(session: int, row: tuple[str, ...]) -> tuple[str, ...]:
        """The last date's row with a close halfway back to its open, where it moved, and three times the volume."""
        if session != last:
            return row
        symbol, series, open_, high, low, close, prev, volume, value, isin = row
        between = str(round((float(open_) + float(close)) / 2, 2))
        return (symbol, series, open_, high, low, between, prev, str(3 * int(volume)), value, isin)

    serve_trends(tmp_path / "files", another_close)
    other = trends_store(tmp_path / "files")
    assert other.name != store.name
    ours, theirs = replayed(store, settings, dates, tmp_path / "a"), replayed(other, settings, dates, tmp_path / "b")

    assert [t for t in ours["trades"] if t["date"] == dates[-1].isoformat()]  # the date trades
    if last in (17, 26, 27):  # and a count changes at its open, or cash is paid, from the close before it
        assert [e for e in ours["events"] if e["date"] == dates[-1].isoformat()]
    for name in ("trades.csv", "refusals.csv", "events.csv"):
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes(), name
    assert ours["portfolio"] == theirs["portfolio"]
    assert ours["equity_daily"][:-1] == theirs["equity_daily"][:-1]
    marks = [float(tables["equity_daily"][-1]["market_value"]) for tables in (ours, theirs)]
    assert marks[0] != marks[1]  # the close is read for the mark, and for nothing else


# ── the account between two runs ─────────────────────────────────────────────

# of the fixture's actions, STEADY's rights issue takes effect on one of these and ALOKTEXT's two on the last
MONDAYS = [T(n) for n in (10, 15, 20, 25, 30)]


def kept(events: list[bt.Event]) -> float:
    """No value is made or lost: the shares at the last close are the new count at what the factors leave, and cash.

    The events are one company's of one session. The price that every factor of the session leaves is returned:
    the last close on the session's basis, which a scheme's factor makes the session's open.
    """
    price = events[0].last_close
    for event in events:
        if event.kind != "fraction":  # the cash for a part of a share repeats its count's factor
            assert event.last_close == pytest.approx(price, abs=1e-9)  # each is taken on what the last one left
            price *= float(Fraction(event.factor))
    before, after, cash = events[0].shares_before, events[-1].shares_after, sum(e.cash for e in events)
    assert before * events[0].last_close == pytest.approx(after * price + cash, abs=0.005 * len(events))
    return price


def as_events(rows: list[dict[str, str]]) -> list[bt.Event]:
    """Rows of ``events.csv`` as the events they were written from."""
    return [
        bt.Event(
            date.fromisoformat(r["date"]),
            r["symbol"],
            r["kind"],
            int(r["shares_before"]),
            int(r["shares_after"]),
            float(r["cash"]),
            float(r["last_close"]),
            r["factor"],
        )
        for r in rows
    ]


def test_a_holding_takes_its_new_count_at_the_open_of_the_session_its_companys_action_takes_effect(trends):
    """The count of "What a holder receives": divided by the factor and rounded down, the rest paid for in cash."""
    _, store = trends
    split, away, dear, alok = (files.named(store, s, T(FIRST_RUN)) for s in ("SPLITCO", "AWAY", "DEARCO", "ALOKTEXT"))

    def last_close(company: int, session: int) -> float:
        return store.printed(company, T(session), last=1)[-1].close

    # nothing before the session: no count, and no event
    held = {split: 7, away: 10}
    assert bt.opened(store, held, T(16)) == (held, [])
    # one share is made five, at the open of the session the split takes effect, from the close before it
    now, events = bt.opened(store, held, T(17))
    assert now == {split: 35, away: 10}
    assert events == [bt.Event(T(17), "SPLITCO", "count", 7, 35, 0.0, last_close(split, 16), "1/5")]
    assert bt.opened(store, now, T(18)) == (now, [])  # and once

    # AWAY's bonus goes ex on session 24. It last traded on session 19, and nothing changes until it trades again
    for n in (24, 25, 26):
        assert bt.opened(store, {away: 10}, T(n)) == ({away: 10}, [])
    close = last_close(away, 26)
    assert store.printed(away, T(26), last=1)[-1].day == T(19)
    # two new shares for three held: ten make sixteen, and the two fifths of an old share left over are paid for
    now, events = bt.opened(store, {away: 10}, T(27))
    assert now == {away: 16}
    assert events == [
        bt.Event(T(27), "AWAY", "count", 10, 16, 0.0, close, "3/5"),
        bt.Event(T(27), "AWAY", "fraction", 16, 16, round(0.4 * close, 2), close, "3/5"),
    ]
    # three make five with nothing left over: no cash, and no row for it
    assert bt.opened(store, {away: 3}, T(27)) == (
        {away: 5},
        [bt.Event(T(27), "AWAY", "count", 3, 5, 0.0, close, "3/5")],
    )

    # ten are made one: twenty-five make two with five left over
    close = last_close(dear, 22)
    now, events = bt.opened(store, {dear: 25, split: 4}, T(23))
    assert now == {dear: 2, split: 4}
    assert events == [
        bt.Event(T(23), "DEARCO", "count", 25, 2, 0.0, close, "10"),
        bt.Event(T(23), "DEARCO", "fraction", 2, 2, round(5 * close, 2), close, "10"),
    ]
    # six make none: the holding goes, paid for in full, and the others keep their order
    now, events = bt.opened(store, {split: 4, dear: 6, away: 1}, T(23))
    assert list(now.items()) == [(split, 4), (away, 1)]
    assert events == [
        bt.Event(T(23), "DEARCO", "count", 6, 0, 0.0, close, "10"),
        bt.Event(T(23), "DEARCO", "fraction", 0, 0, round(6 * close, 2), close, "10"),
    ]
    # an event names its company as its session does, with its series
    now, events = bt.opened(store, {alok: 3}, T(30))
    assert now == {alok: 6}
    assert events[0] == bt.Event(T(30), "ALOKTEXT-BE", "count", 3, 6, 0.0, last_close(alok, 29), "1/2")
    for day, holding in ((17, {split: 7}), (27, {away: 10}), (27, {away: 1}), (23, {dear: 25}), (23, {dear: 6})):
        kept(bt.opened(store, holding, T(day))[1])

    # a mark is of the session's own account: each company at its close of that day as printed, or at its last
    mark = bt.account_mark(store, {alok: 3, away: 10}, 500.0, T(26))
    assert mark.market_value == 3 * last_close(alok, 26) + 10 * last_close(away, 19)
    assert (mark.cash, mark.equity, mark.positions) == (500.0, 500.0 + mark.market_value, 2)
    assert (mark.top, mark.top_share) == ("AWAY", 10 * last_close(away, 19) / mark.equity)
    assert bt.account_mark(store, {alok: 100}, 0.0, T(26)).top == "ALOKTEXT-BE"  # named as the session names it
    assert bt.account_mark(store, {}, 500.0, T(26)) == bt.DayMark(T(26), 500.0, 0.0, 500.0, 0, 0.0)


class OneCompany:
    """A store as ``opened`` asks it: one company at Rs 100, and the actions that take effect on its second session.

    Each is a count factor, a rights factor and a scheme factor. More than one is the company's own action
    and those a link brought, which fall on one session.
    """

    days = (date(2022, 3, 1), date(2022, 3, 2))

    def __init__(self, *made: tuple[Fraction, float, float]) -> None:
        self.made = [nh.Applied(self.days[1], n, *factors) for n, factors in enumerate(made, start=1)]

    def heir(self, company: int, day: date) -> int:
        return company

    def sessions(self, day: date) -> list[date]:
        return list(self.days)

    def printed(self, company: int, day: date, *, last: int | None = None) -> list[nh.Candle]:
        return [nh.Candle(on, 100.0, 100.0, 100.0, 100.0, 5000.0, "TWICE", "EQ") for on in self.days]

    def applied(self, company: int, day: date) -> list[nh.Applied]:
        return list(self.made)


def at_second(shares: int, *made: tuple[Fraction, float, float]) -> tuple[dict[int, int], list[bt.Event]]:
    """What the open of the second session makes of a holding of the one company."""
    return bt.opened(OneCompany(*made), {1: shares}, OneCompany.days[1])  # ty: ignore[invalid-argument-type]


def test_the_factors_of_one_session_are_one_division_and_one_rounding():
    """Two new shares for three and then one for one: ten for three. One share makes three, and not twice one."""
    day = OneCompany.days[1]
    now, events = at_second(1, (Fraction(3, 5), 1.0, 1.0), (Fraction(1, 2), 1.0, 1.0))
    assert now == {1: 3}
    assert events == [
        bt.Event(day, "TWICE", "count", 1, 3, 0.0, 100.0, "3/10"),
        bt.Event(day, "TWICE", "fraction", 3, 3, 10.0, 100.0, "3/10"),  # a tenth of an old share was left over
    ]
    kept(events)


def test_the_cash_is_on_the_new_count_and_no_row_takes_cash_away():
    """ "Then cash on each share of the new count": none on a share that was not made, and never a debit."""
    day = OneCompany.days[1]
    merged = (Fraction(10), 1.0, 0.8)  # ten shares are made one, and a fifth of the company is demerged
    # twenty-five make two, five old shares are paid for, and the demerger's cash is on the two
    now, events = at_second(25, merged)
    assert now == {1: 2}
    assert events == [
        bt.Event(day, "TWICE", "count", 25, 2, 0.0, 100.0, "10"),
        bt.Event(day, "TWICE", "fraction", 2, 2, 500.0, 100.0, "10"),
        bt.Event(day, "TWICE", "scheme", 2, 2, 400.0, 1000.0, "0.8"),
    ]
    assert kept(events) == 800.0
    # six make none: they are paid for in full as the part of a share, and there is no share to pay more on
    now, events = at_second(6, merged)
    assert now == {} and [(e.kind, e.cash) for e in events] == [("count", 0.0), ("fraction", 600.0)]

    # a factor of one or more is nothing taken out of the price: nothing is paid, and nothing is taken
    for above in ((Fraction(1), 1.05, 1.0), (Fraction(1), 1.0, 1.1)):
        assert at_second(10, above) == ({1: 10}, [])
    now, events = at_second(10, (Fraction(1), 1.05, 0.8))
    assert [(e.kind, e.cash, e.last_close) for e in events] == [("scheme", 210.0, 105.0)]  # on what the first left

    # the rights factors of one session are one payment, and the scheme factors another, on what the rights left
    now, events = at_second(10, (Fraction(1), 0.9, 1.0), (Fraction(1), 0.8, 0.5))
    assert [(e.kind, e.shares_after, e.cash) for e in events] == [("rights", 10, 280.0), ("scheme", 10, 360.0)]
    assert events[1].last_close == pytest.approx(72.0) and kept(events) == pytest.approx(36.0)
    # rights and a scheme alone: no row for the count, and the holding as it was
    now, events = at_second(7, (Fraction(1), 0.96, 0.75))
    assert now == {1: 7}
    assert events == [
        bt.Event(day, "TWICE", "rights", 7, 7, 28.0, 100.0, "0.96"),
        bt.Event(day, "TWICE", "scheme", 7, 7, 168.0, 96.0, "0.75"),
    ]


def test_a_stores_summary_counts_what_the_walk_did_to_its_account():
    day = T(20)
    events = [
        bt.Event(day, "ONE", "count", 1, 2, 0.0, 10.0, "1/2"),
        bt.Event(day, "TWO", "count", 3, 4, 0.0, 10.0, "3/4"),
        bt.Event(day, "TWO", "fraction", 4, 4, 2.5, 10.0, "3/4"),
        bt.Event(day, "SIX", "count", 6, 0, 0.0, 10.0, "10"),
        bt.Event(day, "SIX", "fraction", 0, 0, 60.26, 10.0, "10"),
        bt.Event(day, "ONE", "rights", 2, 2, 0.75, 5.0, "0.925"),
        bt.Event(day, "TWO", "rights", 4, 4, 1.3, 7.5, "0.9566666667"),
        bt.Event(day, "TWO", "scheme", 4, 4, 5.74, 7.175, "0.8"),
        bt.Event(day, "SEVEN", "scheme", 7, 7, 21.01, 10.0, "0.7"),
        bt.Event(day, "EIGHT", "scheme", 8, 8, 16.0, 10.0, "0.8"),
        # and four holdings held through what no record established: none of them moves a count or cash
        bt.Event(day, "NINE", "unresolved:count_test", 9, 9, 0.0, 10.0, "0.5"),
        bt.Event(day, "TEN", "unresolved:rise", 10, 10, 0.0, 10.0, "3.5"),
        bt.Event(day, "ELEVEN", "late", 11, 11, 0.0, 10.0, "0.2"),
        bt.Event(day, "TWELVE", "unread", 12, 12, 0.0, 10.0, "0.495"),
    ]
    refusals = [{"refusal": name} for name in ("unsettled", "no_cash", "no_cash", "locked", "unsettled", "no_cash")]
    # three shares stop. One is back and its write-down ends, one is written off for a quarter of its last
    # close, and one is still written down when the replay ends. A fourth was written off for nothing
    stopped, last = bt.Stopped(0.25, 60, 250), T(1)
    closures = [
        bt.Closure(T(10), "BACK", "write_down", 10, last, 50.0, 60, 12.5, 0.0),
        bt.Closure(T(11), "GONE", "write_down", 8, last, 100.0, 60, 25.0, 0.0),
        bt.Closure(T(12), "LEFT", "write_down", 3, last, 20.0, 60, 5.0, 0.0),
        bt.Closure(T(15), "BACK", "return", 10, last, 50.0, 64, 70.0, 0.0),
        bt.Closure(T(20), "GONE", "write_off", 8, last, 100.0, 250, 25.0, 200.0),
        bt.Closure(T(20), "NIL", "write_off", 7, last, 0.03, 250, 0.0075, 0.05),
    ]
    booked = bt.closure_events(closures, stopped)
    assert [(e.symbol, e.kind, e.shares_before, e.shares_after, e.cash, e.last_close, e.factor) for e in booked] == [
        ("BACK", "write_down", 10, 10, 0.0, 50.0, "0.25"),
        ("GONE", "write_down", 8, 8, 0.0, 100.0, "0.25"),
        ("LEFT", "write_down", 3, 3, 0.0, 20.0, "0.25"),
        ("GONE", "write_off", 8, 0, 200.0, 100.0, "0.25"),  # a return is no event of the account: it moves nothing
        ("NIL", "write_off", 7, 0, 0.05, 0.03, "0.25"),
    ]
    assert bt.account_fields([*events, *booked], refusals, closures, [(3, 20.0)], [1200.004, 0.5]) == {
        "count_changes": 3,
        "received_fractions": 62.76,
        "received_rights": 2.05,
        "received_schemes": 42.75,
        "received_recoveries": 200.05,
        "refused_unsettled": 2,
        "write_downs": 3,
        "write_downs_ended": 1,
        "write_offs": 2,
        # at the last close, of what was written off alone: a write-down that ended in a return is in neither
        "written_off": 800.21,
        "written_down_at_end": 1,
        "written_down_at_end_value": 60.0,
        "held_through_unresolved": 2,
        "held_through_late": 1,
        "held_through_unread": 1,
        # two sales sold new shares of a split or a bonus: what they were worth at each sale's price
        "sold_before_credit": 2,
        "sold_before_credit_value": 1200.5,
    }
    nothing = bt.account_fields([], [])
    received = ("received_fractions", "received_rights", "received_schemes", "received_recoveries")
    values = (*received, "written_off", "written_down_at_end_value", "sold_before_credit_value")
    counts = ("count_changes", "refused_unsettled", "write_downs", "write_downs_ended", "write_offs")
    counts += ("written_down_at_end", *HELD_THROUGH, "sold_before_credit")
    assert nothing == {**dict.fromkeys(values, 0.0), **dict.fromkeys(counts, 0)}
    assert all(isinstance(nothing[name], float) for name in values)  # a summary's field keeps its kind


def test_a_change_between_two_weekly_runs_is_in_the_marks_of_its_session_and_in_the_next_runs_cash(
    trends, make_settings, tmp_path
):
    """The plan's test: a capital change between two weekly runs, after which the daily equity and the cash agree."""
    _, store = trends
    tables = replayed(store, make_settings(cut_off_pct=0.9), MONDAYS, tmp_path)
    events, trades = tables["events"], tables["trades"]
    daily = dict(zip(range(10, 31), tables["equity_daily"], strict=True))
    assert [(sessions_of([e])[0], e["symbol"], e["kind"]) for e in events] == [
        (17, "SPLITCO", "count"),
        (20, "STEADY", "rights"),
        (23, "DEARCO", "count"),
        (23, "DEARCO", "fraction"),
        (26, "PCBL", "scheme"),
        (27, "AWAY", "count"),
        (27, "AWAY", "fraction"),
        (30, "ALOKTEXT-BE", "count"),
        (30, "ALOKTEXT-BE", "scheme"),
    ]
    # each row can be checked from itself
    assert all(Fraction(e["factor"]) != 1 and float(e["last_close"]) > 0 for e in events)
    for symbol in ("SPLITCO", "STEADY", "DEARCO", "PCBL", "AWAY", "ALOKTEXT-BE"):
        rows = as_events([e for e in events if e["symbol"] == symbol])
        left = kept(rows)
        if rows[0].kind == "count":
            count = rows[0]
            assert count.shares_after == count.shares_before / Fraction(count.factor) // 1 and count.cash == 0.0
        # what every factor leaves of the last close is the session's open, where a demerger gave one of them
        company = files.named(store, symbol.removesuffix("-BE"), T(34))
        if rows[-1].kind == "scheme":
            assert left == pytest.approx(store.printed(company, rows[0].date, last=1)[-1].open, abs=1e-6)

    # the cash of each session: what the session before it held, what was credited at its open, what its run traded
    credited = {n: sum(float(e["cash"]) for e in events if sessions_of([e]) == [n]) for n in daily}
    assert {n for n, cash in credited.items() if cash} == {20, 23, 26, 27, 30}
    assert credited[23] > 90_000 > 200 > credited[27] > 0 and min(credited[20], credited[26], credited[30]) > 3_000
    for n in range(11, 31):
        traded = sum(float(t["cash_delta"]) for t in trades if sessions_of([t]) == [n])
        assert (traded != 0) <= (T(n) in MONDAYS)
        expected = float(daily[n - 1]["cash"]) + credited[n] + traded
        assert float(daily[n]["cash"]) == pytest.approx(expected, abs=0.011), n  # a ledger holds paise
    # the run after the credit made no trade: its cash is the ledgers' sum, and it is the cash of the marks before it
    assert not sessions_of(trades).count(25) and daily[25]["cash"][:-4] == daily[24]["cash"][:-4]
    # DEARCO leaves the marks on its session, and its value is in the cash
    assert (daily[22]["positions"], daily[23]["positions"]) == ("7", "6")
    # a split between two runs is no fall in the marks: every share held rose that day
    assert float(daily[16]["market_value"]) < float(daily[17]["market_value"]) < 1.02 * float(daily[16]["market_value"])
    assert all(float(daily[n]["equity"]) > float(daily[n - 1]["equity"]) for n in (17, 23, 27))
    # nor is a demerger: the holdings are worth less by what PCBL gave away, and the cash is there in its place
    assert float(daily[26]["market_value"]) < float(daily[25]["market_value"]) - 0.9 * credited[26]
    assert float(daily[26]["equity"]) == pytest.approx(float(daily[25]["equity"]), rel=0.01)

    # the cash is in the replay's cash ledger, each row named for its event, and nothing of it in the trades ledger
    ledger = read_table(tmp_path / "state" / "cash_ledger.csv")
    assert [(r["date"], r["note"]) for r in ledger] == [
        (T(20).isoformat(), "rights:STEADY"),
        (T(23).isoformat(), "fraction:DEARCO"),
        (T(26).isoformat(), "scheme:PCBL"),
        (T(27).isoformat(), "fraction:AWAY"),
        (T(30).isoformat(), "scheme:ALOKTEXT-BE"),
    ]
    assert [float(r["amount"]) for r in ledger] == [credited[n] for n in (20, 23, 26, 27, 30)]
    booked = read_table(tmp_path / "state" / "trades_ledger.csv")
    assert len(booked) == len(trades) and not [t for t in trades if sessions_of([t])[0] in (17, 23, 26, 27)]
    # session 30 is a run date and the session of ALOKTEXT's bonus and demerger. The run has the new count, and
    # the holding is worth a fifth less than it was sized for: it buys more, and what it buys is paid nothing
    bonus, demerged = (e for e in events if e["symbol"] == "ALOKTEXT-BE")
    more = [t for t in trades if t["symbol"] == "ALOKTEXT-BE" and sessions_of([t]) == [30]]
    final = {row["symbol"]: int(row["qty"]) for row in tables["portfolio"]}
    assert [t["side"] for t in more] == ["BUY"] and float(more[0]["price"]) < 0.45 * float(bonus["last_close"])
    assert final["ALOKTEXT-BE"] == int(bonus["shares_after"]) + int(more[0]["qty"])
    assert demerged["shares_after"] == bonus["shares_after"]

    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["count_changes"] == 4 and summary["refused_unsettled"] == 0
    assert summary["received_fractions"] == round(credited[23] + credited[27], 2)
    assert summary["received_rights"] == credited[20]
    assert summary["received_schemes"] == round(credited[26] + credited[30], 2)
    assert summary["end_equity"] == pytest.approx(float(daily[30]["equity"]), abs=0.01)


def test_a_sale_and_a_purchase_on_an_actions_session(trends, make_settings, tmp_path):
    """The holder of the last close keeps the due, and a share bought on the session is credited nothing."""
    _, store = trends
    settings = make_settings(cut_off_pct=0.9)

    # a part sale and a whole sale: on Wednesdays session 17 is SPLITCO's and session 27 AWAY's, both run dates
    wednesdays = replayed(store, settings, WEDNESDAYS, tmp_path / "wed")
    events, trades = wednesdays["events"], wednesdays["trades"]
    split = next(e for e in events if e["symbol"] == "SPLITCO")
    (part,) = [t for t in trades if t["symbol"] == "SPLITCO" and sessions_of([t]) == [17]]
    assert part["side"] == "SELL" and 0 < int(part["qty"]) < int(split["shares_after"])
    assert float(part["price"]) == pytest.approx(float(split["last_close"]) / 5, abs=0.01)  # at the open, as rebased
    bonus, cash = (e for e in events if e["symbol"] == "AWAY")
    (whole,) = [t for t in trades if t["symbol"] == "AWAY" and sessions_of([t]) == [27]]
    assert (whole["side"], whole["qty"]) == ("SELL", bonus["shares_after"]) and bonus["shares_after"] != "0"
    # the whole of the new count is sold that morning, and the cash for the part of a share stays the holder's
    ledger = read_table(tmp_path / "wed" / "state" / "cash_ledger.csv")
    assert (T(27).isoformat(), f"{float(cash['cash']):.2f}", "fraction:AWAY") in [tuple(r.values()) for r in ledger]
    assert float(cash["cash"]) > 0

    # a purchase: the first run date is the split's own session. It buys at that open, and nothing is made of it
    bought = replayed(store, settings, [T(17), T(18)], tmp_path / "bought")
    (buy,) = [t for t in bought["trades"] if t["symbol"] == "SPLITCO"]
    assert (buy["side"], sessions_of([buy])) == ("BUY", [17]) and bought["events"] == []
    assert {row["symbol"]: row["qty"] for row in bought["portfolio"]}["SPLITCO"] == buy["qty"]

    # the same for the cash that is due. On Mondays session 20 is a run date and the session of STEADY's rights
    # issue: a part is sold that morning, and the cash is for every share that was held at the last close
    mondays = replayed(store, settings, MONDAYS, tmp_path / "mon")
    (rights,) = [e for e in mondays["events"] if e["symbol"] == "STEADY"]
    steady = [t for t in mondays["trades"] if t["symbol"] == "STEADY" and sessions_of([t])[0] <= 20]
    held = sum(int(t["qty"]) * (1 if t["side"] == "BUY" else -1) for t in steady[:-1])
    assert sessions_of(steady)[-1] == 20 and steady[-1]["side"] == "SELL" and 0 < int(steady[-1]["qty"]) < held
    assert (rights["kind"], int(rights["shares_before"]), int(rights["shares_after"])) == ("rights", held, held)
    assert float(rights["cash"]) == pytest.approx(held * float(rights["last_close"]) * (1 - float(rights["factor"])))
    # (a whole sale on a demerger's session is PCBL's of session 26, in the replay of every session above)
    # a purchase on that session buys at the open the offer has left, and is paid nothing
    bought = replayed(store, settings, [T(20), T(21)], tmp_path / "bought-ex-rights")
    (buy,) = [t for t in bought["trades"] if t["symbol"] == "STEADY"]
    assert (buy["side"], sessions_of([buy])) == ("BUY", [20]) and bought["events"] == []
    assert float(buy["price"]) < float(rights["last_close"])


def test_the_cash_credited_at_an_open_is_unsettled_for_that_sessions_run_and_for_no_other(
    trends, make_settings, tmp_path, monkeypatch
):
    """What the executor is told: the cash of that morning's events, and nothing on any other run date."""
    _, store = trends
    told: dict[date, float] = {}

    class Told(bt.ReplayExecutor):
        def __init__(self, ctx, broker, conventions, unsettled=0.0):
            told[broker.as_of] = unsettled
            super().__init__(ctx, broker, conventions, unsettled)

    monkeypatch.setattr(bt, "ReplayExecutor", Told)
    settings = make_settings(cut_off_pct=0.9)
    every = replayed(store, settings, TRENDS_DAYS[FIRST_RUN:], tmp_path / "every")
    cash = {sessions_of([e])[0]: float(e["cash"]) for e in every["events"] if float(e["cash"])}
    assert cash.keys() == {20, 23, 26, 27, 30}  # a rights issue, the part of a share twice, and two demergers
    assert told == {day: cash.get(n, 0.0) for n, day in enumerate(TRENDS_DAYS) if n >= FIRST_RUN}
    # the run of the session reads the credit in its cash, and so in the equity it sizes by
    daily = dict(zip(range(FIRST_RUN, 35), every["equity_daily"], strict=True))
    traded = sum(float(t["cash_delta"]) for t in every["trades"] if sessions_of([t]) == [23])
    assert float(daily[23]["cash"]) == pytest.approx(float(daily[22]["cash"]) + cash[23] + traded, abs=0.011)

    told.clear()  # credited between two runs, it can be spent by the next: a Monday is told of its own open's alone
    mondays = replayed(store, settings, MONDAYS, tmp_path / "mondays")
    cash = {sessions_of([e])[0]: float(e["cash"]) for e in mondays["events"] if float(e["cash"])}
    assert cash.keys() == {20, 23, 26, 27, 30}
    assert told == {T(10): 0.0, T(15): 0.0, T(20): cash[20], T(25): 0.0, T(30): cash[30]}


# what LATENEW does before NSE's list makes it one company with LATEOLD: a record, a count factor, and its open
# over what the count makes of its last close
LINKED: dict[str, tuple[str, Fraction | None, float]] = {
    "a bonus": ("BONUS 1:1", Fraction(1, 2), 1.0),
    "a rights issue": ("RIGHTS 1:4 @PRM RS90", None, 0.86),
    "a demerger": ("DEMERGER", None, 0.8),
    "a small fall": ("DEMERGER", None, 0.95),
}
STOPPED = (
    f"on {T(21)} a link has made LATEOLD one company with another, which has had an action on {T(17)}, "
    f"after the holding last traded on {T(9)}: the replay cannot say how many shares the holding became, "
    "or what cash it was due"
)


def linked(files_dir: Path, monkeypatch, action: str, session: int, **read) -> nh.Store:
    """The fixture's store with one more action: LATENEW's, on a session, read as ``read`` says."""
    wording, count, open_ = LINKED[action]
    made = None if count is None else (session, count)
    monkeypatch.setitem(TRENDS, "LATE", dataclasses.replace(TRENDS["LATE"], action=made, opens=((session, open_),)))
    monkeypatch.setitem(TRENDS_RECORDS, 14, [*TRENDS_RECORDS[14], ("LATENEW", session, wording)])
    monkeypatch.setitem(TRENDS_FACES, 14, {"LATENEW": "10.00"})
    serve_trends(files_dir)
    store = trends_store(files_dir, **read)
    (factor,) = [f for f in store.factors if f.symbol == "LATENEW"]
    assert (factor.session, factor.status) == (T(session), "ok")
    has = (factor.count is not None, factor.rights is not None, factor.scheme is not None)
    assert has == (action == "a bonus", action == "a rights issue", wording == "DEMERGER")
    return store


@pytest.mark.parametrize("action", ["a bonus", "a rights issue", "a demerger"])
def test_a_link_to_a_company_that_has_had_an_action_since_the_holding_last_traded_stops_the_replay(
    make_settings, tmp_path, monkeypatch, action
):
    """LATEOLD is held and stops; LATENEW has an action of its own; then NSE's list makes the two one company.

    The store now reads the old symbol's candles on the new one's basis. After a bonus the shares held of the
    old symbol are worth twice their count; after a rights issue or a demerger they are worth less by cash
    that no session paid them. Nothing says which, so the replay stops for each.
    """
    store = linked(tmp_path / "files", monkeypatch, action, 17)
    settings = make_settings(cut_off_pct=0.9)
    with pytest.raises(ValueError) as stopped:
        replayed(store, settings, TRENDS_DAYS[FIRST_RUN:24], tmp_path / "out")
    assert str(stopped.value) == STOPPED
    # a replay that holds only the new symbol, bought after its action, goes on through the link
    after = replayed(store, settings, TRENDS_DAYS[19:24], tmp_path / "new")
    assert not [e for e in after["events"] if "LATE" in e["symbol"]]
    assert "LATENEW" in {row["symbol"] for row in after["portfolio"]}


def test_a_scheme_that_is_not_paid_for_stops_no_replay_at_a_link(make_settings, tmp_path, monkeypatch):
    """A fall of 5% beside a scheme record is left in the price: nothing was due, and nothing is uncertain."""
    settings, dates = make_settings(cut_off_pct=0.9), TRENDS_DAYS[FIRST_RUN:24]
    store = linked(tmp_path / "files", monkeypatch, "a small fall", 17)
    through = replayed(store, settings, dates, tmp_path / "out")
    assert not [e for e in through["events"] if "LATE" in e["symbol"]]
    assert "LATENEW" in {row["symbol"] for row in through["portfolio"]}
    # read with a fall of 3% it is paid for, and the holding that missed it stops the replay
    paid_for = trends_store(tmp_path / "files", scheme_fall=3.0)
    with pytest.raises(ValueError) as stopped:
        replayed(paid_for, settings, dates, tmp_path / "three")
    assert str(stopped.value) == STOPPED
    # and with none paid for, it goes through as at the default
    assert replayed(trends_store(tmp_path / "files", scheme_fall=None), settings, dates, tmp_path / "off") == through


@pytest.mark.parametrize("action", ["a bonus", "a demerger"])
def test_an_action_on_the_links_own_session_is_of_the_one_company(make_settings, tmp_path, monkeypatch, action):
    """The sum of both holdings takes it: the new count, or the cash on every share."""
    store = linked(tmp_path / "files", monkeypatch, action, 21)
    tables = replayed(store, make_settings(cut_off_pct=0.9), TRENDS_DAYS[FIRST_RUN:24], tmp_path / "out")
    (made,) = [e for e in tables["events"] if e["symbol"] == "LATENEW"]
    held = {t["symbol"]: int(t["qty"]) for t in tables["trades"] if t["side"] == "BUY" and "LATE" in t["symbol"]}
    assert held.keys() == {"LATEOLD", "LATENEW"} and made["date"] == T(21).isoformat()
    both = sum(held.values())
    if action == "a bonus":
        assert (made["kind"], made["factor"]) == ("count", "1/2")
        assert (int(made["shares_before"]), int(made["shares_after"])) == (both, 2 * both)
    else:
        assert (made["kind"], int(made["shares_before"]), int(made["shares_after"])) == ("scheme", both, both)
        due = both * float(made["last_close"]) * (1 - float(made["factor"]))
        assert float(made["cash"]) == pytest.approx(due, abs=0.005) and float(made["factor"]) < 0.81


# ── what a holder is paid, and the session of one price ─────────────────────


def flat(symbol: str, isin: str, start: float, **more) -> Line:
    """A company whose price does not move, but as its action and its opens say."""
    return Line(start, ((0, 34, 0.0),), ((0, symbol, "EQ", isin),), **more)


PAID: Lines = {
    "INFY": TRENDS["INFY"],
    # one new share for 3.78 held, at Rs 162, on a close of Rs 200
    "RIGHTCO": flat("RIGHTCO", "INE021P01013", 200, opens=((10, 0.96),)),
    # NSE's own figures ("What the files hold"): a bonus of 1:2 and a demerger on one session, from a close of
    # Rs 350.35 to an open of Rs 185.00
    "AHLEAST": Line(
        350.35,
        ((0, 11, 0.0), (12, 34, 0.01)),
        ((0, "AHLEAST", "EQ", "INE022P01011"),),
        action=(12, Fraction(2, 3)),
        opens=((12, 185 / 233.57),),
    ),
    # and SHAKTIPUMP's: a close of Rs 4,724.30, a bonus of 5:1, and Rs 826.75 all the session it takes effect
    "SHAKTIPUMP": flat("SHAKTIPUMP", "INE023P01019", 4724.30, action=(14, Fraction(1, 6)), opens=((14, 1.05),)),
    # a demerger on a session of one price: the open that gives its factor is all the session has
    "ONEPRICE": flat("ONEPRICE", "INE024P01017", 97.35, opens=((16, 0.83),)),
    # a scheme record, and an open 5% down
    "SMALLFALL": flat("SMALLFALL", "INE025P01014", 100, opens=((18, 0.95),)),
    # a bonus of 1:1, the rights issue above and a demerger of a fifth, all on one session
    "ALLTHREE": Line(
        400,
        ((0, 19, 0.0), (20, 34, 0.01)),
        ((0, "ALLTHREE", "EQ", "INE026P01012"),),
        action=(20, Fraction(1, 2)),
        opens=((20, 0.96025 * 0.8),),
    ),
}
PAID_RECORDS = {
    7: [("RIGHTCO", 10, files.UGRO)],
    9: [("AHLEAST", 12, "BONUS 1:2"), ("AHLEAST", 12, "DEMERGER")],
    11: [("SHAKTIPUMP", 14, "BONUS 5:1")],
    13: [("ONEPRICE", 16, "DEMERGER")],
    15: [("SMALLFALL", 18, "SCHEME OF ARRANGEMENT")],
    17: [("ALLTHREE", 20, "BONUS 1:1"), ("ALLTHREE", 20, files.UGRO), ("ALLTHREE", 20, "DEMERGER")],
}
PAID_FACES = {7: {"RIGHTCO": "10.00"}, 17: {"ALLTHREE": "10.00"}}
RIGHTS = "0.960251046"  # (189 x 200 + 50 x 162) / (239 x 200), as the store keeps it
Read = Callable[..., nh.Store]


@pytest.fixture(scope="module")
def paid(tmp_path_factory) -> Read:
    """The store of the companies above, read with the fall a scheme must show to be paid for. No test changes it."""
    files_dir = tmp_path_factory.mktemp("paid")
    serve_trends(files_dir, lines=PAID, records=PAID_RECORDS, faces=PAID_FACES)
    trends_store(files_dir)
    return lambda scheme_fall=nh.SCHEME_FALL: nh.Store(files_dir / "store", scheme_fall=scheme_fall)


def due(store: nh.Store, symbol: str, session: int, shares: int) -> tuple[int, list[bt.Event]]:
    """What the open of a session makes of a holding of one company: the shares it leaves, and the events."""
    company = files.named(store, symbol, T(session))
    now, events = bt.opened(store, {company: shares}, T(session))
    return now.get(company, 0), events


def test_a_holding_is_paid_what_a_rights_issue_and_a_demerger_took_out_of_its_price(paid):
    """ "Then cash on each share of the new count": the last close on the new basis, less what the factors leave."""
    store = paid()
    assert [(f.symbol, f.status) for f in store.factors] == [
        ("RIGHTCO", "ok"),
        ("AHLEAST", "ok"),
        ("SHAKTIPUMP", "ok"),
        ("ONEPRICE", "ok"),
        ("SMALLFALL", "ok"),
        ("ALLTHREE", "ok"),
    ]
    # a rights issue alone, on the session it takes effect and on no other: the count stays
    assert due(store, "RIGHTCO", 9, 100) == due(store, "RIGHTCO", 11, 100) == (100, [])
    assert due(store, "RIGHTCO", 10, 100) == (
        100,
        [bt.Event(T(10), "RIGHTCO", "rights", 100, 100, 794.98, 200.0, RIGHTS)],
    )
    assert round(100 * (200 - (189 * 200 + 50 * 162) / 239), 2) == 794.98  # the close less the price ex-rights

    # a demerger alone: the last close less the open, on each share
    _, events = due(store, "ONEPRICE", 16, 10)
    assert events == [bt.Event(T(16), "ONEPRICE", "scheme", 10, 10, 165.5, 97.35, "0.8299948639")]
    assert round(10 * (97.35 - 80.8), 2) == 165.5 and kept(events) == pytest.approx(80.8, abs=1e-6)

    # a bonus and a demerger on one session. For AHLEAST that is three shares for every two held, and Rs 48.57
    # on each: Rs 233.57 less the open of Rs 185.00
    after_bonus = 350.35 * float(Fraction(2, 3))
    assert due(store, "AHLEAST", 12, 2) == (
        3,
        [
            bt.Event(T(12), "AHLEAST", "count", 2, 3, 0.0, 350.35, "2/3"),
            bt.Event(T(12), "AHLEAST", "scheme", 3, 3, 145.7, after_bonus, "0.7920650778"),
        ],
    )
    assert round(after_bonus, 2) == 233.57 and round(145.7 / 3, 2) == 48.57 == round(233.57 - 185.0, 2)
    # seven make ten and a third of an old share is left over: that is paid at the close it was held at, and
    # the demerger's cash is on the ten. What is held at the open, and the cash, is what was held at the close
    shares, events = due(store, "AHLEAST", 12, 7)
    assert [(e.kind, e.shares_before, e.shares_after, e.cash) for e in events] == [
        ("count", 7, 10, 0.0),
        ("fraction", 10, 10, 116.78),
        ("scheme", 10, 10, 485.67),
    ]
    assert shares == 10 and kept(events) == pytest.approx(185.0, abs=1e-6)
    assert sum(e.cash for e in events) + 10 * 185.0 == pytest.approx(7 * 350.35, abs=0.01)

    # all three on one session, each taken on what the one before it left: the count, the rights, the scheme
    shares, events = due(store, "ALLTHREE", 20, 7)
    assert shares == 14 and events[:2] == [
        bt.Event(T(20), "ALLTHREE", "count", 7, 14, 0.0, 400.0, "1/2"),
        bt.Event(T(20), "ALLTHREE", "rights", 14, 14, 111.3, 200.0, RIGHTS),
    ]
    scheme = events[2]
    assert (scheme.kind, scheme.shares_before, scheme.shares_after, scheme.cash) == ("scheme", 14, 14, 537.74)
    assert scheme.last_close == pytest.approx(200 * float(RIGHTS)) and float(scheme.factor) == pytest.approx(
        0.8, abs=1e-5
    )
    assert len(events) == 3 and kept(events) == pytest.approx(153.64, abs=1e-6)  # its open
    assert sum(e.cash for e in events) + 14 * 153.64 == pytest.approx(7 * 400.0, abs=0.01)

    # a bonus alone pays nothing
    assert [e.kind for e in due(store, "SHAKTIPUMP", 14, 10)[1]] == ["count"]


def test_a_scheme_is_paid_for_only_where_its_open_fell_by_more_than_the_replay_asks(paid):
    """The plan's test: a fall of 5% beside a scheme record, at ``--scheme-fall`` 3, at the default and at ``off``."""
    default, three, off = paid(), paid(3.0), paid(None)
    paid_at_three = (10, [bt.Event(T(18), "SMALLFALL", "scheme", 10, 10, 50.0, 100.0, "0.95")])
    assert due(three, "SMALLFALL", 18, 10) == paid_at_three
    assert due(default, "SMALLFALL", 18, 10) == due(off, "SMALLFALL", 18, 10) == (10, [])  # left in the price

    # a fall of 17% is paid for at 3 and at 10, and not at off
    assert due(three, "ONEPRICE", 16, 10) == due(default, "ONEPRICE", 16, 10) != (10, [])
    assert due(off, "ONEPRICE", 16, 10) == (10, [])
    # off pays for no scheme, and leaves the count and the rights issue as they are
    assert [e.kind for e in due(off, "AHLEAST", 12, 2)[1]] == ["count"] and due(off, "AHLEAST", 12, 2)[0] == 3
    assert due(off, "RIGHTCO", 10, 100) == due(default, "RIGHTCO", 10, 100) != (100, [])
    assert [e.kind for e in due(off, "ALLTHREE", 20, 7)[1]] == ["count", "rights"]


def order(symbol: str, side: str, qty: int) -> TradeIntent:
    return TradeIntent(symbol, side, qty, "direct", float("nan"))  # ty: ignore[invalid-argument-type]


def at_open(
    make_context,
    store: nh.Store,
    session: int,
    shares: dict[str, int],
    conventions=bt.DEFAULT_CONVENTIONS,
    stopped: bt.Stopped = bt.DEFAULT_STOPPED,
) -> tuple[RunContext, bt.ReplayBroker]:
    """A run's context on a session over a store, as ``simulate`` builds it: the holdings as its open leaves them."""
    day = T(session)
    candles = bt.StoreCandles(store)
    candles.as_of = day
    ctx = make_context(now=lambda: datetime.combine(day, dtime(10), tzinfo=bt.IST), plan_only=True)
    held, _ = bt.opened(store, {files.named(store, symbol, day): qty for symbol, qty in shares.items()}, day)
    listed = bt.listed_on(store, ctx.settings, day, held)
    broker = bt.ReplayBroker(listed.instruments, candles, conventions.fill, bt.written_down(store, held, day, stopped))
    broker.as_of = day
    ctx.broker, ctx.candles = broker, candles
    ctx.executor = bt.ReplayExecutor(ctx, broker, conventions)
    ctx.portfolio.positions, ctx.portfolio.cash = bt.named_holdings(store, listed, held, day), 10_000_000.0
    return ctx, broker


def outcome(ctx: RunContext, wanted: TradeIntent) -> str:
    """Whether an order fills, or what it is refused as."""
    return "filled" if trade(ctx, wanted) is not None else ctx.portfolio.refusals[wanted]


FILL_LOCKED = dataclasses.replace(bt.DEFAULT_CONVENTIONS, locked="fill")


def test_on_a_one_price_session_after_a_bonus_a_purchase_is_refused_and_a_sale_fills(paid, make_context):
    """SHAKTIPUMP's prices: against the close as the bonus left it the one price is a rise of 5%."""
    ctx, broker = at_open(make_context, paid(), 14, {"SHAKTIPUMP": 10})
    assert ctx.portfolio.positions == {"SHAKTIPUMP": 60}
    assert broker.price("SHAKTIPUMP") == 826.75 and not broker.from_open("SHAKTIPUMP")  # a count is no open's
    assert round(broker.prev_close("SHAKTIPUMP") or 0, 2) == 787.38  # what the locked-day test reads, not 4,724.30
    assert outcome(ctx, order("SHAKTIPUMP", "BUY", 6)) == "locked"
    assert outcome(ctx, order("SHAKTIPUMP", "SELL", 60)) == "filled" and "SHAKTIPUMP" not in ctx.portfolio.positions
    # the rule switched off fills the purchase as well
    ctx, _ = at_open(make_context, paid(), 14, {"SHAKTIPUMP": 10}, FILL_LOCKED)
    assert outcome(ctx, order("SHAKTIPUMP", "BUY", 6)) == "filled"


def test_a_one_price_session_whose_factor_comes_from_its_own_open_fills_no_order(paid, make_context):
    """ "Prices as of the replay date": the open is the rebased close by construction, and shows no direction."""
    store = paid()
    ctx, broker = at_open(make_context, store, 16, {"ONEPRICE": 10})
    # the close before it, on this session's basis, is the one price to within what ten digits of a ratio
    # leave: which side of it the price falls is no fact about the market
    before = broker.prev_close("ONEPRICE")
    assert broker.price("ONEPRICE") == 80.8 and before != 80.8 and before == pytest.approx(80.8, abs=1e-6)
    assert broker.from_open("ONEPRICE")
    assert outcome(ctx, order("ONEPRICE", "BUY", 5)) == outcome(ctx, order("ONEPRICE", "SELL", 5)) == "locked"
    assert ctx.portfolio.positions == {"ONEPRICE": 10}
    ctx, _ = at_open(make_context, store, 16, {})  # and a purchase by an account that holds none
    assert outcome(ctx, order("ONEPRICE", "BUY", 5)) == "locked"
    # the rule switched off fills both
    ctx, _ = at_open(make_context, store, 16, {"ONEPRICE": 10}, FILL_LOCKED)
    assert outcome(ctx, order("ONEPRICE", "BUY", 5)) == outcome(ctx, order("ONEPRICE", "SELL", 5)) == "filled"
    # the session after has one price as well, the close before it, and no factor: both sides fill, as ever
    ctx, broker = at_open(make_context, store, 17, {"ONEPRICE": 10})
    assert not broker.from_open("ONEPRICE") and broker.prev_close("ONEPRICE") == broker.price("ONEPRICE") == 80.8
    assert outcome(ctx, order("ONEPRICE", "BUY", 5)) == outcome(ctx, order("ONEPRICE", "SELL", 5)) == "filled"

    # a scheme that is not paid for is no factor, and its session takes the test as any other does: the price
    # is below the close as printed, so a sale is refused and a purchase fills
    ctx, broker = at_open(make_context, paid(None), 16, {"ONEPRICE": 10})
    assert not broker.from_open("ONEPRICE") and broker.prev_close("ONEPRICE") == 97.35
    assert outcome(ctx, order("ONEPRICE", "SELL", 5)) == "locked"
    assert outcome(ctx, order("ONEPRICE", "BUY", 5)) == "filled"
    for read, paid_for in ((paid(), False), (paid(3.0), True)):  # a fall of 5%: paid for at 3, and not at 10
        ctx, broker = at_open(make_context, read, 18, {"SMALLFALL": 10})
        assert broker.from_open("SMALLFALL") == paid_for
        sides = [outcome(ctx, order("SMALLFALL", side, 5)) for side in ("BUY", "SELL")]
        assert sides == (["locked", "locked"] if paid_for else ["filled", "locked"])
    # a rights factor rests on its record, and no open made it: its session takes the test as any other does.
    # RIGHTCO's one price is five paise under its last close ex-rights, so a sale is refused and a purchase fills
    ctx, broker = at_open(make_context, store, 10, {"RIGHTCO": 10})
    assert not broker.from_open("RIGHTCO") and round(broker.prev_close("RIGHTCO") or 0, 2) == 192.05
    assert [outcome(ctx, order("RIGHTCO", side, 5)) for side in ("BUY", "SELL")] == ["filled", "locked"]
    # a name the date does not know, and the index, have no factor
    assert not broker.from_open("NOSUCH") and not broker.from_open(ctx.settings.index_symbol)


TIGHT: Lines = {
    "INFY": TRENDS["INFY"],
    # two that trend and are held at a third of the account each; one demerges a fifth on session 20
    "DEMCO": Line(200, ((0, 34, 0.010),), ((0, "DEMCO", "EQ", "INE031T01011"),), opens=((20, 0.8),)),
    "OTHER": Line(120, ((0, 34, 0.011),), ((0, "OTHER", "EQ", "INE032T01019"),)),
    # and one that first trades on session 14: on session 20 it has the six candles a ranking asks for
    "NEWCO": Line(50, ((14, 34, 0.012),), ((0, "NEWCO", "EQ", "INE033T01017"),)),
}
TIGHT_RECORDS = {16: [("DEMCO", 20, "DEMERGER")]}


def test_the_cash_of_a_demerger_is_in_its_sessions_equity_and_can_be_spent_the_session_after(make_settings, tmp_path):
    """The plan's test, from the files to ``refusals.csv``: sized with the cash, refused as ``unsettled``, filled."""
    serve_trends(tmp_path / "files", lines=TIGHT, records=TIGHT_RECORDS, faces={})
    store = trends_store(tmp_path / "files")
    settings = make_settings(cut_off_pct=0.9, max_weight=0.34, risk_factor=0.004)  # a third of the account each
    sessions = range(FIRST_RUN, 24)
    tables = replayed(store, settings, [T(n) for n in sessions], tmp_path / "paid")
    daily = dict(zip(sessions, tables["equity_daily"], strict=True))
    cash, equity = ({n: float(row[name]) for n, row in daily.items()} for name in ("cash", "equity"))

    (scheme,) = tables["events"]
    assert (sessions_of([scheme]), scheme["symbol"], scheme["kind"]) == ([20], "DEMCO", "scheme")
    credit = float(scheme["cash"])
    assert credit > 0.05 * equity[19]
    # it is in that day's mark: the cash rises by it, and the account does not fall by what was demerged
    assert cash[20] == pytest.approx(cash[19] + credit, abs=0.011) and equity[20] > equity[19]

    # NEWCO is ranked for the first time on session 20 and wanted at a third of the account, the credit in it.
    # The cash covers that only with the credit, and the order is refused whole
    (refused,) = tables["refusals"]
    assert (sessions_of([refused]), refused["side"], refused["symbol"]) == ([20], "BUY", "NEWCO")
    assert (refused["refusal"], refused["reason"]) == ("unsettled", "new_position")
    need = int(refused["qty"]) * float(refused["price"])
    assert cash[19] < need < cash[19] + credit
    assert need == pytest.approx(0.34 * equity[20], rel=0.02)  # sized on the equity with the credit
    assert need > 1.04 * 0.34 * (equity[20] - credit)  # and not on the equity without it
    assert not [t for t in tables["trades"] if sessions_of([t]) == [20]]
    # the session after, the cash can be spent, and the same purchase fills
    (bought,) = [t for t in tables["trades"] if t["symbol"] == "NEWCO"]
    assert (sessions_of([bought]), bought["side"], bought["reason"]) == ([21], "BUY", "new_position")
    assert int(bought["qty"]) * float(bought["price"]) > cash[19] and cash[21] < credit  # the credit went into it

    summary = json.loads((tmp_path / "paid" / "summary.json").read_text())
    assert (summary["refused_unsettled"], summary["refused_no_cash"]) == (1, 0)
    assert (summary["received_schemes"], summary["received_rights"], summary["received_fractions"]) == (
        credit,
        0.0,
        0.0,
    )
    assert read_table(tmp_path / "paid" / "state" / "cash_ledger.csv") == [
        {"date": T(20).isoformat(), "amount": f"{credit:.2f}", "note": "scheme:DEMCO"}
    ]

    # with no scheme paid for, nothing is credited: the fall is in the price, the account falls by it, and the
    # rules sell the share for the gap it left
    unpaid = replayed(
        trends_store(tmp_path / "files", scheme_fall=None), settings, [T(n) for n in sessions], tmp_path / "off"
    )
    assert unpaid["events"] == [] and not (tmp_path / "off" / "state" / "cash_ledger.csv").exists()
    off = json.loads((tmp_path / "off" / "summary.json").read_text())
    assert (off["received_schemes"], off["refused_unsettled"], off["scheme_fall"]) == (0.0, 0, "off")
    fell = [float(row["equity"]) for row in unpaid["equity_daily"]]
    assert fell[20 - FIRST_RUN] < fell[19 - FIRST_RUN] - 0.9 * credit
    (sold,) = [t for t in unpaid["trades"] if t["symbol"] == "DEMCO" and t["reason"].startswith("exit")]
    assert sessions_of([sold]) == [21] and "gap" in sold["reason"]
    assert not [t for t in tables["trades"] if t["symbol"] == "DEMCO" and t["reason"].startswith("exit")]  # and paid


# ── a share that stops trading (ADR-039, step 6, third part) ─────────────────

LONG_DAYS = [day for day in (TRENDS_START + timedelta(days=n) for n in range(380)) if day.weekday() < 5]
STOP = 10  # the last session BACK and GONE trade on before they stop
LONG: Lines = {
    "INFY": Line(1500, ((0, 271, 0.0),), ((0, "INFY", "EQ", "INE009A01021"),)),  # on every session, and never bought
    # both trend, are bought and stop. BACK trades again on the 250th session after its last, GONE on the 251st
    "BACK": Line(200, ((0, STOP, 0.012), (STOP + 250, 271, 0.012)), ((0, "BACK", "EQ", "INE041T01010"),)),
    "GONE": Line(120, ((0, STOP, 0.011), (STOP + 251, 271, 0.011)), ((0, "GONE", "EQ", "INE042T01018"),)),
}
WEEKLY = [FIRST_RUN, STOP, *range(15, 256, 5)]
RUNS = {  # the run dates about the 250th session: it and the 251st are two of them, or neither is
    "on run dates": [*WEEKLY, 260, 261, 265, 270],
    "between two runs": [*WEEKLY, 258, 263, 268],
}
# the fixture's companies without the pair a link joins: AWAY alone stops, for the seven sessions from 20 to 26
SOLO: Lines = {name: line for name, line in TRENDS.items() if name != "LATE"}
EVERY = TRENDS_DAYS[FIRST_RUN:]  # a run on every session


@pytest.fixture(scope="module")
def halts(tmp_path_factory) -> nh.Store:
    """272 weekdays on which two shares stop, for 249 sessions and for 250. No test changes it."""
    files_dir = tmp_path_factory.mktemp("halts")
    serve_trends(files_dir, lines=LONG, records={}, faces={}, days=LONG_DAYS)
    return trends_store(files_dir, LONG_DAYS[-1], changes=[])


@pytest.fixture(scope="module")
def solo(tmp_path_factory) -> nh.Store:
    """The fixture's store without LATEOLD and LATENEW. No test changes it."""
    files_dir = tmp_path_factory.mktemp("solo")
    serve_trends(files_dir, lines=SOLO)
    return trends_store(files_dir, changes=[])


def printed_on(session: int, symbol: str, lines: Lines | None = None) -> tuple[float, float]:
    """A share's open and close on a session, as the fixture's price file prints them."""
    (row,) = [row for row in trend_rows(session, lines) if row[0] == symbol]
    return float(row[2]), float(row[5])


def closure(
    day: date, symbol: str, kind: str, shares: int, last: date, close: float, sessions: int, price: float, cash: float
) -> dict[str, str]:
    """A row of ``closures.csv``, as the file holds it."""
    return {
        "date": day.isoformat(),
        "symbol": symbol,
        "kind": kind,
        "shares": str(shares),
        "last_session": last.isoformat(),
        "last_close": f"{close:.6f}",
        "sessions": str(sessions),
        "price": f"{price:.6f}",
        "cash": f"{cash:.6f}",
    }


def marks(tables: dict[str, list[dict[str, str]]], days: list[date] = TRENDS_DAYS) -> dict[str, dict[int, float]]:
    """The daily marks of a replay, each column by session."""
    rows = {days.index(date.fromisoformat(row["date"])): row for row in tables["equity_daily"]}
    columns = ("cash", "market_value", "equity", "positions")
    return {name: {n: float(row[name]) for n, row in rows.items()} for name in columns}


def held_of(tables: dict[str, list[dict[str, str]]], symbol: str, before: int) -> int:
    """The shares of a name a replay's trades left it with before a session."""
    mine = [t for t in tables["trades"] if t["symbol"] == symbol and sessions_of([t])[0] < before]
    return sum(int(t["qty"]) * (1 if t["side"] == "BUY" else -1) for t in mine)


def said(out: Path, *names: str) -> list:
    summary = json.loads((out / "summary.json").read_text())
    return [summary[name] for name in names]


COUNTED = ("write_downs", "write_downs_ended", "write_offs", "written_off", "received_recoveries")
AT_END = ("written_down_at_end", "written_down_at_end_value")
HELD_THROUGH = ("held_through_unresolved", "held_through_late", "held_through_unread")
TOO_SOON = ("sold_before_credit", "sold_before_credit_value")


@pytest.mark.parametrize("runs", RUNS)
def test_trading_that_resumes_on_the_250th_session_ends_a_write_down_and_the_251st_finds_a_write_off(
    halts, make_settings, tmp_path, runs
):
    """The plan's test, at the thresholds a replay has unless it is told others: 60 sessions and 250.

    BACK and GONE are bought on session 6 and last trade on session 10. BACK trades again on session 260, the
    250th after it, and GONE on session 261. The 250th is a run date, or falls between two.
    """
    assert len(LONG_DAYS) == 272
    tables = replayed(halts, make_settings(cut_off_pct=0.9), [LONG_DAYS[n] for n in RUNS[runs]], tmp_path)
    trades = [(LONG_DAYS.index(date.fromisoformat(t["date"])), t) for t in tables["trades"]]
    refused = {(LONG_DAYS.index(date.fromisoformat(r["date"])), r["symbol"]): r for r in tables["refusals"]}
    held = {t["symbol"]: int(t["qty"]) for n, t in trades if n == FIRST_RUN}
    assert set(held) == {"BACK", "GONE"} and not [n for n, _ in trades if FIRST_RUN < n < STOP + 250]
    back, gone = held["BACK"], held["GONE"]
    back_close, gone_close = printed_on(STOP, "BACK", LONG)[1], printed_on(STOP, "GONE", LONG)[1]
    whole, recovery = back * back_close + gone * gone_close, round(gone * gone_close * 0.5, 2)
    stop, down, last = LONG_DAYS[STOP], LONG_DAYS[STOP + 60], LONG_DAYS[STOP + 250]

    # closures.csv. Both are written down at the close of the 60th session without a trade. On the 250th BACK
    # trades: its write-down is over at that open, where it is quoted at the market. GONE does not trade, and
    # is written off at that close for half its last close
    back_open, back_now = printed_on(STOP + 250, "BACK", LONG)
    assert tables["closures"] == [
        closure(down, "BACK", "write_down", back, stop, back_close, 60, back_close / 2, 0.0),
        closure(down, "GONE", "write_down", gone, stop, gone_close, 60, gone_close / 2, 0.0),
        closure(last, "BACK", "return", back, stop, back_close, 249, back_open, 0.0),
        closure(last, "GONE", "write_off", gone, stop, gone_close, 250, gone_close / 2, recovery),
    ]

    # the marks. At the last close up to the 59th session, at half of it from the close of the 60th: no cash
    # moves, both are still held, and the account is lower by the other half
    daily = marks(tables, LONG_DAYS)
    cash, value, equity, positions = (daily[name] for name in ("cash", "market_value", "equity", "positions"))
    assert all(value[n] == pytest.approx(whole, abs=0.011) for n in range(STOP, STOP + 60))
    assert all(value[n] == pytest.approx(whole / 2, abs=0.011) for n in range(STOP + 60, STOP + 250))
    assert all(cash[n] == pytest.approx(cash[STOP], abs=0.011) for n in range(STOP, STOP + 250))
    assert {positions[n] for n in range(STOP, STOP + 250)} == {2}
    assert equity[STOP + 60] == pytest.approx(equity[STOP + 59] - whole / 2, abs=0.011)
    # the run of the 60th session still read the last close whole, and the next one reads the half
    assert float(refused[(STOP + 60, "BACK")]["price"]) == back_close
    assert float(refused[(STOP + 60, "GONE")]["price"]) == gone_close
    assert float(refused[(STOP + 65, "BACK")]["price"]) == back_close / 2
    assert float(refused[(STOP + 65, "GONE")]["price"]) == gone_close / 2
    assert {r["refusal"] for r in refused.values()} == {"no_price"}  # no order in a share that has stopped fills

    # the 250th session. GONE's written-down value leaves the holdings and enters cash, so the write-off moves
    # no equity; BACK is at the market again, whatever the rules then do with it
    sold = [t for n, t in trades if n == STOP + 250]
    left = back - sum(int(t["qty"]) for t in sold)
    assert {(t["symbol"], t["side"]) for t in sold} <= {("BACK", "SELL")}
    proceeds = sum(float(t["cash_delta"]) for t in sold)
    assert cash[STOP + 250] == pytest.approx(cash[STOP + 249] + recovery + proceeds, abs=0.011)
    assert value[STOP + 250] == pytest.approx(left * back_now, abs=0.011)
    assert positions[STOP + 250] == (1 if left else 0)
    if runs == "on run dates":
        # the run of the 250th session still held GONE, written down, and could not sell it. The run of the
        # 251st holds none, and forms no order in it
        still = refused[(STOP + 250, "GONE")]
        assert (still["side"], still["refusal"], float(still["price"])) == ("SELL", "no_price", gone_close / 2)
        assert not [t for n, t in trades if n == STOP + 251]
    assert not [key for key in refused if key[0] > STOP + 250 and key[1] == "GONE"]
    # a write-off stands. GONE trades again on the 251st session and is a candidate like any other: the replay
    # buys it anew once it ranks, and never sold it
    again = [(n, t["side"], t["reason"]) for n, t in trades if t["symbol"] == "GONE" and n > FIRST_RUN]
    assert len(again) == 1 and again[0][0] > STOP + 251 and again[0][1:] == ("BUY", "new_position")

    # neither is a trade. The cash is in the replay's cash ledger under its own note, and events.csv has each
    assert said(tmp_path, "trades") == [len(trades)]
    assert said(tmp_path, *COUNTED) == [2, 1, 1, round(gone * gone_close, 2), recovery]
    assert said(tmp_path, *AT_END) == [0, 0.0] and said(tmp_path, *OF_STOPPED) == [0.5, 60, 250]
    assert read_table(tmp_path / "state" / "cash_ledger.csv") == [
        {"date": last.isoformat(), "amount": f"{recovery:.2f}", "note": "write_off:GONE"}
    ]
    assert as_events(tables["events"]) == [
        bt.Event(down, "BACK", "write_down", back, back, 0.0, back_close, "0.5"),
        bt.Event(down, "GONE", "write_down", gone, gone, 0.0, gone_close, "0.5"),
        bt.Event(last, "GONE", "write_off", gone, 0, recovery, gone_close, "0.5"),
    ]


@pytest.mark.parametrize("dates", [EVERY, MONDAYS], ids=["on run dates", "between two runs"])
@pytest.mark.parametrize("down", [1, 3, 6])
def test_at_other_thresholds_too_the_session_a_write_off_falls_on_is_the_last_a_share_can_be_back_on(
    solo, make_settings, tmp_path, down, dates
):
    """AWAY last trades on session 19 and is back on session 27, the eighth after it. Its bonus went ex on 24.

    Written off after eight sessions, it is back in time: the write-down ends, and the bonus reaches the
    holding. Written off after seven, it is not: the holding went at the close of session 26, and the record
    never reaches it.
    """
    settings = make_settings(cut_off_pct=0.9)
    back = replayed(solo, settings, dates, tmp_path / "eight", bt.Stopped(0.5, down, 8))
    gone = replayed(solo, settings, dates, tmp_path / "seven", bt.Stopped(0.5, down, 7))
    shares, (_, close), (open_, _) = held_of(back, "AWAY", 20), printed_on(19, "AWAY"), printed_on(27, "AWAY")
    assert shares > 0 and open_ == round(close * 0.6, 2)  # the open after the bonus is no price of the old count
    recovery = round(shares * close * 0.5, 2)
    written_down = closure(T(19 + down), "AWAY", "write_down", shares, T(19), close, down, close / 2, 0.0)
    assert back["closures"] == [written_down, closure(T(27), "AWAY", "return", shares, T(19), close, 7, open_, 0.0)]
    assert gone["closures"] == [
        written_down,
        closure(T(26), "AWAY", "write_off", shares, T(19), close, 7, close / 2, recovery),
    ]

    # up to the write-off the two replays are one, and it moves no equity: what the holding was marked at
    # leaves the holdings and enters cash
    ours, theirs = marks(gone), marks(back)
    assert all(ours[name][n] == theirs[name][n] for name in ours for n in ours[name] if n < 26)
    assert ours["equity"][26] == pytest.approx(theirs["equity"][26], abs=0.011)
    assert ours["cash"][26] == pytest.approx(theirs["cash"][26] + recovery, abs=0.011)
    assert ours["market_value"][26] == pytest.approx(theirs["market_value"][26] - recovery, abs=0.011)
    assert ours["positions"][26] == theirs["positions"][26] - 1

    # back in time, the bonus that went ex inside the halt takes effect at the open the share trades again on
    kinds = [[e["kind"] for e in tables["events"] if e["symbol"] == "AWAY"] for tables in (back, gone)]
    assert kinds[0][:2] == ["write_down", "count"] and set(kinds[0][2:]) <= {"fraction"}
    (count,) = [e for e in back["events"] if (e["symbol"], e["kind"]) == ("AWAY", "count")]
    assert (sessions_of([count]), int(count["shares_before"]), int(count["shares_after"])) == (
        [27],
        shares,
        shares * 5 // 3,
    )
    # written off first, the record never reaches the holding: the replay has none to count, and none to sell
    assert kinds[1] == ["write_down", "write_off"]
    assert held_of(gone, "AWAY", 27) == shares
    assert said(tmp_path / "eight", *COUNTED) == [1, 1, 0, 0.0, 0.0]
    assert said(tmp_path / "seven", *COUNTED) == [1, 0, 1, round(shares * close, 2), recovery]
    # the write-off stands. AWAY trades again on session 27 and is a candidate like any other: what the replay
    # holds of it at the end, it bought after that
    later = [t for t in gone["trades"] if t["symbol"] == "AWAY" and sessions_of([t])[0] >= 27]
    assert later and (later[0]["side"], later[0]["reason"]) == ("BUY", "new_position")
    ends = {row["symbol"]: int(row["qty"]) for row in gone["portfolio"]}.get("AWAY", 0)
    assert ends == sum(int(t["qty"]) * (1 if t["side"] == "BUY" else -1) for t in later)


def test_a_share_written_down_at_one_close_and_back_at_the_next_open_has_both_rows(solo, make_settings, tmp_path):
    """AWAY is back on the eighth session: written down after seven, the write-down lasts one night."""
    tables = replayed(solo, make_settings(cut_off_pct=0.9), EVERY, tmp_path, bt.Stopped(0.5, 7, 8))
    shares, (_, close), (open_, _) = held_of(tables, "AWAY", 20), printed_on(19, "AWAY"), printed_on(27, "AWAY")
    assert tables["closures"] == [
        closure(T(26), "AWAY", "write_down", shares, T(19), close, 7, close / 2, 0.0),
        closure(T(27), "AWAY", "return", shares, T(19), close, 7, open_, 0.0),
    ]
    assert said(tmp_path, *COUNTED, *AT_END) == [1, 1, 0, 0.0, 0.0, 0, 0.0]


class Halted:
    """A store as the close of a session asks it: the sessions each company trades on, and one link.

    On session n a company opens at Rs 10.25 + n and closes a rupee and a half higher, under the symbol C
    and its number. From the link's session the first company of the link is the second.
    """

    def __init__(self, traded: dict[int, tuple[int, ...]], link: tuple[int, int, int] | None = None) -> None:
        self.traded, self.link = traded, link

    def _linked(self, day: date) -> bool:
        return self.link is not None and day >= LONG_DAYS[self.link[0]]

    def sessions(self, day: date) -> list[date]:
        return [one for one in LONG_DAYS if one <= day]

    def heir(self, company: int, day: date) -> int:
        return self.link[2] if self.link is not None and self._linked(day) and company == self.link[1] else company

    def printed(self, company: int, day: date, *, last: int | None = None) -> list[nh.Candle]:
        members = [company]
        if self.link is not None and self._linked(day) and company == self.link[2]:
            members.append(self.link[1])
        rows = sorted((n, member) for member in members for n in self.traded[member] if LONG_DAYS[n] <= day)
        candles = [
            nh.Candle(LONG_DAYS[n], 10.25 + n, 11.75 + n, 10.25 + n, 11.75 + n, 5000.0, f"C{member}", "EQ")
            for n, member in rows
        ]
        return candles if last is None else candles[-last:]


def test_a_link_ends_a_write_down_whether_or_not_the_company_it_joins_trades_that_day():
    stopped, day, held = bt.Stopped(0.5, 3, 20), LONG_DAYS[10], {1: 7}
    # company 1 last trades on session 2 and is written down. On session 10 a link makes it company 2, which
    # last traded on session 9: the write-down is over, at the last close of the company it has become
    store = Halted({1: (0, 1, 2), 2: (5, 9)}, link=(10, 1, 2))
    assert bt.returned(store, held, day, stopped) == [  # ty: ignore[invalid-argument-type]
        bt.Closure(day, "C2", "return", 7, LONG_DAYS[2], 13.75, 7, 20.75, 0.0)
    ]
    # had company 2 traded on the link's session, at its open
    store = Halted({1: (0, 1, 2), 2: (5, 9, 10)}, link=(10, 1, 2))
    assert bt.returned(store, held, day, stopped) == [  # ty: ignore[invalid-argument-type]
        bt.Closure(day, "C2", "return", 7, LONG_DAYS[2], 13.75, 7, 20.25, 0.0)
    ]
    # a company that has itself stopped for as long ends nothing: the holding is still written down, and at
    # the close of the link's session it is marked at that company's last close
    store = Halted({1: (0, 1, 2), 2: (5,)}, link=(10, 1, 2))
    assert bt.returned(store, held, day, stopped) == []  # ty: ignore[invalid-argument-type]
    mark = bt.account_mark(store, {2: 7}, 0.0, day, stopped)  # ty: ignore[invalid-argument-type]
    assert mark.market_value == pytest.approx(7 * 16.75 / 2)
    # and before the link's session nothing of company 2 is company 1's
    assert bt.returned(store, held, LONG_DAYS[9], stopped) == []  # ty: ignore[invalid-argument-type]


def test_what_a_write_off_pays_is_rounded_to_the_paisa():
    store = Halted({1: (0, 1, 2)})  # last close Rs 13.75, written down to Rs 6.875: seven shares are Rs 48.125
    stopped = bt.Stopped(0.5, 3, 20)
    held, (row,) = bt.closed(store, {1: 7}, LONG_DAYS[22], stopped)  # ty: ignore[invalid-argument-type]
    paid = round(7 * 6.875, 2)
    assert held == {} and row == bt.Closure(LONG_DAYS[22], "C1", "write_off", 7, LONG_DAYS[2], 13.75, 20, 6.875, paid)
    assert paid != 7 * 6.875 and abs(paid - 48.125) < 0.0051
    # on the sessions between, one row at the close of the third, and nothing before it or after
    rows = {n: bt.closed(store, {1: 7}, LONG_DAYS[n], stopped)[1] for n in range(3, 22)}  # ty: ignore[invalid-argument-type]
    assert [n for n, made in rows.items() if made] == [5]
    assert rows[5] == [bt.Closure(LONG_DAYS[5], "C1", "write_down", 7, LONG_DAYS[2], 13.75, 3, 6.875, 0.0)]


def test_a_link_ends_a_write_down_as_a_trade_does_and_a_holding_written_off_before_it_is_not_carried(
    trends, make_settings, tmp_path
):
    """LATEOLD last trades on session 9. On session 21, the twelfth after it, NSE's list makes it LATENEW."""
    _, store = trends
    settings = make_settings(cut_off_pct=0.9)
    back = replayed(store, settings, EVERY, tmp_path / "twelve", bt.Stopped(0.5, 3, 12))
    gone = replayed(store, settings, EVERY, tmp_path / "eleven", bt.Stopped(0.5, 3, 11))
    shares, (_, close) = held_of(back, "LATEOLD", 10), printed_on(9, "LATEOLD")
    assert shares > 0

    def late(tables):
        return [row for row in tables["closures"] if row["symbol"].startswith("LATE")]

    down = closure(T(12), "LATEOLD", "write_down", shares, T(9), close, 3, close / 2, 0.0)
    # on the link's session the holding is LATENEW's, which trades: the write-down is over, under the new name
    new_open = printed_on(21, "LATENEW")[0]
    assert late(back) == [down, closure(T(21), "LATENEW", "return", shares, T(9), close, 11, new_open, 0.0)]
    written_off = closure(
        T(20), "LATEOLD", "write_off", shares, T(9), close, 11, close / 2, round(shares * close / 2, 2)
    )
    assert late(gone) == [down, written_off]

    def new(tables):  # LATENEW bought less LATENEW sold, and what the replay ends with
        flow = [int(t["qty"]) * (1 if t["side"] == "BUY" else -1) for t in tables["trades"] if t["symbol"] == "LATENEW"]
        return sum(flow), {row["symbol"]: int(row["qty"]) for row in tables["portfolio"]}.get("LATENEW", 0)

    # the shares of the old name are LATENEW's from the link, unless the write-off took them first
    flow, ends = new(back)
    assert ends == flow + shares
    flow, ends = new(gone)
    assert ends == flow and flow > 0


def test_a_holding_written_off_before_a_link_is_not_what_stops_the_replay_at_it(make_settings, tmp_path, monkeypatch):
    """LATENEW has a bonus on session 17, and the link of session 21 cannot say what LATEOLD's shares became."""
    store = linked(tmp_path / "files", monkeypatch, "a bonus", 17)
    settings = make_settings(cut_off_pct=0.9)
    with pytest.raises(ValueError) as stopped:  # still held on the link's session, written down
        replayed(store, settings, TRENDS_DAYS[FIRST_RUN:24], tmp_path / "held", bt.Stopped(0.5, 3, 12))
    assert str(stopped.value) == STOPPED
    # written off at the close of session 20, it is not there to be carried, and the record never reaches it
    tables = replayed(store, settings, TRENDS_DAYS[FIRST_RUN:24], tmp_path / "gone", bt.Stopped(0.5, 3, 11))
    old = [(sessions_of([row]), row["kind"]) for row in tables["closures"] if row["symbol"] == "LATEOLD"]
    assert old == [([12], "write_down"), ([20], "write_off")]
    assert not [e for e in tables["events"] if e["symbol"].startswith("LATE") and e["kind"] == "count"]


@pytest.mark.parametrize("recovery", [0.0, 0.5, 1.0])
def test_a_stopped_holding_is_written_down_to_nothing_to_a_half_or_not_at_all(solo, make_settings, tmp_path, recovery):
    """The plan's test: a recovery of 0, of a half and of 1. AWAY is written down after three sessions, off after 7."""
    settings = make_settings(cut_off_pct=0.9)
    plain = replayed(solo, settings, EVERY, tmp_path / "plain")  # at 60 sessions and 250 nothing here stops long enough
    tables = replayed(solo, settings, EVERY, tmp_path / "soon", bt.Stopped(recovery, 3, 7))
    shares, (_, close) = held_of(tables, "AWAY", 20), printed_on(19, "AWAY")
    price, cash, lost = close * recovery, round(shares * close * recovery, 2), shares * close * (1 - recovery)
    assert plain["closures"] == [] and said(tmp_path / "plain", *COUNTED, *AT_END) == [0, 0, 0, 0.0, 0.0, 0, 0.0]
    assert tables["closures"] == [
        closure(T(22), "AWAY", "write_down", shares, T(19), close, 3, price, 0.0),
        closure(T(26), "AWAY", "write_off", shares, T(19), close, 7, price, cash),
    ]

    # the write-down takes the rest out of the account at the close of session 22, and moves no cash
    ours, theirs = marks(tables), marks(plain)
    assert all(ours[name][n] == theirs[name][n] for name in ours for n in ours[name] if n < 22)
    assert ours["equity"][22] == pytest.approx(theirs["equity"][22] - lost, abs=0.011)
    assert (ours["cash"][22], ours["positions"][22]) == (theirs["cash"][22], theirs["positions"][22])
    # every step of the daily cash is a trade, a credit at an open or a write-off: the write-off's is its row
    for n in range(FIRST_RUN + 1, len(TRENDS_DAYS)):
        moved = sum(float(t["cash_delta"]) for t in tables["trades"] if sessions_of([t]) == [n])
        moved += sum(float(e["cash"]) for e in tables["events"] if sessions_of([e]) == [n])
        assert ours["cash"][n] == pytest.approx(ours["cash"][n - 1] + moved, abs=0.011), n
    (event,) = [e for e in tables["events"] if e["kind"] == "write_off"]
    assert (sessions_of([event]), event["symbol"], float(event["cash"]), event["factor"]) == (
        [26],
        "AWAY",
        cash,
        str(recovery),
    )
    # at nought the holding goes and no cash comes: the ledger has no row for it
    booked = [row for row in read_table(tmp_path / "soon" / "state" / "cash_ledger.csv") if "AWAY" in row["note"]]
    paid = [{"date": T(26).isoformat(), "amount": f"{cash:.2f}", "note": "write_off:AWAY"}]
    assert booked == (paid if recovery else []) and (cash > 0) == (recovery > 0)
    assert said(tmp_path / "soon", *COUNTED) == [1, 0, 1, round(shares * close, 2), cash]
    assert said(tmp_path / "soon", *OF_STOPPED) == [recovery, 3, 7]
    if recovery == 1.0:  # at its last close throughout: the marks are those of a replay that writes nothing down
        assert all(ours[name][n] == pytest.approx(theirs[name][n], abs=0.011) for name in ours for n in range(22, 26))
        assert ours["equity"][26] == pytest.approx(theirs["equity"][26], abs=0.011)


def test_what_a_run_buys_after_a_write_down_is_sized_on_the_account_as_written_down(solo, make_settings, tmp_path):
    """AWAY is written down at the close of session 22, and the run of session 25 resizes what else is held.

    A size is a part of the run's own equity. So what the resize leaves of STEADY is as the account was
    marked the evening before: less at a half than at a recovery of 1, and less again at nought.
    """
    settings = make_settings(cut_off_pct=0.9)
    left, equity = {}, {}
    for recovery in (None, 1.0, 0.5, 0.0):
        stopped = bt.DEFAULT_STOPPED if recovery is None else bt.Stopped(recovery, 3, 30)
        tables = replayed(solo, settings, TRENDS_DAYS[FIRST_RUN:26], tmp_path / str(recovery), stopped)
        (resized,) = [t for t in tables["trades"] if t["symbol"] == "STEADY" and sessions_of([t]) == [25]]
        assert resized["reason"] == "resize"
        left[recovery] = {row["symbol"]: int(row["qty"]) for row in tables["portfolio"]}["STEADY"]
        equity[recovery] = marks(tables)["equity"][24]
    assert left[None] == left[1.0] and equity[None] == equity[1.0]  # at its last close, nothing is written down
    assert left[0.0] < left[0.5] < left[1.0]
    for recovery in (0.5, 0.0):
        assert equity[recovery] < 0.97 * equity[1.0]
        assert left[recovery] / left[1.0] == pytest.approx(equity[recovery] / equity[1.0], rel=0.003)


SPENT: Lines = {
    "INFY": TRENDS["INFY"],
    # three that trend and are held at 28% of the account each. One of them stops after session 10
    "HALTCO": Line(200, ((0, 10, 0.010),), ((0, "HALTCO", "EQ", "INE031T01011"),)),
    "OTHER": Line(120, ((0, 34, 0.011),), ((0, "OTHER", "EQ", "INE032T01019"),)),
    "THIRD": Line(90, ((0, 34, 0.009),), ((0, "THIRD", "EQ", "INE034T01015"),)),
    # and one that first trades on session 14: on session 20 it has the six candles a ranking asks for
    "NEWCO": Line(50, ((14, 34, 0.012),), ((0, "NEWCO", "EQ", "INE033T01017"),)),
}


def test_the_cash_of_a_write_off_can_be_spent_from_the_next_session(make_settings, tmp_path):
    """HALTCO is written off at the close of session 19, and on session 20 NEWCO is wanted for the first time."""
    serve_trends(tmp_path / "files", lines=SPENT, records={}, faces={})
    store = trends_store(tmp_path / "files", changes=[])
    settings = make_settings(cut_off_pct=0.9, max_weight=0.28, risk_factor=0.004)
    dates = [T(n) for n in range(FIRST_RUN, 24)]
    tables = replayed(store, settings, dates, tmp_path / "soon", bt.Stopped(0.5, 3, 9))
    cash = marks(tables)["cash"]
    (written_off,) = [row for row in tables["closures"] if row["kind"] == "write_off"]
    recovery = float(written_off["cash"])
    assert (sessions_of([written_off]), written_off["symbol"]) == ([19], "HALTCO") and recovery > 100_000
    assert cash[19] == pytest.approx(cash[18] + recovery, abs=0.011)
    # the purchase of session 20 costs more than the account had before the write-off, and fills whole: the
    # cash came at a close, and nothing of it is unsettled the morning after
    (bought,) = [t for t in tables["trades"] if t["symbol"] == "NEWCO"]
    assert (sessions_of([bought]), bought["side"], bought["reason"]) == ([20], "BUY", "new_position")
    assert cash[18] < -float(bought["cash_delta"]) < cash[19]
    assert not [r for r in tables["refusals"] if r["symbol"] == "NEWCO"]
    assert said(tmp_path / "soon", "refused_unsettled", "refused_no_cash") == [0, 0]
    # with the share still held, written down, the same purchase finds too little cash
    later = replayed(store, settings, dates, tmp_path / "later", bt.Stopped(0.5, 3, 30))
    assert not [t for t in later["trades"] if t["symbol"] == "NEWCO"]
    refused = [r for r in later["refusals"] if r["symbol"] == "NEWCO"]
    assert sessions_of(refused) == [20, 21, 22, 23] and {r["refusal"] for r in refused} == {"no_cash"}


def test_a_run_values_a_stopped_holding_as_the_close_before_it_marked_it(trends, make_context):
    """The run's own equity sizes every position: it reads a write-down from the session after it, as the marks do.

    AWAY last trades on session 19 at one price and its bonus goes ex on session 24. Written down to a
    quarter after three sessions, the mark has it whole up to session 21 and at a quarter from 22; the run
    of session 22 still reads it whole. The old count stays with the old close until the share trades again.
    """
    _, store = trends
    stopped, shares, (_, close) = bt.Stopped(0.25, 3, 30), 300, printed_on(19, "AWAY")
    company = files.named(store, "AWAY", T(19))
    for n in range(20, 27):
        ctx, broker = at_open(make_context, store, n, {"AWAY": shares}, stopped=stopped)
        mark = bt.account_mark(store, {company: shares}, 0.0, T(n), stopped)
        before = bt.account_mark(store, {company: shares}, 0.0, T(n - 1), stopped)
        assert live_value(ctx) == pytest.approx(before.market_value), n
        assert broker.price("AWAY") == pytest.approx(close * (1.0 if n <= 22 else 0.25)), n
        assert mark.market_value == pytest.approx(shares * close * (1.0 if n < 22 else 0.25)), n
        assert broker.prev_close("AWAY") == pytest.approx(close)  # what a refusal's row says it last closed at
        assert bt.written_down(store, {company: shares}, T(n), stopped) == ({company: 0.25} if n > 22 else {})
    # back on session 27: the bonus has made five shares of three, and they are at the market
    ctx, broker = at_open(make_context, store, 27, {"AWAY": shares}, stopped=stopped)
    assert broker.price("AWAY") == printed_on(27, "AWAY")[0]
    assert live_value(ctx) == pytest.approx(500 * printed_on(27, "AWAY")[0])
    assert bt.written_down(store, {company: 500}, T(27), stopped) == {}
    # a replay of the cache writes nothing down: its broker quotes a share with no candle at its last close
    plain = bt.ReplayBroker(bt.listed_on(store, ctx.settings, T(25), [company]).instruments, bt.StoreCandles(store))
    plain._candles.as_of = plain.as_of = T(25)
    assert plain.price("AWAY") == pytest.approx(close)


def test_a_replay_that_ends_inside_a_halt_says_what_is_still_written_down(solo, make_settings, tmp_path):
    settings, stopped = make_settings(cut_off_pct=0.9), bt.Stopped(0.5, 3, 7)
    held = replayed(solo, settings, TRENDS_DAYS[FIRST_RUN:26], tmp_path / "held", stopped)  # ends on session 25
    gone = replayed(solo, settings, TRENDS_DAYS[FIRST_RUN:27], tmp_path / "gone", stopped)  # and on session 26
    shares, (_, close) = held_of(held, "AWAY", 20), printed_on(19, "AWAY")
    # still held and written down at the last close: the loss is in the end equity, and no write-off made it final
    assert said(tmp_path / "held", *COUNTED, *AT_END) == [1, 0, 0, 0.0, 0.0, 1, round(shares * close, 2)]
    assert {row["symbol"]: int(row["qty"]) for row in held["portfolio"]}["AWAY"] == shares
    # written off at the close of the last run date: the portfolio the replay ends with holds none of it
    assert said(tmp_path / "gone", *COUNTED, *AT_END) == [
        1,
        0,
        1,
        round(shares * close, 2),
        round(shares * close / 2, 2),
        0,
        0.0,
    ]
    assert "AWAY" not in {row["symbol"] for row in gone["portfolio"]}
    assert len(gone["portfolio"]) == marks(gone)["positions"][26]  # and the last mark counts it out as well
    # a replay that ends on the session of the write-down itself already holds it written down
    replayed(solo, settings, TRENDS_DAYS[FIRST_RUN:23], tmp_path / "just", stopped)
    assert said(tmp_path / "just", *COUNTED, *AT_END) == [1, 0, 0, 0.0, 0.0, 1, round(shares * close, 2)]
    replayed(solo, settings, TRENDS_DAYS[FIRST_RUN:22], tmp_path / "not-yet", stopped)
    assert said(tmp_path / "not-yet", *COUNTED, *AT_END) == [0, 0, 0, 0.0, 0.0, 0, 0.0]


def test_a_recovery_is_from_nought_to_one_and_a_write_off_comes_after_a_write_down():
    assert bt.Stopped(0.5, 60, 250) == bt.DEFAULT_STOPPED
    for good in (bt.Stopped(0.0, 1, 2), bt.Stopped(1.0, 249, 250), bt.Stopped(0.5, 125, 500)):
        assert good.write_down_after < good.write_off_after
    for recovery in (-0.01, 1.01, float("nan")):
        with pytest.raises(ValueError, match="a stopped holding recovers from 0 to 1"):
            bt.Stopped(recovery)
    # a share written off at the close it is written down at was never written down
    for down, off in ((0, 250), (250, 250), (251, 250), (60, 60), (60, 1)):
        with pytest.raises(ValueError, match="a stopped holding is written down after one session or more"):
            bt.Stopped(0.5, down, off)


# ── what no record established, and new shares sold too soon (ADR-039, step 6, fourth part) ──


def rising(symbol: str, isin: str, start: float, **more) -> Line:
    """A company that gains 1% a session, but as its action and its opens say: one a replay buys and holds."""
    return Line(start, ((0, 34, 0.010),), ((0, symbol, "EQ", isin),), **more)


DOUBTS: Lines = {
    "INFY": TRENDS["INFY"],
    # a bonus of 1:1 is recorded and the open does not show it: the count test fails
    "FAILS": rising("FAILS", "INE031Q01011", 100),
    # the same of a share that is falling by then: the rules sell it at the open of that very session
    "FALLS": Line(80, ((0, 11, 0.015), (12, 16, -0.05), (17, 34, 0.0)), ((0, "FALLS", "EQ", "INE039Q01014"),)),
    # a rights issue whose record gives a premium, and no bundle gives the face value
    "NOFACE": rising("NOFACE", "INE032Q01019", 200, opens=((13, 0.96),)),
    # a reduction of capital: the open is 30% up, and the record does not say how many shares went
    "RISER": rising("RISER", "INE033Q01017", 50, opens=((14, 1.3),)),
    # one share made five, and the record is first in the bundle of that session
    "LATER": rising("LATER", "INE034Q01015", 500, action=(16, Fraction(1, 5))),
    # a bonus of 1:1 whose record comes two sessions after it
    "LATEST": rising("LATEST", "INE035Q01012", 300, action=(18, Fraction(1, 2))),
    # a bonus in shares of another class: the wording does not read
    "UNREAD": rising("UNREAD", "INE036Q01010", 150, opens=((22, 0.92),)),
    # a bonus and a split recorded in time, and one record of both in the bundle of their session
    "TWICE": rising("TWICE", "INE037Q01018", 800, action=(24, Fraction(1, 4))),
    # a bonus that is applied, and beside it a rights issue whose wording does not read
    "BOTH": rising("BOTH", "INE038Q01016", 400, action=(26, Fraction(1, 2))),
}
DOUBTS_RECORDS = {  # the bundle that first carries each record
    9: [("FAILS", 12, "BONUS 1:1"), ("NOFACE", 13, files.UGRO)],
    10: [("RISER", 14, "CAPITAL REDUCTION"), ("FALLS", 13, "BONUS 1:1")],
    16: [("LATER", 16, "FV SPLT FRM RS 10 TO RS 2")],
    19: [("UNREAD", 22, "BONUS 1 DVR : 10 EQ SHARE")],
    20: [("LATEST", 18, "BONUS 1:1")],
    21: [("TWICE", 24, "BONUS 1:1"), ("TWICE", 24, "FV SPLT FRM RS 10 TO RS 5")],
    23: [("BOTH", 26, "BONUS 1:1"), ("BOTH", 26, "RIGHTS 4FULLY/2PARTLY")],
    24: [("TWICE", 24, "BON 1:1/FVSPLIT RS10TORS5")],
}
# What the store says its records left in a price: the session, the day a replay can know of it, and which
LEFT = {
    "FAILS": (12, 12, "count_test"),
    "FALLS": (13, 13, "count_test"),
    "NOFACE": (13, 13, "no_face_value"),
    "RISER": (14, 14, "rise"),
    "LATER": (16, 16, "late"),
    "LATEST": (18, 20, "late"),
    "UNREAD": (22, 22, "unread"),
    "BOTH": (26, 26, "unread"),
}
LISTED_AS = {  # and how events.csv lists each, on the day the replay can know of it
    symbol: (known, bt.left_kind(what)) for symbol, (_, known, what) in LEFT.items()
}


@pytest.fixture(scope="module")
def doubts(tmp_path_factory) -> tuple[Path, nh.Store]:
    """The files of the companies above and the store of all of them. No test changes either."""
    files_dir = tmp_path_factory.mktemp("doubts")
    serve_trends(files_dir, lines=DOUBTS, records=DOUBTS_RECORDS, faces={})
    return files_dir, trends_store(files_dir, changes=[])


def left_of(store: nh.Store, upto: int = len(TRENDS_DAYS) - 1) -> dict[str, tuple[int, int, str]]:
    """What a store says is left in a price, as each becomes known session by session, by its company's symbol."""
    found = {}
    for day in TRENDS_DAYS[: upto + 1]:
        for one in store.learned(day):
            symbol = store.printed(one.company, one.session, last=1)[-1].symbol
            assert one.known == day and symbol not in found
            found[symbol] = (TRENDS_DAYS.index(one.session), TRENDS_DAYS.index(one.known), one.what)
    return found


def unsettled_rows(tables: dict[str, list[dict[str, str]]]) -> dict[str, dict[str, str]]:
    """The rows of ``events.csv`` that change nothing: the holdings held through what no record established."""
    rows = [e for e in tables["events"] if e["kind"] in ("late", "unread") or e["kind"].startswith("unresolved:")]
    assert len({e["symbol"] for e in rows}) == len(rows)
    return {e["symbol"]: e for e in rows}


def test_a_store_says_what_its_records_left_in_a_price_and_from_which_day_a_replay_can_know_it(doubts, tmp_path):
    """ "A summary counts what the rules left in the price": an unresolved action, a rise, a late or unread record."""
    files_dir, store = doubts
    assert left_of(store) == LEFT
    by = {
        store.printed(one.company, one.session, last=1)[-1].symbol: one
        for n in range(35)
        for one in store.learned(T(n))
    }
    # the close before the session and that session's open over it, as the price files print them
    for symbol in ("FAILS", "NOFACE", "LATER", "LATEST", "UNREAD", "BOTH"):
        (open_, _), (_, close) = (
            printed_on(LEFT[symbol][0], symbol, DOUBTS),
            printed_on(LEFT[symbol][0] - 1, symbol, DOUBTS),
        )
        assert (by[symbol].close, by[symbol].ratio) == (close, pytest.approx(open_ / close, abs=1e-12)), symbol
    assert [round(by[symbol].ratio, 2) for symbol in ("FAILS", "NOFACE", "LATER", "LATEST", "UNREAD", "BOTH")] == [
        1.0,
        0.96,
        0.2,
        0.5,
        0.92,
        0.5,  # the bonus that was applied is in it: how much of an open the rights issue made is not known
    ]
    # a scheme whose open rose is established and applied as nothing: its own ratio, on the close before it
    (rise,) = [f for f in store.factors if f.symbol == "RISER"]
    assert (rise.status, by["RISER"].ratio, by["RISER"].close) == (
        "ok",
        rise.scheme,
        printed_on(13, "RISER", DOUBTS)[1],
    )
    assert rise.scheme is not None and round(rise.scheme, 2) == 1.3

    # TWICE's late record is of a bonus and a split, and an action of that session gave the count: nothing is left
    twice, latest = (files.named(store, symbol, T(34)) for symbol in ("TWICE", "LATEST"))
    assert [(note.what, note.ex) for note in store.notes if note.symbol == "TWICE"] == [("late", T(24))]
    assert store.left(twice, T(34)) == [] and "TWICE" not in by
    # BOTH's bonus was applied too, and its other record is of a rights issue: that is left
    assert [(f.status, f.count, f.rights) for f in store.factors if f.symbol == "BOTH"] == [
        ("ok", Fraction(1, 2), None)
    ]
    # one company's, as of a date: a record that came after its session is known from the day it came
    assert store.left(latest, T(19)) == [] and store.left(latest, T(20)) == [by["LATEST"]]
    assert store.left(latest, T(34)) == [by["LATEST"]] and store.learned(T(18)) == []
    with pytest.raises(nh.NotHeld):
        store.learned(T(34) + timedelta(days=30))
    with pytest.raises(nh.NotHeld):
        store.left(latest, T(0) - timedelta(days=1))

    # a store that ends on a session says the same of every day up to it, and nothing of a later one
    cut_dir = tmp_path / "files"
    shutil.copytree(files_dir, cut_dir, ignore=shutil.ignore_patterns("store"))
    for n in (11, 12, 13, 17, 18, 19, 20, 25, 26):
        cut = trends_store(cut_dir, T(n), changes=[])
        assert left_of(cut, n) == {symbol: one for symbol, one in LEFT.items() if one[1] <= n}, n


FINER: Lines = {
    "INFY": TRENDS["INFY"],
    # a bonus that NSE gave a later date before the first one came: the first record is withdrawn
    "MOVED": flat("MOVED", "INE041R01019", 100, action=(15, Fraction(1, 2))),
    # a company whose first session is the ex-date of a wording that does not read: no close stands before it
    "NEWCO": Line(100, ((30, 34, 0.0),), ((30, "NEWCO", "EQ", "INE042R01017"),)),
    # a rights issue and a demerger, each first in the bundle of its session
    "LATERTS": flat("LATERTS", "INE043R01015", 200, opens=((12, 0.96),)),
    "LATEDEM": flat("LATEDEM", "INE044R01013", 100, opens=((14, 0.8),)),
    # a bonus of 1:1 that is applied, and a reduction of capital after which the open is 15% up on the new count
    "RISEN": flat("RISEN", "INE047R01016", 100, action=(20, Fraction(1, 2)), opens=((20, 1.15),)),
    # a bonus recorded twice in time, once in a wording that does not read
    "SAIDTWICE": flat("SAIDTWICE", "INE048R01014", 100, action=(22, Fraction(1, 2))),
    # a bonus with a demerger, and a bonus with a rights issue: applied, and one record of both comes on the session
    "DEMBONUS": flat("DEMBONUS", "INE049R01012", 100, action=(24, Fraction(1, 2)), opens=((24, 0.8),)),
    "RTSBONUS": flat("RTSBONUS", "INE050R01010", 400, action=(26, Fraction(1, 2)), opens=((26, 0.96),)),
    # a bonus that is applied, and eleven sessions on another whose record is first in the bundle of its session
    "AGAIN": flat("AGAIN", "INE051R01018", 100, action=(16, Fraction(1, 2)), opens=((27, 0.25),)),
    # a bonus that is applied, and one record of it and of a rights issue comes on the session: no action gave that
    "HALFGIVEN": flat("HALFGIVEN", "INE052R01016", 400, action=(18, Fraction(1, 2)), opens=((18, 0.96),)),
    # a bonus whose record comes two sessions late, and by then the company has another symbol
    "RENAMED": Line(
        300,
        ((0, 34, 0.0),),
        ((0, "RENAMED", "EQ", "INE053R01014"), (11, "RENAMEDB", "EQ", "INE053R01014")),
        action=(10, Fraction(1, 2)),
    ),
}
FINER_RECORDS = {
    7: [("MOVED", 10, "BONUS 1:1")],
    8: [("MOVED", 15, "BONUS 1:1")],
    12: [("LATERTS", 12, files.UGRO), ("RENAMED", 10, "BONUS 1:1")],
    13: [("AGAIN", 16, "BONUS 1:1")],
    14: [("LATEDEM", 14, "DEMERGER")],
    15: [("HALFGIVEN", 18, "BONUS 1:1")],
    17: [("RISEN", 20, "BONUS 1:1"), ("RISEN", 20, "CAPITAL REDUCTION")],
    18: [("HALFGIVEN", 18, "BONUS 1:1/RIGHTS 50:189")],
    19: [("SAIDTWICE", 22, "BONUS 1:1"), ("SAIDTWICE", 22, "BONUS 1 DVR : 10 EQ SHARE")],
    21: [("DEMBONUS", 24, "BONUS 1:1"), ("DEMBONUS", 24, "DEMERGER")],
    23: [("RTSBONUS", 26, "BONUS 1:1"), ("RTSBONUS", 26, files.UGRO)],
    24: [("DEMBONUS", 24, "DEMERGER/BONUS 1:1")],
    26: [("RTSBONUS", 26, "BONUS 1:1/RIGHTS 50:189")],
    27: [("AGAIN", 27, "BONUS 3:1")],
    28: [("NEWCO", 30, "BONUS 1 DVR : 10 EQ SHARE")],
}


def test_a_record_is_left_in_a_price_only_where_no_action_of_its_session_gave_all_it_is_about(tmp_path):
    serve_trends(tmp_path, lines=FINER, records=FINER_RECORDS, faces={23: {"RTSBONUS": "10.00"}})
    store = trends_store(tmp_path, changes=[])
    noted = sorted((note.symbol, note.what) for note in store.notes)
    assert noted == [
        ("AGAIN", "late"),
        ("DEMBONUS", "late"),
        ("HALFGIVEN", "late"),
        ("LATEDEM", "late"),
        ("LATERTS", "late"),
        ("MOVED", "withdrawn"),
        ("NEWCO", "unread"),
        ("RENAMED", "late"),
        ("RTSBONUS", "late"),
        ("SAIDTWICE", "unread"),
    ]
    gave = {
        f.symbol: (f.status, f.count is not None, f.rights is not None, f.scheme is not None) for f in store.factors
    }
    assert gave == {
        "AGAIN": ("ok", True, False, False),
        "HALFGIVEN": ("ok", True, False, False),
        "MOVED": ("ok", True, False, False),
        "RISEN": ("ok", True, False, True),
        "SAIDTWICE": ("ok", True, False, False),
        "DEMBONUS": ("ok", True, False, True),
        "RTSBONUS": ("ok", True, True, False),
    }
    # a late rights issue and a late demerger are left, and so is the rise of a scheme beside a bonus that was
    # applied. A withdrawn record is not, nor one whose company has no close before it, nor a record of what an
    # action of its session gave: a count, a count and a scheme, a count and a rights factor. An action covers
    # no record of another session of its company, and none that is about more than the action gave
    assert left_of(store) == {
        "RENAMED": (10, 12, "late"),
        "LATERTS": (12, 12, "late"),
        "LATEDEM": (14, 14, "late"),
        "HALFGIVEN": (18, 18, "late"),
        "RISEN": (20, 20, "rise"),
        "AGAIN": (27, 27, "late"),
    }
    # a row is named as its session named the company, whose prices it gives, and not as the day it is listed on does
    renamed = files.named(store, "RENAMED", T(10))
    assert store.printed(renamed, T(12), last=1)[-1].symbol == "RENAMEDB"
    (row,) = bt.unestablished(store, {}, {T(10): {renamed: 7}}, T(12))
    assert (row.date, row.symbol, row.kind, row.shares_before) == (T(12), "RENAMED", "late", 7)
    (risen,) = store.learned(T(20))
    assert (risen.close, risen.ratio) == (100.0, 1.15)  # the close as printed, and the scheme's ratio on the new count
    assert printed_on(20, "RISEN", FINER)[0] == 57.5  # which is that close, halved, and 15% up


def test_two_records_that_say_the_same_of_one_session_are_one_thing_left_in_a_price(tmp_path, monkeypatch):
    """ZUARI's two rights issues of 2019-09-13 did not read: a holding is held through that open once."""
    again = [*DOUBTS_RECORDS[19], ("UNREAD", 22, "BON 1 DVR : 20 EQ SHARES")]
    monkeypatch.setitem(DOUBTS_RECORDS, 19, again)
    serve_trends(tmp_path, lines=DOUBTS, records=DOUBTS_RECORDS, faces={})
    store = trends_store(tmp_path, changes=[])
    assert [note.what for note in store.notes if note.symbol == "UNREAD"] == ["unread", "unread"]
    assert left_of(store) == LEFT


def test_a_holding_counts_when_it_was_held_at_the_open_and_is_listed_when_the_replay_can_know(doubts):
    _, store = doubts
    later, latest = (files.named(store, symbol, T(34)) for symbol in ("LATER", "LATEST"))
    (open_, _), (_, close) = printed_on(16, "LATER", DOUBTS), printed_on(15, "LATER", DOUBTS)
    # held at the open of the session: one row, of the shares held then. It moves no count and no cash
    (row,) = bt.unestablished(store, {later: 40}, {T(16): {later: 40}}, T(16))
    assert row == bt.Event(T(16), "LATER", "late", 40, 40, 0.0, close, str(round(open_ / close, 6)))
    # sold the session before, or bought on a later one: not held at that open, and nothing is listed
    assert bt.unestablished(store, {}, {T(15): {later: 40}, T(16): {}}, T(16)) == []
    assert bt.unestablished(store, {later: 40}, {T(16): {}, T(17): {later: 40}}, T(17)) == []

    # LATEST's record came two sessions after its session. Nothing can be listed before it came
    assert bt.unestablished(store, {latest: 7}, {T(18): {latest: 7}}, T(18)) == []
    assert bt.unestablished(store, {}, {T(18): {latest: 7}, T(19): {}}, T(19)) == []
    # on the day it came, the holding of that session's open is listed, sold since or not
    for since in ({}, {latest: 7}, {latest: 3}):
        (row,) = bt.unestablished(store, since, {T(18): {latest: 7}, T(19): since, T(20): since}, T(20))
        assert (row.date, row.symbol, row.kind, row.shares_before, row.shares_after) == (T(20), "LATEST", "late", 7, 7)
        assert (row.cash, row.last_close) == (0.0, printed_on(17, "LATEST", DOUBTS)[1])
    # and one bought after that open is not, though it is held on the day the record came
    assert bt.unestablished(store, {latest: 7}, {T(18): {}, T(19): {latest: 7}, T(20): {latest: 7}}, T(20)) == []

    kinds = [bt.left_kind(what) for what in ("late", "unread", "rise", "count_test", "no_face_value")]
    assert kinds == ["late", "unread", "unresolved:rise", "unresolved:count_test", "unresolved:no_face_value"]


@pytest.mark.parametrize("dates", [EVERY, MONDAYS], ids=["on run dates", "between two runs"])
def test_a_replay_lists_each_holding_held_through_what_no_record_established_and_counts_them(
    doubts, make_settings, tmp_path, dates
):
    _, store = doubts
    tables = replayed(store, make_settings(cut_off_pct=0.9), dates, tmp_path)
    rows = unsettled_rows(tables)
    assert {symbol: (sessions_of([e])[0], e["kind"]) for symbol, e in rows.items()} == LISTED_AS
    for symbol, e in rows.items():
        session = LEFT[symbol][0]
        # the shares held at the close before the session, whatever that morning's run did, and nothing paid
        assert int(e["shares_before"]) == int(e["shares_after"]) == held_of(tables, symbol, session) > 0, symbol
        assert float(e["cash"]) == 0.0
        assert float(e["last_close"]) == printed_on(session - 1, symbol, DOUBTS)[1]
    assert said(tmp_path, *HELD_THROUGH) == [4, 2, 2]  # four unresolved, two late, two unread
    assert "TWICE" in {t["symbol"] for t in tables["trades"]} and "TWICE" not in rows
    # none of them is a change of the account: the count events are of the two actions that were applied
    assert {e["symbol"] for e in tables["events"] if e["kind"] == "count"} == {"TWICE", "BOTH"}
    assert said(tmp_path, "count_changes", "received_fractions", "received_rights", "received_schemes") == [2, 0, 0, 0]

    sold = {(t["symbol"], sessions_of([t])[0]): int(t["qty"]) for t in tables["trades"] if t["side"] == "SELL"}
    if dates is EVERY:
        # FALLS is sold at the open of the session its bonus failed on: it was held at that open, and is counted
        assert sold["FALLS", 13] == int(rows["FALLS"]["shares_before"])
        # LATEST is sold the session after its bonus, and its record comes a session after that: none is held by then
        assert sold["LATEST", 19] == int(rows["LATEST"]["shares_before"]) and sessions_of([rows["LATEST"]]) == [20]


def test_a_holding_bought_on_the_session_itself_is_not_counted(doubts, make_settings, tmp_path):
    _, store = doubts
    tables = replayed(store, make_settings(cut_off_pct=0.9), TRENDS_DAYS[12:], tmp_path)
    bought = {(t["symbol"], sessions_of([t])[0]) for t in tables["trades"] if t["side"] == "BUY"}
    # FAILS is bought on the morning its bonus fails the test: it was not held into that session
    assert ("FAILS", 12) in bought and unsettled_rows(tables).keys() == LEFT.keys() - {"FAILS"}
    assert said(tmp_path, *HELD_THROUGH) == [3, 2, 2]


def test_what_a_cut_store_lists_of_them_is_what_the_whole_store_lists_up_to_its_cut(doubts, make_settings, tmp_path):
    """The cut test of step 5, for the rows that say what no record established."""
    files_dir, whole = doubts
    settings = make_settings(cut_off_pct=0.9)
    cut_dir = tmp_path / "files"
    shutil.copytree(files_dir, cut_dir, ignore=shutil.ignore_patterns("store"))
    seen: set[tuple[str, str, int]] = set()
    for n in range(11, 28):
        cut = trends_store(cut_dir, T(n), changes=[])
        for step in (3, 1) if n in (18, 19, 20) else (3,):
            dates = TRENDS_DAYS[n : FIRST_RUN - 1 : -step][::-1]
            ours = replayed(cut, settings, dates, tmp_path / f"cut-{n}-{step}")
            assert ours == replayed(whole, settings, dates, tmp_path / f"whole-{n}-{step}"), (n, step)
            rows = unsettled_rows(ours)
            seen.update((symbol, e["kind"], sessions_of([e])[0]) for symbol, e in rows.items())
            # LATEST's bonus took effect on session 18 and its record came on session 20: a store that ends
            # before it came lists nothing of it, and neither does the whole store by then
            assert ("LATEST" in rows) == (n >= 20), (n, step)
            assert rows.keys() == {symbol for symbol, (known, _) in LISTED_AS.items() if known <= n}, (n, step)
    assert seen == {(symbol, kind, known) for symbol, (known, kind) in LISTED_AS.items()}


def test_a_holding_a_link_carries_past_an_unresolved_action_of_the_other_company_is_counted(
    make_settings, tmp_path, monkeypatch
):
    """LATEOLD is held and stops; LATENEW's bonus fails its test; then NSE's list makes the two one company.

    An action that was applied stops the replay there. One that was not leaves the count as it is, and the
    replay goes on: it cannot say the count is right, so the holding is counted on the link's session.
    """
    monkeypatch.setitem(TRENDS_RECORDS, 14, [*TRENDS_RECORDS[14], ("LATENEW", 17, "BONUS 1:1")])
    monkeypatch.setitem(TRENDS_RECORDS, 6, [("LATEOLD", 9, "BONUS 1:1")])  # and one of its own, on its last session
    serve_trends(tmp_path / "files")
    store = trends_store(tmp_path / "files")
    failed = sorted((f.symbol, TRENDS_DAYS.index(f.session), f.status) for f in store.factors if "LATE" in f.symbol)
    assert failed == [("LATENEW", 17, "count_test"), ("LATEOLD", 9, "count_test")]
    tables = replayed(store, make_settings(cut_off_pct=0.9), TRENDS_DAYS[FIRST_RUN:24], tmp_path / "out")
    first, old = held_of(tables, "LATEOLD", 9), held_of(tables, "LATEOLD", 21)
    new = held_of(tables, "LATENEW", 17)
    rows = [e for e in tables["events"] if e["kind"].startswith("unresolved")]
    listed = [(sessions_of([e])[0], e["symbol"], e["kind"], int(e["shares_before"])) for e in rows]
    # its own on that session, as any holding's. Then under the new name on the link's session, for the shares
    # of the old symbol, and for nothing that was on or before its own last candle. LATENEW's were not held on 17
    assert first > 0 and old > 0 and new == 0
    assert listed == [(9, "LATEOLD", "unresolved:count_test", first), (21, "LATENEW", "unresolved:count_test", old)]
    assert float(rows[1]["last_close"]) == printed_on(16, "LATENEW")[1] and said(tmp_path / "out", *HELD_THROUGH) == [
        2,
        0,
        0,
    ]
    # the session after the link the holding is the new company's, which traded the day before: nothing more
    company = files.named(store, "LATEOLD", T(9))
    assert len(bt.unestablished(store, {company: old}, {}, T(21))) == 1
    assert bt.unestablished(store, {company: old}, {}, T(22)) == []
    # a replay that holds only the new symbol, bought after that session, has nothing to count
    after = replayed(store, make_settings(cut_off_pct=0.9), TRENDS_DAYS[19:24], tmp_path / "new")
    assert not [e for e in after["events"] if e["kind"].startswith("unresolved")]
    assert "LATENEW" in {row["symbol"] for row in after["portfolio"]}

    # an action on the link's own session is the company's own that morning: listed once, as any holding's is
    monkeypatch.setitem(TRENDS_RECORDS, 14, [("SPLITCO", 17, "FV SPLT FRM RS 10 TO RS 2")])
    monkeypatch.setitem(TRENDS_RECORDS, 18, [("LATENEW", 21, "BONUS 1:1")])
    serve_trends(tmp_path / "on")
    store = trends_store(tmp_path / "on")
    failed = sorted((f.symbol, TRENDS_DAYS.index(f.session), f.status) for f in store.factors if "LATE" in f.symbol)
    assert failed == [("LATENEW", 21, "count_test"), ("LATEOLD", 9, "count_test")]
    company = files.named(store, "LATEOLD", T(9))
    (row,) = bt.unestablished(store, {company: 3}, {T(21): bt.carried(store, {company: 3}, T(21))}, T(21))
    assert (row.symbol, row.kind, row.shares_before) == ("LATENEW", "unresolved:count_test", 3)


def test_a_record_of_a_symbol_a_link_later_joins_to_a_company_is_left_once_on_its_own_session(tmp_path, monkeypatch):
    """LATENEW's bonus goes ex on session 17 and its record first comes on 22, the session after the link."""
    monkeypatch.setitem(TRENDS_RECORDS, 22, [*TRENDS_RECORDS[22], ("LATENEW", 17, "BONUS 1:1")])
    serve_trends(tmp_path / "files")
    store = trends_store(tmp_path / "files")
    old, new = files.named(store, "LATEOLD", T(9)), files.named(store, "LATENEW", T(17))
    assert store.heir(new, T(20)) == new and store.heir(new, T(21)) == old
    # from the link on the older company's own candles are LATENEW's, and the first of them is no session of the
    # record's: the symbol traded from its ex-date on as a company of its own
    (one,) = store.learned(T(22))
    assert (one.company, one.session, one.what, one.close) == (new, T(17), "late", printed_on(16, "LATENEW")[1])
    assert left_of(store) == {"LATENEW": (17, 22, "late")} and left_of(store, 21) == {}
    shutil.copytree(tmp_path / "files", tmp_path / "cut", ignore=shutil.ignore_patterns("store"))
    assert left_of(trends_store(tmp_path / "cut", T(21)), 21) == {}  # as a store says that ends before it came
    assert left_of(trends_store(tmp_path / "cut", T(22)), 22) == {"LATENEW": (17, 22, "late")}
    # a holding of LATENEW at that open is listed on the day the record came, under the company it then was
    (row,) = bt.unestablished(store, {}, {T(17): {new: 4}}, T(22))
    assert (row.symbol, row.kind, row.shares_before, row.last_close) == ("LATENEW", "late", 4, one.close)
    # not listed, and it should be: a holding of the old symbol that the link carried past that session. On
    # the link's session the record had not come, and when it comes the holding is the new company's
    opens = {T(n): bt.carried(store, {old: 3}, T(n)) for n in range(10, 23)}
    assert [bt.unestablished(store, {old: 3}, opens, T(n)) for n in (21, 22)] == [[], []]


def test_new_shares_sold_within_seven_sessions_are_counted_by_what_went_beyond_the_old_count():
    """ "And that new shares can be sold at once. They cannot." The seventh session is counted and the eighth is not."""
    fresh = bt.NewShares()
    fresh.raised(10, 1, 100)  # a bonus of 1:1 at the open of session 10: a hundred shares are two hundred
    fresh.traded(10, 1, "SELL", 60, 50.0)  # sixty of the hundred held before it
    assert fresh.sold == []
    fresh.traded(12, 1, "SELL", 80, 55.0)  # forty are left of them: the other forty are new shares
    assert fresh.sold == [40 * 55.0]
    fresh.traded(14, 1, "SELL", 10, 60.0)  # and now every share sold is one
    assert fresh.sold == [2200.0, 600.0]
    fresh.traded(14, 2, "SELL", 500, 60.0)  # a company whose count no action raised
    assert fresh.sold == [2200.0, 600.0]

    # what was bought since can be delivered as well
    bought = bt.NewShares()
    bought.raised(10, 2, 100)
    bought.traded(10, 2, "BUY", 30, 50.0)
    bought.traded(15, 2, "SELL", 130, 50.0)
    assert bought.sold == []
    bought.traded(15, 2, "SELL", 1, 50.0)
    assert bought.sold == [50.0]

    for session, counted in ((10, True), (17, True), (18, False), (25, False)):
        late = bt.NewShares()
        late.raised(10, 3, 100)
        late.traded(session, 3, "SELL", 101, 10.0)  # one share more than was held before
        assert late.sold == ([10.0] if counted else []), session
        late.traded(session, 3, "SELL", 100, 10.0)
        assert late.sold == ([10.0, 1000.0] if counted else []), session
    assert bt.NEW_SHARES_WITHIN == 7 and bt.NewShares().within == 7

    # a sale of the whole old count is no more than could be delivered, and a later action starts again
    again = bt.NewShares()
    again.raised(10, 4, 100)
    again.traded(11, 4, "SELL", 100, 10.0)
    again.raised(12, 4, 100)
    again.traded(13, 4, "SELL", 100, 10.0)
    assert again.sold == []


def test_a_count_that_a_split_or_a_bonus_raised_is_new_shares_and_a_consolidation_is_not(trends):
    _, store = trends
    splitco, dearco, away, steady = (
        files.named(store, name, T(34)) for name in ("SPLITCO", "DEARCO", "AWAY", "STEADY")
    )
    held = {splitco: 10, dearco: 25, away: 9, steady: 5}

    def raised(session: int) -> dict[int, int]:
        now, _ = bt.opened(store, held, T(session))
        return bt.new_shares(bt.carried(store, held, T(session)), now)

    assert raised(17) == {splitco: 10}  # one share made five
    assert raised(23) == {}  # ten made one
    assert raised(24) == {} and raised(27) == {away: 9}  # a bonus that waits for its company to trade again
    assert raised(20) == {}  # a rights issue raises no count


def test_an_open_that_raises_a_count_starts_the_seven_sessions_from_its_own_number(trends):
    _, store = trends
    splitco = files.named(store, "SPLITCO", T(34))
    number = {day: n for n, day in enumerate(TRENDS_DAYS)}
    for last, counted in ((24, [4000.0]), (25, [])):  # the seventh session after the split's, and the eighth
        fresh, opens = bt.NewShares(), {}
        now, _ = bt.opened(store, {splitco: 10}, T(17))
        assert bt.counted_at_open(store, {splitco: 10}, now, T(17), opens, fresh, number) == []
        assert opens == {T(17): {splitco: 10}} and now == {splitco: 50}  # opened with the old count, and made five
        fresh.traded(number[T(last)], splitco, "SELL", 50, 100.0)
        assert fresh.sold == counted
    quiet = bt.NewShares()  # an open that raises nothing starts nothing
    assert bt.counted_at_open(store, {splitco: 50}, {splitco: 50}, T(18), {}, quiet, number) == []
    quiet.traded(18, splitco, "SELL", 50, 100.0)
    assert quiet.sold == []


def test_the_summary_counts_a_sale_of_more_than_the_old_count_within_seven_sessions_of_a_bonus(
    trends, make_settings, tmp_path
):
    """The plan's test of step 6's fourth part."""
    _, store = trends
    settings = make_settings(cut_off_pct=0.9)
    # AWAY's bonus of 2:3 takes effect on session 27, a Wednesday, and that morning's run sells all of it
    tables = replayed(store, settings, WEDNESDAYS, tmp_path / "wed")
    (bonus,) = [e for e in tables["events"] if (e["symbol"], e["kind"]) == ("AWAY", "count")]
    (sale,) = [t for t in tables["trades"] if (t["symbol"], t["side"], sessions_of([t])) == ("AWAY", "SELL", [27])]
    beyond = int(sale["qty"]) - int(bonus["shares_before"])
    assert sessions_of([bonus]) == [27] and int(sale["qty"]) == int(bonus["shares_after"]) and beyond > 0
    assert said(tmp_path / "wed", *TOO_SOON) == [1, pytest.approx(beyond * float(sale["price"]), abs=0.005)]
    # SPLITCO split on a Wednesday too, and that morning's run sold fewer than were held before it
    (split,) = [e for e in tables["events"] if (e["symbol"], e["kind"]) == ("SPLITCO", "count")]
    (part,) = [t for t in tables["trades"] if (t["symbol"], t["side"], sessions_of([t])) == ("SPLITCO", "SELL", [17])]
    assert sessions_of([split]) == [17] and 0 < int(part["qty"]) < int(split["shares_before"])

    # on Mondays the rules sell some of SPLITCO three sessions after the split, and of AWAY three after its bonus:
    # each time fewer than were held before it
    tables = replayed(store, settings, MONDAYS, tmp_path / "mon")
    old = {e["symbol"]: int(e["shares_before"]) for e in tables["events"] if e["kind"] == "count"}
    sales = {(t["symbol"], sessions_of([t])[0]): int(t["qty"]) for t in tables["trades"] if t["side"] == "SELL"}
    assert 0 < sales["SPLITCO", 20] < old["SPLITCO"] and 0 < sales["AWAY", 30] < old["AWAY"]
    assert said(tmp_path / "mon", *TOO_SOON) == [0, 0.0]


# ── the command over a store ─────────────────────────────────────────────────

SETS = [arg for name, value in SHORT.items() for arg in ("--set", f"{name}={value}")]  # the short windows, as options
WEDNESDAYS = [T(n) for n in (7, 12, 17, 22, 27, 32)]  # the run dates from the first the regime can be judged on
TABLES = ("trades.csv", "refusals.csv", "equity_daily.csv", "equity.csv", "weekly.csv")
EARLY = date(2021, 8, 2)  # further before the first run date than the widest window a run date reads
MADE_FROM = ("source", "store", "store_to", "scheme_fall", "gaps")
OF_STOPPED = ("stopped_recovery", "write_down_after", "write_off_after")


@pytest.fixture
def command(monkeypatch, make_settings, tmp_path):
    """``run(files_dir, *options)``: the ``run`` command over the store under a directory; its status and settings.

    Wednesdays over the whole fixture unless the options say otherwise. The Kite cache it would read does not exist.
    """

    def no_cache(*args, **kwargs):
        raise AssertionError("a replay of a store reads nothing of the Kite cache")

    def run(files_dir: Path, *options: str, source: str = "nse", **settings):
        made = make_settings(
            cut_off_pct=0.9, nse_files_dir=files_dir, trading_weekday=2, cache_dir=tmp_path / "no-cache", **settings
        )
        monkeypatch.setattr(bt.Settings, "from_env", classmethod(lambda cls: made))
        monkeypatch.setattr(bt, "configure_logging", lambda level: None)
        if source == "nse":
            monkeypatch.setattr(bt, "load_cache", no_cache)
        span = [] if "--from" in options else ["--from", T(0).isoformat(), "--to", T(34).isoformat()]
        asked = ["run", "--source", source, *span, "--cash", "1000000", *SETS, *options]
        return bt.main(asked), made

    return run


def result(settings, label: str, dates: list[date] = WEDNESDAYS) -> Path:
    return bt.backtests_dir(settings) / f"{dates[0]}_{dates[-1]}-{label}"


def summary_of(settings, label: str, dates: list[date] = WEDNESDAYS) -> dict:
    return json.loads((result(settings, label, dates) / "summary.json").read_text())


def test_the_command_replays_a_store_as_the_harness_does_and_reads_nothing_of_the_cache(
    trends, command, tmp_path, caplog, capsys
):
    """``run --source nse`` is the replay the tests above are of: the same files for the same run dates."""
    files_dir, store = trends
    with caplog.at_level(logging.WARNING, logger="stocks_on_the_move.backtest"):
        status, settings = command(files_dir, "--label", "cmd")
    assert status == 0
    out = result(settings, "cmd")
    assert [p.name for p in bt.backtests_dir(settings).iterdir()] == [out.name]

    # the first run date is the first the store's own index can judge the regime on, not the day asked for
    assert f"The store starts {T(0)}" in caplog.text and f"starting at {T(5)}, not {T(0)}" in caplog.text
    direct = replayed(store, settings, WEDNESDAYS, tmp_path / "direct")
    assert direct["trades"] and direct["refusals"]
    for name in TABLES:
        assert (out / name).read_bytes() == (tmp_path / "direct" / name).read_bytes(), name
    assert (out / "state" / "portfolio.csv").read_bytes() == (tmp_path / "direct/state/portfolio.csv").read_bytes()

    summary = json.loads((out / "summary.json").read_text())
    assert {name: summary[name] for name in MADE_FROM} == {
        "source": "nse",
        "store": store.name,
        "store_to": T(34).isoformat(),
        "scheme_fall": 10.0,
        "gaps": 0,
    }
    assert "gap_days" not in summary and (summary["weekday"], summary["weeks"]) == ("wed", 6)
    params = json.loads((out / "params.json").read_text())
    assert params["source"] == "nse" and params["params"]["regime_ma_period"] == 5  # ``--set`` reaches a store's replay
    assert not Path(settings.cache_dir).exists()  # nothing was asked of the cache, and nothing made there
    printed = capsys.readouterr().out
    assert printed.startswith("Rests on assumptions: NSE's daily files") and summary["note"] in printed  # it leads


def test_each_weekday_replays_the_one_store_and_the_combined_summary_says_what_it_was_made_from(
    trends, command, monkeypatch, capsys
):
    files_dir, store = trends
    opened = []
    monkeypatch.setattr(bt, "open_store", lambda *args: opened.append(args) or store)
    status, settings = command(files_dir, "--label", "two", "--weekdays", "0,2", "--benchmark", "NIFTY 50")
    assert status == 0 and len(opened) == 1  # one store for both, opened once

    mondays = [T(n) for n in (5, 10, 15, 20, 25, 30)]
    combined = json.loads((result(settings, "two", [mondays[0], WEDNESDAYS[-1]]) / "summary.json").read_text())
    each = [summary_of(settings, "two-mon", mondays), summary_of(settings, "two-wed")]
    for summary in (*each, combined):
        assert [summary[name] for name in MADE_FROM] == ["nse", store.name, T(34).isoformat(), 10.0, 0]
        assert [summary[name] for name in OF_STOPPED] == [0.5, 60, 250]
    assert (combined["weekday"], combined["replays"]) == ("mon,wed", 2)
    assert combined["note"].startswith(each[0]["note"]) and each[0]["note"].startswith(bt.STORE_NOTE)
    assert all(not isinstance(value, (dict, list)) for value in combined.values())
    # the store's own index is the one benchmark a replay of it can have
    assert {"benchmark_nifty_50_cagr", "benchmark_nifty_50_max_drawdown_daily"} <= each[1].keys()

    capsys.readouterr()
    assert bt.main(["compare", "two", "two-wed"]) == 0
    printed = capsys.readouterr().out
    lines = printed.splitlines()
    assert lines[0].startswith("two: Rests on assumptions") and lines[1].startswith("two-wed: Rests on assumptions")
    assert bt.SUMMARY_NOTE not in printed and "Not made the same way" not in printed  # neither is of the cache
    rows = {line.split()[0]: line.split()[1:] for line in lines[2:] if line and not line.startswith(" ")}
    assert rows["source"] == ["nse", "nse"] and rows["store"] == [store.name[:12]] * 2
    assert rows["store_to"] == [T(34).isoformat()] * 2 and rows["scheme_fall"] == ["10.0000"] * 2
    assert rows["gaps"] == ["0", "0"] and rows["weekday"] == ["mon,wed", "wed"]


# ── a result of the other source is not written over (ADR-039) ───────────────

COMMAND_MONDAYS = [T(n) for n in (5, 10, 15, 20, 25, 30)]  # the run dates of ``--weekdays 0`` over the whole fixture


def files_of(out: Path) -> dict[str, bytes]:
    return {str(p.relative_to(out)): p.read_bytes() for p in sorted(out.rglob("*")) if p.is_file()}


def planted(out: Path, summary: dict | str | bytes) -> dict[str, bytes]:
    """A result's directory as another replay left it, under this summary; every file of it, byte for byte."""
    (out / "state").mkdir(parents=True)
    said = json.dumps(summary) if isinstance(summary, dict) else summary
    (out / "summary.json").write_bytes(said if isinstance(said, bytes) else said.encode())
    (out / "trades.csv").write_text("the other replay's trades\n")
    (out / "state" / "trades_ledger.csv").write_text("the other replay's ledger\n")
    return files_of(out)


@pytest.mark.parametrize("theirs", [{"label": "taken", "source": "kite"}, {"label": "taken", "cagr": 0.1}])
def test_a_replay_of_a_store_does_not_write_over_a_result_of_the_cache(trends, command, make_settings, caplog, theirs):
    """A result's directory is named by its dates and its label alone. A summary that names no source is the cache's."""
    files_dir, _ = trends
    out = result(make_settings(), "taken")
    before = planted(out, theirs)

    with caplog.at_level(logging.ERROR, logger="stocks_on_the_move.backtest"):
        status, settings = command(files_dir, "--label", "taken")
    assert status == 1 and files_of(out) == before  # the other's files are as they were, those of its state too
    assert [p.name for p in bt.backtests_dir(settings).iterdir()] == [out.name]
    assert f"A result of the Kite cache is already in {out}. " in caplog.text
    assert "This replay is of a store of NSE's daily files and would replace it" in caplog.text
    assert "Nothing is written. Pass another --label" in caplog.text

    # another label names another directory, and so do other dates: both go ahead
    assert command(files_dir, "--label", "free")[0] == 0
    later = ["--from", T(20).isoformat(), "--to", T(34).isoformat()]
    assert command(files_dir, "--label", "taken", *later)[0] == 0
    assert summary_of(settings, "free")["source"] == summary_of(settings, "taken", WEDNESDAYS[3:])["source"] == "nse"
    assert files_of(out) == before


def test_a_replay_of_a_store_replaces_a_result_of_a_store_as_it_always_has(trends, command, make_settings):
    files_dir, store = trends
    out = result(make_settings(), "again")
    planted(out, {"label": "stale", "source": "nse", "store": "the digest of another store"})

    status, settings = command(files_dir, "--label", "again")
    assert status == 0
    summary = summary_of(settings, "again")
    assert (summary["label"], summary["source"], summary["store"]) == ("again", "nse", store.name)
    assert (out / "trades.csv").read_text() != "the other replay's trades\n"

    # a directory with no summary holds no result: what a replay that stopped left in it is no one's to keep
    (out / "summary.json").unlink()
    (out / "trades.csv").write_text("left by a replay that stopped\n")
    assert command(files_dir, "--label", "again")[0] == 0 and summary_of(settings, "again")["label"] == "again"


@pytest.mark.parametrize("unread", ["{not json", "[]", '"words"', b"\xff\xfe\x00"])
def test_a_summary_that_does_not_read_stops_the_command_since_it_may_be_the_other_sources(
    trends, command, make_settings, caplog, unread
):
    files_dir, _ = trends
    out = result(make_settings(), "odd")
    before = planted(out, unread)
    with caplog.at_level(logging.ERROR, logger="stocks_on_the_move.backtest"):
        status, _ = command(files_dir, "--label", "odd")
    assert status == 1 and files_of(out) == before
    assert f"{out / 'summary.json'} does not read as a summary" in caplog.text
    assert "nothing is written. Move that directory away, or pass another --label" in caplog.text


@pytest.mark.parametrize(
    ("label", "dates"),
    [("two-wed", WEDNESDAYS), ("two", [COMMAND_MONDAYS[0], WEDNESDAYS[-1]])],
    ids=["the last weekday's", "the combined summary's"],
)
def test_every_directory_of_a_command_by_weekday_is_looked_at_before_one_is_written(
    trends, command, make_settings, caplog, label, dates
):
    """Monday's replay comes first, and its directory is free: it is not begun when a later one is taken."""
    files_dir, _ = trends
    out = result(make_settings(), label, dates)
    before = planted(out, {"label": label, "source": "kite"})
    with caplog.at_level(logging.ERROR, logger="stocks_on_the_move.backtest"):
        status, settings = command(files_dir, "--label", "two", "--weekdays", "0,2")
    assert status == 1 and files_of(out) == before
    assert [p.name for p in bt.backtests_dir(settings).iterdir()] == [out.name]
    assert f"A result of the Kite cache is already in {out}. " in caplog.text


def test_the_refusal_names_each_directory_that_is_taken(trends, command, make_settings, caplog):
    files_dir, _ = trends
    combined = [COMMAND_MONDAYS[0], WEDNESDAYS[-1]]
    taken = [result(make_settings(), "two-mon", COMMAND_MONDAYS), result(make_settings(), "two", combined)]
    for out in taken:
        planted(out, {"source": "kite"})
    with caplog.at_level(logging.ERROR, logger="stocks_on_the_move.backtest"):
        status, settings = command(files_dir, "--label", "two", "--weekdays", "0,2")
    assert status == 1 and f"is already in {taken[0]}, {taken[1]}. " in caplog.text
    assert sorted(p.name for p in bt.backtests_dir(settings).iterdir()) == sorted(out.name for out in taken)


def test_a_range_with_a_day_that_is_neither_a_session_nor_a_holiday_is_refused_unless_told_to_go_ahead(
    trends, command, make_settings, tmp_path, caplog
):
    """ADR-039, "One calendar, and a refusal": the replay's own range, warm-up included, and no day outside it."""
    _, whole = trends
    dates = WEDNESDAYS
    span = ["--from", T(0).isoformat(), "--to", T(32).isoformat()]

    # a day long before the warm-up and a day after the last run date: neither is in the range, and neither stops it
    outside = tmp_path / "outside"
    serve_trends(outside, early=EARLY, no_bundle={33})
    store = trends_store(outside, start=EARLY, allow_gaps=True)
    assert store.gaps(store.last) == [EARLY, T(33)] and store.first == EARLY
    status, settings = command(outside, *span, "--label", "whole")
    assert status == 0
    summary = summary_of(settings, "whole")
    assert summary["gaps"] == 0 and "gap_days" not in summary and summary["store"] != whole.name
    direct = replayed(whole, settings, dates, tmp_path / "direct")  # and it replays as the store with every day does
    assert direct["trades"]
    for name in TABLES:
        assert (result(settings, "whole") / name).read_bytes() == (tmp_path / "direct" / name).read_bytes(), name

    # a day in the warm-up of the first run date and days between two run dates: all are in it
    inside = tmp_path / "inside"
    serve_trends(inside, early=EARLY, no_bundle={3, 20, 31, 33})
    store = trends_store(inside, start=EARLY, allow_gaps=True)
    with caplog.at_level(logging.ERROR, logger="stocks_on_the_move.backtest"):
        status, settings = command(inside, *span, "--label", "holed", runs_dir=tmp_path / "holed")
    assert status == 1 and not Path(settings.runs_dir).exists()  # refused before anything is written
    since, _ = window(5 + 60, T(6))  # the regime's window is the widest a run date reads: 65 candles, 140 days
    assert EARLY < since == date(2021, 8, 24)
    assert f"3 days from {since} to {T(32)} that are neither a session nor a holiday: " in caplog.text
    assert f"holiday: {T(3)}, {T(20)}, {T(31)}. `nse_history fetch` asks for them again" in caplog.text
    assert EARLY.isoformat() not in caplog.text and T(33).isoformat() not in caplog.text
    assert "--allow-gaps replays over them" in caplog.text

    status, settings = command(inside, *span, "--label", "holed", "--allow-gaps", runs_dir=tmp_path / "holed")
    assert status == 0
    summary = summary_of(settings, "holed")  # the Wednesdays all: none of the three is one
    assert (summary["gaps"], summary["gap_days"]) == (3, f"{T(3)}, {T(20)}, {T(31)}")
    marked = [row["date"] for row in read_table(result(settings, "holed") / "equity_daily.csv")]
    assert T(20).isoformat() not in marked and T(21).isoformat() in marked  # no session, so no mark of it

    # each weekday's range is its own, and their combined summary names every day that was a gap in any
    status, settings = command(
        inside, *span, "--label", "each", "--weekdays", "0,2", "--allow-gaps", runs_dir=tmp_path / "each"
    )
    assert status == 0
    # a session fewer before it, so the regime is first judged a day later; the Monday with none is run on the Tuesday
    mondays = [T(n) for n in (10, 15, 21, 25, 30)]
    monday, wednesday = summary_of(settings, "each-mon", mondays), summary_of(settings, "each-wed")
    assert (monday["gaps"], monday["gap_days"]) == (2, f"{T(3)}, {T(20)}")  # its last run date is before the third
    assert (wednesday["gaps"], wednesday["gap_days"]) == (3, f"{T(3)}, {T(20)}, {T(31)}")
    combined = summary_of(settings, "each", [dates[0], dates[-1]])
    assert (combined["gaps"], combined["gap_days"]) == (3, f"{T(3)}, {T(20)}, {T(31)}")

    # the replay itself refuses, whoever assembles it
    params = dataclasses.replace(StrategyParams.from_settings(settings), **SHORT)
    made = bt.over_store(store, settings, params, dates, "direct", cash=1_000_000.0)
    with pytest.raises(ValueError, match="neither a session nor a holiday"):
        bt.simulate(made, tmp_path / "refused")
    assert not (tmp_path / "refused").exists()
    assert bt.gaps_in(dataclasses.replace(made, allow_gaps=True)) == [T(3), T(20), T(31)]
    assert bt.gaps_in(dataclasses.replace(made, allow_gaps=True, dates=dates[:2])) == [T(3)]  # to its last run date
    assert dataclasses.replace(made, allow_gaps=True).allow_gaps and not made.allow_gaps  # refused unless asked

    # more days than a line can name: the first twenty, and how many more
    many = tmp_path / "many"
    serve_trends(many, no_bundle=set(range(8, 30)))
    trends_store(many, allow_gaps=True)
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="stocks_on_the_move.backtest"):
        status, settings = command(many, *span, "--label", "many", runs_dir=tmp_path / "many-runs")
    assert status == 1 and f"22 days from {since} to {T(32)}" in caplog.text
    assert f"{T(8)}, {T(9)}, " in caplog.text and f", {T(27)} and 2 more. `nse_history fetch`" in caplog.text
    assert T(28).isoformat() not in caplog.text


def test_the_scheme_fall_is_the_stores_and_both_options_are_refused_over_the_cache(trends, command, caplog):
    files_dir, _ = trends
    one = ["--from", T(7).isoformat(), "--to", T(7).isoformat()]

    for asked, read_with in (("3", 3.0), ("off", "off"), ("0", 0.0)):
        status, settings = command(files_dir, *one, "--label", f"fall-{asked}", "--scheme-fall", asked)
        assert status == 0
        assert summary_of(settings, f"fall-{asked}", [T(7)])["scheme_fall"] == read_with
    # the other options of a replay reach one of a store as they reach one of the cache
    old = ["--fill", "close", "--locked", "fill", "--slippage", "flat"]
    status, settings = command(files_dir, *one, "--label", "old", *old)
    summary = summary_of(settings, "old", [T(7)])
    assert status == 0 and (summary["fill"], summary["locked"], summary["slippage"]) == ("close", "fill", "flat")
    assert (summary["source"], summary["scheme_fall"]) == ("nse", 10.0)
    for bad in ("100", "-1", "ten", "nan", ""):
        with pytest.raises(SystemExit):
            command(files_dir, *one, "--label", "bad", "--scheme-fall", bad)

    for option in (["--scheme-fall", "3"], ["--scheme-fall", "off"], ["--allow-gaps"]):
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="stocks_on_the_move.backtest"):
            status, settings = command(files_dir, *one, "--label", "kite", *option, source="kite")
        assert status == 1 and "are of --source nse" in caplog.text
        assert not result(settings, "kite", [T(7)]).exists()


def test_the_options_of_a_stopped_share_reach_a_replay_of_a_store_and_are_refused_over_the_cache(
    trends, command, caplog
):
    files_dir, _ = trends
    soon = ["--stopped-recovery", "0.25", "--write-down-after", "3", "--write-off-after", "7"]
    status, settings = command(files_dir, "--label", "soon", *soon)
    assert status == 0 and [summary_of(settings, "soon")[name] for name in OF_STOPPED] == [0.25, 3, 7]
    closures = read_table(result(settings, "soon") / "closures.csv")
    # on Wednesdays: both stop while they are held, and each is written off between two runs
    assert [(sessions_of([row]), row["symbol"], row["kind"]) for row in closures] == [
        ([12], "LATEOLD", "write_down"),
        ([16], "LATEOLD", "write_off"),
        ([22], "AWAY", "write_down"),
        ([26], "AWAY", "write_off"),
    ]
    assert all(float(row["price"]) == pytest.approx(0.25 * float(row["last_close"])) for row in closures)
    assert summary_of(settings, "soon")["write_offs"] == 2

    # unless they are given, a share is written down to half after 60 sessions and off after 250; each alone
    # moves only itself
    one = ["--from", T(7).isoformat(), "--to", T(7).isoformat()]
    for options, read_with in (
        ([], [0.5, 60, 250]),
        (["--stopped-recovery", "0"], [0.0, 60, 250]),
        (["--stopped-recovery", "1"], [1.0, 60, 250]),
        (["--write-down-after", "125"], [0.5, 125, 250]),
        (["--write-off-after", "500"], [0.5, 60, 500]),
        (["--write-down-after", "125", "--write-off-after", "500"], [0.5, 125, 500]),
    ):
        status, settings = command(files_dir, *one, "--label", "plain", *options)
        assert status == 0 and [summary_of(settings, "plain", [T(7)])[name] for name in OF_STOPPED] == read_with
        assert read_table(result(settings, "plain", [T(7)]) / "closures.csv") == []

    # what cannot be is refused before anything is written
    for options in (
        ["--stopped-recovery", "1.5"],
        ["--stopped-recovery", "-0.1"],
        ["--stopped-recovery", "nan"],
        ["--write-down-after", "0"],
        ["--write-down-after", "250"],
        ["--write-off-after", "60"],
        ["--write-down-after", "7", "--write-off-after", "7"],
    ):
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="stocks_on_the_move.backtest"):
            status, settings = command(files_dir, *one, "--label", "bad", *options)
        assert status == 1 and "a stopped holding" in caplog.text, options
        assert not result(settings, "bad", [T(7)]).exists()
    for option, bad in (("--stopped-recovery", "half"), ("--write-down-after", "2.5"), ("--write-off-after", "")):
        with pytest.raises(SystemExit):
            command(files_dir, *one, "--label", "bad", option, bad)

    # and each is of a store alone: the cache holds no company that stopped trading
    for option in (["--stopped-recovery", "0.5"], ["--write-down-after", "60"], ["--write-off-after", "250"]):
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="stocks_on_the_move.backtest"):
            status, settings = command(files_dir, *one, "--label", "kite", *option, source="kite")
        assert status == 1 and "--stopped-recovery, --write-down-after and --write-off-after are of --source nse" in (
            caplog.text
        )
        assert not result(settings, "kite", [T(7)]).exists()


def test_the_command_says_what_stops_it_before_it_writes_anything(trends, command, tmp_path, caplog):
    files_dir, _ = trends
    one = ["--from", T(7).isoformat(), "--to", T(7).isoformat(), "--label", "x"]

    def refused(*options: str, files_dir: Path = files_dir, **settings) -> str:
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="stocks_on_the_move.backtest"):
            status, made = command(files_dir, *one, *options, **settings)
        assert status == 1 and not Path(made.runs_dir).exists()
        return caplog.text

    assert "holds no store: run `python -m stocks_on_the_move.nse_history build` first" in refused(
        files_dir=tmp_path / "nothing"
    )
    # a store of another builder, or one whose file is not the manifest's: the reader's own words
    other = tmp_path / "other"
    shutil.copytree(files_dir / "store", other / "store")
    manifest = json.loads((other / "store" / "manifest.json").read_text())
    (other / "store" / "manifest.json").write_text(json.dumps({**manifest, "builder": nh.BUILDER_VERSION + 1}))
    assert "build again" in refused(files_dir=other)
    # the store holds one index, and the regime of its replay is judged on that one
    assert "holds the NIFTY 50 and no other index: INDEX_SYMBOL is 'NIFTY 500'" in refused(index_symbol="NIFTY 500")
    said = refused("--benchmark", "NIFTY MIDCAP 150")
    assert "the store holds no candle of the benchmark 'NIFTY MIDCAP 150'" in said and "holds one index" in said
    assert "warm" not in said  # nothing of the cache is the way to it
    assert "buy nothing: pass --cash" in refused("--cash", "0")
    said = refused("--from", T(0).isoformat(), "--to", T(6).isoformat())
    assert f"no run dates between {T(5)} and {T(6)}" in said and f"the store's sessions are {T(0)} to {T(34)}" in said
    assert "the regime needs 40" in refused("--set", "regime_ma_period=40")


def test_a_store_that_ends_on_a_holiday_is_named_with_the_last_session_it_holds(trends, command, tmp_path):
    files_dir, whole = trends
    cut_dir = tmp_path / "files"
    shutil.copytree(files_dir, cut_dir, ignore=shutil.ignore_patterns("store"))
    sunday = T(29) + timedelta(days=2)
    cut = trends_store(cut_dir, sunday)
    assert cut.last == sunday and cut.sessions(sunday)[-1] == T(29)

    status, settings = command(cut_dir, "--label", "cut")
    assert status == 0
    summary = summary_of(settings, "cut", WEDNESDAYS[:-1])  # as far as the store lets it
    assert (summary["store"], summary["store_to"], summary["to"]) == (cut.name, T(29).isoformat(), T(27).isoformat())
    assert cut.name != whole.name


def test_a_candle_file_that_is_not_the_manifests_stops_the_replay_and_no_result_is_written(
    trends, command, tmp_path, caplog
):
    files_dir, store = trends
    changed = tmp_path / "changed"
    shutil.copytree(files_dir / "store", changed / "store")
    steady = files.named(store, "STEADY", T(34))
    with (changed / "store" / "candles" / f"{steady}.csv").open("a") as f:
        f.write("\n")

    with caplog.at_level(logging.ERROR, logger="stocks_on_the_move.backtest"):
        status, settings = command(changed, "--label", "changed")
    assert status == 1 and "changed: stopped, and no result is written" in caplog.text and "build again" in caplog.text
    assert not (result(settings, "changed") / "summary.json").exists()


def test_both_comparisons_say_what_a_summary_was_made_from_and_read_one_that_does_not_say_as_the_cache():
    made = {"fill": "open", "locked": "refuse", "slippage": "tiered", "slippage_scale": 1.0, "charges": "flat"}
    said = {**made, "weekday": "wed", "measured_from": "starting_cash", "from": "2022-01-12", "to": "2022-02-16"}
    kite = {**said, "label": "kite", "weeks": 6, "cagr": 0.1, "note": bt.summary_note(bt.DEFAULT_CONVENTIONS)}
    nse = {
        **said,
        "label": "nse",
        "weeks": 6,
        "cagr": 0.2,
        "note": bt.summary_note(bt.DEFAULT_CONVENTIONS, caveat=bt.STORE_NOTE),
        "source": "nse",
        "store": "b750fa22c18c" + "0" * 52,
        "store_to": "2022-02-18",
        "scheme_fall": 10.0,
        "stopped_recovery": 0.5,
        "write_down_after": 60,
        "write_off_after": 250,
        "gaps": 0,
        "refused_no_cash": 2,
        "refused_unsettled": 1,
        "count_changes": 4,
        "received_fractions": 94390.84,
        "received_rights": 3979.41,
        "received_schemes": 41303.04,
        "received_recoveries": 48361.26,
        "write_downs": 3,
        "write_downs_ended": 1,
        "write_offs": 2,
        "written_off": 96722.52,
        "written_down_at_end": 1,
        "written_down_at_end_value": 1250.0,
        "held_through_unresolved": 5,
        "held_through_late": 1,
        "held_through_unread": 2,
        "sold_before_credit": 3,
        "sold_before_credit_value": 35582.02,
    }
    old = {"label": "old", "from": "2021-01-06", "to": "2026-09-09", "weeks": 296, "cagr": 0.21}  # before ADR-038

    # a summary written after ADR-038 and before this one names no source: it is of the cache, and says how it was made
    assert bt.made_how(kite)["source"] == bt.made_how(old)["source"] == "kite"
    assert bt.made_differently([kite, {**kite, "source": "kite"}]) == []
    assert bt.made_differently([kite, nse]) == ["source", "store", "scheme_fall", *OF_STOPPED]
    line = bt.differently_line([kite, nse])
    assert line is not None and "before ADR-038" not in line
    assert "differ in source, store, scheme_fall, stopped_recovery, write_down_after, write_off_after." in line
    line = bt.differently_line([old, nse])
    assert line is not None and "measured_from, source" in line and "before ADR-038" in line
    # two replays of stores are made alike when the store and the scheme fall are the same
    assert bt.differently_line([nse, {**nse, "label": "again", "store_to": "2022-02-17", "gaps": 3}]) is None
    assert bt.made_differently([nse, {**nse, "store": "f" * 64}]) == ["store"]
    assert bt.made_differently([nse, {**nse, "scheme_fall": "off"}]) == ["scheme_fall"]
    assert bt.made_differently([nse, {**nse, "scheme_fall": 3.0}]) == ["scheme_fall"]
    # nor when a share that stopped was written down to another part of its last close, or after other sessions
    assert bt.made_differently([nse, {**nse, "stopped_recovery": 0.0}]) == ["stopped_recovery"]
    assert bt.made_differently([nse, {**nse, "stopped_recovery": 1.0}]) == ["stopped_recovery"]
    slower = {**nse, "write_down_after": 125, "write_off_after": 500}
    assert bt.made_differently([nse, slower]) == ["write_down_after", "write_off_after"]
    # a summary of a store written before a stopped share was written down says none of the three: it was
    # made otherwise, with the share at its last close for good
    before = {name: value for name, value in nse.items() if name not in OF_STOPPED}
    assert bt.made_differently([nse, before]) == list(OF_STOPPED)
    assert bt.made_differently([before, {**before, "label": "again"}]) == []

    rows = {r.split()[0]: r.split()[1:] for r in bt.compare_table([kite, nse]).splitlines()[1:]}
    assert rows["source"] == ["kite", "nse"] and rows["store"] == ["-", "b750fa22c18c"]
    assert rows["store_to"] == ["-", "2022-02-18"] and rows["scheme_fall"] == ["-", "10.0000"]
    assert rows["gaps"] == ["-", "0"] and list(rows).index("source") < list(rows).index("cagr")
    assert rows["stopped_recovery"] == ["-", "0.5000"]
    assert rows["write_down_after"] == ["-", "60"] and rows["write_off_after"] == ["-", "250"]
    made_from = [list(rows).index(name) for name in ("source", "store", "scheme_fall", *OF_STOPPED, "gaps", "cagr")]
    assert made_from == sorted(made_from)
    # what the walk between two runs did to the store's account, after the orders that were refused
    assert rows["refused_unsettled"] == ["-", "1"] and rows["count_changes"] == ["-", "4"]
    assert rows["received_fractions"] == ["-", "94390.8400"]
    assert rows["received_rights"] == ["-", "3979.4100"] and rows["received_schemes"] == ["-", "41303.0400"]
    # and what the close of a session booked for a share that had stopped
    assert rows["received_recoveries"] == ["-", "48361.2600"] and rows["written_off"] == ["-", "96722.5200"]
    assert (rows["write_downs"], rows["write_downs_ended"], rows["write_offs"]) == (["-", "3"], ["-", "1"], ["-", "2"])
    assert rows["written_down_at_end"] == ["-", "1"] and rows["written_down_at_end_value"] == ["-", "1250.0000"]
    # and what the summary counts of the holdings no record settled, and of the new shares sold too soon
    assert [rows[name] for name in HELD_THROUGH] == [["-", "5"], ["-", "1"], ["-", "2"]]
    assert [rows[name] for name in TOO_SOON] == [["-", "3"], ["-", "35582.0200"]]
    account = ("refused_no_cash", "refused_unsettled", "count_changes", "received_fractions")
    account += ("received_rights", "received_schemes", "received_recoveries", *COUNTED[:4], *AT_END)
    account += (*HELD_THROUGH, *TOO_SOON)
    order = [list(rows).index(name) for name in account]
    assert order == sorted(order)
    alone = {r.split()[0]: r.split()[1:] for r in bt.compare_table([kite, old]).splitlines()[1:]}
    of_a_store = {"store", "store_to", "scheme_fall", "gaps", *OF_STOPPED, *COUNTED, *AT_END, *HELD_THROUGH, *TOO_SOON}
    assert alone["source"] == ["kite", "kite"] and not alone.keys() & of_a_store

    # each summary is printed under its own note: a replay of a store is not read under the cache's caveat
    assert bt.notes([kite, {**kite, "label": "again"}]) == [kite["note"]]
    again = {**kite, "label": "again"}  # and one with no note at all is read under the cache's caveat
    assert bt.notes([kite, nse, again, old]) == [
        f"kite, again: {kite['note']}",
        f"nse: {nse['note']}",
        f"old: {bt.SUMMARY_NOTE}",
    ]
    assert kite["note"].startswith(bt.SUMMARY_NOTE) and nse["note"].startswith(bt.STORE_NOTE)


# ── check reads the Kite cache as the harness writes it (ADR-039, step 8) ────


def test_check_reads_the_index_of_a_cache_that_warm_wrote(trends, make_settings, tmp_path):
    """``nse_history`` imports nothing of a run, so it names the cache's files itself: held here to their writer.

    The writer is the warm of the index alone, which is how the owner brings Kite's index into the cache for this.
    """
    files_dir, store = trends
    assert nh.KITE_INSTRUMENTS_FILE == bt.INSTRUMENTS_FILE and nh.KITE_INDEX == bt.STORE_INDEX
    settings = make_settings(cache_dir=tmp_path / "kite")
    broker = FakeBroker()
    broker._instruments.append(Instrument(256265, "NIFTY 50", "NSE", "INDICES", "EQ"))
    broker.candles[256265] = [
        Candle(
            date=datetime.combine(day, dtime.min, tzinfo=bt.IST),
            open=row.open,
            high=row.high,
            low=row.low,
            close=row.close,
            volume=0,
        )
        for day, row in store.index(store.last)
    ]
    bt.warm_cache(broker, settings, set(), history_days=400, today=store.last + timedelta(days=1), index_only=True)

    checked = nh.check(files_dir, Path(settings.cache_dir))
    assert checked.store == store.name and (checked.first, checked.last) == (store.first, store.last)
    by_name = {one.name: one for one in checked.checks}
    assert by_name["index-kite"].outcome == "passed" and by_name["calendar"].outcome == "passed"
    assert f"all {len(store.sessions(store.last))} sessions" in by_name["index-kite"].said

    # and a close that Kite gives otherwise is found in the file warm wrote: five paise are allowed, ten are not
    for outcome, what in (("passed", "close_allowed"), ("differs", "close")):
        broker.candles[256265][3]["close"] += 0.05
        bt.warm_cache(broker, settings, set(), history_days=400, today=store.last + timedelta(days=1), index_only=True)
        found = {one.name: one for one in nh.check(files_dir, Path(settings.cache_dir)).checks}["index-kite"]
        assert found.outcome == outcome and [row[:2] for row in found.rows] == [(T(3).isoformat(), what)]


# ── the engine, on the same candles (ADR-039, step 8) ────────────────────────

GOLDEN = Path(__file__).parent / "fixtures" / "golden"
SAME_TABLES = ("trades", "refusals", "weekly", "equity", "equity_daily")
LOCKED = ("2026-09-16", "BUY", "DELTA", "locked")  # the one order the fixture has both replays refuse


def candles_of(cache: Path, token: int) -> dict[str, dict[str, str]]:
    """A cache's candles of a token by day, each number as its file writes it; none where it has no file."""
    path = cache / f"{token}.csv"
    if not path.exists():
        return {}
    with path.open(newline="") as f:
        return {row["date"][:10]: row for row in csv.DictReader(f)}


def whole(cache: Path, shares: Sequence[Instrument], index: Instrument) -> list[Instrument]:
    """The shares with a candle on every day the index has one: what the same-candles check may export."""
    days = set(candles_of(cache, index.token))
    return [one for one in shares if set(candles_of(cache, one.token)) == days]


def exported(cache: Path, files_dir: Path, shares: Sequence[Instrument], index: Instrument) -> nh.Store:
    """A store of a Kite cache's own candles: the files NSE would have published for them, built.

    Each share is a company of its own, under an ISIN made for it here, and trades on every day
    the index has a candle. No file holds a record, so the store has no factor, and no share
    changes its name or its series. The index's candles are the bundles' index rows. The days
    are of NSE's newer price file, which is the only one written here.
    """
    held = {i.token: candles_of(cache, i.token) for i in (*shares, index)}
    days = sorted(date.fromisoformat(day) for day in held[index.token])
    assert days[0] > nh.OLD_PRICE_LAST
    archive, before = files.FakeArchive(), {}
    for day in days:
        rows = []
        for n, share in enumerate(shares, start=1):
            c = held[share.token][day.isoformat()]
            prices = (c["open"], c["high"], c["low"], c["close"], before.get(share.token, c["open"]))
            traded = (str(int(float(c["volume"]))), str(round(float(c["close"]) * float(c["volume"]), 2)))
            name = (base_symbol(share.tradingsymbol), series_of(share.tradingsymbol))
            rows.append((*name, *prices, *traded, f"INE{n:04d}01011"))
            before[share.token] = c["close"]
        nifty = held[index.token][day.isoformat()]
        pr = files.bundle(("Nifty 50", nifty["open"], nifty["high"], nifty["low"], nifty["close"]))
        files.serve_day(archive, files_dir, day, files.new_price_file(*rows), pr)
    files.run(files_dir, archive, [], days[0], days[-1], today=days[-1] + timedelta(days=30))
    assert nh.build(files_dir, days[0], days[-1], funds_before_isin=frozenset()).written
    return nh.Store(files_dir / "store")


@pytest.fixture(scope="module")
def same_candles(tmp_path_factory) -> tuple[Path, nh.Store, list[Instrument], Instrument]:
    """The golden fixtures as a warm cache, and the store exported from it: the shares that trade on every day."""
    root = tmp_path_factory.mktemp("same")
    cache = root / "cache"
    shutil.copytree(GOLDEN / "candles", cache)
    # two shares at one price all day, above the close before it, on the run date the replay would buy the
    # one and sell the other: the purchase is refused as locked, and the sale fills
    for token, price in ((1004, "171.0"), (1023, "2010.0")):
        one_price = cache / f"{token}.csv"
        lines = one_price.read_text().splitlines()
        at = next(n for n, line in enumerate(lines) if line.startswith(LOCKED[0]))
        lines[at] = ",".join([lines[at].split(",")[0], *[price] * 4, lines[at].split(",")[-1]])
        one_price.write_text("\n".join(lines) + "\n")
    shutil.copy(GOLDEN / "instruments.csv", cache / bt.INSTRUMENTS_FILE)
    listed = bt.load_instruments(cache / bt.INSTRUMENTS_FILE)
    index = next(i for i in listed if i.tradingsymbol == bt.STORE_INDEX)
    named = set((GOLDEN / "nifty500.txt").read_text().split())
    ranked = [  # what the harness ranks of a cache: an equity of the NSE that the saved list names
        i for i in listed if i.instrument_type == "EQ" and i.segment == "NSE" and base_symbol(i.tradingsymbol) in named
    ]
    shares = whole(cache, ranked, index)
    return cache, exported(cache, root / "files", shares, index), shares, index


def both_sources(same_candles, make_settings, start: date, end: date) -> tuple[bt.Backtest, bt.Backtest]:
    """One replay over the cache and one over the store exported from it: the same dates, rules and cash."""
    cache, store, shares, index = same_candles
    made = make_settings(**json.loads((GOLDEN / "meta.json").read_text())["settings"], cache_dir=cache)
    params = StrategyParams.from_settings(made)
    candles = bt.ReplayCandles.load(cache, [i.token for i in (*shares, index)])
    dates = bt.run_dates(candles.trading_days(index.token), start, end, made.trading_weekday)
    universe = frozenset(base_symbol(i.tradingsymbol) for i in shares)
    kite = bt.Backtest(made, params, universe, [*shares, index], candles, dates, "same")
    return kite, bt.over_store(store, made, params, dates, "same")


def test_a_store_exported_from_the_cache_holds_the_caches_candles(same_candles, make_settings):
    """Before a trade is compared: what each source hands the rules is the same, price for price."""
    cache, store, shares, index = same_candles
    assert len(shares) >= 25 and any(i.tradingsymbol.endswith("-BE") for i in shares)
    assert not store.factors and not store.table(nh.LINKS_FILE) and len(store.companies(store.last)) == len(shares)
    kite = bt.ReplayCandles.load(cache, [i.token for i in (*shares, index)])
    nse = bt.StoreCandles(store)
    days = kite.trading_days(index.token)
    assert days == store.sessions(store.last) == nse.trading_days(bt.INDEX_TOKEN)
    company = {i.tradingsymbol: i.token for i in bt.listed_on(store, make_settings(), days[-1]).instruments}
    assert set(company) == {i.tradingsymbol for i in (*shares, index)}  # each under the name Kite gives it
    for day in (days[130], days[200], days[-1]):
        kite.as_of = nse.as_of = day
        for one in (*shares, index):
            token = company[one.tradingsymbol]
            ours, theirs = rows_of(nse.get(token, ALL)), rows_of(kite.get(one.token, ALL))
            assert len(ours) >= 130 and [row[:5] for row in ours] == [row[:5] for row in theirs]
            assert nse.bar_on(token, day) == kite.bar_on(one.token, day)
            assert nse.close_before(token, day) == kite.close_before(one.token, day)
            assert nse.mark_price(token, day) == kite.mark_price(one.token, day)
            if one is not index:  # a store keeps no volume of its index
                assert ours == theirs and nse.turnover_before(token, day) == kite.turnover_before(one.token, day)


def test_the_same_candles_make_the_same_trades_on_either_source(same_candles, make_settings, tmp_path):
    """ADR-039, step 8, "The engine, on the same candles": the new path, and nothing about the data."""
    kite, nse = both_sources(same_candles, make_settings, date(2026, 8, 5), date(2026, 9, 23))
    assert len(kite.dates) == 8

    made = {"kite": bt.simulate(kite, tmp_path / "kite"), "nse": bt.simulate(nse, tmp_path / "nse")}

    tables = {source: {name: read_table(tmp_path / source / f"{name}.csv") for name in SAME_TABLES} for source in made}
    for name in SAME_TABLES:
        assert tables["nse"][name] == tables["kite"][name], name
    for name in ("portfolio.csv", "trades_ledger.csv", "strategy_state.json"):
        assert (tmp_path / "nse" / "state" / name).read_bytes() == (tmp_path / "kite" / "state" / name).read_bytes()
    # and the comparison is of something: purchases, an exit, a resize, a refusal, and holdings at the end
    trades, refusals = tables["kite"]["trades"], tables["kite"]["refusals"]
    assert {t["reason"].split(":")[0] for t in trades} == {"new_position", "exit", "resize"} and len(trades) >= 15
    assert [(r["date"], r["side"], r["symbol"], r["refusal"]) for r in refusals] == [LOCKED]
    sold = [t for t in trades if (t["date"], t["side"], t["symbol"]) == (LOCKED[0], "SELL", "CLIFF")]
    assert [(t["price"], t["reason"]) for t in sold] == [("2010.0000", "exit:trailing_stop")]  # at its one price
    assert (tmp_path / "kite" / "state" / "portfolio.csv").read_text().count("\n") >= 5
    assert made["kite"]["source"] == "kite" and made["nse"]["source"] == "nse"
    same = set(made["kite"]) & set(made["nse"]) - {"note", "source"}
    assert {k: made["nse"][k] for k in same} == {k: made["kite"][k] for k in same}
    assert not read_table(tmp_path / "nse" / "events.csv") and not read_table(tmp_path / "nse" / "closures.csv")
