"""Tests for the shares in the account that are not the strategy's (ADR-053): the record, and what a run asks of it.

What a run does with the record is in ``test_outside_run.py`` and the
command that writes it in ``test_confirm_outside.py``. Every name, ISIN and
client id here is made up, and the account is ``FakeBroker``'s.
"""

from __future__ import annotations

import io
import json
import logging
import os
import stat
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from kiteconnect.exceptions import TokenException

from fakes import FakeBroker
from stocks_on_the_move import backtest as bt
from stocks_on_the_move import files, kite_auth, ledger, momentum, outside
from stocks_on_the_move.broker import KiteBroker, PaperBroker
from stocks_on_the_move.ledger import OUTSIDE_MARK, load_state, read_state, save_state, write_portfolio
from stocks_on_the_move.outside import Entry, OutsideRecord, OutsideRecordError, needed, read_record, write_record
from stocks_on_the_move.pipeline import resize_positions, run
from stocks_on_the_move.universe import StaticUniverse
from test_reconcile import DRIFTS, LISTED, LOG, bull_market

MINE = Entry("INE999000017", "OWNED", "OWNED", date(2026, 12, 30))
ALSO = Entry("INE999000025", "M&M-X", "", date(2026, 12, 31))
RECORD = OutsideRecord("FAKE01", (MINE, ALSO))


def record_path(ctx) -> Path:
    return Path(ctx.settings.outside_holdings_file)


def live(make_context, broker: FakeBroker | None = None, **overrides):
    settings = {"allow_kite_execution": True, "artifacts": True, "cut_off_pct": 0.6, "reconcile": "warn"}
    ctx = make_context(broker or bull_market(DRIFTS), **(settings | overrides))
    ctx.universe = StaticUniverse(DRIFTS, LISTED)
    return ctx


# ── the file ─────────────────────────────────────────────────────────────
def test_a_record_is_read_as_it_was_written_and_is_its_owners_alone(tmp_path):
    path = tmp_path / "new" / "outside_holdings.json"
    old_umask = os.umask(0o022)
    try:
        write_record(path, RECORD)
    finally:
        os.umask(old_umask)
    assert read_record(path) == OutsideRecord("FAKE01", (ALSO, MINE))  # by symbol
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text()) == {
        "version": 1,
        "account": "FAKE01",
        "holdings": [
            {"isin": "INE999000025", "symbol": "M&M-X", "nse_symbol": "", "confirmed": "2026-12-31"},
            {"isin": "INE999000017", "symbol": "OWNED", "nse_symbol": "OWNED", "confirmed": "2026-12-30"},
        ],
    }
    write_record(path, OutsideRecord("FAKE01"))
    assert read_record(path) == OutsideRecord("FAKE01", ())  # an empty one is a record too
    assert [p.name for p in path.parent.iterdir()] == ["outside_holdings.json"]


def test_nothing_there_is_no_record_and_a_repr_shows_nothing_of_one(tmp_path):
    assert read_record(tmp_path / "outside_holdings.json") is None
    assert repr(RECORD) == "OutsideRecord()"


def broken(**changes) -> str:
    data = json.loads(RECORD.to_json())
    data.update(changes)
    return json.dumps({k: v for k, v in data.items() if v is not None})


def with_entry(**changes) -> str:
    entry = {"isin": "INE999000017", "symbol": "OWNED", "nse_symbol": "", "confirmed": "2026-12-30"} | changes
    return broken(holdings=[{k: v for k, v in entry.items() if v is not None}])


@pytest.mark.parametrize(
    "text",
    [
        "",
        "{not json",
        "[]",
        "null",
        RECORD.to_json()[:-20],  # cut short
        broken(version=2),
        broken(version=True),
        broken(version=None),
        broken(account=""),
        broken(account=" "),
        broken(account=7),
        broken(holdings={}),
        broken(holdings=None),
        broken(note="more than a record has"),
        broken(holdings=["INE999000017"]),
        with_entry(isin=None),
        with_entry(isin=""),
        with_entry(isin="ine999000017"),
        with_entry(isin="INE99900001"),
        with_entry(isin="INE999000017 "),
        with_entry(symbol=""),
        with_entry(symbol=None),
        with_entry(symbol=5),
        with_entry(nse_symbol="A B"),
        with_entry(confirmed="yesterday"),
        with_entry(quantity="5"),
        broken(holdings=json.loads(RECORD.to_json())["holdings"][:1] * 2),  # one ISIN twice
        RECORD.to_json().replace('"account": "FAKE01"', '"account": "FAKE01", "account": "FAKE02"'),
        "[" * 100_000,
    ],
)
def test_what_is_not_exactly_a_record_is_an_error_that_quotes_none_of_it(tmp_path, text):
    path = tmp_path / "outside_holdings.json"
    path.write_text(text)
    with pytest.raises(OutsideRecordError, match="cannot be read as the record of outside holdings") as raised:
        read_record(path)
    assert "INE999" not in str(raised.value) and "FAKE" not in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__


