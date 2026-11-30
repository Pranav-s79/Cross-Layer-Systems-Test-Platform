"""Mutation campaigns on a fake system: every mutant status, scoring, reviews, selection, and the CLI."""

from __future__ import annotations

import json

import pytest
import yaml

from crosslayer.cli import main
from crosslayer.core.adapters import BuildResult, Capability, ExecutionResult, ExecutionStatus, FaultSpec
from crosslayer.core.adapters.base import FaultRequest, MutantSpec
from crosslayer.core.errors import ConfigError
from crosslayer.core.mutation import CampaignRunner, load_campaign, summarize
from crosslayer.core.mutation.campaign import select
from crosslayer.core.orchestrator import ExperimentRunner
from tests.core.test_runner import CONTRACTS, FakeAdapter

# mutant id -> the status the campaign must give it
EXPECTED = {
    "sys.v:1:1:drop": "killed",  # loses every ack
    "sys.v:2:1:drop": "killed",  # loses the ack of transaction 2, which only the second experiment sends
    "sys.v:3:1:rel": "survived",
    "sys.v:4:1:rel": "identical",
    "sys.v:5:1:const": "stillborn",
    "sys.v:6:1:const": "timeout",
    "sys.v:7:1:neg": "error",
    "sys.v:8:1:neg": "inconclusive",  # sends nothing, so there is nothing to judge
}


class MutableAdapter(FakeAdapter):
    """A log-writing system with one mutant for each way a mutant can end."""

    def capabilities(self):
        return super().capabilities() | {Capability.BUILD}

    def validate_parameters(self, parameters):
        if set(parameters) - {"transactions"}:
            raise ConfigError("unknown parameters")

    def faults(self):
        return [FaultSpec("mutation", "one automatic mutant", target_subsystem="server", parameters={"id": "mutant id"})]

    def mutants(self, parameters, base_dir):
        return [
            MutantSpec(i, i.rsplit(":", 1)[1], f"mutant {i}", FaultRequest("mutation", {"id": i}), "sys.v", n, 1, "a", "b",
                       f"line {n}", "server" if n <= 2 else None)
            for n, i in enumerate(EXPECTED, start=1)
        ]

    def build(self, ctx):
        mutant = ctx.faults[0].params["id"] if ctx.faults else None
        if mutant == "sys.v:5:1:const":
            return BuildResult(ok=False, details={"error": "syntax error"})
        return BuildResult(ok=True, details={"fingerprint": "original" if mutant in (None, "sys.v:4:1:rel") else mutant})

    def execute(self, ctx):
        mutant = ctx.faults[0].params["id"] if ctx.faults else None
        status = ExecutionStatus.TIMEOUT if mutant == "sys.v:6:1:const" else ExecutionStatus.COMPLETED
        lines = []
        for txn in range(1, ctx.parameters.get("transactions", 1) + 1):
            lines.append(f"{10 * txn} req {txn}")
            if mutant != "sys.v:1:1:drop" and not (mutant == "sys.v:2:1:drop" and txn == 2):
                lines.append(f"{10 * txn + 5} ack {txn}")
        (ctx.raw_dir / "app.log").write_text(
            "" if mutant == "sys.v:8:1:neg" else "\n".join(lines) + "\n", encoding="utf-8")
        return ExecutionResult(status, 0, 0.01)

    def normalize(self, ctx, artifacts):
        if ctx.faults and ctx.faults[0].params["id"] == "sys.v:7:1:neg":
            raise RuntimeError("parser exploded")
        return super().normalize(ctx, artifacts)


def _files(tmp_path, **campaign):
    for name, count in (("one", 1), ("two", 2)):
        (tmp_path / f"{name}.yaml").write_text(yaml.safe_dump({
            "schema_version": 1, "name": name, "adapter": "fake", "seed": 1, "contracts": CONTRACTS,
            "parameters": {"transactions": count}}), encoding="utf-8")
    doc = {"schema_version": 1, "name": "demo", "battery": [
        {"id": "one", "path": "one.yaml"}, {"id": "two", "path": "two.yaml"}], **campaign}
    path = tmp_path / "campaign.yaml"
    path.write_text(yaml.safe_dump({k: v for k, v in doc.items() if v is not None}), encoding="utf-8")
    return path


def _factory(adapter=MutableAdapter):
    return lambda root: ExperimentRunner(root, adapter_loader=lambda ref: adapter())


def _run(tmp_path, adapter=MutableAdapter, jobs=2, only=None, **campaign):
    runner = CampaignRunner(tmp_path / "out", jobs=jobs, only=only, runner_factory=_factory(adapter))
    return runner.run(load_campaign(_files(tmp_path, **campaign)))


