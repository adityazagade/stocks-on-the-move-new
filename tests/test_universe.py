"""Tests for the universe (ADR-020) and the price bands (ADR-034): static sources, NSE fetches, last-good copies."""

from __future__ import annotations

import io
import logging
import math
import os
import urllib.error
from datetime import date
from email.message import Message

import pandas as pd
import pytest

from stocks_on_the_move import universe
from stocks_on_the_move.settings import Settings
from stocks_on_the_move.universe import (
    BAND_STALE_DAYS,
    NO_BANDS,
    STALE_DAYS,
    Listing,
    NseArchives,
    NsePriceBands,
    PriceBands,
    StaticUniverse,
    fetch_price_bands,
    listings_from,
    nse_universe_listings,
    nse_universe_symbols,
    parse_bands,
    write_atomically,
)

TODAY = date(2026, 9, 16)
LOG = "stocks_on_the_move.universe"


def source(settings: Settings, fetched: set[str], *, today: date = TODAY) -> NseArchives:
    return NseArchives(settings, fetch=lambda _: set(fetched), today=lambda: today)


def test_static_universe_is_a_fixed_upper_cased_set():
    assert StaticUniverse(["tcs", "INFY"]).symbols() == {"TCS", "INFY"}
    assert StaticUniverse(()).symbols() == set()


def test_a_successful_fetch_is_returned_and_saved_with_its_date(settings):
    nse = source(settings, {"TCS", "INFY"})
    assert nse.symbols() == {"TCS", "INFY"}
    assert nse.copy_path == settings.cache_dir / "universe-nifty500.txt"
    assert nse.copy_path.read_text() == "# saved 2026-09-16\nINFY\nTCS\n"


def test_the_copy_is_named_for_the_list_it_holds(make_settings):
    assert NseArchives(make_settings(use_full_nifty_universe=True)).copy_path.name == "universe-all-nse.txt"


def test_an_empty_fetch_falls_back_to_the_copy_with_its_age(settings, caplog):
    source(settings, {"TCS", "INFY"}, today=date(2026, 9, 13)).symbols()  # saved three days before

    with caplog.at_level(logging.WARNING, logger=LOG):
        got = source(settings, set()).symbols()

    assert got == {"TCS", "INFY"}
    assert "using the 2 symbols saved on 2026-09-13 (3 days old)" in caplog.text
    assert "more than" not in caplog.text


def test_a_stale_copy_earns_a_second_warning(settings, caplog):
    source(settings, {"TCS"}, today=date(2026, 7, 1)).symbols()

    with caplog.at_level(logging.WARNING, logger=LOG):
        got = source(settings, set()).symbols()

    assert got == {"TCS"}
    assert f"more than {STALE_DAYS} days old" in caplog.text


def test_no_fetch_and_no_copy_is_an_empty_universe(settings, caplog):
    with caplog.at_level(logging.ERROR, logger=LOG):
        assert source(settings, set()).symbols() == set()
    assert "no saved copy" in caplog.text


def test_a_copy_without_a_date_line_is_ignored(settings, caplog):
    nse = source(settings, set())
    nse.copy_path.parent.mkdir(parents=True)
    nse.copy_path.write_text("TCS\nINFY\n")
    with caplog.at_level(logging.WARNING, logger=LOG):
        assert nse.symbols() == set()
    assert "no date line" in caplog.text


def test_an_unwritable_cache_directory_is_a_warning_not_a_failure(make_settings, tmp_path, caplog):
    blocker = tmp_path / "file-not-dir"
    blocker.write_text("")
    nse = source(make_settings(cache_dir=blocker / "cache"), {"TCS"})
    with caplog.at_level(logging.WARNING, logger=LOG):
        assert nse.symbols() == {"TCS"}
    assert "Could not save the universe copy" in caplog.text


