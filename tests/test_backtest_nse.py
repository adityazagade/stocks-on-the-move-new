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
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from datetime import time as dtime
from fractions import Fraction
from pathlib import Path

import pandas as pd
import pytest

import test_nse_history as files
from stocks_on_the_move import backtest as bt
from stocks_on_the_move import nse_history as nh
from stocks_on_the_move.broker import Instrument
from stocks_on_the_move.candles import last_day, window
from stocks_on_the_move.context import RunContext, TradeIntent
from stocks_on_the_move.execution import trade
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
) -> None:
    """Thirty-five weekdays of 2022: a rising index, shares that trend, and every way a holding changes its name.

    The archive has no bundle for the sessions of ``no_bundle``, nor for ``early``, a day long before the
    first with a price file of its own: each is a day that is neither a session nor a holiday. Other
    ``lines``, ``records`` and ``faces`` serve other companies over the same days and the same index.
    """
    records, faces = TRENDS_RECORDS if records is None else records, TRENDS_FACES if faces is None else faces
    archive = files.FakeArchive()
    if early is not None:
        files.serve_day(archive, files_dir, early, files.old_price_file(*trend_rows(0, lines)), None)
    for n, day in enumerate(TRENDS_DAYS):
        level = round(5000 * 1.003**n, 2)
        index = ("Nifty 50", *map(str, (level, level + 20, level - 20, round(level * 1.003, 2))))
        bc = files.record_file(
            *((symbol, T(ex), wording, *series) for symbol, ex, wording, *series in records.get(n, []))
        )
        mcap = files.mcap_file(faces[n]) if n in faces else None
        price = files.old_price_file(*(edit(n, row) for row in trend_rows(n, lines)))
        pr = None if n in no_bundle else files.bundle(index, bc=bc, mcap=mcap)
        files.serve_day(archive, files_dir, day, price, pr)
    files.run(files_dir, archive, [], early or TRENDS_DAYS[0], TRENDS_DAYS[-1])


def trends_store(
    files_dir: Path,
    end: date = TRENDS_DAYS[-1],
    *,
    start: date = TRENDS_DAYS[0],
    allow_gaps: bool = False,
    scheme_fall: float | None = nh.SCHEME_FALL,
) -> nh.Store:
    built = nh.build(
        files_dir, start, end, funds_before_isin=files.FUNDS, changes=TRENDS_CHANGES, allow_gaps=allow_gaps
    )
    assert built.written
    return nh.Store(files_dir / "store", scheme_fall=scheme_fall)


def read_table(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def replayed(store: nh.Store, settings, dates: list[date], out: Path) -> dict[str, list[dict[str, str]]]:
    """A replay of the dates over a store, with the short windows: its tables, and the portfolio it ends with."""
    params = dataclasses.replace(StrategyParams.from_settings(settings), **SHORT)
    bt.simulate(bt.over_store(store, settings, params, dates, "trends", cash=1_000_000.0), out)
    names = ("trades", "refusals", "equity_daily", "weekly", "events")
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


def test_what_a_replay_over_a_store_writes_says_it_is_no_result_yet(trends, make_settings, tmp_path):
    _, store = trends
    replayed(store, make_settings(cut_off_pct=0.9), [T(FIRST_RUN), T(17), T(18)], tmp_path)
    note = json.loads((tmp_path / "summary.json").read_text())["note"]

    # SPLITCO is held through its split with five times the count, and a holding is paid for a rights issue
    # and a demerger. What a share that stops trading does to an account is not built yet, and the note says so
    assert note.startswith("Not a result yet: NSE's daily files") and "Quote no figure of this summary." in note
    assert "share count follows a split, a consolidation and a bonus" in note and "keeps its share count" not in note
    assert "paid in cash what a rights issue or a demerger took out of its price" in note
    assert "paid nothing" not in note and "still held at its last close for good" in note
    assert "today's constituents" not in note and note.endswith("on every date.")  # the conventions, as ever
    assert bt.summary_note(bt.DEFAULT_CONVENTIONS).startswith(bt.SUMMARY_NOTE)  # a replay of the cache says its own
    assert json.loads((tmp_path / "params.json").read_text())["universe_size"] is None  # each date has its own


CUTS = range(FIRST_RUN, len(TRENDS_DAYS))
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
    ]
    refusals = [{"refusal": name} for name in ("unsettled", "no_cash", "no_cash", "locked", "unsettled", "no_cash")]
    assert bt.account_fields(events, refusals) == {
        "count_changes": 3,
        "received_fractions": 62.76,
        "received_rights": 2.05,
        "received_schemes": 42.75,
        "refused_unsettled": 2,
    }
    nothing = bt.account_fields([], [])
    received = ("received_fractions", "received_rights", "received_schemes")
    assert nothing == {"count_changes": 0, **dict.fromkeys(received, 0.0), "refused_unsettled": 0}
    assert all(isinstance(nothing[name], float) for name in received)  # a summary's field keeps its kind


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
    make_context, store: nh.Store, session: int, shares: dict[str, int], conventions=bt.DEFAULT_CONVENTIONS
) -> tuple[RunContext, bt.ReplayBroker]:
    """A run's context on a session over a store, as ``simulate`` builds it: the holdings as its open leaves them."""
    day = T(session)
    candles = bt.StoreCandles(store)
    candles.as_of = day
    ctx = make_context(now=lambda: datetime.combine(day, dtime(10), tzinfo=bt.IST), plan_only=True)
    held, _ = bt.opened(store, {files.named(store, symbol, day): qty for symbol, qty in shares.items()}, day)
    listed = bt.listed_on(store, ctx.settings, day, held)
    broker = bt.ReplayBroker(listed.instruments, candles, conventions.fill)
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


