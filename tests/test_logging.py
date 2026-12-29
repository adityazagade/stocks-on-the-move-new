"""Logging at entry, two handler levels, the WARNING promotions (ADR-015); whose words a line may carry (ADR-050)."""

from __future__ import annotations

import json
import logging
import traceback
from collections.abc import Callable
from datetime import datetime

import pytest
from kiteconnect.exceptions import KiteException, NetworkException, PermissionException, TokenException
from pydantic import ValidationError

from fakes import LAST_SESSION, FakeBroker, trending_closes
from stocks_on_the_move import egress, momentum, pipeline
from stocks_on_the_move import logging_setup as ls
from stocks_on_the_move.broker import BrokerError, Instrument, KiteBroker, PaperBroker
from stocks_on_the_move.context import IST, RunContext
from stocks_on_the_move.indicators import SnapshotError
from stocks_on_the_move.kite_auth import LoginError
from stocks_on_the_move.ledger import init_cash_balance
from stocks_on_the_move.pipeline import gather_snapshots, rank_step, resize_positions, run
from stocks_on_the_move.rules import SizingError
from stocks_on_the_move.settings import Settings
from stocks_on_the_move.universe import StaticUniverse
from test_broker import KITES_ERRORS, MARKER, FakeKite, installed_client
from test_broker import broker as kite_broker
from test_pipeline import DRIFTS, bull_market, read_table


@pytest.fixture
def clean_package_logger():
    """Leave the package logger as we found it: tests must not configure it for each other."""
    logger = ls.package_logger()
    before = (logger.level, list(logger.handlers))
    yield logger
    for handler in list(logger.handlers):
        if handler not in before[1]:
            logger.removeHandler(handler)
            handler.close()
    logger.setLevel(before[0])


def test_configure_logging_is_idempotent_and_leaves_root_alone(clean_package_logger):
    root_handlers = list(logging.getLogger().handlers)
    first = ls.configure_logging("INFO")
    second = ls.configure_logging("warning")
    assert first is second
    assert ls.console_handler() is first
    assert first.level == logging.WARNING
    assert clean_package_logger.level == logging.DEBUG  # the file handler needs everything
    assert [h for h in clean_package_logger.handlers if getattr(h, "_sotm_console", False)] == [first]
    assert logging.getLogger().handlers == root_handlers


def test_log_level_setting_is_validated_and_upper_cased():
    assert Settings.from_values(kite_api_key="k", kite_api_secret="s", log_level="debug").log_level == "DEBUG"
    assert Settings.from_values(kite_api_key="k", kite_api_secret="s").log_level == "INFO"
    with pytest.raises(ValidationError, match="log_level"):
        Settings.from_values(kite_api_key="k", kite_api_secret="s", log_level="LOUD")


def test_a_swallowed_ranking_error_is_a_warning_naming_symbol_and_type(make_context, caplog):
    class BrokenBroker(FakeBroker):
        def historical_data(self, *args, **kwargs):
            raise RuntimeError("boom")

    broker = BrokenBroker()
    broker.add_equity("X", 1, [1.0], end=LAST_SESSION)
    ctx = make_context(broker)
    with caplog.at_level(logging.WARNING, logger="stocks_on_the_move.pipeline"):
        rank_step(ctx, broker.instruments("NSE"))
    assert "X skipped – RuntimeError" in caplog.text and "boom" not in caplog.text  # its type alone (ADR-050)


def test_a_size_error_in_resize_is_a_warning(make_context, caplog):
    ctx = make_context()
    init_cash_balance(ctx)
    ctx.portfolio.positions = {"GHOST": 5}  # no instrument, no candles: size_position raises
    with caplog.at_level(logging.WARNING, logger="stocks_on_the_move.pipeline"):
        resize_positions(ctx, bull=True)
    assert "size calc error GHOST – KeyError" in caplog.text


def test_rate_limit_backoff_is_a_warning_with_the_attempt(caplog):
    class Kite:
        calls = 0

        def ltp(self, keys):
            self.calls += 1
            if self.calls == 1:
                raise NetworkException("Too many requests", code=429)
            return {"NSE:TCS": {"last_price": 1.0}}

    broker = KiteBroker(
        Kite(),
        min_interval=0.0,
        historical_interval=0.0,
        quote_interval=0.0,
        max_retries=3,
        sleep=lambda _: None,
        uniform=lambda a, b: 0.0,
    )
    with caplog.at_level(logging.WARNING, logger="stocks_on_the_move.broker"):
        broker.ltp(["NSE:TCS"])
    assert "Kite rate limited on attempt 1/3" in caplog.text


