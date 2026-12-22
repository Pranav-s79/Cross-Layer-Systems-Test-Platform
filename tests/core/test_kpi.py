"""KPIs: what a contract result measures, and whether a build made it worse."""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import crosslayer.integrations.sensor_pipeline.adapter as pipeline
from crosslayer.cli import main
from crosslayer.core.contracts import evaluate_contract, parse_contract
from crosslayer.core.errors import ConfigError
from crosslayer.core.orchestrator.experiment import load_experiment
from crosslayer.core.orchestrator.runner import ExperimentRunner
from crosslayer.core.results import RunIndex
from crosslayer.core.results.kpi import compare_builds, contract_kpis, outcome, owner_history, render

from ..conftest import ev

EXPERIMENTS = Path(__file__).resolve().parents[2] / "experiments" / "reference"
MS = 1_000_000


# -- what is measured --------------------------------------------------------


def measured(rule: dict, events: list) -> dict[str, dict]:
    contract = parse_contract({"id": "c", "title": "t", "owner": "o", "source": "a", "destination": "b", "rule": rule}, "test")
    result = evaluate_contract(contract, events).to_dict()
    return {k["kpi"]: k for k in contract_kpis({"definition": {"rule": rule}, "result": result})}


def test_a_threshold_measures_its_aggregate_and_takes_its_direction_from_the_operator():
    events = [ev("x", t, attrs={"net.rtt_us": v}) for t, v in enumerate((5, 9, 7))]
    rule = {"kind": "threshold", "select": {"event_type": "x"}, "attribute": "net.rtt_us", "aggregate": "max", "op": "<=", "value": 6}
    assert measured(rule, events) == {"max net.rtt_us": {  # a failing contract measures too
        "kpi": "max net.rtt_us", "value": 9.0, "unit": "us", "better": "lower", "bound": 6.0}}
    for op, better in ((">", "higher"), (">=", "higher"), ("==", "target"), ("!=", None)):
        assert measured({**rule, "op": op}, events)["max net.rtt_us"]["better"] == better


def test_latency_counts_answers_that_came_late():
    """The rule's own statistics stop at the deadline, which would hide exactly the slowdown worth seeing."""
    events = [ev("req", 0, ids={"n": 1}), ev("ack", 3 * MS, ids={"n": 1}),
              ev("req", 10 * MS, ids={"n": 2}), ev("ack", 19 * MS, ids={"n": 2}), ev("end", 50 * MS)]
    rule = {"kind": "response", "trigger": {"event_type": "req"}, "response": {"event_type": "ack"},
            "correlate_by": "n", "within_ms": 5}
    kpis = measured(rule, events)
    assert (kpis["max latency"]["value"], kpis["mean latency"]["value"]) == (9 * MS, 6 * MS)
    assert kpis["max latency"]["bound"] == 5 * MS and kpis["violation rate"]["value"] == 0.5
    many = [e for n in range(60) for e in (ev("req", n * 100 * MS, ids={"n": n}), ev("ack", (n * 100 + 9) * MS, ids={"n": n}))]
    assert set(measured(rule, many)) == {"violation rate"}  # 60 late answers, 50 stored: the latency is not known


def test_other_rules_measure_counts_coverage_and_violation_rates():
    events = [ev("x", t, attrs={"n.v": t}) for t in range(4)]
    count = {"kind": "count", "select": {"event_type": "x"}}
    assert measured({**count, "max": 9}, events)["count"]["better"] == "lower"
    assert measured({**count, "min": 1}, events)["count"]["better"] == "higher"
    assert measured({**count, "min": 1, "max": 9}, events)["count"]["better"] is None
    assert measured({"kind": "coverage", "select": {"event_type": "x"}, "attribute": "n.v", "bins": [0, 1, 8]},
                    events)["bins covered"]["value"] == 2
    assert measured({"kind": "invariant", "select": {"event_type": "x"}, "expect": 'e.attributes["n.v"] > 0'},
                    events)["violation rate"]["value"] == 0.25


def test_a_result_without_enough_evidence_measures_nothing():
    rule = {"kind": "threshold", "select": {"event_type": "x"}, "attribute": "n.v", "aggregate": "max", "op": "<=", "value": 6}
    assert measured(rule, [ev("x", 0, attrs={"n.v": 5}), ev("x", 1)]) == {}  # inconclusive: one sample is missing
    assert contract_kpis({"definition": {"rule": rule}, "result": {
        "verdict": "pass", "rule_kind": "threshold", "stats": {"observed": float("nan")}}}) == []


# -- comparing builds --------------------------------------------------------


