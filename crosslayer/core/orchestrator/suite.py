"""Experiment suites: several experiments, expected verdicts, dependency order.

::

    schema_version: 1
    name: reference
    experiments:
      - id: baseline
        path: baseline.yaml              # relative to this file
      - id: silent_drop
        path: fault_silent_drop.yaml
        expect: fail                     # a fault experiment *should* fail
        expect_contracts: [pipeline.rx_accounted]   # optional: and for this reason
        depends_on: [baseline]

      - id: random_programs
        path: random.yaml
        seeds: {count: 20}               # or a list: [1, 2, 3]

An experiment runs only if every experiment it depends on **met its
expectation**; otherwise it is *blocked*. A fault experiment's FAIL means
nothing if the system also fails without the fault, so faults depend on the
baseline. Order is a topological sort (Kahn's algorithm) with file order as
the tie-breaker, so runs are deterministic. Cycles are configuration errors
and name the cycle.

``expect_contracts`` names contracts that must be among the FAILs of an entry
that expects FAIL. Without it any failure counts as detecting the fault, even
one that has nothing to do with it.

With ``fail_on``, an entry that expects PASS and got FAIL counts as PASS when
every failing contract is below that severity; entries expecting a fault are
judged as before. Waivers (``core/contracts/waivers.py``) work the same way for
the contracts they cover. A contract that is waived in a baseline proves
nothing in the fault experiments that depend on it, so its FAIL does not count
as a detection there.

``seeds`` turns an entry into a *sweep*: one run per seed, with ids
``<id>@<seed>``, each of which must meet the expectation. A dependency on a
sweep means every seed of it, except between two sweeps over the same seeds,
where seed ``n`` depends only on seed ``n``. Runs whose normalization stats
carry ``coverage`` bins (``{group: {bin: hits}}``) are summed per sweep, and
the suite report lists bins no seed hit.

``resources: {bench: 1}`` says what an entry occupies while it runs. Entries
that use the same resource never overlap beyond what the largest of them needs
under ``-j``, stay on one shard under ``--shard``, and take turns between
workers of a job queue, which also match ``labels`` (``core/jobs``).
"""

from __future__ import annotations

import json
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import FIRST_COMPLETED, Executor, Future, ProcessPoolExecutor, ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Collection, Iterable, Mapping, Sequence

from crosslayer.core.artifacts.report import coverage_bins
from crosslayer.core.contracts.loader import read_document
from crosslayer.core.contracts.model import Criticality
from crosslayer.core.contracts.waivers import Waiver, WaiverUse, judge, waiver_messages, waiver_state
from crosslayer.core.errors import ConfigError
from crosslayer.core.orchestrator.experiment import ExperimentConfig, load_experiment
from crosslayer.core.orchestrator.runner import ExperimentRunner
from crosslayer.core.orchestrator.shard import Shard, assign, digest, load_durations
from crosslayer.core.verdict import Verdict

SCHEMA_VERSION = 1
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_DOC_KEYS = {"schema_version", "name", "description", "experiments"}
_ENTRY_KEYS = {"id", "path", "expect", "expect_contracts", "depends_on", "seeds", "resources", "labels"}
MAX_SEEDS = 1000
FAIL_FAST = "fail-fast"
NOT_SELECTED = "not selected"
OTHER_SHARD = "other shard"
SATISFIED = ("met", "flaky")
"""Statuses that satisfy the expectation, and so do not block what depends on them."""
STATUSES = ("met", "flaky", "unmet", "blocked", "skipped")
MAX_RETRIES = 20


@dataclass(frozen=True)
class SuiteEntry:
    id: str
    experiment: ExperimentConfig
    expect: Verdict = Verdict.PASS
    depends_on: tuple[str, ...] = ()
    sweep: str | None = None
    """The declared id when this entry is one seed of a sweep."""
    expect_contracts: tuple[str, ...] = ()
    """Contracts that must FAIL for an ``expect: fail`` entry to be met."""
    resources: Mapping[str, int] = field(default_factory=dict)
    """Named things it occupies while it runs, and how many of each."""
    labels: tuple[str, ...] = ()
    """What a queue worker must offer to run it."""


@dataclass(frozen=True)
class Policy:
    """How an entry's runs are judged and repeated; the same for every entry of a suite run."""
    fail_on: Criticality | None = None
    retries: int = 0
    waivers: tuple[Waiver, ...] = ()
    """The waivers in force, so without the expired ones."""


@dataclass(frozen=True)
class Suite:
    name: str
    entries: tuple[SuiteEntry, ...]
    description: str = ""
    source_path: Path | None = None


@dataclass(frozen=True)
class Attempt:
    """One run of an entry. ``verdict`` is the one judged against ``expect`` (after ``--fail-on`` and waivers)."""
    verdict: Verdict
    run_id: str
    bundle_dir: Path
    seconds: float = 0.0
    """Wall-clock time the run took."""
    failed: tuple[str, ...] = ()
    """Contracts that FAILed, waived or not."""
    waived: tuple[WaiverUse, ...] = ()
    exceeded: tuple[WaiverUse, ...] = ()
    """Failures a waiver covers, but with more violations than it allows."""

    def matches(self, entry: SuiteEntry) -> bool:
        return self.verdict is entry.expect and set(entry.expect_contracts) <= set(self.failed)

    def to_dict(self) -> dict[str, Any]:
        return {"run_id": self.run_id, "bundle": self.bundle_dir.name, "verdict": str(self.verdict),
                "seconds": round(self.seconds, 3), "failed": list(self.failed),
                "waived": [u.to_dict() for u in self.waived], "exceeded": [u.to_dict() for u in self.exceeded]}


