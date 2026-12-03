"""``crosslayer show --contract``: one contract's result with evidence resolved to raw lines."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from crosslayer.cli import main
from crosslayer.core.artifacts.contract_detail import contract_detail

ROOT = Path(__file__).resolve().parents[1] / "experiments"


def _run(tmp_path: Path, experiment: Path) -> Path:
    out = tmp_path / experiment.stem
    main(["run", str(experiment), "--out", str(out), "--quiet"])
    [bundle] = [p for p in out.iterdir() if p.is_dir()]
    return bundle


@pytest.fixture()
def drop_bundle(tmp_path: Path) -> Path:
    return _run(tmp_path, ROOT / "reference" / "fault_silent_drop.yaml")


@pytest.fixture()
def textlog_bundle(tmp_path: Path) -> Path:
    return _run(tmp_path, ROOT / "textlog" / "slow_reply.yaml")


def test_failing_contract_text(drop_bundle, capsys):
    capsys.readouterr()
    assert main(["show", str(drop_bundle), "--contract", "pipeline.rx_accounted", "--limit", "2"]) == 0
    out = capsys.readouterr().out
    assert "contract  pipeline.rx_accounted" in out and "verdict   FAIL" in out
    assert "severity  critical" in out and "owner firmware-rx" in out and "boundary sensor_rx -> proc" in out
    assert "findings (2 of" in out and "more (raise --limit)" in out
    # the evidence's raw line is printed under its reference
    assert "raw_artifacts/sim.log#L" in out and "| " in out


def test_json_resolves_raw_lines(drop_bundle, capsys):
    capsys.readouterr()
    assert main(["show", str(drop_bundle), "--contract", "pipeline.rx_accounted", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["verdict"] == "fail" and doc["finding_count"] >= len(doc["findings"]) >= 1
    ev = doc["findings"][0]["evidence"][0]
    ref = ev["raw_artifact_ref"]
    path, line = ref.split("#L")
    expected = (drop_bundle / path).read_text(encoding="utf-8").splitlines()[int(line) - 1]
    assert ev["raw_line"] == expected and expected


def test_limit_zero_lists_no_findings(drop_bundle):
    detail = contract_detail(drop_bundle, "pipeline.rx_accounted", limit=0)
    assert detail["findings"] == [] and detail["finding_count"] > 0


def test_passing_contract_has_no_findings(drop_bundle, capsys):
    capsys.readouterr()
    assert main(["show", str(drop_bundle), "--contract", "host.clean_exit"]) == 0
    out = capsys.readouterr().out
    assert "verdict   PASS" in out and "findings" not in out


def test_textlog_bundle_resolves_raw_text(textlog_bundle, capsys):
    capsys.readouterr()
    assert main(["show", str(textlog_bundle), "--contract", "demo.request_answered", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["verdict"] == "fail"
    lines = [e["raw_line"] for f in doc["findings"] for e in f["evidence"]]
    assert lines and all(lines)
    assert any("1003" in line for line in lines)


def test_unknown_contract_lists_ids(drop_bundle, capsys):
    capsys.readouterr()
    assert main(["show", str(drop_bundle), "--contract", "nope.missing"]) == 4
    err = capsys.readouterr().err
    assert "nope.missing" in err and "pipeline.rx_accounted" in err and "host.clean_exit" in err


def test_unreadable_raw_artifact_falls_back_to_attributes(drop_bundle):
    (drop_bundle / "raw_artifacts" / "sim.log").unlink()
    detail = contract_detail(drop_bundle, "pipeline.rx_accounted", limit=1)
    ev = detail["findings"][0]["evidence"][0]
    assert ev["raw_line"] is None and "attributes" in ev


def test_show_contract_changes_nothing(drop_bundle, capsys):
    before = {p.name: p.read_bytes() for p in drop_bundle.iterdir() if p.is_file()}
    main(["show", str(drop_bundle), "--contract", "pipeline.rx_accounted"])
    assert {p.name: p.read_bytes() for p in drop_bundle.iterdir() if p.is_file()} == before
