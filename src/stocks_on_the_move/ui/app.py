"""The console's routes (ADR-060). ``create_app`` builds it over a settings object; ``main`` serves it on loopback.

Every page is a view over ``runs/``, NSE's files and the settings; the pages
never compute a strategy number. Four acts, each behind the token in
``security.py`` and the Host check, and one at a time: start the command as a
child process in a mode no higher than the environment allows, and bring NSE's
files up to date as another (``launcher.py``); promote the next portfolio, and
append a cash-ledger row (``writes.py``).
"""

from __future__ import annotations

import argparse
import asyncio
import calendar
import json
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any

import uvicorn
from fastapi import FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from stocks_on_the_move.artifacts import settings_snapshot
from stocks_on_the_move.context import ist_now
from stocks_on_the_move.kite_auth import load_session, session_is_live
from stocks_on_the_move.ledger import last_resize_date, load_state
from stocks_on_the_move.settings import Settings, SettingsError
from stocks_on_the_move.ui import display, nse_files, research, security, writes
from stocks_on_the_move.ui import runs as runs_mod
from stocks_on_the_move.ui.launcher import Child, Launcher, LauncherBusy, Seen
from stocks_on_the_move.ui.runs import TABLE_ORDER, RunInfo, Table
from stocks_on_the_move.ui.settings_view import settings_groups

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


@dataclass(frozen=True)
class Band:
    """The mode band every page carries: what a booking run from this environment would be, and where the account is."""

    booking_mode: str  # paper | live | kill
    runs_dir: str
    strategy: str | None
    trading_weekday: int
    plan_only_env: bool  # PLAN_ONLY=1 in the environment; the console's booking run overrides it for that run
    env_cashflow: float  # a non-zero ENV_CASHFLOW appends a ledger row on every booking run


def _booking_mode(settings: Settings) -> str:
    """What a run with PLAN_ONLY=0 from this environment is: the console never raises it (ADR-031)."""
    if settings.kill_switch:
        return "kill"
    return "live" if settings.allow_kite_execution else "paper"


def band_for(settings: Settings) -> Band:
    snapshot = settings_snapshot(settings)
    strategy = snapshot.get("STRATEGY")
    return Band(
        booking_mode=_booking_mode(settings),
        runs_dir=str(settings.runs_dir),
        strategy=str(strategy) if strategy else None,
        trading_weekday=settings.trading_weekday,
        plan_only_env=settings.plan_only,
        env_cashflow=settings.env_cashflow,
    )


def _json_for_html(data: Any) -> str:
    return json.dumps(data).replace("<", "\\u003c")


