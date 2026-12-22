"""Compare two run bundles: regression detection and repeatability checks."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from crosslayer.core.artifacts.bundle import load_json, load_manifest
from crosslayer.core.artifacts.contract_detail import contract_detail
from crosslayer.core.telemetry.store import canonical_json

REGRESSION_CHANGES = frozenset({"regression", "lost_coverage"})
CHANGE_MODES = ("verdict", "any")


def classify(baseline: str | None, candidate: str | None) -> str:
    if baseline is None:
        return "added"
    if candidate is None:
        return "removed"
    if baseline == candidate:
        return "unchanged"
    if baseline == "pass" and candidate in ("fail", "error"):
        return "regression"
    if baseline == "pass":
        return "lost_coverage"  # was verified, now inconclusive or skipped
    if candidate == "pass" and baseline in ("fail", "error"):
        return "fixed"
    if candidate == "pass":
        return "gained_coverage"  # was inconclusive or skipped, now verified
    return "changed"


@dataclass
class ContractDelta:
    contract_id: str
    baseline: str | None
    candidate: str | None
    change: str
    contract_changed: bool = False
    """The contract's definition differs between the two runs, so a verdict
    change may come from editing the contract rather than from the system."""
    baseline_version: int | None = None
    candidate_version: int | None = None
    baseline_violations: int | None = None
    candidate_violations: int | None = None
    explanation: dict[str, Any] | None = None
    """With ``--explain``: each side's summary and first finding (evidence resolved to raw lines)."""


@dataclass
class Comparison:
    baseline_run: str
    candidate_run: str
    baseline_verdict: str
    candidate_verdict: str
    same_config: bool
    same_seed: bool
    fingerprint_match: bool
    deltas: list[ContractDelta] = field(default_factory=list)

    @property
    def regressions(self) -> list[ContractDelta]:
        return [d for d in self.deltas if d.change in REGRESSION_CHANGES]

    def changed(self, mode: str = "verdict") -> bool:
        """Whether the candidate differs from the baseline.

        ``verdict``: some contract's verdict differs (a contract present on one side only counts).
        ``any``: also the run verdict, a contract's violation count, or the event fingerprint.
        """
        if mode not in CHANGE_MODES:
            raise ValueError(f"unknown change mode {mode!r}; expected one of {', '.join(CHANGE_MODES)}")
        if any(d.change != "unchanged" for d in self.deltas):
            return True
        if mode == "verdict":
            return False
        return (
            self.baseline_verdict != self.candidate_verdict
            or not self.fingerprint_match
            or any(d.baseline_violations != d.candidate_violations for d in self.deltas)
        )

    def to_dict(self, change_mode: str | None = None) -> dict[str, Any]:
        doc = self._to_dict()
        if change_mode is not None:
            doc["changed"] = self.changed(change_mode)
        return doc

    def _to_dict(self) -> dict[str, Any]:
        return {
            "baseline_run": self.baseline_run,
            "candidate_run": self.candidate_run,
            "baseline_verdict": self.baseline_verdict,
            "candidate_verdict": self.candidate_verdict,
            "same_config": self.same_config,
            "same_seed": self.same_seed,
            "fingerprint_match": self.fingerprint_match,
            "regressions": len(self.regressions),
            "deltas": [
                {k: v for k, v in d.__dict__.items() if k != "explanation" or v is not None} for d in self.deltas
            ],
        }


def _violations(result: dict[str, Any]) -> int:
    """All violations. A bundle stores the first 50 findings of each kind, but the rule counted every one."""
    stored = sum(1 for f in result.get("findings", []) if f.get("kind") == "violation")
    counted = result.get("stats", {}).get("violations")
    return counted if isinstance(counted, int) else stored


def _contracts(bundle_dir: Path) -> dict[str, dict[str, Any]]:
    doc = load_json(bundle_dir, "contracts.json")
    return {
        item["result"]["contract_id"]: {
            "verdict": item["result"]["verdict"],
            "version": item["result"].get("version"),
            "violations": _violations(item["result"]),
            "definition": canonical_json(item.get("definition")),
        }
        for item in doc["contracts"]
    }


