"""Evaluate contracts against an event stream and aggregate a run verdict.

There is one evaluator. A finished run and a live monitor both feed it one event
at a time, so they cannot disagree.
"""

from __future__ import annotations

import traceback
from dataclasses import dataclass
from typing import Callable, Iterable, Sequence

from crosslayer.core.contracts.model import (
    BoundaryContract,
    ContractResult,
    Criticality,
    FailurePolicy,
    Finding,
    FindingKind,
    RuleState,
)
from crosslayer.core.contracts.selectors import Selector
from crosslayer.core.telemetry.events import NormalizedEvent
from crosslayer.core.verdict import Verdict


@dataclass(frozen=True)
class Alert:
    """What a contract has to say before the trace is over."""

    contract: BoundaryContract
    finding: Finding | None = None
    """A violation that no later event takes back."""
    error: str | None = None
    """The check itself broke; no finding then."""
    evidence_pending: bool = False
    """Required evidence is still missing, so the contract is not FAIL yet."""


class _Monitor:
    """One contract's progress through the trace."""

    __slots__ = ("contract", "state", "pending", "errors", "reported", "told_error")

    def __init__(self, contract: BoundaryContract) -> None:
        self.contract = contract
        self.state: RuleState | None = contract.rule.start()  # None once the rule crashed
        # Selectors that must match some event. Each is dropped when it did.
        self.pending: list[tuple[str, Selector]] = [("evidence", s) for s in contract.evidence]
        if contract.precondition is not None:
            self.pending.append(("precondition", contract.precondition))
        self.errors: dict[str, tuple[str, str]] = {}  # part that crashed -> summary, stack trace
        self.reported = 0  # violations passed on as alerts
        self.told_error = False

    def wants(self, event_type: str) -> bool:
        """Whether any selector of the contract can match events of this type."""
        selectors = list(self.contract.rule.selectors().values())
        if not selectors:  # a rule kind that does not say what it reads gets everything
            return True
        return any(s.accepts_type(event_type) for s in (*selectors, *(s for _, s in self.pending)))

    def waits_for(self, part: str) -> bool:
        return any(name == part for name, _ in self.pending)

    def crashed(self, part: str, exc: Exception) -> None:
        self.errors[part] = (f"{part} evaluation failed: {type(exc).__name__}: {exc}",
                             "".join(traceback.format_exception(exc)))
        if part == "rule":
            self.state = None

    def look_for_pending(self, event: NormalizedEvent) -> None:
        for entry in list(self.pending):
            part, selector = entry
            try:
                if not selector.matches(event):
                    continue
            except Exception as exc:  # noqa: BLE001 - as for the rule: a broken check is a recorded ERROR
                self.crashed(part, exc)
            self.pending.remove(entry)

    def result(self, end_ns: int | None) -> ContractResult:
        """Order of decisions:

        1. Precondition not observed -> SKIPPED (the contract does not apply).
        2. Rule raises -> ERROR (the verification is broken, not the system).
        3. Required evidence missing -> INCONCLUSIVE, whatever the rule said.
           The rule's own verdict is kept in ``rule_verdict`` for investigation.
        4. Otherwise the rule's verdict stands.
        """
        contract = self.contract
        if self.waits_for("precondition"):
            assert contract.precondition is not None
            return ContractResult(
                contract=contract,
                verdict=Verdict.SKIPPED,
                summary=f"precondition not observed ({contract.precondition.describe()})",
            )
        outcome = None
        if self.state is not None:
            try:
                outcome = self.state.finish(end_ns)
            except Exception as exc:  # noqa: BLE001 - any rule crash must become a recorded ERROR
                self.crashed("rule", exc)
        if outcome is None or self.errors:
            summary, error = next(self.errors[p] for p in ("precondition", "rule", "evidence") if p in self.errors)
            return ContractResult(contract=contract, verdict=Verdict.ERROR, summary=summary, error=error)

        missing = [selector.to_dict() for _, selector in self.pending]
        summary = outcome.summary
        if missing:
            summary = (
                f"required evidence not observed ({len(missing)} selector(s)); "
                f"rule alone would say {outcome.verdict.upper()}: {outcome.summary}"
            )
        return ContractResult(
            contract=contract,
            verdict=Verdict.INCONCLUSIVE if missing else outcome.verdict,
            summary=summary,
            findings=outcome.findings,
            stats=outcome.stats,
            missing_evidence=missing,
            rule_verdict=outcome.verdict,
        )


