"""Built-in rule kinds.

| kind          | checks                                                        |
|---------------|---------------------------------------------------------------|
| count         | number of matching events is within [min, max]                |
| response      | every trigger is followed by a response (optionally in time)  |
| transitions   | per-entity state changes follow an allowed state machine      |
| threshold     | an aggregate (max, mean, p99...) of an attribute is in bounds |
| coverage      | every listed value of an attribute is observed                |
| invariant     | an expression holds for every matching event                  |
| successive    | an expression holds between consecutive matching events       |

A rule is a state machine: ``start()`` returns a state that is fed the trace one
event at a time, so a trace of any length needs only what the rule must remember
(docs/streaming.md lists what that is per kind).

Every rule except ``count`` and ``coverage`` has a minimum-observations knob
(``min_triggers``, ``min_events``, ``min_samples``, ``min_matches``,
``min_pairs``) defaulting to 1. With zero observations a rule is INCONCLUSIVE,
never a vacuous PASS; only ``count``, and ``threshold`` over ``count`` without
``min_samples``, judge an observed zero. A violation that is already certain
stays a FAIL below the minimum.
"""

from __future__ import annotations

import operator
from bisect import insort
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence, TypeVar

from crosslayer.core.contracts.expressions import Expression
from crosslayer.core.contracts.model import (
    MAX_FINDINGS_PER_CONTRACT,
    EvidenceRef,
    FindingCollector,
    FindingKind,
    Rule,
    RuleOutcome,
    RuleState,
)
from crosslayer.core.contracts.selectors import Selector, parse_selector
from crosslayer.core.errors import ConfigError, MissingEvidence
from crosslayer.core.telemetry.events import NormalizedEvent
from crosslayer.core.units import format_ns, ms_to_ns
from crosslayer.core.verdict import Verdict

RULE_TYPES: dict[str, type[Rule]] = {}
_T = TypeVar("_T")
_EVIDENCE = operator.attrgetter(*EvidenceRef.__annotations__)
"""The fields of an ``EvidenceRef`` of an event, in its argument order."""


def register_rule(cls: type[Rule]) -> type[Rule]:
    if cls.kind in RULE_TYPES:
        raise ValueError(f"rule kind {cls.kind!r} already registered")
    RULE_TYPES[cls.kind] = cls
    return cls


def parse_rule(raw: Any, location: str) -> Rule:
    if not isinstance(raw, Mapping):
        raise ConfigError("rule must be a mapping", location=location)
    kind = raw.get("kind")
    if kind not in RULE_TYPES:
        raise ConfigError(
            f"unknown rule kind {kind!r} (available: {sorted(RULE_TYPES)})",
            location=f"{location}.kind",
        )
    body = {k: v for k, v in raw.items() if k != "kind"}
    return RULE_TYPES[kind].parse(body, location)


# -- parsing helpers ------------------------------------------------------------


def _check_keys(raw: Mapping[str, Any], required: set[str], optional: set[str], location: str) -> None:
    missing = required - raw.keys()
    if missing:
        raise ConfigError(f"missing required keys {sorted(missing)}", location=location)
    unknown = raw.keys() - required - optional
    if unknown:
        raise ConfigError(
            f"unknown keys {sorted(unknown)} (allowed: {sorted(required | optional)})",
            location=location,
        )


def _int(raw: Mapping[str, Any], key: str, location: str, default: int | None, minimum: int = 0) -> int | None:
    if key not in raw:
        return default
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ConfigError(f"must be an integer >= {minimum}", location=f"{location}.{key}")
    return value


def _str(raw: Mapping[str, Any], key: str, location: str, default: str | None = None) -> str | None:
    if key not in raw:
        return default
    value = raw[key]
    if not isinstance(value, str) or not value:
        raise ConfigError("must be a non-empty string", location=f"{location}.{key}")
    return value


def _check_state_name(value: Any, location: str) -> None:
    if isinstance(value, str) and value:
        return
    hint = ""
    if isinstance(value, bool):
        # YAML 1.1 reads unquoted ON/OFF/yes/no/true/false as booleans.
        hint = " (YAML read an unquoted ON/OFF/yes/no as a boolean; quote it, e.g. \"ON\")"
    raise ConfigError(f"state names must be non-empty strings, got {value!r}{hint}", location=location)


def _group_of(event: NormalizedEvent, group_by: str | None) -> str | None:
    if group_by is None:
        return "*"
    return event.correlation_ids.get(group_by)


def _insufficient(observed: int, required: int, what: str, stats: dict[str, Any]) -> RuleOutcome:
    return RuleOutcome(
        verdict=Verdict.INCONCLUSIVE,
        summary=f"only {observed} {what} observed (need >= {required}); nothing to verify",
        stats=stats,
    )


# -- count -----------------------------------------------------------------------


@register_rule
class CountRule(Rule):
    kind = "count"

    def selectors(self) -> dict[str, Selector]:
        return {"select": self.select}

    def __init__(self, select: Selector, minimum: int | None, maximum: int | None) -> None:
        self.select = select
        self.minimum = minimum
        self.maximum = maximum

    @classmethod
    def parse(cls, raw: Mapping[str, Any], location: str) -> "CountRule":
        _check_keys(raw, {"select"}, {"min", "max"}, location)
        minimum = _int(raw, "min", location, None)
        maximum = _int(raw, "max", location, None)
        if minimum is None and maximum is None:
            raise ConfigError("count rule needs 'min', 'max', or both", location=location)
        if minimum is not None and maximum is not None and minimum > maximum:
            raise ConfigError("'min' must be <= 'max'", location=location)
        return cls(parse_selector(raw["select"], f"{location}.select"), minimum, maximum)

    def start(self) -> RuleState:
        return _CountState(self)