@dataclass
class SuiteEntryResult:
    entry: SuiteEntry
    status: str
    """``met``, ``flaky`` (met only on a retry), ``unmet``, ``blocked``, or ``skipped``
    (``skip_reason`` says why)."""
    verdict: Verdict | None = None
    run_id: str | None = None
    bundle_dir: Path | None = None
    blocked_by: list[str] = field(default_factory=list)
    coverage: dict[str, dict[str, int]] | None = None
    """Coverage bins from the run's normalization stats, if it reported any."""
    skip_reason: str | None = None
    """``fail-fast`` (after a stop) or ``not selected`` (outside ``only``)."""
    attempts: list[Attempt] = field(default_factory=list)
    """Every run of the entry, in order; the last one is the result's own bundle."""
    note: str | None = None
    """Why an unmet entry missed, when its verdict alone does not say."""

    @property
    def waived(self) -> tuple[WaiverUse, ...]:
        """The waivers that excused failures in the run that counts."""
        return self.attempts[-1].waived if self.attempts else ()

    def explain(self) -> str:
        """Expected against actual, for an entry that missed."""
        text = f"expected {self.entry.expect.upper()}, got {self.verdict.upper() if self.verdict else 'none'}"
        return f"{text}: {self.note}" if self.note else text

    @property
    def seconds(self) -> float:
        """Wall-clock time over every attempt (0 when nothing ran)."""
        return sum(a.seconds for a in self.attempts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.entry.id,
            "sweep": self.entry.sweep,
            "seed": self.entry.experiment.seed,
            "experiment": self.entry.experiment.name,
            "adapter": self.entry.experiment.adapter,
            "expect": str(self.entry.expect),
            "expect_contracts": list(self.entry.expect_contracts),
            "resources": dict(self.entry.resources),
            "labels": list(self.entry.labels),
            "verdict": str(self.verdict) if self.verdict else None,
            "status": self.status,
            "run_id": self.run_id,
            "bundle": self.bundle_dir.name if self.bundle_dir else None,
            "depends_on": list(self.entry.depends_on),
            "blocked_by": self.blocked_by,
            "skip_reason": self.skip_reason,
            "note": self.note,
            "seconds": round(self.seconds, 3),
            "attempts": [a.to_dict() for a in self.attempts],
        }


@dataclass(frozen=True)
class ChangeSelection:
    """The entries a change since git ref ``ref`` can affect (see ``changes.select_changed``)."""
    ref: str
    ids: frozenset[str]


@dataclass
class SuiteResult:
    suite: Suite
    suite_dir: Path
    results: list[SuiteEntryResult]
    only: tuple[str, ...] | None = None
    """The ``only`` selection this run used, as given."""
    since_ref: str | None = None
    """The git ref the selection was computed against (``--since-ref``)."""
    waivers: list[tuple[Waiver, str]] = field(default_factory=list)
    """Every waiver given, with what became of it (``waiver_state``)."""
    shard: dict[str, Any] | None = None
    """Which part of the suite this is (``index``, ``count``) and what ``crosslayer merge``
    compares: digests of the ``inputs`` and of the ``assignment``, and the wall-clock ``seconds``."""

    @property
    def passed(self) -> bool:
        """Every selected experiment met its expectation, possibly on a retry (unselected ones and
        those of other shards do not count), and no waiver has expired."""
        return (all(r.status in SATISFIED or r.skip_reason in (NOT_SELECTED, OTHER_SHARD) for r in self.results)
                and not any(state == "expired" for _, state in self.waivers))


# -- loading -----------------------------------------------------------------------


def _find_cycle(nodes: set[str], deps: Mapping[str, tuple[str, ...]]) -> list[str]:
    """Return one dependency cycle among ``nodes`` as a path, e.g. [a, b, a]."""
    state: dict[str, int] = {}  # 1 = on the current path, 2 = finished
    path: list[str] = []

    def visit(node: str) -> list[str] | None:
        state[node] = 1
        path.append(node)
        for dep in deps[node]:
            if dep not in nodes:
                continue
            if state.get(dep) == 1:
                return path[path.index(dep):] + [dep]
            if dep not in state:
                found = visit(dep)
                if found:
                    return found
        path.pop()
        state[node] = 2
        return None

    for node in sorted(nodes):
        if node not in state:
            found = visit(node)
            if found:
                return found
    return sorted(nodes)  # unreachable when a cycle exists; kept as a safe fallback


def execution_order(entries: tuple[SuiteEntry, ...]) -> list[SuiteEntry]:
    """Kahn's algorithm. Ties are broken by position in the file."""
    position = {e.id: i for i, e in enumerate(entries)}
    by_id = {e.id: e for e in entries}
    remaining = {e.id: set(e.depends_on) for e in entries}
    ready = sorted((i for i, deps in remaining.items() if not deps), key=position.__getitem__)
    order: list[SuiteEntry] = []
    while ready:
        current = ready.pop(0)
        order.append(by_id[current])
        del remaining[current]
        newly_ready = []
        for other, deps in remaining.items():
            if current in deps:
                deps.discard(current)
                if not deps:
                    newly_ready.append(other)
        ready = sorted(ready + newly_ready, key=position.__getitem__)
    if remaining:
        cycle = _find_cycle(set(remaining), {e.id: e.depends_on for e in entries})
        raise ConfigError(f"dependency cycle: {' -> '.join(cycle)}")
    return order


