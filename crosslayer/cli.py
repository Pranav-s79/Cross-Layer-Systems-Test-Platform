"""Command-line entry point.

    crosslayer run EXPERIMENT [--out DIR] [--seed N] [--fail-on SEVERITY] [--waivers FILE] [--junit PATH] [--json | --watch]
    crosslayer suite SUITE [--out DIR] [--fail-fast] [--retries N] [--fail-on SEVERITY] [--waivers FILE] [--only ID[,ID...] | --since-ref REF] [--junit PATH] [--summary-json PATH] [--summary-md PATH] [--shard I/N [--durations FILE]] [-j N]
                                      experiments in dependency order, with expected verdicts
    crosslayer suite SUITE --list [--only ID[,ID...] | --since-ref REF] [--json]   print the plan, run nothing
    crosslayer monitor EVENTS.jsonl|- [--contracts FILE] [--adapter NAME] [--follow] [--fail-fast] [--reorder-ms N] [--json]
                                      evaluate contracts live; each violation is printed when it becomes certain
    crosslayer monitor LOG --raw --adapter textlog --set profile=NAME [--contracts FILE] [--follow]   the same, from a raw log
    crosslayer replay BUNDLE|DIR [--all] [--out DIR] [--json]   re-run a bundle's configuration and compare hashes
    crosslayer show BUNDLE [--contract ID] [--diagnosis] [--limit N] [--json]   summarize an existing bundle without re-running it
    crosslayer localize BUNDLE|DIR... [--model FILE] [--score] [--min-top1 R] [--min-top3 R] [--json]
    crosslayer learn CAMPAIGN_RESULTS|DIR... --out FILE [--json]
                                      ranked fault hypotheses; --score: accuracy against fault labels
    crosslayer diagnose BUNDLE|DIR... [--budget N] [--threshold P] [--all] [--min-top1 R] [--json]
                                      run the follow-up experiments that best separate the suspects
    crosslayer mutate CAMPAIGN [-j N] [--sample N] [--seed S] [--only ID,...] [--min-score R] [--junit PATH] [--shard I/N [--durations FILE]] [--list] [--json]
                                      inject many small faults; how many does the battery catch?
    crosslayer merge DIR... [--out DIR] [--min-score R] [--junit PATH] [--summary-json PATH] [--summary-md PATH] [--json]
                                      one result from the outputs of every --shard; a missing one is an error
    crosslayer submit SUITE [--queue FILE] [--priority N] [--attempts N] [--max-jobs N] [--max-seconds S] [--pack DIR] [--json]
                                      queue a suite for workers; also --only, --since-ref, --shard, --retries, --fail-on, --waivers
    crosslayer worker [--queue FILE] [--name NAME] [--label L]... [--resource NAME[=N]]... [--ttl S] [--drain]
                                      run queued experiments until Ctrl+C; --drain stops when nothing is left
    crosslayer jobs [ID [--collect [--out DIR]]] [--queue FILE] [--capacity NAME=N] [--json]
                                      what is queued, running and done; --collect writes a normal suite output
    crosslayer metrics BUNDLE | --index [DB] [--out FILE | --otlp URL]   verdicts and numbers for Prometheus or OpenTelemetry
    crosslayer compare BASELINE_BUNDLE CANDIDATE_BUNDLE [--json] [--explain] [--fail-on-change[=verdict|any]]
    crosslayer adapters [--json] [--check]
    crosslayer check FILE... [--json] validate contract or experiment files
    crosslayer contracts show ID FILE... [--json]   one contract's resolved definition, file and line
    crosslayer contracts unused BUNDLE FILE... [--json]  contracts with nothing to check (exit 1 if any)
    crosslayer test-contracts FILE... run contract tests (known-good / known-bad traces); --json, --junit PATH
    crosslayer lint FILE...           static checks; --adapter for catalog checks, --strict, --json
    crosslayer schema [NAME]          JSON Schemas for editors (--write DIR, --check DIR)
    crosslayer diff-contracts OLD NEW [--json] per-owner changelog; fails on unversioned semantic changes
                                             (--fail-on-loosened also fails on removed or weakened contracts)
    crosslayer new adapter NAME       scaffold a working adapter project (--dir DIR)
    crosslayer new profile NAME --from LOG   draft a log profile from a sample log (--dir DIR)
    crosslayer shrink BUNDLE CONTRACT_ID [--out FILE] [--json]   the few events that break a contract, as a contract test
    crosslayer rejudge BUNDLE|DIR... --contracts FILE [--all] [--json]
                                      what changed contracts would say about recorded runs
    crosslayer requirements FILE --contracts FILE [--runs DIR] [--json | --markdown]
                                      which contract checks each requirement, and what the runs prove
    crosslayer verify BUNDLE|ZIP|DIR... [--json]  check bundle files against manifest hashes
    crosslayer export BUNDLE [--out FILE|DIR] [--no-verify] [--json]  pack a verified bundle and a README into one .zip
    crosslayer index add PATH... [--db FILE] [--json]   record bundles in a SQLite run index
    crosslayer index import-suite DIR [--db FILE] [--json]   index a suite's bundles; unreadable ones are listed
    crosslayer index export --csv DIR [--db FILE] [--json]   write the index tables as CSV files
    crosslayer index query SQL|--named NAME|--list [--db FILE] [--json|--csv]   run one read-only SELECT (or a preset)
    crosslayer index prune --keep-last N [--db FILE] [--experiment N] [--dry-run] [--json]
                                      forget all but the newest N runs per experiment and seed
    crosslayer index verify [--db FILE] [--forget] [--json]
                                      check indexed bundles still exist and match their manifests
    crosslayer index summary [--db FILE] [--json]
                                      run counts, date range, verdicts, vanished bundles, most-failing contracts
    crosslayer index runs [--db FILE] [--experiment N] [--contract ID]... [--verdict V] [--since D] [--limit N] [--json]
    crosslayer history CONTRACT_ID [--experiment N] [--verdict V] [--since D] [--db FILE] [--limit N] [--json]
                                      one contract's verdicts over time, from the index
    crosslayer history --owner NAME [--experiment N] [--since D] [--db FILE] [--limit DAYS] [--json]
                                      one owner's verdict counts and KPI medians per day
    crosslayer kpi [--db FILE] [--experiment N] [--contract ID] [--baseline BUILD] [--candidate BUILD]
                   [--min-change R] [--alpha P] [--json]
                                      did a build make a measured number worse, or is it noise?
    crosslayer triage [--db FILE] [--experiment N] [--new-since D] [--score] [--json]
                                      failing runs grouped by likely fault, with the reason for each group
    crosslayer regressions [--db FILE] [--experiment N] [--timing-tolerance R] [--min-seconds S]
                           [--violation-tolerance R] [--kind K[,K]] [--json]
                                      latest run vs earlier runs, per experiment and seed
    crosslayer flaky [--db FILE] [--experiment N] [--min-runs N] [--fail-on-flaky] [--json | --suggest-waivers]
                                      contracts whose verdict differs between runs of one configuration
    crosslayer dashboard [--db FILE] [--out FILE] [--experiment N] [--title T] [--json]
                                      one self-contained HTML page from the index
    crosslayer sign BUNDLE|DIR... --key FILE       vouch for bundles with an SSH key; `verify --signers FILE` checks it
    crosslayer sandbox [--image I] [--out DIR] [--memory M] [--cpus N] -- run|suite|mutate FILE ...
                                      run experiments you do not trust in a locked-down container
    crosslayer retention --older-than-days N [--keep-last N] [--data DIR] [--dry-run] [--json]
                                      delete old runs from a service, with an audit entry each
    crosslayer serve [--data DIR] [--host H] [--port N] [--public-url URL] [--webhooks FILE] [--sso FILE]
                     [--signers FILE] [--max-upload-mb N]
                                      share runs, contracts and an audit log with several teams over HTTP
    crosslayer token create NAME --role R [--team T] [--expires-days N] | list | revoke ID [--data DIR]
    crosslayer audit verify [--expect SEQ:HASH] [--data DIR] [--json]   is the service's audit log complete and unchanged?
    crosslayer push BUNDLE|ZIP|DIR... [--server URL] [--token-file FILE] [--json]   upload bundles to a service
    crosslayer contracts propose NAME FILE | pull NAME [--version N] [--out FILE] [--server URL] [--token-file FILE]
                                      propose a contract file to a service; fetch the approved one

Exit codes: 0 pass, 1 fail/regression, 2 inconclusive, 3 error, 4 config/usage error.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import signal
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, NoReturn, Sequence

from crosslayer.commands import register_all
from crosslayer.commands.kpi import owner_history
from crosslayer.commands.service import register_contracts
from crosslayer.core.adapters.conformance import check_adapter_conformance
from crosslayer.core.adapters.registry import available_adapters, load_adapter
from crosslayer.core.artifacts.export import ArchiveVerificationError, export_bundle, verify_archive
from crosslayer.core.artifacts.bundle import MANIFEST, load_json, load_manifest, verify_bundle
from crosslayer.core.artifacts.contract_detail import contract_detail, render_contract_detail
from crosslayer.core.artifacts.diagnosis_trail import diagnosis_trail, render_diagnosis_trail
from crosslayer.core.results.index import find_bundles
from crosslayer.core.artifacts.metrics import (
    bundle_samples,
    index_samples,
    otlp_metrics,
    render_index_metrics,
    render_metrics,
    write_atomic,
)
from crosslayer.core.artifacts.first_failure import first_failure, render_first_failure
from crosslayer.core.contracts.waivers import (
    Judgement,
    Waiver,
    judge,
    load_waivers,
    waiver_messages,
    waiver_state,
)
from crosslayer.core.contracts.loader import contract_lines, load_contracts_file, read_document
from crosslayer.core.contracts.model import Criticality, FindingKind
from crosslayer.core.contracts.lint import LintLevel
from crosslayer.core.contracts.usage import contract_usage
from crosslayer.core.telemetry.store import read_events_jsonl
from crosslayer.core.contracts.testing import (
    load_contract_tests,
    render_contract_tests_junit,
    run_contract_tests,
)
from crosslayer.core.contracts.versioning import diff_contracts, render_changelog
from crosslayer.core.orchestrator.lint import lint_contract_file, lint_experiment
from crosslayer.core.errors import ConfigError
from crosslayer.core.orchestrator.compare import CHANGE_MODES, compare_bundles, explain_comparison, render_comparison
from crosslayer.core.orchestrator.experiment import ExperimentConfig, load_experiment, parse_overrides
from crosslayer.core.orchestrator.runner import ExperimentRunner, RunResult
from crosslayer.core.orchestrator.shard import Shard
from crosslayer.core.orchestrator.changes import changed_files, select_changed
from crosslayer.core.orchestrator.suite import (
    MAX_RETRIES,
    NOT_SELECTED,
    OTHER_SHARD,
    ChangeSelection,
    Suite,
    SuiteEntryResult,
    SuiteResult,
    SuiteRunner,
    load_suite,
    plan_entries,
    render_suite_junit,
    render_suite_summary,
    render_suite_summary_md,
    select_entries,
    split_suite,
)
from crosslayer.core.diagnosis.scoring import score_paths, summarize
from crosslayer.core.results.presets import PRESETS, get_preset
from crosslayer.core.results import (
    DEFAULT_DB,
    RunIndex,
    Tolerances,
    KINDS as REGRESSION_KINDS,
    analyze,
    dashboard_data,
    failing_findings,
    find_flaky,
    has_regression,
    parse_kinds as parse_regression_kinds,
    parse_since,
    render,
    render_dashboard_data,
    render_flaky,
    repeated_series,
    suggest_waivers,
)
from crosslayer.core.orchestrator.watch import POLL_SECONDS, WatchRun, watch
from crosslayer.core.schemas import SCHEMAS
from crosslayer.scaffold import create_adapter_project
from crosslayer.core.verdict import EXIT_CODES, EXIT_CONFIG_ERROR, Verdict

if TYPE_CHECKING:
    from crosslayer.core.mutation.campaign import CampaignResult


@dataclass(frozen=True)
class _Exit:
    """How a run is judged for its exit code: ``--fail-on`` and ``--waivers`` change it, never the bundle."""
    judgement: Judgement
    waivers: list[tuple[Waiver, str]]

    @property
    def code(self) -> int:
        code = EXIT_CODES[self.judgement.verdict]
        return code or int(any(state == "expired" for _, state in self.waivers))


def _judge_run(result: RunResult, args: argparse.Namespace) -> _Exit:
    given = load_waivers(args.waivers) if args.waivers else ()
    today = dt.datetime.now(dt.timezone.utc).date()
    name = result.manifest["experiment"]["name"]
    judgement = judge([r.to_dict() for r in result.results], result.verdict, name,
                      [w for w in given if not w.expired(today)], args.fail_on)
    judged = [(r.contract.id, name) for r in result.results]
    return _Exit(judgement, [(w, waiver_state(
        w, expired=w.expired(today), uses=judgement.applied, over=judgement.exceeded, judged=judged, partial=True))
        for w in given])


def _run_document(result: RunResult, exit_: _Exit) -> dict[str, Any]:
    """The ``run --json`` document: identity, verdict, per-contract results, top hypothesis."""
    m = result.manifest
    contracts = []
    for r in result.results:
        violations = r.stats.get("violations")
        if not isinstance(violations, int):
            violations = sum(1 for f in r.findings if f.kind is FindingKind.VIOLATION)
        contracts.append({
            "id": r.contract.id,
            "verdict": str(r.verdict),
            "severity": str(r.contract.severity),
            "violations": violations,
        })
    top = (m.get("localization") or {}).get("top") or []
    return {
        "run_id": result.run_id,
        "experiment": m["experiment"]["name"],
        "seed": m["experiment"]["seed"],
        "config_hash": m["config_hash"],
        "fingerprint": m["events"]["fingerprint"],
        "bundle": str(result.bundle_dir),
        "verdict": str(result.verdict),
        "exit_verdict": str(exit_.judgement.verdict),
        "waivers": [{**w.to_dict(), "state": state} for w, state in exit_.waivers],
        "faults": [f["name"] for f in m["faults"]],
        "errors": list(m["errors"]),
        "contracts": contracts,
        "top_hypothesis": top[0] if top else None,
    }


def _watched_files(experiment: ExperimentConfig | None, path: Path) -> list[Path]:
    files = [path.resolve()]
    if experiment is not None:
        files += [Path(f).resolve() for f in (*experiment.contract_files, *experiment.inputs)]
    return files


def _poll_wait() -> bool:
    """Block for one watch poll interval; False would stop watching (tests replace this)."""
    time.sleep(POLL_SECONDS)
    return True


def _cmd_run_watch(args: argparse.Namespace) -> int:
    if args.json or args.dry_run or args.junit is not None:
        flag = "--json" if args.json else "--dry-run" if args.dry_run else "--junit"
        raise ConfigError(f"--watch cannot be combined with {flag}", location=str(args.experiment))
    loaded: ExperimentConfig | None = None

    def run_once() -> WatchRun:
        nonlocal loaded
        loaded = None
        experiment = load_experiment(args.experiment)
        loaded = experiment
        if args.seed is not None:
            experiment = experiment.with_seed(args.seed)
        if args.set:
            experiment = experiment.with_parameters(parse_overrides(args.set))
        result = ExperimentRunner(args.out).run(experiment)
        exit_ = _judge_run(result, args)
        counts: dict[str, int] = {}
        for r in result.results:
            counts[str(r.verdict)] = counts.get(str(r.verdict), 0) + 1
        tally = ", ".join(f"{n} {v}" for v, n in sorted(counts.items())) or "no contracts"
        summary = f"run {result.run_id}  {result.verdict.upper()}  ({tally})  {result.bundle_dir}"
        for use in exit_.judgement.applied:
            summary += f"\n  waived {use.waiver.describe()}"
        for message in waiver_messages(exit_.waivers):
            summary += f"\n  {message}"
        return WatchRun(exit_.code, summary, {r.contract.id: str(r.verdict) for r in result.results})

    print(f"watching {args.experiment}; Ctrl-C to stop")
    return watch(run_once, lambda: _watched_files(loaded, args.experiment), wait=_poll_wait,
                 config_error_code=EXIT_CONFIG_ERROR)


def _cmd_run(args: argparse.Namespace) -> int:
    if args.watch:
        return _cmd_run_watch(args)
    experiment = load_experiment(args.experiment)
    if args.seed is not None:
        experiment = experiment.with_seed(args.seed)
    if args.set:
        experiment = experiment.with_parameters(parse_overrides(args.set))
    if args.waivers:
        load_waivers(args.waivers)  # a mistake in it must not cost a run
    if args.junit is not None:
        if args.dry_run:
            raise ConfigError("--dry-run runs nothing, so it writes no --junit file", location=str(args.experiment))
        _check_writable(args.junit, "--junit")  # before the run, not after it
    runner = ExperimentRunner(args.out)
    if args.dry_run and args.json:
        plan = runner.plan(experiment)
        print(json.dumps({
            "dry_run": True,
            "experiment": experiment.name,
            "adapter": experiment.adapter,
            "mode": plan.mode,
            "faults": [f["name"] for f in plan.fault_labels],
            "overrides": list(args.set),
            "contracts": [c.id for c in plan.contracts],
        }, indent=2))
        return 0
    if args.dry_run:
        plan = runner.plan(experiment)
        print(f"experiment {experiment.name}")
        print(f"adapter    {experiment.adapter}")
        print(f"mode       {plan.mode}")
        faults = ", ".join(f["name"] for f in plan.fault_labels) or "none"
        print(f"faults     {faults}")
        if args.set:
            print("overrides  " + ", ".join(args.set))
        print(f"contracts  {len(plan.contracts)}")
        for contract in plan.contracts:
            print(f"  {contract.id}")
        print("dry run: nothing was executed and no bundle was written")
        return 0
    result = runner.run(experiment)
    m = result.manifest
    exit_ = _judge_run(result, args)
    verdict = exit_.judgement.verdict
    if args.junit is not None:
        # The bundle's junit.xml is the same document `suite` and `merge` read.
        args.junit.write_text((result.bundle_dir / "junit.xml").read_text(encoding="utf-8"),
                              encoding="utf-8", newline="\n")

    if args.json:
        print(json.dumps(_run_document(result, exit_), indent=2))
        return exit_.code

    print(f"run       {result.run_id}")
    print(f"verdict   {result.verdict.upper()}")
    print(f"events    {m['events']['count']} (fingerprint {m['events']['fingerprint'][:16]})")
    if m["faults"]:
        print("faults    " + ", ".join(f["name"] for f in m["faults"]))
    for err in m["errors"]:
        print(f"error     [{err['stage']}] {err['message']}")
    if not args.quiet:
        print()
        width = max((len(r.contract.id) for r in result.results), default=8)
        for r in result.results:
            print(f"  {r.verdict.upper():<12} {r.contract.id:<{width}}  {r.summary}")
        print()
    print(f"bundle    {result.bundle_dir}")
    if args.junit is not None:
        print(f"junit     {args.junit}")
    for use in exit_.judgement.applied:
        print(f"waived    {use.waiver.describe()}: {use.violations} violations")
    for message in waiver_messages(exit_.waivers):
        print(message)
    if verdict is not result.verdict and args.fail_on is not None:
        print(f"fail-on   no {'other ' if exit_.judgement.applied else ''}failing contract is {args.fail_on} or worse; "
              f"exiting as {verdict.upper()}")
    elif verdict is not result.verdict:
        print(f"waivers   every failing contract is waived; exiting as {verdict.upper()}")
    return exit_.code


def _replay_bundle(bundle: Path, out: Path) -> dict[str, Any]:
    """Re-run one bundle's configuration into ``out`` and compare it with the original."""
    original = load_manifest(bundle)
    config = bundle / "configuration.yaml"
    if not config.is_file():
        raise ConfigError("bundle has no configuration.yaml", location=str(bundle))
    result = ExperimentRunner(out).run(load_experiment(config))
    m = result.manifest
    return {
        "original": {"run_id": original["run_id"], "verdict": original["verdict"]},
        "replay": {"run_id": result.run_id, "verdict": result.verdict, "bundle": str(result.bundle_dir)},
        "config_hash_match": m["config_hash"] == original["config_hash"],
        "fingerprint_match": m["events"]["fingerprint"] == original["events"]["fingerprint"],
    }


