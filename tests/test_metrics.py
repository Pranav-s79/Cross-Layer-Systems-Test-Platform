"""``crosslayer metrics``: a bundle as Prometheus text exposition."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from crosslayer.cli import main
from crosslayer.core.artifacts.metrics import escape_label_value, format_sample, render_metrics
from crosslayer.core.errors import ConfigError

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
    assert "cannot write metrics" in capsys.readouterr().err
