"""The console's reader of ``.env`` and the text it writes (ADR-061): line by line, and held against uv's reading."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from stocks_on_the_move.settings import Settings, render_example
from stocks_on_the_move.ui.envfile import EnvFileError, changed, misspelled, parse, spelled

NAMES = frozenset(name.upper() for name in Settings.model_fields)

READ = [
    ("A=", ""),
    ("A=   ", ""),
    ("A= # nothing", ""),
    ("A=a=b=", "a=b="),
    ("A==", "="),
    ("A=~/x/y.json", "~/x/y.json"),
    ("A=a@b,c+d:e/f-g_h.i%j~", "a@b,c+d:e/f-g_h.i%j~"),
    ("A=-", "-"),
    ("A=b# c", None),
    ("A=b # it's \"here", "b"),
    ("A=b\t# c", "b"),
    ("A='a # b'", "a # b"),
    ("A='a \"b\" $HOME ${X} \\n é “q”'", 'a "b" $HOME ${X} \\n é “q”'),
    ("A='a\u2028b\u00a0'", "a\u2028b\u00a0"),
    ("A=\"a # 'b'\"\t#c", "a # 'b'"),
    ("A=''", ""),
    ('A=""', ""),
    ("  \t A \t=\t b \t", "b"),
    ("export A=b", "b"),
    ("export\t A=b", "b"),
]


@pytest.mark.parametrize(("line", "value"), READ)
def test_a_line_is_read_or_refused(line, value):
    if value is None:
        with pytest.raises(EnvFileError, match="line 1 is not one the console reads"):
            parse(line, NAMES)
        return
    for end in ("", "\n", "\r\n"):
        assert parse(line + end, NAMES).values == {"A": value}


@pytest.mark.parametrize(
    "line",
    [
        "A",
        "export A",
        "A: b",
        "1A=b",
        "A-B=c",
        "A.B=c",
        "A=b c",
        "A=b 'c'",
        "A='b'c",
        "A='b' 'c'",
        "A='b'#c",
        "A='b",
        'A="b',
        'A="b\\n"',
        'A="$HOME"',
        "A=$HOME",
        "A=b;c",
        "A=b!",
        "A=(b)",
        "A=é",
        "A='b\tc'",
        "A='b\x07'",
        "A='b\x85c'",
        "A=b\rPLAN_ONLY=0",
        "A='b\rc'",
        "\ufeffA=b",
        "\u00a0A=b",
        "\u00a0# a comment to the eye",
        "\x0c",
        "A=b\x00",
    ],
)
def test_any_other_line_refuses_the_whole_file_by_its_number_and_not_its_text(line):
    with pytest.raises(EnvFileError) as refused:
        parse(f"FIRST=1\n# a comment\n{line}\nLAST=secret\n", NAMES)
    assert str(refused.value) == "line 3 is not one the console reads: give NAME=value, or put it in quotes"


def test_a_name_given_twice_and_a_setting_s_name_in_small_letters_refuse_the_file():
    with pytest.raises(EnvFileError, match="^line 3 gives a name that line 1 gives as well$"):
        parse("A=1\n\nexport A=1\n", NAMES)
    for name in ("plan_only", "Plan_Only", "PLAN_ONLy"):
        with pytest.raises(EnvFileError, match="^line 2 has a setting's name in other than capitals$"):
            parse(f"PLAN_ONLY=1\n{name}=0\n", NAMES)
    assert parse("plan_b=0\nPLAN_B=1\n", NAMES).values == {"plan_b": "0", "PLAN_B": "1"}  # no setting's


def test_a_name_that_only_looks_like_capitals_is_one_settings_would_take():
    assert misspelled("\u212aILL_SWITCH", NAMES)  # the kelvin sign, which is a k in small letters
    assert not misspelled("KILL_SWITCH", NAMES) and not misspelled("path", NAMES)


def test_comments_blank_lines_and_every_end_of_line_are_kept():
    text = "# it's a \"comment\n\r\n \t\nA=b # c\r\nB='d e'\n# a\rstray\nC=\n  # last"
    read = parse(text, NAMES)
    assert read.text == text and read.values == {"A": "b", "B": "d e", "C": ""}


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv is what this is held against")
def test_uv_reads_what_is_accepted_in_the_same_way(tmp_path):
    """ADR-061: the one loader and uv agree on every line the console takes."""
    lines = [f"{line.replace('A', f'T_{n}', 1)}\n" for n, (line, value) in enumerate(READ) if value is not None]
    lines += ["# it's a \"comment\n", " \t\r\n", "# a\rT_NOT=1\n", "T_CRLF=x\r\n", "T_CRLF_Q='x y'\r\n", "export=1\n"]
    lines += ["T_LAST=x"]
    read = parse("".join(lines), NAMES)
    (tmp_path / "all.env").write_text("".join(lines), newline="", encoding="utf-8")
    shows = (
        "import json, os; print(json.dumps({k: v for k, v in os.environ.items() if k.startswith(('T_', 'export'))}))"
    )
    uv = ["uv", "run", "--no-project", "--offline", "--python", sys.executable, "--env-file", str(tmp_path / "all.env")]
    env = {name: os.environ[name] for name in ("PATH", "HOME") if name in os.environ}
    done = subprocess.run([*uv, "python", "-c", shows], capture_output=True, text=True, env=env, cwd=tmp_path)
    assert done.returncode == 0 and "warning" not in done.stderr, done.stderr
    assert json.loads(done.stdout) == read.values


# ── the changed text ─────────────────────────────────────────────────────────


BEFORE = """\
# Made by hand
KITE_API_KEY=key
export RISK_FACTOR = 0.001  # a tenth of a percent
# MAX_WEIGHT=0.1