def runs(build: str, values, *, day: int, kpi: str = "p99", better: str | None = "lower", bound=None, seed=None, **extra):
    """One run per value (None: the contract was inconclusive), all on one day."""
    return [{"run_id": f"{build}-{i}", "experiment": "e", "seed": seed, "config_hash": "h", "build": build,
             "started_at": f"2026-01-{day:02d}T00:{i:02d}:00.000Z", "fingerprint": f"{build}-{i}", "bundle_path": f"/runs/{build}-{i}",
             "contracts": [{"contract_id": "c", "owner": "team", "verdict": "inconclusive" if v is None else "pass"}],
             "kpis": [] if v is None else [{"contract_id": "c", "kpi": kpi, "value": v, "unit": "us", "better": better, "bound": bound}],
             **extra} for i, v in enumerate(values)]


def compare(*groups, **options):
    [report] = compare_builds([r for g in groups for r in g], **options)
    return report


LOW, HIGH = [100, 104, 98, 107, 95], [150, 161, 148, 155, 149]


def test_a_slower_build_is_a_regression_with_its_size_and_first_bad_build():
    report = compare(runs("b1", LOW, day=1), runs("b2", [101, 97, 105, 99, 103], day=2),
                     runs("b3", HIGH, day=3), runs("b4", [152, 158, 147, 160, 150], day=4))
    [k] = report.kpis
    assert (report.baseline, report.candidate, k.status, outcome([report])) == ("b1", "b4", "regression", "regression")
    assert k.p == pytest.approx(1 / 252) and k.worse_by == 52 and (k.baseline_median, k.candidate_median) == (100, 152)
    assert k.first_bad == {"build": "b3", "run_id": "b3-0", "started_at": "2026-01-03T00:00:00.000Z",
                           "bundle_path": "/runs/b3-0", "last_good": "b2", "undecided": []}
    assert "first bad build b3: run b3-0" in render([report]) and "worse by 52 us (52.0%)" in render([report])


def test_an_unchanged_or_faster_build_is_not_a_regression_and_says_what_is_not_ruled_out():
    same = compare(runs("b1", LOW, day=1), runs("b2", [97, 106, 99, 101, 103], day=2))
    assert (same.kpis[0].status, outcome([same])) == ("not_significant", "ok")
    assert same.kpis[0].worse_by_at_most == 6 and "worse by at most 6 us (95% confidence)" in render([same])
    assert compare(runs("b1", HIGH, day=1), runs("b2", LOW, day=2)).kpis[0].status == "not_significant"


def test_direction_comes_from_the_contract():
    def status(better, before, after, bound=None):
        return compare(runs("b1", before, day=1, better=better, bound=bound),
                       runs("b2", after, day=2, better=better, bound=bound)).kpis[0].status

    assert status("higher", HIGH, LOW) == "regression" and status("higher", LOW, HIGH) == "not_significant"
    assert status("target", [100, 101, 99, 100, 102], [88, 111, 90, 112, 89], bound=100) == "regression"  # away on both sides
    undirected = compare(runs("b1", LOW, day=1, better=None), runs("b2", HIGH, day=2, better=None))
    assert undirected.kpis == [] and outcome([undirected]) == "inconclusive"


def test_too_few_runs_are_inconclusive_with_the_number_needed():
    report = compare(runs("b1", LOW[:2], day=1), runs("b2", HIGH[:2], day=2))
    assert outcome([report]) == "inconclusive"
    assert report.kpis[0].reason == "needs at least 3 distinct runs of each build, has 2 and 2"
    assert compare(runs("b1", [7, 7], day=1), runs("b2", [7, 7], day=2)).kpis[0].status == "inconclusive"
    enough = compare(runs("b1", LOW[:3], day=1), runs("b2", HIGH[:3], day=2))
    assert enough.kpis[0].status == "regression"


def test_repeats_with_identical_events_count_once():
    """Ten runs of a deterministic system with one seed are one measurement, not ten samples."""
    report = compare(runs("b1", [100] * 10, day=1, fingerprint="same-1"), runs("b2", [150] * 10, day=2, fingerprint="same-2"))
    assert (report.baseline_runs, report.candidate_runs, report.repeats) == (1, 1, 18)
    assert report.kpis[0].status == "inconclusive" and "18 repeated run(s) with identical events count once" in render([report])


