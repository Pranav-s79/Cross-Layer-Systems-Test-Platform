"""A SQLite index over run bundles.

Bundles stay the source of truth; the index copies what is needed to answer
questions across runs without walking directories: one row per run, one per
contract result, one per number a contract measured, and one per top
localization hypothesis. Rows are read from ``manifest.json``,
``versions.json``, ``contracts.json``, ``timings.json`` and
``localization.json`` as the run wrote them. Nothing here reads fault
labels to decide anything; labels and ground truth are stored as recorded.

Runs are keyed by ``run_id``. Adding a bundle whose run id is already indexed
changes nothing. ``PRAGMA user_version`` holds the schema version. Opening an
older database upgrades it in place, in one transaction, and fills the new
columns from the bundles that still exist; a newer one is refused.
"""

from __future__ import annotations

import contextlib
import csv
import datetime as dt
import json
import math
import sqlite3
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

from crosslayer.core.artifacts.bundle import MANIFEST, load_json, load_manifest, verify_bundle
from crosslayer.core.errors import ConfigError
from crosslayer.core.results.kpi import contract_kpis
from crosslayer.core.results.triage import mask

DEFAULT_DB = Path("runs") / "index.sqlite"
SCHEMA_VERSION = 2
TOP_HYPOTHESES = 3

# Added in version 2. A fresh database runs this too, so both end up with the same columns in the same order.
_V2 = """
ALTER TABLE runs ADD COLUMN build TEXT;
ALTER TABLE runs ADD COLUMN errors TEXT;
ALTER TABLE contract_results ADD COLUMN message TEXT;
CREATE TABLE kpis (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    contract_id TEXT NOT NULL,
    kpi TEXT NOT NULL,
    value REAL NOT NULL,
    unit TEXT NOT NULL,
    better TEXT,
    bound REAL,
    PRIMARY KEY (run_id, contract_id, kpi)
);
CREATE INDEX kpis_id ON kpis (contract_id, kpi)
"""

_V1 = """
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY,
    bundle_path TEXT NOT NULL,
    experiment TEXT NOT NULL,
    adapter TEXT,
    mode TEXT,
    config_hash TEXT NOT NULL,
    seed INTEGER,
    verdict TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    event_count INTEGER,
    fingerprint TEXT,
    localization_status TEXT,
    faults TEXT NOT NULL,
    ground_truth TEXT,
    timings TEXT
);
CREATE INDEX runs_experiment ON runs (experiment, started_at);
CREATE TABLE contract_results (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    contract_id TEXT NOT NULL,
    version INTEGER,
    owner TEXT,
    severity TEXT,
    verdict TEXT NOT NULL,
    first_violation_ns INTEGER,
    summary TEXT,
    PRIMARY KEY (run_id, contract_id)
);
CREATE INDEX contract_results_id ON contract_results (contract_id);
CREATE TABLE hypotheses (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    rank INTEGER NOT NULL,
    subsystem TEXT NOT NULL,
    interface TEXT,
    probability REAL,
    PRIMARY KEY (run_id, rank)
)
"""


# Tables written by ``export_csv``, with the order that makes the files stable.
EXPORT_TABLES = {
    "runs": "started_at, run_id",
    "contract_results": "run_id, contract_id",
    "hypotheses": "run_id, rank",
    "kpis": "run_id, contract_id, kpi",
}


@dataclass(frozen=True)
class PruneOutcome:
    run_id: str
    bundle_path: str
    experiment: str
    seed: int | None
    started_at: str | None


@dataclass(frozen=True)
class VerifyOutcome:
    """One indexed run's bundle check: ``status`` is ``ok``, ``missing``, ``tampered`` or ``unreadable``."""

    run_id: str
    bundle_path: str
    experiment: str
    status: str
    problems: list[str]


@dataclass(frozen=True)
class AddOutcome:
    bundle: Path
    run_id: str
    added: bool


@dataclass(frozen=True)
class ImportReport:
    """Outcome of :meth:`RunIndex.import_suite`: counts and the bundles that could not be indexed."""

    added: list[AddOutcome]
    skipped: list[AddOutcome]
    unreadable: list[tuple[Path, str]]


