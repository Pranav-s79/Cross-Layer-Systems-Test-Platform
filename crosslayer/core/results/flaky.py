"""Flaky contract detection over indexed runs.

Runs of one experiment, seed, config hash and build are repeats of the same
test, so a contract whose verdict differs between them is not deterministic: it
is flaky. Different seeds never count as disagreeing repeats, and neither do
different builds of the system under test: a verdict that changed with the build
is for ``regressions``. The run verdict is checked the same way (subject ``run``).
Only index data is read; fault labels are never consulted.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Sequence

import yaml

from crosslayer.core.errors import ConfigError

RUN_SUBJECT = "run"
SUGGESTED_DAYS = 14
"""How long a suggested waiver lasts: time to fix the contract, not to forget it."""


@dataclass
class FlakyFinding:
    experiment: str
    seed: int | None
    config_hash: str
    build: str | None
    subject: str             # a contract id, or "run" for the run verdict
    run_count: int           # repeats in which the subject was recorded
    counts: dict[str, int]   # verdict -> number of runs, most frequent first
    flips: int               # changes of verdict between consecutive runs
    verdict_runs: dict[str, dict[str, str]]  # verdict -> {first_run, last_run}, same order as counts
    latest_run: str
    latest_verdict: str
    first_flip_run: str      # the first run whose verdict differs from the one before it
    first_flip_at: str | None
    runs: list[dict[str, Any]]  # oldest first: run_id, started_at, verdict

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def _scan(experiment: str, seed: int | None, config_hash: str, build: str | None, subject: str,
          samples: list[dict[str, Any]], min_runs: int) -> FlakyFinding | None:
    """``samples`` are oldest first, each with run_id, started_at, verdict."""
    if len(samples) < min_runs or len({s["verdict"] for s in samples}) < 2:
        return None
    first_flip = next(b for a, b in zip(samples, samples[1:]) if a["verdict"] != b["verdict"])
    flips = sum(a["verdict"] != b["verdict"] for a, b in zip(samples, samples[1:]))
    counts = Counter(s["verdict"] for s in samples)
    ordered = dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
    verdict_runs = {v: {"first_run": next(s["run_id"] for s in samples if s["verdict"] == v),
                        "last_run": next(s["run_id"] for s in reversed(samples) if s["verdict"] == v)}
                    for v in ordered}
    return FlakyFinding(
        experiment, seed, config_hash, build, subject, len(samples), ordered, flips, verdict_runs,
        samples[-1]["run_id"], samples[-1]["verdict"], first_flip["run_id"], first_flip["started_at"], samples)


def _repeat_key(run: dict[str, Any]) -> tuple[str, int | None, str, str | None]:
    return run["experiment"], run["seed"], run["config_hash"], run.get("build")


def find_flaky(runs: Sequence[dict[str, Any]], *, min_runs: int = 2) -> list[FlakyFinding]:
    """Contracts (and run verdicts) that disagree between runs of the same configuration and build.

    ``runs`` are dicts as ``RunIndex.runs()`` returns them, in any order.
    Findings are sorted by experiment, seed, config hash, build, then subject.
    """
    if min_runs < 2:
        raise ConfigError(f"minimum runs must be at least 2, got {min_runs}")
    groups: dict[tuple[str, int | None, str, str | None], list[dict[str, Any]]] = {}
    for run in runs:
        groups.setdefault(_repeat_key(run), []).append(run)
    findings: list[FlakyFinding] = []
    for (experiment, seed, config, build), group in groups.items():
        series = sorted(group, key=lambda r: (r["started_at"] or "", r["run_id"]))
        samples: dict[str, list[dict[str, Any]]] = {
            RUN_SUBJECT: [{"run_id": r["run_id"], "started_at": r["started_at"], "verdict": r["verdict"]} for r in series]}
        for run in series:
            for result in run["contracts"]:
                samples.setdefault(result["contract_id"], []).append(
                    {"run_id": run["run_id"], "started_at": run["started_at"], "verdict": result["verdict"]})
        for subject, subject_samples in samples.items():
            found = _scan(experiment, seed, config, build, subject, subject_samples, min_runs)
            if found:
                findings.append(found)
    findings.sort(key=lambda f: (f.experiment, f.seed is None, f.seed or 0, f.config_hash, f.build or "", f.subject != RUN_SUBJECT, f.subject))
    return findings


def suggest_waivers(findings: Sequence[FlakyFinding], today: date) -> str:
    """A waiver file (YAML) for the contracts that sometimes FAIL, one entry per contract and experiment.

    ``approver`` is left empty, which the loader rejects, so nobody can use the
    file without putting a name to it. Contracts that only waver between PASS
    and an undecided verdict are left out: a waiver covers FAIL alone.
    """
    counts: dict[tuple[str, str], Counter[str]] = {}
    for f in findings:
        if f.subject != RUN_SUBJECT and "fail" in f.counts:
            counts.setdefault((f.subject, f.experiment), Counter()).update(f.counts)
    entries = [{
        "contract": contract, "experiment": experiment, "intermittent": True, "approver": "",
        "reason": "flaky: " + ", ".join(f"{n} {v}" for v, n in sorted(tally.items())) + " on identical configurations",
        "expires": today + timedelta(days=SUGGESTED_DAYS),
    } for (contract, experiment), tally in sorted(counts.items())]
    return ("# Suggested by `crosslayer flaky`: review each entry and name an approver, or delete it.\n"
            + yaml.safe_dump({"schema_version": 1, "waivers": entries}, sort_keys=False, allow_unicode=True))


def render(findings: Sequence[FlakyFinding], *, series: int) -> str:
    lines: list[str] = []
    for f in findings:
        seed = f" seed {f.seed}" if f.seed is not None else ""
        build = f" build {f.build}" if f.build else ""
        counts = ", ".join(f"{n} {verdict}" for verdict, n in f.counts.items())
        what = "run verdict" if f.subject == RUN_SUBJECT else f.subject
        lines.append(f"FLAKY {f.experiment}{seed} config {f.config_hash[:12]}{build}: {what}: {counts} over {f.run_count} runs, "
                     f"{f.flips} flip(s), latest {f.latest_verdict} ({f.latest_run}); "
                     f"first differed {f.first_flip_at or '-'} in {f.first_flip_run}")
    lines.append(f"{series} repeated configuration(s) checked, {len(findings)} flaky")
    return "\n".join(lines)


def repeated_series(runs: Sequence[dict[str, Any]], *, min_runs: int = 2) -> int:
    """How many (experiment, seed, config hash, build) groups have at least ``min_runs`` runs."""
    counts = Counter(_repeat_key(r) for r in runs)
    return sum(n >= min_runs for n in counts.values())
