"""The text of one ``.env``: what it says, and the same text with some of its settings changed (ADR-061, ADR-063).

The console is the file's one loader, so it takes only the lines that it and
uv are sure to read alike, and refuses the whole file for any other. Nothing
here opens or writes a file, and no message repeats a line: a line can hold a
credential.

Three kinds of line look right and are not read by uv as they look: it goes on
into the next line, or loses the last, and starts the command all the same
with what is left. Those are refused with a message of their own.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Mapping
from dataclasses import dataclass

_BARE = r"[A-Za-z0-9_./:,+@%~=-]+"
_LINE = re.compile(
    rf"""[ \t]*(?:export[ \t]+)?(?P<name>[A-Za-z_][A-Za-z0-9_]*)[ \t]*=[ \t]*
    (?P<value> (?P<bare>{_BARE}) | '(?P<single>[^']*)' | "(?P<double>[^"\\$]*)" )?
    (?: [ \t]*$ | (?:(?<=[ \t])|[ \t]+)(?P<comment>\#.*)$ )""",
    re.VERBOSE | re.DOTALL,
)
_BLANK_OR_COMMENT = re.compile(r"[ \t]*(?:#.*)?$", re.DOTALL)
_COMMENT_MARK = re.compile(r"[ \t]*#[ \t]*")


class EnvFileError(ValueError):
    """The file is not one that the console reads, or the change not one that it writes. Says where, never what."""


@dataclass(frozen=True)
class Line:
    """One line of the file as it stands there, its end included. ``name`` is ``None`` for a blank and a comment."""

    text: str
    name: str | None = None
    value: str = ""
    at: tuple[int, int] = (0, 0)  # where in ``text`` the value stands, its quotes included


@dataclass(frozen=True)
class EnvText:
    lines: tuple[Line, ...]

    @property
    def values(self) -> dict[str, str]:
        return {line.name: line.value for line in self.lines if line.name is not None}

    @property
    def text(self) -> str:
        return "".join(line.text for line in self.lines)


def misspelled(name: str, settings: Collection[str]) -> bool:
    """Whether ``Settings`` would take ``name`` for one of ``settings``, and a child's overlay would not.

    ``Settings`` reads names without regard to case, and of two spellings the
    later one wins: a ``plan_only=0`` can undo the ``PLAN_ONLY=1`` of a plan.
    """
    proper = name.lower().upper()
    return proper in settings and name != proper


def _has_control(value: str) -> bool:
    return any(unicodedata.category(char) == "Cc" for char in value)


def _split(text: str) -> list[str]:
    """The lines, each with its end. Only LF ends one, as it does for uv."""
    return re.findall(r"[^\n]*\n|[^\n]+", text)


def _body(line: str) -> str:
    """A line without its end, LF or CRLF."""
    return line.removesuffix("\n").removesuffix("\r") if line.endswith("\n") else line


def _assignment(body: str) -> re.Match[str] | None:
    """The line as ``NAME=value``, where it is written as one."""
    found = _LINE.match(body)
    if found is None or _has_control(found["single"] or "") or _has_control(found["double"] or ""):
        return None
    return found


def _read_otherwise(found: re.Match[str] | None, body: str, *, ended: bool) -> str | None:
    """Why uv would not read a line as it looks (ADR-063), or ``None`` where it does."""
    if not ended and body[-1:].isspace():
        return "is the last, ends in white space and has no line end, and uv would lose it: take the white space away"
    if found is not None and "\\" in (found["single"] or ""):
        return "has a backslash in its value, and uv can read on into the next line: a value has none"
    if found is not None and re.search(r"""['"\\]""", found["comment"] or ""):
        return (
            "has a quote mark or a backslash in the comment behind its value, and uv can read on into the next line: "
            "put the comment on a line of its own"
        )
    return None


def parse(text: str, settings: Collection[str]) -> EnvText:
    """Every line of the file, or ``EnvFileError`` for the first that is not read. No part of such a file is used."""
    lines: list[Line] = []
    given: dict[str, int] = {}
    for number, line in enumerate(_split(text), start=1):
        body, ended = _body(line), line.endswith("\n")
        blank = _BLANK_OR_COMMENT.match(body) is not None
        found = None if blank else _assignment(body)
        if not (blank and "#" in body) and (why := _read_otherwise(found, body, ended=ended)):
            raise EnvFileError(f"line {number} {why}")
        if blank:
            lines.append(Line(line))
            continue
        if found is None:
            raise EnvFileError(f"line {number} is not one the console reads: give NAME=value, or put it in quotes")
        name = found["name"]
        if misspelled(name, settings):
            raise EnvFileError(f"line {number} has a setting's name in other than capitals")
        if name in given:
            raise EnvFileError(f"line {number} gives a name that line {given[name]} gives as well")
        given[name] = number
        value = found["bare"] or found["single"] or found["double"] or ""
        at = found.span("value") if found["value"] is not None else (found.end("name"), found.end("name"))
        if found["value"] is None:  # nothing after the "=": a value would stand right behind it
            after = body.index("=", found.end("name")) + 1
            at = (after, after)
        lines.append(Line(line, name, value, at))
    return EnvText(tuple(lines))


CANNOT_BE_WRITTEN = "a single quote, a backslash, a line's end and a control character cannot be written"


def can_be_written(value: str) -> bool:
    return not ("'" in value or "\\" in value or _has_control(value))


def spelled(value: str) -> str:
    """A value as it is written: as it is where that reads back, else in single quotes."""
    if re.fullmatch(_BARE, value):
        return value
    if not can_be_written(value):
        raise EnvFileError(f"{CANNOT_BE_WRITTEN} and the value is not written")
    return f"'{value}'"


def _commented(lines: list[Line], name: str) -> int | None:
    """Where ``# NAME=...`` stands: the setting's own place, kept by a file made from ``.env.example``.

    One that would be a line of its own comes before one that only begins so,
    which can be a sentence, or a default that wants quotes.
    """
    begins = None
    for i, line in enumerate(lines):
        mark = _COMMENT_MARK.match(line.text)
        if line.name is not None or mark is None:
            continue
        rest = _body(line.text)[mark.end() :]
        if re.match(rf"{re.escape(name)}[ \t]*=", rest) is None:
            continue
        if _assignment(rest) is not None:
            return i
        begins = i
    return begins


def changed(before: EnvText, changes: Mapping[str, str | None], settings: Collection[str]) -> EnvText:
    """The file with each name of ``changes`` given its value, or taken out where that is ``None``.

    A name the file has keeps its line, its place and its comment. A new one
    goes under its own commented line, or else at the end. Every other byte
    stays. The result is read back before it is returned.
    """
    lines = list(before.lines)
    end = "\r\n" if lines and lines[0].text.endswith("\r\n") else "\n"
    for name, value in changes.items():
        place = next((i for i, line in enumerate(lines) if line.name == name), None)
        if value is None:
            if place is not None:
                del lines[place]
            continue
        if place is not None:
            line = lines[place]
            start, stop = line.at
            lines[place] = Line(line.text[:start] + spelled(value) + line.text[stop:], name, value)
            continue
        own = _commented(lines, name)
        above = own if own is not None else len(lines) - 1
        if lines and not lines[above].text.endswith("\n"):
            lines[above] = Line(lines[above].text + end, lines[above].name, lines[above].value, lines[above].at)
        lines.insert(above + 1, Line(f"{name}={spelled(value)}{end}", name, value))
    after = parse("".join(line.text for line in lines), settings)
    wanted = {**before.values, **{name: value for name, value in changes.items() if value is not None}}
    for name, value in changes.items():
        if value is None:
            wanted.pop(name, None)
    if after.values != wanted:
        raise EnvFileError("the changed file does not read back as it was meant to, and is not written")
    return after
