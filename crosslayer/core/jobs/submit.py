"""Turn a suite into queue jobs, and a finished submission into a normal suite output."""

from __future__ import annotations

import base64
import io
import os
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Collection, Mapping, Sequence

import yaml

from crosslayer.core.artifacts.export import _add, safe_names
from crosslayer.core.contracts.waivers import Waiver, parse_waivers
from crosslayer.core.errors import ConfigError
from crosslayer.core.jobs.queue import MAX_ARCHIVE_BYTES, OPEN_STATES, JobQueue, policy_to_dict
from crosslayer.core.orchestrator.experiment import ExperimentConfig
from crosslayer.core.orchestrator.merge import Piece, assemble
from crosslayer.core.orchestrator.runner import ExperimentRunner
from crosslayer.core.orchestrator.shard import Shard
from crosslayer.core.orchestrator.suite import (
    NOT_SELECTED,
    OTHER_SHARD,
    Policy,
    Suite,
    SuiteEntry,
    SuiteEntryResult,
    SuiteResult,
    check_entries,
    execution_order,
    shard_record,
    split_suite,
)

DEFAULT_QUEUE = Path(".crosslayer") / "queue.sqlite"
MAX_UNPACKED_BYTES = 512 << 20
_ENTRY_FIELDS = ("id", "experiment", "adapter", "seed", "expect", "expect_contracts", "depends_on", "sweep",
                 "resources", "labels")


def store_of(queue_path: Path) -> Path:
    """Where workers put the bundles of a queue's jobs, one directory per lease."""
    return queue_path.with_name(queue_path.name + ".store")


def submit_suite(queue: JobQueue, suite: Suite, *, policy: Policy = Policy(), waivers: Sequence[Waiver] = (),
                 selected: Collection[str] | None = None, only: Sequence[str] | None = None, since_ref: str | None = None,
                 shard: Shard = Shard(1, 1), durations: Path | None = None, budget: Mapping[str, Any] | None = None, priority: int = 0,
                 max_attempts: int = 3, pack: Path | None = None) -> dict[str, Any]:
    """Validate a suite as a local run would, then queue it. ``waivers`` are all of them; ``policy`` has those in force.

    Contracts are written into each job. Other files are read from the experiment's
    own directory when it runs, unless ``pack`` names a directory to send along.
    """
    planner = ExperimentRunner(Path(tempfile.gettempdir()))  # only plans, so it writes nothing
    inputs = check_entries(planner, suite, selected, hashed=True)
    assignment = split_suite(suite, selected, shard.count, durations)
    jobs = []
    for entry in execution_order(suite.entries):
        job: dict[str, Any] = {"entry": _entry_row(entry)}
        if selected is not None and entry.id not in selected:
            job["skip_reason"] = NOT_SELECTED
        elif assignment[entry.id] != shard.index:
            job["skip_reason"] = OTHER_SHARD
        else:
            contracts = planner.plan(entry.experiment).adapter_contracts
            doc = entry.experiment.resolved_document(contracts)
            if pack is not None:
                doc.update(_relative_paths(entry.experiment, pack.resolve(), entry.id))
            job.update(config=yaml.safe_dump(doc, sort_keys=False, allow_unicode=True),
                       config_hash=entry.experiment.config_hash(contracts), timeout_s=entry.experiment.timeout_s)
        jobs.append(job)
    record = shard_record(shard, assignment, inputs, policy, waivers)
    return queue.submit(
        suite.name, jobs, policy=policy_to_dict(policy), budget=budget, priority=priority, max_attempts=max_attempts,
        origin={"source": str(suite.source_path) if suite.source_path else None, "only": list(only) if only else None,
                "since_ref": since_ref, "shard": record, "expired": [w.to_dict() for w in waivers if w not in policy.waivers]},
        archive=base64.b64encode(pack_directory(pack.resolve())).decode("ascii") if pack is not None else None)


def _entry_row(entry: SuiteEntry) -> dict[str, Any]:
    row = SuiteEntryResult(entry, "skipped").to_dict()
    return {key: row[key] for key in _ENTRY_FIELDS}


