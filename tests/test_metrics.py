"""``crosslayer metrics``: a bundle as Prometheus text exposition."""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
from pathlib import Path

import pytest

from crosslayer.cli import main
from crosslayer.core.artifacts.metrics import escape_label_value, format_sample, render_index_metrics, render_metrics
from crosslayer.core.errors import ConfigError
from crosslayer.core.results.index import RunIndex

from .core.test_regressions import V1_RESULTS, V1_RUNS

ROOT = Path(__file__).resolve().parents[1] / "experiments" / "reference"
SAMPLE = re.compile(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)\{((?:[a-z_]+="(?:[^"\\]|\\.)*",?)+)\} (\S+)$')


def _run(tmp_path: Path, name: str) -> Path:
    out = tmp_path / name
    main(["run", str(ROOT / f"{name}.yaml"), "--out", str(out), "--quiet"])
    [bundle] = [p for p in out.iterdir() if p.is_dir()]
    return bundle


def _parse(text: str) -> list[tuple[str, dict[str, str], float]]:
    rows = []
    for line in text.splitlines():
        if line.startswith("#"):
            continue
        m = SAMPLE.match(line)
        assert m, f"not a valid sample line: {line!r}"
        labels = dict(re.findall(r'([a-z_]+)="((?:[^"\\]|\\.)*)"', m.group(2)))
        rows.append((m.group(1), labels, float(m.group(3))))
    return rows


@pytest.fixture()
def passing(tmp_path: Path) -> Path:
    return _run(tmp_path, "baseline")


@pytest.fixture()
def faulted(tmp_path: Path) -> Path:
    return _run(tmp_path, "fault_silent_drop")


def test_passing_bundle(passing):
    rows = _parse(render_metrics(passing))
    [(_, labels, value)] = [r for r in rows if r[0] == "crosslayer_run_pass"]
    assert value == 1 and labels["experiment"] == "sensor-pipeline-baseline" and labels["seed"] == "1234"
    assert re.fullmatch(r"[0-9a-f]{64}", labels["config_hash"])
    passes = [v for n, _, v in rows if n == "crosslayer_contract_pass"]
    assert len(passes) == 9 and set(passes) == {1.0}
    assert {v for n, _, v in rows if n == "crosslayer_contract_violations"} == {0.0}
    assert {"plan", "execute", "evaluate", "write"} <= {
        lab["stage"] for n, lab, _ in rows if n == "crosslayer_stage_seconds"}
    # a passing run has no hypotheses, so no probability sample
    assert not [r for r in rows if r[0] == "crosslayer_localization_top_probability"]


def test_faulted_bundle(faulted):
    rows = _parse(render_metrics(faulted))
    assert [v for n, _, v in rows if n == "crosslayer_run_pass"] == [0.0]
    by_contract = {lab["contract"]: (lab, v) for n, lab, v in rows if n == "crosslayer_contract_pass"}
    lab, value = by_contract["pipeline.rx_accounted"]
    assert value == 0 and lab["severity"] == "critical" and lab["owner"] == "firmware-rx"
    violations = {lab["contract"]: v for n, lab, v in rows if n == "crosslayer_contract_violations"}
    assert violations["pipeline.rx_accounted"] > 0 and violations["host.clean_exit"] == 0
    [prob] = [v for n, _, v in rows if n == "crosslayer_localization_top_probability"]
    assert 0 < prob <= 1
    events = json.loads((faulted / "manifest.json").read_text())["events"]["count"]
    assert [v for n, _, v in rows if n == "crosslayer_events"] == [float(events)]


def test_every_family_has_help_and_type_once(faulted):
    lines = render_metrics(faulted).splitlines()
    for kind in ("HELP", "TYPE"):
        names = [ln.split()[2] for ln in lines if ln.startswith(f"# {kind} ")]
        assert len(names) == len(set(names)) >= 5
    assert render_metrics(faulted).endswith("\n")


def test_old_bundle_without_optional_files(passing):
    (passing / "timings.json").unlink()
    (passing / "localization.json").unlink()
    names = {n for n, _, _ in _parse(render_metrics(passing))}
    assert "crosslayer_stage_seconds" not in names and "crosslayer_run_pass" in names


@pytest.mark.parametrize("raw, escaped", [
    ('a"b', 'a\\"b'), ("a\\b", "a\\\\b"), ("a\nb", "a\\nb"), ('\\"\n', '\\\\\\"\\n'), ("plain", "plain"),
])
def test_label_escaping(raw, escaped):
    assert escape_label_value(raw) == escaped
    assert format_sample("m", {"k": raw}, 1) == f'm{{k="{escaped}"}} 1'


def test_values_keep_full_precision():
    assert format_sample("m", {}, 12345678) == "m 12345678"
    assert format_sample("m", {"a": "b"}, 0.1) == 'm{a="b"} 0.1'


@pytest.mark.parametrize("name, labels, fragment", [
    ("1bad", {}, "metric name '1bad'"), ("bad-name", {}, "metric name 'bad-name'"),
    ("m", {"bad-label": "x"}, "label name 'bad-label'"), ("m", {"__reserved": "x"}, "label name '__reserved'"),
    ("m", {"0x": "x"}, "label name '0x'"),
])
def test_invalid_names_are_rejected(name, labels, fragment):
    with pytest.raises(ConfigError, match=fragment):
        format_sample(name, labels, 1)


def test_escaped_experiment_name_round_trips(passing):
    manifest = json.loads((passing / "manifest.json").read_text())
    manifest["experiment"]["name"] = 'we"ird\\name\n'
    (passing / "manifest.json").write_text(json.dumps(manifest))
    text = render_metrics(passing)
    assert 'experiment="we\\"ird\\\\name\\n"' in text
    assert all(SAMPLE.match(ln) for ln in text.splitlines() if not ln.startswith("#"))


def test_cli_stdout_and_out_file(faulted, tmp_path, capsys):
    capsys.readouterr()
    assert main(["metrics", str(faulted)]) == 0
    printed = capsys.readouterr().out
    out = tmp_path / "textfile" / "crosslayer.prom"
    assert main(["metrics", str(faulted), "--out", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == printed
    assert [p.name for p in out.parent.iterdir()] == ["crosslayer.prom"]  # no temp file left behind
    # overwriting replaces the content
    assert main(["metrics", str(faulted), "--out", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == printed


def test_unknown_bundle_exits_4(tmp_path, capsys):
    assert main(["metrics", str(tmp_path / "missing")]) == 4
    assert "not a run bundle" in capsys.readouterr().err


def test_corrupt_contracts_json_exits_4(passing, capsys):
    (passing / "contracts.json").write_text("{not json")
    assert main(["metrics", str(passing)]) == 4
    assert "unreadable contracts.json" in capsys.readouterr().err


def test_unwritable_out_exits_4(passing, tmp_path, capsys):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    assert main(["metrics", str(passing), "--out", str(blocker / "m.prom")]) == 4
    assert "cannot write the file" in capsys.readouterr().err


# -- --index: the latest run of every experiment and seed ---------------------

def _indexed(tmp_path: Path, *names: str) -> Path:
    """Run each reference experiment into its own directory and index every bundle."""
    db = tmp_path / "index.sqlite"
    for i, name in enumerate(names):
        out = tmp_path / f"{i}-{name}"
        main(["run", str(ROOT / f"{name}.yaml"), "--out", str(out), "--quiet"])
        [bundle] = [p for p in out.iterdir() if p.is_dir()]
        assert main(["index", "add", str(bundle), "--db", str(db)]) == 0
    return db


def _repeat_latest(db: Path, run_id: str = "rerun", verdict: str | None = None) -> None:
    """Index a later repeat of every run (same configuration and build), optionally with one contract failing."""
    with sqlite3.connect(db) as conn:
        conn.execute(f"INSERT INTO runs ({V1_RUNS}, build) SELECT ?, bundle_path, experiment, adapter, mode, config_hash, seed, verdict, "
                     "'2999-01-01T00:00:00Z', finished_at, event_count, fingerprint, localization_status, faults, "
                     "ground_truth, timings, build FROM runs WHERE experiment = 'sensor-pipeline-baseline'", (run_id,))
        conn.execute(f"INSERT INTO contract_results ({V1_RESULTS}) SELECT ?, contract_id, version, owner, severity, verdict, "
                     "first_violation_ns, summary FROM contract_results WHERE run_id IN "
                     "(SELECT run_id FROM runs WHERE experiment = 'sensor-pipeline-baseline' AND run_id != ?)",
                     (run_id, run_id))
        if verdict:
            conn.execute("UPDATE contract_results SET verdict = ? WHERE run_id = ? AND contract_id = 'host.clean_exit'",
                         (verdict, run_id))
            conn.execute("UPDATE runs SET verdict = ? WHERE run_id = ?", (verdict, run_id))


def test_index_latest_run_per_experiment(tmp_path, capsys):
    db = _indexed(tmp_path, "baseline", "fault_silent_drop")
    _repeat_latest(db, verdict="fail")  # the newest baseline run failed; the older pass must not appear
    capsys.readouterr()
    assert main(["metrics", "--index", str(db)]) == 0
    rows = _parse(capsys.readouterr().out)
    runs = {lab["experiment"]: v for n, lab, v in rows if n == "crosslayer_run_pass"}
    assert runs == {"sensor-pipeline-baseline": 0.0, "sensor-pipeline-silent-drop": 0.0}  # latest only, one each
    faulted = {lab["contract"]: v for n, lab, v in rows if n == "crosslayer_contract_pass"
               and lab["experiment"] == "sensor-pipeline-silent-drop"}
    assert faulted["pipeline.rx_accounted"] == 0
    violations = {lab["contract"]: v for n, lab, v in rows if n == "crosslayer_contract_violations"
                  and lab["experiment"] == "sensor-pipeline-silent-drop"}
    assert violations["pipeline.rx_accounted"] > 0
    assert [lab["experiment"] for n, lab, _ in rows if n == "crosslayer_localization_top_probability"] == [
        "sensor-pipeline-silent-drop"]
    flaky = {lab["experiment"]: v for n, lab, v in rows if n == "crosslayer_flaky_contracts"}
    assert flaky == {"sensor-pipeline-baseline": 1.0, "sensor-pipeline-silent-drop": 0.0}


def test_index_matches_single_bundle_samples(tmp_path):
    db = _indexed(tmp_path, "fault_silent_drop")
    [bundle] = [p for p in (tmp_path / "0-fault_silent_drop").iterdir() if p.is_dir()]
    from_bundle = {(n, tuple(sorted(lab.items()))): v for n, lab, v in _parse(render_metrics(bundle))}
    from_index = {(n, tuple(sorted(lab.items()))): v for n, lab, v in _parse(render_index_metrics(db))
                  if n != "crosslayer_flaky_contracts"}
    assert from_index == from_bundle


def test_index_without_bundles_omits_violations(tmp_path):
    db = _indexed(tmp_path, "fault_silent_drop")
    shutil.rmtree(tmp_path / "0-fault_silent_drop")
    names = {n for n, _, _ in _parse(render_index_metrics(db))}
    assert "crosslayer_contract_violations" not in names and "crosslayer_contract_pass" in names


def test_index_label_escaping(tmp_path):
    db = _indexed(tmp_path, "baseline")
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE runs SET experiment = ?", ('we"ird\\name\n',))
    text = render_index_metrics(db)
    assert 'experiment="we\\"ird\\\\name\\n"' in text
    assert all(SAMPLE.match(ln) for ln in text.splitlines() if not ln.startswith("#"))


def test_empty_index_prints_nothing(tmp_path, capsys):
    db = tmp_path / "empty.sqlite"
    RunIndex(db, create=True).close()
    capsys.readouterr()
    assert main(["metrics", "--index", str(db)]) == 0
    assert capsys.readouterr().out == ""
    out = tmp_path / "textfile" / "crosslayer.prom"
    assert main(["metrics", "--index", str(db), "--out", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == ""


def test_index_out_file(tmp_path, capsys):
    db = _indexed(tmp_path, "baseline")
    capsys.readouterr()
    assert main(["metrics", "--index", str(db)]) == 0
    printed = capsys.readouterr().out
    out = tmp_path / "textfile" / "crosslayer.prom"
    assert main(["metrics", "--index", str(db), "--out", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == printed


def test_index_missing_exits_4(tmp_path, capsys):
    assert main(["metrics", "--index", str(tmp_path / "none.sqlite")]) == 4
    assert "no run index" in capsys.readouterr().err


def test_default_index_path(tmp_path, monkeypatch, capsys):
    db = _indexed(tmp_path, "baseline")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "runs").mkdir()
    shutil.copy(db, tmp_path / "runs" / "index.sqlite")
    capsys.readouterr()
    assert main(["metrics", "--index"]) == 0
    assert "crosslayer_run_pass" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [["metrics"], ["metrics", "somewhere", "--index", "x.sqlite"]])
def test_bundle_xor_index(argv, capsys):
    assert main(argv) == 4
    assert "either a bundle or --index" in capsys.readouterr().err
