"""A file replaced whole, or left as it was (ADR-042).

The one helper here imports nothing of the strategy, so that what the run
directory writes and what the universe saves can share it.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path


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
