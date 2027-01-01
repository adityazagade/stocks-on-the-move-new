"""The console and the one ``.env`` it reads (ADR-061): where its environment comes from, and how it is replaced."""

from __future__ import annotations

import copy
import itertools
import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from html import unescape
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from stocks_on_the_move import files, momentum
from stocks_on_the_move.context import IST
from stocks_on_the_move.settings import Settings, SettingsError
from stocks_on_the_move.ui import app as app_mod
from stocks_on_the_move.ui import configuration as conf
from stocks_on_the_move.ui import env_edit, writes
from stocks_on_the_move.ui.app import DRAWN_UNDER, create_app
from stocks_on_the_move.ui.envfile import EnvFileError
from stocks_on_the_move.ui.launcher import OVERLAY, Launcher

NOW = datetime(2026, 9, 14, 12, 0, tzinfo=IST)  # a Monday
KEY, SECRET = "the-api-key", "the-api-secret"
# A child that says what its own Settings make of the environment it was given.
TELLS = """
import json, os
from stocks_on_the_move.settings import Settings
s = Settings.from_env()
print("TOLD " + json.dumps({"plan": s.plan_only, "live": s.allow_kite_execution, "runs": str(s.runs_dir),
                            "risk": s.risk_factor, "state": s.state_file, "mine": os.environ.get("MINE")}))
"""
SLOW = "import time; time.sleep(30)"


class Console:
    """The console over a file of its own, as ``main`` makes it, and the browser at it."""

    def __init__(self, root: Path, env: str, outside: Mapping[str, str], command: str) -> None:
        self.root = root
        self.path = root / ".env"
        self.path.write_text(f"KITE_API_KEY={KEY}\nKITE_API_SECRET={SECRET}\nRUNS_DIR={root / 'runs'}\n{env}")
        self.path.chmod(0o600)
        (root / "runs").mkdir(exist_ok=True)
        self.outside = {"PATH": os.environ["PATH"], "HOME": str(root), **outside}
        self.launcher = Launcher(
            [sys.executable, "-c", command], update_command=[sys.executable, "-c", command], now=lambda: NOW
        )
        first = conf.load(self.outside, self.path)
        app = create_app(first, now=lambda: NOW, allowed_hosts=["testserver"], launcher=self.launcher)
        self.browser = TestClient(app, follow_redirects=False)
        self.review = ""  # where the last one that was made is shown

    def page(self, path: str = "/") -> str:
        return self.browser.get(path, follow_redirects=True).text

    def token(self, page: str | None = None) -> str:
        found = re.search(r'name="_token" value="([^"]+)"', page or self.page("/account"))  # it has a form at all times
        assert found is not None
        return found[1]

    def post(self, path: str, token: str | None = None, **fields):
        return self.browser.post(path, data={"_token": token or self.token(), **fields})

    def told(self, mode: str) -> dict:
        """What the child's own settings are, started in ``mode`` from the Today page."""
        confirm = app_mod.LIVE_WORD if mode == "book" else ""
        assert self.post("/runs/start", mode=mode, confirm=confirm).status_code == 303
        child = self.launcher.current
        assert child is not None and child.wait(20) == 0, list(child.lines) if child else ""
        (line,) = [line for line in child.lines if line.startswith("TOLD ")]
        return json.loads(line.removeprefix("TOLD "))


@pytest.fixture
def console(tmp_path):
    made: list[Console] = []

    def make(env: str = "ALLOW_KITE_EXECUTION=0\n", *, command: str = TELLS, **outside: str) -> Console:
        made.append(Console(tmp_path, env, outside, command))
        return made[-1]

    yield make
    for one in made:
        for child in (one.launcher.current, one.launcher.update):
            if child is not None and child.running:
                child.process.kill()
                child.wait(10)


Make = Callable[..., Console]


# ── where the environment comes from ─────────────────────────────────────────


def test_the_environment_is_what_was_set_outside_and_every_name_of_the_file_that_was_not(console: Make):
    one = console("ALLOW_KITE_EXECUTION=0\nRISK_FACTOR=0.002\nMINE=from-file\n", RISK_FACTOR="0.003")
    told = one.told("plan")
    assert told["risk"] == 0.003 and told["mine"] == "from-file" and told["plan"] is True
    assert told["runs"] == str(one.root / "runs") and told["state"] == str(one.root / "runs" / "strategy_state.json")
    assert ">paper<" in one.page()


def test_the_console_s_settings_are_those_its_child_reads(tmp_path):
    """``settings_from`` is not ``Settings.from_env``, so the two are held together over values of every kind."""
    environment = {
        "KITE_API_KEY": KEY,
        "KITE_API_SECRET": SECRET,
        "RUNS_DIR": "~/runs",
        "ALLOW_KITE_EXECUTION": "off",
        "RISK_FACTOR": " 0.002 ",
        "TRADING_WEEKDAY": "4",
        "LOG_LEVEL": "debug",
        "KITE_REGISTERED_IPS": "",
        "ACCOUNT_VALUE": "250000",
        "UNREAD": "x",
    }
    with pytest.MonkeyPatch.context() as patch:
        for name in Settings.model_fields:
            patch.delenv(name.upper(), raising=False)
        for name, value in environment.items():
            patch.setenv(name, value)
        from_env = Settings.from_env()
    assert conf.settings_from(environment).model_dump() == from_env.model_dump()


READS_MANY = """
import json, os, sys
from stocks_on_the_move.settings import Settings
for environment in json.load(sys.stdin):
    os.environ.clear()
    os.environ.update(environment)
    try:
        print(Settings.from_env().model_dump_json())
    except Exception:
        print("null")
"""


def test_a_path_and_a_home_that_the_file_gives_are_to_the_console_what_they_are_to_its_child(tmp_path):
    """Else the console would show, and promote, another account than the one its runs write."""
    whose = {"KITE_API_KEY": KEY, "KITE_API_SECRET": SECRET}
    homes = [f"{tmp_path}/mine", f"{tmp_path}/mine/", f"{tmp_path}/my  own ", "/", "", "relative", "~", "~/x"]
    runs = ["~", "~/", " ~/runs ", "./~/runs", "./ live", "dir /", "dir /x", "~/ a", "a/~", "a//b/./c/../d", ".", "/~"]
    runs += ["~root/x", "~nobody-of-that-name/x", "./~nobody-of-that-name", "\u00a0~/x", "~\u00a0/x", ""]
    asked = [{**whose, "HOME": home, "RUNS_DIR": path} for home in homes for path in runs]
    asked += [{**whose, "HOME": home, "CACHE_DIR": path} for home in homes[:2] for path in runs]
    asked += [{**whose, "HOME": homes[0]}]  # the defaults alone: one of them has a ~
    child = subprocess.run(
        [sys.executable, "-c", READS_MANY], input=json.dumps(asked), capture_output=True, text=True, cwd=tmp_path
    )
    answers = [json.loads(line) for line in child.stdout.splitlines()]
    assert len(answers) == len(asked) and sum(answer is not None for answer in answers) > 100, child.stderr
    for environment, answer in zip(asked, answers, strict=True):
        try:
            settings = json.loads(conf.settings_from(environment).model_dump_json())
        except SettingsError:
            settings = None
        assert settings == answer, environment
    for home in ("./~", "~", "~/x", "~root"):  # a home that is a ~ itself is refused, also where no path needs one
        with pytest.raises(SettingsError, match="HOME: a home directory does not begin with ~"):
            conf.settings_from({**whose, "HOME": home, "KITE_SESSION_FILE": "/x/session.json"})
    assert conf.PATH_SETTINGS == ("kite_session_file", "runs_dir", "cache_dir", "nse_files_dir")