def load_suite(path: Path) -> Suite:
    path = path.resolve()
    source = str(path)
    doc = read_document(path)
    if not isinstance(doc, Mapping):
        raise ConfigError("suite must be a mapping", location=source)
    unknown = doc.keys() - _DOC_KEYS
    if unknown:
        raise ConfigError(f"unknown keys {sorted(unknown)}", location=source)
    if doc.get("schema_version") != SCHEMA_VERSION:
        raise ConfigError(f"schema_version must be {SCHEMA_VERSION}", location=source)
    name = doc.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ConfigError("'name' is required", location=source)
    raw_entries = doc.get("experiments")
    if not isinstance(raw_entries, list) or not raw_entries:
        raise ConfigError("'experiments' must be a non-empty list", location=source)

    declared: list[tuple[SuiteEntry, tuple[int, ...] | None]] = []
    for i, raw in enumerate(raw_entries):
        where = f"{source}: experiments[{i}]"
        if not isinstance(raw, Mapping):
            raise ConfigError("entry must be a mapping", location=where)
        unknown = raw.keys() - _ENTRY_KEYS
        if unknown:
            raise ConfigError(f"unknown keys {sorted(unknown)}", location=where)
        entry_id = raw.get("id")
        if not isinstance(entry_id, str) or not _ID_RE.match(entry_id):
            raise ConfigError("'id' must be lowercase letters, digits, '_' or '-'", location=where)
        if not isinstance(raw.get("path"), str):
            raise ConfigError("'path' is required", location=where)
        try:
            expect = Verdict(raw.get("expect", "pass"))
        except ValueError:
            raise ConfigError(f"expect must be one of {[v.value for v in Verdict]}", location=where) from None
        depends = raw.get("depends_on") or []
        if isinstance(depends, str):
            depends = [depends]
        if not isinstance(depends, list) or not all(isinstance(d, str) for d in depends):
            raise ConfigError("'depends_on' must be a list of ids", location=where)
        seeds = _parse_seeds(raw["seeds"], f"{where}.seeds") if "seeds" in raw else None
        named = raw.get("expect_contracts", [])
        if not isinstance(named, list) or not all(isinstance(c, str) and c for c in named):
            raise ConfigError("must be a list of contract ids", location=f"{where}.expect_contracts")
        if named and expect is not Verdict.FAIL:
            raise ConfigError("only an entry with 'expect: fail' has contracts that must fail",
                              location=f"{where}.expect_contracts")
        labels = raw.get("labels", [])
        if not isinstance(labels, list) or not all(isinstance(x, str) and _ID_RE.match(x) for x in labels):
            raise ConfigError("must be a list of names (lowercase letters, digits, '_' or '-')", location=f"{where}.labels")
        declared.append((SuiteEntry(entry_id, load_experiment(path.parent / raw["path"]), expect, tuple(depends),
                                    expect_contracts=tuple(named), labels=tuple(labels),
                                    resources=parse_resources(raw.get("resources", {}), f"{where}.resources")), seeds))

    ids = [e.id for e, _ in declared]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ConfigError(f"duplicate experiment ids {duplicates}", location=source)
    for entry, _ in declared:
        if entry.id in entry.depends_on:
            raise ConfigError(f"'{entry.id}' depends on itself", location=source)
        missing = sorted(set(entry.depends_on) - set(ids))
        if missing:
            raise ConfigError(f"'{entry.id}' depends on unknown experiments {missing}", location=source)

    entries = _expand_sweeps(declared)
    suite = Suite(name.strip(), tuple(entries), str(doc.get("description") or "").strip(), path)
    execution_order(suite.entries)  # reject cycles at load time
    return suite


def parse_resources(raw: Any, where: str) -> dict[str, int]:
    """``{name: how many}``, each a positive integer."""
    if not isinstance(raw, Mapping):
        raise ConfigError("must be a mapping such as {bench: 1}", location=where)
    for name, amount in raw.items():
        if not isinstance(name, str) or not _ID_RE.match(name):
            raise ConfigError(f"resource name {name!r} must be lowercase letters, digits, '_' or '-'", location=where)
        if isinstance(amount, bool) or not isinstance(amount, int) or not 1 <= amount <= 1_000_000:
            raise ConfigError("must be a positive integer", location=f"{where}.{name}")
    return dict(raw)


def _parse_seeds(raw: Any, where: str) -> tuple[int, ...]:
    """``[1, 2, 3]`` or ``{count: N, start: S}`` (start defaults to 1)."""
    if isinstance(raw, Mapping):
        unknown = raw.keys() - {"count", "start"}
        if unknown:
            raise ConfigError(f"unknown keys {sorted(unknown)} (allowed: count, start)", location=where)
        count, start = raw.get("count"), raw.get("start", 1)
        for key, value in (("count", count), ("start", start)):
            if isinstance(value, bool) or not isinstance(value, int) or value < (1 if key == "count" else 0):
                raise ConfigError(f"'{key}' must be a {'positive' if key == 'count' else 'non-negative'} integer",
                                  location=where)
        assert isinstance(count, int) and isinstance(start, int)
        seeds = tuple(range(start, start + count))
    elif isinstance(raw, list) and raw and all(isinstance(s, int) and not isinstance(s, bool) and s >= 0 for s in raw):
        seeds = tuple(raw)
        if len(set(seeds)) != len(seeds):
            raise ConfigError("seeds must be distinct", location=where)
    else:
        raise ConfigError("must be a non-empty list of non-negative integers or {count: N, start: S}",
                          location=where)
    if len(seeds) > MAX_SEEDS:
        raise ConfigError(f"at most {MAX_SEEDS} seeds per sweep", location=where)
    return seeds


def _expand_sweeps(declared: list[tuple[SuiteEntry, tuple[int, ...] | None]]) -> list[SuiteEntry]:
    """One entry per (entry, seed); dependencies on a sweep fan out or pair by seed."""
    seeds_of = {entry.id: seeds for entry, seeds in declared}

    def deps_for(depends: tuple[str, ...], own_seeds: tuple[int, ...] | None, seed: int | None) -> tuple[str, ...]:
        out: list[str] = []
        for dep in depends:
            dep_seeds = seeds_of[dep]
            if dep_seeds is None:
                out.append(dep)
            elif seed is not None and dep_seeds == own_seeds:
                out.append(f"{dep}@{seed}")
            else:
                out.extend(f"{dep}@{s}" for s in dep_seeds)
        return tuple(out)

    entries: list[SuiteEntry] = []
    for entry, seeds in declared:
        if seeds is None:
            entries.append(replace(entry, depends_on=deps_for(entry.depends_on, None, None)))
            continue
        for seed in seeds:
            entries.append(replace(entry, id=f"{entry.id}@{seed}", experiment=entry.experiment.with_seed(seed),
                                   depends_on=deps_for(entry.depends_on, seeds, seed), sweep=entry.id))
    return entries


def select_entries(suite: Suite, only: Iterable[str]) -> set[str]:
    """Ids of the entries ``only`` names plus everything they depend on, transitively.

    A name is an entry id, a sweep's declared id (all of its seeds), or one
    seed as ``<id>@<seed>``. Unknown names are a ``ConfigError`` that lists
    the valid ones.
    """
    by_id = {e.id: e for e in suite.entries}
    names = list(only)
    if not names:
        raise ConfigError("'only' must name at least one experiment")
    chosen: set[str] = set()
    for name in names:
        matched = [e.id for e in suite.entries if e.id == name or e.sweep == name]
        if not matched:
            valid = sorted({e.sweep or e.id for e in suite.entries} | set(by_id))
            raise ConfigError(f"unknown experiment '{name}' in only (valid: {', '.join(valid)})")
        chosen.update(matched)
    return dependency_closure(suite, chosen)


