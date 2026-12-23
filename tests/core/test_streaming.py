"""The one-pass evaluator: live alerts, routing, gates, and what it keeps in memory."""

from __future__ import annotations

import gc
import tracemalloc

import pytest

from crosslayer.core.contracts import StreamEvaluator, evaluate_contracts, parse_contract
from crosslayer.core.contracts.model import MAX_FINDINGS_PER_CONTRACT, FindingKind
from crosslayer.core.telemetry.events import NormalizedEvent
from crosslayer.core.telemetry.store import iter_events
from crosslayer.core.verdict import Verdict
from tests.conftest import ev
from tests.core.test_rule_parity import RULES, SEEDS, trace

MS = 1_000_000


def contract(rule: dict, cid: str = "a.contract", **extra):
    return parse_contract({"id": cid, "title": "t", "owner": "o", "source": "a", "destination": "b",
                           "rule": rule, **extra}, "test")


def alerts_by_event(contracts, events):
    """Every alert with the index of the event that raised it (len(events): the end)."""
    seen: list = []
    position = [0]
    stream = StreamEvaluator(contracts, on_alert=lambda alert: seen.append((position[0], alert)))
    for position[0], event in enumerate(events):
        stream.feed(event)
    position[0] = len(events)
    return seen, stream.finish(), stream


DEADLINE = {"kind": "response", "trigger": {"event_type": "req"}, "response": {"event_type": "ack"},
            "correlate_by": "ue", "within_ms": 5}
SELECT = {"event_type": "x.y"}

# kind -> (rule, broken trace, index of the event that decides it, healthy trace)
DECIDED = {
    "count": ({"kind": "count", "select": SELECT, "max": 1},
              [ev("x.y", 0), ev("x.y", 1), ev("x.y", 2)], 1, [ev("x.y", 0), ev("tick", 1)]),
    "response": (DEADLINE,
                 [ev("req", 0, ids={"ue": 1}), ev("tick", 5 * MS), ev("tick", 6 * MS), ev("tick", 7 * MS)], 2,
                 [ev("req", 0, ids={"ue": 1}), ev("ack", 5 * MS, ids={"ue": 1}), ev("tick", 9 * MS)]),
    "transitions": ({"kind": "transitions", "select": {"event_type": "s.*"}, "state": "event_type",
                     "allowed": {"s.open": ["s.closed"], "s.closed": []}},
                    [ev("s.open", 0), ev("s.closed", 1), ev("s.open", 2), ev("tick", 3)], 2,
                    [ev("s.open", 0), ev("s.closed", 1)]),
    "threshold": ({"kind": "threshold", "select": SELECT, "attribute": "a.b", "aggregate": "max", "op": "<=",
                   "value": 5},
                  [ev("x.y", 0, attrs={"a.b": 5}), ev("x.y", 1, attrs={"a.b": 6}), ev("x.y", 2, attrs={"a.b": 9})], 1,
                  [ev("x.y", 0, attrs={"a.b": 5})]),
    "coverage": ({"kind": "coverage", "select": SELECT, "attribute": "a.b", "bins": [1, 2]},
                 [ev("x.y", 0, attrs={"a.b": 1}), ev("tick", 1)], 2,  # a bin can be hit until the end
                 [ev("x.y", 0, attrs={"a.b": 1}), ev("x.y", 1, attrs={"a.b": 2})]),
    "invariant": ({"kind": "invariant", "select": SELECT, "expect": 'e.attributes["a.b"] < 5'},
                  [ev("x.y", 0, attrs={"a.b": 1}), ev("x.y", 1, attrs={"a.b": 6}), ev("tick", 2)], 1,
                  [ev("x.y", 0, attrs={"a.b": 1})]),
    "successive": ({"kind": "successive", "select": SELECT,
                    "expect": 'curr.attributes["a.b"] > prev.attributes["a.b"]'},
                   [ev("x.y", 0, attrs={"a.b": 1}), ev("x.y", 1, attrs={"a.b": 1}), ev("tick", 2)], 1,
                   [ev("x.y", 0, attrs={"a.b": 1}), ev("x.y", 1, attrs={"a.b": 2})]),
}