def test_a_home_that_nobody_has_is_a_setting_refused(console: Make):
    one = console()
    with pytest.raises(SettingsError, match="CACHE_DIR: the home directory that ~ stands for is not known"):
        conf.load({**one.outside, "CACHE_DIR": "~nobody-of-that-name/cache"}, one.path)
    one.path.write_text(one.path.read_text() + "CACHE_DIR=~nobody-of-that-name/cache\n")
    refused = one.post("/settings/reload")
    assert refused.status_code == 409 and "CACHE_DIR: " in refused.text


@pytest.mark.parametrize("name", ["plan_only", "Plan_Only", "allow_kite_execution"])
def test_a_setting_s_name_in_small_letters_ends_the_start(tmp_path, name):
    """In a child it would be read beside the one the console writes, and the later of the two wins (ADR-061)."""
    outside = {"KITE_API_KEY": KEY, "KITE_API_SECRET": SECRET}
    for given in ({name: "0", **outside}, {**outside, name: "0"}):
        with pytest.raises(SettingsError, match=f"^{name} in the environment: .* in capitals, {name.upper()}$"):
            conf.load(given, None)  # with the flag or without
    file = tmp_path / ".env"
    file.write_text(f"PLAN_ONLY=1\n{name}=0\n")
    with pytest.raises(EnvFileError, match="line 2 has a setting's name in other than capitals"):
        conf.load(outside, file)


