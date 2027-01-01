"""The operator console (ADR-060, its pages ADR-062): the import boundary, the vendored files, and every read-only page.

The fixture tree is a ``runs/`` directory assembled from the golden fixtures'
inputs and expected tables (ADR-009) with hand-written ``run.json`` files, so
each page is checked against files whose content is known, cell by cell.
"""

from __future__ import annotations

import ast
import csv
import hashlib
import json
import os
import re
import shutil
import sys
import threading
import time
from datetime import date, datetime, timedelta
from html import escape, unescape
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from stocks_on_the_move import nse_history as nh
from stocks_on_the_move.context import IST
from stocks_on_the_move.kite_auth import SessionRecord
from stocks_on_the_move.ledger import append_cashflow
from stocks_on_the_move.reporting import EXIT_COLUMNS, PARKING_COLUMNS, TRIM_COLUMNS
from stocks_on_the_move.settings import EXAMPLE_SECTIONS
from stocks_on_the_move.ui import display, nse_files, writes
from stocks_on_the_move.ui import launcher as launcher_mod
from stocks_on_the_move.ui import runs as runs_mod
from stocks_on_the_move.ui.app import DRAWN_UNDER, create_app, main, open_when_up, parse_args
from stocks_on_the_move.ui.configuration import Configuration
from stocks_on_the_move.ui.launcher import UPDATE_COMMAND, Launcher, LauncherBusy

UI_DIR = Path(__file__).resolve().parents[1] / "src" / "stocks_on_the_move" / "ui"
GOLDEN = Path(__file__).parent / "fixtures" / "golden"
EXPECTED = GOLDEN / "expected" / "odd_week"
NOW = datetime(2026, 9, 14, 12, 0, tzinfo=IST)
NEWEST = "2026-09-09/100000-paper"
ABANDONED = "2026-09-13/155259-paper"


# ── the boundary and the vendored files ──────────────────────────────────────
FORBIDDEN = {"rules", "indicators", "pipeline", "broker", "candles", "universe", "momentum", "backtest"}