def dependency_closure(suite: Suite, ids: Iterable[str]) -> set[str]:
    """``ids`` plus every entry they depend on, transitively."""
    by_id = {e.id: e for e in suite.entries}
    chosen = set(ids)
    stack = list(chosen)
    while stack:
        for dep in by_id[stack.pop()].depends_on:
            if dep not in chosen:
                chosen.add(dep)
                stack.append(dep)
    return chosen


def split_suite(suite: Suite, selected: Collection[str] | None, count: int,
                durations: Path | None = None) -> dict[str, int]:
    """Selected entry id -> the shard that runs it.

    Entries that name the same resource stay together, because shards cannot
    see each other and would otherwise use one bench at the same time.
    Dependencies may cross shards: each shard runs its own entries as if those
    elsewhere had met their expectation, and the merge applies what really happened.
    """
    entries = [e for e in execution_order(suite.entries) if selected is None or e.id in selected]
    seconds = load_durations(durations, {e.id for e in entries}, {
        e.id: (e.experiment.name, e.experiment.seed) for e in entries}) if durations else {}
    units: list[tuple[set[str], list[str]]] = []  # (resource names, ids)
    for e in entries:
        names, ids = set(e.resources), [e.id]
        for unit in [u for u in units if u[0] & names]:
            units.remove(unit)
            names, ids = names | unit[0], unit[1] + ids
        units.append((names, ids))
    return assign([ids for _, ids in units], seconds, count)


def plan_entries(suite: Suite, selected: Collection[str] | None = None) -> list[dict[str, Any]]:
    """The suite's entries in execution order, as plain data, without running anything.

    ``selected`` is the set of ids a run would execute (from ``select_entries``
    or a change selection); None means all. Each entry's ``selected`` flag says
    whether it is in that set.
    """
    return [{
        "id": e.id, "sweep": e.sweep, "seed": e.experiment.seed, "experiment": e.experiment.name,
        "adapter": e.experiment.adapter, "expect": str(e.expect), "depends_on": list(e.depends_on),
        "selected": selected is None or e.id in selected,
    } for e in execution_order(suite.entries)]


def sweep_summaries(results: list[SuiteEntryResult]) -> list[dict[str, Any]]:
    """Per sweep: seed counts by status, and coverage bins summed over the seeds that ran."""
    sweeps: dict[str, list[SuiteEntryResult]] = {}
    for r in results:
        if r.entry.sweep is not None:
            sweeps.setdefault(r.entry.sweep, []).append(r)
    summaries = []
    for sweep_id, runs in sweeps.items():
        coverage: dict[str, dict[str, int]] = {}
        for r in runs:
            for group, bins in (r.coverage or {}).items():
                total = coverage.setdefault(group, {})
                for bin_name, hits in bins.items():
                    total[bin_name] = total.get(bin_name, 0) + hits
        summaries.append({
            "sweep": sweep_id,
            "seeds": [r.entry.experiment.seed for r in runs],
            "counts": {s: sum(r.status == s for r in runs) for s in STATUSES},
            "coverage": coverage,
            "never_hit": {g: sorted(b for b, n in bins.items() if n == 0) for g, bins in coverage.items()
                          if any(n == 0 for n in bins.values())},
        })
    return summaries


def _coverage_of(bundle_dir: Path | None) -> dict[str, dict[str, int]] | None:
    """``stats.coverage`` from a bundle's normalization.json, when it has the bin shape."""
    if bundle_dir is None or not (bundle_dir / "normalization.json").is_file():
        return None
    return coverage_bins(json.loads((bundle_dir / "normalization.json").read_text(encoding="utf-8")).get("stats"))


# -- running -----------------------------------------------------------------------


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "suite"


_WORKER_RUNNERS: dict[Path, ExperimentRunner] = {}


def _run_attempts(runner: ExperimentRunner, entry: SuiteEntry, policy: Policy) -> list[Attempt]:
    """Run ``entry`` until it matches its expectation, at most ``1 + policy.retries`` times."""
    attempts: list[Attempt] = []
    for _ in range(1 + policy.retries):
        started = time.perf_counter()
        run = runner.run(entry.experiment)
        seconds = time.perf_counter() - started
        attempt = Attempt(run.verdict, run.run_id, run.bundle_dir, seconds,
                          tuple(sorted(r.contract.id for r in run.results if r.verdict is Verdict.FAIL)))
        if entry.expect is Verdict.PASS and attempt.failed:
            judged = judge((r.to_dict() for r in run.results), run.verdict, entry.experiment.name,
                           policy.waivers, policy.fail_on)
            attempt = replace(attempt, verdict=judged.verdict, waived=judged.applied, exceeded=judged.exceeded)
        attempts.append(attempt)
        if attempt.matches(entry):
            break
    return attempts


def _run_in_worker(runs_dir: Path, entry: SuiteEntry, policy: Policy) -> list[Attempt]:
    """Run one entry in a pool process, reusing that process's runner."""
    runner = _WORKER_RUNNERS.get(runs_dir)
    if runner is None:
        runner = _WORKER_RUNNERS[runs_dir] = ExperimentRunner(runs_dir)
    return _run_attempts(runner, entry, policy)


def _waived_upstream(entry: SuiteEntry, done: Mapping[str, SuiteEntryResult]) -> set[str]:
    """Contracts that failed under a waiver in anything ``entry`` depends on, transitively."""
    found: set[str] = set()
    stack, seen = list(entry.depends_on), set(entry.depends_on)
    while stack:
        result = done.get(stack.pop())
        if result is None:
            continue
        found |= {u.waiver.contract for u in result.waived}
        new = set(result.entry.depends_on) - seen
        seen |= new
        stack += new
    return found


