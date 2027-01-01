"""The console's routes (ADR-061). ``create_app`` builds it over a configuration; ``main`` serves it on loopback.

Every page is a view over ``runs/``, NSE's files and the settings; the pages
never compute a strategy number. Six acts, each behind the token in
``security.py`` and the Host check, and one at a time: start the command as a
child process in a mode no higher than the environment allows, and bring NSE's
files up to date as another (``launcher.py``); promote the next portfolio, and
append a cash-ledger row (``writes.py``); save a change to the ``.env`` that
was reviewed (``env_edit.py``), and read the file again. A page and an act
take the configuration once and go by it to their end (``configuration.py``).
"""

from __future__ import annotations

import argparse
import asyncio
import calendar
import dataclasses
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import AsyncIterator, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

import uvicorn
from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from stocks_on_the_move.context import ist_now
from stocks_on_the_move.kite_auth import load_session, session_is_live
from stocks_on_the_move.ledger import last_resize_date, load_state
from stocks_on_the_move.settings import SettingsError
from stocks_on_the_move.ui import display, env_edit, nse_files, research, security, writes
from stocks_on_the_move.ui import runs as runs_mod
from stocks_on_the_move.ui.configuration import DECIDE_IF_REAL, Configuration, load
from stocks_on_the_move.ui.envfile import EnvFileError
from stocks_on_the_move.ui.launcher import Child, Launcher, LauncherBusy, Seen
from stocks_on_the_move.ui.runs import TABLE_ORDER, RunInfo, Table
from stocks_on_the_move.ui.settings_view import credentials, setting_groups, unread_names

HERE = Path(__file__).parent
DEFAULT_PORT = 8766
LOOPBACK = "127.0.0.1"
LOOPBACK_HOSTS: tuple[str, ...] = ("127.0.0.1", "localhost")
LIVE_WORD = "LIVE"  # typed by the operator before a live booking run starts
OPEN_ATTEMPTS = 60  # --open polls the port this many times, half a second apart, then gives up quietly (ADR-032)
OPEN_PAUSE = 0.5
NEWEST_BACKTESTS = 4  # chosen when the Research page is opened with no choice (ADR-062)
# The list of pages, grouped by what they are for (ADR-062): the key of its icon and of ``nav``, the address, the name.
NAV_GROUPS: tuple[tuple[str, tuple[tuple[str, str, str], ...]], ...] = (
    ("This week", (("today", "/", "Today"), ("promote", "/promote", "Promote"))),
    ("Account", (("account", "/account", "Account"), ("runs", "/runs", "Runs"))),
    ("Research", (("research", "/research", "Research"), ("data", "/data", "NSE data"))),
    ("Console", (("settings", "/settings", "Settings"),)),
)


TAKE_OUT = "take_out"  # the form's field for a name that is only to be taken out of the file
OLD_PAGE = "This page was drawn before the console's settings last changed, or before it was last started."
DRAWN_UNDER = "X-Console-Drawn-Under"  # the configuration a page was drawn under, on what a part of it asks for
NOT_KEPT = "That review is no longer kept: a newer one, a save or a change to the file took its place. Make it again."
CHANGED_BY_HAND = "The .env was changed since the console read it. Reload it first, and then do this again."


@dataclass
class State:
    """What the console goes by now, and the one change that was reviewed. Replaced under the lock that acts take."""

    configuration: Configuration
    review: env_edit.Review | None = None


def _json_for_html(data: Any) -> str:
    return json.dumps(data).replace("<", "\\u003c")


def _address(request: Request) -> str:
    """Of what was asked for, as it can stand in a header: the path comes decoded, and can hold anything."""
    return quote(request.scope["path"]) + (f"?{request.url.query}" if request.url.query else "")


async def form_fields(request: Request) -> list[tuple[str, str]]:
    """Every field of a form whose names are not known beforehand, in its order."""
    return [(name, value) for name, value in (await request.form()).multi_items() if isinstance(value, str)]