# ── the command over a store ─────────────────────────────────────────────────

SETS = [arg for name, value in SHORT.items() for arg in ("--set", f"{name}={value}")]  # the short windows, as options
WEDNESDAYS = [T(n) for n in (7, 12, 17, 22, 27, 32)]  # the run dates from the first the regime can be judged on
TABLES = ("trades.csv", "refusals.csv", "equity_daily.csv", "equity.csv", "weekly.csv")
EARLY = date(2021, 8, 2)  # further before the first run date than the widest window a run date reads
MADE_FROM = ("source", "store", "store_to", "scheme_fall", "gaps")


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
    assert printed.startswith("Not a result yet: NSE's daily files") and summary["note"] in printed  # the note leads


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
    assert (combined["weekday"], combined["replays"]) == ("mon,wed", 2)
    assert combined["note"].startswith(each[0]["note"]) and each[0]["note"].startswith(bt.STORE_NOTE)
    assert all(not isinstance(value, (dict, list)) for value in combined.values())
    # the store's own index is the one benchmark a replay of it can have
    assert {"benchmark_nifty_50_cagr", "benchmark_nifty_50_max_drawdown_daily"} <= each[1].keys()

    capsys.readouterr()
    assert bt.main(["compare", "two", "two-wed"]) == 0
    printed = capsys.readouterr().out
    lines = printed.splitlines()
    assert lines[0].startswith("two: Not a result yet") and lines[1].startswith("two-wed: Not a result yet")
    assert bt.SUMMARY_NOTE not in printed and "Not made the same way" not in printed  # neither is of the cache
    rows = {line.split()[0]: line.split()[1:] for line in lines[2:] if line and not line.startswith(" ")}
    assert rows["source"] == ["nse", "nse"] and rows["store"] == [store.name[:12]] * 2
    assert rows["store_to"] == [T(34).isoformat()] * 2 and rows["scheme_fall"] == ["10.0000"] * 2
    assert rows["gaps"] == ["0", "0"] and rows["weekday"] == ["mon,wed", "wed"]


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
        "gaps": 0,
        "refused_no_cash": 2,
        "refused_unsettled": 1,
        "count_changes": 4,
        "received_fractions": 94390.84,
        "received_rights": 3979.41,
        "received_schemes": 41303.04,
    }
    old = {"label": "old", "from": "2021-01-06", "to": "2026-09-09", "weeks": 296, "cagr": 0.21}  # before ADR-038

    # a summary written after ADR-038 and before this one names no source: it is of the cache, and says how it was made
    assert bt.made_how(kite)["source"] == bt.made_how(old)["source"] == "kite"
    assert bt.made_differently([kite, {**kite, "source": "kite"}]) == []
    assert bt.made_differently([kite, nse]) == ["source", "store", "scheme_fall"]
    line = bt.differently_line([kite, nse])
    assert line is not None and "differ in source, store, scheme_fall." in line and "before ADR-038" not in line
    line = bt.differently_line([old, nse])
    assert line is not None and "measured_from, source" in line and "before ADR-038" in line
    # two replays of stores are made alike when the store and the scheme fall are the same
    assert bt.differently_line([nse, {**nse, "label": "again", "store_to": "2022-02-17", "gaps": 3}]) is None
    assert bt.made_differently([nse, {**nse, "store": "f" * 64}]) == ["store"]
    assert bt.made_differently([nse, {**nse, "scheme_fall": "off"}]) == ["scheme_fall"]
    assert bt.made_differently([nse, {**nse, "scheme_fall": 3.0}]) == ["scheme_fall"]

    rows = {r.split()[0]: r.split()[1:] for r in bt.compare_table([kite, nse]).splitlines()[1:]}
    assert rows["source"] == ["kite", "nse"] and rows["store"] == ["-", "b750fa22c18c"]
    assert rows["store_to"] == ["-", "2022-02-18"] and rows["scheme_fall"] == ["-", "10.0000"]
    assert rows["gaps"] == ["-", "0"] and list(rows).index("source") < list(rows).index("cagr")
    # what the walk between two runs did to the store's account, after the orders that were refused
    assert rows["refused_unsettled"] == ["-", "1"] and rows["count_changes"] == ["-", "4"]
    assert rows["received_fractions"] == ["-", "94390.8400"]
    assert rows["received_rights"] == ["-", "3979.4100"] and rows["received_schemes"] == ["-", "41303.0400"]
    account = ("refused_no_cash", "refused_unsettled", "count_changes", "received_fractions")
    order = [list(rows).index(name) for name in (*account, "received_rights", "received_schemes")]
    assert order == sorted(order)
    alone = {r.split()[0]: r.split()[1:] for r in bt.compare_table([kite, old]).splitlines()[1:]}
    assert alone["source"] == ["kite", "kite"] and not alone.keys() & {"store", "store_to", "scheme_fall", "gaps"}

    # each summary is printed under its own note: a replay of a store is not read under the cache's caveat
    assert bt.notes([kite, {**kite, "label": "again"}]) == [kite["note"]]
    again = {**kite, "label": "again"}  # and one with no note at all is read under the cache's caveat
    assert bt.notes([kite, nse, again, old]) == [
        f"kite, again: {kite['note']}",
        f"nse: {nse['note']}",
        f"old: {bt.SUMMARY_NOTE}",
    ]
    assert kite["note"].startswith(bt.SUMMARY_NOTE) and nse["note"].startswith(bt.STORE_NOTE)