def settle(entry: SuiteEntry, done: Mapping[str, SuiteEntryResult], attempts: Sequence[Attempt] = (), *,
           skip_reason: str | None = None) -> SuiteEntryResult | None:
    """An entry's result, from its own attempts and the results of what it depends on.

    None means it is ready to run. This is the only place that decides a
    status, so a suite gives the same answer however its runs were spread.
    """
    if skip_reason is not None:
        return SuiteEntryResult(entry, "skipped", skip_reason=skip_reason)
    blockers = [d for d in entry.depends_on if d not in done
                or (done[d].status not in SATISFIED and done[d].skip_reason != OTHER_SHARD)]
    if blockers:
        return SuiteEntryResult(entry, "blocked", blocked_by=blockers)
    if not attempts:
        return None
    last, note = attempts[-1], None
    met = last.matches(entry)
    if entry.expect is Verdict.FAIL and last.verdict is Verdict.FAIL:
        upstream = _waived_upstream(entry, done)
        counted = [c for c in last.failed if c not in upstream]
        missing = [c for c in entry.expect_contracts if c not in counted]
        met = bool(counted) and not missing
        if missing:
            note = f"{', '.join(missing)} should have failed; failed: {', '.join(counted) or 'nothing that counts'}"
        elif not counted:
            note = f"only {', '.join(last.failed)} failed, which is waived in what this depends on"
    status = "unmet" if not met else "met" if len(attempts) == 1 else "flaky"
    return SuiteEntryResult(entry, status, last.verdict, last.run_id, last.bundle_dir,
                            coverage=_coverage_of(last.bundle_dir), attempts=list(attempts), note=note)


def claim_dir(root: Path, base: str) -> Path:
    """A new directory ``base`` (or ``base-1``, ...) under ``root``. Creating it is the
    claim, so commands started in the same second, such as two shards, never share one."""
    n = 0
    while True:
        try:
            candidate = root / (f"{base}-{n}" if n else base)
            candidate.mkdir(parents=True)
            return candidate
        except FileExistsError:
            n += 1


def suite_dir(root: Path, name: str, now: datetime, shard: Mapping[str, Any] | None = None) -> Path:
    part = f"-shard{shard['index']}of{shard['count']}" if shard and shard["count"] > 1 else ""
    return claim_dir(root, f"suite-{_slug(name)}-{now:%Y%m%dT%H%M%SZ}{part}")


class SuiteRunner:
    def __init__(
        self,
        output_root: Path,
        *,
        runner_factory: Callable[[Path], ExperimentRunner] = ExperimentRunner,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        jobs: int = 1,
        fail_on: Criticality | None = None,
        retries: int = 0,
        waivers: Sequence[Waiver] = (),
    ) -> None:
        """``jobs`` > 1 runs experiments whose dependencies are done in parallel:
        in worker processes with the default runner, in threads with a custom
        ``runner_factory`` (which need not be picklable). ``retries`` re-runs an
        experiment that misses its expectation up to that many more times; one
        that matches on a retry is ``flaky``, and every attempt keeps its bundle.
        ``waivers`` that expired before today (UTC) excuse nothing and fail the suite."""
        if isinstance(retries, bool) or not isinstance(retries, int) or not 0 <= retries <= MAX_RETRIES:
            raise ConfigError(f"retries must be an integer from 0 to {MAX_RETRIES}, got {retries!r}")
        if isinstance(jobs, bool) or not isinstance(jobs, int) or jobs < 1:
            raise ConfigError(f"jobs must be a positive integer, got {jobs!r}")
        self.output_root = output_root
        self._runner_factory = runner_factory
        self._clock = clock
        self.jobs = jobs
        today = clock().date()
        self.waivers = tuple(waivers)
        self.policy = Policy(fail_on, retries, tuple(w for w in self.waivers if not w.expired(today)))

    def run(
        self,
        suite: Suite,
        *,
        on_result: Callable[[SuiteEntryResult], None] | None = None,
        fail_fast: bool = False,
        only: Iterable[str] | None = None,
        since: ChangeSelection | None = None,
        shard: Shard | None = None,
        durations: Path | None = None,
    ) -> SuiteResult:
        """``only`` runs the named experiments and what they depend on (see
        ``select_entries``); ``since`` runs the ones a git change affects; the
        rest are reported as skipped. The two exclude each other. ``shard`` runs
        one part of that selection (``split_suite``), balanced by ``durations``."""
        if only is not None and since is not None:
            raise ConfigError("'only' and a change selection cannot be combined")
        only_names = tuple(only) if only is not None else None
        selected = select_entries(suite, only_names) if only_names is not None else None
        if since is not None:
            selected = set(since.ids)
        # Validate every experiment that will run (adapter, faults, contracts) before
        # running any of them, so a mistake in the last entry cannot leave a half-run suite.
        planner = self._runner_factory(self.output_root)
        inputs = check_entries(planner, suite, selected, hashed=shard is not None)
        record: dict[str, Any] | None = None
        mine: set[str] | None = None
        if shard is not None:
            assignment = split_suite(suite, selected, shard.count, durations)
            mine = {i for i, n in assignment.items() if n == shard.index}
            record = shard_record(shard, assignment, inputs, self.policy, self.waivers)

        started = time.monotonic()
        out = suite_dir(self.output_root, suite.name, self._clock(), record)
        order = execution_order(suite.entries)
        run = self._run_sequential if self.jobs == 1 else self._run_parallel
        results = run(order, out / "runs", on_result, fail_fast, selected, mine)
        if record is not None:
            record["seconds"] = round(time.monotonic() - started, 3)
        outcome = SuiteResult(suite, out, results, only_names, since.ref if since else None, shard=record)
        outcome.waivers = waiver_states(outcome, self.waivers, set(self.waivers) - set(self.policy.waivers))
        write_outputs(outcome)
        return outcome

    @staticmethod
    def _skip_reason(entry: SuiteEntry, stopped: bool, selected: set[str] | None, mine: set[str] | None) -> str | None:
        if selected is not None and entry.id not in selected:
            return NOT_SELECTED
        if mine is not None and entry.id not in mine:
            return OTHER_SHARD
        return FAIL_FAST if stopped else None

    def _run_sequential(
        self, order: list[SuiteEntry], runs_dir: Path,
        on_result: Callable[[SuiteEntryResult], None] | None, fail_fast: bool,
        selected: set[str] | None, mine: set[str] | None,
    ) -> list[SuiteEntryResult]:
        runner = self._runner_factory(runs_dir)
        done: dict[str, SuiteEntryResult] = {}
        stopped = False
        for entry in order:
            result = settle(entry, done, skip_reason=self._skip_reason(entry, stopped, selected, mine))
            if result is None:
                result = settle(entry, done, _run_attempts(runner, entry, self.policy))
                assert result is not None
            done[entry.id] = result
            stopped = stopped or (fail_fast and result.status == "unmet")
            if on_result:
                on_result(result)
        return list(done.values())

    def _run_parallel(
        self, order: list[SuiteEntry], runs_dir: Path,
        on_result: Callable[[SuiteEntryResult], None] | None, fail_fast: bool,
        selected: set[str] | None, mine: set[str] | None,
    ) -> list[SuiteEntryResult]:
        """Start each entry once every dependency has finished and its resources are free; report in ``order``."""
        done: dict[str, SuiteEntryResult] = {}
        pending = list(order)
        running: dict[Future[list[Attempt]], SuiteEntry] = {}
        stopped = False
        # How many benches there are is not known here, only what one entry may hold at once.
        capacity: dict[str, int] = {}
        for e in order:
            for name, amount in e.resources.items():
                capacity[name] = max(amount, capacity.get(name, 0))

        def free(entry: SuiteEntry) -> bool:
            return all(amount + sum(e.resources.get(name, 0) for e in running.values()) <= capacity[name]
                       for name, amount in entry.resources.items())

        def record(result: SuiteEntryResult) -> None:
            nonlocal stopped
            done[result.entry.id] = result
            stopped = stopped or (fail_fast and result.status == "unmet")
            if on_result:
                on_result(result)

        executor: Executor
        if self._runner_factory is ExperimentRunner:
            executor = ProcessPoolExecutor(max_workers=self.jobs)
            submit = lambda e: executor.submit(  # noqa: E731
                _run_in_worker, runs_dir, e, self.policy)
        else:
            local = self._runner_factory(runs_dir)

            executor = ThreadPoolExecutor(max_workers=self.jobs)
            submit = lambda e: executor.submit(  # noqa: E731
                _run_attempts, local, e, self.policy)
        with executor:
            while pending or running:
                for entry in list(pending):
                    if any(d not in done for d in entry.depends_on):
                        continue  # a dependency is still pending or running
                    if not stopped and len(running) >= self.jobs:
                        break
                    result = settle(entry, done, skip_reason=self._skip_reason(entry, stopped, selected, mine))
                    if result is None and not free(entry):
                        continue
                    pending.remove(entry)
                    if result is not None:
                        record(result)
                    else:
                        running[submit(entry)] = entry
                if not running:
                    continue
                finished, _ = wait(running, return_when=FIRST_COMPLETED)
                for future in finished:
                    result = settle(running.pop(future), done, future.result())
                    assert result is not None
                    record(result)
        return [done[entry.id] for entry in order]


