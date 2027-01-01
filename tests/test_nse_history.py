"""The fetch of NSE's daily files and the state of a day (ADR-039, step 2).

Nothing here goes to the network: the archive is ``FakeArchive``, which
answers a 404 for whatever it was not given, as the real one does, and the
zips are made in memory.
"""

from __future__ import annotations

import ast
import csv
import hashlib
import io
import itertools
import json
import runpy
import shutil
import sys
import zipfile
from collections.abc import Iterable
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import get_args

import pytest

from stocks_on_the_move import files
from stocks_on_the_move import nse_history as nh

SRC = Path(nh.__file__).parent
TODAY = date(2026, 12, 27)


def zipped(name: str = "file.csv", text: str = "SYMBOL,SERIES\nINFY,EQ\n") -> bytes:
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, text)
    return body.getvalue()


class FakeArchive:
    """``url -> answers``. An answer is ``(status, body)`` or an exception to raise; the last one given repeats."""

    def __init__(self) -> None:
        self.answers: dict[str, list] = {}
        self.calls: list[str] = []

    def serve(self, url: str, *answers) -> None:
        self.answers[url] = list(answers)

    def session(self, files_dir: Path, day: date) -> None:
        """A day the exchange traded: a whole zip on every path asked for it."""
        for want in nh.wanted(files_dir, day):
            self.serve(want.url, (200, zipped()))

    def __call__(self, url: str) -> tuple[int, bytes]:
        self.calls.append(url)
        queue = self.answers.get(url)
        if not queue:
            return 404, b""
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def archive() -> FakeArchive:
    return FakeArchive()


@pytest.fixture
def sleeps() -> list[float]:
    return []


def run(files_dir: Path, archive: FakeArchive, sleeps: list[float], start: date, end: date, *, today: date = TODAY):
    return nh.fetch(files_dir, start, end, today=today, get=archive, sleep=sleeps.append, pause=0.5)


def log_rows(files_dir: Path) -> list[tuple[str, ...]]:
    lines = (files_dir / nh.LOG_FILE).read_text().splitlines()
    assert lines[0] == ",".join(nh.LOG_COLUMNS)
    return [tuple(line.split(",")[:3]) for line in lines[1:]]


# ── what is asked for ────────────────────────────────────────────────────────


def test_the_three_archive_paths_are_the_ones_the_research_fetch_proved(tmp_path):
    old, bundle = nh.wanted(tmp_path, date(2010, 1, 4))
    assert old.url == "https://nsearchives.nseindia.com/content/historical/EQUITIES/2010/JAN/cm04JAN2010bhav.csv.zip"
    assert bundle.url == "https://nsearchives.nseindia.com/archives/equities/bhavcopy/pr/PR040110.zip"
    new, bundle = nh.wanted(tmp_path, date(2026, 12, 22))
    assert new.url == "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_20261222_F_0000.csv.zip"
    assert bundle.url == "https://nsearchives.nseindia.com/archives/equities/bhavcopy/pr/PR221226.zip"
    assert (old.path, new.path, bundle.path) == (
        tmp_path / "prices" / "20100104_old.zip",
        tmp_path / "prices" / "20261222_new.zip",
        tmp_path / "bundles" / "20261222.zip",
    )


@pytest.mark.parametrize(
    ("day", "kinds"),
    [
        (date(2023, 12, 31), ["old", "bundle"]),
        (date(2024, 1, 1), ["old", "new", "bundle"]),  # the new path's first file
        (date(2024, 7, 5), ["old", "new", "bundle"]),  # the old path's last
        (date(2024, 7, 6), ["new", "bundle"]),  # the old path hangs from here on, so it is never asked
    ],
)
def test_each_price_path_is_asked_only_for_the_days_it_can_hold(tmp_path, day, kinds):
    assert [want.kind for want in nh.wanted(tmp_path, day)] == kinds


def test_a_month_is_spelt_as_the_archive_spells_it_whatever_the_locale(tmp_path):
    months = {nh.wanted(tmp_path, date(2015, m, 9))[0].url.split("/")[-2] for m in range(1, 13)}
    assert months == set(nh.MONTHS) and len(nh.MONTHS) == 12


def test_every_calendar_day_is_asked_for_weekends_too():
    days = list(nh.days_between(date(2020, 2, 1), date(2020, 2, 2)))  # a Saturday session and a Sunday
    assert days == [date(2020, 2, 1), date(2020, 2, 2)]
    full = sum(len(nh.wanted(Path("x"), d)) for d in nh.days_between(date(2010, 1, 1), date(2026, 12, 26)))
    assert full == 12_595  # the first fetch: 6,204 days, 187 of them asked on both price paths


# ── one fetch ────────────────────────────────────────────────────────────────


def test_a_session_is_kept_whole_a_holiday_is_logged_and_nothing_is_left_half_written(tmp_path, archive, sleeps):
    monday, sunday = date(2010, 1, 4), date(2010, 1, 3)
    archive.session(tmp_path, monday)

    counts = run(tmp_path, archive, sleeps, sunday, monday)

    assert counts == nh.FetchCounts(asked=4, held=2, absent=2, failed=0)
    for want in nh.wanted(tmp_path, monday):
        assert zipfile.ZipFile(want.path).namelist() == ["file.csv"]
    assert not any(want.path.exists() for want in nh.wanted(tmp_path, sunday))
    assert log_rows(tmp_path) == [
        ("2010-01-03", "old", "absent"),
        ("2010-01-03", "bundle", "absent"),
        ("2010-01-04", "old", "held"),
        ("2010-01-04", "bundle", "held"),
    ]
    assert not list(tmp_path.rglob("*.part"))
    assert sleeps == [0.5] * 4  # one request at a time, and a pause after each


def test_a_second_fetch_asks_for_nothing_it_holds_and_nothing_the_archive_finally_lacks(tmp_path, archive, sleeps):
    archive.session(tmp_path, date(2010, 1, 4))
    run(tmp_path, archive, sleeps, date(2010, 1, 1), date(2010, 1, 5))
    asked = len(archive.calls)

    again = run(tmp_path, archive, sleeps, date(2010, 1, 1), date(2010, 1, 5))

    assert asked == 10 and len(archive.calls) == asked
    assert again == nh.FetchCounts()


def test_a_no_such_file_for_a_recent_day_is_asked_again_until_the_day_is_a_week_old(tmp_path, archive, sleeps):
    friday = TODAY - timedelta(days=2)  # asked two days later: the file may only be late
    old_friday = TODAY - timedelta(days=nh.SETTLE_DAYS)
    run(tmp_path, archive, sleeps, old_friday, old_friday)
    run(tmp_path, archive, sleeps, friday, friday)
    log = nh.read_log(tmp_path / nh.LOG_FILE)
    assert log[(old_friday, "bundle")].final and not log[(friday, "bundle")].final
    assert nh.files_of(tmp_path, old_friday, log) == ("absent", "absent")
    assert nh.files_of(tmp_path, friday, log) == ("unsettled", "unsettled")

    archive.calls.clear()
    archive.session(tmp_path, friday)  # it was published after all
    settled = run(tmp_path, archive, sleeps, old_friday, old_friday, today=TODAY + timedelta(days=1))
    later = run(tmp_path, archive, sleeps, friday, friday, today=TODAY + timedelta(days=1))

    assert settled == nh.FetchCounts() and later == nh.FetchCounts(asked=2, held=2)
    assert archive.calls == [want.url for want in nh.wanted(tmp_path, friday)]
    assert nh.files_of(tmp_path, friday, nh.read_log(tmp_path / nh.LOG_FILE)) == ("held", "held")


def test_a_recent_no_such_file_stands_once_it_is_repeated_a_week_after_the_day(tmp_path, archive, sleeps):
    saturday = TODAY - timedelta(days=1)
    run(tmp_path, archive, sleeps, saturday, saturday)
    run(tmp_path, archive, sleeps, saturday, saturday, today=saturday + timedelta(days=nh.SETTLE_DAYS))
    archive.calls.clear()

    run(tmp_path, archive, sleeps, saturday, saturday, today=saturday + timedelta(days=30))

    assert archive.calls == []
    assert nh.files_of(tmp_path, saturday, nh.read_log(tmp_path / nh.LOG_FILE)) == ("absent", "absent")


def test_a_held_file_that_was_deleted_is_asked_for_again_and_one_with_no_log_row_is_not(tmp_path, archive, sleeps):
    day = date(2015, 6, 1)
    archive.session(tmp_path, day)
    run(tmp_path, archive, sleeps, day, day)
    old, bundle = nh.wanted(tmp_path, day)
    bundle.path.unlink()
    (tmp_path / nh.LOG_FILE).unlink()
    archive.calls.clear()

    run(tmp_path, archive, sleeps, day, day)

    assert archive.calls == [bundle.url]
    assert bundle.path.exists() and old.path.exists()


def test_again_asks_once_more_for_what_the_archive_lacked_and_never_for_a_file_in_hand(tmp_path, archive, sleeps):
    lacked, held = date(2010, 5, 16), date(2010, 5, 17)
    archive.session(tmp_path, held)
    run(tmp_path, archive, sleeps, lacked, held)
    archive.calls.clear()
    assert run(tmp_path, archive, sleeps, lacked, held) == nh.FetchCounts()

    archive.session(tmp_path, lacked)
    counts = nh.fetch(tmp_path, lacked, held, today=TODAY, get=archive, sleep=sleeps.append, pause=0.5, again=True)

    assert counts == nh.FetchCounts(asked=2, held=2)
    assert archive.calls == [want.url for want in nh.wanted(tmp_path, lacked)]


# ── answers that are not a file ──────────────────────────────────────────────


def test_a_timeout_is_tried_again_after_a_growing_wait_and_then_kept(tmp_path, archive, sleeps):
    day = date(2012, 3, 1)
    old, bundle = nh.wanted(tmp_path, day)
    archive.serve(old.url, TimeoutError("timed out"), OSError("reset"), (200, zipped()))
    archive.serve(bundle.url, (200, zipped()))

    counts = run(tmp_path, archive, sleeps, day, day)

    assert counts == nh.FetchCounts(asked=2, held=2)
    assert archive.calls == [old.url] * 3 + [bundle.url]
    assert sleeps == [2.0, 4.0, 0.5, 0.5]


@pytest.mark.parametrize(
    ("answer", "detail"),
    [
        ((200, b"<html>Access Denied</html>"), "not a zip"),
        ((200, zipped()[:-40]), "not a zip"),  # cut short: the directory at the end is gone
        ((200, zipped()[:30]), "not a zip"),  # only the head of one
        ((503, b""), "HTTP 503"),
        ((403, b""), "HTTP 403"),
        (TimeoutError("timed out"), "TimeoutError: timed out"),
    ],
)
def test_what_is_not_a_whole_zip_is_a_failure_keeps_nothing_and_is_asked_again(
    tmp_path, archive, sleeps, answer, detail
):
    day = date(2012, 3, 1)
    old, bundle = nh.wanted(tmp_path, day)
    archive.serve(old.url, answer)
    archive.serve(bundle.url, (200, zipped()))

    counts = run(tmp_path, archive, sleeps, day, day)

    assert counts == nh.FetchCounts(asked=2, held=1, failed=1)
    assert archive.calls.count(old.url) == nh.ATTEMPTS
    assert not old.path.exists() and not list(tmp_path.rglob("*.part"))
    row = nh.read_log(tmp_path / nh.LOG_FILE)[(day, "old")]
    assert (row.answer, row.detail, row.asked_on) == ("failed", detail, TODAY)
    assert nh.files_of(tmp_path, day, nh.read_log(tmp_path / nh.LOG_FILE)) == ("failed", "held")

    archive.serve(old.url, (200, zipped()))
    assert run(tmp_path, archive, sleeps, day, day) == nh.FetchCounts(asked=1, held=1)


def test_a_zip_whose_member_is_damaged_is_not_kept():
    packed = zipped("a.csv", "0123456789" * 400)
    at = packed.index(b"a.csv") + len(b"a.csv") + 4
    broken = packed[:at] + bytes(b ^ 0xFF for b in packed[at : at + 8]) + packed[at + 8 :]
    stored = io.BytesIO()
    with zipfile.ZipFile(stored, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("a.csv", "0123456789" * 400)
    plain = stored.getvalue()
    at = plain.index(b"0123456789") + 100
    flipped = plain[:at] + b"X" + plain[at + 1 :]  # the directory still reads; only the member's checksum tells
    empty = io.BytesIO()
    zipfile.ZipFile(empty, "w").close()

    assert nh.zip_problem(packed) is None and nh.zip_problem(plain) is None
    assert nh.zip_problem(broken) is not None  # how it fails is the packer's business
    assert nh.zip_problem(flipped) == "damaged zip"
    assert nh.zip_problem(b"") == "not a zip"
    assert nh.zip_problem(empty.getvalue()) == "empty zip"


def test_a_404_is_the_archive_saying_no_and_is_asked_once(tmp_path, archive, sleeps):
    day = date(2012, 3, 4)
    run(tmp_path, archive, sleeps, day, day)
    assert len(archive.calls) == 2 and sleeps == [0.5, 0.5]


def test_the_fetch_stops_after_ten_files_in_a_row_fail(tmp_path, archive, sleeps):
    start = date(2011, 1, 1)
    for day in nh.days_between(start, start + timedelta(days=30)):
        for want in nh.wanted(tmp_path, day):
            archive.serve(want.url, (403, b""))

    counts = run(tmp_path, archive, sleeps, start, start + timedelta(days=30))

    assert counts == nh.FetchCounts(asked=10, failed=10, stopped=True)
    assert len(archive.calls) == 10 * nh.ATTEMPTS  # and not the 62 files of the month


def test_a_failure_between_good_answers_does_not_stop_the_fetch(tmp_path, archive, sleeps):
    start, end = date(2011, 1, 1), date(2011, 1, 31)
    for day in nh.days_between(start, end):
        old, bundle = nh.wanted(tmp_path, day)
        archive.serve(old.url, (500, b""))
        archive.serve(bundle.url, (200, zipped()))

    counts = run(tmp_path, archive, sleeps, start, end)

    assert counts == nh.FetchCounts(asked=62, held=31, failed=31)


def test_a_log_row_cut_short_is_skipped_and_its_file_asked_for_again(tmp_path, archive, sleeps, caplog):
    day = date(2014, 5, 5)
    run(tmp_path, archive, sleeps, day, day)
    log = tmp_path / nh.LOG_FILE
    log.write_text(log.read_text().rsplit("\n", 2)[0] + "\n2014-05-05,bund")
    archive.calls.clear()

    with caplog.at_level("WARNING"):
        run(tmp_path, archive, sleeps, day, day)

    assert archive.calls == [nh.wanted(tmp_path, day)[1].url]
    assert "do not read and were skipped" in caplog.text


# ── the symbol-change list ───────────────────────────────────────────────────


def the_list(rows: int) -> bytes:
    lines = ["NAME OF THE COMPANY,OLD SYMBOL,NEW SYMBOL,EFFECTIVE DATE"]
    lines += [f"Company {i} Limited,OLD{i},NEW{i},23-JAN-2023" for i in range(rows)]
    return ("\n".join(lines) + "\n").encode()


def test_the_symbol_change_list_is_saved_and_a_bad_answer_leaves_the_copy_in_hand(tmp_path, archive):
    archive.serve(nh.SYMBOL_CHANGES_URL, (200, the_list(1100)))
    assert nh.fetch_symbol_changes(tmp_path, get=archive) is None
    copy = tmp_path / nh.SYMBOL_CHANGES_FILE
    assert copy.read_bytes() == the_list(1100)

    for answer, reason in [
        ((200, b"<html>Access Denied</html>"), "the answer is not the list"),
        ((200, the_list(40)), "the answer is not the list"),  # cut off
        ((404, b""), "HTTP 404"),
        (TimeoutError("timed out"), "TimeoutError: timed out"),
    ]:
        archive.serve(nh.SYMBOL_CHANGES_URL, answer)
        assert nh.fetch_symbol_changes(tmp_path, get=archive) == reason
        assert copy.read_bytes() == the_list(1100)


# ── what a day's files amount to ─────────────────────────────────────────────

# Every pair of findings, written out: the rule is short and this is the whole of what it must say.
STATES = {
    ("kept", "index"): "session",
    ("kept", "no_index"): "missing",  # a price file and no index: one without the other
    ("kept", "many_index"): "unreadable",
    ("kept", "absent"): "missing",
    ("kept", "failed"): "missing",
    ("kept", "unreadable"): "unreadable",
    ("none_kept", "index"): "missing",  # an index and no share traded
    ("none_kept", "no_index"): "holiday",  # a day on which only gold funds traded
    ("none_kept", "many_index"): "unreadable",
    ("none_kept", "absent"): "holiday",
    ("none_kept", "failed"): "missing",
    ("none_kept", "unreadable"): "unreadable",
    ("absent", "index"): "missing",
    ("absent", "no_index"): "holiday",
    ("absent", "many_index"): "unreadable",
    ("absent", "absent"): "holiday",
    ("absent", "failed"): "missing",
    ("absent", "unreadable"): "unreadable",
    ("failed", "index"): "missing",
    ("failed", "no_index"): "missing",
    ("failed", "many_index"): "unreadable",
    ("failed", "absent"): "missing",
    ("failed", "failed"): "missing",
    ("failed", "unreadable"): "unreadable",
    ("unreadable", "index"): "unreadable",
    ("unreadable", "no_index"): "unreadable",
    ("unreadable", "many_index"): "unreadable",
    ("unreadable", "absent"): "unreadable",
    ("unreadable", "failed"): "unreadable",
    ("unreadable", "unreadable"): "unreadable",
    # a "no such file" that came too soon after the day to stand is not yet an answer
    ("too_recent", "index"): "missing",
    ("too_recent", "no_index"): "missing",
    ("too_recent", "many_index"): "unreadable",
    ("too_recent", "absent"): "missing",
    ("too_recent", "too_recent"): "missing",
    ("too_recent", "failed"): "missing",
    ("too_recent", "unreadable"): "unreadable",
    ("kept", "too_recent"): "missing",
    ("none_kept", "too_recent"): "missing",
    ("absent", "too_recent"): "missing",
    ("failed", "too_recent"): "missing",
    ("unreadable", "too_recent"): "unreadable",
    # a bundle of another day is none of this one's: the day is as it would be had the archive held none
    ("kept", "other_day"): "missing",
    ("none_kept", "other_day"): "holiday",
    ("absent", "other_day"): "holiday",
    ("failed", "other_day"): "missing",
    ("unreadable", "other_day"): "unreadable",
    ("too_recent", "other_day"): "missing",
    # the owner's row for the index stands in for a bundle the archive lacks: with a price file, a session
    ("kept", "owner_index"): "session",
    ("none_kept", "owner_index"): "missing",
    ("absent", "owner_index"): "missing",
    ("failed", "owner_index"): "missing",
    ("unreadable", "owner_index"): "unreadable",
    ("too_recent", "owner_index"): "missing",
}


def test_the_state_of_a_day_for_every_pair_of_findings():
    pairs = set(itertools.product(get_args(nh.PriceFound), get_args(nh.BundleFound)))
    assert set(STATES) == pairs and len(pairs) == 54
    assert {pair: nh.day_state(*pair) for pair in pairs} == STATES
    assert set(STATES.values()) == set(get_args(nh.State))


def test_only_a_day_with_both_files_whole_is_a_session_and_only_one_with_neither_a_holiday():
    assert [pair for pair, state in STATES.items() if state == "session"] == [
        ("kept", "index"),
        ("kept", "owner_index"),
    ]
    assert all(STATES[price, "owner_index"] == STATES[price, "index"] for price in get_args(nh.PriceFound))
    holidays = {pair for pair, state in STATES.items() if state == "holiday"}
    assert holidays == set(itertools.product(("none_kept", "absent"), ("no_index", "absent", "other_day")))
    assert all(STATES[price, "other_day"] == STATES[price, "absent"] for price in get_args(nh.PriceFound))


def test_coverage_is_written_in_date_order_reads_back_and_names_the_days_that_refuse(tmp_path):
    rows = [
        nh.coverage_row(date(2010, 1, 5), "kept", "absent"),
        nh.coverage_row(date(2010, 1, 3), "absent", "absent"),
        nh.coverage_row(date(2010, 1, 4), "kept", "index"),
        nh.coverage_row(date(2010, 1, 6), "unreadable", "index"),
    ]
    path = tmp_path / "store" / "coverage.csv"

    nh.write_coverage(path, rows)

    assert path.read_text() == (
        "day,state,price,bundle\n"
        "2010-01-03,holiday,absent,absent\n"
        "2010-01-04,session,kept,index\n"
        "2010-01-05,missing,kept,absent\n"
        "2010-01-06,unreadable,unreadable,index\n"
    )
    back = nh.read_coverage(path)
    assert back == sorted(rows, key=lambda row: row.day)
    assert [row.day.day for row in nh.gaps(back)] == [5, 6]
    first = path.read_bytes()
    nh.write_coverage(path, reversed(rows))
    assert path.read_bytes() == first  # the same days give the same bytes, whatever order they came in


def test_a_coverage_file_is_not_taken_on_trust(tmp_path):
    path = tmp_path / "coverage.csv"
    path.write_text("day,state,price,bundle\n2010-01-05,session,kept,absent\n")
    assert nh.read_coverage(path)[0].state == "missing"
    path.write_text("day,state,price,bundle\n2010-01-05,session,kept,something\n")
    with pytest.raises(KeyError):
        nh.read_coverage(path)


# ── the closing report ───────────────────────────────────────────────────────


def test_the_report_counts_days_and_names_the_ones_that_need_another_fetch(tmp_path, archive, sleeps, caplog):
    start = TODAY - timedelta(days=12)
    session, price_only, failing = start, start + timedelta(days=1), start + timedelta(days=2)
    archive.session(tmp_path, session)
    archive.serve(nh.wanted(tmp_path, price_only)[0].url, (200, zipped()))
    archive.serve(nh.wanted(tmp_path, failing)[0].url, (500, b""))
    run(tmp_path, archive, sleeps, start, TODAY - timedelta(days=1))

    with caplog.at_level("INFO"):
        settled = nh.report(tmp_path, start, TODAY - timedelta(days=1))

    assert settled is False
    assert "1 days with a price file and a bundle, 3 with neither" in caplog.text
    assert f"1 days with one and not the other: {price_only} (price file, no bundle)" in caplog.text
    assert "6 days too recent" in caplog.text
    assert f"1 days with a request that failed or was not made; run again: {failing}" in caplog.text


def test_the_report_is_settled_when_nothing_failed_even_with_recent_days_open(tmp_path, archive, sleeps):
    start = TODAY - timedelta(days=9)
    run(tmp_path, archive, sleeps, start, TODAY - timedelta(days=1))
    assert nh.report(tmp_path, start, TODAY - timedelta(days=1)) is True
    assert nh.report(tmp_path, start - timedelta(days=1), TODAY - timedelta(days=1)) is False  # a day never asked for


# ── the command ──────────────────────────────────────────────────────────────


@pytest.fixture
def command(monkeypatch, tmp_path, archive):
    """``main`` over the fake archive, with the settings a run would load and no real waiting.

    The owner's table is one with no rows: what the owner has added to the
    repository's is about the real archive, and none of it is this one's.
    """
    monkeypatch.setenv("KITE_API_KEY", "env-key")
    monkeypatch.setenv("KITE_API_SECRET", "env-secret")
    monkeypatch.setenv("NSE_FILES_DIR", str(tmp_path / "nse"))
    table = tmp_path / "no-rows.csv"
    table.write_text(",".join(nh.OVERRIDE_COLUMNS) + "\n")
    monkeypatch.setattr(nh, "OVERRIDES_TABLE", table)
    monkeypatch.setattr(nh, "http_get", archive)
    monkeypatch.setattr(nh.time, "sleep", lambda seconds: None)
    archive.serve(nh.SYMBOL_CHANGES_URL, (200, the_list(1100)))
    return tmp_path / "nse"


def test_a_build_run_by_these_tests_reads_none_of_the_rows_the_owner_has_added(command):
    assert nh.read_overrides(nh.OVERRIDES_TABLE) == nh.Overrides()
    assert nh.OVERRIDES_TABLE.resolve() != Path("docs/nse-overrides.csv").resolve()


def test_the_command_fetches_into_nse_files_dir_and_says_what_it_holds(command, archive, caplog):
    archive.session(command, date(2010, 1, 4))
    with caplog.at_level("INFO"):
        code = nh.main(["fetch", "--from", "2010-01-01", "--to", "2010-01-05"])
    assert code == 0
    assert (command / "prices" / "20100104_old.zip").exists() and (command / "bundles" / "20100104.zip").exists()
    assert (command / nh.SYMBOL_CHANGES_FILE).exists()
    assert "Asked for 10 files: 2 kept, 8 the archive does not have, 0 failed" in caplog.text
    assert "1 days with a price file and a bundle, 4 with neither" in caplog.text

    archive.calls.clear()
    assert nh.main(["fetch", "--from", "2010-01-01", "--to", "2010-01-05"]) == 0
    assert archive.calls == [nh.SYMBOL_CHANGES_URL]  # the list is asked for every time: it grows
    assert nh.main(["fetch", "--from", "2010-01-01", "--to", "2010-01-05", "--again"]) == 0
    assert len(archive.calls) == 2 + 8  # the list again, and the eight files the archive had said it lacks


def test_the_command_never_asks_for_today_and_ends_at_yesterday_by_default(command, archive):
    today = nh.datetime.now(nh.IST).date()
    assert nh.main(["fetch", "--from", (today - timedelta(days=2)).isoformat()]) == 0
    asked = "".join(archive.calls)
    assert f"{today:%Y%m%d}" not in asked and f"PR{today:%d%m%y}" not in asked
    assert f"PR{today - timedelta(days=1):%d%m%y}" in asked
    archive.calls.clear()
    assert nh.main(["fetch", "--from", today.isoformat(), "--to", today.isoformat()]) == 2
    assert archive.calls == []


@pytest.mark.parametrize(
    "argv",
    [
        ["fetch", "--from", "2010-01-05", "--to", "2010-01-04"],
        ["fetch", "--from", "2010-01-04", "--to", "2010-01-05", "--pause", "0.05"],
    ],
)
def test_the_command_refuses_a_range_that_runs_backwards_and_a_pause_too_short(command, archive, argv):
    assert nh.main(argv) == 2
    assert archive.calls == []


def test_the_command_ends_with_1_when_a_file_failed_or_the_list_did_not_come(command, archive):
    archive.serve(nh.wanted(command, date(2010, 1, 4))[0].url, (500, b""))
    assert nh.main(["fetch", "--from", "2010-01-04", "--to", "2010-01-04"]) == 1
    archive.serve(nh.wanted(command, date(2010, 1, 4))[0].url, (200, zipped()))
    assert nh.main(["fetch", "--from", "2010-01-04", "--to", "2010-01-04"]) == 0
    archive.serve(nh.SYMBOL_CHANGES_URL, (503, b""))
    assert nh.main(["fetch", "--from", "2010-01-04", "--to", "2010-01-04"]) == 1


@pytest.mark.filterwarnings("ignore:.*found in sys.modules:RuntimeWarning")
def test_run_with_python_m_the_command_still_logs_as_the_package(command, archive, monkeypatch, caplog):
    """As ``__main__`` a logger named by ``__name__`` is outside the package's, and its INFO lines are dropped."""
    serve_day(archive, command, date(2010, 1, 4), old_price_file(INFY, isin=False), bundle(NIFTY_2010))
    assert nh.main(["fetch", "--from", "2010-01-04", "--to", "2010-01-04"]) == 0
    caplog.clear()
    monkeypatch.setattr(sys, "argv", ["nse_history", "build"])
    with caplog.at_level("INFO"), pytest.raises(SystemExit) as stopped:
        runpy.run_module("stocks_on_the_move.nse_history", run_name="__main__")
    assert stopped.value.code == 0
    said = [record for record in caplog.records if "Built the store" in record.getMessage()]
    assert said and {record.name for record in caplog.records} == {"stocks_on_the_move.nse_history"}


def test_the_command_needs_the_settings_and_says_which_is_missing(monkeypatch, capsys):
    monkeypatch.delenv("KITE_API_KEY", raising=False)
    monkeypatch.delenv("KITE_API_SECRET", raising=False)
    assert nh.main(["fetch", "--from", "2010-01-04", "--to", "2010-01-04"]) == 2


# ── never part of a run ──────────────────────────────────────────────────────


def package_imports(path: Path) -> set[str]:
    """The modules of this package that ``path`` imports, by their first name under it."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("stocks_on_the_move"):
            parts = node.module.split(".")
            found.update([parts[1]] if len(parts) > 1 else [alias.name for alias in node.names])
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if parts[0] == "stocks_on_the_move" and len(parts) > 1:
                    found.add(parts[1])
    return found


def test_the_module_reaches_neither_the_broker_nor_a_ledger_nor_kite():
    assert package_imports(SRC / "nse_history.py") == {"logging_setup", "settings", "files"}
    assert package_imports(SRC / "files.py") == set()  # the lock's module brings nothing with it (ADR-060)
    names = {
        alias.name.split(".")[0]
        for node in ast.walk(ast.parse((SRC / "nse_history.py").read_text()))
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert "kiteconnect" not in names


def brought_in_by(name: str) -> set[str]:
    """Every module of this package that importing ``name`` brings in, itself among them."""
    seen: set[str] = set()
    todo = [name]
    while todo:
        one = todo.pop()
        if one in seen:
            continue
        seen.add(one)
        files = [SRC / f"{one}.py"] if (SRC / f"{one}.py").is_file() else sorted((SRC / one).rglob("*.py"))
        for file in files:
            todo.extend(package_imports(file))
    return seen


def test_only_the_harness_imports_the_module_and_neither_a_run_nor_the_console_brings_it_in():
    """ADR-039: never part of a run. Only ``backtest run --source nse`` reads a store."""
    others = [py for py in sorted(SRC.rglob("*.py")) if py.name != "nse_history.py"]
    assert len(others) > 15
    assert [py.name for py in others if "nse_history" in package_imports(py)] == ["backtest.py"]
    # the two commands the package installs: the weekly run and the console
    run, console = brought_in_by("momentum"), brought_in_by("ui")
    assert {"pipeline", "rules", "broker", "candles", "universe"} <= run and "ui" in console and len(console) > 3
    assert not {"backtest", "nse_history"} & (run | console)
    assert {"backtest", "nse_history", "pipeline"} <= brought_in_by("backtest")  # and the walk does find them


# ── what a file holds (step 3) ───────────────────────────────────────────────

OLD_HEAD_2010 = "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,"
OLD_HEAD = OLD_HEAD_2010 + "TOTALTRADES,ISIN,"
NEW_HEAD = (
    "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,StrkPric,OptnTp,"
    "FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,"
    "ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,Rmks,Rsvd1,Rsvd2,Rsvd3,Rsvd4"
)
PD_HEAD = (
    "MKT,SERIES,SYMBOL,SECURITY,PREV_CL_PR,OPEN_PRICE,HIGH_PRICE,LOW_PRICE,CLOSE_PRICE,NET_TRDVAL,NET_TRDQTY,"
    "IND_SEC,CORP_IND,TRADES,HI_52_WK,LO_52_WK"
)
# symbol, series, open, high, low, close, previous close, volume, turnover, ISIN
INFY = ("INFY", "EQ", "2610", "2648.9", "2600.5", "2640.15", "2606.1", "1123456", "2954321987.6", "INE009A01021")
SUZLON = ("SUZLON", "BE", "88.5", "90", "88.05", "89.6", "88.4", "5567", "498034.2", "INE040H01021")
GOLDBEES = ("GOLDBEES", "EQ", "1650", "1658", "1645", "1652.3", "1649", "9000", "14870700", "INF732E01102")
BOND = ("NHAI", "N1", "n/a", "n/a", "n/a", "1051", "1050", "12", "12612", "INE906B07CB9")  # debt: never read


def old_price_file(*rows, isin: bool = True) -> bytes:
    lines = [OLD_HEAD if isin else OLD_HEAD_2010]
    for sym, series, o, h, low, c, prev, qty, val, code in rows:
        tail = f"4-JAN-2010,{'107,' + code + ',' if isin else ''}"
        lines.append(f"{sym},{series},{o},{h},{low},{c},{c},{prev},{qty},{val},{tail}")
    return zipped("cm04JAN2010bhav.csv", "\n".join(lines) + "\n")


def new_price_file(*rows, segment: str = "CM") -> bytes:
    lines = [NEW_HEAD]
    for sym, series, o, h, low, c, prev, qty, val, code in rows:
        lines.append(
            f"2026-12-22,2026-12-22,{segment},NSE,STK,19277,{code},{sym},{series},,,,,NAME,{o},{h},{low},{c},{c},{prev},"
            f",{c},,,{qty},{val},1297,F1,1,,,,,"
        )
    return zipped("BhavCopy_NSE_CM_0_0_0_20261222_F_0000.csv", "\n".join(lines) + "\n")


BC_HEAD = "SERIES,SYMBOL,SECURITY,RECORD_DT,BC_STRT_DT,BC_END_DT,EX_DT,ND_STRT_DT,ND_END_DT,PURPOSE"


def record_file(*records, head: str = BC_HEAD) -> str:
    """A bundle's corporate-action file: a dividend, a bond's interest, then (symbol, ex-date, wording[, series]).

    A date is written as NSE wrote it until 2025, 14/01/2010; a string goes in as it is, and ``None`` is a blank.
    A fifth entry is the record date, which is the ex-date when it is not given.
    """
    lines = [
        head,
        "EQ,INFY,INFOSYS LIMITED,08/01/2010,,,07/01/2010,,,INTERIM DIVIDEND-RS.10/-",
        "N1,NHAI,NHAI 8.2% TAX FREE, SR 1,25/01/2010,,,22/01/2010,,,INTEREST PAYMENT",  # a comma in its name
        "",
    ]
    for symbol, ex, wording, *more in records:
        when, recorded = (
            day.strftime("%d/%m/%Y") if isinstance(day, date) else day or ""
            for day in (ex, more[1] if more[1:] else ex)
        )
        lines.append(f"{more[0] if more else 'EQ'},{symbol},A NAME,{recorded},,,{when},,,{wording}")
    return "\n".join(lines) + "\n"


MCAP_HEAD = (
    "Trade Date,Symbol,Series,Security Name,Category,Last Trade Date,Face Value(Rs.),Issue Size,"
    "Close Price/Paid up value(Rs.),Market Cap(Rs.)              "
)


def mcap_file(faces: dict[str, str], head: str = MCAP_HEAD) -> str:
    lines = [head]
    for symbol, face in faces.items():
        lines.append(
            f"05 JUL 2024,{symbol},EQ,A NAME      ,Listed    ,05 JUL 2024,          {face},  352865,  224.70,  7929.45 "
        )
    return "\n".join(lines) + "\n"


def bundle(
    *index_rows,
    member: str = "Pd040110.csv",
    head: str = PD_HEAD,
    bc: str | None = record_file(),
    mcap: str | None = None,
) -> bytes:
    """A PR bundle: its price file with the index rows given, two other indices, a security, and files beside it.

    ``bc`` is its corporate-action file, or ``None`` for a bundle without one; ``mcap`` its market-capitalisation
    file, which the bundles of the first years do not have.
    """
    lines = [head]
    for name, o, h, low, c in index_rows:
        lines.append(
            f"Y, , ,{name},5201.05,{o},{h},{low},{c},149785471057.22,903330835.00,Y, ,6399108.00,5238.45,2539.45"
        )
    lines.append(
        "Y, , ,NIFTY50 EQL Wgt,     20229.15,     20271.30,     20307.85,     20133.40,     20180.45,0,0,Y, ,0,.00,.00"
    )
    lines.append("Y, , ,CNX Nifty Junior,10382.7,10372.4,10525.2,10372.4,10508,0.00,0.00,Y, ,0.00,10525.20,3587.60")
    # a security is never the index, whatever its name
    lines.append(" ,EQ,NIFTY50,Nifty 50,2606.1,2610,2648.9,2600.5,2640.15,2954321987.6,1123456,N, ,52311,2648.9,1102.3")
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Readme.txt", "what the files are")
        archive.writestr("Pr040110.csv", "MKT,SERIES,SYMBOL\nY, , \n")  # another file whose name begins with P
        archive.writestr(member, "\n".join(lines) + "\n")
        archive.writestr("bh040110.csv", "SYMBOL,SERIES\nINFY,EQ\n")  # another file whose name begins with b
        if bc is not None:
            archive.writestr("Bc040110.csv", bc)
        if mcap is not None:
            archive.writestr("MCAP05072024.csv", mcap)
    return body.getvalue()


def renamed(body: bytes, old: str, new: str) -> bytes:
    """The same zip with ``old`` in the names of its files made ``new``."""
    with zipfile.ZipFile(io.BytesIO(body)) as before:
        files = [(info.filename, before.read(info)) for info in before.infolist()]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as after:
        for name, data in files:
            after.writestr(name.replace(old, new), data)
    return out.getvalue()


def named_for(body: bytes, day: date) -> bytes:
    """A bundle of ``bundle`` with its files named for ``day``, as the archive names the files of each day."""
    return renamed(renamed(body, "040110", f"{day:%d%m%y}"), "05072024", f"{day:%d%m%Y}")


NIFTY_2010 = ("S&P CNX Nifty", "5200.9", "5238.45", "5167.1", "5232.2")
NIFTY_2026 = ("Nifty 50", "     25570.90", "     25609.55", "     25247.85", "     25465.20")


def on_disk(tmp_path: Path, body: bytes, name: str = "file.zip") -> Path:
    path = tmp_path / name
    path.write_bytes(body)
    return path


def test_the_old_format_reads_with_and_without_an_isin_and_passes_over_what_is_not_equity(tmp_path):
    early = nh.read_price_rows(on_disk(tmp_path, old_price_file(INFY, SUZLON, BOND, isin=False)))
    later = nh.read_price_rows(on_disk(tmp_path, old_price_file(INFY, SUZLON, BOND)))

    assert [(row.symbol, row.series, row.isin) for row in early] == [("INFY", "EQ", ""), ("SUZLON", "BE", "")]
    assert [(row.symbol, row.isin) for row in later] == [("INFY", "INE009A01021"), ("SUZLON", "INE040H01021")]
    assert later[0] == nh.PriceRow(
        "INFY", "EQ", "INE009A01021", 2610.0, 2648.9, 2600.5, 2640.15, 2606.1, 1123456, 2954321987.6
    )


def test_the_new_format_gives_the_rows_the_old_one_gives_for_the_same_day(tmp_path):
    old = nh.read_price_rows(on_disk(tmp_path, old_price_file(INFY, SUZLON, GOLDBEES, BOND), "old.zip"))
    new = nh.read_price_rows(on_disk(tmp_path, new_price_file(INFY, SUZLON, GOLDBEES, BOND), "new.zip"))
    assert old == new and len(new) == 3
    assert nh.read_price_rows(on_disk(tmp_path, new_price_file(INFY, segment="FO"))) == []


def test_a_row_that_closed_at_zero_is_not_a_candle(tmp_path):
    untraded = ("IDLE", "EQ", "0", "0", "0", "0", "12.5", "0", "0", "INE000A01010")
    assert [row.symbol for row in nh.read_price_rows(on_disk(tmp_path, old_price_file(untraded, INFY)))] == ["INFY"]


@pytest.mark.parametrize(
    ("body", "said"),
    [
        (zipped("cm.csv", "NAME,VALUE\nx,1\n"), "the header is not a price file's"),
        (zipped("readme.txt", "no csv here"), "holds no CSV"),
        (b"<html>Access Denied</html>", "BadZipFile"),
        (
            old_price_file(("INFY", "EQ", "2610", "n/a", "2600.5", "2640.15", "2606.1", "1", "2", "INE009A01021")),
            "the high",
        ),
        (zipped("cm.csv", OLD_HEAD + "\nINFY,EQ,2610\n"), "a row of 3 cells"),
    ],
)
def test_a_price_file_that_does_not_read_is_unreadable_and_never_guessed_at(tmp_path, body, said):
    with pytest.raises(nh.Unreadable, match=said):
        nh.read_price_rows(on_disk(tmp_path, body))


def row_of(symbol: str, isin: str = "") -> nh.PriceRow:
    return nh.PriceRow(symbol, "EQ", isin, 10.0, 10.0, 10.0, 10.0, 10.0, 1, 10.0)


def test_each_row_is_classed_by_itself_a_fund_by_its_isin_an_entitlement_by_its_symbol():
    day, no_table = date(2020, 6, 1), frozenset[str]()
    assert nh.is_company(row_of("INFY", "INE009A01021"), day, no_table)
    assert nh.is_company(row_of("PARTLY", "IN9155A01020"), day, no_table)  # partly paid shares
    assert nh.is_company(row_of("NOISIN"), day, no_table)  # a row with no ISIN is kept
    assert not nh.is_company(row_of("GOLDBEES", "INF732E01102"), day, no_table)
    for entitlement in ("RELIANCE-RE", "SEPC-RE1", "SEPC-RE3", "M&MFIN-RE1"):
        assert not nh.is_company(row_of(entitlement, "INE002A20018"), day, no_table)
    for company in ("BAJAJ-AUTO", "MCDOWELL-N", "MRO-TEK", "RELIANCE", "CORE", "SHREERAMA"):
        assert nh.is_company(row_of(company, "INE917I01010"), day, no_table)


def test_before_the_files_carry_an_isin_a_fund_is_known_by_the_table_and_only_then():
    table = frozenset({"GOLDBEES"})
    last_without, first_with = nh.FIRST_ISIN_DAY - timedelta(days=1), nh.FIRST_ISIN_DAY
    assert not nh.is_company(row_of("GOLDBEES"), last_without, table)
    assert nh.is_company(row_of("INFY"), last_without, table)
    assert nh.is_company(row_of("GOLDBEES"), first_with, table)  # from here each row's own ISIN speaks
    assert not nh.is_company(row_of("GOLDBEES", "INF732E01102"), first_with, table)


def test_the_table_in_the_repository_names_32_funds_each_with_the_file_that_shows_it():
    with nh.FUNDS_TABLE.open() as handle:
        lines = handle.read().splitlines()
    assert lines[0] == "symbol,isin,first_file"
    rows = [line.split(",") for line in lines[1:]]
    assert len(rows) == 32 and [row[0] for row in rows] == sorted(row[0] for row in rows)
    assert all(isin.startswith("INF") and date.fromisoformat(day) >= nh.FIRST_ISIN_DAY for _, isin, day in rows)
    assert nh.read_funds_table() == frozenset(row[0] for row in rows)
    with pytest.raises(FileNotFoundError, match="run from the checkout"):
        nh.read_funds_table(Path("no/such/table.csv"))


@pytest.mark.parametrize(
    ("row", "member"),
    [
        (NIFTY_2010, "Pd040110.csv"),
        (("CNX Nifty", "8284.5", "8326.45", "8269.15", "8295.45"), "Pd020415.csv"),
        (NIFTY_2026, "pd22122026.csv"),
        (("NIFTY 50", "7788.05", "7800.95", "7721.20", "7741.00"), "PD060116.CSV"),
        (("Nifty  50 ", "7788.05", "7800.95", "7721.20", "7741.00"), "Pd060116.csv"),
    ],
)
def test_the_index_row_is_found_under_each_of_its_three_names_and_no_other(tmp_path, row, member):
    found = nh.read_index_rows(on_disk(tmp_path, bundle(row, member=member)))
    assert len(found) == 1
    assert found[0].name == " ".join(row[0].split())
    assert (found[0].open, found[0].high, found[0].low, found[0].close) == tuple(float(text) for text in row[1:])


def test_a_bundle_with_no_index_row_gives_none_and_one_with_two_that_differ_gives_both(tmp_path):
    assert nh.read_index_rows(on_disk(tmp_path, bundle())) == []  # the equal-weight and the junior index are not it
    assert len(nh.read_index_rows(on_disk(tmp_path, bundle(NIFTY_2010, ("Nifty 50", "1", "2", "0.5", "1.5"))))) == 2
    by_a_close = (*NIFTY_2010[:4], "5232.25")
    assert len(nh.read_index_rows(on_disk(tmp_path, bundle(NIFTY_2010, by_a_close)))) == 2


def test_the_same_index_row_twice_is_one_row(tmp_path):
    """NSE's bundle of 2022-03-07 holds the NIFTY 50's row twice, the same in every column."""
    once = nh.read_index_rows(on_disk(tmp_path, bundle(NIFTY_2026)))
    assert nh.read_index_rows(on_disk(tmp_path, bundle(NIFTY_2026, NIFTY_2026, NIFTY_2026))) == once
    assert len(once) == 1


@pytest.mark.parametrize(
    ("member", "day", "own"),
    [
        ("Pd040110.csv", date(2010, 1, 4), True),
        ("PD060116.CSV", date(2016, 1, 6), True),
        ("pd22122026.csv", date(2026, 12, 22), True),  # the year in four figures, as the bundles of 2026 have it
        ("Pd040624.csv", date(2024, 6, 4), True),
        ("Pd040624.csv", date(2024, 4, 6), False),  # the 4th of June, which the archive gives for the 6th of April
        ("Pd020119.csv", date(2018, 1, 2), False),  # and 2019-01-02, which it gives for 2018-01-02
        ("pd22122026.csv", date(2026, 12, 21), False),
        ("Pd.csv", date(2010, 1, 4), False),
        ("Pd0401100.csv", date(2010, 1, 4), False),
    ],
)
def test_a_bundles_file_is_read_for_a_day_only_when_it_is_named_for_it(tmp_path, member, day, own):
    path = on_disk(tmp_path, bundle(NIFTY_2010, member=member))
    assert len(nh.read_index_rows(path)) == 1  # with no day given the name is not looked at
    if own:
        assert len(nh.read_index_rows(path, day)) == 1
    else:
        with pytest.raises(nh.OtherDay, match=f"file.zip holds {member}, a file of another day"):
            nh.read_index_rows(path, day)


def test_the_records_and_the_face_values_are_read_for_a_day_only_from_files_named_for_it(tmp_path):
    faces = mcap_file({"ACME": "10"})
    day, other = date(2010, 1, 4), date(2010, 1, 5)
    path = on_disk(tmp_path, named_for(bundle(NIFTY_2010, mcap=faces), day))
    assert nh.read_records(path, day) == [] and nh.read_face_values(path, day) == {"ACME": F(10)}
    for read in (nh.read_records, nh.read_face_values):
        with pytest.raises(nh.OtherDay):
            read(path, other)
    assert nh.read_face_values(on_disk(tmp_path, bundle(NIFTY_2010)), other) == {}  # no such file, of any day
    assert nh.read_index_rows(on_disk(tmp_path, zipped("Readme.txt", "no price file"))) == []


@pytest.mark.parametrize(
    ("body", "said"),
    [
        (bundle(("Nifty 50", "25570.90", "-", "25247.85", "25465.20")), "an index price"),
        (bundle(NIFTY_2026, head="MKT,SERIES,SYMBOL,SECURITY,PREV_CL_PR"), "the header of its price file"),
        (b"PK\x03\x04 cut short", "BadZipFile"),
    ],
)
def test_a_bundle_whose_price_file_does_not_read_is_unreadable(tmp_path, body, said):
    with pytest.raises(nh.Unreadable, match=said):
        nh.read_index_rows(on_disk(tmp_path, body))


# ── the calendar and the index, built ────────────────────────────────────────

FUNDS = frozenset({"GOLDBEES"})
# The NIFTY 50 of 2018-01-02 as NSE's daily index file gives it: the archive holds no bundle of the day's own.
OWNER = nh.IndexRow("Nifty 50", 10477.55, 10495.2, 10404.65, 10442.2)
STORE_FILES = [
    "companies.csv",
    "coverage.csv",
    "factors.csv",
    "index.csv",
    "link-notes.csv",
    "links.csv",
    "manifest.json",
    "record-notes.csv",
    "records-waiting.csv",
]


def store_bytes(store: Path) -> dict[str, bytes]:
    """Every file of a store by its path within it, the candle files among them."""
    files = sorted(path for path in store.rglob("*") if path.is_file())
    return {path.relative_to(store).as_posix(): path.read_bytes() for path in files}


def sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def manifest(files_dir: Path) -> dict:
    return json.loads((files_dir / "store" / nh.MANIFEST_FILE).read_text())


def candles(files_dir: Path) -> dict[int, list[str]]:
    """The rows of each candle file of the store, by the company id it is named for."""
    found = {}
    for path in (files_dir / "store" / nh.CANDLES_DIR).iterdir():
        head, *rows = path.read_text().splitlines()
        assert head == "date,open,high,low,close,volume,symbol,series"
        found[int(path.stem)] = rows
    return dict(sorted(found.items()))


def serve_day(
    archive: FakeArchive, files_dir: Path, day: date, price: bytes | None, pr: bytes | None, *, of: date | None = None
) -> None:
    """What the archive holds for one day: a price file on every price path asked, a bundle, either, or neither.

    The bundle's files are named for the day, or for ``of`` where the archive holds another day's in its place.
    """
    for want in nh.wanted(files_dir, day):
        body = pr if want.kind == "bundle" else price
        if body is not None and want.kind == "bundle" and zipfile.is_zipfile(io.BytesIO(body)):
            body = named_for(body, of or day)
        if body is not None:
            archive.serve(want.url, (200, body))


@pytest.fixture
def week(tmp_path, archive, sleeps):
    """Seven days of 2010 fetched from the fake archive: every state a day can have, and two plain holidays."""
    days = {
        "session": date(2010, 5, 10),
        "second": date(2010, 5, 11),
        "price_only": date(2010, 5, 12),
        "damaged": date(2010, 5, 13),
        "two_rows": date(2010, 5, 14),
        "saturday": date(2010, 5, 15),
        "gold_only": date(2010, 5, 16),  # a Sunday on which only gold funds traded
    }
    gold = ("GOLDBEES", "EQ", "1650", "1658", "1645", "1652.3", "1649", "9000", "14870700", "")
    serve_day(archive, tmp_path, days["session"], old_price_file(INFY, SUZLON, gold, isin=False), bundle(NIFTY_2010))
    serve_day(
        archive,
        tmp_path,
        days["second"],
        old_price_file(INFY, isin=False),
        bundle(("S&P CNX Nifty", "5232", "5260.5", "5221", "5250.1")),
    )
    serve_day(archive, tmp_path, days["price_only"], old_price_file(INFY, isin=False), None)
    serve_day(archive, tmp_path, days["damaged"], zipped("cm.csv", "NAME,VALUE\nx,1\n"), bundle(NIFTY_2010))
    two = bundle(NIFTY_2010, ("Nifty 50", "5200.9", "5238.45", "5167.1", "5232.25"))  # which close is the index's?
    serve_day(archive, tmp_path, days["two_rows"], old_price_file(INFY, isin=False), two)
    serve_day(archive, tmp_path, days["gold_only"], old_price_file(gold, isin=False), bundle())
    run(tmp_path, archive, sleeps, days["session"], days["gold_only"])
    return tmp_path, days


def test_each_day_of_the_week_gets_its_state_from_what_its_files_hold(week):
    files_dir, days = week
    built = nh.build(files_dir, days["session"], days["gold_only"], funds_before_isin=FUNDS)

    assert (files_dir / nh.REFUSED_FILE).read_text() == (
        "day,state,price,bundle\n"
        "2010-05-10,session,kept,index\n"
        "2010-05-11,session,kept,index\n"
        "2010-05-12,missing,kept,absent\n"
        "2010-05-13,unreadable,unreadable,index\n"
        "2010-05-14,unreadable,kept,many_index\n"
        "2010-05-15,holiday,absent,absent\n"
        "2010-05-16,holiday,none_kept,no_index\n"
    )
    assert built.sessions == 2 and [row.day.day for row in built.refused] == [12, 13, 14]


def test_an_incomplete_range_is_refused_and_says_how_far_it_is_whole(week):
    files_dir, days = week
    built = nh.build(files_dir, days["session"], days["gold_only"], funds_before_isin=FUNDS)

    assert built.written is False and built.whole_to == days["second"]
    assert (files_dir / nh.REFUSED_FILE).exists()  # the refusal can be read
    assert not (files_dir / "store").exists()
    first_is_a_gap = nh.build(files_dir, days["price_only"], days["gold_only"], funds_before_isin=FUNDS)
    assert first_is_a_gap.written is False and first_is_a_gap.whole_to is None


def test_a_whole_range_is_built_with_the_index_as_the_bundles_printed_it(week):
    files_dir, days = week
    built = nh.build(files_dir, days["session"], days["second"], funds_before_isin=FUNDS)

    assert built.written and built.refused == [] and built.whole_to == days["second"]
    assert (files_dir / "store" / "index.csv").read_text() == (
        "date,open,high,low,close,name\n"
        "2010-05-10,5200.90,5238.45,5167.10,5232.20,S&P CNX Nifty\n"
        "2010-05-11,5232.00,5260.50,5221.00,5250.10,S&P CNX Nifty\n"
    )
    weekend = nh.build(files_dir, days["saturday"], days["gold_only"], funds_before_isin=FUNDS)
    assert weekend.written and weekend.sessions == 0  # two holidays are a whole range, with no session in it


def test_allow_gaps_builds_over_the_days_it_names_and_leaves_them_out_of_the_index(week):
    files_dir, days = week
    built = nh.build(files_dir, days["session"], days["gold_only"], funds_before_isin=FUNDS, allow_gaps=True)

    assert built.written and len(built.refused) == 3
    assert (files_dir / "store" / "index.csv").read_text().count("\n") == 3  # the header and the two sessions
    # nor is a row of a day that is no session a candle: INFY's file holds the two sessions and no more
    assert built.candles == 3 and candles(files_dir) == {
        1: [
            "2010-05-10,2610.00,2648.90,2600.50,2640.15,1123456,INFY,EQ",
            "2010-05-11,2610.00,2648.90,2600.50,2640.15,1123456,INFY,EQ",
        ],
        2: ["2010-05-10,88.50,90.00,88.05,89.60,5567,SUZLON,BE"],
    }


def test_a_build_that_refuses_leaves_the_store_of_the_last_good_build_as_it_was(week):
    files_dir, days = week
    store = files_dir / "store"
    nh.build(files_dir, days["session"], days["second"], funds_before_isin=FUNDS)
    good = store_bytes(store)

    refused = nh.build(files_dir, days["session"], days["gold_only"], funds_before_isin=FUNDS)

    assert refused.written is False and refused.manifest == ""
    assert store_bytes(store) == good and "candles/1.csv" in good
    assert (files_dir / nh.REFUSED_FILE).read_text().count("\n") == 8  # the header and the seven days it looked at

    nh.build(files_dir, days["session"], days["second"], funds_before_isin=FUNDS)
    assert not (files_dir / nh.REFUSED_FILE).exists()  # a good build takes the last refusal away


def test_a_build_replaces_the_store_whole_so_no_file_of_an_earlier_one_stays(week):
    files_dir, days = week
    store = files_dir / "store"
    nh.build(files_dir, days["session"], days["second"], funds_before_isin=FUNDS)
    (store / "left-by-an-earlier-build.csv").write_text("stale\n")
    (store / "candles" / "99.csv").write_text("stale\n")
    (files_dir / nh.BUILDING_DIR).mkdir()  # and a build that was cut short
    (files_dir / nh.BUILDING_DIR / "half.csv").write_text("half\n")

    nh.build(files_dir, days["session"], days["session"], funds_before_isin=FUNDS)

    assert sorted(store_bytes(store)) == ["candles/1.csv", "candles/2.csv", *STORE_FILES]
    assert (store / "coverage.csv").read_text().count("\n") == 2 and not (files_dir / nh.BUILDING_DIR).exists()


def test_the_same_files_build_the_same_bytes(week):
    files_dir, days = week
    store = files_dir / "store"
    nh.build(files_dir, days["session"], days["second"], funds_before_isin=FUNDS)
    first = store_bytes(store)
    (files_dir / nh.LOG_FILE).write_text((files_dir / nh.LOG_FILE).read_text().replace(TODAY.isoformat(), "2027-03-01"))
    nh.build(files_dir, days["session"], days["second"], funds_before_isin=FUNDS)
    assert store_bytes(store) == first
    assert sorted(first) == ["candles/1.csv", "candles/2.csv", *STORE_FILES]


def test_without_the_table_a_fund_of_2010_would_make_a_session_of_a_day_no_company_traded(week):
    files_dir, days = week
    with_table = nh.build(files_dir, days["gold_only"], days["gold_only"], funds_before_isin=FUNDS)
    without = nh.build(files_dir, days["gold_only"], days["gold_only"], funds_before_isin=frozenset())
    assert with_table.coverage[0].price == "none_kept" and without.coverage[0].price == "kept"
    assert (with_table.coverage[0].state, without.coverage[0].state) == ("holiday", "missing")


def test_a_day_never_asked_for_and_a_no_too_recent_to_stand_are_both_missing(tmp_path, archive, sleeps):
    recent = TODAY - timedelta(days=2)
    run(tmp_path, archive, sleeps, recent, recent)
    built = nh.build(tmp_path, recent - timedelta(days=1), recent, funds_before_isin=FUNDS)
    assert [(row.state, row.price, row.bundle) for row in built.coverage] == [
        ("missing", "failed", "failed"),
        ("missing", "too_recent", "too_recent"),
    ]


def test_where_both_formats_are_held_the_old_one_is_read_and_the_new_one_when_it_is_alone(tmp_path, archive, sleeps):
    day = date(2024, 7, 5)
    old, new, pr = nh.wanted(tmp_path, day)
    archive.serve(old.url, (200, old_price_file(INFY)))
    archive.serve(new.url, (200, new_price_file(SUZLON)))
    archive.serve(pr.url, (200, named_for(bundle(NIFTY_2026), day)))
    run(tmp_path, archive, sleeps, day, day)

    assert nh.price_file(tmp_path, day) == old.path
    old.path.unlink()
    assert nh.price_file(tmp_path, day) == new.path
    assert nh.build(tmp_path, day, day, funds_before_isin=FUNDS).sessions == 1
    new.path.unlink()
    assert nh.price_file(tmp_path, day) is None


def test_the_build_command_takes_its_range_from_what_was_fetched_and_says_why_it_refuses(command, archive, caplog):
    serve_day(archive, command, date(2010, 1, 4), old_price_file(INFY, isin=False), bundle(NIFTY_2010))
    serve_day(archive, command, date(2010, 1, 5), old_price_file(INFY, isin=False), None)
    assert nh.main(["build"]) == 1  # nothing fetched yet
    assert nh.main(["fetch", "--from", "2010-01-02", "--to", "2010-01-05"]) == 0

    with caplog.at_level("INFO"):
        assert nh.main(["build"]) == 1
    assert "2010-01-02 to 2010-01-05: 1 sessions, 2 holidays, 1 missing, 0 unreadable" in caplog.text
    assert "1 days are neither a session nor a holiday: 2010-01-05 (missing: kept, absent)" in caplog.text
    assert "The range is whole to 2010-01-04: pass --to 2010-01-04, or --allow-gaps" in caplog.text
    assert not (command / "store").exists()

    assert nh.main(["build", "--to", "2010-01-04"]) == 0
    assert (command / "store" / "index.csv").read_text().splitlines()[1] == (
        "2010-01-04,5200.90,5238.45,5167.10,5232.20,S&P CNX Nifty"
    )
    assert nh.main(["build", "--allow-gaps"]) == 0
    assert nh.main(["build", "--from", "2010-01-05", "--to", "2010-01-04"]) == 2


def test_the_build_command_ends_before_the_days_too_recent_to_call_and_says_when_they_settle(command, archive, caplog):
    today = nh.datetime.now(nh.IST).date()
    session = today - timedelta(days=9)
    serve_day(archive, command, session, new_price_file(INFY), bundle(NIFTY_2026))
    assert nh.main(["fetch", "--from", session.isoformat()]) == 0  # eight days of "no such file" follow it

    with caplog.at_level("INFO"):
        assert nh.main(["build"]) == 0

    whole_to, first_open = today - timedelta(days=nh.SETTLE_DAYS), today - timedelta(days=nh.SETTLE_DAYS - 1)
    assert f"Ending at {whole_to}: 6 later days were asked for too soon" in caplog.text
    assert (
        f"A fetch on or after {today - timedelta(days=1) + timedelta(days=nh.SETTLE_DAYS)} settles them" in caplog.text
    )
    assert f"{session} to {whole_to}: 1 sessions, 2 holidays, 0 missing, 0 unreadable" in caplog.text
    assert (command / "store" / "coverage.csv").read_text().count("\n") == 4

    caplog.clear()
    with caplog.at_level("INFO"):
        assert nh.main(["build", "--to", first_open.isoformat()]) == 1  # asked for by name, it is refused by name
    assert f"{first_open} (missing: too_recent, too_recent)" in caplog.text
    assert (command / "store" / "coverage.csv").read_text().count("\n") == 4  # and the store is as it was

    assert nh.main(["build", "--from", first_open.isoformat()]) == 1
    assert f"Nothing to build yet: every day fetched from {first_open} is too recent" in caplog.text


# ── one command for both, and one at a time (ADR-060) ────────────────────────


def sessions_to_yesterday(archive: FakeArchive, files_dir: Path, *, days: int = 9) -> tuple[date, date]:
    """Every day from ``days`` ago to yesterday is a session on the archive. The first of them, and yesterday."""
    yesterday = nh.datetime.now(nh.IST).date() - timedelta(days=1)
    first = yesterday - timedelta(days=days - 1)
    for day in nh.days_between(first, yesterday):
        serve_day(archive, files_dir, day, new_price_file(INFY), bundle(NIFTY_2026))
    return first, yesterday


def test_an_update_fetches_what_is_missing_to_yesterday_and_builds_the_store(command, archive, caplog):
    first, yesterday = sessions_to_yesterday(archive, command)
    assert nh.main(["fetch", "--from", first.isoformat(), "--to", (first + timedelta(days=1)).isoformat()]) == 0
    archive.calls.clear()
    with caplog.at_level("INFO"):
        assert nh.main(["update"]) == 0
    assert len(archive.calls) == 1 + 2 * 7  # the list, and two files for each of the days not yet asked for
    rows = (command / "store" / "coverage.csv").read_text().splitlines()
    assert rows[1].startswith(f"{first},session") and rows[-1].startswith(f"{yesterday},session") and len(rows) == 10
    assert "Asked for 14 files: 14 kept" in caplog.text and "Built the store in" in caplog.text

    archive.calls.clear()
    assert nh.main(["update"]) == 0 and archive.calls == [nh.SYMBOL_CHANGES_URL]  # and once more, with nothing to ask


def test_an_update_whose_fetch_fails_builds_nothing_and_leaves_the_store(command, archive, caplog):
    first, yesterday = sessions_to_yesterday(archive, command)
    assert nh.main(["fetch", "--from", first.isoformat(), "--to", (yesterday - timedelta(days=1)).isoformat()]) == 0
    assert nh.main(["build"]) == 0
    good = store_bytes(command / "store")

    archive.serve(nh.wanted(command, yesterday)[0].url, (503, b""))
    assert nh.main(["update"]) == 1
    assert "Not built, and the store is as it was: the fetch did not come whole" in caplog.text
    assert store_bytes(command / "store") == good

    archive.serve(nh.wanted(command, yesterday)[0].url, (200, new_price_file(INFY)))
    archive.serve(nh.SYMBOL_CHANGES_URL, (503, b""))  # every day came, and NSE's list did not
    assert nh.main(["update"]) == 1 and store_bytes(command / "store") == good

    archive.serve(nh.SYMBOL_CHANGES_URL, (200, the_list(1100)))
    assert nh.main(["update"]) == 0 and store_bytes(command / "store") != good


def test_an_update_whose_build_refuses_ends_with_1_and_never_allows_the_gap(command, archive, caplog):
    first, yesterday = sessions_to_yesterday(archive, command)
    assert nh.main(["fetch", "--from", first.isoformat(), "--to", (yesterday - timedelta(days=1)).isoformat()]) == 0
    assert nh.main(["build"]) == 0
    good = store_bytes(command / "store")
    archive.serve(nh.wanted(command, yesterday)[0].url, (200, zipped("cm.csv", "NAME,VALUE\nx,1\n")))
    assert nh.main(["update"]) == 1
    assert f"{yesterday} (unreadable: unreadable, index)" in caplog.text
    assert store_bytes(command / "store") == good and (command / nh.REFUSED_FILE).exists()


def test_a_price_path_that_failed_beside_one_that_is_held_stops_neither_a_fetch_nor_an_update(command, archive):
    """ADR-060: what ends a fetch with 0 is said once, for both. In the first half of 2024 a day has two price paths."""
    day = date(2024, 1, 2)
    serve_day(archive, command, day, old_price_file(INFY), bundle(NIFTY_2026))
    other = next(want for want in nh.wanted(command, day) if want.kind == "new")
    archive.serve(other.url, (500, b""))
    assert nh.main(["fetch", "--from", day.isoformat(), "--to", day.isoformat()]) == 0
    assert nh.main(["update"]) == 0
    assert (command / "store" / "coverage.csv").read_text().splitlines()[1] == f"{day},session,kept,index"


def test_an_update_before_anything_was_fetched_asks_for_nothing_and_names_the_first_fetch(command, archive, caplog):
    assert nh.main(["update"]) == 1
    assert archive.calls == [] and "nse_history fetch --from 2010-01-01" in caplog.text
    assert not command.exists()  # nothing is made where nothing was fetched
    command.mkdir()
    assert nh.main(["update"]) == 1 and archive.calls == []


@pytest.mark.parametrize("argv", [["build"], ["update"], ["check"]])
def test_no_command_works_on_files_it_could_not_hold(command, monkeypatch, caplog, argv):
    """With no directory there is no lock to take: a first fetch may be about to make it, so nothing is run."""
    for name in ("_build_command", "_update_command", "_check_command"):
        monkeypatch.setattr(nh, name, lambda *args, **kwargs: pytest.fail("run without the lock"))
    assert nh.main(argv) == 1 and not command.exists()
    assert "Nothing has been fetched into" in caplog.text


@pytest.mark.parametrize(
    "argv", [["fetch", "--from", "2010-01-04", "--to", "2010-01-04"], ["build"], ["update"], ["check"]]
)
def test_a_command_waits_for_the_one_at_work_and_then_ends_with_1_having_done_nothing(
    command, archive, monkeypatch, caplog, argv
):
    monkeypatch.setattr(files, "LOCK_WAIT_S", 0.05)
    command.mkdir()
    with files.locked(command / nh.LOCK_FILE):
        assert nh.main(argv) == 1
    assert "Another command is at work on the files" in caplog.text
    assert archive.calls == [] and [path.name for path in command.iterdir()] == [nh.LOCK_FILE]


@pytest.mark.parametrize(
    ("argv", "first_read"),
    [
        (["fetch", "--from", "2010-01-04", "--to", "2010-01-04"], "fetch_symbol_changes"),
        (["build"], "fetched_range"),
        (["update"], "fetched_range"),
        (["check"], "check"),
    ],
)
def test_each_command_holds_the_files_before_it_reads_or_asks_and_lets_them_go_after(
    command, monkeypatch, argv, first_read
):
    monkeypatch.setattr(files, "LOCK_WAIT_S", 0.0)
    command.mkdir()
    was_held: list[bool] = []

    class Seen(Exception):
        pass

    def looks(*args, **kwargs):
        try:
            with files.locked(command / nh.LOCK_FILE):
                was_held.append(False)
        except TimeoutError:
            was_held.append(True)
        raise Seen

    monkeypatch.setattr(nh, first_read, looks)
    with pytest.raises(Seen):
        nh.main(argv)
    assert was_held == [True]
    with files.locked(command / nh.LOCK_FILE):  # let go, though the command ended badly
        pass


# ── a company is who it was known to be (step 3) ─────────────────────────────

START = date(2020, 1, 1)
# One issuer's shares before and after a change of face value, and two other issuers'.
ACME, ACME_SPLIT, OTHER, THIRD = "INE111A01011", "INE111A01029", "INE222B01015", "INE333C01019"


def walk(identity: nh.Identity, *sessions: dict[str, str], start: date = START) -> list[dict[str, int]]:
    """Feed the sessions in order, one a calendar day from ``start``: each maps the symbols trading to their ISINs."""
    return [identity.session(start + timedelta(days=n), dict(today)) for n, today in enumerate(sessions)]


def change(old: str, new: str, session: int, *, settled: bool = False) -> nh.SymbolChange:
    return nh.SymbolChange(old, new, START + timedelta(days=session), settled=settled)


def links_of(identity: nh.Identity) -> list[tuple[int, str, str, str]]:
    return [((link.day - START).days, link.kind, link.old, link.new) for link in identity.links]


def notes_of(identity: nh.Identity) -> list[tuple[int, str, str, str]]:
    return [((note.day - START).days, note.what, note.symbol, note.other) for note in identity.notes]


QUIET = {"INFY": "INE009A01021"}  # a session on which nothing of interest trades


def test_a_company_gets_its_id_on_its_first_session_and_keeps_it_whatever_its_isin_becomes():
    identity = nh.Identity()
    ids = walk(identity, {"B": OTHER, "A": ""}, {"A": ACME}, {"A": ACME_SPLIT, "C": THIRD}, {"A": OTHER}, {"A": ""})
    assert ids[0] == {"A": 1, "B": 2}  # in the order of the symbols, whatever the order of the file
    assert [day["A"] for day in ids] == [1, 1, 1, 1, 1] and ids[2]["C"] == 3
    assert identity.companies == 3 and identity.links == []
    # a change of issuer with no break in trading is kept, and said: the owner reads it
    assert notes_of(identity) == [(3, "issuer_changed", "A", f"{ACME_SPLIT} {OTHER}")]


@pytest.mark.parametrize(("quiet", "linked"), [(0, True), (9, True), (10, True), (249, True), (250, False)])
def test_the_list_links_a_new_symbol_to_one_that_stopped_within_the_250_sessions_before(quiet, linked):
    identity = nh.Identity([change("OLD", "NEW", 0)])
    ids = walk(identity, {"OLD": ""}, *[QUIET] * quiet, {"NEW": ""})
    assert (ids[-1]["NEW"] == ids[0]["OLD"]) is linked
    assert links_of(identity) == ([(quiet + 1, "list", "OLD", "NEW")] if linked else [])
    assert notes_of(identity) == ([] if linked else [(quiet + 1, "list_unmet", "NEW", "OLD")])
    # linked on its first session, the new symbol never had an id of its own
    assert identity.companies == 1 + bool(quiet) + (not linked) and not any(link.absorbed for link in identity.links)


def test_a_list_row_is_not_used_before_its_date_and_joins_the_two_companies_when_it_comes():
    identity = nh.Identity([change("OLD", "NEW", 4)])
    ids = walk(identity, {"OLD": ""}, {"NEW": ""}, {"NEW": ""}, {"NEW": ""}, {"NEW": "", "Z": ""}, {"NEW": ""})
    assert [day.get("NEW") for day in ids] == [None, 2, 2, 2, 1, 1]  # two companies before the date, one from it
    assert ids[4]["Z"] == 3
    assert identity.links == [nh.Link(START + timedelta(days=4), "list", 1, "OLD", "NEW", absorbed=2)]
    assert identity.companies == 3 and notes_of(identity) == []


def test_a_list_row_whose_date_comes_late_still_needs_the_old_symbol_gone_250_sessions_before_the_first():
    far = nh.Identity([change("OLD", "NEW", 253)])
    ids = walk(far, {"OLD": ""}, *[QUIET] * 250, {"NEW": ""}, {"NEW": ""}, {"NEW": ""})
    assert ids[-1]["NEW"] != ids[0]["OLD"] and notes_of(far) == [(253, "list_unmet", "NEW", "OLD")]

    near = nh.Identity([change("OLD", "NEW", 252)])  # the 250 are counted to the new symbol's first session
    ids = walk(near, {"OLD": ""}, *[QUIET] * 249, {"NEW": ""}, {"NEW": ""}, {"NEW": ""})
    assert ids[-1]["NEW"] == ids[0]["OLD"] and ids[-2]["NEW"] != ids[0]["OLD"]
    assert near.links == [nh.Link(START + timedelta(days=252), "list", 1, "OLD", "NEW", absorbed=3)]

    trading = nh.Identity([change("OLD", "NEW", 2)])
    ids = walk(trading, {"OLD": ""}, {"NEW": ""}, {"NEW": "", "OLD": ""}, {"NEW": ""})
    assert ids[-1]["NEW"] == 2 and trading.links == []  # the old symbol trades on: the row is about another pair
    assert notes_of(trading) == [(2, "list_unmet", "NEW", "OLD")]  # and it is said once, not again the day after


def test_a_list_row_whose_date_comes_late_does_not_join_a_symbol_that_already_has_a_predecessor():
    identity = nh.Identity([change("Q", "NEW", 2)])
    ids = walk(identity, {"P": ACME, "Q": ""}, {"NEW": ACME}, {"NEW": ACME})
    assert ids[2]["NEW"] == ids[0]["P"] and links_of(identity) == [(1, "isin", "P", "NEW")]
    assert notes_of(identity) == [(2, "list_unmet", "NEW", "Q")]


def test_a_list_row_naming_a_symbol_that_never_traded_is_passed_over_without_a_note():
    identity = nh.Identity([change("NEVER", "NEW", 0)])
    assert walk(identity, {"NEW": ""}, {"NEW": ""})[-1] == {"NEW": 1}
    assert identity.links == [] and identity.notes == []


def test_the_same_isin_links_a_new_symbol_to_one_that_has_stopped_and_not_to_one_still_trading():
    identity = nh.Identity()
    ids = walk(identity, {"OLD": ACME, "BUSY": OTHER}, {"BUSY": OTHER}, {"NEW": ACME, "BUSY": OTHER, "TWIN": OTHER})
    assert ids[2] == {"BUSY": 1, "NEW": 2, "TWIN": 3}  # OLD was company 2; TWIN shares an ISIN with a symbol trading
    assert links_of(identity) == [(2, "isin", "OLD", "NEW")]

    after = nh.Identity()  # the symbol still trading comes later in the file than the new one
    ids = walk(after, {"ZED": ACME}, {"ZED": ACME, "ABLE": ACME})
    assert ids[1] == {"ABLE": 2, "ZED": 1} and after.links == []


def test_the_issuers_part_of_the_isin_links_a_rename_that_came_with_a_new_face_value():
    identity = nh.Identity()
    ids = walk(identity, {"OLD": ACME, "GONE": OTHER}, QUIET, {"NEW": ACME_SPLIT, "ELSE": THIRD})
    assert ids[2]["NEW"] == ids[0]["OLD"] and ids[2]["ELSE"] not in ids[0].values()
    assert links_of(identity) == [(2, "issuer", "OLD", "NEW")]


@pytest.mark.parametrize(("quiet", "linked"), [(9, True), (10, True), (249, True), (250, False)])
def test_the_same_isin_links_a_new_symbol_to_one_that_stopped_within_the_250_sessions_before(quiet, linked):
    identity = nh.Identity()
    ids = walk(identity, {"OLD": ACME}, *[QUIET] * quiet, {"NEW": ACME})
    assert (ids[-1]["NEW"] == ids[0]["OLD"]) is linked
    assert links_of(identity) == ([(quiet + 1, "isin", "OLD", "NEW")] if linked else [])


@pytest.mark.parametrize(("quiet", "linked"), [(0, True), (9, True), (10, False), (249, False)])
def test_the_issuers_part_alone_links_only_within_the_ten_sessions_before(quiet, linked):
    """A new ISIN under the same issuer: the share itself changed, and after a longer halt the owner settles it."""
    identity = nh.Identity()
    ids = walk(identity, {"OLD": ACME}, *[QUIET] * quiet, {"NEW": ACME_SPLIT})
    assert (ids[-1]["NEW"] == ids[0]["OLD"]) is linked
    assert links_of(identity) == ([(quiet + 1, "issuer", "OLD", "NEW")] if linked else [])
    assert identity.notes == []


def test_the_same_isin_after_a_long_halt_and_another_share_of_the_issuer_just_stopped_make_no_link():
    """The two windows can name two predecessors, which ten sessions for both could not: the owner settles it."""
    identity = nh.Identity()
    both, later = {"A": ACME, "B": ACME_SPLIT}, {"B": ACME_SPLIT}
    ids = walk(identity, both, *[later] * 100, QUIET, QUIET, {"NEW": ACME})
    assert ids[-1]["NEW"] not in (ids[0]["A"], ids[0]["B"]) and identity.links == []
    assert notes_of(identity) == [(103, "ambiguous:rules", "NEW", "isin:A issuer:B")]

    alone = nh.Identity()  # with B still trading, the same ISIN names A alone
    ids = walk(alone, both, *[later] * 100, {"B": ACME_SPLIT, "NEW": ACME})
    assert ids[-1]["NEW"] == ids[0]["A"] and links_of(alone) == [(101, "isin", "A", "NEW")]


def test_a_symbol_back_after_an_absence_is_its_company_under_the_same_issuer_and_a_new_one_under_another():
    identity = nh.Identity()
    ids = walk(identity, {"A": ACME, "B": OTHER}, QUIET, {"A": ACME_SPLIT, "B": THIRD}, QUIET, {"A": ""})
    assert (ids[0]["A"], ids[2]["A"], ids[4]["A"]) == (1, 1, 1)  # the same issuer, then a file with no ISIN
    assert ids[0]["B"] == 2 and ids[2]["B"] == 4  # INFY took 3 on the quiet session
    assert notes_of(identity) == [(2, "reused", "B", "")] and identity.links == []


@pytest.mark.parametrize("gap", [[QUIET], []])
def test_a_file_with_no_isin_does_not_make_a_symbol_forget_the_issuer_it_had(gap):
    identity = nh.Identity()
    ids = walk(identity, {"A": ACME}, *gap, {"A": ""}, QUIET, {"A": OTHER})
    assert ids[-1]["A"] != ids[0]["A"] and notes_of(identity)[-1][1:3] == ("reused", "A")


def test_a_symbol_whose_company_moved_on_is_a_new_company_when_it_trades_again():
    identity = nh.Identity([change("DTIL", "DPTL", 1)])
    ids = walk(identity, {"DTIL": ""}, {"DPTL": ""}, {"DPTL": ""}, {"DPTL": "", "DTIL": ""}, {"DTIL": ""})
    assert ids[3] == {"DPTL": 1, "DTIL": 2} and ids[4] == {"DTIL": 2}
    assert notes_of(identity) == [(3, "returned", "DTIL", "")]


def test_before_the_files_carry_an_isin_a_symbol_is_its_company_unless_the_list_says_otherwise():
    identity = nh.Identity([change("Y", "X", 3)])
    ids = walk(identity, {"X": "", "Y": ""}, {"Y": ""}, {"Y": ""}, {"X": ""}, QUIET, {"X": ""})
    assert ids[0] == {"X": 1, "Y": 2}
    assert ids[3]["X"] == 2 and ids[5]["X"] == 2  # the symbol of company 1 is company 2's from the list's date
    assert links_of(identity) == [(3, "list", "Y", "X")]


def test_a_symbol_that_misses_a_session_and_comes_back_is_not_linked_by_its_own_issuer():
    identity = nh.Identity()
    ids = walk(
        identity, {"A": ACME, "DVR": ACME_SPLIT}, {"A": ACME}, {"DVR": ACME_SPLIT}, {"A": ACME, "DVR": ACME_SPLIT}
    )
    # on the third session DVR is back and A is away: a second line of the issuer's shares, not A under a new symbol
    assert ids[2] == {"DVR": 2} and ids[3] == ids[0] and identity.links == [] and identity.notes == []


def test_two_that_could_be_the_predecessor_make_no_link_unless_a_rule_tells_them_apart():
    by_issuer = nh.Identity()
    ids = walk(by_issuer, {"ONE": ACME, "TWO": ACME_SPLIT}, QUIET, {"NEW": "INE111A01037"})
    assert ids[2]["NEW"] not in ids[0].values() and by_issuer.links == []
    assert notes_of(by_issuer) == [(2, "ambiguous:issuer", "NEW", "ONE TWO")]

    by_isin = nh.Identity()
    ids = walk(by_isin, {"ONE": ACME, "TWO": ACME_SPLIT}, QUIET, {"NEW": ACME_SPLIT})
    assert ids[2]["NEW"] == ids[0]["TWO"] and links_of(by_isin) == [(2, "isin", "TWO", "NEW")]
    assert by_isin.notes == []

    by_list = nh.Identity([change("ONE", "NEW", 2), change("TWO", "NEW", 2)])
    ids = walk(by_list, {"ONE": "", "TWO": ""}, QUIET, {"NEW": ""}, {"NEW": ""})
    assert ids[3]["NEW"] not in ids[0].values() and by_list.links == []
    assert notes_of(by_list) == [(2, "ambiguous:list", "NEW", "ONE TWO")]  # once, and not taken up the day after

    listed = nh.Identity([change("TWO", "NEW", 2)])  # NSE's list names one of the two the issuer leaves open
    ids = walk(listed, {"ONE": ACME, "TWO": ACME_SPLIT}, QUIET, {"NEW": "INE111A01037"})
    assert links_of(listed) == [(2, "list", "TWO", "NEW")] and listed.notes == []


def test_two_rules_that_name_two_predecessors_make_no_link_and_the_owner_reads_it():
    identity = nh.Identity([change("TWO", "NEW", 2)])
    ids = walk(identity, {"ONE": ACME, "TWO": OTHER}, QUIET, {"NEW": ACME}, {"NEW": ACME})
    assert ids[3]["NEW"] not in ids[0].values() and identity.links == []
    assert notes_of(identity) == [(2, "ambiguous:rules", "NEW", "list:TWO isin:ONE issuer:ONE")]  # once

    agreed = nh.Identity([change("ONE", "NEW", 2)])  # the list and the ISIN name the same one: the list's link
    walk(agreed, {"ONE": ACME, "TWO": OTHER}, QUIET, {"NEW": ACME})
    assert links_of(agreed) == [(2, "list", "ONE", "NEW")] and agreed.notes == []


def test_two_new_symbols_after_one_predecessor_get_neither_whatever_their_order():
    identity = nh.Identity()
    ids = walk(identity, {"OLD": ACME}, QUIET, {"NEWA": ACME_SPLIT, "NEWB": "INE111A01037"})
    assert ids[0]["OLD"] not in ids[2].values() and identity.links == []
    assert notes_of(identity) == [(2, "contested", "NEWA", "OLD"), (2, "contested", "NEWB", "OLD")]

    listed = nh.Identity([change("OLD", "NEWA", 2), change("OLD", "NEWB", 2)])
    ids = walk(listed, {"OLD": ""}, QUIET, {"NEWA": "", "NEWB": ""}, {"NEWA": "", "NEWB": ""})
    assert ids[0]["OLD"] not in ids[3].values() and listed.links == []
    assert notes_of(listed) == [(2, "contested", "NEWA", "OLD"), (2, "contested", "NEWB", "OLD")]


def test_the_owners_link_holds_from_its_date_whatever_the_ten_sessions_say():
    identity = nh.Identity([change("OLD", "NEW", 13, settled=True)])
    ids = walk(identity, {"OLD": ACME}, *[QUIET] * 11, {"NEW": OTHER}, {"NEW": OTHER}, {"NEW": OTHER})
    assert [day.get("NEW") for day in ids[12:]] == [3, 1, 1]  # its own company until the row's date
    assert identity.links == [nh.Link(START + timedelta(days=13), "override", 1, "OLD", "NEW", absorbed=3)]
    assert identity.unused() == []

    at_once = nh.Identity([change("OLD", "NEW", 5, settled=True)])
    ids = walk(at_once, {"OLD": ACME}, *[QUIET] * 11, {"NEW": OTHER})
    assert ids[-1]["NEW"] == 1 and links_of(at_once) == [(12, "override", "OLD", "NEW")]


def test_the_owners_link_settles_it_whatever_the_rules_would_say():
    owner = change("Q", "NEW", 0, settled=True)
    identity = nh.Identity([owner, change("P", "NEW", 2)])  # the ISIN and NSE's list both say P
    ids = walk(identity, {"P": ACME, "Q": OTHER}, QUIET, {"NEW": ACME}, {"NEW": ACME})
    assert ids[3]["NEW"] == ids[0]["Q"] and links_of(identity) == [(2, "override", "Q", "NEW")]
    assert notes_of(identity) == [(2, "list_unmet", "NEW", "P")] and identity.unused() == []

    contest = nh.Identity(
        [change("OLD", "NEWB", 0, settled=True)]
    )  # two new symbols of the issuer; the owner names one
    ids = walk(contest, {"OLD": ACME}, QUIET, {"NEWA": ACME_SPLIT, "NEWB": "INE111A01037"})
    assert ids[2]["NEWB"] == ids[0]["OLD"] and links_of(contest) == [(2, "override", "OLD", "NEWB")]
    assert notes_of(contest) == [(2, "contested", "NEWA", "OLD")] and contest.unused() == []


def test_two_of_the_owners_links_that_clash_make_no_link_and_both_are_named_as_unused():
    two_old = [change("P", "NEW", 0, settled=True), change("Q", "NEW", 0, settled=True)]
    identity = nh.Identity(two_old)
    ids = walk(identity, {"P": "", "Q": ""}, QUIET, {"NEW": ""}, {"NEW": ""})
    assert ids[3]["NEW"] not in ids[0].values() and identity.links == []
    assert notes_of(identity) == [(2, "ambiguous:override", "NEW", "P Q")] and identity.unused() == two_old

    two_new = [change("OLD", "NEWA", 0, settled=True), change("OLD", "NEWB", 0, settled=True)]
    identity = nh.Identity(two_new)
    ids = walk(identity, {"OLD": ""}, QUIET, {"NEWA": "", "NEWB": ""}, {"NEWA": "", "NEWB": ""})
    assert ids[0]["OLD"] not in ids[3].values() and identity.links == []
    assert notes_of(identity) == [(2, "contested", "NEWA", "OLD"), (2, "contested", "NEWB", "OLD")]
    assert identity.unused() == two_new

    late = nh.Identity(two_old)  # the same clash where the symbol was trading before the rows' date
    walk(late, {"P": "", "Q": "", "NEW": ""}, {"NEW": ""}, {"NEW": ""})
    assert late.links == [] and notes_of(late) == [(1, "ambiguous:override", "NEW", "P Q")] and late.unused() == two_old


@pytest.mark.parametrize("settled", [False, True])
def test_a_row_for_two_symbols_a_rule_has_already_made_one_company_says_nothing(settled):
    identity = nh.Identity([change("OLD", "NEW", 2, settled=settled)])
    walk(identity, {"OLD": ACME}, {"NEW": ACME}, {"NEW": ACME}, {"NEW": ACME})
    assert links_of(identity) == [(1, "isin", "OLD", "NEW")]
    assert identity.notes == [] and identity.unused() == []


def test_the_owners_link_waits_for_the_old_symbol_to_go_and_is_named_while_it_has_not_held():
    identity = nh.Identity([change("OLD", "NEW", 0, settled=True)])
    ids = walk(identity, {"OLD": "", "NEW": ""}, {"OLD": "", "NEW": ""})
    assert ids[1] == {"NEW": 1, "OLD": 2} and identity.links == []
    assert identity.unused() == [change("OLD", "NEW", 0, settled=True)] and identity.notes == []
    assert walk(identity, {"NEW": ""}, start=START + timedelta(days=2)) == [{"NEW": 2}]
    assert identity.unused() == [] and identity.links[0].absorbed == 1


def test_a_pair_the_owner_has_parted_is_never_linked_by_the_rules():
    parted = [("OLD", "NEW")]
    by_isin = nh.Identity(unlinked=parted)
    ids = walk(by_isin, {"OLD": ACME}, {"NEW": ACME})
    assert ids[1]["NEW"] != ids[0]["OLD"] and by_isin.links == []

    by_list = nh.Identity([change("OLD", "NEW", 1)], unlinked=parted)
    ids = walk(by_list, {"OLD": ""}, {"NEW": ""})
    assert ids[1]["NEW"] != ids[0]["OLD"] and by_list.links == []


def test_what_a_session_is_given_does_not_depend_on_any_session_after_it():
    """Every start of a history gives the ids, links and notes the whole history gives for those sessions."""
    changes = [
        change("B", "C", 3),
        change("E", "F", 9),
        change("G", "H", 6),
        change("OLD", "A", 14),
        change("F", "A", 14),
    ]
    history = [
        {"A": ACME, "B": "", "OLD": "", "R": "INE777G01010"},
        {"A": ACME, "B": ""},
        {"A": ACME},
        {"A": ACME, "C": ""},  # the list: B to C
        {"C": "", "E": OTHER},
        {"D": ACME_SPLIT, "E": OTHER},  # the issuer: A to D
        {"D": ACME_SPLIT, "F": THIRD},  # F begins before its row's date
        {"D": ACME_SPLIT, "F": THIRD, "B": ""},  # B returns after its company moved
        {"D": ACME_SPLIT, "F": THIRD, "B": ""},
        {"D": ACME_SPLIT, "F": THIRD, "H": ""},  # the date of E to F; H's row names a symbol that never traded
        {"D": ACME_SPLIT, "F": THIRD, "H": ""},
        {"F": THIRD},
        {"A": OTHER, "F": THIRD},  # A returns after its company moved to D
        {"A": OTHER, "R": "INE888H01018"},  # R returns under another issuer
        {"A": OTHER},  # the date of OLD to A, gone before A came back, and of F to A, which was not
    ]
    whole = nh.Identity(changes)
    ids = walk(whole, *history)
    assert {link.kind for link in whole.links} == {"list", "issuer"} and any(link.absorbed for link in whole.links)
    assert {note.what for note in whole.notes} >= {"returned", "reused", "list_unmet"}
    for cut in range(1, len(history) + 1):
        short = nh.Identity(changes)
        last = START + timedelta(days=cut - 1)
        assert walk(short, *history[:cut]) == ids[:cut]
        assert short.links == [link for link in whole.links if link.day <= last]
        assert short.notes == [note for note in whole.notes if note.day <= last]


# ── the lists the rules read ─────────────────────────────────────────────────


def test_the_symbol_change_list_reads_as_nse_writes_it_and_says_what_it_could_not_read(tmp_path, caplog):
    path = tmp_path / "symbol-changes.csv"
    path.write_text(
        "NAME OF THE COMPANY,OLD SYMBOL,NEW SYMBOL,EFFECTIVE DATE\n"
        "PCBL Limited, PHILIPCARB ,PCBL,13-JAN-2022\n"
        "Aditya Birla Capital Limited,761ABCL35A,761ABCL35A,08-JUN-2026\n"  # the same symbol twice: passed over
        "\n"
        "Crest Ventures Limited,SHARRESLTD,CREST,16-Oct-2014\n"
        "Bad Date Limited,AAA,BBB,2014-10-16\n"
        "No Such Day Limited,AAA,BBB,31-FEB-2014\n"
        "Short Row Limited,AAA\n"
    )
    with caplog.at_level("WARNING"):
        changes = nh.read_symbol_changes(path)
    assert changes == [
        nh.SymbolChange("PHILIPCARB", "PCBL", date(2022, 1, 13)),
        nh.SymbolChange("SHARRESLTD", "CREST", date(2014, 10, 16)),
    ]
    assert "3 rows of symbol-changes.csv did not read as a change of symbol" in caplog.text

    caplog.clear()
    path.write_text("NAME OF THE COMPANY,OLD SYMBOL,NEW SYMBOL,EFFECTIVE DATE\nA Limited,A,B,01-JAN-2020\n")
    with caplog.at_level("WARNING"):
        assert len(nh.read_symbol_changes(path)) == 1
    assert caplog.text == ""


def test_the_overrides_table_in_the_repository_has_its_header_and_reads():
    assert nh.OVERRIDES_TABLE.read_text().splitlines()[0] == "kind,date,symbol,other,value,source"
    assert isinstance(nh.read_overrides(), nh.Overrides)  # whatever rows the owner has added, each one reads
    # NSE's archive holds no bundle of its own for this session: the row is from NSE's index file of the day
    assert nh.read_overrides().index[date(2018, 1, 2)] == OWNER


def test_an_override_row_gives_the_index_of_a_day_under_any_of_its_three_names(tmp_path):
    path = tmp_path / "overrides.csv"
    path.write_text(
        "kind,date,symbol,other,value,source\n"
        "index,2018-01-02,Nifty 50,,10477.55 10495.20 10404.65 10442.20,NSE's index file of the day\n"
        "index,2012-01-02, s&p  CNX nifty ,,4640.2  4645.95 4588.05 4636.75,the same\n"
        "link,2025-06-19,WAAREEINDO,INDOSOLAR,,NSE symbol-change list of 17-JUN-2025\n"
    )
    read = nh.read_overrides(path)
    assert read.index == {
        date(2018, 1, 2): OWNER,
        date(2012, 1, 2): nh.IndexRow("s&p CNX nifty", 4640.2, 4645.95, 4588.05, 4636.75),
    }
    assert len(read.links) == 1 and read.unlinked == frozenset() and read.paid == {}


def test_an_override_row_gives_a_record_of_the_owners_in_the_wording_nse_would_print(tmp_path):
    path = tmp_path / "overrides.csv"
    path.write_text(
        "kind,date,symbol,other,value,source\n"
        "record,2023-09-28,HAL,,FV SPLIT RS 10 TO RS 5,the exchange's circular\n"
        "record, 2012-02-15 , SYMPHONY ,,  fv split rs 10   to rs 2 ,the same\n"
        "record,2022-04-12,AURUM,,RIGHTS 10:21 @ PREMIUM RS 45,a wording of 28 characters: nothing cut it\n"
        "record,2023-11-28,HAL,,FV SPLIT RS 10 TO RS 5,sixty-one days on: another record\n"
        "record,2023-09-28,HAL,,BONUS 1:1,another thing said of the same day\n"
        "record,2023-09-28,MARSHALL,,FV SPLIT RS 10 TO RS 5,another symbol\n"
    )
    read = nh.read_overrides(path)
    assert [(r.symbol, r.ex, r.purpose, r.owner, r.published) for r in read.records[:3]] == [
        ("HAL", date(2023, 9, 28), "FV SPLIT RS 10 TO RS 5", True, date.min),
        ("SYMPHONY", date(2012, 2, 15), "FV SPLIT RS 10 TO RS 2", True, date.min),
        ("AURUM", date(2022, 4, 12), "RIGHTS 10:21 @ PREMIUM RS 45", True, date.min),
    ]
    assert [r.terms.split for r in read.records[:2]] == [F(1, 2), F(1, 5)]
    assert read.records[2].terms.rights == (10, 21, F(45)) and not read.records[2].terms.cut
    assert len(read.records) == 6 and read.paid == {} and read.links == ()


def test_an_override_row_gives_the_price_paid_for_a_rights_share_by_the_records_symbol_and_ex_date(tmp_path):
    path = tmp_path / "overrides.csv"
    path.write_text(
        "kind,date,symbol,other,value,source\n"
        "paid,2010-01-15,RELIGARE,,355,the letter of offer\n"
        "paid, 2023-09-28 , MARSHALL ,, 34.80 ,the same\n"
        "paid,2010-01-15,ADANIENT,,0.5,a source\n"
    )
    read = nh.read_overrides(path)
    assert read.paid == {
        ("RELIGARE", date(2010, 1, 15)): F(355),
        ("MARSHALL", date(2023, 9, 28)): F(174, 5),
        ("ADANIENT", date(2010, 1, 15)): F(1, 2),
    }
    assert read.links == () and read.index == {}


def test_an_override_row_makes_a_link_from_its_date_or_parts_a_pair(tmp_path):
    path = tmp_path / "overrides.csv"
    path.write_text(
        "kind,date,symbol,other,value,source\n"
        "link,2025-06-19,WAAREEINDO,INDOSOLAR,,NSE symbol-change list of 17-JUN-2025\n"
        "\n"
        "no_link,,NEW,OLD,,the annual report of 2015\n"
    )
    assert nh.read_overrides(path) == nh.Overrides(
        (nh.SymbolChange("INDOSOLAR", "WAAREEINDO", date(2025, 6, 19), settled=True),), frozenset({("OLD", "NEW")})
    )


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("", "the first line must be kind,date,symbol,other,value,source"),
        ("kind,date,symbol,other,source\n", "the first line must be"),
        ("HEAD\nlink,2025-06-19,NEW,OLD,,\n", "line 2: a row names its source"),
        ("HEAD\nlink,19-06-2025,NEW,OLD,,a source\n", "line 2: a link needs the date it holds from"),
        ("HEAD\nlink,,NEW,OLD,,a source\n", "line 2: a link needs the date it holds from"),
        ("HEAD\nlink,2025-06-19,NEW,,,a source\n", "line 2: a link names the new symbol and, under other, the old"),
        ("HEAD\nlink,2025-06-19,NEW,NEW,,a source\n", "line 2: a link names the new symbol"),
        ("HEAD\nfactor,2025-06-19,NEW,OLD,0.5,a source\n", "line 2: this build does not know the kind 'factor'"),
        ("HEAD\nlink,2025-06-19,NEW,OLD,a source\n", "line 2: 5 fields where 6 are wanted"),
        ("HEAD\nno_link,,NEW,OLD,,a source\nLink,2025-06-19,A,B,,a source\n", "line 3: this build does not know"),
        ("HEAD\nindex,2018-01-02,Nifty 50,,1 2 0.5 1.5,\n", "line 2: a row names its source"),
        ("HEAD\nindex,02-01-2018,Nifty 50,,1 2 0.5 1.5,a source\n", "line 2: an index row needs its day"),
        ("HEAD\nindex,,Nifty 50,,1 2 0.5 1.5,a source\n", "line 2: an index row needs its day"),
        ("HEAD\nindex,2018-01-02,Nifty Next 50,,1 2 0.5 1.5,a source\n", "line 2: an index row names the NIFTY 50"),
        ("HEAD\nindex,2018-01-02,,,1 2 0.5 1.5,a source\n", "line 2: an index row names the NIFTY 50"),
        ("HEAD\nindex,2018-01-02,Nifty 50,NIFTY,1 2 0.5 1.5,a source\n", "and nothing under other"),
        ("HEAD\nindex,2018-01-02,Nifty 50,,1 2 0.5,a source\n", "line 2: an index row gives four prices under value"),
        ("HEAD\nindex,2018-01-02,Nifty 50,,1 2 0.5 1.5 3,a source\n", "an index row gives four prices"),
        ("HEAD\nindex,2018-01-02,Nifty 50,,1 2 - 1.5,a source\n", "an index row gives four prices"),
        ("HEAD\nindex,2018-01-02,Nifty 50,,,a source\n", "an index row gives four prices"),
        ("HEAD\nindex,2018-01-02,Nifty 50,,1 2 1.2 1.5,a source\n", "line 2: the low and the high of an index row"),
        ("HEAD\nindex,2018-01-02,Nifty 50,,1 1.4 0.5 1.5,a source\n", "the low and the high of an index row"),
        ("HEAD\nindex,2018-01-02,Nifty 50,,1.5 1.4 0.5 1,a source\n", "the low and the high of an index row"),
        ("HEAD\nindex,2018-01-02,Nifty 50,,1.5 2 1.2 1,a source\n", "the low and the high of an index row"),
        ("HEAD\nindex,2018-01-02,Nifty 50,,1 0.5 2 1.5,a source\n", "the low and the high of an index row"),
        ("HEAD\nindex,2018-01-02,Nifty 50,,1 2 0 1.5,a source\n", "the low and the high of an index row"),
        ("HEAD\nindex,2018-01-02,Nifty 50,,1 2 -0.5 1.5,a source\n", "the low and the high of an index row"),
        ("HEAD\nindex,2018-01-02,Nifty 50,,1 inf 0.5 1.5,a source\n", "the low and the high of an index row"),
        ("HEAD\nindex,2018-01-02,Nifty 50,,1 nan 0.5 1.5,a source\n", "the low and the high of an index row"),
        (
            "HEAD\nindex,2018-01-02,Nifty 50,,1 2 0.5 1.5,a\nindex,2018-01-02,Nifty 50,,1 2 0.5 1.6,b\n",
            "line 3: a second index row",
        ),
        ("HEAD\npaid,2010-01-15,RELIGARE,,355,\n", "line 2: a row names its source"),
        ("HEAD\nrecord,2023-09-28,HAL,,BONUS 1:1,\n", "line 2: a row names its source"),
        ("HEAD\nrecord,28-09-2023,HAL,,BONUS 1:1,a\n", "line 2: a record needs the ex-date it takes effect from"),
        ("HEAD\nrecord,,HAL,,BONUS 1:1,a\n", "line 2: a record needs the ex-date"),
        ("HEAD\nrecord,2023-09-28,,,BONUS 1:1,a\n", "line 2: a record names its symbol, and nothing under other"),
        ("HEAD\nrecord,2023-09-28,HAL,HAL,BONUS 1:1,a\n", "line 2: a record names its symbol, and nothing under other"),
        ("HEAD\nrecord,2023-09-28,HAL,,,a\n", "line 2: a record says under value what NSE's would"),
        ("HEAD\nrecord,2023-09-28,HAL,,DIVIDEND RS 2,a\n", "a record says under value what NSE's would"),
        ("HEAD\nrecord,2023-09-28,HAL,,0.5,a\n", "a record says under value what NSE's would"),
        ("HEAD\nrecord,2023-09-28,HAL,,BONUS 1;1,a\n", "and all of it must read"),
        ("HEAD\nrecord,2023-09-28,HAL,,BONUS 0:1,a\n", "and all of it must read"),
        ("HEAD\nrecord,2023-09-28,HAL,,FV SPLIT RS 10 TO RS 5 AND BONUS,a\n", "and all of it must read"),
        ("HEAD\nrecord,2023-09-28,HAL,,FV SPLIT RS 5 TO RS 10,a\n", "and all of it must read"),
        (
            "HEAD\nrecord,2023-09-28,HAL,,BONUS 1:1,a\nrecord,2023-09-28,HAL,,bonus 1 : 1,b\n",
            "line 3: a second record of HAL that says what the one of 2023-09-28 says, within 60 days of it",
        ),
        (
            "HEAD\nrecord,2023-09-28,HAL,,BONUS 1:1,a\nrecord,2023-09-29,MARSHALL,,BONUS 1:1,b\n"
            "record,2023-07-30,HAL,,BONUS 1:1,c\n",
            "line 4: a second record of HAL that says what the one of 2023-09-28 says, within 60 days of it",
        ),
        (
            "HEAD\npaid,15-01-2010,RELIGARE,,355,a source\n",
            "line 2: a price paid needs the ex-date of its rights record",
        ),
        ("HEAD\npaid,,RELIGARE,,355,a source\n", "line 2: a price paid needs the ex-date"),
        ("HEAD\npaid,2010-01-15,,,355,a source\n", "line 2: a price paid names the symbol of its rights record"),
        ("HEAD\npaid,2010-01-15,RELIGARE,RELIGARE,355,a source\n", "and nothing under other"),
        ("HEAD\npaid,2010-01-15,RELIGARE,,,a source\n", "line 2: a price paid gives, under value, the rupees paid"),
        ("HEAD\npaid,2010-01-15,RELIGARE,,0,a source\n", "a price paid gives, under value, the rupees paid"),
        ("HEAD\npaid,2010-01-15,RELIGARE,,0.00,a source\n", "a price paid gives, under value, the rupees paid"),
        ("HEAD\npaid,2010-01-15,RELIGARE,,-355,a source\n", "a price paid gives, under value, the rupees paid"),
        ("HEAD\npaid,2010-01-15,RELIGARE,,RS 355,a source\n", "a price paid gives, under value, the rupees paid"),
        ("HEAD\npaid,2010-01-15,RELIGARE,,355/-,a source\n", "a price paid gives, under value, the rupees paid"),
        ("HEAD\npaid,2010-01-15,RELIGARE,,710/2,a source\n", "a price paid gives, under value, the rupees paid"),
        ("HEAD\npaid,2010-01-15,RELIGARE,,3.5e2,a source\n", "a price paid gives, under value, the rupees paid"),
        ("HEAD\npaid,2010-01-15,RELIGARE,,inf,a source\n", "a price paid gives, under value, the rupees paid"),
        ("HEAD\npaid,2010-01-15,RELIGARE,,nan,a source\n", "a price paid gives, under value, the rupees paid"),
        ("HEAD\npaid,2010-01-15,RELIGARE,,355 345,a source\n", "a price paid gives, under value, the rupees paid"),
        (
            "HEAD\npaid,2010-01-15,RELIGARE,,355,a\npaid,2010-01-16,RELIGARE,,1,b\npaid,2010-01-15,RELIGARE,,355,c\n",
            "line 4: a second price paid for RELIGARE on 2010-01-15",
        ),
    ],
)
def test_nothing_in_the_overrides_table_is_passed_over(tmp_path, text, said):
    path = tmp_path / "overrides.csv"
    path.write_text(text.replace("HEAD", "kind,date,symbol,other,value,source"))
    with pytest.raises(nh.Unreadable, match=said):
        nh.read_overrides(path)


# ── the companies in the store ───────────────────────────────────────────────


def share(symbol: str, isin: str, series: str = "EQ") -> tuple[str, ...]:
    return (symbol, series, "100", "102", "99", "101", "100", "5000", "505000", isin)


def serve_sessions(archive: FakeArchive, files_dir: Path, start: date, *sessions) -> list[date]:
    """One day of files for each entry from ``start``: the shares trading, or ``None`` for a holiday."""
    days = [start + timedelta(days=n) for n in range(len(sessions))]
    for day, shares in zip(days, sessions, strict=True):
        if shares is not None:
            serve_day(archive, files_dir, day, old_price_file(*shares), bundle(NIFTY_2010))
    return days


def store_rows(files_dir: Path, name: str) -> list[str]:
    return (files_dir / "store" / name).read_text().splitlines()


RENAMES = [
    nh.SymbolChange("PHILIPCARB", "PCBL", date(2022, 1, 13)),
    nh.SymbolChange("LATEOLD", "LATENEW", date(2022, 1, 20)),
    nh.SymbolChange("NOSUCH", "INFY", date(2022, 1, 12)),
]


def serve_renames(files_dir: Path, archive: FakeArchive, sleeps: list[float]) -> list[date]:
    """Twelve days of 2022 in which symbols change by every rule, one comes back, and two days are holidays."""
    infy, carb = share("INFY", "INE009A01021"), share("PHILIPCARB", ACME)
    sessions = [
        [infy, carb, share("ALOKTEXT", OTHER), share("LATEOLD", THIRD), share("DTIL", "INE444D01013")],
        [infy, carb, share("ALOKTEXT", OTHER, "BE"), share("LATEOLD", THIRD)],
        [infy, carb, share("LATEOLD", THIRD)],
        [infy, share("PCBL", ACME), share("DPTL", "INE444D01013")],  # the list and the same ISIN; the same ISIN
        None,
        None,
        [infy, share("PCBL", ACME), share("ALOKINDS", "INE222B01023"), share("LATENEW", "INE555E01011")],
        [infy, share("PCBL", ACME, "BE"), share("ALOKINDS", "INE222B01023"), share("LATENEW", "INE555E01011")],
        [infy, share("LATENEW", "INE555E01011"), share("DTIL", "INE666F01018")],  # DTIL is another company's now
        [infy, share("PCBL", ACME), share("LATENEW", "INE555E01011")],
        [infy, share("PCBL", ACME), share("LATENEW", "INE555E01011")],  # 2022-01-20: the list's date for LATENEW
        [infy, share("PCBL", ACME), share("LATENEW", "INE555E01011"), share("DTIL", "INE666F01018")],
    ]
    days = serve_sessions(archive, files_dir, date(2022, 1, 10), *sessions)
    run(files_dir, archive, sleeps, days[0], days[-1])
    return days


@pytest.fixture
def renames(tmp_path, archive, sleeps):
    """The files of ``serve_renames``, fetched."""
    return tmp_path, serve_renames(tmp_path, archive, sleeps)


def test_the_store_names_each_company_its_symbols_and_series_and_dates_each_link(renames):
    files_dir, days = renames
    built = nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, changes=RENAMES)

    assert built.written and built.sessions == 10 and built.companies == 7
    assert store_rows(files_dir, "links.csv") == [
        "date,kind,company,old,new,absorbed",
        "2022-01-13,isin,2,DTIL,DPTL,",
        "2022-01-13,list,5,PHILIPCARB,PCBL,",
        "2022-01-16,issuer,1,ALOKTEXT,ALOKINDS,",
        "2022-01-20,list,4,LATEOLD,LATENEW,6",
    ]
    assert store_rows(files_dir, "companies.csv") == [
        "company,symbol,series,first,last",
        "1,ALOKTEXT,EQ,2022-01-10,2022-01-10",
        "1,ALOKTEXT,BE,2022-01-11,2022-01-11",
        "1,ALOKINDS,EQ,2022-01-16,2022-01-17",
        "2,DTIL,EQ,2022-01-10,2022-01-10",
        "2,DPTL,EQ,2022-01-13,2022-01-13",
        "3,INFY,EQ,2022-01-10,2022-01-21",
        "4,LATEOLD,EQ,2022-01-10,2022-01-12",
        "4,LATENEW,EQ,2022-01-20,2022-01-21",
        "5,PHILIPCARB,EQ,2022-01-10,2022-01-12",
        "5,PCBL,EQ,2022-01-13,2022-01-21",
        "5,PCBL,BE,2022-01-17,2022-01-17",
        "6,LATENEW,EQ,2022-01-16,2022-01-19",
        "7,DTIL,EQ,2022-01-18,2022-01-21",
    ]
    assert store_rows(files_dir, "link-notes.csv") == [
        "date,what,symbol,other",
        "2022-01-18,returned,DTIL,",
    ]


def spells_of(rows_of: dict[int, list[str]]) -> list[str]:
    """The rows of ``companies.csv`` that the candle files give: each id's symbols and series, first to last."""
    spells: dict[tuple[int, str, str], list[str]] = {}
    for company, rows in rows_of.items():
        for row in rows:
            day, *_, symbol, series = row.split(",")
            spells.setdefault((company, symbol, series), [day, day])[1] = day
    ordered = sorted(spells.items(), key=lambda item: (item[0][0], item[1]))
    return [f"{company},{symbol},{series},{first},{last}" for (company, symbol, series), (first, last) in ordered]


def test_a_company_has_one_file_of_candles_a_row_for_each_session_it_traded_under_the_id_it_then_had(renames):
    files_dir, days = renames
    built = nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, changes=RENAMES)
    rows_of = candles(files_dir)

    row = "{},100.00,102.00,99.00,101.00,5000,{},{}".format
    assert list(rows_of) == [1, 2, 3, 4, 5, 6, 7] and built.candles == sum(len(rows) for rows in rows_of.values())
    # a symbol and a series are those of the session; no row stands for a day without a trade, holiday or not
    assert rows_of[1] == [
        row("2022-01-10", "ALOKTEXT", "EQ"),
        row("2022-01-11", "ALOKTEXT", "BE"),
        row("2022-01-16", "ALOKINDS", "EQ"),
        row("2022-01-17", "ALOKINDS", "EQ"),
    ]
    # a company that stops has a file that ends
    assert rows_of[2] == [row("2022-01-10", "DTIL", "EQ"), row("2022-01-13", "DPTL", "EQ")]
    assert [r[:10] for r in rows_of[3]] == [day.isoformat() for day in days if day.day not in (14, 15)]
    # LATENEW traded four sessions as a company of its own before the list made it LATEOLD's: those rows stay
    # under the id taken in, where a store that ended then has them, and the reader joins the two
    assert rows_of[6] == [row(f"2022-01-{day}", "LATENEW", "EQ") for day in (16, 17, 18, 19)]
    assert rows_of[4] == [
        *(row(f"2022-01-{day}", "LATEOLD", "EQ") for day in (10, 11, 12)),
        *(row(f"2022-01-{day}", "LATENEW", "EQ") for day in (20, 21)),
    ]
    # a symbol that comes back as another company is in that company's file
    assert rows_of[7] == [row(f"2022-01-{day}", "DTIL", "EQ") for day in (18, 21)]
    # and the files say of each company what companies.csv says
    assert spells_of(rows_of) == store_rows(files_dir, "companies.csv")[1:]


def test_a_store_cut_at_any_session_is_the_start_of_a_longer_one(renames):
    """No file of a later day changes a company's id, a link's date or a note: the rule the replay rests on."""
    files_dir, days = renames
    nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, changes=RENAMES)
    whole = {name: store_rows(files_dir, name) for name in STORE_FILES}
    whole_candles = candles(files_dir)
    spells = [row.split(",") for row in whole["companies.csv"][1:]]

    for cut in days:
        built = nh.build(files_dir, days[0], cut, funds_before_isin=FUNDS, changes=RENAMES)
        assert built.written
        upto = cut.isoformat()
        for name in ("links.csv", "link-notes.csv", "index.csv", "coverage.csv"):
            assert store_rows(files_dir, name) == [whole[name][0], *(r for r in whole[name][1:] if r[:10] <= upto)]
        short = [row.split(",") for row in store_rows(files_dir, "companies.csv")[1:]]
        # the same companies under the same ids, each spell begun on the same session and ended no later
        assert [row[:4] for row in short] == [row[:4] for row in spells if row[3] <= upto]
        ends = {tuple(row[:4]): row[4] for row in spells}
        assert all(row[4] <= min(ends[tuple(row[:4])], upto) for row in short)
        # each file of candles is the start of the longer store's, and there is one for each id given by then
        kept = {company: [row for row in rows if row[:10] <= upto] for company, rows in whole_candles.items()}
        assert candles(files_dir) == {company: rows for company, rows in kept.items() if rows}
        assert list(candles(files_dir)) == list(range(1, built.companies + 1))
        assert spells_of(candles(files_dir)) == store_rows(files_dir, "companies.csv")[1:]
    assert store_rows(files_dir, "links.csv") == whole["links.csv"]  # the last cut is the whole range


def test_the_ten_sessions_are_sessions_and_a_holiday_between_them_is_not_counted(renames, monkeypatch):
    files_dir, days = renames
    monkeypatch.setattr(nh, "ISSUER_WINDOW", 2)
    # ALOKTEXT last trades on the 11th; ALOKINDS begins on the 16th, three sessions and five days later
    built = nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, changes=RENAMES)
    assert [(link.old, link.new) for link in built.links if link.kind == "issuer"] == []
    monkeypatch.setattr(nh, "ISSUER_WINDOW", 3)
    built = nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, changes=RENAMES)
    assert [(link.old, link.new) for link in built.links if link.kind == "issuer"] == [("ALOKTEXT", "ALOKINDS")]


def test_the_owners_rows_reach_the_build_and_one_that_never_held_is_handed_back(renames):
    files_dir, days = renames
    overrides = nh.Overrides(
        (
            nh.SymbolChange("DPTL", "DTIL", date(2022, 1, 18), settled=True),
            nh.SymbolChange("INFY", "PCBL", date(2022, 1, 10), settled=True),
        ),
        frozenset({("ALOKTEXT", "ALOKINDS")}),
    )
    built = nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, changes=RENAMES, overrides=overrides)
    assert [(link.kind, link.old, link.new) for link in built.links] == [
        ("isin", "DTIL", "DPTL"),
        ("list", "PHILIPCARB", "PCBL"),
        ("override", "DPTL", "DTIL"),
        ("list", "LATEOLD", "LATENEW"),
    ]
    assert built.unused == (nh.SymbolChange("INFY", "PCBL", date(2022, 1, 10), settled=True),)
    assert built.notes == ()  # DTIL came back as the owner said, so there is nothing to read


def test_a_symbol_with_rows_in_two_kept_series_makes_the_day_unreadable(tmp_path, archive, sleeps, caplog):
    day = date(2022, 1, 10)
    serve_sessions(archive, tmp_path, day, [share("INFY", "INE009A01021"), share("INFY", "INE009A01021", "BE")])
    run(tmp_path, archive, sleeps, day, day)
    with caplog.at_level("WARNING"):
        built = nh.build(tmp_path, day, day, funds_before_isin=FUNDS)
    assert (built.coverage[0].state, built.coverage[0].price) == ("unreadable", "unreadable")
    assert "INFY has a row in more than one kept series" in caplog.text and not built.written


def test_the_build_command_reads_the_list_it_fetched_and_says_what_it_linked(command, archive, caplog):
    start = date(2022, 1, 10)
    days = serve_sessions(
        archive, command, start, [share("OLD0", ACME)], [share("NEW0", ACME)], [share("NEW0", ACME), share("OLD0", "")]
    )
    archive.serve(
        nh.SYMBOL_CHANGES_URL, (200, the_list(1100).replace(b"OLD0,NEW0,23-JAN-2023", b"OLD0,NEW0,11-JAN-2022"))
    )
    assert nh.main(["fetch", "--from", start.isoformat(), "--to", days[-1].isoformat()]) == 0

    with caplog.at_level("INFO"):
        assert nh.main(["build"]) == 0
    assert "2 companies and 1 links: 1 from NSE's list, 0 by ISIN, 0 by the issuer's part of it, 0 the owner's" in (
        caplog.text
    )
    assert "1 notes for the owner in link-notes.csv: 1 returned" in caplog.text
    assert "4 candles in candles/, a file for each of 2 company ids" in caplog.text
    assert store_rows(command, "links.csv")[1] == "2022-01-11,list,1,OLD0,NEW0,"


def test_the_build_command_refuses_a_list_that_is_missing_or_no_longer_reads(command, archive, caplog):
    day = date(2022, 1, 10)
    serve_sessions(archive, command, day, [share("INFY", "INE009A01021")])
    assert nh.main(["fetch", "--from", day.isoformat(), "--to", day.isoformat()]) == 0
    listed = command / nh.SYMBOL_CHANGES_FILE
    whole = listed.read_text()

    listed.write_text(whole.replace("-JAN-", "/01/"))  # NSE writes its dates another way one day
    with caplog.at_level("WARNING"):
        assert nh.main(["build"]) == 1
    assert "1100 rows of symbol-changes.csv did not read" in caplog.text
    assert "reads as 0 changes of symbol where at least 500 are expected" in caplog.text
    assert not (command / "store").exists()

    listed.unlink()
    assert nh.main(["build"]) == 1
    listed.write_text(whole)
    assert nh.main(["build"]) == 0


def test_the_build_command_stops_at_an_override_it_cannot_read(command, archive, monkeypatch, tmp_path, caplog):
    day = date(2022, 1, 10)
    serve_sessions(archive, command, day, [share("INFY", "INE009A01021")])
    assert nh.main(["fetch", "--from", day.isoformat(), "--to", day.isoformat()]) == 0
    table = tmp_path / "overrides.csv"
    table.write_text("kind,date,symbol,other,value,source\nlink,2022-01-10,NEW,OLD,,\n")
    monkeypatch.setattr(nh, "OVERRIDES_TABLE", table)
    with caplog.at_level("ERROR"):
        assert nh.main(["build"]) == 1
    assert "line 2: a row names its source" in caplog.text and not (command / "store").exists()


# ── adjustments need a record (step 3, third part) ───────────────────────────

F = Fraction


@pytest.mark.parametrize(
    ("wording", "factor"),
    [
        ("FV SPLIT RS.10 TO RS.2", F(1, 5)),
        ("FV SPLIT RS.10/- TO RE.1/-", F(1, 10)),
        ("FV SPLT FRM RS 10 TO RE 1", F(1, 10)),
        ("FVSPLT FRM RS 10 TO RS 5", F(1, 2)),
        ("FVSPLTFRM100TO1", F(1, 100)),
        ("FV SPL RS.10TORE.1", F(1, 10)),
        ("SPLIT RS10 TO RE1", F(1, 10)),
        ("SPLT RS10TORE1", F(1, 10)),
        ("SUB DIV FRM RS 10 TO RS 2", F(1, 5)),
        ("FVS RS.10TORE.1", F(1, 10)),
        ("FV SPLT2503.61TO250.361", F(1, 10)),
        ("AGM/FV SPLT RS.10 TO RS.5", F(1, 2)),
        ("DIV-RS 2/FV-SPTLRS10TORS2", F(1, 5)),  # the numbers after the word, not the dividend's
        ("DIV 1.35+FV SPL RS10TORS2", F(1, 5)),
        ("CONSOLIDATION RE1 TO RS10", F(10)),
        ("CONSOLIDATION-RS5 TO RS10", F(2)),
        ("CONSOLIDATION RS10 TO 100", F(10)),
        ("CNSLDATNRE1 TO RS10", F(10)),  # VERTOZ, 2025: the word shortened, and run into the old face value
        ("CNSLDATN RE 1 TO RS 10", F(10)),
        ("CNSLDATNRS10 TO RS1000", F(100)),  # the 10 is the old face value, not the end of the word
        ("AGM/DIVRS10/STK SPT10 TO1", F(1, 10)),  # DWARKESH, 2017
    ],
)
def test_a_split_or_a_consolidation_reads_in_each_of_nses_wordings(wording, factor):
    assert nh.parse_purpose(wording) == nh.Terms(split=factor)


@pytest.mark.parametrize(
    ("wording", "factor"),
    [
        ("BONUS 1:1", F(1, 2)),
        ("BON 1:10", F(10, 11)),
        ("BONUS 1 : 2", F(2, 3)),
        ("BONUS- 5:1", F(1, 6)),
        ("BONUS @ 3:2", F(2, 5)),
        ("BONUS: 1:4", F(4, 5)),
        ("BONUS ISSUE 1 : 1", F(1, 2)),
        ("BONS1:1", F(1, 2)),
        ("BON-1:1", F(1, 2)),
        ("AGM/DIV-RS 1.30/BONUS 1:2", F(2, 3)),
        ("DV-FIN 7.5+SPL 7.5/BON1:1", F(1, 2)),  # SPL is a special dividend here: a split says "to"
    ],
)
def test_a_bonus_reads_in_each_of_nses_wordings(wording, factor):
    assert nh.parse_purpose(wording) == nh.Terms(bonus=factor)


def test_a_bonus_and_a_split_in_one_wording_are_both_read():
    assert nh.parse_purpose("BONUS 22:1/SPLT RS10TORE1") == nh.Terms(split=F(1, 10), bonus=F(1, 23))
    assert nh.parse_purpose("BON 1:2/SPLIT RS.10TORS.5") == nh.Terms(split=F(1, 2), bonus=F(2, 3))
    assert nh.parse_purpose("bonus1:2/fvsplit10to2") == nh.Terms(split=F(1, 5), bonus=F(2, 3))


@pytest.mark.parametrize(
    ("wording", "rights"),
    [
        ("RIGHTS 50:189 @PRM RS152", (50, 189, F(152))),
        ("RIGHTS 1:10 PRM RS 194/-", (1, 10, F(194))),
        ("RIGHTS 3:2@ PRM RS 75/-", (3, 2, F(75))),
        ("RIGHTS110:100@PRMRS1.75/", (110, 100, F(7, 4))),
        ("RIGHTS 3:19@PERM RS 1090", (3, 19, F(1090))),
        ("RIGHTS 1:4@PRIUM RS 20", (1, 4, F(20))),
        ("RIGHTS 2:5 @PREUM RS 8", (2, 5, F(8))),
        ("RIGHTS 1:1 @ PREMUM RE 1", (1, 1, F(1))),
        ("RIGHTS 1:2 @PREMIUM RS.5/", (1, 2, F(5))),
        ("RIGHTS@3:2 AT PAR", (3, 2, F(0))),
        ("RIGHTS2:3@ PAR RS10 PR SH", (2, 3, F(0))),
        ("RIGHTS 1:5", (1, 5, None)),  # no premium given: never read as none to pay
        ("RIGHT 1:5 @ PREM RS 40", (1, 5, F(40))),
        ("RGHTS 23:49@PRM RS 181/-", (23, 49, F(181))),  # DELPHIFX, 2025: the word shortened to fit the field
        ("RGHTS 6:179 PRM RS 1810", (6, 179, F(1810))),
        ("RGHTS 8:11@PRM RE 0.50/-", (8, 11, F(1, 2))),
        ("RGHT 36:311 @PRM RS 3.86", (36, 311, F(193, 50))),
        ("RGTS 33:98PRM RS 24.30/-", (33, 98, F(243, 10))),
        ("RIGTS 2:11 @ PRM RS 44/-", (2, 11, F(44))),
        ("RHTS 3:10@PRM RS.530/-", (3, 10, F(530))),
        ("RHTS 5:12@PRM RS.35 PR SH", (5, 12, F(35))),
        ("RHTS 7:5 PRM@55/DIV RE.1", (7, 5, None)),  # a premium the reading does not take: left for the owner
        ("DIV-RS1.8/RHTS1:3@PRM30/-", (1, 3, None)),
        ("INT DIV-RS 3/RGHTS @ 1:16", (1, 16, None)),
        ("AGM/DIV-RS.2/RH2:9@PRM215", (2, 9, None)),
        ("RIGHTS 1:1 AT PREMIUM", (1, 1, None)),
    ],
)
def test_a_rights_issue_reads_with_its_premium_where_nse_gives_one(wording, rights):
    assert nh.parse_purpose(wording) == nh.Terms(rights=rights)


@pytest.mark.parametrize(
    ("wording", "premium"),
    [
        ("RIGHTS 10:21 @ PREM  RS 4", None),  # HCL-INSYS, 2017: the premium was Rs 45
        ("RIGHTS 1:10 @ PREM RS 197", None),  # whole, as it happens: the file cannot say so
        ("RIGHTS 1:10 @PREM RS 197", F(197)),  # 24 characters: nothing was cut
        ("RIGHTS 1:10 PRM RS 1940/-", F(1940)),  # 25, and the number ends before the field does
        ("RHTS 8:29 @PREMIUM RS.315", None),  # the shortened word is cut as the whole one is
        ("RHTS 1:1 @PREMIUM RS.10/-", F(10)),
    ],
)
def test_a_premium_that_ends_where_nses_25_characters_end_is_not_taken(wording, premium):
    terms = nh.parse_purpose(wording)
    new, held = wording.split()[1].split(":")
    assert terms.rights == (int(new), int(held), premium)
    assert terms.cut is (len(wording) == 25 and premium is None)


@pytest.mark.parametrize(
    "wording",
    [
        "SCHEME OF ARRANGEMENT",
        "DEMERGER",
        "DE-MERGER",
        "CAPITAL REDUCTION",
        "CAP RED RS 10 TO RS 2",  # a reduction, not a split: the record's two numbers are not a ratio of shares
        "SCHEME OF AMALGAMATION",
        "COMP. SCHM. OF ARRNGNT.",
        "REDUCTION - SHARE CAPITAL",
        "SCH OF ARNGMNT/CAP REDCTN",
        "SUSPENSION DUE TO SCHEME",
        "MERGER/DEMERGER",
        "AMALGAMATION",
        "CONSO/CAP RED",
        "CAP REDN/CONSOLIDATION",
        "SCH AGMT-BONUS NCRPS 1:1",
    ],
)
def test_a_scheme_a_demerger_and_a_reduction_of_capital_are_schemes_with_no_ratio(wording):
    assert nh.parse_purpose(wording) == nh.Terms(scheme=True)


@pytest.mark.parametrize(
    ("wording", "what"),
    [
        ("FV SPLT FRM RS 126.18 TO", "split"),  # cut before its second number
        ("FV SPLIT FROM RS10 TO RS", "split"),
        ("FV SPLIT RS.2 TO RS.10", "split"),  # a split to a larger face value is not one
        ("CONSOLIDATION", "consolidation"),
        ("CONSOLIDATION RS10 TO RE1", "consolidation"),  # a consolidation to a smaller face value is not one
        ("CHANGE IN FV", "face value"),
        ("BON 1 DVR : 10 EQ SHARES", "bonus"),  # shares of another class
        ("BONUS NCRPS1:10", "bonus"),
        ("AGM/DIV-RS2/BON DEB 1:1", "bonus"),
        ("AGM/DIV-RS 2.50/BONUS", "bonus"),  # the ratio was cut off
        ("RIGHTS 1:5 PARTLY PAID", "rights"),
        ("RIGHTS: 1CCD:5EQ", "rights"),
        ("RIGHTS- 1NCD&2WRNTS:5EQSH", "rights"),
        ("RIGHTS 2FULLY/1PARTLY", "rights"),
        ("RHT EQ1:20@PRM 715&3W:1EQ", "rights"),  # each spelling of the word that reads, says so when it does not
        ("NET PROCEEDS/RHTS ENTLMNT", "rights"),
        ("RGHTS ISSUE", "rights"),
        ("RGTS", "rights"),
        ("RIGTS OF NCD 1:5", "rights"),
        ("RGHTS 1:5 PRTLY PAID", "rights"),
        ("CNSLDATN", "consolidation"),
        ("CNSLDATN RS10 TO RE1", "consolidation"),
        ("STK SPT", "split"),
        ("STK SPT 1 TO 10", "split"),
    ],
)
def test_what_looks_like_a_change_of_capital_and_does_not_read_says_so(wording, what):
    assert nh.parse_purpose(wording) == nh.Terms(unread=what)


def test_a_wording_read_in_part_keeps_what_it_read_and_says_what_it_did_not():
    assert nh.parse_purpose("DEMERGER/FV SPL/CAP REDTN") == nh.Terms(scheme=True, unread="split")
    assert nh.parse_purpose("BONUS 1:1/FV SPLT RS10 TO") == nh.Terms(bonus=F(1, 2), unread="split")


@pytest.mark.parametrize(
    "wording",
    [
        "MERGER",
        "INTERIM DIVIDEND-RS.10/-",
        "ANNUAL GENERAL MEETING",
        "SPL DIV RS 5",
        "CSKCL SHRS TO CO. SHRHLDS",  # the letters RH inside a word are not the word for a rights issue
        "DIV-0.06/CON RE 1TO RS10",  # ZEEL, 2016, of its preference shares: CON alone is not read
        "",
    ],
)
def test_a_wording_that_changes_no_share_is_passed_over(wording):
    terms = nh.parse_purpose(wording)
    assert terms == nh.Terms() and not terms.capital


def test_the_corporate_action_file_reads_in_each_of_its_three_date_formats(tmp_path):
    text = record_file(
        ("ACME", date(2010, 1, 14), "BONUS 1:1"),
        ("ACME", "05-05-2016", "FV SPLIT RS.10 TO RS.2"),
        ("ACME", "2026-12-24", "DEMERGER"),
        ("ACME", None, "CAPITAL REDUCTION", "EQ", date(2016, 5, 20)),  # a record date and no ex-date
        ("ACME", "31/02/2015", "BONUS 1:2"),  # no such day: kept, without a date
    )
    rows = nh.read_records(on_disk(tmp_path, bundle(NIFTY_2010, bc=text)))
    assert rows is not None
    assert [(row.symbol, row.ex, row.purpose) for row in rows] == [
        ("ACME", None, "BONUS 1:2"),
        ("ACME", None, "CAPITAL REDUCTION"),
        ("ACME", date(2010, 1, 14), "BONUS 1:1"),
        ("ACME", date(2016, 5, 5), "FV SPLIT RS.10 TO RS.2"),
        ("ACME", date(2026, 12, 24), "DEMERGER"),
    ]
    assert rows[2].terms == nh.Terms(bonus=F(1, 2))
    # the record date is kept where there is no ex-date, for the owner to settle the record by
    assert [row.recorded for row in rows] == [None, date(2016, 5, 20), None, None, None]
    closure = "EQ,ACME,A NAME,,21/05/2016,28/05/2016,,,,CONSOLIDATION RE1 TO RS10\n"
    (row,) = nh.read_record_rows(list(csv.reader(io.StringIO(BC_HEAD + "\n" + closure))), "a file")
    assert (row.ex, row.recorded) == (None, date(2016, 5, 21))  # or the first day of the book closure
    # the record date alone may date a record: a book closure's first day never does
    assert row.record_date is None
    assert [row.record_date for row in rows] == [None, date(2016, 5, 20), None, None, None]
    both = "EQ,ACME,A NAME,20/05/2016,21/05/2016,28/05/2016,,,,BONUS 1:1\n"
    (row,) = nh.read_record_rows(list(csv.reader(io.StringIO(BC_HEAD + "\n" + both))), "a file")
    assert (row.ex, row.recorded, row.record_date) == (None, date(2016, 5, 20), date(2016, 5, 20))
    dated = "EQ,ACME,A NAME,20/05/2016,,,19/05/2016,,,BONUS 1:1\n"
    (row,) = nh.read_record_rows(list(csv.reader(io.StringIO(BC_HEAD + "\n" + dated))), "a file")
    assert (row.ex, row.recorded, row.record_date) == (date(2016, 5, 19), None, None)


def test_a_record_is_read_once_from_the_rows_of_the_kept_series_and_from_no_other(tmp_path):
    ex = date(2010, 1, 14)
    text = record_file(
        ("ACME", ex, "BONUS 1:1", "BE"),
        ("ACME", ex, "BONUS 1:1", "EQ"),
        ("ACME", ex, "BONUS  1:1 ", "BL"),  # the block-deal window: the same record again
        ("SMALLCO", ex, "BONUS 1:1", "SM"),  # the SME platform is not in the store
        ("ACME", ex, "bonus 1:1", "BZ"),
        ("ACME", ex, "ANNUAL GENERAL MEETING"),
    )
    rows = nh.read_records(on_disk(tmp_path, bundle(NIFTY_2010, bc=text)))
    assert rows == [nh.RecordRow("ACME", ex, "BONUS 1:1", nh.Terms(bonus=F(1, 2)))]


def test_a_bundle_with_no_corporate_action_file_is_unreadable_and_an_empty_one_is_no_records(tmp_path):
    with pytest.raises(nh.Unreadable, match="has no corporate-action file"):
        nh.read_records(on_disk(tmp_path, bundle(NIFTY_2010, bc=None)))
    assert nh.read_records(on_disk(tmp_path, bundle(NIFTY_2010, bc=""))) is None  # NSE's file of 2022-01-10
    assert nh.read_records(on_disk(tmp_path, bundle(NIFTY_2010, bc=BC_HEAD + "\n"))) == []
    assert nh.read_records(on_disk(tmp_path, bundle(NIFTY_2010))) == []  # a dividend and a bond's interest


@pytest.mark.parametrize(
    ("text", "said"),
    [
        (record_file(head="SYMBOL,SERIES,EX_DT,PURPOSE"), "the header of its corporate-action file is not one"),
        (record_file(head=BC_HEAD.replace("EX_DT", "EX_DATE")), "the header of its corporate-action file is not one"),
        (record_file(head=BC_HEAD.replace("RECORD_DT,", "")), "the header of its corporate-action file is not one"),
        (record_file() + "EQ,ACME,A NAME,14/01/2010\n", "a row of 4 cells in its corporate-action file"),
    ],
)
def test_a_corporate_action_file_that_does_not_read_is_unreadable(tmp_path, text, said):
    with pytest.raises(nh.Unreadable, match=said):
        nh.read_records(on_disk(tmp_path, bundle(NIFTY_2010, bc=text)))


def test_the_face_values_are_read_from_the_bundles_market_capitalisation_file(tmp_path):
    assert nh.read_face_values(on_disk(tmp_path, bundle(NIFTY_2010))) == {}  # the bundles of 2010 have none
    text = mcap_file({"20MICRONS": "5.00", "UGROCAP": "10.00", "ODD": "n/a", "NIL": "0.00"})
    text += "05 JUL 2024,GOLDBEES,MF,A NAME,Listed,05 JUL 2024, 1.00, 1, 1.00, 1.00\n"
    assert nh.read_face_values(on_disk(tmp_path, bundle(NIFTY_2010, mcap=text))) == {
        "20MICRONS": F(5),
        "UGROCAP": F(10),
    }
    with pytest.raises(nh.Unreadable, match="the header of its market-capitalisation file is not one"):
        nh.read_face_values(on_disk(tmp_path, bundle(NIFTY_2010, mcap="Symbol,Series,Face\nACME,EQ,10\n")))


@pytest.mark.parametrize(
    ("factor", "ratio", "passes"),
    [
        (0.5, 0.5, True),
        (0.5, 0.59, True),  # within 20% of the factor
        (0.5, 0.61, False),
        (0.5, 0.41, True),
        (0.5, 0.39, False),
        (10 / 11, 0.92, True),  # a bonus of 1:10
        (10 / 11, 0.954, True),
        (0.75, 0.87, True),  # a bonus of 1:3
        (0.75, 0.875, False),  # halfway to 1 is not nearer to the factor
        (10 / 11, 0.96, False),
        (10 / 11, 1.0, False),  # a quiet morning: within 20% of the factor, and no bonus in it
        (10 / 11, 0.74, True),
        (10.0, 11.9, True),  # a consolidation
        (10.0, 12.1, False),
        (10.0, 8.1, True),
        (10.0, 7.9, False),
        (1.1, 1.06, True),
        (1.1, 1.04, False),  # nearer to 1
    ],
)
def test_the_count_factor_must_lie_within_20_percent_of_the_open_and_nearer_to_it_than_to_1(factor, ratio, passes):
    assert nh.count_test(ratio, factor) is passes


@pytest.mark.parametrize(
    ("factor", "ratio", "passes"),
    [
        (2 / 3, 0.528, True),  # AHLEAST: the open holds the demerger's fall as well
        (2 / 3, 0.1, True),
        (2 / 3, 0.79, True),
        (2 / 3, 0.81, False),  # only a higher open fails
        (2 / 3, 1.0, False),
        (10 / 11, 0.96, False),  # and one nearer to 1 is a higher open
        (10.0, 3.0, True),
        (10.0, 12.1, False),
    ],
)
def test_beside_a_scheme_record_only_a_higher_open_fails_the_count_test(factor, ratio, passes):
    assert nh.count_test(ratio, factor, scheme=True) is passes


def D(n: int) -> date:
    return START + timedelta(days=n)


class Market:
    """The companies and their records, a session at a time, in the order ``build`` feeds them."""

    def __init__(self, changes: Iterable[nh.SymbolChange] = (), paid=None, owned=()) -> None:
        self.identity, self.actions = nh.Identity(changes), nh.Actions(paid, owned)

    def session(self, n: int, prices, *records, faces=None, isins=None, empty: bool = False) -> None:
        """Session ``n``: each symbol's open and close, then the day's bundle as (symbol, ex-date, wording).

        ``undated`` makes a record with a record date and no ex-date.
        """
        day, isins = D(n), isins or {}
        linked = len(self.identity.links)
        ids = self.identity.session(day, {symbol: isins.get(symbol, "") for symbol in prices})
        for link in self.identity.links[linked:]:
            if link.absorbed is not None:
                self.actions.merge(link.absorbed, link.company)
        rows = {
            ids[symbol]: nh.PriceRow(symbol, "EQ", isins.get(symbol, ""), o, max(o, c), min(o, c), c, c, 1000, 1e5)
            for symbol, (o, c) in prices.items()
        }
        self.actions.session(day, rows, self.identity.company_of)
        listed = [
            nh.RecordRow(symbol, D(ex) if isinstance(ex, int) else ex, wording, nh.parse_purpose(wording), *more)
            for symbol, ex, wording, *more in records
        ]
        self.actions.publish(day, None if empty else listed, self.identity.company_of, faces)

    def acted(self) -> list[tuple[int, str, str, Fraction | None]]:
        return [((a.session - START).days, a.symbol, a.status, a.count) for a in self.actions.actions]

    def noted(self) -> list[tuple[int, str, str, str, str]]:
        return [((n.day - START).days, n.what, n.symbol, n.purpose, n.other) for n in self.actions.notes]

    def waiting(self) -> list[tuple[str, str]]:
        return [(record.symbol, record.purpose) for record in self.actions.waiting()]


def test_a_split_takes_effect_at_the_open_of_its_ex_date_and_is_tested_there():
    market = Market()
    market.session(0, {"ACME": (100, 100)}, ("ACME", 3, "FV SPLT FRM RS 10 TO RS 2"))
    market.session(1, {"ACME": (101, 104)})
    market.session(2, {"ACME": (104, 105)})  # the record has left the bundles: it is not dropped for that
    assert market.actions.actions == [] and market.waiting() == [("ACME", "FV SPLT FRM RS 10 TO RS 2")]

    market.session(3, {"ACME": (21.5, 30)})
    (action,) = market.actions.actions
    assert (action.session, action.ex, action.company, action.symbol) == (D(3), D(3), 1, "ACME")
    assert (action.status, action.count) == ("ok", F(1, 5))
    assert (action.open, action.last_close, action.last_session) == (21.5, 105, D(2))
    assert (action.rights, action.scheme, action.paid) == (None, None, None)
    assert [(r.published, r.ex, r.purpose) for r in action.records] == [(D(0), D(3), "FV SPLT FRM RS 10 TO RS 2")]

    market.session(4, {"ACME": (30, 31)})
    assert len(market.actions.actions) == 1 and market.waiting() == [] and market.noted() == []


@pytest.mark.parametrize(
    ("wording", "open_", "count"),
    [
        ("BONUS 1:1", 50, F(1, 2)),
        ("BONUS 5:1", 17, F(1, 6)),
        ("CONSOLIDATION RE1 TO RS10", 1010, F(10)),
        ("BON 1:2/SPLIT RS.10TORS.5", 33, F(1, 3)),
    ],
)
def test_the_count_factor_is_the_split_or_consolidation_ratio_times_the_bonus_ratio(wording, open_, count):
    market = Market()
    market.session(0, {"ACME": (100, 100)}, ("ACME", 1, wording))
    market.session(1, {"ACME": (open_, open_)})
    assert market.acted() == [(1, "ACME", "ok", count)]


def test_the_records_of_one_session_are_one_action_and_a_record_under_another_wording_counts_once():
    market = Market()
    market.session(0, {"ACME": (100, 100)}, ("ACME", 2, "BONUS 1:1"), ("ACME", 2, "FV SPLIT RS.10 TO RS.5"))
    market.session(1, {"ACME": (100, 100)}, ("ACME", 2, "BON 1:1"), ("ACME", 2, "BONUS 1 : 1"))
    market.session(2, {"ACME": (25, 26)})
    (action,) = market.actions.actions
    assert (action.status, action.count) == ("ok", F(1, 4))  # a half and a half: the bonus is not counted three times
    assert [record.purpose for record in action.records] == ["BONUS 1:1", "FV SPLIT RS.10 TO RS.5"]


def test_two_ratios_of_one_kind_on_one_session_are_a_conflict_and_give_no_factor():
    """GRUH, 2012-07-24: NSE's bundles carried a split to Rs 5 and a split to Rs 2 for one date."""
    market = Market()
    market.session(0, {"GRUH": (750, 754.75), "SKIPPER": (260, 259.85)}, ("GRUH", 2, "FV SPLIT FRM RS10 TO RS5"))
    market.session(
        1,
        {"GRUH": (750, 754.75), "SKIPPER": (260, 259.85)},
        ("GRUH", 2, "FV SPLIT FRM RS10 TO RS2"),
        ("SKIPPER", 2, "RIGHTS 1:10 PRM RS 194/-"),
        ("SKIPPER", 2, "RIGHTS 1:10 PRM RS 193/-"),
        faces={"SKIPPER": F(1)},
    )
    market.session(2, {"GRUH": (152.45, 153), "SKIPPER": (253, 253)})
    assert market.acted() == [(2, "GRUH", "conflict", None), (2, "SKIPPER", "conflict", None)]
    assert [action.rights for action in market.actions.actions] == [None, None]


UGRO = "RIGHTS 50:189 @PRM RS152"


def test_the_rights_factor_is_the_theoretical_price_over_the_last_close_and_has_no_test():
    market = Market()
    market.session(0, {"UGROCAP": (200, 200)}, ("UGROCAP", 2, UGRO), faces={"UGROCAP": F(5)})
    market.session(1, {"UGROCAP": (200, 200)}, faces={"UGROCAP": F(10)})  # the latest bundle before the session
    market.session(2, {"UGROCAP": (120, 121)}, faces={"UGROCAP": F(2)})  # whatever the open, and not this bundle
    (action,) = market.actions.actions
    assert (action.status, action.count, action.scheme, action.paid) == ("ok", None, None, F(162))
    assert action.rights == pytest.approx((189 * 200 + 50 * 162) / (239 * 200))  # 0.9603


@pytest.mark.parametrize(
    ("wording", "face_before", "status"),
    [
        ("RIGHTS 1:5", True, "no_premium"),
        ("RIGHTS 1:5 AT PREMIUM", True, "no_premium"),
        ("RIGHTS 10:21 @ PREM  RS 4", True, "premium_cut"),
        (UGRO, False, "no_face_value"),  # the session's own bundle gives it too late
    ],
)
def test_a_rights_issue_without_the_price_paid_is_unresolved(wording, face_before, status):
    market = Market()
    market.session(0, {"ACME": (200, 200)}, ("ACME", 1, wording), faces={"ACME": F(10)} if face_before else None)
    market.session(1, {"ACME": (190, 190)}, faces={"ACME": F(10)})
    (action,) = market.actions.actions
    assert (action.status, action.rights, action.paid) == (status, None, None)


@pytest.mark.parametrize(
    ("last", "factor"), [(150.0, None), (162.0, None), (162.5, (189 * 162.5 + 50 * 162) / (239 * 162.5))]
)
def test_a_rights_share_priced_at_or_above_the_last_close_gives_no_factor(last, factor):
    market = Market()
    market.session(0, {"UGROCAP": (last, last)}, ("UGROCAP", 1, UGRO), faces={"UGROCAP": F(10)})
    market.session(1, {"UGROCAP": (last, last)})
    (action,) = market.actions.actions
    assert (action.status, action.paid) == ("ok", F(162))
    assert action.rights == (None if factor is None else pytest.approx(factor))


def test_the_rights_factor_is_taken_on_the_last_close_after_the_count_factor():
    market = Market()
    records = [("ACME", 1, "BONUS 1:1"), ("ACME", 1, "RIGHTS 1:1 @ PREM RS 40")]
    market.session(0, {"ACME": (200, 200)}, *records, faces={"ACME": F(10)})
    market.session(1, {"ACME": (80, 80)})
    (action,) = market.actions.actions
    # the close is Rs 100 on the new count; one new share at Rs 50 for each held makes Rs 75
    assert (action.status, action.count, action.paid) == ("ok", F(1, 2), F(50))
    assert action.rights == pytest.approx(0.75)


def test_a_rights_issue_whose_count_fails_its_test_gets_no_factor():
    market = Market()
    records = [("ACME", 1, "BONUS 1:1"), ("ACME", 1, "RIGHTS 1:1 @ PREM RS 40")]
    market.session(0, {"ACME": (200, 200)}, *records, faces={"ACME": F(10)})
    market.session(1, {"ACME": (200, 200)})
    (action,) = market.actions.actions
    assert (action.status, action.count, action.rights, action.paid) == ("count_test", F(1, 2), None, None)


def test_a_split_on_the_session_of_a_rights_issue_leaves_its_face_value_unknown():
    market = Market()
    records = [("ACME", 1, "FV SPLIT RS.10 TO RS.5"), ("ACME", 1, "RIGHTS 1:1 @ PREM RS 40")]
    market.session(0, {"ACME": (200, 200)}, *records, faces={"ACME": F(10)})  # Rs 10 is the face value before the split
    market.session(1, {"ACME": (100, 100)})
    (action,) = market.actions.actions
    assert (action.status, action.count, action.rights) == ("no_face_value", F(1, 2), None)


@pytest.mark.parametrize(
    ("wording", "face_before", "new", "held"),
    [
        ("RIGHTS 1:5", True, 1, 5),  # no premium
        ("RIGHTS 1:5 AT PREMIUM", True, 1, 5),
        ("RIGHTS 10:21 @ PREM  RS 4", True, 10, 21),  # a premium that may be cut
        (UGRO, False, 50, 189),  # no face value in a bundle before the session
    ],
)
def test_the_owners_price_paid_settles_a_rights_issue_whose_record_does_not_give_it(wording, face_before, new, held):
    market = Market(paid={("ACME", D(1)): F(162)})
    market.session(0, {"ACME": (200, 200)}, ("ACME", 1, wording), faces={"ACME": F(10)} if face_before else None)
    market.session(1, {"ACME": (190, 190)}, faces={"ACME": F(10)})
    (action,) = market.actions.actions
    assert (action.status, action.paid, action.owner_paid) == ("ok", F(162), True)
    assert action.rights == pytest.approx((held * 200 + new * 162) / ((new + held) * 200))
    assert market.actions.unpriced() == []


def test_the_owners_price_stands_over_a_premium_that_read_whole_and_a_face_value_the_bundle_gave():
    market = Market(paid={("UGROCAP", D(1)): F("165.5")})
    market.session(0, {"UGROCAP": (200, 200)}, ("UGROCAP", 1, UGRO), faces={"UGROCAP": F(10)})  # Rs 162 by the record
    market.session(1, {"UGROCAP": (190, 190)})
    (action,) = market.actions.actions
    assert (action.status, action.paid, action.owner_paid) == ("ok", F("165.5"), True)
    assert action.rights == pytest.approx((189 * 200 + 50 * 165.5) / (239 * 200))


@pytest.mark.parametrize(("price", "factor"), [(200, None), (250, None), ("199.95", (5 * 200 + 199.95) / (6 * 200))])
def test_the_owners_price_at_or_above_the_last_close_gives_no_factor_and_is_still_the_price_paid(price, factor):
    market = Market(paid={("ACME", D(1)): F(price)})
    market.session(0, {"ACME": (200, 200)}, ("ACME", 1, "RIGHTS 1:5"))
    market.session(1, {"ACME": (200, 200)})
    (action,) = market.actions.actions
    assert (action.status, action.paid, action.owner_paid) == ("ok", F(price), True)
    assert action.rights == (None if factor is None else pytest.approx(factor))


@pytest.mark.parametrize(("price", "factor"), [(45, (100 + 45) / 200), (100, None), (150, None)])
def test_the_owners_price_settles_a_rights_issue_on_the_session_of_a_split_on_the_close_after_the_split(price, factor):
    market = Market(paid={("ACME", D(1)): F(price)})
    records = [("ACME", 1, "FV SPLIT RS.10 TO RS.5"), ("ACME", 1, "RIGHTS 1:1 @ PREM RS 40")]
    market.session(0, {"ACME": (200, 200)}, *records, faces={"ACME": F(10)})
    market.session(1, {"ACME": (100, 100)})
    (action,) = market.actions.actions
    assert (action.status, action.count, action.paid) == ("ok", F(1, 2), F(price))
    # one new share for each held, at Rs 100 after the split: Rs 150 is above that close, though below the Rs 200
    assert action.rights == (None if factor is None else pytest.approx(factor))


def test_with_the_owners_price_two_records_that_differ_in_their_premium_alone_are_one_offer():
    """SKIPPER, 2024-01-12: one bundle said a premium of Rs 194 and a later one Rs 193, for one in ten."""
    records = [("SKIPPER", 2, "RIGHTS 1:10 PRM RS 194/-"), ("SKIPPER", 2, "RIGHTS 1:10 PRM RS 193/-")]
    market = Market(paid={("SKIPPER", D(2)): F(195)})
    market.session(0, {"SKIPPER": (260, 259.85)}, records[0])
    market.session(1, {"SKIPPER": (260, 259.85)}, records[1], faces={"SKIPPER": F(1)})
    market.session(2, {"SKIPPER": (253, 253)})
    (action,) = market.actions.actions
    assert (action.status, action.paid, action.owner_paid, len(action.records)) == ("ok", F(195), True, 2)
    assert action.rights == pytest.approx((10 * 259.85 + 195) / (11 * 259.85))


@pytest.mark.parametrize(
    ("records", "open_", "status"),
    [
        ([("ACME", 1, "RIGHTS 1:5 @ PREM RS 40"), ("ACME", 1, "RIGHTS 2:5 @ PREM RS 40")], 190, "conflict"),
        ([("ACME", 1, "BONUS 1:1"), ("ACME", 1, "RIGHTS 1:5")], 190, "count_test"),
        ([("ACME", 1, "BONUS 1:1"), ("ACME", 1, "BONUS 1:2"), ("ACME", 1, "RIGHTS 1:5")], 100, "conflict"),
    ],
)
def test_the_owners_price_settles_the_price_and_nothing_else_of_an_action(records, open_, status):
    market = Market(paid={("ACME", D(1)): F(50)})
    market.session(0, {"ACME": (200, 200)}, *records, faces={"ACME": F(10)})
    market.session(1, {"ACME": (open_, open_)})
    (action,) = market.actions.actions
    assert (action.status, action.rights, action.paid, action.owner_paid) == (status, None, None, False)
    assert market.actions.unpriced() == []  # the row met its record: it is the action that is open


@pytest.mark.parametrize("named", ["OLD", "NEW"])
def test_the_owners_price_is_matched_by_the_company_on_the_session_whichever_of_its_symbols_the_row_names(named):
    market = Market(paid={(named, D(2)): F(50)})
    market.session(0, {"OLD": (200, 200)}, ("OLD", 2, "RIGHTS 1:1 @ PREM RS 40"), isins={"OLD": ACME})
    market.session(1, {"NEW": (200, 200)}, isins={"NEW": ACME})  # the same ISIN: the company goes on as NEW
    market.session(2, {"NEW": (125, 125)}, isins={"NEW": ACME})
    (action,) = market.actions.actions
    assert (action.symbol, action.status, action.paid, action.owner_paid) == ("NEW", "ok", F(50), True)
    assert action.rights == pytest.approx(0.625) and market.actions.unpriced() == []


def test_the_owners_price_is_for_the_record_of_its_ex_date_and_one_that_meets_none_is_named():
    paid = {
        ("ACME", D(2)): F(50),  # the record's ex-date: the company does not trade that day
        ("ACME", D(3)): F(60),  # the session it takes effect on is not the record's date
        ("BETA", D(2)): F(70),  # another company
        ("GAMMA", D(4)): F(80),  # a bonus that day and no rights record
        ("NOSUCH", D(2)): F(90),  # a symbol that never traded
    }
    market = Market(paid=paid)
    quiet = {"BETA": (10, 10), "GAMMA": (300, 300)}
    records = [("ACME", 2, "RIGHTS 1:1 @ PREM RS 40"), ("GAMMA", 4, "BONUS 1:1")]
    market.session(0, {"ACME": (200, 200), **quiet}, *records)
    market.session(2, quiet)
    market.session(3, {"ACME": (125, 125), **quiet})
    market.session(4, {"ACME": (125, 125), "BETA": (10, 10), "GAMMA": (150, 150)})
    acme, gamma = market.actions.actions
    assert (acme.session, acme.ex, acme.status, acme.paid) == (D(3), D(2), "ok", F(50))
    assert (gamma.status, gamma.count, gamma.paid, gamma.owner_paid) == ("ok", F(1, 2), None, False)
    assert market.actions.unpriced() == [("BETA", D(2)), ("NOSUCH", D(2)), ("ACME", D(3)), ("GAMMA", D(4))]


@pytest.mark.parametrize(("second", "status", "paid"), [(50, "ok", F(50)), (51, "no_face_value", None)])
def test_two_rows_that_give_one_company_two_prices_for_one_date_give_none(second, status, paid):
    market = Market(paid={("OLD", D(2)): F(50), ("NEW", D(2)): F(second)})
    market.session(0, {"OLD": (200, 200)}, ("OLD", 2, "RIGHTS 1:1 @ PREM RS 40"), isins={"OLD": ACME})
    market.session(1, {"NEW": (200, 200)}, isins={"NEW": ACME})
    market.session(2, {"NEW": (125, 125)}, isins={"NEW": ACME})
    (action,) = market.actions.actions
    assert (action.status, action.paid, action.owner_paid) == (status, paid, paid is not None)
    assert market.actions.unpriced() == ([] if paid else [("NEW", D(2)), ("OLD", D(2))])


def owned(symbol: str, ex: int | date, wording: str) -> nh.Record:
    """A ``record`` row of the owner's table, as the reader hands it on."""
    when = D(ex) if isinstance(ex, int) else ex
    return nh.Record(date.min, symbol, when, wording, nh.parse_purpose(wording, printed=False), owner=True)


def test_the_owners_record_makes_the_action_nse_has_no_record_of():
    row = owned("ACME", 2, "BONUS 1:1")
    market = Market(owned=[row])
    market.session(0, {"ACME": (200, 200)})
    market.session(1, {"ACME": (200, 200)})
    assert market.actions.actions == [] and market.waiting() == [("ACME", "BONUS 1:1")]

    market.session(2, {"ACME": (100, 101)})
    (action,) = market.actions.actions
    assert (action.session, action.ex, action.status, action.count) == (D(2), D(2), "ok", F(1, 2))
    assert action.records == (row,) and (action.open, action.last_close) == (100, 200)
    assert market.waiting() == [] and market.noted() == [] and market.actions.idle() == []


@pytest.mark.parametrize("with_row", [True, False])
def test_the_owners_record_makes_the_action_of_a_record_that_came_on_its_ex_date(with_row):
    """HAL, 2023-09-28: the bundle of the day itself was the first to carry the split."""
    market = Market(owned=[owned("HAL", 2, "FV SPLIT RS 10 TO RS 5")] if with_row else [])
    market.session(0, {"HAL": (3900, 3900)})
    market.session(1, {"HAL": (3900, 3900)})
    market.session(2, {"HAL": (1950, 1960)}, ("HAL", 2, "FV SPLIT RS.10 TO RS.5"))
    market.session(3, {"HAL": (1960, 1960)})
    if with_row:
        assert market.acted() == [(2, "HAL", "ok", F(1, 2))]
        assert market.noted() == [(2, "overridden", "HAL", "FV SPLIT RS.10 TO RS.5", str(D(2)))]
    else:
        assert market.acted() == [] and market.noted() == [(2, "late", "HAL", "FV SPLIT RS.10 TO RS.5", "")]


@pytest.mark.parametrize(
    ("said_for", "published", "true"),
    [(2, 0, 4), (4, 0, 2), (5, 3, 2), (4, 4, 2)],  # NSE's date before the true one, after it, and published after it
)
def test_the_owners_record_gives_the_true_date_and_nses_record_of_the_same_makes_no_action(said_for, published, true):
    market = Market(owned=[owned("ACME", true, "BONUS 1:1")])
    for n in range(7):
        price = (200, 200) if n < true else (100, 100)
        market.session(n, {"ACME": price}, *([("ACME", said_for, "BONUS 1 : 1")] if n == published else []))
    assert market.acted() == [(true, "ACME", "ok", F(1, 2))]  # and none on the date NSE gave
    assert market.noted() == [(published, "overridden", "ACME", "BONUS 1 : 1", str(D(true)))]
    assert market.waiting() == []


@pytest.mark.parametrize(("apart", "stands_alone"), [(60, False), (61, True)])
def test_the_owners_record_stands_for_nses_within_sixty_days_and_not_beyond(apart, stands_alone):
    market = Market(owned=[owned("ACME", 1, "BONUS 1:1")])
    market.session(0, {"ACME": (200, 200)}, ("ACME", 1 + apart, "BONUS 1:1"))
    market.session(1, {"ACME": (100, 100)})
    market.session(1 + apart, {"ACME": (100, 100)})
    if stands_alone:  # another record: it makes its own action, and its test fails
        assert market.acted() == [(1, "ACME", "ok", F(1, 2)), (62, "ACME", "count_test", F(1, 2))]
        assert market.noted() == []
    else:
        assert market.acted() == [(1, "ACME", "ok", F(1, 2))]
        assert market.noted() == [(0, "overridden", "ACME", "BONUS 1:1", str(D(1)))]


def test_nses_record_in_two_wordings_is_set_aside_once():
    market = Market(owned=[owned("ACME", 2, "BONUS 1:1")])
    market.session(0, {"ACME": (200, 200)}, ("ACME", 2, "BONUS 1:1"), ("ACME", 2, "BONUS 1 : 1"))
    market.session(1, {"ACME": (200, 200)}, ("ACME", 2, "BONUS  1:1"), ("ACME", 3, "BONUS 1:1"))
    market.session(2, {"ACME": (100, 100)})
    market.session(3, {"ACME": (100, 100)})
    assert market.acted() == [(2, "ACME", "ok", F(1, 2))]
    assert market.noted() == [
        (0, "overridden", "ACME", "BONUS 1:1", str(D(2))),
        (1, "overridden", "ACME", "BONUS 1:1", str(D(2))),  # the same for another date
    ]


@pytest.mark.parametrize(("open_", "status"), [(100, "ok"), (119, "ok"), (121, "count_test"), (200, "count_test")])
def test_the_owners_record_is_put_to_the_count_test_as_any_other(open_, status):
    market = Market(owned=[owned("ACME", 1, "BONUS 1:1")])
    market.session(0, {"ACME": (200, 200)})
    market.session(1, {"ACME": (open_, open_)})
    assert market.acted() == [(1, "ACME", status, F(1, 2))]
    assert market.actions.idle() == []  # it made its action: what the action came to is the action's to say


@pytest.mark.parametrize(
    ("symbol", "records", "row", "open_", "count"),
    [
        ("CUB", [("CUB", 2, "BONUS 1:1"), ("CUB", 2, "BONUS 1:10")], "BONUS 1:10", 182, F(10, 11)),
        (
            "GRUH",
            [("GRUH", 2, "FV SPLIT RS.10 TO RS.5"), ("GRUH", 2, "FV SPLIT RS.10 TO RS.2")],
            "FV SPLIT RS 10 TO RS 2",
            40,
            F(1, 5),
        ),
        ("ACME", [("ACME", 2, "BONUS 1:1"), ("ACME", 2, "BONUS 1:10")], "BONUS 3:1", 50, F(1, 4)),  # neither
    ],
)
def test_the_owners_record_stands_over_two_ratios_of_its_kind_on_its_session(symbol, records, row, open_, count):
    for table in ([owned(symbol, 2, row)], []):
        market = Market(owned=table)
        market.session(0, {symbol: (200, 200)}, *records)
        market.session(1, {symbol: (200, 200)})
        market.session(2, {symbol: (open_, open_)})
        (action,) = market.actions.actions
        if table:
            assert (action.status, action.count) == ("ok", count)
            assert action.records[0] is table[0] and len(action.records) == 3 - len(market.noted())
        else:
            assert (action.status, action.count) == ("conflict", None)


def test_two_records_of_the_owners_that_give_two_ratios_for_one_session_are_a_conflict():
    market = Market(owned=[owned("ACME", 1, "BONUS 1:1"), owned("ACME", 1, "BONUS 1:10")])
    market.session(0, {"ACME": (200, 200)})
    market.session(1, {"ACME": (100, 100)})
    assert market.acted() == [(1, "ACME", "conflict", None)]


@pytest.mark.parametrize(
    ("row", "open_", "status", "count"),
    [
        ("BONUS 1:1", 50, "ok", F(1, 4)),  # the kind NSE's wording did not give
        ("FV SPLIT RS 10 TO RS 5", 100, "wording", F(1, 2)),  # another kind: the bonus is still not read
        ("DEMERGER", 100, "wording", F(1, 2)),
    ],
)
def test_the_owners_record_settles_a_wording_that_did_not_read_where_it_says_that_kind(row, open_, status, count):
    market = Market(owned=[owned("ACME", 1, row)])
    market.session(0, {"ACME": (200, 200)}, ("ACME", 1, "FV SPLIT RS.10 TO RS.5 BON"))
    market.session(1, {"ACME": (open_, open_)})
    assert market.acted() == [(1, "ACME", status, count)]


def test_nses_own_record_of_a_kind_does_not_settle_a_wording_of_nses_that_did_not_read():
    market = Market()
    market.session(0, {"ACME": (200, 200)}, ("ACME", 1, "FV SPLIT RS.10 TO RS.5 BON"), ("ACME", 1, "BONUS 1:1"))
    market.session(1, {"ACME": (50, 50)})
    assert market.acted() == [(1, "ACME", "wording", F(1, 4))]


def test_the_owners_record_and_nses_of_another_kind_make_one_action():
    market = Market(owned=[owned("ACME", 1, "BONUS 1:1")])
    market.session(0, {"ACME": (200, 200)}, ("ACME", 1, "FV SPLIT RS.10 TO RS.5"))
    market.session(1, {"ACME": (50, 50)})
    (action,) = market.actions.actions
    assert (action.status, action.count) == ("ok", F(1, 4))
    assert [(r.owner, r.purpose) for r in action.records] == [(True, "BONUS 1:1"), (False, "FV SPLIT RS.10 TO RS.5")]


@pytest.mark.parametrize(
    ("row", "faces", "paid", "status", "price"),
    [
        ("RIGHTS 1:1", None, {("ACME", D(1)): F(50)}, "ok", F(50)),  # the owner's record and the owner's price
        ("RIGHTS 1:1 @ PREMIUM RS 40", {"ACME": F(10)}, None, "ok", F(50)),  # its premium and the bundle's face value
        ("RIGHTS 1:1 @ PREMIUM RS 40", None, None, "no_face_value", None),
        ("RIGHTS 1:1", {"ACME": F(10)}, None, "no_premium", None),
    ],
)
def test_the_owners_rights_record_needs_its_price_as_nses_does(row, faces, paid, status, price):
    market = Market(paid=paid, owned=[owned("ACME", 1, row)])
    market.session(0, {"ACME": (200, 200)}, faces=faces)
    market.session(1, {"ACME": (125, 125)})
    (action,) = market.actions.actions
    assert (action.status, action.paid) == (status, price)
    assert action.rights == (pytest.approx(0.625) if price else None)


@pytest.mark.parametrize("wording", ["BONUS 1:1", "RIGHTS 1:1 @ PREMIUM RS 40", "DEMERGER"])
def test_the_owners_record_takes_effect_on_its_date_and_on_no_later_session(wording):
    """NSE's record waits for its company to trade. The owner's names the session: nothing tests a later one."""
    row = owned("ACME", 1, wording)
    market = Market(owned=[row])
    market.session(0, {"ACME": (200, 200), "BETA": (10, 10)}, faces={"ACME": F(10)})
    market.session(1, {"BETA": (10, 10)})  # ACME does not trade on the row's date
    assert market.noted() == [] and market.waiting() == [("ACME", wording)]
    market.session(2, {"ACME": (100, 100), "BETA": (10, 10)})
    market.session(3, {"ACME": (100, 100), "BETA": (10, 10)})
    assert market.actions.actions == [] and market.waiting() == []
    assert market.noted() == [(2, "not_traded", "ACME", wording, "")]
    assert market.actions.idle() == [row]


def test_the_owners_record_dated_before_the_first_session_makes_no_action():
    row = owned("ACME", -1, "BONUS 1:1")
    market = Market(owned=[row])
    market.session(0, {"ACME": (100, 100)})
    market.session(1, {"ACME": (100, 100)})
    assert market.actions.actions == [] and market.noted() == [(0, "not_traded", "ACME", "BONUS 1:1", "")]


def test_the_owners_record_under_a_symbol_not_known_by_its_date_makes_no_action():
    row = owned("NEW", 1, "DEMERGER")
    market = Market(owned=[row])
    market.session(0, {"OLD": (200, 200)}, isins={"OLD": ACME})
    market.session(1, {"OLD": (150, 150)}, isins={"OLD": ACME})
    market.session(2, {"NEW": (150, 150)}, isins={"NEW": ACME})  # the company goes on as NEW a day late for the row
    assert market.actions.actions == [] and market.noted() == [(2, "not_traded", "NEW", "DEMERGER", "")]
    assert market.actions.idle() == [row]


def test_the_owners_record_is_matched_by_its_company_under_the_symbol_before_a_rename():
    market = Market(owned=[owned("OLD", 2, "BONUS 1:1")])
    market.session(0, {"OLD": (200, 200)}, isins={"OLD": ACME})
    market.session(1, {"NEW": (200, 200)}, ("NEW", 3, "BONUS 1:1"), isins={"NEW": ACME})
    market.session(2, {"NEW": (100, 100)}, isins={"NEW": ACME})
    market.session(3, {"NEW": (100, 100)}, isins={"NEW": ACME})
    assert market.acted() == [(2, "NEW", "ok", F(1, 2))]
    assert market.noted() == [(1, "overridden", "NEW", "BONUS 1:1", str(D(2)))]


def test_the_owners_record_on_its_companys_first_session_has_no_earlier_candle_to_change():
    row = owned("ACME", 1, "BONUS 1:1")
    market = Market(owned=[row])
    market.session(0, {"BETA": (10, 10)})
    market.session(1, {"ACME": (100, 100), "BETA": (10, 10)})
    market.session(2, {"ACME": (100, 100), "BETA": (10, 10)})
    assert market.actions.actions == [] and market.noted() == [(1, "first_session", "ACME", "BONUS 1:1", "")]
    assert market.actions.idle() == [row] and market.waiting() == []


def test_the_owners_records_that_made_no_action_are_listed_by_date_then_symbol():
    rows = [
        owned("BETA", 9, "DEMERGER"),
        owned("ACME", 9, "BONUS 1:1"),
        owned("ACME", 1, "BONUS 1:1"),
        owned("NOSUCH", 1, "DEMERGER"),
    ]
    market = Market(owned=rows)
    market.session(0, {"ACME": (200, 200), "BETA": (10, 10)})
    market.session(1, {"ACME": (100, 100), "BETA": (10, 10)})
    market.session(2, {"ACME": (100, 100), "BETA": (10, 10)})
    assert market.actions.idle() == [rows[3], rows[1], rows[0]]
    assert market.waiting() == [("ACME", "BONUS 1:1"), ("BETA", "DEMERGER")]  # their date is still to come


@pytest.mark.parametrize(("open_", "ratio"), [(60, 0.6), (95, 0.95), (100, 1.0), (130, 1.3)])
def test_the_store_keeps_the_open_over_the_last_close_for_every_scheme_record_whatever_its_size(open_, ratio):
    """How large a fall a replay pays for is the replay's setting; a fall of 5% and a rise are kept all the same."""
    market = Market()
    market.session(0, {"ACME": (100, 100)}, ("ACME", 1, "DEMERGER"))
    market.session(1, {"ACME": (open_, 90)})
    (action,) = market.actions.actions
    assert (action.status, action.count, action.rights) == ("ok", None, None)
    assert action.scheme == pytest.approx(ratio)


def test_a_bonus_and_a_demerger_on_one_session_with_ahleasts_prices():
    market = Market()
    market.session(0, {"AHLEAST": (350, 350.35)}, ("AHLEAST", 1, "BONUS 1:2"), ("AHLEAST", 1, "DEMERGER"))
    market.session(1, {"AHLEAST": (185.0, 190)})
    (action,) = market.actions.actions
    assert (action.status, action.count) == ("ok", F(2, 3))  # 0.528 of the close: the test lets the lower open pass
    rebased = 350.35 * 2 / 3
    assert round(rebased, 2) == 233.57 and action.scheme is not None
    assert action.scheme == pytest.approx(185.0 / rebased)
    assert round(rebased - rebased * action.scheme, 2) == 48.57  # on each of three shares for every two held


def test_a_higher_open_beside_a_scheme_record_fails_and_the_ratio_is_still_kept():
    market = Market()
    market.session(0, {"ACME": (300, 300)}, ("ACME", 1, "BONUS 1:2"), ("ACME", 1, "DEMERGER"))
    market.session(1, {"ACME": (250, 250)})
    (action,) = market.actions.actions
    assert (action.status, action.count) == ("count_test", F(2, 3))
    assert action.scheme == pytest.approx(250 / 200)


def test_a_scheme_factor_follows_the_rights_factor_of_its_session():
    market = Market()
    records = [("ACME", 1, "RIGHTS 1:1 @ PREM RS 40"), ("ACME", 1, "DEMERGER")]
    market.session(0, {"ACME": (100, 100)}, *records, faces={"ACME": F(10)})
    market.session(1, {"ACME": (60, 60)})
    (action,) = market.actions.actions
    assert action.rights == pytest.approx(0.75) and action.scheme == pytest.approx(60 / 75)


def test_an_action_that_fails_its_test_is_listed_once_and_a_move_a_day_late_stays_in_the_price():
    market = Market()
    market.session(0, {"ACME": (100, 100)}, ("ACME", 1, "BONUS 1:10"))
    market.session(1, {"ACME": (100, 100)})  # a quiet morning: the bonus is not in this open
    market.session(2, {"ACME": (91, 91)})  # it is in this one, a day after its record: no factor is made for it
    market.session(3, {"ACME": (91, 91)})
    assert market.acted() == [(1, "ACME", "count_test", F(10, 11))]
    assert market.waiting() == [] and market.noted() == []


def test_a_large_move_with_no_record_stays_in_the_price():
    market = Market()
    for n, price in enumerate((100, 100, 20, 20)):
        market.session(n, {"ACME": (price, price)})
    assert market.actions.actions == [] and market.noted() == []


def test_a_record_on_a_day_its_company_does_not_trade_takes_effect_on_its_next_session():
    """ABMINTLTD's bonus of 5:1 was recorded for 2017-03-15, and the share next traded on the 16th."""
    quiet = {"INFY": (1500, 1500)}
    market = Market()
    market.session(0, {"ABMINTLTD": (600, 600), **quiet}, ("ABMINTLTD", 2, "BONUS 5:1"))
    market.session(1, {"ABMINTLTD": (600, 606), **quiet})
    market.session(2, quiet)
    assert market.actions.actions == [] and market.waiting() == [("ABMINTLTD", "BONUS 5:1")]

    market.session(4, {"ABMINTLTD": (101, 104), **quiet})  # and day 3 was a holiday
    (action,) = market.actions.actions
    assert (action.session, action.ex, action.status, action.count) == (D(4), D(2), "ok", F(1, 6))
    assert (action.open, action.last_close, action.last_session) == (101, 606, D(1))


@pytest.mark.parametrize("published", [2, 3])
def test_a_record_first_published_on_its_session_or_later_is_late_and_not_applied(published):
    market = Market()
    for n in range(5):
        records = [("ACME", 2, "BONUS 1:1")] if n >= published else []
        market.session(n, {"ACME": (100, 100) if n < 2 else (50, 50)}, *records)
    assert market.actions.actions == [] and market.waiting() == []
    assert market.noted() == [(published, "late", "ACME", "BONUS 1:1", "")]  # once, however long the bundles carry it


def test_a_record_published_after_its_ex_date_is_in_time_while_its_company_has_not_traded_since():
    quiet = {"INFY": (1500, 1500)}
    market = Market()
    market.session(0, {"ACME": (100, 100), **quiet})
    market.session(1, quiet)
    market.session(2, quiet, ("ACME", 1, "BONUS 1:1"))  # a bundle dated before the session it takes effect on
    market.session(3, {"ACME": (50, 50), **quiet})
    assert market.acted() == [(3, "ACME", "ok", F(1, 2))] and market.noted() == []


def test_a_record_for_a_symbol_that_has_not_traded_yet_waits_for_it():
    quiet = {"INFY": (1500, 1500)}
    market = Market()
    market.session(0, quiet, ("NEWCO", 3, "BONUS 1:1"))
    market.session(1, {"NEWCO": (100, 100), **quiet})
    market.session(2, {"NEWCO": (100, 100), **quiet})
    market.session(3, {"NEWCO": (50, 50), **quiet})
    assert market.acted() == [(3, "NEWCO", "ok", F(1, 2))]


def test_a_record_dated_before_its_companys_first_session_changes_nothing_and_is_noted():
    """VASWANI's bonus of 1:4 was dated 2011-09-29, and the share first traded on 2011-10-24."""
    quiet = {"INFY": (1500, 1500)}
    market = Market()
    market.session(0, quiet, ("VASWANI", 1, "BONUS: 1:4"))
    market.session(1, quiet)
    market.session(2, {"VASWANI": (33.7, 34), **quiet})
    market.session(3, {"VASWANI": (27, 27), **quiet})
    assert market.actions.actions == [] and market.waiting() == []
    assert market.noted() == [(2, "first_session", "VASWANI", "BONUS: 1:4", "")]


def test_a_record_follows_its_company_to_the_symbol_it_trades_under_on_the_ex_date():
    market = Market([change("OLD", "NEW", 1)])
    market.session(0, {"OLD": (100, 100)}, ("OLD", 2, "BONUS 1:1"))
    market.session(1, {"NEW": (100, 104)})
    market.session(2, {"NEW": (52, 52)})
    (action,) = market.actions.actions
    assert (action.company, action.symbol, action.status, action.last_close) == (1, "NEW", "ok", 104)
    assert action.records[0].symbol == "OLD"


def test_a_record_is_its_symbols_company_on_the_ex_date_and_not_on_the_day_it_was_published():
    """A symbol in another issuer's hands by the ex-date: the record is the new company's, whoever had it before."""
    quiet = {"INFY": (1500, 1500)}
    market = Market()
    market.session(0, {"S": (10, 10), **quiet}, isins={"S": ACME})
    for n in (1, 2, 3):
        market.session(n, quiet)
    market.session(4, quiet, ("S", 6, "BONUS 1:1"))
    market.session(5, {"S": (100, 100), **quiet}, isins={"S": OTHER})
    market.session(6, {"S": (50, 50), **quiet}, isins={"S": OTHER})
    (action,) = market.actions.actions
    assert (action.company, action.status, action.last_close) == (3, "ok", 100)


def test_two_companies_made_one_share_the_last_close_an_action_is_tested_on():
    market = Market([change("OLD", "NEW", 3)])
    market.session(0, {"OLD": (400, 400)})
    market.session(1, {"NEW": (100, 100)})  # the list has not said so yet: a company of its own
    market.session(2, {"NEW": (100, 100)}, ("NEW", 3, "BONUS 1:1"))
    market.session(3, {"NEW": (50, 50)})  # the list's date: one company from today, under the first one's id
    (action,) = market.actions.actions
    assert market.identity.links[0].absorbed == 2
    assert (action.company, action.status, action.last_close, action.last_session) == (1, "ok", 100, D(2))


def test_a_record_given_a_new_date_before_its_session_withdraws_the_one_it_replaces():
    market = Market()
    market.session(0, {"ACME": (100, 100)}, ("ACME", 2, "BONUS 1:1"))
    market.session(1, {"ACME": (100, 100)}, ("ACME", 4, "BONUS 1 : 1"))  # the same thing, for another date
    for n in (2, 3):
        market.session(n, {"ACME": (100, 100)})
    market.session(4, {"ACME": (50, 50)})
    assert market.acted() == [(4, "ACME", "ok", F(1, 2))]
    assert market.noted() == [(1, "withdrawn", "ACME", "BONUS 1:1", str(D(4)))]


def test_a_new_date_may_be_the_earlier_one():
    market = Market()
    market.session(0, {"ACME": (100, 100)}, ("ACME", 4, "BONUS 1:1"))
    market.session(1, {"ACME": (100, 100)}, ("ACME", 2, "BONUS 1:1"))
    market.session(2, {"ACME": (50, 50)})
    for n in (3, 4):
        market.session(n, {"ACME": (50, 50)})
    assert market.acted() == [(2, "ACME", "ok", F(1, 2))] and market.waiting() == []


def test_the_same_record_published_again_after_it_took_effect_is_a_repeat():
    """JHS, 2023: a demerger took effect on 2023-09-07, and a later bundle carried one for the 11th."""
    market = Market()
    market.session(0, {"JHS": (100, 100)}, ("JHS", 1, "DEMERGER"))
    market.session(1, {"JHS": (60, 60)})
    market.session(2, {"JHS": (60, 60)}, ("JHS", 4, "SCHEME OF ARRANGEMENT"))  # for a scheme the kind alone is compared
    for n in (3, 4, 5):
        market.session(n, {"JHS": (60, 60)})
    assert market.acted() == [(1, "JHS", "ok", None)] and market.waiting() == []
    assert market.noted() == [(2, "repeat", "JHS", "SCHEME OF ARRANGEMENT", str(D(1)))]


@pytest.mark.parametrize(("apart", "twin"), [(60, True), (61, False)])
def test_two_records_are_one_given_a_new_date_only_within_sixty_days_of_each_other(apart, twin):
    market = Market()
    market.session(0, {"ACME": (100, 100)}, ("ACME", 1, "DEMERGER"))
    market.session(1, {"ACME": (60, 60)})
    market.session(2, {"ACME": (60, 60)}, ("ACME", 1 + apart, "DEMERGER"))
    assert [note[1] for note in market.noted()] == (["repeat"] if twin else [])
    assert market.waiting() == ([] if twin else [("ACME", "DEMERGER")])


def test_a_record_of_another_ratio_or_another_kind_is_another_record():
    market = Market()
    market.session(0, {"ACME": (100, 100)}, ("ACME", 2, "BONUS 1:1"))
    market.session(1, {"ACME": (100, 100)}, ("ACME", 4, "BONUS 1:2"), ("ACME", 5, "FV SPLIT RS.10 TO RS.5"))
    assert len(market.waiting()) == 3 and market.noted() == []


def test_another_companys_record_is_never_the_same_one_given_a_new_date():
    market = Market()
    market.session(0, {"ACME": (100, 100), "OTHER": (100, 100)}, ("ACME", 2, "BONUS 1:1"))
    market.session(1, {"ACME": (100, 100), "OTHER": (100, 100)}, ("OTHER", 4, "BONUS 1:1"))
    assert len(market.waiting()) == 2 and market.noted() == []


def test_a_new_date_under_the_companys_new_symbol_withdraws_the_record_under_the_old_one():
    market = Market([change("OLD", "NEW", 1)])
    market.session(0, {"OLD": (100, 100)}, ("OLD", 2, "BONUS 1:1"))
    market.session(1, {"NEW": (100, 100)}, ("NEW", 3, "BONUS 1:1"))
    market.session(2, {"NEW": (100, 100)})
    market.session(3, {"NEW": (50, 50)})
    assert market.acted() == [(3, "NEW", "ok", F(1, 2))]
    assert market.noted() == [(1, "withdrawn", "OLD", "BONUS 1:1", str(D(3)))]


def test_the_same_record_under_the_companys_new_symbol_is_one_record_and_withdraws_nothing():
    market = Market([change("OLD", "NEW", 1)])
    market.session(0, {"OLD": (100, 100)}, ("OLD", 2, "BONUS 1:1"))
    market.session(1, {"NEW": (100, 100)}, ("NEW", 2, "BONUS 1:1"))
    market.session(2, {"NEW": (50, 50)})
    assert market.acted() == [(2, "NEW", "ok", F(1, 2))] and market.noted() == []


def test_a_new_date_published_after_the_first_failed_its_test_stands_and_is_tested_itself():
    market = Market()
    market.session(0, {"ACME": (100, 100)}, ("ACME", 1, "BONUS 1:1"))
    market.session(1, {"ACME": (100, 100)})  # no bonus in this open: nothing of the record was applied
    market.session(2, {"ACME": (100, 100)}, ("ACME", 3, "BONUS 1:1"))
    market.session(3, {"ACME": (50, 50)})
    assert market.acted() == [(1, "ACME", "count_test", F(1, 2)), (3, "ACME", "ok", F(1, 2))]
    assert market.noted() == []


def test_two_dates_first_published_on_one_day_both_stand():
    market = Market()
    market.session(0, {"ACME": (100, 100)}, ("ACME", 2, "BONUS 1:1"), ("ACME", 4, "BONUS 1:1"))
    assert len(market.waiting()) == 2 and market.noted() == []


def test_a_new_date_that_comes_too_late_still_withdraws_the_old_one_and_neither_is_applied():
    """SYMPHONY's split was recorded for 2012-02-16; the bundle of the 15th moved it to the 15th."""
    split = "FV SPLIT RS.10 TO RS.2"
    market = Market()
    market.session(0, {"SYMPHONY": (1500, 1500)}, ("SYMPHONY", 2, split))
    market.session(1, {"SYMPHONY": (300, 300)}, ("SYMPHONY", 1, split))
    market.session(2, {"SYMPHONY": (300, 300)})
    assert market.actions.actions == [] and market.waiting() == []
    assert market.noted() == [(1, "withdrawn", "SYMPHONY", split, str(D(1))), (1, "late", "SYMPHONY", split, "")]


def test_a_record_seen_again_under_another_wording_after_it_took_effect_is_not_a_late_one():
    market = Market()
    market.session(0, {"ACME": (100, 100)}, ("ACME", 1, "BONUS 1:1"))
    market.session(1, {"ACME": (50, 50)}, ("ACME", 1, "BON 1:1"), ("ACME", 1, "BONUS 1:1"))
    assert len(market.actions.actions) == 1 and market.noted() == []


def test_what_has_no_ex_date_or_does_not_read_is_noted_once_and_makes_no_action():
    records = [
        ("ACME", None, "CAPITAL REDUCTION"),
        ("ACME", 1, "FV SPLT FRM RS 126.18 TO"),
        ("ACME", 1, "BONUS NCRPS1:10"),
    ]
    market = Market()
    market.session(0, {"ACME": (100, 100)}, *records)
    market.session(1, {"ACME": (50, 50)}, *records)
    market.session(2, {"ACME": (50, 50)}, empty=True)  # NSE's file of 2022-01-10
    assert market.actions.actions == [] and market.waiting() == []
    assert market.noted() == [
        (0, "no_ex_date", "ACME", "CAPITAL REDUCTION", ""),
        (0, "unread", "ACME", "FV SPLT FRM RS 126.18 TO", "split"),
        (0, "unread", "ACME", "BONUS NCRPS1:10", "bonus"),
        (2, "no_records", "", "", ""),
    ]


def undated(symbol: str, recorded: int, wording: str, *, closure: bool = False):
    """A record NSE gave no ex-date: its record date, or the first day of a book closure in its place."""
    return (symbol, None, wording, D(recorded), None if closure else D(recorded))


TENFOLD = "CONSOLIDATION RE1 TO RS10"


def test_a_consolidation_with_a_record_date_and_no_ex_date_takes_effect_at_the_first_session_from_that_date():
    """KAUSHALYA, 2024: suspended before its record date, it traded again 25 days later at a hundred times the price."""
    market = Market()
    market.session(0, {"ACME": (10, 10), "INFY": (5, 5)}, undated("ACME", 2, TENFOLD))
    market.session(1, {"ACME": (10, 9.85), "INFY": (5, 5)})
    for n in (2, 3, 4):  # the record date, and two sessions more: the company does not trade
        market.session(n, {"INFY": (5, 5)})
        assert market.actions.actions == [] and market.waiting() == [("ACME", TENFOLD)]
    market.session(5, {"ACME": (96.5, 98), "INFY": (5, 5)})

    (action,) = market.actions.actions
    assert (action.session, action.ex, action.status, action.count) == (D(5), D(2), "ok", F(10))
    assert (action.open, action.last_close, action.last_session) == (96.5, 9.85, D(1))
    (record,) = action.records
    assert (record.published, record.ex, record.by_record_date, record.owner) == (D(0), D(2), True, False)
    assert market.noted() == [] and market.waiting() == []  # it made its action: it is no note


@pytest.mark.parametrize(
    ("wording", "open_", "count"),
    [
        ("BONUS 1:1", 50, F(1, 2)),
        ("FV SPLIT RS.10 TO RS.2", 21, F(1, 5)),
        ("CNSLDATNRS10 TO RS1000", 9802, F(100)),
        ("BON 1:2/SPLIT RS.10TORS.5", 33, F(1, 3)),
    ],
)
def test_a_split_a_consolidation_and_a_bonus_are_dated_by_their_record_date_alike(wording, open_, count):
    market = Market()
    market.session(0, {"ACME": (100, 100)}, undated("ACME", 1, wording))
    market.session(1, {"ACME": (open_, open_)})
    assert market.acted() == [(1, "ACME", "ok", count)] and market.noted() == []


def test_a_record_with_no_ex_date_under_two_wordings_is_one_record_and_leaves_no_note():
    market = Market()
    market.session(0, {"ACME": (100, 100)}, undated("ACME", 2, "BONUS 1:1"), undated("ACME", 2, "BON 1:1"))
    market.session(1, {"ACME": (100, 100)}, undated("ACME", 2, "BONUS 1 : 1"))
    assert market.noted() == [] and market.waiting() == [("ACME", "BONUS 1:1")]
    market.session(2, {"ACME": (50, 50)})
    assert market.acted() == [(2, "ACME", "ok", F(1, 2))] and market.noted() == []
    assert [r.purpose for r in market.actions.actions[0].records] == ["BONUS 1:1"]


@pytest.mark.parametrize("open_", [100, 140, 790, 1210, 5000])
def test_a_record_dated_by_its_record_date_whose_open_does_not_show_the_factor_stays_unresolved(open_):
    market = Market()
    market.session(0, {"ACME": (100, 100)}, undated("ACME", 1, TENFOLD))
    market.session(1, {"ACME": (open_, open_)})
    market.session(2, {"ACME": (1000, 1000)})  # and it is not tried again on a later session
    assert market.acted() == [(1, "ACME", "count_test", F(10))] and market.waiting() == [] and market.noted() == []


@pytest.mark.parametrize(
    "wording",
    [
        "RIGHTS 1:5 @ PREM RS 40",  # nothing at the open tests a rights issue
        "DEMERGER",
        "CAPITAL REDUCTION",
        "CAPTL REDN/SPLT RS4TORS2",  # WINDSOR, 2011: a split beside a scheme
        "BONUS 1:1/RIGHTS 1:5",
        "BONUS 1:1/FV SPLT RS10 TO",  # read in part
        "CONSOLIDATION",
        "BONUS NCRPS1:10",
    ],
)
def test_a_rights_issue_a_scheme_and_a_wording_read_in_part_are_never_dated_by_a_record_date(wording):
    market = Market()
    market.session(0, {"ACME": (100, 100)}, undated("ACME", 1, wording))
    market.session(1, {"ACME": (50, 50)})
    market.session(2, {"ACME": (50, 50)})
    assert market.actions.actions == [] and market.waiting() == []
    assert market.noted() == [(0, "no_ex_date", "ACME", wording, str(D(1)))]


def test_the_first_day_of_a_book_closure_is_not_a_record_date():
    market = Market()
    market.session(0, {"ACME": (100, 100)}, undated("ACME", 1, "BONUS 1:1", closure=True))
    market.session(1, {"ACME": (50, 50)})
    assert market.actions.actions == [] and market.noted() == [(0, "no_ex_date", "ACME", "BONUS 1:1", str(D(1)))]


def test_nses_record_under_an_ex_date_stands_and_the_same_with_no_ex_date_is_noted_as_it_always_was():
    """SEINVEST, 2011: an ex-date of the 4th, a record date of the 5th, then the record again with no ex-date."""
    market = Market()
    market.session(0, {"ACME": (10, 10)}, ("ACME", 2, TENFOLD))
    market.session(1, {"ACME": (10, 10)}, undated("ACME", 3, TENFOLD))
    assert market.noted() == [(1, "no_ex_date", "ACME", TENFOLD, str(D(3)))]
    assert [n.ex for n in market.actions.notes] == [None] and market.waiting() == [("ACME", TENFOLD)]
    market.session(2, {"ACME": (101, 100)})
    market.session(3, {"ACME": (100, 100)})
    assert market.acted() == [(2, "ACME", "ok", F(10))] and market.waiting() == []
    assert [r.by_record_date for r in market.actions.actions[0].records] == [False]


def test_a_record_with_an_ex_date_that_comes_later_takes_the_place_of_one_dated_by_its_record_date():
    market = Market()
    market.session(0, {"ACME": (10, 10)}, undated("ACME", 3, TENFOLD))
    assert market.noted() == [] and market.waiting() == [("ACME", TENFOLD)]
    market.session(1, {"ACME": (10, 10)}, ("ACME", 2, TENFOLD))
    assert market.noted() == [(1, "no_ex_date", "ACME", TENFOLD, str(D(3)))]
    assert [n.ex for n in market.actions.notes] == [None] and market.waiting() == [("ACME", TENFOLD)]
    market.session(2, {"ACME": (101, 100)})
    market.session(3, {"ACME": (100, 100)})
    assert market.acted() == [(2, "ACME", "ok", F(10))]
    assert [r.by_record_date for r in market.actions.actions[0].records] == [False]


@pytest.mark.parametrize("first", ["dated", "undated"])
def test_in_one_bundle_the_record_with_an_ex_date_stands_whichever_comes_first_in_the_file(first):
    both = [("ACME", 2, TENFOLD), undated("ACME", 3, TENFOLD)]
    market = Market()
    market.session(0, {"ACME": (10, 10)}, *(both if first == "dated" else both[::-1]))
    assert market.noted() == [(0, "no_ex_date", "ACME", TENFOLD, str(D(3)))]
    market.session(1, {"ACME": (10, 10)})
    market.session(2, {"ACME": (101, 100)})
    market.session(3, {"ACME": (100, 100)})
    assert market.acted() == [(2, "ACME", "ok", F(10))] and len(market.actions.notes) == 1
    assert [r.by_record_date for r in market.actions.actions[0].records] == [False]


@pytest.mark.parametrize("first", ["dated", "undated"])
def test_a_record_date_that_is_also_the_ex_date_of_the_same_record_is_one_record_and_nse_dated_it(first):
    """SHEKHAWATI, 2024: the ex-date and the record date are one day, and the record came with and without the first."""
    both = [("ACME", 2, TENFOLD), undated("ACME", 2, "CNSLDATN RE 1 TO RS 10")]
    market = Market()
    market.session(0, {"ACME": (10, 10)}, both[0] if first == "dated" else both[1])
    market.session(1, {"ACME": (10, 10)}, both[1] if first == "dated" else both[0])
    assert market.noted() == [(1, "no_ex_date", "ACME", "CNSLDATN RE 1 TO RS 10", str(D(2)))]
    market.session(2, {"ACME": (101, 100)})
    (action,) = market.actions.actions
    assert (action.status, action.count, len(market.actions.notes)) == ("ok", F(10), 1)
    (record,) = action.records
    assert (record.by_record_date, record.purpose) == (False, TENFOLD)
    assert record.published == D(0 if first == "dated" else 1)


@pytest.mark.parametrize("first", ["dated", "undated"])
def test_in_one_bundle_a_record_and_the_same_with_no_ex_date_are_told_once_that_they_came_late(first):
    both = [("ACME", 1, TENFOLD), undated("ACME", 1, TENFOLD)]
    market = Market()
    market.session(0, {"ACME": (10, 10)})
    market.session(1, {"ACME": (101, 100)}, *(both if first == "dated" else both[::-1]))
    late = (1, "late", "ACME", TENFOLD, "")
    assert market.noted() == ([late, (1, "no_ex_date", "ACME", TENFOLD, str(D(1)))] if first == "dated" else [late])
    market.session(2, {"ACME": (100, 100)}, ("ACME", 1, "CONSOLIDATION-RE1 TO RS10"))  # and again, a day later
    assert market.actions.actions == [] and len(market.actions.notes) == (2 if first == "dated" else 1)


def test_a_bonus_nse_dates_again_first_with_no_ex_date_and_then_with_one_takes_effect_on_the_new_date():
    """POWERMECH, 2024: ex 27 September; then a record date of 8 October alone; then 8 October as the ex-date."""
    market = Market()
    market.session(0, {"ACME": (100, 100)}, ("ACME", 3, "BONUS 1:1"))
    market.session(1, {"ACME": (100, 100)}, undated("ACME", 5, "BONUS 1:1"))
    assert market.noted() == [(1, "no_ex_date", "ACME", "BONUS 1:1", str(D(5)))]
    market.session(2, {"ACME": (100, 100)}, ("ACME", 5, "BONUS 1:1"))
    assert market.noted()[1:] == [(2, "withdrawn", "ACME", "BONUS 1:1", str(D(5)))]
    assert market.actions.notes[1].ex == D(3) and market.waiting() == [("ACME", "BONUS 1:1")]
    market.session(3, {"ACME": (100, 100)})  # the first ex-date: nothing happens, and nothing is tested
    market.session(5, {"ACME": (50, 51)})
    (action,) = market.actions.actions
    assert (action.session, action.status, action.count) == (D(5), "ok", F(1, 2))
    assert [(r.published, r.by_record_date) for r in action.records] == [(D(2), False)]
    assert len(market.actions.notes) == 2


def test_a_new_record_date_alone_does_not_move_the_ex_date_nse_gave():
    """What the rule does not mend: NSE's record waits, so it stands, and it fails where nothing happened."""
    market = Market()
    market.session(0, {"ACME": (100, 100)}, ("ACME", 3, "BONUS 1:1"))
    market.session(1, {"ACME": (100, 100)}, undated("ACME", 5, "BONUS 1:1"))
    market.session(3, {"ACME": (100, 100)})
    market.session(5, {"ACME": (50, 51)})
    assert market.acted() == [(3, "ACME", "count_test", F(1, 2))]
    assert market.noted() == [(1, "no_ex_date", "ACME", "BONUS 1:1", str(D(5)))]


@pytest.mark.parametrize(("open_", "status"), [(101, "ok"), (10, "count_test")])
def test_a_record_dated_by_its_record_date_that_has_made_its_action_keeps_it_when_nse_gives_the_ex_date(open_, status):
    market = Market()
    market.session(0, {"ACME": (10, 10)}, undated("ACME", 1, TENFOLD))
    market.session(1, {"ACME": (open_, open_)}, ("ACME", 1, TENFOLD))
    market.session(2, {"ACME": (open_, open_)}, ("ACME", 1, "CONSOLIDATION-RE1 TO RS10"))
    assert market.acted() == [(1, "ACME", status, F(10))] and market.noted() == []
    assert [r.by_record_date for r in market.actions.actions[0].records] == [True]


def test_an_ex_date_nse_gives_after_the_record_date_moved_on_stands_as_the_record_published_last():
    market = Market()
    market.session(0, {"ACME": (10, 10)}, undated("ACME", 3, TENFOLD))
    market.session(1, {"ACME": (10, 10)}, undated("ACME", 5, TENFOLD))
    assert market.noted() == [(1, "withdrawn", "ACME", TENFOLD, str(D(5)))]
    market.session(2, {"ACME": (10, 10)}, ("ACME", 3, TENFOLD))
    assert market.noted()[1:] == [(2, "no_ex_date", "ACME", TENFOLD, str(D(5)))]
    market.session(3, {"ACME": (101, 100)})
    market.session(5, {"ACME": (100, 100)})
    assert market.acted() == [(3, "ACME", "ok", F(10))] and market.waiting() == []
    assert [r.by_record_date for r in market.actions.actions[0].records] == [False]


def test_a_record_dated_by_its_record_date_after_the_same_took_effect_is_a_repeat():
    market = Market()
    market.session(0, {"ACME": (10, 10)}, ("ACME", 1, TENFOLD))
    market.session(1, {"ACME": (101, 100)}, undated("ACME", 3, TENFOLD))
    market.session(2, {"ACME": (100, 100)})
    market.session(3, {"ACME": (100, 100)})
    assert market.acted() == [(1, "ACME", "ok", F(10))]
    assert market.noted() == [(1, "repeat", "ACME", TENFOLD, str(D(1)))]


def test_a_record_with_an_ex_date_after_the_one_dated_by_its_record_date_took_effect_is_a_repeat():
    market = Market()
    market.session(0, {"ACME": (10, 10)}, undated("ACME", 1, TENFOLD))
    market.session(1, {"ACME": (101, 100)}, ("ACME", 3, TENFOLD))
    market.session(3, {"ACME": (100, 100)})
    assert market.acted() == [(1, "ACME", "ok", F(10))]
    assert market.noted() == [(1, "repeat", "ACME", TENFOLD, str(D(1)))]


def test_where_nses_ex_date_has_failed_the_test_the_record_date_of_a_later_record_is_tried():
    market = Market()
    market.session(0, {"ACME": (10, 10)}, ("ACME", 1, TENFOLD))
    market.session(1, {"ACME": (10, 10)}, undated("ACME", 3, TENFOLD))  # the open of the ex-date showed nothing
    market.session(2, {"ACME": (10, 10)})
    market.session(3, {"ACME": (101, 100)})
    assert market.acted() == [(1, "ACME", "count_test", F(10)), (3, "ACME", "ok", F(10))] and market.noted() == []


def test_a_record_date_given_a_new_date_is_withdrawn_for_the_later_one_as_an_ex_date_is():
    market = Market()
    market.session(0, {"ACME": (10, 10)}, undated("ACME", 2, TENFOLD))
    market.session(1, {"ACME": (10, 10)}, undated("ACME", 4, TENFOLD))
    assert market.noted() == [(1, "withdrawn", "ACME", TENFOLD, str(D(4)))]
    market.session(2, {"ACME": (10, 10)})
    market.session(4, {"ACME": (101, 100)})
    assert market.acted() == [(4, "ACME", "ok", F(10))]


def test_two_records_dated_more_than_sixty_days_apart_are_two_records_whatever_dates_them():
    market = Market()
    market.session(
        0,
        {"ACME": (10, 10), "INFY": (10, 10)},
        ("ACME", 10, TENFOLD),
        ("INFY", 10, TENFOLD),
        undated("ACME", 71, TENFOLD),
        undated("INFY", 70, TENFOLD),
    )
    assert market.noted() == [(0, "no_ex_date", "INFY", TENFOLD, str(D(70)))]
    assert market.waiting() == [("ACME", TENFOLD), ("INFY", TENFOLD), ("ACME", TENFOLD)]
    assert [r.by_record_date for r in market.actions.waiting()] == [False, False, True]


def test_a_scheme_beside_a_record_dated_by_its_record_date_excuses_no_part_of_the_test():
    """With an ex-date, an open below the count factor passes beside a scheme: the scheme took the rest."""
    for dated, status in ((True, "ok"), (False, "count_test")):
        market = Market()
        bonus = ("ACME", 1, "BONUS 1:1") if dated else undated("ACME", 1, "BONUS 1:1")
        market.session(0, {"ACME": (100, 100)}, bonus, ("ACME", 1, "DEMERGER"))
        market.session(1, {"ACME": (30, 30)})
        assert market.acted() == [(1, "ACME", status, F(1, 2))]


def test_the_owners_record_stands_over_one_dated_by_its_record_date():
    market = Market(owned=[owned("ACME", 2, TENFOLD)])
    market.session(0, {"ACME": (10, 10)}, undated("ACME", 4, TENFOLD))
    assert market.noted() == [(0, "overridden", "ACME", TENFOLD, str(D(2)))]
    market.session(2, {"ACME": (101, 100)})
    market.session(4, {"ACME": (100, 100)})
    assert market.acted() == [(2, "ACME", "ok", F(10))]


def test_a_record_date_that_its_company_has_traded_past_is_late_and_one_on_its_first_session_changes_nothing():
    market = Market()
    market.session(0, {"ACME": (10, 10)})
    market.session(1, {"ACME": (101, 100)}, undated("ACME", 1, TENFOLD), undated("NEW", 2, "BONUS 1:1"))
    market.session(2, {"ACME": (100, 100), "NEW": (50, 50)})
    assert market.actions.actions == []
    assert market.noted() == [(1, "late", "ACME", TENFOLD, ""), (2, "first_session", "NEW", "BONUS 1:1", "")]


def test_a_record_dated_by_its_record_date_follows_its_company_through_a_rename():
    """LGBROS, 2010: after its consolidation the share was listed again under another symbol."""
    market = Market([nh.SymbolChange("OLD", "NEW", D(3))])
    market.session(0, {"OLD": (10, 10)}, undated("OLD", 2, TENFOLD))
    market.session(1, {"OLD": (10, 10)})
    market.session(3, {"NEW": (104, 105)})
    (action,) = market.actions.actions
    assert (action.session, action.symbol, action.status, action.count) == (D(3), "NEW", "ok", F(10))
    assert [(r.symbol, r.ex) for r in action.records] == [("OLD", D(2))]


def test_a_record_whose_company_never_trades_again_waits_and_says_what_dates_it(tmp_path, archive, sleeps):
    start = date(2022, 3, 1)
    acme, infy, gone = share("ACME", ACME), share("INFY", "INE009A01021"), share("GONE", THIRD)
    tenfold = priced("ACME", 985, 990, ACME)
    records = record_file(
        ("ACME", None, "CNSLDATN RE 1 TO RS 10", "EQ", start + timedelta(days=2)),
        ("GONE", None, TENFOLD, "EQ", start + timedelta(days=3)),
    )
    # ASHCO, 2010, and NIVINFRA, 2014: a book closure and no record date. It is noted, and dates nothing.
    records += "EQ,INFY,A NAME,,03/03/2022,09/03/2022,,,,CONSOLIDATION RE1 TO RS10\n"
    days = serve_market(
        archive,
        tmp_path,
        start,
        ([acme, infy, gone], records, None),
        ([acme, infy, gone], record_file(), None),
        ([infy], record_file(), None),  # the record dates: neither company trades
        ([infy], record_file(), None),
        ([tenfold, infy], record_file(), None),
        ([tenfold, infy], record_file(), None),
    )
    run(tmp_path, archive, sleeps, days[0], days[-1])
    built = nh.build(tmp_path, days[0], days[-1], funds_before_isin=FUNDS)

    assert built.written and store_rows(tmp_path, "factors.csv")[1:] == [
        "2022-03-05,2022-03-03,1,ACME,ok,10/1,,,985,101,2022-03-02,,"
        "2022-03-03 CNSLDATN RE 1 TO RS 10 (2022-03-01 record date)"
    ]
    assert store_rows(tmp_path, "records-waiting.csv")[1:] == [
        "2022-03-04,GONE,CONSOLIDATION RE1 TO RS10,2022-03-01 record date"
    ]
    assert store_rows(tmp_path, "record-notes.csv")[1:] == [
        "2022-03-01,no_ex_date,INFY,,CONSOLIDATION RE1 TO RS10,2022-03-03"
    ]
    whole = {name: store_rows(tmp_path, name) for name in ("factors.csv", "records-waiting.csv", "record-notes.csv")}
    assert nh.Store(tmp_path / "store").candles(1, days[-1])[0].close == 1010.0  # 101, on the basis of the last day

    # a store cut before the company trades again knows the record, and makes nothing of it yet
    for cut in days[:4]:
        assert nh.build(tmp_path, days[0], cut, funds_before_isin=FUNDS).written
        assert store_rows(tmp_path, "factors.csv")[1:] == []
        assert [row.split(",")[1] for row in store_rows(tmp_path, "records-waiting.csv")[1:]] == ["ACME", "GONE"]
    assert nh.build(tmp_path, days[0], days[4], funds_before_isin=FUNDS).written
    assert {name: store_rows(tmp_path, name) for name in whole} == whole


def test_a_record_read_in_part_makes_its_action_unresolved():
    market = Market()
    market.session(0, {"ACME": (100, 100)}, ("ACME", 1, "DEMERGER/FV SPL/CAP REDTN"))
    market.session(1, {"ACME": (10, 10)})
    (action,) = market.actions.actions
    assert (action.status, action.count, action.scheme) == ("wording", None, pytest.approx(0.1))


def test_no_factor_is_read_from_the_sessions_close_or_from_a_later_session():
    def established(close: float, later: float) -> list[nh.Action]:
        market = Market()
        records = [("ACME", 1, "BONUS 1:1"), ("ACME", 1, "RIGHTS 1:1 @ PREM RS 5"), ("ACME", 1, "DEMERGER")]
        market.session(0, {"ACME": (100, 100)}, *records, faces={"ACME": F(10)})
        market.session(1, {"ACME": (30, close)})
        market.session(2, {"ACME": (later, later)})
        return market.actions.actions

    assert established(31, 31) == established(5, 900) and established(31, 31)[0].status == "ok"


def test_a_row_with_no_open_establishes_nothing():
    def row(open_: float, close: float) -> dict[int, nh.PriceRow]:
        return {1: nh.PriceRow("ACME", "EQ", "", open_, close, close, close, close, 1, 1.0)}

    actions = nh.Actions()
    actions.session(D(0), row(100, 100), {"ACME": 1}.get)
    records = [nh.RecordRow("ACME", D(1), wording, nh.parse_purpose(wording)) for wording in ("DEMERGER", "BONUS 1:1")]
    actions.publish(D(0), records, {"ACME": 1}.get)
    actions.session(D(1), row(0, 60), {"ACME": 1}.get)
    (action,) = actions.actions
    assert (action.status, action.scheme, action.count) == ("no_open", None, F(1, 2))


# ── the actions in the store ─────────────────────────────────────────────────


def priced(symbol: str, open_: float, close: float, isin: str) -> tuple[str, ...]:
    high, low = max(open_, close), min(open_, close)
    return (symbol, "EQ", str(open_), str(high), str(low), str(close), str(close), "5000", "505000", isin)


def serve_market(archive: FakeArchive, files_dir: Path, start: date, *sessions) -> list[date]:
    """A day of files for each entry from ``start``: ``None`` for a holiday, else (shares, records, face values)."""
    days = [start + timedelta(days=n) for n in range(len(sessions))]
    for day, session in zip(days, sessions, strict=True):
        if session is not None:
            shares, records, faces = session
            mcap = None if faces is None else mcap_file(faces)
            serve_day(archive, files_dir, day, old_price_file(*shares), bundle(NIFTY_2010, bc=records, mcap=mcap))
    return days


@pytest.fixture
def capital(tmp_path, archive, sleeps):
    """Nine days of March 2022: a split, a bonus given a new date whose company then misses a day, a rights
    issue with its price, a demerger, a record that came on its ex-date, and one whose date the files do not reach."""
    d = [date(2022, 3, 1) + timedelta(days=n) for n in range(9)]
    infy = priced("INFY", 1500, 1500, "INE009A01021")

    def acme(open_: float, close: float) -> tuple[str, ...]:
        return priced("ACME", open_, close, ACME)

    beta, gamma, ugro = (
        priced("BETA", 200, 200, OTHER),
        priced("GAMMA", 50, 50, THIRD),
        priced("UGROCAP", 200, 200, "INE583D01011"),
    )
    split = ("ACME", d[2], "FV SPLT FRM RS 10 TO RS 2")
    sessions = [
        (
            [infy, acme(100, 100), beta, gamma, ugro],
            record_file(split, ("BETA", d[3], "BONUS 1:1"), ("BETA", d[3], "BONUS 1:1", "BE")),
            {"UGROCAP": "10.00", "ACME": "10.00"},
        ),
        (
            [infy, acme(100, 100), beta, gamma, ugro],
            record_file(
                split, ("BETA", d[5], "BONUS 1 : 1"), ("UGROCAP", d[4], UGRO), ("GAMMA", "2022-03-07", "DEMERGER")
            ),
            None,
        ),
        ([infy, acme(20, 21), beta, gamma, ugro], record_file(), None),  # the split
        None,
        ([infy, acme(21, 21), beta, gamma, priced("UGROCAP", 190, 192, "INE583D01011")], record_file(), None),
        ([infy, acme(21, 21), gamma], "", None),  # BETA's new date: it does not trade, and NSE's file is empty
        (
            [infy, acme(21, 21), priced("BETA", 101, 102, OTHER), priced("GAMMA", 40, 41, THIRD)],
            record_file(),
            None,
        ),
        (
            [infy, acme(21, 21), priced("BETA", 102, 102, OTHER), priced("GAMMA", 41, 41, THIRD)],
            record_file(
                ("INFY", d[7], "BONUS 1:1"),
                ("ACME", date(2022, 4, 8), "BONUS 1:1"),
                ("ACME", None, "DEMERGER", "EQ", date(2022, 3, 20)),
            ),
            None,
        ),
        ([infy, acme(21, 21)], record_file(), None),
    ]
    days = serve_market(archive, tmp_path, d[0], *sessions)
    run(tmp_path, archive, sleeps, days[0], days[-1])
    return tmp_path, days


def test_the_store_lists_each_action_with_its_factors_and_what_it_was_read_from_and_tested_on(capital, caplog):
    files_dir, days = capital
    with caplog.at_level("WARNING"):
        built = nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS)

    assert built.written and built.sessions == 8
    assert store_rows(files_dir, "factors.csv") == [
        "session,ex_date,company,symbol,status,count,rights,scheme,open,last_close,last_session,paid,records",
        "2022-03-03,2022-03-03,1,ACME,ok,1/5,,,20,100,2022-03-02,,2022-03-03 FV SPLT FRM RS 10 TO RS 2 (2022-03-01)",
        "2022-03-05,2022-03-05,5,UGROCAP,ok,,0.960251046,,190,200,2022-03-03,162,"
        "2022-03-05 RIGHTS 50:189 @PRM RS152 (2022-03-02)",
        "2022-03-07,2022-03-06,2,BETA,ok,1/2,,,101,200,2022-03-05,,2022-03-06 BONUS 1 : 1 (2022-03-02)",
        "2022-03-07,2022-03-07,3,GAMMA,ok,,,0.8,40,50,2022-03-06,,2022-03-07 DEMERGER (2022-03-02)",
    ]
    assert store_rows(files_dir, "record-notes.csv") == [
        "date,what,symbol,ex_date,purpose,other",
        "2022-03-02,withdrawn,BETA,2022-03-04,BONUS 1:1,2022-03-06",
        "2022-03-06,no_records,,,,",
        "2022-03-08,no_ex_date,ACME,,DEMERGER,2022-03-20",
        "2022-03-08,late,INFY,2022-03-08,BONUS 1:1,",
    ]
    assert store_rows(files_dir, "records-waiting.csv") == [
        "ex_date,symbol,purpose,published",
        "2022-04-08,ACME,BONUS 1:1,2022-03-08",
    ]
    assert [action.status for action in built.actions] == ["ok"] * 4
    assert len(built.record_notes) == 4 and [record.symbol for record in built.waiting] == ["ACME"]
    assert "20220306.zip: its corporate-action file is empty; no record is read from it" in caplog.text


def test_no_candle_is_adjusted_the_prices_on_both_sides_of_an_action_are_those_the_exchange_printed(capital):
    files_dir, days = capital
    nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS)
    rows_of = candles(files_dir)

    assert rows_of[1] == [  # ACME, split five for one on 2022-03-03
        "2022-03-01,100.00,100.00,100.00,100.00,5000,ACME,EQ",
        "2022-03-02,100.00,100.00,100.00,100.00,5000,ACME,EQ",
        "2022-03-03,20.00,21.00,20.00,21.00,5000,ACME,EQ",
        *(f"2022-03-0{day},21.00,21.00,21.00,21.00,5000,ACME,EQ" for day in (5, 6, 7, 8, 9)),
    ]
    assert rows_of[2] == [  # BETA, a bonus of one for one: it misses its date and trades the day after
        *(f"2022-03-0{day},200.00,200.00,200.00,200.00,5000,BETA,EQ" for day in (1, 2, 3, 5)),
        "2022-03-07,101.00,102.00,101.00,102.00,5000,BETA,EQ",
        "2022-03-08,102.00,102.00,102.00,102.00,5000,BETA,EQ",
    ]
    # a rights issue and a demerger: the fall is in the candles as it was in the market
    assert rows_of[5][3] == "2022-03-05,190.00,192.00,190.00,192.00,5000,UGROCAP,EQ"
    assert [row.split(",")[4] for row in rows_of[3]] == ["50.00"] * 5 + ["41.00", "41.00"]


def test_a_candle_is_the_files_row_to_the_paisa_in_either_format_and_in_full_where_a_price_has_more(
    tmp_path, archive, sleeps
):
    start = date(2026, 12, 21)
    fine = ("FINE", "EQ", "0.125", "0.13", "0.05", "0.1", "0.1", "12", "1.2", THIRD)
    odd = ('"A,B"', "BZ", "7", "7.5", "7", "7.25", "7", "0", "0", OTHER)  # no symbol holds a comma; were one to
    serve_day(archive, tmp_path, start, old_price_file(INFY, SUZLON, fine, odd), bundle(NIFTY_2026))
    serve_day(archive, tmp_path, start + timedelta(days=1), new_price_file(INFY, SUZLON), bundle(NIFTY_2026))
    run(tmp_path, archive, sleeps, start, start + timedelta(days=1), today=date(2027, 1, 20))

    built = nh.build(tmp_path, start, start + timedelta(days=1), funds_before_isin=FUNDS)

    assert built.written and built.candles == 6
    assert candles(tmp_path) == {
        1: ['2026-12-21,7.00,7.50,7.00,7.25,0,"A,B",BZ'],
        2: ["2026-12-21,0.125,0.13,0.05,0.10,12,FINE,EQ"],
        3: [
            "2026-12-21,2610.00,2648.90,2600.50,2640.15,1123456,INFY,EQ",
            "2026-12-22,2610.00,2648.90,2600.50,2640.15,1123456,INFY,EQ",
        ],
        4: ["2026-12-21,88.50,90.00,88.05,89.60,5567,SUZLON,BE", "2026-12-22,88.50,90.00,88.05,89.60,5567,SUZLON,BE"],
    }
    with (tmp_path / "store" / nh.CANDLES_DIR / "1.csv").open(newline="") as handle:
        assert list(csv.reader(handle))[1][6:] == ["A,B", "BZ"]


def test_two_symbols_of_one_company_on_one_session_stop_the_build_and_leave_the_store_as_it_was(renames, monkeypatch):
    """The links never make it so: a symbol is taken as another's only once that one has stopped."""
    files_dir, days = renames
    nh.build(files_dir, days[0], days[0], funds_before_isin=FUNDS, changes=RENAMES)
    good = store_bytes(files_dir / "store")
    session = nh.Identity.session

    def one_company(self, day, isins):
        found = session(self, day, isins)
        return {**found, "PCBL": found["INFY"]} if "PCBL" in found else found

    monkeypatch.setattr(nh.Identity, "session", one_company)
    with pytest.raises(RuntimeError, match="2022-01-13: INFY, PCBL trade as one company on one session"):
        nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, changes=RENAMES)
    assert store_bytes(files_dir / "store") == good and not (files_dir / nh.BUILDING_DIR).exists()


def test_the_manifest_names_the_builder_the_tables_it_was_given_and_each_file_of_the_store_by_its_digest(renames):
    files_dir, days = renames
    given = nh.MadeFrom(funds_before_isin="f" * 64, symbol_changes="c" * 64)
    built = nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, changes=RENAMES, made_from=given)
    files = store_bytes(files_dir / "store")
    written = files.pop("manifest.json")
    found = manifest(files_dir)

    # the three, and nothing that could differ between two builds of the same files: no time, no path
    assert sorted(found) == ["builder", "files", "tables"] and found["builder"] == nh.BUILDER_VERSION == 3
    # the digests are the caller's, of the tables it read; where it gave none the manifest says none
    assert found["tables"] == {"funds_before_isin": "f" * 64, "overrides": None, "symbol_changes": "c" * 64}
    # every file of the store but the manifest itself, each company's candles among them
    assert found["files"] == {name: sha(body) for name, body in files.items()}
    assert sorted(found["files"]) == sorted(
        [*(f"candles/{company}.csv" for company in range(1, 8)), *(n for n in STORE_FILES if n != "manifest.json")]
    )
    # what names the store is the digest of the manifest's own bytes, and the same manifest is the same bytes
    assert built.manifest == sha(written)
    # it does not list itself: written again over the store as it stands, it is the same manifest
    assert nh.write_manifest(files_dir / "store", given) == built.manifest
    assert (files_dir / "store" / "manifest.json").read_bytes() == written
    assert written == (json.dumps(found, indent=2, sort_keys=True) + "\n").encode()


def test_a_build_given_no_table_digest_says_none_and_does_not_reach_for_the_repositorys_tables(renames):
    files_dir, days = renames
    assert nh.OVERRIDES_TABLE.is_file() and nh.FUNDS_TABLE.is_file()  # they are there to be reached for
    nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, changes=RENAMES)
    assert manifest(files_dir)["tables"] == {"funds_before_isin": None, "overrides": None, "symbol_changes": None}


def test_one_paisa_in_one_candle_changes_the_digest_that_names_the_store_and_that_companys_alone(renames):
    files_dir, days = renames
    first = nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, changes=RENAMES)
    before = manifest(files_dir)

    held = files_dir / "prices" / f"{days[7]:%Y%m%d}_old.zip"  # 2022-01-17, a session in the middle
    dearer = ("INFY", "EQ", "100", "102", "99", "101.01", "100", "5000", "505000", "INE009A01021")
    held.write_bytes(
        old_price_file(
            dearer, share("PCBL", ACME, "BE"), share("ALOKINDS", "INE222B01023"), share("LATENEW", "INE555E01011")
        )
    )
    second = nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, changes=RENAMES)
    after = manifest(files_dir)

    assert second.manifest != first.manifest and len(second.manifest) == 64
    assert before["files"].keys() == after["files"].keys()
    assert {name for name, digest in after["files"].items() if digest != before["files"][name]} == {"candles/3.csv"}
    assert candles(files_dir)[3][5] == "2022-01-17,100.00,102.00,99.00,101.01,5000,INFY,EQ"


def test_the_fixture_stores_are_the_stores_this_builder_version_makes(renames):
    """A change that moves a digest here or below changed a byte of a store built from the same files.

    If the build was meant to change, move ``BUILDER_VERSION`` with it, and then the digest: a result names
    its store by one, and two stores of one version are taken to be made by the same rules.
    """
    files_dir, days = renames
    built = nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, changes=RENAMES)
    assert (nh.BUILDER_VERSION, built.manifest) == (
        3,
        "49b5a72c400b1ea5e92086e726b5dfd4c52b586a61d6b17cdf2f68970e138d61",
    )


def test_the_fixture_store_with_actions_is_the_store_this_builder_version_makes(capital):
    files_dir, days = capital
    built = nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS)
    assert (nh.BUILDER_VERSION, built.manifest) == (
        3,
        "67ff64553c85bbf6ee2b6c0bfd8c306e8bea86c0ba4b9be10a797d38934c120b",
    )


def test_a_build_that_cannot_write_its_manifest_leaves_the_last_store_and_its_manifest_in_place(renames, monkeypatch):
    """A store and its manifest are one build's: the manifest is written before the store is put in place."""
    files_dir, days = renames
    nh.build(files_dir, days[0], days[0], funds_before_isin=FUNDS, changes=RENAMES)
    good = store_bytes(files_dir / "store")

    def no_room(store, made_from):
        raise OSError("no space left on device")

    monkeypatch.setattr(nh, "write_manifest", no_room)
    with pytest.raises(OSError, match="no space left"):
        nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, changes=RENAMES)
    assert store_bytes(files_dir / "store") == good and "manifest.json" in good


def test_a_store_that_ends_sooner_has_another_manifest_and_the_same_range_built_twice_has_one(renames):
    files_dir, days = renames
    whole = nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, changes=RENAMES)
    cut = nh.build(files_dir, days[0], days[-2], funds_before_isin=FUNDS, changes=RENAMES)
    again = nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, changes=RENAMES)
    assert cut.manifest != whole.manifest == again.manifest


def test_the_store_says_which_price_paid_is_the_owners_where_a_records_first_bundle_goes(capital):
    files_dir, days = capital
    table = nh.Overrides(
        paid={
            ("UGROCAP", days[4]): F("165.5"),
            ("UGROCAP", days[5]): F(1),  # no rights record of that date
            ("ACME", days[2]): F(2),  # a split that day, and no rights record
            ("UGROCAP", days[0] - timedelta(days=1)): F(3),  # a day before the range: not this build's to name
            ("UGROCAP", days[-1] + timedelta(days=1)): F(4),  # and a day after it
        }
    )
    built = nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, overrides=table)

    assert store_rows(files_dir, "factors.csv")[2] == (
        "2022-03-05,2022-03-05,5,UGROCAP,ok,,0.9639121339,,190,200,2022-03-03,165.5,"
        "2022-03-05 RIGHTS 50:189 @PRM RS152 (2022-03-02) | 2022-03-05 PRICE PAID 165.5 (owner)"
    )
    assert built.unused_paid == (("ACME", days[2]), ("UGROCAP", days[5]))
    assert sum("owner" in row for row in store_rows(files_dir, "factors.csv")) == 1


def test_a_store_cut_at_any_session_holds_the_owners_prices_of_a_longer_one_up_to_its_cut(capital):
    files_dir, days = capital
    table = nh.Overrides(paid={("UGROCAP", days[4]): F("165.5")})
    nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, overrides=table)
    whole = store_rows(files_dir, "factors.csv")
    assert "PRICE PAID" in whole[2]

    for cut in days:
        built = nh.build(files_dir, days[0], cut, funds_before_isin=FUNDS, overrides=table)
        assert store_rows(files_dir, "factors.csv") == [whole[0], *(r for r in whole[1:] if r[:10] <= cut.isoformat())]
        # a store that ends before the row's date does not name it: it is not yet of its range
        assert built.unused_paid == ()


def owners_table(days: list[date]) -> nh.Overrides:
    """Rows for the nine days of March 2022: one of each use, and three that make no action."""
    return nh.Overrides(
        records=(
            owned("INFY", days[7], "BONUS 1:1"),  # the record that came on its ex-date: the open does not show it
            owned("BETA", days[6], "BONUS 1:1"),  # the true date of a record NSE gave two dates
            owned("GAMMA", days[3], "DEMERGER"),  # a date that is no session
            owned("ACME", date(2022, 4, 8), "BONUS 1:1"),  # a date the files do not reach
            owned("ACME", days[2], "FV SPLIT RS 10 TO RS 2"),  # what NSE's record says, for its date
            owned("INFY", days[0] - timedelta(days=1), "DEMERGER"),  # the day before the files begin
        )
    )


def test_the_store_marks_the_owners_records_and_notes_each_record_they_stand_for(capital):
    files_dir, days = capital
    built = nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, overrides=owners_table(days))

    assert store_rows(files_dir, "factors.csv") == [
        "session,ex_date,company,symbol,status,count,rights,scheme,open,last_close,last_session,paid,records",
        "2022-03-03,2022-03-03,1,ACME,ok,1/5,,,20,100,2022-03-02,,2022-03-03 FV SPLIT RS 10 TO RS 2 (owner)",
        "2022-03-05,2022-03-05,5,UGROCAP,ok,,0.960251046,,190,200,2022-03-03,162,"
        "2022-03-05 RIGHTS 50:189 @PRM RS152 (2022-03-02)",
        "2022-03-07,2022-03-07,2,BETA,ok,1/2,,,101,200,2022-03-05,,2022-03-07 BONUS 1:1 (owner)",
        "2022-03-08,2022-03-08,4,INFY,count_test,1/2,,,1500,1500,2022-03-07,,2022-03-08 BONUS 1:1 (owner)",
    ]
    assert store_rows(files_dir, "record-notes.csv") == [
        "date,what,symbol,ex_date,purpose,other",
        "2022-03-01,not_traded,INFY,2022-02-28,DEMERGER,",
        "2022-03-01,overridden,ACME,2022-03-03,FV SPLT FRM RS 10 TO RS 2,2022-03-03",
        "2022-03-01,overridden,BETA,2022-03-04,BONUS 1:1,2022-03-07",
        "2022-03-02,overridden,BETA,2022-03-06,BONUS 1 : 1,2022-03-07",
        "2022-03-02,overridden,GAMMA,2022-03-07,DEMERGER,2022-03-04",
        "2022-03-05,not_traded,GAMMA,2022-03-04,DEMERGER,",
        "2022-03-06,no_records,,,,",
        "2022-03-08,no_ex_date,ACME,,DEMERGER,2022-03-20",
        "2022-03-08,overridden,ACME,2022-04-08,BONUS 1:1,2022-04-08",
        "2022-03-08,overridden,INFY,2022-03-08,BONUS 1:1,2022-03-08",
    ]
    assert store_rows(files_dir, "records-waiting.csv") == [
        "ex_date,symbol,purpose,published",
        "2022-04-08,ACME,BONUS 1:1,owner",
    ]
    # the row for a day that is no session made no action; those outside the range are not this build's to name
    assert [(record.symbol, record.ex) for record in built.unused_records] == [("GAMMA", days[3])]


def test_a_store_cut_at_any_session_holds_the_owners_records_of_a_longer_one_up_to_its_cut(capital):
    files_dir, days = capital
    table = nh.Overrides(records=owners_table(days).records, paid={("UGROCAP", days[4]): F("165.5")})
    nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, overrides=table)
    whole = {name: store_rows(files_dir, name) for name in ("factors.csv", "record-notes.csv")}
    whole_candles = candles(files_dir)
    assert sum("owner" in row for row in whole["factors.csv"]) == 4

    for cut in days:
        built = nh.build(files_dir, days[0], cut, funds_before_isin=FUNDS, overrides=table)
        for name, rows in whole.items():
            assert store_rows(files_dir, name) == [rows[0], *(row for row in rows[1:] if row[:10] <= cut.isoformat())]
        kept = {c: [row for row in rows if row[:10] <= cut.isoformat()] for c, rows in whole_candles.items()}
        assert candles(files_dir) == {company: rows for company, rows in kept.items() if rows}
        # a row is named once its date is in the range, until it makes its action
        named = [(record.symbol, record.ex) for record in built.unused_records]
        assert named == [("GAMMA", days[3])] * (cut >= days[3])
        waits = [row for row in store_rows(files_dir, "records-waiting.csv")[1:] if row.endswith(",owner")]
        assert len(waits) == sum(record.ex > cut or record.ex == days[3] == cut for record in table.records)


def test_a_store_cut_at_any_session_holds_the_actions_and_the_notes_of_a_longer_one_up_to_its_cut(capital):
    """Between a record and its ex-date, between an ex-date and the next trade, between a record's two dates."""
    files_dir, days = capital
    nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS)
    whole = {name: store_rows(files_dir, name) for name in ("factors.csv", "record-notes.csv")}
    whole_candles = candles(files_dir)
    waiting = {}

    for cut in days:
        built = nh.build(files_dir, days[0], cut, funds_before_isin=FUNDS)
        assert built.written
        for name, rows in whole.items():
            assert store_rows(files_dir, name) == [rows[0], *(row for row in rows[1:] if row[:10] <= cut.isoformat())]
        # an action of a later day changes no candle of an earlier one
        kept = {
            company: [row for row in rows if row[:10] <= cut.isoformat()] for company, rows in whole_candles.items()
        }
        assert candles(files_dir) == {company: rows for company, rows in kept.items() if rows}
        waiting[cut] = [row.split(",")[1:3] for row in store_rows(files_dir, "records-waiting.csv")[1:]]

    # a store that ends inside a wait holds the record and applies nothing
    assert waiting[days[0]] == [["ACME", "FV SPLT FRM RS 10 TO RS 2"], ["BETA", "BONUS 1:1"]]
    assert waiting[days[1]] == [
        ["ACME", "FV SPLT FRM RS 10 TO RS 2"],
        ["UGROCAP", "RIGHTS 50:189 @PRM RS152"],
        ["BETA", "BONUS 1 : 1"],
        ["GAMMA", "DEMERGER"],
    ]
    assert waiting[days[5]] == [
        ["BETA", "BONUS 1 : 1"],
        ["GAMMA", "DEMERGER"],
    ]  # BETA's date has come; it has not traded
    assert waiting[days[6]] == []


def test_an_action_of_two_companies_made_one_that_day_is_tested_on_the_close_of_the_one_that_traded_last(
    tmp_path, archive, sleeps
):
    start = date(2022, 3, 1)
    new = priced("NEW", 100, 100, OTHER)
    bonus = record_file(("NEW", start + timedelta(days=3), "BONUS 1:1"))
    days = serve_market(
        archive,
        tmp_path,
        start,
        ([priced("OLD", 400, 400, ACME)], record_file(), None),
        ([new], record_file(), None),  # another issuer's ISIN, and the list has not spoken: a company of its own
        ([new], bonus, None),
        ([priced("NEW", 50, 50, OTHER)], record_file(), None),  # the list's date
    )
    run(tmp_path, archive, sleeps, days[0], days[-1])
    listed = [nh.SymbolChange("OLD", "NEW", days[3])]
    built = nh.build(tmp_path, days[0], days[-1], funds_before_isin=FUNDS, changes=listed)
    assert [(link.kind, link.company, link.absorbed) for link in built.links] == [("list", 1, 2)]
    assert store_rows(tmp_path, "factors.csv")[1:] == [
        "2022-03-04,2022-03-04,1,NEW,ok,1/2,,,50,100,2022-03-03,,2022-03-04 BONUS 1:1 (2022-03-03)"
    ]


def test_a_sessions_bundle_without_a_corporate_action_file_makes_the_day_unreadable(tmp_path, archive, sleeps, caplog):
    day = date(2022, 3, 1)
    serve_market(archive, tmp_path, day, ([priced("INFY", 1500, 1500, "INE009A01021")], None, None))
    run(tmp_path, archive, sleeps, day, day)
    with caplog.at_level("WARNING"):
        built = nh.build(tmp_path, day, day, funds_before_isin=FUNDS)
    assert (built.coverage[0].state, built.coverage[0].bundle) == ("unreadable", "unreadable")
    assert "20220301.zip has no corporate-action file" in caplog.text and not built.written


def test_a_bundle_of_another_day_is_none_of_this_days(tmp_path, archive, sleeps, caplog):
    """NSE's archive gives the bundle of 2024-06-04 for Saturday 2024-04-06, and that of 2019-01-02 for 2018-01-02."""
    saturday, session = date(2024, 4, 6), date(2018, 1, 2)
    serve_day(archive, tmp_path, saturday, None, bundle(NIFTY_2026), of=date(2024, 6, 4))
    records = record_file(("ACME", date(2019, 1, 4), "BONUS 1:1"))
    serve_day(archive, tmp_path, session, old_price_file(INFY), bundle(NIFTY_2026, bc=records), of=date(2019, 1, 2))
    for day in (saturday, session):
        run(tmp_path, archive, sleeps, day, day)
    log = nh.read_log(tmp_path / nh.LOG_FILE)
    with caplog.at_level("WARNING"):
        weekend, weekday = nh.survey_day(tmp_path, saturday, log, FUNDS), nh.survey_day(tmp_path, session, log, FUNDS)
    assert (weekend.coverage.state, weekend.coverage.price, weekend.coverage.bundle) == (
        "holiday",
        "absent",
        "other_day",
    )
    assert (weekday.coverage.state, weekday.coverage.price, weekday.coverage.bundle) == ("missing", "kept", "other_day")
    # neither the index of another day nor its records are read for this one
    assert (weekday.index, weekday.records, weekday.faces) == (None, (), {})
    assert "20240406.zip holds Pd040624.csv, a file of another day; it is not read" in caplog.text
    assert "20180102.zip holds Pd020119.csv, a file of another day; it is not read" in caplog.text

    assert nh.build(tmp_path, saturday, saturday, funds_before_isin=FUNDS).written  # a holiday is a whole range
    refused = nh.build(tmp_path, session, session, funds_before_isin=FUNDS)
    assert not refused.written and [(row.day, row.bundle) for row in refused.refused] == [(session, "other_day")]


@pytest.mark.parametrize(("own", "stale"), [("Bc010322", "Bc280222"), ("MCAP01032022", "MCAP28022022")])
def test_a_sessions_bundle_whose_records_or_face_values_are_another_days_is_unreadable(
    tmp_path, archive, sleeps, caplog, own, stale
):
    day = date(2022, 3, 1)
    body = renamed(named_for(bundle(NIFTY_2026, mcap=mcap_file({"ACME": "10"})), day), own, stale)
    for want in nh.wanted(tmp_path, day):
        archive.serve(want.url, (200, body if want.kind == "bundle" else old_price_file(INFY)))
    run(tmp_path, archive, sleeps, day, day)
    with caplog.at_level("WARNING"):
        survey = nh.survey_day(tmp_path, day, nh.read_log(tmp_path / nh.LOG_FILE), FUNDS)
    assert (survey.coverage.state, survey.coverage.bundle) == ("unreadable", "unreadable")
    assert f"20220301.zip holds {stale}.csv, a file of another day" in caplog.text


def test_a_session_whose_bundle_repeats_the_index_row_whole_is_a_session(tmp_path, archive, sleeps):
    day = date(2022, 3, 7)
    serve_day(archive, tmp_path, day, old_price_file(INFY), bundle(NIFTY_2026, NIFTY_2026))
    run(tmp_path, archive, sleeps, day, day)
    built = nh.build(tmp_path, day, day, funds_before_isin=FUNDS)
    assert built.written and built.sessions == 1 and built.refused == []
    assert store_rows(tmp_path, "index.csv")[1:] == ["2022-03-07,25570.90,25609.55,25247.85,25465.20,Nifty 50"]


def state_of(survey: nh.Surveyed) -> tuple[str, str, str]:
    return survey.coverage.state, survey.coverage.price, survey.coverage.bundle


def test_the_owners_row_is_the_index_of_a_session_whose_bundle_the_archive_lacks(tmp_path, archive, sleeps):
    """NSE's archive gives the bundle of 2019-01-02 for 2018-01-02, a session; its index file has the day's row."""
    other, none = date(2018, 1, 2), date(2018, 1, 3)
    serve_day(archive, tmp_path, other, old_price_file(INFY), bundle(NIFTY_2026), of=date(2019, 1, 2))
    serve_day(archive, tmp_path, none, old_price_file(INFY), None)
    run(tmp_path, archive, sleeps, other, none)
    rows = {other: OWNER, none: nh.IndexRow("Nifty 50", 10482.65, 10503.6, 10429.55, 10443.2)}
    log = nh.read_log(tmp_path / nh.LOG_FILE)
    for day in (other, none):
        survey = nh.survey_day(tmp_path, day, log, FUNDS, rows)
        assert state_of(survey) == ("session", "kept", "owner_index")
        # the index is the owner's row, the prices are the price file's, and no record is read
        assert survey.index == rows[day] and survey.records is None and [s.symbol for s in survey.shares] == ["INFY"]
        assert nh.survey_day(tmp_path, day, log, FUNDS).coverage.state == "missing"  # with no row
        another = {day + timedelta(days=7): OWNER}
        assert nh.survey_day(tmp_path, day, log, FUNDS, another).coverage.state == "missing"  # or another day's

    assert not nh.build(tmp_path, other, none, funds_before_isin=FUNDS).written
    built = nh.build(tmp_path, other, none, funds_before_isin=FUNDS, overrides=nh.Overrides(index=rows))
    assert built.written and built.sessions == 2 and built.refused == [] and built.unused_index == ()
    assert store_rows(tmp_path, "index.csv")[1:] == [
        "2018-01-02,10477.55,10495.20,10404.65,10442.20,Nifty 50",
        "2018-01-03,10482.65,10503.60,10429.55,10443.20,Nifty 50",
    ]
    assert store_rows(tmp_path, "coverage.csv")[1:] == [
        "2018-01-02,session,kept,owner_index",
        "2018-01-03,session,kept,owner_index",
    ]
    assert store_rows(tmp_path, "record-notes.csv")[1:] == ["2018-01-02,no_records,,,,", "2018-01-03,no_records,,,,"]
    assert store_rows(tmp_path, "companies.csv")[1:] == ["1,INFY,EQ,2018-01-02,2018-01-03"]
    assert nh.read_coverage(tmp_path / "store" / "coverage.csv") == built.coverage  # the state reads back


def test_the_owners_row_stands_only_beside_a_price_file_where_the_archive_holds_no_bundle_of_the_days_own(
    tmp_path, archive, sleeps
):
    days = [date(2018, 1, n) for n in range(1, 8)]
    own, saturday, gold_only, failed, no_index, two_rows, soon = days
    serve_day(archive, tmp_path, own, old_price_file(INFY), bundle(NIFTY_2026))
    serve_day(archive, tmp_path, saturday, None, bundle(NIFTY_2026), of=date(2019, 1, 2))
    serve_day(archive, tmp_path, gold_only, old_price_file(GOLDBEES), None)
    serve_day(archive, tmp_path, failed, old_price_file(INFY), None)
    archive.serve(nh.wanted(tmp_path, failed)[-1].url, (500, b""))
    serve_day(archive, tmp_path, no_index, old_price_file(INFY), bundle())
    serve_day(archive, tmp_path, two_rows, old_price_file(INFY), bundle(NIFTY_2026, NIFTY_2010))
    serve_day(archive, tmp_path, soon, old_price_file(INFY), None)
    run(tmp_path, archive, sleeps, own, two_rows)
    run(tmp_path, archive, sleeps, soon, soon, today=soon + timedelta(days=1))
    rows = dict.fromkeys(days, OWNER)
    log = nh.read_log(tmp_path / nh.LOG_FILE)
    surveys = [nh.survey_day(tmp_path, day, log, FUNDS, rows) for day in days]
    assert [state_of(survey) for survey in surveys] == [
        ("session", "kept", "index"),  # never beside a bundle's own row
        ("holiday", "absent", "other_day"),  # nor without a price file
        ("holiday", "none_kept", "absent"),  # nor with one that holds no company's row
        ("missing", "kept", "failed"),  # nor where the request failed
        ("missing", "kept", "no_index"),  # nor for a bundle of the day's own with no index row
        ("unreadable", "kept", "many_index"),  # or with two
        ("missing", "kept", "too_recent"),  # nor where "no such file" came too soon to stand
    ]
    assert surveys[0].index is not None and surveys[0].index.close == 25465.2  # the bundle's row, not the owner's
    assert all(survey.index is None for survey in surveys[1:])
    built = nh.build(tmp_path, own, soon, funds_before_isin=FUNDS, overrides=nh.Overrides(index=rows))
    assert [row.day for row in built.unused_index] == days and not built.written
    part = nh.build(tmp_path, own, saturday, funds_before_isin=FUNDS, overrides=nh.Overrides(index=rows))
    assert [row.day for row in part.unused_index] == [own, saturday]  # a row outside the range is not spoken of


def test_the_build_command_reads_the_owners_index_row_and_says_when_one_is_not_used(
    command, archive, monkeypatch, tmp_path, caplog
):
    own, lacking = date(2018, 1, 1), date(2018, 1, 2)
    serve_day(archive, command, own, old_price_file(INFY), bundle(NIFTY_2026))
    serve_day(archive, command, lacking, old_price_file(INFY), bundle(NIFTY_2026), of=date(2019, 1, 2))
    assert nh.main(["fetch", "--from", own.isoformat(), "--to", lacking.isoformat()]) == 0
    table = tmp_path / "overrides.csv"
    table.write_text("kind,date,symbol,other,value,source\n")
    monkeypatch.setattr(nh, "OVERRIDES_TABLE", table)
    with caplog.at_level("INFO"):
        assert nh.main(["build"]) == 1  # a price file and no bundle of its own
    assert f"{lacking} (missing: kept, other_day)" in caplog.text

    table.write_text(
        "kind,date,symbol,other,value,source\n"
        "index,2018-01-01,Nifty 50,,1 2 0.5 1.5,a source\n"
        "index,2018-01-02,Nifty 50,,10477.55 10495.20 10404.65 10442.20,NSE's index file of the day\n"
        "index,2018-01-09,Nifty 50,,1 2 0.5 1.5,a day outside the range\n"
    )
    caplog.clear()
    with caplog.at_level("INFO"):
        assert nh.main(["build"]) == 0
    assert f"2018-01-02: the NIFTY 50 is the owner's row in {table}; no record is read for the day" in caplog.text
    assert f"The index row of 2018-01-01 in {table} is not used: the day is session (kept, index)" in caplog.text
    assert "2018-01-09" not in caplog.text and "2 sessions, 0 holidays, 0 missing, 0 unreadable" in caplog.text
    assert store_rows(command, "index.csv")[1:] == [
        "2018-01-01,25570.90,25609.55,25247.85,25465.20,Nifty 50",
        "2018-01-02,10477.55,10495.20,10404.65,10442.20,Nifty 50",
    ]


def test_a_bundle_with_no_index_row_is_not_asked_for_its_records(week):
    """The Sunday of 2010-05-16 and of 2012-11-11: a bundle with neither the index nor a corporate-action file."""
    files_dir, days = week
    survey = nh.survey_day(files_dir, days["gold_only"], nh.read_log(files_dir / nh.LOG_FILE), FUNDS)
    assert (survey.coverage.state, survey.coverage.bundle, survey.records) == ("holiday", "no_index", ())


def test_the_build_command_says_how_many_actions_it_established_and_what_is_left_to_read(command, archive, caplog):
    start = date(2022, 3, 1)
    acme, infy = priced("ACME", 100, 100, ACME), priced("INFY", 1500, 1500, "INE009A01021")
    records = record_file(
        ("ACME", start + timedelta(days=1), "BONUS 1:1"),
        ("INFY", start + timedelta(days=1), "BONUS 1:10"),
        ("INFY", start, "DEMERGER"),
        ("INFY", date(2022, 6, 1), "CAPITAL REDUCTION"),
    )
    days = serve_market(
        archive,
        command,
        start,
        ([acme, infy], records, None),
        ([priced("ACME", 50, 50, ACME), infy], record_file(), None),
    )
    archive.serve(nh.SYMBOL_CHANGES_URL, (200, the_list(1100)))
    assert nh.main(["fetch", "--from", start.isoformat(), "--to", days[-1].isoformat()]) == 0

    with caplog.at_level("INFO"):
        assert nh.main(["build"]) == 0
    assert "2 actions in factors.csv: 1 established, 1 unresolved (1 count_test)" in caplog.text
    assert "1 notes on records in record-notes.csv: 1 late" in caplog.text
    assert "1 records wait in records-waiting.csv for their company to trade" in caplog.text


def test_the_build_command_digests_each_table_as_it_reads_it_and_says_the_digest_that_names_the_store(
    command, archive, monkeypatch, tmp_path, caplog
):
    day = date(2022, 1, 10)
    serve_sessions(archive, command, day, [share("INFY", "INE009A01021")])
    assert nh.main(["fetch", "--from", day.isoformat(), "--to", day.isoformat()]) == 0
    table = tmp_path / "overrides.csv"
    table.write_text("kind,date,symbol,other,value,source\n")
    monkeypatch.setattr(nh, "OVERRIDES_TABLE", table)

    with caplog.at_level("INFO"):
        assert nh.main(["build"]) == 0
    first = manifest(command)
    assert first["tables"] == {
        "funds_before_isin": sha(nh.FUNDS_TABLE.read_bytes()),
        "overrides": sha(table.read_bytes()),
        "symbol_changes": sha((command / nh.SYMBOL_CHANGES_FILE).read_bytes()),
    }
    assert len(set(first["tables"].values())) == 3
    named = sha((command / "store" / "manifest.json").read_bytes())
    assert f"The digest of its manifest.json, which names it: {named}" in caplog.text

    # a row that links nothing here changes no file of the store, and the store is still made from another table
    table.write_text(table.read_text() + "no_link,2022-01-10,INFY,WIPRO,,a source\n")
    assert nh.main(["build"]) == 0
    second = manifest(command)
    assert second["files"] == first["files"] and second["tables"]["overrides"] == sha(table.read_bytes())
    assert second["tables"]["overrides"] != first["tables"]["overrides"]
    assert sha((command / "store" / "manifest.json").read_bytes()) != named


def test_the_build_command_stops_at_a_table_that_changed_while_it_was_read_or_is_not_there(
    command, archive, monkeypatch, tmp_path, caplog
):
    day = date(2022, 1, 10)
    serve_sessions(archive, command, day, [share("INFY", "INE009A01021")])
    assert nh.main(["fetch", "--from", day.isoformat(), "--to", day.isoformat()]) == 0
    table = tmp_path / "overrides.csv"
    table.write_text("kind,date,symbol,other,value,source\n")
    monkeypatch.setattr(nh, "OVERRIDES_TABLE", table)
    read = nh.read_overrides

    def edited_meanwhile(path):
        found = read(path)
        path.write_text(path.read_text() + "no_link,2022-01-10,INFY,WIPRO,,a source\n")
        return found

    with monkeypatch.context() as patched:
        patched.setattr(nh, "read_overrides", edited_meanwhile)
        with caplog.at_level("ERROR"):
            assert nh.main(["build"]) == 1
    assert f"{table} changed while it was read: build again" in caplog.text and not (command / "store").exists()

    assert nh.main(["build"]) == 0  # read whole, it builds
    caplog.clear()
    monkeypatch.setattr(nh, "FUNDS_TABLE", tmp_path / "no-such-table.csv")
    with caplog.at_level("ERROR"):
        assert nh.main(["build"]) == 1
    assert "no funds table at" in caplog.text and "run from the checkout" in caplog.text


def test_the_build_command_reads_the_owners_prices_paid_and_names_one_that_met_no_record(
    command, archive, monkeypatch, tmp_path, caplog
):
    start = date(2022, 3, 1)
    acme = priced("ACME", 200, 200, ACME)
    days = serve_market(
        archive,
        command,
        start,
        ([acme], record_file(("ACME", start + timedelta(days=1), "RIGHTS 1:1 @ PREM RS 40")), None),
        ([priced("ACME", 125, 125, ACME)], record_file(), None),
    )
    archive.serve(nh.SYMBOL_CHANGES_URL, (200, the_list(1100)))
    assert nh.main(["fetch", "--from", start.isoformat(), "--to", days[-1].isoformat()]) == 0
    table = tmp_path / "overrides.csv"
    table.write_text(
        "kind,date,symbol,other,value,source\n"
        "paid,2022-03-02,ACME,,50,the letter of offer\n"
        "paid,2022-03-01,ACME,,60,a source\n"
        "paid,2022-03-09,ACME,,70,a day outside the range\n"
    )
    monkeypatch.setattr(nh, "OVERRIDES_TABLE", table)

    with caplog.at_level("INFO"):
        assert nh.main(["build"]) == 0
    assert store_rows(command, "factors.csv")[1] == (
        "2022-03-02,2022-03-02,1,ACME,ok,,0.625,,125,200,2022-03-01,50,"
        "2022-03-02 RIGHTS 1:1 @ PREM RS 40 (2022-03-01) | 2022-03-02 PRICE PAID 50 (owner)"
    )
    assert f"The price paid for ACME on 2022-03-01 in {table} is not used" in caplog.text
    assert "1 actions in factors.csv: 1 established, 0 unresolved" in caplog.text
    assert caplog.text.count("is not used") == 1 and "2022-03-09" not in caplog.text


def test_the_build_command_reads_the_owners_records_and_names_each_that_is_not_established(
    command, archive, monkeypatch, tmp_path, caplog
):
    start = date(2022, 3, 1)
    days = serve_market(
        archive,
        command,
        start,
        (
            [priced("ACME", 200, 200, ACME), priced("BETA", 100, 100, OTHER), priced("DELTA", 50, 50, THIRD)],
            record_file(("DELTA", start + timedelta(days=1), "BONUS 1:1")),  # NSE's own, and its test fails
            None,
        ),
        (
            [priced("ACME", 100, 100, ACME), priced("BETA", 100, 100, OTHER), priced("DELTA", 50, 50, THIRD)],
            record_file(),
            None,
        ),
    )
    archive.serve(nh.SYMBOL_CHANGES_URL, (200, the_list(1100)))
    assert nh.main(["fetch", "--from", start.isoformat(), "--to", days[-1].isoformat()]) == 0
    table = tmp_path / "overrides.csv"
    table.write_text(
        "kind,date,symbol,other,value,source\n"
        "record,2022-03-02,ACME,,bonus  1:1,the exchange's circular\n"
        "record,2022-03-02,BETA,,FV SPLIT RS 10 TO RS 5,a source\n"
        "record,2022-03-02,GAMMA,,DEMERGER,a symbol that never trades\n"
        "record,2022-03-09,ACME,,DEMERGER,a day outside the range\n"
    )
    monkeypatch.setattr(nh, "OVERRIDES_TABLE", table)

    with caplog.at_level("INFO"):
        assert nh.main(["build"]) == 0
    assert store_rows(command, "factors.csv")[1:] == [
        "2022-03-02,2022-03-02,1,ACME,ok,1/2,,,100,200,2022-03-01,,2022-03-02 BONUS 1:1 (owner)",
        "2022-03-02,2022-03-02,2,BETA,count_test,1/2,,,100,100,2022-03-01,,2022-03-02 FV SPLIT RS 10 TO RS 5 (owner)",
        "2022-03-02,2022-03-02,3,DELTA,count_test,1/2,,,50,50,2022-03-01,,2022-03-02 BONUS 1:1 (2022-03-01)",
    ]
    assert store_rows(command, "records-waiting.csv")[1:] == [
        "2022-03-02,GAMMA,DEMERGER,owner",
        "2022-03-09,ACME,DEMERGER,owner",
    ]
    assert "3 actions in factors.csv: 1 established, 2 unresolved (2 count_test)" in caplog.text
    assert f"The record of GAMMA on 2022-03-02 in {table} (DEMERGER) makes no action" in caplog.text
    assert (
        f"The owner's record of BETA on 2022-03-02 in {table} is not established: count_test, "
        "at an open of 100 after a close of 100"
    ) in caplog.text
    assert caplog.text.count("makes no action") == 1 and caplog.text.count("is not established") == 1


# ── the store, read as of a date ─────────────────────────────────────────────

HISTORY_START = date(2011, 6, 6)  # sixteen days before the files begin to carry an ISIN
HISTORY_HOLIDAYS = frozenset({5, 6, 12, 13, 19, 20, 26, 27})


def H(n: int) -> date:
    return HISTORY_START + timedelta(days=n)


HISTORY_CHANGES = [nh.SymbolChange("OLDCO", "NEWCO", H(3)), nh.SymbolChange("LATEOLD", "LATENEW", H(15))]
# Each symbol's ISIN, and its open and close over spans of days counted from the start.
HISTORY_PRICES: dict[str, tuple[str, list[tuple[int, int, float, float]]]] = {
    "INFY": ("INE009A01021", [(0, 32, 1500, 1500)]),
    "ACME": (ACME, [(0, 7, 100, 100), (8, 8, 20, 21), (9, 22, 21, 21), (23, 32, 10.5, 10.5)]),  # a split, a bonus
    "UGROCAP": ("INE583D01011", [(0, 9, 200, 200), (10, 10, 190, 192), (11, 32, 192, 192)]),  # a rights issue
    "GAMMA": (THIRD, [(0, 13, 50, 50), (14, 14, 40, 41), (15, 32, 41, 41)]),  # a demerger: a fall of 20%
    "DELTA": ("INE444D01013", [(0, 14, 100, 100), (15, 32, 95, 95)]),  # a scheme: a fall of 5%
    "EPSILON": ("INE555E01011", [(0, 16, 100, 100), (17, 32, 90, 90)]),  # a demerger: a fall of 10% and no more
    "ZETA": ("INE666F01018", [(0, 17, 100, 100), (18, 32, 110, 110)]),  # a reduction of capital: a rise
    "BETA": (OTHER, [(0, 18, 200, 200), (23, 23, 101, 102), (24, 32, 102, 102)]),  # away on its bonus's ex-date
    "ETA": ("INE777G01016", [(0, 32, 80, 80)]),  # a bonus the open does not show
    "OLDCO": ("INE888H01014", [(0, 2, 60, 60)]),  # renamed on NSE's list, then split
    "NEWCO": ("INE888H01014", [(3, 23, 60, 60), (24, 32, 30, 30)]),
    "PHILIPCARB": ("INE602A01023", [(0, 22, 150, 150)]),  # renamed under the same ISIN
    "PCBL": ("INE602A01023", [(23, 32, 150, 150)]),
    "ALOKTEXT": ("INE270A01011", [(0, 18, 10, 10)]),  # renamed with a new face value, two sessions on
    "ALOKINDS": ("INE270A01029", [(22, 32, 10, 10)]),
    "FARTEXT": ("INE999Z01010", [(0, 16, 25, 25)]),  # the same issuer eleven sessions on: another company
    "FARINDS": ("INE999Z01028", [(31, 32, 25, 25)]),
    "LATEOLD": ("INE121L01017", [(0, 4, 300, 300)]),  # NSE's list names the pair only after the new symbol trades
    "LATENEW": ("INE121L01017", [(9, 10, 300, 300), (11, 27, 150, 150), (28, 32, 75, 75)]),
    "GOLDBEES": ("INF732E01102", [(0, 32, 2000, 2000)]),  # a fund: by the table, then by its ISIN
    "UGROCAP-RE": ("INE583D20011", [(10, 11, 5, 5)]),  # a rights entitlement
}
# The day a bundle first carries each record: (symbol, days to its ex-date from the start, wording).
HISTORY_RECORDS = {
    3: [("ACME", 8, "FV SPLT FRM RS 10 TO RS 2")],
    7: [("UGROCAP", 10, UGRO), ("ETA", 9, "BONUS 1:1")],
    9: [("LATENEW", 11, "BONUS 1:1")],
    10: [("GAMMA", 14, "DEMERGER"), ("DELTA", 15, "SCHEME OF ARRANGEMENT")],
    14: [("EPSILON", 17, "DEMERGER"), ("ZETA", 18, "CAPITAL REDUCTION")],
    17: [("BETA", 21, "BONUS 1:1"), ("ACME", 23, "BONUS 1:1")],
    21: [("NEWCO", 24, "FV SPLIT RS.10 TO RS.5")],
    24: [("LATENEW", 28, "FV SPLIT RS.10 TO RS.5")],
}


def test_a_store_names_the_days_that_are_neither_a_session_nor_a_holiday_up_to_the_day_asked(week):
    """What a replay refuses a range for (ADR-039, "One calendar, and a refusal"). No day after the one asked."""
    files_dir, days = week
    assert nh.build(files_dir, days["session"], days["gold_only"], funds_before_isin=FUNDS, allow_gaps=True).written
    whole = nh.Store(files_dir / "store")
    gaps = [days["price_only"], days["damaged"], days["two_rows"]]  # missing, unreadable, unreadable

    assert whole.gaps(days["gold_only"]) == whole.gaps(days["two_rows"]) == gaps  # a holiday is not one
    assert whole.gaps(days["damaged"]) == gaps[:2] and whole.gaps(days["second"]) == []
    assert whole.gaps(days["gold_only"], since=days["damaged"]) == gaps[1:]
    assert whole.gaps(days["damaged"], since=days["damaged"]) == [days["damaged"]]
    assert whole.gaps(days["gold_only"], since=days["saturday"]) == []
    assert whole.sessions(days["gold_only"]) == [days["session"], days["second"]]  # and none of them is a session

    assert nh.build(files_dir, days["session"], days["damaged"], funds_before_isin=FUNDS, allow_gaps=True).written
    cut = nh.Store(files_dir / "store")  # a store that ends on a gap says what the longer one says up to it
    assert cut.name != whole.name and cut.gaps(days["damaged"]) == gaps[:2]
    with pytest.raises(nh.NotHeld, match="is outside the store"):
        cut.gaps(days["two_rows"])


def serve_history(files_dir: Path, archive: FakeArchive, sleeps: list[float]) -> list[date]:
    """Thirty-three days of 2011 across the day the files begin to carry an ISIN: every kind of action and of link."""
    days = [H(n) for n in range(33)]
    for n, day in enumerate(days):
        if n in HISTORY_HOLIDAYS:
            continue
        shares = [
            priced(symbol, open_, close, isin)
            for symbol, (isin, spans) in HISTORY_PRICES.items()
            for first, last, open_, close in spans
            if first <= n <= last
        ]
        records = record_file(*((symbol, H(ex), wording) for symbol, ex, wording in HISTORY_RECORDS.get(n, [])))
        mcap = mcap_file({"UGROCAP": "10.00"}) if n == 7 else None
        price = old_price_file(*shares, isin=day >= nh.FIRST_ISIN_DAY)
        serve_day(archive, files_dir, day, price, bundle(NIFTY_2010, bc=records, mcap=mcap))
    run(files_dir, archive, sleeps, days[0], days[-1])
    return days


@pytest.fixture
def history(tmp_path, archive, sleeps):
    """The files of ``serve_history``, fetched."""
    return tmp_path, serve_history(tmp_path, archive, sleeps)


def built_history(files_dir: Path, end: date, **kwargs) -> nh.Store:
    built = nh.build(files_dir, HISTORY_START, end, funds_before_isin=FUNDS, changes=HISTORY_CHANGES)
    assert built.written
    return nh.Store(files_dir / "store", **kwargs)


def named(store: nh.Store, symbol: str, day: date) -> int:
    """The company that trades, or last traded, under a symbol as of a day."""
    (company,) = [listing.company for listing in store.companies(day).values() if listing.symbol == symbol]
    return company


def closes(store: nh.Store, company: int, day: date) -> dict[int, float]:
    """A company's closes as of a day, by the days from the start."""
    return {(candle.day - HISTORY_START).days: candle.close for candle in store.candles(company, day)}


def answers(store: nh.Store, day: date) -> tuple:
    """Everything a store says as of a day."""
    listed = store.companies(day)
    of_each = {c: (store.candles(c, day), store.printed(c, day), store.applied(c, day)) for c in listed}
    return store.sessions(day), store.index(day), store.gaps(day), listed, of_each


def test_the_history_holds_every_kind_of_action_and_of_link_the_reader_is_tested_on(history):
    files_dir, days = history
    store = built_history(files_dir, days[-1])

    assert store.first == days[0] and store.last == days[-1] and len(store.sessions(days[-1])) == 25
    assert store_rows(files_dir, "links.csv") == [
        "date,kind,company,old,new,absorbed",
        "2011-06-09,list,11,OLDCO,NEWCO,",
        "2011-06-21,list,10,LATEOLD,LATENEW,15",
        "2011-06-28,issuer,2,ALOKTEXT,ALOKINDS,",
        "2011-06-29,isin,12,PHILIPCARB,PCBL,",
    ]
    assert [row.split(",")[:8] for row in store_rows(files_dir, "factors.csv")[1:]] == [
        ["2011-06-14", "2011-06-14", "1", "ACME", "ok", "1/5", "", ""],
        ["2011-06-15", "2011-06-15", "6", "ETA", "count_test", "1/2", "", ""],
        ["2011-06-16", "2011-06-16", "13", "UGROCAP", "ok", "", "0.960251046", ""],
        ["2011-06-17", "2011-06-17", "15", "LATENEW", "ok", "1/2", "", ""],
        ["2011-06-20", "2011-06-20", "8", "GAMMA", "ok", "", "", "0.8"],
        ["2011-06-21", "2011-06-21", "4", "DELTA", "ok", "", "", "0.95"],
        ["2011-06-23", "2011-06-23", "5", "EPSILON", "ok", "", "", "0.9"],
        ["2011-06-24", "2011-06-24", "14", "ZETA", "ok", "", "", "1.1"],
        ["2011-06-29", "2011-06-29", "1", "ACME", "ok", "1/2", "", ""],
        ["2011-06-29", "2011-06-27", "3", "BETA", "ok", "1/2", "", ""],
        ["2011-06-30", "2011-06-30", "11", "NEWCO", "ok", "1/2", "", ""],
        ["2011-07-04", "2011-07-04", "10", "LATENEW", "ok", "1/2", "", ""],
    ]
    listed = store.companies(days[-1])
    assert len(listed) == 15 and not {"GOLDBEES", "UGROCAP-RE"} & {listing.symbol for listing in listed.values()}
    # the same issuer eleven sessions on is another company; ten sessions on it would be the same one
    assert listed[named(store, "FARTEXT", days[-1])].last == H(16) and listed[16].first == H(31)


def test_a_store_cut_at_any_session_answers_as_the_whole_store_does_for_every_day_it_holds(history):
    """ADR-039's property, for the reader: adding later files never changes what an earlier date is told."""
    files_dir, days = history
    built_history(files_dir, days[-1])
    whole_dir = files_dir / "whole"
    shutil.copytree(files_dir / "store", whole_dir)
    falls = (nh.SCHEME_FALL, 3.0, None)
    whole = {fall: nh.Store(whole_dir, scheme_fall=fall) for fall in falls}
    expected = {(fall, day): answers(whole[fall], day) for fall in falls for day in days}
    assert expected[10.0, days[-1]] != expected[3.0, days[-1]] != expected[None, days[-1]]

    for cut in days:  # each of its 25 sessions, and each holiday: a store may end on one
        for fall in falls:
            store = built_history(files_dir, cut, scheme_fall=fall)
            assert store.last == cut and (store.name == whole[fall].name) == (cut == days[-1])
            for day in days:
                if day <= cut:
                    assert answers(store, day) == expected[fall, day], (cut, fall, day)
                else:  # a longer store would know more of that day: a shorter one does not answer for it
                    with pytest.raises(nh.NotHeld, match="is outside the store"):
                        store.sessions(day)


def test_an_earlier_candle_is_scaled_by_the_factors_that_took_effect_after_it_up_to_the_date_and_no_further(history):
    files_dir, days = history
    store = built_history(files_dir, days[-1])
    acme = named(store, "ACME", days[-1])

    before = store.candles(acme, H(7))
    assert before == store.printed(acme, H(7)) and {candle.close for candle in before} == {100.0}

    split = store.candles(acme, H(8))  # the split takes effect at this day's open
    assert [(c.open, c.high, c.low, c.close, c.volume) for c in split[:-1]] == [(20.0, 20.0, 20.0, 20.0, 25000.0)] * 6
    assert split[-1] == nh.Candle(H(8), 20.0, 21.0, 20.0, 21.0, 5000.0, "ACME", "EQ")  # the day itself, as printed
    assert store.candles(acme, H(22))[: len(split)] == split  # nothing took effect in between

    bonus = closes(store, acme, H(23))  # and the bonus at this one's
    assert [bonus[n] for n in (0, 1, 4, 7)] == [pytest.approx(10.0)] * 4 and [bonus[n] for n in (8, 9, 22, 23)] == [
        10.5
    ] * 4
    assert closes(store, acme, days[-1]) == {**bonus, **dict.fromkeys((24, 25, 28, 29, 30, 31, 32), 10.5)}
    volumes = {(c.day - HISTORY_START).days: c.volume for c in store.candles(acme, H(23))}
    assert (volumes[0], volumes[8], volumes[22], volumes[23]) == (50000.0, 10000.0, 10000.0, 5000.0)
    assert [(a.session, a.count, a.price) for a in store.applied(acme, days[-1])] == [
        (H(8), F(1, 5), 0.2),
        (H(23), F(1, 2), 0.5),
    ]
    assert store.applied(acme, H(22)) == store.applied(acme, days[-1])[:1] and store.applied(acme, H(7)) == []


def test_a_window_of_a_companys_candles_is_the_end_of_all_of_them_each_scaled_as_it_is_there(history):
    """A replay reads a few months of each company on every run date: the same candles, and fewer of them."""
    files_dir, days = history
    store = built_history(files_dir, days[-1])
    asked = 0
    for day in days:
        for company in store.companies(day):
            for read in (store.candles, store.printed):
                whole = read(company, day)
                for since in (None, H(0), H(9), H(15), day, day + timedelta(days=1)):
                    kept = [candle for candle in whole if since is None or candle.day >= since]
                    assert read(company, day, since=since) == kept
                    for last in (0, 1, 2, 5, 100):
                        assert read(company, day, since=since, last=last) == kept[len(kept) - min(last, len(kept)) :]
                        asked += 1
    assert asked > 10_000

    acme = named(store, "ACME", days[-1])  # a split at the ninth day's open, a bonus at the twenty-fourth's
    assert [(c.day, c.close) for c in store.candles(acme, H(8), last=2)] == [(H(7), 20.0), (H(8), 21.0)]
    assert [c.close for c in store.candles(acme, H(23), since=H(7))[:2]] == [pytest.approx(10.0), 10.5]
    assert [c.close for c in store.printed(acme, H(23), since=H(7))[:2]] == [100.0, 21.0]
    assert store.candles(acme, H(23), since=H(24)) == [] == store.printed(acme, H(23), last=0)
    old = named(store, "LATENEW", days[-1])  # two files from the link's date: its own, and the one taken in
    joined = [H(n) for n in (4, 9, 10, 11, 14, 15, 16)]
    assert [c.day for c in store.printed(old, H(16), since=H(4))] == joined
    assert [c.day for c in store.candles(old, H(16), since=H(4), last=3)] == joined[-3:]
    assert [c.day for c in store.candles(old, H(16), last=8)] == [H(3), *joined]
    for read in (store.candles, store.printed):
        with pytest.raises(ValueError, match="the last -1 candles of a company cannot be asked for"):
            read(acme, days[-1], last=-1)


def test_a_rights_issue_scales_the_prices_and_leaves_the_volumes_as_they_were(history):
    files_dir, days = history
    store = built_history(files_dir, days[-1])
    ugro = named(store, "UGROCAP", days[-1])

    assert {c.close for c in store.candles(ugro, H(9))} == {200.0}
    after = store.candles(ugro, days[-1])
    assert [c.close for c in after if c.day < H(10)] == [pytest.approx(200 * 0.960251046)] * 8
    assert [c.close for c in after if c.day >= H(10)] == [192.0] * 17
    assert {c.volume for c in after} == {5000.0}
    (made,) = store.applied(ugro, days[-1])
    assert (made.session, made.count, made.rights, made.scheme, made.price) == (H(10), 1, 0.960251046, 1.0, 0.960251046)


@pytest.mark.parametrize(
    ("fall", "paid_for"),
    [
        (nh.SCHEME_FALL, {"GAMMA"}),
        (3.0, {"GAMMA", "DELTA", "EPSILON"}),
        (5.0, {"GAMMA", "EPSILON"}),  # DELTA fell 5% and no more
        (9.99, {"GAMMA", "EPSILON"}),
        (0.0, {"GAMMA", "DELTA", "EPSILON"}),  # every fall, and still no rise
        (20.0, set()),  # GAMMA fell 20% and no more
        (None, set()),
    ],
)
def test_a_scheme_is_paid_for_only_where_the_open_fell_more_than_the_replays_setting(history, fall, paid_for):
    files_dir, days = history
    store = built_history(files_dir, days[-1], scheme_fall=fall)
    was = {"GAMMA": (50.0, 0.8), "DELTA": (100.0, 0.95), "EPSILON": (100.0, 0.9), "ZETA": (100.0, 1.1)}

    for symbol, (close, ratio) in was.items():
        company = named(store, symbol, days[-1])
        first = store.candles(company, days[-1])[0]
        if symbol in paid_for:
            assert first.close == pytest.approx(close * ratio) and first.volume == 5000.0
            assert [(a.count, a.rights, a.scheme) for a in store.applied(company, days[-1])] == [(1, 1.0, ratio)]
        else:  # the fall, or the rise, is left in the price
            assert first.close == close and store.applied(company, days[-1]) == []
            assert store.candles(company, days[-1]) == store.printed(company, days[-1])


def test_an_action_that_is_not_established_scales_nothing(history):
    files_dir, days = history
    store = built_history(files_dir, days[-1])
    eta = named(store, "ETA", days[-1])

    assert [(f.session, f.status, f.count) for f in store.factors if f.company == eta] == [
        (H(9), "count_test", F(1, 2))
    ]
    assert store.applied(eta, days[-1]) == [] and store.candles(eta, days[-1]) == store.printed(eta, days[-1])
    assert {c.close for c in store.candles(eta, days[-1])} == {80.0}


def test_a_record_that_waits_for_its_company_scales_nothing_until_the_session_it_takes_effect_on(history):
    files_dir, days = history
    store = built_history(files_dir, days[-1])
    beta = named(store, "BETA", days[-1])

    for n in (21, 22):  # the ex-date and the day after: BETA does not trade
        assert {c.close for c in store.candles(beta, H(n))} == {200.0} and store.applied(beta, H(n)) == []
        assert store.companies(H(n))[beta] == nh.Listing(beta, "BETA", "EQ", H(0), H(18))
    after = closes(store, beta, H(23))
    assert {after[n] for n in range(19) if n in after} == {100.0} and after[23] == 102.0
    assert [a.session for a in store.applied(beta, H(23))] == [H(23)]


def test_a_renamed_company_is_one_series_of_candles_under_the_symbols_it_carried(history):
    files_dir, days = history
    store = built_history(files_dir, days[-1])
    company = named(store, "NEWCO", days[-1])

    assert store.companies(H(2))[company] == nh.Listing(company, "OLDCO", "EQ", H(0), H(2))
    assert store.companies(H(3))[company] == nh.Listing(company, "NEWCO", "EQ", H(0), H(3))
    assert store.companies(H(5))[company] == nh.Listing(company, "NEWCO", "EQ", H(0), H(4))  # a Saturday
    rows = store.candles(company, days[-1])
    assert [c.symbol for c in rows[:4]] == ["OLDCO", "OLDCO", "OLDCO", "NEWCO"]
    assert {c.close for c in rows if c.day < H(24)} == {30.0} and {c.close for c in rows if c.day >= H(24)} == {30.0}
    assert {c.close for c in store.candles(company, H(23))} == {60.0}  # the split has not come
    for symbol, last in (("PCBL", "PHILIPCARB"), ("ALOKINDS", "ALOKTEXT")):
        one = named(store, symbol, days[-1])
        assert store.printed(one, days[-1])[0].symbol == last and store.companies(H(18))[one].symbol == last


def test_before_a_links_date_the_two_are_two_companies_and_from_it_one_whose_actions_scale_the_candles_of_both(history):
    """LATENEW trades from 2011-06-15 under an id of its own; NSE's list joins it to LATEOLD on 2011-06-21."""
    files_dir, days = history
    store = built_history(files_dir, days[-1])
    old, new = 10, 15

    # until the link's date: two companies, and the new one's bonus is the new one's alone
    for n in (11, 14):
        listed = store.companies(H(n))
        assert listed[old] == nh.Listing(old, "LATEOLD", "EQ", H(0), H(4)) and listed[new].symbol == "LATENEW"
        assert store.heir(new, H(n)) == new and store.heir(old, H(n)) == old
        assert closes(store, old, H(n)) == dict.fromkeys(range(5), 300.0) and store.applied(old, H(n)) == []
        assert {n: close for n, close in closes(store, new, H(n)).items() if n < 11} == {9: 150.0, 10: 150.0}
        assert [a.session for a in store.applied(new, H(n))] == [H(11)]

    # from it: one company under the old one's id, and the bonus scales the old symbol's candles too
    joined = store.companies(H(15))
    assert new not in joined and joined[old] == nh.Listing(old, "LATENEW", "EQ", H(0), H(15))
    assert store.heir(new, H(15)) == old and store.heir(old, H(15)) == old
    as_one = store.candles(old, H(15))
    assert [(c.day, c.symbol) for c in as_one[:6]] == [*((H(n), "LATEOLD") for n in range(5)), (H(9), "LATENEW")]
    assert {c.close for c in as_one} == {150.0} and {c.volume for c in as_one if c.day < H(11)} == {10000.0}
    assert [c.close for c in store.printed(old, H(15))] == [300.0] * 7 + [150.0, 150.0, 150.0]
    assert [(a.session, a.company) for a in store.applied(old, H(15))] == [(H(11), new)]
    with pytest.raises(nh.NotHeld, match=f"company {new} is part of company {old} from 2011-06-21"):
        store.candles(new, H(15))
    with pytest.raises(nh.NotHeld, match="is part of company"):
        store.applied(new, days[-1])

    # and a later action of the one company scales them all
    assert {c.close for c in store.candles(old, days[-1])} == {75.0}
    assert [(a.session, a.company) for a in store.applied(old, days[-1])] == [(H(11), new), (H(28), old)]
    assert {c.volume for c in store.candles(old, days[-1]) if c.day < H(11)} == {20000.0}


def test_a_joined_company_is_listed_from_the_first_day_of_any_of_its_files_under_the_symbol_of_its_last_candle(
    history,
):
    files_dir, days = history
    built_history(files_dir, days[-1])
    # as if the company had not traded since the link: its last candle is then in the file of the id taken in
    keep = lambda text: "".join(line for line in text.splitlines(keepends=True) if "LATENEW" not in line)  # noqa: E731
    store = nh.Store(resigned(files_dir / "store", "candles/10.csv", keep))

    assert store.companies(H(20))[10] == nh.Listing(10, "LATENEW", "EQ", H(0), H(14))
    assert [c.day for c in store.printed(10, H(20))] == [H(n) for n in (0, 1, 2, 3, 4, 9, 10, 11, 14)]


def test_the_sessions_and_the_index_are_those_up_to_the_date_and_a_holiday_knows_what_the_day_before_knew(history):
    files_dir, days = history
    store = built_history(files_dir, days[-1])

    assert store.sessions(H(0)) == [H(0)] and store.sessions(H(4)) == [H(n) for n in range(5)]
    assert store.sessions(H(6)) == store.sessions(H(4)) and store.sessions(H(7))[-1] == H(7)
    assert store.index(H(6)) == [
        (H(n), nh.IndexRow("S&P CNX Nifty", 5200.9, 5238.45, 5167.1, 5232.2)) for n in range(5)
    ]
    assert answers(store, H(6)) == answers(store, H(4))
    assert len(store.companies(H(0))) == 14 and len(store.companies(H(9))) == 15  # LATENEW comes with an id of its own
    assert len(store.companies(H(15))) == 14 and len(store.companies(H(31))) == 15  # joined; then FARINDS


def test_a_store_that_ends_on_a_holiday_answers_for_it_and_for_no_day_after(history):
    files_dir, days = history
    store = built_history(files_dir, H(27))  # a Sunday, after a Saturday

    assert store.last == H(27) and store.sessions(H(27))[-1] == H(25)
    assert answers(store, H(27)) == answers(store, H(26)) == answers(store, H(25))
    with pytest.raises(nh.NotHeld, match="2011-07-04 is outside the store, which holds 2011-06-06 to 2011-07-03"):
        store.companies(H(28))


def test_the_reader_refuses_a_date_outside_the_store_and_a_company_it_does_not_hold(history):
    files_dir, days = history
    store = built_history(files_dir, days[-1])

    for ask in (store.sessions, store.index, store.companies):
        for day in (days[0] - timedelta(days=1), days[-1] + timedelta(days=1)):
            with pytest.raises(nh.NotHeld, match="is outside the store, which holds 2011-06-06 to 2011-07-08"):
                ask(day)
    for ask in (store.candles, store.printed, store.applied, store.heir):
        with pytest.raises(nh.NotHeld, match="is outside the store"):
            ask(1, days[-1] + timedelta(days=1))
        with pytest.raises(nh.NotHeld, match="the store holds no company 17"):
            ask(17, days[-1])
        with pytest.raises(nh.NotHeld, match="the store holds no company 0"):
            ask(0, days[-1])
    assert store.candles(16, H(30)) == [] and 16 not in store.companies(H(30))  # FARINDS has not traded yet


def resigned(store_dir: Path, name: str, change) -> Path:
    """A store with one file changed and its manifest written again: what another builder might have made."""
    path = store_dir / name
    path.write_text(change(path.read_text()))
    nh.write_manifest(store_dir, nh.MadeFrom())
    return store_dir


def test_the_reader_reads_only_a_store_of_its_builders_version_whose_files_are_those_its_manifest_names(history):
    files_dir, days = history
    store_dir = files_dir / "store"
    name = built_history(files_dir, days[-1]).name
    assert name == sha((store_dir / "manifest.json").read_bytes())

    (store_dir / "candles" / "1.csv").write_text(
        (store_dir / "candles" / "1.csv").read_text().replace("100.00", "100.01")
    )
    store = nh.Store(store_dir)  # the candle files are read as they are asked for
    assert store.candles(9, days[-1])
    with pytest.raises(nh.Unreadable, match=r"candles/1.csv is not the file the store's manifest names: build again"):
        store.candles(1, days[-1])
    with pytest.raises(nh.Unreadable, match="is not the file the store's manifest names"):
        nh.Store(store_dir).companies(days[-1])

    built_history(files_dir, days[-1])
    (store_dir / "factors.csv").write_text((store_dir / "factors.csv").read_text().replace("1/5", "1/4"))
    with pytest.raises(nh.Unreadable, match=r"factors.csv is not the file the store's manifest names"):
        nh.Store(store_dir)

    built_history(files_dir, days[-1])
    manifest_path = store_dir / "manifest.json"
    whole = manifest_path.read_text()
    unnamed = json.loads(whole)
    del unnamed["files"]["links.csv"]  # a file beside the store's own, which its manifest does not name
    manifest_path.write_text(json.dumps(unnamed))
    with pytest.raises(nh.Unreadable, match=r"links.csv is not the file the store's manifest names"):
        nh.Store(store_dir)
    manifest_path.write_text(whole)
    assert nh.Store(store_dir).name == name
    manifest_path.write_text(manifest_path.read_text().replace('"builder": 3', '"builder": 2'))
    with pytest.raises(nh.Unreadable, match="was built by builder 2 and this reader reads 3: build again"):
        nh.Store(store_dir)
    manifest_path.write_text("{}")
    with pytest.raises(nh.Unreadable, match="is not a store's manifest"):
        nh.Store(store_dir)
    manifest_path.unlink()
    with pytest.raises(nh.Unreadable, match="is not a store's manifest"):
        nh.Store(store_dir)


@pytest.mark.parametrize(
    ("name", "old", "new", "said"),
    [
        ("factors.csv", ",ok,1/5,", ",fine,1/5,", "'fine' is no status of an action"),
        ("factors.csv", ",ok,1/5,", ",ok,0/5,", "a factor of company 1 on 2011-06-14 is not above zero"),
        ("factors.csv", ",ok,1/5,", ",ok,-1/5,", "is not above zero"),
        ("factors.csv", ",ok,1/5,", ",ok,1/0,", "'1/0' of company '1' does not read"),
        ("factors.csv", ",ok,1/5,", ",ok,a fifth,", "'a fifth' of company '1' does not read"),
        ("factors.csv", ",0.8,", ",0,", "a factor of company 8 on 2011-06-20 is not above zero"),
        ("factors.csv", ",0.960251046,", ",-0.96,", "a factor of company 13 on 2011-06-16 is not above zero"),
        ("factors.csv", ",0.8,", ",a fall,", "scheme is 'a fall'"),
        ("factors.csv", ",0.8,", ",nan,", "a factor of company 8 on 2011-06-20 is not above zero"),
        ("factors.csv", ",0.8,", ",inf,", "a factor of company 8 on 2011-06-20 is not above zero"),
        ("factors.csv", "2011-06-14,2011-06-14,1,", "14-06-2011,2011-06-14,1,", "'14-06-2011' is not a date"),
        ("factors.csv", "session,ex_date,", "day,ex_date,", "its columns are not session, ex_date, company"),
        ("links.csv", ",LATENEW,15", ",LATENEW,fifteen", "links.csv: a company's id does not read"),
        ("links.csv", "date,kind,", "day,kind,", "its columns are not date, kind, company, old, new, absorbed"),
        (
            "coverage.csv",
            "2011-06-06,session,kept,index",
            "2011-06-06,session,kept,found",
            "'found' is not what a file was",
        ),
        (
            "coverage.csv",
            "2011-06-07,session,kept,index\n",
            "",
            "index.csv and coverage.csv do not hold the same sessions",
        ),
        ("index.csv", ",5232.20,S&P CNX Nifty\n2011-06-07", ",high,S&P CNX Nifty\n2011-06-07", "close is 'high'"),
        ("index.csv", "2011-06-06,", "2011-06-05,", "index.csv and coverage.csv do not hold the same sessions"),
    ],
)
def test_a_table_of_the_store_that_does_not_read_is_refused_and_never_read_around(history, name, old, new, said):
    files_dir, days = history
    built_history(files_dir, days[-1])
    path = files_dir / "store" / name
    assert path.read_text().count(old) >= 1

    with pytest.raises(nh.Unreadable, match=said):
        nh.Store(resigned(files_dir / "store", name, lambda text: text.replace(old, new, 1)))


@pytest.mark.parametrize(
    ("old", "new", "said"),
    [
        ("2011-06-08,", "2011-06-07,", "candles/9.csv: 2011-06-07 is not after the row before it"),
        ("2011-06-08,", "2011-06-06,", "2011-06-06 is not after the row before it"),
        ("2011-06-08,", "8 June,", "'8 June' is not a date"),
        ("2011-06-08,1500.00", "2011-06-08,fifteen", "open is 'fifteen'"),
        ("date,open,", "day,open,", "its columns are not date, open, high, low, close, volume, symbol, series"),
    ],
)
def test_a_candle_file_that_does_not_read_is_refused_when_its_company_is_asked_for(history, old, new, said):
    files_dir, days = history
    built_history(files_dir, days[-1])
    store = nh.Store(resigned(files_dir / "store", "candles/9.csv", lambda text: text.replace(old, new, 1)))

    assert store.candles(1, days[-1])  # another company's file reads
    with pytest.raises(nh.Unreadable, match=said):
        store.candles(9, days[-1])


def test_two_candles_of_one_day_for_a_company_and_one_a_link_took_into_it_are_refused(history):
    files_dir, days = history
    built_history(files_dir, days[-1])
    # as if LATEOLD had traded on 2011-06-15, the first session of LATENEW under its own id
    extra = "2011-06-10,300.00,300.00,300.00,300.00,5000,LATEOLD,EQ\n"
    add = lambda text: text.replace(extra, extra + extra.replace("2011-06-10", "2011-06-15"))  # noqa: E731
    store = nh.Store(resigned(files_dir / "store", "candles/10.csv", add))

    assert len(store.candles(10, H(14))) == 6  # two companies still: each has its own candle of the day
    with pytest.raises(nh.Unreadable, match="company 10 and one a link took into it both hold a candle of 2011-06-15"):
        store.candles(10, H(15))


def test_a_link_that_takes_a_company_into_itself_is_refused(history):
    files_dir, days = history
    built_history(files_dir, days[-1])
    loop = lambda text: text + "2011-06-22,list,15,LATENEW,LATEOLD,10\n"  # noqa: E731
    store = nh.Store(resigned(files_dir / "store", "links.csv", loop))

    assert store.heir(15, H(15)) == 10
    with pytest.raises(nh.Unreadable, match="links.csv: company 1[05] is taken into itself"):
        store.heir(15, H(16))


def factor(status="ok", count=None, rights=None, scheme=None) -> nh.Factor:
    return nh.Factor(D(1), 7, "ACME", status, count, rights, scheme, 100.0, 200.0, D(0))


@pytest.mark.parametrize(
    ("row", "fall", "made"),
    [
        (factor(count=F(1, 5)), 10.0, (F(1, 5), 1.0, 1.0)),
        (factor(rights=0.96), 10.0, (1, 0.96, 1.0)),
        (factor(count=F(1, 2), rights=0.96, scheme=0.8), 10.0, (F(1, 2), 0.96, 0.8)),
        (factor(scheme=0.8), 10.0, (1, 1.0, 0.8)),
        (factor(scheme=0.8999999999), 10.0, (1, 1.0, 0.8999999999)),
        (factor(scheme=0.9), 10.0, None),  # 10% and no more: left in the price
        (factor(scheme=0.95), 10.0, None),
        (factor(scheme=0.95), 3.0, (1, 1.0, 0.95)),
        (factor(scheme=0.97), 3.0, None),
        (factor(scheme=0.975), 2.5, None),
        (factor(scheme=0.9749), 2.5, (1, 1.0, 0.9749)),
        (factor(scheme=0.9999), 0.0, (1, 1.0, 0.9999)),
        (factor(scheme=1.0), 0.0, None),
        (factor(scheme=1.1), 0.0, None),  # a rise: shares were cancelled, and the record does not say how many
        (factor(scheme=0.5), None, None),
        (factor(count=F(1, 2), scheme=0.95), 10.0, (F(1, 2), 1.0, 1.0)),  # the bonus, and the fall left in the price
        (factor(count=F(1, 2), scheme=1.2), 10.0, (F(1, 2), 1.0, 1.0)),
        (factor(rights=0.96, scheme=0.5), None, (1, 0.96, 1.0)),
        (factor(), 10.0, None),  # a rights issue at or above the close: established, and nothing to apply
        (factor("count_test", count=F(1, 2)), 10.0, None),
        (factor("conflict", rights=0.96, scheme=0.5), 10.0, None),
        (factor("no_face_value", count=F(1, 2)), 10.0, None),
        (factor("wording", scheme=0.5), 0.0, None),
    ],
)
def test_a_replay_applies_of_an_action_what_is_established_and_a_scheme_only_past_its_fall(row, fall, made):
    got = nh.applied(row, fall)
    assert (None if got is None else (got.count, got.rights, got.scheme)) == made
    if got is not None:
        assert (got.session, got.company) == (D(1), 7)
        assert got.price == float(got.count) * got.rights * got.scheme


def test_every_status_but_ok_applies_nothing_and_the_default_fall_is_the_decisions_ten_per_cent():
    for status in get_args(nh.ActionStatus):
        made = nh.applied(factor(status, count=F(1, 2), rights=0.9, scheme=0.5))
        assert (made is None) == (status != "ok")
    assert nh.SCHEME_FALL == 10.0 and nh.applied(factor(scheme=0.85)) == nh.applied(factor(scheme=0.85), 10.0)
    for bad in (-1.0, 100.0, 250.0):
        with pytest.raises(ValueError, match="a scheme fall is a percentage from 0 up to 100"):
            nh.applied(factor(scheme=0.5), bad)
        with pytest.raises(ValueError, match="a scheme fall is a percentage from 0 up to 100"):
            nh.Store(Path("no such store"), scheme_fall=bad)  # said before anything is read


# ── check: what the owner reads before trusting a store (step 8) ─────────────

MONDAY = date(2022, 1, 10)
KITE_HEAD = "instrument_token,tradingsymbol,exchange,segment,instrument_type\n"
KITE_LISTED = KITE_HEAD + "408065,INFY,NSE,NSE,EQ\n256265,NIFTY 50,NSE,INDICES,EQ\n"
# Seven sessions of a fortnight: a week, a Monday and a Friday, with three weekday holidays between those two.
FORTNIGHT = {MONDAY + timedelta(days=n): f"{18000 + 10 * n}.{5 * n:02d}" for n in (0, 1, 2, 3, 4, 7, 11)}
GAP = "a price file and no bundle"
INDEX_KITE_HEAD = "day,what,store_close,kite_close,difference,store_average,kite_average\n"
# a store of fewer sessions than the regime's average is taken over: the line says so, and nothing was read
NO_REGIME = "No session ends 200 closes, so the regime was read on none."


# What each list says of a store that holds one company, no action, no record and no link.
QUIET_LISTS = {
    "holiday-runs": "runs of 3 or more weekday holidays: 1",
    "factors": "0 actions established, each beside the move from its last close to its open: 0 with a count factor, "
    "0 with a rights factor and 0 with a scheme's ratio. Of the schemes a replay pays for 0, which fell more than "
    "10%, and leaves in the price 0 that fell less or not at all and 0 that rose",
    "unresolved": "0 actions of which nothing is applied. Of the 0 with no face value, 0 have the rights factor at "
    "a face value of Rs 1 and of Rs 10",
    "record-notes": "0 notes of records that made no action",
    "waiting": "0 records still waiting for a session when the store ends",
    "link-notes": "0 links. Notes of what they left open: 0",
    "no-isin": "0 symbols stopped trading before 2011-06-22, the first day the files carry an ISIN: 0 of a company "
    "that traded on from that day under another symbol, and 0 of one that did not",
    "first-sessions": "1 companies, each with its first session: 1 on the store's first session",
    "unexplained": "0 opens with no action that lie further from the last close than the widest daily band and a "
    "tick allow, 20% and Rs 0.05: 0 fell and 0 rose, 0 on the session after that close and 0 after a break. The "
    "Kite cache holds both candles for 0 of them, and in 0 its move is within the band: Kite has adjusted there "
    "what the store has no record of",
    "wordings": "0 wordings with a ratio or a pair of values that say nothing of a share's capital, in the bundles "
    "of 7 of the store's 7 sessions",
}


def every_file(directory: Path) -> dict[str, bytes]:
    return {str(p.relative_to(directory)): p.read_bytes() for p in sorted(directory.rglob("*")) if p.is_file()}


@pytest.fixture
def checked(command, archive, monkeypatch, tmp_path, capsys):
    """A store and a Kite cache made to order, and ``check`` over them: its status and the lines it printed.

    ``store(closes)`` builds one whose sessions are the days given, each with the NIFTY 50 at that
    close, and ``GAP`` for a day with a price file and no bundle. ``kite(closes)`` writes the cache
    as ``backtest warm`` does: the instrument list, and the candles of the index under its token.
    """
    cache = tmp_path / "kite"
    monkeypatch.setenv("CACHE_DIR", str(cache))

    def store(closes: dict[date, str], *options: str) -> None:
        for day, close in closes.items():
            prices = old_price_file(share("INFY", "INE009A01021"))
            serve_day(archive, command, day, prices, None if close == GAP else bundle(("Nifty 50", *[close] * 4)))
        assert nh.main(["fetch", "--from", min(closes).isoformat(), "--to", max(closes).isoformat()]) == 0
        assert nh.main(["build", *options]) == 0

    def kite(closes: dict[date, str] | None, listed: str | None = KITE_LISTED, candles: str | None = None) -> None:
        cache.mkdir(exist_ok=True)
        if listed is not None:
            (cache / "instruments-nse.csv").write_text(listed)
        if closes is not None:
            rows = [f"{day} 00:00:00+05:30,{close},{close},{close},{close},0\n" for day, close in closes.items()]
            candles = "date,open,high,low,close,volume\n" + "".join(rows)
        if candles is not None:
            (cache / "256265.csv").write_text(candles)

    def run() -> tuple[int, str]:
        """The status, and what was printed after the first line, which names the store that was read."""
        capsys.readouterr()
        status = nh.main(["check"])
        named, _, rest = capsys.readouterr().out.partition("\n")
        assert named.startswith(f"store    {sha((command / 'store' / nh.MANIFEST_FILE).read_bytes())}: 2022-01-")
        return status, rest

    return SimpleNamespace(files=command, cache=cache, store=store, kite=kite, run=run)


def report(files_dir: Path, name: str) -> str:
    return (files_dir / nh.CHECK_DIR / name).read_text()


def manifest_digest(files_dir: Path) -> str:
    return sha((files_dir / "store" / nh.MANIFEST_FILE).read_bytes())


def test_check_passes_a_store_whose_calendar_is_whole_and_whose_index_is_the_kite_caches(checked):
    checked.store(FORTNIGHT)
    # Kite's candles as a float is written, and one more on a day before the store's first and after its last
    theirs = {day: f"{float(close)!r}0000001" for day, close in FORTNIGHT.items()}
    checked.kite({date(2022, 1, 7): "17990.3", **theirs, date(2022, 1, 24): "18140.7"})
    before = every_file(checked.files / "store"), every_file(checked.cache)

    status, out = checked.run()

    assert status == 0
    lines = out.splitlines()
    assert lines[0] == (
        "passed   calendar: 12 days from 2022-01-10 to 2022-01-21: 7 sessions and 5 holidays. The NIFTY 50 has one "
        "row a session: 7 as Nifty 50. No day is missing or unreadable."
    )
    assert lines[1] == (
        "passed   index-kite: all 7 sessions from 2022-01-10 to 2022-01-21 are in the Kite cache with the same close "
        f"to the paisa, and the cache holds no candle of the index on another day of the store. {NO_REGIME}"
    )
    # a list has a count and no verdict, and does not move the status
    assert lines[2:12] == [f"to read  {name}: {said}." for name, said in QUIET_LISTS.items()]
    assert lines[12] == (
        f"2 checks: passed 2, differs 0, not run 0. Lists to read: 10. Each is in {checked.files / 'check'}"
    )
    assert len(lines) == 13 and "has not passed" not in out and "not made" not in out

    assert report(checked.files, "checks.csv").splitlines() == [
        "kind,name,outcome,found,said",
        f"store,{manifest_digest(checked.files)},,,2022-01-10 to 2022-01-21",
        f"check,calendar,passed,0,{lines[0][len('passed   calendar: ') : -1]}",
        f'check,index-kite,passed,0,"{lines[1][len("passed   index-kite: ") : -1]}"',
        *(
            f"list,{name},,{int(name in ('holiday-runs', 'first-sessions'))},{nh._cell(said)}"
            for name, said in QUIET_LISTS.items()
        ),
    ]
    assert report(checked.files, "holiday-runs.csv") == "first,last,weekdays\n2022-01-18,2022-01-20,3\n"
    assert report(checked.files, "first-sessions.csv") == "first,company,symbol,series\n2022-01-10,1,INFY,EQ\n"
    assert {name: report(checked.files, f"{name}.csv") for name in list(QUIET_LISTS)[1:7]} == {
        "factors": "session,symbol,company,last_session,last_close,open,move,count,rights,paid,scheme,applied,left,"
        "records\n",
        "unresolved": "session,symbol,company,status,last_session,last_close,open,move,count,offer,premium,"
        "at_face_1,at_face_10,records\n",
        "record-notes": "date,what,symbol,ex_date,purpose,other\n",
        "waiting": "ex_date,symbol,purpose,published,why\n",
        "link-notes": "date,what,symbol,other\n",
        "no-isin": "symbol,company,series,first,last,company_last\n",
    }
    assert report(checked.files, "unexplained.csv") == (
        "session,symbol,company,last_session,sessions_since,last_close,open,move,notes,kite_move\n"
    )
    assert report(checked.files, "wordings.csv") == "first_in,symbol,ex_date,purpose\n"
    assert len(list((checked.files / "check").iterdir())) == 13  # checks.csv, and a file for each check and list
    assert report(checked.files, "index-kite.csv") == INDEX_KITE_HEAD
    assert report(checked.files, "calendar.csv") == "day,what,found\n"
    # it reads the store and the cache, and writes into neither
    assert (every_file(checked.files / "store"), every_file(checked.cache)) == before
    assert sorted(p.name for p in checked.files.iterdir() if p.is_dir()) == ["bundles", "check", "prices", "store"]


# a share that goes by the name, and an index of that name on another exchange
NOT_LISTED = KITE_HEAD + "408065,INFY,NSE,NSE,EQ\n256265,NIFTY 50,NSE,NSE,EQ\n256265,NIFTY 50,BSE,INDICES,EQ\n"


@pytest.mark.parametrize(
    ("listed", "candles", "why"),
    [
        (None, None, "the Kite cache holds no instrument list: {cache}/instruments-nse.csv is not there"),
        ("a,b\n1,2\n", None, "{cache}/instruments-nse.csv does not read as an instrument list (KeyError: "),
        (NOT_LISTED, None, "{cache}/instruments-nse.csv names no index called NIFTY 50"),
        (KITE_LISTED, None, "the Kite cache holds no candle of the NIFTY 50: {cache}/256265.csv is not there"),
        (KITE_LISTED, "date,open,high,low,close,volume\n", "{cache}/256265.csv holds no candle"),
        (KITE_LISTED, "date,close\nnot a day,1\n", "{cache}/256265.csv does not read as candles (ValueError: "),
        (KITE_LISTED, "date,close\n2022-01-10,nan\n", "{cache}/256265.csv holds a close that is no number"),
    ],
    ids=[
        "no cache",
        "a list that does not read",
        "no index in the list",
        "no candle file",
        "no candle",
        "unread",
        "nan",
    ],
)
def test_a_kite_cache_that_cannot_be_compared_with_is_never_a_check_that_passed(checked, listed, candles, why):
    """ADR-039, step 8: what could not be checked is said as not run, and the command does not end well."""
    checked.store(FORTNIGHT)
    if listed is not None or candles is not None:
        checked.kite(None, listed, candles)

    status, out = checked.run()

    assert status == 1
    lines = out.splitlines()
    assert lines[0].startswith("passed   calendar: ")  # the store's own check needs nothing of Kite, and stands
    assert lines[1].startswith("not run  index-kite: " + why.format(cache=checked.cache))
    assert lines[1].endswith(". Nothing was compared.") and "passed   index-kite" not in out
    assert lines[-2].startswith("2 checks: passed 1, differs 0, not run 1. Lists to read: 10.")
    assert lines[-1] == "A check that was not run has not passed: what it compares with is missing."
    assert len(lines) == 14  # the lists are made all the same: none of them needs the cache
    assert report(checked.files, "checks.csv").splitlines()[3].startswith("check,index-kite,not_run,0,")
    assert not checked.cache.exists() or sorted(p.name for p in checked.cache.iterdir()) == sorted(
        name for name, body in (("instruments-nse.csv", listed), ("256265.csv", candles)) if body is not None
    )


@pytest.mark.parametrize(
    ("held", "left_out", "compared"),
    [
        (slice(3, None), "3, 2022-01-10 to 2022-01-12", "4, 2022-01-13 to 2022-01-21"),
        (slice(0, 6), "1, 2022-01-21", "6, 2022-01-10 to 2022-01-17"),
        (slice(2, 4), "5, 2022-01-10 to 2022-01-21", "2, 2022-01-12 to 2022-01-13"),
    ],
    ids=["the first sessions", "the last session", "both ends"],
)
def test_a_cache_that_holds_a_part_of_the_range_has_not_passed_however_well_that_part_agrees(
    checked, held, left_out, compared
):
    checked.store(FORTNIGHT)
    kept = dict(list(FORTNIGHT.items())[held])
    checked.kite(kept)

    status, out = checked.run()

    assert status == 1
    assert out.splitlines()[1] == (
        f"not run  index-kite: not in full. Sessions of the store that the cache's NIFTY 50, {min(kept)} to "
        f"{max(kept)}, does not reach, and so not compared: {left_out}. Sessions compared, all of which agree: "
        f"{compared}. {NO_REGIME}"
    )
    assert "2 checks: passed 1, differs 0, not run 1." in out and "has not passed" in out
    assert report(checked.files, "index-kite.csv") == INDEX_KITE_HEAD


@pytest.mark.parametrize("days", [(-20, -10), (20, 30)], ids=["before the store", "after it"])
def test_a_cache_with_no_day_of_the_store_compares_nothing_and_has_not_passed(checked, days):
    checked.store(FORTNIGHT)
    theirs = {MONDAY + timedelta(days=n): "17000.5" for n in range(*days)}
    checked.kite(theirs)

    status, out = checked.run()

    assert status == 1
    assert out.splitlines()[1] == (
        f"not run  index-kite: the Kite cache holds the NIFTY 50 from {min(theirs)} to {max(theirs)} and the store "
        "holds 2022-01-10 to 2022-01-21: no day is in both, and nothing was compared."
    )
    assert "passed   index-kite" not in out and "2 checks: passed 1, differs 0, not run 1." in out


def test_check_lists_a_session_one_of_the_two_lacks_and_a_close_that_differs_at_the_paisa(checked, monkeypatch):
    monkeypatch.setattr(nh, "REGIME_SESSIONS", 3)  # a regime could be read, were the two calendars one
    checked.store(FORTNIGHT)
    theirs = dict(FORTNIGHT)
    theirs[MONDAY + timedelta(days=1)] = "18010.10"  # five paise above the store's 18010.05
    theirs[MONDAY + timedelta(days=3)] = "18030.149"  # the same to the paisa
    theirs[MONDAY + timedelta(days=4)] = "18040.19"  # a paisa below
    del theirs[MONDAY + timedelta(days=2)]  # a session the cache has no candle of
    theirs[MONDAY + timedelta(days=9)] = "18090.45"  # a candle on a day the store calls a holiday
    checked.kite(dict(sorted(theirs.items())))

    status, out = checked.run()

    assert status == 1
    assert out.splitlines()[1] == (
        "differs  index-kite: of 7 sessions from 2022-01-10 to 2022-01-21: 1 not in the Kite cache, 1 of its candles "
        "on a day that is no session, 0 closes further apart than the 0.06 allowed and 2 within it, by 0.05 at most. "
        "The regime was not compared: the two calendars differ."
    )
    assert "2 checks: passed 1, differs 1, not run 0." in out and "has not passed" not in out
    assert report(checked.files, "index-kite.csv").splitlines() == [
        INDEX_KITE_HEAD.strip(),
        "2022-01-11,close_allowed,18010.05,18010.1,0.05,,",
        "2022-01-12,store_only,18020.1,,,,",
        "2022-01-14,close_allowed,18040.2,18040.19,-0.01,,",
        "2022-01-19,kite_only,,18090.45,,,",
    ]
    assert report(checked.files, "checks.csv").splitlines()[3].startswith("check,index-kite,differs,4,")


def test_a_difference_in_the_part_compared_is_said_with_the_sessions_that_were_not(checked):
    checked.store(FORTNIGHT)
    theirs = dict(list(FORTNIGHT.items())[2:])
    del theirs[MONDAY + timedelta(days=7)]
    checked.kite(theirs)

    status, out = checked.run()

    assert status == 1
    assert out.splitlines()[1] == (
        "differs  index-kite: of 5 sessions from 2022-01-12 to 2022-01-21: 1 not in the Kite cache, 0 of its candles "
        "on a day that is no session, 0 closes further apart than the 0.06 allowed and 0 within it. The regime was "
        "not compared: the two calendars differ. Sessions of the store that the cache's NIFTY 50, 2022-01-12 to "
        "2022-01-21, does not reach, and so not compared: 2, 2022-01-10 to 2022-01-11."
    )


def test_a_close_within_six_paise_of_kites_passes_and_is_listed_all_the_same(checked):
    """ADR-039, as amended on 2026-12-28: the owner allows six paise, and what is allowed is still listed."""
    checked.store(FORTNIGHT)
    theirs = dict(FORTNIGHT)
    theirs[MONDAY + timedelta(days=1)] = "18010.11"  # six paise above the store's 18010.05
    theirs[MONDAY + timedelta(days=3)] = "18030.09"  # six below its 18030.15
    theirs[MONDAY + timedelta(days=4)] = "18040.19"  # a paisa below
    checked.kite(theirs)

    status, out = checked.run()

    assert status == 0
    assert out.splitlines()[1] == (
        "passed   index-kite: all 7 sessions from 2022-01-10 to 2022-01-21 are in the Kite cache, and the cache holds "
        "no candle of the index on another day of the store. 3 closes differ, by 0.06 at most, which the 0.06 "
        f"allowed covers: each is listed. {NO_REGIME}"
    )
    assert "2 checks: passed 2, differs 0, not run 0." in out and "has not passed" not in out
    assert report(checked.files, "index-kite.csv").splitlines() == [
        INDEX_KITE_HEAD.strip(),
        "2022-01-11,close_allowed,18010.05,18010.11,0.06,,",
        "2022-01-13,close_allowed,18030.15,18030.09,-0.06,,",
        "2022-01-14,close_allowed,18040.2,18040.19,-0.01,,",
    ]
    assert report(checked.files, "checks.csv").splitlines()[3].startswith("check,index-kite,passed,3,")


@pytest.mark.parametrize(("close", "apart"), [("18010.12", "0.07"), ("18009.98", "-0.07")], ids=["above", "below"])
def test_a_close_seven_paise_from_kites_differs_beside_one_that_is_allowed(checked, close, apart):
    checked.store(FORTNIGHT)
    checked.kite({**FORTNIGHT, MONDAY + timedelta(days=1): close, MONDAY + timedelta(days=4): "18040.14"})

    status, out = checked.run()

    assert status == 1
    assert out.splitlines()[1] == (
        "differs  index-kite: of 7 sessions from 2022-01-10 to 2022-01-21: 0 not in the Kite cache, 0 of its candles "
        "on a day that is no session, 1 closes further apart than the 0.06 allowed and 1 within it, by 0.07 at most, "
        "and on 0 of the 0 sessions that end 200 closes the close is above their average in one and not in the other."
    )
    assert report(checked.files, "index-kite.csv").splitlines() == [
        INDEX_KITE_HEAD.strip(),
        f"2022-01-11,close,18010.05,{close},{apart},,",
        "2022-01-14,close_allowed,18040.2,18040.14,-0.06,,",
    ]
    assert report(checked.files, "checks.csv").splitlines()[3].startswith("check,index-kite,differs,2,")


def test_a_part_of_the_range_with_only_allowed_differences_is_not_run_and_lists_them(checked):
    checked.store(FORTNIGHT)
    kept = dict(list(FORTNIGHT.items())[3:])
    checked.kite({**kept, MONDAY + timedelta(days=4): "18040.15"})

    status, out = checked.run()

    assert status == 1
    assert out.splitlines()[1] == (
        "not run  index-kite: not in full. Sessions of the store that the cache's NIFTY 50, 2022-01-13 to 2022-01-21, "
        "does not reach, and so not compared: 3, 2022-01-10 to 2022-01-12. Sessions compared, none further apart "
        "than the 0.06 allowed: 4, 2022-01-13 to 2022-01-21. 1 closes differ, by 0.05 at most, which the 0.06 "
        f"allowed covers: each is listed. {NO_REGIME}"
    )
    assert "2 checks: passed 1, differs 0, not run 1." in out and "has not passed" in out
    assert report(checked.files, "index-kite.csv").splitlines()[1:] == [
        "2022-01-14,close_allowed,18040.2,18040.15,-0.05,,"
    ]
    assert report(checked.files, "checks.csv").splitlines()[3].startswith("check,index-kite,not_run,1,")


def over_the_fortnight(*closes: str) -> dict[date, str]:
    return dict(zip(FORTNIGHT, closes, strict=True))


RISING = ("100.50", "100.60", "100.70", "100.80")  # each above the average of the three closes that end with it


@pytest.mark.parametrize(
    ("ours", "kites", "listed", "within", "by"),
    [
        (
            # Tuesday is six paise up in Kite's, and Wednesday, the same in both, is on its average there
            ("100.00", "100.00", "100.03", *RISING),
            ("100.00", "100.06", "100.03", *RISING[:3], "100.81"),
            [
                "2022-01-11,close_allowed,100,100.06,0.06,,",
                "2022-01-12,regime,100.03,100.03,0,100.0100,100.0300",
                "2022-01-21,close_allowed,100.8,100.81,0.01,,",  # a later close, after the regime's row
            ],
            2,
            "0.06",
        ),
        (
            # the store's close is on its average, to the paisa: above it in Kite's alone, five paise lower before
            ("18000.00", "18000.12", "18000.06", *RISING),
            ("17999.95", "18000.12", "18000.06", *RISING),
            [
                "2022-01-10,close_allowed,18000,17999.95,-0.05,,",
                "2022-01-12,regime,18000.06,18000.06,0,18000.0600,18000.0433",
            ],
            1,
            "0.05",
        ),
        (
            # the day's own close is the one that differs: listed as a close, and then as a regime
            ("100.00", "100.00", "100.02", *RISING),
            ("100.00", "100.00", "100.00", *RISING),
            ["2022-01-12,close_allowed,100.02,100,-0.02,,", "2022-01-12,regime,100.02,100,-0.02,100.0067,100.0000"],
            1,
            "0.02",
        ),
    ],
    ids=["a day whose own close agrees", "a close on its average", "the day's own close"],
)
def test_a_regime_that_reads_otherwise_fails_the_check_within_the_six_paise(
    checked, monkeypatch, ours, kites, listed, within, by
):
    """ADR-039, as amended: no close is further apart than is allowed, and the check differs all the same."""
    monkeypatch.setattr(nh, "REGIME_SESSIONS", 3)
    checked.store(over_the_fortnight(*ours))
    checked.kite(over_the_fortnight(*kites))

    status, out = checked.run()

    assert status == 1
    assert out.splitlines()[1] == (
        "differs  index-kite: of 7 sessions from 2022-01-10 to 2022-01-21: 0 not in the Kite cache, 0 of its candles "
        f"on a day that is no session, 0 closes further apart than the 0.06 allowed and {within} within it, by {by} "
        "at most, and on 1 of the 5 sessions that end 3 closes the close is above their average in one and not in "
        "the other."
    )
    assert report(checked.files, "index-kite.csv").splitlines() == [INDEX_KITE_HEAD.strip(), *listed]
    assert "2 checks: passed 1, differs 1, not run 0." in out


def test_a_regime_that_reads_the_same_passes_with_the_sessions_it_was_read_on(checked, monkeypatch):
    monkeypatch.setattr(nh, "REGIME_SESSIONS", 3)
    checked.store(over_the_fortnight("100.00", "100.00", "100.03", *RISING))
    checked.kite(over_the_fortnight("100.00", "100.01", "100.03", *RISING))  # a paisa up, and Wednesday still above

    status, out = checked.run()

    assert status == 0
    assert out.splitlines()[1] == (
        "passed   index-kite: all 7 sessions from 2022-01-10 to 2022-01-21 are in the Kite cache, and the cache holds "
        "no candle of the index on another day of the store. 1 closes differ, by 0.01 at most, which the 0.06 "
        "allowed covers: each is listed. On each of the 5 sessions that end 3 closes, the close is above their "
        "average in both or in neither."
    )
    assert report(checked.files, "index-kite.csv").splitlines()[1:] == ["2022-01-11,close_allowed,100,100.01,0.01,,"]


@pytest.mark.parametrize("sessions", [199, 200], ids=["a session short of the average", "the first with one"])
def test_the_regime_is_read_from_the_two_hundredth_session_on(checked, sessions):
    """The period as the strategy has it: 34 closes six paise up move Kite's average past a close a paisa up."""
    weekdays = [day for n in range(300) if (day := MONDAY + timedelta(days=n)).weekday() < 5][:sessions]
    ours = {**dict.fromkeys(weekdays, "18000.00"), weekdays[-1]: "18000.01"}
    checked.store(ours)
    checked.kite({**ours, **dict.fromkeys(weekdays[1:35], "18000.06")})

    status, out = checked.run()

    line = out.splitlines()[1]
    rows = report(checked.files, "index-kite.csv").splitlines()[1:]
    assert [row.split(",")[1] for row in rows[:34]] == ["close_allowed"] * 34
    if sessions < nh.REGIME_SESSIONS:
        assert status == 0 and len(rows) == 34
        assert line.startswith("passed   index-kite: all 199 sessions from 2022-01-10 to ")
        assert line.endswith(
            f"34 closes differ, by 0.06 at most, which the 0.06 allowed covers: each is listed. {NO_REGIME}"
        )
    else:
        assert status == 1 and len(rows) == 35
        assert line.startswith("differs  index-kite: of 200 sessions from 2022-01-10 to ")
        assert line.endswith(
            "0 closes further apart than the 0.06 allowed and 34 within it, by 0.06 at most, and on 1 of the 1 "
            "sessions that end 200 closes the close is above their average in one and not in the other."
        )
        assert rows[34].startswith(f"{weekdays[-1]},regime,18000.01,18000.01,0,18000.000")


def test_the_regime_the_check_reads_is_the_strategys_rule_over_the_strategys_period():
    """ADR-039, as amended: the module imports nothing of a run, so its copy of the rule is held to it here."""
    import pandas as pd

    from stocks_on_the_move.indicators import Snapshot
    from stocks_on_the_move.params import StrategyParams
    from stocks_on_the_move.rules import regime

    params = StrategyParams()
    assert params.regime_ma_period == nh.REGIME_SESSIONS and nh.INDEX_TOLERANCE_PAISE == 6

    def the_strategys(closes: list[float]) -> bool:
        frame = pd.DataFrame({"open": closes, "high": closes, "low": closes, "close": closes, "volume": 0})
        return regime(Snapshot.from_candles("NIFTY 50", 256265, frame, params), params).bull

    level = [18000.5] * 199
    for closes, bull in (
        ([*level, 18000.5], False),  # on its average is not above it
        ([*level, 18000.75], True),
        ([*level, 18000.25], False),
        ([30000.0] * 50 + [*level, 18000.75], True),  # only the last two hundred are in the average
        ([10000.0] * 50 + [*level, 18000.25], False),
    ):
        paise = [round(close * 100) for close in closes]
        assert nh.regime_reads(paise, nh.REGIME_SESSIONS)[-1][0] is bull
        assert the_strategys(closes) is bull
    assert nh.regime_reads([100, 103], 3) == []  # fewer closes than the average is taken over
    assert nh.regime_reads([100, 100, 103, 400], 3) == [(True, 1.01), (True, 2.01)]


def test_a_store_built_over_a_day_that_is_neither_a_session_nor_a_holiday_does_not_pass_its_calendar(checked):
    wednesday = MONDAY + timedelta(days=2)
    checked.store({**FORTNIGHT, wednesday: GAP}, "--allow-gaps")
    checked.kite(FORTNIGHT)  # Kite has a candle of the day the store lacks a bundle for

    status, out = checked.run()

    assert status == 1
    lines = out.splitlines()
    assert lines[0] == (
        "differs  calendar: 12 days from 2022-01-10 to 2022-01-21: 6 sessions and 5 holidays. The NIFTY 50 has one "
        "row a session: 6 as Nifty 50. Days that are neither a session nor a holiday, or that name the index "
        "otherwise: 1."
    )
    assert report(checked.files, "calendar.csv").splitlines() == [
        "day,what,found",
        '2022-01-12,missing,"price kept, bundle absent"',
    ]
    assert lines[1].startswith("differs  index-kite: of 6 sessions from 2022-01-10 to 2022-01-21: 0 not in the Kite")
    assert report(checked.files, "index-kite.csv").splitlines()[1:] == ["2022-01-12,kite_only,,18020.1,,,"]
    assert "2 checks: passed 0, differs 2, not run 0." in out


def test_a_day_with_no_row_and_the_index_under_another_name_are_found_in_a_store_another_builder_made(checked):
    checked.store(FORTNIGHT)
    checked.kite(FORTNIGHT)
    store_dir = checked.files / "store"

    def lines(change):
        return lambda text: "".join(change(line) for line in text.splitlines(keepends=True))

    resigned(store_dir, nh.COVERAGE_FILE, lines(lambda line: "" if line.startswith("2022-01-19,") else line))
    other = lines(lambda line: line.replace("Nifty 50", "Nifty 50 TR") if line.startswith("2022-01-14,") else line)
    resigned(store_dir, nh.INDEX_FILE, other)

    status, out = checked.run()

    assert status == 1
    assert out.splitlines()[0] == (
        "differs  calendar: 11 days from 2022-01-10 to 2022-01-21: 7 sessions and 4 holidays. The NIFTY 50 has one "
        "row a session: 6 as Nifty 50, 1 as Nifty 50 TR. Days that are neither a session nor a holiday, or that name "
        "the index otherwise: 2."
    )
    assert report(checked.files, "calendar.csv").splitlines() == [
        "day,what,found",
        "2022-01-14,index_name,Nifty 50 TR",
        "2022-01-19,no_row,",
    ]
    assert out.splitlines()[1].startswith("passed   index-kite: all 7 sessions")  # the closes are as they were


def test_holiday_runs_count_weekdays_across_a_weekend_and_end_at_a_session_or_a_gap(checked):
    start = date(2022, 1, 3)  # a Monday
    sessions = {
        **dict.fromkeys(
            (0, 1, 2, 3), "18000.5"
        ),  # Monday to Thursday; then Friday, the weekend, Monday and Tuesday off
        9: "18000.5",  # Wednesday; then Thursday and Friday off
        12: "18000.5",  # a session on a Saturday ends that run of two
        15: "18000.5",  # Tuesday, after a Monday off; then Wednesday and Thursday off
        18: GAP,  # a Friday that is neither a session nor a holiday ends that run of two, and Monday is off
        22: "18000.5",  # Tuesday; then the store ends on Wednesday, Thursday and Friday off
    }
    checked.store({start + timedelta(days=n): close for n, close in sessions.items()}, "--allow-gaps")
    # the fetch that reaches the last three days, which hold no file
    assert nh.main(["fetch", "--from", start.isoformat(), "--to", "2022-01-28"]) == 0
    assert nh.main(["build", "--allow-gaps"]) == 0

    _, out = checked.run()

    assert "to read  holiday-runs: runs of 3 or more weekday holidays: 2." in out
    assert report(checked.files, "holiday-runs.csv").splitlines() == [
        "first,last,weekdays",
        "2022-01-07,2022-01-11,3",  # Friday, Monday and Tuesday: the weekend between neither adds nor ends
        "2022-01-26,2022-01-28,3",  # the run the store ends in
    ]


def test_check_says_so_and_writes_nothing_where_there_is_no_store(command, caplog):
    command.mkdir()  # files were fetched here, and no store was built of them
    with caplog.at_level("ERROR"):
        assert nh.main(["check"]) == 1
    assert "manifest.json is not a store's manifest" in caplog.text and not (command / nh.CHECK_DIR).exists()


# ── check: the lists of the store's own tables (step 8) ──────────────────────


def lists_of(files_dir: Path) -> dict[str, nh.ToRead]:
    """The lists ``check`` makes of a store, by name. They need no Kite cache, and this one is not there."""
    return {one.name: one for one in nh.check(files_dir, files_dir / "no-kite-cache").lists}


def test_check_lists_every_established_action_beside_the_move_from_its_last_close_to_its_open(history):
    """ADR-039, Validation: every factor beside the move it explains. What is left of the move is the market's."""
    files_dir, days = history
    built_history(files_dir, days[-1])

    listed = lists_of(files_dir)["factors"]

    assert listed.said == (
        "11 actions established, each beside the move from its last close to its open: 6 with a count factor, "
        "1 with a rights factor and 4 with a scheme's ratio. Of the schemes a replay pays for 1, which fell more "
        "than 10%, and leaves in the price 2 that fell less or not at all and 1 that rose"
    )
    assert listed.columns == (
        "session",
        "symbol",
        "company",
        "last_session",
        "last_close",
        "open",
        "move",
        "count",
        "rights",
        "paid",
        "scheme",
        "applied",
        "left",
        "records",
    )
    # session, symbol, company, last session and its close, open, move; count, rights, paid, scheme; applied, left
    assert [row[:-1] for row in listed.rows] == [
        ("2011-06-14", "ACME", "1", "2011-06-13", "100", "20", "0.2", "1/5", "", "", "", "0.2", "1"),
        # a rights issue at Rs 162: the open fell 5%, the factor explains 4%, and the rest is the market's
        ("2011-06-16", "UGROCAP", "13", "2011-06-15", "200", "190", "0.95", "", "0.960251046", "162", "", "0.960251046")
        + ("0.989325",),
        ("2011-06-17", "LATENEW", "15", "2011-06-16", "300", "150", "0.5", "1/2", "", "", "", "0.5", "1"),
        # a scheme that fell 20% is paid for, and nothing of its move is left: the ratio is read from that open
        ("2011-06-20", "GAMMA", "8", "2011-06-17", "50", "40", "0.8", "", "", "", "0.8", "0.8", "1"),
        # one that fell 5%, one that fell 10% and no more, and one that rose: nothing is applied, and all is left
        ("2011-06-21", "DELTA", "4", "2011-06-20", "100", "95", "0.95", "", "", "", "0.95", "1", "0.95"),
        ("2011-06-23", "EPSILON", "5", "2011-06-22", "100", "90", "0.9", "", "", "", "0.9", "1", "0.9"),
        ("2011-06-24", "ZETA", "14", "2011-06-23", "100", "110", "1.1", "", "", "", "1.1", "1", "1.1"),
        ("2011-06-29", "ACME", "1", "2011-06-28", "21", "10.5", "0.5", "1/2", "", "", "", "0.5", "1"),
        # away on its ex-date: the move is over the five days to its last session, and the open was 101 for 100
        ("2011-06-29", "BETA", "3", "2011-06-24", "200", "101", "0.505", "1/2", "", "", "", "0.5", "1.01"),
        ("2011-06-30", "NEWCO", "11", "2011-06-29", "60", "30", "0.5", "1/2", "", "", "", "0.5", "1"),
        ("2011-07-04", "LATENEW", "10", "2011-07-01", "150", "75", "0.5", "1/2", "", "", "", "0.5", "1"),
    ]
    assert [row[-1] for row in listed.rows][:2] == [
        "2011-06-14 FV SPLT FRM RS 10 TO RS 2 (2011-06-09)",
        "2011-06-16 RIGHTS 50:189 @PRM RS152 (2011-06-13)",
    ]
    # the action that failed its test is in the other list, and in this one not at all
    (failed,) = lists_of(files_dir)["unresolved"].rows
    assert failed == (
        "2011-06-15",
        "ETA",
        "6",
        "count_test",
        "2011-06-14",
        "80",
        "80",
        "1",
        "1/2",
        "",
        "",
        "",
        "",
        "2011-06-15 BONUS 1:1 (2011-06-13)",
    )


CUT_SHORT = "RIGHTS 13:10 @ PREM RS 45"  # NSE's 25 characters, ending in the premium: digits may be missing


def serve_unsettled(archive: FakeArchive, files_dir: Path, faces: dict[str, str] | None) -> list[date]:
    """Four days of March 2022 on whose third eight actions take effect, none with a face value unless given."""
    d = [date(2022, 3, 1) + timedelta(days=n) for n in range(4)]
    flat = [
        priced("CHEAP", 12, 12, "INE444D01013"),
        priced("CUT", 500, 500, "INE555E01011"),
        priced("ETA", 80, 80, "INE777G01016"),
        priced("INFY", 1500, 1500, "INE009A01021"),
        priced("MIX", 60, 60, "INE666F01018"),
        priced("TWICE", 70, 70, THIRD),
        priced("TWO", 40, 40, OTHER),
    ]
    before = [*flat, priced("SPLITR", 100, 100, ACME), priced("UGROCAP", 200, 200, "INE583D01011")]
    after = [*flat, priced("SPLITR", 50, 50, ACME_SPLIT), priced("UGROCAP", 190, 192, "INE583D01011")]
    records = record_file(
        ("UGROCAP", d[2], UGRO),  # Rs 152 above a face value no bundle gives
        ("CHEAP", d[2], "RIGHTS 1:1 @ PREM RS 5"),  # at Rs 10 of face value it is offered above the market
        ("ETA", d[2], "BONUS 1:1"),  # the open does not show it
        ("TWO", d[2], "BONUS 1:1"),
        ("TWO", d[2], "BONUS 1:2"),
        ("TWICE", d[2], "RIGHTS 1:4 @ PREM RS 20"),  # two offers that differ
        ("TWICE", d[2], "RIGHTS 1:5 @ PREM RS 20"),
        ("MIX", d[2], "BONUS 1:1"),  # a bonus the open does not show, beside a rights issue with its premium
        ("MIX", d[2], "RIGHTS 1:4 @ PREM RS 20"),
        ("CUT", d[2], CUT_SHORT),
        ("SPLITR", d[2], "FV SPLIT RS.10 TO RS.5"),  # a split and a rights issue on one session
        ("SPLITR", d[2], "RIGHTS 1:4 @ PREM RS 20"),
    )
    days = serve_market(archive, files_dir, d[0], (before, records, faces), (before, "", None), (after, "", None))
    return [*days, d[3]]


def test_check_lists_every_action_of_which_nothing_is_applied_and_a_rights_issue_at_a_face_value_of_1_and_of_10(
    tmp_path, archive, sleeps
):
    """ADR-039, "Adjustments need a record": so that the owner sees which of them matter."""
    days = serve_unsettled(archive, tmp_path, None)
    run(tmp_path, archive, sleeps, days[0], days[-1])
    assert nh.build(tmp_path, days[0], days[-1], funds_before_isin=FUNDS).written

    listed = lists_of(tmp_path)["unresolved"]

    assert listed.said == (
        "8 actions of which nothing is applied: 3 no_face_value, 2 conflict, 2 count_test, 1 premium_cut. "
        "Of the 3 with no face value, 3 have the rights factor at a face value of Rs 1 and of Rs 10"
    )
    assert listed.columns[3:13] == (
        "status",
        "last_session",
        "last_close",
        "open",
        "move",
        "count",
        "offer",
        "premium",
        "at_face_1",
        "at_face_10",
    )
    # symbol, status; last close, open, move; the count the records gave; the offer, its premium, and the two factors
    assert [(row[1], *row[3:4], *row[5:13]) for row in listed.rows] == [
        # 1 for 1 at Rs 5 and the face value, on a close of 12: at Rs 6 a factor, at Rs 15 an offer above the market
        ("CHEAP", "no_face_value", "12", "12", "1", "", "1:1", "5", "0.75", "none"),
        ("CUT", "premium_cut", "500", "500", "1", "", "13:10", "", "", ""),  # the premium is not taken, nor shown
        ("ETA", "count_test", "80", "80", "1", "1/2", "", "", "", ""),
        # the two factors are for an action that waits for its face value alone: this one failed at the open
        ("MIX", "count_test", "60", "60", "1", "1/2", "1:4", "", "", ""),
        # the price paid is set against the last close on the new count, 50: 221 over 250, and 230 over 250
        ("SPLITR", "no_face_value", "100", "50", "0.5", "1/2", "1:4", "20", "0.884", "0.92"),
        ("TWICE", "conflict", "70", "70", "1", "", "", "", "", ""),  # two offers: neither is shown as the offer
        ("TWO", "conflict", "40", "40", "1", "", "", "", "", ""),
        ("UGROCAP", "no_face_value", "200", "190", "0.95", "", "50:189", "152", "0.9508368201", "0.960251046"),
    ]
    assert listed.rows[4][-1] == (
        "2022-03-03 FV SPLIT RS.10 TO RS.5 (2022-03-01) | 2022-03-03 RIGHTS 1:4 @ PREM RS 20 (2022-03-01)"
    )
    assert lists_of(tmp_path)["factors"].rows == ()  # none of the eight is established

    # with the face value a bundle gives, Rs 10, the builder establishes the factor that the list gave for Rs 10
    other = tmp_path / "with-a-face-value"
    serve_unsettled(archive, other, {"UGROCAP": "10.00", "CHEAP": "1.00"})
    run(other, archive, sleeps, days[0], days[-1])
    assert nh.build(other, days[0], days[-1], funds_before_isin=FUNDS).written
    established = {row[1]: row[8:10] for row in lists_of(other)["factors"].rows}
    assert established == {"CHEAP": ("0.75", "6"), "UGROCAP": ("0.960251046", "162")}
    assert [row[1] for row in lists_of(other)["unresolved"].rows] == ["CUT", "ETA", "MIX", "SPLITR", "TWICE", "TWO"]


def test_an_offer_at_or_above_the_last_close_on_the_new_count_gives_no_factor():
    assert nh.rights_at(50, 189, 162.0, 200.0) == pytest.approx(0.960251046, abs=5e-10)
    assert nh.rights_at(1, 4, 30.0, 50.0) == pytest.approx(0.92)
    assert nh.rights_at(1, 1, 12.0, 12.0) is None and nh.rights_at(1, 1, 15.0, 12.0) is None
    assert nh.rights_at(1, 1, 11.99, 12.0) == pytest.approx(23.99 / 24)


def test_the_records_of_an_action_are_read_back_from_its_row_and_the_owners_price_paid_is_none_of_them():
    row = nh.Factor(
        date(2022, 3, 5),
        7,
        "ACME",
        "count_test",
        None,
        None,
        None,
        100.0,
        200.0,
        date(2022, 3, 4),
        None,
        "2022-03-05 RIGHTS 13:10 @ PREM  RS 45 (2022-03-02) | 2022-03-05 PRICE PAID 162 (owner) | "
        "2022-03-05 RIGHTS 13:10 @ PREM RS 45 (owner) | 2022-03-04 BONUS (1:1) | X (2022-03-01 record date)",
    )

    printed, owned_, dated = nh.read_from(row)

    assert (printed.published, printed.ex, printed.owner, printed.by_record_date) == (
        date(2022, 3, 2),
        date(2022, 3, 5),
        False,
        False,
    )
    assert printed.symbol == "ACME" and printed.purpose == "RIGHTS 13:10 @ PREM  RS 45"
    # NSE's wording fills its 25 characters and ends in the premium, so that is not taken; the owner's is whole
    assert printed.terms.rights == (13, 10, None) and printed.terms.cut
    assert owned_.owner and owned_.terms.rights == (13, 10, F(45)) and not owned_.terms.cut
    # a wording may hold brackets and a bar: the date of the first bundle is what ends an entry
    assert (dated.ex, dated.purpose, dated.published, dated.by_record_date) == (
        date(2022, 3, 4),
        "BONUS (1:1) | X",
        date(2022, 3, 1),
        True,
    )


@pytest.mark.parametrize(
    ("name", "old", "new", "said"),
    [
        (
            "factors.csv",
            "2011-06-15 BONUS 1:1 (2011-06-13)",
            "BONUS 1:1 of 2011-06-15",
            "factors.csv: 'BONUS 1:1 of 2011-06-15', of ETA on 2011-06-15, is not a record as a build writes one",
        ),
        ("factors.csv", "2011-06-15 BONUS 1:1 (2011-06-13)", "2011-06-15 BONUS 1:1 (soon)", "'soon' is not a date"),
        ("companies.csv", "\n6,ETA,", "\n99,ETA,", "the store holds no company 99"),
        ("companies.csv", "\n6,ETA,", "\nsix,ETA,", "companies.csv: 'six' is no company's id"),
        ("records-waiting.csv", "ex_date,symbol", "ex,symbol", "records-waiting.csv: its columns are not ex_date, "),
        ("link-notes.csv", "date,what", "day,what", "link-notes.csv: its columns are not date, what, symbol, other"),
    ],
    ids=["no record", "no date", "no such company", "no id", "waiting", "link notes"],
)
def test_a_table_the_lists_cannot_read_ends_check_with_an_error_and_no_report(
    history, monkeypatch, caplog, name, old, new, said
):
    files_dir, days = history
    built_history(files_dir, days[-1])
    monkeypatch.setenv("KITE_API_KEY", "env-key")
    monkeypatch.setenv("KITE_API_SECRET", "env-secret")
    monkeypatch.setenv("NSE_FILES_DIR", str(files_dir))
    assert old in (files_dir / "store" / name).read_text()
    resigned(files_dir / "store", name, lambda text: text.replace(old, new, 1))

    with caplog.at_level("ERROR"):
        assert nh.main(["check"]) == 1

    assert said in caplog.text and not (files_dir / nh.CHECK_DIR).exists()


def test_check_lists_the_records_that_made_no_action_as_the_store_notes_them(capital):
    files_dir, days = capital
    assert nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS).written

    listed = lists_of(files_dir)

    notes = listed["record-notes"]
    assert notes.said == "4 notes of records that made no action: 1 late, 1 no_ex_date, 1 no_records, 1 withdrawn"
    assert notes.columns == ("date", "what", "symbol", "ex_date", "purpose", "other")
    assert [",".join(row) for row in notes.rows] == store_rows(files_dir, "record-notes.csv")[1:]
    assert notes.rows[2] == ("2022-03-08", "no_ex_date", "ACME", "", "DEMERGER", "2022-03-20")
    assert listed["waiting"].said == "1 records still waiting for a session when the store ends: 1 after_the_store"
    assert listed["waiting"].rows == (("2022-04-08", "ACME", "BONUS 1:1", "2022-03-08", "after_the_store"),)


def test_check_says_of_each_record_still_waiting_why_it_has_met_no_session(tmp_path, archive, sleeps):
    d = [date(2022, 3, 1) + timedelta(days=n) for n in range(4)]
    infy, gone = priced("INFY", 1500, 1500, "INE009A01021"), priced("GONE", 30, 30, OTHER)
    moved = ("GONE", "BE", *gone[2:])  # its last session is under another series
    gold = GOLDBEES  # a fund: the store holds no company under its symbol
    records = record_file(
        ("GOLDBEES", d[2], "FV SPLIT RS.10 TO RE.1"),
        ("GONE", d[2], "BONUS 1:1"),  # it last trades the day before
        ("GONE", d[3], "DEMERGER"),
        ("INFY", date(2022, 4, 8), "BONUS 1:1"),  # a date the files do not reach
        ("GOLDBEES", date(2022, 4, 8), "BONUS 1:1"),  # nor would the store hold its symbol: the date is said first
    )
    days = serve_market(
        archive,
        tmp_path,
        d[0],
        ([infy, gone, gold], records, None),
        ([infy, moved, gold], "", None),
        ([infy, gold], "", None),
        ([infy, gold], "", None),
    )
    run(tmp_path, archive, sleeps, days[0], days[-1])
    assert nh.build(tmp_path, days[0], days[-1], funds_before_isin=FUNDS).written

    listed = lists_of(tmp_path)["waiting"]

    assert listed.said == (
        "5 records still waiting for a session when the store ends: "
        "2 after_the_store, 2 not_traded_since, 1 symbol_not_held"
    )
    assert listed.columns == ("ex_date", "symbol", "purpose", "published", "why")
    assert listed.rows == (
        ("2022-03-03", "GOLDBEES", "FV SPLIT RS.10 TO RE.1", "2022-03-01", "symbol_not_held"),
        ("2022-03-03", "GONE", "BONUS 1:1", "2022-03-01", "not_traded_since"),
        ("2022-03-04", "GONE", "DEMERGER", "2022-03-01", "not_traded_since"),
        ("2022-04-08", "GOLDBEES", "BONUS 1:1", "2022-03-01", "after_the_store"),
        ("2022-04-08", "INFY", "BONUS 1:1", "2022-03-01", "after_the_store"),
    )
    assert store_rows(tmp_path, "companies.csv")[1:3] == [
        "1,GONE,EQ,2022-03-01,2022-03-01",
        "1,GONE,BE,2022-03-02,2022-03-02",
    ]

    # what this builder never leaves waiting is looked for all the same: the list is of the store.
    # GONE traded on that ex-date, under the series of its second spell
    resigned(tmp_path / "store", "records-waiting.csv", lambda text: text + "2022-03-02,GONE,BONUS 1:2,2022-03-01\n")
    again = lists_of(tmp_path)["waiting"]
    assert again.rows[-1] == ("2022-03-02", "GONE", "BONUS 1:2", "2022-03-01", "traded_since")
    assert again.said.endswith(": 2 after_the_store, 2 not_traded_since, 1 symbol_not_held, 1 traded_since")


def test_check_lists_what_the_links_left_open_and_each_companys_first_session(renames):
    files_dir, days = renames
    assert nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, changes=RENAMES).written

    listed = lists_of(files_dir)

    notes = listed["link-notes"]
    assert notes.said == "4 links: 2 list, 1 isin, 1 issuer. Notes of what they left open: 1: 1 returned"
    assert notes.columns == ("date", "what", "symbol", "other")
    assert notes.rows == (("2022-01-18", "returned", "DTIL", ""),)

    first = listed["first-sessions"]
    assert first.said == (
        "7 companies, each with its first session: 5 on the store's first session. "
        "The days with the most after it: 1 on 2022-01-16, 1 on 2022-01-18"
    )
    assert first.columns == ("first", "company", "symbol", "series")
    assert first.rows == (
        ("2022-01-10", "1", "ALOKTEXT", "EQ"),  # under the symbol and the series of its first session, not a later one
        ("2022-01-10", "2", "DTIL", "EQ"),
        ("2022-01-10", "3", "INFY", "EQ"),
        ("2022-01-10", "4", "LATEOLD", "EQ"),
        ("2022-01-10", "5", "PHILIPCARB", "EQ"),
        ("2022-01-16", "6", "LATENEW", "EQ"),  # an id of its own until the list named the pair
        ("2022-01-18", "7", "DTIL", "EQ"),  # another company under a symbol that came back
    )


def test_the_days_named_for_their_first_sessions_are_the_three_with_the_most_and_never_the_stores_first():
    rows = [
        {"company": str(n), "symbol": f"S{n}", "series": "EQ", "first": first, "last": "2022-01-31"}
        for n, first in enumerate(
            ["2022-01-10"] * 4 + ["2022-01-12"] * 2 + ["2022-01-11"] * 2 + ["2022-01-13"] * 3 + ["2022-01-14"], 1
        )
    ]
    rows.append({"company": "4", "symbol": "S4", "series": "BE", "first": "2022-01-05", "last": "2022-01-07"})
    store = SimpleNamespace(
        table={nh.COMPANIES_FILE: rows}.__getitem__, sessions=lambda as_of: [date(2022, 1, 10)], last=date(2022, 1, 31)
    )

    listed = nh.list_first_sessions(store)  # ty: ignore[invalid-argument-type]

    assert listed.said == (
        "12 companies, each with its first session: 3 on the store's first session. "
        "The days with the most after it: 3 on 2022-01-13, 2 on 2022-01-11, 2 on 2022-01-12"
    )
    assert listed.rows[0] == ("2022-01-05", "4", "S4", "BE")  # its earliest spell, wherever the table has it
    assert [row[1] for row in listed.rows] == ["4", "1", "2", "3", "7", "8", "5", "6", "9", "10", "11", "12"]


def test_check_lists_the_symbols_that_stopped_trading_before_the_files_carried_an_isin(history):
    """ADR-039, "The store": they are companies unless the table of funds names them, and the owner reads them."""
    files_dir, days = history
    built_history(files_dir, days[-1])

    listed = lists_of(files_dir)["no-isin"]

    assert listed.said == (
        "2 symbols stopped trading before 2011-06-22, the first day the files carry an ISIN: 2 of a company "
        "that traded on from that day under another symbol, and 0 of one that did not"
    )
    assert listed.columns == ("symbol", "company", "series", "first", "last", "company_last")
    assert listed.rows == (
        ("LATEOLD", "10", "EQ", "2011-06-06", "2011-06-10", "2011-07-08"),
        ("OLDCO", "11", "EQ", "2011-06-06", "2011-06-08", "2011-07-08"),
    )
    # FARTEXT last traded on the day itself, under an ISIN, and GOLDBEES is a fund the store never held
    assert (
        "2011-06-22" in "".join(store_rows(files_dir, "companies.csv")) and len(store_rows(files_dir, "links.csv")) == 5
    )


def test_a_symbol_whose_company_a_link_took_into_another_went_on_if_that_other_did():
    """The store's own rule says who carries a company on its last day: a list reads no link by itself."""
    rows = {
        nh.COMPANIES_FILE: [
            {"company": "1", "symbol": "OLD", "series": "EQ", "first": "2011-06-01", "last": "2011-06-10"},
            {"company": "1", "symbol": "OLD", "series": "BE", "first": "2011-06-13", "last": "2011-06-14"},
            {"company": "2", "symbol": "NEW", "series": "EQ", "first": "2011-06-15", "last": "2011-07-08"},
            {"company": "3", "symbol": "GONE", "series": "EQ", "first": "2011-06-02", "last": "2011-06-21"},
            {"company": "4", "symbol": "STAYS", "series": "EQ", "first": "2011-06-01", "last": "2011-06-22"},
        ]
    }
    asked = []

    def heir(company: int, as_of: date) -> int:
        asked.append(as_of)
        return {1: 2}.get(company, company)

    store = SimpleNamespace(table=rows.__getitem__, heir=heir, last=date(2011, 7, 8))

    listed = nh.list_no_isin(store)  # ty: ignore[invalid-argument-type]

    assert listed.rows == (
        ("GONE", "3", "EQ", "2011-06-02", "2011-06-21", "2011-06-21"),
        ("OLD", "1", "BE EQ", "2011-06-01", "2011-06-14", "2011-07-08"),
    )
    assert listed.said == (
        "2 symbols stopped trading before 2011-06-22, the first day the files carry an ISIN: 1 of a company "
        "that traded on from that day under another symbol, and 1 of one that did not"
    )
    assert set(asked) == {date(2011, 7, 8)}  # as the store ends, when every link it holds is in force


# ── check: the lists that read more than the store (step 8) ──────────────────

KITE_SHARES = KITE_HEAD + (
    "256265,NIFTY 50,NSE,INDICES,EQ\n"
    "99,DROP,BSE,BSE,EQ\n"  # a share of that name on another exchange
    "11,DROP,NSE,NSE,EQ\n"
    "12,REAL,NSE,NSE,EQ\n"
    "13,OLDN,NSE,NSE,EQ\n"  # the name another company went by, which Kite's list may give to anyone
    "14,BESYM-BE,NSE,NSE,EQ\n"
)


def kite_candles(cache: Path, token: int, *candles: tuple[date, float, float]) -> None:
    """A candle file as ``backtest warm`` writes one: (day, open, close) for each candle."""
    rows = [f"{day} 00:00:00+05:30,{open_},{open_},{close},{close},1000\n" for day, open_, close in candles]
    (cache / f"{token}.csv").write_text("date,open,high,low,close,volume\n" + "".join(rows))


@pytest.fixture
def moved(tmp_path, archive, sleeps):
    """Five sessions of March 2022, and a holiday, with every kind of open the list of unexplained moves tells apart."""
    d = [date(2022, 3, 1) + timedelta(days=n) for n in range(6)]
    old, be = "INE999Z01010", priced("BESYM", 80, 80, "INE666F01018")
    infy = priced("INFY", 1500, 1500, "INE009A01021")
    first = [
        infy,
        be,
        priced("DROP", 100, 100, OTHER),
        priced("EDGE", 25.85, 25.85, "INE444D01013"),
        priced("FAIL", 100, 100, "INE777G01016"),
        priced("PENNY", 0.15, 0.15, "INE555E01011"),
        priced("REAL", 100, 100, THIRD),
        priced("SPLIT", 100, 100, ACME),
    ]
    third = [
        infy,
        priced("BESYM", 50, 50, "INE666F01018"),  # down 37.5%, in the series it then traded in
        priced("DROP", 49, 50, OTHER),  # down 51%, which Kite's candles do not show
        priced("EDGE", 31.05, 25.85, "INE444D01013"),  # up 20% and a paisa under a tick: the edge of its band
        priced("FAIL", 70, 70, "INE777G01016"),  # down 30% beside a bonus of one for one: its action failed
        priced("PENNY", 0.2, 0.15, "INE555E01011"),  # up a third, and one tick
        priced("REAL", 70, 70, THIRD),  # down 30%, in Kite's candles too
        priced("SPLIT", 20, 20, ACME_SPLIT),  # down 80% with its record
        priced("NEWN", 60, 60, old),
    ]
    fourth = [
        infy,
        third[1],
        priced("DROP", 50, 50, OTHER),
        priced("EDGE", 31.1, 31.1, "INE444D01013"),  # five paise more: past the band and a tick
        third[4],
        priced("PENNY", 0.25, 0.25, "INE555E01011"),  # two ticks
        third[6],
        third[7],
        third[8],
    ]
    records = record_file(
        ("SPLIT", d[2], "FV SPLT FRM RS 10 TO RS 2"),
        ("FAIL", d[2], "BONUS 1:1"),
        ("HALT", None, "CAPITAL REDUCTION", "EQ", d[1]),  # a record with no ex-date
    )
    days = serve_market(
        archive,
        tmp_path,
        d[0],
        ([*first, priced("HALT", 40, 40, "INE121L01017"), priced("OLDN", 100, 100, old)], records, None),
        ([*first, priced("OLDN", 60, 60, old)], "", None),  # down 40% under the symbol it then gave up
        (third, "", None),
        (fourth, "", None),
        None,
        # HALT is down a half, four sessions and five days on; BESYM has moved to the series Kite names it by
        ([*fourth[:1], ("BESYM", "BE", *fourth[1][2:]), *fourth[2:], priced("HALT", 20, 20, "INE121L01017")], "", None),
    )
    run(tmp_path, archive, sleeps, days[0], days[-1])
    assert nh.build(tmp_path, days[0], days[-1], funds_before_isin=FUNDS).written
    cache = tmp_path / "kite"
    cache.mkdir()
    (cache / "instruments-nse.csv").write_text(KITE_SHARES)
    kite_candles(cache, 11, (d[1], 50, 50), (d[2], 49, 50))  # adjusted: Kite halved the close before
    kite_candles(cache, 12, (d[1], 100, 100), (d[2], 70, 70))
    kite_candles(cache, 13, (d[0], 100, 100), (d[1], 100, 100))
    kite_candles(cache, 14, (d[1], 80, 80), (d[2], 50, 50))
    kite_candles(cache, 99, (d[1], 100, 100), (d[2], 100, 100))
    return tmp_path, cache


UNEXPLAINED = (
    "7 opens with no action that lie further from the last close than the widest daily band and a tick allow, "
    "20% and Rs 0.05: 5 fell and 2 rose, 6 on the session after that close and 1 after a break. "
)


def test_check_lists_each_open_past_the_widest_band_that_no_action_explains_beside_kites_move(moved):
    """ADR-039, "Adjustments need a record": a large move with no record stays in the price, and is listed."""
    files_dir, cache = moved

    listed = {one.name: one for one in nh.check(files_dir, cache).lists}["unexplained"]

    assert listed.said == UNEXPLAINED + (
        "The Kite cache holds both candles for 3 of them, and in 1 its move is within the band: "
        "Kite has adjusted there what the store has no record of"
    )
    assert listed.columns == (
        "session",
        "symbol",
        "company",
        "last_session",
        "sessions_since",
        "last_close",
        "open",
        "move",
        "notes",
        "kite_move",
    )
    assert listed.rows == (
        # under a symbol it no longer carries Kite's candles are not asked: they may be another company's
        ("2022-03-02", "OLDN", "7", "2022-03-01", "1", "100", "60", "0.6", "", ""),
        # Kite names a share by the series it trades in today, which is not the one it moved in
        ("2022-03-03", "BESYM", "1", "2022-03-02", "1", "80", "50", "0.625", "", "0.625"),
        ("2022-03-03", "DROP", "2", "2022-03-02", "1", "100", "49", "0.49", "", "0.98"),  # the NSE's DROP, not 99
        ("2022-03-03", "REAL", "9", "2022-03-02", "1", "100", "70", "0.7", "", "0.7"),
        ("2022-03-04", "EDGE", "3", "2022-03-03", "1", "25.85", "31.1", "1.20309", "", ""),
        ("2022-03-04", "PENNY", "8", "2022-03-03", "1", "0.15", "0.25", "1.66667", "", ""),
        # after a break, counted in sessions and not in days, with the store's note of a record under its symbol
        (
            "2022-03-06",
            "HALT",
            "5",
            "2022-03-01",
            "4",
            "40",
            "20",
            "0.5",
            "2022-03-01 no_ex_date CAPITAL REDUCTION [2022-03-02]",
            "",
        ),
    )
    # the split is among the factors and the bonus that failed among the unresolved: each has its own move there
    others = {one.name: [row[1] for row in one.rows] for one in nh.check(files_dir, cache).lists}
    assert others["factors"] == ["SPLIT"] and others["unresolved"] == ["FAIL"]
    assert not {"SPLIT", "FAIL", "NEWN", "INFY"} & set(others["unexplained"])


@pytest.mark.parametrize(
    ("listed", "why"),
    [
        (None, "the Kite cache holds no instrument list: {cache}/instruments-nse.csv is not there"),
        ("a,b\n1,2\n", "{cache}/instruments-nse.csv does not read as an instrument list (KeyError: 'exchange')"),
        (KITE_HEAD + "256265,NIFTY 50,NSE,INDICES,EQ\n", "{cache}/instruments-nse.csv names no share of the NSE"),
    ],
    ids=["no list", "a list that does not read", "no share"],
)
def test_the_unexplained_moves_are_listed_without_kite_and_the_line_says_why_none_of_its_moves_is_there(
    moved, listed, why
):
    files_dir, cache = moved
    (cache / "instruments-nse.csv").unlink()
    if listed is not None:
        (cache / "instruments-nse.csv").write_text(listed)

    found = {one.name: one for one in nh.check(files_dir, cache).lists}["unexplained"]

    assert found.said == UNEXPLAINED + "No move of Kite's is beside them: " + why.format(cache=cache)
    assert found.made and len(found.rows) == 7 and {row[-1] for row in found.rows} == {""}


def test_a_candle_file_that_lacks_a_day_or_does_not_read_gives_no_move_and_the_line_counts_what_it_has(moved):
    files_dir, cache = moved
    d = [date(2022, 3, 1) + timedelta(days=n) for n in range(5)]
    kite_candles(cache, 11, (d[2], 49, 50))  # no candle of the day before
    (cache / "12.csv").write_text("date,close\n2022-03-02,100\n2022-03-03,70\n")  # no open
    kite_candles(cache, 14, (d[1], 80, 0), (d[2], 50, 50))  # a close of nothing

    found = {one.name: one for one in nh.check(files_dir, cache).lists}["unexplained"]

    assert {row[-1] for row in found.rows} == {""}
    assert found.said.endswith("The Kite cache holds both candles for 0 of them, and in 0 its move is within " + BAND)
    (cache / "14.csv").unlink()
    assert {row[-1] for row in {one.name: one for one in nh.check(files_dir, cache).lists}["unexplained"].rows} == {""}


BAND = "the band: Kite has adjusted there what the store has no record of"


def test_check_lists_each_wording_with_a_ratio_or_a_pair_of_values_that_says_nothing_of_capital(
    tmp_path, archive, sleeps
):
    """What the builder passes over as it does a dividend leaves no trace in the store: the bundles show it."""
    d = [date(2022, 3, 1) + timedelta(days=n) for n in range(3)]
    shares = [priced("INFY", 1500, 1500, "INE009A01021"), priced("ACME", 100, 100, ACME), priced("BETA", 50, 50, OTHER)]
    odd = ("ICICIMOM30", d[2], "ADD  ISSUANCE 9:1")
    first = record_file(
        odd,
        ("ACME", d[2], "CHANGE RS.10 TO RS.2"),  # a pair of values, under no word that reads
        ("ACME", d[1], "DIVIDEND RS 2.50 PER SHARE"),  # neither a ratio nor a pair
        ("NHAI", d[2], "REDEMPTION 1:1", "N1"),  # not a series the store keeps
        ("BETA", d[2], "BONUS 1:1"),  # it reads
        ("BETA", None, "FV RS 10 TO RS 5", "EQ", d[1]),  # it looks like a change of capital: among the notes
        ("BETA", None, "AGM 10:30", "EQ", d[1]),  # no ex-date
    )
    days = serve_market(
        archive, tmp_path, d[0], (shares, first, None), (shares, record_file(odd), None), (shares, "", None)
    )
    run(tmp_path, archive, sleeps, days[0], days[-1])
    assert nh.build(tmp_path, days[0], days[-1], funds_before_isin=FUNDS).written

    listed = lists_of(tmp_path)["wordings"]

    assert listed.made and listed.columns == ("first_in", "symbol", "ex_date", "purpose")
    assert listed.said == (
        "3 wordings with a ratio or a pair of values that say nothing of a share's capital, "
        "in the bundles of 3 of the store's 3 sessions"
    )
    assert listed.rows == (
        ("2022-03-01", "ACME", "2022-03-03", "CHANGE RS.10 TO RS.2"),
        ("2022-03-01", "BETA", "", "AGM 10:30"),
        ("2022-03-01", "ICICIMOM30", "2022-03-03", "ADD ISSUANCE 9:1"),  # once, by the first bundle that had it
    )
    # the wording that looks like a change of capital is among the store's notes, and so not in this list
    assert any("FV RS 10 TO RS 5" in row for row in store_rows(tmp_path, "record-notes.csv"))

    # a bundle that is not there, or is another day's, says nothing of its records, and the line counts it
    bundles = sorted((tmp_path / "bundles").iterdir())
    bundles[2].unlink()
    assert lists_of(tmp_path)["wordings"].said.endswith(
        "in the bundles of 2 of the store's 3 sessions. "
        "Bundles that are not there or do not read, of whose records nothing is said: 1"
    )
    bundles[0].write_bytes(named_for(bundles[1].read_bytes(), d[2]))
    partly = lists_of(tmp_path)["wordings"]
    assert partly.rows == (("2022-03-02", "ICICIMOM30", "2022-03-03", "ADD ISSUANCE 9:1"),)
    assert partly.said.endswith("of whose records nothing is said: 2") and partly.made


def test_a_list_whose_source_is_missing_is_not_made_and_is_never_an_empty_list(checked):
    """ADR-039, step 8: what could not be read is said as not made, on its line, in the count and in the report."""
    checked.store(FORTNIGHT)
    checked.kite(dict(FORTNIGHT))
    status, out = checked.run()
    assert status == 0 and "to read  wordings: 0 wordings" in out and "not made" not in out
    assert report(checked.files, "wordings.csv") == "first_in,symbol,ex_date,purpose\n"

    shutil.rmtree(checked.files / "bundles")
    status, out = checked.run()

    why = f"none of the store's 7 sessions has a bundle in {checked.files / 'bundles'}"
    lines = out.splitlines()
    assert lines[11] == f"not made wordings: {why}." and "to read  wordings" not in out
    assert lines[12] == (
        "2 checks: passed 2, differs 0, not run 0. Lists to read: 9, and 1 not made. "
        f"Each is in {checked.files / 'check'}"
    )
    assert status == 0 and len(lines) == 13  # a list has no verdict, made or not: the checks set the status
    assert report(checked.files, "checks.csv").splitlines()[-1] == f"list,wordings,not_made,,{why}"
    assert not (checked.files / "check" / "wordings.csv").exists()  # the file of the run before is not left to be read
    assert (checked.files / "check" / "unexplained.csv").exists()
