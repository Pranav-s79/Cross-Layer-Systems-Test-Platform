"""Mutation campaigns: inject many small faults, one at a time, and see which the battery catches.

A campaign file names a battery of experiments that all pass on the unmodified
system, and optionally samples or filters the mutants the adapter can inject
(``SystemAdapter.mutants``)::

    schema_version: 1
    name: rv32i-pipeline
    battery:                          # run in order until one kills the mutant
      - {id: selftest, path: ../rv32i-pipeline/baseline.yaml}
      - {id: hazards, path: ../rv32i-pipeline/hazard_programs.yaml, seeds: {count: 3}}
    parameters: {max_cycles: 5000}    # optional, merged into every battery experiment
    timeout_s: 20                     # optional, per run; a mutant that hangs is detected
    sample: 200                       # optional: a seeded random subset
    seed: 1
    operators: [rel, arith]           # optional
    diagnose: true                    # optional: run guided follow-ups on localized kills
    equivalent:                       # reviewed: no test of this kind can detect it
      - id: "core.v:12:7:const"
        line: "wire [1:0] unused = 2'b01;"     # the source line; the entry is stale if it changes
        reason: "the signal drives nothing"
    challenge:                        # optional: more experiments, run only against reviewed equivalents
      - {id: slow, path: ../rv32i-pipeline/fault_mem_wait_states.yaml}   # faults are allowed here

The unmodified system runs the whole battery first (the control) and must
PASS, so a broken test can't count as a detection. A mutant is *killed* when a
contract FAILs, *timeout* when the mutated system never finishes, *survived*
when every experiment passes, and *inconclusive* otherwise. A mutant that does
not build is *stillborn*; one that builds to the same artifact as the original
is *identical* and proven undetectable. Reviewed equivalents run anyway, and an
equivalence claim is stronger than "no contract fails": the mutant must give
exactly the original's event stream, timestamps included, on every battery
and ``challenge`` experiment. If it does not, the review was wrong and the
campaign fails.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import shutil
import tempfile
import time
from concurrent.futures import Executor, ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Collection, Mapping, Sequence

from crosslayer.core.adapters.base import MutantSpec
from crosslayer.core.contracts.loader import read_document
from crosslayer.core.errors import ConfigError
from crosslayer.core.mutation.score import summarize
from crosslayer.core.orchestrator.experiment import ExperimentConfig, load_experiment
from crosslayer.core.orchestrator.runner import ExperimentRunner, RunResult
from crosslayer.core.orchestrator.shard import Shard, ShardOutput, assign, digest, load_durations
from crosslayer.core.orchestrator.suite import _parse_seeds, claim_dir
from crosslayer.core.verdict import Verdict

SCHEMA_VERSION = 1
METHOD = "mutation-campaign-v1"
MAX_WORKERS = 60
"""Windows cannot wait on more than 61 worker processes."""
CACHE_ENV = "CROSSLAYER_CACHE_DIR"
"""Workers point this at their scratch directory, so thousands of one-off
mutant builds never fill the user's build cache."""
_REQUIRED = {"schema_version", "name", "battery"}
_OPTIONAL = {"description", "parameters", "timeout_s", "sample", "seed", "operators", "diagnose", "equivalent",
             "challenge"}
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


@dataclass(frozen=True)
class BatteryItem:
    id: str
    experiment: ExperimentConfig


@dataclass(frozen=True)
class Equivalent:
    id: str
    line: str
    reason: str


@dataclass(frozen=True)
class Campaign:
    name: str
    description: str
    battery: tuple[BatteryItem, ...]
    sample: int | None = None
    seed: int = 1
    operators: tuple[str, ...] | None = None
    diagnose: bool = False
    equivalent: tuple[Equivalent, ...] = ()
    challenge: tuple[BatteryItem, ...] = ()
    source_path: Path | None = None


