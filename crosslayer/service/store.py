"""The service's data directory: one SQLite database, the run index, and the bundles.

::

    DATA/
    |- service.sqlite          tokens, sessions, audit log, registry, notifications
    |- index-v<N>.sqlite       a RunIndex; rebuilt from the bundles if it is missing
    |- bundles/<digest>/       verified bundles, never modified
    |- staging/                uploads in progress; emptied at start

A connection is opened per use: SQLite serializes writers, and nothing is
shared between request threads.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import sqlite3
from pathlib import Path
from typing import Any, Iterator

from crosslayer.core.errors import ConfigError
from crosslayer.core.results.index import SCHEMA_VERSION as INDEX_VERSION
from crosslayer.core.results.index import RunIndex

SCHEMA_VERSION = 1
DEFAULT_DATA = Path("crosslayer-data")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tokens (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, role INTEGER NOT NULL, team TEXT, hash TEXT NOT NULL,
    created_at TEXT NOT NULL, expires_at TEXT, revoked_at TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    hash TEXT PRIMARY KEY, token_id TEXT NOT NULL REFERENCES tokens (id), csrf TEXT NOT NULL, expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
    object TEXT NOT NULL, result TEXT NOT NULL, prev TEXT NOT NULL, hash TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
CREATE TABLE IF NOT EXISTS bundles (
    digest TEXT PRIMARY KEY, run_id TEXT NOT NULL UNIQUE, team TEXT, uploaded_by TEXT NOT NULL, uploaded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS run_teams (run_id TEXT NOT NULL, team TEXT NOT NULL, PRIMARY KEY (team, run_id));
CREATE TABLE IF NOT EXISTS failing (
    experiment TEXT NOT NULL, contract_id TEXT NOT NULL, owner TEXT NOT NULL, seed TEXT NOT NULL, run_id TEXT NOT NULL,
    PRIMARY KEY (experiment, contract_id, owner, seed)
);
CREATE TABLE IF NOT EXISTS deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, event TEXT NOT NULL, experiment TEXT NOT NULL,
    contract_id TEXT NOT NULL, run_id TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0, due REAL NOT NULL, created REAL NOT NULL, finished_at TEXT, last_error TEXT
);
CREATE INDEX IF NOT EXISTS deliveries_status ON deliveries (status, due);
CREATE TABLE IF NOT EXISTS proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, document TEXT NOT NULL, base_version INTEGER NOT NULL,
    author TEXT NOT NULL, author_token TEXT NOT NULL, created_at TEXT NOT NULL, status TEXT NOT NULL, decided_at TEXT,
    decided_by TEXT, changes TEXT NOT NULL, required TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS approvals (
    proposal_id INTEGER NOT NULL REFERENCES proposals (id), team TEXT NOT NULL, actor TEXT NOT NULL, at TEXT NOT NULL,
    PRIMARY KEY (proposal_id, team)
);
CREATE TABLE IF NOT EXISTS contract_versions (
    name TEXT NOT NULL, version INTEGER NOT NULL, document TEXT NOT NULL, sha256 TEXT NOT NULL,
    proposal_id INTEGER NOT NULL, activated_at TEXT NOT NULL, PRIMARY KEY (name, version)
);
CREATE TRIGGER IF NOT EXISTS versions_no_update BEFORE UPDATE ON contract_versions
BEGIN SELECT RAISE(ABORT, 'contract versions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS versions_no_delete BEFORE DELETE ON contract_versions
BEGIN SELECT RAISE(ABORT, 'contract versions are immutable'); END;
"""


def timestamp(offset: dt.timedelta = dt.timedelta(0)) -> str:
    """UTC now (plus ``offset``) in the bundles' format, which sorts as text."""
    moment = dt.datetime.now(dt.timezone.utc) + offset
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def run_rows(index: RunIndex) -> list[dict[str, Any]]:
    """Every run's identity and verdict, newest first, in one query (``RunIndex.runs`` makes three per run)."""
    columns, rows = index.query("SELECT run_id, experiment, seed, verdict, started_at, event_count FROM runs "
                                "ORDER BY started_at DESC, run_id DESC")
    return [dict(zip(columns, row)) for row in rows]


class Store:
    """The data directory. With ``create=False`` it must already hold a service database."""

    def __init__(self, data: Path, *, create: bool = False) -> None:
        self.data = Path(data)
        self.db_path = self.data / "service.sqlite"
        self.index_path = self.data / f"index-v{INDEX_VERSION}.sqlite"
        self.staging = self.data / "staging"
        if not create and not self.db_path.is_file():
            raise ConfigError("no service data here (create it with `crosslayer token create` or `crosslayer serve`)",
                              location=str(self.data))
        try:
            self.data.mkdir(parents=True, exist_ok=True, mode=0o700)
            for directory in (self.data / "bundles", self.staging):
                directory.mkdir(exist_ok=True)
            with contextlib.closing(sqlite3.connect(self.db_path, timeout=30)) as db:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version not in (0, SCHEMA_VERSION):
                    raise ConfigError(f"service database version {version}, this CrossLayer reads {SCHEMA_VERSION}",
                                      location=str(self.db_path))
                db.execute("PRAGMA journal_mode = WAL")
                db.executescript(_SCHEMA)
                db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        except (OSError, sqlite3.DatabaseError) as exc:
            raise ConfigError(f"unusable data directory: {exc}", location=str(self.data)) from exc

    @contextlib.contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()

    @contextlib.contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """One transaction: everything in the block is committed together, or nothing is."""
        with self.read() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    def bundle_dir(self, digest: str) -> Path:
        # Half the digest: 128 bits name it, and Windows paths stay under 260 characters.
        return self.data / "bundles" / digest[:32]

    def index(self) -> RunIndex:
        return RunIndex(self.index_path)

    def sync_index(self) -> int:
        """Index every stored bundle that the index lacks (a new index format, or a deleted file)."""
        with RunIndex(self.index_path, create=True) as index, self.read() as db:
            known = {row[0] for row in index.query("SELECT run_id FROM runs")[1]}
            missing = [self.bundle_dir(row["digest"]) for row in db.execute("SELECT digest, run_id FROM bundles")
                       if row["run_id"] not in known]
            if missing:
                index.add(missing)
        return len(missing)