class _CountState(RuleState):
    def __init__(self, rule: CountRule) -> None:
        super().__init__()
        self.rule = rule
        self.matches = rule.select.matches
        self.least = rule.minimum or 0
        self.most = float("inf") if rule.maximum is None else rule.maximum
        self.n = 0
        self.latest: deque[NormalizedEvent] = deque(maxlen=5)
        self.excess: list[NormalizedEvent] = []

    def feed(self, event: NormalizedEvent) -> None:
        if not self.matches(event):
            return
        self.n += 1
        if self.n < self.least:
            self.latest.append(event)
        elif self.n > self.most and len(self.excess) < 5:
            self.excess.append(event)
            if len(self.excess) == 1:
                self.found = self._too_many()

    def _too_many(self) -> FindingCollector:
        f = FindingCollector()
        f.violation(
            f"expected at most {self.rule.maximum} events matching ({self.rule.select.describe()}), observed {self.n}",
            self.excess,
            at_ns=self.excess[0].timestamp_ns,
            observed=self.n,
        )
        return f

    def finish(self, end_ns: int | None) -> RuleOutcome:
        rule, n = self.rule, self.n
        bounds = f"[{self.least}, {rule.maximum if rule.maximum is not None else 'inf'}]"
        if n < self.least:
            self.found.violation(
                f"expected at least {rule.minimum} events matching ({rule.select.describe()}), observed {n}",
                self.latest,
                at_ns=end_ns,
                observed=n,
            )
        elif self.excess:
            self.found = self._too_many()  # the same finding, now with the final count
        return RuleOutcome(
            verdict=self.found.verdict(),
            summary=f"{n} matching events, allowed range {bounds}",
            findings=self.found.findings,
            stats={"observed": n, "violations": self.found.violations},
        )


# -- response --------------------------------------------------------------------


@register_rule
class ResponseRule(Rule):
    """Every trigger must be followed by a matching response.

    With ``correlate_by``, trigger and response must share that correlation id
    (strong evidence). Without it, any response after the trigger counts and
    the result is flagged as time-window-only correlation (weaker evidence).

    With ``exclusive``, each response satisfies at most one trigger (first in,
    first out per correlation key).

    With ``within_ms``, a trigger whose deadline falls after the end of the
    observed trace is *unresolved*, not failed: the system may still have
    answered after the logs stopped.
    """

    kind = "response"

    def selectors(self) -> dict[str, Selector]:
        named = {"trigger": self.trigger}
        named.update({f"response[{i}]": r for i, r in enumerate(self.responses)})
        return named

    def requirements(self) -> list[tuple[str, str, str]]:
        if self.correlate_by is None:
            return []
        return [(name, "correlation_ids", self.correlate_by) for name in self.selectors()]

    def __init__(
        self,
        trigger: Selector,
        responses: tuple[Selector, ...],
        correlate_by: str | None,
        within_ns: int | None,
        min_triggers: int,
        exclusive: bool = False,
    ) -> None:
        self.exclusive = exclusive
        self.trigger = trigger
        self.responses = responses
        self.correlate_by = correlate_by
        self.within_ns = within_ns
        self.min_triggers = min_triggers

    @classmethod
    def parse(cls, raw: Mapping[str, Any], location: str) -> "ResponseRule":
        _check_keys(raw, {"trigger", "response"}, {"correlate_by", "within_ms", "min_triggers", "exclusive"}, location)
        exclusive = raw.get("exclusive", False)
        if not isinstance(exclusive, bool):
            raise ConfigError("must be true or false", location=f"{location}.exclusive")
        response_raw = raw["response"]
        if isinstance(response_raw, Mapping):
            response_raw = [response_raw]
        if not isinstance(response_raw, list) or not response_raw:
            raise ConfigError("must be a selector or non-empty list of selectors", location=f"{location}.response")
        within_ns = None
        if "within_ms" in raw:
            value = raw["within_ms"]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                raise ConfigError("must be a positive number", location=f"{location}.within_ms")
            within_ns = ms_to_ns(value)
        return cls(
            trigger=parse_selector(raw["trigger"], f"{location}.trigger"),
            responses=tuple(
                parse_selector(r, f"{location}.response[{i}]") for i, r in enumerate(response_raw)
            ),
            correlate_by=_str(raw, "correlate_by", location),
            within_ns=within_ns,
            min_triggers=_int(raw, "min_triggers", location, 1) or 0,
            exclusive=exclusive,
        )

    def start(self) -> RuleState:
        return _ResponseState(self)


@dataclass(slots=True)
class _Trigger:
    seq: int
    event: NormalizedEvent
    key: str | None
    late: NormalizedEvent | None = None
    """The response, when it came after the deadline."""


