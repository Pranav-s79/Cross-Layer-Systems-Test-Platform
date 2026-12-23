"""Find a small part of a trace that breaks a contract in the same way.

Delta debugging: throw away as much of the trace as possible while the contract
still fails with a violation that has the same evidence. What is left explains
the failure, and makes a contract test that runs in no time.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from crosslayer.core.contracts.evaluator import evaluate_contract
from crosslayer.core.contracts.model import BoundaryContract, FindingKind
from crosslayer.core.errors import ConfigError
from crosslayer.core.telemetry.events import NormalizedEvent
from crosslayer.core.verdict import Verdict

MAX_EVALUATIONS = 2000


@dataclass(frozen=True)
class Shrunk:
    events: list[NormalizedEvent]
    minimal: bool
    """Taking away any one more event would lose the violation. False if the search was cut short."""
    absence: bool
    """The violation names no event: something did not happen. Then a small trace explains little."""


def _violations(contract: BoundaryContract, events: Sequence[NormalizedEvent]) -> list[tuple[str, ...]]:
    result = evaluate_contract(contract, events)
    if result.verdict is not Verdict.FAIL:
        return []
    return [tuple(ref.event_id for ref in f.evidence) for f in result.findings if f.kind is FindingKind.VIOLATION]


def shrink(contract: BoundaryContract, events: Sequence[NormalizedEvent]) -> Shrunk:
    """Keep the contract's first violation, and as little else as possible."""
    found = _violations(contract, events)
    if not found:
        raise ConfigError("does not fail on this trace, so there is nothing to shrink", location=contract.id)
    wanted, left = found[0], MAX_EVALUATIONS

    def fails(part: Sequence[NormalizedEvent]) -> bool:
        nonlocal left
        left -= 1
        return wanted in _violations(contract, part)

    kept = list(events)
    named = [e for e in kept if e.event_id in wanted]
    for guess in (named, [*named, *([kept[-1]] if kept[-1] not in named else [])]):
        if fails(guess):  # often the evidence, or the evidence and the end of the trace, is all there is
            kept = guess
            break
    size = max(1, len(kept) // 2)
    while left > 0:
        start, before = 0, len(kept)
        while start < len(kept) and left > 0:
            part = kept[:start] + kept[start + size:]
            if part and fails(part):
                kept = part
            else:
                start += size
        if size == 1 and len(kept) == before:
            return Shrunk(kept, True, not wanted)
        size = max(1, min(size, len(kept)) // 2)
    return Shrunk(kept, False, not wanted)
