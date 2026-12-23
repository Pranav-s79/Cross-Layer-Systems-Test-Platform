"""A job queue for experiments: leases, scarce resources, budgets, and no double counting.

The queue is one SQLite file in WAL mode, safe for any number of processes on
**one machine** (WAL needs shared memory, so not on a network drive). Every
public method takes and returns plain JSON data and checks its arguments as if
a stranger had sent them, so a network transport can wrap this class as it is.

A job is one suite entry. Its state is one of:

* ``queued``: waiting for a worker, for what it depends on, or for a resource;
* ``leased``: a worker holds it, and its resources, until it finishes or the
  lease runs out;
* ``done``: it ran and its evidence was accepted, whatever the verdict;
* ``failed``: workers reported that they could not run it, ``max_attempts`` times;
* ``dead``: the last of ``max_attempts`` workers vanished while holding it;
* ``blocked``: something it depends on did not meet its expectation;
* ``skipped``: not run, and ``reason`` says why (a budget, or the selection).

A worker that dies stops renewing its lease. When the lease runs out the job is
queued again and its resources are free. If that worker was only slow, its late
result is refused and recorded with the old lease: a job is done exactly once.

Every method first settles what time alone has changed (``_settle``), inside
the same write transaction, so no background process is needed. Time comes from
the queue's clock only; a worker's clock never matters.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

from crosslayer.core.contracts.model import Criticality
from crosslayer.core.contracts.waivers import parse_waivers
from crosslayer.core.errors import ConfigError
from crosslayer.core.orchestrator.merge import attempts_from_row, entry_from_row
from crosslayer.core.orchestrator.shard import Shard
from crosslayer.core.orchestrator.suite import MAX_RETRIES, OTHER_SHARD, Policy, parse_resources
from crosslayer.core.yamlio import YAMLError, load_yaml

SCHEMA_VERSION = 1
STATES = ("queued", "leased", "done", "failed", "dead", "blocked", "skipped")
OPEN_STATES = ("queued", "leased")
MAX_JOBS = 20_000
MAX_CONFIG_BYTES = 1 << 20
MAX_RESULT_BYTES = 1 << 20
MAX_ARCHIVE_BYTES = 64 << 20
MAX_TEXT = 2000
MIN_TTL_S, MAX_TTL_S = 0.5, 3600.0
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_WORKER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,99}$")
_HEX_RE = re.compile(r"^[0-9a-f]{32,64}$")
_JOB_KEYS = {"entry", "config", "config_hash", "timeout_s", "skip_reason"}
_ENTRY_KEYS = {"id", "experiment", "adapter", "seed", "expect", "expect_contracts", "depends_on", "sweep", "resources", "labels"}

_SCHEMA = f"""
CREATE TABLE submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    created REAL NOT NULL,
    priority INTEGER NOT NULL,
    max_attempts INTEGER NOT NULL,
    max_jobs INTEGER,
    max_seconds REAL,
    policy TEXT NOT NULL,
    origin TEXT NOT NULL,
    archive TEXT REFERENCES archives (sha256)
);
CREATE TABLE archives (sha256 TEXT PRIMARY KEY, data BLOB NOT NULL);
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    submission INTEGER NOT NULL REFERENCES submissions (id),
    key TEXT NOT NULL,
    entry TEXT NOT NULL,
    config TEXT,
    config_hash TEXT,
    timeout_s REAL,
    state TEXT NOT NULL CHECK (state IN {STATES}),
    satisfied INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    reason TEXT,
    result TEXT,
    UNIQUE (submission, key)
);
CREATE INDEX jobs_state ON jobs (state);
CREATE TABLE leases (
    token TEXT PRIMARY KEY,
    job INTEGER NOT NULL REFERENCES jobs (id),
    worker TEXT NOT NULL,
    ttl REAL NOT NULL,
    started REAL NOT NULL,
    expires REAL NOT NULL,
    ended REAL,
    outcome TEXT,
    detail TEXT,
    late_at REAL,
    late TEXT
);
CREATE INDEX leases_job ON leases (job);
CREATE TABLE resources (name TEXT PRIMARY KEY, capacity INTEGER NOT NULL);
"""


def _bad(message: str, where: str) -> ConfigError:
    return ConfigError(message, location=where)


def _integer(value: Any, where: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise _bad(f"must be an integer from {low} to {high}, got {value!r}"[:MAX_TEXT], where)
    return value


def _number(value: Any, where: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise _bad(f"must be a number from {low:g} to {high:g}, got {value!r}"[:MAX_TEXT], where)
    return float(value)


def _names(value: Any, where: str) -> list[str]:
    if not isinstance(value, (list, tuple)) or len(value) > 100 or not all(
            isinstance(v, str) and _NAME_RE.match(v) for v in value):
        raise _bad("must be a list of names (lowercase letters, digits, '_' or '-')", where)
    return list(value)


def _keys(value: Any, allowed: set[str], where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise _bad("must be a mapping", where)
    unknown = value.keys() - allowed
    if unknown:
        raise _bad(f"unknown keys {sorted(map(str, unknown))[:5]}", where)
    return value


def _worker_name(value: Any) -> str:
    if not isinstance(value, str) or not _WORKER_RE.match(value):
        raise _bad("must be up to 100 letters, digits, '.', '_', '@' or '-'", "worker")
    return value


def policy_from_dict(raw: Any, where: str = "policy") -> Policy:
    """``{fail_on, retries, waivers}`` as ``Policy``; the reverse of ``policy_to_dict``."""
    doc = _keys(raw, {"fail_on", "retries", "waivers"}, where)
    try:
        fail_on = Criticality(doc["fail_on"]) if doc.get("fail_on") is not None else None
    except ValueError:
        raise _bad(f"must be one of {[c.value for c in Criticality]}", f"{where}.fail_on") from None
    return Policy(fail_on, _integer(doc.get("retries", 0), f"{where}.retries", 0, MAX_RETRIES),
                  parse_waivers({"schema_version": 1, "waivers": doc.get("waivers", [])}, where))


def policy_to_dict(policy: Policy) -> dict[str, Any]:
    return {"fail_on": str(policy.fail_on) if policy.fail_on else None, "retries": policy.retries,
            "waivers": [w.to_dict() for w in policy.waivers]}


class JobQueue:
    """Open a queue file, or make one with ``create=True``."""

    def __init__(self, path: Path, *, create: bool = False, clock: Callable[[], float] = time.time) -> None:
        self.path = Path(path)
        self._clock = clock
        if not create and not self.path.is_file():
            raise _bad("no job queue here (`crosslayer submit SUITE --queue FILE` makes one)", str(self.path))
        if create:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
            self._db.row_factory = sqlite3.Row
            self._db.execute("PRAGMA foreign_keys = ON")
            self._init_schema()
        except sqlite3.DatabaseError as exc:
            raise _bad(f"not a usable job queue: {exc}", str(self.path)) from exc

    def _init_schema(self) -> None:
        if self._db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION:
            return
        if self._db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0:
            for tries_left in reversed(range(100)):  # SQLite does not wait here when another process does the same
                try:
                    self._db.execute("PRAGMA journal_mode = WAL")
                    break
                except sqlite3.OperationalError:
                    if not tries_left:
                        raise
                    time.sleep(0.05)
        with self._transaction():
            version = self._db.execute("PRAGMA user_version").fetchone()[0]
            if version == SCHEMA_VERSION:  # another process made it first
                return
            if version != 0 or self._db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
                raise _bad(f"not a job queue of schema version {SCHEMA_VERSION} (found {version})", str(self.path))
            for statement in _SCHEMA.split(";\n"):
                if statement.strip():
                    self._db.execute(statement)
            self._db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "JobQueue":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @contextmanager
    def _transaction(self) -> Iterator[float]:
        """One write transaction, holding the only write lock from the start; yields the time."""
        try:
            self._db.execute("BEGIN IMMEDIATE")
            yield self._clock()
            self._db.execute("COMMIT")
        except BaseException as exc:
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")
            if isinstance(exc, sqlite3.DatabaseError):  # locked for 30 s, disk full, or damaged
                raise _bad(f"the job queue cannot be used: {exc}", str(self.path)) from exc
            raise

    # -- submitting ----------------------------------------------------

    def submit(self, name: str, jobs: Sequence[Mapping[str, Any]], *, policy: Mapping[str, Any] | None = None,
               origin: Mapping[str, Any] | None = None, budget: Mapping[str, Any] | None = None, priority: int = 0,
               max_attempts: int = 3, archive: str | None = None) -> dict[str, Any]:
        """Queue one suite's entries, in execution order: each job after everything it depends on.

        A job is ``{entry, config, config_hash, timeout_s}`` (see ``submit.py``), or
        ``{entry, skip_reason}`` for an entry that is only listed. ``budget`` is ``{max_jobs,
        max_seconds}``, both optional. ``archive`` is a base64 zip of the files the jobs read.
        """
        if not isinstance(name, str) or not name.strip() or len(name) > 200:
            raise _bad("must be a non-empty string of at most 200 characters", "name")
        limits = _keys(budget or {}, {"max_jobs", "max_seconds"}, "budget")
        max_jobs, max_seconds = limits.get("max_jobs"), limits.get("max_seconds")
        if max_jobs is not None:
            _integer(max_jobs, "budget.max_jobs", 1, MAX_JOBS)
        if max_seconds is not None:
            _number(max_seconds, "budget.max_seconds", 0.001, 1e9)
        _integer(priority, "priority", -1000, 1000)
        _integer(max_attempts, "max_attempts", 1, 20)
        checked_policy = policy_to_dict(policy_from_dict(policy or {}))
        checked_origin = _check_origin(origin or {})
        if not isinstance(jobs, (list, tuple)) or not 1 <= len(jobs) <= MAX_JOBS:
            raise _bad(f"must be a list of 1 to {MAX_JOBS} jobs", "jobs")
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for i, job in enumerate(jobs):
            row = _check_job(job, seen, f"jobs[{i}]", archived=archive is not None)
            seen.add(row["key"])
            rows.append(row)
        blob = _check_archive(archive) if archive is not None else None
        sha = hashlib.sha256(blob).hexdigest() if blob is not None else None
        with self._transaction() as now:
            capacity = self._capacities()
            for i, row in enumerate(rows):
                for resource, amount in json.loads(row["entry"])["resources"].items():
                    if row["state"] == "queued" and amount > capacity.get(resource, amount):
                        raise _bad(f"needs {amount}, but the queue has only {capacity[resource]}",
                                   f"jobs[{i}] ({row['key']}).resources.{resource}")
            if blob is not None:
                self._db.execute("INSERT OR IGNORE INTO archives VALUES (?, ?)", (sha, blob))
            submission = self._db.execute(
                "INSERT INTO submissions (name, created, priority, max_attempts, max_jobs, max_seconds, policy, origin, "
                "archive) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (name.strip(), now, priority, max_attempts, max_jobs, max_seconds, json.dumps(checked_policy),
                 json.dumps(checked_origin), sha)).lastrowid
            self._db.executemany(
                "INSERT INTO jobs (submission, key, entry, config, config_hash, timeout_s, state, satisfied, reason) VALUES "
                f"({submission}, :key, :entry, :config, :config_hash, :timeout_s, :state, :satisfied, :reason)", rows)
        return {"submission": submission, "jobs": sum(r["state"] == "queued" for r in rows)}

    def archive(self, sha256: str) -> str:
        """The base64 zip that a lease's ``archive`` names."""
        if not isinstance(sha256, str) or not _HEX_RE.match(sha256):
            raise _bad("must be a SHA-256 in hex", "archive")
        row = self._db.execute("SELECT data FROM archives WHERE sha256 = ?", (sha256,)).fetchone()
        if row is None:
            raise _bad("no such archive", "archive")
        return base64.b64encode(row["data"]).decode("ascii")

    # -- resources -----------------------------------------------------

    def _capacities(self) -> dict[str, int]:
        return {r["name"]: r["capacity"] for r in self._db.execute("SELECT * FROM resources ORDER BY name")}

    def declare(self, resources: Mapping[str, int]) -> dict[str, int]:
        """Say how many of each named resource the whole queue has. Repeating it is fine; a different number is not."""
        wanted = parse_resources(resources, "resources")
        with self._transaction():
            known = self._capacities()
            for name, capacity in wanted.items():
                if known.get(name, capacity) != capacity:
                    raise _bad(f"this queue has {known[name]}, not {capacity}; change it with "
                               f"`crosslayer jobs --capacity {name}={capacity}`", f"resources.{name}")
                self._db.execute("INSERT OR IGNORE INTO resources VALUES (?, ?)", (name, capacity))
        return {**known, **wanted}

    def set_capacity(self, name: str, capacity: int) -> dict[str, int]:
        """Change a capacity, for example after buying a licence. Running jobs keep what they hold."""
        wanted = parse_resources({name: capacity}, "resources")
        with self._transaction():
            self._db.execute("INSERT OR REPLACE INTO resources VALUES (?, ?)", (name, wanted[name]))
        return self._capacities()

    # -- working -------------------------------------------------------

    def lease(self, worker: str, *, labels: Sequence[str] = (), resources: Sequence[str] = (),
              ttl_s: float = 30.0) -> dict[str, Any]:
        """Give ``worker`` the next job it can run, or none.

        ``labels`` and ``resources`` say what the worker offers and can reach. The
        reply is ``{"job": {...} | None, "pending": n}``: ``pending`` counts the unfinished
        jobs this worker could still be given, so a worker can stop at zero.
        """
        _worker_name(worker)
        offers, reach = set(_names(labels, "labels")), set(_names(resources, "resources"))
        ttl = _number(ttl_s, "ttl_s", MIN_TTL_S, MAX_TTL_S)
        with self._transaction() as now:
            self._settle(now)
            capacity, in_use = self._capacities(), self._in_use()
            met = self._satisfied()
            pending, best = 0, None
            # ponytail: reads every open job per lease, fine for thousands; index labels and resources if it is not.
            for row in self._db.execute(
                    "SELECT j.*, s.priority, s.policy, s.archive FROM jobs j JOIN submissions s ON s.id = j.submission "
                    "WHERE j.state IN ('queued', 'leased') ORDER BY s.priority DESC, j.id"):
                entry = json.loads(row["entry"])
                if not set(entry["labels"]) <= offers or not entry["resources"].keys() <= reach or any(
                        n > capacity.get(r, 0) for r, n in entry["resources"].items()):
                    continue
                pending += 1
                if best is None and row["state"] == "queued" and all(
                        (row["submission"], d) in met for d in entry["depends_on"]) and all(
                        in_use.get(r, 0) + n <= capacity[r] for r, n in entry["resources"].items()):
                    best = (row, entry)
            if best is None:
                return {"job": None, "pending": pending}
            row, entry = best
            token = secrets.token_hex(16)
            self._db.execute("INSERT INTO leases (token, job, worker, ttl, started, expires) VALUES (?, ?, ?, ?, ?, ?)",
                             (token, row["id"], worker, ttl, now, now + ttl))
            self._db.execute("UPDATE jobs SET state = 'leased', attempts = attempts + 1, reason = NULL WHERE id = ?",
                             (row["id"],))
        return {"pending": pending, "job": {
            "token": token, "submission": row["submission"], "attempt": row["attempts"] + 1, "ttl_s": ttl, "entry": entry,
            "config": row["config"], "config_hash": row["config_hash"], "timeout_s": row["timeout_s"],
            "policy": json.loads(row["policy"]), "archive": row["archive"]}}

    def heartbeat(self, token: str) -> dict[str, Any]:
        """Renew a lease for its full length. ``{"alive": False}`` means stop: someone else may have the job."""
        with self._transaction() as now:
            self._settle(now)
            lease = self._lease(token)
            if lease is None or lease["ended"] is not None:
                return {"alive": False}
            self._db.execute("UPDATE leases SET expires = ? WHERE token = ?", (now + lease["ttl"], token))
        return {"alive": True}

    def complete(self, token: str, attempts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        """Report the runs of a leased job, as ``Attempt.to_dict`` writes them. ``accepted`` is False for a late result."""
        where = "attempts"
        try:
            text = json.dumps(list(attempts))
            if len(text) > MAX_RESULT_BYTES or not 1 <= len(attempts) <= 1 + MAX_RETRIES:
                raise _bad(f"must be 1 to {1 + MAX_RETRIES} runs of at most {MAX_RESULT_BYTES} bytes", where)
            parsed = attempts_from_row({"id": "job", "attempts": attempts}, Path())
        except (TypeError, ValueError, KeyError, AttributeError) as exc:
            raise _bad(f"not a list of runs: {type(exc).__name__}: {exc}"[:MAX_TEXT], where) from exc
        with self._transaction() as now:
            lease = self._end(token, now, "done", late=text)
            if lease is not None:
                job = self._db.execute("SELECT entry FROM jobs WHERE id = ?", (lease["job"],)).fetchone()
                met = parsed[-1].matches(entry_from_row(json.loads(job["entry"])))
                self._db.execute("UPDATE jobs SET state = 'done', satisfied = ?, result = ? WHERE id = ?",
                                 (met, text, lease["job"]))
                self._settle(now)
            return {"accepted": lease is not None or self._outcome(token) == "done"}

    def fail(self, token: str, error: str) -> dict[str, Any]:
        """Report that a leased job could not be run. It is queued again until its attempts are used up."""
        if not isinstance(error, str) or not error.strip():
            raise _bad("must be a non-empty string", "error")
        text = error.strip()[:MAX_TEXT]
        with self._transaction() as now:
            lease = self._end(token, now, "failed", detail=text, late=json.dumps({"error": text}))
            if lease is not None:
                self._retry(lease["job"], "failed", f"could not be run: {text}")
                self._settle(now)
            return {"accepted": lease is not None or self._outcome(token) == "failed"}

    def release(self, token: str) -> dict[str, Any]:
        """Hand a job back unfinished, as a worker that is told to stop does. It does not count as an attempt."""
        with self._transaction() as now:
            lease = self._end(token, now, "returned", late=json.dumps({"returned": True}))
            if lease is not None:
                self._db.execute("UPDATE jobs SET state = 'queued', attempts = attempts - 1 WHERE id = ?", (lease["job"],))
            return {"accepted": lease is not None or self._outcome(token) == "returned"}

    # -- reading -------------------------------------------------------

    def status(self, submission: int | None = None) -> dict[str, Any]:
        """Every submission with its job counts, or one of them with its jobs and their leases."""
        with self._transaction() as now:
            self._settle(now)
            in_use = self._in_use()
            doc: dict[str, Any] = {"resources": {n: {"capacity": c, "in_use": in_use.get(n, 0)}
                                                 for n, c in self._capacities().items()}, "submissions": []}
            where = "" if submission is None else "WHERE id = ?"
            params = () if submission is None else (_integer(submission, "submission", 1, 1 << 53),)
            for s in self._db.execute(f"SELECT * FROM submissions {where} ORDER BY id", params).fetchall():
                counts = dict.fromkeys(STATES, 0)
                counts.update(self._db.execute("SELECT state, count(*) FROM jobs WHERE submission = ? GROUP BY state",
                                               (s["id"],)).fetchall())
                row = {"id": s["id"], "name": s["name"], "created": s["created"], "priority": s["priority"],
                       "max_attempts": s["max_attempts"], "budget": {"max_jobs": s["max_jobs"], "max_seconds": s["max_seconds"]},
                       "seconds": round(self._spent(s["id"], now), 3), "counts": counts,
                       "finished": not any(counts[state] for state in OPEN_STATES)}
                if submission is not None:
                    row.update(policy=json.loads(s["policy"]), origin=json.loads(s["origin"]), jobs=self._job_rows(s["id"]))
                doc["submissions"].append(row)
            if submission is not None and not doc["submissions"]:
                raise _bad(f"no submission {submission}", str(self.path))
        return doc

    def _job_rows(self, submission: int) -> list[dict[str, Any]]:
        leases: dict[int, list[dict[str, Any]]] = {}
        for r in self._db.execute("SELECT l.* FROM leases l JOIN jobs j ON j.id = l.job WHERE j.submission = ? "
                                  "ORDER BY l.started, l.rowid", (submission,)):
            row = dict(r)
            leases.setdefault(row.pop("job"), []).append({**row, "late": json.loads(row["late"]) if row["late"] else None})
        return [{"id": r["id"], "state": r["state"], "attempts": r["attempts"], "reason": r["reason"],
                 "entry": json.loads(r["entry"]), "result": json.loads(r["result"]) if r["result"] else None,
                 "leases": leases.get(r["id"], [])}
                for r in self._db.execute("SELECT * FROM jobs WHERE submission = ? ORDER BY id", (submission,))]

    # -- inside a transaction ------------------------------------------

    def _lease(self, token: str) -> sqlite3.Row | None:
        if not isinstance(token, str) or not _HEX_RE.match(token):
            raise _bad("not a lease token", "token")
        row: sqlite3.Row | None = self._db.execute("SELECT * FROM leases WHERE token = ?", (token,)).fetchone()
        return row

    def _outcome(self, token: str) -> str | None:
        """How a lease ended; a report repeated because its reply was lost is not a late one."""
        lease = self._lease(token)
        return lease["outcome"] if lease else None

    def _end(self, token: str, now: float, outcome: str, *, late: str, detail: str | None = None) -> sqlite3.Row | None:
        """Close a live lease and return it. A report for an expired one is only recorded."""
        self._settle(now)
        lease = self._lease(token)
        if lease is None:
            return None
        if lease["ended"] is not None:
            if lease["outcome"] == "expired" and lease["late_at"] is None:
                self._db.execute("UPDATE leases SET late_at = ?, late = ? WHERE token = ?", (now, late, token))
            return None
        self._db.execute("UPDATE leases SET ended = ?, outcome = ?, detail = ? WHERE token = ?", (now, outcome, detail, token))
        return lease

    def _retry(self, job: int, final: str, reason: str) -> None:
        self._db.execute(
            "UPDATE jobs SET reason = ?, state = CASE WHEN attempts < (SELECT max_attempts FROM submissions s "
            "WHERE s.id = submission) THEN 'queued' ELSE ? END WHERE id = ?", (reason, final, job))

    def _in_use(self) -> dict[str, int]:
        used: dict[str, int] = {}
        for row in self._db.execute("SELECT entry FROM jobs WHERE state = 'leased'"):
            for name, amount in json.loads(row["entry"])["resources"].items():
                used[name] = used.get(name, 0) + amount
        return used

    def _satisfied(self) -> set[tuple[int, str]]:
        return {(r["submission"], r["key"]) for r in self._db.execute(
            "SELECT submission, key FROM jobs WHERE satisfied "
            "AND submission IN (SELECT submission FROM jobs WHERE state = 'queued')")}

    def _spent(self, submission: int, now: float) -> float:
        """Seconds that leases of a submission have been held, the running ones included."""
        return float(self._db.execute(
            "SELECT coalesce(sum(coalesce(l.ended, ?) - l.started), 0) FROM leases l JOIN jobs j ON j.id = l.job "
            "WHERE j.submission = ?", (now, submission)).fetchone()[0])

    def _settle(self, now: float) -> None:
        """Apply what follows from the time and the finished jobs: expired leases, spent budgets, blocked jobs."""
        for lease in self._db.execute("SELECT * FROM leases WHERE ended IS NULL AND expires <= ?", (now,)).fetchall():
            self._db.execute("UPDATE leases SET ended = expires, outcome = 'expired' WHERE token = ?", (lease["token"],))
            self._retry(lease["job"], "dead", f"worker {lease['worker']} vanished while running it")
        for s in self._db.execute(
                "SELECT s.id, s.max_jobs, s.max_seconds, (SELECT count(*) FROM jobs WHERE submission = s.id AND attempts > 0) "
                "AS started FROM submissions s WHERE (s.max_jobs IS NOT NULL OR s.max_seconds IS NOT NULL) "
                "AND EXISTS (SELECT 1 FROM jobs WHERE submission = s.id AND state = 'queued')").fetchall():
            if s["max_seconds"] is not None and self._spent(s["id"], now) >= s["max_seconds"]:
                self._db.execute("UPDATE jobs SET state = 'skipped', reason = ? WHERE submission = ? AND state = 'queued'",
                                 (f"budget: {s['max_seconds']:g} seconds used up", s["id"]))
            elif s["max_jobs"] is not None and s["started"] >= s["max_jobs"]:  # started jobs may still be retried
                self._db.execute("UPDATE jobs SET state = 'skipped', reason = ? WHERE submission = ? AND state = 'queued' "
                                 "AND attempts = 0", (f"budget: {s['max_jobs']} jobs started", s["id"]))
        met = {(r["submission"], r["key"]): bool(r["satisfied"]) for r in self._db.execute(
            "SELECT submission, key, satisfied FROM jobs WHERE state NOT IN ('queued', 'leased') "
            "AND submission IN (SELECT submission FROM jobs WHERE state = 'queued')")}
        for r in self._db.execute("SELECT id, submission, key, entry FROM jobs WHERE state = 'queued' ORDER BY id").fetchall():
            blockers = [d for d in json.loads(r["entry"])["depends_on"] if met.get((r["submission"], d)) is False]
            if blockers:  # dependencies come first in id order, so one pass reaches everything downstream
                met[r["submission"], r["key"]] = False
                self._db.execute("UPDATE jobs SET state = 'blocked', reason = ? WHERE id = ?",
                                 (f"blocked by {', '.join(blockers)}"[:MAX_TEXT], r["id"]))


def _check_origin(raw: Any) -> dict[str, Any]:
    """Where a submission comes from, kept for the collected summary: ``{source, only, since_ref, shard, expired}``."""
    doc = dict(_keys(raw, {"source", "only", "since_ref", "shard", "expired"}, "origin"))
    for key in ("source", "since_ref"):
        if doc.get(key) is not None and (not isinstance(doc[key], str) or len(doc[key]) > 4096):
            raise _bad("must be a string", f"origin.{key}")
    if doc.get("only") is not None and (not isinstance(doc["only"], list) or not all(isinstance(x, str) for x in doc["only"])):
        raise _bad("must be a list of strings", "origin.only")
    if doc.get("shard") is not None:
        shard = _keys(doc["shard"], {"index", "count", "inputs", "assignment"}, "origin.shard")
        Shard.parse(f"{shard.get('index')}/{shard.get('count')}")
        for key in ("inputs", "assignment"):
            if not isinstance(shard.get(key), str) or not _HEX_RE.match(shard[key]):
                raise _bad("must be a SHA-256 in hex", f"origin.shard.{key}")
    expired = parse_waivers({"schema_version": 1, "waivers": doc.get("expired") or []}, "origin.expired")
    out = {"source": None, "only": None, "since_ref": None, "shard": None, **doc, "expired": [w.to_dict() for w in expired]}
    if len(json.dumps(out)) > MAX_CONFIG_BYTES:
        raise _bad("too large", "origin")
    return out


def _check_archive(archive: Any) -> bytes:
    try:
        blob = base64.b64decode(archive, validate=True)
    except (binascii.Error, TypeError, ValueError) as exc:
        raise _bad(f"not base64: {exc}", "archive") from None
    if len(blob) > MAX_ARCHIVE_BYTES:
        raise _bad(f"larger than {MAX_ARCHIVE_BYTES >> 20} MiB", "archive")
    return blob


def _check_job(raw: Any, seen: set[str], where: str, *, archived: bool) -> dict[str, Any]:
    job = _keys(raw, _JOB_KEYS, where)
    entry = _keys(job.get("entry"), _ENTRY_KEYS, f"{where}.entry")
    try:
        parsed = entry_from_row(entry)
        texts = [parsed.id, parsed.experiment.name, parsed.experiment.adapter, *parsed.depends_on, *parsed.expect_contracts]
        if not all(isinstance(t, str) and 0 < len(t) <= 500 for t in texts):
            raise ValueError("ids and names must be non-empty strings of at most 500 characters")
        if parsed.sweep is not None and not isinstance(parsed.sweep, str):
            raise ValueError("sweep must be a string")
        text = json.dumps(dict(entry))
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise _bad(f"not a suite entry: {type(exc).__name__}: {exc}"[:MAX_TEXT], f"{where}.entry") from exc
    parse_resources(entry["resources"], f"{where}.entry.resources")
    _names(entry["labels"], f"{where}.entry.labels")
    _integer(entry["seed"], f"{where}.entry.seed", 0, (1 << 63) - 1)
    if parsed.id in seen:
        raise _bad(f"job {parsed.id!r} is listed twice", where)
    late = [d for d in parsed.depends_on if d not in seen]
    if late:
        raise _bad(f"depends on {late[:5]}, which must be listed before it", f"{where}.entry.depends_on")
    row = {"key": parsed.id, "entry": text, "config": None, "config_hash": None, "timeout_s": None, "satisfied": 0,
           "state": "skipped", "reason": job.get("skip_reason")}
    if job.get("skip_reason") is not None:
        if not isinstance(row["reason"], str) or not 0 < len(row["reason"]) <= 200:
            raise _bad("must be a short string", f"{where}.skip_reason")
        return {**row, "satisfied": int(row["reason"] == OTHER_SHARD)}  # assumed met, as in `suite --shard`
    config = job.get("config")
    if not isinstance(config, str) or len(config) > MAX_CONFIG_BYTES:
        raise _bad(f"must be an experiment as YAML text of at most {MAX_CONFIG_BYTES >> 20} MiB", f"{where}.config")
    try:
        doc = load_yaml(config)
    except (YAMLError, ValueError, RecursionError) as exc:
        raise _bad(f"not YAML: {exc}"[:MAX_TEXT], f"{where}.config") from exc
    if not isinstance(doc, Mapping) or (doc.get("name"), doc.get("adapter"), doc.get("seed")) != (
            parsed.experiment.name, parsed.experiment.adapter, parsed.experiment.seed):
        raise _bad("its name, adapter and seed must be the entry's", f"{where}.config")
    base = doc.get("base_dir")
    if not isinstance(base, str) or Path(base).is_absolute() == archived or (archived and ".." in Path(base).parts):
        raise _bad("base_dir must be inside the archive if there is one, and absolute if not", f"{where}.config")
    if not isinstance(job.get("config_hash"), str) or not _HEX_RE.match(job["config_hash"]):
        raise _bad("must be a SHA-256 in hex", f"{where}.config_hash")
    return {**row, "state": "queued", "reason": None, "config": config, "config_hash": job["config_hash"],
            "timeout_s": _number(job.get("timeout_s"), f"{where}.timeout_s", 0.001, 1e7)}
