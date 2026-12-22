"""Triage: which failing runs are the same fault, and why it says so."""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from crosslayer.cli import main
from crosslayer.core.orchestrator.experiment import load_experiment
from crosslayer.core.orchestrator.runner import ExperimentRunner
from crosslayer.core.results import RunIndex
from crosslayer.core.results.triage import group_failures, mask, render, score

EXPERIMENTS = Path(__file__).resolve().parents[2] / "experiments"


def failing(n: int, *contracts, top=("rx", None), verdict="fail", **extra) -> dict:
    """A failing run as RunIndex.runs() returns it (messages masked). Contracts are (id, message, first violation[, owner])."""
    return {"run_id": f"r{n}", "experiment": "e", "adapter": "demo", "seed": n, "verdict": verdict, "build": None,
            "started_at": f"2026-11-{n:02d}T00:00:00.000Z", "bundle_path": f"runs/r{n}", "errors": [], "faults": [],
            "ground_truth": None, "hypotheses": [{"subsystem": top[0], "interface": top[1], "rank": 1}] if top else [],
            "contracts": [{"contract_id": c[0], "verdict": "fail", "message": mask(c[1]), "first_violation_ns": c[2],
                           "owner": c[3] if len(c) > 3 else None} for c in contracts], **extra}


def test_numbers_ids_addresses_and_paths_are_masked_but_names_are_not():
    for a, b in [("packet=12: no 'rx' within 5 ms", "packet=9: no 'rx' within 7.25 ms"),
                 ("ue_id=imsi-001 x: count is 3", "ue_id=other: count is 14"),
                 ("bad word 0x80000010 at 5us", "bad word 0x7f at 19 us"),
                 ("cannot read C:\\tmp\\a\\log.txt", "cannot read /var/tmp/b/log.txt"),
                 ("span 3f2a77c1 lost", "span 99ab01cd lost"),
                 ("exit -11\nfirst trace", "exit 3\nsecond trace"), ("got -5, not (-3)", "got 7, not (12)")]:
        assert mask(a) == mask(b), (a, mask(a), mask(b))
    for a, b in [("rs1_val is 4", "rs2_val is 4"), ("crc8 differs", "crc16 differs"), ("no 'rx' in time", "no 'tx' in time"),
                 ("node-1 lost", "node 1 lost")]:
        assert mask(a) != mask(b)


def test_runs_that_start_to_fail_the_same_way_are_one_group_whatever_fails_later():
    runs = [failing(1, ("a", "seq=4: lost 1", 5, "ann"), ("b", "late by 3", 9)),
            failing(2, ("a", "seq=7: lost 2", 6, "ann")),
            failing(3, ("a", "seq=8: lost 9", 2, "ann"), ("b", "late by 5", 9), ("c", "x", 12))]
    [g] = group_failures(runs)
    assert (g.size, g.owner, g.suspect) == (3, "ann", "rx")
    assert g.why == ["a failed first: seq=#: lost #", "top suspect rx"]
    assert g.shared == ["a"] and g.varying == {"b": 2, "c": 1}
    assert (g.first_seen_run, g.last_seen_run) == ("r1", "r3") and g.runs == ["r1", "r2", "r3"]


@pytest.mark.parametrize("other", [
    failing(2, ("b", "lost 1", 5)),                      # another contract fails first
    failing(2, ("a", "corrupt 1", 5)),                   # the same contract says something else
    failing(2, ("a", "lost 1", 5), top=("tx", None)),    # diagnosed elsewhere
    failing(2, ("a", "lost 1", 5), top=("rx", "bus")),
    failing(2, ("a", "lost 1", 5), adapter="another"),   # another system with the same contract id
    failing(2, ("a", "lost 1", 5), ("b", "y", 5)),       # two contracts tie for first
])
def test_unrelated_faults_are_never_one_group(other):
    groups = group_failures([failing(1, ("a", "lost 1", 5)), other])
    assert [g.size for g in groups] == [1, 1] and groups[0].id != groups[1].id


def test_passing_and_inconclusive_runs_are_not_failures():
    runs = [failing(1, verdict="pass"), failing(2, verdict="inconclusive")]
    assert group_failures(runs) == []
    assert "0 failing run(s) in 0 group(s); 1 inconclusive run(s) are not failures" in render([], ungrouped=1)


def test_the_order_of_the_runs_does_not_matter_and_an_id_survives_new_runs():
    runs = [failing(n, ("ab"[n % 2], f"lost {n}", n)) for n in range(1, 12)]
    groups = group_failures(runs)
    shuffled = random.Random(3).sample(runs, len(runs))
    assert group_failures(shuffled) == groups and [g.size for g in groups] == [6, 5]
    assert {g.id for g in group_failures(runs[:2])} == {g.id for g in groups}