def test_why_such_a_name_is_refused(monkeypatch):
    """The overlay of a plan over a small ``plan_only``: pydantic takes the later, and the plan would book."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setattr(os, "environ", {"KITE_API_KEY": KEY, "KITE_API_SECRET": SECRET, **OVERLAY["plan"]})
    assert Settings.from_env().plan_only is True
    os.environ.update({"plan_only": "0"})
    assert Settings.from_env().plan_only is False


@pytest.mark.parametrize(
    ("body", "said"),
    [
        (None, "does not read: No such file"),
        (b"KITE_API_KEY=a\nKITE_API_SECRET=the secret\n", "line 2 is not one the console reads"),
        (b"KITE_API_KEY=a\n\nKITE_API_SECRET=\xff\n", "line 3 is not UTF-8"),
        (b"KITE_API_KEY=a\nKITE_API_SECRET=the-secret\nRISK_FACTOR=xyzzy\n", "RISK_FACTOR: "),
        (b"KITE_API_KEY=a\n", "KITE_API_SECRET: "),
    ],
)
def test_a_file_that_is_refused_ends_the_start_with_2_and_shows_none_of_it(tmp_path, monkeypatch, capsys, body, said):
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setattr(app_mod.uvicorn, "run", lambda *args, **kwargs: pytest.fail("served all the same"))
    file = tmp_path / ".env"
    if body is not None:
        file.write_bytes(body)
    with pytest.raises(SystemExit) as ended:
        app_mod.main(["--env-file", str(file)])
    told = capsys.readouterr().err
    assert ended.value.code == 2 and said in told and "secret" not in told and "xyzzy" not in told


def test_main_serves_over_the_file_it_is_given(tmp_path, monkeypatch, capsys):
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    served = []
    monkeypatch.setattr(app_mod.uvicorn, "run", lambda app, **kwargs: served.append((app, kwargs)))
    file = tmp_path / ".env"
    file.write_text(f"KITE_API_KEY={KEY}\nKITE_API_SECRET={SECRET}\nALLOW_KITE_EXECUTION=0\nRUNS_DIR={tmp_path}\n")
    app_mod.main(["--env-file", str(file)])
    assert served[0][1]["host"] == "127.0.0.1"
    told = capsys.readouterr().out
    assert "booking runs: paper" in told and str(tmp_path) in told and KEY not in told


# ── a file changed by hand, and Reload ───────────────────────────────────────

ACTS = [
    ("/runs/start", {"mode": "plan"}),
    ("/account/cashflow", {"amount": "100", "note": "x"}),
    ("/promote", {}),
    ("/data/update", {}),
]


def test_a_file_changed_by_hand_is_said_on_every_page_and_holds_every_act_but_reload(console: Make):
    one = console()
    assert ".env was changed on the disk." not in one.page()
    one.path.write_text(one.path.read_text().replace("ALLOW_KITE_EXECUTION=0", "ALLOW_KITE_EXECUTION=1"))
    for path in ("/", "/account", "/runs", "/promote", "/research", "/data", "/settings"):
        html = one.page(path)
        assert ".env was changed on the disk." in html and ">paper<" in html, path  # and the band is what it was
    for path, fields in ACTS:
        refused = one.post(path, **fields)
        assert refused.status_code == 409 and "changed since the console read it" in refused.text, path
    assert one.launcher.current is None and one.launcher.update is None
    assert not (one.root / "runs" / "cash_ledger.csv").exists()

    old = one.token()
    assert one.post("/settings/reload", "wrong").status_code == 403
    answer = one.post("/settings/reload")
    assert answer.status_code == 303 and answer.headers["location"] == "/settings?did=reload"
    html = one.page("/settings?did=reload")
    assert ".env was changed on the disk." not in html and ">live<" in html and "was read again" in html
    assert one.token() != old  # so a page of before can start nothing under the new band
    for path, fields in ACTS:
        refused = one.post(path, old, **fields)
        assert refused.status_code == 403 and "This page was drawn before" in refused.text


@pytest.mark.parametrize("noticed_by", ["a page", "an act", "a reload that failed"])
def test_a_change_that_was_noticed_stands_until_reload_also_when_it_is_taken_back(console: Make, noticed_by):
    """ADR-061: every act is refused until Reload is pressed. What was there meanwhile, nobody has read."""
    one = console()
    text, token = one.path.read_text(), one.token()
    one.path.write_text(text + "RISK_FACTOR=xyzzy\n")
    if noticed_by == "a page":
        assert ".env was changed on the disk." in one.page("/runs")
    else:
        path = "/runs/start" if noticed_by == "an act" else "/settings/reload"
        assert one.post(path, token, mode="plan").status_code == 409
    one.path.write_text(text)
    assert (
        ".env was changed on the disk." in one.page() and one.post("/runs/start", token, mode="plan").status_code == 409
    )
    assert one.post("/settings/reload", token).status_code == 303
    assert ".env was changed on the disk." not in one.page() and one.told("plan")["plan"] is True


def test_a_file_that_is_gone_is_a_changed_one(console: Make):
    one = console()
    one.path.unlink()
    assert ".env was changed on the disk." in one.page()
    refused = one.post("/settings/reload")
    assert refused.status_code == 409 and "does not read: No such file" in refused.text


def test_the_page_says_a_change_is_in_force_only_where_it_is(console: Make):
    one = console()
    assert one.post("/settings/reload").status_code == 303
    assert "The file was read again." in one.page("/settings?did=reload")
    one.path.write_text(one.path.read_text() + "# by hand\n")
    for did in ("reload", "save"):
        html = one.page(f"/settings?did={did}")
        assert ".env was changed on the disk." in html and "is in force" not in html


@pytest.mark.parametrize(
    ("line", "said"), [("RISK_FACTOR=xyzzy", "RISK_FACTOR: "), ("RISK FACTOR=1", "line 5 is not one the console reads")]
)
def test_a_reload_that_fails_leaves_everything_as_it_was_and_held(console: Make, line, said):
    one = console()
    text = one.path.read_text()
    one.path.write_text(text + line + "\n")
    refused = one.post("/settings/reload")
    assert refused.status_code == 409 and said in refused.text and "xyzzy" not in refused.text
    assert ".env was changed on the disk." in one.page() and one.post("/runs/start", mode="plan").status_code == 409
    one.path.write_text(text)
    assert one.post("/settings/reload").status_code == 303 and one.told("plan")["plan"] is True


def test_no_reload_while_something_the_console_started_is_going(console: Make):
    one = console(command=SLOW)
    assert one.post("/runs/start", mode="book").status_code == 303
    one.path.write_text(one.path.read_text() + "RISK_FACTOR=0.002\n")
    refused = one.post("/settings/reload")
    assert refused.status_code == 409 and "Reload when it has ended" in refused.text


def test_a_reload_takes_back_what_the_file_no_longer_says_and_keeps_what_was_set_outside(console: Make):
    one = console("ALLOW_KITE_EXECUTION=0\nRISK_FACTOR=0.002\nMINE=a\n", MAX_WEIGHT="0.05")
    one.path.write_text(f"KITE_API_KEY={KEY}\nKITE_API_SECRET={SECRET}\nALLOW_KITE_EXECUTION=0\nMAX_WEIGHT=0.06\n")
    assert one.post("/settings/reload").status_code == 303
    told = one.told("plan")
    assert told["risk"] == Settings.model_fields["risk_factor"].default and told["mine"] is None
    assert told["runs"] == "runs" and told["state"] == "runs/strategy_state.json"  # what follows has followed
    assert 'RUNS_DIR <code title="runs">' in one.page()


def test_a_child_keeps_the_name_and_the_place_it_was_started_with(console: Make, tmp_path):
    made = tmp_path / "runs" / "2026-09-14" / "120500-paper"
    one = console(command=f"{TELLS}\nprint('12:05:00 INFO artifacts:163 Run artifacts → {made}')")
    assert one.told("book")["live"] is False
    made.mkdir(parents=True)
    (made / "run.json").write_text('{"started": "2026-09-14T12:05:00+05:30", "status": "completed", "mode": "paper"}')
    assert 'href="/runs/2026-09-14/120500-paper"' in one.page()
    text = one.path.read_text().replace("ALLOW_KITE_EXECUTION=0", "ALLOW_KITE_EXECUTION=1")
    one.path.write_text(text.replace(str(one.root / "runs"), str(one.root / "others")))
    assert one.post("/settings/reload").status_code == 303
    html = one.page()
    assert ">live<" in html and "<h2>Paper run of 12:00" in html and "<h2>Live run" not in html
    assert 'href="/runs/2026-09-14/120500-paper"' not in html and "2026-09-14/120500-paper under" in html


def test_a_part_of_an_old_page_opens_the_page_anew(console: Make):
    """Never a new form, with a new token, under the band of before."""
    one = console(command=SLOW)
    drawn = re.search(rf'"{DRAWN_UNDER}": "([0-9a-f]+)"', one.page())
    assert drawn is not None
    asked = {"HX-Request": "true", DRAWN_UNDER: drawn[1]}
    assert 'id="launch"' in one.browser.get("/launch", headers=asked).text
    one.path.write_text(one.path.read_text() + "RISK_FACTOR=0.002\n")
    assert one.post("/settings/reload").status_code == 303
    for path, page in (("/launch", "/"), ("/data/update", "/data")):
        answer = one.browser.get(path, headers=asked)
        assert answer.headers["HX-Redirect"] == page and answer.text == ""
    assert one.browser.get("/launch", headers={"HX-Request": "true"}).text == ""  # one that does not say, as well
    assert 'id="launch"' in one.browser.get("/launch").text


def test_every_part_and_the_log_of_an_old_page_lead_to_the_page_and_not_to_another_account(console: Make):
    """Another ``RUNS_DIR`` can have a run of the same name, or none. Neither comes to stand under the old band."""
    one = console()
    day, name = "2026-09-14", "115500-paper"
    for root, log in (("runs", "of this account"), ("others", "of the other account")):
        made = one.root / root / day / name
        made.mkdir(parents=True)
        (made / "run.json").write_text('{"started": "2026-09-14T11:55:00+05:30", "status": "running", "mode": "paper"}')
        (made / "run.log").write_text(f"{log}\n")
        os.utime(made / "run.log", (NOW.timestamp(), NOW.timestamp()))
    (one.root / "runs" / "2026-09-07" / "115500-paper").mkdir(parents=True)
    html = one.page(f"/runs/{day}/{name}/log")
    stream, drawn = re.search(r'data-stream="([^"]+)"', html), re.search(rf'"{DRAWN_UNDER}": "([0-9a-f]+)"', html)
    assert stream is not None and drawn is not None and "of this account" in html
    one.path.write_text(one.path.read_text().replace(str(one.root / "runs"), str(one.root / "others")))
    assert one.post("/settings/reload").status_code == 303

    with one.browser.stream("GET", unescape(stream[1]).replace("skip=1", "skip=0")) as answer:
        assert "".join(answer.iter_text()) == "event: done\ndata: end\n\n"
    asked = {"HX-Request": "true", DRAWN_UNDER: drawn[1]}
    for path, page in (
        (f"/runs/{day}/{name}/rail?tab=orders", f"/runs/{day}/{name}/orders"),
        ("/runs/2026-09-07/115500-paper/rail?tab=summary", "/runs/2026-09-07/115500-paper"),  # not in the new one
        (
            "/runs/2026-09-07/115500-paper/orders?sort=qty&desc=true",
            "/runs/2026-09-07/115500-paper/orders?sort=qty&desc=true",
        ),
        ("/research/gone?sort=qty", "/research/gone?sort=qty"),
        ("/research/%E2%82%AC%0A?sort=qty", "/research/%E2%82%AC%0A?sort=qty"),
    ):
        answer = one.browser.get(path, headers=asked)
        assert (answer.status_code, answer.headers["HX-Redirect"], answer.text) == (200, page, ""), path
    assert one.browser.get("/runs/2026-09-07/115500-paper").status_code == 404  # which the page then says itself


def test_an_act_waits_for_a_reload_and_then_finds_its_token_gone(console: Make, monkeypatch):
    """ADR-061: no act begins under one configuration and ends under another."""
    one = console()
    token = one.token()
    one.path.write_text(one.path.read_text() + "RISK_FACTOR=0.002\n")
    at_it, go_on = threading.Event(), threading.Event()
    real = app_mod.load

    def slowly(*args):
        at_it.set()
        assert go_on.wait(10)
        return real(*args)

    monkeypatch.setattr(app_mod, "load", slowly)
    answers: dict[str, int] = {}

    def press(path: str, **fields: str) -> None:
        answers[path] = one.post(path, token, **fields).status_code

    first = threading.Thread(target=press, args=("/settings/reload",))
    first.start()
    assert at_it.wait(10)
    second = threading.Thread(target=press, args=("/runs/start",), kwargs={"mode": "plan"})
    second.start()
    second.join(0.3)
    assert second.is_alive() and answers == {}
    go_on.set()
    first.join(10)
    second.join(10)
    assert answers == {"/settings/reload": 303, "/runs/start": 403} and one.launcher.current is None


def test_without_the_flag_the_page_is_read_only_and_names_the_command_that_edits(tmp_path):
    outside = {"KITE_API_KEY": KEY, "KITE_API_SECRET": SECRET, "RUNS_DIR": str(tmp_path), "ALLOW_KITE_EXECUTION": "0"}
    app = create_app(conf.load(outside, None), now=lambda: NOW, allowed_hosts=["testserver"])
    browser = TestClient(app)
    html = browser.get("/settings").text
    assert "uv run --no-env-file stocks-on-the-move-ui --env-file .env" in html and "<form" not in html
    token = re.search(r'name="_token" value="([^"]+)"', browser.get("/").text)
    assert token is not None
    assert browser.post("/settings/reload", data={"_token": token[1]}).status_code == 409
    assert KEY not in html and SECRET not in html


# ── the edit, the review and the save ────────────────────────────────────────


def _review(one: Console, take_out: Sequence[str] = (), **fields: str):
    answer = one.post("/settings/review", take_out=list(take_out), **fields)
    one.review = answer.headers.get("location", one.review)
    return answer


def _identity(one: Console) -> str:
    found = re.search(r'name="review" value="([0-9a-f]+)"', one.page(one.review))
    assert found is not None
    return found[1]


def _save(one: Console, identity: str | None = None, **fields: str):
    return one.post("/settings/save", review=identity or _identity(one), **fields)


def _field(html: str, name: str) -> str:
    found = re.search(rf'<(?:input|select)[^>]* name="{name}"[^>]*>(?:.*?</select>)?', html, re.DOTALL)
    assert found is not None, name
    return found[0]


def test_what_can_be_changed_is_this_list_and_a_new_setting_is_put_on_it_on_purpose():
    """Every setting stands in one of the four. One that names a file or a place is not on the form (ADR-061)."""
    lists = (env_edit.EDITABLE, env_edit.CREDENTIALS, env_edit.FOR_ONE_RUN, env_edit.BY_HAND)
    assert sorted(name for names in lists for name in names) == sorted(conf.SETTING_NAMES)
    assert env_edit.CREDENTIALS == ("KITE_API_KEY", "KITE_API_SECRET")
    assert env_edit.FOR_ONE_RUN == ("KILL_SWITCH", "FORCE_RESIZE", "ENV_CASHFLOW", "CASHFLOW_NOTE")
    paths = {
        name.upper()
        for name, of_it in Settings.model_json_schema()["properties"].items()
        if of_it.get("format") == "path" or name.endswith(("_file", "_dir"))
    }
    assert paths - {"RUNS_DIR"} == set(env_edit.BY_HAND) and "RUNS_DIR" in env_edit.EDITABLE


def test_the_form_has_a_field_for_each_and_says_how_the_others_are_changed(console: Make):
    env = "ALLOW_KITE_EXECUTION=0\nKILL_SWITCH=0\nRECONCILE=warn\nMINE=of-my-own\nKITE_REGISTERED_IPS=\nKITE_RPS=1\n"
    one = console(env, MAX_WEIGHT="0.05", KITE_RPS="2")
    html = one.page("/settings")
    for name in env_edit.EDITABLE:
        assert (f' name="{name}"' in html) is (name not in ("MAX_WEIGHT", "KITE_RPS")), name
    for name in (*env_edit.BY_HAND, *env_edit.CREDENTIALS, *env_edit.FOR_ONE_RUN):
        assert f' name="{name}"' not in html and f">{name}<" in html, name
    assert 'name="take_out" value="KILL_SWITCH"' in html and 'value="FORCE_RESIZE"' not in html
    assert '<option value="warn" selected>' in _field(html, "RECONCILE")
    risk = _field(html, "RISK_FACTOR")
    assert 'value="" data-was=""' in risk and 'placeholder="0.002"' in risk
    assert "Wednesday" in _field(html, "TRADING_WEEKDAY")
    assert "Set outside the file, and that wins over the line in the file." in html
    assert "The file has the name with nothing after it." in html
    assert "Names that no setting reads" in html and "<code>MINE</code>" in html and "of-my-own" not in html


def test_a_change_is_shown_then_saved_and_then_in_force(console: Make):
    one = console("ALLOW_KITE_EXECUTION=0  # until it is trusted\n# RISK_FACTOR=0.002\nMINE=a\n")
    before = one.path.read_text()
    fields = {"RISK_FACTOR": " 0.003 ", "INDEX_SYMBOL": "NIFTY 100", "ALLOW_KITE_EXECUTION": "0", "ACCOUNT_VALUE": "5"}
    answer = _review(one, **fields)
    assert answer.status_code == 303 and re.fullmatch(r"/settings/review\?of=[0-9a-f]{32}", answer.headers["location"])
    assert one.path.read_text() == before and one.told("plan")["risk"] == 0.002  # nothing was written yet
    html = one.page(one.review)
    shown = re.findall(r"<tr><td>(?:<strong>)?([A-Z_]+)(?:</strong>)?</td><td>(.*?)</td><td>(.*?)</td></tr>", html)
    absent = '<span class="no">not in the file</span>'
    assert shown == [
        ("RISK_FACTOR", absent, "0.003"),
        ("INDEX_SYMBOL", absent, "NIFTY 100"),
        ("ACCOUNT_VALUE", absent, "5"),
        ("STARTING_CASH", "0", "5"),  # what follows from it
    ]
    assert 'Stays <span class="badge mode-paper">' in html and "Type <strong>LIVE</strong>" not in html

    saved = _save(one)
    assert saved.status_code == 303 and saved.headers["location"] == "/settings?did=save"
    assert (
        one.path.read_text()
        == before.replace("# RISK_FACTOR=0.002\n", "# RISK_FACTOR=0.002\nRISK_FACTOR=0.003\n")
        + "INDEX_SYMBOL='NIFTY 100'\nACCOUNT_VALUE=5\n"
    )
    html = one.page("/settings?did=save")
    assert (
        "Saved." in html
        and ".env was changed on the disk." not in html
        and 'value="0.003"' in _field(html, "RISK_FACTOR")
    )
    assert one.told("plan")["risk"] == 0.003


def test_what_the_page_has_after_a_save_is_what_a_run_from_the_shell_reads(console: Make):
    one = console("ALLOW_KITE_EXECUTION=0\n")
    assert _review(one, INDEX_SYMBOL="NIFTY 100", TRADING_WEEKDAY="4").status_code == 303
    assert _save(one).status_code == 303
    assert (
        conf.load(one.outside, one.path).settings.model_dump()
        == conf.settings_from(
            {**one.outside, "KITE_API_KEY": KEY, "KITE_API_SECRET": SECRET, "RUNS_DIR": str(one.root / "runs")}
            | {"ALLOW_KITE_EXECUTION": "0", "INDEX_SYMBOL": "NIFTY 100", "TRADING_WEEKDAY": "4"}
        ).model_dump()
    )


def test_an_emptied_field_takes_the_line_out_and_one_that_was_empty_changes_nothing(console: Make):
    one = console("ALLOW_KITE_EXECUTION=0\nRISK_FACTOR=0.003 # mine\nKITE_REGISTERED_IPS=\n")
    refused = _review(one, KITE_REGISTERED_IPS="", RISK_FACTOR="0.003")
    assert refused.status_code == 400 and "Nothing was changed." in refused.text
    assert _review(one, KITE_REGISTERED_IPS="", RISK_FACTOR="").status_code == 303
    assert '<td>0.003</td><td><span class="no">not in the file</span></td>' in one.page(one.review)
    assert _save(one).status_code == 303
    text = one.path.read_text()
    assert "RISK_FACTOR" not in text and "KITE_REGISTERED_IPS=\n" in text and one.told("plan")["risk"] == 0.002


def test_a_new_runs_dir_is_reviewed_with_each_of_the_account_s_files(console: Make, tmp_path):
    pinned = tmp_path / "kept" / "trades.csv"
    one = console(f"ALLOW_KITE_EXECUTION=0\nTRADES_LEDGER_FILE={pinned}\n")
    assert _review(one, RUNS_DIR=str(tmp_path / "other")).status_code == 303
    html = one.page(one.review)
    assert "The directory is not there." in html and "What follows from it" not in html
    for name, file in (("PORTFOLIO_FILE", "current_portfolio.csv"), ("STATE_FILE", "strategy_state.json")):
        row = html[html.index(f"<td>{name}</td>") :].split("</tr>")[0]
        assert str(tmp_path / "runs" / file) in row and str(tmp_path / "other" / file) in row and "in RUNS_DIR" in row
    row = html[html.index("<td>TRADES_LEDGER_FILE</td>") :].split("</tr>")[0]
    assert row.count(str(pinned)) == 2 and "by a setting of its own" in row
    assert html.count("in RUNS_DIR</td>") == 5
    assert "those in RUNS_DIR start empty" in html and "no ledger and no state" not in html
    assert "<strong>TRADES_LEDGER_FILE</strong> stays where it is" in html and "A run goes on using that file" in html
    (tmp_path / "other").mkdir()
    assert _review(one, RUNS_DIR=str(tmp_path / "other")).status_code == 303
    assert "The directory is not there." not in one.page(one.review)
    assert _save(one).status_code == 303 and one.told("plan")["runs"] == str(tmp_path / "other")


NOT_TAKEN = [
    ({"KITE_API_KEY": "x"}, "KITE_API_KEY is not changed from this page"),
    ({"KITE_API_SECRET": ""}, "KITE_API_SECRET is not changed from this page"),
    ({"TRADES_LEDGER_FILE": "x"}, "TRADES_LEDGER_FILE is not changed from this page"),
    ({"CASH_LEDGER_FILE": "x"}, "CASH_LEDGER_FILE is not changed from this page"),
    ({"KITE_SESSION_FILE": "x"}, "KITE_SESSION_FILE is not changed from this page"),
    ({"CACHE_DIR": "x"}, "CACHE_DIR is not changed from this page"),
    ({"NSE_FILES_DIR": "x"}, "NSE_FILES_DIR is not changed from this page"),
    ({"KILL_SWITCH": "1"}, "KILL_SWITCH is not changed from this page"),
    ({"ENV_CASHFLOW": "100"}, "ENV_CASHFLOW is not changed from this page"),
    ({"MINE": "x"}, "A name that was sent is not changed from this page"),
    ({"risk_factor": "0.1"}, "A name that was sent is not changed from this page"),
    ({"RISK_FACTOR": "0.003", "PATH": "x"}, "A name that was sent is not changed from this page"),
    ({"take_out": "RISK_FACTOR"}, "RISK_FACTOR is not changed from this page"),
    ({"take_out": "KITE_API_KEY"}, "KITE_API_KEY is not changed from this page"),
    ({"MAX_WEIGHT": "0.1"}, "MAX_WEIGHT was set outside the file"),
    ({"RISK_FACTOR": "zzz"}, "RISK_FACTOR: "),
    ({"RISK_FACTOR": "-1"}, "RISK_FACTOR: "),
    ({"INDEX_SYMBOL": "zz'z"}, "INDEX_SYMBOL: a single quote"),
    ({"INDEX_SYMBOL": "zzz\nKILL_SWITCH=1"}, "INDEX_SYMBOL: a single quote"),
    ({"INDEX_SYMBOL": "zzz\n"}, "INDEX_SYMBOL: a single quote"),
    ({"INDEX_SYMBOL": "zz\x85z"}, "INDEX_SYMBOL: a single quote"),
    ({"INDEX_SYMBOL": "zz\\"}, "INDEX_SYMBOL: a single quote, a backslash"),
    ({"TRIM_ABOVE_WEIGHT": "0"}, "TRIM_ABOVE_WEIGHT: "),  # a rule across two settings
    ({}, "Nothing was changed."),
]


@pytest.mark.parametrize(("fields", "said"), NOT_TAKEN)
def test_what_is_not_on_the_list_and_what_settings_refuses_is_not_taken(console: Make, fields, said):
    one = console("ALLOW_KITE_EXECUTION=0\n", MAX_WEIGHT="0.05")
    before = one.path.read_bytes()
    refused = one.post("/settings/review", **fields)
    note = re.search(r'<div class="note bad" role="alert" id="why"><p class="pre">(.*?)</p>', refused.text, re.DOTALL)
    assert refused.status_code == 400 and note is not None and said in unescape(note[1]) and "zz" not in note[1]
    assert KEY not in refused.text and SECRET not in refused.text
    assert one.browser.get("/settings/review?of=").status_code == 409  # nothing is kept to be saved
    assert one.path.read_bytes() == before


def test_what_stands_at_a_new_runs_dir_is_told_apart(console: Make, tmp_path):
    one = console()
    file = tmp_path / "a file"
    file.write_text("x")
    (tmp_path / "to nothing").symlink_to(tmp_path / "gone")
    for path, said in (
        (tmp_path / "other", "starts in it with no portfolio, no ledger and no state."),
        (file, "What is there is not a directory."),
        (file / "below", "What is there is not a directory."),
        (tmp_path / "to nothing", "What is there is not a directory."),
        (tmp_path / "gone" / ".." / "runs", "The directory is not there as it is written."),  # it is the account's own
    ):
        assert _review(one, RUNS_DIR=str(path)).status_code == 303
        html = one.page(one.review)
        assert (
            said in html and "goes on using" not in html and ("The directory is not there." in html) == ("no " in said)
        )
    refused = _review(one, RUNS_DIR=str(tmp_path / ("x" * 300)))
    assert (
        refused.status_code == 400 and "RUNS_DIR: what is there cannot be looked at: File name too long" in refused.text
    )
    every = "".join(f"{name}={tmp_path / name}\n" for name in env_edit.ACCOUNT_FILES)
    one.path.write_text(one.path.read_text() + every)
    assert one.post("/settings/reload").status_code == 303
    assert _review(one, RUNS_DIR=str(tmp_path / "other")).status_code == 303
    html = one.page(one.review)
    assert (
        "start empty" not in html
        and "no ledger" not in html
        and "STATE_FILE, OUTSIDE_HOLDINGS_FILE</strong> stay" in html
    )


def test_a_tab_is_shown_its_own_review_or_told_that_it_is_gone(console: Make):
    one = console()
    assert _review(one, RISK_FACTOR="0.003").status_code == 303
    first = one.review
    assert _review(one, RISK_FACTOR="0.004").status_code == 303  # another tab, before the first one's page is loaded
    for path in (first, "/settings/review", "/settings/review?of=x"):
        answer = one.browser.get(path)
        assert answer.status_code == 409 and "no longer kept" in answer.text and "0.004" not in answer.text
    back = one.page(first.replace("/review?of=", "?again="))
    assert "no longer kept" in back and "0.004" not in back and "0.003" not in back
    assert "0.004" in one.page(one.review)


def test_a_review_keeps_every_space_apart(console: Make, tmp_path):
    one = console()
    assert _review(one, RUNS_DIR=f"{tmp_path}/my  account").status_code == 303
    assert f"<td>{tmp_path}/my  account</td>" in one.page(one.review)
    style = (Path(app_mod.__file__).parent / "static" / "app.css").read_text()
    assert "table.wrap th, table.wrap td { white-space: pre-wrap;" in style  # or the browser draws it with one


def test_a_number_longer_than_any_float_is_shown_as_it_is(console: Make):
    one, long = console(), "9" * 351
    assert _review(one, ATR_PERIOD=long).status_code == 303
    assert long in one.page(one.review) and _save(one).status_code == 303
    for page in ("/settings", "/", "/account", "/runs"):
        assert one.browser.get(page).status_code == 200
    assert _review(one, ATR_PERIOD="").status_code == 303 and _save(one).status_code == 303


def test_what_was_typed_stays_in_the_fields_after_a_refusal_and_on_the_way_back(console: Make):
    one = console("ALLOW_KITE_EXECUTION=0\nKILL_SWITCH=0\n")
    refused = _review(one, ["KILL_SWITCH"], RISK_FACTOR="much<", RECONCILE="warn")
    assert 'value="much&lt;"' in _field(refused.text, "RISK_FACTOR")
    assert '<option value="warn" selected>' in _field(refused.text, "RECONCILE")
    assert 'value="KILL_SWITCH" checked' in refused.text
    assert _review(one, ["KILL_SWITCH"], RISK_FACTOR="0.003").status_code == 303
    back = re.search(r'href="(/settings\?again=[0-9a-f]+)"', one.page(one.review))
    assert back is not None
    html = one.page(back[1])
    assert 'value="0.003"' in _field(html, "RISK_FACTOR") and 'value="KILL_SWITCH" checked' in html
    assert 'value=""' in _field(one.page("/settings"), "RISK_FACTOR")


@pytest.mark.parametrize(
    ("env", "fields", "outside"),
    [
        ("ALLOW_KITE_EXECUTION=0\n", {"ALLOW_KITE_EXECUTION": "1"}, {}),
        ("ALLOW_KITE_EXECUTION=0\n", {"ALLOW_KITE_EXECUTION": ""}, {}),  # the default sends orders
        ("KILL_SWITCH=1\n", {"take_out": ["KILL_SWITCH"]}, {}),
        ("KILL_SWITCH=1\n", {"take_out": ["KILL_SWITCH"]}, {"ALLOW_KITE_EXECUTION": "1"}),
        ("KILL_SWITCH=1\nALLOW_KITE_EXECUTION=0\n", {"take_out": ["KILL_SWITCH"], "ALLOW_KITE_EXECUTION": "1"}, {}),
    ],
)
def test_whatever_makes_a_booking_run_live_asks_for_the_word(console: Make, env, fields, outside):
    one = console(env, **outside)
    before = one.path.read_bytes()
    assert _review(one, **fields).status_code == 303
    html = one.page(one.review)
    assert 'to <span class="badge mode-live">live' in html and "Type <strong>LIVE</strong> to confirm" in html
    for word in ("", "live", "LIVE "):
        refused = _save(one, confirm=word)
        assert refused.status_code == 403 and "Type LIVE in the field" in refused.text
    assert one.path.read_bytes() == before
    assert _save(one, confirm="LIVE").status_code == 303 and ">live<" in one.page()


def test_the_word_is_asked_for_wherever_a_run_becomes_real_however_it_is_started(tmp_path):
    """Every state of the three settings that decide it, to every other, by what the command itself makes of them.

    And under everything that can be set outside over them: then the file is
    judged by itself as well, for the command that reads it without that.
    """
    names, path, asked = conf.DECIDE_IF_REAL, tmp_path / ".env", []
    base = {"KITE_API_KEY": KEY, "KITE_API_SECRET": SECRET, "HOME": str(tmp_path)}

    def given(values: Sequence[str | None]) -> dict[str, str]:
        return {name: value for name, value in zip(names, values, strict=True) if value is not None}

    def does(environment: Mapping[str, str]) -> list[tuple[str, bool]]:
        """From the shell, and from a console."""
        settings = conf.settings_from({**base, **environment})
        ways = (settings, settings.model_copy(update={"plan_only": False}))
        return [(momentum.run_mode(it), it.allow_kite_execution and not it.plan_only) for it in ways]

    for outside in itertools.product((None, "0", "1"), repeat=3):
        for before, after in itertools.product(itertools.product("01", repeat=3), repeat=2):
            changes = {n: new for n, old, new in zip(names, before, after, strict=True) if old != new}
            if not changes or changes.keys() & given(outside).keys() or changes.get("KILL_SWITCH") == "1":
                continue  # which the page refuses: a name set outside, and a kill switch put in
            path.write_text("".join(f"{name}={value}\n" for name, value in given(before).items()))
            review = env_edit.review(conf.load({**base, **given(outside)}, path), changes)
            was = does({**given(before), **given(outside)}) + does(given(before))
            will = does({**given(after), **given(outside)}) + does(given(after))
            real = any(new[1] and new != old for old, new in zip(was, will, strict=True))
            assert review.needs_the_word == real, (outside, before, after)
            asked.append((outside == (None, None, None), real))
    assert asked.count((True, True)) == 7 + 3 + 6 + 2  # to live, to a real kill, and to each under PLAN_ONLY=1
    assert asked.count((True, False)) == 22


@pytest.mark.parametrize(("switch", "stays"), [("KILL_SWITCH=1\n", "kill"), ("", "live")])
def test_the_paper_layer_s_console_does_not_make_the_shared_file_live_without_the_word(console: Make, switch, stays):
    """ONBOARDING's layered recipe: paper is set outside, and the live command reads the same file without it."""
    one = console(f"PLAN_ONLY=1\n{switch}ALLOW_KITE_EXECUTION=1\n", ALLOW_KITE_EXECUTION="0")
    assert _review(one, PLAN_ONLY="").status_code == 303
    here, alone = one.page(one.review).split("<h3>By the file alone</h3>")
    assert "ALLOW_KITE_EXECUTION is set outside the file for this console." in alone
    assert "real orders" not in here.split("<h2>A booking run</h2>")[1]
    assert f'Stays <span class="badge mode-{stays}">' in alone and "is one no longer: it sends <strong>real" in alone
    assert _save(one).status_code == 403 and _save(one, confirm="LIVE").status_code == 303
    assert _review(one, RISK_FACTOR="0.001").status_code == 303 and _save(one).status_code == 303  # no word for this


