"""Compare evaluating a trace in memory with evaluating it as a stream.

    python benchmarks/bench_streaming.py [--events 30000]

Both ways read the same normalized_events.jsonl and run the same evaluator.
In memory means what a run does: read every event into a list, then evaluate.
Streaming means what ``crosslayer monitor`` does: one event at a time.

1. Peak memory and speed at n and 4n events, for seven contracts whose rules
   need bounded state, one per rule kind.
2. Streaming memory per event for each rule kind on its own, including the
   configurations that must remember something for every entity or sample.

Memory is the peak of Python allocations (tracemalloc), measured in a separate
pass, because tracing slows the code down. Synthetic trace: request and answer
pairs with a new transaction id each, from 100 clients. Run it from the
repository root. Exits 1 if streaming memory grew with the trace in part 1.
"""

from __future__ import annotations

import argparse
import json
import platform
import tempfile
import time
import tracemalloc
from pathlib import Path
from typing import Any, Callable

from crosslayer.core.contracts import evaluate_contracts, parse_contract
from crosslayer.core.telemetry.store import iter_events, read_events_jsonl

GROWTH = 4
REQ, ACK = {"event_type": "req"}, {"event_type": "ack"}
LIFECYCLE = {"kind": "transitions", "select": {"event_type": "*"}, "state": "event_type",
             "allowed": {"req": ["ack"], "ack": ["req"]}}
LATENCY = {"kind": "threshold", "select": ACK, "attribute": "bench.latency_us", "op": "<="}
SEQUENCE = {"kind": "successive", "select": REQ, "min_pairs": 0,
            "expect": 'curr.attributes["bench.seq"] > prev.attributes["bench.seq"]'}

BOUNDED: dict[str, dict[str, Any]] = {
    "count": {"kind": "count", "select": REQ, "min": 1},
    "response": {"kind": "response", "trigger": REQ, "response": ACK, "correlate_by": "txn", "within_ms": 5},
    "transitions by client": {**LIFECYCLE, "group_by": "client"},
    "threshold max": {**LATENCY, "aggregate": "max", "value": 5000},
    "coverage": {"kind": "coverage", "select": ACK, "attribute": "bench.latency_us", "bins": [300, 301]},
    "invariant": {"kind": "invariant", "select": ACK, "expect": 'e.attributes["bench.latency_us"] >= 0'},
    "successive": SEQUENCE,
}
GROWING: dict[str, dict[str, Any]] = {
    "transitions by txn": {**LIFECYCLE, "group_by": "txn"},
    "successive by txn": {**SEQUENCE, "group_by": "txn"},
    "threshold mean": {**LATENCY, "aggregate": "mean", "value": 5000},
    "threshold p99, met": {**LATENCY, "aggregate": "p99", "value": 5000},
    "threshold p99, all over": {**LATENCY, "aggregate": "p99", "value": 0},
}


def contract(name: str, rule: dict[str, Any]) -> Any:
    return parse_contract({"id": f"bench.{rule['kind']}", "title": name, "owner": "bench", "source": "client",
                           "destination": "server", "rule": rule}, "bench")


def write_trace(path: Path, events: int) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for i in range(events):
            pair, answer = divmod(i, 2)
            kind, where = ("ack", "server") if answer else ("req", "client")
            attributes = {"bench.latency_us": 300 + pair % 900} if answer else {"bench.seq": pair}
            fh.write(json.dumps({
                "run_id": "bench", "event_id": f"{where}.log:{i}", "source_system": "bench", "subsystem": where,
                "timestamp_ns": pair * 1_000_000 + 300_000 * answer, "event_type": kind, "severity": "info",
                "correlation_ids": {"txn": str(pair), "client": str(pair % 100)}, "attributes": attributes,
                "raw_artifact_ref": f"raw_artifacts/{where}.log#L{i}", "confidence_metadata": {},
            }) + "\n")


def in_memory(contracts: list[Any], path: Path) -> list[Any]:
    return evaluate_contracts(contracts, read_events_jsonl(path))


def streaming(contracts: list[Any], path: Path) -> list[Any]:
    with path.open("rb") as fh:
        return evaluate_contracts(contracts, iter_events(fh, path))


def peak(evaluate: Callable[[list[Any], Path], list[Any]], contracts: list[Any], path: Path) -> int:
    tracemalloc.start()
    evaluate(contracts, path)
    result = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--events", type=int, default=30_000, help="base size n")
    args = parser.parse_args()
    small, large = args.events, args.events * GROWTH
    print(f"platform: {platform.platform()} | {platform.processor() or platform.machine()} | "
          f"Python {platform.python_version()}\n")
    contracts = [contract(name, rule) for name, rule in BOUNDED.items()]
    peaks: dict[str, list[int]] = {}
    with tempfile.TemporaryDirectory() as tmp:
        print(f"## Seven contracts, one per rule kind\n\n{'mode':<10} {'events':>8} {'file MB':>8} {'peak MB':>8} "
              f"{'bytes/event':>12} {'events/s':>9}")
        verdicts = []
        for events in (small, large):
            path = Path(tmp) / f"{events}.jsonl"
            write_trace(path, events)
            for name, evaluate in (("in memory", in_memory), ("streaming", streaming)):
                start = time.perf_counter()
                results = evaluate(contracts, path)
                seconds = time.perf_counter() - start
                verdicts.append([(r.verdict, r.summary, r.stats) for r in results])
                memory = peak(evaluate, contracts, path)
                peaks.setdefault(name, []).append(memory)
                print(f"{name:<10} {events:>8} {path.stat().st_size / 1e6:>8.1f} {memory / 1e6:>8.2f} "
                      f"{memory / events:>12.1f} {events / seconds:>9,.0f}")
            assert verdicts[-1] == verdicts[-2], "the two ways disagree"

        print(f"\n## Streaming memory of one contract\n\n{'rule':<24} {'growth, bytes per event':>24}")
        ends = [Path(tmp) / f"part{n}.jsonl" for n in (small // 8, small // 2)]
        for path, events in zip(ends, (small // 8, small // 2)):
            write_trace(path, events)
        for name, rule in {**BOUNDED, **GROWING}.items():
            first, last = (peak(streaming, [contract(name, rule)], path) for path in ends)
            print(f"{name:<24} {max(0.0, (last - first) / (small // 2 - small // 8)):>24.1f}")

    grew = peaks["streaming"][1] - peaks["streaming"][0]
    flat = grew < 0.02 * (peaks["in memory"][1] - peaks["in memory"][0])
    print(f"\nFrom n to {GROWTH}n events, memory grew by {(peaks['in memory'][1] - peaks['in memory'][0]) / 1e6:.1f} MB "
          f"in memory and {grew / 1e6:.3f} MB streaming: {'flat' if flat else 'NOT FLAT'}")
    return 0 if flat else 1


if __name__ == "__main__":
    raise SystemExit(main())