def create_app(
    configuration: Configuration,
    *,
    now: Callable[[], datetime] = ist_now,
    allowed_hosts: Sequence[str] = LOOPBACK_HOSTS,
    launcher: Launcher | None = None,
) -> FastAPI:
    """The console, going by ``configuration`` to begin with; ``allowed_hosts`` is the Host header check (ADR-031)."""
    app = FastAPI(title="Stocks on the Move console", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(allowed_hosts))
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    launcher = launcher if launcher is not None else Launcher(now=now)
    page_globals: dict[str, Any] = {
        "nav_groups": NAV_GROUPS,
        "columns_of": display.columns,
        "cells_of": display.cells,
        "one_cell": display.one_cell,
        "table_names": TABLE_ORDER,
        "token_field": security.FIELD,
    }
    templates.env.globals.update(page_globals)
    templates.env.filters.update(money=display.money, clock=display.clock, short_path=display.short_path)
    state = State(configuration)
    acting = threading.RLock()  # every POST that acts holds it from before its first check until it has acted

    def in_force() -> Configuration:
        """The configuration as a page or an act is to go by it, once and to its end (ADR-061).

        Where the file does not read as it did, a save may be between its two
        steps, so the lock is waited for. Where no save came between, the file
        was another one, and that stands even if it is the old one again.
        """
        c = state.configuration
        while not (c.file_changed or c.file_is_as_read()):
            with acting:
                c = noticed() if state.configuration is c else state.configuration
        return c

    def noticed() -> Configuration:
        """With the lock held: the file was seen to be another. No act but Reload, whatever becomes of the file."""
        state.configuration, state.review = dataclasses.replace(state.configuration, file_changed=True), None
        return state.configuration

    def render(request: Request, c: Configuration, name: str, status_code: int = 200, **context: Any) -> Response:
        by = {"band": c.band, "token": c.token, "drawn_under": c.identity, "file_changed": c.file_changed}
        return templates.TemplateResponse(request, name, {**by, **context}, status_code=status_code)

    def drawn_before(request: Request, c: Configuration, page: str) -> Response | None:
        """Where a part is asked for by a page drawn under another configuration: that page is to be opened anew.

        So a new form never comes to stand under an old band.
        """
        if not request.headers.get("HX-Request") or request.headers.get(DRAWN_UNDER) == c.identity:
            return None
        return Response(headers={"HX-Redirect": page})

    def render_polled(
        request: Request, c: Configuration, name: str, *, going: bool, page: str, **context: Any
    ) -> Response:
        """A part that is asked for again while something goes on. Once it has ended ``page`` is opened anew.

        By its address, and never as a reload: the page on the screen can be
        the answer to a refused POST, and to reload that is to send it again.
        """
        response = drawn_before(request, c, page) or render(request, c, name, **context)
        if not going and request.headers.get("HX-Request"):
            response.headers["HX-Redirect"] = page
        return response

    def require_token(request: Request, c: Configuration, form_token: str | None) -> None:
        presented = form_token if form_token is not None else request.headers.get(security.HEADER)
        if not security.token_matches(c.token, presented):
            raise HTTPException(status_code=403, detail=OLD_PAGE)

    @app.exception_handler(StarletteHTTPException)
    def refused_page(request: Request, exc: StarletteHTTPException) -> Response:
        return render(request, in_force(), "refused.html", status_code=exc.status_code, nav="", why=exc.detail)

    def get_run(c: Configuration, day: str, name: str) -> RunInfo:
        run = runs_mod.load_run(c.settings.runs_dir, day, name, now())
        if run is None:
            raise HTTPException(status_code=404, detail="There is no such run.")
        return run

    def look(child: Child | None) -> Seen | None:
        """One look at a child, for the whole of a page, and before the page's files are read.

        One that ends meanwhile is then shown as going, and the page asks again.
        """
        return child.seen() if child is not None else None

    def run_created_by(child: Seen | None) -> RunInfo | None:
        """The oldest run directory that started after the child did, in the ``RUNS_DIR`` the child was given."""
        if child is None:
            return None
        created = None
        for run in runs_mod.list_runs(child.runs_dir, now()):  # newest first
            try:
                started = datetime.fromisoformat(run.started)
            except ValueError:
                continue
            if started >= child.started:
                created = run
        return created

    def promotion(c: Configuration, every: list[RunInfo], child: Seen | None) -> writes.Promotion:
        """``promotion_check``, and not while the console's own booking run has yet to make its directory."""
        if child is not None and child.running and child.mode == "book":
            return writes.Promotion(False, writes.RUN_GOING, "not_yet")
        return writes.promotion_check(Path(c.settings.portfolio_file), Path(c.settings.out_file), every)

    def launch_context(c: Configuration) -> dict[str, Any]:
        child = look(launcher.current)
        created = run_created_by(child)
        return {"child": child, "created": created, "created_here": child and child.runs_dir == c.settings.runs_dir}

    def today_context(c: Configuration) -> dict[str, Any]:
        today, launch = now(), launch_context(c)
        settings = c.settings
        record = load_session(Path(settings.kite_session_file))
        session = {  # the record's identity and age; never its token
            "user_id": record.user_id if record else "",
            "issued_at": record.issued_at.isoformat(timespec="seconds") if record else "",
            "source": record.source if record else "",
            "live": record is not None and session_is_live(record, today),
        }
        every = runs_mod.list_runs(settings.runs_dir, today)
        return {
            "nav": "today",
            "newest_plan": next((r for r in every if r.mode == "plan"), None),
            "newest_booking": next((r for r in every if r.books), None),  # whatever became of it
            "check": promotion(c, every, launch["child"]),
            "account_run": runs_mod.newest_booking_run(every),  # the newest that completed
            "today": today,
            "weekday_ok": today.weekday() == settings.trading_weekday,
            "weekday_name": calendar.day_name[settings.trading_weekday],
            "session": session,
            **launch,
        }

    # -- today and the launcher -----------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def today_page(request: Request) -> Response:
        c = in_force()
        return render(request, c, "today.html", **today_context(c))

    @app.get("/launch", response_class=HTMLResponse)
    def launch_panel(request: Request) -> Response:
        c = in_force()
        context = launch_context(c)
        going = context["child"] is not None and context["child"].running
        return render_polled(request, c, "partials/launch.html", going=going, page="/", **context)

    @app.post("/runs/start", response_class=HTMLResponse)
    def start_run(
        request: Request,
        mode: Annotated[str, Form()] = "",
        confirm: Annotated[str, Form()] = "",
        form_token: Annotated[str | None, Form(alias=security.FIELD)] = None,
    ) -> Response:
        with acting:
            c = in_force()
            require_token(request, c, form_token)

            def refuse(status: int, message: str) -> Response:
                return render(request, c, "today.html", status_code=status, error=message, **today_context(c))

            if c.file_changed:
                return refuse(409, CHANGED_BY_HAND)
            if mode not in ("plan", "book"):
                return refuse(400, "mode must be plan or book")
            if mode == "book" and c.band.booking_mode == "kill":
                return refuse(
                    409,
                    "KILL_SWITCH=1 in the environment: a booking run would sell what the strategy holds. "
                    "Use the command.",
                )
            if mode == "book" and c.band.booking_mode == "live" and confirm != LIVE_WORD:
                return refuse(403, f"A live booking run sends real orders; type {LIVE_WORD} in the field to start one.")
            label = "Plan" if mode == "plan" else f"{c.band.booking_mode.capitalize()} run"
            try:
                launcher.start(mode, c.environment, label=label, runs_dir=c.settings.runs_dir)
            except LauncherBusy:
                return refuse(409, "A run is already going; wait for it to finish.")
            return RedirectResponse("/", status_code=303)

    # -- runs -------------------------------------------------------------------
    @app.get("/runs", response_class=HTMLResponse)
    def runs_page(request: Request, mode: str = "", status: str = "") -> Response:
        c = in_force()
        every = runs_mod.list_runs(c.settings.runs_dir, now())
        shown = [r for r in every if (not mode or r.mode == mode) and (not status or r.display_status == status)]
        return render(
            request,
            c,
            "runs.html",
            nav="runs",
            runs=shown,
            mode=mode,
            status=status,
            modes=sorted({r.mode for r in every}),
            statuses=sorted({r.display_status for r in every}),
        )

    @app.get("/runs/{day}/{name}", response_class=HTMLResponse)
    def run_page(request: Request, day: str, name: str) -> Response:
        c = in_force()
        run = get_run(c, day, name)
        return render(request, c, "run.html", nav="runs", run=run, tab="summary")

    @app.get("/runs/{day}/{name}/log/stream")
    def log_stream(day: str, name: str, skip: int = 0, under: str = "") -> StreamingResponse:
        """Server-sent events: the log's lines after the first ``skip``, then new ones as they land, then ``done``.

        A browser asks again by itself when it loses the stream. One whose page
        was drawn ``under`` another configuration is told that it is done, which
        opens the page anew: another account can have a run of the same name.
        """
        c = in_force()
        run = get_run(c, day, name) if under == c.identity else None

        async def events() -> AsyncIterator[str]:
            if run is None:
                yield "event: done\ndata: end\n\n"
                return
            sent = max(skip, 0)
            while True:
                lines = runs_mod.read_log(run, max_lines=None)
                for line in lines[sent:]:
                    yield f"data: {line}\n\n"
                sent = max(sent, len(lines))
                fresh = runs_mod.load_run(c.settings.runs_dir, day, name, now())
                if fresh is None or fresh.display_status != "running":
                    yield "event: done\ndata: end\n\n"
                    return
                await asyncio.sleep(1.0)

        return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    @app.get("/runs/{day}/{name}/{tab}", response_class=HTMLResponse)
    def run_tab(request: Request, day: str, name: str, tab: str, sort: str = "", desc: bool = False) -> Response:
        c, page = in_force(), _address(request)
        if tab == "rail":
            tab = request.query_params.get("tab", "summary")
            page = quote(f"/runs/{day}/{name}" if tab == "summary" else f"/runs/{day}/{name}/{tab}")
            if old := drawn_before(request, c, page):
                return old
            run = get_run(c, day, name)
            going = run.display_status == "running"
            return render_polled(request, c, "partials/progress.html", going=going, page=page, run=run, tab=tab)
        if old := drawn_before(request, c, page):
            return old
        run = get_run(c, day, name)
        if tab == "log":
            return render(request, c, "run.html", nav="runs", run=run, tab=tab, log=runs_mod.read_log(run))
        if tab == "meta":
            meta = json.dumps(run.meta, indent=2)
            return render(request, c, "run.html", nav="runs", run=run, tab=tab, meta_json=meta)
        data = runs_mod.read_table(run, tab)
        if data is None:
            raise HTTPException(status_code=404, detail="There is no such table.")
        table = Table(columns=data.columns, rows=runs_mod.sort_rows(data.rows, sort or None, descending=desc))
        context: dict[str, Any] = {
            "nav": "runs",
            "run": run,
            "tab": tab,
            "table": table,
            "sort": sort,
            "desc": desc,
            "base": f"/runs/{run.id}/{tab}",
            "table_id": "table",
            "empty_text": "no rows" if run.has(f"{tab}.csv") else "not written yet",
        }
        if request.headers.get("HX-Request"):
            return render(request, c, "partials/table.html", **context)
        return render(request, c, "run.html", **context)

    # -- account, and its two file writes ---------------------------------------
    def account_context(c: Configuration, error: str = "") -> dict[str, Any]:
        settings = c.settings
        every = runs_mod.list_runs(settings.runs_dir, now())
        newest = runs_mod.newest_booking_run(every)
        series = runs_mod.equity_series(every)
        chart = runs_mod.aligned_chart({mode: {p.date: p.equity for p in pts} for mode, pts in series.items()})
        chart["slots"] = [runs_mod.MODE_SLOTS.get(mode, 0) for mode in series]  # a mode keeps its colour
        positions = newest.meta.get("positions_after") if newest else None
        try:
            parked = (newest.meta.get("parked") or {}).get("units_after") if newest else None
            left = {**(positions if isinstance(positions, dict) else {}), **(parked or {})}
            rows = writes.holdings(left, Path(settings.portfolio_file), Path(settings.out_file))
            holdings, unread = Table(columns=["symbol", "after that run", "current", "next"], rows=rows), ""
        except writes.NotAPortfolio as exc:
            holdings, unread = None, str(exc)
        return {
            "nav": "account",
            "error": error,
            "today_iso": now().date().isoformat(),
            "newest": newest,
            "holdings": holdings,
            "unread": unread,
            "series": series,
            "chart_json": _json_for_html(chart),
            "cash_ledger": runs_mod.read_csv(Path(settings.cash_ledger_file)),
            "trades_ledger": runs_mod.read_csv(Path(settings.trades_ledger_file)),
            "last_resize": last_resize_date(load_state(settings.state_file)),
            "files": {
                "current": settings.portfolio_file,
                "next": settings.out_file,
                "cash": settings.cash_ledger_file,
                "trades": settings.trades_ledger_file,
                "state": settings.state_file,
            },
        }

    @app.get("/account", response_class=HTMLResponse)
    def account_page(request: Request) -> Response:
        c = in_force()
        return render(request, c, "account.html", **account_context(c))

    @app.post("/account/cashflow", response_class=HTMLResponse)
    def cashflow_action(
        request: Request,
        amount: Annotated[str, Form()] = "",
        note: Annotated[str, Form()] = "",
        day: Annotated[str, Form()] = "",
        form_token: Annotated[str | None, Form(alias=security.FIELD)] = None,
    ) -> Response:
        with acting:
            c = in_force()
            require_token(request, c, form_token)
            if c.file_changed:
                why = f"Not recorded: {CHANGED_BY_HAND}"
                return render(request, c, "account.html", status_code=409, **account_context(c, error=why))
            try:
                when = date.fromisoformat(day) if day.strip() else now().date()
                writes.record_cashflow(Path(c.settings.cash_ledger_file), when, amount, note)
            except ValueError as exc:
                why = f"Not recorded: {exc}"
                return render(request, c, "account.html", status_code=400, **account_context(c, error=why))
            return RedirectResponse("/account", status_code=303)

    def promote_context(c: Configuration, *, done: bool = False, error: str = "") -> dict[str, Any]:
        settings, child = c.settings, look(launcher.current)
        every = runs_mod.list_runs(settings.runs_dir, now())
        newest = runs_mod.newest_booking_run(every)
        current, following = Path(settings.portfolio_file), Path(settings.out_file)
        try:
            rows = writes.portfolio_diff(current, following)
        except writes.NotAPortfolio:
            rows = None  # the check says which file does not read
        return {
            "nav": "promote",
            "done": done,
            "error": error,
            "rows": rows,
            "check": promotion(c, every, child),
            "newest": newest,
            "orders": runs_mod.read_table(newest, "orders") if newest else None,
            "files": {"current": settings.portfolio_file, "next": settings.out_file},
        }

    @app.get("/promote", response_class=HTMLResponse)
    def promote_page(request: Request, done: bool = False) -> Response:
        c = in_force()
        return render(request, c, "promote.html", **promote_context(c, done=done))

    @app.post("/promote", response_class=HTMLResponse)
    def promote_action(
        request: Request, form_token: Annotated[str | None, Form(alias=security.FIELD)] = None
    ) -> Response:
        with acting:
            c = in_force()
            require_token(request, c, form_token)
            child = look(launcher.current)
            check = promotion(c, runs_mod.list_runs(c.settings.runs_dir, now()), child)
            if c.file_changed or not check.allowed:
                why = CHANGED_BY_HAND if c.file_changed else check.reason
                return render(request, c, "promote.html", status_code=409, **promote_context(c, error=why))
            writes.promote(Path(c.settings.portfolio_file), Path(c.settings.out_file))
            return RedirectResponse("/promote?done=true", status_code=303)

    # -- research ---------------------------------------------------------------
    @app.get("/research", response_class=HTMLResponse)
    def research_page(request: Request, select: Annotated[list[str] | None, Query()] = None) -> Response:
        c = in_force()
        every = research.list_backtests(c.settings.runs_dir)
        chosen = [b for b in every if b.name in select] if select else every[:NEWEST_BACKTESTS]
        return render(
            request,
            c,
            "research.html",
            nav="research",
            backtests=every,
            chosen=chosen,
            titles=research.titles(chosen),
            selected={b.name for b in chosen},
            comparison=research.comparison(chosen),
            newest_only=not select and len(chosen) < len(every),
            chart_json=_json_for_html(research.chart_data(chosen)),
            ribbon=research.regime_ribbon(chosen[0]) if chosen else [],
            notes=research.notes(chosen),
            differ=research.made_differently(chosen),
            unsaid=not all(research.says_how(b) for b in chosen),
        )

    @app.get("/research/{name}", response_class=HTMLResponse)
    def backtest_page(request: Request, name: str, sort: str = "", desc: bool = False) -> Response:
        c = in_force()
        if old := drawn_before(request, c, _address(request)):
            return old
        bt = research.load_backtest(c.settings.runs_dir, name)
        if bt is None:
            raise HTTPException(status_code=404, detail="There is no such backtest.")
        raw = research.trades(bt)
        table = Table(columns=raw.columns, rows=runs_mod.sort_rows(raw.rows, sort or None, descending=desc))
        context: dict[str, Any] = {
            "nav": "research",
            "bt": bt,
            "table": table,
            "sort": sort,
            "desc": desc,
            "base": f"/research/{bt.name}",
            "table_id": "table",
            "empty_text": "no trades",
            "weekly": research.weekly(bt),
            "params_json": research.params(bt),
            "comparison": research.comparison([bt]),
            "headlines": display.headlines(bt.summary),
            "chart_json": _json_for_html(research.chart_data([bt])),
        }
        if request.headers.get("HX-Request"):
            return render(request, c, "partials/table.html", **context)
        return render(request, c, "backtest.html", **context)

    # -- NSE's files --------------------------------------------------------------
    def update_refused(c: Configuration, run: Seen | None, update: Seen | None, held: nse_files.Held) -> str:
        """Why an update cannot start now, or nothing. A run that is going waits for no update, so it is looked for."""
        if update is not None and update.running:
            return "An update is already going."
        if run is not None and run.running:
            return "A run is going. Start the update when it has ended."
        every = runs_mod.list_runs(c.settings.runs_dir, now())
        going = next((r for r in every if r.display_status == "running"), None)
        if going is not None:
            return f"The run {going.id} is going. Start the update when it has ended."
        return held.fetched_said

    def data_context(c: Configuration) -> dict[str, Any]:
        today, settings = now(), c.settings
        run, update = look(launcher.current), look(launcher.update)
        files_dir = Path(settings.nse_files_dir)
        held = nse_files.held(files_dir)
        yesterday = today.date() - timedelta(days=1)
        return {
            "nav": "data",
            "files_dir": files_dir,
            "held": held,
            "yesterday": yesterday,
            "asked_through": held.asked_through(yesterday),
            "settle_days": nse_files.SETTLE_DAYS,
            "run_day": today.weekday() == settings.trading_weekday,
            "weekday_name": calendar.day_name[settings.trading_weekday],
            "update": update,
            "refused_now": update_refused(c, run, update, held),
        }

    @app.get("/data", response_class=HTMLResponse)
    def data_page(request: Request) -> Response:
        c = in_force()
        return render(request, c, "data.html", **data_context(c))

    @app.get("/data/update", response_class=HTMLResponse)
    def update_panel(request: Request) -> Response:
        c = in_force()
        context = data_context(c)
        update = context["update"]
        going = update is not None and update.running
        return render_polled(request, c, "partials/update.html", going=going, page="/data", **context)

    @app.post("/data/update", response_class=HTMLResponse)
    def update_action(
        request: Request, form_token: Annotated[str | None, Form(alias=security.FIELD)] = None
    ) -> Response:
        with acting:
            c = in_force()
            require_token(request, c, form_token)
            context = data_context(c)
            if why := CHANGED_BY_HAND if c.file_changed else context["refused_now"]:
                return render(request, c, "data.html", status_code=409, **{**context, "error": why})
            launcher.start_update(c.environment, runs_dir=c.settings.runs_dir)
            return RedirectResponse("/data", status_code=303)

    # -- settings ---------------------------------------------------------------
    def settings_context(
        c: Configuration, error: str = "", typed: Mapping[str, str] | None = None, out: Collection[str] = ()
    ) -> dict[str, Any]:
        return {
            "nav": "settings",
            "error": error,
            "groups": setting_groups(c, typed),
            "credentials": credentials(c),
            "unread": unread_names(c),
            "env_file": c.file,
            "out": out,
        }

    def review_context(c: Configuration, review: env_edit.Review) -> dict[str, Any]:
        outside = [name for name in DECIDE_IF_REAL if name in c.outside]
        return {"nav": "settings", "review": review, "env_file": c.file, "set_outside": outside}

    def child_is_going() -> bool:
        return any(child is not None and child.running for child in (launcher.current, launcher.update))

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request, did: str = "", again: str = "") -> Response:
        """``again`` is the way back from the review of that identity: what was typed still stands in the fields."""
        c, review = in_force(), state.review
        if not again or review is None or review.identity != again:
            return render(request, c, "settings.html", did=did, **settings_context(c, NOT_KEPT if again else ""))
        out = [change.name for change in review.changes if change.after is None]
        return render(request, c, "settings.html", **settings_context(c, typed=review.typed, out=out))

    @app.post("/settings/review", response_class=HTMLResponse)
    def review_action(request: Request, sent: Annotated[list[tuple[str, str]], Depends(form_fields)]) -> Response:
        """The first press. It writes nothing: it works the change out, and keeps it to be shown and saved."""
        fields = {name: value for name, value in sent if name not in (security.FIELD, TAKE_OUT)}
        out = [value for name, value in sent if name == TAKE_OUT]
        with acting:
            c = in_force()
            require_token(request, c, dict(sent).get(security.FIELD))

            def refuse(status: int, why: str) -> Response:
                context = settings_context(c, why, typed=fields, out=out)
                return render(request, c, "settings.html", status_code=status, **context)

            if c.file_changed:
                return refuse(409, CHANGED_BY_HAND)
            try:
                review = state.review = env_edit.review(c, env_edit.asked_for(c, fields, out))
            except (env_edit.NotAChange, EnvFileError, SettingsError) as exc:
                return refuse(400, f"Not taken: {exc}")
            return RedirectResponse(f"/settings/review?of={review.identity}", status_code=303)

    @app.get("/settings/review", response_class=HTMLResponse)
    def review_page(request: Request, of: str = "") -> Response:
        """The review of that identity and no other: another tab can have made a newer one since."""
        c, review = in_force(), state.review
        if review is None or review.identity != of:
            return render(request, c, "settings.html", status_code=409, **settings_context(c, NOT_KEPT))
        return render(request, c, "review.html", **review_context(c, review))

    @app.post("/settings/save", response_class=HTMLResponse)
    def save_action(
        request: Request,
        review_id: Annotated[str, Form(alias="review")] = "",
        confirm: Annotated[str, Form()] = "",
        form_token: Annotated[str | None, Form(alias=security.FIELD)] = None,
    ) -> Response:
        """The second press. It carries no value: what is written is what was reviewed."""
        with acting:
            c = in_force()
            require_token(request, c, form_token)
            review = state.review
            if c.file is None or c.file_changed or review is None or review.identity != review_id:
                why = CHANGED_BY_HAND if c.file_changed else f"Not saved. {NOT_KEPT}"
                return render(request, c, "settings.html", status_code=409, **settings_context(c, why))

            def refuse(status: int, why: str) -> Response:
                return render(
                    request,
                    c,
                    "review.html",
                    status_code=status,
                    **review_context(c, review),
                    error=f"Not saved: {why}",
                )

            if child_is_going():
                return refuse(409, "something that the console started is going. Save when it has ended.")
            if review.needs_the_word and confirm != LIVE_WORD:
                return refuse(403, f"a run would send real orders after this. Type {LIVE_WORD} in the field.")
            assert review.after.file is not None
            try:
                writes.env_file(c.file.path, review.after.file.text.text, over=review.over)
            except writes.EnvFileMoved:  # in the moment since it was looked at, by an editor or another console
                c = noticed()
                return render(request, c, "settings.html", status_code=409, **settings_context(c, CHANGED_BY_HAND))
            except TimeoutError:
                return refuse(409, "another console is saving to the file. Try again.")
            except OSError as exc:
                return refuse(409, f"{c.file.path} was not written: {exc.strerror or type(exc).__name__}.")
            state.configuration, state.review = review.after, None
            return RedirectResponse("/settings?did=save", status_code=303)

    @app.post("/settings/reload", response_class=HTMLResponse)
    def reload_action(
        request: Request, form_token: Annotated[str | None, Form(alias=security.FIELD)] = None
    ) -> Response:
        """The file as at the start (ADR-061). Where it does not read, everything stays as it was, and blocked."""
        with acting:
            c = in_force()
            require_token(request, c, form_token)

            def refuse(why: str) -> Response:
                return render(request, c, "settings.html", status_code=409, **settings_context(c, f"Not read: {why}"))

            if c.file is None:
                return refuse("the console was started without --env-file.")
            if child_is_going():
                return refuse("something that the console started is going. Reload when it has ended.")
            try:
                state.configuration, state.review = load(c.outside, c.file.path), None
            except (EnvFileError, SettingsError) as exc:
                c = noticed()
                return refuse(str(exc))
            return RedirectResponse("/settings?did=reload", status_code=303)

    return app


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="stocks-on-the-move-ui",
        description="The operator console (ADR-061): reads runs/ and starts the command. Serves on 127.0.0.1 only.",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        metavar="PATH",
        help="the .env that the console reads itself, and can edit on its Settings page; "
        "start it with `uv run --no-env-file`, so that uv does not read one too",
    )
    parser.add_argument(
        "--port", type=int, default=DEFAULT_PORT, help=f"TCP port on 127.0.0.1 (default {DEFAULT_PORT})"
    )
    parser.add_argument("--open", action="store_true", help="open the browser at the console once it answers")
    return parser.parse_args(argv)