def _replay_ok(doc: dict[str, Any]) -> bool:
    return bool(doc["config_hash_match"] and doc["fingerprint_match"])


def _cmd_replay_all(args: argparse.Namespace) -> int:
    root = args.bundle
    if args.out is not None:
        out = args.out
    elif (root / MANIFEST).is_file():
        out = root.resolve().parent / "replays"
    else:
        out = root.resolve() / "replays"
    out_resolved = out.resolve()
    bundles = [b for b in find_bundles(root) if out_resolved not in b.resolve().parents]
    if not bundles:
        raise ConfigError(f"no run bundles (no {MANIFEST}) below this directory", location=str(root))
    rows: list[dict[str, Any]] = []
    for bundle in bundles:
        try:
            doc = _replay_bundle(bundle, out)
            rows.append({"bundle": str(bundle), "ok": _replay_ok(doc), **doc})
        except ConfigError as exc:
            rows.append({"bundle": str(bundle), "ok": False, "error": str(exc)})
    differ = sum(1 for r in rows if not r["ok"])
    if args.json:
        print(json.dumps({"bundles": rows, "total": len(rows), "differ": differ}, indent=2))
        return 1 if differ else 0
    for r in rows:
        if "error" in r:
            print(f"ERROR      {r['bundle']}  {r['error']}")
            continue
        config_state = "match" if r["config_hash_match"] else "DIFFERENT"
        events_state = "match" if r["fingerprint_match"] else "DIFFERENT"
        print(f"{'ok' if r['ok'] else 'DIFFERENT':<10} {r['bundle']}  config hash {config_state}, fingerprint {events_state}")
    print(f"{len(rows)} bundle(s) replayed, {differ} differ")
    return 1 if differ else 0


def _cmd_replay(args: argparse.Namespace) -> int:
    if args.all:
        return _cmd_replay_all(args)
    out = args.out if args.out is not None else args.bundle.resolve().parent / "replays"
    doc = _replay_bundle(args.bundle, out)
    ok = _replay_ok(doc)
    if args.json:
        print(json.dumps(doc, indent=2))
        return 0 if ok else 1
    print(f"original  {doc['original']['run_id']}  verdict={doc['original']['verdict']}")
    print(f"replay    {doc['replay']['run_id']}  verdict={doc['replay']['verdict']}")
    print(f"config hash        {'match' if doc['config_hash_match'] else 'DIFFERENT'}")
    print(f"event fingerprint  {'match' if doc['fingerprint_match'] else 'DIFFERENT'}")
    print(f"bundle    {doc['replay']['bundle']}")
    return 0 if ok else 1


