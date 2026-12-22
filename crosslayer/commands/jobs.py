"""``crosslayer submit``, ``worker`` and ``jobs``: run a suite on several workers that share a queue file."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def _number(kind: type, low: float) -> Any:
    def parse(text: str) -> Any:
        try:
            value = kind(text)
        except ValueError:
            value = None
        if value is None or not low <= value < 1e9:
            raise argparse.ArgumentTypeError(f"expected a number of at least {low:g}, got {text!r}")
        return value
    return parse


def _amount(text: str) -> tuple[str, int | None]:
    name, given, count = text.partition("=")
    try:
        return name, int(count) if given else None
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected NAME=N, got {text!r}") from None


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    from crosslayer.cli import _add_shard_args, _id_list, _retries, _severity, add_report_args

    queue = argparse.ArgumentParser(add_help=False)
    queue.add_argument("--queue", type=Path, default=Path(".crosslayer") / "queue.sqlite", metavar="FILE",
                       help="the queue, on a local disk (default: .crosslayer/queue.sqlite)")

    submit = sub.add_parser("submit", parents=[queue], help="queue a suite's experiments for workers")
    submit.add_argument("suite", type=Path)
    submit.add_argument("--priority", type=int, default=0, metavar="N", help="higher runs first (default 0)")
    submit.add_argument("--attempts", type=_number(int, 1), default=3, metavar="N",
                        help="give a job up after N workers died or could not run it (default 3)")
    submit.add_argument("--max-jobs", type=_number(int, 1), metavar="N", help="budget: start at most N experiments")
    submit.add_argument("--max-seconds", type=_number(float, 0.001), metavar="S",
                        help="budget: start nothing more once the jobs have used S seconds of worker time in total")
    submit.add_argument("--pack", type=Path, metavar="DIR",
                        help="store the files under DIR in the queue and run from that copy, not from the working tree")
    submit.add_argument("--only", action="append", type=_id_list, metavar="ID[,ID...]",
                        help="queue only these experiments and what they depend on (repeatable)")
    submit.add_argument("--since-ref", metavar="GIT_REF",
                        help="queue only the experiments whose files changed since this git ref, and what they depend on")
    submit.add_argument("--retries", type=_retries, default=0, metavar="N", help="as for suite")
    submit.add_argument("--fail-on", type=_severity, metavar="SEVERITY", help="as for suite")
    submit.add_argument("--waivers", type=Path, metavar="FILE", help="as for suite; judged as of now")
    _add_shard_args(submit, "a run index, or an earlier summary.json or --summary-json file")
    submit.add_argument("--json", action="store_true", help="print one JSON document")
    submit.set_defaults(func=_cmd_submit)

    worker = sub.add_parser("worker", parents=[queue], help="run queued experiments, one at a time")
    worker.add_argument("--name", help="how the queue lists this worker (default: host name and process id)")
    worker.add_argument("--label", action="append", default=[], metavar="LABEL",
                        help="something this worker offers, such as a tool; jobs with a label only go to workers that have it")
    worker.add_argument("--resource", action="append", type=_amount, default=[], metavar="NAME[=N]",
                        help="a scarce thing this worker can use, and how many exist for all workers together (default: what the queue has, or 1)")
    worker.add_argument("--ttl", type=_number(float, 0.5), default=30.0, metavar="S",
                        help="another worker gets the job S seconds after this one dies (default 30)")
    worker.add_argument("--drain", action="store_true", help="exit when nothing is left that this worker could run")
    worker.set_defaults(func=_cmd_worker)

    jobs = sub.add_parser("jobs", parents=[queue], help="show a queue, or collect a finished submission")
    jobs.add_argument("submission", type=_number(int, 1), nargs="?", metavar="ID", help="show this submission's jobs")
    jobs.add_argument("--collect", action="store_true",
                      help="write the finished submission as a suite output and exit as `suite` would (2: not finished)")
    jobs.add_argument("--out", type=Path, default=Path("runs"), help="with --collect: output directory (default: runs/)")
    jobs.add_argument("--capacity", action="append", type=_amount, default=[], metavar="NAME=N",
                      help="set how many of a resource exist (repeatable)")
    add_report_args(jobs)
    jobs.add_argument("--json", action="store_true", help="print one JSON document")
    jobs.set_defaults(func=_cmd_jobs)


def _cmd_submit(args: argparse.Namespace) -> int:
    from crosslayer.cli import _select_changed
    from crosslayer.core.contracts.waivers import load_waivers
    from crosslayer.core.errors import ConfigError
    from crosslayer.core.jobs.queue import JobQueue
    from crosslayer.core.jobs.submit import submit_suite
    from crosslayer.core.orchestrator.shard import Shard
    from crosslayer.core.orchestrator.suite import SuiteRunner, load_suite, select_entries

    if args.since_ref is not None and args.only:
        raise ConfigError("--since-ref and --only cannot be combined")
    if args.durations is not None and args.shard is None:
        raise ConfigError("--durations balances shards; give --shard I/N as well")
    suite = load_suite(args.suite)
    only = [name for group in args.only for name in group] if args.only else None
    selected = select_entries(suite, only) if only else None
    if args.since_ref is not None:
        selected = set(_select_changed(suite, args.since_ref).ids)
    # runs nothing: it splits the waivers into those in force and the expired ones
    judged = SuiteRunner(Path(), fail_on=args.fail_on, retries=args.retries,
                         waivers=load_waivers(args.waivers) if args.waivers else ())
    with JobQueue(args.queue, create=True) as queue:
        reply = submit_suite(
            queue, suite, policy=judged.policy, waivers=judged.waivers, selected=selected, only=only,
            since_ref=args.since_ref, shard=args.shard or Shard(1, 1), durations=args.durations, priority=args.priority,
            max_attempts=args.attempts, budget={"max_jobs": args.max_jobs, "max_seconds": args.max_seconds}, pack=args.pack)
    if args.json:
        print(json.dumps(reply))
    else:
        print(f"submitted {suite.name}: submission {reply['submission']}, {reply['jobs']} jobs")
        print(f"queue     {args.queue}")
    return 0


def _cmd_worker(args: argparse.Namespace) -> int:
    import os
    import re
    import signal
    import socket

    from crosslayer.core.jobs.queue import JobQueue
    from crosslayer.core.jobs.submit import store_of
    from crosslayer.core.jobs.worker import Worker

    name = args.name or re.sub(r"[^A-Za-z0-9._-]", "-", f"{socket.gethostname()}-{os.getpid()}").lstrip("._-")
    with JobQueue(args.queue) as queue:
        known = queue.status()["resources"]
        resources = {r: n if n is not None else known[r]["capacity"] if r in known else 1 for r, n in args.resource}
        if resources:
            queue.declare(resources)
        worker = Worker(queue, store_of(args.queue), name=name, labels=args.label, resources=list(resources),
                        ttl_s=args.ttl, on_event=lambda text: print(text, flush=True))
        interrupts = 0

        def interrupt(signum: int, frame: object) -> None:
            nonlocal interrupts
            interrupts += 1
            worker.stop(now=interrupts > 1)

        handlers = {signal.SIGINT: signal.signal(signal.SIGINT, interrupt)}
        for other in (getattr(signal, n) for n in ("SIGTERM", "SIGBREAK") if hasattr(signal, n)):
            handlers[other] = signal.signal(other, lambda signum, frame: worker.stop(now=True))
        print(f"worker    {name} on {args.queue} (Ctrl+C: finish the job and stop; twice: hand it back)", flush=True)
        try:
            accepted = worker.run(drain=args.drain)
        finally:
            for signum, handler in handlers.items():
                signal.signal(signum, handler)
    print(f"stopped   {accepted} jobs done", flush=True)
    return 0


def _cmd_jobs(args: argparse.Namespace) -> int:
    from crosslayer.cli import check_report_paths, report_suite
    from crosslayer.core.errors import ConfigError
    from crosslayer.core.jobs.queue import OPEN_STATES, JobQueue
    from crosslayer.core.jobs.submit import collect, store_of
    from crosslayer.core.orchestrator.suite import render_suite_summary
    from crosslayer.core.verdict import EXIT_CODES, Verdict

    if args.collect and args.submission is None:
        raise ConfigError("--collect needs the ID of a submission")
    if not args.collect and (args.junit or args.summary_json or args.summary_md):
        raise ConfigError("--junit, --summary-json and --summary-md go with --collect")
    check_report_paths(args)
    with JobQueue(args.queue) as queue:
        for name, capacity in args.capacity:
            if capacity is None:
                raise ConfigError(f"--capacity {name}: give a number, as in {name}=2")
            queue.set_capacity(name, capacity)
        doc = queue.status(args.submission)
        if args.collect:
            [row] = doc["submissions"]
            if row["finished"]:
                outcome = collect(queue, args.submission, store_of(args.queue), args.out)
                seconds = float((outcome.shard or {}).get("seconds") or 0)
                if not args.json:
                    _show(doc)
                    return report_suite(outcome, seconds, args)
                code = report_suite(outcome, seconds, args, quiet=True)
                print(json.dumps({**json.loads(render_suite_summary(outcome, seconds)), "output": str(outcome.suite_dir)},
                                 indent=2))
                return code
            left = ", ".join(f"{row['counts'][s]} {s}" for s in OPEN_STATES if row["counts"][s])
            print(f"submission {args.submission} is not finished: {left}", file=sys.stderr)
            return EXIT_CODES[Verdict.INCONCLUSIVE]
    if args.json:
        print(json.dumps(doc, indent=2))
    else:
        _show(doc)
    return 0


def _show(doc: dict[str, Any]) -> None:
    for name, use in doc["resources"].items():
        print(f"resource  {name}: {use['in_use']} of {use['capacity']} in use")
    for s in doc["submissions"]:
        counts = ", ".join(f"{n} {state}" for state, n in s["counts"].items() if n)
        print(f"{s['id']:<9} {s['name']}: {counts} ({s['seconds']:.1f} s of worker time)")
        for job in s.get("jobs", ()):
            entry = job["entry"]
            last = job["leases"][-1] if job["leases"] else None
            detail = [f"{job['result'][-1]['verdict'].upper()} (expected {entry['expect'].upper()}) on {last['worker']}"
                      ] if job["result"] and last else []
            if job["state"] == "leased" and last:
                detail.append(f"on {last['worker']}")
            detail += [job["reason"]] if job["reason"] else []
            if job["state"] == "queued":
                detail += [f"needs {name}={n}" for name, n in entry["resources"].items()]
                detail += [f"needs a worker with label {label}" for label in entry["labels"]]
            lost = sum(lease["outcome"] == "expired" for lease in job["leases"])
            detail += [f"{lost} leases expired"] if lost else []
            late = sum(lease["late"] is not None for lease in job["leases"])
            detail += [f"{late} late results refused"] if late else []
            print(f"  {job['state'].upper():<8} {entry['id']:<24} {'; '.join(detail)}")