class StreamEvaluator:
    """Evaluate a contract set in one pass over time-ordered events.

    Only rule states are held, never the trace (docs/streaming.md). With
    ``on_alert``, every violation is passed on as soon as it is certain. That
    includes a deadline that passed, which any later event shows.
    """

    def __init__(
        self, contracts: Iterable[BoundaryContract], on_alert: Callable[[Alert], None] | None = None
    ) -> None:
        self.on_alert = on_alert
        self.failed = False
        """With ``on_alert``: a ``fail_run`` contract is FAIL, whatever comes next."""
        self._monitors = [_Monitor(c) for c in contracts]
        self._routes: dict[str, list[_Monitor]] = {}
        self._last: NormalizedEvent | None = None

    def feed(self, event: NormalizedEvent) -> None:
        last, now = self._last, event.timestamp_ns
        if last is not None and now < last.timestamp_ns:
            # Rules compare neighbours and close deadlines, so unordered input would give
            # wrong answers without any error.
            raise ValueError(
                f"events must be time-ordered (see order_events): {event.event_id} "
                f"at {now} follows {last.event_id} at {last.timestamp_ns}"
            )
        self._last = event
        live = self.on_alert is not None
        route = self._routes.get(event.event_type)
        if route is None:
            # Deadlines pass whatever the event is, so live monitors with one see every event.
            route = self._routes[event.event_type] = [
                m for m in self._monitors
                if m.wants(event.event_type) or (live and m.state is not None and m.state.timed)
            ]
        for m in route:
            if m.pending:
                m.look_for_pending(event)
            if m.state is not None:
                try:
                    if live:
                        m.state.advance(now)
                    m.state.feed(event)
                except Exception as exc:  # noqa: BLE001 - any rule crash must become a recorded ERROR
                    m.crashed("rule", exc)
            if live:
                self._alert(m)

    def _alert(self, m: _Monitor) -> None:
        """Pass on what became certain about one contract since the last call."""
        if self.on_alert is None or not (m.errors or m.state is not None and m.state.found.violations):
            return
        if m.waits_for("precondition"):
            return
        if m.errors:
            if not m.told_error:
                m.told_error = True
                self.on_alert(Alert(m.contract, error=next(iter(m.errors.values()))[0]))
            return
        assert m.state is not None
        found = m.state.found
        if found.violations > m.reported:
            new = [f for f in found.findings if f.kind is FindingKind.VIOLATION][m.reported:]
            m.reported = found.violations
            for finding in new:
                self.on_alert(Alert(m.contract, finding, evidence_pending=bool(m.pending)))
        if not m.pending and m.contract.on_fail is FailurePolicy.FAIL_RUN:
            self.failed = True

    def finish(self) -> list[ContractResult]:
        """The trace is over: one result per contract, in the order given."""
        end_ns = self._last.timestamp_ns if self._last is not None else None
        results = []
        for m in self._monitors:
            result = m.result(end_ns)
            if result.verdict in (Verdict.FAIL, Verdict.ERROR):
                self._alert(m)
            results.append(result)
        return results


def evaluate_contracts(
    contracts: Iterable[BoundaryContract], events: Iterable[NormalizedEvent]
) -> list[ContractResult]:
    """Evaluate contracts over time-ordered events; ``events`` may be any iterator."""
    stream = StreamEvaluator(contracts)
    for event in events:
        stream.feed(event)
    return stream.finish()


def evaluate_contract(contract: BoundaryContract, events: Iterable[NormalizedEvent]) -> ContractResult:
    """Evaluate one contract. ``events`` must already be time-ordered."""
    return evaluate_contracts([contract], events)[0]


def aggregate_verdict(results: Sequence[ContractResult]) -> Verdict:
    """Combine contract verdicts into one run verdict.

    * Any contract ERROR -> ERROR.
    * Any ``fail_run`` contract FAIL -> FAIL.
    * Any ``fail_run`` contract INCONCLUSIVE -> INCONCLUSIVE.
    * No ``fail_run`` contract reached PASS (none defined, or all skipped)
      -> INCONCLUSIVE: nothing was actually verified.
    * Otherwise PASS. ``warn`` contracts never change the verdict.
    """
    if any(r.verdict is Verdict.ERROR for r in results):
        return Verdict.ERROR
    gating = [r for r in results if r.contract.on_fail is FailurePolicy.FAIL_RUN]
    if any(r.verdict is Verdict.FAIL for r in gating):
        return Verdict.FAIL
    if any(r.verdict is Verdict.INCONCLUSIVE for r in gating):
        return Verdict.INCONCLUSIVE
    if not any(r.verdict is Verdict.PASS for r in gating):
        return Verdict.INCONCLUSIVE
    return Verdict.PASS


_SEVERITY_RANK = {Criticality.MINOR: 0, Criticality.MAJOR: 1, Criticality.CRITICAL: 2}


def verdict_at_threshold(
    contracts: Iterable[tuple[str, str, Verdict | str]], threshold: Criticality | str,
) -> Verdict:
    """The run verdict when only FAILs at or above ``threshold`` severity count.

    ``contracts`` holds ``(severity, on_fail, verdict)`` per contract. A
    ``fail_run`` FAIL below the threshold is reported as usual but treated like
    a PASS here; everything else follows ``aggregate_verdict``.
    """
    floor = _SEVERITY_RANK[Criticality(threshold)]
    verdicts = []
    for severity, on_fail, verdict in contracts:
        verdict = Verdict(verdict)
        if verdict is Verdict.FAIL and _SEVERITY_RANK[Criticality(severity)] < floor:
            verdict = Verdict.PASS
        verdicts.append((FailurePolicy(on_fail), verdict))
    if any(v is Verdict.ERROR for _, v in verdicts):
        return Verdict.ERROR
    gating = [v for policy, v in verdicts if policy is FailurePolicy.FAIL_RUN]
    for outcome in (Verdict.FAIL, Verdict.INCONCLUSIVE):
        if outcome in gating:
            return outcome
    return Verdict.PASS if Verdict.PASS in gating else Verdict.INCONCLUSIVE


def warnings(results: Sequence[ContractResult]) -> list[ContractResult]:
    return [
        r
        for r in results
        if r.contract.on_fail is FailurePolicy.WARN and r.verdict in (Verdict.FAIL, Verdict.INCONCLUSIVE)
    ]
