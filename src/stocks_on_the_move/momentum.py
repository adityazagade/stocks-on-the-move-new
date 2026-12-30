#!/usr/bin/env python3
"""
Weekly momentum portfolio for NSE equities, after Andreas Clenow's "Stocks on the Move".

This is the entry point: ``main()`` loads the settings, applies the weekday
guard, opens the run directory, checks the address the orders would leave
from, logs in, assembles a ``RunContext`` and hands it to ``pipeline.run``.
The strategy itself lives in one module per job (ADR-020):

- ``context.py``     the run context, the portfolio, a fill, the token cache
- ``indicators.py``  strategy constants and the pure computations on prices
- ``rules.py``       regime, filter chain and ranking, exit rules, ATR sizing
- ``execution.py``   prices, order placement, the wait for a fill, booking
- ``pipeline.py``    the twelve steps and ``run(ctx)``
- ``reporting.py``   the artifact tables' columns and row builders
- ``universe.py``    the symbols the strategy may hold
- ``ledger.py``      the portfolio snapshot and the two ledgers

Around them: ``broker.py`` (the Kite adapter and the paper broker, ADR-008),
``candles.py`` (the candle cache), ``settings.py`` (ADR-007), ``kite_auth.py``
(ADR-005), ``artifacts.py`` (ADR-006), ``logging_setup.py`` (ADR-015),
``egress.py`` (the address the orders leave from, ADR-035).

Portfolio CSV format: SYMBOL,QUANTITY (no header). Files, all overridable
through the environment:
- current_portfolio.csv   positions going into the run
- next_portfolio.csv      positions after the run
- cash_ledger.csv         date, amount, note   (+ deposit, - withdrawal)
- trades_ledger.csv       timestamp, side, symbol, qty, price, fees_pct, slippage_pct, cash_delta
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from stocks_on_the_move import egress, kite_auth
from stocks_on_the_move.artifacts import Artifacts, NoArtifacts, RunArtifacts
from stocks_on_the_move.broker import Broker, KiteBroker, PaperBroker, describe, traced
from stocks_on_the_move.candles import CandleStore
from stocks_on_the_move.context import RunContext, ist_now
from stocks_on_the_move.logging_setup import configure_logging
from stocks_on_the_move.pipeline import run
from stocks_on_the_move.settings import Settings, SettingsError

if TYPE_CHECKING:
    from datetime import datetime

logger = logging.getLogger(__name__)


def authenticate(settings: Settings) -> KiteBroker:
    """A Kite session (cached, captured from the redirect, or pasted; ADR-005) behind the Broker protocol."""
    auth = kite_auth.AuthSettings(
        session_file=settings.kite_session_file,
        redirect_port=settings.kite_redirect_port,
        open_browser=settings.kite_open_browser,
        forget_session=settings.kite_forget_session,
    )
    account: list[str] = []  # the client id Kite's answer named, for the record it belongs to (ADR-053)
    kite = kite_auth.authenticate(
        settings.kite_api_key.get_secret_value(),
        settings.kite_api_secret.get_secret_value(),
        settings=auth,
        identified=account.append,
    )
    return KiteBroker(
        kite,
        min_interval=settings.kite_min_interval,
        historical_interval=settings.kite_historical_interval,
        quote_interval=settings.kite_quote_interval,
        max_retries=settings.kite_max_retries,
        account=account[-1] if account else "",
    )


def record_kite_calls(artifacts: Artifacts, kite: KiteBroker) -> None:
    """What the broker asked of Kite, into ``run.json`` and one log line: counts and seconds only (ADR-036)."""
    counts = kite.call_counts()
    artifacts.record(kite_calls=counts)
    made = {kind: c for kind, c in counts.items() if c["requests"]}
    if made:
        logger.info(
            "Kite calls – %s",
            "; ".join(
                f"{kind}: {c['requests']} request(s), {c['rate_limited']} rate-limited, "
                f"{c['connection_retries']} retried after a lost connection, "
                f"{c['seconds_in_requests']:.1f}s in requests, {c['seconds_waiting']:.1f}s waiting"
                for kind, c in made.items()
            ),
        )


def run_mode(settings: Settings) -> str:
    """``plan``, ``kill``, ``paper`` or ``live``: the run directory's suffix."""
    if settings.plan_only:
        return "plan"
    if settings.kill_switch:
        return "kill"
    return "live" if settings.allow_kite_execution else "paper"