@pytest.mark.parametrize("kind", RULES)
def test_a_violation_is_reported_at_the_event_that_decides_it(kind):
    rule, broken, decided, healthy = DECIDED[kind]
    seen, (result,), stream = alerts_by_event([contract(rule)], broken)
    assert result.verdict is Verdict.FAIL and stream.failed
    assert [index for index, _ in seen] == [decided]
    assert seen[0][1].finding.message and not seen[0][1].evidence_pending
    seen, (result,), stream = alerts_by_event([contract(rule)], healthy)
    assert (seen, result.verdict, stream.failed) == ([], Verdict.PASS, False)


@pytest.mark.parametrize("kind", RULES)
def test_no_alert_is_ever_taken_back(kind):
    """On random traces, a contract is FAIL exactly if it alerted, once per listed violation."""
    raised = 0
    for name, raw in RULES[kind].items():
        for seed in SEEDS:
            seen, (result,), _ = alerts_by_event([contract({"kind": kind, **raw})], trace(seed))
            violations = [f for f in result.findings if f.kind is FindingKind.VIOLATION]
            if result.verdict is Verdict.ERROR:
                assert seen[-1][1].error == result.summary, (name, seed)
            else:
                assert len(seen) == len(violations), (name, seed)
                assert bool(seen) is (result.verdict is Verdict.FAIL), (name, seed)
            raised += len(seen)
    assert raised > 20


def test_routed_contracts_see_everything_they_select():
    """Contracts only get event types their selectors accept; the rule alone gets the whole trace."""
    rules = [{"kind": kind, **raw} for kind, named in RULES.items() for raw in named.values()]
    contracts = [contract(rule, f"a.c{i}") for i, rule in enumerate(rules)]
    compared = 0
    for seed in (0, 1, 3, 9):
        events = trace(seed)
        for c, result in zip(contracts, evaluate_contracts(contracts, iter(events))):
            if result.verdict is not Verdict.ERROR:
                alone = c.rule.evaluate(events)
                assert (result.verdict, result.summary, result.findings, result.stats) == (
                    alone.verdict, alone.summary, alone.findings, alone.stats)
                compared += 1
    assert compared > 500


def test_a_late_response_completes_the_finding_but_is_alerted_once():
    events = [ev("req", 0, ids={"ue": 1}), ev("tick", 6 * MS), ev("ack", 9 * MS, ids={"ue": 1})]
    seen, (result,), _ = alerts_by_event([contract(DEADLINE)], events)
    assert [(i, a.finding.message) for i, a in seen] == [(1, "ue=1: no response within 5 ms to 'req'")]
    assert result.findings[0].message == "ue=1: response 'ack' after 9 ms, limit 5 ms"


def test_a_violation_before_the_precondition_is_reported_once_the_contract_applies():
    c = contract(DECIDED["invariant"][0], precondition={"event_type": "boot"})
    bad = ev("x.y", 0, attrs={"a.b": 6})
    seen, (result,), stream = alerts_by_event([c], [bad, ev("tick", 1)])
    assert (seen, result.verdict, stream.failed) == ([], Verdict.SKIPPED, False)
    seen, (result,), stream = alerts_by_event([c], [bad, ev("boot", 1)])
    assert [i for i, _ in seen] == [1] and result.verdict is Verdict.FAIL and stream.failed


def test_a_violation_without_its_required_evidence_does_not_count_as_failed_yet():
    c = contract(DECIDED["invariant"][0], evidence={"event_type": "halt"})
    bad = ev("x.y", 0, attrs={"a.b": 6})
    seen, (result,), stream = alerts_by_event([c], [bad, ev("tick", 1)])
    assert [(i, a.evidence_pending) for i, a in seen] == [(0, True)]
    assert result.verdict is Verdict.INCONCLUSIVE and not stream.failed
    seen, (result,), stream = alerts_by_event([c], [bad, ev("halt", 1)])
    assert len(seen) == 1 and result.verdict is Verdict.FAIL and stream.failed


def test_a_warn_contract_alerts_without_failing_the_run():
    c = contract(DECIDED["invariant"][0], on_fail="warn")
    seen, _, stream = alerts_by_event([c], [ev("x.y", 0, attrs={"a.b": 6})])
    assert len(seen) == 1 and not stream.failed


def test_alerts_stop_at_the_limit_of_stored_findings():
    events = [ev("x.y", t, attrs={"a.b": 9}) for t in range(MAX_FINDINGS_PER_CONTRACT + 20)]
    seen, (result,), _ = alerts_by_event([contract(DECIDED["invariant"][0])], events)
    assert len(seen) == MAX_FINDINGS_PER_CONTRACT and result.stats["violations"] == len(events)


