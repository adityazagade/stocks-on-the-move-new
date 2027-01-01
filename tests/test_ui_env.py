"""The console and the one ``.env`` it reads (ADR-061): where its environment comes from, and how it is replaced."""

from __future__ import annotations

import json
import os
import re
import sys
import threading
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from stocks_on_the_move.context import IST
from stocks_on_the_move.settings import Settings, SettingsError
from stocks_on_the_move.ui import app as app_mod
from stocks_on_the_move.ui import configuration as conf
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

    def page(self, path: str = "/") -> str:
        return self.browser.get(path, follow_redirects=True).text

    def token(self, page: str | None = None) -> str:
        found = re.search(r'name="_token" value="([^"]+)"', page or self.page())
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
    assert ".env was changed." not in one.page()
    one.path.write_text(one.path.read_text().replace("ALLOW_KITE_EXECUTION=0", "ALLOW_KITE_EXECUTION=1"))
    for path in ("/", "/account", "/runs", "/promote", "/research", "/data", "/settings"):
        html = one.page(path)
        assert ".env was changed." in html and ">paper<" in html, path  # and the band is what it was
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
    assert ".env was changed." not in html and ">live<" in html and "was read again" in html
    assert one.token() != old  # so a page of before can start nothing under the new band
    for path, fields in ACTS:
        refused = one.post(path, old, **fields)
        assert refused.status_code == 403 and "This page was drawn before" in refused.text


def test_a_change_taken_back_is_none(console: Make):
    one = console()
    text = one.path.read_text()
    one.path.write_text(text + "# a note\n")
    assert ".env was changed." in one.page()
    one.path.write_text(text)
    assert ".env was changed." not in one.page()
    one.path.unlink()
    assert ".env was changed." in one.page()


@pytest.mark.parametrize(
    ("line", "said"), [("RISK_FACTOR=xyzzy", "RISK_FACTOR: "), ("RISK FACTOR=1", "line 5 is not one the console reads")]
)
def test_a_reload_that_fails_leaves_everything_as_it_was_and_held(console: Make, line, said):
    one = console()
    text = one.path.read_text()
    one.path.write_text(text + line + "\n")
    refused = one.post("/settings/reload")
    assert refused.status_code == 409 and said in refused.text and "xyzzy" not in refused.text
    assert ".env was changed." in one.page() and one.post("/runs/start", mode="plan").status_code == 409
    one.path.write_text(text)
    assert one.told("plan")["plan"] is True  # under the token it had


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


def test_a_child_keeps_the_name_and_the_place_it_was_started_with(console: Make):
    one = console()
    assert one.told("book")["live"] is False
    made = one.root / "runs" / "2026-09-14" / "120500-paper"
    made.mkdir(parents=True)
    (made / "run.json").write_text('{"started": "2026-09-14T12:05:00+05:30", "status": "completed", "mode": "paper"}')
    assert 'href="/runs/2026-09-14/120500-paper"' in one.page()
    text = one.path.read_text().replace("ALLOW_KITE_EXECUTION=0", "ALLOW_KITE_EXECUTION=1")
    one.path.write_text(text.replace(str(one.root / "runs"), str(one.root / "others")))
    assert one.post("/settings/reload").status_code == 303
    html = one.page()
    assert ">live<" in html and "Paper run started" in html and "Live run started" not in html
    assert 'href="/runs/2026-09-14/120500-paper"' not in html and "2026-09-14/120500-paper under" in html


def test_a_part_of_an_old_page_opens_the_page_anew(console: Make):
    """Never a new form, with a new token, under the band of before."""
    one = console(command=SLOW)
    drawn = re.search(rf'"{DRAWN_UNDER}": "([0-9a-f]+)"', one.page())
    assert drawn is not None
    asked = {"HX-Request": "true", DRAWN_UNDER: drawn[1]}
    assert 'name="_token"' in one.browser.get("/launch", headers=asked).text
    one.path.write_text(one.path.read_text() + "RISK_FACTOR=0.002\n")
    assert one.post("/settings/reload").status_code == 303
    for path, page in (("/launch", "/"), ("/data/update", "/data")):
        answer = one.browser.get(path, headers=asked)
        assert answer.headers["HX-Redirect"] == page and answer.text == ""
    assert one.browser.get("/launch", headers={"HX-Request": "true"}).text == ""  # one that does not say, as well
    assert 'name="_token"' in one.browser.get("/launch").text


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