def test_a_line_that_is_not_taken_under_one_set_outside_starts_no_run_by_the_file(console: Make):
    one = console("ALLOW_KITE_EXECUTION=perhaps\n", ALLOW_KITE_EXECUTION="0")
    assert _review(one, RISK_FACTOR="0.003").status_code == 303
    assert (
        "A run does not start" in one.page(one.review).split("By the file alone")[1] and _save(one).status_code == 303
    )


def test_a_plan_from_the_shell_that_would_send_orders_asks_for_the_word(console: Make):
    one = console("PLAN_ONLY=1\nKILL_SWITCH=1\nALLOW_KITE_EXECUTION=1\n")
    assert _review(one, PLAN_ONLY="").status_code == 303
    html = one.page(one.review)
    assert "was a plan, by PLAN_ONLY=1, and is one no longer: it sends <strong>real orders to Kite</strong>." in html
    assert "Type <strong>LIVE</strong> to confirm" in html and _save(one).status_code == 403
    assert _save(one, confirm="LIVE").status_code == 303
    assert _review(one, PLAN_ONLY="1").status_code == 303
    assert "becomes a plan, by PLAN_ONLY=1." in one.page(one.review) and _save(one).status_code == 303


def test_the_weekday_guard_is_not_said_to_hold_a_kill_switch(console: Make):
    assert "a booking run ends at once on any day but Wednesday" in console().page()  # NOW is a Monday
    html = console("KILL_SWITCH=1\n").page()
    assert "ends at once on any day but" not in html and "with real orders to Kite, on any day" in html