@pytest.mark.parametrize("part", ["rule", "precondition", "evidence"])
def test_a_crash_is_an_error_for_that_contract_only(part):
    crash = {"event_type": "x.y", "where": 'e.attributes["a.b"] > 0'}  # a string is not comparable
    counted = {"kind": "count", "select": SELECT, "min": 1}
    broken = (contract({**counted, "select": crash}, "a.broken") if part == "rule"
              else contract(counted, "a.broken", **{part: crash}))
    healthy = contract(counted, "a.healthy")
    seen, results, _ = alerts_by_event([broken, healthy], [ev("x.y", 0, attrs={"a.b": "text"}), ev("x.y", 1)])
    assert results[1].verdict is Verdict.PASS
    assert results[0].verdict is Verdict.ERROR and "ExpressionRuntimeError" in results[0].error
    assert results[0].summary.startswith(f"{part} evaluation failed: ")
    assert [a.error for _, a in seen] == [results[0].summary]


def test_out_of_order_input_is_refused_at_the_event_that_goes_back():
    stream = StreamEvaluator([contract(DECIDED["count"][0])])
    stream.feed(ev("x.y", 5))
    stream.feed(ev("x.y", 5))
    with pytest.raises(ValueError, match="time-ordered"):
        stream.feed(ev("x.y", 4))


def test_no_events_and_no_contracts_are_not_a_pass():
    assert evaluate_contracts([], []) == []
    assert [r.verdict for r in evaluate_contracts([contract(DEADLINE)], iter(()))] == [Verdict.INCONCLUSIVE]


# -- memory ----------------------------------------------------------------------

_BOUNDED = {
    "count": {"kind": "count", "select": {"event_type": "req"}, "min": 1},
    "response": {**DEADLINE, "correlate_by": "txn"},
    "missed response": {**DEADLINE, "correlate_by": "txn", "response": {"event_type": "never"}},
    "threshold": {"kind": "threshold", "select": {"event_type": "ack"}, "attribute": "a.n", "aggregate": "max",
                  "op": "<=", "value": 99999},
    "coverage": {"kind": "coverage", "select": {"event_type": "ack"}, "attribute": "a.n", "bins": [1, 2]},
    "invariant": {"kind": "invariant", "select": {"event_type": "ack"}, "expect": 'e.attributes["a.n"] < 0'},
    "successive": {"kind": "successive", "select": {"event_type": "ack"},
                   "expect": 'curr.attributes["a.n"] > prev.attributes["a.n"]'},
    "transitions": {"kind": "transitions", "select": {"event_type": "*"}, "state": "event_type", "group_by": "ue",
                    "allowed": {"req": ["ack"], "ack": ["req"]}},
}


def _pairs(n: int):
    for i in range(n):
        for t, kind in ((i * MS, "req"), (i * MS + 1, "ack")):
            yield NormalizedEvent("r", f"{kind}{i}", "s", "sub", t, kind,
                                  correlation_ids={"txn": i, "ue": i % 5}, attributes={"a.n": i})


def _held(rule: dict, pairs: int) -> int:
    """Bytes in use after a trace of ``pairs``. Collected first, since a peak also counts whatever the
    interpreter has not freed yet, which depends on the tests that ran before."""
    gc.collect()
    tracemalloc.start()
    try:
        stream = StreamEvaluator([contract(rule)])
        for event in _pairs(pairs):
            stream.feed(event)
        gc.collect()
        return tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("name", _BOUNDED)
def test_memory_does_not_grow_with_the_trace(name):
    """Four times the events, the same memory. Holding the events would add over 1 MB."""
    _held(_BOUNDED[name], 50)  # fill the caches
    small, large = _held(_BOUNDED[name], 300), _held(_BOUNDED[name], 1200)
    assert large < small + 5_000, (small, large)


def test_the_memory_check_itself_sees_a_rule_that_grows():
    rule = {**_BOUNDED["missed response"], "exclusive": True}  # one queue slot per missed trigger
    assert _held(rule, 1200) > _held(rule, 300) + 5_000


def test_events_are_parsed_lazily_and_errors_name_the_line():
    good = '{"run_id": "r", "event_id": "1", "source_system": "s", "subsystem": "b", "timestamp_ns": 1, "event_type": "x"}'
    events = iter_events([good, "", "{"], "live.jsonl")
    assert next(events).event_id == "1"
    with pytest.raises(ValueError, match=r"^live\.jsonl:3: "):
        next(events)
