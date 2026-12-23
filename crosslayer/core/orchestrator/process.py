"""Run a system-under-test process with a hard timeout.

The child gets its own process group (POSIX session / Windows process group)
so a timeout kills the whole tree, including any helpers it spawned. Plain
``subprocess.run(timeout=...)`` only kills the direct child.

Durations use ``time.monotonic()``: wall-clock time can jump (NTP, DST) and
would corrupt timing measurements.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence


@dataclass
class ProcessResult:
    command: list[str]
    exit_code: int | None
    timed_out: bool
    duration_s: float
    error: str | None = None
    """Set when the process could not be started."""


def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if proc.poll() is None:
        proc.kill()


_RUNNING: set[subprocess.Popen[bytes]] = set()
_STARTING = threading.Lock()
_ON_KILL: dict[object, Callable[[], None]] = {}


def group_kwargs() -> dict[str, Any]:
    """``Popen`` arguments that give a process its own group, so that its whole tree can be killed."""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}  # type: ignore[attr-defined]
    return {"start_new_session": True}


@contextlib.contextmanager
def on_kill(callback: Callable[[], None]) -> Iterator[None]:
    """While open, ``kill_running`` also calls ``callback``: for what a dead process leaves behind, such as a
    container or a power supply at the wrong voltage. It must not use ``run_process``."""
    key = object()
    _ON_KILL[key] = callback
    try:
        yield
    finally:
        del _ON_KILL[key]


def kill_running() -> None:
    """Kill every process tree ``run_process`` is waiting for, and see it gone, for a caller about to exit itself.

    A simulator is in its own process group, so it would outlive its parent and
    keep using whatever it holds. The lock is never released: nothing may start any more.
    """
    _STARTING.acquire()
    for proc in list(_RUNNING):
        _kill_tree(proc)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
    for callback in list(_ON_KILL.values()):
        with contextlib.suppress(Exception):  # nobody is left to tell, and the others must still run
            callback()


def run_process(
    command: Sequence[str],
    *,
    cwd: Path,
    timeout_s: float,
    stdout_path: Path,
    stderr_path: Path,
    env_overrides: Mapping[str, str] | None = None,
) -> ProcessResult:
    env = dict(os.environ)
    if env_overrides:
        env.update(env_overrides)

    stdout_path.parent.mkdir(parents=True, exist_ok=True)
    stderr_path.parent.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    with stdout_path.open("wb") as out, stderr_path.open("wb") as err:
        try:
            with _STARTING:
                proc = subprocess.Popen(
                    list(command),
                    cwd=cwd,
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=err,
                    env=env,
                    **group_kwargs(),
                )
                _RUNNING.add(proc)
        except OSError as exc:
            return ProcessResult(list(command), None, False, time.monotonic() - start, error=str(exc))

        try:
            exit_code: int | None = proc.wait(timeout=timeout_s)
            timed_out = False
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            exit_code = None
            timed_out = True
        finally:
            _RUNNING.discard(proc)

    return ProcessResult(list(command), exit_code, timed_out, time.monotonic() - start)