@pytest.mark.parametrize("value", ["1", ""])  # the default sends orders as well
def test_a_kill_switch_that_sold_on_paper_and_would_sell_for_real_asks_for_the_word(console: Make, value):
    """The console starts no such run, and one from the shell reads the file that was just saved."""
    one = console("KILL_SWITCH=1\nALLOW_KITE_EXECUTION=0\n")
    assert "sells what the strategy holds, on paper, and writes the ledgers." in one.page("/runs")
    assert _review(one, ALLOW_KITE_EXECUTION=value).status_code == 303
    html = one.page(one.review)
    assert 'Stays <span class="badge mode-kill">' in html and "<strong>with real orders to Kite</strong>" in html
    assert (
        "After this, a run sends real orders that it did not send before. Type <strong>LIVE</strong> to confirm" in html
    )
    assert _save(one).status_code == 403 and _save(one, confirm="LIVE").status_code == 303
    assert "sells what the strategy holds, <strong>with real orders to Kite</strong>." in one.page("/runs")
    # and back, or with another setting: nothing becomes real that was not
    assert _review(one, RISK_FACTOR="0.001").status_code == 303 and _save(one).status_code == 303
    assert _review(one, ALLOW_KITE_EXECUTION="0").status_code == 303
    assert "on paper: no order is sent" in one.page(one.review) and _save(one).status_code == 303


