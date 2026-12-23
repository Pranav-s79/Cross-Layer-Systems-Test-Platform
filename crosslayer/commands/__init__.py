"""CLI commands that live outside ``cli.py``, one module per group.

Each module defines ``register(sub)``, which adds its subcommands to the
``crosslayer`` parser and sets ``func`` to a handler that takes the parsed
arguments and returns an exit code. Heavy imports belong inside the handlers:
every module here is imported on every invocation.
"""

from __future__ import annotations

import argparse
from importlib import import_module

MODULES: tuple[str, ...] = (
    "jobs",
    "kpi",
    "learn",
    "merge",
    "monitor",
    "rejudge",
    "requirements",
    "sandbox",
    "service",
    "shrink",
    "sign",
    "triage",
)


def register_all(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    for name in MODULES:
        import_module(f"{__name__}.{name}").register(sub)