def test_what_is_no_regular_file_is_no_record(tmp_path):
    real = tmp_path / "elsewhere.json"
    write_record(real, RECORD)
    link = tmp_path / "outside_holdings.json"
    link.symlink_to(real)
    with pytest.raises(OutsideRecordError):
        read_record(link)
    link.unlink()
    link.mkdir()
    with pytest.raises(OutsideRecordError):
        read_record(link)
    link.rmdir()
    link.write_bytes(b"\xff\xfe")
    with pytest.raises(OutsideRecordError):
        read_record(link)


@pytest.mark.parametrize(
    "record",
    [
        OutsideRecord("FAKE01", (MINE, MINE)),
        OutsideRecord("FAKE01", (MINE, replace(ALSO, isin=MINE.isin))),
        OutsideRecord("FAKE01", (replace(MINE, isin=""),)),
        OutsideRecord("FAKE01", (replace(MINE, symbol=""),)),
        OutsideRecord("", (MINE,)),
    ],
)
def test_what_the_reader_would_not_take_is_not_written(tmp_path, record):
    path = tmp_path / "outside_holdings.json"
    write_record(path, RECORD)
    before = path.read_bytes()
    with pytest.raises(ValueError):
        write_record(path, record)
    assert path.read_bytes() == before and [p.name for p in tmp_path.iterdir()] == ["outside_holdings.json"]


def test_a_write_cut_short_leaves_the_record_that_was_there(tmp_path, monkeypatch):
    path = tmp_path / "outside_holdings.json"
    write_record(path, RECORD)
    before = path.read_bytes()

    def full(fd):
        raise OSError("no space left")

    monkeypatch.setattr(files.os, "fsync", full)
    with pytest.raises(OSError):
        write_record(path, OutsideRecord("FAKE01"))
    assert path.read_bytes() == before and [p.name for p in tmp_path.iterdir()] == ["outside_holdings.json"]


# ── what a run asks of it ────────────────────────────────────────────────
MODES: dict[str, dict[str, Any]] = {
    "live": {},
    "plan": {"plan_only": True},
    "kill": {"kill_switch": True},
    "planned kill": {"kill_switch": True, "plan_only": True},
}


def test_without_a_record_or_a_mark_there_is_none_and_the_run_goes_on(make_context):
    for mode, overrides in MODES.items():
        assert needed(live(make_context, **overrides)) is None, mode


@pytest.mark.parametrize("overrides", MODES.values(), ids=MODES)
def test_a_record_of_this_account_is_what_the_run_goes_by(make_context, overrides, caplog):
    ctx = live(make_context, **overrides)
    write_record(record_path(ctx), RECORD)
    with caplog.at_level(logging.DEBUG, logger=LOG):
        assert needed(ctx) == OutsideRecord("FAKE01", (ALSO, MINE))
    assert "There is a record of outside holdings, and it is this account's" in caplog.text
    assert "OWNED" not in caplog.text and "INE999" not in caplog.text and "FAKE01" not in caplog.text


def unreadable(ctx) -> None:
    record_path(ctx).write_text("{")


def anothers(ctx) -> None:
    write_record(record_path(ctx), replace(RECORD, account="FAKE02"))


def unnamed(ctx) -> None:
    write_record(record_path(ctx), RECORD)
    ctx.broker.account_id = ""


def gone(ctx) -> None:
    save_state(ctx.settings.state_file, {OUTSIDE_MARK: True})


def state_unreadable(ctx) -> None:
    Path(ctx.settings.state_file).write_text("{not json")


UNRELIABLE = {
    "unreadable": (unreadable, "cannot be read as the record"),
    "another account's": (anothers, "is the record of another account"),
    "an account not known": (unnamed, "did not say whose account this is"),
    "gone": (gone, "is not there, and"),
    "a state that does not say": (state_unreadable, "does not say whether there is a record"),
}