def test_a_change_to_a_live_configuration_asks_for_no_word_and_one_to_paper_neither(console: Make):
    one = console("")
    assert ">live<" in one.page()
    assert _review(one, RISK_FACTOR="0.001").status_code == 303 and _save(one).status_code == 303
    assert _review(one, ALLOW_KITE_EXECUTION="0").status_code == 303 and _save(one).status_code == 303
    assert ">paper<" in one.page()


def test_the_console_keeps_one_review_and_what_it_was_made_over_drops_it(console: Make):
    one = console("ALLOW_KITE_EXECUTION=0\n")
    assert _review(one, RISK_FACTOR="0.003").status_code == 303
    first = _identity(one)
    assert _review(one, RISK_FACTOR="0.004").status_code == 303
    second = _identity(one)
    text = one.path.read_text()
    for gone in (first, "", "x"):  # a newer one took its place
        refused = one.post("/settings/save", review=gone)
        assert refused.status_code == 409 and "no longer kept" in refused.text
    assert one.path.read_text() == text

    one.path.write_text(text + "# by hand\n")  # a changed file drops it, also where the change is taken back
    refused = one.post("/settings/save", review=second)
    assert refused.status_code == 409 and "changed since the console read it" in refused.text
    one.path.write_text(text)
    assert one.post("/settings/reload").status_code == 303
    assert one.post("/settings/save", review=second).status_code == 409 and one.path.read_text() == text

    assert _review(one, RISK_FACTOR="0.004").status_code == 303
    third = _identity(one)
    assert one.post("/settings/reload").status_code == 303
    assert one.post("/settings/save", review=third).status_code == 409

    assert _review(one, RISK_FACTOR="0.004").status_code == 303
    fourth = _identity(one)
    assert one.post("/settings/save", review=fourth).status_code == 303
    assert one.post("/settings/save", review=fourth).status_code == 409  # and so does its own save
    assert ".env was changed on the disk." not in one.page()  # which was nobody else's
    assert one.path.read_text() == text + "RISK_FACTOR=0.004\n"


