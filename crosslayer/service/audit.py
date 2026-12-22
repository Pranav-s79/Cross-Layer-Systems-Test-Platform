"""An append-only record of who did what, in which each entry seals the one before.

Every entry stores ``SHA-256(previous hash, its own fields)``. Changing or
removing an entry breaks the chain at that point. Removing the newest entries
leaves a valid shorter chain, so two more things cover that: the database keeps
the highest number ever used, and :func:`verify` accepts a head noted earlier
(``SEQ:HASH``) that must still be in the chain. Only the second withstands
someone who can rewrite the whole database, so note the head somewhere else.

Entries never hold a token, and of a bundle's contents only ids, the experiment's
and owner's names, and the verdict.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from crosslayer.core.errors import ConfigError
from crosslayer.core.telemetry.store import canonical_json
from crosslayer.service.store import timestamp

GENESIS = "0" * 64
_FIELDS = ("seq", "at", "actor", "action", "object", "result")
_HEAD = re.compile(r"^(\d{1,18}):([0-9a-f]{64})$")


def _seal(prev: str, row: Any) -> str:
    return hashlib.sha256(canonical_json([prev, *(row[f] for f in _FIELDS)]).encode("utf-8")).hexdigest()


def append(db: sqlite3.Connection, actor: str, action: str, obj: str, result: str = "ok") -> None:
    """Add one entry inside the caller's write transaction, so an action and its record commit together."""
    last = db.execute("SELECT hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
    used = db.execute("SELECT seq FROM sqlite_sequence WHERE name = 'audit'").fetchone()
    prev = last["hash"] if last else GENESIS
    row = {"seq": (used["seq"] if used else 0) + 1, "at": timestamp(), "actor": actor, "action": action,
           "object": obj[:300], "result": result[:300]}
    db.execute("INSERT INTO audit (seq, at, actor, action, object, result, prev, hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
               (*row.values(), prev, _seal(prev, row)))


def entries(db: sqlite3.Connection, *, before: int | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """Newest first; ``before`` pages back from an entry number."""
    return [dict(r) for r in db.execute("SELECT * FROM audit WHERE seq < ? ORDER BY seq DESC LIMIT ?",
                                        (before if before is not None else 2**62, limit))]


@dataclass
class AuditReport:
    entries: int = 0
    head: str = f"0:{GENESIS}"
    problems: list[str] = field(default_factory=list)


def verify(db: sqlite3.Connection, expect: str | None = None) -> AuditReport:
    """Recompute the chain. ``expect`` is a head (``SEQ:HASH``) noted from an earlier run or page."""
    wanted = None
    if expect is not None:
        match = _HEAD.match(expect)
        if match is None:
            raise ConfigError(f"expected SEQ:HASH as printed by `crosslayer audit verify`, got {expect!r}")
        wanted = (int(match[1]), match[2])
    report = AuditReport()
    seq, prev = 0, GENESIS
    found = wanted == (0, GENESIS)
    for row in db.execute("SELECT * FROM audit ORDER BY seq"):
        if row["seq"] != seq + 1:
            report.problems.append(f"missing: entries {seq + 1} to {row['seq'] - 1}")
        if row["prev"] != prev:
            report.problems.append(f"broken link: entry {row['seq']} does not follow the entry before it")
        if row["hash"] != _seal(row["prev"], row):
            report.problems.append(f"changed: entry {row['seq']} does not match its hash")
        seq, prev = row["seq"], row["hash"]
        found = found or wanted == (seq, prev)
        report.entries += 1
    used = db.execute("SELECT seq FROM sqlite_sequence WHERE name = 'audit'").fetchone()
    if (used["seq"] if used else 0) != seq:
        report.problems.append(f"missing: the newest entries, {seq + 1} to {used['seq'] if used else '?'}")
    if wanted is not None and not found:
        report.problems.append(f"missing: entry {wanted[0]} with the expected hash is not in the log")
    report.head = f"{seq}:{prev}"
    return report
