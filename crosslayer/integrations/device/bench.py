"""One run on a bench: flash the device, watch its console, turn the instruments, and leave everything safe."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from crosslayer.core.adapters.base import RunContext
from crosslayer.core.errors import AdapterError
from crosslayer.core.orchestrator.process import _kill_tree, group_kwargs, on_kill
from crosslayer.integrations.compose.stack import _ANSI_RE, DRIVER_LOG, DeadlineExceeded, stamp, unique_name
from crosslayer.integrations.device.config import START, Command, Config, Fault, Step, fill

CONSOLE_LOG = "console.log"
BENCH_LOG = "bench.log"
SAFE_TIMEOUT_S = 30.0
"""For each command that makes the bench safe. It does not count against the experiment's own time."""


class Stream:
    """A running command. Each line it prints is stamped on arrival, stored, and can be waited for."""

    def __init__(self, command: Sequence[str], cwd: Path, log: Path) -> None:
        self.lines: list[str] = []
        self.ended = False
        self._changed = threading.Condition()
        try:
            self.proc = subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         env={**os.environ, "PYTHONUNBUFFERED": "1"}, **group_kwargs())
        except OSError as exc:
            raise AdapterError(f"cannot start {command[0]!r}: {exc}") from None
        self._reader = threading.Thread(target=self._read, args=(log,), daemon=True)
        self._reader.start()

    def _read(self, log: Path) -> None:
        assert self.proc.stdout is not None
        try:
            with log.open("a", encoding="utf-8", newline="\n") as out:
                for raw in self.proc.stdout:
                    now = time.time_ns()
                    text = _ANSI_RE.sub("", raw.decode("utf-8", "replace").rstrip("\r\n")).replace("\r", " ")
                    out.write(f"{stamp(now)} {text}\n")
                    out.flush()
                    with self._changed:
                        self.lines.append(text)
                        self._changed.notify_all()
        finally:
            with self._changed:
                self.ended = True
                self._changed.notify_all()

    def find(self, pattern: re.Pattern[str], start: int, timeout_s: float) -> tuple[str, int]:
        """Wait for a line from number ``start`` on. The outcome (ok, failed, timeout) and the number after the last line looked at."""
        end = time.monotonic() + timeout_s
        with self._changed:
            while True:
                while start < len(self.lines):
                    start += 1
                    if pattern.search(self.lines[start - 1]):
                        return "ok", start
                if self.ended:
                    return "failed", start
                if (left := end - time.monotonic()) <= 0:
                    return "timeout", start
                self._changed.wait(left)

    def wait(self, timeout_s: float) -> bool:
        """True if it ended by then."""
        with self._changed:
            return self._changed.wait_for(lambda: self.ended, timeout_s)

    def finish(self, timeout_s: float) -> int | None:
        """The exit code, or None if it was killed because its time ran out."""
        ended = self.wait(timeout_s)
        if not ended:
            _kill_tree(self.proc)
        self._reader.join(10)
        code = self.proc.wait(10)
        return code if ended else None