def parse_since(text: str) -> str:
    """Normalize ``YYYY-MM-DD`` or an ISO date-time (UTC if no zone) to the bundles' timestamp format."""
    try:
        moment = dt.datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        raise ConfigError(f"--since {text!r}: expected YYYY-MM-DD or an ISO date-time such as 2026-11-01T12:00") from None
    if moment.tzinfo is not None:
        moment = moment.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def find_bundles(path: Path) -> list[Path]:
    """The bundle at ``path``, or every bundle under it (follow-up runs of a diagnosis excluded)."""
    if not path.exists():
        raise ConfigError("no such file or directory", location=str(path))
    if (path / MANIFEST).is_file():
        return [path]
    if not path.is_dir():
        raise ConfigError(f"not a run bundle or a directory of bundles (no {MANIFEST})", location=str(path))
    from crosslayer.core.diagnosis.planner import in_diagnosis

    # Follow-up runs belong to their diagnosis, not to the experiment history.
    return sorted(m.parent for m in path.rglob(MANIFEST) if not in_diagnosis(m.parent))


def _strip_sql_comments(sql: str) -> str:
    """Drop leading whitespace and ``--`` / ``/* */`` comments so the first keyword can be read."""
    text = sql.lstrip()
    while True:
        if text.startswith("--"):
            text = text.partition("\n")[2].lstrip()
        elif text.startswith("/*"):
            end = text.find("*/")
            text = "" if end < 0 else text[end + 2:].lstrip()
        else:
            return text


def _single_select(sql: str) -> str:
    text = _strip_sql_comments(sql)
    keyword = text.split(None, 1)[0].upper() if text else ""
    if keyword not in ("SELECT", "WITH"):
        shown = keyword.lower() or "an empty statement"
        raise ConfigError(f"--sql accepts a single SELECT or WITH statement, not {shown}", location="query")
    return text.rstrip().rstrip(";")


_READ_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}


def _read_only(action: int, *_: object) -> int:
    return sqlite3.SQLITE_OK if action in _READ_ACTIONS else sqlite3.SQLITE_DENY


def _json(value: Any) -> str | None:
    return None if value is None else json.dumps(value, sort_keys=True)


def _optional(bundle: Path, name: str) -> Any:
    try:
        return load_json(bundle, name) if (bundle / name).is_file() else None
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"unreadable {name}: {exc}", location=str(bundle / name)) from exc


def _failure_message(result: dict[str, Any]) -> str | None:
    """What a failing contract said first, masked so runs with the same fault say the same."""
    if result["verdict"] == "error":
        return mask(str(result.get("error") or result.get("summary") or ""))
    if result["verdict"] != "fail":
        return None
    found = [f for f in result.get("findings") or [] if f.get("kind") == "violation"]
    if not found:
        return mask(str(result.get("summary") or ""))
    return mask(min(found, key=lambda f: math.inf if f.get("timestamp_ns") is None else f["timestamp_ns"])["message"])


def _require(manifest: dict[str, Any], key: str, bundle: Path) -> Any:
    if manifest.get(key) in (None, ""):
        raise ConfigError(f"manifest has no {key!r}", location=str(bundle / MANIFEST))
    return manifest[key]


