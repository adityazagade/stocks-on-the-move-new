"""Tests for the candle store's cache paths (ADR-008) and the day-before rule (ADR-037)."""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import pytest

from fakes import FakeBroker, make_candles
from stocks_on_the_move.candles import CandleStore, NoAnswerError, last_day

TOKEN = 42
TODAY = date(2026, 9, 16)  # a Wednesday
YESTERDAY = date(2026, 9, 15)  # the last session a run on TODAY may see
TOMORROW = date(2026, 9, 17)


def store(broker: FakeBroker, tmp_path, *, today: date = TODAY, refresh: bool = False) -> CandleStore:
    return CandleStore(broker, tmp_path / "candles", today=lambda: today, refresh=refresh)


def fetches(broker: FakeBroker) -> list:
    return [c for c in broker.calls if c[0] == "historical_data"]


def days_of(df: pd.DataFrame) -> list[date]:
    return list(pd.to_datetime(df["date"]).dt.date)


def checklist(s: CandleStore, day: date = TODAY) -> list[str]:
    path = s.checklist_path(day)
    return path.read_text().split() if path.exists() else []


def test_cold_cache_fetches_the_full_window_and_writes_it(tmp_path):
    broker = FakeBroker(candles={TOKEN: make_candles([10, 11, 12, 13, 14], end=YESTERDAY)})
    s = store(broker, tmp_path)

    df = s.get(TOKEN, days=20)

    assert list(df["close"]) == [10, 11, 12, 13, 14]
    assert (s.cache_dir / f"{TOKEN}.csv").exists()
    ((_, (_, start, end, interval)),) = fetches(broker)
    assert (end, interval) == (YESTERDAY, "day")  # Kite is never asked for the run date (ADR-037)
    assert (YESTERDAY - start).days == 20 + 75  # days plus the indicator padding


# ── the day-before rule (ADR-037) ────────────────────────────────────────


def test_a_candle_for_the_run_date_is_neither_asked_for_returned_nor_written(tmp_path):
    class EagerBroker(FakeBroker):
        """Returns everything it has, whatever range it was asked for: a candle for today comes back unasked."""

        def historical_data(self, token, from_date, to_date, interval="day"):
            self.calls.append(("historical_data", (token, from_date, to_date, interval)))
            return list(self.candles.get(token, []))

    broker = EagerBroker(candles={TOKEN: make_candles([10, 11, 12, 99], end=TODAY)})  # 99 is today, part-way through
    s = store(broker, tmp_path)

    df = s.get(TOKEN, days=20)

    assert list(df["close"]) == [10, 11, 12]
    assert max(days_of(df)) == YESTERDAY
    cached = pd.read_csv(s.cache_dir / f"{TOKEN}.csv", parse_dates=["date"])
    assert list(cached["close"]) == [10, 11, 12]


def test_an_old_file_holding_a_row_for_the_run_date_is_served_without_it(tmp_path):
    broker = FakeBroker(candles={TOKEN: make_candles([10, 11, 12], end=YESTERDAY)})
    s = store(broker, tmp_path)
    s.cache_dir.mkdir(parents=True)
    # what a run before ADR-037 left behind in market hours: yesterday's candles and a partial one for today
    pd.DataFrame(make_candles([10, 11, 12, 99], end=TODAY)).to_csv(s.cache_dir / f"{TOKEN}.csv", index=False)

    df = s.get(TOKEN, days=20)

    assert list(df["close"]) == [10, 11, 12]
    cached = pd.read_csv(s.cache_dir / f"{TOKEN}.csv")
    assert 99 not in set(cached["close"])  # and it is not written back


def test_a_file_that_holds_only_rows_for_the_run_date_is_fetched_afresh(tmp_path):
    broker = FakeBroker(candles={TOKEN: make_candles([10, 11, 12], end=YESTERDAY)})
    s = store(broker, tmp_path)
    s.cache_dir.mkdir(parents=True)
    pd.DataFrame(make_candles([99], end=TODAY)).to_csv(s.cache_dir / f"{TOKEN}.csv", index=False)

    assert list(s.get(TOKEN, days=20)["close"]) == [10, 11, 12]


