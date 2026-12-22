"""Measure how often ``crosslayer kpi`` is wrong: false alarms, missed regressions, wrong links.

    python benchmarks/bench_kpi.py [--trials 1000]

The values are real: the p99 latency of the reference pipeline over 400
simulated runs with different seeds. A trial draws the runs of each build from
that pool, so every build has the same distribution, then multiplies the values
of the regressed builds by a known factor. The draws are seeded: the same trial
count gives the same table. Three tables:

1. False alarms: nothing changed. Any flagged KPI is wrong; the rate must stay
   at or below 5%, whether one KPI is compared or ten.
2. Detection: the newest build is slower by a known factor.
3. Linking: six builds, slower from the fourth on. Which build is named first bad?
"""

from __future__ import annotations

import argparse
import io
import platform
import random
from collections import Counter
from typing import Any, Sequence

from crosslayer.core.contracts.rules import nearest_rank_percentile
from crosslayer.core.results.kpi import KpiResult, compare_builds
from crosslayer.integrations.sensor_pipeline import sim

RUNS = 400


def pipeline_p99(seed: int) -> float:
    out = io.StringIO()
    sim.simulate(sim.parse_args(["--seed", str(seed)]), out)
    latencies = [int(line.rpartition("lat_us=")[2]) for line in out.getvalue().splitlines() if "proc: DONE" in line]
    return nearest_rank_percentile(sorted(latencies), 99)


def flagged(rng: random.Random, pool: Sequence[float], size: int, factors: Sequence[float], kpis: int) -> list[KpiResult]:
    """The regressions reported for one build per factor, ``size`` runs each; only the first KPI is ever scaled."""
    runs: list[dict[str, Any]] = [
        {"run_id": f"{b}-{i}", "experiment": "e", "seed": None, "config_hash": "h", "fingerprint": None, "contracts": [],
         "started_at": f"2026-01-{b + 1:02d}T00:00:{i:02d}Z", "build": f"b{b + 1}",
         "kpis": [{"contract_id": f"c{k}", "kpi": "p99", "value": rng.choice(pool) * (1 if k else factor), "unit": "us",
                   "better": "lower", "bound": None} for k in range(kpis)]}
        for b, factor in enumerate(factors) for i in range(size)]
    [report] = compare_builds(runs)
    return [k for k in report.kpis if k.status == "regression"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--trials", type=int, default=1000)
    trials = parser.parse_args().trials
    pool = [pipeline_p99(seed) for seed in range(1, RUNS + 1)]
    rng = random.Random(1)
    print(f"{platform.platform()}, Python {platform.python_version()}, {trials} trials per cell")
    print(f"p99 latency over {RUNS} seeds: {min(pool)} .. {max(pool)} us, median {sorted(pool)[RUNS // 2]} us")

    def rate(size: int, factor: float, kpis: int) -> str:
        return f"{sum(bool(flagged(rng, pool, size, (1, factor), kpis)) for _ in range(trials)) / trials:.1%}"

    print("\nfalse alarms\n| Runs per build | 1 KPI | 10 KPIs |\n|---|---|---|")
    for size in (5, 10, 20):
        print(f"| {size} | {rate(size, 1, 1)} | {rate(size, 1, 10)} |")
    print("\ndetection (1 KPI / 10 KPIs)\n| Runs per build | +10% | +20% | +30% | +50% |\n|---|---|---|---|---|")
    for size in (5, 10, 20):
        print(f"| {size} | " + " | ".join(f"{rate(size, f, 1)} / {rate(size, f, 10)}" for f in (1.1, 1.2, 1.3, 1.5)) + " |")
    print("\nlinking, +20% from b4 of 6\n| Runs per build | flagged | b4 named | b4 undecided | too early | too late |\n|---|---|---|---|---|---|")
    for size in (5, 10, 20):
        outcomes: Counter[str] = Counter()
        for _ in range(trials):
            for k in flagged(rng, pool, size, (1, 1, 1, 1.2, 1.2, 1.2), 1):
                link = k.first_bad or {}
                outcomes["right" if link["build"] == "b4" else "undecided" if "b4" in link["undecided"] else
                         "early" if link["build"] < "b4" else "late"] += 1
        total = outcomes.total() or 1
        print(f"| {size} | {outcomes.total() / trials:.1%} | " + " | ".join(
            f"{outcomes[o] / total:.1%}" for o in ("right", "undecided", "early", "late")) + " |")


if __name__ == "__main__":
    main()