def test_every_mutant_gets_the_status_its_behavior_earns(tmp_path):
    outcome = _run(tmp_path)
    by_id = {m["id"]: m for m in outcome.results["mutants"]}
    assert {i: m["status"] for i, m in by_id.items()} == EXPECTED
    assert list(by_id) == list(EXPECTED)  # source order, whatever order they finished in
    assert by_id["sys.v:1:1:drop"]["killed_by"] == "one" and by_id["sys.v:1:1:drop"]["runs"] == 1
    assert by_id["sys.v:2:1:drop"]["killed_by"] == "two" and by_id["sys.v:2:1:drop"]["runs"] == 2
    assert by_id["sys.v:1:1:drop"]["contracts"] == ["demo.req_acked"]
    assert "syntax error" in by_id["sys.v:5:1:const"]["note"]
    assert "parser exploded" in by_id["sys.v:7:1:neg"]["note"]
    assert by_id["sys.v:4:1:rel"]["runs"] == 1  # proven undetectable: no need to run the rest


def test_the_score_counts_only_detections_over_mutants_that_could_be_detected(tmp_path):
    summary = _run(tmp_path).results["summary"]
    # valid: killed x2, timeout, survived, inconclusive; detected: killed x2, timeout
    assert (summary["valid"], summary["detected"], summary["score"]) == (5, 3, 0.6)
    assert summary["counts"]["inconclusive"] == 1  # no evidence is not a detection
    assert summary["by_operator"]["drop"] == {"valid": 2, "detected": 2, "score": 1.0}
    assert summary["by_operator"]["rel"] == {"valid": 1, "detected": 0, "score": 0.0}
    assert summary["by_subsystem"]["unlabeled"]["valid"] == 3
    assert summary["by_battery"] == {"one": 2, "two": 1}
    assert summary["contracts"] == {"demo.req_acked": {"detects": 2, "only": 2}}


def test_localization_is_scored_only_on_labeled_kills(tmp_path):
    outcome = _run(tmp_path)
    loc = outcome.results["summary"]["localization"]
    # the failing contract is client -> server, so the labeled server mutants rank second
    assert loc == {"scored": 2, "top1": 0, "top3": 2, "confident": 0, "confident_right": 0}
    assert all(m["rank"] == 2 for m in outcome.results["mutants"] if m["status"] == "killed")


def test_contracts_that_detect_nothing_are_listed_with_zero():
    summary = summarize([], ["one"], ["demo.silent"])
    assert summary["contracts"] == {"demo.silent": {"detects": 0, "only": 0}}
    assert summary["score"] is None and summary["score_unreviewed"] is None and summary["diagnosis"] is None


def test_a_failing_control_stops_the_campaign_before_any_mutant(tmp_path):
    class Broken(MutableAdapter):
        def execute(self, ctx):
            (ctx.raw_dir / "app.log").write_text("1 req 1\n", encoding="utf-8")
            return ExecutionResult(ExecutionStatus.COMPLETED, 0, 0.01)

    with pytest.raises(ConfigError, match="control run 'one' is FAIL on the unmodified system .demo.req_acked."):
        _run(tmp_path, Broken)
    assert not (tmp_path / "out").exists()


def test_reviewed_equivalents_leave_the_score_but_are_still_run_and_reported(tmp_path):
    review = [{"id": "sys.v:3:1:rel", "line": "line 3", "reason": "the branch is never taken"}]
    outcome = _run(tmp_path, equivalent=review)
    summary = outcome.results["summary"]
    assert summary["counts"]["equivalent"] == 1 and outcome.conflicts == []
    assert summary["score"] == 0.75 and summary["score_unreviewed"] == 0.6
    reviewed = next(m for m in outcome.results["mutants"] if m["id"] == "sys.v:3:1:rel")
    assert reviewed["note"] == "the branch is never taken" and reviewed["runs"] == 2


def test_a_killed_equivalent_is_a_conflict_not_an_exclusion(tmp_path):
    review = [{"id": "sys.v:1:1:drop", "line": "line 1", "reason": "wrong"}]
    outcome = _run(tmp_path, equivalent=review)
    assert outcome.results["summary"]["counts"]["killed"] == 2
    assert outcome.conflicts == ["sys.v:1:1:drop was reviewed as equivalent but one detects it"]


@pytest.mark.parametrize("review, match", [
    ({"id": "sys.v:9:1:rel", "line": "x", "reason": "r"}, "stale .no such mutant"),
    ({"id": "sys.v:3:1:rel", "line": "an older line 3", "reason": "r"}, "stale .the line is now 'line 3'"),
])
def test_a_review_of_a_line_that_changed_is_stale(tmp_path, review, match):
    with pytest.raises(ConfigError, match=match):
        _run(tmp_path, equivalent=[review])


