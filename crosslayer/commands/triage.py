"""``crosslayer triage``: which failing runs are the same fault?"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from crosslayer.core.errors import ConfigError
from crosslayer.core.results.index import DEFAULT_DB


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser("triage", help="group failing runs that look like the same fault, with the reason for each group")
    p.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"index file (default: {DEFAULT_DB})")
    p.add_argument("--experiment", metavar="NAME", help="only this experiment")
    p.add_argument("--new-since", metavar="DATE",
                   help="mark groups first seen on or after this date (YYYY-MM-DD or ISO date-time) and list them first")
    p.add_argument("--score", action="store_true",
                   help="also measure the groups against the runs' fault labels: purity, and groups per fault")
    p.add_argument("--json", action="store_true", help="print one JSON document")
    p.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    from crosslayer.core.results.index import RunIndex, parse_since
    from crosslayer.core.results.triage import group_failures, render, score

    since = parse_since(args.new_since) if args.new_since else None
    with RunIndex(args.db) as index:
        runs = index.runs(experiment=args.experiment)
    if not runs:
        raise ConfigError("no runs in the index" + (f" for experiment {args.experiment!r}" if args.experiment else ""),
                          location=str(args.db))
    groups = group_failures(runs, new_since=since)
    ungrouped = sum(r["verdict"] == "inconclusive" for r in runs)
    measured = score(runs, [g.runs for g in groups]) if args.score else None
    if args.json:
        print(json.dumps({"failing_runs": sum(g.size for g in groups), "inconclusive_runs": ungrouped, "new_since": since,
                          "groups": [g.to_dict() for g in groups], **({"score": measured} if measured else {})}, indent=2))
        return 0
    print(render(groups, ungrouped=ungrouped))
    if measured:
        if measured["purity"] is None:
            print("score     no failing run carries a fault label")
        else:
            print(f"score     purity {measured['purity']:.1%} over {measured['labeled_runs']} labeled run(s); "
                  f"{measured['faults']} fault(s) in {measured['groups']} group(s), "
                  f"{measured['mean_groups_per_fault']:.2f} per fault on average, {measured['max_groups_per_fault']} at most")
    return 0
