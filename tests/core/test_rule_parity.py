"""Every rule kind still gives the results recorded before rules became incremental.

``fixtures/rule_outcomes.json`` was recorded with the implementation that kept the
whole trace and evaluated it at the end. It covers seeded random traces for every
rule kind and option, and every case of the repository's contract tests. A record
holds the verdict, the counts of violations and unresolved findings, and a hash over
the whole outcome: summary, statistics, findings, their order and their evidence.

After a deliberate change of rule behavior, record again and review the difference::

    python -m tests.core.test_rule_parity
"""

from __future__ import annotations

import hashlib
import itertools
import json
import random
from pathlib import Path
from typing import Any, Iterator

import pytest

from crosslayer.core.contracts import evaluate_contract, parse_contract
from crosslayer.core.contracts.rules import RULE_TYPES, parse_rule
from crosslayer.core.contracts.testing import load_contract_tests
from crosslayer.core.telemetry.events import NormalizedEvent
from crosslayer.core.telemetry.store import canonical_json

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "rule_outcomes.json"
CONTRACT_TESTS = (
    "crosslayer/integrations/rv32i/contract_tests.yaml",
    "crosslayer/integrations/sensor_pipeline/contract_tests.yaml",
    "experiments/5g-logs/contract_tests.yaml",
    "experiments/textlog/contract_tests.yaml",
)
MS = 1_000_000
SEEDS = (*range(12), 26, 82, 91)  # the last three contest a response (_ResponseState.contested)


# -- traces ----------------------------------------------------------------------


def trace(seed: int) -> list[NormalizedEvent]:
    """A random trace: many equal timestamps, missing ids and attributes, any end."""
    rng = random.Random(seed)
    # Two long traces, so that more findings arise than a contract stores.
    n = 700 if seed in (3, 7) else rng.randrange(0, 70)
    keys = 40 if seed == 3 else 4
    types = ("req", "req", "ack", "ack", "nak", "msg.open", "msg.close", "tick")
    if seed >= 12:  # short and dense: events that are trigger and response at once, meeting others at one time
        n, keys, types = rng.randrange(2, 7), 1, ("msg.open", "msg.close")
    t, events = 0, []
    for i in range(n):
        t += rng.choice((0, 0, 0, 1, 1, 2, 5)) * MS
        attributes: dict[str, Any] = {}
        if rng.random() < 0.9:
            # Quarters add up exactly in any order, on every Python version.
            attributes["a.n"] = rng.choice((rng.randrange(-3, 12), rng.randrange(-8, 40) / 4))
        elif seed % 3 == 0:
            attributes["a.n"] = rng.choice((True, "text"))
        if rng.random() < 0.95:
            attributes["a.state"] = rng.choice(("idle", "busy", "busy", "done", "odd"))
        attributes["a.seq"] = i if rng.random() < 0.9 else i + 5
        if seed == 5 and i == 20:
            attributes["a.seq"] = "not a number"
        events.append(NormalizedEvent(
            run_id="parity", event_id=f"e{i}", source_system="random", subsystem=rng.choice(("a", "b")),
            timestamp_ns=t, event_type=rng.choice(types),
            correlation_ids={"k": rng.randrange(keys)} if rng.random() < 0.9 else {},
            attributes=attributes, raw_artifact_ref=f"raw.log#L{i}"))
    return events


# -- rules -----------------------------------------------------------------------


def _response_rules() -> Iterator[tuple[str, dict[str, Any]]]:
    pairs = {
        "plain": ("req", ["ack"]),
        "either": ("req", ["ack", "nak"]),
        "overlap": ("msg.*", ["msg.close"]),  # some triggers are also responses
        "same": ("ack", ["ack"]),
    }
    for (name, (trigger, responses)), key, within, exclusive in itertools.product(
            pairs.items(), ("k", None), (None, 1, 4), (False, True)):
        raw: dict[str, Any] = {"trigger": {"event_type": trigger}, "exclusive": exclusive,
                               "response": [{"event_type": r} for r in responses]}
        if key:
            raw["correlate_by"] = key
        if within:
            raw["within_ms"] = within
        yield f"{name} by={key} within={within} exclusive={exclusive}", raw
    yield "min_triggers", {"trigger": {"event_type": "req"}, "response": {"event_type": "ack"},
                           "correlate_by": "k", "within_ms": 1, "min_triggers": 12}
    yield "no minimum", {"trigger": {"event_type": "never"}, "response": {"event_type": "ack"}, "min_triggers": 0}


