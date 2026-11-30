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

The unmodified system runs the whole battery first (the control) and must
PASS, so a broken test can't count as a detection. A mutant is *killed* when a
contract FAILs, *timeout* when the mutated system never finishes, *survived*
when every experiment passes, and *inconclusive* otherwise. A mutant that does
not build is *stillborn*; one that builds to the same artifact as the original
is *identical* and proven undetectable. Reviewed equivalents run anyway: if
one is killed, the review was wrong and the campaign fails.
"""

from __future__ import annotations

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
from crosslayer.core.orchestrator.suite import _parse_seeds
from crosslayer.core.verdict import Verdict

SCHEMA_VERSION = 1
METHOD = "mutation-campaign-v1"
CACHE_ENV = "CROSSLAYER_CACHE_DIR"
"""Workers point this at their scratch directory, so thousands of one-off
mutant builds never fill the user's build cache."""
_REQUIRED = {"schema_version", "name", "battery"}
_OPTIONAL = {"description", "parameters", "timeout_s", "sample", "seed", "operators", "diagnose", "equivalent"}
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
    battery = _battery(doc["battery"], path, overrides, timeout)
    adapters = {b.experiment.adapter for b in battery}
    if len(adapters) > 1:
        raise ConfigError(f"battery experiments use different adapters {sorted(adapters)}", location=f"{source}: battery")
    return Campaign(
        name=doc["name"].strip(), description=str(doc.get("description") or "").strip(), battery=battery,
        sample=_int(doc.get("sample"), f"{source}: sample", 1, None), seed=_int(doc.get("seed", 1), f"{source}: seed", 0, 1),
        operators=tuple(operators) if operators is not None else None, diagnose=diagnose,
        equivalent=_equivalents(doc.get("equivalent") or [], f"{source}: equivalent"), source_path=path,
    )


