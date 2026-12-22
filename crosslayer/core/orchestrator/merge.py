"""Build one suite output from runs that happened elsewhere: the shards of a suite, or a job queue's workers.

Statuses are decided again here, by the same function a single run uses
(``suite.settle``), from the recorded attempts. That is what makes the result
equal to an undivided run: an experiment that ran on one machine while its
dependency failed on another comes out *blocked*, and its bundle, which proves
nothing, is left behind. Every bundle that is taken over is verified against
its manifest first; nothing is written if one does not match.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from crosslayer.core.artifacts.bundle import load_manifest, verify_bundle
from crosslayer.core.contracts.waivers import Waiver, WaiverUse, parse_waivers
from crosslayer.core.errors import ConfigError
from crosslayer.core.orchestrator.experiment import ExperimentConfig
from crosslayer.core.orchestrator.shard import ShardOutput
from crosslayer.core.orchestrator.suite import (
    NOT_SELECTED,
    OTHER_SHARD,
    Attempt,
    Suite,
    SuiteEntry,
    SuiteEntryResult,
    SuiteResult,
    settle,
    suite_dir,
    waiver_states,
    write_outputs,
)
from crosslayer.core.verdict import Verdict

_BUNDLE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_MALFORMED = (KeyError, TypeError, ValueError, AttributeError)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Piece:
    """One entry's record (a row of ``summary.json``), and the directory its bundles are in."""
    row: Mapping[str, Any]
    runs_dir: Path
    lost: str | None = None
    """Why the entry has no result although it was meant to run; it then counts as an ERROR."""


def entry_from_row(row: Mapping[str, Any]) -> SuiteEntry:
    """The parts of a suite entry that reports and statuses need. Its experiment cannot be run."""
    experiment = ExperimentConfig(name=row["experiment"], adapter=row["adapter"], seed=row["seed"], base_dir=Path())
    return SuiteEntry(row["id"], experiment, Verdict(row["expect"]), tuple(row["depends_on"]), row["sweep"],
                      tuple(row["expect_contracts"]), dict(row["resources"]), tuple(row["labels"]))


def attempts_from_row(row: Mapping[str, Any], runs_dir: Path) -> list[Attempt]:
    """The recorded attempts. Bundle names become paths, so anything but a plain name is refused."""
    out = []
    for n, a in enumerate(row["attempts"]):
        if not isinstance(a["bundle"], str) or not _BUNDLE_RE.match(a["bundle"]):
            raise ValueError(f"bad bundle name {a['bundle']!r}")
        where = f"{row['id']}: attempts[{n}]"
        out.append(Attempt(Verdict(a["verdict"]), str(a["run_id"]), runs_dir / a["bundle"], float(a["seconds"]),
                           tuple(map(str, a["failed"])), tuple(WaiverUse.from_dict(u, where) for u in a["waived"]),
                           tuple(WaiverUse.from_dict(u, where) for u in a["exceeded"])))
    return out


def _check_bundle(entry: SuiteEntry, attempt: Attempt) -> None:
    where = str(attempt.bundle_dir)
    problems = verify_bundle(attempt.bundle_dir)
    if problems:
        raise ConfigError(f"the bundle of {entry.id!r} does not match its manifest: {'; '.join(problems[:3])}", location=where)
    manifest = load_manifest(attempt.bundle_dir)
    experiment = manifest["experiment"]
    if (manifest["run_id"], experiment["name"], experiment["seed"]) != (
            attempt.run_id, entry.experiment.name, entry.experiment.seed):
        raise ConfigError(f"holds another run than the summary says for {entry.id!r}", location=where)


def assemble(name: str, pieces: Sequence[Piece], waivers: Iterable[tuple[Waiver, bool]], output_root: Path, *,
             source: str | None = None, only: Sequence[str] | None = None, since_ref: str | None = None,
             shard: dict[str, Any] | None = None, clock: Callable[[], datetime] = _utc_now) -> SuiteResult:
    """A normal suite output directory from ``pieces``, which are in execution order.

    ``waivers`` pairs each waiver with whether it had expired when the runs were judged.
    """
    done: dict[str, SuiteEntryResult] = {}
    try:
        for piece in pieces:
            entry, attempts = entry_from_row(piece.row), attempts_from_row(piece.row, piece.runs_dir)
            for attempt in attempts:
                _check_bundle(entry, attempt)
            result = settle(entry, done, attempts, skip_reason=piece.row["skip_reason"])
            if result is None:
                result = SuiteEntryResult(entry, "unmet", Verdict.ERROR, note=piece.lost or "it never ran")
            done[entry.id] = result
    except _MALFORMED as exc:
        raise ConfigError(f"not a valid suite summary: {type(exc).__name__}: {exc}") from exc

    out = suite_dir(output_root, name, clock(), shard)
    (out / "runs").mkdir()
    for result in done.values():
        moved = []
        for attempt in result.attempts:
            target = out / "runs" / attempt.bundle_dir.name
            n = 1
            while target.exists():  # two machines ran the same configuration in the same second
                target, n = target.with_name(f"{attempt.bundle_dir.name}-{n}"), n + 1
            shutil.copytree(attempt.bundle_dir, target, ignore=lambda folder, _, top=attempt.bundle_dir: (
                ["work"] if Path(folder) == top else []))  # scratch, not part of the bundle
            moved.append(replace(attempt, bundle_dir=target))
        if moved:
            result.attempts, result.bundle_dir = moved, moved[-1].bundle_dir
    suite = Suite(name, tuple(r.entry for r in done.values()), source_path=Path(source) if source else None)
    outcome = SuiteResult(suite, out, list(done.values()), tuple(only) if only is not None else None, since_ref, shard=shard)
    given = list(waivers)
    outcome.waivers = waiver_states(outcome, [w for w, _ in given], [w for w, gone in given if gone])
    write_outputs(outcome)
    return outcome


def merge_suites(shards: Sequence[ShardOutput], output_root: Path, *,
                 clock: Callable[[], datetime] = _utc_now) -> SuiteResult:
    """One output from a complete set of suite shards (see ``shard.load_shards``)."""
    first = shards[0].doc
    try:
        owners: dict[str, list[Piece]] = {row["id"]: [] for row in first["experiments"]}
        for shard in shards:
            for row in shard.doc["experiments"]:
                if row["skip_reason"] != OTHER_SHARD:
                    owners[row["id"]].append(Piece(row, shard.path / "runs"))
        # every shard reports an entry nobody selected, and exactly one reports each of the others
        wrong = [i for i, pieces in owners.items() if len(pieces) != (
            len(shards) if all(p.row["skip_reason"] == NOT_SELECTED for p in pieces) else 1)]
        if wrong:
            raise ConfigError(f"experiments not covered by exactly one shard: {wrong[:5]}")
        waivers = []
        for n, raw in enumerate(first["waivers"]):
            entry = {k: v for k, v in raw.items() if k != "state"}
            [waiver] = parse_waivers({"schema_version": 1, "waivers": [entry]}, str(shards[0].path))
            waivers.append((waiver, any(s.doc["waivers"][n]["state"] == "expired" for s in shards)))
        return assemble(first["suite"], [pieces[0] for pieces in owners.values()], waivers, output_root,
                        source=first["source"], only=first["only"], since_ref=first["since_ref"], clock=clock)
    except (*_MALFORMED, IndexError) as exc:
        raise ConfigError(f"not a valid suite summary: {type(exc).__name__}: {exc}",
                          location=str(shards[0].path)) from exc