def _answers(url: str) -> bool:
    """True once something is listening at ``url``; any HTTP status counts, a refused connection does not."""
    try:
        urllib.request.urlopen(url, timeout=1).close()
    except urllib.error.HTTPError:
        return True
    except OSError:
        return False
    return True


def open_when_up(
    url: str,
    *,
    probe: Callable[[str], bool] = _answers,
    opener: Callable[[str], object] = webbrowser.open,
    attempts: int = OPEN_ATTEMPTS,
    pause: float = OPEN_PAUSE,
    sleep: Callable[[float], object] = time.sleep,
) -> bool:
    """Open the browser at ``url`` once it answers, at most once; False when it never did (ADR-032)."""
    for _ in range(attempts):
        if probe(url):
            opener(url)
            return True
        sleep(pause)
    return False


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv)
    try:
        configuration = load(os.environ, args.env_file)
    except (EnvFileError, SettingsError) as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(2) from None
    band = configuration.band
    url = f"http://{LOOPBACK}:{args.port}/"
    print(f"Console on {url}  RUNS_DIR={band.runs_dir}  booking runs: {band.booking_mode}", flush=True)
    if args.open:
        threading.Thread(target=open_when_up, args=(url,), daemon=True, name="console-open").start()
    uvicorn.run(create_app(configuration), host=LOOPBACK, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
