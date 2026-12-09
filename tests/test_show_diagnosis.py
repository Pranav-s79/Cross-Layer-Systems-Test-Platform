"""``crosslayer show --diagnosis``: the trail written by ``crosslayer diagnose``, read back."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from crosslayer.cli import main
from crosslayer.core.artifacts.diagnosis_trail import diagnosis_trail, trail_path
from crosslayer.core.errors import ConfigError

ROOT = Path(__file__).resolve().parents[1] / "experiments" / "reference"


@pytest.fixture()
def bundle(tmp_path: Path) -> Path:
    out = tmp_path / "runs"
    main(["run", str(ROOT / "fault_duplicate_completion.yaml"), "--out", str(out), "--quiet"])
    [path] = [p for p in out.iterdir() if p.is_dir()]
    return path


@pytest.fixture()
def diagnosed(bundle: Path) -> Path:
    assert main(["diagnose", str(bundle), "--json"]) == 0
    return bundle


def test_text_lists_actions_and_final_suspect(diagnosed, capsys):
    capsys.readouterr()
    assert main(["show", str(diagnosed), "--diagnosis"]) == 0
    out = capsys.readouterr().out
    assert "diagnosis confident" in out and "actions run)" in out
    assert "final suspect proc" in out and " -> " in out


def test_json_probabilities_chain(diagnosed, capsys):
    capsys.readouterr()
    assert main(["show", str(diagnosed), "--diagnosis", "--json"]) == 0
    trail = json.loads(capsys.readouterr().out)["diagnosis"]
    assert trail["status"] == "confident" and trail["suspect"]["subsystem"] == "proc"
    assert trail["experiments_run"] == len(trail["steps"]) >= 1
    last = trail["steps"][-1]
    assert last["suspect"] == "proc" and last["p_after"] > last["p_before"]
    assert last["p_after"] == pytest.approx(trail["suspect"]["probability"], abs=1e-4)


def test_without_flag_output_is_unchanged(diagnosed, capsys):
    capsys.readouterr()
    main(["show", str(diagnosed)])
    assert "diagnosis" not in capsys.readouterr().out
    main(["show", str(diagnosed), "--json"])
    assert "diagnosis" not in json.loads(capsys.readouterr().out)


def test_bundle_without_trail(bundle, capsys):
    assert diagnosis_trail(bundle) is None
    capsys.readouterr()
    assert main(["show", str(bundle), "--diagnosis"]) == 0
    assert "diagnosis none" in capsys.readouterr().out
    assert main(["show", str(bundle), "--diagnosis", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["diagnosis"] is None


@pytest.mark.parametrize("content", ["{not json", '{"status": "confident"}', '{"status":"x","prior":[],"posterior":[],"steps":[{}]}'])
def test_unreadable_trail_names_the_file(diagnosed, content):
    path = trail_path(diagnosed)
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError, match="diagnosis.json"):
        diagnosis_trail(diagnosed)
    assert main(["show", str(diagnosed), "--diagnosis"]) == 4