@pytest.mark.parametrize("run_day", [date(2026, 9, 14), date(2026, 9, 13)], ids=["monday", "sunday"])
def test_after_a_weekend_the_latest_candle_is_fridays(tmp_path, run_day):
    friday = date(2026, 9, 11)
    broker = FakeBroker(candles={TOKEN: make_candles([10, 11, 12], end=friday)})
    df = store(broker, tmp_path, today=run_day).get(TOKEN, days=20)
    assert max(days_of(df)) == friday


# ── one check per date (ADR-037) ─────────────────────────────────────────


def test_a_second_get_the_same_date_makes_no_broker_call(tmp_path):
    broker = FakeBroker(candles={TOKEN: make_candles([10, 11, 12], end=YESTERDAY)})
    s = store(broker, tmp_path)
    s.get(TOKEN, days=5)
    broker.calls.clear()

    df = s.get(TOKEN, days=5)

    assert list(df["close"]) == [10, 11, 12]
    assert fetches(broker) == []
    assert checklist(s) == [str(TOKEN)]


def test_a_new_store_the_same_date_reads_the_checklist_and_makes_no_broker_call(tmp_path):
    broker = FakeBroker(candles={TOKEN: make_candles([10, 11, 12], end=YESTERDAY)})
    store(broker, tmp_path).get(TOKEN, days=5)  # the plan run
    broker.calls.clear()

    df = store(broker, tmp_path).get(TOKEN, days=5)  # the live run after it

    assert list(df["close"]) == [10, 11, 12]
    assert fetches(broker) == []


def test_a_file_is_current_because_it_was_checked_today_not_because_of_its_last_row(tmp_path):
    broker = FakeBroker(candles={TOKEN: make_candles([10, 11, 12], end=YESTERDAY)})
    s = store(broker, tmp_path)
    s.cache_dir.mkdir(parents=True)
    # a file that already reaches yesterday, as one restored from a backup or fetched last evening would
    pd.DataFrame(make_candles([10, 11, 12], end=YESTERDAY)).to_csv(s.cache_dir / f"{TOKEN}.csv", index=False)

    s.get(TOKEN, days=5)

    assert len(fetches(broker)) == 1  # checked all the same
    assert checklist(s) == [str(TOKEN)]


def test_a_name_kite_had_nothing_new_for_is_not_asked_about_twice(tmp_path):
    broker = FakeBroker(candles={TOKEN: make_candles([10, 11, 12], end=YESTERDAY)})
    store(broker, tmp_path).get(TOKEN, days=5)
    broker.candles[TOKEN] = []  # suspended since: the overlap fetch comes back empty
    broker.calls.clear()

    later = store(broker, tmp_path, today=TOMORROW)
    assert list(later.get(TOKEN, days=5)["close"]) == [10, 11, 12]  # served from the file as it stands
    later.get(TOKEN, days=5)

    assert len(fetches(broker)) == 1
    assert checklist(later, TOMORROW) == [str(TOKEN)]


def test_a_read_that_must_be_answered_refuses_the_file_kite_had_nothing_new_for(tmp_path):
    """The regime's index is read this way (ADR-041): no stale file served, and the next read asks again."""
    broker = FakeBroker(candles={TOKEN: make_candles([10, 11, 12], end=YESTERDAY)})
    store(broker, tmp_path).get(TOKEN, days=5)
    broker.candles[TOKEN] = []  # the refresh comes back empty
    broker.calls.clear()

    later = store(broker, tmp_path, today=TOMORROW)
    with pytest.raises(NoAnswerError, match=f"no candles for token {TOKEN}") as refused:
        later.get(TOKEN, days=5, must_answer=True)
    assert "holds 3 candles in the window" in str(refused.value)
    assert f"the last dated {YESTERDAY}" in str(refused.value)
    assert checklist(later, TOMORROW) == []  # nobody vouched for the file today
    with pytest.raises(NoAnswerError):
        later.get(TOKEN, days=5, must_answer=True)
    assert len(fetches(broker)) == 2  # asked again, where the read above it would have been served the file
    assert days_of(pd.read_csv(later.cache_dir / f"{TOKEN}.csv", parse_dates=["date"]))[-1] == YESTERDAY  # untouched