@pytest.mark.parametrize("overrides", MODES.values(), ids=MODES)
@pytest.mark.parametrize("spoil, says", UNRELIABLE.values(), ids=UNRELIABLE)
def test_a_record_that_cannot_be_relied_on_ends_the_run_before_anything_is_booked_or_sent(
    make_context, caplog, overrides, spoil, says
):
    broker = bull_market(DRIFTS)
    ctx = live(make_context, broker, env_cashflow=5_000.0, **overrides)
    write_portfolio(ctx.settings.portfolio_file, {"AAA": 10, "EEE": 7})
    spoil(ctx)
    with caplog.at_level(logging.INFO, logger=LOG), pytest.raises(OutsideRecordError, match=says):
        run(ctx)
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1 and says in errors[0] and "Nothing is sent and nothing is booked" in errors[0]
    assert "FAKE0" not in caplog.text and "OWNED" not in caplog.text
    assert broker.orders == [] and not any(name in {"holdings", "funds"} for name, _ in broker.calls)
    assert not Path(ctx.settings.cash_ledger_file).exists() and not Path(ctx.settings.out_file).exists()


def test_a_record_with_a_state_file_that_cannot_be_read_is_still_the_record(make_context):
    ctx = live(make_context)
    write_record(record_path(ctx), RECORD)
    state_unreadable(ctx)
    assert needed(ctx) is not None


def test_a_paper_run_and_a_plan_of_one_ask_for_no_record(make_context):
    for planned in (False, True):
        for spoil in (unreadable, anothers, gone):
            ctx = live(make_context, allow_kite_execution=False, plan_only=planned)
            spoil(ctx)
            assert needed(ctx) is None
            record_path(ctx).unlink(missing_ok=True)
            Path(ctx.settings.state_file).unlink(missing_ok=True)
    state_unreadable(ctx)
    assert needed(ctx) is None  # the plan writes no state
    with pytest.raises(OutsideRecordError, match="does not say whether there is a record"):
        needed(live(make_context, allow_kite_execution=False))  # the paper run does, and would lose a mark


def test_a_replay_looks_in_its_own_directory_and_asks_nothing(make_settings, tmp_path):
    own = make_settings(allow_kite_execution=True)
    replay = bt._sim_settings(own, tmp_path / "replay", 100_000.0)
    assert replay.outside_holdings_file == str(tmp_path / "replay" / "outside_holdings.json")
    assert not outside.applies(replay) and replay.plan_only


# ── the mark ─────────────────────────────────────────────────────────────
def test_a_rebalance_keeps_the_mark_and_sets_it_where_there_is_a_record_without_one(make_context):
    ctx = make_context(resize_after_days=1)
    save_state(ctx.settings.state_file, {"note": "kept"})
    resize_positions(ctx, bull=True)
    assert OUTSIDE_MARK not in read_state(ctx.settings.state_file)  # there is no record, and never was one

    ctx = make_context(resize_after_days=1)
    save_state(ctx.settings.state_file, {OUTSIDE_MARK: True, "note": "kept"})
    resize_positions(ctx, bull=True)
    state = read_state(ctx.settings.state_file)
    assert (state[OUTSIDE_MARK], state["note"]) == (True, "kept") and "last_resize_date" in state

    ctx = make_context(resize_after_days=1)
    write_record(record_path(ctx), RECORD)
    Path(ctx.settings.state_file).write_text("{not json")
    resize_positions(ctx, bull=True)
    assert read_state(ctx.settings.state_file)[OUTSIDE_MARK] is True


def oversized(make_context, **overrides):
    """A run due a rebalance, with a holding far over its size: the rebalance would sell of it."""
    broker = bull_market(DRIFTS)
    ctx = live(make_context, broker, **overrides)
    ctx.portfolio.positions, ctx.portfolio.cash = {"AAA": 5_000}, 1_000.0
    return ctx, broker


def no_rebalance(ctx, broker, caplog) -> bool:
    with caplog.at_level(logging.WARNING, logger=LOG):
        resize_positions(ctx, bull=True)
    run_json = json.loads((ctx.artifacts.path / "run.json").read_text())
    return "No size rebalance" in caplog.text and run_json["resize_performed"] is False and broker.orders == []


