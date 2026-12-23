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

from crosslayer.core.results.dashboard import dashboard_data, render_dashboard, render_dashboard_data
from crosslayer.core.results.flaky import FlakyFinding, find_flaky, repeated_series, suggest_waivers
from crosslayer.core.results.flaky import render as render_flaky
from crosslayer.core.results.regressions import (
    KINDS,
    Tolerances,
    analyze,
    failing_findings,
    has_regression,
    parse_kinds,
    render,
)

__all__ = [
    "DEFAULT_DB", "SCHEMA_VERSION", "AddOutcome", "FlakyFinding", "ImportReport", "PruneOutcome", "RunIndex", "Tolerances", "VerifyOutcome", "analyze", "find_flaky",
    "KINDS", "failing_findings", "has_regression", "parse_kinds", "parse_since", "render", "render_dashboard", "render_dashboard_data", "dashboard_data", "render_flaky", "repeated_series",
    "suggest_waivers",
]
