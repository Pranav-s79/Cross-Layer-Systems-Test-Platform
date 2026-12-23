"""``crosslayer requirements``: which requirement is checked by which contract, and what the recorded runs say.

A requirement is an id in a small file; a contract names the ones it checks in its
``tags``, as ``req:ID``. Only runs that used the contract as it is now count.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

PREFIX = "req:"
ORDER = ("failing", "uncovered", "unproven", "verified")


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser("requirements", help="trace requirements to contracts and to the runs that prove them")
    p.add_argument("requirements", type=Path, metavar="REQUIREMENTS", help="YAML file: schema_version and requirements, a list of {id, title}")
    p.add_argument("--contracts", type=Path, action="append", required=True, metavar="FILE", help="contract file; may be repeated")
    p.add_argument("--runs", type=Path, action="append", default=[], metavar="DIR", help="bundles, or directories of bundles; may be repeated")
    p.add_argument("--json", action="store_true", help="print one JSON document")
    p.add_argument("--markdown", action="store_true", help="print a Markdown table")
    p.set_defaults(func=run)


def load_requirements(path: Path) -> dict[str, str]:
    from crosslayer.core.contracts.loader import read_document
    from crosslayer.core.errors import ConfigError

    doc = read_document(path)
    if not isinstance(doc, dict) or set(doc) != {"schema_version", "requirements"} or doc["schema_version"] != 1 or not isinstance(doc["requirements"], list):
        raise ConfigError("must have schema_version 1 and a list of requirements", location=str(path))
    found: dict[str, str] = {}
    for i, raw in enumerate(doc["requirements"]):
        loc = f"{path}: requirements[{i}]"
        if not isinstance(raw, dict) or set(raw) != {"id", "title"} or not all(isinstance(v, str) and v.strip() for v in raw.values()):
            raise ConfigError("must be {id, title}, both text", location=loc)
        if raw["id"] in found:
            raise ConfigError(f"{raw['id']!r} is listed twice", location=loc)
        found[raw["id"]] = raw["title"]
    return found


def _evidence(runs: list[Path], contracts: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], int]:
    """Per contract id: the verdict of each experiment's newest run, and what it has caught. And how many results
    were left out because the contract has changed since."""
    from crosslayer.core.artifacts.bundle import load_manifest, verify_bundle
    from crosslayer.core.artifacts.view import Malformed, read_view
    from crosslayer.core.contracts.versioning import SEMANTIC_FIELDS, changed_fields
    from crosslayer.core.errors import ConfigError
    from crosslayer.core.results.index import find_bundles

    views = []
    for bundle in [b for path in runs for b in find_bundles(path)]:
        if problems := verify_bundle(bundle):
            raise ConfigError("does not match its manifest: " + "; ".join(problems[:3]), location=str(bundle))
        try:
            views.append((read_view(bundle), bool(load_manifest(bundle).get("ground_truth"))))
        except Malformed as exc:
            raise ConfigError(f"cannot be read: {exc}", location=str(bundle)) from exc
    outdated = 0
    evidence: dict[str, dict[str, Any]] = {cid: {"clean": {}, "disturbed": {}} for cid in contracts}
    for view, labeled in sorted(views, key=lambda v: v[0].started_at):  # so that the newest run of an experiment wins
        for c in view.contracts:
            if c.id not in contracts:
                continue
            if c.parsed is None or changed_fields(c.parsed, contracts[c.id], SEMANTIC_FIELDS):
                outdated += 1
                continue
            evidence[c.id]["disturbed" if view.faults or labeled else "clean"][view.experiment] = {"verdict": str(c.verdict), "run_id": view.run_id}
    return evidence, outdated


def _status(checks: list[dict[str, Any]]) -> str:
    """``failing``: broken in a run without an injected fault. ``unproven``: some contract never passed, or could not be judged."""
    if not checks:
        return "uncovered"
    clean = [[r["verdict"] for r in c["clean"].values()] for c in checks]
    if any(v in ("fail", "error") for verdicts in clean for v in verdicts):
        return "failing"
    passed = all("pass" in verdicts + [r["verdict"] for r in c["disturbed"].values()] for verdicts, c in zip(clean, checks))
    return "verified" if passed and not any("inconclusive" in verdicts for verdicts in clean) else "unproven"


def run(args: argparse.Namespace) -> int:
    from crosslayer.core.contracts.loader import ensure_unique_ids, load_contracts_file
    from crosslayer.core.errors import ConfigError

    titles = load_requirements(args.requirements)
    loaded = [c for path in args.contracts for c in load_contracts_file(path)]
    ensure_unique_ids(loaded)
    checked_by: dict[str, list[str]] = defaultdict(list)
    for contract in loaded:
        for tag in contract.tags:
            if tag.startswith(PREFIX):
                if tag.removeprefix(PREFIX) not in titles:
                    raise ConfigError(f"tag {tag!r} names no requirement in {args.requirements}", location=f"{contract.origin}: {contract.id}")
                checked_by[tag.removeprefix(PREFIX)].append(contract.id)
    evidence, outdated = _evidence(args.runs, {c.id: c for c in loaded})
    rows = []
    for rid, title in titles.items():
        checks = [{"contract": cid, **evidence[cid],
                   "caught": sorted(name for name, r in evidence[cid]["disturbed"].items() if r["verdict"] == "fail")} for cid in checked_by[rid]]
        rows.append({"id": rid, "title": title, "status": _status(checks), "contracts": checks})
    counts = {status: sum(r["status"] == status for r in rows) for status in ORDER}
    if args.json:
        print(json.dumps({"counts": counts, "outdated_results": outdated, "requirements": rows}, indent=2))
    else:
        (_markdown if args.markdown else _text)(rows)
        print("\n" + ", ".join(f"{n} {status}" for status, n in counts.items() if n)
              + (f"; {outdated} result(s) left out because the contract has changed since" if outdated else ""))
    return 1 if counts["failing"] or counts["uncovered"] else 2 if counts["unproven"] else 0


def _cells(check: dict[str, Any]) -> tuple[str, str]:
    held = [f"{name} {r['verdict'].upper()}" for name, r in sorted(check["clean"].items())]
    held += [f"{name} PASS" for name, r in sorted(check["disturbed"].items()) if r["verdict"] == "pass"]
    return ", ".join(held) or "no run", ", ".join(check["caught"]) or "never seen to fail"


def _text(rows: list[dict[str, Any]]) -> None:
    for r in rows:
        print(f"{r['status'].upper():<10} {r['id']}  {r['title']}")
        for check in r["contracts"]:
            held, caught = _cells(check)
            print(f"{'':11}{check['contract']}\n{'':13}runs     {held}\n{'':13}catches  {caught}")


def _markdown(rows: list[dict[str, Any]]) -> None:
    def cell(text: str) -> str:
        return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ")

    print("| Requirement | Status | Contract | Runs | Injected faults it caught |\n|---|---|---|---|---|")
    for r in rows:
        for check in r["contracts"] or [None]:
            held, caught = _cells(check) if check else ("", "")
            print(f"| {cell(r['id'])}: {cell(r['title'])} | {r['status']} | {cell(check['contract']) if check else 'none'} | {cell(held)} | {cell(caught)} |")
