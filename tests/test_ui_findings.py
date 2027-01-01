"""What the console says of a run, and what the week's pages are used for (ADR-064).

The console imports nothing of the strategy (ADR-031), so it has the run's words a
second time. The first tests here hold them to what the run writes. The rest go by
runs, accounts and children that are made up.
"""

from __future__ import annotations

import ast
import csv
import json
import logging
import os
import re
import sys
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from html import unescape
from pathlib import Path
from types import SimpleNamespace
from typing import Any, get_args

import pytest
from fastapi.testclient import TestClient

from stocks_on_the_move import artifacts, egress, logging_setup, momentum, ownership, parking, pipeline, reconcile
from stocks_on_the_move.broker import TERMINAL_STATUSES, Funds
from stocks_on_the_move.context import IST
from stocks_on_the_move.execution import ORDER_COLUMNS
from stocks_on_the_move.reporting import EXIT_COLUMNS
from stocks_on_the_move.settings import SettingsError
from stocks_on_the_move.ui import display, findings, research, writes
from stocks_on_the_move.ui import launcher as launcher_mod
from stocks_on_the_move.ui import runs as runs_mod
from stocks_on_the_move.ui.app import DRAWN_UNDER, create_app
from stocks_on_the_move.ui.configuration import Configuration
from stocks_on_the_move.ui.launcher import Launcher
from test_reconcile import DRIFTS, A, bull_market, held, plan_of_a_live_run

WEDNESDAY = datetime(2026, 9, 16, 9, 21, tzinfo=IST)
MONDAY = datetime(2026, 9, 14, 12, 0, tzinfo=IST)
IP, CLIENT = "198.51.100.23", "ZZ9876"  # of no page
WITHIN = {"cash_difference": -12.5, "cash_tolerance": 100.0, "holdings_compared": 5}
AGREES = {"mode": "block_buys", "status": "compared", "buys_held_back": False, "causes": []} | WITHIN


# ── the run's words, held to the run ─────────────────────────────────────────
def _strings(node: ast.AST) -> set[str]:
    return {n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)}


