"""The address the Kite requests leave from, and the run that does not start from the wrong one (ADR-035).

No network anywhere: the probe is a fake, and the one test of ``fetch_trace``
replaces ``urlopen``.
"""

from __future__ import annotations

import http.client
import json
import logging
import urllib.error
from collections.abc import Callable
from datetime import datetime, timedelta
from email.message import Message
from ipaddress import ip_address

import pytest

from fakes import FULL_HISTORY, LAST_SESSION, FakeBroker, make_candles, trending_closes
from stocks_on_the_move import egress, momentum, pipeline
from stocks_on_the_move import logging_setup as ls
from stocks_on_the_move.broker import Instrument, KiteBroker
from stocks_on_the_move.candles import CandleStore
from stocks_on_the_move.context import IST, RunContext
from stocks_on_the_move.egress import ABORT_MISMATCH, ABORT_UNKNOWN, EgressCheck, check_egress, gate, report
from stocks_on_the_move.settings import Settings
from stocks_on_the_move.universe import NO_BANDS, StaticUniverse

LOG = "stocks_on_the_move.egress"
REGISTERED = ip_address("203.0.113.10")
SECONDARY = ip_address("2001:db8::10")
ELSEWHERE = ip_address("198.51.100.7")


def trace(ip: str) -> str:
    """The trace page as the edge serves it, with ``ip`` on its line."""
    return f"fl=670f133\nh=api.kite.trade\nip={ip}\nts=1797778671.000\nvisit_scheme=https\ncolo=BOM\nloc=IN\n"


def never() -> str:
    raise AssertionError("the probe must not be made")


# ── reading the page ─────────────────────────────────────────────────────


def test_seen_address_reads_the_ip_line_in_either_family():
    assert egress.seen_address(trace("203.0.113.10")) == REGISTERED
    assert egress.seen_address(trace("2001:db8::10")) == SECONDARY


@pytest.mark.parametrize("text", ["", "h=api.kite.trade\ncolo=BOM\n", "ip=not-an-address\n", "<html>blocked</html>"])
def test_seen_address_is_none_when_the_page_holds_no_address(text):
    assert egress.seen_address(text) is None


def test_fetch_trace_asks_kites_host_and_sends_no_credentials(monkeypatch):
    seen = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, size):
            seen["size"] = size
            return trace("203.0.113.10").encode()

    def fake_urlopen(request, timeout):
        seen["url"], seen["timeout"] = request.full_url, timeout
        seen["headers"] = {name.lower() for name in request.headers}
        return Response()

    monkeypatch.setattr(egress.urllib.request, "urlopen", fake_urlopen)
    assert egress.seen_address(egress.fetch_trace()) == REGISTERED
    assert seen["url"] == "https://api.kite.trade/cdn-cgi/trace"
    assert seen["timeout"] == 5.0
    assert seen["headers"] == {"accept"}  # no Authorization, no Cookie


# ── the verdict ──────────────────────────────────────────────────────────


def test_nothing_registered_is_off_and_makes_no_request():
    assert check_egress((), fetch=never) == EgressCheck("off")


def test_a_match_on_either_registered_address():
    both = (REGISTERED, SECONDARY)
    assert check_egress(both, fetch=lambda: trace("203.0.113.10")) == EgressCheck("match", REGISTERED, both)
    assert check_egress(both, fetch=lambda: trace("2001:db8::10")).verdict == "match"


def test_two_spellings_of_one_ipv6_address_are_equal():
    check = check_egress((SECONDARY,), fetch=lambda: trace("2001:0db8:0000:0000:0000:0000:0000:0010"))
    assert check.verdict == "match"


def test_any_other_address_is_a_mismatch_and_is_named():
    check = check_egress((REGISTERED,), fetch=lambda: trace("198.51.100.7"))
    assert (check.verdict, check.seen, check.registered) == ("mismatch", ELSEWHERE, (REGISTERED,))


