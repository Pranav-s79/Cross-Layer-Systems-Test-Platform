"""``crosslayer shrink``: the smallest trace that still shows a failure, as a contract test."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser("shrink", help="reduce a failing run's trace to the few events that break a contract")
    p.add_argument("bundle", type=Path)
    p.add_argument("contract", metavar="CONTRACT_ID", help="a contract that failed in this run")
    p.add_argument("--out", type=Path, metavar="FILE", help="trace to write (default: <contract id>.jsonl)")
    p.add_argument("--json", action="store_true", help="print one JSON document")
    p.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    from crosslayer.core.artifacts.metrics import write_atomic
    from crosslayer.core.artifacts.view import Malformed, read_view
    from crosslayer.core.contracts.shrink import shrink
    from crosslayer.core.errors import ConfigError
    from crosslayer.core.telemetry.store import canonical_json, read_events_jsonl

    try:
        view = read_view(args.bundle)
        events = read_events_jsonl(args.bundle / "normalized_events.jsonl")
    except (Malformed, OSError, ValueError) as exc:
        raise ConfigError(f"cannot read the bundle: {exc}", location=str(args.bundle)) from exc
    contract = next((c.parsed for c in view.contracts if c.id == args.contract), None)
    if contract is None:
        raise ConfigError(f"no such contract in this run (there are {sorted(c.id for c in view.contracts)})", location=args.contract)
    found = shrink(contract, events)
    kept = found.events
    out = args.out or Path(f"{args.contract}.jsonl")
    write_atomic("".join(canonical_json(e.to_dict()) + "\n" for e in kept), out)
    if args.json:
        print(json.dumps({"contract": args.contract, "run_id": view.run_id, "events_before": len(events), "events_after": len(kept),
                          "minimal": found.minimal, "absence": found.absence, "trace": str(out)}, indent=2))
        return 0
    print(f"{len(events)} -> {len(kept)} event(s)" + ("" if found.minimal else "; stopped early, so fewer may do"))
    if found.absence:
        print("the violation is that something did not happen, so any trace without it fails: this one explains little")
    for event in kept:
        print(f"  {event.raw_artifact_ref or event.event_id}  {event.event_type}  {event.subsystem}")
    print(f"wrote {out}; as a contract test:\n"
          f"  - name: {json.dumps(f'{view.experiment}, run {view.run_id}')}\n    contract: {args.contract}\n    expect: fail\n    trace: {out.name}")
    return 0
