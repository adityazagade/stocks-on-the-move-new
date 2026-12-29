"""A file replaced whole, or left as it was; and a file read only if it is one (ADR-042).

Nothing here imports the strategy, so that what the run directory writes,
what the universe saves and what a later run reads of an earlier one's can
share it.
"""

from __future__ import annotations

import errno
import os
import secrets
import stat
from pathlib import Path


def read_regular(path: Path) -> str:
    """The text of the regular file at ``path``; an ``OSError`` for anything else that stands there (ADR-042).

    Opened without following a link at ``path`` and without waiting, and
    looked at before a byte is read. A link, a pipe, a directory and a
    device are refused: what stands in a file's place is never read as the
    file, and a pipe nobody writes to never holds the reader.
    ``FileNotFoundError`` when nothing is there.
    """
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(path))
        with os.fdopen(fd, "rb", closefd=False) as f:
            return f.read().decode("utf-8")
    finally:
        os.close(fd)


def write_atomically(path: Path, text: str, *, newline: str | None = None) -> None:
    """Write ``text`` to a new file beside ``path`` and rename it over ``path`` (ADR-042).

    A write that is cut short leaves ``path`` as it was, never a shorter file
    that still reads. The new file has a name of its own, so two writers at
    once each rename a whole file and the later one stands. ``newline`` is
    the file's, as ``open`` takes it: ``""`` for text that already has the
    line ends it is to keep, which is what the ``csv`` module writes.
    """
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)  # the mode a plain write asks for
    try:
        with os.fdopen(fd, "w", newline=newline) as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