def create_app(
    settings: Settings,
    *,
    now: Callable[[], datetime] = ist_now,
    allowed_hosts: Sequence[str] = LOOPBACK_HOSTS,
    launcher: Launcher | None = None,
    token: str | None = None,
) -> FastAPI:
    """The console over ``settings.runs_dir``; ``allowed_hosts`` is the Host header check (ADR-031)."""
    app = FastAPI(title="Stocks on the Move console", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(allowed_hosts))
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    band = band_for(settings)
    launcher = launcher if launcher is not None else Launcher(now=now)
    token = token if token is not None else security.new_token()
    page_globals: dict[str, Any] = {
        "band": band,
        "nav_groups": NAV_GROUPS,
        "columns_of": display.columns,
        "cells_of": display.cells,
        "one_cell": display.one_cell,
        "table_names": TABLE_ORDER,
        "token": token,
        "token_field": security.FIELD,
    }
    templates.env.globals.update(page_globals)
    templates.env.filters.update(money=display.money, clock=display.clock, short_path=display.short_path)
    runs_dir = settings.runs_dir
    acting = threading.Lock()  # every POST that acts holds it from before its first check until it has acted

    def render(request: Request, name: str, status_code: int = 200, **context: Any) -> Response:
        return templates.TemplateResponse(request, name, context, status_code=status_code)

    def render_polled(request: Request, name: str, *, going: bool, page: str, **context: Any) -> Response:
        """A part that is asked for again while something goes on. Once it has ended ``page`` is opened anew.

        By its address, and never as a reload: the page on the screen can be
        the answer to a refused POST, and to reload that is to send it again.
        """
        response = render(request, name, **context)
        if not going and request.headers.get("HX-Request"):
            response.headers["HX-Redirect"] = page
        return response

    def require_token(request: Request, form_token: str | None) -> None:
        presented = form_token if form_token is not None else request.headers.get(security.HEADER)
        if not security.token_matches(token, presented):
            raise HTTPException(status_code=403, detail="the console token is missing or wrong")

    def get_run(day: str, name: str) -> RunInfo:
        run = runs_mod.load_run(runs_dir, day, name, now())
        if run is None:
            raise HTTPException(status_code=404, detail="no such run")
        return run

    def look(child: Child | None) -> Seen | None:
        """One look at a child, for the whole of a page, and before the page's files are read.

        One that ends meanwhile is then shown as going, and the page asks again.
        """
        return child.seen() if child is not None else None

    def run_created_by(child: Seen | None, every: list[RunInfo]) -> RunInfo | None:
        """The oldest run directory that started after the child did: the one it made."""
        if child is None:
            return None
        created = None
        for run in every:  # newest first
            try:
                started = datetime.fromisoformat(run.started)
            except ValueError:
                continue
            if started >= child.started:
                created = run
        return created

    def promotion(every: list[RunInfo], child: Seen | None) -> writes.Promotion:
        """``promotion_check``, and not while the console's own booking run has yet to make its directory."""
        if child is not None and child.running and child.mode == "book":
            return writes.Promotion(False, writes.RUN_GOING, "not_yet")
        return writes.promotion_check(Path(settings.portfolio_file), Path(settings.out_file), every)

    def today_context() -> dict[str, Any]:
        today, child = now(), look(launcher.current)
        record = load_session(Path(settings.kite_session_file))
        session = {  # the record's identity and age; never its token
            "user_id": record.user_id if record else "",
            "issued_at": record.issued_at.isoformat(timespec="seconds") if record else "",
            "source": record.source if record else "",
            "live": record is not None and session_is_live(record, today),
        }
        every = runs_mod.list_runs(runs_dir, today)
        return {
            "nav": "today",
            "newest_plan": next((r for r in every if r.mode == "plan"), None),
            "newest_booking": next((r for r in every if r.books), None),  # whatever became of it
            "check": promotion(every, child),
            "account_run": runs_mod.newest_booking_run(every),  # the newest that completed
            "today": today,
            "weekday_ok": today.weekday() == settings.trading_weekday,
            "weekday_name": calendar.day_name[settings.trading_weekday],
            "session": session,
            "child": child,
            "created": run_created_by(child, every),
        }

    # -- today and the launcher -----------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def today_page(request: Request) -> Response:
        return render(request, "today.html", **today_context())

    @app.get("/launch", response_class=HTMLResponse)
    def launch_panel(request: Request) -> Response:
        child = look(launcher.current)
        created = run_created_by(child, runs_mod.list_runs(runs_dir, now()))
        going = child is not None and child.running
        return render_polled(request, "partials/launch.html", going=going, page="/", child=child, created=created)

    @app.post("/runs/start", response_class=HTMLResponse)
    def start_run(
        request: Request,
        mode: Annotated[str, Form()] = "",
        confirm: Annotated[str, Form()] = "",
        form_token: Annotated[str | None, Form(alias=security.FIELD)] = None,
    ) -> Response:
        with acting:
            require_token(request, form_token)

            def refuse(status: int, message: str) -> Response:
                return render(request, "today.html", status_code=status, error=message, **today_context())

            if mode not in ("plan", "book"):
                return refuse(400, "mode must be plan or book")
            if mode == "book" and band.booking_mode == "kill":
                return refuse(
                    409,
                    "KILL_SWITCH=1 in the environment: a booking run would sell what the strategy holds. "
                    "Use the command.",
                )
            if mode == "book" and band.booking_mode == "live" and confirm != LIVE_WORD:
                return refuse(403, f"A live booking run sends real orders; type {LIVE_WORD} in the field to start one.")
            try:
                launcher.start(mode)
            except LauncherBusy:
                return refuse(409, "A run is already going; wait for it to finish.")
            return RedirectResponse("/", status_code=303)

    # -- runs -------------------------------------------------------------------
    @app.get("/runs", response_class=HTMLResponse)
    def runs_page(request: Request, mode: str = "", status: str = "") -> Response:
        every = runs_mod.list_runs(runs_dir, now())
        shown = [r for r in every if (not mode or r.mode == mode) and (not status or r.display_status == status)]
        return render(
            request,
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
        run = get_run(day, name)
        return render(request, "run.html", nav="runs", run=run, tab="summary")

    @app.get("/runs/{day}/{name}/log/stream")
    def log_stream(day: str, name: str, skip: int = 0) -> StreamingResponse:
        """Server-sent events: the log's lines after the first ``skip``, then new ones as they land, then ``done``."""
        run = get_run(day, name)

        async def events() -> AsyncIterator[str]:
            sent = max(skip, 0)
            while True:
                lines = runs_mod.read_log(run, max_lines=None)
                for line in lines[sent:]:
                    yield f"data: {line}\n\n"
                sent = max(sent, len(lines))
                fresh = runs_mod.load_run(runs_dir, day, name, now())
                if fresh is None or fresh.display_status != "running":
                    yield "event: done\ndata: end\n\n"
                    return
                await asyncio.sleep(1.0)

        return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    @app.get("/runs/{day}/{name}/{tab}", response_class=HTMLResponse)
    def run_tab(request: Request, day: str, name: str, tab: str, sort: str = "", desc: bool = False) -> Response:
        run = get_run(day, name)
        if tab == "rail":
            tab = request.query_params.get("tab", "summary")
            going = run.display_status == "running"
            page = f"/runs/{run.id}" if tab == "summary" else f"/runs/{run.id}/{tab}"
            return render_polled(request, "partials/progress.html", going=going, page=page, run=run, tab=tab)
        if tab == "log":
            return render(request, "run.html", nav="runs", run=run, tab=tab, log=runs_mod.read_log(run))
        if tab == "meta":
            meta = json.dumps(run.meta, indent=2)
            return render(request, "run.html", nav="runs", run=run, tab=tab, meta_json=meta)
        data = runs_mod.read_table(run, tab)
        if data is None:
            raise HTTPException(status_code=404, detail="no such table")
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
            return render(request, "partials/table.html", **context)
        return render(request, "run.html", **context)

    # -- account and the two file writes ----------------------------------------
    def account_context(error: str = "") -> dict[str, Any]:
        every = runs_mod.list_runs(runs_dir, now())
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
        return render(request, "account.html", **account_context())

    @app.post("/account/cashflow", response_class=HTMLResponse)
    def cashflow_action(
        request: Request,
        amount: Annotated[str, Form()] = "",
        note: Annotated[str, Form()] = "",
        day: Annotated[str, Form()] = "",
        form_token: Annotated[str | None, Form(alias=security.FIELD)] = None,
    ) -> Response:
        with acting:
            require_token(request, form_token)
            try:
                when = date.fromisoformat(day) if day.strip() else now().date()
                writes.record_cashflow(Path(settings.cash_ledger_file), when, amount, note)
            except ValueError as exc:
                return render(request, "account.html", status_code=400, **account_context(error=f"Not recorded: {exc}"))
            return RedirectResponse("/account", status_code=303)

    def promote_context(*, done: bool = False, error: str = "") -> dict[str, Any]:
        child = look(launcher.current)
        every = runs_mod.list_runs(runs_dir, now())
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
            "check": promotion(every, child),
            "newest": newest,
            "orders": runs_mod.read_table(newest, "orders") if newest else None,
            "files": {"current": settings.portfolio_file, "next": settings.out_file},
        }

    @app.get("/promote", response_class=HTMLResponse)
    def promote_page(request: Request, done: bool = False) -> Response:
        return render(request, "promote.html", **promote_context(done=done))

    @app.post("/promote", response_class=HTMLResponse)
    def promote_action(
        request: Request, form_token: Annotated[str | None, Form(alias=security.FIELD)] = None
    ) -> Response:
        with acting:
            require_token(request, form_token)
            current, following = Path(settings.portfolio_file), Path(settings.out_file)
            child = look(launcher.current)
            check = promotion(runs_mod.list_runs(runs_dir, now()), child)
            if not check.allowed:
                return render(request, "promote.html", status_code=409, **promote_context(error=check.reason))
            writes.promote(current, following)
            return RedirectResponse("/promote?done=true", status_code=303)

    # -- research ---------------------------------------------------------------
    @app.get("/research", response_class=HTMLResponse)
    def research_page(request: Request, select: Annotated[list[str] | None, Query()] = None) -> Response:
        every = research.list_backtests(runs_dir)
        chosen = [b for b in every if b.name in select] if select else every[:NEWEST_BACKTESTS]
        return render(
            request,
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
        bt = research.load_backtest(runs_dir, name)
        if bt is None:
            raise HTTPException(status_code=404, detail="no such backtest")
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
            return render(request, "partials/table.html", **context)
        return render(request, "backtest.html", **context)

    # -- NSE's files --------------------------------------------------------------
    def update_refused(run: Seen | None, update: Seen | None, held: nse_files.Held) -> str:
        """Why an update cannot start now, or nothing. A run that is going waits for no update, so it is looked for."""
        if update is not None and update.running:
            return "An update is already going."
        if run is not None and run.running:
            return "A run is going. Start the update when it has ended."
        going = next((r for r in runs_mod.list_runs(runs_dir, now()) if r.display_status == "running"), None)
        if going is not None:
            return f"The run {going.id} is going. Start the update when it has ended."
        return held.fetched_said

    def data_context() -> dict[str, Any]:
        today = now()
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
            "refused_now": update_refused(run, update, held),
        }

    @app.get("/data", response_class=HTMLResponse)
    def data_page(request: Request) -> Response:
        return render(request, "data.html", **data_context())

    @app.get("/data/update", response_class=HTMLResponse)
    def update_panel(request: Request) -> Response:
        context = data_context()
        update = context["update"]
        going = update is not None and update.running
        return render_polled(request, "partials/update.html", going=going, page="/data", **context)

    @app.post("/data/update", response_class=HTMLResponse)
    def update_action(
        request: Request, form_token: Annotated[str | None, Form(alias=security.FIELD)] = None
    ) -> Response:
        with acting:
            require_token(request, form_token)
            context = data_context()
            if why := context["refused_now"]:
                return render(request, "data.html", status_code=409, **{**context, "error": why})
            launcher.start_update()
            return RedirectResponse("/data", status_code=303)

    # -- settings ---------------------------------------------------------------
    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request) -> Response:
        return render(request, "settings.html", nav="settings", groups=settings_groups(settings))

    return app


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="stocks-on-the-move-ui",
        description="The operator console (ADR-060): reads runs/ and starts the command. Serves on 127.0.0.1 only.",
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
        settings = Settings.from_env()
    except SettingsError as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(2) from None
    band = band_for(settings)
    url = f"http://{LOOPBACK}:{args.port}/"
    print(f"Console on {url}  RUNS_DIR={band.runs_dir}  booking runs: {band.booking_mode}", flush=True)
    if args.open:
        threading.Thread(target=open_when_up, args=(url,), daemon=True, name="console-open").start()
    uvicorn.run(create_app(settings), host=LOOPBACK, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