def test_a_build_with_unmeasured_runs_is_never_cleared():
    report = compare(runs("b1", LOW, day=1), runs("b2", [97, 106, 99, 101, None], day=2))
    assert report.kpis[0].reason == "no value in 1 of 5 candidate runs" and outcome([report]) == "inconclusive"
    assert compare(runs("b1", LOW, day=1), runs("b2", [None] * 5, day=2)).kpis[0].reason == "no value in the candidate build"
    assert compare(runs("b1", LOW, day=1), runs("b2", [*HIGH, None], day=2)).kpis[0].status == "regression"


def test_a_significant_change_below_the_minimum_is_listed_but_does_not_fail():
    before, after = [1000, 1001, 1002, 1003, 1004], [1010, 1011, 1012, 1013, 1014]
    report = compare(runs("b1", before, day=1), runs("b2", after, day=2))
    assert (report.kpis[0].status, outcome([report])) == ("small", "ok") and "small change" in render([report])
    assert compare(runs("b1", before, day=1), runs("b2", after, day=2), min_change=0.005).kpis[0].status == "regression"


def test_a_slowdown_in_only_some_runs_is_a_regression():
    """The typical run did not move, so the shift alone would call it too small."""
    before = [100 + i / 10 for i in range(30)]
    after = [100 + i / 6 for i in range(18)] + [900 + i for i in range(12)]
    [k] = compare(runs("b1", before, day=1), runs("b2", after, day=2)).kpis
    assert k.worse_by < 0.05 * 100 and k.status == "regression"


def test_an_undecided_build_before_the_first_bad_one_is_named():
    report = compare(runs("b1", LOW, day=1), runs("b2", [150], day=2), runs("b3", HIGH, day=3))
    assert report.kpis[0].first_bad["build"] == "b3" and report.kpis[0].first_bad["undecided"] == ["b2"]
    assert "could have begun in b2 (too few runs to say)" in render([report])


def test_the_first_bad_build_has_most_of_the_regression():
    """A build that is slightly worse than the baseline is not where a large regression began."""
    drift = [v + 10 for v in LOW]
    report = compare(runs("b1", LOW, day=1), runs("b2", drift, day=2), runs("b3", HIGH, day=3), min_change=0.01)
    assert report.kpis[0].first_bad["build"] == "b3" and report.kpis[0].first_bad["last_good"] == "b2"


def test_builds_can_be_named_and_unknown_ones_are_refused():
    groups = runs("b1", LOW, day=1), runs("b2", HIGH, day=2), runs("b3", HIGH, day=3)
    report = compare(*groups, baseline="b2")
    assert (report.baseline, report.candidate, report.kpis[0].status) == ("b2", "b3", "not_significant")
    assert compare(*groups, candidate="b2").kpis[0].first_bad["build"] == "b2"
    with pytest.raises(ConfigError, match="no run of build 'b9'; builds in the index: b1, b2, b3"):
        compare(*groups, baseline="b9")
    with pytest.raises(ConfigError, match="both build 'b1'"):
        compare(*groups, baseline="b1", candidate="b1")


def test_runs_without_a_build_and_single_builds_are_reported_not_passed():
    unlabeled = compare(runs("", LOW, day=1))
    assert "no run names a build" in unlabeled.reason and outcome([unlabeled]) == "inconclusive"
    single = compare(runs("b1", LOW, day=1))
    assert "nothing to compare it with" in single.reason and outcome([single]) == "inconclusive"


def test_a_changed_configuration_is_marked():
    def report(after):
        return compare(runs("b1", LOW, day=1, seed=1), runs("b2", LOW, day=2, seed=1, config_hash=after))

    assert report("other").config_changed and "[config changed" in render([report("other")])
    assert not report("h").config_changed


def test_the_false_alarm_rate_holds_over_many_kpis_and_a_known_shift_is_found():
    """Seeded simulation; ``benchmarks/bench_kpi.py`` has the full table."""
    rng = random.Random(3)

    def flagged(factor: float) -> bool:
        groups = []
        for day, scale in ((1, 1.0), (2, factor)):
            samples = runs(f"b{day}", [0] * 10, day=day)
            for run in samples:
                run["kpis"] = [{"contract_id": f"c{k}", "kpi": "p99", "value": rng.lognormvariate(7, 0.1) * (1 if k else scale),
                                "unit": "us", "better": "lower", "bound": None} for k in range(8)]
            groups.append(samples)
        return any(k.status == "regression" for k in compare(*groups, min_change=0.0).kpis)

    trials = 300
    assert sum(flagged(1.0) for _ in range(trials)) / trials <= 0.08  # nominal 5%, less sampling noise
    assert sum(flagged(1.25) for _ in range(100)) / 100 >= 0.9


# -- the pipeline, end to end ------------------------------------------------


