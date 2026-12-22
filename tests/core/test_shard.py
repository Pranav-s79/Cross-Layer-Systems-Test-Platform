"""Shards cover everything exactly once, and merging them gives what one undivided run gives."""

from __future__ import annotations

import json
import random
import shutil
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from crosslayer.cli import main
from crosslayer.core.artifacts import load_json, verify_bundle
from crosslayer.core.errors import ConfigError
from crosslayer.core.mutation import CampaignRunner, load_campaign, merge_campaigns
from crosslayer.core.orchestrator import ExperimentRunner
from crosslayer.core.orchestrator.merge import merge_suites
from crosslayer.core.orchestrator.shard import Shard, assign, load_durations, load_shards
from crosslayer.core.orchestrator.suite import SuiteRunner, load_suite, split_suite
from crosslayer.core.results import RunIndex
from tests.core import test_mutation as mutation
from tests.core.test_runner import CONTRACTS, FakeAdapter
from tests.core.test_suite import CoverageAdapter
from tests.core.test_waivers import ACKED, _waivers

@pytest.fixture(autouse=True)
def _no_git(monkeypatch):
    """Every shard has its own runner, and each asks git for its revision: most of the time these tests would take."""
    monkeypatch.setattr("crosslayer.core.orchestrator.runner.capture_environment", lambda: {})


REFERENCE = Path(__file__).resolve().parents[2] / "experiments" / "reference" / "suite.yaml"


@pytest.mark.parametrize("text", ["", "1", "0/3", "4/3", "1/0", "-1/3", "1/2/3", "a/b", "1/1001", "1/3 "])
def test_a_shard_must_be_i_of_n(text):
    with pytest.raises(ConfigError, match="expected I/N"):
        Shard.parse(text)


def test_every_id_is_assigned_once_and_the_longest_go_first():
    rng = random.Random(4)
    for count in (1, 2, 5, 40):
        ids = [f"x{i}" for i in range(30)]
        seconds = {i: rng.choice([0.0, 1.0, 9.5]) for i in ids[:20]}  # the rest were never timed
        out = assign([[i] for i in ids], seconds, count)
        assert list(sorted(out)) == sorted(ids) and set(out.values()) <= set(range(1, count + 1))
        assert out == assign([[i] for i in ids], seconds, count)
    assert assign([["a"], ["b"], ["c"], ["d"]], {"a": 1, "b": 1, "c": 1, "d": 3}, 2) == {"d": 1, "a": 2, "b": 2, "c": 2}
    zero = assign([[str(i)] for i in range(6)], {str(i): 0.0 for i in range(6)}, 3)
    assert sorted(zero.values()) == [1, 1, 2, 2, 3, 3]  # durations of zero must not pile up on one shard


# -- suites ------------------------------------------------------------------------