def test_crashes_group_by_what_the_run_said_and_contracts_without_a_time_still_count():
    crash = "system-under-test: target exited with code {} after 3 s"
    runs = [failing(n, top=None, verdict="error", errors=[crash.format(1), f"detail {n}"]) for n in (1, 2)]
    runs += [failing(3, top=None, verdict="error"), failing(4, ("a", "never seen", None), ("b", "never seen", None), top=None)]
    for r in runs[:2]:
        r["errors"] = [mask(e) for e in r["errors"]]  # as the index stores them
    crashed, *others = group_failures(runs)
    assert crashed.size == 2 and crashed.why[0].startswith("system-under-test: target exited with code #")
    assert sorted(g.why for g in others) == [["a failed first: never seen", "b failed first: never seen"], ["error"]]
    assert crashed.suspect is None and crashed.owner is None


def test_the_example_is_the_newest_run_with_the_usual_set_of_failures():
    runs = [failing(1, ("a", "x", 1)), failing(2, ("a", "x", 1)), failing(3, ("a", "x", 1), ("b", "y", 2))]
    [g] = group_failures(runs)
    assert (g.representative, g.representative_bundle) == ("r2", "runs/r2")


def test_groups_first_seen_since_a_date_are_marked_and_listed_first():
    runs = [failing(n, ("old", "x", 1)) for n in (1, 2, 8)] + [failing(7, ("fresh", "x", 1), build="v9")]
    groups = group_failures(runs, new_since="2026-11-07T00:00:00.000Z")
    assert [(g.new, g.shared) for g in groups] == [(True, ["fresh"]), (False, ["old"])]  # a new run of an old fault is not new
    text = render(groups)
    assert "NEW  1 run(s)" in text and "(build v9)" in text and "in 2 group(s), 1 new" in text
    assert all(g.new is None for g in group_failures(runs)) and " new" not in render(group_failures(runs))


def test_score_weighs_mixed_groups_against_split_faults():
    fault = {"x": [{"name": "x"}], "y": [{"name": "y"}]}
    runs = [failing(n, faults=fault[label]) for n, label in enumerate("xxxyy", start=1)] + [failing(6)]
    whole = score(runs, [["r1", "r2", "r3", "r4", "r5", "r6"]])
    assert whole == {"labeled_runs": 5, "faults": 2, "groups": 1, "purity": 0.6,
                     "mean_groups_per_fault": 1.0, "max_groups_per_fault": 1}
    apart = score(runs, [[r["run_id"]] for r in runs])
    assert (apart["purity"], apart["groups"], apart["mean_groups_per_fault"], apart["max_groups_per_fault"]) == (1.0, 5, 2.5, 3)
    assert score([failing(1)], [["r1"]])["purity"] is None


# -- real runs ---------------------------------------------------------------


@pytest.fixture(scope="module")
def nightly(tmp_path_factory) -> Path:
    """Three labeled faults of the reference pipeline over three seeds, and healthy runs of the same seeds."""
    out = tmp_path_factory.mktemp("triage")
    runner = ExperimentRunner(out / "runs")
    for name in ("baseline", "fault_silent_drop", "fault_corrupt_checksum", "fault_reorder"):
        for seed in (2, 3, 5):  # seeds with which every one of these faults shows
            runner.run(load_experiment(EXPERIMENTS / "reference" / f"{name}.yaml").with_seed(seed))
    with RunIndex(out / "index.sqlite", create=True) as index:
        index.add([out / "runs"])
    return out / "index.sqlite"


def test_the_reference_faults_get_one_group_each_and_healthy_runs_none(nightly, capsys):
    assert main(["triage", "--db", str(nightly), "--score", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["failing_runs"] == 9 and [g["size"] for g in doc["groups"]] == [3, 3, 3]
    assert doc["score"] == {"labeled_runs": 9, "faults": 3, "groups": 3, "purity": 1.0,
                            "mean_groups_per_fault": 1.0, "max_groups_per_fault": 1}
    for g in doc["groups"]:
        assert g["why"] and g["owner"] and g["suspect"] and Path(g["representative_bundle"], "manifest.json").is_file()


def test_grouping_reads_no_fault_label(nightly):
    with RunIndex(nightly) as index:
        runs = index.runs()
    blind = [{**r, "faults": [], "ground_truth": None, "experiment": "same"} for r in runs]
    assert [g.runs for g in group_failures(blind)] == [g.runs for g in group_failures(runs)]


def test_the_text_report_says_why_and_where_to_look(nightly, capsys):
    assert main(["triage", "--db", str(nightly), "--new-since", "2999-01-01", "--score"]) == 0
    text = capsys.readouterr().out
    assert "failed first:" in text and "top suspect" in text and "example   " in text
    assert "9 failing run(s) in 3 group(s), 0 new" in text and "purity 100.0% over 9 labeled run(s)" in text
    assert main(["triage", "--db", str(nightly), "--experiment", "sensor-pipeline-baseline", "--score"]) == 0
    text = capsys.readouterr().out
    assert "0 failing run(s) in 0 group(s)" in text and "no failing run carries a fault label" in text


def test_a_missing_index_an_unknown_experiment_and_a_bad_date_are_config_errors(nightly, tmp_path, capsys):
    assert main(["triage", "--db", str(tmp_path / "none.sqlite")]) == 4
    assert main(["triage", "--db", str(nightly), "--experiment", "nope"]) == 4
    assert "nope" in capsys.readouterr().err
    assert main(["triage", "--db", str(nightly), "--new-since", "last week"]) == 4