def test_a_page_without_an_address_is_unknown():
    check = check_egress((REGISTERED,), fetch=lambda: "h=api.kite.trade\n")
    assert (check.verdict, check.seen, check.detail) == ("unknown", None, "the answer held no address")


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.URLError("timed out"),
        TimeoutError("timed out"),
        http.client.RemoteDisconnected("closed"),  # not an OSError
        ZeroDivisionError("a bug in the probe"),  # even a bug is "unknown", never a crash ahead of a liquidation
    ],
)
def test_a_probe_that_raises_is_unknown_never_an_exception(error):
    def broken() -> str:
        raise error

    check = check_egress((REGISTERED,), fetch=broken)
    assert check.verdict == "unknown"
    assert check.detail == type(error).__name__  # its type, and never its text (ADR-050)


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (urllib.error.HTTPError(egress.TRACE_URL, 403, "SECRET-MARKER", Message(), None), "HTTPError (HTTP 403)"),
        (urllib.error.URLError(TimeoutError("SECRET-MARKER")), "URLError (TimeoutError)"),
        (urllib.error.URLError(ConnectionRefusedError(61, "SECRET-MARKER")), "URLError (ConnectionRefusedError)"),
        (urllib.error.URLError("SECRET-MARKER"), "URLError"),
        (http.client.BadStatusLine("SECRET-MARKER"), "BadStatusLine"),  # it quotes the line the host sent
    ],
    ids=lambda v: v if isinstance(v, str) else type(v).__name__,
)
def test_a_probe_that_fails_says_why_in_no_word_the_host_may_have_written(error, said, caplog):
    def broken() -> str:
        raise error

    check = check_egress((REGISTERED,), fetch=broken)
    with caplog.at_level(logging.DEBUG, logger=LOG):
        report(check, gate(check, sends_orders=True, kill=False), sends_orders=True, kill=False)

    assert check.detail == said
    assert f"Could not establish the address Kite requests leave from ({said})." in caplog.text
    assert "SECRET-MARKER" not in caplog.text


def test_the_run_json_record_holds_strings_only():
    record = check_egress((REGISTERED, SECONDARY), fetch=lambda: trace("198.51.100.7")).as_record()
    assert record == {
        "seen": "198.51.100.7",
        "registered": ["203.0.113.10", "2001:db8::10"],
        "verdict": "mismatch",
    }
    assert json.loads(json.dumps(record)) == record
    assert EgressCheck("unknown", registered=(REGISTERED,)).as_record()["seen"] is None


# ── the gate: every cell of the ADR's table ──────────────────────────────

MATCH = EgressCheck("match", REGISTERED, (REGISTERED,))
MISMATCH = EgressCheck("mismatch", ELSEWHERE, (REGISTERED,))
UNKNOWN = EgressCheck("unknown", registered=(REGISTERED,), detail="URLError: timed out")
OFF = EgressCheck("off")


@pytest.mark.parametrize(
    ("check", "sends_orders", "kill", "expected"),
    [
        # live
        (MATCH, True, False, None),
        (MISMATCH, True, False, ABORT_MISMATCH),
        (UNKNOWN, True, False, ABORT_UNKNOWN),
        (OFF, True, False, None),
        # the kill switch: stopped on the evidence of a mismatch, never because the check could not run
        (MATCH, True, True, None),
        (MISMATCH, True, True, ABORT_MISMATCH),
        (UNKNOWN, True, True, None),
        (OFF, True, True, None),
        # paper and plan send nothing, so nothing stops them
        (MATCH, False, False, None),
        (MISMATCH, False, False, None),
        (UNKNOWN, False, False, None),
        # KILL_SWITCH with ALLOW_KITE_EXECUTION=0 is a kill run that sends nothing
        (MISMATCH, False, True, None),
        (UNKNOWN, False, True, None),
    ],
)
def test_gate(check, sends_orders, kill, expected):
    assert gate(check, sends_orders=sends_orders, kill=kill) == expected


# ── what the run says ────────────────────────────────────────────────────


def levels(caplog) -> set[str]:
    return {record.levelname for record in caplog.records}


def test_off_says_nothing_above_debug(caplog):
    with caplog.at_level(logging.INFO, logger=LOG):
        report(OFF, None, sends_orders=True, kill=False)
    assert caplog.records == []


def test_a_match_is_one_info_line(caplog):
    with caplog.at_level(logging.INFO, logger=LOG):
        report(MATCH, None, sends_orders=True, kill=False)
    assert levels(caplog) == {"INFO"}
    assert "203.0.113.10, a registered address" in caplog.text


