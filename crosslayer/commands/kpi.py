"""``crosslayer kpi``: did a build make a measured number worse, or is it noise?"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from crosslayer.core.errors import ConfigError
from crosslayer.core.results.index import DEFAULT_DB
from crosslayer.core.results.kpi import DEFAULT_ALPHA, DEFAULT_MIN_CHANGE

_EXIT = {"ok": 0, "regression": 1, "inconclusive": 2}


def _fraction(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = -1.0
    if not 0 <= value < float("inf"):
        raise argparse.ArgumentTypeError(f"expected a non-negative number, got {text!r}")
    return value


def _alpha(text: str) -> float:
    value = _fraction(text)
    if not 0 < value < 1:
        raise argparse.ArgumentTypeError(f"expected a number between 0 and 1, got {text!r}")
    return value


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser("kpi", help="test each KPI of the newest build against a baseline build (exit 1 on a regression, "
                                   "2 if any could not be judged)")
    p.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"index file (default: {DEFAULT_DB})")
    p.add_argument("--experiment", metavar="NAME", help="only this experiment")
    p.add_argument("--contract", metavar="ID", help="only this contract's KPIs")
    p.add_argument("--baseline", metavar="BUILD", help="build to compare with (default: the oldest of each experiment)")
    p.add_argument("--candidate", metavar="BUILD", help="build to judge (default: the newest of each experiment)")
    p.add_argument("--min-change", type=_fraction, default=DEFAULT_MIN_CHANGE, metavar="R",
                   help="smallest change that matters, as a fraction of the baseline median "
                        f"(default {DEFAULT_MIN_CHANGE:g}); a significant but smaller one is listed, not failed")
    p.add_argument("--alpha", type=_alpha, default=DEFAULT_ALPHA, metavar="P",
                   help=f"largest accepted chance of any false regression in the whole report (default {DEFAULT_ALPHA:g})")
    p.add_argument("--json", action="store_true", help="print one JSON document")
    p.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    from crosslayer.core.results.index import RunIndex
    from crosslayer.core.results.kpi import compare_builds, outcome, render

    with RunIndex(args.db) as index:
        runs = index.runs(experiment=args.experiment)
        if args.contract is not None and args.contract not in index.known_contracts():
            raise ConfigError(f"no contract {args.contract!r} in the index", location=str(args.db))
    if not runs:
        raise ConfigError("no runs in the index" + (f" for experiment {args.experiment!r}" if args.experiment else ""),
                          location=str(args.db))
    reports = compare_builds(runs, baseline=args.baseline, candidate=args.candidate, contract=args.contract,
                             alpha=args.alpha, min_change=args.min_change)
    result = outcome(reports)
    if args.json:
        print(json.dumps({"outcome": result, "alpha": args.alpha, "min_change": args.min_change,
                          "experiments": [r.to_dict() for r in reports]}, indent=2))
    else:
        print(render(reports, alpha=args.alpha))
    return _EXIT[result]


def owner_history(args: argparse.Namespace) -> int:
    """``crosslayer history --owner NAME`` (the option is registered in ``cli.py``)."""
    from crosslayer.core.results.index import RunIndex, parse_since
    from crosslayer.core.results.kpi import format_value, owner_history as history

    if args.contract_id is not None or args.verdict is not None:
        raise ConfigError("--owner covers all of the owner's contracts and verdicts; "
                          "it cannot be combined with a contract id or --verdict")
    with RunIndex(args.db) as index:
        runs = index.runs(experiment=args.experiment, since=parse_since(args.since) if args.since else None)
        owners = index.known_owners()
    if args.owner not in owners:
        raise ConfigError(f"no owner {args.owner!r} in the index; owners: {', '.join(owners) or 'none'}", location=str(args.db))
    doc = history(runs, args.owner)
    if args.limit is not None:
        doc["days"] = doc["days"][-args.limit:]
        for k in doc["kpis"]:
            k["days"] = k["days"][-args.limit:]
    if args.json:
        print(json.dumps(doc, indent=2))
        return 0
    for d in doc["days"]:
        passed = d["verdicts"].get("pass", 0)
        print(f"{d['day']}  {passed / d['results']:>4.0%} pass  "
              + ", ".join(f"{n} {verdict}" for verdict, n in d["verdicts"].items()))
    constant: list[str] = []
    for k in doc["kpis"]:
        medians = {d["median"] for d in k["days"]}
        if len(medians) == 1:
            constant.append(f"  {k['experiment']}: {k['contract_id']} [{k['kpi']}] {format_value(medians.pop(), k['unit'])}")
            continue
        better = {"lower": "lower is better", "higher": "higher is better", "target": "closer to the limit is better"}
        print(f"\n{k['experiment']}: {k['contract_id']} [{k['kpi']}]" + (f", {better[k['better']]}" if k["better"] else ""))
        print("  " + "\n  ".join(f"{d['day']}  median {format_value(d['median'], k['unit'])} over {d['runs']} run(s)"
                                 for d in k["days"]))
    if constant:
        print("\nSame median every day:\n" + "\n".join(constant))
    print(f"\n{sum(d['results'] for d in doc['days'])} result(s) of {args.owner} over {len(doc['days'])} day(s)")
    return 0