def _suite(tmp_path: Path, entries: dict[str, dict]) -> Path:
    declared = []
    for name, e in entries.items():
        doc = {"schema_version": 1, "name": f"exp-{name}", "adapter": "fake", "seed": 1, "contracts": CONTRACTS,
               "faults": e.pop("faults", [])}
        (tmp_path / f"{name}.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
        declared.append({"id": name, "path": f"{name}.yaml", **e})
    path = tmp_path / "suite.yaml"
    path.write_text(yaml.safe_dump({"schema_version": 1, "name": "Demo", "experiments": declared}), encoding="utf-8")
    return path


def _runner(root: Path, adapter=CoverageAdapter, **options) -> SuiteRunner:
    return SuiteRunner(root, runner_factory=lambda out: ExperimentRunner(out, adapter_loader=lambda ref: adapter()),
                       **options)


def _sharded(root: Path, suite, count: int, adapter=CoverageAdapter, run=None, **options) -> list[Path]:
    return [_runner(root / f"part{i}", adapter, **options).run(suite, shard=Shard(i, count), **(run or {})).suite_dir
            for i in range(1, count + 1)]


def _story(outcome) -> dict:
    """Everything a suite output says except names of runs and times."""
    doc = json.loads((outcome.suite_dir / "summary.json").read_text(encoding="utf-8"))
    for e in doc["experiments"]:
        bundles = [load_json(outcome.suite_dir / "runs" / a["bundle"], "manifest.json") for a in e["attempts"]]
        e["evidence"] = [(b["config_hash"], b["events"]["fingerprint"], b["verdict"]) for b in bundles]
        for a in e["attempts"]:
            del a["run_id"], a["bundle"], a["seconds"]
        del e["run_id"], e["bundle"], e["seconds"]
    return doc


MIXED = {
    "base": {"seeds": [1, 2, 3]},
    "fault": {"faults": ["lose_ack"], "expect": "fail", "seeds": [1, 2, 3], "depends_on": ["base"]},
    "broken": {"faults": ["lose_ack"]},                                        # unmet
    "after": {"depends_on": ["broken"]},                                        # so blocked
    "later": {"depends_on": ["after"], "faults": ["lose_ack"], "expect": "fail"},   # and so is this
    "alone": {},
}


@pytest.mark.parametrize("count, options, run", [
    (1, {}, {}), (3, {}, {}), (11, {}, {}),  # more shards than experiments
    (2, {"retries": 1, "jobs": 2}, {}),
    (3, {"waivers": _waivers({**ACKED, "expires": "2999-01-01"})}, {}),
    (2, {}, {"only": ["later", "fault@2"]})], ids=["one", "three", "eleven", "retries", "waiver", "only"])
def test_merged_shards_equal_the_undivided_suite(tmp_path, count, options, run):
    suite = load_suite(_suite(tmp_path, {k: dict(v) for k, v in MIXED.items()}))
    whole = _runner(tmp_path / "whole", **options).run(suite, **run)
    parts = _sharded(tmp_path, suite, count, run=run, **options)
    random.Random(count).shuffle(parts)
    merged = merge_suites(load_shards(parts), tmp_path / "merged")
    assert _story(merged) == _story(whole)
    assert merged.passed == whole.passed and [r.entry.id for r in merged.results] == [r.entry.id for r in whole.results]
    bundles = list((merged.suite_dir / "runs").iterdir())
    assert all(verify_bundle(b) == [] for b in bundles) and len(bundles) == len(list((whole.suite_dir / "runs").iterdir()))


def test_a_failed_baseline_on_another_shard_blocks_what_already_ran(tmp_path):
    suite = load_suite(_suite(tmp_path, {"base": {"faults": ["lose_ack"]},
                                         "fault": {"faults": ["lose_ack"], "expect": "fail", "depends_on": ["base"]}}))
    parts = _sharded(tmp_path, suite, 2)
    alone = json.loads((parts[1] / "summary.json").read_text(encoding="utf-8"))
    assert alone["passed"] and "`crosslayer merge` decides" in (parts[1] / "report.md").read_text(encoding="utf-8")
    merged = merge_suites(load_shards(parts), tmp_path / "merged")
    assert [(r.status, r.blocked_by) for r in merged.results] == [("unmet", []), ("blocked", ["base"])]
    assert not merged.passed and len(list((merged.suite_dir / "runs").iterdir())) == 1


def test_the_reference_suite_sharded_on_the_command_line_equals_the_undivided_one(tmp_path, capsys):
    whole = SuiteRunner(tmp_path / "whole").run(load_suite(REFERENCE))
    parts = [str(tmp_path / f"part{i}") for i in (1, 2, 3)]
    for i, part in enumerate(parts, start=1):
        assert main(["suite", str(REFERENCE), "--out", part, "--shard", f"{i}/3", "-j", "2"]) == 0
    assert "shard     3/3: 2 of 6 experiments" in capsys.readouterr().out
    junit, summary = tmp_path / "j.xml", tmp_path / "s.json"
    assert main(["merge", *parts, "--out", str(tmp_path / "m"), "--junit", str(junit), "--summary-json", str(summary)]) == 0
    assert "merge     3 shards of suite reference\nresult    PASSED" in capsys.readouterr().out
    [out] = (tmp_path / "m").iterdir()

    assert _story(SimpleNamespace(suite_dir=out)) == _story(whole)
    assert main(["verify", str(out)]) == 0 and "6 intact" in capsys.readouterr().out
    assert main(["localize", str(out), "--score", "--min-top3", "1.0"]) == 0
    assert main(["index", "add", str(out), "--db", str(tmp_path / "i.sqlite")]) == 0
    assert junit.is_file() and json.loads(summary.read_text(encoding="utf-8"))["totals"]["ok"] == 6
    capsys.readouterr()
    assert main(["merge", *parts, "--out", str(tmp_path / "m2"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["passed"] is True


def test_incomplete_or_foreign_shards_are_errors_and_write_nothing(tmp_path):
    root = tmp_path / "a"
    root.mkdir()
    path = _suite(root, {"base": {}, "x": {}, "y": {}})
    suite = load_suite(path)
    one, two, three = _sharded(root, suite, 3)

    def refuse(match, *paths):
        with pytest.raises(ConfigError, match=match):
            merge_suites(load_shards(paths), tmp_path / "merged")
        assert not (tmp_path / "merged").exists()

    refuse(r"missing shards \[2\] of 3", one, three)
    refuse(r"given more than once: \[1\]", one, two, three, one)
    copy = tmp_path / "copy"
    shutil.copytree(one, copy)
    refuse(r"given more than once: \[1\]", one, two, three, copy)
    refuse("no suite or campaign output here", one / "runs")  # bundles are not searched
    refuse("different splits", one, two, _sharded(tmp_path / "of4", suite, 4)[3])
    refuse("not a shard", one, _runner(tmp_path / "whole").run(suite).suite_dir)
    timed = tmp_path / "timed.json"
    timed.write_text(json.dumps({"experiments": [
        {"id": "base", "verdict": "pass", "seconds": 1}, {"id": "x", "verdict": "pass", "seconds": 9}]}), encoding="utf-8")
    refuse("split the work differently", one, two, _sharded(tmp_path / "timed", suite, 3, run={"durations": timed})[2])
    refuse("different inputs", one, two, _sharded(tmp_path / "retried", suite, 3, retries=1)[2])
    text = (root / "x.yaml").read_text(encoding="utf-8")
    (root / "x.yaml").write_text(text.replace("seed: 1", "seed: 2"), encoding="utf-8")
    refuse("different inputs", one, two, _sharded(tmp_path / "edited", load_suite(path), 3)[2])  # x is not even on shard 3

    summary = json.loads((two / "summary.json").read_text(encoding="utf-8"))
    (two / "summary.json").write_text(json.dumps({**summary, "experiments": []}), encoding="utf-8")
    refuse("not covered by exactly one shard", one, two, three)
    (two / "summary.json").write_text("{", encoding="utf-8")
    refuse("unreadable shard record", one, two, three)
    (two / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    log = next((two / "runs").glob("*/raw_artifacts/app.log"))
    log.write_text("0 req 1\n5 ack 1\n6 req 2\n", encoding="utf-8")
    refuse("does not match its manifest: modified: raw_artifacts/app.log", one, two, three)


def test_a_shard_summary_cannot_point_outside_its_own_runs(tmp_path):
    [part] = _sharded(tmp_path, load_suite(_suite(tmp_path, {"base": {}})), 1)
    doc = json.loads((part / "summary.json").read_text(encoding="utf-8"))
    doc["experiments"][0]["attempts"][0]["bundle"] = "../runs/" + doc["experiments"][0]["attempts"][0]["bundle"]
    (part / "summary.json").write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ConfigError, match="bad bundle name"):
        merge_suites(load_shards([part]), tmp_path / "merged")


def test_durations_come_from_a_summary_or_the_run_index(tmp_path):
    suite = load_suite(REFERENCE)
    outcome = SuiteRunner(tmp_path / "out", jobs=2).run(suite)
    ids = {e.id for e in suite.entries}
    runs = {e.id: (e.experiment.name, e.experiment.seed) for e in suite.entries}
    summary = load_durations(outcome.suite_dir / "summary.json", ids, runs)
    with RunIndex(tmp_path / "i.sqlite", create=True) as index:
        index.add([outcome.suite_dir])
    indexed = load_durations(tmp_path / "i.sqlite", ids, runs)
    assert set(summary) == set(indexed) == ids and all(0 < indexed[i] <= summary[i] for i in ids)
    assert set(split_suite(suite, None, 2, tmp_path / "i.sqlite").values()) == {1, 2}
    with pytest.raises(ConfigError, match="no duration for anything selected"):
        load_durations(outcome.suite_dir / "summary.json", {"other"})
    with pytest.raises(ConfigError, match="holds no mutant durations"):
        load_durations(tmp_path / "i.sqlite", ids)
    (tmp_path / "bad.json").write_text('{"experiments": [{"id": "a", "verdict": "pass", "seconds": -1}]}', encoding="utf-8")
    for bad in ("bad.json", "none.json"):
        with pytest.raises(ConfigError, match="no durations could be read"):
            load_durations(tmp_path / bad, {"a"})
    assert main(["suite", str(REFERENCE), "--durations", str(tmp_path / "i.sqlite")]) == 4


# -- resources ----------------------------------------------------------------------


def test_entries_that_share_a_resource_stay_on_one_shard(tmp_path):
    suite = load_suite(_suite(tmp_path, {
        "a": {"resources": {"bench": 1}}, "b": {}, "c": {"resources": {"licence": 1}}, "d": {},
        "e": {"resources": {"bench": 1, "licence": 1}}, "f": {}}))
    parts = split_suite(suite, None, 3)
    assert parts["a"] == parts["c"] == parts["e"] and set(parts.values()) == {1, 2, 3}


def test_a_parallel_suite_never_uses_one_resource_twice_at_once(tmp_path):
    busy, most, lock = {"bench": 0, "any": 0}, {"bench": 0, "any": 0}, threading.Lock()

    class Bench(FakeAdapter):
        def execute(self, ctx):
            names = ["any"] + ["bench"] * ("bench" in ctx.parameters)
            with lock:
                for n in names:
                    busy[n] += 1
                    most[n] = max(most[n], busy[n])
            time.sleep(0.03)
            with lock:
                for n in names:
                    busy[n] -= 1
            return super().execute(ctx)

        def validate_parameters(self, parameters):
            pass

    path = _suite(tmp_path, {**{f"b{i}": {"resources": {"bench": 1}} for i in range(4)}, **{f"n{i}": {} for i in range(4)}})
    for i in range(4):
        f = tmp_path / f"b{i}.yaml"
        f.write_text(f.read_text(encoding="utf-8") + "parameters: {bench: true}\n", encoding="utf-8")
    outcome = _runner(tmp_path / "out", Bench, jobs=4).run(load_suite(path))
    assert outcome.passed and most["bench"] == 1 and most["any"] > 1


@pytest.mark.parametrize("entry, match", [
    ({"resources": {"bench": 0}}, "resources.bench: must be a positive integer"), ({"resources": ["bench"]}, "must be a mapping"),
    ({"resources": {"The Bench": 1}}, "resource name"), ({"labels": "linux"}, "labels: must be a list"), ({"labels": ["A b"]}, "labels")])
def test_bad_resources_and_labels_are_config_errors(tmp_path, entry, match):
    with pytest.raises(ConfigError, match=match):
        load_suite(_suite(tmp_path, {"a": entry}))


# -- campaigns ------------------------------------------------------------------------


def _untimed(results: dict) -> dict:
    return {**results, "mutants": [{k: v for k, v in m.items() if k != "duration_s"} for m in results["mutants"]]}


def _campaign(tmp_path, shard=None, durations=None, **campaign) -> object:
    runner = CampaignRunner(tmp_path / f"out{shard}".replace("/", "of"), jobs=2, runner_factory=mutation._factory(),
                            shard=Shard.parse(shard) if shard else None, durations=durations)
    return runner.run(load_campaign(mutation._files(tmp_path, **campaign)))


@pytest.mark.parametrize("count", [1, 3, 9])
def test_merged_campaign_shards_equal_the_undivided_campaign(tmp_path, count):
    review = [{"id": "sys.v:1:1:drop", "line": "line 1", "reason": "wrong"},
              {"id": "sys.v:3:1:rel", "line": "line 3", "reason": "never taken"}]
    whole = _campaign(tmp_path, equivalent=review)
    durations = whole.out_dir / "results.json" if count == 3 else None
    parts = [_campaign(tmp_path, f"{i}/{count}", durations, equivalent=review) for i in range(1, count + 1)]
    assert sum(p.results["selected"] for p in parts) == whole.results["selected"] == 8
    merged = merge_campaigns(load_shards(p.out_dir for p in reversed(parts)), tmp_path / "merged")
    assert _untimed(merged.results) == _untimed(whole.results)
    assert merged.score == whole.score and merged.conflicts == whole.conflicts != []
    assert (merged.out_dir / "report.md").read_text(encoding="utf-8").count("\n") == \
        (whole.out_dir / "report.md").read_text(encoding="utf-8").count("\n")
    if count > 1:
        assert "Shard 1 of" in (parts[0].out_dir / "report.md").read_text(encoding="utf-8")


def test_a_campaign_missing_a_shard_or_with_a_foreign_one_is_an_error(tmp_path):
    one, two = (_campaign(tmp_path, f"{i}/2").out_dir for i in (1, 2))
    with pytest.raises(ConfigError, match=r"missing shards \[2\]"):
        load_shards([one])
    with pytest.raises(ConfigError, match="different inputs"):
        load_shards([one, _campaign(tmp_path, "2/2", parameters={"transactions": 3}).out_dir])
    doc = json.loads((two / "results.json").read_text(encoding="utf-8"))
    for change in ({"mutants": doc["mutants"][1:]}, {"shard": {**doc["shard"], "positions": [0, 1, 2, 3]}}):
        (two / "results.json").write_text(json.dumps({**doc, **change}), encoding="utf-8")
        with pytest.raises(ConfigError, match="exactly once|not valid campaign results"):
            merge_campaigns(load_shards([one, two]), tmp_path / "merged")
    assert not (tmp_path / "merged").exists()
    suite = _sharded(tmp_path, load_suite(_suite(tmp_path, {"base": {}})), 2)
    with pytest.raises(ConfigError, match="is a suite, .* is a campaign|is a campaign, .* is a suite"):
        load_shards([one, suite[1]])


def test_mutate_shards_are_gated_only_after_the_merge(tmp_path, capsys, monkeypatch):
    import crosslayer.core.mutation.campaign as campaign_mod

    original = campaign_mod.CampaignRunner.__init__
    monkeypatch.setattr(campaign_mod.CampaignRunner, "__init__", lambda self, root, **kwargs: original(
        self, root, **{**kwargs, "runner_factory": mutation._factory()}))
    path, out = str(mutation._files(tmp_path)), str(tmp_path / "out")
    listed = []
    for i in (1, 2):
        assert main(["mutate", path, "--list", "--shard", f"{i}/2"]) == 0
        listed += [line.split()[0] for line in capsys.readouterr().out.splitlines()]
        main(["mutate", path, "--out", out, "--shard", f"{i}/2"])
        assert f"shard     {i}/2: 4 of 8 selected mutants" in capsys.readouterr().out
    assert sorted(listed) == sorted(mutation.EXPECTED)
    assert main(["mutate", path, "--out", out, "--shard", "1/2", "--min-score", "0.5"]) == 4
    capsys.readouterr()
    assert main(["merge", out, "--out", str(tmp_path / "merged"), "--min-score", "0.7"]) == 1
    text = capsys.readouterr().out
    assert "score     50.0% (3/6 detected)" in text and "GATE      score 50.0% is below the minimum 70.0%" in text