def is_trading_day(settings: Settings, now: datetime) -> bool:
    """The weekday guard: the configured weekday only, unless the run is a kill switch or a plan (ADR-022)."""
    return settings.kill_switch or settings.plan_only or now.weekday() == settings.trading_weekday


def main() -> None:
    configure_logging("INFO")  # the package logger, at entry, never at import (ADR-015)

    # 0) Load and validate configuration; a bad value names itself and stops the run
    try:
        settings = Settings.from_env()
    except SettingsError as exc:
        logger.error("%s", exc)
        raise SystemExit(2) from None
    configure_logging(settings.log_level)

    # 1) Run only on the configured weekday in IST (0=Mon; default 2=Wed), before any login
    started = ist_now()
    if not is_trading_day(settings, started):
        logger.info("Not scheduled trading weekday (IST) – abort")
        return

    # Past the guard: this run gets a directory, and its log goes there too (ADR-006)
    artifacts: Artifacts
    try:
        artifacts = RunArtifacts.create(settings.runs_dir, started=started, mode=run_mode(settings), settings=settings)
    except OSError as exc:
        logger.warning(
            "Could not create a run directory under %s (%s); running without artifacts. A live run sends no order "
            "without one: an order needs its row in orders.csv first (ADR-042)",
            settings.runs_dir,
            exc,
        )
        artifacts = NoArtifacts()
    artifacts.attach_log()

    # 1.5) The address the Kite requests leave from, before any login: a run that would send orders
    #      does not start from an unregistered one (ADR-035)
    sends_orders = settings.allow_kite_execution and not settings.plan_only
    check = egress.check_egress(settings.registered_addresses)
    abort = egress.gate(check, sends_orders=sends_orders, kill=settings.kill_switch)
    if check.verdict != "off":
        artifacts.record(egress=check.as_record())
    egress.report(check, abort, sends_orders=sends_orders, kill=settings.kill_switch)
    if abort is not None:
        artifacts.finish(abort)
        raise SystemExit(1)

    kite: KiteBroker | None = None
    failure: BaseException | None = None
    try:
        try:
            kite = authenticate(settings)
            paper = not settings.allow_kite_execution or settings.plan_only  # a plan never reaches the real broker
            broker: Broker = PaperBroker(kite) if paper else kite
            ctx = RunContext(
                settings=settings,
                broker=broker,
                # The run's date is the IST date it started on (ADR-018), and stays that for a run that
                # crosses midnight: every name is decided on candles before the same day (ADR-037)
                candles=CandleStore(broker, settings.cache_dir, today=started.date, refresh=settings.refresh_candles),
                now=ist_now,
                started=started,
                paper=paper,
                artifacts=artifacts,
            )
            run(ctx)
        except (Exception, KeyboardInterrupt) as exc:
            # Only kept here, and dealt with below. Whatever is raised while an error is being handled
            # carries that error with it, and Python prints the two together, text and all: an interrupt
            # or a full disk while a failure of Kite's is reported would print Kite's words (ADR-050)
            failure = exc
        if isinstance(failure, KeyboardInterrupt):
            artifacts.finish("failed:KeyboardInterrupt")
            # A new one, raised where nothing is being handled: the one that came may have landed
            # while an error of Kite's was, and would be printed with it
            raise KeyboardInterrupt
        if failure is not None:
            # By its description and its frames, and never by its text: that may be Kite's, or quote an
            # answer of Kite's that could not be read (ADR-050)
            logger.error("Run failed: %s\n%s", describe(failure), traced(failure))
            artifacts.finish(f"failed:{type(failure).__name__}")
            raise SystemExit(1)
    finally:
        # However the run ended. The run's log file is closed by now, so the line reaches the console only;
        # run.json takes the counts either way (ADR-036)
        if kite is not None:
            record_kite_calls(artifacts, kite)


if __name__ == "__main__":
    main()