def _rate(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a number between 0 and 1, got {text!r}") from None
    if not 0 <= value <= 1:
        raise argparse.ArgumentTypeError(f"expected a number between 0 and 1, got {text!r}")
    return value


def _verdict_name(text: str) -> str:
    value = text.strip().lower()
    if value not in {v.value for v in Verdict}:
        raise argparse.ArgumentTypeError(
            f"unknown verdict {text!r}; expected one of: {', '.join(v.value for v in Verdict)}")
    return value


def _positive(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value < 1:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got {text!r}")
    return value


def _regression_kinds(text: str) -> tuple[str, ...]:
    try:
        return parse_regression_kinds(text)
    except ConfigError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _non_negative(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = -1.0
    if value < 0:
        raise argparse.ArgumentTypeError(f"expected a non-negative number, got {text!r}")
    return value


def _cmd_localize(args: argparse.Namespace) -> int:
    if not args.score:
        if len(args.paths) != 1:
            raise ConfigError("give one bundle, or --score to score directories of bundles")
        bundle = args.paths[0]
        load_manifest(bundle)  # a clear error if this is not a bundle
        path = bundle / "localization.json"
        if not path.is_file():
            raise ConfigError("bundle has no localization.json (made before fault localization)", location=str(bundle))
        if args.model is not None:
            from crosslayer.commands.learn import localize_with

            return localize_with(args.model, bundle, limit=args.limit, as_json=args.json)
        loc = json.loads(path.read_text(encoding="utf-8"))
        if args.json:
            print(json.dumps(loc, indent=2))
            return 0
        print(f"status    {loc['status']}: {loc.get('reason', '')}")
        for rank, h in enumerate(loc["hypotheses"][: args.limit], start=1):
            print(f"  {rank}. {h['subsystem']:<14} {h['interface'] or '-':<18} p={h['probability']:.2f}  "
                  f"evidence {len(h['evidence'])}, counter-evidence {len(h['counter_evidence'])}")
        return 0

    runs = score_paths(args.paths)
    if args.model is not None:
        from crosslayer.commands.learn import rescore

        runs = rescore(args.model, runs)
    if not runs:
        raise ConfigError("no bundles with fault labels or ground_truth and a localization.json were found")
    summary = summarize(runs)
    gates = [(name, summary[name]["rate"], limit) for name, limit in (("top1", args.min_top1), ("top3", args.min_top3))
             if limit is not None]
    failed = [(name, rate, limit) for name, rate, limit in gates if rate is None or rate < limit]
    if args.json:
        print(json.dumps({"summary": summary, "runs": [r.to_dict() for r in runs],
                          "gates": [{"metric": n, "rate": r, "min": m} for n, r, m in gates]}, indent=2))
    else:
        for r in runs:
            top = ", ".join(f"{h['subsystem']} {h['probability']:.2f}" for h in r.top)
            print(f"  {'hit ' if r.rank == 1 else 'top3' if r.rank and r.rank <= 3 else 'miss'} "
                  f"{r.experiment:<44} truth {r.subsystem:<12} rank {r.rank or '-':<3} {r.status:<9} {top}")
        s = summary
        print(f"scored    {s['scored']} labeled runs")
        print(f"top-1     {s['top1']['hits']}/{s['scored']} ({s['top1']['rate']:.0%})")
        print(f"top-3     {s['top3']['hits']}/{s['scored']} ({s['top3']['rate']:.0%})")
        if s["interface_top1"]["of"]:
            print(f"interface {s['interface_top1']['hits']}/{s['interface_top1']['of']} top-1 with the right interface")
        if s["confident"]["calls"]:
            print(f"confident {s['confident']['correct']}/{s['confident']['calls']} confident calls were right")
        for name, rate, limit in failed:
            print(f"GATE      {name} {rate} is below the minimum {limit}")
    return 1 if failed else 0


def _cmd_diagnose(args: argparse.Namespace) -> int:
    from crosslayer.core.diagnosis.planner import Diagnosis, diagnose, in_diagnosis
    from crosslayer.core.diagnosis.scoring import score_bundle

    def runner_for(runs_dir: Path) -> ExperimentRunner:
        return ExperimentRunner(runs_dir)

    def run_one(bundle: Path) -> Diagnosis:
        return diagnose(bundle, runner_for=runner_for, budget=args.budget, threshold=args.threshold,
                        run_all=args.all)

    if len(args.paths) == 1 and (args.paths[0] / MANIFEST).is_file():
        diag = run_one(args.paths[0])
        if args.json:
            print(json.dumps(diag.to_dict(), indent=2))
            return 0
        print(f"status    {diag.status}: {diag.reason}")
        before = ", ".join(f"{s} {p:.2f}" for s, p in sorted(diag.prior.items(), key=lambda kv: -kv[1])[:3])
        print(f"before    {before}")
        for i, step in enumerate(diag.steps, start=1):
            top = max(step.posterior, key=lambda s: step.posterior[s])
            print(f"  {i}. {step.action:<22} gain {step.expected_gain_bits:.3f} bits  {step.verdict:<6} "
                  f"outcome {step.outcome or '-':<10} -> {top} {step.posterior[top]:.2f}")
        after = ", ".join(f"{s} {p:.2f}" for s, p in sorted(diag.posterior.items(), key=lambda kv: -kv[1])[:3])
        print(f"after     {after}")
        print(f"trail     {diag.bundle.with_name(diag.bundle.name + '.diagnosis')}")
        return 0

    bundles = []
    for path in args.paths:
        for manifest in ([path / MANIFEST] if (path / MANIFEST).is_file() else sorted(path.rglob(MANIFEST))):
            bundle = manifest.parent
            scored = None if in_diagnosis(bundle) else score_bundle(bundle)
            if scored is not None and scored.status != "no_failures" and scored.top:
                bundles.append((bundle, scored))
    if not bundles:
        raise ConfigError("no failing bundles with fault labels or ground_truth were found")
    rows = []
    for bundle, scored in bundles:
        diag = run_one(bundle)
        rows.append({"experiment": scored.experiment, "bundle": str(bundle), "truth": scored.subsystem,
                     "before": scored.top[0]["subsystem"], "after": diag.top, "status": diag.status,
                     "experiments_run": len(diag.steps), "actions": len(diag.actions)})
    n = len(rows)
    hits_before = sum(r["before"] == r["truth"] for r in rows)
    hits_after = sum(r["after"] == r["truth"] for r in rows)
    with_actions = [r for r in rows if r["actions"]]
    summary = {"diagnosed": n, "top1_before": hits_before, "top1_after": hits_after,
               "with_actions": len(with_actions),
               "experiments_run": sum(r["experiments_run"] for r in rows),
               "experiments_if_every_action": sum(r["actions"] for r in rows),
               "top1_after_rate": hits_after / n}
    failed = args.min_top1 is not None and summary["top1_after_rate"] < args.min_top1
    if args.json:
        print(json.dumps({"summary": summary, "runs": rows}, indent=2))
    else:
        for r in rows:
            mark = "hit " if r["after"] == r["truth"] else "miss"
            print(f"  {mark} {r['experiment']:<44} truth {r['truth']:<12} {r['before']:<12} -> {r['after'] or '-':<12} "
                  f"{r['experiments_run']}/{r['actions']} runs  {r['status']}")
        print(f"diagnosed {n} failing labeled runs ({len(with_actions)} with diagnostic actions)")
        print(f"top-1     {hits_before}/{n} before -> {hits_after}/{n} after")
        print(f"runs      {summary['experiments_run']} follow-up experiments "
              f"(every action everywhere: {summary['experiments_if_every_action']})")
        if failed:
            print(f"GATE      top-1 after {summary['top1_after_rate']:.2f} is below the minimum {args.min_top1}")
    return 1 if failed else 0


def _cmd_show(args: argparse.Namespace) -> int:
    manifest = load_manifest(args.bundle)
    if args.contract:
        detail = contract_detail(args.bundle, args.contract, args.limit)
        print(json.dumps(detail, indent=2) if args.json else render_contract_detail(detail))
        return 0
    trail = diagnosis_trail(args.bundle) if args.diagnosis else None
    doc = load_json(args.bundle, "contracts.json")
    if args.json:
        return _show_json(args.bundle, manifest, doc, args.limit, trail, args.diagnosis)
    print(f"run       {manifest['run_id']}")
    print(f"verdict   {manifest['verdict'].upper()}")
    print(f"events    {manifest['events']['count']} (fingerprint {manifest['events']['fingerprint'][:16]})")
    if manifest["faults"]:
        print("faults    " + ", ".join(f["name"] for f in manifest["faults"]))
    for err in manifest["errors"]:
        print(f"error     [{err['stage']}] {err['message']}")
    results = [item["result"] for item in doc["contracts"]]
    print()
    width = max((len(r["contract_id"]) for r in results), default=8)
    for r in results:
        print(f"  {r['verdict'].upper():<12} {r['contract_id']:<{width}}  {r.get('summary', '')}")
    violations = [
        (r["contract_id"], f) for r in results for f in r.get("findings", []) if f.get("kind") == "violation"
    ]
    if violations:
        print()
        print(f"first violations ({min(args.limit, len(violations))} of {len(violations)}):")
        for cid, f in sorted(violations, key=lambda v: v[1].get("timestamp_ns") or 0)[: args.limit]:
            print(f"  {cid}  t={f.get('timestamp_ns')} ns  {f['message']}")
    loc = _read_localization(args.bundle)
    if loc and loc.get("hypotheses"):
        print()
        print(f"likely origin ({loc['status']}):")
        for rank, h in enumerate(loc["hypotheses"][:3], start=1):
            print(f"  {rank}. {h['subsystem']:<14} {h['interface'] or '-':<18} p={h['probability']:.2f}")
    failure = first_failure(args.bundle)
    if failure:
        print()
        print(render_first_failure(failure))
    if args.diagnosis:
        print()
        print(render_diagnosis_trail(trail))
    return 0


def _read_localization(bundle: Path) -> dict | None:
    """The bundle's ``localization.json``, or None for bundles made before it existed."""
    path = bundle / "localization.json"
    if not path.is_file():
        return None
    try:
        loc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return loc if isinstance(loc, dict) else None


def _localization_top(loc: dict | None) -> dict | None:
    if not loc or not loc.get("hypotheses"):
        return None
    return {"status": loc["status"],
            "top": [{k: h[k] for k in ("subsystem", "interface", "probability")} for h in loc["hypotheses"][:3]]}


def _show_json(bundle: Path, manifest: dict, doc: dict, limit: int, trail: dict | None = None, with_trail: bool = False) -> int:
    results = [item["result"] for item in doc["contracts"]]
    violations = [
        {"contract_id": r["contract_id"], "timestamp_ns": f.get("timestamp_ns"), "message": f["message"]}
        for r in results
        for f in r.get("findings", [])
        if f.get("kind") == "violation"
    ]
    violations.sort(key=lambda v: v["timestamp_ns"] or 0)
    payload = {
        "run_id": manifest["run_id"],
        "verdict": manifest["verdict"],
        "events": manifest["events"],
        "faults": [f["name"] for f in manifest["faults"]],
        "errors": manifest["errors"],
        "contracts": [
            {"contract_id": r["contract_id"], "verdict": r["verdict"], "summary": r.get("summary", "")}
            for r in results
        ],
        "violation_count": len(violations),
        "violations": violations[:limit],
        "first_failure": first_failure(bundle),
        "localization": _localization_top(_read_localization(bundle)),
    }
    if with_trail:  # only with --diagnosis; null when diagnose never ran on the bundle
        payload["diagnosis"] = trail
    print(json.dumps(payload, indent=2))
    return 0


def _cmd_metrics(args: argparse.Namespace) -> int:
    if (args.bundle is None) == (args.index is None):
        raise ConfigError("give either a bundle or --index [DB], not both and not neither")
    if args.otlp is not None:
        from crosslayer.commands.otlp import Undelivered, send

        samples = bundle_samples(args.bundle) if args.bundle is not None else index_samples(args.index)
        try:
            print(f"sent {send(args.otlp, otlp_metrics(samples))} points to {args.otlp}")
        except Undelivered as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 3
        return 0
    text = render_metrics(args.bundle) if args.bundle is not None else render_index_metrics(args.index)
    if args.out:
        write_atomic(text, args.out)
        print(f"wrote {args.out}")
    else:
        print(text, end="")
    return 0


def _cmd_compare(args: argparse.Namespace) -> int:
    comparison = compare_bundles(args.baseline, args.candidate)
    if args.explain:
        explain_comparison(comparison, args.baseline, args.candidate)
    mode = args.fail_on_change
    if args.json:
        print(json.dumps(comparison.to_dict(mode), indent=2))
    else:
        print(render_comparison(comparison))
        if mode is not None:
            print(f"changed ({mode}): {'yes' if comparison.changed(mode) else 'no'}")
    if comparison.regressions:
        return 1
    return 1 if mode is not None and comparison.changed(mode) else 0


def _cmd_adapters(args: argparse.Namespace) -> int:
    rows = []
    failed = False
    for name, target in sorted(available_adapters().items()):
        try:
            adapter = load_adapter(name)
            row = {
                "name": name,
                "target": target,
                "capabilities": sorted(adapter.capabilities()),
                "faults": [f.name for f in adapter.faults()],
                "description": adapter.describe().description,
            }
            if args.check:
                row["problems"] = check_adapter_conformance(adapter)
                failed = failed or bool(row["problems"])
            rows.append(row)
        except Exception as exc:  # noqa: BLE001 - one broken plugin must not hide the others
            rows.append({"name": name, "target": target, "error": str(exc)})
            failed = failed or args.check
    if args.json:
        print(json.dumps(rows, indent=2))
        return 1 if failed else 0
    if not rows:
        print("no adapters registered (is the package installed?)")
    for row in rows:
        print(f"{row['name']}  ({row['target']})")
        if "error" in row:
            print(f"  failed to load: {row['error']}")
            continue
        print(f"  capabilities: {', '.join(row['capabilities'])}")
        if row["faults"]:
            print(f"  faults: {', '.join(row['faults'])}")
        if row["description"]:
            print(f"  {row['description']}")
        if args.check:
            for problem in row.get("problems", []):
                print(f"  problem: {problem}")
            if not row.get("problems"):
                print("  conformance: ok")
    return 1 if failed else 0


def _file_kind(doc: object) -> str:
    """Tell CrossLayer's YAML file types apart by their top-level keys."""
    if isinstance(doc, dict):
        if "experiments" in doc:
            return "suite"
        if "cases" in doc:
            return "contract-tests"
        if "battery" in doc:
            return "mutation"
        if "waivers" in doc:
            return "waivers"
        if "seed" in doc or "adapter" in doc:
            return "experiment"
    return "contracts"


def _cmd_check(args: argparse.Namespace) -> int:
    status = 0
    files_out: list[dict] = []
    for path in args.files:
        kind = None
        try:
            kind = _file_kind(read_document(path))
            if kind == "suite":
                detail = f"suite, {len(load_suite(path).entries)} experiments"
            elif kind == "mutation":
                from crosslayer.core.mutation.campaign import load_campaign

                detail = f"mutation campaign, {len(load_campaign(path).battery)} battery experiments"
            elif kind == "waivers":
                detail = f"{len(load_waivers(path))} waivers"
            elif kind == "contract-tests":
                detail = f"contract tests, {len(load_contract_tests(path)[1])} cases"
            elif kind == "experiment":
                load_experiment(path)
                detail = "experiment"
            else:
                detail = f"{len(load_contracts_file(path))} contracts"
            files_out.append({"file": str(path), "kind": kind, "ok": True, "detail": detail, "error": None})
            if not args.json:
                print(f"ok  {path} ({detail})")
        except (ConfigError, OSError, ValueError) as exc:
            files_out.append({"file": str(path), "kind": kind, "ok": False, "detail": None, "error": str(exc)})
            if not args.json:
                print(f"bad {exc}")
            status = EXIT_CONFIG_ERROR
    if args.json:
        print(json.dumps({"ok": status == 0, "files": files_out}, indent=2))
    return status


def _cmd_contracts(args: argparse.Namespace) -> int:
    """``contracts list``: one row per contract, from one or more files."""
    rows: list[dict] = []
    for path in args.files:
        for contract in load_contracts_file(path):
            rows.append({
                "file": str(path),
                "id": contract.id,
                "kind": contract.rule.kind,
                "severity": str(contract.severity),
                "owner": contract.owner,
                "boundary": f"{contract.source} -> {contract.destination}",
                "version": contract.version,
            })
    if args.owner is not None:
        rows = [r for r in rows if r["owner"] == args.owner]
    if args.severity is not None:
        rows = [r for r in rows if r["severity"] == args.severity]
    rows.sort(key=lambda r: (r["file"], r["id"]))
    if args.json:
        print(json.dumps({"contracts": rows}, indent=2))
        return 0
    if not rows:
        print("no contracts match")
        return 0
    headers = ["id", "kind", "severity", "owner", "boundary", "version"]
    table = [[str(r[h]) for h in headers] for r in rows]
    widths = [max(len(h), *(len(t[i]) for t in table)) for i, h in enumerate(headers)]
    current_file = None
    for row, rec in zip(table, rows):
        if rec["file"] != current_file:
            if current_file is not None:
                print()
            current_file = rec["file"]
            print(current_file)
            print("  " + "  ".join(h.ljust(w) for h, w in zip(headers, widths)).rstrip())
        print("  " + "  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip())
    return 0


def _cmd_contracts_show(args: argparse.Namespace) -> int:
    """``contracts show ID FILE...``: one contract's resolved definition."""
    found: list[tuple[str, int | None, Any]] = []
    all_ids: set[str] = set()
    for path in args.files:
        lines = contract_lines(path)
        for i, contract in enumerate(load_contracts_file(path)):
            all_ids.add(contract.id)
            if contract.id == args.id:
                found.append((str(path), lines[i] if i < len(lines) else None, contract))
    if not found:
        raise ConfigError(f"no contract with id {args.id!r}; ids found: {', '.join(sorted(all_ids)) or '(none)'}")
    if len(found) > 1:
        where = ", ".join(f"{f}:{ln}" if ln else f for f, ln, _ in found)
        raise ConfigError(f"contract id {args.id!r} is defined more than once: {where}")
    file, line, contract = found[0]
    definition = contract.definition
    rule = definition["rule"]
    doc = {
        "id": contract.id,
        "file": file,
        "line": line,
        "title": contract.title,
        "description": contract.description,
        "owner": contract.owner,
        "boundary": {"source": contract.source, "destination": contract.destination},
        "severity": str(contract.severity),
        "on_fail": str(contract.on_fail),
        "version": contract.version,
        "tags": list(contract.tags),
        "rule": dict(rule),
        "precondition": definition.get("precondition"),
        "evidence": [dict(s) for s in ([definition["evidence"]] if isinstance(definition.get("evidence"), dict) else definition.get("evidence", []))],
    }
    if args.json:
        print(json.dumps(doc, indent=2))
        return 0

    def compact(value: Any) -> str:
        return json.dumps(value, separators=(", ", ": "))

    print(f"{doc['id']}  ({file}{f':{line}' if line else ''})")
    print(f"  title        {doc['title']}")
    if doc["description"]:
        print(f"  description  {' '.join(doc['description'].split())}")
    print(f"  owner        {doc['owner']}")
    print(f"  boundary     {contract.source} -> {contract.destination}")
    print(f"  severity     {doc['severity']}")
    print(f"  on_fail      {doc['on_fail']}")
    print(f"  version      {doc['version']}")
    if doc["tags"]:
        print(f"  tags         {', '.join(doc['tags'])}")
    print(f"  rule         {rule.get('kind')}")
    for key, value in rule.items():
        if key != "kind":
            print(f"    {key}: {compact(value)}")
    print(f"  precondition {compact(doc['precondition']) if doc['precondition'] is not None else '-'}")
    if doc["evidence"]:
        print("  evidence")
        for selector in doc["evidence"]:
            print(f"    {compact(selector)}")
    else:
        print("  evidence     -")
    return 0


def _cmd_contracts_unused(args: argparse.Namespace) -> int:
    """``contracts unused BUNDLE FILE...``: contracts that had nothing to check in the bundle."""
    load_manifest(args.bundle)
    events_path = args.bundle / "normalized_events.jsonl"
    try:
        events = read_events_jsonl(events_path)
    except (OSError, ValueError) as exc:
        raise ConfigError(f"unreadable events: {exc}", location=str(events_path)) from exc
    entries: list[dict[str, Any]] = []
    for path in args.files:
        lines = contract_lines(path)
        contracts = load_contracts_file(path)
        for i, usage in enumerate(contract_usage(contracts, events)):
            entries.append({
                "id": usage.contract.id,
                "owner": usage.contract.owner,
                "file": str(path),
                "line": lines[i] if i < len(lines) else None,
                "selected": usage.selected,
                "total": usage.total,
                "unused": usage.unused,
            })
    unused = [e for e in entries if e["unused"]]
    if args.json:
        print(json.dumps({"bundle": str(args.bundle), "events": len(events), "checked": len(entries),
                          "unused": unused, "contracts": entries}, indent=2))
    elif not unused:
        print(f"all {len(entries)} contracts had something to check ({len(events)} events in the bundle)")
    else:
        print(f"{len(unused)} of {len(entries)} contracts had nothing to check ({len(events)} events in the bundle)")
        for e in unused:
            where = f"{e['file']}:{e['line']}" if e["line"] else e["file"]
            print(f"  {e['id']}  owner {e['owner']}  {where}")
    return 1 if unused else 0


def _cmd_test_contracts(args: argparse.Namespace) -> int:
    if args.junit is not None:
        _check_writable(args.junit, "--junit")
    failed = 0
    reports = []
    uncovered_total: list[str] = []
    files_out: list[dict] = []
    for path in args.files:
        report = run_contract_tests(path)
        reports.append(report)
        uncovered = report.uncovered()
        if args.json:
            files_out.append({
                "file": str(path),
                "cases": [{
                    "contract_id": r.case.contract_id,
                    "name": r.case.name,
                    "expect": r.case.expect.value,
                    "actual": r.actual.value,
                    "passed": r.passed,
                    "problems": r.problems,
                } for r in report.results],
                "coverage": {
                    "covered": len(report.contracts) - len(uncovered),
                    "total": len(report.contracts),
                    "uncovered": uncovered,
                },
            })
        else:
            print(path)
            for r in report.results:
                mark = "ok  " if r.passed else "FAIL"
                print(f"  {mark} [{r.case.contract_id}] {r.case.name}")
                for problem in r.problems:
                    print(f"         {problem}")
            covered = len(report.contracts) - len(uncovered)
            print(f"  coverage: {covered}/{len(report.contracts)} contracts have a passing known-good and known-bad case")
            for cid in uncovered:
                have = sorted(v.value for v in report.coverage()[cid]) or ["none"]
                print(f"    missing: {cid} (demonstrated: {', '.join(have)})")
        failed += sum(not r.passed for r in report.results)
        uncovered_total += uncovered
    status = 1 if failed or (args.require_coverage and uncovered_total) else 0
    if args.junit is not None:
        args.junit.write_text(render_contract_tests_junit(reports), encoding="utf-8", newline="\n")
    if args.json:
        print(json.dumps({"passed": status == 0, "failed_cases": failed, "files": files_out}, indent=2))
    else:
        print("all cases passed" if not failed else f"{failed} case(s) failed")
    return status


def _cmd_lint(args: argparse.Namespace) -> int:
    targets: list[tuple[str, list]] = []
    for path in args.files:
        kind = _file_kind(read_document(path))
        if kind == "suite":
            for entry in load_suite(path).entries:
                targets.append((f"{path} [{entry.id}]", lint_experiment(entry.experiment)))
        elif kind == "experiment":
            targets.append((str(path), lint_experiment(load_experiment(path))))
        elif kind == "contract-tests":
            if not args.json:
                print(f"{path}: contract tests are checked with `crosslayer test-contracts`")
        else:
            targets.append((str(path), lint_contract_file(path, args.adapter)))

    worst = 0
    targets = [(label, [f for f in findings if f.level.at_least(args.min_level)]) for label, findings in targets]
    for label, findings in targets:
        if not args.json:
            print(f"{label}: {len(findings)} finding(s)")
            for finding in findings:
                print("  " + (finding.with_suggestion_text().replace("\n", "\n  ") if args.fix_suggestions
                               else str(finding)))
        if any(f.level is LintLevel.ERROR for f in findings):
            worst = 1
        elif args.strict and any(f.level is LintLevel.WARNING for f in findings):
            worst = 1
    if args.json:
        doc = {"passed": worst == 0, "targets": [{
            "target": label,
            "findings": [{"code": f.code, "level": f.level.value, "contract_id": f.contract_id,
                          "message": f.message, **({"suggestion": f.suggestion} if args.fix_suggestions else {})}
                         for f in findings],
        } for label, findings in targets]}
        print(json.dumps(doc, indent=2))
    return worst


def _jobs(text: str) -> int:
    if text == "auto":
        return os.cpu_count() or 1
    try:
        jobs = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a positive integer or 'auto', got {text!r}") from None
    if jobs < 1:
        raise argparse.ArgumentTypeError(f"expected a positive integer or 'auto', got {text!r}")
    return jobs


def _count(text: str) -> int:
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got {text!r}")
    return int(text)


def _severity(text: str) -> Criticality:
    try:
        return Criticality(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"unknown severity {text!r}; use one of {', '.join(c.value for c in Criticality)}") from None


def _lint_level(text: str) -> LintLevel:
    try:
        return LintLevel(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"unknown level {text!r}; use one of {', '.join(lv.value for lv in LintLevel)}") from None


def _retries(text: str) -> int:
    try:
        retries = int(text)
    except ValueError:
        retries = -1
    if not 0 <= retries <= MAX_RETRIES:
        raise argparse.ArgumentTypeError(f"expected an integer from 0 to {MAX_RETRIES}, got {text!r}")
    return retries


def shard_arg(text: str) -> Shard:
    try:
        return Shard.parse(text)
    except ConfigError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def _id_list(text: str) -> list[str]:
    names = [part.strip() for part in text.split(",")]
    if not all(names):
        raise argparse.ArgumentTypeError(f"expected comma-separated experiment ids, got {text!r}")
    return names


def _select_changed(suite: Suite, ref: str) -> ChangeSelection:
    where = suite.source_path.parent if suite.source_path else Path.cwd()
    return ChangeSelection(ref, frozenset(select_changed(suite, changed_files(ref, where))))


def _list_suite(suite: Suite, args: argparse.Namespace) -> int:
    """``suite --list``: the plan in execution order, marking what --only/--since-ref would run."""
    selected: set[str] | None = None
    if args.only:
        selected = select_entries(suite, [n for group in args.only for n in group])
    elif args.since_ref is not None:
        selected = set(_select_changed(suite, args.since_ref).ids)
    if args.shard is not None:
        assignment = split_suite(suite, selected, args.shard.count, args.durations)
        selected = {i for i, n in assignment.items() if n == args.shard.index}
    entries = plan_entries(suite, selected)
    count = sum(1 for e in entries if e["selected"])
    if args.json:
        print(json.dumps({"suite": suite.name, "total": len(entries), "selected": count,
                          "only": [n for group in args.only for n in group] if args.only else None,
                          "since_ref": args.since_ref, "experiments": entries}, indent=2))
        return 0
    print(f"suite     {suite.name} ({len(entries)} experiments, {count} would run)")
    width = max((len(e["id"]) for e in entries), default=0)
    adapter_width = max((len(e["adapter"]) for e in entries), default=0)
    for e in entries:
        after = f"  after {', '.join(e['depends_on'])}" if e["depends_on"] else ""
        print(f"  {'run ' if e['selected'] else 'skip'} {e['id']:<{width}}  {e['adapter']:<{adapter_width}}  "
              f"expect {e['expect'].upper()}{after}")
    return 0


def _check_writable(path: Path, flag: str) -> None:
    """Fail with a config error before anything runs if ``path`` cannot be written."""
    if path.is_dir():
        raise ConfigError(f"{flag}: {path} is a directory; give a file path")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8"):
            pass
    except OSError as exc:
        raise ConfigError(f"{flag}: cannot write {path}: {exc.strerror or exc}") from None


def check_report_paths(args: argparse.Namespace) -> None:
    """Refuse an unusable ``--junit``, ``--summary-json`` or ``--summary-md`` before anything runs."""
    if args.junit is not None and args.junit.is_dir():
        raise ConfigError(f"--junit: {args.junit} is a directory; give a file path")
    if args.summary_json is not None:
        _check_writable(args.summary_json, "--summary-json")
    if args.summary_md is not None:
        _check_writable(args.summary_md, "--summary-md")


def _cmd_suite(args: argparse.Namespace) -> int:
    suite = load_suite(args.suite)
    if args.since_ref is not None and args.only:
        raise ConfigError("--since-ref and --only cannot be combined")
    if args.json and not args.list:
        raise ConfigError("--json is only valid with --list")
    if args.list and args.junit is not None:
        raise ConfigError("--list runs nothing, so it writes no --junit file")
    if args.summary_json is not None and args.list:
        raise ConfigError("--list runs nothing, so it writes no --summary-json file")
    if args.summary_md is not None and args.list:
        raise ConfigError("--list runs nothing, so it writes no --summary-md file")
    check_report_paths(args)
    if args.list:
        return _list_suite(suite, args)
    print(f"suite     {suite.name} ({len(suite.entries)} experiments)")

    def show(r: SuiteEntryResult) -> None:
        if r.skip_reason == OTHER_SHARD:
            return
        verdict = r.verdict.upper() if r.verdict else "-"
        detail = f"blocked by {', '.join(r.blocked_by)}" if r.blocked_by else (r.run_id or "")
        if r.status == "flaky":
            detail += f" (met on attempt {len(r.attempts)})"
        elif r.status == "unmet" and len(r.attempts) > 1:
            detail += f" (after {len(r.attempts)} attempts)"
        if r.status == "skipped":
            detail = r.skip_reason or ""
        detail += "".join(f"; waived {u.waiver.contract}" for u in r.waived) + (f"; {r.note}" if r.note else "")
        print(f"  {r.status.upper():<8} {r.entry.id:<24} expect {r.entry.expect.upper():<12} got {verdict:<12} {detail}")

    if args.durations is not None and args.shard is None:
        raise ConfigError("--durations balances shards; give --shard I/N as well")
    since = None
    if args.since_ref is not None:
        since = _select_changed(suite, args.since_ref)
        print(f"since     {args.since_ref}: {len(since.ids)} of {len(suite.entries)} experiments affected")
    started = time.monotonic()
    waivers = load_waivers(args.waivers) if args.waivers else ()
    outcome = SuiteRunner(args.out, jobs=args.jobs, fail_on=args.fail_on, retries=args.retries, waivers=waivers).run(
        suite, on_result=show, fail_fast=args.fail_fast,
        only=[n for group in args.only for n in group] if args.only else None, since=since,
        shard=args.shard, durations=args.durations)
    return report_suite(outcome, time.monotonic() - started, args)


def report_suite(outcome: SuiteResult, seconds: float, args: argparse.Namespace, *, quiet: bool = False) -> int:
    """Write the files asked for, print the outcome, and return the exit code (suite, merge, jobs)."""
    if args.summary_json is not None:
        args.summary_json.write_text(render_suite_summary(outcome, seconds),
                                     encoding="utf-8", newline="\n")
    if args.summary_md is not None:
        args.summary_md.write_text(render_suite_summary_md(outcome, seconds),
                                   encoding="utf-8", newline="\n")
    if args.junit is not None:
        args.junit.parent.mkdir(parents=True, exist_ok=True)
        args.junit.write_text(render_suite_junit(outcome), encoding="utf-8", newline="\n")
    if quiet:
        return 0 if outcome.passed else 1
    for r in outcome.results:
        for use in r.waived:
            print(f"waived    {r.entry.id}: {use.waiver.describe()}: {use.violations} violations")
    for message in waiver_messages(outcome.waivers):
        print(message)
    part = outcome.shard is not None and outcome.shard["count"] > 1
    if part and outcome.shard:
        mine = sum(r.skip_reason not in (OTHER_SHARD, NOT_SELECTED) for r in outcome.results)
        print(f"shard     {outcome.shard['index']}/{outcome.shard['count']}: {mine} of {len(outcome.results)} experiments")
    print(f"result    {'PASSED' if outcome.passed else 'FAILED'}"
          + (" (this shard only; crosslayer merge decides the suite)" if part else ""))
    print(f"output    {outcome.suite_dir}")
    if args.junit is not None:
        print(f"junit     {args.junit}")
    if args.summary_json is not None:
        print(f"summary   {args.summary_json}")
    if args.summary_md is not None:
        print(f"summary   {args.summary_md}")
    return 0 if outcome.passed else 1


def _cmd_mutate(args: argparse.Namespace) -> int:
    from dataclasses import replace

    from crosslayer.core.mutation.campaign import CampaignRunner, load_campaign

    campaign = load_campaign(args.campaign)
    overrides = {k: v for k, v in (("sample", args.sample), ("seed", args.seed)) if v is not None}
    campaign = replace(campaign, **overrides)
    only = {name for group in args.only or [] for name in group}
    if args.durations is not None and args.shard is None:
        raise ConfigError("--durations balances shards; give --shard I/N as well")
    if args.shard is not None and args.min_score is not None:
        raise ConfigError("a shard's score is not the campaign's; give --min-score to `crosslayer merge`")
    if args.junit is not None:
        if args.list:
            raise ConfigError("--list runs nothing, so it writes no --junit file")
        _check_writable(args.junit, "--junit")  # before the campaign, not after it
    runner = CampaignRunner(args.out, jobs=args.jobs, only=only or None, shard=args.shard, durations=args.durations)
    if args.list:
        chosen = runner.chosen(campaign, runner.population(campaign))
        parts = runner.split(chosen, args.shard) if args.shard else {}
        for m in chosen:
            if args.shard and parts[m.id] != args.shard.index:
                continue
            print(f"{m.id:<44} {m.subsystem or '-':<10} {m.description}")
        return 0

    tally: dict[str, int] = {}

    def show(r: dict[str, Any]) -> None:
        tally[r["status"]] = tally.get(r["status"], 0) + 1
        if not args.json and r["status"] in ("survived", "inconclusive", "error"):
            print(f"  {r['status'].upper():<12} {r['description']}")
        elif not args.json and sum(tally.values()) % 100 == 0:
            print(f"  ... {sum(tally.values())} mutants: " + ", ".join(f"{n} {s}" for s, n in sorted(tally.items())))

    outcome = runner.run(campaign, on_result=show)
    if args.junit is not None:
        from crosslayer.core.mutation.junit import render_junit

        args.junit.write_text(render_junit(outcome.results), encoding="utf-8", newline="\n")
    return report_campaign(outcome, args)


def report_campaign(outcome: CampaignResult, args: argparse.Namespace) -> int:
    """Print a campaign's outcome and return the exit code (mutate, merge)."""
    summary = outcome.results["summary"]
    failed = args.min_score is not None and (summary["score"] is None or summary["score"] < args.min_score)
    errors = summary["counts"]["error"]
    status = 1 if failed or errors or outcome.conflicts else 0
    if args.json:
        print(json.dumps({"summary": summary, "conflicts": outcome.conflicts, "output": str(outcome.out_dir)}, indent=2))
        return status
    counts, loc, diag = summary["counts"], summary["localization"], summary["diagnosis"]
    score = "n/a" if summary["score"] is None else f"{summary['score']:.1%}"
    raw = "n/a" if summary["score_unreviewed"] is None else f"{summary['score_unreviewed']:.1%}"
    shard = outcome.results["shard"]
    if shard:
        print(f"shard     {shard['index']}/{shard['count']}: {outcome.results['selected']} of {shard['selected']} selected "
              "mutants; crosslayer merge gives the campaign's score")
    print(f"mutants   {outcome.results['selected']} of {outcome.results['population']}: "
          + ", ".join(f"{n} {s}" for s, n in counts.items() if n))
    print(f"score     {score} ({summary['detected']}/{summary['valid']} detected); "
          f"{raw} counting reviewed equivalents as missed")
    if loc["scored"]:
        print(f"localize  top-1 {loc['top1']}/{loc['scored']}, top-3 {loc['top3']}/{loc['scored']}, "
              f"confident {loc['confident_right']}/{loc['confident']} right")
    if diag:
        print(f"diagnose  top-1 {diag['top1_before']}/{diag['scored']} -> {diag['top1_after']}/{diag['scored']} "
              f"after {diag['experiments_run']} follow-up runs")
    for conflict in outcome.conflicts:
        print(f"CONFLICT  {conflict}")
    if failed:
        print(f"GATE      score {score} is below the minimum {args.min_score:.1%}")
    if errors:
        print(f"ERRORS    {errors} mutants could not be judged; they count as not detected")
    print(f"output    {outcome.out_dir}")
    return status


def _cmd_diff_contracts(args: argparse.Namespace) -> int:
    changes = diff_contracts(load_contracts_file(args.old), load_contracts_file(args.new))
    loosened = [c for c in changes if c.loosened]
    failed = any(c.problem for c in changes) or (args.fail_on_loosened and bool(loosened))
    if args.json:
        print(json.dumps({
            "ok": not failed,
            "loosened": [{"contract_id": c.contract_id, "owner": c.owner, "reasons": c.loosened} for c in loosened],
            "changes": [
                {"contract_id": c.contract_id, "owner": c.owner, "kind": c.kind,
                 "old_version": c.old_version, "new_version": c.new_version,
                 "fields": c.fields, "previous_owner": c.previous_owner, "problem": c.problem}
                for c in changes
            ],
        }, indent=2))
    elif args.markdown:
        print(render_changelog(changes), end="")
    else:
        if not changes:
            print("no contract changes")
        for c in changes:
            flag = f"  PROBLEM: {c.problem}" if c.problem else ""
            print(f"{c.owner:<16} {c.contract_id:<36} {c.describe()}{flag}")
    if args.fail_on_loosened and loosened and not args.json:
        print(f"{len(loosened)} contract(s) loosened; failing because of --fail-on-loosened")
    return 1 if failed else 0


def _cmd_new_profile(args: argparse.Namespace) -> int:
    from crosslayer.core.artifacts.metrics import write_atomic
    from crosslayer.integrations.textlog.draft import draft, why_unmatched
    from crosslayer.integrations.textlog.profile import load_profile

    out = args.dir / f"{args.name}.yaml"
    if args.sample is None:
        raise ConfigError("a profile is drafted from a log: give --from LOG", location="new profile")
    if out.exists():
        raise ConfigError("already exists", location=str(out))
    try:
        lines = args.sample.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        raise ConfigError(f"cannot read the log: {exc}", location=str(args.sample)) from exc
    found = draft(args.name, lines, args.sample.name)
    write_atomic(found.text, out)
    left, examples = why_unmatched(load_profile(str(out.resolve()), Path.cwd(), loc="new profile"), lines)
    print(f"created {out}: {found.rules} rule(s) match {found.lines - left} of {found.lines} lines")
    for text in examples:
        print(f"  no rule: {text}")
    if found.needs:
        print(f"the log does not say its {' or '.join(found.needs)}: give {'it' if len(found.needs) == 1 else 'them'} "
              "in the profile's timestamp or in the experiment's source")
    print("next: rename the rules and attributes, delete what you do not need, and try it with "
          f"`crosslayer monitor {args.sample} --raw --adapter textlog --set profile={out}`")
    return 0


def _cmd_new(args: argparse.Namespace) -> int:
    if args.kind == "profile":
        return _cmd_new_profile(args)
    root = create_adapter_project(args.name, args.dir)
    print(f"created {root}")
    print("next:")
    print(f"  cd {root}")
    print("  pip install -e .")
    print("  pytest                       # passes before any edits")
    print(f"  then follow {root / 'README.md'}")
    return 0


def _schemas() -> dict[str, Callable[[], dict[str, Any]]]:
    """Core schemas plus those that integrations ship."""
    from crosslayer.integrations.rv32i.profile_schema import core_profile_schema

    return {**SCHEMAS, "rv32i-core-profile": core_profile_schema}


def _schema_text(name: str) -> str:
    return json.dumps(_schemas()[name](), indent=2) + "\n"


def _check_schemas(directory: Path) -> int:
    """Compare every generated schema with the file in ``directory``."""
    stale: list[str] = []
    for name in _schemas():
        path = directory / f"{name}.schema.json"
        if not path.is_file():
            stale.append(f"missing: {path}")
        elif path.read_bytes().replace(b"\r\n", b"\n") != _schema_text(name).encode("utf-8"):
            stale.append(f"differs: {path}")
    for line in stale:
        print(line)
    if stale:
        print(f"{len(stale)} schema file(s) out of date; run: crosslayer schema --write {directory}")
        return 1
    print(f"schemas in {directory} are up to date")
    return 0


def _cmd_schema(args: argparse.Namespace) -> int:
    if args.check:
        return _check_schemas(args.check)
    if args.write:
        args.write.mkdir(parents=True, exist_ok=True)
        for name in _schemas():
            path = args.write / f"{name}.schema.json"
            path.write_text(_schema_text(name), encoding="utf-8", newline="\n")
            print(f"wrote {path}")
        return 0
    if args.name is None:
        print("available schemas: " + ", ".join(_schemas()))
        return 0
    print(_schema_text(args.name), end="")
    return 0


def _verify_one(path: Path, signers: Path | None = None) -> list[str]:
    """Problems with the bundle; with ``signers``, not being signed by one of them is a problem too."""
    def check(bundle: Path) -> list[str]:
        problems = verify_bundle(bundle)
        if signers is not None:
            from crosslayer.core.artifacts.signing import signer_of

            signer, why = signer_of(bundle, signers)
            problems += [why] if signer is None else []
        return problems

    return verify_archive(path, check) if path.is_file() else check(path)


def _verify_targets(paths: list[Path]) -> list[Path]:
    """Bundles, zip archives and every bundle under a directory, in argument order, without repeats."""
    targets: list[Path] = []
    for path in paths:
        if path.is_file():
            found = [path]
        else:
            found = find_bundles(path)
            if not found:
                raise ConfigError(f"no run bundles found (no {MANIFEST} under it)", location=str(path))
        targets += [t for t in found if t not in targets]
    return targets


def _cmd_verify_many(args: argparse.Namespace) -> int:
    results: list[dict[str, Any]] = []
    for target in _verify_targets(args.bundle):
        try:
            results.append({"bundle": str(target), "intact": False, "problems": _verify_one(target, args.signers), "error": None})
        except ConfigError as exc:
            results.append({"bundle": str(target), "intact": False, "problems": [], "error": str(exc)})
        entry = results[-1]
        entry["intact"] = not entry["problems"] and entry["error"] is None
    failed = sum(1 for r in results if r["problems"])
    errors = sum(1 for r in results if r["error"] is not None)
    code = 4 if errors else 1 if failed else 0
    if args.json:
        print(json.dumps({"ok": code == 0, "bundles": results}, indent=2))
        return code
    for entry in results:
        if entry["error"] is not None:
            print(f"error   {entry['bundle']}: {entry['error']}")
        elif entry["problems"]:
            print(f"FAIL    {entry['bundle']}")
            for problem in entry["problems"]:
                print(f"          {problem}")
        else:
            print(f"ok      {entry['bundle']}")
    print(f"{len(results)} bundle(s): {len(results) - failed - errors} intact, {failed} failed, {errors} unreadable")
    return code


def _cmd_verify(args: argparse.Namespace) -> int:
    single = len(args.bundle) == 1 and (args.bundle[0].is_file() or (args.bundle[0] / MANIFEST).is_file()
                                        or not args.bundle[0].is_dir())
    if not single:
        return _cmd_verify_many(args)
    problems = _verify_one(args.bundle[0], args.signers)
    if args.json:
        print(json.dumps({"intact": not problems, "problems": problems}, indent=2))
        return 1 if problems else 0
    for problem in problems:
        print(problem)
    print(("bundle intact" + (" and signed" if args.signers else "")) if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


def _cmd_export(args: argparse.Namespace) -> int:
    try:
        archive = export_bundle(args.bundle, args.out, verify=not args.no_verify)
    except ArchiveVerificationError as exc:
        if args.json:
            print(json.dumps({"archive": None, "problems": exc.problems}, indent=2))
        else:
            print(f"error: {exc}", file=sys.stderr)
            for problem in exc.problems:
                print(f"  {problem}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"archive": str(archive), "bytes": archive.stat().st_size}, indent=2))
    else:
        print(f"wrote {archive} ({archive.stat().st_size} bytes); check it with: crosslayer verify {archive}")
    return 0


def _cmd_index(args: argparse.Namespace) -> int:
    if args.index_command == "add":
        with RunIndex(args.db, create=True) as index:
            outcomes = index.add(args.paths)
        added = sum(o.added for o in outcomes)
        if args.json:
            print(json.dumps({"db": str(args.db), "added": added, "unchanged": len(outcomes) - added,
                              "bundles": [{"bundle": str(o.bundle), "run_id": o.run_id, "added": o.added}
                                          for o in outcomes]}, indent=2))
        else:
            for o in outcomes:
                print(f"{'added    ' if o.added else 'unchanged'} {o.run_id}")
            print(f"index     {args.db}: {added} added, {len(outcomes) - added} already indexed")
        return 0
    if args.index_command == "import-suite":
        with RunIndex(args.db, create=True) as index:
            report = index.import_suite(args.directory)
        if args.json:
            print(json.dumps({
                "db": str(args.db), "added": len(report.added), "skipped": len(report.skipped),
                "unreadable": len(report.unreadable),
                "bundles": [{"bundle": str(o.bundle), "run_id": o.run_id, "status": "added" if o.added else "skipped"}
                            for o in sorted(report.added + report.skipped, key=lambda o: str(o.bundle))],
                "problems": [{"bundle": str(b), "reason": why} for b, why in report.unreadable]}, indent=2))
        else:
            for o in report.added:
                print(f"added      {o.run_id}")
            for bundle, why in report.unreadable:
                print(f"unreadable {bundle}: {why}")
            print(f"index     {args.db}: {len(report.added)} added, {len(report.skipped)} skipped (already indexed), "
                  f"{len(report.unreadable)} unreadable")
        return 0
    if args.index_command == "export":
        with RunIndex(args.db) as index:
            counts = index.export_csv(args.csv)
        if args.json:
            print(json.dumps({"db": str(args.db), "directory": str(args.csv),
                              "files": {f"{table}.csv": rows for table, rows in counts.items()}}, indent=2))
        else:
            for table, rows in counts.items():
                print(f"wrote {args.csv / (table + '.csv')} ({rows} row(s))")
        return 0
    if args.index_command == "query":
        if args.list and (args.sql is not None or args.named is not None):
            raise ConfigError("--list cannot be combined with SQL or --named", location="index query")
        if args.list:
            if args.json:
                print(json.dumps({"presets": [{"name": p.name, "description": p.description, "columns": list(p.columns)}
                                              for p in PRESETS.values()]}, indent=2))
            else:
                for p in PRESETS.values():
                    print(f"{p.name:<22} {p.description}\n{'':<22} columns: {', '.join(p.columns)}")
            return 0
        if (args.sql is None) == (args.named is None):
            raise ConfigError("give exactly one of SQL, --named NAME, or --list", location="index query")
        sql = args.sql if args.named is None else get_preset(args.named).sql
        with RunIndex(args.db) as index:
            q_cols, q_rows = index.query(sql)
        if args.json:
            print(json.dumps({"db": str(args.db), "columns": q_cols, "rows": [dict(zip(q_cols, qr)) for qr in q_rows]},
                             indent=2))
        elif args.csv:
            writer = csv.writer(sys.stdout, lineterminator="\n")
            writer.writerow(q_cols)
            writer.writerows(["" if v is None else v for v in qr] for qr in q_rows)
        else:
            cells = [["" if v is None else str(v) for v in qr] for qr in q_rows]
            widths = [max([len(c)] + [len(cell[i]) for cell in cells]) for i, c in enumerate(q_cols)]
            print("  ".join(c.ljust(w) for c, w in zip(q_cols, widths)).rstrip())
            for cell in cells:
                print("  ".join(v.ljust(w) for v, w in zip(cell, widths)).rstrip())
            print(f"({len(q_rows)} row(s))")
        return 0
    if args.index_command == "prune":
        with RunIndex(args.db) as index:
            pruned, kept = index.prune(keep_last=args.keep_last, experiment=args.experiment, dry_run=args.dry_run)
        if args.json:
            print(json.dumps({"db": str(args.db), "dry_run": args.dry_run, "kept": kept, "pruned": [
                {"run_id": d.run_id, "bundle_path": d.bundle_path, "experiment": d.experiment, "seed": d.seed,
                 "started_at": d.started_at} for d in pruned]}, indent=2))
        else:
            verb = "would remove" if args.dry_run else "removed"
            for d in pruned:
                print(f"{verb:<12} {d.started_at or '-':<25} {d.experiment:<44} seed {d.seed!s:<6} {d.run_id}")
            print(f"index     {args.db}: {verb} {len(pruned)} run(s), kept {kept}; bundles on disk are untouched")
        return 0
    if args.index_command == "verify":
        with RunIndex(args.db) as index:
            checked = index.verify(forget=args.forget)
        bad = [v for v in checked if v.status != "ok"]
        if args.json:
            print(json.dumps({"db": str(args.db), "checked": len(checked), "ok": len(checked) - len(bad),
                              "forgotten": len(bad) if args.forget else 0, "problems": [
                {"run_id": v.run_id, "experiment": v.experiment, "bundle_path": v.bundle_path,
                 "status": v.status, "details": v.problems} for v in bad]}, indent=2))
        else:
            for v in bad:
                print(f"{v.status:<10} {v.run_id}  {v.bundle_path}")
                for detail in v.problems:
                    print(f"           {detail}")
            tail = f", forgot {len(bad)} run(s)" if args.forget else ""
            print(f"index     {args.db}: {len(checked)} run(s) checked, {len(checked) - len(bad)} ok, "
                  f"{len(bad)} missing or changed{tail}")
        return 1 if bad and not args.forget else 0
    if args.index_command == "summary":
        with RunIndex(args.db) as index:
            doc = index.summary()
        if args.json:
            print(json.dumps(doc, indent=2))
        else:
            print(f"index     {doc['db']}")
            print(f"runs      {doc['runs']} across {doc['experiments']} experiment(s)")
            print(f"range     {doc['first_started_at'] or '-'} .. {doc['last_started_at'] or '-'}")
            print("verdicts  " + (", ".join(f"{k} {v}" for k, v in doc["verdicts"].items()) or "none"))
            print(f"missing   {len(doc['missing_bundles'])} bundle(s) no longer on disk")
            for m in doc["missing_bundles"]:
                print(f"            {m['run_id']}  {m['bundle_path']}")
            print("most failing contracts")
            for c in doc["top_failing_contracts"]:
                print(f"  {c['failures']:>4} fail / {c['runs']:<4} runs  {c['contract_id']}")
            if not doc["top_failing_contracts"]:
                print("  none")
        return 0
    since = parse_since(args.since) if args.since else None
    with RunIndex(args.db) as index:
        wanted = list(dict.fromkeys(args.contract))
        unknown = [c for c in wanted if c not in index.known_contracts()]
        if unknown:
            raise ConfigError(f"no contract {', '.join(repr(c) for c in unknown)} in the index", location=str(args.db))
        runs = index.runs(experiment=args.experiment, verdict=args.verdict, since=since, limit=args.limit,
                          contracts=wanted)
    if args.json:
        print(json.dumps({"runs": runs}, indent=2))
        return 0
    for r in runs:
        failing = sum(c["verdict"] in ("fail", "error") for c in r["contracts"])
        print(f"{r['started_at'] or '-':<25} {r['verdict']:<12} {r['experiment']:<44} seed {r['seed']!s:<6} "
              f"{failing} failing  {r['run_id']}")
    print(f"{len(runs)} run(s)")
    return 0


def _cmd_history(args: argparse.Namespace) -> int:
    if args.owner is not None:
        return owner_history(args)
    if args.contract_id is None:
        raise ConfigError("give a contract id or --owner NAME")
    since = parse_since(args.since) if args.since else None
    with RunIndex(args.db) as index:
        rows = index.history(args.contract_id, experiment=args.experiment, verdict=args.verdict, since=since,
                             limit=args.limit)
        if not rows and args.contract_id not in index.known_contracts():
            raise ConfigError(f"no contract {args.contract_id!r} in the index", location=str(args.db))
    if args.json:
        print(json.dumps({"contract": args.contract_id, "results": rows}, indent=2))
        return 0
    for r in rows:
        at = f"  first violation {r['first_violation_ns'] / 1e6:.3f} ms" if r["first_violation_ns"] is not None else ""
        print(f"{r['started_at'] or '-':<25} {r['verdict']:<12} {r['experiment']:<44} seed {r['seed']!s:<6} "
              f"{r['run_id']}{at}")
    print(f"{len(rows)} result(s) for {args.contract_id}")
    return 0


def _cmd_regressions(args: argparse.Namespace) -> int:
    with RunIndex(args.db) as index:
        runs = index.runs(experiment=args.experiment)
    if not runs:
        raise ConfigError("no runs in the index" + (f" for experiment {args.experiment!r}" if args.experiment else ""),
                          location=str(args.db))
    reports = analyze(runs, Tolerances(args.timing_tolerance, args.min_seconds, args.violation_tolerance))
    regressed = has_regression(reports, args.kind)
    if args.json:
        print(json.dumps({"regression": regressed, "kinds": list(args.kind) if args.kind else None,
                          "failing": len(failing_findings(reports, args.kind)),
                          "series": [r.to_dict() for r in reports]}, indent=2))
    else:
        print(render(reports))
    return 1 if regressed else 0


def _cmd_dashboard(args: argparse.Namespace) -> int:
    with RunIndex(args.db) as index:
        runs = index.runs(experiment=args.experiment)
    if not runs and not args.json:  # --json reports an empty index as empty sections
        raise ConfigError("no runs in the index" + (f" for experiment {args.experiment!r}" if args.experiment else ""),
                          location=str(args.db))
    data = dashboard_data(runs, title=args.title)
    page = render_dashboard_data(data)
    try:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(page, encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot write the dashboard: {exc}", location=str(args.out)) from exc
    if args.json:  # stdout carries only the document; the page is still written
        print(json.dumps(data, indent=2))
    else:
        print(f"dashboard {args.out} ({len(runs)} run(s))")
    return 0


def _cmd_flaky(args: argparse.Namespace) -> int:
    with RunIndex(args.db) as index:
        runs = index.runs(experiment=args.experiment)
    if not runs:
        raise ConfigError("no runs in the index" + (f" for experiment {args.experiment!r}" if args.experiment else ""),
                          location=str(args.db))
    findings = find_flaky(runs, min_runs=args.min_runs)
    if args.suggest_waivers:
        if args.json:
            raise ConfigError("--suggest-waivers prints YAML; it cannot be combined with --json")
        print(suggest_waivers(findings, dt.datetime.now(dt.timezone.utc).date()), end="")
        return 1 if findings and args.fail_on_flaky else 0
    checked = repeated_series(runs, min_runs=args.min_runs)
    if args.json:
        print(json.dumps({"flaky": bool(findings), "series_checked": checked,
                          "findings": [f.to_dict() for f in findings]}, indent=2))
    else:
        print(render_flaky(findings, series=checked))
    return 1 if findings and args.fail_on_flaky else 0


def _installed_version() -> str:
    from importlib import metadata

    try:
        return metadata.version("crosslayer")
    except metadata.PackageNotFoundError:
        return "unknown"


class _Parser(argparse.ArgumentParser):
    """A mistyped option is a config error. argparse's own exit code, 2, would tell CI that a run was inconclusive."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(EXIT_CONFIG_ERROR, f"{self.prog}: error: {message}\n")


def add_report_args(parser: argparse.ArgumentParser) -> None:
    """The report files of a suite outcome (suite, merge, jobs)."""
    parser.add_argument("--junit", type=Path, metavar="PATH",
                        help="also write one JUnit file for the whole suite: a test suite per experiment")
    parser.add_argument("--summary-json", type=Path, metavar="PATH",
                        help="also write the suite summary as JSON: per experiment (sweeps as id@seed) the "
                             "verdict, expected verdict, status, bundle path and seconds, plus totals")
    parser.add_argument("--summary-md", type=Path, metavar="PATH",
                        help="also write the suite summary as a Markdown table (for CI step summaries): per "
                             "experiment the status, verdicts, failing contract ids and top hypothesis")


def _add_shard_args(parser: argparse.ArgumentParser, source: str) -> None:
    parser.add_argument("--shard", type=shard_arg, metavar="I/N",
                        help="run only part I of N, for N machines; `crosslayer merge` combines the outputs")
    parser.add_argument("--durations", type=Path, metavar="FILE",
                        help=f"with --shard: balance the parts by the durations in {source} (the same file for every part)")


def build_parser() -> argparse.ArgumentParser:
    parser: argparse.ArgumentParser = _Parser(prog="crosslayer", description="Cross-stack verification platform")
    parser.add_argument("--version", action="version", version=f"crosslayer {_installed_version()}")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run an experiment and write a run bundle")
    run.add_argument("experiment", type=Path)
    run.add_argument("--out", type=Path, default=Path("runs"), help="directory for run bundles (default: runs/)")
    run.add_argument("--seed", type=int, help="override the experiment seed")
    run.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                     help="override an experiment parameter (repeatable; YAML value, dotted keys for nesting)")
    run.add_argument("--dry-run", action="store_true", help="validate and print the plan without running")
    run.add_argument("--fail-on", type=_severity, metavar="SEVERITY",
                     help="exit non-zero for a FAIL only if a failing contract has this severity or worse "
                          "(minor, major, critical); lower failures still appear in the report")
    run.add_argument("--waivers", type=Path, metavar="FILE",
                     help="known failures that do not fail the command until they expire; the bundle still says FAIL")
    run.add_argument("--watch", action="store_true",
                     help="re-run into a new bundle whenever the experiment, its contract files or its inputs "
                          "change; Ctrl-C exits with the last run's code")
    run.add_argument("--junit", type=Path, metavar="PATH",
                     help="also write the run's JUnit XML (one test case per contract) to PATH")
    run.add_argument("--quiet", action="store_true", help="do not list per-contract results")
    run.add_argument("--json", action="store_true",
                     help="print one JSON document on stdout (with --dry-run: the plan) instead of the text summary")
    run.set_defaults(func=_cmd_run)

    suite_p = sub.add_parser("suite", help="run a suite of experiments in dependency order")
    suite_p.add_argument("suite", type=Path)
    suite_p.add_argument("--out", type=Path, default=Path("runs"), help="output directory (default: runs/)")
    suite_p.add_argument("--fail-fast", action="store_true",
                         help="stop after the first experiment that misses its expectation; skip the rest")
    suite_p.add_argument("--retries", type=_retries, default=0, metavar="N",
                         help="re-run an experiment that misses its expectation up to N more times; one that "
                              "matches on a retry is reported as flaky, not failed (default 0)")
    suite_p.add_argument("--since-ref", metavar="GIT_REF",
                         help="run only the experiments whose files changed since this git ref (and what they "
                              "depend on); the rest are reported as skipped. Not combinable with --only")
    suite_p.add_argument("--fail-on", type=_severity, metavar="SEVERITY",
                         help="an experiment expected to PASS counts as met if every failing contract is "
                              "below this severity (minor, major, critical); fault experiments are unchanged")
    suite_p.add_argument("--waivers", type=Path, metavar="FILE",
                         help="known failures that do not count against an experiment expected to PASS until they "
                              "expire; every report lists them, and an expired one fails the suite")
    suite_p.add_argument("--only", action="append", type=_id_list, metavar="ID[,ID...]",
                         help="run only these experiments and what they depend on (repeatable); a sweep id "
                              "selects every seed, 'id@3' one seed; the rest are reported as skipped")
    suite_p.add_argument("--list", action="store_true",
                         help="print the plan (execution order, adapter, dependencies, expected verdict) "
                              "without running anything; with --only or --since-ref, mark what would run")
    suite_p.add_argument("--json", action="store_true", help="with --list: machine-readable output")
    add_report_args(suite_p)
    suite_p.add_argument("-j", "--jobs", type=_jobs, default=1, metavar="N",
                         help="run up to N experiments at once once their dependencies are done; "
                              "'auto' uses every CPU (default: 1)")
    _add_shard_args(suite_p, "a run index, or an earlier summary.json or --summary-json file")
    suite_p.set_defaults(func=_cmd_suite)

    mutate = sub.add_parser("mutate", help="mutation testing: how many injected faults does a battery catch?")
    mutate.add_argument("campaign", type=Path)
    mutate.add_argument("--out", type=Path, default=Path("runs"), help="output directory (default: runs/)")
    mutate.add_argument("-j", "--jobs", type=_jobs, default=1, metavar="N",
                        help="run up to N mutants at once; 'auto' uses every CPU (default: 1)")
    mutate.add_argument("--sample", type=_count, metavar="N", help="run a seeded random subset of N mutants")
    mutate.add_argument("--seed", type=int, metavar="S", help="seed of the sample")
    mutate.add_argument("--only", action="append", type=_id_list, metavar="ID[,ID...]",
                        help="run only these mutants (repeatable)")
    mutate.add_argument("--min-score", type=_rate, metavar="R", help="exit 1 if the mutation score is below R (0-1)")
    mutate.add_argument("--junit", type=Path, metavar="PATH",
                        help="also write JUnit XML with one test per mutant: survivors fail, errors error")
    mutate.add_argument("--list", action="store_true", help="list the selected mutants without running them")
    mutate.add_argument("--json", action="store_true", help="print one JSON document")
    _add_shard_args(mutate, "an earlier results.json of the campaign")
    mutate.set_defaults(func=_cmd_mutate)

    replay = sub.add_parser("replay", help="re-run a bundle's configuration and compare hashes")
    replay.add_argument("bundle", type=Path, metavar="BUNDLE|DIR")
    replay.add_argument("--all", action="store_true", help="replay every bundle under DIR; exit 1 if any differs")
    replay.add_argument("--out", type=Path, help="directory for the new bundle (default: replays/ beside the bundle)")
    replay.add_argument("--json", action="store_true", help="print one JSON document")
    replay.set_defaults(func=_cmd_replay)

    show = sub.add_parser("show", help="summarize an existing run bundle without re-running it")
    show.add_argument("bundle", type=Path)
    show.add_argument("--limit", type=int, default=5, help="violations (or, with --contract, findings) to list (default: 5)")
    show.add_argument("--contract", metavar="ID", help="print one contract's full result with evidence resolved to raw lines")
    show.add_argument("--diagnosis", action="store_true",
                      help="add the trail written by `crosslayer diagnose` (actions run, probabilities, final suspect)")
    show.add_argument("--json", action="store_true", help="print one JSON document")
    show.set_defaults(func=_cmd_show)

    metrics = sub.add_parser("metrics", help="print a bundle's verdicts and numbers as Prometheus text")
    metrics.add_argument("bundle", type=Path, nargs="?", help="a run bundle (or use --index)")
    metrics.add_argument("--index", type=Path, nargs="?", const=DEFAULT_DB, default=None, metavar="DB",
                         help=f"export the latest run of every experiment and seed in the run index (default: {DEFAULT_DB})")
    metrics.add_argument("--out", type=Path, metavar="FILE", help="write the text to FILE (atomically) instead of stdout")
    metrics.add_argument("--otlp", metavar="URL",
                         help="send the metrics to an OpenTelemetry Collector instead (OTLP over HTTP, for example http://localhost:4318); "
                              "OTEL_EXPORTER_OTLP_HEADERS adds headers")
    metrics.set_defaults(func=_cmd_metrics)

    loc_p = sub.add_parser("localize", help="ranked fault hypotheses of a bundle, or accuracy over many (--score)")
    loc_p.add_argument("paths", type=Path, nargs="+", metavar="BUNDLE_OR_DIR")
    loc_p.add_argument("--score", action="store_true",
                       help="score every labeled bundle under the paths against its fault labels or ground_truth")
    loc_p.add_argument("--min-top1", type=_rate, default=None, metavar="R",
                       help="with --score: exit 1 if top-1 accuracy is below R (0-1)")
    loc_p.add_argument("--min-top3", type=_rate, default=None, metavar="R",
                       help="with --score: exit 1 if top-3 accuracy is below R (0-1)")
    loc_p.add_argument("--limit", type=int, default=5, help="hypotheses to show for one bundle (default 5)")
    loc_p.add_argument("--model", type=Path, metavar="FILE",
                       help="rank with a model from `crosslayer learn`; with --score, faults it was trained on are left out")
    loc_p.add_argument("--json", action="store_true")
    loc_p.set_defaults(func=_cmd_localize)

    diag_p = sub.add_parser("diagnose", help="run the follow-up experiments that best separate the suspects")
    diag_p.add_argument("paths", type=Path, nargs="+", metavar="BUNDLE_OR_DIR")
    diag_p.add_argument("--budget", type=int, default=None, metavar="N",
                        help="at most N follow-up experiments per bundle (default: until confident)")
    diag_p.add_argument("--threshold", type=_rate, default=0.9, metavar="P",
                        help="stop when a suspect's probability reaches P (default 0.9)")
    diag_p.add_argument("--all", action="store_true",
                        help="run every diagnostic action instead of choosing (for comparison)")
    diag_p.add_argument("--min-top1", type=_rate, default=None, metavar="R",
                        help="with directories: exit 1 if top-1 accuracy after diagnosis is below R")
    diag_p.add_argument("--json", action="store_true")
    diag_p.set_defaults(func=_cmd_diagnose)

    compare = sub.add_parser("compare", help="compare two run bundles")
    compare.add_argument("baseline", type=Path)
    compare.add_argument("candidate", type=Path)
    compare.add_argument("--json", action="store_true")
    compare.add_argument("--explain", action="store_true",
                         help="for each contract whose verdict changed, print each side's first finding with its evidence lines")
    compare.add_argument("--fail-on-change", nargs="?", const="verdict", default=None, choices=CHANGE_MODES,
                         metavar="{verdict,any}",
                         help="exit 1 when the candidate differs: a contract verdict (default), or with 'any' "
                              "also the run verdict, a violation count, or the event fingerprint")
    compare.set_defaults(func=_cmd_compare)

    adapters = sub.add_parser("adapters", help="list registered adapters")
    adapters.add_argument("--json", action="store_true")
    adapters.add_argument("--check", action="store_true", help="run conformance checks; exit 1 on any problem")
    adapters.set_defaults(func=_cmd_adapters)

    check = sub.add_parser("check", help="validate contract or experiment files")
    check.add_argument("files", type=Path, nargs="+")
    check.add_argument("--json", action="store_true", help="print one JSON document instead of text lines")
    check.set_defaults(func=_cmd_check)

    contracts_p = sub.add_parser("contracts", help="inspect contract files")
    contracts_sub = contracts_p.add_subparsers(dest="contracts_command", required=True)
    clist = contracts_sub.add_parser("list", help="table of id, kind, severity, owner, boundary and version")
    clist.add_argument("files", type=Path, nargs="+")
    clist.add_argument("--owner", help="only contracts owned by this name")
    clist.add_argument("--severity", choices=[str(c) for c in Criticality], help="only contracts of this severity")
    clist.add_argument("--json", action="store_true", help="print one JSON document instead of a table")
    clist.set_defaults(func=_cmd_contracts)
    cshow = contracts_sub.add_parser("show", help="one contract's resolved definition, with its file and line")
    cshow.add_argument("id", help="contract id, e.g. pipeline.rx_accounted")
    cshow.add_argument("files", type=Path, nargs="+")
    cshow.add_argument("--json", action="store_true", help="print one JSON document instead of text")
    cshow.set_defaults(func=_cmd_contracts_show)
    cunused = contracts_sub.add_parser(
        "unused", help="contracts that had nothing to check in a bundle; exit 1 if any")
    cunused.add_argument("bundle", type=Path)
    cunused.add_argument("files", type=Path, nargs="+")
    cunused.add_argument("--json", action="store_true", help="print one JSON document instead of text")
    cunused.set_defaults(func=_cmd_contracts_unused)
    register_contracts(contracts_sub)

    tests = sub.add_parser("test-contracts", help="run contract tests (known-good / known-bad traces)")
    tests.add_argument("files", type=Path, nargs="+")
    tests.add_argument("--require-coverage", action="store_true",
                       help="fail unless every contract has a passing known-good and known-bad case")
    tests.add_argument("--json", action="store_true", help="print one JSON document instead of text")
    tests.add_argument("--junit", type=Path, metavar="PATH",
                       help="also write a JUnit XML file with one test case per contract test")
    tests.set_defaults(func=_cmd_test_contracts)

    lint = sub.add_parser("lint", help="statically check contract or experiment files")
    lint.add_argument("files", type=Path, nargs="+")
    lint.add_argument("--adapter", help="check contract files against this adapter's catalog and subsystems")
    lint.add_argument("--strict", action="store_true", help="treat warnings as failures")
    lint.add_argument("--min-level", type=_lint_level, default=LintLevel.INFO, metavar="LEVEL",
                      help="hide findings below this level (error, warning or info; default info); "
                           "hidden findings never affect the exit code")
    lint.add_argument("--json", action="store_true", help="print one JSON document instead of text")
    lint.add_argument("--fix-suggestions", action="store_true",
                      help="print a suggested change under findings that have an obvious remedy (files are not edited)")
    lint.set_defaults(func=_cmd_lint)

    diff = sub.add_parser("diff-contracts", help="changelog between two contract files, per owner")
    diff.add_argument("old", type=Path)
    diff.add_argument("new", type=Path)
    diff.add_argument("--markdown", action="store_true", help="print a Markdown changelog grouped by owner")
    diff.add_argument("--json", action="store_true", help="print one JSON document")
    diff.add_argument("--fail-on-loosened", action="store_true",
                      help="exit 1 when a contract is removed or checks less (lower severity, wider bound)")
    diff.set_defaults(func=_cmd_diff_contracts)

    new = sub.add_parser("new", help="scaffold an adapter project, or draft a log profile from a sample log")
    new.add_argument("kind", choices=["adapter", "profile"])
    new.add_argument("name", help="snake_case name, e.g. rv32i_core")
    new.add_argument("--from", type=Path, dest="sample", metavar="LOG", help="for a profile: the log to draft it from")
    new.add_argument("--dir", type=Path, default=Path("."), help="parent directory (default: current)")
    new.set_defaults(func=_cmd_new)

    schema = sub.add_parser("schema", help="print or write JSON Schemas for editor validation")
    schema.add_argument("name", nargs="?", choices=sorted(_schemas()))
    schema.add_argument("--write", type=Path, metavar="DIR", help="write every schema into DIR")
    schema.add_argument(
        "--check", type=Path, metavar="DIR",
        help="exit 1 if any schema file in DIR is missing or differs from the generated one",
    )
    schema.set_defaults(func=_cmd_schema)

    verify = sub.add_parser("verify", help="verify a bundle against its manifest hashes")
    verify.add_argument("bundle", type=Path, nargs="+",
                        help="a bundle directory, an exported .zip, or several (a directory is searched for bundles)")
    verify.add_argument("--signers", type=Path, metavar="FILE", help="also require a signature by a key in this OpenSSH allowed_signers file")
    verify.add_argument("--json", action="store_true", help="print one JSON document")
    verify.set_defaults(func=_cmd_verify)

    export = sub.add_parser("export", help="pack a verified bundle into one .zip with a README")
    export.add_argument("bundle", type=Path)
    export.add_argument("--out", type=Path, help="archive file or directory (default: <run_id>.zip beside the bundle)")
    export.add_argument("--no-verify", action="store_true",
                        help="skip re-verifying the written archive (for very large bundles)")
    export.add_argument("--json", action="store_true", help="print one JSON document")
    export.set_defaults(func=_cmd_export)

    index = sub.add_parser("index", help="record run bundles in a SQLite index and list them")
    index_sub = index.add_subparsers(dest="index_command", required=True)
    add = index_sub.add_parser("add", help="index bundles (or every bundle under a directory); repeats are no-ops")
    add.add_argument("paths", type=Path, nargs="+", metavar="BUNDLE_OR_DIR")
    add.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"index file (default: {DEFAULT_DB})")
    add.add_argument("--json", action="store_true", help="print one JSON document")
    add.set_defaults(func=_cmd_index)
    imp = index_sub.add_parser("import-suite", help="index every bundle of a suite output directory; bad bundles are listed, not fatal")
    imp.add_argument("directory", type=Path, metavar="SUITE_OUT_DIR")
    imp.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"index file (default: {DEFAULT_DB})")
    imp.add_argument("--json", action="store_true", help="print one JSON document")
    imp.set_defaults(func=_cmd_index)
    exp = index_sub.add_parser("export", help="write the index tables as CSV files (runs, contract_results, hypotheses)")
    exp.add_argument("--csv", type=Path, required=True, metavar="DIR", help="directory for the CSV files (created if missing)")
    exp.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"index file (default: {DEFAULT_DB})")
    exp.add_argument("--json", action="store_true", help="print one JSON document")
    exp.set_defaults(func=_cmd_index)
    query = index_sub.add_parser("query", help="run one read-only SELECT/WITH statement against the index")
    query.add_argument("sql", metavar="SQL", nargs="?", help="a single SELECT or WITH statement (tables: runs, contract_results, hypotheses)")
    query.add_argument("--named", metavar="NAME", help="run a vetted preset instead of SQL (see --list)")
    query.add_argument("--list", action="store_true", help="list the presets and their columns; needs no index")
    query.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"index file (default: {DEFAULT_DB})")
    fmt = query.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true", help="print one JSON document")
    fmt.add_argument("--csv", action="store_true", help="print the rows as CSV with a header row")
    query.set_defaults(func=_cmd_index)
    prune = index_sub.add_parser("prune", help="forget all but the newest N runs per experiment and seed (bundles stay)")
    prune.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"index file (default: {DEFAULT_DB})")
    prune.add_argument("--keep-last", type=_positive, required=True, metavar="N",
                       help="runs to keep for each experiment and seed")
    prune.add_argument("--experiment", help="only prune this experiment name")
    prune.add_argument("--dry-run", action="store_true", help="list what would be removed and change nothing")
    prune.add_argument("--json", action="store_true", help="print one JSON document")
    prune.set_defaults(func=_cmd_index)
    vfy = index_sub.add_parser("verify", help="check each indexed bundle still exists and matches its manifest hashes")
    vfy.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"index file (default: {DEFAULT_DB})")
    vfy.add_argument("--forget", action="store_true", help="remove missing or changed runs from the index (bundles stay)")
    vfy.add_argument("--json", action="store_true", help="print one JSON document")
    vfy.set_defaults(func=_cmd_index)
    summ = index_sub.add_parser("summary", help="index health: counts, date range, vanished bundles, most-failing contracts")
    summ.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"index file (default: {DEFAULT_DB})")
    summ.add_argument("--json", action="store_true", help="print one JSON document")
    summ.set_defaults(func=_cmd_index)
    runs = index_sub.add_parser("runs", help="list indexed runs, newest first")
    runs.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"index file (default: {DEFAULT_DB})")
    runs.add_argument("--experiment", help="only this experiment name")
    runs.add_argument("--contract", action="append", default=[], metavar="ID",
                      help="only runs with a result for this contract id (repeatable, any match); "
                           "--verdict then applies to that contract's result")
    runs.add_argument("--verdict", type=_verdict_name, metavar="V",
                      help="only this run verdict, or with --contract this contract verdict ("
                           + "|".join(v.value for v in Verdict) + ")")
    runs.add_argument("--since", metavar="DATE", help="only runs started at or after YYYY-MM-DD or an ISO date-time (UTC)")
    runs.add_argument("--limit", type=_positive, default=None, metavar="N", help="at most N runs")
    runs.add_argument("--json", action="store_true", help="print one JSON document")
    runs.set_defaults(func=_cmd_index)

    history = sub.add_parser("history", help="one contract's verdicts over time, or one owner's (--owner), from the run index")
    history.add_argument("contract_id", nargs="?")
    history.add_argument("--owner", metavar="NAME",
                         help="instead of one contract: this owner's verdict counts and KPI medians per day")
    history.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"index file (default: {DEFAULT_DB})")
    history.add_argument("--experiment", help="only this experiment name")
    history.add_argument("--verdict", type=_verdict_name, metavar="V",
                         help="only results where the contract's verdict is V (" + "|".join(v.value for v in Verdict) + ")")
    history.add_argument("--since", metavar="DATE",
                         help="only runs started at or after YYYY-MM-DD or an ISO date-time (UTC)")
    history.add_argument("--limit", type=_positive, default=None, metavar="N", help="at most N results (--owner: days)")
    history.add_argument("--json", action="store_true", help="print one JSON document")
    history.set_defaults(func=_cmd_history)

    regressions = sub.add_parser(
        "regressions", help="compare each experiment's latest run with its earlier runs (exit 1 on a regression)")
    regressions.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"index file (default: {DEFAULT_DB})")
    regressions.add_argument("--experiment", help="only this experiment name")
    regressions.add_argument("--timing-tolerance", type=_non_negative, default=0.5, metavar="R",
                             help="report a stage slower than its baseline median by more than this fraction (default 0.5)")
    regressions.add_argument("--min-seconds", type=_non_negative, default=0.05, metavar="S",
                             help="and by at least this many seconds (default 0.05)")
    regressions.add_argument("--violation-tolerance", type=_non_negative, default=0.1, metavar="R",
                             help="report a first-violation time that moved by more than this fraction (default 0.1)")
    regressions.add_argument("--kind", type=_regression_kinds, default=None, metavar="KIND[,KIND...]",
                             help=f"fail only on findings of these kinds ({', '.join(REGRESSION_KINDS)}); "
                                  "timing and first_violation opt those changes in")
    regressions.add_argument("--json", action="store_true", help="print one JSON document")
    regressions.set_defaults(func=_cmd_regressions)

    flaky = sub.add_parser(
        "flaky", help="list contracts whose verdict differs between runs of the same configuration")
    flaky.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"index file (default: {DEFAULT_DB})")
    flaky.add_argument("--experiment", help="only this experiment name")
    flaky.add_argument("--min-runs", type=int, default=2, metavar="N",
                       help="repeats a configuration needs before it is checked (default: 2)")
    flaky.add_argument("--fail-on-flaky", action="store_true", help="exit 1 when any contract is flaky")
    flaky.add_argument("--suggest-waivers", action="store_true",
                       help="print a waiver file for the flaky contracts, for someone to review and approve")
    flaky.add_argument("--json", action="store_true", help="print one JSON document")
    flaky.set_defaults(func=_cmd_flaky)

    dashboard = sub.add_parser("dashboard", help="write one self-contained HTML page from the run index")
    dashboard.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"index file (default: {DEFAULT_DB})")
    dashboard.add_argument("--out", type=Path, default=Path("runs") / "dashboard.html",
                           help="output file (default: runs/dashboard.html)")
    dashboard.add_argument("--experiment", help="only this experiment name")
    dashboard.add_argument("--title", default="CrossLayer dashboard", help="page title")
    dashboard.add_argument("--json", action="store_true",
                           help="also print the dashboard's data as JSON to stdout (the page is still written)")
    dashboard.set_defaults(func=_cmd_dashboard)
    register_all(sub)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, signal.default_int_handler)  # a cancelled CI job still cleans up, as after Ctrl+C
    try:
        return args.func(args)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return EXIT_CONFIG_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