MINE='not a setting'
LOG_LEVEL=
CASHFLOW_NOTE= # none
"""


@pytest.mark.parametrize(
    ("changes", "old", "new"),
    [
        ({"RISK_FACTOR": "0.002"}, "RISK_FACTOR = 0.001  # a", "RISK_FACTOR = 0.002  # a"),
        ({"KITE_API_KEY": "a b"}, "KITE_API_KEY=key\n", "KITE_API_KEY='a b'\n"),
        ({"RISK_FACTOR": None}, "export RISK_FACTOR = 0.001  # a tenth of a percent\n", ""),
        ({"MAX_WEIGHT": "0.2"}, "# MAX_WEIGHT=0.1\n", "# MAX_WEIGHT=0.1\nMAX_WEIGHT=0.2\n"),
        ({"ATR_PERIOD": "10"}, "# none\n", "# none\nATR_PERIOD=10\n"),
        ({"ATR_PERIOD": None}, "# none\n", "# none\n"),
        ({"MINE": "x"}, "MINE='not a setting'", "MINE=x"),
        ({"LOG_LEVEL": "DEBUG"}, "LOG_LEVEL=\n", "LOG_LEVEL=DEBUG\n"),
        ({"CASHFLOW_NOTE": "a 'b"}, "", None),
        ({"CASHFLOW_NOTE": "a\nb"}, "", None),
        ({"CASHFLOW_NOTE": "ab"}, "CASHFLOW_NOTE= # none", "CASHFLOW_NOTE=ab # none"),
        ({"CASHFLOW_NOTE": "#1"}, "CASHFLOW_NOTE= # none", "CASHFLOW_NOTE='#1' # none"),
    ],
)
def test_only_the_changed_names_lines_change(changes, old, new):
    before = parse(BEFORE, NAMES)
    if new is None:
        with pytest.raises(EnvFileError, match="is not written"):
            changed(before, changes, NAMES)
        return
    assert BEFORE.count(old) == 1
    assert changed(before, changes, NAMES).text == BEFORE.replace(old, new)


def test_a_change_is_made_in_a_file_with_other_line_ends_an_empty_one_and_one_with_no_last_end():
    assert changed(parse("A=1\r\nB=2", NAMES), {"B": "3", "C": "4"}, NAMES).text == "A=1\r\nB=3\r\nC=4\r\n"
    assert changed(parse("", NAMES), {"A": "1"}, NAMES).text == "A=1\n"
    assert changed(parse("A=1", NAMES), {"A": None}, NAMES).text == ""
    assert changed(parse("# A=1", NAMES), {"A": "x y", "B": "2"}, NAMES).text == "# A=1\nA='x y'\nB=2\n"


def test_a_new_name_goes_under_its_own_commented_line_and_not_under_a_sentence_about_it():
    text = "# RISK_FACTOR=0.1 is far too much\n#RISK_FACTOR=0.001\n# after\n"
    assert changed(parse(text, NAMES), {"RISK_FACTOR": "0.002"}, NAMES).text == text.replace(
        "# after", "RISK_FACTOR=0.002\n# after"
    )
    text = "# INDEX_SYMBOL=NIFTY 50\nA=1\n"  # a default that wants quotes is its place all the same
    after = changed(parse(text, NAMES), {"INDEX_SYMBOL": "NIFTY 100"}, NAMES)
    assert after.text == "# INDEX_SYMBOL=NIFTY 50\nINDEX_SYMBOL='NIFTY 100'\nA=1\n"


def test_every_setting_finds_its_place_in_a_file_made_from_the_example():
    example = parse(render_example(), NAMES)
    for name in sorted(NAMES - set(example.values)):
        lines = changed(example, {name: "1"}, NAMES).text.splitlines()
        assert lines[lines.index(f"{name}=1") - 1].startswith(f"# {name}="), name


def test_what_is_written_reads_back():
    for value in ("1", "a b", "~/x", "#", "$HOME", '"', "\\n", "é", "a=b", " a "):
        assert parse(f"A={spelled(value)}", NAMES).values == {"A": value}


def test_the_reader_opens_nothing():
    source = Path("src/stocks_on_the_move/ui/envfile.py").read_text()
    assert "open(" not in source and "import os" not in source
