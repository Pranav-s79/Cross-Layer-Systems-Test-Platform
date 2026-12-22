"""KPIs: the numbers contracts measure, and whether a build made them worse.

:func:`contract_kpis` reads the numbers out of a contract result when a run is
indexed. :func:`compare_builds` asks, for every experiment, contract and KPI,
whether the candidate build's runs are worse than the baseline build's by more
than noise explains (:mod:`crosslayer.core.results.stats`), and links each
regression to the first build that has it.

What counts as one observation matters more than the test. Runs of one build
with the same event fingerprint are the same measurement repeated (a
deterministic system with one seed), so they count once; ten copies of one
number are not ten samples. A run where the contract reached no pass or fail
has no value, and a build with such runs is never cleared.

Only index data is read; fault labels are never consulted.
"""

from __future__ import annotations

import math
import statistics
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any, Mapping, Sequence

from crosslayer.core.errors import ConfigError
from crosslayer.core.results.stats import holm, mann_whitney, reachable, runs_needed, shift, smallest_p
from crosslayer.core.units import format_ns

DEFAULT_ALPHA = 0.05
DEFAULT_MIN_CHANGE = 0.05
_UNITS = ("ns", "us", "ms", "s", "bytes")
_BETTER = {"<": "lower", "<=": "lower", ">": "higher", ">=": "higher", "==": "target"}
_OPPORTUNITIES = {"response": "triggers", "transitions": "events", "invariant": "matches", "successive": "pairs_checked"}

# -- what a contract result measured -----------------------------------------