def test_a_read_that_must_be_answered_is_served_once_kite_has_answered_that_date(tmp_path):
    broker = FakeBroker(candles={TOKEN: make_candles([10, 11, 12], end=YESTERDAY)})
    store(broker, tmp_path).get(TOKEN, days=5, must_answer=True)  # a cold cache: the full fetch is the answer
    broker.candles[TOKEN] = make_candles([10, 11, 12, 13], end=TODAY)
    broker.calls.clear()

    later = store(broker, tmp_path, today=TOMORROW)
    assert list(later.get(TOKEN, days=5, must_answer=True)["close"]) == [10, 11, 12, 13]
    assert checklist(later, TOMORROW) == [str(TOKEN)]
    broker.candles[TOKEN] = []  # whatever Kite would say now, it has answered for this date
    assert list(later.get(TOKEN, days=5, must_answer=True)["close"]) == [10, 11, 12, 13]
    assert len(fetches(broker)) == 1


def test_a_cold_cache_kite_has_nothing_for_is_an_empty_frame_even_when_it_must_be_answered(tmp_path):
    """No file, so nothing stale to refuse: the caller gets no candles and judges that itself."""
    s = store(FakeBroker(), tmp_path)
    assert s.get(TOKEN, days=5, must_answer=True).empty
    assert last_day(s.get(TOKEN, days=5, must_answer=True)) is None


def test_last_day_is_the_ist_date_of_the_last_candle(tmp_path):
    broker = FakeBroker(candles={TOKEN: make_candles([10, 11, 12], end=YESTERDAY)})
    s = store(broker, tmp_path)
    assert last_day(s.get(TOKEN, days=5)) == YESTERDAY  # as fetched
    assert last_day(store(broker, tmp_path).get(TOKEN, days=5)) == YESTERDAY  # and as read back from the file


def test_the_checklist_is_not_believed_about_a_file_that_is_missing(tmp_path):
    broker = FakeBroker(candles={TOKEN: make_candles([10, 11, 12], end=YESTERDAY)})
    s = store(broker, tmp_path)
    s.get(TOKEN, days=5)
    (s.cache_dir / f"{TOKEN}.csv").unlink()  # deleted by hand, to have it fetched again
    broker.calls.clear()

    assert list(store(broker, tmp_path).get(TOKEN, days=5)["close"]) == [10, 11, 12]
    assert len(fetches(broker)) == 1


def test_a_name_kite_has_no_candles_for_is_asked_about_each_time_and_writes_nothing(tmp_path):
    broker = FakeBroker()
    s = store(broker, tmp_path)
    assert s.get(TOKEN, days=5).empty
    assert s.get(TOKEN, days=5).empty
    assert len(fetches(broker)) == 2
    assert not (s.cache_dir / f"{TOKEN}.csv").exists()


def test_a_new_date_checks_every_file_again_and_removes_the_old_checklist(tmp_path):
    broker = FakeBroker(candles={TOKEN: make_candles([10, 11, 12], end=YESTERDAY)})
    first = store(broker, tmp_path)
    first.get(TOKEN, days=5)
    assert first.checklist_path(TODAY).exists()
    broker.candles[TOKEN] = make_candles([10, 11, 12, 13], end=TODAY)
    broker.calls.clear()

    nxt = store(broker, tmp_path, today=TOMORROW)
    df = nxt.get(TOKEN, days=5)

    assert list(df["close"]) == [10, 11, 12, 13]
    assert len(fetches(broker)) == 1
    assert not first.checklist_path(TODAY).exists()
    assert checklist(nxt, TOMORROW) == [str(TOKEN)]


def test_a_store_that_stopped_halfway_leaves_a_checklist_the_next_one_resumes_from(tmp_path):
    broker = FakeBroker(candles={t: make_candles([10, 11, 12], end=YESTERDAY) for t in (1, 2, 3)})
    died = store(broker, tmp_path)
    died.get(1, days=5)
    died.get(2, days=5)
    with died.checklist_path(TODAY).open("a") as fh:
        fh.write("3")  # the process went while writing the third line: no newline, and no file for 3 behind it
    (died.cache_dir / "3.csv").unlink(missing_ok=True)
    broker.calls.clear()

    resumed = store(broker, tmp_path)
    for token in (1, 2, 3):
        assert list(resumed.get(token, days=5)["close"]) == [10, 11, 12]

    assert [c[1][0] for c in fetches(broker)] == [3]


