"""``crosslayer merge``: one result from the outputs of every ``--shard`` of a suite or campaign."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    from crosslayer.cli import add_report_args, _rate

    merge = sub.add_parser("merge", help="combine the outputs of every --shard of a suite or mutation campaign")
    merge.add_argument("outputs", type=Path, nargs="+", metavar="DIR",
                       help="shard output directories, or directories that contain them")
    merge.add_argument("--out", type=Path, default=Path("runs"), help="where the merged output goes (default: runs/)")
    merge.add_argument("--min-score", type=_rate, metavar="R",
                       help="campaigns: exit 1 if the merged mutation score is below R (0-1)")
    add_report_args(merge)
    merge.add_argument("--json", action="store_true", help="print one JSON document")
    merge.set_defaults(func=_cmd_merge)


def _cmd_merge(args: argparse.Namespace) -> int:
    from crosslayer.cli import check_report_paths, report_campaign, report_suite
    from crosslayer.core.errors import ConfigError
    from crosslayer.core.orchestrator.shard import load_shards

    shards = load_shards(args.outputs)
    if not args.json:
        print(f"merge     {len(shards)} shards of {shards[0].kind} {shards[0].doc[shards[0].kind]}")
    if shards[0].kind == "campaign":
        from crosslayer.core.mutation.campaign import merge_campaigns

        if args.junit or args.summary_json or args.summary_md:
            raise ConfigError("--junit, --summary-json and --summary-md are for suites")
        return report_campaign(merge_campaigns(shards, args.out), args)
    if args.min_score is not None:
        raise ConfigError("--min-score is for mutation campaigns")
    from crosslayer.core.orchestrator.merge import merge_suites
    from crosslayer.core.orchestrator.suite import render_suite_summary

    check_report_paths(args)
    outcome = merge_suites(shards, args.out)
    seconds = max(float(s.record.get("seconds") or 0) for s in shards)  # the machines ran side by side
    if args.json:
        doc = json.loads(render_suite_summary(outcome, seconds))
        report_suite(outcome, seconds, args, quiet=True)
        print(json.dumps(doc, indent=2))
        return 0 if outcome.passed else 1
    for r in outcome.results:
        if r.status not in ("met", "skipped"):
            detail = r.explain() if r.status == "unmet" else f"blocked by {', '.join(r.blocked_by)}" if r.blocked_by else ""
            print(f"  {r.status.upper():<8} {r.entry.id:<24} {detail}")
    return report_suite(outcome, seconds, args)
