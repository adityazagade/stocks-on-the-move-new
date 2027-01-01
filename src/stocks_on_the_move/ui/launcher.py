"""The console's children (ADR-060): one run at a time and one update of NSE's files at a time.

The console never sets ``ALLOW_KITE_EXECUTION``, ``KILL_SWITCH``, ``FORCE_RESIZE``,
``ENV_CASHFLOW`` or ``TRADING_WEEKDAY``. A run receives the environment of the
console's configuration (ADR-061) and ``PLAN_ONLY`` alone, so a booking run is
exactly what that environment says it is, and the Kite login happens in the
child as it does from the shell (ADR-005). An update gets nothing beside the
environment. It
has a place of its own, so that it never holds a run back; what holds an
update back is the route's to say.
"""

from __future__ import annotations

import re
import subprocess
import sys
import threading
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from stocks_on_the_move.context import ist_now

OVERLAY: dict[str, dict[str, str]] = {"plan": {"PLAN_ONLY": "1"}, "book": {"PLAN_ONLY": "0"}}
DEFAULT_COMMAND: tuple[str, ...] = (sys.executable, "-m", "stocks_on_the_move")
UPDATE_COMMAND: tuple[str, ...] = (sys.executable, "-m", "stocks_on_the_move.nse_history", "update")
KEEP_LINES = 400  # of the child's output, the last this many are shown
LAST_WORDS = 2.0  # seconds to wait for what an ended child said last
# What a run says once it has a directory (ADR-006). It is written as RUNS_DIR is, so by default from where the command
# was started; a child is started where the console was.
NAMES_ITS_RUN = re.compile(r"Run artifacts → (?P<path>.+)$")


class LauncherBusy(RuntimeError):
    """A child of the same kind is still running; the console starts one of each at a time."""


@dataclass(frozen=True)
class Seen:
    """A child as it was at one moment. A page is made from one of these, so that its parts agree with each other."""

    mode: str
    label: str
    runs_dir: Path
    started: datetime
    lines: tuple[str, ...]
    returncode: int | None
    run_path: Path | None = None  # the directory of the run it made, where it said so

    @property
    def running(self) -> bool:
        return self.returncode is None


@dataclass
class Child:
    mode: str  # plan | book | update
    label: str  # what it was started as, and where: both can be changed once it has ended
    runs_dir: Path
    started: datetime
    process: subprocess.Popen[str] = field(repr=False)
    lines: deque[str] = field(default_factory=lambda: deque(maxlen=KEEP_LINES))
    pump: threading.Thread | None = field(default=None, repr=False)
    run_path: Path | None = None  # kept as the line comes by: later lines push it out of ``lines`` (ADR-064)

    @property
    def returncode(self) -> int | None:
        return self.process.poll()

    @property
    def running(self) -> bool:
        return self.process.poll() is None

    def seen(self) -> Seen:
        """The child now. Of one that has ended, with its last lines: nothing asks for them again.

        They are waited for once and not for ever: a browser that the child
        opened can hold the pipe open long after it.
        """
        code, pump = self.process.poll(), self.pump
        if code is not None and pump is not None:
            pump.join(LAST_WORDS)
            self.pump = None
        return Seen(self.mode, self.label, self.runs_dir, self.started, tuple(self.lines), code, self.run_path)

    def wait(self, timeout: float | None = None) -> int:
        """Block until the child exits and its output is fully copied; the exit code."""
        code, pump = self.process.wait(timeout), self.pump
        if pump is not None:
            pump.join(timeout)
        return code


class Launcher:
    """Starts the children; ``current`` is the run started last and ``update`` the update, running or finished."""

    def __init__(
        self,
        command: Sequence[str] = DEFAULT_COMMAND,
        *,
        update_command: Sequence[str] = UPDATE_COMMAND,
        now: Callable[[], datetime] = ist_now,
    ) -> None:
        self._command = list(command)
        self._update_command = list(update_command)
        self._now = now
        self._lock = threading.Lock()
        self.current: Child | None = None
        self.update: Child | None = None

    @property
    def busy(self) -> bool:
        return self.current is not None and self.current.running

    @property
    def updating(self) -> bool:
        return self.update is not None and self.update.running

    def start(self, mode: str, environment: Mapping[str, str], *, label: str, runs_dir: Path) -> Child:
        overlay = OVERLAY.get(mode)
        if overlay is None:
            raise ValueError(f"mode must be one of {sorted(OVERLAY)}, not {mode!r}")
        with self._lock:
            if self.busy:
                raise LauncherBusy("a run is already going")
            self.current = self._spawn(self._command, {**environment, **overlay}, mode, label, runs_dir)
            return self.current

    def start_update(self, environment: Mapping[str, str], *, runs_dir: Path) -> Child:
        with self._lock:
            if self.updating:
                raise LauncherBusy("an update is already going")
            self.update = self._spawn(self._update_command, environment, "update", "Update", runs_dir)
            return self.update

    def _spawn(
        self, command: list[str], environment: Mapping[str, str], mode: str, label: str, runs_dir: Path
    ) -> Child:
        process = subprocess.Popen(
            command,
            env=dict(environment),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        child = Child(mode, label, runs_dir, self._now(), process)
        child.pump = threading.Thread(target=_pump, args=(child,), daemon=True, name="console-child-output")
        child.pump.start()
        return child


def _pump(child: Child) -> None:
    """Copy the child's output into its ring buffer until the pipe closes."""
    assert child.process.stdout is not None
    with child.process.stdout as out:
        for line in out:
            child.lines.append(line.rstrip("\n"))
            if child.run_path is None and (named := NAMES_ITS_RUN.search(line.rstrip())):
                child.run_path = Path(named["path"])
    child.process.wait()