# ── the ISIN and the series the list gives each symbol (ADR-042) ─────────
# The headers of NSE's two lists as read on 2026-12-29, with made-up rows. EQUITY_L.csv has a space before
# every column name but the first.
EQUITY_L = """SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE
alphaco,Alpha Company Limited, EQ,06-OCT-2008,1,1, INE000000011,1
BRAVO-X,Bravo Limited,BE,13-OCT-2008,10,1,ine000000029,10
CHARLIE,Charlie Limited,BZ,03-JUL-2018,10,1,INE000000037,10
"""
NIFTY_500 = """Company Name,Industry,Symbol,Series,ISIN Code
Alpha Company Ltd.,Chemicals,ALPHACO,EQ,INE000000011
Delta Ltd.,Capital Goods,DELTA,EQ,INE000000045
"""
LISTED = {"TCS": Listing("INE000000011", "EQ"), "INFY": Listing("INE000000029", "BE")}


def listed_source(settings: Settings, fetched, *, today: date = TODAY) -> NseArchives:
    return NseArchives(settings, fetch=lambda _: fetched, today=lambda: today)


def test_both_lists_give_each_symbol_its_isin_and_series_and_the_symbols_they_always_gave():
    full = pd.read_csv(io.StringIO(EQUITY_L))
    assert listings_from(full, symbol="SYMBOL", isin="ISIN NUMBER", series="SERIES") == {
        "ALPHACO": Listing("INE000000011", "EQ"),  # found under " ISIN NUMBER", stripped and upper-cased
        "BRAVO-X": Listing("INE000000029", "BE"),
        "CHARLIE": Listing("INE000000037", "BZ"),
    }
    index = pd.read_csv(io.StringIO(NIFTY_500))
    listed = listings_from(index, symbol="Symbol", isin="ISIN Code", series="Series")
    assert listed == {"ALPHACO": Listing("INE000000011", "EQ"), "DELTA": Listing("INE000000045", "EQ")}
    # the symbols are the expression the fetch has always used, whatever else the list carries
    assert set(listed) == set(index["Symbol"].str.upper().tolist())
    assert set(listings_from(full, symbol="SYMBOL", isin="ISIN NUMBER", series="SERIES")) == set(
        full["SYMBOL"].str.upper().tolist()
    )


def test_a_list_without_an_isin_column_still_gives_its_symbols(caplog):
    frame = pd.read_csv(io.StringIO("Symbol,Series\nTCS,EQ\nINFY,BE\n"))
    with caplog.at_level(logging.WARNING, logger=LOG):
        listed = listings_from(frame, symbol="Symbol", isin="ISIN Code", series="Series")
    assert listed == {"TCS": Listing("", "EQ"), "INFY": Listing("", "BE")}
    assert "no 'ISIN Code' column" in caplog.text
    with pytest.raises(KeyError):  # a list without its symbol column is a failed fetch, as it always was
        listings_from(frame, symbol="SYMBOL", isin="ISIN Code", series="Series")


@pytest.mark.parametrize(
    "full, text, expected",
    [
        (True, EQUITY_L, {"ALPHACO", "BRAVO-X", "CHARLIE"}),
        (False, NIFTY_500, {"ALPHACO", "DELTA"}),
    ],
    ids=["every NSE equity", "the NIFTY 500"],
)
def test_the_fetch_reads_the_list_the_settings_name(make_settings, monkeypatch, full, text, expected):
    urls: list[str] = []
    parse = pd.read_csv  # the real reader, before the fetch's is replaced

    def read_csv(url):
        urls.append(url)
        return parse(io.StringIO(text))

    monkeypatch.setattr(universe.pd, "read_csv", read_csv)
    monkeypatch.setattr(universe.time, "sleep", lambda _: None)
    s = make_settings(use_full_nifty_universe=full)
    listed = nse_universe_listings(s)
    assert set(listed) == expected == nse_universe_symbols(s)
    assert all(listing.isin.startswith("INE") and listing.series for listing in listed.values())
    assert urls[0].endswith("EQUITY_L.csv" if full else "ind_nifty500list.csv")


def test_a_fetch_that_keeps_failing_is_an_empty_list(make_settings, monkeypatch):
    def read_csv(url):
        raise OSError("unreachable")

    monkeypatch.setattr(universe.pd, "read_csv", read_csv)
    monkeypatch.setattr(universe.time, "sleep", lambda _: None)
    assert nse_universe_listings(make_settings(use_full_nifty_universe=True)) == {}
    assert nse_universe_listings(make_settings()) == {}