def contract_kpis(entry: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The KPIs in one entry of ``contracts.json``: name, value, unit, better, bound.

    ``better`` is ``lower``, ``higher``, ``target`` (as close to ``bound`` as
    possible) or None when the contract states no direction. A result that is
    not a pass or fail rests on missing evidence and measures nothing.
    """
    result, rule = entry.get("result") or {}, (entry.get("definition") or {}).get("rule") or {}
    if result.get("verdict") not in ("pass", "fail"):
        return []
    stats, kind = result.get("stats") or {}, result.get("rule_kind")
    found: list[tuple[str, Any, str, str | None, Any]] = []
    if kind == "threshold":
        attribute = rule.get("attribute") or ""
        suffix = attribute.rpartition("_")[2]
        found.append((f"{rule.get('aggregate')} {attribute}".strip(), stats.get("observed"),
                      suffix if suffix in _UNITS else "", _BETTER.get(str(rule.get("op"))), rule.get("value")))
    elif kind == "count":
        low, high = rule.get("min"), rule.get("max")
        better = "lower" if low is None else "higher" if high is None else None
        found.append(("count", stats.get("observed"), "", better, high if low is None else low))
    elif kind == "coverage":
        found.append(("bins covered", stats.get("covered"), "", "higher", stats.get("bins")))
    elif kind == "response":
        within = rule.get("within_ms")
        for name, value in _latencies(result, stats).items():
            found.append((name, value, "ns", "lower", within * 1e6 if name == "max latency" and within else None))
    chances = stats.get(_OPPORTUNITIES.get(str(kind), ""))
    if chances and _number(stats.get("violations")):
        found.append(("violation rate", stats["violations"] / chances, "ratio", "lower", None))
    return [{"kpi": name, "value": float(value), "unit": unit, "better": better,
             "bound": float(bound) if _number(bound) else None}
            for name, value, unit, better, bound in found if _number(value)]


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _latencies(result: Mapping[str, Any], stats: Mapping[str, Any]) -> dict[str, float]:
    """Response latency over every answered trigger.

    The rule's own ``latency_ns_*`` cover answers in time only, so they stop
    growing exactly when answers start to come late. The late ones are in the
    findings; if those were cut off at the storage limit, the latency is unknown.
    """
    violations = [f for f in result.get("findings") or [] if f.get("kind") == "violation"]
    if len(violations) != stats.get("violations"):
        return {}
    late = [f["details"]["latency_ns"] for f in violations if "latency_ns" in (f.get("details") or {})]
    in_time = stats.get("satisfied") or 0
    if not in_time and not late:
        return {}
    return {"max latency": max([stats.get("latency_ns_max", 0), *late]),
            "mean latency": (stats.get("latency_ns_mean", 0) * in_time + sum(late)) / (in_time + len(late))}


# -- comparing builds --------------------------------------------------------


@dataclass
class KpiResult:
    contract_id: str
    kpi: str
    owner: str | None
    unit: str
    better: str
    bound: float | None
    status: str = "inconclusive"
    """regression | small (significant, but under the minimum relevant change) | not_significant | inconclusive"""
    reason: str = ""
    baseline_values: list[float] = field(default_factory=list)
    candidate_values: list[float] = field(default_factory=list)
    baseline_median: float | None = None
    candidate_median: float | None = None
    worse_by: float | None = None
    """Hodges-Lehmann shift towards worse, in ``unit``; negative when the candidate is better."""
    worse_by_at_most: float | None = None
    """Upper confidence bound of ``worse_by``: what "not significant" has not ruled out."""
    p: float | None = None
    adjusted_p: float | None = None
    first_bad: dict[str, Any] | None = None
    """The first build that has the regression: build, run_id, started_at, bundle_path, last_good, undecided."""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ExperimentKpis:
    experiment: str
    baseline: str | None
    candidate: str | None
    baseline_runs: int = 0
    candidate_runs: int = 0
    """Distinct runs: repeats with identical events count once."""
    repeats: int = 0
    """Runs of the two builds left out as repeats."""
    config_changed: bool = False
    unlabeled: int = 0
    """Runs that name no build."""
    reason: str = ""
    """Why nothing was compared; empty when it was."""
    kpis: list[KpiResult] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


Key = tuple[str, str]  # contract id, KPI name


@dataclass
class _Build:
    name: str
    runs: list[dict[str, Any]]
    """Distinct observations, oldest first."""
    total: int
    first: dict[str, Any]

    def values(self, key: Key) -> list[float]:
        return [k["value"] for r in self.runs for k in r.get("kpis") or [] if (k["contract_id"], k["kpi"]) == key]


def _builds(runs: Sequence[dict[str, Any]]) -> list[_Build]:
    """The builds of one experiment in the order they were first run."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for run in sorted(runs, key=lambda r: (r["started_at"] or "", r["run_id"])):
        if run.get("build"):
            grouped.setdefault(run["build"], []).append(run)
    out = []
    for name, group in grouped.items():
        distinct = {r.get("fingerprint") or r["run_id"]: r for r in group}
        out.append(_Build(name, list(distinct.values()), len(group), group[0]))
    return out


def _worse(kpi: Mapping[str, Any], values: Sequence[float]) -> list[float]:
    """The values on a scale where larger is worse."""
    if kpi["better"] == "lower":
        return list(values)
    if kpi["better"] == "higher":
        return [-v for v in values]
    return [abs(v - (kpi["bound"] or 0.0)) for v in values]


def _relevant(baseline: Sequence[float], candidate: Sequence[float], margin: float) -> bool:
    """Whether a significant change is large enough to matter.

    Either the typical run moved by the margin (Hodges-Lehmann shift) or the
    average did: a slowdown in some of the runs leaves the typical run alone.
    """
    moved = max(shift(baseline, candidate)[0], statistics.fmean(candidate) - statistics.fmean(baseline))
    return moved > 0 and moved >= margin


def _config_changed(a: _Build, b: _Build) -> bool:
    def hashes(build: _Build) -> dict[Any, set[str]]:
        out: dict[Any, set[str]] = {}
        for run in build.runs:
            out.setdefault(run["seed"], set()).add(run["config_hash"])
        return out

    before, after = hashes(a), hashes(b)
    return any(before[seed].isdisjoint(after[seed]) for seed in before.keys() & after.keys())


def _plan(experiment: str, runs: Sequence[dict[str, Any]], baseline: str | None, candidate: str | None,
          contract: str | None) -> tuple[ExperimentKpis, list[_Build]]:
    """What to compare in one experiment, with the KPIs' values but no verdicts, and the builds from baseline to candidate."""
    builds = _builds(runs)
    names = [b.name for b in builds]
    report = ExperimentKpis(experiment, baseline or (names[0] if names else None), candidate or (names[-1] if names else None),
                            unlabeled=sum(not r.get("build") for r in runs))
    if not builds:
        report.reason = "no run names a build (set CROSSLAYER_BUILD when running)"
        return report, []
    absent = [b for b in (report.baseline, report.candidate) if b not in names]
    if absent:
        report.reason = f"no runs of build {absent[0]}"
        return report, []
    if report.baseline == report.candidate:
        report.reason = f"only build {report.baseline}; nothing to compare it with"
        return report, []
    first, last = names.index(str(report.baseline)), names.index(str(report.candidate))
    base, cand = builds[first], builds[last]
    report.baseline_runs, report.candidate_runs = len(base.runs), len(cand.runs)
    report.repeats = base.total + cand.total - len(base.runs) - len(cand.runs)
    report.config_changed = _config_changed(base, cand)
    known = {(k["contract_id"], k["kpi"]): k for b in (base, cand) for r in b.runs for k in r.get("kpis") or []}
    owners = {c["contract_id"]: c.get("owner") for b in (base, cand) for r in b.runs for c in r["contracts"]}
    for key, k in sorted(known.items()):
        if k["better"] is not None and contract in (None, key[0]):
            report.kpis.append(KpiResult(key[0], key[1], owners.get(key[0]), k["unit"], k["better"], k["bound"],
                                         baseline_values=base.values(key), candidate_values=cand.values(key)))
    if not report.kpis:
        report.reason = "neither build measured a KPI" + (f" of contract {contract}" if contract else "")
    return report, builds[first:last + 1]


def compare_builds(runs: Sequence[dict[str, Any]], *, baseline: str | None = None, candidate: str | None = None,
                   contract: str | None = None, alpha: float = DEFAULT_ALPHA,
                   min_change: float = DEFAULT_MIN_CHANGE) -> list[ExperimentKpis]:
    """Every KPI of the candidate build against the baseline build, one report per experiment.

    ``runs`` are dicts as ``RunIndex.runs()`` returns them, in any order.
    Builds are ordered by when they were first run in the experiment; the
    baseline defaults to the oldest and the candidate to the newest. ``alpha``
    bounds the chance of any false regression over everything compared.
    ``min_change`` is a fraction of the baseline median.
    """
    if not 0 < alpha < 1:
        raise ConfigError(f"alpha must be between 0 and 1, got {alpha}")
    if min_change < 0:
        raise ConfigError(f"minimum change must not be negative, got {min_change}")
    if baseline is not None and baseline == candidate:
        raise ConfigError(f"baseline and candidate are both build {baseline!r}")
    seen = {r["build"] for r in runs if r.get("build")}
    for name in (baseline, candidate):
        if name is not None and name not in seen:
            raise ConfigError(f"no run of build {name!r}; builds in the index: {', '.join(sorted(seen)) or 'none'}")
    grouped: dict[str, list[dict[str, Any]]] = {}
    for run in runs:
        grouped.setdefault(run["experiment"], []).append(run)

    reports: list[ExperimentKpis] = []
    pending: list[tuple[KpiResult, ExperimentKpis, list[_Build]]] = []
    for experiment, group in sorted(grouped.items()):
        report, span = _plan(experiment, group, baseline, candidate, contract)
        reports.append(report)
        pending += [(k, report, span) for k in report.kpis]
    _judge(pending, alpha, min_change)
    return reports


def _judge(pending: Sequence[tuple[KpiResult, ExperimentKpis, list[_Build]]], alpha: float, min_change: float) -> None:
    """Test every KPI, correct for how many there are, and set each status."""
    tests = []
    for k, _, _ in pending:
        if k.baseline_values and k.candidate_values:
            before, after = _worse(asdict(k), k.baseline_values), _worse(asdict(k), k.candidate_values)
            tests.append((k, mann_whitney(before, after)))
            k.baseline_median, k.candidate_median = statistics.median(k.baseline_values), statistics.median(k.candidate_values)
            k.worse_by, k.worse_by_at_most = shift(before, after, alpha)
            k.p = tests[-1][1].p
    able, family = reachable([t.min_p for _, t in tests], alpha)
    for i, p in zip(able, holm([tests[i][1].p for i in able])):
        tests[i][0].adjusted_p = p
    # If every KPI had enough runs, all that vary would be tested together: ask for runs enough for that.
    varying = sum(len({*k.baseline_values, *k.candidate_values}) > 1 for k, _ in tests)

    for k, report, span in pending:
        n, m = len(k.candidate_values), len(k.baseline_values)
        if k.adjusted_p is not None and k.adjusted_p <= alpha:
            before, after = _worse(asdict(k), k.baseline_values), _worse(asdict(k), k.candidate_values)
            if _relevant(before, after, min_change * abs(k.baseline_median or 0.0)):
                k.status = "regression"
                k.first_bad = _first_bad(k, span, alpha, min_change)
            else:
                k.status, k.reason = "small", f"significant, but under the minimum relevant change ({min_change:.0%})"
        elif not n or not m:
            k.reason = f"no value in the {'candidate' if not n else 'baseline'} build"
        elif smallest_p(n, m) > alpha / family:
            need = runs_needed(n, m, alpha / max(varying, 1))
            k.reason = f"needs at least {need} distinct runs of each build, has {m} and {n}"
        elif n < report.candidate_runs:
            k.reason = f"no value in {report.candidate_runs - n} of {report.candidate_runs} candidate runs"
        else:
            k.status = "not_significant"


def _first_bad(k: KpiResult, span: Sequence[_Build], alpha: float, min_change: float) -> dict[str, Any]:
    """The start of the unbroken run of bad builds that ends at the candidate.

    A build in between is bad if it is significantly worse than the baseline by
    at least half of what the candidate is, good if the candidate is
    significantly worse than it, and undecided if its runs say neither;
    undecided builds just before the first bad one are named.
    """
    key, base = (k.contract_id, k.kpi), _worse(asdict(k), k.baseline_values)
    cand = _worse(asdict(k), k.candidate_values)
    margin = max(min_change * abs(k.baseline_median or 0.0), (k.worse_by or 0.0) / 2)
    first, last_good, undecided = span[-1], span[0].name, list[str]()
    for build in reversed(span[1:-1]):
        values = _worse(asdict(k), build.values(key))
        if values and mann_whitney(base, values).p <= alpha and _relevant(base, values, margin):
            first, undecided = build, []
        elif values and mann_whitney(values, cand).p <= alpha:
            last_good = build.name
            break
        else:
            undecided.insert(0, build.name)
    return {"build": first.name, "run_id": first.first["run_id"], "started_at": first.first["started_at"],
            "bundle_path": first.first.get("bundle_path"), "last_good": last_good, "undecided": undecided}


def outcome(reports: Sequence[ExperimentKpis]) -> str:
    """``regression``, else ``inconclusive`` if anything could not be judged (or nothing was compared), else ``ok``."""
    statuses = Counter(k.status for r in reports for k in r.kpis)
    if statuses["regression"]:
        return "regression"
    return "inconclusive" if statuses["inconclusive"] or not statuses or any(r.reason for r in reports) else "ok"


# -- one owner over time -----------------------------------------------------


def owner_history(runs: Sequence[dict[str, Any]], owner: str) -> dict[str, Any]:
    """One owner's contracts per UTC day: verdict counts, and each KPI's daily median (all oldest first)."""
    days: dict[str, Counter[str]] = {}
    trends: dict[tuple[str, str, str], dict[str, Any]] = {}
    for run in sorted(runs, key=lambda r: (r["started_at"] or "", r["run_id"])):
        day = (run["started_at"] or "unknown")[:10]
        owned = {c["contract_id"]: c["verdict"] for c in run["contracts"] if c.get("owner") == owner}
        if owned:
            days.setdefault(day, Counter()).update(owned.values())
        for k in run.get("kpis") or []:
            if k["contract_id"] in owned:
                trend = trends.setdefault((run["experiment"], k["contract_id"], k["kpi"]), {"days": {}})
                trend.update(unit=k["unit"], better=k["better"])
                trend["days"].setdefault(day, []).append(k["value"])
    return {
        "owner": owner,
        "days": [{"day": day, "results": counts.total(), "verdicts": dict(sorted(counts.items()))}
                 for day, counts in days.items()],
        "kpis": [{"experiment": e, "contract_id": c, "kpi": name, "unit": t["unit"], "better": t["better"],
                  "days": [{"day": day, "runs": len(values), "median": statistics.median(values)}
                           for day, values in t["days"].items()]}
                 for (e, c, name), t in sorted(trends.items())],
    }


# -- text --------------------------------------------------------------------


def format_value(value: float, unit: str) -> str:
    if unit == "ns":
        return format_ns(value)
    return f"{value:.2%}" if unit == "ratio" else f"{value:.4g} {unit}".rstrip()


def render(reports: Sequence[ExperimentKpis], *, alpha: float = DEFAULT_ALPHA) -> str:
    """Regressions and unclear KPIs in full, everything else as counts."""
    lines: list[str] = []
    for r in reports:
        lines.append(f"{r.experiment}: " + (r.reason if r.reason else
                     f"build {r.candidate} ({r.candidate_runs} runs) vs {r.baseline} ({r.baseline_runs} runs)"))
        if r.repeats:
            lines.append(f"  {r.repeats} repeated run(s) with identical events count once")
        if r.unlabeled and not r.reason:
            lines.append(f"  {r.unlabeled} run(s) name no build and are left out")
        if r.config_changed:
            lines.append("  [config changed between the builds: a difference may come from the configuration]")
        for k in sorted(r.kpis, key=lambda k: k.status != "regression"):
            if k.status in ("regression", "small"):
                lines += _render_change(k, alpha)
        unclear = Counter(k.reason for k in r.kpis if k.status == "inconclusive")
        for reason, count in sorted(unclear.items()):
            names = [f"{k.contract_id} [{k.kpi}]" for k in r.kpis if k.status == "inconclusive" and k.reason == reason]
            lines.append(f"  INCONCLUSIVE {count} KPI(s): {reason}: {', '.join(names[:3])}" + (" ..." if count > 3 else ""))
        quiet = [k for k in r.kpis if k.status == "not_significant"]
        if quiet:
            lines.append(f"  {len(quiet)} KPI(s) without a significant regression")
            for k in quiet:
                if len({*k.baseline_values, *k.candidate_values}) > 1:
                    lines.append(f"    {k.contract_id} [{k.kpi}] {_medians(k)}, p = {k.p:.2g}{_ruled_out(k, alpha)}")
    counts = Counter(k.status for r in reports for k in r.kpis)
    lines.append(f"{counts.total()} KPI(s): {counts['regression']} regression(s), {counts['small']} below the minimum "
                 f"relevant change, {counts['not_significant']} not significant, {counts['inconclusive']} inconclusive")
    return "\n".join(lines)


def _medians(k: KpiResult) -> str:
    return f"median {format_value(k.baseline_median or 0.0, k.unit)} -> {format_value(k.candidate_median or 0.0, k.unit)}"


def _ruled_out(k: KpiResult, alpha: float) -> str:
    if k.worse_by_at_most is None:
        return ""
    return f", worse by at most {format_value(max(k.worse_by_at_most, 0.0), k.unit)} ({1 - alpha:.0%} confidence)"


def _render_change(k: KpiResult, alpha: float) -> list[str]:
    percent = f" ({(k.worse_by or 0) / abs(k.baseline_median):.1%})" if k.baseline_median and k.unit != "ratio" else ""
    head = "REGRESSION" if k.status == "regression" else "small change"
    owner = f", owner {k.owner}" if k.owner else ""
    lines = [f"  {head} {k.contract_id} [{k.kpi}]{owner}",
             f"    {_medians(k)}, worse by {format_value(k.worse_by or 0.0, k.unit)}{percent}, "
             f"p = {k.p:.2g}, adjusted {k.adjusted_p:.2g}" + (f"; {k.reason}" if k.reason else "")]
    if k.first_bad:
        f = k.first_bad
        maybe = f"; could have begun in {', '.join(f['undecided'])} (too few runs to say)" if f["undecided"] else ""
        lines.append(f"    first bad build {f['build']}: run {f['run_id']} at {f['started_at'] or '-'}; "
                     f"last good {f['last_good']}{maybe}")
    return lines
