"""The harness over a store of NSE's daily files (ADR-039, step 5): the candles and the instruments of a run date.

The stores are the ones ``test_nse_history`` builds from its fixture files: thirty-three days of 2011 with every
kind of action and of link, and twelve days of 2022 with renames and changes of series.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest

import test_nse_history as files
from stocks_on_the_move import backtest as bt
from stocks_on_the_move import nse_history as nh
from stocks_on_the_move.broker import Instrument
from stocks_on_the_move.candles import last_day, window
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