def compare_bundles(baseline_dir: Path, candidate_dir: Path) -> Comparison:
    base = load_manifest(baseline_dir)
    cand = load_manifest(candidate_dir)
    before = _contracts(baseline_dir)
    after = _contracts(candidate_dir)
    deltas = []
    for cid in sorted(before.keys() | after.keys()):
        b, a = before.get(cid), after.get(cid)
        bv, av = (b or {}).get("verdict"), (a or {}).get("verdict")
        deltas.append(ContractDelta(
            cid, bv, av, classify(bv, av),
            contract_changed=bool(b and a and b["definition"] != a["definition"]),
            baseline_version=(b or {}).get("version"),
            candidate_version=(a or {}).get("version"),
            baseline_violations=(b or {}).get("violations"),
            candidate_violations=(a or {}).get("violations"),
        ))
    return Comparison(
        baseline_run=base["run_id"],
        candidate_run=cand["run_id"],
        baseline_verdict=base["verdict"],
        candidate_verdict=cand["verdict"],
        same_config=base["config_hash"] == cand["config_hash"],
        same_seed=base["experiment"]["seed"] == cand["experiment"]["seed"],
        fingerprint_match=base["events"]["fingerprint"] == cand["events"]["fingerprint"],
        deltas=deltas,
    )


def _side(bundle: Path, contract_id: str, verdict: str | None) -> dict[str, Any] | None:
    """One bundle's view of a contract: verdict, summary and the first finding, or None if absent."""
    if verdict is None:
        return None
    detail = contract_detail(bundle, contract_id, limit=1)
    return {
        "verdict": detail["verdict"],
        "summary": detail["summary"],
        "error": detail["error"],
        "finding_count": detail["finding_count"],
        "first_finding": detail["findings"][0] if detail["findings"] else None,
    }


def explain_comparison(comparison: Comparison, baseline_dir: Path, candidate_dir: Path) -> None:
    """Attach an ``explanation`` to every delta whose verdict changed.

    Each side carries the contract's summary and first finding with its evidence resolved to the
    raw log line (or event attributes), read from the bundles only. A contract absent from one
    bundle has ``None`` for that side.
    """
    for d in comparison.deltas:
        if d.change == "unchanged":
            continue
        d.explanation = {
            "baseline": _side(baseline_dir, d.contract_id, d.baseline),
            "candidate": _side(candidate_dir, d.contract_id, d.candidate),
        }


def _render_side(label: str, side: dict[str, Any] | None) -> list[str]:
    if side is None:
        return [f"     {label}: (contract not in this bundle)"]
    lines = [f"     {label}: {side['verdict'].upper()}  {side['summary']}"]
    if side["error"]:
        lines.append(f"       error: {side['error']}")
    f = side["first_finding"]
    if f is None:
        lines.append("       no findings")
        return lines
    more = side["finding_count"] - 1
    suffix = f"  (+{more} more)" if more > 0 else ""
    lines.append(f"       first finding: t={f['timestamp_ns']} ns  {f['message']}{suffix}")
    for e in f["evidence"]:
        lines.append(f"       event {e['event_id']} ({e['event_type']}, {e['subsystem']}, t={e['timestamp_ns']} ns)")
        if e["raw_line"] is not None:
            lines.append(f"         {e['raw_artifact_ref']}")
            lines.append(f"         | {e['raw_line']}")
        elif e.get("attributes"):
            lines.append(f"         attributes {json.dumps(e['attributes'], sort_keys=True)}")
    return lines


def render_comparison(comparison: Comparison) -> str:
    c = comparison
    lines = [
        f"baseline  {c.baseline_run}  verdict={c.baseline_verdict}",
        f"candidate {c.candidate_run}  verdict={c.candidate_verdict}",
        f"same config: {c.same_config}   same seed: {c.same_seed}   identical event stream: {c.fingerprint_match}",
        "",
    ]
    width = max((len(d.contract_id) for d in c.deltas), default=8)
    for d in c.deltas:
        marker = "!!" if d.change in REGRESSION_CHANGES else "  "
        note = ""
        if d.contract_changed:
            note = f"  [contract changed: v{d.baseline_version} -> v{d.candidate_version}]"
        lines.append(
            f"{marker} {d.contract_id:<{width}}  {str(d.baseline):<12} -> {str(d.candidate):<12} {d.change}{note}"
        )
        if d.explanation is not None:
            lines.extend(_render_side("baseline ", d.explanation["baseline"]))
            lines.extend(_render_side("candidate", d.explanation["candidate"]))
    lines.append("")
    lines.append(f"{len(c.regressions)} regression(s)")
    changed = [d.contract_id for d in c.deltas if d.contract_changed]
    if changed:
        lines.append(f"{len(changed)} contract(s) changed between the runs; their verdict changes may not be system changes")
    return "\n".join(lines)