def load_campaign(path: Path) -> Campaign:
    doc, source = read_document(path), str(path)
    if not isinstance(doc, Mapping):
        raise ConfigError("must be a mapping", location=source)
    missing, unknown = _REQUIRED - doc.keys(), doc.keys() - _REQUIRED - _OPTIONAL
    if missing or unknown:
        what = f"missing keys {sorted(missing)}" if missing else f"unknown keys {sorted(unknown)}"
        raise ConfigError(what, location=source)
    if doc["schema_version"] != SCHEMA_VERSION:
        raise ConfigError(f"unsupported schema_version (expected {SCHEMA_VERSION})", location=source)
    if not isinstance(doc["name"], str) or not doc["name"].strip():
        raise ConfigError("must be a non-empty string", location=f"{source}: name")
    overrides = doc.get("parameters", {})
    if not isinstance(overrides, Mapping):
        raise ConfigError("must be a mapping", location=f"{source}: parameters")
    timeout = doc.get("timeout_s")
    if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0):
        raise ConfigError("must be a positive number", location=f"{source}: timeout_s")
    diagnose = doc.get("diagnose", False)
    if not isinstance(diagnose, bool):
        raise ConfigError("must be true or false", location=f"{source}: diagnose")
    operators = doc.get("operators")
    if operators is not None and (not isinstance(operators, list) or not operators
                                  or not all(isinstance(o, str) for o in operators)):
        raise ConfigError("must be a non-empty list of operator names", location=f"{source}: operators")
    battery = _battery(doc["battery"], path, overrides, timeout, "battery")
    challenge = _battery(doc["challenge"], path, overrides, timeout, "challenge") if doc.get("challenge") else ()
    if {b.id for b in battery} & {c.id for c in challenge}:
        raise ConfigError("ids must differ from the battery's", location=f"{source}: challenge")
    adapters = {b.experiment.adapter for b in (*battery, *challenge)}
    if len(adapters) > 1:
        raise ConfigError(f"battery experiments use different adapters {sorted(adapters)}", location=f"{source}: battery")
    return Campaign(
        name=doc["name"].strip(), description=str(doc.get("description") or "").strip(), battery=battery,
        sample=_int(doc.get("sample"), f"{source}: sample", 1, None), seed=_int(doc.get("seed", 1), f"{source}: seed", 0, 1),
        operators=tuple(operators) if operators is not None else None, diagnose=diagnose,
        equivalent=_equivalents(doc.get("equivalent") or [], f"{source}: equivalent"), challenge=challenge,
        source_path=path,
    )


