"""Measure ``crosslayer triage`` against faults whose identity is known.

    python benchmarks/bench_triage.py [--jobs 3] [--mutants 60] [--out DIR]

Runs labeled faults under many workloads, indexes each set of runs, and scores
the groups: purity (do the runs of one group share one fault?) and how many
groups one fault is split into. The labels are used for scoring only.

* reference: the five faults of the sensor pipeline, twelve seeds each
* logs: the 5G and textlog fixtures with a fault in them
* rv32i, rv32i-quark, rv32i-pipeline: the hand-written RTL faults of each core,
  on the self-test and four random programs
* mutants: automatic RTL mutants of two cores, sampled with a fixed seed, on the
  same workloads. The grouping rule was chosen without looking at these.

For comparison it prints the same scores for a stricter rule that also requires
the same full set of failing contracts. A second table draws a few of the
mutants at random, because a team rarely has dozens of faults open at once.
The RTL sets need Icarus Verilog.
"""

from __future__ import annotations

import argparse
import platform
import random
import tempfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterator, Sequence

from crosslayer.core.orchestrator.experiment import ExperimentConfig, load_experiment
from crosslayer.core.orchestrator.runner import ExperimentRunner
from crosslayer.core.results.index import RunIndex
from crosslayer.core.results.triage import BAD, group_failures, score, signature
from crosslayer.integrations.rv32i import Rv32iAdapter

EXPERIMENTS = Path(__file__).resolve().parents[1] / "experiments"
RANDOM = {"program": "random", "random_instructions": 300, "max_cycles": 20000}
CORES = ("rv32i", "rv32i-quark", "rv32i-pipeline")
Job = tuple[str, ExperimentConfig]


def workloads(name: str, experiment: ExperimentConfig) -> Iterator[Job]:
    yield name, experiment
    for seed in range(1, 5):
        yield name, experiment.with_seed(seed).with_parameters(RANDOM)


def jobs(mutants: int) -> Iterator[Job]:
    for path in sorted((EXPERIMENTS / "reference").glob("fault_*.yaml")):
        for seed in range(1, 13):
            yield "reference", load_experiment(path).with_seed(seed)
    for path in [*sorted((EXPERIMENTS / "5g-logs").glob("fault_*.yaml")), EXPERIMENTS / "textlog" / "slow_reply.yaml"]:
        yield "logs", load_experiment(path)
    for core in CORES:
        folder = EXPERIMENTS / core
        for path in sorted([*folder.glob("fault_*.yaml"), *folder.glob("hazard_no*.yaml")]):
            yield from workloads(core, load_experiment(path))
    rng = random.Random(1)
    for core in ("rv32i", "rv32i-quark"):
        base = load_experiment(EXPERIMENTS / core / "baseline.yaml").with_parameters({"max_cycles": 20000})
        population = Rv32iAdapter().mutants(base.parameters, base.base_dir)
        for mutant in rng.sample(population, mutants // 2):
            yield from workloads("mutants", replace(base, faults=(mutant.fault,), timeout_s=60.0))


def run(job: tuple[Path, Job]) -> None:
    out, (name, experiment) = job
    ExperimentRunner(out / name).run(experiment)


def strict(runs: Sequence[dict[str, Any]]) -> list[list[str]]:
    """The same grouping, but only runs with the same full set of failing contracts stay together."""
    grouped: dict[Any, list[str]] = defaultdict(list)
    for r in runs:
        if r["verdict"] in BAD:
            failing = frozenset((c["contract_id"], c["message"]) for c in r["contracts"] if c["verdict"] in BAD)
            grouped[(signature(r), failing)].append(r["run_id"])
    return list(grouped.values())


def few_at_once(runs: Sequence[dict[str, Any]], count: int, draws: int = 1000) -> tuple[float, float]:
    """Mean purity and groups per fault when only ``count`` of the faults are present."""
    by_fault: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in runs:
        if r["verdict"] in BAD:
            by_fault[repr([(f["name"], f["params"]) for f in r["faults"]])].append(r)
    rng = random.Random(1)
    scores = []
    for _ in range(draws):
        present = [r for fault in rng.sample(sorted(by_fault), count) for r in by_fault[fault]]
        scores.append(score(present, [g.runs for g in group_failures(present)]))
    return sum(s["purity"] for s in scores) / draws, sum(s["mean_groups_per_fault"] for s in scores) / draws


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--mutants", type=int, default=60)
    parser.add_argument("--out", type=Path, help="keep the runs here; if it exists, only score the runs in it again")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as scratch:
        out = args.out or Path(scratch)
        if args.out is None or not args.out.exists():
            with ProcessPoolExecutor(args.jobs) as pool:
                list(pool.map(run, [(out, job) for job in jobs(args.mutants)], chunksize=4))
        print(f"{platform.platform()}, Python {platform.python_version()}")
        print("| Runs of | failing | faults | groups | purity | groups per fault (mean, max) | "
              "same full failing set: purity | groups per fault (mean, max) |\n|---|---|---|---|---|---|---|---|")
        for name in ("reference", "logs", *CORES, "mutants"):
            with RunIndex(Path(scratch) / f"{name}.sqlite", create=True) as index:
                index.add([out / name])
                runs = index.runs()
            chosen, other = score(runs, [g.runs for g in group_failures(runs)]), score(runs, strict(runs))
            print(f"| {name} | {chosen['labeled_runs']} | {chosen['faults']} | {chosen['groups']} | "
                  + " | ".join(f"{s['purity']:.0%} | {s['mean_groups_per_fault']:.2f}, {s['max_groups_per_fault']}"
                               for s in (chosen, other)) + " |")
        print("\n| Mutants present at once | purity | groups per fault (mean) |\n|---|---|---|")
        for count in (2, 3, 5, 10):
            purity, split = few_at_once(runs, count)
            print(f"| {count} | {purity:.0%} | {split:.2f} |")


if __name__ == "__main__":
    main()
