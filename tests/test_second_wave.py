"""Commands on recorded evidence: shrink a failure, judge old runs again, trace requirements, draft a log profile."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from crosslayer.cli import main
from crosslayer.core.contracts.evaluator import evaluate_contract
from crosslayer.core.contracts.loader import load_contracts_file
from crosslayer.core.contracts.shrink import shrink
from crosslayer.core.errors import ConfigError
from crosslayer.core.telemetry.store import read_events_jsonl
from crosslayer.core.verdict import Verdict
from crosslayer.integrations.textlog.draft import draft
from crosslayer.integrations.textlog.profile import load_profile, timestamp_parser

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT / "crosslayer" / "integrations" / "sensor_pipeline" / "contracts.yaml"
LOGS = ROOT / "experiments" / "textlog" / "logs"
NAMES = ("baseline", "fault_silent_drop", "fault_reorder")


@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("runs")
    for name in NAMES:
        main(["run", str(ROOT / "experiments" / "reference" / f"{name}.yaml"), "--out", str(out)])
    return out


def _bundle(runs: Path, word: str) -> Path:
    return next(b for b in runs.iterdir() if word in json.loads((b / "manifest.json").read_text(encoding="utf-8"))["experiment"]["name"])


def _contracts(path: Path, change=lambda contract: None) -> Path:
    doc = yaml.safe_load(CONTRACTS.read_text(encoding="utf-8"))
    for contract in doc["contracts"]:
        change(contract)
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")
    return path


def _json(capsys) -> dict:
    return json.loads(capsys.readouterr().out)


# -- shrink ------------------------------------------------------------------------------


def test_a_failure_shrinks_to_a_contract_test_that_still_fails(runs, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    capsys.readouterr()
    assert main(["shrink", str(_bundle(runs, "silent")), "pipeline.rx_accounted", "--json"]) == 0
    found = _json(capsys)
    assert found["events_before"] > 500 and found["events_after"] <= 5 and found["minimal"] and not found["absence"]
    (tmp_path / "t.yaml").write_text(yaml.safe_dump({"schema_version": 1, "adapter": "sensor_pipeline", "cases": [
        {"name": "shrunk", "contract": "pipeline.rx_accounted", "expect": "fail", "expect_violations": 1, "trace": found["trace"]}]}), encoding="utf-8")
    assert main(["test-contracts", "t.yaml"]) == 0


def test_what_is_left_is_minimal_and_shows_the_same_violation(runs):
    bundle = _bundle(runs, "reorder")
    events = read_events_jsonl(bundle / "normalized_events.jsonl")
    contract = next(c for c in load_contracts_file(CONTRACTS) if c.id == "pipeline.processing_order")
    first = evaluate_contract(contract, events).findings[0].evidence
    kept = shrink(contract, events).events
    assert evaluate_contract(contract, kept).findings[0].evidence == first
    for i in range(len(kept)):
        less = evaluate_contract(contract, kept[:i] + kept[i + 1:])
        assert less.verdict is not Verdict.FAIL or first not in [f.evidence for f in less.findings]


def test_a_contract_that_passed_cannot_be_shrunk(runs, capsys):
    assert main(["shrink", str(_bundle(runs, "baseline")), "pipeline.rx_accounted"]) == 4
    assert main(["shrink", str(_bundle(runs, "baseline")), "no.such"]) == 4
    assert "nothing to shrink" in (err := capsys.readouterr().err) and "no such contract" in err


# -- rejudge -----------------------------------------------------------------------------


def test_the_same_contracts_give_the_same_verdicts(runs, capsys):
    capsys.readouterr()
    assert main(["rejudge", str(runs), "--contracts", str(CONTRACTS), "--json"]) == 0
    assert (doc := _json(capsys))["runs"] == 3 and doc["changed"] == [] and len(doc["verdicts"]) == 3 * len(load_contracts_file(CONTRACTS))


def test_a_tighter_contract_shows_the_runs_it_would_have_failed(runs, tmp_path, capsys):
    before = {p: p.read_bytes() for p in runs.rglob("*") if p.is_file()}
    tight = _contracts(tmp_path / "c.yaml", lambda c: c["rule"].update(value=1) if c["id"] == "pipeline.latency_p99" else None)
    capsys.readouterr()
    assert main(["rejudge", str(runs), "--contracts", str(tight), "--json"]) == 1
    changed = _json(capsys)["changed"]
    assert len(changed) == 3 and {(r["contract"], r["before"], r["after"]) for r in changed} == {("pipeline.latency_p99", "pass", "fail")}
    assert {p: p.read_bytes() for p in runs.rglob("*") if p.is_file()} == before


def test_a_new_contract_is_judged_only_where_it_belongs(runs, tmp_path, capsys):
    doc = {"schema_version": 1, "contracts": [{"id": "new.no_boot", "title": "t", "owner": "o", "source": "sys", "destination": "proc",
                                               "rule": {"kind": "count", "select": {"event_type": "system.boot"}, "max": 0}}]}
    (tmp_path / "new.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
    assert main(["rejudge", str(runs), "--contracts", str(tmp_path / "new.yaml")]) == 4
    assert "--all" in capsys.readouterr().err
    assert main(["rejudge", str(runs), "--contracts", str(tmp_path / "new.yaml"), "--all"]) == 1
    assert "NEW -> FAIL" in capsys.readouterr().out


def test_a_changed_bundle_is_reported_and_not_judged(runs, tmp_path, capsys):
    shutil.copytree(_bundle(runs, "baseline"), tmp_path / "b")
    with (tmp_path / "b" / "normalized_events.jsonl").open("a", encoding="utf-8") as out:
        out.write("\n")
    capsys.readouterr()
    assert main(["rejudge", str(tmp_path / "b"), "--contracts", str(CONTRACTS)]) == 3
    assert "does not match its manifest" in capsys.readouterr().out


# -- requirements ------------------------------------------------------------------------


def _requirements(tmp_path: Path, *ids: str) -> str:
    path = tmp_path / "req.yaml"
    path.write_text(yaml.safe_dump({"schema_version": 1, "requirements": [{"id": i, "title": f"Title | {i}"} for i in ids]}), encoding="utf-8")
    return str(path)


def _tagged(tmp_path: Path, tags: dict[str, str], change=lambda c: None) -> str:
    def edit(contract):
        change(contract)
        if contract["id"] in tags:
            contract["tags"] = [f"req:{tags[contract['id']]}"]
    return str(_contracts(tmp_path / "tagged.yaml", edit))


def test_every_status_has_its_reason(runs, tmp_path, capsys):
    contracts = _tagged(tmp_path, {"pipeline.rx_accounted": "R1"})
    args = ["requirements", _requirements(tmp_path, "R1", "R2"), "--contracts", contracts]
    capsys.readouterr()
    assert main([*args, "--runs", str(runs), "--json"]) == 1
    one, two = _json(capsys)["requirements"]
    assert (one["status"], two["status"]) == ("verified", "uncovered")
    assert one["contracts"][0]["caught"] == ["sensor-pipeline-silent-drop"]
    args[1] = _requirements(tmp_path, "R1")
    assert main([*args, "--runs", str(runs), "--markdown"]) == 0
    assert "| R1: Title \\| R1 | verified |" in capsys.readouterr().out
    assert main(args) == 2  # nothing was run


def test_a_result_of_an_older_contract_proves_nothing(runs, tmp_path, capsys):
    contracts = _tagged(tmp_path, {"pipeline.latency_p99": "R1"}, lambda c: c["rule"].update(value=2999) if c["id"] == "pipeline.latency_p99" else None)
    capsys.readouterr()
    assert main(["requirements", _requirements(tmp_path, "R1"), "--contracts", contracts, "--runs", str(runs), "--json"]) == 2
    assert _json(capsys)["outdated_results"] == 3


def test_a_failure_without_an_injected_fault_fails_the_requirement(runs, tmp_path, capsys):
    source = yaml.safe_load((ROOT / "experiments" / "reference" / "baseline.yaml").read_text(encoding="utf-8"))
    strict = _contracts(tmp_path / "strict.yaml", lambda c: c["rule"].update(value=1) if c["id"] == "pipeline.latency_p99" else None)
    doc = yaml.safe_load(strict.read_text(encoding="utf-8"))
    doc["contracts"] = [{**c, "id": "strict.latency", "tags": ["req:R1"]} for c in doc["contracts"] if c["id"] == "pipeline.latency_p99"]
    strict.write_text(yaml.safe_dump(doc), encoding="utf-8")
    (tmp_path / "x.yaml").write_text(yaml.safe_dump({**source, "contracts": ["strict.yaml"]}), encoding="utf-8")
    assert main(["run", str(tmp_path / "x.yaml"), "--out", str(tmp_path / "runs")]) == 1
    capsys.readouterr()
    assert main(["requirements", _requirements(tmp_path, "R1"), "--contracts", str(strict), "--runs", str(tmp_path / "runs")]) == 1
    assert capsys.readouterr().out.startswith("FAILING")


def test_a_tag_for_an_unknown_requirement_is_a_mistake(tmp_path, capsys):
    assert main(["requirements", _requirements(tmp_path, "R1"), "--contracts", _tagged(tmp_path, {"pipeline.rx_accounted": "R9"})]) == 4
    assert "'req:R9' names no requirement" in capsys.readouterr().err


# -- new profile -------------------------------------------------------------------------


@pytest.mark.parametrize("log, written, offset, year", [("client.log", "synthetic_client", "+00:00", None), ("server.log", "synthetic_server", "+01:00", 2026)])
def test_a_draft_reads_what_the_hand_written_profile_reads(tmp_path, log, written, offset, year):
    lines = (LOGS / log).read_text(encoding="utf-8").splitlines()
    (tmp_path / "d.yaml").write_text(draft("d", lines, log).text, encoding="utf-8")
    ours, theirs = load_profile(str(tmp_path / "d.yaml"), tmp_path), load_profile(written)

    def read(profile):
        parser = timestamp_parser(profile, None if profile.timestamp.has_zone else offset, year, "x")
        found = [m for m in map(profile.match, lines) if m is not None]
        return [(parser.parse(m.timestamp_text), dict(m.correlation)) for m in found if not isinstance(m, str)]

    def ids(rows):
        return [(t, sorted(str(v) for v in c.values())) for t, c in rows]

    assert ids(read(ours)) == ids(read(theirs)) and len(read(ours)) >= 10


def test_lines_full_of_regex_characters_still_match(tmp_path):
    lines = [f"2026-01-02 03:04:05,{i:03d} [WARN] (a|b)* {{x}} $1 ^ path=C:\\tmp\\{i} name=\"Ann O'Neil {i}\" took: 1.{i} 50% é" for i in range(5)]
    found = draft("odd-log", lines, "odd.log")
    (tmp_path / "d.yaml").write_text(found.text, encoding="utf-8")
    profile = load_profile(str(tmp_path / "d.yaml"), tmp_path)
    assert (found.matched, found.rules, found.needs) == (5, 1, ("utc_offset",))
    assert all(profile.match(line) is not None and not isinstance(profile.match(line), str) for line in lines)
    assert str(profile.rules[0].severity) == "warning"


def test_the_command_says_what_it_could_not_do(tmp_path, capsys):
    args = ["new", "profile", "server", "--dir", str(tmp_path)]
    assert main([*args, "--from", str(LOGS / "server.log")]) == 0
    out = capsys.readouterr().out
    assert "4 rule(s) match 12 of 14 lines" in out and "utc_offset or year" in out
    assert main([*args, "--from", str(LOGS / "server.log")]) == 4  # never overwrites
    assert main(args) == 4
    (tmp_path / "no.log").write_text("hello\nworld\n", encoding="utf-8")
    assert main(["new", "profile", "x", "--dir", str(tmp_path), "--from", str(tmp_path / "no.log")]) == 4
    with pytest.raises(ConfigError):
        draft("x", [], "empty.log")