def check_entries(planner: ExperimentRunner, suite: Suite, selected: Collection[str] | None, *,
                  hashed: bool) -> list[Any]:
    """Validate every selected entry without running it. With ``hashed``, also return what
    identifies the suite wherever its files live, which includes each experiment's config hash
    and the version of the system under test."""
    inputs: list[Any] = [suite.name, [e.id for e in suite.entries]]
    for entry in suite.entries:
        if selected is not None and entry.id not in selected:
            continue
        try:
            plan = planner.plan(entry.experiment)
            unknown = sorted(set(entry.expect_contracts) - {c.id for c in plan.contracts})
            if unknown:
                raise ConfigError(f"expect_contracts names contracts it does not evaluate: {unknown}")
        except ConfigError as exc:
            raise ConfigError(f"experiment '{entry.id}': {exc}") from exc
        if hashed:
            system = plan.adapter.describe_for(entry.experiment.parameters, entry.experiment.base_dir)
            inputs.append([entry.id, entry.expect, entry.expect_contracts, entry.depends_on,
                           entry.experiment.config_hash(plan.adapter_contracts), system.adapter_version,
                           system.system_version])
    return inputs


def shard_record(shard: Shard, assignment: Mapping[str, int], inputs: list[Any], policy: Policy,
                 waivers: Sequence[Waiver]) -> dict[str, Any]:
    """What an output says about itself so that a merge can tell whether the parts belong together."""
    return {"index": shard.index, "count": shard.count, "assignment": digest(assignment), "inputs": digest(
        [inputs, policy.fail_on, policy.retries, [w.to_dict() for w in waivers]])}


def waiver_states(outcome: SuiteResult, waivers: Sequence[Waiver],
                  expired: Collection[Waiver]) -> list[tuple[Waiver, str]]:
    """What became of each waiver over the whole suite."""
    if not waivers:
        return []
    partial = any(r.status == "skipped" for r in outcome.results)
    ran = [(r, r.bundle_dir) for r in outcome.results if r.bundle_dir and r.entry.expect is Verdict.PASS]
    judged = {(c["result"]["contract_id"], r.entry.experiment.name) for r, bundle in ran
              for c in json.loads((bundle / "contracts.json").read_text(encoding="utf-8"))["contracts"]}
    uses = [u for r, _ in ran for u in r.waived]
    over = [u for r, _ in ran for u in r.attempts[-1].exceeded]
    return [(w, waiver_state(w, expired=w in expired, uses=uses, over=over, judged=judged, partial=partial))
            for w in waivers]


def _count_cases(node: ET.Element) -> dict[str, int]:
    cases = node.findall("testcase")
    return {
        "tests": len(cases),
        "failures": sum(c.find("failure") is not None for c in cases),
        "errors": sum(c.find("error") is not None for c in cases),
        "skipped": sum(c.find("skipped") is not None for c in cases),
    }


