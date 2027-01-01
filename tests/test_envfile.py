"""The console's reader of ``.env`` and the text it writes (ADR-061): line by line, and held against uv's reading."""

from __future__ import annotations

import json
import os
import random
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
    ("A=b  # a remark, (with) $signs", "b"),
    ("A=b\t# c", "b"),
    ("A='a # b'", "a # b"),
    ("A='a \"b\" $HOME ${X} é “q”'", 'a "b" $HOME ${X} é “q”'),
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
    for end in ("\n", "\r\n", *([""] if line == line.rstrip() else [])):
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


# ADR-063: each looks right, and uv loses a setting over it. With the words that the message has.
OTHERWISE = [
    (b"RUNS_DIR='cash\\'\nALLOW_KITE_EXECUTION=0\n", "line 1 has a backslash in its value"),
    (b"RISK_FACTOR=0.002  # owner's setting\nALLOW_KITE_EXECUTION=0\n", "line 1 has a quote mark or a backslash in"),
    (b'RISK_FACTOR=0.002  # the "old one\nALLOW_KITE_EXECUTION=0\n', "line 1 has a quote mark or a backslash in"),
    (b"ALLOW_KITE_EXECUTION=0 ", "line 1 is the last, ends in white space"),
    (b"ALLOW_KITE_EXECUTION=0\t", "line 1 is the last, ends in white space"),
    (b"ALLOW_KITE_EXECUTION=0  # paper\xc2\xa0", "line 1 is the last, ends in white space"),
]


@pytest.mark.parametrize(("body", "said"), OTHERWISE)
def test_a_line_that_uv_reads_otherwise_than_it_looks_is_refused_by_its_kind(body, said):
    with pytest.raises(EnvFileError) as refused:
        parse(body.decode(), NAMES)
    assert str(refused.value).startswith(said) and "owner" not in str(refused.value)
    for end in ("\n", "\r\n"):  # the white space does no harm in front of an end
        if "the last" in said:
            assert parse(body.decode() + end, NAMES).values == {"ALLOW_KITE_EXECUTION": "0"}


@pytest.mark.parametrize("last", [" ", "\t", "  ", "\u00a0"])
def test_a_last_line_of_white_space_and_nothing_else_is_refused_and_a_comment_is_not(last):
    with pytest.raises(EnvFileError, match="^line 2 "):
        parse(f"A=1\n{last}", NAMES)
    for comment in ("# it's \\ a remark", "  # one"):
        assert parse(f"A=1\n{comment}{last}", NAMES).values == {"A": "1"}
    for blank in ("", " \n", "\t\r\n"):
        assert parse(f"A=1\n{blank}", NAMES).values == {"A": "1"}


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


with_uv = pytest.mark.skipif(shutil.which("uv") is None, reason="uv is what this is held against")


def read_by_uv(file: Path, text: str | bytes) -> tuple[dict[str, str], str]:
    """What a command that ``uv run --env-file`` starts finds of the file's names, and what uv says of the file."""
    file.write_bytes(text if isinstance(text, bytes) else text.encode())
    shows = "import json, os; print(json.dumps(dict(os.environ)))"
    uv = ["uv", "run", "--no-project", "--offline", "--python", sys.executable, "--env-file", str(file)]
    env = {name: os.environ[name] for name in ("PATH", "HOME") if name in os.environ}
    bare = ["uv", "run", "--no-project", "--offline", "--python", sys.executable]
    with_it, without = (
        subprocess.run([*start, "python", "-c", shows], capture_output=True, text=True, env=env, cwd=file.parent)
        for start in (uv, bare)
    )
    assert with_it.returncode == 0 and without.returncode == 0, with_it.stderr + without.stderr
    had = json.loads(without.stdout)
    return {name: value for name, value in json.loads(with_it.stdout).items() if name not in had}, with_it.stderr


@with_uv
def test_uv_reads_what_is_accepted_in_the_same_way(tmp_path):
    """ADR-061: the one loader and uv agree on every line the console takes."""
    lines = [f"{line.replace('A', f'T_{n}', 1)}\n" for n, (line, value) in enumerate(READ) if value is not None]
    lines += ["# it's a \"comment\n", " \t\r\n", "# a\rT_NOT=1\n", "T_CRLF=x\r\n", "T_CRLF_Q='x y'\r\n", "export=1\n"]
    lines += ["T_BLANKS=x \t\n", "T_BLANKS_CRLF=x \r\n", "T_ODD=1  # paper\u00a0\n", "T_LAST=x"]
    read, said = read_by_uv(tmp_path / "all.env", "".join(lines))
    assert read == parse("".join(lines), NAMES).values and "warning" not in said


@with_uv
@pytest.mark.parametrize("body", [body for body, _ in OTHERWISE])
def test_uv_does_lose_what_is_refused_for_that(tmp_path, body):
    """ADR-063's reason, and the setting lost decides paper or live. CI takes the newest uv, and one that reads the
    line as it looks is no fault here: the refusal is then only more than is needed."""
    read, said = read_by_uv(tmp_path / "one.env", body)
    if read.get("ALLOW_KITE_EXECUTION") == "0" and "warning" not in said:
        pytest.skip("this uv reads the line as it looks: ADR-063 can be looked at again")
    assert "ALLOW_KITE_EXECUTION" not in read and "Failed to parse" in said


BITS = ["a", "b", " ", "  ", "\t", "'", '"', "#", "\\", "$", "=", "~", "é", "{", "x y", "it's", "%", "\r"]
BITS += ["\u00a0", "\u0085", "\u2003", "\u2028", "\u3000", "\ufeff"]


def _made_at_random(seed: int, lines: int) -> str:
    """A file of lines that ``parse`` takes, blanks and comments among them, and the last without an end."""
    rng = random.Random(seed)
    whole: list[str] = []
    while len(whole) <= lines:
        body, kind = "".join(rng.choice(BITS) for _ in range(rng.randint(0, 9))), rng.random()
        if kind < 0.12:
            line = rng.choice(["", " ", "\t", "  "]) + "#" + body
        elif kind < 0.2:
            line = rng.choice(["", " ", "  ", "\t"])
        else:
            line = rng.choice(["", "  ", "export ", "\t"]) + f"T_{len(whole)}" + rng.choice(["=", " = ", "=  "]) + body
        line += "" if len(whole) == lines else rng.choice(["\n", "\r\n"])
        try:
            parse(line, ())
        except EnvFileError:
            continue
        whole.append(line)
    return "".join(whole)


@with_uv
def test_uv_reads_files_made_at_random_as_the_console_does(tmp_path):
    for seed, lines in [(1, 800), *((seed, 3) for seed in range(2, 14))]:
        text = _made_at_random(seed, lines)
        read, said = read_by_uv(tmp_path / f"{seed}.env", text)
        assert read == parse(text, ()).values and "warning" not in said, seed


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
        ({"CASHFLOW_NOTE": "a\\"}, "", None),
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
    for value in ("1", "a b", "~/x", "#", "$HOME", '"', "é", "a=b", " a "):
        assert parse(f"A={spelled(value)}", NAMES).values == {"A": value}


def test_the_reader_opens_nothing():
    source = Path("src/stocks_on_the_move/ui/envfile.py").read_text()
    assert "open(" not in source and "import os" not in source