def _causes_of_reconcile() -> set[str]:
    """Every text that ``reconcile`` puts in a list called ``causes``."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(Path(reconcile.__file__).read_text())):
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "causes.append":
            found |= _strings(node)
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(ast.unparse(target) == "causes" for target in targets):
                found |= _strings(node.value)
    return found


def test_every_cause_the_comparison_can_record_has_its_words_and_no_other_has():
    written = _causes_of_reconcile() | set(get_args(ownership.HoldingRefusal))
    assert len(written) >= 9 and written == set(findings.CAUSES)


def test_every_doubt_over_a_liquid_fund_has_its_words():
    (doubt,) = [
        node
        for node in ast.parse(Path(parking.__file__).read_text()).body
        if isinstance(node, ast.FunctionDef) and node.name == "_doubt"
    ]
    returned = set().union(*(_strings(n) for n in ast.walk(doubt) if isinstance(n, ast.Return)))
    assert len(returned) >= 8 and returned == set(findings.DOUBTS) | {"orders_today"}


def test_an_order_without_a_verdict_is_what_it_is_for_the_run():
    assert TERMINAL_STATUSES | {"REFUSED", "PLANNED"} == findings.FINAL_STATUSES
    statuses = [*sorted(findings.FINAL_STATUSES), "PLACED", "SENDING", "OPEN", "UNKNOWN", "", "complete"]
    for status in statuses:
        for filled in (None, -1, 0, 4, 10, 11):
            row = {"symbol": "AAA", "status": status, "filled_qty": filled, "requested_qty": 10}
            ctx: Any = SimpleNamespace(portfolio=SimpleNamespace(orders=[row]))
            as_written = {k: "" if v is None else str(v) for k, v in row.items()}
            assert findings.unsettled(as_written) == parking.unsettled(ctx), row


def test_the_address_s_verdicts_and_the_ways_a_run_stops_are_the_run_s():
    assert set(get_args(egress.Verdict)) == {"match", "mismatch", "unknown", "off"}
    stops = {egress.ABORT_MISMATCH, egress.ABORT_UNKNOWN}
    assert stops == {f"aborted:{why}" for why in findings.STOPPED if why.startswith("egress")}
    source = (Path(artifacts.__file__).parent / "pipeline.py").read_text()
    assert set(re.findall(r'"aborted:(\w+)"', source)) == {w for w in findings.STOPPED if not w.startswith("egress")}


@pytest.mark.parametrize(
    ("more_cash", "ledger", "agrees"),
    [
        (40.0, {"AAA": 10}, True),
        (100.01, {"AAA": 10}, False),  # a surplus: the run has no cause for it, and warns of it
        (-100.01, {"AAA": 10}, False),
        (None, {"AAA": 10}, False),  # Kite gave no such figure
        (0.0, {"AAA": 9}, False),
        (0.0, {}, False),
    ],
)
def test_the_ledger_and_kite_agree_on_a_page_only_where_the_run_said_so(
    make_context, caplog, more_cash, ledger, agrees
):
    broker, cash = bull_market(DRIFTS), 100_000.0
    net = None if more_cash is None else cash + more_cash
    broker.set_account([held("AAA", 10, isin=A)], Funds(net=net, cash=cash, opening_balance=cash, live_balance=net))
    ctx = plan_of_a_live_run(make_context, broker, ledger)
    with caplog.at_level("INFO"):
        pipeline.run(ctx)
    assert any("the ledger and the broker agree" in line for line in caplog.messages) is agrees
    path = ctx.artifacts.path
    run = runs_mod.load_run(path.parent.parent, path.parent.name, path.name, now=WEDNESDAY)
    assert run is not None
    of_it = [f for f in findings.findings(run) if f.title.startswith(("The ledger", "Kite had", "Not compared"))]
    assert (findings.checks(run)[1].state == "ok") is agrees and (not of_it) is agrees


def test_what_ends_a_start_before_a_run_is_what_the_command_says_and_ends_with(monkeypatch, caplog):
    monkeypatch.setattr(momentum.Settings, "from_env", lambda: SimpleNamespace(log_level="INFO"))
    monkeypatch.setattr(momentum, "is_trading_day", lambda *_: False)
    monkeypatch.setattr(momentum, "configure_logging", lambda _: None)
    with caplog.at_level("INFO"):
        momentum.main()
    assert findings.made_no_run(caplog.messages, 0) and not findings.made_no_run([], 0)
    assert not findings.made_no_run(caplog.messages, None)  # it goes on

    def refuses():
        raise SettingsError("no such value")

    monkeypatch.setattr(momentum.Settings, "from_env", refuses)
    with pytest.raises(SystemExit) as ended:
        momentum.main()
    assert ended.value.code == findings.NO_RUN_CODE and findings.made_no_run([], 2) and not findings.made_no_run([], 1)


# ── what is made of a run's files ────────────────────────────────────────────
def _order(side: str, symbol: str, asked: int, status: str, filled: int | None = None, **more) -> dict:
    row: dict[str, str | int] = dict.fromkeys(ORDER_COLUMNS, "")
    row |= {"side": side, "symbol": symbol, "requested_qty": asked, "status": status, "order_type": "MARKET"}
    return row | {"filled_qty": asked if filled is None else filled} | more


def _exit(symbol: str, qty: int, decision: str, reasons: str = "") -> dict:
    return dict.fromkeys(EXIT_COLUMNS, "") | {"symbol": symbol, "qty": qty, "decision": decision, "reasons": reasons}


def _write(path: Path, columns: list[str] | tuple[str, ...], rows: list[dict]) -> None:
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, columns)
        writer.writeheader()
        writer.writerows(rows)


def _run(
    root: Path, identity: str, status: str = "completed", *, orders=None, exits=None, age: float = 5, **more
) -> Path:
    """A run as it leaves itself behind, ``age`` minutes before the Wednesday the tests stand on."""
    day, name = identity.split("/")
    mode = name.partition("-")[2]
    path = root / day / name
    path.mkdir(parents=True)
    clock = f"{name[:2]}:{name[2:4]}:{name[4:6]}"
    settings = {"ALLOW_KITE_EXECUTION": mode == "live", "PLAN_ONLY": mode == "plan", "KITE_REGISTERED_IPS": IP}
    meta = {"started": f"{day}T{clock}+05:30", "finished": None, "status": status, "mode": mode, "settings": settings}
    (path / "run.json").write_text(json.dumps(meta | more))
    (path / "run.log").write_text(f"{day} {clock} INFO     stocks_on_the_move.kite_auth x:1 {CLIENT} from {IP}\n")
    if orders is not None:
        _write(path / "orders.csv", ORDER_COLUMNS, orders)
    if exits is not None:
        _write(path / "exits.csv", EXIT_COLUMNS, exits)
    stamp = (WEDNESDAY - timedelta(minutes=age)).timestamp()
    for file in path.iterdir():
        os.utime(file, (stamp, stamp))
    return path


def _read(root: Path, identity: str) -> runs_mod.RunInfo:
    found = runs_mod.load_run(root, *identity.split("/"), now=WEDNESDAY)
    assert found is not None
    return found


@pytest.fixture
def root(tmp_path) -> Path:
    path = tmp_path / "runs"
    path.mkdir()
    return path


NOT_ON_RECORD = [("Address", "none", "not on record"), ("Ledger against Kite", "none", "not on record")]


def _checks(run: runs_mod.RunInfo) -> list[tuple[str, str, str]]:
    return [(check.name, check.state, check.said) for check in findings.checks(run)]


def test_a_record_that_is_not_there_is_never_shown_as_a_clean_one(root):
    _run(root, "2026-09-16/084000-plan", orders=[])
    assert _checks(_read(root, "2026-09-16/084000-plan")) == NOT_ON_RECORD
    for n, said in enumerate(
        ({}, {"mode": "block_buys"}, {"mode": "block_buys", "status": "compared"}, {"status": "no such"}, [], "text")
    ):
        _run(root, f"2026-09-16/08410{n}-plan", orders=[], reconcile=said, egress=said)
        assert [c[1] for c in _checks(_read(root, f"2026-09-16/08410{n}-plan"))] == ["none", "none"], said


@pytest.mark.parametrize(
    ("more", "address", "comparison"),
    [
        ({"egress": {"verdict": "match"}, "reconcile": AGREES}, "ok", "ok"),
        ({"egress": {"verdict": "mismatch"}, "reconcile": AGREES | {"causes": ["broker_only"]}}, "look", "look"),
        ({"egress": {"verdict": "unknown"}, "reconcile": {"status": "failed"}}, "look", "look"),
        ({"settings": {"KITE_REGISTERED_IPS": ""}, "reconcile": {"status": "not_compared"}}, "none", "none"),
    ],
)
def test_the_two_checks_say_what_was_recorded_of_them(root, more, address, comparison):
    _run(root, "2026-09-16/084000-plan", orders=[], **more)
    checks = _checks(_read(root, "2026-09-16/084000-plan"))
    assert [state for _, state, _ in checks] == [address, comparison]
    assert all(said for _, _, said in checks)


def test_a_cause_is_said_also_where_nothing_was_held_back_for_it(root):
    held = AGREES | {"buys_held_back": True, "causes": ["cash_shortfall", "a_new_one"]}
    _run(root, "2026-09-16/084000-plan", orders=[], reconcile=held, egress={"verdict": "mismatch"})
    found = findings.findings(_read(root, "2026-09-16/084000-plan"))
    assert [(f.level, f.title) for f in found] == [
        ("bad", "Address not registered with Kite"),
        ("bad", "Buys and top-ups held back"),
    ]
    assert found[1].text.startswith("Kite had less cash than the ledger; a_new_one.")  # one it has no words for, too
    _run(root, "2026-09-16/084100-plan", orders=[], reconcile=held | {"buys_held_back": False})
    (found,) = findings.findings(_read(root, "2026-09-16/084100-plan"))
    assert found.level == "look" and "holds back no buy for it" in found.text
    unsaid = {k: v for k, v in held.items() if k != "buys_held_back"}
    _run(root, "2026-09-16/084200-plan", orders=[], reconcile=unsaid)
    (found,) = findings.findings(_read(root, "2026-09-16/084200-plan"))
    assert "does not say here whether it held back the buys" in found.text and "no buy" not in found.text
    for causes, title in ((["traded_today"], "Not compared in full"), (["broker_only"], "The ledger and Kite differ")):
        name = f"2026-09-16/0843{len(title)}-plan"
        _run(root, name, orders=[], reconcile=AGREES | {"causes": causes})
        assert [f.title for f in findings.findings(_read(root, name))] == [title]


@pytest.mark.parametrize("cause", sorted(findings.CAUSES))
def test_what_could_not_be_compared_is_nowhere_said_to_differ(root, cause):
    found_to_differ = cause in {"cash_shortfall", "quantity_differs", "broker_only", "ownership_conflict"}
    _run(root, "2026-09-16/084000-plan", orders=[], reconcile=AGREES | {"causes": [cause]})
    run = _read(root, "2026-09-16/084000-plan")
    check, finding = findings.checks(run)[1], findings.findings(run)[0]
    said = ("compared: something differs", "The ledger and Kite differ")
    assert check.state == "look"
    assert (check.said, finding.title) == (
        said if found_to_differ else ("not compared in full", "Not compared in full")
    )


@pytest.mark.parametrize(
    ("said", "state", "title"),
    [
        ({"cash_difference": 100.01}, "look", "Kite had more cash than the ledger"),
        ({"cash_difference": 100.0}, "ok", None),
        ({"cash_difference": -100.01}, "look", "Kite had less cash than the ledger"),  # and no cause for it on record
        ({"moved": [{"from": "OLD", "to": "NEW", "quantity": 5}]}, "look", "A holding has another symbol"),
        ({"cash_tolerance": None}, "none", None),  # as an older run left it
        ({"cash_difference": None}, "none", None),
        ({"holdings_compared": None}, "none", None),
        ({"causes": None}, "none", None),
    ],
)
def test_a_comparison_is_clean_only_by_what_is_on_record_of_it(root, said, state, title):
    _run(root, "2026-09-16/084000-plan", orders=[], reconcile=AGREES | said)
    run = _read(root, "2026-09-16/084000-plan")
    assert findings.checks(run)[1].state == state
    assert [f.title for f in findings.findings(run)] == ([title] if title else [])


def test_a_clean_run_has_nothing_to_look_at(root):
    _run(root, "2026-09-16/092000-live", orders=[_order("BUY", "AAA", 5, "COMPLETE")], reconcile=AGREES)
    assert findings.findings(_read(root, "2026-09-16/092000-live")) == []


BAD_WEEK = [
    _order("SELL", "DONE", 100, "COMPLETE", average_price=12.5),
    _order("SELL", "LOST", 150, "SENDING", 0),
    _order("BUY", "HALF", 134, "CANCELLED", 90, order_id="A-5"),
    _order("BUY", "NONE", 64, "REJECTED", 0, order_id="A-6", status_message="InputException"),
]


def test_each_order_that_is_to_be_looked_at_is_named_with_what_became_of_it(root):
    _run(root, "2026-09-16/092000-live", "failed:NetworkException", orders=BAD_WEEK)
    found = findings.findings(_read(root, "2026-09-16/092000-live"))
    told = [(f.level, f.title, [row["symbol"] for row in f.orders]) for f in found]
    assert told == [
        ("bad", "The run failed", []),
        ("bad", "Order outcome uncertain", ["LOST"]),
        ("bad", "Order turned down", ["NONE"]),
        ("look", "Order not filled in full", ["HALF"]),
    ]
    view = findings.orders(_read(root, "2026-09-16/092000-live"))
    (group,) = view.groups
    assert [row["symbol"] for row in group.table.rows] == ["LOST", "HALF", "NONE", "DONE"]  # no verdict, short, done
    assert group.table.columns == list(findings.RESULTS)


def test_an_order_of_a_run_that_goes_is_on_its_way_and_that_of_one_that_stopped_is_not(root):
    _run(root, "2026-09-16/092000-live", "running", orders=BAD_WEEK[:2], age=1)
    going = _read(root, "2026-09-16/092000-live")
    assert findings.orders(going).pending == 1 and findings.findings(going) == []
    _run(root, "2026-09-16/090000-live", "running", orders=BAD_WEEK[:2], age=30)
    left = _read(root, "2026-09-16/090000-live")
    titles = [f.title for f in findings.findings(left)]
    assert findings.orders(left).pending == 0 and titles == ["No recent activity", "Order outcome uncertain"]


def test_a_simulated_order_without_a_verdict_is_not_looked_for_in_kite(root):
    _run(root, "2026-09-16/092000-paper", "failed:OSError", orders=BAD_WEEK[1:2])
    found = findings.findings(_read(root, "2026-09-16/092000-paper"))[1]
    assert "Kite has nothing of it" in found.text and "Look for" not in found.text


@pytest.mark.parametrize("filled", ["", "some", "nan", "-1", "151"])
def test_a_quantity_an_order_cannot_have_is_no_verdict(filled):
    assert findings.unsettled({"status": "COMPLETE", "filled_qty": filled, "requested_qty": "150"})


PLANNED = [
    _order("SELL", "EXIT", 100, "PLANNED", average_price=10),
    _order("SELL", "TWICE", 20, "PLANNED"),
    _order("SELL", "TWICE", 30, "PLANNED"),
    _order("SELL", "TRIM", 20, "PLANNED"),
    _order("SELL", "RAISE", 50, "PLANNED"),
    _order("BUY", "NEW", 7, "PLANNED"),
]
EXITS = [
    _exit("EXIT", 100, "SELL", "trailing_stop;below_ma100"),
    _exit("TWICE", 30, "SELL", "gap"),
    _exit("TRIM", 80, "SELL", "gap"),  # another quantity than was asked for
    _exit("RAISE", 50, "HOLD", "gap"),
]


def test_a_plan_s_sells_stand_apart_and_only_a_certain_exit_says_why(root):
    _run(root, "2026-09-16/084000-plan", orders=PLANNED, exits=EXITS)
    sells, buys = findings.orders(_read(root, "2026-09-16/084000-plan")).groups
    assert (sells.title, buys.title) == ("Proposed sells", "Proposed buys")
    why = {row["symbol"]: row["reasons"] for row in sells.table.rows}
    assert why == {"EXIT": "trailing_stop;below_ma100", "TWICE": "", "TRIM": "", "RAISE": ""}
    assert "reasons" in sells.table.columns and "reasons" not in buys.table.columns
    assert "limit_price" not in sells.table.columns  # a market order has none, and no row says one


def test_a_limit_is_shown_where_an_order_has_one(root):
    _run(root, "2026-09-16/084000-plan", orders=[*PLANNED, _order("SELL", "LIM", 1, "PLANNED", limit_price=9.5)])
    sells, buys = findings.orders(_read(root, "2026-09-16/084000-plan")).groups
    assert "limit_price" in sells.table.columns and "limit_price" not in buys.table.columns


def test_no_order_and_no_file_of_orders_are_told_apart(root):
    def nothing(identity: str, *args, **more) -> str:
        _run(root, identity, *args, **more)
        view = findings.orders(_read(root, identity))
        assert not view.groups
        return view.nothing

    assert nothing("2026-09-16/080000-plan", orders=[]) == "This plan proposes no order."
    assert nothing("2026-09-16/080100-live", orders=[]) == "This run sent no order."
    held = AGREES | {"buys_held_back": True, "causes": ["cash_shortfall"]}
    assert "were held back" in nothing("2026-09-16/080200-plan", orders=[], reconcile=held)
    assert "not on record here" in nothing("2026-09-16/080300-plan")
    assert nothing("2026-09-16/080400-live", "failed:BrokerError") == "The run stopped and left no orders.csv."
    assert nothing("2026-09-16/080500-live", "running", age=1) == "No order yet."


def test_a_file_of_orders_that_does_not_read_is_a_finding_and_no_clean_run(root):
    path = _run(root, "2026-09-16/092000-live", orders=[])
    (path / "orders.csv").write_bytes(b"\xff\xfe\x00")
    run = _read(root, "2026-09-16/092000-live")
    assert findings.findings(run)[0].title == "orders.csv does not read"
    assert findings.orders(run).nothing == "orders.csv does not read."


def test_a_finding_tells_no_address_no_client_and_no_amount(root):
    amounts = {"broker_cash": 98765.43, "ledger_cash": 87654.32, "shortfall": 76543.21}
    everything = AGREES | {"buys_held_back": True, "causes": list(findings.CAUSES)} | amounts
    _run(
        root,
        "2026-09-16/092000-live",
        "failed:BrokerError",
        orders=BAD_WEEK,
        reconcile=everything,
        egress={"verdict": "mismatch", "seen": IP, "registered": [IP]},
        stranded={"DEEP": 12},
        unpriced={"QUIET": 3},
        parked={"doubts": dict.fromkeys(["FUND"], "pledged")},
    )
    run = _read(root, "2026-09-16/092000-live")
    told = json.dumps([(f.title, f.text) for f in findings.findings(run)]) + json.dumps(_checks(run))
    assert "DEEP" in told and "QUIET" in told and "FUND: some of its units are pledged" in told
    for secret in (IP, CLIENT, "98765", "87654", "76543", "12.5"):
        assert secret not in told


# ── the pages ────────────────────────────────────────────────────────────────
Page = Callable[..., tuple[TestClient, Launcher]]


@pytest.fixture
def page(make_settings, root, monkeypatch) -> Iterator[Page]:
    """``page(command=..., live=..., now=...)`` -> (client, launcher), started beside ``runs``; children are killed."""
    made: list[Launcher] = []
    monkeypatch.chdir(root.parent)

    def make(*, command: str = "pass", live: bool = False, now: datetime = WEDNESDAY, runs_dir=root, **more):
        settings = make_settings(state_files=False, runs_dir=runs_dir, allow_kite_execution=live, **more)
        launcher = Launcher([sys.executable, "-u", "-c", command], now=lambda: now)
        made.append(launcher)
        environment = {"PATH": os.environ["PATH"], "RUNS_DIR": str(runs_dir)}
        configuration = Configuration(settings, environment, {}, token="tok", identity="drawn")
        app = create_app(configuration, now=lambda: now, allowed_hosts=["testserver"], launcher=launcher)
        return TestClient(app), launcher

    yield make
    for launcher in made:
        if launcher.current is not None and launcher.current.running:
            launcher.current.process.kill()
            launcher.current.wait(10)


def _text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def _part(html: str, start: str, end: str) -> str:
    return html.split(start, 1)[1].split(end, 1)[0]


def _start(client: TestClient, mode: str, confirm: str = ""):
    data = {"_token": "tok", "mode": mode, "confirm": confirm}
    return client.post("/runs/start", data=data, follow_redirects=False)


def test_today_shows_the_newest_plan_s_findings_and_says_a_booking_run_is_older(page, root):
    held = AGREES | {"buys_held_back": True, "causes": ["cash_shortfall"]}
    _run(root, "2026-09-09/092000-paper", orders=[])
    _run(root, "2026-09-16/084000-plan", orders=PLANNED, exits=EXITS, reconcile=held, egress={"verdict": "mismatch"})
    client, _ = page(live=True)
    html = client.get("/").text
    steps = _text(_part(html, '<ol class="steps">', "</ol>"))
    assert "2 warnings to read before you book" in steps and "Older than the latest plan." in steps
    assert "Buys and top-ups held back" in html and "Proposed sells" in html and "trailing_stop;below_ma100" in html
    assert IP not in html and CLIENT not in html
    _run(root, "2026-09-16/092000-live", orders=[])
    assert "Older than the latest plan." not in client.get("/").text


def test_an_order_without_a_verdict_is_said_on_today_also_after_a_later_plan(page, root):
    _run(root, "2026-09-16/084000-plan", orders=PLANNED, reconcile=AGREES, egress={"verdict": "match"})
    _run(root, "2026-09-16/092000-live", "failed:NetworkException", orders=BAD_WEEK)
    client, _ = page(live=True)
    states = r'<li class="(\w+)">\s*<h2><span class="n">'
    for later in (False, True):  # a plan cannot tell what became of the order
        if later:
            _run(root, "2026-09-16/094000-plan", orders=PLANNED)
        html = client.get("/").text
        assert re.findall(states, html)[:2] == ["done", "look"]
        step = _text(_part(html, "Latest booking run</h2>", "</li>"))
        assert "Order outcome uncertain. Look in Kite before you start another booking run." in step
        assert ("Older than the latest plan." in step) is later
        card = _text(_part(html, "Start a live run</h2>", "</ul>"))
        assert "Order outcome uncertain in 2026-09-16/092000-live . Look in Kite before you start another." in card


def test_what_else_a_booking_run_warns_of_is_said_until_a_later_plan(page, root):
    _run(root, "2026-09-16/084000-plan", orders=PLANNED)
    _run(root, "2026-09-16/092000-live", orders=[BAD_WEEK[0], BAD_WEEK[3]])
    client, _ = page(live=True)
    html = client.get("/").text
    assert "1 warning." in _text(_part(html, "Latest booking run</h2>", "</li>"))
    assert "1 warning to read before you start another." in _text(_part(html, "Start a live run</h2>", "</ul>"))
    _run(root, "2026-09-16/094000-plan", orders=PLANNED)
    html = client.get("/").text
    assert "before you start another" not in html and "Older than the latest plan." in html


def test_a_simulated_order_without_a_verdict_sends_nobody_to_kite(page, root):
    _run(root, "2026-09-16/092000-paper", "failed:OSError", orders=BAD_WEEK[1:2])
    _run(root, "2026-09-16/094000-plan", orders=PLANNED)
    assert "Look in Kite before you start another" not in page(live=True)[0].get("/").text


def test_a_day_that_was_booked_is_said_to_be_before_it_is_booked_again(page, root):
    _run(root, "2026-09-09/092000-live", orders=[])
    client, _ = page(live=True)
    assert "Booked today" not in client.get("/").text
    _run(root, "2026-09-16/092000-live", orders=[])
    html = client.get("/").text
    assert "Another run decides again and sends new orders." in _part(html, "Booked today", "</li>")
    assert "disabled" not in _booking_button(html)  # it is the owner's to decide
    assert "sends new orders" not in page()[0].get("/").text


def test_a_plan_of_another_day_is_said_to_be_one(page, root):
    _run(root, "2026-09-15/184000-plan", orders=PLANNED)
    html = page()[0].get("/").text
    assert "Not of today." in html and "not of today" in html


def _booking_button(html: str) -> str:
    found = re.search(r'<button[^>]*value="book"[^>]*>', html)
    assert found is not None
    return found[0]


@pytest.mark.parametrize("live", [True, False])
def test_the_booking_run_is_off_on_another_weekday_and_says_why(page, live):
    html = page(live=live)[0].get("/").text
    assert "disabled" not in _booking_button(html) and "Off today" not in html
    html = page(live=live, now=MONDAY)[0].get("/").text
    assert "disabled" in _booking_button(html) and "Off today: a booking run ends at once on any day but Wed" in html
    plan = re.search(r'<button[^>]*value="plan"[^>]*>', html)
    assert plan is not None and "disabled" not in plan[0]  # a plan is made on any day


def test_enter_in_the_field_of_the_word_presses_a_button_that_cannot_be_pressed(page):
    """A browser presses the first submit button of the form that the field is in."""
    html = page(live=True)[0].get("/").text
    (form,) = [f for f in re.findall(r"<form.*?</form>", html, re.DOTALL) if 'name="confirm"' in f]
    first, second = re.findall(r'<button type="submit"[^>]*>', form)
    assert "disabled" in first and "hidden" in first and 'value="book"' in second
    assert 'value="plan"' not in form and "placeholder" not in form


def test_a_booking_run_from_elsewhere_is_named_with_its_link_and_waited_for(page, root):
    _run(root, "2026-09-16/092000-live", "running", age=1)
    client, _ = page(live=True)
    html = client.get("/").text
    link = '<a href="/runs/2026-09-16/092000-live">'
    assert link in _part(html, '<p class="note elsewhere">', "</p>") and "two booking runs at once" in html
    assert link in _part(html, "Another booking run", "</li>") and link in _part(html, "Promote</h2>", "</li>")
    assert link in client.get("/promote").text
    asked = {"HX-Request": "true", DRAWN_UNDER: "drawn"}
    assert 'hx-get="/launch?of=found"' in html
    assert "HX-Redirect" not in client.get("/launch", params={"of": "found"}, headers=asked).headers
    meta = root / "2026-09-16" / "092000-live" / "run.json"
    meta.write_text(meta.read_text().replace('"running"', '"completed"'))
    assert client.get("/launch", params={"of": "found"}, headers=asked).headers["HX-Redirect"] == "/"


# ── the run that a start made ────────────────────────────────────────────────
MAKES_A_RUN = """
import json, os, pathlib, time
d = pathlib.Path(os.environ["RUNS_DIR"]) / "2026-09-16" / "092100-plan"
d.mkdir(parents=True)
meta = {"started": "2026-09-16T09:21:00+05:30", "status": "running", "mode": "plan"}
(d / "run.json").write_text(json.dumps(meta))
stamp = 1789530660.0
os.utime(d / "run.json", (stamp, stamp))
print("2026-09-16 09:21:00 INFO     Run artifacts → %s" % d)
"""
LOGIN = "https://kite.zerodha.com/connect/login?api_key=KEY123&v=3"
WAITS = f"""{MAKES_A_RUN}
print("Log in to Kite:")
print("  {LOGIN}")
print("Waiting for the redirect on http://127.0.0.1:8765/")
go = d.parent.parent / "go"
while not go.exists():
    time.sleep(0.02)