def test_half_a_line_in_the_checklist_names_no_token_and_does_not_join_the_next(tmp_path):
    broker = FakeBroker(candles={t: make_candles([10, 11, 12], end=YESTERDAY) for t in (4, 42, 7)})
    s = store(broker, tmp_path)
    s.get(7, days=5)
    with s.checklist_path(TODAY).open("a") as fh:
        fh.write("4")  # the first digit of 42, and a token in its own right
    pd.DataFrame(make_candles([10, 11, 12], end=YESTERDAY)).to_csv(s.cache_dir / "4.csv", index=False)
    broker.calls.clear()

    resumed = store(broker, tmp_path)
    resumed.get(4, days=5)
    resumed.get(42, days=5)

    assert [c[1][0] for c in fetches(broker)] == [4, 42]  # neither was taken as checked
    assert checklist(resumed) == ["7", "4", "42"]  # and the half line did not become "442"


def test_lines_that_are_not_tokens_are_ignored(tmp_path):
    broker = FakeBroker(candles={TOKEN: make_candles([10, 11, 12], end=YESTERDAY)})
    s = store(broker, tmp_path)
    s.cache_dir.mkdir(parents=True)
    s.checklist_path(TODAY).write_text("4x\n-7\n\n")  # nothing a token could be

    s.get(TOKEN, days=5)

    assert len(fetches(broker)) == 1


def test_refresh_checks_every_file_again_once_and_rebuilds_the_checklist(tmp_path, caplog):
    broker = FakeBroker(candles={TOKEN: make_candles([10, 11, 12], end=YESTERDAY)})
    store(broker, tmp_path).get(TOKEN, days=5)
    broker.calls.clear()

    s = store(broker, tmp_path, refresh=True)
    with caplog.at_level("INFO", logger="stocks_on_the_move.candles"):
        s.get(TOKEN, days=5)
        s.get(TOKEN, days=5)  # within the run a name is still asked about once

    assert len(fetches(broker)) == 1
    assert "REFRESH_CANDLES" in caplog.text
    assert checklist(s) == [str(TOKEN)]


def test_a_checklist_that_cannot_be_written_costs_requests_not_candles(tmp_path, caplog):
    broker = FakeBroker(candles={TOKEN: make_candles([10, 11, 12], end=YESTERDAY)})
    s = store(broker, tmp_path)
    s.cache_dir.mkdir(parents=True)
    s.checklist_path(TODAY).mkdir()  # a directory where the file should be: every write fails

    with caplog.at_level("WARNING", logger="stocks_on_the_move.candles"):
        df = s.get(TOKEN, days=5)

    assert list(df["close"]) == [10, 11, 12]
    assert "checklist" in caplog.text
    s.get(TOKEN, days=5)
    s.get(TOKEN + 1, days=5)
    assert len(fetches(broker)) == 2  # the store still remembers within the run
    assert caplog.text.count("Could not write the candle checklist") == 1  # said once, not once a name


# ── the cache paths ──────────────────────────────────────────────────────


def test_stale_cache_is_extended_incrementally_when_the_overlap_matches(tmp_path):
    closes = list(range(100, 160))  # 60 days
    earlier = date(2026, 9, 2)
    broker = FakeBroker(candles={TOKEN: make_candles(closes[:50], end=earlier - timedelta(days=1))})
    store(broker, tmp_path, today=earlier).get(TOKEN, days=30)  # warm the cache up to 1 Sep

    broker.candles[TOKEN] = make_candles(closes, end=YESTERDAY)  # history unchanged, ten new days
    broker.calls.clear()
    s = store(broker, tmp_path)
    df = s.get(TOKEN, days=30)

    assert list(df["close"])[-3:] == [157, 158, 159]
    ((_, (_, start, end, _)),) = fetches(broker)
    assert end == YESTERDAY and start == date(2026, 9, 1) - timedelta(days=30)
    cached = pd.read_csv(s.cache_dir / f"{TOKEN}.csv")
    assert len(cached) == 60 and cached["close"].is_monotonic_increasing


