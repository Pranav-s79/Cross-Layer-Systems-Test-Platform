"""Group failing runs that look like the same fault.

Two runs belong together when they started to fail the same way: the contracts
violated first (at the earliest violation time of the run), what each of those
said with numbers, ids and addresses masked, and the top localization. That is
the whole signature: equal means together, anything else means apart, so a
group can be explained in one line and never depends on the order of the runs.

Later failures are left out of the signature on purpose. They are mostly
consequences, and which consequences show up depends on the workload: requiring
the same full set split one injected RTL fault into as many as seven groups
(``docs/triage.md`` has the measurement). They are reported per group instead,
as what every member shares and what only some have.

Only index data is read. Fault labels are used by :func:`score` alone.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import asdict, dataclass
from typing import Any, Sequence

BAD = frozenset({"fail", "error"})
MAX_MESSAGE = 500

_MASKS = (
    # Rules label a finding with its correlation id ("packet=12: ..."), which may be any text.
    (re.compile(r"^([\w.-]+)=(?!=).*?: "), r"\1=#: "),
    (re.compile(r"(?:\b[A-Za-z]:)?(?:[\\/][^\\/\s'\":]+){2,}[\\/]?"), "<path>"),
    (re.compile(r"\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b"), "#"),
    (re.compile(r"\b0[xX][0-9a-fA-F]+\b"), "#"),
    (re.compile(r"\b(?=[a-f]*\d)[0-9a-f]{8,}\b"), "#"),
    # Not digits inside a name (crc8, p99, rs1_val, 5g.registration); a sign and a unit go with their number.
    (re.compile(r"(?:(?<![^\s=:,(\[])-)?(?<![A-Za-z_\d])\d+(?:\.\d+)?(?:[eE][+-]?\d+)?(?: ?(?:ns|us|ms|s))?(?![A-Za-z_\d])"), "#"),
)


def mask(text: str) -> str:
    """The first line of a message with whatever varies between runs of one fault replaced by ``#``."""
    text = text.strip().partition("\n")[0]
    for pattern, replacement in _MASKS:
        text = pattern.sub(replacement, text)
    return text[:MAX_MESSAGE]


@dataclass
class FailureGroup:
    id: str
    """Derived from the signature, so the same fault keeps its id as runs are added."""
    size: int
    new: bool | None
    """First seen on or after the date asked about; None when none was."""
    first_seen_at: str | None
    first_seen_run: str
    first_seen_build: str | None
    last_seen_at: str | None
    last_seen_run: str
    representative: str
    """The newest run with the group's most common set of failing contracts."""
    representative_bundle: str | None
    why: list[str]
    """The signature, one line per part: what every member has in common and no other group has."""
    suspect: str | None
    owner: str | None
    """Owner of the contract violated first (all of them, if several tie)."""
    experiments: dict[str, int]
    shared: list[str]
    """Contracts that fail in every member."""
    varying: dict[str, int]
    """Contracts that fail in only some members, with how many."""
    runs: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


Signature = tuple[str | None, tuple[tuple[str, str], ...], str | None]


def _failing(run: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in run["contracts"] if c["verdict"] in BAD]


def _first(run: dict[str, Any]) -> list[dict[str, Any]]:
    """The contracts violated first; all failing ones if none has a time."""
    failing = _failing(run)
    times = [c["first_violation_ns"] for c in failing if c["first_violation_ns"] is not None]
    return [c for c in failing if c["first_violation_ns"] == min(times)] if times else failing


def signature(run: dict[str, Any]) -> Signature:
    """(adapter, ((contract or stage, masked message), ...), top localization) of a failing run."""
    parts = tuple(sorted((c["contract_id"], c.get("message") or c["verdict"]) for c in _first(run)))
    if not parts:  # it broke before any contract was evaluated
        parts = tuple(("run", e) for e in run.get("errors") or []) or (("run", run["verdict"]),)
    top = (run.get("hypotheses") or [None])[0]
    suspect = None if top is None else top["subsystem"] + (f" ({top['interface']})" if top.get("interface") else "")
    return run.get("adapter"), parts, suspect


def group_failures(runs: Sequence[dict[str, Any]], *, new_since: str | None = None) -> list[FailureGroup]:
    """Failing and erroring runs, grouped by :func:`signature`: new groups first, then the largest.

    ``runs`` are dicts as ``RunIndex.runs()`` returns them, in any order;
    ``new_since`` is a normalized timestamp (``parse_since``).
    """
    grouped: dict[Signature, list[dict[str, Any]]] = {}
    for run in sorted(runs, key=lambda r: (r["started_at"] or "", r["run_id"])):
        if run["verdict"] in BAD:
            grouped.setdefault(signature(run), []).append(run)
    groups = [_group(sig, members, new_since) for sig, members in grouped.items()]
    return sorted(groups, key=lambda g: (not g.new, -g.size, g.id))


