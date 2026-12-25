from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from crosslayer.cli import main

EXPERIMENTS = Path(__file__).resolve().parents[1] / "experiments" / "reference"


def _bundle(out: Path) -> Path:
    [bundle] = [p for p in out.iterdir() if p.is_dir()]
    return bundle


def test_run_exit_codes(tmp_path, capsys):
    assert main(["run", str(EXPERIMENTS / "baseline.yaml"), "--out", str(tmp_path / "a"), "--quiet"]) == 0
    assert main(["run", str(EXPERIMENTS / "fault_silent_drop.yaml"), "--out", str(tmp_path / "b")]) == 1
    out = capsys.readouterr().out
    assert "verdict   FAIL" in out and "pipeline.rx_accounted" in out


def test_compare_and_verify(tmp_path, capsys):
    main(["run", str(EXPERIMENTS / "baseline.yaml"), "--out", str(tmp_path / "a"), "--quiet"])
    main(["run", str(EXPERIMENTS / "fault_corrupt_checksum.yaml"), "--out", str(tmp_path / "b"), "--quiet"])
    a, b = _bundle(tmp_path / "a"), _bundle(tmp_path / "b")
    assert main(["compare", str(a), str(a)]) == 0
    assert main(["compare", str(a), str(b)]) == 1
    assert main(["verify", str(b)]) == 0
    assert "1 regression(s)" in capsys.readouterr().out


def test_replay_matches_original(tmp_path, capsys):
    main(["run", str(EXPERIMENTS / "baseline.yaml"), "--out", str(tmp_path / "a"), "--quiet"])
    original = _bundle(tmp_path / "a")
    capsys.readouterr()
    assert main(["replay", str(original), "--out", str(tmp_path / "r")]) == 0
    out = capsys.readouterr().out
    assert "config hash        match" in out and "event fingerprint  match" in out
    assert main(["verify", str(_bundle(tmp_path / "r"))]) == 0


def test_replay_reports_changed_fingerprint(tmp_path, capsys):
    import json

    main(["run", str(EXPERIMENTS / "baseline.yaml"), "--out", str(tmp_path / "a"), "--quiet"])
    original = _bundle(tmp_path / "a")
    manifest = original / "manifest.json"
    doc = json.loads(manifest.read_text(encoding="utf-8"))
    doc["events"]["fingerprint"] = "0" * 64
    manifest.write_text(json.dumps(doc), encoding="utf-8")
    capsys.readouterr()
    assert main(["replay", str(original), "--out", str(tmp_path / "r")]) == 1
    assert "event fingerprint  DIFFERENT" in capsys.readouterr().out


