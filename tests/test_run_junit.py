"""``crosslayer run --junit PATH``: JUnit XML for a single run."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from crosslayer.cli import main
from crosslayer.core.artifacts.bundle import load_manifest

REF = Path(__file__).resolve().parents[1] / "experiments" / "reference"


def _bundle(out: Path) -> Path:
    return next(p.parent for p in out.rglob("manifest.json"))


def test_passing_run_writes_one_case_per_contract(tmp_path):
    junit = tmp_path / "ci" / "junit.xml"
    assert main(["run", str(REF / "baseline.yaml"), "--out", str(tmp_path / "runs"), "--junit", str(junit)]) == 0
    root = ET.parse(junit).getroot()
    manifest = load_manifest(_bundle(tmp_path / "runs"))
    cases = root.findall("testcase")
    assert root.get("name") == manifest["experiment"]["name"]
    assert len(cases) == manifest["contracts"]["pass"] > 0
    assert root.get("failures") == "0" and root.get("errors") == "0"
    assert junit.read_text() == (_bundle(tmp_path / "runs") / "junit.xml").read_text()


def test_failing_run_has_failure_with_first_violation_and_same_exit_code(tmp_path):
    junit = tmp_path / "junit.xml"
    args = ["run", str(REF / "fault_reorder.yaml"), "--out", str(tmp_path / "runs")]
    assert main([*args, "--junit", str(junit)]) == 1
    root = ET.parse(junit).getroot()
    failures = root.findall("testcase/failure")
    assert failures and int(root.get("failures")) == len(failures)
    assert failures[0].text and failures[0].get("message", "").startswith("FAIL")
    assert main(args) == 1  # the flag does not change the exit code


def test_json_mode_still_writes_the_file(tmp_path, capsys):
    junit = tmp_path / "junit.xml"
    assert main(["run", str(REF / "baseline.yaml"), "--out", str(tmp_path / "runs"), "--json",
                 "--junit", str(junit)]) == 0
    assert capsys.readouterr().out.lstrip().startswith("{")
    assert ET.parse(junit).getroot().tag == "testsuite"


def test_unwritable_path_is_a_config_error_before_the_run(tmp_path, capsys):
    assert main(["run", str(REF / "baseline.yaml"), "--out", str(tmp_path / "runs"),
                 "--junit", str(tmp_path)]) == 4
    assert "--junit" in capsys.readouterr().err
    assert not (tmp_path / "runs").exists()


@pytest.mark.parametrize("flag", ["--dry-run", "--watch"])
def test_dry_run_and_watch_reject_junit(tmp_path, capsys, flag):
    junit = tmp_path / "junit.xml"
    assert main(["run", str(REF / "baseline.yaml"), "--out", str(tmp_path / "runs"), flag,
                 "--junit", str(junit)]) == 4
    assert "--junit" in capsys.readouterr().err
    assert not (tmp_path / "runs").exists()
