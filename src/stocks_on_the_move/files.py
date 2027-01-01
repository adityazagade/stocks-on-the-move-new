"""A file replaced whole, or left as it was; a file read only if it is one (ADR-042); and a lock on a file.

Nothing here imports the strategy, so that what the run directory writes,
what the universe saves and what a later run reads of an earlier one's can
share it.
"""

from __future__ import annotations

import errno
import fcntl
import os
import secrets
import stat
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

LOCK_WAIT_S = 10.0  # how long a lock held by another is waited for; after that the caller is told


def read_regular(path: Path, *, through_links: bool = False) -> str:
    """The text of the regular file at ``path``; an ``OSError`` for anything else that stands there (ADR-042).

    Opened without following a link at ``path`` and without waiting, and
    looked at before a byte is read. A link, a pipe, a directory and a
    device are refused: what stands in a file's place is never read as the
    file, and a pipe nobody writes to never holds the reader.
    ``FileNotFoundError`` when nothing is there. ``through_links`` reads
    what a link points at, and that has to be a regular file (ADR-053).
    """
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | (0 if through_links else os.O_NOFOLLOW))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(path))
        with os.fdopen(fd, "rb", closefd=False) as f:
            return f.read().decode("utf-8")
    finally:
        os.close(fd)


def write_atomically(
    path: Path,
    text: str,
    *,
    newline: str | None = None,
    mode: int = 0o666,
    exact: bool = False,
    encoding: str | None = None,
    last_look: Callable[[], None] | None = None,
) -> None:
    """Write ``text`` to a new file beside ``path`` and rename it over ``path`` (ADR-042).

    A write that is cut short leaves ``path`` as it was, never a shorter file
    that still reads. The new file has a name of its own, so two writers at
    once each rename a whole file and the later one stands. ``newline`` is
    the file's, as ``open`` takes it: ``""`` for text that already has the
    line ends it is to keep, which is what the ``csv`` module writes.
    ``mode`` is the new file's, less the umask unless it is to be ``exact``;
    the default is what a plain write asks for. So is ``encoding``'s, which
    is the locale's. ``last_look`` is called when the new file is whole, and
    what it raises leaves ``path`` as it was. The rename is the last step, so
    an error always means that nothing was replaced.
    """
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "w", newline=newline, encoding=encoding) as f:
            if exact:
                os.fchmod(f.fileno(), mode)
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if last_look is not None:
            last_look()
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


@contextmanager
def locked(path: Path, *, shared: bool = False) -> Iterator[None]:
    """Hold the lock file at ``path`` for the block: one holder at a time, in this process or another (ADR-042).

    ``shared`` holders go together, and none of them goes with one that
    holds it alone (ADR-053). The wait is bounded, so a run never hangs on
    one that is stuck: past ``LOCK_WAIT_S`` it raises ``TimeoutError``,
    which is an ``OSError``. The lock goes when the file is closed, and so
    when its holder dies.
    """
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        deadline = time.monotonic() + LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"{path.name} is held by another run") from None
                time.sleep(0.02)
        yield
    finally:
        os.close(fd)