def _threshold_rules() -> Iterator[tuple[str, dict[str, Any]]]:
    select = {"event_type": ["ack", "req"]}
    for aggregate, (op, value) in itertools.product(
            ("max", "min", "mean", "sum", "count", "p50", "p90", "p95", "p99"),
            (("<=", 4), ("<", 11), (">", 3), (">=", -1), ("==", 5), ("!=", 9.75))):
        yield f"{aggregate} {op} {value}", {"select": select, "attribute": "a.n", "aggregate": aggregate,
                                            "op": op, "value": value}
    yield "min_samples", {"select": select, "attribute": "a.n", "aggregate": "p95", "op": "<=", "value": 4,
                          "min_samples": 12}
    yield "count min_samples", {"select": select, "aggregate": "count", "op": "<=", "value": 4, "min_samples": 12}
    yield "count nothing", {"select": {"event_type": "never"}, "aggregate": "count", "op": ">", "value": 4}


_MACHINE = {"idle": ["busy"], "busy": ["done", "busy"], "done": []}
_FLOW = {"msg.open": ["msg.close"], "msg.close": ["msg.open"]}
_N = 'e.attributes["a.n"]'

RULES: dict[str, dict[str, dict[str, Any]]] = {
    "count": {
        "min": {"select": {"event_type": "req"}, "min": 15},
        "max": {"select": {"event_type": "req"}, "max": 5},
        "both": {"select": {"event_type": ["req", "msg.*"]}, "min": 10, "max": 20},
        "none allowed": {"select": {"attributes": {"a.state": "odd"}}, "max": 0},
        "where": {"select": {"event_type": "*", "where": 'e.attributes["a.seq"] % 2 == 0'}, "max": 12},
    },
    "response": dict(_response_rules()),
    "transitions": {
        "event type": {"select": {"event_type": "msg.*"}, "state": "event_type", "group_by": "k", "allowed": _FLOW},
        "one stream": {"select": {"event_type": "msg.*"}, "state": "event_type", "allowed": _FLOW,
                       "initial": "msg.open", "final": "msg.close"},
        "attribute": {"select": {"event_type": "ack"}, "state": {"attribute": "a.state"}, "group_by": "k",
                      "allowed": _MACHINE},
        "initial": {"select": {"event_type": "ack"}, "state": {"attribute": "a.state"}, "group_by": "k",
                    "allowed": _MACHINE, "initial": ["idle"], "allow_repeat": True},
        "final": {"select": {"event_type": "ack"}, "state": {"attribute": "a.state"}, "group_by": "k",
                  "allowed": _MACHINE, "final": ["done"]},
        "min_events": {"select": {"event_type": "ack"}, "state": {"attribute": "a.state"}, "group_by": "k",
                       "allowed": _MACHINE, "min_events": 12},
    },
    "threshold": dict(_threshold_rules()),
    "coverage": {
        "states": {"select": {"event_type": "ack"}, "attribute": "a.state", "bins": ["idle", "busy", "done", "lost"]},
        "hits": {"select": {"event_type": "*"}, "attribute": "a.state", "bins": ["idle", "busy", "odd"], "min_hits": 9},
        "numbers": {"select": {"event_type": "req"}, "attribute": "a.n", "bins": [0, 1, 2.5]},
    },
    "invariant": {
        "bound": {"select": {"event_type": "ack"}, "expect": f"{_N} == {_N} and {_N} != 3"},
        "loose": {"select": {"event_type": "ack"}, "expect": 'e.attributes["a.seq"] != 7'},
        "min_matches": {"select": {"event_type": "ack"}, "expect": 'e.attributes["a.seq"] != 7', "min_matches": 12},
        "crash": {"select": {"event_type": "*"}, "expect": 'e.attributes["a.seq"] >= 0'},
        "crash in select": {"select": {"event_type": "*", "where": 'e.attributes["a.seq"] >= 0'}, "expect": "True"},
    },
    "successive": {
        "sequence": {"select": {"event_type": "ack"},
                     "expect": 'curr.attributes["a.seq"] != prev.attributes["a.seq"] + 1'},
        "grouped": {"select": {"event_type": ["req", "ack"]}, "group_by": "k",
                    "expect": 'curr.attributes["a.n"] != prev.attributes["a.n"]'},
        "when": {"select": {"event_type": "ack"}, "when": 'prev.attributes["a.state"] == "busy"',
                 "expect": 'curr.attributes["a.state"] in ["busy", "done"]'},
        "min_pairs": {"select": {"event_type": "ack"}, "group_by": "k", "min_pairs": 12,
                      "expect": "curr.timestamp_ns >= prev.timestamp_ns"},
    },
}

