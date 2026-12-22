"""``crosslayer contracts unused``: contracts that had nothing to check in a bundle."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from crosslayer.cli import main
from crosslayer.core.contracts.loader import load_contracts_file
from crosslayer.core.contracts.usage import contract_usage
from tests.conftest import ev

ROOT = Path(__file__).resolve().parents[1]
PIPELINE_CONTRACTS = ROOT / "crosslayer" / "integrations" / "sensor_pipeline" / "contracts.yaml"

GHOST = """\
schema_version: 1
contracts:
  - id: demo.ghost_events
    title: Ghost events never exceed one
    owner: ghost-team
    source: sensor_rx
    destination: proc
    rule:
      kind: count
      select: {event_type: ghost.event}
      max: 1
  - id: demo.ghost_reply
    title: Every ghost request is answered
    owner: ghost-team
    source: sensor_rx
    destination: proc
    rule:
      kind: response
      trigger: {event_type: ghost.request}
      response: [{event_type: packet.processed}]
      within_ms: 5
"""


@pytest.fixture(scope="module")
def bundle(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("unused") / "runs"
    main(["run", str(ROOT / "experiments" / "reference" / "baseline.yaml"), "--out", str(out), "--quiet"])
    [path] = [p for p in out.iterdir() if p.is_dir()]
    return path


def test_exercised_contracts_exit_zero(bundle, capsys):
    capsys.readouterr()
    assert main(["contracts", "unused", str(bundle), str(PIPELINE_CONTRACTS)]) == 0
    assert "all 9 contracts had something to check" in capsys.readouterr().out


def test_unseen_event_type_is_listed(bundle, tmp_path, capsys):
    ghost = tmp_path / "ghost.yaml"
    ghost.write_text(GHOST, encoding="utf-8")
    capsys.readouterr()
    assert main(["contracts", "unused", str(bundle), str(ghost), str(PIPELINE_CONTRACTS)]) == 1
    out = capsys.readouterr().out
    assert "2 of 11 contracts had nothing to check" in out
    assert f"demo.ghost_events  owner ghost-team  {ghost}:3" in out
    assert "demo.ghost_reply" in out and "pipeline.rx_accounted" not in out


def test_json_lists_counts_per_selector(bundle, tmp_path, capsys):
    ghost = tmp_path / "ghost.yaml"
    ghost.write_text(GHOST, encoding="utf-8")
    capsys.readouterr()
    assert main(["contracts", "unused", str(bundle), str(ghost), str(PIPELINE_CONTRACTS), "--json"]) == 1
    doc = json.loads(capsys.readouterr().out)
    assert doc["checked"] == 11 and [u["id"] for u in doc["unused"]] == ["demo.ghost_events", "demo.ghost_reply"]
    assert doc["unused"][1]["selected"]["trigger"] == 0 and doc["unused"][1]["selected"]["response[0]"] > 0
    assert doc["unused"][1]["total"] > 0  # unused although a response selector matched: no trigger, nothing to answer
    by_id = {c["id"]: c for c in doc["contracts"]}
    assert by_id["pipeline.rx_accounted"]["unused"] is False and by_id["pipeline.rx_accounted"]["total"] > 0


def test_missing_bundle_exits_4(tmp_path, capsys):
    assert main(["contracts", "unused", str(tmp_path / "nope"), str(PIPELINE_CONTRACTS)]) == 4
    assert "not a run bundle" in capsys.readouterr().err


def test_malformed_contract_file_exits_4(bundle, tmp_path, capsys):
    bad = tmp_path / "bad.yaml"
    bad.write_text("schema_version: 1\ncontracts: [{id: x}]\n", encoding="utf-8")
    assert main(["contracts", "unused", str(bundle), str(bad)]) == 4
    assert str(bad) in capsys.readouterr().err


def test_corrupt_events_file_exits_4(bundle, tmp_path, capsys):
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "manifest.json").write_text((bundle / "manifest.json").read_text(encoding="utf-8"), encoding="utf-8")
    (broken / "normalized_events.jsonl").write_text("{not json\n", encoding="utf-8")
    assert main(["contracts", "unused", str(broken), str(PIPELINE_CONTRACTS)]) == 4
    assert "unreadable events" in capsys.readouterr().err


def test_a_never_happens_contract_is_used_once_its_evidence_is_present(tmp_path):
    doc = GHOST.split("  - id: demo.ghost_reply")[0].replace("    rule:\n", "    evidence: [{event_type: heartbeat}]\n    rule:\n")
    path = tmp_path / "ghost.yaml"
    path.write_text(doc, encoding="utf-8")
    contracts = load_contracts_file(path)
    assert [contract_usage(contracts, events)[0].unused for events in ([ev("heartbeat", 1)], [ev("other", 1)])] == [False, True]


def test_contract_usage_counts_each_selector():
    [contract] = load_contracts_file(PIPELINE_CONTRACTS)[:1]
    events = [ev("packet.rx", 1), ev("packet.rx", 2)]
    [usage] = contract_usage([contract], events)
    assert usage.total == sum(usage.selected.values()) and set(usage.selected) == set(contract.rule.selectors())
    [empty] = contract_usage([contract], [])
    assert empty.unused and empty.total == 0