def test_console_at_warning_while_the_run_file_keeps_debug(make_context, clean_package_logger, capsys):
    """Plan step 3, locally: LOG_LEVEL=WARNING shows only warnings; run.log holds DEBUG; no secret anywhere."""
    ls.configure_logging("WARNING")
    broker = PaperBroker(bull_market(DRIFTS))  # its unsent orders are the DEBUG lines a real paper run has
    ctx = make_context(broker, cut_off_pct=0.5, log_level="WARNING", artifacts=True)
    ctx.universe = StaticUniverse(DRIFTS)
    ctx.artifacts.attach_log()

    run(ctx)
    ctx.artifacts.finish("completed")

    console = capsys.readouterr().err
    assert "INFO" not in console and "DEBUG" not in console
    log_text = (ctx.artifacts.path / "run.log").read_text()
    assert "INFO     stocks_on_the_move.pipeline pipeline:" in log_text and "Done. Final" in log_text
    assert "DEBUG    stocks_on_the_move.broker broker:" in log_text and "not sent" in log_text
    for secret in ("test-key", "test-secret"):
        assert secret not in log_text and secret not in console


def test_the_rank_step_stays_quiet_at_warning_when_nothing_is_wrong(make_context, caplog):
    broker = FakeBroker()
    broker.add_equity("GOOD", 1, trending_closes(150, daily=0.002), end=LAST_SESSION)
    ctx = make_context(broker)
    with caplog.at_level(logging.WARNING, logger="stocks_on_the_move.pipeline"):
        rank_step(ctx, broker.instruments("NSE"))
    assert caplog.records == []


# ── whose words a line may carry (ADR-050) ───────────────────────────────
WEDNESDAY = datetime(2026, 9, 16, 10, 0, tzinfo=IST)  # the default TRADING_WEEKDAY


def idle() -> KiteBroker:
    """What a login that works hands ``main()``: a ``KiteBroker`` over a Kite nothing is asked of."""
    b, _ = kite_broker(FakeKite(), interval=0.0)
    return b


