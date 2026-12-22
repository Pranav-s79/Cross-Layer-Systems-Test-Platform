"""One contract's full result from a bundle, with evidence resolved to raw text.

Generic: it reads only ``contracts.json`` and ``normalized_events.jsonl``. Each
evidence reference is resolved to the raw artifact line it came from, or, when
the event has no raw line (a derived event), to the event's attributes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from crosslayer.core.artifacts.bundle import load_json
from crosslayer.core.artifacts.first_failure import evidence_line
from crosslayer.core.errors import ConfigError


def contract_ids(bundle: Path) -> list[str]:
    doc = load_json(bundle, "contracts.json")
    return [item["result"]["contract_id"] for item in doc["contracts"]]


def _events_by_id(bundle: Path, wanted: set[str]) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    if not wanted:
        return found
    try:
        with (bundle / "normalized_events.jsonl").open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if event.get("event_id") in wanted:
                    found[event["event_id"]] = event
                    if len(found) == len(wanted):
                        break
    except OSError:
        pass
    return found


def contract_detail(bundle: Path, contract_id: str, limit: int | None = None) -> dict[str, Any]:
    """The named contract's result; ``limit`` caps the findings listed (``None`` lists all).

    Raises ``ConfigError`` naming the bundle's contract ids when ``contract_id`` is not one of them.
    """
    doc = load_json(bundle, "contracts.json")
    for item in doc["contracts"]:
        if item["result"]["contract_id"] == contract_id:
            break
    else:
        ids = ", ".join(contract_ids(bundle)) or "(none)"
        raise ConfigError(f"no contract {contract_id!r} in this bundle; contracts: {ids}", location=str(bundle))
    result, definition = item["result"], item.get("definition", {})
    findings = result.get("findings", [])
    shown = findings if limit is None else findings[: max(limit, 0)]
    wanted = {e["event_id"] for f in shown for e in f.get("evidence", [])}
    events = _events_by_id(bundle, wanted)
    out_findings = []
    for f in shown:
        evidence = []
        for e in f.get("evidence", []):
            raw = evidence_line(bundle, e.get("raw_artifact_ref"))
            entry = {k: e.get(k) for k in ("event_id", "event_type", "subsystem", "timestamp_ns", "raw_artifact_ref")}
            entry["raw_line"] = raw
            if raw is None:
                entry["attributes"] = (events.get(e["event_id"]) or {}).get("attributes", {})
            evidence.append(entry)
        out_findings.append({"kind": f.get("kind"), "message": f.get("message"),
                             "timestamp_ns": f.get("timestamp_ns"), "details": f.get("details", {}),
                             "evidence": evidence})
    return {
        "contract_id": contract_id,
        "title": result.get("title") or definition.get("title"),
        "verdict": result["verdict"],
        "severity": result.get("severity"),
        "owner": result.get("owner"),
        "boundary": f"{result.get('source')} -> {result.get('destination')}",
        "rule_kind": result.get("rule_kind"),
        "summary": result.get("summary", ""),
        "error": result.get("error"),
        "missing_evidence": result.get("missing_evidence", []),
        "stats": result.get("stats", {}),
        "finding_count": len(findings),
        "findings": out_findings,
    }


def render_contract_detail(detail: dict[str, Any]) -> str:
    lines = [f"contract  {detail['contract_id']}",
             f"title     {detail['title']}",
             f"verdict   {detail['verdict'].upper()}",
             f"severity  {detail['severity']}   owner {detail['owner']}   boundary {detail['boundary']}",
             f"summary   {detail['summary']}"]
    if detail["error"]:
        lines.append(f"error     {detail['error']}")
    if detail["missing_evidence"]:
        lines.append(f"missing   {json.dumps(detail['missing_evidence'])}")
    for key, value in detail["stats"].items():
        lines.append(f"  stat    {key} = {value}")
    shown = detail["findings"]
    if shown:
        lines.append("")
        lines.append(f"findings ({len(shown)} of {detail['finding_count']}):")
    for n, f in enumerate(shown, start=1):
        lines.append(f"  {n}. [{f['kind']}] t={f['timestamp_ns']} ns  {f['message']}")
        if f["details"]:
            lines.append(f"     details {json.dumps(f['details'], sort_keys=True)}")
        for e in f["evidence"]:
            lines.append(f"     event {e['event_id']} ({e['event_type']}, {e['subsystem']}, t={e['timestamp_ns']} ns)")
            if e["raw_line"] is not None:
                lines.append(f"       {e['raw_artifact_ref']}")
                lines.append(f"       | {e['raw_line']}")
            elif e.get("attributes"):
                lines.append(f"       attributes {json.dumps(e['attributes'], sort_keys=True)}")
    if detail["finding_count"] > len(shown):
        lines.append(f"  ... {detail['finding_count'] - len(shown)} more (raise --limit)")
    return "\n".join(lines)
