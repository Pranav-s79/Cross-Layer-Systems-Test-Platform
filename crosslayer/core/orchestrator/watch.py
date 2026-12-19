"""Re-run an experiment when its files change (``crosslayer run --watch``).

The loop is generic: it knows nothing about experiments, only a ``run_once`` callable and a list
of files to poll.  The caller injects ``wait`` so tests drive it without sleeping.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from crosslayer.core.errors import ConfigError

POLL_SECONDS = 1.0

Signature = dict[Path, tuple[int, int] | None]


@dataclass(frozen=True)
class WatchRun:
    """What one run reports back to the loop."""

    exit_code: int
    summary: str
    verdicts: dict[str, str] = field(default_factory=dict)  # contract id -> verdict


def _expand(paths: Iterable[Path]) -> list[Path]:
    files: set[Path] = set()
    for path in paths:
        if path.is_dir():
            files.update(p for p in path.rglob("*") if p.is_file())
        else:
            files.add(path)
    return sorted(files)


def snapshot(paths: Iterable[Path]) -> Signature:
    """``(mtime_ns, size)`` per file; ``None`` for a file that is missing or unreadable."""
    state: Signature = {}
    for path in _expand(paths):
        try:
            st = path.stat()
        except OSError:
            state[path] = None
        else:
            state[path] = (st.st_mtime_ns, st.st_size)
    return state


def verdict_changes(before: dict[str, str], after: dict[str, str]) -> list[str]:
    """One line per contract whose verdict differs from the previous run."""
    lines = []
    for cid in sorted(before.keys() | after.keys()):
        old, new = before.get(cid), after.get(cid)
        if old != new:
            lines.append(f"  {cid}: {old or '(new)'} -> {new or '(removed)'}")
    return lines


def watch(
    run_once: Callable[[], WatchRun],
    watched: Callable[[], Iterable[Path]],
    *,
    wait: Callable[[], bool],
    emit: Callable[[str], None] = print,
    config_error_code: int = 4,
) -> int:
    """Run, then re-run whenever a watched file changes; return the last run's exit code.

    ``wait`` blocks for one poll interval and returns False to stop watching.  ``watched`` is
    asked again after every run, so a run that adds a contract file starts watching it.  A
    ``ConfigError`` from ``run_once`` is printed and watching continues; ``KeyboardInterrupt``
    ends the loop.  The first run is not special: a config error there is also printed.
    """
    code = config_error_code
    previous: dict[str, str] = {}
    try:
        while True:
            try:
                run = run_once()
            except ConfigError as exc:
                code = config_error_code
                emit(f"config error: {exc}")
                emit("waiting for a change")
            else:
                code = run.exit_code
                emit(run.summary)
                changed = verdict_changes(previous, run.verdicts) if previous else []
                if changed:
                    emit("changed since the previous run:")
                    for line in changed:
                        emit(line)
                previous = run.verdicts
            seen = snapshot(watched())
            while True:
                if not wait():
                    return code
                if snapshot(watched()) != seen:
                    break
    except KeyboardInterrupt:
        return code