def test_replay_json(tmp_path, capsys):
    import json

    main(["run", str(EXPERIMENTS / "baseline.yaml"), "--out", str(tmp_path / "a"), "--quiet"])
    original = _bundle(tmp_path / "a")
    capsys.readouterr()
    assert main(["replay", str(original), "--out", str(tmp_path / "r"), "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["config_hash_match"] is True and doc["fingerprint_match"] is True
    assert doc["original"]["verdict"] == doc["replay"]["verdict"]


def test_replay_rejects_non_bundle(tmp_path, capsys):
    assert main(["replay", str(tmp_path)]) == 4


def _replay_runs(tmp_path):
    runs = tmp_path / "runs"
    main(["run", str(EXPERIMENTS / "baseline.yaml"), "--out", str(runs), "--quiet"])
    main(["run", str(EXPERIMENTS / "fault_silent_drop.yaml"), "--out", str(runs), "--quiet"])
    return runs


def test_replay_all_matching_bundles(tmp_path, capsys):
    runs = _replay_runs(tmp_path)
    capsys.readouterr()
    assert main(["replay", str(runs), "--all"]) == 0
    out = capsys.readouterr().out
    assert "2 bundle(s) replayed, 0 differ" in out
    assert out.count("config hash match, fingerprint match") == 2
    # Replays land in runs/replays, and a second pass does not replay them again.
    assert main(["replay", str(runs), "--all", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["total"] == 2


def test_replay_all_flags_an_edited_configuration(tmp_path, capsys):
    runs = _replay_runs(tmp_path)
    victim = sorted(p for p in runs.iterdir() if p.is_dir())[0]
    config = victim / "configuration.yaml"
    text = config.read_text(encoding="utf-8")
    edited = re.sub(r"^seed: \d+", "seed: 4321", text, count=1, flags=re.M)
    assert edited != text
    config.write_text(edited, encoding="utf-8")
    capsys.readouterr()
    assert main(["replay", str(runs), "--all", "--json"]) == 1
    doc = json.loads(capsys.readouterr().out)
    assert doc["total"] == 2 and doc["differ"] == 1
    bad = [b for b in doc["bundles"] if not b["ok"]]
    assert [Path(b["bundle"]).name for b in bad] == [victim.name]


def test_replay_all_reports_a_bundle_without_configuration(tmp_path, capsys):
    runs = _replay_runs(tmp_path)
    victim = sorted(p for p in runs.iterdir() if p.is_dir())[0]
    (victim / "configuration.yaml").unlink()
    capsys.readouterr()
    assert main(["replay", str(runs), "--all"]) == 1
    out = capsys.readouterr().out
    assert "ERROR" in out and "no configuration.yaml" in out and "2 bundle(s) replayed, 1 differ" in out


def test_replay_all_empty_directory_exits_4(tmp_path, capsys):
    (tmp_path / "empty").mkdir()
    assert main(["replay", str(tmp_path / "empty"), "--all"]) == 4
    assert main(["replay", str(tmp_path / "missing"), "--all"]) == 4


def test_config_error_exit_code(tmp_path, capsys):
    bad = tmp_path / "bad.yaml"
    bad.write_text("schema_version: 1\nname: x\nadapter: nope\nseed: 1\n", encoding="utf-8")
    assert main(["run", str(bad), "--out", str(tmp_path)]) == 4
    assert "unknown adapter" in capsys.readouterr().err


def test_check_validates_files(tmp_path, capsys):
    contracts = Path(__file__).resolve().parents[1] / "crosslayer" / "integrations" / "sensor_pipeline" / "contracts.yaml"
    assert main(["check", str(contracts), str(EXPERIMENTS / "baseline.yaml")]) == 0
    broken = tmp_path / "broken.yaml"
    broken.write_text("schema_version: 1\ncontracts:\n  - id: X\n", encoding="utf-8")
    assert main(["check", str(broken)]) == 4


def test_check_json_reports_each_file(tmp_path, capsys):
    import json as _json
    contracts = Path(__file__).resolve().parents[1] / "crosslayer" / "integrations" / "sensor_pipeline" / "contracts.yaml"
    assert main(["check", "--json", str(contracts), str(EXPERIMENTS / "baseline.yaml")]) == 0
    doc = _json.loads(capsys.readouterr().out)
    assert doc["ok"] is True
    assert [(f["kind"], f["ok"], f["error"]) for f in doc["files"]] == [("contracts", True, None), ("experiment", True, None)]
    assert doc["files"][0]["file"] == str(contracts)
    assert doc["files"][0]["detail"].endswith("contracts")


def test_check_json_names_offending_field_and_keeps_exit_code(tmp_path, capsys):
    import json as _json
    bad_contract = tmp_path / "broken.yaml"
    bad_contract.write_text("schema_version: 1\ncontracts:\n  - id: X\n", encoding="utf-8")
    bad_experiment = tmp_path / "exp.yaml"
    bad_experiment.write_text("schema_version: 1\nname: x\nadapter: sensor_pipeline\nseed: 1\nsede: 2\n", encoding="utf-8")
    missing = tmp_path / "missing.yaml"
    assert main(["check", "--json", str(bad_contract), str(bad_experiment), str(missing)]) == 4
    doc = _json.loads(capsys.readouterr().out)
    assert doc["ok"] is False
    assert [f["ok"] for f in doc["files"]] == [False, False, False]
    assert all(f["error"] and f["detail"] is None for f in doc["files"])
    assert doc["files"][0]["kind"] == "contracts" and "missing required keys" in doc["files"][0]["error"]
    assert doc["files"][1]["kind"] == "experiment" and "sede" in doc["files"][1]["error"]
    assert doc["files"][2]["kind"] is None


def test_adapters_lists_reference_adapter(capsys):
    assert main(["adapters"]) == 0
    assert "sensor_pipeline" in capsys.readouterr().out


def test_adapters_check_passes_for_reference_adapter(capsys):
    assert main(["adapters", "--check"]) == 0
    assert "conformance: ok" in capsys.readouterr().out


def test_adapters_check_fails_on_problems(monkeypatch, capsys):
    monkeypatch.setattr("crosslayer.cli.check_adapter_conformance", lambda adapter: ["bad thing"])
    assert main(["adapters", "--check"]) == 1
    assert "problem: bad thing" in capsys.readouterr().out
    assert main(["adapters"]) == 0


def test_adapters_check_fails_on_load_error(monkeypatch):
    def boom(name):
        raise RuntimeError("cannot load")

    monkeypatch.setattr("crosslayer.cli.load_adapter", boom)
    assert main(["adapters", "--check"]) == 1
    assert main(["adapters"]) == 0


def test_bad_inputs_exit_cleanly_with_code_4(tmp_path, capsys):
    broken = tmp_path / "broken.yaml"
    broken.write_text("schema_version: 1\ncontracts: [\n  - bad: [\n", encoding="utf-8")
    assert main(["check", str(broken)]) == 4
    assert main(["compare", str(tmp_path), str(tmp_path)]) == 4
    assert main(["verify", str(tmp_path)]) == 4
    assert "not a run bundle" in capsys.readouterr().err


def test_lint_exit_codes(tmp_path, capsys):
    assert main(["lint", str(EXPERIMENTS / "baseline.yaml"), "--strict"]) == 0
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        "schema_version: 1\ncontracts:\n  - {id: a.b, title: t, owner: o, source: proc, destination: proc,\n"
        "     rule: {kind: count, select: {event_type: packet.teleported}, min: 1}}\n",
        encoding="utf-8",
    )
    assert main(["lint", str(bad)]) == 0  # nothing to check without an adapter catalog
    assert main(["lint", str(bad), "--adapter", "sensor_pipeline"]) == 1
    assert "CL010" in capsys.readouterr().out


def test_test_contracts_command(capsys):
    path = Path(__file__).resolve().parents[1] / "crosslayer" / "integrations" / "sensor_pipeline" / "contract_tests.yaml"
    assert main(["test-contracts", str(path), "--require-coverage"]) == 0
    assert "coverage: 9/9" in capsys.readouterr().out


def test_schema_check(tmp_path, capsys):
    assert main(["schema", "--write", str(tmp_path)]) == 0
    capsys.readouterr()
    assert main(["schema", "--check", str(tmp_path)]) == 0
    assert "up to date" in capsys.readouterr().out
    (tmp_path / "contracts.schema.json").write_text("{}\n", encoding="utf-8")
    (tmp_path / "mutation.schema.json").unlink()
    assert main(["schema", "--check", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "differs: " in out and "contracts.schema.json" in out
    assert "missing: " in out and "mutation.schema.json" in out
    assert "experiment.schema.json" not in out
    assert main(["schema", "--check", str(tmp_path / "nope")]) == 1


def test_schema_command(tmp_path, capsys):
    import json

    assert main(["schema", "contracts"]) == 0
    assert json.loads(capsys.readouterr().out)["title"] == "CrossLayer contracts"
    assert main(["schema", "--write", str(tmp_path)]) == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "contract-tests.schema.json", "contracts.schema.json", "experiment.schema.json", "mutation.schema.json",
        "rv32i-core-profile.schema.json", "suite.schema.json", "waivers.schema.json"]


def test_suite_command_and_file_kinds(tmp_path, capsys):
    suite = EXPERIMENTS / "suite.yaml"
    assert main(["suite", str(suite), "--out", str(tmp_path)]) == 0
    assert "result    PASSED" in capsys.readouterr().out
    assert main(["check", str(suite), str(EXPERIMENTS / "baseline.yaml")]) == 0
    assert "suite, 6 experiments" in capsys.readouterr().out
    assert main(["lint", str(suite), "--strict"]) == 0


@pytest.mark.parametrize("value", ["0", "-2", "many"])
def test_suite_jobs_must_be_a_positive_integer_or_auto(value, capsys):
    with pytest.raises(SystemExit) as info:
        main(["suite", str(EXPERIMENTS / "suite.yaml"), "--jobs", value])
    assert info.value.code == 4
    assert "positive integer or 'auto'" in capsys.readouterr().err


def test_suite_runs_in_parallel_with_auto_jobs(tmp_path, capsys):
    assert main(["suite", str(EXPERIMENTS / "suite.yaml"), "--out", str(tmp_path), "-j", "auto"]) == 0
    assert "result    PASSED" in capsys.readouterr().out


def test_suite_only_runs_a_subset_and_reports_the_rest(tmp_path, capsys):
    suite = str(EXPERIMENTS / "suite.yaml")
    assert main(["suite", suite, "--out", str(tmp_path), "--only", "reorder", "--only", "silent_drop,reorder"]) == 0
    out = capsys.readouterr().out
    assert "MET      baseline" in out and "MET      reorder" in out
    assert out.count("SKIPPED") == 3 and "not selected" in out and "result    PASSED" in out


def test_suite_only_unknown_id_is_a_config_error(tmp_path, capsys):
    assert main(["suite", str(EXPERIMENTS / "suite.yaml"), "--out", str(tmp_path), "--only", "nope"]) == 4
    assert "unknown experiment 'nope' in only" in capsys.readouterr().err


def test_suite_only_rejects_an_empty_name(capsys):
    with pytest.raises(SystemExit) as info:
        main(["suite", str(EXPERIMENTS / "suite.yaml"), "--only", "baseline,"])
    assert info.value.code == 4


def test_diff_contracts_command(tmp_path, capsys):
    old = Path(__file__).resolve().parents[1] / "crosslayer" / "integrations" / "sensor_pipeline" / "contracts.yaml"
    text = old.read_text(encoding="utf-8")
    unbumped = tmp_path / "unbumped.yaml"
    unbumped.write_text(text.replace("within_ms: 5", "within_ms: 6"), encoding="utf-8")
    assert main(["diff-contracts", str(old), str(unbumped)]) == 1
    assert "without a version bump" in capsys.readouterr().out
    bumped = tmp_path / "bumped.yaml"
    bumped.write_text(text.replace("within_ms: 5", "within_ms: 6").replace(
        "  - id: pipeline.rx_accounted\n", "  - id: pipeline.rx_accounted\n    version: 2\n"), encoding="utf-8")
    assert main(["diff-contracts", str(old), str(bumped), "--markdown"]) == 0
    assert "## firmware-rx" in capsys.readouterr().out


def test_diff_contracts_json(tmp_path, capsys):
    import json

    old = Path(__file__).resolve().parents[1] / "crosslayer" / "integrations" / "sensor_pipeline" / "contracts.yaml"
    changed = tmp_path / "changed.yaml"
    changed.write_text(old.read_text(encoding="utf-8").replace("within_ms: 5", "within_ms: 6"), encoding="utf-8")
    assert main(["diff-contracts", str(old), str(changed), "--json"]) == 1
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is False and any(c["problem"] for c in doc["changes"])
    assert main(["diff-contracts", str(old), str(old), "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True, "loosened": [], "changes": []}


_LOOSE_BASE = """schema_version: 1
contracts:
  - id: a.latency
    title: t
    owner: team-a
    source: s
    destination: d
    version: {version}
    severity: {severity}
    rule: {{kind: response, trigger: {{event_type: x}}, response: {{event_type: y}}, within_ms: {within}}}
"""


def _write_contract(path, *, version=1, severity="major", within=5):
    path.write_text(_LOOSE_BASE.format(version=version, severity=severity, within=within), encoding="utf-8")
    return path


def test_fail_on_loosened_exits_one_and_lists_the_change(tmp_path, capsys):
    import json

    old = _write_contract(tmp_path / "old.yaml")
    new = _write_contract(tmp_path / "new.yaml", version=2, within=50)
    assert main(["diff-contracts", str(old), str(new)]) == 0  # versioned, so no problem without the flag
    capsys.readouterr()
    assert main(["diff-contracts", str(old), str(new), "--fail-on-loosened"]) == 1
    out = capsys.readouterr().out
    assert "within_ms widened from 5 to 50" in out and "1 contract(s) loosened" in out
    assert main(["diff-contracts", str(old), str(new), "--fail-on-loosened", "--json"]) == 1
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is False
    assert doc["loosened"] == [{"contract_id": "a.latency", "owner": "team-a",
                                "reasons": ["within_ms widened from 5 to 50"]}]
    # without the flag the JSON still lists it, and ok stays true
    assert main(["diff-contracts", str(old), str(new), "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is True and doc["loosened"][0]["contract_id"] == "a.latency"


def test_fail_on_loosened_passes_on_tightening_and_additions(tmp_path, capsys):
    old = _write_contract(tmp_path / "old.yaml")
    tighter = _write_contract(tmp_path / "new.yaml", version=2, severity="critical", within=2)
    tighter.write_text(tighter.read_text(encoding="utf-8")
                       + _LOOSE_BASE.split("contracts:\n")[1].format(version=1, severity="minor", within=9)
                       .replace("a.latency", "a.extra"), encoding="utf-8")
    assert main(["diff-contracts", str(old), str(tighter), "--fail-on-loosened"]) == 0
    assert "loosened" not in capsys.readouterr().out


def test_fail_on_loosened_catches_a_removed_contract(tmp_path, capsys):
    old = _write_contract(tmp_path / "old.yaml")
    empty = tmp_path / "new.yaml"
    empty.write_text("schema_version: 1\ncontracts: []\n", encoding="utf-8")
    assert main(["diff-contracts", str(old), str(empty)]) == 0
    assert main(["diff-contracts", str(old), str(empty), "--fail-on-loosened"]) == 1
    assert "removed" in capsys.readouterr().out


def test_version_flag(capsys):
    import pytest
    from importlib import metadata

    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"crosslayer {metadata.version('crosslayer')}"


def test_run_dry_run_writes_no_bundle(tmp_path, capsys):
    out = tmp_path / "runs"
    assert main(["run", str(EXPERIMENTS / "fault_silent_drop.yaml"), "--out", str(out), "--dry-run"]) == 0
    text = capsys.readouterr().out
    assert "mode       execute" in text and "faults     " in text and "pipeline.rx_accounted" in text
    assert not out.exists()


def test_run_dry_run_config_error(tmp_path, capsys):
    bad = tmp_path / "bad.yaml"
    bad.write_text("schema_version: 1\nname: x\nadapter: nope\nseed: 1\n", encoding="utf-8")
    assert main(["run", str(bad), "--out", str(tmp_path / "o"), "--dry-run"]) == 4
    assert not (tmp_path / "o").exists()


def _subcommand_names():
    import argparse

    from crosslayer.cli import build_parser

    [action] = [a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction)]
    return sorted(action.choices)


@pytest.mark.parametrize("name", _subcommand_names())
def test_subcommand_help_renders(name, capsys):
    with pytest.raises(SystemExit) as exc:
        main([name, "--help"])
    assert exc.value.code == 0
    assert name in capsys.readouterr().out


def test_lint_json_output(capsys):
    import json

    code = main(["lint", "experiments/reference/suite.yaml", "--strict", "--json"])
    doc = json.loads(capsys.readouterr().out)
    assert code == 0 and doc["passed"] is True
    assert doc["targets"] and all(isinstance(t["findings"], list) for t in doc["targets"])


def test_lint_fix_suggestions(tmp_path, capsys):
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        "schema_version: 1\ncontracts:\n  - {id: a.b, title: t, owner: o, source: proc, destination: proc,\n"
        "     rule: {kind: count, select: {event_type: packet.recieved}, min: 1}}\n",
        encoding="utf-8",
    )
    args = ["lint", str(bad), "--adapter", "sensor_pipeline"]
    assert main(args) == 1
    plain = capsys.readouterr().out
    assert "fix:" not in plain  # suggestions are opt-in

    before = bad.read_text(encoding="utf-8")
    assert main([*args, "--fix-suggestions"]) == 1
    assert "fix: change event_type 'packet.recieved' to 'packet.received'" in capsys.readouterr().out
    assert bad.read_text(encoding="utf-8") == before  # never edits files

    assert main([*args, "--json"]) == 1
    assert "suggestion" not in json.loads(capsys.readouterr().out)["targets"][0]["findings"][0]
    assert main([*args, "--json", "--fix-suggestions"]) == 1
    [finding] = json.loads(capsys.readouterr().out)["targets"][0]["findings"]
    assert finding["code"] == "CL010"
    assert finding["suggestion"] == "change event_type 'packet.recieved' to 'packet.received'"


_LEVELS_FILE = """schema_version: 1
contracts:
  - {id: a.err, title: t, owner: o, source: proc, destination: proc,
     rule: {kind: count, select: {event_type: packet.recieved}, min: 1}}
  - {id: a.warn, title: t, owner: o, severity: critical, on_fail: warn, source: proc, destination: proc,
     rule: {kind: count, select: {event_type: packet.received}, min: 1}}
  - {id: a.info, title: t, owner: o, source: proc, destination: proc,
     rule: {kind: threshold, select: {event_type: packet.processed}, attribute: pipeline.latency_us,
            aggregate: p99, op: "<=", value: 3000, min_samples: 5}}
"""


def _lint_codes(path, *flags, capsys):
    code = main(["lint", str(path), "--adapter", "sensor_pipeline", "--json", *flags])
    doc = json.loads(capsys.readouterr().out)
    return code, [f["code"] for f in doc["targets"][0]["findings"]], doc["passed"]


def test_lint_min_level_filters_findings(tmp_path, capsys):
    path = tmp_path / "levels.yaml"
    path.write_text(_LEVELS_FILE, encoding="utf-8")
    assert _lint_codes(path, capsys=capsys) == (1, ["CL010", "CL002", "CL005"], False)
    assert _lint_codes(path, "--min-level", "info", capsys=capsys)[1] == ["CL010", "CL002", "CL005"]
    assert _lint_codes(path, "--min-level", "warning", capsys=capsys)[1] == ["CL010", "CL002"]
    assert _lint_codes(path, "--min-level", "error", capsys=capsys)[1] == ["CL010"]
    main(["lint", str(path), "--adapter", "sensor_pipeline", "--min-level", "warning"])
    out = capsys.readouterr().out
    assert "CL002" in out and "CL005" not in out and "2 finding(s)" in out


def test_lint_min_level_error_ignores_warnings_for_strict(tmp_path, capsys):
    path = tmp_path / "warn.yaml"
    path.write_text(_LEVELS_FILE.replace("packet.recieved", "packet.received"), encoding="utf-8")
    assert _lint_codes(path, "--strict", capsys=capsys) == (1, ["CL002", "CL005"], False)
    assert _lint_codes(path, "--strict", "--min-level", "error", capsys=capsys) == (0, [], True)
    assert _lint_codes(path, "--strict", "--min-level", "warning", capsys=capsys) == (1, ["CL002"], False)


def test_lint_min_level_does_not_hide_errors_from_exit_code(tmp_path, capsys):
    path = tmp_path / "levels.yaml"
    path.write_text(_LEVELS_FILE, encoding="utf-8")
    assert _lint_codes(path, "--min-level", "error", capsys=capsys)[0] == 1


def test_lint_min_level_rejects_unknown_level(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["lint", "experiments/reference/baseline.yaml", "--min-level", "fatal"])
    assert exc.value.code == 4
    assert "unknown level 'fatal'; use one of error, warning, info" in capsys.readouterr().err


def test_test_contracts_json_output(capsys):
    import json

    path = "crosslayer/integrations/sensor_pipeline/contract_tests.yaml"
    code = main(["test-contracts", path, "--require-coverage", "--json"])
    doc = json.loads(capsys.readouterr().out)
    assert code == 0 and doc["passed"] is True and doc["failed_cases"] == 0
    f = doc["files"][0]
    assert f["coverage"]["covered"] == f["coverage"]["total"] and not f["coverage"]["uncovered"]
    assert {"contract_id", "name", "expect", "actual", "passed", "problems"} <= f["cases"][0].keys()


def test_show_summarizes_bundle_without_running(tmp_path, capsys):
    main(["run", str(EXPERIMENTS / "fault_silent_drop.yaml"), "--out", str(tmp_path / "a"), "--quiet"])
    bundle = _bundle(tmp_path / "a")
    before = sorted(p.name for p in bundle.iterdir())
    capsys.readouterr()
    assert main(["show", str(bundle), "--limit", "2"]) == 0
    out = capsys.readouterr().out
    assert "verdict   FAIL" in out and "pipeline.rx_accounted" in out
    assert "first violations (2 of" in out and "no response within" in out
    assert sorted(p.name for p in bundle.iterdir()) == before
    assert "first failure  pipeline." in out and "raw    raw_artifacts/" in out


def test_show_rejects_non_bundle(tmp_path):
    assert main(["show", str(tmp_path)]) == 4


def test_show_json(tmp_path, capsys):
    main(["run", str(EXPERIMENTS / "fault_silent_drop.yaml"), "--out", str(tmp_path / "a"), "--quiet"])
    bundle = _bundle(tmp_path / "a")
    capsys.readouterr()
    assert main(["show", str(bundle), "--limit", "2", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["verdict"] == "fail" and doc["violation_count"] >= 2
    assert len(doc["violations"]) == 2
    assert any(c["contract_id"] == "pipeline.rx_accounted" for c in doc["contracts"])
    assert doc["first_failure"]["contract_id"] and doc["first_failure"]["raw_line"]


def test_verify_json(tmp_path, capsys):
    main(["run", str(EXPERIMENTS / "fault_silent_drop.yaml"), "--out", str(tmp_path / "a"), "--quiet"])
    bundle = _bundle(tmp_path / "a")
    capsys.readouterr()
    assert main(["verify", str(bundle), "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"intact": True, "problems": []}
    (bundle / "violations.json").write_text("{}")
    assert main(["verify", str(bundle), "--json"]) == 1
    doc = json.loads(capsys.readouterr().out)
    assert doc["intact"] is False and any("violations.json" in p for p in doc["problems"])


# One table of the documented config-error exit code (4) for unreadable input.
_FILE_COMMANDS = ["run", "suite", "check", "test-contracts", "lint", "diff-contracts"]
_BUNDLE_COMMANDS = ["replay", "show", "verify", "compare"]
_TWO_PATHS = {"diff-contracts", "compare"}


@pytest.mark.parametrize("command", _FILE_COMMANDS)
@pytest.mark.parametrize("kind", ["missing", "malformed"])
def test_file_commands_exit_4_on_bad_input(command, kind, tmp_path):
    bad = tmp_path / "bad.yaml"
    if kind == "malformed":
        bad.write_text("not: [valid\n")
    paths = [str(bad)] * (2 if command in _TWO_PATHS else 1)
    assert main([command, *paths]) == 4


@pytest.mark.parametrize("command", _BUNDLE_COMMANDS)
@pytest.mark.parametrize("kind", ["missing", "malformed"])
def test_bundle_commands_exit_4_on_bad_bundle(command, kind, tmp_path):
    bad = tmp_path / "bundle"
    if kind == "malformed":
        bad.mkdir()
        (bad / "manifest.json").write_text("{not json")
    paths = [str(bad)] * (2 if command in _TWO_PATHS else 1)
    assert main([command, *paths]) == 4


def _verify_problems(bundle, capsys):
    capsys.readouterr()
    code = main(["verify", str(bundle), "--json"])
    return code, json.loads(capsys.readouterr().out)["problems"]


def test_verify_names_tampered_file(tmp_path, capsys):
    main(["run", str(EXPERIMENTS / "baseline.yaml"), "--out", str(tmp_path / "a"), "--quiet"])
    bundle = _bundle(tmp_path / "a")

    (bundle / "violations.json").write_text("{}")
    code, problems = _verify_problems(bundle, capsys)
    assert code == 1 and problems == ["modified: violations.json"]


def test_verify_names_deleted_file(tmp_path, capsys):
    main(["run", str(EXPERIMENTS / "baseline.yaml"), "--out", str(tmp_path / "a"), "--quiet"])
    bundle = _bundle(tmp_path / "a")

    (bundle / "violations.json").unlink()
    code, problems = _verify_problems(bundle, capsys)
    assert code == 1 and problems == ["missing: violations.json"]


def test_verify_names_added_file(tmp_path, capsys):
    main(["run", str(EXPERIMENTS / "baseline.yaml"), "--out", str(tmp_path / "a"), "--quiet"])
    bundle = _bundle(tmp_path / "a")

    (bundle / "extra.txt").write_text("added later")
    code, problems = _verify_problems(bundle, capsys)
    assert code == 1 and problems == ["unexpected: extra.txt"]
    assert main(["verify", str(bundle)]) == 1
    assert "unexpected: extra.txt" in capsys.readouterr().out


# -- run --set ----------------------------------------------------------------

def _packets(bundle_root: Path) -> int:
    import yaml
    (bundle,) = [p for p in bundle_root.iterdir() if p.is_dir()]
    return int(yaml.safe_load((bundle / "configuration.yaml").read_text())["parameters"]["packets"])


def test_run_set_overrides_parameter_and_replays(tmp_path, capsys):
    out = tmp_path / "runs"
    assert main(["run", str(EXPERIMENTS / "baseline.yaml"), "--out", str(out), "--quiet", "--set", "packets=120"]) == 0
    assert _packets(out) == 120
    (bundle,) = [p for p in out.iterdir() if p.is_dir()]
    base_out = tmp_path / "base"
    assert main(["run", str(EXPERIMENTS / "baseline.yaml"), "--out", str(base_out), "--quiet"]) == 0
    hashes = {json.loads((b / "manifest.json").read_text())["config_hash"]
              for root in (out, base_out) for b in root.iterdir()}
    assert len(hashes) == 2  # the override changes the config hash
    capsys.readouterr()
    assert main(["replay", str(bundle), "--out", str(tmp_path / "re")]) == 0
    assert "config hash        match" in capsys.readouterr().out


def test_run_set_dry_run_lists_overrides_and_writes_nothing(tmp_path, capsys):
    assert main(["run", str(EXPERIMENTS / "baseline.yaml"), "--out", str(tmp_path / "runs"),
                 "--dry-run", "--set", "packets=50", "--set", "buffer_capacity=4"]) == 0
    assert "overrides  packets=50, buffer_capacity=4" in capsys.readouterr().out
    assert not (tmp_path / "runs").exists()


@pytest.mark.parametrize("override, message", [
    ("nope=1", "unknown parameters ['nope']"),
    ("packets=-3", "parameters.packets"),
    ("packets", "expected key=value"),
    ("=5", "expected key=value"),
    ("a..b=1", "empty segment"),
    ("packets.x=1", "is int, not a mapping"),
    ("packets=[1", "not valid YAML"),
])
def test_run_set_errors_exit_4(tmp_path, capsys, override, message):
    code = main(["run", str(EXPERIMENTS / "baseline.yaml"), "--out", str(tmp_path / "runs"),
                 "--dry-run", "--set", override])
    assert code == 4
    assert message in capsys.readouterr().err
    assert not (tmp_path / "runs").exists()


def test_run_set_duplicate_key_rejected(tmp_path, capsys):
    assert main(["run", str(EXPERIMENTS / "baseline.yaml"), "--dry-run",
                 "--set", "packets=1", "--set", "packets=2"]) == 4
    assert "set more than once" in capsys.readouterr().err


def test_with_parameters_nested_does_not_mutate_original():
    from crosslayer.core.orchestrator.experiment import load_experiment, parse_overrides
    exp = load_experiment(EXPERIMENTS / "baseline.yaml")
    new = exp.with_parameters(parse_overrides(["x.y.z=[1, 2]", "flag=true"]))
    assert new.parameters["x"] == {"y": {"z": [1, 2]}} and new.parameters["flag"] is True
    assert "x" not in exp.parameters


# --- export ---------------------------------------------------------------

def _faulty_bundle(tmp_path: Path) -> Path:
    out = tmp_path / "runs"
    main(["run", str(EXPERIMENTS / "fault_silent_drop.yaml"), "--out", str(out), "--quiet"])
    return _bundle(out)


def test_export_writes_verifiable_zip(tmp_path, capsys):
    import zipfile

    bundle = _faulty_bundle(tmp_path)
    capsys.readouterr()
    assert main(["export", str(bundle)]) == 0
    archive = bundle.parent / f"{bundle.name}.zip"
    assert archive.is_file() and str(archive) in capsys.readouterr().out
    with zipfile.ZipFile(archive) as zf:
        names = zf.namelist()
        readme = zf.read("README.md").decode()
    assert names[0] == "README.md"
    assert f"{bundle.name}/manifest.json" in names and f"{bundle.name}/report.html" in names
    assert not any("/work/" in n for n in names)
    assert "sensor-pipeline-silent-drop" in readme and "FAIL" in readme and "Likely origin" in readme and f"crosslayer replay {bundle.name}" in readme
    assert main(["verify", str(archive)]) == 0
    assert "bundle intact" in capsys.readouterr().out


def test_export_is_deterministic_and_honours_out(tmp_path, capsys):
    bundle = _faulty_bundle(tmp_path)
    a = tmp_path / "a.zip"
    assert main(["export", str(bundle), "--out", str(a)]) == 0
    (tmp_path / "dest").mkdir()
    assert main(["export", str(bundle), "--out", str(tmp_path / "dest")]) == 0
    b = tmp_path / "dest" / f"{bundle.name}.zip"
    assert a.read_bytes() == b.read_bytes()


def test_export_json(tmp_path, capsys):
    bundle = _faulty_bundle(tmp_path)
    capsys.readouterr()
    assert main(["export", str(bundle), "--out", str(tmp_path / "x.zip"), "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["archive"] == str(tmp_path / "x.zip") and doc["bytes"] > 0


def test_export_refuses_tampered_bundle(tmp_path, capsys):
    bundle = _faulty_bundle(tmp_path)
    (bundle / "report.md").write_text("edited", encoding="utf-8")
    assert main(["export", str(bundle)]) == 4
    err = capsys.readouterr().err
    assert "refusing to export" in err and "modified: report.md" in err
    assert not (bundle.parent / f"{bundle.name}.zip").exists()


def test_export_verifies_the_archive_it_wrote(tmp_path, capsys, monkeypatch):
    from crosslayer.core.artifacts import export as export_mod

    bundle = _faulty_bundle(tmp_path)
    capsys.readouterr()
    calls = []
    real = export_mod.verify_archive
    monkeypatch.setattr(export_mod, "verify_archive", lambda a: calls.append(a) or real(a))
    assert main(["export", str(bundle)]) == 0
    assert len(calls) == 1 and calls[0].is_file()


def _corrupting_add(monkeypatch):
    from crosslayer.core.artifacts import export as export_mod

    real = export_mod._add

    def add(zf, name, data):
        real(zf, name, b"corrupt" if name.endswith("report.md") else data)

    monkeypatch.setattr(export_mod, "_add", add)


def test_export_removes_a_corrupted_archive_and_exits_1(tmp_path, capsys, monkeypatch):
    bundle = _faulty_bundle(tmp_path)
    capsys.readouterr()
    _corrupting_add(monkeypatch)
    assert main(["export", str(bundle)]) == 1
    err = capsys.readouterr().err
    assert "failed verification and was removed" in err and "modified: report.md" in err
    assert not (bundle.parent / f"{bundle.name}.zip").exists()


def test_export_corruption_json(tmp_path, capsys, monkeypatch):
    bundle = _faulty_bundle(tmp_path)
    capsys.readouterr()
    _corrupting_add(monkeypatch)
    assert main(["export", str(bundle), "--json"]) == 1
    doc = json.loads(capsys.readouterr().out)
    assert doc["archive"] is None and doc["problems"] == ["modified: report.md"]


def test_export_no_verify_skips_the_check(tmp_path, capsys, monkeypatch):
    bundle = _faulty_bundle(tmp_path)
    capsys.readouterr()
    _corrupting_add(monkeypatch)
    assert main(["export", str(bundle), "--no-verify"]) == 0
    archive = bundle.parent / f"{bundle.name}.zip"
    assert archive.is_file()
    assert main(["verify", str(archive)]) == 1


def test_export_not_a_bundle(tmp_path, capsys):
    assert main(["export", str(tmp_path)]) == 4
    assert "not a run bundle" in capsys.readouterr().err


def _rewrite_zip(src: Path, dst: Path, edit) -> None:
    import zipfile

    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w") as zout:
        items = {i.filename: zin.read(i) for i in zin.infolist()}
        for name, data in edit(items).items():
            zout.writestr(name, data)


def test_verify_zip_names_tampered_member(tmp_path, capsys):
    bundle = _faulty_bundle(tmp_path)
    archive = tmp_path / "x.zip"
    main(["export", str(bundle), "--out", str(archive)])
    bad = tmp_path / "bad.zip"
    run = bundle.name

    def edit(items):
        items[f"{run}/report.md"] = b"edited"
        del items[f"{run}/junit.xml"]
        items[f"{run}/extra.txt"] = b"x"
        return items

    _rewrite_zip(archive, bad, edit)
    capsys.readouterr()
    assert main(["verify", str(bad), "--json"]) == 1
    doc = json.loads(capsys.readouterr().out)
    assert doc["intact"] is False
    assert {"modified: report.md", "missing: junit.xml", "unexpected: extra.txt"} <= set(doc["problems"])


@pytest.mark.parametrize("mutate, message", [
    (lambda items, run: {**items, "../evil.txt": b"x"}, "unsafe path in archive"),
    (lambda items, run: {**items, "/abs.txt": b"x"}, "unsafe path in archive"),
    (lambda items, run: {k: v for k, v in items.items() if not k.endswith("manifest.json")}, "exactly one bundle"),
    (lambda items, run: {**items, "other/manifest.json": b"{}"}, "exactly one bundle"),
])
def test_verify_zip_rejects_malformed_archives(tmp_path, capsys, mutate, message):
    bundle = _faulty_bundle(tmp_path)
    archive = tmp_path / "x.zip"
    main(["export", str(bundle), "--out", str(archive)])
    bad = tmp_path / "bad.zip"
    _rewrite_zip(archive, bad, lambda items: mutate(items, bundle.name))
    capsys.readouterr()
    assert main(["verify", str(bad)]) == 4
    assert message in capsys.readouterr().err


def test_verify_rejects_non_zip_file(tmp_path, capsys):
    junk = tmp_path / "junk.zip"
    junk.write_text("not a zip", encoding="utf-8")
    assert main(["verify", str(junk)]) == 4
    assert "not a readable zip archive" in capsys.readouterr().err


def test_python_dash_m_entry_point(tmp_path):
    import subprocess
    import sys
    from importlib import metadata

    ok = subprocess.run([sys.executable, "-m", "crosslayer", "--version"], capture_output=True, text=True, timeout=60)
    assert ok.returncode == 0
    assert ok.stdout.strip() == f"crosslayer {metadata.version('crosslayer')}"
    # The exit code of main() must reach the shell.
    bad = tmp_path / "bad.yaml"
    bad.write_text("schema_version: 1\nname: x\nadapter: nope\nseed: 1\n", encoding="utf-8")
    failed = subprocess.run(
        [sys.executable, "-m", "crosslayer", "run", str(bad), "--out", str(tmp_path / "o")],
        capture_output=True, text=True, timeout=60)
    assert failed.returncode == 4


def test_suite_junit_flag_writes_one_file(tmp_path, capsys):
    out = tmp_path / "nested" / "suite.xml"
    suite = EXPERIMENTS / "suite.yaml"
    assert main(["suite", str(suite), "--out", str(tmp_path / "runs"), "--only", "baseline",
                 "--junit", str(out)]) == 0
    root = ET.parse(out).getroot()
    assert root.tag == "testsuites"
    assert [s.get("name") for s in root.findall("testsuite")][0] == "baseline"
    assert f"junit     {out}" in capsys.readouterr().out


def test_suite_junit_flag_rejects_a_directory_before_running(tmp_path, capsys):
    assert main(["suite", str(EXPERIMENTS / "suite.yaml"), "--out", str(tmp_path / "runs"),
                 "--junit", str(tmp_path)]) == 4
    assert "is a directory" in capsys.readouterr().err
    assert not (tmp_path / "runs").exists()


def _reference_repo(tmp_path):
    """A temporary git repository holding a copy of the reference suite."""
    import shutil
    import subprocess

    repo = tmp_path / "repo"
    shutil.copytree(EXPERIMENTS, repo / "reference")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "init"], check=True)
    return repo


def test_suite_since_ref_runs_only_affected_experiments(tmp_path, capsys):
    repo = _reference_repo(tmp_path)
    fault = repo / "reference" / "fault_reorder.yaml"
    fault.write_text(fault.read_text(encoding="utf-8") + "# touched\n", encoding="utf-8")
    assert main(["suite", str(repo / "reference" / "suite.yaml"), "--out", str(tmp_path / "out"),
                 "--since-ref", "HEAD"]) == 0
    out = capsys.readouterr().out
    assert "since     HEAD: 2 of 6 experiments affected" in out
    assert "MET      baseline" in out and "MET      reorder" in out
    assert out.count("SKIPPED") == 4 and "result    PASSED" in out


def test_suite_since_ref_with_no_changes_runs_nothing(tmp_path, capsys):
    repo = _reference_repo(tmp_path)
    assert main(["suite", str(repo / "reference" / "suite.yaml"), "--out", str(tmp_path / "out"),
                 "--since-ref", "HEAD"]) == 0
    out = capsys.readouterr().out
    assert "0 of 6 experiments affected" in out and out.count("SKIPPED") == 6


def test_suite_since_ref_errors_are_config_errors(tmp_path, capsys):
    repo = _reference_repo(tmp_path)
    suite = str(repo / "reference" / "suite.yaml")
    assert main(["suite", suite, "--out", str(tmp_path / "out"), "--since-ref", "no-such-ref"]) == 4
    assert "unknown git ref 'no-such-ref'" in capsys.readouterr().err
    assert main(["suite", suite, "--out", str(tmp_path / "out"), "--since-ref", "HEAD", "--only", "baseline"]) == 4
    assert "--since-ref and --only cannot be combined" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["-1", "21", "x"])
def test_suite_retries_rejects_bad_values_naming_the_range(value, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["suite", str(EXPERIMENTS / "suite.yaml"), "--retries", value])
    assert exc.value.code == 4
    assert "expected an integer from 0 to 20" in capsys.readouterr().err


def test_suite_retries_zero_is_accepted_and_reference_suite_has_no_flaky(tmp_path, capsys):
    assert main(["suite", str(EXPERIMENTS / "suite.yaml"), "--out", str(tmp_path / "runs"),
                 "--only", "baseline", "--retries", "2"]) == 0
    out = capsys.readouterr().out
    assert "MET" in out and "FLAKY" not in out


def test_suite_list_prints_the_plan_and_runs_nothing(tmp_path, capsys):
    out = tmp_path / "runs"
    assert main(["suite", str(EXPERIMENTS / "suite.yaml"), "--out", str(out), "--list"]) == 0
    text = capsys.readouterr().out
    assert "suite     reference (6 experiments, 6 would run)" in text
    assert "run  baseline" in text and "expect FAIL  after baseline" in text
    assert not out.exists()


def test_suite_list_json_with_only_marks_the_selection(tmp_path, capsys):
    out = tmp_path / "runs"
    assert main(["suite", str(EXPERIMENTS / "suite.yaml"), "--out", str(out), "--list", "--json",
                 "--only", "reorder"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert (doc["total"], doc["selected"], doc["only"], doc["since_ref"]) == (6, 2, ["reorder"], None)
    assert [e["id"] for e in doc["experiments"] if e["selected"]] == ["baseline", "reorder"]
    assert all(e["adapter"] == "sensor_pipeline" for e in doc["experiments"])
    assert not out.exists()


def test_suite_list_with_since_ref_previews_the_change_selection(tmp_path, capsys):
    repo = _reference_repo(tmp_path)
    fault = repo / "reference" / "fault_reorder.yaml"
    fault.write_text(fault.read_text(encoding="utf-8") + "# touched\n", encoding="utf-8")
    assert main(["suite", str(repo / "reference" / "suite.yaml"), "--list", "--json", "--since-ref", "HEAD"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["since_ref"] == "HEAD" and doc["selected"] == 2


def test_suite_list_expands_sweeps_and_lists_their_seeds(tmp_path, capsys):
    suite = tmp_path / "suite.yaml"
    (tmp_path / "e.yaml").write_text(
        (EXPERIMENTS / "baseline.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    suite.write_text("schema_version: 1\nname: s\nexperiments:\n  - id: sweep\n    path: e.yaml\n"
                     "    seeds: [3, 7]\n", encoding="utf-8")
    assert main(["suite", str(suite), "--list"]) == 0
    text = capsys.readouterr().out
    assert "sweep@3" in text and "sweep@7" in text


@pytest.mark.parametrize("extra, message", [
    (["--only", "nope"], "unknown experiment 'nope'"),
    (["--junit", "x.xml"], "--list runs nothing"),
    (["--only", "baseline", "--since-ref", "HEAD"], "--since-ref and --only cannot be combined"),
])
def test_suite_list_errors_are_config_errors(extra, message, capsys):
    assert main(["suite", str(EXPERIMENTS / "suite.yaml"), "--list", *extra]) == 4
    assert message in capsys.readouterr().err


def test_suite_json_requires_list(capsys):
    assert main(["suite", str(EXPERIMENTS / "suite.yaml"), "--json"]) == 4
    assert "--json is only valid with --list" in capsys.readouterr().err


def test_suite_list_of_a_missing_file_exits_4(tmp_path, capsys):
    assert main(["suite", str(tmp_path / "none.yaml"), "--list"]) == 4


def _summary_suite(tmp_path):
    """One met, one unmet (expects FAIL on a clean run), one blocked by it, one skipped by --only."""
    suite = tmp_path / "suite.yaml"
    base = str(EXPERIMENTS / "baseline.yaml")
    suite.write_text(
        "schema_version: 1\nname: s\nexperiments:\n"
        f"  - id: good\n    path: {base}\n"
        f"  - id: wrong\n    path: {base}\n    expect: fail\n"
        f"  - id: after_wrong\n    path: {base}\n    depends_on: [wrong]\n"
        f"  - id: other\n    path: {base}\n", encoding="utf-8")
    return suite


def test_suite_summary_json_matches_the_text_summary(tmp_path, capsys):
    out = tmp_path / "nested" / "summary.json"
    assert main(["suite", str(_summary_suite(tmp_path)), "--out", str(tmp_path / "runs"),
                 "--only", "good,after_wrong", "--summary-json", str(out)]) == 1
    text = capsys.readouterr().out
    doc = json.loads(out.read_text(encoding="utf-8"))
    rows = {r["id"]: r for r in doc["experiments"]}
    assert list(rows) == ["good", "wrong", "after_wrong", "other"]
    assert [rows[i]["status"] for i in rows] == ["ok", "failed", "failed", "skipped"]
    for name, status in (("MET", "good"), ("UNMET", "wrong"), ("BLOCKED", "after_wrong"), ("SKIPPED", "other")):
        assert f"  {name:<8} {status}" in text
    assert (rows["good"]["verdict"], rows["good"]["expect"]) == ("pass", "pass")
    assert (rows["wrong"]["verdict"], rows["wrong"]["expect"]) == ("pass", "fail")
    assert rows["after_wrong"]["verdict"] is None and rows["after_wrong"]["bundle"] is None
    assert rows["other"] == {"id": "other", "verdict": None, "expect": "pass", "status": "skipped",
                             "bundle": None, "seconds": 0, "note": None, "waived": []}
    assert Path(rows["good"]["bundle"]).is_dir() and rows["good"]["seconds"] > 0
    totals = doc["totals"]
    assert {k: totals[k] for k in ("experiments", "ok", "failed", "flaky", "skipped")} == {
        "experiments": 4, "ok": 1, "failed": 2, "flaky": 0, "skipped": 1}
    assert totals["seconds"] >= rows["good"]["seconds"]
    assert doc["passed"] is False and doc["only"] == ["good", "after_wrong"]
    assert f"summary   {out}" in text


def test_suite_summary_json_reports_fail_fast_skips(tmp_path, capsys):
    out = tmp_path / "summary.json"
    assert main(["suite", str(_summary_suite(tmp_path)), "--out", str(tmp_path / "runs"), "--fail-fast",
                 "--summary-json", str(out)]) == 1
    capsys.readouterr()
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert [r["status"] for r in doc["experiments"]] == ["ok", "failed", "skipped", "skipped"]
    assert doc["totals"]["skipped"] == 2


def test_suite_summary_json_names_seeds_of_a_sweep(tmp_path, capsys):
    suite = tmp_path / "suite.yaml"
    suite.write_text("schema_version: 1\nname: s\nexperiments:\n"
                     f"  - id: sweep\n    path: {EXPERIMENTS / 'baseline.yaml'}\n    seeds: [3, 7]\n",
                     encoding="utf-8")
    out = tmp_path / "summary.json"
    assert main(["suite", str(suite), "--out", str(tmp_path / "runs"), "--only", "sweep@7",
                 "--summary-json", str(out)]) == 0
    capsys.readouterr()
    rows = json.loads(out.read_text(encoding="utf-8"))["experiments"]
    assert [(r["id"], r["status"]) for r in rows] == [("sweep@3", "skipped"), ("sweep@7", "ok")]


@pytest.mark.parametrize("make, message", [
    (lambda tmp: tmp, "is a directory"),
    (lambda tmp: tmp / "a-file" / "summary.json", "cannot write"),
])
def test_suite_summary_json_unwritable_path_fails_before_running(make, message, tmp_path, capsys):
    (tmp_path / "a-file").write_text("x", encoding="utf-8")
    target = make(tmp_path)
    assert main(["suite", str(_summary_suite(tmp_path)), "--out", str(tmp_path / "runs"),
                 "--summary-json", str(target)]) == 4
    err = capsys.readouterr().err
    assert "--summary-json:" in err and message in err
    assert not (tmp_path / "runs").exists()


def test_suite_summary_json_with_list_is_a_config_error(tmp_path, capsys):
    assert main(["suite", str(EXPERIMENTS / "suite.yaml"), "--list",
                 "--summary-json", str(tmp_path / "s.json")]) == 4
    assert "--list runs nothing, so it writes no --summary-json file" in capsys.readouterr().err
    assert not (tmp_path / "s.json").exists()


SENSOR_CONTRACTS = Path(__file__).resolve().parents[1] / "crosslayer" / "integrations" / "sensor_pipeline" / "contracts.yaml"
TEXTLOG_CONTRACTS = Path(__file__).resolve().parents[1] / "experiments" / "textlog" / "contracts.yaml"


def _contracts_json(capsys, *extra):
    import json as _json
    assert main(["contracts", "list", "--json", *extra]) == 0
    return _json.loads(capsys.readouterr().out)["contracts"]


def test_contracts_list_table_groups_by_file_and_sorts_by_id(capsys):
    assert main(["contracts", "list", str(TEXTLOG_CONTRACTS), str(SENSOR_CONTRACTS)]) == 0
    out = capsys.readouterr().out
    first, second = sorted([str(SENSOR_CONTRACTS), str(TEXTLOG_CONTRACTS)])
    assert out.index(first) < out.index(second)
    lines = out.splitlines()
    assert any(line.split()[:1] == ["pipeline.payload_integrity"] and "critical" in line and "ring_buffer -> proc" in line for line in lines)
    sensor_ids = [l.split()[0] for l in lines if l.strip().startswith("pipeline.")]
    assert sensor_ids == sorted(sensor_ids)


def test_contracts_list_json_has_all_fields(capsys):
    rows = _contracts_json(capsys, str(TEXTLOG_CONTRACTS))
    assert [r["id"] for r in rows] == ["demo.request_answered", "demo.request_flow", "demo.server_status_ok"]
    assert rows[0] == {
        "file": str(TEXTLOG_CONTRACTS), "id": "demo.request_answered", "kind": "response",
        "severity": "major", "owner": "api-server", "boundary": "client -> server", "version": 1,
    }


def test_contracts_list_filters_alone_and_combined(capsys):
    both = (str(SENSOR_CONTRACTS), str(TEXTLOG_CONTRACTS))
    by_owner = _contracts_json(capsys, "--owner", "api-server", *both)
    assert {r["owner"] for r in by_owner} == {"api-server"} and len(by_owner) == 2
    critical = _contracts_json(capsys, "--severity", "critical", *both)
    assert [r["id"] for r in critical] == ["pipeline.payload_integrity", "pipeline.rx_accounted"]
    combined = _contracts_json(capsys, "--owner", "firmware-rx", "--severity", "critical", *both)
    assert [r["id"] for r in combined] == ["pipeline.rx_accounted"]


def test_contracts_list_empty_result_is_not_an_error(capsys):
    assert _contracts_json(capsys, "--owner", "nobody", str(SENSOR_CONTRACTS)) == []
    assert main(["contracts", "list", "--owner", "nobody", str(SENSOR_CONTRACTS)]) == 0
    assert "no contracts match" in capsys.readouterr().out


def test_contracts_list_malformed_file_names_file_and_key_and_exits_4(tmp_path, capsys):
    broken = tmp_path / "broken.yaml"
    broken.write_text("schema_version: 1\ncontracts:\n  - id: X\n", encoding="utf-8")
    assert main(["contracts", "list", str(SENSOR_CONTRACTS), str(broken)]) == 4
    captured = capsys.readouterr()
    assert captured.out == ""
    assert str(broken) in captured.err and "missing required keys" in captured.err


def test_contracts_list_unknown_severity_rejected_at_parse_time(capsys):
    with pytest.raises(SystemExit):
        main(["contracts", "list", "--severity", "fatal", str(SENSOR_CONTRACTS)])
    assert "critical" in capsys.readouterr().err


def _show_json(capsys, cid, *files):
    import json as _json
    assert main(["contracts", "show", "--json", cid, *map(str, files)]) == 0
    return _json.loads(capsys.readouterr().out)


def test_contracts_show_sensor_contract_json(capsys):
    doc = _show_json(capsys, "pipeline.rx_accounted", SENSOR_CONTRACTS)
    assert doc["file"] == str(SENSOR_CONTRACTS) and doc["line"] == 6
    assert doc["severity"] == "critical" and doc["on_fail"] == "fail_run" and doc["version"] == 1
    assert doc["boundary"] == {"source": "sensor_rx", "destination": "proc"}
    assert doc["rule"]["kind"] == "response" and doc["rule"]["within_ms"] == 5
    assert doc["precondition"] == {"event_type": "system.boot"}
    assert doc["evidence"] == [{"event_type": "system.halt"}]


def test_contracts_show_line_points_at_the_contract(capsys):
    doc = _show_json(capsys, "demo.request_flow", TEXTLOG_CONTRACTS)
    text = TEXTLOG_CONTRACTS.read_text(encoding="utf-8").splitlines()
    assert text[doc["line"] - 1].strip() == "- id: demo.request_flow"
    assert doc["rule"]["final"] == ["response.received"]


def test_contracts_show_text_lists_rule_parameters(capsys):
    assert main(["contracts", "show", "demo.request_answered", str(TEXTLOG_CONTRACTS)]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].startswith("demo.request_answered  (") and ".yaml:" in out.splitlines()[0]
    assert "boundary     client -> server" in out
    assert "rule         response" in out and "within_ms: 100" in out
    assert '{"event_type": "session.end"}' in out


def test_contracts_show_json_file_has_no_line(tmp_path, capsys):
    import json as _json
    path = tmp_path / "c.json"
    path.write_text(_json.dumps({"schema_version": 1, "contracts": [{
        "id": "a.b", "title": "t", "owner": "o", "source": "x", "destination": "y",
        "evidence": {"event_type": "e"},
        "rule": {"kind": "response", "trigger": {"event_type": "t"}, "response": [{"event_type": "r"}],
                 "correlate_by": "k", "within_ms": 5}}]}), encoding="utf-8")
    doc = _show_json(capsys, "a.b", path)
    assert doc["line"] is None and doc["evidence"] == [{"event_type": "e"}] and doc["severity"] == "major"


def test_contracts_show_unknown_id_lists_ids_found(capsys):
    assert main(["contracts", "show", "nope", str(TEXTLOG_CONTRACTS)]) == 4
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "'nope'" in captured.err and "demo.request_answered, demo.request_flow, demo.server_status_ok" in captured.err


def test_contracts_show_duplicate_id_names_both_places(tmp_path, capsys):
    copy = tmp_path / "copy.yaml"
    copy.write_text(TEXTLOG_CONTRACTS.read_text(encoding="utf-8"), encoding="utf-8")
    assert main(["contracts", "show", "demo.request_flow", str(TEXTLOG_CONTRACTS), str(copy)]) == 4
    err = capsys.readouterr().err
    assert "more than once" in err and str(TEXTLOG_CONTRACTS) in err and str(copy) in err


def _md_rows(text):
    """Table body rows of the suite summary, as lists of stripped cells."""
    rows = [line for line in text.splitlines() if line.startswith("| ")][1:]
    return [[c.strip() for c in re.split(r"(?<!\\)\|", line.strip()[1:-1])] for line in rows]


def test_suite_summary_md_has_a_row_per_experiment_and_a_totals_line(tmp_path, capsys):
    out = tmp_path / "nested" / "summary.md"
    assert main(["suite", str(_summary_suite(tmp_path)), "--out", str(tmp_path / "runs"),
                 "--only", "good,after_wrong", "--summary-md", str(out)]) == 1
    assert f"summary   {out}" in capsys.readouterr().out
    text = out.read_text(encoding="utf-8")
    assert text.startswith("### Suite `s`: FAILED")
    rows = {r[0].strip("`"): r for r in _md_rows(text)}
    assert list(rows) == ["good", "wrong", "after_wrong", "other"]
    assert rows["good"][1:4] == ["ok", "PASS", "PASS"] and rows["good"][4] == "-"
    assert rows["wrong"][1:4] == ["failed", "PASS", "FAIL"]
    assert rows["after_wrong"][1:] == ["failed", "-", "PASS", "-", "-"]
    assert rows["other"][1:] == ["skipped", "-", "PASS", "-", "-"]
    assert text.rstrip().splitlines()[-1].startswith("4 experiments: 1 ok, 2 failed, 0 flaky, 1 skipped in ")


def test_suite_summary_md_lists_failing_contracts_and_top_hypothesis(tmp_path, capsys):
    suite = tmp_path / "suite.yaml"
    suite.write_text("schema_version: 1\nname: s\nexperiments:\n"
                     f"  - id: broken\n    path: {EXPERIMENTS / 'fault_silent_drop.yaml'}\n    expect: fail\n",
                     encoding="utf-8")
    out = tmp_path / "summary.md"
    assert main(["suite", str(suite), "--out", str(tmp_path / "runs"), "--summary-md", str(out)]) == 0
    capsys.readouterr()
    (row,) = _md_rows(out.read_text(encoding="utf-8"))
    assert row[1:4] == ["ok", "FAIL", "FAIL"]
    assert "`pipeline." in row[4]
    assert re.search(r"\w+ \(0\.\d\d\)", row[5])


def test_suite_summary_md_names_sweep_seeds_and_escapes_pipes(tmp_path, capsys, monkeypatch):
    suite = tmp_path / "suite.yaml"
    suite.write_text("schema_version: 1\nname: s\nexperiments:\n"
                     f"  - id: sweep\n    path: {EXPERIMENTS / 'baseline.yaml'}\n    seeds: [3, 7]\n",
                     encoding="utf-8")
    out = tmp_path / "summary.md"
    assert main(["suite", str(suite), "--out", str(tmp_path / "runs"), "--only", "sweep@7",
                 "--summary-md", str(out)]) == 0
    capsys.readouterr()
    assert [(r[0], r[1]) for r in _md_rows(out.read_text(encoding="utf-8"))] == [
        ("`sweep@3`", "skipped"), ("`sweep@7`", "ok")]
    from crosslayer.core.orchestrator.suite import _md_cell
    assert _md_cell("a|b\nc") == "a\\|b c"


@pytest.mark.parametrize("make, message", [
    (lambda tmp: tmp, "is a directory"),
    (lambda tmp: tmp / "a-file" / "summary.md", "cannot write"),
])
def test_suite_summary_md_unwritable_path_fails_before_running(make, message, tmp_path, capsys):
    (tmp_path / "a-file").write_text("x", encoding="utf-8")
    assert main(["suite", str(_summary_suite(tmp_path)), "--out", str(tmp_path / "runs"),
                 "--summary-md", str(make(tmp_path))]) == 4
    err = capsys.readouterr().err
    assert "--summary-md:" in err and message in err
    assert not (tmp_path / "runs").exists()


def test_suite_summary_md_with_list_is_a_config_error(tmp_path, capsys):
    assert main(["suite", str(EXPERIMENTS / "suite.yaml"), "--list",
                 "--summary-md", str(tmp_path / "s.md")]) == 4
    assert "--list runs nothing, so it writes no --summary-md file" in capsys.readouterr().err
    assert not (tmp_path / "s.md").exists()


def _two_bundles(tmp_path):
    for name in ("a", "b"):
        main(["run", str(EXPERIMENTS / "baseline.yaml"), "--out", str(tmp_path / "runs" / name), "--quiet"])
    return _bundle(tmp_path / "runs" / "a"), _bundle(tmp_path / "runs" / "b")


def test_verify_directory_of_good_bundles(tmp_path, capsys):
    a, b = _two_bundles(tmp_path)
    capsys.readouterr()
    assert main(["verify", str(tmp_path / "runs")]) == 0
    out = capsys.readouterr().out
    assert f"ok      {a}" in out and f"ok      {b}" in out
    assert "2 bundle(s): 2 intact, 0 failed, 0 unreadable" in out


def test_verify_many_names_the_tampered_bundle(tmp_path, capsys):
    a, b = _two_bundles(tmp_path)
    (b / "violations.json").write_text("{}")
    capsys.readouterr()
    assert main(["verify", str(tmp_path / "runs"), "--json"]) == 1
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is False
    by_path = {r["bundle"]: r for r in doc["bundles"]}
    assert by_path[str(a)]["intact"] is True
    assert by_path[str(b)]["problems"] == ["modified: violations.json"]
    assert main(["verify", str(a), str(b)]) == 1
    out = capsys.readouterr().out
    assert f"FAIL    {b}" in out and "modified: violations.json" in out
    assert "2 bundle(s): 1 intact, 1 failed, 0 unreadable" in out


def test_verify_many_json_ok_and_dedupes(tmp_path, capsys):
    a, _ = _two_bundles(tmp_path)
    capsys.readouterr()
    assert main(["verify", str(a), str(tmp_path / "runs"), "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is True and len(doc["bundles"]) == 2


def test_verify_many_checks_zip_archives(tmp_path, capsys):
    a, b = _two_bundles(tmp_path)
    assert main(["export", str(a), "--out", str(tmp_path / "a.zip")]) == 0
    capsys.readouterr()
    assert main(["verify", str(tmp_path / "a.zip"), str(b)]) == 0
    assert "2 bundle(s): 2 intact" in capsys.readouterr().out


def test_verify_many_unreadable_inputs_exit_4(tmp_path, capsys):
    a, b = _two_bundles(tmp_path)
    capsys.readouterr()
    assert main(["verify", str(a), str(tmp_path / "missing")]) == 4
    assert "no such file or directory" in capsys.readouterr().err
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main(["verify", str(empty)]) == 4
    assert "no run bundles found" in capsys.readouterr().err
    junk = tmp_path / "junk.zip"
    junk.write_text("not a zip")
    assert main(["verify", str(a), str(junk), "--json"]) == 4
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is False and "not a readable zip" in [r for r in doc["bundles"] if r["error"]][0]["error"]


def test_verify_single_bundle_output_is_unchanged(tmp_path, capsys):
    a, _ = _two_bundles(tmp_path)
    capsys.readouterr()
    assert main(["verify", str(a)]) == 0
    assert capsys.readouterr().out == "bundle intact\n"
    assert main(["verify", str(a), "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"intact": True, "problems": []}
