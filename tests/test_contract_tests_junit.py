"""``crosslayer test-contracts --junit``: one JUnit test case per contract test."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

from crosslayer.cli import EXIT_CONFIG_ERROR, main

ROOT = Path(__file__).resolve().parents[1]
PIPELINE_TESTS = ROOT / "crosslayer" / "integrations" / "sensor_pipeline" / "contract_tests.yaml"

CONTRACTS = """\
schema_version: 1
contracts:
  - id: demo.few_ghosts
    title: Ghost events never exceed one
    owner: ghost-team
    severity: critical
    source: sensor_rx
    destination: proc
    rule:
      kind: count
      select: {event_type: ghost.event}
      max: 1
"""

CASES = """\
schema_version: 1
adapter: sensor_pipeline
contracts: [contracts.yaml]
cases:
  - name: one ghost is fine
    contract: demo.few_ghosts
    expect: pass
    events:
      - {t_us: 0, type: ghost.event, subsystem: sensor_rx}
  - name: three ghosts violate
    contract: demo.few_ghosts
    expect: fail
    events:
      - {t_us: 0, type: ghost.event, subsystem: sensor_rx}
      - {t_us: 1, type: ghost.event, subsystem: sensor_rx}
      - {t_us: 2, type: ghost.event, subsystem: sensor_rx}
"""


def _write(tmp_path: Path, cases: str = CASES) -> Path:
    (tmp_path / "contracts.yaml").write_text(CONTRACTS, encoding="utf-8")
    path = tmp_path / "contract_tests.yaml"
    path.write_text(cases, encoding="utf-8")
    return path


def test_all_passing_file_has_no_failures(tmp_path, capsys):
    path = _write(tmp_path)
    out = tmp_path / "reports" / "ct.xml"
    assert main(["test-contracts", str(path), "--junit", str(out)]) == 0
    root = ET.parse(out).getroot()
    assert root.tag == "testsuites"
    assert (root.get("tests"), root.get("failures")) == ("2", "0")
    names = [c.get("name") for c in root.iter("testcase")]
    assert names == ["demo.few_ghosts::one ghost is fine", "demo.few_ghosts::three ghosts violate"]
    assert not list(root.iter("failure"))
    case = next(root.iter("testcase"))
    assert case.get("classname") == "crosslayer.ghost-team"
    props = {p.get("name"): p.get("value") for p in case.iter("property")}
    assert props == {"owner": "ghost-team", "severity": "critical"}


def test_known_bad_case_that_passes_is_a_failure_with_expected_and_actual(tmp_path):
    # The "known-bad" case has only one ghost, so the contract passes where FAIL was expected.
    cases = CASES.replace(
        "      - {t_us: 1, type: ghost.event, subsystem: sensor_rx}\n"
        "      - {t_us: 2, type: ghost.event, subsystem: sensor_rx}\n", "")
    path = _write(tmp_path, cases)
    out = tmp_path / "ct.xml"
    assert main(["test-contracts", str(path), "--junit", str(out)]) == 1
    root = ET.parse(out).getroot()
    assert (root.get("tests"), root.get("failures")) == ("2", "1")
    [failure] = list(root.iter("failure"))
    assert failure.get("message") == "expected FAIL, got PASS"
    assert "expected FAIL, got PASS" in (failure.text or "")
    parent = next(c for c in root.iter("testcase") if c.find("failure") is not None)
    assert parent.get("name") == "demo.few_ghosts::three ghosts violate"


def test_junit_combines_with_json(tmp_path, capsys):
    path = _write(tmp_path)
    out = tmp_path / "ct.xml"
    capsys.readouterr()
    assert main(["test-contracts", str(path), "--json", "--junit", str(out)]) == 0
    doc = json.loads(capsys.readouterr().out)  # stdout is still one clean JSON document
    assert doc["passed"] is True
    assert out.is_file()


def test_one_suite_per_file(tmp_path):
    path = _write(tmp_path)
    out = tmp_path / "ct.xml"
    assert main(["test-contracts", str(path), str(PIPELINE_TESTS), "--junit", str(out)]) == 0
    root = ET.parse(out).getroot()
    suites = root.findall("testsuite")
    assert [s.get("name") for s in suites] == [str(path), str(PIPELINE_TESTS)]
    assert sum(int(s.get("tests")) for s in suites) == int(root.get("tests"))


def test_directory_target_is_a_config_error_before_tests_run(tmp_path, capsys):
    path = _write(tmp_path)
    assert main(["test-contracts", str(path), "--junit", str(tmp_path)]) == EXIT_CONFIG_ERROR
    err = capsys.readouterr().err
    assert "--junit:" in err and "is a directory" in err