def test_a_static_universe_has_isins_only_if_it_is_given_them():
    assert StaticUniverse(["TCS"]).listings() == {}
    given = StaticUniverse(["tcs"], {"tcs": Listing("INE000000011", "EQ")})
    assert given.listings() == {"TCS": Listing("INE000000011", "EQ")}


def test_a_fetch_with_isins_saves_them_beside_the_copy_and_leaves_the_copy_in_its_form(settings):
    nse = listed_source(settings, LISTED)
    assert nse.symbols() == {"TCS", "INFY"}
    assert nse.listings() == LISTED
    assert nse.copy_path.read_text() == "# saved 2026-09-16\nINFY\nTCS\n"  # one symbol a line, as ever
    assert nse.listings_path == settings.cache_dir / "universe-nifty500-isin.csv"
    assert nse.listings_path.read_text() == (
        "# saved 2026-09-16\nsymbol,isin,series\nINFY,INE000000029,BE\nTCS,INE000000011,EQ\n"
    )
    assert nse.saved_symbols() == {"TCS", "INFY"}  # what the backtest's cache reads is what it was
    assert sorted(p.name for p in settings.cache_dir.iterdir()) == [  # and no half-written file is left behind
        "universe-nifty500-isin.csv",
        "universe-nifty500.txt",
    ]


def test_a_fetch_of_symbols_alone_has_no_isins_and_writes_no_file_beside_the_copy(settings):
    nse = source(settings, {"TCS", "INFY"})
    assert nse.symbols() == {"TCS", "INFY"}
    assert nse.listings() == {}
    assert not nse.listings_path.exists()


def test_an_empty_fetch_takes_the_isins_from_beside_the_copy(settings, caplog):
    listed_source(settings, LISTED, today=date(2026, 9, 13)).symbols()

    nse = listed_source(settings, {})
    with caplog.at_level(logging.WARNING, logger=LOG):
        assert nse.symbols() == {"TCS", "INFY"}
    assert nse.listings() == LISTED
    assert "no ISINs" not in caplog.text


def test_a_copy_without_the_file_reads_as_symbols_without_isins(settings, caplog):
    source(settings, {"TCS", "INFY"}).symbols()  # a copy saved before the list kept its ISINs

    nse = listed_source(settings, {})
    with caplog.at_level(logging.WARNING, logger=LOG):
        assert nse.symbols() == {"TCS", "INFY"}
    assert nse.listings() == {}
    assert "no ISINs to go with it (universe-nifty500-isin.csv: no such file)" in caplog.text


@pytest.mark.parametrize(
    "beside, why",
    [
        ("# saved 2026-09-12\nsymbol,isin,series\nINFY,INE000000029,BE\nTCS,INE000000011,EQ\n", "not saved with"),
        ("symbol,isin,series\nINFY,INE000000029,BE\nTCS,INE000000011,EQ\n", "not saved with"),
        ("# saved 2026-09-13\nsymbol,isin,series\nTCS,INE000000011,EQ\n", "other symbols"),
        ("# saved 2026-09-13\nsymbol,isin,series\nINFY,X,BE\nTCS,Y,EQ\nWIPRO,Z,EQ\n", "other symbols"),
        ("# saved 2026-09-13\nsymbol,isin\nINFY,INE000000029\nTCS,INE000000011\n", "not in the form"),
        ("# saved 2026-09-13\nsymbol,isin,series\nINFY,INE000000029\nTCS,INE000000011,EQ\n", "not in the form"),
        ("# saved 2026-09-13\nsymbol,isin,series\nINFY,INE000000029,BE,extra\nTCS,Y,EQ\n", "not in the form"),
        ("# saved 2026-09-13\n", "not in the form"),
    ],
    ids=[
        "another date",
        "no date line",
        "a symbol short",
        "a symbol over",
        "a column short",
        "a cell short",
        "a cell over",
        "nothing but the date",
    ],
)
def test_a_file_that_is_not_the_copys_is_not_used(settings, caplog, beside, why):
    saved = listed_source(settings, LISTED, today=date(2026, 9, 13))
    saved.symbols()
    saved.listings_path.write_text(beside)

    nse = listed_source(settings, {})
    with caplog.at_level(logging.WARNING, logger=LOG):
        assert nse.symbols() == {"TCS", "INFY"}  # the copy is used as it always was
    assert nse.listings() == {}
    assert why in caplog.text