class _ResponseState(RuleState):
    """Holds the triggers that still wait, and drops each when it is answered
    or its deadline passes.

    An overdue trigger is a violation from that moment, but a response may
    still come and belongs in the finding. So the overdue triggers that will be
    listed are kept. With ``exclusive`` every overdue trigger keeps its place
    in the queue too (as None once it needs no finding), because it still
    consumes the next response.
    """

    timed = True

    def __init__(self, rule: ResponseRule) -> None:
        super().__init__()
        self.rule = rule
        self.now = -1
        self.triggers = self.answered = self.latency_sum = self.latency_max = 0
        self.waiting: OrderedDict[int, _Trigger] = OrderedDict()  # in trigger order, so by deadline
        self.queues: dict[str, deque[_Trigger]] = {}  # the same triggers by correlation key
        self.overdue: dict[str, deque[_Trigger | None]] = {}
        self.missed: list[_Trigger] = []  # the first overdue triggers, in trigger order
        self.unkeyed: list[_Trigger] = []  # the first triggers without the correlation id
        # A response also answers a trigger that has the same timestamp but comes after it.
        self.unclaimed: dict[str, list[NormalizedEvent]] = {}  # responses at self.now
        # With exclusive: a trigger that gets an event X as its response only if X, itself
        # a trigger waiting at the head of the queue, is never answered.
        self.contested: dict[str, _Trigger] = {}

    def feed(self, event: NormalizedEvent) -> None:
        rule = self.rule
        is_trigger = rule.trigger.matches(event)
        is_response = any(s.matches(event) for s in rule.responses)
        if not is_trigger and not is_response:
            return
        if event.timestamp_ns > self.now:
            self.now = event.timestamp_ns
            self.advance(self.now)
            self.unclaimed.clear()
        key = _group_of(event, rule.correlate_by)
        claimed = is_response and key is not None and self._respond(key, event)
        if is_trigger:
            self._trigger(key, event)
        if is_response and key is not None and not claimed:
            spare = self.unclaimed.setdefault(key, [])
            if rule.exclusive or not spare:
                spare.append(event)

    def _trigger(self, key: str | None, event: NormalizedEvent) -> None:
        trigger = _Trigger(self.triggers, event, key)
        self.triggers += 1
        if key is None:
            self.found.unresolved(f"trigger has no '{self.rule.correlate_by}' correlation id", [event])
            if len(self.unkeyed) < MAX_FINDINGS_PER_CONTRACT:
                self.unkeyed.append(trigger)
            return
        spare = self.unclaimed.get(key)
        if spare and not (self.rule.exclusive and key in self.queues):
            self._answered(0)
            if self.rule.exclusive:
                spare.pop(0)
            return
        if spare:
            self.contested[key] = trigger
            del self.unclaimed[key]
        self.waiting[trigger.seq] = trigger
        self.queues.setdefault(key, deque()).append(trigger)

    def _respond(self, key: str, response: NormalizedEvent) -> bool:
        """Give the response to whoever waits for it. True if that used it up."""
        if not self.rule.exclusive:
            for late in self.overdue.pop(key, ()):
                if late is not None:
                    late.late = response
            for trigger in self.queues.pop(key, ()):
                del self.waiting[trigger.seq]
                self._answered(response.timestamp_ns - trigger.event.timestamp_ns)
            return False
        if key in self.overdue:
            first = _pop_first(self.overdue, key)
            if first is not None:
                first.late = response
        elif key in self.queues:
            trigger = _pop_first(self.queues, key)
            del self.waiting[trigger.seq]
            self._answered(response.timestamp_ns - trigger.event.timestamp_ns)
        else:
            return False
        self.unclaimed.pop(key, None)
        contested = self.contested.pop(key, None)
        if contested is not None and contested.seq not in self.waiting:
            self._miss(contested)  # its deadline passed while the question was open
        return True

    def _answered(self, latency: int) -> None:
        self.answered += 1
        self.latency_sum += latency
        self.latency_max = max(self.latency_max, latency)

    def advance(self, now_ns: int) -> None:
        within = self.rule.within_ns
        while within is not None and self.waiting:
            trigger = next(iter(self.waiting.values()))
            if trigger.event.timestamp_ns + within >= now_ns:
                return
            del self.waiting[trigger.seq]
            assert trigger.key is not None
            _pop_first(self.queues, trigger.key)
            listed = self.contested.get(trigger.key) is trigger or self._miss(trigger)
            if listed or self.rule.exclusive:
                self.overdue.setdefault(trigger.key, deque()).append(trigger if listed else None)

    def _miss(self, trigger: _Trigger) -> bool:
        """Count an overdue trigger as a violation. False if it will not be listed."""
        self._violation(self.found, trigger, 0)
        insort(self.missed, trigger, key=lambda t: t.seq)
        del self.missed[MAX_FINDINGS_PER_CONTRACT:]
        return trigger.seq <= self.missed[-1].seq

    def _label(self, trigger: _Trigger) -> str:
        by = self.rule.correlate_by
        return f"{by}={trigger.key}" if by else trigger.event.event_id

    def _violation(self, f: FindingCollector, trigger: _Trigger, end_ns: int) -> None:
        within, event, response = self.rule.within_ns, trigger.event, trigger.late
        at_ns = end_ns if within is None else event.timestamp_ns + within
        if response is not None:
            assert within is not None
            latency = response.timestamp_ns - event.timestamp_ns
            f.violation(
                f"{self._label(trigger)}: response '{response.event_type}' after {format_ns(latency)}, "
                f"limit {format_ns(within)}",
                [event, response],
                at_ns=at_ns,
                latency_ns=latency,
            )
        else:
            f.violation(
                f"{self._label(trigger)}: no response{self._deadline()} to '{event.event_type}'", [event], at_ns=at_ns
            )

    def _deadline(self) -> str:
        return f" within {format_ns(self.rule.within_ns)}" if self.rule.within_ns is not None else ""

    def finish(self, end_ns: int | None) -> RuleOutcome:
        rule, within, end = self.rule, self.rule.within_ns, end_ns or 0
        for trigger in self.contested.values():
            self.waiting.pop(trigger.seq, None)
            self._answered(0)

        # Rebuild the findings in trigger order, now that every late response is known.
        f = FindingCollector()
        for t in sorted([*self.unkeyed, *self.missed, *self.waiting.values()], key=lambda t: t.seq):
            if t.key is None:
                f.unresolved(f"trigger has no '{rule.correlate_by}' correlation id", [t.event])
            elif t.late is None and within is not None and t.event.timestamp_ns + within > end:
                f.unresolved(f"{self._label(t)}: no response yet, but the trace ends before the deadline", [t.event])
            else:
                self._violation(f, t, end)
        f.counts[FindingKind.UNRESOLVED] += self.found.unresolved_count - len(self.unkeyed)
        f.counts[FindingKind.VIOLATION] += self.found.violations - len(self.missed)
        self.found = f

        stats: dict[str, Any] = {
            "triggers": self.triggers,
            "satisfied": self.answered,
            "violations": f.violations,
            "unresolved": f.unresolved_count,
            "correlation": f"id:{rule.correlate_by}" if rule.correlate_by else "time_window_only",
        }
        if self.answered:
            stats["latency_ns_max"] = self.latency_max
            stats["latency_ns_mean"] = self.latency_sum // self.answered

        if self.triggers < rule.min_triggers and not f.violations:
            return _insufficient(self.triggers, rule.min_triggers, "triggers", stats)
        return RuleOutcome(
            verdict=f.verdict(),
            summary=(
                f"{self.answered}/{self.triggers} triggers answered{self._deadline()}; "
                f"{f.violations} violations, {f.unresolved_count} unresolved"
            ),
            findings=f.findings,
            stats=stats,
        )


