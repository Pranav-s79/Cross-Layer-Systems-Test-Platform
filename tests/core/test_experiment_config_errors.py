"""Experiment config errors must name the offending key so messages stay actionable."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from crosslayer.core.errors import ConfigError
from crosslayer.core.orchestrator.experiment import parse_experiment

VALID = {"schema_version": 1, "name": "demo", "adapter": "sensor-pipeline", "seed": 1}
INLINE_OK = {
    "id": "a.b", "title": "T", "owner": "o", "source": "x", "destination": "y",
    "rule": {"kind": "invariant", "select": {"event_type": "x"}, "expect": "True"},
}


def _with(**changes):
    doc = copy.deepcopy(VALID)
    doc.update(changes)
    return doc


def _parse(doc, base: Path):
    return parse_experiment(doc, base_dir=base, source="exp.yaml")


def test_valid_baseline_parses(tmp_path):
    cfg = _parse(_with(contracts=[INLINE_OK], faults=["drop", {"name": "delay", "params": {"ms": 3}}]), tmp_path)
    assert cfg.name == "demo"
    assert [f.name for f in cfg.faults] == ["drop", "delay"]


@pytest.mark.parametrize(
    "changes, key",
    [
        ({"name": "  "}, "name"),
        ({"adapter": 5}, "adapter"),
        ({"seed": -1}, "seed"),
        ({"seed": True}, "seed"),
        ({"seed": 1.5}, "seed"),
        ({"timeout_s": 0}, "timeout_s"),
        ({"timeout_s": "10"}, "timeout_s"),
        ({"parameters": [1]}, "parameters"),
        ({"include_adapter_contracts": "yes"}, "include_adapter_contracts"),
        ({"description": 3}, "description"),
        ({"base_dir": 3}, "base_dir"),
        ({"faults": "drop"}, "faults"),
        ({"faults": [5]}, "faults[0]"),
        ({"faults": ["drop", {"name": "x", "params": 3}]}, "faults[1]"),
        ({"faults": [{"name": "x", "extra": 1}]}, "faults[0]"),
        ({"contracts": "c.yaml"}, "contracts"),
        ({"contracts": [5]}, "contracts[0]"),
        ({"contracts": ["missing.yaml"]}, "contracts[0]"),
        ({"inputs": "a.log"}, "inputs"),
        ({"inputs": [1]}, "inputs"),
        ({"inputs": ["absent.log"]}, "inputs"),
        ({"ground_truth": "x"}, "ground_truth"),
        ({"ground_truth": {"subsystem": "s", "bogus": 1}}, "ground_truth"),
        ({"ground_truth": {"interface": "i"}}, "ground_truth.subsystem"),
        ({"ground_truth": {"subsystem": "s", "note": ""}}, "ground_truth.note"),
        ({"schema_version": 99}, "schema_version"),
    ],
)
def test_field_errors_name_the_key(changes, key, tmp_path):
    with pytest.raises(ConfigError) as info:
        _parse(_with(**changes), tmp_path)
    assert info.value.location is not None
    assert key in info.value.location


@pytest.mark.parametrize(
    "doc, text",
    [
        ("not a mapping", "must be a mapping"),
        ({"schema_version": 1, "name": "x"}, "missing required keys ['adapter', 'seed']"),
        (_with(unexpected=1), "unknown keys ['unexpected']"),
    ],
)
def test_document_level_errors(doc, text, tmp_path):
    with pytest.raises(ConfigError, match=text.replace("[", r"\[").replace("]", r"\]")) as info:
        _parse(doc, tmp_path)
    assert info.value.location == "exp.yaml"