def test_sampling_is_seeded_keeps_source_order_and_filters_by_operator(tmp_path):
    campaign = load_campaign(_files(tmp_path, sample=3, seed=5))
    population = MutableAdapter().mutants({}, tmp_path)
    chosen = [m.id for m in select(campaign, population)]
    assert len(chosen) == 3 and chosen == sorted(chosen) and chosen == [m.id for m in select(campaign, population)]
    other = load_campaign(_files(tmp_path, sample=3, seed=6))
    assert [m.id for m in select(other, population)] != chosen
    drops = load_campaign(_files(tmp_path, operators=["drop"]))
    assert [m.operator for m in select(drops, population)] == ["drop", "drop"]
    with pytest.raises(ConfigError, match="unknown operators"):
        select(load_campaign(_files(tmp_path, operators=["xor"])), population)


def test_only_runs_the_named_mutants(tmp_path):
    outcome = _run(tmp_path, only={"sys.v:2:1:drop"})
    assert [m["id"] for m in outcome.results["mutants"]] == ["sys.v:2:1:drop"]
    assert outcome.results["population"] == 8 and outcome.results["selected"] == 1
    with pytest.raises(ConfigError, match="unknown mutants"):
        _run(tmp_path, only={"nope"})


def test_an_adapter_without_mutants_is_a_config_error(tmp_path):
    class Immutable(MutableAdapter):
        def mutants(self, parameters, base_dir):
            return []

    with pytest.raises(ConfigError, match="offers no mutants"):
        _run(tmp_path, Immutable)


@pytest.mark.parametrize("campaign, match", [
    ({"battery": []}, "battery: must be a non-empty list"),
    ({"battery": [{"id": "Bad Id", "path": "one.yaml"}]}, "lowercase letters"),
    ({"battery": [{"id": "a", "path": "one.yaml"}, {"id": "a", "path": "two.yaml"}]}, "must be distinct"),
    ({"battery": [{"id": "a", "path": "one.yaml", "expect": "fail"}]}, "must have id and path"),
    ({"surprise": 1}, "unknown keys"),
    ({"schema_version": 2}, "unsupported schema_version"),
    ({"timeout_s": 0}, "positive number"),
    ({"sample": 0}, "at least 1"),
    ({"diagnose": "yes"}, "true or false"),
    ({"operators": []}, "non-empty list of operator names"),
    ({"equivalent": [{"id": "x", "line": "y"}]}, "must have id, line and reason"),
])
def test_invalid_campaigns_name_the_problem(tmp_path, campaign, match):
    with pytest.raises(ConfigError, match=match):
        load_campaign(_files(tmp_path, **campaign))


def test_battery_experiments_must_be_fault_free(tmp_path):
    path = _files(tmp_path)
    doc = yaml.safe_load((tmp_path / "one.yaml").read_text(encoding="utf-8"))
    (tmp_path / "one.yaml").write_text(yaml.safe_dump({**doc, "faults": ["lose_ack"]}), encoding="utf-8")
    with pytest.raises(ConfigError, match="unmodified system"):
        load_campaign(path)


def test_seeds_expand_and_parameters_and_timeout_apply_to_every_experiment(tmp_path):
    campaign = load_campaign(_files(tmp_path, parameters={"transactions": 3}, timeout_s=7, battery=[
        {"id": "one", "path": "one.yaml", "seeds": {"count": 2, "start": 4}}, {"id": "two", "path": "two.yaml"}]))
    assert [b.id for b in campaign.battery] == ["one@4", "one@5", "two"]
    assert [b.experiment.seed for b in campaign.battery] == [4, 5, 1]
    assert all(b.experiment.parameters == {"transactions": 3} and b.experiment.timeout_s == 7.0 for b in campaign.battery)


def test_outputs_are_written_and_the_command_gates_on_the_score(tmp_path, capsys, monkeypatch):
    import crosslayer.core.mutation.campaign as campaign_mod

    original = campaign_mod.CampaignRunner.__init__

    def init(self, output_root, **kwargs):
        original(self, output_root, **{**kwargs, "runner_factory": _factory()})

    monkeypatch.setattr(campaign_mod.CampaignRunner, "__init__", init)
    path, out = str(_files(tmp_path)), str(tmp_path / "out")
    assert main(["mutate", path, "--out", out, "--min-score", "0.5"]) == 0
    text = capsys.readouterr().out
    assert "score     60.0% (3/5 detected)" in text and "SURVIVED     mutant sys.v:3:1:rel" in text
    run_dir = next((tmp_path / "out").glob("mutation-demo-*"))
    assert {p.name for p in run_dir.iterdir()} == {"results.json", "report.md", "report.html"}
    assert json.loads((run_dir / "results.json").read_text(encoding="utf-8"))["summary"]["score"] == 0.6

    assert main(["mutate", path, "--out", out, "--min-score", "0.7"]) == 1
    assert "GATE      score 60.0% is below the minimum 70.0%" in capsys.readouterr().out
    assert main(["mutate", path, "--out", out, "--only", "sys.v:1:1:drop", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["summary"]["score"] == 1.0
    assert main(["mutate", path, "--list", "--sample", "2"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 2