def test_a_live_mismatch_names_both_addresses_and_the_remedy(caplog):
    with caplog.at_level(logging.INFO, logger=LOG):
        report(MISMATCH, ABORT_MISMATCH, sends_orders=True, kill=False)
    assert levels(caplog) == {"ERROR"}
    assert "198.51.100.7, which is not a registered address (203.0.113.10)" in caplog.text
    assert "Activate the tunnel and run again. Nothing was sent and nothing was written." in caplog.text
    assert "KILL SWITCH" not in caplog.text


def test_a_kill_mismatch_adds_the_two_other_ways_out(caplog):
    with caplog.at_level(logging.INFO, logger=LOG):
        report(MISMATCH, ABORT_MISMATCH, sends_orders=True, kill=True)
    assert levels(caplog) == {"ERROR"}
    assert "KILL SWITCH not started: nothing was sold." in caplog.text
    assert "run again with it empty" in caplog.text
    assert "sell by hand in Kite" in caplog.text


def test_a_live_unknown_says_why_and_how_to_turn_the_check_off(caplog):
    with caplog.at_level(logging.INFO, logger=LOG):
        report(UNKNOWN, ABORT_UNKNOWN, sends_orders=True, kill=False)
    assert levels(caplog) == {"ERROR"}
    assert "Could not establish the address Kite requests leave from (URLError: timed out)" in caplog.text
    assert "empty KITE_REGISTERED_IPS turns the check off" in caplog.text


def test_a_kill_unknown_is_an_error_that_goes_on(caplog):
    with caplog.at_level(logging.INFO, logger=LOG):
        report(UNKNOWN, None, sends_orders=True, kill=True)
    assert levels(caplog) == {"ERROR"}
    assert "The kill switch goes on regardless" in caplog.text
    assert "not started" not in caplog.text


@pytest.mark.parametrize("check", [MISMATCH, UNKNOWN])
def test_a_run_that_sends_nothing_only_warns(check, caplog):
    with caplog.at_level(logging.INFO, logger=LOG):
        report(check, None, sends_orders=False, kill=False)
    assert levels(caplog) == {"WARNING"}
    assert "a live run from here would not start" in caplog.text


# ── the entry point ──────────────────────────────────────────────────────

WEDNESDAY = datetime(2026, 9, 16, 10, 0, tzinfo=IST)  # the default TRADING_WEEKDAY


class ProfileOnlyKite:
    def profile(self) -> dict:
        return {"user_id": "AB1234"}


def idle_broker() -> KiteBroker:
    """What the stubbed login hands ``main()``: a real ``KiteBroker`` over a Kite that knows one harmless call."""
    return KiteBroker(ProfileOnlyKite(), min_interval=0.0, historical_interval=0.0, quote_interval=0.0, max_retries=1)