print("2026-09-16 09:22:00 INFO     Kite session established for X via redirect")
time.sleep(30)
"""


def _until(what: Callable[[], bool]) -> None:
    end = time.monotonic() + 10
    while not what():
        assert time.monotonic() < end
        time.sleep(0.02)


def test_the_directory_is_read_from_the_line_that_a_run_writes_wherever_runs_dir_is(tmp_path, monkeypatch, caplog):
    """RUNS_DIR is ``runs`` by default: the line has the path as it was given, and not from the root of the disk."""
    monkeypatch.chdir(tmp_path)
    for runs_dir in (Path("runs"), tmp_path / "a b" / "runs"):
        with caplog.at_level("INFO"):
            made = artifacts.RunArtifacts.create(runs_dir, started=WEDNESDAY, mode="live")
        named = launcher_mod.NAMES_ITS_RUN.search(caplog.messages[-1])
        assert named is not None and Path(named["path"]) == made.path and made.path.is_dir()


@pytest.mark.parametrize("relative", [True, False])
def test_the_run_a_start_made_is_shown_as_it_goes_and_its_login_once_as_a_button(page, root, relative):
    client, launcher = page(command=WAITS, runs_dir=Path("runs") if relative else root)
    assert _start(client, "plan").status_code == 303
    child = launcher.current
    assert child is not None
    _until(lambda: len(child.lines) >= 4)
    html = client.get("/").text
    assert 'href="/runs/2026-09-16/092100-plan"' in html and 'aria-label="The run that is going"' in html
    shown = LOGIN.replace("&", "&amp;")
    assert html.count(shown) == 1 and f'id="login" href="{shown}"' in html and LOGIN not in _text(html)
    assert "elsewhere" not in html  # it is this page's own
    assert "It said last" not in html
    (root / "go").touch()
    _until(lambda: "established" in child.lines[-1])
    html = client.get("/").text
    assert 'id="login"' not in html and "Kite waits for your login" not in html
    assert shown not in html and "the address of the login, which is over" in html
    assert "Kite session established" in _part(html, 'class="said"', "</p>")


@pytest.mark.parametrize("written_as", [logging_setup.CONSOLE_FORMAT, logging_setup.FILE_FORMAT])
def test_what_a_run_said_last_is_its_whole_message_in_its_output_and_in_its_log(written_as):
    said = "Not scheduled trading weekday (IST) – abort"
    record = logging.LogRecord("stocks_on_the_move.momentum", logging.INFO, "momentum.py", 121, said, None, None)
    line = logging.Formatter(written_as, logging_setup.DATE_FORMAT).format(record)
    assert line != said and display.message_of(line) == said
    assert display.message_of("Log in to Kite:") == "Log in to Kite:"


def test_a_start_that_ends_without_a_run_says_so_and_names_no_other(page, root):
    _run(root, "2026-09-16/092000-paper", orders=[])  # another's, and as new as it
    client, launcher = page(command="print('2026-09-16 09:21:00 INFO     Not scheduled trading weekday')")
    assert _start(client, "book").status_code == 303
    assert launcher.current is not None and launcher.current.wait(20) == 0
    ended = _text(_part(client.get("/").text, 'aria-label="The run started last">', "</section>"))
    assert "ended without a run" in ended and "cannot tell" not in ended
    assert "It said last: Not scheduled trading weekday" in ended and "092000-paper" not in ended


def test_a_start_that_fails_says_with_which_code(page):
    client, launcher = page(command="import sys; print('no such setting'); sys.exit(2)")
    assert _start(client, "plan").status_code == 303
    assert launcher.current is not None and launcher.current.wait(20) == 2
    ended = _text(_part(client.get("/").text, 'aria-label="The run started last">', "</section>"))
    assert "It stopped with exit code 2" in ended and "no such setting" in ended and "exited 2" in ended
    assert "ended without a run" in ended


@pytest.mark.parametrize("mode", ["plan", "book"])
def test_a_start_that_names_no_run_is_not_said_to_have_made_none(page, root, mode):
    """A run names its directory at INFO: under LOG_LEVEL=WARNING it can have sent its orders and not have said so."""
    client, launcher = page(command="print('2026-09-16 09:30:00 WARNING  a rally')", live=True)
    _run(root, "2026-09-16/092100-live", orders=[_order("BUY", "AAA", 5, "COMPLETE")])
    assert _start(client, mode, "LIVE").status_code == 303
    assert launcher.current is not None and launcher.current.wait(20) == 0
    ended = _text(_part(client.get("/").text, 'aria-label="The run started last">', "</section>"))
    assert "run not identified" in ended and "ended without a run" not in ended
    assert "the console cannot tell which run it made" in ended and "092100-live" not in ended
    assert ("and in Kite, before you start another" in ended) is (mode == "book")


# ── a run's page ─────────────────────────────────────────────────────────────
def test_the_first_page_of_a_run_has_its_findings_its_checks_and_its_orders(page, root):
    _run(root, "2026-09-16/092000-live", orders=BAD_WEEK, exits=EXITS)
    client, _ = page()
    html = client.get("/runs/2026-09-16/092000-live").text
    assert html.index('class="strip"') < html.index("Order outcome uncertain") < html.index('class="rail"')
    assert "90 of 134 filled" in _text(html) and "not on record" in html and "Real orders." in html
    assert "SELL LOST 150 requested, fill unknown · SENDING" in _text(html) and "0 of 150" not in html
    assert re.search(r'<td class="num unsure"[^>]*>unknown</td>', html) and "answered" not in html
    assert "3 warnings" in client.get("/runs/2026-09-16/092000-live/log").text
    _run(root, "2026-09-16/090000-paper", orders=BAD_WEEK[:1])
    html = client.get("/runs/2026-09-16/090000-paper").text
    assert "Simulated" in html and "Real orders." not in html


def test_a_table_of_a_run_that_goes_says_when_it_was_read(page, root):
    _run(root, "2026-09-16/092000-live", "running", orders=BAD_WEEK[:2], age=1)
    client, _ = page()
    assert "as it was at 09:21:00" in client.get("/runs/2026-09-16/092000-live/orders").text
    assert "on the way" in client.get("/runs/2026-09-16/092000-live/rail").text
    _run(root, "2026-09-16/090000-live", orders=BAD_WEEK[:1])
    assert "as it was at" not in client.get("/runs/2026-09-16/090000-live/orders").text


def test_the_runs_with_something_to_look_at_are_found_with_the_other_filters_kept(page, root):
    _run(root, "2026-09-16/092000-live", orders=BAD_WEEK)
    _run(root, "2026-09-16/090000-live", orders=[])
    _run(root, "2026-09-16/084000-plan", orders=[], egress={"verdict": "mismatch"})
    client, _ = page()

    def listed(**params) -> list[str]:
        return re.findall(r'<td><a href="/runs/2026-09-16/(\S+?)">\1', client.get("/runs", params=params).text)

    assert listed() == ["092000-live", "090000-live", "084000-plan"]
    assert listed(look="true") == ["092000-live", "084000-plan"]
    assert listed(look="true", mode="live") == ["092000-live"]
    html = unescape(client.get("/runs", params={"look": "true", "mode": "live"}).text)
    assert 'href="/runs?mode=plan&status=&look=true"' in html and 'href="/runs?mode=live&status="' in html


# ── promote ──────────────────────────────────────────────────────────────────
def _due(root: Path, mode: str, orders: list[dict]) -> None:
    path = _run(root, f"2026-09-16/092000-{mode}", orders=orders)
    (path / "portfolio_after.csv").write_text("AAA,5\n")
    (root / "next_portfolio.csv").write_text("AAA,5\n")
    (root / "current_portfolio.csv").write_text("BBB,2\n")
    os.utime(root / "current_portfolio.csv", (0, 0))


def test_promote_has_the_verdicts_before_the_button_and_claims_nothing_of_the_broker(page, root):
    _due(root, "live", BAD_WEEK[2:])
    client, _ = page(live=True)
    html = client.get("/promote").text
    assert "From a live run" in html and "Compare the next portfolio below with Kite's positions" in html
    head = re.findall(r"<th[^>]*>([a-z_ ]+)", _part(html, "Orders of that run", "</thead>"))
    assert head[:6] == list(findings.LEADING) and set(head) == set(ORDER_COLUMNS)
    assert html.index("Order turned down") < html.index('action="/promote"') and "simulated" not in html
    done = client.post("/promote", data={"_token": "tok"}).text
    assert "before you copy it" in html and "before you copy it" not in done
    assert "Portfolio promoted." in done and "The next run starts from it." in done and 'action="/promote"' not in done
    for claim in ("matches", "in sync", "reconciled"):
        assert claim not in done


def test_promote_says_that_a_paper_run_is_one_and_louder_where_the_console_is_live(page, root):
    _due(root, "paper", [_order("BUY", "AAA", 5, "COMPLETE")])
    html = page()[0].get("/promote").text
    assert "From a paper run" in html and "no order of it went to Kite" in html and "the console is live" not in html
    html = page(live=True)[0].get("/promote").text
    assert "This portfolio is simulated, and the console is live." in html
    assert "They may differ from what you hold in Kite." in html and "does not have them" not in html


# ── the cash ledger ──────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("typed", "amount"),
    [
        ("25000", 25000.0),
        ("25,000", 25000.0),
        ("1,25,000.50", 125000.5),
        ("125,000.5", 125000.5),
        ("12,34,56,789", 123456789.0),
        ("-1500", -1500.0),
        (" +7.25 ", 7.25),
    ],
)
def test_an_amount_is_read_as_it_is_put_in_india_or_in_the_west(typed, amount):
    assert writes.amount_of(typed) == amount


@pytest.mark.parametrize(
    "typed",
    ["", "1.234,50", "2,50,00", "25,00", "1,2345", ",500", "1e5", "nan", "inf", "0", "-0.00", "1.005", "25 000", "₹500"]
    + ["99999999999999999.99", "१२३", "1,25,0000", "0x10", "1_000"],
)
def test_an_amount_that_could_be_meant_as_another_is_refused(typed):
    with pytest.raises(ValueError, match="amount|nought|paise"):
        writes.amount_of(typed)


def _cash(root: Path) -> list[str]:
    return (root / "cash_ledger.csv").read_text().splitlines()[1:]


def _record(client: TestClient, over: str, **fields: str):
    return client.post("/account/cashflow", data={"_token": "tok", "over": over, **fields})


def test_a_row_is_shown_as_it_was_recorded_and_the_same_form_appends_it_once(page, root):
    (root / "cash_ledger.csv").write_text("date,amount,note\n2026-06-01,250000.00,seed\n")
    client, _ = page()
    form = {"amount": "1,25,000.50", "note": "second <deposit>", "day": "2026-09-16"}
    done = _record(client, "1", **form)
    receipt = _text(_part(done.text, '<div class="note good" role="status">', "</div>"))
    assert receipt.startswith("Deposit recorded. Row 2 of the ledger: 2026-09-16 · 125000.50 · second &lt;deposit&gt;")
    assert "stay as they are until a booking run has completed" in receipt
    again = _record(client, "1", **form)
    assert again.status_code == 409 and len(_cash(root)) == 2
    assert (
        "Its last row now, 2 of 2: 2026-09-16 · 125000.50" in _text(again.text) and 'value="1,25,000.50"' in again.text
    )
    assert _record(client, "2", amount="-500", note="out").status_code == 200 and len(_cash(root)) == 3
    assert "Withdrawal recorded." in client.get("/account", params={"recorded": 3, "under": "drawn"}).text
    for old in (0, -1, 4, 99):
        assert "recorded.</strong>" not in client.get("/account", params={"recorded": old, "under": "drawn"}).text
    for under in ({}, {"under": "other settings"}):  # with them the ledger can be another one
        assert "recorded.</strong>" not in client.get("/account", params={"recorded": 3, **under}).text


@pytest.mark.parametrize(
    ("field", "typed"),
    [
        ("amount", {"amount": "2,50,00", "note": ""}),
        ("note", {"amount": "100", "note": " "}),
        ("day", {"amount": "100", "note": "x", "day": "16/09/2026"}),
        ("", {"amount": "100", "note": "x", "over": "7"}),  # the ledger has changed: no field is wrong
    ],
)
def test_the_field_that_was_refused_is_the_one_that_is_marked(page, root, field, typed):
    (root / "cash_ledger.csv").write_text("date,amount,note\n2026-06-01,250000.00,seed\n")
    form = {"over": "1"} | typed
    html = _record(page()[0], form.pop("over"), **form).text
    marked = [tag for tag in re.findall(r"<input[^>]*>", html) if 'aria-invalid="true"' in tag]
    assert [re.findall(r'name="(\w+)"', tag) for tag in marked] == ([[field]] if field else [])
    assert all("cash-error" in tag for tag in marked) and 'id="cash-error"' in html and len(_cash(root)) == 1


def test_a_refused_row_keeps_what_was_typed_and_a_form_that_does_not_say_its_rows_appends_none(page, root):
    (root / "cash_ledger.csv").write_text("date,amount,note\n2026-06-01,250000.00,seed\n")
    client, _ = page()
    refused = _record(client, "1", amount="2,50,00", note="a note", day="2026-09-01")
    assert refused.status_code == 400 and len(_cash(root)) == 1
    for kept in ('value="2,50,00"', 'value="a note"', 'value="2026-09-01"'):
        assert kept in refused.text
    fields = {"_token": "tok", "amount": "100", "note": "x"}
    assert client.post("/account/cashflow", data=fields).status_code == 409 and len(_cash(root)) == 1


# ── research ─────────────────────────────────────────────────────────────────
def _backtest(root: Path, name: str, days: list[str], weeks: list[tuple[str, str]]) -> None:
    path = root / "backtests" / name
    path.mkdir(parents=True)
    (path / "summary.json").write_text(json.dumps({"label": name, "from": days[0], "to": days[-1]}))
    (path / "equity.csv").write_text("date,equity\n" + "".join(f"{day},1.0\n" for day in days))
    (path / "weekly.csv").write_text("date,bull\n" + "".join(f"{day},{bull}\n" for day, bull in weeks))


def test_the_weeks_of_the_regime_stand_on_the_days_of_the_chart(page, root):
    """The chart spans the days of all that are compared, and the weeks are of the first: they stand under its days."""
    assert research.regime_ribbon([]).marks == ()
    _backtest(root, "long", ["2026-01-01", "2026-04-11"], [])  # a hundred days
    _backtest(root, "short", ["2026-02-20", "2026-04-11"], [("2026-02-20", "true"), ("2026-02-27", "false")])
    every = {bt.name: bt for bt in research.list_backtests(root)}
    first, second = research.regime_ribbon([every["short"], every["long"]]).marks
    assert (first.at, first.wide, first.bull) == (50.0, 7.0, True)
    assert (second.at, second.wide, second.bull) == (57.0, 7.0, False)
    assert research.regime_ribbon([every["long"]]).marks == ()  # one that kept no weeks
    html = page()[0].get("/research", params={"select": ["short", "long"]}).text
    assert "Different test periods." in html
    assert "Different test periods." not in page()[0].get("/research", params={"select": ["short"]}).text
