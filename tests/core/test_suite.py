"""Experiment suites: dependency order, expectations, blocking, outputs."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import yaml

from crosslayer.core.errors import ConfigError
from crosslayer.core.orchestrator import ExperimentRunner
from crosslayer.core.orchestrator.suite import (
    SuiteRunner,
    execution_order,
    load_suite,
    render_suite_junit,
    render_suite_summary,
)
from crosslayer.core.verdict import Verdict
from tests.core.test_runner import CONTRACTS, FakeAdapter


def _experiment(tmp_path: Path, name: str, faults=()) -> str:
    doc = {"schema_version": 1, "name": name, "adapter": "fake", "seed": 1,
           "contracts": CONTRACTS, "faults": list(faults)}
    (tmp_path / f"{name}.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
    return f"{name}.yaml"


def _suite(tmp_path: Path, entries: list[dict]) -> Path:
    path = tmp_path / "suite.yaml"
    path.write_text(yaml.safe_dump({"schema_version": 1, "name": "Demo Suite", "experiments": entries}),
                    encoding="utf-8")
    return path


def _runner(tmp_path: Path) -> SuiteRunner:
    return SuiteRunner(tmp_path / "out",
                       runner_factory=lambda out: ExperimentRunner(out, adapter_loader=lambda ref: FakeAdapter()))


def test_order_follows_dependencies_then_file_order(tmp_path):
    exp = _experiment(tmp_path, "e")
    suite = load_suite(_suite(tmp_path, [
        {"id": "c", "path": exp, "depends_on": ["b"]},
        {"id": "a", "path": exp},
        {"id": "b", "path": exp, "depends_on": ["a"]},
        {"id": "d", "path": exp},
    ]))
    # Among experiments whose dependencies are met, the one listed first runs
    # first: c (listed first) is ready after b, so it runs before d.
    assert [e.id for e in execution_order(suite.entries)] == ["a", "b", "c", "d"]


def test_cycle_is_reported_with_its_path(tmp_path):
    exp = _experiment(tmp_path, "e")
    with pytest.raises(ConfigError, match=r"dependency cycle: a -> b -> c -> a"):
        load_suite(_suite(tmp_path, [
            {"id": "a", "path": exp, "depends_on": ["b"]},
            {"id": "b", "path": exp, "depends_on": ["c"]},
            {"id": "c", "path": exp, "depends_on": ["a"]},
            {"id": "d", "path": exp},
        ]))


@pytest.mark.parametrize(
    "entries, match",
    [
        ([{"id": "a", "path": "e.yaml", "depends_on": ["a"]}], "depends on itself"),
        ([{"id": "a", "path": "e.yaml", "depends_on": ["ghost"]}], "unknown experiments"),
        ([{"id": "a", "path": "e.yaml"}, {"id": "a", "path": "e.yaml"}], "duplicate"),
        ([{"id": "A B", "path": "e.yaml"}], "'id' must be"),
        ([{"id": "a", "path": "e.yaml", "expect": "maybe"}], "expect must be"),
        ([{"id": "a", "path": "missing.yaml"}], "cannot read file"),
        ([{"id": "a", "path": "e.yaml", "retries": 3}], "unknown keys"),
    ],
)
def test_configuration_errors(tmp_path, entries, match):
    _experiment(tmp_path, "e")
    with pytest.raises(ConfigError, match=match):
        load_suite(_suite(tmp_path, entries))


def test_expected_failures_are_met(tmp_path):
    suite = load_suite(_suite(tmp_path, [
        {"id": "baseline", "path": _experiment(tmp_path, "baseline")},
        {"id": "fault", "path": _experiment(tmp_path, "fault", ["lose_ack"]), "expect": "fail",
         "depends_on": ["baseline"]},
    ]))
    outcome = _runner(tmp_path).run(suite)
    assert outcome.passed
    assert [(r.entry.id, r.status, r.verdict) for r in outcome.results] == [
        ("baseline", "met", Verdict.PASS), ("fault", "met", Verdict.FAIL)]


def test_failed_baseline_blocks_dependents(tmp_path):
    # the "baseline" is broken (it injects the fault) but still expects PASS
    suite = load_suite(_suite(tmp_path, [
        {"id": "baseline", "path": _experiment(tmp_path, "broken", ["lose_ack"])},
        {"id": "fault", "path": _experiment(tmp_path, "fault", ["lose_ack"]), "expect": "fail",
         "depends_on": ["baseline"]},
        {"id": "independent", "path": _experiment(tmp_path, "ok")},
    ]))
    outcome = _runner(tmp_path).run(suite)
    assert not outcome.passed
    status = {r.entry.id: (r.status, r.blocked_by) for r in outcome.results}
    assert status == {"baseline": ("unmet", []), "fault": ("blocked", ["baseline"]), "independent": ("met", [])}

    # a blocked experiment never ran: only two bundles exist
    assert len(list((outcome.suite_dir / "runs").iterdir())) == 2
    summary = json.loads((outcome.suite_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["counts"] == {"met": 1, "flaky": 0, "unmet": 1, "blocked": 1, "skipped": 0}
    junit = ET.parse(outcome.suite_dir / "junit.xml").getroot()
    assert (junit.get("failures"), junit.get("skipped")) == ("1", "1")
    assert "blocked by baseline" in (outcome.suite_dir / "report.md").read_text(encoding="utf-8")


def test_fail_fast_skips_the_rest(tmp_path):
    suite = load_suite(_suite(tmp_path, [
        {"id": "a", "path": _experiment(tmp_path, "a")},
        {"id": "b", "path": _experiment(tmp_path, "bad", ["lose_ack"])},
        {"id": "c", "path": _experiment(tmp_path, "c")},
        {"id": "d", "path": _experiment(tmp_path, "d"), "depends_on": ["b"]},
    ]))
    outcome = _runner(tmp_path).run(suite, fail_fast=True)
    assert not outcome.passed
    assert [(r.entry.id, r.status) for r in outcome.results] == [
        ("a", "met"), ("b", "unmet"), ("c", "skipped"), ("d", "skipped")]
    assert len(list((outcome.suite_dir / "runs").iterdir())) == 2  # skipped ones never ran
    summary = json.loads((outcome.suite_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["counts"] == {"met": 1, "flaky": 0, "unmet": 1, "blocked": 0, "skipped": 2}
    junit = ET.parse(outcome.suite_dir / "junit.xml").getroot()
    assert (junit.get("failures"), junit.get("skipped")) == ("1", "2")
    assert "skipped (fail-fast)" in (outcome.suite_dir / "report.md").read_text(encoding="utf-8")


def test_without_fail_fast_everything_runs(tmp_path):
    suite = load_suite(_suite(tmp_path, [
        {"id": "b", "path": _experiment(tmp_path, "bad", ["lose_ack"])},
        {"id": "c", "path": _experiment(tmp_path, "c")},
    ]))
    outcome = _runner(tmp_path).run(suite)
    assert [r.status for r in outcome.results] == ["unmet", "met"]


def test_transitive_blocking(tmp_path):
    suite = load_suite(_suite(tmp_path, [
        {"id": "a", "path": _experiment(tmp_path, "bad", ["lose_ack"])},
        {"id": "b", "path": _experiment(tmp_path, "b"), "depends_on": ["a"]},
        {"id": "c", "path": _experiment(tmp_path, "c"), "depends_on": ["b"]},
    ]))
    outcome = _runner(tmp_path).run(suite)
    assert [(r.entry.id, r.status) for r in outcome.results] == [("a", "unmet"), ("b", "blocked"), ("c", "blocked")]


def test_misconfigured_entry_fails_before_anything_runs(tmp_path):
    suite = load_suite(_suite(tmp_path, [
        {"id": "first", "path": _experiment(tmp_path, "first")},
        {"id": "broken", "path": _experiment(tmp_path, "broken", ["no_such_fault"])},
    ]))
    with pytest.raises(ConfigError, match="experiment 'broken'.*unknown faults"):
        _runner(tmp_path).run(suite)
    assert not (tmp_path / "out").exists()  # not even the first experiment ran


# -- seed sweeps ------------------------------------------------------------------


class CoverageAdapter(FakeAdapter):
    """Reports coverage bins that depend on the seed: odd seeds hit `a`, even seeds hit `b`."""

    def normalize(self, ctx, artifacts):
        result = super().normalize(ctx, artifacts)
        result.stats["coverage"] = {"ops": {"a": ctx.seed % 2, "b": 1 - ctx.seed % 2, "never": 0}}
        return result


def test_seeds_expand_into_one_entry_per_seed(tmp_path):
    suite = load_suite(_suite(tmp_path, [
        {"id": "base", "path": _experiment(tmp_path, "base"), "seeds": [3, 5]},
        {"id": "range", "path": _experiment(tmp_path, "range"), "seeds": {"count": 3, "start": 10}},
    ]))
    assert [(e.id, e.experiment.seed, e.sweep) for e in suite.entries] == [
        ("base@3", 3, "base"), ("base@5", 5, "base"),
        ("range@10", 10, "range"), ("range@11", 11, "range"), ("range@12", 12, "range"),
    ]


def test_dependencies_pair_by_seed_or_fan_out(tmp_path):
    suite = load_suite(_suite(tmp_path, [
        {"id": "base", "path": _experiment(tmp_path, "base"), "seeds": [1, 2]},
        {"id": "paired", "path": _experiment(tmp_path, "paired"), "seeds": [1, 2], "depends_on": ["base"]},
        {"id": "other", "path": _experiment(tmp_path, "other"), "seeds": [7], "depends_on": ["base"]},
        {"id": "single", "path": _experiment(tmp_path, "single"), "depends_on": ["base"]},
    ]))
    deps = {e.id: e.depends_on for e in suite.entries}
    assert deps["paired@1"] == ("base@1",) and deps["paired@2"] == ("base@2",)
    assert deps["other@7"] == ("base@1", "base@2")
    assert deps["single"] == ("base@1", "base@2")


@pytest.mark.parametrize(
    "seeds, match",
    [
        ([], "non-empty list"),
        ([1, 1], "distinct"),
        ([-1], "non-negative"),
        ({"count": 0}, "'count' must be a positive integer"),
        ({"count": 2, "step": 1}, "unknown keys"),
        ({"count": 1001}, "at most 1000 seeds"),
        ("1,2", "non-empty list"),
    ],
)
def test_invalid_seeds_name_the_entry(tmp_path, seeds, match):
    with pytest.raises(ConfigError, match=match) as info:
        load_suite(_suite(tmp_path, [{"id": "a", "path": _experiment(tmp_path, "a"), "seeds": seeds}]))
    assert "experiments[0].seeds" in str(info.value)


def test_sweep_runs_every_seed_and_sums_coverage(tmp_path):
    path = _suite(tmp_path, [
        {"id": "base", "path": _experiment(tmp_path, "base"), "seeds": {"count": 3}},
        {"id": "fault", "path": _experiment(tmp_path, "fault", ["lose_ack"]), "expect": "fail",
         "seeds": {"count": 3}, "depends_on": ["base"]},
    ])
    runner = SuiteRunner(tmp_path / "out", runner_factory=lambda out: ExperimentRunner(
        out, adapter_loader=lambda ref: CoverageAdapter()))
    outcome = runner.run(load_suite(path))
    assert outcome.passed
    assert [r.entry.id for r in outcome.results] == ["base@1", "base@2", "base@3", "fault@1", "fault@2", "fault@3"]
    summary = json.loads((outcome.suite_dir / "summary.json").read_text(encoding="utf-8"))
    base = next(s for s in summary["sweeps"] if s["sweep"] == "base")
    assert base["seeds"] == [1, 2, 3] and base["counts"]["met"] == 3
    assert base["coverage"] == {"ops": {"a": 2, "b": 1, "never": 0}}
    assert base["never_hit"] == {"ops": ["never"]}
    assert summary["experiments"][0]["sweep"] == "base" and summary["experiments"][0]["seed"] == 1
    report = (outcome.suite_dir / "report.md").read_text(encoding="utf-8")
    assert "## Sweeps" in report and "| `base` | 3 | 3 | 0 | 0 | 0 | ops: never |" in report


def test_sweep_without_coverage_says_so(tmp_path):
    outcome = _runner(tmp_path).run(load_suite(_suite(tmp_path, [
        {"id": "base", "path": _experiment(tmp_path, "base"), "seeds": [1, 2]}])))
    report = (outcome.suite_dir / "report.md").read_text(encoding="utf-8")
    assert "| `base` | 2 | 2 | 0 | 0 | 0 | no coverage reported |" in report


# -- parallel execution ------------------------------------------------------------


def _statuses(outcome):
    return [(r.entry.id, r.status, r.verdict) for r in outcome.results]


def _parallel(tmp_path: Path, jobs: int, adapter=FakeAdapter) -> SuiteRunner:
    return SuiteRunner(tmp_path / f"out{jobs}", jobs=jobs,
                       runner_factory=lambda out: ExperimentRunner(out, adapter_loader=lambda ref: adapter()))


def test_parallel_suite_matches_sequential_results_and_order(tmp_path):
    entries = [
        {"id": "base", "path": _experiment(tmp_path, "base"), "seeds": [1, 2, 3]},
        {"id": "fault", "path": _experiment(tmp_path, "fault", ["lose_ack"]), "expect": "fail",
         "seeds": [1, 2, 3], "depends_on": ["base"]},
        {"id": "wrong", "path": _experiment(tmp_path, "wrong", ["lose_ack"])},  # unmet: expects pass
        {"id": "after_wrong", "path": _experiment(tmp_path, "after"), "depends_on": ["wrong"]},
    ]
    suite = load_suite(_suite(tmp_path, entries))
    sequential = _parallel(tmp_path, 1).run(suite)
    parallel = _parallel(tmp_path, 4).run(suite)
    assert _statuses(parallel) == _statuses(sequential)
    assert ("after_wrong", "blocked", None) in _statuses(parallel)
    assert (parallel.suite_dir / "report.md").read_text(encoding="utf-8").count("|") == \
        (sequential.suite_dir / "report.md").read_text(encoding="utf-8").count("|")


def test_parallel_fail_fast_starts_nothing_new_after_an_unmet_result(tmp_path):
    entries = [{"id": "wrong", "path": _experiment(tmp_path, "wrong", ["lose_ack"])}]
    entries += [{"id": f"later{i}", "path": _experiment(tmp_path, f"later{i}"), "depends_on": ["wrong"]}
                for i in range(3)]
    outcome = _parallel(tmp_path, 3).run(load_suite(_suite(tmp_path, entries)), fail_fast=True)
    assert [r.status for r in outcome.results] == ["unmet", "skipped", "skipped", "skipped"]


def test_parallel_runs_of_one_configuration_get_their_own_bundles(tmp_path):
    path = _experiment(tmp_path, "same")
    entries = [{"id": f"copy{i}", "path": path} for i in range(4)]
    outcome = _parallel(tmp_path, 4).run(load_suite(_suite(tmp_path, entries)))
    assert outcome.passed
    assert len({r.bundle_dir for r in outcome.results}) == 4


def test_jobs_must_be_positive(tmp_path):
    with pytest.raises(ConfigError, match="jobs must be a positive integer"):
        SuiteRunner(tmp_path, jobs=0)


def test_reference_suite_runs_in_worker_processes(tmp_path):
    suite = load_suite(Path(__file__).resolve().parents[2] / "experiments" / "reference" / "suite.yaml")
    outcome = SuiteRunner(tmp_path / "out", jobs=2).run(suite)
    assert outcome.passed
    assert all(r.bundle_dir and (r.bundle_dir / "manifest.json").is_file() for r in outcome.results)


# -- --only -------------------------------------------------------------------------


def _only_suite(tmp_path: Path) -> Path:
    return _suite(tmp_path, [
        {"id": "base", "path": _experiment(tmp_path, "base")},
        {"id": "fault", "path": _experiment(tmp_path, "fault", ["lose_ack"]), "expect": "fail",
         "depends_on": ["base"]},
        {"id": "other", "path": _experiment(tmp_path, "other")},
        {"id": "sweep", "path": _experiment(tmp_path, "sweep"), "seeds": [1, 2], "depends_on": ["base"]},
    ])


def test_only_runs_the_selection_and_its_dependencies(tmp_path):
    suite = load_suite(_only_suite(tmp_path))
    outcome = _runner(tmp_path).run(suite, only=["fault"])
    assert [(r.entry.id, r.status, r.skip_reason) for r in outcome.results] == [
        ("base", "met", None), ("fault", "met", None), ("other", "skipped", "not selected"),
        ("sweep@1", "skipped", "not selected"), ("sweep@2", "skipped", "not selected")]
    assert outcome.passed  # unselected experiments do not fail the suite
    assert len(list((outcome.suite_dir / "runs").iterdir())) == 2
    summary = json.loads((outcome.suite_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["only"] == ["fault"]
    assert summary["counts"] == {"met": 2, "flaky": 0, "unmet": 0, "blocked": 0, "skipped": 3}
    assert "skipped (not selected)" in (outcome.suite_dir / "report.md").read_text(encoding="utf-8")
    message = ET.parse(outcome.suite_dir / "junit.xml").getroot().find(".//skipped").get("message")
    assert message == "skipped: not selected"


def test_only_accepts_a_sweep_id_or_one_seed(tmp_path):
    suite = load_suite(_only_suite(tmp_path))
    whole = _runner(tmp_path).run(suite, only=["sweep"])
    assert [r.status for r in whole.results if r.entry.id.startswith("sweep")] == ["met", "met"]
    one = _runner(tmp_path).run(suite, only=["sweep@2"])
    assert {r.entry.id: r.status for r in one.results} == {
        "base": "met", "fault": "skipped", "other": "skipped", "sweep@1": "skipped", "sweep@2": "met"}


def test_without_only_nothing_is_deselected(tmp_path):
    outcome = _runner(tmp_path).run(load_suite(_only_suite(tmp_path)))
    assert all(r.skip_reason is None for r in outcome.results)
    summary = json.loads((outcome.suite_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["only"] is None


def test_unmet_selected_experiment_still_fails_the_suite(tmp_path):
    suite = load_suite(_suite(tmp_path, [
        {"id": "wrong", "path": _experiment(tmp_path, "wrong", ["lose_ack"])},
        {"id": "fine", "path": _experiment(tmp_path, "fine")},
    ]))
    outcome = _runner(tmp_path).run(suite, only=["wrong"])
    assert not outcome.passed
    assert [r.status for r in outcome.results] == ["unmet", "skipped"]


@pytest.mark.parametrize("only, match", [
    (["nope"], r"unknown experiment 'nope' in only \(valid: base, fault, other, sweep, sweep@1, sweep@2\)"),
    (["sweep@9"], "unknown experiment 'sweep@9'"),
    ([], "'only' must name at least one experiment"),
])
def test_only_rejects_unknown_names_before_running(tmp_path, only, match):
    runner = _runner(tmp_path)
    with pytest.raises(ConfigError, match=match):
        runner.run(load_suite(_only_suite(tmp_path)), only=only)
    assert not (tmp_path / "out").exists() or not list((tmp_path / "out").iterdir())


def test_only_does_not_plan_unselected_experiments(tmp_path):
    entries = [{"id": "good", "path": _experiment(tmp_path, "good")},
               {"id": "broken", "path": _experiment(tmp_path, "broken", ["no_such_fault"])}]
    suite = load_suite(_suite(tmp_path, entries))
    with pytest.raises(ConfigError, match="experiment 'broken'"):
        _runner(tmp_path).run(suite)
    outcome = _runner(tmp_path).run(suite, only=["good"])
    assert [r.status for r in outcome.results] == ["met", "skipped"]


def test_parallel_only_matches_sequential(tmp_path):
    suite = load_suite(_only_suite(tmp_path))
    sequential = _parallel(tmp_path, 1).run(suite, only=["sweep@1"])
    parallel = _parallel(tmp_path, 3).run(suite, only=["sweep@1"])
    assert _statuses(parallel) == _statuses(sequential)
    assert [r.skip_reason for r in parallel.results] == [r.skip_reason for r in sequential.results]


# -- suite-wide JUnit ---------------------------------------------------------------


def test_suite_junit_has_a_testsuite_per_experiment_with_skips(tmp_path):
    suite = load_suite(_suite(tmp_path, [
        {"id": "base", "path": _experiment(tmp_path, "base")},
        {"id": "fault", "path": _experiment(tmp_path, "fault", ["lose_ack"]), "expect": "fail",
         "depends_on": ["base"]},
        {"id": "other", "path": _experiment(tmp_path, "other")},
    ]))
    outcome = _runner(tmp_path).run(suite, only=["fault"])
    root = ET.fromstring(render_suite_junit(outcome))
    assert root.tag == "testsuites" and root.get("name") == "Demo Suite"
    by_id = {s.get("name"): s for s in root.findall("testsuite")}
    assert list(by_id) == ["base", "fault", "other"]

    # a PASS experiment carries its contract cases and a passing expectation
    base_cases = {c.get("name") for c in by_id["base"].findall("testcase")}
    assert "expectation" in base_cases and len(base_cases) > 1
    assert by_id["base"].get("failures") == "0"

    # an expected FAIL: failing contract cases become skips, nothing is red
    fault = by_id["fault"]
    assert fault.get("failures") == "0" and fault.get("errors") == "0"
    skips = [c.find("skipped").get("message") for c in fault.findall("testcase") if c.find("skipped") is not None]
    assert skips and all(m.startswith("expected FAIL: FAIL:") for m in skips)

    # an unselected experiment is one skipped case
    other = by_id["other"].findall("testcase")
    assert len(other) == 1 and other[0].find("skipped").get("message") == "skipped: not selected"

    totals = {k: sum(int(s.get(k)) for s in by_id.values()) for k in ("tests", "failures", "errors", "skipped")}
    assert {k: int(root.get(k)) for k in totals} == totals


def test_suite_junit_reports_unmet_and_blocked(tmp_path):
    suite = load_suite(_suite(tmp_path, [
        {"id": "baseline", "path": _experiment(tmp_path, "broken", ["lose_ack"])},
        {"id": "dep", "path": _experiment(tmp_path, "dep"), "depends_on": ["baseline"]},
    ]))
    root = ET.fromstring(render_suite_junit(_runner(tmp_path).run(suite)))
    base, dep = root.findall("testsuite")
    # unmet: the expectation case fails and the contract failures stay failures
    expectation = next(c for c in base.findall("testcase") if c.get("name") == "expectation")
    assert expectation.find("failure").get("message") == "expected PASS, got FAIL"
    assert int(base.get("failures")) >= 2
    assert [c.find("skipped").get("message") for c in dep.findall("testcase")] == ["blocked by baseline"]
    assert root.get("failures") == str(sum(int(s.get("failures")) for s in (base, dep)))


# -- --since-ref ---------------------------------------------------------------------


def _git(repo: Path, *args: str) -> None:
    import subprocess
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                   check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    """A git repository holding the `_only_suite` files, committed once."""
    path = tmp_path / "repo"
    path.mkdir()
    suite = load_suite(_only_suite(path))
    _git(path, "init", "-q")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "init")
    return path, suite


def _by_dir(directory):
    return lambda adapter: directory


def _selected(repo_dir, suite, **kw):
    from crosslayer.core.orchestrator.changes import changed_files, select_changed
    return select_changed(suite, changed_files("HEAD", repo_dir), **kw)


def test_nothing_changed_selects_nothing(repo, tmp_path):
    path, suite = repo
    assert _selected(path, suite, adapter_dir=_by_dir(tmp_path / "adapter")) == set()


def test_changed_experiment_file_selects_it_and_its_dependencies(repo, tmp_path):
    path, suite = repo
    (path / "fault.yaml").write_text((path / "fault.yaml").read_text() + "# touched\n")
    assert _selected(path, suite, adapter_dir=_by_dir(tmp_path / "adapter")) == {"base", "fault"}


def test_a_changed_sweep_file_selects_every_seed(repo, tmp_path):
    path, suite = repo
    (path / "sweep.yaml").write_text((path / "sweep.yaml").read_text() + "# touched\n")
    assert _selected(path, suite, adapter_dir=_by_dir(tmp_path / "adapter")) == {"base", "sweep@1", "sweep@2"}


def test_untracked_and_deleted_files_count_as_changes(repo, tmp_path):
    path, suite = repo
    (path / "other.yaml").unlink()
    (path / "new.txt").write_text("x")
    assert _selected(path, suite, adapter_dir=_by_dir(tmp_path / "adapter")) == {"other"}
    from crosslayer.core.orchestrator.changes import changed_files
    assert (path / "new.txt").resolve() in changed_files("HEAD", path)


def test_a_change_under_the_adapters_directory_selects_every_experiment_using_it(repo, tmp_path):
    path, suite = repo
    adapter = path / "adapter"
    adapter.mkdir()
    (adapter / "code.py").write_text("x = 1\n")
    assert _selected(path, suite, adapter_dir=_by_dir(adapter)) == {e.id for e in suite.entries}


def test_an_unlocatable_adapter_is_always_selected(repo):
    path, suite = repo
    assert _selected(path, suite, adapter_dir=lambda adapter: None) == {e.id for e in suite.entries}


def test_a_change_to_the_suite_file_selects_everything(repo, tmp_path):
    path, suite = repo
    (path / "suite.yaml").write_text((path / "suite.yaml").read_text() + "# touched\n")
    assert _selected(path, suite, adapter_dir=_by_dir(tmp_path / "adapter")) == {e.id for e in suite.entries}


def test_a_changed_contract_or_input_file_selects_its_experiment(tmp_path):
    from crosslayer.core.orchestrator.changes import changed_files, select_changed
    repo_dir = tmp_path / "r"
    repo_dir.mkdir()
    doc = {"schema_version": 1, "name": "e", "adapter": "fake", "seed": 1, "contracts": ["c.yaml"],
           "inputs": ["in.log"]}
    (repo_dir / "c.yaml").write_text(yaml.safe_dump({"schema_version": 1, "contracts": CONTRACTS}), encoding="utf-8")
    (repo_dir / "in.log").write_text("a\n")
    (repo_dir / "a.yaml").write_text(yaml.safe_dump({**doc, "name": "a"}), encoding="utf-8")
    other = {k: v for k, v in doc.items() if k not in ("contracts", "inputs")}
    (repo_dir / "b.yaml").write_text(yaml.safe_dump({**other, "name": "b", "contracts": CONTRACTS}), encoding="utf-8")
    suite = load_suite(_suite(repo_dir, [{"id": "a", "path": "a.yaml"}, {"id": "b", "path": "b.yaml"}]))
    _git(repo_dir, "init", "-q")
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-q", "-m", "init")
    elsewhere = _by_dir(tmp_path / "adapter")
    (repo_dir / "in.log").write_text("changed\n")
    assert select_changed(suite, changed_files("HEAD", repo_dir), adapter_dir=elsewhere) == {"a"}


def test_core_changes_select_everything(repo, tmp_path):
    from crosslayer.core.orchestrator.changes import _CORE_DIR, select_changed
    path, suite = repo
    changed = {(_CORE_DIR / "verdict.py").resolve()}
    assert select_changed(suite, changed, adapter_dir=_by_dir(tmp_path / "adapter")) == {e.id for e in suite.entries}


def test_unknown_ref_and_non_repository_are_config_errors(repo, tmp_path):
    from crosslayer.core.orchestrator.changes import changed_files
    path, _ = repo
    with pytest.raises(ConfigError, match="unknown git ref 'nope'"):
        changed_files("nope", path)
    with pytest.raises(ConfigError, match="not a git ref"):
        changed_files("--output=x", path)
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(ConfigError, match="git rev-parse failed"):
        changed_files("HEAD", plain)


def test_missing_git_is_a_config_error(repo, monkeypatch):
    from crosslayer.core.orchestrator.changes import changed_files
    monkeypatch.setenv("PATH", "")
    with pytest.raises(ConfigError, match="needs git"):
        changed_files("HEAD", repo[0])


def test_since_runs_the_selection_and_reports_the_rest(repo):
    from crosslayer.core.orchestrator.suite import ChangeSelection
    path, suite = repo
    outcome = _runner(path.parent).run(suite, since=ChangeSelection("main~1", frozenset({"base", "fault"})))
    assert {r.entry.id: r.status for r in outcome.results} == {
        "base": "met", "fault": "met", "other": "skipped", "sweep@1": "skipped", "sweep@2": "skipped"}
    assert outcome.passed
    summary = json.loads((outcome.suite_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["since_ref"] == "main~1" and summary["only"] is None
    assert "Selected by changes since `main~1`" in (outcome.suite_dir / "report.md").read_text(encoding="utf-8")


def test_an_empty_change_selection_runs_nothing_and_passes(repo):
    from crosslayer.core.orchestrator.suite import ChangeSelection
    outcome = _runner(repo[0].parent).run(repo[1], since=ChangeSelection("HEAD", frozenset()))
    assert outcome.passed and {r.status for r in outcome.results} == {"skipped"}
    assert not (outcome.suite_dir / "runs").exists() or not list((outcome.suite_dir / "runs").iterdir())


def test_only_and_since_cannot_be_combined(repo):
    from crosslayer.core.orchestrator.suite import ChangeSelection
    with pytest.raises(ConfigError, match="cannot be combined"):
        _runner(repo[0].parent).run(repo[1], only=["base"], since=ChangeSelection("HEAD", frozenset()))


def test_adapter_source_dir_finds_a_registered_package_and_tolerates_unknown_names():
    from crosslayer.core.adapters.registry import adapter_source_dir
    found = adapter_source_dir("sensor_pipeline")
    assert found is not None and found.name == "sensor_pipeline" and (found / "__init__.py").is_file()
    assert adapter_source_dir("tests.core.test_runner:FakeAdapter") == Path(__file__).resolve().parent
    assert adapter_source_dir("no_such_adapter") is None
    assert adapter_source_dir("no.such.module:Thing") is None


# -- retries ---------------------------------------------------------------------


class _Flaky(FakeAdapter):
    """Loses acknowledgements (so the contracts FAIL) for its first ``bad_runs`` executions."""

    def __init__(self, bad_runs: int):
        super().__init__()
        self.bad_runs = bad_runs
        self.runs = 0

    def execute(self, ctx):
        self.runs += 1
        self.lines = ("0 req 1",) if self.runs <= self.bad_runs else ("0 req 1", "5 ack 1")
        return super().execute(ctx)


def _retrying(tmp_path: Path, adapter: FakeAdapter, retries: int, jobs: int = 1) -> SuiteRunner:
    return SuiteRunner(tmp_path / "out", retries=retries, jobs=jobs,
                       runner_factory=lambda out: ExperimentRunner(out, adapter_loader=lambda ref: adapter))


def _flaky_suite(tmp_path: Path) -> Path:
    return _suite(tmp_path, [
        {"id": "shaky", "path": _experiment(tmp_path, "shaky")},
        {"id": "after", "path": _experiment(tmp_path, "after"), "depends_on": ["shaky"]},
    ])


@pytest.mark.parametrize("jobs", [1, 2])
def test_a_retry_that_matches_is_flaky_not_failed(tmp_path, jobs):
    adapter = _Flaky(bad_runs=1)
    outcome = _retrying(tmp_path, adapter, retries=2, jobs=jobs).run(load_suite(_flaky_suite(tmp_path)))
    shaky, after = outcome.results
    assert (shaky.status, after.status) == ("flaky", "met")  # a flaky entry does not block its dependents
    assert outcome.passed
    assert shaky.verdict is Verdict.PASS and len(shaky.attempts) == 2
    assert [a.verdict for a in shaky.attempts] == [Verdict.FAIL, Verdict.PASS]
    assert shaky.bundle_dir == shaky.attempts[-1].bundle_dir
    first, second = (a.bundle_dir for a in shaky.attempts)
    assert first != second and (first / "manifest.json").is_file() and (second / "manifest.json").is_file()

    summary = json.loads((outcome.suite_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["counts"] == {"met": 1, "flaky": 1, "unmet": 0, "blocked": 0, "skipped": 0}
    entry = summary["experiments"][0]
    assert entry["status"] == "flaky" and [a["verdict"] for a in entry["attempts"]] == ["fail", "pass"]
    assert [a["bundle"] for a in entry["attempts"]] == [first.name, second.name]
    assert "met on attempt 2" in (outcome.suite_dir / "report.md").read_text(encoding="utf-8")
    junit = ET.parse(outcome.suite_dir / "junit.xml").getroot()
    assert (junit.get("failures"), junit.get("skipped")) == ("0", "0")
    props = {p.get("name"): p.get("value") for p in ET.fromstring(render_suite_junit(outcome))
             .find("testsuite").iter("property")}
    assert props["status"] == "flaky" and props["attempts"] == "2"


@pytest.mark.parametrize("jobs", [1, 2])
def test_suite_summary_marks_a_retried_entry_flaky_and_sums_attempt_time(tmp_path, jobs):
    outcome = _retrying(tmp_path, _Flaky(bad_runs=1), retries=2, jobs=jobs).run(load_suite(_flaky_suite(tmp_path)))
    shaky = outcome.results[0]
    assert len(shaky.attempts) == 2 and all(a.seconds > 0 for a in shaky.attempts)
    assert shaky.seconds == sum(a.seconds for a in shaky.attempts)
    doc = json.loads(render_suite_summary(outcome, 1.23456))
    assert [r["status"] for r in doc["experiments"]] == ["flaky", "ok"]
    assert doc["experiments"][0]["bundle"] == str(shaky.bundle_dir)
    assert doc["totals"] == {"experiments": 2, "ok": 1, "failed": 0, "flaky": 1, "skipped": 0, "seconds": 1.235}
    assert doc["passed"] is True and doc["output"] == str(outcome.suite_dir)


def test_a_run_that_matches_first_time_is_not_retried(tmp_path):
    adapter = _Flaky(bad_runs=0)
    outcome = _retrying(tmp_path, adapter, retries=3).run(load_suite(_flaky_suite(tmp_path)))
    assert [r.status for r in outcome.results] == ["met", "met"]
    assert adapter.runs == 2 and all(len(r.attempts) == 1 for r in outcome.results)


@pytest.mark.parametrize("jobs", [1, 2])
def test_an_experiment_that_always_fails_is_unmet_after_every_attempt(tmp_path, jobs):
    adapter = _Flaky(bad_runs=99)
    outcome = _retrying(tmp_path, adapter, retries=2, jobs=jobs).run(load_suite(_flaky_suite(tmp_path)))
    shaky, after = outcome.results
    assert (shaky.status, after.status, after.blocked_by) == ("unmet", "blocked", ["shaky"])
    assert not outcome.passed
    assert len(shaky.attempts) == 3 and adapter.runs == 3  # one run plus two retries, nothing for 'after'
    assert len(list((outcome.suite_dir / "runs").iterdir())) == 3


def test_default_retries_is_zero_and_changes_nothing(tmp_path):
    adapter = _Flaky(bad_runs=1)
    outcome = SuiteRunner(tmp_path / "out", runner_factory=lambda out: ExperimentRunner(
        out, adapter_loader=lambda ref: adapter)).run(load_suite(_flaky_suite(tmp_path)))
    assert [r.status for r in outcome.results] == ["unmet", "blocked"] and adapter.runs == 1


def test_a_retried_fault_experiment_is_judged_against_its_own_expectation(tmp_path):
    # expects FAIL: the first run (ack lost) already matches, so it is met without a retry
    suite = load_suite(_suite(tmp_path, [
        {"id": "fault", "path": _experiment(tmp_path, "fault", ["lose_ack"]), "expect": "fail"}]))
    adapter = _Flaky(bad_runs=0)
    outcome = _retrying(tmp_path, adapter, retries=2).run(suite)
    assert [(r.status, len(r.attempts)) for r in outcome.results] == [("met", 1)]


def test_fail_fast_ignores_flaky_but_stops_on_unmet(tmp_path):
    suite = load_suite(_suite(tmp_path, [
        {"id": "shaky", "path": _experiment(tmp_path, "shaky")},
        {"id": "next", "path": _experiment(tmp_path, "next")},
    ]))
    outcome = _retrying(tmp_path, _Flaky(bad_runs=1), retries=1).run(suite, fail_fast=True)
    assert [r.status for r in outcome.results] == ["flaky", "met"]
    outcome = _retrying(tmp_path, _Flaky(bad_runs=9), retries=1).run(suite, fail_fast=True)
    assert [r.status for r in outcome.results] == ["unmet", "skipped"]


@pytest.mark.parametrize("retries", [-1, 21, True, 1.5])
def test_retries_must_be_a_small_non_negative_integer(tmp_path, retries):
    with pytest.raises(ConfigError, match="retries must be an integer from 0 to 20"):
        SuiteRunner(tmp_path, retries=retries)


# -- plan_entries (suite --list) -----------------------------------------------------


def test_plan_entries_are_in_execution_order_with_sweeps_expanded(tmp_path):
    from crosslayer.core.orchestrator.suite import plan_entries
    suite = load_suite(_suite(tmp_path, [
        {"id": "fault", "path": _experiment(tmp_path, "fault", ["lose_ack"]), "expect": "fail",
         "depends_on": ["base"]},
        {"id": "base", "path": _experiment(tmp_path, "base")},
        {"id": "sweep", "path": _experiment(tmp_path, "sweep"), "seeds": [4, 5], "depends_on": ["base"]},
    ]))
    plan = plan_entries(suite)
    assert [e["id"] for e in plan] == ["base", "fault", "sweep@4", "sweep@5"]
    assert plan[1] == {"id": "fault", "sweep": None, "seed": 1, "experiment": "fault", "adapter": "fake",
                       "expect": "fail", "depends_on": ["base"], "selected": True}
    assert (plan[2]["sweep"], plan[2]["seed"], plan[2]["depends_on"]) == ("sweep", 4, ["base"])


def test_plan_entries_mark_the_selection(tmp_path):
    from crosslayer.core.orchestrator.suite import plan_entries, select_entries
    suite = load_suite(_only_suite(tmp_path))
    plan = plan_entries(suite, select_entries(suite, ["sweep@2"]))
    assert {e["id"]: e["selected"] for e in plan} == {
        "base": True, "fault": False, "other": False, "sweep@1": False, "sweep@2": True}