def test_a_refresh_cut_short_between_the_two_files_leaves_no_isins_that_belong_to_another_list(
    settings, monkeypatch, caplog
):
    listed_source(settings, LISTED).symbols()  # both files, of one list
    newer = {**LISTED, "WIPRO": Listing("INE000000053", "EQ")}
    real = os.replace

    def replace(src, dst):  # the copy is renamed into place; the file beside it never is
        if str(dst).endswith("-isin.csv"):
            raise OSError("cut short")
        real(src, dst)

    monkeypatch.setattr(universe.os, "replace", replace)
    refreshed = listed_source(settings, newer)  # the same day: both files carry the same date
    with caplog.at_level(logging.WARNING, logger=LOG):
        assert refreshed.symbols() == {"TCS", "INFY", "WIPRO"}
    assert refreshed.listings() == newer  # this run still has what it fetched
    assert "Could not save the universe's ISINs" in caplog.text
    assert not list(settings.cache_dir.glob("*.tmp"))

    later = listed_source(settings, {})
    assert later.symbols() == {"TCS", "INFY", "WIPRO"}  # the new copy
    assert later.listings() == {}  # and not the two ISINs left from the list before it


def test_a_write_cut_short_leaves_the_file_as_it_was(tmp_path, monkeypatch):
    path = tmp_path / "list.txt"
    write_atomically(path, "first\n")

    def fsync(fd):
        raise OSError("disk full")

    monkeypatch.setattr(universe.os, "fsync", fsync)
    with pytest.raises(OSError, match="disk full"):
        write_atomically(path, "second, and longer\n")
    assert path.read_text() == "first\n"
    assert [p.name for p in tmp_path.iterdir()] == ["list.txt"]


# ── the price bands (ADR-034) ────────────────────────────────────────────
SEC_LIST = """Symbol,Series,Security Name,Band,Remarks
21STCENMGM,EQ,21ST CENTURY MANAGEMENT SERVICES LIMITED,2,"-"
VIJIFIN,BE,VIJI FINANCE LIMITED,2,"-"
KABRAEXTRU,EQ,KABRA EXTRUSION TECHNIK LIMITED,10,"-"
ATHERENERG,EQ,ATHER ENERGY LIMITED,No Band,"-"
ELECTCAST,EQ,ELECTROSTEEL CASTINGS LIMITED,20,"-"
ELECTCAST,W1,ELECTROSTEEL CASTINGS LIMITED,20,"-"
JUNK,EQ,A ROW WITHOUT A BAND,,"-"
"""
FRIDAY = date(2026, 9, 11)
MONDAY = date(2026, 9, 14)


def test_parse_bands_reads_the_band_and_treats_no_band_as_unbounded():
    bands = parse_bands(SEC_LIST)
    assert bands[("VIJIFIN", "BE")] == 2.0 and bands[("KABRAEXTRU", "EQ")] == 10.0
    assert bands[("ATHERENERG", "EQ")] == math.inf
    assert ("JUNK", "EQ") not in bands  # no readable band: skipped, never zero
    assert bands[("ELECTCAST", "EQ")] == bands[("ELECTCAST", "W1")] == 20.0


def test_band_of_matches_the_kite_symbol_on_base_and_series_then_on_the_symbol_alone():
    bands = PriceBands(parse_bands(SEC_LIST), FRIDAY, "static")
    assert bands.band_of("VIJIFIN-BE") == 2.0 and bands.band_of("KABRAEXTRU") == 10.0
    assert bands.band_of("ATHERENERG") == math.inf
    assert bands.band_of("VIJIFIN") == 2.0  # Kite still says EQ around a transfer: the one row for the symbol decides
    assert bands.band_of("ELECTCAST-BE") is None  # two rows for the symbol and neither is BE: unknown
    assert bands.band_of("GHOST") is None and NO_BANDS.band_of("VIJIFIN-BE") is None
    assert not bands.fallback and PriceBands({}, None, "fallback").fallback