def _entry_testsuite(r: SuiteEntryResult) -> ET.Element:
    """One ``<testsuite>`` for a suite entry: its bundle's contract cases plus an expectation case.

    A run that met a non-PASS expectation (a fault experiment) has its failing
    contract cases turned into skips, so an expected failure does not turn the
    CI report red, and so do waived contracts; the expectation case carries the
    suite-level outcome.
    """
    node = ET.Element("testsuite", name=r.entry.id)
    waived = {u.waiver.contract: u for u in r.waived}
    props = ET.SubElement(node, "properties")
    for key, value in (("experiment", r.entry.experiment.name), ("expect", r.entry.expect.upper()),
                       ("verdict", r.verdict.upper() if r.verdict else "none"), ("status", r.status),
                       ("run_id", r.run_id or ""), ("attempts", str(len(r.attempts)))):
        ET.SubElement(props, "property", name=key, value=value)

    expectation = ET.Element("testcase", classname="crosslayer.suite", name="expectation")
    if r.status == "unmet":
        ET.SubElement(expectation, "failure", message=r.explain())
    elif r.status in ("blocked", "skipped"):
        reason = f"skipped: {r.skip_reason}" if r.status == "skipped" else f"blocked by {', '.join(r.blocked_by)}"
        ET.SubElement(expectation, "skipped", message=reason)
    node.append(expectation)

    bundle_junit = r.bundle_dir / "junit.xml" if r.bundle_dir else None
    if bundle_junit is not None and bundle_junit.is_file():
        for case in ET.parse(bundle_junit).getroot().findall("testcase"):
            use = waived.get(case.get("name", ""))
            why = f"waived {use.waiver.describe()}" if use else f"expected {r.entry.expect.upper()}"
            if use or (r.status in SATISFIED and r.entry.expect is not Verdict.PASS):
                for tag in ("failure", "error"):
                    for bad in case.findall(tag):
                        case.remove(bad)
                        ET.SubElement(case, "skipped", message=f"{why}: {bad.get('message', '')}"[:500])
            node.append(case)
    for key, count in _count_cases(node).items():
        node.set(key, str(count))
    return node


def _waiver_testsuite(outcome: SuiteResult) -> ET.Element:
    """One case per waiver: an expired one is a failure, one that excuses nothing a skip with a warning."""
    node = ET.Element("testsuite", name="waivers")
    for waiver, state in outcome.waivers:
        case = ET.SubElement(node, "testcase", classname="crosslayer.waivers", name=waiver.contract)
        message = "; ".join(waiver_messages([(waiver, state)]))
        ET.SubElement(case, "failure" if state == "expired" else "skipped",
                      message=message or f"{state}: {waiver.describe()}")
    for key, count in _count_cases(node).items():
        node.set(key, str(count))
    return node


def render_suite_junit(outcome: SuiteResult) -> str:
    """JUnit for the whole suite: one ``<testsuite>`` per experiment, skipped ones as ``<skipped>``."""
    root = ET.Element("testsuites", name=outcome.suite.name)
    totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    for r in outcome.results:
        node = _entry_testsuite(r)
        root.append(node)
        for key in totals:
            totals[key] += int(node.get(key, "0"))
    if outcome.waivers:
        node = _waiver_testsuite(outcome)
        root.append(node)
        for key in totals:
            totals[key] += int(node.get(key, "0"))
    for key, count in totals.items():
        root.set(key, str(count))
    ET.indent(root)
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def _waiver_rows(outcome: SuiteResult) -> list[dict[str, Any]]:
    return [{**w.to_dict(), "state": state} for w, state in outcome.waivers]


def _waiver_md(outcome: SuiteResult, heading: str) -> list[str]:
    """A Markdown section on every waiver given, with where it was applied."""
    if not outcome.waivers:
        return []
    lines = ["", f"{heading} Waivers", "", "| Contract | State | Applied to | Expires | Approver | Reason |", "|---|---|---|---|---|---|"]
    for w, state in outcome.waivers:
        where = [f"`{_md_cell(r.entry.id)}` ({u.violations} violations)" for r in outcome.results
                 for u in r.waived if u.waiver == w]
        lines.append(f"| `{w.contract}` | {state} | {', '.join(where) or '-'} | {w.expires} "
                     f"| {_md_cell(w.approver)} | {_md_cell(w.reason)} |")
    return lines + ["", *(f"* {_md_cell(m)}" for m in waiver_messages(outcome.waivers))]


def render_suite_summary(outcome: SuiteResult, wall_seconds: float) -> str:
    """The ``--summary-json`` document: one row per experiment (sweeps as ``id@seed``) plus totals.

    ``status`` is ``ok`` (met), ``failed`` (missed, or blocked by one that did), ``flaky``, or
    ``skipped``; ``seconds`` sums the attempts, so it is 0 for entries that never ran.
    """
    names = {"met": "ok", "unmet": "failed", "blocked": "failed", "flaky": "flaky", "skipped": "skipped"}
    rows = [{
        "id": r.entry.id,
        "verdict": str(r.verdict) if r.verdict else None,
        "expect": str(r.entry.expect),
        "status": names[r.status],
        "bundle": str(r.bundle_dir) if r.bundle_dir else None,
        "seconds": round(r.seconds, 3),
        "note": r.note,
        "waived": [u.to_dict() for u in r.waived],
    } for r in outcome.results]
    totals: dict[str, Any] = {"experiments": len(rows)}
    totals.update({name: sum(row["status"] == name for row in rows) for name in ("ok", "failed", "flaky", "skipped")})
    totals["seconds"] = round(wall_seconds, 3)
    doc = {"suite": outcome.suite.name, "passed": outcome.passed, "output": str(outcome.suite_dir),
           "only": list(outcome.only) if outcome.only is not None else None, "since_ref": outcome.since_ref,
           "waivers": _waiver_rows(outcome), "totals": totals, "experiments": rows}
    return json.dumps(doc, indent=2) + "\n"


def _md_cell(text: str) -> str:
    """Escape text for a Markdown table cell: pipes are backslash-escaped, newlines become spaces."""
    return " ".join(text.split()).replace("|", "\\|")


def _bundle_findings(bundle: Path | None) -> tuple[list[str], str]:
    """Failing contract ids and the top localization hypothesis of a bundle (``-`` when unavailable)."""
    if bundle is None:
        return [], "-"
    failing: list[str] = []
    try:
        doc = json.loads((bundle / "contracts.json").read_text(encoding="utf-8"))
        failing = [r["result"]["contract_id"] for r in doc["contracts"]
                   if r["result"]["verdict"] in ("fail", "error")]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    top = "-"
    try:
        hyps = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))["localization"]["top"]
        if hyps:
            h = hyps[0]
            where = h["subsystem"] + (f" / {h['interface']}" if h.get("interface") else "")
            top = f"{where} ({h['probability']:.2f})"
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return failing, top


