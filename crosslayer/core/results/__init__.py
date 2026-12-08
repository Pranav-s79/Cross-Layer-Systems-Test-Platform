"""Results store: a SQLite index over run bundles (roadmap Phase 11)."""

from crosslayer.core.results.index import (
    DEFAULT_DB,
    SCHEMA_VERSION,
    AddOutcome,
    ImportReport,
    PruneOutcome,
    RunIndex,
    VerifyOutcome,
    parse_since,
)

from crosslayer.core.results.dashboard import render_dashboard
from crosslayer.core.results.flaky import FlakyFinding, find_flaky, repeated_series
from crosslayer.core.results.flaky import render as render_flaky
from crosslayer.core.results.regressions import Tolerances, analyze, has_regression, render

__all__ = [
    "DEFAULT_DB", "SCHEMA_VERSION", "AddOutcome", "FlakyFinding", "ImportReport", "PruneOutcome", "RunIndex", "Tolerances", "VerifyOutcome", "analyze", "find_flaky",
    "has_regression", "parse_since", "render", "render_dashboard", "render_flaky", "repeated_series",
]