def _pop_first(queues: dict[str, deque[_T]], key: str) -> _T:
    """Take the oldest entry of a queue; a queue is deleted when it runs empty."""
    queue = queues[key]
    first = queue.popleft()
    if not queue:
        del queues[key]
    return first


# -- transitions -----------------------------------------------------------------


@register_rule
class TransitionsRule(Rule):
    """Per-entity state machine check.

    ``state`` is either ``event_type`` (the event type is the state) or
    ``{attribute: ns.key}``. ``group_by`` names the correlation id that
    identifies the entity (a UE, a packet, a transaction).
    """

    kind = "transitions"

    def selectors(self) -> dict[str, Selector]:
        return {"select": self.select}

    def requirements(self) -> list[tuple[str, str, str]]:
        reqs = []
        if self.group_by is not None:
            reqs.append(("select", "correlation_ids", self.group_by))
        if self.state_attribute is not None:
            reqs.append(("select", "attributes", self.state_attribute))
        return reqs

    def __init__(
        self,
        select: Selector,
        state_attribute: str | None,
        group_by: str | None,
        allowed: dict[str, frozenset[str]],
        initial: frozenset[str] | None,
        allow_repeat: bool,
        min_events: int,
        final: frozenset[str] | None = None,
    ) -> None:
        self.select = select
        self.state_attribute = state_attribute
        self.group_by = group_by
        self.allowed = allowed
        self.initial = initial
        self.final = final
        self.allow_repeat = allow_repeat
        self.min_events = min_events
        self.known_states = set(allowed) | {s for targets in allowed.values() for s in targets}

    @classmethod
    def parse(cls, raw: Mapping[str, Any], location: str) -> "TransitionsRule":
        _check_keys(
            raw,
            {"select", "state", "allowed"},
            {"group_by", "initial", "final", "allow_repeat", "min_events"},
            location,
        )
        state = raw["state"]
        if state == "event_type":
            state_attribute = None
        elif isinstance(state, Mapping) and set(state) == {"attribute"} and isinstance(state["attribute"], str):
            state_attribute = state["attribute"]
        else:
            raise ConfigError("must be 'event_type' or {attribute: <name>}", location=f"{location}.state")

        allowed_raw = raw["allowed"]
        if not isinstance(allowed_raw, Mapping) or not allowed_raw:
            raise ConfigError("must be a mapping of state -> list of next states", location=f"{location}.allowed")
        allowed: dict[str, frozenset[str]] = {}
        for src, targets in allowed_raw.items():
            _check_state_name(src, f"{location}.allowed")
            if targets is None:
                targets = []
            if not isinstance(targets, list):
                raise ConfigError("must be a list of state names", location=f"{location}.allowed.{src}")
            for target in targets:
                _check_state_name(target, f"{location}.allowed.{src}")
            allowed[src] = frozenset(targets)
        known = set(allowed) | {s for targets in allowed.values() for s in targets}

        def state_set(name: str) -> frozenset[str] | None:
            if name not in raw:
                return None
            value = raw[name]
            if isinstance(value, str):
                value = [value]
            if not isinstance(value, list) or not value:
                raise ConfigError("must be a state or list of states", location=f"{location}.{name}")
            for item in value:
                _check_state_name(item, f"{location}.{name}")
            unknown = sorted(set(value) - known)
            if unknown:
                raise ConfigError(
                    f"{name} states {unknown} do not appear in 'allowed'", location=f"{location}.{name}"
                )
            return frozenset(value)

        initial = state_set("initial")
        final = state_set("final")

        allow_repeat = raw.get("allow_repeat", False)
        if not isinstance(allow_repeat, bool):
            raise ConfigError("must be true or false", location=f"{location}.allow_repeat")

        return cls(
            select=parse_selector(raw["select"], f"{location}.select"),
            state_attribute=state_attribute,
            group_by=_str(raw, "group_by", location),
            allowed=allowed,
            initial=initial,
            final=final,
            allow_repeat=allow_repeat,
            min_events=_int(raw, "min_events", location, 1) or 0,
        )

    def _state(self, event: NormalizedEvent) -> str:
        if self.state_attribute is None:
            return event.event_type
        if self.state_attribute not in event.attributes:
            raise MissingEvidence(f"state attribute '{self.state_attribute}' missing")
        return str(event.attributes[self.state_attribute])

    def start(self) -> RuleState:
        return _TransitionsState(self)