@pytest.mark.parametrize("recorded", [False, True])
def test_a_rebalance_that_cannot_be_recorded_is_not_made_and_the_mark_stays_where_it_is(
    make_context, monkeypatch, caplog, recorded
):
    ctx, broker = oversized(make_context, allow_kite_execution=False)
    state = Path(ctx.settings.state_file)
    save_state(str(state), {OUTSIDE_MARK: True})
    if recorded:
        write_record(record_path(ctx), RECORD)
    before = state.read_bytes()
    assert needed(ctx) is None  # a paper run: the state could be read, and it asks for no record

    def refused(path, **kwargs):
        raise PermissionError(13, "not now")

    with monkeypatch.context() as once:
        once.setattr(ledger, "read_regular", refused)
        assert no_rebalance(ctx, broker, caplog)
    assert state.read_bytes() == before
    resize_positions(ctx, bull=True)  # what it would have done, had the file been read
    assert [order.symbol for order in broker.orders] == ["AAA"]


@pytest.mark.parametrize("recorded", [False, True])
@pytest.mark.parametrize("linked", [False, True])
def test_a_pipe_in_the_state_files_place_is_no_state_and_holds_nobody(make_context, caplog, linked, recorded):
    ctx, broker = oversized(make_context)
    state = Path(ctx.settings.state_file)
    pipe = state.with_name("pipe") if linked else state
    os.mkfifo(pipe)
    if linked:
        state.symlink_to(pipe)
    if recorded:
        write_record(record_path(ctx), RECORD)
        assert needed(ctx) is not None
    else:
        with pytest.raises(OutsideRecordError, match="does not say whether there is a record"):
            needed(ctx)
    assert load_state(str(state)) == {}
    assert no_rebalance(ctx, broker, caplog)
    assert stat.S_ISFIFO(state.stat().st_mode) and state.is_symlink() is linked  # nor is it written over


def test_a_state_file_that_is_a_link_is_written_where_it_points_and_a_link_to_nothing_is_no_answer(make_context):
    ctx = live(make_context)
    state, real = Path(ctx.settings.state_file), Path(ctx.settings.state_file).with_name("elsewhere.json")
    state.symlink_to(real)
    with pytest.raises(OutsideRecordError, match="does not say whether there is a record"):
        needed(ctx)
    save_state(str(state), {OUTSIDE_MARK: True})
    assert state.is_symlink() and read_state(str(real)) == {OUTSIDE_MARK: True}
    with pytest.raises(OutsideRecordError, match="is not there, and"):
        needed(ctx)


def test_a_state_write_cut_short_leaves_the_state_that_was_there(tmp_path, monkeypatch):
    path = tmp_path / "strategy_state.json"
    save_state(str(path), {OUTSIDE_MARK: True})

    def full(fd):
        raise OSError("no space left")

    monkeypatch.setattr(files.os, "fsync", full)
    with pytest.raises(OSError):
        save_state(str(path), {OUTSIDE_MARK: True, "last_resize_date": "2026-12-30"})
    assert load_state(str(path)) == {OUTSIDE_MARK: True}


# ── the lock ─────────────────────────────────────────────────────────────
def test_a_run_waits_for_the_command_and_then_ends_and_a_plan_does_not_ask(make_context, monkeypatch, caplog):
    monkeypatch.setattr(files, "LOCK_WAIT_S", 0.05)
    for allowed in (True, False):  # a paper run writes the state file too
        ctx = live(make_context, allow_kite_execution=allowed, env_cashflow=5_000.0)
        with outside.exclusively(ctx.settings):
            with pytest.raises(OutsideRecordError, match="could not be locked"):
                run(ctx)
            run(live(make_context, allow_kite_execution=allowed, plan_only=True))
        assert not Path(ctx.settings.cash_ledger_file).exists()
    assert "Nothing is sent and nothing is booked" in caplog.text


def test_the_command_does_not_get_in_while_a_run_goes_on_and_two_runs_do_not_keep_each_other_out(
    make_context, monkeypatch
):
    monkeypatch.setattr(files, "LOCK_WAIT_S", 0.05)
    ctx = live(make_context)
    seen = []

    class Watching(StaticUniverse):
        def symbols(self):
            with outside.beside_the_command(ctx.settings):  # another run
                seen.append("run")
            with pytest.raises(OutsideRecordError), outside.exclusively(ctx.settings):
                seen.append("the command got in")
            return super().symbols()

    ctx.universe = Watching(DRIFTS, LISTED)
    run(ctx)
    assert seen == ["run"]
    with outside.exclusively(ctx.settings):  # and the run let go of it at its end
        pass


def test_a_run_that_fails_lets_go_of_the_lock_and_a_lock_that_cannot_be_made_ends_it(make_context, monkeypatch):
    monkeypatch.setattr(files, "LOCK_WAIT_S", 0.05)
    ctx = live(make_context)
    unreadable(ctx)
    with pytest.raises(OutsideRecordError):
        run(ctx)
    with outside.exclusively(ctx.settings):
        pass
    outside.lock_path(ctx.settings).unlink()
    outside.lock_path(ctx.settings).mkdir()
    with pytest.raises(OutsideRecordError, match=r"could not be locked \(IsADirectoryError\)"):
        run(ctx)