def _relative_paths(experiment: ExperimentConfig, root: Path, where: str) -> dict[str, Any]:
    """The experiment's paths as they will be inside the archive."""
    base = experiment.base_dir.resolve()
    for path in (base, *experiment.inputs):
        if root not in (path, *path.parents):
            raise ConfigError(f"{path} is outside the packed directory {root}", location=f"experiment {where!r}")
    return {"base_dir": base.relative_to(root).as_posix(),
            "inputs": [Path(os.path.relpath(p, base)).as_posix() for p in experiment.inputs]}


def pack_directory(root: Path) -> bytes:
    """A zip of every file under ``root``; the same files give the same bytes."""
    if not root.is_dir():
        raise ConfigError("not a directory", location=str(root))
    buffer, total = io.BytesIO(), 0
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            data = path.read_bytes()
            total += len(data)
            if total > MAX_UNPACKED_BYTES:
                raise ConfigError(f"holds more than {MAX_UNPACKED_BYTES >> 20} MiB; pack a smaller directory", location=str(root))
            _add(zf, path.relative_to(root).as_posix(), data)
    if buffer.tell() > MAX_ARCHIVE_BYTES:
        raise ConfigError(f"packs to more than {MAX_ARCHIVE_BYTES >> 20} MiB; pack a smaller directory", location=str(root))
    return buffer.getvalue()


def unpack(archive: str, target: Path) -> None:
    """Unpack a base64 archive into the new directory ``target``, refusing anything that would land outside or fill the disk."""
    try:
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(archive))) as zf:
            safe_names(zf, "job archive")
            if sum(i.file_size for i in zf.infolist()) > MAX_UNPACKED_BYTES:
                raise ConfigError(f"unpacks to more than {MAX_UNPACKED_BYTES >> 20} MiB", location="job archive")
            target.mkdir(parents=True)
            zf.extractall(target)
    except (zipfile.BadZipFile, NotImplementedError, OSError) as exc:
        raise ConfigError(f"cannot be unpacked: {exc}", location="job archive") from exc


def collect(queue: JobQueue, submission: int, store: Path, output_root: Path) -> SuiteResult:
    """Write a finished submission as a suite output directory, from accepted results only."""
    [doc] = queue.status(submission)["submissions"]
    counts = doc["counts"]
    if not doc["finished"]:
        raise ConfigError("not finished: " + ", ".join(f"{counts[s]} {s}" for s in OPEN_STATES if counts[s]),
                          location=f"submission {submission}")
    pieces, leftovers = [], []
    for job in doc["jobs"]:
        accepted = [lease["token"] for lease in job["leases"] if lease["outcome"] == "done"]
        leftovers += [lease["token"] for lease in job["leases"] if lease["outcome"] != "done"]
        row = {**job["entry"], "attempts": job["result"] or [],
               "skip_reason": job["reason"] if job["state"] == "skipped" else None}
        lost = f"{job['state']} after {job['attempts']} attempts: {job['reason']}" if job["state"] in ("failed", "dead") else None
        pieces.append(Piece(row, store / (accepted[0] if accepted else "none") / "runs", lost))
    origin, policy = doc["origin"], doc["policy"]
    waivers = [(w, expired) for raw, expired in ((policy["waivers"], False), (origin["expired"], True))
               for w in parse_waivers({"schema_version": 1, "waivers": raw}, f"submission {submission}")]
    outcome = assemble(doc["name"], pieces, waivers, output_root, source=origin["source"], only=origin["only"],
                       since_ref=origin["since_ref"], shard={**origin["shard"], "seconds": _wall(doc)} if origin["shard"] else None)
    for token in leftovers:  # what dead workers left behind; a slow one removes its own
        shutil.rmtree(store / token, ignore_errors=True)
    return outcome


def _wall(doc: Mapping[str, Any]) -> float:
    """Seconds from the first lease to the end of the last."""
    leases = [lease for job in doc["jobs"] for lease in job["leases"]]
    return round(max(x["ended"] for x in leases) - min(x["started"] for x in leases), 3) if leases else 0.0
