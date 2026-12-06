"""Render a run bundle as Prometheus text exposition (version 0.0.4).

Every sample carries the labels ``experiment``, ``seed`` and ``config_hash``;
per-contract samples add ``contract``, ``severity`` and ``owner``. The text can
be scraped from a file by node-exporter's textfile collector.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from crosslayer.core.artifacts.bundle import load_json, load_manifest
from crosslayer.core.errors import ConfigError

_METRIC_NAME = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*$")
_LABEL_NAME = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")

# name -> (type, help); every metric the exporter can emit
_METRICS: dict[str, tuple[str, str]] = {
    "crosslayer_run_pass": ("gauge", "1 if the run verdict is pass, else 0."),
    "crosslayer_contract_pass": ("gauge", "1 if the contract verdict is pass, else 0."),
    "crosslayer_contract_violations": ("gauge", "Violations the contract reported."),
    "crosslayer_events": ("gauge", "Normalized events in the run."),
    "crosslayer_stage_seconds": ("gauge", "Wall-clock seconds of a runner stage."),
    "crosslayer_localization_top_probability": (
        "gauge", "Probability of the most likely fault location (failing runs only)."),
}


def escape_label_value(value: str) -> str:
    """Escape a label value as the exposition format requires."""
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def format_sample(name: str, labels: dict[str, str], value: float | int) -> str:
    """One sample line; metric and label names are validated, values escaped."""
    if not _METRIC_NAME.match(name):
        raise ConfigError(f"invalid metric name {name!r}")
    parts = []
    for key, val in labels.items():
        if not _LABEL_NAME.match(key) or key.startswith("__"):
            raise ConfigError(f"invalid label name {key!r} on metric {name}")
        parts.append(f'{key}="{escape_label_value(str(val))}"')
    number = str(value) if isinstance(value, int) else repr(float(value))
    return f"{name}{{{','.join(parts)}}} {number}" if parts else f"{name} {number}"


def render_metrics(bundle_dir: Path) -> str:
    """The bundle's verdicts and numbers as exposition text."""
    manifest = load_manifest(bundle_dir)
    try:
        contracts = [item["result"] for item in load_json(bundle_dir, "contracts.json")["contracts"]]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ConfigError(f"unreadable contracts.json: {exc}", location=str(bundle_dir)) from exc
    experiment = manifest.get("experiment") or {}
    seed = experiment.get("seed")
    base = {
        "experiment": str(experiment.get("name") or ""),
        "seed": "" if seed is None else str(seed),
        "config_hash": str(manifest.get("config_hash") or ""),
    }
    samples: dict[str, list[str]] = {name: [] for name in _METRICS}

    def add(name: str, labels: dict[str, str], value: float | int) -> None:
        samples[name].append(format_sample(name, {**base, **labels}, value))

    add("crosslayer_run_pass", {}, 1 if manifest.get("verdict") == "pass" else 0)
    for r in contracts:
        labels = {"contract": str(r["contract_id"]), "severity": str(r.get("severity") or ""),
                  "owner": str(r.get("owner") or "")}
        add("crosslayer_contract_pass", labels, 1 if r.get("verdict") == "pass" else 0)
        add("crosslayer_contract_violations", labels,
            sum(1 for f in r.get("findings", []) if f.get("kind") == "violation"))
    count = (manifest.get("events") or {}).get("count")
    if isinstance(count, int):
        add("crosslayer_events", {}, count)
    for stage, seconds in sorted(_read(bundle_dir, "timings.json").get("stages", {}).items()):
        if isinstance(seconds, (int, float)):
            add("crosslayer_stage_seconds", {"stage": str(stage)}, seconds)
    hypotheses = _read(bundle_dir, "localization.json").get("hypotheses") or []
    if hypotheses and isinstance(hypotheses[0].get("probability"), (int, float)):
        add("crosslayer_localization_top_probability", {}, hypotheses[0]["probability"])

    lines: list[str] = []
    for name, (kind, text) in _METRICS.items():
        if samples[name]:
            lines += [f"# HELP {name} {text}", f"# TYPE {name} {kind}", *samples[name]]
    return "\n".join(lines) + "\n"


def write_metrics(text: str, out: Path) -> None:
    """Write atomically (temp file, then rename) so a collector never reads half a file."""
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=out.parent, prefix=f".{out.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
            os.replace(tmp, out)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    except OSError as exc:
        raise ConfigError(f"cannot write metrics: {exc}", location=str(out)) from exc


def _read(bundle_dir: Path, name: str) -> dict[str, Any]:
    """An optional JSON object of the bundle; absent or unreadable gives {}."""
    path = bundle_dir / name
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}