@pytest.fixture(scope="module")
def nightly(tmp_path_factory) -> Path:
    """Four builds of the sensor pipeline, five seeds each: from the third on, service takes 30% longer.

    The build is changed the way a real one is, by changing the program: the
    adapter identifies it by the digest of ``sim.py``, and the configuration
    stays the same. ``CROSSLAYER_BUILD`` names the second and fourth build.
    """
    root = tmp_path_factory.mktemp("nightly")
    source = pipeline.SIM_PATH.read_text(encoding="utf-8")
    slow = root / "sim_slow.py"
    slow.write_text(source.replace("args.service_us_max) * scale", "args.service_us_max) * scale * 13 // 10"), encoding="utf-8")
    assert slow.read_text(encoding="utf-8") != source
    experiment = load_experiment(EXPERIMENTS / "baseline.yaml").with_parameters({"packets": 200})
    with pytest.MonkeyPatch.context() as patch:
        for day, (program, label) in enumerate([(pipeline.SIM_PATH, None), (pipeline.SIM_PATH, "b2"), (slow, None), (slow, "b4")], 1):
            patch.setattr(pipeline, "SIM_PATH", program)
            patch.setenv("CROSSLAYER_BUILD", label or "")
            for seed in range(1, 6):
                at = datetime(2026, 12, day, tzinfo=timezone.utc) + timedelta(minutes=seed)
                ExperimentRunner(root / "runs", clock=lambda at=at: at).run(experiment.with_seed(seed))
    with RunIndex(root / "index.sqlite", create=True) as index:
        index.add([root / "runs"])
    return root / "index.sqlite"


def test_a_slower_pipeline_is_reported_and_linked_although_every_run_passes(nightly, capsys):
    with RunIndex(nightly) as index:
        assert {r["verdict"] for r in index.runs()} == {"pass"}
        first_slow = [r for r in index.runs() if r["started_at"].startswith("2026-12-03")][-1]
    assert main(["kpi", "--db", str(nightly), "--contract", "pipeline.latency_p99", "--json"]) == 1
    doc = json.loads(capsys.readouterr().out)
    [report] = doc["experiments"]
    [k] = report["kpis"]
    assert (doc["outcome"], k["status"], k["kpi"], k["owner"]) == ("regression", "regression", "p99 pipeline.latency_us", "firmware-proc")
    assert not report["config_changed"] and report["candidate"] == "b4" and report["baseline"].startswith("sim.py sha256:")
    assert k["first_bad"]["run_id"] == first_slow["run_id"] and k["first_bad"]["last_good"] == "b2"


def test_repeated_runs_of_an_unchanged_pipeline_are_not_flagged(nightly, capsys):
    with RunIndex(nightly) as index:
        before = [r["build"] for r in index.runs() if r["started_at"].startswith("2026-12-01")][0]
    assert main(["kpi", "--db", str(nightly), "--baseline", before, "--candidate", "b2"]) == 0
    assert "0 regression(s)" in capsys.readouterr().out
    assert main(["kpi", "--db", str(nightly), "--baseline", "nope"]) == 4
    assert main(["kpi", "--db", str(nightly), "--contract", "nope"]) == 4
    assert main(["kpi", "--db", str(nightly), "--experiment", "nope"]) == 4


def test_owner_history_counts_verdicts_and_follows_kpis_per_day(nightly, capsys):
    assert main(["history", "--owner", "firmware-proc", "--db", str(nightly), "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert [(d["day"], d["results"], d["verdicts"]) for d in doc["days"]] == [
        (f"2026-12-0{day}", 20, {"pass": 20}) for day in range(1, 5)]  # four contracts, five runs
    [p99] = [k for k in doc["kpis"] if k["contract_id"] == "pipeline.latency_p99"]
    medians = [d["median"] for d in p99["days"]]
    assert medians[0] == medians[1] < medians[2] == medians[3]  # the same seeds every day
    assert main(["history", "--owner", "firmware-proc", "--db", str(nightly), "--limit", "1"]) == 0
    out = capsys.readouterr().out
    assert "2026-12-04  100% pass  20 pass" in out and "2026-12-03" not in out
    assert main(["history", "--owner", "nobody", "--db", str(nightly)]) == 4
    assert "owners: firmware-proc, firmware-rx, system-test" in capsys.readouterr().err
    assert main(["history", "--db", str(nightly)]) == 4 and main(["history", "x", "--owner", "y", "--db", str(nightly)]) == 4


def test_owner_history_leaves_out_other_owners():
    mixed = runs("b1", LOW, day=1)
    assert owner_history(mixed, "someone else") == {"owner": "someone else", "days": [], "kpis": []}
