"""Which suite experiments a git change can affect.

``crosslayer suite --since-ref REF`` runs an experiment only if a file it
reads changed since ``REF`` (the diff of the working tree against ``REF``,
plus untracked files). An experiment reads:

* its own file, its ``contracts`` files and its ``inputs``;
* the directory of its adapter's source (the whole package);
* the suite file and ``crosslayer/core``, which affect every experiment.

Files an experiment opens by a path inside ``parameters`` are not tracked;
list them under ``inputs``. An experiment whose adapter cannot be located is
always selected, because it cannot be proven unchanged.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Callable, Iterable

from crosslayer.core.adapters.registry import adapter_source_dir
from crosslayer.core.errors import ConfigError
from crosslayer.core.orchestrator.suite import Suite, SuiteEntry, dependency_closure

_CORE_DIR = Path(__file__).resolve().parents[1]


def _git(root: Path, *args: str) -> bytes:
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False)
    except FileNotFoundError:
        raise ConfigError("--since-ref needs git, which is not installed or not on PATH") from None
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", "replace").strip() or f"exit code {done.returncode}"
        raise ConfigError(f"git {args[0]} failed: {detail}", location=str(root))
    return done.stdout


def changed_files(ref: str, start: Path) -> set[Path]:
    """Absolute paths of files that differ from ``ref`` in the repository containing ``start``.

    Includes deleted files and untracked ones that are not ignored.
    """
    if not ref or ref.startswith("-"):
        raise ConfigError(f"--since-ref: {ref!r} is not a git ref")
    root = Path(_git(start, "rev-parse", "--show-toplevel").decode("utf-8").strip())
    try:
        _git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    except ConfigError:
        raise ConfigError(f"--since-ref: unknown git ref {ref!r}", location=str(root)) from None
    names = _git(root, "diff", "--name-only", "--no-renames", "-z", ref, "--").split(b"\0")
    names += _git(root, "ls-files", "--others", "--exclude-standard", "-z").split(b"\0")
    return {(root / n.decode("utf-8")).resolve() for n in names if n}


def _watched(entry: SuiteEntry) -> list[Path]:
    exp = entry.experiment
    files = [*exp.contract_files, *exp.inputs]
    if exp.source_path is not None:
        files.append(exp.source_path)
    return [Path(f).resolve() for f in files]


def _touches(path: Path, changed: Iterable[Path]) -> bool:
    return any(c == path or path in c.parents for c in changed)


def select_changed(
    suite: Suite, changed: set[Path],
    adapter_dir: Callable[[str], Path | None] = adapter_source_dir,
) -> set[str]:
    """Ids of the entries a change can affect, plus everything they depend on."""
    shared = [_CORE_DIR]
    if suite.source_path is not None:
        shared.append(suite.source_path)
    if any(_touches(p, changed) for p in shared):
        return {e.id for e in suite.entries}
    chosen: set[str] = set()
    for entry in suite.entries:
        directory = adapter_dir(entry.experiment.adapter)
        watched = _watched(entry) + ([directory.resolve()] if directory is not None else [])
        if directory is None or any(_touches(p, changed) for p in watched):
            chosen.add(entry.id)
    return dependency_closure(suite, chosen)