def test_overlap_mismatch_invalidates_and_refetches_everything(tmp_path, caplog):
    closes = list(range(100, 150))
    earlier = date(2026, 9, 2)
    broker = FakeBroker(candles={TOKEN: make_candles(closes, end=earlier - timedelta(days=1))})
    store(broker, tmp_path, today=earlier).get(TOKEN, days=30)

    # A 1:2 split rewrote history: every old close is halved, and there are new days.
    split = [c / 2 for c in closes] + [76, 77, 78]
    broker.candles[TOKEN] = make_candles(split, end=YESTERDAY)
    broker.calls.clear()
    s = store(broker, tmp_path)
    with caplog.at_level("WARNING", logger="stocks_on_the_move.candles"):
        df = s.get(TOKEN, days=30)

    assert "corporate action" in caplog.text
    assert len(fetches(broker)) == 2  # the validation fetch, then the full re-fetch
    assert list(df["close"])[-3:] == [76, 77, 78]
    assert df["close"].max() < 100
    assert checklist(s) == [str(TOKEN)]  # named once, and only after the re-fetch


def test_a_split_on_a_name_already_checked_today_waits_for_the_next_date(tmp_path):
    """The cost ADR-037 accepts: what Kite changes after the day's check is not seen until the date changes."""
    closes = list(range(100, 150))
    broker = FakeBroker(candles={TOKEN: make_candles(closes, end=YESTERDAY)})
    store(broker, tmp_path).get(TOKEN, days=30)
    broker.candles[TOKEN] = make_candles([c / 2 for c in closes], end=YESTERDAY)
    broker.calls.clear()

    assert store(broker, tmp_path).get(TOKEN, days=30)["close"].max() == 149  # the same date: the morning's file
    assert fetches(broker) == []
    assert store(broker, tmp_path, today=TOMORROW).get(TOKEN, days=30)["close"].max() < 100  # the next: refetched


def test_empty_cache_file_is_deleted_and_refetched(tmp_path, caplog):
    broker = FakeBroker(candles={TOKEN: make_candles([1, 2, 3], end=YESTERDAY)})
    s = store(broker, tmp_path)
    s.cache_dir.mkdir(parents=True)
    (s.cache_dir / f"{TOKEN}.csv").write_text("")

    with caplog.at_level("WARNING", logger="stocks_on_the_move.candles"):
        df = s.get(TOKEN, days=5)

    assert "empty" in caplog.text
    assert list(df["close"]) == [1, 2, 3]


def test_an_empty_cache_file_is_refetched_even_when_the_checklist_names_the_token(tmp_path):
    broker = FakeBroker(candles={TOKEN: make_candles([1, 2, 3], end=YESTERDAY)})
    s = store(broker, tmp_path)
    s.get(TOKEN, days=5)
    (s.cache_dir / f"{TOKEN}.csv").write_text("")  # the file was damaged after its check

    assert list(store(broker, tmp_path).get(TOKEN, days=5)["close"]) == [1, 2, 3]


def test_no_data_at_all_returns_an_empty_frame_and_writes_nothing(tmp_path):
    s = store(FakeBroker(), tmp_path)
    df = s.get(TOKEN, days=5)
    assert df.empty
    assert not (s.cache_dir / f"{TOKEN}.csv").exists()


@pytest.mark.parametrize("days", [5, 100])
def test_slice_returns_only_the_requested_window(tmp_path, days):
    broker = FakeBroker(candles={TOKEN: make_candles(list(range(300)), end=TODAY)})
    s = store(broker, tmp_path)
    df = s.get(TOKEN, days=days)
    window_start = YESTERDAY - timedelta(days=days + max(days // 2, 75))
    assert min(days_of(df)) >= window_start
    assert max(days_of(df)) == YESTERDAY


def test_default_today_is_the_ist_date(tmp_path):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    s = CandleStore(FakeBroker(), tmp_path / "candles")
    assert s._today() == datetime.now(ZoneInfo("Asia/Kolkata")).date()
