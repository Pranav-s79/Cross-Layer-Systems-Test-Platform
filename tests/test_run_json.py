"""``crosslayer run --json``: one machine-readable document on stdout."""

from __future__ import annotations

import json
from pathlib import Path

from crosslayer.cli import main
from crosslayer.core.artifacts.bundle import load_manifest

REF = Path(__file__).resolve().parents[1] / "experiments" / "reference"


def _run(args, capsys):
    code = main(args)
    captured = capsys.readouterr()
    return code, json.loads(captured.out), captured.err


def test_passing_run_document(tmp_path, capsys):
    code, doc, _ = _run(["run", str(REF / "baseline.yaml"), "--out", str(tmp_path), "--json"], capsys)
    assert code == 0
    manifest = load_manifest(Path(doc["bundle"]))
    assert doc["verdict"] == doc["exit_verdict"] == "pass"
    assert doc["run_id"] == manifest["run_id"]
    assert doc["config_hash"] == manifest["config_hash"]
    assert doc["fingerprint"] == manifest["events"]["fingerprint"]
    assert doc["seed"] == manifest["experiment"]["seed"]
    assert doc["faults"] == []
    assert doc["top_hypothesis"] is None or "subsystem" in doc["top_hypothesis"]
    assert doc["contracts"]
    assert all(c["verdict"] == "pass" and c["violations"] == 0 for c in doc["contracts"])
    assert {"id", "verdict", "severity", "violations"} == set(doc["contracts"][0])


def test_faulted_run_document_lists_violations_and_hypothesis(tmp_path, capsys):
    code, doc, _ = _run(["run", str(REF / "fault_reorder.yaml"), "--out", str(tmp_path), "--json"], capsys)
    assert code == 1
    assert doc["verdict"] == "fail"
    assert doc["faults"] == ["reorder"]
    failing = [c for c in doc["contracts"] if c["verdict"] == "fail"]
    assert [c["id"] for c in failing] == ["pipeline.processing_order"]
    assert failing[0]["severity"] == "major"
    assert failing[0]["violations"] == 22
    assert doc["top_hypothesis"]["subsystem"] == "ring_buffer"
    assert doc["top_hypothesis"]["interface"] == "buffer_to_proc"


def test_fail_on_changes_exit_code_not_verdict(tmp_path, capsys):
    code, doc, _ = _run(
        ["run", str(REF / "fault_reorder.yaml"), "--out", str(tmp_path), "--fail-on", "critical", "--json"], capsys)
    assert code == 0
    assert doc["verdict"] == "fail"
    assert doc["exit_verdict"] == "pass"


def test_dry_run_prints_the_plan_and_writes_nothing(tmp_path, capsys):
    out = tmp_path / "runs"
    code, doc, _ = _run(["run", str(REF / "fault_reorder.yaml"), "--out", str(out), "--dry-run", "--json",
                         "--set", "packets=50"], capsys)
    assert code == 0
    assert doc["dry_run"] is True
    assert doc["experiment"] == "sensor-pipeline-reorder"
    assert doc["faults"] == ["reorder"]
    assert doc["overrides"] == ["packets=50"]
    assert "pipeline.processing_order" in doc["contracts"]
    assert not out.exists()


def test_config_error_keeps_stdout_empty(tmp_path, capsys):
    code = main(["run", str(REF / "baseline.yaml"), "--out", str(tmp_path), "--set", "nonsense=1", "--json"])
    captured = capsys.readouterr()
    assert code == 4
    assert captured.out == ""
    assert "nonsense" in captured.err


def test_text_output_is_unchanged_without_json(tmp_path, capsys):
    assert main(["run", str(REF / "baseline.yaml"), "--out", str(tmp_path)]) == 0
    assert "verdict   PASS" in capsys.readouterr().out