def test_the_console_imports_nothing_from_the_strategy():
    """ADR-031: the column lists, the settings, the ledger readers, the session helpers, and nothing else."""
    checked = 0
    for py in sorted(UI_DIR.rglob("*.py")):
        for node in ast.walk(ast.parse(py.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("stocks_on_the_move"):
                parts = node.module.split(".")
                module = parts[1] if len(parts) > 1 else ""
                assert module not in FORBIDDEN, f"{py.name} imports stocks_on_the_move.{module}"
                if module == "execution":
                    assert {a.name for a in node.names} == {"ORDER_COLUMNS"}, py.name
                checked += 1
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] != "kiteconnect", py.name
                    parts = alias.name.split(".")
                    if parts[0] == "stocks_on_the_move" and len(parts) > 1:
                        assert parts[1] not in FORBIDDEN, f"{py.name} imports {alias.name}"
    assert checked > 0


def test_vendored_files_match_their_manifest():
    vendor = UI_DIR / "static" / "vendor"
    listed: dict[str, str] = {}
    for line in (vendor / "VERSIONS").read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            name, _version, digest, _upstream = line.split()
            listed[name] = digest
    assert set(listed) == {p.name for p in vendor.iterdir() if p.name != "VERSIONS"}
    for name, digest in listed.items():
        assert hashlib.sha256((vendor / name).read_bytes()).hexdigest() == digest, name


# ── the fixture tree ─────────────────────────────────────────────────────────
def _meta(mode: str, started: str, status: str, **extra) -> dict:
    meta = {
        "started": started,
        "finished": None,
        "status": status,
        "mode": mode,
        "version": "0.1.0",
        "commit": "abc1234",
        "settings": {"RUNS_DIR": "runs"},
    }
    meta.update(extra)
    return meta


def _write_run(path: Path, meta: dict, tables: dict[str, Path] | None = None, log=(), mtime: float | None = None):
    path.mkdir(parents=True)
    (path / "run.json").write_text(json.dumps(meta, indent=2) + "\n")
    for name, src in (tables or {}).items():
        shutil.copy(src, path / name)
    if log:
        (path / "run.log").write_text("\n".join(log) + "\n")
    if mtime is not None:
        for p in path.iterdir():
            os.utime(p, (mtime, mtime))


def _positions(path: Path) -> dict[str, int]:
    with path.open(newline="") as f:
        return {sym: int(qty) for sym, qty in csv.reader(f)}


@pytest.fixture
def runs_tree(tmp_path) -> Path:
    root = tmp_path / "runs"
    root.mkdir()
    shutil.copy(GOLDEN / "cash_ledger.csv", root / "cash_ledger.csv")
    shutil.copy(GOLDEN / "trades_ledger.csv", root / "trades_ledger.csv")
    shutil.copy(GOLDEN / "portfolio_before.csv", root / "current_portfolio.csv")
    shutil.copy(EXPECTED / "portfolio_after.csv", root / "next_portfolio.csv")
    (root / "strategy_state.json").write_text('{"last_resize_date": "2026-09-09"}\n')

    # every table a run with the defaults writes: trims.csv is there only when a run trims (ADR-043), and
    # parking.csv only when it trades a liquid fund or means to (ADR-056)
    written = [t for t in runs_mod.TABLE_ORDER if t not in ("portfolio_before", "trims", "parking")]
    golden_tables = {f"{t}.csv": EXPECTED / f"{t}.csv" for t in written}
    golden_tables["portfolio_before.csv"] = GOLDEN / "portfolio_before.csv"
    # the newest completed booking run: every golden table and the closing numbers
    _write_run(
        root / "2026-09-09" / "100000-paper",
        _meta(
            "paper",
            "2026-09-09T10:00:00+05:30",
            "completed",
            finished="2026-09-09T10:04:00+05:30",
            cash_before=25000.0,
            equity_before=1200000.0,
            positions_before=_positions(GOLDEN / "portfolio_before.csv"),
            universe_size=37,
            regime={"index_close": 25000.0, "ma200": 24000.0, "bull": True},
            ranked_count=22,
            last_resize_date_before="2026-08-26",
            resize_performed=True,
            last_resize_date_after="2026-09-09",
            cash_after=465996.5143,
            equity_after=1250000.0,
            positions_after=_positions(EXPECTED / "portfolio_after.csv"),
        ),
        tables=golden_tables,
        log=["2026-09-09 10:00:00 INFO pipeline:448 Portfolio value at start: 1175000.00", "... done"],
    )
    # an older completed paper run: only its closing numbers matter
    _write_run(
        root / "2026-09-02" / "100000-paper",
        _meta(
            "paper",
            "2026-09-02T10:00:00+05:30",
            "completed",
            finished="2026-09-02T10:03:00+05:30",
            cash_after=30000.0,
            equity_after=1180000.0,
            positions_after={"ANCHOR": 2000},
        ),
        tables={"portfolio_after.csv": GOLDEN / "portfolio_before.csv"},
    )
    # a plan: completed, books nothing, must stay out of the account and the equity series
    _write_run(
        root / "2026-09-10" / "183000-plan",
        _meta(
            "plan",
            "2026-09-10T18:30:00+05:30",
            "completed",
            finished="2026-09-10T18:31:00+05:30",
            cash_after=1.0,
            equity_after=1.0,
            positions_after={},
        ),
        tables={"ranking.csv": EXPECTED / "ranking.csv"},
    )
    # abandoned: run.json still says running and every file is an hour old
    _write_run(
        root / "2026-09-13" / "155259-paper",
        _meta(
            "paper",
            "2026-09-13T15:52:59+05:30",
            "running",
            universe_size=501,
            regime={"index_close": 23398.1, "ma200": 24543.87, "bull": False},
        ),
        tables={"universe.csv": EXPECTED / "universe.csv", "ranking.csv": EXPECTED / "ranking.csv"},
        log=["2026-09-13 15:53:00 INFO pipeline:476 Index 23398.10 vs 200-day MA 24543.87 → BEAR"],
        mtime=(NOW - timedelta(hours=1)).timestamp(),
    )
    # still running: a minute old
    _write_run(
        root / "2026-09-14" / "113000-paper",
        _meta("paper", "2026-09-14T11:30:00+05:30", "running"),
        tables={"portfolio_before.csv": GOLDEN / "portfolio_before.csv"},
        log=["starting"],
        mtime=(NOW - timedelta(minutes=1)).timestamp(),
    )
    # a failed live run: books, but never completed
    _write_run(
        root / "2026-09-01" / "100000-live",
        _meta("live", "2026-09-01T10:00:00+05:30", "failed:BrokerError", finished="2026-09-01T10:00:30+05:30"),
    )
    # the symlink the run leaves behind, which the list must skip
    (root / "latest").symlink_to("2026-09-14/113000-paper", target_is_directory=True)

    # two backtests (ADR-023 outputs)
    for label, end in (("slope", 199327.58), ("blend", 210000.0)):
        bt = root / "backtests" / f"2022-07-13_2026-09-09-{label}"
        bt.mkdir(parents=True)
        summary = {
            "note": "Relative comparison only: today's constituents over the whole range (survivorship bias).",
            "label": label,
            "from": "2022-07-13",
            "to": "2026-09-09",
            "weeks": 3,
            "start_equity": 100000.0,
            "end_equity": end,
            "cagr": 0.18,
            "max_drawdown": -0.1,
            "trades": 2,
        }
        (bt / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        (bt / "equity.csv").write_text(
            "date,cash,market_value,equity,positions,exposure\n"
            "2022-07-13,100000.000000,0.000000,100000.000000,0,0.000000\n"
            "2022-07-20,50000.000000,52000.000000,102000.000000,5,0.509804\n"
            f"2022-07-27,50000.000000,{end - 50000:.6f},{end:.6f},5,0.500000\n"
        )
        (bt / "weekly.csv").write_text(
            "date,bull,ranked,exits,buys,resize_performed,equity\n"
            "2022-07-13,false,153,0,0,true,100000.000000\n"
            "2022-07-20,true,181,0,5,false,102000.000000\n"
            f"2022-07-27,true,190,1,1,false,{end:.6f}\n"
        )
        (bt / "trades.csv").write_text(
            "date,timestamp,side,symbol,qty,price,fees_pct,slippage_pct,cash_delta,reason\n"
            "2022-07-20,2022-07-20T10:00:00+05:30,BUY,ELECON,10,169.2000,0.001500,0.000500,-1695.38,new_position\n"
            "2022-07-27,2022-07-27T10:00:00+05:30,SELL,ELECON,10,180.0000,0.001500,0.000500,1796.40,rank_cutoff\n"
        )
        (bt / "params.json").write_text(json.dumps({"params": {"score": label}}, indent=2) + "\n")
    return root


ASKED = {"HX-Request": "true", DRAWN_UNDER: "drawn"}  # as a part of a page asks for itself anew


def _console(settings, *, environment=None, launcher: Launcher | None = None, now=lambda: NOW) -> TestClient:
    """The console over a settings object, with a token and an identity that the tests know."""
    configuration = Configuration(settings, environment or {}, {}, token="tok", identity="drawn")
    return TestClient(create_app(configuration, now=now, allowed_hosts=["testserver"], launcher=launcher))


@pytest.fixture
def client(make_settings, runs_tree) -> TestClient:
    return _console(make_settings(state_files=False, runs_dir=runs_tree))


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def _as_in_the_file(html: str) -> str:
    """The page with its switch to the file's own text on (ADR-062): a cell that has a title shows the title."""
    return re.sub(r'<td([^>]*) title="([^"]*)">[^<]*</td>', r"<td\1>\2</td>", html)


def _table_cells(html: str) -> list[list[str]]:
    """The body of a page's first table, as the file has it."""
    body = _as_in_the_file(html).split("<tbody>")[1].split("</tbody>")[0]
    return [
        [unescape(cell) for cell in re.findall(r"<td[^>]*>([^<]*)</td>", row)]
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.DOTALL)
    ]


def _chart_data(html: str) -> dict:
    return json.loads(html.split('id="equity-data">')[1].split("</script>")[0])


# ── runs ─────────────────────────────────────────────────────────────────────
def test_runs_page_lists_every_run_newest_first_with_its_status(client):
    html = client.get("/runs").text
    order = [
        "2026-09-14/113000-paper",
        ABANDONED,
        "2026-09-10/183000-plan",
        NEWEST,
        "2026-09-02/100000-paper",
        "2026-09-01/100000-live",
    ]
    positions = [html.index(f'href="/runs/{run_id}"') for run_id in order]
    assert positions == sorted(positions)
    assert "6 shown" in html
    assert html.count("status-completed") == 3
    for status in ("running", "abandoned", "failed"):
        assert html.count(f"status-{status}") == 1, status
    assert "latest" not in html.split("<tbody>")[1]


def test_runs_page_filters_by_mode_and_by_status(client):
    html = client.get("/runs", params={"mode": "plan"}).text
    assert "183000-plan" in html and "100000-paper" not in html
    html = client.get("/runs", params={"status": "abandoned"}).text
    assert "155259-paper" in html and "113000-paper" not in html
    assert "no runs under" in client.get("/runs", params={"mode": "kill"}).text


def test_run_summary_shows_the_rail_and_the_closing_numbers(client):
    html = client.get(f"/runs/{NEWEST}").text
    assert html.count('<li class="done">') == 12
    assert "465,996.51" in html and "1,250,000.00" in html and "BULL" in html
    assert "status-completed" in html and "abc1234" in html
    assert "performed" in html and "2026-08-26" in html


def test_a_run_that_trims_has_a_table_of_it_and_another_run_has_none(client, runs_tree, tmp_path):
    table = tmp_path / "trims.csv"
    table.write_text(",".join(TRIM_COLUMNS) + "\nAAA,160,100.0,0.16,100,SELL\n")
    _write_run(
        runs_tree / "2026-09-03" / "100000-paper",
        _meta("paper", "2026-09-03T10:00:00+05:30", "completed"),
        tables={"trims.csv": table},
    )
    page = client.get("/runs/2026-09-03/100000-paper/trims").text
    assert "target_qty" in page and "0.16" in page and "AAA" in page
    assert ">trims</a>" in client.get("/runs/2026-09-03/100000-paper").text
    assert ">trims</a>" not in client.get(f"/runs/{NEWEST}").text and ">sizing</a>" in page


def test_a_run_with_units_of_a_liquid_fund_shows_them_beside_the_cash_and_another_shows_no_such_line(
    client, runs_tree, tmp_path
):
    table = tmp_path / "parking.csv"
    table.write_text(",".join(PARKING_COLUMNS) + "\nLIQUID1,BUY,park,12,1140.01,12,1140.01,BUY\n")
    parked = {
        "setting": "LIQUID1",
        "units_before": {},
        "units_after": {"LIQUID1": 12},
        "value_after": 13_680.0,
        "doubts": {},
        "not_credited": False,
    }
    for page in (client.get(f"/runs/{NEWEST}").text, client.get("/account").text):
        assert "Parked" not in page and ">parking</a>" not in page

    def ran(day: str, **more) -> None:
        _write_run(
            runs_tree / day / "100000-paper",
            _meta(
                "paper",
                f"{day}T10:00:00+05:30",
                "completed",
                finished=f"{day}T10:04:00+05:30",
                cash_after=100.0,
                equity_after=50_000.0,
                positions_after={"AAA": 3},
                parked=parked | more,
            ),
            tables={"parking.csv": table},
        )

    ran("2026-09-16")
    run_page = client.get("/runs/2026-09-16/100000-paper").text
    assert ">parking</a>" in run_page and "<dt>Parked</dt><dd>none → LIQUID1 × 12</dd>" in run_page
    assert "average_price" in client.get("/runs/2026-09-16/100000-paper/parking").text
    account = client.get("/account").text
    assert '<dt>Parked</dt><dd><span title="13680.0">13,680.00</span> <small>LIQUID1 × 12</small></dd>' in account
    assert "<dt>Positions</dt><dd>1</dd>" in account  # and units are none of them
    held = {row[0]: row[1] for row in _table_cells(account.split('id="holdings"')[1])}
    assert held["AAA"] == "3" and held["LIQUID1"] == "12"  # beside the two files, which have the units too

    ran("2026-09-17", units_before={"LIQUID1": 12}, value_after=None, doubts={"LIQUID1": "units_differ"})
    run_page = client.get("/runs/2026-09-17/100000-paper").text
    assert "LIQUID1 × 12 → LIQUID1 × 12 <small>no order in LIQUID1: units_differ</small></dd>" in run_page
    assert "LIQUID1 × 12" in client.get("/account").text  # units nobody could value are still there


@pytest.mark.parametrize(("performed", "word"), [(True, "performed"), (False, "not performed")])
def test_the_summary_says_whether_the_rebalance_was_performed(client, runs_tree, performed, word):
    meta = _meta("paper", "2026-09-03T10:00:00+05:30", "completed", resize_performed=performed)
    _write_run(runs_tree / "2026-09-03" / "100000-paper", meta | {"last_resize_date_after": "2026-08-26"})
    html = " ".join(client.get("/runs/2026-09-03/100000-paper").text.split())
    assert (
        f"<dt>Resize</dt><dd>{word} <small>last resize never → 2026-08-26</small></dd>" in html
    )  # not due, or off (ADR-043)


def test_an_abandoned_run_is_named_and_its_rail_stops_where_the_files_do(client):
    html = client.get(f"/runs/{ABANDONED}").text
    assert "No recent activity" in html and "status-abandoned" in html
    assert html.count('<li class="done">') == 3  # universe size, regime and the ranking are the only evidence
    assert "BEAR" in html
    still_running = client.get("/runs/2026-09-14/113000-paper").text
    assert "status-running" in still_running and "No recent activity" not in still_running


def test_a_table_shows_the_file_cell_for_cell_and_marks_the_held_names(client):
    html = client.get(f"/runs/{NEWEST}/ranking").text
    rows = _rows(EXPECTED / "ranking.csv")
    assert _table_cells(html) == [list(row.values()) for row in rows]  # every cell, in the file's order
    assert html.count('<tr class="held">') == sum(r["held"] == "true" for r in rows)
    assert f"{len(rows)} rows" in html
    seen = re.findall(r"<td[^>]*>([^<]*)</td>", html.split("<tbody>")[1].split("</tr>")[0])
    assert seen == [  # and what is seen of the first row, not only what its titles say
        value if column in display.TEXT_COLUMNS else display.number(value) for column, value in rows[0].items()
    ]
    assert seen != list(rows[0].values())


def test_sorting_is_a_round_trip_and_htmx_gets_only_the_table(client):
    url = f"/runs/{NEWEST}/ranking"
    full = client.get(url, params={"sort": "score", "desc": "true"}).text
    assert "<html" in full
    partial = client.get(url, params={"sort": "score", "desc": "true"}, headers=ASKED).text
    partial = _as_in_the_file(partial)
    assert "<html" not in partial and "<table" in partial
    # the ranking now ends in an unrankable tail whose score is blank (ADR-033), and a blank sorts
    # last ascending but first descending, so pin the round trip on the two scores' relative order
    scored = [r for r in _rows(EXPECTED / "ranking.csv") if r["score"]]
    top = max(scored, key=lambda r: float(r["score"]))["score"]
    bottom = min(scored, key=lambda r: float(r["score"]))["score"]
    body = partial.split("<tbody>")[1]
    assert body.index(f">{top}<") < body.index(f">{bottom}<")
    ascending = client.get(url, params={"sort": "score"}, headers=ASKED).text
    body = _as_in_the_file(ascending).split("<tbody>")[1]
    assert body.index(f">{bottom}<") < body.index(f">{top}<")
    assert f">{bottom}<" in body.split("</tr>")[0]  # ascending still opens on the lowest score


def test_sort_rows_puts_numbers_first_then_text_then_blanks():
    rows = [{"v": "b"}, {"v": ""}, {"v": "10"}, {"v": "9.5"}, {"v": "a"}]
    assert [r["v"] for r in runs_mod.sort_rows(rows, "v")] == ["9.5", "10", "a", "b", ""]
    assert [r["v"] for r in runs_mod.sort_rows(rows, "v", descending=True)] == ["", "b", "a", "10", "9.5"]
    assert runs_mod.sort_rows(rows, None) is rows


def test_headerless_portfolio_tables_get_their_columns(client):
    html = client.get(f"/runs/{NEWEST}/portfolio_after").text
    assert ">symbol<" in html and ">quantity<" in html
    for sym, qty in _positions(EXPECTED / "portfolio_after.csv").items():
        assert f">{sym}<" in html and f">{qty}<" in html


def test_a_table_not_written_yet_shows_its_columns_and_says_so(client):
    html = client.get(f"/runs/{ABANDONED}/exits").text
    assert "not written yet" in html
    for column in EXIT_COLUMNS:
        assert f">{column}<" in html, column


def test_log_and_meta_tabs(client):
    assert "Portfolio value at start: 1175000.00" in client.get(f"/runs/{NEWEST}/log").text
    meta = client.get(f"/runs/{NEWEST}/meta").text
    assert "equity_after" in meta and "1250000.0" in meta


def test_unknown_runs_tables_and_path_tricks_are_not_found(client):
    assert client.get("/runs/2026-09-09/999999-paper").status_code == 404
    assert client.get(f"/runs/{NEWEST}/nonsense").status_code == 404
    assert client.get("/runs/..%2F..%2F/100000-paper").status_code == 404
    assert client.get("/runs/2026-09-09/..%2F..%2Fcash_ledger.csv").status_code == 404
    assert client.get("/research/..%2F..").status_code == 404


def test_a_host_outside_loopback_is_refused(client):
    assert client.get("/runs", headers={"host": "evil.example"}).status_code == 400
    assert client.get("/runs").status_code == 200


# ── how a number is written (ADR-062) ────────────────────────────────────────
@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("65.190000", "65.19"),
        ("24031.761000000002", "24031.761"),
        ("0.18437", "0.1844"),
        ("-240480.00", "-240480"),
        ("0.00001234", "0.00001234"),  # it would read as nought, and it is not
        ("-0.00004", "-0.00004"),
        ("0.00", "0"),
        ("-0.0", "0"),
        ("500", "500"),
        ("007", "007"),
        ("1e-05", "1e-05"),
        ("2026-09-09", "2026-09-09"),
        ("1.2.3", "1.2.3"),
        ("ZETA-BE", "ZETA-BE"),
        ("nan", "nan"),
        ("", ""),
        ("1234567890123456789012345678901234567890.50", "1234567890123456789012345678901234567890.5"),  # of any length
        ("-0." + "0" * 60 + "1", "-0." + "0" * 60 + "1"),
    ],
)
def test_a_number_has_at_most_four_decimals_and_is_never_shown_as_nought_when_it_is_not(text, shown):
    assert display.number(text) == shown


