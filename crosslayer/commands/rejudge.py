"""``crosslayer rejudge``: what would these contracts say about runs that are already recorded?

For a contract that is about to change. Nothing is run and no bundle is changed:
the contracts are evaluated again on the events in each bundle.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser("rejudge", help="evaluate changed contracts on recorded runs, and list the verdicts that differ")
    p.add_argument("bundles", type=Path, nargs="+", metavar="BUNDLE", help="bundle directories, or directories of bundles")
    p.add_argument("--contracts", type=Path, action="append", required=True, metavar="FILE", help="contract file; may be repeated")
    p.add_argument("--all", action="store_true",
                   help="also judge runs that had none of these contracts (default: a run that had at least one of them)")
    p.add_argument("--json", action="store_true", help="print one JSON document")
    p.set_defaults(func=run)


def _judge(bundle: Path, contracts: list[Any], every: bool) -> list[dict[str, Any]] | None:
    """One row per contract, or None if the run has nothing to do with them."""
    from crosslayer.core.artifacts.bundle import verify_bundle
    from crosslayer.core.artifacts.view import Malformed, read_view
    from crosslayer.core.contracts.evaluator import evaluate_contracts
    from crosslayer.core.errors import ConfigError
    from crosslayer.core.telemetry.store import iter_events

    if problems := verify_bundle(bundle):
        raise ConfigError("does not match its manifest: " + "; ".join(problems[:3]), location=str(bundle))
    try:
        view = read_view(bundle)
        before = {c.id: str(c.verdict) for c in view.contracts}
        if not every and not before.keys() & {c.id for c in contracts}:
            return None
        with (bundle / "normalized_events.jsonl").open(encoding="utf-8") as lines:
            results = evaluate_contracts(contracts, iter_events(lines, bundle / "normalized_events.jsonl"))
    except (Malformed, OSError, ValueError) as exc:
        raise ConfigError(f"cannot be read: {exc}", location=str(bundle)) from exc
    return [{"run_id": view.run_id, "experiment": view.experiment, "contract": r.contract.id, "before": before.get(r.contract.id),
             "after": str(r.verdict), "summary": r.summary} for r in results]


def run(args: argparse.Namespace) -> int:
    from crosslayer.core.contracts.loader import ensure_unique_ids, load_contracts_file
    from crosslayer.core.errors import ConfigError
    from crosslayer.core.results.index import find_bundles

    contracts = [c for path in args.contracts for c in load_contracts_file(path)]
    ensure_unique_ids(contracts)
    rows: list[dict[str, Any]] = []
    unreadable: list[str] = []
    judged = skipped = 0
    for bundle in [b for path in args.bundles for b in find_bundles(path)]:
        try:
            found = _judge(bundle, contracts, args.all)
        except ConfigError as exc:
            unreadable.append(str(exc))
            continue
        judged, skipped = judged + (found is not None), skipped + (found is None)
        rows += found or []
    if not judged and not unreadable:
        raise ConfigError("no run had any of these contracts; --all judges them anyway", location=str(args.bundles[0]))
    differ = [r for r in rows if r["before"] != r["after"] and (r["before"] is not None or r["after"] != "pass")]
    if args.json:
        print(json.dumps({"runs": judged, "skipped": skipped, "unreadable": unreadable, "changed": differ, "verdicts": rows}, indent=2))
    else:
        for r in differ:
            print(f"{(r['before'] or 'new').upper():>12} -> {r['after'].upper():<12} {r['contract']}  {r['experiment']}  {r['run_id']}\n{'':17}{r['summary']}")
        for problem in unreadable:
            print(f"unreadable  {problem}")
        print(f"{judged} run(s) judged, {len(differ)} verdict(s) differ" + (f"; {skipped} run(s) had none of these contracts" if skipped else ""))
    return 3 if unreadable else 1 if differ else 0