def _group(sig: Signature, members: list[dict[str, Any]], new_since: str | None) -> FailureGroup:
    adapter, parts, suspect = sig
    first, last = members[0], members[-1]
    sets = [frozenset(c["contract_id"] for c in _failing(r)) for r in members]
    usual = Counter(sets).most_common(1)[0][0]
    typical = next(r for r, s in zip(reversed(members), reversed(sets)) if s == usual)
    counts = Counter(c for s in sets for c in s)
    owners = sorted({c["owner"] for c in _first(first) if c.get("owner")})
    why = [f"{name} failed first: {message}" if name != "run" else message for name, message in parts]
    if suspect:
        why.append(f"top suspect {suspect}")
    return FailureGroup(
        id="F" + hashlib.sha256(json.dumps(sig).encode("utf-8")).hexdigest()[:8],
        size=len(members), new=None if new_since is None else (first["started_at"] or "") >= new_since,
        first_seen_at=first["started_at"], first_seen_run=first["run_id"], first_seen_build=first.get("build"),
        last_seen_at=last["started_at"], last_seen_run=last["run_id"],
        representative=typical["run_id"], representative_bundle=typical.get("bundle_path"),
        why=why, suspect=suspect, owner=", ".join(owners) or None,
        experiments=dict(sorted(Counter(r["experiment"] for r in members).items())),
        shared=sorted(c for c, n in counts.items() if n == len(members)),
        varying=dict(sorted(((c, n) for c, n in counts.items() if n < len(members)), key=lambda kv: (-kv[1], kv[0]))),
        runs=[r["run_id"] for r in members])


# -- measuring it ------------------------------------------------------------


def _label(run: dict[str, Any]) -> str | None:
    """The labeled fault of a run: what was injected, else the declared ground truth."""
    if run.get("faults"):
        return json.dumps([run["adapter"], [[f["name"], f.get("params")] for f in run["faults"]]], sort_keys=True)
    truth = run.get("ground_truth")
    return json.dumps([run["adapter"], truth["target_subsystem"], truth.get("target_interface")]) if truth else None


def score(runs: Sequence[dict[str, Any]], groups: Sequence[Sequence[str]]) -> dict[str, Any]:
    """How well groups of run ids match labeled faults: purity, and how many groups one fault is split into.

    Purity is the share of labeled runs that carry their group's most common
    label. It is trivially 1 with one group per run, and the split is trivially
    1 with a single group, so neither means anything without the other.
    """
    labels = {r["run_id"]: label for r in runs if (label := _label(r)) is not None}
    tallies = [Counter(labels[run] for run in group if run in labels) for group in groups]
    split = Counter(label for t in tallies for label in t)
    scored = sum(t.total() for t in tallies)
    return {
        "labeled_runs": scored, "faults": len(split), "groups": sum(bool(t) for t in tallies),
        "purity": round(sum(max(t.values()) for t in tallies if t) / scored, 4) if scored else None,
        "mean_groups_per_fault": round(split.total() / len(split), 4) if split else None,
        "max_groups_per_fault": max(split.values(), default=None),
    }


# -- text --------------------------------------------------------------------


def render(groups: Sequence[FailureGroup], *, ungrouped: int = 0) -> str:
    lines: list[str] = []
    for g in groups:
        lines.append(f"{g.id}{' NEW' if g.new else ''}  {g.size} run(s), owner {g.owner or '-'}, suspect {g.suspect or '-'}")
        lines += [f"  why       {line}" for line in g.why]
        build = f" (build {g.first_seen_build})" if g.first_seen_build else ""
        lines.append(f"  seen      {g.first_seen_at or '-'}{build} .. {g.last_seen_at or '-'}")
        if len(g.shared) > 1 or g.varying:
            lines.append(f"  all fail  {', '.join(g.shared) or '-'}")
        if g.varying:
            lines.append("  some fail " + ", ".join(f"{c} ({n}/{g.size})" for c, n in g.varying.items()))
        names = [f"{name} ({n})" for name, n in g.experiments.items()]
        lines.append(f"  in        {', '.join(names[:5])}" + (f" and {len(names) - 5} more" if len(names) > 5 else ""))
        lines.append(f"  example   {g.representative_bundle or g.representative}")
    new = sum(bool(g.new) for g in groups)
    lines.append(f"{sum(g.size for g in groups)} failing run(s) in {len(groups)} group(s)"
                 + (f", {new} new" if any(g.new is not None for g in groups) else "")
                 + (f"; {ungrouped} inconclusive run(s) are not failures and are not grouped" if ungrouped else ""))
    return "\n".join(lines)
