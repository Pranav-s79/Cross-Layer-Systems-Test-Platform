"""``--fail-on SEVERITY``: fail the exit code only for failures at or above a severity."""

from __future__ import annotations

from pathlib import Path

import pytest

from crosslayer.cli import main
from crosslayer.core.contracts.evaluator import verdict_at_threshold
from crosslayer.core.verdict import Verdict

REF = Path(__file__).resolve().parents[1] / "experiments" / "reference"


@pytest.mark.parametrize("threshold, expected", [
    ("minor", Verdict.FAIL), ("major", Verdict.FAIL), ("critical", Verdict.PASS),
])
def test_major_failure_against_each_threshold(threshold, expected):
    rows = [("critical", "fail_run", "pass"), ("major", "fail_run", "fail"), ("minor", "fail_run", "pass")]
    assert verdict_at_threshold(rows, threshold) is expected


def test_minor_failure_is_ignored_above_minor():
    rows = [("major", "fail_run", "pass"), ("minor", "fail_run", "fail")]
    assert verdict_at_threshold(rows, "minor") is Verdict.FAIL
    assert verdict_at_threshold(rows, "major") is Verdict.PASS


def test_other_outcomes_are_unchanged():
    assert verdict_at_threshold([("minor", "fail_run", "error")], "critical") is Verdict.ERROR
    assert verdict_at_threshold([("minor", "fail_run", "inconclusive")], "critical") is Verdict.INCONCLUSIVE
    assert verdict_at_threshold([("major", "fail_run", "fail")], "major") is Verdict.FAIL
    # warn contracts never decide the run; a run with nothing gating verified is inconclusive
    assert verdict_at_threshold([("critical", "warn", "fail")], "minor") is Verdict.INCONCLUSIVE


def test_only_ignored_failures_leave_nothing_unverified():
    # the one contract that ran failed below the threshold: treated as passing, not as "nothing verified"
    assert verdict_at_threshold([("minor", "fail_run", "fail")], "major") is Verdict.PASS


@pytest.mark.parametrize("fault, threshold, code", [
    ("fault_reorder", None, 1),          # processing_order (major) fails
    ("fault_reorder", "minor", 1),
    ("fault_reorder", "major", 1),
    ("fault_reorder", "critical", 0),
    ("fault_slow_consumer", "critical", 1),  # rx_accounted (critical) fails
])
def test_run_exit_code_per_threshold(tmp_path, capsys, fault, threshold, code):
    args = ["run", str(REF / f"{fault}.yaml"), "--out", str(tmp_path)]
    if threshold:
        args += ["--fail-on", threshold]
    assert main(args) == code
    out = capsys.readouterr().out
    assert "verdict   FAIL" in out  # the report keeps the real verdict
    assert ("fail-on" in out) == (code == 0)


def test_unknown_severity_names_valid_ones(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["run", str(REF / "baseline.yaml"), "--fail-on", "fatal"])
    assert exc.value.code == 2
    assert "critical, major, minor" in capsys.readouterr().err


def test_suite_counts_low_severity_failure_as_met(tmp_path, capsys):
    suite = tmp_path / "suite.yaml"
    (tmp_path / "reorder.yaml").write_text((REF / "fault_reorder.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    suite.write_text(
        "schema_version: 1\nname: mixed\nexperiments:\n"
        "  - {id: reorder, path: reorder.yaml, expect: pass}\n", encoding="utf-8")
    assert main(["suite", str(suite), "--out", str(tmp_path / "o")]) == 1
    assert main(["suite", str(suite), "--out", str(tmp_path / "o"), "--fail-on", "major"]) == 1
    assert main(["suite", str(suite), "--out", str(tmp_path / "o"), "--fail-on", "critical"]) == 0
    assert "got PASS" in capsys.readouterr().out


def test_suite_fault_entries_keep_their_expectation(tmp_path):
    suite = tmp_path / "suite.yaml"
    (tmp_path / "reorder.yaml").write_text((REF / "fault_reorder.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    suite.write_text(
        "schema_version: 1\nname: faults\nexperiments:\n"
        "  - {id: reorder, path: reorder.yaml, expect: fail}\n", encoding="utf-8")
    assert main(["suite", str(suite), "--out", str(tmp_path / "o"), "--fail-on", "critical"]) == 0


def test_unknown_severity_value_is_rejected():
    with pytest.raises(ValueError):
        verdict_at_threshold([("severe", "fail_run", "fail")], "major")