class RunIndex:
    """Open (and with ``create=True``, make) an index database."""

    def __init__(self, path: Path, *, create: bool = False) -> None:
        self.path = Path(path)
        if not create and not self.path.is_file():
            raise ConfigError("no run index (create one with `crosslayer index add PATH...`)", location=str(self.path))
        if create:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._db = sqlite3.connect(self.path)
            self._db.row_factory = sqlite3.Row
            self._init_schema()
        except sqlite3.DatabaseError as exc:
            raise ConfigError(f"not a usable index database: {exc}", location=str(self.path)) from exc

    def _version(self) -> int:
        return self._db.execute("PRAGMA user_version").fetchone()[0]

    def _init_schema(self) -> None:
        if self._version() == SCHEMA_VERSION:
            return
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")  # another process may be doing the same: look again once it is done
            version = self._version()
            if version == SCHEMA_VERSION:
                return
            empty = self._db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0
            if version != 1 and not (version == 0 and empty):
                raise ConfigError(f"index schema version {version}, this CrossLayer reads version {SCHEMA_VERSION}; "
                                  "index the bundles into a new file", location=str(self.path))
            for statement in ((_V1 + ";" if empty else "") + _V2).split(";"):
                self._db.execute(statement)
            if not empty:
                self._backfill()
            self._db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def _backfill(self) -> None:
        """Fill the version 2 columns of version 1 rows from their bundles.

        A run whose bundle is gone, unreadable or now another run keeps its row, with no build and no KPIs.
        """
        for run_id, path in self._db.execute("SELECT run_id, bundle_path FROM runs").fetchall():
            try:
                record = self._read(Path(path))
            except (ConfigError, OSError, ValueError, TypeError, AttributeError):
                continue
            if record["run"]["run_id"] != run_id:
                continue
            self._db.execute("UPDATE runs SET build = ?, errors = ? WHERE run_id = ?",
                             (record["run"]["build"], record["run"]["errors"], run_id))
            self._db.executemany("UPDATE contract_results SET message = ? WHERE run_id = ? AND contract_id = ?",
                                 [(row[-1], run_id, row[0]) for row in record["results"]])
            self._insert_kpis(run_id, record["kpis"])

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "RunIndex":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- writing -------------------------------------------------------

    def add(self, paths: Iterable[Path]) -> list[AddOutcome]:
        """Index every bundle at or under ``paths``. All bundles are read before any row is written."""
        bundles: list[Path] = []
        for path in paths:
            found = find_bundles(Path(path))
            if not found:
                raise ConfigError(f"no run bundles found (looked for {MANIFEST})", location=str(path))
            bundles.extend(found)
        records = [self._read(bundle) for bundle in dict.fromkeys(b.resolve() for b in bundles)]
        outcomes: list[AddOutcome] = []
        seen: set[str] = set()
        with self._db:
            for record in records:
                run_id = record["run"]["run_id"]
                exists = run_id in seen or self._db.execute(
                    "SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone() is not None
                if not exists:
                    self._insert(record)
                seen.add(run_id)
                outcomes.append(AddOutcome(record["bundle"], run_id, added=not exists))
        return outcomes

    def import_suite(self, directory: Path) -> ImportReport:
        """Index every bundle under a suite output directory, one bundle at a time.

        Unlike :meth:`add`, a bundle that fails :func:`verify_bundle` (tampered or incomplete) or cannot be read
        is reported in ``unreadable`` and the rest are still indexed. Bundles whose run id is already indexed
        are ``skipped``. Raises ``ConfigError`` if ``directory`` is missing, not a directory, or has no bundle.
        """
        directory = Path(directory)
        if directory.exists() and not directory.is_dir():
            raise ConfigError("not a directory (import-suite takes a suite output directory)", location=str(directory))
        bundles = find_bundles(directory)
        if not bundles:
            raise ConfigError(f"no run bundles found (looked for {MANIFEST})", location=str(directory))
        added: list[AddOutcome] = []
        skipped: list[AddOutcome] = []
        unreadable: list[tuple[Path, str]] = []
        with self._db:
            for bundle in dict.fromkeys(b.resolve() for b in bundles):
                try:
                    problems = verify_bundle(bundle)
                    if problems:
                        raise ConfigError("bundle failed verification: " + "; ".join(problems[:3])
                                          + (f" (+{len(problems) - 3} more)" if len(problems) > 3 else ""))
                    record = self._read(bundle)
                except (ConfigError, OSError, ValueError) as exc:
                    unreadable.append((bundle, str(exc)))
                    continue
                run_id = record["run"]["run_id"]
                if self._db.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone() is not None:
                    skipped.append(AddOutcome(bundle, run_id, added=False))
                else:
                    self._insert(record)
                    added.append(AddOutcome(bundle, run_id, added=True))
        return ImportReport(added, skipped, unreadable)

    def prune(self, *, keep_last: int, experiment: str | None = None, dry_run: bool = False) -> tuple[list[PruneOutcome], int]:
        """Delete all but the newest ``keep_last`` runs of each experiment and seed.

        Newest means latest ``started_at`` (ties broken by run id, as in :meth:`runs`). Rows of the run, its
        contract results and its hypotheses go together, in one transaction; bundles on disk are never touched.
        Returns the pruned runs and how many runs were kept. With ``dry_run`` nothing is deleted.
        """
        if keep_last < 1:
            raise ConfigError(f"--keep-last {keep_last}: must be at least 1")
        runs = self.runs(experiment=experiment)
        if not runs:
            raise ConfigError("no runs in the index" + (f" for experiment {experiment!r}" if experiment else ""),
                              location=str(self.path))
        seen: dict[tuple[str, int | None], int] = {}
        doomed: list[PruneOutcome] = []
        for run in runs:  # newest first
            key = (run["experiment"], run["seed"])
            seen[key] = seen.get(key, 0) + 1
            if seen[key] > keep_last:
                doomed.append(PruneOutcome(run["run_id"], run["bundle_path"], run["experiment"], run["seed"],
                                           run["started_at"]))
        if not dry_run:
            with self._db:
                self._forget([d.run_id for d in doomed])
        return doomed, len(runs) - len(doomed)

    def verify(self, *, forget: bool = False) -> list[VerifyOutcome]:
        """Check that each indexed run's bundle still exists and matches its manifest hashes.

        Statuses: ``missing`` (no manifest at ``bundle_path``), ``tampered`` (:func:`verify_bundle` reports
        problems), ``unreadable`` (the manifest cannot be read), ``ok``. With ``forget`` the runs that are not
        ``ok`` are deleted from the index (rows of the run, its contract results and hypotheses, in one
        transaction); bundles on disk are never touched. An empty index returns an empty list.
        """
        outcomes: list[VerifyOutcome] = []
        for run in self.runs():
            bundle = Path(run["bundle_path"])
            status, problems = "ok", []
            if not (bundle / MANIFEST).is_file():
                status, problems = "missing", [f"no {MANIFEST} at {bundle}"]
            else:
                try:
                    problems = verify_bundle(bundle)
                except (ConfigError, OSError, ValueError, KeyError) as exc:
                    status, problems = "unreadable", [str(exc)]
                else:
                    if problems:
                        status = "tampered"
            outcomes.append(VerifyOutcome(run["run_id"], run["bundle_path"], run["experiment"], status, problems))
        if forget:
            with self._db:
                self._forget([o.run_id for o in outcomes if o.status != "ok"])
        return outcomes

    def forget(self, run_ids: list[str]) -> None:
        """Remove these runs from the index, all or none; bundles on disk are never touched."""
        with self._db:
            self._forget(run_ids)

    def _forget(self, run_ids: list[str]) -> None:
        for table in ("kpis", "hypotheses", "contract_results", "runs"):
            self._db.executemany(f"DELETE FROM {table} WHERE run_id = ?", [(run_id,) for run_id in run_ids])

    def _read(self, bundle: Path) -> dict[str, Any]:
        manifest = load_manifest(bundle)
        run_id = _require(manifest, "run_id", bundle)
        experiment = manifest.get("experiment") or {}
        if not experiment.get("name"):
            raise ConfigError("manifest has no experiment name", location=str(bundle / MANIFEST))
        localization = manifest.get("localization") or {}
        events = manifest.get("events") or {}
        timings = _optional(bundle, "timings.json")
        versions = _optional(bundle, "versions.json") or {}
        contracts = _optional(bundle, "contracts.json")
        if contracts is None:
            raise ConfigError("bundle has no contracts.json", location=str(bundle))
        results, kpis = [], []
        for entry in contracts.get("contracts", []):
            result = entry.get("result") or {}
            if not result.get("contract_id") or not result.get("verdict"):
                raise ConfigError("a contract result has no contract_id or verdict", location=str(bundle / "contracts.json"))
            results.append((result["contract_id"], result.get("version"), result.get("owner"), result.get("severity"),
                            result["verdict"], result.get("first_violation_ns"), result.get("summary"),
                            _failure_message(result)))
            kpis += [(result["contract_id"], *k.values()) for k in contract_kpis(entry)]
        run = {
            "run_id": run_id, "bundle_path": str(bundle), "experiment": experiment["name"],
            "adapter": (manifest.get("adapter") or {}).get("name"), "mode": manifest.get("mode"),
            "config_hash": _require(manifest, "config_hash", bundle), "seed": experiment.get("seed"),
            "verdict": _require(manifest, "verdict", bundle), "started_at": manifest.get("started_at"),
            "finished_at": manifest.get("finished_at"), "event_count": events.get("count"),
            "fingerprint": events.get("fingerprint"), "localization_status": localization.get("status"),
            "faults": _json(manifest.get("faults") or []), "ground_truth": _json(manifest.get("ground_truth")),
            "timings": _json((timings or {}).get("stages")),
            # What the caller says was built, else what the adapter knows about the system it ran.
            "build": (versions.get("environment") or {}).get("build") or (manifest.get("adapter") or {}).get("system_version"),
            "errors": _json([f"[{e.get('stage')}] {mask(str(e.get('message')))}" for e in manifest.get("errors") or []]),
        }
        hypotheses = [(rank, h.get("subsystem"), h.get("interface"), h.get("probability"))
                      for rank, h in enumerate((localization.get("top") or [])[:TOP_HYPOTHESES], start=1)]
        return {"bundle": bundle, "run": run, "results": results, "hypotheses": hypotheses, "kpis": kpis}

    def _insert(self, record: dict[str, Any]) -> None:
        run = record["run"]
        columns = ", ".join(run)
        self._db.execute(f"INSERT INTO runs ({columns}) VALUES ({', '.join('?' for _ in run)})", tuple(run.values()))
        self._db.executemany(
            "INSERT INTO contract_results (run_id, contract_id, version, owner, severity, verdict, "
            "first_violation_ns, summary, message) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(run["run_id"], *row) for row in record["results"]])
        self._db.executemany(
            "INSERT INTO hypotheses (run_id, rank, subsystem, interface, probability) VALUES (?, ?, ?, ?, ?)",
            [(run["run_id"], *row) for row in record["hypotheses"]])
        self._insert_kpis(run["run_id"], record["kpis"])

    def _insert_kpis(self, run_id: str, rows: list[tuple[Any, ...]]) -> None:
        self._db.executemany("INSERT INTO kpis (run_id, contract_id, kpi, value, unit, better, bound) "
                             "VALUES (?, ?, ?, ?, ?, ?, ?)", [(run_id, *row) for row in rows])

    # -- reading -------------------------------------------------------

    def query(self, sql: str) -> tuple[list[str], list[tuple[Any, ...]]]:
        """Run one read-only ``SELECT`` or ``WITH`` statement; return the column names and the rows.

        The statement runs on a separate connection opened ``mode=ro`` with an authorizer that only
        allows reading, so nothing in the index can change whatever the text says. Anything that is not
        a single ``SELECT``/``WITH`` statement is a config error.
        """
        text = _single_select(sql)
        uri = "file:" + urllib.parse.quote(str(self.path.resolve())) + "?mode=ro"
        db = sqlite3.connect(uri, uri=True)
        try:
            for function in ("json_each", "json_tree"):  # SQLite before 3.39 calls connecting these a write
                with contextlib.suppress(sqlite3.OperationalError):
                    db.execute(f"SELECT 1 FROM {function}('[]')")
            db.set_authorizer(_read_only)
            cursor = db.execute(text)
            columns = [col[0] for col in cursor.description or []]
            return columns, [tuple(row) for row in cursor.fetchall()]
        except sqlite3.Error as exc:
            raise ConfigError(f"query failed: {exc} (SQLite allows one statement per query)"
                              if isinstance(exc, sqlite3.ProgrammingError) else f"query failed: {exc}",
                              location=str(self.path)) from exc
        finally:
            db.close()

    def export_csv(self, directory: Path) -> dict[str, int]:
        """Write each table as ``<table>.csv`` (header row, UTF-8) in ``directory``; return rows written per table.

        Columns are exactly the table's, JSON columns stay JSON text, and NULL becomes an
        empty field. Existing files of those names are replaced.
        """
        directory = Path(directory)
        if directory.exists() and not directory.is_dir():
            raise ConfigError("CSV export target is not a directory", location=str(directory))
        directory.mkdir(parents=True, exist_ok=True)
        counts: dict[str, int] = {}
        for table, order in EXPORT_TABLES.items():
            cursor = self._db.execute(f"SELECT * FROM {table} ORDER BY {order}")
            header = [col[0] for col in cursor.description]
            rows = 0
            with (directory / f"{table}.csv").open("w", encoding="utf-8", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(header)
                for row in cursor:
                    writer.writerow(["" if value is None else value for value in row])
                    rows += 1
            counts[table] = rows
        return counts

    def runs(self, *, experiment: str | None = None, verdict: str | None = None, since: str | None = None,
             limit: int | None = None, contracts: Sequence[str] = ()) -> list[dict[str, Any]]:
        """Runs, newest first. ``since`` is a normalized timestamp (see :func:`parse_since`).

        With ``contracts``, only runs that have a result for at least one of those ids are kept, and
        ``verdict`` then applies to that contract's own result instead of the run's.
        """
        where, params = self._filters(experiment=experiment, verdict=None if contracts else verdict, since=since)
        if contracts:
            sub = f"SELECT run_id FROM contract_results WHERE contract_id IN ({','.join('?' * len(contracts))})"
            params.extend(contracts)
            if verdict is not None:
                sub += " AND verdict = ?"
                params.append(verdict)
            where += (" AND " if where else "WHERE ") + f"run_id IN ({sub})"
        sql = f"SELECT * FROM runs {where} ORDER BY started_at DESC, run_id DESC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        return [self._run_dict(row) for row in self._db.execute(sql, params)]

    def history(self, contract_id: str, *, experiment: str | None = None, verdict: str | None = None,
                since: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        """One contract's results over time, newest first.

        ``verdict`` is the contract's own verdict in the run (not the run's); ``since`` is a normalized
        timestamp (see :func:`parse_since`) compared with the run's start.
        """
        where, params = self._filters(experiment=experiment, since=since, prefix="r.")
        where = (where + " AND " if where else "WHERE ") + "c.contract_id = ?"
        params.append(contract_id)
        if verdict is not None:
            where += " AND c.verdict = ?"
            params.append(verdict)
        sql = ("SELECT r.run_id, r.experiment, r.seed, r.started_at, r.verdict AS run_verdict, r.config_hash, "
               "c.verdict, c.version, c.owner, c.severity, c.first_violation_ns, c.summary "
               f"FROM contract_results c JOIN runs r ON r.run_id = c.run_id {where} "
               "ORDER BY r.started_at DESC, r.run_id DESC")
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        return [dict(row) for row in self._db.execute(sql, params)]

    def summary(self, *, top: int = 10) -> dict[str, Any]:
        """How healthy the index is: counts, date range, vanished bundles and the most-failing contracts.

        ``missing_bundles`` is a plain existence check of ``<bundle_path>/manifest.json`` (no hashing; see
        :meth:`verify` for that). ``top_failing_contracts`` lists contracts with at least one ``fail`` result,
        most failures first, ties by contract id. An empty index gives zero counts and ``null`` dates.
        """
        db = self._db
        runs, experiments, first, last = db.execute(
            "SELECT count(*), count(DISTINCT experiment), min(started_at), max(started_at) FROM runs").fetchone()
        verdicts = {row[0]: row[1] for row in db.execute(
            "SELECT verdict, count(*) FROM runs GROUP BY verdict ORDER BY verdict")}
        missing = [{"run_id": row["run_id"], "experiment": row["experiment"], "bundle_path": row["bundle_path"]}
                   for row in db.execute("SELECT run_id, experiment, bundle_path FROM runs ORDER BY started_at, run_id")
                   if not (Path(row["bundle_path"]) / MANIFEST).is_file()]
        failing = [{"contract_id": row[0], "failures": row[1], "runs": row[2]} for row in db.execute(
            "SELECT contract_id, sum(verdict = 'fail') AS failures, count(*) FROM contract_results "
            "GROUP BY contract_id HAVING failures > 0 ORDER BY failures DESC, contract_id LIMIT ?", (top,))]
        return {"db": str(self.path), "runs": runs, "experiments": experiments, "first_started_at": first,
                "last_started_at": last, "verdicts": verdicts, "missing_bundles": missing,
                "top_failing_contracts": failing}

    def known_contracts(self) -> list[str]:
        return [row[0] for row in self._db.execute("SELECT DISTINCT contract_id FROM contract_results ORDER BY 1")]

    def known_owners(self) -> list[str]:
        return [row[0] for row in self._db.execute(
            "SELECT DISTINCT owner FROM contract_results WHERE owner IS NOT NULL ORDER BY 1")]

    def run(self, run_id: str) -> dict[str, Any] | None:
        row = self._db.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return None if row is None else self._run_dict(row)

    def _filters(self, *, experiment: str | None = None, verdict: str | None = None, since: str | None = None,
                 prefix: str = "") -> tuple[str, list[Any]]:
        clauses, params = [], []
        for column, value, op in (("experiment", experiment, "="), ("verdict", verdict, "="), ("started_at", since, ">=")):
            if value is not None:
                clauses.append(f"{prefix}{column} {op} ?")
                params.append(value)
        return ("WHERE " + " AND ".join(clauses) if clauses else ""), params

    def _run_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        doc = dict(row)
        for key in ("faults", "ground_truth", "timings", "errors"):
            doc[key] = None if doc[key] is None else json.loads(doc[key])
        doc["contracts"] = [dict(r) for r in self._db.execute(
            "SELECT contract_id, version, owner, severity, verdict, first_violation_ns, summary, message "
            "FROM contract_results WHERE run_id = ? ORDER BY contract_id", (doc["run_id"],))]
        doc["hypotheses"] = [dict(r) for r in self._db.execute(
            "SELECT rank, subsystem, interface, probability FROM hypotheses WHERE run_id = ? ORDER BY rank",
            (doc["run_id"],))]
        doc["kpis"] = [dict(r) for r in self._db.execute(
            "SELECT contract_id, kpi, value, unit, better, bound FROM kpis WHERE run_id = ? ORDER BY contract_id, kpi",
            (doc["run_id"],))]
        return doc
