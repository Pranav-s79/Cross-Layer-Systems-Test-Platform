"""JUnit XML for a mutation campaign, so a CI dashboard shows one test per mutant.

A mutant is a test the battery should pass by catching it. ``killed`` and
``timeout`` mutants are detections and pass. ``survived`` and ``inconclusive``
mutants were not detected and are failures, as they are in the score. ``error``
means the harness could not judge the mutant. ``stillborn``, ``identical`` and
``equivalent`` mutants are excluded from the score and are written as skipped.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any, Mapping

from crosslayer.core.mutation.score import DETECTED, EXCLUDED


def _detail(m: Mapping[str, Any]) -> str:
    lines = [f"{m['file']}:{m['line']}:{m['column']}  {m['description']}"]
    if m.get("source_line"):
        lines.append(f"    {m['source_line'].strip()}")
    lines.append(f"    {m['original']!r} -> {m['replacement']!r}")
    if m.get("note"):
        lines.append(f"note: {m['note']}")
    return "\n".join(lines)


def render_junit(results: Mapping[str, Any]) -> str:
    """The campaign's per-mutant records as one ``<testsuite>``."""
    suite = ET.Element("testsuite", name=f"mutation.{results['campaign']}")
    counts = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    duration = 0.0
    for m in results["mutants"]:
        counts["tests"] += 1
        duration += m.get("duration_s") or 0.0
        case = ET.SubElement(suite, "testcase", classname=results["campaign"], name=m["id"],
                             time=f"{m.get('duration_s') or 0.0:.3f}")
        status = m["status"]
        if status in DETECTED:
            continue
        if status in EXCLUDED:
            counts["skipped"] += 1
            node = ET.SubElement(case, "skipped", message=f"{status.upper()}: excluded from the score")
        elif status == "error":
            counts["errors"] += 1
            node = ET.SubElement(case, "error", message=f"ERROR: {m['id']} could not be judged: {m.get('note')}"[:500])
        else:
            counts["failures"] += 1
            word = "survived the battery" if status == "survived" else "was inconclusive, so it was not detected"
            node = ET.SubElement(case, "failure", message=f"{status.upper()}: mutant {m['id']} {word}"[:500])
        node.text = _detail(m)
    suite.set("time", f"{duration:.3f}")
    for key, count in counts.items():
        suite.set(key, str(count))
    ET.indent(suite)
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(suite, encoding="unicode") + "\n"
