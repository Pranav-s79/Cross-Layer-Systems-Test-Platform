"""Named read-only queries over the run index.

Each preset is one ``SELECT`` over the tables in :mod:`crosslayer.core.results.index`, run through
:meth:`RunIndex.query`, so it gets the same read-only guarantees as hand-written SQL. The columns
of each preset are part of its contract: ``crosslayer index query --list`` prints them and the
tests pin them.
"""

from __future__ import annotations

from dataclasses import dataclass

from crosslayer.core.errors import ConfigError


@dataclass(frozen=True)
class Preset:
    name: str
    description: str
    columns: tuple[str, ...]
    sql: str


_PRESETS = (
    Preset(
        "slowest-stages",
        "Runner stages by longest duration, per experiment (seconds, over all indexed runs; top 20).",
        ("experiment", "stage", "runs", "mean_seconds", "max_seconds"),
        "SELECT r.experiment AS experiment, j.key AS stage, count(*) AS runs, "
        "round(avg(j.value), 4) AS mean_seconds, round(max(j.value), 4) AS max_seconds "
        "FROM runs r, json_each(r.timings) j WHERE r.timings IS NOT NULL "
        "GROUP BY r.experiment, j.key ORDER BY max_seconds DESC, experiment, stage LIMIT 20",
    ),
    Preset(
        "flaky-by-owner",
        "Contracts whose verdict differs between runs of one experiment, seed, config hash and build, "
        "counted per contract owner (as `crosslayer flaky`, without the run-verdict subject).",
        ("owner", "flaky_contracts", "distinct_contracts", "runs_involved"),
        "WITH g AS (SELECT r.experiment, r.seed, r.config_hash, r.build, c.contract_id, c.owner, count(*) AS runs "
        "FROM runs r JOIN contract_results c USING (run_id) "
        "GROUP BY r.experiment, r.seed, r.config_hash, r.build, c.contract_id, c.owner "
        "HAVING count(DISTINCT c.verdict) > 1) "
        "SELECT coalesce(owner, '(none)') AS owner, count(*) AS flaky_contracts, "
        "count(DISTINCT contract_id) AS distinct_contracts, sum(runs) AS runs_involved "
        "FROM g GROUP BY owner ORDER BY flaky_contracts DESC, owner",
    ),
    Preset(
        "unlocalized-failures",
        "Failing or erroring runs without a confident localization (`missing` means the bundle had "
        "no localization.json), newest first.",
        ("started_at", "experiment", "seed", "verdict", "localization", "failing_contracts", "run_id"),
        "SELECT r.started_at AS started_at, r.experiment AS experiment, r.seed AS seed, r.verdict AS verdict, "
        "coalesce(r.localization_status, 'missing') AS localization, "
        "(SELECT count(*) FROM contract_results c WHERE c.run_id = r.run_id AND c.verdict IN ('fail', 'error')) "
        "AS failing_contracts, r.run_id AS run_id "
        "FROM runs r WHERE r.verdict IN ('fail', 'error') AND coalesce(r.localization_status, '') <> 'confident' "
        "ORDER BY r.started_at DESC, r.run_id",
    ),
)

PRESETS: dict[str, Preset] = {p.name: p for p in _PRESETS}


def get_preset(name: str) -> Preset:
    """The preset called ``name``; an unknown name is a config error that lists the valid ones."""
    try:
        return PRESETS[name]
    except KeyError:
        raise ConfigError(f"unknown preset {name!r}; valid presets: {', '.join(PRESETS)}", location="--named") from None
