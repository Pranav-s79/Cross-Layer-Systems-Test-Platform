"""Which contracts see any events: a contract whose selectors match nothing passes vacuously.

A ``response`` rule whose trigger matches nothing is vacuous even if its response
selectors match, so a zero trigger counts as unused.

Generic: it applies each contract's rule selectors (``Rule.selectors()``: the
trigger, scope, or watched event types) to a bundle's normalized events and
counts the matches. The precondition and evidence selectors are not counted;
they gate the verdict but do not say whether the rule had anything to check.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from crosslayer.core.contracts.model import BoundaryContract
from crosslayer.core.telemetry.events import NormalizedEvent


@dataclass(frozen=True)
class ContractUsage:
    contract: BoundaryContract
    selected: dict[str, int]
    """Events matched by each named rule selector (``select``, ``trigger``, ``response[0]``...)."""

    @property
    def total(self) -> int:
        return sum(self.selected.values())

    @property
    def unused(self) -> bool:
        """True when the rule has selectors and nothing drove it: no selector matched, or its ``trigger`` did not."""
        return bool(self.selected) and (self.total == 0 or self.selected.get("trigger") == 0)


def contract_usage(contracts: Sequence[BoundaryContract], events: Sequence[NormalizedEvent]) -> list[ContractUsage]:
    """Per-contract selector match counts, in the order the contracts were given."""
    out = []
    for contract in contracts:
        selected = {name: sum(1 for e in events if selector.matches(e)) for name, selector in contract.rule.selectors().items()}
        out.append(ContractUsage(contract, selected))
    return out
