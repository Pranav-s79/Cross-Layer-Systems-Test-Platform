"""``crosslayer compare --explain``: the first finding on each side, evidence resolved to raw lines."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from crosslayer.cli import main
from crosslayer.core.orchestrator.compare import compare_bundles, explain_comparison

ROOT = Path(__file__).resolve().parents[1] / "experiments"


def _run(tmp_path: Path, experiment: Path) -> Path:
    out = tmp_path / f"{experiment.parent.name}-{experiment.stem}"
    main(["run", str(experiment), "--out", str(out), "--quiet"])
    [bundle] = [p for p in out.iterdir() if p.is_dir()]
    return bundle


@pytest.fixture(scope="module")
def pipeline_pair(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("pipeline")
    return _run(tmp, ROOT / "reference" / "baseline.yaml"), _run(tmp, ROOT / "reference" / "fault_silent_drop.yaml")


@pytest.fixture(scope="module")
def textlog_pair(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("textlog")
    return _run(tmp, ROOT / "textlog" / "baseline.yaml"), _run(tmp, ROOT / "textlog" / "slow_reply.yaml")


def _json(capsys, *argv) -> tuple[int, dict]:
    capsys.readouterr()
    code = main(["compare", *map(str, argv), "--json"])
    return code, json.loads(capsys.readouterr().out)


def test_json_without_explain_has_no_explanations(pipeline_pair, capsys):
    code, doc = _json(capsys, *pipeline_pair)
    assert code == 1
    assert all("explanation" not in d for d in doc["deltas"])


def test_pipeline_explains_changed_contracts_only(pipeline_pair, capsys):
    code, doc = _json(capsys, *pipeline_pair, "--explain")
    assert code == 1
    by_id = {d["contract_id"]: d for d in doc["deltas"]}
    changed = {cid for cid, d in by_id.items() if d["change"] != "unchanged"}
    assert "pipeline.rx_accounted" in changed
    assert {cid for cid, d in by_id.items() if "explanation" in d} == changed
    ex = by_id["pipeline.rx_accounted"]["explanation"]
    assert ex["baseline"]["verdict"] == "pass" and ex["baseline"]["first_finding"] is None
    assert ex["candidate"]["verdict"] == "fail"
    finding = ex["candidate"]["first_finding"]
    assert finding and ex["candidate"]["finding_count"] >= 1
    evidence = finding["evidence"][0]
    path, line = evidence["raw_artifact_ref"].split("#L")
    expected = (pipeline_pair[1] / path).read_text(encoding="utf-8").splitlines()[int(line) - 1]
    assert evidence["raw_line"] == expected and expected


def test_pipeline_text(pipeline_pair, capsys):
    capsys.readouterr()
    assert main(["compare", *map(str, pipeline_pair), "--explain"]) == 1
    out = capsys.readouterr().out
    assert "baseline : PASS" in out and "candidate: FAIL" in out
    assert "no findings" in out and "first finding: t=" in out and "| " in out


def test_textlog_pair_resolves_log_text(textlog_pair, capsys):
    code, doc = _json(capsys, *textlog_pair, "--explain")
    assert code == 1
    delta = next(d for d in doc["deltas"] if d["contract_id"] == "demo.request_answered")
    lines = [e["raw_line"] for e in delta["explanation"]["candidate"]["first_finding"]["evidence"]]
    assert lines and all(lines) and any("1003" in line for line in lines)


def test_identical_bundles_explain_nothing(pipeline_pair, capsys):
    code, doc = _json(capsys, pipeline_pair[0], pipeline_pair[0], "--explain")
    assert code == 0
    assert all("explanation" not in d for d in doc["deltas"])
    capsys.readouterr()
    main(["compare", str(pipeline_pair[0]), str(pipeline_pair[0]), "--explain"])
    assert "first finding" not in capsys.readouterr().out


def test_contract_missing_on_one_side(pipeline_pair, tmp_path):
    """A contract only one bundle has is explained for that side and ``None`` for the other."""
    comparison = compare_bundles(*pipeline_pair)
    comparison.deltas[0].baseline = None
    comparison.deltas[0].change = "added"
    explain_comparison(comparison, *pipeline_pair)
    assert comparison.deltas[0].explanation["baseline"] is None
    assert comparison.deltas[0].explanation["candidate"] is not None


def test_unreadable_bundle_is_a_config_error(pipeline_pair, tmp_path, capsys):
    capsys.readouterr()
    assert main(["compare", str(pipeline_pair[0]), str(tmp_path / "nope"), "--explain"]) == 4
