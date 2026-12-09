"""A bundle's diagnosis trail (``<bundle>.diagnosis/diagnosis.json``) as a short summary.

``crosslayer diagnose`` writes the trail next to the bundle; ``show --diagnosis``
reads it back without running anything. Generic: only the trail file is read.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from crosslayer.core.errors import ConfigError

TRAIL_FILE = "diagnosis.json"
_SUFFIX = ".diagnosis"


def trail_path(bundle: Path) -> Path:
    return bundle.with_name(bundle.name + _SUFFIX) / TRAIL_FILE


def _prob(dist: list[dict[str, Any]], suspect: str) -> float:
    return next((float(r["probability"]) for r in dist if r["subsystem"] == suspect), 0.0)


def diagnosis_trail(bundle: Path) -> dict[str, Any] | None:
    """Summary of the bundle's diagnosis, or None when ``diagnose`` was never run on it.

    Each step gives the action, its verdict and outcome, and the probability of
    the suspect it left on top before and after the step. A trail that exists
    but cannot be read raises ``ConfigError`` naming the file.
    """
    path = trail_path(bundle)
    if not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        prior, posterior = doc["prior"], doc["posterior"]
        raw_steps = doc["steps"]
        status = doc["status"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ConfigError(f"{path}: unreadable diagnosis trail ({type(exc).__name__}: {exc})") from exc
    steps = []
    before = prior
    try:
        for step in raw_steps:
            after = step["posterior"]
            top = after[0]["subsystem"]
            steps.append({
                "action": step["action"], "verdict": step["verdict"], "outcome": step.get("outcome"),
                "expected_gain_bits": step["expected_gain_bits"], "suspect": top,
                "p_before": _prob(before, top), "p_after": _prob(after, top),
            })
            before = after
        suspect = posterior[0] if posterior else None
    except (KeyError, IndexError, TypeError) as exc:
        raise ConfigError(f"{path}: malformed diagnosis step ({type(exc).__name__}: {exc})") from exc
    return {
        "status": status, "reason": doc.get("reason", ""), "mode": doc.get("mode"),
        "experiments_run": len(steps), "actions_available": len(doc.get("actions", [])),
        "prior": prior[:3], "posterior": posterior[:3], "steps": steps,
        "suspect": suspect,
    }


def render_diagnosis_trail(trail: dict[str, Any] | None) -> str:
    if trail is None:
        return "diagnosis none (run `crosslayer diagnose` on this bundle to write a trail)"
    lines = [f"diagnosis {trail['status']}" + (f": {trail['reason']}" if trail["reason"] else "")
             + f" ({trail['experiments_run']} of {trail['actions_available']} actions run)"]
    for i, s in enumerate(trail["steps"], start=1):
        lines.append(f"  {i}. {s['action']:<22} {s['verdict'].upper():<6} outcome {s['outcome'] or '-':<10} "
                     f"{s['suspect']} {s['p_before']:.2f} -> {s['p_after']:.2f}")
    if trail["suspect"]:
        lines.append(f"  final suspect {trail['suspect']['subsystem']} p={trail['suspect']['probability']:.2f}")
    return "\n".join(lines)
