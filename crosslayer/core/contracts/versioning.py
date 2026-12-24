"""Contract versioning: what changed between two sets of contracts, per owner.

A contract's ``version`` must increase whenever what it *checks* changes:
its rule, boundary, precondition, evidence, severity, or failure policy.
Wording (title, description, tags) and ownership may change freely. This
keeps verdict histories honest: a contract that started failing because it
was tightened can be told apart from a system that regressed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from crosslayer.core.contracts.model import BoundaryContract
from crosslayer.core.telemetry.store import canonical_json

SEMANTIC_FIELDS = ("source", "destination", "rule", "precondition", "evidence", "severity", "on_fail")
METADATA_FIELDS = ("title", "description", "tags")
_DEFAULTS: dict[str, Any] = {"severity": "major", "on_fail": "fail_run", "precondition": None,
                             "evidence": [], "description": "", "tags": []}


def _normalized(contract: BoundaryContract, name: str) -> str:
    """Field value with defaults applied, so `severity: major` == omitted."""
    value = contract.definition.get(name, _DEFAULTS.get(name))
    if name == "evidence" and isinstance(value, dict):
        value = [value]  # a single selector is shorthand for a one-item list
    if name == "description" and value is None:
        value = ""
    return canonical_json(value)


def changed_fields(old: BoundaryContract, new: BoundaryContract, names: Iterable[str]) -> list[str]:
    return [n for n in names if _normalized(old, n) != _normalized(new, n)]


@dataclass
class ContractChange:
    contract_id: str
    owner: str
    kind: str
    """``added``, ``removed``, ``changed`` (semantic), ``metadata``, or ``version``."""
    old_version: int | None = None
    new_version: int | None = None
    fields: list[str] = field(default_factory=list)
    previous_owner: str | None = None
    problem: str | None = None
    loosened: list[str] = field(default_factory=list)
    """Why the new contract checks less than the old one (see ``loosenings``)."""

    def describe(self) -> str:
        if self.kind == "added":
            text = f"added (v{self.new_version})"
        elif self.kind == "removed":
            text = f"removed (was v{self.old_version})"
        elif self.kind == "version":
            text = f"version v{self.old_version} -> v{self.new_version} with no semantic change"
        else:
            text = f"{self.kind}: {', '.join(self.fields)} (v{self.old_version} -> v{self.new_version})"
        if self.loosened and self.kind != "removed":
            text += f"; loosened: {'; '.join(self.loosened)}"
        if self.previous_owner:
            text += f"; owner {self.previous_owner} -> {self.owner}"
        return text


_SEVERITY_RANK = {"minor": 0, "major": 1, "critical": 2}
_UPPER_OPS = ("<", "<=")
_LOWER_OPS = (">", ">=")


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _bound_change(old: Any, new: Any, *, upper: bool) -> bool:
    """True when a bound moved so that more values are accepted.

    A removed bound always loosens; otherwise ``upper`` bounds (a maximum, a
    deadline) loosen when raised and lower bounds (a minimum) when lowered.
    """
    o, n = _number(old), _number(new)
    if o is not None and new is None:
        return True  # a removed bound accepts everything
    if o is None or n is None:
        return False
    return n > o if upper else n < o


def loosenings(old: BoundaryContract, new: BoundaryContract) -> list[str]:
    """Ways ``new`` accepts runs that ``old`` rejected (or checks them less strictly).

    Only changes that are unambiguous are reported: lowered severity, ``on_fail``
    relaxed to ``warn``, a widened ``threshold`` limit, a longer or removed
    ``within_ms``, a wider ``count`` range, and a ``when`` or ``precondition``
    clause added. Rules of a different kind are not compared.
    """
    reasons: list[str] = []
    o_def, n_def = old.definition, new.definition
    o_sev, n_sev = str(o_def.get("severity", "major")), str(n_def.get("severity", "major"))
    if _SEVERITY_RANK.get(n_sev, 1) < _SEVERITY_RANK.get(o_sev, 1):
        reasons.append(f"severity lowered from {o_sev} to {n_sev}")
    if o_def.get("on_fail", "fail_run") == "fail_run" and n_def.get("on_fail", "fail_run") == "warn":
        reasons.append("on_fail relaxed from fail_run to warn")
    if o_def.get("precondition") is None and n_def.get("precondition") is not None:
        reasons.append("precondition added (the contract is skipped when it does not match)")

    o_rule, n_rule = o_def.get("rule"), n_def.get("rule")
    if not (isinstance(o_rule, dict) and isinstance(n_rule, dict)) or o_rule.get("kind") != n_rule.get("kind"):
        return reasons
    kind = o_rule["kind"]
    if kind == "threshold":
        ov, nv = o_rule.get("value"), n_rule.get("value")
        if o_rule.get("op") == n_rule.get("op") and o_rule.get("aggregate") == n_rule.get("aggregate"):
            op = o_rule.get("op")
            if (op in _UPPER_OPS and _bound_change(ov, nv, upper=True)) or (
                    op in _LOWER_OPS and _bound_change(ov, nv, upper=False)):
                reasons.append(f"threshold {o_rule.get('aggregate')} {op} widened from {ov} to {nv}")
    elif kind == "response":
        if _bound_change(o_rule.get("within_ms"), n_rule.get("within_ms"), upper=True):
            reasons.append(f"within_ms widened from {o_rule.get('within_ms')} to {n_rule.get('within_ms', 'unbounded')}")
    elif kind == "count":
        if _bound_change(o_rule.get("min"), n_rule.get("min"), upper=False):
            reasons.append(f"count min lowered from {o_rule.get('min')} to {n_rule.get('min')}")
        if _bound_change(o_rule.get("max"), n_rule.get("max"), upper=True):
            reasons.append(f"count max widened from {o_rule.get('max')} to {n_rule.get('max', 'unbounded')}")
    elif kind == "successive":
        if o_rule.get("when") is None and n_rule.get("when") is not None:
            reasons.append("when clause added (the relation is only checked for matching pairs)")
    return reasons


def diff_contracts(old: Iterable[BoundaryContract], new: Iterable[BoundaryContract]) -> list[ContractChange]:
    before = {c.id: c for c in old}
    after = {c.id: c for c in new}
    changes: list[ContractChange] = []

    for cid in sorted(before.keys() | after.keys()):
        o, n = before.get(cid), after.get(cid)
        if o is None:
            if n is not None:
                changes.append(ContractChange(cid, n.owner, "added", new_version=n.version))
            continue
        if n is None:
            changes.append(ContractChange(cid, o.owner, "removed", old_version=o.version,
                                          loosened=["contract removed"]))
            continue

        semantic = changed_fields(o, n, SEMANTIC_FIELDS)
        metadata = changed_fields(o, n, METADATA_FIELDS)
        owner_moved = o.owner if o.owner != n.owner else None
        change = ContractChange(cid, n.owner, "", o.version, n.version, previous_owner=owner_moved,
                                loosened=loosenings(o, n))

        if n.version < o.version:
            change.problem = f"version went backwards (v{o.version} -> v{n.version})"
        if semantic:
            change.kind, change.fields = "changed", semantic
            if n.version <= o.version and change.problem is None:
                change.problem = f"{', '.join(semantic)} changed without a version bump (still v{n.version})"
        elif metadata or owner_moved:
            change.kind, change.fields = "metadata", metadata + (["owner"] if owner_moved else [])
        elif n.version != o.version:
            change.kind = "version"
        else:
            continue
        changes.append(change)
    return changes


def render_changelog(changes: list[ContractChange]) -> str:
    """Markdown changelog grouped by (current) owner."""
    if not changes:
        return "No contract changes.\n"
    by_owner: dict[str, list[ContractChange]] = {}
    for c in changes:
        by_owner.setdefault(c.owner, []).append(c)
    lines = ["# Contract changes\n"]
    for owner in sorted(by_owner):
        lines.append(f"## {owner}\n")
        for c in by_owner[owner]:
            flag = f" **PROBLEM: {c.problem}**" if c.problem else ""
            lines.append(f"- `{c.contract_id}`: {c.describe()}{flag}")
        lines.append("")
    return "\n".join(lines)