def test_a_cell_keeps_the_file_s_text_and_a_column_its_decimal_points_under_each_other(tmp_path):
    table = runs_mod.Table(
        columns=["symbol", "price", "qty"],
        rows=[
            {"symbol": "AAA", "price": "10.5000", "qty": "3"},
            {"symbol": "BBB", "price": "7", "qty": ""},
            {"symbol": "CCC", "price": "1.123456", "qty": "12"},
            {"symbol": "DDD", "price": "0.0000001", "qty": "1"},
        ],
    )
    assert [(c.name, c.numeric) for c in display.columns(table)] == [("symbol", False), ("price", True), ("qty", True)]
    rows = display.cells(table)
    assert [[cell.raw for cell in cells] for _, cells in rows] == [list(row.values()) for row in table.rows]
    prices = [cells[1] for _, cells in rows]
    assert [c.shown for c in prices] == ["10.5", "7", "1.1235", "0.0000001"]
    assert [(c.pad, c.pointless, c.changed) for c in prices] == [
        (3, False, True),
        (4, True, False),
        (0, False, True),
        (0, False, False),
    ]


def test_words_names_and_dates_are_never_read_as_numbers():
    rows = [{"symbol": "0007.3000", "note": "12.50", "amount": "12.50"}]
    (_, cells), *_ = display.cells(runs_mod.Table(columns=["symbol", "note", "amount"], rows=rows))
    assert [(c.shown, c.numeric) for c in cells] == [("0007.3000", False), ("12.50", False), ("12.5", True)]
    assert display.one_cell("12.50").shown == "12.50" and display.one_cell(12.50).shown == "12.5"  # a summary's fields


def test_a_backtest_opens_with_its_fractions_in_per_cent_and_its_ratio_as_a_ratio():
    summary = {"cagr": 0.1844, "return_over_volatility": 0.98761, "max_drawdown": -0.2, "trades": 300, "turnover": 4.2}
    shown = {h.label: (h.shown, h.raw) for h in display.headlines(summary)}
    assert shown == {
        "Annualised return": ("18.4%", "0.1844"),
        "Return over volatility": ("0.9876", "0.98761"),
        "Maximum drawdown, weekly marks": ("-20.0%", "-0.2"),
        "Trades": ("300", "300"),
    }
    # the fall by daily closes stands first where the summary has it: weekly marks can miss most of one (ADR-038)
    labels = [(h.label, h.shown) for h in display.headlines({"max_drawdown": -0.05, "max_drawdown_daily": -0.35})]
    assert labels == [("Maximum drawdown, daily closes", "-35.0%"), ("Maximum drawdown, weekly marks", "-5.0%")]
    assert [display.percent(v) for v in (0.00012, -0.0004, 0.0, 0.1844, None)] == [
        "0.01%",
        "-0.04%",
        "0.0%",
        "18.4%",
        "",
    ]


def test_a_table_has_the_tools_above_it_and_the_promote_comparison_has_no_filter(client, settled):
    ranking = client.get(f"/runs/{NEWEST}/ranking").text
    assert 'data-tools="table"' in ranking and "data-filter" in ranking and "data-raw" in ranking
    promote = client.get("/promote").text
    assert "data-filter" not in promote  # no change can be out of sight


# ── the account ──────────────────────────────────────────────────────────────
def test_account_page_reads_the_newest_booking_run_and_the_ledgers(client):
    html = client.get("/account").text
    assert f"/runs/{NEWEST}" in html and "465,996.51" in html and "1,250,000.00" in html
    for sym, qty in _positions(EXPECTED / "portfolio_after.csv").items():
        assert f">{sym}<" in html and f">{qty}<" in html
    # the equity series: the two completed paper runs; the plan and the failed live run stay out
    data = _chart_data(html)
    assert data["labels"] == ["paper"]
    assert data["series"] == [[1180000.0, 1250000.0]]
    assert data["x"] == [runs_mod.epoch_seconds("2026-09-02"), runs_mod.epoch_seconds("2026-09-09")]
    # the ledgers and the state file as they are on disk
    html = _as_in_the_file(html)
    assert ">deposit<" in html and ">HOLDFAST<" in html and ">-240480.00<" in html
    assert "read-only" in html and "2026-09-09" in html