@pytest.fixture
def entry(monkeypatch, tmp_path):
    """``main()`` on a trading day with a clean environment, scratch runs, and nothing beyond the gate real.

    ``entry.reached`` lists what ran past the gate; ``entry.probe`` is the page
    the probe returns, or an exception for it to raise. ``entry.login_error``
    makes the login raise, and ``entry.during_run`` is what the stubbed
    pipeline does with its context.
    """
    package = ls.package_logger()
    before = (package.level, list(package.handlers))

    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setenv("KITE_API_KEY", "env-key")
    monkeypatch.setenv("KITE_API_SECRET", "env-secret")
    monkeypatch.setenv("RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("KITE_SESSION_FILE", str(tmp_path / "session.json"))
    monkeypatch.setattr(momentum, "ist_now", lambda: WEDNESDAY)

    class Entry:
        env = monkeypatch
        reached: list[str] = []
        probe: str | Exception = trace("203.0.113.10")
        login_error: Exception | None = None
        during_run: Callable[[RunContext], None] = staticmethod(lambda ctx: None)

        def run_json(self) -> dict:
            (path,) = (tmp_path / "runs").glob("*/*/run.json")
            return json.loads(path.read_text())

    state = Entry()
    state.reached = []

    def fake_probe() -> str:
        if isinstance(state.probe, Exception):
            raise state.probe
        return state.probe

    monkeypatch.setattr(egress, "fetch_trace", fake_probe)

    def fake_login(settings: Settings) -> KiteBroker:
        state.reached.append("login")
        if state.login_error is not None:
            raise state.login_error
        return idle_broker()

    def fake_run(ctx: RunContext) -> None:
        state.reached.append("run")
        state.during_run(ctx)

    monkeypatch.setattr(momentum, "authenticate", fake_login)
    monkeypatch.setattr(momentum, "run", fake_run)
    yield state

    for handler in list(package.handlers):
        if handler not in before[1]:
            package.removeHandler(handler)
            handler.close()
    package.setLevel(before[0])


def test_a_live_run_from_an_unregistered_address_stops_before_the_login(entry):
    entry.env.setenv("KITE_REGISTERED_IPS", "203.0.113.10")
    entry.probe = trace("198.51.100.7")
    with pytest.raises(SystemExit) as stop:
        momentum.main()
    assert stop.value.code == 1
    assert entry.reached == []
    meta = entry.run_json()
    assert meta["status"] == "aborted:egress_ip"
    assert meta["mode"] == "live"
    assert meta["egress"] == {"seen": "198.51.100.7", "registered": ["203.0.113.10"], "verdict": "mismatch"}
    assert meta["settings"]["KITE_REGISTERED_IPS"] == "203.0.113.10"


def test_a_live_run_stops_when_the_address_cannot_be_established(entry):
    entry.env.setenv("KITE_REGISTERED_IPS", "203.0.113.10")
    entry.probe = urllib.error.URLError("timed out")
    with pytest.raises(SystemExit) as stop:
        momentum.main()
    assert stop.value.code == 1
    assert entry.reached == []
    assert entry.run_json()["status"] == "aborted:egress_unknown"


def test_a_live_run_from_a_registered_address_goes_on(entry):
    entry.env.setenv("KITE_REGISTERED_IPS", "203.0.113.10, 2001:db8::10")
    momentum.main()
    assert entry.reached == ["login", "run"]
    assert entry.run_json()["egress"]["verdict"] == "match"


def test_the_run_is_handed_the_moment_that_names_its_directory(entry):
    """The comparison with the broker takes "today" from it, whatever the clock says by then (ADR-042)."""
    seen: list[tuple] = []
    entry.during_run = lambda ctx: seen.append((ctx.started, ctx.artifacts.path.parent.name))
    momentum.main()
    assert seen == [(WEDNESDAY, WEDNESDAY.date().isoformat())]


def test_a_kill_run_stops_on_a_mismatch_and_goes_on_when_the_check_cannot_run(entry):
    entry.env.setenv("KITE_REGISTERED_IPS", "203.0.113.10")
    entry.env.setenv("KILL_SWITCH", "1")
    entry.probe = trace("198.51.100.7")
    with pytest.raises(SystemExit):
        momentum.main()
    assert entry.reached == []

    entry.probe = urllib.error.URLError("timed out")
    momentum.main()
    assert entry.reached == ["login", "run"]


@pytest.mark.parametrize("switch", ["PLAN_ONLY=1", "ALLOW_KITE_EXECUTION=0", "ALLOW_KITE_EXECUTION=0 KILL_SWITCH=1"])
def test_a_run_that_sends_no_orders_reports_the_mismatch_and_goes_on(entry, switch):
    entry.env.setenv("KITE_REGISTERED_IPS", "203.0.113.10")
    for pair in switch.split():
        name, value = pair.split("=")
        entry.env.setenv(name, value)
    entry.probe = trace("198.51.100.7")
    momentum.main()
    assert entry.reached == ["login", "run"]
    assert entry.run_json()["egress"]["verdict"] == "mismatch"


def test_with_nothing_registered_the_run_is_as_before_and_makes_no_request(entry):
    entry.probe = AssertionError("the probe must not be made")
    momentum.main()
    assert entry.reached == ["login", "run"]
    assert "egress" not in entry.run_json()


# ── what the broker did, in run.json (ADR-036) ───────────────────────────


def test_the_brokers_counts_are_recorded_when_the_run_ends(entry, caplog):
    entry.during_run = lambda ctx: ctx.broker.profile()
    with caplog.at_level(logging.INFO, logger="stocks_on_the_move.momentum"):
        momentum.main()
    calls = entry.run_json()["kite_calls"]
    assert set(calls) == {"candles", "quotes", "other"}
    assert calls["other"]["requests"] == 1 and calls["candles"]["requests"] == 0
    assert "Kite calls – other: 1 request(s), 0 rate-limited" in caplog.text
    assert "candles" not in caplog.text  # a kind that made no request is left out of the line


def test_the_brokers_counts_are_recorded_when_the_run_fails(entry):
    def fail(ctx: RunContext) -> None:
        ctx.broker.profile()
        raise RuntimeError("the pipeline broke")

    entry.during_run = fail
    with pytest.raises(SystemExit) as stop:
        momentum.main()
    assert stop.value.code == 1
    meta = entry.run_json()
    assert meta["status"] == "failed:RuntimeError"  # recording the counts does not disturb the outcome
    assert meta["kite_calls"]["other"]["requests"] == 1


def test_a_login_that_fails_leaves_no_counts_and_the_failure_is_the_logins(entry):
    entry.login_error = RuntimeError("no session")
    with pytest.raises(SystemExit) as stop:
        momentum.main()
    assert stop.value.code == 1
    meta = entry.run_json()
    assert meta["status"] == "failed:RuntimeError"
    assert "kite_calls" not in meta


# ── the candle store the entry point builds (ADR-037) ────────────────────


def test_the_candle_store_keeps_the_runs_start_date_when_the_clock_passes_midnight(entry):
    """A download that crosses midnight must not decide half its names on one day more than the rest."""
    clock = [datetime(2026, 9, 16, 23, 50, tzinfo=IST)]
    entry.env.setattr(momentum, "ist_now", lambda: clock[0])
    seen: list = []

    def cross_midnight(ctx: RunContext) -> None:
        clock[0] = datetime(2026, 9, 17, 0, 10, tzinfo=IST)
        assert isinstance(ctx.candles, CandleStore)
        seen.append(ctx.candles._today())

    entry.during_run = cross_midnight
    momentum.main()
    assert seen == [WEDNESDAY.date()]


@pytest.mark.parametrize(("raw", "expected"), [(None, False), ("1", True)])
def test_refresh_candles_reaches_the_candle_store(entry, raw, expected):
    if raw is not None:
        entry.env.setenv("REFRESH_CANDLES", raw)
    seen: list = []
    entry.during_run = lambda ctx: seen.append(ctx.candles._refresh)
    momentum.main()
    assert seen == [expected]


# ── an index read the run will not decide on (ADR-041) ───────────────────


def test_an_index_refresh_kite_answers_with_nothing_fails_the_run_with_exit_status_one(entry, tmp_path):
    """The real pipeline under the real entry point; only the broker, the universe and the bands are stand-ins."""
    index = Instrument(256265, "NIFTY 50", "NSE", "INDICES", "EQ")
    broker = FakeBroker(instruments=[index])
    broker.candles[index.token] = make_candles(trending_closes(260, start=20_000.0, daily=0.001), end=LAST_SESSION)
    broker.add_equity("AAA", 1, trending_closes(FULL_HISTORY), end=LAST_SESSION)
    cache, yesterday = tmp_path / "cache", WEDNESDAY.date() - timedelta(days=1)
    left = CandleStore(broker, cache, today=lambda: yesterday).get(index.token, 260)  # yesterday's run left the file
    assert len(left) >= 200  # enough for a regime, and two days old today: only the missing answer gives it away
    broker.candles[index.token] = []  # today Kite answers the refresh with no rows
    broker.calls.clear()

    def the_real_run(ctx: RunContext) -> None:
        assert isinstance(ctx.candles, CandleStore) and ctx.candles.cache_dir == cache
        ctx.broker = broker
        ctx.candles = CandleStore(broker, cache, today=ctx.candles._today)
        ctx.universe = StaticUniverse(["AAA"])
        ctx.bands = NO_BANDS
        pipeline.run(ctx)

    entry.during_run = the_real_run
    with pytest.raises(SystemExit) as stop:
        momentum.main()

    assert stop.value.code == 1
    meta = entry.run_json()
    assert meta["status"] == "failed:RegimeReadError" and "regime" not in meta
    (run_dir,) = (p.parent for p in (tmp_path / "runs").glob("*/*/run.json"))
    assert not (run_dir / "universe.csv").exists() and not (run_dir / "ranking.csv").exists()
    assert "Index read refused on the 'answered' check" in (run_dir / "run.log").read_text()
    assert broker.orders == []
    assert [c[1][0] for c in broker.calls if c[0] == "historical_data"] == [index.token]  # no stock was read
    assert not (cache / f"checked-{WEDNESDAY.date().isoformat()}.txt").exists()  # so the next run asks again