def test_no_review_is_made_over_a_file_changed_by_hand_and_no_form_is_shown(console: Make):
    one = console("ALLOW_KITE_EXECUTION=0\n")
    one.path.write_text(one.path.read_text() + "# by hand\n")
    html = one.page("/settings")
    assert 'action="/settings/review"' not in html and ' name="RISK_FACTOR"' not in html
    assert _review(one, RISK_FACTOR="0.003").status_code == 409


def test_a_file_changed_between_the_look_and_the_write_is_not_written_over(console: Make, monkeypatch):
    one = console("ALLOW_KITE_EXECUTION=0\n")
    assert _review(one, RISK_FACTOR="0.003").status_code == 303
    identity, real = _identity(one), writes.env_file

    def late(path: Path, text: str, *, over: str) -> None:
        path.write_text(path.read_text() + "# by hand\n")
        real(path, text, over=over)

    monkeypatch.setattr(writes, "env_file", late)
    refused = _save(one, identity)
    assert refused.status_code == 409 and ".env was changed on the disk." in refused.text
    assert one.path.read_text().endswith("# by hand\n") and "RISK_FACTOR" not in one.path.read_text()


def _while_it_is_prepared(monkeypatch, then) -> None:
    """Something else happens to the file when the new one is written and not yet in its place."""
    real = os.fsync

    def and_then(fd: int) -> None:
        real(fd)
        then()

    monkeypatch.setattr(files.os, "fsync", and_then)


@pytest.mark.parametrize("now_there", [b"ALLOW_KITE_EXECUTION=0\n", b"\xff\n", None])
def test_an_editor_that_saves_while_the_new_file_is_prepared_is_not_written_over(console: Make, monkeypatch, now_there):
    one = console()
    assert _review(one, RISK_FACTOR="0.003").status_code == 303
    identity = _identity(one)
    _while_it_is_prepared(monkeypatch, lambda: one.path.write_bytes(now_there) if now_there else one.path.unlink())
    refused = _save(one, identity)
    assert refused.status_code == 409 and ".env was changed on the disk." in refused.text
    assert (one.path.read_bytes() if one.path.exists() else None) == now_there
    assert sorted(path.name for path in one.root.iterdir()) == [*([".env"] if now_there else []), ".env.lock", "runs"]


def test_a_link_that_leads_elsewhere_by_then_is_not_written_through(console: Make, tmp_path, monkeypatch):
    """Nor is the file it led to: the ``.env`` the console was given is another one now."""
    one = console()
    first, second = tmp_path / "first.env", tmp_path / "second.env"
    one.path.rename(first)
    second.write_bytes(first.read_bytes())
    flock = files.fcntl.flock
    for how in ("before", "while"):
        one.path.unlink(missing_ok=True)
        one.path.symlink_to(first)
        one.post("/settings/reload")
        assert _review(one, RISK_FACTOR="0.003").status_code == 303
        identity, token = _identity(one), one.token()

        def leads_elsewhere() -> None:
            one.path.unlink()
            one.path.symlink_to(second)

        with monkeypatch.context() as patch:
            if how == "while":
                _while_it_is_prepared(patch, leads_elsewhere)
            else:
                # it is changed while the lock is waited for
                patch.setattr(files.fcntl, "flock", lambda *args: (leads_elsewhere(), flock(*args)))
            assert one.post("/settings/save", token, review=identity).status_code == 409
        assert first.read_bytes() == second.read_bytes() and b"RISK_FACTOR" not in first.read_bytes()


def test_a_file_made_less_open_by_then_is_not_opened_again(console: Make, monkeypatch):
    one = console()
    one.path.chmod(0o644)
    assert _review(one, RISK_FACTOR="0.003").status_code == 303
    identity, before = _identity(one), one.path.read_bytes()
    _while_it_is_prepared(monkeypatch, lambda: one.path.chmod(0o600))
    assert _save(one, identity).status_code == 409
    assert stat.S_IMODE(one.path.stat().st_mode) == 0o600 and one.path.read_bytes() == before


def test_a_lock_that_does_not_let_go_does_not_make_a_save_undone(console: Make, monkeypatch):
    one = console()
    assert _review(one, RISK_FACTOR="0.003").status_code == 303
    identity, real = _identity(one), files.locked

    @contextmanager
    def sticks(path: Path):
        with real(path):
            yield
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(writes, "locked", sticks)
    assert _save(one, identity).status_code == 303 and ".env was changed on the disk." not in one.page()
    assert one.told("plan")["risk"] == 0.003


def test_a_change_that_only_the_write_saw_stands_as_well(console: Make, monkeypatch):
    """By the time the refusal is drawn the file can be the old one again. Nobody has read what was there between."""
    one = console()
    assert _review(one, RISK_FACTOR="0.003").status_code == 303
    identity = _identity(one)

    def seen(*args, **kwargs):
        raise writes.EnvFileMoved

    with monkeypatch.context() as patch:
        patch.setattr(writes, "env_file", seen)
        assert _save(one, identity).status_code == 409
    assert ".env was changed on the disk." in one.page() and _save(one, identity).status_code == 409
    assert one.post("/settings/reload").status_code == 303 and ".env was changed on the disk." not in one.page()