GATES: dict[str, dict[str, Any]] = {
    "precondition": {"precondition": {"event_type": "nak"}},
    "evidence": {"evidence": [{"event_type": "nak"}, {"event_type": "tick", "subsystem": "b"}]},
    "both": {"precondition": {"event_type": "tick"}, "evidence": {"event_type": "msg.*", "subsystem": "a"}},
}


def _contract(rule: dict[str, Any], **gates: Any) -> Any:
    return parse_contract({"id": "parity.case", "title": "t", "owner": "o", "source": "a", "destination": "b",
                           "rule": rule, **gates}, "parity")


# -- records ---------------------------------------------------------------------


def _digest(document: Any) -> str:
    return hashlib.sha256(canonical_json(document).encode()).hexdigest()[:12]


def _record(verdict: str, stats: dict[str, Any], document: Any) -> str:
    return f"{verdict} v{stats.get('violations', '-')} u{stats.get('unresolved', '-')} {_digest(document)}"


def rule_record(raw: dict[str, Any], events: list[NormalizedEvent]) -> str:
    try:
        out = parse_rule(raw, "parity").evaluate(events)
    except Exception as exc:  # noqa: BLE001 - a crash is an outcome too
        return f"raises {type(exc).__name__}"
    return _record(str(out.verdict), out.stats, [str(out.verdict), out.summary, out.stats,
                                                 [f.to_dict() for f in out.findings]])


def contract_record(contract: Any, events: list[NormalizedEvent]) -> str:
    result = evaluate_contract(contract, events)
    document = result.to_dict()
    document.pop("error")  # a stack trace
    for finding in document["findings"]:
        for ref in finding["evidence"]:
            ref.pop("raw_artifact_ref")  # an absolute path in contract tests
    return _record(str(result.verdict), result.stats, document)


def random_records() -> dict[str, list[str]]:
    traces = [trace(seed) for seed in SEEDS]
    records = {f"{kind} / {name}": [rule_record({"kind": kind, **raw}, events) for events in traces]
               for kind, rules in RULES.items() for name, raw in rules.items()}
    for gate, extra in GATES.items():
        for kind, name in (("response", "plain by=k within=4 exclusive=False"), ("count", "min"),
                           ("invariant", "crash")):
            contract = _contract({"kind": kind, **RULES[kind][name]}, **extra)
            records[f"contract with {gate} / {kind}"] = [contract_record(contract, events) for events in traces]
    return records


def case_records() -> dict[str, dict[str, str]]:
    """Contract-test cases, each with a digest of its input: the contract and the trace."""
    records = {}
    for source in CONTRACT_TESTS:
        contracts, cases = load_contract_tests(ROOT / source)
        by_id = {c.id: c for c in contracts}
        for case in cases:
            contract = by_id[case.contract_id]
            events = [{**e.to_dict(), "raw_artifact_ref": None} for e in case.events]
            records[f"{source}: {case.name}"] = {
                "input": _digest([dict(contract.definition), events]),
                "outcome": contract_record(contract, case.events),
            }
    return records


@pytest.fixture(scope="module")
def recorded() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_random_traces_give_the_recorded_outcomes(recorded):
    actual = random_records()
    assert actual.keys() == recorded["random"].keys()
    different = {name: [(seed, before, now) for seed, (before, now) in enumerate(zip(recorded["random"][name], records))
                        if before != now]
                 for name, records in actual.items() if records != recorded["random"][name]}
    assert different == {}


def test_the_recorded_traces_reach_every_kind_of_outcome(recorded):
    """A fixture full of skipped or empty outcomes would prove nothing."""
    assert {name.split(" / ")[0] for name in recorded["random"]} >= set(RULE_TYPES)
    for kind in RULE_TYPES:
        verdicts = {r.split()[0] for name, records in recorded["random"].items() if name.startswith(f"{kind} / ")
                    for r in records}
        assert {"pass", "fail"} <= verdicts, kind
        assert "inconclusive" in verdicts or kind == "count", kind


def test_contract_test_cases_give_the_recorded_outcomes(recorded):
    """A case whose contract or trace was edited since has nothing to compare with."""
    actual = case_records()
    compared = {name: r for name, r in actual.items() if recorded["cases"].get(name, {}).get("input") == r["input"]}
    assert len(compared) >= len(recorded["cases"]) // 2 >= 40
    assert {n: (recorded["cases"][n]["outcome"], r["outcome"]) for n, r in compared.items()
            if recorded["cases"][n]["outcome"] != r["outcome"]} == {}


if __name__ == "__main__":
    FIXTURE.parent.mkdir(exist_ok=True)
    FIXTURE.write_text(json.dumps({"random": random_records(), "cases": case_records()}, indent=1) + "\n",
                       encoding="utf-8", newline="\n")
    print(f"wrote {FIXTURE}")
