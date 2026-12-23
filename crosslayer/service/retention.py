"""Delete old runs from the service's data directory, and say so in the audit log.

Kept whatever their age: the newest runs of every experiment and seed, every run
in which something that still fails started to fail, and runs with a notification
that was not delivered yet. The audit log itself is never shortened: its hash
chain is what makes a removed entry show.
"""

from __future__ import annotations

import datetime as dt
import shutil
from collections import Counter
from typing import Any

from crosslayer.service import audit
from crosslayer.service.store import Store, run_rows, timestamp


def expired(store: Store, *, days: int, keep_last: int) -> list[dict[str, Any]]:
    """The runs that may go, oldest first."""
    cutoff = timestamp(-dt.timedelta(days=days))
    with store.read() as db:
        wanted = {row[0] for row in db.execute("SELECT run_id FROM failing UNION SELECT run_id FROM deliveries WHERE status = 'pending'")}
        digests = {row["run_id"]: row["digest"] for row in db.execute("SELECT run_id, digest FROM bundles")}
    with store.index() as index:
        rows = run_rows(index)
    seen: Counter[tuple[str, Any]] = Counter()
    found = []
    for row in rows:  # newest first
        key = (row["experiment"], row["seed"])
        seen[key] += 1
        if seen[key] > keep_last and row["started_at"] < cutoff and row["run_id"] not in wanted and row["run_id"] in digests:
            found.append({**row, "digest": digests[row["run_id"]]})
    return found[::-1]


def remove(store: Store, run: dict[str, Any], *, actor: str, days: int) -> None:
    """Safe to interrupt: until the record is gone, the index is rebuilt from it; after that only an unused directory is left."""
    with store.index() as index:
        index.forget([run["run_id"]])
    with store.write() as db:
        db.execute("DELETE FROM bundles WHERE run_id = ?", (run["run_id"],))
        db.execute("DELETE FROM run_teams WHERE run_id = ?", (run["run_id"],))
        audit.append(db, actor, "bundle.delete", f"run {run['run_id']} sha256:{run['digest']}", f"retention: older than {days} days")
    folder = store.bundle_dir(run["digest"])
    for path in folder.rglob("*"):
        if path.is_file():
            path.chmod(0o600)  # stored read-only, which Windows refuses to delete
    shutil.rmtree(folder)