class _TransitionsState(RuleState):
    """Holds the last state of every entity and the evidence for it. An entity in
    a final state stays too: any later event of it is judged against that state."""

    def __init__(self, rule: TransitionsRule) -> None:
        super().__init__()
        self.rule = rule
        self.matches = rule.select.matches
        # Evidence as a bare tuple: a third of the memory of the event, times every entity.
        self.last: dict[str, tuple[tuple[Any, ...], str]] = {}
        self.events = self.transitions = 0

    def _label(self, group: str) -> str:
        return f"{self.rule.group_by}={group}" if self.rule.group_by else "stream"

    def feed(self, event: NormalizedEvent) -> None:
        if not self.matches(event):
            return
        rule = self.rule
        self.events += 1
        group = _group_of(event, rule.group_by)
        if group is None:
            self.found.unresolved(f"event has no '{rule.group_by}' correlation id", [event])
            return
        try:
            state = rule._state(event)
        except MissingEvidence as exc:
            self.found.unresolved(str(exc), [event])
            return

        previous = self.last.get(group)
        self.last[group] = (_EVIDENCE(event), state)
        if previous is not None and state in rule.known_states:
            self.transitions += 1
            evidence, prev_state = previous
            repeat_ok = rule.allow_repeat and state == prev_state
            if not repeat_ok and state not in rule.allowed.get(prev_state, frozenset()):
                self.found.violation(
                    f"{self._label(group)}: illegal transition '{prev_state}' -> '{state}'",
                    [EvidenceRef(*evidence), event],
                    from_state=prev_state,
                    to_state=state,
                )
        elif state not in rule.known_states:
            self.found.violation(f"{self._label(group)}: unknown state '{state}'", [event], state=state)
        elif rule.initial is not None and state not in rule.initial:
            self.found.violation(
                f"{self._label(group)}: starts in '{state}', expected one of {sorted(rule.initial)}",
                [event],
                state=state,
            )

    def finish(self, end_ns: int | None) -> RuleOutcome:
        rule, f = self.rule, self.found
        if rule.final is not None:
            for group, (evidence, last_state) in self.last.items():
                if last_state not in rule.final:
                    f.violation(
                        f"{self._label(group)}: ends in '{last_state}', expected one of {sorted(rule.final)}",
                        [EvidenceRef(*evidence)],
                        state=last_state,
                    )

        stats = {
            "events": self.events,
            "entities": len(self.last),
            "transitions": self.transitions,
            "violations": f.violations,
            "unresolved": f.unresolved_count,
        }
        if self.events < rule.min_events and not f.violations:
            return _insufficient(self.events, rule.min_events, "events", stats)
        return RuleOutcome(
            verdict=f.verdict(),
            summary=f"{self.transitions} transitions across {len(self.last)} entities; {f.violations} illegal",
            findings=f.findings,
            stats=stats,
        )


# -- threshold -------------------------------------------------------------------

_COMPARATORS: dict[str, Callable[[float, float], bool]] = {
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
    "==": operator.eq,
    "!=": operator.ne,
}
_PERCENTILES = {"p50": 50, "p90": 90, "p95": 95, "p99": 99}
_AGGREGATES = {"max", "min", "mean", "sum", "count", *_PERCENTILES}
_ONE_WAY = {("max", "<"), ("max", "<="), ("min", ">"), ("min", ">="), ("count", "<"), ("count", "<=")}
"""Aggregate and operator pairs that, once violated, no further event can satisfy again."""


