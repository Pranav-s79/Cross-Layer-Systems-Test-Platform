"""Scores of a mutation campaign, computed only from its per-mutant records.

Every rate is reported with its denominator, and nothing leaves the
denominator silently: mutants are excluded only if the compiler rejected
them (``stillborn``), they built to exactly the original artifact
(``identical``), or they were reviewed and recorded as undetectable
(``equivalent``, also reported without that exclusion as
``score_unreviewed``). Neither an INCONCLUSIVE run nor a harness ``error`` is
a detection, and both stay in the denominator.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Mapping, Sequence

STATUSES = ("killed", "timeout", "survived", "inconclusive", "stillborn", "identical", "equivalent", "error")
DETECTED = frozenset({"killed", "timeout"})
EXCLUDED = frozenset({"stillborn", "identical", "equivalent"})


def _rate(detected: int, valid: int) -> float | None:
    return detected / valid if valid else None  # not rounded: a gate at 1.0 must not pass with a mutant missed


def _group(mutants: Sequence[Mapping[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for name in sorted({str(m[key] or "unlabeled") for m in mutants}):
        members = [m for m in mutants if str(m[key] or "unlabeled") == name and m["status"] not in EXCLUDED]
        detected = sum(m["status"] in DETECTED for m in members)
        out[name] = {"valid": len(members), "detected": detected, "score": _rate(detected, len(members))}
    return out


def localized(mutants: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Killed mutants with a labeled location. One that got no ranking at all is a miss, not an exclusion."""
    return [m for m in mutants if m["status"] == "killed" and m["subsystem"] and m["localization"] is not None]


def summarize(mutants: Sequence[Mapping[str, Any]], battery: Sequence[str],
              contracts: Sequence[str] = ()) -> dict[str, Any]:
    """``contracts`` lists every contract evaluated, so one that detected nothing shows as zero."""
    counts = Counter(m["status"] for m in mutants)
    valid = [m for m in mutants if m["status"] not in EXCLUDED]
    detected = sum(m["status"] in DETECTED for m in valid)
    effect = {c: {"detects": 0, "only": 0} for c in sorted({*contracts, *(c for m in mutants for c in m["contracts"])})}
    for m in mutants:
        for c in m["contracts"]:
            effect[c]["detects"] += 1
            effect[c]["only"] += len(m["contracts"]) == 1
    scored = localized(mutants)
    confident = [m for m in scored if m["localization"]["status"] == "confident"]
    diagnosed = [m for m in scored if m["diagnosis"]]
    return {
        "counts": {s: counts.get(s, 0) for s in STATUSES},
        "valid": len(valid),
        "detected": detected,
        "score": _rate(detected, len(valid)),
        "score_unreviewed": _rate(detected, len(valid) + counts.get("equivalent", 0)),
        "by_operator": _group(mutants, "operator"),
        "by_subsystem": _group(mutants, "subsystem"),
        "by_battery": {b: sum(m["killed_by"] == b for m in mutants) for b in battery},
        "contracts": effect,
        "localization": {
            "scored": len(scored),
            "top1": sum(m["rank"] == 1 for m in scored),
            "top3": sum(m["rank"] is not None and m["rank"] <= 3 for m in scored),
            "confident": len(confident),
            "confident_right": sum(m["rank"] == 1 for m in confident),
        },
        "diagnosis": {
            "scored": len(diagnosed),
            "top1_before": sum(m["rank"] == 1 for m in diagnosed),
            "top1_after": sum(m["diagnosis"]["top"] == m["subsystem"] for m in diagnosed),
            "experiments_run": sum(m["diagnosis"]["experiments_run"] for m in diagnosed),
        } if diagnosed else None,
    }