def _int(value: Any, loc: str, low: int, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < low:
        raise ConfigError(f"must be an integer of at least {low}", location=loc)
    return value


def _battery(raw: Any, path: Path, overrides: Mapping[str, Any], timeout: float | None) -> tuple[BatteryItem, ...]:
    if not isinstance(raw, list) or not raw:
        raise ConfigError("must be a non-empty list", location=f"{path}: battery")
    items: list[BatteryItem] = []
    for i, entry in enumerate(raw):
        where = f"{path}: battery[{i}]"
        if not isinstance(entry, Mapping) or not {"id", "path"} <= entry.keys() or entry.keys() - {"id", "path", "seeds"}:
            raise ConfigError("must have id and path, and optionally seeds", location=where)
        if not isinstance(entry["id"], str) or not _ID_RE.match(entry["id"]):
            raise ConfigError("must be lowercase letters, digits, '_' or '-'", location=f"{where}.id")
        experiment = load_experiment(path.parent / str(entry["path"]))
        if experiment.faults or experiment.inputs:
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
        raise ConfigError("battery ids must be distinct", location=f"{path}: battery")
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
    return replace(item.experiment, name=f"{item.experiment.name}~mutant", faults=(mutant.fault,), ground_truth=truth)


def _build_fingerprint(run: RunResult) -> str | None:
    return (run.manifest.get("build") or {}).get("fingerprint")


def _failed_contracts(run: RunResult) -> list[str]:
    return sorted(r.contract.id for r in run.results if r.verdict is Verdict.FAIL)


def run_mutant(mutant: MutantSpec, battery: Sequence[BatteryItem], original: str | None, runner: ExperimentRunner,
               *, diagnose: bool = False, runner_factory: Callable[[Path], ExperimentRunner] = ExperimentRunner,
               scratch: Path | None = None) -> dict[str, Any]:
    """Run the battery against one mutant until something decides its status."""
    started = time.monotonic()
    record: dict[str, Any] = {
        "id": mutant.id, "operator": mutant.operator, "description": mutant.description, "file": mutant.file,
        "line": mutant.line, "column": mutant.column, "original": mutant.original, "replacement": mutant.replacement,
        "source_line": mutant.source_line, "subsystem": mutant.subsystem, "interface": mutant.interface,
        "status": "survived", "killed_by": None, "contracts": [], "first_violation_ns": None, "localization": None,
        "rank": None, "diagnosis": None, "note": None, "runs": 0,
    }
    for item in battery:
        run = runner.run(mutated(item, mutant))
        record["runs"] += 1
        if run.verdict is Verdict.ERROR:
            error = run.manifest["errors"][0]
            if error["stage"] == "build":
                record.update(status="stillborn", note=str(error["message"])[:300])
            elif error["stage"] == "execute" and "timeout" in error["message"]:
                record.update(status="timeout", killed_by=item.id)
            else:
                record.update(status="error", note=f"{error['stage']}: {str(error['message'])[:300]}")
            break
        if run.verdict is Verdict.FAIL:
            if original is not None and _build_fingerprint(run) == original:
                record.update(status="error", note="a contract FAILed although the build is identical to the original: "
                                                   "the system is nondeterministic or its fingerprint is unsound")
                break
            localization = run.manifest["localization"]
            ranking = json.loads((run.bundle_dir / "localization.json").read_text(encoding="utf-8"))
            names = [h["subsystem"] for h in ranking["hypotheses"]]
            times = [r.first_violation_ns for r in run.results
                     if r.verdict is Verdict.FAIL and r.first_violation_ns is not None]
            record.update(
                status="killed", killed_by=item.id, contracts=_failed_contracts(run),
                first_violation_ns=min(times) if times else None,
                localization={"status": localization["status"], "top": localization["top"]},
                rank=names.index(mutant.subsystem) + 1 if mutant.subsystem in names else None)
            if diagnose and mutant.subsystem and names:
                from crosslayer.core.diagnosis.planner import diagnose as run_diagnosis

                found = run_diagnosis(run.bundle_dir, runner_for=runner_factory)
                record["diagnosis"] = {"top": found.top, "status": found.status, "experiments_run": len(found.steps)}
            break
        if original is not None and _build_fingerprint(run) == original:
            record.update(status="identical", note="builds to exactly the original artifact")
            break
        if run.verdict is Verdict.INCONCLUSIVE:
            record["status"] = "inconclusive"
            record["note"] = f"{item.id}: no contract failed, but not every contract could be judged"
        if scratch is not None:
            shutil.rmtree(run.bundle_dir, ignore_errors=True)
    record["duration_s"] = round(time.monotonic() - started, 3)
    return record


def _run_in_worker(mutant: MutantSpec, battery: Sequence[BatteryItem], original: str | None,
                   diagnose: bool) -> dict[str, Any]:
    """One mutant in a pool process: everything it writes, builds included, is temporary."""
    scratch = Path(tempfile.mkdtemp(prefix="crosslayer-mutant-"))
    os.environ[CACHE_ENV] = str(scratch / "cache")
    try:
        return run_mutant(mutant, battery, original, ExperimentRunner(scratch / "runs"), diagnose=diagnose,
                          scratch=scratch)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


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
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        """``only`` runs just these mutant ids, after the campaign's own filters."""
        self.output_root = output_root
        self.jobs = jobs
        self.only = only
        self._factory = runner_factory
        self._clock = clock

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
        return mutants

    def _control(self, campaign: Campaign) -> tuple[list[dict[str, Any]], str | None, list[str], dict[str, Any]]:
        """Run the battery on the unmodified system; anything but PASS stops the campaign."""
        with tempfile.TemporaryDirectory(prefix="crosslayer-control-") as tmp:
            runner = self._factory(Path(tmp))
            rows, fingerprint, contracts, adapter = [], None, set(), {}
            for item in campaign.battery:
                run = runner.run(item.experiment)
                if run.verdict is not Verdict.PASS:
                    bad = [r.contract.id for r in run.results if r.verdict not in (Verdict.PASS, Verdict.SKIPPED)]
                    raise ConfigError(f"control run {item.id!r} is {run.verdict.upper()} on the unmodified system "
                                      f"({', '.join(bad) or run.manifest['errors']}); fix it before mutating")
                fingerprint = fingerprint or _build_fingerprint(run)
                contracts |= {r.contract.id for r in run.results if r.verdict is Verdict.PASS}
                adapter = run.manifest["adapter"]
                rows.append({"id": item.id, "experiment": item.experiment.name,
                             "seed": item.experiment.seed, "control": "pass"})
            return rows, fingerprint, sorted(contracts), adapter

    def run(self, campaign: Campaign, *, on_result: Callable[[dict[str, Any]], None] | None = None) -> CampaignResult:
        population = self.population(campaign)
        chosen = select(campaign, population)
        if self.only is not None:
            unknown = sorted(set(self.only) - {m.id for m in chosen})
            if unknown:
                raise ConfigError(f"unknown mutants {unknown[:5]} (see `crosslayer mutate --list`)")
            chosen = [m for m in chosen if m.id in self.only]
        battery, original, contracts, adapter = self._control(campaign)
        records = self._run_all(campaign, chosen, original, on_result)

        reasons = {e.id: e.reason for e in campaign.equivalent}
        conflicts = []
        for r in records:
            if r["id"] not in reasons:
                continue
            if r["status"] == "survived":
                r.update(status="equivalent", note=reasons[r["id"]])
            elif r["status"] in ("killed", "timeout"):
                conflicts.append(f"{r['id']} was reviewed as equivalent but {r['killed_by']} detects it")
        results = {
            "schema_version": SCHEMA_VERSION, "method": METHOD, "campaign": campaign.name,
            "description": campaign.description, "adapter": adapter["name"], "system": adapter["system_version"],
            "source": _shown(campaign.source_path), "seed": campaign.seed,
            "population": len(population), "selected": len(chosen), "battery": battery, "mutants": records,
            "summary": summarize(records, [b["id"] for b in battery], contracts),
        }
        return CampaignResult(results, self._write(campaign, results), conflicts)

    def _run_all(self, campaign: Campaign, chosen: Sequence[MutantSpec], original: str | None,
                 on_result: Callable[[dict[str, Any]], None] | None) -> list[dict[str, Any]]:
        done: dict[str, dict[str, Any]] = {}
        executor: Executor
        with tempfile.TemporaryDirectory(prefix="crosslayer-mutants-") as tmp:
            if self._factory is ExperimentRunner:
                executor = ProcessPoolExecutor(max_workers=self.jobs)
                futures = {executor.submit(_run_in_worker, m, campaign.battery, original, campaign.diagnose): m
                           for m in chosen}
            else:  # a custom factory need not be picklable
                executor = ThreadPoolExecutor(max_workers=self.jobs)
                runner = self._factory(Path(tmp))
                futures = {executor.submit(run_mutant, m, campaign.battery, original, runner,
                                           diagnose=campaign.diagnose, runner_factory=self._factory): m for m in chosen}
            with executor:
                for future in as_completed(futures):
                    record = future.result()
                    done[record["id"]] = record
                    if on_result:
                        on_result(record)
        return [done[m.id] for m in chosen]

    def _write(self, campaign: Campaign, results: dict[str, Any]) -> Path:
        from crosslayer.core.mutation.report import render_html, render_markdown

        slug = re.sub(r"[^a-z0-9]+", "-", campaign.name.lower()).strip("-") or "campaign"
        base, n = f"mutation-{slug}-{self._clock():%Y%m%dT%H%M%SZ}", 1
        out = self.output_root / base
        while out.exists():
            out, n = self.output_root / f"{base}-{n}", n + 1
        out.mkdir(parents=True)
        for name, text in (("results.json", json.dumps(results, indent=2) + "\n"),
                           ("report.md", render_markdown(results)), ("report.html", render_html(results))):
            (out / name).write_text(text, encoding="utf-8", newline="\n")
        return out
