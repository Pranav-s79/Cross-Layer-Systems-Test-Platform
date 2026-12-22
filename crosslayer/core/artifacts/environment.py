"""Capture the environment a run executed in, for versions.json."""

from __future__ import annotations

import os
import platform
import subprocess
from pathlib import Path
from typing import Any

import crosslayer
from crosslayer.core.errors import ConfigError

BUILD_VARIABLE = "CROSSLAYER_BUILD"
MAX_BUILD_LABEL = 200


def _git(args: list[str], cwd: Path) -> str | None:
    try:
        out = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def git_info(path: Path) -> dict[str, Any] | None:
    """Revision and dirty flag of the repository containing ``path``.

    A dirty tree means the bundle cannot be reproduced from the revision
    alone, so the flag is recorded explicitly.
    """
    # Only report a revision if ``path`` is the repository root. An installed
    # (non-editable) copy in site-packages may sit inside some unrelated
    # repository, whose HEAD would be misreported as CrossLayer's version.
    toplevel = _git(["rev-parse", "--show-toplevel"], path)
    if toplevel is None or Path(toplevel).resolve() != path.resolve():
        return None
    revision = _git(["rev-parse", "HEAD"], path)
    if revision is None:
        return None
    status = _git(["status", "--porcelain"], path)
    return {
        "revision": revision,
        "branch": _git(["rev-parse", "--abbrev-ref", "HEAD"], path),
        "dirty": bool(status),
    }


def build_label() -> str | None:
    """The build of the system under test, as the caller names it (``CROSSLAYER_BUILD``), or None.

    An environment variable, so one setting in a CI job labels every run it
    starts, in worker processes too. It is not part of the config hash: two
    builds tested the same way must stay comparable.
    """
    label = os.environ.get(BUILD_VARIABLE, "").strip()
    if len(label) > MAX_BUILD_LABEL or not label.isprintable():
        raise ConfigError(f"must be at most {MAX_BUILD_LABEL} printable characters", location=BUILD_VARIABLE)
    return label or None


def capture_environment() -> dict[str, Any]:
    source_root = Path(crosslayer.__file__).resolve().parent.parent
    return {
        "build": build_label(),
        "crosslayer_version": crosslayer.__version__,
        "crosslayer_git": git_info(source_root),
        "python": {
            "version": platform.python_version(),
            "implementation": platform.python_implementation(),
        },
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
        },
    }