def test_a_change_that_only_reload_or_only_one_look_saw_stands_as_well(console: Make, monkeypatch):
    one = console()

    def bad(*args):
        raise EnvFileError("line 1 is not one the console reads")

    with monkeypatch.context() as patch:
        patch.setattr(app_mod, "load", bad)
        assert one.post("/settings/reload").status_code == 409
    assert ".env was changed on the disk." in one.page() and one.post("/runs/start", mode="plan").status_code == 409
    assert one.post("/settings/reload").status_code == 303

    looks = iter([False])
    real = conf.Configuration.file_is_as_read
    monkeypatch.setattr(conf.Configuration, "file_is_as_read", lambda self: next(looks, True) and real(self))
    assert ".env was changed on the disk." in one.page("/runs") and ".env was changed on the disk." in one.page("/runs")


def test_of_two_consoles_over_one_file_the_later_save_is_refused(console: Make, tmp_path, monkeypatch):
    """ADR-061's layered recipe runs a second console over the same ``.env``, and it can reach it by a link."""
    one = console()
    (tmp_path / "second").mkdir()
    link = tmp_path / "second" / ".env"
    link.symlink_to(one.path)
    app = create_app(conf.load(one.outside, link), now=lambda: NOW, allowed_hosts=["testserver"])
    other = copy.copy(one)
    other.browser = TestClient(app, follow_redirects=False)
    before = one.path.read_text()
    assert _review(one, RISK_FACTOR="0.003").status_code == 303
    assert _review(other, ATR_PERIOD="30").status_code == 303
    presses = [(one, _identity(one), one.token()), (other, _identity(other), other.token())]
    both, answers, rename = threading.Barrier(2), {}, os.replace

    def slowly(*args) -> None:
        time.sleep(0.3)  # the other has looked by now, if nothing keeps it from looking
        rename(*args)

    monkeypatch.setattr(files.os, "replace", slowly)

    def press(which: int) -> None:
        it, identity, token = presses[which]
        both.wait(10)
        answers[which] = it.post("/settings/save", token, review=identity).status_code

    threads = [threading.Thread(target=press, args=(which,)) for which in (0, 1)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert sorted(answers.values()) == [303, 409]
    added = "RISK_FACTOR=0.003\n" if answers[0] == 303 else "ATR_PERIOD=30\n"
    assert one.path.read_text() == before + added
    late = other if answers[0] == 303 else one
    assert ".env was changed on the disk." in late.page() and late.post("/settings/reload").status_code == 303


def test_a_lock_that_another_console_holds_is_waited_for_and_then_said(console: Make, monkeypatch):
    one = console()
    monkeypatch.setattr(files, "LOCK_WAIT_S", 0.1)
    assert _review(one, RISK_FACTOR="0.003").status_code == 303
    with files.locked(one.root / ".env.lock"):
        refused = _save(one)
    assert refused.status_code == 409 and "another console is saving to the file" in refused.text
    assert _save(one).status_code == 303


def test_a_save_waits_for_what_the_console_started(console: Make):
    one = console("ALLOW_KITE_EXECUTION=0\n", command=SLOW)
    assert _review(one, RISK_FACTOR="0.003").status_code == 303
    assert one.post("/runs/start", mode="plan").status_code == 303
    refused = _save(one)
    assert refused.status_code == 409 and "Save when it has ended" in refused.text
    assert one.launcher.current is not None
    one.launcher.current.process.kill()
    one.launcher.current.wait(10)
    assert _save(one).status_code == 303  # the review was kept


def test_every_press_wants_the_token(console: Make):
    one = console("ALLOW_KITE_EXECUTION=0\n")
    for wrong in ("wrong", "å", "€ 😀"):
        assert one.post("/settings/review", wrong, RISK_FACTOR="0.003").status_code == 403
    assert one.browser.post("/settings/review", data={"RISK_FACTOR": "0.003"}).status_code == 403
    assert _review(one, RISK_FACTOR="0.003").status_code == 303
    assert one.post("/settings/save", "wrong", review=_identity(one)).status_code == 403
    old = one.token()
    assert _save(one).status_code == 303
    assert one.post("/settings/review", old, RISK_FACTOR="0.004").status_code == 403  # a tab of before


def test_the_file_keeps_its_mode_and_a_link_goes_on_pointing_at_it(console: Make, tmp_path):
    one = console("ALLOW_KITE_EXECUTION=0\n")
    real = tmp_path / "elsewhere" / "the.env"
    real.parent.mkdir()
    one.path.rename(real)
    one.path.symlink_to(real)
    for mode, mask in ((0o600, 0o000), (0o640, 0o077), (0o664, 0o022)):
        real.chmod(mode)
        was = os.umask(mask)
        try:
            assert _review(one, RISK_FACTOR=f"0.00{mode % 7 + 1}").status_code == 303
            assert _save(one).status_code == 303
        finally:
            os.umask(was)
        assert stat.S_IMODE(real.stat().st_mode) == mode and one.path.is_symlink()
    assert sorted(path.name for path in real.parent.iterdir()) == [
        "the.env",
        "the.env.lock",
    ]  # no more is left beside it


def test_the_new_file_is_at_no_time_more_open_than_the_old(tmp_path, monkeypatch):
    file = tmp_path / ".env"
    file.write_text("A=1\n")
    file.chmod(0o600)
    made = []
    real = os.open

    def watched(path, flags, mode=0o777, **more):
        fd = real(path, flags, mode, **more)
        if flags & os.O_CREAT and str(path).endswith(".tmp"):
            made.append(stat.S_IMODE(os.fstat(fd).st_mode))
        return fd

    monkeypatch.setattr(os, "open", watched)
    was = os.umask(0)
    try:
        writes.env_file(file, "A=é\r\n", over=conf.digest_of("A=1\n"))
    finally:
        os.umask(was)
    assert made == [0o600] and file.read_bytes() == "A=é\r\n".encode()
    with pytest.raises(writes.EnvFileMoved):
        writes.env_file(file, "A=3\n", over=conf.digest_of("A=1\n"))
    file.unlink()
    with pytest.raises(writes.EnvFileMoved):  # and not that it was not written, as when there is no room
        writes.env_file(file, "A=3\n", over=conf.digest_of("A=1\n"))


@pytest.mark.parametrize("step", ["open", "fchmod", "fsync", "replace"])
def test_a_write_that_fails_at_any_step_leaves_the_file_and_the_console_as_they_were(console: Make, monkeypatch, step):
    """The rename is the last that can fail, so "was not written" is true each time it is said."""
    one = console()
    before, real = one.path.read_bytes(), getattr(os, step)
    assert _review(one, RISK_FACTOR="0.003").status_code == 303
    identity, token = _identity(one), one.token()

    def no_room(*args, **kwargs):
        if step == "open" and not str(args[0]).endswith(".tmp"):
            return real(*args, **kwargs)
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(files.os, step, no_room)
        refused = one.post("/settings/save", token, review=identity)
    assert refused.status_code == 409 and "was not written: No space left on device" in refused.text
    assert one.path.read_bytes() == before and not list(one.root.glob(".env.*.tmp"))
    assert one.told("plan")["risk"] == 0.002 and _save(one).status_code == 303  # the review was kept


def test_no_credential_is_in_any_answer_of_the_page(console: Make):
    one = console("ALLOW_KITE_EXECUTION=0\n")
    answers = [one.page("/settings"), _review(one, RISK_FACTOR="zzz").text]
    assert _review(one, RISK_FACTOR="0.003").status_code == 303
    answers += [one.page(one.review), _save(one, confirm="x").text, one.page("/settings?did=save")]
    one.path.write_text(one.path.read_text() + "not a line\n")
    answers += [one.page("/settings"), one.post("/settings/reload").text, _review(one, RISK_FACTOR="1").text]
    for html in answers:
        assert KEY not in html and SECRET not in html
    assert ">KITE_API_KEY<" in answers[0] and "not shown anywhere on this page" in answers[0]
