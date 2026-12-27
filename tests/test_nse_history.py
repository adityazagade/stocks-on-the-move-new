"""The fetch of NSE's daily files and the state of a day (ADR-039, step 2).

Nothing here goes to the network: the archive is ``FakeArchive``, which
answers a 404 for whatever it was not given, as the real one does, and the
zips are made in memory.
"""

from __future__ import annotations

import ast
import io
import itertools
import runpy
import sys
import zipfile
from datetime import date, timedelta
from pathlib import Path
from typing import get_args

import pytest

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
}


def test_the_state_of_a_day_for_every_pair_of_findings():
    pairs = set(itertools.product(get_args(nh.PriceFound), get_args(nh.BundleFound)))
    assert set(STATES) == pairs and len(pairs) == 42
    assert {pair: nh.day_state(*pair) for pair in pairs} == STATES
    assert set(STATES.values()) == set(get_args(nh.State))


def test_only_a_day_with_both_files_whole_is_a_session_and_only_one_with_neither_a_holiday():
    assert [pair for pair, state in STATES.items() if state == "session"] == [("kept", "index")]
    holidays = {pair for pair, state in STATES.items() if state == "holiday"}
    assert holidays == set(itertools.product(("none_kept", "absent"), ("no_index", "absent")))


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
    """``main`` over the fake archive, with the settings a run would load and no real waiting."""
    monkeypatch.setenv("KITE_API_KEY", "env-key")
    monkeypatch.setenv("KITE_API_SECRET", "env-secret")
    monkeypatch.setenv("NSE_FILES_DIR", str(tmp_path / "nse"))
    monkeypatch.setattr(nh, "http_get", archive)
    monkeypatch.setattr(nh.time, "sleep", lambda seconds: None)
    archive.serve(nh.SYMBOL_CHANGES_URL, (200, the_list(1100)))
    return tmp_path / "nse"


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
    assert package_imports(SRC / "nse_history.py") == {"logging_setup", "settings"}
    names = {
        alias.name.split(".")[0]
        for node in ast.walk(ast.parse((SRC / "nse_history.py").read_text()))
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert "kiteconnect" not in names


def test_nothing_else_in_the_package_imports_the_module():
    """ADR-039: never part of a run. The weekly run, the console and the harness are all of the package today."""
    others = [py for py in sorted(SRC.rglob("*.py")) if py.name != "nse_history.py"]
    assert len(others) > 15
    assert [py.name for py in others if "nse_history" in package_imports(py)] == []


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


def bundle(*index_rows, member: str = "Pd040110.csv", head: str = PD_HEAD) -> bytes:
    """A PR bundle: its price file with the index rows given, two other indices, a security, and files beside it."""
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
    return body.getvalue()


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


def test_a_bundle_with_no_index_row_gives_none_and_one_with_two_gives_both(tmp_path):
    assert nh.read_index_rows(on_disk(tmp_path, bundle())) == []  # the equal-weight and the junior index are not it
    assert len(nh.read_index_rows(on_disk(tmp_path, bundle(NIFTY_2010, ("Nifty 50", "1", "2", "0.5", "1.5"))))) == 2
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
STORE_FILES = ["companies.csv", "coverage.csv", "index.csv", "link-notes.csv", "links.csv"]


def serve_day(archive: FakeArchive, files_dir: Path, day: date, price: bytes | None, pr: bytes | None) -> None:
    """What the archive holds for one day: a price file on every price path asked, a bundle, either, or neither."""
    for want in nh.wanted(files_dir, day):
        body = pr if want.kind == "bundle" else price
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
    serve_day(archive, tmp_path, days["two_rows"], old_price_file(INFY, isin=False), bundle(NIFTY_2010, NIFTY_2010))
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


def test_a_build_that_refuses_leaves_the_store_of_the_last_good_build_as_it_was(week):
    files_dir, days = week
    store = files_dir / "store"
    nh.build(files_dir, days["session"], days["second"], funds_before_isin=FUNDS)
    good = {path.name: path.read_bytes() for path in sorted(store.iterdir())}

    refused = nh.build(files_dir, days["session"], days["gold_only"], funds_before_isin=FUNDS)

    assert refused.written is False
    assert {path.name: path.read_bytes() for path in sorted(store.iterdir())} == good
    assert (files_dir / nh.REFUSED_FILE).read_text().count("\n") == 8  # the header and the seven days it looked at

    nh.build(files_dir, days["session"], days["second"], funds_before_isin=FUNDS)
    assert not (files_dir / nh.REFUSED_FILE).exists()  # a good build takes the last refusal away


def test_a_build_replaces_the_store_whole_so_no_file_of_an_earlier_one_stays(week):
    files_dir, days = week
    store = files_dir / "store"
    nh.build(files_dir, days["session"], days["second"], funds_before_isin=FUNDS)
    (store / "left-by-an-earlier-build.csv").write_text("stale\n")
    (files_dir / nh.BUILDING_DIR).mkdir()  # and a build that was cut short
    (files_dir / nh.BUILDING_DIR / "half.csv").write_text("half\n")

    nh.build(files_dir, days["session"], days["session"], funds_before_isin=FUNDS)

    assert sorted(path.name for path in store.iterdir()) == STORE_FILES
    assert (store / "coverage.csv").read_text().count("\n") == 2 and not (files_dir / nh.BUILDING_DIR).exists()


def test_the_same_files_build_the_same_bytes(week):
    files_dir, days = week
    store = files_dir / "store"
    nh.build(files_dir, days["session"], days["second"], funds_before_isin=FUNDS)
    first = {path.name: path.read_bytes() for path in sorted(store.iterdir())}
    (files_dir / nh.LOG_FILE).write_text((files_dir / nh.LOG_FILE).read_text().replace(TODAY.isoformat(), "2027-03-01"))
    nh.build(files_dir, days["session"], days["second"], funds_before_isin=FUNDS)
    assert {path.name: path.read_bytes() for path in sorted(store.iterdir())} == first
    assert sorted(first) == STORE_FILES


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
    archive.serve(pr.url, (200, bundle(NIFTY_2026)))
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


@pytest.mark.parametrize(("quiet", "linked"), [(0, True), (9, True), (10, False)])
def test_the_list_links_a_new_symbol_to_one_that_stopped_within_the_ten_sessions_before(quiet, linked):
    identity = nh.Identity([change("OLD", "NEW", 0)])
    ids = walk(identity, {"OLD": ""}, *[QUIET] * quiet, {"NEW": ""})
    assert (ids[-1]["NEW"] == ids[0]["OLD"]) is linked
    assert links_of(identity) == ([(quiet + 1, "list", "OLD", "NEW")] if linked else [])
    assert notes_of(identity) == ([] if linked else [(quiet + 1, "list_unmet", "NEW", "OLD")])


def test_a_list_row_is_not_used_before_its_date_and_joins_the_two_companies_when_it_comes():
    identity = nh.Identity([change("OLD", "NEW", 4)])
    ids = walk(identity, {"OLD": ""}, {"NEW": ""}, {"NEW": ""}, {"NEW": ""}, {"NEW": "", "Z": ""}, {"NEW": ""})
    assert [day.get("NEW") for day in ids] == [None, 2, 2, 2, 1, 1]  # two companies before the date, one from it
    assert ids[4]["Z"] == 3
    assert identity.links == [nh.Link(START + timedelta(days=4), "list", 1, "OLD", "NEW", absorbed=2)]
    assert identity.companies == 3 and notes_of(identity) == []


def test_a_list_row_whose_date_comes_late_still_needs_the_old_symbol_gone_ten_sessions_before_the_first():
    far = nh.Identity([change("OLD", "NEW", 13)])
    ids = walk(far, {"OLD": ""}, *[QUIET] * 10, {"NEW": ""}, {"NEW": ""}, {"NEW": ""})
    assert ids[-1]["NEW"] != ids[0]["OLD"] and notes_of(far) == [(13, "list_unmet", "NEW", "OLD")]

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


def test_the_isin_rules_keep_the_window_of_ten_sessions():
    identity = nh.Identity()
    ids = walk(identity, {"OLD": ACME}, *[QUIET] * 10, {"NEW": ACME})
    assert ids[-1]["NEW"] != ids[0]["OLD"] and identity.links == []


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
    changes = [change("B", "C", 3), change("E", "F", 9), change("G", "H", 6), change("OLD", "A", 14)]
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
        {"A": OTHER},  # the date of OLD to A, which stopped long before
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


@pytest.fixture
def renames(tmp_path, archive, sleeps):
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
    days = serve_sessions(archive, tmp_path, date(2022, 1, 10), *sessions)
    run(tmp_path, archive, sleeps, days[0], days[-1])
    return tmp_path, days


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


def test_a_store_cut_at_any_session_is_the_start_of_a_longer_one(renames):
    """No file of a later day changes a company's id, a link's date or a note: the rule the replay rests on."""
    files_dir, days = renames
    nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, changes=RENAMES)
    whole = {name: store_rows(files_dir, name) for name in STORE_FILES}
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
    assert store_rows(files_dir, "links.csv") == whole["links.csv"]  # the last cut is the whole range


def test_the_ten_sessions_are_sessions_and_a_holiday_between_them_is_not_counted(renames, monkeypatch):
    files_dir, days = renames
    monkeypatch.setattr(nh, "LINK_WINDOW", 2)
    # ALOKTEXT last trades on the 11th; ALOKINDS begins on the 16th, three sessions and five days later
    built = nh.build(files_dir, days[0], days[-1], funds_before_isin=FUNDS, changes=RENAMES)
    assert [(link.old, link.new) for link in built.links if link.kind == "issuer"] == []
    monkeypatch.setattr(nh, "LINK_WINDOW", 3)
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
    monkeypatch.setattr(nh.read_overrides, "__defaults__", (table,))
    with caplog.at_level("ERROR"):
        assert nh.main(["build"]) == 1
    assert "line 2: a row names its source" in caplog.text and not (command / "store").exists()