def fake_archive(published: dict[str, str]):
    """A ``get`` for ``fetch_price_bands``: the text for a DDMMYYYY the archive has, a 404 for one it does not."""

    def get(url: str) -> str:
        stamp = url.rsplit("_", 1)[1].removesuffix(".csv")
        if stamp in published:
            return published[stamp]
        raise urllib.error.HTTPError(url, 404, "Not Found", Message(), None)

    return get


def test_the_fetch_walks_back_from_the_run_date_to_the_last_published_file():
    got = fetch_price_bands(MONDAY, get=fake_archive({"11092026": SEC_LIST}))  # Monday's, Sunday's, Saturday's 404
    assert got is not None
    as_of, bands = got
    assert as_of == FRIDAY and bands[("VIJIFIN", "BE")] == 2.0


def test_the_fetch_gives_up_past_the_walk_back_and_on_a_transport_error():
    assert fetch_price_bands(MONDAY, get=fake_archive({"01092026": SEC_LIST})) is None  # thirteen days: beyond the walk
    calls: list[str] = []

    def broken(url: str) -> str:
        calls.append(url)
        raise OSError("connection reset")

    assert fetch_price_bands(MONDAY, get=broken) is None
    assert len(calls) == 1  # the network is the problem, not the date: no point asking about the day before


def band_source(settings: Settings, fetched, *, today: date = MONDAY) -> NsePriceBands:
    return NsePriceBands(settings, fetch=lambda _: fetched, today=lambda: today)


def test_a_fresh_list_is_returned_and_saved_with_the_files_date(settings):
    src = band_source(settings, (FRIDAY, parse_bands(SEC_LIST)))
    bands = src.bands()
    assert (bands.source, bands.as_of, bands.band_of("VIJIFIN-BE")) == ("fresh", FRIDAY, 2.0)
    assert src.copy_path == settings.cache_dir / "price-bands.csv"
    text = src.copy_path.read_text()
    assert text.startswith("# as of 2026-09-11\nsymbol,series,band\n")
    assert "ATHERENERG,EQ,inf\n" in text  # No Band round-trips


def test_a_failed_band_fetch_falls_back_to_the_copy_with_its_age(settings, caplog):
    band_source(settings, (FRIDAY, parse_bands(SEC_LIST))).bands()
    with caplog.at_level(logging.WARNING, logger=LOG):
        bands = band_source(settings, None, today=date(2026, 9, 16)).bands()
    assert (bands.source, bands.as_of, bands.band_of("VIJIFIN-BE")) == ("copy", FRIDAY, 2.0)
    assert bands.band_of("ATHERENERG") == math.inf
    assert "saved as of 2026-09-11 (5 days old)" in caplog.text
    assert "more than" not in caplog.text


def test_a_stale_band_copy_earns_the_second_warning_past_ten_days(settings, caplog):
    band_source(settings, (FRIDAY, parse_bands(SEC_LIST))).bands()
    with caplog.at_level(logging.WARNING, logger=LOG):
        bands = band_source(settings, None, today=date(2026, 9, 22)).bands()  # eleven days
    assert bands.source == "copy"
    assert f"more than {BAND_STALE_DAYS} days old" in caplog.text
    assert BAND_STALE_DAYS == 10  # one weekly surveillance review plus a run's grace (ADR-034)


def test_no_band_fetch_and_no_copy_is_the_fallback_rung_not_an_abort(settings, caplog):
    with caplog.at_level(logging.ERROR, logger=LOG):
        bands = band_source(settings, None).bands()
    assert bands.fallback and bands.as_of is None and bands.band_of("VIJIFIN-BE") is None
    assert "no saved copy" in caplog.text and "series stands in" in caplog.text


def test_a_band_copy_without_a_date_line_is_ignored(settings, caplog):
    src = band_source(settings, None)
    src.copy_path.parent.mkdir(parents=True)
    src.copy_path.write_text("symbol,series,band\nVIJIFIN,BE,2.0\n")
    with caplog.at_level(logging.WARNING, logger=LOG):
        assert src.bands().fallback
    assert "no date line" in caplog.text