def test_a_first_run_makes_the_directory_the_lock_is_in(make_context, tmp_path):
    fresh = tmp_path / "fresh" / "runs"
    run(live(make_context, state_files=False, runs_dir=fresh, allow_kite_execution=False, artifacts=False))
    assert (fresh / "outside_holdings.json.lock").is_file() and not (fresh / "outside_holdings.json").exists()


# ── whose account it is ──────────────────────────────────────────────────
class Kite:
    def __init__(self, profile, session=None):
        self._profile, self._session = profile, session
        self.asked = 0

    def login_url(self):
        return "https://kite.example/connect/login"

    def set_access_token(self, token):
        pass

    def profile(self):
        self.asked += 1
        if isinstance(self._profile, Exception):
            raise self._profile
        return self._profile

    def generate_session(self, request_token, api_secret):
        return self._session


def log_in(tmp_path, monkeypatch, kite, *, cached: str | None) -> tuple[list[str], int]:
    """What ``authenticate`` said of the account, and how often it asked for the profile."""
    settings = kite_auth.AuthSettings(tmp_path / "session.json", 0, False)
    now = kite_auth.ist_now()
    if cached is not None:
        kite_auth.save_session(settings.session_file, kite_auth.SessionRecord("key", "token", cached, now, "manual"))
    monkeypatch.setattr(kite_auth, "_obtain_request_token", lambda *args: ("request", "manual"))
    said: list[str] = []
    kite_auth.authenticate(
        "key",
        "secret",
        settings=settings,
        kite_factory=lambda api_key: kite,
        now=lambda: now,
        stdin=io.StringIO(),
        identified=said.append,
    )
    return said, kite.asked


@pytest.mark.parametrize(
    "profile, cached, says",
    [
        ({"user_id": "AB1234"}, "AB1234", "AB1234"),
        ({"user_id": "AB1234"}, "", "AB1234"),  # a session saved without one: Kite's answer says it now
        ({"user_id": "AB1234"}, "ZZ9999", ""),  # neither is taken for the account's
        ({"user_id": " AB1234 "}, " AB1234", "AB1234"),  # blanks around it are no part of it
        (None, "AB1234", ""),  # the cached id alone is no answer of Kite's
        ({}, "AB1234", ""),
        ({"user_id": None}, "AB1234", ""),
        ({"user_id": 1234}, "AB1234", ""),
    ],
)
def test_a_cached_session_is_the_account_kite_names_now_and_no_call_is_added(
    tmp_path, monkeypatch, caplog, profile, cached, says
):
    with caplog.at_level(logging.WARNING, logger=LOG):
        assert log_in(tmp_path, monkeypatch, Kite(profile), cached=cached) == ([says], 1)
    assert "AB1234" not in caplog.text and "ZZ9999" not in caplog.text


@pytest.mark.parametrize(
    "answer, says",
    [({"user_id": "AB1234"}, "AB1234"), ({"user_id": " AB1234 "}, "AB1234"), ({}, ""), ({"user_id": None}, "")],
)
def test_a_fresh_login_is_the_account_the_login_named(tmp_path, monkeypatch, answer, says):
    session = {"access_token": "fresh"} | answer
    assert log_in(tmp_path, monkeypatch, Kite(None, session), cached=None) == ([says], 0)
    # what was saved is what the next run holds Kite's answer against
    saved = kite_auth.load_session(tmp_path / "session.json")
    assert saved is not None and saved.user_id == says
    # and a cached session that turned out dead says nothing of its own
    dead = Kite(TokenException("no"), session)
    assert log_in(tmp_path, monkeypatch, dead, cached="ZZ9999") == ([says], 1)


def test_the_broker_a_run_gets_says_whose_account_it_is_paper_or_not(make_settings, monkeypatch):
    def login(key, secret, settings, identified):
        identified("AB1234")
        return object()

    monkeypatch.setattr(momentum.kite_auth, "authenticate", login)
    kite = momentum.authenticate(make_settings())
    assert isinstance(kite, KiteBroker) and kite.account() == PaperBroker(kite).account() == "AB1234"
    monkeypatch.setattr(momentum.kite_auth, "authenticate", lambda *args, **kwargs: object())
    assert momentum.authenticate(make_settings()).account() == ""