def _int(value: Any, loc: str, low: int, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < low:
        raise ConfigError(f"must be an integer of at least {low}", location=loc)
    return value


def _battery(raw: Any, path: Path, overrides: Mapping[str, Any], timeout: float | None,
             key: str) -> tuple[BatteryItem, ...]:
    if not isinstance(raw, list) or not raw:
        raise ConfigError("must be a non-empty list", location=f"{path}: {key}")
    items: list[BatteryItem] = []
    for i, entry in enumerate(raw):
        where = f"{path}: {key}[{i}]"
        if not isinstance(entry, Mapping) or not {"id", "path"} <= entry.keys() or entry.keys() - {"id", "path", "seeds"}:
            raise ConfigError("must have id and path, and optionally seeds", location=where)
        if not isinstance(entry["id"], str) or not _ID_RE.match(entry["id"]):
            raise ConfigError("must be lowercase letters, digits, '_' or '-'", location=f"{where}.id")
        experiment = load_experiment(path.parent / str(entry["path"]))
        if experiment.inputs or (experiment.faults and key == "battery"):
            raise ConfigError("battery experiments must run the unmodified system (no faults, no inputs)",
                              location=f"{where}.path")
        experiment = replace(experiment, parameters={**experiment.parameters, **overrides},
                             timeout_s=float(timeout) if timeout is not None else experiment.timeout_s)
        if "seeds" in entry:
            items += [BatteryItem(f"{entry['id']}@{s}", experiment.with_seed(s))
                      for s in _parse_seeds(entry["seeds"], f"{where}.seeds")]
        else:
            items.append(BatteryItem(entry["id"], experiment))
    ids = [b.id for b in items]
    if len(set(ids)) != len(ids):
        raise ConfigError("ids must be distinct", location=f"{path}: {key}")
    return tuple(items)


def _equivalents(raw: Any, loc: str) -> tuple[Equivalent, ...]:
    if not isinstance(raw, list):
        raise ConfigError("must be a list", location=loc)
    out = []
    for i, e in enumerate(raw):
        if not isinstance(e, Mapping) or e.keys() != {"id", "line", "reason"} or not all(
                isinstance(v, str) and v.strip() for v in e.values()):
            raise ConfigError("must have id, line and reason, all non-empty strings", location=f"{loc}[{i}]")
        out.append(Equivalent(e["id"], e["line"].strip(), e["reason"].strip()))
    if len({e.id for e in out}) != len(out):
        raise ConfigError("ids must be distinct", location=loc)
    return tuple(out)


def check_equivalents(campaign: Campaign, mutants: Sequence[MutantSpec]) -> None:
    """A reviewed equivalence holds for the source line that was reviewed, and no other."""
    by_id = {m.id: m for m in mutants}
    for e in campaign.equivalent:
        mutant = by_id.get(e.id)
        if mutant is None or mutant.source_line != e.line:
            found = "no such mutant" if mutant is None else f"the line is now {mutant.source_line!r}"
            raise ConfigError(f"reviewed equivalent {e.id!r} is stale ({found}); review it again",
                              location=f"{campaign.source_path}: equivalent")


def select(campaign: Campaign, population: Sequence[MutantSpec]) -> list[MutantSpec]:
    """Apply the operator filter, then a seeded sample, keeping source order."""
    chosen = list(population)
    if campaign.operators is not None:
        unknown = set(campaign.operators) - {m.operator for m in population}
        if unknown:
            raise ConfigError(f"unknown operators {sorted(unknown)} "
                              f"(available: {sorted({m.operator for m in population})})")
        chosen = [m for m in chosen if m.operator in campaign.operators]
    if campaign.sample is not None and campaign.sample < len(chosen):
        keep = set(random.Random(campaign.seed).sample(range(len(chosen)), campaign.sample))
        chosen = [m for i, m in enumerate(chosen) if i in keep]
    return chosen


def mutated(item: BatteryItem, mutant: MutantSpec) -> ExperimentConfig:
    """The battery experiment with this mutant injected and labeled."""
    truth = {"subsystem": mutant.subsystem} if mutant.subsystem else None
    if truth and mutant.interface:
        truth["interface"] = mutant.interface
    return replace(item.experiment, name=f"{item.experiment.name}~mutant",
                   faults=(*item.experiment.faults, mutant.fault), ground_truth=truth)


@dataclass(frozen=True)
class Control:
    """What the unmodified system did, which every mutant is compared with."""

    builds: Mapping[str, str | None]
    """Experiment id -> build fingerprint, for each battery experiment."""
    streams: Mapping[str, str]
    """Experiment id -> event stream, for battery and challenge experiments."""
    challenge: tuple[BatteryItem, ...] = ()


def _build_fingerprint(run: RunResult) -> str | None:
    return (run.manifest.get("build") or {}).get("fingerprint")


def _stream(run: RunResult) -> str:
    """Hash of what happened and when: the events without their ids and raw line
    numbers, which shift when an unobserved signal changes a waveform file."""
    digest = hashlib.sha256()
    with (run.bundle_dir / "normalized_events.jsonl").open(encoding="utf-8") as fh:
        for line in fh:
            event = json.loads(line)
            for key in ("run_id", "event_id", "raw_artifact_ref"):
                event.pop(key, None)
            digest.update(json.dumps(event, sort_keys=True).encode())
    return digest.hexdigest()


def _failed_contracts(run: RunResult) -> list[str]:
    return sorted(r.contract.id for r in run.results if r.verdict is Verdict.FAIL)


def _scrub(text: object) -> str:
    """Text for a report that gets shared: without temporary, home or working-directory paths."""
    out = str(text)
    for path, name in ((tempfile.gettempdir(), "<tmp>"), (str(Path.home()), "<home>"), (str(Path.cwd()), ".")):
        for form in (path, path.replace("\\", "\\\\"), path.replace("\\", "/")):
            out = out.replace(form, name)
    return out[:300]


def _timed_out(run: RunResult) -> bool:
    error = run.manifest["errors"][0] if run.manifest["errors"] else {"stage": "", "message": ""}
    return error["stage"] == "execute" and "timeout" in error["message"]


def _build_broke(run: RunResult) -> bool:
    """The build failed, but not because the compiler rejected the mutant: it timed out or crashed."""
    return run.manifest["errors"][0]["stage"] == "build" and not (run.manifest.get("build") or {}).get("rejected")


def _blank(mutant: MutantSpec) -> dict[str, Any]:
    return {
        "id": mutant.id, "operator": mutant.operator, "description": mutant.description, "file": mutant.file,
        "line": mutant.line, "column": mutant.column, "original": mutant.original, "replacement": mutant.replacement,
        "source_line": mutant.source_line, "subsystem": mutant.subsystem, "interface": mutant.interface,
        "status": "survived", "killed_by": None, "contracts": [], "first_contracts": [], "passed": [],
        "first_violation_ns": None, "localization": None,
        "rank": None, "diagnosis": None, "note": None, "runs": 0, "duration_s": 0.0,
    }


def _error(record: dict[str, Any], note: object) -> None:
    record.update(status="error", note=_scrub(note))


def _judge_error(record: dict[str, Any], run: RunResult, item: BatteryItem, first: bool, identical: bool) -> None:
    """Settle an ERROR verdict. Only a compiler that ran and said no makes a mutant
    stillborn, and only before it has ever built; anything else the harness could
    not do is an error, which counts as not detected."""
    error = run.manifest["errors"][0]
    build = run.manifest.get("build") or {}
    if error["stage"] == "build" and first and build.get("rejected"):
        lines = [line for line in str(build.get("log") or build.get("error")).splitlines() if line.strip()]
        record.update(status="stillborn", note=_scrub(" ".join(lines[1:3] or lines)))
    elif identical:
        _error(record, f"{error['stage']} failed although the build is identical to the original: {error['message']}")
    elif _timed_out(run):
        record.update(status="timeout", killed_by=item.id, note=None)
    else:
        _error(record, f"{error['stage']}: {error['message']}")


def run_mutant(mutant: MutantSpec, battery: Sequence[BatteryItem], control: Control, runner: ExperimentRunner,
               *, reviewed: bool = False, diagnose: bool = False,
               runner_factory: Callable[[Path], ExperimentRunner] = ExperimentRunner,
               scratch: Path | None = None) -> dict[str, Any]:
    """Run the battery against one mutant until something decides its status.

    A reviewed equivalent must reproduce the original's event stream on every
    battery and challenge experiment; ``record["differs"]`` names where it does not.
    """
    started = time.monotonic()
    record, differs = _blank(mutant), []
    unproven = set(control.builds.values())  # every distinct original build the mutant must equal to be identical

    def run_item(item: BatteryItem) -> RunResult:
        run = runner.run(mutated(item, mutant))
        record["runs"] += 1
        if run.verdict is Verdict.ERROR and (_timed_out(run) or _build_broke(run)):
            # once more, in case the machine was just busy
            run = runner.run(mutated(item, mutant))
            record["runs"] += 1
        return run

    def discard(run: RunResult) -> None:
        if scratch is not None:
            shutil.rmtree(run.bundle_dir, ignore_errors=True)

    for n, item in enumerate(battery):
        run = run_item(item)
        build = _build_fingerprint(run)
        same_build = build is not None and build == control.builds[item.id]
        if run.verdict is Verdict.ERROR:
            _judge_error(record, run, item, n == 0, same_build)
            break
        if run.verdict is Verdict.FAIL:
            if same_build:
                _error(record, "a contract FAILed although the build is identical to the original: "
                               "the system is nondeterministic or its fingerprint is unsound")
                break
            localization = run.manifest["localization"]
            ranking = json.loads((run.bundle_dir / "localization.json").read_text(encoding="utf-8"))
            names = [h["subsystem"] for h in ranking["hypotheses"]]
            times = [r.first_violation_ns for r in run.results
                     if r.verdict is Verdict.FAIL and r.first_violation_ns is not None]
            record.update(
                status="killed", killed_by=item.id, contracts=_failed_contracts(run), note=None,
                first_contracts=sorted(r.contract.id for r in run.results if times and r.first_violation_ns == min(times)
                                       and r.verdict is Verdict.FAIL),
                passed=sorted(r.contract.id for r in run.results if r.verdict is Verdict.PASS),
                first_violation_ns=min(times) if times else None,
                localization={"status": localization["status"], "top": localization["top"],
                              "ranking": {h["subsystem"]: h["probability"] for h in ranking["hypotheses"]}},
                rank=names.index(mutant.subsystem) + 1 if mutant.subsystem in names else None)
            if diagnose and mutant.subsystem and names:
                from crosslayer.core.diagnosis.planner import diagnose as run_diagnosis

                found = run_diagnosis(run.bundle_dir, runner_for=runner_factory)
                record["diagnosis"] = {"top": found.top, "status": found.status, "experiments_run": len(found.steps)}
            break
        unproven = unproven - {build} if same_build else {None}
        if not unproven:
            record.update(status="identical", note="builds to exactly the original artifact")
            break
        if run.verdict is Verdict.INCONCLUSIVE:
            record.update(status="inconclusive",
                          note=f"{item.id}: no contract failed, but not every contract could be judged")
        if reviewed and _stream(run) != control.streams[item.id]:
            differs.append(item.id)
        discard(run)
    if reviewed:
        for item in control.challenge if record["status"] == "survived" else ():
            run = run_item(item)
            if run.verdict is Verdict.ERROR or _stream(run) != control.streams[item.id]:
                differs.append(item.id)
            discard(run)
        record["differs"] = differs
    record["duration_s"] = round(time.monotonic() - started, 3)
    return record


def _guarded(mutant: MutantSpec, battery: Sequence[BatteryItem], control: Control, runner: ExperimentRunner,
             **options: Any) -> dict[str, Any]:
    """One mutant's trouble never loses the campaign: it becomes that mutant's error."""
    try:
        return run_mutant(mutant, battery, control, runner, **options)
    except Exception as exc:  # noqa: BLE001 - recorded, counted as not detected, and fails the command
        record = _blank(mutant)
        _error(record, f"{type(exc).__name__}: {exc}")
        return record


def _run_in_worker(mutant: MutantSpec, battery: Sequence[BatteryItem], control: Control, reviewed: bool,
                   diagnose: bool) -> dict[str, Any]:
    """One mutant in a pool process: everything it writes, builds included, is temporary."""
    scratch = Path(tempfile.mkdtemp(prefix="crosslayer-mutant-"))
    os.environ[CACHE_ENV] = str(scratch / "cache")
    try:
        return _guarded(mutant, battery, control, ExperimentRunner(scratch / "runs"), reviewed=reviewed,
                        diagnose=diagnose, scratch=scratch)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _review(record: dict[str, Any], reasons: Mapping[str, str]) -> list[str]:
    """Settle a reviewed equivalent: excluded if it survived and behaved like the
    original everywhere, otherwise a conflict (and it stays in the score)."""
    differs = record.pop("differs", [])
    if record["id"] not in reasons or record["status"] == "identical":
        return []
    if record["status"] in ("killed", "timeout"):
        return [f"{record['id']} was reviewed as equivalent but {record['killed_by']} detects it"]
    if differs:
        return [f"{record['id']} was reviewed as equivalent but behaves differently in {', '.join(differs[:3])}"]
    if record["status"] == "survived":
        record.update(status="equivalent", note=reasons[record["id"]])
        return []
    return [f"{record['id']} was reviewed as equivalent but could not be checked ({record['status']})"]


def _shown(path: Path | None) -> str | None:
    """A path fit for a report that gets shared: relative to where the campaign
    ran, or just the file name, never a local absolute path."""
    if path is None:
        return None
    try:
        return path.resolve().relative_to(Path.cwd()).as_posix()
    except ValueError:
        return path.name


@dataclass
class CampaignResult:
    results: dict[str, Any]
    out_dir: Path
    conflicts: list[str]
    """Reviewed equivalents that a battery experiment killed: the review was wrong."""

    @property
    def score(self) -> float | None:
        return self.results["summary"]["score"]


class CampaignRunner:
    def __init__(self, output_root: Path, *, jobs: int = 1, only: Collection[str] | None = None,
                 runner_factory: Callable[[Path], ExperimentRunner] = ExperimentRunner,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 shard: Shard | None = None, durations: Path | None = None) -> None:
        """``only`` runs just these mutant ids, after the campaign's own filters. ``shard`` runs one
        part of what is left, balanced by the ``durations`` in an earlier results.json."""
        self.output_root = output_root
        self.jobs = jobs
        self.only = only
        self._factory = runner_factory
        self._clock = clock
        self.shard = shard
        self.durations = durations

    def population(self, campaign: Campaign) -> list[MutantSpec]:
        """Every mutant the adapter offers for the battery's configuration."""
        first = campaign.battery[0].experiment
        adapter = self._factory(self.output_root).plan(first).adapter
        mutants = list(adapter.mutants(first.parameters, first.base_dir))
        if not mutants:
            raise ConfigError(f"adapter {first.adapter!r} offers no mutants for this configuration",
                              location=str(campaign.source_path))
        for item in campaign.battery[1:]:
            e = item.experiment
            if [m.id for m in adapter.mutants(e.parameters, e.base_dir)] != [m.id for m in mutants]:
                raise ConfigError(f"battery experiment {item.id!r} configures a system with different mutants",
                                  location=str(campaign.source_path))
        check_equivalents(campaign, mutants)
        structure = adapter.describe_for(first.parameters, first.base_dir)
        interfaces = {i.name for i in structure.interfaces}
        for m in mutants:
            if (m.subsystem and m.subsystem not in structure.subsystems) or (m.interface and m.interface not in interfaces):
                raise ConfigError(f"mutant {m.id!r} is labeled {m.subsystem}/{m.interface}, which this configuration lacks")
        return mutants

    def _control(self, campaign: Campaign) -> tuple[list[dict[str, Any]], list[str], dict[str, Any], Control]:
        """Run the battery on the unmodified system; anything but PASS stops the campaign.
        Challenge experiments only record what the original does, but must complete."""
        with tempfile.TemporaryDirectory(prefix="crosslayer-control-") as tmp:
            runner = self._factory(Path(tmp))
            rows: list[dict[str, Any]] = []
            builds: dict[str, str | None] = {}
            contracts: set[str] = set()
            adapter: dict[str, Any] = {}
            streams: dict[str, str] = {}
            for item in campaign.battery:
                run = runner.run(item.experiment)
                if run.verdict is not Verdict.PASS:
                    bad = [r.contract.id for r in run.results if r.verdict not in (Verdict.PASS, Verdict.SKIPPED)]
                    raise ConfigError(f"control run {item.id!r} is {run.verdict.upper()} on the unmodified system "
                                      f"({', '.join(bad) or run.manifest['errors']}); fix it before mutating")
                builds[item.id] = _build_fingerprint(run)
                contracts |= {r.contract.id for r in run.results if r.verdict is Verdict.PASS}
                adapter = runner.plan(item.experiment).adapter.describe_for(
                    item.experiment.parameters, item.experiment.base_dir).to_dict()
                streams[item.id] = _stream(run)
                rows.append({"id": item.id, "experiment": item.experiment.name,
                             "seed": item.experiment.seed, "control": "pass"})
            for item in campaign.challenge if campaign.equivalent else ():
                run = runner.run(item.experiment)
                if run.verdict is Verdict.ERROR or not run.manifest["events"]["count"]:
                    raise ConfigError(f"challenge {item.id!r} does not complete on the unmodified system, "
                                      f"so it could not refute anything: {run.manifest['errors']}")
                streams[item.id] = _stream(run)
            return rows, sorted(contracts), adapter, Control(builds, streams, campaign.challenge)

    def chosen(self, campaign: Campaign, population: Sequence[MutantSpec]) -> list[MutantSpec]:
        """The campaign's selection, narrowed to ``only``."""
        chosen = select(campaign, population)
        if self.only is None:
            return chosen
        unknown = sorted(set(self.only) - {m.id for m in chosen})
        if unknown:
            raise ConfigError(f"unknown mutants {unknown[:5]} (see `crosslayer mutate --list`)")
        return [m for m in chosen if m.id in self.only]

    def split(self, chosen: Sequence[MutantSpec], shard: Shard) -> dict[str, int]:
        """Mutant id -> the shard that runs it."""
        seconds = load_durations(self.durations, {m.id for m in chosen}) if self.durations else {}
        return assign([[m.id] for m in chosen], seconds, shard.count)

    def _shard_record(self, campaign: Campaign, chosen: Sequence[MutantSpec], shard: Shard,
                      assignment: Mapping[str, int]) -> dict[str, Any]:
        """What a merge compares, and the places of this shard's mutants in the whole selection."""
        runner = self._factory(self.output_root)
        items = []
        for item in (*campaign.battery, *campaign.challenge):
            plan = runner.plan(item.experiment)
            system = plan.adapter.describe_for(item.experiment.parameters, item.experiment.base_dir)
            items.append([item.id, item.experiment.config_hash(plan.adapter_contracts), item.experiment.timeout_s,
                          system.adapter_version, system.system_version])
        inputs = [campaign.name, campaign.seed, campaign.diagnose, len(campaign.battery), items,
                  [[e.id, e.line, e.reason] for e in campaign.equivalent], [[m.id, m.source_line] for m in chosen]]
        return {"index": shard.index, "count": shard.count, "inputs": digest(inputs), "assignment": digest(assignment),
                "selected": len(chosen),
                "positions": [i for i, m in enumerate(chosen) if assignment[m.id] == shard.index]}

    def run(self, campaign: Campaign, *, on_result: Callable[[dict[str, Any]], None] | None = None) -> CampaignResult:
        population = self.population(campaign)
        chosen = self.chosen(campaign, population)
        record = None
        if self.shard is not None:
            record = self._shard_record(campaign, chosen, self.shard, self.split(chosen, self.shard))
            chosen = [chosen[i] for i in record["positions"]]
        # Every shard runs the control: a system that already fails on this machine would "detect" everything.
        battery, contracts, adapter, control = self._control(campaign)
        conflicts: list[str] = []
        reasons = {e.id: e.reason for e in campaign.equivalent}

        def finish(record: dict[str, Any]) -> None:
            conflicts.extend(_review(record, reasons))
            if on_result:
                on_result(record)

        records = self._run_all(campaign, chosen, control, finish)
        results = {
            "schema_version": SCHEMA_VERSION, "method": METHOD, "campaign": campaign.name,
            "description": campaign.description, "adapter": adapter["name"], "system": adapter["system_version"],
            "source": _shown(campaign.source_path), "seed": campaign.seed,
            "population": len(population), "selected": len(chosen), "shard": record, "battery": battery,
            "mutants": records,
            "conflicts": sorted(conflicts), "summary": summarize(records, [b["id"] for b in battery], contracts),
        }
        return CampaignResult(results, _write(self.output_root, results, self._clock()), sorted(conflicts))

    def _run_all(self, campaign: Campaign, chosen: Sequence[MutantSpec], control: Control,
                 on_result: Callable[[dict[str, Any]], None]) -> list[dict[str, Any]]:
        done: dict[str, dict[str, Any]] = {}
        reviewed = {e.id for e in campaign.equivalent}
        executor: Executor
        with tempfile.TemporaryDirectory(prefix="crosslayer-mutants-") as tmp:
            if self._factory is ExperimentRunner:
                executor = ProcessPoolExecutor(max_workers=min(self.jobs, MAX_WORKERS))
                futures = {executor.submit(_run_in_worker, m, campaign.battery, control, m.id in reviewed,
                                           campaign.diagnose): m for m in chosen}
            else:  # a custom factory need not be picklable
                executor = ThreadPoolExecutor(max_workers=self.jobs)
                runner = self._factory(Path(tmp))
                futures = {executor.submit(_guarded, m, campaign.battery, control, runner, reviewed=m.id in reviewed,
                                           diagnose=campaign.diagnose, runner_factory=self._factory): m for m in chosen}
            with executor:
                try:
                    for future in as_completed(futures):
                        record = future.result()
                        done[record["id"]] = record
                        on_result(record)
                except BaseException:  # interrupted: do not run the rest of the queue first
                    executor.shutdown(wait=False, cancel_futures=True)
                    raise
        return [done[m.id] for m in chosen]


def _write(output_root: Path, results: dict[str, Any], now: datetime) -> Path:
    from crosslayer.core.mutation.report import render_html, render_markdown

    slug = re.sub(r"[^a-z0-9]+", "-", results["campaign"].lower()).strip("-") or "campaign"
    shard = results["shard"]
    part = f"-shard{shard['index']}of{shard['count']}" if shard else ""
    out = claim_dir(output_root, f"mutation-{slug}-{now:%Y%m%dT%H%M%SZ}{part}")
    for name, text in (("results.json", json.dumps(results, indent=2) + "\n"),
                       ("report.md", render_markdown(results)), ("report.html", render_html(results))):
        (out / name).write_text(text, encoding="utf-8", newline="\n")
    return out


def merge_campaigns(shards: Sequence[ShardOutput], output_root: Path, *,
                    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> CampaignResult:
    """One campaign report from a complete set of shards (see ``shard.load_shards``).

    The score is computed again from every per-mutant record by the function an
    undivided campaign uses, never from the shards' own scores.
    """
    first = shards[0].doc
    try:
        total = first["shard"]["selected"]
        placed = [(i, m) for s in shards for i, m in zip(s.record["positions"], s.doc["mutants"], strict=True)]
        placed.sort(key=lambda p: p[0])
        if [i for i, _ in placed] != list(range(total)):
            raise ConfigError(f"the shards do not cover each of the {total} selected mutants exactly once")
        records = [m for _, m in placed]
        conflicts = sorted({c for s in shards for c in s.doc["conflicts"]})
        contracts = {c for s in shards for c in s.doc["summary"]["contracts"]}
        results = {**first, "selected": total, "shard": None, "mutants": records, "conflicts": conflicts,
                   "summary": summarize(records, [b["id"] for b in first["battery"]], sorted(contracts))}
        return CampaignResult(results, _write(output_root, results, clock()), conflicts)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ConfigError(f"not valid campaign results: {type(exc).__name__}: {exc}",
                          location=str(shards[0].path)) from exc