@pytest.fixture
def entry_point(monkeypatch, tmp_path, capsys, clean_package_logger):
    """``main()`` on a trading day, with scratch runs and a clean environment; its login and its pipeline are ours.

    ``entry_point.login`` and ``entry_point.pipeline`` are what the two do.
    ``left()`` is everything the run said or wrote: the console, and each
    file of its run directory.
    """
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setenv("KITE_API_KEY", "env-key")
    monkeypatch.setenv("KITE_API_SECRET", "env-secret")
    monkeypatch.setenv("RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("KITE_SESSION_FILE", str(tmp_path / "session.json"))
    monkeypatch.setattr(momentum, "ist_now", lambda: WEDNESDAY)
    monkeypatch.setattr(egress, "fetch_trace", lambda: "ip=203.0.113.10\n")

    class EntryPoint:
        login: Callable[[], KiteBroker] = staticmethod(idle)
        pipeline: Callable[[RunContext], object] = staticmethod(lambda ctx: None)
        console = ""  # what the run printed, once ``left()`` has read it

        def run(self) -> int:
            """``main()``, and the status it left with."""
            try:
                momentum.main()
            except SystemExit as stop:
                return int(stop.code or 0)
            return 0

        def files(self) -> dict[str, str]:
            return {p.name: p.read_text() for p in sorted((tmp_path / "runs").rglob("*")) if p.is_file()}

        def left(self) -> str:
            read = capsys.readouterr()
            self.console = read.out + read.err
            return "\n".join([self.console, *self.files().values()])

        def status(self) -> str:
            return json.loads(self.files()["run.json"])["status"]

    state = EntryPoint()
    monkeypatch.setattr(momentum, "authenticate", lambda settings: state.login())
    monkeypatch.setattr(momentum, "run", lambda ctx: state.pipeline(ctx))
    return state


def raising(error: BaseException) -> Callable[..., object]:
    def fail(*args: object) -> object:
        raise error

    return fail


@pytest.mark.parametrize(("error", "code"), KITES_ERRORS, ids=[e.__name__ for e, _ in KITES_ERRORS])
def test_an_error_of_kites_ends_the_run_by_its_type_and_code_and_its_text_is_nowhere(entry_point, error, code):
    entry_point.pipeline = raising(error(f"{MARKER} said Kite", code=code))

    assert entry_point.run() == 1

    assert entry_point.status() == f"failed:{error.__name__}"
    log = entry_point.files()["run.log"]
    assert f"Run failed: {error.__name__} (code {code})\nTraceback (most recent call last):" in log
    assert "in fail\n" in log and log.rstrip().endswith(f"{error.__name__} (code {code})")  # the frames, then the type
    assert MARKER not in entry_point.left()
    assert f"Run failed: {error.__name__} (code {code})" in entry_point.console  # the console had the line to read


def test_an_error_raised_while_an_answer_is_read_ends_the_run_by_its_type_alone(entry_point):
    kite = FakeKite()
    kite.history["1"] = [{"status": "COMPLETE", "filled_quantity": MARKER}]  # what int() will quote
    b, _ = kite_broker(kite, interval=0.0)
    entry_point.pipeline = lambda ctx: b.order_status("1")

    assert entry_point.run() == 1

    log = entry_point.files()["run.log"]
    assert "Run failed: ValueError\nTraceback (most recent call last):" in log and "in _order_status_from" in log
    assert entry_point.status() == "failed:ValueError"
    assert MARKER not in entry_point.left()


@pytest.mark.parametrize("status", [200, 429])
def test_an_answer_that_will_not_parse_ends_the_run_by_the_clients_code_and_no_word_of_the_body(entry_point, status):
    b = installed_client(status, f'{{"data": {MARKER}'.encode())  # the installed client, and a session of ours
    entry_point.pipeline = lambda ctx: b.profile()

    assert entry_point.run() == 1

    assert "Run failed: DataException (code 502)\n" in entry_point.files()["run.log"]
    assert MARKER not in entry_point.left()


def test_a_login_kite_refused_ends_the_run_by_its_type_and_code(entry_point):
    entry_point.login = raising(TokenException(f"{MARKER} said Kite", code=403))

    assert entry_point.run() == 1

    assert "Run failed: TokenException (code 403)\n" in entry_point.files()["run.log"]
    assert entry_point.status() == "failed:TokenException"
    assert MARKER not in entry_point.left()


def test_a_login_that_could_not_be_made_keeps_its_words_which_are_ours(entry_point):
    entry_point.login = raising(LoginError("no Kite session and no terminal to log in from"))

    assert entry_point.run() == 1

    assert "Run failed: LoginError: no Kite session and no terminal to log in from\n" in entry_point.files()["run.log"]
    assert entry_point.status() == "failed:LoginError"


def test_retries_that_run_out_end_the_run_with_our_words_and_the_last_errors_description(entry_point):
    class Kite(FakeKite):
        def profile(self):
            raise NetworkException(f"{MARKER} too many requests", code=429)

    b, _ = kite_broker(Kite(), retries=2, interval=0.0)
    entry_point.pipeline = lambda ctx: b.profile()

    assert entry_point.run() == 1

    log = entry_point.files()["run.log"]
    ours = "BrokerError: Kite kept answering 'too many requests' through 2 attempts: NetworkException (code 429)"
    assert f"Run failed: {ours}\n" in log and log.rstrip().endswith(ours)
    assert "NetworkException (code 429)\n\nThe above exception was the direct cause of the following" in log
    assert MARKER not in entry_point.left()


def test_every_error_of_a_chain_is_named_by_its_description(entry_point):
    def with_a_cause(ctx):
        try:
            raise PermissionException(f"{MARKER} said Kite", code=403)
        except KiteException as exc:
            raise BrokerError("the read failed") from exc

    def while_handling(ctx):
        try:
            int(MARKER)
        except ValueError:
            raise RuntimeError(f"{MARKER} again")  # noqa: B904  (the point: the context, not a cause)

    entry_point.pipeline = with_a_cause
    assert entry_point.run() == 1
    log = entry_point.files()["run.log"]
    assert "PermissionException (code 403)\n\nThe above exception was the direct cause of the following" in log
    assert "Run failed: BrokerError: the read failed\n" in log
    assert MARKER not in entry_point.left()

    entry_point.pipeline = while_handling
    assert entry_point.run() == 1
    said = entry_point.left()
    assert "ValueError\n\nDuring handling of the above exception, another exception occurred:" in said
    assert "Run failed: RuntimeError\n" in said and MARKER not in said


def everything_under(path) -> str:
    return "\n".join(p.read_text() for p in sorted(path.rglob("*")) if p.is_file())


@pytest.mark.parametrize(("error", "code"), KITES_ERRORS, ids=[e.__name__ for e, _ in KITES_ERRORS])
def test_a_name_kite_refused_is_logged_and_kept_by_its_description_and_the_tables_keep_its_type(
    make_context, caplog, error, code
):
    kites = f"{error.__name__} (code {code})"

    class Refusing(FakeBroker):
        def historical_data(self, *args, **kwargs):
            raise error(f"{MARKER} said Kite", code=code)

    broker = Refusing()
    broker.add_equity("X", 1, [1.0], end=LAST_SESSION)
    ctx = make_context(broker, artifacts=True)
    ctx.artifacts.attach_log()

    with caplog.at_level(logging.DEBUG, logger="stocks_on_the_move"):
        assert rank_step(ctx, broker.instruments("NSE")) == []
        init_cash_balance(ctx)
        ctx.portfolio.positions = {"X": 5}
        resize_positions(ctx, bull=True)
    ctx.artifacts.finish("completed")

    snapshot = ctx.snapshots["X"]
    assert (snapshot.error_type, snapshot.error) == (error.__name__, kites)
    (row,) = read_table(ctx.artifacts.path / "universe.csv")
    assert (row["status"], row["reason"]) == ("excluded", f"error:{error.__name__}")  # the class's name, as it was
    assert f"X skipped – {kites}" in caplog.text
    assert f"size calc error X – {kites}" in caplog.text
    assert MARKER not in caplog.text and MARKER not in everything_under(ctx.artifacts.path)


def test_a_candle_that_cannot_be_read_skips_the_name_by_the_errors_type_alone(make_context, caplog):
    class Kite(FakeKite):
        def historical_data(self, *args, **kwargs):
            return [{"date": "2026-09-15", "open": MARKER, "high": 2, "low": 0.5, "close": 1.5, "volume": 10}]

    b, _ = kite_broker(Kite(), interval=0.0)
    with pytest.raises(ValueError, match=MARKER):  # Python quotes the field it could not read
        b.historical_data(1, LAST_SESSION, LAST_SESSION)
    ctx = make_context(b)

    with caplog.at_level(logging.DEBUG, logger="stocks_on_the_move"):
        gather_snapshots(ctx, [Instrument(1, "TCS", "NSE", "NSE", "EQ")])

    assert (ctx.snapshots["TCS"].error_type, ctx.snapshots["TCS"].error) == ("ValueError", "ValueError")
    assert "TCS skipped – ValueError" in caplog.text and MARKER not in caplog.text


def test_a_size_line_names_an_error_by_what_the_snapshot_kept_or_by_its_description():
    kept = SnapshotError("PermissionException (code 403)")  # what a failed snapshot kept of its cause
    assert pipeline._describe(kept) == "PermissionException (code 403)"
    assert pipeline._describe(SizingError("ATR zero")) == "SizingError: ATR zero"
    assert pipeline._describe(LookupError(f"no snapshot for {MARKER}")) == "LookupError"
    assert pipeline._describe(PermissionException(f"{MARKER} said Kite", code=403)) == "PermissionException (code 403)"


def test_a_name_that_cannot_be_sized_says_why_in_our_own_words(make_context, caplog):
    broker = FakeBroker()
    broker.add_equity("THIN", 1, [10.0, 10.5, 11.0], end=LAST_SESSION)  # too few candles for the ATR
    ctx = make_context(broker)
    init_cash_balance(ctx)
    ctx.portfolio.positions = {"THIN": 5}
    with caplog.at_level(logging.WARNING, logger="stocks_on_the_move.pipeline"):
        resize_positions(ctx, bull=True)
    assert "size calc error THIN – SizingError: Not enough candles for ATR" in caplog.text


def test_an_interrupt_that_lands_while_an_error_of_kites_is_handled_leaves_without_it(entry_point):
    def interrupted(ctx):
        try:
            raise PermissionException(f"{MARKER} said Kite", code=403)
        except KiteException:
            raise KeyboardInterrupt  # noqa: B904  (the point: Ctrl-C while the error is being handled)

    entry_point.pipeline = interrupted

    with pytest.raises(KeyboardInterrupt) as raised:
        momentum.main()

    # what Python prints for an uncaught error is its chain: there must be nothing of Kite's on it
    assert raised.value.__suppress_context__ and raised.value.__cause__ is None
    assert MARKER not in "".join(traceback.format_exception(raised.value))
    assert entry_point.status() == "failed:KeyboardInterrupt"
    assert MARKER not in entry_point.left()