def test_account_page_before_the_first_booking_run(make_settings, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    client = _console(make_settings(state_files=False, runs_dir=empty))
    html = client.get("/account").text
    assert "No completed booking run" in html
    assert client.get("/runs").status_code == 200 and client.get("/research").status_code == 200


# ── research ─────────────────────────────────────────────────────────────────
def test_research_compares_the_backtests_and_pins_the_note(client):
    html = _as_in_the_file(client.get("/research").text)
    assert html.index("Read first") < html.index("Summary side by side")
    assert "Relative comparison only" in html
    assert ">slope<" in html and ">blend<" in html
    assert ">199327.58<" in html and ">210000.0<" in html
    data = _chart_data(html)
    assert set(data["labels"]) == {"slope", "blend"} and len(data["x"]) == 3
    assert html.count('class="bull"') == 2 and html.count('class="bear"') == 1
    only = _as_in_the_file(client.get("/research", params={"select": "2022-07-13_2026-09-09-slope"}).text)
    assert ">199327.58<" in only and _chart_data(only)["labels"] == ["slope"]
    assert ">210000.0<" not in only


def test_research_shows_how_each_backtest_was_made_and_says_when_they_differ(client, runs_tree):
    """ADR-038: a summary names its conventions; one written before it is read as the old ones."""
    both_old = client.get("/research").text
    assert "Not made the same way" not in both_old and both_old.count("Read first") == 1  # one note, shared
    assert re.search(r"<th>fill</th>(<td[^>]*>close</td>){2}", both_old)
    assert re.search(r"<th>measured_from</th>(<td[^>]*>first_mark</td>){2}", both_old)
    assert "<th>max_drawdown_daily</th>" not in both_old  # no summary on the page has it

    made = {"fill": "open", "locked": "refuse", "slippage": "tiered", "slippage_scale": 1.0, "charges": "flat"}
    summary = {
        "note": "Relative comparison only. Fills at the run date's open; slippage by turnover tier, a guess.",
        "label": "realistic",
        "from": "2022-07-13",
        "to": "2026-09-09",
        "weeks": 3,
        "start_equity": 100000.0,
        "end_equity": 150000.0,
        "cagr": 0.09,
        **made,
        "weekday": "wed",
        "measured_from": "starting_cash",
        "max_drawdown_daily": -0.31,
        "refused_locked_buys": 4,
    }
    bt = runs_tree / "backtests" / "2022-07-13_2026-09-09-realistic"
    bt.mkdir()
    (bt / "summary.json").write_text(json.dumps(summary))

    html = client.get("/research").text
    assert html.index("Not made the same way") < html.index("Summary side by side")
    assert "differ in fill, locked, slippage, measured_from." in html and "before ADR-038" in html
    assert "Read first (realistic):" in html and "slippage by turnover tier" in html  # each note, with whose it is
    assert re.search(r"Read first \((slope, blend|blend, slope)\):", html)
    assert re.search(r"<th>fill</th><td[^>]*>open</td>(<td[^>]*>close</td>){2}", html)  # the newest first
    assert re.search(r"<th>weekday</th><td[^>]*>wed</td>(<td[^>]*></td>){2}", html)  # the older ones did not say
    assert re.search(r"<th>max_drawdown_daily</th><td[^>]*>-0.31</td>(<td[^>]*></td>){2}", html)
    assert html.index("<th>fill</th>") < html.index("<th>cagr</th>") < html.index("<th>refused_locked_buys</th>")

    alone = client.get("/research", params={"select": bt.name}).text
    assert "Not made the same way" not in alone and "Read first:" in alone
    assert client.get(f"/research/{bt.name}").status_code == 200  # a result with a summary and no tables opens


def test_research_says_what_each_backtest_was_made_from_and_reads_one_that_names_no_source_as_the_cache(
    client, runs_tree
):
    """ADR-039: a replay of a store of NSE's daily files beside one of the Kite cache."""
    made = {"fill": "open", "locked": "refuse", "slippage": "tiered", "slippage_scale": 1.0, "charges": "flat"}
    said = {**made, "weekday": "wed", "measured_from": "starting_cash", "from": "2022-07-13", "to": "2026-09-09"}
    kite = {**said, "label": "cache", "weeks": 3, "cagr": 0.09, "note": "Relative comparison only. Fills at the open."}
    store = {
        **said,
        "label": "files",
        "weeks": 3,
        "cagr": 0.12,
        "note": "Rests on assumptions: NSE's daily files. Quote a figure of this summary only with this note.",
        "source": "nse",
        "store": "b750fa22c18c" + "0" * 52,
        "store_to": "2026-12-24",
        "scheme_fall": 10.0,
        "stopped_recovery": 0.5,
        "write_down_after": 60,
        "write_off_after": 250,
        "gaps": 1,
        "gap_days": "2024-04-06",
        "refused_no_cash": 0,
        "refused_unsettled": 2,
        "count_changes": 31,
        "received_fractions": 1204.5,
        "received_rights": 310.25,
        "received_schemes": 88000.0,
        "received_recoveries": 4100.75,
        "write_downs": 9,
        "write_downs_ended": 4,
        "write_offs": 3,
        "written_off": 8201.5,
        "written_down_at_end": 2,
        "written_down_at_end_value": 1500.25,
        "held_through_unresolved": 14,
        "held_through_late": 1,
        "held_through_unread": 3,
        "sold_before_credit": 6,
        "sold_before_credit_value": 91250.5,
        "a_later_field": 7,  # one the console does not know: listed after those it does
    }
    names = {}
    for summary, stamp in ((kite, 3_000_000_000), (store, 3_000_000_001)):  # the store's replay is the newest
        names[summary["label"]] = f"2022-07-13_2026-09-09-{summary['label']}"
        directory = runs_tree / "backtests" / names[summary["label"]]
        directory.mkdir()
        (directory / "summary.json").write_text(json.dumps(summary))
        os.utime(directory / "summary.json", (stamp, stamp))

    html = _as_in_the_file(client.get("/research", params={"select": list(names.values())}).text)
    # the two say how they were made, so nothing here was written before ADR-038: what differs is the source
    differ = "differ in source, store, scheme_fall, stopped_recovery, write_down_after, write_off_after."
    assert differ in html and "before ADR-038" not in html
    assert "Read first (files):" in html and "Rests on assumptions" in html and "Read first (cache):" in html
    assert re.search(r"<th>source</th><td[^>]*>nse</td><td[^>]*>kite</td>", html)
    assert re.search(r"<th>store</th><td[^>]*>b750fa22c18c0+</td><td[^>]*></td>", html)
    assert re.search(r"<th>scheme_fall</th><td[^>]*>10.0</td><td[^>]*></td>", html)
    assert re.search(r"<th>gap_days</th><td[^>]*>2024-04-06</td><td[^>]*></td>", html)
    # and what a share that stopped trading was written down to, and when (ADR-039)
    assert re.search(r"<th>stopped_recovery</th><td[^>]*>0.5</td><td[^>]*></td>", html)
    assert re.search(r"<th>write_down_after</th><td[^>]*>60</td><td[^>]*></td>", html)
    assert re.search(r"<th>write_off_after</th><td[^>]*>250</td><td[^>]*></td>", html)
    of_stopped = ("stopped_recovery", "write_down_after", "write_off_after")
    made_from = ("measured_from", "source", "store", "scheme_fall", *of_stopped, "gaps", "start_equity")
    order = [html.index(f"<th>{name}</th>") for name in made_from]
    assert order == sorted(order)  # what it was made from, beside how
    once = ("source", "store", "gaps", "gap_days", *of_stopped)
    assert all(html.count(f"<th>{name}</th>") == 1 for name in once)  # and once
    # what the walk between two runs did to the store's account (ADR-039), after the orders that were refused
    assert re.search(r"<th>count_changes</th><td[^>]*>31</td><td[^>]*></td>", html)
    assert re.search(r"<th>received_fractions</th><td[^>]*>1204.5</td><td[^>]*></td>", html)
    assert re.search(r"<th>received_rights</th><td[^>]*>310.25</td><td[^>]*></td>", html)
    assert re.search(r"<th>received_schemes</th><td[^>]*>88000.0</td><td[^>]*></td>", html)
    # and what the close of a session booked for a share that had stopped
    assert re.search(r"<th>received_recoveries</th><td[^>]*>4100.75</td><td[^>]*></td>", html)
    assert re.search(r"<th>write_downs_ended</th><td[^>]*>4</td><td[^>]*></td>", html)
    assert re.search(r"<th>written_off</th><td[^>]*>8201.5</td><td[^>]*></td>", html)
    assert re.search(r"<th>written_down_at_end_value</th><td[^>]*>1500.25</td><td[^>]*></td>", html)
    account = ("refused_no_cash", "refused_unsettled", "count_changes", "received_fractions")
    account += ("received_rights", "received_schemes", "received_recoveries", "write_downs", "write_downs_ended")
    account += ("write_offs", "written_off", "written_down_at_end", "written_down_at_end_value")
    # and what the summary counts of the holdings no record settled, and of the new shares sold too soon
    assert re.search(r"<th>held_through_unresolved</th><td[^>]*>14</td><td[^>]*></td>", html)
    assert re.search(r"<th>held_through_late</th><td[^>]*>1</td><td[^>]*></td>", html)
    assert re.search(r"<th>held_through_unread</th><td[^>]*>3</td><td[^>]*></td>", html)
    assert re.search(r"<th>sold_before_credit</th><td[^>]*>6</td><td[^>]*></td>", html)
    assert re.search(r"<th>sold_before_credit_value</th><td[^>]*>91250.5</td><td[^>]*></td>", html)
    account += ("held_through_unresolved", "held_through_late", "held_through_unread", "sold_before_credit")
    account += ("sold_before_credit_value", "a_later_field")
    order = [html.index(f"<th>{name}</th>") for name in account]
    assert order == sorted(order) and all(html.count(f"<th>{name}</th>") == 1 for name in account)

    old = client.get("/research").text  # with the two written before ADR-038, which name nothing
    assert f"differ in fill, locked, slippage, measured_from, {differ.removeprefix('differ in ')}" in old
    assert "before ADR-038" in old
    assert re.search(r"<th>source</th><td[^>]*>nse</td>(<td[^>]*>kite</td>){3}", old)
    alone = client.get("/research", params={"select": names["cache"]}).text
    assert "Not made the same way" not in alone and re.search(r"<th>source</th><td[^>]*>kite</td>", alone)
    assert "<th>store</th>" not in alone and "<th>gaps</th>" not in alone  # no summary on the page has them
    assert "<th>stopped_recovery</th>" not in alone and "<th>write_offs</th>" not in alone
    assert "<th>held_through_late</th>" not in alone and "<th>sold_before_credit</th>" not in alone
    page = client.get(f"/research/{names['files']}").text
    assert "Read first:</strong> Rests on assumptions" in page and "<dt>store_to</dt><dd>2026-12-24</dd>" in page


def test_backtest_page_shows_the_weekly_table_the_trades_and_the_params(client):
    url = "/research/2022-07-13_2026-09-09-slope"
    html = client.get(url).text
    assert ">ELECON<" in html and ">new_position<" in html and ">rank_cutoff<" in html
    assert ">153<" in html and "&#34;score&#34;: &#34;slope&#34;" in html
    partial = client.get(url, params={"sort": "cash_delta", "desc": "true"}, headers=ASKED).text
    assert ">1796.40<" in _as_in_the_file(partial).split("<tbody>")[1].split("</tr>")[0]


# ── settings ─────────────────────────────────────────────────────────────────
def test_settings_page_is_redacted_and_marks_what_differs_from_the_defaults(client):
    html = client.get("/settings").text
    assert "test-key" not in html and "test-secret" not in html
    for name in ("RUNS_DIR", "KITE_OPEN_BROWSER"):  # the tmp path, and the fixture turns the browser off
        assert f'<div class="setting changed" data-name="{name}">' in html
    for name in ("TRADING_WEEKDAY", "PORTFOLIO_FILE"):  # untouched, and derived from RUNS_DIR, so at its default
        assert f'<div class="setting" data-name="{name}">' in html
    titles = [title for title, names in EXAMPLE_SECTIONS if any(f'data-name="{n.upper()}"' in html for n in names)]
    order = [html.index(f"<h2>{escape(title)}</h2>") for title in titles]
    assert order == sorted(order) and len(order) > 5  # in the groups of .env.example, and in their order


# ── the command ──────────────────────────────────────────────────────────────
def test_parse_args_defaults_to_the_console_port():
    assert parse_args([]).port == 8766
    assert parse_args(["--port", "9000"]).port == 9000


def test_main_refuses_a_bad_environment_with_the_settings_error(monkeypatch):
    monkeypatch.setenv("KITE_API_KEY", "")
    monkeypatch.setenv("KITE_API_SECRET", "secret")
    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code == 2


# ── stage two: the Today page, the launcher, the streamed log ────────────────
STUB = """
import json, os, pathlib
mode = "plan" if os.environ.get("PLAN_ONLY") == "1" else "paper"
print("Log in to Kite:")
print("  https://kite.zerodha.com/connect/login?api_key=KEY123&v=3")
plan, allow = os.environ.get("PLAN_ONLY"), os.environ.get("ALLOW_KITE_EXECUTION")
print("PLAN_ONLY=%s ALLOW_KITE_EXECUTION=%s" % (plan, allow))
d = pathlib.Path(os.environ["RUNS_DIR"]) / "2026-09-14" / ("120500-" + mode)
d.mkdir(parents=True)
print("2026-09-14 12:05:00 INFO     stocks_on_the_move.artifacts artifacts:163 Run artifacts → %s" % d)
meta = {"started": "2026-09-14T12:05:00+05:30", "finished": "2026-09-14T12:06:00+05:30", "status": "completed",
        "mode": mode, "equity_after": 5.0, "positions_after": {}}
(d / "run.json").write_text(json.dumps(meta))
"""
SLOW = "import time; time.sleep(30)"


def _launcher(command=None) -> Launcher:
    return Launcher(command or [sys.executable, "-c", STUB], now=lambda: NOW)


def _environment(runs_tree: Path, *, allow: bool = False) -> dict[str, str]:
    return {"RUNS_DIR": str(runs_tree), "ALLOW_KITE_EXECUTION": "1" if allow else "0"}


@pytest.fixture
def launched(make_settings, runs_tree):
    """``launched(allow=..., kill=..., command=...)`` -> (client, launcher) over a stub child, killed at teardown."""
    made: list[Launcher] = []

    def make(*, allow: bool = False, kill: bool = False, command=None) -> tuple[TestClient, Launcher]:
        settings = make_settings(state_files=False, runs_dir=runs_tree, allow_kite_execution=allow, kill_switch=kill)
        launcher = _launcher(command)
        made.append(launcher)
        return _console(settings, environment=_environment(runs_tree, allow=allow), launcher=launcher), launcher

    yield make
    for launcher in made:
        child = launcher.current
        if child is not None and child.running:
            child.process.kill()
            child.wait(10)


# ── NSE's files (ADR-060) ────────────────────────────────────────────────────
NSE_FIRST = date(2026, 8, 31)
YESTERDAY = NOW.date() - timedelta(days=1)


def _coverage(path: Path, rows: list[nh.CoverageRow]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    nh.write_coverage(path, rows)


def _traded(day: date) -> nh.CoverageRow:
    return nh.coverage_row(day, "kept", "index")


def _nothing(day: date) -> nh.CoverageRow:
    return nh.coverage_row(day, "absent", "absent")


@pytest.fixture
def nse(tmp_path) -> Path:
    """Fourteen days asked for through yesterday, and a store of the first seven, as ``nse_history`` writes them."""
    files_dir = tmp_path / "nse"
    for day in nh.days_between(NSE_FIRST, YESTERDAY):
        nh.append_log(files_dir / nh.LOG_FILE, nh.Asked(day, "new", "held", NOW.date()))
        nh.append_log(files_dir / nh.LOG_FILE, nh.Asked(day, "bundle", "held", NOW.date()))
    store = files_dir / nh.STORE_DIR
    week = [*nh.days_between(NSE_FIRST, NSE_FIRST + timedelta(days=6))]
    _coverage(store / nh.COVERAGE_FILE, [_traded(day) if day.weekday() < 5 else _nothing(day) for day in week])
    nh.write_manifest(store, nh.MadeFrom())
    return files_dir


@pytest.fixture
def data_page(make_settings, settled, nse):
    """``data_page(update=..., weekday=...)`` -> (client, launcher), with no run going; children killed at teardown."""
    made: list[Launcher] = []

    def make(*, update: str = "print('asked')", weekday: int = 2, command=None) -> tuple[TestClient, Launcher]:
        settings = make_settings(state_files=False, runs_dir=settled, nse_files_dir=str(nse), trading_weekday=weekday)
        launcher = Launcher(
            command or [sys.executable, "-c", "pass"],
            update_command=[sys.executable, "-c", update],
            now=lambda: NOW,
        )
        made.append(launcher)
        environment = {"PATH": os.environ["PATH"], "TRADING_WEEKDAY": "2"}
        return _console(settings, environment=environment, launcher=launcher), launcher

    yield make
    for launcher in made:
        for child in (launcher.current, launcher.update):
            if child is not None and child.running:
                child.process.kill()
                child.wait(10)


def _update(client: TestClient, token: str = "tok"):
    return client.post("/data/update", data={"_token": token}, follow_redirects=False)


def test_the_names_the_console_reads_nse_s_files_by_are_the_module_s_own():
    """The console does not import ``nse_history`` (ADR-039), so what it has written out again is held here."""
    for name in ("LOG_FILE", "STORE_DIR", "COVERAGE_FILE", "MANIFEST_FILE", "REFUSED_FILE", "SETTLE_DAYS"):
        assert getattr(nse_files, name) == getattr(nh, name)
    assert nh.get_args(nh.Kind) == nse_files.KINDS and nh.get_args(nh.Answer) == nse_files.ANSWERS
    assert set(nse_files.SETTLED_STATES) < set(nh.get_args(nh.State))
    assert nh.gaps([_traded(NSE_FIRST), _nothing(NSE_FIRST)]) == []
    assert UPDATE_COMMAND[1:] == ("-m", "stocks_on_the_move.nse_history", "update")


def test_the_data_page_says_what_was_asked_for_and_what_the_store_holds(data_page, nse):
    client, _ = data_page()
    html = client.get("/data").text
    assert f"{NSE_FIRST} to {YESTERDAY}" in html and f"last asked on {NOW.date()}" in html
    assert f"Asked through yesterday</dt><dd>yes <small>yesterday was {YESTERDAY}</small>" in html
    assert f"{NSE_FIRST} to {NSE_FIRST + timedelta(days=6)}" in html and "5 sessions" in html
    assert f'title="{nh.digest_of(nse / "store" / "manifest.json")}"' in html  # what a summary names the store by
    assert "stands only when it is asked for once that day is 7 days old" in html  # the store ends before the files
    assert 'action="/data/update"' in html and "The last build refused" not in html
    assert ">NSE data</a>" in client.get("/").text

    # a line that is still being written is passed over, and so is a row that does not read
    with (nse / nh.LOG_FILE).open("a") as log:
        log.write("gone,new,held,2026-09-14,\n2027-01-01,newer,held,2027-01-02,\n2027-01-01,new,kept,2027-01-02,\n")
        log.write("2027-01-01,new,held,2027-01-0")
    assert f"{NSE_FIRST} to {YESTERDAY}" in client.get("/data").text
    with (nse / nh.LOG_FILE).open("ab") as log:
        log.write(b"2,\xe2\x82")  # and the cut can be inside a character
    assert f"{NSE_FIRST} to {YESTERDAY}" in client.get("/data").text

    lines = (nse / nh.LOG_FILE).read_bytes().splitlines(keepends=True)
    (nse / nh.LOG_FILE).write_bytes(b"".join(lines[:5]))
    assert f"no <small>yesterday was {YESTERDAY}</small>" in client.get("/data").text
    nh.append_log(nse / nh.LOG_FILE, nh.Asked(NOW.date(), "new", "absent", NOW.date()))  # a day past yesterday
    assert f"no <small>yesterday was {YESTERDAY}</small>" in client.get("/data").text


def test_a_calendar_its_manifest_does_not_name_is_read_once_more_and_then_not_shown(data_page, nse, monkeypatch):
    client, _ = data_page()
    real, times = nse_files._coverage_and_manifest, []

    def between_two_builds(store: Path):
        times.append(store)
        return None if len(times) == 1 else real(store)

    monkeypatch.setattr(nse_files, "_coverage_and_manifest", between_two_builds)
    assert "5 sessions" in client.get("/data").text and len(times) == 2
    monkeypatch.undo()

    with (nse / "store" / "coverage.csv").open("a") as coverage:  # the manifest of one build, the calendar of another
        coverage.write("2026-09-07,session,kept,index\n")
    html = client.get("/data").text
    assert "The store is being replaced, or is not whole" in html and "sessions" not in html
    (nse / "store" / "manifest.json").unlink()
    assert "The store is being replaced, or is not whole" in client.get("/data").text


@pytest.mark.parametrize(
    ("path", "body", "said"),
    [
        ("fetch_log.csv", b"\xff\xfe\n", "fetch_log.csv does not read as a table."),
        ("fetch_log.csv", b"when,what\n1,2\n", "fetch_log.csv does not have the columns it is known by."),
        ("fetch_log.csv", None, "Nothing was ever fetched."),
        ("store/coverage.csv", None, "The store is being replaced, or is not whole"),
        ("store/manifest.json", b"[]", "The store is being replaced, or is not whole"),
        ("coverage-refused.csv", b"day\n2026-09-01\n", "coverage-refused.csv does not have the columns"),
    ],
)
def test_a_file_that_is_missing_or_does_not_read_is_said_to_be_so_and_the_rest_is_shown(
    data_page, nse, path, body, said
):
    client, _ = data_page()
    (nse / path).unlink(missing_ok=True)
    if body is not None:
        (nse / path).write_bytes(body)
    page = client.get("/data")
    assert page.status_code == 200 and said in page.text
    assert ("5 sessions" in page.text) is not path.startswith("store/")
    assert (f"last asked on {NOW.date()}" in page.text) is not path.startswith("fetch_log")


def test_the_days_the_last_build_refused_are_named(data_page, nse):
    client, _ = data_page()
    gap = nh.coverage_row(NSE_FIRST + timedelta(days=1), "kept", "absent")
    _coverage(nse / nh.REFUSED_FILE, [_traded(NSE_FIRST), gap])  # one session, and a day with a price file alone
    html = client.get("/data").text
    assert "The last build refused." in html and "1 day of its range is neither a session nor a holiday" in html
    assert "2026-09-01, missing (price file kept, bundle absent)." in html and "2026-08-31, " not in html


def test_an_update_stands_beside_the_day_of_the_run_and_the_tunnel(data_page):
    client, _ = data_page()
    html = client.get("/data").text  # NOW is a Monday
    assert "Turn the tunnel off." in html and "The trading weekday is Wednesday, and today is another day." in html
    on_the_day, _ = data_page(weekday=0)
    assert "Today is Monday, the trading weekday." in on_the_day.get("/data").text


def test_an_update_is_started_with_the_environment_and_nothing_laid_over_it(data_page):
    says = "import os; print('PLAN_ONLY', os.environ.get('PLAN_ONLY'), os.environ['TRADING_WEEKDAY']); "
    client, launcher = data_page(update=says + "raise SystemExit(1)")
    for token in ("", "wrong"):
        assert _update(client, token).status_code == 403
    assert launcher.update is None
    response = _update(client)
    assert response.status_code == 303 and response.headers["location"] == "/data"
    assert launcher.update is not None and launcher.update.wait(20) == 1 and launcher.current is None
    html = client.get("/data").text
    assert "PLAN_ONLY None 2" in html and "exited 1" in html and 'action="/data/update"' in html
    assert client.get("/data/update", headers=ASKED).headers["HX-Redirect"] == "/data"


def test_an_update_waits_for_a_run_and_a_run_waits_for_no_update(data_page, settled):
    client, launcher = data_page(update=SLOW, command=[sys.executable, "-c", SLOW])
    assert _start(client, mode="plan").status_code == 303
    refused = _update(client)  # while the console's own child lives
    assert refused.status_code == 409 and "A run is going" in refused.text and launcher.update is None
    assert launcher.current is not None
    launcher.current.process.kill()
    launcher.current.wait(10)

    started = _meta("plan", "2026-09-14T11:59:00+05:30", "running")
    _write_run(settled / "2026-09-14" / "115900-plan", started, log=["x"], mtime=NOW.timestamp())
    assert "The run 2026-09-14/115900-plan is going" in _update(client).text and launcher.update is None
    silent = (NOW - timedelta(minutes=30)).timestamp()  # an abandoned one does not count
    for path in (settled / "2026-09-14" / "115900-plan").iterdir():
        os.utime(path, (silent, silent))
    assert _update(client).status_code == 303 and launcher.updating
    going = client.get("/data/update", headers=ASKED)
    assert 'hx-trigger="every 2s"' in going.text and "HX-Redirect" not in going.headers
    assert "An update is already going" in going.text and 'action="/data/update"' not in going.text
    assert _update(client).status_code == 409

    assert _start(client, mode="plan").status_code == 303 and launcher.busy and launcher.updating


@pytest.mark.parametrize("row", [None, "2026-09-13,bad,held,2026-09-14,", "2026-09-13,new,bad,2026-09-14,"])
def test_no_update_is_offered_before_the_first_fetch(data_page, nse, row):
    """Nor over a log in which the command reads no row: it would end at once, and say that nothing was fetched."""
    client, launcher = data_page()
    (nse / nh.LOG_FILE).unlink()
    if row is not None:
        (nse / nh.LOG_FILE).write_text(",".join(nh.LOG_COLUMNS) + f"\n{row}\n")
    assert nh.fetched_range(nse) is None
    html = client.get("/data").text
    assert 'action="/data/update"' not in html and "nse_history fetch --from 2010-01-01" in html
    assert 'action="/data/update"' not in client.get("/data/update").text  # the part that is asked for alone
    refused = _update(client)
    assert refused.status_code == 409 and "Nothing was ever fetched." in refused.text and launcher.update is None


def test_two_presses_are_taken_one_after_the_other(data_page, settled, monkeypatch):
    """ADR-060: one lock, from before the first check until the act is made. Here a promotion is held at its check."""
    client, launcher = data_page(update=SLOW)
    at_the_check, go_on = threading.Event(), threading.Event()
    real = writes.promotion_check

    def slowly(*args):
        at_the_check.set()
        assert go_on.wait(10)
        return real(*args)

    monkeypatch.setattr(writes, "promotion_check", slowly)
    answers: dict[str, int] = {}

    def press(name: str, url: str) -> None:
        response = TestClient(client.app).post(url, data={"_token": "tok", "mode": "plan"}, follow_redirects=False)
        answers[name] = response.status_code

    first = threading.Thread(target=press, args=("promote", "/promote"))
    first.start()
    assert at_the_check.wait(10)
    others = [threading.Thread(target=press, args=(url, url)) for url in ("/runs/start", "/data/update")]
    for other in others:
        other.start()
    time.sleep(0.3)
    assert answers == {} and launcher.current is None and launcher.update is None  # both wait at the lock
    go_on.set()
    for thread in (first, *others):
        thread.join(10)
    assert answers["promote"] == 303 and answers["/runs/start"] == 303 and answers["/data/update"] in (303, 409)


def test_nothing_is_promoted_while_the_console_s_own_booking_run_has_yet_to_make_its_directory(data_page, settled):
    client, launcher = data_page(command=[sys.executable, "-c", SLOW])
    before = (settled / "current_portfolio.csv").read_bytes()
    assert _start(client, mode="book").status_code == 303 and launcher.busy
    assert client.post("/promote", data={"_token": "tok"}).status_code == 409
    assert _steps(client.get("/").text)[2] == "open" and (settled / "current_portfolio.csv").read_bytes() == before


def _start(client: TestClient, **fields):
    return client.post("/runs/start", data={"_token": "tok", **fields}, follow_redirects=False)


def test_launcher_overlays_only_the_mode_and_captures_the_output(runs_tree):
    launcher = _launcher()
    given: dict[str, Any] = {"label": "Plan", "runs_dir": runs_tree}
    child = launcher.start("plan", _environment(runs_tree), **given)
    assert child.wait(20) == 0
    assert "PLAN_ONLY=1 ALLOW_KITE_EXECUTION=0" in child.lines
    assert (runs_tree / "2026-09-14" / "120500-plan" / "run.json").exists()
    assert not launcher.busy
    with pytest.raises(ValueError):
        launcher.start("live", _environment(runs_tree), **given)


def test_launcher_runs_one_child_at_a_time(runs_tree):
    launcher = _launcher([sys.executable, "-c", SLOW])
    given: dict[str, Any] = {"label": "Paper run", "runs_dir": runs_tree}
    child = launcher.start("book", {}, **given)
    try:
        assert launcher.busy
        with pytest.raises(LauncherBusy):
            launcher.start("plan", {}, **given)
    finally:
        child.process.kill()
        child.wait(10)
    assert not launcher.busy and child.returncode != 0


def test_today_page_shows_the_weekday_guard_the_session_and_the_newest_run(launched, tmp_path):
    client, _ = launched()
    record = SessionRecord(
        api_key="test-key", access_token="SECRET-TOKEN", user_id="KW1234", issued_at=NOW - timedelta(hours=1)
    )
    (tmp_path / "kite_session.json").write_text(record.to_json())
    html = client.get("/").text
    assert "is Wednesday, and today is Monday." in html and "TRADING_WEEKDAY=2" in html
    assert "good until 06:00 IST" in html and "KW1234" in html and "SECRET-TOKEN" not in html
    assert "2026-09-14/113000-paper" in html
    assert 'value="plan"' in html and "Start the paper run" in html and "Start the live run" not in html
    assert 'name="_token" value="tok"' in html


def _steps(html: str) -> list[str]:
    """Where each of the week's three steps stands: the class of its item."""
    return re.findall(r'<li class="(done|open|due|look)">\s*<h2><span class="n">', html)


def test_today_says_where_the_weeks_three_steps_stand(client, runs_tree, settled):
    html = client.get("/").text
    # the newest booking run is the aborted one; what waits to be promoted is the completed one's
    assert _steps(html) == ["done", "look", "due"]
    book = html.split("</span> Latest booking run</h2>")[1].split("</li>")[0]
    assert "/runs/2026-09-14/113000-paper" in book and "status-aborted" in book
    assert "Compare and promote" in html
    account = html.split('<h2 class="over">Account')[1]  # as the newest *completed* one left it, and it is named
    assert f"/runs/{NEWEST}" in account and "1,250,000.00" in account

    done = _meta("paper", "2026-09-14T11:45:00+05:30", "completed", equity_after=1_300_000.0, cash_after=5.0)
    _write_run(runs_tree / "2026-09-14" / "114500-paper", done)
    html = client.get("/").text
    assert _steps(html)[1] == "done" and "1,300,000.00" in html.split('<h2 class="over">Account')[1]


def test_today_before_anything_has_run(make_settings, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    client = _console(make_settings(state_files=False, runs_dir=empty))
    html = client.get("/").text
    assert _steps(html) == ["open", "open", "open"]
    assert "No plan yet" in html and "No booking run yet" in html and "No completed booking run" in html


def _backtest(runs_tree: Path, name: str, label: str, stamp: int, **more) -> None:
    directory = runs_tree / "backtests" / name
    directory.mkdir()
    said = {"label": label, "from": name[:10], "to": "2026-09-09", "note": "Relative comparison only.", **more}
    (directory / "summary.json").write_text(json.dumps(said))
    (directory / "equity.csv").write_text(f"date,equity\n{name[:10]},100000.0\n")
    os.utime(directory / "summary.json", (3_000_000_000 + stamp, 3_000_000_000 + stamp))


def test_research_opens_with_the_newest_four_and_draws_every_one_that_is_chosen(client, runs_tree):
    for n in range(8):
        _backtest(runs_tree, f"2022-07-13_2026-09-09-more{n}", f"more{n}", n)
    html = client.get("/research").text
    assert _chart_data(html)["labels"] == ["more7", "more6", "more5", "more4"]
    assert "4 of 10, the newest" in html and html.count(" checked>") == 4
    every = [b.name for b in (runs_tree / "backtests").iterdir() if b.is_dir()]
    html = client.get("/research", params={"select": every}).text
    assert len(_chart_data(html)["labels"]) == len(_chart_data(html)["series"]) == 10


def test_two_backtests_of_one_label_are_told_apart(client, runs_tree):
    names = ["2022-07-13_2026-09-09-base", "2016-07-13_2026-09-09-base"]
    for n, name in enumerate(names):
        _backtest(runs_tree, name, "base", n, note=f"Note {n}.")
    html = client.get("/research", params={"select": names}).text
    assert _chart_data(html)["labels"] == names[::-1] and len(_chart_data(html)["series"]) == 2
    _backtest(runs_tree, "2012-07-13_2026-09-09-odd", names[0], 2)  # and a third, called what the first's directory is
    three = [*names, "2012-07-13_2026-09-09-odd"]
    assert set(_chart_data(client.get("/research", params={"select": three}).text)["labels"]) == set(three)
    assert f"Read first ({names[0]}):" in html and f">{names[1]}</a></th>" in html


NOT_PORTFOLIOS = [b"AAA\n", b"AAA,10\nBBB\n", b"\xff\xfe\x00", b"AAA,3,garbage\n", b"AAA,3\n\n", b"AAA,3\naaa ,4\n"]
NOT_PORTFOLIOS += [b"AAA,some\n", b"AAA,-3\n", b",3\n"]


@pytest.mark.parametrize("body", NOT_PORTFOLIOS)
def test_a_portfolio_that_does_not_read_is_named_and_stops_nothing_but_the_promotion(client, settled, body):
    following = settled / "next_portfolio.csv"
    following.write_bytes(body)
    os.utime(following, (NOW.timestamp(), NOW.timestamp()))
    current = (settled / "current_portfolio.csv").read_bytes()
    said = "next_portfolio.csv does not read as a portfolio"
    today = client.get("/")
    assert today.status_code == 200 and _steps(today.text)[2] == "look" and said in today.text
    assert 'value="plan"' in today.text and "Booking day" in today.text  # the rest of the page is there
    assert client.get("/account").status_code == 200 and said in client.get("/account").text
    page = client.get("/promote")
    assert page.status_code == 200 and said in page.text and 'action="/promote"' not in page.text
    assert client.post("/promote", data={"_token": "tok"}).status_code == 409
    assert (settled / "current_portfolio.csv").read_bytes() == current


@pytest.mark.parametrize("extra", [b",garbage", b"\r\n"])
def test_a_line_the_next_run_would_stop_at_is_never_promoted(client, settled, extra):
    """The weekly run unpacks each line into two: ``AAA,3,garbage`` and a blank line both end it."""
    following, current = settled / "next_portfolio.csv", settled / "current_portfolio.csv"
    before = current.read_bytes()
    following.write_bytes(following.read_bytes().rstrip(b"\r\n") + extra + b"\r\n")
    os.utime(following, (NOW.timestamp(), NOW.timestamp()))
    assert client.post("/promote", data={"_token": "tok"}).status_code == 409 and current.read_bytes() == before


def test_a_current_portfolio_that_does_not_read_or_a_run_that_left_none_is_not_promoted_over(client, settled):
    current, old = settled / "current_portfolio.csv", (NOW - timedelta(days=7)).timestamp()
    before = current.read_bytes()
    current.write_bytes(b"AAA,3,garbage\n")
    os.utime(current, (old, old))
    refused = client.post("/promote", data={"_token": "tok"})
    assert refused.status_code == 409 and "current_portfolio.csv does not read as a portfolio" in refused.text
    current.write_bytes(before)
    os.utime(current, (old, old))
    (settled / NEWEST / "portfolio_after.csv").unlink()  # nothing to hold the next portfolio to
    refused = client.post("/promote", data={"_token": "tok"})
    assert refused.status_code == 409 and "left no portfolio_after.csv" in refused.text
    assert current.read_bytes() == before and _steps(client.get("/").text)[2] == "look"


def test_an_empty_portfolio_is_one(client, settled):
    """A run that sold everything leaves no line, and that is promoted as any other."""
    for path in (settled / "next_portfolio.csv", settled / NEWEST / "portfolio_after.csv"):
        path.write_bytes(b"")
        os.utime(path, (NOW.timestamp(), NOW.timestamp()))
    assert client.post("/promote", data={"_token": "tok"}, follow_redirects=False).status_code == 303
    assert (settled / "current_portfolio.csv").read_bytes() == b""


def test_today_tells_a_promotion_that_is_done_from_one_that_cannot_be_made(client, settled):
    assert _steps(client.get("/").text)[2] == "due"
    assert client.post("/promote", data={"_token": "tok"}, follow_redirects=False).status_code == 303
    page = client.get("/").text
    assert _steps(page)[2] == "done" and "Done: the current portfolio is what" in page
    (settled / "next_portfolio.csv").unlink()
    page = client.get("/").text
    assert _steps(page)[2] == "look" and "does not exist" in page and "Done: the current" not in page


def test_the_last_resize_beside_a_run_s_figures_is_that_run_s(client, runs_tree):
    """A later booking run can record a rebalance and then fail: the tiles are of the completed one all the same."""
    (runs_tree / "strategy_state.json").write_text(json.dumps({"last_resize_date": "2026-09-14"}))
    for page in ("/", "/account"):
        tiles = client.get(page).text.split('<dl class="tiles">')[1].split("</dl>")[0]
        assert "<dt>Last resize</dt><dd>2026-09-14" not in tiles and "2026-0" in tiles.split("Last resize")[1]


def test_an_amount_keeps_the_file_s_text_wherever_it_is_shown(client):
    assert '<td class="num" title="1250000.0">1,250,000.00</td>' in client.get("/runs").text
    for page in ("/", "/account", f"/runs/{NEWEST}"):
        assert '<span title="1250000.0">1,250,000.00</span>' in client.get(page).text


def test_the_page_is_opened_anew_once_what_it_polls_for_has_ended(launched):
    """Else the week's steps, the promotion and the account would stay as they were when the run began.

    It is opened by its address. A reload would send the refused POST of the page on the screen again, with its
    token and its ``LIVE``, and this time nothing would be going.
    """
    client, launcher = launched(command=[sys.executable, "-c", SLOW])
    assert _start(client, mode="book").status_code == 303
    asked = ASKED
    going = client.get("/launch", headers=asked)
    assert "HX-Redirect" not in going.headers and 'hx-trigger="every 2s"' in going.text
    assert launcher.current is not None
    launcher.current.process.kill()
    launcher.current.wait(10)
    ended = client.get("/launch", headers=asked)
    assert ended.headers["HX-Redirect"] == "/" and "HX-Refresh" not in ended.headers
    assert "HX-Redirect" not in client.get("/").headers and "HX-Redirect" not in client.get("/launch").headers
    assert "HX-Redirect" not in client.get("/runs/2026-09-14/113000-paper/rail", headers=asked).headers  # still going
    for tab, page in (("summary", f"/runs/{NEWEST}"), ("orders", f"/runs/{NEWEST}/orders")):
        rail = client.get(f"/runs/{NEWEST}/rail", params={"tab": tab}, headers=asked)
        assert rail.headers["HX-Redirect"] == page


def test_a_page_looks_at_a_child_once(launched, monkeypatch):
    """A child that ends while the page is made is either going in all of it or ended in all of it."""
    client, launcher = launched()
    assert _start(client, mode="plan").status_code == 303
    assert launcher.current is not None and launcher.current.wait(20) == 0
    for path in ("/", "/launch"):
        looks = iter([None, 1, 0, 0])
        monkeypatch.setattr(launcher.current.process, "poll", lambda looks=looks: next(looks))
        panel = client.get(path, headers=ASKED)
        assert 'hx-trigger="every 2s"' in panel.text and "exited" not in panel.text
        assert next(looks) == 1 and "HX-Redirect" not in panel.headers  # it looked no second time


def test_an_ended_child_is_shown_with_what_it_said_last_and_waited_for_once(launched, monkeypatch):
    """Its end is known before its last lines are copied, and nothing asks for them after the page that says so."""
    client, launcher = launched()
    assert _start(client, mode="plan").status_code == 303
    child = launcher.current
    assert child is not None and child.wait(20) == 0

    def copies_late():
        time.sleep(0.3)
        child.lines.append("the last line")

    child.pump = threading.Thread(target=copies_late, daemon=True)
    child.pump.start()
    assert "the last line" in client.get("/launch").text

    held_open = threading.Event()  # by a browser that the child opened, say
    child.pump = threading.Thread(target=held_open.wait, daemon=True)
    child.pump.start()
    monkeypatch.setattr(launcher_mod, "LAST_WORDS", 0.1)
    assert child.seen().returncode == 0 and child.pump is None
    held_open.set()


def test_today_page_without_a_session(launched):
    client, _ = launched()
    assert "needed: the next run asks for it." in client.get("/").text


def test_a_plan_is_started_from_the_page_and_the_run_it_made_appears(launched):
    client, launcher = launched()
    response = _start(client, mode="plan")
    assert response.status_code == 303 and response.headers["location"] == "/"
    assert launcher.current is not None and launcher.current.wait(20) == 0
    html = client.get("/").text
    assert "PLAN_ONLY=1 ALLOW_KITE_EXECUTION=0" in html and "exited 0" in html
    assert "2026-09-14/120500-plan" in html
    # the login URL is a link, never text
    assert 'href="https://kite.zerodha.com/connect/login?api_key=KEY123&amp;v=3"' in html
    assert html.count("api_key=KEY123") == 1
    assert "open the Kite login" in html
    assert 'hx-trigger="every 2s"' not in html  # nothing left to poll


def test_a_post_without_the_token_or_from_another_host_starts_nothing(launched):
    client, launcher = launched()
    assert client.post("/runs/start", data={"mode": "plan"}).status_code == 403
    assert client.post("/runs/start", data={"mode": "plan", "_token": "wrong"}).status_code == 403
    assert (
        client.post("/runs/start", data={"mode": "plan", "_token": "tok"}, headers={"host": "evil.example"}).status_code
        == 400
    )
    assert _start(client, mode="kill").status_code == 400
    assert launcher.current is None
    # the header is the other way to present it
    ok = client.post("/runs/start", data={"mode": "plan"}, headers={"X-Console-Token": "tok"}, follow_redirects=False)
    assert ok.status_code == 303 and launcher.current is not None


def test_a_live_booking_run_needs_the_word_typed(launched):
    client, launcher = launched(allow=True)
    page = client.get("/").text
    assert "Start the live run" in page and "sends orders to Kite" in page
    assert _start(client, mode="book").status_code == 403 and launcher.current is None
    assert _start(client, mode="book", confirm="live").status_code == 403 and launcher.current is None
    assert _start(client, mode="book", confirm="LIVE").status_code == 303
    assert launcher.current is not None and launcher.current.wait(20) == 0
    assert "PLAN_ONLY=0 ALLOW_KITE_EXECUTION=1" in launcher.current.lines


def test_a_paper_booking_run_needs_no_word_and_a_kill_switch_gets_no_button(launched):
    client, launcher = launched()
    assert _start(client, mode="book").status_code == 303
    assert launcher.current is not None and launcher.current.wait(20) == 0
    assert "PLAN_ONLY=0 ALLOW_KITE_EXECUTION=0" in launcher.current.lines
    killer, kill_launcher = launched(kill=True)
    page = killer.get("/").text
    assert "does not start one" in page and 'value="book"' not in page and 'value="plan"' in page
    assert _start(killer, mode="book").status_code == 409 and kill_launcher.current is None


def test_a_second_start_while_a_child_runs_is_refused_and_the_panel_polls(launched):
    client, launcher = launched(command=[sys.executable, "-c", SLOW])
    assert _start(client, mode="plan").status_code == 303
    assert launcher.current is not None
    try:
        refused = _start(client, mode="plan")
        assert refused.status_code == 409 and "already going" in refused.text
        html = client.get("/").text
        assert 'hx-trigger="every 2s"' in html and "status-running" in html
        assert "/runs/start" not in html and "One at a time" in html
        partial = client.get("/launch").text
        assert "<html" not in partial and 'id="launch"' in partial
    finally:
        launcher.current.process.kill()
        launcher.current.wait(10)


def test_the_log_stream_sends_the_lines_then_done(client):
    with client.stream("GET", f"/runs/{NEWEST}/log/stream", params={"under": "drawn"}) as response:
        body = "".join(response.iter_text())
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "data: 2026-09-09 10:00:00 INFO pipeline:448 Portfolio value at start: 1175000.00\n\n" in body
    assert body.rstrip().endswith("event: done\ndata: end")
    with client.stream("GET", f"/runs/{NEWEST}/log/stream", params={"skip": 1, "under": "drawn"}) as response:
        body = "".join(response.iter_text())
    assert "Portfolio value" not in body and "data: ... done" in body


def test_the_rail_polls_while_a_run_is_running_and_rests_after(client):
    partial = client.get("/runs/2026-09-14/113000-paper/rail", params={"tab": "log"}).text
    assert (
        "<html" not in partial
        and 'hx-trigger="every 3s"' in partial
        and 'class="active" aria-current="page"' in partial
    )
    page = client.get("/runs/2026-09-14/113000-paper/log").text
    assert 'hx-get="/runs/2026-09-14/113000-paper/rail?tab=log"' in page
    assert 'data-stream="/runs/2026-09-14/113000-paper/log/stream?skip=1&amp;under=drawn"' in page
    done = client.get(f"/runs/{NEWEST}/log").text
    assert "hx-trigger" not in done and "data-stream" not in done


# ── stage three: promote and the cashflow row, the account's two file writes ─
WRITE_CALLS = {
    "open",
    "write_text",
    "write_bytes",
    "copy",
    "copyfile",
    "copy2",
    "move",
    "rename",
    "unlink",
    "rmtree",
    "mkdir",
    "utime",
    "append_cashflow",
    "_append_row",
    "save_state",
    "write_portfolio",
    "write_atomically",
    "chmod",
}


def _callee(node: ast.Call) -> str:
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    if isinstance(node.func, ast.Name):
        return node.func.id
    return ""


def _open_mode(node: ast.Call) -> str:
    if len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
        return str(node.args[1].value)
    for kw in node.keywords:
        if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
            return str(kw.value.value)
    return "r"


def test_every_file_write_under_ui_lives_in_the_writes_module():
    """Promote, the cashflow row and ``.env`` are all (ADR-031, ADR-061), and the trades ledger is never named there."""
    for py in sorted(UI_DIR.rglob("*.py")):
        if py.name == "writes.py":
            continue
        for node in ast.walk(ast.parse(py.read_text())):
            if not isinstance(node, ast.Call):
                continue
            name = _callee(node)
            if name == "open":
                assert not set(_open_mode(node)) & set("wax+"), f"{py.name} opens a file for writing"
            else:
                assert name not in WRITE_CALLS, f"{py.name} calls {name}()"
    writes_source = (UI_DIR / "writes.py").read_text()
    assert "trades" not in writes_source.lower()


def _ledger_bytes(runs_tree: Path) -> tuple[bytes, bytes]:
    return (runs_tree / "trades_ledger.csv").read_bytes(), (runs_tree / "cash_ledger.csv").read_bytes()


@pytest.fixture
def settled(runs_tree) -> Path:
    """The fixture tree with the running booking run finished, and current older than next, so a promote is due."""
    running = runs_tree / "2026-09-14" / "113000-paper" / "run.json"
    meta = json.loads(running.read_text())
    meta.update(status="aborted:empty_universe", finished="2026-09-14T11:31:00+05:30")
    running.write_text(json.dumps(meta))
    old = (NOW - timedelta(days=7)).timestamp()
    os.utime(runs_tree / "current_portfolio.csv", (old, old))
    return runs_tree


def test_promote_page_shows_the_diff_and_the_orders_of_the_newest_booking_run(client, settled):
    html = client.get("/promote").text
    current = _positions(GOLDEN / "portfolio_before.csv")
    following = _positions(EXPECTED / "portfolio_after.csv")
    for sym in set(current) | set(following):
        assert f'<td class="key">{sym}</td>' in html
    closed = [s for s in current if s not in following]
    new = [s for s in following if s not in current]
    assert closed and new
    assert html.count('class="change-closed"') == len(closed)
    assert html.count('class="change-new"') == len(new)
    assert html.count('class="change-same"') == len([s for s in current if following.get(s) == current[s]])
    assert "FAKE-0001" in html and ">COMPLETE<" in html  # the run's orders beside the diff
    assert 'action="/promote"' in html and "Promote: copy next over current" in html
    assert f"/runs/{NEWEST}" in html


def test_promote_copies_the_bytes_once_and_then_has_nothing_to_offer(client, settled):
    before = _ledger_bytes(settled)
    response = client.post("/promote", data={"_token": "tok"}, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/promote?done=true"
    assert (settled / "current_portfolio.csv").read_bytes() == (settled / "next_portfolio.csv").read_bytes()
    assert _ledger_bytes(settled) == before
    html = client.get("/promote", params={"done": "true"}).text
    assert "Portfolio promoted." in html
    assert "Nothing to do: the current portfolio is what this run left." in html and 'action="/promote"' not in html
    assert client.post("/promote", data={"_token": "tok"}).status_code == 409


def test_promote_is_refused_without_the_token_or_while_a_booking_run_is_going(client, runs_tree):
    original = (runs_tree / "current_portfolio.csv").read_bytes()
    assert client.post("/promote", data={}).status_code == 403
    # the fixture tree has a paper run still running: not offered, and the POST is refused
    page = client.get("/promote").text
    assert "a booking run is going" in page and 'action="/promote"' not in page
    assert client.post("/promote", data={"_token": "tok"}).status_code == 409
    assert (runs_tree / "current_portfolio.csv").read_bytes() == original


def test_promote_is_refused_when_next_is_not_what_the_newest_run_wrote(client, settled):
    (settled / "next_portfolio.csv").write_text("ANCHOR,1\n")
    page = client.get("/promote").text
    assert "is not what the newest completed booking run" in page
    assert client.post("/promote", data={"_token": "tok"}).status_code == 409
    assert (settled / "current_portfolio.csv").read_bytes() == (GOLDEN / "portfolio_before.csv").read_bytes()


def _cashflow(client: TestClient, **fields: str):
    """The form as the page has it now, with what is typed in it."""
    over = re.search(r'name="over" value="(\d+)"', client.get("/account").text)
    assert over is not None
    data = {"_token": "tok", "over": over[1], **fields}
    return client.post("/account/cashflow", data=data, follow_redirects=False)


def test_a_cashflow_row_is_appended_through_the_ledger_module(client, runs_tree):
    trades_before, cash_before = _ledger_bytes(runs_tree)
    rows = len(_rows(runs_tree / "cash_ledger.csv"))
    response = _cashflow(client, amount="25,000", note="  September deposit ", day="")
    assert response.status_code == 303 and response.headers["location"] == f"/account?recorded={rows + 1}#cash"
    trades_after, cash_after = _ledger_bytes(runs_tree)
    assert trades_after == trades_before
    assert cash_after == cash_before + b"2026-09-14,25000.00,September deposit\r\n"
    dated = _cashflow(client, amount="-1500.5", note="withdrawal", day="2026-09-12")
    assert dated.status_code == 303
    assert (runs_tree / "cash_ledger.csv").read_bytes().endswith(b"2026-09-12,-1500.50,withdrawal\r\n")
    html = _as_in_the_file(client.get("/account").text)
    assert ">September deposit<" in html and ">-1500.50<" in html and 'value="2026-09-14"' in html


@pytest.mark.parametrize("note", ["0007.3000", "1234567890123456789012345.50"])
def test_a_note_that_looks_like_a_number_is_kept_as_it_was_typed_and_the_page_opens(client, note):
    assert _cashflow(client, amount="100", note=note).status_code == 303
    assert f"<td>{note}</td>" in client.get("/account").text


def test_a_bad_cashflow_is_refused_and_writes_nothing(client, runs_tree):
    before = _ledger_bytes(runs_tree)
    for fields in (
        {"amount": "abc", "note": "x"},
        {"amount": "0", "note": "x"},
        {"amount": "100", "note": "   "},
        {"amount": "100", "note": "x", "day": "yesterday"},
        {"amount": "inf", "note": "x"},
    ):
        response = _cashflow(client, **fields)
        assert response.status_code == 400, fields
        assert "Not recorded" in response.text
    assert client.post("/account/cashflow", data={"amount": "100", "note": "x"}).status_code == 403
    assert _ledger_bytes(runs_tree) == before


def test_append_cashflow_creates_the_ledger_with_its_header(tmp_path):
    path = tmp_path / "cash_ledger.csv"
    append_cashflow(str(path), date(2026, 9, 14), 250000, "seed")
    assert path.read_bytes() == b"date,amount,note\r\n2026-09-14,250000.00,seed\r\n"


# ── the --open flag (ADR-032) ────────────────────────────────────────────────
def test_parse_args_open_is_off_by_default():
    assert parse_args([]).open is False
    assert parse_args(["--open", "--port", "9000"]).open is True


def test_open_when_up_waits_for_the_server_then_opens_once():
    answers = iter([False, False, True])
    opened: list[str] = []
    slept: list[float] = []
    assert open_when_up(
        "http://x/", probe=lambda url: next(answers), opener=opened.append, attempts=10, pause=0.1, sleep=slept.append
    )
    assert opened == ["http://x/"] and slept == [0.1, 0.1]


def test_open_when_up_gives_up_quietly():
    opened: list[str] = []
    assert not open_when_up(
        "http://x/", probe=lambda url: False, opener=opened.append, attempts=3, pause=0.0, sleep=lambda s: None
    )
    assert opened == []