def render_suite_summary_md(outcome: SuiteResult, wall_seconds: float) -> str:
    """The ``--summary-md`` document: a Markdown table with one row per experiment plus a totals line.

    Statuses match ``--summary-json``. Failing contract ids and the top localization hypothesis
    come from the entry's bundle; entries that never ran show ``-``.
    """
    names = {"met": "ok", "unmet": "failed", "blocked": "failed", "flaky": "flaky", "skipped": "skipped"}
    lines = [f"### Suite `{_md_cell(outcome.suite.name)}`: {'PASSED' if outcome.passed else 'FAILED'}", ""]
    if outcome.since_ref is not None:
        lines += [f"Selected by changes since `{_md_cell(outcome.since_ref)}`.", ""]
    lines += ["| Experiment | Status | Verdict | Expected | Failing contracts | Top hypothesis |",
              "|---|---|---|---|---|---|"]
    counts = {name: 0 for name in ("ok", "failed", "flaky", "skipped")}
    for r in outcome.results:
        status = names[r.status]
        counts[status] += 1
        failing, top = _bundle_findings(r.bundle_dir)
        verdict = (r.verdict.upper() if r.verdict else "-") + (" (waived)" if r.waived else "")
        cells = [f"`{_md_cell(r.entry.id)}`", status, verdict, r.entry.expect.upper(),
                 ", ".join(f"`{_md_cell(c)}`" for c in failing) or "-", _md_cell(top)]
        lines.append("| " + " | ".join(cells) + " |")
    total = sum(counts.values())
    lines += ["", f"{total} experiments: " + ", ".join(f"{n} {name}" for name, n in counts.items())
              + f" in {wall_seconds:.1f} s"]
    lines += _waiver_md(outcome, "####")
    return "\n".join(lines) + "\n"


def write_outputs(outcome: SuiteResult) -> None:
    """``summary.json``, ``report.md`` and ``junit.xml`` of a finished suite, in its directory."""
    d = outcome.suite_dir
    sweeps = sweep_summaries(outcome.results)
    summary = {
        "suite": outcome.suite.name,
        "source": str(outcome.suite.source_path) if outcome.suite.source_path else None,
        "passed": outcome.passed,
        "only": list(outcome.only) if outcome.only is not None else None,
        "since_ref": outcome.since_ref,
        "shard": outcome.shard,
        "counts": {s: sum(r.status == s for r in outcome.results) for s in STATUSES},
        "waivers": _waiver_rows(outcome),
        "experiments": [r.to_dict() for r in outcome.results],
        "sweeps": sweeps,
    }
    (d / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8", newline="\n")

    lines = [f"# Suite `{outcome.suite.name}`: {'PASSED' if outcome.passed else 'FAILED'}\n"]
    if outcome.since_ref is not None:
        lines.append(f"Selected by changes since `{outcome.since_ref}`; the other experiments are skipped.\n")
    if outcome.shard is not None and outcome.shard["count"] > 1:
        lines.append(f"This is shard {outcome.shard['index']} of {outcome.shard['count']}, so this result covers only part "
                     "of the suite, and dependencies on other shards are assumed met. `crosslayer merge` decides.\n")
    lines += ["| Experiment | Expected | Verdict | Status | Bundle |", "|---|---|---|---|---|"]
    for r in outcome.results:
        bundle = (f"`runs/{r.bundle_dir.name}`" if r.bundle_dir
                  else f"skipped ({r.skip_reason})" if r.status == "skipped"
                  else f"blocked by {', '.join(r.blocked_by)}")
        verdict = r.verdict.upper() if r.verdict else "—"
        if r.status == "flaky":
            bundle += f" (met on attempt {len(r.attempts)}; earlier attempts missed)"
        if r.waived:
            verdict += " (waived)"
        if r.note:
            bundle += f": {_md_cell(r.note)}"
        lines.append(f"| `{r.entry.id}` | {r.entry.expect.upper()} | {verdict} | {r.status} | {bundle} |")
    if sweeps:
        lines += ["", "## Sweeps", "", "| Sweep | Seeds | Met | Flaky | Unmet | Blocked | Coverage bins never hit |",
                  "|---|---|---|---|---|---|---|"]
        for s in sweeps:
            never = "; ".join(f"{g}: {', '.join(b)}" for g, b in s["never_hit"].items()) or (
                "none" if s["coverage"] else "no coverage reported")
            c = s["counts"]
            lines.append(f"| `{s['sweep']}` | {len(s['seeds'])} | {c['met']} | {c['flaky']} | {c['unmet']} | {c['blocked']} | {never} |")
    lines += _waiver_md(outcome, "##")
    (d / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

    suite = ET.Element("testsuite", name=outcome.suite.name)
    failures = skipped = 0
    for r in outcome.results:
        case = ET.SubElement(suite, "testcase", classname="crosslayer.suite", name=r.entry.id)
        if r.status == "unmet":
            failures += 1
            ET.SubElement(case, "failure", message=r.explain())
        elif r.status in ("blocked", "skipped"):
            skipped += 1
            message = (f"skipped: {r.skip_reason}" if r.status == "skipped"
                       else f"blocked by {', '.join(r.blocked_by)}")
            ET.SubElement(case, "skipped", message=message)
    for waiver, state in outcome.waivers:
        if state == "expired":
            failures += 1
            case = ET.SubElement(suite, "testcase", classname="crosslayer.waivers", name=waiver.contract)
            ET.SubElement(case, "failure", message="; ".join(waiver_messages([(waiver, state)])))
    suite.set("tests", str(len(suite)))
    suite.set("failures", str(failures))
    suite.set("skipped", str(skipped))
    suite.set("errors", "0")
    ET.indent(suite)
    (d / "junit.xml").write_text('<?xml version="1.0" encoding="utf-8"?>\n'
                                 + ET.tostring(suite, encoding="unicode") + "\n",
                                 encoding="utf-8", newline="\n")
