"""Which contracts had anything to check in a bundle.

A ``response`` rule whose trigger matches nothing is unused even if its response
selectors match. A ``count`` rule that allows zero is meant to match nothing: it
is used once its ``evidence`` shows that such an event would have been seen. If
it names no evidence, it would also pass on an empty log, so it is unused.

Generic: it applies each contract's rule selectors (``Rule.selectors()``: the
trigger, scope, or watched event types) to a bundle's normalized events and
counts the matches.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from crosslayer.core.contracts.model import BoundaryContract
from crosslayer.core.contracts.rules import CountRule
from crosslayer.core.telemetry.events import NormalizedEvent


@dataclass(frozen=True)
class ContractUsage:
    contract: BoundaryContract
    selected: dict[str, int]
    """Events matched by each named rule selector (``select``, ``trigger``, ``response[0]``...)."""
    absence_shown: bool = False
    """The rule allows zero matches and its evidence, which is present, shows that they could have been seen."""

    @property
    def total(self) -> int:
        return sum(self.selected.values())

    @property
    def unused(self) -> bool:
        """True when the rule has selectors and nothing drove it: no selector matched, or its ``trigger`` did not."""
        return bool(self.selected) and not self.absence_shown and (self.total == 0 or self.selected.get("trigger") == 0)


def contract_usage(contracts: Sequence[BoundaryContract], events: Sequence[NormalizedEvent]) -> list[ContractUsage]:
    """Per-contract selector match counts, in the order the contracts were given."""
    out = []
    for contract in contracts:
        selected = {name: sum(1 for e in events if selector.matches(e)) for name, selector in contract.rule.selectors().items()}
        absent = isinstance(contract.rule, CountRule) and not contract.rule.minimum and bool(contract.evidence)
        out.append(ContractUsage(contract, selected, absent and all(any(s.matches(e) for e in events) for s in contract.evidence)))
    return out