class Bench:
    def __init__(self, ctx: RunContext, config: Config, variables: Mapping[str, str], faults: Sequence[Fault]) -> None:
        self.raw_dir, self.cwd, self.config, self.faults = ctx.raw_dir, ctx.base_dir, config, faults
        self.values = {**variables, "python": sys.executable, "run": unique_name(ctx)}
        self.deadline = time.monotonic() + ctx.timeout_s
        self._applied: list[Fault] = []
        self._console: Stream | None = None
        self._busy: Stream | None = None
        self._cursor = 0
        self._closing = threading.Lock()
        self._safe: threading.Thread | None = None
        self._problems: list[str] = []

    def remaining(self) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise DeadlineExceeded
        return left

    def prepare(self, commands: Sequence[Command], what: str, timeout_s: float | None = None) -> None:
        for command in commands:
            self._must(command, what, timeout_s)

    def _must(self, command: Command, what: str, timeout_s: float | None = None, values: Mapping[str, str] = {}) -> None:
        """Run a command of the bench, not of the test: if it fails there is nothing to judge."""
        filled = fill(command, {**self.values, **values})
        stream = Stream(filled, self.cwd, self.raw_dir / BENCH_LOG)
        self._busy = stream
        code = stream.finish(self.remaining() if timeout_s is None else timeout_s)
        if code is None:
            if timeout_s is None:
                raise DeadlineExceeded
            raise AdapterError(f"{what}: {filled[0]} did not finish within {timeout_s:g} s")
        if code:
            raise AdapterError(f"{what}: {' '.join(filled[:4])} ... failed with exit code {code}: {' / '.join(stream.lines[-3:])[-600:]}")

    # -- a run ----------------------------------------------------------------------------

    def run(self) -> None:
        for log in (CONSOLE_LOG, *(s.artifact for s in self.config.steps if s.command is not None)):
            (self.raw_dir / log).touch()  # whatever is never reached leaves an empty log
        with (self.raw_dir / DRIVER_LOG).open("w", encoding="utf-8", newline="\n") as driver, on_kill(self._make_safe):
            self._driver = driver
            try:
                for fault in self.faults:  # an earlier run may have been killed before it could do this
                    if not fault.instrument.starts_safe:
                        self._must(fault.instrument.restore, f"instrument {fault.instrument.name!r}", SAFE_TIMEOUT_S)
                self.prepare(self.config.flash, "flash")
                self._console = Stream(fill(self.config.console, self.values), self.cwd, self.raw_dir / CONSOLE_LOG)
                if self.config.reset is not None:
                    self._must(self.config.reset, "reset")
                self._inject(START)
                for step in self.config.steps:
                    self._lift_before(step.name)
                    self._step(step)
                    self._inject(step.name)
                if self._console.ended:
                    self._record("console.ended", exit_code=self._console.proc.wait(10))
            finally:
                self._make_safe()

    def _record(self, kind: str, **fields: Any) -> None:
        self._driver.write(json.dumps({"time_ns": time.time_ns(), "event": kind, **fields}, sort_keys=True) + "\n")
        self._driver.flush()

    def _step(self, step: Step) -> None:
        assert self._console is not None
        self._record("step.started", step=step.name)
        started, code = time.monotonic(), None
        limit = min(step.timeout_s if step.wait_s is None else step.wait_s, self.remaining())
        if step.until is not None:
            outcome, self._cursor = self._console.find(step.until, self._cursor, limit)
        elif step.wait_s is not None:
            outcome = "failed" if self._console.wait(limit) else "ok"
        else:
            assert step.command is not None
            code = Stream(fill(step.command, self.values), self.cwd, self.raw_dir / step.artifact).finish(limit)
            outcome = "timeout" if code is None else "failed" if code else "ok"
        self.remaining()  # the run's deadline, rather than the step's own limit?
        self._record("step.finished", step=step.name, outcome=outcome, exit_code=code,
                     duration_ms=round((time.monotonic() - started) * 1000, 3))

    # -- instruments ----------------------------------------------------------------------

    def _inject(self, moment: str) -> None:
        for fault in self.faults:
            if fault.after == moment:
                with self._closing:
                    if self._safe is not None:
                        raise AdapterError("the run was stopped")
                    self._applied.append(fault)  # first, so that a command that half worked is undone too
                self._must(fault.instrument.set, f"instrument {fault.instrument.name!r}", values=fault.values)
                self._record("fault.applied", instrument=fault.instrument.name, values=dict(fault.values))

    def _lift_before(self, step: str) -> None:
        for fault in [f for f in self._applied if f.until == step]:
            self._must(fault.instrument.restore, f"instrument {fault.instrument.name!r}", SAFE_TIMEOUT_S)
            self._applied.remove(fault)
            self._record("fault.lifted", instrument=fault.instrument.name)

    def _make_safe(self) -> None:
        """Leave the bench safe, once, whoever asks. In a thread of its own, so that a second Ctrl+C cannot
        stop it half way: Python waits for the thread before it exits."""
        with self._closing:
            if self._safe is None:
                self._safe = threading.Thread(target=self._restore_all)
                self._safe.start()
        self._safe.join()
        if self._problems:
            raise AdapterError("; ".join(self._problems))

    def _restore_all(self) -> None:
        """Restore every instrument that is still set, stop the device and its console. Tries all of it whatever fails."""
        if self._busy is not None:
            self._busy.finish(0)  # it may be setting an instrument at this moment
        for fault in reversed(self._applied):
            if not fault.instrument.starts_safe:
                self._try(fault.instrument.restore, f"instrument {fault.instrument.name!r} may still be set, check the bench")
        for command in self.config.stop:
            self._try(command, "stop")
        if self._console is not None:
            self._console.finish(0)

    def _try(self, command: Command, what: str) -> None:
        for attempt in (1, 2):
            try:
                self._must(command, what, SAFE_TIMEOUT_S)
                return
            except Exception as exc:  # noqa: BLE001 - whatever it is, the other instruments come next
                problem = str(exc)
        self._problems.append(problem)
