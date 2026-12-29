"""Logging configuration for a run (ADR-015).

Configured at entry by ``main()``, never at import. Only the
``stocks_on_the_move`` logger hierarchy is configured: it runs at DEBUG, the
console handler shows what ``LOG_LEVEL`` asks for, and the per-run file
handler that ``RunArtifacts.attach_log`` adds takes everything. The root
logger is left alone, so third-party libraries still surface warnings
through Python's last-resort handler without flooding the run's file.

Level policy: WARNING for anything skipped or swallowed that a person should
look at; INFO for decisions and totals; DEBUG for per-call and per-symbol
detail; never, at any level, a token, a secret or a Kite response body.

A handler that cannot write a line says so once, by the type of the write's
error, and prints nothing else (ADR-050): Python's own way prints the error
that was being handled when the line was logged, text and all.
"""

from __future__ import annotations

import contextlib
import logging
import sys
from typing import Literal

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

PACKAGE_LOGGER = "stocks_on_the_move"
CONSOLE_FORMAT = "%(asctime)s %(levelname)-8s %(message)s"
FILE_FORMAT = "%(asctime)s %(levelname)-8s %(name)s %(module)s:%(lineno)d %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
_CONSOLE_MARK = "_sotm_console"


class _Guarded:
    """What a handler of the package's does about a line it could not write (ADR-050).

    ``logging`` prints the error of the write with every error before it, and
    then the record's message and arguments. A line is often logged while an
    error is being handled, so the errors before the write's can be Kite's.
    Here the handler says that a line was lost and the type of the write's
    error, the first time only, and nothing of the record or of any error.
    """

    _lost = False

    def handleError(self, record: logging.LogRecord) -> None:  # noqa: N802  (name fixed by logging)
        if self._lost:
            return
        self._lost = True
        error = sys.exception()
        where = getattr(self, "baseFilename", "the console")
        with contextlib.suppress(Exception):
            sys.stderr.write(
                f"--- Logging error: a line for {where} could not be written "
                f"({type(error).__name__ if error is not None else 'no error'}). Later ones are not reported ---\n"
            )


class ConsoleHandler(_Guarded, logging.StreamHandler):
    pass


class RunLogHandler(_Guarded, logging.FileHandler):
    pass


def package_logger() -> logging.Logger:
    return logging.getLogger(PACKAGE_LOGGER)


def console_handler() -> logging.Handler | None:
    """The console handler ``configure_logging`` installed, if any."""
    for handler in package_logger().handlers:
        if getattr(handler, _CONSOLE_MARK, False):
            return handler
    return None


def configure_logging(level: LogLevel | str = "INFO") -> logging.Handler:
    """Route the package's log records to the console at ``level``; the logger itself runs at DEBUG.

    Idempotent: a second call changes the console level and installs nothing new,
    so ``main()`` can log a configuration error before the configured level is known.
    """
    logger = package_logger()
    logger.setLevel(logging.DEBUG)
    handler = console_handler()
    if handler is None:
        handler = ConsoleHandler(sys.stderr)
        handler.setFormatter(logging.Formatter(CONSOLE_FORMAT, DATE_FORMAT))
        setattr(handler, _CONSOLE_MARK, True)
        logger.addHandler(handler)
    handler.setLevel(logging.getLevelNamesMapping()[str(level).upper()])
    return handler


def file_handler(path: str) -> logging.Handler:
    """A DEBUG handler in the per-run format, for ``RunArtifacts.attach_log``."""
    handler = RunLogHandler(path, encoding="utf-8")
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(logging.Formatter(FILE_FORMAT, DATE_FORMAT))
    return handler