def nearest_rank_percentile(sorted_values: Sequence[Any], pct: int) -> Any:
    """Nearest-rank percentile: the smallest value with at least pct% of
    samples at or below it. Always returns an observed sample (no interpolation),
    so the evidence can point at a real event.

    The rank ceil(pct * n / 100) is computed in integer arithmetic so it can
    never be off by one from float rounding."""
    rank = max(1, -(-pct * len(sorted_values) // 100))
    return sorted_values[rank - 1]


@register_rule
class ThresholdRule(Rule):
    kind = "threshold"

    def selectors(self) -> dict[str, Selector]:
        return {"select": self.select}

    def requirements(self) -> list[tuple[str, str, str]]:
        return [("select", "attributes", self.attribute)] if self.attribute else []

    def __init__(
        self,
        select: Selector,
        attribute: str | None,
        aggregate: str,
        op: str,
        value: float,
        min_samples: int,
    ) -> None:
        self.select = select
        self.attribute = attribute
        self.aggregate = aggregate
        self.op = op
        self.value = value
        self.min_samples = min_samples

    @classmethod
    def parse(cls, raw: Mapping[str, Any], location: str) -> "ThresholdRule":
        _check_keys(raw, {"select", "aggregate", "op", "value"}, {"attribute", "min_samples"}, location)
        aggregate = raw["aggregate"]
        if aggregate not in _AGGREGATES:
            raise ConfigError(f"must be one of {sorted(_AGGREGATES)}", location=f"{location}.aggregate")
        op = raw["op"]
        if op not in _COMPARATORS:
            raise ConfigError(f"must be one of {sorted(_COMPARATORS)}", location=f"{location}.op")
        value = raw["value"]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError("must be a number", location=f"{location}.value")
        attribute = _str(raw, "attribute", location)
        if attribute is None and aggregate != "count":
            raise ConfigError(f"'attribute' is required for aggregate '{aggregate}'", location=location)
        return cls(
            select=parse_selector(raw["select"], f"{location}.select"),
            attribute=attribute,
            aggregate=aggregate,
            op=op,
            value=value,
            # A count of zero can be the goal ("no errors"), so only an explicit minimum applies.
            min_samples=_int(raw, "min_samples", location, 0 if aggregate == "count" else 1) or 0,
        )

    def start(self) -> RuleState:
        return _TallyState(self) if self.aggregate == "count" else _SamplesState(self)

    def ok(self, observed: float) -> bool:
        return _COMPARATORS[self.op](observed, self.value)

    @property
    def expected(self) -> str:
        return f"{self.aggregate} {self.op} {self.value:g}"

    @property
    def one_way(self) -> bool:
        return (self.aggregate, self.op) in _ONE_WAY


class _TallyState(RuleState):
    """``aggregate: count`` looks at how many events match, not at an attribute."""

    def __init__(self, rule: ThresholdRule) -> None:
        super().__init__()
        self.rule = rule
        self.n = 0
        self.first: list[NormalizedEvent] = []
        self.last_ns: int | None = None

    def feed(self, event: NormalizedEvent) -> None:
        if not self.rule.select.matches(event):
            return
        self.n += 1
        self.last_ns = event.timestamp_ns
        if len(self.first) < 5:
            self.first.append(event)
        if self.rule.one_way and not self.found.violations and not self.rule.ok(self.n):
            self.found = self._judge()

    def _judge(self) -> FindingCollector:
        f = FindingCollector()
        if not self.rule.ok(self.n):
            f.violation(f"count {self.n:g} violates {self.rule.expected}", self.first, at_ns=self.last_ns)
        return f

    def finish(self, end_ns: int | None) -> RuleOutcome:
        stats = {"observed": self.n, "samples": self.n}
        if self.n < self.rule.min_samples and not self.found.violations:
            return _insufficient(self.n, self.rule.min_samples, "matching events", stats)
        self.found = self._judge()
        return RuleOutcome(
            verdict=self.found.verdict(),
            summary=f"count = {self.n:g} (expected {self.rule.expected})",
            findings=self.found.findings,
            stats=stats,
        )


class _SamplesState(RuleState):
    """Aggregates one attribute.

    ``max`` and ``min`` need one sample. The other aggregates need every value,
    and only the value: ``mean`` and ``sum`` add in sorted order, so the result
    does not depend on arrival order, and a percentile picks one of them. A
    percentile that breaks the bound is itself a sample that breaks the bound,
    so evidence is kept for those samples only.
    """

    # ponytail: one number per sample for mean and sum. A running exact sum
    # needs none, but can change the last digit of today's float results.

    def __init__(self, rule: ThresholdRule) -> None:
        super().__init__()
        self.rule = rule
        self.n = self.missing = 0
        self.extreme = rule.aggregate in ("max", "min")
        self.witness: tuple[float, int, NormalizedEvent] | None = None  # max and min
        self.values: list[float] = []  # the other aggregates
        self.offenders: dict[int, EvidenceRef] = {}  # percentiles: by sample number
        # Upper bounds are broken by the largest samples, lower bounds by the smallest.
        self.sign = -1 if rule.op in ("<", "<=") else 1
        self.worst: list[tuple[float, int, NormalizedEvent]] = []  # five samples, worst first

    def feed(self, event: NormalizedEvent) -> None:
        rule = self.rule
        if not rule.select.matches(event):
            return
        value = event.attributes.get(rule.attribute)  # type: ignore[arg-type]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            self.missing += 1
            return
        number = self.n
        self.n += 1
        rank = self.sign * value
        if number < 5 or rank < self.worst[-1][0]:
            insort(self.worst, (rank, number, event))  # the sample number settles ties
            del self.worst[5:]
        if not self.extreme:
            self.values.append(value)
            if rule.aggregate in _PERCENTILES and not rule.ok(value):
                self.offenders[number] = EvidenceRef.of(event)
        elif (self.witness is None or (value >= self.witness[0] if rule.aggregate == "max"
                                       else value < self.witness[0])):
            self.witness = (value, number, event)
        if rule.one_way and not self.found.violations and not rule.ok(self.observe()[0]):
            self.found = self._judge()

    def observe(self) -> tuple[float, int | None, NormalizedEvent | EvidenceRef | None]:
        """The aggregate, and the sample it comes from if it is one."""
        if self.witness is not None:
            return self.witness
        if self.rule.aggregate in _PERCENTILES:
            order = sorted(range(self.n), key=self.values.__getitem__)
            number = nearest_rank_percentile(order, _PERCENTILES[self.rule.aggregate])
            return self.values[number], number, self.offenders.get(number)
        total = sum(sorted(self.values))
        return total / self.n if self.rule.aggregate == "mean" else total, None, None

    def _judge(self) -> FindingCollector:
        rule = self.rule
        observed, number, witness = self.observe()
        f = FindingCollector()
        if not rule.ok(observed):
            evidence: list[NormalizedEvent | EvidenceRef] = [witness] if witness is not None else []
            evidence += [e for _, n, e in self.worst if n != number][: 5 - len(evidence)]
            message = f"{rule.attribute} {rule.aggregate} = {observed:g} violates {rule.expected}"
            # Missing samples cannot rescue a max-upper-bound or min-lower-bound
            # violation, but they could change a mean or percentile.
            if self.missing == 0 or rule.one_way:
                f.violation(message, evidence, at_ns=evidence[0].timestamp_ns if evidence else None, observed=observed)
            else:
                f.unresolved(
                    f"{message}, but {self.missing} matching events lacked the attribute",
                    evidence,
                    observed=observed,
                )
        elif self.missing:
            f.unresolved(
                f"{rule.attribute} {rule.aggregate} = {observed:g} satisfies {rule.expected} over "
                f"{self.n} samples, but {self.missing} matching events lacked the attribute",
                [],
            )
        return f

    def finish(self, end_ns: int | None) -> RuleOutcome:
        rule = self.rule
        stats: dict[str, Any] = {"samples": self.n, "missing_samples": self.missing}
        needed = max(rule.min_samples, 1)
        if self.n < needed and not self.found.violations:
            return _insufficient(self.n, needed, f"'{rule.attribute}' samples", stats)
        stats["observed"] = observed = self.observe()[0]
        self.found = self._judge()
        return RuleOutcome(
            verdict=self.found.verdict(),
            summary=f"{rule.attribute} {rule.aggregate} = {observed:g} over {self.n} samples (expected {rule.expected})",
            findings=self.found.findings,
            stats=stats,
        )


# -- coverage --------------------------------------------------------------------


@register_rule
class CoverageRule(Rule):
    """Every listed value (bin) of an attribute must be observed at least ``min_hits`` times.

    Functional-coverage closure as a contract: for example, every RV32I
    mnemonic retires at least once. A missing bin is a violation with no
    evidence events (what was never seen leaves none); the finding names the
    bin. If some selected events lack the attribute, an unmet bin is
    unresolved instead, since those events might have hit it.
    """

    kind = "coverage"

    def selectors(self) -> dict[str, Selector]:
        return {"select": self.select}

    def requirements(self) -> list[tuple[str, str, str]]:
        return [("select", "attributes", self.attribute)]

    def __init__(self, select: Selector, attribute: str, bins: tuple[Any, ...], min_hits: int) -> None:
        self.select = select
        self.attribute = attribute
        self.bins = bins
        self.min_hits = min_hits

    @classmethod
    def parse(cls, raw: Mapping[str, Any], location: str) -> "CoverageRule":
        _check_keys(raw, {"select", "attribute", "bins"}, {"min_hits"}, location)
        attribute = _str(raw, "attribute", location)
        bins = raw["bins"]
        if (not isinstance(bins, list) or not bins
                or not all(isinstance(b, (str, int, float)) and not isinstance(b, bool) for b in bins)):
            raise ConfigError("must be a non-empty list of strings or numbers", location=f"{location}.bins")
        if len(set(bins)) != len(bins):
            raise ConfigError("must not repeat a bin", location=f"{location}.bins")
        assert attribute is not None
        return cls(parse_selector(raw["select"], f"{location}.select"), attribute, tuple(bins),
                   _int(raw, "min_hits", location, 1, minimum=1) or 1)

    def start(self) -> RuleState:
        return _CoverageState(self)


class _CoverageState(RuleState):
    def __init__(self, rule: CoverageRule) -> None:
        super().__init__()
        self.rule = rule
        self.hits: dict[Any, int] = dict.fromkeys(rule.bins, 0)
        self.first: dict[Any, NormalizedEvent] = {}
        self.missing = 0
        self.last_ns: int | None = None

    def feed(self, event: NormalizedEvent) -> None:
        rule = self.rule
        if not rule.select.matches(event):
            return
        self.last_ns = event.timestamp_ns
        if rule.attribute not in event.attributes:
            self.missing += 1
            return
        value = event.attributes[rule.attribute]
        if value in self.hits:
            self.hits[value] += 1
            self.first.setdefault(value, event)

    def finish(self, end_ns: int | None) -> RuleOutcome:
        rule, hits, missing, f = self.rule, self.hits, self.missing, self.found
        if self.last_ns is None:
            return _insufficient(0, 1, "matching events", {"bins": len(rule.bins)})
        unmet = [b for b in rule.bins if hits[b] < rule.min_hits]
        for b in unmet:
            message = f"{rule.attribute} = {b!r} observed {hits[b]} times (need >= {rule.min_hits})"
            evidence = [self.first[b]] if b in self.first else []
            if missing:
                f.unresolved(f"{message}, but {missing} matching events lacked the attribute", evidence)
            else:
                f.violation(message, evidence, at_ns=self.last_ns, observed=hits[b])
        covered = len(rule.bins) - len(unmet)
        listed = ", ".join(map(str, unmet[:10])) + (" ..." if len(unmet) > 10 else "")
        return RuleOutcome(
            verdict=f.verdict(),
            summary=f"{covered}/{len(rule.bins)} bins of {rule.attribute} hit" + (f" (missing: {listed})" if unmet else ""),
            findings=f.findings,
            stats={"bins": len(rule.bins), "covered": covered, "unmet": [str(b) for b in unmet],
                   "missing_samples": missing, "violations": f.violations},
        )


# -- invariant -------------------------------------------------------------------


def _referenced_attributes(expr: Expression, event: NormalizedEvent) -> dict[str, Any]:
    """Attribute values an expression mentions, for readable violation reports."""
    return {k: v for k, v in event.attributes.items() if k in expr.source}


@register_rule
class InvariantRule(Rule):
    kind = "invariant"

    def selectors(self) -> dict[str, Selector]:
        return {"select": self.select}

    def requirements(self) -> list[tuple[str, str, str]]:
        return [("select", field, key) for field, key in sorted(self.expect.references())]

    def __init__(self, select: Selector, expect: Expression, min_matches: int) -> None:
        self.select = select
        self.expect = expect
        self.min_matches = min_matches

    @classmethod
    def parse(cls, raw: Mapping[str, Any], location: str) -> "InvariantRule":
        _check_keys(raw, {"select", "expect"}, {"min_matches"}, location)
        return cls(
            select=parse_selector(raw["select"], f"{location}.select"),
            expect=Expression(raw["expect"], names={"e"}, location=f"{location}.expect"),
            min_matches=_int(raw, "min_matches", location, 1) or 0,
        )

    def start(self) -> RuleState:
        return _InvariantState(self)


class _InvariantState(RuleState):
    def __init__(self, rule: InvariantRule) -> None:
        super().__init__()
        self.rule = rule
        self.matched = self.held = 0

    def feed(self, event: NormalizedEvent) -> None:
        rule = self.rule
        if not rule.select.matches(event):
            return
        self.matched += 1
        try:
            ok = rule.expect.evaluate(e=event)
        except MissingEvidence as exc:
            self.found.unresolved(str(exc), [event])
            return
        if ok:
            self.held += 1
        else:
            self.found.violation(
                f"invariant `{rule.expect.source}` is false",
                [event],
                observed=_referenced_attributes(rule.expect, event),
            )

    def finish(self, end_ns: int | None) -> RuleOutcome:
        rule, f, n = self.rule, self.found, self.matched
        stats = {"matches": n, "held": self.held, "violations": f.violations, "unresolved": f.unresolved_count}
        if n < rule.min_matches and not f.violations:
            return _insufficient(n, rule.min_matches, "matching events", stats)
        return RuleOutcome(
            verdict=f.verdict(),
            summary=f"held for {self.held}/{n} events",
            findings=f.findings,
            stats=stats,
        )


# -- successive ------------------------------------------------------------------


@register_rule
class SuccessiveRule(Rule):
    """Relation between each matching event and the previous one in the same
    group, e.g. ``curr.attributes["rtl.pc"] == prev.attributes["rtl.pc"] + 4``.
    ``when`` filters which pairs the relation applies to."""

    kind = "successive"

    def selectors(self) -> dict[str, Selector]:
        return {"select": self.select}

    def requirements(self) -> list[tuple[str, str, str]]:
        refs = set(self.expect.references())
        if self.when is not None:
            refs |= self.when.references()
        reqs = [("select", field, key) for field, key in sorted(refs)]
        if self.group_by is not None:
            reqs.append(("select", "correlation_ids", self.group_by))
        return reqs

    def __init__(
        self,
        select: Selector,
        expect: Expression,
        when: Expression | None,
        group_by: str | None,
        min_pairs: int,
    ) -> None:
        self.select = select
        self.expect = expect
        self.when = when
        self.group_by = group_by
        self.min_pairs = min_pairs

    @classmethod
    def parse(cls, raw: Mapping[str, Any], location: str) -> "SuccessiveRule":
        _check_keys(raw, {"select", "expect"}, {"when", "group_by", "min_pairs"}, location)
        names = {"prev", "curr"}
        return cls(
            select=parse_selector(raw["select"], f"{location}.select"),
            expect=Expression(raw["expect"], names=names, location=f"{location}.expect"),
            when=Expression(raw["when"], names=names, location=f"{location}.when") if "when" in raw else None,
            group_by=_str(raw, "group_by", location),
            min_pairs=_int(raw, "min_pairs", location, 1) or 0,
        )

    def start(self) -> RuleState:
        return _SuccessiveState(self)


class _SuccessiveState(RuleState):
    def __init__(self, rule: SuccessiveRule) -> None:
        super().__init__()
        self.rule = rule
        self.last: dict[str, NormalizedEvent] = {}
        self.checked = self.held = 0

    def feed(self, event: NormalizedEvent) -> None:
        rule = self.rule
        if not rule.select.matches(event):
            return
        group = _group_of(event, rule.group_by)
        if group is None:
            self.found.unresolved(f"event has no '{rule.group_by}' correlation id", [event])
            return
        prev = self.last.get(group)
        self.last[group] = event
        if prev is None:
            return
        try:
            if rule.when is not None and not rule.when.evaluate(prev=prev, curr=event):
                return
            self.checked += 1
            ok = rule.expect.evaluate(prev=prev, curr=event)
        except MissingEvidence as exc:
            self.found.unresolved(str(exc), [prev, event])
            return
        if ok:
            self.held += 1
        else:
            self.found.violation(
                f"`{rule.expect.source}` is false between consecutive events",
                [prev, event],
                prev=_referenced_attributes(rule.expect, prev),
                curr=_referenced_attributes(rule.expect, event),
            )

    def finish(self, end_ns: int | None) -> RuleOutcome:
        rule, f = self.rule, self.found
        stats = {"pairs_checked": self.checked, "held": self.held, "violations": f.violations,
                 "unresolved": f.unresolved_count}
        if self.checked < rule.min_pairs and not f.violations:
            return _insufficient(self.checked, rule.min_pairs, "event pairs", stats)
        return RuleOutcome(
            verdict=f.verdict(),
            summary=f"held for {self.held}/{self.checked} consecutive pairs",
            findings=f.findings,
            stats=stats,
        )
